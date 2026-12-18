import unittest

from swarmdeck import alert, config

ESC = b"\x1b"


def rec(state, since, **kw):
  r = {"id": "a1", "state": state, "state_since": float(since), "ts": float(since),
       "pane": "%3", "window": "@1", "cwd": "/home/w/devtools"}
  r.update(kw)
  return r


def S(**kw):
  return config.Settings({k: str(v) for k, v in kw.items()})


def decide(old, new, settings=None, now=None):
  now = new["state_since"] + 1 if now is None else now
  return alert.decide(old, new, settings or S(), now)


class TransitionTest(unittest.TestCase):
  def test_waiting_fires_at_once(self):
    a = decide(rec("running", 100), rec("waiting", 101))
    self.assertEqual((a.id, a.state, a.pane), ("a1", "waiting", "%3"))
    self.assertEqual(a.marker, {"state": "waiting", "since": 101.0})

  def test_waiting_from_nothing_fires(self):
    self.assertEqual(decide(None, rec("waiting", 101)).state, "waiting")

  def test_waiting_from_gone_tombstone_fires(self):
    old = {"id": "a1", "state": "gone", "ts": 50.0}
    self.assertEqual(decide(old, rec("waiting", 101)).state, "waiting")

  def test_error_always_fires(self):
    a = decide(rec("running", 100), rec("error", 101))
    self.assertEqual(a.state, "error")

  def test_done_over_threshold_fires(self):
    a = decide(rec("running", 100), rec("done", 140))
    self.assertEqual(a.state, "done")
    self.assertEqual(a.duration, 40.0)

  def test_done_under_threshold_silent(self):
    self.assertIsNone(decide(rec("running", 100), rec("done", 120)))

  def test_done_exactly_threshold_silent(self):
    self.assertIsNone(decide(rec("running", 100), rec("done", 130)))

  def test_done_threshold_is_a_setting(self):
    self.assertEqual(decide(rec("running", 100), rec("done", 120), S(alert_done_min=10)).state,
                     "done")
    self.assertIsNone(decide(rec("running", 100), rec("done", 140), S(alert_done_min=60)))

  def test_done_uses_run_since_when_present(self):
    old = rec("running", 190, run_since=100.0)
    self.assertEqual(decide(old, rec("done", 200, run_since=100.0)).duration, 100.0)

  def test_done_with_unknown_start_silent(self):
    self.assertIsNone(decide(None, rec("done", 200)))

  def test_quiet_never_by_default(self):
    self.assertIsNone(decide(rec("running", 100), rec("quiet", 400)))

  def test_quiet_toggle(self):
    a = decide(rec("running", 100), rec("quiet", 400), S(alert_quiet=1))
    self.assertEqual(a.state, "quiet")

  def test_non_alert_states_never_fire(self):
    for st in ("idle", "running", "spawned", "gone"):
      self.assertIsNone(decide(rec("waiting", 100), rec(st, 200)), st)

  def test_each_tier_toggle(self):
    cases = [("waiting", "alert_waiting", rec("running", 100), rec("waiting", 101)),
             ("error", "alert_error", rec("running", 100), rec("error", 101)),
             ("done", "alert_done", rec("running", 100), rec("done", 200))]
    for st, key, old, new in cases:
      self.assertIsNotNone(decide(old, new, S()), st)
      self.assertIsNone(decide(old, new, S(**{key: 0})), st)

  def test_master_switch(self):
    self.assertIsNone(decide(rec("running", 100), rec("waiting", 101), S(alerts=0)))

  def test_state_to_other_alert_state_fires(self):
    self.assertEqual(decide(rec("waiting", 100), rec("error", 105)).state, "error")
    self.assertEqual(decide(rec("done", 100), rec("waiting", 105)).state, "waiting")

  def test_stale_transition_skipped(self):
    new = rec("waiting", 101)
    self.assertIsNone(alert.decide(rec("running", 100), new, S(), 101 + 3600))

  def test_future_state_since_does_not_block(self):
    new = rec("waiting", 101)
    self.assertIsNotNone(alert.decide(rec("running", 100), new, S(), 90))

  def test_max_age_is_a_setting(self):
    new = rec("waiting", 101)
    self.assertIsNone(alert.decide(rec("running", 100), new, S(alert_max_age=10), 101 + 11))
    self.assertIsNotNone(alert.decide(rec("running", 100), new, S(alert_max_age=10), 101 + 10))
    self.assertIsNotNone(alert.decide(rec("running", 100), new, S(alert_max_age=600), 101 + 500))

  def test_max_age_boundary_is_exactly_120(self):
    new = rec("waiting", 101)
    self.assertIsNotNone(alert.decide(rec("running", 100), new, S(), 101 + 120))
    self.assertIsNone(alert.decide(rec("running", 100), new, S(), 101 + 120.5))

  def test_done_from_waiting_or_quiet_uses_old_state_since(self):
    for old_state in ("waiting", "quiet"):
      a = decide(rec(old_state, 100), rec("done", 200))
      self.assertEqual((a.state, a.duration), ("done", 100.0), old_state)
      self.assertIsNone(decide(rec(old_state, 190), rec("done", 200)), old_state)

  def test_invalid_records_never_raise(self):
    for old, new in [(None, None), ({}, {}), (None, {"state": "waiting"}),
                     (None, {"state": "waiting", "state_since": "x"}), ("x", 1)]:
      self.assertIsNone(decide_raw(old, new))


