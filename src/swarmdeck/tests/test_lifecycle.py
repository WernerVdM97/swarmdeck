"""Reset, stop and remove from the dashboard, with the made-up harness of test_harness."""
import io
import contextlib
import json
import os
import sys
import textwrap
import time
import unittest
from unittest import mock

from swarmdeck import cli, config, emit, gitinfo, harness, rollup, shown, state, stopper, store, tmuxio
from swarmdeck.ui import app, glyphs

from .test_app import MARK, Env, Pty, rec
from .test_harness import Fake, bg, session
from .tmuxharness import wait_for

DEAD = 2 ** 22 + 12345


class LifeBase(Env):
  def setUp(self):
    super().setUp()
    self.fake = Fake()
    # the stop runs in this process, where the fake is; LoopTest has the real one
    for p in (mock.patch.dict(harness.ADAPTERS, {"fake": self.fake}),
              mock.patch.object(stopper, "start", lambda r: r), mock.patch.object(stopper, "result", stopper.stop)):
      p.start()
      self.addCleanup(p.stop)

  def dash(self, *records, **kw):
    self.save(records)
    d = app.Dash(kw.get("mode", "popup"), tier="plain")
    d.refresh(force=True)
    d.view(62, 23)
    return d

  def press(self, d, *keys):
    for k in keys:
      action = d.apply(("key", k), 62)
      if action:
        d.lifecycle.act(action)
      d.view(62, 23)

  def settle(self, d):
    """Wait for the threads and take what they found."""
    end = time.monotonic() + 10
    while time.monotonic() < end:
      for t in (d.lifecycle.stopping, d.lifecycle.listing):
        while t and not t.done and time.monotonic() < end:
          time.sleep(0.01)
      d.lifecycle.poll()
      if not d.lifecycle.stopping and not d.lifecycle.listing:
        d.view(62, 23)
        return
    self.fail("the threads did not finish")

  def text(self, d):
    return "\n".join(d.view(62, 23).grid.rows())

  def ids(self):
    return {r["id"] for r in store.load_all() if r["state"] != "gone"}


# ---------- reset ----------

class ResetTest(LifeBase):
  def stale(self):
    return [rec("p", "running", pid=os.getpid()), rec("k", "running", parent="p"), rec("d", "done", parent="p"),
            rec("e", "done", parent="p"), rec("x", "idle", pid=DEAD), bg("b", pid=None, bg="h-b")]

  def test_yes_clears_what_the_question_counted(self):
    d = self.dash(*self.stale())
    self.press(d, "r")
    text = self.text(d)
    for part in ("Clear 4 stale rows?", "2 finished subagents", "1 ended agent", "1 agent without a process",
                 "No agent is stopped."):
      self.assertIn(part, text)
    self.assertEqual(len(self.ids()), 6)
    with mock.patch.object(emit, "publish") as pub:
      self.press(d, "y")
    self.assertEqual(self.ids(), {"p", "k"})
    self.assertEqual([r["id"] for r in pub.call_args[0][0]], ["k", "p"])
    self.assertIn("cleared 4 rows", self.text(d))
    self.assertEqual(self.fake.asked, [])

  def test_no_leaves_every_record_as_it_was(self):
    d = self.dash(*self.stale())
    before = store.load_all()
    for key in ("n", "esc", "enter", "r"):
      self.press(d, "r")
      self.assertIsNotNone(d.state.confirm)
      self.press(d, key)
      self.assertIsNone(d.state.confirm, key)
      self.assertEqual(store.load_all(), before)

  def test_with_nothing_to_clear_it_says_so_and_asks_nothing(self):
    d = self.dash(rec("p", "running", pid=os.getpid()))
    self.press(d, "r")
    self.assertIsNone(d.state.confirm)
    self.assertIn("nothing to reset", self.text(d))
    self.press(d, "j")
    self.assertNotIn("nothing to reset", self.text(d))

  def test_one_that_came_back_meanwhile_is_kept(self):
    d = self.dash(rec("x", "idle", pid=DEAD), rec("z", "idle", pid=DEAD))
    self.press(d, "r")
    store.save(rec("x", "running", pid=os.getpid()))
    self.press(d, "y")
    self.assertEqual(self.ids(), {"x"})
    self.assertIn("cleared 1 row", self.text(d))

  def test_a_silent_tmux_is_named(self):
    d = self.dash(rec("x", "idle", pid=DEAD), rec("y", "idle", pid=os.getpid()))
    with mock.patch.dict(os.environ, {"SWD_TMUX_SOCKET": "swdtest-absent-%d" % os.getpid()}):
      self.press(d, "r")
      self.assertIn("panes not checked", self.text(d))
      self.press(d, "y")
      self.assertEqual(self.ids(), {"y"})
      self.press(d, "r")
    self.assertIn("tmux did not answer", self.text(d))

  def test_only_rows_the_dashboard_shows(self):
    d = self.dash(rec("x", "idle", pid=DEAD))
    self.save([rec("late", "idle", pid=DEAD)])
    self.press(d, "r", "y")
    self.assertEqual(self.ids(), {"late"})


