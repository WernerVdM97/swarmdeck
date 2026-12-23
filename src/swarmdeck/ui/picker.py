"""The face picker: `swd faces`, and `f` or a click on the faces chip in the dashboard.

Two views. The cards: every repo and folder agents run in, the newest first, then the repos where
none has run yet. One opened card: every glyph set at once (the letters on the plain tier), with
the dashboard row and the tmux tab as they would look. A pick only shows until it is saved.

Pure like layout.py: a `Model` holds what there is to show, `State` what the user is doing,
`draw` gives the screen and where a click lands, `reduce` the next State and an action. `Picker`
does the actions and `loop` runs it on a terminal that is already set up, the dashboard's or
`run`'s own. A click becomes the key or the card it stands for, so the mouse has no code of its own.
"""
import contextlib
import math
import os
import re
import sys
import time
from collections import namedtuple

from swarmdeck import emit, facelist, faces, palette, render_tmux, state, store, tabname
from swarmdeck.ui import cells, confirm, glyphs, layout
from swarmdeck.ui.cells import Grid, L, width
from swarmdeck.ui.confirm import Confirm
from swarmdeck.ui.lifecycle import Later
from swarmdeck.ui.term import Terminal

POLL_S = 1.0     # seconds between two looks for a new agent or a face saved elsewhere
AGES_S = 30.0    # and between two repaints for the ages
HURRY_S = 0.05   # how long the first screen waits for the repos where no agent has run
MIN_W, MIN_H = 30, 8
TALL, SHORT = 6, 4  # rows of a card
HEAD = " %sfaces "
HIDDEN_KEY = "."
TAKE_OUT = "take out"
# the actions that write; the others only ask or tell
SAVES = ("save", "set", "deal_now", "undo_now", "hide", "group_now", "ungroup")

# sel: the ref of the card the cursor is on; open: its glyphs show; focus: "species" or "greek",
# what the arrows change there; pick: the faces the user has gone to and not saved; page: the first
# folder of the group that shows; top: the first row of cards on the screen; hidden: hidden folders
# are listed; confirm: the question that waits for an answer
State = namedtuple("State", "sel open focus pick page top hidden confirm",
                   defaults=(None, False, "species", None, 0, 0, False, None))
# face: {"species", "greek"}, or what there is of it; dim: hidden, or never used
Card = namedtuple("Card", "ref entry face dim hidden")
# cols x rows: how many cards show; cw, ch, gap: a card's cells and the blank row below it; w: the
# width of the screen
Geo = namedtuple("Geo", "cols rows cw ch gap top strip w")


def tilde(path):
  home = os.path.realpath(os.path.expanduser("~"))
  return "~" + path[len(home):] if (path + "/").startswith(home.rstrip("/") + "/") else path


