"""Tab and pill strings for tmux, pre-rendered with their styles baked in.

Pure: records in, strings out. tmuxio publishes them as options; the formats in
.tmux.conf only pick a variant (tier by client width).

Tab strings (ux.md T3, W1, Z2): the face (in its session's colour when the tab is not
current) replaces the window number, then the lead
agent's state glyph, the window name, measured d/t (or a grey italic estimate) and
+n for the other agents. They hold one tmux conditional on window_active, so the
same option serves window-status-format and window-status-current-format. Styles
use one attribute per #[...] (no commas) because tmux splits a conditional's
branches on every bare comma.
"""
import os
import re
import zlib

from swarmdeck import faces, palette, state
from swarmdeck.ui import glyphs

NAME_FMT = "#{E:@swd_tab_name}"
NARROW_NAME = 8
# head.js ID palette: a non-current tab's face takes its session's colour
SESSION_COLOURS = ("purple", "teal", "pink", "sky", "coral", "indigo")

_FRACTION = re.compile(r"^\s*([0-9]{1,9})\s*/\s*([0-9]{1,9})\s*$")
_URGENT = ("waiting", "error")
REST = ("done", "idle", "error")  # the run is over: no estimate, no current roadmap step
# One % on screen: tmux runs the tab through strftime twice (the option, then the
# conditional's branch) and each pass halves it
_PCT = "%" * 4


def esc(text):
  """Make user-derived text literal inside a tmux format and its conditionals."""
  return str(text).replace("#", "##").replace(",", "#,").replace("}", "#}")


def session_colour(agent_id):
  """The session's palette name. head.js hands out slots by roster order; records keep no
  slot, so it is derived from the id (stable across ticks and processes)."""
  return SESSION_COLOURS[zlib.crc32(str(agent_id).encode("utf-8")) % len(SESSION_COLOURS)]


def _fg(name):
  return palette.tmux_fg(name)


def _bg(name):
  return palette.tmux_bg(name)


def _int(v):
  return isinstance(v, int) and not isinstance(v, bool)


def measured(progress):
  """(done, total) from "d/t" or {"done", "total"}; None when absent or unusable."""
  if isinstance(progress, dict):
    d, t = progress.get("done"), progress.get("total")
    if not (_int(d) and _int(t)):
      return None
  elif isinstance(progress, str):
    m = _FRACTION.match(progress)
    if not m:
      return None
    d, t = int(m.group(1)), int(m.group(2))
  else:
    return None
  if t <= 0 or d < 0:
    return None
  return min(d, t), t


def estimate(rec, st):
  """The estimated percentage of an agent in state `st`; None when unknown or at rest (the
  guess of a finished run says nothing). Tab and dashboard both read it here."""
  v = rec.get("estimate")
  if st in REST or not state.finite_number(v):
    return None
  return int(round(min(100, max(0, v))))


_measured, _estimate = measured, estimate


def _repo(rec):
  """The git repo the hooks resolved; None outside a repo or before it is resolved (never
  the folder name: a saved face belongs to a repo, and folders would use up the pool)."""
  repo = rec.get("repo")
  return repo if isinstance(repo, str) and repo else None


def _descendants(agent_id, kids):
  out, seen, stack = [], {agent_id}, [agent_id]
  while stack:
    for c in kids.get(stack.pop(), []):
      if c["id"] not in seen:
        seen.add(c["id"])
        out.append(c)
        stack.append(c["id"])
  return out


def _window_agents(records):
  """[(top record, effective state)] for the interactive agents rolled up by window."""
  roll = state.window_rollup(records)
  by_id = {r["id"]: r for r in records if state.valid_record(r)}
  kids = state.children(records)
  out = []
  for w in roll.values():
    for agent_id in w["ids"]:
      top = by_id[agent_id]
      out.append((top, state.effective_state(top, _descendants(agent_id, kids))))
  return out


