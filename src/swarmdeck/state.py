"""Agent state machine, urgency roll-ups and reap rules. Pure: no I/O, no clock."""
import math
import re

# A parent that ended its turn while subagents still work. Only effective_state gives it; no
# record ever holds it
DELEGATING = "delegating"
# An idle agent whose prompt cache has run out (see mark_cold), given by effective_state alone too
ASLEEP = "asleep"
# Most urgent first (spec R1)
URGENCY = ("waiting", "error", "done", "quiet", DELEGATING, "running", "spawned", "idle", ASLEEP)
# "gone" is a tombstone left by `end`: terminal, never rolled up
GONE = "gone"
STATES = frozenset(URGENCY) | {GONE}
GONE_KEEP = 60
QUIET_AFTER = 300
# Recently ended tool ids kept per record, to drop a late tool_start (async hooks)
MAX_ENDED = 16
# In-flight tools kept per record as {id: [name, fingerprint, start]}: to bind a permission request
# to its tool, and to show an earlier one when the last one ends first
MAX_FPS = 32
# Calls that started this close together are of one message. An earlier one still in flight may have
# been refused: that sends no end, so it is not shown again
SAME_MESSAGE = 2.0
# A new tool starting this long after a wait began means the dialog was rejected
MOVED_ON_AFTER = 2.0
# A compaction older than this lost its PostCompact
COMPACT_MAX = 600
# A new session nobody prompts for this long settles to idle
NEW_FOR = 600
# A subagent silent for this long, whatever it was running, died without a stop event
LOST_AFTER = 1800
# Seconds a killed subagent's last async hook may be stamped after the end of its parent's turn
BG_SLACK = 2.0
# The same tool call (tool and input) this many times in a row is a loop
LOOP_AT = 3

# Where a record is shown. A background session (`bg`, its harness's id for it) has these only
# while a pane shows it: `view_pid` is the process that does
PANE_KEYS = ("pane", "window", "tmux_socket", "tmux_pid", "view_pid")

_ANY = None
_ACTIVE = frozenset(["spawned", "running", "waiting", "quiet"])
AT_REST = frozenset(["done", "idle"])

# event -> (target state, allowed source states or _ANY)
# A late tool_end/done after an interrupt or error must not resurrect the agent.
_RULES = {
  "spawn": ("spawned", frozenset(["idle"])),
  "prompt": ("running", _ANY),
  "tool_start": ("running", _ANY),
  "compact": ("running", _ANY),
  # PostCompact; the target is overridden by the `resume` state, see apply_event
  "compact_end": ("running", _ANY),
  "tool_end": ("running", _ACTIVE),
  "wait": ("waiting", _ANY),
  "done": ("done", _ACTIVE),
  "error": ("error", _ANY),
  "interrupt": ("idle", _ANY),
  "seen": ("idle", frozenset(["done", "error"])),
}
# These need an existing record
_NEEDS_RECORD = frozenset(["interrupt", "seen"])
# Owned by the state machine; an event cannot set them directly
_RESERVED = frozenset(["id", "event", "ts", "state", "state_since", "kind",
                       "tool", "tool_since", "ticks", "wait_tool", "ended_tools", "resume",
                       "wait_since", "held_tool", "held_id", "tool_fps", "fp", "wait_on",
                       "run_since", "alerted", "alert_held", "milestones", "next", "est", "est_at",
                       "est_conf", "fp_last", "fp_rep", "loop", "loop_est", "loop_text",
                       "drift", "drift_text", "resume_run", "home", "face", "cold", "active_at",
                       "heard_at", "start_at", "shown_id", "again"])
# `estimate` stays open to `swd emit --estimate` (spec R12). The estimator's own bookkeeping
# is reserved above. All of these are for one run; a new run starts without them
_RUN_KEYS = ("estimate", "milestones", "next", "est_at", "est_conf", "fp_last", "fp_rep", "loop",
             "loop_est", "loop_text", "drift", "drift_text")
_UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z", re.I)
# A subagent only lifts its parent's state when it needs the user
_BUBBLE = frozenset(["waiting", "error"])


def urgency_rank(s):
  return URGENCY.index(s)


def most_urgent(states):
  states = list(states)
  return min(states, key=urgency_rank) if states else None


def finite_number(v):
  if isinstance(v, bool) or not isinstance(v, (int, float)):
    return False
  try:
    return math.isfinite(v)
  except OverflowError:
    return False


def coerce_pid(v):
  """int pid from an int or a numeric string; None when it is neither."""
  if isinstance(v, bool):
    return None
  if isinstance(v, int):
    return v
  if isinstance(v, str) and v.isascii() and v.isdigit():
    return int(v)
  return None


def valid_record(rec):
  """True when rec is safe for the roll-ups. None counts as absent."""
  if not isinstance(rec, dict):
    return False
  if not isinstance(rec.get("id"), str) or not rec["id"]:
    return False
  if not isinstance(rec.get("state"), str) or rec["state"] not in STATES:
    return False
  if not finite_number(rec.get("ts")):
    return False
  for k in ("parent", "window", "pane"):
    if rec.get(k) is not None and not isinstance(rec[k], str):
      return False
  pid = rec.get("pid")
  return pid is None or (isinstance(pid, int) and not isinstance(pid, bool))


def _live(records):
  """Valid, non-tombstone records."""
  return [r for r in records if valid_record(r) and r["state"] != GONE]


def _headless(rec):
  return bool(rec.get("headless")) or not (rec.get("pane") or rec.get("bg"))


def _another_call(rec, ev):
  """Whether a tool_end is about another call than the one rec shows."""
  tid, shown = ev.get("tool_id"), rec.get("shown_id")
  if tid and shown:
    return tid != shown
  return bool(ev.get("tool")) and ev["tool"] != rec["tool"]


def _earlier(rec, ev):
  """(id, tool, start) of the call in flight to show instead of the one a tool_end ended, or None:
  the last of those that started together with it. A start that is not known never matches.
  An end without an id leaves its call in flight, so the one shown and those of its name may be over."""
  tid, name = ev.get("tool_id"), ev.get("tool")
  if rec is None or not (tid or name):
    return None
  fps = rec.get("tool_fps") or {}
  ended = ((fps.get(tid) or [])[2:] or [rec.get("tool_since")])[0]
  best = None
  for i, v in fps.items():
    if i == tid or not tid and (i == rec.get("shown_id") or v[0] == name):
      continue
    if ended is None or len(v) < 3 or abs(v[2] - ended) > SAME_MESSAGE:
      continue
    if best is None or v[2] >= best[2]:
      best = i, v[0] or "tool", v[2]
  return best


def _clear_call(rec, ev):
  """rec less what it holds of its own call, for a tool_end that does not drive the state."""
  tid = ev.get("tool_id")
  if ev["event"] != "tool_end" or not tid or rec is None:
    return rec
  fps = rec.get("tool_fps") or {}
  shown, held = rec.get("shown_id") == tid, "held_tool" in rec and rec.get("held_id") == tid
  if tid not in fps and not shown and not held:
    return rec
  gone = {"tool_fps"}
  if shown:
    gone.update(("tool", "tool_since", "shown_id"))
  if held:  # it ended while a subagent waited: not to be shown again
    gone.update(("held_tool", "held_id"))
  r = {k: v for k, v in rec.items() if k not in gone}
  left = {i: v for i, v in fps.items() if i != tid}
  if left:
    r["tool_fps"] = left
  earlier = _earlier(rec, ev)
  if earlier and shown:
    r["shown_id"], r["tool"], r["tool_since"] = earlier
  if earlier and held:
    r["held_id"], r["held_tool"] = earlier[0], list(earlier[1:])
  return r


