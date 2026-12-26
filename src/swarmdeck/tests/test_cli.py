import contextlib
import errno
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

VAULT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
SWD = os.path.join(VAULT, "bin", "swd")
sys.path.insert(0, os.path.join(VAULT, "src"))

from swarmdeck import cli, state, store  # noqa: E402
from swarmdeck.tests.tmuxharness import start_server  # noqa: E402

SOCK = "swdtest-p16-cli-%d" % os.getpid()
HAVE_TMUX = shutil.which("tmux") is not None
TMUX_ENV = ("TMUX", "TMUX_PANE", "SWD_TMUX_SOCKET")


class CliBase(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest")
    self.root = os.path.join(self.tmp, "state")
    self.addCleanup(shutil.rmtree, self.tmp, True)

  def base_env(self):
    """Child environment: never a tmux server (the live one, when the suite runs inside tmux)."""
    base = {k: v for k, v in os.environ.items() if k not in TMUX_ENV}
    return dict(base, SWD_STATE_DIR=self.root)

  def swd(self, *args, stdin=None, exe=None, env=None):
    env = dict(self.base_env(), **(env or {}))
    p = subprocess.run([exe or SWD] + list(args), input=stdin, env=env,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True, timeout=20)
    return p.returncode, p.stdout, p.stderr

  def emit(self, id, event, *extra, **kw):
    code, out, err = self.swd("emit", "--id", id, "--event", event, *extra, **kw)
    self.assertEqual((code, err), (0, ""))

  def ls_json(self):
    code, out, _ = self.swd("ls", "--json")
    self.assertEqual(code, 0)
    return json.loads(out)

  def agent_file(self, id):
    return os.path.join(self.root, "agents", id + ".json")


class DispatchTest(CliBase):
  def test_the_test_package_import_strips_the_tmux_variables(self):
    code = ("import os, sys\nsys.path.insert(0, %r)\nimport swarmdeck.tests\n"
            "print([k for k in ('TMUX', 'TMUX_PANE', 'SWD_TMUX_SOCKET') if k in os.environ],"
            " bool(os.environ.get('SWD_STATE_DIR')))" % os.path.join(VAULT, "src"))
    env = dict(os.environ, TMUX="/x/y,1,0", TMUX_PANE="%1", SWD_TMUX_SOCKET="z")
    env.pop("SWD_STATE_DIR", None)
    p = subprocess.run([sys.executable, "-c", code], env=env, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, timeout=20)
    self.assertEqual((p.returncode, p.stdout.strip(), p.stderr), (0, "[] True", ""))

  def test_the_test_package_never_reads_the_users_settings_or_runs_claude(self):
    home = os.path.join(self.tmp, "home")
    conf = os.path.join(home, ".config", "swarmdeck")
    os.makedirs(conf)
    with open(os.path.join(conf, "swarmdeck.conf"), "w") as f:
      f.write("estimator=1\nalerts=0\n")
    code = ("import os, subprocess, sys\nsys.path.insert(0, %r)\nimport swarmdeck.tests\n"
            "from swarmdeck import config\ns = config.load()\n"
            "stub = os.environ['SWD_ESTIMATOR_CMD']\n"
            "rc = subprocess.run([stub, 'plan'], stdin=subprocess.DEVNULL).returncode\n"
            "print(s.get_bool('estimator'), s.get_bool('alerts'), config.path() == "
            "os.environ['SWD_CONFIG'], os.path.getsize(os.environ['SWD_CONFIG']), rc != 0)"
            % os.path.join(VAULT, "src"))
    env = {k: v for k, v in os.environ.items() if not k.startswith("SWD_")}
    env.update(HOME=home)
    p = subprocess.run([sys.executable, "-c", code], env=env, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, timeout=20)
    self.assertEqual((p.returncode, p.stdout.strip(), p.stderr), (0, "False True True 0 True", ""))

  def test_an_ambient_config_or_model_command_is_replaced_too(self):
    code = ("import os, sys\nsys.path.insert(0, %r)\nimport swarmdeck.tests\n"
            "print(os.environ['SWD_CONFIG'] != '/real/swd.conf', "
            "os.environ['SWD_ESTIMATOR_CMD'] != '/real/claude')" % os.path.join(VAULT, "src"))
    env = dict(os.environ, SWD_CONFIG="/real/swd.conf", SWD_ESTIMATOR_CMD="/real/claude")
    p = subprocess.run([sys.executable, "-c", code], env=env, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, timeout=20)
    self.assertEqual((p.returncode, p.stdout.strip()), (0, "True True"), p.stderr)

  def test_no_args_usage_exit_2(self):
    code, out, err = self.swd()
    self.assertEqual(code, 2)
    self.assertIn("usage: swd", err)
    self.assertNotIn("Traceback", err)

  def test_unknown_subcommand(self):
    for sub in ("hooks", "bogus"):
      code, out, err = self.swd(sub)
      self.assertEqual(code, 2)
      self.assertEqual(len(err.strip().splitlines()), 1)
      self.assertIn("usage: swd", err)

  def test_main_in_process(self):
    with contextlib.redirect_stderr(io.StringIO()), mock.patch.object(cli, "_on_tty", return_value=False):
      self.assertEqual(cli.main([]), 2)
      self.assertEqual(cli.main(["nope"]), 2)

  def test_main_without_argv_reads_sys_argv_for_the_console_script(self):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), mock.patch.object(sys, "argv", ["swd", "--help"]):
      self.assertEqual(cli.main(), 0)
    self.assertIn("usage: swd", out.getvalue())

  def test_launcher_through_symlink(self):
    link = os.path.join(self.tmp, "linked", "swd")
    os.makedirs(os.path.dirname(link))
    os.symlink(SWD, link)
    link2 = os.path.join(self.tmp, "chain")
    os.symlink(link, link2)
    code, _, err = self.swd("emit", "--id", "s", "--event", "prompt", exe=link2)
    self.assertEqual((code, err), (0, ""))
    self.assertTrue(os.path.exists(self.agent_file("s")))

  def test_launcher_is_executable(self):
    self.assertTrue(os.access(SWD, os.X_OK))

  def test_catch_all_covers_emit_too(self):
    err = io.StringIO()
    with mock.patch("swarmdeck.cli.emit.run", side_effect=RuntimeError("boom\nline two")):
      with contextlib.redirect_stderr(err):
        self.assertEqual(cli.main(["emit", "--id", "a", "--event", "prompt"]), 1)
    self.assertEqual(err.getvalue().strip().splitlines(), ["swd emit: boom"])

  def test_catch_all_covers_subcommands(self):
    for sub in ("ls", "clear", "tick", "seen"):
      err = io.StringIO()
      with mock.patch.dict(cli._COMMANDS, {sub: mock.Mock(side_effect=OSError("disk"))}):
        with contextlib.redirect_stderr(err):
          self.assertEqual(cli.main([sub]), 1, sub)
      self.assertEqual(err.getvalue().strip().splitlines(), ["swd %s: disk" % sub])


