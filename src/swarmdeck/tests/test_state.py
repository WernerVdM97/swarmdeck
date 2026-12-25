import unittest

from swarmdeck import state

ALL = ["spawned", "running", "waiting", "done", "quiet", "error", "idle"]
ACTIVE = ["spawned", "running", "waiting", "quiet"]

# event -> {from_state: to_state}; a missing pair means the event is ignored
EXPECTED = {
  "spawn": {"idle": "spawned"},
  "prompt": {s: "running" for s in ALL},
  "tool_start": {s: "running" for s in ALL if s != "waiting"},
  "compact": {s: "running" for s in ALL},
  "tool_end": {s: "running" for s in ["spawned", "running", "quiet"]},
  "wait": {s: "waiting" for s in ALL},
  "done": {s: "done" for s in ["spawned", "running", "waiting", "quiet"]},
  "error": {s: "error" for s in ALL},
  "interrupt": {s: "idle" for s in ALL},
  "seen": {"done": "idle", "error": "idle"},
}
# While waiting on tool "t", a tool event without that identity is ignored
# (see WaitToolTest), so the generic table gives waiting a wait_tool.
# event -> state a brand new record gets; missing means ignored
NEW = {
  "spawn": "spawned", "prompt": "running", "tool_start": "running",
  "compact": "running", "tool_end": "running", "wait": "waiting",
  "done": "done", "error": "error",
}


def rec(s, ts=100.0, **kw):
  r = {"id": "a", "state": s, "ts": ts, "state_since": ts}
  if s == "waiting":
    r["wait_tool"] = "t"
  r.update(kw)
  return r


def ev(name, ts=200.0, **kw):
  e = {"id": "a", "event": name, "ts": ts}
  e.update(kw)
  return e


class UrgencyTest(unittest.TestCase):
  def test_order_is_spec_order(self):
    self.assertEqual(
      list(state.URGENCY),
      ["waiting", "error", "done", "quiet", "delegating", "running", "spawned", "idle", "asleep"])

  def test_states_are_the_seven_of_r1_plus_the_derived_ones_and_gone(self):
    self.assertEqual(set(state.STATES), set(ALL) | {"delegating", "asleep", "gone"})
    self.assertNotIn("gone", state.URGENCY)

  def test_most_urgent_every_adjacent_pair(self):
    order = list(state.URGENCY)
    for hi, lo in zip(order, order[1:]):
      self.assertEqual(state.most_urgent([lo, hi]), hi)
      self.assertEqual(state.most_urgent([hi, lo]), hi)

  def test_most_urgent_empty_is_none(self):
    self.assertIsNone(state.most_urgent([]))


class TransitionTest(unittest.TestCase):
  def test_every_state_event_pair(self):
    for name, table in EXPECTED.items():
      for s in ALL:
        with self.subTest(event=name, frm=s):
          before = rec(s)
          status, after = state.apply_event(before, ev(name))
          if s in table:
            self.assertEqual(status, "applied")
            self.assertEqual(after["state"], table[s])
          else:
            self.assertEqual(status, "ignored")
            heard = {"heard_at": ev(name)["ts"], "start_at": ev(name)["ts"]} if name == "spawn" else {}
            self.assertEqual(after, dict(before, **heard))

  def test_new_record_per_event(self):
    for name in EXPECTED:
      with self.subTest(event=name):
        status, after = state.apply_event(None, ev(name))
        if name in NEW:
          self.assertEqual(status, "applied")
          self.assertEqual(after["state"], NEW[name])
          self.assertEqual(after["id"], "a")
        else:
          self.assertEqual(status, "ignored")
          self.assertIsNone(after)

  def test_end_leaves_a_tombstone(self):
    for s in ALL:
      status, after = state.apply_event(rec(s), ev("end", ts=300.0))
      self.assertEqual(status, "gone")
      self.assertEqual(after, {"id": "a", "state": "gone", "ts": 300.0})
    self.assertEqual(state.apply_event(None, ev("end", ts=300.0)),
                     ("gone", {"id": "a", "state": "gone", "ts": 300.0}))

  def test_unknown_event_ignored(self):
    before = rec("running")
    status, after = state.apply_event(before, ev("bogus"))
    self.assertEqual(status, "ignored")
    self.assertEqual(after, before)

  def test_input_not_mutated(self):
    before = rec("running", pane="%1")
    snap = dict(before)
    state.apply_event(before, ev("done", pane="%2"))
    self.assertEqual(before, snap)

  def test_done_returns_to_running_on_new_prompt(self):
    _, r = state.apply_event(rec("done"), ev("prompt"))
    self.assertEqual(r["state"], "running")

  def test_interrupt_then_late_tool_end_stays_idle(self):
    _, r = state.apply_event(rec("running"), ev("interrupt", ts=200))
    status, r = state.apply_event(r, ev("tool_end", ts=201))
    self.assertEqual((status, r["state"]), ("ignored", "idle"))

  def test_focus_clears_done_and_error_only(self):
    for s in ["done", "error"]:
      status, r = state.apply_event(rec(s), ev("seen"))
      self.assertEqual((status, r["state"]), ("applied", "idle"))
    for s in ["waiting", "running", "quiet", "spawned", "idle"]:
      status, r = state.apply_event(rec(s), ev("seen"))
      self.assertEqual((status, r["state"]), ("ignored", s))


class TimestampTest(unittest.TestCase):
  def test_older_event_dropped(self):
    before = rec("running", ts=100.0)
    status, after = state.apply_event(before, ev("done", ts=99.9, pane="%9"))
    self.assertEqual(status, "stale")
    self.assertEqual(after, before)
    self.assertNotIn("pane", after)

  def test_older_end_dropped(self):
    status, after = state.apply_event(rec("running", ts=100.0), ev("end", ts=50.0))
    self.assertEqual(status, "stale")
    self.assertEqual(after["state"], "running")

  def test_equal_and_newer_applied(self):
    for ts in (100.0, 100.5):
      status, after = state.apply_event(rec("running", ts=100.0), ev("done", ts=ts))
      self.assertEqual(status, "applied")
      self.assertEqual(after["ts"], ts)

  def test_out_of_order_pair_ends_in_newest_state(self):
    r = None
    for e in (ev("done", ts=20.0), ev("tool_start", ts=10.0, tool="bash")):
      _, r = state.apply_event(r, e)
    self.assertEqual(r["state"], "done")

  def test_ignored_event_leaves_ts_unchanged(self):
    _, r = state.apply_event(rec("running", ts=100.0), ev("seen", ts=150.0))
    self.assertEqual(r["ts"], 100.0)


