"""Named colours and roles. A palette file is optional; Catppuccin Mocha is built in.

The path comes from $SWD_PALETTE or the `palette` config key. The file is parsed, never
executed: `name=#rrggbb` and `name = "#rrggbb"` lines count, `#` starts a comment line,
`mode=dark|light` is read, anything else is ignored. Roles (spec: bg_sunk, fg, accent, ...)
are taken from the file when present, else derived from its Catppuccin names, else from the
built-in default. A missing or unreadable file means the built-in palette.
"""
import os
import re

RESET = "\x1b[0m"

_KEY = re.compile(r"^[a-z0-9_]+$")
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_cache = {}
_conf = {}

# Catppuccin Mocha, plus `bar`: the flat statusline background (p10k colour 234), not Catppuccin.
BUILTIN = {
  "rosewater": "#f5e0dc", "flamingo": "#f2cdcd", "pink": "#f5c2e7", "mauve": "#cba6f7",
  "red": "#f38ba8", "maroon": "#eba0ac", "peach": "#fab387", "yellow": "#f9e2af",
  "green": "#a6e3a1", "teal": "#94e2d5", "sky": "#89dceb", "sapphire": "#74c7ec",
  "blue": "#89b4fa", "lavender": "#b4befe", "text": "#cdd6f4", "subtext1": "#bac2de",
  "subtext0": "#a6adc8", "overlay2": "#9399b2", "overlay1": "#7f849c", "overlay0": "#6c7086",
  "surface2": "#585b70", "surface1": "#45475a", "surface0": "#313244", "base": "#1e1e2e",
  "mantle": "#181825", "crust": "#11111b", "bar": "#1c1c1c",
}

# role -> the Catppuccin name it comes from
ROLES = {
  "bg_sunk": "mantle", "bg": "base", "surface_1": "surface0", "surface_2": "surface1",
  "surface_3": "surface2", "border": "overlay0", "fg": "text", "fg_dim": "subtext0",
  "fg_mute": "overlay1", "on_accent": "crust", "accent": "peach", "ok": "green",
  "warn": "yellow", "error": "red", "info": "sapphire", "muted": "overlay1",
}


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


def palette_path():
  """The configured palette file, or None when none is set or it is not readable."""
  path = os.environ.get("SWD_PALETTE") or _configured()
  if not path:
    return None
  path = os.path.expanduser(path)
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


def _merge(file_names):
  out = dict(BUILTIN)
  out.update(file_names)
  for role, cat in ROLES.items():
    if role in file_names:
      continue
    out[role] = file_names.get(cat) or BUILTIN[cat]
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
  """name -> '#rrggbb': the palette's names and roles, gaps filled from the built-in one."""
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
