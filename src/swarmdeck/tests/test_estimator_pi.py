"""The estimator for pi sessions: made-up session files, and a fake `pi` on the PATH that logs
how it was called and prints JSON lines as `pi -p --mode json` does."""
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

from swarmdeck import config, emit, estimator, estimator_pi, ledger, stats, store  # noqa: E402
from swarmdeck.tests.test_estimator import FAKE, NOW, SID, Case, planned, rec  # noqa: E402

FAKE_PI = os.path.join(HERE, "fixtures", "estimator", "fake_pi.py")
SRC = os.path.dirname(os.path.dirname(HERE))
STAMP = "2026-12-09T08:00:%02d.123Z"


class Session:
  """A made-up session file; every entry hangs on the one before it unless `parent` says so."""

  def __init__(self, path):
    self.path = path
    self.entries = [{"type": "session", "version": 3, "id": "s", "timestamp": STAMP % 0, "cwd": "/home/user/proj"}]

  def add(self, type, parent=None, **kw):
    n = len(self.entries)
    parent = parent or (self.entries[-1]["id"] if n > 1 else None)
    self.entries.append(dict({"type": type, "id": "e%d" % n, "parentId": parent,
                              "timestamp": STAMP % min(n, 59)}, **kw))
    return "e%d" % n

  def message(self, role, content, parent=None, **kw):
    return self.add("message", parent, message=dict({"role": role, "content": content}, **kw))

  def user(self, text, parent=None):
    return self.message("user", [{"type": "text", "text": text}], parent)

  def says(self, text, parent=None):
    return self.message("assistant", [{"type": "text", "text": text}], parent)

  def calls(self, name, parent=None):
    return self.message("assistant", [{"type": "toolCall", "id": "c", "name": name,
                                       "arguments": {"command": "SECRET-INPUT"}}], parent)

  def write(self, tail=""):
    with open(self.path, "w", encoding="utf-8") as f:
      f.write("".join(json.dumps(e) + "\n" for e in self.entries) + tail)
    return self.path


class PiCase(Case):
  def setUp(self):
    super().setUp()
    self.session = Session(os.path.join(self.tmp, "session.jsonl"))

  def rec(self, make=rec, **kw):
    return make(**dict({"source": "pi", "transcript": self.session.write()}, **kw))

  def digest(self, purpose="plan", **kw):
    return estimator.digest(self.rec(rec if purpose == "plan" else planned, **kw), purpose)