class DetailTest(unittest.TestCase):
  def test_tool_start_sets_tool_and_ticks(self):
    _, r = state.apply_event(rec("running"), ev("tool_start", ts=210.0, tool="bash"))
    self.assertEqual(r["tool"], "bash")
    self.assertEqual(r["tool_since"], 210.0)
    self.assertEqual(r["ticks"], 1)
    _, r = state.apply_event(r, ev("tool_start", ts=220.0, tool="edit"))
    self.assertEqual(r["ticks"], 2)

  def test_tool_end_clears_tool(self):
    _, r = state.apply_event(rec("running"), ev("tool_start", ts=210.0, tool="bash"))
    _, r = state.apply_event(r, ev("tool_end", ts=230.0))
    self.assertIsNone(r.get("tool"))
    self.assertIsNone(r.get("tool_since"))

  def test_the_end_of_another_tool_keeps_the_one_shown(self):
    _, r = state.apply_event(None, ev("tool_start", ts=200.0, tool="bash", tool_id="a"))
    _, r = state.apply_event(r, ev("tool_start", ts=210.0, tool="bash", tool_id="b"))
    _, r = state.apply_event(r, ev("tool_end", ts=220.0, tool="bash", tool_id="a"))
    self.assertEqual((r.get("tool"), r.get("tool_since")), ("bash", 210.0))
    _, r = state.apply_event(r, ev("tool_end", ts=230.0, tool="bash", tool_id="b"))
    self.assertNotIn("tool", r)
    self.assertNotIn("tool_since", r)

  def test_without_an_id_the_name_says_which_tool_ended(self):
    _, r = state.apply_event(None, ev("tool_start", ts=200.0, tool="bash"))
    _, r = state.apply_event(r, ev("tool_end", ts=210.0, tool="edit"))
    self.assertEqual(r.get("tool"), "bash")
    _, r = state.apply_event(r, ev("tool_end", ts=220.0, tool="bash"))
    self.assertNotIn("tool", r)

  def test_the_shown_id_is_not_set_from_outside(self):
    _, r = state.apply_event(None, ev("tool_start", tool="bash", tool_id="a", shown_id="x"))
    _, r = state.apply_event(r, ev("tool_end", ts=210.0, tool="bash", tool_id="a"))
    self.assertNotIn("tool", r)

  def two_tools(self):
    _, r = state.apply_event(None, ev("tool_start", ts=200.0, tool="read", tool_id="a"))
    _, r = state.apply_event(r, ev("tool_start", ts=201.0, tool="bash", tool_id="b"))
    return r

  def test_a_stale_end_takes_its_own_call_off_the_record(self):
    r = self.two_tools()
    _, r = state.apply_event(r, ev("tool_end", ts=230.0, tool="read", tool_id="a"))
    status, after = state.apply_event(r, ev("tool_end", ts=220.0, tool="bash", tool_id="b"))
    self.assertEqual(status, "stale")
    for k in ("tool", "tool_since", "shown_id", "tool_fps"):
      self.assertNotIn(k, after)
    for k in ("state", "state_since", "ts"):
      self.assertEqual(after[k], r[k], k)
    self.assertIn("tool", r)  # the input is left alone

  def test_a_stale_end_of_a_call_not_shown_keeps_the_one_shown(self):
    r = self.two_tools()
    _, after = state.apply_event(r, ev("tool_end", ts=200.5, tool="read", tool_id="a"))
    self.assertEqual((after["tool"], after["shown_id"], list(after["tool_fps"])), ("bash", "b", ["b"]))

  def test_an_end_while_waiting_on_another_call_is_no_longer_in_flight(self):
    for wait in ({"tool": "read", "tool_id": "a"}, {"wait_on": "sub:1"}):
      r = self.two_tools()
      _, r = state.apply_event(r, ev("wait", ts=220.0, **wait))
      status, after = state.apply_event(r, ev("tool_end", ts=230.0, tool="bash", tool_id="b"))
      self.assertEqual(status, "ignored", wait)
      self.assertNotIn("b", after.get("tool_fps") or {}, wait)
      for k in ("state", "state_since", "ts", "wait_tool"):
        self.assertEqual(after[k], r[k], (wait, k))

  def test_a_late_end_does_not_bring_back_an_ended_record(self):
    _, gone = state.apply_event(self.two_tools(), ev("end", ts=300.0))
    for ts in (250.0, 350.0):
      _, after = state.apply_event(gone, ev("tool_end", ts=ts, tool="bash", tool_id="b"))
      self.assertIs(after, gone)

  def test_the_shown_id_goes_with_the_tool_it_named(self):
    _, r = state.apply_event(None, ev("tool_start", ts=200.0, tool="bash", tool_id="a"))
    _, r = state.apply_event(r, ev("tool_start", ts=210.0, tool="edit"))
    _, r = state.apply_event(r, ev("tool_end", ts=220.0, tool="edit", tool_id="b"))
    self.assertEqual(self.shown(r), (None, None, None))  # not started together
    self.assertEqual(list(r["tool_fps"]), ["a"])

  def shown(self, r):
    return r.get("tool"), r.get("tool_since"), r.get("shown_id")

  def test_when_the_last_one_ends_first_the_one_before_it_is_shown(self):
    _, r = state.apply_event(self.two_tools(), ev("tool_start", ts=202.5, tool="edit", tool_id="c"))
    # minutes later still: what counts is that they started together
    for ts, tool, tid, left in ((230.0, "edit", "c", ("bash", 201.0, "b")),
                                (640.0, "bash", "b", ("read", 200.0, "a")),
                                (950.0, "read", "a", (None, None, None))):
      _, r = state.apply_event(r, ev("tool_end", ts=ts, tool=tool, tool_id=tid))
      self.assertEqual(self.shown(r), left)
    self.assertNotIn("tool_fps", r)

  def test_a_refused_call_is_not_shown_after_the_calls_of_later_messages(self):
    _, r = state.apply_event(None, ev("tool_start", ts=200.0, tool="bash", tool_id="refused"))
    for ts, tid in ((203.0, "b"), (210.0, "c")):
      _, r = state.apply_event(r, ev("tool_start", ts=ts, tool="read", tool_id=tid))
      for end in (ts - 0.5, ts + 1):  # also when its end is stale
        _, after = state.apply_event(r, ev("tool_end", ts=end, tool="read", tool_id=tid))
        self.assertEqual(self.shown(after), (None, None, None), (tid, end))
        self.assertEqual(list(after["tool_fps"]), ["refused"])
      r = after

  def test_a_refused_call_does_not_hide_the_ones_that_started_together(self):
    _, r = state.apply_event(None, ev("tool_start", ts=100.0, tool="edit", tool_id="refused"))
    for ts, tool, tid in ((200.0, "read", "a"), (201.0, "bash", "b")):
      _, r = state.apply_event(r, ev("tool_start", ts=ts, tool=tool, tool_id=tid))
    _, r = state.apply_event(r, ev("tool_end", ts=230.0, tool="bash", tool_id="b"))
    self.assertEqual(self.shown(r), ("read", 200.0, "a"))
    _, r = state.apply_event(r, ev("tool_end", ts=240.0, tool="read", tool_id="a"))
    self.assertEqual(self.shown(r), (None, None, None))

  def test_a_stale_end_of_the_one_shown_shows_the_one_before_it(self):
    r = self.two_tools()
    status, after = state.apply_event(r, ev("tool_end", ts=200.5, tool="bash", tool_id="b"))
    self.assertEqual((status, self.shown(after)), ("stale", ("read", 200.0, "a")))
    self.assertEqual(after["ts"], r["ts"])
    self.assertEqual(self.shown(r), ("bash", 201.0, "b"))  # the input is left alone

  def test_a_call_stored_without_its_start_is_not_shown_again(self):
    # an older version stored none
    old = rec("running", ts=200.0, tool="bash", tool_since=200.0, shown_id="b",
              tool_fps={"a": ["read", ""], "b": ["bash", ""]})
    end = dict(tool="bash", tool_id="b")
    for ts in (230.0, 190.0):
      _, r = state.apply_event(old, ev("tool_end", ts=ts, **end))
      self.assertEqual(self.shown(r), (None, None, None))
      self.assertEqual(list(r["tool_fps"]), ["a"])
    # the start of the one that ended is known when it was the one shown
    old["tool_fps"] = {"c": ["edit", "", 199.0], "a": ["read", ""], "b": ["bash", ""]}
    _, r = state.apply_event(old, ev("tool_end", ts=230.0, **end))
    self.assertEqual(self.shown(r), ("edit", 199.0, "c"))
    for k in ("tool", "tool_since", "shown_id"):
      del old[k]
    _, r = state.apply_event(old, ev("tool_end", ts=230.0, **end))
    self.assertEqual(self.shown(r), (None, None, None))

  def test_an_end_without_an_id_does_not_show_a_call_that_may_be_the_one_that_ended(self):
    _, r = state.apply_event(self.two_tools(), ev("tool_end", ts=220.0, tool="bash"))
    self.assertEqual(self.shown(r), ("read", 200.0, "a"))
    _, r = state.apply_event(self.two_tools(), ev("tool_start", ts=202.0, tool="read", tool_id="c"))
    _, r = state.apply_event(r, ev("tool_end", ts=230.0, tool="read"))
    self.assertEqual(self.shown(r), ("bash", 201.0, "b"))
    _, r = state.apply_event(self.two_tools(), ev("tool_end", ts=220.0))
    self.assertEqual(self.shown(r), (None, None, None))

  def test_a_wait_shows_no_call_and_its_end_the_one_still_in_flight(self):
    _, r = state.apply_event(self.two_tools(), ev("wait", ts=220.0, tool="bash", tool_id="b"))
    self.assertEqual(self.shown(r), (None, None, None))
    _, still = state.apply_event(r, ev("tool_start", ts=221.0, tool="edit", tool_id="c"))
    self.assertEqual(self.shown(still), (None, None, None))
    _, r = state.apply_event(r, ev("tool_end", ts=230.0, tool="bash", tool_id="b"))
    self.assertEqual(self.shown(r), ("read", 200.0, "a"))

  def sub_wait(self, r, *ends):
    """r after a subagent's wait, during which the calls in ends ended."""
    _, r = state.apply_event(r, ev("wait", ts=300.0, wait_on="sub:1"))
    for tool, tid in ends:
      _, r = state.apply_event(r, ev("tool_end", ts=310.0, tool=tool, tool_id=tid))
    return state.apply_event(r, ev("tool_end", ts=320.0, wait_on="sub:1"))[1]

  def test_the_end_of_a_subagents_wait_shows_what_was_shown_before_it(self):
    r = self.sub_wait(self.two_tools())
    self.assertEqual((r["tool"], r["tool_since"]), ("bash", 201.0))
    self.assertNotIn("held_id", r)
    # nothing was: the call still open was refused
    _, r = state.apply_event(None, ev("tool_start", ts=200.0, tool="bash", tool_id="refused"))
    _, r = state.apply_event(r, ev("tool_start", ts=210.0, tool="read", tool_id="b"))
    _, r = state.apply_event(r, ev("tool_end", ts=211.0, tool="read", tool_id="b"))
    self.assertEqual(self.shown(self.sub_wait(r)), (None, None, None))

  def test_a_call_that_ends_during_a_subagents_wait_is_not_shown_after_it(self):
    r = self.sub_wait(self.two_tools(), ("bash", "b"))
    self.assertEqual((r["tool"], r["tool_since"]), ("read", 200.0))
    r = self.sub_wait(self.two_tools(), ("read", "a"))
    self.assertEqual((r["tool"], r["tool_since"]), ("bash", 201.0))
    r = self.sub_wait(self.two_tools(), ("bash", "b"), ("read", "a"))
    self.assertEqual(self.shown(r), (None, None, None))
    self.assertEqual(state.derive_quiet(r, now=100000.0)["state"], "quiet")
    # shown again after a dialog of its own, so with another time than its start
    _, r = state.apply_event(self.two_tools(), ev("tool_start", ts=220.0, tool="bash", tool_id="b", again=True))
    self.assertEqual(self.shown(self.sub_wait(r, ("bash", "b"), ("read", "a"))), (None, None, None))

  def test_a_call_shown_after_a_subagents_wait_goes_when_its_end_is_stale(self):
    r = self.sub_wait(self.two_tools())
    for ts in (319.0, 330.0):
      _, after = state.apply_event(r, ev("tool_end", ts=ts, tool="bash", tool_id="b"))
      self.assertEqual(self.shown(after), ("read", 200.0, "a"))

  def test_a_call_shown_again_keeps_when_it_started(self):
    r = self.two_tools()
    _, r = state.apply_event(r, ev("tool_start", ts=220.0, tool="read", tool_id="a", again=True))
    self.assertEqual(self.shown(r), ("read", 220.0, "a"))
    _, r = state.apply_event(r, ev("tool_end", ts=240.0, tool="read", tool_id="a"))
    self.assertEqual(self.shown(r), ("bash", 201.0, "b"))

  def test_a_tool_end_during_a_compaction_takes_it_off(self):
    _, r = state.apply_event(None, ev("tool_start", ts=200.0, tool="bash", tool_id="a"))
    _, r = state.apply_event(r, ev("compact", ts=210.0))
    _, r = state.apply_event(r, ev("tool_end", ts=220.0, tool="bash", tool_id="a"))
    self.assertNotIn("tool", r)

  def test_compact_marks_compacting(self):
    _, r = state.apply_event(rec("running"), ev("compact"))
    self.assertEqual(r["tool"], "compacting")

  def test_wait_sets_kind_and_clears_tool(self):
    _, r = state.apply_event(rec("running", tool="bash", tool_since=150.0),
                             ev("wait", kind="permission"))
    self.assertEqual(r["kind"], "permission")
    self.assertIsNone(r.get("tool"))

  def test_kind_cleared_when_leaving_waiting(self):
    _, r = state.apply_event(rec("waiting", kind="question", wait_tool="t"),
                             ev("tool_end", tool="t"))
    self.assertEqual(r["state"], "running")
    self.assertIsNone(r.get("kind"))
    self.assertNotIn("wait_tool", r)

  def test_leaving_running_clears_tool(self):
    for name in ("done", "error", "interrupt"):
      _, r = state.apply_event(rec("running", tool="bash", tool_since=150.0), ev(name))
      self.assertIsNone(r.get("tool"), name)

  def test_state_since_moves_only_on_change(self):
    _, r = state.apply_event(rec("running", ts=100.0), ev("tool_start", ts=150.0, tool="x"))
    self.assertEqual(r["state_since"], 100.0)
    self.assertEqual(r["ts"], 150.0)
    _, r = state.apply_event(r, ev("done", ts=160.0))
    self.assertEqual(r["state_since"], 160.0)

  def test_metadata_merged_but_not_identity(self):
    _, r = state.apply_event(
      rec("running"),
      ev("tool_end", pane="%3", pid=42, cwd="/x", window="@1", parent="p",
         progress={"done": 1, "total": 3}, state="done", id="evil"))
    self.assertEqual((r["pane"], r["pid"], r["cwd"], r["window"]), ("%3", 42, "/x", "@1"))
    self.assertEqual(r["progress"], {"done": 1, "total": 3})
    self.assertEqual(r["state"], "running")
    self.assertEqual(r["id"], "a")

  def test_none_metadata_does_not_erase(self):
    _, r = state.apply_event(rec("running", pane="%3"), ev("tool_end", pane=None))
    self.assertEqual(r["pane"], "%3")


