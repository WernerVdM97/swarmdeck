"""One face per repo: a species on the Nerd tier, a Greek letter on the plain tier.

Both are assigned the first time a repo is seen and kept in <state root>/faces.json, so a repo
only changes face when the user says so (ui/picker.py). A folder outside any git repo gets a face
no repo holds (`pick`), kept on the agent's record (see home.py); one saved here, for the folder
or for the "other" group that covers it, wins over that. `of` gives an agent's face to every
surface. Reads and writes happen under a lock so concurrent hooks cannot hand the same face to
two repos. Nothing that draws a face raises on a state root that cannot be written: the face is
picked in memory and simply not saved.

faces.json: `species` and `greek` ({repo: face}), `set` (the glyph set for new repos; a file
without it is from before the sets), `dirs` ({folder: {"species", "greek"}}), `other` (the group:
{"dirs": [folder], "species", "greek"}) and `hidden` ([folder], left out of the picker). A name
or a section this version does not know stays in the file.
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
KEYS = ("species", "greek")
DEFAULT_SET = glyphs.SETS[0][0]
OTHER = ("other", "")
_SPECIES = dict(glyphs.SPECIES)
_POOL = [name for name, _ in glyphs.SPECIES]
_SETS = {name: [n for n, _ in members] for name, members in glyphs.SETS}
_VALID = {"species": _SPECIES, "greek": glyphs.GREEK}

# What has a face is named by a ref: ("repo", name), ("dir", path) or OTHER


def faces_path():
  return os.path.join(store.state_root(), "faces.json")


def _dict(v):
  return dict(v) if isinstance(v, dict) else {}


def _paths(v):
  return [p for p in v if isinstance(p, str) and os.path.isabs(p)] if isinstance(v, list) else []


def _load():
  """(faces, unusable): unusable is True when the file exists but is not a JSON object."""
  unusable = False
  try:
    with open(faces_path(), "r", encoding="utf-8") as f:
      data = json.load(f)
    unusable = not isinstance(data, dict)
  except (ValueError, RecursionError):
    data, unusable = None, True
  except OSError:
    data = None
  out = data if isinstance(data, dict) else {"set": DEFAULT_SET}
  for key in KEYS:
    out[key] = {r: v for r, v in _dict(out.get(key)).items() if isinstance(v, str)}
  out["dirs"] = {p: dict(v) for p, v in _dict(out.get("dirs")).items() if os.path.isabs(p) and isinstance(v, dict)}
  out["other"] = _dict(out.get("other"))
  out["other"]["dirs"] = _paths(out["other"].get("dirs"))
  out["hidden"] = _paths(out.get("hidden"))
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
  data = {k: v for k, v in data.items() if v or k in KEYS}
  if not _dict(data.get("other")).get("dirs"):
    data.pop("other", None)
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


@contextmanager
def _changing():
  """The faces, to change in place; saved afterwards when they did. Raises OSError."""
  with _locked():
    data, unusable = _load()
    before = json.dumps(data, sort_keys=True)
    yield data
    if json.dumps(data, sort_keys=True) == before:
      return
    if unusable:
      _keep_bad_copy()
    _write(data)


# ---------- who holds what ----------

def _known(face):
  """The parts of a saved face that this version can draw."""
  return {k: v for k, v in face.items() if k in KEYS and isinstance(v, str) and v in _VALID[k]}


def _saved(data):
  """{ref: {"species", "greek"}} for everything with a face of its own; a part it lacks is left out."""
  out = {}
  for key in KEYS:
    for repo, v in data[key].items():
      if v in _VALID[key]:
        out.setdefault(("repo", repo), {})[key] = v
  out.update((("dir", path), _known(face)) for path, face in data["dirs"].items())
  if data["other"]["dirs"]:
    out[OTHER] = _known(data["other"])
  return out


def _taken(data, key):
  return [face[key] for face in _saved(data).values() if key in face]


def _put(data, ref, face):
  kind, name = ref
  if kind == "repo":
    for key, v in face.items():
      data[key][name] = v
  else:
    (data["dirs"].setdefault(name, {}) if kind == "dir" else data["other"]).update(face)


# ---------- dealing ----------

def _least_used(order, taken):
  """First free item of order; once all are taken, the least used (ties by order). What is
  taken but not in order counts for nothing."""
  counts = {item: 0 for item in order}
  for v in taken:
    if v in counts:
      counts[v] += 1
  return min(order, key=lambda item: (counts[item], order.index(item)))


def _chosen(data):
  name = data.get("set")
  return name if isinstance(name, str) and name in _SETS else DEFAULT_SET


def _pools(data):
  """The names of the chosen set, then those of the others."""
  first = _chosen(data)
  return [_SETS[first]] + [names for name, names in _SETS.items() if name != first]


def _next_species(pools, taken):
  """A free one, from the first pool that has any; a repeat from the first pool once none has."""
  used = set(taken)
  return next((n for pool in pools for n in pool if n not in used), None) or _least_used(pools[0], taken)


def _pick_greek(name, taken):
  used = set(taken)
  for ch in name.lower():
    letter = glyphs.GREEK_SOUNDS.get(ch)
    if letter and letter not in used:
      return letter
  return _least_used(list(glyphs.GREEK), taken)


def _dealt(data, key, name, taken):
  return _next_species(_pools(data), taken) if key == "species" else _pick_greek(name, taken)


def _fill(data, repo):
  """Give repo whatever faces it lacks; True when something was added."""
  lacks = [key for key in KEYS if data[key].get(repo) not in _VALID[key]]
  for key in lacks:
    data[key][repo] = _dealt(data, key, repo, _taken(data, key))
  return bool(lacks)


def _assign(repo):
  with _changing() as data:
    _fill(data, repo)
  return data


def _lookup(repo, persist=True):
  data = _read()
  if all(data[key].get(repo) in _VALID[key] for key in KEYS):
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


def _tier(tier):
  if tier not in glyphs.TIERS:
    raise ValueError("unknown tier %r" % (tier,))
  return tier


def face(repo, tier):
  """The single-cell face for repo on the given tier."""
  if _tier(tier) == glyphs.NERD:
    return _SPECIES[species(repo)]
  return greek(repo)


# ---------- folders outside git ----------

def _ring(order, n):
  n %= len(order)
  return list(order[n:]) + list(order[:n])


def _free(order, taken, n):
  """Item n of order, or the next one not taken; item n itself once all are."""
  ring = _ring(order, n)
  return next((item for item in ring if item not in taken), ring[0])


def _crc(key):
  return zlib.crc32(str(key).encode("utf-8", "surrogatepass"))


def _pick(data, key):
  n, used = _crc(key), {k: set(_taken(data, k)) for k in KEYS}
  pools = _pools(data)
  if _chosen(data) == DEFAULT_SET:
    pools = [list(glyphs.ORIGINAL)] + pools  # what a folder got before the sets
  pool = next((p for p in pools if not used["species"].issuperset(p)), pools[0])
  return {"species": _free(pool, used["species"], n), "greek": _free(glyphs.GREEK, used["greek"], n)}


def pick(key):
  """{"species", "greek"} nothing holds yet, for a key (a folder outside git, or an agent id).
  The same for a key unless a repo takes it, so the caller keeps it. Nothing is saved."""
  return _pick(_read(), key)


def _under(path, root):
  return path == root or path.startswith(root.rstrip("/") + "/")


def _covering(data, path):
  """The ref that gives a folder outside git its face, or None when nothing saved does."""
  if any(_under(path, root) for root in data["other"]["dirs"]):
    return OTHER
  return ("dir", path) if path in data["dirs"] else None


def folder(path, pin=None, data=None):
  """The face of a folder outside git: the saved one, then `pin` (what an agent there has on its
  record), then a pick."""
  data = _read() if data is None else data
  ref = _covering(data, path)
  got = dict(_known(_dict(pin)), **(_saved(data)[ref] if ref else {}))
  return got if len(got) == len(KEYS) else dict(_pick(data, path), **got)


def drawn(picked, tier):
  return _SPECIES[picked["species"]] if _tier(tier) == glyphs.NERD else picked["greek"]


def free_face(agent_id, tier):
  """A face no repo holds yet, for an agent whose record has none."""
  return drawn(pick(agent_id), tier)


def for_agent(repo, agent_id, tier):
  """The repo's face, or a free one for an agent outside any repo."""
  return face(repo, tier) if repo else free_face(agent_id, tier)


