import fcntl
import json
import os
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from unittest import mock

from swarmdeck import config, state, store, tmuxio
from swarmdeck.ui import app, confirm, glyphs, layout
from swarmdeck.ui.cells import Grid, width
from swarmdeck.tests.tmuxharness import start_server

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(os.path.dirname(HERE))
FIX = os.path.join(HERE, "fixtures", "ui", "sample_records.json")
SOCK = "swdtest-p3d-%d" % os.getpid()
HAVE_TMUX = shutil.which("tmux") is not None
MARK = glyphs.STRUCT["select"]
BACK = "\u2039"
TIME_FIELDS = ("ts", "state_since", "run_since", "tool_since")


def sample(shift=True):
  """The sample fixture, its timestamps moved so it is 'now' (nothing goes quiet)."""
  with open(FIX, "r", encoding="utf-8") as f:
    s = json.load(f)
  if shift:
    d = time.time() - s["now"]
    for r in s["records"]:
      for k in TIME_FIELDS:
        if k in r:
          r[k] += d
  return s


def rec(id, st="running", age=5, **kw):
  now = time.time()
  r = {"id": id, "state": st, "ts": now - age, "state_since": now - age,
       "pane": "%" + id, "window": id, "repo": "acmepc", "label": "title " + id}
  r.update(kw)
  return r


def ctx_of(records, tier="nerd", selected=None, **kw):
  return layout.Ctx(records, tier=tier, selected=selected, **kw)


class Env(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest-app")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    p = mock.patch.dict(os.environ, {"SWD_STATE_DIR": os.path.join(self.tmp, "state"),
                                     "SWD_CONFIG": os.path.join(self.tmp, "swd.conf")})
    p.start()
    self.addCleanup(p.stop)

  def save(self, records):
    for r in records:
      store.save(r)


def tick():
  """File times move in kernel ticks, up to 10 ms apart: wait one out, so that the next write
  shows as a change."""
  time.sleep(0.02)


# ---------- pure state transitions ----------

S = app.State


class NormalizeTest(unittest.TestCase):
  def test_keeps_a_selection_that_still_exists(self):
    self.assertEqual(app.normalize(S("b", True), ["a", "b", "c"], ["a", "b", "c"]), S("b", True))

  def test_defaults_to_the_first_agent(self):
    self.assertEqual(app.normalize(S(None, False), ["a", "b"], []), S("a", False))

  def test_a_vanished_selection_falls_to_the_same_position(self):
    self.assertEqual(app.normalize(S("b", False), ["a", "c", "d"], ["a", "b", "c", "d"]), S("c", False))
    self.assertEqual(app.normalize(S("d", False), ["a", "c"], ["a", "c", "d"]), S("c", False))

  def test_a_vanished_selection_with_no_history_takes_the_first(self):
    self.assertEqual(app.normalize(S("zzz", True), ["a", "b"], None), S("a", True))

  def test_no_agents_clears_selection_and_detail(self):
    self.assertEqual(app.normalize(S("a", True), [], ["a"]), S(None, False))


class ReduceTest(unittest.TestCase):
  IDS = ["a", "b", "c", "d", "e", "f", "g", "h"]

  def step(self, st, ev, mode="popup", ids=None):
    return app.reduce(st, ids or self.IDS, ev, mode)

  def test_down_up_and_vim_keys(self):
    self.assertEqual(self.step(S("a", False), ("key", "down")), (S("b", False), None))
    self.assertEqual(self.step(S("a", False), ("key", "j")), (S("b", False), None))
    self.assertEqual(self.step(S("b", False), ("key", "up")), (S("a", False), None))
    self.assertEqual(self.step(S("b", False), ("key", "k")), (S("a", False), None))

  def test_movement_stops_at_the_ends(self):
    self.assertEqual(self.step(S("a", False), ("key", "up"))[0], S("a", False))
    self.assertEqual(self.step(S("h", False), ("key", "down"))[0], S("h", False))

  def test_home_end_and_pages(self):
    self.assertEqual(self.step(S("d", False), ("key", "home"))[0].selected, "a")
    self.assertEqual(self.step(S("d", False), ("key", "g"))[0].selected, "a")
    self.assertEqual(self.step(S("d", False), ("key", "end"))[0].selected, "h")
    self.assertEqual(self.step(S("d", False), ("key", "G"))[0].selected, "h")
    self.assertEqual(self.step(S("a", False), ("key", "pgdn"))[0].selected, "f")
    self.assertEqual(self.step(S("h", False), ("key", "pgup"))[0].selected, "c")

  def test_wheel_moves_the_selection(self):
    self.assertEqual(self.step(S("c", False), ("wheel", 1))[0].selected, "d")
    self.assertEqual(self.step(S("c", False), ("wheel", -1))[0].selected, "b")

  def test_the_detail_follows_the_selection(self):
    self.assertEqual(self.step(S("a", True), ("key", "down"))[0], S("b", True))

  def test_space_toggles_the_detail_in_the_popup(self):
    self.assertEqual(self.step(S("a", False), ("key", "space")), (S("a", True), None))
    self.assertEqual(self.step(S("a", True), ("key", "space")), (S("a", False), None))

  def test_right_opens_and_left_closes(self):
    self.assertEqual(self.step(S("a", False), ("key", "right"))[0], S("a", True))
    self.assertEqual(self.step(S("a", True), ("key", "left"))[0], S("a", False))
    self.assertEqual(self.step(S("a", False), ("key", "l"))[0], S("a", True))
    self.assertEqual(self.step(S("a", True), ("key", "h"))[0], S("a", False))

  def test_the_cli_always_shows_the_detail_so_space_does_nothing(self):
    self.assertEqual(self.step(S("a", False), ("key", "space"), "cli"), (S("a", False), None))
    self.assertEqual(self.step(S("a", False), ("key", "right"), "cli"), (S("a", False), None))

  def test_enter_jumps_to_the_selected_agent(self):
    self.assertEqual(self.step(S("c", False), ("key", "enter")), (S("c", False), ("jump", "c")))
    self.assertEqual(self.step(S("c", True), ("key", "enter"))[1], ("jump", "c"))

  def test_quit_keys(self):
    for k in ("q", "esc", "ctrl-c"):
      self.assertEqual(self.step(S("a", False), ("key", k))[1], ("quit",), k)
    for k in ("q", "ctrl-c"):
      self.assertEqual(self.step(S("a", True), ("key", k))[1], ("quit",), k)
    self.assertEqual(self.step(S("a", False), ("eof",))[1], ("quit",))

  def test_esc_closes_an_open_drill_in_first(self):
    self.assertEqual(self.step(S("a", True), ("key", "esc")), (S("a", False), None))
    self.assertEqual(self.step(S("a", True), ("key", "esc"), "cli")[1], ("quit",))

  def test_toggle_keys(self):
    self.assertEqual(self.step(S("a", False), ("key", "e"))[1], ("toggle", "est"))
    self.assertEqual(self.step(S("a", False), ("key", "b"))[1], ("toggle", "bell"))

  def test_a_link_is_followed_and_changes_nothing_else(self):
    st = S("a", True)
    self.assertEqual(self.step(st, ("url", "https://x/")), (st, ("url", "https://x/")))
    asked = st._replace(confirm=confirm.Confirm("t", "Sure?", [], ("yes",)))
    self.assertEqual(self.step(asked, ("url", "https://x/")), (st, None))  # a question comes first

  def test_redraw_and_unknown_keys_change_nothing(self):
    self.assertEqual(self.step(S("a", False), ("key", "ctrl-l")), (S("a", False), ("redraw",)))
    self.assertEqual(self.step(S("a", False), ("key", "z")), (S("a", False), None))
    self.assertEqual(self.step(S("a", False), ("resize",)), (S("a", False), None))

  def test_no_agents(self):
    self.assertEqual(app.reduce(S(None, False), [], ("key", "down"), "popup"), (S(None, False), None))
    self.assertEqual(app.reduce(S(None, False), [], ("key", "enter"), "popup"), (S(None, False), None))
    self.assertEqual(app.reduce(S(None, False), [], ("key", "space"), "popup"), (S(None, False), None))
    self.assertEqual(app.reduce(S(None, False), [], ("key", "q"), "popup")[1], ("quit",))
    self.assertEqual(app.reduce(S(None, False), [], ("key", "e"), "popup")[1], ("toggle", "est"))

  def test_a_selection_outside_the_list_starts_from_the_top(self):
    self.assertEqual(self.step(S("gone", False), ("key", "down"))[0].selected, "a")

  def test_semantic_mouse_events(self):
    self.assertEqual(self.step(S("a", False), ("pick", "d")), (S("d", False), ("jump", "d")))
    self.assertEqual(self.step(S("a", False), ("open", "d")), (S("d", True), None))
    self.assertEqual(self.step(S("a", False), ("open", "d"), "cli"), (S("d", False), None))
    self.assertEqual(self.step(S("a", True), ("back",))[0], S("a", False))
    self.assertEqual(self.step(S("a", False), ("toggle", "bell"))[1], ("toggle", "bell"))


  def test_an_agent_without_a_pane_opens_where_another_jumps(self):
    step = lambda st, ev, mode="popup": app.reduce(st, self.IDS, ev, mode, still={"c"})
    self.assertEqual(step(S("c", False), ("key", "enter")), (S("c", True), None))
    self.assertEqual(step(S("c", True), ("key", "enter")), (S("c", True), None))
    self.assertEqual(step(S("a", False), ("pick", "c")), (S("c", True), None))
    self.assertEqual(step(S("a", False), ("pick", "c"), "cli"), (S("c", False), None))
    self.assertEqual(step(S("a", False), ("key", "enter")), (S("a", False), ("jump", "a")))