class EmitCliTest(CliBase):
  def test_flags(self):
    self.emit("a", "prompt", "--pane", "%1", "--window", "@1", "--cwd", "/tmp/x")
    (rec,) = self.ls_json()["agents"]
    self.assertEqual((rec["id"], rec["state"], rec["pane"]), ("a", "running", "%1"))
    self.assertIsInstance(rec["ts"], float)

  def test_stdin_json(self):
    code, _, err = self.swd("emit", "-", stdin='{"id":"j","event":"wait","kind":"permission","pane":"%1"}')
    self.assertEqual((code, err), (0, ""))
    (rec,) = self.ls_json()["agents"]
    self.assertEqual((rec["state"], rec["kind"]), ("waiting", "permission"))

  def test_invalid_exit_2_no_traceback(self):
    code, _, err = self.swd("emit", "--id", "a", "--event", "nope")
    self.assertEqual(code, 2)
    self.assertNotIn("Traceback", err)
    self.assertEqual(len(err.strip().splitlines()), 1)

  def test_stale_dropped(self):
    self.emit("a", "prompt", "--ts", "100", "--pane", "%1")
    self.emit("a", "wait", "--ts", "50")
    self.assertEqual(self.ls_json()["agents"][0]["state"], "running")

  def test_no_traceback_from_hostile_stdin(self):
    for raw in ('{"id":"a","event":["x"]}', '{"id":"a","event":"prompt","ts":1' + "0" * 400 + "}",
                "[" * 100000):
      code, _, err = self.swd("emit", "-", stdin=raw)
      self.assertEqual(code, 2, raw[:40])
      self.assertNotIn("Traceback", err)
      self.assertEqual(len(err.strip().splitlines()), 1, err)

  def test_dash_flag_value_does_not_read_stdin(self):
    code, _, err = self.swd("emit", "--id", "a", "--event", "prompt", "--label", "-",
                            "--pane", "%1", stdin="{nope")
    self.assertEqual((code, err), (0, ""))
    self.assertEqual(self.ls_json()["agents"][0]["label"], "-")

  def test_tool_id_flag_stored(self):
    self.emit("a", "wait", "--tool-id", "t9", "--pane", "%1")
    self.assertEqual(self.ls_json()["agents"][0]["wait_tool"], "t9")


