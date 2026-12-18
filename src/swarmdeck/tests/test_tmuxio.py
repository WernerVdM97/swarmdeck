import fcntl
import os
import pty
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest
from unittest import mock

VAULT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.join(VAULT, "src"))

from swarmdeck import render_tmux, state, tmuxio  # noqa: E402
from swarmdeck.ui import glyphs  # noqa: E402
from swarmdeck.tests.tmuxharness import start_server  # noqa: E402

SOCK = "swdtest-p13b-%d" % os.getpid()
HAVE_TMUX = shutil.which("tmux") is not None
ENV_KEYS = ("SWD_TMUX_SOCKET", "TMUX", "SWD_STATE_DIR", "XDG_STATE_HOME", "SWD_PALETTE", "PATH")


def tmux(*args):
  p = subprocess.run(["tmux", "-L", SOCK] + list(args), stdin=subprocess.DEVNULL,
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                     universal_newlines=True, timeout=10)
  return p.returncode, p.stdout, p.stderr


def tearDownModule():
  # kill-server leaves the socket file behind; the name is unique per process
  if HAVE_TMUX:
    tmux("kill-server")
  d = os.path.join(os.environ.get("TMUX_TMPDIR") or "/tmp", "tmux-%d" % os.getuid())
  try:
    os.unlink(os.path.join(d, SOCK))
  except OSError:
    pass


def rec(id, st="running", **kw):
  r = {"id": id, "state": st, "ts": 1000.0, "state_since": 1000.0, "cwd": "/home/u/devtools"}
  r.update(kw)
  return r


