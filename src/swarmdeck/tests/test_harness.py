"""The harness interface: what the UI, the tick and the CLI may ask, and of whom.

A made-up harness, `fake`, does what Claude's adapter does, so nothing here may depend on Claude.
"""
import os
import time
import unittest
from unittest import mock

from swarmdeck import cli, harness, harness_claude, store
from swarmdeck.ui import app

from . import tmuxharness as h
from .test_app import rec
from .tmuxharness import ServerBase, tmux

PKG = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NEUTRAL = ("reap.py", "shown.py", "stopper.py", "facelist.py", "faces.py", "ui/confirm.py", "ui/lifecycle.py",
           "ui/picker.py")


def tearDownModule():
  h.cleanup()


def bg(id, st="idle", **kw):
  return rec(id, st, **dict({"pane": None, "window": None, "source": "fake", "bg": "h-" + id,
                             "pid": os.getpid()}, **kw))


class Fake(harness.Harness):
  """Stops what it is told to stop and remembers what it was asked."""
  source = "fake"
  stop_note = "A fake never forgets."

  def __init__(self, sessions=(), result=(True, "")):
    self.listed, self.result, self.asked = list(sessions), result, []

  def sessions(self):
    self.asked.append("sessions")
    return self.listed

  def can_stop(self, r):
    return bool(r.get("bg"))

  def stop(self, r):
    self.asked.append(("stop", r["bg"]))
    return self.result

  def attach(self, r, popup=False):
    self.asked.append(("attach", r["bg"], popup))
    return True

  def processes(self):
    self.asked.append("processes")
    return {"the": "processes"}

  def left(self, records, panes, procs):
    self.asked.append(("left", [r["id"] for r in records], procs))
    return {r["id"] for r in records if r.get("wandered")}

  def settle(self, records, panes, procs, now=None):
    self.asked.append(("settle", [r["id"] for r in records], procs))
    return False


def session(id, alive=False, since=1000.0, **kw):
  return harness.Session(id, "h-" + id, alive, "title " + id, "/nowhere/" + id, since, dict({"note": "kept"}, **kw))


class InterfaceTest(unittest.TestCase):
  def setUp(self):
    self.fake = Fake()
    p = mock.patch.dict(harness.ADAPTERS, {"fake": self.fake})
    p.start()
    self.addCleanup(p.stop)

  def test_a_harness_without_an_adapter_can_do_nothing(self):
    for r in ({"source": "nobody", "bg": "x"}, {}, {"source": None}, {"source": ["claude"]}, {"source": "harness_claude"}):
      a = harness.of(r)
      self.assertIsNone(a.folders())
      self.assertEqual((a.sessions(), a.can_stop(r), a.attach(r), a.processes(), a.left([r], {}, None),
                        a.settle([r], {}, None)), (None, False, False, None, set(), False))
      ok, why = a.stop(r)
      self.assertFalse(ok)
      self.assertTrue(why)

  def test_claude_is_the_first_adapter(self):
    self.assertIsInstance(harness.of({"source": "claude"}), harness_claude.Claude)
    self.assertIs(harness.of({"source": "fake"}), self.fake)
    for source in harness.ADAPTERS:
      a = harness.of({"source": source})
      self.assertEqual(a.source, source)
      self.assertIsInstance(a, harness.Harness)

  def test_only_the_adapters_know_a_harness(self):
    for name in NEUTRAL + ("cli.py", "ui/app.py", "ui/layout.py"):
      with open(os.path.join(PKG, name), encoding="utf-8") as f:
        src = f.read()
      self.assertNotIn("bg_claude", src, name)
      self.assertNotIn("harness_claude", src, name)
      self.assertNotIn("folders_claude", src, name)
      self.assertNotIn("harness_pi", src, name)
      self.assertNotIn("folders_pi", src, name)
      if name in NEUTRAL:  # the others have help and wiring that do name one
        self.assertNotIn("claude", src.lower(), name)

  def test_the_exited_sessions_of_every_harness(self):
    self.fake.listed = [session("a"), session("b", alive=True)]
    self.assertEqual(harness.exited(), [{
      "id": "a", "bg": "h-a", "source": "fake", "title": "title a", "cwd": "/nowhere/a", "ts": 1000.0,
      "state": "idle", "state_since": 1000.0, "exited": True, "note": "kept"}])

  def test_one_that_fails_or_cannot_say_does_not_hide_the_others(self):
    class Broken(harness.Harness):
      def sessions(self):
        raise RuntimeError("boom")
    self.fake.listed = [session("a")]
    with mock.patch.dict(harness.ADAPTERS, {"broken": Broken(), "mute": harness.Harness()}):
      self.assertEqual([r["id"] for r in harness.exited()], ["a"])

  def test_the_folders_of_every_harness(self):
    folder = harness.Folder("/w/pear", 5.0, "a")

    class Broken(harness.Harness):
      def folders(self):
        raise RuntimeError("boom")
    self.fake.folders = lambda: [folder]
    with mock.patch.dict(harness.ADAPTERS, {"broken": Broken(), "mute": harness.Harness()}):
      self.assertEqual(harness.folders(), [folder])

  def test_enter_opens_a_session_through_its_adapter(self):
    self.assertTrue(app.jump(bg("a"), popup=True))
    self.assertEqual(self.fake.asked, [("attach", "h-a", True)])
    self.assertFalse(app.jump(bg("a", source="nobody")))


class TickTest(ServerBase):
  def test_the_tick_asks_each_adapter_about_its_own_records(self):
    fake, now = Fake(), time.time()
    env = dict(SWD_TMUX_SOCKET=h.SOCK, TMUX_TMPDIR=h.tmpdir(), SWD_STATE_DIR=self.state)
    with mock.patch.dict(os.environ, env), mock.patch.dict(harness.ADAPTERS, {"fake": fake}):
      os.environ.pop("TMUX", None)
      base = {"state": "idle", "ts": now, "state_since": now, "pid": os.getpid(), "source": "fake"}
      store.save(dict(base, id="stays", pane=self.pane("w1")))
      store.save(dict(base, id="left", pane=self.pane("w2"), wandered=True))
      tmux("new-window", "-d", "-t", "t:", "-n", "more", "sleep 60")
      store.save(dict(base, id="other", pane=self.pane("more"), source="nobody"))
      cli._tick_work()
      self.assertEqual([r["id"] for r in store.load_all()], ["other", "stays"])
      procs = {"the": "processes"}
      self.assertEqual(fake.asked, ["processes", ("left", ["left", "stays"], procs),
                                    ("settle", ["left", "stays"], procs)])


if __name__ == "__main__":
  unittest.main()
