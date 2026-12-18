"""Hue and role names (spec 2.3) to hex. A palette file is optional; Catppuccin Mocha is built in.

The path comes from $SWD_PALETTE or the `palette` config key, else the current huemax theme
(`$XDG_STATE_HOME/huemax/current/palette.env`). The file is parsed, never executed:
`name=#rrggbb` and `name = "#rrggbb"` lines count, `#` starts a comment line, `mode=dark|light`
is read, anything else is ignored. A name comes from the file, else from the file's
Catppuccin name for it, else from the built-in palette. A missing or unreadable file means the
built-in palette.
"""
import os
import re

RESET = "\x1b[0m"

_KEY = re.compile(r"^[a-z0-9_]+$")
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_cache = {}
_conf = {}

HUES = ("red", "coral", "orange", "amber", "yellow", "lime", "green", "teal", "cyan", "sky",
        "blue", "indigo", "purple", "magenta", "pink", "rose")
ROLES = ("bg_sunk", "bg", "surface_1", "surface_2", "surface_3", "border", "fg", "fg_dim",
         "fg_mute", "fg_faint", "on_accent", "accent", "ok", "warn", "error", "info", "muted")

# huemax's catppuccin-mocha, resolved
BUILTIN = {
  "red": "#f38ba8", "coral": "#f2cdcd", "orange": "#fab387", "amber": "#facb97",
  "yellow": "#f9e2af", "lime": "#d8e29d", "green": "#a6e3a1", "teal": "#94e2d5",
  "cyan": "#89dceb", "sky": "#74c7ec", "blue": "#89b4fa", "indigo": "#b4befe",
  "purple": "#cba6f7", "magenta": "#e4b3ee", "pink": "#f5c2e7", "rose": "#eba0ac",
  "bg_sunk": "#181825", "bg": "#1e1e2e", "surface_1": "#313244", "surface_2": "#45475a",
  "surface_3": "#585b70", "border": "#6c7086", "fg": "#cdd6f4", "fg_dim": "#a6adc8",
  "fg_mute": "#7f849c", "fg_faint": "#6c7086", "on_accent": "#11111b", "accent": "#fab387",
  "ok": "#a6e3a1", "warn": "#f9e2af", "error": "#f38ba8", "info": "#74c7ec", "muted": "#7f849c",
}

# name -> the Catppuccin names it is read from, first found wins (spec 2.3). `bar` is not
# Catppuccin: a flat statusline ground some palette files add.
FROM_CATPPUCCIN = {
  "red": ("red",), "coral": ("flamingo",), "orange": ("peach",), "yellow": ("yellow",),
  "green": ("green",), "teal": ("teal",), "cyan": ("sky",), "sky": ("sapphire",),
  "blue": ("blue",), "indigo": ("lavender",), "purple": ("mauve",), "pink": ("pink",),
  "rose": ("maroon",),
  "bg_sunk": ("bar", "mantle"), "bg": ("base",), "surface_1": ("surface0",),
  "surface_2": ("surface1",), "surface_3": ("surface2",), "border": ("overlay0",),
  "fg": ("text",), "fg_dim": ("subtext0",), "fg_mute": ("overlay1",), "fg_faint": ("overlay0",),
  "on_accent": ("crust",), "accent": ("peach",), "ok": ("green",), "warn": ("yellow",),
  "error": ("red",), "info": ("sapphire",), "muted": ("overlay1",),
}

# Any of these in a file makes it a Catppuccin file, whose `sky` is our cyan.
_CATPPUCCIN_ONLY = frozenset((
  "rosewater", "flamingo", "mauve", "maroon", "peach", "sapphire", "lavender", "text",
  "subtext1", "subtext0", "overlay2", "overlay1", "overlay0", "surface2", "surface1",
  "surface0", "base", "mantle", "crust", "bar"))


def _configured():
  """The `palette` config key, re-read only when the config file changes."""
  from . import config
  try:
    cfg = config.path()
    st = os.stat(cfg)
  except OSError:
    return None
  key = (cfg, st.st_ino, st.st_mtime_ns, st.st_size)
  if key not in _conf:
    _conf.clear()
    _conf[key] = config.load(cfg).get_str("palette")
  return _conf[key]


def huemax_path():
  """Where the current huemax theme's palette lives. A relative XDG_STATE_HOME is invalid by
  the XDG spec, so it is ignored, as huemax does."""
  state = os.environ.get("XDG_STATE_HOME", "")
  if not os.path.isabs(state):
    state = os.path.join(os.path.expanduser("~"), ".local", "state")
  return os.path.join(state, "huemax", "current", "palette.env")


def palette_path():
  """The palette file in use, or None for the built-in one. A file that is set but not
  readable means the built-in palette, not the huemax one."""
  path = os.environ.get("SWD_PALETTE") or _configured()
  path = os.path.expanduser(path) if path else huemax_path()
  return path if os.path.isfile(path) and os.access(path, os.R_OK) else None


def _unquote(v):
  v = v.strip()
  if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
    return v[1:-1].strip()
  return v


def _parse(text):
  """({name: '#rrggbb'}, mode or None)"""
  out, mode = {}, None
  for line in text.split("\n"):
    k, sep, v = line.partition("=")
    k = k.strip()
    if not sep or not _KEY.match(k):
      continue
    v = _unquote(v).split(None, 1)
    v = _unquote(v[0]) if v else ""
    if k == "mode":
      if v in ("dark", "light"):
        mode = v
    elif _HEX.match(v):
      out[k] = v
  return out, mode


def _merge(names):
  ours, catp = dict(names), dict(names)
  if _CATPPUCCIN_ONLY.intersection(names):
    ours.pop("sky", None)
  else:
    catp.pop("sky", None)
  out = {}
  for name in BUILTIN:
    if name in ours:
      out[name] = ours[name]
      continue
    out[name] = next((catp[c] for c in FROM_CATPPUCCIN.get(name, ()) if c in catp), BUILTIN[name])
  return out


def _read():
  """(names, mode) for the active palette, cached on the file's identity."""
  path = palette_path()
  if path is None:
    return _merge({}), "dark"
  try:
    st = os.stat(path)
    key = (path, st.st_ino, st.st_mtime_ns, st.st_size)
    if key not in _cache:
      with open(path, "r", encoding="utf-8", errors="replace") as f:
        names, mode = _parse(f.read())
      _cache.clear()
      _cache[key] = (_merge(names), mode or "dark")
    names, mode = _cache[key]
    return dict(names), mode
  except OSError:
    return _merge({}), "dark"


def load():
  """hue or role -> '#rrggbb' for the active palette."""
  return _read()[0]


def mode():
  """'dark' or 'light' as the palette file declares it; dark by default."""
  return _read()[1]


def hex(name):
  return load().get(name)


def rgb(name):
  h = hex(name)
  if h is None:
    return None
  return int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)


def fg(name):
  c = rgb(name)
  return "\x1b[39m" if c is None else "\x1b[38;2;%d;%d;%dm" % c


def bg(name):
  c = rgb(name)
  return "\x1b[49m" if c is None else "\x1b[48;2;%d;%d;%dm" % c


def tmux_fg(name):
  return "#[fg=%s]" % (hex(name) or "default")


def tmux_bg(name):
  return "#[bg=%s]" % (hex(name) or "default")


def tmux_style(fg_name=None, bg_name=None):
  parts = []
  if fg_name:
    parts.append("fg=" + (hex(fg_name) or "default"))
  if bg_name:
    parts.append("bg=" + (hex(bg_name) or "default"))
  return "#[%s]" % ",".join(parts)
