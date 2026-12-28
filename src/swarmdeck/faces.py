"""One face per repo: a species on the Nerd tier, a Greek letter on the plain tier.

Both are assigned the first time a repo is seen and kept in <state root>/faces2.json, so a repo
only changes face when the user says so (ui/picker.py). A folder outside any git repo gets one at
its first agent (`give`, see home.py), or shares that of the "other" group when that covers it.
`of` gives an agent's face to every surface. Reads and writes happen under a lock so concurrent
hooks cannot hand the same face to two repos. Nothing that draws a face raises on a state root
that cannot be written: the face is picked in memory and simply not saved.

faces2.json: `species` and `greek` ({repo: face}), `set` (the glyph set for new repos; missing
until the folders of a faces.json are carried over, see `settle`), `dirs` ({folder: {"species",
"greek"}}), `other` (the group: {"dirs": [folder], "species", "greek"}), `hidden` ([folder], left
out of the picker) and `undo` (what the last deal changed). What this version does not know stays
in the file as it is; a repo with a glyph from a later version is drawn with a stand-in.

faces.json is the file from before the glyph sets, and only read. A process of that time that
still runs rewrites it, without what it does not know, so nothing new may be in it. Repos that
are only there have the face it says.
"""
import copy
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
  return os.path.join(store.state_root(), "faces2.json")


def old_path():
  return os.path.join(store.state_root(), "faces.json")


def _dict(v):
  return v if isinstance(v, dict) else {}


def _paths(v):
  return [p for p in v if isinstance(p, str) and os.path.isabs(p)] if isinstance(v, list) else []


def _ok(key, v):
  return isinstance(v, str) and v in _VALID[key]


def _object(path):
  """(the JSON object in a file or None, whether the file is there but holds none)."""
  try:
    with open(path, "r", encoding="utf-8") as f:
      data = json.load(f)
  except (ValueError, RecursionError):
    return None, True
  except OSError:
    return None, False
  return (data, False) if isinstance(data, dict) else (None, True)


