import unittest

from swarmdeck import state
from swarmdeck.ui import glyphs


def is_pua(ch):
  cp = ord(ch)
  return 0xE000 <= cp <= 0xF8FF or 0xF0000 <= cp <= 0xFFFFD or 0x100000 <= cp <= 0x10FFFD


def all_plain_strings():
  out = [v[1] for v in glyphs.GLYPHS.values()]
  out += list(glyphs.STATE_GLYPH["plain"].values())
  out += glyphs.SPINNER["plain"]
  out += list(glyphs.BAR["plain"])
  out += list(glyphs.MILESTONE["plain"].values())
  out += list(glyphs.STRUCT.values())
  out.append(glyphs.SPARK)
  out += list(glyphs.GREEK)
  return out


class StateGlyphTest(unittest.TestCase):
  def test_covers_every_state(self):
    for tier in ("nerd", "plain"):
      self.assertEqual(set(glyphs.STATE_GLYPH[tier]), set(state.URGENCY))
    self.assertEqual(set(glyphs.STATE_COLOUR), set(state.URGENCY))

  def test_nerd_waiting_is_the_raised_hand(self):
    # ux.md round 2: waiting yellow with the raised-hand glyph U+F0E47
    self.assertEqual(glyphs.state_glyph("waiting", "nerd"), "\U000F0E47")

  def test_nerd_states_follow_the_picker(self):
    want = {"running": 0xF040A, "waiting": 0xF0E47, "done": 0xF012C, "quiet": 0xF03E4,
            "error": 0xF0159, "idle": 0xF0766, "spawned": 0xF0419, "delegating": 0xF078C, "asleep": 0xF04B2}
    for st, cp in want.items():
      self.assertEqual(glyphs.state_glyph(st, "nerd"), chr(cp), st)

  def test_plain_states(self):
    # ux.md round 3: state glyphs > ! (check) (cross) - +
    want = {"running": ">", "waiting": "!", "done": "\u2713", "error": "\u2717",
            "quiet": "=", "idle": "-", "spawned": "+", "delegating": "\u00bb", "asleep": "z"}
    for st, ch in want.items():
      self.assertEqual(glyphs.state_glyph(st, "plain"), ch, st)

  def test_unknown_state_reads_as_idle(self):
    self.assertEqual(glyphs.state_glyph("bogus", "plain"), "-")

  def test_state_colours(self):
    # waiting is warn because accent is the current tab (ux.md round 2)
    c = glyphs.STATE_COLOUR
    self.assertEqual(c["waiting"], "warn")
    self.assertEqual(c["error"], "error")
    self.assertEqual(c["done"], "ok")
    self.assertEqual(c["running"], "blue")
    self.assertEqual(c["quiet"], "muted")
    self.assertEqual(c["spawned"], "purple")  # a new session, plus_circle_outline
    self.assertEqual(c["idle"], "fg_faint")
    self.assertEqual(c["delegating"], "info")  # near running, far from waiting
    self.assertNotIn("accent", c.values())

  def test_state_glyph_is_one_cell(self):
    for tier in ("nerd", "plain"):
      for st in state.URGENCY:
        self.assertEqual(glyphs.cell_width(glyphs.state_glyph(st, tier)), 1)


class SpinnerTest(unittest.TestCase):
  def test_plain_is_ascii(self):
    self.assertEqual(glyphs.SPINNER["plain"], ["|", "/", "-", "\\"])

  def test_nerd_is_braille(self):
    self.assertEqual("".join(glyphs.SPINNER["nerd"]),
                     "\u280b\u2819\u2839\u2838\u283c\u2834\u2826\u2827\u2807\u280f")

  def test_frame_by_time_and_wraps(self):
    self.assertEqual(glyphs.spinner_frame("plain", 0), "|")
    self.assertEqual(glyphs.spinner_frame("plain", 120), "/")
    self.assertEqual(glyphs.spinner_frame("plain", 4 * 120), "|")
    self.assertEqual(glyphs.spinner_frame("nerd", 90), glyphs.SPINNER["nerd"][1])
    self.assertEqual(glyphs.spinner_frame("nerd", 10 * 90), glyphs.SPINNER["nerd"][0])