def apply_event(rec, ev):
  """Apply one event to rec (or None). Returns (status, rec).

  status: applied | stale (older than stored ts) | ignored | gone (end event).
  An end event leaves a tombstone {id, state: "gone", ts} so late events are
  dropped as stale; only a newer spawn revives it.
  Input records are never mutated; a dropped or ignored event returns rec as is, except that an
  ignored spawn notes when it came, and a tool_end that is stale or not the one waited on still
  takes its call off the record.
  Raises ValueError on a missing id or event, or a non-finite ts.
  """
  agent_id = ev.get("id")
  if not isinstance(agent_id, str) or not agent_id:
    raise ValueError("event needs a non-empty string id")
  name = ev.get("event")
  if not isinstance(name, str) or not name:
    raise ValueError("event needs an event name")
  ts = ev.get("ts")
  if not finite_number(ts):
    raise ValueError("event needs a finite numeric ts")
  if rec is not None and ts < rec.get("ts", 0):
    return "stale", _clear_call(rec, ev)
  cur = rec["state"] if rec is not None else None
  if name == "end":
    if cur == GONE:
      return "ignored", rec
    return "gone", {"id": agent_id, "state": GONE, "ts": ts}
  if cur == GONE:
    if name != "spawn" or ts <= rec["ts"]:
      return "ignored", rec
    rec = cur = None
  rule = _RULES.get(name)
  if rule is None or (rec is None and name in _NEEDS_RECORD):
    return "ignored", rec
  to, allowed = rule
  if cur is not None and allowed is not _ANY and cur not in allowed:
    if name == "spawn":  # resumed: its state stays, but it is alive (see _superseded)
      return "ignored", dict(rec, heard_at=ts, start_at=ts)
    return "ignored", rec
  if name == "compact_end":
    # only ends a compaction we know about; a late one after a prompt is stale
    if rec is None or rec.get("tool") != "compacting":
      return "ignored", rec
    to = rec.get("resume") or to
  ended = list(rec.get("ended_tools") or ()) if rec is not None else []
  tid = ev.get("tool_id")
  if name in ("tool_start", "wait") and tid and tid in ended:
    return "ignored", rec
  wait_on = ev.get("wait_on")
  moved_on = False
  if cur == "waiting" and name in ("tool_start", "tool_end"):
    # only the tool we wait on may resume us; a parallel tool must not
    wt = rec.get("wait_tool")
    if wt and (wait_on or tid or ev.get("tool")) != wt:
      # unless a new tool starts well after the wait began: the dialog was rejected
      moved_on = (name == "tool_start" and bool(tid) and ev.get("tool") != wt
                  and ts - rec.get("wait_since", rec.get("state_since", ts)) > MOVED_ON_AFTER)
      if not moved_on:
        return "ignored", _clear_call(rec, ev)

  r = dict(rec) if rec is not None else {"id": agent_id}
  for k, v in ev.items():
    if k not in _RESERVED and v is not None:
      r[k] = v
  if ev.get("pane"):  # back in a pane of its own
    for k in ("bg", "job_dir", "view_pid"):
      r.pop(k, None)
  elif ev.get("bg") and rec is not None and not rec.get("bg"):  # and out of it
    for k in PANE_KEYS:
      r.pop(k, None)
  r["ts"] = ts
  if name != "seen":  # `ts` is also when the user looked; these two are the agent's own
    r["heard_at"] = ts
  if name == "spawn":
    r["start_at"] = ts
  if cur != to:
    r["state_since"] = ts
    r.pop("alert_held", None)
  r["state"] = to
  if ((cur not in _ACTIVE and to in _ACTIVE and name != "compact") or (name == "prompt" and not ev.get("resume_run"))
      or (cur != to and to in _BUBBLE)):
    r["active_at"] = ts  # when it last came to life or needed the user, see shown.py
  # run_since: start of the current run; survives waiting/quiet gaps, kept into done.
  # resume_run (a background task reporting back) carries a done run on instead
  resume = bool(ev.get("resume_run")) and cur == "done" and to == "running" and "run_since" in r
  if resume:
    est = r.get("est")
    if isinstance(est, dict) and "final" in est:
      r["est"] = {k: v for k, v in est.items() if k != "final"}  # a final is owed again
  elif to in ("spawned", "running") and cur not in _ACTIVE:
    r["run_since"] = ts
    for k in _RUN_KEYS:
      if k in _RESERVED or ev.get(k) is None:  # an emitted estimate survives
        r.pop(k, None)
  elif not (cur in _ACTIVE and (to in _ACTIVE or to == "done")):
    r.pop("run_since", None)
  held = rec.get("held_tool") if rec is not None else None
  for k in ("kind", "tool", "tool_since", "shown_id", "wait_tool", "resume", "wait_since", "held_tool",
            "held_id"):
    r.pop(k, None)
  fps = dict(rec.get("tool_fps") or {}) if rec is not None else {}
  if name not in ("tool_start", "tool_end", "wait"):
    fps = {}
  elif name == "tool_end" and tid:
    fps.pop(tid, None)
  elif tid and (ev.get("fp") or name == "tool_start"):
    # also the in-flight set: a tool without a fingerprint still blocks quiet
    since = (fps.get(tid) or [])[2:] or [ts]
    fps[tid] = [ev.get("tool") or "", ev.get("fp") or ""] + since
  if moved_on:
    fps.pop(rec.get("wait_tool"), None)
  while len(fps) > MAX_FPS:
    fps.pop(next(iter(fps)))
  if fps:
    r["tool_fps"] = fps
  else:
    r.pop("tool_fps", None)
  if name == "tool_end" and tid and tid not in ended:
    r["ended_tools"] = (ended + [tid])[-MAX_ENDED:]
  if name == "tool_end" and wait_on and held:
    # a subagent's wait is over: the parent's own call (the Agent tool) is still in flight
    r["tool"], r["tool_since"] = held
    if rec.get("held_id"):
      r["shown_id"] = rec["held_id"]
  # tools run in parallel: the end of one leaves the one shown
  if (name == "tool_end" and rec is not None and rec.get("tool") not in (None, "compacting")
      and _another_call(rec, ev)):
    for k in ("tool", "tool_since", "shown_id"):
      if k in rec:
        r[k] = rec[k]
  # after a subagent's wait only what was held: none of the parent's own calls ended
  if name == "tool_end" and "tool" not in r and not wait_on:
    earlier = _earlier(rec, ev)
    if earlier:
      r["shown_id"], r["tool"], r["tool_since"] = earlier
  if name == "tool_start":
    r["tool"] = ev.get("tool") or "tool"
    r["tool_since"] = ts
    if tid:
      r["shown_id"] = tid
    if not ev.get("again"):  # not the same call, shown again after a dialog
      r["ticks"] = r.get("ticks", 0) + 1
    _note_repeat(r, ev.get("fp"))
  elif name == "compact":
    r["tool"] = "compacting"
    r["tool_since"] = ts
    # a compaction nobody is working through (manual /compact) ends idle, not running
    if rec is not None and rec.get("tool") == "compacting":
      resume = rec.get("resume")
    else:
      resume = "idle" if cur in (None, "idle", "spawned", "done", "error") else None
    if resume:
      r["resume"] = resume
  elif name == "wait":
    if ev.get("kind"):
      r["kind"] = ev["kind"]
    wt = wait_on or tid or ev.get("tool")
    if wt:
      r["wait_tool"] = wt
      same = cur == "waiting" and rec.get("wait_tool") == wt
      r["wait_since"] = rec.get("wait_since", ts) if same else ts
    if wait_on and rec is not None and cur != "waiting" and rec.get("tool"):
      r["held_tool"] = [rec["tool"], rec.get("tool_since", ts)]
      if rec.get("shown_id"):
        r["held_id"] = rec["shown_id"]
  return "applied", r