# ---------- stop ----------

class StopTest(LifeBase):
  def test_yes_stops_it_and_ends_the_record_and_its_subagents(self):
    d = self.dash(bg("a", "running", pid=DEAD), rec("s", "running", parent="a"), rec("o", "idle"))
    d.state = d.state._replace(selected="a")
    self.press(d, "s")
    text = self.text(d)
    for part in ("Stop title a?", "still working", "A fake never forgets."):
      self.assertIn(part, text)
    self.assertEqual(self.fake.asked, [])
    self.press(d, "y")
    self.assertIn("stopping title a", self.text(d))
    self.settle(d)
    self.assertIn(("stop", "h-a"), self.fake.asked)
    self.assertEqual(self.ids(), {"o"})
    self.assertEqual(store.load("a")["state"], "gone")  # a late hook cannot bring it back
    self.assertIn("stopped title a", self.text(d))

  def test_subagents_at_work_are_named(self):
    for n, text in ((1, "1 subagent is still working"), (2, "2 subagents are still working")):
      d = self.dash(bg("a", "done", pid=DEAD), rec("d", "done", parent="a"),
                    *[rec("s%d" % i, "running", parent="a") for i in range(n)])
      self.press(d, "s")
      shown_ = " ".join(self.text(d).split())
      self.assertIn(text, shown_)
      self.assertNotIn("It is still working", shown_)
      self.press(d, "n")

  def test_a_stop_that_cannot_start(self):
    d = self.dash(bg("a", pid=DEAD))
    with mock.patch.object(stopper, "start", side_effect=OSError("no swd")):
      self.press(d, "s", "y")
    self.assertIsNone(d.lifecycle.stopping)
    self.assertIn("could not stop it", self.text(d))

  def test_no_stops_nothing(self):
    d = self.dash(bg("a", pid=DEAD))
    for key in ("n", "esc", "s"):
      self.press(d, "s", key)
    self.assertIsNone(d.lifecycle.stopping)
    self.assertEqual((self.fake.asked, self.ids()), ([], {"a"}))

  def test_a_refusal_keeps_the_record_and_says_why(self):
    self.fake.result = (False, "no such session")
    d = self.dash(bg("a", pid=DEAD))
    self.press(d, "s", "y")
    self.settle(d)
    self.assertEqual(self.ids(), {"a"})
    self.assertIn("not stopped: no such session", self.text(d))

  def test_a_stop_that_raises_is_a_refusal(self):
    d = self.dash(bg("a", pid=DEAD))
    with mock.patch.object(self.fake, "stop", side_effect=RuntimeError("boom")):
      self.press(d, "s", "y")
      self.settle(d)
    self.assertEqual(self.ids(), {"a"})
    self.assertIn("could not stop it", self.text(d))

  def test_a_process_that_lives_on_keeps_its_record(self):
    d = self.dash(bg("a"))  # this test's own process
    with mock.patch.object(stopper, "END_WAIT", 0.1):
      self.press(d, "s", "y")
      self.settle(d)
    self.assertEqual(self.ids(), {"a"})
    self.assertIn("title a is still shutting down", self.text(d))

  def test_unless_its_harness_lists_it_as_exited(self):
    self.fake.listed = [session("a")]
    d = self.dash(bg("a"))
    with mock.patch.object(stopper, "END_WAIT", 0.1):
      self.press(d, "s", "y")
      self.settle(d)
    self.assertEqual((self.ids(), [r["id"] for r in d.exited]), (set(), ["a"]))

  def test_what_cannot_be_stopped_is_explained(self):
    self.fake.listed = [session("z")]
    d = self.dash(rec("p"), bg("q", source="pi"))
    self.settle(d)
    for i, why in (("p", "only a background session can be stopped"), ("q", "only a background session"),
                   ("z", "already exited")):
      d.state = d.state._replace(selected=i)
      self.press(d, "s")
      self.assertIsNone(d.state.confirm)
      self.assertIn(why, self.text(d))

  def test_the_loop_stays_free_while_it_stops(self):
    d = self.dash(bg("a", pid=DEAD), bg("b", pid=DEAD))
    with mock.patch.object(self.fake, "stop", side_effect=lambda r: time.sleep(0.5) or (True, "")):
      t = time.monotonic()
      self.press(d, "s", "y")
      self.assertLess(time.monotonic() - t, 0.4)
      self.press(d, "s")
      self.assertIn("still stopping another one", self.text(d))
      self.settle(d)


