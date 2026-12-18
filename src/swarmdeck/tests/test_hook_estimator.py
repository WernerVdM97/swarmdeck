"""Hook wiring for the estimator: PostToolUse and Stop spawn `swd estimate`, never when off."""
import json
import os
import subprocess
import sys
import time
import unittest
import warnings
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

from swarmdeck import estimator, hook_claude, state, store  # noqa: E402
from swarmdeck.tests.test_hook_claude import ENV, SID, SUB, HookBase, fx  # noqa: E402

FIX = os.path.join(HERE, "fixtures", "estimator")
FAKE = os.path.join(FIX, "fake_model.py")
TRANSCRIPT = os.path.join(FIX, "transcript.jsonl")
VAULT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))


def wait_for(fn, timeout=15.0):
  end = time.time() + timeout
  while time.time() < end:
    v = fn()
    if v:
      return v
    time.sleep(0.05)
  return fn()


class EstBase(HookBase):
  def setUp(self):
    super().setUp()
    # a detached child's Popen is dropped unwaited; unittest would print that to the hook's stderr
    ctx = warnings.catch_warnings()
    ctx.__enter__()
    self.addCleanup(ctx.__exit__, None, None, None)
    warnings.simplefilter("ignore", ResourceWarning)
    self.conf = os.path.join(self.tmp, "swd.conf")
    self.fakelog = os.path.join(self.tmp, "fake.log")
    p = mock.patch.dict(os.environ, {"SWD_CONFIG": self.conf, "SWD_ESTIMATOR_CMD": FAKE,
                                     "FAKE_LOG": self.fakelog})
    p.start()
    self.addCleanup(p.stop)
    for k in ("SWD_ESTIMATOR", "FAKE_REPLY", "FAKE_USD", "FAKE_EXIT", "FAKE_SLEEP", "FAKE_RAW"):
      os.environ.pop(k, None)

  def setting(self, **kw):
    with open(self.conf, "w") as f:
      f.write("".join("%s=%s\n" % kv for kv in kw.items()))

  def start(self):
    self.fire(fx("SessionStart"))
    self.fire(dict(fx("UserPromptSubmit"), transcript_path=TRANSCRIPT))

  def calls(self):
    try:
      with open(self.fakelog) as f:
        return [json.loads(l) for l in f if l.strip()]
    except OSError:
      return []

  def settle(self, secs=1.0):
    time.sleep(secs)

  def grade_ready(self):
    """A planned run, so a final grade is owed once it stops."""
    def fn(rec):
      run = rec["run_since"]
      return dict(rec, milestones=[{"label": x, "done": False} for x in "abc"], estimate=0,
                  est_at=time.time() - 3600,
                  est={"run": run, "ticks": 0, "goal": "g", "try": time.time() - 3600, "fails": 0})
    store.update(SID, fn)


