"""The folders Claude Code has run in, for harness.folders().

Two records, and neither has them all (seen on 2.1.357):

- `<config>/projects/<folder>/<session id>.jsonl`: one folder per launch folder, with its name
  mangled (`/`, `.` and `-` all become `-`), so the path comes from the `cwd` field of a
  transcript. Claude deletes old transcripts.
- the keys of `projects` in `.claude.json`: `~/.claude.json`, or inside $CLAUDE_CONFIG_DIR.

Only folder and file names, file times and the `cwd` field are used, never a message.
"""
import json
import os

from .harness import Folder

HEAD = 64 * 1024  # the first bytes of a transcript name the folder it was started in
TRIES = 4         # transcripts to look at per folder, the newest first


def _cwd(path):
  try:
    with open(path, "rb") as f:
      lines = f.read(HEAD).split(b"\n")
  except OSError:
    return None
  for line in lines:
    if b'"cwd"' not in line:
      continue
    try:
      entry = json.loads(line.decode("utf-8", "replace"))
    except (ValueError, RecursionError):
      continue  # the line the read cut off
    cwd = entry.get("cwd") if isinstance(entry, dict) else None
    if isinstance(cwd, str) and os.path.isabs(cwd):
      return cwd
  return None


def _transcripts(folder):
  """[(mtime, name)] of a project folder, the newest first."""
  out = []
  with os.scandir(folder) as it:
    for e in it:
      if e.name.endswith(".jsonl"):
        try:
          out.append((e.stat().st_mtime, e.name))
        except OSError:
          pass
  return sorted(out, reverse=True)


def _from_transcripts(projects):
  try:
    with os.scandir(projects) as it:
      found = [e.path for e in it if e.is_dir()]
  except OSError:
    return
  for folder in found:
    try:
      files = _transcripts(folder)
    except OSError:
      continue
    cwd = next(filter(None, (_cwd(os.path.join(folder, name)) for _, name in files[:TRIES])), None)
    if cwd:
      yield Folder(cwd, files[0][0], files[0][1][:-len(".jsonl")])


def _from_config(path):
  try:
    with open(path, "rb") as f:
      projects = json.loads(f.read().decode("utf-8", "replace")).get("projects")
  except (OSError, ValueError, AttributeError, RecursionError):
    return []
  return [Folder(p, None, None) for p in projects if os.path.isabs(p)] if isinstance(projects, dict) else []


def folders():
  config = os.environ.get("CLAUDE_CONFIG_DIR")
  home = os.path.expanduser("~")
  return (list(_from_transcripts(os.path.join(config or os.path.join(home, ".claude"), "projects")))
          + _from_config(os.path.join(config or home, ".claude.json")))