def _lead_key(item):
  top, eff = item
  since = top.get("state_since")
  return state.urgency_rank(eff), since if state.finite_number(since) else 0, top["id"]


def _dim_text(lead, eff, extra):
  parts = ""
  measured = _measured(lead.get("progress"))
  if measured:
    parts += " %d/%d" % measured
  else:
    est = _estimate(lead, eff)
    if est is not None:
      parts += "#[italics] %d%s#[noitalics]" % (est, _PCT)
  if extra:
    parts += " +%d" % extra
  return parts


def _tab(face, face_col, glyph, glyph_col, eff, name, dim, tier, cur):
  waiting = eff == "waiting"
  block_bg, block_fg = ("accent", "on_accent") if cur else ("surface_2", face_col)
  if waiting:
    text_bg, text_fg, glyph_col, dim_col = "warn", "on_accent", "on_accent", "on_accent"
  else:
    text_bg, text_fg = ("on_accent", "accent") if cur else ("surface_1", "fg_mute")
    dim_col = "muted"
  out = (_fg(block_fg) + _bg(block_bg) + "#[bold] " + face + " #[nobold]"
         + _bg(text_bg) + " " + _fg(glyph_col) + "#[bold]" + glyph + "#[nobold] ")
  if tier == glyphs.PLAIN and not cur:
    return out + "#[default]"
  out += _fg(text_fg) + ("#[bold]" + name + "#[nobold]" if cur else name)
  if tier == glyphs.NERD and dim:
    out += _fg(dim_col) + dim
  return out + " #[default]"


def _state_glyph(lead, eff, tier):
  """(glyph, palette name) of the lead's state; a loop or a drift swaps it in unless the
  agent is waiting or in error."""
  glyph, glyph_col = glyphs.state_glyph(eff, tier), glyphs.STATE_COLOUR[eff]
  if eff not in _URGENT:
    for flag, colour in (("loop", "rose"), ("drift", "orange")):
      swap = glyphs.glyph(flag, tier)
      if lead.get(flag) and swap:
        return swap, colour
  return glyph, glyph_col


def window_strings(records, tier, name_fmt=NAME_FMT):
  """One window's tab for @swd_win_nf (tier "nerd") or @swd_win_plain ("plain").

  records are the window's agents and their subagents. "" when none is interactive.
  name_fmt is the tmux format that prints the window name. The lead agent is the
  most urgent one (ties: the longest in that state).
  """
  glyphs.state_glyph("idle", tier)  # validates the tier
  agents = _window_agents(list(records))
  if not agents:
    return ""
  lead, eff = min(agents, key=_lead_key)
  face = esc(faces.for_agent(_repo(lead), lead["id"], tier))
  face_col = session_colour(lead["id"])
  glyph, glyph_col = _state_glyph(lead, eff, tier)
  name = name_fmt if tier == glyphs.NERD else "#{=%d:%s}" % (NARROW_NAME, name_fmt)
  dim = _dim_text(lead, eff, len(agents) - 1)
  return "#{?window_active,%s,%s}" % (
    _tab(face, face_col, glyph, glyph_col, eff, name, dim, tier, True),
    _tab(face, face_col, glyph, glyph_col, eff, name, dim, tier, False))


def _count_items(counts, loops, drifts, tier):
  nerd = tier == glyphs.NERD
  items = []
  for st in state.URGENCY:
    n = counts.get(st) or 0
    if n:
      items.append(_fg(glyphs.STATE_COLOUR[st]) + glyphs.state_glyph(st, tier)
                   + (" " if nerd else "") + str(n))
  for key, colour, n in (("loop", "rose", loops), ("drift", "orange", drifts)):
    if n:
      items.append(_fg(colour) + glyphs.tag(key, n, tier))
  return items


def _headless_item(hl_total, items):
  sep = _fg("surface_3") + "#[nobold] %s " % glyphs.STRUCT["vbar"] + _fg("fg_mute") if items \
    else _fg("fg_mute") + "#[nobold]"
  return sep + glyphs.glyph("headless", glyphs.NERD) + " " + str(hl_total)


