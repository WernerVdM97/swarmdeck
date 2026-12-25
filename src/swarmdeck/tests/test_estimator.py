import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from swarmdeck import estimator, ledger, state, store

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures", "estimator")
FAKE = os.path.join(FIX, "fake_model.py")
FAKE_TREE = os.path.join(FIX, "fake_tree.py")
TRANSCRIPT = os.path.join(FIX, "transcript.jsonl")
SRC = os.path.dirname(os.path.dirname(HERE))
NOW = time.mktime((2026, 12, 9, 12, 0, 0, 0, 0, -1))
SID = "00000000-0000-4000-8000-000000000001"


def rec(**kw):
  r = {"id": SID, "state": "running", "ts": NOW - 100, "pane": "%1", "source": "claude",
       "run_since": NOW - 300, "ticks": 5, "transcript": TRANSCRIPT}
  r.update(kw)
  return r


def planned(**kw):
  """A record whose run already has a plan, last graded 120 s ago at 5 ticks."""
  est = {"run": NOW - 300, "ticks": 5, "goal": "the goal", "try": NOW - 120, "fails": 0}
  est.update(kw.pop("est", {}))
  r = rec(milestones=[{"label": "a", "done": False}, {"label": "b", "done": False},
                      {"label": "c", "done": False}], estimate=0, est_at=NOW - 120, est=est)
  r.update(kw)
  return r


