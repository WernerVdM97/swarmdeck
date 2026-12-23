"""Alert delivery (P2b): decided inside the state write, delivered after it.

Three layers: the wiring with delivery mocked (marker, dedupe, gates), the real thing
against a throwaway tmux server with a pty client whose received bytes are captured
(BEL count, passthrough bytes, soft message), and the bounds (time budget, never raises).
A BEL written to a pane's tty goes to tmux, not to the program in the pane, so the
capture point is the client terminal, exactly where a user would hear or see it.
"""
import io
import json
import os
import pty
import re
import select
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
VAULT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

from swarmdeck import alert, cli, config, emit, faces, hook_claude, store, tmuxio  # noqa: E402
from swarmdeck.tests.test_hook_claude import SID, doc_payload, fx  # noqa: E402
from swarmdeck.tests.tmuxharness import start_server  # noqa: E402

SOCK = "swdtest-p2b-%d" % os.getpid()
HAVE_TMUX = shutil.which("tmux") is not None
ENV_KEYS = ("SWD_TMUX_SOCKET", "TMUX", "TMUX_PANE", "SWD_STATE_DIR", "XDG_STATE_HOME",
            "SWD_PALETTE", "SWD_CONFIG", "PATH")
REPO = os.path.basename(fx("SessionStart")["cwd"].rstrip("/"))
HOME = os.path.realpath(fx("SessionStart")["cwd"])  # no git repo: the face is picked from the path

_OSC = re.compile(rb"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def tmux(*args):
  p = subprocess.run(["tmux", "-L", SOCK] + list(args), stdin=subprocess.DEVNULL,
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                     universal_newlines=True, timeout=10)
  return p.returncode, p.stdout.strip(), p.stderr


_CLEAN = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][0-9A-B]|\x1b[=>78M]")


def parses(data):
  """True when every escape in the stream is a complete sequence: nothing was cut in two."""
  return b"\x1b" not in _CLEAN.sub(b"", data)


def bells(data):
  """BELs in a client's byte stream, not counting the terminators of OSC sequences."""
  return _OSC.sub(b"", data).count(b"\x07")


SETTLE = 0.1   # quiet time that proves "nothing more is coming" (negative asserts)
GRACE = 0.04   # quiet time after the expected bytes appeared, to catch a duplicate


class Rig(object):
  """Throwaway server: session `a` with window 0 (view) and window 1 (the agent's pane),
  and a pty client attached to it, which records what tmux sends its terminal.
  allow-passthrough stays at tmux's default (off): swd sets it per agent pane."""

  def __init__(self):
    start_server(tmux, "-f", "/dev/null", "new-session", "-d", "-x", "100", "-y", "24", "-s", "a", "cat")
    tmux("new-window", "-d", "-t", "a", "cat")
    tmux("set", "-s", "focus-events", "on")
    self.view = tmux("list-panes", "-t", "a:0", "-F", "#{pane_id}")[1]
    self.agent = tmux("list-panes", "-t", "a:1", "-F", "#{pane_id}")[1]
    self.pid, self.fd = pty.fork()
    if self.pid == 0:
      os.environ["TERM"] = "xterm-256color"
      os.execvp("tmux", ["tmux", "-L", SOCK, "attach", "-t", "a"])
    self.take(until=b"[a]", settle=0.5)
    self.client = tmux("list-clients", "-F", "#{client_name}")[1]
    self.focused = None  # unknown until first set
    self.window = None

  def take(self, until=None, settle=SETTLE, timeout=3.0):
    """Bytes the client received since the last call. With `until` it returns shortly
    after those bytes appear; without, once the stream has been quiet for `settle`
    (the way to assert that nothing arrives)."""
    out = b""
    start = last = time.time()
    while time.time() - start < timeout:
      r, _, _ = select.select([self.fd], [], [], 0.02)
      if r:
        try:
          chunk = os.read(self.fd, 65536)
        except OSError:
          break
        out += chunk
        last = time.time()
      elif time.time() - last >= (GRACE if until is not None and until in out else settle):
        if until is None or until in out:
          break
    return out

  def focus(self, on):
    if self.focused == on:
      return
    os.write(self.fd, b"\x1b[I" if on else b"\x1b[O")
    end = time.time() + 2
    while time.time() < end:
      flags = tmux("list-clients", "-F", "#{client_flags}")[1].split(",")
      if ("focused" in flags) == on:
        break
      time.sleep(0.01)
    self.focused = on
    self.take()

  def show(self, window):
    if self.window == window:
      return
    tmux("select-window", "-t", "a:%d" % window)
    self.window = window
    self.take()

  def close(self):
    tmux("kill-server")
    try:
      os.kill(self.pid, 9)
    except OSError:
      pass
    try:
      os.waitpid(self.pid, 0)
    except OSError:
      pass


_rig = None


def setUpModule():
  global _rig
  if HAVE_TMUX:
    _rig = Rig()


def tearDownModule():
  if _rig is not None:
    _rig.close()
  d = os.path.join(os.environ.get("TMUX_TMPDIR") or "/tmp", "tmux-%d" % os.getuid())
  try:
    os.unlink(os.path.join(d, SOCK))
  except OSError:
    pass