class WaitToolTest(unittest.TestCase):
  def waiting(self, **kw):
    return rec("waiting", wait_tool="t1", **kw)

  def test_wait_records_tool_id_else_name(self):
    _, r = state.apply_event(rec("running"), ev("wait", tool_id="id9", tool="bash"))
    self.assertEqual(r["wait_tool"], "id9")
    _, r = state.apply_event(rec("running"), ev("wait", tool="bash"))
    self.assertEqual(r["wait_tool"], "bash")
    _, r = state.apply_event(rec("running"), ev("wait"))
    self.assertNotIn("wait_tool", r)

  def test_other_tool_end_does_not_clear_waiting(self):
    for e in (ev("tool_end", tool_id="t2"), ev("tool_end", tool="x"), ev("tool_end")):
      before = self.waiting()
      status, r = state.apply_event(before, e)
      self.assertEqual((status, r), ("ignored", before))

  def test_other_tool_start_does_not_clear_waiting(self):
    before = self.waiting()
    # within MOVED_ON_AFTER of the wait: a sibling, see WaitMovedOnTest
    status, r = state.apply_event(before, ev("tool_start", ts=101.0, tool_id="t2", tool="bash"))
    self.assertEqual((status, r["state"]), ("ignored", "waiting"))

  def test_matching_tool_end_resumes(self):
    for e in (ev("tool_end", tool_id="t1"), ev("tool_end", tool="t1")):
      status, r = state.apply_event(self.waiting(kind="permission"), e)
      self.assertEqual((status, r["state"]), ("applied", "running"))
      self.assertNotIn("wait_tool", r)
      self.assertNotIn("kind", r)

  def test_name_match_when_wait_had_no_id(self):
    _, r = state.apply_event(rec("running"), ev("wait", tool="bash"))
    self.assertEqual(state.apply_event(r, ev("tool_end", tool="bash", ts=210.0))[1]["state"],
                     "running")
    self.assertEqual(state.apply_event(r, ev("tool_end", tool="edit", ts=210.0))[0],
                     "ignored")

  def test_wait_without_identity_is_cleared_by_any_tool_end(self):
    _, r = state.apply_event(rec("running"), ev("wait"))
    self.assertEqual(state.apply_event(r, ev("tool_end", ts=210.0))[1]["state"], "running")

  def test_other_events_leave_waiting_as_before(self):
    for name, to in (("prompt", "running"), ("interrupt", "idle"), ("done", "done"),
                     ("error", "error")):
      _, r = state.apply_event(self.waiting(), ev(name))
      self.assertEqual(r["state"], to, name)
      self.assertNotIn("wait_tool", r)
    self.assertEqual(state.apply_event(self.waiting(), ev("end"))[0], "gone")