class Case(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest-estimator")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.conf = os.path.join(self.tmp, "swd.conf")
    self.log = os.path.join(self.tmp, "fake.log")
    p = mock.patch.dict(os.environ, {"SWD_STATE_DIR": os.path.join(self.tmp, "state"),
                                     "SWD_CONFIG": self.conf, "SWD_ESTIMATOR_CMD": FAKE,
                                     "FAKE_LOG": self.log})
    p.start()
    self.addCleanup(p.stop)
    for k in ("FAKE_REPLY", "FAKE_USD", "FAKE_EXIT", "FAKE_SLEEP", "FAKE_RAW"):
      os.environ.pop(k, None)

  def conf_set(self, **kw):
    with open(self.conf, "w") as f:
      f.write("".join("%s=%s\n" % kv for kv in kw.items()))

  def on(self, **kw):
    self.conf_set(estimator=1, **kw)

  def calls(self):
    try:
      with open(self.log) as f:
        return [json.loads(l) for l in f if l.strip()]
    except OSError:
      return []


class DueTest(Case):
  def test_off_by_default_and_when_zero(self):
    self.assertIsNone(estimator.due(rec(), NOW))
    self.conf_set(estimator=0)
    self.assertIsNone(estimator.due(rec(), NOW))

  def test_plan_once_per_run_after_a_short_delay(self):
    self.on()
    self.assertEqual(estimator.due(rec(), NOW), "plan")
    self.assertIsNone(estimator.due(rec(run_since=NOW - 5), NOW))  # a one-liner may be over
    self.assertIsNone(estimator.due(planned(), NOW - 100))  # not a plan again

  def test_a_new_run_plans_again(self):
    self.on()
    r = planned(run_since=NOW - 30)
    self.assertEqual(estimator.due(r, NOW), "plan")

  def test_grade_by_tool_calls(self):
    self.on()
    recent = dict(est_at=NOW - 30, est={"try": NOW - 30})
    self.assertIsNone(estimator.due(planned(ticks=9, **recent), NOW))
    self.assertEqual(estimator.due(planned(ticks=10, **recent), NOW), "grade")

  def test_grade_by_minutes(self):
    self.on()
    self.assertIsNone(estimator.due(planned(est_at=NOW - 100, est={"try": NOW - 100}), NOW))
    self.assertEqual(estimator.due(planned(est_at=NOW - 121, est={"try": NOW - 121}), NOW),
                     "grade")

  def test_never_more_often_than_a_minute(self):
    self.on()
    r = planned(ticks=500, est_at=NOW - 19, est={"try": NOW - 19})
    self.assertIsNone(estimator.due(r, NOW))
    self.assertEqual(estimator.due(dict(r, est_at=NOW - 20, est=dict(r["est"], **{"try": NOW - 20})),
                                   NOW), "grade")

  def test_settings_tune_the_checkpoints(self):
    self.on(estimator_ticks=3, estimator_minutes=1)
    self.assertEqual(estimator.due(planned(ticks=8), NOW), "grade")
    self.assertEqual(estimator.due(planned(est_at=NOW - 61, est={"try": NOW - 61}), NOW),
                     "grade")

  def test_states(self):
    self.on()
    for st in ("done", "idle", "gone", "spawned", "quiet", "error"):
      self.assertIsNone(estimator.due(rec(state=st), NOW), st)
    self.assertEqual(estimator.due(rec(state="waiting"), NOW), "plan")

  def test_never_headless_or_subagent_or_other_source(self):
    self.on()
    self.assertIsNone(estimator.due(rec(headless=True), NOW))
    r = rec()
    del r["pane"]
    self.assertIsNone(estimator.due(r, NOW))
    self.assertIsNone(estimator.due(rec(parent="other"), NOW))
    self.assertIsNone(estimator.due(rec(source="codex"), NOW))

  def test_needs_a_transcript(self):
    self.on()
    r = rec()
    del r["transcript"]
    self.assertIsNone(estimator.due(r, NOW))

  def test_garbage_record(self):
    self.on()
    self.assertIsNone(estimator.due(None, NOW))
    self.assertIsNone(estimator.due({"id": SID}, NOW))
    self.assertIsNone(estimator.due(rec(run_since="x"), NOW))
    self.assertIn(estimator.due(rec(ticks="x", est="x", milestones="x"), NOW), (None, "plan"))

  def test_cap_reached_pauses(self):
    self.on()
    ledger.note_estimate(usd=0.03, now=NOW)
    self.assertEqual(estimator.due(rec(), NOW), "plan")
    ledger.note_estimate(usd=0.02, now=NOW)
    self.assertIsNone(estimator.due(rec(), NOW))
    self.assertIsNone(estimator.due(planned(ticks=99), NOW))
    # the next local day starts afresh
    self.assertEqual(estimator.due(rec(run_since=NOW + 86400 - 300), NOW + 86400), "plan")

  def test_cap_setting_and_zero_cap(self):
    self.on(estimator_cap=0.5)
    ledger.note_estimate(usd=0.2, now=NOW)
    self.assertEqual(estimator.due(rec(), NOW), "plan")
    self.on(estimator_cap=0)
    self.assertIsNone(estimator.due(rec(), NOW))

  def test_one_in_flight(self):
    self.on()
    self.assertTrue(estimator.acquire(SID))
    self.assertIsNone(estimator.due(rec(), NOW + 1))
    self.assertFalse(estimator.acquire(SID))
    estimator.release(SID)
    self.assertEqual(estimator.due(rec(), NOW + 1), "plan")

  def test_other_agents_are_independent(self):
    self.on()
    self.assertTrue(estimator.acquire(SID))
    self.addCleanup(estimator.release, SID)
    self.assertTrue(estimator.acquire("other"))
    self.addCleanup(estimator.release, "other")

  def test_failures_back_off_then_stop_for_the_run(self):
    self.on()
    r = rec(est={"run": None, "fails": 1, "fail_run": NOW - 300, "try": NOW - 10})
    self.assertIsNone(estimator.due(r, NOW))  # MIN_GAP between attempts
    r = rec(est={"fails": 1, "fail_run": NOW - 300, "try": NOW - 21})
    self.assertEqual(estimator.due(r, NOW), "plan")
    r = rec(est={"fails": 3, "fail_run": NOW - 300, "try": NOW - 600})
    self.assertIsNone(estimator.due(r, NOW))
    r = rec(est={"fails": 3, "fail_run": NOW - 900, "try": NOW - 600})  # an earlier run's
    self.assertEqual(estimator.due(r, NOW), "plan")


class StatusTest(Case):
  def test_status(self):
    self.on()
    ledger.note_estimate(usd=0.01, now=NOW)
    s = estimator.status(NOW)
    self.assertEqual((s["on"], s["cap"], s["today"], s["month"], s["paused"]),
                     (True, 0.05, 0.01, 0.01, False))
    ledger.note_estimate(usd=0.04, now=NOW)
    self.assertTrue(estimator.status(NOW)["paused"])
    self.conf_set(estimator=0)
    self.assertFalse(estimator.status(NOW)["on"])
    self.assertFalse(estimator.status(NOW)["paused"])


def line(**o):
  return json.dumps(o)


def write(path, lines):
  with open(path, "w") as f:
    f.write("\n".join(lines) + "\n")


class DigestTest(Case):
  def path(self, name="t.jsonl"):
    return os.path.join(self.tmp, name)

  def test_fixture_plan_digest(self):
    d = estimator.digest(rec(), "plan")
    self.assertIn("Add a retry to the upload job", d)
    self.assertIn("The job has no retry; adding one now.", d)
    self.assertIn("Read", d)
    self.assertIn("Edit", d)

  def test_the_agents_own_task_list_is_not_in_the_digest(self):
    for r, purpose in ((rec(), "plan"), (planned(est_at=None), "grade")):
      d = estimator.digest(r, purpose)
      self.assertIn("TodoWrite", d)  # the tool's name, like any other
      for part in ("in_progress", "add retry", "write test", "Todo state"):
        self.assertNotIn(part, d)

  def test_the_whole_digest_of_a_plan_and_a_grade(self):
    write(self.path(), [
      line(type="user", message={"role": "user", "content": "Add a retry"}),
      line(type="assistant", message={"role": "assistant", "content": [
        {"type": "text", "text": "Reading the job."},
        {"type": "tool_use", "id": "t1", "name": "Read", "input": {}},
        {"type": "tool_use", "id": "t2", "name": "Read", "input": {}},
        {"type": "tool_use", "id": "t3", "name": "Edit", "input": {}}]})])
    end = "Recent assistant notes:\n- Reading the job.\nRecent tools: Read x2, Edit"
    self.assertEqual(estimator.digest(rec(transcript=self.path(), title="Retry"), "plan"),
                     "Goal (the user's latest prompt): Add a retry\nSession title: Retry\n" + end)
    self.assertEqual(estimator.digest(planned(transcript=self.path()), "grade"),
                     "Goal: the goal\nMilestones:\n[ ] 1. a\n[ ] 2. b\n[ ] 3. c\n"
                     "Previous estimate: 0%\n" + end)

  def test_no_tool_results_inputs_or_paths(self):
    d = estimator.digest(rec(), "plan")
    for secret in ("SECRET", "hunter2", "api_key", "/home/x", "Authorization"):
      self.assertNotIn(secret, d)

  def test_bounded_whatever_the_transcript(self):
    lines = [line(type="user", message={"role": "user", "content": "goal " * 5000})]
    for i in range(400):
      lines.append(line(type="assistant", message={"role": "assistant", "content": [
        {"type": "text", "text": ("step %d " % i) * 300},
        {"type": "tool_use", "id": "t%d" % i, "name": "Tool%d" % (i % 50), "input": {}}]}))
    write(self.path(), lines)
    for purpose, r in (("plan", rec(transcript=self.path())),
                       ("grade", planned(transcript=self.path()))):
      d = estimator.digest(r, purpose)
      self.assertLessEqual(len(d), estimator.MAX_DIGEST, purpose)
      self.assertGreater(len(d), 500)

  def test_reads_only_the_tail(self):
    old = line(type="assistant", message={"role": "assistant", "content": [
      {"type": "text", "text": "ANCIENT-SUMMARY"}]})
    pad = line(type="assistant", message={"role": "assistant", "content": [
      {"type": "text", "text": "x" * 1000}]})
    write(self.path(), [line(type="user", message={"role": "user", "content": "the goal"}), old]
          + [pad] * 600 + [line(type="assistant", message={"role": "assistant", "content": [
            {"type": "text", "text": "RECENT-SUMMARY"}]})])
    self.assertGreater(os.path.getsize(self.path()), 2 * estimator.TAIL_BYTES)
    d = estimator.digest(planned(transcript=self.path()), "grade")
    self.assertIn("RECENT-SUMMARY", d)
    self.assertNotIn("ANCIENT-SUMMARY", d)

  def test_plan_goal_is_the_latest_prompt_not_a_wrapper(self):
    write(self.path(), [
      line(type="user", message={"role": "user", "content": "first ask"}),
      line(type="user", message={"role": "user", "content": "<command-name>/x</command-name>"}),
      line(type="user", isMeta=True, message={"role": "user", "content": "meta text"}),
      line(type="user", message={"role": "user", "content": [{"type": "text", "text": "second ask"}]}),
      line(type="user", isSidechain=True, message={"role": "user", "content": "sidechain ask"})])
    d = estimator.digest(rec(transcript=self.path()), "plan")
    self.assertIn("second ask", d)
    self.assertNotIn("sidechain", d)
    self.assertNotIn("meta text", d)
    self.assertNotIn("command-name", d)

  def test_grade_carries_goal_milestones_and_previous_estimate(self):
    r = planned(estimate=35, next="fix the ordering test", est={"goal": "Ship the thing"},
                milestones=[{"label": "read", "done": True}, {"label": "build", "done": False}])
    d = estimator.digest(r, "grade")
    self.assertIn("Ship the thing", d)
    self.assertIn("[x] 1. read", d)
    self.assertIn("[ ] 2. build", d)
    self.assertIn("35", d)
    self.assertIn("fix the ordering test", d)

  def test_unreadable_or_missing(self):
    self.assertIsNone(estimator.digest(rec(transcript=self.path("none.jsonl")), "plan"))
    self.assertIsNone(estimator.digest(rec(transcript="relative.jsonl"), "plan"))
    self.assertIsNone(estimator.digest(rec(transcript=None), "plan"))
    write(self.path(), ["not json", "[1]", "{"])
    self.assertIsNone(estimator.digest(rec(transcript=self.path()), "plan"))

  def test_digest_is_ascii_safe_text(self):
    write(self.path(), [line(type="user", message={"role": "user", "content": "go\x00\x1b[31m on"}),
                        line(type="assistant", message={"role": "assistant", "content": [
                          {"type": "text", "text": "line1\nline2\r\n\ttab"}]})])
    d = estimator.digest(rec(transcript=self.path()), "plan")
    self.assertNotIn("\x00", d)
    self.assertNotIn("\x1b", d)


class ParseTest(unittest.TestCase):
  def p(self, obj, purpose="grade", n=3):
    return estimator.parse_reply(obj if isinstance(obj, str) else json.dumps(obj), purpose, n)

  def test_grade(self):
    r = self.p({"pct": 47, "milestones_done": [1, 2], "next": "run it", "confidence": 0.8})
    self.assertEqual((r["pct"], r["done"], r["next"], r["conf"]), (45, [1, 2], "run it", 0.8))

  def test_five_step_buckets_and_clamp(self):
    for raw, want in ((0, 0), (2, 0), (3, 5), (62, 60), (63, 65), (99, 100), (250, 100), (-9, 0)):
      r = self.p({"pct": raw, "milestones_done": [], "next": "x", "confidence": 0.5})
      self.assertEqual(r["pct"], want, raw)

  def test_plan(self):
    r = self.p({"pct": 0, "milestones": ["a", "b", "c"], "milestones_done": [], "next": "go",
                "confidence": 0.6}, "plan")
    self.assertEqual(r["milestones"], ["a", "b", "c"])

  def test_plan_needs_3_to_7_milestones(self):
    base = {"pct": 0, "milestones_done": [], "next": "go", "confidence": 0.6}
    with self.assertRaises(ValueError):
      self.p(dict(base, milestones=["a", "b"]), "plan")
    r = self.p(dict(base, milestones=["m%d" % i for i in range(10)]), "plan")
    self.assertEqual(len(r["milestones"]), 7)
    with self.assertRaises(ValueError):
      self.p(base, "plan")

  def test_fenced_and_chatty_replies(self):
    body = '{"pct": 10, "milestones_done": [], "next": "x", "confidence": 0.5}'
    self.assertEqual(self.p("```json\n%s\n```" % body)["pct"], 10)
    self.assertEqual(self.p("Here you go: %s thanks" % body)["pct"], 10)

  def test_done_must_index_the_milestones(self):
    r = self.p({"pct": 50, "milestones_done": [0, 2, 9, 2, "x"], "next": "x", "confidence": 1})
    self.assertEqual(r["done"], [2])
    r = self.p({"pct": 50, "milestones_done": 2, "next": "x", "confidence": 1})
    self.assertEqual(r["done"], [1, 2])

  def test_next_is_cleaned(self):
    r = self.p({"pct": 5, "milestones_done": [], "next": "a\nb\x1b[31m " + "z" * 500,
                "confidence": 0.5})
    self.assertNotIn("\n", r["next"])
    self.assertNotIn("\x1b", r["next"])
    self.assertLessEqual(len(r["next"]), estimator.MAX_NEXT)

  def test_confidence(self):
    ok = {"pct": 5, "milestones_done": [], "next": "x"}
    self.assertEqual(self.p(dict(ok, confidence=80))["conf"], 0.8)
    self.assertEqual(self.p(dict(ok, confidence=0.123456))["conf"], 0.12)
    for bad in ("high", None, True, -1, 500):
      with self.assertRaises(ValueError):
        self.p(dict(ok, confidence=bad))

  def test_garbage(self):
    for raw in ("", "nope", "[1,2]", "{", '{"pct": "high"}', '{"pct": true}',
                '{"pct": NaN, "milestones_done": [], "next": "x", "confidence": 1}',
                '{"pct": 5, "milestones_done": [], "confidence": 1}',
                '{"pct": 5, "milestones_done": [], "next": "", "confidence": 1}'):
      with self.assertRaises(ValueError, msg=raw):
        self.p(raw)
    with self.assertRaises(ValueError):
      estimator.parse_reply(None, "grade", 3)


class CallTest(Case):
  def test_fake_command_round_trip(self):
    self.on()
    text, usage, usd, ms = estimator.call_model("the prompt", "grade")
    self.assertEqual(json.loads(text)["pct"], 42)
    self.assertEqual(usage, {"tokens_in": 2, "tokens_out": 90, "cache_read": 1000,
                             "cache_write": 300, "model": "claude-haiku-fake"})
    self.assertEqual(usd, 0.0004)
    self.assertIsInstance(ms, int)
    c = self.calls()[0]
    self.assertEqual((c["argv"], c["prompt"], c["marker"]), (["grade"], "the prompt", "1"))

  def test_marker_set_and_pane_removed(self):
    self.on()
    with mock.patch.dict(os.environ, {"TMUX_PANE": "%7", "SWD_ESTIMATOR": ""}):
      estimator.call_model("p", "plan")
    c = self.calls()[0]
    self.assertEqual(c["marker"], "1")
    self.assertIsNone(c["pane"])

  def test_real_command_line(self):
    self.on(estimator_model="sonnet")
    os.environ.pop("SWD_ESTIMATOR_CMD")
    out = json.dumps({"result": "{}", "total_cost_usd": 0.001, "usage": {}})
    with mock.patch("subprocess.Popen") as run:
      run.return_value.communicate.return_value = (out, "")
      run.return_value.returncode = 0
      estimator.call_model("DIGEST", "plan")
    argv, kw = run.call_args[0][0], run.call_args[1]
    self.assertEqual(run.return_value.communicate.call_args[1]["timeout"], estimator.TIMEOUT)
    self.assertTrue(kw["start_new_session"])
    self.assertEqual(argv[:2], ["claude", "-p"])
    self.assertEqual(argv[argv.index("--model") + 1], "sonnet")
    self.assertEqual(argv[argv.index("--output-format") + 1], "json")
    self.assertEqual(argv[argv.index("--tools") + 1], "")
    self.assertEqual(argv[argv.index("--setting-sources") + 1], "")
    self.assertEqual(argv[argv.index("--settings") + 1], "{}")
    for flag in ("--strict-mcp-config", "--no-session-persistence", "--disable-slash-commands"):
      self.assertIn(flag, argv)
    self.assertIn("--system-prompt", argv)
    self.assertEqual(argv[-1], "DIGEST")
    self.assertEqual(kw["stdin"], subprocess.DEVNULL)
    self.assertEqual(kw["env"]["SWD_ESTIMATOR"], "1")
    self.assertEqual(kw["env"]["CLAUDE_CODE_MAX_OUTPUT_TOKENS"], estimator.MAX_OUTPUT_TOKENS)
    self.assertLessEqual(int(estimator.MAX_OUTPUT_TOKENS), 1024)
    self.assertIn("--max-budget-usd", argv)
    self.assertNotIn("TMUX_PANE", kw["env"])

  def test_bad_model_setting_falls_back(self):
    self.on(estimator_model="--evil")
    os.environ.pop("SWD_ESTIMATOR_CMD")
    with mock.patch("subprocess.Popen") as run:
      run.return_value.communicate.return_value = (json.dumps({"result": "{}"}), "")
      run.return_value.returncode = 0
      estimator.call_model("D", "grade")
    argv = run.call_args[0][0]
    self.assertEqual(argv[argv.index("--model") + 1], "haiku")

  def test_timeout(self):
    self.on()
    os.environ["FAKE_SLEEP"] = "5"
    with mock.patch.object(estimator, "TIMEOUT", 0.3):
      with self.assertRaises(estimator.CallError) as cm:
        estimator.call_model("p", "grade")
    self.assertIn("timed out", str(cm.exception))

  def test_failures_raise(self):
    self.on()
    for env in ({"FAKE_EXIT": "3"}, {"FAKE_RAW": "not json"}, {"FAKE_RAW": "[1]"},
                {"FAKE_RAW": json.dumps({"is_error": True, "result": "boom", "total_cost_usd": 0.002})}):
      with mock.patch.dict(os.environ, env):
        with self.assertRaises(estimator.CallError, msg=str(env)):
          estimator.call_model("p", "grade")

  def test_failed_call_keeps_its_cost(self):
    self.on()
    os.environ["FAKE_RAW"] = json.dumps({"is_error": True, "result": "boom",
                                         "total_cost_usd": 0.002, "usage": {"input_tokens": 5}})
    with self.assertRaises(estimator.CallError) as cm:
      estimator.call_model("p", "grade")
    self.assertEqual(cm.exception.usd, 0.002)
    self.assertEqual(cm.exception.usage["tokens_in"], 5)

  def test_missing_command(self):
    self.on()
    os.environ["SWD_ESTIMATOR_CMD"] = os.path.join(self.tmp, "nope")
    with self.assertRaises(estimator.CallError):
      estimator.call_model("p", "grade")


class RunTest(Case):
  def save(self, r):
    store.save(r)

  def stored(self):
    return store.load(SID)

  def test_plan_writes_the_record_and_ledger(self):
    self.on()
    self.save(rec())
    self.assertEqual(estimator.run(SID, "plan", NOW), "ok")
    r = self.stored()
    self.assertEqual([m["label"] for m in r["milestones"]],
                     ["read the code", "write the tests", "implement", "verify"])
    self.assertTrue(all(m["done"] is False for m in r["milestones"]))
    self.assertEqual((r["estimate"], r["next"], r["est_conf"], r["est_at"]),
                     (0, "write the tests", 0.7, NOW))
    self.assertEqual(r["est"]["run"], NOW - 300)
    self.assertIn("Add a retry", r["est"]["goal"])
    self.assertEqual(r["est"]["ticks"], 5)
    self.assertEqual(r["est"]["fails"], 0)
    self.assertEqual(r["state"], "running")  # state untouched
    self.assertEqual(ledger.spent_today("estimator", NOW), 0.0004)
    day = ledger._load_day(ledger.day_of(NOW))
    c = day["calls"][0]
    self.assertEqual((c["purpose"], c["ok"], c["agent"], c["model"], c["tokens_out"]),
                     ("plan", True, SID, "claude-haiku-fake", 90))
    self.assertIn("ms", c)
    self.assertNotIn("Add a retry", json.dumps(day))  # the ledger holds no prompt

  def test_then_grade(self):
    self.on()
    self.save(rec(ticks=30))
    estimator.run(SID, "plan", NOW)
    self.assertIsNone(estimator.due(self.stored(), NOW + 10))
    r = self.stored()
    self.assertEqual(estimator.due(dict(r, ticks=60), NOW + 90), "grade")
    self.save(dict(r, ticks=60))
    self.assertEqual(estimator.run(SID, "grade", NOW + 90), "ok")
    r = self.stored()
    self.assertEqual((r["estimate"], r["est_at"]), (40, NOW + 90))
    self.assertEqual([m["done"] for m in r["milestones"]], [True, False, False, False])
    self.assertEqual(r["est"]["ticks"], 60)
    c = self.calls()
    self.assertEqual([x["argv"] for x in c], [["plan"], ["grade"]])
    self.assertIn("[ ] 2. write the tests", c[1]["prompt"])  # the plan went in
    self.assertEqual(len(ledger._load_day(ledger.day_of(NOW))["calls"]), 2)

  def test_not_due_returns_without_a_call(self):
    self.on()
    self.save(rec(state="done"))
    self.assertEqual(estimator.run(SID, "plan", NOW), "skipped")
    self.assertEqual(self.calls(), [])
    self.assertEqual(estimator.run("missing", "plan", NOW), "skipped")
    self.save(rec())
    self.assertEqual(estimator.run(SID, "grade", NOW), "skipped")  # due says plan
    self.assertEqual(self.calls(), [])

  def test_setting_off_is_free(self):
    self.save(rec())
    self.assertEqual(estimator.run(SID, "plan", NOW), "skipped")
    self.assertEqual(self.calls(), [])
    self.assertEqual(ledger.spent_today("estimator", NOW), 0)

  def test_cap_reached_no_call(self):
    self.on()
    self.save(rec())
    ledger.note_estimate(usd=0.05, now=NOW)
    self.assertEqual(estimator.run(SID, "plan", NOW), "skipped")
    self.assertEqual(self.calls(), [])

  def test_garbage_reply_is_a_failed_call_that_still_costs(self):
    self.on()
    self.save(rec())
    os.environ["FAKE_REPLY"] = "I cannot help with that"
    self.assertEqual(estimator.run(SID, "plan", NOW), "failed")
    r = self.stored()
    self.assertNotIn("milestones", r)
    self.assertEqual((r["est"]["fails"], r["est"]["try"], r["est"]["fail_run"]),
                     (1, NOW, NOW - 300))
    c = ledger._load_day(ledger.day_of(NOW))["calls"][0]
    self.assertEqual((c["ok"], c["usd"], c["purpose"]), (False, 0.0004, "plan"))
    self.assertIsNone(estimator.due(r, NOW + 10))  # backs off
    self.assertEqual(estimator.due(r, NOW + 21), "plan")

  def test_three_failures_stop_the_run(self):
    self.on()
    self.save(rec())
    os.environ["FAKE_REPLY"] = "x"
    t = NOW
    for _ in range(3):
      self.assertEqual(estimator.run(SID, "plan", t), "failed")
      t += 61
    self.assertIsNone(estimator.due(self.stored(), t))
    self.assertEqual(len(self.calls()), 3)

  def test_timeout_is_recorded_failed(self):
    self.on()
    self.save(rec())
    os.environ["FAKE_SLEEP"] = "5"
    with mock.patch.object(estimator, "TIMEOUT", 0.3):
      self.assertEqual(estimator.run(SID, "plan", NOW), "failed")
    c = ledger._load_day(ledger.day_of(NOW))["calls"][0]
    self.assertFalse(c["ok"])
    self.assertEqual(c["usd"], float(estimator.MAX_BUDGET))  # up to the per-call budget
    self.assertNotIn("est_at", self.stored())

  def test_call_error_cost_is_kept(self):
    self.on()
    self.save(rec())
    os.environ["FAKE_RAW"] = json.dumps({"is_error": True, "result": "x", "total_cost_usd": 0.003})
    self.assertEqual(estimator.run(SID, "plan", NOW), "failed")
    self.assertEqual(ledger.spent_today("estimator", NOW), 0.003)

  def test_lock_released_after_every_outcome(self):
    self.on()
    self.save(rec())
    os.environ["FAKE_REPLY"] = "x"
    estimator.run(SID, "plan", NOW)
    self.assertFalse(estimator.in_flight(SID))
    os.environ.pop("FAKE_REPLY")
    estimator.run(SID, "plan", NOW + 61)
    self.assertFalse(estimator.in_flight(SID))

  def test_one_in_flight_second_run_skips(self):
    self.on()
    self.save(rec())
    self.assertTrue(estimator.acquire(SID))
    self.addCleanup(estimator.release, SID)
    self.assertEqual(estimator.run(SID, "plan", NOW + 1), "skipped")
    self.assertEqual(self.calls(), [])

  def test_never_resurrects_a_gone_record(self):
    self.on()
    self.save(rec())

    def gone(prompt, purpose, settings=None, source=None):
      store.update(SID, lambda r: {"id": SID, "state": "gone", "ts": NOW + 1})
      return ('{"pct": 5, "milestones": ["a","b","c"], "milestones_done": [], "next": "x", '
              '"confidence": 0.5}', {}, 0.001, 10)

    with mock.patch.object(estimator, "call_model", gone):
      self.assertEqual(estimator.run(SID, "plan", NOW), "stale")
    self.assertEqual(self.stored()["state"], "gone")
    self.assertNotIn("milestones", self.stored())
    self.assertEqual(ledger.spent_today("estimator", NOW), 0.001)  # the spend still counts

    store.delete(SID)

    def deleted(prompt, purpose, settings=None, source=None):
      store.delete(SID)
      return ('{"pct": 5}', {}, 0.0, 1)

    self.save(rec())
    with mock.patch.object(estimator, "call_model", deleted):
      estimator.run(SID, "plan", NOW + 100)
    self.assertIsNone(self.stored())

  def test_a_new_run_during_the_call_is_not_overwritten(self):
    self.on()
    self.save(rec())

    def newrun(prompt, purpose, settings=None, source=None):
      store.update(SID, lambda r: dict(r, run_since=NOW + 5))
      return ('{"pct": 5, "milestones": ["a","b","c"], "milestones_done": [], "next": "x", '
              '"confidence": 0.5}', {}, 0.001, 10)

    with mock.patch.object(estimator, "call_model", newrun):
      self.assertEqual(estimator.run(SID, "plan", NOW), "stale")
    self.assertNotIn("milestones", self.stored())

  def test_no_transcript_no_call(self):
    self.on()
    self.save(rec(transcript=os.path.join(self.tmp, "none.jsonl")))
    self.assertEqual(estimator.run(SID, "plan", NOW), "skipped")
    self.assertEqual(self.calls(), [])

  def test_seam_is_used_by_run(self):
    self.on()
    self.save(rec())
    seen = []

    def fake(prompt, purpose, settings=None, source=None):
      seen.append((purpose, len(prompt)))
      return ('{"pct": 12, "milestones": ["a","b","c"], "milestones_done": [1], "next": "n", '
              '"confidence": 0.9}', {"tokens_in": 1}, 0.0002, 7)

    with mock.patch.object(estimator, "call_model", fake):
      self.assertEqual(estimator.run(SID, None, NOW), "ok")  # purpose from due
    self.assertEqual(seen[0][0], "plan")
    self.assertEqual(self.stored()["estimate"], 10)

  def test_never_raises(self):
    self.on()
    self.save(rec())
    with mock.patch.object(estimator, "call_model", side_effect=RuntimeError("x")):
      self.assertEqual(estimator.run(SID, "plan", NOW), "failed")
    self.assertFalse(estimator.in_flight(SID))


class SpawnTest(Case):
  def test_spawn_is_detached(self):
    with mock.patch("subprocess.Popen") as popen:
      estimator.spawn(SID, "grade")
    argv, kw = popen.call_args[0][0], popen.call_args[1]
    self.assertEqual(argv[1:], ["estimate", SID, "grade"])
    self.assertTrue(argv[0].endswith(os.path.join("bin", "swd")))
    self.assertEqual((kw["stdin"], kw["stdout"], kw["stderr"]),
                     (subprocess.DEVNULL,) * 3)
    self.assertTrue(kw["start_new_session"])

  def test_maybe_spawn_only_when_due(self):
    self.on()
    store.save(rec())
    with mock.patch.object(estimator, "spawn") as sp:
      estimator.maybe_spawn(SID, NOW)
      sp.assert_called_once_with(SID, "plan")
    os.unlink(estimator._spawn_path(SID))
    with mock.patch.object(estimator, "spawn") as sp:
      estimator.maybe_spawn(SID, NOW - 295)  # run only 5 s old
      estimator.maybe_spawn("missing", NOW)
      sp.assert_not_called()

  def test_maybe_spawn_off_costs_nothing(self):
    store.save(rec())
    with mock.patch.object(estimator, "spawn") as sp:
      self.assertIsNone(estimator.maybe_spawn(SID, NOW))
      sp.assert_not_called()

  def test_spawn_never_raises(self):
    with mock.patch("subprocess.Popen", side_effect=OSError("no")):
      estimator.spawn(SID, "plan")


# ---------- review fixes ----------

HOLD = """
import fcntl, os, sys, time
fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
os.write(fd, b"0.0 1\\n")
print("held", flush=True)
time.sleep(60)
"""
RUN = "from swarmdeck import estimator; print(estimator.run(%r, %r, %r))"


def py(code, *args, **env):
  return subprocess.Popen([sys.executable, "-c", code] + list(args), stdout=subprocess.PIPE,
                          universal_newlines=True,
                          env=dict(os.environ, PYTHONPATH=SRC, **env))


class LockTest(Case):
  def holder(self):
    path = estimator._lock_path(SID)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    p = py(HOLD, path)
    self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close()))
    self.assertEqual(p.stdout.readline().strip(), "held")
    return p

  def test_two_processes_make_one_model_call(self):
    self.on()
    store.save(rec())
    os.environ["FAKE_SLEEP"] = "1.5"
    ps = [py(RUN % (SID, "plan", NOW)) for _ in range(2)]
    outs = sorted(p.communicate(timeout=60)[0].strip() for p in ps)
    self.assertEqual(outs, ["ok", "skipped"])
    self.assertEqual(len(self.calls()), 1)

  def test_a_held_lock_is_never_taken_over_whatever_its_timestamp(self):
    self.on()
    store.save(rec())
    self.holder()  # the file says it was taken at the epoch
    self.assertTrue(estimator.in_flight(SID))
    self.assertEqual(estimator.run(SID, "plan", NOW), "skipped")
    self.assertEqual(self.calls(), [])
    self.assertFalse(estimator.acquire(SID))

  def test_the_lock_dies_with_its_process(self):
    self.on()
    store.save(rec())
    p = self.holder()
    p.kill()
    p.wait(timeout=30)
    self.assertFalse(estimator.in_flight(SID))
    self.assertEqual(estimator.run(SID, "plan", NOW), "ok")

  def test_due_is_checked_again_once_the_lock_is_held(self):
    self.on()
    store.save(rec())
    real = estimator.acquire

    def sneaky(aid, *a):
      store.update(SID, lambda r: dict(r, est={"try": NOW}))  # a rival just finished a try
      return real(aid, *a)

    with mock.patch.object(estimator, "acquire", sneaky):
      self.assertEqual(estimator.run(SID, "plan", NOW), "skipped")
    self.assertEqual(self.calls(), [])
    self.assertFalse(estimator.in_flight(SID))


