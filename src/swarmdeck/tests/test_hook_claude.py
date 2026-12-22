"""Claude hook adapter: payloads from the P0 probe (fixtures/claude) become emits.

Events the probe never saw (TaskCreated, TaskCompleted, CwdChanged, StopFailure,
PostToolUseFailure, Notification elicitation) use payloads built from the hooks
reference, not from a recorded session: those tests are marked DOC-DERIVED.
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

from swarmdeck import emit, hook_claude, state, store  # noqa: E402

FIXTURES = os.path.join(HERE, "fixtures", "claude")
SWD_BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(HERE))), "bin", "swd")


def fx(name):
  """Payload of a recorded fixture."""
  with open(os.path.join(FIXTURES, name + ".json")) as f:
    return json.load(f)["payload"]


SID = fx("SessionStart")["session_id"]
SUB = fx("SubagentStart")["agent_id"]
INTERNAL = fx("SubagentStop.internal")["agent_id"]
BASH_ID = fx("PreToolUse")["tool_use_id"]
ASK_ID = fx("PreToolUse.AskUserQuestion")["tool_use_id"]
ENV = {"TMUX_PANE": "%0", "CLAUDE_PID": "76280"}


def doc_payload(event, **kw):
  """DOC-DERIVED payload: the common fields plus what the hooks reference lists."""
  p = {"session_id": SID, "cwd": "/home/user/proj", "hook_event_name": event}
  p.update(kw)
  return p


class HookBase(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdhook")
    self.root = os.path.join(self.tmp, "state")
    p = mock.patch.dict(os.environ, {"SWD_STATE_DIR": self.root})
    p.start()
    self.addCleanup(p.stop)
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.now = 1000000.0
    self.published = []
    p = mock.patch.object(emit, "publish", lambda recs: self.published.append(recs))
    p.start()
    self.addCleanup(p.stop)

  def clock(self):
    self.now += 1.0
    return self.now

  def run_hook(self, payload, event=None, env=None, raw=None, argv=None):
    """(exit code, stdout, stderr). `raw` replaces the JSON stdin."""
    out, err = io.StringIO(), io.StringIO()
    stdin = io.StringIO(raw if raw is not None else json.dumps(payload))
    event = event or (payload or {}).get("hook_event_name")
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
      code = hook_claude.run(argv if argv is not None else ["claude", event], stdin=stdin,
                             environ=ENV if env is None else env, clock=self.clock)
    return code, out.getvalue(), err.getvalue()

  def fire(self, payload, **kw):
    code, out, err = self.run_hook(payload, **kw)
    self.assertEqual((code, out, err), (0, "", ""))

  def rec(self, agent_id=SID):
    return store.load(agent_id)

  def start(self):
    self.fire(fx("SessionStart"))
    self.fire(fx("UserPromptSubmit"))

  @staticmethod
  def pre(tid, name="Bash", inp=None, **kw):
    return dict(fx("PreToolUse"), tool_name=name, tool_use_id=tid, tool_input=inp or {}, **kw)

  @staticmethod
  def post(tid, name="Bash", inp=None, **kw):
    return dict(fx("PostToolUse"), tool_name=name, tool_use_id=tid, tool_input=inp or {}, **kw)

  @staticmethod
  def perm(name="Bash", inp=None, **kw):
    return dict(fx("PermissionRequest.Bash"), tool_name=name, tool_input=inp or {}, **kw)

  @staticmethod
  def denied(tid, name="Bash", inp=None, **kw):
    return doc_payload("PermissionDenied", tool_name=name, tool_input=inp or {},
                       tool_use_id=tid, reason="[Irreversible Local Destruction]", **kw)

  def tick(self, secs):
    self.now += secs


class MappingTest(HookBase):
  def test_session_start_spawns_for_any_source(self):
    for name in ("SessionStart", "SessionStart.compact"):
      shutil.rmtree(self.root, True)
      self.fire(fx(name))
      r = self.rec()
      self.assertEqual((r["state"], r["pane"], r["pid"], r["source"]),
                       ("spawned", "%0", 76280, "claude"), name)
      self.assertEqual(r["cwd"], fx(name)["cwd"])

  def test_prompt_runs(self):
    self.fire(fx("SessionStart"))
    self.fire(fx("UserPromptSubmit"))
    self.assertEqual(self.rec()["state"], "running")

  def test_pre_tool_use_starts_a_tool(self):
    self.start()
    self.fire(fx("PreToolUse"))
    r = self.rec()
    self.assertEqual((r["state"], r["tool"]), ("running", "Bash"))

  def test_post_tool_use_ends_it_and_pairs_on_the_id(self):
    self.start()
    self.fire(fx("PreToolUse"))
    self.fire(fx("PostToolUse"))
    r = self.rec()
    self.assertEqual(r["state"], "running")
    self.assertNotIn("tool", r)
    # the late twin of a finished tool cannot bring it back
    self.fire(fx("PreToolUse"))
    self.assertNotIn("tool", self.rec())

  def test_post_tool_use_failure_ends_the_tool(self):
    # DOC-DERIVED event name; payload shape is PostToolUse's
    self.start()
    self.fire(fx("PreToolUse"))
    p = dict(fx("PostToolUse"), hook_event_name="PostToolUseFailure")
    self.fire(p)
    r = self.rec()
    self.assertNotIn("tool", r)
    self.fire(fx("PreToolUse"))
    self.assertNotIn("tool", self.rec())

  def test_ask_user_question_waits_with_kind_question(self):
    self.start()
    self.fire(fx("PreToolUse.AskUserQuestion"))
    r = self.rec()
    self.assertEqual((r["state"], r["kind"]), ("waiting", "question"))
    self.fire(self.post(ASK_ID, "AskUserQuestion", {}))
    self.assertEqual(self.rec()["state"], "running")

  def test_matcher_variant_is_the_same_event(self):
    self.start()
    self.fire(fx("PreToolUse.matcher-AskUserQuestion"), event="PreToolUse")
    self.assertEqual(self.rec()["state"], "waiting")

  def test_permission_request_waits_on_the_tool_in_flight(self):
    self.start()
    self.fire(fx("PreToolUse"))
    self.fire(fx("PermissionRequest.Bash"))
    r = self.rec()
    self.assertEqual((r["state"], r["kind"]), ("waiting", "permission"))
    self.fire(self.post("toolu_other", "Edit", {}))
    self.assertEqual(self.rec()["state"], "waiting")
    self.fire(fx("PostToolUse"))
    self.assertEqual(self.rec()["state"], "running")

  def test_permission_request_for_ask_user_question_stays_a_question(self):
    self.start()
    self.fire(fx("PreToolUse.AskUserQuestion"))
    since = self.rec()["state_since"]
    self.fire(fx("PermissionRequest.AskUserQuestion"))
    r = self.rec()
    self.assertEqual((r["state"], r["kind"], r["state_since"]), ("waiting", "question", since))
    self.fire(self.post("toolu_other", "Bash", {}))
    self.assertEqual(self.rec()["state"], "waiting")
    self.fire(fx("PostToolUse.AskUserQuestion"))
    self.assertEqual(self.rec()["state"], "running")

  def test_permission_request_without_a_prior_tool_waits_by_name(self):
    self.start()
    self.fire(fx("PermissionRequest.Bash"))
    r = self.rec()
    self.assertEqual((r["state"], r["kind"]), ("waiting", "permission"))
    self.fire(self.post("toolu_other", "Edit", {}))
    self.assertEqual(self.rec()["state"], "waiting")
    self.fire(fx("PostToolUse"))
    self.assertEqual(self.rec()["state"], "running")

  def test_notification_permission_prompt_changes_nothing(self):
    self.start()
    self.fire(fx("PreToolUse"))
    self.fire(fx("PermissionRequest.Bash"))
    before = self.rec()
    n = len(self.published)
    self.fire(fx("Notification.permission_prompt"))
    self.assertEqual(self.rec(), before)
    self.assertEqual(len(self.published), n)

  def test_notification_without_a_record_writes_nothing(self):
    self.fire(fx("Notification.permission_prompt"))
    self.assertEqual(store.load_all(), [])

  def test_notification_elicitation_waits_for_input(self):
    # DOC-DERIVED: notification_type values from the Notification section
    self.start()
    self.fire(fx("PreToolUse"))
    self.fire(doc_payload("Notification", notification_type="elicitation_dialog"))
    r = self.rec()
    self.assertEqual((r["state"], r["kind"]), ("waiting", "input"))
    self.fire(fx("PostToolUse"))
    self.assertEqual(self.rec()["state"], "running")

  def test_notification_elicitation_keeps_an_existing_wait(self):
    self.start()
    self.fire(fx("PreToolUse"))
    self.fire(fx("PermissionRequest.Bash"))
    before = self.rec()
    self.fire(doc_payload("Notification", notification_type="elicitation_dialog"))
    self.assertEqual(self.rec(), before)

  def test_notification_idle_prompt_is_ignored(self):
    self.start()
    self.fire(fx("Stop"))
    before = self.rec()
    self.fire(doc_payload("Notification", notification_type="idle_prompt"))
    self.assertEqual(self.rec(), before)

  def test_post_tool_batch_is_ignored(self):
    self.start()
    before = self.rec()
    self.fire(fx("PostToolBatch"))
    self.assertEqual(self.rec(), before)

  def test_stop_is_done(self):
    self.start()
    self.fire(fx("Stop"))
    self.assertEqual(self.rec()["state"], "done")

  def test_stop_failure_is_error(self):
    # DOC-DERIVED payload
    self.start()
    self.fire(doc_payload("StopFailure", error="rate_limit",
                          last_assistant_message="API Error: Rate limit reached"))
    self.assertEqual(self.rec()["state"], "error")

  def test_interrupt_is_idle_for_both_reasons(self):
    for name in ("Interrupt.stop", "Interrupt.permission_denied"):
      shutil.rmtree(self.root, True)
      self.start()
      self.fire(fx("PreToolUse"))
      self.fire(fx(name), event="Interrupt")
      r = self.rec()
      self.assertEqual(r["state"], "idle", name)
      self.assertNotIn("tool", r)

  def test_session_end_leaves_a_tombstone(self):
    self.start()
    self.fire(fx("SessionEnd"))
    self.assertEqual(self.rec()["state"], "gone")
    self.fire(fx("Stop"))
    self.assertEqual(self.rec()["state"], "gone")
    self.assertEqual(store.load_all()[0]["state"], "gone")

  def test_no_pane_is_headless(self):
    self.fire(fx("SessionStart"), env={"CLAUDE_PID": "76280"})
    self.fire(fx("UserPromptSubmit"), env={"CLAUDE_PID": "76280"})
    r = self.rec()
    self.assertNotIn("pane", r)
    g = state.global_rollup(store.load_all())
    self.assertEqual((g["total"], g["headless"]["total"]), (0, 1))

  def test_pid_comes_only_from_claude_pid(self):
    self.fire(fx("SessionStart"), env={"TMUX_PANE": "%0", "CLAUDE_PID": "oops"})
    self.assertNotIn("pid", self.rec())
    shutil.rmtree(self.root, True)
    self.fire(fx("SessionStart"), env={"TMUX_PANE": "%0"})
    self.assertNotIn("pid", self.rec())

  def test_receipt_time_is_the_event_time(self):
    self.fire(fx("SessionStart"))
    self.assertEqual(self.rec()["ts"], 1000001.0)
    self.fire(fx("UserPromptSubmit"))
    self.assertEqual(self.rec()["ts"], 1000002.0)

  def test_publish_after_a_change_only(self):
    self.fire(fx("SessionStart"))
    self.assertEqual(len(self.published), 1)
    self.assertEqual([r["id"] for r in self.published[0]], [SID])
    self.fire(fx("PostToolBatch"))
    self.assertEqual(len(self.published), 1)


class OutOfOrderTest(HookBase):
  def test_post_before_pre_leaves_no_tool(self):
    self.start()
    self.fire(fx("PostToolUse"))
    self.fire(fx("PreToolUse"))
    r = self.rec()
    self.assertEqual(r["state"], "running")
    self.assertNotIn("tool", r)

  def test_post_before_pre_with_a_permission_between(self):
    self.start()
    self.fire(fx("PreToolUse"))
    self.fire(fx("PermissionRequest.Bash"))
    self.fire(fx("PostToolUse"))
    self.assertEqual(self.rec()["state"], "running")
    self.fire(fx("PreToolUse"))
    self.assertNotIn("tool", self.rec())

  def test_permission_before_pre_still_resumes_on_post(self):
    self.start()
    self.fire(fx("PermissionRequest.Bash"))
    self.fire(fx("PreToolUse"))
    self.assertEqual(self.rec()["state"], "waiting")
    self.fire(fx("PostToolUse"))
    self.assertEqual(self.rec()["state"], "running")

  def test_question_answered_before_its_pre_arrives(self):
    self.start()
    self.fire(fx("PostToolUse.AskUserQuestion"))
    self.fire(fx("PreToolUse.AskUserQuestion"))
    self.assertEqual(self.rec()["state"], "running")


class ReplayTest(HookBase):
  def test_prompt_tool_permission_approve_stop(self):
    seen = []
    for name in ("SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest.Bash",
                 "Notification.permission_prompt", "PostToolUse", "PostToolBatch", "Stop"):
      self.fire(fx(name))
      seen.append(self.rec()["state"])
    self.assertEqual(seen, ["spawned", "running", "running", "waiting", "waiting",
                            "running", "running", "done"])
    r = self.rec()
    self.assertNotIn("kind", r)
    g = state.global_rollup(store.load_all())
    self.assertEqual((g["total"], g["counts"]["done"]), (1, 1))

  def test_ask_user_question_sequence(self):
    seen = []
    for name in ("SessionStart", "UserPromptSubmit", "PreToolUse.AskUserQuestion",
                 "PermissionRequest.AskUserQuestion", "Notification.permission_prompt",
                 "PostToolUse.AskUserQuestion", "Stop"):
      self.fire(fx(name))
      seen.append(self.rec()["state"])
    self.assertEqual(seen, ["spawned", "running", "waiting", "waiting", "waiting",
                            "running", "done"])

  def test_esc_on_a_permission_prompt(self):
    for name in ("SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest.Bash"):
      self.fire(fx(name))
    self.assertEqual(self.rec()["state"], "waiting")
    self.fire(fx("Interrupt.permission_denied"), event="Interrupt")
    self.assertEqual(self.rec()["state"], "idle")
    # a late Post for the abandoned tool cannot resurrect the agent
    self.fire(fx("PostToolUse"))
    self.assertEqual(self.rec()["state"], "idle")

  def test_roll_up_while_waiting(self):
    for name in ("SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest.Bash"):
      self.fire(fx(name))
    recs = [dict(r, window="@1") for r in store.load_all()]
    self.assertEqual(state.window_rollup(recs)["@1"]["state"], "waiting")
    self.assertEqual(state.global_rollup(recs)["state"], "waiting")

  def test_compact_mid_turn(self):
    self.start()
    self.fire(fx("PreCompact"))
    r = self.rec()
    self.assertEqual((r["state"], r["tool"]), ("running", "compacting"))
    self.fire(fx("PostCompact"))
    r = self.rec()
    self.assertEqual(r["state"], "running")
    self.assertNotIn("tool", r)

  def test_manual_compact_when_idle_ends_idle(self):
    self.fire(fx("SessionStart"))
    self.fire(fx("UserPromptSubmit"))
    self.fire(fx("Stop"))
    self.fire(fx("Interrupt.stop"), event="Interrupt")
    self.assertEqual(self.rec()["state"], "idle")
    for name in ("PreCompact", "PostCompact"):
      self.fire(fx(name))
    self.assertEqual(self.rec()["state"], "idle")
    self.assertNotIn("tool", self.rec())

  def test_session_start_after_compact_mid_turn_keeps_running(self):
    self.start()
    for name in ("PreCompact", "PostCompact", "SessionStart.compact"):
      self.fire(fx(name))
    self.assertEqual(self.rec()["state"], "running")

  def test_later_turn_after_stop_runs_again(self):
    for name in ("SessionStart", "UserPromptSubmit", "Stop", "UserPromptSubmit"):
      self.fire(fx(name))
    self.assertEqual(self.rec()["state"], "running")


class SubagentTest(HookBase):
  def test_start_registers_a_subagent_under_the_session(self):
    self.start()
    self.fire(fx("SubagentStart"))
    r = self.rec(SUB)
    self.assertEqual((r["state"], r["parent"], r["pane"], r["pid"]),
                     ("spawned", SID, "%0", 76280))
    recs = [dict(x, window="@1") for x in store.load_all()]
    w = state.window_rollup(recs)["@1"]
    self.assertEqual((w["agents"], w["subagents"]), (1, 1))
    g = state.global_rollup(recs)
    self.assertEqual((g["total"], g["subagents"]), (1, 1))

  def test_stop_with_a_type_finishes_it_and_the_next_prompt_clears_it(self):
    self.start()
    self.fire(fx("SubagentStart"))
    self.fire(fx("SubagentStop"))
    self.assertEqual(self.rec(SUB)["state"], "done")
    g = state.global_rollup(store.load_all())
    self.assertEqual((g["total"], g["subagents"]), (1, 1))
    self.fire(fx("Stop"))
    self.assertEqual(self.rec(SUB)["state"], "done")  # still listed after the parent stops
    self.fire(fx("UserPromptSubmit"))
    self.assertEqual(self.rec(SUB)["state"], "gone")
    g = state.global_rollup(store.load_all())
    self.assertEqual((g["total"], g["subagents"]), (1, 0))

  def test_the_type_and_the_queued_description_name_the_subagent(self):
    self.start()
    self.fire(self.pre("a1", name="Agent", inp={"description": "count a", "prompt": "x"}))
    self.fire(self.pre("a2", name="Agent", inp={"description": "count b", "prompt": "y"}))
    self.fire(fx("SubagentStart"))
    self.fire(dict(fx("SubagentStart"), agent_id="other"))
    r, o = self.rec(SUB), self.rec("other")
    self.assertEqual((r["label"], r["agent_type"]), ("count a", "general-purpose"))
    self.assertEqual(o["label"], "count b")
    self.assertNotIn("agent_pending", self.rec())

  def test_a_stale_description_is_not_used(self):
    self.start()
    self.fire(self.pre("a1", name="Agent", inp={"description": "old one"}))
    self.tick(hook_claude.PENDING_TTL + 5)
    self.fire(fx("SubagentStart"))
    self.assertNotIn("label", self.rec(SUB))

  def test_a_subagents_own_tools_run_its_row(self):
    self.start()
    self.fire(fx("SubagentStart"))
    n = len(self.published)
    sub = dict(agent_id=SUB, agent_type="general-purpose")
    self.fire(self.pre("s1", **sub))
    r = self.rec(SUB)
    self.assertEqual((r["state"], r["tool"], r["ticks"]), ("running", "Bash", 1))
    self.assertEqual(len(self.published), n + 1)  # spawned -> running publishes
    self.fire(self.post("s1", **sub))
    self.fire(self.pre("s2", **sub))
    self.assertEqual(len(self.published), n + 1)  # running -> running does not
    self.assertEqual(self.rec(SUB)["ticks"], 2)
    self.assertNotIn("tool", self.rec())  # the parent's own in-flight tool is untouched

  def test_a_subagent_tool_never_creates_a_record(self):
    self.start()
    self.fire(self.pre("s1", agent_id="nobody", agent_type="Explore"))
    self.assertIsNone(self.rec("nobody"))

  def test_a_subagents_todo_list_is_its_own(self):
    self.start()
    self.fire(fx("SubagentStart"))
    todos = {"todos": [{"content": "read", "status": "completed"}, {"content": "write", "status": "pending"}]}
    self.fire(self.post("s1", name="TodoWrite", inp=todos, agent_id=SUB, agent_type="general-purpose"))
    self.assertEqual(self.rec(SUB)["todos"], [{"label": "read", "status": "completed"},
                                              {"label": "write", "status": "pending"}])
    self.assertNotIn("todos", self.rec())

  def test_stray_stop_with_an_empty_type_is_ignored(self):
    self.start()
    before = self.rec()
    n = len(self.published)
    self.fire(fx("SubagentStop.internal"))
    self.assertIsNone(self.rec(INTERNAL))
    self.assertEqual(self.rec(), before)
    self.assertEqual(len(self.published), n)
    self.assertEqual([r["id"] for r in store.load_all()], [SID])

  def test_stray_stop_does_not_end_a_running_subagent(self):
    self.start()
    self.fire(fx("SubagentStart"))
    self.fire(dict(fx("SubagentStop.internal"), agent_id=SUB))
    self.assertEqual(self.rec(SUB)["state"], "spawned")

  def test_subagent_survives_the_parent_turn(self):
    self.start()
    self.fire(fx("SubagentStart"))
    self.fire(fx("Stop"))
    self.assertEqual(self.rec(SUB)["state"], "spawned")
    self.assertEqual(self.rec()["state"], "done")

  def test_start_without_an_agent_id_is_ignored(self):
    self.start()
    self.fire(dict(fx("SubagentStart"), agent_id=""))
    self.assertEqual([r["id"] for r in store.load_all()], [SID])


class MetaTest(HookBase):
  """TaskCreated, TaskCompleted and CwdChanged: DOC-DERIVED payloads."""

  def task(self, event, tid, subject="x"):
    self.fire(doc_payload(event, task_id=tid, task_subject=subject))

  def test_task_progress_counts_done_over_total(self):
    self.start()
    for i in "123":
      self.task("TaskCreated", i)
    self.assertEqual(self.rec()["progress"], "0/3")
    self.task("TaskCompleted", "2")
    self.assertEqual(self.rec()["progress"], "1/3")
    self.task("TaskCreated", "4")
    self.task("TaskCompleted", "1")
    self.assertEqual(self.rec()["progress"], "2/4")

  def test_task_events_are_idempotent(self):
    self.start()
    self.task("TaskCreated", "1")
    self.task("TaskCreated", "1")
    self.task("TaskCompleted", "1")
    self.task("TaskCompleted", "1")
    self.assertEqual(self.rec()["progress"], "1/1")

  def test_completed_without_a_created_counts_in_the_total(self):
    self.start()
    self.task("TaskCompleted", "9")
    self.assertEqual(self.rec()["progress"], "1/1")

  def test_task_events_leave_state_and_time_alone(self):
    self.start()
    self.fire(fx("PreToolUse"))
    before = self.rec()
    self.task("TaskCreated", "1")
    after = self.rec()
    for k in ("state", "ts", "state_since", "tool", "tool_since"):
      self.assertEqual(after.get(k), before.get(k), k)

  def test_task_events_do_not_create_or_revive_a_record(self):
    self.task("TaskCreated", "1")
    self.assertEqual(store.load_all(), [])
    self.start()
    self.fire(fx("SessionEnd"))
    self.task("TaskCreated", "1")
    self.assertEqual(self.rec(), {"id": SID, "state": "gone", "ts": self.rec()["ts"]})

  def test_task_payload_without_an_id_is_ignored(self):
    self.start()
    self.fire(doc_payload("TaskCreated", task_subject="x"))
    self.assertNotIn("progress", self.rec())

  def test_cwd_changed_updates_cwd_only(self):
    self.start()
    before = self.rec()
    self.fire(doc_payload("CwdChanged", old_cwd="/home/user/proj", new_cwd="/home/user/proj/src",
                          cwd="/home/user/proj/src"))
    after = self.rec()
    self.assertEqual(after["cwd"], "/home/user/proj/src")
    for k in ("state", "ts", "state_since"):
      self.assertEqual(after[k], before[k], k)

  def test_cwd_changed_prefers_new_cwd(self):
    self.start()
    self.fire(doc_payload("CwdChanged", old_cwd="/a", new_cwd="/b", cwd="/a"))
    self.assertEqual(self.rec()["cwd"], "/b")


class GuardTest(HookBase):
  def test_estimator_env_writes_nothing(self):
    env = dict(ENV, SWD_ESTIMATOR="1")
    for name in ("SessionStart", "UserPromptSubmit", "PreToolUse", "Stop", "SessionEnd"):
      self.fire(fx(name), env=env)
    self.assertFalse(os.path.exists(self.root))
    self.assertEqual(self.published, [])

  def test_estimator_env_does_not_even_read_stdin(self):
    class Boom(io.StringIO):
      def read(self, *a):
        raise AssertionError("stdin read")
    code = hook_claude.run(["claude", "Stop"], stdin=Boom(""),
                           environ=dict(ENV, SWD_ESTIMATOR="1"), clock=self.clock)
    self.assertEqual(code, 0)

  def test_estimator_zero_is_not_the_marker(self):
    self.fire(fx("SessionStart"), env=dict(ENV, SWD_ESTIMATOR="0"))
    self.assertIsNotNone(self.rec())

  def test_hostile_stdin_exits_zero_and_writes_nothing(self):
    bad = ["", "   ", "not json", "[]", "null", "5", '"str"', "{}", '{"session_id": 5}',
           '{"session_id": ""}', '{"session_id": ["a"]}', "[" * 200000, "\x00\xff\\ufffd",
           '{"session_id": "s", "tool_name": 7, "tool_use_id": {}, "cwd": 3}']
    for raw in bad:
      for event in ("SessionStart", "PreToolUse", "SubagentStart", "TaskCreated", "SessionEnd"):
        code, out, err = self.run_hook(None, event=event, raw=raw)
        self.assertEqual((code, out), (0, ""), (raw[:20], event))
        self.assertLessEqual(len(err.splitlines()), 1, (raw[:20], event))
    self.assertEqual([r for r in store.load_all() if r["id"] != "s"], [])

  def test_odd_argv_exits_zero(self):
    for argv in ([], ["claude"], ["pi", "Stop"], ["claude", "Bogus"], ["claude", ""],
                 ["claude", "Stop", "extra"]):
      code, out, err = self.run_hook(fx("Stop"), argv=argv)
      self.assertEqual((code, out), (0, ""), argv)
      self.assertLessEqual(len(err.splitlines()), 1)
    self.assertEqual(store.load_all(), [])

  def test_unknown_event_is_ignored(self):
    code, out, err = self.run_hook(doc_payload("PreModelSwitch"))
    self.assertEqual((code, out, err), (0, "", ""))
    self.assertEqual(store.load_all(), [])

  def test_store_failure_is_one_stderr_line_and_exit_zero(self):
    with mock.patch.object(store, "update", side_effect=OSError("disk full\nsecond line")):
      code, out, err = self.run_hook(fx("SessionStart"))
    self.assertEqual((code, out), (0, ""))
    self.assertEqual(len(err.splitlines()), 1)
    self.assertIn("disk full", err)

  def test_publish_failure_never_fails_the_hook(self):
    with mock.patch.object(emit, "publish", side_effect=RuntimeError("tmux down")):
      code, out, err = self.run_hook(fx("SessionStart"))
    self.assertEqual((code, out, err), (0, "", ""))
    self.assertEqual(self.rec()["state"], "spawned")

  def test_tty_stdin_is_not_read(self):
    class Tty(io.StringIO):
      def isatty(self):
        return True

      def read(self, *a):
        raise AssertionError("tty read")
    self.assertEqual(hook_claude.run(["claude", "Stop"], stdin=Tty(""), environ=ENV), 0)

  def test_large_payload_is_fine(self):
    p = dict(fx("PostToolUse"), tool_response="x" * 3000000)
    self.start()
    self.fire(fx("PreToolUse"))
    self.fire(p)
    self.assertNotIn("tool", self.rec())
    self.fire(fx("PreToolUse"))
    self.assertNotIn("tool", self.rec())


A, B, C = "toolu_A", "toolu_B", "toolu_C"
AGENT = "toolu_AGENT"


class PermissionBindingTest(HookBase):
  """Parallel tools: the request is bound to its own tool, so a sibling cannot resume it."""

  def test_same_call_has_the_same_input_in_pre_and_request(self):
    # recorded fixtures: AskUserQuestion is one call; the Bash pair were two different calls
    self.assertEqual(fx("PreToolUse.AskUserQuestion")["tool_input"],
                     fx("PermissionRequest.AskUserQuestion")["tool_input"])
    self.assertNotIn("tool_use_id", fx("PermissionRequest.Bash"))

  def parallel(self):
    self.start()
    self.fire(self.pre(A, inp={"command": "a"}))
    self.fire(self.pre(B, inp={"command": "b"}))
    self.assertEqual(self.rec()["state"], "running")

  def test_request_for_a_waits_on_a_not_the_latest_tool(self):
    self.parallel()
    self.fire(self.perm(inp={"command": "a"}))
    self.assertEqual(self.rec()["state"], "waiting")
    self.fire(self.post(B, inp={"command": "b"}))
    self.assertEqual(self.rec()["state"], "waiting")
    self.fire(self.post(A, inp={"command": "a"}))
    self.assertEqual(self.rec()["state"], "running")

  def test_request_for_b_waits_on_b(self):
    self.parallel()
    self.fire(self.perm(inp={"command": "b"}))
    self.fire(self.post(A, inp={"command": "a"}))
    self.assertEqual(self.rec()["state"], "waiting")
    self.fire(self.post(B, inp={"command": "b"}))
    self.assertEqual(self.rec()["state"], "running")

  def test_input_key_order_does_not_matter(self):
    self.start()
    self.fire(self.pre(A, inp={"command": "a", "description": "x"}))
    self.fire(self.pre(B, inp={"command": "b", "description": "y"}))
    self.fire(self.perm(inp={"description": "x", "command": "a"}))
    self.fire(self.post(B, inp={"command": "b"}))
    self.assertEqual(self.rec()["state"], "waiting")

  def test_no_match_but_one_tool_of_that_name_binds_to_it(self):
    self.start()
    self.fire(self.pre(A, inp={"command": "a"}))
    self.fire(self.pre(B, "Edit", {"file_path": "/x"}))
    self.fire(self.perm("Bash", {"command": "rewritten by a hook"}))
    self.fire(self.post(B, "Edit"))
    self.assertEqual(self.rec()["state"], "waiting")
    self.fire(self.post(A))
    self.assertEqual(self.rec()["state"], "running")

  def test_no_match_and_two_tools_of_that_name_any_same_name_end_clears(self):
    self.parallel()
    self.fire(self.perm(inp={"command": "unknown"}))
    self.assertEqual(self.rec()["state"], "waiting")
    self.fire(self.post(C, "Edit"))
    self.assertEqual(self.rec()["state"], "waiting")
    self.fire(self.post(B, inp={"command": "b"}))
    self.assertEqual(self.rec()["state"], "running")

  def test_finished_tool_is_not_bound(self):
    self.parallel()
    self.fire(self.post(A, inp={"command": "a"}))
    self.fire(self.perm(inp={"command": "a"}))
    # A is gone, B is the only Bash in flight: bound by name
    self.fire(self.post(B, inp={"command": "b"}))
    self.assertEqual(self.rec()["state"], "running")


class WaitMovedOnTest(HookBase):
  def waiting(self):
    self.start()
    self.fire(self.pre(A, inp={"command": "a"}))
    self.fire(self.perm(inp={"command": "a"}))
    self.assertEqual(self.rec()["state"], "waiting")

  def test_new_tool_within_two_seconds_is_a_sibling(self):
    self.waiting()
    self.tick(1.0)
    self.fire(self.pre(C, "Edit", {"file_path": "/x"}))
    self.assertEqual(self.rec()["state"], "waiting")

  def test_new_tool_after_two_seconds_means_the_dialog_was_rejected(self):
    self.waiting()
    self.tick(3.0)
    self.fire(self.pre(C, "Edit", {"file_path": "/x"}))
    r = self.rec()
    self.assertEqual((r["state"], r["tool"]), ("running", "Edit"))
    self.assertNotIn("kind", r)


class PermissionDeniedTest(HookBase):
  def test_denied_ends_its_tool_and_the_wait(self):
    self.start()
    self.fire(self.pre(A, inp={"command": "a"}))
    self.fire(self.perm(inp={"command": "a"}))
    self.fire(self.denied(A, inp={"command": "a"}))
    r = self.rec()
    self.assertEqual(r["state"], "running")
    self.assertNotIn("tool", r)
    self.fire(self.pre(A, inp={"command": "a"}))
    self.assertNotIn("tool", self.rec())

  def test_denied_sibling_does_not_clear_the_wait(self):
    self.start()
    self.fire(self.pre(A, inp={"command": "a"}))
    self.fire(self.pre(B, inp={"command": "b"}))
    self.fire(self.perm(inp={"command": "a"}))
    self.fire(self.denied(B, inp={"command": "b"}))
    self.assertEqual(self.rec()["state"], "waiting")
    self.fire(self.denied(A, inp={"command": "a"}))
    self.assertEqual(self.rec()["state"], "running")


class CompactHealingTest(HookBase):
  def test_session_start_compact_ends_a_compaction_whose_post_was_lost(self):
    self.start()
    self.fire(fx("PreCompact"))
    self.assertEqual(self.rec()["tool"], "compacting")
    self.fire(fx("SessionStart.compact"))
    r = self.rec()
    self.assertEqual(r["state"], "running")
    self.assertNotIn("tool", r)

  def test_session_start_compact_after_a_manual_compact_ends_idle(self):
    for name in ("SessionStart", "UserPromptSubmit", "Stop"):
      self.fire(fx(name))
    self.fire(fx("Interrupt.stop"), event="Interrupt")
    self.fire(fx("PreCompact"))
    self.fire(fx("SessionStart.compact"))
    r = self.rec()
    self.assertEqual(r["state"], "idle")
    self.assertNotIn("tool", r)

  def test_session_start_compact_without_a_compaction_changes_nothing(self):
    self.start()
    self.fire(self.pre(A, inp={"command": "a"}))
    before = self.rec()
    self.fire(fx("SessionStart.compact"))
    self.assertEqual(self.rec()["tool"], before["tool"])
    self.assertEqual(self.rec()["state"], "running")


class SubagentToolTest(HookBase):
  """Tool events from inside a subagent (payload has agent_id) are not the parent's."""

  @staticmethod
  def plain(rec):
    """The record without the subagent tool counter the hook now keeps on it."""
    return {k: v for k, v in rec.items() if k != "sub_ticks"}

  def sub(self, payload):
    return dict(payload, agent_id=SUB, agent_type="general-purpose")

  def running_agent_call(self):
    self.start()
    self.fire(self.pre(AGENT, "Agent", {"prompt": "go"}))
    self.assertEqual(self.rec()["tool"], "Agent")

  def test_never_creates_a_record(self):
    for p in (self.pre(A), self.post(A), self.perm(), self.denied(A)):
      self.fire(self.sub(p))
    self.assertEqual(store.load_all(), [])

  def test_never_revives_a_tombstone(self):
    self.start()
    self.fire(fx("SessionEnd"))
    before = self.rec()
    for p in (self.pre(A), self.post(A), self.perm(), self.denied(A)):
      self.fire(self.sub(p))
    self.assertEqual(self.rec(), before)

  def test_dropped_when_the_parent_is_not_running(self):
    setups = {
      "done": ["SessionStart", "UserPromptSubmit", "Stop"],
      "idle": ["SessionStart", "UserPromptSubmit", "Interrupt.stop"],
      "spawned": ["SessionStart"],
    }
    for want, names in setups.items():
      shutil.rmtree(self.root, True)
      for n in names:
        self.fire(fx(n), event=n.split(".")[0])
      before = self.rec()
      self.assertEqual(before["state"], want)
      for p in (self.pre(A), self.post(A), self.perm(), self.denied(A)):
        self.fire(self.sub(p))
      self.assertEqual(self.plain(self.rec()), self.plain(before), want)

  def test_dropped_when_the_parent_errored(self):
    self.start()
    self.fire(doc_payload("StopFailure", error="rate_limit"))
    before = self.rec()
    self.assertEqual(before["state"], "error")
    for p in (self.pre(A), self.post(A), self.perm(), self.denied(A)):
      self.fire(self.sub(p))
    self.assertEqual(self.plain(self.rec()), self.plain(before))

  def test_a_long_agent_call_stays_in_flight(self):
    self.running_agent_call()
    before = self.rec()
    self.fire(self.sub(self.pre(A, inp={"command": "a"})))
    self.fire(self.sub(self.post(A, inp={"command": "a"})))
    self.fire(self.sub(dict(self.post(B), hook_event_name="PostToolUseFailure")))
    self.assertEqual(self.plain(self.rec()), self.plain(before))
    # in flight, so not quiet however long it takes
    self.assertEqual(state.derive_quiet(self.rec(), self.now + 100000)["state"], "running")
    self.fire(self.post(AGENT, "Agent", {"prompt": "go"}))
    self.assertNotIn("tool", self.rec())

  def test_quiet_parent_stays_quiet(self):
    self.start()
    store.update(SID, lambda r: state.derive_quiet(r, r["ts"] + 400))
    before = self.rec()
    self.assertEqual(before["state"], "quiet")
    for p in (self.pre(A), self.post(A)):
      self.fire(self.sub(p))
    self.assertEqual(self.plain(self.rec()), self.plain(before))

  def test_does_not_clear_the_parents_own_wait(self):
    self.start()
    self.fire(self.pre(A, inp={"command": "a"}))
    self.fire(self.perm(inp={"command": "a"}))
    self.fire(self.sub(self.post(A, inp={"command": "a"})))
    self.fire(self.sub(self.denied(A, inp={"command": "a"})))
    self.assertEqual(self.rec()["state"], "waiting")
    self.fire(self.post(A, inp={"command": "a"}))
    self.assertEqual(self.rec()["state"], "running")

  def test_permission_request_puts_a_running_parent_in_waiting(self):
    self.running_agent_call()
    self.fire(self.sub(self.perm(inp={"command": "rm x"})))
    r = self.rec()
    self.assertEqual((r["state"], r["kind"]), ("waiting", "permission"))
    # the parent's own tools do not resolve it
    self.fire(self.post(B, inp={"command": "b"}))
    self.assertEqual(self.rec()["state"], "waiting")

  def test_permission_request_puts_a_quiet_parent_in_waiting(self):
    self.start()
    store.update(SID, lambda r: state.derive_quiet(r, r["ts"] + 400))
    self.fire(self.sub(self.perm(inp={"command": "rm x"})))
    self.assertEqual(self.rec()["state"], "waiting")

  def test_resolution_clears_the_wait_and_keeps_the_agent_call_in_flight(self):
    for name, mk in (("post", lambda: self.post(A, inp={"command": "rm x"})),
                     ("failure", lambda: dict(self.post(A, inp={"command": "rm x"}),
                                              hook_event_name="PostToolUseFailure")),
                     ("denied", lambda: self.denied(A, inp={"command": "rm x"}))):
      shutil.rmtree(self.root, True)
      self.running_agent_call()
      self.fire(self.sub(self.perm(inp={"command": "rm x"})))
      self.assertEqual(self.rec()["state"], "waiting", name)
      self.fire(self.sub(mk()))
      r = self.rec()
      self.assertEqual((r["state"], r.get("tool")), ("running", "Agent"), name)
      self.assertNotIn("kind", r)
      self.assertEqual(state.derive_quiet(r, self.now + 100000)["state"], "running")

  def test_another_subagent_or_tool_does_not_resolve_it(self):
    self.running_agent_call()
    self.fire(self.sub(self.perm(inp={"command": "rm x"})))
    self.fire(dict(self.post(A, inp={"command": "rm x"}), agent_id="other-agent"))
    self.fire(self.sub(self.post(B, "Edit")))
    self.assertEqual(self.rec()["state"], "waiting")

  def test_permission_request_leaves_a_waiting_parent_alone(self):
    self.start()
    self.fire(self.pre(A, inp={"command": "a"}))
    self.fire(self.perm(inp={"command": "a"}))
    before = self.rec()
    self.fire(self.sub(self.perm(inp={"command": "rm x"})))
    self.assertEqual(self.rec(), before)

  def test_subagent_lifecycle_events_are_not_tool_events(self):
    self.start()
    self.fire(fx("SubagentStart"))
    self.assertEqual(self.rec(SUB)["state"], "spawned")