class LsTest(CliBase):
  def setUp(self):
    super().setUp()
    self.emit("top", "prompt", "--window", "@1", "--pane", "%1", "--cwd", "/tmp/proj")
    self.emit("sub1", "tool_start", "--parent", "top", "--tool", "Read")
    self.emit("solo", "wait", "--window", "@2", "--pane", "%2")
    self.emit("pulse-x", "prompt", "--headless", "--label", "pulse:x")

  def test_json_nests_and_groups(self):
    data = self.ls_json()
    self.assertEqual([a["id"] for a in data["agents"]], ["solo", "top"])
    top = [a for a in data["agents"] if a["id"] == "top"][0]
    self.assertEqual([s["id"] for s in top["subagents"]], ["sub1"])
    self.assertEqual([h["id"] for h in data["headless"]], ["pulse-x"])
    self.assertEqual(data["agents"][0]["subagents"], [])

  def test_text_lines(self):
    code, out, _ = self.swd("ls")
    self.assertEqual(code, 0)
    lines = out.splitlines()
    top = [l for l in lines if l.startswith("top")][0]
    for part in ("running", "@1/%1", "/tmp/proj"):
      self.assertIn(part, top)
    sub = [l for l in lines if "sub1" in l][0]
    self.assertTrue(sub.startswith("  "), repr(sub))
    self.assertGreater(lines.index(sub), lines.index(top))
    self.assertEqual(lines.index(sub), lines.index(top) + 1)
    head = [i for i, l in enumerate(lines) if "headless" in l.lower() and "pulse-x" not in l]
    self.assertTrue(head, out)
    self.assertGreater(lines.index([l for l in lines if "pulse-x" in l][0]), head[0])
    self.assertGreater(head[0], lines.index(sub))

  def test_no_pane_counts_as_headless(self):
    self.emit("nopane", "prompt")
    data = self.ls_json()
    self.assertIn("nopane", [h["id"] for h in data["headless"]])
    self.assertNotIn("nopane", [a["id"] for a in data["agents"]])

  def test_ended_agent_not_listed(self):
    self.emit("solo", "end")
    self.assertNotIn("solo", [a["id"] for a in self.ls_json()["agents"]])
    self.assertNotIn("solo", self.swd("ls")[1])

  def test_empty_store(self):
    shutil.rmtree(self.root)
    code, out, _ = self.swd("ls")
    self.assertEqual(code, 0)
    self.assertEqual(out.strip(), "")
    self.assertEqual(self.ls_json()["agents"], [])
    self.assertEqual(self.ls_json()["version"], 1)
    self.assertFalse(os.path.exists(self.root))


class ConcurrencyTest(CliBase):
  def test_parallel_emits_lose_no_update(self):
    n = 8
    env = self.base_env()
    procs = [subprocess.Popen([SWD, "emit", "--id", "a", "--event", "tool_start",
                               "--tool", "Bash", "--pane", "%1"], env=env)
             for _ in range(n)]
    for p in procs:
      self.assertEqual(p.wait(timeout=30), 0)
    self.assertEqual(self.ls_json()["agents"][0]["ticks"], n)


class InProcessBase(CliBase):
  """cmd_* run in this process against a temp state dir."""
  def setUp(self):
    super().setUp()
    p = mock.patch.dict(os.environ, {"SWD_STATE_DIR": self.root})
    p.start()
    self.addCleanup(p.stop)
    for k in TMUX_ENV:
      os.environ.pop(k, None)

  def rec(self, id, **kw):
    r = {"id": id, "state": "running", "ts": time.time(), "pane": "%1"}
    r.update(kw)
    return r


class ClearTest(CliBase):
  def test_clear_one_and_its_subagents(self):
    self.emit("a", "prompt", "--pane", "%1")
    self.emit("a-sub", "prompt", "--parent", "a")
    self.emit("b", "prompt", "--pane", "%2")
    code, _, _ = self.swd("clear", "a")
    self.assertEqual(code, 0)
    self.assertEqual([r["id"] for r in self.ls_json()["agents"]], ["b"])

  def test_clear_all(self):
    self.emit("a", "prompt")
    self.emit("h", "prompt", "--headless")
    self.assertEqual(self.swd("clear", "--all")[0], 0)
    data = self.ls_json()
    self.assertEqual((data["agents"], data["headless"]), ([], []))

  def test_clear_missing_id_ok(self):
    self.assertEqual(self.swd("clear", "ghost")[0], 0)

  def test_clear_needs_target(self):
    code, _, err = self.swd("clear")
    self.assertEqual(code, 2)
    self.assertIn("usage", err)


class ClearLockTest(InProcessBase):
  def test_clear_waits_for_the_agent_lock(self):
    store.save(self.rec("a"))
    entered, release = threading.Event(), threading.Event()

    def slow(rec):
      entered.set()
      release.wait(5)
      return rec

    holder = threading.Thread(target=store.update, args=("a", slow))
    holder.start()
    self.addCleanup(holder.join)
    self.addCleanup(release.set)
    self.assertTrue(entered.wait(5))
    clearer = threading.Thread(target=cli.cmd_clear, args=(["a"],))
    clearer.start()
    clearer.join(0.3)
    self.assertTrue(clearer.is_alive(), "clear must wait for the lock")
    self.assertIsNotNone(store.load("a"))
    release.set()
    holder.join(5)
    clearer.join(5)
    self.assertIsNone(store.load("a"))


