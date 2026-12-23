"""The face picker: the model, keys and clicks, the drawing at every size, and the real program.

The harness is the made-up one of test_facelist, and every name is invented.
"""
import json
import os
import re
import sys
import time
import unittest
from unittest import mock

from swarmdeck import facelist, faces, render_tmux, store
from swarmdeck.ui import app, cells, glyphs, layout, picker
from swarmdeck.ui.picker import State

from .test_app import Pty
from .test_facelist import ListCase

NERD, PLAIN = glyphs.TIERS
SIZES = [(120, 40, NERD), (100, 27, NERD), (90, 24, NERD), (89, 30, NERD), (62, 23, PLAIN), (56, 20, NERD),
         (56, 20, PLAIN), (120, 30, PLAIN), (44, 16, PLAIN), (36, 12, PLAIN), (30, 8, PLAIN),
         (40, 10, NERD), (30, 8, NERD)]
G = dict(glyphs.SPECIES)


def key(*names):
  return [("key", n) for n in names]


class PickerCase(ListCase):
  """~/code with orchard (an agent at work), cellar and packline, the folders notes and papers/{a,b},
  and fig, where no agent has run. orchard and cellar share the owl."""

  def setUp(self):
    super().setUp()
    p = mock.patch.object(picker.emit, "safe_publish")
    self.publish = p.start()
    self.addCleanup(p.stop)
    now = time.time()
    self.save_faces({"orchard": "owl", "cellar": "owl", "packline": "robot"})
    self.agent("s1", self.repo("code", "orchard"), face={"repo": "orchard"}, repo="orchard",
               label="Grade the late blocks", pane="%1", window="@1")
    self.ran(self.repo("code", "cellar"), now - 100, "s2")
    self.ran(self.repo("code", "packline"), now - 200)
    self.ran(self.folder("notes"), now - 300, "s3")
    self.ran(self.folder("papers", "a"), now - 400)
    self.ran(self.folder("papers", "b"), now - 500)
    self.repo("code", "fig")

  def save_faces(self, species, **more):
    os.makedirs(store.state_root(), exist_ok=True)
    greek = dict(zip(species, glyphs.GREEK))
    with open(faces.faces_path(), "w") as f:
      json.dump(dict({"species": species, "greek": greek, "set": "arcade"}, **more), f)

  def saved(self):
    with open(faces.faces_path()) as f:
      return json.load(f)

  def picker(self, tier=NERD):
    p = picker.Picker(tier)
    while p.looking and not p.looking.done:
      time.sleep(0.001)
    p.poll()
    return p

  def do(self, p, *events, **kw):
    w, h = kw.get("size", (100, 30))
    for ev in events:
      p.view(w, h)
      p.apply(ev if isinstance(ev, tuple) else ("key", ev), w, h)
    return p

  def path(self, *parts):
    return os.path.join(self.home, *parts)

  @staticmethod
  def names(p):
    return [c.entry.name for c in p.model.cards]

  @staticmethod
  def rows(p, w=100, h=30):
    return p.view(w, h).g.rows()


