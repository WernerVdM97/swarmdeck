"""Claude background sessions: told apart from headless runs, tied to the tab that shows them.

The payloads and the process and state files were recorded on Claude 2.1.355 with throwaway
sessions: `claude --bg`, `/bg`, and the left arrow, which moves a session to the background
while the pane's claude stays on as its viewer.
"""
import json
import os
import subprocess
import time
import unittest
from unittest import mock

from swarmdeck import bg_claude, cli, emit, harness, state, store, tmuxio
from swarmdeck.tests.test_hook_claude import ENV, FIXTURES, SID, HookBase, doc_payload, fx
from swarmdeck.tests.tmuxharness import ServerBase, cleanup, tmux, wait_for
from swarmdeck.ui import app

BG = "54d47e0c-294c-46d7-8433-933f06895eed"
FORK = "219bdf8a-87db-4158-820a-ae3acafe6c70"
OLD = "290fa988-9dc1-46a7-9f1c-5d7d11501493"
SPARE = "eabadb7c-ffd0-4c5a-ad9b-9cf85d033581"
SPARE_CMD = "claude bg-spare --bg-spare /tmp/cc-daemon-1000/bb5b6902/spare/266d1dc4.claim.sock"
SOCK = "/tmp/tmux-1000/default"


def tearDownModule():
  cleanup()


def recorded(name):
  with open(os.path.join(FIXTURES, name + ".json")) as f:
    d = json.load(f)
  return d["payload"], d["env"]


