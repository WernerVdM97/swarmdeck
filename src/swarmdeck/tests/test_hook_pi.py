"""pi adapter: payloads recorded from pi 1.11.0 (fixtures/pi) go through the real extension
under node into the real bin/swd, and the stored record is asserted.

The `input`, `editor` and `select` dialogs and the `error` stop reason are the recorded
payloads with that one value changed.
"""
import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

from swarmdeck import ledger, store  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
FIXTURES = os.path.join(HERE, "fixtures", "pi")
EXTENSION = os.path.join(ROOT, "integrations", "pi", "swarmdeck.js")
DRIVER = os.path.join(HERE, "pi_driver.mjs")
SWD_BIN = os.path.join(ROOT, "bin", "swd")
NODE = shutil.which("node")


def fx(name):
  with open(os.path.join(FIXTURES, name + ".json")) as f:
    return json.load(f)


SID = fx("session_start")["ctx"]["sessionId"]
SUB = fx("session_start.print")["ctx"]["sessionId"]


@unittest.skipUnless(NODE, "node is not installed")
class PiBase(unittest.TestCase):
  # what `swd` on PATH does: log the event, then hand it to the real one
  SWD = '#!/bin/sh\nbody=$(cat)\nprintf \'%%s\\n\' "$body" >> "%(log)s"\nprintf %%s "$body" | "%(swd)s" "$@"\n'

  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdpi")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.root = os.path.join(self.tmp, "state")
    self.bindir = os.path.join(self.tmp, "bin")
    self.log = os.path.join(self.tmp, "events.jsonl")
    os.makedirs(self.bindir)
    self.proc = None
    self.fake_swd(self.SWD % {"log": self.log, "swd": SWD_BIN})

  def fake_swd(self, text):
    path = os.path.join(self.bindir, "swd")
    if text is None:
      os.unlink(path)
      return
    with open(path, "w") as f:
      f.write(text)
    os.chmod(path, 0o755)

  def driver(self, pane="%0", env=None, path=None):
    """Start a fresh pi process (once per test unless stopped)."""
    full = dict(os.environ, SWD_STATE_DIR=self.root)
    full.pop("SWD_PI_SESSION", None)
    full["PATH"] = path or os.pathsep.join([self.bindir, os.path.dirname(sys.executable), "/usr/bin", "/bin"])
    if pane:
      full["TMUX_PANE"] = pane
    full.update(env or {})
    self.proc = subprocess.Popen([NODE, DRIVER, EXTENSION], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, universal_newlines=True, env=full)
    self.addCleanup(self.stop, self.proc)

  def stop(self, proc=None):
    proc = proc or self.proc
    if proc is None or proc.stdout.closed:
      return ""
    proc.stdin.close()
    try:
      proc.wait(20)
    except subprocess.TimeoutExpired:
      proc.kill()
      proc.wait()
    err = proc.stderr.read()
    proc.stdout.close()
    proc.stderr.close()
    return err

  def send(self, cmd):
    if self.proc is None:
      self.driver()
    self.proc.stdin.write(json.dumps(cmd) + "\n")
    self.proc.stdin.flush()
    if not select.select([self.proc.stdout], [], [], 30)[0]:
      self.fail("the driver did not answer")
    line = self.proc.stdout.readline()
    if not line:
      self.fail("the driver died: " + self.stop())
    reply = json.loads(line)
    self.assertNotIn("thrown", reply)
    return reply

  def load(self, i="a"):
    return self.send({"op": "load", "i": i})

  def fire(self, fixture, i="a", drain=True, event=None, **ctx):
    """One recorded payload into instance `i`; `event` and keywords override its parts."""
    p = fx(fixture)
    return self.send({"op": "fire", "i": i, "drain": drain, "event": dict(p["event"], **(event or {})),
                      "ctx": dict(p["ctx"], **ctx)})

  def drain(self):
    self.send({"op": "drain", "drain": True})

  def rec(self, agent_id=SID):
    with mock.patch.dict(os.environ, {"SWD_STATE_DIR": self.root}):
      return store.load(agent_id)

  def state(self, agent_id=SID):
    return self.rec(agent_id)["state"]

  def sent(self):
    if not os.path.exists(self.log):
      return []
    with open(self.log) as f:
      return [json.loads(line) for line in f if line.strip()]

  def names(self):
    return [e["event"] for e in self.sent()]

  def ids(self, event):
    return [e["tool_id"] for e in self.sent() if e["event"] == event]

  def start(self, i="a"):
    self.load(i)
    self.fire("session_start", i)
    self.fire("agent_start", i)


