"""What the dashboard's reset clears and keeps: the pure plan, then the records themselves."""
import os
import random
import shutil
import tempfile
import time
import unittest
from unittest import mock

from swarmdeck import cli, emit, hook_claude, reap, state, store

from . import tmuxharness as h
from .tmuxharness import ServerBase, tmux


def tearDownModule():
  h.cleanup()


def rec(id, st="idle", ts=100.0, pid=10, pane="%1", **kw):
  r = {"id": id, "state": st, "ts": ts, "state_since": ts, "heard_at": ts, "pid": pid, "pane": pane}
  r.update(kw)
  return {k: v for k, v in r.items() if v is not None}


def kid(id, st, parent="p", **kw):
  return rec(id, st, parent=parent, **kw)


def plan(*recs, **kw):
  kw.setdefault("alive_pids", {10, 11, 12})
  kw.setdefault("live_panes", {"%1", "%2"})
  return state.plan_reset(list(recs), **kw)


class PlanTest(unittest.TestCase):
  def test_live_agents_and_their_work_stay(self):
    self.assertEqual(plan(rec("p", "running"), kid("s", "running"), kid("w", "waiting"), kid("q", "quiet"),
                          rec("i", pane="%2", pid=11), rec("h", "running", pane=None, headless=True, pid=12),
                          rec("b", pane=None, bg="b1", pid=12)), {})

  def test_everything_a_tick_would_reap_goes(self):
    recs = [rec("1", pid=99), rec("2", pid=11, pane="%9"), kid("3", "running", parent="gone"),
            rec("x1", source="claude", pane="%2")]
    self.assertEqual(plan(*recs), {"1": "dead_pid", "2": "pane_gone", "3": "parent_gone", "x1": "no_session"})
    self.assertEqual(plan(rec("4"), old_server={"4"}), {"4": "pane_gone"})

  def test_an_older_agent_of_the_same_pane_goes(self):
    old, new = rec("a", ts=100), rec("b", ts=200)
    self.assertEqual(plan(new, old), {"a": "superseded"})
    self.assertEqual(plan(rec("a", ts=100, pid=None), new), {"a": "superseded"})
    self.assertEqual(plan(kid("s", "running", parent="a"), old, new), {"a": "superseded", "s": "parent_gone"})

  def test_a_second_live_process_in_a_pane_is_kept(self):
    self.assertEqual(plan(rec("a", ts=100, pid=11), rec("b", ts=200)), {})

  def test_a_background_session_shown_in_a_pane_is_not_superseded(self):
    self.assertEqual(plan(rec("a", ts=100, bg="b1"), rec("b", ts=200)), {})

  def test_a_dead_newer_one_supersedes_nothing(self):
    self.assertEqual(plan(rec("a", ts=100), rec("b", ts=200, pid=99)), {"b": "dead_pid"})

  def test_without_a_pane_or_a_process_there_is_no_proof_of_life(self):
    self.assertEqual(plan(rec("h", "running", pane=None, pid=None, headless=True), rec("n", pane=None, pid=None),
                          rec("b", pane=None, pid=None, bg="b1")), dict.fromkeys("hnb", "no_proof"))
    self.assertEqual(plan(rec("a", pid=None)), {})  # its pane lives

  def test_finished_subagents_of_a_live_parent_go(self):
    for st in ("running", "idle", "done"):
      out = plan(rec("p", st), kid("d", "done"), kid("i", "idle"), kid("e", "error"), kid("r", "running"))
      self.assertEqual(out, dict.fromkeys("die", "sub_done"), st)

  def test_one_that_a_working_one_hangs_from_stays(self):
    self.assertEqual(plan(rec("p"), kid("s", "done"), kid("g", "running", parent="s"), kid("d", "done")),
                     {"d": "sub_done"})

  def test_one_killed_with_the_turn_goes(self):
    self.assertEqual(plan(rec("p", bg_at=200.0, bg_agents=["k"]), kid("s", "running"), kid("k", "running")),
                     {"s": "sub_done"})

  def test_unknown_panes_clear_nothing_because_of_a_pane(self):
    recs = [rec("a", ts=100), rec("b", ts=200), rec("c", pane="%9")]
    self.assertEqual(plan(*recs, live_panes=None), {})
    self.assertEqual(plan(rec("d", pid=99), live_panes=None), {"d": "dead_pid"})

  def test_tombstones_are_left_to_the_tick(self):
    self.assertEqual(plan({"id": "g", "state": "gone", "ts": 1.0}), {})