# ---------- hit testing ----------

def rendered(ctx, mode, w, h):
  body = layout.popup_body(ctx, w, h) if mode == "popup" else layout.cli_body(ctx, w, h)
  return ["".join(r[0] for r in l.r) for l in body]


class FrameTest(unittest.TestCase):
  def check_rows(self, ctx, mode, w, h):
    frame = app.frame_of(ctx, mode, w, h)
    lines = [l[:frame_x(mode, w)] for l in rendered(ctx, mode, w, h)]
    seen = set()
    for a in ctx.agents:
      y = next((y for y, text in enumerate(lines) if a.title[:12] in text), None)
      if y is not None:
        self.assertEqual(frame.rows[y][0], a.id, (mode, w, h, y))
        seen.add(a.id)
    return frame, seen

  def test_every_visible_title_row_maps_to_its_agent(self):
    s = sample()
    for mode, w, h in (("popup", 62, 28), ("popup", 62, 23), ("cli", 132, 30), ("cli", 80, 30)):
      for sel in ("swd-emit", "weekly-summary", "gizmos-port"):
        ctx = layout.Ctx(s["records"], facts=s["facts"], now=s["now"] + 0, selected=sel, open=False)
        frame, seen = self.check_rows(ctx, mode, w, h)
        self.assertIn(sel, seen, (mode, w, h, sel))

  def test_scrolled_long_list(self):
    recs = [rec("a%02d" % i, "running", age=5 + i, label="%02d agent number" % i) for i in range(14)]
    for sel in ("a00", "a07", "a13"):
      ctx = ctx_of(recs, selected=sel)
      frame, seen = self.check_rows(ctx, "popup", 62, 23)
      self.assertIn(sel, seen)
      self.assertGreater(len(seen), 3)

  def test_detail_open_has_back_rows_and_no_list_rows(self):
    s = sample()
    ctx = layout.Ctx(s["records"], facts=s["facts"], now=s["now"], selected="swd-emit", open=True)
    frame = app.frame_of(ctx, "popup", 62, 28)
    self.assertEqual(len(frame.back), 2)
    lines = rendered(ctx, "popup", 62, 28)
    for y in frame.back:
      self.assertIn(BACK if y == min(frame.back) else "", lines[y])
    waiting = list(frame.rows)
    self.assertTrue(all(y < min(frame.back) for y in waiting))  # only the strip rows

  def test_strip_rows_pick_the_waiting_agent(self):
    s = sample()
    ctx = layout.Ctx(s["records"], facts=s["facts"], now=s["now"], selected="swd-emit")
    frame = app.frame_of(ctx, "popup", 62, 28)
    strip_y = len(layout.header(ctx, 62)) + 1
    self.assertEqual(frame.rows[strip_y][0], "gizmos-port")

  def test_cli_wide_clicks_right_of_the_list_miss(self):
    s = sample()
    ctx = layout.Ctx(s["records"], facts=s["facts"], now=s["now"], selected="swd-emit")
    frame = app.frame_of(ctx, "cli", 132, 30)
    y = next(y for y, hit in frame.rows.items() if hit[0] == "swd-emit")
    self.assertEqual(app.click_event(frame, 3, y), ("pick", "swd-emit"))
    self.assertEqual(app.click_event(frame, 20, y), ("open", "swd-emit"))
    self.assertIsNone(app.click_event(frame, layout.LIST_W + 5, y))

  def test_a_tap_on_the_face_jumps_and_elsewhere_opens(self):
    s = sample()
    ctx = layout.Ctx(s["records"], facts=s["facts"], now=s["now"], selected="swd-emit")
    frame = app.frame_of(ctx, "popup", 56, 18)
    ys = [y for y, hit in frame.rows.items() if hit[0] == "swd-emit"]
    self.assertTrue(ys)
    for y in ys:
      self.assertEqual(app.click_event(frame, 1, y), ("pick", "swd-emit"))
      self.assertEqual(app.click_event(frame, layout.JUMP_X - 1, y), ("pick", "swd-emit"))
      self.assertEqual(app.click_event(frame, layout.JUMP_X, y), ("open", "swd-emit"))
      self.assertEqual(app.click_event(frame, 40, y), ("open", "swd-emit"))

  def test_a_strip_jumps_wherever_it_is_tapped(self):
    s = sample()
    ctx = layout.Ctx(s["records"], facts=s["facts"], now=s["now"], selected="swd-emit")
    frame = app.frame_of(ctx, "popup", 56, 18)
    strip_y = len(layout.header(ctx, 56)) + 1
    self.assertEqual(app.click_event(frame, 40, strip_y), ("pick", "gizmos-port"))

  def test_the_drill_in_heading_face_jumps_and_the_rest_goes_back(self):
    s = sample()
    ctx = layout.Ctx(s["records"], facts=s["facts"], now=s["now"], selected="swd-emit", open=True)
    frame = app.frame_of(ctx, "popup", 56, 18)
    top = min(frame.back)
    self.assertEqual(app.click_event(frame, 3, top), ("pick", "swd-emit"))
    self.assertEqual(app.click_event(frame, 20, top), ("back",))
    self.assertEqual(app.click_event(frame, 1, top + 1), ("back",))

  def test_a_narrow_cli_uses_the_compact_frame(self):
    s = sample()
    ctx = layout.Ctx(s["records"], facts=s["facts"], now=s["now"], selected="swd-emit", open=True)
    frame = app.frame_of(ctx, "cli", 70, 24)
    self.assertEqual(len(frame.back), 2)

  def test_toggle_spans_cover_the_pills(self):
    s = sample()
    for tier, w in (("nerd", 62), ("plain", 62)):
      ctx = layout.Ctx(s["records"], facts=s["facts"], tier=tier, now=s["now"], selected="swd-emit")
      frame = app.frame_of(ctx, "popup", w, 28)
      foot = rendered(ctx, "popup", w, 28)[-1]
      spans = {k: (x0, x1) for x0, x1, k in frame.toggles}
      self.assertEqual(set(spans), {"est", "bell", "faces"}, tier)
      x0, x1 = spans["est"]
      self.assertIn("est" if tier == "plain" else glyphs.glyph("estimator", tier), foot[x0:x1])
      x0, x1 = spans["bell"]
      self.assertIn("bell", foot[x0:x1])
      self.assertEqual(app.click_event(frame, spans["bell"][0], 27), ("toggle", "bell"))
      self.assertEqual(app.click_event(frame, spans["est"][1] - 1, 27), ("toggle", "est"))

  def test_click_elsewhere_is_nothing(self):
    s = sample()
    ctx = layout.Ctx(s["records"], facts=s["facts"], now=s["now"], selected="swd-emit")
    frame = app.frame_of(ctx, "popup", 62, 28)
    self.assertIsNone(app.click_event(frame, 0, 0))
    self.assertIsNone(app.click_event(frame, 61, 27))
    self.assertIsNone(app.click_event(frame, -1, 5))

  def test_a_link_wins_over_the_row_it_is_on(self):
    pr = "https://example.invalid/pull/7"
    ctx = ctx_of([rec("1", pr=7, pr_url=pr)], selected="1")
    ctx.open = True
    fr = app.frame_of(ctx, "popup", 62, 24)
    grid = Grid.from_lines(layout.popup_body(ctx, 62, 24), 62, 24)
    at = [(x, y) for y in range(24) for x in range(62) if grid.cell(x, y).link]
    self.assertEqual({grid.cell(x, y).link for x, y in at}, {pr})
    self.assertIn("#7", "".join(grid.cell(x, y).ch for x, y in at))
    (x0, y), (x1, _) = at[0], at[-1]
    self.assertEqual(app.click_event(fr, x0, y, grid), ("url", pr))
    self.assertEqual(app.click_event(fr, x1, y, grid), ("url", pr))
    self.assertIsNone(app.click_event(fr, x0, y, grid, held=True))
    for x in (x0 - 1, x1 + 1):
      self.assertEqual(app.click_event(fr, x, y, grid), ("back",))
    self.assertIsNone(app.click_event(fr, 500, 500, grid))

  def test_back_click(self):
    s = sample()
    ctx = layout.Ctx(s["records"], facts=s["facts"], now=s["now"], selected="swd-emit", open=True)
    frame = app.frame_of(ctx, "popup", 62, 28)
    self.assertEqual(app.click_event(frame, 10, min(frame.back)), ("back",))

  def test_no_agents_has_no_rows(self):
    ctx = ctx_of([], selected=None)
    frame = app.frame_of(ctx, "popup", 62, 28)
    self.assertEqual(frame.rows, {})