class MappingTest(PiBase):
  def test_session_start_spawns(self):
    self.load()
    self.fire("session_start")
    r = self.rec()
    self.assertEqual((r["state"], r["pane"], r["source"], r["pid"], r["cwd"]),
                     ("spawned", "%0", "pi", self.proc.pid, "/home/user/proj"))
    self.assertNotIn("headless", r)
    self.assertNotIn("parent", r)
    self.assertNotIn("label", r)

  def test_every_reason_spawns(self):
    for name in ("session_start.reload", "session_start.new"):
      self.stop()
      self.proc = None
      shutil.rmtree(self.root, True)
      self.load()
      self.fire(name)
      self.assertEqual(self.state(), "spawned", name)

  def test_a_run_prompts_once_and_is_done_when_settled(self):
    self.start()
    self.assertEqual(self.state(), "running")
    self.fire("agent_start")  # a retry
    self.fire("message_end.stop")
    self.fire("agent_settled")
    self.assertEqual(self.state(), "done")
    self.assertEqual(self.names(), ["spawn", "prompt", "done"])
    self.fire("agent_start")
    self.assertEqual(self.state(), "running")

  def test_the_session_file_goes_with_spawn_and_prompt(self):
    file = "/home/user/.pi/agent/sessions/s.jsonl"
    self.load()
    for name in ("session_start", "agent_start", "tool_execution_start", "tool_execution_end", "agent_settled"):
      self.fire(name, sessionFile=file)
    self.assertEqual([e.get("transcript") for e in self.sent()], [file, file, None, None, None])
    self.assertEqual(self.rec()["transcript"], file)

  def test_a_session_without_a_file_names_none(self):
    self.start()
    self.assertNotIn("transcript", self.sent()[0])
    self.assertNotIn("transcript", self.rec())

  def test_context_goes_with_prompt_and_done(self):
    self.load()
    self.fire("session_start")
    usage = {"tokens": 1, "contextWindow": 10, "percent": 12.345}
    self.fire("agent_start", usage=usage)
    self.assertEqual(self.rec()["context"], 12.3)
    self.fire("agent_settled", usage=dict(usage, percent=20))
    self.assertEqual(self.rec()["context"], 20)

  def test_escape_is_idle(self):
    self.start()
    self.fire("tool_execution_start")
    self.fire("tool_execution_end")
    self.fire("message_end.aborted")
    self.fire("agent_settled.aborted")
    self.assertEqual(self.state(), "idle")
    self.assertEqual(self.names()[-1], "interrupt")

  def test_a_run_whose_last_answer_failed_is_an_error(self):
    self.start()
    self.fire("message_end.stop", event={"message": {"role": "assistant", "stopReason": "error"}})
    self.fire("agent_settled")
    self.assertEqual(self.state(), "error")

  def test_a_retry_that_works_after_a_failure_is_done(self):
    self.start()
    self.fire("message_end.stop", event={"message": {"role": "assistant", "stopReason": "error"}})
    self.fire("agent_start")
    self.fire("message_end.stop")
    self.fire("agent_settled")
    self.assertEqual(self.state(), "done")

  def test_tools_start_and_end(self):
    self.start()
    self.fire("tool_execution_start")
    r = self.rec()
    self.assertEqual((r["state"], r["tool"]), ("running", "bash"))
    self.fire("tool_execution_end")
    self.assertNotIn("tool", self.rec())
    self.assertEqual([e["tool"] for e in self.sent()[2:]], ["bash"] * 2)
    self.assertEqual(self.ids("tool_start"), self.ids("tool_end"))

  def test_calls_made_by_another_tool_are_skipped(self):
    self.start()
    nested = {"parentToolCallId": "call_outer", "toolCallId": "call_outer/1"}
    self.fire("tool_execution_start", event=nested)
    self.fire("tool_execution_end", event=nested)
    self.assertEqual(self.names(), ["spawn", "prompt"])

  def test_no_content_is_sent(self):
    self.start()
    for name in ("tool_execution_start", "tool_execution_end", "tool_execution_start.open_dialog",
                 "ui_prompt_start.confirm", "ui_prompt_end.confirm", "tool_execution_end.open_dialog",
                 "session_compact_failed", "message_end.stop", "agent_settled"):
      self.fire(name)
    with open(self.log) as f:
      text = f.read()
    self.assertNotIn("SECRET", text)
    self.assertNotIn("Compaction failed", text)

  def test_manual_compaction_ends_idle(self):
    self.start()
    self.fire("agent_settled")
    self.fire("session_before_compact")
    self.assertEqual((self.state(), self.rec()["tool"]), ("running", "compacting"))
    self.fire("session_compact")
    self.assertEqual(self.state(), "idle")

  def test_automatic_compaction_keeps_running(self):
    self.start()
    self.fire("session_before_compact", event={"reason": "threshold"})
    self.fire("session_compact", event={"reason": "threshold"})
    self.assertEqual(self.state(), "running")

  def test_failed_compaction_ends_too(self):
    self.start()
    self.fire("agent_settled")
    self.fire("session_before_compact")
    self.fire("session_compact_failed")
    self.assertEqual(self.state(), "idle")

  def test_the_questionnaire_waits_by_its_custom_dialog(self):
    # the order pi recorded: tool start, prompt start, prompt end, tool end
    self.start()
    self.fire("tool_execution_start.ask_user_question")
    self.assertEqual(self.state(), "running")
    self.fire("ui_prompt_start.custom")
    r = self.rec()
    self.assertEqual((r["state"], r["kind"]), ("waiting", "question"))
    self.fire("ui_prompt_end.custom")
    r = self.rec()
    self.assertEqual((r["state"], r["tool"]), ("running", "ask_user_question"))
    self.fire("tool_execution_end.ask_user_question")
    self.assertNotIn("tool", self.rec())

  def test_a_custom_dialog_that_opens_with_no_tool_in_flight_is_not_a_wait(self):
    # a panel that opens at agent_start and stays open
    self.start()
    self.fire("ui_prompt_start.custom")
    self.assertEqual(self.state(), "running")
    self.fire("tool_execution_start")
    self.fire("tool_execution_end")
    self.fire("ui_prompt_end.custom")
    self.assertEqual(self.names(), ["spawn", "prompt", "tool_start", "tool_end"])

  def test_dialog_kinds_and_resume_with_a_tool_in_flight(self):
    self.start()
    for kind, want in (("confirm", "permission"), ("input", "input"), ("editor", "input"),
                       ("select", "question"), ("custom", "question")):
      self.fire("tool_execution_start.open_dialog", event={"toolCallId": "call_" + kind})
      self.fire("ui_prompt_start.confirm", event={"kind": kind})
      r = self.rec()
      self.assertEqual((r["state"], r["kind"]), ("waiting", want), kind)
      self.assertTrue(r["wait_tool"].startswith("ui-"), kind)
      self.fire("ui_prompt_end.confirm", event={"kind": kind})
      r = self.rec()
      self.assertEqual((r["state"], r["tool"]), ("running", "open_dialog"), kind)
      self.fire("tool_execution_end.open_dialog", event={"toolCallId": "call_" + kind})
      self.assertNotIn("tool", self.rec())

  def test_a_parallel_tool_ending_leaves_the_dialog_waiting(self):
    self.start()
    for i in ("A", "B"):
      self.fire("tool_execution_start.open_dialog", event={"toolCallId": i})
    self.fire("ui_prompt_start.confirm")  # opened by A
    self.fire("tool_execution_end.open_dialog", event={"toolCallId": "B"})
    self.assertEqual(self.state(), "waiting")
    self.fire("ui_prompt_end.confirm")
    r = self.rec()
    self.assertEqual((r["state"], r["tool"]), ("running", "open_dialog"))
    self.assertEqual(self.sent()[-1]["tool_id"], self.ids("tool_start")[0])

  def test_a_tool_shown_again_after_a_dialog_still_ends(self):
    self.start()
    self.fire("tool_execution_start")
    self.fire("ui_prompt_start.confirm")
    # both still queued behind the dialog's end
    self.fire("ui_prompt_end.confirm", drain=False)
    self.fire("tool_execution_end", drain=False)
    self.drain()
    self.assertEqual((self.sent()[-1]["event"], self.sent()[-1]["tool_id"]), ("tool_end", self.ids("tool_start")[0]))
    self.assertNotIn("tool", self.rec())

  def test_a_permission_gate_and_then_the_questionnaire(self):
    self.start()
    self.fire("tool_execution_start.ask_user_question")
    seen = []
    for name in ("ui_prompt_start.confirm", "ui_prompt_end.confirm",
                 "ui_prompt_start.custom", "ui_prompt_end.custom"):
      self.fire(name)
      seen.append((self.state(), self.rec().get("kind")))
    self.assertEqual(seen, [("waiting", "permission"), ("running", None),
                            ("waiting", "question"), ("running", None)])

  def test_the_tool_shown_again_stays_when_the_other_one_ends(self):
    self.start()
    self.fire("tool_execution_start.open_dialog", event={"toolCallId": "A"})
    self.fire("tool_execution_start", event={"toolCallId": "B"})
    self.fire("ui_prompt_start.confirm")
    self.fire("ui_prompt_end.confirm")
    self.fire("tool_execution_end.open_dialog", event={"toolCallId": "A"})
    self.assertEqual(self.rec()["tool"], "bash")

  def test_a_panel_opened_beside_a_tool_waits_only_until_the_tool_ends(self):
    self.start()
    self.fire("tool_execution_start")
    self.fire("ui_prompt_start.custom")
    self.fire("tool_execution_end")
    r = self.rec()
    self.assertEqual(r["state"], "running")
    self.assertNotIn("tool", r)
    self.assertNotIn("tool_fps", r)
    self.fire("ui_prompt_end.custom")
    self.assertEqual(self.names(), ["spawn", "prompt", "tool_start", "wait", "tool_end", "tool_end"])

  def test_a_dialog_still_waits_when_the_last_tool_ends(self):
    self.start()
    for kind in ("confirm", "select", "input", "editor"):
      self.fire("tool_execution_start")
      self.fire("ui_prompt_start.confirm", event={"kind": kind})
      self.fire("tool_execution_end")
      r = self.rec()
      self.assertEqual(r["state"], "waiting", kind)
      self.assertNotIn("tool_fps", r, kind)
      self.fire("ui_prompt_end.confirm", event={"kind": kind})
      self.assertEqual(self.state(), "running", kind)

  def test_a_repeated_call_id_is_a_new_call(self):
    self.start()
    for turn in (1, 2):
      self.fire("tool_execution_start")
      self.assertEqual(self.rec().get("tool"), "bash", turn)
      self.fire("tool_execution_end")
    self.assertEqual(len(set(self.ids("tool_start"))), 2)

  def test_a_call_id_is_new_after_a_reload_too(self):
    self.start()
    self.fire("tool_execution_start")
    self.fire("tool_execution_end")
    self.fire("session_shutdown.reload")
    self.load("b")
    self.fire("session_start.reload", "b")
    self.fire("agent_start", "b")
    self.fire("tool_execution_start", "b")
    self.assertEqual(self.rec().get("tool"), "bash")

  def test_settling_forgets_the_tools_in_flight(self):
    self.start()
    self.fire("tool_execution_start")  # its end never comes
    self.fire("agent_settled")
    self.fire("agent_start")
    self.fire("ui_prompt_start.custom")
    self.assertEqual(self.state(), "running")

  def test_settling_forgets_the_open_dialog(self):
    self.start()
    self.fire("ui_prompt_start.confirm")
    self.fire("agent_settled")
    self.fire("ui_prompt_end.confirm")
    self.assertEqual(self.names(), ["spawn", "prompt", "wait", "done"])

  def test_a_failure_does_not_count_for_the_next_run(self):
    self.start()
    self.fire("message_end.stop", event={"message": {"role": "assistant", "stopReason": "error"}})
    self.fire("agent_settled")
    self.fire("agent_start")
    self.fire("agent_settled")
    self.assertEqual(self.state(), "done")

  def test_escape_wins_over_a_failed_answer(self):
    self.start()
    self.fire("message_end.stop", event={"message": {"role": "assistant", "stopReason": "error"}})
    self.fire("agent_settled.aborted")
    self.assertEqual(self.state(), "idle")

  def test_dialog_without_a_tool_in_flight_resumes_each_time(self):
    self.start()
    for _ in range(2):
      self.fire("ui_prompt_start.confirm")
      self.assertEqual(self.state(), "waiting")
      self.fire("ui_prompt_end.confirm")
      self.assertEqual(self.state(), "running")
    self.assertEqual(len(set(self.ids("wait"))), 2)

  def test_dialog_outside_a_run_is_ignored(self):
    self.load()
    self.fire("session_start")
    self.fire("ui_prompt_start.confirm")
    self.fire("ui_prompt_end.confirm")
    self.assertEqual(self.names(), ["spawn"])
    self.assertEqual(self.state(), "spawned")

  def test_end_for_every_reason_but_reload(self):
    for reason in ("quit", "new", "resume", "fork"):
      self.stop()
      self.proc = None
      shutil.rmtree(self.root, True)
      self.start()
      reply = self.fire("session_shutdown.quit", event={"reason": reason}, drain=False)
      self.assertTrue(reply["awaited"], reason)
      # stored by the time the handler's promise resolves
      self.assertEqual(self.state(), "gone", reason)

  def test_the_session_name_goes_along_as_the_label(self):
    self.start()
    before = len(self.sent())
    self.fire("session_info_changed", name="demo")
    self.assertEqual(len(self.sent()), before)
    self.fire("agent_settled", name="demo")
    self.assertEqual(self.rec()["label"], "demo")