def decide_raw(old, new):
  return alert.decide(old, new, S(), 1000.0)


class DedupeTest(unittest.TestCase):
  def test_same_state_is_not_a_transition(self):
    self.assertIsNone(decide(rec("waiting", 100), rec("waiting", 100, ts=105.0)))

  def test_marker_blocks_repeat_in_same_episode(self):
    marked = rec("waiting", 101, alerted={"state": "waiting", "since": 101.0})
    self.assertIsNone(decide(rec("running", 100), marked))
    self.assertIsNone(decide(marked, rec("waiting", 101)))

  def test_marker_on_old_record_blocks_too(self):
    old = rec("running", 100, alerted={"state": "waiting", "since": 101.0})
    self.assertIsNone(decide(old, rec("waiting", 101)))

  def test_marker_of_another_episode_does_not_block(self):
    new = rec("waiting", 201, alerted={"state": "waiting", "since": 101.0})
    self.assertIsNotNone(decide(rec("running", 200), new))

  def test_marker_of_another_state_does_not_block(self):
    new = rec("error", 201, alerted={"state": "waiting", "since": 201.0})
    self.assertIsNotNone(decide(rec("waiting", 200), new))

  def test_garbage_marker_ignored(self):
    new = rec("waiting", 101, alerted="x")
    self.assertIsNotNone(decide(rec("running", 100), new))

  def test_new_episode_after_resume_fires_again(self):
    first = decide(rec("running", 100), rec("waiting", 101))
    waiting = rec("waiting", 101, alerted=first.marker)
    resumed = rec("running", 150, alerted=first.marker)
    self.assertIsNone(alert.next_marker(resumed))
    second = decide(resumed, rec("waiting", 200, alerted=first.marker))
    self.assertEqual(second.marker, {"state": "waiting", "since": 200.0})
    self.assertEqual(alert.next_marker(waiting), first.marker)

  def test_next_marker_keeps_while_same_episode(self):
    m = {"state": "waiting", "since": 101.0}
    self.assertEqual(alert.next_marker(rec("waiting", 101, alerted=m)), m)

  def test_next_marker_set_from_alert(self):
    a = decide(rec("running", 100), rec("waiting", 101))
    self.assertEqual(alert.next_marker(rec("waiting", 101), a), a.marker)

  def test_next_marker_cleared_on_focus(self):
    m = {"state": "done", "since": 140.0}
    self.assertIsNone(alert.next_marker(rec("idle", 150, alerted=m)))

  def test_next_marker_cleared_for_new_episode_without_alert(self):
    m = {"state": "done", "since": 140.0}
    self.assertIsNone(alert.next_marker(rec("done", 300, alerted=m)))

  def test_next_marker_none_when_nothing(self):
    self.assertIsNone(alert.next_marker(rec("running", 1)))
    self.assertIsNone(alert.next_marker(None))

  def test_focus_then_new_done_fires(self):
    first = decide(rec("running", 100), rec("done", 200))
    self.assertEqual(first.marker, {"state": "done", "since": 200.0})
    stored = rec("done", 200, alerted=first.marker)
    # focus: done -> idle clears the marker
    seen = rec("idle", 210, alerted=first.marker)
    self.assertEqual(alert.next_marker(stored), first.marker)
    self.assertIsNone(alert.next_marker(seen))
    # next run on the cleared record: a fresh done alerts again with its own marker
    again = decide(rec("running", 300), rec("done", 400))
    self.assertEqual(again.marker, {"state": "done", "since": 400.0})
    self.assertEqual(alert.next_marker(rec("done", 400), again), again.marker)
    # even a stale marker from the first episode does not block the new one
    stale = rec("done", 400, alerted=first.marker)
    self.assertIsNotNone(decide(rec("running", 300), stale))


