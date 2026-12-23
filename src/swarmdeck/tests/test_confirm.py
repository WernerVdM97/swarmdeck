import unittest

from swarmdeck.ui import app, confirm
from swarmdeck.ui.cells import Grid

ASK = confirm.Confirm("stop", "Stop Theme picker?", ["It is still working.", "The conversation is kept."], ("stop!", 7))
LONG = confirm.Confirm("reset", "Clear " + "very " * 30 + "stale rows?", ["note %d " % i * 9 for i in range(12)], ("x",))
SIZES = [(w, h) for w in (30, 36, 56, 58, 62, 90, 120, 200) for h in (8, 9, 13, 14, 20, 26, 60)]


def screen(c, w, h):
  g = Grid(w, h)
  confirm.draw(g, c)
  return g


class AnswerTest(unittest.TestCase):
  IDS = ["a", "b"]

  def step(self, ev, mode="popup", open=False):
    st = app.State("a", open, ASK)
    return app.reduce(st, self.IDS, ev, mode)

  def test_y_and_a_tap_on_yes_say_yes(self):
    for ev in (("key", "y"), ("key", "Y"), ("answer", True)):
      for mode in ("popup", "cli"):
        self.assertEqual(self.step(ev, mode), (app.State("a", False), ("stop!", 7)), ev)

  def test_anything_else_says_no_and_does_nothing_more(self):
    evs = [("key", k) for k in ("n", "N", "esc", "enter", "space", "q", "ctrl-c", "j", "r", "s", "x", "alt-y", "tab")]
    for ev in evs + [("answer", False), ("wheel", 1), ("pick", "b"), ("toggle", "est")]:
      self.assertEqual(self.step(ev, open=True), (app.State("a", True), None), ev)

  def test_a_closed_terminal_still_quits(self):
    self.assertEqual(self.step(("eof",))[1], ("quit",))

  def test_a_question_outlives_a_refresh_that_empties_the_list(self):
    st = app.normalize(app.State("a", True, ASK), [], ["a"])
    self.assertEqual(st, app.State(None, False, ASK))
    self.assertEqual(app.normalize(app.State("a", False, ASK), ["b"], ["a"]), app.State("b", False, ASK))


class BoxTest(unittest.TestCase):
  def test_it_shows_the_question_the_notes_and_both_tiles(self):
    for w, h in ((58, 22), (120, 26), (62, 23)):
      text = "\n".join(screen(ASK, w, h).rows())
      for part in (" stop ", ASK.question, "It is still working.", "The conversation is kept.", "(y)es", "(n)o"):
        self.assertIn(part, text, (w, h))

  def test_it_fits_every_screen_and_keeps_both_tiles(self):
    for c in (ASK, LONG):
      for w, h in SIZES:
        p = confirm.place(c, w, h)
        self.assertTrue(0 <= p.x and p.x + p.w <= w and 0 <= p.y and p.y + p.h <= h, (w, h, p[:4]))
        text = "\n".join(screen(c, w, h).rows())
        self.assertIn("(y)es", text, (w, h))
        self.assertIn("(n)o", text, (w, h))
        for x0, y0, x1, y1 in p.tiles.values():
          self.assertTrue(p.x < x0 and x1 < p.x + p.w and p.y < y0 and y1 < p.y + p.h, (w, h))

  def test_the_drawn_yes_tile_is_the_one_that_answers(self):
    for w, h in SIZES:
      g = screen(ASK, w, h)
      for y in range(h):
        for x in range(w):
          red = g.cell(x, y).bg == "error"
          self.assertEqual(confirm.click_event(ASK, w, h, x, y), ("answer", red), (w, h, x, y))

  def test_the_tiles_are_tall_where_there_is_room(self):
    height = lambda h: confirm.place(ASK, 62, h).tiles[True][3] - confirm.place(ASK, 62, h).tiles[True][1]
    self.assertEqual([height(h) for h in (8, 13, 14, 23)], [1, 1, 3, 3])

  def test_what_is_behind_stays_beside_the_box(self):
    g = Grid(80, 20)
    for y in range(20):
      g.put(0, y, "#" * 80)
    confirm.draw(g, ASK)
    p = confirm.place(ASK, 80, 20)
    rows = g.rows()
    self.assertEqual(rows[0], "#" * 80)
    self.assertEqual(rows[p.y][:p.x], "#" * p.x)
    self.assertNotIn("#", "".join(r[p.x:p.x + p.w] for r in rows[p.y:p.y + p.h]))


if __name__ == "__main__":
  unittest.main()