class EndedToolsTest(unittest.TestCase):
  """Async hooks arrive out of order: a tool_start for a finished tool is stale."""

  def test_tool_end_records_the_id(self):
    _, r = state.apply_event(rec("running"), ev("tool_end", tool_id="t1"))
    self.assertEqual(r["ended_tools"], ["t1"])

  def test_tool_end_without_id_records_nothing(self):
    _, r = state.apply_event(rec("running"), ev("tool_end"))
    self.assertNotIn("ended_tools", r)

  def test_tool_start_after_its_end_is_ignored(self):
    _, r = state.apply_event(None, ev("tool_end", ts=200.0, tool_id="t1"))
    status, after = state.apply_event(r, ev("tool_start", ts=201.0, tool="Bash", tool_id="t1"))
    self.assertEqual(status, "ignored")
    self.assertEqual(after, r)
    self.assertIsNone(after.get("tool"))

  def test_other_tool_start_still_applies(self):
    _, r = state.apply_event(rec("running"), ev("tool_end", ts=200.0, tool_id="t1"))
    status, after = state.apply_event(r, ev("tool_start", ts=201.0, tool="Bash", tool_id="t2"))
    self.assertEqual((status, after["tool"]), ("applied", "Bash"))
    self.assertEqual(after["ended_tools"], ["t1"])

  def test_wait_for_an_ended_tool_is_ignored(self):
    _, r = state.apply_event(rec("running"), ev("tool_end", ts=200.0, tool_id="t1"))
    status, after = state.apply_event(r, ev("wait", ts=201.0, kind="question", tool_id="t1"))
    self.assertEqual((status, after["state"]), ("ignored", "running"))

  def test_list_is_bounded_and_keeps_the_newest(self):
    r = rec("running")
    for i in range(state.MAX_ENDED + 5):
      _, r = state.apply_event(r, ev("tool_end", ts=200.0 + i, tool_id="t%d" % i))
    self.assertEqual(len(r["ended_tools"]), state.MAX_ENDED)
    self.assertEqual(r["ended_tools"][-1], "t%d" % (state.MAX_ENDED + 4))
    self.assertNotIn("t0", r["ended_tools"])

  def test_same_id_is_not_recorded_twice(self):
    _, r = state.apply_event(rec("running"), ev("tool_end", ts=200.0, tool_id="t1"))
    _, r = state.apply_event(r, ev("tool_end", ts=201.0, tool_id="t1"))
    self.assertEqual(r["ended_tools"], ["t1"])

  def test_ignored_tool_end_is_not_recorded(self):
    before = rec("waiting", wait_tool="t1")
    status, after = state.apply_event(before, ev("tool_end", tool_id="t2"))
    self.assertEqual((status, after), ("ignored", before))

  def test_an_event_cannot_set_the_list(self):
    _, r = state.apply_event(rec("running"), ev("prompt", ended_tools=["x"]))
    self.assertNotIn("ended_tools", r)


class CompactEndTest(unittest.TestCase):
  def test_clears_compacting_and_keeps_running(self):
    _, r = state.apply_event(rec("running"), ev("compact", ts=200.0))
    status, r = state.apply_event(r, ev("compact_end", ts=210.0))
    self.assertEqual((status, r["state"]), ("applied", "running"))
    self.assertNotIn("tool", r)
    self.assertNotIn("tool_since", r)
    self.assertNotIn("resume", r)

  def test_manual_compact_returns_to_idle(self):
    for prior in ("idle", "done", "error", "spawned"):
      _, r = state.apply_event(rec(prior), ev("compact", ts=200.0))
      status, r = state.apply_event(r, ev("compact_end", ts=210.0))
      self.assertEqual((status, r["state"]), ("applied", "idle"), prior)
      self.assertNotIn("tool", r)
      self.assertEqual(r["state_since"], 210.0)

  def test_new_record_compacts_then_idles(self):
    _, r = state.apply_event(None, ev("compact", ts=200.0))
    _, r = state.apply_event(r, ev("compact_end", ts=210.0))
    self.assertEqual(r["state"], "idle")

  def test_repeated_compact_keeps_the_resume_state(self):
    _, r = state.apply_event(rec("idle"), ev("compact", ts=200.0))
    _, r = state.apply_event(r, ev("compact", ts=201.0))
    _, r = state.apply_event(r, ev("compact_end", ts=210.0))
    self.assertEqual(r["state"], "idle")

  def test_ignored_unless_compacting(self):
    for before in (rec("running"), rec("running", tool="Bash", tool_since=150.0),
                   rec("idle"), rec("done")):
      status, after = state.apply_event(before, ev("compact_end"))
      self.assertEqual((status, after), ("ignored", before))
    self.assertEqual(state.apply_event(None, ev("compact_end")), ("ignored", None))

  def test_late_compact_end_after_a_prompt_is_ignored(self):
    _, r = state.apply_event(rec("idle"), ev("compact", ts=200.0))
    _, r = state.apply_event(r, ev("prompt", ts=205.0))
    status, after = state.apply_event(r, ev("compact_end", ts=210.0))
    self.assertEqual((status, after["state"]), ("ignored", "running"))

  def test_tombstone_stays_gone(self):
    tomb = {"id": "a", "state": "gone", "ts": 100.0}
    self.assertEqual(state.apply_event(tomb, ev("compact_end", ts=200.0)), ("ignored", tomb))


class TombstoneTest(unittest.TestCase):
  def gone(self, ts=100.0):
    return {"id": "a", "state": "gone", "ts": ts}

  def test_older_late_event_after_end_is_stale(self):
    _, tomb = state.apply_event(rec("running", ts=50.0), ev("end", ts=100.0))
    for name in ("tool_end", "done", "tool_start", "wait", "prompt"):
      status, r = state.apply_event(tomb, ev(name, ts=99.0))
      self.assertEqual((status, r), ("stale", tomb), name)

  def test_newer_non_spawn_events_ignored_on_gone(self):
    for name in ("tool_end", "done", "tool_start", "wait", "prompt", "error", "end",
                 "seen", "interrupt", "compact"):
      for ts in (100.0, 200.0):
        status, r = state.apply_event(self.gone(), ev(name, ts=ts))
        self.assertEqual((status, r), ("ignored", self.gone()), (name, ts))

  def test_spawn_with_newer_ts_revives(self):
    status, r = state.apply_event(self.gone(), ev("spawn", ts=100.5, pane="%2"))
    self.assertEqual(status, "applied")
    self.assertEqual((r["state"], r["pane"], r["state_since"]), ("spawned", "%2", 100.5))

  def test_spawn_with_equal_ts_does_not_revive(self):
    self.assertEqual(state.apply_event(self.gone(), ev("spawn", ts=100.0))[0], "ignored")

  def test_revived_record_carries_nothing_from_the_tombstone(self):
    _, r = state.apply_event(self.gone(), ev("spawn", ts=200.0))
    self.assertEqual(set(r), {"id", "state", "state_since", "ts", "run_since", "active_at", "heard_at", "start_at"})

  def test_gone_is_not_in_any_rollup(self):
    recs = [agent("1", "running", "@1"), agent("2", "gone", "@1"),
            agent("3", "gone", parent="1")]
    g = state.global_rollup(recs)
    self.assertEqual((g["total"], g["subagents"]), (1, 0))
    w = state.window_rollup(recs)
    self.assertEqual((w["@1"]["agents"], w["@1"]["subagents"]), (1, 0))
    self.assertNotIn("gone", g["counts"])

  def test_gone_parent_makes_children_orphans(self):
    recs = [agent("p", "gone"), agent("s", "waiting", parent="p")]
    self.assertEqual(state.global_rollup(recs)["total"], 0)
    self.assertEqual(state.plan_reap(recs), {"s": "parent_gone"})

  def test_plan_reap_leaves_tombstones_alone(self):
    self.assertEqual(state.plan_reap([agent("g", "gone", pid=5)], alive_pids=set()), {})

  def test_purge_gone(self):
    recs = [{"id": "old", "state": "gone", "ts": 100.0},
            {"id": "fresh", "state": "gone", "ts": 150.0},
            {"id": "edge", "state": "gone", "ts": 140.0},
            agent("live", "running")]
    self.assertEqual(state.purge_gone(recs, now=200.0), ["old"])
    self.assertEqual(state.purge_gone(recs, now=200.0, after=5), ["old", "fresh", "edge"])
    self.assertEqual(state.purge_gone([], now=1.0), [])

  def test_purge_gone_skips_malformed(self):
    bad = [{"id": "x", "state": "gone", "ts": "soon"}, {"state": "gone", "ts": 1.0}]
    self.assertEqual(state.purge_gone(bad, now=1e9), [])