class Base(unittest.TestCase):
  sock = SOCK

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
    os.environ["SWD_CONFIG"] = os.path.join(self.tmp, "swd.conf")
    os.environ["SWD_TMUX_SOCKET"] = self.sock
    os.environ.pop("TMUX_PANE", None)
    self.pane = "%1"

  def conf(self, **kw):
    with open(os.environ["SWD_CONFIG"], "w") as f:
      f.write("".join("%s=%s\n" % kv for kv in kw.items()))

  def hook(self, event, payload=None, ts=None, pane=None, extra=None):
    env = dict(os.environ, CLAUDE_PID=str(os.getpid()))
    env["TMUX_PANE"] = pane or self.pane
    env.update(extra or {})
    payload = payload if payload is not None else fx(event)
    hook_claude.run(["claude", event], stdin=io.StringIO(json.dumps(payload)), environ=env,
                    clock=(lambda: ts) if ts else time.time)

  def start(self, at=None):
    at = at or time.time() - 2
    self.hook("SessionStart", ts=at)
    self.hook("UserPromptSubmit", ts=at + 0.01)

  def wait_event(self, ts=None):
    self.hook("PermissionRequest", fx("PermissionRequest.Bash"), ts=ts)

  def rec(self):
    return store.load(SID)

  def text(self, st="waiting"):
    face = faces.folder(HOME)["greek"]
    a = alert.Alert(SID, st, REPO, None, self.pane, 0.0, None, {})
    return alert.message(a, face)


class RecordingDeliver(object):
  """Stands in for tmuxio.deliver and notes what the record looked like at that moment."""

  def __init__(self, test):
    self.test, self.calls = test, []

  def __call__(self, a, settings=None, **kw):
    self.calls.append((a, store.load(a.id), kw))
    return {"ok": True}


class WiringBase(Base):
  """Delivery mocked; a socket name that resolves to nothing, so no tmux is reached."""
  sock = SOCK + "-none"

  def setUp(self):
    Base.setUp(self)
    self.deliver = RecordingDeliver(self)
    for p in (mock.patch.object(tmuxio, "deliver", self.deliver),
              mock.patch.object(emit, "publish", lambda recs: None)):
      p.start()
      self.addCleanup(p.stop)

  def emit(self, *args):
    return emit.run(list(args))

  def wait(self, ts=None, id="a", *more):
    return self.emit("--id", id, "--event", "wait", "--pane", self.pane,
                     "--ts", str(ts or time.time()), "--tool-id", "t1", *more)

  def run_(self, ts=None, id="a"):
    return self.emit("--id", id, "--event", "prompt", "--pane", self.pane, "--ts", str(ts or time.time()))


class DecisionWiringTest(WiringBase):
  def test_a_transition_into_waiting_is_delivered_once_with_its_marker_stored(self):
    t = time.time()
    self.run_(t - 1)
    self.wait(t)
    self.assertEqual(len(self.deliver.calls), 1)
    a, rec_at_delivery, _ = self.deliver.calls[0]
    self.assertEqual((a.state, a.pane, a.id), ("waiting", "%1", "a"))
    # delivery runs after the state write: the marker is already on disk
    self.assertEqual(rec_at_delivery["alerted"], {"state": "waiting", "since": t})
    self.assertEqual(rec_at_delivery["state"], "waiting")

  def test_the_marker_is_written_by_the_same_update_as_the_state(self):
    t = time.time()
    self.run_(t - 1)
    real = store.update
    calls = []

    def spy(agent_id, fn):
      calls.append(agent_id)
      return real(agent_id, fn)
    with mock.patch.object(store, "update", spy):
      self.wait(t)
    self.assertEqual(calls, ["a"])

  def test_a_repeated_event_does_not_deliver_again(self):
    t = time.time()
    self.run_(t - 2)
    self.wait(t - 1)
    self.wait(t)
    self.wait(t + 0.5)
    self.assertEqual(len(self.deliver.calls), 1)
    self.assertEqual(self.deliver.calls[0][1]["alerted"]["since"], t - 1)

  def test_a_republish_does_not_deliver_again(self):
    t = time.time()
    self.run_(t - 1)
    self.wait(t)
    emit.safe_publish()
    emit.safe_publish()
    self.assertEqual(len(self.deliver.calls), 1)

  def test_a_tick_does_not_deliver_again(self):
    t = time.time()
    self.run_(t - 1)
    self.wait(t)
    cli._tick_work()
    cli._tick_work()
    self.assertEqual(len(self.deliver.calls), 1)

  def test_a_new_episode_delivers_again_and_resuming_clears_the_marker(self):
    t = time.time()
    self.run_(t - 10)
    self.wait(t - 9)
    self.run_(t - 8)
    self.assertNotIn("alerted", store.load("a"))
    self.wait(t - 1)
    self.assertEqual(len(self.deliver.calls), 2)
    self.assertEqual(store.load("a")["alerted"], {"state": "waiting", "since": t - 1})

  def test_an_event_older_than_max_age_is_not_delivered_and_leaves_no_marker(self):
    t = time.time()
    self.run_(t - 400)
    self.wait(t - 300)
    self.assertEqual(self.deliver.calls, [])
    self.assertNotIn("alerted", store.load("a"))
    self.conf(alert_max_age="1000")
    self.run_(t - 299)
    self.wait(t - 250)
    self.assertEqual(len(self.deliver.calls), 1)

  def test_headless_runs_never_alert(self):
    t = time.time()
    self.emit("--id", "h", "--event", "prompt", "--ts", str(t - 1))
    self.emit("--id", "h", "--event", "wait", "--ts", str(t), "--tool-id", "t")
    self.emit("--id", "h2", "--event", "prompt", "--pane", "%1", "--headless", "--ts", str(t - 1))
    self.emit("--id", "h2", "--event", "wait", "--pane", "%1", "--headless", "--ts", str(t), "--tool-id", "t")
    self.assertEqual(self.deliver.calls, [])

  def test_muted_by_setting(self):
    t = time.time()
    for cfg in ({"alerts": "0"}, {"alert_waiting": "0"}):
      with self.subTest(cfg=cfg):
        self.conf(**cfg)
        self.run_(t - 1)
        self.wait(t)
        self.assertEqual(self.deliver.calls, [])
        store.update("a", lambda r: None)

  def test_subagents_follow_alert_subagents(self):
    t = time.time()
    self.run_(t - 3)
    for flag, n in (("0", 0), ("1", 1)):
      with self.subTest(flag=flag):
        self.conf(alert_subagents=flag)
        store.update("s", lambda r: None)
        self.emit("--id", "s", "--event", "spawn", "--parent", "a", "--pane", self.pane,
                  "--ts", str(t - 2))
        self.emit("--id", "s", "--event", "wait", "--parent", "a", "--pane", self.pane,
                  "--ts", str(t - 1), "--tool-id", "x")
        self.assertEqual(len(self.deliver.calls), n)

  def test_done_needs_a_run_over_the_threshold(self):
    t = time.time()
    self.run_(t - 5)
    self.emit("--id", "a", "--event", "done", "--pane", self.pane, "--ts", str(t))
    self.assertEqual(self.deliver.calls, [])
    store.update("a", lambda r: None)
    self.run_(t - 60)
    self.emit("--id", "a", "--event", "done", "--pane", self.pane, "--ts", str(t))
    self.assertEqual([c[0].state for c in self.deliver.calls], ["done"])

  def test_error_is_delivered(self):
    t = time.time()
    self.run_(t - 1)
    self.emit("--id", "a", "--event", "error", "--pane", self.pane, "--ts", str(t))
    self.assertEqual([c[0].state for c in self.deliver.calls], ["error"])

  def test_outside_tmux_nothing_is_decided_and_no_marker_written(self):
    os.environ.pop("SWD_TMUX_SOCKET")
    t = time.time()
    self.run_(t - 1)
    self.wait(t)
    self.assertEqual(self.deliver.calls, [])
    self.assertNotIn("alerted", store.load("a"))

  def test_a_failing_delivery_never_fails_the_emit_or_loses_the_state(self):
    t = time.time()
    self.run_(t - 1)
    with mock.patch.object(tmuxio, "deliver", side_effect=RuntimeError("boom")):
      self.assertEqual(self.wait(t), 0)
    self.assertEqual(store.load("a")["state"], "waiting")

  def test_a_foreign_servers_record_is_not_delivered_here(self):
    t = time.time()
    self.run_(t - 1)
    store.update("a", lambda r: dict(r, tmux_socket="/elsewhere/tmux-1/default"))
    # the event is stamped with our server, so go through the store to keep the foreign stamp
    ev = {"id": "a", "event": "wait", "ts": t, "tool_id": "t", "pane": "%1"}
    box = {}
    with mock.patch.object(emit, "stamp_socket", lambda e, env=None: e):
      emit.apply(emit.validate(dict(ev)), box)
    emit.deliver_alerts(box)
    self.assertEqual(self.deliver.calls, [])
    self.assertNotIn("alerted", store.load("a"))

  def test_quiet_alerts_only_when_enabled_and_only_from_the_tick(self):
    t = time.time()
    self.conf(alert_quiet="1")
    self.run_(t - 400)
    store.update("a", lambda r: dict(r, ts=t - 400))
    self.assertEqual(self.deliver.calls, [])
    cli._tick_work()
    self.assertEqual([c[0].state for c in self.deliver.calls], ["quiet"])
    cli._tick_work()
    self.assertEqual(len(self.deliver.calls), 1)

  def test_quiet_is_silent_by_default(self):
    t = time.time()
    self.run_(t - 400)
    store.update("a", lambda r: dict(r, ts=t - 400))
    cli._tick_work()
    self.assertEqual(self.deliver.calls, [])
    self.assertEqual(store.load("a")["state"], "quiet")