class ProcessTest(PiBase):
  def test_without_swd_nothing_happens(self):
    self.fake_swd(None)
    self.driver(path=self.bindir)
    self.start()
    self.fire("tool_execution_start")
    reply = self.fire("session_shutdown.quit")
    self.assertFalse(reply["awaited"])
    self.assertIsNone(reply.get("env"))
    self.assertFalse(os.path.exists(self.root))
    self.assertEqual(self.stop(), "")

  def test_a_failing_swd_is_silent(self):
    self.fake_swd("#!/bin/sh\ncat >/dev/null\necho boom\necho boom >&2\nexit 1\n")
    self.start()
    self.fire("agent_settled")
    self.fire("session_shutdown.quit")
    self.assertEqual(self.stop(), "")

  def test_a_hanging_swd_does_not_slow_pi_and_end_returns_in_time(self):
    self.fake_swd("#!/bin/sh\nexec sleep 30\n")
    self.load()
    for name in ("session_start", "agent_start", "tool_execution_start"):
      self.assertLess(self.fire(name, drain=False)["ms"], 500, name)
    reply = self.fire("session_shutdown.quit", drain=False)
    self.assertGreaterEqual(reply["ms"], 1500)
    self.assertLess(reply["ms"], 3000)

  def test_a_hanging_swd_does_not_keep_pi_alive(self):
    pidfile = os.path.join(self.tmp, "pid")
    self.fake_swd('#!/bin/sh\necho $$ > "%s"\nexec sleep 30\n' % pidfile)
    self.load()
    self.fire("session_start", drain=False)
    deadline = time.time() + 10
    while not (os.path.exists(pidfile) and os.path.getsize(pidfile)):
      self.assertLess(time.time(), deadline, "swd did not start")
      time.sleep(0.01)
    with open(pidfile) as f:
      pid = int(f.read())
    # only still there when pi left it behind
    self.addCleanup(lambda: subprocess.call(["kill", "-9", str(pid)], stderr=subprocess.DEVNULL))
    started = time.time()
    self.proc.stdin.close()
    self.proc.wait(20)
    self.assertLess(time.time() - started, 2)

  def test_a_hanging_swd_is_killed_and_the_queue_goes_on(self):
    mark = os.path.join(self.tmp, "hung")
    self.fake_swd('#!/bin/sh\nif [ ! -e "%s" ]; then : > "%s"; exec sleep 30; fi\n' % (mark, mark)
                  + self.SWD.split("\n", 1)[1] % {"log": self.log, "swd": SWD_BIN})
    self.load()
    self.fire("session_start", drain=False)
    started = time.time()
    self.fire("agent_start")
    self.assertGreater(time.time() - started, 4)
    self.assertLess(time.time() - started, 15)
    self.assertEqual(self.names(), ["prompt"])

  def test_order_under_a_burst_of_parallel_tools(self):
    self.load()
    self.fire("session_start", drain=False)
    self.fire("agent_start", drain=False)
    ids = ["call_%d" % n for n in range(8)]
    for i in ids:
      self.fire("tool_execution_start", event={"toolCallId": i}, drain=False)
    for i in ids:
      self.fire("tool_execution_end", event={"toolCallId": i}, drain=False)
    self.fire("agent_settled", drain=False)
    self.drain()
    sent = self.sent()
    self.assertEqual([e["ts"] for e in sent], sorted(e["ts"] for e in sent))
    self.assertEqual([sent[0]["event"], sent[1]["event"], sent[-1]["event"]], ["spawn", "prompt", "done"])
    # a call whose start was still queued when it ended is not sent at all
    starts = [e["tool_id"] for e in sent if e["event"] == "tool_start"]
    ends = [e["tool_id"] for e in sent if e["event"] == "tool_end"]
    self.assertEqual(sorted(starts), sorted(ends))
    self.assertLess(len(starts), len(ids))
    self.assertEqual(self.state(), "done")

  def test_a_queued_pair_with_a_dialog_is_kept(self):
    self.load()
    self.fire("session_start", drain=False)
    self.fire("agent_start", drain=False)
    for name in ("tool_execution_start.ask_user_question", "ui_prompt_start.custom",
                 "ui_prompt_end.custom", "tool_execution_end.ask_user_question"):
      self.fire(name, drain=False)
    self.drain()
    self.assertEqual(self.names(), ["spawn", "prompt", "tool_start", "wait", "tool_end", "tool_start", "tool_end"])
    self.assertEqual(self.sent()[-1]["tool_id"], self.ids("tool_start")[0])
    self.assertEqual(self.state(), "running")
    self.assertNotIn("tool", self.rec())

  def test_end_drops_the_queue(self):
    self.load()
    self.fire("session_start", drain=False)
    for _ in range(3):
      self.fire("agent_start", drain=False)
      self.fire("agent_settled", drain=False)
    self.fire("session_shutdown.quit")
    self.assertEqual(self.state(), "gone")
    self.assertLess(len(self.sent()), 5)