class HeadlessRowsTest(Env):
  """Headless agents sit after the others in one cursor order."""

  def setUp(self):
    super().setUp()
    self.save([rec("t%d" % i, "running", age=5 + i, label="tab agent %d" % i) for i in range(4)]
              + [rec("h%d" % i, "running", age=50 + i, label="headless run %d" % i, headless=True, pane=None,
                     source="claude", model="opus") for i in range(8)])

  def dash(self, mode, w, h):
    d = app.Dash(mode, tier="plain")
    d.refresh(force=True)
    d.view(w, h)
    return d

  def test_the_cursor_reaches_every_one_and_the_list_follows(self):
    for mode, w, h in (("popup", 56, 20), ("cli", 132, 26), ("cli", 70, 24)):
      d = self.dash(mode, w, h)
      self.assertEqual(len(d.ids), 12)
      self.assertEqual([i[0] for i in d.ids], ["t"] * 4 + ["h"] * 8)
      for i, agent in enumerate(d.ids):
        rows = d.view(w, h).grid.rows()
        self.assertEqual(d.state.selected, agent)
        title = d.view(w, h).ctx.agent(agent).title
        marked = [r for r in rows if MARK in r and title in r]
        self.assertTrue(marked, (mode, agent, rows))
        d.apply(("key", "down"), w)
      self.assertEqual(d.state.selected, d.ids[-1])
      d.apply(("key", "home"), w)
      self.assertEqual(d.state.selected, d.ids[0])

  def test_every_visible_row_answers_a_click(self):
    for mode, w, h in (("popup", 56, 20), ("cli", 132, 26)):
      d = self.dash(mode, w, h)
      for sel in d.ids:
        d.state = S(sel, False)
        view = d.view(w, h)
        frame = app.frame_of(view.ctx, mode, w, h)
        rows, hit = view.grid.rows(), set()
        for y, row in enumerate(rows):
          a = next((a for a in view.ctx.order if a.title in row[:layout.LIST_W]), None)
          if a:
            hit.add(a.id)
            self.assertEqual(app.click_event(frame, 20, y), ("open", a.id))
            self.assertEqual(app.click_event(frame, 1, y), ("open" if a.id[0] == "h" else "pick", a.id))
        self.assertIn(sel, hit)

  def test_enter_and_click_open_the_drill_in(self):
    for ev in (("key", "enter"), ("open", "h3"), ("pick", "h3")):
      d = self.dash("popup", 56, 20)
      d.state = S("h3", False)
      self.assertIsNone(d.apply(ev, 56))
      self.assertEqual(d.state, S("h3", True))
      view = d.view(56, 20)
      text = "\n".join(view.grid.rows())
      self.assertIn("headless run 3", text)
      self.assertIn("opus", text)
      frame = app.frame_of(view.ctx, "popup", 56, 20)
      self.assertEqual(app.click_event(frame, 1, min(frame.back)), ("back",))

  def test_the_wide_layout_shows_its_detail(self):
    d = self.dash("cli", 132, 26)
    d.state = S("h3", False)
    self.assertIn("opus", "\n".join(r[layout.LIST_W:] for r in d.view(132, 26).grid.rows()))

  def test_a_long_family_does_not_hide_its_own_head(self):
    subs = [rec("s%02d" % i, "running", parent="t3", label="sub %d" % i) for i in range(30)]
    self.save(subs)
    d = self.dash("popup", 56, 20)
    for sel in ("t3", "h0", "h7"):
      d.state = S(sel, False)
      self.assertTrue(any(MARK in r for r in d.view(56, 20).grid.rows()), sel)


class BackgroundJumpTest(unittest.TestCase):
  REC = {"id": "x", "source": "claude", "bg": "54d47e0c"}

  def test_without_a_pane_it_is_attached_in_a_new_window(self):
    with mock.patch("swarmdeck.bg_claude.attach", return_value=True) as attach:
      self.assertTrue(app.jump(self.REC, popup=True))
    attach.assert_called_once()
    self.assertEqual(attach.call_args[1]["popup"], True)

  def test_with_a_pane_it_is_a_plain_jump(self):
    ok = mock.Mock(return_value=mock.Mock(returncode=0))
    with mock.patch("swarmdeck.bg_claude.attach") as attach, \
        mock.patch.dict(os.environ, {"TMUX": "/tmp/s,1,0"}):
      self.assertTrue(app.jump(dict(self.REC, pane="%1"), run=ok))
      attach.assert_not_called()

  def test_a_pane_that_has_just_closed_attaches_again(self):
    gone = mock.Mock(return_value=mock.Mock(returncode=1))
    with mock.patch("swarmdeck.bg_claude.attach", return_value=True) as attach, \
        mock.patch.dict(os.environ, {"TMUX": "/tmp/s,1,0"}):
      self.assertTrue(app.jump(dict(self.REC, pane="%1"), run=gone))
      attach.assert_called_once()
      self.assertFalse(app.jump({"id": "y", "pane": "%1"}, run=gone))
      attach.assert_called_once()

  def test_a_client_that_cannot_switch_is_no_reason_for_a_second_window(self):
    replies = [mock.Mock(returncode=0), mock.Mock(returncode=1)]
    with mock.patch("swarmdeck.bg_claude.attach") as attach, \
        mock.patch.dict(os.environ, {"TMUX": "/tmp/s,1,0"}):
      self.assertFalse(app.jump(dict(self.REC, pane="%1"), run=mock.Mock(side_effect=replies)))
      self.assertFalse(app.jump(dict(self.REC, pane="%1"), run=mock.Mock(side_effect=OSError)))
      attach.assert_not_called()