class SpawnTest(EstBase):
  def test_post_tool_use_spawns_one_child_that_plans_the_run(self):
    self.setting(estimator=1)
    self.start()
    self.fire(self.post("t1"))
    self.assertTrue(wait_for(lambda: (self.rec() or {}).get("milestones")), self.rec())
    self.assertEqual([c["argv"] for c in self.calls()], [["plan"]])
    self.assertEqual(self.rec()["state"], "running")

  def test_a_burst_of_events_spawns_one_child(self):
    self.setting(estimator=1)
    self.start()
    for i in range(4):
      self.fire(self.post("t%d" % i))
    self.assertTrue(wait_for(lambda: (self.rec() or {}).get("milestones")))
    self.settle()
    self.assertEqual(len(self.calls()), 1)

  def test_off_spawns_nothing(self):
    for conf in ({}, {"estimator": 0}):
      self.setting(**conf)
      self.start()
      with mock.patch.object(estimator, "spawn") as spawn:
        self.fire(self.post("t1"))
        self.fire(fx("Stop"))
      spawn.assert_not_called()
    self.settle(0.5)
    self.assertEqual(self.calls(), [])

  def test_off_does_not_even_import_the_estimator(self):
    code = ("import sys, json\nsys.path.insert(0, %r)\nfrom swarmdeck import cli\n"
            "cli.main(['hook', 'claude', 'PostToolUse'])\n"
            "print('swarmdeck.estimator' in sys.modules)" % os.path.join(VAULT, "src"))
    env = dict(os.environ, SWD_STATE_DIR=self.root)
    p = subprocess.run([sys.executable, "-S", "-c", code], input=json.dumps(fx("PostToolUse")),
                       env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True, timeout=30)
    self.assertEqual((p.returncode, p.stdout.strip()), (0, "False"), p.stderr)

  def test_a_subagents_event_does_not_spawn(self):
    self.setting(estimator=1)
    self.start()
    with mock.patch.object(estimator, "spawn") as spawn:
      self.fire(self.post("s1", agent_id=SUB, agent_type="Explore"))
    spawn.assert_not_called()

  def test_a_headless_run_does_not_spawn(self):
    self.setting(estimator=1)
    env = {"CLAUDE_PID": "76280"}  # no pane
    self.fire(fx("SessionStart"), env=env)
    self.fire(dict(fx("UserPromptSubmit"), transcript_path=TRANSCRIPT), env=env)
    with mock.patch.object(estimator, "spawn") as spawn:
      self.fire(self.post("t1"), env=env)
    spawn.assert_not_called()
    sdk = dict(ENV, CLAUDE_CODE_ENTRYPOINT="sdk-cli")
    with mock.patch.object(estimator, "spawn") as spawn:
      self.fire(self.post("t1"), env=sdk)
    spawn.assert_not_called()

  def test_the_estimators_own_marker_stops_the_hook(self):
    self.setting(estimator=1)
    self.start()
    with mock.patch.object(estimator, "spawn") as spawn:
      self.fire(self.post("t1"), env=dict(ENV, SWD_ESTIMATOR="1"))
    spawn.assert_not_called()

  def test_other_events_do_not_spawn_a_plan_or_grade(self):
    self.setting(estimator=1)
    self.start()
    with mock.patch.object(estimator, "spawn") as spawn:
      self.fire(self.pre("t1"))
      self.fire(fx("UserPromptSubmit"))
    spawn.assert_not_called()

  def test_stop_spawns_the_final_grade_once_done_is_stored(self):
    self.setting(estimator=1)
    self.start()
    self.grade_ready()
    self.fire(self.pre("t1"))
    self.fire(self.pre("t2"))
    self.fire(fx("Stop"))
    self.assertTrue(wait_for(lambda: ((self.rec() or {}).get("est") or {}).get("final")),
                    self.rec())
    self.assertEqual(self.rec()["state"], "done")
    self.assertEqual(len(self.calls()), 1)

  def test_stop_asks_for_purpose_final_after_done(self):
    self.setting(estimator=1)
    self.start()
    seen = []
    with mock.patch.object(estimator, "maybe_spawn",
                           side_effect=lambda *a, **k: seen.append((a, k, self.rec()["state"]))):
      self.fire(fx("Stop"))
    self.assertEqual(seen, [((SID,), {"purpose": "final"}, "done")])

  def test_a_failing_estimator_never_breaks_the_hook(self):
    self.setting(estimator=1)
    self.start()
    with mock.patch.object(estimator, "maybe_spawn", side_effect=RuntimeError("boom")):
      self.fire(self.post("t1"))
      self.fire(fx("Stop"))
    self.assertEqual(self.rec()["state"], "done")

  def test_without_a_launcher_beside_src_the_path_is_used(self):
    # a pip install has no bin/swd next to the package
    with mock.patch("os.path.isfile", return_value=False), \
        mock.patch("shutil.which", return_value="/usr/local/bin/swd"):
      self.assertEqual(estimator._swd(), "/usr/local/bin/swd")

  def test_the_child_is_detached_and_found_from_the_vault_not_the_path(self):
    self.assertEqual(estimator._swd(), os.path.join(VAULT, "bin", "swd"))
    with mock.patch("subprocess.Popen") as popen:
      estimator.spawn(SID, "plan")
    argv, kw = popen.call_args[0][0], popen.call_args[1]
    self.assertEqual(argv, [os.path.join(VAULT, "bin", "swd"), "estimate", SID, "plan"])
    self.assertTrue(kw["start_new_session"])
    for fd in ("stdin", "stdout", "stderr"):
      self.assertEqual(kw[fd], subprocess.DEVNULL, fd)

  def test_it_works_with_no_swd_on_the_path(self):
    self.setting(estimator=1)
    with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
      self.start()
      self.fire(self.post("t1"))
      self.assertTrue(wait_for(lambda: (self.rec() or {}).get("milestones")))


if __name__ == "__main__":
  unittest.main()
