"""Claude background sessions: `claude --bg`, `/bg` and the left arrow in a session.

Claude's daemon hosts them without a pane. Seen live on 2.1.355:

- Their hooks carry $CLAUDE_JOB_DIR (`<config>/jobs/<short id>`) and never $TMUX_PANE, attached
  or not. `claude -p` started by one inherits the folder, but its entrypoint is `sdk-cli`.
- Agent view keeps a blank session ready. It fires one SessionStart and then nothing until it is
  given work, which is when `state.json` appears in its job folder. The command line does not
  tell: real sessions run in a claimed `claude bg-spare` too, and a blank one may not.
- The left arrow gives the session a new id. The pane's claude stays on as a viewer, fires no
  more hooks until it exits, and names the job it shows in `<config>/sessions/<pid>.json`
  (`parkedJobId`): the proof that lets the new record take over the tab.
- `claude attach <short id>` shows one in any terminal; it is found by its tty.

- `claude agents --json --all` lists every session of one config folder: `kind`, `sessionId`, and
  for a background one `id` (the short id). One that has exited has no `pid`; its `state` is
  `done`, as is that of one that waits for a prompt. Seen on 2.1.357.
- `claude stop <short id>` takes about 0.6 s, fires SessionEnd (reason `other`) and ends the
  process. It prints `stopped <short id>` and exits with 0, also when the session had exited
  before, so that alone proves nothing. Seen on 2.1.357.

On the record: `bg` (the short id), `job_dir`, and `view_pid`, the process that shows the
session in `pane`. A session outlives its view, so it gives a lost pane back and stays.
"""
import contextlib
import json
import os
import re
import shutil
import subprocess
import time

from . import state, store
from .harness import Session

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*\Z")
_ATTACH = re.compile(r"(?:\A|/)claude\s+attach\s+(\S+)\s*\Z")
PS_TIMEOUT = 2
HELP_TIMEOUT = 5
OPEN_TIMEOUT = 2
LIST_TIMEOUT = 10
STOP_TIMEOUT = 20
# what the conversation keeps when it gets a new id
_CARRIED = ("title", "label", "short_title", "prompt_jira", "model", "effort", "context")


def job(env):
  """(short id, job folder) of the background session a hook runs in, or None."""
  path = env.get("CLAUDE_JOB_DIR") or ""
  if not os.path.isabs(path) or str(env.get("CLAUDE_CODE_ENTRYPOINT") or "").startswith("sdk"):
    return None
  path = path.rstrip("/")
  name = os.path.basename(path)
  return (name, path) if _ID.match(name) else None


def processes():
  """{pid: (parent pid, tty, command line)}, or None when `ps` cannot say."""
  argv = ["ps", "-A", "-ww"]
  for col in ("pid=", "ppid=", "tty=", "args="):  # one -o each: BSD takes a list as one header
    argv += ["-o", col]
  try:
    p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, timeout=PS_TIMEOUT)
  except (OSError, subprocess.SubprocessError):
    return None
  out = {}
  for line in p.stdout.decode("utf-8", "replace").splitlines():
    f = line.split(None, 3)
    if len(f) == 4 and f[0].isdigit() and f[1].isdigit():
      out[int(f[0])] = (int(f[1]), f[2], f[3])
  return out or None


def is_spare(source, env):
  """Whether a SessionStart is that of a blank session nobody has given work."""
  found = job(env)
  return bool(found) and source == "startup" and not os.path.exists(os.path.join(found[1], "state.json"))


def _parked_job(job_dir, viewer):
  """The job the pane's claude (its record) shows instead of its own session, or None."""
  path = os.path.join(os.path.dirname(os.path.dirname(job_dir)), "sessions", "%s.json" % viewer.get("pid"))
  try:
    with open(path, "r", encoding="utf-8") as f:
      d = json.load(f)
  except (OSError, ValueError, RecursionError):
    return None
  return d.get("parkedJobId") if isinstance(d, dict) and d.get("sessionId") == viewer["id"] else None


def _without_pane(rec):
  return {k: v for k, v in rec.items() if k not in state.PANE_KEYS}


