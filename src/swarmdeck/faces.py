"""One face per repo: a species on the Nerd tier, a Greek letter on the plain tier.

Both are assigned the first time a repo is seen and kept in <state root>/faces.json,
so a repo never changes face. A folder outside any git repo gets a face no repo holds
(`pick`), kept on the agent's record (see home.py) and not here. `of` gives an agent's face
to every surface. Reads and writes happen under a lock so concurrent hooks cannot hand the
same face to two repos. Nothing here raises on a state root that cannot be written: the face
is picked in memory and simply not saved.
"""
import fcntl
import json
import os
import tempfile
import zlib
from contextlib import contextmanager

from swarmdeck import store
from swarmdeck.ui import glyphs

NO_REPO_LETTER = "#"
_SPECIES = dict(glyphs.SPECIES)
_POOL = [name for name, _ in glyphs.SPECIES]


def faces_path():
  return os.path.join(store.state_root(), "faces.json")


def _load():
  """(faces, unusable): unusable is True when the file exists but is not a JSON object."""
  unusable = False
  try:
    with open(faces_path(), "r", encoding="utf-8") as f:
      data = json.load(f)
    unusable = not isinstance(data, dict)
  except ValueError:
    data, unusable = None, True
  except OSError:
    data = None
  out = {"species": {}, "greek": {}}
  if not isinstance(data, dict):
    return out, unusable
  for key, valid in (("species", _SPECIES), ("greek", glyphs.GREEK)):
    section = data.get(key)
    if isinstance(section, dict):
      out[key] = {r: v for r, v in section.items() if isinstance(v, str) and v in valid}
  return out, unusable


def _read():
  return _load()[0]


def _ensure_root():
  root = store.state_root()
  made = not os.path.isdir(root)
  os.makedirs(root, mode=0o700, exist_ok=True)
  # The root may be shared with something else: only tighten it when we created it.
  if made:
    os.chmod(root, 0o700)
  return root


def _keep_bad_copy():
  """Save an unusable faces.json as faces.json.bad before it is rewritten."""
  with open(faces_path(), "rb") as src:
    raw = src.read()
  fd = os.open(faces_path() + ".bad", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
  with os.fdopen(fd, "wb") as dst:
    dst.write(raw)


def _write(data):
  root = _ensure_root()
  fd, tmp = tempfile.mkstemp(dir=root, prefix=".faces", suffix=".tmp")
  try:
    with os.fdopen(fd, "w", encoding="utf-8") as f:
      json.dump(data, f, sort_keys=True, separators=(",", ":"))
      f.flush()
      os.fsync(f.fileno())
    os.replace(tmp, faces_path())
  except BaseException:
    try:
      os.unlink(tmp)
    except OSError:
      pass
    raise


@contextmanager
def _locked():
  root = _ensure_root()
  fd = os.open(os.path.join(root, "faces.lock"), os.O_RDWR | os.O_CREAT, 0o600)
  with os.fdopen(fd, "r+") as lock:
    os.fchmod(lock.fileno(), 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX)
    yield


def _least_used(order, taken):
  """First free item of order; once all are taken, the least used (ties by order)."""
  counts = {item: 0 for item in order}
  for v in taken:
    counts[v] += 1
  return min(order, key=lambda item: (counts[item], order.index(item)))


def _pick_greek(repo, taken):
  used = set(taken)
  for ch in repo.lower():
    letter = glyphs.GREEK_SOUNDS.get(ch)
    if letter and letter not in used:
      return letter
  return _least_used(list(glyphs.GREEK), taken)


def _fill(data, repo):
  """Give repo whatever faces it lacks; True when something was added."""
  changed = False
  if repo not in data["species"]:
    data["species"][repo] = _least_used(_POOL, data["species"].values())
    changed = True
  if repo not in data["greek"]:
    data["greek"][repo] = _pick_greek(repo, data["greek"].values())
    changed = True
  return changed


def _assign(repo):
  with _locked():
    data, unusable = _load()
    if _fill(data, repo):
      if unusable:
        _keep_bad_copy()
      _write(data)
    return data


def _lookup(repo, persist=True):
  data = _read()
  if repo in data["species"] and repo in data["greek"]:
    return data
  if not persist:
    _fill(data, repo)
    return data
  try:
    return _assign(repo)
  except OSError:
    data = _read()
    _fill(data, repo)
    return data


def species(repo):
  """Species name for repo; assigns and saves one on first sight.

  No repo gets the first species (robot) without touching the state file, so the first
  real repo can be a robot too.
  """
  if not repo:
    return _POOL[0]
  return _lookup(repo)["species"][repo]


def greek(repo, persist=True):
  """Greek letter for repo. persist=False only peeks: an unseen repo gets the letter it
  would be given, but nothing is saved."""
  if not repo:
    return NO_REPO_LETTER
  return _lookup(repo, persist)["greek"][repo]


def face(repo, tier):
  """The single-cell face for repo on the given tier."""
  if tier not in glyphs.TIERS:
    raise ValueError("unknown tier %r" % (tier,))
  if tier == glyphs.NERD:
    return _SPECIES[species(repo)]
  return greek(repo)


def _free(order, taken, n):
  """Item n of order, or the next one not taken; item n itself once all are."""
  n %= len(order)
  ring = list(order[n:]) + list(order[:n])
  return next((item for item in ring if item not in taken), ring[0])


def pick(key):
  """{"species", "greek"} no repo holds yet, for a key (a folder outside git, or an agent id).
  The same for a key unless a repo takes it, so the caller keeps it. Nothing is saved."""
  data = _read()
  n = zlib.crc32(str(key).encode("utf-8", "surrogatepass"))
  return {"species": _free(_POOL, set(data["species"].values()), n),
          "greek": _free(glyphs.GREEK, set(data["greek"].values()), n)}


def _drawn(picked, tier):
  return _SPECIES[picked["species"]] if tier == glyphs.NERD else picked["greek"]


def free_face(agent_id, tier):
  """A face no repo holds yet, for an agent whose record has none."""
  if tier not in glyphs.TIERS:
    raise ValueError("unknown tier %r" % (tier,))
  return _drawn(pick(agent_id), tier)


def for_agent(repo, agent_id, tier):
  """The repo's face, or a free one for an agent outside any repo."""
  return face(repo, tier) if repo else free_face(agent_id, tier)


def pinned(pin, tier):
  """The face a record's `face` field stands for, or None when it holds none we know."""
  if not isinstance(pin, dict):
    return None
  repo = pin.get("repo")
  if isinstance(repo, str) and repo:
    return face(repo, tier)
  if pin.get("species") in _POOL and pin.get("greek") in glyphs.GREEK:
    return _drawn(pin, tier)
  return None


def of(rec, tier):
  """The face of an agent's record: the one fixed at its first event (home.py). A record from
  before that follows its repo until its next event."""
  repo = rec.get("repo")
  return pinned(rec.get("face"), tier) or for_agent(repo if isinstance(repo, str) else None, rec["id"], tier)