class TierTest(unittest.TestCase):
  def test_narrower_than_63_is_plain(self):
    # ux.md round 8: client narrower than 63 columns gets the plain glyphs
    self.assertEqual(glyphs.tier_for_width(62), "plain")
    self.assertEqual(glyphs.tier_for_width(63), "nerd")
    self.assertEqual(glyphs.tier_for_width(168), "nerd")

  def test_width_may_be_a_string_or_missing(self):
    # tmux hands #{client_width} over as text; anything unreadable is the nerd tier
    self.assertEqual(glyphs.tier_for_width("62"), "plain")
    self.assertEqual(glyphs.tier_for_width(" 62\n"), "plain")
    self.assertEqual(glyphs.tier_for_width("63"), "nerd")
    for bad in (None, "", "abc", "62.5", [], float("inf")):
      self.assertEqual(glyphs.tier_for_width(bad), "nerd", repr(bad))

  def test_plain_tier_never_emits_pua(self):
    for s in all_plain_strings():
      for ch in s:
        self.assertFalse(is_pua(ch), "U+%04X in %r" % (ord(ch), s))

  def test_plain_tier_is_one_cell_per_char(self):
    for s in all_plain_strings():
      for ch in s:
        self.assertEqual(glyphs.cell_width(ch), 1, repr(ch))

  def test_nerd_glyphs_are_one_cell(self):
    for key, (nf, _) in glyphs.GLYPHS.items():
      for ch in nf:
        self.assertEqual(glyphs.cell_width(ch), 1, key)

  def test_icons_ux_md_names(self):
    nf = lambda k: glyphs.GLYPHS[k][0]
    self.assertEqual(nf("context"), "\U000F01BC")     # nf-md-database
    self.assertEqual(nf("model"), "\U000F0BC9")
    self.assertEqual(nf("five_hour"), "\uf017")        # nf-fa-clock_o
    self.assertEqual(nf("seven_day"), "\uf073")        # nf-fa-calendar
    self.assertEqual(nf("branch"), "\uf126")           # nf-fa-code_fork
    self.assertEqual(nf("dir"), "\U000F024B")          # nf-md-folder
    self.assertEqual(nf("cache"), "\U000F140B")        # bolt, warm
    self.assertEqual(nf("cold"), "\U000F0717")         # snowflake, cold
    self.assertEqual(nf("thinking"), "\U000F1344")     # effort icon, round 10
    self.assertEqual(nf("swd"), "\U000F0BC9")          # pill head: the invader
    self.assertEqual(nf("up"), "\U000F0737")
    self.assertEqual(nf("down"), "\U000F072E")

  def test_every_nerd_codepoint_matches_head_js(self):
    # head.js GL table (the picker the design was signed off in), keyed by our names
    want = {
      "branch": 0xF126, "worktree": 0xF0645, "dir": 0xF024B, "context": 0xF01BC,
      "five_hour": 0xF017, "seven_day": 0xF073, "usd": 0xF01C1, "model": 0xF0BC9,
      "jira": 0xF0516, "pr": 0xF04C2, "tool": 0xF1064, "loop": 0xF04E7,
      "drift": 0xF0F8B, "subagent": 0xF0849, "swd": 0xF0BC9, "estimator": 0xF09D1,
      "headless": 0xF018D, "question": 0xF1738, "error": 0xF0159, "faces": 0xF0BC9,
      "settings": 0xF0493, "me": 0xF0C3, "timer": 0xF051B, "tasks": 0xF0756,
      "chevron": 0xF0140, "next": 0xF0054, "cache": 0xF140B, "cold": 0xF0717,
      "bell": 0xF009A, "soft": 0xF0208, "on": 0xF0521, "off": 0xF0A19,
      "up": 0xF0737, "down": 0xF072E, "mcp": 0xF06A5, "thinking": 0xF1344, "sum": 0x3A3,
      "background": 0xF0247,  # ours: head.js had no background sessions (nf-md-flip_to_back)
    }
    self.assertEqual(set(glyphs.GLYPHS), set(want))
    for key, cp in want.items():
      self.assertEqual(glyphs.GLYPHS[key][0], chr(cp), key)

  def test_every_plain_label_matches_head_js(self):
    # usd is the one deliberate difference: round 4 wants `USD 3.12` on the phone
    blank = {"branch", "worktree", "dir", "context", "model", "jira", "tool", "estimator",
             "headless", "faces", "settings", "me", "timer", "tasks", "chevron", "soft",
             "bell", "cold", "thinking", "swd"}
    want = {"five_hour": "5h", "seven_day": "7d", "usd": "USD", "pr": "PR", "loop": "\u21bb",
            "drift": "\u219d", "subagent": "+", "question": "!", "error": "\u2717",
            "next": "\u2192", "cache": "cache", "on": "on", "off": "off",
            "up": "\u2191", "down": "\u2193", "mcp": "mcp", "sum": "\u03a3", "background": "bg"}
    want.update({k: "" for k in blank})
    self.assertEqual({k: v[1] for k, v in glyphs.GLYPHS.items()}, want)

  def test_plain_labels(self):
    pl = lambda k: glyphs.GLYPHS[k][1]
    self.assertEqual(pl("five_hour"), "5h")
    self.assertEqual(pl("seven_day"), "7d")
    self.assertEqual(pl("up"), "\u2191")
    self.assertEqual(pl("down"), "\u2193")
    self.assertEqual(pl("mcp"), "mcp")
    self.assertEqual(pl("pr"), "PR")
    self.assertEqual(pl("usd"), "USD")                 # round 4: `USD 3.12` on the phone
    self.assertEqual(pl("loop"), "\u21bb")
    self.assertEqual(pl("drift"), "\u219d")
    self.assertEqual(pl("swd"), "")                    # callers write the word (head.js gi('swd'))

  def test_no_plain_glyph_means_blank(self):
    # ux.md round 3: "blank is fine where no plain glyph exists"
    for key in ("branch", "worktree", "dir", "context", "cold", "model", "thinking", "swd"):
      self.assertEqual(glyphs.GLYPHS[key][1], "", key)

  def test_every_entry_is_a_pair(self):
    for key, v in glyphs.GLYPHS.items():
      self.assertEqual(len(v), 2, key)
      self.assertIsInstance(v[0], str)
      self.assertIsInstance(v[1], str)

  def test_glyph_lookup_by_meaning(self):
    self.assertEqual(glyphs.glyph("context", "nerd"), "\U000F01BC")
    self.assertEqual(glyphs.glyph("context", "plain"), "")
    with self.assertRaises(KeyError):
      glyphs.glyph("nope", "nerd")

  def test_glyph_sp_adds_a_space_only_when_there_is_a_glyph(self):
    self.assertEqual(glyphs.glyph_sp("context", "nerd"), "\U000F01BC ")
    self.assertEqual(glyphs.glyph_sp("context", "plain"), "")
    self.assertEqual(glyphs.glyph_sp("mcp", "plain"), "mcp ")

  def test_tag_spaces_nerd_glyph_from_value(self):
    # MDI glyphs overrun the next cell: a space after Nerd, none after plain
    self.assertEqual(glyphs.tag("loop", 4, "nerd"), "\U000F04E7 4")
    self.assertEqual(glyphs.tag("loop", 4, "plain"), "\u21bb4")
    self.assertEqual(glyphs.tag("context", "48%", "plain"), "48%")

  def test_tag_spaces_a_plain_word_but_not_a_symbol(self):
    self.assertEqual(glyphs.tag("usd", "3.12", "plain"), "USD 3.12")
    self.assertEqual(glyphs.tag("mcp", 1, "plain"), "mcp 1")
    self.assertEqual(glyphs.tag("five_hour", "40%", "plain"), "5h 40%")
    self.assertEqual(glyphs.tag("loop", 2, "plain"), "\u21bb2")
    self.assertEqual(glyphs.tag("question", 1, "plain"), "!1")
    self.assertEqual(glyphs.tag("up", "1k", "plain"), "\u21911k")

  def test_tiers_validated(self):
    with self.assertRaises(ValueError):
      glyphs.glyph("context", "emoji")


