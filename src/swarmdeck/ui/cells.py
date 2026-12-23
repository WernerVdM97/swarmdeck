"""Cell engine for the dashboard: the picker's engine.js in Python, plus a grid.

Layouts build `Line`s (runs of text, fg, bg, flags, as in engine.js), a `Grid` holds one
`Cell` per terminal cell, `to_ansi` turns a grid into truecolour SGR text and `dump` /
`dump_lines` print the golden text format of picker-test/dump.js.

Colours are palette names (None = terminal default), resolved through `swarmdeck.palette`
only when rendering. Flags are letters on a run (b bold, d dim, i italic, u underline,
k blink, r reverse, s strikethrough) and a bitmask on a cell.

A link is a web address on part of a Line and on the cells it covers. `to_ansi` prints it as an
OSC 8 hyperlink and the app opens the one on the cell that was clicked.

Widths are terminal cells (`glyphs.cell_width`): East Asian W/F 2, marks 0, rest 1.
"""
import math
import re
import unicodedata
from collections import namedtuple

from swarmdeck import links, palette
from swarmdeck.ui.glyphs import cell_width

BOLD, DIM, ITALIC, UNDERLINE, BLINK, REVERSE, STRIKE = 1, 2, 4, 8, 16, 32, 64
# letter, bit, SGR on, SGR off (22 clears bold and dim together)
_FLAGS = (
  ("b", BOLD, "1", "22"), ("d", DIM, "2", "22"), ("i", ITALIC, "3", "23"),
  ("u", UNDERLINE, "4", "24"), ("k", BLINK, "5", "25"), ("r", REVERSE, "7", "27"),
  ("s", STRIKE, "9", "29"),
)
CONT = ""  # char of the second cell of a wide glyph
ELLIPSIS = "\u2026"
_DEFAULT_FG, _DEFAULT_BG = "39", "49"

Cell = namedtuple("Cell", "ch fg bg fl link", defaults=(None,))


def flags_of(flags):
  """Bitmask for a flag letters string (unknown letters ignored) or an int."""
  if isinstance(flags, int):
    return flags
  return sum(bit for letter, bit, _, _ in _FLAGS if letter in (flags or ""))


def width(s):
  return 0 if s is None else cell_width(str(s))


def _take(s, n):
  """Longest prefix of s within n cells, and its width (marks stay with their base)."""
  out, w = [], 0
  for ch in s:
    cw = cell_width(ch)
    if w + cw > n:
      break
    out.append(ch)
    w += cw
  return "".join(out), w


def fit(s, n, align="l"):
  """Cut (with an ellipsis) or pad to exactly n cells. align: l, r or c."""
  s = "" if s is None else str(s)
  if cell_width(s) > n:
    s = _take(s, n - 1)[0] + ELLIPSIS if n > 0 else ""
  gap = max(0, n - cell_width(s))
  if align == "r":
    return " " * gap + s
  if align == "c":
    return " " * (gap >> 1) + s + " " * (gap - (gap >> 1))
  return s + " " * gap


class Line:
  """Runs of (text, fg, bg, flags) with a running width; `bg` fills runs that have none.
  links: (first cell, cell after the last, url), in order."""

  def __init__(self, bg=None):
    self.r = []
    self.links = []
    self.w = 0
    self.bg = bg or None

  def copy(self):
    n = Line(self.bg)
    n.r = list(self.r)
    n.links = list(self.links)
    n.w = self.w
    return n

  def add(self, t, fg=None, bg=None, f="", link=None):
    if t is None or t == "":
      return self
    t = str(t)
    self.r.append((t, fg or None, bg or None, f or ""))
    w = cell_width(t)
    if links.safe(link):
      self.links.append((self.w, self.w + w, link))
    self.w += w
    return self

  def sp(self, n, bg=None):
    return self.add(" " * n, None, bg) if n > 0 else self

  def to(self, col, bg=None):
    return self.sp(col - self.w, bg)

  def right(self, other, col, bg=None):
    """Right-align `other` so it ends at col."""
    self.to(col - other.w, bg)
    return self.cat(other)

  def cat(self, other):
    for t, fg, bg, f in other.r:
      self.r.append((t, fg, bg or other.bg, f))
    self.links += [(self.w + a, self.w + b, url) for a, b, url in other.links]
    self.w += other.w
    return self

  def cut(self, n):
    n = max(0, n)
    if self.w <= n:
      return self
    out, w = [], 0
    for run in self.r:
      rw = cell_width(run[0])
      if w + rw <= n:
        out.append(run)
        w += rw
        continue
      s, sw = _take(run[0], n - w)
      if n > w:
        out.append((s + " " * (n - w - sw), run[1], run[2], run[3]))  # a wide glyph on the edge
      w = n
      break
    self.r, self.w = out, w
    self.links = [(a, min(b, n), url) for a, b, url in self.links if a < n]
    return self