class CardsTest(PickerCase):
  def test_the_order(self):
    p = self.picker()
    self.assertEqual(self.names(p), ["orchard", "cellar", "packline", "notes", "a", "b", "fig"])
    self.assertEqual([c.dim for c in p.model.cards], [False] * 6 + [True])

  def test_a_repo_where_no_agent_has_run_has_a_question_mark(self):
    p = self.picker()
    self.assertIsNone(p.model.card(("repo", "fig")).face)
    self.assertNotIn("fig", self.saved()["species"])
    self.assertTrue(any(" ? " in r for r in self.rows(p)))
    self.do(p, ("card", ("repo", "fig")), "enter")
    self.assertEqual(self.saved()["species"]["fig"], p.model.card(("repo", "fig")).face["species"])
    self.assertFalse(any(" ? " in r for r in self.rows(p)))
    self.assertTrue(p.model.card(("repo", "fig")).dim)

  def test_the_colour_is_that_of_the_agent(self):
    p = self.picker()
    hue = lambda name: picker.colour(p.model.card(("repo", name)))
    self.assertEqual(hue("orchard"), render_tmux.session_colour("s1"))
    self.assertEqual(hue("cellar"), render_tmux.session_colour("s2"))
    self.assertIsNone(hue("packline"))  # nobody knows which agent it was

  def test_a_shared_face_says_with_whom(self):
    p = self.picker()
    self.assertEqual(p.model.also(("repo", "orchard"), "species", "owl"), ["cellar"])
    for w, h in ((100, 30), (62, 23), (56, 20)):
      text = "\n".join(self.rows(p, w, h))
      self.assertIn("cellar", re.search(r"also (on )?cellar", text).group(), (w, h))
      self.assertRegex(text, r"also (on )?orchard")

  def test_a_shared_face_is_loud_only_while_there_is_a_free_one(self):
    p = self.picker()
    card = p.model.card(("repo", "orchard"))
    self.assertEqual(picker._mark(p.model, card, 20)[1], "warn")
    p.model.book.free = lambda key: False
    self.assertEqual(picker._mark(p.model, card, 20)[1], "fg_mute")

  def test_every_listed_repo_and_folder_has_a_saved_face_of_its_own(self):
    p = self.picker()
    s = self.saved()
    self.assertEqual({r: s["species"][r] for r in ("orchard", "cellar", "packline")},
                     {"orchard": "owl", "cellar": "owl", "packline": "robot"})
    self.assertEqual(set(s["dirs"]), {self.path("notes"), self.path("papers", "a"), self.path("papers", "b")})
    drawn = [c.face["species"] for c in p.model.cards if c.face]
    self.assertEqual(len(set(drawn)), len(drawn) - 1)

  def test_a_state_folder_that_cannot_be_written(self):
    os.chmod(store.state_root(), 0o500)
    self.addCleanup(os.chmod, store.state_root(), 0o700)
    if os.access(store.state_root(), os.W_OK):
      self.skipTest("root ignores directory modes")
    p = self.picker()
    self.assertTrue(all(c.face for c in p.model.cards if c.entry.ran))
    self.do(p, "enter", "right", "enter")
    self.assertEqual(p.note, "could not save that")

  def test_an_agent_that_starts_shows_up(self):
    p = self.picker()
    self.assertFalse(p.poll())
    time.sleep(0.02)
    self.agent("s9", self.folder("sandbox"))
    self.assertTrue(p.poll())
    self.assertIn("sandbox", self.names(p))

  def test_nothing_at_all(self):
    self.fake.ran_in = []
    store.delete("s1")
    p = self.picker()
    self.assertEqual(self.names(p), [])
    for k in ("enter", "down", "right", "end", "x", "o", "tab", ".", "pgdn"):
      self.do(p, k)
    self.assertTrue(any("no agent has run" in r for r in self.rows(p)))


class MoveTest(unittest.TestCase):
  """A made-up list of ten cards, four across, two rows of them on the screen."""
  GEO = picker.Geo(4, 2, 20, 6, 0, 4, True)

  def setUp(self):
    entries = [facelist.Entry(("repo", "r%d" % i), "r%d" % i, "/r%d" % i, 1, 1000 - i, None, None, None, True)
               for i in range(10)]
    self.model = picker.Model(entries, faces.Book({"species": {}, "greek": {}, "dirs": {}, "hidden": [],
                                                   "other": {"dirs": []}}), NERD, 2000)

  def go(self, at, *keys):
    st = State(("repo", "r%d" % at))
    for k in keys:
      st, action = picker.reduce(st, self.model, k if isinstance(k, tuple) else ("key", k), self.GEO)
      self.assertIsNone(action)
    return int(st.sel[1][1:])

  def test_arrows_and_vim_keys(self):
    for a, b in (("left", "h"), ("right", "l"), ("up", "k"), ("down", "j")):
      self.assertEqual(self.go(5, a), self.go(5, b))
    self.assertEqual([self.go(5, k) for k in ("left", "right", "up", "down")], [4, 6, 1, 9])

  def test_the_edges(self):
    self.assertEqual([self.go(0, "left"), self.go(2, "up"), self.go(9, "right"), self.go(9, "down")], [0, 2, 9, 9])
    self.assertEqual(self.go(7, "down"), 9)  # the last row is shorter

  def test_far(self):
    self.assertEqual([self.go(5, k) for k in ("home", "g", "end", "G", "pgdn", "pgup")], [0, 0, 9, 9, 9, 0])

  def test_the_wheel_moves_a_row(self):
    self.assertEqual([self.go(5, ("wheel", 1)), self.go(5, ("wheel", -1))], [9, 1])

  def test_leaving(self):
    for k in ("esc", "q", "ctrl-c"):
      self.assertEqual(picker.reduce(State(("repo", "r0")), self.model, ("key", k), self.GEO)[1], ("quit",))