class TickLostUpdateTest(InProcessBase):
  def snapshot_tick(self, snapshot):
    # tick sees `snapshot` while the store already holds something newer
    with mock.patch("swarmdeck.cli.store.load_all", return_value=snapshot):
      self.assertEqual(cli.cmd_tick([]), 0)

  def test_quiet_pass_does_not_overwrite_a_newer_record(self):
    old = self.rec("a", ts=time.time() - 3600)
    store.save(self.rec("a", tool="Bash", ticks=3))
    self.snapshot_tick([old])
    cur = store.load("a")
    self.assertEqual((cur["state"], cur.get("ticks")), ("running", 3))

  def test_quiet_pass_still_applies(self):
    store.save(self.rec("a", ts=time.time() - 3600))
    cli.cmd_tick([])
    self.assertEqual(store.load("a")["state"], "quiet")

  def test_reap_skips_a_record_that_changed_since_the_scan(self):
    dead = self.rec("a", pid=2 ** 31 - 1, pane="%1")
    store.save(self.rec("a", pid=os.getpid()))
    with mock.patch("swarmdeck.cli._pid_alive", return_value=False):
      self.snapshot_tick([dead])
    self.assertEqual(store.load("a")["pid"], os.getpid())

  def test_reap_still_removes_an_unchanged_dead_record(self):
    store.save(self.rec("a", pid=2 ** 31 - 1))
    with mock.patch("swarmdeck.cli._pid_alive", return_value=False):
      cli.cmd_tick([])
    self.assertIsNone(store.load("a"))

  def test_purge_skips_a_tombstone_revived_since_the_scan(self):
    gone = {"id": "a", "state": "gone", "ts": time.time() - 3600}
    store.save(self.rec("a", state="spawned"))
    self.snapshot_tick([gone])
    self.assertEqual(store.load("a")["state"], "spawned")


class TickPidTest(InProcessBase):
  def test_huge_stored_pid_does_not_fail_tick(self):
    store.save(self.rec("a", pid=2 ** 70))
    store.save(self.rec("b", pid=os.getpid()))
    self.assertEqual(cli.cmd_tick([]), 0)
    self.assertEqual([r["id"] for r in store.load_all()], ["a", "b"])

  def test_pid_alive_unknown_on_bad_values(self):
    for pid in (2 ** 70, -(2 ** 70), "x", None):
      self.assertIsNot(cli._pid_alive(pid), False, pid)

  def test_pid_alive_still_reports_dead(self):
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait(timeout=30)
    self.assertFalse(cli._pid_alive(p.pid))
    self.assertTrue(cli._pid_alive(os.getpid()))


class TickLocksTest(InProcessBase):
  def lock(self, id, age):
    d = store._ensure_dir()
    p = os.path.join(d, "." + id + ".lock")
    open(p, "w").close()
    t = time.time() - age
    os.utime(p, (t, t))
    return p

  def test_tick_removes_old_orphan_lock(self):
    p = self.lock("ghost", 7200)
    cli.cmd_tick([])
    self.assertFalse(os.path.exists(p))

  def test_tick_keeps_lock_of_live_record(self):
    store.save(self.rec("a"))
    p = self.lock("a", 7200)
    cli.cmd_tick([])
    self.assertTrue(os.path.exists(p))


class TickEstimatorFilesTest(InProcessBase):
  """The estimator's lock and spawn-marker files go when their agent record is gone."""

  def edir(self):
    d = os.path.join(store.state_root(), "estimator")
    os.makedirs(d, exist_ok=True)
    return d

  def make(self, name, age=0):
    p = os.path.join(self.edir(), name)
    open(p, "w").close()
    t = time.time() - age
    os.utime(p, (t, t))
    return p

  def test_files_of_a_vanished_agent_are_swept(self):
    a, b = self.make("ghost.lock"), self.make("ghost.spawn")
    cli.cmd_tick([])
    self.assertFalse(os.path.exists(a))
    self.assertFalse(os.path.exists(b))

  def test_files_of_a_live_agent_stay(self):
    store.save(self.rec("a"))
    a, b = self.make("a.lock", 7200), self.make("a.spawn", 1)
    cli.cmd_tick([])
    self.assertTrue(os.path.exists(a))
    self.assertTrue(os.path.exists(b))

  def test_a_stale_spawn_marker_goes_even_for_a_live_agent(self):
    store.save(self.rec("a"))
    old, fresh = self.make("a.spawn", 61), self.make("b.spawn", 5)
    store.save(self.rec("b"))
    cli.cmd_tick([])
    self.assertFalse(os.path.exists(old))
    self.assertTrue(os.path.exists(fresh))

  def test_a_lock_someone_holds_is_not_swept(self):
    import fcntl
    p = self.make("ghost.lock")
    fd = os.open(p, os.O_RDWR)
    self.addCleanup(os.close, fd)
    fcntl.flock(fd, fcntl.LOCK_EX)
    cli.cmd_tick([])
    self.assertTrue(os.path.exists(p))

  def test_odd_names_and_a_missing_directory_are_fine(self):
    cli.cmd_tick([])  # no estimator directory at all
    keep = self.make("notes.txt")
    self.make("x.lock.bak")
    cli.cmd_tick([])
    self.assertTrue(os.path.exists(keep))

  def test_the_names_match_the_estimators(self):
    from swarmdeck import estimator
    store.save(self.rec("agent/1"))
    live = [estimator._lock_path("agent/1"), estimator._spawn_path("agent/1")]
    dead = [estimator._lock_path("gone/2"), estimator._spawn_path("gone/2")]
    os.makedirs(os.path.dirname(live[0]), exist_ok=True)
    for p in live + dead:
      open(p, "w").close()
    cli.cmd_tick([])
    self.assertEqual([os.path.exists(p) for p in live + dead], [True, True, False, False])