def _note_repeat(r, fp):
  """Count the same call made again in a row; LOOP_AT in a row sets `loop` to the count."""
  if not fp:
    return
  n = r.get("fp_rep", 0) + 1 if r.get("fp_last") == fp and isinstance(r.get("fp_rep"), int) else 1
  r["fp_last"], r["fp_rep"] = fp, n
  if n >= LOOP_AT:
    r["loop"] = n
  else:
    r.pop("loop", None)


def _expire_compaction(rec, now):
  """A compaction past COMPACT_MAX lost its PostCompact: end it as compact_end would."""
  since = rec.get("tool_since")
  if rec.get("tool") != "compacting" or not finite_number(since) or now - since <= COMPACT_MAX:
    return rec
  r = {k: v for k, v in rec.items() if k not in ("tool", "tool_since", "resume")}
  to = rec.get("resume") or rec.get("state")
  if to != rec.get("state"):
    r["state"] = to
    r["state_since"] = since + COMPACT_MAX
    if to not in _ACTIVE:
      r.pop("run_since", None)
  return r


def _write_off(rec, now):
  """A subagent past LOST_AFTER is idle. One that waits for the user may wait for ever."""
  ts = rec.get("ts")
  if (not rec.get("parent") or rec.get("state") not in ("spawned", "running", "quiet")
      or not finite_number(ts) or now - ts < LOST_AFTER):
    return rec
  r = {k: v for k, v in rec.items() if k not in ("tool", "tool_since", "tool_fps", "run_since")}
  return dict(r, state="idle", state_since=ts + LOST_AFTER)