def frame_x(mode, w):
  return layout.LIST_W if mode == "cli" and w >= layout.WIDE_CLI else w


# ---------- refresh policy ----------

class PeriodTest(unittest.TestCase):
  def test_nerd_idle_ticks_for_the_clock_colon(self):
    ctx = ctx_of([rec("a", "done", age=900)], selected="a", t_ms=0)
    self.assertEqual(app.frame_period(ctx), 1.0)
    self.assertEqual(app.frame_period(ctx_of([], t_ms=0)), 1.0)

  def test_waiting_flashes_at_half_a_second(self):
    ctx = ctx_of([rec("a", "waiting")], selected="a", t_ms=0)
    self.assertEqual(app.frame_period(ctx), 0.5)

  def test_running_spins_at_the_spinner_rate(self):
    ctx = ctx_of([rec("a", "running")], selected="a", t_ms=0)
    self.assertAlmostEqual(app.frame_period(ctx), glyphs.SPINNER_MS[glyphs.NERD] / 1000.0)

  def test_a_running_sub_agent_also_spins(self):
    recs = [rec("a", "done"), rec("a-s", "running", parent="a")]
    self.assertAlmostEqual(app.frame_period(ctx_of(recs, selected="a", t_ms=0)),
                           glyphs.SPINNER_MS[glyphs.NERD] / 1000.0)

  def test_plain_tier_never_animates(self):
    recs = [rec("a", "running", age=400), rec("b", "waiting", age=400)]
    self.assertEqual(app.frame_period(ctx_of(recs, "plain", selected="a")), 5.0)

  def test_plain_tier_counts_seconds_while_one_is_young(self):
    ctx = ctx_of([rec("a", "running", age=20)], "plain", selected="a")
    self.assertEqual(app.frame_period(ctx), 1.0)


# ---------- Dash: loading, toggles, rendering ----------

class DashTest(Env):
  def test_refresh_detects_new_and_changed_records(self):
    self.save([rec("a", "running")])
    d = app.Dash("popup", tier="nerd")
    self.assertTrue(d.refresh())
    self.assertFalse(d.refresh())
    tick()
    self.save([rec("b", "waiting")])
    self.assertTrue(d.refresh())
    tick()
    store.delete("b")
    self.assertTrue(d.refresh())
    self.assertFalse(d.refresh())

  def test_outside_the_repo_the_branch_comes_from_the_repo_folder(self):
    calls = []

    def fake(cwd):
      calls.append(cwd)
      return {"repo": "devtools", "branch": "main"} if cwd == "/r/src" else {"repo": None, "branch": None}
    self.save([rec("a", "running", cwd="/scratch", repo="devtools", repo_cwd="/r/src"),
               rec("b", "running", cwd="/plain", nogit=True)])
    d = app.Dash("popup", tier="nerd")
    with mock.patch.object(app.gitinfo, "facts", fake):
      d.refresh(force=True)
    self.assertEqual(d.facts["git"]["a"]["branch"], "main")
    self.assertIsNone(d.facts["git"]["b"]["branch"])
    self.assertEqual(calls.count("/r/src"), 1)

  def test_refresh_is_forced_after_the_stale_age(self):
    self.save([rec("a")])
    clock = [1000.0]
    d = app.Dash("popup", tier="nerd", clock=lambda: clock[0])
    d.refresh()
    self.assertFalse(d.refresh())
    clock[0] += app.RELOAD_S + 1
    self.assertTrue(d.refresh())

  def test_refresh_sees_a_config_change(self):
    d = app.Dash("popup", tier="nerd")
    d.refresh()
    self.assertFalse(d.refresh())
    tick()
    config.set("alert_bell", "0")
    self.assertTrue(d.refresh())
    self.assertIs(d.facts["toggles"]["bell"], True)  # the banner is still on
    tick()
    config.set("alert_banner", "0")
    self.assertTrue(d.refresh())
    self.assertIs(d.facts["toggles"]["bell"], False)

  def test_toggle_writes_the_setting_and_reads_it_back(self):
    d = app.Dash("popup", tier="nerd")
    d.refresh()
    self.assertIs(d.facts["toggles"]["bell"], True)
    self.assertIs(d.facts["toggles"]["est"], False)
    d.toggle("bell")
    self.assertIs(d.facts["toggles"]["bell"], False)
    self.assertEqual(config.load().raw["alert_bell"], "0")
    self.assertEqual(config.load().raw["alert_banner"], "0")
    self.assertNotIn("alert_soft", config.load().raw)  # the in-pane message stays as it was
    d.toggle("bell")
    self.assertIs(d.facts["toggles"]["bell"], True)
    self.assertEqual(config.load().raw["alert_banner"], "1")
    config.set("alert_bell", "0")  # a mix reads as on, and the pill turns both off
    d.refresh(force=True)
    self.assertIs(d.facts["toggles"]["bell"], True)
    d.toggle("bell")
    self.assertEqual((config.load().raw["alert_bell"], config.load().raw["alert_banner"]), ("0", "0"))
    d.toggle("est")
    self.assertEqual(config.load().raw["estimator"], "1")
    self.assertIs(d.facts["toggles"]["est"], True)

  def test_toggle_survives_an_unwritable_config(self):
    d = app.Dash("popup", tier="nerd")
    d.refresh()
    with mock.patch.object(config, "set", side_effect=OSError("ro")):
      d.toggle("bell")
    self.assertIs(d.facts["toggles"]["bell"], True)

  def test_selection_survives_a_refresh(self):
    self.save([rec("a", "waiting"), rec("b", "running"), rec("c", "done")])
    d = app.Dash("popup", tier="nerd")
    d.refresh()
    d.view(62, 28)
    d.apply(("key", "down"))
    d.apply(("key", "down"))
    third = d.ids[2]
    self.assertEqual(d.state.selected, third)
    tick()
    self.save([rec("z", "error")])
    d.refresh()
    d.view(62, 28)
    self.assertEqual(d.state.selected, third)
    self.assertEqual(len(d.ids), 4)
    tick()
    store.delete(third)
    d.refresh()
    d.view(62, 28)
    self.assertIn(d.state.selected, d.ids)
    self.assertNotEqual(d.state.selected, third)

  def test_view_renders_the_popup_at_the_given_size(self):
    s = sample()
    self.save(s["records"])
    d = app.Dash("popup", tier="nerd")
    d.refresh()
    v = d.view(62, 28)
    self.assertEqual((v.grid.w, v.grid.h), (62, 28))
    self.assertEqual(v.ctx.selected, d.state.selected)
    self.assertEqual(d.state.selected, v.ctx.agents[0].id)

  def test_view_renders_the_cli(self):
    self.save(sample()["records"])
    d = app.Dash("cli", tier="nerd")
    d.refresh()
    v = d.view(132, 30)
    self.assertEqual((v.grid.w, v.grid.h), (132, 30))

  def test_tiny_terminal_says_so_and_does_not_crash(self):
    d = app.Dash("popup", tier="nerd")
    d.refresh()
    v = d.view(20, 5)
    self.assertEqual((v.grid.w, v.grid.h), (20, 5))
    self.assertTrue(any("small" in r for r in v.grid.rows()))

  def test_the_cli_picks_its_tier_from_the_width(self):
    d = app.Dash("cli")
    d.set_width(62)
    self.assertEqual(d.tier, glyphs.PLAIN)
    d.set_width(132)
    self.assertEqual(d.tier, glyphs.NERD)

  def test_the_popup_tier_comes_from_the_client_width_not_the_popup(self):
    d = app.Dash("popup", client_width=200)
    d.set_width(62)
    self.assertEqual(d.tier, glyphs.NERD)
    d = app.Dash("popup", client_width=50)
    d.set_width(62)
    self.assertEqual(d.tier, glyphs.PLAIN)

  def test_plain_tier_is_a_still_frame(self):
    self.save([rec("a", "running")])
    d = app.Dash("popup", tier="plain")
    d.refresh()
    self.assertIsNone(d.view(62, 28).ctx.t_ms)
    d = app.Dash("popup", tier="nerd")
    d.refresh()
    self.assertIsNotNone(d.view(62, 28).ctx.t_ms)

  def test_quiet_is_derived_on_the_fly(self):
    old = rec("a", "running", age=state.QUIET_AFTER + 60)
    self.save([old])
    d = app.Dash("popup", tier="nerd")
    d.refresh()
    self.assertEqual(d.view(62, 28).ctx.agents[0].st, "quiet")