def age_marker(agent_id, secs):
  path = estimator._spawn_path(agent_id)
  t = time.time() - secs
  if os.path.exists(path):  # a finished child removes it
    os.utime(path, (t, t))


class ThrottleTest(Case):
  def test_rapid_hook_calls_spawn_one_child(self):
    self.on()
    store.save(rec())
    with mock.patch.object(estimator, "spawn") as sp:
      got = [estimator.maybe_spawn(SID, NOW) for _ in range(20)]
    self.assertEqual(sp.call_count, 1)
    self.assertEqual(got.count("plan"), 1)

  def test_the_marker_expires(self):
    self.on()
    store.save(rec())
    with mock.patch.object(estimator, "spawn") as sp:
      estimator.maybe_spawn(SID, NOW)
      age_marker(SID, estimator.SPAWN_TTL - 5)
      estimator.maybe_spawn(SID, NOW)
      self.assertEqual(sp.call_count, 1)
      age_marker(SID, estimator.SPAWN_TTL + 5)
      estimator.maybe_spawn(SID, NOW)
      self.assertEqual(sp.call_count, 2)

  def test_nothing_due_leaves_no_marker(self):
    self.on()
    store.save(rec(run_since=NOW - 5))
    with mock.patch.object(estimator, "spawn"):
      estimator.maybe_spawn(SID, NOW)
    self.assertFalse(os.path.exists(estimator._spawn_path(SID)))

  def test_an_unreadable_transcript_does_not_respawn_every_call(self):
    self.on()
    store.save(rec(transcript=os.path.join(self.tmp, "none.jsonl")))
    n = []

    def child(aid, purpose):
      n.append(purpose)
      estimator.run(aid, purpose, NOW + len(n))

    with mock.patch.object(estimator, "spawn", side_effect=child):
      for i in range(6):
        if i:
          age_marker(SID, estimator.SPAWN_TTL + 5)  # only the backoff may stop it
        estimator.maybe_spawn(SID, NOW + i)
    self.assertEqual(n, ["plan"])
    e = store.load(SID)["est"]
    self.assertEqual((e["fails"], e["fail_run"], e["try"]), (1, NOW - 300, NOW + 1))
    self.assertEqual(self.calls(), [])
    # and the run is given up on after MAX_FAILS
    for i in range(1, estimator.MAX_FAILS):
      self.assertEqual(estimator.run(SID, "plan", NOW + 100 * i), "skipped")
    self.assertIsNone(estimator.due(store.load(SID), NOW + 1000))