class SpawnTest(unittest.TestCase):
  def test_spawn_only_applies_to_new_or_idle(self):
    self.assertEqual(state.apply_event(None, ev("spawn"))[1]["state"], "spawned")
    self.assertEqual(state.apply_event(rec("idle"), ev("spawn"))[1]["state"], "spawned")
    for s in ["spawned", "running", "waiting", "done", "quiet", "error"]:
      before = rec(s)
      status, r = state.apply_event(before, ev("spawn", cwd="/new"))
      self.assertEqual((status, r), ("ignored", dict(before, heard_at=200.0, start_at=200.0)), s)

  def test_duplicate_spawn_does_not_reset_a_running_agent(self):
    _, r = state.apply_event(rec("running", tool="bash", tool_since=150.0),
                             ev("spawn", ts=210.0))
    self.assertEqual((r["state"], r["tool"]), ("running", "bash"))


class ValidationTest(unittest.TestCase):
  def test_non_finite_ts_rejected(self):
    for bad in (float("nan"), float("inf"), float("-inf"), 10 ** 400, True, "1", None):
      for before in (None, rec("running")):
        with self.subTest(ts=bad, rec=before is not None):
          with self.assertRaises(ValueError):
            state.apply_event(before, ev("done", ts=bad))

  def test_missing_id_or_event_is_value_error(self):
    for e in ({"event": "spawn", "ts": 1.0}, {"id": "", "event": "spawn", "ts": 1.0},
              {"id": 5, "event": "spawn", "ts": 1.0}, {"id": "a", "ts": 1.0},
              {"id": "a", "event": "", "ts": 1.0}, {"id": "a", "event": 3, "ts": 1.0}):
      for before in (None, rec("running")):
        with self.subTest(ev=e):
          with self.assertRaises(ValueError):
            state.apply_event(before, e)

  def test_valid_record(self):
    ok = [agent("1", "running", "@1"), {"id": "a", "state": "gone", "ts": 1},
          agent("2", "idle", pane=None, pid=None)]
    for r in ok:
      self.assertTrue(state.valid_record(r), r)
    bad = [None, [], {"id": "a"}, agent("1", "bogus"), agent("1", ["running"]),
           agent("1", "running", ts=float("nan")), agent("1", "running", ts="1"),
           agent("1", "running", ts=True), agent("1", "running", ts=10 ** 400),
           agent("1", "running", parent=5), agent("1", "running", window=["@1"]),
           agent("1", "running", pane=7), agent("1", "running", pid="12"),
           agent("1", "running", pid=True), agent("1", "running", pid=1.5),
           agent("", "running"), {"id": None, "state": "running", "ts": 1.0}]
    for r in bad:
      self.assertFalse(state.valid_record(r), r)

  def test_rollups_skip_malformed_records(self):
    good = agent("g", "running", "@1")
    bad = [agent("b1", "bogus", "@1"), agent("b2", "running", "@1", ts="x"),
           agent("b3", "running", "@1", parent=["g"]), agent("b4", "running", window=5),
           agent("b5", "waiting", "@1", parent="g", ts=float("nan")),
           {"state": "running"}, "junk", None]
    recs = [good] + bad
    g = state.global_rollup(recs)
    self.assertEqual((g["total"], g["subagents"], g["counts"]["running"]), (1, 0, 1))
    w = state.window_rollup(recs)
    self.assertEqual(list(w), ["@1"])
    self.assertEqual((w["@1"]["agents"], w["@1"]["subagents"]), (1, 0))
    self.assertEqual(state.plan_reap(recs, alive_pids={1}, live_panes={"%g"}), {})
    self.assertEqual(list(state.children(recs)), [])


class QuietTest(unittest.TestCase):
  def test_default_threshold_is_five_minutes(self):
    self.assertEqual(state.QUIET_AFTER, 300)

  def test_running_without_tool_goes_quiet(self):
    r = state.derive_quiet(rec("running", ts=100.0), now=400.0)
    self.assertEqual(r["state"], "quiet")
    self.assertEqual(r["state_since"], 400.0)
    self.assertEqual(r["ts"], 100.0)

  def test_quiet_since_is_when_it_became_quiet_not_when_noticed(self):
    r = state.derive_quiet(rec("running", ts=100.0), now=9000.0)
    self.assertEqual(r["state_since"], 400.0)
    r = state.derive_quiet(rec("running", ts=100.0), now=9000.0, after=60)
    self.assertEqual(r["state_since"], 160.0)

  def test_not_yet(self):
    before = rec("running", ts=100.0)
    self.assertEqual(state.derive_quiet(before, now=399.0), before)

  def test_tool_in_flight_is_never_quiet(self):
    before = rec("running", ts=100.0, tool="bash", tool_since=100.0)
    self.assertEqual(state.derive_quiet(before, now=100000.0)["state"], "running")

  def test_any_tool_in_flight_is_never_quiet(self):
    before = rec("running", ts=100.0, tool_fps={"t1": ["bash", "fp"]})
    self.assertEqual(state.derive_quiet(before, now=100000.0)["state"], "running")

  def test_tool_starts_and_ends_track_the_in_flight_set(self):
    r = None
    for name, tid in (("tool_start", "a"), ("tool_start", "b"), ("tool_end", "b")):
      _, r = state.apply_event(r, ev(name, tool="bash", tool_id=tid, fp="x"))
    self.assertEqual(sorted(r["tool_fps"]), ["a"])
    self.assertEqual((r.get("tool"), r.get("shown_id")), ("bash", "a"))
    self.assertEqual(state.derive_quiet(r, now=100000.0)["state"], "running")
    _, r = state.apply_event(r, ev("tool_end", ts=300.0, tool="bash", tool_id="a"))
    self.assertNotIn("tool_fps", r)
    self.assertEqual(state.derive_quiet(r, now=100000.0)["state"], "quiet")

  def test_a_start_without_a_fingerprint_is_still_in_flight(self):
    _, r = state.apply_event(None, ev("tool_start", tool="bash", tool_id="a"))
    self.assertEqual(sorted(r["tool_fps"]), ["a"])

  def test_prompt_done_error_and_interrupt_clear_the_set(self):
    for name in ("prompt", "done", "error", "interrupt"):
      r = rec("running", ts=100.0, tool_fps={"t1": ["bash", "fp"]})
      _, r = state.apply_event(r, ev(name))
      self.assertNotIn("tool_fps", r, name)

  def test_custom_threshold(self):
    r = state.derive_quiet(rec("running", ts=100.0), now=160.0, after=60)
    self.assertEqual(r["state"], "quiet")

  def test_only_running_goes_quiet(self):
    for s in ALL:
      if s in ("running", "spawned"):
        continue
      self.assertEqual(state.derive_quiet(rec(s, ts=0.0), now=99999.0)["state"], s)

  def test_a_new_session_settles_to_idle(self):
    r = rec("spawned", ts=1000.0, state_since=1000.0, run_since=1000.0)
    self.assertIs(state.derive_quiet(r, now=1000.0 + state.NEW_FOR - 1), r)
    out = state.derive_quiet(r, now=1000.0 + state.NEW_FOR + 50)
    self.assertEqual((out["state"], out["state_since"]), ("idle", 1000.0 + state.NEW_FOR))
    self.assertNotIn("run_since", out)
    sub = dict(r, parent="p")
    self.assertIs(state.derive_quiet(sub, now=1000.0 + state.LOST_AFTER - 1), sub)

  def test_event_wakes_quiet(self):
    _, r = state.apply_event(rec("quiet"), ev("tool_start", tool="bash"))
    self.assertEqual(r["state"], "running")