def adopt(sid, now=None):
  """Give background session `sid` the tab it was moved out of, and end the record it had
  there. Lets go of a view that has died first. True when anything changed."""
  from .cli import _pid_alive
  records = store.load_all()
  rec = next((r for r in records if r["id"] == sid), None)
  if rec and rec.get("bg") and rec.get("view_pid") and _pid_alive(rec["view_pid"]) is False:
    return release(rec["view_pid"])
  if not rec or not rec.get("bg") or rec.get("pane") or not isinstance(rec.get("job_dir"), str):
    return False
  old = next((r for r in records if r.get("source") == "claude" and r.get("pane") and not r.get("bg")
              and not r.get("parent") and state.heard(r) <= state.heard(rec)
              and _parked_job(rec["job_dir"], r) == rec["bg"]), None)
  if old is None:
    return False
  took = {k: old[k] for k in ("pane", "window", "tmux_socket", "tmux_pid", "home", "face") if old.get(k)}
  took["view_pid"] = old.get("pid")

  def take(cur):
    if not cur or cur["state"] == state.GONE:
      return cur
    return dict({k: old[k] for k in _CARRIED if old.get(k)}, **dict(cur, **took))

  def end(cur):
    return cur and state.apply_event(cur, {"id": cur["id"], "event": "end",
                                           "ts": max(now or time.time(), cur["ts"])})[1]
  store.update(sid, take)
  store.update(old["id"], end)
  return True


def release(pid):
  """The view `pid` has gone: the session it showed has no pane any more. True when one had."""
  changed = False
  for r in store.load_all():
    if pid and r.get("bg") and r.get("view_pid") == pid:
      store.update(r["id"], lambda cur: _without_pane(cur) if cur and cur.get("view_pid") == pid else cur)
      changed = True
  return changed


def _in_pane(pid, pane, procs):
  """Whether process `pid` runs in the pane: on its tty, or started from it on a pty of its own.
  None when there is no such process."""
  if pid not in procs:
    return None
  seen = set()
  while pid in procs and pid not in seen:
    if pid == pane[1] or procs[pid][1] == pane[0]:
      return True
    seen.add(pid)
    pid = procs[pid][0]
  return False


def left(records, panes, procs):
  """Ids of Claude agents whose process is alive but no longer in their pane. `panes`: see
  tmuxio.pane_table; `procs`: see processes. Unknown facts say nothing."""
  if not panes or not procs:
    return set()
  return {r["id"] for r in records
          if r.get("source") == "claude" and not r.get("parent") and not r.get("bg") and not r.get("headless")
          and r.get("pane") in panes and _in_pane(r.get("pid"), panes[r["pane"]], procs) is False}


def _attached(short, panes, procs):
  """(pane, pid) of a `claude attach` that shows the session, or None."""
  ttys = {p[0]: pane for pane, p in panes.items()}
  for pid, (_, tty, cmd) in procs.items():
    m = _ATTACH.search(cmd)
    if m and m.group(1) == short and tty in ttys:
      return ttys[tty], pid
  return None


def _view(rec, pane, window, pid):
  """`rec` is shown in a pane of this server by `pid`."""
  from . import tmuxio
  now = {"pane": pane, "window": window, "view_pid": pid,
         "tmux_socket": tmuxio.server_socket(), "tmux_pid": tmuxio.server_pid()}
  fields = {k: v for k, v in now.items() if v}
  store.update(rec["id"], lambda cur: dict(_without_pane(cur), **fields) if cur and cur.get("bg") == rec["bg"]
               else cur)


def settle(records, panes, procs, now=None):
  """The tick's part: tie each background session to the pane that shows it, or untie it from
  one that no longer does. True when anything changed."""
  if panes is None or procs is None:
    return False
  changed = False
  for rec in records:
    if rec.get("source") != "claude" or not rec.get("bg") or rec.get("parent"):
      continue
    pane = panes.get(rec.get("pane"))
    if pane and _in_pane(rec.get("view_pid"), pane, procs):
      continue
    found = _attached(rec["bg"], panes, procs)
    if found:
      _view(rec, found[0], panes[found[0]][2], found[1])
      changed = True
      continue
    if rec.get("pane"):
      # unchanged since the scan: it may have been attached again
      store.update(rec["id"], lambda cur, seen=rec: _without_pane(cur) if cur == seen else cur)
      changed = True
    changed = adopt(rec["id"], now) or changed
  return changed


@contextlib.contextmanager
def in_its_tmux(sid):
  """A background session's hooks have no $TMUX. While its record names the server of the pane
  that shows it, act as a hook in that pane would: publish to it, ring there."""
  rec = store.load(sid) if sid else None
  sock = (rec or {}).get("tmux_socket")
  if not sock or os.environ.get("TMUX") or os.environ.get("SWD_TMUX_SOCKET"):
    yield
    return
  os.environ["TMUX"] = "%s,%s,0" % (sock, rec.get("tmux_pid") or 0)
  try:
    yield
  finally:
    os.environ.pop("TMUX", None)


def _claude():
  return os.environ.get("SWD_CLAUDE") or shutil.which("claude")