# ---------- remove ----------

class HideTest(LifeBase):
  def event(self, id, name, **kw):
    ev = dict({"id": id, "event": name, "ts": time.time() + 1}, **kw)
    self.assertEqual(emit.apply(ev), "applied")

  def test_it_goes_at_once_and_only_from_view(self):
    d = self.dash(bg("a"), rec("s", "done", parent="a"), bg("b"))
    self.press(d, "x")
    self.assertIsNone(d.state.confirm)
    self.assertEqual([r["id"] for r in d.records], ["b"])
    self.assertEqual(self.ids(), {"a", "b", "s"})
    self.assertIn("removed title a until it is active again", self.text(d))
    self.assertEqual(self.fake.asked, [])

  def test_every_surface_leaves_it_out(self):
    self.save([bg("a", "waiting"), bg("b")])
    shown.hide(store.load("a"))
    emit.publish(store.load_all())
    with open(rollup.path()) as f:
      self.assertEqual(f.read(), "idle\n-1\n")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
      cli.cmd_ls(["--json"])
    data = json.loads(out.getvalue())
    self.assertEqual(([a["id"] for a in data["agents"]], data["rollup"]["total"]), (["b"], 1))

  def test_the_mark_outlives_the_dashboard_and_the_record(self):
    self.fake.listed = [session("a")]
    d = self.dash(bg("a"))
    self.press(d, "x")
    emit.apply({"id": "a", "event": "end", "ts": time.time() + 1})
    store.delete("a")
    d = self.dash()
    self.settle(d)
    self.assertEqual((d.records, d.exited), ([], []))

  def test_it_comes_back_when_it_works_or_asks(self):
    for name, kw in (("prompt", {}), ("tool_start", {"tool": "Bash", "tool_id": "t"}), ("wait", {}), ("error", {}),
                     ("spawn", {})):
      self.save([bg("a")])
      shown.hide(store.load("a"))
      self.assertEqual(shown.visible(store.load_all()), [])
      self.event("a", name, **kw)
      self.assertEqual([r["id"] for r in shown.visible(store.load_all())], ["a"], name)

  def test_looking_at_it_or_compacting_is_no_activity(self):
    self.save([bg("a", "done")])
    shown.hide(store.load("a"))
    self.event("a", "seen")
    self.event("a", "compact")
    self.assertEqual(shown.visible(store.load_all()), [])

  def test_one_removed_at_work_stays_away_until_its_next_run_or_a_question(self):
    self.save([bg("a", "idle", age=90)])
    self.event("a", "prompt", ts=time.time() - 60)
    shown.hide(store.load("a"))
    for name in ("tool_start", "tool_end", "done"):
      self.event("a", name, tool="Bash", tool_id="t")
    self.assertEqual(shown.visible(store.load_all()), [])
    self.event("a", "prompt")
    self.assertEqual(len(shown.visible(store.load_all())), 1)

  def test_a_subagent_that_asks_brings_its_session_back(self):
    self.save([bg("a", "running", age=90), rec("s", "running", parent="a", age=90)])
    shown.hide(store.load("a"))
    self.event("s", "tool_start", tool="Bash", tool_id="t")
    self.assertEqual(shown.visible(store.load_all()), [])
    self.event("s", "wait")
    self.assertEqual([r["id"] for r in shown.visible(store.load_all())], ["a", "s"])
    shown.prune(store.load_all())
    self.assertEqual(shown._marks(), {})

  def test_it_stays_back_once_the_question_is_answered(self):
    self.save([bg("a", "running", age=90), rec("s", "running", parent="a", age=90)])
    shown.hide(store.load("a"))
    for name in ("wait", "tool_end"):  # no tick and no dashboard in between
      self.event("s", name, tool="Bash", tool_id="t")
      emit.publish(store.load_all())
      self.assertEqual([r["id"] for r in shown.visible(store.load_all())], ["a", "s"], name)

  def test_a_hidden_session_rings_only_when_it_needs_you(self):
    found = mock.Mock(marker={"at": 1})
    run, now = bg("a", "running", age=90), time.time()
    shown.hide(run)
    with mock.patch.object(emit, "_in_tmux", return_value=True), \
         mock.patch.object(tmuxio, "local_records", lambda recs: recs), \
         mock.patch.object(emit.alert, "decide", return_value=found):
      for event, rings in (("done", 0), ("wait", 1)):
        box = {}
        emit._stage(run, state.apply_event(run, {"id": "a", "event": event, "ts": now + 1})[1], box)
        self.assertEqual(len(box.get("alerts", ())), rings, event)

  def test_the_mark_falls_so_that_it_shows_again_once_it_exits(self):
    self.fake.listed = [session("a")]
    self.save([bg("a")])
    shown.hide(store.load("a"))
    self.event("a", "prompt")
    cli._tick_work()
    self.assertEqual(shown._marks(), {})
    store.delete("a")
    d = self.dash()
    self.settle(d)
    self.assertEqual([r["id"] for r in d.exited], ["a"])

  def test_a_session_in_a_pane_is_not_removed(self):
    d = self.dash(rec("p"))
    self.press(d, "x")
    self.assertEqual([r["id"] for r in d.records], ["p"])
    self.assertIn("only a background session can be removed", self.text(d))

  def test_a_state_folder_that_cannot_be_written(self):
    d = self.dash(bg("a"))
    with mock.patch.object(shown, "hide", side_effect=OSError("read-only")):
      self.press(d, "x")
    self.assertEqual([r["id"] for r in d.records], ["a"])
    self.assertIn("could not save", self.text(d))

  def test_junk_in_the_file_hides_nothing(self):
    self.save([bg("a")])
    for junk in ("[]", "{", '{"fake:h-a": "x"}', '{"fake:h-a": null}'):
      with open(shown.hidden_path(), "w") as f:
        f.write(junk)
      self.assertEqual(len(shown.visible(store.load_all())), 1, junk)
    shown.hide(store.load("a"))
    self.assertEqual(shown.visible(store.load_all()), [])
    self.assertEqual(os.stat(shown.hidden_path()).st_mode & 0o777, 0o600)

  def test_the_oldest_marks_go_first(self):
    with mock.patch.object(shown, "MAX_HIDDEN", 3):
      for i in range(5):
        shown.hide({"source": "fake", "bg": str(i)}, now=100.0 + i)
    self.assertEqual(sorted(shown._marks()), ["fake:2", "fake:3", "fake:4"])


