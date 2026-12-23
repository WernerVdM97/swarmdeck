"""The interactive dashboard: `run("popup")` for tmux's popup, `run("cli")` for a terminal.

One loop over `term.Terminal`: read input, change `State` through the pure `reduce`, render
`layout.popup_body` / `layout.cli_body` into a Grid and paint only the cells that changed.

The compact layout (the popup, and a terminal under layout.WIDE_CLI columns) shows the list
and opens one agent's detail as a drill-in; the wide CLI shows the detail beside the list.

Keys:
  up down j k        move the selection          home end g G   first, last
  pgup pgdn          five rows                   wheel          move the selection
  enter              jump to the agent's pane (the popup then exits; the CLI keeps running); a
                     background session without one opens in a new window, a headless run
                     opens its drill-in
  space              compact: open or close the drill-in
  right l / left h   compact: open / close the drill-in (esc closes it too)
  e  b               toggle the estimator / the bell and banner (written to swd.conf)
  f                  the face picker (ui/picker.py), here in place; leaving it comes back
  s                  stop the selected background session, after a yes
  x                  remove it from the list until it is active again
  r                  reset: clear stale rows and finished subagents, after a yes
  ctrl-l             repaint
  q esc ctrl-c       quit (esc closes an open drill-in first)
A question is answered by y or a tap on its yes tile; anything else, Esc and a resize included,
means no.
Mouse and touch: a tap on an agent's face or state glyph (the first JUMP_X cells of its rows)
jumps to its pane; anywhere else on its rows opens its drill-in (selects it in the wide CLI).
In the drill-in a tap on the heading's face jumps, anywhere else on the heading goes back. A
needs-you strip jumps; the est and bell pills toggle; the faces chip opens the picker; the wheel
scrolls. A tap on an underlined Jira key or PR opens its page in the browser, or copies the link
over SSH.

Scope: inside tmux only this server's agents (plus unstamped ones) are listed, and Enter on
one stamped with another server does nothing; outside tmux the CLI lists them all.

Refresh: the agents dir and the settings file are stat-ed every POLL_S (250 ms) and reloaded
on a change, and at least every RELOAD_S as a backstop for coarse mtimes. Frames repaint
only on input, a change, a resize or when something animates (`frame_period`): the Nerd tier
ticks the clock colon each second, flashes a waiting agent each 0.5 s and spins at the
spinner rate while an agent runs; the plain tier is a still frame that refreshes its
timers each second while one shows seconds, else every 5 s.
"""
import collections
import contextlib
import os
import re
import subprocess
import sys
import time

from swarmdeck import config, gitinfo, harness, ledger, links, shown, state, statusfeed, store, tabname, tmuxio
from swarmdeck.ui import confirm, glyphs, layout, lifecycle, picker
from swarmdeck.ui.cells import Grid, to_ansi, width
from swarmdeck.ui.term import Terminal
from swarmdeck import palette

POLL_S = 0.25
RELOAD_S = 5.0
PAGE = 5
MIN_W, MIN_H = 30, 8
TMUX_TIMEOUT = 2
JUMP_TIMEOUT = 0.5
_PANE = re.compile(r"%[0-9]+\Z", re.ASCII)

BELL_KEYS = ("alert_bell", "alert_banner")

# confirm: the confirm.Confirm that waits for an answer, or None
State = collections.namedtuple("State", "selected open confirm", defaults=(None,))
Frame = collections.namedtuple("Frame", "rows toggles back footer_y")
View = collections.namedtuple("View", "grid ctx")


# ---------- pure state transitions ----------

def normalize(st, ids, old_ids=None):
  """Keep the selection by id across a refresh. A vanished agent hands the selection to
  whoever now sits at its old position; no agents clears the detail too."""
  if not ids:
    return st._replace(selected=None, open=False)
  if st.selected in ids:
    return st
  at = old_ids.index(st.selected) if old_ids and st.selected in old_ids else 0
  return st._replace(selected=ids[min(at, len(ids) - 1)])


def _move(st, ids, to):
  if not ids:
    return st
  return st._replace(selected=ids[max(0, min(len(ids) - 1, to))])