class HookWiringTest(WiringBase):
  def test_the_claude_hook_path_delivers_once_per_transition(self):
    self.start()
    self.wait_event()
    self.wait_event()
    self.hook("PostToolUse", fx("PostToolUse"))
    self.wait_event()
    self.assertEqual([c[0].state for c in self.deliver.calls], ["waiting", "waiting"])
    self.assertEqual(self.deliver.calls[0][0].id, SID)

  def test_stop_after_a_long_run_alerts_done_and_a_short_one_does_not(self):
    t = time.time()
    self.hook("SessionStart", ts=t - 50)
    self.hook("UserPromptSubmit", ts=t - 49)
    self.hook("Stop", fx("Stop"), ts=t)
    self.assertEqual([c[0].state for c in self.deliver.calls], ["done"])
    store.update(SID, lambda r: None)
    self.deliver.calls[:] = []
    self.hook("SessionStart", ts=t - 5)
    self.hook("UserPromptSubmit", ts=t - 4)
    self.hook("Stop", fx("Stop"), ts=t)
    self.assertEqual(self.deliver.calls, [])

  def test_stop_failure_alerts_error(self):
    self.start()
    self.hook("StopFailure", doc_payload("StopFailure", error="rate_limit"))
    self.assertEqual([c[0].state for c in self.deliver.calls], ["error"])

  def test_a_delivery_that_raises_never_breaks_the_hook(self):
    with mock.patch.object(tmuxio, "deliver", side_effect=RuntimeError("boom")):
      self.start()
      self.wait_event()
    self.assertEqual(self.rec()["state"], "waiting")

  def test_a_later_ops_exception_does_not_drop_the_staged_alert(self):
    self.start()
    real = hook_claude.plan

    def boom(rec):
      raise RuntimeError("boom")

    def plan_then_fail(*a, **kw):
      return real(*a, **kw) + [{"id": SID, "meta": boom}]
    with mock.patch.object(hook_claude, "plan", plan_then_fail):
      self.wait_event()
    self.assertEqual([c[0].state for c in self.deliver.calls], ["waiting"])

  def test_the_estimator_run_is_ignored_entirely(self):
    self.hook("PermissionRequest", fx("PermissionRequest.Bash"), extra={"SWD_ESTIMATOR": "1"})
    self.assertEqual(self.deliver.calls, [])

  def test_a_claude_p_run_in_a_pane_is_headless_and_silent(self):
    self.hook("UserPromptSubmit", extra={"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"})
    self.hook("PermissionRequest", fx("PermissionRequest.Bash"),
              extra={"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"})
    self.assertEqual(self.deliver.calls, [])