class TickTest(CliBase):
  def test_old_running_goes_quiet(self):
    old = str(time.time() - 3600)
    self.emit("old", "prompt", "--ts", old, "--pane", "%1")
    self.emit("new", "prompt", "--pane", "%2")
    self.emit("busy", "tool_start", "--tool", "Bash", "--ts", old, "--pane", "%3")
    self.assertEqual(self.swd("tick")[0], 0)
    st = {a["id"]: a["state"] for a in self.ls_json()["agents"]}
    self.assertEqual(st, {"old": "quiet", "new": "running", "busy": "running"})

  def test_dead_pid_reaped_live_pid_kept(self):
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait(timeout=30)
    self.emit("dead", "prompt", "--pid", str(p.pid), "--pane", "%1")
    self.emit("live", "prompt", "--pid", str(os.getpid()), "--pane", "%2")
    self.emit("nopid", "prompt", "--pane", "%3")
    self.emit("dead-sub", "prompt", "--parent", "dead")
    self.assertEqual(self.swd("tick")[0], 0)
    ids = [a["id"] for a in self.ls_json()["agents"]]
    self.assertEqual(ids, ["live", "nopid"])
    self.assertFalse(os.path.exists(self.agent_file("dead-sub")))

  def test_panes_treated_unknown(self):
    self.emit("a", "prompt", "--pane", "%99")
    self.swd("tick")
    self.assertEqual(len(self.ls_json()["agents"]), 1)

  def test_old_tombstone_purged(self):
    self.emit("a", "prompt", "--ts", str(time.time() - 7200))
    self.emit("a", "end", "--ts", str(time.time() - 3600))
    self.swd("tick")
    self.assertFalse(os.path.exists(self.agent_file("a")))

  def test_fresh_tombstone_kept_so_late_events_drop(self):
    self.emit("a", "prompt", "--pane", "%1")
    self.emit("a", "end")
    self.swd("tick")
    self.emit("a", "tool_end", "--ts", str(time.time() - 1))
    self.assertEqual(self.ls_json()["agents"], [])

  def test_tick_empty_store_silent(self):
    code, out, err = self.swd("tick")
    self.assertEqual((code, out, err), (0, "", ""))


def tmux(*args):
  p = subprocess.run(["tmux", "-L", SOCK] + list(args), stdin=subprocess.DEVNULL,
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                     universal_newlines=True, timeout=10)
  return p.returncode, p.stdout, p.stderr


@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class TickTmuxTest(CliBase):
  """tick asks the throwaway server which panes exist."""

  def setUp(self):
    super().setUp()
    tmux("kill-server")

    def cleanup():
      tmux("kill-server")
      try:
        os.unlink(os.path.join(os.environ.get("TMUX_TMPDIR") or "/tmp", "tmux-%d" % os.getuid(), SOCK))
      except OSError:
        pass
    self.addCleanup(cleanup)
    rc, _, err = start_server(tmux, "-f", "/dev/null", "new-session", "-d", "-s", "t", "-x", "100", "-y", "30")
    self.assertEqual(rc, 0, err)
    self.p0 = tmux("list-panes", "-a", "-F", "#{pane_id}")[1].split()[0]
    self.p1 = tmux("new-window", "-d", "-P", "-F", "#{pane_id}")[1].strip()
    self.env = {"SWD_TMUX_SOCKET": SOCK}

  def emit_tmux(self, id, event, *extra):
    code, _, err = self.swd("emit", "--id", id, "--event", event, *extra, env=self.env)
    self.assertEqual((code, err), (0, ""))

  def ids(self):
    return [a["id"] for a in self.ls_json()["agents"]]

  def test_an_agent_whose_pane_was_killed_is_reaped_with_its_subagents(self):
    self.emit_tmux("keep", "prompt", "--pane", self.p0)
    self.emit_tmux("gone", "prompt", "--pane", self.p1)
    self.emit_tmux("gone-sub", "prompt", "--parent", "gone")
    self.assertEqual(sorted(self.ids()), ["gone", "keep"])
    tmux("kill-pane", "-t", self.p1)
    self.assertEqual(self.swd("tick", env=self.env)[0], 0)
    self.assertEqual(self.ids(), ["keep"])
    self.assertFalse(os.path.exists(self.agent_file("gone-sub")))
    # and the pill no longer counts it
    self.assertEqual(tmux("show", "-pv", "-t", self.p0, "@swd_id")[1].strip(), "keep")

  def test_after_a_restart_an_old_servers_agent_goes_though_its_pane_id_is_reused(self):
    def env():
      path, pid = tmux("display", "-p", "-t", tmux("list-panes", "-a", "-F", "#{pane_id}")[1].split()[0],
                       "#{socket_path} #{pid}")[1].split()
      return dict(self.env, TMUX="%s,%s,0" % (path, pid))
    old = env()
    self.assertEqual(self.swd("emit", "--id", "ghost", "--event", "prompt", "--pane", self.p0, env=old)[0], 0)
    tmux("kill-server")
    rc, _, err = start_server(tmux, "-f", "/dev/null", "new-session", "-d", "-s", "t", "-x", "100", "-y", "30")
    self.assertEqual(rc, 0, err)
    self.assertEqual(tmux("list-panes", "-a", "-F", "#{pane_id}")[1].split()[0], self.p0)
    new = env()
    self.assertNotEqual(old["TMUX"], new["TMUX"])
    self.assertEqual(self.swd("tick", env=new)[0], 0)
    self.assertEqual(self.ids(), [])

  def test_a_tick_right_after_a_run_still_reaps_a_just_killed_pane(self):
    self.emit_tmux("keep", "prompt", "--pane", self.p0)
    self.emit_tmux("gone", "prompt", "--pane", self.p1)
    self.assertEqual(self.swd("tick", env=self.env)[0], 0)
    tmux("kill-pane", "-t", self.p1)
    t0 = time.time()
    self.assertEqual(self.swd("tick", env=self.env)[0], 0)
    self.assertLess(time.time() - t0, 3)
    self.assertEqual(self.ids(), ["keep"])

  def test_a_pane_that_exists_is_not_reaped(self):
    self.emit_tmux("a", "prompt", "--pane", self.p1)
    self.swd("tick", env=self.env)
    self.assertEqual(self.ids(), ["a"])

  def test_unreadable_tmux_means_unknown_and_never_reaps(self):
    self.emit("a", "prompt", "--pane", "%77")
    code, out, err = self.swd("tick", env={"SWD_TMUX_SOCKET": SOCK + "-absent"})
    self.assertEqual((code, out, err), (0, "", ""))
    self.assertEqual(self.ids(), ["a"])

  def test_tick_repairs_a_stale_option_and_a_second_tick_does_nothing(self):
    self.emit_tmux("a", "prompt", "--pane", self.p1)
    tmux("set-option", "-p", "-t", self.p1, "@swd_state", "bogus")
    self.swd("tick", env=dict(self.env, SWD_TICK_GAP="0"))
    self.assertEqual(tmux("show", "-pv", "-t", self.p1, "@swd_state")[1].strip(), "running")


