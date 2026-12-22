import os
import re
import shutil
import sys
import tempfile
import unittest

VAULT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.join(VAULT, "src"))

from swarmdeck import faces, palette, render_tmux, state  # noqa: E402
from swarmdeck.ui import glyphs  # noqa: E402

# Fixture palette: distinct, readable hexes so the goldens do not move with the theme.
NAMES = list(palette.HUES + palette.ROLES)
HEX = {n: "#%02x%02x%02x" % (16 + i, 32 + i, 48 + i) for i, n in enumerate(NAMES)}

NAME = "#{E:@swd_tab_name}"
ROBOT = "\U000F06A9"
DELTA = "\u03b4"
SWD = "\U000F0BC9"
VBAR = "\u2502"


def X(s):
  """Expand <fg:name> / <bg:name> into the fixture's #[fg=#hex] / #[bg=#hex]."""
  return re.sub(r"<(fg|bg):(\w+)>", lambda m: "#[%s=%s]" % (m.group(1), HEX[m.group(2)]), s)


def rec(id, st="running", **kw):
  r = {"id": id, "state": st, "ts": 1000.0, "state_since": 1000.0, "pane": "%1",
       "window": "@1", "cwd": "/home/u/devtools", "repo": "devtools"}
  r.update(kw)
  return r


def wrap(cur, other):
  return "#{?window_active," + cur + "," + other + "}"


def top_level_commas(s):
  """Commas outside #{...} and not escaped as #, : what tmux splits a conditional on."""
  depth, i, n = (-1 if s.startswith("#{?window_active,") else 0), 0, 0
  while i < len(s):
    two = s[i:i + 2]
    if two == "#{":
      depth += 1
      i += 2
    elif two in ("#,", "##", "#}"):
      i += 2
    else:
      if s[i] == "}":
        depth -= 1
      elif s[i] == "," and depth == 0:
        n += 1
      i += 1
  return n


