import json
import os
import re
import shutil
import tempfile
import unittest
from unittest import mock

from swarmdeck import faces, palette, render_tmux
from swarmdeck.ui import cells, glyphs, layout
from swarmdeck.ui.cells import Grid

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "ui")
NOW = 1796733120
TREE_MID, TREE_LAST = "\u251c", "\u2514"
MARK = "\u258c"


def fixture(name):
  with open(os.path.join(FIX, name), "r", encoding="utf-8") as f:
    return f.read()


def sample():
  return json.loads(fixture("sample_records.json"))


def rec(id, state, age=60, **kw):
  r = {"id": id, "state": state, "ts": NOW - age, "state_since": NOW - age,
       "pane": "%" + id, "window": id, "repo": "acmepc", "label": "title " + id}
  r.update(kw)
  return r


def ctx_of(records, tier="nerd", facts=None, selected=None, **kw):
  return layout.Ctx(records, facts=facts, tier=tier, now=NOW, selected=selected, **kw)


def sample_ctx(tier, selected=None, **kw):
  s = sample()
  return layout.Ctx(s["records"], facts=s["facts"], tier=tier, now=s["now"],
                    selected=selected or s["selected"], **kw)


def text(line):
  return "".join(r[0] for r in line.r)


def texts(lines):
  return [text(l) for l in lines]


def cell_style(line, needle):
  """(fg, bg, flags) of the first run containing needle."""
  for t, fg, bg, f in line.r:
    if needle in t:
      return fg, bg or line.bg, f
  raise AssertionError("no run with %r in %r" % (needle, text(line)))