class ScopeTest(unittest.TestCase):
  def test_subagent_silent_by_default(self):
    self.assertIsNone(decide(rec("running", 100, parent="p"), rec("waiting", 101, parent="p")))
    self.assertIsNone(decide(rec("running", 100, parent="p"), rec("error", 101, parent="p")))

  def test_subagent_setting_alerts_waiting_and_error_only(self):
    s = S(alert_subagents=1)
    self.assertEqual(decide(rec("running", 100, parent="p"),
                            rec("waiting", 101, parent="p"), s).state, "waiting")
    self.assertEqual(decide(rec("running", 100, parent="p"),
                            rec("error", 101, parent="p"), s).state, "error")
    self.assertIsNone(decide(rec("running", 100, parent="p"), rec("done", 300, parent="p"), s))

  def test_subagent_done_stays_silent_even_with_the_setting(self):
    self.assertIsNone(decide(rec("running", 100, parent="p"), rec("done", 500, parent="p"),
                             S(alert_subagents=1)))

  def test_subagent_waiting_fires_with_the_setting(self):
    # the parent may bubble to waiting too and alert on its own; P2b checks the double alert
    a = decide(rec("running", 100, parent="p"), rec("waiting", 101, parent="p"),
               S(alert_subagents=1))
    self.assertEqual(a.state, "waiting")

  def test_pane_must_be_a_tmux_pane_id(self):
    for pane in (3, "3", "%", "%3;kill-server", "%3\n", "%x", "%\u0663", " %3", None, ["%3"]):
      self.assertIsNone(decide(rec("running", 100), rec("waiting", 101, pane=pane)), repr(pane))
    self.assertEqual(decide(rec("running", 100), rec("waiting", 101, pane="%12")).pane, "%12")

  def test_headless_never_alerts(self):
    self.assertIsNone(decide(rec("running", 100, headless=True),
                             rec("waiting", 101, headless=True)))
    old, new = rec("running", 100), rec("waiting", 101)
    del old["pane"], new["pane"]
    self.assertIsNone(decide(old, new))


class LookingTest(unittest.TestCase):
  def test_all_four_required(self):
    self.assertTrue(alert.looking(True, True, True, True))
    self.assertFalse(alert.looking(False, True, True, True))
    self.assertFalse(alert.looking(True, False, True, True))
    self.assertFalse(alert.looking(True, True, False, True))
    self.assertFalse(alert.looking(True, True, True, False))

  def test_tmux_flag_strings(self):
    self.assertTrue(alert.looking("1", "1", "1", "1"))
    self.assertFalse(alert.looking("1", "0", "1", "1"))
    self.assertFalse(alert.looking("", "1", "1", "1"))
    self.assertFalse(alert.looking("1", "1", "1", "0"))
    self.assertFalse(alert.looking(None, True, True, True))
    self.assertFalse(alert.looking(True, True, True, None))

  def test_client_on_another_session_is_not_looking(self):
    # focused client views session A; the pane is active in session B
    is_looking = alert.looking(pane_active="1", window_active="1", client_focused="1",
                               client_on_session="0")
    self.assertFalse(is_looking)
    a = decide(rec("running", 100), rec("waiting", 101))
    p = alert.plan(a, S(), is_looking, "xterm-256color", "", client="/dev/ttys004")
    self.assertEqual([x["op"] for x in p], ["tty", "tty"])
    self.assertEqual(p[0]["data"], b"\x07")


