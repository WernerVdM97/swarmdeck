"""Progress estimator: a cheap model's opinion of how far an agent has got (spec R5).

A hook, or `swd emit`, asks `maybe_spawn` after each event; when a plan or a grade is due it starts
`swd estimate <id> <purpose>` detached, which runs `run`. One model call is made per
checkpoint: the goal, the milestones and a digest of recent events go in, `{pct,
milestones_done, next, confidence}` comes out. A plan also returns `milestones` (the steps
of the current prompt only, judged by what it asks for), up to three `followups` and a
`short_title`; a grade also returns `loop`/`drift` opinions; the final grade also returns
`milestones_skipped`, and every other step not done stays pending.

Fields written to the agent's record (what the layout reads): estimate (5-step %),
milestones [{label, status, done}] (status: done, skipped, pending or followup; `done`
kept for old readers), next, short_title, loop_est, loop_text, drift, drift_text, est_at,
est_conf. Internal bookkeeping lives in `est`: {run, ticks, goal, try, fails, fail_run,
final}. The transcript path is read from the record's `transcript` key.

Due rules (see `due`): setting on, under the daily cap, nothing in flight; an interactive,
top-level agent, Claude's or pi's, that is running or waiting. A plan once per run, after PLAN_AFTER
seconds (a one-line prompt may be over by then); a grade every `estimator_ticks` tool calls
or `estimator_minutes` minutes, never within MIN_GAP seconds of the last try. Three failed
calls in a run stop the estimator for that run. Nothing at all for idle, gone, headless or
sub-agent records. A done record with a plan gets one last grade (`due_final`, asked for by
the Stop hook or a stored `done` with `maybe_spawn(id, purpose="final")`, or run straight after a call that
was still in flight when the run stopped); a result only ever lands on an active record of
the run it was asked for (the final one on a done record of that run) and never
resurrects a tombstone.

One call at a time per agent: an flock on the agent's lock file, held for the whole call and
released by the kernel when the process dies. A spawn marker (SPAWN_TTL) stops a burst of hook
events from starting more than one child; the child removes it when it is done. The cap fails closed: a call of unknown cost is
charged COST_FLOOR, and a charge the ledger would not take goes to a per-day sidecar that
`due` adds to the day's spend.

The digest holds the goal, recent assistant notes and tool names, never a tool
result, a tool input or a path. The model call is the seam `call_model`; SWD_ESTIMATOR_CMD
(a path) replaces `claude -p` with a fake that gets the purpose as its argument and the
prompt on stdin, and prints the same JSON. It replaces `pi -p` too, and prints that JSON then.

Everything here is for a Claude session. What a pi session does differently (reading its log,
the model call) is in estimator_pi.py, loaded only for one; the cap is shared.
"""
import fcntl
import json
import math
import os
import re
import shutil
import signal
import subprocess
import time

from . import config, ledger, state, store

TIMEOUT = 60  # seconds for one model call
SPAWN_TTL = 20  # seconds a spawn marker holds off the next child
COST_FLOOR = 0.002  # USD charged for a call whose cost is unknown
MAX_BUDGET = "0.01"  # USD, `claude --max-budget-usd`; also what a timed-out call is booked at
MAX_OUTPUT_TOKENS = "1024"  # a reply cannot run past the per-call budget
MIN_GAP = 20  # seconds between two tries for one agent
PLAN_AFTER = 8  # seconds a run must last before it is planned
MAX_FAILS = 3  # failed tries per run before the estimator gives up on it
MAX_DIGEST = 5000  # characters, ~1.25K tokens
TAIL_BYTES = 256 * 1024
HEAD_BYTES = 64 * 1024
MAX_GOAL = 600  # one prompt
MAX_CONTEXT = 1200  # the agent message the prompts answer
SHORT_GOAL = 200  # prompts shorter than this in all pull in the one before (continue, yes, 1. 2.)
MAX_PROMPTS = 3
MAX_GOAL_TEXT = 2000
DRIFT_AFTER = 2  # grades in a row that must see drift before it shows
MAX_NOTE = 240
MAX_NOTES = 6
MAX_TOOLS = 30
MAX_MILESTONES = 7
MIN_MILESTONES = 3
MAX_FOLLOWUPS = 3
MAX_LABEL = 80
MAX_NEXT = 120
MAX_SHORT = 32
MAX_FLAG_TEXT = 80
MODEL_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,63}\Z")
ACTIVE = frozenset(["running", "waiting"])
LIVE = frozenset(["spawned", "running", "waiting", "quiet"])  # a result may land on these