@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class RigTest(Base):
  def setUp(self):
    Base.setUp(self)
    self.rig = _rig
    self.pane = self.rig.agent
    self.rig.focus(False)
    self.rig.show(0)

  def fire_wait(self, expect=True):
    """Fire a waiting alert; the client's bytes. `expect` is what must arrive (True: the
    OSC 9 banner), or None when nothing should and the stream is waited out instead."""
    self.start()
    self.rig.take(settle=0.05)
    self.wait_event()
    if expect is True:
      expect = alert.osc9(self.text())
    return self.rig.take(until=expect)

  def test_one_bell_and_one_banner_per_transition(self):
    got = self.fire_wait()
    self.assertEqual(bells(got), 1)
    self.assertEqual(got.count(alert.osc9(self.text())), 1)

  def test_the_banner_reaches_the_terminal_exactly_as_alert_builds_it(self):
    got = self.fire_wait()
    self.assertIn(b"\x1b]9;" + self.text().encode("utf-8") + b"\x07", got)
    self.assertIn(self.text().encode("utf-8"), got)
    self.assertLessEqual(len(self.text()), alert.BANNER_MAX)

  def test_the_bytes_written_to_the_pane_tty_are_the_plan_as_built(self):
    written = []
    real = tmuxio._write_tty
    with mock.patch.object(tmuxio, "_write_tty",
                           lambda path, data: written.append((path, data)) or real(path, data)):
      self.fire_wait()
    tty = tmux("display-message", "-p", "-t", self.pane, "#{pane_tty}")[1]
    text = self.text()
    self.assertEqual(written, [(tty, alert.bell()),
                               (tty, alert.wrap_passthrough(alert.osc9(text), 1))])

  def test_no_repeat_on_the_same_event_a_republish_or_a_tick(self):
    self.fire_wait()
    self.wait_event()
    emit.safe_publish()
    cli._tick_work()
    got = self.rig.take()
    self.assertEqual(bells(got), 0)
    self.assertNotIn(b"\x1b]9;", got)

  def test_a_fresh_transition_rings_again(self):
    self.fire_wait()
    self.hook("PostToolUse", fx("PostToolUse"))
    self.rig.take(settle=0.05)
    self.wait_event()
    self.assertEqual(bells(self.rig.take(until=alert.osc9(self.text()))), 1)

  def test_muted_by_setting(self):
    cases = (({"alerts": "0"}, 0, 0), ({"alert_waiting": "0"}, 0, 0),
             ({"alert_bell": "0"}, 0, 1), ({"alert_banner": "0"}, 1, 0))
    for cfg, n_bell, n_osc in cases:
      with self.subTest(cfg=cfg):
        store.update(SID, lambda r: None)
        self.conf(**cfg)
        got = self.fire_wait(expect=True if n_osc else (b"\x07" if n_bell else None))
        self.assertEqual((bells(got), got.count(b"\x1b]9;")), (n_bell, n_osc))

  def test_osc_flavour_follows_the_setting(self):
    text = self.text()
    cases = (("777", [alert.osc777("swd", text)], [b"\x1b]9;"]),
             ("both", [alert.osc9(text), alert.osc777("swd", text)], []),
             ("9", [alert.osc9(text)], [b"\x1b]777;"]))
    for flavour, want, absent in cases:
      with self.subTest(flavour=flavour):
        store.update(SID, lambda r: None)
        self.conf(alert_osc=flavour)
        got = self.fire_wait(expect=want[-1])
        for seq in want:
          self.assertIn(seq, got)
        for seq in absent:
          self.assertNotIn(seq, got)

  def test_nothing_past_max_age(self):
    t = time.time()
    self.hook("SessionStart", ts=t - 400)
    self.hook("UserPromptSubmit", ts=t - 399)
    self.hook("PermissionRequest", fx("PermissionRequest.Bash"), ts=t - 300)
    got = self.rig.take()
    self.assertEqual((bells(got), got.count(b"\x1b]9;")), (0, 0))

  def test_nothing_for_headless(self):
    t = time.time()
    self.emit_headless(t)
    got = self.rig.take()
    self.assertEqual((bells(got), got.count(b"\x1b]9;")), (0, 0))

  def emit_headless(self, t):
    emit.run(["--id", "h", "--event", "prompt", "--pane", self.pane, "--headless", "--ts", str(t - 1)])
    emit.run(["--id", "h", "--event", "wait", "--pane", self.pane, "--headless", "--tool-id", "x",
              "--ts", str(t)])

  def test_a_subagent_stays_quiet_unless_asked(self):
    t = time.time()
    emit.run(["--id", "p", "--event", "prompt", "--pane", self.pane, "--ts", str(t - 2)])
    emit.run(["--id", "s", "--event", "spawn", "--parent", "p", "--pane", self.pane, "--ts", str(t - 1)])
    emit.run(["--id", "s", "--event", "wait", "--parent", "p", "--pane", self.pane, "--tool-id", "x",
              "--ts", str(t)])
    self.assertEqual(bells(self.rig.take()), 0)

  def test_looking_at_the_pane_gives_the_soft_message_and_no_bell_or_banner(self):
    self.rig.show(1)
    self.rig.focus(True)
    got = self.fire_wait(expect=self.text().encode("utf-8"))
    self.assertEqual((bells(got), got.count(b"\x1b]9;")), (0, 0))
    self.assertIn(self.text().encode("utf-8"), got)

  def test_looking_with_soft_off_still_rings(self):
    self.rig.show(1)
    self.rig.focus(True)
    self.conf(alert_soft="0")
    got = self.fire_wait()
    self.assertEqual((bells(got), got.count(b"\x1b]9;")), (1, 1))

  def test_a_focused_client_on_another_window_is_not_looking(self):
    self.rig.focus(True)  # window 0 is on screen, the agent is in window 1
    got = self.fire_wait()
    self.assertEqual((bells(got), got.count(b"\x1b]9;")), (1, 1))

  def test_an_unfocused_client_is_not_looking(self):
    self.rig.show(1)
    self.rig.focus(False)
    got = self.fire_wait()
    self.assertEqual((bells(got), got.count(b"\x1b]9;")), (1, 1))

  def test_a_nested_client_gets_the_banner_wrapped_twice(self):
    written = []
    ctx = tmuxio.alert_context(self.pane, 1)
    self.assertTrue(ctx["clients"])
    real = tmuxio.alert_context

    def nested_ctx(pane, timeout):
      c = real(pane, timeout)
      for cl in c["clients"]:
        cl["termname"] = "tmux-256color"
      return c
    with mock.patch.object(tmuxio, "alert_context", nested_ctx), \
         mock.patch.object(tmuxio, "_write_tty", lambda path, data: written.append(data) or True):
      self.fire_wait(expect=None)
    self.assertEqual(written[1], alert.wrap_passthrough(alert.osc9(self.text()), 2))