class InFlightQuietTest(HookBase):
  """Quiet needs no tool in flight: a short tool ending must not hide a long one."""

  def quiet_after(self, secs=400):
    return state.derive_quiet(self.rec(), self.rec()["ts"] + secs)["state"]

  def test_a_short_tool_ending_leaves_a_long_one_in_flight(self):
    self.start()
    self.fire(self.pre(A, inp={"command": "long"}))
    self.fire(self.pre(B, inp={"command": "short"}))
    self.fire(self.post(B, inp={"command": "short"}))
    self.tick(400)
    self.assertEqual(self.rec()["state"], "running")
    self.assertEqual(self.quiet_after(), "running")
    self.fire(self.post(A, inp={"command": "long"}))
    self.assertEqual(self.quiet_after(), "quiet")

  def test_interrupt_done_error_and_prompt_clear_the_set(self):
    for name, mk in (("interrupt", lambda: self.fire(fx("Interrupt.stop"), event="Interrupt")),
                     ("done", lambda: self.fire(fx("Stop"))),
                     ("error", lambda: self.fire(doc_payload("StopFailure", error="x"))),
                     ("prompt", lambda: self.fire(fx("UserPromptSubmit")))):
      shutil.rmtree(self.root, True)
      self.start()
      self.fire(self.pre(A, inp={"command": "long"}))
      self.fire(self.pre(B, inp={"command": "short"}))
      self.fire(self.post(B, inp={"command": "short"}))
      mk()
      self.assertNotIn("tool_fps", self.rec(), name)
      if name == "prompt":
        self.assertEqual(self.quiet_after(), "quiet", name)

  def test_esc_mid_tool_ends_idle_with_nothing_in_flight(self):
    self.start()
    self.fire(self.pre(A, inp={"command": "long"}))
    self.fire(fx("Interrupt.stop"), event="Interrupt")
    r = self.rec()
    self.assertEqual(r["state"], "idle")
    self.assertNotIn("tool", r)
    self.assertNotIn("tool_fps", r)
    self.assertEqual(state.derive_quiet(r, r["ts"] + 100000)["state"], "idle")