SYSTEM = {
  "plan": ("You estimate the progress of a coding agent on the user's latest prompt (the Goal). "
           "Earlier prompts and the agent message they answer, when given, say what a short "
           "prompt such as \"continue\", \"yes\" or numbered answers refers to. "
           "Plan only the work that prompt asks for, not the project's wider roadmap: if it asks "
           "to investigate, explain or not implement yet, the steps are reading, tracing and "
           "writing up, never building. Follow-ups must come from the goal or the digest; never "
           "invent environments, tools or people. Reply with one JSON object and nothing else: "
           "{\"pct\": 0-100, \"milestones\": [3 to 7 short steps for this prompt, at most 60 "
           "characters each], \"followups\": [0 to 3 suggested next steps beyond this prompt, "
           "at most 60 characters each], \"milestones_done\": [1-based numbers of steps already "
           "finished], \"next\": \"the agent's next action, at most 80 characters\", "
           "\"short_title\": \"the session title in at most 24 characters\", \"confidence\": "
           "0 to 1}."),
  "grade": ("You estimate the progress of a coding agent. Reply with one JSON object and "
            "nothing else: {\"pct\": 0-100, \"milestones_done\": [1-based numbers of the "
            "milestones that are finished], \"next\": \"the agent's next action, at most 80 "
            "characters\", \"loop\": true if it keeps repeating the same action without "
            "progress, \"loop_text\": \"what repeats, at most 60 characters\", \"drift\": true "
            "only if it is clearly working on something neither the goal nor its context asked "
            "for (supporting work is never drift: reading code, writing or running tests, docs, "
            "notes, checks, answering the user), \"drift_text\": \"how, at most 60 "
            "characters\", \"confidence\": 0 to 1}. Judge from the digest only."),
  "final": ("You estimate the progress of a coding agent that has just stopped. Reply with one "
            "JSON object and nothing else: {\"pct\": 0-100, \"milestones_done\": [1-based "
            "numbers of the milestones that are finished], \"milestones_skipped\": [1-based "
            "numbers of milestones decided against or out of scope; every other one is still "
            "to do. A milestone the digest or the agent's closing message reports as finished is "
            "done; leave it to do only when the digest shows it was not finished], \"next\": \"what is left or what the user should do next, at most 80 "
            "characters\", \"confidence\": 0 to 1}. Judge from the digest only."),
}

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]+")
_WRAPPER = re.compile(r"<[a-z][\w-]*[ >]")
_TOOL_BAD = re.compile(r"[^A-Za-z0-9_.:-]")
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)
_TIME = re.compile(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)")


class CallError(Exception):
  """A model call that failed. Carries what it cost anyway; usd None means unknown."""

  def __init__(self, msg, usage=None, usd=None, ms=None):
    Exception.__init__(self, msg)
    self.usage = usage or {}
    self.usd = usd
    self.ms = ms


class NoModel(CallError):
  """No call was made: the setting names no usable model."""


# ---------- settings and status ----------

def _settings(settings):
  return settings if settings is not None else config.load()


def enabled(settings=None):
  return bool(_settings(settings).get_bool("estimator"))


def _cap(s):
  v = s.get_float("estimator_cap")
  return 0.0 if v is None else v


def status(now=None, settings=None):
  """What the footer needs: on, cap, today, month (USD), paused (on and the cap is reached)."""
  s = _settings(settings)
  on, cap = enabled(s), _cap(s)
  today = _spent(now)
  unreadable = _unreadable(now)
  return {"on": on, "cap": cap, "today": today,
          "month": round(ledger.month_total("estimator", now) + _unbooked(now), 6),
          "paused": on and (unreadable or today >= cap), "unreadable": unreadable}


# ---------- one in flight per agent ----------

_HELD = {}  # agent id -> the fd that holds its flock


def _dir():
  return os.path.join(store.state_root(), "estimator")


def _lock_path(agent_id):
  return os.path.join(_dir(), store._stem(agent_id) + ".lock")


def _spawn_path(agent_id):
  return os.path.join(_dir(), store._stem(agent_id) + ".spawn")


def in_flight(agent_id):
  """True while some process holds the agent's lock (a probe: it takes nothing)."""
  try:
    fd = os.open(_lock_path(agent_id), os.O_RDONLY)
  except OSError:
    return False
  try:
    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    return False
  except OSError:
    return True
  finally:
    os.close(fd)


def acquire(agent_id):
  """Take the agent's lock for as long as this process lives or until `release`. The file is
  never removed, so there is nothing stale to take over: the kernel drops a dead holder's
  flock."""
  path = _lock_path(agent_id)
  try:
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
  except OSError:
    return False
  for i in range(3):  # a probe in another process holds it for a moment
    try:
      fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
      break
    except OSError:
      if i == 2:
        os.close(fd)
        return False
      time.sleep(0.01)
  try:
    os.ftruncate(fd, 0)
    os.write(fd, ("%d\n" % os.getpid()).encode())
  except OSError:
    pass
  _HELD[agent_id] = fd
  return True


def release(agent_id):
  fd = _HELD.pop(agent_id, None)
  if fd is not None:
    try:
      os.close(fd)
    except OSError:
      pass


def _claim_spawn(agent_id):
  """Make the agent's spawn marker; False while a fresh one exists (it is the hook's only
  throttle: the model call has not started, so no lock is held yet)."""
  path = _spawn_path(agent_id)
  try:
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
  except OSError:
    return False
  for _ in range(2):
    try:
      os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
      return True
    except FileExistsError:
      try:
        age = time.time() - os.stat(path).st_mtime
      except OSError:
        continue
      if 0 <= age < SPAWN_TTL:
        return False
      dead = "%s.%s.dead" % (path, os.urandom(4).hex())
      try:
        os.rename(path, dead)  # one winner
        os.unlink(dead)
      except OSError:
        pass
    except OSError:
      return False
  return False


# ---------- spend the ledger would not take ----------

def _unbooked_path(now):
  return os.path.join(_dir(), "unbooked-%s.json" % ledger.day_of(now))