class ChooseTest(PickerCase):
  def test_a_pick_shows_and_enter_saves_it(self):
    p = self.do(self.picker(), "enter", "right")
    self.assertEqual(p.state.pick["species"], "controller")
    self.assertTrue(any("controller  free" in r for r in self.rows(p)))
    self.assertEqual(self.saved()["species"]["orchard"], "owl")
    self.publish.assert_not_called()
    self.do(p, "enter")
    self.assertEqual((self.saved()["species"]["orchard"], p.state.open), ("controller", False))
    self.assertEqual(self.saved()["greek"]["orchard"], glyphs.GREEK[0])
    self.publish.assert_called_once_with()
    self.assertEqual(faces.of(store.load("s1"), NERD), G["controller"])  # the live agent has it at once

  def test_esc_changes_nothing(self):
    p = self.picker()
    with open(faces.faces_path()) as f:
      before = f.read()
    for k in ("esc", "q", "backspace"):
      self.do(p, "enter", "down", "tab", "left", k)
      self.assertFalse(p.state.open)
    with open(faces.faces_path()) as f:
      self.assertEqual(f.read(), before)

  def test_enter_without_a_change_saves_nothing(self):
    p = self.do(self.picker(), "enter", "right", "left", "enter")
    self.assertFalse(p.state.open)
    self.publish.assert_not_called()

  def test_the_keys_of_the_sets(self):
    p = self.do(self.picker(), "enter")
    s = self.saved()
    taken = [f["species"] for f in s["dirs"].values()] + list(s["species"].values())
    for k, want in (("up", "owl"), ("down", "duck"), ("j", "carrot"), ("j", "comet"), ("end", "station"),
                    ("k", "sprout"), ("home", "apple"), ("h", "apple"), ("l", "cherries"),
                    ("0", next(n for n, _ in glyphs.SETS[0][1] if n not in taken))):
      self.do(p, k)
      self.assertEqual(p.state.pick["species"], want, k)

  def test_the_letter_is_chosen_in_the_same_screen(self):
    p = self.do(self.picker(), "enter", "right", "tab", "end", "enter")
    s = self.saved()
    self.assertEqual((s["species"]["orchard"], s["greek"]["orchard"]), ("controller", glyphs.GREEK[-1]))

  def test_the_plain_tier_has_letters_only(self):
    p = self.do(self.picker(PLAIN), "enter", "tab", "down", "right", size=(62, 23))
    text = "\n".join(self.rows(p, 62, 23))
    self.assertEqual(p.state.focus, "greek")
    self.assertNotIn("arcade", text)
    self.assertFalse(set(text) & set(G.values()))
    self.do(p, "enter", size=(62, 23))
    self.assertEqual(self.saved()["greek"]["orchard"], glyphs.GREEK[1])
    self.assertEqual(self.saved()["species"]["orchard"], "owl")

  def test_a_face_in_use_warns_with_the_name_and_can_still_be_had(self):
    p = self.do(self.picker(), "enter", ("pick", "species", "robot"))
    text = "\n".join(self.rows(p))
    self.assertIn("robot  also on packline", text)
    self.assertIn("(enter) save anyway", text)
    self.do(p, "enter")
    self.assertEqual(self.saved()["species"]["orchard"], "robot")

  def test_a_letter_that_must_repeat_is_no_reason_to_warn(self):
    many = {"r%d" % i: "ghost" for i in range(10)}
    self.save_faces(many)
    p = self.do(self.picker(), ("card", ("repo", "fig")))
    self.assertNotIn("anyway", "\n".join(self.rows(p)))
    self.do(p, "tab", "right")
    self.assertIn("anyway", "\n".join(self.rows(p)))

  def test_every_glyph_shows_at_once(self):
    p = self.do(self.picker(), "enter")
    for w, h in ((120, 40), (90, 24), (56, 20), (62, 14)):
      text = "".join(self.rows(p, w, h))
      self.assertEqual([n for n, g in glyphs.SPECIES if g not in text], [], (w, h))

  def test_a_card_that_goes_while_it_is_open(self):
    p = self.do(self.picker(), ("card", ("dir", self.path("papers", "b"))))
    self.assertTrue(p.state.open)
    self.fake.ran_in.pop()
    p.refresh()
    self.assertFalse(p.state.open)
    self.assertEqual(p.state.sel, ("repo", "fig"))  # what took its place