def entries(name):
  return fx("entries." + name)


class SpendBase(PiBase):
  """What a session spent, from entries recorded with mock models (USD per million tokens:
  input 1, output 10, cache read 0.1; "other" 3, 15 and 0.3; "free" nothing)."""

  KEYS = ("tokens_in", "tokens_out", "cache_read", "cache_write", "usd")

  def entry(self, agent_id=SID):
    with mock.patch.dict(os.environ, {"SWD_STATE_DIR": self.root}):
      return ledger._load_day(ledger.day_of())["sessions"].get(agent_id, {})

  def spent(self, agent_id=SID):
    e = self.entry(agent_id)
    return tuple(e.get(k, 0) for k in self.KEYS)

  def open(self, entries=(), i="a", fixture="session_start", **ctx):
    self.load(i)
    return self.fire(fixture, i, entries=list(entries), **ctx)

  def run_of(self, entries, i="a", **ctx):
    self.fire("agent_start", i, **ctx)
    self.fire("message_end.stop", i, entries=entries, **ctx)
    self.fire("agent_settled", i, entries=entries, **ctx)


class SpendTest(SpendBase):
  def test_a_priced_run_is_booked(self):
    self.open(model="mock")
    self.run_of(entries("priced"), model="mock")
    self.assertEqual(self.spent(), (1600, 20, 400, 0, 0.00184))
    self.assertEqual(self.entry()["by_model"]["mock"]["tokens_in"], 1600)
    self.assertEqual((self.entry()["source"], self.entry()["turns"]), ("pi", 1))
    r = self.rec()
    self.assertEqual((r["model"], r["tokens_in"], r["tokens_out"], r["tokens_cr"]), ("mock", 2000, 20, 400))

  def test_a_model_without_a_price_sends_tokens_and_no_usd(self):
    self.open(model="free")
    self.run_of(entries("unpriced"), model="free")
    self.assertEqual(self.spent(), (1600, 20, 400, 0, 0))
    for e in self.sent():
      self.assertNotIn("usd", e)

  def test_a_switch_of_model_counts_under_each(self):
    all_ = entries("switch")
    first = all_[:[n for n, e in enumerate(all_) if e.get("message", {}).get("role") == "assistant"][1] + 1]
    self.open(model="mock")
    self.run_of(first, model="mock")
    self.run_of(all_, model="other")
    by = self.entry()["by_model"]
    self.assertEqual({m: (b["tokens_in"], b["usd"]) for m, b in by.items()},
                     {"mock": (1600, 0.00184), "other": (800, 0.00261)})

  def test_a_prompt_after_a_switch_names_the_model_picked(self):
    self.open(entries("priced"), model="mock")
    self.fire("agent_start", entries=entries("priced"), model="other")
    self.assertEqual(self.sent()[-1]["model"], "other")

  def test_the_model_is_named_as_stats_shows_it(self):
    for n, (given, want) in enumerate((("deepseek/deepseek-v4.1-flash", "deepseek-v4.1-flash"),
                                       ("anthropic/claude-opus-4-6", "opus"), ("claude-sonnet-5", "sonnet"),
                                       ("gpt-9", "gpt-9"))):
      self.open(i="i%d" % n, model=given, sessionId="s%d" % n)
      self.assertEqual(self.sent()[-1]["model"], want, given)

  def test_a_resume_is_a_start_and_not_spend(self):
    old = entries("priced")
    self.open(old)
    self.assertEqual(self.spent(), (0, 0, 0, 0, 0))
    self.assertEqual(self.sent()[0]["usd"], 0.00184)
    self.run_of(old + [dict(old[-1], id="new1", parentId=old[-1]["id"])])
    self.assertEqual(self.spent(), (800, 10, 200, 0, 0.00092))

  def test_a_fork_is_a_start_and_not_spend(self):
    old = entries("fork")
    self.open(old, fixture="session_start.new")
    new = fx("session_start.new")["ctx"]["sessionId"]
    self.fire("session_shutdown.quit", entries=old, sessionId=new)
    self.assertEqual(self.spent(new), (0, 0, 0, 0, 0))

  def test_a_compaction_counts_as_pi_counts_it(self):
    self.open()
    self.run_of(entries("compact"))
    # get_session_stats of the recorded session: 4000, 50, 1000, 0.0046
    self.assertEqual(self.spent(), (4000, 50, 1000, 0, 0.0046))

  def test_moving_in_the_tree_neither_lowers_nor_repeats(self):
    old = entries("priced")
    self.open()
    self.run_of(old)
    back = old[-3]["id"]  # before the last two entries
    self.fire("session_before_tree", entries=old)
    summary = {"type": "branch_summary", "id": "sum1", "parentId": back, "usage": old[-1]["message"]["usage"]}
    self.run_of(old + [summary])
    self.fire("agent_start", entries=old + [summary], leaf=back)
    self.fire("agent_settled", entries=old + [summary], leaf=back)
    self.assertEqual(self.spent(), (2400, 30, 600, 0, 0.00276))
    self.assertEqual(self.sent()[-1]["tokens_in"], 2400)

  def test_what_is_left_behind_in_the_tree_is_counted_before_the_move(self):
    old = entries("priced")
    self.open()
    self.fire("session_before_tree", entries=old)
    self.fire("session_shutdown.quit", entries=old, leaf=old[1]["id"])
    self.assertEqual(self.spent()[0], 1600)

  def test_tool_results_and_appended_usage_count(self):
    self.open()
    self.run_of(entries("paid"))
    # two answers, the tool's own 30 and the 70 it appended: 0.00184 + 0.003 + 0.007
    self.assertEqual(self.spent(), (1700, 30, 400, 0, 0.01184))

  def test_a_tool_end_carries_totals_only_when_they_changed(self):
    old = entries("priced")
    self.open()
    self.fire("agent_start")
    for n in range(2):
      self.fire("tool_execution_start", entries=old, event={"toolCallId": "c%d" % n})
      self.fire("tool_execution_end", entries=old, event={"toolCallId": "c%d" % n})
    ends = [e for e in self.sent() if e["event"] == "tool_end"]
    self.assertEqual([("tokens_in" in e, "model" in e) for e in ends], [(True, True), (False, False)])
    for e in self.sent():
      if e["event"] == "tool_start":
        self.assertNotIn("tokens_in", e)

  def test_a_tool_shown_again_after_a_dialog_is_one_call(self):
    self.open()
    self.fire("agent_start")
    for name in ("tool_execution_start.open_dialog", "ui_prompt_start.confirm", "ui_prompt_end.confirm",
                 "tool_execution_end.open_dialog", "agent_settled"):
      self.fire(name)
    self.assertEqual(self.entry()["tools"], 1)

  def test_print_with_spawn_and_end_alone(self):
    self.open(fixture="session_start.print")
    self.fire("session_shutdown.quit", entries=entries("priced"), sessionId=SUB)
    self.assertEqual(self.spent(SUB), (1600, 20, 400, 0, 0.00184))

  def test_a_reload_counts_nothing_twice(self):
    old = entries("priced")
    self.open()
    self.run_of(old)
    self.fire("session_shutdown.reload", entries=old)
    self.open(old, i="b", fixture="session_start.reload")
    self.fire("session_shutdown.quit", "b", entries=old)
    self.assertEqual(self.spent(), (1600, 20, 400, 0, 0.00184))

  def tokens_by_model(self):
    return {m: b["tokens_in"] for m, b in self.entry()["by_model"].items() if b.get("tokens_in")}

  def used(self, model="tiny"):
    """The priced entries and a usage entry of another model after them."""
    old = entries("priced")
    usage = {"input": 100, "output": 1, "cost": {"total": 0.001}}
    return old + [{"type": "usage", "id": "u9", "parentId": old[-1]["id"], "model": model, "usage": usage}]

  def test_a_usage_entry_does_not_take_over_the_model(self):
    self.open(model="mock")
    self.run_of(self.used(), model="mock")
    self.assertEqual(self.tokens_by_model(), {"mock": 1700})
    self.assertEqual(self.entry()["model"], "mock")

  def test_a_usage_entry_names_the_model_when_none_is_known(self):
    self.open(self.used()[-1:], model=None)
    self.assertEqual(self.sent()[-1]["model"], "tiny")

  def test_the_model_that_spent_is_named_not_the_one_picked_since(self):
    self.open(model="mock")
    self.run_of(entries("priced"), model="other")
    self.assertEqual(self.tokens_by_model(), {"mock": 1600})

  def test_a_tool_end_with_totals_is_not_cancelled_in_the_queue(self):
    self.fake_swd("#!/bin/sh\nsleep 0.3\n" + self.SWD.split("\n", 1)[1] % {"log": self.log, "swd": SWD_BIN})
    self.open()
    self.fire("agent_start", drain=False)
    self.fire("tool_execution_start", drain=False)
    self.fire("tool_execution_end", entries=entries("priced"))
    self.assertEqual(self.names(), ["spawn", "prompt", "tool_start", "tool_end"])
    self.assertEqual(self.sent()[-1]["tokens_in"], 1600)

  def test_tool_result_details_of_another_shape_lose_nothing(self):
    usage = {"input": 100, "output": 1, "cost": {"total": 0.5}}
    shapes = [3, {"a": 1}, "x", [None], [{"results": 3}], [{"results": [None]}],
              [{"results": [{"usage": usage, "sessionFile": 0}]}]]
    old = entries("priced")
    for n, shape in enumerate(shapes):
      old.append({"type": "message", "id": "bad%d" % n, "parentId": old[-1]["id"],
                  "message": {"role": "toolResult", "usage": usage, "details": {"completions": shape}}})
    self.open()
    self.run_of(old)
    self.assertEqual(self.spent(), (2300, 27, 400, 0, 3.50184))

  def test_broken_usage_counts_nothing(self):
    bad = [{"type": "usage", "id": "u1", "parentId": None,
            "usage": {"input": -5, "output": "x", "cacheRead": None, "cost": {"total": -1}}},
           {"type": "usage", "id": "u2", "parentId": "u1", "usage": {}}]
    self.open(bad)
    e = self.sent()[0]
    self.assertEqual([e[k] for k in self.KEYS[:4]], [0, 0, 0, 0])
    self.assertNotIn("usd", e)