def _unbooked(now=None):
  """USD of the day's calls that are in the sidecar and not in the ledger."""
  try:
    with open(_unbooked_path(now), "r") as f:
      v = json.load(f).get("usd")
    return round(v, 6) if state.finite_number(v) and v >= 0 else 0.0
  except (OSError, ValueError, AttributeError, RecursionError):
    return 0.0


def _unbooked_add(usd, now=None):
  """Add to the day's sidecar under its own flock. Never raises."""
  path = _unbooked_path(now)
  try:
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
  except OSError:
    return
  try:
    fcntl.flock(fd, fcntl.LOCK_EX)
    raw = os.read(fd, 4096)
    try:
      cur = json.loads(raw).get("usd")
    except (ValueError, AttributeError, RecursionError):
      cur = 0.0
    cur = cur if state.finite_number(cur) and cur >= 0 else 0.0
    os.ftruncate(fd, 0)
    os.lseek(fd, 0, os.SEEK_SET)
    os.write(fd, json.dumps({"usd": round(cur + usd, 6)}).encode())
    keep = os.path.basename(path)
    for name in os.listdir(_dir()):  # older days are in the past: let them go
      if name.startswith("unbooked-") and name != keep:
        try:
          os.unlink(os.path.join(_dir(), name))
        except OSError:
          pass
  except (OSError, ValueError):
    pass
  finally:
    os.close(fd)


def _spent(now=None):
  """The day's estimator spend: the ledger plus what it would not take."""
  return round(ledger.spent_today("estimator", now) + _unbooked(now), 6)


def _parses(path):
  """False when the file exists and is not a readable JSON object."""
  try:
    with open(path, "rb") as f:
      raw = f.read(ledger.MAX_FILE + 1)
  except FileNotFoundError:
    return True
  except OSError:
    return False
  try:
    return len(raw) <= ledger.MAX_FILE and isinstance(json.loads(raw), dict)
  except (ValueError, RecursionError):
    return False


def _unreadable(now=None):
  """True when the day's spend cannot be known: its ledger file, the quarantined copy of an
  earlier one or the sidecar exists and does not parse."""
  day = os.path.join(ledger.ledger_dir(), ledger.day_of(now) + ".json")
  return not all(_parses(p) for p in (day, day + ledger.BAD, _unbooked_path(now)))


def _paused(s, now):
  """The cap is reached, or the spend is unknown (the cap fails closed)."""
  return _spent(now) >= _cap(s) or _unreadable(now)


# ---------- the decision ----------

def _num(v):
  return v if state.finite_number(v) else None


def _est(rec):
  e = rec.get("est")
  return e if isinstance(e, dict) else {}


def _other(source):
  """The module that reads and calls for a harness other than Claude's; None for Claude's."""
  if source == "pi":
    from . import estimator_pi
    return estimator_pi
  return None


def _eligible(rec, s, states):
  """The run key of a top-level interactive record in `states` that has a transcript of a kind
  we can read, else None. One without a source is Claude's."""
  if not s.get_bool("estimator") or not state.valid_record(rec):
    return None
  if rec["state"] not in states or rec.get("parent") or rec.get("headless") or not rec.get("pane"):
    return None
  if rec.get("source") not in (None, "claude", "pi"):
    return None
  path = rec.get("transcript")
  if not isinstance(path, str) or not path:
    return None
  return _num(rec.get("run_since"))


def due(rec, now=None, settings=None, held=False):
  """'plan', 'grade' or None for an agent record. `held`: the caller owns the agent's lock."""
  now = time.time() if now is None else now
  s = _settings(settings)
  run = _eligible(rec, s, ACTIVE)
  if run is None or (not held and in_flight(rec["id"])):
    return None
  est = _est(rec)
  last = max(_num(rec.get("est_at")) or 0, _num(est.get("try")) or 0)
  if est.get("fail_run") == run:
    if (_num(est.get("fails")) or 0) >= MAX_FAILS:
      return None
  if now - last < MIN_GAP:
    return None
  ms = rec.get("milestones")
  want = None
  if est.get("run") != run or not isinstance(ms, list) or not ms:
    want = "plan" if now - run >= PLAN_AFTER else None
  else:
    ticks = (_num(rec.get("ticks")) or 0) - (_num(est.get("ticks")) or 0)
    every = max(1, s.get_int("estimator_ticks") or 1)
    mins = max(1, s.get_int("estimator_minutes") or 1)
    if ticks >= every or now - last >= mins * 60:
      want = "grade"
  if want and _paused(s, now):
    return None
  return want


def due_final(rec, now=None, settings=None, held=False):
  """'final' when a finished run is owed its last grade, else None: a done record with a plan
  for this run, not yet graded after the stop, not backing off, under the cap. It classes
  every step (done, skipped, still to do), so it is owed however few tools ran since the
  last grade."""
  now = time.time() if now is None else now
  s = _settings(settings)
  run = _eligible(rec, s, frozenset(["done"]))
  if run is None or (not held and in_flight(rec["id"])):
    return None
  est = _est(rec)
  ms = rec.get("milestones")
  if est.get("run") != run or not isinstance(ms, list) or not ms or est.get("final") == run:
    return None
  if est.get("fail_run") == run and (_num(est.get("fails")) or 0) > 0:
    if (_num(est.get("fails")) or 0) >= MAX_FAILS or now - (_num(est.get("try")) or 0) < MIN_GAP:
      return None
  if _paused(s, now):
    return None
  return "final"


