"""What has a face, for the picker: the repos and folders agents have run in, and the repos next
to them where none has.

Agents tell through their records, and each harness through harness.folders(). Nothing scans the
disk: `unused` looks one level into the folders that hold the known repos.
"""
import os
import tempfile
from collections import namedtuple

from swarmdeck import faces, gitinfo, harness, home, state, store

# ref: what faces.py calls it; path: the folder that holds the repo, or the folder itself; folders:
# how many of those agents ran in are still there; last: when one was heard from (epoch seconds) or
# None; agent: the id of the agent that is there now, else the last one, or None; rec: the record of
# the one there now; pin: the face it has on its record (outside git only); ran: whether an agent
# ever did
Entry = namedtuple("Entry", "ref name path folders last agent rec pin ran")

ACTIVE = ("waiting", "running", "quiet")
MAX_PARENTS = 24
MAX_CHILDREN = 1000
# macOS asks the user before a program may look into these
PRIVATE = {"Library", "Desktop", "Documents", "Downloads", "Movies", "Music", "Pictures"}


def _nowhere():
  """Folders nobody works in: temporary ones, and swd's own, where the estimator asks its model."""
  roots = ("/tmp", "/var/tmp", "/var/folders", tempfile.gettempdir(), store.state_root())
  return tuple({os.path.realpath(r).rstrip("/") + "/" for r in roots})


def passing(path):
  """Whether a folder is one of those, not worth a face of its own."""
  return (path + "/").startswith(_nowhere())


def _seen(records):
  """[(path, last, agent, rec)]: every folder an agent has run in, real and not temporary."""
  out = [(r["home"], state.heard(r)[1], r["id"], r) for r in records
         if isinstance(r.get("home"), str) and not r.get("parent") and r["state"] != state.GONE]
  out += [(f.path, f.last, f.agent, None) for f in harness.folders()]
  nowhere = _nowhere()
  real = ((os.path.realpath(path), last, agent, rec) for path, last, agent, rec in out)
  return [s for s in real if not (s[0] + "/").startswith(nowhere)]


def _rank(seen):
  """Which agent stands for a place: one that is there now and at work, one that is there, the last.
  By when it was heard from itself; `ts` also moves when the user looks at its pane."""
  _, last, agent, rec = seen
  return (bool(rec) + bool(rec and rec["state"] in ACTIVE), state.heard(rec) if rec else (0, last or 0), agent or "")


def name_of(path):
  return "~" if path == os.path.realpath(os.path.expanduser("~")) else os.path.basename(path) or path


def ran(records=None):
  """An Entry for each repo and each folder outside git an agent has run in, the newest first."""
  records = store.load_all() if records is None else records
  groups, where = {}, {}
  for seen in _seen(records):
    repo, root = gitinfo.place(seen[0])
    if not repo and not os.path.isdir(seen[0]):
      continue
    ref = ("repo", repo) if repo else ("dir", seen[0])
    groups.setdefault(ref, []).append(seen)
    where.setdefault(ref, root or seen[0])
  out = []
  for ref, found in groups.items():
    top = max(found, key=_rank)
    out.append(Entry(
      ref, ref[1] if ref[0] == "repo" else name_of(ref[1]), where[ref],
      len({s[0] for s in found if os.path.isdir(s[0])}),
      max((s[1] for s in found if s[1]), default=None), top[2], top[3],
      home.folder_pin(ref[1], records) if ref[0] == "dir" else None, True))
  return sorted(out, key=lambda e: (-(e.last or 0), e.name.lower(), e.ref))


def unused(entries):
  """Entries for the repos beside the known ones where no agent has run, by name. Touches the disk
  a little, so the picker calls it in a thread."""
  known = {e.ref for e in entries}
  parents = []
  for e in entries:
    parent = os.path.dirname(e.path)
    if e.ref[0] == "repo" and parent != e.path and parent != "/" and parent not in parents:
      parents.append(parent)
  mine, out = os.path.realpath(os.path.expanduser("~")), {}
  for parent in parents[:MAX_PARENTS]:
    try:
      children = sorted(os.listdir(parent))[:MAX_CHILDREN]
    except OSError:
      continue
    for child in children:
      if child.startswith(".") or parent == mine and child in PRIVATE:
        continue
      path = os.path.join(parent, child)
      if not os.path.exists(os.path.join(path, ".git")):
        continue
      repo, root = gitinfo.place(path)
      if repo and ("repo", repo) not in known:
        out.setdefault(repo, Entry(("repo", repo), repo, root or path, 0, None, None, None, None, False))
  return [out[name] for name in sorted(out, key=lambda n: (n.lower(), n))]


def loose(entries):
  """[(path, pin)] of the folders outside git, for faces.settle."""
  return [(e.ref[1], e.pin) for e in entries if e.ref[0] == "dir"]


def settle(entries=None):
  """See faces.settle; nothing to do once that is done. Never raises."""
  try:
    if faces.unsettled():
      faces.settle(loose(ran() if entries is None else entries))
  except Exception:
    pass
