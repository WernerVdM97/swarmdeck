"""Per-agent JSON state files. One file per agent, replaced atomically."""
import fcntl
import json
import os
import time
from urllib.parse import quote

from . import state

MAX_NAME = 200


def default_state_root():
  base = os.environ.get("XDG_STATE_HOME") or os.path.join(
    os.path.expanduser("~"), ".local", "state")
  return os.path.join(base, "swarmdeck")


def state_root():
  return os.environ.get("SWD_STATE_DIR") or default_state_root()


def agents_dir():
  return os.path.join(state_root(), "agents")


def _stem(agent_id):
  name = quote(str(agent_id), safe="-_.")
  if name.startswith("."):
    name = "%2E" + name[1:]
  if len(name) > MAX_NAME:
    # the full id stays inside the record
    import hashlib  # only long ids pay for it
    name = "h-" + hashlib.sha1(str(agent_id).encode("utf-8")).hexdigest()
  return name


def _filename(agent_id):
  return _stem(agent_id) + ".json"


def _ensure_dir():
  root, d = state_root(), agents_dir()
  made_root = not os.path.isdir(root)
  os.makedirs(d, mode=0o700, exist_ok=True)
  # makedirs applies the umask and leaves existing dirs alone. The root may be
  # shared with something else, so only tighten it when we created it.
  if made_root:
    os.chmod(root, 0o700)
  os.chmod(d, 0o700)
  return d


def save(rec):
  """Write rec atomically. Raises OSError on failure; callers decide how loud."""
  agent_id = rec.get("id")
  if not isinstance(agent_id, str) or not agent_id:
    raise ValueError("record needs a non-empty string id")
  d = _ensure_dir()
  tmp = os.path.join(d, ".%s.tmp" % os.urandom(6).hex())
  fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
  try:
    with os.fdopen(fd, "w", encoding="utf-8") as f:
      json.dump(rec, f, separators=(",", ":"))
    os.replace(tmp, os.path.join(d, _filename(agent_id)))
  except BaseException:
    try:
      os.unlink(tmp)
    except OSError:
      pass
    raise


def _read(path):
  try:
    with open(path, "r", encoding="utf-8") as f:
      data = json.load(f)
  except (OSError, ValueError, RecursionError):
    return None
  if isinstance(data, dict) and "pid" in data:
    pid = state.coerce_pid(data["pid"]) if data["pid"] is not None else None
    if pid is not None:
      data["pid"] = pid
  return data if state.valid_record(data) else None


def load(agent_id):
  rec = _read(os.path.join(agents_dir(), _filename(agent_id)))
  # a hash name could in theory collide with a real id
  return rec if rec is not None and rec["id"] == agent_id else None


def load_all():
  try:
    names = sorted(os.listdir(agents_dir()))
  except OSError:
    return []
  out = []
  for name in names:
    if name.startswith(".") or not name.endswith(".json"):
      continue
    rec = _read(os.path.join(agents_dir(), name))
    if rec is not None:
      out.append(rec)
  return sorted(out, key=lambda r: r["id"])


def delete(agent_id):
  try:
    os.unlink(os.path.join(agents_dir(), _filename(agent_id)))
  except OSError:
    pass


def _lock(d, agent_id, tries=5):
  """Open and flock the agent's lock file; retry when sweep_locks unlinked it
  while we waited (we would hold a lock nobody else can see)."""
  path = os.path.join(d, "." + _stem(agent_id) + ".lock")
  for _ in range(tries):
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
      fcntl.flock(fd, fcntl.LOCK_EX)
      try:
        if os.fstat(fd).st_ino == os.stat(path).st_ino:
          return fd
      except OSError:
        pass
    except BaseException:
      os.close(fd)
      raise
    os.close(fd)
  raise OSError("could not lock agent %r" % agent_id)


def update(agent_id, fn):
  """Locked read-modify-write. fn(rec or None) -> new rec, or None to delete.

  Serialises concurrent hook processes per agent. Only sweep_locks unlinks a
  lock file, and the holder re-checks the path after locking (see _lock).
  """
  fd = _lock(_ensure_dir(), agent_id)
  try:
    new = fn(load(agent_id))
    if new is None:
      delete(agent_id)
    elif new.get("id") != agent_id:
      raise ValueError("update must keep the agent id")
    else:
      save(new)
    return new
  finally:
    os.close(fd)


def sweep_tmp(max_age=3600):
  """Remove leftover .tmp files from crashed writers. Returns how many."""
  d = agents_dir()
  try:
    names = os.listdir(d)
  except OSError:
    return 0
  cutoff = time.time() - max_age
  n = 0
  for name in names:
    if not (name.startswith(".") and name.endswith(".tmp")):
      continue
    p = os.path.join(d, name)
    try:
      if os.stat(p).st_mtime <= cutoff:
        os.unlink(p)
        n += 1
    except OSError:
      pass
  return n


def sweep_locks(max_age=3600):
  """Remove old lock files whose record is gone. Returns how many.

  Unlinks only while holding the lock, so a busy lock stays; a waiter that
  raced us re-checks the path and retries (see _lock).
  """
  d = agents_dir()
  try:
    names = os.listdir(d)
  except OSError:
    return 0
  cutoff = time.time() - max_age
  n = 0
  for name in names:
    if not (name.startswith(".") and name.endswith(".lock")):
      continue
    p = os.path.join(d, name)
    if os.path.exists(os.path.join(d, name[1:-5] + ".json")):
      continue
    try:
      if os.stat(p).st_mtime > cutoff:
        continue
      fd = os.open(p, os.O_RDWR)
    except OSError:
      continue
    try:
      fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
      if not os.path.exists(os.path.join(d, name[1:-5] + ".json")):
        os.unlink(p)
        n += 1
    except OSError:
      pass
    finally:
      os.close(fd)
  return n