class SequenceTest(unittest.TestCase):
  def test_bell(self):
    self.assertEqual(alert.bell(), b"\x07")

  def test_osc9(self):
    self.assertEqual(alert.osc9("hi"), b"\x1b]9;hi\x07")

  def test_osc777(self):
    self.assertEqual(alert.osc777("swd", "hi"), b"\x1b]777;notify;swd;hi\x07")

  def test_single_passthrough_exact(self):
    self.assertEqual(alert.wrap_passthrough(alert.osc9("hi")),
                     b"\x1bPtmux;\x1b\x1b]9;hi\x07\x1b\\")

  def test_double_passthrough_exact(self):
    self.assertEqual(alert.wrap_passthrough(alert.osc9("hi"), 2),
                     b"\x1bPtmux;\x1b\x1bPtmux;\x1b\x1b\x1b\x1b]9;hi\x07\x1b\x1b\\\x1b\\")

  def test_double_is_wrap_of_wrap(self):
    seq = alert.osc777("swd", "x")
    self.assertEqual(alert.wrap_passthrough(seq, 2),
                     alert.wrap_passthrough(alert.wrap_passthrough(seq)))

  def test_depth_zero_is_raw(self):
    self.assertEqual(alert.wrap_passthrough(b"abc", 0), b"abc")

  def test_nested_detection(self):
    for t in ("tmux", "tmux-256color", "screen", "screen-256color"):
      self.assertTrue(alert.nested(t), t)
    for t in ("xterm-256color", "xterm-ghostty", "", None, "Tmux"):
      self.assertFalse(alert.nested(t), t)

  def test_sanitise_strips_controls(self):
    self.assertEqual(alert.sanitise("a\x1b]0;x\x07b\x00c\x7fd\x9be"), "a]0,xbcde")

  def test_sanitise_whitespace_controls_become_space(self):
    self.assertEqual(alert.sanitise("a\nb\tc\r\nd"), "a b c d")

  def test_sanitise_semicolons(self):
    self.assertEqual(alert.sanitise("4;50"), "4,50")

  def test_sanitise_cap(self):
    out = alert.sanitise("x" * 100, 10)
    self.assertEqual(len(out), 10)
    self.assertTrue(out.endswith("\u2026"))
    self.assertEqual(alert.sanitise("short", 10), "short")

  def test_sanitise_non_string(self):
    self.assertEqual(alert.sanitise(None), "")
    self.assertEqual(alert.sanitise(5), "5")

  def test_osc_cannot_be_broken_out_of(self):
    seq = alert.osc9("a\x1b\\\x07\x1b]52;c;evil\x07")
    self.assertEqual(seq.count(b"\x1b"), 1)
    self.assertEqual(seq.count(b"\x07"), 1)
    self.assertTrue(seq.startswith(b"\x1b]9;") and seq.endswith(b"\x07"))
    seq = alert.osc777("t\x07i;tle", "b\x07ody")
    self.assertEqual(seq.count(b"\x07"), 1)
    self.assertEqual(seq.count(b";"), 3)

  def test_utf8_body(self):
    self.assertEqual(alert.osc9("\u03c0 x"), b"\x1b]9;\xcf\x80 x\x07")


class MessageTest(unittest.TestCase):
  def a(self, state, **kw):
    r = rec("running", 100, **kw)
    n = rec(state, 200, **kw)
    return decide(r, n, S(alert_quiet=1))

  def test_wording(self):
    self.assertEqual(alert.message(self.a("waiting"), "\u03b1"), "\u03b1 devtools needs you")
    self.assertEqual(alert.message(self.a("done"), "\u03b1"), "\u03b1 devtools done")
    self.assertEqual(alert.message(self.a("error"), "\u03b1"), "\u03b1 devtools hit an error")
    self.assertEqual(alert.message(self.a("quiet"), "\u03b1"), "\u03b1 devtools went quiet")

  def test_no_face(self):
    self.assertEqual(alert.message(self.a("waiting")), "devtools needs you")

  def test_repo_prefers_repo_field_then_cwd_then_label(self):
    self.assertEqual(alert.message(self.a("done", repo="observer")), "observer done")
    self.assertEqual(alert.message(self.a("done", cwd="/x/y/", label="l")), "y done")
    r = rec("running", 100, label="fix poll")
    n = rec("done", 200, label="fix poll")
    del r["cwd"], n["cwd"]
    self.assertEqual(alert.message(decide(r, n), ""), "fix poll done")
    r, n = rec("running", 100), rec("done", 200)
    del r["cwd"], n["cwd"]
    self.assertEqual(alert.message(decide(r, n)), "agent done")

  def test_banner_cap_keeps_state_wording(self):
    m = alert.message(self.a("waiting", repo="r" * 80), "\u03b1")
    self.assertLessEqual(len(m), alert.BANNER_MAX)
    self.assertTrue(m.endswith("needs you"))
    self.assertTrue(m.startswith("\u03b1 r"))

  def test_message_sanitised(self):
    m = alert.message(self.a("done", repo="a\x1b[31m;b"), "")
    self.assertNotIn("\x1b", m)
    self.assertNotIn(";", m)