@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class TwoServersTest(CliBase):
  """One state dir, two tmux servers whose pane ids collide."""
  SOCK_B = SOCK + "-b"

  def setUp(self):
    super().setUp()
    for sock in (SOCK, self.SOCK_B):
      self.addCleanup(self.drop, sock)
      self.srv(sock, "kill-server")
      rc, _, err = start_server(self.srv, sock, "-f", "/dev/null", "new-session", "-d", "-s", "t", "-x", "100", "-y", "30")
      self.assertEqual(rc, 0, err)
    self.srv(self.SOCK_B, "new-window", "-d")
    self.pa = self.panes(SOCK)
    self.pb = self.panes(self.SOCK_B)

  @staticmethod
  def srv(sock, *args):
    p = subprocess.run(["tmux", "-L", sock] + list(args), stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True, timeout=10)
    return p.returncode, p.stdout, p.stderr

  def drop(self, sock):
    self.srv(sock, "kill-server")
    try:
      os.unlink(os.path.join(os.environ.get("TMUX_TMPDIR") or "/tmp", "tmux-%d" % os.getuid(), sock))
    except OSError:
      pass

  def panes(self, sock):
    return self.srv(sock, "list-panes", "-a", "-F", "#{pane_id}")[1].split()

  def at(self, sock, id, pane, *extra):
    self.emit(id, "prompt", "--pane", pane, *extra, env={"SWD_TMUX_SOCKET": sock})

  def stored(self):
    return sorted(f[:-5] for f in os.listdir(os.path.join(self.root, "agents")) if f.endswith(".json"))

  def swd_id(self, sock, pane):
    return self.srv(sock, "show", "-pv", "-t", pane, "@swd_id")[1].strip()

  def test_a_tick_on_one_server_neither_reaps_nor_publishes_the_others_agents(self):
    self.assertEqual((self.pa[0], self.pb[0]), ("%0", "%0"))
    self.at(SOCK, "a", "%0", "--ts", "1")
    self.at(self.SOCK_B, "b", "%0", "--ts", "2")
    self.at(self.SOCK_B, "c", "%1", "--ts", "3")  # a pane that server A does not have
    self.emit("nopane", "prompt", "--ts", "4")  # no socket: matches both (back-compat)
    self.emit("a-sub", "prompt", "--parent", "a", "--ts", "5")
    self.emit("c-sub", "prompt", "--parent", "c", "--ts", "6")
    self.assertEqual(self.swd("tick", env={"SWD_TMUX_SOCKET": SOCK})[0], 0)
    self.assertEqual(self.stored(), ["a", "a-sub", "b", "c", "c-sub", "nopane"])
    self.assertEqual(self.swd_id(SOCK, "%0"), "a")
    self.assertEqual(self.swd_id(self.SOCK_B, "%0"), "b")
    self.assertEqual(self.swd_id(self.SOCK_B, "%1"), "c")
    # and a pane that really died on its own server is still reaped there
    self.srv(self.SOCK_B, "kill-pane", "-t", "%1")
    self.swd("tick", env={"SWD_TMUX_SOCKET": self.SOCK_B, "SWD_TICK_GAP": "0"})
    self.assertEqual(self.stored(), ["a", "a-sub", "b", "nopane"])


