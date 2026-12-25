"""Settings file: ~/.config/swarmdeck/swarmdeck.conf (override with SWD_CONFIG).

Plain KEY=value lines, `#` comment lines, parsed and never executed (like mode.env).
There are no inline comments: everything after the first `=` is the value, `#` included.
Keys are case-insensitive (lower-cased); a UTF-8 BOM is ignored.
A line that is not KEY=value is skipped; nothing here raises. Unknown keys are kept in
Settings.raw. A value that does not fit its getter's type falls back to the default.

Alert keys (default in brackets):
  alerts          master switch for every alert (1)
  alert_waiting   alert on a transition into waiting (1)
  alert_done      alert on done, see alert_done_min (1)
  alert_done_min  seconds a run must exceed for a done alert (30)
  alert_error     alert on error (1)
  alert_quiet     alert when an agent goes quiet (0)
  alert_subagents alert for a subagent's own waiting or error (0)
  alert_soft      while looking at the pane, a status message only (1, spec D6)
  alert_banner    OSC banner through tmux passthrough (1)
  alert_bell      BEL to the pane (1)
  alert_osc       banner flavour: 9, 777 or both (9; iTerm2 shows only OSC 9)
  alert_max_age   seconds after which a late transition no longer alerts (120)

Estimator keys (estimator.py):
  estimator          progress estimator on (1) or off (0, the default: zero token cost)
  estimator_cap      hard spend cap in USD per local day; past it the estimator pauses (0.05)
  estimator_model    model alias handed to `claude -p --model`, for Claude sessions (haiku)
  estimator_model_pi model handed to `pi -p --model`, for pi sessions; its provider gets their
                     text (openrouter/deepseek/deepseek-v4.1-flash)
  estimator_ticks    tool calls between grades (5)
  estimator_minutes  minutes between grades while running (2)

Dashboard keys:
  palette        path to a palette file (see palette.py); empty uses swarmdeck's own or the current huemax
                 theme, else the built-in Catppuccin Mocha ("")
  jira_projects  comma list of Jira project keys ("AB,CD") that count as a key; empty
                 takes any KEY-123, so free text such as UTF-8 can show up ("")
  jira_url       your Jira site, "https://<your-site>.atlassian.net", as in lidless; empty
                 shows a key without a link ("")
"""
import fcntl
import math
import os
import re

DEFAULTS = {
  "alerts": "1",
  "alert_waiting": "1",
  "alert_done": "1",
  "alert_done_min": "30",
  "alert_error": "1",
  "alert_quiet": "0",
  "alert_subagents": "0",
  "alert_soft": "1",
  "alert_banner": "1",
  "alert_bell": "1",
  "alert_osc": "9",
  "alert_max_age": "120",
  "estimator": "0",
  "estimator_cap": "0.05",
  "estimator_model": "haiku",
  "estimator_model_pi": "openrouter/deepseek/deepseek-v4.1-flash",
  "estimator_ticks": "5",
  "estimator_minutes": "2",
  "palette": "",
  "jira_projects": "",
  "jira_url": "",
}

_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_TRUE = frozenset(["1", "true", "yes", "on"])
_FALSE = frozenset(["0", "false", "no", "off"])


def default_path():
  base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
  return os.path.join(base, "swarmdeck", "swarmdeck.conf")


def path():
  return os.environ.get("SWD_CONFIG") or default_path()


def parse(text):
  """{key: value} from file text; bad lines are skipped, the last duplicate wins."""
  out = {}
  if not isinstance(text, str):
    return out
  for line in text.splitlines():
    line = line.strip()
    if not line or line.startswith("#"):
      continue
    key, eq, val = line.partition("=")
    key = key.strip().lower()
    if not eq or not _KEY.match(key):
      continue
    val = val.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
      val = val[1:-1]
    out[key] = val
  return out