def derive_quiet(rec, now, after=QUIET_AFTER):
  """running, no tool in flight, no event for `after` seconds -> quiet. A new session
  (spawned, top-level) nobody prompted for NEW_FOR seconds -> idle, as is a subagent silent
  for LOST_AFTER. Also ends a compaction that outlived COMPACT_MAX."""
  rec = _write_off(_expire_compaction(rec, now), now)
  if rec.get("state") == "spawned" and not rec.get("parent"):
    since = rec.get("state_since", rec.get("ts"))
    if finite_number(since) and now - since >= NEW_FOR:
      r = dict(rec, state="idle", state_since=since + NEW_FOR)
      r.pop("run_since", None)
      return r
    return rec
  if rec.get("state") != "running" or rec.get("tool") or rec.get("tool_fps"):
    return rec
  if now - rec.get("ts", now) < after:
    return rec
  r = dict(rec)
  r["state"] = "quiet"
  r["state_since"] = rec["ts"] + after
  return r


def children(records):
  """{parent id: [subagent records]}"""
  out = {}
  for r in _live(records):
    if r.get("parent"):
      out.setdefault(r["parent"], []).append(r)
  return out


def _root(rec, by_id):
  """Top-level ancestor of a subagent, or None when the chain is broken."""
  seen = set()
  while rec.get("parent"):
    if rec["id"] in seen:
      return None
    seen.add(rec["id"])
    rec = by_id.get(rec["parent"])
    if rec is None:
      return None
  return rec


def _families(records):
  """[(top record, [all subagents below it])] for every top-level record."""
  records = _live(records)
  by_id = {r["id"]: r for r in records}
  subs = {r["id"]: [] for r in records if not r.get("parent")}
  for r in records:
    if r.get("parent"):
      root = _root(r, by_id)
      if root is not None:
        subs[root["id"]].append(r)
  return [(by_id[i], s) for i, s in subs.items()]


def _left_behind(rec, sub):
  """Whether sub was over when rec's turn ended, though no stop event said so. Claude lists the
  background subagents then (`bg_agents`, as of `bg_at`): one that is not listed and has done
  nothing since was killed."""
  at, listed = rec.get("bg_at"), rec.get("bg_agents")
  return (finite_number(at) and sub["ts"] <= at + BG_SLACK
          and not (isinstance(listed, list) and sub["id"] in listed))