class PreviewTest(PickerCase):
  def test_the_tab_is_the_string_tmux_gets(self):
    p = self.do(self.picker(), "enter", "right", "enter")
    card = p.model.card(("repo", "orchard"))
    for tier in glyphs.TIERS:
      p.set_tier(tier)
      with mock.patch.object(picker, "styled", side_effect=lambda text: text):
        shown = [picker.tab(p.model, card._replace(face=p.model.card(card.ref).face), p.model.card(card.ref).face, cur)
                 for cur in (True, False)]
      real = render_tmux.window_strings([store.load("s1")], tier, name_fmt="orchard")
      if tier == PLAIN:  # there tmux cuts the name
        real = real.replace("#{=8:orchard}", "orchard")
      self.assertEqual(real, "#{?window_active,%s,%s}" % tuple(shown))

  def test_styled_reads_the_styles_and_the_escapes(self):
    line = picker.styled("#[fg=#112233]#[bg=#445566]#[bold] a #[nobold]" + render_tmux.esc("b#,}")
                         + "#[italics]c#[default]d")
    self.assertEqual(line.r, [(" a ", "#112233", "#445566", "b"), ("b", "#112233", "#445566", ""),
                              ("#", "#112233", "#445566", ""), (",", "#112233", "#445566", ""),
                              ("}", "#112233", "#445566", ""), ("c", "#112233", "#445566", "i"), ("d", None, None, "")])

  def test_the_row_is_the_one_the_dashboard_draws(self):
    p = self.do(self.picker(), "enter", "right")
    card = p.model.card(("repo", "orchard"))
    row = picker._row(p.model, card, p.state, 60)
    self.do(p, "enter")
    ctx = layout.Ctx([store.load("s1")], tier=NERD, now=p.model.now)
    self.assertEqual([l.r for l in row], [l.r for l in layout._item(ctx, ctx.order[0], 60, True)])


class SetTest(PickerCase):
  def test_the_set_for_new_repos(self):
    p = self.do(self.picker(), "tab", "tab")
    self.assertEqual(self.saved()["set"], "harvest")
    self.do(p, "btab")
    self.assertEqual(self.saved()["set"], "critters")
    self.do(p, ("set", "shapes"))
    self.assertEqual((self.saved()["set"], faces.species("new")), ("shapes", "circle"))
    self.assertEqual(self.saved()["species"]["orchard"], "owl")

  def test_dealing_asks_first(self):
    p = self.do(self.picker(), ("set", "harvest"))
    before = self.saved()
    self.do(p, "D")
    self.assertIn("harvest", p.state.confirm.question)
    self.do(p, "n")
    self.assertEqual((self.saved(), p.state.confirm), (before, None))
    self.do(p, "D", "y")
    s = self.saved()
    got = [s["species"][r] for r in ("orchard", "cellar", "packline")] + [f["species"] for f in s["dirs"].values()]
    self.assertEqual(sorted(got), sorted(["apple", "cherries", "citrus", "grapes", "pineapple", "watermelon"]))
    self.assertEqual(got[0], "apple")  # the newest first
    self.assertEqual(s["greek"], before["greek"])
    self.do(p, "D")
    self.assertIsNone(p.state.confirm)
    self.assertIn("nothing to deal", p.note)

  def test_the_plain_tier_deals_letters(self):
    before = self.saved()
    self.save_faces(before["species"])
    for r in ("orchard", "cellar"):
      faces.choose(("repo", r), {"greek": glyphs.GREEK[5]})
    p = self.picker(PLAIN)
    self.do(p, "tab", "D", "y", size=(62, 23))
    s = self.saved()
    self.assertEqual((s["species"], s["set"]), (before["species"], "arcade"))
    self.assertNotEqual(s["greek"]["orchard"], s["greek"]["cellar"])