class ReaderTest(PiCase):
  def goal(self, text):
    self.session = Session(self.session.path)
    self.session.user(text)
    got = estimator.scan(self.session.write(), source="pi")
    return got["goal"].split(": ", 1)[1] if got else None

  def test_a_digest_like_claudes(self):
    self.session.user("Fix the parser")
    self.session.says("I will read it first.")
    self.session.calls("read")
    self.session.calls("bash")
    self.session.calls("bash")
    self.assertEqual(self.digest(), "Goal (the user's latest prompt): Fix the parser\n"
                                    "Recent assistant notes:\n- I will read it first.\n"
                                    "Recent tools: read, bash x2")

  def test_only_what_was_typed_said_and_called_is_read(self):
    s = self.session
    s.add("model_change", provider="p", modelId="SECRET")
    s.message("system", "SECRET", sections={"cwd": "SECRET"})
    s.user("Fix the parser")
    s.message("assistant", [{"type": "thinking", "thinking": "SECRET"}, {"type": "text", "text": "On it."},
                            {"type": "toolCall", "id": "c", "name": "bash", "arguments": {"command": "SECRET"}}])
    s.message("toolResult", [{"type": "text", "text": "SECRET"}], toolCallId="c", toolName="bash")
    s.message("bashExecution", "SECRET", command="SECRET", output="SECRET")
    s.message("custom", "SECRET")
    s.add("custom", customType="x", data={"a": "SECRET"})
    s.add("custom_message", customType="x", content="SECRET", display=True)
    s.add("compaction", summary="SECRET", firstKeptEntryId="e1")
    s.add("branch_summary", summary="SECRET", fromId="e1")
    s.add("label", targetId="e1", label="SECRET")
    s.add("session_info", name="SECRET")
    for purpose in ("plan", "grade", "final"):
      text = self.digest(purpose, est_at=1)
      self.assertNotIn("SECRET", text)
      self.assertNotIn(self.tmp, text)
      self.assertIn("- On it.", text)
      self.assertIn("Recent tools: bash", text)

  def test_a_left_branch_is_not_read(self):
    s = self.session
    root = s.user("Look at the module")
    asked = s.says("Shall I rewrite it?")
    s.user("Rewrite everything", asked)
    s.says("Rewriting.")
    s.calls("write")
    s.user("Leave it and only write the tests", asked)
    s.says("Writing tests.")
    s.calls("edit")
    text = self.digest()
    self.assertIn("latest prompt): Leave it and only write the tests", text)
    self.assertIn("Look at the module", text)
    self.assertIn("Shall I rewrite it?", text)
    self.assertNotIn("Rewriting.", text)
    self.assertNotIn("Rewrite everything", text)
    self.assertIn("Recent tools: edit", text)
    s.add("label", root, targetId=root, label="x")  # the leaf can be any kind of entry
    self.assertNotIn("Leave it", self.digest())

  def test_a_second_root(self):
    self.session.user("The first one")
    self.session.says("Yes.")
    self.session.user("Another start")
    self.session.entries[-1]["parentId"] = None
    self.assertEqual(self.digest(), "Goal (the user's latest prompt): Another start")

  def test_a_broken_tree_ends_the_branch(self):
    s = self.session
    s.user("Fix the parser")
    s.says("One.")
    for parent in ("gone", 5, [], {"a": 1}, "e3"):  # e3 is itself
      self.session.entries[3:] = []
      s.user("The last prompt")
      s.entries[-1]["parentId"] = parent
      self.assertEqual(self.digest(), "Goal (the user's latest prompt): The last prompt", parent)

  def test_garbage_lines(self):
    self.session.user("Fix the parser")
    self.session.message("assistant", "text of an odd shape")
    self.session.message("assistant", [None, 5, {"type": "text"}, {"type": "toolCall"}, {"type": "toolCall", "name": 7}])
    self.session.add("message", message="no")
    self.session.add("message")
    path = self.session.write('[1]\nnull\n{"type":"message","message":{}}\n{"type":"mess')
    got = estimator.scan(path, source="pi")
    self.assertEqual(got, {"goal": "Goal (the user's latest prompt): Fix the parser",
                           "notes": ["text of an odd shape"], "tools": []})
    for text in ("", "\n\n", "junk"):
      with open(path, "w") as f:
        f.write(text)
      self.assertIsNone(estimator.scan(path, source="pi"))
    self.assertIsNone(estimator.scan(path + ".none", source="pi"))

  def test_content_as_a_string(self):
    self.session.message("user", '<file name="/a">x</file>\nFix the parser')
    self.assertEqual(self.digest(), "Goal (the user's latest prompt): Fix the parser")

  def test_attached_files_go(self):
    f = '<file name="/home/user/%s">\nSECRET </file> SECRET\n</file>\n'
    self.assertEqual(self.goal(f % "a.py" + "Fix it"), "Fix it")
    self.assertEqual(self.goal(f % "a.py" + f % "b.py" + "Fix both"), "Fix both")
    self.assertEqual(self.goal('<file name="/home/user/a.png"></file>\nWhat is this'), "What is this")
    self.assertIsNone(self.goal(f % "a.py"))
    self.assertIsNone(self.goal('<file name="/home/user/a.py">SECRET, never closed'))

  def test_a_skill_goes_but_its_name_can_stand_in(self):
    s = '<skill name="tidy-up" location="/home/user/s/SKILL.md">\nSECRET </skill> SECRET\n</skill>'
    self.assertEqual(self.goal(s + "\n\nonly the docs"), "only the docs")
    self.assertEqual(self.goal(s), "skill tidy-up")
    self.assertEqual(self.goal('<file name="/a">x</file>\n' + s), "skill tidy-up")

  def test_files_and_skills_go_wherever_they_are(self):
    f = '<file name="/home/user/a.py">\nSECRET </file> SECRET\n</file>\n'
    s = '<skill name="tidy-up" location="/home/user/s/SKILL.md">\nSECRET </skill> SECRET\n</skill>'
    self.assertEqual(self.goal("piped text" + f + "go"), "piped text go")
    self.assertEqual(self.goal("[ctx] " + f + f + "go"), "[ctx] go")
    self.assertEqual(self.goal("look:\n" + f), "look:")
    self.assertEqual(self.goal("[ctx] " + s + "\n\nonly the docs"), "[ctx] only the docs")
    self.assertEqual(self.goal("[ctx] " + s), "[ctx]")
    self.assertEqual(self.goal("one " + f + "two " + s + " three"), "one two three")
    self.assertEqual(self.goal("[ctx] " + s + " two " + f + "three"), "[ctx] two three")
    for tag in ('<file name="/home/user/a.py">', '<skill name="x" location="/home/user/SKILL.md">'):
      self.assertEqual(self.goal("look: " + tag + "SECRET, never closed"), "look:")

  def test_a_block_that_holds_the_closing_tag_of_the_other_kind(self):
    f, s = '<file name="/home/user/a.py">%s</file>\n', '<skill name="x" location="/home/user/SKILL.md">%s</skill>'
    self.assertEqual(self.goal(s % "a" + "\n\n" + f % "b </skill> SECRET" + "go"), "go")
    self.assertEqual(self.goal(s % "a" + f % "b </file> c </skill> SECRET" + "go"), "go")
    self.assertEqual(self.goal(f % "a" + s % "b </file> SECRET" + "\n\ngo"), "go")
    self.assertEqual(self.goal(s % 'see <file name="/x">' + "\n\ngo"), "go")

  def test_tags_without_an_absolute_path_are_the_users(self):
    for text in ('Why is <file name="a.py">x</file> in here', 'Why is <file>x</file> in here',
                 'Why is <skill name="/a" location="b/SKILL.md">x</skill> in here', "Why does </file> break"):
      self.assertEqual(self.goal(text), text)
    self.assertEqual(self.goal('Drop <file name="a">x</file> from <file name="/a">SECRET</file>\nnow'),
                     'Drop <file name="a">x</file> from now')

  def test_a_file_alone_leaves_the_prompt_before_it(self):
    self.session.user("Fix the parser")
    self.session.user('<file name="/home/user/a.py">SECRET</file>\n')
    self.assertEqual(self.digest(), "Goal (the user's latest prompt): Fix the parser")

  def test_a_first_prompt_behind_a_long_system_message_and_a_long_run(self):
    self.session.message("system", "s" * (estimator.HEAD_BYTES * 2))
    self.session.user("Fix the parser")
    self.session.message("toolResult", "r" * (estimator.TAIL_BYTES + 1000))
    self.session.says("Still at it.")
    self.assertEqual(self.digest(), "Goal (the user's latest prompt): Fix the parser\n"
                                    "Recent assistant notes:\n- Still at it.")

  def test_the_long_look_back_keeps_to_the_branch_and_is_bounded(self):
    first = self.session.user("Fix the parser")
    self.session.user("Something that was left", first)
    self.session.message("toolResult", "r" * (estimator.TAIL_BYTES + 1000), first)
    self.session.says("Still at it.")
    text = self.digest()
    self.assertIn("latest prompt): Fix the parser", text)
    self.assertNotIn("was left", text)
    with mock.patch.object(estimator_pi, "LONG_BYTES", estimator.TAIL_BYTES + 10):
      self.assertIsNone(self.digest())  # rather than a goal of which nothing is known

  def test_notes_since_the_last_grade(self):
    self.session.user("Fix the parser")
    self.session.says("Before.")
    self.session.says("After.")
    text = self.digest("grade", est_at=estimator._epoch(STAMP % 2))
    self.assertNotIn("Before.", text)
    self.assertIn("After.", text)

  def test_the_label_is_the_session_title(self):
    self.session.user("Fix the parser")
    self.assertIn("\nSession title: My session", self.digest(label="My session"))
    self.assertIn("\nSession title: The title", self.digest(label="My session", title="The title"))
    self.assertNotIn("Session title", self.digest())
    self.assertNotIn("My session", estimator.digest(rec(label="My session"), "plan"))  # Claude's as it was

  def test_the_size_is_capped(self):
    for i in range(20):
      self.session.user("p" * 150)
      self.session.says("n" * 5000)
    self.assertLessEqual(len(self.digest()), estimator.MAX_DIGEST)