# ---------- the digest ----------

def _clean(v, n):
  v = _CTRL.sub(" ", _ANSI.sub("", v)).strip()
  return " ".join(v.split())[:n]


def _text(content):
  """The text of a message's content, without wrapper blocks (<ide_selection>, <command-name>,
  <system-reminder>: each text block is judged on its own); None when it carries a tool
  result."""
  if isinstance(content, str):
    content = [{"type": "text", "text": content}]
  if not isinstance(content, list):
    return None
  parts = []
  for b in content:
    if not isinstance(b, dict):
      continue
    if b.get("type") == "tool_result":
      return None
    if b.get("type") == "text" and isinstance(b.get("text"), str) \
        and not _WRAPPER.match(_clean(b["text"], MAX_GOAL)):
      parts.append(b["text"])
  return "\n".join(parts)


def _epoch(stamp):
  m = _TIME.match(stamp) if isinstance(stamp, str) else None
  if not m:
    return None
  import calendar
  try:
    return calendar.timegm(tuple(int(x) for x in m.groups()) + (0, 0, 0))
  except (ValueError, OverflowError):  # month 13 and the like: no usable stamp
    return None


def _chunk(path, tail, size=None):
  """Complete lines from the head or the tail of the file, `size` bytes of it when given."""
  with open(path, "rb") as f:
    n = size or (TAIL_BYTES if tail else HEAD_BYTES)
    size = os.fstat(f.fileno()).st_size
    start = max(0, size - n) if tail else 0
    f.seek(start)
    data = f.read(n)
  if tail and start > 0:
    data = data[data.find(b"\n") + 1:]
  elif not tail and size > n:
    data = data[:data.rfind(b"\n") + 1]
  out = []
  for raw in data.split(b"\n"):
    try:
      o = json.loads(raw)
    except (ValueError, RecursionError):
      continue
    if isinstance(o, dict) and not o.get("isSidechain"):
      out.append(o)
  return out


def _prompt(o):
  if o.get("type") != "user" or o.get("isMeta") or not isinstance(o.get("message"), dict):
    return None
  t = _text(o["message"].get("content"))
  t = _clean(t, MAX_GOAL) if t else ""
  return t if t and not t.startswith("[Request interrupted") else None


def _said(o):
  """The text of an assistant line, None when it has none."""
  if o.get("type") != "assistant" or not isinstance(o.get("message"), dict):
    return None
  blocks = o["message"].get("content")
  parts = [b["text"] for b in blocks if isinstance(b, dict) and b.get("type") == "text"
           and isinstance(b.get("text"), str)] if isinstance(blocks, list) else []
  return _clean("\n".join(parts), 100000) or None


def _ends(t, n):
  """t within n characters, keeping its start and its end (a question list sits at either)."""
  if len(t) <= n:
    return t
  h = (n - 3) // 2
  return t[:h] + " \u2026 " + t[len(t) - (n - 3 - h):]


def goal_of(lines):
  """The goal text from transcript lines: the latest prompt, the prompts before it while they
  stay short (a "continue", a "yes", numbered answers), and the agent message those answer.
  None without a prompt."""
  prompts, context, looking = [], None, False
  for o in reversed(lines):
    p = _prompt(o)
    if p:
      if prompts and (sum(map(len, prompts)) >= SHORT_GOAL or len(prompts) >= MAX_PROMPTS):
        break
      prompts.append(p)
      looking = True
      continue
    t = _said(o) if looking else None
    if t:  # the message before the earliest prompt so far
      context, looking = t, False
      if sum(map(len, prompts)) >= SHORT_GOAL:
        break
  if not prompts:
    return None
  out = ["Goal (the user's latest prompt): " + prompts[0]]
  if len(prompts) > 1:
    out.append("Earlier prompts, oldest first: " + " | ".join(reversed(prompts[1:])))
  if context:
    out.append("The agent message these prompts answer: " + _ends(context, MAX_CONTEXT))
  return "\n".join(out)[:MAX_GOAL_TEXT]


def scan(path, since=None, source=None):
  """{goal, notes, tools} from the end of a transcript, None when unreadable or empty.
  Only assistant text and tool names are kept: never a tool input or result. With
  `since`, assistant lines stamped before it are left out."""
  if not isinstance(path, str) or not os.path.isabs(path) or not os.path.isfile(path):
    return None
  other = _other(source)
  try:
    tail = other.lines(path) if other else _chunk(path, True)
    goal = goal_of(tail)
    if not goal and other:
      goal = other.goal(path)
    elif not goal:
      head = _chunk(path, False)
      first = next((i for i, o in enumerate(head) if _prompt(o)), None)
      goal = goal_of(head[:first + 1]) if first is not None else None
  except (OSError, ValueError):
    return None
  notes, tools = [], []
  for o in tail:
    if o.get("type") != "assistant" or not isinstance(o.get("message"), dict):
      continue
    at = _epoch(o.get("timestamp"))
    blocks = o["message"].get("content")
    if not isinstance(blocks, list):
      continue
    for b in blocks:
      if not isinstance(b, dict):
        continue
      if b.get("type") == "text" and isinstance(b.get("text"), str):
        if (since is None or at is None or at > since) and _clean(b["text"], 1):
          notes.append(_clean(b["text"], MAX_NOTE))
      elif b.get("type") == "tool_use" and isinstance(b.get("name"), str):
        if since is None or at is None or at > since:
          tools.append(_TOOL_BAD.sub("_", b["name"])[:40])
  if not goal and not notes and not tools:
    return None
  return {"goal": goal, "notes": notes[-MAX_NOTES:], "tools": tools[-MAX_TOOLS:]}