class QuitTest(SpendBase):
  """Quitting while an event is still being stored."""

  # sits between the day and the index write of a `done`: killed there, `end` books the growth again
  SLOW = """#!%(python)s
import io, sys, time
sys.path.insert(0, %(src)r)
from swarmdeck import cli, ledger
body, real, slept = sys.stdin.read(), ledger._write_json, []
def write(path, obj):
  real(path, obj)
  if not slept and '"event":"done"' in body and not path.endswith(ledger.INDEX_FILE):
    slept.append(True)
    open(%(mark)r, "w").close()
    time.sleep(0.4)
ledger._write_json = write
sys.stdin = io.StringIO(body)
sys.exit(cli.main(sys.argv[1:]))
"""

  def wait_for(self, path):
    deadline = time.time() + 10
    while not (os.path.exists(path) and os.path.getsize(path)):
      self.assertLess(time.time(), deadline, "swd did not get there")
      time.sleep(0.01)

  def test_an_event_being_stored_is_let_finish_and_books_once(self):
    mark = os.path.join(self.tmp, "written")
    self.fake_swd(self.SLOW % {"python": sys.executable, "src": os.path.join(ROOT, "src"), "mark": mark})
    self.open(model="mock")
    self.fire("agent_start", model="mock")
    self.fire("agent_settled", drain=False, entries=entries("priced"), model="mock")
    deadline = time.time() + 10
    while not os.path.exists(mark):
      self.assertLess(time.time(), deadline, "done was not stored")
      time.sleep(0.01)
    reply = self.fire("session_shutdown.quit", entries=entries("priced"), model="mock")
    self.assertLess(reply["ms"], 1500)
    self.assertEqual(self.spent(), (1600, 20, 400, 0, 0.00184))
    self.assertEqual(self.state(), "gone")

  def test_a_hanging_event_does_not_keep_end_back_and_is_killed(self):
    pidfile = os.path.join(self.tmp, "pid")
    self.fake_swd('#!/bin/sh\nbody=$(cat)\ncase $body in *\'"event":"prompt"\'*) echo $$ > "%s"; exec sleep 30;; esac\n'
                  'printf %%s "$body" | "%s" "$@"\n' % (pidfile, SWD_BIN))
    self.load()
    self.fire("session_start")
    self.fire("agent_start", drain=False)
    self.wait_for(pidfile)
    with open(pidfile) as f:
      pid = int(f.read())
    self.addCleanup(lambda: subprocess.call(["kill", "-9", str(pid)], stderr=subprocess.DEVNULL))
    reply = self.fire("session_shutdown.quit", drain=False)
    self.assertLess(reply["ms"], 3000)
    self.assertEqual(self.state(), "gone")
    deadline = time.time() + 1
    while subprocess.call(["kill", "-0", str(pid)], stderr=subprocess.DEVNULL) == 0:
      self.assertLess(time.time(), deadline, "the hanging swd is still running")
      time.sleep(0.01)