@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class AlertTestCommandTest(Base):
  def setUp(self):
    Base.setUp(self)
    self.rig = _rig
    self.pane = self.rig.agent
    os.environ["TMUX_PANE"] = self.pane
    self.rig.focus(False)
    self.rig.show(0)
    self.rig.take()  # what a test that did not look at its output left behind

  def run_cli(self, *args):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", err):
      code = cli.main(["alert"] + list(args))
    return code, out.getvalue(), err.getvalue()

  def test_each_state_fires_a_bell_and_a_banner_at_the_current_pane(self):
    for st, phrase in (("waiting", "needs you"), ("done", "done"), ("error", "hit an error")):
      with self.subTest(state=st):
        code, out, err = self.run_cli("--test", st)
        got = self.rig.take(until=phrase.encode("utf-8"))
        self.assertEqual(code, 0, (out, err))
        self.assertEqual((bells(got), got.count(b"\x1b]9;")), (1, 1))
        self.assertIn(phrase.encode("utf-8"), got)

  def test_waiting_is_the_default(self):
    code, _, _ = self.run_cli("--test")
    self.assertEqual(code, 0)
    self.assertIn(b"needs you", self.rig.take(until=b"needs you"))

  def test_it_rings_even_while_you_are_looking(self):
    self.rig.show(1)
    self.rig.focus(True)
    code, _, _ = self.run_cli("--test", "waiting")
    got = self.rig.take(until=b"\x07")
    self.assertEqual((code, bells(got)), (0, 1))

  def test_soft_flag_shows_the_status_message_only(self):
    self.rig.show(1)
    self.rig.focus(True)
    code, _, _ = self.run_cli("--test", "waiting", "--soft")
    got = self.rig.take(until=b"needs you")
    self.assertEqual((code, bells(got), got.count(b"\x1b]9;")), (0, 0, 0))
    self.assertIn(b"needs you", got)

  def test_it_honours_the_bell_and_banner_toggles(self):
    self.conf(alert_bell="0")
    code, out, _ = self.run_cli("--test", "waiting")
    got = self.rig.take(until=b"\x1b]9;")
    self.assertEqual((code, bells(got), got.count(b"\x1b]9;")), (0, 0, 1))
    self.assertIn("bell", out.lower())

  def test_it_says_what_it_did(self):
    code, out, err = self.run_cli("--test", "waiting")
    self.assertEqual(code, 0)
    self.assertIn("bell", out.lower())
    self.assertIn("banner", out.lower())
    self.assertIn("route: pane tty", out)

  def local_value(self):
    return tmux("show-options", "-p", "-v", "-t", self.pane, "allow-passthrough")[1]

  def test_from_a_normal_pane_it_delivers_its_banner_and_leaves_the_pane_as_it_was(self):
    for before in (None, "off", "all"):
      with self.subTest(before=before):
        if before:
          tmux("set", "-p", "-t", self.pane, "allow-passthrough", before)
        else:
          tmux("set", "-pu", "-t", self.pane, "allow-passthrough")
        code, out, err = self.run_cli("--test", "waiting")
        got = self.rig.take(until=b"\x1b]9;")
        self.assertEqual((code, bells(got), got.count(b"\x1b]9;")), (0, 1, 1), (out, err))
        self.assertNotIn("allow-passthrough", out + err)
        # tmux relays the sequence a beat after the write; the restore waits for it
        self.assertEqual(self.local_value(), before or "")
    tmux("set", "-pu", "-t", self.pane, "allow-passthrough")

  def tmux_calls(self, drop=None, slow_sleep=None):
    """Patches for tmuxio._tmux: a list of the calls; `drop` makes matching ones fail
    (None, as a timeout does) without reaching the server."""
    calls, real = [], tmuxio._tmux

    def fake(args, timeout=tmuxio.TIMEOUT):
      calls.append(list(args))
      if drop and drop(args):
        return None
      return real(args, timeout)
    return calls, mock.patch.object(tmuxio, "_tmux", fake)

  def opened(self, calls):
    return [c for c in calls if c[:2] == ["set-option", "-p"] and c[-1] == "all"]

  def test_an_unreadable_pane_value_means_no_switch_and_no_banner(self):
    calls, patch = self.tmux_calls(drop=lambda a: a[0] == "show-options" and "-p" in a)
    with patch:
      code, out, err = self.run_cli("--test", "waiting")
    got = self.rig.take()
    self.assertEqual(self.opened(calls), [])
    self.assertEqual(got.count(b"\x1b]9;"), 0)
    self.assertEqual(bells(got), 1)
    self.assertIn("allow-passthrough", out)
    self.assertIn("not sent", out)
    self.assertEqual(self.local_value(), "")

  def test_the_pane_is_restored_when_the_relay_wait_is_interrupted(self):
    tmux("set", "-p", "-t", self.pane, "allow-passthrough", "off")
    with mock.patch.object(tmuxio.time, "sleep", side_effect=KeyboardInterrupt):
      with self.assertRaises(KeyboardInterrupt):
        self.run_cli("--test", "waiting")
    self.assertEqual(self.local_value(), "off")
    tmux("set", "-pu", "-t", self.pane, "allow-passthrough")
    with mock.patch.object(tmuxio.time, "sleep", side_effect=KeyboardInterrupt):
      with self.assertRaises(KeyboardInterrupt):
        self.run_cli("--test", "waiting")
    self.assertEqual(self.local_value(), "")

  def test_the_pane_is_restored_when_a_write_is_interrupted(self):
    with mock.patch.object(tmuxio, "_write_tty", side_effect=KeyboardInterrupt):
      with self.assertRaises(KeyboardInterrupt):
        self.run_cli("--test", "waiting")
    self.assertEqual(self.local_value(), "")

  def test_a_slow_set_still_gets_revoked(self):
    # the set times out client-side but may have reached the server
    calls, patch = self.tmux_calls(drop=lambda a: a[0] == "set-option" and a[-1] == "all")
    with patch:
      self.run_cli("--test", "waiting")
    self.assertTrue(any(c[:3] == ["set-option", "-p", "-u"] for c in calls), calls)

  def test_it_does_not_write_faces_json(self):
    code, _, _ = self.run_cli("--test", "waiting")
    self.assertEqual(code, 0)
    self.assertFalse(os.path.exists(faces.faces_path()))
    self.assertFalse(os.path.exists(os.path.join(os.environ["SWD_STATE_DIR"], "faces.lock")))

  def test_from_a_popup_it_says_to_use_a_normal_pane(self):
    # a popup's $TMUX_PANE is a pseudo pane id the server does not list
    os.environ["TMUX_PANE"] = "%9999"
    code, out, err = self.run_cli("--test", "waiting")
    self.assertEqual(code, 1)
    self.assertIn("popup", err)
    self.assertIn("normal pane", err)

  def test_bad_arguments_are_usage_errors(self):
    for args in ([], ["--test", "nope"], ["--frob"], ["--test", "waiting", "--what"]):
      with self.subTest(args=args):
        code, out, err = self.run_cli(*args)
        self.assertEqual(code, 2)
        self.assertIn("alert", err)

  def test_help_describes_the_command(self):
    code, out, err = self.run_cli("--help")
    self.assertEqual(code, 0)
    for word in ("--test", "waiting", "done", "error", "iTerm2"):
      self.assertIn(word, out)

  def test_outside_tmux_it_says_so_and_fails(self):
    os.environ.pop("SWD_TMUX_SOCKET")
    os.environ.pop("TMUX_PANE")
    code, out, err = self.run_cli("--test", "waiting")
    self.assertEqual(code, 1)
    self.assertIn("tmux", err)

  def test_the_usage_line_lists_alert(self):
    self.assertIn("alert --test", cli.USAGE)