class EnvBase(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    saved = {k: os.environ.get(k) for k in ENV_KEYS}

    def restore():
      for k, v in saved.items():
        if v is None:
          os.environ.pop(k, None)
        else:
          os.environ[k] = v
    self.addCleanup(restore)
    os.environ["SWD_STATE_DIR"] = os.path.join(self.tmp, "state")
    os.environ["XDG_STATE_HOME"] = os.path.join(self.tmp, "xdg")
    os.environ["SWD_PALETTE"] = os.path.join(self.tmp, "no-palette.env")


class NoTmuxTest(EnvBase):
  def test_socket_name_is_per_process(self):
    # concurrent suite runs must not share (or kill) one another's server
    self.assertEqual(SOCK, "swdtest-p13b-%d" % os.getpid())

  def test_outside_tmux_is_a_silent_noop(self):
    os.environ.pop("TMUX", None)
    os.environ.pop("SWD_TMUX_SOCKET", None)
    self.assertIsNone(tmuxio.publish([rec("a", pane="%1", window="@1")]))
    self.assertIsNone(tmuxio.live_panes())

  def test_tmux_missing_is_a_silent_noop(self):
    os.environ["SWD_TMUX_SOCKET"] = SOCK
    os.environ["PATH"] = os.path.join(self.tmp, "nothing")
    self.assertIsNone(tmuxio.publish([rec("a", pane="%1", window="@1")]))
    self.assertIsNone(tmuxio.live_panes())

  def test_no_server_is_a_silent_noop(self):
    os.environ["SWD_TMUX_SOCKET"] = SOCK + "-none"
    self.assertIsNone(tmuxio.publish([rec("a", pane="%1", window="@1")]))
    self.assertIsNone(tmuxio.live_panes())

  def test_garbage_records_never_raise(self):
    os.environ["SWD_TMUX_SOCKET"] = SOCK + "-none"
    tmuxio.publish([None, "x", {"id": 1}, {}])
    tmuxio.publish(None)

  def test_arg_escapes_a_trailing_semicolon(self):
    self.assertEqual(tmuxio._arg("a;"), "a\\;")
    self.assertEqual(tmuxio._arg("a"), "a")
    self.assertEqual(tmuxio._arg(";"), "\\;")
    self.assertEqual(tmuxio._arg(""), "")

  def test_an_empty_pane_list_is_unknown_never_empty(self):
    os.environ["SWD_TMUX_SOCKET"] = SOCK
    ok = subprocess.CompletedProcess([], 0, stdout="", stderr="")
    with mock.patch.object(tmuxio, "_tmux", return_value=ok):
      self.assertIsNone(tmuxio.live_panes())
    ok = subprocess.CompletedProcess([], 0, stdout="%1\n%2\n", stderr="")
    with mock.patch.object(tmuxio, "_tmux", return_value=ok):
      self.assertEqual(tmuxio.live_panes(), {"%1", "%2"})

  def test_server_socket(self):
    env = {"TMUX": "/tmp/tmux-1/default,123,0"}
    self.assertEqual(tmuxio.server_socket(env), "/tmp/tmux-1/default")
    self.assertEqual(tmuxio.server_socket({"SWD_TMUX_SOCKET": "/x/sock", "TMUX": "/a,1,0"}), "/x/sock")
    named = tmuxio.server_socket({"SWD_TMUX_SOCKET": "nm", "TMUX_TMPDIR": self.tmp})
    self.assertEqual(named, os.path.join(os.path.realpath(self.tmp), "tmux-%d" % os.getuid(), "nm"))
    self.assertIsNone(tmuxio.server_socket({}))

  def test_local_records_drop_other_servers_and_their_subagents(self):
    os.environ["SWD_TMUX_SOCKET"] = "/x/mine"
    recs = [rec("a", pane="%1", tmux_socket="/x/mine"), rec("b", pane="%1", tmux_socket="/x/other"),
            rec("b-sub", parent="b"), rec("c", pane="%2"), rec("a-sub", parent="a"),
            rec("h", headless=True)]
    self.assertEqual([r["id"] for r in tmuxio.local_records(recs)], ["a", "c", "a-sub", "h"])
    del os.environ["SWD_TMUX_SOCKET"]
    self.assertEqual(len(tmuxio.local_records(recs)), 6)

  def test_socket_args(self):
    os.environ["SWD_TMUX_SOCKET"] = "name"
    self.assertEqual(tmuxio._socket_args(), ["-L", "name"])
    os.environ["SWD_TMUX_SOCKET"] = "/tmp/x/sock"
    self.assertEqual(tmuxio._socket_args(), ["-S", "/tmp/x/sock"])
    del os.environ["SWD_TMUX_SOCKET"]
    os.environ["TMUX"] = "/tmp/tmux-1/default,123,0"
    self.assertEqual(tmuxio._socket_args(), [])
    del os.environ["TMUX"]
    self.assertIsNone(tmuxio._socket_args())


@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class ServerBase(EnvBase):
  def setUp(self):
    super().setUp()
    tmux("kill-server")
    self.addCleanup(tmux, "kill-server")
    rc, _, err = start_server(tmux, "-f", "/dev/null", "new-session", "-d", "-s", "t", "-n", "w0", "-x", "100", "-y", "30")
    self.assertEqual(rc, 0, err)
    tmux("new-window", "-d", "-n", "w1")
    tmux("new-window", "-d", "-n", "w2")
    os.environ["SWD_TMUX_SOCKET"] = SOCK
    os.environ.pop("TMUX", None)
    self.panes = {}
    for line in tmux("list-panes", "-a", "-F", "#{window_name} #{pane_id} #{window_id}")[1].split("\n"):
      if line:
        name, pane, win = line.split()
        self.panes[name] = (pane, win)

  def pane(self, name):
    return self.panes[name][0]

  def win(self, name):
    return self.panes[name][1]

  def agent(self, id, name, st="running", **kw):
    return rec(id, st, pane=self.pane(name), window="stale-%s" % name, **kw)

  def opt_w(self, name, opt):
    return tmux("show", "-wv", "-t", self.win(name), opt)[1].rstrip("\n")

  def opt_g(self, opt):
    return tmux("show", "-gv", opt)[1].rstrip("\n")

  def opt_p(self, name, opt):
    return tmux("show", "-pv", "-t", self.pane(name), opt)[1].rstrip("\n")

  def add_windows(self, n, prefix="x"):
    names = []
    for i in range(n):
      name = "%s%d" % (prefix, i)
      rc, _, err = tmux("new-window", "-d", "-n", name)
      self.assertEqual(rc, 0, err)
      names.append(name)
    self.panes = {}
    for line in tmux("list-panes", "-a", "-F", "#{window_name} #{pane_id} #{window_id}")[1].split("\n"):
      if line:
        wname, pane, win = line.split()
        self.panes[wname] = (pane, win)
    return names


class PublishTest(ServerBase):
  def test_a_publish_only_writes_this_servers_records(self):
    sock = tmuxio.server_socket()
    self.assertTrue(sock.endswith(SOCK))
    tmuxio.publish([self.agent("mine", "w0", tmux_socket=sock),
                    self.agent("theirs", "w1", tmux_socket="/elsewhere/default"),
                    self.agent("old", "w2")])
    self.assertEqual(self.opt_p("w0", "@swd_id"), "mine")
    self.assertEqual(self.opt_p("w1", "@swd_id"), "")
    self.assertEqual(self.opt_p("w2", "@swd_id"), "old")

  def test_the_socket_path_matches_what_tmux_reports(self):
    self.assertEqual(tmuxio.server_socket(), tmux("display", "-p", "#{socket_path}")[1].strip())

  def test_control_characters_are_written_as_spaces_and_read_back_equal(self):
    a = self.agent("a", "w0", label="x\x1fy\nz\x1ew\x00v\tu")
    tmuxio.publish([a])
    self.assertEqual(self.opt_p("w0", "@swd_label"), "x y z w v u")
    calls = []
    real = tmuxio._tmux

    def spy(args):
      calls.append(list(args))
      return real(args)
    with mock.patch.object(tmuxio, "_tmux", spy):
      tmuxio.publish([a])
    self.assertEqual(len(calls), 1)
    self.assertNotIn("set-option", calls[0])

  def test_sets_pane_facts_window_strings_and_pill(self):
    recs = [self.agent("a", "w0", "waiting", progress="3/7", label="fix it"),
            self.agent("b", "w1", "running")]
    tmuxio.publish(recs)
    self.assertEqual(self.opt_p("w0", "@swd_id"), "a")
    self.assertEqual(self.opt_p("w0", "@swd_state"), "waiting")
    self.assertEqual(self.opt_p("w0", "@swd_since"), "1000.0")
    self.assertEqual(self.opt_p("w0", "@swd_progress"), "3/7")
    self.assertEqual(self.opt_p("w0", "@swd_cwd"), "/home/u/devtools")
    self.assertEqual(self.opt_p("w0", "@swd_label"), "fix it")
    self.assertEqual(self.opt_p("w1", "@swd_state"), "running")
    self.assertEqual(self.opt_p("w1", "@swd_progress"), "")
    # window strings are rendered from the window the pane is really in
    mine = [dict(r, window=self.win("w0") if r["id"] == "a" else self.win("w1")) for r in recs]
    self.assertEqual(self.opt_w("w0", "@swd_win_nf"), render_tmux.window_strings(mine[:1], "nerd"))
    self.assertEqual(self.opt_w("w0", "@swd_win_plain"), render_tmux.window_strings(mine[:1], "plain"))
    self.assertEqual(self.opt_w("w1", "@swd_win_nf"), render_tmux.window_strings(mine[1:], "nerd"))
    self.assertEqual(self.opt_w("w2", "@swd_win_nf"), "")
    nf, plain = render_tmux.pill_strings(state.global_rollup(recs))
    self.assertEqual(self.opt_g("@swd_pill_nf"), nf)
    self.assertEqual(self.opt_g("@swd_pill_plain"), plain)
    self.assertNotEqual(nf, "")

  def test_the_tile_options_are_published_and_cleared(self):
    recs = [self.agent("a", "w0", "waiting"), self.agent("b", "w1", "running")]
    tmuxio.publish(recs)
    st, text = render_tmux.tile_strings(state.global_rollup(recs))
    self.assertEqual(self.opt_g("@swd_tile_state"), "waiting")
    self.assertEqual(self.opt_g("@swd_tile_text"), text)
    self.assertNotEqual(text, "")
    # the pane option of that name is untouched, and no global one shadows it
    self.assertEqual(self.opt_g("@swd_state"), "")
    self.assertEqual(self.opt_p("w1", "@swd_state"), "running")
    tmuxio.publish([])
    self.assertEqual(self.opt_g("@swd_tile_state"), "")
    self.assertEqual(self.opt_g("@swd_tile_text"), "")

  def tab_opts(self, name):
    return [self.opt_w(name, o) for o in tmuxio.TAB_OPTS]

  def test_without_onebar_no_tab_options_are_written_and_swd_win_still_is(self):
    tmuxio.publish([self.agent("a", "w0", "waiting")])
    self.assertEqual(self.tab_opts("w0"), ["", "", ""])
    self.assertNotEqual(self.opt_w("w0", "@swd_win_nf"), "")
    self.assertNotEqual(self.opt_w("w0", "@swd_win_plain"), "")

  def test_with_onebar_the_tab_options_are_published_and_swd_win_too(self):
    tmux("set", "-g", "@onebar_version", "1")
    a = self.agent("a", "w0", "waiting", progress="1/2")
    p2 = tmux("split-window", "-d", "-t", self.win("w0"), "-P", "-F", "#{pane_id}")[1].strip()
    tmuxio.publish([a, rec("b", "running", pane=p2, window="stale")])
    icon, plain, note = self.tab_opts("w0")
    self.assertIn(":", icon)
    self.assertIn("yellow:\U000F0E47", icon)
    self.assertIn("yellow:!", plain)
    self.assertEqual(note, "1/2 +1")
    self.assertNotEqual(self.opt_w("w0", "@swd_win_nf"), "")
    self.assertNotEqual(self.opt_w("w0", "@swd_win_plain"), "")
    self.assertNotEqual(self.opt_g("@swd_pill_nf"), "")
    self.assertEqual(self.opt_w("w0", "@onebar_tab_text"), "")

  def test_the_tab_text_option_is_never_touched(self):
    tmux("set", "-g", "@onebar_version", "1")
    tmux("set", "-w", "-t", self.win("w0"), "@onebar_tab_text", "mine")
    tmuxio.publish([self.agent("a", "w0")])
    self.assertEqual(self.opt_w("w0", "@onebar_tab_text"), "mine")
    tmuxio.publish([])
    self.assertEqual(self.opt_w("w0", "@onebar_tab_text"), "mine")

  def test_the_three_options_are_unset_when_the_window_has_no_agents(self):
    tmux("set", "-g", "@onebar_version", "1")
    tmuxio.publish([self.agent("a", "w0"), self.agent("b", "w1")])
    self.assertNotIn("", self.tab_opts("w1")[:2])
    tmuxio.publish([self.agent("a", "w0")])
    self.assertEqual(self.tab_opts("w1"), ["", "", ""])
    self.assertEqual(self.opt_w("w1", "@swd_win_nf"), "")
    self.assertNotEqual(self.tab_opts("w0")[0], "")
    out = tmux("show", "-w", "-t", self.win("w1"))[1]
    self.assertNotIn("@onebar_tab", out)

  def test_options_vanish_when_onebar_does_but_the_swd_strings_stay(self):
    tmux("set", "-g", "@onebar_version", "1")
    tmuxio.publish([self.agent("a", "w0")])
    self.assertNotEqual(self.tab_opts("w0")[0], "")
    tmux("set", "-gu", "@onebar_version")
    tmuxio.publish([self.agent("a", "w0")])
    self.assertEqual(self.tab_opts("w0"), ["", "", ""])
    self.assertNotEqual(self.opt_w("w0", "@swd_win_nf"), "")

  def test_another_tools_tab_options_on_a_window_swd_never_published_stay(self):
    tmux("set", "-g", "@onebar_version", "1")
    tmux("set", "-w", "-t", self.win("w2"), "@onebar_tab_icon", "red:X")
    tmuxio.publish([self.agent("a", "w0")])
    self.assertEqual(self.opt_w("w2", "@onebar_tab_icon"), "red:X")

  def test_republishing_the_same_agents_writes_nothing(self):
    tmux("set", "-g", "@onebar_version", "1")
    a = self.agent("a", "w0", "waiting")
    tmuxio.publish([a])
    calls = []
    real = tmuxio._tmux

    def spy(args, *rest):
      calls.append(list(args))
      return real(args, *rest)
    with mock.patch.object(tmuxio, "_tmux", spy):
      tmuxio.publish([a])
    self.assertEqual(len(calls), 1)
    self.assertNotIn("set-option", calls[0])

  def test_unsets_when_agents_are_gone(self):
    tmuxio.publish([self.agent("a", "w0"), self.agent("b", "w1")])
    self.assertNotEqual(self.opt_w("w1", "@swd_win_nf"), "")
    tmuxio.publish([self.agent("a", "w0")])
    self.assertEqual(self.opt_w("w1", "@swd_win_nf"), "")
    self.assertEqual(self.opt_w("w1", "@swd_win_plain"), "")
    self.assertEqual(self.opt_p("w1", "@swd_id"), "")
    self.assertEqual(self.opt_p("w1", "@swd_state"), "")
    self.assertNotEqual(self.opt_w("w0", "@swd_win_nf"), "")
    tmuxio.publish([])
    self.assertEqual(self.opt_w("w0", "@swd_win_nf"), "")
    self.assertEqual(self.opt_g("@swd_pill_nf"), "")
    self.assertEqual(self.opt_g("@swd_pill_plain"), "")

  def test_options_are_listed_by_the_server_only_while_set(self):
    tmuxio.publish([self.agent("a", "w0")])
    tmuxio.publish([])
    out = tmux("show", "-w", "-t", self.win("w0"))[1]
    self.assertNotIn("@swd_win", out)

  def test_dead_pane_does_not_abort_the_chain(self):
    recs = [rec("dead", pane="%999", window="@999"), self.agent("a", "w0")]
    tmuxio.publish(recs)
    self.assertEqual(self.opt_p("w0", "@swd_id"), "a")
    self.assertNotEqual(self.opt_w("w0", "@swd_win_nf"), "")

  def test_value_ending_in_semicolon_roundtrips(self):
    tmuxio.publish([self.agent("a", "w0", cwd="/tmp/x;", label="a;")])
    self.assertEqual(self.opt_p("w0", "@swd_cwd"), "/tmp/x;")
    self.assertEqual(self.opt_p("w0", "@swd_label"), "a;")

  def test_values_are_not_expanded_by_tmux(self):
    tmuxio.publish([self.agent("a", "w0", label="#{pane_id} #(echo hi) #[bold]")])
    self.assertEqual(self.opt_p("w0", "@swd_label"), "#{pane_id} #(echo hi) #[bold]")

  def test_subagent_shares_the_parent_tab(self):
    recs = [self.agent("a", "w0", "running"),
            rec("s", "waiting", parent="a", pane=self.pane("w0"), window=None)]
    tmuxio.publish(recs)
    self.assertIn("\U000F0E47", self.opt_w("w0", "@swd_win_nf"))
    self.assertEqual(self.opt_p("w0", "@swd_id"), "a")

  def test_headless_only_sets_pill_not_tabs(self):
    tmuxio.publish([rec("h", pane=None, headless=True)])
    self.assertNotEqual(self.opt_g("@swd_pill_nf"), "")
    self.assertEqual(self.opt_g("@swd_pill_plain"), "")
    self.assertEqual(self.opt_w("w0", "@swd_win_nf"), "")

  def test_pane_moved_windows_uses_the_real_window(self):
    tmuxio.publish([rec("a", pane=self.pane("w1"), window=self.win("w0"))])
    self.assertEqual(self.opt_w("w0", "@swd_win_nf"), "")
    self.assertNotEqual(self.opt_w("w1", "@swd_win_nf"), "")

  def test_loop_flag_reaches_the_pill(self):
    tmuxio.publish([self.agent("a", "w0", loop=True)])
    self.assertIn("\U000F04E7", self.opt_g("@swd_pill_nf"))

  def test_live_panes(self):
    got = tmuxio.live_panes()
    self.assertEqual(got, {p for p, _ in self.panes.values()})

  def test_publish_twice_is_stable(self):
    recs = [self.agent("a", "w0")]
    tmuxio.publish(recs)
    first = self.opt_w("w0", "@swd_win_nf")
    tmuxio.publish(recs)
    self.assertEqual(self.opt_w("w0", "@swd_win_nf"), first)


  def test_twenty_windows_all_get_their_options_and_the_pill(self):
    names = self.add_windows(20)
    recs = [self.agent("a%d" % i, n, "running", label="work on item %d" % i, progress="1/%d" % (i + 2))
            for i, n in enumerate(names)]
    rcs = tmuxio.publish(recs)
    self.assertGreater(len(rcs), 1)
    self.assertEqual(set(rcs), {0})
    for i, n in enumerate(names):
      self.assertEqual(self.opt_p(n, "@swd_id"), "a%d" % i, n)
      self.assertEqual(self.opt_p(n, "@swd_label"), "work on item %d" % i, n)
      self.assertNotEqual(self.opt_w(n, "@swd_win_nf"), "", n)
      self.assertNotEqual(self.opt_w(n, "@swd_win_plain"), "", n)
    nf, plain = render_tmux.pill_strings(state.global_rollup(recs))
    self.assertEqual(self.opt_g("@swd_pill_nf"), nf)
    self.assertEqual(self.opt_g("@swd_pill_plain"), plain)
    self.assertIn("20", nf)

  def test_one_huge_label_does_not_stop_the_others(self):
    recs = [self.agent("a", "w0", label="x" * 20000), self.agent("b", "w1", label="ok"),
            self.agent("c", "w2", cwd="/p/" + "y" * 5000)]
    rcs = tmuxio.publish(recs)
    self.assertEqual(set(rcs), {0})
    self.assertEqual(self.opt_p("w0", "@swd_label"), "x" * 120)
    self.assertEqual(self.opt_p("w1", "@swd_label"), "ok")
    self.assertEqual(self.opt_p("w2", "@swd_cwd"), ("/p/" + "y" * 5000)[:120])
    for n in ("w0", "w1", "w2"):
      self.assertNotEqual(self.opt_w(n, "@swd_win_nf"), "", n)
    self.assertNotEqual(self.opt_g("@swd_pill_nf"), "")

  def test_label_and_cwd_are_capped_at_120_characters(self):
    facts = tmuxio._pane_facts(rec("a", label="l" * 500, cwd="c" * 500), "running")
    self.assertEqual(len(facts["@swd_label"]), 120)
    self.assertEqual(len(facts["@swd_cwd"]), 120)
    facts = tmuxio._pane_facts(rec("a", label="l" * 120, cwd="short"), "running")
    self.assertEqual(facts["@swd_label"], "l" * 120)
    self.assertEqual(facts["@swd_cwd"], "short")

  def test_chunks_stay_under_the_limit_at_command_boundaries(self):
    cmds = [["set-option", "-p", "-t", "%%%d" % i, "@swd_label", "v" * 90 + "\u00e9"] for i in range(400)]
    chunks = tmuxio._chunks(cmds, 12000)
    self.assertGreater(len(chunks), 2)
    for c in chunks:
      self.assertLessEqual(sum(len(a.encode("utf-8")) + 1 for a in tmuxio._argv(c)), 12000)
    self.assertEqual([cmd for c in chunks for cmd in c], cmds)
    argv = tmuxio._argv(chunks[0])
    self.assertEqual(argv[:2], ["set-option", "-p"])
    self.assertEqual(argv[6], ";")
    self.assertNotEqual(argv[-1], ";")
    self.assertEqual(tmuxio._chunks([], 12000), [])

  def test_chunks_also_stay_under_the_argument_count_limit(self):
    cmds = [["set-option", "-g", "@a", "v"] for _ in range(1000)]
    for c in tmuxio._chunks(cmds):
      self.assertLessEqual(len(tmuxio._argv(c)), 800)

  def test_the_pill_is_written_in_the_first_chunk(self):
    cmds = tmuxio._build([self.agent("a", "w0")], tmuxio._scan())
    self.assertEqual(cmds[0][:3], ["set-option", "-g", "--"])
    self.assertEqual(cmds[0][3], "@swd_pill_nf")
    self.assertEqual(cmds[1][3], "@swd_pill_plain")

  def test_publish_reports_the_tmux_return_codes(self):
    self.assertEqual(tmuxio.publish([self.agent("a", "w0")]), [0])

  def _kill_between_scan_and_write(self, name, always_stale=False):
    real = tmuxio._scan
    seen = []

    def scan():
      out = real()
      if not seen:
        seen.append(out)
        tmux("kill-window", "-t", self.win(name))
      return seen[0] if always_stale else out
    tmuxio._scan = scan
    self.addCleanup(setattr, tmuxio, "_scan", real)

  def test_a_pane_killed_between_scan_and_write_does_not_stop_the_rest(self):
    self._kill_between_scan_and_write("w1")
    rcs = tmuxio.publish([self.agent("a", "w0"), self.agent("b", "w1"), self.agent("c", "w2")])
    self.assertIn(0, rcs)
    self.assertTrue(any(rcs), rcs)
    self.assertEqual(self.opt_p("w0", "@swd_id"), "a")
    self.assertEqual(self.opt_p("w2", "@swd_id"), "c")
    self.assertNotEqual(self.opt_w("w0", "@swd_win_nf"), "")
    self.assertNotEqual(self.opt_w("w2", "@swd_win_nf"), "")
    self.assertNotEqual(self.opt_g("@swd_pill_nf"), "")
    # the pill counts the agent whose pane is gone only if the rescan still saw it
    self.assertIn("2", self.opt_g("@swd_pill_plain"))

  def test_the_pill_is_set_even_when_the_retry_also_fails(self):
    self._kill_between_scan_and_write("w1", always_stale=True)
    tmuxio.publish([self.agent("a", "w0"), self.agent("b", "w1"), self.agent("c", "w2")])
    self.assertNotEqual(self.opt_g("@swd_pill_nf"), "")
    self.assertNotEqual(self.opt_g("@swd_pill_plain"), "")

  def test_pill_ignores_records_whose_pane_is_not_in_the_scan(self):
    tmuxio.publish([self.agent("a", "w0"), rec("dead", pane="%999", window="@999")])
    self.assertEqual(self.opt_g("@swd_pill_plain"), render_tmux.pill_strings(
      state.global_rollup([self.agent("a", "w0")]))[1])
    self.assertIn(">1", self.opt_g("@swd_pill_plain"))

  def test_pill_counts_one_agent_per_pane_the_newest(self):
    old = self.agent("old", "w0", "waiting", ts=1000.0)
    new = self.agent("new", "w0", "done", ts=2000.0, loop=True)
    for order in ([old, new], [new, old]):
      tmuxio.publish(order)
      plain = self.opt_g("@swd_pill_plain")
      self.assertNotIn("!", plain)
      self.assertIn("\u2713" + "1", plain)
      self.assertIn("\u21bb1", plain)
      self.assertEqual(self.opt_p("w0", "@swd_id"), "new")

  def test_loop_and_drift_counts_use_the_same_filtered_set(self):
    recs = [self.agent("old", "w0", loop=True, drift=True, ts=1000.0),
            self.agent("new", "w0", ts=2000.0),
            rec("dead", pane="%999", window="@999", loop=True, drift=True)]
    tmuxio.publish(recs)
    plain = self.opt_g("@swd_pill_plain")
    self.assertNotIn("\u21bb", plain)
    self.assertNotIn("\u219d", plain)

  def test_headless_only_is_empty_on_the_plain_tier(self):
    tmuxio.publish([rec("h", "running", pane=None, headless=True),
                    rec("h2", "waiting", pane=None, headless=True)])
    self.assertEqual(self.opt_g("@swd_pill_plain"), "")
    self.assertNotEqual(self.opt_g("@swd_pill_nf"), "")
    for n in ("w0", "w1", "w2"):
      self.assertEqual(self.opt_w(n, "@swd_win_plain"), "")

  def test_headless_records_do_not_hide_each_other(self):
    tmuxio.publish([rec("h1", pane=None, headless=True), rec("h2", pane=None, headless=True)])
    self.assertIn("2", self.opt_g("@swd_pill_nf"))

  def test_the_tmux_call_timeout_is_one_second(self):
    self.assertEqual(tmuxio.TIMEOUT, 1)


class ChangeOnlyTest(ServerBase):
  """publish writes only what tmux does not already hold, and refreshes only after a write."""

  def spy(self):
    calls = []
    real = tmuxio._tmux

    def wrapper(args):
      calls.append(list(args))
      return real(args)
    p = mock.patch.object(tmuxio, "_tmux", wrapper)
    p.start()
    self.addCleanup(p.stop)
    return calls

  def targets(self, calls):
    """(scope target, option) of every set-option in the calls."""
    out = set()
    for argv in calls:
      for i, a in enumerate(argv):
        if a == "set-option":
          rest = argv[i + 1:argv.index(";", i)] if ";" in argv[i:] else argv[i + 1:]
          out.add((rest[rest.index("-t") + 1] if "-t" in rest else "-g",
                   [x for x in rest if x.startswith("@swd")][0]))
    return out

  def test_an_identical_publish_is_one_tmux_call_with_no_refresh(self):
    client = Client(100)
    self.addCleanup(client.close)
    for _ in range(100):
      if tmux("list-clients", "-F", "#{client_name}")[1].strip():
        break
      time.sleep(0.05)
    recs = [self.agent("a", "w0", "waiting", progress="3/7", label="fix it"), self.agent("b", "w1")]
    first = self.spy()
    self.assertEqual(set(tmuxio.publish(recs)), {0})
    self.assertEqual(len(first), 2)
    self.assertIn("refresh-client", first[1])
    second = self.spy()
    self.assertEqual(tmuxio.publish(recs), [])
    self.assertEqual(len(second), 1)
    self.assertNotIn("refresh-client", second[0])
    self.assertNotIn("set-option", second[0])

  def test_nothing_to_show_on_a_fresh_server_is_one_call(self):
    calls = self.spy()
    self.assertEqual(tmuxio.publish([]), [])
    self.assertEqual(len(calls), 1)

  def test_only_the_changed_agent_is_written(self):
    tmuxio.publish([self.agent("a", "w0", "running"), self.agent("b", "w1", "running")])
    calls = self.spy()
    rcs = tmuxio.publish([self.agent("a", "w0", "running"),
                          self.agent("b", "w1", "waiting", state_since=2000.0)])
    self.assertEqual(rcs, [0])
    self.assertEqual(len(calls), 2)
    got = self.targets(calls)
    self.assertIn((self.pane("w1"), "@swd_state"), got)
    self.assertIn((self.win("w1"), "@swd_win_nf"), got)
    self.assertIn(("-g", "@swd_pill_nf"), got)
    self.assertFalse([t for t in got if t[0] in (self.pane("w0"), self.win("w0"))], got)
    self.assertEqual(self.opt_p("w1", "@swd_state"), "waiting")

  def test_removing_an_agent_unsets_once_then_is_quiet(self):
    tmuxio.publish([self.agent("a", "w0")])
    self.assertEqual(set(tmuxio.publish([])), {0})
    self.assertEqual(self.opt_w("w0", "@swd_win_nf"), "")
    self.assertEqual(self.opt_p("w0", "@swd_id"), "")
    calls = self.spy()
    self.assertEqual(tmuxio.publish([]), [])
    self.assertEqual(len(calls), 1)

  def test_a_value_changed_behind_our_back_is_rewritten(self):
    recs = [self.agent("a", "w0", "running")]
    tmuxio.publish(recs)
    tmux("set-option", "-p", "-t", self.pane("w0"), "@swd_state", "bogus")
    tmux("set-option", "-w", "-t", self.win("w0"), "@swd_win_nf", "bogus")
    self.assertEqual(set(tmuxio.publish(recs)), {0})
    self.assertEqual(self.opt_p("w0", "@swd_state"), "running")
    self.assertNotEqual(self.opt_w("w0", "@swd_win_nf"), "bogus")

  def test_awkward_values_compare_equal_to_what_tmux_holds(self):
    recs = [self.agent("a", "w0", cwd="/tmp/x;", label="two\nlines #{pane_id} #[bold] ##;")]
    tmuxio.publish(recs)
    self.assertEqual(self.opt_p("w0", "@swd_label"), "two lines #{pane_id} #[bold] ##;")
    calls = self.spy()
    self.assertEqual(tmuxio.publish(recs), [])
    self.assertEqual(len(calls), 1)

  def test_a_changed_theme_string_is_rewritten(self):
    recs = [self.agent("a", "w0")]
    tmuxio.publish(recs)
    with mock.patch.object(tmuxio.render_tmux, "window_strings", return_value="#[fg=red]NEW"):
      calls = self.spy()
      tmuxio.publish(recs)
    self.assertEqual(self.opt_w("w0", "@swd_win_nf"), "#[fg=red]NEW")
    self.assertEqual(len(calls), 2)

  def test_the_refresh_follows_a_write_to_every_client(self):
    client = Client(100)
    self.addCleanup(client.close)
    for _ in range(100):
      if tmux("list-clients", "-F", "#{client_name}")[1].strip():
        break
      time.sleep(0.05)
    calls = self.spy()
    tmuxio.publish([self.agent("a", "w0")])
    self.assertEqual(len(calls), 2)
    self.assertEqual(calls[1][calls[1].index("refresh-client"):][:2], ["refresh-client", "-S"])

  def test_live_panes_does_not_need_the_swd_scan(self):
    calls = self.spy()
    self.assertEqual(tmuxio.live_panes(), {p for p, _ in self.panes.values()})
    self.assertEqual(len(calls), 1)

  def test_separators_printed_as_text_are_read(self):
    fake = mock.Mock(returncode=0, stdout="\\036P\\037%5\\037@2\\037short\n\\036C\\037c1\n")
    with mock.patch.object(tmuxio, "_tmux", return_value=fake):
      scan = tmuxio._scan()
    self.assertEqual((set(scan["panes"]), scan["clients"]), ({"%5"}, ["c1"]))

  def test_a_record_that_does_not_parse_is_still_a_live_pane(self):
    fake = mock.Mock(returncode=0, stdout="\x1eP\x1f%5\x1f@2\x1fshort\n\x1eC\x1fc1\n")
    with mock.patch.object(tmuxio, "_tmux", return_value=fake):
      scan = tmuxio._scan()
    self.assertEqual(set(scan["panes"]), {"%5"})
    self.assertEqual(scan["clients"], ["c1"])
    # unknown values: everything is written
    cmds = tmuxio._build([rec("a", pane="%5", window="@2")], scan)
    self.assertIn(["set-option", "-p", "-t", "%5", "--", "@swd_id", "a"], cmds)


class Client:
  """An attached tmux client on a pty, so #{client_width} exists."""

  def __init__(self, cols, rows=30):
    self.master, slave = pty.openpty()
    self._size(self.master, cols, rows)
    env = {k: v for k, v in os.environ.items() if k != "TMUX"}
    env["TERM"] = "xterm-256color"
    self.proc = subprocess.Popen(["tmux", "-L", SOCK, "attach", "-t", "t"], stdin=slave,
                                 stdout=slave, stderr=slave, env=env, start_new_session=True)
    os.close(slave)
    self.stop = False
    self.thread = threading.Thread(target=self._drain, daemon=True)
    self.thread.start()

  @staticmethod
  def _size(fd, cols, rows):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

  def _drain(self):
    while not self.stop:
      try:
        if not os.read(self.master, 65536):
          return
      except OSError:
        return

  def resize(self, cols, rows=30):
    self._size(self.master, cols, rows)
    self.proc.send_signal(signal.SIGWINCH)

  def close(self):
    self.stop = True
    self.proc.kill()
    self.proc.wait(timeout=10)
    try:
      os.close(self.master)
    except OSError:
      pass


@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class FormatTest(ServerBase):
  """The strings, as tmux expands them for a window-status-format."""

  WSF = "#{?#{@swd_win_nf},#{?#{e|<:#{client_width},63},#{E:@swd_win_plain},#{E:@swd_win_nf}},ORIG}"

  def setUp(self):
    super().setUp()
    tmux("set", "-g", "@swd_tab_name", "Hello World")
    tmux("set", "-g", "window-status-format", self.WSF)
    tmux("set", "-g", "window-status-current-format", self.WSF)
    self.client = Client(100)
    self.addCleanup(self.client.close)
    self.name = self.wait_client()

  def wait_client(self):
    for _ in range(100):
      out = tmux("list-clients", "-F", "#{client_name}")[1].split()
      if out:
        return out[0]
      time.sleep(0.05)
    self.fail("client did not attach")

  def width(self, cols):
    self.client.resize(cols)
    for _ in range(100):
      if tmux("display", "-p", "-c", self.name, "#{client_width}")[1].strip() == str(cols):
        return
      time.sleep(0.05)
    self.fail("client did not resize")

  def expand(self, pane, fmt="#{E:window-status-format}"):
    rc, out, err = tmux("display", "-p", "-c", self.name, "-t", self.pane(pane), fmt)
    self.assertEqual(rc, 0, err)
    return out.rstrip("\n")

  def test_variant_follows_client_width(self):
    tmuxio.publish([self.agent("a", "w1", "running", progress="1/2", repo="devtools")])
    self.width(100)
    wide = self.expand("w1")
    self.assertIn("\U000F06A9", wide)
    self.assertIn("Hello World", wide)
    self.assertIn(" 1/2 ", wide)
    self.width(62)
    narrow = self.expand("w1")
    self.assertIn("\u03b4", narrow)
    self.assertNotIn("\U000F06A9", narrow)
    self.assertNotIn("1/2", narrow)
    self.assertNotIn("Hello World", narrow)  # w1 is not the current window
    self.width(63)
    self.assertIn("\U000F06A9", self.expand("w1"))

  def test_windows_without_agents_fall_through(self):
    tmuxio.publish([self.agent("a", "w1")])
    self.assertEqual(self.expand("w2"), "ORIG")

  def test_current_window_shows_its_name_on_the_narrow_tier(self):
    tmux("select-window", "-t", self.win("w0"))
    tmuxio.publish([self.agent("a", "w0")])
    self.width(62)
    cur = self.expand("w0")
    self.assertIn("Hello Wo", cur)
    self.assertNotIn("Hello World", cur)
    self.assertIn("#[bold]", cur)

  def test_current_and_other_pick_different_styles(self):
    tmux("select-window", "-t", self.win("w0"))
    tmuxio.publish([self.agent("a", "w0"), self.agent("b", "w1")])
    self.width(100)
    cur, other = self.expand("w0"), self.expand("w1")
    self.assertNotEqual(cur, other)
    self.assertEqual(cur.count("#[bold]Hello World"), 1)
    self.assertEqual(other.count("#[bold]Hello World"), 0)

  def test_hash_face_is_literal(self):
    tmuxio.publish([self.agent("a", "w1", cwd=None)])
    self.width(62)
    out = self.expand("w1")
    self.assertTrue(any(" %s " % g in out for g in glyphs.GREEK), out)  # a free face, no repo
    self.assertNotIn("##", out)

  def test_commas_survive_the_conditional(self):
    tmuxio.publish([self.agent("a", "w1", "waiting", cwd="/x/a,b")])
    self.width(100)
    out = self.expand("w1")
    self.assertIn("\U000F0E47", out)

  def test_copy_mode_mute_can_strip_the_styles(self):
    tmuxio.publish([self.agent("a", "w1", "waiting", progress="3/7"), self.agent("b", "w0")])
    self.width(100)
    muted = self.expand("w1", "#{s/#\\[[^]]*\\]//:#{E:window-status-format}}")
    self.assertNotIn("#[", muted)
    self.assertIn("Hello World", muted)
    self.assertIn("3/7", muted)

  def test_pill_expands_and_strips(self):
    tmuxio.publish([self.agent("a", "w1", "waiting"), self.agent("b", "w0")])
    self.width(100)
    pill = self.expand("w1", "#{E:@swd_pill_nf}")
    self.assertIn("\U000F0E47 1", pill)
    plain = self.expand("w1", "#{s/#\\[[^]]*\\]//:#{E:@swd_pill_plain}}")
    self.assertEqual(plain, " swd  !1 >1 ")

  def test_tile_text_expands_per_width_and_strips_to_counts(self):
    tmuxio.publish([self.agent("a", "w1", "waiting"), self.agent("b", "w0")])
    strip = "#{s/#\\[[^]]*\\]//:#{E:@swd_tile_text}}"
    self.width(100)
    self.assertEqual(self.expand("w1", strip), "\U000F0E47 1 \U000F040A 1")
    self.width(62)
    self.assertEqual(self.expand("w1", strip), "!1 >1")


if __name__ == "__main__":
  unittest.main()