def _tool_line(tools):
  runs = []
  for t in tools:
    if runs and runs[-1][0] == t:
      runs[-1][1] += 1
    else:
      runs.append([t, 1])
  return ", ".join(t if n == 1 else "%s x%d" % (t, n) for t, n in runs)


def build(rec, purpose):
  """(digest text, goal) for a due record, None when the transcript gives nothing."""
  est = _est(rec)
  graded = purpose in ("grade", "final")
  since = _num(rec.get("est_at")) if graded else None
  got = scan(rec.get("transcript"), since, rec.get("source"))
  if got is None:
    return None
  goal = got["goal"]
  if graded and isinstance(est.get("goal"), str) and est["goal"]:
    goal = est["goal"]
  if not goal:
    return None
  goal = goal[:MAX_GOAL_TEXT]
  out = [goal if goal.startswith("Goal") else "Goal: " + _clean(goal, MAX_GOAL)]
  title = rec.get("title") or (rec.get("label") if _other(rec.get("source")) else None)
  if purpose == "plan" and isinstance(title, str) and title:
    out.append("Session title: " + _clean(title, MAX_LABEL))
  if graded:
    ms = plan_steps(rec.get("milestones"))
    if ms:
      out.append("Milestones:")
      mark = {"done": "x", "skipped": "-"}
      for i, (label, st) in enumerate(ms, 1):
        out.append("[%s] %d. %s" % (mark.get(st, " "), i, _clean(label, MAX_LABEL)))
    prev = "Previous estimate: %s%%" % rec["estimate"] if _num(rec.get("estimate")) is not None \
      else "No previous estimate"
    if isinstance(rec.get("next"), str) and rec["next"]:
      prev += "; it planned next: " + _clean(rec["next"], MAX_NEXT)
    out.append(prev)
  if got["notes"]:
    out.append("Recent assistant notes:")
    out.extend("- " + n for n in got["notes"])
  if got["tools"]:
    out.append("Recent tools: " + _tool_line(got["tools"]))
  room = MAX_DIGEST - sum(len(x) + 1 for x in out[1:])
  if len(out[0]) > room:  # the latest evidence wins over goal context
    out[0] = _ends(out[0], max(room, MAX_GOAL))
  return "\n".join(out)[:MAX_DIGEST], goal


def _status(m):
  st = m.get("status")
  if st in ("done", "skipped", "pending", "followup"):
    return st
  return "done" if m.get("done") else "pending"


def plan_steps(ms):
  """[(label, status)] of a record's milestones without the follow-ups, in order: the
  numbering the model sees."""
  out = []
  for m in ms if isinstance(ms, list) else []:
    if isinstance(m, dict) and isinstance(m.get("label"), str) and m["label"] and _status(m) != "followup":
      out.append((m["label"], _status(m)))
  return out[:MAX_MILESTONES]


def _followups(ms):
  return [m for m in (ms if isinstance(ms, list) else [])
          if isinstance(m, dict) and isinstance(m.get("label"), str) and _status(m) == "followup"]


def digest(rec, purpose, path=None):
  """The digest text alone (see build); `path` overrides the record's transcript."""
  if path is not None:
    rec = dict(rec, transcript=path)
  got = build(rec, purpose)
  return got[0] if got else None


# ---------- the reply ----------

def _json(text):
  if not isinstance(text, str):
    raise ValueError("no reply")
  t = text.strip()
  cands = [t]
  m = _FENCE.search(t)
  if m:
    cands.append(m.group(1).strip())
  if "{" in t and "}" in t:
    cands.append(t[t.index("{"):t.rindex("}") + 1])
  for c in cands:
    try:
      obj = json.loads(c)
    except (ValueError, RecursionError):
      continue
    if isinstance(obj, dict):
      return obj
  raise ValueError("reply is not a JSON object")


def _number(v, what):
  if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
    raise ValueError("bad %s" % what)
  return v


def _nums(v, n, renum=None):
  if isinstance(v, bool):
    raise ValueError("bad milestone numbers")
  if isinstance(v, int):
    v = list(range(1, min(v, n) + 1))
  elif not isinstance(v, list):
    raise ValueError("bad milestone numbers")
  nums = [d for d in v if isinstance(d, int) and not isinstance(d, bool) and 1 <= d <= n]
  if renum is not None:
    nums = [renum[d] for d in nums if d in renum]
  return sorted(set(nums))


def _flag(obj, key):
  """(on, text) for a loop or drift opinion; text only when on."""
  on = obj.get(key) is True
  t = obj.get(key + "_text")
  return on, (_clean(t, MAX_FLAG_TEXT) or None) if on and isinstance(t, str) else None