class RenderBase(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    themes = os.path.join(self.tmp, "themes")
    os.makedirs(themes)
    with open(os.path.join(themes, "catppuccin-mocha.env"), "w") as f:
      f.write("".join("%s=%s\n" % kv for kv in HEX.items()))
    saved = {k: os.environ.get(k) for k in ("SWD_PALETTE", "SWD_STATE_DIR", "XDG_STATE_HOME")}
    os.environ["SWD_PALETTE"] = os.path.join(themes, "catppuccin-mocha.env")
    os.environ["SWD_STATE_DIR"] = os.path.join(self.tmp, "state")
    os.environ["XDG_STATE_HOME"] = os.path.join(self.tmp, "xdg")

    def restore():
      for k, v in saved.items():
        if v is None:
          os.environ.pop(k, None)
        else:
          os.environ[k] = v
    self.addCleanup(restore)

  def win(self, records, tier="nerd"):
    return render_tmux.window_strings(records, tier)

  def parts(self, s):
    """(current, other) halves of a window string."""
    self.assertTrue(s.startswith("#{?window_active,"), s)
    self.assertTrue(s.endswith("}"), s)
    self.assertEqual(top_level_commas(s), 2, s)
    body = s[len("#{?window_active,"):-1]
    # split on the one top-level comma that is not inside #{...} or escaped
    depth, i = 0, 0
    while i < len(body):
      two = body[i:i + 2]
      if two == "#{":
        depth += 1
        i += 2
      elif two in ("#,", "##", "#}"):
        i += 2
      else:
        if body[i] == "}":
          depth -= 1
        elif body[i] == "," and depth == 0:
          return body[:i], body[i + 1:]
        i += 1
    self.fail("no split: " + s)


class WindowGoldenTest(RenderBase):
  def test_running_nerd(self):
    cur = ("<fg:on_accent><bg:accent>#[bold] %s #[nobold]<bg:on_accent> <fg:blue>#[bold]\U000F040A#[nobold] "
           "<fg:accent>#[bold]%s#[nobold] #[default]" % (ROBOT, NAME))
    other = ("<fg:sky><bg:surface_2>#[bold] %s #[nobold]<bg:surface_1> <fg:blue>#[bold]\U000F040A#[nobold] "
             "<fg:fg_mute>%s #[default]" % (ROBOT, NAME))
    self.assertEqual(self.win([rec("a")]), X(wrap(cur, other)))

  def test_waiting_nerd_highlights_like_a_bell_with_progress_and_extra_agent(self):
    recs = [rec("a", "waiting", progress="3/7", pane="%1"),
            rec("b", "running", pane="%2", cwd="/home/u/notes")]
    cur = ("<fg:on_accent><bg:accent>#[bold] %s #[nobold]<bg:warn> <fg:on_accent>#[bold]\U000F0E47#[nobold] "
           "<fg:on_accent>#[bold]%s#[nobold]<fg:on_accent> 3/7 +1 #[default]" % (ROBOT, NAME))
    other = ("<fg:sky><bg:surface_2>#[bold] %s #[nobold]<bg:warn> <fg:on_accent>#[bold]\U000F0E47#[nobold] "
             "<fg:on_accent>%s<fg:on_accent> 3/7 +1 #[default]" % (ROBOT, NAME))
    self.assertEqual(self.win(recs), X(wrap(cur, other)))

  def test_plain_tier_noncurrent_is_face_and_glyph_only(self):
    cur = ("<fg:on_accent><bg:accent>#[bold] %s #[nobold]<bg:on_accent> <fg:blue>#[bold]>#[nobold] "
           "<fg:accent>#[bold]#{=8:%s}#[nobold] #[default]" % (DELTA, NAME))
    other = ("<fg:sky><bg:surface_2>#[bold] %s #[nobold]<bg:surface_1> <fg:blue>#[bold]>#[nobold] "
             "#[default]" % DELTA)
    self.assertEqual(self.win([rec("a", progress="3/7"), rec("b", pane="%2")], "plain"),
                     X(wrap(cur, other)))

  def test_plain_waiting(self):
    s = self.win([rec("a", "waiting")], "plain")
    cur, other = self.parts(s)
    self.assertIn(X("<bg:warn> <fg:on_accent>#[bold]!#[nobold] "), cur)
    self.assertEqual(other, X("<fg:sky><bg:surface_2>#[bold] %s #[nobold]<bg:warn> <fg:on_accent>"
                              "#[bold]!#[nobold] #[default]" % DELTA))

  def test_no_agents_is_empty(self):
    self.assertEqual(self.win([]), "")
    self.assertEqual(self.win([], "plain"), "")

  def test_headless_and_paneless_records_never_make_a_tab(self):
    self.assertEqual(self.win([rec("h", headless=True)]), "")
    self.assertEqual(self.win([rec("p", pane=None)]), "")

  def test_gone_tombstones_are_ignored(self):
    self.assertEqual(self.win([{"id": "x", "state": "gone", "ts": 1.0}]), "")

  def test_every_state_glyph_and_colour(self):
    for st in state.URGENCY:
      cur, other = self.parts(self.win([rec("a", st)]))
      if st == "waiting":
        col = "on_accent"
      else:
        col = glyphs.STATE_COLOUR[st]
      want = X("<fg:%s>#[bold]%s#[nobold] " % (col, glyphs.state_glyph(st, "nerd")))
      self.assertIn(want, other, st)
      self.assertIn(want, cur, st)

  def test_every_state_plain_glyph(self):
    for st in state.URGENCY:
      cur, other = self.parts(self.win([rec("a", st)], "plain"))
      self.assertIn(glyphs.state_glyph(st, "plain") + "#[nobold] ", other, st)

  def test_most_urgent_agent_leads(self):
    recs = [rec("a", "running", pane="%1", progress="1/2"),
            rec("b", "error", pane="%2", progress="5/9"),
            rec("c", "done", pane="%3")]
    cur, other = self.parts(self.win(recs))
    self.assertIn(X("<fg:error>#[bold]\U000F0159#[nobold] "), other)
    self.assertIn(" 5/9 +2 ", other)
    self.assertNotIn("1/2", other)

  def test_subagents_do_not_add_to_the_badge_but_lift_a_waiting_state(self):
    recs = [rec("a", "running", pane="%1"),
            rec("s1", "waiting", parent="a", pane="%1", window=None),
            rec("s2", "running", parent="a", pane="%1", window=None)]
    cur, other = self.parts(self.win(recs))
    self.assertIn(X("<fg:on_accent>#[bold]\U000F0E47#[nobold] "), other)
    self.assertNotIn("+", re.sub(r"#\[[^]]*\]", "", other))

  def test_estimate_is_grey_italic_and_only_without_measured(self):
    # %%%%: tmux runs strftime over the text twice, which halves it each time
    cur, other = self.parts(self.win([rec("a", estimate=60)]))
    self.assertIn(X("<fg:muted>#[italics] 60%%%%#[noitalics] #[default]"), other)
    cur, other = self.parts(self.win([rec("a", estimate=60, progress="2/4")]))
    self.assertIn(X("<fg:muted> 2/4 #[default]"), other)
    self.assertNotIn("60%", other)

  def test_an_estimate_shows_only_while_the_run_lasts(self):
    for st in state.URGENCY:
      shown = st in ("waiting", "quiet", "delegating", "running", "spawned")
      for part in self.parts(self.win([rec("a", st, estimate=60)])):
        self.assertEqual("60%" in part, shown, st)

  def test_estimate_with_extra_agent(self):
    recs = [rec("a", estimate=40), rec("b", pane="%2", cwd="/x/notes")]
    cur, other = self.parts(self.win(recs))
    self.assertIn(X("<fg:muted>#[italics] 40%%%%#[noitalics] +1 #[default]"), other)

  def test_progress_shapes(self):
    for p, text in (("3/7", "3/7"), ({"done": 2, "total": 5}, "2/5"), (" 4 / 9 ", "4/9"),
                    ({"done": 9, "total": 5}, "5/5")):
      cur, other = self.parts(self.win([rec("a", progress=p)]))
      self.assertIn(" %s #[default]" % text, other, p)
    for p in (None, 0.5, "soon", "3/0", {"done": 1}, "a/b", True):
      cur, other = self.parts(self.win([rec("a", progress=p)]))
      self.assertTrue(other.endswith(" #[default]"))
      self.assertNotRegex(re.sub(r"#\[[^]]*\]", "", other), r"\d/\d")

  def test_loop_and_drift_swap_the_glyph_unless_urgent(self):
    cur, other = self.parts(self.win([rec("a", loop=True)]))
    self.assertIn(X("<fg:rose>#[bold]\U000F04E7#[nobold] "), other)
    cur, other = self.parts(self.win([rec("a", drift=True)]))
    self.assertIn(X("<fg:orange>#[bold]\U000F0F8B#[nobold] "), other)
    cur, other = self.parts(self.win([rec("a", loop=True, drift=True)]))
    self.assertIn("\U000F04E7", other)
    for st in ("waiting", "error"):
      cur, other = self.parts(self.win([rec("a", st, loop=True)]))
      self.assertNotIn("\U000F04E7", other, st)

  def test_loop_plain_glyph(self):
    cur, other = self.parts(self.win([rec("a", loop=True)], "plain"))
    self.assertIn(X("<fg:rose>#[bold]\u21bb#[nobold] "), other)

  def test_repo_field_beats_cwd_basename(self):
    a = self.win([rec("a", repo="notes", cwd="/x/src")], "plain")
    self.assertIn(faces.face("notes", "plain"), a)

  def test_an_unresolved_folder_never_gets_a_saved_face(self):
    r = rec("a", cwd="/x/projects")
    del r["repo"]
    self.assertIn(faces.free_face("a", "nerd"), self.win([r]))
    self.assertNotIn("projects", faces._read()["species"])

  def test_same_repo_gets_same_face(self):
    one = self.win([rec("a")])
    two = self.win([rec("a", pane="%9")])
    self.assertEqual(one, two)

  def test_no_repo_gets_a_free_face(self):
    cur, other = self.parts(self.win([rec("a", cwd=None, repo=None)], "plain"))
    self.assertTrue(any(X("#[bold] %s #[nobold]" % g) in other for g in glyphs.GREEK), other)
    s = self.win([rec("a", cwd="/tmp/scratch", nogit=True, repo=None)], "nerd")
    self.assertIn(faces.free_face("a", "nerd"), s)
    self.assertNotIn("scratch", faces._read()["species"])  # a folder outside git takes no face

  def test_a_resolved_repo_wins_over_the_folder(self):
    s = self.win([rec("a", repo="devtools", cwd="/x/devtools/src/swd")], "nerd")
    self.assertIn(faces.face("devtools", "nerd"), s)

  def test_hash_in_repo_name_cannot_inject_a_style(self):
    for repo in ("a#[fg=red]b", "#{E:@evil}", "x#,y", "q;r\\"):
      for tier in ("nerd", "plain"):
        s = self.win([rec("a", repo=repo, cwd=None)], tier)
        stripped = re.sub(r"#\[[^]]*\]", "", s).replace("#{E:@swd_tab_name}", "").replace("#{=8:}", "")
        self.assertNotIn("evil", s)
        self.assertNotIn("fg=red", s)
        self.assertEqual(top_level_commas(s), 2, s)
        self.assertNotIn("#{", stripped.replace("#{?window_active", ""), s)

  def test_escape_helper(self):
    self.assertEqual(render_tmux.esc("a#b"), "a##b")
    self.assertEqual(render_tmux.esc("a,b"), "a#,b")
    self.assertEqual(render_tmux.esc("#[x]"), "##[x]")

  def test_name_format_is_a_parameter(self):
    s = render_tmux.window_strings([rec("a")], "nerd", name_fmt="#W")
    self.assertIn("#W", s)
    self.assertNotIn("@swd_tab_name", s)

  def test_no_bare_commas_in_branches(self):
    for tier in ("nerd", "plain"):
      for st in state.URGENCY:
        self.assertEqual(top_level_commas(self.win([rec("a", st, progress="1/2", loop=True)], tier)), 2)

  def test_noncurrent_face_takes_the_session_colour_current_stays_crust(self):
    # crc32(id) picks the slot in render_tmux.SESSION_COLOURS
    for aid, col in (("a", "sky"), ("b", "indigo"), ("d", "purple"), ("f", "pink"),
                     ("g", "coral"), ("s", "teal")):
      cur, other = self.parts(self.win([rec(aid)]))
      self.assertTrue(other.startswith(X("<fg:%s><bg:surface_2>#[bold] %s #[nobold]" % (col, ROBOT))), aid)
      self.assertTrue(cur.startswith(X("<fg:on_accent><bg:accent>#[bold] %s #[nobold]" % ROBOT)), aid)

  def test_session_colours_are_palette_names_and_all_used(self):
    names = {render_tmux.session_colour("id%d" % i) for i in range(60)}
    self.assertEqual(names, set(render_tmux.SESSION_COLOURS))
    self.assertEqual(render_tmux.SESSION_COLOURS,
                     ("purple", "teal", "pink", "sky", "coral", "indigo"))
    self.assertEqual(render_tmux.session_colour("a"), render_tmux.session_colour("a"))

  def test_face_colour_follows_the_lead_agent_and_the_plain_tier_too(self):
    recs = [rec("a", "running", pane="%1"), rec("b", "error", pane="%2")]
    cur, other = self.parts(self.win(recs))
    self.assertTrue(other.startswith(X("<fg:indigo><bg:surface_2>")))
    cur, other = self.parts(self.win(recs, "plain"))
    self.assertTrue(other.startswith(X("<fg:indigo><bg:surface_2>")))

  def test_equal_leads_tie_break_on_id_whatever_the_record_order(self):
    one = rec("a", pane="%1", cwd="/x/alpha")
    two = rec("b", pane="%2", cwd="/x/beta")
    self.assertEqual(self.win([one, two]), self.win([two, one]))
    self.assertIn(X("<fg:sky><bg:surface_2>"), self.win([two, one]))

  def test_headless_only_is_empty_on_the_plain_tier(self):
    self.assertEqual(self.win([rec("h", headless=True)], "plain"), "")
    self.assertEqual(self.win([rec("h", pane=None), rec("g", headless=True, state="waiting")], "plain"), "")

  def test_invalid_records_are_skipped_not_raised(self):
    self.assertEqual(self.win([{"id": "x"}, None, "junk", {"state": "running"}]), "")


class OnebarTabTest(RenderBase):
  def tab(self, records):
    return render_tmux.onebar_tab(records)

  def hue(self, rec_id):
    return render_tmux.session_colour(rec_id)

  def test_no_interactive_agent_is_empty(self):
    self.assertEqual(self.tab([]), ("", "", ""))
    self.assertEqual(self.tab([rec("h", pane=None, headless=True)]), ("", "", ""))
    self.assertEqual(self.tab([{"id": "x"}, None, "junk"]), ("", "", ""))

  def test_icon_is_the_session_hued_face_then_the_state_hued_glyph(self):
    a = rec("a", "waiting", pane="%1")
    nf, plain, note = self.tab([a])
    face_nf, face_pl = (faces.for_agent("devtools", "a", t) for t in ("nerd", "plain"))
    self.assertEqual(nf, "%s:%s warn:\U000F0E47" % (self.hue("a"), face_nf))
    self.assertEqual(plain, "%s:%s warn:!" % (self.hue("a"), face_pl))
    self.assertEqual(note, "")

  def test_every_state_takes_its_hue(self):
    want = {"waiting": "warn", "error": "error", "done": "ok", "quiet": "muted",
            "running": "blue", "spawned": "purple", "idle": "fg_faint"}
    for st, hue in want.items():
      nf, plain, _ = self.tab([rec("a", st, pane="%1")])
      self.assertTrue(nf.split(" ")[1].startswith(hue + ":"), (st, nf))
      self.assertTrue(plain.split(" ")[1].startswith(hue + ":"), (st, plain))

  def test_loop_and_drift_swap_the_glyph_and_the_hue_but_not_for_urgent_states(self):
    nf, plain, _ = self.tab([rec("a", "running", pane="%1", loop=True)])
    self.assertEqual(nf.split(" ")[1], "rose:\U000F04E7")
    self.assertEqual(plain.split(" ")[1], "rose:\u21bb")
    nf, _, _ = self.tab([rec("a", "running", pane="%1", drift=True)])
    self.assertEqual(nf.split(" ")[1], "orange:\U000F0F8B")
    nf, _, _ = self.tab([rec("a", "waiting", pane="%1", loop=True)])
    self.assertEqual(nf.split(" ")[1], "warn:\U000F0E47")

  def test_every_colour_is_a_hue_or_a_role(self):
    from .test_integration import HUES, ROLES
    for st in state.URGENCY:
      for icon in self.tab([rec("a", st, pane="%1", loop=True)])[:2]:
        for token in icon.split(" "):
          self.assertIn(token.split(":")[0], HUES | ROLES, (st, icon))

  def test_note_is_measured_or_estimate_plus_the_others_without_styles(self):
    self.assertEqual(self.tab([rec("a", pane="%1", progress="3/7")])[2], "3/7")
    self.assertEqual(self.tab([rec("a", pane="%1", estimate=40)])[2], "40%")
    for st in ("done", "idle", "error"):
      self.assertEqual(self.tab([rec("a", st, pane="%1", estimate=40)])[2], "", st)
    self.assertEqual(self.tab([rec("a", "done", pane="%1", estimate=40, progress="3/7")])[2], "3/7")
    two = [rec("a", pane="%1", progress="1/2"), rec("b", pane="%2")]
    self.assertEqual(self.tab(two)[2], "1/2 +1")
    for text in self.tab([rec("a", pane="%1", estimate=40), rec("b", pane="%2")]):
      self.assertNotIn("#[", text)

  def test_the_lead_is_the_most_urgent_agent_as_for_the_tab_strings(self):
    nf, _, _ = self.tab([rec("a", "running", pane="%1"), rec("b", "waiting", pane="%2")])
    self.assertIn("warn:", nf)
    self.assertTrue(nf.startswith(self.hue("b") + ":"))

  def test_no_style_codes_and_no_text(self):
    for part in self.tab([rec("a", "waiting", pane="%1", progress="1/2")]):
      self.assertNotIn("#[", part)
      self.assertNotIn("#{", part)


class TileStringsTest(RenderBase):
  def roll(self, recs):
    return state.global_rollup(recs)

  def test_nothing_running_is_empty(self):
    self.assertEqual(render_tmux.tile_strings(self.roll([])), ("", ""))

  def test_state_is_the_roll_up_and_text_holds_both_tiers_behind_one_switch(self):
    recs = [rec("a", "running", pane="%1"), rec("b", "running", pane="%2"),
            rec("c", "waiting", pane="%3"), rec("d", "done", pane="%4")]
    st, text = render_tmux.tile_strings(self.roll(recs))
    self.assertEqual(st, "waiting")
    nerd = X("<fg:warn>\U000F0E47 1 <fg:ok>\U000F012C 1 <fg:blue>\U000F040A 2")
    plain = X("<fg:warn>!1 <fg:ok>\u27131 <fg:blue>>2")
    self.assertEqual(text, "#{?#{e|<:#{client_width},63},%s#[default],%s#[default]}" % (plain, nerd))

  def test_the_branches_hold_no_comma_tmux_could_split_on(self):
    recs = [rec("a", "waiting", pane="%1", loop=True), rec("b", "error", pane="%2", drift=True)]
    _, text = render_tmux.tile_strings(self.roll(recs), loops=1, drifts=1)
    self.assertEqual(text.count(","), 3)  # the width test has one, then the two branches

  def test_loops_and_drifts_are_counted_like_the_pill(self):
    recs = [rec("a", "running", pane="%1")]
    _, text = render_tmux.tile_strings(self.roll(recs), loops=2, drifts=1)
    self.assertIn(X("<fg:rose>\U000F04E7 2"), text)
    self.assertIn(X("<fg:orange>\U000F0F8B 1"), text)

  def test_a_headless_run_alone_gives_the_state_and_a_nerd_count_only(self):
    st, text = render_tmux.tile_strings(
      self.roll([rec("h", "waiting", pane=None, headless=True)]))
    self.assertEqual(st, "waiting")
    plain, nerd = text.split(",")[2:]
    self.assertIn("\U000F018D 1", nerd)
    self.assertEqual(plain.replace("#[default]", ""), "")


class PillGoldenTest(RenderBase):
  def roll(self, recs):
    return state.global_rollup(recs)

  def test_no_agents_is_empty(self):
    self.assertEqual(render_tmux.pill_strings(self.roll([])), ("", ""))

  def test_counts_nerd_and_plain(self):
    recs = [rec("a", "running", pane="%1"), rec("b", "running", pane="%2"),
            rec("c", "waiting", pane="%3"), rec("d", "done", pane="%4")]
    nf, plain = render_tmux.pill_strings(self.roll(recs))
    self.assertEqual(nf, X(
      "<fg:on_accent><bg:warn>#[bold] %s <bg:surface_1> <fg:warn>\U000F0E47 1 <fg:ok>\U000F012C 1 "
      "<fg:blue>\U000F040A 2 #[default]" % SWD))
    self.assertEqual(plain, X(
      "<fg:on_accent><bg:warn>#[bold] swd <bg:surface_1> <fg:warn>!1 <fg:ok>\u27131 "
      "<fg:blue>>2 #[default]"))

  def test_head_takes_the_most_urgent_colour(self):
    for st, col in (("error", "error"), ("done", "ok"), ("running", "blue"), ("idle", "fg_faint")):
      nf, plain = render_tmux.pill_strings(self.roll([rec("a", st)]))
      self.assertTrue(nf.startswith(X("<fg:on_accent><bg:%s>#[bold]" % col)), st)
      self.assertTrue(plain.startswith(X("<fg:on_accent><bg:%s>#[bold]" % col)), st)

  def test_headless_group_nerd_only(self):
    recs = [rec("a", "running"), rec("h1", "running", pane=None, headless=True),
            rec("h2", "done", pane=None, headless=True)]
    nf, plain = render_tmux.pill_strings(self.roll(recs))
    self.assertEqual(nf, X(
      "<fg:on_accent><bg:blue>#[bold] %s <bg:surface_1> <fg:blue>\U000F040A 1<fg:surface_3>#[nobold] %s "
      "<fg:fg_mute>\U000F018D 2 #[default]" % (SWD, VBAR)))
    self.assertEqual(plain, X("<fg:on_accent><bg:blue>#[bold] swd <bg:surface_1> <fg:blue>>1 #[default]"))

  def test_headless_only(self):
    recs = [rec("h1", "done", pane=None, headless=True)]
    nf, plain = render_tmux.pill_strings(self.roll(recs))
    self.assertEqual(nf, X(
      "<fg:on_accent><bg:ok>#[bold] %s <bg:surface_1> <fg:fg_mute>#[nobold]\U000F018D 1 #[default]" % SWD))
    self.assertEqual(plain, "")

  def test_headless_only_plain_tier_is_empty_even_when_waiting(self):
    for st in state.URGENCY:
      nf, plain = render_tmux.pill_strings(self.roll([rec("h", st, pane=None, headless=True)]))
      self.assertEqual(plain, "", st)
      self.assertNotEqual(nf, "", st)

  def test_headless_only_plain_tier_ignores_loop_and_drift_too(self):
    _, plain = render_tmux.pill_strings(
      self.roll([rec("h", pane=None, headless=True)]), loops=1, drifts=1)
    self.assertEqual(plain, "")

  def test_loop_and_drift_counts(self):
    recs = [rec("a")]
    nf, plain = render_tmux.pill_strings(self.roll(recs), loops=2, drifts=1)
    self.assertIn(X("<fg:blue>\U000F040A 1 <fg:rose>\U000F04E7 2 <fg:orange>\U000F0F8B 1 #[default]"), nf)
    self.assertIn(X("<fg:blue>>1 <fg:rose>\u21bb2 <fg:orange>\u219d1 #[default]"), plain)

  def test_zero_loops_hidden(self):
    nf, _ = render_tmux.pill_strings(self.roll([rec("a")]), loops=0, drifts=0)
    self.assertNotIn("\U000F04E7", nf)

  def test_no_conditional_wrapper_and_no_bare_commas(self):
    nf, plain = render_tmux.pill_strings(self.roll([rec("a", "waiting")]))
    for s in (nf, plain):
      self.assertEqual(top_level_commas(s), 0)
      self.assertNotIn("#{", s)


if __name__ == "__main__":
  unittest.main()