class CostTest(Case):
  FLOOR = 0.002

  def spent(self):
    return estimator._spent(NOW)

  def test_floor_value(self):
    self.assertEqual(estimator.COST_FLOOR, self.FLOOR)

  def test_a_timeout_is_booked_at_the_per_call_budget(self):
    self.on()
    store.save(rec())
    os.environ["FAKE_SLEEP"] = "5"
    with mock.patch.object(estimator, "TIMEOUT", 0.3):
      self.assertEqual(estimator.run(SID, "plan", NOW), "failed")
    self.assertEqual(ledger.spent_today("estimator", NOW), float(estimator.MAX_BUDGET))

  def test_a_reply_that_is_not_json_charges_the_floor(self):
    self.on()
    store.save(rec())
    os.environ["FAKE_RAW"] = "not json"
    self.assertEqual(estimator.run(SID, "plan", NOW), "failed")
    self.assertEqual(ledger.spent_today("estimator", NOW), self.FLOOR)

  def test_a_missing_cost_charges_the_floor_even_on_success(self):
    self.on()
    store.save(rec())
    reply = {"pct": 0, "milestones": ["a", "b", "c"], "milestones_done": [], "next": "n",
             "confidence": 0.5}
    os.environ["FAKE_RAW"] = json.dumps({"result": json.dumps(reply)})
    self.assertEqual(estimator.run(SID, "plan", NOW), "ok")
    self.assertEqual(ledger.spent_today("estimator", NOW), self.FLOOR)

  def test_call_model_reports_an_unknown_cost_as_none(self):
    self.on()
    os.environ["FAKE_RAW"] = json.dumps({"result": "{}"})
    self.assertIsNone(estimator.call_model("p", "grade")[2])
    os.environ["FAKE_SLEEP"] = "5"
    os.environ.pop("FAKE_RAW")
    with mock.patch.object(estimator, "TIMEOUT", 0.3):
      with self.assertRaises(estimator.CallError) as cm:
        estimator.call_model("p", "grade")
    self.assertEqual(cm.exception.usd, float(estimator.MAX_BUDGET))

  def test_a_known_cost_is_charged_as_is(self):
    self.on()
    store.save(rec())
    os.environ["FAKE_USD"] = "0.0007"
    estimator.run(SID, "plan", NOW)
    self.assertEqual(ledger.spent_today("estimator", NOW), 0.0007)

  def test_the_note_is_retried(self):
    self.on()
    store.save(rec())
    real = ledger.note_estimate
    seen = []

    def flaky(**kw):
      seen.append(kw["usd"])
      return False if len(seen) == 1 else real(**kw)

    with mock.patch.object(ledger, "note_estimate", flaky):
      self.assertEqual(estimator.run(SID, "plan", NOW), "ok")
    self.assertEqual(len(seen), 2)
    self.assertEqual(ledger.spent_today("estimator", NOW), 0.0004)
    self.assertEqual(estimator._unbooked(NOW), 0.0)

  def test_a_note_that_keeps_failing_lands_in_the_sidecar_and_counts(self):
    self.on(estimator_cap=0.0005)
    store.save(rec())
    with mock.patch.object(ledger, "note_estimate", return_value=False) as note:
      self.assertEqual(estimator.run(SID, "plan", NOW), "ok")
    self.assertEqual(note.call_count, 2)
    self.assertEqual(ledger.spent_today("estimator", NOW), 0)
    self.assertEqual(estimator._unbooked(NOW), 0.0004)
    self.assertEqual(self.spent(), 0.0004)
    self.assertEqual(estimator.status(NOW)["today"], 0.0004)
    # a second unbooked call adds up, and the cap now bites
    estimator._unbooked_add(0.0002, NOW)
    self.assertEqual(estimator._unbooked(NOW), 0.0006)
    self.assertIsNone(estimator.due(rec(), NOW))
    self.assertTrue(estimator.status(NOW)["paused"])
    self.assertEqual(estimator._unbooked(NOW + 86400), 0.0)  # per day

  def test_a_note_that_raises_is_unbooked_too(self):
    self.on()
    store.save(rec())
    with mock.patch.object(ledger, "note_estimate", side_effect=OSError("disk")):
      self.assertEqual(estimator.run(SID, "plan", NOW), "ok")
    self.assertEqual(estimator._unbooked(NOW), 0.0004)

  def test_a_failed_note_of_an_unknown_cost_charges_the_floor(self):
    self.on()
    store.save(rec())
    os.environ["FAKE_RAW"] = "garbage"
    with mock.patch.object(ledger, "note_estimate", return_value=False):
      estimator.run(SID, "plan", NOW)
    self.assertEqual(estimator._unbooked(NOW), self.FLOOR)

  def corrupt(self, name, text='{"v":1,"calls":[{"usd":0.004'):
    d = ledger.ledger_dir()
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, name), "w") as f:
      f.write(text)

  def test_an_unreadable_day_file_pauses_the_estimator(self):
    self.on()
    self.assertEqual(estimator.due(rec(), NOW), "plan")
    self.corrupt(ledger.day_of(NOW) + ".json")
    self.assertIsNone(estimator.due(rec(), NOW))
    self.assertIsNone(estimator.due_final(done(), NOW))
    st = estimator.status(NOW)
    self.assertTrue(st["paused"])
    self.assertTrue(st["unreadable"])
    store.save(rec())
    self.assertEqual(estimator.run(SID, "plan", NOW), "skipped")
    self.assertEqual(self.calls(), [])

  def test_an_unreadable_quarantine_or_sidecar_pauses_it_too(self):
    self.on()
    self.corrupt(ledger.day_of(NOW) + ".json.bad", "nope")
    self.assertIsNone(estimator.due(rec(), NOW))
    os.unlink(os.path.join(ledger.ledger_dir(), ledger.day_of(NOW) + ".json.bad"))
    self.assertEqual(estimator.due(rec(), NOW), "plan")
    os.makedirs(os.path.dirname(estimator._unbooked_path(NOW)), exist_ok=True)
    with open(estimator._unbooked_path(NOW), "w") as f:
      f.write("{")
    self.assertIsNone(estimator.due(rec(), NOW))
    self.assertTrue(estimator.status(NOW)["paused"])

  def test_a_readable_quarantine_and_other_days_do_not_pause(self):
    self.on()
    self.corrupt(ledger.day_of(NOW) + ".json.bad", '{"v": 1}')
    self.corrupt(ledger.day_of(NOW - 86400) + ".json", "{")
    self.assertEqual(estimator.due(rec(), NOW), "plan")
    self.assertFalse(estimator.status(NOW)["unreadable"])

  def test_the_claude_call_has_its_own_budget_limit(self):
    argv = estimator.claude_argv("D", "plan", "haiku")
    self.assertEqual(argv[argv.index("--max-budget-usd") + 1], "0.01")
    self.assertEqual(argv[-1], "D")


