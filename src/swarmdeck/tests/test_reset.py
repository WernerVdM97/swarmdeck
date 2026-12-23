"""What the dashboard's reset clears and keeps: the pure plan, then the records themselves."""
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

from swarmdeck import reap, state, store

UUID = "d1caab61-a43b-4e55-8e2e-846c604fa6a%d"


def rec(id, st="idle", ts=100.0, pid=10, pane="%1", **kw):
  r = {"id": id, "state": st, "ts": ts, "state_since": ts, "pid": pid, "pane": pane}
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

  def test_a_tie_goes_the_way_the_tabs_decide_it(self):
    self.assertEqual(plan(rec("a"), rec("b")), {"a": "superseded"})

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
