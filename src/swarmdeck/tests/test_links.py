import base64
import os
import re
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

  def test_a_jira_page_sits_under_browse_on_the_site(self):
    for site in ("https://example.invalid", "https://example.invalid/", "https://example.invalid/browse",
                 "https://example.invalid/browse/"):
      self.assertEqual(links.jira_url(site, "AB-1"), URL)
    self.assertEqual(links.jira_url("https://example.invalid/jira", "AB-1"), "https://example.invalid/jira/browse/AB-1")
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


class ProcessTest(unittest.TestCase):
  """What the environment of a process says about where its user sits."""

  def over_ssh(self, **env):
    p = subprocess.Popen(["sleep", "30"], env=dict({"PATH": "/usr/bin:/bin"}, **env))
    self.addCleanup(p.wait)
    self.addCleanup(p.kill)
    # for a moment after its start /proc still shows a process with its parent's environment
    self.assertTrue(wait_for(lambda: self.cmdline(p.pid).startswith(b"sleep"), 5))
    self.assertTrue(wait_for(lambda: links._over_ssh(str(p.pid)) is not None, 5))
    return links._over_ssh(str(p.pid))

  def cmdline(self, pid):
    with open("/proc/%d/cmdline" % pid, "rb") as f:
      return f.read()

  def test_an_ssh_login_is_seen_in_its_environment(self):
    if sys.platform == "darwin":  # it hides the environment of its own programs, such as sleep
      self.skipTest("see TwoClientsTest")
    self.assertIs(self.over_ssh(TERM="xterm", SSH_AUTH_SOCK="/x"), False)
    for name in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"):
      self.assertIs(self.over_ssh(TERM="xterm", **{name: "192.0.2.1 1"}), True, name)

  def test_an_environment_that_cannot_be_read(self):
    self.assertIsNone(links._over_ssh("1") if os.getuid() else None)
    self.assertIsNone(links._over_ssh(str(2 ** 22 + 12345)))
    with mock.patch.object(links.subprocess, "run", side_effect=OSError):
      self.assertIsNone(links._over_ssh(str(2 ** 22 + 12345)))


class LinkBase(tmuxharness.ServerBase):
  """A click on a PR in the real dashboard, on a private server, with an opener that logs."""
  SSH = "192.0.2.1 1 192.0.2.2 22"

  def setUp(self):
    super().setUp()
    self.log = os.path.join(self.home, "opened")
    self.stub("opener", 'printf "%%s\\n" "$#|$1" >> "%s"' % self.log)
    self.stub("swd", 'SWD_OPENER="$HOME/bin/opener" exec "%s" "$@"' % tmuxharness.SWD)
    self.assertEqual(tmux("set", "-g", "mouse", "on")[0], 0)
    from swarmdeck import store
    now = time.time()
    with mock.patch.dict(os.environ, {"SWD_STATE_DIR": self.state}):
      store.save({"id": "a1", "state": "running", "ts": now, "state_since": now, "pane": self.pane("w1"),
                  "label": "Link me", "pr": 7, "pr_url": "https://example.invalid/pull/7"})

  def screen(self, name="", **env):
    """A terminal with a client of the server, attached last."""
    n = len(tmux("list-clients")[1].splitlines())
    screen = Screen(dict(self.env, **env), 100, 30, name)
    self.addCleanup(screen.close)
    self.assertTrue(wait_for(lambda: len(tmux("list-clients")[1].splitlines()) > n), "no client")
    return screen

  def popup(self, screen, key="\x02a"):
    screen.send(key)
    self.assertTrue(wait_for(lambda: screen.find("Link me"), 15), "\n".join(screen.lines()))
    if not screen.find("#7"):
      screen.send(" ")
    screen.click("#7")

  def opened(self):
    try:
      with open(self.log) as f:
        return f.read()
    except OSError:
      return ""

  def assertOpens(self, screen):
    self.assertTrue(wait_for(self.opened, 10), "\n".join(screen.lines()))
    self.assertEqual(self.opened(), "1|https://example.invalid/pull/7\n")
    self.assertFalse(screen.find("link copied"))
    os.unlink(self.log)

  def assertCopies(self, screen, note="link copied"):
    self.assertTrue(wait_for(lambda: screen.find(note), 10), "\n".join(screen.lines()))
    self.assertEqual(tmux("show-buffer")[1], "https://example.invalid/pull/7")
    self.assertEqual(self.opened(), "")