class TaskNotificationTest(HookBase):
  """Claude's <task-notification> prompt (a background agent or shell reporting back) carries
  the run on: same run, same plan, children kept, a final owed again."""

  NOTE = "<task-notification>\n<task-id>a8606</task-id>\n<status>completed</status> AB-9\n</task-notification>"

  def test_the_run_goes_on(self):
    self.start()
    self.fire(self.pre(AGENT, "Agent", {"prompt": "go"}))
    self.fire(dict(fx("SubagentStart"), agent_id=SUB, agent_type="general-purpose"))
    self.fire(fx("Stop"))
    run = self.rec()["run_since"]
    store.update(SID, lambda r: dict(r, milestones=[{"label": "a", "status": "done"}],
                                     est={"run": run, "final": run}))
    self.fire(dict(fx("UserPromptSubmit"), prompt=self.NOTE))
    r = self.rec()
    self.assertEqual((r["state"], r["run_since"]), ("running", run))
    self.assertEqual(r["milestones"], [{"label": "a", "status": "done"}])
    self.assertEqual(r["est"], {"run": run})
    self.assertNotIn("prompt_jira", r)
    self.assertNotIn("resume_run", r)
    self.assertNotEqual(self.rec(SUB)["state"], "done")

  def test_a_real_prompt_still_starts_a_new_run(self):
    self.start()
    self.fire(fx("Stop"))
    run = self.rec()["run_since"]
    store.update(SID, lambda r: dict(r, milestones=[{"label": "a", "status": "done"}]))
    time.sleep(0.01)
    self.fire(dict(fx("UserPromptSubmit"), prompt="next thing"))
    r = self.rec()
    self.assertNotEqual(r["run_since"], run)
    self.assertNotIn("milestones", r)

  def test_a_notification_on_an_idle_session_starts_a_run(self):
    self.fire(fx("SessionStart"))
    self.fire(dict(fx("UserPromptSubmit"), prompt=self.NOTE))
    self.assertEqual(self.rec()["state"], "running")
    self.assertIn("run_since", self.rec())