def pinned(pin, tier, home=None):
  """The face a record's `face` field stands for, or None when it holds none we know. home: the
  folder on the same record."""
  if not isinstance(pin, dict):
    return None
  repo = pin.get("repo")
  if isinstance(repo, str) and repo:
    return face(repo, tier)
  if len(_known(pin)) < len(KEYS):
    return None
  return drawn(folder(home, pin) if isinstance(home, str) and home else pin, tier)


def of(rec, tier):
  """The face of an agent's record: the one fixed at its first event (home.py). A record from
  before that follows its repo until its next event."""
  repo = rec.get("repo")
  return (pinned(rec.get("face"), tier, rec.get("home"))
          or for_agent(repo if isinstance(repo, str) else None, rec["id"], tier))


# ---------- what the picker does; everything that saves may raise OSError ----------

class Book(object):
  """faces.json as it is now."""

  def __init__(self, data=None):
    data = _read() if data is None else data
    self.data = data
    self.saved = _saved(data)
    self.set = _chosen(data)
    self.hidden = set(data["hidden"])
    self.others = sorted(data["other"]["dirs"])

  def grouped(self, path):
    return _covering(self.data, path) == OTHER

  def auto(self, ref, key, name):
    """What dealing would give ref now if it had nothing."""
    return _dealt(self.data, key, name, [f[key] for r, f in self.saved.items() if r != ref and key in f])

  def free(self, key):
    """Whether anything is left that nobody holds."""
    return not set(_taken(self.data, key)).issuperset(_POOL if key == "species" else glyphs.GREEK)