def _knows(claude, command, run):
  """An older Claude takes a command it does not know for a prompt and prints its general help."""
  p = run([claude, command, "--help"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
          stderr=subprocess.DEVNULL, universal_newlines=True, timeout=HELP_TIMEOUT)
  return p.returncode == 0 and "claude " + command in p.stdout


def _config_dir(rec):
  """(the config folder the session belongs to or "", whether that is Claude's default one)."""
  path = os.path.dirname(os.path.dirname(rec.get("job_dir") or ""))
  return path, bool(path) and os.path.realpath(path) == os.path.realpath(os.path.expanduser("~/.claude"))


def _is_ours(rec):
  return rec.get("source") == "claude" and isinstance(rec.get("bg"), str) and bool(_ID.match(rec["bg"]))


def sessions(run=subprocess.run):
  """The background sessions of the current config folder (see harness.Session), or None when
  Claude cannot say."""
  claude = _claude()
  if not claude:
    return None
  try:
    p = run([claude, "agents", "--json", "--all"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=LIST_TIMEOUT)
    found = json.loads(p.stdout.decode("utf-8", "replace")) if p.returncode == 0 else None
  except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
    return None
  if not isinstance(found, list):
    return None
  jobs = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), "jobs")
  text = lambda v: v if isinstance(v, str) and v else None
  out = []
  for d in found:
    if not isinstance(d, dict) or d.get("kind") != "background":
      continue
    sid, short = text(d.get("sessionId")), text(d.get("id"))
    if not sid or not short or not _ID.match(short):
      continue
    folder = os.path.join(jobs, short)
    try:
      since = os.stat(os.path.join(folder, "state.json")).st_mtime
    except OSError:
      since = d["startedAt"] / 1000.0 if state.finite_number(d.get("startedAt")) else 0
    out.append(Session(sid, short, d.get("pid") is not None, text(d.get("name")), text(d.get("cwd")), since,
                       {"job_dir": folder}))
  return out


def can_stop(rec):
  return _is_ours(rec) and not rec.get("parent") and not rec.get("exited")


def stop(rec, run=subprocess.run):
  """`claude stop` for a background session: (went well, why not)."""
  claude = _claude()
  if not can_stop(rec):
    return False, "not a running background session"
  if not claude:
    return False, "claude is not on the PATH"
  env = dict(os.environ)
  config, default = _config_dir(rec)
  if default:
    env.pop("CLAUDE_CONFIG_DIR", None)
  elif config:
    env["CLAUDE_CONFIG_DIR"] = config
  try:
    if not _knows(claude, "stop", run):
      return False, "this version of claude has no stop command"
    p = run([claude, "stop", rec["bg"]], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, universal_newlines=True, timeout=STOP_TIMEOUT, env=env)
  except subprocess.TimeoutExpired:
    return False, "claude stop did not answer"
  except (OSError, ValueError, subprocess.SubprocessError) as e:
    return False, (str(e).splitlines() or [type(e).__name__])[0]
  if p.returncode != 0:
    return False, next((l.strip() for l in (p.stdout or "").splitlines() if l.strip()),
                       "claude stop failed (%d)" % p.returncode)
  return True, ""


def attach(rec, popup=False, run=subprocess.run):
  """Show a background session in a new tmux window. False when that is not possible."""
  from . import tmuxio
  sock = tmuxio._socket_args()
  if not _is_ours(rec) or sock is None:
    return False
  short, claude = rec["bg"], _claude()
  try:
    if not claude or not _knows(claude, "attach", run):
      return False
    argv = ["tmux"] + sock + ["new-window", "-P", "-F", "#{pane_id}|#{window_id}|#{pane_pid}"]
    session = (os.environ.get("TMUX") or "").rpartition(",")[2]
    if popup and session.isdigit() and not os.environ.get("SWD_TMUX_SOCKET"):
      argv += ["-t", "$%s:" % session]  # a popup has no pane of its own to go by
    if isinstance(rec.get("cwd"), str) and os.path.isdir(rec["cwd"]):
      argv += ["-c", rec["cwd"]]
    config, default = _config_dir(rec)
    if config and not default:
      argv += ["-e", "CLAUDE_CONFIG_DIR=" + config]
    p = run(argv + [claude, "attach", short], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, universal_newlines=True, timeout=OPEN_TIMEOUT)
    pane, window, pid = p.stdout.strip().split("|")
    if p.returncode != 0:
      return False
    _view(rec, pane, window, int(pid))
  except (OSError, ValueError, subprocess.SubprocessError):
    return False
  return True