class TickBurstTest(InProcessBase):
  """Closing a session fires one tick per window."""

  def setUp(self):
    super().setUp()
    self.runs = 0
    self.real = cli._tick_work
    self.mid_run = None

  def counting(self, delay=0.05):
    def work():
      self.runs += 1
      if self.mid_run:
        self.mid_run(self.runs)
      time.sleep(delay)
      self.real()
    p = mock.patch.object(cli, "_tick_work", work)
    p.start()
    self.addCleanup(p.stop)

  def burst(self, n=10):
    barrier = threading.Barrier(n)
    codes = []

    def go():
      barrier.wait()
      codes.append(cli.cmd_tick([]))
    threads = [threading.Thread(target=go) for _ in range(n)]
    for t in threads:
      t.start()
    for t in threads:
      t.join(20)
    return codes

  def test_ten_concurrent_ticks_do_at_most_two_runs_and_the_final_state_is_right(self):
    self.counting()
    store.save(self.rec("old", ts=time.time() - 3600))
    store.save(self.rec("fresh"))
    codes = self.burst(10)
    self.assertEqual(codes, [0] * 10)
    self.assertIn(self.runs, (1, 2))
    self.assertEqual({r["id"]: r["state"] for r in store.load_all()},
                     {"old": "quiet", "fresh": "running"})

  def test_a_request_that_arrives_during_a_run_gets_one_more_pass(self):
    self.counting(delay=0)
    store.save(self.rec("a"))

    def mid(n):
      if n == 1:
        t = threading.Thread(target=lambda: self.assertEqual(cli.cmd_tick([]), 0))
        t.start()
        t.join(10)
        # state that changed after the first pass began
        store.save(self.rec("late", ts=time.time() - 3600))
    self.mid_run = mid
    cli.cmd_tick([])
    self.assertEqual(self.runs, 2)
    self.assertEqual(store.load("late")["state"], "quiet")
    self.assertFalse(os.path.exists(os.path.join(self.root, ".tick.pending")))

  def test_requests_during_the_rerun_do_not_loop_forever(self):
    self.counting(delay=0)

    def mid(n):
      t = threading.Thread(target=cli.cmd_tick, args=([],))
      t.start()
      t.join(10)
    self.mid_run = mid
    cli.cmd_tick([])
    self.assertEqual(self.runs, 2)

  def test_a_request_inside_the_gap_is_served_when_it_ends(self):
    self.counting(delay=0)
    os.environ["SWD_TICK_GAP"] = "0.4"
    self.addCleanup(os.environ.pop, "SWD_TICK_GAP", None)
    cli.cmd_tick([])
    t0 = time.time()
    cli.cmd_tick([])
    self.assertEqual(self.runs, 2)
    self.assertGreaterEqual(time.time() - t0, 0.3)
    self.assertFalse(os.path.exists(os.path.join(self.root, ".tick.pending")))

  def test_a_request_inside_the_gap_is_covered_by_a_run_that_happens_meanwhile(self):
    self.counting(delay=0)
    cli.cmd_tick([])
    pending = os.path.join(self.root, ".tick.pending")
    slept = []

    def someone_ran(secs):
      # another tick took the lock, cleared the request and ran while we slept
      slept.append(secs)
      self.assertTrue(os.path.exists(pending))
      os.unlink(pending)
    with mock.patch.object(cli.time, "sleep", someone_ran):
      cli.cmd_tick([])
    self.assertEqual((len(slept), self.runs), (1, 1))

  def test_the_gap_is_clamped_and_a_non_finite_one_is_the_default(self):
    for raw, want in (("99", 10.0), ("-3", 0.0), ("0.5", 0.5), ("nan", cli.TICK_GAP),
                      ("inf", cli.TICK_GAP), ("-inf", cli.TICK_GAP), ("abc", cli.TICK_GAP),
                      ("", cli.TICK_GAP)):
      with mock.patch.dict(os.environ, {"SWD_TICK_GAP": raw}):
        self.assertEqual(cli._tick_gap(), want, raw)
    with mock.patch.dict(os.environ):
      os.environ.pop("SWD_TICK_GAP", None)
      self.assertEqual(cli._tick_gap(), cli.TICK_GAP)

  def test_the_gap_is_configurable_and_zero_turns_it_off(self):
    self.counting(delay=0)
    os.environ["SWD_TICK_GAP"] = "0"
    self.addCleanup(os.environ.pop, "SWD_TICK_GAP", None)
    cli.cmd_tick([])
    cli.cmd_tick([])
    self.assertEqual(self.runs, 2)

  def test_an_old_stamp_does_not_block(self):
    self.counting(delay=0)
    cli.cmd_tick([])
    with open(os.path.join(self.root, ".tick.stamp"), "w") as f:
      f.write(repr(time.time() - 5))
    cli.cmd_tick([])
    self.assertEqual(self.runs, 2)

  def test_a_stamp_from_the_future_does_not_block(self):
    self.counting(delay=0)
    cli.cmd_tick([])
    with open(os.path.join(self.root, ".tick.stamp"), "w") as f:
      f.write(repr(time.time() + 1000))
    cli.cmd_tick([])
    self.assertEqual(self.runs, 2)

  def test_a_garbage_stamp_does_not_block(self):
    self.counting(delay=0)
    cli.cmd_tick([])
    with open(os.path.join(self.root, ".tick.stamp"), "w") as f:
      f.write("nonsense")
    cli.cmd_tick([])
    self.assertEqual(self.runs, 2)

  def test_the_stamp_is_0600_and_an_old_0644_one_is_put_right(self):
    self.counting(delay=0)
    self.addCleanup(os.umask, os.umask(0o022))
    os.environ["SWD_TICK_GAP"] = "0"
    self.addCleanup(os.environ.pop, "SWD_TICK_GAP", None)
    stamp = os.path.join(self.root, ".tick.stamp")
    cli.cmd_tick([])
    self.assertEqual(stat.S_IMODE(os.stat(stamp).st_mode), 0o600)
    os.chmod(stamp, 0o644)
    cli.cmd_tick([])
    self.assertEqual((self.runs, stat.S_IMODE(os.stat(stamp).st_mode)), (2, 0o600))
    for d, _, files in os.walk(self.root):
      for n in files:
        mode = stat.S_IMODE(os.stat(os.path.join(d, n)).st_mode)
        self.assertEqual(mode & 0o077, 0, (n, oct(mode)))

  def test_a_lock_that_cannot_be_taken_still_ticks(self):
    self.counting(delay=0)
    with mock.patch("swarmdeck.cli.fcntl.flock", side_effect=OSError(errno.EIO, "io")):
      self.assertEqual(cli.cmd_tick([]), 0)
    self.assertEqual(self.runs, 1)

  def test_an_unwritable_state_root_still_ticks(self):
    self.counting(delay=0)
    with mock.patch("swarmdeck.cli.store._ensure_dir", side_effect=OSError(errno.EROFS, "ro")):
      self.assertEqual(cli.cmd_tick([]), 0)
    self.assertEqual(self.runs, 1)

  def test_ten_tick_processes_leave_the_final_state(self):
    store.save(self.rec("old", ts=time.time() - 3600))
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait(timeout=30)
    store.save(self.rec("dead", pid=dead.pid))
    env = self.base_env()
    procs = [subprocess.Popen([SWD, "tick"], env=env) for _ in range(10)]
    self.assertEqual([p.wait(timeout=30) for p in procs], [0] * 10)
    self.assertEqual({r["id"]: r["state"] for r in store.load_all()}, {"old": "quiet"})