def from_before_the_sets():
  """Whether faces.json was written by a version that knew the first eight only."""
  return "set" not in _read()


def settle(folders):
  """Bring a faces.json from before the sets up to date without changing any face. folders:
  [(path, pin)] outside git where agents have run. They keep what an agent there has on its
  record, else what the old rule gave them: it ran out of free ones at eight, the new one does
  not."""
  with _changing() as data:
    if "set" in data:
      return
    data["set"] = DEFAULT_SET
    used = set(data["species"].values())
    if used.issuperset(glyphs.ORIGINAL):
      for path, pin in folders:
        data["dirs"].setdefault(path, _known(_dict(pin)) or {"species": _free(glyphs.ORIGINAL, used, _crc(path))})


def adopt(refs):
  """Save a face for each of refs that has none, in order. refs: [(ref, pin)], where pin is what an
  agent there has on its record."""
  book = Book()
  if all(len(book.saved.get(ref, ())) == len(KEYS) for ref, _ in refs):
    return
  with _changing() as data:
    for ref, pin in refs:
      if ref[0] == "repo":
        _fill(data, ref[1])
      elif len(_known(data["dirs"].get(ref[1], {}))) < len(KEYS):
        _put(data, ref, folder(ref[1], pin, data))


def choose(ref, picked):
  """The user's own pick, in use elsewhere or not. picked: {"species", "greek"} or one of them."""
  with _changing() as data:
    _put(data, ref, _known(picked))


def choose_set(name):
  """The set that new repos get their glyph from first."""
  if name not in _SETS:
    raise ValueError("unknown set %r" % (name,))
  with _changing() as data:
    data["set"] = name


def _redealt(data, refs, key):
  """{ref: face} for refs, the important ones first, as if dealt again. As many as the chosen set
  has room for get one from it; whoever already holds a fitting one that is still free keeps it."""
  saved = _saved(data)
  pools = _pools(data) if key == "species" else [list(glyphs.GREEK)]
  room, out, used = len(pools[0]), {}, set()
  for i, ref in enumerate(refs):
    v = saved.get(ref, {}).get(key)
    if v and v not in used and (v in pools[0]) == (i < room):
      out[ref] = v
      used.add(v)
  for ref in refs:
    if ref not in out:
      name = os.path.basename(ref[1]) or ref[0]
      out[ref] = _dealt(data, key, name, list(out.values()))
  return out


def _everyone(data, refs):
  return list(refs) + sorted(r for r in _saved(data) if r not in refs)


def plan_deal(refs, key):
  """(how many faces a deal changes, how many stay) without doing it."""
  data = _read()
  new, saved = _redealt(data, _everyone(data, refs), key), _saved(data)
  changes = sum(1 for ref, v in new.items() if saved.get(ref, {}).get(key) != v)
  return changes, len(new) - changes


def deal(refs, key):
  """Deal faces again, to refs first (in order of importance) and then to everything else saved."""
  with _changing() as data:
    for ref, v in _redealt(data, _everyone(data, refs), key).items():
      _put(data, ref, {key: v})


def hide(path, on=True):
  """Leave a folder out of the picker, or bring it back. Its agents keep their face."""
  with _changing() as data:
    data["hidden"] = sorted(set(data["hidden"]) - {path} | ({path} if on else set()))


def group(path):
  """Put a folder and everything outside git below it into the "other" group."""
  with _changing() as data:
    other = data["other"]
    if len(_saved(data).get(OTHER, ())) < len(KEYS):
      other.update(dict(_pick(data, OTHER[0]), **_known(other)))
    if _covering(data, path) != OTHER:
      other["dirs"] = sorted([p for p in other["dirs"] if not _under(p, path)] + [path])


def ungroup(path):
  """Take a folder out of the group again; what is below it gets its own faces back."""
  with _changing() as data:
    data["other"]["dirs"] = [p for p in data["other"]["dirs"] if p != path]