class DisplayMessageArgsTest(Base):
  """A repo named like a flag must not be read as one (item: `--` before the text)."""

  def test_the_text_follows_a_double_dash(self):
    calls = []

    def fake(args, timeout=None):
      calls.append(args)
      if args[0] == "display-message" and "-p" in args:
        return mock.Mock(returncode=0, stdout=tmuxio.RS + tmuxio.US.join(
          ["P", "/dev/ttys999", "0", "0", "a", "all", "x"]) + "\n" + tmuxio.RS + tmuxio.US.join(
          ["C", "/dev/ttys998", "focused", "a", "xterm", "1", "/dev/ttys998", "0"]) + "\n")
      return mock.Mock(returncode=0, stdout="")
    a = alert.Alert("x", "waiting", "-F", None, "%1", time.time(), None, {})
    with mock.patch.object(tmuxio, "_tmux", fake), mock.patch.object(tmuxio, "_face", lambda r, persist=True: ""):
      res = tmuxio.deliver(a, config.Settings(), looking=True)
    msg = [c for c in calls if c[0] == "display-message" and "-c" in c]
    self.assertEqual(len(msg), 1, (res, calls))
    self.assertEqual(msg[0][-2:], ["--", "-F needs you"])


@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class FlagLikeRepoTest(Base):
  def test_a_repo_named_dash_f_with_no_face_is_shown_verbatim(self):
    rig = _rig
    self.pane = rig.agent
    rig.show(1)
    rig.focus(True)
    a = alert.Alert("x", "waiting", "-F", None, self.pane, time.time(), None, {})
    with mock.patch.object(tmuxio, "_face", lambda r, persist=True: ""):
      res = tmuxio.deliver(a, config.Settings())
    got = rig.take(until=b"-F needs you")
    self.assertTrue(res["ok"], res)
    self.assertIn(b"-F needs you", got)