class PlanTest(unittest.TestCase):
  def setUp(self):
    self.a = decide(rec("running", 100), rec("waiting", 101))
    self.text = "\u03b1 devtools needs you"
    self.osc9 = alert.osc9(self.text)

  def plan(self, settings=None, looking=False, termname="xterm-256color"):
    return alert.plan(self.a, settings or S(), looking, termname, "\u03b1")

  def test_full_alert_default(self):
    self.assertEqual(self.plan(), [
      {"op": "tty", "pane": "%3", "data": b"\x07"},
      {"op": "tty", "pane": "%3", "data": alert.wrap_passthrough(self.osc9)},
    ])

  def test_nested_client_double_wraps(self):
    for t in ("tmux-256color", "screen-256color"):
      self.assertEqual(self.plan(termname=t)[1],
                       {"op": "tty", "pane": "%3", "data": alert.wrap_passthrough(self.osc9, 2)})

  def test_unknown_termname_single_wrap(self):
    self.assertEqual(self.plan(termname=None)[1]["data"], alert.wrap_passthrough(self.osc9))

  def test_osc777_choice(self):
    p = self.plan(S(alert_osc="777"))
    self.assertEqual(p[1]["data"], alert.wrap_passthrough(alert.osc777("swd", self.text)))
    self.assertEqual(len(p), 2)

  def test_osc_both(self):
    p = self.plan(S(alert_osc="both"))
    self.assertEqual([x["data"] for x in p[1:]], [
      alert.wrap_passthrough(self.osc9),
      alert.wrap_passthrough(alert.osc777("swd", self.text))])

  def test_bad_osc_value_falls_back_to_9(self):
    self.assertEqual(self.plan(S(alert_osc="wat"))[1]["data"], alert.wrap_passthrough(self.osc9))

  def test_bell_off(self):
    p = self.plan(S(alert_bell=0))
    self.assertEqual([x["data"] for x in p], [alert.wrap_passthrough(self.osc9)])

  def test_banner_off(self):
    self.assertEqual(self.plan(S(alert_banner=0)),
                     [{"op": "tty", "pane": "%3", "data": b"\x07"}])

  def test_both_off_is_empty(self):
    self.assertEqual(self.plan(S(alert_bell=0, alert_banner=0)), [])

  def test_looking_is_soft_message_only(self):
    self.assertEqual(self.plan(looking=True), [
      {"op": "message", "pane": "%3", "client": None, "text": self.text,
       "ms": alert.SOFT_MS}])

  def test_soft_message_carries_the_target_client(self):
    p = alert.plan(self.a, S(), True, "xterm-256color", "\u03b1", client="/dev/ttys004")
    self.assertEqual(p[0]["client"], "/dev/ttys004")

  def test_looking_with_soft_off_is_full_alert(self):
    self.assertEqual(self.plan(S(alert_soft=0), looking=True), self.plan())

  def test_soft_message_escapes_tmux_format_characters(self):
    a = decide(rec("running", 100, repo="50%#1"), rec("waiting", 101, repo="50%#1"))
    p = alert.plan(a, S(), True, "xterm-256color", "")
    self.assertEqual(p[0]["text"], "50%%##1 needs you")
    a = decide(rec("running", 100, repo="%H"), rec("waiting", 101, repo="%H"))
    self.assertEqual(alert.plan(a, S(), True)[0]["text"], "%%H needs you")
    a = decide(rec("running", 100, repo="a#b"), rec("waiting", 101, repo="a#b"))
    self.assertEqual(alert.plan(a, S(), True)[0]["text"], "a##b needs you")

  def test_soft_message_ignores_bell_and_banner_toggles(self):
    p = self.plan(S(alert_bell=0, alert_banner=0), looking=True)
    self.assertEqual([x["op"] for x in p], ["message"])

  def test_plan_for_none_is_empty(self):
    self.assertEqual(alert.plan(None, S(), False, "x", ""), [])

  def test_file_settings_end_to_end(self):
    s = config.Settings(config.parse("alert_bell=0\nalert_osc=777\n"))
    p = alert.plan(self.a, s, False, "tmux-256color", "")
    self.assertEqual(len(p), 1)
    self.assertEqual(p[0]["data"], alert.wrap_passthrough(
      alert.osc777("swd", "devtools needs you"), 2))


if __name__ == "__main__":
  unittest.main()
