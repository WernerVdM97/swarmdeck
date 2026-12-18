"""What swarmdeck prints for other tools: the tmux-onebar tile (`swd integration onebar`) and
the nocap segment (`swd integration nocap`).

Colour names follow the shared vocabulary (spec 2.3: 16 hues and the roles), translated from
swarmdeck's own Catppuccin names through that table's Catppuccin column. The translation is
used wherever swd hands a colour to another tool (the tile here, the tab options in
tmuxio), never for drawing its own screens.
"""
from . import state
from .ui import glyphs

# Catppuccin name -> hue or role. overlay2 is not in the table: it is the quiet state's grey,
# one step above overlay1, so it takes the role for an inactive state.
ONEBAR_NAME = {
  "red": "red", "flamingo": "coral", "peach": "orange", "yellow": "yellow", "green": "green",
  "teal": "teal", "sky": "cyan", "sapphire": "sky", "blue": "blue", "lavender": "indigo",
  "mauve": "purple", "pink": "pink", "maroon": "rose",
  "overlay0": "fg_faint", "overlay1": "fg_mute", "overlay2": "muted",
}

TICK_EVERY = 10  # seconds: the interval of swarmdeck.tmux's guard, and the tile's job guard
RANK = 40
NAMES = ("onebar", "nocap")
NOCAP_RANK = 30  # low: nocap drops it early on a narrow terminal
NOCAP_MAX_AGE = 600  # seconds; an older roll-up file is not shown


def onebar_name(catppuccin):
  """The shared-vocabulary name for one of swarmdeck's Catppuccin colour names."""
  return ONEBAR_NAME[catppuccin]


def _escapes(text):
  return "".join("\\x%02x" % b for b in text.encode("utf-8"))


def onebar_tile():
  """The tile file for tmux-onebar (spec 4.2), as text. Name it swd.tile."""
  lines = [
    "# swarmdeck tile for tmux-onebar: install as swd.tile",
    "tile=1",
    "rank=%d" % RANK,
    "side=right",
    "icon=" + _escapes(glyphs.glyph("swd", glyphs.NERD)),
    "plain=swd",
    "color=accent",
    "requires=swd",
    "state=#{@swd_tile_state}",
  ]
  for st in state.URGENCY:
    lines.append("color.%s=%s" % (st, onebar_name(glyphs.STATE_COLOUR[st])))
  lines += [
    "text=#{E:@swd_tile_text}",
    "job=swd tick",
    "every=%d" % TICK_EVERY,
  ]
  return "\n".join(lines) + "\n"


def nocap_segment():
  """The segment file for nocap, as text. Name it swd.sh. It reads $SWD_STATE_DIR/rollup (see
  rollup.py) with `read`, so there is no Python start-up on the statusline's path."""
  hues = "\n".join("    %s) hue=%s ;;" % (st, onebar_name(glyphs.STATE_COLOUR[st])) for st in state.URGENCY)
  return """# swarmdeck segment for nocap: install as ~/.local/share/nocap/segments/swd.sh
# Roll-up state and counts from swd's rollup file. Hidden when swd has not written one lately.
seg_swd() {
  local f="${SWD_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/swarmdeck}/rollup"
  local st="" txt="" mt hue icon
  [ -s "$f" ] || return 0
  { IFS= read -r st; IFS= read -r txt; } < "$f"
  [ -n "$st" ] || return 0
  mt=$(stat -c %%Y "$f" 2>/dev/null) || mt=$(stat -f %%m "$f" 2>/dev/null) || return 0
  [ $(( NC_NOW - mt )) -le %(age)d ] 2>/dev/null || return 0
  case "$st" in
%(hues)s
    *) hue=accent ;;
  esac
  if [ "$NC_ICONS" = plain ]; then icon=swd; else icon=$'%(icon)s'; fi
  tile %(rank)d right "$hue" "$icon" "${txt:-$st}"
}
""" % {"age": NOCAP_MAX_AGE, "hues": hues, "rank": NOCAP_RANK,
       "icon": _escapes(glyphs.glyph("swd", glyphs.NERD))}