class FolderKeysTest(PickerCase):
  def notes(self):
    return ("dir", self.path("notes"))

  def test_hide_and_bring_back(self):
    p = self.do(self.picker(), "right", "right", "right")
    self.assertEqual(p.state.sel, self.notes())
    self.do(p, "x")
    self.assertNotIn("notes", self.names(p))
    self.assertEqual(p.state.sel, ("dir", self.path("papers", "a")))
    self.assertIn("1 hidden", self.rows(self.do(p, "left", "right"))[-1])
    self.do(p, ".")
    self.assertEqual(self.names(p), ["orchard", "cellar", "packline", "a", "b", "notes", "fig"])
    self.assertTrue(any("hidden" in r for r in self.rows(p)[:-1]))
    self.do(p, ("card", self.notes()), "x")
    self.assertEqual(self.saved().get("hidden"), None)
    self.do(p, ".")
    self.assertIn("notes", self.names(p))

  def test_a_repo_can_be_neither_hidden_nor_grouped(self):
    for k in ("x", "o", "O"):
      for opened in ((), ("enter",)):
        p = self.do(self.picker(), *(opened + (k,)))
        self.assertIn("only a folder outside git", p.note)
        self.assertIsNone(p.state.confirm)

  def test_the_group(self):
    a = ("dir", self.path("papers", "a"))
    p = self.picker()
    before = faces.folder(a[1])
    self.do(p, ("card", a), "O")
    self.assertIn("papers", p.state.confirm.question)
    self.assertIn("2 folders", p.state.confirm.notes[0])
    self.do(p, "n")
    self.assertNotIn("other", self.saved())
    self.do(p, "O", "y")
    self.assertEqual(self.saved()["other"]["dirs"], [self.path("papers")])
    self.assertEqual(self.names(p), ["orchard", "cellar", "packline", "notes", "other", "fig"])
    self.assertEqual((p.state.sel, p.model.card(faces.OTHER).entry.folders), (faces.OTHER, 2))
    self.do(p, "enter", ("pick", "species", "sprout"), "enter")
    self.assertEqual(faces.folder(a[1])["species"], "sprout")
    self.do(p, "enter")
    self.assertIn("(1) ~/papers", "\n".join(self.rows(p)))
    self.do(p, "9", "1")
    self.assertNotIn("other", self.saved())
    self.assertEqual((p.state.sel, p.state.open), (a, False))
    self.assertEqual(faces.folder(a[1]), before)

  def test_one_folder_by_itself(self):
    p = self.do(self.picker(), ("card", ("dir", self.path("papers", "a"))), "o", "y")
    self.assertEqual(self.saved()["other"]["dirs"], [self.path("papers", "a")])
    self.assertIn("b", self.names(p))

  def test_a_folder_at_the_top_has_no_parent_to_offer(self):
    for path in ("/srv", self.home):
      card = picker.Card(("dir", path), None, None, False, False)
      self.assertIsNone(picker._folder_key(card, "O"))
      self.assertEqual(picker._folder_key(card, "o"), ("group", path))
    card = picker.Card(("dir", self.path("notes")), None, None, False, False)
    self.assertEqual(picker._folder_key(card, "O"), ("group", self.home))


