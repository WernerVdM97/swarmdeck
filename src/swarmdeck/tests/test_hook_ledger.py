"""Hook wiring: ledger notes (turn, tool, active time) and the transcript-path meta op."""
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

from swarmdeck import hook_claude, ledger, store  # noqa: E402
from swarmdeck.tests.test_hook_claude import (  # noqa: E402
  ENV, SID, SUB, SWD_BIN, HookBase, doc_payload, fx)


class LedgerBase(HookBase):
  def day(self):
    return ledger._load_day(ledger.day_of(self.now))["sessions"]

  def entry(self, sid=SID):
    return self.day().get(sid, {})


class NoteTest(LedgerBase):
  def test_prompt_notes_a_turn(self):
    self.start()
    self.assertEqual(self.entry()["turns"], 1)
    self.fire(fx("UserPromptSubmit"))
    self.assertEqual(self.entry()["turns"], 2)

  def test_tool_starts_reach_the_ledger_when_the_run_ends(self):
    self.start()
    self.fire(self.pre("t1"))
    self.fire(self.pre("t2"))
    self.assertNotIn("tools", self.entry())
    self.fire(fx("Stop"))
    self.assertEqual(self.entry()["tools"], 2)

  def test_pre_tool_use_neither_imports_nor_writes_the_ledger(self):
    self.start()
    shutil.rmtree(ledger.ledger_dir(), True)
    with mock.patch.object(ledger, "_txn") as txn:
      self.fire(self.pre("t1"))
      self.fire(self.pre("t2", name="Edit"))
    txn.assert_not_called()
    self.assertFalse(os.path.exists(ledger.ledger_dir()))

  def test_each_run_flushes_only_its_own_tools(self):
    self.start()
    for i in range(2):
      self.fire(self.pre("a%d" % i))
    self.fire(fx("Stop"))
    self.fire(fx("UserPromptSubmit"))
    for i in range(3):
      self.fire(self.pre("b%d" % i))
    self.fire(fx("Stop"))
    self.assertEqual(self.entry()["tools"], 5)
    self.assertEqual(self.entry()["turns"], 2)

  def test_the_flushed_count_is_kept_on_the_record(self):
    self.start()
    self.fire(self.pre("t1"))
    self.fire(self.pre("t2"))
    self.fire(fx("Stop"))
    self.assertEqual((self.rec()["ticks"], self.rec()["tools_noted"]), (2, 2))

  def test_a_session_end_after_the_stop_adds_no_tools(self):
    self.start()
    self.fire(self.pre("t1"))
    self.fire(fx("Stop"))
    self.fire(fx("SessionEnd"))
    self.assertEqual(self.entry()["tools"], 1)

  def test_a_run_ended_by_error_interrupt_or_session_end_flushes_too(self):
    for name, payload in (("StopFailure", doc_payload("StopFailure", error="rate_limit")),
                          ("Interrupt", fx("Interrupt.stop")), ("SessionEnd", fx("SessionEnd"))):
      self.setUp()
      self.start()
      self.fire(self.pre("t1"))
      self.fire(self.pre("t2"))
      self.fire(payload)
      self.assertEqual(self.entry().get("tools"), 2, name)

  def test_a_run_without_tools_writes_no_tools_key(self):
    self.start()
    self.fire(fx("Stop"))
    self.assertNotIn("tools", self.entry())

  def test_a_long_run_is_flushed_in_one_ledger_write(self):
    self.start()
    for i in range(60):
      self.fire(self.pre("t%d" % i))
    real = ledger._txn
    with mock.patch.object(ledger, "_txn", side_effect=real) as txn:
      self.fire(fx("Stop"))
    self.assertLessEqual(txn.call_count, 2)  # the tools and the active time
    self.assertEqual(self.entry()["tools"], 60)

  def test_the_hook_uses_the_public_counter(self):
    self.start()
    self.fire(self.pre("t1"))
    with mock.patch.object(ledger, "note_tool", wraps=ledger.note_tool) as nt:
      self.fire(fx("Stop"))
    nt.assert_called_once()
    self.assertEqual(nt.call_args[0][:2], (SID, 1))