class ShapesTest(unittest.TestCase):
  def test_progress_bar_cells(self):
    self.assertEqual(glyphs.BAR["nerd"], ("\u25b0", "\u25b1"))
    self.assertEqual(glyphs.BAR["plain"], ("\u2588", "\u2591"))

  def test_sparkline_blocks(self):
    self.assertEqual(glyphs.SPARK, "\u2581\u2582\u2583\u2584\u2585\u2586\u2587\u2588")

  def test_milestones(self):
    self.assertEqual(glyphs.MILESTONE["nerd"], {"done": "\U000F012C", "current": "\U000F0AA1", "todo": "\U000F0766",
                                                "skipped": "\U000F0377", "followup": "\U000F0336"})
    self.assertEqual(glyphs.MILESTONE["plain"], {"done": "\u2713", "current": ">", "todo": "-", "skipped": "x",
                                                 "followup": "*"})

  def test_structure_uses_hard_rules_and_trees(self):
    s = glyphs.STRUCT
    self.assertEqual(s["rule"], "\u2500")
    self.assertEqual(s["vbar"], "\u2502")
    self.assertEqual(s["rail_done"], "\u2503")
    self.assertEqual(s["rail_todo"], "\u2502")
    self.assertEqual(s["tree_mid"], "\u251c")
    self.assertEqual(s["tree_last"], "\u2514")
    self.assertEqual(s["cut"], "\u203a")
    self.assertEqual(s["ellipsis"], "\u2026")
    self.assertEqual(s["select"], "\u258c")


