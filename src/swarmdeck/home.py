"""The folder an agent was started in, which fixes its face for life.

Set at the agent's first event and never moved by a `cd`, a resume or a compaction. On the
record: `home`, the folder, and `face`, which is {"repo": name} for that repo's face or the
faces of a folder outside git ({"species", "greek"}), so later allocations cannot change it; only
a face the user gives the repo or the folder does (faces.py). An agent that has not said where it
runs gets a pick until its first cwd.
"""
import os

from . import state, store


def pin(rec, launch=None, first=None):
  """rec with its `home` and `face`; rec itself once it has them. `launch` is the folder the
  harness says it was started in; else the first cwd counts: `first`, the one stored before
  this event, then the record's own. Never raises."""
  if not isinstance(rec, dict) or rec.get("state") == state.GONE:
    return rec
  pinned = isinstance(rec.get("face"), dict)
  if pinned and rec.get("home"):
    return rec
  try:
    if rec.get("parent"):
      up = store.load(rec["parent"]) or {}
      return dict(rec, **{k: up[k] for k in ("home", "face") if up.get(k)})
    home = next((d for d in (launch, first, rec.get("cwd")) if isinstance(d, str) and os.path.isabs(d)), None)
    if home:
      home = os.path.realpath(home)
      return dict(rec, home=home, face=_face(home))
    return rec if pinned else dict(rec, face=_pick(rec["id"]))
  except Exception:
    return rec


def _face(home):
  from . import facelist, faces, gitinfo
  facelist.settle()
  repo = gitinfo.repo_name(home)
  if repo:
    faces.species(repo)  # saves one on first sight, also for an agent that nothing draws
    return {"repo": repo}
  records = store.load_all()
  held = [r["face"] for r in records if isinstance(r.get("face"), dict)]
  # an agent already there: its face may have gone to a repo since
  return faces.give(home, folder_pin(home, records), held, not facelist.passing(home))


def folder_pin(home, records):
  """The face an agent started in this folder outside git has on its record, or None."""
  return next((r["face"] for r in records if r.get("home") == home and isinstance(r.get("face"), dict)
               and "repo" not in r["face"]), None)


def _pick(key):
  from . import faces
  return faces.pick(key)