def parse_reply(text, purpose, n_milestones=0):
  """{pct, done, next, conf[, milestones, followups, short_title][, skipped][, loop,
  loop_text, drift, drift_text]} from the model's text; ValueError if unusable. pct is
  clamped and rounded to a 5-step bucket; done and skipped are 1-based milestone numbers. A
  plan's milestones are numbered as the model listed them, then the empty ones are dropped,
  so a done number keeps pointing at the step the model meant."""
  obj = _json(text)
  pct = min(100.0, max(0.0, _number(obj.get("pct"), "pct")))
  out = {"pct": int(pct / 5.0 + 0.5) * 5}
  renum = None
  if purpose == "plan":
    ms = obj.get("milestones")
    if not isinstance(ms, list):
      raise ValueError("no milestones")
    kept = [(i, _clean(m, MAX_LABEL)) for i, m in enumerate(ms, 1) if isinstance(m, str)]
    kept = [(i, l) for i, l in kept if l][:MAX_MILESTONES]
    if len(kept) < MIN_MILESTONES:
      raise ValueError("need %d to %d milestones" % (MIN_MILESTONES, MAX_MILESTONES))
    out["milestones"] = [l for _, l in kept]
    renum = {i: n for n, (i, _) in enumerate(kept, 1)}
    n_milestones = len(ms)
    fu = obj.get("followups")
    fu = [_clean(f, MAX_LABEL) for f in fu if isinstance(f, str)] if isinstance(fu, list) else []
    out["followups"] = [f for f in fu if f][:MAX_FOLLOWUPS]
    st = obj.get("short_title")
    st = _clean(st, MAX_SHORT) if isinstance(st, str) else ""
    if st:
      out["short_title"] = st
  out["done"] = _nums(obj.get("milestones_done", []), n_milestones, renum)
  if purpose == "final":
    skipped = obj.get("milestones_skipped", [])
    out["skipped"] = [d for d in _nums(skipped, n_milestones) if d not in out["done"]]
  if purpose == "grade":
    out["loop"], out["loop_text"] = _flag(obj, "loop")
    out["drift"], out["drift_text"] = _flag(obj, "drift")
  nxt = obj.get("next")
  nxt = _clean(nxt, MAX_NEXT) if isinstance(nxt, str) else ""
  if not nxt:
    raise ValueError("no next")
  out["next"] = nxt
  conf = _number(obj.get("confidence"), "confidence")
  if 1 < conf <= 100 and conf == int(conf):  # a whole percentage; 1.5 is neither
    conf = conf / 100.0
  if not 0 <= conf <= 1:
    raise ValueError("bad confidence")
  out["conf"] = round(conf, 2)
  return out


# ---------- the model ----------

def _model(s):
  m = s.get_str("estimator_model")
  return m if isinstance(m, str) and MODEL_OK.match(m) else config.DEFAULTS["estimator_model"]


def claude_argv(prompt, purpose, model):
  """The cheapest hook-safe `claude -p` call."""
  return ["claude", "-p", "--model", model, "--output-format", "json", "--tools", "",
          "--setting-sources", "", "--strict-mcp-config", "--no-session-persistence",
          "--disable-slash-commands", "--settings", "{}", "--max-budget-usd", MAX_BUDGET,
          "--system-prompt", SYSTEM[purpose], prompt]


def _usage(out):
  u = out.get("usage") if isinstance(out.get("usage"), dict) else {}
  got = {}
  for k, src in (("tokens_in", "input_tokens"), ("tokens_out", "output_tokens"),
                 ("cache_read", "cache_read_input_tokens"),
                 ("cache_write", "cache_creation_input_tokens")):
    v = u.get(src)
    got[k] = int(v) if state.finite_number(v) and v >= 0 else 0
  mu = out.get("modelUsage")
  if isinstance(mu, dict) and mu and isinstance(next(iter(mu)), str):
    got["model"] = next(iter(mu))
  return got


def _workdir():
  """An empty directory under the state root to run the model in, so it sees no project."""
  d = os.path.join(store.state_root(), "estimator", "cwd")
  try:
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d
  except OSError:
    return None


def _kill_group(p):
  try:
    os.killpg(p.pid, signal.SIGKILL)
  except OSError:
    try:
      p.kill()
    except OSError:
      pass


def _reply(stdout, code=0):
  """(text, usage, usd) from the JSON a `claude -p` call printed, None when it is none. text is
  None for a call that failed, usd when it did not say what it cost."""
  try:
    out = json.loads(stdout)
  except (ValueError, RecursionError, TypeError):
    return None
  if not isinstance(out, dict):
    return None
  usd = out.get("total_cost_usd")
  text = out.get("result")
  return (text if isinstance(text, str) and not out.get("is_error") else None, _usage(out),
          float(usd) if state.finite_number(usd) and usd >= 0 else None)