class WaitMovedOnTest(unittest.TestCase):
  """The user rejected a dialog and the model moved on: no hook fires for that."""

  def waiting(self):
    _, r = state.apply_event(rec("running"), ev("wait", ts=200.0, tool_id="t1", tool="Bash"))
    return r

  def test_new_tool_id_after_two_seconds_clears_the_wait(self):
    status, r = state.apply_event(self.waiting(), ev("tool_start", ts=202.5, tool_id="t2",
                                                     tool="Edit"))
    self.assertEqual((status, r["state"], r["tool"]), ("applied", "running", "Edit"))
    self.assertNotIn("kind", r)

  def test_within_two_seconds_it_is_a_sibling(self):
    for ts in (200.5, 202.0):
      before = self.waiting()
      status, r = state.apply_event(before, ev("tool_start", ts=ts, tool_id="t2", tool="Edit"))
      self.assertEqual((status, r["state"]), ("ignored", "waiting"), ts)

  def test_a_late_start_of_the_awaited_tool_name_never_counts(self):
    _, r = state.apply_event(rec("running"), ev("wait", ts=200.0, tool="Bash"))
    status, r = state.apply_event(r, ev("tool_start", ts=300.0, tool_id="t9", tool="Bash"))
    self.assertEqual((status, r["state"]), ("ignored", "waiting"))

  def test_a_start_without_an_id_never_clears_it(self):
    status, r = state.apply_event(self.waiting(), ev("tool_start", ts=300.0, tool="Edit"))
    self.assertEqual((status, r["state"]), ("ignored", "waiting"))

  def test_a_second_wait_on_the_same_tool_does_not_restart_the_clock(self):
    r = self.waiting()
    _, r = state.apply_event(r, ev("wait", ts=201.5, tool_id="t1", tool="Bash"))
    status, r = state.apply_event(r, ev("tool_start", ts=202.5, tool_id="t2", tool="Edit"))
    self.assertEqual((status, r["state"]), ("applied", "running"))


class CompactExpiryTest(unittest.TestCase):
  """A lost PostCompact must not leave 'compacting' forever."""

  def test_limit_is_ten_minutes(self):
    self.assertEqual(state.COMPACT_MAX, 600)

  def test_a_stale_compaction_is_cleared(self):
    _, r = state.apply_event(rec("running"), ev("compact", ts=1000.0))
    out = state.derive_quiet(r, now=1000.0 + 601)
    self.assertNotIn("tool", out)
    self.assertNotIn("tool_since", out)
    self.assertNotIn("resume", out)
    self.assertEqual(out["ts"], 1000.0)

  def test_not_before_ten_minutes(self):
    _, r = state.apply_event(rec("running"), ev("compact", ts=1000.0))
    self.assertIs(state.derive_quiet(r, now=1000.0 + 600), r)

  def test_it_then_counts_as_idle_time(self):
    _, r = state.apply_event(rec("running"), ev("compact", ts=1000.0))
    self.assertEqual(state.derive_quiet(r, now=1000.0 + 601)["state"], "quiet")

  def test_a_manual_compaction_ends_idle(self):
    _, r = state.apply_event(rec("idle"), ev("compact", ts=1000.0))
    out = state.derive_quiet(r, now=1000.0 + 601)
    self.assertEqual((out["state"], out.get("tool")), ("idle", None))
    self.assertEqual(out["state_since"], 1600.0)

  def test_a_fresh_compaction_is_never_quiet(self):
    _, r = state.apply_event(rec("running"), ev("compact", ts=1000.0))
    self.assertEqual(state.derive_quiet(r, now=1000.0 + 599)["state"], "running")


def agent(id, s, window=None, **kw):
  r = {"id": id, "state": s, "ts": 1.0, "pane": "%" + id, "pid": 1}
  if window:
    r["window"] = window
  r.update(kw)
  return r


class RollupTest(unittest.TestCase):
  def test_window_most_urgent_and_counts(self):
    recs = [agent("1", "running", "@1"), agent("2", "done", "@1"),
            agent("3", "idle", "@2")]
    w = state.window_rollup(recs)
    self.assertEqual(w["@1"]["state"], "done")
    self.assertEqual(w["@1"]["counts"]["running"], 1)
    self.assertEqual(w["@1"]["counts"]["done"], 1)
    self.assertEqual(w["@1"]["counts"]["waiting"], 0)
    self.assertEqual(w["@1"]["agents"], 2)
    self.assertEqual(sorted(w["@1"]["ids"]), ["1", "2"])
    self.assertEqual(w["@2"]["state"], "idle")

  def test_window_state_follows_full_urgency_order(self):
    order = list(state.URGENCY)
    for i, hi in enumerate(order):
      lower = order[i + 1:]
      recs = [agent("h", hi, "@1")] + [agent("l%d" % n, s, "@1") for n, s in enumerate(lower)]
      self.assertEqual(state.window_rollup(recs)["@1"]["state"], state.counted(hi))

  def test_a_new_session_counts_as_idle(self):
    recs = [agent("1", "spawned", "@1"), agent("2", "idle", "@1")]
    g = state.global_rollup(recs)
    self.assertEqual((g["counts"]["idle"], g["counts"]["spawned"], g["state"]), (2, 0, "idle"))
    self.assertEqual(state.window_rollup(recs)["@1"]["counts"]["idle"], 2)

  def test_agents_without_window_skipped_in_windows_but_counted_globally(self):
    recs = [agent("1", "running")]
    self.assertEqual(state.window_rollup(recs), {})
    self.assertEqual(state.global_rollup(recs)["counts"]["running"], 1)

  def test_global_counts_and_state(self):
    recs = [agent("1", "running", "@1"), agent("2", "running", "@2"),
            agent("3", "waiting", "@2"), agent("4", "done", "@3")]
    g = state.global_rollup(recs)
    self.assertEqual(g["counts"], {"waiting": 1, "error": 0, "done": 1, "quiet": 0,
                                   "delegating": 0, "running": 2, "spawned": 0, "idle": 0, "asleep": 0})
    self.assertEqual(g["total"], 4)
    self.assertEqual(g["state"], "waiting")

  def test_global_empty(self):
    g = state.global_rollup([])
    self.assertEqual(g["total"], 0)
    self.assertIsNone(g["state"])
    self.assertEqual(sum(g["counts"].values()), 0)
    self.assertEqual(g["headless"]["total"], 0)

  def test_subagent_is_not_an_agent(self):
    recs = [agent("p", "running", "@1"),
            agent("s1", "running", "@1", parent="p"),
            agent("s2", "idle", "@1", parent="p")]
    g = state.global_rollup(recs)
    self.assertEqual(g["total"], 1)
    self.assertEqual(g["counts"]["running"], 1)
    self.assertEqual(g["subagents"], 2)
    w = state.window_rollup(recs)
    self.assertEqual(w["@1"]["agents"], 1)
    self.assertEqual(w["@1"]["subagents"], 2)

  def test_subagent_waiting_or_error_bubbles_to_parent(self):
    for hot in ("waiting", "error"):
      recs = [agent("p", "running", "@1"), agent("s", hot, "@1", parent="p")]
      self.assertEqual(state.window_rollup(recs)["@1"]["state"], hot)
      self.assertEqual(state.global_rollup(recs)["counts"][hot], 1)
      self.assertEqual(state.global_rollup(recs)["counts"]["running"], 0)

  def test_subagent_done_or_quiet_does_not_bubble(self):
    for calm in ("done", "quiet", "idle", "spawned"):
      recs = [agent("p", "running", "@1"), agent("s", calm, "@1", parent="p")]
      self.assertEqual(state.window_rollup(recs)["@1"]["state"], "running")
      self.assertEqual(state.global_rollup(recs)["counts"]["running"], 1)

  def test_a_failed_subagent_does_not_pin_a_finished_parent(self):
    # a waiting one is alive and needs the user, so it lifts a done or idle parent (test_delegating)
    for parent, hots in (("done", ["error"]), ("idle", ["error"]), ("error", ["waiting", "error"])):
      for hot in hots:
        recs = [agent("p", parent, "@1"), agent("s", hot, "@1", parent="p")]
        want = parent
        self.assertEqual(state.window_rollup(recs)["@1"]["state"], want, (parent, hot))
        self.assertEqual(state.global_rollup(recs)["counts"][want], 1, (parent, hot))
        self.assertEqual(state.effective_state(recs[0], recs[1:]), want)

  def test_subagent_lifts_every_active_parent(self):
    for parent in ACTIVE:
      p = agent("p", parent)
      self.assertEqual(state.effective_state(p, [agent("s", "error", parent="p")]),
                       state.most_urgent([parent, "error"]), parent)

  def test_no_pane_counts_as_headless(self):
    recs = [agent("n", "waiting", "@1", pane=None), agent("e", "running", "@1", pane=""),
            agent("ok", "running", "@1")]
    g = state.global_rollup(recs)
    self.assertEqual((g["total"], g["headless"]["total"]), (1, 2))
    self.assertEqual(state.window_rollup(recs)["@1"]["agents"], 1)
    self.assertIsNone(state.reap_reason(recs[0], pane_alive=False))

  def test_effective_state(self):
    p = agent("p", "running")
    self.assertEqual(state.effective_state(p, [agent("s", "waiting", parent="p")]), "waiting")
    self.assertEqual(state.effective_state(p, []), "running")
    self.assertEqual(state.effective_state(agent("p", "idle"),
                                           [agent("s", "error", parent="p")]), "idle")

  def test_subagents_in_other_window_still_roll_to_parent_window(self):
    recs = [agent("p", "running", "@1"), agent("s", "waiting", "@2", parent="p")]
    w = state.window_rollup(recs)
    self.assertEqual(w["@1"]["state"], "waiting")
    self.assertNotIn("@2", w)

  def test_orphan_subagent_ignored(self):
    recs = [agent("s", "waiting", "@1", parent="gone")]
    self.assertEqual(state.global_rollup(recs)["total"], 0)
    self.assertEqual(state.global_rollup(recs)["subagents"], 0)
    self.assertEqual(state.window_rollup(recs), {})

  def test_headless_grouped_separately(self):
    recs = [agent("1", "running", "@1"),
            agent("h1", "running", headless=True, pane=None),
            agent("h2", "error", headless=True, pane=None)]
    g = state.global_rollup(recs)
    self.assertEqual(g["total"], 1)
    self.assertEqual(g["counts"]["error"], 0)
    self.assertEqual(g["headless"]["total"], 2)
    self.assertEqual(g["headless"]["counts"]["running"], 1)
    self.assertEqual(g["headless"]["counts"]["error"], 1)
    self.assertEqual(g["headless"]["state"], "error")
    self.assertEqual(g["state"], "running")
    self.assertEqual(list(state.window_rollup(recs)), ["@1"])

  def test_headless_with_window_still_not_on_a_tab(self):
    recs = [agent("h", "waiting", "@1", headless=True)]
    self.assertEqual(state.window_rollup(recs), {})

  def test_headless_subagent_counts_under_headless_parent(self):
    recs = [agent("h", "running", headless=True),
            agent("s", "running", parent="h")]
    g = state.global_rollup(recs)
    self.assertEqual(g["total"], 0)
    self.assertEqual(g["headless"]["total"], 1)
    self.assertEqual(g["headless"]["subagents"], 1)
    self.assertEqual(g["subagents"], 0)

  def test_children_map(self):
    recs = [agent("p", "running"), agent("s", "idle", parent="p")]
    kids = state.children(recs)
    self.assertEqual([k["id"] for k in kids["p"]], ["s"])

  def test_nested_subagent_counts_under_root(self):
    recs = [agent("p", "running", "@1"), agent("s", "running", parent="p"),
            agent("g", "waiting", parent="s")]
    self.assertEqual(state.global_rollup(recs)["subagents"], 2)
    self.assertEqual(state.window_rollup(recs)["@1"]["state"], "waiting")

  def test_event_without_ts_rejected(self):
    with self.assertRaises(ValueError):
      state.apply_event(None, {"id": "a", "event": "spawn"})