class LiveTest(unittest.TestCase):
  """Two agents of one pane and one process: reset may clear the old one, never the live one. The
  records come from events, as `(event, ts)` per agent."""

  def recs(self, **events):
    out = []
    for id, evs in sorted(events.items()):
      r = None
      for name, ts in evs:
        r = state.apply_event(r, {"id": id, "event": name, "ts": ts, "pid": 10, "pane": "%1"})[1]
      out.append(r)
    return out

  def cleared(self, **events):
    recs = self.recs(**events)
    out = plan(*recs)
    self.assertEqual(plan(*reversed(recs)), out)  # never decided by the order of the files
    return out

  OLD = [("spawn", 100), ("prompt", 110), ("done", 120)]
  LIVE = [("spawn", 200)]

  def test_the_old_one_goes(self):
    self.assertEqual(self.cleared(old=self.OLD, live=self.LIVE), {"old": "superseded"})

  def test_looking_at_the_pane_does_not_make_the_old_one_new(self):
    self.assertEqual(self.cleared(old=self.OLD + [("seen", 300)], live=self.LIVE), {"old": "superseded"})
    for last in ("done", "error"):
      old = self.OLD[:2] + [(last, 120), ("seen", 300)]
      live = self.LIVE + [("prompt", 210), (last, 220), ("seen", 300)]
      self.assertEqual(self.cleared(a=old, b=live), {"a": "superseded"})
      self.assertEqual(self.cleared(b=old, a=live), {"b": "superseded"})

  def test_looking_twice_or_only_at_the_live_one(self):
    seen = [("seen", 300), ("seen", 400)]
    self.assertEqual(self.cleared(old=self.OLD + seen, live=self.LIVE + seen), {"old": "superseded"})

  def test_a_tie_keeps_both(self):
    self.assertEqual(self.cleared(a=[("prompt", 100)], b=[("prompt", 100)]), {})
    self.assertEqual(self.cleared(a=[("spawn", 90), ("done", 100)], b=[("spawn", 100)]), {})

  def test_a_session_that_was_resumed_is_the_live_one(self):
    # a finished one stays `done` when its harness starts it again
    self.assertEqual(self.cleared(a=self.OLD + [("spawn", 300)], b=self.LIVE), {"b": "superseded"})
    self.assertEqual(self.cleared(a=self.OLD + [("seen", 130), ("spawn", 300)], b=self.LIVE), {"b": "superseded"})

  def test_a_late_event_of_the_old_one_clears_neither(self):
    self.assertEqual(self.cleared(old=self.OLD + [("wait", 201)], live=self.LIVE), {})

  def test_records_from_before_this_was_kept(self):
    def before(r):
      return {k: v for k, v in r.items() if k not in ("heard_at", "start_at")}
    old, live = self.recs(a=self.OLD + [("seen", 300)], b=self.LIVE)
    self.assertEqual(plan(before(old), before(live)), {})
    self.assertEqual(plan(before(old), live), {})  # looked at after the live one was last heard
    self.assertEqual(plan(old, before(live)), {})
    old, live = self.recs(a=self.OLD, b=self.LIVE)
    self.assertEqual(plan(before(old), live), {"a": "superseded"})

  def test_a_background_session_shown_there_replaces_nobody(self):
    old, live = self.recs(a=self.OLD, b=self.LIVE)
    self.assertEqual(plan(old, dict(live, bg="b1")), {})

  def test_of_three_only_the_last_stays(self):
    self.assertEqual(self.cleared(a=self.OLD + [("seen", 900)], b=[("spawn", 200), ("done", 210), ("seen", 900)],
                                  c=[("spawn", 300)]), {"a": "superseded", "b": "superseded"})


class OwnerTest(unittest.TestCase):
  recs = LiveTest.recs
  OLD, LIVE = LiveTest.OLD, LiveTest.LIVE

  def owner(self, *recs):
    a = state.owner(list(recs))["id"]
    self.assertEqual(state.owner(list(reversed(recs)))["id"], a)
    return a

  def test_the_one_heard_from_last(self):
    self.assertEqual(self.owner(*self.recs(old=self.OLD + [("seen", 300)], live=self.LIVE)), "live")
    self.assertEqual(self.owner(*self.recs(a=self.OLD + [("spawn", 300)], b=self.LIVE)), "a")
    self.assertEqual(self.owner(*self.recs(old=self.OLD + [("wait", 201)], live=self.LIVE)), "old")

  def test_a_tie_goes_to_the_one_started_last(self):
    self.assertEqual(self.owner(*self.recs(b=[("spawn", 90), ("done", 100)], a=[("spawn", 100)])), "a")

  def test_one_from_before_this_was_kept_was_heard_from_earlier(self):
    old, live = self.recs(a=self.OLD + [("seen", 300)], b=self.LIVE)
    for r in (old, live):
      del r["heard_at"]
    self.assertEqual(self.owner(old, live), "a")  # all there is to go by
    live = state.apply_event(live, {"id": "b", "event": "prompt", "ts": 290})[1]
    self.assertEqual(self.owner(old, live), "b")

  def test_a_reset_never_clears_it(self):
    rnd = random.Random(7)
    for n in range(3000):
      events = {id: [(rnd.choice(("spawn", "prompt", "done", "wait", "seen")), t)
                     for t in sorted(rnd.sample(range(100, 112), rnd.randint(1, 4)))] for id in "abc"}
      recs = [r for r in self.recs(**events) if r]
      for r in recs:
        if rnd.random() < 0.2:
          r.pop("heard_at", None)
          r.pop("start_at", None)
      if recs:
        self.assertNotIn(self.owner(*recs), plan(*recs), events)