def working(rec, subs):
  """The subagents still alive for rec, a parent at rest."""
  return [s for s in subs if s["state"] in _ACTIVE and not _left_behind(rec, s)]


def mark_cold(records, cache, now):
  """The records, those of top-level agents with a cold prompt cache as copies with `cold` set.
  cache: {id: {"expires": epoch seconds, 0 when it was not warm}}. An agent it does not know is
  not cold: age alone says nothing."""
  cache = cache if isinstance(cache, dict) else {}
  out = []
  for r in records:
    fact = cache.get(r["id"])
    expires = fact.get("expires") if isinstance(fact, dict) else None
    if finite_number(expires) and expires <= now and not r.get("parent"):
      r = dict(r, cold=True)
    elif r.get("cold"):
      r = {k: v for k, v in r.items() if k != "cold"}
    out.append(r)
  return out


def effective_state(rec, subs):
  """Own state, or `delegating` for a parent at rest whose subagents (nested ones included)
  still work, or `asleep` for an idle one that mark_cold marked. A subagent that needs the user
  lifts a parent that is active or delegating."""
  own = rec["state"]
  if own in AT_REST:
    if not working(rec, subs):
      return ASLEEP if own == "idle" and rec.get("cold") else own
    own, subs = DELEGATING, [s for s in subs if not _left_behind(rec, s)]
  elif own not in _ACTIVE:
    return own
  return most_urgent([own] + [s["state"] for s in subs if s["state"] in _BUBBLE])


def _zero():
  return {s: 0 for s in URGENCY}


def counted(st):
  """The state a roll-up counts: a new session is idle there."""
  return "idle" if st == "spawned" else st


def window_rollup(records):
  """{window: {state, counts, agents, subagents, ids}} for interactive agents."""
  out = {}
  for top, subs in _families(records):
    win = top.get("window")
    if not win or _headless(top):
      continue
    w = out.setdefault(win, {"state": None, "counts": _zero(), "agents": 0,
                             "subagents": 0, "ids": []})
    st = counted(effective_state(top, subs))
    w["counts"][st] += 1
    w["agents"] += 1
    w["subagents"] += len(subs)
    w["ids"].append(top["id"])
    w["state"] = most_urgent([w["state"], st] if w["state"] else [st])
  return out


def global_rollup(records):
  """Pill numbers: interactive agents, and headless runs as their own group."""
  g = {"counts": _zero(), "total": 0, "state": None, "subagents": 0,
       "headless": {"counts": _zero(), "total": 0, "state": None, "subagents": 0}}
  for top, subs in _families(records):
    grp = g["headless"] if _headless(top) else g
    st = counted(effective_state(top, subs))
    grp["counts"][st] += 1
    grp["total"] += 1
    grp["subagents"] += len(subs)
    grp["state"] = most_urgent([grp["state"], st] if grp["state"] else [st])
  return g


def reap_reason(rec, pid_alive=None, pane_alive=None, session_ended=False):
  """Why rec should be removed, or None. None for a fact means unknown."""
  if session_ended:
    return "session_end"
  if pane_alive is False and not _headless(rec) and not rec.get("bg"):
    return "pane_gone"
  if pid_alive is False:
    return "dead_pid"
  return None


def _stray(rec):
  """A top-level Claude record whose id is not a session id (always a UUID): a subagent that
  lost its parent. Other sources pick their own ids."""
  return rec.get("source") == "claude" and not _UUID.match(rec["id"])