def reduce(st, ids, ev, mode, still=()):
  """(new State, action) for an event. still: the ids with no pane to jump to (headless runs),
  where a jump opens the drill-in instead. mode is the layout: "popup" for the compact one
  (the popup, a narrow terminal), "cli" for the wide one. Events: ("key", name), ("wheel",
  dy), ("eof",), ("resize",) and the mouse's ("pick", id) (jump), ("open", id), ("back",),
  ("toggle", key), ("url", link). Actions: None, ("jump", id), ("quit",), ("toggle", key),
  ("redraw",), ("url", link), ("faces",), and lifecycle.py's. While a question waits every event answers
  it: ("answer", yes) from the mouse."""
  kind = ev[0]
  if st.confirm is not None and kind != "eof":
    return st._replace(confirm=None), st.confirm.action if confirm.answer(ev) else None
  popup = mode == "popup"
  at = ids.index(st.selected) if st.selected in ids else -1
  if ev == ("key", "enter") and st.selected in ids and st.selected in still:
    ev, kind = ("open", st.selected), "open"
  elif kind == "pick" and ev[1] in still:
    ev, kind = ("open", ev[1]), "open"
  if kind == "eof":
    return st, ("quit",)
  if kind == "wheel":
    return _move(st, ids, at + ev[1]), None
  if kind == "pick":
    return st._replace(selected=ev[1]), ("jump", ev[1])
  if kind == "open":
    return st._replace(selected=ev[1], open=popup and ev[1] in ids), None
  if kind == "back":
    return st._replace(open=False), None
  if kind in ("toggle", "url"):
    return st, (kind, ev[1])
  if kind != "key":
    return st, None
  k = ev[1]
  if k == "esc" and popup and st.open:
    return st._replace(open=False), None
  if k in ("q", "esc", "ctrl-c"):
    return st, ("quit",)
  if k in ("down", "j"):
    return _move(st, ids, at + 1), None
  if k in ("up", "k"):
    return _move(st, ids, max(at, 1) - 1), None
  if k in ("home", "g"):
    return _move(st, ids, 0), None
  if k in ("end", "G"):
    return _move(st, ids, len(ids) - 1), None
  if k == "pgdn":
    return _move(st, ids, at + PAGE), None
  if k == "pgup":
    return _move(st, ids, at - PAGE), None
  if k == "enter":
    return (st, ("jump", st.selected)) if st.selected in ids else (st, None)
  if k == "space" and popup and st.selected in ids:
    return st._replace(open=not st.open), None
  if k in ("right", "l") and popup and st.selected in ids:
    return st._replace(open=True), None
  if k in ("left", "h") and popup:
    return st._replace(open=False), None
  if k == "e":
    return st, ("toggle", "est")
  if k == "b":
    return st, ("toggle", "bell")
  if k == "f":
    return st, ("faces",)
  if k == "r":
    return st, ("reset",)
  if k in ("s", "x") and st.selected in ids:
    return st, ("stop" if k == "s" else "hide", st.selected)
  if k == "ctrl-l":
    return st, ("redraw",)
  return st, None


# ---------- hit testing ----------

def _still(ctx):
  return {a.id for a in ctx.headless}


def _list_hits(ctx, w, avail, y0, x_max):
  """{screen row: (agent id, x_max, jump_x)} for the list as it is scrolled. A headless run has
  nothing to jump to, so its face opens it like the rest of its rows."""
  if avail <= 0:
    return {}
  r, cut = layout.visible_list(ctx, w, avail)
  still = _still(ctx)
  return {y0 + row - cut: (a.id, x_max, 0 if a.id in still else layout.JUMP_X)
          for a, lo, hi in r.spans for row in range(lo, hi) if 0 <= row - cut < avail}


def frame_of(ctx, mode, w, h):
  """Where things are on screen: list rows, strips, the drill-in's heading and the footer
  toggles, mirroring popup_body / cli_body. mode is the layout ("popup" or "cli")."""
  popup = layout.compact(mode, w)
  lay = "popup" if popup else "cli"
  top = len(layout.header(ctx, w, lay)) + 1
  waiting = [a for a in ctx.agents if a.st == "waiting"]
  rows = {top + i: (a.id, w, w) for i, a in enumerate(waiting)}
  top += len(layout.strip(ctx, w))
  avail = h - top - 2
  back = {}
  if popup:
    sel = ctx.agent(ctx.selected) if ctx.open else None
    if sel is not None:
      back = {top: (sel.id, 0 if sel.id in _still(ctx) else layout.head_jump_x()), top + 1: (sel.id, 0)}
    else:
      rows.update(_list_hits(ctx, w, avail, top, w))
  else:
    rows.update(_list_hits(ctx, layout.LIST_W, avail, top, layout.LIST_W))
  return Frame(rows, layout.footer_spans(ctx, w, lay)[1], back, h - 1)