class SubagentToolsTest(LedgerBase):
  def sub_pre(self, tid, agent=SUB):
    return self.pre(tid, agent_id=agent, agent_type="Explore")

  def test_a_subagents_tools_count_on_the_parent_session(self):
    self.start()
    self.fire(fx("SubagentStart"))
    self.fire(self.pre("p1"))
    self.fire(self.sub_pre("s1"))
    self.fire(self.sub_pre("s2"))
    self.assertNotIn("tools", self.entry())
    self.fire(fx("Stop"))
    self.assertEqual(self.entry()["tools"], 3)
    self.assertNotIn(SUB, self.day())

  def test_a_subagent_tool_costs_no_ledger_write_and_no_publish(self):
    self.start()
    self.fire(fx("SubagentStart"))
    shutil.rmtree(ledger.ledger_dir(), True)
    n = len(self.published)
    with mock.patch.object(ledger, "_txn") as txn:
      self.fire(self.sub_pre("s1"))
      self.fire(self.sub_pre("s2"))
    txn.assert_not_called()
    self.assertFalse(os.path.exists(ledger.ledger_dir()))
    self.assertEqual(len(self.published), n + 1)  # only its first tool: spawned -> running

  def test_subagent_tools_are_counted_once_across_runs(self):
    self.start()
    self.fire(self.sub_pre("s1"))
    self.fire(fx("Stop"))
    self.fire(fx("UserPromptSubmit"))
    self.fire(self.sub_pre("s2"))
    self.fire(self.sub_pre("s3"))
    self.fire(fx("Stop"))
    self.assertEqual(self.entry()["tools"], 3)

  def test_a_subagent_tool_never_creates_or_revives_the_parent(self):
    self.fire(self.sub_pre("s1"))
    self.assertIsNone(self.rec())
    self.start()
    self.fire(fx("SessionEnd"))
    self.fire(self.sub_pre("s2"))
    self.assertEqual(self.rec()["state"], "gone")
    self.assertNotIn("sub_ticks", self.rec())

  def test_a_subagent_tool_leaves_state_and_time_alone(self):
    self.start()
    before = self.rec()
    self.fire(self.sub_pre("s1"))
    after = self.rec()
    for k in ("state", "ts", "state_since", "tool"):
      self.assertEqual(after.get(k), before.get(k), k)
    self.assertEqual(after["sub_ticks"], 1)


  def test_other_events_note_nothing(self):
    self.start()
    before = self.entry()
    for p in (self.post("t1"), doc_payload("CwdChanged", new_cwd="/x"),
              doc_payload("TaskCreated", task_id="1")):
      self.fire(p)
    self.assertEqual(self.entry(), before)

  def test_stop_notes_the_active_time_of_the_run(self):
    self.start()
    run_since = self.rec()["run_since"]
    self.tick(30)
    self.fire(fx("Stop"))
    self.assertEqual(self.entry()["active_s"], round(self.now - run_since, 1))

  def test_a_second_stop_or_the_session_end_after_it_adds_nothing(self):
    self.start()
    self.tick(30)
    self.fire(fx("Stop"))
    once = self.entry()["active_s"]
    self.fire(fx("Stop"))
    self.fire(fx("SessionEnd"))
    self.assertEqual(self.entry()["active_s"], once)

  def test_error_interrupt_and_session_end_note_an_active_run(self):
    for name, payload in (("StopFailure", doc_payload("StopFailure", error="rate_limit")),
                          ("Interrupt", fx("Interrupt.stop")), ("SessionEnd", fx("SessionEnd"))):
      self.setUp()
      self.start()
      run_since = self.rec()["run_since"]
      self.tick(12)
      self.fire(payload)
      self.assertEqual(self.entry().get("active_s"), round(self.now - run_since, 1), name)

  def test_a_stop_without_a_record_notes_nothing(self):
    self.fire(fx("Stop"))
    self.assertFalse(os.path.exists(ledger.ledger_dir()))

  def test_a_waiting_run_still_counts(self):
    self.start()
    run_since = self.rec()["run_since"]
    self.fire(self.perm())
    self.tick(20)
    self.fire(fx("Stop"))
    self.assertEqual(self.entry()["active_s"], round(self.now - run_since, 1))