def _load():
  """(faces, lossy): lossy is True when the file holds something that a write cannot keep."""
  data, lossy = _object(faces_path())
  old = _object(old_path())[0]
  if data is None:
    data = {"set": DEFAULT_SET} if old is None or lossy else {}
  for name, kind in (("species", dict), ("greek", dict), ("dirs", dict), ("other", dict), ("hidden", list)):
    if not isinstance(data.setdefault(name, kind()), kind):
      data[name], lossy = kind(), True
  if not isinstance(data["other"].get("dirs", []), list):
    del data["other"]["dirs"]
    lossy = True
  for key in KEYS:
    for repo, v in _dict(_dict(old).get(key)).items():
      if _ok(key, v):
        data[key].setdefault(repo, v)
  return data, lossy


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
  """Save the file as it is before a write that loses something in it."""
  with open(faces_path(), "rb") as src:
    raw = src.read()
  fd = os.open(faces_path() + ".bad", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
  with os.fdopen(fd, "wb") as dst:
    dst.write(raw)


def _write(data):
  data = {k: v for k, v in data.items() if v or k not in ("dirs", "other", "hidden")}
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
    data, lossy = _load()
    before = json.dumps(data, sort_keys=True)
    yield data
    if json.dumps(data, sort_keys=True) == before:
      return
    if lossy:
      _keep_bad_copy()
    _write(data)


# ---------- who holds what ----------

def _known(face):
  """The parts of a saved face that this version can draw."""
  return {k: v for k, v in _dict(face).items() if k in KEYS and _ok(k, v)}


def _roots(data):
  """The folders the "other" group covers."""
  return _paths(data["other"].get("dirs"))


def _raw(data, ref):
  """What is saved for ref, known or not; None for a part whose value cannot even hold one."""
  kind, name = ref
  if kind == "repo":
    return {key: data[key][name] for key in KEYS if name in data[key]}
  face = data["dirs"].get(name, {}) if kind == "dir" else data["other"]
  return {k: face[k] for k in KEYS if k in face} if isinstance(face, dict) else dict.fromkeys(KEYS)


def _unknown(data, ref, key):
  """Whether a later version gave ref a face that this one does not know."""
  raw = _raw(data, ref)
  return key in raw and not _ok(key, raw[key])


def _saved(data):
  """{ref: {"species", "greek"}} for everything with a face of its own; a part it lacks is left out.
  A part this version does not know is a stand-in: free, and the same one every time."""
  refs = [("repo", repo) for repo in {**data["species"], **data["greek"]}]
  refs += [("dir", path) for path in data["dirs"] if os.path.isabs(path)] + ([OTHER] if _roots(data) else [])
  out = {ref: _known(_raw(data, ref)) for ref in refs}
  for ref, key in sorted((ref, key) for ref in refs for key in KEYS if _unknown(data, ref, key)):
    used = {face[key] for face in out.values() if key in face}
    out[ref][key] = _free(_POOL if key == "species" else glyphs.GREEK, used, _crc(ref[1]))
  return out


def _taken(data, key):
  return [face[key] for face in _saved(data).values() if key in face]


def _put(data, ref, face):
  kind, name = ref
  if not face:
    return
  if kind == "repo":
    for key, v in face.items():
      data[key][name] = v
    return
  if kind == "dir" and not isinstance(data["dirs"].get(name), dict):
    data["dirs"][name] = {}
  (data["dirs"][name] if kind == "dir" else data["other"]).update(face)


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
  lacks = [key for key in KEYS if repo not in data[key]]
  for key in lacks:
    data[key][repo] = _dealt(data, key, repo, _taken(data, key))
  return bool(lacks)


def _lookup(repo, persist=True):
  """{"species", "greek"} of a repo."""
  data = _read()
  if _fill(data, repo) and persist:
    try:
      with _changing() as data:
        _fill(data, repo)
    except OSError:
      data = _read()
      _fill(data, repo)
  return _saved(data)[("repo", repo)]


def species(repo, persist=True):
  """Species name for repo; assigns and saves one on first sight, unless persist is False (see `greek`).

  No repo gets the first species (robot) without touching the state file, so the first
  real repo can be a robot too.
  """
  if not repo:
    return _POOL[0]
  return _lookup(repo, persist)["species"]


def greek(repo, persist=True):
  """Greek letter for repo. persist=False only peeks: an unseen repo gets the letter it
  would be given, but nothing is saved."""
  if not repo:
    return NO_REPO_LETTER
  return _lookup(repo, persist)["greek"]


def saved():
  """{repo: {tier: face}} of the repos that have one. Gives none out."""
  key = {glyphs.NERD: "species", glyphs.PLAIN: "greek"}
  return {ref[1]: {tier: drawn(face, tier) for tier in glyphs.TIERS if key[tier] in face}
          for ref, face in _saved(_read()).items() if ref[0] == "repo"}


def _tier(tier):
  if tier not in glyphs.TIERS:
    raise ValueError("unknown tier %r" % (tier,))
  return tier


def face(repo, tier, persist=True):
  """The single-cell face for repo on the given tier."""
  if _tier(tier) == glyphs.NERD:
    return _SPECIES[species(repo, persist)]
  return greek(repo, persist)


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


def _pick(data, key, held=()):
  """held: faces in use that are not saved."""
  n, used = _crc(key), {k: set(_taken(data, k)) | {face[k] for face in map(_known, held) if k in face} for k in KEYS}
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
  if any(_under(path, root) for root in _roots(data)):
    return OTHER
  return ("dir", path) if path in data["dirs"] else None


def _has(data, path, pin=None):
  """What a folder outside git has for a face, maybe only a part or nothing: the saved one, then
  `pin` (what an agent there has on its record)."""
  ref = _covering(data, path)
  return dict(_known(pin), **(_saved(data).get(ref, {}) if ref else {}))


def folder(path, pin=None, data=None, held=()):
  """The face of a folder outside git: what it has, else a pick."""
  data = _read() if data is None else data
  got = _has(data, path, pin)
  return got if len(got) == len(KEYS) else dict(_pick(data, path, held), **got)


def give(path, pin=None, held=(), keep=True):
  """The face for a folder outside git that an agent starts in, saved so that no other gets it.
  held: those on the records of the agents there are. keep: False for a folder that is not worth
  remembering. Never raises OSError."""
  def given(data):
    face = folder(path, pin, data, held)
    if keep and _covering(data, path) != OTHER:
      _put(data, ("dir", path), {k: v for k, v in face.items() if k not in _raw(data, ("dir", path))})
    return face
  if keep:
    try:
      with _changing() as data:
        return given(data)
    except OSError:
      pass
  return given(_read())


def drawn(picked, tier):
  return _SPECIES[picked["species"]] if _tier(tier) == glyphs.NERD else picked["greek"]


def free_face(agent_id, tier):
  """A face no repo holds yet, for an agent whose record has none."""
  return drawn(pick(agent_id), tier)


def for_agent(repo, agent_id, tier, persist=True):
  """The repo's face, or a free one for an agent outside any repo."""
  return face(repo, tier, persist) if repo else free_face(agent_id, tier)


def pinned(pin, tier, home=None, persist=True):
  """The face a record's `face` field stands for, or None when it holds none we know. home: the
  folder on the same record."""
  if not isinstance(pin, dict):
    return None
  repo = pin.get("repo")
  if isinstance(repo, str) and repo:
    return face(repo, tier, persist)
  if len(_known(pin)) < len(KEYS):
    return None
  return drawn(folder(home, pin) if isinstance(home, str) and home else pin, tier)


def of(rec, tier, persist=True):
  """The face of an agent's record: the one fixed at its first event (home.py). A record from
  before that follows its repo until its next event. persist=False writes nothing."""
  repo = rec.get("repo")
  return (pinned(rec.get("face"), tier, rec.get("home"), persist)
          or for_agent(repo if isinstance(repo, str) else None, rec["id"], tier, persist))


# ---------- what the picker does; everything that saves may raise OSError ----------

class Book(object):
  """The faces as they are now. folders: see `settle`; they show what they will keep."""

  def __init__(self, data=None, folders=()):
    data = _read() if data is None else data
    if folders:
      _settle(data, folders)
    self.data = data
    self.saved = _saved(data)
    self.set = _chosen(data)
    self.hidden = set(_paths(data["hidden"]))
    self.others = sorted(_roots(data))
    self.undo = _undo(data)

  def grouped(self, path):
    return _covering(self.data, path) == OTHER

  def has(self, ref, pin=None):
    """The face ref has: {} for none yet, or only a part."""
    return _has(self.data, ref[1], pin) if ref[0] == "dir" else dict(self.saved.get(ref, {}))

  def auto(self, ref, key, name):
    """What dealing would give ref now if it had nothing."""
    return _dealt(self.data, key, name, [f[key] for r, f in self.saved.items() if r != ref and key in f])

  def free(self, key):
    """Whether anything is left that nobody holds."""
    return not set(_taken(self.data, key)).issuperset(_POOL if key == "species" else glyphs.GREEK)


def unsettled():
  """Whether the folders of a faces.json from before the sets are still to be carried over."""
  return "set" not in _read()


def _settle(data, folders):
  if "set" in data:
    return
  data["set"] = DEFAULT_SET
  used = {key: {v for v in data[key].values() if _ok(key, v)} for key in KEYS}
  for path, pin in folders:
    if path not in data["dirs"]:
      n = _crc(path)
      data["dirs"][path] = dict({"species": _free(glyphs.ORIGINAL, used["species"], n),
                                 "greek": _free(glyphs.GREEK, used["greek"], n)}, **_known(pin))


def settle(folders):
  """Carry the folders outside git over from before the sets, once, without changing any face.
  folders: [(path, pin)] where agents have run. They keep what an agent there has on its record,
  else what the old rule gave them; it never saved that, and did not mind repeats."""
  with _changing() as data:
    _settle(data, folders)


def choose(ref, picked):
  """The user's own pick, in use elsewhere or not. picked: {"species", "greek"} or one of them."""
  with _changing() as data:
    if any(_unknown(data, ref, key) for key in _known(picked)):
      _keep_bad_copy()
    _put(data, ref, _known(picked))


def choose_set(name):
  """The set that new repos get their glyph from first."""
  if name not in _SETS:
    raise ValueError("unknown set %r" % (name,))
  with _changing() as data:
    data["set"] = name


def _redealt(data, now, key):
  """{ref: face} for the refs in now ({ref: face}, the important ones first) as if dealt again. As
  many as the chosen set has room for get one from it; whoever already holds a fitting one that is
  still free keeps it."""
  pools = _pools(data) if key == "species" else [list(glyphs.GREEK)]
  room, out, used = len(pools[0]), {}, set()
  for i, (ref, v) in enumerate(now.items()):
    if v not in used and (v in pools[0]) == (i < room):
      out[ref] = v
      used.add(v)
  for ref in now:
    if ref not in out:
      out[ref] = _dealt(data, key, os.path.basename(ref[1]) or ref[0], list(out.values()))
  return out


def _deal(data, first, key):
  """Deal in data; {ref: (face before, after)} for each that draws another one now."""
  saved = _saved(data)
  now = {ref: dict(face, **saved.get(ref, {})).get(key) for ref, face in first}
  now.update((ref, face.get(key)) for ref, face in sorted(saved.items()) if ref not in now)
  dealt = _redealt(data, {ref: v for ref, v in now.items() if v and not _unknown(data, ref, key)}, key)
  for ref, v in dealt.items():
    if v != now[ref]:
      _put(data, ref, {key: v})
  after = _saved(data)
  return {ref: (v, after[ref][key]) for ref, v in now.items() if v and after.get(ref, {}).get(key, v) != v}


def plan_deal(first, key, data=None):
  """What `deal` would change: {ref: (face before, after)}."""
  return _deal(copy.deepcopy(_read() if data is None else data), first, key)


def deal(first, key, plan=None):
  """Deal the faces of a kind again, to `first` ([(ref, face it has)], in order of importance) and
  then to everything else that has one. What a later version gave stays. False, and nothing
  done, when that is no longer what `plan` says."""
  with _changing() as data:
    changes = plan_deal(first, key, data)
    if plan is not None and changes != plan:
      return False
    _deal(data, first, key)
    data["undo"] = {"key": key, "faces": [[*ref, *change] for ref, change in changes.items()
                                          if not _unknown(data, ref, key)]}
  return True


def _undo(data):
  """(key, {ref: the face to give back}, how many have another one since) of the last deal, or None."""
  undo = _dict(data.get("undo"))
  key, entries = undo.get("key"), undo.get("faces")
  if key not in KEYS or not isinstance(entries, list):
    return None
  back, since = {}, 0
  for e in entries:
    if not (isinstance(e, list) and len(e) == 4 and all(isinstance(v, str) for v in e) and _ok(key, e[2])
            and e[0] in ("repo", "dir", "other")):
      return None
    if _raw(data, (e[0], e[1])).get(key) == e[3]:
      back[(e[0], e[1])] = e[2]
    else:
      since += 1
  return (key, back, since) if back else None


def undo():
  """Give back what the last deal took, except where a face has been chosen since."""
  with _changing() as data:
    found = _undo(data)
    data.pop("undo", None)
    if found:
      for ref, v in found[1].items():
        _put(data, ref, {found[0]: v})


def hide(path, on=True):
  """Leave a folder out of the picker, or bring it back. Its agents keep their face."""
  with _changing() as data:
    data["hidden"] = [p for p in data["hidden"] if p != path] + ([path] if on else [])


def group(path):
  """Put a folder and everything outside git below it into the "other" group."""
  with _changing() as data:
    other, got = data["other"], _pick(data, OTHER[0])
    for key in KEYS:
      other.setdefault(key, got[key])
    if not any(_under(path, root) for root in _roots(data)):
      other["dirs"] = [p for p in other.get("dirs", []) if not (isinstance(p, str) and _under(p, path))] + [path]


def ungroup(path, folders=()):
  """Take a folder out of the group again. It and what is below it get their own faces back, and
  those of `folders` that had none get one."""
  with _changing() as data:
    other = data["other"]
    other["dirs"] = [p for p in other.get("dirs", []) if p != path]
    if not other["dirs"]:
      for key in ("dirs",) + KEYS:
        other.pop(key, None)
    for home in folders:
      if _under(home, path) and _covering(data, home) != OTHER:
        got = folder(home, None, data)
        _put(data, ("dir", home), {k: v for k, v in got.items() if k not in _raw(data, ("dir", home))})
