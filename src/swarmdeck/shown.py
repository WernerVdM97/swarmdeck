"""The agent records as swd shows them: in tmux, the roll-up file, `swd ls` and the dashboard.

What time or the user decides is worked out here and never stored on a record:

- agents whose prompt cache has run out are marked cold (see state.mark_cold)
- background sessions the user removed from the dashboard are left out. `<state>/hidden.json`
  holds {"<source>:<bg>": when}. A mark only hides, nothing is stopped or deleted, and it falls
  when the session starts working or needs the user after that time (the record's `active_at`)

Read on every publish, so this module imports nothing heavy.
"""
import contextlib
import fcntl
import json
import os
import time

from . import state, store

FACTS_FILE = "facts.json"
MAX_FACTS = 256 * 1024
HIDDEN_FILE = "hidden.json"
MAX_HIDDEN = 500


def _read(path):
  try:
    with open(path, "rb") as f:
      d = json.loads(f.read(MAX_FACTS))
  except (OSError, ValueError, RecursionError):
    return {}
  return d if isinstance(d, dict) else {}


def facts_path():
  return os.path.join(store.state_root(), FACTS_FILE)


def load_facts():
  """The statusline facts file as a dict, {} when there is none."""
  return _read(facts_path())


def hidden_path():
  return os.path.join(store.state_root(), HIDDEN_FILE)


def _marks():
  return {k: v for k, v in _read(hidden_path()).items() if state.finite_number(v)}


def _key(rec):
  return "%s:%s" % (rec.get("source") or "", rec["bg"]) if rec.get("bg") else None


@contextlib.contextmanager
def _changing():
  """The marks, to change in place; saved afterwards when they did."""
  store._ensure_dir()
  fd = os.open(os.path.join(store.state_root(), ".hidden.lock"), os.O_RDWR | os.O_CREAT, 0o600)
  try:
    fcntl.flock(fd, fcntl.LOCK_EX)
    marks = _marks()
    old = dict(marks)
    yield marks
    if marks == old:
      return
    keep = dict(sorted(marks.items(), key=lambda kv: kv[1])[-MAX_HIDDEN:])
    tmp = "%s.%d.tmp" % (hidden_path(), os.getpid())
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
      json.dump(keep, f, separators=(",", ":"))
    os.replace(tmp, hidden_path())
  finally:
    os.close(fd)


def hide(rec, now=None):
  """Leave a background session out until it is active again. Raises OSError."""
  with _changing() as marks:
    marks[_key(rec)] = time.time() if now is None else now


def _later(rec, mark):
  at = rec.get("active_at")
  return state.finite_number(at) and at > mark


def is_hidden(rec):
  """Whether this session is marked and has not been active itself since."""
  mark = _marks().get(_key(rec))
  return mark is not None and not _later(rec, mark)


def _back(records, marks):
  """The keys of marked sessions that are active again, or whose subagent needs the user."""
  return {_key(top) for top, subs in state._families(records) if _key(top) in marks and any(
    _later(r, marks[_key(top)]) for r in [top] + [s for s in subs if s["state"] in state._BUBBLE])}


def prune(records):
  """Drop the marks of sessions that are active again, so that they stay when they exit."""
  if not _back(records, _marks()):
    return
  try:
    with _changing() as marks:
      for key in _back(records, marks):
        del marks[key]
  except OSError:
    pass


def visible(records):
  """The records without the hidden sessions and their subagents."""
  marks = _marks()
  if not marks:
    return records
  back, gone = _back(records, marks), set()
  for top, subs in state._families(records):
    if _key(top) in marks and _key(top) not in back:
      gone.update(r["id"] for r in [top] + subs)
  return [r for r in records if r["id"] not in gone] if gone else records


def shown(records, now=None):
  return state.mark_cold(visible(records), load_facts().get("cache"), time.time() if now is None else now)
