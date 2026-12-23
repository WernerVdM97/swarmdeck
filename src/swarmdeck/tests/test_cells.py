import math
import os
import random
import shutil
import tempfile
import unittest
from unittest import mock

from swarmdeck.ui import cells
from swarmdeck.ui.cells import Cell, Grid, L, Line

HERE = os.path.dirname(__file__)
FIXTURE = os.path.join(HERE, "fixtures", "ui", "dump_small.txt")

WIDE = "\u4e2d"      # East Asian Wide: two cells
MARK = "\u0301"      # combining acute: zero cells
FACE = "\U000F0BC9"  # Private Use Area: one cell
CSI = "\x1b["
URL = "https://example.invalid/browse/AB-1"
OPEN = "\x1b]8;;" + URL + "\x1b\\"
CLOSE = "\x1b]8;;\x1b\\"
RED = CSI + "38;2;243;139;168m"
BLUE = CSI + "38;2;137;180;250m"


def sgr(*params):
  return CSI + ";".join(params) + "m"


class PaletteCase(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    themes = os.path.join(self.tmp, "themes")
    state = os.path.join(self.tmp, "state")
    os.makedirs(themes)
    os.makedirs(state)
    with open(os.path.join(themes, "catppuccin-mocha.env"), "w") as f:
      f.write("red=#f38ba8\nblue=#89b4fa\nbg_sunk=#1c1c1c\norange=#fab387\n")
    p = mock.patch.dict(os.environ, {"SWD_PALETTE": os.path.join(themes, "catppuccin-mocha.env"),
                                    "XDG_STATE_HOME": state})
    p.start()
    self.addCleanup(p.stop)


def small_lines():
  """The lines dump_small.gen.js builds with the picker's engine."""
  return [
    L().add(" swd ", "dark", "peach", "b").add("  ").add(FACE + " 3", "blue")
      .right(L().add("12:04", "overlay1"), 20),
    L("grey").add(" ").add(cells.fit("a long agent title here", 12), "text", None, "b").to(20),
    L().add("\u251c ").add("run", "blue").add(cells.fit("ab", 6, "r")).add(cells.fit("x", 5, "c")),
    L().add("0123456789").cat(L("grey").add("abcdefghijkl")),
    L().add("over the right edge, twenty+", "text"),
    L().add("cut me please", "text").cut(8),
    L().add("\u2588\u2588\u2591\u2591", "green"),
  ]


class WidthAndFitTest(unittest.TestCase):
  def test_width(self):
    self.assertEqual(cells.width("ab"), 2)
    self.assertEqual(cells.width(WIDE), 2)
    self.assertEqual(cells.width("e" + MARK), 1)
    self.assertEqual(cells.width(FACE), 1)
    self.assertEqual(cells.width(""), 0)
    self.assertEqual(cells.width(None), 0)

  def test_fit_pads_left_right_centre(self):
    self.assertEqual(cells.fit("ab", 5), "ab   ")
    self.assertEqual(cells.fit("ab", 5, "r"), "   ab")
    self.assertEqual(cells.fit("ab", 5, "c"), " ab  ")
    self.assertEqual(cells.fit("x", 4, "c"), " x  ")

  def test_fit_cuts_with_ellipsis(self):
    self.assertEqual(cells.fit("abcdef", 4), "abc\u2026")
    self.assertEqual(cells.fit("abcd", 4), "abcd")
    self.assertEqual(cells.fit("abcdef", 1), "\u2026")
    self.assertEqual(cells.fit("abc", 0), "")
    self.assertEqual(cells.fit(None, 3), "   ")

  def test_fit_counts_cells_not_characters(self):
    out = cells.fit(WIDE * 3, 4)  # 6 cells: one wide glyph and the ellipsis fit in 3, pad to 4
    self.assertEqual(out, WIDE + "\u2026 ")
    self.assertEqual(cells.width(out), 4)
    self.assertEqual(cells.width(cells.fit("e" + MARK + "bcd", 3)), 3)


class LineTest(unittest.TestCase):
  def test_add_skips_empty_and_tracks_width(self):
    l = L().add("").add(None).add("ab", "red", "bar", "b").add(WIDE)
    self.assertEqual(l.r, [("ab", "red", "bar", "b"), (WIDE, None, None, "")])
    self.assertEqual(l.w, 4)

  def test_sp_and_to(self):
    l = L().add("ab").sp(2, "bar").sp(0).sp(-3)
    self.assertEqual((l.w, l.r[1]), (4, ("  ", None, "bar", "")))
    l.to(7)
    self.assertEqual(l.w, 7)
    l.to(5)  # never shrinks
    self.assertEqual(l.w, 7)

  def test_cat_inherits_background_only_where_run_has_none(self):
    inner = L("grey").add("a").add("b", None, "red")
    out = L().add("x").cat(inner)
    self.assertEqual(out.r[1:], [("a", None, "grey", ""), ("b", None, "red", "")])
    self.assertEqual(out.w, 3)
    plain = L().cat(L().add("z"))
    self.assertEqual(plain.r, [("z", None, None, "")])

  def test_right_aligns_to_column(self):
    l = L().add("ab").right(L().add("12:04"), 10)
    self.assertEqual("".join(r[0] for r in l.r), "ab   12:04")
    self.assertEqual(l.w, 10)

  def test_cut_trims_runs(self):
    l = L().add("abc", "red").add("defg", "blue").cut(5)
    self.assertEqual(l.r, [("abc", "red", None, ""), ("de", "blue", None, "")])
    self.assertEqual(l.w, 5)

  def test_cut_is_noop_when_it_fits(self):
    l = L().add("abc")
    self.assertIs(l.cut(3), l)
    self.assertEqual(l.r, [("abc", None, None, "")])

  def test_cut_zero_and_negative(self):
    self.assertEqual(L().add("abc").cut(0).r, [])
    self.assertEqual(L().add("abc").cut(-2).w, 0)

  def test_cut_through_a_wide_glyph_leaves_a_space(self):
    l = L().add("a" + WIDE + "b").cut(2)
    self.assertEqual(l.r, [("a ", None, None, "")])
    self.assertEqual(l.w, 2)

  def test_cut_keeps_a_mark_with_its_base(self):
    l = L().add("a" + MARK + "bc").cut(1)
    self.assertEqual(l.r[0][0], "a" + MARK)
    self.assertEqual(l.w, 1)

  def test_copy_is_independent(self):
    a = L("grey").add("abc")
    b = a.copy()
    b.add("d")
    self.assertEqual((a.w, b.w, b.bg), (3, 4, "grey"))


class HelperTest(unittest.TestCase):
  def test_bar(self):
    self.assertEqual(cells.bar(0.5, 4, "#", "-"), "##--")
    self.assertEqual(cells.bar(0.5, 5, "#", "-"), "###--")  # JS rounding: .5 goes up
    self.assertEqual(cells.bar(2, 3, "#", "-"), "###")
    self.assertEqual(cells.bar(-1, 3, "#", "-"), "---")

  def test_smooth(self):
    self.assertEqual(cells.smooth(0.5, 4), ("\u2588\u2588", "", "  "))
    self.assertEqual(cells.smooth(0.375, 4), ("\u2588", "\u258c", "  "))
    self.assertEqual(cells.smooth(1, 3), ("\u2588\u2588\u2588", "", ""))
    self.assertEqual(cells.smooth(0, 3), ("", "", "   "))

  def test_spark(self):
    self.assertEqual(cells.spark([0, 1, 2, 4]), "\u2581\u2583\u2585\u2588")
    self.assertEqual(cells.spark([0, 0]), "\u2581\u2581")
    self.assertEqual(cells.spark([]), "")
    self.assertEqual(cells.spark([1, 2], "ab"), "bb")

  def test_braille(self):
    self.assertEqual(cells.braille([4, 4]), chr(0x2800 + 0x47 + 0xB8))
    self.assertEqual(cells.braille([0, 0]), "\u2800")
    self.assertEqual(cells.braille([4]), chr(0x2800 + 0x47))  # odd tail reads as 0
    self.assertEqual(len(cells.braille([1, 2, 3, 4, 2])), 3)

  def test_ramp_returns_palette_names(self):
    self.assertEqual(cells.ramp(96, "lim"), "red")
    self.assertEqual(cells.ramp(95, "lim"), "red")
    self.assertEqual(cells.ramp(94, "lim"), "rose")
    self.assertEqual(cells.ramp(50, "lim"), "yellow")
    self.assertEqual(cells.ramp(10, "lim"), "teal")
    self.assertEqual(cells.ramp(97, "ctx"), "red")
    self.assertEqual(cells.ramp(60, "ctx"), "green")
    self.assertEqual(cells.ramp(59, "ctx"), "teal")

  def test_none_and_non_finite_numbers_count_as_zero(self):
    bad = (None, float("nan"), float("inf"), float("-inf"))
    for v in bad:
      self.assertEqual(cells.bar(v, 3, "#", "-"), "---")
      self.assertEqual(cells.smooth(v, 3), ("", "", "   "))
      self.assertEqual(cells.ramp(v), "teal")
      self.assertEqual(cells.ramp(v, "ctx"), "teal")
      self.assertEqual(cells.frame(v, "abc", 100), "a")
    self.assertEqual(cells.spark(list(bad)), "\u2581" * 4)
    self.assertEqual(cells.spark([None, 1, float("nan"), 2]), "\u2581\u2585\u2581\u2588")
    self.assertEqual(cells.braille(list(bad)), "\u2800\u2800")
    self.assertEqual(cells.braille([None, 4, float("inf")]), chr(0x2800 + 0xB8) + "\u2800")

  def test_frame(self):
    self.assertEqual(cells.frame(0, "abc", 100), "a")
    self.assertEqual(cells.frame(250, "abc", 100), "c")
    self.assertEqual(cells.frame(300, "abc", 100), "a")


class GridPutTest(unittest.TestCase):
  def test_blank_grid(self):
    g = Grid(4, 2, bg="bar")
    self.assertEqual((g.w, g.h), (4, 2))
    self.assertEqual(g.rows(), ["    ", "    "])
    self.assertEqual(g.cell(0, 0), Cell(" ", None, "bar", 0))

  def test_put_writes_text_and_style(self):
    g = Grid(6, 1)
    end = g.put(1, 0, "ab", "red", "bar", "bi")
    self.assertEqual(end, 3)
    self.assertEqual(g.rows(), [" ab   "])
    self.assertEqual(g.cell(1, 0), Cell("a", "red", "bar", cells.BOLD | cells.ITALIC))
    self.assertEqual(g.cell(3, 0), Cell(" ", None, None, 0))

  def test_flag_letters(self):
    g = Grid(6, 1)
    g.put(0, 0, "abcdef", None, None, "bdiurk")
    self.assertEqual(g.cell(0, 0)[3], cells.BOLD | cells.DIM | cells.ITALIC | cells.UNDERLINE
                     | cells.REVERSE | cells.BLINK)
    g.put(0, 0, "a", None, None, "")
    self.assertEqual(g.cell(0, 0)[3], 0)

  def test_clips_at_right_edge(self):
    g = Grid(4, 1)
    end = g.put(2, 0, "abcdef")
    self.assertEqual(g.rows(), ["  ab"])
    self.assertEqual(end, 8)  # the cursor still advances by the full width

  def test_clips_left_and_outside_rows(self):
    g = Grid(4, 2)
    g.put(-2, 0, "abcd")
    g.put(0, 5, "zz")
    g.put(0, -1, "zz")
    self.assertEqual(g.rows(), ["cd  ", "    "])

  def test_wide_glyph_takes_two_cells(self):
    g = Grid(5, 1)
    end = g.put(1, 0, "a" + WIDE + "b")
    self.assertEqual(end, 5)
    self.assertEqual(g.rows(), [" a" + WIDE + "b"])  # text layer: the continuation adds nothing
    self.assertEqual(g.cell(1, 0)[0], "a")
    self.assertEqual(g.cell(2, 0)[0], WIDE)
    self.assertEqual(g.cell(3, 0)[0], cells.CONT)
    self.assertEqual(g.cell(3, 0)[1:4], (None, None, 0))
    self.assertEqual(g.cell(4, 0)[0], "b")

  def test_continuation_shares_style(self):
    g = Grid(3, 1)
    g.put(0, 0, WIDE, "red", "bar", "b")
    self.assertEqual(g.cell(0, 0), Cell(WIDE, "red", "bar", cells.BOLD))
    self.assertEqual(g.cell(1, 0), Cell(cells.CONT, "red", "bar", cells.BOLD))

  def test_wide_glyph_split_by_the_right_edge_becomes_a_space(self):
    g = Grid(3, 1)
    g.put(2, 0, WIDE, "red", "bar")
    self.assertEqual(g.cell(2, 0), Cell(" ", "red", "bar", 0))
    self.assertEqual(g.rows(), ["   "])

  def test_wide_glyph_split_by_the_left_edge_becomes_a_space(self):
    g = Grid(3, 1)
    g.put(-1, 0, WIDE + "b", "red")
    self.assertEqual(g.cell(0, 0), Cell(" ", "red", None, 0))
    self.assertEqual(g.cell(1, 0)[0], "b")

  def test_zero_width_mark_attaches_to_previous_cell(self):
    g = Grid(4, 1)
    end = g.put(0, 0, "e" + MARK + "x")
    self.assertEqual(end, 2)
    self.assertEqual(g.cell(0, 0)[0], "e" + MARK)
    self.assertEqual(g.cell(1, 0)[0], "x")
    self.assertEqual(g.rows(), ["e" + MARK + "x  "])

  def test_zero_width_mark_after_wide_glyph_attaches_to_its_leader(self):
    g = Grid(4, 1)
    g.put(0, 0, WIDE + MARK)
    self.assertEqual(g.cell(0, 0)[0], WIDE + MARK)
    self.assertEqual(g.cell(1, 0)[0], cells.CONT)

  def test_leading_or_clipped_zero_width_mark_is_dropped(self):
    g = Grid(2, 1)
    g.put(0, 0, MARK + "a")
    self.assertEqual(g.rows(), ["a "])
    g.put(5, 0, "a" + MARK)  # fully off-grid
    g.put(-1, 0, "a" + MARK + "b")  # the clipped base takes its mark with it
    self.assertEqual(g.rows(), ["b "])

  def test_wide_glyph_without_bg_uses_the_leaders_bg_for_both_halves(self):
    g = Grid(4, 1)
    g.put(0, 0, "a", None, "bar")
    g.put(1, 0, "b", None, "peach")
    g.put(0, 0, WIDE, "red")
    self.assertEqual(g.cell(0, 0), Cell(WIDE, "red", "bar", 0))
    self.assertEqual(g.cell(1, 0), Cell(cells.CONT, "red", "bar", 0))

  def test_overwriting_the_right_half_of_a_wide_glyph_blanks_the_left(self):
    g = Grid(4, 1)
    g.put(0, 0, WIDE + "ab", "red", "bar")
    g.put(1, 0, "x")
    self.assertEqual(g.rows(), [" xab"])
    self.assertEqual(g.cell(0, 0), Cell(" ", None, "bar", 0))

  def test_overwriting_the_left_half_of_a_wide_glyph_blanks_the_right(self):
    g = Grid(4, 1)
    g.put(0, 0, "a" + WIDE + "b", None, "bar")
    g.put(1, 0, "x")
    self.assertEqual(g.rows(), ["ax b"])
    self.assertEqual(g.cell(2, 0), Cell(" ", None, "bar", 0))

  def test_wide_glyph_over_halves_of_two_wide_glyphs(self):
    g = Grid(6, 1)
    g.put(0, 0, WIDE + WIDE + WIDE)
    g.put(1, 0, "\u6587")
    self.assertEqual(g.rows(), [" \u6587 " + WIDE])
    self.assertEqual([c[0] for c in g.row(0)], [" ", "\u6587", cells.CONT, " ", WIDE, cells.CONT])

  def test_background_none_keeps_what_is_there(self):
    g = Grid(3, 1, bg="bar")
    g.put(0, 0, "a", "red")
    self.assertEqual(g.cell(0, 0), Cell("a", "red", "bar", 0))
    g.put(0, 0, "b", None, "peach")
    self.assertEqual(g.cell(0, 0), Cell("b", None, "peach", 0))

  def test_control_characters_never_reach_the_grid(self):
    g = Grid(5, 1)
    g.put(0, 0, "a\x1b[31m\tb")
    self.assertEqual(g.rows(), ["a [31"])
    self.assertEqual(g.cell(1, 0)[0], " ")
    g.put(0, 0, "\t\n\x7f")
    self.assertEqual(g.rows(), ["   31"])

  def test_unsafe_characters_become_spaces(self):
    bad = "\ud800\udfff\u2028\u2029\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
    g = Grid(len(bad) + 2, 1)
    end = g.put(0, 0, "a" + bad + "b")
    self.assertEqual(end, len(bad) + 2)
    self.assertEqual(g.rows(), ["a" + " " * len(bad) + "b"])
    self.assertEqual(cells.to_ansi(g).encode("utf-8").count(b"\xe2\x80"), 0)

  def test_unsafe_characters_do_not_break_the_ansi_encoding(self):
    g = Grid(4, 1)
    g.put(0, 0, "\ud83d\u202e" + WIDE)
    cells.to_ansi(g).encode("utf-8")
    cells.to_ansi(g, Grid(4, 1)).encode("utf-8")

  def test_fill_maps_unsafe_characters_like_put(self):
    g = Grid(3, 1)
    for ch in ("\ud800", "\u202e", "\u2028", "\x00", "\u2069"):
      g.fill(0, 0, 3, 1, None, ch)
      self.assertEqual(g.rows(), ["   "])
    cells.to_ansi(g).encode("utf-8")

  def test_fill_clips_and_styles(self):
    g = Grid(4, 3)
    g.fill(2, 1, 5, 5, "bar")
    self.assertEqual(g.cell(2, 1), Cell(" ", None, "bar", 0))
    self.assertEqual(g.cell(3, 2), Cell(" ", None, "bar", 0))
    self.assertEqual(g.cell(1, 1), Cell(" ", None, None, 0))
    g.fill(0, 0, 2, 1, "peach", "#", "red", "b")
    self.assertEqual(g.cell(1, 0), Cell("#", "red", "peach", cells.BOLD))
    self.assertEqual(g.rows()[0], "##  ")

  def test_fill_over_half_a_wide_glyph_blanks_the_other_half(self):
    g = Grid(4, 1)
    g.put(0, 0, WIDE + "ab")
    g.fill(1, 0, 1, 1, "bar")
    self.assertEqual(g.rows(), ["  ab"])

  def test_fill_rejects_non_single_cell_characters(self):
    with self.assertRaises(ValueError):
      Grid(2, 1).fill(0, 0, 1, 1, None, WIDE)

  def test_copy_and_equality(self):
    g = Grid(3, 1)
    g.put(0, 0, "ab")
    h = g.copy()
    self.assertEqual(g, h)
    h.put(0, 0, "x")
    self.assertNotEqual(g, h)
    self.assertEqual(g.rows(), ["ab "])


class GridLineTest(unittest.TestCase):
  def test_put_line_draws_runs_with_line_background(self):
    g = Grid(8, 1)
    l = L("grey").add("ab", "red", None, "b").add("c", None, "bar")
    end = g.put_line(1, 0, l)
    self.assertEqual(g.rows(), [" abc" + " " * 4])
    self.assertEqual(g.cell(1, 0), Cell("a", "red", "grey", cells.BOLD))
    self.assertEqual(g.cell(3, 0), Cell("c", None, "bar", 0))
    self.assertEqual(g.cell(4, 0)[2], "grey")  # padded to the grid edge in the line's bg
    self.assertEqual(g.cell(0, 0)[2], None)
    self.assertEqual(end, 8)

  def test_zero_width_mark_at_the_start_of_a_run_attaches_across_runs(self):
    g = Grid(4, 1)
    g.put_line(0, 0, L().add("e", "red").add(MARK + "x", "blue"))
    self.assertEqual(g.cell(0, 0)[0], "e" + MARK)
    self.assertEqual(g.cell(1, 0)[0], "x")
    g = Grid(4, 1)
    g.put_line(0, 0, L().add(WIDE).add(MARK, "blue"))
    self.assertEqual(g.cell(0, 0)[0], WIDE + MARK)
    g = Grid(4, 1)
    g.put_line(0, 0, L().add(MARK, "blue").add("a"))
    self.assertEqual(g.rows(), ["a   "])

  def test_an_ascii_run_unpairs_wide_glyphs_only_at_its_edges(self):
    g = Grid(8, 1, "base")
    g.put(0, 0, WIDE + WIDE + WIDE)  # cells 0-1, 2-3, 4-5
    end = g.put(3, 0, "ab", "red")  # starts on a continuation, ends on a leader
    self.assertEqual(end, 5)
    self.assertEqual(g.rows(), [WIDE + cells.CONT + " ab " + "  "])
    self.assertEqual(g.cell(2, 0), Cell(" ", None, "base", 0))
    self.assertEqual(g.cell(5, 0), Cell(" ", None, "base", 0))
    self.assertEqual(g.cell(3, 0)[1:4], ("red", "base", 0))  # bg None keeps the cell's

  def test_an_ascii_run_clipped_at_either_edge(self):
    g = Grid(4, 1)
    self.assertEqual(g.put(-2, 0, "abcd"), 2)
    self.assertEqual(g.rows(), ["cd  "])
    self.assertEqual(g.put(3, 0, "xyz"), 6)
    self.assertEqual(g.rows(), ["cd x"])
    self.assertEqual(g.put(0, 5, "off"), 3)  # a row off the grid draws nothing
    self.assertEqual(g.put(9, 0, "far"), 12)
    self.assertEqual(g.rows(), ["cd x"])

  def test_a_mark_after_an_ascii_run_attaches_to_its_last_char(self):
    g = Grid(4, 1)
    g.put_line(0, 0, L().add("ab").add(MARK, "blue"))
    self.assertEqual(g.cell(1, 0)[0], "b" + MARK)
    g = Grid(2, 1)
    g.put_line(0, 0, L().add("abc").add(MARK), 3)  # last char cut: the mark is dropped
    self.assertEqual(g.rows(), ["ab"])

  def test_put_line_width_cuts_and_pads(self):
    g = Grid(10, 1)
    g.put_line(0, 0, L().add("abcdefgh"), 5)
    self.assertEqual(g.rows(), ["abcde     "])
    g.put_line(0, 0, L().add("ab"), 4)
    self.assertEqual(g.rows(), ["ab  e     "])

  def test_put_line_does_not_mutate_the_line(self):
    l = L().add("abcdef")
    Grid(3, 1).put_line(0, 0, l)
    self.assertEqual(l.w, 6)

  def test_from_lines_pads_rows_and_cuts_like_to_html(self):
    g = Grid.from_lines([L().add("abcdef"), L("grey").add("x")], 4, 3)
    self.assertEqual(g.rows(), ["abcd", "x   ", "    "])
    self.assertEqual(g.cell(3, 1)[2], "grey")
    self.assertEqual(g.cell(0, 2), Cell(" ", None, None, 0))

  def test_from_lines_background(self):
    g = Grid.from_lines([L().add("a")], 2, 1, bg="bar")
    self.assertEqual(g.cell(1, 0), Cell(" ", None, "bar", 0))


class ToAnsiTest(PaletteCase):
  def test_full_render(self):
    g = Grid(3, 2)
    g.put(0, 0, "a", "red")
    out = cells.to_ansi(g)
    self.assertEqual(out, CSI + "0m" + CSI + "1;1H" + RED + "a" + CSI + "39m" + "  "
                     + CSI + "2;1H" + "   ")

  def test_computed_hex_colour_is_used_directly(self):
    g = Grid(2, 1)
    g.put(0, 0, "a", "#102030")
    g.put(1, 0, "b", "#12345")
    out = cells.to_ansi(g)
    self.assertIn(CSI + "38;2;16;32;48m" + "a", out)
    self.assertIn(CSI + "39m" + "b", out)

  def test_one_style_change_per_run(self):
    g = Grid(3, 1)
    g.put(0, 0, "abc", "red")
    self.assertEqual(cells.to_ansi(g), CSI + "0m" + CSI + "1;1H" + RED + "abc" + CSI + "0m")

  def test_fg_change_emits_only_the_fg(self):
    g = Grid(2, 1)
    g.put(0, 0, "a", "red")
    g.put(1, 0, "b", "blue")
    self.assertEqual(cells.to_ansi(g),
                     CSI + "0m" + CSI + "1;1H" + RED + "a" + BLUE + "b" + CSI + "0m")

  def test_flags_and_colours_share_one_sequence_off_then_on_then_colours(self):
    g = Grid(3, 1)
    g.put(0, 0, "a", "red", "bg_sunk", "b")
    g.put(1, 0, "b", "red", "bg_sunk", "")
    g.put(2, 0, "c", "blue", "bg_sunk", "bi")
    out = cells.to_ansi(g)
    bgp = "48;2;28;28;28"
    self.assertEqual(out, CSI + "0m" + CSI + "1;1H"
                     + sgr("1", "38;2;243;139;168", bgp) + "a"
                     + sgr("22") + "b"
                     + sgr("1", "3", "38;2;137;180;250") + "c"
                     + CSI + "0m")

  def test_removing_bold_keeps_dim(self):
    g = Grid(2, 1)
    g.put(0, 0, "a", None, None, "bd")
    g.put(1, 0, "b", None, None, "d")
    out = cells.to_ansi(g)
    self.assertEqual(out, CSI + "0m" + CSI + "1;1H" + sgr("1", "2") + "a" + sgr("22", "2") + "b"
                     + CSI + "0m")

  def test_each_flag_has_its_own_code_and_off_code(self):
    g = Grid(2, 1)
    g.put(0, 0, "a", None, None, "diurk")
    g.put(1, 0, "b", None, None, "")
    out = cells.to_ansi(g)
    self.assertEqual(out, CSI + "0m" + CSI + "1;1H" + sgr("2", "3", "4", "5", "7") + "a"
                     + sgr("22", "23", "24", "25", "27") + "b")

  def test_unknown_palette_name_falls_back_to_default_colour(self):
    g = Grid(2, 1)
    g.put(0, 0, "a", "nosuch", "alsonot")
    g.put(1, 0, "b", "red")
    out = cells.to_ansi(g)
    self.assertEqual(out, CSI + "0m" + CSI + "1;1H" + "a" + RED + "b" + CSI + "0m")

  def test_two_names_with_one_colour_are_one_run(self):
    with open(os.environ["SWD_PALETTE"], "a") as f:
      f.write("error=#f38ba8\n")
    g = Grid(2, 1)
    g.put(0, 0, "a", "red")
    g.put(1, 0, "b", "error")
    self.assertEqual(cells.to_ansi(g), CSI + "0m" + CSI + "1;1H" + RED + "ab" + CSI + "0m")

  def test_wide_glyph_continuation_emits_nothing(self):
    g = Grid(3, 1)
    g.put(0, 0, WIDE + "b")
    self.assertEqual(cells.to_ansi(g), CSI + "0m" + CSI + "1;1H" + WIDE + "b")

  def test_mark_travels_with_its_base(self):
    g = Grid(2, 1)
    g.put(0, 0, "e" + MARK)
    self.assertEqual(cells.to_ansi(g), CSI + "0m" + CSI + "1;1H" + "e" + MARK + " ")

  def test_style_carries_across_rows_and_the_cursor_is_repositioned(self):
    g = Grid(2, 2)
    g.put(1, 0, "a", "red")
    g.put(0, 1, "b", "red")
    out = cells.to_ansi(g)
    self.assertEqual(out, CSI + "0m" + CSI + "1;1H" + " " + RED + "a"
                     + CSI + "2;1H" + "b" + CSI + "39m" + " ")


class ToAnsiDiffTest(PaletteCase):
  def pair(self):
    prev = Grid(5, 2)
    cur = prev.copy()
    return prev, cur

  def test_identical_frames_emit_nothing(self):
    prev, cur = self.pair()
    self.assertEqual(cells.to_ansi(cur, prev), "")

  def test_unchanged_rows_are_skipped_without_resolving_their_cells(self):
    prev, cur = self.pair()
    cur.put(2, 1, "x", "red")
    calls = []
    real = cells._Resolver.key
    with mock.patch.object(cells._Resolver, "key", lambda self, c: calls.append(c) or real(self, c)):
      cells.to_ansi(cur, prev)
      self.assertEqual(len(calls), 2 * cur.w)  # row 1 only, against its previous row
      del calls[:]
      cells.to_ansi(cur, cur.copy())
    self.assertEqual(calls, [])

  def test_one_changed_cell(self):
    prev, cur = self.pair()
    cur.put(2, 1, "x", "red")
    self.assertEqual(cells.to_ansi(cur, prev), CSI + "2;3H" + RED + "x" + CSI + "0m")

  def test_adjacent_changes_share_one_cursor_move(self):
    prev, cur = self.pair()
    cur.put(1, 0, "xy", "red")
    self.assertEqual(cells.to_ansi(cur, prev), CSI + "1;2H" + RED + "xy" + CSI + "0m")

  def test_adjacent_changes_with_different_styles_need_no_cursor_move(self):
    prev, cur = self.pair()
    cur.put(1, 0, "x", "red")
    cur.put(2, 0, "y", "blue")
    self.assertEqual(cells.to_ansi(cur, prev), CSI + "1;2H" + RED + "x" + BLUE + "y" + CSI + "0m")

  def test_a_gap_costs_a_cursor_move(self):
    prev, cur = self.pair()
    cur.put(0, 0, "x")
    cur.put(3, 0, "y")
    self.assertEqual(cells.to_ansi(cur, prev), CSI + "1;1H" + "x" + CSI + "1;4H" + "y")

  def test_style_only_change_is_emitted(self):
    prev = Grid(3, 1)
    prev.put(0, 0, "abc")
    cur = prev.copy()
    cur.put(1, 0, "b", "red")
    self.assertEqual(cells.to_ansi(cur, prev), CSI + "1;2H" + RED + "b" + CSI + "0m")

  def test_reverting_to_default_between_runs(self):
    prev, cur = self.pair()
    cur.put(0, 0, "x", "red")
    cur.put(2, 0, "y")
    cur.put(2, 1, "z", "red")
    cur.put(4, 1, "w")
    out = cells.to_ansi(cur, prev)
    self.assertEqual(out, CSI + "1;1H" + RED + "x" + CSI + "1;3H" + CSI + "39m" + "y"
                     + CSI + "2;3H" + RED + "z" + CSI + "2;5H" + CSI + "39m" + "w")

  def test_wide_glyph_changed_moves_once_and_skips_its_continuation(self):
    prev, cur = self.pair()
    cur.put(1, 0, WIDE + "x")
    self.assertEqual(cells.to_ansi(cur, prev), CSI + "1;2H" + WIDE + "x")

  def test_breaking_a_wide_glyph_repaints_both_halves(self):
    prev = Grid(4, 1)
    prev.put(0, 0, WIDE + "ab")
    cur = prev.copy()
    cur.put(1, 0, "x")
    self.assertEqual(cells.to_ansi(cur, prev), CSI + "1;1H" + " x")

  def test_style_change_on_a_wide_glyph_repaints_the_glyph(self):
    prev = Grid(3, 1)
    prev.put(0, 0, WIDE + "a")
    cur = prev.copy()
    cur.put(0, 0, WIDE, "red")
    self.assertEqual(cells.to_ansi(cur, prev), CSI + "1;1H" + RED + WIDE + CSI + "0m")

  def test_size_mismatch_falls_back_to_a_full_render(self):
    prev = Grid(3, 1)
    cur = Grid(4, 1)
    self.assertEqual(cells.to_ansi(cur, prev), CSI + "2J" + cells.to_ansi(cur))
    self.assertTrue(cells.to_ansi(cur, prev).startswith(CSI + "2J" + CSI + "0m"))
    self.assertFalse(cells.to_ansi(cur).startswith(CSI + "2J"))
    self.assertFalse(cells.to_ansi(cur, cur.copy()).startswith(CSI + "2J"))

  def test_random_diff_replay_equals_the_full_render(self):
    rng = random.Random(20260209)
    pool = ["a", "b", "x", " ", WIDE, "\u6587", MARK, FACE, "\u2588"]
    colours = (None, "red", "blue", "bar", "peach")
    w, h = 9, 4

    def mutate(g):
      for _ in range(rng.randint(1, 6)):
        if rng.random() < 0.2:
          g.fill(rng.randint(-1, w), rng.randint(-1, h), rng.randint(0, 4), rng.randint(0, 2),
                 rng.choice(colours), rng.choice("# "), rng.choice(colours), rng.choice(["", "b", "ur"]))
        else:
          text = "".join(rng.choice(pool) for _ in range(rng.randint(1, 5)))
          g.put(rng.randint(-2, w), rng.randint(-1, h), text, rng.choice(colours),
                rng.choice(colours), rng.choice(["", "b", "d", "iu", "r"]))
      line = L().add("a").add(rng.choice(["bc", WIDE + "d"]), link=rng.choice([None, URL, URL + "2"]))
      g.put_line(rng.randint(-1, w), rng.randint(0, h - 1), line, line.w)

    for _ in range(40):
      prev = Grid(w, h, rng.choice(colours))
      mutate(prev)
      cur = prev.copy()
      mutate(cur)
      screen = replay(cells.to_ansi(prev), w, h)
      diff = cells.to_ansi(cur, prev)
      self.assertEqual(replay(diff, w, h, screen), replay(cells.to_ansi(cur), w, h), (prev.rows(), cur.rows()))
      self.assertEqual(diff.encode("utf-8").decode("utf-8"), diff)

  def test_random_resize_replay_equals_the_full_render(self):
    rng = random.Random(7)
    for _ in range(10):
      old, new = Grid(5, 3), Grid(7, 2)
      old.put(0, 0, WIDE + "abc", "red")
      new.put(rng.randint(0, 3), rng.randint(0, 1), WIDE + "q", "blue")
      stale = replay(cells.to_ansi(Grid(7, 2, "bar")), 7, 2)
      self.assertEqual(replay(cells.to_ansi(new, old), 7, 2, stale), replay(cells.to_ansi(new), 7, 2))

  def test_diff_output_reproduces_the_frame(self):
    # replay both outputs on a tiny terminal model and compare the screens
    prev = Grid(6, 3, bg="bar")
    prev.put(0, 0, "hello", "red")
    prev.put(1, 1, WIDE + "z")
    prev.put(0, 2, "abcdef", "blue", None, "b")
    cur = prev.copy()
    cur.put(0, 0, "help!", "blue")
    cur.put(2, 1, "q")
    cur.put(0, 2, "abcXef", "red")
    screen = replay(cells.to_ansi(prev), 6, 3)
    screen = replay(cells.to_ansi(cur, prev), 6, 3, screen)
    self.assertEqual(screen, replay(cells.to_ansi(cur), 6, 3))


def replay(ansi, w, h, screen=None):
  """Tiny terminal: CUP, SGR, OSC 8 and text. Returns rows of (char, (fg, bg, flags, link))."""
  import re
  default = (None, None, frozenset(), "")
  scr = [row[:] for row in screen] if screen else [[(" ", default)] * w for _ in range(h)]
  on = {"1": "b", "2": "d", "3": "i", "4": "u", "5": "k", "7": "r"}
  off = {"22": "bd", "23": "i", "24": "u", "25": "k", "27": "r"}
  x = y = 0
  fg, bg, fl, link = default
  i = 0
  while i < len(ansi):
    m = re.match(r"\x1b\]8;;([!-~]*?)\x1b\\", ansi[i:])
    if m:
      i += m.end()
      link = m.group(1)
      continue
    m = re.match(r"\x1b\[([0-9;]*)([HJm])", ansi[i:])
    if m:
      i += m.end()
      if m.group(2) == "H":
        r, c = m.group(1).split(";")
        y, x = int(r) - 1, int(c) - 1
        continue
      if m.group(2) == "J":
        scr = [[(" ", default)] * w for _ in range(h)]
        continue
      p = m.group(1).split(";") if m.group(1) else ["0"]
      while p:
        t = p.pop(0)
        if t == "0":
          fg, bg, fl = default[:3]
        elif t == "39":
          fg = None
        elif t == "49":
          bg = None
        elif t in ("38", "48"):
          rgb = tuple(p[1:4])
          del p[0:4]
          fg, bg = (rgb, bg) if t == "38" else (fg, rgb)
        elif t in on:
          fl = fl | {on[t]}
        elif t in off:
          fl = fl - set(off[t])
      continue
    ch = ansi[i]
    i += 1
    if cells.width(ch) == 0:
      scr[y][x - 1] = (scr[y][x - 1][0] + ch, scr[y][x - 1][1])
      continue
    scr[y][x] = (ch, (fg, bg, fl, link))
    if cells.width(ch) == 2:
      scr[y][x + 1] = ("", (fg, bg, fl, link))
      x += 1
    x += 1
  assert not link, "left inside a link"
  return scr


def linked(grid, y=0):
  """The cells of a row that carry a link, as (x, url)."""
  return [(x, c.link) for x, c in enumerate(grid.row(y)) if c.link]


class LinkTest(PaletteCase):
  def line(self):
    return L().add("a ").add("AB-1", "red", None, "u", URL).add(" z")

  def test_a_line_knows_which_cells_link(self):
    l = self.line()
    self.assertEqual(l.links, [(2, 6, URL)])
    self.assertEqual([r[0] for r in l.r], ["a ", "AB-1", " z"])  # runs stay as they were
    self.assertEqual(L().add(WIDE, link=URL).links, [(0, 2, URL)])

  def test_only_web_links_are_kept(self):
    for bad in ("file:///etc/passwd", "javascript:alert(1)", "https://x/\x1b]52;c;aa\x07", "https://x/a b",
                "https://x/\n", "", None, 5, "-a", "HTTPS"):
      self.assertEqual(L().add("x", link=bad).links, [], bad)

  def test_cat_and_right_move_the_links_along(self):
    self.assertEqual(L().add("123").cat(self.line()).links, [(5, 9, URL)])
    self.assertEqual(L().add("123").right(self.line(), 20).links, [(14, 18, URL)])

  def test_cut_trims_and_drops_links(self):
    self.assertEqual(self.line().cut(4).links, [(2, 4, URL)])
    self.assertEqual(self.line().cut(2).links, [])
    self.assertEqual(self.line().cut(8).links, [(2, 6, URL)])

  def test_copy_does_not_share_links(self):
    l = self.line()
    l.copy().add("x", link=URL)
    self.assertEqual(len(l.links), 1)

  def test_put_line_marks_the_cells_and_clips(self):
    g = Grid(8, 1)
    g.put_line(1, 0, self.line())
    self.assertEqual(linked(g), [(x, URL) for x in range(3, 7)])
    g = Grid(4, 1)
    g.put_line(-3, 0, self.line(), 8)
    self.assertEqual(linked(g), [(x, URL) for x in range(3)])
    g.put_line(0, 5, self.line())  # off the grid
    self.assertEqual([c.link for c in Grid.from_lines([self.line()], 4, 1).row(0)], [None, None, URL, URL])

  def test_what_is_drawn_over_a_link_takes_it_away(self):
    g = Grid.from_lines([self.line()], 8, 1)
    g.put(3, 0, "x")
    g.fill(4, 0, 1, 1)
    g.put(5, 0, "\u25c9")
    self.assertEqual(linked(g), [(2, URL)])

  def test_a_full_paint_opens_and_closes_the_link_once(self):
    out = cells.to_ansi(Grid.from_lines([self.line()], 8, 1))
    self.assertEqual((out.count(OPEN), out.count(CLOSE)), (1, 1))
    self.assertIn(OPEN + "AB-1", out)
    self.assertLess(out.index("AB-1"), out.index(CLOSE))
    self.assertLess(out.index(CLOSE), out.index(" z"))

  def test_a_link_at_the_end_is_closed(self):
    out = cells.to_ansi(Grid.from_lines([L().add("AB-1", link=URL)], 4, 1))
    self.assertTrue(out.endswith("AB-1" + CLOSE), repr(out))

  def test_a_grid_without_links_prints_no_hyperlink(self):
    self.assertNotIn("\x1b]8", cells.to_ansi(Grid.from_lines(small_lines(), 20, 7)))

  def test_a_changed_link_repaints_its_cells_only(self):
    prev = Grid.from_lines([L().add("a ").add("AB-1").add(" z")], 8, 1)
    self.assertEqual(cells.to_ansi(Grid.from_lines([L().add("a ").add("AB-1", link=URL).add(" z")], 8, 1), prev),
                     CSI + "1;3H" + OPEN + "AB-1" + CLOSE)


class DumpTest(unittest.TestCase):
  def test_dump_lines_matches_the_picker_dump(self):
    with open(FIXTURE, encoding="utf-8") as f:
      expected = f.read()
    self.assertEqual(cells.dump_lines(small_lines(), 20, 6), expected)

  def test_dump_lines_flags_overflow_and_cut_rows(self):
    out = cells.dump_lines([L().add("abc"), L().add("abcdef")], 4, 1)
    self.assertEqual(out, "   3|abc|\n  ... 1 rows cut\n")
    out = cells.dump_lines([L().add("abcdef")], 4, 3)
    self.assertEqual(out, "!  6|abcdef|\n")

  def test_dump_lines_does_not_pad_missing_rows(self):
    self.assertEqual(cells.dump_lines([], 4, 3), "")

  def test_dump_grid_is_one_row_per_line_in_the_same_format(self):
    g = Grid(5, 2)
    g.put(0, 0, "ab")
    g.put(0, 1, WIDE + "z" + MARK, "red")
    self.assertEqual(cells.dump(g), "   5|ab   |\n   5|" + WIDE + "z" + MARK + "  |\n")

  def test_dump_grid_of_the_fixture_lines_clips_the_overflow(self):
    g = Grid.from_lines(small_lines(), 20, 6)
    with open(FIXTURE, encoding="utf-8") as f:
      want = f.read().split("\n")
    got = cells.dump(g).split("\n")
    self.assertEqual(got[0:2], want[0:2])
    self.assertEqual(got[2], "  20|" + want[2][5:-1] + "    |")  # a short line is padded to the width
    self.assertEqual(got[3], "  20|0123456789abcdefghij|")
    self.assertEqual(got[4], "  20|over the right edge,|")
    self.assertEqual(got[5], "  20|cut me p            |")
    self.assertEqual(len(got), 7)  # six rows and the trailing newline

  def test_dump_ignores_style(self):
    a, b = Grid(2, 1), Grid(2, 1)
    a.put(0, 0, "ab", "red", "bar", "b")
    b.put(0, 0, "ab")
    self.assertEqual(cells.dump(a), cells.dump(b))


class ModuleTest(unittest.TestCase):
  def test_source_is_ascii(self):
    path = cells.__file__[:-1] if cells.__file__.endswith(".pyc") else cells.__file__
    with open(path, "rb") as f:
      f.read().decode("ascii")


if __name__ == "__main__":
  unittest.main()