class HandBackTest(HookBase):
  """A subagent's hand-back reaches the parent as a prompt that is not the user's. Text from
  a 2.1.348 transcript; not captured as a hook payload."""

  NOTE = ("Another Claude session sent a message:\n<agent-message from=\"%s\">\n[Subagent hand-back] "
          "The text below is the final report of a subagent. AB-9\n</agent-message>" % SUB)

  def test_the_run_goes_on_and_the_other_subagents_stay(self):
    self.start()
    self.fire(fx("SubagentStart"))
    self.fire(dict(fx("SubagentStart"), agent_id="other"))
    self.fire(fx("Stop"))
    run = self.rec()["run_since"]
    self.fire(dict(fx("UserPromptSubmit"), prompt=self.NOTE))
    r = self.rec()
    self.assertEqual((r["state"], r["run_since"]), ("running", run))
    self.assertNotIn("prompt_jira", r)
    self.assertEqual(self.rec("other")["state"], "spawned")
    self.fire(fx("SubagentStop"))
    self.assertEqual((self.rec(SUB)["state"], self.rec(SUB)["parent"]), ("done", SID))

  def test_a_prompt_that_only_mentions_one_is_the_users(self):
    self.start()
    self.fire(fx("Stop"))
    run = self.rec()["run_since"]
    self.fire(dict(fx("UserPromptSubmit"), prompt="why did <agent-message from=x> show up?"))
    self.assertNotEqual(self.rec()["run_since"], run)