class CallTest(PiCase):
  def setUp(self):
    super().setUp()
    os.environ.pop("SWD_ESTIMATOR_CMD")
    bindir, self.folders = os.path.join(self.tmp, "bin"), []
    os.makedirs(bindir)
    os.symlink(FAKE_PI, os.path.join(bindir, "pi"))
    p = mock.patch.dict(os.environ, {"PATH": bindir + os.pathsep + os.environ["PATH"]})
    p.start()
    self.addCleanup(p.stop)
    make = tempfile.mkdtemp

    def mkdtemp(*a, **kw):
      self.folders.append(make(*a, **kw))
      return self.folders[-1]
    p = mock.patch.object(tempfile, "mkdtemp", mkdtemp)
    p.start()
    self.addCleanup(p.stop)
    self.on()

  def answers(self, *messages):
    os.environ["FAKE_PI"] = json.dumps(messages)
    self.addCleanup(os.environ.pop, "FAKE_PI", None)

  def call(self, prompt="Goal: x", purpose="grade"):
    return estimator.call_model(prompt, purpose, source="pi")

  def fails(self):
    with self.assertRaises(estimator.CallError) as cm:
      self.call()
    self.assert_no_folder_left()
    return cm.exception

  def assert_no_folder_left(self):
    self.assertEqual([d for d in self.folders if os.path.exists(d)], [])

  def test_the_command_line(self):
    for purpose in ("plan", "grade", "final"):
      self.call("Goal: x", purpose)
      argv = self.calls()[-1]["argv"]
      self.assertEqual(argv, [
        "-p", "--mode", "json", "--model", "openrouter/deepseek/deepseek-v4.1-flash", "--thinking", "off",
        "--no-session", "--no-extensions", "--no-tools", "--no-mcp", "--no-skills", "--no-prompt-templates",
        "--no-themes", "--no-context-files", "--system-prompt", estimator.SYSTEM[purpose],
        "--append-system-prompt", "", "--", "Goal: x"])

  def test_a_prompt_is_never_a_file_a_command_or_a_flag(self):
    for prompt, want in (("@/etc/hosts", " @/etc/hosts"), ("/skill:x", " /skill:x"), ("--help", "--help")):
      self.assertEqual(estimator_pi.argv(prompt, "plan", "m")[-2:], ["--", want])

  def test_the_environment_and_the_folder(self):
    with mock.patch.dict(os.environ, {"TMUX": "x", "TMUX_PANE": "%7"}):
      self.call()
    c = self.calls()[0]
    self.assertEqual((c["marker"], c["offline"], c["tmux"], c["pane"], c["stdin"]), ("1", "1", None, None, ""))
    self.assertEqual([c["cwd"]], [os.path.realpath(d) for d in self.folders])
    self.assertEqual(c["files"], [])
    self.assert_no_folder_left()

  def test_the_folder_is_in_tmp_whatever_tmpdir_says(self):
    with mock.patch.dict(os.environ, {"TMPDIR": self.tmp}), mock.patch.object(tempfile, "tempdir", None):
      d = estimator_pi.workdir()
    self.addCleanup(os.rmdir, d)
    self.assertEqual((os.path.dirname(d), os.listdir(d)), ("/tmp", []))

  def test_without_a_folder_there_is_no_call(self):
    with mock.patch.object(tempfile, "mkdtemp", side_effect=OSError):
      self.assertEqual(self.fails().usd, 0.0)
    self.assertEqual(self.calls(), [])

  def test_the_model_setting(self):
    self.on(estimator_model_pi="local/qwen3:8b", estimator_model="sonnet")
    self.call()
    argv = self.calls()[-1]["argv"]
    self.assertEqual(argv[argv.index("--model") + 1], "local/qwen3:8b")

  def test_a_model_name_that_is_not_taken_makes_no_call(self):
    for value in ("--evil", "", "a b", "local/" + "x" * 64):
      self.on(estimator_model_pi=value)
      self.assertEqual(self.fails().usd, 0.0, value)
    self.assertEqual((self.calls(), self.folders), ([], []))

  def test_the_answer(self):
    text, usage, usd, ms = self.call()
    self.assertEqual(json.loads(text)["pct"], 42)
    self.assertEqual(usage, {"tokens_in": 900, "tokens_out": 80, "cache_read": 100, "cache_write": 5,
                             "model": "deepseek-v4.1-flash"})
    self.assertEqual(usd, 0.0002)
    self.assertIsInstance(ms, int)

  def test_retries_add_up_and_the_last_answer_counts(self):
    self.answers({"stopReason": "error", "text": "half", "usd": 0.0001}, {"text": "whole", "usd": 0.0002})
    text, usage, usd, _ = self.call()
    self.assertEqual((text, usage["tokens_in"], usage["tokens_out"]), ("whole", 1800, 160))
    self.assertAlmostEqual(usd, 0.0003)

  def test_a_retry_after_a_try_that_used_nothing_keeps_the_price(self):
    self.answers({"stopReason": "error", "text": "", "usd": 0, "tokens": 0}, {"text": "whole", "usd": 0.0002})
    self.assertEqual(self.call()[2], 0.0002)

  def test_a_failed_call_carries_its_cost(self):
    for stop in ("error", "aborted"):
      self.answers({"text": "half", "usd": 0.0001}, {"stopReason": stop, "text": "half", "usd": 0.0002})
      e = self.fails()
      self.assertAlmostEqual(e.usd, 0.0003)
      self.assertEqual((e.usage["tokens_in"], e.usage["model"]), (1800, "deepseek-v4.1-flash"))
    self.answers({"text": " ", "usd": 0.0002})
    self.assertEqual(self.fails().usd, 0.0002)

  def test_no_price_is_an_unknown_cost(self):
    self.answers({"text": "whole", "usd": 0})
    self.assertIsNone(self.call()[2])
    self.answers({"text": "a", "usd": 0}, {"text": "whole", "usd": 0.0002})
    self.assertIsNone(self.call()[2])

  def test_a_known_part_above_the_floor_is_charged(self):
    self.answers({"text": "a", "usd": 0.004}, {"text": "whole", "usd": 0})
    self.assertEqual(self.call()[2], 0.004)
    self.answers({"text": "a", "usd": 0.004}, {"stopReason": "error", "text": "", "usd": 0})
    self.assertEqual(self.fails().usd, 0.004)
    self.answers({"text": "a", "usd": 0.0002}, {"text": "whole", "usd": 0})
    self.assertIsNone(self.call()[2])  # the floor is more

  def test_errors_that_used_nothing_cost_nothing(self):
    none = {"stopReason": "error", "text": "", "usd": 0, "tokens": 0}
    for answers in ([none], [none] * 4):
      self.answers(*answers)
      self.assertEqual(self.fails().usd, 0.0)
      with mock.patch.dict(os.environ, {"FAKE_EXIT": "1"}):
        self.assertEqual(self.fails().usd, 0.0)
    for other in (dict(none, stopReason="aborted"), dict(none, stopReason="stop"), dict(none, tokens=1)):
      self.answers(none, other)
      self.assertIsNone(self.fails().usd, other)

  def test_a_killed_pi_has_an_unknown_cost(self):
    none = {"stopReason": "error", "text": "", "usd": 0, "tokens": 0}
    self.answers(none)
    for env in ({"FAKE_KILL": "1"}, {"FAKE_KILL": "1", "FAKE_RAW": ""},
                {"FAKE_EXIT": "143"}, {"FAKE_EXIT": "129", "FAKE_RAW": ""}):  # pi's own on SIGTERM, SIGHUP
      with mock.patch.dict(os.environ, env):
        self.assertIsNone(self.fails().usd, env)
    self.answers({"text": "whole", "usd": 0.0002})
    with mock.patch.dict(os.environ, {"FAKE_KILL": "1"}):
      self.assertEqual(self.fails().usd, 0.0002)

  def test_an_answer_that_broke_off_has_an_unknown_cost(self):
    raw = json.dumps({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "x"}})
    with mock.patch.dict(os.environ, {"FAKE_RAW": raw, "FAKE_EXIT": "1"}):
      self.assertIsNone(self.fails().usd)
    half = {"stopReason": "error", "text": "half", "usd": 0, "tokens": 0}  # pi knows no tokens then
    self.answers({"stopReason": "error", "text": "", "usd": 0, "tokens": 0}, half)
    self.assertIsNone(self.fails().usd)
    self.answers(half, {"text": "whole", "usd": 0.0002})
    self.assertIsNone(self.call()[2])

  def test_garbage(self):
    for raw in ("", "not json", "[1]\nnull\n", '{"type":"session"}\n',
                '{"type":"message_end"}\n{"type":"message_end","message":5}\n{"message_end":',
                '{"type":"message_end","message":{"role":"user","content":"x"}}\n'):
      with mock.patch.dict(os.environ, {"FAKE_RAW": raw}):
        e = self.fails()
        self.assertEqual((e.usage, e.usd), ({}, 0.0), raw)
    for message in ({}, {"content": 5, "usage": 5, "model": 5},
                    {"usage": {"input": "x", "output": -1, "cacheRead": 1e999, "cost": 5}}):
      raw = json.dumps({"type": "message_end", "message": dict(message, role="assistant")})
      with mock.patch.dict(os.environ, {"FAKE_RAW": raw}):
        self.assertIsNone(self.fails().usd, raw)

  def test_line_separators_in_a_reply_do_not_split_it(self):
    self.assertEqual(estimator_pi.reply('{"type":"message_end","message":{"role":"assistant","content":'
                                        '[{"type":"text","text":"a\u2028b"}]}}\r\n')[0], "a\u2028b")

  def test_a_bad_exit_fails_and_keeps_the_cost(self):
    with mock.patch.dict(os.environ, {"FAKE_EXIT": "1"}):
      self.assertEqual(self.fails().usd, 0.0002)

  def test_a_timeout_ends_the_call_and_takes_the_folder(self):
    with mock.patch.dict(os.environ, {"FAKE_SLEEP": "30"}), mock.patch.object(estimator, "TIMEOUT", 1):
      e = self.fails()
    self.assertIn("timed out", str(e))
    self.assertEqual(e.usd, float(estimator.MAX_BUDGET))

  def test_without_pi(self):
    with mock.patch.dict(os.environ, {"PATH": self.tmp}):
      self.assertEqual(self.fails().usd, 0.0)

  def test_the_fake_command_stands_in_for_pi_as_well(self):
    with mock.patch.dict(os.environ, {"SWD_ESTIMATOR_CMD": FAKE}):
      self.assertEqual(json.loads(self.call("Goal: x", "final")[0])["pct"], 42)
    self.assertEqual((self.calls()[0]["argv"], self.calls()[0]["prompt"]), (["final"], "Goal: x"))
    self.assert_no_folder_left()

  def test_model_names_as_the_extension_has_them(self):
    for model, want in (("deepseek/deepseek-v4.1-flash", "deepseek-v4.1-flash"), ("a/b/c", "c"), ("m", "m"),
                        ("anthropic/claude-Haiku-4-5", "haiku")):
      self.assertEqual(estimator_pi.model_name(model), want)

  # ---- a whole checkpoint

  def rows(self):
    with open(os.path.join(ledger.ledger_dir(), ledger.day_of(NOW) + ".json")) as f:
      return json.load(f)["calls"]

  def test_a_plan_a_grade_and_the_final(self):
    self.session.user("Fix the parser")
    store.save(self.rec())
    self.assertEqual(estimator.run(SID, "plan", NOW), "ok")
    r = store.load(SID)
    self.assertEqual([m["label"] for m in r["milestones"]], ["read", "write", "check"])
    self.assertEqual((r["next"], r["short_title"]), ("write the tests", "parser"))
    self.assertEqual(estimator.run(SID, "grade", NOW + 130), "ok")
    self.assertEqual(store.load(SID)["estimate"], 40)
    store.update(SID, lambda r: dict(r, state="done"))
    self.assertEqual(estimator.run(SID, "final", NOW + 140), "ok")
    rows = self.rows()
    self.assertEqual([(c["source"], c["model"], c["purpose"], c["usd"], c["ok"]) for c in rows],
                     [("pi", "deepseek-v4.1-flash", p, 0.0002, True) for p in ("plan", "grade", "grade")])

  def tries(self, **env):
    self.session.user("Fix the parser")
    store.save(self.rec())
    with mock.patch.dict(os.environ, env):
      return [estimator.run(SID, "plan", NOW + 30 * i) for i in range(4)]

  def test_three_failures_end_it_and_are_booked_by_name(self):
    self.assertEqual(self.tries(FAKE_RAW="", FAKE_KILL="1"), ["failed"] * 3 + ["skipped"])
    self.assertEqual([(c["source"], c["model"], c["usd"], c["ok"]) for c in self.rows()],
                     [("pi", "deepseek-v4.1-flash", estimator.COST_FLOOR, False)] * 3)

  def test_failures_without_an_answer_leave_the_cap_to_claude(self):
    self.on(estimator_cap=0.001)
    self.assertEqual(self.tries(FAKE_RAW="", FAKE_EXIT="1"), ["failed"] * 3 + ["skipped"])  # no key
    self.assertEqual([(c["usd"], c["ok"]) for c in self.rows()], [(0, False)] * 3)
    self.assertEqual(estimator.due(rec(), NOW), "plan")

  def test_a_model_name_that_is_not_taken_is_a_failed_try_and_not_booked(self):
    self.on(estimator_model_pi="--evil")
    self.assertEqual(self.tries(), ["failed"] * 3 + ["skipped"])
    self.assertEqual(self.calls(), [])
    self.assertFalse(os.path.exists(os.path.join(ledger.ledger_dir(), ledger.day_of(NOW) + ".json")))
    self.assertEqual(store.load(SID)["est"]["fails"], 3)

  def test_one_cap_for_both(self):
    self.session.user("Fix the parser")
    due = [estimator.due(r, NOW) for r in (self.rec(), rec())]
    self.assertEqual(due, ["plan", "plan"])
    for cap, source in ((0.01, "pi"), (0.02, "claude")):
      self.on(estimator_cap=cap)
      ledger.note_estimate(model="m", usd=0.01, source=source, now=NOW)
      self.assertEqual([estimator.due(r, NOW) for r in (self.rec(), rec())], [None, None], source)

  def test_stats_show_both(self):
    for source, model in (("pi", "deepseek-v4.1-flash"), ("claude", "claude-haiku-4-5")):
      ledger.note_estimate(model=model, usd=0.001, source=source, now=NOW, latency_ms=900, ok=True)
    text = "\n".join(re.sub(r"\x1b\[[0-9;]*m", "", ln) for ln in stats.render(ledger.summary(now=NOW), 80, "plain"))
    self.assertIn("DeepSeek Flash", text)
    self.assertIn("Haiku", text)