def call_model(prompt, purpose, settings=None, source=None):
  """(text, usage, usd, ms). usage: tokens_in, tokens_out, cache_read, cache_write, model.
  usd is None when the call did not say what it cost (a timeout is booked at MAX_BUDGET, what
  the call could have cost at most). Raises CallError, carrying the cost
  when it is known. The model runs as a process-group leader, so a timeout takes its
  children with it."""
  s = _settings(settings)
  other = _other(source)
  model = other.model_of(s) if other else _model(s)
  if not model:
    raise NoModel("no usable name in %s" % other.SETTING, usd=0.0)
  env = dict(os.environ, SWD_ESTIMATOR="1",
             **(other.ENV if other else {"CLAUDE_CODE_MAX_OUTPUT_TOKENS": MAX_OUTPUT_TOKENS}))
  for k in ("TMUX", "TMUX_PANE"):
    env.pop(k, None)
  fake = os.environ.get("SWD_ESTIMATOR_CMD")
  if fake:
    argv, stdin, data = [fake, purpose], subprocess.PIPE, prompt
  elif other:
    argv, stdin, data = other.argv(prompt, purpose, model), subprocess.DEVNULL, None
  else:
    argv, stdin, data = claude_argv(prompt, purpose, model), subprocess.DEVNULL, None
  if not other:
    return _call(argv, stdin, data, env, _workdir(), _reply)
  try:
    cwd = other.workdir()
  except OSError as e:
    raise CallError("no folder to run the model in: %s" % type(e).__name__, usd=0.0)
  try:
    return _call(argv, stdin, data, env, cwd, _reply if fake else other.reply)
  finally:
    shutil.rmtree(cwd, True)


def _call(argv, stdin, data, env, cwd, reply):
  """Run the command of call_model and read what it printed with `reply`."""
  t0 = time.time()

  def took():
    return int((time.time() - t0) * 1000)

  try:
    p = subprocess.Popen(argv, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         env=env, cwd=cwd, encoding="utf-8", errors="replace",
                         start_new_session=True)
  except (OSError, ValueError) as e:
    raise CallError("cannot run the model: %s" % type(e).__name__, usd=0.0, ms=took())
  try:
    stdout, _ = p.communicate(data, timeout=TIMEOUT)
  except subprocess.TimeoutExpired:
    _kill_group(p)
    try:
      p.communicate(timeout=5)
    except Exception:
      pass
    raise CallError("timed out after %ss" % TIMEOUT, usd=float(MAX_BUDGET), ms=took())
  except BaseException:
    _kill_group(p)
    raise
  ms = took()
  got = reply(stdout, p.returncode)
  if got is None:
    raise CallError("exit %s, no JSON result" % p.returncode, ms=ms)
  text, usage, usd = got
  if p.returncode != 0 or text is None:
    raise CallError("model call failed (exit %s)" % p.returncode, usage, usd, ms)
  return text, usage, usd, ms


# ---------- run ----------

def _lands(rec, run_key, purpose):
  """True when a result for `run_key` may be written to rec: an active record of that run,
  or for the final grade a finished one (done, or seen since: the run key is dropped then)."""
  if not isinstance(rec, dict):
    return False
  run = rec.get("run_since")
  if purpose == "final":
    # the plan must still be this run's: a newer run clears the milestones
    return (rec.get("state") in ("done", "idle") and run in (run_key, None)
            and _est(rec).get("run") == run_key and bool(rec.get("milestones"))
            and isinstance(rec["milestones"], list))
  return rec.get("state") in LIVE and run == run_key


def _apply(agent_id, run_key, purpose, parsed, goal, ticks, now):
  """Write the outcome to the record; False when it moved on (gone, finished, a new run)."""
  box = {}

  def fn(rec):
    if not _lands(rec, run_key, purpose):
      box["stale"] = True
      return rec
    r = dict(rec)
    est = dict(_est(rec))
    if parsed is None:
      fails = (_num(est.get("fails")) or 0) if est.get("fail_run") == run_key else 0
      est.update({"fails": int(fails) + 1, "fail_run": run_key, "try": now})
      r["est"] = est
      return r
    done, skipped = set(parsed["done"]), set(parsed.get("skipped") or ())
    if purpose != "plan":  # a step once done stays done, whatever a later grade lists
      done |= {i for i, (_, st) in enumerate(plan_steps(rec.get("milestones")), 1) if st == "done"}
      skipped -= done

    def step(label, i):
      st = "done" if i in done else "skipped" if i in skipped else "pending"
      return {"label": label, "status": st, "done": st == "done"}
    if purpose == "plan":
      est.pop("drift_n", None)  # a new plan, a new count
      r["milestones"] = [step(l, i) for i, l in enumerate(parsed["milestones"], 1)] + \
        [{"label": l, "status": "followup", "done": False} for l in parsed.get("followups") or ()]
      if parsed.get("short_title"):
        r["short_title"] = parsed["short_title"]
    elif isinstance(r.get("milestones"), list):
      r["milestones"] = [step(l, i) for i, (l, _) in enumerate(plan_steps(r["milestones"]), 1)] + \
        _followups(r["milestones"])
    if purpose == "grade":
      # drift shows only once DRIFT_AFTER grades in a row see it: one odd reading is noise
      before = int(_num(est.get("drift_n")) or 0)
      seen = before + 1 if parsed.get("drift") else 0
      est["drift_n"] = seen
      for key in ("loop", "drift"):
        flag, text = ("loop_est", "loop_text") if key == "loop" else ("drift", "drift_text")
        if parsed.get(key) and (key == "loop" or seen >= DRIFT_AFTER):
          r[flag] = True
          if parsed.get(key + "_text"):
            r[text] = parsed[key + "_text"]
          else:
            r.pop(text, None)
        else:
          r.pop(flag, None)
          r.pop(text, None)
    r.update({"estimate": parsed["pct"], "next": parsed["next"], "est_at": now,
              "est_conf": parsed["conf"]})
    est.update({"run": run_key, "ticks": ticks, "goal": goal, "try": now, "fails": 0})
    if purpose == "final":
      est["final"] = run_key
    r["est"] = est
    return r

  store.update(agent_id, fn)
  return not box.get("stale")