class BackgroundSpendTest(SpendBase):
  """A background run of pi-subagents books its own session, and `bg_wait` hands its usage to
  the parent as well."""

  def child(self, marked=True, headed=SUB):
    path = os.path.join(self.tmp, "child.jsonl")
    lines = [{"type": "session", "id": SUB}] + entries("child")
    if marked:
      lines.append({"type": "custom", "customType": "swarmdeck", "data": {"session": headed},
                    "id": "mark", "parentId": lines[-1]["id"]})
    with open(path, "w") as f:
      f.write("".join(json.dumps(e) + "\n" for e in lines))
    return path

  def waited(self, path):
    text = json.dumps(entries("wait")).replace("{CHILD}", path)
    self.open()
    self.run_of(json.loads(text))
    return self.spent()

  # the parent's own three answers, and with them the child's two
  OWN = (2400, 30, 600, 0, 0.00276)
  WITH_CHILD = (4000, 50, 1000, 0, 0.0046)

  def test_a_child_that_books_itself_is_left_out(self):
    self.assertEqual(self.waited(self.child()), self.OWN)

  def test_a_child_without_the_adapter_counts_in_the_parent(self):
    self.assertEqual(self.waited(self.child(marked=False)), self.WITH_CHILD)

  def test_a_mark_copied_from_another_session_says_nothing(self):
    self.assertEqual(self.waited(self.child(headed=SID)), self.WITH_CHILD)

  def test_a_child_file_that_is_gone_counts_as_booked_by_the_child(self):
    self.assertEqual(self.waited(os.path.join(self.tmp, "none.jsonl")), self.OWN)

  def test_a_child_file_that_cannot_be_read_counts_as_booked_by_the_child(self):
    self.assertEqual(self.waited(self.tmp), self.OWN)

  def with_parent(self):
    self.driver(env={"SWD_PI_SESSION": "%d:%s" % (os.getpid(), SID)})

  def test_a_headless_session_without_a_parent_marks_nothing(self):
    self.assertEqual(self.open(fixture="session_start.print")["appended"], [])

  def test_a_headless_session_marks_itself_once(self):
    self.with_parent()
    reply = self.open(fixture="session_start.print")
    self.assertEqual(reply["appended"], [{"type": "custom", "customType": "swarmdeck", "data": {"session": SUB}}])
    old = entries("child") + [dict(reply["appended"][0], id="mark", parentId=None)]
    self.assertEqual(self.open(old, i="b", fixture="session_start.print")["appended"], [])

  def test_a_child_that_outlived_its_parent_marks_itself(self):
    done = subprocess.Popen(["true"])
    done.wait()
    self.driver(env={"SWD_PI_SESSION": "%d:%s" % (done.pid, SID)})
    reply = self.open(fixture="session_start.print")
    self.assertEqual([e["data"] for e in reply["appended"]], [{"session": SUB}])
    self.assertNotIn("parent", self.rec(SUB))

  def test_a_tui_session_marks_nothing(self):
    self.assertEqual(self.open()["appended"], [])