class BgBase(HookBase):
  DEAD = 2 ** 22 + 12345  # above any pid limit

  def setUp(self):
    super().setUp()
    self.now = time.time() - 100
    # the recorded pids are nobody's here
    p = mock.patch.object(cli, "_pid_alive", lambda pid: pid != self.DEAD)
    p.start()
    self.addCleanup(p.stop)
    self.config = os.path.join(self.tmp, ".claude")
    self.procs = {}
    p = mock.patch.object(bg_claude, "processes", lambda: self.procs)
    p.start()
    self.addCleanup(p.stop)

  def write(self, rel, data):
    path = os.path.join(self.config, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
      json.dump(data, f)

  def job_env(self, sid, pid):
    return {"CLAUDE_CODE_ENTRYPOINT": "cli", "CLAUDE_CODE_SESSION_ATTENDED": "0", "CLAUDE_PID": str(pid),
            "CLAUDE_JOB_DIR": os.path.join(self.config, "jobs", sid[:8])}

  def payload(self, event, sid, **kw):
    return dict(doc_payload(event), session_id=sid, **kw)

  def job(self, sid, **kw):
    self.write("jobs/%s/state.json" % sid[:8], dict({"sessionId": sid}, **kw))

  def bg(self, sid=BG, pid=73021, source="startup"):
    """A background session that has been prompted."""
    self.job(sid)
    env = self.job_env(sid, pid)
    self.fire(self.payload("SessionStart", sid, source=source), env=env)
    self.fire(self.payload("UserPromptSubmit", sid, prompt="go"), env=env)
    return env

  def proof(self, **kw):
    """What the viewer's own session file says once it shows another session."""
    self.write("sessions/87113.json", dict({"pid": 87113, "sessionId": OLD, "kind": "interactive",
                                            "parkedJobId": FORK[:8]}, **kw))

  def parked(self):
    """The left arrow: OLD in %1 (pid 87113) moved to the background as FORK (pid 75099)."""
    tab = {"TMUX_PANE": "%1", "TMUX": SOCK + ",73000,0", "CLAUDE_PID": "87113"}
    self.fire(self.payload("SessionStart", OLD, source="startup"), env=tab)
    self.fire(self.payload("UserPromptSubmit", OLD, prompt="go"), env=tab)
    self.fire(self.payload("Stop", OLD), env=tab)
    self.job(FORK, movedFromSessionId=OLD)
    env = self.job_env(FORK, 75099)
    self.fire(self.payload("SessionStart", FORK, source="fork"), env=env)
    self.assertEqual(self.rec(OLD)["pane"], "%1")
    return env

  def moved(self):
    env = self.parked()
    self.proof()
    self.fire(self.payload("UserPromptSubmit", FORK, prompt="more"), env=env)
    return env


class TellApartTest(BgBase):
  def test_a_background_session_is_not_headless(self):
    payload, env = recorded("SessionStart.background")
    self.job(BG)
    self.fire(payload, env=dict(env, CLAUDE_JOB_DIR=os.path.join(self.config, "jobs", "54d47e0c")))
    r = self.rec(BG)
    self.assertEqual((r["bg"], r.get("pane"), r["pid"]), ("54d47e0c", None, 73021))
    self.assertFalse(state._headless(r))
    roll = state.global_rollup([r])
    self.assertEqual((roll["total"], roll["headless"]["total"]), (1, 0))

  def test_claude_p_stays_headless_even_started_by_a_background_session(self):
    env = dict(self.job_env(BG, 5), CLAUDE_CODE_ENTRYPOINT="sdk-cli", TMUX_PANE="%0")
    self.fire(fx("SessionStart"), env=env)
    self.assertNotIn("bg", self.rec())
    self.assertTrue(state._headless(self.rec()))

  def test_an_interactive_session_has_no_background_fields(self):
    self.fire(fx("SessionStart"))
    self.assertFalse({"bg", "job_dir"} & set(self.rec()))

  def test_a_job_folder_that_is_no_id_is_ignored(self):
    for bad in ("", "relative/jobs/54d47e0c", "/x/jobs/-rf", "/x/jobs/a b"):
      self.assertIsNone(bg_claude.job({"CLAUDE_JOB_DIR": bad}), bad)

  def test_resumed_in_a_pane_it_is_an_ordinary_agent_again(self):
    self.bg(SID)
    self.fire(self.payload("UserPromptSubmit", SID, prompt="go"), env=dict(ENV, CLAUDE_PID="9"))
    r = self.rec()
    self.assertEqual((r["pane"], r.get("bg"), r.get("job_dir")), ("%0", None, None))

  def test_continued_in_the_background_it_leaves_its_pane(self):
    self.start()
    self.bg(SID)
    r = self.rec()
    self.assertEqual((r["bg"], r.get("pane"), r.get("tmux_socket")), (SID[:8], None, None))

  def test_ls_lists_it_with_the_agents(self):
    self.bg()
    agents, headless = cli._tree(store.load_all())
    self.assertEqual(([a["id"] for a in agents], headless), ([BG], []))
    self.assertIn("bg:54d47e0c", cli._line(0, self.rec(BG), "running", time.time(), 36))


class SpareTest(BgBase):
  def test_a_spare_is_not_recorded(self):
    payload, env = recorded("SessionStart.spare")
    self.fire(payload, env=dict(env, CLAUDE_JOB_DIR=os.path.join(self.config, "jobs", "eabadb7c")))
    self.assertIsNone(self.rec(SPARE))

  def test_a_spare_put_to_work_shows(self):
    env = self.job_env(SPARE, 87277)
    self.fire(self.payload("SessionStart", SPARE, source="startup"), env=env)
    self.fire(self.payload("UserPromptSubmit", SPARE, prompt="go"), env=env)
    self.assertEqual((self.rec(SPARE)["state"], self.rec(SPARE)["bg"]), ("running", "eabadb7c"))

  def test_a_real_session_shows_before_a_prompt(self):
    self.job(FORK)
    self.fire(self.payload("SessionStart", FORK, source="fork"), env=self.job_env(FORK, 75099))
    self.job(BG)
    self.fire(self.payload("SessionStart", BG, source="startup"), env=self.job_env(BG, 73021))
    self.assertEqual({r["id"] for r in store.load_all()}, {FORK, BG})


class AdoptTest(BgBase):
  def test_the_tab_follows_the_session_into_the_background(self):
    self.moved()
    r = self.rec(FORK)
    self.assertEqual((r["state"], r["pane"], r["view_pid"], r["pid"], r["tmux_socket"], r["tmux_pid"]),
                     ("running", "%1", 87113, 75099, SOCK, 73000))
    self.assertEqual(self.rec(OLD)["state"], "gone")

  def test_it_keeps_the_old_records_face_and_home(self):
    env = self.parked()
    self.proof()
    face = {"species": "owl", "greek": "\u03bb"}
    store.update(OLD, lambda r: dict(r, face=face, home="/somewhere", title="the title"))
    self.fire(self.payload("UserPromptSubmit", FORK, prompt="more"), env=env)
    r = self.rec(FORK)
    self.assertEqual((r["face"], r["home"], r["title"]), (face, "/somewhere", "the title"))

  def test_no_adoption_without_proof(self):
    env = self.parked()
    for kw in ({"parkedJobId": None}, {"parkedJobId": "54d47e0c"}, {"sessionId": SID}):
      self.proof(**kw)
      self.fire(self.payload("UserPromptSubmit", FORK, prompt="more"), env=env)
      self.assertIsNone(self.rec(FORK).get("pane"), kw)
      self.assertEqual(self.rec(OLD)["state"], "done")
    with open(os.path.join(self.config, "sessions", "87113.json"), "w") as f:
      f.write("[")
    self.assertFalse(bg_claude.adopt(FORK, self.now))

  def test_no_adoption_while_the_old_session_still_speaks(self):
    self.parked()
    self.proof()
    store.update(OLD, lambda r: dict(r, ts=self.now + 50, heard_at=self.now + 50))
    self.assertFalse(bg_claude.adopt(FORK, self.now))
    self.assertEqual(self.rec(OLD)["pane"], "%1")

  def test_a_look_at_the_pane_does_not_hold_it_up(self):
    self.parked()
    self.proof()
    emit.apply({"id": OLD, "event": "seen", "ts": self.rec(FORK)["ts"] + 1})
    self.assertTrue(bg_claude.adopt(FORK, self.now))
    self.assertEqual((self.rec(FORK)["pane"], self.rec(OLD)["state"]), ("%1", "gone"))

  def test_the_viewer_exits_and_the_session_goes_on_without_a_tab(self):
    self.moved()
    payload, tab = recorded("SessionEnd.viewer")
    self.fire(payload, env=tab)
    r = self.rec(FORK)
    self.assertEqual((r["state"], r.get("pane"), r.get("view_pid"), r.get("tmux_socket")),
                     ("running", None, None, None))

  def test_a_dead_view_is_let_go_at_the_next_hook(self):
    # its tmux server may be gone, and then no tick looks at it
    env = self.bg()
    store.update(BG, lambda r: dict(r, pane="%2", view_pid=self.DEAD, tmux_socket="/tmp/gone"))
    self.fire(self.payload("Stop", BG), env=env)
    self.assertEqual((self.rec(BG)["state"], self.rec(BG).get("tmux_socket")), ("done", None))

  def test_its_hooks_publish_to_the_tabs_server(self):
    seen = []
    with mock.patch.object(emit, "publish", lambda recs: seen.append(os.environ.get("TMUX"))):
      env = self.moved()
      self.fire(self.payload("Stop", FORK), env=env)
    self.assertEqual(seen[-2:], [SOCK + ",73000,0"] * 2)
    self.assertNotIn("TMUX", os.environ)


class SettleTest(BgBase):
  """The tick: which pane shows a background session, by Claude's files and the process table."""
  PANES = {"%1": ("ttys010", 74780, "@1"), "%2": ("ttys004", 73001, "@2")}

  def settle(self):
    return bg_claude.settle(store.load_all(), self.PANES, self.procs, self.now)

  def test_the_tick_adopts_when_the_hook_was_too_early(self):
    self.parked()
    self.procs = {87113: (74780, "ttys010", "claude"), 75099: (75095, "ttys011", SPARE_CMD)}
    self.settle()
    self.assertIsNone(self.rec(FORK).get("pane"))
    self.proof()
    self.settle()
    self.assertEqual((self.rec(FORK)["pane"], self.rec(OLD)["state"]), ("%1", "gone"))
    self.settle()
    self.assertEqual(self.rec(FORK)["pane"], "%1")

  def test_claude_attach_in_a_pane_is_found_by_its_tty(self):
    self.bg()
    for cmd in ("claude attach 54d47e0c", "/home/user/.local/bin/claude attach 54d47e0c",
                "node /usr/lib/claude attach 54d47e0c"):
      store.update(BG, lambda r: {k: v for k, v in r.items() if k not in ("pane", "view_pid")})
      self.procs = {73633: (73001, "ttys004", cmd)}
      self.settle()
      self.assertEqual((self.rec(BG)["pane"], self.rec(BG)["view_pid"]), ("%2", 73633), cmd)

  def test_other_attaches_are_not_ours(self):
    self.bg()
    for cmd, tty in (("claude attach 219bdf8a", "ttys004"), ("claude attach 54d47e0c", "ttys099"),
                     ("claude attach 54d47e0c", "??"), ("vim notes on claude attach 54d47e0c", "ttys004")):
      self.procs = {73633: (73001, tty, cmd)}
      self.settle()
      self.assertIsNone(self.rec(BG).get("pane"), (cmd, tty))

  def test_a_closed_view_gives_the_pane_back_and_keeps_the_session(self):
    self.bg()
    store.update(BG, lambda r: dict(r, pane="%2", view_pid=73633, window="@2"))
    self.procs = {73021: (73015, "ttys005", SPARE_CMD)}
    self.settle()
    r = self.rec(BG)
    self.assertEqual((r["state"], r.get("pane"), r.get("view_pid"), r.get("window")), ("running", None, None, None))

  def test_nothing_changes_when_the_process_table_is_unreadable(self):
    self.bg()
    store.update(BG, lambda r: dict(r, pane="%2", view_pid=73633))
    self.assertFalse(bg_claude.settle(store.load_all(), self.PANES, None, self.now))
    self.assertFalse(bg_claude.settle(store.load_all(), None, {}, self.now))
    self.assertEqual(self.rec(BG)["pane"], "%2")

  def test_a_pane_that_lost_its_process(self):
    def left(tty="ttys010", ppid=1, **kw):
      r = dict({"id": SID, "state": "idle", "ts": 1, "source": "claude", "pane": "%1", "pid": 50}, **kw)
      procs = {50: (ppid, tty, "x"), 60: (74780, "ttys099", "script"), 74780: (1, "ttys010", "zsh")}
      return bg_claude.left([r], self.PANES, procs)
    self.assertEqual(left(tty="ttys042"), {SID})
    self.assertEqual(left(tty="??"), {SID})
    self.assertEqual(left(), set())
    self.assertEqual(left(tty="ttys042", ppid=60), set(), "a pty of its own, started from the pane")
    self.assertEqual(left(tty="ttys042", source="pi"), set(), "another harness may send any pid")
    self.assertEqual(left(tty="ttys042", bg="x"), set())
    self.assertEqual(left(tty="ttys042", pid=51), set(), "newer than the snapshot")
    self.assertEqual(left(tty="ttys042", pane="%9"), set(), "a pane that is gone is the reaper's")
    self.assertEqual(bg_claude.left([], self.PANES, None), set())

  def test_a_background_session_is_never_reaped_for_its_pane(self):
    self.bg()
    rec = dict(self.rec(BG), pane="%77")
    self.assertEqual(state.plan_reap([rec], alive_pids={73021}, live_panes={"%1"}), {})
    self.assertEqual(state.plan_reap([rec], alive_pids=set(), live_panes={"%1"}), {BG: "dead_pid"})


class AttachTest(BgBase):
  def setUp(self):
    super().setUp()
    self.calls = []
    self.rec_ = {"id": BG, "source": "claude", "bg": "54d47e0c", "cwd": self.tmp,
                 "job_dir": os.path.join(self.config, "jobs", "54d47e0c")}
    self.help = (0, "Usage: claude attach <id|name>\n")
    for p in (mock.patch.object(bg_claude.shutil, "which", lambda n: "/opt/bin/claude"),
              mock.patch.dict(os.environ, {"TMUX": SOCK + ",73000,4", "SWD_CLAUDE": ""})):
      p.start()
      self.addCleanup(p.stop)

  def run(self, *args, **kw):
    if args and isinstance(args[0], list):  # the subprocess.run stand-in
      self.calls.append(args[0])
      rc, out = self.help if args[0][0] == "/opt/bin/claude" else (0, "%9|@9|4242\n")
      return mock.Mock(returncode=rc, stdout=out)
    return super().run(*args, **kw)

  def test_it_opens_a_window_on_claude_attach(self):
    self.job(BG)
    self.bg()
    self.assertTrue(bg_claude.attach(self.rec_, run=self.run))
    argv = self.calls[-1]
    self.assertEqual(argv[:2], ["tmux", "new-window"])
    self.assertEqual(argv[-3:], ["/opt/bin/claude", "attach", "54d47e0c"])
    self.assertEqual(argv[argv.index("-c") + 1], self.tmp)
    self.assertEqual(argv[argv.index("-e") + 1], "CLAUDE_CONFIG_DIR=" + self.config)
    r = self.rec(BG)
    self.assertEqual((r["pane"], r["window"], r["view_pid"], r["tmux_socket"]), ("%9", "@9", 4242, SOCK))

  def test_from_a_popup_it_names_the_session(self):
    self.assertTrue(bg_claude.attach(self.rec_, popup=True, run=self.run))
    argv = self.calls[-1]
    self.assertEqual(argv[argv.index("-t") + 1], "$4:")

  def test_a_claude_without_attach_opens_nothing(self):
    for reply in ((0, "Usage: claude [options] [command] [prompt]\n"), (1, "Usage: claude attach")):
      self.help, self.calls = reply, []
      self.assertFalse(bg_claude.attach(self.rec_, run=self.run))
      self.assertFalse([c for c in self.calls if c[0] == "tmux"])

  def test_only_for_claudes_own_ids(self):
    for kw in ({"source": "pi"}, {"bg": None}, {"bg": "--help"}, {"bg": 7}):
      self.assertFalse(bg_claude.attach(dict(self.rec_, **kw), run=self.run), kw)
    self.assertEqual(self.calls, [])

  def test_outside_tmux_it_does_nothing(self):
    with mock.patch.dict(os.environ):
      del os.environ["TMUX"]
      self.assertFalse(bg_claude.attach(self.rec_, run=self.run))


class ClaudeBase(BgBase):
  """`claude` itself, replaced by `self.replies`: {first argument: (exit code, output)}."""

  def setUp(self):
    super().setUp()
    self.calls, self.replies = [], {}
    for p in (mock.patch.object(bg_claude.shutil, "which", lambda n: "/opt/bin/claude"),
              mock.patch.dict(os.environ, {"SWD_CLAUDE": "", "HOME": self.tmp})):
      p.start()
      self.addCleanup(p.stop)

  def claude(self, argv, **kw):
    self.assertIs(kw["stdin"], subprocess.DEVNULL)
    self.assertTrue(kw["timeout"])
    self.calls.append((argv, kw))
    reply = self.replies[argv[-1] if argv[-1] == "--help" else argv[1]]
    if isinstance(reply, Exception):
      raise reply
    out = reply[1] if kw.get("universal_newlines") else reply[1].encode()
    return mock.Mock(returncode=reply[0], stdout=out)


class ListTest(ClaudeBase):
  # the shape `claude agents --json --all` printed on 2.1.357
  EXITED = {"id": "54d47e0c", "cwd": "/home/u/repo", "kind": "background", "startedAt": 1700000000000,
            "sessionId": BG, "name": "Fix the import", "state": "done"}

  def listed(self, *items):
    self.replies = {"agents": (0, json.dumps(list(items)))}
    return bg_claude.sessions(run=self.claude)

  def test_background_sessions_running_and_exited(self):
    got = self.listed(self.EXITED, dict(self.EXITED, id="219bdf8a", sessionId=FORK, pid=7, status="busy"),
                      {"pid": 8, "cwd": "/x", "kind": "interactive", "startedAt": 1, "sessionId": OLD, "name": "n"})
    folder = os.path.join(self.config, "jobs", "54d47e0c")
    self.assertEqual(got[0], (BG, "54d47e0c", False, "Fix the import", "/home/u/repo", 1700000000.0, {"job_dir": folder}))
    self.assertEqual([(s.bg, s.alive) for s in got], [("54d47e0c", False), ("219bdf8a", True)])
    self.assertEqual(self.calls[0][0], ["/opt/bin/claude", "agents", "--json", "--all"])

  def test_one_that_waits_for_a_prompt_is_running(self):
    # `state` is `done` for it too: only the pid tells it from one that has exited
    self.assertTrue(self.listed(dict(self.EXITED, pid=7, status="idle"))[0].alive)

  def test_its_age_is_that_of_its_last_change(self):
    self.job(BG)
    os.utime(os.path.join(self.config, "jobs", BG[:8], "state.json"), (1700000500, 1700000500))
    self.assertEqual(self.listed(self.EXITED)[0].since, 1700000500)

  def test_another_config_folder(self):
    with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "/cfg"}):
      self.assertEqual(self.listed(self.EXITED)[0].fields, {"job_dir": "/cfg/jobs/54d47e0c"})

  def test_junk_entries_are_left_out(self):
    bad = [dict(self.EXITED, id=v) for v in (None, "", 7, "../x", "--help")] + [dict(self.EXITED, sessionId=None), 3, None]
    self.assertEqual(self.listed(*bad), [])
    (s,) = self.listed({"id": "a1", "kind": "background", "sessionId": BG, "name": 3, "startedAt": "x"})
    self.assertEqual(s[2:6], (False, None, None, 0))

  def test_a_claude_that_cannot_say(self):
    for reply in ((1, "[]"), (0, "not json"), (0, "{}"), OSError("gone"), subprocess.TimeoutExpired("claude", 1)):
      self.replies = {"agents": reply}
      self.assertIsNone(bg_claude.sessions(run=self.claude), reply)
    with mock.patch.object(bg_claude.shutil, "which", lambda n: None):
      self.assertIsNone(bg_claude.sessions(run=self.claude))

  def test_the_suite_never_asks_the_real_one(self):
    os.environ["SWD_CLAUDE"] = os.environ["SWD_GH"]
    self.assertIsNone(harness.of({"source": "claude"}).sessions())