# ---------- exited sessions ----------

class ExitedTest(LifeBase):
  def test_they_are_listed_last_and_never_counted(self):
    self.fake.listed = [session("old", since=100.0), session("new", since=900.0), session("on", alive=True),
                        session("a")]
    d = self.dash(bg("a"), rec("hl", headless=True, pane=None))
    self.settle(d)
    ctx = d.view(62, 23).ctx
    self.assertEqual([a.id for a in ctx.order], ["a", "hl", "new", "old"])
    self.assertEqual(ctx.rollups["total"], 1)
    rows = d.view(62, 23).grid.rows()
    self.assertTrue(any(r.strip().startswith("exited") for r in rows))
    self.assertTrue(any("title new" in r for r in rows))

  def test_a_long_list_costs_the_dashboard_no_git_call(self):
    repo = os.path.join(self.tmp, "somerepo")
    os.makedirs(os.path.join(repo, ".git"))
    with open(os.path.join(repo, ".git", "HEAD"), "w") as f:
      f.write("ref: refs/heads/topic\n")
    self.fake.listed = [session("s%d" % i, since=float(i))._replace(cwd=repo) for i in range(200)]
    d = self.dash(bg("a", cwd="/live"))
    with mock.patch.object(gitinfo, "facts", return_value=gitinfo._blank()) as facts, \
         mock.patch.object(gitinfo.subprocess, "run") as run:
      self.settle(d)
      d.refresh(force=True)
    self.assertEqual({c[0][0] for c in facts.call_args_list}, {"/live"})
    self.assertFalse(run.called)
    self.assertEqual(len(d.exited), 200)
    text = self.text(d)
    self.assertIn("somerepo", text)
    self.assertIn("topic", text)

  def test_its_jira_key_links_until_a_question_waits(self):
    repo, page = os.path.join(self.tmp, "somerepo"), "https://example.invalid/browse/AB-12"
    os.makedirs(os.path.join(repo, ".git"))
    with open(os.path.join(repo, ".git", "HEAD"), "w") as f:
      f.write("ref: refs/heads/feature/AB-12-prices\n")
    config.set("jira_base", "https://example.invalid/browse/")
    self.fake.listed = [session("z")._replace(cwd=repo)]
    for mode, w in (("popup", 62), ("cli", 120)):
      with self.subTest(mode):
        d = self.dash(rec("x", pid=DEAD), mode=mode)
        self.settle(d)
        d.state = app.State("z", mode == "popup")

        def links():
          view = d.view(w, 23)
          fr = app.frame_of(view.ctx, d.layout_mode(w), w, 23)
          return {(c.link, app.click_event(fr, x, y, view.grid)) for y in range(23)
                  for x, c in enumerate(view.grid.row(y)) if c.link}
        self.assertEqual(links(), {(page, ("url", page))})
        d.lifecycle.act(d.apply(("key", "r"), w))
        self.assertIsNotNone(d.state.confirm)
        self.assertEqual(links(), set())
        self.assertIn("AB-12", "\n".join(d.view(w, 23).grid.rows()))
        d.apply(("key", "n"), w)
        self.assertEqual(links(), {(page, ("url", page))})

  def test_it_can_be_removed_and_opened_but_not_stopped(self):
    self.fake.listed = [session("z")]
    d = self.dash()
    self.settle(d)
    self.assertEqual(d.state.selected, "z")
    self.assertEqual(d.apply(("key", "enter"), 62), ("jump", "z"))
    app.jump(d.rec("z"))
    self.assertEqual(self.fake.asked[-1], ("attach", "h-z", False))
    self.press(d, "space")
    self.assertIn("exited", self.text(d))
    self.press(d, "space", "x")
    self.assertEqual(d.exited, [])
    self.assertIn("no agents", self.text(d))

  def test_it_moves_to_the_agents_when_it_runs_again(self):
    self.fake.listed = [session("z")]
    d = self.dash()
    self.settle(d)
    self.save([bg("z", "running")])
    d.refresh(force=True)
    self.assertEqual(([r["id"] for r in d.records], d.exited), (["z"], []))

  def test_the_harness_is_asked_again_when_one_has_gone(self):
    d = self.dash(bg("a"))
    self.settle(d)
    asked = lambda: self.fake.asked.count("sessions")
    self.assertEqual(asked(), 1)
    d.lifecycle.poll()
    self.assertIsNone(d.lifecycle.listing)
    store.delete("a")
    self.fake.listed = [session("a")]
    d.refresh(force=True)
    self.settle(d)
    self.assertEqual((asked(), [r["id"] for r in d.exited]), (2, ["a"]))

  def test_a_harness_that_cannot_say_keeps_the_last_list(self):
    self.fake.listed = [session("z")]
    d = self.dash()
    self.settle(d)
    with mock.patch.object(harness, "exited", side_effect=RuntimeError):
      d.lifecycle.looks = [0.0]
      self.settle(d)
    self.assertEqual([r["id"] for r in d.exited], ["z"])