class SeenTest(CliBase):
  def test_seen_clears_done_on_that_pane_only(self):
    self.emit("a", "prompt", "--pane", "%1", "--ts", "1")
    self.emit("a", "done", "--ts", "2")
    self.emit("b", "prompt", "--pane", "%2", "--ts", "1")
    self.emit("b", "done", "--ts", "2")
    self.emit("c", "prompt", "--pane", "%1", "--ts", "1")
    code, _, err = self.swd("seen", "--pane", "%1")
    self.assertEqual((code, err), (0, ""))
    st = {a["id"]: a["state"] for a in self.ls_json()["agents"]}
    self.assertEqual(st, {"a": "idle", "b": "done", "c": "running"})

  def test_seen_clears_error_too(self):
    self.emit("a", "prompt", "--pane", "%1", "--ts", "1")
    self.emit("a", "error", "--ts", "2")
    self.swd("seen", "--pane", "%1")
    self.assertEqual(self.ls_json()["agents"][0]["state"], "idle")

  def test_seen_needs_pane(self):
    code, _, err = self.swd("seen")
    self.assertEqual(code, 2)
    self.assertIn("usage", err)

  def test_seen_unknown_pane_ok(self):
    self.assertEqual(self.swd("seen", "--pane", "%404")[0], 0)


class FormatTest(unittest.TestCase):
  def test_age(self):
    self.assertEqual(cli.fmt_age(5), "5s")
    self.assertEqual(cli.fmt_age(125), "2m")
    self.assertEqual(cli.fmt_age(7300), "2h")
    self.assertEqual(cli.fmt_age(200000), "2d")
    self.assertEqual(cli.fmt_age(-3), "0s")

  def test_short_cwd(self):
    home = os.path.expanduser("~")
    self.assertEqual(cli.short_cwd(home + "/x"), "~/x")
    self.assertEqual(cli.short_cwd(None), "-")
    self.assertLessEqual(len(cli.short_cwd("/a/very/long/path/to/some/deep/project/dir")), 30)


if __name__ == "__main__":
  unittest.main()