class StopTest(ClaudeBase):
  def setUp(self):
    super().setUp()
    self.rec_ = {"id": BG, "source": "claude", "bg": "54d47e0c", "job_dir": "/cfg/jobs/54d47e0c"}
    self.replies = {"--help": (0, "Usage: claude stop <id>\n"), "stop": (0, "stopped 54d47e0c\n")}  # as 2.1.357 does

  def stop(self, **kw):
    self.calls = []
    return bg_claude.stop(dict(self.rec_, **kw), run=self.claude)

  def test_it_runs_claude_stop_and_nothing_else(self):
    self.assertEqual(self.stop(), (True, ""))
    self.assertEqual([c[0] for c in self.calls],
                     [["/opt/bin/claude", "stop", "--help"], ["/opt/bin/claude", "stop", "54d47e0c"]])
    self.assertEqual(self.calls[1][1]["env"]["CLAUDE_CONFIG_DIR"], "/cfg")

  def test_a_session_of_the_default_folder_gets_no_other_one(self):
    with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "/elsewhere"}):
      self.stop(job_dir=os.path.join(self.config, "jobs", "54d47e0c"))
      self.assertNotIn("CLAUDE_CONFIG_DIR", self.calls[1][1]["env"])
      self.stop(job_dir=None)
      self.assertEqual(self.calls[1][1]["env"]["CLAUDE_CONFIG_DIR"], "/elsewhere")

  def test_a_claude_without_stop_is_never_given_the_id_as_a_prompt(self):
    for reply in ((0, "Usage: claude [options] [command] [prompt]\n"), (1, "Usage: claude stop <id>")):
      self.replies["--help"] = reply
      ok, why = self.stop()
      self.assertEqual((ok, len(self.calls)), (False, 1))
      self.assertIn("no stop command", why)

  def test_a_failure_gives_its_first_line(self):
    # made up: the real one also says "stopped", with exit code 0, for a session that had exited
    for reply, want in (((1, "\n  No such session\nmore\n"), "No such session"), ((3, ""), "claude stop failed (3)"),
                        (subprocess.TimeoutExpired("claude", 1), "claude stop did not answer"), (OSError("gone"), "gone")):
      self.replies["stop"] = reply
      self.assertEqual(self.stop(), (False, want))

  def test_only_a_running_background_session_of_claude(self):
    for kw in ({"source": "pi"}, {"bg": None}, {"bg": "--help"}, {"bg": 7}, {"parent": "p"}, {"exited": True}):
      self.assertFalse(bg_claude.can_stop(dict(self.rec_, **kw)), kw)
      self.assertFalse(self.stop(**kw)[0])
      self.assertEqual(self.calls, [])
    self.assertTrue(bg_claude.can_stop(self.rec_))

  def test_the_adapter_hands_it_on(self):
    with mock.patch.object(bg_claude, "stop", return_value=(True, "")) as stop:
      self.assertEqual(harness.of(self.rec_).stop(self.rec_), (True, ""))
    stop.assert_called_once_with(self.rec_)


