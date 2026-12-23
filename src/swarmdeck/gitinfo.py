"""Git facts for an agent's directory: repo, branch, linked worktree, Jira key.

One `git rev-parse` per cold lookup, none when the cached HEAD and the cwd's
governing `.git` entry still match. Non-repos are cached briefly. Never `git status` (slow on NFS). The PR number is not a git fact: it comes
from Claude's statusline, so `pr` is always None here and the caller fills it.
"""
import json
import os
import re
import subprocess
import time

from . import store

TIMEOUT = 1
MAX_ENTRIES = 64
NEG_TTL = 30
FACT_KEYS = ("repo", "branch", "worktree", "jira", "pr")
MAX_KEYS = 5
MAX_SCAN = 20000
_JIRA = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Z0-9]{1,9}-[0-9]+)(?![A-Za-z0-9])")


def _clock():
  return time.time()


def _blank():
  return {k: None for k in FACT_KEYS}


def parse_jira(branch):
  m = _JIRA.search(branch) if isinstance(branch, str) else None
  return m.group(1) if m else None


def jira_keys(text, projects=None, limit=MAX_KEYS):
  """Distinct Jira keys in order of appearance, at most `limit`. projects (a set of upper
  case prefixes) keeps only those, so free text such as "UTF-8" is not taken for a key."""
  out = []
  for k in _JIRA.findall(text[:MAX_SCAN]) if isinstance(text, str) else ():
    if k not in out and (not projects or k.split("-", 1)[0] in projects):
      out.append(k)
      if len(out) >= limit:
        break
  return out


def projects(value):
  """The `jira_projects` setting ("AB, CD") as a set of prefixes; empty means any."""
  if not isinstance(value, str):
    return frozenset()
  return frozenset(p for p in (x.strip().upper() for x in value.split(",")) if p)


def _cache_file():
  return os.path.join(store.state_root(), "git.json")


def _load():
  try:
    with open(_cache_file(), "r", encoding="utf-8") as f:
      data = json.load(f)
  except (OSError, ValueError, RecursionError):
    return {}
  entries = data.get("entries") if isinstance(data, dict) else None
  return entries if isinstance(entries, dict) else {}


def _save(entries):
  if len(entries) > MAX_ENTRIES:
    keep = sorted(entries, key=lambda k: _stamp(entries[k]), reverse=True)
    entries = {k: entries[k] for k in keep[:MAX_ENTRIES]}
  root = store.state_root()
  made = not os.path.isdir(root)
  os.makedirs(root, mode=0o700, exist_ok=True)
  if made:
    os.chmod(root, 0o700)
  tmp = os.path.join(root, ".git.%s.tmp" % os.urandom(6).hex())
  fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
  try:
    with os.fdopen(fd, "w", encoding="utf-8") as f:
      json.dump({"v": 1, "entries": entries}, f, separators=(",", ":"))
    os.replace(tmp, _cache_file())
  except BaseException:
    try:
      os.unlink(tmp)
    except OSError:
      pass
    raise


def _stamp(entry):
  t = entry.get("t") if isinstance(entry, dict) else None
  return t if isinstance(t, (int, float)) else 0


def _read_head(git_dir):
  try:
    with open(os.path.join(git_dir, "HEAD"), "r", encoding="utf-8") as f:
      return f.read(512).strip()
  except (OSError, ValueError):
    return None


def _branch_of(head):
  if head.startswith("ref:"):
    ref = head[4:].strip()
    for prefix in ("refs/heads/", "refs/"):
      if ref.startswith(prefix):
        name = ref[len(prefix):]
        # reftable repos keep this placeholder in HEAD
        return None if name in ("", ".invalid") else name
    return ref or None
  return head[:7] or None


def _repo_name(common, top, linked):
  base = os.path.basename(common)
  if base.startswith("."):
    return os.path.basename(os.path.dirname(common))
  if base.endswith(".git") and len(base) > 4:
    return base[:-4]
  # submodule (.git/modules/x) and other layouts: the checkout's own name
  return os.path.basename(top) if not linked else os.path.basename(common)


def _governing(cwd):
  """(folder, resolved path) of the `.git` entry governing cwd, or (None, None)."""
  d = os.path.realpath(cwd)
  while True:
    g = os.path.join(d, ".git")
    try:
      if os.path.isdir(g):
        return d, os.path.realpath(g)
      if os.path.isfile(g):
        with open(g, "rb") as f:
          line = f.readline(4096)
        if line.startswith(b"gitdir:"):
          return d, os.path.realpath(
            os.path.join(d, os.fsdecode(line[7:].strip())))
    except OSError:
      pass
    parent = os.path.dirname(d)
    if parent == d:
      return None, None
    d = parent


def _witness(cwd):
  return _governing(cwd)[1]


