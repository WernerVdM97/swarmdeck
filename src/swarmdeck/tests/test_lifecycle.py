"""Reset from the dashboard."""
import os
import unittest
from unittest import mock

from swarmdeck import emit, harness, store
from swarmdeck.ui import app

from .test_app import MARK, Env, Pty, rec
from .test_harness import Fake, bg

DEAD = 2 ** 22 + 12345


class LifeBase(Env):
  def setUp(self):
    super().setUp()
    self.fake = Fake()
    p = mock.patch.dict(harness.ADAPTERS, {"fake": self.fake})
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


# ---------- the real loop ----------

class LoopTest(Env):
  def start(self, *records, **kw):
    self.save(records)
    p = Pty(self, ("--popup", "--tier", "nerd"), kw.get("size", (62, 23)),
            {"SWD_STATE_DIR": os.environ["SWD_STATE_DIR"], "SWD_CONFIG": os.environ["SWD_CONFIG"]})
    p.wait_for(lambda s: s.find(MARK), what="first paint")
    return p

  def tap(self, p, needle):
    y = p.screen.find(needle)[0]
    x = p.screen.line(y).index(needle)
    p.send("\x1b[<0;%d;%dM" % (x + 1, y + 1))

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

  def test_a_tap_answers_too(self):
    p = self.start(rec("x", pid=DEAD))
    for answer, left in (("(n)o", True), ("(y)es", False)):
      p.send("r")
      p.wait_for(lambda s: s.find("(y)es"), what="the question")
      self.tap(p, answer)
      p.wait_for(lambda s: not s.find("(y)es"), what="the question gone")
      p.pump(0.2)
      self.assertEqual(store.load("x") is not None, left)


if __name__ == "__main__":
  unittest.main()