class DrawTest(PickerCase):
  """Nothing is cut off, whatever the size, and every button is where it is drawn."""

  def setUp(self):
    super().setUp()
    for i in range(30):
      self.ran(self.repo("code", "plot-%02d" % i), 1000 - i)
    self.ran(self.folder("a-folder-with-quite-a-long-name-for-a-card"), 900)
    faces.group(self.path("papers"))
    real = cells.Grid.put

    def put(grid, x, y, text, *args, **kw):
      end = real(grid, x, y, text, *args, **kw)
      self.over += [(x, y, text)] if text.strip() and not (0 <= x and end <= grid.w and 0 <= y < grid.h) else []
      return end
    self.over = []
    p = mock.patch.object(cells.Grid, "put", put)
    p.start()
    self.addCleanup(p.stop)

  def check(self, p, w, h, what):
    c = p.view(w, h)
    self.assertEqual(self.over, [], (what, w, h))
    for x0, y0, x1, y1, ev in c.hits:
      self.assertTrue(0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h or x0 == x1 or y0 == y1, (what, w, h, ev))
    return c

  def test_at_every_size(self):
    long = ("dir", self.path("a-folder-with-quite-a-long-name-for-a-card"))
    for w, h, tier in SIZES:
      p = self.picker(tier)
      self.check(p, w, h, "cards")
      for ref in (("repo", "orchard"), ("repo", "fig"), faces.OTHER, long):
        self.do(p, ("card", ref), size=(w, h))
        c = self.check(p, w, h, ref)
        events = [hit[4] for hit in c.hits]
        self.assertIn(("key", "enter"), events, (ref, w, h))
        self.assertIn(("key", "esc"), events, (ref, w, h))
        for v in (G if tier == NERD else glyphs.GREEK):
          self.assertIn(("pick", "species" if tier == NERD else "greek", v), events, (ref, w, h))
        self.do(p, "esc", size=(w, h))
        self.check(p, w, h, "back at the cards")

  def test_the_cursor_is_always_on_the_screen(self):
    for w, h, tier in SIZES:
      p = self.picker(tier)
      for k in ["down"] * 45 + ["pgup"] * 3 + ["end", "home", "pgdn"]:
        self.do(p, k, size=(w, h))
        c = p.view(w, h)
        self.assertIn(("card", p.state.sel), [hit[4] for hit in c.hits], (w, h, k))

  def test_all_cards_can_be_reached_by_scrolling(self):
    for w, h, tier in SIZES:
      p, seen = self.picker(tier), set()
      for _ in range(45):
        seen |= {hit[4][1] for hit in p.view(w, h).hits if hit[4][0] == "card"}
        self.do(p, ("wheel", 1), size=(w, h))
      self.assertEqual(seen, set(p.model.refs), (w, h))

  def test_a_click_beside_the_thumb_turns_the_page(self):
    p = self.picker()
    c = p.view(100, 30)
    below = next(hit for hit in c.hits if hit[4] == ("key", "pgdn"))
    self.assertEqual(c.hit(below[0], below[3] - 1), ("key", "pgdn"))
    self.assertFalse(any(hit[4] == ("key", "pgup") and hit[1] < hit[3] for hit in c.hits))

  def test_a_click_is_the_card_glyph_or_key_it_is_on(self):
    p = self.picker()
    c = p.view(120, 40)
    y = next(i for i, r in enumerate(c.g.rows()) if " cellar " in r and "\u2502" in r)
    ev = c.hit(c.g.rows()[y].index("cellar"), y)
    self.assertEqual(ev, ("card", ("repo", "cellar")))
    self.do(p, ev, size=(120, 40))
    c = p.view(120, 40)
    y = next(i for i, r in enumerate(c.g.rows()) if G["carrot"] in r)
    self.assertEqual(c.hit(c.g.rows()[y].index(G["carrot"]), y), ("pick", "species", "carrot"))
    y = next(i for i, r in enumerate(c.g.rows()) if "(enter) save" in r)
    self.assertEqual(c.hit(c.g.rows()[y].index("(enter) save"), y), ("key", "enter"))
    self.assertIsNone(c.hit(119, 39))

  def test_too_small_to_read_is_no_answer(self):
    p = self.do(self.picker(), ("set", "harvest"), "D")
    self.assertIsNotNone(p.state.confirm)
    self.assertIn("too small", p.view(29, 20).g.rows()[0])
    self.assertIsNone(p.state.confirm)

  def test_a_question_takes_every_event(self):
    p = self.do(self.picker(), ("set", "harvest"), "D")
    before = self.saved()
    self.do(p, ("card", ("repo", "cellar")))
    self.assertEqual((p.state.confirm, p.state.open, self.saved()), (None, False, before))


CHILD = """
import sys
from swarmdeck import facelist, harness
facelist._nowhere = lambda: ("/nowhere/",)
class Fake(harness.Harness):
  def folders(self):
    return [harness.Folder(p, 1000 - i, "s%%d" %% i) for i, p in enumerate(%r)]
harness.ADAPTERS = {"fake": Fake()}
from swarmdeck import cli
sys.exit(cli.main(%r))
"""


