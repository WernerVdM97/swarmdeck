"""Jira keys from the PR title.

Claude's statusline gives the open PR's number and url but not its title, and the title is
where a Jira key always is (the branch name not always). The statusline feed claims the url
on the record (`pr_title_url`, `pr_title_at`) and starts `swd prtitle <id>` detached; that
asks gh for the title and stores the keys as `pr_jira`. At most once per url per REFRESH,
never on the hook path, and nothing at all without gh. `SWD_GH` overrides the gh binary.
"""
import os
import shutil
import subprocess
import time

from . import gitinfo, state, store

REFRESH = 3600
RETRY = 300
TIMEOUT = 15
MAX_URL = 300
MAX_TITLE = 300


def url_of(p):
  """The PR url from a statusline payload, or None."""
  u = p.get("pr") if isinstance(p, dict) else None
  u = u.get("url") if isinstance(u, dict) else None
  if not isinstance(u, str) or not u.startswith("https://") or len(u) > MAX_URL:
    return None
  return u if not any(c.isspace() or ord(c) < 32 for c in u) else None


def gh():
  return os.environ.get("SWD_GH") or shutil.which("gh")


def due(rec, url, now):
  if not url or not gh():
    return False
  at = rec.get("pr_title_at")
  return rec.get("pr_title_url") != url or not state.finite_number(at) or now - at >= REFRESH


def claim(url, now):
  return {"pr_title_url": url, "pr_title_at": now}


def _swd():
  """The launcher beside src/ in a checkout or tarball; `swd` from PATH after a pip install."""
  here = os.path.dirname(os.path.realpath(__file__))
  launcher = os.path.join(os.path.dirname(os.path.dirname(here)), "bin", "swd")
  if os.path.isfile(launcher):
    return launcher
  import shutil
  return shutil.which("swd") or launcher


def spawn(agent_id):
  """Start `swd prtitle <id>` detached. Never raises, never waits."""
  try:
    subprocess.Popen([_swd(), "prtitle", agent_id], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, close_fds=True)
  except (OSError, ValueError):
    pass


def title(url):
  """The PR's title from gh, or None."""
  exe = gh()
  if not exe:
    return None
  env = dict(os.environ, GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", NO_COLOR="1")
  try:
    out = subprocess.run([exe, "pr", "view", url, "--json", "title", "--jq", ".title"],
                         stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT,
                         env=env, cwd=os.path.expanduser("~"), encoding="utf-8", errors="replace")
  except (OSError, ValueError, subprocess.SubprocessError):
    return None
  t = " ".join(out.stdout.split())[:MAX_TITLE] if out.returncode == 0 else ""
  return t or None


def run(agent_id):
  """Exit code of `swd prtitle <id>`: 0 when the record now carries the title's keys."""
  rec = store.load(agent_id)
  url = rec.get("pr_title_url") if rec else None
  if not url:
    return 1
  t = title(url)
  keys = gitinfo.jira_keys(t) if t is not None else None

  def fn(r):
    if r is None or r.get("state") == state.GONE or r.get("pr_title_url") != url:
      return r
    now = time.time()
    if keys is None:  # gh failed: try again after RETRY, not a whole REFRESH
      return dict(r, pr_title_at=now - REFRESH + RETRY)
    r = dict(r, pr_title_at=now)
    if keys:
      r["pr_jira"] = keys
    else:
      r.pop("pr_jira", None)
    return r
  store.update(agent_id, fn)
  return 0 if keys is not None else 1
