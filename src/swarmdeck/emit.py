"""swd emit: one event in (flags or JSON on stdin), applied to the agent's record.

Exit codes: 0 done (including stale or ignored events), 1 internal failure,
2 invalid input. Never raises: an adapter must not break an agent session.

After a tool and a `done` the progress estimator is asked whether a checkpoint is due.

For a session that sends its running totals or model, those and its runs, tools and active time
also go to the usage ledger.
"""
import errno
import fcntl
import json
import math
import os
import sys
import time

from . import alert, config, home, state, store

EVENTS = frozenset(["spawn", "prompt", "tool_start", "tool_end", "compact", "compact_end",
                    "wait", "done", "error", "interrupt", "seen", "end"])

# flag -> field type: str, int, float, "num" (number when parseable, else text), bool
_FLAGS = {
  "id": str, "event": str, "ts": float, "pane": str, "pid": int, "window": str,
  "cwd": str, "parent": str, "headless": bool, "tool": str, "kind": str,
  "label": str, "source": str, "tool_id": str, "bg": str, "again": bool, "transcript": str,
  "progress": "num", "estimate": "num", "context": "num", "model": str,
  "usd": "num", "tokens_in": "num", "tokens_out": "num", "cache_read": "num", "cache_write": "num",
}
_STR_FIELDS = ("pane", "window", "parent", "cwd", "label", "source", "tool", "kind", "tool_id", "bg",
               "transcript")
_ALIASES = {"tool-id": "tool_id"}
MAX_PID = 2 ** 31 - 1
MAX_COUNT = 10 ** 12
# A run is over: its tools and active time are owed to the ledger
RUN_ENDS = frozenset(["done", "error", "interrupt", "end"])

FUTURE_SLACK = 5
PUBLISH_WAIT = 1.0  # seconds a publisher waits for another one before skipping
# Seconds after the last subagent's end before a held bell rings: Claude prompts the parent at
# once with the result, and the end of that run rings instead
HELD_SETTLE = 3.0


class UsageError(Exception):
  pass


def publish(records):
  """Called after every applied change with all records. Writes them to tmux when inside
  it (or SWD_TMUX_SOCKET names a server); a silent no-op otherwise. tmuxio is imported
  only then, so emitting outside tmux does not pay for it. The roll-up file is written either
  way (tools that are not tmux read it), and a failure there never reaches the caller."""
  try:
    from . import rollup, shown
    shown.prune(records)
    records = shown.shown(records)
    rollup.write(records)
  except Exception:
    pass
  if os.environ.get("TMUX") or os.environ.get("SWD_TMUX_SOCKET"):
    from . import tmuxio
    tmuxio.publish(records)


def server_socket(env=None):
  """The tmux server socket path in play, None outside tmux (tmuxio loads only then)."""
  env = os.environ if env is None else env
  if not (env.get("TMUX") or env.get("SWD_TMUX_SOCKET")):
    return None
  from . import tmuxio
  return tmuxio.server_socket(env)


def stamp_socket(ev, env=None):
  """Mark an event that carries a pane with its tmux server, so a record can tell
  whose pane it is (pane ids repeat across servers, and across restarts of one: hence
  the server's pid too)."""
  if ev.get("pane"):
    sock = server_socket(env)
    if sock:
      ev["tmux_socket"] = sock
      from . import tmuxio
      pid = tmuxio.server_pid(os.environ if env is None else env)
      if pid:
        ev["tmux_pid"] = pid
  return ev


def _lock_publishing():
  """fd holding the publish lock; None when it stays busy for PUBLISH_WAIT; False when
  locking is impossible here, so the publish goes ahead unlocked."""
  try:
    store._ensure_dir()
    fd = os.open(os.path.join(store.state_root(), ".publish.lock"), os.O_RDWR | os.O_CREAT, 0o600)
  except OSError:
    return False
  deadline = time.time() + PUBLISH_WAIT
  while True:
    try:
      fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
      return fd
    except OSError as e:
      if e.errno not in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
        os.close(fd)
        return False
      if time.time() >= deadline:
        os.close(fd)
        return None
    time.sleep(0.01)


def safe_publish(records=None, publish=None):
  """Publish live records (loaded here when None); nothing it does can fail the caller.

  Load, scan and write happen under one lock, so a stale snapshot cannot overwrite a
  newer one. A publisher still locked out after PUBLISH_WAIT skips: the next event or
  tick publishes the newer state."""
  try:
    fd = _lock_publishing()
    if fd is None:
      return
    try:
      # looked up late so tests can swap the module attribute
      pub = publish or globals()["publish"]
      pub(live(store.load_all()) if records is None else records)
    finally:
      if fd is not False:
        os.close(fd)  # closing drops the flock
  except Exception:
    pass