@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class CrossSessionTest(Base):
  """The only client views session b; the agent's pane is in session a. tmux sends
  nothing for that pane to this client, so bell and banner go to its terminal."""

  def setUp(self):
    Base.setUp(self)
    self.rig = _rig
    self.pane = self.rig.agent
    tmux("new-session", "-d", "-x", "100", "-y", "24", "-s", "b", "cat")
    tmux("switch-client", "-c", self.rig.client, "-t", "b")
    self.addCleanup(self.back)
    self.rig.take()

  def back(self):
    tmux("switch-client", "-c", self.rig.client, "-t", "a")
    tmux("kill-session", "-t", "b")
    self.rig.take()

  def test_exactly_one_bell_and_one_banner_reach_the_clients_terminal(self):
    self.start()
    self.rig.take(settle=0.05)
    self.wait_event()
    text = self.text()
    got = self.rig.take(until=alert.osc9(text))
    self.assertEqual(bells(got), 1)
    self.assertEqual(got.count(alert.osc9(text)), 1)
    self.assertNotIn(b"\x1bPtmux;", got)
    self.assertIn(text.encode("utf-8"), _OSC.sub(b"", got))  # the soft message too
    self.assertTrue(parses(got), got)

  def test_the_screen_still_redraws_after_the_direct_writes(self):
    self.start()
    self.wait_event()
    self.rig.take(until=alert.osc9(self.text()))
    os.write(self.rig.fd, b"\x1b")  # dismisses the soft message that covers the status line
    self.rig.take()
    tmux("refresh-client", "-t", self.rig.client)
    redraw = self.rig.take(until=b"[b]")
    self.assertIn(b"[b]", redraw)
    self.assertTrue(parses(redraw), redraw)

  def test_a_tmux_client_terminal_gets_the_banner_wrapped_once(self):
    written = []
    real = tmuxio.alert_context

    def nested_ctx(pane, timeout):
      c = real(pane, timeout)
      for cl in c["clients"]:
        cl["termname"] = "tmux-256color"
      return c
    with mock.patch.object(tmuxio, "alert_context", nested_ctx), \
         mock.patch.object(tmuxio, "_write_tty", lambda path, data: written.append((path, data)) or True):
      self.start()
      self.wait_event()
    tty = tmux("list-clients", "-F", "#{client_tty}")[1]
    self.assertEqual(written, [(tty, alert.bell()),
                               (tty, alert.wrap_passthrough(alert.osc9(self.text()), 1))])

  def test_a_control_mode_client_gets_the_soft_message_only(self):
    written, calls = [], []
    real_ctx, real = tmuxio.alert_context, tmuxio._tmux

    def control_ctx(pane, timeout):
      c = real_ctx(pane, timeout)
      for cl in c["clients"]:
        cl["control"] = True
      return c
    with mock.patch.object(tmuxio, "alert_context", control_ctx), \
         mock.patch.object(tmuxio, "_write_tty", lambda path, data: written.append(path) or True), \
         mock.patch.object(tmuxio, "_tmux", lambda a, t=1: calls.append(a) or real(a, t)):
      self.start()
      self.wait_event()
    self.assertEqual(written, [])
    self.assertTrue([c for c in calls if c[0] == "display-message" and "--" in c])

  def test_the_context_reads_the_control_flag_and_swd_id(self):
    tmuxio.publish([])  # clears what earlier tests' agents left on the pane
    ctx = tmuxio.alert_context(self.pane, 1)
    self.assertEqual(ctx["swd_id"], "")
    tmux("set", "-p", "-t", self.pane, "@swd_id", "x")
    self.assertEqual(tmuxio.alert_context(self.pane, 1)["swd_id"], "x")
    tmuxio.publish([])
    self.assertTrue(ctx["clients"])
    self.assertFalse(ctx["clients"][0]["control"])

  def test_the_pane_tty_is_not_written(self):
    written = []
    with mock.patch.object(tmuxio, "_write_tty", lambda path, data: written.append(path) or True):
      self.start()
      self.wait_event()
    pane_tty = tmux("display-message", "-p", "-t", self.pane, "#{pane_tty}")[1]
    self.assertTrue(written)
    self.assertNotIn(pane_tty, written)

  def test_alert_test_names_the_route_and_skips_the_passthrough_warning(self):
    os.environ["TMUX_PANE"] = self.pane
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", err):
      code = cli.main(["alert", "--test", "waiting"])
    self.assertEqual(code, 0, err.getvalue())
    self.assertIn("route: client tty", out.getvalue())
    self.assertIn("session b", out.getvalue())
    self.assertNotIn("allow-passthrough", out.getvalue())
    got = self.rig.take(until=alert.osc9(alert.message(
      alert.Alert("t", "waiting", alert._repo({"cwd": os.getcwd()}), None, self.pane, 0, None, {}),
      faces.greek(alert._repo({"cwd": os.getcwd()}), persist=False))))
    self.assertEqual(bells(got), 1)


@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class PanePassthroughTest(Base):
  """allow-passthrough is a per-pane option set by publish on agent panes only."""

  def setUp(self):
    Base.setUp(self)
    self.rig = _rig
    self.pane = self.rig.agent
    tmuxio.publish([])  # earlier tests leave their agent's pane options behind
    self.rig.focus(False)
    self.rig.show(0)

  def pane_value(self, pane):
    return tmux("show-options", "-p", "-v", "-t", pane, "allow-passthrough")[1]

  def test_the_global_value_stays_off(self):
    self.assertEqual(tmux("show-options", "-gv", "allow-passthrough")[1], "off")

  def test_an_agent_pane_in_a_background_window_delivers_the_banner(self):
    self.start()
    self.assertEqual(self.pane_value(self.pane), "all")
    self.rig.take(settle=0.05)
    self.wait_event()
    got = self.rig.take(until=alert.osc9(self.text()))
    self.assertEqual(got.count(alert.osc9(self.text())), 1)

  def test_a_pane_holding_swd_id_gets_passthrough_before_its_first_banner(self):
    with mock.patch.object(emit, "safe_publish", lambda *a, **kw: None):
      self.start()
      tmux("set", "-p", "-t", self.pane, "@swd_id", "x")  # what a publish would have written
      self.assertEqual(self.pane_value(self.pane), "")
      self.rig.take(settle=0.05)
      self.wait_event()
    got = self.rig.take(until=alert.osc9(self.text()))
    self.assertEqual(got.count(alert.osc9(self.text())), 1)
    self.assertEqual(self.pane_value(self.pane), "all")

  def test_a_pane_without_swd_id_is_not_opened_by_the_hook(self):
    # the agent's publish may have just cleared @swd_id (a concurrent SessionEnd)
    with mock.patch.object(emit, "safe_publish", lambda *a, **kw: None):
      self.start()
      self.rig.take(settle=0.05)
      self.wait_event()
    got = self.rig.take()
    self.assertEqual((bells(got), got.count(b"\x1b]9;")), (1, 0))
    self.assertEqual(self.pane_value(self.pane), "")

  def test_a_non_agent_pane_cannot_pass_through(self):
    self.start()
    self.assertEqual(self.pane_value(self.rig.view), "")
    self.assertEqual(tmux("display-message", "-p", "-t", self.rig.view, "#{allow-passthrough}")[1], "off")
    tty = tmux("display-message", "-p", "-t", self.rig.view, "#{pane_tty}")[1]
    self.rig.take()
    tmuxio._write_tty(tty, alert.wrap_passthrough(alert.osc9("sneaky"), 1))
    self.assertNotIn(b"sneaky", self.rig.take())

  def test_the_pane_option_goes_when_the_agent_goes(self):
    self.start()
    self.assertEqual(self.pane_value(self.pane), "all")
    tmuxio.publish([])
    self.assertEqual(tmux("show-options", "-p", "-t", self.pane)[1].count("allow-passthrough"), 0)
    self.assertEqual(tmux("show-options", "-p", "-v", "-t", self.pane, "@swd_id")[1], "")

  def test_a_second_publish_writes_nothing(self):
    self.start()
    calls = []
    real = tmuxio._tmux
    with mock.patch.object(tmuxio, "_tmux", lambda args, timeout=1: calls.append(args) or real(args, timeout)):
      emit.safe_publish()
    self.assertEqual(len(calls), 1)  # the scan only

  def test_the_state_reads_the_pane_value(self):
    self.assertEqual(tmuxio.passthrough_state(self.pane)[0], "off")
    tmux("set", "-p", "-t", self.pane, "allow-passthrough", "all")
    try:
      self.assertEqual(tmuxio.passthrough_state(self.pane)[0], "all")
    finally:
      tmux("set", "-pu", "-t", self.pane, "allow-passthrough")