class Settings(object):
  """Typed read access; a missing or malformed value gives the default."""

  def __init__(self, values=None):
    self.raw = dict(values or {})

  def _typed(self, key, default, conv):
    for v in (self.raw.get(key), default, DEFAULTS.get(key)):
      if v is None:
        continue
      try:
        got = conv(v)
      except (ValueError, TypeError, OverflowError):
        got = None
      if got is not None:
        return got
    return None

  def get_str(self, key, default=None):
    v = self.raw.get(key)
    if v is not None:
      return v
    return default if default is not None else DEFAULTS.get(key)

  def get_bool(self, key, default=None):
    def conv(v):
      if isinstance(v, bool):
        return v
      s = str(v).strip().lower()
      return True if s in _TRUE else False if s in _FALSE else None
    return self._typed(key, default, conv)

  def get_int(self, key, default=None):
    def conv(v):
      if isinstance(v, bool):
        return None
      return int(str(v).strip())
    return self._typed(key, default, conv)

  def get_float(self, key, default=None):
    def conv(v):
      if isinstance(v, bool):
        return None
      f = float(str(v).strip())
      return f if math.isfinite(f) else None
    return self._typed(key, default, conv)


def load(file=None):
  """Settings from the file; a missing or unreadable file is just defaults."""
  try:
    with open(file or path(), "r", encoding="utf-8-sig", errors="replace") as f:
      text = f.read()
  except (OSError, ValueError):
    return Settings()
  return Settings(parse(text))


def unknown_keys(file=None):
  """[(line number, key)] for each KEY=value line whose key is not in DEFAULTS; a missing or
  unreadable file has none."""
  try:
    with open(file or path(), "r", encoding="utf-8-sig", errors="replace") as f:
      lines = f.read().splitlines()
  except (OSError, ValueError):
    return []
  out = []
  for n, line in enumerate(lines, 1):
    for key in parse(line):
      if key not in DEFAULTS:
        out.append((n, key))
  return out


def _text(value):
  if isinstance(value, bool):
    return "1" if value else "0"
  text = str(value)
  if "\n" in text or "\r" in text or len(text.splitlines()) > 1:  # splitlines also breaks on \x0b, \x1c, \u2028
    raise ValueError("a setting value is one line")
  return text


def set(key, value):
  """Write key=value to the settings file, in place of the key's line (the last one when
  it repeats) or appended; comments and other lines stay. Atomic: a temp file beside the
  real target (a symlink is followed), synced, then renamed. Raises ValueError for a bad
  key or value and OSError when the file cannot be read or written; the old file is
  untouched either way (only a missing file counts as empty). Concurrent writers are
  serialised, so two toggles never lose one another's change."""
  key = str(key).strip().lower()
  if not _KEY.match(key):
    raise ValueError("bad setting name %r" % (key,))
  line = "%s=%s" % (key, _text(value))
  target = os.path.realpath(path())
  folder = os.path.dirname(target)
  os.makedirs(folder, mode=0o700, exist_ok=True)
  # flock on the folder, not a lock file: nothing is left beside a symlinked config
  lock = os.open(folder, os.O_RDONLY)
  try:
    fcntl.flock(lock, fcntl.LOCK_EX)
    _replace_line(target, folder, key, line)
  finally:
    os.close(lock)


def _replace_line(target, folder, key, line):
  try:
    with open(target, "r", encoding="utf-8-sig", errors="replace") as f:
      lines = f.read().splitlines()
    mode = os.stat(target).st_mode & 0o777
  except FileNotFoundError:
    lines, mode = [], 0o600
  at = [i for i, l in enumerate(lines) if parse(l).get(key) is not None]
  if at:
    lines[at[-1]] = line
    for i in reversed(at[:-1]):
      del lines[i]
  else:
    lines.append(line)
  tmp = os.path.join(folder, ".%s.%s.tmp" % (os.path.basename(target), os.urandom(4).hex()))
  fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
  try:
    with os.fdopen(fd, "w", encoding="utf-8") as f:
      f.write("\n".join(lines) + "\n")
      f.flush()
      os.fsync(f.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, target)
  except BaseException:
    try:
      os.unlink(tmp)
    except OSError:
      pass
    raise