def _age(s):
  return "%dd" % (s // 86400) if s >= 86400 else layout.fmt_age(s)


def names_of(names):
  """Who else has a face: "cellar", or "cellar +2"."""
  return names[0] + (" +%d" % (len(names) - 1) if len(names) > 1 else "")


# ---------- what there is to show ----------

class Model(object):
  def __init__(self, entries, book, tier, now, hidden=False):
    self.book, self.tier, self.now = book, tier, now
    self.nerd = tier == glyphs.NERD
    self.key = "species" if self.nerd else "greek"  # the face this screen shows
    ran = [e for e in entries if e.ran]
    grouped = [e for e in ran if e.ref[0] == "dir" and book.grouped(e.ref[1])]
    ran = [e for e in ran if e not in grouped]
    self.grouped = grouped
    self.away = [e for e in ran if e.ref[0] == "dir" and e.ref[1] in book.hidden]
    self.cards = [self._card(e) for e in ran if e not in self.away]
    if book.others:
      last = max(grouped, key=lambda e: e.last or 0, default=None)
      self.cards.append(self._card(facelist.Entry(
        faces.OTHER, "other", None, len(grouped), last and last.last, last and last.agent,
        next((e.rec for e in grouped if e.rec), None), None, True)))
    if hidden:
      self.cards += [self._card(e, True) for e in self.away]
    self.cards += [self._card(e) for e in entries if not e.ran]
    self.refs = [c.ref for c in self.cards]
    self._holders = {key: {} for key in faces.KEYS}
    held = {ref: (self._name(ref), face) for ref, face in book.saved.items()
            if ref[0] != "dir" or not book.grouped(ref[1])}
    held.update((c.ref, (c.entry.name, c.face)) for c in self.cards)
    for ref, (name, face) in sorted(held.items(), key=lambda kv: (kv[1][0].lower(), kv[0])):
      for key, v in face.items():
        self._holders[key].setdefault(v, []).append((ref, name))

  @staticmethod
  def _name(ref):
    return ref[1] if ref[0] == "repo" else "other" if ref == faces.OTHER else facelist.name_of(ref[1])

  def _card(self, e, hidden=False):
    return Card(e.ref, e, self.book.has(e.ref, e.pin), hidden or not e.ran, hidden)

  def card(self, ref):
    return next((c for c in self.cards if c.ref == ref), None)

  def also(self, ref, key, value):
    """The names of whatever else has this face."""
    return [name for r, name in self._holders[key].get(value, ()) if r != ref]

  def auto(self, card, key):
    return self.book.auto(card.ref, key, card.entry.name)

  def rows(self, focus):
    """The faces to choose from, as rows of names."""
    return [[n for n, _ in members] for _, members in glyphs.SETS] if focus == "species" else [list(glyphs.GREEK)]

  def drawn(self, face):
    return faces.drawn(face, self.tier)

  def deals(self):
    """[(ref, face)] that a new deal starts with: what is listed and has a face."""
    return [(c.ref, c.face) for c in self.cards if self.key in c.face and not c.hidden]


def normalize(st, model, old=()):
  """st with a cursor on a card that exists, and nothing open that has gone. old: the refs before a
  change; whatever took the place of a card that has gone gets its cursor."""
  if st.sel not in model.refs:
    at = min(old.index(st.sel) if st.sel in old else 0, len(model.refs) - 1)
    st = st._replace(sel=model.refs[at] if model.refs else None, open=False, pick=None)
  if not model.nerd:  # what cannot show here cannot be saved here
    st = st._replace(focus="greek", pick=st.pick and {k: v for k, v in st.pick.items() if k == "greek"})
  return st


def opened(st, model, ref):
  return st if model.card(ref) is None else st._replace(sel=ref, open=True, pick={}, page=0, focus=model.key)


def shown(model, card, st):
  """The faces of the opened card as they show: the pick, else what it has now, else a free one."""
  return {key: st.pick.get(key) or card.face.get(key) or model.auto(card, key) for key in faces.KEYS}


def changes(model, card, st):
  """What saving writes: what the user changed, and the glyph on offer when the card has none yet."""
  new = {key: v for key, v in st.pick.items() if v != card.face.get(key)}
  if model.key not in card.face:
    new.setdefault(model.key, shown(model, card, st)[model.key])
  return new


# ---------- input ----------

def _set_step(model, step):
  names = [name for name, _ in glyphs.SETS]
  return "set", names[(names.index(model.book.set) + step) % len(names)]


def _parent(card):
  """The folder around a folder card, when that is one to offer: not the root or what holds the home
  folder."""
  up = os.path.dirname(card.ref[1])
  above = os.path.dirname(os.path.realpath(os.path.expanduser("~")))
  return None if up in ("/", card.ref[1]) or (above + "/").startswith(up + "/") else up


def _folder_key(card, k):
  """The action of a key that works on a folder outside git, in both views."""
  if card is None or k not in ("x", "o", "O"):
    return None
  if card.ref[0] != "dir":
    return "note", "only a folder outside git can be hidden or grouped"
  if k == "x":
    return "hide", card.ref[1], not card.hidden
  path = card.ref[1] if k == "o" else _parent(card)
  return ("group", path) if path else None


def _on_cards(st, model, k, geo):
  refs, card = model.refs, model.card(st.sel)
  at = refs.index(st.sel) if card else 0
  go = {"left": at - 1, "h": at - 1, "right": at + 1, "l": at + 1, "home": 0, "g": 0, "end": len(refs), "G": len(refs),
        "pgdn": at + geo.cols * geo.rows, "pgup": at - geo.cols * geo.rows}
  if k in ("up", "k"):
    go[k] = at - geo.cols if at >= geo.cols else at
  elif k in ("down", "j"):
    lower = at // geo.cols < (len(refs) - 1) // geo.cols
    go[k] = at + geo.cols if lower else at
  if k in go:
    return (st._replace(sel=refs[max(0, min(len(refs) - 1, go[k]))]) if refs else st), None
  if k in ("enter", "space"):
    return opened(st, model, st.sel), None
  if k in ("esc", "q"):
    return st, ("quit",)
  if k in ("tab", "btab") and model.nerd:
    return st, _set_step(model, 1 if k == "tab" else -1)
  if k in ("D", "d"):
    return st, ("deal",)
  if k == "u" and model.book.undo:
    return st, ("undo",)
  if k == HIDDEN_KEY:
    return st._replace(hidden=not st.hidden), None
  return st, _folder_key(card, k)


def _on_faces(st, model, k, w):
  card = model.card(st.sel)
  rows, at = model.rows(st.focus), shown(model, card, st)[st.focus]
  r, c = next((i, row.index(at)) for i, row in enumerate(rows) if at in row)
  go = {"left": (r, c - 1), "h": (r, c - 1), "right": (r, c + 1), "l": (r, c + 1), "up": (r - 1, c), "k": (r - 1, c),
        "down": (r + 1, c), "j": (r + 1, c), "home": (r, 0), "end": (r, 99)}
  if k in go:
    r = max(0, min(len(rows) - 1, go[k][0]))
    return _picked(st, st.focus, rows[r][max(0, min(len(rows[r]) - 1, go[k][1]))]), None
  if k == "enter":
    new = changes(model, card, st)
    return st._replace(open=False, pick=None), ("save", card.ref, new) if new else None
  if k in ("esc", "q", "backspace"):
    return st._replace(open=False, pick=None), None
  if k in ("tab", "btab") and model.nerd:
    return st._replace(focus="greek" if st.focus == "species" else "species"), None
  if k == "0":
    return _picked(st, st.focus, model.auto(card, st.focus)), None
  if card.ref == faces.OTHER:
    start, tiles, more = _members(model, st, w)
    if k == "m" and more:
      return st._replace(page=(start + len(tiles)) % len(model.book.others)), None
    if k.isdigit() and 0 < int(k) <= len(tiles):
      return st, ("ungroup", tiles[int(k) - 1][0])
  return st, _folder_key(card, k)


def _picked(st, key, value):
  return st._replace(focus=key, pick=dict(st.pick, **{key: value}))


def reduce(st, model, ev, geo):
  """(new State, action) for an event: ("key", name), ("wheel", dy), ("card", ref), ("pick", key,
  face), ("set", name), ("resize",), and ("answer", yes) from a click on a question. Actions: None,
  or a tuple that starts with the name of a Picker method, "quit" or "redraw"."""
  if st.confirm is not None:
    return st._replace(confirm=None), st.confirm.action if confirm.answer(ev) else None
  kind = ev[0]
  if ev == ("key", "ctrl-c"):
    return st, ("quit",)
  if ev == ("key", "ctrl-l"):
    return st, ("redraw",)
  if kind == "set":
    return st, ev
  if kind == "card":
    return opened(st, model, ev[1]), None
  if kind == "pick" and st.open:
    return _picked(st, ev[1], ev[2]), None
  if kind == "wheel":
    kind, ev = "key", ("key", "down" if ev[1] > 0 else "up")
  if kind != "key":
    return st, None
  return _on_faces(st, model, ev[1], geo.w) if st.open else _on_cards(st, model, ev[1], geo)


# ---------- drawing ----------

class Canvas(object):
  """A Grid that remembers where its buttons are: `hits` holds (x0, y0, x1, y1, event)."""

  def __init__(self, w, h):
    self.w, self.h, self.g, self.hits = w, h, Grid(w, h), []

  def text(self, x, y, s, fg=None, bg=None, fl="", ev=None):
    end = self.g.put(x, y, s, fg, bg, fl)
    if ev:
      self.hits.append((x, y, end, y + 1, ev))
    return end

  def tile(self, x, y, s, fg="fg", bg="surface_1", fl="", ev=None, w=None, h=1):
    """A block with s in its middle; the x after it."""
    w = width(s) + 2 if w is None else w
    self.g.fill(x, y, w, h, bg)
    self.g.put(x + (w - width(s)) // 2, y + (h - 1) // 2, s, fg, bg, fl)
    if ev:
      self.hits.append((x, y, x + w, y + h, ev))
    return x + w

  def line(self, x, y, line, w=None):
    self.g.put_line(x, y, line, min(line.w if w is None else w, self.w - x))

  def hit(self, x, y):
    return next((ev for x0, y0, x1, y1, ev in reversed(self.hits) if x0 <= x < x1 and y0 <= y < y1), None)


_STYLE = re.compile(r"#\[([^\]]*)\]|#([#,}])")
_ATTR = {"bold": ("b", True), "nobold": ("b", False), "italics": ("i", True), "noitalics": ("i", False)}


def styled(text):
  """A Line for text with tmux's #[...] styles, so that a tab here is the string the real one is."""
  line, fg, bg, fl, at = L(), None, None, set(), 0
  for m in list(_STYLE.finditer(text)) + [None]:
    line.add(text[at:m.start() if m else len(text)], fg, bg, "".join(sorted(fl)))
    if m is None:
      return line
    at = m.end()
    if m.group(2):
      line.add(m.group(2), fg, bg, "".join(sorted(fl)))
    for word in (m.group(1) or "").split(","):
      if word.startswith("fg="):
        fg = word[3:]
      elif word.startswith("bg="):
        bg = word[3:]
      elif word == "default":
        fg, bg, fl = None, None, set()
      elif word in _ATTR:
        (fl.add if _ATTR[word][1] else fl.discard)(_ATTR[word][0])


def colour(card):
  """The palette name of the card's agent, or None when no agent is known."""
  return render_tmux.session_colour(card.entry.agent) if card.entry.agent else None


def tab(model, card, face, current, st=None):
  """The card's tmux tab, drawn by what draws the real ones. st: the state, else its agent's."""
  rec = card.entry.rec or {}
  st = st or rec.get("state") or "idle"
  glyph, col = render_tmux._state_glyph(rec, st, model.tier)
  return styled(render_tmux._tab(model.drawn(face), colour(card) or "fg_mute", glyph, col, st,
                                 render_tmux.esc(card.entry.name), "", model.tier, current))


def _strip(c, model, st, y):
  """The status line as it would look with the cursor's card as the current tab."""
  c.line(0, y, styled(palette.tmux_bg("bg_sunk") + " " * c.w))  # tmux has the system's theme
  first = model.card(st.sel)
  x = 1
  for card in [first] + [d for d in model.cards if d is not first]:
    if card is None or model.key not in card.face or card.dim:
      continue
    line = tab(model, card, card.face, card is first)
    if x + line.w > c.w:
      break
    c.line(x, y, line)
    c.hits.append((x, y, x + line.w, y + 1, ("card", card.ref)))
    x += line.w + 1


def _hints(c, pairs, keep=-1):
  """Keys and what they do at the bottom, each of them a button. pairs: (rank, event key or None,
  label, word); the highest ranks go first when they do not all fit. Those up to `keep` lose
  their words first: they have no other button."""
  pairs, y, x = [p for p in pairs if p], c.h - 1, 1
  size = lambda ps: sum(width(p[2]) + (width(p[3]) + 1 if p[3] else 0) + 2 for p in ps) - 2
  while pairs and x + size(pairs) > c.w:
    top = max(pairs, key=lambda p: p[0])
    if top[0] <= keep and top[3]:
      pairs = [p[:3] + ("",) for p in pairs]
    else:
      pairs.remove(top)
  for _, key, label, word in pairs:
    end = c.text(x, y, label, "fg", None, "b")
    if word:
      end = c.text(end + 1, y, word, "fg_mute")
    if key:
      c.hits.append((x, y, end, y + 1, ("key", key)))
    x = end + 2


def _chip(c, model, ev=None):
  return c.text(0, 0, HEAD % glyphs.glyph_sp("faces", model.tier), "on_accent", "accent", "b", ev)


def _sets(c, model, y, right):
  """The sets as tabs, the one for new repos lit; only that one where they do not all fit, and a click
  goes to the next. right: at the end of the row."""
  names = [name for name, _ in glyphs.SETS]
  if sum(len(name) + 3 for name in names) > c.w:
    names = [model.book.set]
  size = sum(len(name) + 3 for name in names) - 1
  label = next((t for t in ("new repos ", "new ", "") if len(t) + size + 1 <= c.w), "")
  x = c.text(c.w - size - len(label) if right else 1, y, label, "fg_mute")
  for name in names:
    on = name == model.book.set
    x = c.text(x, y, " %s " % name, "on_accent" if on else "fg_mute", "accent" if on else None, "b" if on else "",
               ("set", name) if len(names) > 1 else ("key", "tab")) + 1


def geometry(model, w, h):
  """How the cards fill a w x h screen. Wide (layout.WIDE_CLI): tall cards, three across or more.
  Compact: short ones, two across."""
  wide = w >= layout.WIDE_CLI
  strip = h >= (20 if wide else 23)
  if wide:
    cols, top = w // 25, 4 if strip else 2
  else:
    cols, top = 2 if w >= 44 else 1, (2 if model.nerd else 1) + (3 if strip else 1 if h >= 14 else 0)
  ch, across = (TALL, 2) if wide else (SHORT, 1)
  room = h - top - 1
  lines = int(math.ceil(len(model.cards) / float(cols)))
  gap = 1 if wide and lines * (ch + 1) - 1 <= room else 0
  return Geo(cols, max(1, (room + gap) // (ch + gap)), (w - 2 - (cols - 1) * across) // cols, ch, gap, top, strip, w)


def _mark(model, card, room):
  """Where else a card's face is in use. Loud only while there is a free one to go to."""
  names = model.also(card.ref, model.key, card.face[model.key]) if model.key in card.face else []
  if not names:
    return None
  text = next((t for t in ("also on " + names_of(names), "also " + names_of(names)) if width(t) <= room), None)
  if text is None:
    more = names_of(names)[len(names[0]):]
    left = room - width(more)
    text = cells.fit("also " + names[0], left).rstrip() + more if left > 9 else "shared"
  return text, "warn" if model.book.free(model.key) else "fg_mute"


def _draw_card(c, model, card, x, y, geo, on):
  w, e = geo.cw, card.entry
  tl, bar, tr, side, bl, br = confirm.FRAME if on else "\u250c\u2500\u2510\u2502\u2514\u2518"
  edge = "accent" if on else "surface_1" if card.dim else "surface_2"
  c.text(x, y, tl + bar * (w - 2) + tr, edge)
  for i in range(1, geo.ch - 1):
    c.text(x, y + i, side, edge)
    c.text(x + w - 1, y + i, side, edge)
  c.text(x, y + geo.ch - 1, bl + bar * (w - 2) + br, edge)
  has = model.key in card.face
  face = " %s " % (model.drawn(card.face) if has else "?")
  fg, bg = ("on_accent", colour(card) or "fg_mute") if has else ("fg", "surface_3")
  if card.dim:
    fg, bg = "fg_faint", "surface_1"
  name = ("fg", "b") if on else ("fg_faint" if card.dim else "fg_dim", "")
  mark = ("hidden", "fg_faint") if card.hidden else _mark(model, card, w - 4 if geo.ch == TALL else w - 13)
  icon = glyphs.glyph_sp("dir", model.tier)
  if e.ref[0] == "dir":
    where = icon + tilde(os.path.dirname(e.ref[1]))
  else:
    where = "" if e.folders < 2 else icon + str(e.folders) if icon else "%d dirs" % e.folders
  age = _age(model.now - e.last) if e.last else ""
  foot = y + geo.ch - 2
  c.text(x + w - 2 - width(age), foot, age, "fg_mute")
  room = w - 5 - width(age)
  if geo.ch == TALL:
    c.text(x + (w - 3) // 2, y + 1, face, fg, bg, "b")
    c.text(x + 2, y + 2, cells.fit(e.name, w - 4, "c"), name[0], None, name[1])
    if mark:
      c.text(x + 2, y + 3, cells.fit(mark[0], w - 4, "c"), mark[1], None, "i")
    c.text(x + 2, foot, cells.fit(where, room), "fg_faint" if card.dim else "fg_mute")
  else:
    c.text(x + 2, y + 1, face, fg, bg, "b")
    c.text(x + 7, y + 1, cells.fit(e.name, w - 9), name[0], None, name[1])
    text, col, fl = (mark[0], mark[1], "i") if mark else (where, "fg_faint" if card.dim else "fg_mute", "")
    c.text(x + 7, foot, cells.fit(text, room - 5), col, None, fl)
  c.hits.append((x, y, x + w, y + geo.ch, ("card", card.ref)))


def _scrollbar(c, geo, top, lines):
  """A track at the right edge; a click beside the thumb turns a page."""
  if lines <= geo.rows:
    return
  x, y, h = c.w - 1, geo.top, geo.rows * (geo.ch + geo.gap) - geo.gap
  size = max(1, h * geo.rows // lines)
  at = y + (h - size) * top // (lines - geo.rows)
  for i in range(y, y + h):
    c.text(x, i, "\u2503" if at <= i < at + size else "\u2502", "fg_mute" if at <= i < at + size else "surface_2")
  c.hits.append((x, y, x + 1, at, ("key", "pgup")))
  c.hits.append((x, at + size, x + 1, y + h, ("key", "pgdn")))


def _draw_cards(c, model, st, geo):
  x = _chip(c, model)
  n = "%d face%s" % (len(model.deals()), "" if len(model.deals()) == 1 else "s")
  if c.w >= layout.WIDE_CLI:
    c.text(x + 2, 0, n, "fg_mute")
  else:
    c.text(c.w - width(n) - 1, 0, n, "fg_mute")
  if model.nerd:
    _sets(c, model, 0 if c.w >= layout.WIDE_CLI else 1, c.w >= layout.WIDE_CLI)
  if geo.strip:
    _strip(c, model, st, geo.top - 2)
  at = model.refs.index(st.sel) if st.sel in model.refs else 0
  lines = int(math.ceil(len(model.cards) / float(geo.cols)))
  top = max(at // geo.cols - geo.rows + 1, min(st.top, at // geo.cols, lines - geo.rows), 0)
  across = 2 if geo.ch == TALL else 1
  for i, card in enumerate(model.cards[top * geo.cols:(top + geo.rows) * geo.cols]):
    _draw_card(c, model, card, 1 + i % geo.cols * (geo.cw + across), geo.top + i // geo.cols * (geo.ch + geo.gap), geo,
               card.ref == st.sel)
  _scrollbar(c, geo, top, lines)
  if not model.cards:
    c.text(1, geo.top, "no agent has run here yet", "fg_faint", None, "i")
  wide, card = c.w >= layout.WIDE_CLI, model.card(st.sel)
  loose = card is not None and card.ref[0] == "dir"
  away = len(model.away)
  _hints(c, [
    (9, None, "\u2190\u2192\u2191\u2193", "card"),
    card and (7, "enter", "enter", "open"),
    model.nerd and (8, "tab", "tab", "set for new repos" if wide else "set"),
    model.deals() and (3, "D", "D", "deal to all" if wide else "deal"),
    loose and (6, "x", "x", "show" if card.hidden else "hide"),
    loose and not card.hidden and (6, "o", "o", "other group" if wide else "group"),
    away and (2, HIDDEN_KEY, HIDDEN_KEY, "fold hidden" if st.hidden else "%d hidden" % away),
    model.book.undo and (4, "u", "u", "undo deal" if wide else "undo"),
    (0, "esc", "esc", "leave")], keep=4)  # the others are on the cards, the tabs or in an opened card
  return st._replace(top=top)


# ---------- one card's faces ----------

def _face_tile(c, model, card, st, x, y, key, value, w, h=1):
  """One glyph or letter: lit when picked, on a lighter ground when it is what the card has, without
  a ground when something else has it. Of the two picks only the one the keys move is lit, and one
  that changes something."""
  text = dict(glyphs.SPECIES)[value] if key == "species" else value
  others = model.also(card.ref, key, value)
  if shown(model, card, st)[key] == value and (key == st.focus or key in changes(model, card, st)):
    fg, bg, fl = "on_accent", "warn" if _clash(model, card, st, key) else "accent", "b"
  elif card.face.get(key) == value:
    fg, bg, fl = "fg", "surface_3", "b"
  else:
    fg, bg, fl = ("fg_faint", None, "") if others else ("fg", "surface_1", "")
  if bg:
    c.g.fill(x, y, w, h, bg)
  c.g.put(x + (w - 1) // 2, y + (h - 1) // 2, text, fg, bg, fl)
  c.hits.append((x, y, x + w, y + h, ("pick", key, value)))


def _clash(model, card, st, key):
  """Whether saving gives the card a face that is in use, when it need not be: with none left free a
  repo that has none yet can only be dealt a repeat."""
  v = changes(model, card, st).get(key)
  return v is not None and bool(model.also(card.ref, key, v)) and (key in card.face or v != model.auto(card, key))


def _status(model, card, st, w):
  """The pick in words: free, what the card has now, or who else has it."""
  line, face, new = L(), shown(model, card, st), changes(model, card, st)
  for key in faces.KEYS:
    others = model.also(card.ref, key, face[key])
    if key != st.focus and not _clash(model, card, st, key):
      continue
    if line.w:
      line.sp(3)
    line.add(face[key], "fg", None, "b").sp(2)
    if others:
      line.add("also on " + ", ".join(others[:2]) + (" +%d" % (len(others) - 2) if len(others) > 2 else ""), "warn",
               None, "b" if key in new else "i")
    elif card.face.get(key) == face[key]:
      line.add("the one it has", "fg_mute")
    else:
      line.add("free", "ok")
  return layout._clip(line, w)


def _sample(model, card, st):
  """The record behind the preview row: that of the agent there, else a made-up one."""
  e = card.entry
  if e.rec:
    rec = {k: v for k, v in e.rec.items() if k not in ("home", "parent", "headless")}
    rec.setdefault("pane", "%0")
  else:
    rec = {"id": e.agent or e.name, "state": "running", "ts": model.now, "state_since": model.now - 720, "pane": "%0",
           "label": "An agent at work", "progress": "3/7"}
    rec.update({"repo": e.name, "branch": "main"} if e.ref[0] == "repo" else {"cwd": e.path or "/" + e.name})
  return dict(rec, face=shown(model, card, st))


def _row(model, card, st, w):
  rec = _sample(model, card, st)
  ctx = layout.Ctx([rec], tier=model.tier, now=model.now)
  return layout._item(ctx, ctx.order[0], w, True)


def _left(model, w):
  """Where the rows under the glyphs start."""
  return 14 if model.nerd and w >= layout.WIDE_CLI else 1


def _tail(text, w):
  """The end of a path, in at most w cells."""
  if width(text) <= w:
    return text
  while width(text) > w - 1:
    text = text[1:]
  return "\u2026" + text


def _members(model, st, w):
  """(start, [(folder, text)], more): the folders of the group that fit in a row of tiles from
  st.page on, nine at most, and whether that leaves any out."""
  paths = model.book.others
  room = w - _left(model, w) - (len(TAKE_OUT) + 1 if w >= 44 else 0) - 1

  def fit(start, room):
    out = []
    for path in paths[start:start + 9]:
      text = "(%d) %s" % (len(out) + 1, tilde(path))
      if out and width(text) + 2 > room:
        break
      out.append((path, "(%d) %s" % (len(out) + 1, _tail(tilde(path), room - 6))))
      room -= width(out[-1][1]) + 3
    return out

  if len(fit(0, room)) == len(paths) and width(tilde(paths[0])) <= room - 6:
    return 0, fit(0, room), False
  start = st.page if st.page < len(paths) else 0
  tiles = fit(start, room - len("(m)ore +99") - 3 if len(paths) > 1 else room)
  return start, tiles, len(tiles) < len(paths)


def _folder_tiles(c, model, card, st, y):
  """What can be done with a folder, or what the group holds."""
  x = _left(model, c.w)
  if card.ref == faces.OTHER:
    if c.w >= 44:
      x = c.text(x, y, TAKE_OUT, "fg_mute") + 1
    _, tiles, more = _members(model, st, c.w)
    for i, (_, text) in enumerate(tiles):
      x = c.tile(x, y, text, ev=("key", str(i + 1))) + 1
    if more:
      c.tile(x, y, "(m)ore +%d" % (len(model.book.others) - len(tiles)), ev=("key", "m"))
    return
  last = ("(x) show again" if card.hidden else "(x) hide", "x")
  if card.hidden:
    choices = [[last]]
  elif not _parent(card):
    choices = [[("(o)ther group", "o"), last], [("(o)ther", "o"), last]]
  else:
    up = tilde(_parent(card))
    room = c.w - x - len("(o)ther group") - len("(O) and all of ") - len(last[0]) - 8
    named = [("(o)ther group", "o"), ("(O) and all of " + cells.fit(up, room).rstrip(), "O"), last]
    choices = [named] if room > 5 else []
    choices += [[(o, "o"), (up, "O"), last] for o, up in (("(o)ther group", "(O) parent"), ("(o)ther", "(O) parent"),
                                                          ("(o)ther", "(O)"))]
  tiles = next((t for t in choices if x + sum(width(text) + 3 for text, _ in t) - 1 <= c.w), choices[-1])
  for text, k in tiles:
    x = c.tile(x, y, text, ev=("key", k)) + 1


def _draw_faces(c, model, st):
  """The opened card: rows of (rank, height, draw); the highest ranks go first on a low screen."""
  card = model.card(st.sel)
  w, h, e, face = c.w, c.h, card.entry, shown(model, card, st)
  wide = w >= layout.WIDE_CLI
  left = _left(model, w)
  x0 = 10 if model.nerd and not wide and w >= 54 else left
  label = lambda y, text, on=False: x0 > 1 and c.text(2 if wide else 1, y, text, "fg" if on else "fg_mute", None,
                                                      "b" if on else "")
  most = max(len(row) for row in model.rows("species"))
  step = next(s for s in (6, 4, 3, 2) if s == 2 or x0 + s * most <= w)
  size = {6: 5, 4: 3}.get(step, step)

  def head(y):
    x = _chip(c, model, ("key", "esc"))
    x = c.text(x + 2, y, cells.fit(e.name, max(8, w - x - 4)).rstrip(), "fg", None, "b")
    about = "the folders without a glyph of their own" if card.ref == faces.OTHER else tilde(e.path)
    about += "  %d folders" % e.folders if e.folders > 1 else ""
    if x + 4 < w:
      c.text(x + 2, y, cells.fit(about, w - x - 3).rstrip(), "fg_mute")

  def set_row(i):
    name, members = glyphs.SETS[i]
    def draw(y):
      label(y, name, st.focus == "species" and face["species"] in dict(members))
      for j, (n, _) in enumerate(members):
        _face_tile(c, model, card, st, x0 + j * step, y, "species", n, size)
    return draw

  def letters(y):
    label(y, "letter", st.focus == "greek")
    for j, ch in enumerate(glyphs.GREEK):
      _face_tile(c, model, card, st, x0 + j * step, y, "greek", ch, size)

  each = 5 if w < 44 else 10
  big = 3 if h >= 18 else 1

  def big_letters(y):
    cw = min(7, (w - 2) // each - 1)
    for j, ch in enumerate(glyphs.GREEK):
      _face_tile(c, model, card, st, 1 + j % each * (cw + 1), y + j // each * (big + 1), "greek", ch, cw, big)

  def dashboard(y):
    if x0 > 10:
      label(y, "dashboard")
    for i, line in enumerate(_row(model, card, st, min(62, w - left - 1))):
      c.line(left, y + i, line)

  def tabs(y):
    if x0 > 10:
      label(y, "tmux tab")
    x = left
    for current in (True, False):
      line = tab(model, card, face, current, _sample(model, card, st)["state"])
      c.line(x, y, line)
      x += line.w + 1

  tall = 3 if not model.nerd and h >= 21 else 1
  clash = any(_clash(model, card, st, key) for key in faces.KEYS)

  def buttons(y):
    x = c.tile(left, y, "(enter) save" + (" anyway" if clash else ""), "on_accent", "warn" if clash else "accent", "b",
               ("key", "enter"), h=tall)
    c.tile(x + 1, y, "(esc) cancel", fl="b", ev=("key", "esc"), h=tall)

  status = lambda y: c.line(x0, y, _status(model, card, st, w - x0 - 1))
  pad = lambda rank: (rank, 1, lambda y: None)
  loose = card.ref[0] != "repo"
  rows = [(3 if loose else 1, 1, head), pad(20)]
  if model.nerd:
    for i in range(len(glyphs.SETS)):
      rows += [(0, 1, set_row(i))] + ([pad(30)] if wide else [])
    rows += [(0 if "greek" in changes(model, card, st) else 5, 1, letters)]  # nothing is saved unseen
  else:
    rows += [(0, (big + 1) * (10 // each) - 1, big_letters)]
  rows += [pad(22), (2, 1, status), pad(21), (6, 2, dashboard), pad(23), (7, 1, tabs), pad(20), (0, tall, buttons)]
  if loose:
    rows += [pad(24), (1, 1, lambda y: _folder_tiles(c, model, card, st, y))]
  room = h - (2 if h >= 14 else 1)
  while sum(r[1] for r in rows) > room and len(rows) > 1:
    rows.remove(max(rows, key=lambda r: r[0]))
  y = 0
  for _, tall_, draw in rows:
    draw(y)
    y += tall_
  other = "letter" if st.focus == "species" else "glyph"
  _hints(c, [(1, None, "\u2190\u2192", "letter" if st.focus == "greek" else "glyph"),
             st.focus == "species" and (2, None, "\u2191\u2193", "set"),
             model.nerd and (3, "tab", "tab", other), (4, "0", "0", "a free one")])


def draw(model, st, w, h, note=None):
  """(Canvas, State): the screen, and st with the scroll position it was drawn at."""
  c = Canvas(w, h)
  if w < MIN_W or h < MIN_H:
    c.text(0, 0, "swd: too small"[:w], "fg_mute")
    return c, st._replace(confirm=None)  # never answer what cannot be read
  if st.open:
    _draw_faces(c, model, st)
  else:
    st = _draw_cards(c, model, st, geometry(model, w, h))
  if note:
    c.g.fill(0, h - 1, w, 1)
    c.hits = [hit for hit in c.hits if hit[1] != h - 1]
    c.text(1, h - 1, cells.fit(note, w - 2).rstrip(), "fg_dim")
  if st.confirm is not None:
    confirm.draw(c.g, st.confirm)
  return c, st


# ---------- doing it ----------

def _count(n, noun):
  return "%d %s%s" % (n, noun, "" if n == 1 else "s")


class Picker(object):
  """The list, the faces and what the user has asked for."""

  def __init__(self, tier=glyphs.NERD, clock=time.time):
    self.tier, self.clock, self.state, self.note = tier, clock, State(), None
    self.entries, self.rest, self.looking = [], [], None
    self._sig = self.model = None
    self.refresh()
    self.looking = Later(lambda: facelist.unused(self.entries))

  def _signature(self):
    out = []
    for path in (faces.faces_path(), faces.old_path(), store.agents_dir()):
      try:
        out.append(os.stat(path).st_mtime_ns)
      except OSError:
        out.append(None)
    return out

  def refresh(self):
    """Read the list and the faces again. Looking saves nothing."""
    self._sig = self._signature()
    self.entries = facelist.ran()
    self.remodel()

  def remodel(self):
    known, old = {e.ref for e in self.entries}, self.model.refs if self.model else ()
    self.model = Model(self.entries + [e for e in self.rest if e.ref not in known],
                       faces.Book(folders=facelist.loose(self.entries)), self.tier, self.clock(), self.state.hidden)
    self.state = normalize(self.state, self.model, old)

  def poll(self):
    """True when there is something new to show."""
    if self.looking and self.looking.done:
      self.rest, self.looking = self.looking.value or [], None
      self.remodel()
      return True
    if self._signature() == self._sig:
      return False
    self.refresh()
    return True

  def set_tier(self, tier):
    if tier != self.tier:
      self.tier, glyph = tier, (self.state.pick or {}).get("species")
      self.remodel()
      if glyph and "species" not in (self.state.pick or {}):
        self.note = "%s is not saved, it cannot show here" % glyph

  def view(self, w, h):
    self.model.now = self.clock()
    canvas, self.state = draw(self.model, self.state, w, h, self.note)
    return canvas

  def apply(self, ev, w, h):
    """Take an event; "quit" or "redraw" when the loop has something to do for it."""
    self.note, hidden = None, self.state.hidden
    self.state, action = reduce(self.state, self.model, ev, geometry(self.model, w, h))
    if self.state.hidden != hidden:
      self.remodel()
    if action is None or action[0] in ("quit", "redraw"):
      return action and action[0]
    if action[0] in SAVES:
      facelist.settle(self.entries)
    try:
      getattr(self, "do_" + action[0])(*action[1:])
    except OSError:
      self.note = "could not save that"
    return None

  def _saved(self, note):
    emit.safe_publish()
    self.refresh()
    self.note = note

  def _ask(self, *args):
    self.state = self.state._replace(confirm=Confirm(*args))

  def do_note(self, text):
    self.note = text

  def do_save(self, ref, new):
    faces.choose(ref, new)
    self._saved("saved")

  def do_set(self, name):
    faces.choose_set(name)
    self._saved("new repos get %s glyphs" % name)

  def do_deal(self):
    model, deals = self.model, self.model.deals()
    what = "glyph" if model.nerd else "letter"
    plan = faces.plan_deal(deals, model.key, model.book.data)
    if not plan:
      self.note = "nothing to deal: every one would keep its %s" % what if deals else "nothing to deal yet"
      return
    here = sum(1 for ref, _ in deals if ref in plan)
    lines = ["%d of the %d %ss on this list change%s" % (here, len(deals), what, "s" if here == 1 else "")]
    if len(plan) > here:
      lines.append("and %d not on it: hidden, grouped or gone" % (len(plan) - here))
    self._ask("deal", "Deal the %s to all again?" % (model.book.set + " set" if model.nerd else "letters"),
              lines + ["u undoes it"], ("deal_now", model.key, plan))

  def do_deal_now(self, key, plan):
    if faces.deal(self.model.deals(), key, plan):
      self._saved("dealt, u undoes it")
    else:  # something has changed since the question: ask again, with the new numbers
      self.refresh()
      self.do_deal()

  def do_undo(self):
    key, back, since = self.model.book.undo
    what = "glyph" if key == "species" else "letter"
    self._ask("undo", "Undo the last deal of %ss?" % what,
              ["%d get%s the %s back from before" % (len(back), "s" if len(back) == 1 else "", what)]
              + (["%d changed since and stay%s" % (since, "s" if since == 1 else "")] if since else []), ("undo_now",))

  def do_undo_now(self):
    faces.undo()
    self._saved("the deal is undone")

  def do_hide(self, path, on):
    faces.hide(path, on)
    self.state = self.state._replace(open=False, pick=None)
    name = facelist.name_of(path)
    self._saved("%s is hidden, %s shows it" % (name, HIDDEN_KEY) if on else "%s is back" % name)

  def do_group(self, path):
    moved = sum(1 for e in self.entries if e.ref[0] == "dir" and faces._under(e.ref[1], path)
                and e not in self.model.grouped)
    self._ask("other group", "Put %s in the other group?" % tilde(path),
              ["%s on this list share%s one glyph" % (_count(moved, "folder"), "s" if moved == 1 else ""),
               "So does every folder outside git below it."], ("group_now", path))

  def do_group_now(self, path):
    faces.group(path)
    self.state = self.state._replace(sel=faces.OTHER, open=False, pick=None)
    self._saved("%s is in the other group" % tilde(path))

  def do_ungroup(self, path):
    faces.ungroup(path, [e.ref[1] for e in self.model.grouped])
    if len(self.model.book.others) == 1:
      back = next((e.ref for e in self.model.grouped if faces._under(e.ref[1], path)), None)
      self.state = self.state._replace(sel=back, open=False, pick=None)
    self._saved("%s is out of the group" % tilde(path))


def loop(term, tier_of, clock=time.time):
  """Run the picker on a Terminal until the user leaves it ("quit") or the input closes ("eof").
  tier_of: the glyph tier for a number of columns."""
  cols, rows = term.size()
  p = Picker(tier_of(cols), clock)
  end = time.monotonic() + HURRY_S
  while p.looking and not p.looking.done and time.monotonic() < end:
    time.sleep(0.001)
  p.poll()
  prev = view = asked = look = None
  repaint = full = True
  due = polled = time.monotonic()
  while True:
    now = time.monotonic()
    if repaint or now >= due:
      view = p.view(cols, rows)
      was, look = look, palette.look()
      full = full or look != was  # as in app.run
      out = cells.to_ansi(view.g, None if full else prev)
      if p.state.confirm is not None and p.state.confirm is not asked:
        term.discard()  # nothing typed before the question shows may answer it
      asked = p.state.confirm
      term.write(("\x1b[2J" if full else "") + out)
      prev, full, repaint, due = view.g, False, False, now + AGES_S
    wait = 0.05 if p.looking else max(0.0, min(due, polled + POLL_S) - now)
    for ev in term.wait(wait):
      if ev[0] == "eof":
        return "eof"
      if ev[0] == "resize":
        cols, rows = term.size()
        p.set_tier(tier_of(cols))
        full = repaint = True
        if p.state.confirm is not None:
          p.apply(ev, cols, rows)  # the tiles have moved: that is a no
        continue
      if p.state.confirm is not None and p.state.confirm is not asked:
        continue
      if ev[0] == "click":
        if p.state.confirm is not None:
          ev = confirm.click_event(p.state.confirm, cols, rows, ev[1], ev[2])
        elif repaint:
          view = p.view(cols, rows)  # an earlier event in this batch has moved things
          ev = view.hit(ev[1], ev[2])
        else:
          ev = view.hit(ev[1], ev[2])
        if ev is None:
          continue
      did = p.apply(ev, cols, rows)
      repaint = True
      if did == "quit":
        return "quit"
      full = full or did == "redraw"
    if p.looking or time.monotonic() >= polled + POLL_S:
      polled = time.monotonic()
      repaint = p.poll() or repaint


def run(tier=None, fd_in=0, fd_out=1):
  with tabname.named() if os.environ.get("TMUX_PANE") else contextlib.nullcontext(), Terminal(fd_in, fd_out) as term:
    loop(term, lambda cols: tier or glyphs.tier_for_width(cols))
  return 0


def main(argv):
  tier, args = None, list(argv)
  if args[:1] == ["--tier"] and len(args) == 2 and args[1] in glyphs.TIERS:
    tier, args = args[1], []
  if args:
    sys.stderr.write("usage: swd faces [--tier nerd|plain]\n")
    return 2
  if not (os.isatty(0) and os.isatty(1)):
    sys.stderr.write("swd: the face picker needs a terminal\n")
    return 2
  return run(tier)