class LateSubagentStopTest(HookBase):
  """17 Dec 2026: a subagent that outlived its purged tombstone came back as a parentless
  `done` row at its SubagentStop, and stayed as an idle one."""

  def test_a_stop_never_creates_a_record(self):
    self.start()
    self.fire(fx("SubagentStart"))
    self.fire(fx("UserPromptSubmit"))
    self.assertEqual(self.rec(SUB)["state"], "gone")
    self.assertEqual(state.purge_gone(store.load_all(), self.now + state.GONE_KEEP + 1), [SUB])
    store.delete(SUB)
    self.tick(state.GONE_KEEP + 1)
    self.fire(fx("SubagentStop"))
    self.assertIsNone(self.rec(SUB))


class BackgroundSubagentTest(HookBase):
  """A new prompt clears last turn's subagents, but one still running in the background stays."""

  @staticmethod
  def stop(*ids):
    return dict(fx("Stop"), background_tasks=[
      {"id": i, "type": "subagent", "status": "running", "description": "x"} for i in ids])

  def test_a_running_one_survives_a_prompt_and_goes_once_finished(self):
    self.start()
    self.fire(fx("SubagentStart"))
    self.fire(self.stop(SUB))
    self.fire(fx("UserPromptSubmit"))
    self.assertEqual((self.rec(SUB)["state"], self.rec(SUB)["parent"]), ("spawned", SID))
    self.fire(self.pre("s1", agent_id=SUB, agent_type="general-purpose"))
    self.assertEqual(self.rec(SUB)["state"], "running")
    self.fire(fx("SubagentStop"))
    self.assertEqual(self.rec(SUB)["state"], "done")
    self.fire(fx("UserPromptSubmit"))
    self.assertEqual(self.rec(SUB)["state"], "gone")

  def test_one_launched_this_turn_is_known_before_any_stop(self):
    self.start()
    self.fire(fx("SubagentStart"))
    self.fire(dict(self.post(AGENT, "Agent", {"prompt": "go"}),
                   tool_response={"isAsync": True, "status": "async_launched", "agentId": SUB}))
    self.fire(fx("UserPromptSubmit"))
    self.assertEqual(self.rec(SUB)["state"], "spawned")

  def test_one_the_last_stop_no_longer_lists_goes(self):
    self.start()
    self.fire(fx("SubagentStart"))
    self.fire(self.stop(SUB))
    self.fire(self.stop())
    self.assertNotIn("bg_agents", self.rec())
    self.fire(fx("UserPromptSubmit"))
    self.assertEqual(self.rec(SUB)["state"], "gone")

  def test_odd_task_lists_are_ignored(self):
    self.start()
    for bad in (None, "x", {"id": SUB}, [None, 5, {"id": 3, "type": "subagent", "status": "running"},
                                         {"id": SUB, "type": "shell", "status": "running"}]):
      self.fire(dict(fx("Stop"), background_tasks=bad))
      self.assertNotIn("bg_agents", self.rec(), bad)
    self.fire(dict(self.post(AGENT, "Agent"), tool_response="done"))
    self.assertNotIn("bg_agents", self.rec())