class GreekTest(unittest.TestCase):
  def test_the_ten_letters(self):
    # ux.md round 8: delta zeta lambda xi pi Theta Pi Phi Psi Omega
    self.assertEqual("".join(glyphs.GREEK), "\u03b4\u03b6\u03bb\u03be\u03c0\u0398\u03a0\u03a6\u03a8\u03a9")

  def test_none_looks_latin(self):
    lookalikes = set("\u0391\u0392\u0395\u0397\u0399\u039a\u039c\u039d\u039f\u03a1\u03a4\u03a5\u03a7\u03bf\u03bd")
    self.assertFalse(lookalikes & set(glyphs.GREEK))

  def test_sound_map(self):
    # a repo takes the letter its name sounds like (devtools d, observer o, acmepc p, notes t)
    self.assertEqual(glyphs.GREEK_SOUNDS["d"], "\u03b4")
    self.assertEqual(glyphs.GREEK_SOUNDS["o"], "\u03a9")
    self.assertEqual(glyphs.GREEK_SOUNDS["p"], "\u03c0")
    self.assertEqual(glyphs.GREEK_SOUNDS["t"], "\u0398")
    for ch in glyphs.GREEK_SOUNDS.values():
      self.assertIn(ch, glyphs.GREEK)


class SpeciesTest(unittest.TestCase):
  def test_the_first_eight_keep_their_names_order_and_glyphs(self):
    # ux.md round 2; every faces.json from before the sets holds these names
    want = [("robot", 0xF06A9), ("invader", 0xF0BC9), ("alien", 0xF089A), ("ghost", 0xF02A0),
            ("pacman", 0xF0BAF), ("ufo", 0xF10C4), ("jellyfish", 0xF0F01), ("owl", 0xF03D2)]
    self.assertEqual([(n, ord(g)) for n, g in glyphs.SPECIES[:8]], want)
    self.assertEqual(glyphs.ORIGINAL, tuple(n for n, _ in want))

  def test_the_sets(self):
    self.assertEqual([(n, len(f)) for n, f in glyphs.SETS],
                     [("arcade", 12), ("critters", 14), ("harvest", 14), ("cosmos", 12), ("shapes", 12)])
    self.assertEqual(len(glyphs.SPECIES), 64)

  def test_names_and_glyphs_are_unique(self):
    names, chars = zip(*glyphs.SPECIES)
    self.assertEqual(len(set(names)), len(names))
    self.assertEqual(len(set(chars)), len(chars))

  def test_each_is_one_nerd_font_cell_and_no_state(self):
    taken = set(glyphs.STATE_GLYPH["nerd"].values()) | set(glyphs.MILESTONE["nerd"].values())
    taken |= {v[0] for v in glyphs.GLYPHS.values()} - {glyphs.GLYPHS["swd"][0]}  # the invader
    for name, g in glyphs.SPECIES:
      self.assertEqual((len(g), glyphs.cell_width(g), is_pua(g)), (1, 1, True), name)
      self.assertNotIn(g, taken, name)

  def test_invader_is_the_swd_glyph(self):
    self.assertEqual(dict(glyphs.SPECIES)["invader"], glyphs.GLYPHS["swd"][0])


class CellWidthTest(unittest.TestCase):
  def test_ascii_and_empty(self):
    self.assertEqual(glyphs.cell_width(""), 0)
    self.assertEqual(glyphs.cell_width("abc"), 3)

  def test_pua_is_one_cell(self):
    # probe p7b: PUA is EAW `A` and must count as 1
    self.assertEqual(glyphs.cell_width("\uf126"), 1)
    self.assertEqual(glyphs.cell_width("\U000F0BC9"), 1)
    self.assertEqual(glyphs.cell_width("\ue0b6"), 1)

  def test_ambiguous_is_one_cell(self):
    for ch in "\u03b4\u03a9\u2502\u2588\u2191\u2026\u25cf":
      self.assertEqual(glyphs.cell_width(ch), 1, repr(ch))

  def test_wide_is_two_cells(self):
    self.assertEqual(glyphs.cell_width("\u4e2d"), 2)
    self.assertEqual(glyphs.cell_width("\u2705"), 2)
    self.assertEqual(glyphs.cell_width("\u26a1"), 2)
    self.assertEqual(glyphs.cell_width("\U0001F600"), 2)
    self.assertEqual(glyphs.cell_width("\uff21"), 2)  # fullwidth A

  def test_combining_and_format_are_zero(self):
    self.assertEqual(glyphs.cell_width("e\u0301"), 1)
    self.assertEqual(glyphs.cell_width("\u200d"), 0)
    self.assertEqual(glyphs.cell_width("\ufe0f"), 0)

  def test_mixed(self):
    self.assertEqual(glyphs.cell_width("\U000F0E47 wait \u4e2d"), 1 + 1 + 4 + 1 + 2)


class SourceTest(unittest.TestCase):
  def test_glyphs_py_has_no_raw_non_ascii(self):
    # glyphs are \u / \U escapes in source, never raw bytes
    with open(glyphs.__file__, "rb") as f:
      data = f.read()
    self.assertTrue(all(b < 128 for b in data))


if __name__ == "__main__":
  unittest.main()