def run(agent_id, purpose=None, now=None, settings=None):
  """One checkpoint for an agent: 'ok', 'failed', 'stale' (the record moved on during the
  call) or 'skipped' (not due, or one already in flight). Never raises."""
  if os.environ.get("SWD_ESTIMATOR"):  # we are inside the model call's own process tree
    return "skipped"
  try:
    return _run(agent_id, purpose, time.time() if now is None else now, _settings(settings))
  except Exception:
    return "failed"


def _want(rec, purpose, now, s, held):
  if purpose == "final":
    return due_final(rec, now, s, held=held)
  want = due(rec, now, s, held=held)
  return want if want and (not purpose or purpose == want) else None


def _clear_spawn(agent_id):
  try:
    os.unlink(_spawn_path(agent_id))
  except OSError:
    pass


def _run(agent_id, purpose, now, s):
  want = _want(store.load(agent_id), purpose, now, s, False)
  if want is None or not acquire(agent_id):
    return "skipped"
  try:
    rec = store.load(agent_id)  # another process may have finished a try since the check
    if _want(rec, want, now, s, True) != want:
      return "skipped"
    got = _checkpoint(agent_id, rec, want, now, s)
    if want != "final":
      # the run may have stopped while this call was in flight: its Stop hook found the lock
      # held and asked for nothing, so the final grade is owed now
      rec = store.load(agent_id)
      if due_final(rec, now, s, held=True):
        _checkpoint(agent_id, rec, "final", now, s)
    return got
  finally:
    release(agent_id)
    _clear_spawn(agent_id)


def _try_only(agent_id, run_key, purpose, now):
  """Record a try that gave nothing (backoff); False when the record could not take it."""
  try:
    _apply(agent_id, run_key, purpose, None, None, 0, now)
    return True
  except Exception:
    return False


def _checkpoint(agent_id, rec, want, now, s):
  run_key, source = rec["run_since"], rec.get("source")
  try:
    built = build(rec, want)
  except Exception:
    built = None
  if built is None:  # nothing to ask about: count it as a try, or every hook would respawn us
    _try_only(agent_id, run_key, want, now)
    return "skipped"
  prompt, goal = built
  usage, usd, ms, parsed, called = {}, None, None, None, True
  try:
    text, usage, usd, ms = call_model(prompt, want, s, source)
    parsed = parse_reply(text, want, len(plan_steps(rec.get("milestones"))))
  except CallError as e:
    usage, usd, ms, called = e.usage, e.usd, e.ms, not isinstance(e, NoModel)
  except Exception:
    pass
  if called:
    charge = COST_FLOOR if usd is None else usd
    _book(agent_id, want, usage, charge, ms, parsed is not None, now, s, source)
  try:
    ok = _apply(agent_id, run_key, want, parsed, goal, _num(rec.get("ticks")) or 0, now)
  except Exception:
    _try_only(agent_id, run_key, want, now)
    return "failed"
  if not ok:
    return "stale"
  return "ok" if parsed is not None else "failed"


def _book(agent_id, purpose, usage, usd, ms, ok, now, s, source=None):
  """Put a call's cost in the ledger (one retry); what it will not take goes to the sidecar."""
  other = _other(source)
  model = usage.get("model") or (other.model_name(other.model_of(s) or "") if other else _model(s))
  for _ in range(2):
    try:
      if ledger.note_estimate(
          model=model, tokens_in=usage.get("tokens_in"),
          tokens_out=usage.get("tokens_out"), cache_read=usage.get("cache_read"),
          cache_write=usage.get("cache_write"), usd=usd,
          purpose="grade" if purpose == "final" else purpose, agent=agent_id, ok=ok,
          latency_ms=ms, source=source if other else "claude", now=now):
        return
    except Exception:
      pass
  _unbooked_add(usd, now)


# ---------- spawning (from a hook or swd emit) ----------

def _swd():
  """The launcher beside src/ in a checkout or tarball; `swd` from PATH after a pip install."""
  here = os.path.dirname(os.path.realpath(__file__))
  launcher = os.path.join(os.path.dirname(os.path.dirname(here)), "bin", "swd")
  if os.path.isfile(launcher):
    return launcher
  return shutil.which("swd") or launcher


def spawn(agent_id, purpose):
  """Start `swd estimate <id> <purpose>` detached. Never raises, never waits."""
  try:
    subprocess.Popen([_swd(), "estimate", agent_id, purpose], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, close_fds=True)
  except (OSError, ValueError):
    pass


def maybe_spawn(agent_id, now=None, settings=None, purpose=None):
  """For a hook or `swd emit`: spawn the estimator when a checkpoint is due. Costs one settings
  read when the estimator is off. Call it after every event of a top-level agent (plan and grade
  checkpoints) and, when its run is done, with purpose="final". At most one child per
  SPAWN_TTL seconds per agent. Returns the purpose spawned, else None."""
  if os.environ.get("SWD_ESTIMATOR"):
    return None
  try:
    s = _settings(settings)
    if not enabled(s):
      return None
    want = _want(store.load(agent_id), purpose, time.time() if now is None else now, s, False)
    if want and _claim_spawn(agent_id):
      spawn(agent_id, want)
      return want
    return None
  except Exception:
    return None