def _num(s):
  for conv in (int, float):
    try:
      return conv(s)
    except ValueError:
      pass
  return s


def parse_args(argv):
  """Flags -> event dict. Raises UsageError."""
  ev = {}
  i = 0
  while i < len(argv):
    arg = argv[i]
    i += 1
    if not arg.startswith("--"):
      raise UsageError("unexpected argument %r" % arg)
    name, eq, val = arg[2:].partition("=")
    name = _ALIASES.get(name, name)
    kind = _FLAGS.get(name)
    if kind is None:
      raise UsageError("unknown flag --%s" % name)
    if kind is bool:
      ev[name] = (val.lower() not in ("0", "false", "no")) if eq else True
      continue
    if not eq:
      if i >= len(argv):
        raise UsageError("--%s needs a value" % name)
      val = argv[i]
      i += 1
    if kind == "num":
      ev[name] = _num(val)
    elif kind is str:
      ev[name] = val
    else:
      try:
        ev[name] = kind(val)
      except ValueError:
        raise UsageError("--%s needs a number, got %r" % (name, val))
  return ev


def _is_num(v):
  return isinstance(v, (int, float)) and not isinstance(v, bool)


def _clean_ts(ts):
  """Seconds as float. Absent -> now; > 1e11 is milliseconds (JS adapters); future -> now."""
  now = time.time()
  if ts is None:
    return now
  try:
    ts = float(ts) if _is_num(ts) else None
  except OverflowError:
    ts = None
  if ts is None or not math.isfinite(ts):
    raise UsageError("ts must be a finite number of seconds")
  if ts > 1e11:
    ts /= 1000.0
  # A future ts would make every later real event look stale
  return now if ts > now + FUTURE_SLACK else ts


def validate(ev):
  """Check required fields and types in place. Raises UsageError.

  A missing ts stays missing: apply stamps it once the agent's lock is held.
  """
  if not isinstance(ev.get("id"), str) or not ev["id"]:
    raise UsageError("id is required (non-empty string)")
  if not isinstance(ev.get("event"), str) or ev["event"] not in EVENTS:
    raise UsageError("event must be one of: %s" % " ".join(sorted(EVENTS)))
  if ev.get("ts") is None:
    ev.pop("ts", None)
  else:
    ev["ts"] = _clean_ts(ev["ts"])
  pid = ev.get("pid")
  if pid is not None and (not isinstance(pid, int) or isinstance(pid, bool)
                          or not 1 <= pid <= MAX_PID):
    raise UsageError("pid must be a positive integer up to %d" % MAX_PID)
  for k in _STR_FIELDS:
    if ev.get(k) is not None and not isinstance(ev[k], str):
      raise UsageError("%s must be a string" % k)
  if ev.get("headless") is not None and not isinstance(ev["headless"], bool):
    raise UsageError("headless must be true or false")
  return ev


def _split_stdin_marker(argv):
  """(argv without the marker, marker seen). Only a positional `-` is the marker;
  a `-` consumed as a flag value stays."""
  rest, found, i = [], False, 0
  while i < len(argv):
    a = argv[i]
    i += 1
    if a == "-":
      found = True
      continue
    rest.append(a)
    if (a.startswith("--") and "=" not in a and i < len(argv)
        and _FLAGS.get(_ALIASES.get(a[2:], a[2:]), bool) is not bool):
      rest.append(argv[i])
      i += 1
  return rest, found


def build_event(argv, stdin=None):
  """Event from argv; a lone `-` reads a JSON object from stdin first, flags override."""
  ev = {}
  argv, from_stdin = _split_stdin_marker(argv)
  if from_stdin:
    try:
      raw = (stdin if stdin is not None else sys.stdin).read()
      ev = json.loads(raw)
    except (ValueError, OSError, RecursionError):
      raise UsageError("stdin is not valid JSON")
    if not isinstance(ev, dict):
      raise UsageError("stdin JSON must be one object")
  ev.update(parse_args(argv))
  return validate(ev)


def live(records):
  """Records without `end` tombstones."""
  return [r for r in records if r.get("state") != "gone"]


def _in_tmux():
  return bool(os.environ.get("TMUX") or os.environ.get("SWD_TMUX_SOCKET"))


def _settings(box):
  if "settings" not in box:
    box["settings"] = config.load()
  return box["settings"]