class ReapTest(unittest.TestCase):
  def test_dead_pid(self):
    self.assertEqual(state.reap_reason(agent("1", "running"), pid_alive=False), "dead_pid")
    self.assertIsNone(state.reap_reason(agent("1", "running"), pid_alive=True))

  def test_pane_gone(self):
    self.assertEqual(state.reap_reason(agent("1", "running"), pane_alive=False), "pane_gone")
    self.assertIsNone(state.reap_reason(agent("1", "running"), pane_alive=True))

  def test_session_end(self):
    self.assertEqual(
      state.reap_reason(agent("1", "running"), pid_alive=True, pane_alive=True,
                        session_ended=True), "session_end")

  def test_unknown_facts_never_reap(self):
    self.assertIsNone(state.reap_reason(agent("1", "running")))

  def test_headless_has_no_pane_to_lose(self):
    h = agent("h", "running", headless=True, pane=None)
    self.assertIsNone(state.reap_reason(h, pane_alive=False))
    self.assertEqual(state.reap_reason(h, pid_alive=False), "dead_pid")

  def test_plan_reap_by_facts(self):
    recs = [agent("1", "running", pid=10, pane="%1"),
            agent("2", "running", pid=11, pane="%2"),
            agent("3", "running", pid=12, pane="%3")]
    out = state.plan_reap(recs, alive_pids={10, 11}, live_panes={"%1", "%3"})
    self.assertEqual(out, {"2": "pane_gone", "3": "dead_pid"})

  def test_plan_reap_an_earlier_servers_pane_is_gone_even_if_its_id_is_live(self):
    recs = [agent("1", "running", pane="%0", pid=None), agent("2", "running", pane="%0", pid=None),
            agent("3", "running", pane="%0", pid=None, parent="1")]
    out = state.plan_reap(recs, alive_pids=set(), live_panes={"%0"}, old_server={"1"})
    self.assertEqual(out, {"1": "pane_gone", "3": "parent_gone"})
    self.assertEqual(state.plan_reap(recs, alive_pids=set(), live_panes={"%0"}), {})

  def test_plan_reap_coerces_pids(self):
    recs = [agent("1", "running", pid=10), agent("2", "running", pid=11)]
    self.assertEqual(state.plan_reap(recs, alive_pids={"10", 11}), {})
    self.assertEqual(state.plan_reap(recs, alive_pids={"10"}), {"2": "dead_pid"})
    self.assertEqual(state.plan_reap(recs, alive_pids=set()),
                     {"1": "dead_pid", "2": "dead_pid"})

  def test_plan_reap_none_facts_reap_nothing(self):
    recs = [agent("1", "running", pid=10, pane="%1")]
    self.assertEqual(state.plan_reap(recs, alive_pids=None, live_panes=None), {})

  def test_plan_reap_takes_subagents_with_parent(self):
    recs = [agent("p", "running", pid=10, pane="%p"),
            agent("s", "running", pid=10, pane="%p", parent="p")]
    out = state.plan_reap(recs, alive_pids={10}, live_panes=set())
    self.assertEqual(out, {"p": "pane_gone", "s": "parent_gone"})

  def test_plan_reap_orphan_subagent(self):
    recs = [agent("s", "running", parent="nobody")]
    self.assertEqual(state.plan_reap(recs, alive_pids=None, live_panes=None),
                     {"s": "parent_gone"})

  def test_plan_reap_a_claude_record_without_a_parent_or_a_session_id(self):
    stray = agent("a5681ff5a3570ab45", "idle", pid=10, pane="%1", source="claude")
    recs = [stray, agent("d1caab61-a43b-4e55-8e2e-846c604fa6a7", "idle", pid=10, pane="%1", source="claude"),
            agent("a5681ff5a3570ab46", "running", pid=10, pane="%1", source="claude",
                  parent="d1caab61-a43b-4e55-8e2e-846c604fa6a7"),
            agent("my-job", "running", pid=10, pane="%1", source="pulse"),
            agent("a5681ff5a3570ab47", "running", pid=10, pane="%1")]
    self.assertEqual(state.plan_reap(recs, alive_pids={10}, live_panes={"%1"}),
                     {"a5681ff5a3570ab45": "no_session"})
    self.assertEqual(state.plan_reap([stray]), {"a5681ff5a3570ab45": "no_session"})

  def test_subagent_pid_not_checked(self):
    recs = [agent("p", "running", pid=10, pane="%p"),
            agent("s", "running", pid=99, pane="%p", parent="p")]
    self.assertEqual(state.plan_reap(recs, alive_pids={10}, live_panes={"%p"}), {})