class PopupTest(LinkBase):
  def test_it_opens_the_page(self):
    screen = self.screen()
    self.popup(screen)
    self.assertOpens(screen)
    self.assertTrue(screen.find("#7"))  # still open

  @tmuxharness.needs_tmux_34
  def test_tmux_passes_the_hyperlink_on_to_a_terminal_that_knows_them(self):
    tmux("set", "-as", "terminal-features", ",*:hyperlinks")
    screen = self.screen()
    link = "\x1b\\]8;[^;]*;https://example.invalid/pull/7\x1b"
    for _ in range(4):  # tmux 3.5a loses a popup's links when it redraws the client, as it may after an attach
      self.popup(screen)
      raw = screen.raw()
      if re.search(link, raw):
        break
      screen.send("q")
      self.assertTrue(wait_for(lambda: not screen.find("Link me")), "\n".join(screen.lines()))
    self.assertRegex(raw, link)

  def test_after_an_attach_over_ssh_it_copies_the_link(self):
    screen = self.screen(SSH_CONNECTION=self.SSH)
    self.popup(screen)
    self.assertCopies(screen)


class TwoClientsTest(LinkBase):
  """The desktop and a phone on one session: the one that clicks decides, whoever attached last."""

  def both(self, last):
    tmux("set", "-as", "terminal-features", ",*:clipboard")
    out = {}
    for name in ("desk", "phone") if last == "phone" else ("phone", "desk"):
      out[name] = self.screen(name, **({"SSH_CONNECTION": self.SSH} if name == "phone" else {}))
      out[name]._tmux("set", "-s", "set-clipboard", "on")  # keep what the terminal is told to copy
    return out["desk"], out["phone"]

  def clipboard(self, screen):
    return screen._run("show-buffer")[1]

  def check(self, last, show, hide=lambda screen: None):
    desk, phone = self.both(last)
    for _ in range(2):
      show(desk)
      self.assertOpens(desk)
      hide(desk)
      show(phone)
      self.assertCopies(phone)
      self.assertTrue(wait_for(lambda: self.clipboard(phone)), "not on the phone's clipboard")
      self.assertEqual(self.clipboard(desk), "")
      hide(phone)

  def quit(self, screen):
    screen.send("q")
    self.assertTrue(wait_for(lambda: not screen.find("Link me")), "\n".join(screen.lines()))

  def test_in_the_popup_with_the_phone_attached_last(self):
    self.check("phone", self.popup, self.quit)

  def test_in_the_popup_with_the_desktop_attached_last(self):
    self.check("desk", self.popup, self.quit)

  def test_in_a_pane(self):
    self.stub("swd-pane", 'exec "$HOME/bin/swd" dash --cli')
    self.assertEqual(tmux("new-window", "-t", "t:", "-n", "dash", os.path.join(self.home, "bin", "swd-pane"))[0], 0)

    def show(screen):
      self.assertTrue(wait_for(lambda: screen.find("#7"), 15), "\n".join(screen.lines()))
      screen.click("#7")
      time.sleep(0.3)
    self.check("phone", show, lambda screen: (screen.send("j"), wait_for(lambda: not screen.find("link copied"))))

  def test_a_popup_that_does_not_say_whose_it_is(self):
    tmux("bind-key", "-n", "F5", "display-popup", "-E", "-w", "58", "-h", "22", "swd dash --popup")
    desk, phone = self.both("desk")
    self.popup(desk, "\x1b[15~")
    self.assertCopies(desk, "link copied, SSH or not is unclear")
    self.quit(desk)
    phone.close()
    self.assertTrue(wait_for(lambda: len(tmux("list-clients")[1].splitlines()) == 1))
    self.popup(desk, "\x1b[15~")  # one client left, so it is that one
    self.assertOpens(desk)


if __name__ == "__main__":
  unittest.main()