# ---------- the real loop ----------

CHILD = textwrap.dedent("""
  import os, sys, time
  from swarmdeck import harness, reap, stopper
  from swarmdeck.ui import app
  LOG = os.environ["FAKE_LOG"]
  class Fake(harness.Harness):
    source, stop_note = "fake", "A fake never forgets."
    def sessions(self):
      return [harness.Session("gone", "h-gone", False, "title gone", None, 1.0, {})]
    def can_stop(self, rec):
      return True
    def stop(self, rec):
      time.sleep(float(os.environ.get("SLOW_STOP", 0)))
      with open(LOG, "a") as f:
        f.write("stop " + rec["bg"] + "\\n")
      return True, ""
  harness.ADAPTERS.clear()
  harness.ADAPTERS["fake"] = Fake()
  if sys.argv[1:] == ["stop"]:
    sys.exit(stopper.run())
  stopper.command = lambda: [sys.executable, "-c", os.environ["CHILD"], "stop"]
  facts = reap.facts
  def slow():
    with open(LOG, "a") as f:
      f.write("scan\\n")
    time.sleep(0.6)
    return facts()
  if os.environ.get("SLOW_SCAN"):
    reap.facts = slow
  sys.exit(app.run("popup", tier="nerd"))
""")


class LoopTest(Env):
  def start(self, *records, **kw):
    self.log = os.path.join(self.tmp, "log")
    self.save(records)
    p = Pty(self, [], kw.get("size", (62, 23)),
            dict({"SWD_STATE_DIR": os.environ["SWD_STATE_DIR"], "SWD_CONFIG": os.environ["SWD_CONFIG"],
                  "FAKE_LOG": self.log, "CHILD": CHILD}, **kw.get("env", {})),
            cmd=[sys.executable, "-c", CHILD])
    p.wait_for(lambda s: s.find(MARK), what="first paint")
    return p

  def tap(self, p, needle):
    y = p.screen.find(needle)[0]
    x = p.screen.line(y).index(needle)
    p.send("\x1b[<0;%d;%dM" % (x + 1, y + 1))

  def logged(self):
    if not os.path.exists(self.log):
      return []
    with open(self.log) as f:
      return f.read().splitlines()

  def test_stop_by_tap_no_then_yes(self):
    p = self.start(bg("a", pid=DEAD))
    p.wait_for(lambda s: s.find("title gone"), what="the exited session")
    for answer in ("(n)o", "Stop title a?"):  # the tile, then the box itself
      p.send("s")
      p.wait_for(lambda s: s.find("(y)es") and s.find("Stop title a?"), what="the question")
      self.tap(p, answer)
      p.wait_for(lambda s: not s.find("(y)es"), what="the question gone")
    self.assertEqual(self.logged(), [])
    p.send("s")
    p.wait_for(lambda s: s.find("(y)es"), what="the question")
    self.tap(p, "(y)es")
    p.wait_for(lambda s: s.find("stopped title a"), what="the result")
    self.assertEqual(self.logged(), ["stop h-a"])
    self.assertEqual(store.load("a")["state"], "gone")
    p.send("q")
    self.assertEqual(p.wait_exit(), 0)
    p.assert_restored()

  def test_esc_answers_no_and_does_not_quit(self):
    p = self.start(rec("x", pid=DEAD))
    p.send("r")
    p.wait_for(lambda s: s.find("Clear 1 stale row?"), what="the question")
    p.send("\x1b")
    p.wait_for(lambda s: not s.find("(y)es"), what="the question gone")
    self.assertIsNone(p.proc.poll())
    self.assertIsNotNone(store.load("x"))
    p.send("r")
    p.wait_for(lambda s: s.find("(y)es"), what="the question")
    p.send("y")
    p.wait_for(lambda s: s.find("cleared 1 row"), what="the result")
    self.assertIsNone(store.load("x"))

  def test_a_confirmed_stop_outlives_the_dashboard(self):
    ends = {"q": lambda p: p.send("q"), "killed": lambda p: p.proc.kill(), "hung up": lambda p: p.proc.send_signal(1)}
    for n, (how, end) in enumerate(sorted(ends.items())):
      with self.subTest(how):
        id = "a%d" % n
        p = self.start(bg(id, pid=DEAD), env={"SLOW_STOP": "1"})
        p.send("s")
        p.wait_for(lambda s: s.find("(y)es"), what="the question")
        p.send("y")
        p.wait_for(lambda s: s.find("stopping title"), what="the start of it")
        end(p)
        p.wait_exit()
        self.assertNotIn("stop h-" + id, self.logged())
        self.assertTrue(wait_for(lambda: store.load(id)["state"] == "gone", timeout=10))
        self.assertIn("stop h-" + id, self.logged())

  def test_q_right_behind_the_yes(self):
    p = self.start(bg("a", pid=DEAD), env={"SLOW_STOP": "0.5"})
    p.send("s")
    p.wait_for(lambda s: s.find("(y)es"), what="the question")
    p.send("yq")
    self.assertEqual(p.wait_exit(), 0)
    self.assertTrue(wait_for(self.logged, timeout=10))
    self.assertTrue(wait_for(lambda: store.load("a")["state"] == "gone", timeout=10))

  def test_what_was_typed_before_the_question_showed_is_no_answer(self):
    p = self.start(bg("a", pid=DEAD))
    p.send("sy")
    p.wait_for(lambda s: s.find("(y)es"), what="the question")
    p.pump(0.3)
    self.assertEqual(self.logged(), [])
    self.assertTrue(p.screen.find("(y)es"))

  def test_what_was_typed_during_the_scan_is_no_answer(self):
    p = self.start(rec("x", pid=DEAD), env={"SLOW_SCAN": "1"})
    p.send("r")
    p.wait_for(lambda s: self.logged(), what="the scan")
    p.send("y\x1b[<0;1")  # and the start of a tap
    p.wait_for(lambda s: s.find("(y)es"), what="the question")
    p.pump(0.5)
    self.assertTrue(p.screen.find("(y)es"))
    self.assertIsNotNone(store.load("x"))
    p.send("y")
    p.wait_for(lambda s: s.find("cleared 1 row"), what="the result")

  def test_a_resize_means_no(self):
    p = self.start(rec("x", pid=DEAD))
    for size in ((100, 30), (58, 20)):
      p.send("r")
      p.wait_for(lambda s: s.find("(y)es"), what="the question")
      p.resize(*size)
      p.wait_for(lambda s: s.line(1) == glyphs.STRUCT["rule"] * size[0] and not s.find("(y)es"), what="it gone")
      p.send("y")
      p.pump(0.3)
      self.assertIsNotNone(store.load("x"))
    self.assertIsNone(p.proc.poll())


if __name__ == "__main__":
  unittest.main()