class CompactAtTurnStartTest(HookBase):
  """A turn that starts with a compaction fires UserPromptSubmit and PreCompact(auto) together,
  then SessionStart(compact) and PostCompact together (captured on 2.1.355). The hooks are
  async, so either of a pair may be stored first."""

  def rest(self):
    self.start()
    self.fire(fx("SubagentStart"))
    self.fire(BackgroundSubagentTest.stop(SUB))

  def late(self, payload, by):
    """Fire a hook that took its time `by` seconds before the last stored event."""
    now = self.now
    self.now -= by + 1.0
    self.fire(payload)
    self.now = now

  def finish(self):
    self.assertEqual(self.rec()["state"], "running")
    self.assertEqual(self.rec(SUB)["state"], "spawned")
    self.fire(fx("Stop"))
    self.assertEqual(self.rec()["state"], "done")

  def test_the_prompt_is_stored_after_the_compaction_started(self):
    for order in (("PostCompact", "SessionStart.compact"), ("SessionStart.compact", "PostCompact")):
      self.rest()
      self.fire(dict(fx("PreCompact"), trigger="auto"))
      self.late(fx("UserPromptSubmit"), 0.005)
      for name in order:
        self.fire(fx(name))
      self.finish()

  def test_the_prompt_is_stored_after_a_short_compaction_ended(self):
    self.rest()
    for name in ("PreCompact", "PostCompact", "SessionStart.compact"):
      self.fire(dict(fx(name)))
    self.late(fx("UserPromptSubmit"), 0.5)
    self.finish()

  def test_a_prompt_overtaken_by_the_end_of_its_turn_or_by_much_stays_stale(self):
    self.start()
    self.fire(fx("Stop"))
    self.late(fx("UserPromptSubmit"), 0.5)
    self.assertEqual(self.rec()["state"], "done")
    self.fire(fx("PreCompact"))
    self.late(fx("UserPromptSubmit"), hook_claude.LATE_PROMPT + 1)
    self.assertEqual(self.rec()["tool"], "compacting")

  def test_a_compaction_at_rest_is_not_a_new_session(self):
    for order in (("PostCompact", "SessionStart.compact"), ("SessionStart.compact", "PostCompact")):
      self.start()
      self.fire(fx("Stop"))
      self.fire(fx("PreCompact"))
      for name in order:
        self.fire(fx(name))
      self.assertEqual(self.rec()["state"], "idle", order)

  def test_a_session_first_seen_at_its_compaction_is_still_added(self):
    self.fire(fx("SessionStart.compact"))
    self.assertEqual(self.rec()["state"], "spawned")