class DueTest(PiCase):
  def test_the_rules_are_claudes(self):
    self.on()
    self.assertEqual(estimator.due(self.rec(), NOW), "plan")
    self.assertEqual(estimator.due_final(self.rec(planned, state="done"), NOW), "final")
    for kw in ({"headless": True}, {"parent": "p"}, {"pane": None}, {"transcript": None}, {"state": "idle"}):
      self.assertIsNone(estimator.due(self.rec(**kw), NOW), kw)


class TriggerTest(PiCase):
  """`swd emit` asks; the child is not started here, except in the last test."""

  def setUp(self):
    super().setUp()
    for k in ("TMUX", "TMUX_PANE", "SWD_TMUX_SOCKET", "SWD_ESTIMATOR"):
      os.environ.pop(k, None)
    self.session.user("Fix the parser")
    self.path = self.session.write()

  def emit(self, event, ago=0, **kw):
    e = dict({"id": "p1", "event": event, "ts": time.time() - ago, "source": "pi", "pane": "%1"}, **kw)
    e = {k: v for k, v in e.items() if v is not None}
    argv = []
    for k, v in e.items():
      argv += ["--" + k] if v is True else ["--" + k, str(v)]
    self.assertEqual(emit.run(argv, publish=lambda records: None), 0)

  def run_of(self, *events, **kw):
    """The spawns of a run that is old enough for a plan."""
    with mock.patch.object(estimator, "spawn") as spawn:
      self.emit("spawn", 100, transcript=self.path, **kw)
      self.emit("prompt", 90, transcript=self.path, **kw)
      for i, name in enumerate(events):
        self.emit(name, 80 - i, **dict(kw, **({"tool": "bash", "tool_id": "t"} if "tool" in name else {})))
    return [c[0] for c in spawn.call_args_list]

  def test_transcript_is_a_string_field(self):
    self.emit("spawn", transcript=self.path)
    self.assertEqual(store.load("p1")["transcript"], self.path)
    with mock.patch("sys.stderr"):
      self.assertEqual(emit.run(["-"], io.StringIO('{"id":"a","event":"spawn","transcript":5}')), 2)

  def test_a_tool_end_asks_for_a_plan(self):
    self.on()
    self.assertEqual(self.run_of("tool_start"), [])
    self.assertEqual(self.run_of("tool_start", "tool_end"), [("p1", "plan")])

  def test_a_done_asks_for_the_final_grade(self):
    self.on()
    self.run_of("tool_start")
    store.update("p1", lambda r: dict(r, milestones=[{"label": x, "done": False} for x in "abc"],
                                      est={"run": r["run_since"]}))
    with mock.patch.object(estimator, "spawn") as spawn:
      self.emit("done")
      self.assertEqual([c[0] for c in spawn.call_args_list], [("p1", "final")])
      os.unlink(estimator._spawn_path("p1"))
      self.emit("done", 50)  # stale: nothing is stored
      self.assertEqual(spawn.call_count, 1)

  def test_who_is_never_asked_about(self):
    self.on()
    for kw in ({"source": None}, {"source": "codex"}, {"headless": True}, {"pane": None}, {"parent": "x"}):
      store.delete("p1")
      self.assertEqual(self.run_of("tool_start", "tool_end", **kw), [], kw)

  def test_off_asks_nothing_and_reads_the_settings_once(self):
    with mock.patch.object(estimator, "maybe_spawn") as ask, mock.patch.object(config, "load", wraps=config.load) as load:
      self.run_of("tool_start")
      self.assertEqual(load.call_count, 0)
      self.emit("tool_end", tool="bash", tool_id="t")
      self.assertEqual(load.call_count, 1)
      self.emit("done")
      self.assertEqual(load.call_count, 2)
    ask.assert_not_called()

  def test_off_does_not_import_the_estimator(self):
    code = ("import sys\nsys.path.insert(0, %r)\nfrom swarmdeck import emit\n"
            "for e in ('prompt', 'tool_end', 'done'):\n"
            "  emit.run(['--id', 'q', '--event', e, '--source', 'pi', '--pane', '%%1'])\n"
            "print(any('estimator' in m for m in sys.modules))" % SRC)
    p = subprocess.run([sys.executable, "-S", "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True, timeout=30)
    self.assertEqual((p.returncode, p.stdout.strip()), (0, "False"), p.stderr)

  def test_a_claude_record_does_not_load_the_pi_module(self):
    code = ("import sys\nsys.path.insert(0, %r)\nfrom swarmdeck import estimator\n"
            "estimator.scan(%r, None, 'claude')\n"
            "print('swarmdeck.estimator_pi' in sys.modules)" % (SRC, self.path))
    p = subprocess.run([sys.executable, "-S", "-c", code], stdout=subprocess.PIPE, universal_newlines=True, timeout=30)
    self.assertEqual(p.stdout.strip(), "False")

  def test_it_never_fails_the_emit(self):
    self.on()
    with mock.patch.object(estimator, "maybe_spawn", side_effect=RuntimeError):
      self.run_of("tool_start", "tool_end", "done")

  def test_the_child_plans_the_run(self):
    self.on()
    ctx = warnings.catch_warnings()
    ctx.__enter__()
    self.addCleanup(ctx.__exit__, None, None, None)
    warnings.simplefilter("ignore", ResourceWarning)  # the detached child is not waited for
    self.emit("prompt", 90, transcript=self.path)
    self.emit("tool_end", 1, tool="bash", tool_id="t")
    end = time.time() + 15
    while time.time() < end and not store.load("p1").get("milestones"):
      time.sleep(0.05)
    self.assertTrue(store.load("p1").get("milestones"))
    self.assertEqual(self.calls()[0]["argv"], ["plan"])
    while time.time() < end and estimator.in_flight("p1"):
      time.sleep(0.05)


if __name__ == "__main__":
  unittest.main()
