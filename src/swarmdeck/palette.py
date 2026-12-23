"""Hue and role names (spec 2.3) to hex. A palette file is optional; Catppuccin Mocha is built in.

The path comes from $SWD_PALETTE or the `palette` config key, else huemax's theme for swarmdeck
(`$XDG_STATE_HOME/huemax/apps/swarmdeck/palette.env`), else the current huemax theme
(`huemax/current/palette.env`). The theme for swarmdeck is the dashboard's only (load, hex, rgb):
the tabs and the tile sit in the tmux bar and the reports in a shell, whose backgrounds go with the
current theme, so fg, bg and tmux_* skip it. The file is parsed, never executed:
`name=#rrggbb` and `name = "#rrggbb"` lines count, `#` starts a comment line, `mode=dark|light`
is read, anything else is ignored. A name comes from the file, a role else from the hue it
follows when the file has that, else from the built-in palette. A missing or unreadable file, or
a whole palette in Catppuccin's names, means the built-in palette: other palettes are huemax's to
translate.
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

# role -> the name it follows when the file lacks the role, as in huemax
FOLLOWS = {"accent": "orange", "ok": "green", "warn": "yellow", "error": "red", "info": "cyan",
           "muted": "fg_mute", "on_accent": "bg_sunk"}

HUEMAX_DOCS = ("https://github.com/WernerVdM97/hue-maxxing/blob/main/docs/themes.md"
               "#palettes-from-elsewhere")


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


def huemax_path(*folder):
  """Where huemax keeps the palette of the current theme, or of another folder of its state. A
  relative XDG_STATE_HOME is invalid by the XDG spec, so it is ignored, as huemax does."""
  state = os.environ.get("XDG_STATE_HOME", "")
  if not os.path.isabs(state):
    state = os.path.join(os.path.expanduser("~"), ".local", "state")
  return os.path.join(state, "huemax", *(folder or ("current",)), "palette.env")


def _readable(path):
  return os.path.isfile(path) and os.access(path, os.R_OK)


OWN = "swarmdeck's own huemax theme"


def source(dashboard=True):
  """(what decides the palette, its file or None for the built-in one), for the dashboard or for
  the rest. A file that is set but not readable means the built-in palette, not a huemax one."""
  for name, path in (("SWD_PALETTE", os.environ.get("SWD_PALETTE")), ("the palette setting", _configured())):
    if path:
      path = os.path.expanduser(path)
      return name, path if _readable(path) else None
  own = huemax_path("apps", "swarmdeck")
  if dashboard and _readable(own):
    return OWN, own
  path = huemax_path()
  return ("the current huemax theme", path) if _readable(path) else ("built-in Catppuccin Mocha", None)


def lost_own():
  """The file of swarmdeck's own theme when it is there, cannot be read and so is passed over."""
  own = huemax_path("apps", "swarmdeck")
  if os.environ.get("SWD_PALETTE") or _configured() or _readable(own):
    return None
  return own if os.path.lexists(os.path.dirname(own)) else None


def palette_path():
  """The dashboard's palette file, or None for the built-in palette."""
  return source()[1]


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


def _is_catppuccin(names):
  """A whole palette in Catppuccin's names, by huemax's rule. It is left alone: red, green or sky
  from it on our built-in greys would be neither theme."""
  return {"base", "text"} <= names.keys() and not {"bg", "fg"} <= names.keys()


def _merge(names):
  return {name: names.get(name) or names.get(FOLLOWS.get(name)) or BUILTIN[name]
          for name in BUILTIN}


def _read(dashboard=True):
  """(names, mode, names in the file that are not ours or None for a Catppuccin file) for the
  active palette, cached on the file's identity."""
  path = source(dashboard)[1]
  if path is None:
    return _merge({}), "dark", ()
  try:
    st = os.stat(path)
    key = (path, st.st_ino, st.st_mtime_ns, st.st_size)
    if key not in _cache:
      with open(path, "r", encoding="utf-8", errors="replace") as f:
        names, mode = _parse(f.read())
      for old in [k for k in _cache if k[0] == path]:
        del _cache[old]
      if _is_catppuccin(names):
        _cache[key] = _merge({}), "dark", None
      else:
        _cache[key] = _merge(names), mode or "dark", tuple(n for n in names if n not in BUILTIN)
    names, mode, unknown = _cache[key]
    return dict(names), mode, unknown
  except OSError:
    return _merge({}), "dark", ()


def load():
  """hue or role -> '#rrggbb' for the active palette."""
  return _read()[0]


def mode():
  """'dark' or 'light' as the palette file declares it; dark by default."""
  return _read()[1]


def is_catppuccin():
  """Whether the active file is a Catppuccin palette, so that load() gives the built-in one."""
  return _read()[2] is None


def unknown():
  """The names in the active file that are not ours, in its order."""
  return list(_read()[2] or ())


def hex(name):
  return load().get(name)


def _split(h):
  return None if h is None else (int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16))


def rgb(name):
  return _split(hex(name))


def unset(name):
  """The dashboard's colour where it asks for none: None, the terminal's own, but `name` (fg or bg)
  with a theme of its own, which the terminal's background does not follow."""
  return rgb(name) if source()[0] == OWN else None


def look():
  """Everything a cell's colour depends on. Another value means every cell has to be painted again."""
  return source()[0] == OWN, load()


# What lands on a background that is not the dashboard's

def _rest(name):
  return _read(dashboard=False)[0].get(name)


def fg(name):
  c = _split(_rest(name))
  return "\x1b[39m" if c is None else "\x1b[38;2;%d;%d;%dm" % c


def bg(name):
  c = _split(_rest(name))
  return "\x1b[49m" if c is None else "\x1b[48;2;%d;%d;%dm" % c


def tmux_fg(name):
  return "#[fg=%s]" % (_rest(name) or "default")


def tmux_bg(name):
  return "#[bg=%s]" % (_rest(name) or "default")


def tmux_style(fg_name=None, bg_name=None):
  parts = []
  if fg_name:
    parts.append("fg=" + (_rest(fg_name) or "default"))
  if bg_name:
    parts.append("bg=" + (_rest(bg_name) or "default"))
  return "#[%s]" % ",".join(parts)