def click_event(frame, x, y, grid=None, held=False):
  """The semantic event for a left click at zero-based cell x, y, or None. grid: what is on
  screen, for the links on it. held: with ctrl or so, which makes many terminals follow a link
  themselves; doing it here too would open it twice."""
  cell = None if grid is None else grid.cell(x, y)
  if cell and cell.link:
    return None if held else ("url", cell.link)
  if y == frame.footer_y:
    return next((("key", "f") if k == "faces" else ("toggle", k) for x0, x1, k in frame.toggles if x0 <= x < x1),
                None)
  if y in frame.back:
    agent_id, jump_x = frame.back[y]
    return ("pick", agent_id) if x < jump_x else ("back",)
  hit = frame.rows.get(y)
  if hit and 0 <= x < hit[1]:
    return ("pick", hit[0]) if x < hit[2] else ("open", hit[0])
  return None


# ---------- refresh policy ----------

def frame_period(ctx):
  """Seconds until the next repaint when nothing else happens."""
  if ctx.nf:
    p = 1.0  # the clock colon
    if any(a.st == "waiting" for a in ctx.agents):
      p = 0.5
    if any(r["state"] == "running" for r in ctx.records):
      p = min(p, glyphs.SPINNER_MS[glyphs.NERD] / 1000.0)
    return p
  young = any(ctx.age(a.since) < 60 for a in ctx.order)
  return 1.0 if young else 5.0


# ---------- tmux ----------

def _server_args(rec):
  sock = rec.get("tmux_socket")
  if isinstance(sock, str) and sock:
    return ["-S", sock]
  return tmuxio._socket_args()


def jump_cmds(rec):
  """(select argv, switch argv) for a record's pane, or None when there is nothing to jump
  to: no valid pane id, no server, or a record stamped with another server than ours."""
  pane = rec.get("pane")
  if not isinstance(pane, str) or not _PANE.match(pane):
    return None
  sock = rec.get("tmux_socket")
  if sock and tmuxio.server_socket() != sock:
    return None
  args = _server_args(rec)
  if args is None:
    return None
  return (args + ["select-window", "-t", pane, ";", "select-pane", "-t", pane],
          args + ["switch-client", "-t", pane])


def _run(argv, run):
  p = run(["tmux"] + argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
          stderr=subprocess.PIPE, universal_newlines=True, timeout=JUMP_TIMEOUT)
  return p.returncode == 0


def jump(rec, run=subprocess.run, popup=False):
  """Select the record's window and pane, then move the client there; a background session no
  pane shows opens in a new window. True when it worked; False leaves the popup open."""
  cmds = jump_cmds(rec)
  try:
    if cmds is not None and _run(cmds[0], run):
      return _run(cmds[1], run)
  except (OSError, subprocess.SubprocessError):
    return False
  if not rec.get("bg"):
    return False
  return harness.of(rec).attach(rec, popup=popup)


def client_width():
  """The attached client's width (what picks the glyph tier in a popup), or None."""
  args = tmuxio._socket_args()
  if args is None:
    return None
  try:
    p = subprocess.run(["tmux"] + args + ["display-message", "-p", "#{client_width}"],
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True, timeout=TMUX_TIMEOUT)
    return int(p.stdout.strip()) if p.returncode == 0 else None
  except (OSError, subprocess.SubprocessError, ValueError):
    return None


# ---------- the model ----------

def bell_on(settings):
  """The bell pill: on while the bell or the banner is."""
  return any(settings.get_bool(k) for k in BELL_KEYS)


def _mtime(path):
  try:
    return os.stat(path).st_mtime_ns
  except OSError:
    return None