class FacePeekTest(Base):
  def test_a_peek_neither_writes_nor_disagrees_with_the_persisted_face(self):
    peek = faces.greek("some-repo", persist=False)
    self.assertFalse(os.path.exists(faces.faces_path()))
    self.assertEqual(faces.greek("some-repo"), peek)
    self.assertTrue(os.path.exists(faces.faces_path()))

  def test_a_peek_returns_the_stored_face(self):
    stored = faces.greek("some-repo")
    self.assertEqual(faces.greek("some-repo", persist=False), stored)


class BoundsTest(Base):
  def a(self):
    return alert.Alert("x", "waiting", "repo", None, "%1", time.time(), None, {})

  def fake_tmux(self, body):
    d = os.path.join(self.tmp, "bin")
    os.makedirs(d)
    path = os.path.join(d, "tmux")
    with open(path, "w") as f:
      f.write("#!/bin/sh\n" + body + "\n")
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
    os.environ["PATH"] = d + os.pathsep + os.environ["PATH"]

  def test_a_hung_tmux_cannot_hold_delivery_past_the_budget(self):
    self.fake_tmux("exec sleep 5")
    t0 = time.monotonic()
    res = tmuxio.deliver(self.a(), config.Settings())
    took = time.monotonic() - t0
    self.assertLess(took, tmuxio.BUDGET + 0.3)
    self.assertFalse(res["ok"])

  def test_the_budget_is_shared_across_alerts_in_one_hook_run(self):
    self.fake_tmux("exec sleep 5")
    box = {"alerts": [self.a(), self.a(), self.a()], "settings": config.Settings()}
    t0 = time.monotonic()
    emit.deliver_alerts(box)
    self.assertLess(time.monotonic() - t0, tmuxio.BUDGET + 0.12)

  def test_tmux_missing_never_raises(self):
    os.environ["PATH"] = self.tmp
    res = tmuxio.deliver(self.a(), config.Settings())
    self.assertFalse(res["ok"])

  def test_outside_tmux_delivery_does_nothing(self):
    os.environ.pop("SWD_TMUX_SOCKET")
    res = tmuxio.deliver(self.a(), config.Settings())
    self.assertFalse(res["ok"])

  def test_garbage_never_raises(self):
    for bad in (None, object(), 5):
      try:
        emit.deliver_alerts({"alerts": [bad], "settings": config.Settings()})
        emit.deliver_alerts(bad)
      except Exception as e:  # pragma: no cover
        self.fail("raised %r" % e)

  def test_a_dead_pane_is_not_an_error_and_writes_nothing(self):
    if not HAVE_TMUX:
      self.skipTest("tmux not installed")
    written = []
    a = alert.Alert("x", "waiting", "repo", None, "%999", time.time(), None, {})
    with mock.patch.object(tmuxio, "_write_tty", lambda p, d: written.append(d) or True):
      res = tmuxio.deliver(a, config.Settings())
    self.assertEqual(written, [])
    self.assertFalse(res["ok"])

  def test_only_a_dev_path_is_written(self):
    self.assertFalse(tmuxio._write_tty("/etc/passwd", b"x"))
    self.assertFalse(tmuxio._write_tty(None, b"x"))


@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class HookTimingTest(Base):
  """The hook's added wall time: the same Stop-style transition with alerts off and on."""

  def setUp(self):
    Base.setUp(self)
    self.rig = _rig
    self.pane = self.rig.agent
    self.rig.focus(False)
    self.rig.show(0)

  def timed(self, n, enabled):
    self.conf(alerts="1" if enabled else "0")
    out = []
    for _ in range(n):
      store.update(SID, lambda r: None)
      t = time.time()
      self.hook("SessionStart", ts=t - 3)
      self.hook("UserPromptSubmit", ts=t - 2)
      t0 = time.perf_counter()
      self.wait_event()
      out.append(time.perf_counter() - t0)
    return sorted(out)

  def test_delivery_adds_well_under_the_budget(self):
    # medians with generous bounds: one slow run on a loaded box must not fail this
    off = self.timed(5, False)
    on = self.timed(5, True)
    self.rig.take()
    off_med, on_med = off[len(off) // 2], on[len(on) // 2]
    self.assertLess(on_med, 1.0)
    self.assertLess(on_med - off_med, tmuxio.BUDGET + 0.3)


if __name__ == "__main__":
  unittest.main()
