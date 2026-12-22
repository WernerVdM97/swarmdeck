import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

SRC = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, SRC)

from swarmdeck import emit, store, tmuxio  # noqa: E402
from swarmdeck.tests.tmuxharness import start_server  # noqa: E402

SOCK = "swdtest-p16-emit-%d" % os.getpid()
HAVE_TMUX = shutil.which("tmux") is not None
TMUX_ENV = ("TMUX", "TMUX_PANE", "SWD_TMUX_SOCKET")


def run(argv, stdin=None, publish=None):
  err = io.StringIO()
  with contextlib.redirect_stderr(err):
    code = emit.run(argv, stdin=io.StringIO(stdin) if stdin is not None else None,
                    publish=publish)
  return code, err.getvalue()


class EmitBase(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest")
    self.root = os.path.join(self.tmp, "state")
    p = mock.patch.dict(os.environ, {"SWD_STATE_DIR": self.root})
    p.start()
    self.addCleanup(p.stop)
    # never reach a real tmux server (the live one, when the suite runs inside tmux)
    for k in TMUX_ENV:
      os.environ.pop(k, None)
    self.addCleanup(shutil.rmtree, self.tmp, True)


class ParseArgsTest(unittest.TestCase):
  def test_flags_become_fields(self):
    ev = emit.parse_args(["--id", "a1", "--event", "spawn", "--ts", "12.5",
                          "--pane", "%3", "--pid", "42", "--window", "@1",
                          "--cwd", "/x", "--parent", "p", "--tool", "Bash",
                          "--kind", "permission", "--label", "pulse:x"])
    self.assertEqual(ev, {"id": "a1", "event": "spawn", "ts": 12.5, "pane": "%3",
                          "pid": 42, "window": "@1", "cwd": "/x", "parent": "p",
                          "tool": "Bash", "kind": "permission", "label": "pulse:x"})

  def test_equals_form_and_headless_boolean(self):
    ev = emit.parse_args(["--id=a1", "--event=prompt", "--headless"])
    self.assertEqual(ev["id"], "a1")
    self.assertIs(ev["headless"], True)

  def test_progress_numeric_or_text(self):
    self.assertEqual(emit.parse_args(["--progress", "0.5"])["progress"], 0.5)
    self.assertEqual(emit.parse_args(["--progress", "3/7"])["progress"], "3/7")

  def test_unknown_flag_is_usage_error(self):
    with self.assertRaises(emit.UsageError):
      emit.parse_args(["--bogus", "1"])

  def test_missing_value_is_usage_error(self):
    with self.assertRaises(emit.UsageError):
      emit.parse_args(["--id"])

  def test_bad_pid_and_ts(self):
    with self.assertRaises(emit.UsageError):
      emit.parse_args(["--pid", "abc"])
    with self.assertRaises(emit.UsageError):
      emit.parse_args(["--ts", "soon"])

  def test_positional_is_usage_error(self):
    with self.assertRaises(emit.UsageError):
      emit.parse_args(["stray"])

  def test_tool_id_flag_both_spellings(self):
    self.assertEqual(emit.parse_args(["--tool-id", "t1"]), {"tool_id": "t1"})
    self.assertEqual(emit.parse_args(["--tool_id=t2"]), {"tool_id": "t2"})


class StdinMarkerTest(unittest.TestCase):
  class NoRead(object):
    def read(self):
      raise AssertionError("stdin must not be read")

  def test_dash_as_flag_value_is_not_the_marker(self):
    ev = emit.build_event(["--id", "a", "--event", "prompt", "--label", "-", "--pane", "%1"],
                          stdin=self.NoRead())
    self.assertEqual((ev["label"], ev["pane"]), ("-", "%1"))

  def test_dash_after_equals_flag_still_marker(self):
    ev = emit.build_event(["--label=x", "-", "--event", "wait"],
                          stdin=io.StringIO('{"id":"j","event":"spawn"}'))
    self.assertEqual((ev["id"], ev["event"], ev["label"]), ("j", "wait", "x"))

  def test_dash_after_boolean_flag_is_marker(self):
    ev = emit.build_event(["--headless", "-"], stdin=io.StringIO('{"id":"j","event":"spawn"}'))
    self.assertEqual((ev["id"], ev["headless"]), ("j", True))


class EmitRunTest(EmitBase):
  def test_flags_create_record(self):
    code, err = run(["--id", "a1", "--event", "prompt", "--ts", "10", "--pane", "%1"])
    self.assertEqual((code, err), (0, ""))
    rec = store.load("a1")
    self.assertEqual((rec["state"], rec["ts"], rec["pane"]), ("running", 10, "%1"))

  def test_stdin_json(self):
    obj = {"id": "j1", "event": "spawn", "ts": 5, "cwd": "/w", "pid": 7}
    code, _ = run(["-"], stdin=json.dumps(obj))
    self.assertEqual(code, 0)
    rec = store.load("j1")
    self.assertEqual((rec["state"], rec["cwd"], rec["pid"]), ("spawned", "/w", 7))

  def test_flags_override_stdin(self):
    code, _ = run(["-", "--event", "wait"], stdin='{"id":"j","event":"spawn","ts":1}')
    self.assertEqual(code, 0)
    self.assertEqual(store.load("j")["state"], "waiting")

  def test_ts_stamped_when_absent(self):
    with mock.patch("swarmdeck.emit.time.time", return_value=1234.5):
      run(["--id", "a", "--event", "prompt"])
    self.assertEqual(store.load("a")["ts"], 1234.5)

  def test_stale_event_dropped(self):
    run(["--id", "a", "--event", "prompt", "--ts", "20"])
    code, _ = run(["--id", "a", "--event", "wait", "--ts", "10"])
    self.assertEqual(code, 0)
    rec = store.load("a")
    self.assertEqual((rec["state"], rec["ts"]), ("running", 20))

  def test_ignored_event_does_not_create(self):
    code, _ = run(["--id", "a", "--event", "seen", "--ts", "1"])
    self.assertEqual(code, 0)
    self.assertIsNone(store.load("a"))

  def test_end_removes_or_tombstones(self):
    run(["--id", "a", "--event", "prompt", "--ts", "1"])
    run(["--id", "a", "--event", "end", "--ts", "2"])
    rec = store.load("a")
    self.assertTrue(rec is None or rec["state"] == "gone", rec)
    self.assertEqual(emit.live(store.load_all()), [])

  def test_late_event_after_end_does_not_resurrect(self):
    run(["--id", "a", "--event", "prompt", "--ts", "1"])
    run(["--id", "a", "--event", "end", "--ts", "5"])
    run(["--id", "a", "--event", "tool_end", "--ts", "3"])
    self.assertEqual(emit.live(store.load_all()), [])

  def test_concurrent_update_is_not_lost(self):
    run(["--id", "a", "--event", "prompt", "--ts", "1"])
    entered, release = threading.Event(), threading.Event()

    def slow(rec):
      entered.set()
      release.wait(5)
      return dict(rec, mark=1)

    holder = threading.Thread(target=store.update, args=("a", slow))
    holder.start()
    self.addCleanup(holder.join)
    self.addCleanup(release.set)
    self.assertTrue(entered.wait(5))
    emitter = threading.Thread(
      target=run, args=(["--id", "a", "--event", "tool_start", "--tool", "Bash", "--ts", "5"],))
    emitter.start()
    emitter.join(0.3)
    self.assertTrue(emitter.is_alive(), "emit must wait for the agent lock")
    release.set()
    holder.join(5)
    emitter.join(5)
    rec = store.load("a")
    self.assertEqual((rec.get("mark"), rec.get("tool"), rec.get("ticks")), (1, "Bash", 1))

  def test_publish_excludes_tombstones(self):
    run(["--id", "a", "--event", "prompt", "--ts", "1"])
    run(["--id", "b", "--event", "prompt", "--ts", "1"])
    seen = []
    run(["--id", "a", "--event", "end", "--ts", "2"], publish=seen.append)
    self.assertEqual([r["id"] for r in seen[0]], ["b"])

  def test_tool_flow(self):
    run(["--id", "a", "--event", "tool_start", "--tool", "Bash", "--ts", "1"])
    self.assertEqual(store.load("a")["tool"], "Bash")
    run(["--id", "a", "--event", "tool_end", "--ts", "2"])
    self.assertNotIn("tool", store.load("a"))

  def test_publish_called_with_all_records(self):
    run(["--id", "a", "--event", "prompt", "--ts", "1"])
    seen = []
    run(["--id", "b", "--event", "prompt", "--ts", "2"], publish=seen.append)
    self.assertEqual(len(seen), 1)
    self.assertEqual([r["id"] for r in seen[0]], ["a", "b"])

  def test_publish_not_called_for_stale(self):
    run(["--id", "a", "--event", "prompt", "--ts", "5"])
    seen = []
    run(["--id", "a", "--event", "wait", "--ts", "1"], publish=seen.append)
    self.assertEqual(seen, [])

  def test_publish_failure_is_swallowed(self):
    def boom(records):
      raise RuntimeError("tmux gone")
    code, _ = run(["--id", "a", "--event", "prompt", "--ts", "1"], publish=boom)
    self.assertEqual(code, 0)
    self.assertEqual(store.load("a")["state"], "running")

  def test_publish_errors_never_change_exit_code(self):
    for exc in (RuntimeError("x"), OSError("y"), ValueError(), RecursionError()):
      def boom(records, exc=exc):
        raise exc
      code, err = run(["--id", "a", "--event", "prompt", "--ts", "1"], publish=boom)
      self.assertEqual((code, err), (0, ""), repr(exc))
    with mock.patch("swarmdeck.emit.store.load_all", side_effect=OSError("gone")):
      code, err = run(["--id", "a", "--event", "wait", "--ts", "2"])
    self.assertEqual((code, err), (0, ""))
    self.assertEqual(store.load("a")["state"], "waiting")

  def test_safe_publish_swallows_everything(self):
    seen = []
    emit.safe_publish([{"id": "a"}], publish=seen.append)
    self.assertEqual(seen, [[{"id": "a"}]])
    with mock.patch.object(emit, "publish", side_effect=RuntimeError("tmux gone")):
      emit.safe_publish([])
      with mock.patch("swarmdeck.emit.store.load_all", side_effect=OSError("gone")):
        emit.safe_publish()


def tmux(*args):
  p = subprocess.run(["tmux", "-L", SOCK] + list(args), stdin=subprocess.DEVNULL,
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                     universal_newlines=True, timeout=10)
  return p.returncode, p.stdout, p.stderr


class ServerStampTest(EmitBase):
  def stamped(self, *argv):
    self.assertEqual(run(["--id", "a", "--event", "prompt"] + list(argv))[0], 0)
    return store.load("a").get("tmux_socket")

  def test_an_event_with_a_pane_stamps_the_server_socket(self):
    os.environ["TMUX"] = "/tmp/tmux-1/default,123,0"
    with mock.patch.object(tmuxio, "publish"):
      self.assertEqual(self.stamped("--pane", "%1"), "/tmp/tmux-1/default")
      # later events keep it
      run(["--id", "a", "--event", "wait", "--kind", "permission"])
      self.assertEqual(store.load("a")["tmux_socket"], "/tmp/tmux-1/default")

  def test_a_named_test_server_resolves_to_its_path(self):
    os.environ["SWD_TMUX_SOCKET"] = "swdtest-name"
    with mock.patch.object(tmuxio, "publish"), mock.patch.dict(os.environ, {"TMUX_TMPDIR": self.tmp}):
      got = self.stamped("--pane", "%1")
    self.assertEqual(got, os.path.join(os.path.realpath(self.tmp), "tmux-%d" % os.getuid(), "swdtest-name"))

  def test_the_stamp_carries_the_server_pid(self):
    os.environ["TMUX"] = "/tmp/tmux-1/default,123,0"
    with mock.patch.object(tmuxio, "publish"):
      self.stamped("--pane", "%1")
    self.assertEqual(store.load("a")["tmux_pid"], 123)

  def test_server_pid_parsing(self):
    sp = tmuxio.server_pid
    self.assertEqual(sp({"TMUX": "/tmp/tmux-1/my,server,4567,2"}), 4567)
    for bad in ({}, {"TMUX": ""}, {"TMUX": "/tmp/x"}, {"TMUX": "/tmp/x,abc,0"}, {"TMUX": "/tmp/x,0,0"},
                {"TMUX": "/tmp/x,99999999999,0"}):
      self.assertIsNone(sp(bad))
    self.assertIsNone(sp({"TMUX": "/tmp/x,5,0", "SWD_TMUX_SOCKET": "/tmp/other"}))
    self.assertEqual(sp({"TMUX": "/tmp/x,5,0", "SWD_TMUX_SOCKET": "/tmp/x"}), 5)

  def test_no_pane_or_no_tmux_means_no_stamp(self):
    os.environ["TMUX"] = "/tmp/tmux-1/default,123,0"
    with mock.patch.object(tmuxio, "publish"):
      self.assertIsNone(self.stamped())
    del os.environ["TMUX"]
    self.assertIsNone(self.stamped("--pane", "%1", "--ts", "9"))


class PublishWiringTest(EmitBase):
  """emit.publish: tmux when inside it, nothing otherwise."""

  def test_outside_tmux_makes_no_tmux_call(self):
    with mock.patch.object(tmuxio, "_tmux") as call, \
         mock.patch("subprocess.run") as run_, mock.patch("subprocess.Popen") as popen:
      code, err = run(["--id", "a", "--event", "prompt", "--pane", "%1"])
    self.assertEqual((code, err), (0, ""))
    self.assertEqual((call.call_count, run_.call_count, popen.call_count), (0, 0, 0))

  def test_inside_tmux_publishes_the_live_records(self):
    for var, val in (("TMUX", "/nowhere/default,1,0"), ("SWD_TMUX_SOCKET", "swdtest-none")):
      for k in TMUX_ENV:
        os.environ.pop(k, None)
      os.environ[var] = val
      with mock.patch.object(tmuxio, "publish") as pub:
        run(["--id", "a-" + var, "--event", "prompt", "--pane", "%1"])
      self.assertEqual(pub.call_count, 1, var)
      self.assertIn("a-" + var, [r["id"] for r in pub.call_args[0][0]])

  def test_a_dead_server_never_fails_the_emit(self):
    os.environ["SWD_TMUX_SOCKET"] = SOCK + "-absent"
    code, err = run(["--id", "a", "--event", "prompt", "--pane", "%1"])
    self.assertEqual((code, err), (0, ""))
    self.assertEqual(store.load("a")["state"], "running")

  def test_outside_tmux_tmuxio_is_not_even_imported(self):
    code = ("import sys, io\nsys.path.insert(0, %r)\n"
            "from swarmdeck import emit\n"
            "assert emit.run(['--id', 'a', '--event', 'prompt'], io.StringIO('')) == 0\n"
            "assert 'swarmdeck.tmuxio' not in sys.modules, 'tmuxio imported'\n" % SRC)
    env = {k: v for k, v in os.environ.items() if k not in TMUX_ENV}
    p = subprocess.run([sys.executable, "-c", code], env=env, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, timeout=20)
    self.assertEqual((p.returncode, p.stderr), (0, ""))


class PublishLockTest(EmitBase):
  def test_publishers_do_not_overlap_and_the_later_one_sees_the_newer_state(self):
    store.save({"id": "a", "state": "running", "ts": 1.0})
    inside, release, calls = threading.Event(), threading.Event(), []

    def slow(records):
      calls.append(sorted(r["id"] for r in records))
      inside.set()
      release.wait(5)

    t1 = threading.Thread(target=emit.safe_publish, kwargs={"publish": slow})
    t1.start()
    self.assertTrue(inside.wait(5))
    store.save({"id": "b", "state": "running", "ts": 2.0})
    t2 = threading.Thread(target=emit.safe_publish, kwargs={"publish": lambda r: calls.append(
      sorted(x["id"] for x in r))})
    t2.start()
    t2.join(0.3)
    self.assertTrue(t2.is_alive())  # waits for the first publisher
    release.set()
    t1.join(5)
    t2.join(5)
    self.assertEqual(calls, [["a"], ["a", "b"]])

  def test_a_publisher_that_cannot_get_the_lock_in_time_skips(self):
    import fcntl
    os.makedirs(self.root)
    fd = os.open(os.path.join(self.root, ".publish.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    self.addCleanup(os.close, fd)
    fcntl.flock(fd, fcntl.LOCK_EX)
    calls = []
    with mock.patch.object(emit, "PUBLISH_WAIT", 0.2):
      t0 = time.time()
      emit.safe_publish([], publish=calls.append)
    self.assertEqual(calls, [])
    self.assertLess(time.time() - t0, 2)

  def test_an_unusable_lock_does_not_stop_the_publish(self):
    calls = []
    with mock.patch.object(emit.store, "_ensure_dir", side_effect=OSError("ro")):
      emit.safe_publish([], publish=calls.append)
    self.assertEqual(calls, [[]])


@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class EmitInTmuxTest(EmitBase):
  """Against a throwaway server (per-process socket name)."""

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
    os.environ["SWD_TMUX_SOCKET"] = SOCK
    self.pane = tmux("list-panes", "-a", "-F", "#{pane_id}")[1].split()[0]
    self.win = tmux("list-panes", "-a", "-F", "#{window_id}")[1].split()[0]

  def test_one_emit_updates_the_pane_window_and_pill_options(self):
    code, err = run(["--id", "a", "--event", "prompt", "--pane", self.pane])
    self.assertEqual((code, err), (0, ""))
    self.assertEqual(tmux("show", "-pv", "-t", self.pane, "@swd_state")[1].strip(), "running")
    self.assertEqual(tmux("show", "-pv", "-t", self.pane, "@swd_id")[1].strip(), "a")
    self.assertNotEqual(tmux("show", "-wv", "-t", self.win, "@swd_win_nf")[1].strip(), "")
    self.assertNotEqual(tmux("show", "-gv", "@swd_pill_nf")[1].strip(), "")
    run(["--id", "a", "--event", "wait", "--kind", "permission", "--pane", self.pane])
    self.assertEqual(tmux("show", "-pv", "-t", self.pane, "@swd_state")[1].strip(), "waiting")

  def test_a_second_identical_publish_writes_nothing(self):
    run(["--id", "a", "--event", "prompt", "--pane", self.pane])
    calls = []
    real = tmuxio._tmux

    def spy(args):
      calls.append(list(args))
      return real(args)
    with mock.patch.object(tmuxio, "_tmux", spy):
      emit.safe_publish()
    self.assertEqual(len(calls), 1)
    self.assertNotIn("set-option", calls[0])
    self.assertNotIn("refresh-client", calls[0])

  def test_end_clears_the_options(self):
    run(["--id", "a", "--event", "prompt", "--pane", self.pane])
    run(["--id", "a", "--event", "end", "--pane", self.pane])
    self.assertEqual(tmux("show", "-pv", "-t", self.pane, "@swd_state")[1].strip(), "")
    self.assertEqual(tmux("show", "-wv", "-t", self.win, "@swd_win_nf")[1].strip(), "")
    self.assertEqual(tmux("show", "-gv", "@swd_pill_nf")[1].strip(), "")


class TimestampTest(EmitBase):
  def ts_of(self, argv=None, stdin=None):
    code, _ = run(argv or ["-"], stdin=stdin)
    self.assertEqual(code, 0)
    return store.load("a")["ts"]

  def test_millisecond_ts_divided(self):
    ts = self.ts_of(stdin='{"id":"a","event":"prompt","ts":1700000000000}')
    self.assertEqual(ts, 1700000000.0)

  def test_future_ts_clamped_to_now(self):
    with mock.patch("swarmdeck.emit.time.time", return_value=1000.0):
      ts = self.ts_of(["--id", "a", "--event", "prompt", "--ts", "5000"])
    self.assertEqual(ts, 1000.0)

  def test_small_future_skew_kept(self):
    with mock.patch("swarmdeck.emit.time.time", return_value=1000.0):
      ts = self.ts_of(["--id", "a", "--event", "prompt", "--ts", "1004"])
    self.assertEqual(ts, 1004.0)

  def test_future_slack_is_five_seconds(self):
    self.assertEqual(emit.FUTURE_SLACK, 5)
    with mock.patch("swarmdeck.emit.time.time", return_value=1000.0):
      ts = self.ts_of(["--id", "a", "--event", "prompt", "--ts", "1030"])
    self.assertEqual(ts, 1000.0)

  def test_unstamped_event_never_older_than_stored_record(self):
    # another process stored a later ts than our clock reading
    run(["--id", "a", "--event", "prompt", "--ts", "2000"])
    with mock.patch("swarmdeck.emit.time.time", return_value=1000.0):
      code, _ = run(["--id", "a", "--event", "wait"])
    self.assertEqual(code, 0)
    rec = store.load("a")
    self.assertEqual((rec["state"], rec["ts"]), ("waiting", 2000))

  def test_caller_supplied_ts_still_checked_for_stale(self):
    run(["--id", "a", "--event", "prompt", "--ts", "2000"])
    run(["--id", "a", "--event", "wait", "--ts", "1999"])
    self.assertEqual(store.load("a")["state"], "running")

  def test_huge_ts_rejected_not_raised(self):
    code, err = run(["-"], stdin='{"id":"a","event":"prompt","ts":1%s}' % ("0" * 400))
    self.assertEqual(code, 2)
    self.assertEqual(len(err.strip().splitlines()), 1, err)

  def test_future_ts_does_not_brick_later_events(self):
    run(["--id", "a", "--event", "prompt", "--ts", "99999999999999"])
    run(["--id", "a", "--event", "wait"])
    self.assertEqual(store.load("a")["state"], "waiting")

  def test_non_finite_ts_rejected(self):
    for raw in ("NaN", "Infinity", "-Infinity"):
      code, err = run(["-"], stdin='{"id":"a","event":"prompt","ts":%s}' % raw)
      self.assertEqual(code, 2, raw)
      self.assertNotIn("Traceback", err)
    code, _ = run(["--id", "a", "--event", "prompt", "--ts", "nan"])
    self.assertEqual(code, 2)


class EmitInvalidTest(EmitBase):
  def assert_usage(self, argv, stdin=None):
    code, err = run(argv, stdin=stdin)
    self.assertEqual(code, 2)
    self.assertEqual(len(err.strip().splitlines()), 1, err)
    self.assertNotIn("Traceback", err)
    self.assertFalse(os.path.exists(os.path.join(self.root, "agents")))

  def test_unknown_event(self):
    self.assert_usage(["--id", "a", "--event", "explode"])

  def test_missing_event(self):
    self.assert_usage(["--id", "a"])

  def test_missing_id(self):
    self.assert_usage(["--event", "prompt"])

  def test_empty_id(self):
    self.assert_usage(["--id", "", "--event", "prompt"])

  def test_bad_json(self):
    self.assert_usage(["-"], stdin="{nope")

  def test_json_not_object(self):
    self.assert_usage(["-"], stdin="[1,2]")

  def test_json_non_string_id(self):
    self.assert_usage(["-"], stdin='{"id":5,"event":"prompt"}')

  def test_json_bad_ts(self):
    self.assert_usage(["-"], stdin='{"id":"a","event":"prompt","ts":"x"}')

  def test_json_bad_pid(self):
    self.assert_usage(["-"], stdin='{"id":"a","event":"prompt","pid":"x"}')

  def test_empty_stdin(self):
    self.assert_usage(["-"], stdin="")

  def test_json_event_not_a_string(self):
    self.assert_usage(["-"], stdin='{"id":"a","event":["x"]}')
    self.assert_usage(["-"], stdin='{"id":"a","event":{"x":1}}')

  def test_json_huge_ts(self):
    self.assert_usage(["-"], stdin='{"id":"a","event":"prompt","ts":1%s}' % ("0" * 400))

  def test_json_deeply_nested(self):
    self.assert_usage(["-"], stdin="[" * 100000)

  def test_unexpected_error_while_building_is_usage_exit(self):
    with mock.patch("swarmdeck.emit.validate", side_effect=KeyError("x")):
      self.assert_usage(["--id", "a", "--event", "prompt"])

  def test_pid_above_int32_rejected(self):
    self.assert_usage(["-"], stdin='{"id":"a","event":"prompt","pid":2147483648}')
    self.assert_usage(["--id", "a", "--event", "prompt", "--pid", "99999999999999999999"])

  def test_pid_int32_max_accepted(self):
    code, _ = run(["-"], stdin='{"id":"a","event":"prompt","pid":2147483647}')
    self.assertEqual(code, 0)

  def test_json_wrong_field_types(self):
    for field, bad in (("pane", 5), ("window", ["@1"]), ("parent", 1), ("cwd", {"a": 1}),
                       ("label", 1.5), ("source", True), ("tool", 3), ("kind", []),
                       ("tool_id", 7), ("bg", True), ("headless", "yes"), ("headless", 1)):
      self.assert_usage(["-"], stdin=json.dumps({"id": "a", "event": "prompt", field: bad}))

  def test_json_null_and_right_types_accepted(self):
    obj = {"id": "a", "event": "prompt", "pane": None, "headless": False, "tool_id": "t",
           "label": "x", "source": "s", "cwd": "/w"}
    code, err = run(["-"], stdin=json.dumps(obj))
    self.assertEqual((code, err), (0, ""))

  def test_headless_flag_false_form(self):
    code, _ = run(["--id", "a", "--event", "prompt", "--headless=false", "--pane", "%1"])
    self.assertEqual(code, 0)
    self.assertIs(store.load("a")["headless"], False)


class EmitNeverRaisesTest(EmitBase):
  def test_store_failure_returns_nonzero_without_raising(self):
    with mock.patch("swarmdeck.emit.store.update", side_effect=OSError("disk full")):
      code, err = run(["--id", "a", "--event", "prompt", "--ts", "1"])
    self.assertEqual(code, 1)
    self.assertNotIn("Traceback", err)
    self.assertEqual(len(err.strip().splitlines()), 1)

  def test_unexpected_error_returns_nonzero(self):
    with mock.patch("swarmdeck.emit.state.apply_event", side_effect=KeyError("x")):
      code, err = run(["--id", "a", "--event", "prompt", "--ts", "1"])
    self.assertEqual(code, 1)
    self.assertNotIn("Traceback", err)


if __name__ == "__main__":
  unittest.main()
