"""The folders pi has run in, for harness.folders(). Seen in pi 1.11.0.

pi keeps one file per session, `<timestamp>_<session id>.jsonl`, whose first line is a header with
the session's `id` and `cwd`:

- by default in `<agent dir>/sessions/--<path>--/`, one folder per launch folder. The name is
  mangled (`/`, `\\` and `:` become `-`), so the path comes from the header. The agent dir is
  $PI_CODING_AGENT_DIR, else `~/.pi/agent`.
- with $PI_CODING_AGENT_SESSION_DIR, or else `sessionDir` in the agent dir's `settings.json`, all
  side by side in that one folder.

Only folder and file names, file times and the header line are used, never a message.
"""
import json
import os
import stat

from .harness import Folder

HEAD = 64 * 1024  # a longer header line is not read
TRIES = 4         # sessions to look at per folder, the newest first
OPEN = 500        # sessions to look at in a folder that holds those of every launch folder


def _path(value):
  """A folder as pi's settings name it, or None: a relative one starts from where pi ran."""
  if not isinstance(value, str):
    return None
  if value == "~" or value.startswith("~/"):
    value = os.path.expanduser("~") + value[1:]
  return value if os.path.isabs(value) else None


def _header(path):
  """(cwd, session id) from the first line of a session file, or None."""
  try:
    with open(path, "rb") as f:
      entry = json.loads(f.readline(HEAD).decode("utf-8", "replace"))
  except (OSError, ValueError, RecursionError):
    return None
  if not isinstance(entry, dict) or entry.get("type") != "session":
    return None
  cwd, sid = entry.get("cwd"), entry.get("id")
  if isinstance(cwd, str) and os.path.isabs(cwd) and isinstance(sid, str) and sid:
    return cwd, sid
  return None


def _sessions(folder):
  """[(mtime, path)] of the session files in a folder, the newest first. Regular files only:
  opening a FIFO would hang."""
  out = []
  try:
    with os.scandir(folder) as it:
      for e in it:
        if e.name.endswith(".jsonl"):
          try:
            st = e.stat()
          except OSError:
            continue
          if stat.S_ISREG(st.st_mode):
            out.append((st.st_mtime, e.path))
  except OSError:
    return []
  return sorted(out, reverse=True)


def _per_folder(root):
  try:
    with os.scandir(root) as it:
      found = [e.path for e in it if e.is_dir()]
  except OSError:
    return
  for folder in found:
    files = _sessions(folder)
    head = next(filter(None, (_header(path) for _, path in files[:TRIES])), None)
    if head:
      yield Folder(head[0], files[0][0], head[1])


def _side_by_side(folder):
  seen = set()
  for mtime, path in _sessions(folder)[:OPEN]:
    head = _header(path)
    if head and head[0] not in seen:
      seen.add(head[0])
      yield Folder(head[0], mtime, head[1])


def _setting(agent):
  try:
    with open(os.path.join(agent, "settings.json"), "rb") as f:
      return json.loads(f.read().decode("utf-8", "replace")).get("sessionDir")
  except (OSError, ValueError, AttributeError, RecursionError):
    return None


def folders():
  agent = _path(os.environ.get("PI_CODING_AGENT_DIR") or "~/.pi/agent")
  own = _path(os.environ.get("PI_CODING_AGENT_SESSION_DIR") or (agent and _setting(agent)))
  # both: the default folder still has what ran before the user chose their own
  out = list(_per_folder(os.path.join(agent, "sessions"))) if agent else []
  return out + (list(_side_by_side(own)) if own else [])