class Dash(object):
  """Records, facts and selection for one run; renders views."""

  def __init__(self, mode, tier=None, client_width=None, clock=time.time):
    self.mode, self.clock = mode, clock
    self._tier, self._client_width = tier, client_width
    self.tier = tier or glyphs.NERD
    self.state = State(None, False)
    self.note = None
    self.lifecycle = lifecycle.Lifecycle(self)
    self.records, self.exited = [], []
    self.facts = {}
    self.ids = []
    self.still = set()
    self._sig = None
    self._loaded = None

  def set_width(self, cols):
    """Pick the tier: the one asked for, else from the client's width (the terminal's own
    in the CLI)."""
    self.tier = self.tier_for(cols)

  def tier_for(self, cols):
    return self._tier or glyphs.tier_for_width(self._client_width if self.mode == "popup" and self._client_width
                                               else cols)

  def _signature(self):
    return (_mtime(store.agents_dir()), _mtime(config.path()), _mtime(statusfeed.facts_path()),
            _mtime(shown.hidden_path()),
            tuple(_mtime(p) for p in ledger.day_paths(7, self.clock())))

  def refresh(self, force=False):
    """Reload records and settings when the state dir or settings file changed (or the
    last load is RELOAD_S old). True when a reload happened."""
    now = self.clock()
    sig = self._signature()
    if not force and sig == self._sig and self._loaded is not None and now - self._loaded < RELOAD_S:
      return False
    self._sig, self._loaded = sig, now
    stored = [r for r in store.load_all() if r.get("state") != state.GONE]
    shown.prune(stored)
    self.records = shown.visible(tmuxio.local_records(stored))
    self.exited = self.lifecycle.exited(stored)
    settings = config.load()
    git = dict(self.lifecycle.git)  # looked up with the list, never here: there may be hundreds
    for r in self.records:
      if r.get("cwd") and not r.get("parent"):
        f = gitinfo.facts(r["cwd"])
        if not f.get("repo") and r.get("repo") and isinstance(r.get("repo_cwd"), str):
          f = gitinfo.facts(r["repo_cwd"])  # stepped out of the repo: keep its branch
        git[r["id"]] = f
    self.facts = dict(statusfeed.facts(now),
                      toggles={"est": settings.get_bool("estimator", False),
                               "bell": bell_on(settings)},
                      git=git, jira_projects=settings.get_str("jira_projects"),
                      jira_url=settings.get_str("jira_url"))
    from swarmdeck import estimator  # the footer's est pill shows the month's spend, on or off
    self.facts["estimator"] = estimator.status(now, settings)
    return True

  def toggle(self, key):
    """The est pill flips `estimator`; the bell pill sets `alert_bell` and `alert_banner`
    together (on when either is), leaving the in-pane message alone."""
    settings = config.load()
    try:
      if key == "est":
        config.set("estimator", not settings.get_bool("estimator", False))
      else:
        on = not bell_on(settings)
        for name in BELL_KEYS:
          config.set(name, on)
    except (OSError, ValueError):
      pass
    self.refresh(force=True)

  def rec(self, agent_id):
    return next((r for r in self.records + self.exited if r["id"] == agent_id), None)

  def view(self, w, h):
    now = self.clock()
    live = [state.derive_quiet(r, now) for r in self.records]
    t_ms = int(now * 1000) if self.tier == glyphs.NERD else None
    ctx = layout.Ctx(live, facts=self.facts, tier=self.tier, now=now, t_ms=t_ms, exited=self.exited)
    ctx.note = self.note
    ids = [a.id for a in ctx.order]
    self.still = _still(ctx)
    self.state = normalize(self.state, ids, self.ids)
    self.ids = ids
    ctx.selected, ctx.open = self.state.selected, self.state.open
    if w < MIN_W or h < MIN_H:
      grid = Grid(w, h)
      grid.put(0, 0, "swd: too small"[:w], "fg_mute")
      self.state = self.state._replace(confirm=None)  # never answer what cannot be read
      return View(grid, ctx)
    if layout.compact(self.mode, w):
      lines = layout.popup_body(ctx, w, h)
    else:
      lines = layout.cli_body(ctx, w, h)
    grid = Grid.from_lines(lines, w, h)
    if self.state.confirm is not None:
      confirm.draw(grid, self.state.confirm)
    return View(grid, ctx)

  def layout_mode(self, w):
    return "popup" if layout.compact(self.mode, w) else "cli"

  def apply(self, ev, w=None):
    self.note = None
    mode = self.mode if w is None else self.layout_mode(w)
    self.state, action = reduce(self.state, self.ids, ev, mode, self.still)
    if mode == "cli" and self.state.open:
      self.state = self.state._replace(open=False)  # the wide CLI has no drill-in
    return action