class RunSinceTest(unittest.TestCase):
  def run_events(self, *events, **kw):
    r = kw.get("rec")
    for e in events:
      status, r = state.apply_event(r, e)
      self.assertNotEqual(status, "ignored", e)
    return r

  def test_set_on_entering_running_or_spawned(self):
    for s in (None, "idle", "done", "error"):
      before = rec(s, 50.0) if s else None
      _, r = state.apply_event(before, ev("prompt", ts=200))
      self.assertEqual(r["run_since"], 200.0, s)
    _, r = state.apply_event(rec("idle", 50.0), ev("spawn", ts=200))
    self.assertEqual((r["state"], r["run_since"]), ("spawned", 200.0))

  def test_set_when_reviving_from_a_tombstone(self):
    gone = {"id": "a", "state": "gone", "ts": 50.0}
    _, r = state.apply_event(gone, ev("spawn", ts=200))
    self.assertEqual(r["run_since"], 200.0)

  def test_kept_while_the_run_stays_active(self):
    r = self.run_events(ev("prompt", ts=100), ev("tool_start", ts=110, tool_id="t1", tool="Bash"),
                        ev("tool_end", ts=120, tool_id="t1"), ev("prompt", ts=130))
    self.assertEqual(r["run_since"], 100.0)

  def test_kept_across_a_permission_wait(self):
    r = self.run_events(ev("prompt", ts=100),
                        ev("tool_start", ts=110, tool_id="t1", tool="Bash"),
                        ev("wait", ts=111, tool_id="t1", tool="Bash"))
    self.assertEqual((r["state"], r["run_since"]), ("waiting", 100.0))
    r = self.run_events(ev("tool_end", ts=160, tool_id="t1"), rec=r)
    self.assertEqual((r["state"], r["run_since"]), ("running", 100.0))

  def test_kept_into_done(self):
    r = self.run_events(ev("prompt", ts=100), ev("done", ts=140))
    self.assertEqual((r["state"], r["run_since"]), ("done", 100.0))

  def test_reset_by_a_new_run_after_done_or_error(self):
    for end in ("done", "error"):
      r = self.run_events(ev("prompt", ts=100), ev(end, ts=140), ev("prompt", ts=300))
      self.assertEqual(r["run_since"], 300.0, end)

  def test_not_kept_outside_a_run(self):
    for end in ("error", "interrupt"):
      r = self.run_events(ev("prompt", ts=100), ev(end, ts=140))
      self.assertNotIn("run_since", r, end)
    # a wait from idle starts no run; a later done must not inherit an old one
    r = self.run_events(ev("prompt", ts=100), ev("interrupt", ts=140), ev("wait", ts=300))
    self.assertNotIn("run_since", r)

  def test_expired_compaction_to_idle_drops_it(self):
    r = self.run_events(ev("compact", ts=100, tool="compacting"), rec=rec("idle", 50.0))
    self.assertEqual(r["run_since"], 100.0)
    self.assertEqual(r["resume"], "idle")
    out = state.derive_quiet(r, 100 + state.COMPACT_MAX + 1)
    self.assertEqual(out["state"], "idle")
    self.assertNotIn("run_since", out)

  def test_quiet_gap_does_not_restart_the_run(self):
    # running@100, quiet@400 (derived), running@500, done@520: one run of 420 s
    from swarmdeck import alert, config
    r = self.run_events(ev("prompt", ts=100, pane="%3"))
    q = state.derive_quiet(r, 700)
    self.assertEqual((q["state"], q["state_since"], q["run_since"]), ("quiet", 400.0, 100.0))
    resumed = self.run_events(ev("prompt", ts=500), rec=q)
    self.assertEqual((resumed["state"], resumed["run_since"]), ("running", 100.0))
    done = self.run_events(ev("done", ts=520), rec=resumed)
    a = alert.decide(resumed, done, config.Settings(), 521)
    self.assertEqual((a.state, a.duration), ("done", 420.0))

  def test_events_cannot_set_run_since_or_alerted(self):
    marker = {"state": "done", "since": 1.0}
    r = self.run_events(ev("prompt", ts=100, run_since=1.0, alerted=marker))
    self.assertEqual(r["run_since"], 100.0)
    self.assertNotIn("alerted", r)
    r = self.run_events(ev("prompt", ts=150, run_since=1.0, alerted=marker), rec=r)
    self.assertEqual(r["run_since"], 100.0)
    stored = dict(r, alerted={"state": "waiting", "since": 9.0})
    r = self.run_events(ev("tool_start", ts=160, alerted=marker, tool_id="x"), rec=stored)
    self.assertEqual(r["alerted"], {"state": "waiting", "since": 9.0})


class RunEstimateTest(unittest.TestCase):
  KEYS = ("estimate", "milestones", "next", "est_at", "est_conf")

  def est_rec(self, s, **kw):
    r = rec(s, 50.0, run_since=10.0, estimate=40, milestones=[{"label": "a", "done": True}],
            next="go", est_at=45.0, est_conf=0.5, est={"run": 10.0, "ticks": 3, "try": 45.0})
    r.update(kw)
    return r

  def test_a_new_run_clears_the_estimate(self):
    for s in ("idle", "done", "error"):
      _, r = state.apply_event(self.est_rec(s), ev("prompt", ts=200))
      self.assertEqual(r["run_since"], 200.0, s)
      for k in self.KEYS:
        self.assertNotIn(k, r, (s, k))
      self.assertEqual(r["est"]["try"], 45.0)  # the backoff bookkeeping survives

  def test_a_spawn_clears_the_estimate(self):
    _, r = state.apply_event(self.est_rec("idle"), ev("spawn", ts=200))
    for k in self.KEYS:
      self.assertNotIn(k, r, k)

  def test_the_same_run_keeps_the_estimate(self):
    for s in ("running", "waiting", "quiet"):
      _, r = state.apply_event(self.est_rec(s), ev("tool_start", ts=200, tool_id="t"))
      self.assertEqual((r["run_since"], r["estimate"], r["next"]), (10.0, 40, "go"), s)
    _, r = state.apply_event(self.est_rec("running"), ev("done", ts=200))
    self.assertEqual((r["state"], r["estimate"], r["est_conf"]), ("done", 40, 0.5))

  def test_events_cannot_set_what_the_estimator_owns(self):
    reserved = dict(milestones=["x"], next="n", est_at=1.0, est_conf=1.0, est={"final": 1.0})
    r = self.run_events_(ev("prompt", ts=100, **reserved))
    for k in reserved:
      self.assertNotIn(k, r, k)
    stored = self.est_rec("running")
    r = self.run_events_(ev("tool_start", ts=200, tool_id="t", **reserved), rec=stored)
    self.assertEqual((r["next"], r["milestones"], r["est_at"], r["est_conf"], r["est"]),
                     ("go", [{"label": "a", "done": True}], 45.0, 0.5,
                      {"run": 10.0, "ticks": 3, "try": 45.0}))

  def test_swd_emit_may_still_report_an_estimate(self):
    # spec R12: anything can report progress or an estimate through `swd emit`
    r = self.run_events_(ev("prompt", ts=100, estimate=55))
    self.assertEqual(r["estimate"], 55)
    r = self.run_events_(ev("tool_start", ts=110, tool_id="t", estimate=60), rec=r)
    self.assertEqual(r["estimate"], 60)
    r = self.run_events_(ev("done", ts=120), ev("prompt", ts=200), rec=r)
    self.assertNotIn("estimate", r)  # a new run still starts clean

  def run_events_(self, *events, **kw):
    r = kw.get("rec")
    for e in events:
      status, r = state.apply_event(r, e)
      self.assertNotEqual(status, "ignored", e)
    return r


if __name__ == "__main__":
  unittest.main()


class LoopTest(unittest.TestCase):
  def start(self, r, fp, ts):
    return state.apply_event(r, {"id": "a", "event": "tool_start", "ts": ts, "tool": "Bash",
                                 "tool_id": "t%d" % ts, "fp": fp})[1]

  def test_the_same_call_three_times_in_a_row_is_a_loop(self):
    r = state.apply_event(None, {"id": "a", "event": "prompt", "ts": 1.0})[1]
    r = self.start(r, "x", 2.0)
    r = self.start(r, "x", 3.0)
    self.assertNotIn("loop", r)
    r = self.start(r, "x", 4.0)
    self.assertEqual(r["loop"], 3)
    r = self.start(r, "x", 5.0)
    self.assertEqual(r["loop"], 4)
    r = self.start(r, "y", 6.0)
    self.assertNotIn("loop", r)
    self.assertEqual(r["fp_rep"], 1)

  def test_a_new_run_forgets_the_loop(self):
    r = state.apply_event(None, {"id": "a", "event": "prompt", "ts": 1.0})[1]
    for ts in (2.0, 3.0, 4.0):
      r = self.start(r, "x", ts)
    r = state.apply_event(r, {"id": "a", "event": "done", "ts": 5.0})[1]
    r = state.apply_event(r, {"id": "a", "event": "prompt", "ts": 6.0})[1]
    for k in ("loop", "fp_last", "fp_rep"):
      self.assertNotIn(k, r)

  def test_an_event_cannot_set_the_loop_fields(self):
    r = state.apply_event(None, {"id": "a", "event": "prompt", "ts": 1.0, "loop": 9, "drift": True})[1]
    self.assertNotIn("loop", r)
    self.assertNotIn("drift", r)
