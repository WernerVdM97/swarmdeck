"""An "are you sure" box over the dashboard, for anything that cannot be undone.

Put a `Confirm` in the app's `State`: every input then answers it, `y` or a tap on the yes tile
with yes and anything else with no. On a yes `reduce` returns its `action`. Pure, like layout.py.
"""
from collections import namedtuple

from swarmdeck.ui import layout
from swarmdeck.ui.cells import L, width

# title: a word in the frame; question: what is asked; notes: what it means, one text per line;
# action: what reduce returns on a yes
Confirm = namedtuple("Confirm", "title question notes action")
# where: x, y, w, h of the box; lines: its inside; tiles: {True: yes, False: no} as (x0, y0, x1, y1)
Placed = namedtuple("Placed", "x y w h lines tiles")

MAX_W = 52
PAD = 2
BG = "bg_sunk"
EDGE = "error"
TILES = ((True, "(y)es", "on_accent", "error"), (False, "(n)o", "fg", "surface_2"))
TILE_W = 11
TALL = 14  # a screen this high has room for tiles that are easy to tap
FRAME = "\u250f\u2501\u2513\u2503\u2517\u251b"


def answer(ev):
  """Whether an input event says yes."""
  return ev in (("answer", True), ("key", "y"), ("key", "Y"))


def place(c, w, h):
  """The box on a w x h screen, centred; it wraps and then cuts what does not fit."""
  room = min(MAX_W, w - 2) - 2 - 2 * PAD
  tall = h >= TALL
  tile_h = 3 if tall else 1
  tiles_w = len(TILES) * TILE_W + PAD * (len(TILES) - 1)
  pads = 3 if tall else 0  # above the question, above the tiles, below them
  question = layout._wrap(c.question, room)
  notes = [part for n in c.notes for part in layout._wrap(n, room)]
  notes = notes[:max(0, h - 2 - pads - tile_h - len(question))]
  inner = max([tiles_w, width(c.title) + 2] + [width(t) for t in question + notes])
  lines = [L().sp(PAD).add(t, "fg", None, "b") for t in question] + [L().sp(PAD).add(t, "fg_dim") for t in notes]
  if tall:
    lines = [L()] + lines + [L()]
  bw, bh = inner + 2 * PAD + 2, len(lines) + tile_h + 2 + (1 if tall else 0)
  x, y = max(0, (w - bw) // 2), max(0, (h - bh) // 2)
  tiles, tx, ty = {}, x + 1 + PAD, y + 1 + len(lines)
  for yes, _, _, _ in TILES:
    tiles[yes] = (tx, ty, tx + TILE_W, ty + tile_h)
    tx += TILE_W + PAD
  return Placed(x, y, bw, bh, lines, tiles)


def draw(grid, c):
  grid.unlink()  # a terminal can open a hyperlink by itself, past the question
  p = place(c, grid.w, grid.h)
  tl, bar, tr, side, bl, br = FRAME
  grid.fill(p.x, p.y, p.w, p.h, BG)
  grid.put(p.x, p.y, tl + bar * (p.w - 2) + tr, EDGE)
  grid.put(p.x + 2, p.y, " %s " % c.title, "fg", None, "b")
  for y in range(p.y + 1, p.y + p.h - 1):
    grid.put(p.x, y, side, EDGE)
    grid.put(p.x + p.w - 1, y, side, EDGE)
  grid.put(p.x, p.y + p.h - 1, bl + bar * (p.w - 2) + br, EDGE)
  for i, line in enumerate(p.lines):
    grid.put_line(p.x + 1, p.y + 1 + i, line, line.w)
  for yes, text, fg, bg in TILES:
    x0, y0, x1, y1 = p.tiles[yes]
    grid.fill(x0, y0, x1 - x0, y1 - y0, bg)
    grid.put(x0 + (x1 - x0 - len(text)) // 2, y0 + (y1 - y0) // 2, text, fg, bg, "b")


def click_event(c, w, h, x, y):
  """The event for a click: only the yes tile says yes."""
  x0, y0, x1, y1 = place(c, w, h).tiles[True]
  return ("answer", x0 <= x < x1 and y0 <= y < y1)