class KillTest(Case):
  def test_a_timeout_kills_the_whole_process_group(self):
    self.on()
    pidfile = os.path.join(self.tmp, "grandchild.pid")
    os.environ.update({"SWD_ESTIMATOR_CMD": FAKE_TREE, "FAKE_PIDFILE": pidfile})
    with mock.patch.object(estimator, "TIMEOUT", 1.0):
      with self.assertRaises(estimator.CallError):
        estimator.call_model("p", "grade")
    with open(pidfile) as f:
      pid = int(f.read())
    self.addCleanup(lambda: self.kill(pid))
    for _ in range(50):
      if not self.alive(pid):
        break
      time.sleep(0.1)
    self.assertFalse(self.alive(pid), "the grandchild outlived the call")

  def alive(self, pid):
    try:
      os.kill(pid, 0)
    except OSError:
      return False
    try:  # a zombie awaiting its reaper is dead enough
      out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], stdout=subprocess.PIPE,
                           universal_newlines=True).stdout
    except OSError:
      return True
    return bool(out.strip()) and not out.strip().startswith("Z")

  def kill(self, pid):
    try:
      os.kill(pid, signal.SIGKILL)
    except OSError:
      pass


class StaleApplyTest(Case):
  """A result lands only on an active record of the run it was asked for."""

  def reply(self, purpose="plan"):
    return ('{"pct": 5, "milestones": ["a","b","c"], "milestones_done": [], "next": "x", '
            '"confidence": 0.5}', {}, 0.001, 10)

  def during(self, fn, purpose="plan", **kw):
    store.save(kw.get("rec") or rec())

    def call(prompt, p, settings=None, source=None):
      store.update(SID, fn)
      return self.reply()

    with mock.patch.object(estimator, "call_model", call):
      return estimator.run(SID, purpose, NOW)

  def test_a_record_that_finished_is_left_alone(self):
    self.on()
    for st in ("done", "idle", "error"):
      self.assertEqual(self.during(lambda r, st=st: dict(r, state=st)), "stale", st)
      self.assertNotIn("milestones", store.load(SID), st)
      self.assertNotIn("estimate", store.load(SID), st)
      self.assertEqual(store.load(SID)["state"], st)
    self.assertEqual(ledger.spent_today("estimator", NOW), 0.003)

  def test_waiting_quiet_and_spawned_still_apply(self):
    self.on()
    for st in ("waiting", "quiet", "spawned"):
      self.assertEqual(self.during(lambda r, st=st: dict(r, state=st)), "ok", st)
      self.assertEqual(store.load(SID)["estimate"], 5, st)
      store.delete(SID)

  def test_a_failed_try_obeys_the_same_rule(self):
    self.on()
    store.save(rec())

    def call(prompt, p, settings=None, source=None):
      store.update(SID, lambda r: dict(r, state="done"))
      return "garbage", {}, 0.001, 10

    with mock.patch.object(estimator, "call_model", call):
      self.assertEqual(estimator.run(SID, "plan", NOW), "stale")
    self.assertNotIn("est", store.load(SID))