def plan_reap(records, alive_pids=None, live_panes=None, old_server=()):
  """{id: reason} for records to remove.

  alive_pids / live_panes None means unknown: never reap on that fact. old_server: ids
  whose pane is not theirs any more though its id is live: it belonged to an earlier tmux
  server on this socket, or their process has left it. Tombstones are not reaped here, see purge_gone.
  """
  records = _live(records)
  alive = None if alive_pids is None else {
    p for p in map(coerce_pid, alive_pids) if p is not None}
  out = {}
  for top, subs in _families(records):
    pid = coerce_pid(top.get("pid"))
    pane = top.get("pane")
    reason = reap_reason(
      top,
      pid_alive=(pid in alive) if alive is not None and pid else None,
      pane_alive=False if top["id"] in old_server and pane
      else (pane in live_panes) if live_panes is not None and pane else None)
    if not reason and _stray(top):
      reason = "no_session"
    if reason:
      out[top["id"]] = reason
      for s in subs:
        out[s["id"]] = "parent_gone"
  families = {s["id"] for _, subs in _families(records) for s in subs}
  for r in records:
    if r.get("parent") and r["id"] not in families:
      out[r["id"]] = "parent_gone"
  return out


def heard(rec):
  """Sorts agents by when they were last heard from themselves. Not by `ts`, which also moves when
  the user looks at the pane. A record without `heard_at` has had no event since that is kept, so
  any other was heard from later; two of them can only go by `ts`."""
  at = rec.get("heard_at")
  return (1, at) if finite_number(at) else (0, rec["ts"])


def owner(records):
  """The agent a pane belongs to, of the top-level records it has: the one heard from last, then
  the one started last. Never one that a reset would clear, see _replaced."""
  start = lambda r: r["start_at"] if finite_number(r.get("start_at")) else 0
  return max(records, key=lambda r: (heard(r), start(r), r["id"]))


def _replaced(r, by):
  """Whether `by` took the place of r in their pane: it was heard from after r was, and did not
  start before it. In doubt (a tie, a record from before these were kept) it did not."""
  known, at = heard(by)
  if not known or at <= heard(r)[1]:  # when that is a `ts`: r was not heard from later
    return False
  mine, its = r.get("start_at"), by.get("start_at")
  return mine is None or finite_number(mine) and finite_number(its) and its > mine


def _superseded(tops, live_panes):
  """Ids of top-level agents that a newer one replaced in their pane. A second live process in the
  pane is an agent of its own, and a background session comes and goes there."""
  by_pane = {}
  for r in tops:
    if r.get("pane") in live_panes and not _headless(r) and not r.get("bg"):
      by_pane.setdefault(r["pane"], []).append(r)
  out = set()
  for rs in by_pane.values():
    for r in rs:
      pid = coerce_pid(r.get("pid"))
      if any(_replaced(r, by) for by in rs if not pid or pid == coerce_pid(by.get("pid"))):
        out.add(r["id"])
  return out


def _finished(top, subs):
  """The subagents that are done, less those another one that still works hangs from."""
  by_id = {s["id"]: s for s in subs}
  keep = set()
  for s in working(top, subs):
    while s is not None and s["id"] not in keep:
      keep.add(s["id"])
      s = by_id.get(s["parent"])
  return [s["id"] for s in subs if s["id"] not in keep]


def plan_reset(records, alive_pids=None, live_panes=None, old_server=()):
  """{id: reason} for what the user's reset clears: plan_reap's, and what a tick must leave alone:
  agents replaced in their pane, those without a pane or a process to show for themselves, and
  the finished subagents of the rest. live_panes None: nothing goes because of its pane."""
  out = plan_reap(records, alive_pids, live_panes, old_server)
  families = [(top, subs) for top, subs in _families(records) if top["id"] not in out]
  replaced = _superseded([top for top, _ in families], live_panes or ())
  for top, subs in families:
    reason = None
    if top["id"] in replaced:
      reason = "superseded"
    elif not coerce_pid(top.get("pid")) and (_headless(top) or top.get("bg")):
      reason = "no_proof"
    if reason:
      out[top["id"]] = reason
      out.update((s["id"], "parent_gone") for s in subs)
    else:
      out.update((i, "sub_done") for i in _finished(top, subs))
  return out


def purge_gone(records, now, after=GONE_KEEP):
  """Ids of tombstones older than `after` seconds."""
  return [r["id"] for r in records
          if valid_record(r) and r["state"] == GONE and now - r["ts"] > after]