class ProgramTest(ListCase):
  """The real program on a pty: `swd faces`, and the dashboard's way in."""

  def start(self, *args, **kw):
    paths = [self.repo("code", n) for n in ("orchard", "cellar")] + [self.folder("notes")]
    self.repo("code", "fig")
    env = {k: os.environ[k] for k in ("HOME", "SWD_STATE_DIR", "SWD_CONFIG")}
    p = Pty(self, (), kw.get("size", (100, 30)), env, cmd=[sys.executable, "-c", CHILD % (paths, list(args))])
    return p

  def click(self, p, text):
    y = p.screen.find(text)[0]
    p.send("\x1b[<0;%d;%dM" % (p.screen.line(y).index(text) + 2, y + 1))

  def species(self):
    with open(faces.faces_path()) as f:
      return json.load(f)["species"]

  def test_by_keys(self):
    p = self.start("faces")
    p.wait_for(lambda s: s.find("orchard") and s.find("fig"), what="the cards")
    p.send("\r")
    p.wait_for(lambda s: s.find("(enter) save"), what="the sets")
    p.send("\x1b[B")
    p.wait_for(lambda s: s.find("cat  free"), what="the pick")
    p.send("\r")
    p.wait_for(lambda s: s.find("saved"), what="the save")
    self.assertEqual(self.species()["orchard"], "cat")
    p.send("q")
    self.assertEqual(p.wait_exit(), 0)
    p.assert_restored()

  def test_by_mouse_and_a_question(self):
    p = self.start("faces")
    p.wait_for(lambda s: s.find("fig"), what="the cards")
    self.click(p, " harvest ")
    p.wait_for(lambda s: s.find("new repos get harvest"), what="the set")
    self.click(p, "cellar")
    p.wait_for(lambda s: s.find("(esc) cancel"), what="the sets")
    self.click(p, "(esc) cancel")
    p.wait_for(lambda s: s.find("deal to all"), what="the cards again")
    self.click(p, "deal to all")
    p.wait_for(lambda s: s.find("(y)es"), what="the question")
    self.click(p, "(y)es")
    p.wait_for(lambda s: s.find("dealt"), what="the deal")
    self.assertEqual(self.species(), {"orchard": "apple", "cellar": "cherries"})
    self.click(p, "faces")
    p.send("q")
    self.assertEqual(p.wait_exit(), 0)

  def test_a_resize_is_a_no(self):
    p = self.start("faces")
    p.wait_for(lambda s: s.find("fig"), what="the cards")
    p.send("\t")
    p.wait_for(lambda s: s.find("critters glyphs"), what="the set")
    p.send("D")
    p.wait_for(lambda s: s.find("(y)es"), what="the question")
    p.resize(62, 23)
    p.wait_for(lambda s: s.find("2 faces") or s.find("3 faces") and not s.find("(y)es"), what="the phone layout")
    p.send("y")
    p.send("q")
    self.assertEqual(p.wait_exit(), 0)
    self.assertEqual(set(self.species().values()), {"robot", "invader"})

  def test_from_the_dashboard_and_back(self):
    self.agent("s0", self.repo("code", "orchard"), pane="%1", window="@1", label="Grade the late blocks",
               face={"repo": "orchard"})
    for size, args in (((62, 28), ("dash", "--popup", "--tier", "nerd")), ((120, 30), ("dash",))):
      p = self.start(*args, size=size)
      p.wait_for(lambda s: s.find("Grade the late"), what="the dashboard")
      for way in ("key", "chip"):
        if way == "key":
          p.send("f")
        else:
          self.click(p, "faces")
        p.wait_for(lambda s: s.find("cellar") and s.find("enter open"), what="the picker by " + way)
        p.send("\x1b")
        p.wait_for(lambda s: s.find("Grade the late") and s.find("faces") and not s.find("cellar"),
                   what="the dashboard again")
      p.send("q")
      self.assertEqual(p.wait_exit(), 0)
      p.assert_restored()

  def test_a_closed_terminal_ends_both(self):
    p = self.start("dash")
    p.wait_for(lambda s: s.find("faces"), what="the dashboard")
    p.send("f")
    p.wait_for(lambda s: s.find("cellar"), what="the picker")
    p.close()
    self.assertIsNotNone(p.proc.poll())

  def test_usage(self):
    for argv in (["--tier"], ["--tier", "emoji"], ["x"]):
      with mock.patch.object(sys, "stderr"):
        self.assertEqual(picker.main(argv), 2)
    with mock.patch.object(sys, "stderr"), mock.patch.object(os, "isatty", return_value=False):
      self.assertEqual(picker.main([]), 2)


class FooterTest(unittest.TestCase):
  def test_the_chip_answers_a_click_in_every_layout(self):
    for tier in glyphs.TIERS:
      for mode, w in (("popup", 56), ("popup", 62), ("cli", 120)):
        ctx = layout.Ctx([], tier=tier)
        frame = app.frame_of(ctx, mode, w, 20)
        x0, x1, _ = next(t for t in frame.toggles if t[2] == "faces")
        self.assertIn("faces", "".join(r[0] for r in layout.footer(ctx, w, mode).r)[x0:x1])
        self.assertEqual(app.click_event(frame, x1 - 1, 19), ("key", "f"))
    self.assertEqual(app.reduce(app.State(None, False), [], ("key", "f"), "popup")[1], ("faces",))


if __name__ == "__main__":
  unittest.main()