def done(**kw):
  """A finished run that was planned and graded once, with 2 tool calls since."""
  kw = dict({"state": "done", "ticks": 7}, **kw)
  return planned(**kw)


class FinalTest(Case):
  def test_due_final(self):
    self.on()
    self.assertEqual(estimator.due_final(done(), NOW), "final")
    self.assertIsNone(estimator.due(done(), NOW))  # the ordinary checkpoints skip done

  def test_owed_however_few_tools_ran_since_the_last_grade(self):
    self.on()
    self.assertEqual(estimator.due_final(done(ticks=5), NOW), "final")
    self.assertEqual(estimator.due_final(done(ticks=7), NOW), "final")

  def test_once_per_run(self):
    self.on()
    r = done()
    r["est"]["final"] = r["run_since"]
    self.assertIsNone(estimator.due_final(r, NOW))
    r["est"]["final"] = r["run_since"] - 1000  # an earlier run's
    self.assertEqual(estimator.due_final(r, NOW), "final")

  def test_needs_a_plan_for_this_run(self):
    self.on()
    self.assertIsNone(estimator.due_final(done(est={"run": NOW - 900}), NOW))
    self.assertIsNone(estimator.due_final(done(milestones=[]), NOW))
    r = done()
    del r["milestones"]
    self.assertIsNone(estimator.due_final(r, NOW))

  def test_only_a_done_interactive_top_level_claude_agent(self):
    self.on()
    for st in ("running", "waiting", "idle", "error", "quiet", "spawned"):
      self.assertIsNone(estimator.due_final(done(state=st), NOW), st)
    self.assertIsNone(estimator.due_final(done(headless=True), NOW))
    self.assertIsNone(estimator.due_final(done(parent="p"), NOW))
    self.assertIsNone(estimator.due_final(done(source="codex"), NOW))
    r = done()
    del r["pane"]
    self.assertIsNone(estimator.due_final(r, NOW))
    r = done()
    del r["transcript"]
    self.assertIsNone(estimator.due_final(r, NOW))
    self.assertIsNone(estimator.due_final(None, NOW))

  def test_setting_cap_lock_and_failures(self):
    self.assertIsNone(estimator.due_final(done(), NOW))  # off
    self.on()
    ledger.note_estimate(usd=0.05, now=NOW)
    self.assertIsNone(estimator.due_final(done(), NOW))
    self.on(estimator_cap=1)
    self.assertEqual(estimator.due_final(done(), NOW), "final")
    self.assertTrue(estimator.acquire(SID))
    self.assertIsNone(estimator.due_final(done(), NOW))
    estimator.release(SID)
    failing = done(est={"fails": 3, "fail_run": NOW - 300, "try": NOW - 600})
    self.assertIsNone(estimator.due_final(failing, NOW))
    again = done(est={"fails": 1, "fail_run": NOW - 300, "try": NOW - 10})
    self.assertIsNone(estimator.due_final(again, NOW))
    self.assertEqual(estimator.due_final(again, NOW + 11), "final")

  def test_run_final_grades_a_done_record_and_keeps_its_pct(self):
    self.on()
    store.save(done())
    os.environ["FAKE_REPLY"] = ('{"pct": 93, "milestones_done": [1, 2, 3], "next": "wrap up", '
                                '"confidence": 0.8}')
    self.assertEqual(estimator.run(SID, "final", NOW), "ok")
    r = store.load(SID)
    self.assertEqual((r["state"], r["estimate"], r["next"], r["est_at"]),
                     ("done", 95, "wrap up", NOW))
    self.assertEqual(r["est"]["final"], NOW - 300)
    self.assertEqual(r["est"]["ticks"], 7)
    self.assertEqual([m["done"] for m in r["milestones"]], [True, True, True])
    c = self.calls()
    self.assertEqual([x["argv"] for x in c], [["final"]])
    self.assertIn("[ ] 2. b", c[0]["prompt"])
    self.assertEqual(estimator.run(SID, "final", NOW + 10), "skipped")  # once per run
    self.assertEqual(len(self.calls()), 1)

  def test_run_final_refuses_when_not_due(self):
    self.on()
    store.save(done(est={"final": NOW - 300}))
    self.assertEqual(estimator.run(SID, "final", NOW), "skipped")
    store.save(rec())
    self.assertEqual(estimator.run(SID, "final", NOW), "skipped")
    self.assertEqual(self.calls(), [])

  def test_a_failed_final_is_a_try_not_the_final(self):
    self.on()
    store.save(done())
    os.environ["FAKE_REPLY"] = "garbage"
    self.assertEqual(estimator.run(SID, "final", NOW), "failed")
    r = store.load(SID)
    self.assertEqual((r["est"]["fails"], r["est"]["try"], r["state"]), (1, NOW, "done"))
    self.assertNotIn("final", r["est"])
    self.assertEqual(r["estimate"], 0)  # untouched

  def test_apply_accepts_the_same_run_or_none_and_discards_another(self):
    self.on()

    def run_with(fn):
      store.save(done())

      def call(prompt, p, settings=None, source=None):
        store.update(SID, fn)
        return ('{"pct": 90, "milestones_done": [1], "next": "n", "confidence": 0.9}',
                {}, 0.001, 5)

      with mock.patch.object(estimator, "call_model", call):
        return estimator.run(SID, "final", NOW)

    # the user already looked at it: seen drops the run key, the run is still the one asked about
    def seen(r):
      r = dict(r, state="idle")
      del r["run_since"]
      return r
    self.assertEqual(run_with(seen), "ok")
    self.assertEqual((store.load(SID)["estimate"], store.load(SID)["state"]), (90, "idle"))
    # a new run started
    self.assertEqual(run_with(lambda r: dict(r, state="running", run_since=NOW + 5)), "stale")
    self.assertEqual(store.load(SID)["estimate"], 0)
    self.assertNotIn("final", store.load(SID)["est"])
    # tombstoned: never resurrected
    self.assertEqual(run_with(lambda r: {"id": SID, "state": "gone", "ts": NOW + 1}), "stale")
    self.assertEqual(store.load(SID)["state"], "gone")

  def test_run_as_final_does_not_land_after_a_newer_run(self):
    self.on()
    store.save(done())

    def run_b(r):  # prompt, done, seen: run B came and went while A's final was in flight
      for name, ts in (("prompt", NOW + 1), ("done", NOW + 3), ("seen", NOW + 4)):
        r = state.apply_event(r, {"id": SID, "event": name, "ts": ts})[1]
      return r

    def call(prompt, p, settings=None, source=None):
      store.update(SID, run_b)
      return ('{"pct": 95, "milestones_done": [1], "next": "RUN A", "confidence": 0.9}',
              {}, 0.001, 5)

    with mock.patch.object(estimator, "call_model", call):
      self.assertEqual(estimator.run(SID, "final", NOW), "stale")
    r = store.load(SID)
    self.assertEqual(r["state"], "idle")
    self.assertNotIn("estimate", r)
    self.assertNotIn("next", r)

  def test_a_grade_cannot_land_on_a_done_record(self):
    self.on()
    store.save(planned(ticks=60))

    def call(prompt, p, settings=None, source=None):
      store.update(SID, lambda r: dict(r, state="done"))
      pct = 90 if p == "grade" else 50
      return ('{"pct": %d, "milestones_done": [1], "next": "n", "confidence": 0.9}' % pct, {}, 0.001, 5)

    with mock.patch.object(estimator, "call_model", call):
      self.assertEqual(estimator.run(SID, "grade", NOW), "stale")
    r = store.load(SID)
    # the grade never lands; the run stopped during it, so the final grade follows at once
    self.assertEqual((r["estimate"], r["est"]["final"]), (50, NOW - 300))

  def test_maybe_spawn_final_is_the_stop_hook_entry(self):
    self.on()
    store.save(done())
    with mock.patch.object(estimator, "spawn") as sp:
      self.assertEqual(estimator.maybe_spawn(SID, purpose="final", now=NOW), "final")
      sp.assert_called_once_with(SID, "final")
    with mock.patch.object(estimator, "spawn") as sp:  # an ordinary event never starts a final
      os.unlink(estimator._spawn_path(SID))
      self.assertIsNone(estimator.maybe_spawn(SID, now=NOW))
      sp.assert_not_called()
    store.save(done(est={"final": NOW - 300}))  # already graded after the stop
    with mock.patch.object(estimator, "spawn") as sp:
      self.assertIsNone(estimator.maybe_spawn(SID, purpose="final", now=NOW))
      sp.assert_not_called()

  def test_the_final_shares_the_spawn_marker(self):
    self.on()
    store.save(done())
    with mock.patch.object(estimator, "spawn") as sp:
      estimator.maybe_spawn(SID, purpose="final", now=NOW)
      estimator.maybe_spawn(SID, purpose="final", now=NOW)
    self.assertEqual(sp.call_count, 1)

  def test_the_final_prompt_differs_from_the_grade_prompt(self):
    self.assertIn("final", estimator.SYSTEM)
    argv = estimator.claude_argv("D", "final", "haiku")
    self.assertIn(estimator.SYSTEM["final"], argv)