def _pill(g, loops, drifts, tier):
  nerd = tier == glyphs.NERD
  counts, total = g.get("counts") or {}, g.get("total") or 0
  hl = g.get("headless") or {}
  hl_total = hl.get("total") or 0
  if not total and not (nerd and hl_total):
    return ""
  top = g.get("state") if total else hl.get("state")
  head = glyphs.glyph("swd", glyphs.NERD) if nerd else "swd"
  items = _count_items(counts, loops, drifts, tier)
  out = (_fg("on_accent") + _bg(glyphs.STATE_COLOUR[top]) + "#[bold] " + head + " "
         + _bg("surface_1") + " " + " ".join(items))
  if nerd and hl_total:
    out += _headless_item(hl_total, items)
  return out + " #[default]"


def pill_strings(global_rollup, loops=0, drifts=0):
  """(nf, plain) for @swd_pill_nf / @swd_pill_plain; "" when nothing is running.

  The plain pill leaves out headless runs. loops and drifts are agent counts
  (the roll-up does not carry them).
  """
  return (_pill(global_rollup, loops, drifts, glyphs.NERD),
          _pill(global_rollup, loops, drifts, glyphs.PLAIN))


TILE_NARROW = 63  # columns under which the tile's text drops the Nerd tier, as the pill picks
_TXT_END = "#[default]"


def tile_strings(global_rollup, loops=0, drifts=0):
  """(state, text) for @swd_tile_state and @swd_tile_text; ("", "") when nothing is running.

  state is the roll-up's most urgent state (a headless-only run counts); text holds the
  per-state counts for the onebar tile's text block, both tiers behind one width switch.
  """
  g = global_rollup
  counts, total = g.get("counts") or {}, g.get("total") or 0
  hl_total = (g.get("headless") or {}).get("total") or 0
  if not total and not hl_total:
    return "", ""
  top = g.get("state") if total else g["headless"].get("state")
  nerd = _count_items(counts, loops, drifts, glyphs.NERD)
  plain = " ".join(_count_items(counts, loops, drifts, glyphs.PLAIN))
  nerd_text = " ".join(nerd) + (_headless_item(hl_total, nerd) if hl_total else "")
  return top, "#{?#{e|<:#{client_width},%d},%s,%s}" % (TILE_NARROW, plain + _TXT_END,
                                                       nerd_text + _TXT_END)



def _note(lead, eff, extra):
  parts = []
  done_total = _measured(lead.get("progress"))
  if done_total:
    parts.append("%d/%d" % done_total)
  else:
    est = _estimate(lead, eff)
    if est is not None:
      parts.append("%d%%" % est)
  if extra:
    parts.append("+%d" % extra)
  return " ".join(parts)


def onebar_tab(records):
  """(icon, icon_plain, note) for a window's @onebar_tab_icon, @onebar_tab_icon_plain and
  @onebar_tab_note (spec 4.5); ("", "", "") when no agent in the window is interactive.

  The icon is `hue:face hue:glyph`: the face in the session's hue, the lead's state glyph in
  the state's hue (a loop or drift swaps both). Hues are the shared names, so no style codes
  and no tmux escaping here: onebar escapes and styles provider text. The note is the dim
  text (measured d/t or the estimate, and +n for the other agents), without its leading space.
  """
  agents = _window_agents(list(records))
  if not agents:
    return "", "", ""
  lead, eff = min(agents, key=_lead_key)
  face_hue = session_colour(lead["id"])
  icons = []
  for tier in (glyphs.NERD, glyphs.PLAIN):
    glyph, col = _state_glyph(lead, eff, tier)
    icons.append("%s:%s %s:%s" % (face_hue, faces.for_agent(_repo(lead), lead["id"], tier),
                                  col, glyph))
  return icons[0], icons[1], _note(lead, eff, len(agents) - 1)
