import base64
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

from swarmdeck import links
from swarmdeck.tests import tmuxharness
from swarmdeck.tests.tmuxharness import SOCK, Screen, tmux, wait_for

URL = "https://example.invalid/browse/AB-1"
OSC52 = "\x1b]52;c;%s\x07" % base64.b64encode(URL.encode()).decode()


def tearDownModule():
  tmuxharness.cleanup()


class SafeTest(unittest.TestCase):
  def test_web_addresses_only(self):
    for good in (URL, "http://localhost:8080/browse/", "https://x/?a=1&b=%20#c"):
      self.assertEqual(links.safe(good), good)
    for bad in (None, 5, "", "https://", "ftp://x/", "file:///etc/passwd", "javascript:alert(1)", " https://x/",
                "--help", "https://x/a b", "https://x/\n", "https://x/\x1b\\", "https://x/\x07", "https://x/\u00e9",
                "https://x/" + "a" * links.MAX):
      self.assertIsNone(links.safe(bad), repr(bad))

  def test_a_jira_page_sits_under_the_base(self):
    for base in ("https://example.invalid/browse", "https://example.invalid/browse/"):
      self.assertEqual(links.jira_url(base, "AB-1"), URL)
    for base, key in (("", "AB-1"), (None, "AB-1"), ("example.invalid", "AB-1"), (URL, None), (URL, "A B")):
      self.assertIsNone(links.jira_url(base, key), (base, key))


class FollowTest(unittest.TestCase):
  """No terminal, no tmux and no browser: Popen is a mock."""

  def follow(self, url=URL, popen=None, **env):
    self.wrote = []
    clean = {k: v for k, v in os.environ.items() if k not in ("SWD_OPENER", "SSH_CONNECTION", "TMUX", "TMUX_PANE")}
    with mock.patch.dict(os.environ, dict(clean, **env), clear=True), \
         mock.patch("swarmdeck.links.subprocess.Popen", side_effect=popen) as self.popen:
      return links.follow(url, self.wrote.append)

  def test_it_is_one_argument_of_the_opener_and_no_shell(self):
    url = "https://example.invalid/$(id);`id`&x='"
    for platform, opener in (("darwin", "open"), ("linux", "xdg-open")):
      with mock.patch.object(sys, "platform", platform):
        self.assertIsNone(self.follow(url))
      args, kw = self.popen.call_args
      self.assertEqual(args, ([opener, url],))
      self.assertFalse(kw.get("shell"))
      self.assertTrue(kw["start_new_session"])
      self.assertEqual({kw[k] for k in ("stdin", "stdout", "stderr")}, {subprocess.DEVNULL})
    self.assertEqual(self.wrote, [])

  def test_an_unsafe_link_does_nothing(self):
    for bad in ("file:///etc/passwd", "-a", None, "https://x/ y"):
      self.assertIsNone(self.follow(bad))
      self.assertFalse(self.popen.called)
      self.assertEqual(self.wrote, [])

  def test_over_ssh_the_link_is_copied(self):
    self.assertEqual(self.follow(SSH_CONNECTION="192.0.2.1 1 192.0.2.2 22"), "link copied")
    self.assertFalse(self.popen.called)
    self.assertEqual(self.wrote, [OSC52])

  def test_without_an_opener_the_link_is_copied(self):
    self.assertEqual(self.follow(popen=FileNotFoundError), "link copied")
    self.assertEqual(self.wrote, [OSC52])


class TmuxTest(tmuxharness.ServerBase):
  load = False

  def setUp(self):
    super().setUp()
    self.pane_id = self.pane("w1")
    p = mock.patch.dict(os.environ, {"SWD_TMUX_SOCKET": SOCK, "TMUX_TMPDIR": tmuxharness.tmpdir(),
                                     "TMUX_PANE": self.pane_id, "SSH_CONNECTION": "x"})
    p.start()
    self.addCleanup(p.stop)

  def test_the_last_client_to_attach_says_where_the_user_is(self):
    self.assertFalse(links._remote())  # made without SSH, whatever this process has
    tmux("set-environment", "-t", "t", "SSH_CONNECTION", "192.0.2.1 1 192.0.2.2 22")
    del os.environ["SSH_CONNECTION"]
    self.assertTrue(links._remote())
    tmux("set-environment", "-t", "t", "-u", "SSH_CONNECTION")  # tmux does not track it
    self.assertFalse(links._remote())
    os.environ["SSH_CONNECTION"] = "x"
    self.assertTrue(links._remote())

  def test_tmux_copies_the_link_to_the_terminal(self):
    client = self.attach()
    wrote = []
    for url in (URL, URL + ";"):
      self.assertEqual(links._copy(url, wrote.append), "link copied")
      self.assertEqual(tmux("show-buffer")[1], url)
    self.assertEqual(wrote, [])
    want = base64.b64encode(URL.encode())
    self.assertTrue(wait_for(lambda: b"\x1b]52;" in client.buf and want in client.buf), bytes(client.buf[-300:]))


class PopupTest(tmuxharness.ServerBase):
  """A click on a PR in the real popup, on a private server."""

  def setUp(self):
    super().setUp()
    self.log = os.path.join(self.home, "opened")
    self.stub("opener", 'printf "%%s\\n" "$#|$1" >> "%s"' % self.log)
    self.stub("swd", 'SWD_OPENER="$HOME/bin/opener" exec "%s" "$@"' % tmuxharness.SWD)
    self.assertEqual(tmux("set", "-g", "mouse", "on")[0], 0)

  def popup(self):
    from swarmdeck import store
    now = time.time()
    with mock.patch.dict(os.environ, {"SWD_STATE_DIR": self.state}):
      store.save({"id": "a1", "state": "running", "ts": now, "state_since": now, "pane": self.pane("w1"),
                  "label": "Link me", "pr": 7, "pr_url": "https://example.invalid/pull/7"})
    screen = Screen(self.env, 100, 30)
    self.addCleanup(screen.close)
    self.assertTrue(wait_for(lambda: tmux("list-clients")[1]), "no client")
    screen.send("\x02a")
    self.assertTrue(wait_for(lambda: screen.find("Link me"), 15), "\n".join(screen.lines()))
    screen.send(" ")
    screen.click("#7")
    return screen

  def opened(self):
    try:
      with open(self.log) as f:
        return f.read()
    except OSError:
      return ""

  def test_it_opens_the_page(self):
    screen = self.popup()
    self.assertTrue(wait_for(self.opened, 10), "\n".join(screen.lines()))
    self.assertEqual(self.opened(), "1|https://example.invalid/pull/7\n")
    self.assertTrue(screen.find("#7"))  # still open

  @tmuxharness.needs_tmux_34
  def test_tmux_passes_the_hyperlink_on_to_a_terminal_that_knows_them(self):
    tmux("set", "-as", "terminal-features", ",*:hyperlinks")
    self.assertRegex(self.popup().raw(), "\x1b\\]8;[^;]*;https://example.invalid/pull/7\x1b")

  def test_after_an_attach_over_ssh_it_copies_the_link(self):
    self.env["SSH_CONNECTION"] = "192.0.2.1 1 192.0.2.2 22"  # what the attaching client has
    screen = self.popup()
    self.assertTrue(wait_for(lambda: screen.find("link copied"), 10), "\n".join(screen.lines()))
    self.assertEqual(tmux("show-buffer")[1], "https://example.invalid/pull/7")
    self.assertEqual(self.opened(), "")


if __name__ == "__main__":
  unittest.main()