def _delegates(rec):
  """Whether rec, a parent about to be stored at rest, still has subagents at work."""
  others = [r for r in store.load_all() if r["id"] != rec["id"]]
  return any(top is rec and state.working(rec, subs) for top, subs in state._families(others + [rec]))


def _stage(old, new, box, lifts=False):
  """The record to store for old -> new: new, carrying the alert dedupe marker. An alert
  that is due is added to box["alerts"] (settings in box["settings"]). A parent done before
  its subagents gets `alert_held` instead, see release_held. Outside tmux there is nothing to
  ring, so nothing is decided and no marker is written."""
  if not _in_tmux():
    return new
  found = None
  if new.get("state") in alert.ALERT_STATES and (old or {}).get("state") != new["state"]:
    if new["state"] == "done" and not new.get("parent") and _delegates(new):
      new = dict(new, alert_held=new["state_since"])
      new.pop("alerted", None)
      return new
    found = alert.decide(old, new, _settings(box), time.time(), lifts=lifts)
    if found is not None:
      from . import shown, tmuxio
      # another server's agent: its own hook rings
      if not tmuxio.local_records([new]) or shown.is_hidden(new):
        found = None
  marker = alert.next_marker(new, found)
  if found is None and marker == new.get("alerted"):
    return new
  staged = dict(new)
  if marker is None:
    staged.pop("alerted", None)
  else:
    staged["alerted"] = marker
  if found is not None:
    box.setdefault("alerts", []).append(found)
  return staged


def release_held(now, box):
  """Stage the `done` alerts that waited for subagents: those of parents still done, unseen,
  and with none at work any more. Run by the tick alone, so the order in which the async hooks
  of a turn and its subagents are stored does not matter."""
  if not _in_tmux():
    return
  from . import shown, tmuxio
  for top, subs in state._families(live(store.load_all())):
    since = top.get("alert_held")
    if since is None or top["state"] != "done" or state.working(top, subs) or not tmuxio.local_records([top]):
      continue
    if shown.is_hidden(top):
      continue
    ends = [s["state_since"] for s in subs if state.finite_number(s.get("state_since")) and s["state_since"] > since]
    due = max(ends) if ends else now - HELD_SETTLE  # unknown: cleared, or ended without a trace
    if now - due < HELD_SETTLE:
      continue

    def fn(rec):
      if rec is None or rec.get("alert_held") != since:
        return rec
      new = {k: v for k, v in rec.items() if k != "alert_held"}
      found = alert.decide(None, new, _settings(box), now, due=due)
      if found is not None:
        new["alerted"] = dict(found.marker)
        box.setdefault("alerts", []).append(found)
      return new
    store.update(top["id"], fn)


def stage_alert(fn, box, lifts=False):
  """Wrap a store.update function so the alert decision and its dedupe marker are made
  inside the same locked write. Never fails the write. `lifts`: see alert.decide."""
  def wrapped(rec):
    new = fn(rec)
    if new is rec or not isinstance(new, dict):
      return new
    try:
      return _stage(rec, new, box, lifts)
    except Exception:
      return new
  return wrapped


def deliver_alerts(box):
  """Deliver what stage_alert collected, after the state write: one shared time budget,
  nothing it does can fail the caller."""
  try:
    alerts = box.get("alerts") or []
    if not alerts:
      return
    from . import tmuxio
    end = time.monotonic() + tmuxio.BUDGET
    for a in alerts:
      try:
        tmuxio.deliver(a, box.get("settings"), deadline=end)
      except Exception:
        pass
  except Exception:
    pass


def is_num(v):
  return _is_num(v) and math.isfinite(v)


def count(v):
  """A counter as a whole number from 0 to MAX_COUNT; anything else is 0."""
  return int(min(max(v, 0), MAX_COUNT)) if is_num(v) else 0


def gap(rec, key, noted):
  return max(0, count(rec.get(key)) - count(rec.get(noted)))


def flush_of(rec, ts):
  """(tool calls, active seconds, ticks, sub_ticks) a record owes the ledger when its run
  ends, or None. Worked out under the lock that stores the run end. Never raises."""
  try:
    if rec is None:
      return None
    ticks, subs = count(rec.get("ticks")), count(rec.get("sub_ticks"))
    n = gap(rec, "ticks", "tools_noted") + gap(rec, "sub_ticks", "sub_noted")
    since = rec.get("run_since")
    secs = ts - since if rec.get("state") in state._ACTIVE and is_num(since) and ts > since else 0
    return (n, secs, ticks, subs) if n or secs else None
  except Exception:
    return None