class HostileCounterTest(LedgerBase):
  """A counter a stray `swd emit` made non-finite must not stop the run end being stored."""
  BIG = {"-Infinity": 1, "Infinity": 0, "NaN": 0, "1e308": 0, "-1e308": 1}

  def emit_counter(self, name, literal):
    p = subprocess.run([SWD_BIN, "emit", "-"], input='{"id": "%s", "event": "tool_end", "ts": %r, "%s": %s}'
                       % (SID, self.now, name, literal), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True, timeout=30,
                       env=dict(os.environ, SWD_STATE_DIR=self.root))
    self.assertEqual((p.returncode, p.stderr), (0, ""))

  def test_a_non_finite_or_huge_counter_never_stops_done_or_the_publish(self):
    for name in ("tools_noted", "sub_noted"):
      for literal, tools in self.BIG.items():
        self.setUp()
        self.start()
        self.fire(self.pre("t1"))
        self.emit_counter(name, literal)
        self.assertEqual(repr(self.rec()[name]), repr(json.loads(literal)), (name, literal))
        n = len(self.published)
        self.fire(fx("Stop"))
        self.assertEqual(self.rec()["state"], "done", (name, literal))
        self.assertGreater(len(self.published), n, (name, literal))

  def test_a_counter_of_the_wrong_type_counts_as_zero(self):
    self.start()
    self.fire(self.pre("t1"))
    store.update(SID, lambda r: dict(r, tools_noted="x", sub_ticks=[1], ticks=True))
    self.fire(fx("Stop"))
    self.assertEqual(self.rec()["state"], "done")

  def test_the_gap_helper_clamps(self):
    gap = hook_claude._gap
    self.assertEqual(gap({"ticks": 5, "tools_noted": 2}, "ticks", "tools_noted"), 3)
    for bad in (float("inf"), float("-inf"), float("nan"), 1e308, -1e308, "x", None, True):
      for rec in ({"ticks": bad, "tools_noted": 0}, {"ticks": 3, "tools_noted": bad}):
        v = gap(rec, "ticks", "tools_noted")
        self.assertIsInstance(v, int)
        self.assertGreaterEqual(v, 0)


class RunEndRaceTest(LedgerBase):
  """The flush is worked out under the lock that stores the run end, so two hooks that end
  the same run (Stop and SessionEnd) count its tools and time once."""

  SLOW = ("import io, os, sys, time\nsys.path.insert(0, %r)\n"
          "from swarmdeck import hook_claude, store\n"
          "orig = store.update\n"
          "def slow(agent_id, fn):\n"
          "  def wrapped(rec):\n"
          "    time.sleep(float(os.environ['HOLD']))\n"
          "    return fn(rec)\n"
          "  return orig(agent_id, wrapped)\n"
          "if os.environ.get('HOLD'):\n"
          "  store.update = slow\n"
          "hook_claude.run(['claude', sys.argv[1]], io.StringIO(sys.stdin.read()),\n"
          "                {'TMUX_PANE': '%%0', 'CLAUDE_PID': '76280'})\n"
          % os.path.join(os.path.dirname(os.path.dirname(HERE))))

  def spawn(self, event, payload, hold=None):
    env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE", "HOLD")}
    env["SWD_STATE_DIR"] = self.root
    if hold:
      env["HOLD"] = str(hold)
    path = os.path.join(self.tmp, "payload-%s.json" % event)
    with open(path, "w") as f:
      json.dump(payload, f)
    with open(path) as f:
      return subprocess.Popen([sys.executable, "-c", self.SLOW, event], stdin=f,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                              universal_newlines=True)

  def test_a_concurrent_stop_and_session_end_count_once(self):
    for first, second in (("Stop", "SessionEnd"), ("SessionEnd", "Stop")):
      self.setUp()
      self.start()
      for i in range(3):
        self.fire(self.pre("t%d" % i))
      a = self.spawn(first, fx(first), hold=1.0)
      time.sleep(0.4)
      b = self.spawn(second, fx(second))
      for p in (a, b):
        out, err = p.communicate(timeout=30)
        self.assertEqual((p.returncode, err), (0, ""))
      day = ledger._load_day(ledger.day_of(time.time()))["sessions"]
      e = day[SID]
      self.assertEqual(e["tools"], 3, (first, e))
      self.assertLessEqual(e["active_s"], ledger.MAX_SECONDS, (first, e))  # one run's worth
      self.assertEqual(e.get("turns", 0), 0)  # the prompt was fired in-process on the fake clock


class OrderTest(LedgerBase):
  def test_the_ledger_is_noted_after_the_publish(self):
    self.start()
    order = []
    real = hook_claude.emit.safe_publish
    with mock.patch.object(hook_claude.emit, "safe_publish",
                           side_effect=lambda: order.append("publish")), \
        mock.patch.object(ledger, "note_turn", side_effect=lambda *a, **k: order.append("turn")), \
        mock.patch.object(ledger, "note_tool", side_effect=lambda *a, **k: order.append("tool")), \
        mock.patch.object(ledger, "note_active", side_effect=lambda *a, **k: order.append("active")):
      self.fire(fx("UserPromptSubmit"))
      self.fire(self.pre("t1"))
      self.fire(fx("Stop"))
    self.assertEqual(order, ["publish", "turn", "publish", "publish", "tool", "active"])