class LayoutCase(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest-layout")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    themes = os.path.join(self.tmp, "themes")
    os.makedirs(themes)
    # the bundled Mocha file, so colour assertions run against actual hexes
    src = os.path.join(os.path.dirname(__file__), "fixtures", "palette", "catppuccin-mocha.env")
    shutil.copy(src, os.path.join(themes, "catppuccin-mocha.env"))
    p = mock.patch.dict(os.environ, {
      "SWD_STATE_DIR": os.path.join(self.tmp, "state"),
      "SWD_PALETTE": os.path.join(themes, "catppuccin-mocha.env"),
      "XDG_STATE_HOME": os.path.join(self.tmp, "xdg"),
    })
    p.start()
    self.addCleanup(p.stop)
    # the picker's species per repo, in its order
    for repo in ("acmepc", "devtools", "observer", "notes"):
      faces.face(repo, glyphs.NERD)
      faces.face(repo, glyphs.PLAIN)


class GoldenTest(LayoutCase):
  """Text goldens of whole frames. They are swd's own output, checked by eye when a layout
  changes: regenerate with SWD_REGEN_GOLDENS=1 and review the diff."""

  def golden(self, grid, name):
    got = cells.dump(grid)
    if os.environ.get("SWD_REGEN_GOLDENS"):
      with open(os.path.join(FIX, name), "w", encoding="utf-8") as f:
        f.write(got)
    self.assertEqual(got, fixture(name))

  def test_popup_nerd_58x22(self):
    grid = layout.popup(sample_ctx("nerd"), 58, 22)
    self.assertEqual((grid.w, grid.h), (58, 22))
    self.golden(grid, "popup_58x22_nerd.txt")

  def test_popup_plain_56x20(self):
    grid = layout.popup(sample_ctx("plain"), 56, 20, boxed=False)
    self.assertEqual((grid.w, grid.h), (56, 20))
    self.golden(grid, "popup_56x20_plain.txt")

  def test_popup_detail_nerd_58x22(self):
    self.golden(layout.popup(sample_ctx("nerd", open=True), 58, 22), "popup_detail_58x22_nerd.txt")

  def test_popup_detail_plain_56x20(self):
    self.golden(layout.popup(sample_ctx("plain", open=True), 56, 20, boxed=False),
                "popup_detail_56x20_plain.txt")

  def test_a_short_popup_windows_the_roadmap_and_keeps_the_facts(self):
    rows = ["".join(r[0] for r in l.r) for l in layout.popup_body(sample_ctx("plain", open=True), 56, 15)]
    self.assertTrue(any("more" in r for r in rows))
    self.assertTrue(any("ctx 48%" in r for r in rows))

  def test_popup_detail_of_a_waiting_agent_with_links(self):
    self.golden(layout.popup(sample_ctx("nerd", open=True, selected="gizmos-port"), 58, 22),
                "popup_detail_gizmos_58x22_nerd.txt")

  def test_cli_nerd_132x26(self):
    grid = layout.cli(sample_ctx("nerd"), 132, 26)
    self.assertEqual((grid.w, grid.h), (132, 26))
    self.golden(grid, "cli_132x26_nerd.txt")

  def test_no_row_overflows(self):
    for tier, w, h in (("nerd", 62, 28), ("plain", 62, 23), ("plain", 50, 20)):
      for line in layout.popup_body(sample_ctx(tier), w, h):
        self.assertLessEqual(line.w, w, text(line))

  def test_boxed_frame_is_accent_with_title(self):
    grid = layout.popup(sample_ctx("nerd"), 64, 30)
    top = grid.row(0)
    self.assertEqual(grid.rows()[0][:7], "\u256d\u2500 swd ")
    self.assertEqual(top[0].fg, "accent")
    self.assertEqual(top[3].fg, "fg")
    self.assertTrue(top[3].fl & cells.BOLD)
    self.assertEqual(grid.row(15)[0].ch, "\u2502")
    self.assertEqual(grid.row(15)[0].fg, "accent")

  def test_body_is_the_inside_of_the_box(self):
    inside = layout.popup_body(sample_ctx("nerd"), 62, 28)
    self.assertEqual(len(inside), 28)
    boxed = layout.popup(sample_ctx("nerd"), 64, 30).rows()
    for i, line in enumerate(inside):
      self.assertEqual(boxed[i + 1][1:-1], cells.dump_lines([line], 62, 1).split("|")[1].ljust(62))

  def test_renders_to_ansi(self):
    out = cells.to_ansi(layout.popup(sample_ctx("nerd"), 64, 30))
    self.assertIn("swd", out)
    self.assertTrue(out.endswith("\x1b[0m"))


class HeaderTest(LayoutCase):
  def test_popup_header_limits_spark_clock(self):
    s = sample()
    (h,) = layout.header(sample_ctx("plain"), 62)
    t = text(h)
    self.assertEqual(h.w, 62)
    self.assertIn(" 5h 42% ", t)
    self.assertIn(" 2.1h ", t)
    self.assertIn(" 7d 18% ", t)
    self.assertIn(" 4d ", t)
    self.assertIn(cells.spark(s["facts"]["usage_7d"]), t)
    self.assertTrue(t.endswith(" 14:32 "))

  def test_limit_pill_head_is_ramp_coloured_on_dark(self):
    (h,) = layout.header(sample_ctx("plain"), 62)
    fg, bg, fl = cell_style(h, "5h 42%")
    self.assertEqual((fg, bg), ("on_accent", cells.ramp(42, "lim")))
    self.assertIn("b", fl)
    self.assertEqual(cell_style(h, "2.1h")[1], "surface_1")

  def test_missing_facts_keep_dim_placeholders(self):
    (h,) = layout.header(ctx_of([rec("1", "running")], facts={"clock": "09:05"}), 62)
    t = text(h)
    self.assertTrue(t.endswith(" 09:05 "))
    self.assertEqual(t.count(layout.DASH), 2)  # both limit pills hold their place
    self.assertIn(glyphs.SPARK[0] * layout.SPARK_DAYS, t)
    self.assertEqual(cell_style(h, glyphs.SPARK[0])[0], "surface_2")
    self.assertEqual(h.w, 62)

  def test_clock_defaults_to_now(self):
    (h,) = layout.header(ctx_of([rec("1", "running")]), 62)
    import time
    self.assertTrue(text(h).strip().endswith(time.strftime("%H:%M", time.localtime(NOW))))

  def test_clock_colon_flashes(self):
    on = layout.header(ctx_of([], facts={"clock": "14:32"}, t_ms=0), 62)[0]
    off = layout.header(ctx_of([], facts={"clock": "14:32"}, t_ms=1000), 62)[0]
    self.assertIn("14:32", text(on))
    self.assertIn("14 32", text(off))

  def test_sparkline_drops_first_then_reset_times(self):
    (h,) = layout.header(sample_ctx("plain"), 38)
    self.assertLessEqual(h.w, 38)
    self.assertNotIn(cells.spark(sample()["facts"]["usage_7d"]), text(h))
    self.assertIn("2.1h", text(h))
    (h,) = layout.header(sample_ctx("plain"), 30)
    self.assertLessEqual(h.w, 30)
    self.assertNotIn("2.1h", text(h))
    self.assertIn("5h 42%", text(h))
    self.assertTrue(text(h).endswith(" 14:32 "))

  def test_cli_header_adds_state_counts(self):
    s = sample()
    lines = layout.header(sample_ctx("nerd"), 132, mode="cli")
    self.assertEqual(len(lines), 1)
    t = text(lines[0])
    self.assertIn(" SWD ", t)
    # 1 waiting, 1 error, 1 done, 1 quiet, 2 running; 2 headless
    for st, n in (("waiting", 1), ("error", 1), ("done", 1), ("quiet", 1), ("running", 2)):
      self.assertRegex(t, glyphs.state_glyph(st, "nerd") + r"\s+" + str(n) + " ")
    self.assertIn(glyphs.glyph("headless", "nerd") + " 2", t)
    self.assertTrue(t.endswith(" 14:32 "))
    self.assertEqual(lines[0].w, 132)

  def test_cli_header_wraps_to_two_rows_when_the_counts_do_not_fit(self):
    lines = layout.header(sample_ctx("nerd"), 96, mode="cli")
    self.assertEqual(len(lines), 2)
    for l in lines:
      self.assertLessEqual(l.w, 96)

  def test_cli_header_shows_every_count_and_a_dim_zero(self):
    (h,) = layout.header(ctx_of([rec("1", "running")]), 132, mode="cli")
    t = text(h)
    for st in layout.COUNT_STATES:
      self.assertIn(glyphs.state_glyph(st, "nerd"), t)
    self.assertRegex(t, glyphs.state_glyph("waiting", "nerd") + r"\s+0 ")
    self.assertEqual(cell_style(h, glyphs.state_glyph("waiting", "nerd"))[0], "fg_faint")

  def test_a_new_session_counts_as_idle(self):
    (h,) = layout.header(ctx_of([rec("1", "spawned"), rec("2", "idle")]), 132, mode="cli")
    t = text(h)
    self.assertRegex(t, glyphs.state_glyph("idle", "nerd") + r"\s+2 ")
    self.assertNotIn(glyphs.state_glyph("spawned", "nerd"), t)

  def test_narrow_widths_get_the_compact_header(self):
    lines = layout.header(sample_ctx("plain"), 80, mode="cli")
    self.assertEqual(texts(lines), texts(layout.header(sample_ctx("plain"), 80)))


class StripTest(LayoutCase):
  def test_one_strip_per_waiting_agent_then_a_pad_row(self):
    recs = [rec("1", "waiting", 90, label="ask one"), rec("2", "waiting", 30, label="ask two"),
            rec("3", "running")]
    lines = layout.strip(ctx_of(recs), 62)
    self.assertEqual(len(lines), 3)
    self.assertIn("ask one", text(lines[0]))
    self.assertIn("ask two", text(lines[1]))
    self.assertEqual(text(lines[2]), "")
    self.assertTrue(text(lines[0]).endswith("1m  \u21b5 jump "))
    self.assertTrue(text(lines[1]).endswith("30s  \u21b5 jump "))

  def test_none_waiting_means_no_strip_and_no_pad(self):
    self.assertEqual(layout.strip(ctx_of([rec("1", "running"), rec("2", "error")]), 62), [])

  def test_strip_is_yellow_with_dark_bold_text(self):
    (s, _) = layout.strip(ctx_of([rec("1", "waiting", label="ask")]), 62)
    self.assertEqual(s.bg, "warn")
    fg, bg, fl = cell_style(s, "ask")
    self.assertEqual(fg, "on_accent")
    self.assertIn("b", fl)

  def test_extras_show_when_they_fit(self):
    (s, _) = layout.strip(ctx_of([rec("1", "waiting", label="ask", branch="feat/x",
                                       why="question: A4 or letter?")]), 62)
    t = text(s)
    self.assertIn("acmepc feat/x", t)
    self.assertIn("question: A4 or letter?", t)

  def test_worktree_beats_branch_in_extras(self):
    (s, _) = layout.strip(ctx_of([rec("1", "waiting", label="ask", branch="feat/x",
                                       worktree="wt-name")]), 62)
    self.assertIn("acmepc wt-name", text(s))

  def test_extras_drop_when_they_do_not_fit(self):
    (s, _) = layout.strip(ctx_of([rec("1", "waiting", label="a long title that fills the strip",
                                       why="question: a long question here")]), 50)
    self.assertNotIn("question", text(s))
    self.assertEqual(s.w, 50)

  def test_waiting_subagent_lifts_its_parent_into_the_strip(self):
    recs = [rec("1", "running", label="parent"), rec("2", "waiting", parent="1", pane=None)]
    (s, _) = layout.strip(ctx_of(recs), 62)
    self.assertIn("parent", text(s))

  def test_waiting_timer_flashes(self):
    a = layout.strip(ctx_of([rec("1", "waiting")], t_ms=0), 62)[0]
    b = layout.strip(ctx_of([rec("1", "waiting")], t_ms=500), 62)[0]
    self.assertNotEqual(cell_style(a, "1m")[0], cell_style(b, "1m")[0])


class RowTest(LayoutCase):
  def lines(self, records, tier="nerd", w=62, **kw):
    return layout.agent_list(ctx_of(records, tier=tier, **kw), w).lines

  def test_two_lines_title_then_repo_and_git(self):
    l1, l2 = self.lines([rec("1", "running", label="Fix the thing", repo="devtools", branch="main")])
    self.assertIn("Fix the thing", text(l1))
    self.assertIn("devtools", text(l2))
    self.assertIn("main", text(l2))
    self.assertEqual((l1.w, l2.w), (62, 62))

  def test_git_part_is_italic_and_worktree_wins(self):
    l1, l2 = self.lines([rec("1", "running", repo="r", branch="feat/x", worktree="wt-x")])
    self.assertIn("wt-x", text(l2))
    self.assertNotIn("feat/x", text(l2))
    fg, _, fl = cell_style(l2, "wt-x")
    self.assertIn("i", fl)
    self.assertEqual(fg, "fg_mute")

  def test_git_from_facts(self):
    facts = {"git": {"1": {"branch": "develop"}}}
    l1, l2 = self.lines([rec("1", "running", repo="r")], facts=facts)
    self.assertIn("develop", text(l2))

  def test_no_git_facts_gives_repo_only(self):
    l1, l2 = self.lines([rec("1", "running", repo="r")])
    self.assertEqual(text(l2).split()[0], "r")
    self.assertNotIn("main", text(l2))

  def test_flags_float_left_of_fixed_slots(self):
    recs = [rec("1", "running", 240, loop=4, progress="3/7"),
            rec("2", "running", 600, window="2", progress="5/8")]
    a = text(self.lines(recs)[1])
    b = text(self.lines(recs)[3])
    # the timer and the count end at the same columns whatever sits in front of them
    self.assertTrue(a.endswith("\U000F051B 4m"))
    self.assertTrue(b.endswith("\U000F051B 10m"))
    ca = a.index("3/7") + 3
    cb = b.index("5/8") + 3
    self.assertEqual(ca, cb)
    self.assertLess(a.index("\U000F04E7"), a.index("3/7"))

  def test_slots_in_the_plain_tier(self):
    recs = [rec("1", "running", 240, loop=4, progress="3/7", drift=1)]
    l2 = text(self.lines(recs, tier="plain")[1])
    self.assertTrue(l2.endswith("\u21bb4 \u219d    3/7    4m"))
    self.assertEqual(len(l2), 62)

  def test_loop_and_drift_flag_colours(self):
    l2 = self.lines([rec("1", "running", loop=3, drift=1)])[1]
    self.assertEqual(cell_style(l2, glyphs.glyph("loop", "nerd"))[0], "rose")
    self.assertEqual(cell_style(l2, glyphs.glyph("drift", "nerd"))[0], "orange")
    self.assertIn("b", cell_style(l2, glyphs.glyph("loop", "nerd"))[2])

  def test_cache_countdown_nerd_only_and_within_ten_minutes(self):
    for left, shown in ((480, True), (600, True), (601, False), (0, False)):
      facts = {"cache": {"1": {"expires": NOW + left if left else 0}}}
      l2 = text(self.lines([rec("1", "running")], facts=facts)[1])
      self.assertEqual(glyphs.glyph("cache", "nerd") in l2, shown, left)
      self.assertNotIn(glyphs.glyph("cold", "nerd"), l2)  # the snowflake is for a cache that is cold
    facts = {"cache": {"1": {"expires": NOW + 480}}}
    plain = text(self.lines([rec("1", "running")], tier="plain", facts=facts)[1])
    self.assertNotIn("8m", plain)

  def test_the_countdown_is_cyan_bold(self):
    facts = {"cache": {"1": {"expires": NOW + 480}}}
    l2 = self.lines([rec("1", "running")], facts=facts)[1]
    fg, _, fl = cell_style(l2, "8m")
    self.assertEqual(fg, "cyan")
    self.assertIn("b", fl)

  def test_count_prefers_measured_then_italic_estimate(self):
    l = self.lines([rec("1", "running", progress="3/7", estimate=40)])[1]
    self.assertIn("3/7", text(l))
    self.assertNotIn("40%", text(l))
    self.assertEqual(cell_style(l, "3/7")[0], "fg_dim")
    l = self.lines([rec("1", "running", estimate=40)])[1]
    self.assertIn("40%", text(l))
    self.assertIn("i", cell_style(l, "40%")[2])

  def test_long_count_loses_its_icon_before_its_digits(self):
    l = self.lines([rec("1", "running", progress="10/12")])[1]
    self.assertIn(" 10/12", text(l))
    self.assertNotIn(glyphs.glyph("tasks", "nerd"), text(l))
    l = self.lines([rec("1", "running", progress="3/7")])[1]
    self.assertIn(glyphs.glyph("tasks", "nerd") + " 3/7", text(l))

  def test_done_count_is_ok(self):
    l = self.lines([rec("1", "done", progress="4/4")])[1]
    self.assertEqual(cell_style(l, "4/4")[0], "ok")

  def test_no_progress_means_an_empty_count_slot(self):
    l = text(self.lines([rec("1", "running")], tier="plain")[1])
    self.assertTrue(l.endswith("    1m"))
    self.assertNotIn("0%", l)

  def test_timer_formats(self):
    for age, want in ((5, "5s"), (59, "59s"), (60, "1m"), (3599, "59m"), (3600, "1h"), (5400, "1.5h"),
                      (35999, "10h"), (45000, "12h"), (359999, "99h"), (400000, "4d")):
      self.assertEqual(layout.fmt_age(age), want)
    self.assertEqual(layout.fmt_age(-3), "0s")

  def test_waiting_timer_is_warn_bold(self):
    l = self.lines([rec("1", "waiting", 120)])[1]
    fg, _, fl = cell_style(l, "2m")
    self.assertEqual(fg, "warn")
    self.assertIn("b", fl)

  def test_long_title_is_cut_with_an_ellipsis_inside_the_width(self):
    l1, l2 = self.lines([rec("1", "running", label="x" * 100)], tier="plain")
    self.assertEqual(l1.w, 62)
    self.assertIn("\u2026", text(l1))
    self.assertEqual(text(l1).rstrip()[-1], "\u2026")

  def test_sub_line_is_cut_before_the_slots(self):
    l1, l2 = self.lines([rec("1", "running", repo="r" * 90, progress="3/7")], tier="plain")
    self.assertEqual(l2.w, 62)
    self.assertTrue(text(l2).endswith("3/7    1m"))
    self.assertIn("\u2026", text(l2))

  def test_title_falls_back_to_worktree_branch_repo_id(self):
    for kw, want in (({"worktree": "wt", "branch": "b"}, "wt"), ({"branch": "b"}, "b"), ({}, "acmepc")):
      r = rec("1", "running")
      r.pop("label")
      r.update(kw)
      self.assertIn(want, text(self.lines([r])[0]))
    r = rec("zz9", "running")
    r.pop("label")
    r.pop("repo")
    self.assertIn("zz9", text(self.lines([r])[0]))

  def test_state_glyph_and_face_lead_the_row(self):
    l1 = self.lines([rec("1", "waiting", repo="acmepc")])[0]
    t = text(l1)
    self.assertTrue(t.startswith(" " + faces.face("acmepc", "nerd") + " " + glyphs.state_glyph("waiting", "nerd") + " "))
    self.assertEqual(cell_style(l1, glyphs.state_glyph("waiting", "nerd"))[0], "warn")
    self.assertIn("b", cell_style(l1, glyphs.state_glyph("waiting", "nerd"))[2])

  def test_plain_tier_uses_greek_faces_and_ascii_states(self):
    l1 = self.lines([rec("1", "error", repo="notes")], tier="plain")[0]
    self.assertTrue(text(l1).startswith(" " + faces.face("notes", "plain") + " \u2717 "))

  def test_face_takes_the_session_colour_and_dims_when_quiet(self):
    run = self.lines([rec("1", "running")])[0]
    quiet = self.lines([rec("1", "quiet")])[0]
    face = faces.face("acmepc", "nerd")
    self.assertEqual(cell_style(run, face)[0], render_tmux.session_colour("1"))
    self.assertNotEqual(cell_style(quiet, face)[0], render_tmux.session_colour("1"))

  def test_quiet_face_colour_differs_from_the_session_colour_in_ansi(self):
    def face_sgr(st):
      g = Grid(62, 1)
      g.put_line(0, 0, self.lines([rec("1", st)])[0])
      out = cells.to_ansi(g)
      return re.findall(r"38;2;\d+;\d+;\d+", out[:out.index(faces.face("acmepc", "nerd"))])[-1]
    self.assertNotEqual(face_sgr("quiet"), face_sgr("running"))

  def test_spinner_replaces_the_running_glyph_only_when_animating(self):
    still = text(self.lines([rec("1", "running")])[0])
    spin = text(self.lines([rec("1", "running")], t_ms=90)[0])
    self.assertIn(glyphs.state_glyph("running", "nerd"), still)
    self.assertIn(glyphs.SPINNER["nerd"][1], spin)
    plain = text(self.lines([rec("1", "running")], tier="plain", t_ms=120)[0])
    self.assertIn(" / ", plain)
    waiting = text(self.lines([rec("1", "waiting")], t_ms=90)[0])
    self.assertIn(glyphs.state_glyph("waiting", "nerd"), waiting)

  def test_effective_state_lifts_a_waiting_subagent(self):
    recs = [rec("1", "running"), rec("2", "waiting", 30, parent="1", pane=None, label="sub", agent_type="Explore")]
    l1 = self.lines(recs)[0]
    self.assertIn(glyphs.state_glyph("waiting", "nerd"), text(l1))

  def test_order_urgency_then_window_then_id(self):
    recs = [rec("a", "running", window="3", label="run3"), rec("b", "running", window="10", label="run10"),
            rec("c", "running", window="2", label="run2"), rec("d", "error", window="9", label="err"),
            rec("e", "done", window="1", label="done"), rec("f", "waiting", window="7", label="wait")]
    firsts = [text(l) for l in self.lines(recs)[::2]]
    order = [next(w for w in ("wait", "err", "done", "run2", "run3", "run10") if w in t) for t in firsts]
    self.assertEqual(order, ["wait", "err", "done", "run2", "run3", "run10"])

  def test_records_that_are_not_agents_are_ignored(self):
    recs = [rec("1", "running"), rec("2", "gone"), {"id": "bad"}, "junk", None]
    self.assertEqual(len(self.lines(recs)), 2)


class SelectionTest(LayoutCase):
  def test_selected_row_has_mark_and_grey_ground(self):
    recs = [rec("1", "running", window="1"), rec("2", "running", window="2")]
    lines = layout.agent_list(ctx_of(recs, selected="2"), 62).lines
    self.assertEqual(lines[2].bg, "surface_1")
    self.assertEqual(lines[3].bg, "surface_1")
    self.assertIsNone(lines[0].bg)
    self.assertTrue(text(lines[2]).startswith(MARK))
    self.assertEqual(cell_style(lines[2], MARK)[0], "fg")
    self.assertTrue(text(lines[0]).startswith(" "))

  def test_no_selection_marks_nothing(self):
    lines = layout.agent_list(ctx_of([rec("1", "running")]), 62).lines
    self.assertNotIn(MARK, text(lines[0]))
    self.assertIsNone(lines[0].bg)

  def test_chips_in_a_selected_row_give_up_their_fill(self):
    lines = layout.agent_list(ctx_of([rec("1", "running", progress="1/2")], selected="1"), 62).lines
    for l in lines:
      for t, fg, bg, f in l.r:
        self.assertIsNone(bg)

  def test_selection_does_not_highlight_subagent_rows(self):
    recs = [rec("1", "running"), rec("2", "running", parent="1", pane=None, agent_type="Explore", label="s")]
    lines = layout.agent_list(ctx_of(recs, selected="1"), 62).lines
    self.assertEqual(lines[2].bg, None)

  def many(self, n=12):
    return [rec(str(i), "running", window=str(i)) for i in range(1, n + 1)]

  def test_window_keeps_the_selected_item_visible(self):
    recs = self.many()
    for sel in ("1", "6", "12"):
      body = layout.popup_body(ctx_of(recs, tier="plain", selected=sel), 62, 15)
      rows = texts(body)
      self.assertEqual(len(rows), 15)
      self.assertTrue(any(r.startswith(MARK) for r in rows), sel)
      mark = next(i for i, r in enumerate(rows) if r.startswith(MARK))
      self.assertIn("title " + sel, rows[mark])
      self.assertTrue(rows[mark + 1].startswith("     acmepc"))
      self.assertLess(mark + 1, 15 - 2)  # above the rule and the footer

  def test_window_scrolls_by_whole_items(self):
    body = texts(layout.popup_body(ctx_of(self.many(), tier="plain", selected="12"), 62, 15))
    first = body[2]  # after the header and the rule
    self.assertRegex(first, r"^ \S \S title \d+")

  def test_nothing_scrolls_when_everything_fits(self):
    recs = self.many(3)
    body = layout.popup_body(ctx_of(recs, tier="plain", selected="1"), 62, 15)
    self.assertIn("title 1", text(body[2]))

  def test_selection_defaults_to_nothing_when_the_id_is_unknown(self):
    body = layout.popup_body(ctx_of(self.many(3), tier="plain", selected="nope"), 62, 15)
    self.assertFalse(any(text(l).startswith(MARK) for l in body))


class TreeTest(LayoutCase):
  def subs(self, n=3, **kw):
    recs = [rec("p", "running")]
    for i in range(n):
      recs.append(rec("s%d" % i, "running" if i != 1 else "done", 40 * (i + 1), parent="p", pane=None,
                      agent_type="Explore", label="job %d" % i))
    return recs

  def test_tree_glyphs_mid_then_last(self):
    lines = texts(layout.agent_list(ctx_of(self.subs()), 62).lines)
    self.assertEqual(len(lines), 5)
    self.assertTrue(lines[2].startswith("     " + TREE_MID + " "))
    self.assertTrue(lines[3].startswith("     " + TREE_MID + " "))
    self.assertTrue(lines[4].startswith("     " + TREE_LAST + " "))

  def test_single_subagent_is_last(self):
    lines = texts(layout.agent_list(ctx_of(self.subs(1)), 62).lines)
    self.assertTrue(lines[2].startswith("     " + TREE_LAST + " "))

  def test_sub_row_shows_state_title_type_and_timer(self):
    l = layout.agent_list(ctx_of(self.subs()), 62).lines[2]
    t = text(l)
    self.assertIn(glyphs.state_glyph("done", "nerd") + " job 1  Explore", t)
    self.assertTrue(t.endswith("\U000F051B 1m"))
    self.assertEqual(l.w, 62)
    self.assertEqual(cell_style(l, TREE_MID)[0], "surface_3")
    self.assertEqual(cell_style(l, "job 1")[0], "fg_mute")  # finished: dimmer
    self.assertEqual(cell_style(l, "Explore")[0], "fg_faint")
    self.assertIn("i", cell_style(l, "Explore")[2])

  def test_sub_row_progress_sits_in_the_parents_count_slot(self):
    subs = self.subs()
    subs[1]["progress"] = "1/2"
    rows = texts(layout.agent_list(ctx_of(subs), 62).lines)
    self.assertTrue(any("1/2" in r for r in rows[2:]))

  def test_sub_without_a_type_shows_the_label_alone(self):
    recs = [rec("p", "running"), rec("s", "running", parent="p", pane=None, label="job")]
    t = text(layout.agent_list(ctx_of(recs), 62).lines[2])
    self.assertIn(" job", t)
    self.assertNotIn("  job", t)

  def test_subagents_list_in_urgency_order_whatever_the_record_order(self):
    kinds = [("r", "running"), ("d", "done"), ("w", "waiting"), ("r2", "running"), ("e", "error")]
    for order in (kinds, kinds[::-1]):
      recs = [rec("p", "running")]
      recs += [rec("s" + k, st, parent="p", pane=None, label="job " + k) for k, st in order]
      lines = texts(layout.agent_list(ctx_of(recs), 62).lines)
      got = [l.split("job ")[1].split()[0] for l in lines if "job " in l]
      want = ["w", "e", "d"] + [k for k, _ in order if k in ("r", "r2")]
      self.assertEqual(got, want)

  def test_nested_subagents_flatten_under_the_top_level_agent(self):
    recs = [rec("p", "running"), rec("s", "running", parent="p", pane=None, label="child"),
            rec("t", "running", parent="s", pane=None, label="grandchild")]
    lines = texts(layout.agent_list(ctx_of(recs), 62).lines)
    self.assertEqual(len(lines), 4)
    self.assertIn("child", lines[2])
    self.assertIn("grandchild", lines[3])

  def test_orphaned_subagents_are_dropped(self):
    recs = [rec("p", "running"), rec("s", "running", parent="gone", pane=None, label="orphan")]
    lines = texts(layout.agent_list(ctx_of(recs), 62).lines)
    self.assertEqual(len(lines), 2)

  def test_selected_end_covers_the_tree(self):
    r = layout.agent_list(ctx_of(self.subs(), selected="p"), 62)
    self.assertEqual((r.starts, r.sel_end), ([0], 5))


class HeadlessTest(LayoutCase):
  def hl(self):
    return [rec("h1", "running", 30, headless=True, pane=None, source="pulse", label="inbox-triage"),
            rec("h2", "done", 300, headless=True, pane=None, source="pi -p", label="summarise PR")]

  def test_group_lines(self):
    r = layout.headless_list(ctx_of(self.hl()), 62)
    t = texts(r.lines)
    self.assertEqual(t[0], " " + glyphs.glyph("chevron", "nerd") + " headless")
    # done is more urgent than running, as in the list above it
    self.assertIn(glyphs.state_glyph("done", "nerd") + " summarise PR", t[1])
    self.assertIn("pi -p", t[2])
    self.assertTrue(t[2].endswith("\U000F051B 5m"))
    self.assertIn(glyphs.state_glyph("running", "nerd") + " inbox-triage", t[3])
    self.assertTrue(t[4].endswith("\U000F051B 30s"))
    self.assertEqual({l.w for l in r.lines[1:]}, {62})
    self.assertEqual(r.starts, [0, 3])  # the heading scrolls with the first one

  def test_none_headless_means_no_group(self):
    self.assertEqual(layout.headless_list(ctx_of([rec("1", "running")]), 62).lines, [])

  def test_a_record_without_a_pane_is_headless(self):
    ctx = ctx_of([rec("1", "running", pane=None, source="claude", label="job")])
    self.assertEqual([a.id for a in ctx.headless], ["1"])

  def test_headless_is_not_in_the_agent_list(self):
    self.assertEqual(layout.agent_list(ctx_of(self.hl()), 62).lines, [])

  def test_the_order_is_agents_then_headless(self):
    ctx = ctx_of([rec("1", "idle")] + self.hl())
    self.assertEqual([a.id for a in ctx.order], ["1", "h2", "h1"])
    self.assertEqual(ctx.agent("h1").id, "h1")

  def test_group_follows_the_list_after_a_blank_row(self):
    body = texts(layout.popup_body(ctx_of([rec("1", "running")] + self.hl(), tier="plain"), 62, 14))
    i = next(i for i, t in enumerate(body) if t.startswith(" headless"))
    self.assertEqual(body[i - 1], "")
    self.assertEqual(i, 2 + 2 + 1)

  def test_a_short_list_scrolls_to_the_selected_one(self):
    ctx = ctx_of([rec("1", "running")] + self.hl(), tier="plain", selected="h1")
    body = texts(layout.popup_body(ctx, 62, 8))
    self.assertTrue(any("inbox-triage" in t for t in body))

  def test_headless_only_shows_the_group_without_the_empty_note(self):
    body = texts(layout.popup_body(ctx_of(self.hl(), tier="plain"), 62, 12))
    self.assertTrue(any("inbox-triage" in t for t in body))
    self.assertFalse(any("no agents" in t for t in body))

  def test_plain_chevron_is_blank(self):
    self.assertEqual(text(layout.headless_list(ctx_of(self.hl(), tier="plain"), 62).lines[0]), " headless")

  def test_the_drill_in_opens_for_one(self):
    body = texts(layout.popup_body(ctx_of(self.hl(), tier="plain", selected="h1", open=True), 62, 20))
    self.assertTrue(any("\u2039" in t and "inbox-triage" in t for t in body))


class BackgroundTest(LayoutCase):
  def bg(self, **kw):
    return rec("b1", "running", 30, pane=None, source="claude", bg="54d47e0c", label="nightly", repo="demo", **kw)

  def test_it_is_in_the_list_with_its_glyph(self):
    for tier, mark in (("nerd", "\U000F0247 demo"), ("plain", "bg demo")):
      ctx = ctx_of([self.bg()], tier=tier)
      self.assertEqual(([a.id for a in ctx.agents], ctx.headless), (["b1"], []))
      self.assertIn(mark, texts(layout.agent_list(ctx, 62).lines)[1])
      self.assertIn(mark, text(layout.panel_head(ctx, "b1", back=True, w=62)[1]))

  def test_the_glyph_stays_while_a_tab_shows_it(self):
    self.assertIn("bg demo", texts(layout.agent_list(ctx_of([dict(self.bg(), pane="%1")], tier="plain"), 62).lines)[1])

  def test_no_glyph_on_the_others(self):
    self.assertNotIn("bg ", texts(layout.agent_list(ctx_of([rec("1", "running")], tier="plain"), 62).lines)[1])


class EmptyAndPopupTest(LayoutCase):
  def test_empty_state(self):
    body = layout.popup_body(ctx_of([], tier="plain", facts={"clock": "09:05"}), 62, 10)
    rows = texts(body)
    self.assertEqual(len(rows), 10)
    self.assertTrue(any("no agents" in r for r in rows))
    self.assertEqual(rows[1], "\u2500" * 62)
    self.assertEqual(rows[-2], "\u2500" * 62)
    self.assertFalse(any("jump" in r for r in rows))

  def test_empty_state_is_muted(self):
    body = layout.popup_body(ctx_of([], tier="plain"), 62, 10)
    row = next(l for l in body if "no agents" in text(l))
    self.assertEqual(cell_style(row, "no agents")[0], "fg_faint")

  def test_empty_ctx_with_no_facts_does_not_crash(self):
    grid = layout.popup(ctx_of([]), 64, 30)
    self.assertEqual((grid.w, grid.h), (64, 30))
    layout.popup(ctx_of([], facts={}), 62, 23, boxed=False)

  def test_garbage_facts_do_not_crash(self):
    facts = {"limits": {"h5": "x", "wk": None}, "usage_7d": "no", "cache": {"1": None},
             "git": {"1": "x"}, "estimator": [], "toggles": None, "clock": 5}
    layout.popup(ctx_of([rec("1", "running", branch=5)], facts=facts), 64, 30)

  def test_every_height_keeps_the_frame(self):
    for h in (6, 8, 12, 23, 30):
      body = layout.popup_body(sample_ctx("plain"), 62, h)
      self.assertEqual(len(body), h)
      self.assertEqual(text(body[1]), "\u2500" * 62)
    body = layout.popup_body(sample_ctx("plain"), 62, 23)
    self.assertEqual(text(body[-2]), "\u2500" * 62)
    self.assertTrue(text(body[-1]).startswith(" \u03a3 3.12 $/d"))

  def test_strip_sits_under_the_rule_and_pad_row_above_the_list(self):
    rows = texts(layout.popup_body(sample_ctx("plain"), 62, 23))
    self.assertIn("jump", rows[2])
    self.assertEqual(rows[3], "")

  def test_footer_groups_drop_from_the_end(self):
    f = layout.footer(sample_ctx("plain"), 62)
    self.assertEqual(text(f).strip(), "\u03a3 3.12 $/d  \u2502  est 0.22 $/m   bell  \u2502  faces")
    f = layout.footer(sample_ctx("plain"), 40)
    self.assertEqual(text(f).strip(), "\u03a3 3.12 $/d  \u2502  est 0.22 $/m   bell")
    narrow = layout.footer(sample_ctx("plain"), 14)
    self.assertEqual(text(narrow), " \u03a3 3.12 $/d ")

  def test_money_below_a_cent_is_in_cents(self):
    self.assertEqual(layout.money(0.006, "m"), ("0.6", "\u00a2/m"))
    self.assertEqual(layout.money(0.0004, "d"), ("0", "\u00a2/d"))
    self.assertEqual(layout.money(0, "d"), ("0.00", " $/d"))
    self.assertEqual(layout.money(5.921, "d"), ("5.92", " $/d"))
    s = sample()
    s["facts"]["estimator"]["month"] = 0.006
    f = layout.footer(layout.Ctx(s["records"], facts=s["facts"], tier="nerd", now=NOW), 62)
    self.assertIn("0.6\u00a2/m", text(f))

  def test_an_off_pill_is_dim_and_struck_through(self):
    s = sample()
    s["facts"]["toggles"] = {"est": False, "bell": True}
    plain = layout.footer(layout.Ctx(s["records"], facts=s["facts"], tier="plain", now=NOW), 62)
    self.assertEqual(cell_style(plain, "est")[0], "fg_faint")
    self.assertIn("s", cell_style(plain, "est")[2])
    self.assertEqual(cell_style(plain, "bell")[0], "warn")
    self.assertNotIn("s", cell_style(plain, "bell")[2])
    nerd = layout.footer(layout.Ctx(s["records"], facts=s["facts"], tier="nerd", now=NOW), 62)
    self.assertEqual(cell_style(nerd, glyphs.glyph("estimator", "nerd"))[0], "fg_faint")
    self.assertIn("s", cell_style(nerd, "0.22")[2])
    self.assertEqual(cell_style(nerd, "bell")[0], "fg_dim")
    s["facts"]["toggles"] = {"est": True, "bell": False}
    nerd = layout.footer(layout.Ctx(s["records"], facts=s["facts"], tier="nerd", now=NOW), 62)
    self.assertEqual(cell_style(nerd, glyphs.glyph("bell", "nerd"))[0], "fg_faint")
    self.assertIn("s", cell_style(nerd, "bell")[2])
    self.assertEqual(cell_style(nerd, glyphs.glyph("estimator", "nerd"))[0], "ok")

  def test_a_paused_estimator_is_error(self):
    s = sample()
    s["facts"]["estimator"]["paused"] = True
    nerd = layout.footer(layout.Ctx(s["records"], facts=s["facts"], tier="nerd", now=NOW), 62)
    self.assertEqual(cell_style(nerd, glyphs.glyph("estimator", "nerd"))[0], "error")
    self.assertIn(" paused", text(nerd))

  def test_footer_without_facts_keeps_every_pill_in_place(self):
    f, spans = layout.footer_spans(ctx_of([]), 62)
    self.assertEqual(text(f), " \u03a3 - $/d  \u2502  " + glyphs.glyph("estimator", "nerd") + " - $/m   "
                     + glyphs.glyph("bell", "nerd") + " bell  \u2502  " + glyphs.glyph("faces", "nerd") + " faces ")
    self.assertEqual([k for _, _, k in spans], ["est", "bell", "faces"])
    full, spans2 = layout.footer_spans(sample_ctx("nerd"), 62)
    self.assertEqual([k for _, _, k in spans2], ["est", "bell", "faces"])


def detail_ctx(tier="nerd", records=None, facts=None, **kw):
  recs = records if records is not None else [rec("1", "running", label="one")]
  return ctx_of(recs, tier=tier, facts=facts, selected="1", **kw)


def rich(**kw):
  r = rec("1", "running", 240, label="swd emit core", progress="3/7", estimate=45,
          model="sonnet", effort="medium", context=48, mcp=1, tokens_in=233000, tokens_out=21000,
          next="fix the ordering test",
          milestones=[{"label": "state store", "done": True}, {"label": "emit CLI", "done": True},
                      {"label": "event ordering", "done": True}, {"label": "ledger", "done": False},
                      {"label": "tests", "done": False}])
  r.update(kw)
  return r


def rich_facts(**kw):
  f = {"cache": {"1": {"hit": 88, "expires": NOW + 3300}}}
  f.update(kw)
  return f


class DetailTest(LayoutCase):
  def lines(self, w=62, h=30, **kw):
    ctx = detail_ctx(records=[rich(**kw.pop("rec", {}))], facts=kw.pop("facts", rich_facts()), **kw)
    return layout.detail(ctx, "1", w, h)

  def test_unknown_agent_or_no_rows_gives_nothing(self):
    ctx = detail_ctx()
    self.assertEqual(layout.detail(ctx, "nope", 62, 20), [])
    self.assertEqual(layout.detail(ctx, "1", 62, 0), [])
    self.assertEqual(layout.panel_head(ctx, "nope"), [])

  def test_leads_with_a_pad_row_then_the_progress_pill(self):
    rows = texts(self.lines())
    self.assertEqual(rows[0].strip(), "")
    self.assertEqual(rows[1].rstrip(), "  " + glyphs.glyph("tasks", "nerd") + " 45% 3/7  "
                     + glyphs.glyph("next", "nerd") + " fix the ordering test")
    self.assertTrue(rows[1].startswith(" " + " " + glyphs.glyph("tasks", "nerd") + " 45% 3/7 "))

  def test_progress_pill_is_grey_with_italic_estimate_and_bold_count(self):
    pill = self.lines()[1]
    self.assertEqual(cell_style(pill, "45%"), ("fg_dim", "surface_1", "i"))
    self.assertEqual(cell_style(pill, "3/7"), ("fg", "surface_1", "b"))
    self.assertEqual(cell_style(pill, glyphs.glyph("tasks", "nerd"))[1], "surface_1")

  def test_pill_text_in_the_plain_tier(self):
    pill = self.lines(tier="plain")[1]
    self.assertTrue(text(pill).startswith("  45% 3/7  \u2192 fix the ordering test"))

  def test_done_agent_shows_no_estimate_and_an_ok_count(self):
    pill = self.lines(rec={"state": "done", "progress": "7/7", "estimate": 100})[1]
    self.assertNotIn("%", text(pill))
    self.assertEqual(cell_style(pill, "7/7")[0], "ok")

  def test_estimate_alone_and_count_alone(self):
    self.assertIn(" 45% ", text(self.lines(rec={"progress": None})[1]))
    pill = self.lines(rec={"estimate": None})[1]
    self.assertNotIn("%", text(pill))
    self.assertIn("3/7", text(pill))

  def test_next_action_is_cut_with_an_ellipsis_and_dropped_without_room(self):
    long_next = "fix the ordering test and then run the whole suite again"
    pill = self.lines(w=44, rec={"next": long_next})[1]
    self.assertLessEqual(pill.w, 44)
    self.assertTrue(text(pill).rstrip().endswith("\u2026"))
    self.assertEqual(cell_style(pill, "fix")[2], "i")
    tight = self.lines(w=20)[1]
    self.assertNotIn("fix", text(tight))

  def test_roadmap_is_a_rail_with_done_current_and_todo_steps(self):
    rows = texts(self.lines())
    gl = glyphs.MILESTONE["nerd"]
    self.assertIn("  \u2503 " + gl["done"] + " state store", rows)
    self.assertIn("  \u2503 " + gl["current"] + " ledger", rows)
    self.assertIn("  \u2502 " + gl["todo"] + " tests", rows)

  def test_roadmap_colours(self):
    ls = self.lines()
    done = next(l for l in ls if "state store" in text(l))
    cur = next(l for l in ls if "ledger" in text(l))
    todo = next(l for l in ls if "tests" in text(l))
    self.assertEqual(cell_style(done, "\u2503")[0], "ok")
    self.assertEqual(cell_style(done, "state store")[0], "fg_dim")
    self.assertEqual(cell_style(cur, "ledger"), ("fg", None, "b"))
    self.assertEqual(cell_style(cur, "\u2503")[0], "blue")
    self.assertEqual(cell_style(todo, "tests")[0], "fg_faint")
    self.assertEqual(cell_style(todo, "\u2502")[0], "surface_2")

  def test_waiting_current_step_is_warn(self):
    cur = next(l for l in self.lines(rec={"state": "waiting"}) if "ledger" in text(l))
    self.assertEqual(cell_style(cur, "\u2503")[0], "warn")

  def test_activity_sits_under_the_current_step(self):
    ls = self.lines(rec={"tool": "bash", "tool_since": NOW - 62})
    rows = texts(ls)
    i = next(i for i, r in enumerate(rows) if "ledger" in r)
    self.assertEqual(rows[i + 1], "  \u2503   " + glyphs.glyph("tool", "nerd") + " bash 1m")

  def test_activity_per_state(self):
    waiting = self.lines(rec={"state": "waiting", "why": "question: A4 or letter?"})
    self.assertTrue(any("question: A4 or letter?" in text(l) for l in waiting))
    self.assertEqual(cell_style(next(l for l in waiting if "A4" in text(l)), "A4")[0], "warn")
    err = self.lines(rec={"state": "error", "why": "rate limit"})
    self.assertEqual(cell_style(next(l for l in err if "rate limit" in text(l)), "rate limit")[0], "error")
    quiet = self.lines(rec={"state": "quiet"})
    q = next(l for l in quiet if "no events for 4m" in text(l))
    self.assertEqual(cell_style(q, "no events")[2], "i")
    done = self.lines(rec={"state": "done"})
    self.assertTrue(any("finished, unread" in text(l) for l in done))
    self.assertFalse(any("finished" in text(l) for l in self.lines()))

  def test_folds_leading_done_steps_one_row_at_a_time(self):
    full = self.lines(tier="plain")
    n = len(full)
    one = layout.detail(detail_ctx("plain", [rich()], rich_facts()), "1", 62, n - 1)
    self.assertEqual(len(one), n - 1)
    self.assertIn("  \u2503 \u2713 2 done  state store \u2026 emit CLI", texts(one))
    self.assertIn("  \u2503 \u2713 event ordering", texts(one))
    two = layout.detail(detail_ctx("plain", [rich()], rich_facts()), "1", 62, n - 2)
    self.assertEqual(len(two), n - 2)
    self.assertIn("  \u2503 \u2713 3 done  state store \u2026 event ordering", texts(two))

  def test_a_fold_row_too_narrow_for_both_names_shows_the_latest_clipped(self):
    ms = [{"label": "read every hook payload in the repro log", "done": True},
          {"label": "map each event to the record it should touch", "done": True},
          {"label": "c", "done": False}, {"label": "d", "done": False}]
    full = self.lines(w=40, tier="plain", rec={"milestones": ms})
    rows = texts(self.lines(w=40, h=len(full) - 1, tier="plain", rec={"milestones": ms}))
    fold = next(r for r in rows if "2 done" in r)
    self.assertIn("2 done  \u2026 map each event", fold)
    self.assertLessEqual(len(fold.rstrip()), 40)
    self.assertTrue(fold.rstrip().endswith("\u2026"))

  def test_fold_row_styles(self):
    n = len(self.lines())
    fold = next(l for l in layout.detail(detail_ctx("nerd", [rich()], rich_facts()), "1", 62, n - 1)
                if "2 done" in text(l))
    self.assertEqual(cell_style(fold, "2 done")[0], "fg_dim")
    self.assertEqual(cell_style(fold, "state store")[2], "i")
    self.assertEqual(cell_style(fold, "state store")[0], "fg_faint")

  def test_fold_only_covers_leading_done_steps(self):
    ms = [{"label": "a", "done": True}, {"label": "b", "done": False}, {"label": "c", "done": True},
          {"label": "d", "done": True}]
    ctx = detail_ctx("plain", [rich(milestones=ms)], rich_facts())
    n = len(layout.detail(ctx, "1", 62, 40))
    rows = texts(layout.detail(ctx, "1", 62, n - 1))
    self.assertFalse(any("done  " in r for r in rows))
    self.assertEqual(len(rows), n - 1)

  def test_short_rows_fold_then_drop_padding_then_cut(self):
    ctx = detail_ctx("plain", [rich()], rich_facts())
    full = len(layout.detail(ctx, "1", 62, 40))
    for h in range(1, full):
      ls = layout.detail(ctx, "1", 62, h)
      self.assertLessEqual(len(ls), h)
    # folded all it can (saves 2), then the pad row before the facts goes, then the end is cut
    rows = texts(layout.detail(ctx, "1", 62, full - 3))
    self.assertEqual(len(rows), full - 3)
    self.assertIn("  \u2503 \u2713 3 done  state store \u2026 event ordering", rows)
    self.assertFalse(any(r.strip() == "" for r in rows[1:]))
    self.assertEqual(rows[0].strip(), "")

  def test_no_milestones_shows_measured_tasks_only(self):
    rows = texts(self.lines(rec={"milestones": None, "tool": "bash", "tool_since": NOW - 5}))
    gl = glyphs.MILESTONE["nerd"]
    self.assertIn("  \u2503 " + gl["done"] + " 3 done", rows)
    self.assertIn("  \u2502 " + gl["todo"] + " 4 to do", rows)
    self.assertTrue(any("bash 5s" in r for r in rows))
    self.assertFalse(any("ledger" in r for r in rows))

  def test_no_milestones_and_all_done(self):
    rows = texts(self.lines(rec={"milestones": None, "progress": "7/7", "state": "done"}))
    self.assertTrue(any(r.endswith(" 7 done") for r in rows))
    self.assertFalse(any("to do" in r for r in rows))

  def test_a_task_list_an_older_version_stored_is_not_shown(self):
    old = {"todos": [{"id": "1", "label": "OLDLIST a", "status": "completed"},
                     {"id": "2", "label": "OLDLIST b", "status": "in_progress"}],
           "task_ids": ["1", "2"], "task_done": ["1"]}
    subs = lambda **kw: [rec("s", "running", parent="1", pane=None, label="job", **kw)]
    for extra in ({}, {"milestones": None}, {"milestones": None, "progress": None}):
      for tier in ("nerd", "plain"):
        for is_open in (False, True):
          new = ctx_of([rich(**extra)] + subs(), tier=tier, facts=rich_facts(), selected="1", open=is_open)
          was = ctx_of([rich(**dict(old, **extra))] + subs(**old), tier=tier, facts=rich_facts(),
                       selected="1", open=is_open)
          for draw in (lambda c: layout.popup(c, 58, 22), lambda c: layout.popup(c, 56, 20, boxed=False),
                       lambda c: layout.cli(c, 132, 26), lambda c: layout.cli(c, 70, 26)):
            self.assertEqual(cells.to_ansi(draw(was)), cells.to_ansi(draw(new)))
    rows = texts(self.lines(rec=old))
    self.assertTrue(any("ledger" in r for r in rows))
    self.assertFalse(any("OLDLIST" in r for r in rows))

  def test_milestones_ignore_junk_items(self):
    junk = [{"label": "ok", "done": True}, "x", None, {"done": True}, {"label": "", "done": 1},
            {"label": "later", "done": False}]
    rows = texts(self.lines(rec={"milestones": junk}))
    self.assertTrue(any(r.endswith("ok") for r in rows))
    self.assertTrue(any(r.endswith("later") for r in rows))
    self.assertFalse(any("None" in r for r in rows))
    self.assertTrue(any(r.endswith("3 done") for r in texts(self.lines(rec={"milestones": "nope"}))))

  def test_long_step_labels_are_cut(self):
    ls = self.lines(w=30, rec={"milestones": [{"label": "x" * 80, "done": False}]})
    for l in ls:
      self.assertLessEqual(l.w, 30)
    self.assertTrue(any(text(l).endswith("\u2026") for l in ls))

  def test_loop_and_drift_lines(self):
    ls = self.lines(rec={"loop": 4, "loop_text": "bash: pytest -x failed 4 times",
                         "drift": 1, "drift_text": "editing migrations the goal never mentioned"})
    loop = next(l for l in ls if "pytest" in text(l))
    drift = next(l for l in ls if "migrations" in text(l))
    self.assertEqual(text(loop), " " + glyphs.glyph("loop", "nerd") + " bash: pytest -x failed 4 times")
    self.assertEqual(cell_style(loop, glyphs.glyph("loop", "nerd")), ("rose", None, "b"))
    self.assertEqual(cell_style(loop, "pytest")[0], "rose")
    self.assertEqual(cell_style(drift, glyphs.glyph("drift", "nerd")), ("orange", None, "b"))
    self.assertEqual(cell_style(drift, "migrations")[0], "orange")
    rows = texts(ls)
    self.assertLess(rows.index(text(loop)), rows.index(text(drift)))

  def test_long_drift_text_wraps_to_two_rows_within_width(self):
    long = "Edited transport code before milestone 5 approval was given, then touched the deploy config too"
    ls = self.lines(w=62, rec={"drift": 1, "drift_text": long})
    rows = texts(ls)
    i = next(n for n, r in enumerate(rows) if "Edited transport" in r)
    g = glyphs.glyph("drift", "nerd") + " "
    self.assertTrue(rows[i].startswith(" " + g + "Edited"))
    self.assertTrue(rows[i + 1].startswith(" " + " " * cells.width(g)))
    self.assertIn("approval", rows[i] + rows[i + 1])
    for l in ls:
      self.assertLessEqual(l.w, 62)
    self.assertEqual(cell_style(ls[i + 1], rows[i + 1].split()[0])[0], "orange")

  def test_drift_text_too_long_for_two_rows_ends_in_an_ellipsis(self):
    ls = self.lines(w=40, rec={"drift": 1, "drift_text": " ".join(["word%d" % n for n in range(40)])})
    rows = texts(ls)
    i = next(n for n, r in enumerate(rows) if "word0" in r)
    self.assertTrue(rows[i + 1].rstrip().endswith("\u2026"))
    self.assertFalse(any("word39" in r for r in rows))
    for l in ls:
      self.assertLessEqual(l.w, 40)

  def test_loop_text_wraps_too_and_a_long_word_is_broken(self):
    ls = self.lines(w=30, rec={"loop": 3, "loop_text": "x" * 70})
    rows = [r for r in texts(ls) if "xxxx" in r]
    self.assertEqual(len(rows), 2)
    self.assertTrue(rows[1].rstrip().endswith("\u2026"))
    for l in ls:
      self.assertLessEqual(l.w, 30)

  def test_loop_and_drift_without_text_say_so_plainly(self):
    rows = texts(self.lines(rec={"loop": 4, "drift": 1}))
    self.assertTrue(any("looping" in r and "4" in r for r in rows))
    self.assertTrue(any("drifting" in r for r in rows))
    self.assertFalse(any("loop_text" in r or "None" in r for r in rows))

  def test_no_loop_or_drift_lines_by_default(self):
    rows = texts(self.lines())
    self.assertFalse(any("looping" in r or "drifting" in r for r in rows))

  def test_facts_are_labelled_columns(self):
    rows = texts(self.lines())
    gl = glyphs.glyph
    ic = lambda k: gl(k, "nerd") + " "
    facts = [r for r in rows if r[:2] == "  " and r[2:9].strip() in ("model", "context", "cache", "tokens")]
    self.assertEqual(len(facts), 4)
    self.assertEqual(facts[0].rstrip(), "  model    " + ic("model") + "sonnet      " + ic("estimator") + "medium")
    self.assertEqual(facts[1].rstrip(), "  context  " + ic("context") + "48%         " + ic("mcp") + "1")
    self.assertEqual(facts[2].rstrip(), "  cache    " + ic("cache") + "88%         55m")
    self.assertEqual(facts[3].rstrip(), "  tokens   " + ic("up") + "233k        " + ic("down") + "21k")

  def test_facts_colour_only_the_icons(self):
    ls = self.lines()
    row = lambda label: next(l for l in ls if text(l).strip().startswith(label))
    gl = lambda k: glyphs.glyph(k, "nerd")
    m = row("model")
    self.assertEqual(cell_style(m, gl("model"))[0], "purple")
    self.assertEqual(cell_style(m, "sonnet"), ("fg", None, ""))
    self.assertEqual(cell_style(m, gl("estimator"))[0], "green")
    self.assertEqual(cell_style(m, "medium")[0], "fg")
    self.assertEqual(cell_style(m, "model")[0], "fg_faint")
    c = row("context")
    self.assertEqual(cell_style(c, gl("context"))[0], cells.ramp(48, "ctx"))
    self.assertEqual(cell_style(c, "48%")[0], "fg")
    self.assertEqual(cell_style(c, gl("mcp"))[0], "red")
    k = row("cache")
    self.assertEqual(cell_style(k, gl("cache"))[0], "green")
    self.assertEqual(cell_style(k, "88%")[0], "fg")
    t = row("tokens")
    self.assertEqual(cell_style(t, gl("up"))[0], "orange")
    self.assertEqual(cell_style(t, gl("down"))[0], "orange")
    self.assertEqual(cell_style(t, "233k")[0], "fg")

  def test_effort_colours_follow_the_statusline(self):
    for eff, col in (("low", "teal"), ("medium", "green"), ("high", "yellow"), ("xhigh", "pink"),
                     ("max", "rose"), ("weird", "red")):
      ls = self.lines(rec={"effort": eff})
      row = next(l for l in ls if text(l).strip().startswith("model"))
      self.assertEqual(cell_style(row, glyphs.glyph("estimator", "nerd"))[0], col, eff)

  def test_cache_icon_follows_the_hit_ramp_and_time_left_turns_cyan_when_short(self):
    gl = lambda k: glyphs.glyph(k, "nerd")
    for hit, col in ((96, "teal"), (88, "green"), (60, "yellow"), (30, "orange")):
      ls = self.lines(facts=rich_facts(cache={"1": {"hit": hit, "expires": NOW + 3000}}))
      row = next(l for l in ls if text(l).strip().startswith("cache"))
      self.assertEqual(cell_style(row, gl("cache"))[0], col, hit)
    ls = self.lines(facts=rich_facts(cache={"1": {"hit": 88, "expires": NOW + 480}}))
    row = next(l for l in ls if text(l).strip().startswith("cache"))
    self.assertIn("8m", text(row))
    self.assertEqual(cell_style(row, "8m"), ("cyan", None, "b"))

  def test_cold_cache_shows_a_white_snowflake_and_no_time(self):
    gl = lambda k: glyphs.glyph(k, "nerd")
    ls = self.lines(facts=rich_facts(cache={"1": {"hit": 40, "expires": 0}}))
    row = next(l for l in ls if text(l).strip().startswith("cache"))
    self.assertEqual(text(row).rstrip(), "  cache    " + gl("cold") + " 40%")
    self.assertEqual(cell_style(row, gl("cold"))[0], "fg")
    plain = self.lines(tier="plain", facts=rich_facts(cache={"1": {"hit": 40, "expires": 0}}))
    prow = next(l for l in plain if text(l).strip().startswith("cache"))
    self.assertEqual(text(prow).rstrip(), "  cache    40%           cold")

  def test_mcp_is_grey_at_zero(self):
    ls = self.lines(rec={"mcp": 0})
    row = next(l for l in ls if text(l).strip().startswith("context"))
    self.assertEqual(cell_style(row, glyphs.glyph("mcp", "nerd"))[0], "fg_faint")
    self.assertEqual(cell_style(row, "0")[0], "fg_faint")

  def test_links_row_from_git_facts_with_info_icons(self):
    facts = rich_facts(git={"1": {"jira": "AB-1979", "pr": 2044}})
    ls = self.lines(facts=facts)
    row = next(l for l in ls if text(l).strip().startswith("links"))
    gl = lambda k: glyphs.glyph(k, "nerd")
    self.assertEqual(text(row).rstrip(), "  links    " + gl("jira") + " AB-1979     " + gl("pr") + " #2044")
    self.assertEqual(cell_style(row, gl("jira"))[0], "info")
    self.assertEqual(cell_style(row, "AB-1979")[0], "fg")
    self.assertEqual((cell_style(row, "AB-1979")[2], row.links), ("", []))  # bare: nothing to open
    plain = self.lines(tier="plain", facts=facts)
    prow = next(l for l in plain if text(l).strip().startswith("links"))
    self.assertEqual(text(prow).rstrip(), "  links    AB-1979       PR #2044")

  def test_jira_source_order_branch_pr_title_session_title_prompt(self):
    def shown(rec=None, git=None, **facts):
      ls = self.lines(rec=rec or {}, facts=rich_facts(git={"1": git or {}}, **facts))
      return next(text(l) for l in ls if text(l).strip().startswith("links")).split()
    every = {"pr_jira": ["AB-2"], "title": "Fix AB-3 export", "prompt_jira": ["AB-4"], "jira": "AB-5"}
    self.assertIn("AB-1", shown(every, {"branch": "feature/AB-1-x", "jira": "AB-1"}))
    self.assertIn("AB-2", shown(every))
    self.assertIn("AB-3", shown(dict(every, pr_jira=None)))
    self.assertIn("AB-4", shown(dict(every, pr_jira=None, title="no key")))
    self.assertIn("AB-5", shown({"jira": "AB-5"}))
    self.assertIn("AB-4", shown(dict(every, pr_jira=None, title="Fix UTF-8"), jira_projects="AB,CD"))

  def test_two_keys_show_the_first_and_a_count(self):
    ls = self.lines(rec={"pr_jira": ["AB-1933", "CD-5"]}, facts=rich_facts(git={"1": {"pr": 2044}}))
    row = next(l for l in ls if text(l).strip().startswith("links"))
    self.assertIn("AB-1933 +1", text(row))
    self.assertIn("#2044", text(row))
    self.assertEqual(cell_style(row, "+1")[0], "fg_mute")
    self.assertLessEqual(row.w, 62)

  def test_the_key_and_the_pr_link_to_their_pages(self):
    base, pr = "https://example.invalid/browse", "https://example.invalid/pull/2044"
    def row(rec=None, **facts):
      ls = self.lines(rec=dict({"pr": 2044, "pr_url": pr, "pr_jira": ["AB-1933", "CD-5"]}, **rec or {}),
                      facts=rich_facts(**facts))
      return next(l for l in ls if text(l).strip().startswith("links"))
    part = lambda l, link: text(l)[link[0]:link[1]].strip()  # every glyph here is one cell
    for b in (base, base + "/", "https://example.invalid", "https://example.invalid/"):
      l = row(jira_url=b)
      self.assertEqual([u for _, _, u in l.links if "browse" in u], [base + "/AB-1933"] * 2)
      self.assertEqual([part(l, x) for x in l.links][1::2], ["AB-1933", "#2044"])
      self.assertEqual({u for _, _, u in l.links}, {base + "/AB-1933", pr})
      self.assertEqual([cell_style(l, t)[2] for t in ("AB-1933", "+1", "#2044")], ["u", "", "u"])
    for b in (None, "", "file:///tmp/", "example.invalid", "javascript:x//", 5):
      self.assertEqual({u for _, _, u in row(jira_url=b).links}, {pr}, b)
    for bad in (None, "file:///x", "https://x/\x1b[2J", 7):
      self.assertEqual(row({"pr_url": bad}).links, [], bad)

  def test_a_pr_number_from_elsewhere_does_not_get_the_records_page(self):
    ls = self.lines(rec={"pr": 3, "pr_url": "https://example.invalid/pull/3"}, facts=rich_facts(git={"1": {"pr": 4}}))
    self.assertEqual(next(l for l in ls if text(l).strip().startswith("links")).links, [])

  def test_the_drill_in_heading_links_too(self):
    ctx = detail_ctx(records=[rich(pr=2044, pr_url="https://example.invalid/pull/2044", jira="AB-1")],
                     facts=rich_facts(jira_url="https://example.invalid"))
    top, sub = layout.panel_head(ctx, "1", back=True, w=62)
    self.assertEqual(top.links, [])
    self.assertEqual([text(sub)[a:b].strip() for a, b, _ in sub.links][1::2], ["AB-1", "#2044"])
    self.assertEqual({u for _, _, u in sub.links},
                     {"https://example.invalid/browse/AB-1", "https://example.invalid/pull/2044"})

  def compact(self, w=56, h=24, **kw):
    ctx = detail_ctx(records=[rich(**kw.pop("rec", {}))], facts=kw.pop("facts", rich_facts()), **kw)
    return texts(layout.detail(ctx, "1", w, h, compact=True))

  def test_redundant(self):
    r = layout._redundant
    self.assertTrue(r("Read code behind items 3 and 4 to extract Jira keys", "Read code behind items 3 and 4"))
    self.assertTrue(r("ledger: write the day files", "ledger"))
    self.assertFalse(r("Write PR fetch and source order tests", "Add dashboard facts"))
    self.assertFalse(r(None, "x"))
    self.assertFalse(r("x", None))

  def test_drill_in_hides_a_next_that_restates_the_current_step(self):
    rows = self.compact(rec={"next": "ledger: write the day files"})
    self.assertFalse(any("day files" in r for r in rows))
    rows = self.compact(rec={"next": "fix the ordering test"})
    self.assertTrue(any("fix the ordering test" in r for r in rows))

  def test_wide_progress_row_drops_a_redundant_next_too(self):
    rows = texts(self.lines(rec={"next": "ledger: write the day files"}))
    self.assertFalse(any("day files" in r for r in rows))

  def test_drill_in_facts_are_two_rows_at_the_bottom(self):
    rows = self.compact(h=24)
    self.assertEqual(len(rows), 24)
    self.assertIn("sonnet", rows[-2])
    self.assertIn("48%", rows[-2])
    self.assertIn("88%", rows[-1])
    self.assertIn("233k", rows[-1])
    self.assertFalse(any(r.strip().startswith(("model", "links")) for r in rows))

  def test_drill_in_activity_sits_beside_the_current_step(self):
    rows = self.compact(rec={"tool": "bash", "tool_since": NOW - 60})
    self.assertTrue(any("ledger" in r and r.rstrip().endswith("bash 1m") for r in rows))

  def test_links_fall_back_to_record_fields(self):
    rows = texts(self.lines(rec={"jira": "CD-5"}))
    self.assertTrue(any("links" in r and "CD-5" in r for r in rows))
    self.assertFalse(any("PR" in r or "#" in r for r in rows))

  def test_fact_rows_without_data_keep_a_dim_dash(self):
    ls = self.lines(rec={"model": None, "effort": None, "context": None, "mcp": None,
                         "tokens_in": None, "tokens_out": None}, facts={})
    rows = {text(l).strip().split(" ")[0]: l for l in ls}
    for lab in ("model", "context", "cache", "tokens", "links"):
      self.assertIn(lab, rows)
      self.assertEqual(text(rows[lab]).split(), [lab, layout.DASH])
      self.assertEqual(cell_style(rows[lab], layout.DASH)[0], "fg_faint")

  def test_effort_without_a_model_still_shows(self):
    rows = texts(self.lines(rec={"model": None}))
    self.assertTrue(any(r.strip().startswith("model") and "medium" in r for r in rows))

  def test_token_formats(self):
    for n, shown in ((950, "950"), (21000, "21k"), (233400, "233k"), (999600, "1M"), (1240000, "1.2M"),
                     ("233k", "233k")):
      rows = texts(self.lines(rec={"tokens_in": n}))
      row = next(r for r in rows if r.strip().startswith("tokens"))
      self.assertIn(" " + shown + " ", row + " ", n)

  def test_garbage_fields_do_not_crash(self):
    bad = {"model": 5, "effort": ["x"], "context": "no", "mcp": {}, "tokens_in": -3, "tokens_out": True,
           "next": 7, "milestones": [[1, 2]], "loop": "x", "loop_text": 3, "drift_text": [], "tool": 5,
           "tool_since": "x", "jira": 4, "progress": "x/y", "estimate": "x"}
    ls = self.lines(rec=bad, facts={"cache": {"1": {"hit": "x", "expires": "y"}}, "git": {"1": 5}})
    self.assertFalse(any("None" in text(l) or "nan" in text(l) for l in ls))

  def test_nothing_known_renders_cleanly(self):
    ctx = detail_ctx("nerd", [rec("1", "idle", label="bare")])
    ls = layout.detail(ctx, "1", 40, 12)
    rows = texts(ls)
    self.assertLessEqual(len(rows), 12)
    for l in ls:
      self.assertLessEqual(l.w, 40)
    self.assertFalse(any(w in r for r in rows for w in ("None", "nan", "undefined", "0/0", "0%")))
    facts = [r for r in rows if r.strip().startswith(("model", "context", "cache", "tokens", "links"))]
    self.assertEqual([r.split()[1] for r in facts], [layout.DASH] * 5)  # a skeleton, no fake zero
    # no trailing pad row left dangling
    self.assertTrue(not rows or rows[-1].strip() != "")

  def test_every_width_and_height_stays_inside(self):
    for tier in ("nerd", "plain"):
      ctx = detail_ctx(tier, [rich(loop=3, drift=1, loop_text="l" * 70, drift_text="d" * 70,
                                    tool="x" * 60, tool_since=NOW - 3)],
                       rich_facts(git={"1": {"jira": "AB-1", "pr": 3}}))
      for w in (80, 62, 40, 24, 12, 3, 1):
        for h in (40, 20, 10, 5, 2, 1):
          ls = layout.detail(ctx, "1", w, h)
          self.assertLessEqual(len(ls), h)
          for l in ls:
            self.assertLessEqual(l.w, w, (tier, w, h, text(l)))

  def test_panel_head_is_face_title_then_repo_and_git(self):
    ctx = sample_ctx("nerd")
    a, b = layout.panel_head(ctx, "swd-emit")
    self.assertEqual(text(a), " " + faces.face("devtools", "nerd") + " swd emit core")
    self.assertEqual(text(b), "   devtools " + glyphs.glyph("worktree", "nerd") + " swd-emit")
    self.assertEqual(cell_style(a, "swd emit core"), ("fg", None, "b"))
    a, b = layout.panel_head(ctx, "swd-emit", back=True)
    self.assertEqual(text(a), " \u2039 " + faces.face("devtools", "nerd") + " swd emit core")
    self.assertEqual(text(b), "    devtools " + glyphs.glyph("worktree", "nerd") + " swd-emit")
    self.assertEqual(cell_style(a, "\u2039")[0], "fg_mute")


class PopupDetailTest(LayoutCase):
  def test_open_replaces_the_list_with_the_selected_agents_detail(self):
    rows = texts(layout.popup_body(sample_ctx("plain", open=True), 62, 23))
    self.assertEqual(len(rows), 23)
    self.assertTrue(any(r.startswith(" \u2039 " + faces.face("devtools", "plain") + " swd emit core")
                        and r.endswith(" 4m") for r in rows))
    self.assertFalse(any("Weekly summary" in r for r in rows))
    self.assertIn("jump", rows[2])
    self.assertEqual(rows[-2], "\u2500" * 62)
    self.assertTrue(rows[-1].startswith(" \u03a3 3.12 $/d"))

  def test_closed_is_the_list(self):
    rows = texts(layout.popup_body(sample_ctx("plain"), 62, 23))
    self.assertTrue(any("Weekly summary" in r for r in rows))
    self.assertFalse(any("\u2039" in r for r in rows))

  def test_open_without_a_known_selection_stays_on_the_list(self):
    ctx = sample_ctx("plain", open=True)
    ctx.selected = "gone"
    rows = texts(layout.popup_body(ctx, 62, 23))
    self.assertTrue(any("Weekly summary" in r for r in rows))

  def test_open_keeps_the_frame_at_every_height_and_width(self):
    for tier in ("nerd", "plain"):
      for h in (4, 6, 8, 12, 23, 28):
        for w in (62, 50):
          body = layout.popup_body(sample_ctx(tier, open=True), w, h)
          self.assertEqual(len(body), h)
          for l in body:
            self.assertLessEqual(l.w, w, (tier, w, h, text(l)))

  def test_open_detail_is_the_inside_of_the_box(self):
    inside = layout.popup_body(sample_ctx("nerd", open=True), 62, 28)
    boxed = layout.popup(sample_ctx("nerd", open=True), 64, 30).rows()
    self.assertEqual(len(boxed), 30)
    for i, line in enumerate(inside):
      self.assertEqual(boxed[i + 1][1:-1], cells.dump_lines([line], 62, 1).split("|")[1].ljust(62))

  def test_open_flag_defaults_to_closed(self):
    self.assertFalse(sample_ctx("nerd").open)
    self.assertTrue(sample_ctx("nerd", open=True).open)


class FooterModeTest(LayoutCase):
  def test_cli_footer_names_the_estimator_with_today_against_the_cap_and_adds_faces(self):
    f = layout.footer(sample_ctx("nerd"), 132, "cli")
    gl = lambda k: glyphs.glyph(k, "nerd")
    self.assertEqual(text(f).rstrip(),
                     " \u03a3 3.12 $/d  \u2502  " + gl("estimator") + " estimator 0.01/0.05 $/d 0.22 $/m   "
                     + gl("bell") + " bell  \u2502  " + gl("faces") + " faces")
    self.assertEqual(cell_style(f, "faces")[1], "surface_1")

  def test_cli_footer_plain(self):
    f = layout.footer(sample_ctx("plain"), 132, "cli")
    self.assertEqual(text(f).rstrip(), " \u03a3 3.12 $/d  \u2502  estimator 0.01/0.05 $/d 0.22 $/m   bell  \u2502  faces")

  def test_cli_footer_pairs_small_spend_in_cents(self):
    s = sample()
    s["facts"]["estimator"].update(today=0.004, cap=0.05)
    f = layout.footer(layout.Ctx(s["records"], facts=s["facts"], tier="plain", now=NOW), 132, "cli")
    self.assertIn("estimator 0.4/5\u00a2/d 0.22 $/m", text(f))

  def test_cli_footer_narrower_than_90_uses_the_popup_form(self):
    self.assertEqual(text(layout.footer(sample_ctx("plain"), 62, "cli")), text(layout.footer(sample_ctx("plain"), 62)))
    self.assertEqual(text(layout.footer(sample_ctx("plain"), 89, "cli")), text(layout.footer(sample_ctx("plain"), 89)))

  def test_cli_footer_without_today_and_cap_keeps_the_month(self):
    s = sample()
    s["facts"]["estimator"] = {"month": 0.22}
    f = layout.footer(layout.Ctx(s["records"], facts=s["facts"], tier="plain", now=NOW), 132, "cli")
    self.assertIn("estimator 0.22 $/m", text(f))
    self.assertNotIn("$/d 0.22", text(f))

  def test_cli_footer_toggle_icons_still_carry_state(self):
    s = sample()
    s["facts"]["toggles"] = {"est": True, "bell": False}
    f = layout.footer(layout.Ctx(s["records"], facts=s["facts"], tier="nerd", now=NOW), 132, "cli")
    self.assertEqual(cell_style(f, glyphs.glyph("estimator", "nerd"))[0], "ok")
    self.assertEqual(cell_style(f, glyphs.glyph("bell", "nerd"))[0], "fg_faint")
    self.assertIn("s", cell_style(f, "bell")[2])


class CliTest(LayoutCase):
  def test_columns_are_list_50_then_a_rule_then_the_detail(self):
    rows = cells.Grid.rows(layout.cli(sample_ctx("nerd"), 132, 26))
    body = rows[4:-2]
    for r in body:
      self.assertEqual(r[50], "\u2502")
    # no heading beside the list: the selected row is the heading; the detail starts at once
    self.assertNotIn("swd emit core", "".join(r[51:] for r in body))
    self.assertTrue(rows[5][51:].lstrip().startswith(glyphs.glyph("tasks", "nerd")))
    self.assertEqual(rows[-2], "\u2500" * 132)

  def test_header_strip_then_footer_bracket_the_body(self):
    rows = cells.Grid.rows(layout.cli(sample_ctx("nerd"), 132, 26))
    self.assertIn(" SWD ", rows[0])
    self.assertEqual(rows[1], "\u2500" * 132)
    self.assertIn("jump", rows[2])
    self.assertEqual(rows[3].strip(), "")
    self.assertIn("estimator", rows[-1])

  def test_list_scrolls_so_the_footer_always_shows(self):
    for h in (12, 16, 26):
      rows = cells.Grid.rows(layout.cli(sample_ctx("nerd"), 132, h))
      self.assertEqual(len(rows), h)
      self.assertIn("estimator", rows[-1])
      self.assertTrue(any(faces.face("devtools", "nerd") + " " + glyphs.state_glyph("running", "nerd") + " swd emit core" in r for r in rows))

  def test_wide_cli_shows_the_headless_group_when_it_fits(self):
    rows = cells.Grid.rows(layout.cli(sample_ctx("nerd"), 132, 40))
    self.assertTrue(any("headless" in r for r in rows))
    self.assertTrue(any("inbox-triage" in r for r in rows))

  def test_narrow_never_overflows_and_keeps_height(self):
    for tier in ("nerd", "plain"):
      for w in (132, 100, 90, 89, 80, 62, 50, 40, 30, 20):
        for h in (26, 21, 12, 6, 3):
          grid = layout.cli(sample_ctx(tier), w, h)
          self.assertEqual((grid.w, grid.h), (w, h))
          for line in layout.cli_body(sample_ctx(tier), w, h):
            self.assertLessEqual(line.w, w, (tier, w, h, text(line)))

  def test_narrow_is_the_compact_layout(self):
    for w, h in ((62, 40), (89, 21)):
      ctx = sample_ctx("plain")
      self.assertEqual(texts(layout.cli_body(ctx, w, h)), texts(layout.popup_body(ctx, w, h)))
    rows = texts(layout.cli_body(sample_ctx("plain"), 62, 40))
    self.assertIn("est 0.22 $/m", rows[-1])
    self.assertNotIn(" SWD ", rows[0])
    i = next(i for i, r in enumerate(rows) if "Weekly summary" in r)
    self.assertIn("notes", rows[i + 1])

  def test_narrow_drill_in_shows_the_heading_and_the_whole_detail(self):
    rows = texts(layout.cli_body(sample_ctx("plain", open=True), 70, 40))
    self.assertTrue(any(r.startswith(" \u2039 ") and "swd emit core" in r for r in rows))
    # the drill-in's two fact rows (plain names the bare numbers), no labelled grid
    self.assertTrue(any("ctx " in r and "mcp " in r for r in rows))
    self.assertTrue(any("cache " in r and "\u2191 " in r for r in rows))
    self.assertFalse(any(r.strip().startswith(("model", "links")) for r in rows))

  def test_renders_to_ansi_with_the_detail_open(self):
    for grid in (layout.cli(sample_ctx("nerd"), 132, 26),
                 layout.popup(sample_ctx("nerd", open=True, t_ms=1500), 64, 30)):
      out = cells.to_ansi(grid)
      self.assertIn("swd emit core", out)
      self.assertIn("\x1b[38;2;", out)

  def test_empty_ctx_and_garbage_do_not_crash(self):
    grid = layout.cli(ctx_of([]), 132, 26)
    self.assertEqual((grid.w, grid.h), (132, 26))
    layout.cli(ctx_of([], facts={"limits": 5}), 60, 20)
    layout.cli(ctx_of([rec("1", "running", branch=5)], facts={"cache": {"1": None}}), 100, 20)

  def test_no_selection_leaves_the_detail_panel_blank(self):
    s = sample()
    ctx = layout.Ctx(s["records"], facts=s["facts"], tier="nerd", now=NOW)
    rows = cells.Grid.rows(layout.cli(ctx, 132, 26))
    self.assertFalse(any("model" in r[51:] for r in rows))
    self.assertTrue(any(faces.face("devtools", "nerd") in r[:50] for r in rows))


if __name__ == "__main__":
  unittest.main()