def note_flushed(sid, n, secs, ts):
  """Write what flush_of worked out."""
  if n or secs:
    from . import ledger
    if n:
      ledger.note_tool(sid, n, now=ts)
    if secs:
      ledger.note_active(sid, secs, now=ts)


def take_totals(ev):
  """Take the session's running totals out of ev and give them the record's names (as the
  statusline feed writes them: tokens_in includes the cache). Returns them in the ledger's.
  A bad value is dropped: it must not cost the event."""
  model = ev.pop("model", None)
  raw = {k: ev.pop(k) for k in ("usd", "tokens_in", "tokens_out", "cache_read", "cache_write")
         if k in ev}
  totals = {}
  if raw or model is not None:
    from . import ledger
    for k, v in raw.items():
      if state.finite_number(v) and 0 <= v <= (ledger.MAX_USD if k == "usd" else ledger.MAX_TOKENS):
        totals[k] = v if k == "usd" else int(v)
    if isinstance(model, str) and model:
      ev["model"] = model[:ledger.MAX_MODEL]
  read, write = totals.get("cache_read", 0), totals.get("cache_write", 0)
  for k, v in (("tokens_in", totals.get("tokens_in", 0) + read + write),
               ("tokens_out", totals.get("tokens_out")), ("tokens_cr", read), ("tokens_cw", write)):
    if v:
      ev[k] = v
  return totals


def book(ev, totals, ran):
  """The event's part of the usage ledger; ran is None for one without totals or model.
  Never raises."""
  try:
    if ran is None:
      return
    from . import ledger
    sid, ts = ev["id"], ev.get("ts")
    ledger.note_session(sid, now=ts, baseline=True, source=ev.get("source"),
                        model=ev.get("model"), **totals)
    if ran.get("turn"):
      ledger.note_turn(sid, now=ts)
    if ran.get("flushed"):
      note_flushed(sid, *ran["flushed"], ts)
  except Exception:
    pass


def estimate(ev, changed, box):
  """Ask the progress estimator whether a checkpoint is due: after a tool, and for a final grade
  once a `done` is stored. It decides by the record, but one that does not say its harness is
  not asked about. With the estimator off this is one settings read, and the module is not
  imported. Never raises."""
  try:
    final = ev["event"] == "done" and changed
    if ev["event"] != "tool_end" and not final:
      return
    if not _settings(box).get_bool("estimator") or not (store.load(ev["id"]) or {}).get("source"):
      return
    from . import estimator
    estimator.maybe_spawn(ev["id"], purpose="final" if final else None)
  except Exception:
    pass


def apply(ev, box=None, ran=None):
  """Apply a validated event under the agent's lock. Returns the status, or None if the
  record did not change. `box` collects alerts that fell due (see stage_alert). `ran` collects
  what the ledger is owed (see book); swd's own events pass none."""
  seen = {}

  def fn(rec):
    e = ev
    if e.get("ts") is None:
      # stamped under the lock so it is never older than what is stored
      e = dict(ev, ts=max(time.time(), rec["ts"] if rec else 0))
    flush = flush_of(rec, e["ts"]) if ran is not None and e["event"] in RUN_ENDS else None
    if flush and flush[0]:
      e = dict(e, tools_noted=flush[2], sub_noted=flush[3])
    status, new = state.apply_event(rec, e)
    seen["status"] = None if new is rec else status
    if flush and status in ("applied", "gone"):
      ran["flushed"] = flush[:2]
    if new is rec or e["event"] == "seen":  # the user's doing: it says nothing about the agent
      return new
    return home.pin(new, first=(rec or {}).get("cwd"))

  store.update(ev["id"], fn if box is None else stage_alert(fn, box))
  return seen.get("status")


def _first_line(e):
  return (str(e).splitlines() or [type(e).__name__])[0]


def run(argv, stdin=None, publish=None):
  try:
    ev = build_event(argv, stdin)
  except UsageError as e:
    sys.stderr.write("swd emit: %s\n" % e)
    return 2
  except Exception as e:
    sys.stderr.write("swd emit: invalid input (%s)\n" % type(e).__name__)
    return 2
  try:
    totals = take_totals(ev)
    stamp_socket(ev)
    # only a session that reports totals or a model is booked
    box, ran = {}, {} if totals or ev.get("model") else None
    changed = apply(ev, box, ran) is not None
    if ran is not None:
      ran["turn"] = changed and ev["event"] == "prompt"
  except Exception as e:
    sys.stderr.write("swd emit: %s\n" % _first_line(e))
    return 1
  deliver_alerts(box)
  if changed:
    safe_publish(publish=publish)
  book(ev, totals, ran)
  estimate(ev, changed, box)
  return 0