class DashboardTest(BgBase):
  """The dashboard through the real adapter, on a stand-in for the `claude` command."""

  def test_an_exited_session_is_listed_and_a_running_one_stopped(self):
    log, fake = os.path.join(self.tmp, "log"), os.path.join(self.tmp, "claude")
    with open(fake, "w") as f:
      f.write("""#!/bin/sh
echo "$*" >> '%s'
case "$*" in
  "agents --json --all") echo '%s' ;;
  "stop --help") echo 'Usage: claude stop <id>' ;;
  "stop 54d47e0c") echo 'stopped 54d47e0c' ;;
  *) exit 1 ;;
esac
""" % (log, json.dumps([dict(ListTest.EXITED, id="219bdf8a", sessionId=FORK)])))
    os.chmod(fake, 0o755)
    self.bg(pid=self.DEAD)
    with mock.patch.dict(os.environ, {"SWD_CLAUDE": fake, "SWD_CONFIG": os.path.join(self.tmp, "conf")}):
      d = app.Dash("popup", tier="plain")
      d.refresh(force=True)
      d.view(62, 23)
      for ev in (("key", "s"), ("answer", True)):
        d.lifecycle.act(d.apply(ev, 62))
      wait_for(lambda: d.lifecycle.poll() and not d.lifecycle.stopping, timeout=15)
      wait_for(lambda: d.lifecycle.poll() or d.exited, timeout=15)
      with open(log) as f:
        calls = f.read().splitlines()
    self.assertEqual([c for c in calls if c.startswith("stop")], ["stop --help", "stop 54d47e0c"])
    self.assertFalse([c for c in calls if c.startswith("rm")])
    self.assertEqual(self.rec(BG)["state"], "gone")
    self.assertEqual([r["title"] for r in d.exited], ["Fix the import"])