def L(bg=None):
  return Line(bg)


# helpers the layouts use

def _round(x):
  return math.floor(x + 0.5)  # JS Math.round: halves go up


def _clamp(v, lo, hi):
  return max(lo, min(hi, v))


def _num(v):
  """v if it is a finite number, else 0 (None, NaN and infinities never raise)."""
  try:
    return v if math.isfinite(v) else 0
  except (TypeError, ValueError, OverflowError):
    return 0


_BAD_CATEGORIES = ("Cc", "Cs", "Zl", "Zp")


def _safe(ch):
  """A space for what must never reach the terminal: controls, surrogates, line and
  paragraph separators and bidi controls."""
  if unicodedata.category(ch) in _BAD_CATEGORIES or "\u202a" <= ch <= "\u202e" or "\u2066" <= ch <= "\u2069":
    return " "
  return ch


def frame(t, frames, ms):
  return frames[int(_num(t) // ms) % len(frames)]


def bar(frac, cells, on, off):
  n = _round(_clamp(_num(frac), 0, 1) * cells)
  return on * n + off * (cells - n)


_EIGHTHS = ("", "\u258f", "\u258e", "\u258d", "\u258c", "\u258b", "\u258a", "\u2589")


def smooth(frac, cells):
  """Eighth-block bar as (filled, partial, empty) strings."""
  e = _round(_clamp(_num(frac), 0, 1) * cells * 8)
  full, part = e // 8, e % 8
  p = _EIGHTHS[part] if part else ""
  return "\u2588" * full, p, " " * (cells - full - (1 if p else 0))


_SPARK = "\u2581\u2582\u2583\u2584\u2585\u2586\u2587\u2588"


def spark(vals, chars=_SPARK):
  if not vals:
    return ""
  vals = [_num(v) for v in vals]
  mx = max(vals) or 1
  top = len(chars) - 1
  return "".join(chars[_clamp(_round(v / mx * top), 0, top)] for v in vals)


def braille(vals):
  """Two samples per cell, four levels each."""
  if not vals:
    return ""
  vals = [_num(v) for v in vals]
  mx = max(vals) or 1
  left, right = (0, 0x40, 0x44, 0x46, 0x47), (0, 0x80, 0xA0, 0xB0, 0xB8)
  lv = lambda v: _clamp(_round(v / mx * 4), 0, 4)
  out = []
  for i in range(0, len(vals), 2):
    r = vals[i + 1] if i + 1 < len(vals) else 0
    out.append(chr(0x2800 + left[lv(vals[i])] + right[lv(r)]))
  return "".join(out)


def ramp(p, kind="lim"):
  """Gauge colour name for a percentage; one ramp, thresholds per gauge."""
  p = _num(p)
  th = (97, 92, 85, 75, 60) if kind == "ctx" else (95, 85, 70, 50, 25)
  for t, name in zip(th, ("red", "rose", "orange", "yellow", "green")):
    if p >= t:
      return name
  return "teal"


class Grid:
  """w x h cells. A wide glyph is a leader cell plus a CONT cell with the same style;
  a zero-width mark is appended to the previous cell's char."""

  def __init__(self, w, h, bg=None):
    self.w, self.h = max(0, int(w)), max(0, int(h))
    blank = Cell(" ", None, bg, 0)
    self._rows = [[blank] * self.w for _ in range(self.h)]

  @classmethod
  def from_lines(cls, lines, cols, rows, bg=None):
    """Like toHtml: each Line cut and padded to cols; missing rows blank."""
    g = cls(cols, rows, bg)
    for y in range(rows):
      g.put_line(0, y, lines[y] if y < len(lines) else Line(), cols)
    return g

  def copy(self):
    g = Grid(0, 0)
    g.w, g.h = self.w, self.h
    g._rows = [list(r) for r in self._rows]
    return g

  def __eq__(self, other):
    return isinstance(other, Grid) and (self.w, self.h, self._rows) == (other.w, other.h, other._rows)

  __hash__ = None

  def row(self, y):
    return self._rows[y]

  def unlink(self):
    """Drop the hyperlinks and keep the text."""
    self._rows = [[c._replace(link=None) if c.link else c for c in r] for r in self._rows]

  def rows(self):
    return ["".join(c.ch for c in r) for r in self._rows]

  def cell(self, x, y):
    return self._rows[y][x] if 0 <= x < self.w and 0 <= y < self.h else None

  @staticmethod
  def _unpair(row, i):
    """About to overwrite row[i]: blank the other half of a wide glyph it belongs to."""
    if row[i].ch == CONT:
      if i > 0:
        row[i - 1] = Cell(" ", None, row[i - 1].bg, 0)
    elif i + 1 < len(row) and row[i + 1].ch == CONT:
      row[i + 1] = Cell(" ", None, row[i + 1].bg, 0)

  def _set(self, row, i, ch, fg, bg, fl):
    self._unpair(row, i)
    row[i] = Cell(ch, fg, row[i].bg if bg is None else bg, fl)

  def put(self, x, y, text, fg=None, bg=None, flags=""):
    """Write text at x,y, clipped to the grid; returns the x after it, clipped or not.

    bg None keeps the background already there. Control characters, lone surrogates,
    line and paragraph separators and bidi controls become spaces.
    """
    return self._put(x, y, text, fg, bg, flags_of(flags), None)[0]

  def _put(self, x, y, text, fg, bg, fl, last):
    """put() for flag bits; `last` is the leader index a leading mark attaches to.
    Returns (x after, leader index of the last char while it is on the grid)."""
    row = self._rows[y] if 0 <= y < self.h else None
    text = str(text)
    if text and text.isascii() and text.isprintable():
      # one cell per char and nothing to sanitise: the bulk of every frame. Only the run's
      # edges can split a wide glyph
      end = x + len(text)
      a, b = max(x, 0), min(end, self.w)
      if row is None or a >= b:
        return end, None
      if row[a].ch == CONT and a > 0:
        row[a - 1] = Cell(" ", None, row[a - 1].bg, 0)
      if b < self.w and row[b].ch == CONT:
        row[b] = Cell(" ", None, row[b].bg, 0)
      for i in range(a, b):
        row[i] = Cell(text[i - x], fg, row[i].bg if bg is None else bg, fl)
      return end, (end - 1 if end <= self.w else None)
    for ch in text:
      ch = _safe(ch)
      cw = cell_width(ch)
      if cw == 0:
        if last is not None:
          c = row[last]
          row[last] = c._replace(ch=c.ch + ch)
        continue
      last = None
      if row is not None:
        if cw == 1 and 0 <= x < self.w:
          self._set(row, x, ch, fg, bg, fl)
          last = x
        elif cw == 2 and 0 <= x and x + 1 < self.w:
          self._unpair(row, x)
          self._unpair(row, x + 1)
          b = row[x].bg if bg is None else bg
          row[x] = Cell(ch, fg, b, fl)
          row[x + 1] = Cell(CONT, fg, b, fl)
          last = x
        elif cw == 2:  # a wide glyph cut by an edge: the half that shows is a space
          for i in (x, x + 1):
            if 0 <= i < self.w:
              self._set(row, i, " ", fg, bg, fl)
      x += cw
    return x, last

  def fill(self, x, y, w, h, bg=None, ch=" ", fg=None, flags=""):
    ch = _safe(ch)
    if cell_width(ch) != 1:
      raise ValueError("fill needs a one-cell character")
    fl = flags_of(flags)
    for yy in range(max(0, y), min(self.h, y + h)):
      for xx in range(max(0, x), min(self.w, x + w)):
        self._set(self._rows[yy], xx, ch, fg, bg, fl)

  def put_line(self, x, y, line, w=None):
    """Draw a Line cut and padded to w cells (default: to the grid edge); returns the end x."""
    n = self.w - x if w is None else w
    if n <= 0:
      return x
    ln = line.copy().cut(n).to(n)
    cx, last = x, None
    for t, fg, bg, f in ln.r:
      cx, last = self._put(cx, y, t, fg, bg or ln.bg, flags_of(f), last)
    if ln.links and 0 <= y < self.h:
      row = self._rows[y]
      for a, b, url in ln.links:
        for i in range(max(0, x + a), min(self.w, x + b)):
          row[i] = row[i]._replace(link=url)
    return cx


_HEX6 = re.compile(r"#([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9a-fA-F]{2})$")


def _hex_rgb(name):
  m = _HEX6.fullmatch(name) if isinstance(name, str) else None
  return tuple(int(g, 16) for g in m.groups()) if m else None


class _Resolver:
  """Palette name -> SGR parameter, cached for one render; unknown names are default."""

  def __init__(self):
    self._c = {}

  def _one(self, name, base, default):
    key = (name, base)
    if key not in self._c:
      c = _hex_rgb(name) or (palette.rgb(name) if name else palette.unset("fg" if base == 38 else "bg"))
      self._c[key] = default if c is None else "%d;2;%d;%d;%d" % ((base,) + c)
    return self._c[key]

  def key(self, cell):
    return (cell.ch, self._one(cell.fg, 38, _DEFAULT_FG), self._one(cell.bg, 48, _DEFAULT_BG), cell.fl,
            cell.link)


def _sgr(cur_fl, fl, cur_fg, fg, cur_bg, bg):
  params = []
  gone = cur_fl & ~fl
  eff = cur_fl
  for _, bit, _, off in _FLAGS:
    if gone & bit and off not in params:
      params.append(off)
  if gone & (BOLD | DIM):
    eff &= ~(BOLD | DIM)
  eff &= ~gone
  for _, bit, on, _ in _FLAGS:
    if fl & bit and not eff & bit:
      params.append(on)
  if fg != cur_fg:
    params.append(fg)
  if bg != cur_bg:
    params.append(bg)
  return "\x1b[" + ";".join(params) + "m" if params else ""


def _osc8(url):
  return "\x1b]8;;%s\x1b\\" % (url or "")


def to_ansi(grid, prev=None):
  """Truecolour text that paints grid: every row, or only the cells that differ from prev.

  Each run is placed with an absolute cursor move and styled with the smallest SGR change;
  the output always ends in the default style and outside any link. A prev of another size
  clears the screen first. prev must be what the terminal shows: pass None after a theme change
  or any other redraw of the screen.
  """
  clear = prev is not None and (prev.w, prev.h) != (grid.w, grid.h)
  if clear:
    prev = None
  res = _Resolver()
  out = ["\x1b[0m"] if prev is None else []
  if clear:
    out.insert(0, "\x1b[2J")
  fg, bg, fl, link = _DEFAULT_FG, _DEFAULT_BG, 0, None
  cx = cy = None
  for y in range(grid.h):
    row = grid.row(y)
    if prev is not None and row == prev.row(y):
      continue
    keys = [res.key(c) for c in row]
    if prev is None:
      changed = [True] * grid.w
    else:
      pk = [res.key(c) for c in prev.row(y)]
      changed = [a != b for a, b in zip(keys, pk)]
      for x in range(grid.w):  # the two cells of a wide glyph repaint together
        if changed[x]:
          if row[x].ch == CONT and x > 0:
            changed[x - 1] = True
          if x + 1 < grid.w and row[x + 1].ch == CONT:
            changed[x + 1] = True
    for x in range(grid.w):
      if not changed[x] or row[x].ch == CONT:
        continue
      ch, nfg, nbg, nfl, nlink = keys[x]
      if (cx, cy) != (x, y):
        out.append("\x1b[%d;%dH" % (y + 1, x + 1))
      out.append(_sgr(fl, nfl, fg, nfg, bg, nbg))
      if nlink != link:
        out.append(_osc8(nlink))
      fg, bg, fl, link = nfg, nbg, nfl, nlink
      out.append(ch)
      cx, cy = x + (2 if x + 1 < grid.w and row[x + 1].ch == CONT else 1), y
  if link:
    out.append(_osc8(None))
  if (fg, bg, fl) != (_DEFAULT_FG, _DEFAULT_BG, 0):
    out.append("\x1b[0m")
  return "".join(out)


def _dump_row(text, cols):
  w = cell_width(text)
  return ("!" if w > cols else " ") + str(w).rjust(3) + "|" + text + "|\n"


def dump(grid):
  """Golden text of a grid: one `<flag><width>|text|` row per line, as dump.js prints."""
  return "".join(_dump_row(t, grid.w) for t in grid.rows())


def dump_lines(lines, cols, rows):
  """dump.js's show(): the first `rows` Lines, `!` where one is wider than cols, then a cut note."""
  out = [_dump_row("".join(r[0] for r in l.r), cols) for l in lines[:rows]]
  if len(lines) > rows:
    out.append("  ... %d rows cut\n" % (len(lines) - rows))
  return "".join(out)