class NeverRaisesTest(LedgerBase):
  def test_a_failing_ledger_does_not_stop_the_hook(self):
    self.start()
    self.fire(self.pre("t1"))
    with mock.patch.object(ledger, "note_tool", side_effect=OSError("disk full")), \
        mock.patch.object(ledger, "note_active", side_effect=OSError("disk full")):
      self.fire(fx("Stop"))
    self.assertEqual(self.rec()["state"], "done")

  def test_a_failing_note_does_not_drop_the_publish(self):
    self.start()
    n = len(self.published)
    with mock.patch.object(ledger, "note_turn", side_effect=RuntimeError("x")):
      self.fire(fx("UserPromptSubmit"))
    self.assertGreater(len(self.published), n)

  def test_an_unwritable_ledger_dir_is_silent(self):
    self.start()
    shutil.rmtree(ledger.ledger_dir())
    with open(os.path.join(self.root, "ledger"), "w") as f:
      f.write("a file where the directory should be")
    self.fire(self.pre("t1"))
    self.fire(fx("Stop"))
    self.assertEqual(self.rec()["state"], "done")


class TranscriptTest(LedgerBase):
  def test_prompt_stores_the_transcript_path(self):
    self.start()
    self.assertEqual(self.rec()["transcript"], fx("UserPromptSubmit")["transcript_path"])

  def test_it_rides_on_the_prompt_op_and_costs_no_second_write(self):
    ops = hook_claude.plan("UserPromptSubmit", fx("UserPromptSubmit"), ENV, 5.0)
    self.assertEqual([("ev" in o, bool(o.get("end_children"))) for o in ops], [(True, False), (False, True)])
    self.assertNotIn("meta", ops[0])
    self.assertEqual(ops[0]["ev"]["transcript"], fx("UserPromptSubmit")["transcript_path"])
    self.start()
    real = store.update
    with mock.patch.object(store, "update", side_effect=real) as upd:
      self.fire(fx("UserPromptSubmit"))
    self.assertEqual(upd.call_count, 1)

  def test_no_path_or_a_bad_one_stores_nothing(self):
    for tp in (None, "", 5, ["x"]):
      p = dict(fx("UserPromptSubmit"), transcript_path=tp)
      ev = hook_claude.plan("UserPromptSubmit", p, ENV, 5.0)[0]["ev"]
      self.assertNotIn("transcript", ev, repr(tp))

  def test_other_events_do_not_store_it(self):
    ops = hook_claude.plan("Stop", dict(fx("Stop"), transcript_path="/x.jsonl"), ENV, 5.0)
    self.assertNotIn("transcript", ops[0]["ev"])

  def test_a_changed_path_replaces_it(self):
    self.start()
    self.fire(dict(fx("UserPromptSubmit"), transcript_path="/new.jsonl"))
    self.assertEqual(self.rec()["transcript"], "/new.jsonl")


class LazyImportTest(unittest.TestCase):
  """The hook and emit paths must not pull in the UI, stats, estimator or statusline code."""

  HEAVY = ("swarmdeck.ui", "swarmdeck.ui.app", "swarmdeck.stats", "swarmdeck.estimator", "swarmdeck.statusfeed", "swarmdeck.gitinfo",
           "swarmdeck.faces")

  def setUp(self):
    # an agent's first event fixes its face, and that alone needs git and the faces
    self.loaded(["hook", "claude", "SessionStart"], json.dumps(fx("SessionStart")))
    self.loaded(["emit", "--id", "x", "--event", "spawn"], "")

  def loaded(self, argv, stdin):
    code = ("import sys, json\nsys.path.insert(0, %r)\nfrom swarmdeck import cli\n"
            "cli.main(%r)\nprint(json.dumps(sorted(m for m in sys.modules if m.startswith('swarmdeck'))))"
            % (os.path.join(os.path.dirname(os.path.dirname(HERE))), argv))
    env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE", "SWD_TMUX_SOCKET")}
    p = subprocess.run([sys.executable, "-S", "-c", code], input=stdin, env=env,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                       timeout=30)
    self.assertEqual(p.returncode, 0, p.stderr)
    return json.loads(p.stdout.strip().splitlines()[-1])

  def test_hook_events_that_note_nothing_do_not_import_the_ledger(self):
    mods = self.loaded(["hook", "claude", "PostToolUse"], json.dumps(fx("PostToolUse")))
    for m in self.HEAVY + ("swarmdeck.ledger",):
      self.assertNotIn(m, mods)

  def test_pre_tool_use_does_not_import_the_ledger_either(self):
    mods = self.loaded(["hook", "claude", "PreToolUse"], json.dumps(fx("PreToolUse")))
    for m in self.HEAVY + ("swarmdeck.ledger",):
      self.assertNotIn(m, mods)

  def test_emit_imports_none_of_them(self):
    mods = self.loaded(["emit", "--id", "x", "--event", "prompt"], "")
    for m in self.HEAVY + ("swarmdeck.ledger",):
      self.assertNotIn(m, mods)


if __name__ == "__main__":
  unittest.main()