class PaneTest(ServerBase):
  """The same through the commands and hooks themselves, on a private tmux server."""

  def setUp(self):
    super().setUp()
    p = mock.patch.dict(os.environ, {"SWD_TMUX_SOCKET": h.SOCK, "TMUX_TMPDIR": h.tmpdir(), "SWD_STATE_DIR": self.state})
    p.start()
    self.addCleanup(p.stop)
    os.environ.pop("TMUX", None)
    self.pane_ = self.pane("w1")
    self.now = time.time() - 100

  def emit(self, id, event, ts):
    emit.apply({"id": id, "event": event, "ts": self.now + ts, "pid": os.getpid(), "pane": self.pane_})

  def cleared(self):
    f = reap.facts()
    self.assertIn(self.pane_, f.panes)
    return state.plan_reset(f.records, f.alive, f.panes, f.old)

  def option(self, name, scope="-p"):
    return tmux("show-options", scope + "qv", *(["-t", self.pane_] if scope == "-p" else []), name)[1].strip()

  def seen(self):
    """The user looks at the pane. (id, state) of the agent its options hold then."""
    self.assertEqual(cli.cmd_seen(["--pane", self.pane_]), 0)
    return self.option("@swd_id"), self.option("@swd_state")

  def test_the_tab_and_the_tile_keep_the_live_agent_after_a_look(self):
    for event, ts in (("spawn", 1), ("prompt", 2), ("done", 3)):
      self.emit("old", event, ts)
    for event, ts in (("spawn", 10), ("prompt", 11)):
      self.emit("live", event, ts)
    emit.safe_publish()
    self.assertEqual(self.option("@swd_id"), "live")
    self.assertEqual(self.seen(), ("live", "running"))
    self.assertEqual(self.option("@swd_tile_state", "-g"), "running")
    self.emit("live", "done", 20)
    self.assertEqual(self.seen(), ("live", "idle"))
    self.assertEqual(self.cleared(), {"old": "superseded"})

  def test_the_tab_goes_to_a_resumed_session_at_once(self):
    for event, ts in (("spawn", 1), ("prompt", 2), ("done", 3)):
      self.emit("a", event, ts)
    self.emit("b", "spawn", 10)
    emit.safe_publish()
    self.assertEqual(self.option("@swd_id"), "b")
    argv = ["--id", "a", "--event", "spawn", "--ts", str(self.now + 20), "--pane", self.pane_]
    self.assertEqual(emit.run(argv), 0)
    self.assertEqual(self.option("@swd_id"), "a")
    self.assertEqual(self.seen()[0], "a")

  def test_subagents_do_not_decide_whose_pane_it_is(self):
    def sub(id, parent, ts):
      emit.apply({"id": id, "event": "tool_start", "tool": "Bash", "ts": self.now + ts, "parent": parent})
    for id, at in (("z", 1), ("p", 10)):
      for n, event in enumerate(("spawn", "prompt", "done")):
        self.emit(id, event, at + n)
    sub("s1", "p", 20)
    self.assertEqual(self.seen(), ("p", "delegating"))
    sub("s2", "z", 40)
    self.assertEqual(self.seen(), ("p", "delegating"))

  def test_a_look_at_the_pane(self):
    for event, ts in (("spawn", 1), ("prompt", 2), ("done", 3)):
      self.emit("old", event, ts)
    self.emit("live", "spawn", 10)
    self.assertEqual(self.cleared(), {"old": "superseded"})
    self.assertEqual(cli.cmd_seen(["--pane", self.pane_]), 0)
    self.assertGreater(store.load("old")["ts"], store.load("live")["ts"])
    self.assertEqual(self.cleared(), {"old": "superseded"})

  def test_a_session_started_again_by_its_harness(self):
    for event, ts in (("spawn", 1), ("prompt", 2), ("done", 3)):
      self.emit("a", event, ts)
    self.emit("b", "spawn", 10)
    (op,) = hook_claude.plan("SessionStart", {"session_id": "a", "source": "resume"}, {}, self.now + 20)
    hook_claude._apply_state(op)
    self.assertEqual(store.load("a")["state"], "done")
    self.assertEqual(self.cleared(), {"b": "superseded"})


class DropTest(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest-reset")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    p = mock.patch.dict(os.environ, {"SWD_STATE_DIR": self.tmp})
    p.start()
    self.addCleanup(p.stop)

  def test_a_record_that_moved_on_is_kept(self):
    now = time.time()
    for i in "abc":
      store.save(rec(i, ts=now, pid=2 ** 22 + 12345))
    f = reap.facts()
    self.assertEqual(f.alive, set())
    store.save(rec("b", "running", ts=now + 1))
    store.delete("c")
    self.assertEqual(reap.drop(["a", "b", "c"], f.records), 1)
    self.assertEqual([r["id"] for r in store.load_all()], ["b"])

  def test_the_facts_outside_tmux(self):
    store.save(rec("a", pid=os.getpid()))
    store.save(rec("b", pid=2 ** 70))
    f = reap.facts()
    self.assertEqual((f.alive, f.panes, f.table, f.looks), ({os.getpid(), 2 ** 70}, None, None, []))


if __name__ == "__main__":
  unittest.main()