# ---------- which server's agents are listed ----------

class ScopeTest(Env):
  HERE, OTHER = "/tmp/tmux-1/here", "/tmp/tmux-1/other"

  def ids(self, mode, here):
    self.save([rec("mine", tmux_socket=self.HERE), rec("theirs", tmux_socket=self.OTHER),
               rec("old"), rec("theirs-sub", parent="theirs", tmux_socket=self.HERE)])
    d = app.Dash(mode, tier="nerd")
    with mock.patch.object(tmuxio, "server_socket", return_value=here):
      d.refresh()
    return sorted(r["id"] for r in d.records)

  def test_the_popup_lists_only_this_servers_agents(self):
    self.assertEqual(self.ids("popup", self.HERE), ["mine", "old"])

  def test_the_cli_inside_tmux_lists_only_this_servers_agents(self):
    self.assertEqual(self.ids("cli", self.HERE), ["mine", "old"])

  def test_the_cli_outside_tmux_lists_every_agent(self):
    self.assertEqual(self.ids("cli", None), ["mine", "old", "theirs", "theirs-sub"])


# ---------- jump ----------

class JumpCmdTest(unittest.TestCase):
  def test_commands_for_the_servers_own_record(self):
    r = rec("a", pane="%7", tmux_socket="/tmp/tmux-1/x")
    with mock.patch.object(tmuxio, "server_socket", return_value="/tmp/tmux-1/x"):
      sel, sw = app.jump_cmds(r)
    self.assertEqual(sel, ["-S", "/tmp/tmux-1/x", "select-window", "-t", "%7", ";", "select-pane", "-t", "%7"])
    self.assertEqual(sw, ["-S", "/tmp/tmux-1/x", "switch-client", "-t", "%7"])

  def test_a_record_of_another_server_has_nothing_to_jump_to(self):
    r = rec("a", pane="%7", tmux_socket="/tmp/tmux-1/other")
    for here in ("/tmp/tmux-1/here", None):
      with mock.patch.object(tmuxio, "server_socket", return_value=here):
        self.assertIsNone(app.jump_cmds(r))

  def test_jump_to_a_record_of_another_server_runs_nothing_and_is_false(self):
    calls = []
    r = rec("a", pane="%7", tmux_socket="/tmp/tmux-1/other")
    with mock.patch.object(tmuxio, "server_socket", return_value="/tmp/tmux-1/here"):
      self.assertFalse(app.jump(r, run=lambda argv, **kw: calls.append(argv)))
    self.assertEqual(calls, [])

  def test_a_malformed_pane_id_is_not_jumped_to(self):
    calls = []
    for pane in ("7", "%", "%a", "%7;kill-server", "%7\n", "%7 ", "-t", " %7", "%\u0663"):
      r = rec("a", pane=pane, tmux_socket="/tmp/tmux-1/x")
      with mock.patch.object(tmuxio, "server_socket", return_value="/tmp/tmux-1/x"):
        self.assertIsNone(app.jump_cmds(r), pane)
        self.assertFalse(app.jump(r, run=lambda argv, **kw: calls.append(argv)), pane)
    self.assertEqual(calls, [])

  def test_every_tmux_call_of_a_jump_has_a_short_timeout(self):
    seen = []

    def run(argv, **kw):
      seen.append(kw.get("timeout"))
      return subprocess.CompletedProcess(argv, 0, "", "")
    r = rec("a", pane="%7", tmux_socket="/tmp/tmux-1/x")
    with mock.patch.object(tmuxio, "server_socket", return_value="/tmp/tmux-1/x"):
      self.assertTrue(app.jump(r, run=run))
    self.assertEqual(seen, [0.5, 0.5])

  def test_unstamped_record_uses_the_current_server(self):
    r = rec("a", pane="%7")
    with mock.patch.dict(os.environ, {"SWD_TMUX_SOCKET": "mysock"}):
      sel, sw = app.jump_cmds(r)
    self.assertEqual(sel[:2], ["-L", "mysock"])
    self.assertEqual(sw[:2], ["-L", "mysock"])

  def test_nothing_to_jump_to(self):
    self.assertIsNone(app.jump_cmds(rec("a", pane=None)))
    self.assertIsNone(app.jump_cmds({"id": "a", "state": "running", "ts": 1}))
    with mock.patch.dict(os.environ, {}, clear=False):
      os.environ.pop("TMUX", None)
      os.environ.pop("SWD_TMUX_SOCKET", None)
      self.assertIsNone(app.jump_cmds(rec("a", pane="%1")))

  def test_jump_runs_select_then_switch_and_reports_success(self):
    calls = []

    def run(argv, **kw):
      calls.append(argv)
      return subprocess.CompletedProcess(argv, 0, "", "")
    r = rec("a", pane="%7", tmux_socket="/tmp/tmux-1/x")
    with mock.patch.object(tmuxio, "server_socket", return_value="/tmp/tmux-1/x"):
      self.assertTrue(app.jump(r, run=run))
    self.assertEqual([c[3] for c in calls], ["select-window", "switch-client"])
    self.assertEqual(calls[0][0], "tmux")

  def test_jump_fails_when_the_pane_is_gone(self):
    def run(argv, **kw):
      return subprocess.CompletedProcess(argv, 1, "", "can't find pane")
    r = rec("a", pane="%7", tmux_socket="/tmp/tmux-1/x")
    with mock.patch.object(tmuxio, "server_socket", return_value="/tmp/tmux-1/x"):
      self.assertFalse(app.jump(r, run=run))

  def test_a_failing_switch_is_a_failed_jump(self):
    def run(argv, **kw):
      return subprocess.CompletedProcess(argv, 1 if "switch-client" in argv else 0, "", "")
    r = rec("a", pane="%7", tmux_socket="/tmp/tmux-1/x")
    with mock.patch.object(tmuxio, "server_socket", return_value="/tmp/tmux-1/x"):
      self.assertFalse(app.jump(r, run=run))

  def test_a_timed_out_tmux_is_a_failed_jump(self):
    def run(argv, **kw):
      raise subprocess.TimeoutExpired(argv, 0.5)
    r = rec("a", pane="%7", tmux_socket="/tmp/tmux-1/x")
    with mock.patch.object(tmuxio, "server_socket", return_value="/tmp/tmux-1/x"):
      self.assertFalse(app.jump(r, run=run))

  def test_jump_without_tmux_is_false(self):
    def run(argv, **kw):
      raise FileNotFoundError("tmux")
    r = rec("a", pane="%7", tmux_socket="/tmp/tmux-1/x")
    with mock.patch.object(tmuxio, "server_socket", return_value="/tmp/tmux-1/x"):
      self.assertFalse(app.jump(r, run=run))


# ---------- a screen to read what the app paints ----------

CSI = re.compile(r"\x1b\[([0-9;?]*)([A-Za-z])")
OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
PART = re.compile(r"\x1b(?:\[[0-9;?]*|\][^\x07\x1b]*\x1b?)?\Z")  # a sequence cut by the end of a read