class PromptJiraTest(HookBase):
  """Jira keys from the first prompt that names one; the prompt text is never stored."""

  def prompt(self, text):
    self.fire(dict(fx("UserPromptSubmit"), prompt=text))

  def test_first_prompt_with_a_key_wins(self):
    self.fire(fx("SessionStart"))
    self.prompt("hello there")
    self.assertNotIn("prompt_jira", self.rec())
    self.prompt("look at AB-1933 and CD-5 please")
    self.assertEqual(self.rec()["prompt_jira"], ["AB-1933", "CD-5"])
    self.prompt("now AB-2000")
    r = self.rec()
    self.assertEqual(r["prompt_jira"], ["AB-1933", "CD-5"])
    self.assertNotIn("look at", json.dumps(r))

  def test_no_key_and_bad_prompts_leave_nothing(self):
    self.fire(fx("SessionStart"))
    for bad in (None, 5, ["AB-1"], "ab-1 lower"):
      self.fire(dict(fx("UserPromptSubmit"), prompt=bad))
    self.assertNotIn("prompt_jira", self.rec())
    self.assertEqual(self.rec()["state"], "running")


class SubagentCompactTest(HookBase):
  """PreCompact/PostCompact from inside a subagent are not the parent's."""

  def sub(self, name):
    return dict(fx(name), agent_id=SUB, agent_type="general-purpose")

  def test_a_done_parent_stays_done(self):
    self.start()
    self.fire(fx("Stop"))
    before = self.rec()
    self.assertEqual(before["state"], "done")
    self.fire(self.sub("PreCompact"))
    self.fire(self.sub("PostCompact"))
    self.assertEqual(self.rec(), before)

  def test_a_running_parent_is_untouched(self):
    self.start()
    self.fire(self.pre(AGENT, "Agent", {"prompt": "go"}))
    before = self.rec()
    self.fire(self.sub("PreCompact"))
    self.assertEqual(self.rec(), before)
    self.fire(self.sub("PostCompact"))
    self.assertEqual(self.rec(), before)

  def test_a_subagent_session_start_leaves_the_parent_alone(self):
    self.start()
    self.fire(self.pre(AGENT, "Agent", {"prompt": "go"}))
    before = self.rec()
    self.fire(dict(fx("SessionStart"), source="compact", agent_id=SUB, agent_type="general-purpose"))
    self.assertEqual(self.rec(), before)
    self.assertIsNone(self.rec(SUB))

  def test_the_parents_own_compaction_still_counts(self):
    self.start()
    self.fire(fx("PreCompact"))
    self.assertEqual(self.rec()["tool"], "compacting")


class ElicitationClearTest(HookBase):
  """DOC-DERIVED: Notification types elicitation_response / elicitation_complete."""

  def elicit(self):
    self.start()
    self.fire(self.pre(A, "mcp__x__ask", {"q": 1}))
    self.fire(doc_payload("Notification", notification_type="elicitation_dialog"))
    self.assertEqual(self.rec()["kind"], "input")

  def test_response_clears_the_input_wait(self):
    for typ in ("elicitation_response", "elicitation_complete"):
      shutil.rmtree(self.root, True)
      self.elicit()
      self.fire(doc_payload("Notification", notification_type=typ))
      r = self.rec()
      self.assertEqual(r["state"], "running", typ)
      self.assertNotIn("kind", r)

  def test_response_without_an_input_wait_changes_nothing(self):
    self.start()
    self.fire(self.pre(A, inp={"command": "a"}))
    self.fire(self.perm(inp={"command": "a"}))
    before = self.rec()
    self.fire(doc_payload("Notification", notification_type="elicitation_response"))
    self.assertEqual(self.rec(), before)

  def test_response_never_creates_a_record(self):
    self.fire(doc_payload("Notification", notification_type="elicitation_response"))
    self.assertEqual(store.load_all(), [])


class ServerStampTest(HookBase):
  def test_a_pane_record_carries_the_tmux_server_socket(self):
    self.fire(fx("SessionStart"), env=dict(ENV, TMUX="/tmp/tmux-1/default,123,0"))
    self.assertEqual(self.rec()["tmux_socket"], "/tmp/tmux-1/default")

  def test_no_tmux_or_no_pane_means_no_stamp(self):
    self.fire(fx("SessionStart"))
    self.assertNotIn("tmux_socket", self.rec())
    env = dict(ENV, TMUX="/tmp/tmux-1/default,123,0", CLAUDE_CODE_ENTRYPOINT="sdk-cli")
    self.fire(fx("SessionStart"), env=env)
    self.assertNotIn("tmux_socket", self.rec())