class MinorsTest(Case):
  def test_clean_strips_c1_line_separators_and_bidi_controls(self):
    raw = "a\x85b\u2028c\u2029d\u202ae\u202ef\u2066g\u2069h\x9fi\x7fj"
    self.assertEqual(estimator._clean(raw, 50), "a b c d e f g h i j")
    self.assertEqual(estimator._clean("caf\u00e9 \u4e2d", 50), "caf\u00e9 \u4e2d")  # text stays

  def test_the_model_runs_in_a_neutral_empty_directory(self):
    self.on()
    os.environ.pop("SWD_ESTIMATOR_CMD")
    with mock.patch("subprocess.Popen") as popen:
      popen.return_value.communicate.return_value = (json.dumps({"result": "{}"}), "")
      popen.return_value.returncode = 0
      estimator.call_model("D", "grade")
    cwd = popen.call_args[1]["cwd"]
    self.assertTrue(cwd.startswith(os.path.join(self.tmp, "state") + os.sep))
    self.assertEqual(os.listdir(cwd), [])

  def test_a_malformed_transcript_timestamp_does_not_raise(self):
    self.on()
    p = os.path.join(self.tmp, "badts.jsonl")
    write(p, [line(type="user", message={"role": "user", "content": "do the thing"}),
              line(type="assistant", timestamp="2026-13-40T08:00:05Z", message={
                "role": "assistant", "content": [{"type": "text", "text": "ok"}]})])
    self.assertIn("- ok", estimator.digest(planned(transcript=p), "grade"))
    store.save(rec(transcript=p))
    self.assertEqual(estimator.run(SID, "plan", NOW), "ok")
    self.assertEqual(store.load(SID)["est"]["try"], NOW)

  def test_a_digest_that_raises_records_a_try(self):
    self.on()
    store.save(rec())
    with mock.patch.object(estimator, "build", side_effect=ValueError("x")):
      self.assertEqual(estimator.run(SID, "plan", NOW), "skipped")
    e = store.load(SID)["est"]
    self.assertEqual((e["fails"], e["try"]), (1, NOW))
    self.assertEqual(self.calls(), [])

  def test_a_wrapper_block_never_reaches_the_goal(self):
    self.on()
    p = os.path.join(self.tmp, "wrap.jsonl")
    write(p, [line(type="user", message={"role": "user", "content": [
      {"type": "text", "text": "<ide_selection>SELECTED-SECRET</ide_selection>"},
      {"type": "text", "text": "fix the retry"}]}),
              line(type="user", message={"role": "user", "content": [
                {"type": "text", "text": "<system-reminder>REMINDER-SECRET</system-reminder>"}]})])
    d = estimator.digest(rec(transcript=p), "plan")
    self.assertIn("fix the retry", d)
    self.assertNotIn("SECRET", d)
    self.assertNotIn("ide_selection", d)

  def test_the_cap_is_checked_last(self):
    self.on()
    with mock.patch.object(ledger, "spent_today", return_value=0.0) as spent:
      self.assertIsNone(estimator.due(rec(run_since=NOW - 5), NOW))  # nothing due
      self.assertIsNone(estimator.due(rec(state="done"), NOW))
      spent.assert_not_called()
      self.assertEqual(estimator.due(rec(), NOW), "plan")
      spent.assert_called()
    with mock.patch.object(ledger, "spent_today", return_value=9.0):
      self.assertIsNone(estimator.due(rec(), NOW))

  def test_the_model_child_never_spawns_or_runs(self):
    self.on()
    store.save(rec())
    with mock.patch.dict(os.environ, {"SWD_ESTIMATOR": "1"}):
      with mock.patch.object(estimator, "spawn") as sp:
        self.assertIsNone(estimator.maybe_spawn(SID, NOW))
        sp.assert_not_called()
      self.assertEqual(estimator.run(SID, "plan", NOW), "skipped")
    self.assertEqual(self.calls(), [])

  def test_milestones_are_numbered_before_empties_are_dropped(self):
    r = estimator.parse_reply(json.dumps({
      "pct": 40, "milestones": ["a", "", "c", 7, "e"], "milestones_done": [2, 3],
      "next": "n", "confidence": 0.5}), "plan")
    self.assertEqual(r["milestones"], ["a", "c", "e"])
    self.assertEqual(r["done"], [2])  # the model's 2 was empty, its 3 is "c"
    r = estimator.parse_reply(json.dumps({
      "pct": 40, "milestones": ["a", "b", "", "d"], "milestones_done": 2, "next": "n",
      "confidence": 0.5}), "plan")
    self.assertEqual(r["done"], [1, 2])

  def test_a_confidence_between_1_and_2_is_invalid(self):
    ok = {"pct": 5, "milestones_done": [], "next": "x"}
    for bad in (1.5, 1.01, 100.5):
      with self.assertRaises(ValueError, msg=str(bad)):
        estimator.parse_reply(json.dumps(dict(ok, confidence=bad)), "grade", 3)
    for raw, want in ((1, 1.0), (1.0, 1.0), (80, 0.8), (100, 1.0), (0.5, 0.5)):
      got = estimator.parse_reply(json.dumps(dict(ok, confidence=raw)), "grade", 3)
      self.assertEqual(got["conf"], want, raw)

  def test_a_store_failure_after_a_paid_call_still_records_the_try(self):
    self.on()
    store.save(rec())
    real = store.update
    n = []

    def flaky(aid, fn):
      n.append(1)
      if len(n) == 1:
        raise OSError("disk")
      return real(aid, fn)

    with mock.patch.object(store, "update", flaky):
      self.assertEqual(estimator.run(SID, "plan", NOW), "failed")
    r = store.load(SID)
    self.assertEqual((r["est"]["fails"], r["est"]["try"], r["est"]["fail_run"]),
                     (1, NOW, NOW - 300))
    self.assertNotIn("milestones", r)
    self.assertEqual(ledger.spent_today("estimator", NOW), 0.0004)
    self.assertIsNone(estimator.due(r, NOW + 10))


def u(text):
  return {"type": "user", "message": {"role": "user", "content": text}}


def a(text):
  return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