class Screen(object):
  """Just enough of a terminal for swd's output: CSI H, J, h, l, m, OSC (skipped) and text."""

  def __init__(self):
    self.rows = {}
    self.x = self.y = 0
    self.modes = {}
    self.clears = 0
    self.raw = self.part = ""

  def feed(self, text):
    self.raw += text
    text = self.part + text
    m = PART.search(text)
    self.part = m.group() if m else ""
    text = text[:len(text) - len(self.part)]
    i = 0
    while i < len(text):
      m = OSC.match(text, i)
      if m:
        i = m.end()
        continue
      m = CSI.match(text, i)
      if m:
        p, f = m.groups()
        if f == "H":
          a = (p.split(";") + ["1", "1"])[:2]
          self.y, self.x = int(a[0] or 1) - 1, int(a[1] or 1) - 1
        elif f == "J" and p == "2":
          self.rows, self.clears = {}, self.clears + 1
        elif f in "hl" and p.startswith("?"):
          self.modes[p[1:]] = f == "h"
        i = m.end()
        continue
      ch = text[i]
      i += 1
      if ch == "\x1b":
        continue
      row = self.rows.setdefault(self.y, {})
      row[self.x] = ch
      self.x += width(ch)

  def line(self, y):
    row = self.rows.get(y, {})
    out, x = [], 0
    for k in sorted(row):
      out.append(" " * (k - x) + row[k])
      x = k + width(row[k])
    return "".join(out)

  def text(self):
    return [self.line(y) for y in range(max(self.rows) + 1)] if self.rows else []

  def find(self, needle):
    return [y for y, l in enumerate(self.text()) if needle in l]