class HeadlessTest(HookBase):
  def test_print_mode_has_no_pane_even_inside_a_tmux_pane(self):
    # probed on Claude 2.1.339: claude -p from a pane keeps $TMUX_PANE but reports
    # CLAUDE_CODE_SESSION_ATTENDED=0 and CLAUDE_CODE_ENTRYPOINT=sdk-cli
    env = dict(ENV, CLAUDE_CODE_SESSION_ATTENDED="0", CLAUDE_CODE_ENTRYPOINT="sdk-cli")
    self.fire(fx("SessionStart"), env=env)
    r = self.rec()
    self.assertNotIn("pane", r)
    g = state.global_rollup(store.load_all())
    self.assertEqual((g["total"], g["headless"]["total"]), (0, 1))

  def test_interactive_session_keeps_its_pane(self):
    env = dict(ENV, CLAUDE_CODE_SESSION_ATTENDED="1", CLAUDE_CODE_ENTRYPOINT="cli")
    self.fire(fx("SessionStart"), env=env)
    self.assertEqual(self.rec()["pane"], "%0")


class EmitEventsTest(unittest.TestCase):
  def test_compact_end_is_a_valid_emit_event(self):
    self.assertEqual(emit.validate({"id": "a", "event": "compact_end"})["event"], "compact_end")


class HangGuardTest(HookBase):
  def test_run_arms_a_ten_second_alarm_and_disarms_it(self):
    calls = []
    real = hook_claude.signal.alarm
    with mock.patch.object(hook_claude.signal, "alarm",
                           side_effect=lambda n: calls.append(n) or real(n)):
      self.fire(fx("SessionStart"))
    self.assertEqual(calls, [10, 0])
    self.assertEqual(real(0), 0)

  def test_a_hook_blocked_on_stdin_exits_zero_silently(self):
    code = ("import sys; sys.path.insert(0, %r)\n"
            "from swarmdeck import hook_claude\n"
            "hook_claude.HOOK_TIMEOUT = 1\n"
            "sys.exit(hook_claude.run(['claude', 'Stop']))\n" % os.path.dirname(os.path.dirname(HERE)))
    t0 = time.time()
    p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         env=dict(os.environ, SWD_STATE_DIR=self.root))
    try:
      rc = p.wait(timeout=8)
      out, err = p.stdout.read(), p.stderr.read()
    finally:
      p.stdin.close()
      p.stdout.close()
      p.stderr.close()
      if p.poll() is None:
        p.kill()
    self.assertEqual((rc, out, err), (0, b"", b""))
    self.assertLess(time.time() - t0, 6)


class SubprocessTest(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdhook")
    self.addCleanup(shutil.rmtree, self.tmp, True)

  def call(self, event, payload, **env):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("SWD_", "TMUX", "CLAUDE"))}
    e.update(SWD_STATE_DIR=os.path.join(self.tmp, "state"), TMUX_PANE="%7", CLAUDE_PID="4242")
    e.update(env)
    return subprocess.run([SWD_BIN, "hook", "claude", event], input=json.dumps(payload),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True, env=e, timeout=30)

  def test_bin_swd_hook_claude_end_to_end(self):
    for name in ("SessionStart", "UserPromptSubmit", "PreToolUse", "Stop"):
      r = self.call(name, fx(name))
      self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""), name)
    with mock.patch.dict(os.environ, {"SWD_STATE_DIR": os.path.join(self.tmp, "state")}):
      rec = store.load(SID)
    self.assertEqual((rec["state"], rec["pane"], rec["pid"], rec["source"]),
                     ("done", "%7", 4242, "claude"))

  def test_estimator_marker_exits_at_once_and_writes_nothing(self):
    r = self.call("Stop", fx("Stop"), SWD_ESTIMATOR="1")
    self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
    self.assertFalse(os.path.exists(os.path.join(self.tmp, "state")))

  def test_garbage_stdin_exits_zero(self):
    e = dict(os.environ, SWD_STATE_DIR=os.path.join(self.tmp, "state"))
    r = subprocess.run([SWD_BIN, "hook", "claude", "Stop"], input="{{{", stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, env=e, timeout=30)
    self.assertEqual((r.returncode, r.stdout), (0, ""))

  def test_missing_event_argument_exits_zero(self):
    e = dict(os.environ, SWD_STATE_DIR=os.path.join(self.tmp, "state"))
    r = subprocess.run([SWD_BIN, "hook", "claude"], input="{}", stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, env=e, timeout=30)
    self.assertEqual((r.returncode, r.stdout), (0, ""))


if __name__ == "__main__":
  unittest.main()


class ExtrasTest(HookBase):
  """Repo, title and task list kept on the record beside the state."""

  def transcript(self, *lines):
    path = os.path.join(self.tmp, "t.jsonl")
    with open(path, "w") as f:
      for o in lines:
        f.write(json.dumps(o) + "\n")
    return path

  def test_the_title_comes_from_the_transcript_at_a_prompt_and_at_stop(self):
    path = self.transcript({"type": "user", "message": {"content": "hi"}},
                           {"type": "ai-title", "aiTitle": "First title"})
    self.fire(fx("SessionStart"))
    self.fire(dict(fx("UserPromptSubmit"), transcript_path=path))
    self.assertEqual(self.rec()["title"], "First title")
    with open(path, "a") as f:
      f.write(json.dumps({"type": "ai-title", "aiTitle": "Better title"}) + "\n")
      f.write(json.dumps({"type": "custom-title", "customTitle": "Mine"}) + "\n")
      f.write(json.dumps({"type": "ai-title", "aiTitle": "Later ai"}) + "\n")
    self.fire(dict(fx("Stop"), transcript_path=path))
    self.assertEqual(self.rec()["title"], "Mine")  # a custom title beats an ai one

  def test_read_title_survives_junk(self):
    path = self.transcript({"type": "ai-title"}, {"type": "ai-title", "aiTitle": 5})
    with open(path, "a") as f:
      f.write('{"type":"ai-title", broken\n')
    self.assertIsNone(hook_claude.read_title(path))
    self.assertIsNone(hook_claude.read_title("relative.jsonl"))
    self.assertIsNone(hook_claude.read_title(os.path.join(self.tmp, "missing.jsonl")))

  def test_the_repo_comes_from_git_and_survives_a_cd_out_of_it(self):
    repo = os.path.join(self.tmp, "myrepo")
    sub = os.path.join(repo, "src", "deep")
    os.makedirs(sub)
    subprocess.run(["git", "init", "-q", repo], check=True)
    self.fire(dict(fx("SessionStart"), cwd=sub))
    self.assertEqual(self.rec()["repo"], "myrepo")
    self.fire(doc_payload("CwdChanged", old_cwd=sub, new_cwd=self.tmp))
    r = self.rec()
    self.assertEqual((r["cwd"], r["repo"]), (self.tmp, "myrepo"))
    self.assertEqual(r["repo_cwd"], sub)
    self.assertNotIn("nogit", r)

  def test_outside_any_repo_the_record_says_nogit(self):
    plain = os.path.join(self.tmp, "plain")
    os.makedirs(plain)
    with mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": self.tmp}):
      self.fire(dict(fx("SessionStart"), cwd=plain))
    r = self.rec()
    self.assertNotIn("repo", r)
    self.assertIs(r["nogit"], True)

  def test_todowrite_sets_the_task_list(self):
    self.start()
    todos = {"todos": [{"content": "a", "status": "in_progress"}, {"content": "b", "status": "bogus"}]}
    self.fire(self.post("t1", name="TodoWrite", inp=todos))
    self.assertEqual(self.rec()["todos"], [{"label": "a", "status": "in_progress"}])

  def test_task_hooks_build_the_task_list(self):
    self.start()
    self.fire(doc_payload("TaskCreated", task_id="1", task_subject="first"))
    self.fire(doc_payload("TaskCreated", task_id="2", task_subject="second"))
    self.fire(self.post("u1", name="TaskUpdate", inp={"taskId": "1", "status": "in_progress"}))
    self.fire(doc_payload("TaskCompleted", task_id="2", task_subject="second"))
    self.assertEqual([(t["label"], t["status"]) for t in self.rec()["todos"]],
                     [("first", "in_progress"), ("second", "completed")])
    self.assertEqual(self.rec()["progress"], "1/2")