class PublishTest(BgBase):
  def test_it_counts_in_the_pill_and_a_shown_one_has_a_tab(self):
    self.bg()
    scan = {"panes": {"%1": ("@1", False)}, "clients": [], "onebar": False, "tab_windows": set(),
            "held_pane": {}, "held_pt": {}, "held_win": {},
            "held_pill": dict.fromkeys(tmuxio.GLOBAL_OPTS, "")}
    written = lambda rec: [c[-2] for c in tmuxio._build([rec], scan)]
    r = self.rec(BG)
    self.assertIn("@swd_pill_plain", written(r))
    self.assertNotIn("@swd_win_nf", written(r))
    self.assertIn("@swd_pill_plain", written(dict(r, pane="%77")))
    self.assertIn("@swd_win_nf", written(dict(r, pane="%1")))


class TickTest(ServerBase):
  """The whole tick on a real server: a pane whose foreground process is a stand-in for
  `claude attach`, and one that no longer runs its agent."""
  load = False

  def setUp(self):
    super().setUp()
    p = mock.patch.dict(os.environ, {"SWD_STATE_DIR": self.state, "SWD_TMUX_SOCKET": self.socket()})
    p.start()
    self.addCleanup(p.stop)

  def socket(self):
    return tmux("display", "-p", "#{socket_path}")[1].strip()

  def test_the_tick_ties_and_unties_a_view_and_drops_a_left_pane(self):
    fake = os.path.join(self.home, "bin", "claude")
    with open(fake, "w") as f:
      f.write("#!/bin/sh\nwhile :; do sleep 0.2; done\n")
    os.chmod(fake, 0o755)
    pane = tmux("new-window", "-d", "-P", "-F", "#{pane_id}", "-t", "t:", fake, "attach", "54d47e0c")[1].strip()
    now = time.time()
    rec = {"state": "idle", "ts": now, "state_since": now, "source": "claude", "pid": os.getpid()}
    store.save(dict(rec, id=BG, bg="54d47e0c"))
    store.save(dict(rec, id=SID, pane=self.pane("w1")))  # this process is not in that pane
    wait_for(lambda: any("attach 54d47e0c" in c for _, _, c in bg_claude.processes().values()))
    cli._tick_work()
    self.assertEqual(store.load(BG)["pane"], pane)
    self.assertIsNone(store.load(SID))
    tmux("kill-pane", "-t", pane)
    cli._tick_work()
    self.assertIsNone(store.load(BG).get("pane"))
    self.assertEqual(store.load(BG)["state"], "idle")


if __name__ == "__main__":
  unittest.main()