# ---------- the loop ----------

def run(mode="popup", tier=None, client_width_=None, fd_in=0, fd_out=1):
  """Run the dashboard until the user quits. Returns the exit status."""
  if mode == "popup" and tier is None and client_width_ is None:
    client_width_ = client_width()
  dash = Dash(mode, tier, client_width_)
  dash.refresh()
  with tabname.named() if mode == "cli" else contextlib.nullcontext(), Terminal(fd_in, fd_out) as term:
    cols, rows = term.size()
    dash.set_width(cols)
    prev = look = None
    view = None
    period = 1.0
    due = polled = 0.0
    repaint = True
    full = True
    asked = None  # the question on the screen
    while True:
      now = time.monotonic()
      if repaint or now >= due:
        view = dash.view(cols, rows)
        was, look = look, palette.look()
        full = full or look != was  # a new theme: cells that say the same change too
        out = to_ansi(view.grid, None if full else prev)
        if dash.state.confirm is not None and dash.state.confirm is not asked:
          term.discard()  # nothing typed before the question shows may answer it
        asked = dash.state.confirm
        term.write(("\x1b[2J" if full and prev is not None else "") + out)
        prev, full, repaint = view.grid, False, False
        period = frame_period(view.ctx)
        due = now + period
      timeout = max(0.0, min(due, polled + POLL_S) - now)
      for ev in term.wait(timeout):
        if ev[0] == "resize":
          cols, rows = term.size()
          dash.set_width(cols)
          full = repaint = True
          if dash.state.confirm is not None:
            dash.apply(ev, cols)  # the tiles have moved: that is a no
          continue
        if dash.state.confirm is not None and dash.state.confirm is not asked and ev[0] != "eof":
          continue
        if ev[0] == "click":
          if cols < MIN_W or rows < MIN_H:
            continue
          view.ctx.selected, view.ctx.open, question = dash.state  # earlier events in this batch
          if question is not None:
            mapped = confirm.click_event(question, cols, rows, ev[1], ev[2])
          else:
            mapped = click_event(frame_of(view.ctx, dash.layout_mode(cols), cols, rows), ev[1], ev[2],
                                 view.grid, len(ev) > 3)
          if mapped is None:
            continue
          ev = mapped
        action = dash.apply(ev, cols)
        repaint = True
        if action is None:
          continue
        if action[0] == "quit":
          return 0
        if action[0] == "redraw":
          full = True
        elif action[0] == "toggle":
          dash.toggle(action[1])
        elif action[0] == "url":
          dash.note = links.follow(action[1], term.write)
        elif action[0] == "faces":
          if picker.loop(term, dash.tier_for) == "eof":
            return 0
          cols, rows = term.size()
          dash.set_width(cols)
          full = True
          break  # what else was typed in one go was meant for the picker
        elif action[0] == "jump":
          if jump(dash.rec(action[1]) or {}, popup=mode == "popup") and mode == "popup":
            return 0
        else:
          dash.lifecycle.act(action)
      if time.monotonic() >= polled + POLL_S:
        polled = time.monotonic()
        if dash.refresh() | dash.lifecycle.poll():
          repaint = True


def main(argv):
  mode, tier, cw = "cli", None, None
  args = list(argv)
  try:
    while args:
      a = args.pop(0)
      if a == "--popup":
        mode = "popup"
      elif a == "--cli":
        mode = "cli"
      elif a == "--tier":
        tier = args.pop(0)
        if tier not in glyphs.TIERS:
          raise ValueError(tier)
      elif a == "--client-width":
        cw = int(args.pop(0))
      else:
        raise ValueError(a)
  except (ValueError, IndexError):
    sys.stderr.write("usage: swd dash [--popup | --cli] [--tier nerd|plain] [--client-width N]\n")
    return 2
  if not (os.isatty(0) and os.isatty(1)):
    sys.stderr.write("swd: the dashboard needs a terminal\n")
    return 2
  return run(mode, tier, cw)


if __name__ == "__main__":
  sys.exit(main(sys.argv[1:]))