class GoalTest(Case):
  """The goal carries what a short prompt refers to: earlier prompts and the agent message."""

  ASK = "Recommended order: 1. drift wrap 2. statusline tokens 3. Jira keys. Shall I start?"

  def test_a_short_answer_brings_the_question_it_answers(self):
    g = estimator.goal_of([u("first task please"), a("thinking"), a(self.ASK), u("1. yes 2. yes 3. go")])
    self.assertTrue(g.startswith("Goal (the user's latest prompt): 1. yes 2. yes 3. go"))
    self.assertIn("Earlier prompts, oldest first: first task please", g)
    self.assertIn("answer: " + self.ASK, g)

  def test_a_long_prompt_keeps_only_the_message_before_it(self):
    long = "please do the whole thing: " + "x" * 300
    g = estimator.goal_of([u("older prompt"), a(self.ASK), u(long)])
    self.assertNotIn("older prompt", g)
    self.assertIn(self.ASK, g)

  def test_continue_after_an_interrupt_reaches_back_to_the_real_answer(self):
    answers = "1. two rows " + "y" * 220 + " lets tackle these first"
    lines = [a(self.ASK), u(answers), a("Adding the tests now."),
             u("[Request interrupted by user]"), u("sorry continue")]
    g = estimator.goal_of(lines)
    self.assertIn("latest prompt): sorry continue", g)
    self.assertIn("lets tackle these first", g)
    self.assertIn(self.ASK, g)
    self.assertNotIn("Request interrupted", g)
    self.assertNotIn("Adding the tests", g)

  def test_long_context_keeps_its_start_and_end(self):
    msg = "START " + "m " * 2000 + " END?"
    g = estimator.goal_of([a(msg), u("ok")])
    self.assertIn("START", g)
    self.assertIn("END?", g)
    self.assertLessEqual(len(g), estimator.MAX_GOAL_TEXT)

  def test_no_prompt_no_goal(self):
    self.assertIsNone(estimator.goal_of([a("hi"), u("[Request interrupted by user]")]))

  def test_a_full_digest_trims_the_goal_and_keeps_the_latest_tools(self):
    path = os.path.join(self.tmp, "f.jsonl")
    big = "Q " * 1500 + " the question?"
    lines = [a(big), u("ok")]
    for i in range(8):
      lines.append({"type": "assistant", "message": {"content": [
        {"type": "text", "text": ("note %d " % i) + "n" * 300},
        {"type": "tool_use", "id": "t%d" % i, "name": "Tool%d" % i, "input": {}}]}})
    write(path, [json.dumps(x) for x in lines])
    d = estimator.digest(rec(transcript=path, title="t" * 80), "plan")
    self.assertLessEqual(len(d), estimator.MAX_DIGEST)
    self.assertIn("Tool7", d)
    self.assertTrue(d.startswith("Goal (the user's latest prompt): ok"))
    self.assertIn("the question?", d)

  def test_the_plan_digest_carries_the_goal_block(self):
    path = os.path.join(self.tmp, "g.jsonl")
    write(path, [json.dumps(x) for x in (a(self.ASK), u("yes all three"))])
    d = estimator.digest(rec(transcript=path), "plan")
    self.assertTrue(d.startswith("Goal (the user's latest prompt): yes all three"))
    self.assertIn(self.ASK, d)


class StatusesTest(Case):
  """Per-prompt plans with follow-ups, statuses, loop and drift opinions, the final grade."""

  def test_a_plan_keeps_followups_apart_and_a_short_title(self):
    r = estimator.parse_reply(json.dumps({
      "pct": 10, "milestones": ["read", "trace", "write up"], "followups": ["build it", "", 4, "a", "b", "c"],
      "milestones_done": [1], "next": "n", "short_title": "  Swd follow-ups  ", "confidence": 0.5}), "plan")
    self.assertEqual(r["followups"], ["build it", "a", "b"])
    self.assertEqual(r["short_title"], "Swd follow-ups")
    self.assertEqual(r["done"], [1])

  def test_the_plan_prompt_is_about_the_current_prompt(self):
    self.assertIn("latest prompt", estimator.SYSTEM["plan"])
    self.assertIn("never building", estimator.SYSTEM["plan"])
    self.assertIn("followups", estimator.SYSTEM["plan"])

  def test_a_plan_writes_statuses_and_followups(self):
    self.on()
    store.save(rec())
    os.environ["FAKE_REPLY"] = json.dumps({
      "pct": 20, "milestones": ["a", "b", "c"], "followups": ["d"], "milestones_done": [1],
      "next": "n", "short_title": "short", "confidence": 0.5})
    self.assertEqual(estimator.run(SID, "plan", NOW), "ok")
    r = store.load(SID)
    self.assertEqual([(m["label"], m["status"], m["done"]) for m in r["milestones"]],
                     [("a", "done", True), ("b", "pending", False), ("c", "pending", False),
                      ("d", "followup", False)])
    self.assertEqual(r["short_title"], "short")

  def test_a_grade_numbers_only_the_plan_steps_and_keeps_followups(self):
    self.on()
    ms = [{"label": "a", "status": "done"}, {"label": "idea", "status": "followup"},
          {"label": "b", "status": "pending"}, {"label": "c", "status": "pending"}]
    store.save(planned(milestones=ms, ticks=50))
    digest = estimator.digest(store.load(SID), "grade")
    self.assertIn("[x] 1. a", digest)
    self.assertIn("[ ] 2. b", digest)
    self.assertNotIn("idea", digest)
    os.environ["FAKE_REPLY"] = json.dumps({"pct": 60, "milestones_done": [1, 2], "next": "n",
                                           "loop": True, "loop_text": "reruns the same test",
                                           "drift": False, "confidence": 0.6})
    self.assertEqual(estimator.run(SID, "grade", NOW), "ok")
    r = store.load(SID)
    self.assertEqual([(m["label"], m["status"]) for m in r["milestones"]],
                     [("a", "done"), ("b", "done"), ("c", "pending"), ("idea", "followup")])
    self.assertEqual((r["loop_est"], r["loop_text"]), (True, "reruns the same test"))
    self.assertNotIn("drift", r)

  def grade(self, **reply):
    os.environ["FAKE_REPLY"] = json.dumps(dict({"pct": 50, "milestones_done": [], "next": "n",
                                                "confidence": 0.6}, **reply))
    self.assertEqual(estimator.run(SID, "grade", NOW), "ok")
    r = store.load(SID)
    store.save(dict(r, est_at=NOW - 200, est=dict(r["est"], **{"try": NOW - 200})))  # due again
    return store.load(SID)

  def test_drift_shows_only_after_two_grades_in_a_row(self):
    self.on()
    store.save(planned(ticks=50))
    r = self.grade(drift=True, drift_text="off goal")
    self.assertNotIn("drift", r)
    r = self.grade(drift=True, drift_text="still off goal")
    self.assertEqual((r["drift"], r["drift_text"]), (True, "still off goal"))
    r = self.grade(drift=False)
    self.assertNotIn("drift", r)
    r = self.grade(drift=True, drift_text="again")
    self.assertNotIn("drift", r)

  def test_a_new_plan_starts_the_drift_count_again(self):
    self.on()
    store.save(rec(est={"drift_n": 1, "run": NOW - 9999}))
    os.environ["FAKE_REPLY"] = json.dumps({"pct": 10, "milestones": ["a", "b", "c"], "milestones_done": [],
                                           "next": "n", "confidence": 0.5})
    self.assertEqual(estimator.run(SID, "plan", NOW), "ok")
    r = store.load(SID)
    self.assertNotIn("drift_n", r["est"])
    store.save(dict(r, est_at=NOW - 200, est=dict(r["est"], **{"try": NOW - 200})))
    self.assertNotIn("drift", self.grade(drift=True, drift_text="x"))

  def test_a_done_step_stays_done_when_a_grade_forgets_it(self):
    self.on()
    store.save(planned(ticks=50, milestones=[{"label": "a", "status": "done"}, {"label": "b", "status": "pending"},
                                             {"label": "c", "status": "pending"}]))
    r = self.grade(milestones_done=[2])
    self.assertEqual([m["status"] for m in r["milestones"]], ["done", "done", "pending"])

  def test_the_prompts_name_supporting_work_and_closing_reports(self):
    self.assertIn("supporting work is never drift", estimator.SYSTEM["grade"])
    self.assertIn("closing message reports as finished", estimator.SYSTEM["final"])
    self.assertIn("never invent", estimator.SYSTEM["plan"])

  def test_a_later_grade_clears_the_opinions(self):
    self.on()
    store.save(planned(ticks=50, loop_est=True, loop_text="x", drift=True, drift_text="y"))
    self.assertEqual(estimator.run(SID, "grade", NOW), "ok")
    r = store.load(SID)
    for k in ("loop_est", "loop_text", "drift", "drift_text"):
      self.assertNotIn(k, r)

  def test_the_final_grade_classes_every_step(self):
    self.on()
    ms = [{"label": "a", "done": True}, {"label": "b", "done": False}, {"label": "c", "done": False},
          {"label": "d", "status": "followup"}]
    store.save(done(milestones=ms))
    os.environ["FAKE_REPLY"] = json.dumps({"pct": 70, "milestones_done": [1], "milestones_skipped": [1, 3],
                                           "next": "review", "confidence": 0.8})
    self.assertEqual(estimator.run(SID, "final", NOW), "ok")
    r = store.load(SID)
    self.assertEqual([(m["label"], m["status"]) for m in r["milestones"]],
                     [("a", "done"), ("b", "pending"), ("c", "skipped"), ("d", "followup")])

  def test_the_child_removes_its_spawn_marker(self):
    self.on()
    store.save(rec())
    with mock.patch.object(estimator, "spawn"):
      self.assertEqual(estimator.maybe_spawn(SID, NOW), "plan")
    self.assertTrue(os.path.exists(estimator._spawn_path(SID)))
    estimator.run(SID, "plan", NOW)
    self.assertFalse(os.path.exists(estimator._spawn_path(SID)))


if __name__ == "__main__":
  unittest.main()