def repo_name(cwd):
  """The repo of cwd, for a caller that asks once and keeps the answer: when git itself fails
  (a timeout, not installed, an owner it distrusts) the name is read from the files."""
  return facts(cwd)["repo"] or _name_on_disk(cwd)


def _name_on_disk(cwd):
  return _on_disk(cwd)["repo"]


def on_disk(cwd):
  """`facts` read from the files alone, without git and without the cache: for the many folders
  that are only listed. Never raises."""
  try:
    return _on_disk(cwd) if os.path.isabs(cwd) else _blank()
  except Exception:
    return _blank()


def _on_disk(cwd):
  top, git_dir = _governing(cwd)
  head = _read_head(git_dir) if top is not None else None
  if head is None:
    return _blank()
  common = _common(git_dir)
  return _describe(top, common, common != git_dir, head)


def _common(git_dir):
  try:
    with open(os.path.join(git_dir, "commondir"), "r", encoding="utf-8") as f:
      return os.path.normpath(os.path.join(git_dir, f.read(4096).strip()))
  except (OSError, ValueError):
    return git_dir


def place(cwd):
  """(repo, the folder that holds its git dir) from the files alone, or (None, None) outside git.
  With worktrees beside a bare `.git` that is the folder around them all. The folder is None for
  a submodule, which sits inside another repo. Never raises."""
  try:
    repo = _name_on_disk(cwd) if os.path.isabs(cwd) else None
    if not repo:
      return None, None
    top, git_dir = _governing(cwd)
    common = _common(git_dir)
    if os.path.basename(common).startswith("."):
      return repo, os.path.dirname(common)
    return repo, common if common.endswith(".git") else None
  except Exception:
    return None, None


def _describe(top, common, linked, head):
  out = _blank()
  out["repo"] = _repo_name(common, top, linked)
  out["branch"] = _branch_of(head)
  out["worktree"] = os.path.basename(top) if linked else None
  out["jira"] = parse_jira(out["branch"]) if head.startswith("ref:") else None
  return out


def _env():
  env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
  env["LC_ALL"] = "C"
  return env


def _probe(cwd):
  """One git call. Returns (git_dir, facts) or None outside a repo."""
  try:
    p = subprocess.run(
      ["git", "-C", cwd, "rev-parse", "--show-toplevel", "--git-common-dir",
       "--git-dir"],
      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
      timeout=TIMEOUT, env=_env())
  except (OSError, subprocess.SubprocessError, ValueError):
    return None
  out = p.stdout[:-1] if p.stdout.endswith(b"\n") else p.stdout
  lines = out.split(b"\n") if p.returncode == 0 else []
  if len(lines) != 3:
    return None
  top, common, git_dir = [os.fsdecode(x) for x in lines]
  base = os.path.realpath(cwd)
  common = os.path.normpath(os.path.join(base, common))
  git_dir = os.path.normpath(os.path.join(base, git_dir))
  head = _read_head(git_dir)
  if head is None:
    return None
  linked = os.path.normcase(common) != os.path.normcase(git_dir)
  return git_dir, head, _describe(top, common, linked, head)


def _valid(entry):
  return (isinstance(entry, dict) and isinstance(entry.get("git_dir"), str)
          and os.path.isabs(entry["git_dir"])
          and isinstance(entry.get("head"), str)
          and "wit" in entry
          and (entry["wit"] is None or isinstance(entry["wit"], str))
          and isinstance(entry.get("facts"), dict))


def _fresh_negative(entry, now):
  if not isinstance(entry, dict) or entry.get("neg") is not True:
    return False
  t = entry.get("t")
  return isinstance(t, (int, float)) and 0 <= now - t < NEG_TTL


def facts(cwd):
  """Dict with repo, branch, worktree, jira, pr. Never raises."""
  try:
    return _facts(cwd)
  except Exception:
    return _blank()


def _facts(cwd):
  if not isinstance(cwd, str) or not cwd:
    return _blank()
  now = _clock()
  entries = _load()
  hit = entries.get(cwd)
  if _fresh_negative(hit, now):
    return _blank()
  wit = _witness(cwd)
  if (_valid(hit) and hit["wit"] == wit
      and _read_head(hit["git_dir"]) == hit["head"]):
    out = _blank()
    for k in FACT_KEYS:
      v = hit["facts"].get(k)
      out[k] = v if isinstance(v, str) else None
    return out
  got = _probe(cwd)
  if got is None:
    entries[cwd] = {"neg": True, "t": now}
    out = _blank()
  else:
    git_dir, head, out = got
    entries[cwd] = {"git_dir": git_dir, "head": head, "wit": wit,
                    "facts": dict(out), "t": now}
  try:
    _save(entries)
  except (OSError, ValueError):
    pass
  return out