class Pty(object):
  """The app in a child process on a pty: send keys, read the screen."""

  def __init__(self, test, args, size=(62, 28), env=None, cmd=None):
    self.test = test
    self.master, self.slave = os.openpty()
    self.resize(*size, signal_child=False)
    self.orig = termios.tcgetattr(self.slave)
    e = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE", "SWD_TMUX_SOCKET")}
    e.update({"PYTHONPATH": SRC, "TERM": "xterm-256color"})
    e.update(env or {})
    self.screen = Screen()
    self.proc = subprocess.Popen(cmd or [sys.executable, "-m", "swarmdeck.ui.app"] + list(args),
                                 stdin=self.slave, stdout=self.slave, stderr=self.slave,
                                 close_fds=True, start_new_session=True, env=e)
    test.addCleanup(self.close)

  def resize(self, cols, rows, signal_child=True):
    fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    if signal_child:
      os.kill(self.proc.pid, signal.SIGWINCH)

  def send(self, data):
    os.write(self.master, data if isinstance(data, bytes) else data.encode())

  def pump(self, timeout=0.1):
    r, _, _ = select.select([self.master], [], [], timeout)
    if r:
      try:
        data = os.read(self.master, 65536)
      except OSError:
        return False
      self.screen.feed(data.decode("utf-8", "replace"))
    return True

  def wait_for(self, pred, timeout=8.0, what="condition"):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
      self.pump(0.05)
      if pred(self.screen):
        return
    self.test.fail("timed out waiting for %s; screen:\n%s" % (what, "\n".join(self.screen.text())))

  def wait_exit(self, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
      self.pump(0.05)
      if self.proc.poll() is not None:
        while self.pump(0.02) and select.select([self.master], [], [], 0)[0]:
          pass
        return self.proc.returncode
    self.test.fail("the app did not exit; screen:\n%s" % "\n".join(self.screen.text()))

  def marked(self):
    """Text of the row carrying the selection marker, or None."""
    rows = self.screen.find(MARK)
    return self.screen.line(rows[0]) if rows else None

  def assert_restored(self):
    scr = self.screen
    self.test.assertFalse(scr.modes.get("1049"), "alt screen left on")
    self.test.assertFalse(scr.modes.get("1000"), "mouse left on")
    self.test.assertFalse(scr.modes.get("1006"), "SGR mouse left on")
    self.test.assertTrue(scr.modes.get("25"), "cursor left hidden")
    self.test.assertTrue(scr.modes.get("7"), "autowrap left off")
    norm = lambda a: a[:3] + [a[3] & ~0x20000000] + a[4:]
    self.test.assertEqual(norm(termios.tcgetattr(self.slave)), norm(self.orig))

  def close(self):
    if self.proc.poll() is None:
      self.proc.kill()
      self.proc.wait(timeout=10)
    for fd in (self.master, self.slave):
      try:
        os.close(fd)
      except OSError:
        pass


def order_ids(records):
  now = time.time()
  return [a.id for a in layout.Ctx([state.derive_quiet(r, now) for r in records], tier="nerd").agents]


def titles(records):
  now = time.time()
  return [a.title for a in layout.Ctx([state.derive_quiet(r, now) for r in records], tier="nerd").agents]


class PtyTest(Env):
  def env(self):
    return {"SWD_STATE_DIR": os.environ["SWD_STATE_DIR"], "SWD_CONFIG": os.environ["SWD_CONFIG"]}

  def start(self, args=("--popup", "--tier", "nerd"), size=(62, 28), records=None):
    s = sample()
    self.save(s["records"] if records is None else records)
    self.records = s["records"] if records is None else records
    p = Pty(self, args, size, self.env())
    return p

  def test_keys_move_the_selection_and_space_opens_the_detail(self):
    p = self.start()
    t = titles(self.records)
    p.wait_for(lambda s: s.modes.get("1049") and s.find("swd") is not None and s.find(MARK), what="first paint")
    self.assertTrue(p.screen.modes.get("1000") and p.screen.modes.get("1006"))
    self.assertIn(t[0], p.marked())
    p.send("j")
    p.wait_for(lambda s: p.marked() and t[1] in p.marked(), what="j moves down")
    p.send("\x1b[B")
    p.wait_for(lambda s: p.marked() and t[2] in p.marked(), what="down arrow")
    p.send("k")
    p.wait_for(lambda s: p.marked() and t[1] in p.marked(), what="k moves up")
    p.send("\x1b[<65;10;10M")  # wheel down
    p.wait_for(lambda s: p.marked() and t[2] in p.marked(), what="wheel")
    p.send(" ")
    p.wait_for(lambda s: s.find(BACK) and not s.find(MARK), what="detail open")
    self.assertTrue(any(t[2] in l for l in p.screen.text()[:len(p.screen.text())]))
    p.send(" ")
    p.wait_for(lambda s: not s.find(BACK) and s.find(MARK), what="detail closed")
    p.send("q")
    self.assertEqual(p.wait_exit(), 0)
    p.assert_restored()

  def test_esc_and_ctrl_c_quit_with_the_terminal_restored(self):
    for keys in (b"\x1b", b"\x03"):
      p = self.start()
      p.wait_for(lambda s: s.find(MARK), what="first paint")
      p.send(keys)
      self.assertEqual(p.wait_exit(), 0)
      p.assert_restored()

  def test_sigterm_and_sighup_restore_the_terminal(self):
    for sig in (signal.SIGTERM, signal.SIGHUP):
      p = self.start()
      p.wait_for(lambda s: s.find(MARK), what="first paint")
      os.kill(p.proc.pid, sig)
      self.assertEqual(p.wait_exit(), 128 + sig)
      p.assert_restored()

  def test_an_external_sigint_exits_cleanly_without_a_traceback(self):
    p = self.start()
    p.wait_for(lambda s: s.find(MARK), what="first paint")
    os.kill(p.proc.pid, signal.SIGINT)
    self.assertEqual(p.wait_exit(), 128 + signal.SIGINT)
    self.assertNotIn("Traceback", p.screen.raw)
    p.assert_restored()

  def test_sigtstp_does_not_suspend_the_dashboard(self):
    p = self.start()
    t = titles(self.records)
    p.wait_for(lambda s: s.find(MARK), what="first paint")
    os.kill(p.proc.pid, signal.SIGTSTP)
    p.pump(0.3)
    p.send("j")
    p.wait_for(lambda s: p.marked() and t[1] in p.marked(), what="still responsive")
    p.send("q")
    self.assertEqual(p.wait_exit(), 0)
    p.assert_restored()

  def test_a_crash_restores_the_terminal(self):
    self.save(sample()["records"])
    code = ("from unittest import mock\nfrom swarmdeck.ui import app\n"
            "with mock.patch.object(app.Dash, 'view', side_effect=RuntimeError('boom')):\n"
            "  app.run('popup', tier='nerd')\n")
    # Python 3.13 colours tracebacks on a tty, which splits the text being asserted
    env = dict(self.env(), PYTHON_COLORS="0", NO_COLOR="1")
    p = Pty(self, [], (62, 28), env, cmd=[sys.executable, "-c", code])
    self.assertNotEqual(p.wait_exit(), 0)
    self.assertIn("RuntimeError: boom", p.screen.raw)
    p.assert_restored()

  def test_a_closed_terminal_ends_the_app(self):
    p = self.start()
    p.wait_for(lambda s: s.find(MARK), what="first paint")
    os.close(p.master)
    p.master = os.dup(p.slave)  # keep the cleanup happy
    self.assertIsNotNone(p.proc.wait(timeout=8))

  def test_resize_repaints_at_the_new_size(self):
    p = self.start()
    p.wait_for(lambda s: s.find(MARK), what="first paint")
    rule = glyphs.STRUCT["rule"]
    self.assertEqual(p.screen.line(1), rule * 62)
    clears = p.screen.clears
    p.resize(70, 30)
    p.wait_for(lambda s: s.line(1) == rule * 70 and s.line(29) != "", what="repaint at 70x30")
    self.assertGreater(p.screen.clears, clears)
    p.resize(62, 23)
    p.wait_for(lambda s: s.line(1) == rule * 62 and s.line(23) == "" and s.line(22) != "", what="repaint at 62x23")
    p.send("q")
    self.assertEqual(p.wait_exit(), 0)
    p.assert_restored()

  def test_a_theme_change_repaints_the_cells_that_say_the_same(self):
    root = os.path.join(os.environ["XDG_STATE_HOME"], "huemax")
    self.addCleanup(shutil.rmtree, root, True)

    def theme(name, fg, link):
      folder = os.path.join(root, "themes", name)
      os.makedirs(folder)
      with open(os.path.join(folder, "palette.env"), "w") as f:
        f.write("fg=%s\n" % fg)
      link = os.path.join(root, link)
      os.makedirs(os.path.dirname(link), exist_ok=True)
      os.symlink(folder, link)

    p = self.start()
    p.wait_for(lambda s: s.find(MARK), what="first paint")
    title = titles(self.records)[0]
    for name, fg, link in (("one", "#010203", "current"), ("two", "#040506", "apps/swarmdeck")):
      at = len(p.screen.raw)
      theme(name, fg, link)
      sgr = "38;2;%d;%d;%d" % tuple(int(fg[i:i + 2], 16) for i in (1, 3, 5))
      p.wait_for(lambda s: sgr in s.raw[at:] and title in s.raw[at:], what="repaint in " + name)
    self.assertTrue(p.screen.find(title))
    p.send("q")
    self.assertEqual(p.wait_exit(), 0)
    p.assert_restored()

  def test_the_tier_follows_the_width_in_the_cli(self):
    p = self.start(args=("--cli",), size=(132, 30))
    p.wait_for(lambda s: s.find(MARK), what="first paint")
    self.assertTrue(any(ord(c) > 0xF0000 for l in p.screen.text() for c in l))  # nerd glyphs
    p.resize(62, 30)
    p.wait_for(lambda s: s.line(1) == glyphs.STRUCT["rule"] * 62, what="narrow")
    p.wait_for(lambda s: not any(ord(c) > 0xF0000 for l in s.text() for c in l), what="plain glyphs")

  def test_no_agents_shows_the_empty_state(self):
    p = self.start(records=[])
    p.wait_for(lambda s: s.find("no agents"), what="empty state")
    for k in ("j", "\x1b[B", "\r", " ", "\x1b[<0;5;5M"):
      p.send(k)
    time.sleep(0.2)
    p.pump(0.2)
    self.assertTrue(p.screen.find("no agents"))
    self.assertIsNone(p.proc.poll())
    p.send("q")
    self.assertEqual(p.wait_exit(), 0)
    p.assert_restored()

  def test_toggle_keys_write_the_settings_and_repaint(self):
    p = self.start()
    p.wait_for(lambda s: s.find(MARK), what="first paint")
    p.send("b")
    path = os.environ["SWD_CONFIG"]
    end = time.monotonic() + 5
    while time.monotonic() < end and not os.path.exists(path):
      p.pump(0.05)
    self.assertEqual(config.load().get_bool("alert_bell"), False)
    p.send("e")
    end = time.monotonic() + 5
    while time.monotonic() < end and config.load().get_bool("estimator", False) is False:
      p.pump(0.05)
    self.assertEqual(config.load().get_bool("estimator", False), True)
    p.send("q")
    self.assertEqual(p.wait_exit(), 0)

  def link(self, **env):
    """The drill-in of an agent with a key and a PR, an opener that logs, and where "#7" is."""
    self.log = os.path.join(self.tmp, "opened")
    opener = os.path.join(self.tmp, "opener")
    with open(opener, "w") as f:
      f.write('#!/bin/sh\nprintf "%%s|%%s\\n" "$#" "$1" >> "%s"\n' % self.log)
    os.chmod(opener, 0o755)
    config.set("jira_url", "https://example.invalid")
    env = dict({"SWD_OPENER": opener}, **env)
    with mock.patch.dict(os.environ, env):
      p = self.start(records=[rec("1", jira="AB-1", pr=7, pr_url="https://example.invalid/pull/7"),
                              rec("s", "done", parent="1")])
    p.wait_for(lambda s: s.find("title 1"), what="first paint")
    p.send(" ")
    p.wait_for(lambda s: s.find("#7"), what="the drill-in")
    return p

  def tap(self, p, text, button=0):
    y = p.screen.find(text)[0]
    p.send("\x1b[<%d;%d;%dM\x1b[<%d;%d;%dm" % ((button, width(p.screen.line(y).split(text)[0]) + 1, y + 1) * 2))

  def opened(self):
    try:
      with open(self.log) as f:
        return f.read().split()
    except OSError:
      return []

  def test_a_tap_on_a_link_opens_it_and_the_dashboard_stays(self):
    p = self.link()
    self.assertIn("\x1b]8;;https://example.invalid/pull/7\x1b\\", p.screen.raw)
    for text, url in (("#7", "https://example.invalid/pull/7"), ("AB-1", "https://example.invalid/browse/AB-1")):
      self.tap(p, text)
      p.wait_for(lambda s: "1|" + url in self.opened(), what=url)
    self.assertTrue(p.screen.find("#7"))  # neither closed nor gone back to the list
    self.assertIsNone(p.proc.poll())
    self.assertEqual(len(self.opened()), 2)
    p.send("q")
    self.assertEqual(p.wait_exit(), 0)
    p.assert_restored()

  def test_a_tap_on_a_link_beside_a_question_only_answers_the_question(self):
    p = self.link()
    p.send("r")
    p.wait_for(lambda s: s.find("(y)es"), what="the question")
    self.assertTrue(p.screen.find("#7"))
    before = p.screen.raw
    self.tap(p, "#7")
    p.wait_for(lambda s: not s.find("(y)es"), what="a no")
    self.assertIn("\x1b]8;;https://example.invalid/pull/7", p.screen.raw[len(before):])  # a hyperlink again
    self.tap(p, "AB-1")  # the next one counts again
    p.wait_for(lambda s: self.opened(), what="the link")
    self.assertEqual(self.opened(), ["1|https://example.invalid/browse/AB-1"])

  def test_a_ctrl_click_is_left_to_the_terminal(self):
    p = self.link()
    self.tap(p, "#7", 16)
    self.tap(p, "AB-1")
    p.wait_for(lambda s: self.opened(), what="the link")
    self.assertEqual(self.opened(), ["1|https://example.invalid/browse/AB-1"])

  def test_over_ssh_a_tap_copies_the_link(self):
    p = self.link(SSH_CONNECTION="192.0.2.1 1 192.0.2.2 22")
    self.tap(p, "#7")
    p.wait_for(lambda s: s.find("link copied"), what="the note")
    self.assertIn("\x1b]52;c;", p.screen.raw)
    self.assertEqual(self.opened(), [])

  def test_a_new_record_appears_without_input(self):
    p = self.start(records=[rec("a", "running", label="first one")])
    p.wait_for(lambda s: s.find("first one"), what="first paint")
    store.save(rec("b", "waiting", label="second one"))
    p.wait_for(lambda s: s.find("second one"), what="the new record", timeout=3)
    store.delete("b")
    p.wait_for(lambda s: not s.find("second one"), what="the record gone", timeout=3)
    p.send("q")
    p.wait_exit()

  def test_the_cli_keeps_running_after_enter(self):
    p = self.start(args=("--cli", "--tier", "nerd"), size=(132, 30))
    p.wait_for(lambda s: s.find(MARK), what="first paint")
    p.send("\r")  # no tmux server: the jump fails, the CLI stays either way
    time.sleep(0.3)
    p.pump(0.2)
    self.assertIsNone(p.proc.poll())
    p.send("q")
    self.assertEqual(p.wait_exit(), 0)


# ---------- jump against a throwaway tmux server ----------

def tmux(*args, **kw):
  p = subprocess.run(["tmux", "-L", SOCK] + list(args), stdin=subprocess.DEVNULL,
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                     timeout=10, **kw)
  return p.returncode, p.stdout.strip(), p.stderr.strip()


def tearDownModule():
  if HAVE_TMUX:
    tmux("kill-server")
  d = os.path.join(os.environ.get("TMUX_TMPDIR") or "/tmp", "tmux-%d" % os.getuid())
  try:
    os.unlink(os.path.join(d, SOCK))
  except OSError:
    pass


@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class TmuxJumpTest(Env):
  def setUp(self):
    super().setUp()
    self.addCleanup(tmux, "kill-server")
    self.assertEqual(start_server(tmux, "-f", "/dev/null", "new-session", "-d", "-s", "a", "-x", "100", "-y", "30")[0], 0)
    self.assertEqual(tmux("new-session", "-d", "-s", "b", "-x", "100", "-y", "30")[0], 0)
    self.assertEqual(tmux("new-window", "-t", "b:")[0], 0)  # b's current window is the second
    self.pa = tmux("display", "-p", "-t", "a:0.0", "#{pane_id}")[1]
    self.pb1 = tmux("display", "-p", "-t", "b:0.0", "#{pane_id}")[1]
    self.pb2 = tmux("display", "-p", "-t", "b:1.0", "#{pane_id}")[1]
    # "b:", not "b": tmux would first take a bare b for the start of a window name, such as bash
    self.assertEqual(tmux("display", "-p", "-t", "b:", "#{window_index}")[1], "1")
    self.sock = tmuxio.server_socket({"SWD_TMUX_SOCKET": SOCK})
    # a client attached to session a, on its own pty
    self.cm, self.cs = os.openpty()
    fcntl.ioctl(self.cm, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
    env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
    env["TERM"] = "xterm-256color"
    self.client = subprocess.Popen(["tmux", "-L", SOCK, "attach", "-t", "a"], stdin=self.cs,
                                   stdout=self.cs, stderr=self.cs, start_new_session=True, env=env)
    self.addCleanup(self.stop_client)
    end = time.monotonic() + 5
    while time.monotonic() < end and not tmux("list-clients")[1]:
      time.sleep(0.05)
    self.assertTrue(tmux("list-clients")[1], "no client attached")

  def stop_client(self):
    if self.client.poll() is None:
      self.client.kill()
      self.client.wait(timeout=10)
    for fd in (self.cm, self.cs):
      try:
        os.close(fd)
      except OSError:
        pass

  def drain_client(self):
    try:
      while select.select([self.cm], [], [], 0)[0]:
        os.read(self.cm, 65536)
    except OSError:
      pass

  def records(self):
    return [rec("here", "done", pane=self.pa, tmux_socket=self.sock, label="agent in a"),
            rec("there", "running", pane=self.pb1, tmux_socket=self.sock, label="agent in b")]

  def landed(self):
    return (tmux("list-clients", "-F", "#{client_session}")[1],
            tmux("display", "-p", "-t", "b:", "#{window_index} #{pane_id}")[1])

  def test_jump_selects_the_window_and_switches_the_client(self):
    self.save(self.records())
    with mock.patch.dict(os.environ, {"SWD_TMUX_SOCKET": SOCK, "TMUX_PANE": self.pa}):
      self.assertTrue(app.jump(self.records()[1]))
    self.assertEqual(self.landed(), ("b", "0 " + self.pb1))

  def test_the_popup_jumps_on_enter_and_exits(self):
    self.save(self.records())
    ids = order_ids(self.records())
    p = Pty(self, ["--popup", "--tier", "nerd"], (62, 28),
            {"SWD_STATE_DIR": os.environ["SWD_STATE_DIR"], "SWD_CONFIG": os.environ["SWD_CONFIG"],
             "SWD_TMUX_SOCKET": SOCK, "TMUX_PANE": self.pa})
    p.wait_for(lambda s: s.find(MARK), what="first paint")
    self.assertEqual(ids, ["here", "there"])  # done sorts above running
    p.send("j")
    p.wait_for(lambda s: p.marked() and "agent in b" in p.marked(), what="selection on b")
    p.send("\r")
    self.assertEqual(p.wait_exit(), 0)
    p.assert_restored()
    self.assertEqual(self.landed(), ("b", "0 " + self.pb1))

  def test_a_click_on_a_row_jumps_there_and_the_popup_closes(self):
    self.save(self.records())
    p = Pty(self, ["--popup", "--tier", "nerd"], (62, 28),
            {"SWD_STATE_DIR": os.environ["SWD_STATE_DIR"], "SWD_CONFIG": os.environ["SWD_CONFIG"],
             "SWD_TMUX_SOCKET": SOCK, "TMUX_PANE": self.pa})
    p.wait_for(lambda s: s.find("agent in b"), what="first paint")
    y = p.screen.find("agent in b")[0]
    p.send("\x1b[<0;3;%dM" % (y + 1))  # the face
    self.assertEqual(p.wait_exit(), 0)
    self.assertEqual(self.landed(), ("b", "0 " + self.pb1))

  def test_a_dead_pane_keeps_the_popup_open(self):
    recs = [rec("gone", "running", pane="%999", tmux_socket=self.sock, label="gone agent")]
    self.save(recs)
    p = Pty(self, ["--popup", "--tier", "nerd"], (62, 28),
            {"SWD_STATE_DIR": os.environ["SWD_STATE_DIR"], "SWD_CONFIG": os.environ["SWD_CONFIG"],
             "SWD_TMUX_SOCKET": SOCK, "TMUX_PANE": self.pa})
    p.wait_for(lambda s: s.find("gone agent"), what="first paint")
    p.send("\r")
    time.sleep(0.4)
    p.pump(0.2)
    self.assertIsNone(p.proc.poll())
    p.send("q")
    self.assertEqual(p.wait_exit(), 0)


if __name__ == "__main__":
  unittest.main()