class SessionsTest(PiBase):
  def test_reload_keeps_the_session(self):
    self.start()
    reply = self.fire("session_shutdown.reload")
    self.assertFalse(reply["awaited"])
    self.load("b")
    self.fire("session_start.reload", "b")
    self.assertEqual(self.state(), "running")
    self.assertEqual(self.names(), ["spawn", "prompt", "spawn"])
    self.assertNotIn("parent", self.rec())

  def test_replacement_ends_the_old_session_and_the_variable_follows(self):
    new = "019f0000-0000-7000-8000-000000000009"
    self.load()
    first = self.fire("session_start")
    self.assertEqual(first["env"], "%d:%s" % (self.proc.pid, SID))
    self.fire("agent_start")
    gone = self.fire("session_shutdown.new")
    self.assertIsNone(gone.get("env"))
    self.load("b")
    second = self.fire("session_start.new", "b", sessionId=new)
    self.assertEqual(second["env"], "%d:%s" % (self.proc.pid, new))
    self.assertEqual((self.state(), self.state(new)), ("gone", "spawned"))
    self.assertNotIn("parent", self.rec(new))
    # nothing of the old run is left: a settle without a start says nothing
    self.fire("agent_settled", "b", sessionId=new)
    self.assertEqual(self.names()[-1], "spawn")

  def test_print_mode_is_headless_without_a_pane(self):
    self.load()
    self.fire("session_start.print")
    r = self.rec(SUB)
    self.assertTrue(r["headless"])
    self.assertNotIn("pane", r)
    self.assertNotIn("parent", r)

  def test_a_tui_outside_tmux_has_no_pane(self):
    self.driver(pane=None)
    self.load()
    self.fire("session_start")
    self.assertNotIn("pane", self.sent()[0])
    self.assertNotIn("headless", self.sent()[0])

  def test_a_pi_started_by_a_pi_has_a_parent(self):
    self.driver(env={"SWD_PI_SESSION": "%d:%s" % (os.getpid(), SID)})
    self.load()
    self.fire("session_start.print")
    self.assertEqual(self.rec(SUB)["parent"], SID)

  def test_a_tui_never_has_a_parent(self):
    other = "019f0000-0000-7000-8000-000000000007"
    self.driver(env={"SWD_PI_SESSION": "%d:%s" % (os.getpid(), other)})
    self.load()
    reply = self.fire("session_start")
    self.assertNotIn("parent", self.rec())
    self.assertEqual(reply["env"], "%d:%s" % (self.proc.pid, SID))

  def test_a_variable_left_by_a_dead_process_is_ignored(self):
    done = subprocess.Popen(["true"])
    done.wait()
    self.driver(env={"SWD_PI_SESSION": "%d:%s" % (done.pid, SID)})
    self.load()
    self.fire("session_start.print")
    self.assertNotIn("parent", self.rec(SUB))

  def test_in_process_session_is_a_child_and_not_the_parent(self):
    self.start()
    self.load("sub")
    self.fire("session_start.print", "sub")
    reply = self.fire("agent_start", "sub", mode="print", sessionId=SUB)
    self.assertEqual(self.rec(SUB)["parent"], SID)
    self.assertEqual(reply["env"], "%d:%s" % (self.proc.pid, SID))
    self.fire("agent_settled", "sub", mode="print", sessionId=SUB)
    self.fire("session_shutdown.quit", "sub", mode="print", sessionId=SUB)
    self.assertEqual((self.state(SUB), self.state()), ("gone", "running"))
    self.assertEqual(reply["env"], "%d:%s" % (self.proc.pid, SID))

  def test_siblings_in_a_runner_share_the_outside_parent(self):
    third = "019f0000-0000-7000-8000-000000000003"
    self.driver(env={"SWD_PI_SESSION": "%d:%s" % (os.getpid(), SID)})
    self.load()
    self.fire("session_start.print")
    self.load("b")
    self.fire("session_start.print", "b", sessionId=third)
    self.assertEqual((self.rec(SUB)["parent"], self.rec(third)["parent"]), (SID, SID))


if __name__ == "__main__":
  unittest.main()
