"""Usage ledger: 30 days of digests, never prompts, paths or tool inputs.

Layout under `<state root>/ledger/` (dir 0700, files 0600, atomic writes):

  YYYY-MM-DD.json  one per local day: {"v", "day", "sessions": {sid: counters},
                   "calls": [estimator calls], "rolled_sessions", "rolled_calls"}
  sessions.json    {"v", "sessions": {sid: {seen, last cumulative totals}}}: what a session
                   had already reached, so a total reported again counts only its growth and
                   lands on the day it grew
  *.bad            a day file or index that could not be read (truncated, oversize, not an
                   object): kept as <name>.bad, one per name, before a fresh one is written.
                   That day's spend is unknown; reads count what the .bad holds if it is valid
                   JSON, else nothing
  .lock            one flock for the lot

Session counters: source, model, tokens_in, tokens_out, cache_read, cache_write, usd
(API-equivalent), turns, tools, active_s, and by_model {model: the same counters}: what grew
while the session ran on each model (growth lands on the model the statusline reports with
it; a turn, tool or active second on the day entry's model). What no bucket holds, such as an
entry from before buckets existed, counts for the entry's model. Estimator call: t, model, purpose (plan, grade or
other), agent, ok, the four token counts, usd, ms. Every note is one locked read-modify-write
that writes only on change (temp file fsynced, then renamed), gives up after ~200 ms (an
estimator note, off the hook path, waits up to ~2 s) and never raises. Only whitelisted fields
are read from the caller; everything is clamped and bounded (MAX_* below); a day over its
bound folds its oldest entries into a rolled-up total so the spend stays right.
"""
import datetime
import fcntl
import json
import math
import os
import random
import re
import time

from . import store

RETAIN_DAYS = 30  # a day older than this is pruned: today and 30 days back stay
MAX_SESSIONS = 200  # per day file
MAX_CALLS = 500  # per day file
MAX_INDEX = 896
MAX_ID = 100
MAX_MODEL = 40
MAX_MODELS = 8  # by_model buckets per day entry; growth on a ninth counts for the entry's model
MAX_SOURCE = 16
MAX_FILE = 1024 * 1024
MAX_TOKENS = 10 ** 12
MAX_USD = 10 ** 6
MAX_SECONDS = 86400  # per note_active call
LOCK_WAIT = 0.2  # a hook-path note
ESTIMATE_WAIT = 2.0  # an estimator note
LOCK_POLL = 0.02
TMP_AGE = 60

CUMULATIVE = ("tokens_in", "tokens_out", "cache_read", "cache_write", "usd")
COUNTERS = CUMULATIVE + ("turns", "tools", "active_s")
PURPOSES = ("plan", "grade")
KINDS = ("estimator", "agent", "all")
INDEX_FILE = "sessions.json"

_ID_BAD = re.compile(r"[^A-Za-z0-9._:-]")
_MODEL_BAD = re.compile(r"[^A-Za-z0-9._:/+-]")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
BAD = ".bad"
ROLLED = ("n", "failed") + COUNTERS


# ---------- helpers ----------

def ledger_dir():
  return os.path.join(store.state_root(), "ledger")


def day_of(now=None):
  """The local day (YYYY-MM-DD) of an epoch time."""
  return time.strftime("%Y-%m-%d", time.localtime(time.time() if now is None else now))


def _date(day):
  try:
    return datetime.date.fromisoformat(day) if _DAY.match(day) else None
  except ValueError:
    return None


def _ident(v, n=MAX_ID):
  return _ID_BAD.sub("_", v)[:n] if isinstance(v, str) and v else None


def _model(v):
  return _MODEL_BAD.sub("_", v.lower())[:MAX_MODEL] if isinstance(v, str) and v else None


def _cnt(v, hi):
  """v as a finite non-negative number clamped to hi, else None."""
  if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
    return None
  return min(v, hi)


def _amount(k, v):
  v = _cnt(v, MAX_USD if k == "usd" else MAX_TOKENS)
  if v is None:
    return None
  return round(v, 6) if k == "usd" else int(v)


def _tidy(x):
  return round(x, 6) if isinstance(x, float) else x


# ---------- files ----------

def _ensure_dir():
  root, d = store.state_root(), ledger_dir()
  made_root = not os.path.isdir(root)
  os.makedirs(d, mode=0o700, exist_ok=True)
  if made_root:
    os.chmod(root, 0o700)
  os.chmod(d, 0o700)
  return d


def _read_json(path):
  """(dict, False) for a good file, (None, False) when absent, (None, True) when unusable."""
  try:
    with open(path, "rb") as f:
      raw = f.read(MAX_FILE + 1)
  except FileNotFoundError:
    return None, False
  except OSError:
    return None, True
  if len(raw) > MAX_FILE:
    return None, True
  try:
    data = json.loads(raw)
  except (ValueError, RecursionError):
    return None, True
  return (data, False) if isinstance(data, dict) else (None, True)


def _quarantine(path):
  """Keep an unusable file as <name>.bad (replacing an older one) so it is not overwritten."""
  try:
    os.replace(path, path + BAD)
  except OSError:
    pass


def _write_json(path, obj):
  d = os.path.dirname(path)
  tmp = os.path.join(d, ".%s.tmp" % os.urandom(6).hex())
  fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
  try:
    with os.fdopen(fd, "w", encoding="utf-8") as f:
      json.dump(obj, f, separators=(",", ":"))
      f.flush()
      os.fsync(f.fileno())
    os.replace(tmp, path)
  except BaseException:
    try:
      os.unlink(tmp)
    except OSError:
      pass
    raise


def _blank_day(day):
  return {"v": 1, "day": day, "sessions": {}, "calls": [], "rolled_sessions": {},
          "rolled_calls": {}}


def _numbers(d, keys):
  """Coerce the numeric members of d (read from disk) to finite non-negative numbers, else 0,
  so a tampered file cannot break the sums."""
  for k in keys:
    if k in d:
      d[k] = _cnt(d[k], MAX_USD if k == "usd" else MAX_TOKENS) or 0


def _norm_day(d, day):
  """A day file's content in the expected shape; junk members are dropped, counters made
  numeric."""
  out = _blank_day(day)
  if not isinstance(d, dict):
    return out
  s = d.get("sessions")
  if isinstance(s, dict):
    out["sessions"] = {k: v for k, v in s.items() if isinstance(k, str) and isinstance(v, dict)}
    for v in out["sessions"].values():
      _numbers(v, COUNTERS)
      bm = v.pop("by_model", None)
      if isinstance(bm, dict):
        bm = {m: b for m, b in bm.items() if isinstance(m, str) and _model(m) == m and isinstance(b, dict)}
        for b in bm.values():
          for k in [k for k in b if k not in COUNTERS]:
            del b[k]
          _numbers(b, COUNTERS)
        if bm:
          v["by_model"] = dict(list(bm.items())[:MAX_MODELS])
  c = d.get("calls")
  if isinstance(c, list):
    out["calls"] = [x for x in c if isinstance(x, dict)]
    for x in out["calls"]:
      _numbers(x, CUMULATIVE)
  for k in ("rolled_sessions", "rolled_calls"):
    if isinstance(d.get(k), dict):
      out[k] = {m: v for m, v in d[k].items() if m in ROLLED}
      _numbers(out[k], ROLLED)
  return out


def _merge_day(dst, src):
  """Add the spend of src (a .bad copy) to dst."""
  for sid, e in src["sessions"].items():
    t = dst["sessions"].setdefault(sid, {})
    for k in COUNTERS:
      if k in e:
        t[k] = _tidy(t.get(k, 0) + e[k])
  dst["calls"].extend(src["calls"])
  for key in ("rolled_sessions", "rolled_calls"):
    for k, v in src[key].items():
      dst[key][k] = _tidy(dst[key].get(k, 0) + v)
  return dst


def _load_day_file(name):
  """(today's file as a normalised day, whether it was unusable)."""
  data, bad = _read_json(os.path.join(ledger_dir(), name + ".json"))
  return _norm_day(data, name), bad


def _load_day(name):
  """A day for reading: its file plus the spend a .bad copy still holds (valid JSON only)."""
  day = _load_day_file(name)[0]
  extra = _read_json(os.path.join(ledger_dir(), name + ".json" + BAD))[0]
  return _merge_day(day, _norm_day(extra, name)) if extra else day


def _load_index():
  """(the session index, whether the file was unusable)."""
  d, bad = _read_json(os.path.join(ledger_dir(), INDEX_FILE))
  s = (d or {}).get("sessions")
  s = {k: v for k, v in s.items() if isinstance(k, str) and isinstance(v, dict)} \
    if isinstance(s, dict) else {}
  for v in s.values():
    _numbers(v, CUMULATIVE)
  return {"v": 1, "sessions": s}, bad


def _lock(fd, wait):
  """Take the flock, polling for up to `wait` seconds (a little jitter keeps a crowd from
  marching in step); False means give up."""
  end = time.monotonic() + wait
  while True:
    try:
      fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
      return True
    except OSError:
      if time.monotonic() >= end:
        return False
      time.sleep(LOCK_POLL * (0.25 + random.random() * 0.75))


def _trim_index(index):
  """Keep the MAX_INDEX most recently seen sessions (ties: the latest inserted)."""
  s = index["sessions"]
  if len(s) > MAX_INDEX:
    keep = sorted(s.items(), key=lambda kv: str(kv[1].get("seen")))[len(s) - MAX_INDEX:]
    index["sessions"] = dict(keep)


def _prune(today, index):
  """Drop day files and index entries older than RETAIN_DAYS, and stale temp files."""
  d = ledger_dir()
  cutoff = (today - datetime.timedelta(days=RETAIN_DAYS)).isoformat()
  try:
    names = os.listdir(d)
  except OSError:
    return False
  now = time.time()
  for n in names:
    p = os.path.join(d, n)
    try:
      stem = n[:-len(BAD)] if n.endswith(".json" + BAD) else n
      if stem.endswith(".json") and _DAY.match(stem[:-5]) and _date(stem[:-5]) \
          and stem[:-5] < cutoff:
        os.unlink(p)
      elif n.startswith(".") and n.endswith(".tmp") and os.stat(p).st_mtime < now - TMP_AGE:
        os.unlink(p)
    except OSError:
      pass
  s = index["sessions"]
  before = len(s)
  for k in [k for k, v in s.items() if not isinstance(v.get("seen"), str) or v["seen"] < cutoff]:
    del s[k]
  _trim_index(index)
  return len(index["sessions"]) != before


def _txn(now, fn, need_index=False, wait=LOCK_WAIT):
  """Locked read-modify-write of today's file (and the session index). fn(day, index)
  returns (day changed, index changed). True when something was written. An unusable file
  is kept as .bad before its replacement is written."""
  now = time.time() if now is None else now
  name = day_of(now)
  try:
    d = _ensure_dir()
    fd = os.open(os.path.join(d, ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
  except OSError:
    return False
  try:
    if not _lock(fd, wait):
      return False
    path = os.path.join(d, name + ".json")
    ipath = os.path.join(d, INDEX_FILE)
    fresh = not os.path.exists(path)
    day, day_bad = _load_day_file(name)
    index, index_bad = _load_index() if need_index else (None, False)
    day_changed, index_changed = fn(day, index)
    if fresh:
      today = datetime.date.fromisoformat(name)
      if need_index or os.path.exists(ipath):
        if index is None:
          index, index_bad = _load_index()
        index_changed = _prune(today, index) or index_changed
      else:
        _prune(today, {"sessions": {}})
    # day before index on purpose: a crash between the two counts one growth twice rather
    # than losing it, so the ledger errs high
    if day_changed:
      if day_bad:
        _quarantine(path)
      _write_json(path, day)
    if index_changed:
      if index_bad:
        _quarantine(ipath)
      _write_json(ipath, index)
    return bool(day_changed or index_changed)
  except (OSError, ValueError, TypeError, RecursionError):
    return False
  finally:
    os.close(fd)


# ---------- writes ----------

def _roll(day, key, entry):
  r = day[key]
  r["n"] = r.get("n", 0) + 1
  for k, v in entry.items():
    if k in COUNTERS or k == "usd":
      r[k] = _tidy(r.get(k, 0) + v)
  if key == "rolled_calls" and entry.get("ok") is False:
    r["failed"] = r.get("failed", 0) + 1


def _session(day, sid):
  """The day's entry for sid, created (and the oldest folded away) when new."""
  s = day["sessions"]
  if sid not in s:
    s[sid] = {}
    while len(s) > MAX_SESSIONS:
      old = next(iter(s))
      if old == sid:
        break
      _roll(day, "rolled_sessions", s.pop(old))
  return s[sid]


def _add(entry, k, delta):
  entry[k] = _tidy(entry.get(k, 0) + delta)


def _add_model(entry, model, k, delta):
  """Growth to the entry's bucket for model (none without a model or past MAX_MODELS)."""
  if not model:
    return
  bm = entry.get("by_model") or {}
  if model not in bm and len(bm) >= MAX_MODELS:
    return
  entry["by_model"] = bm
  _add(bm.setdefault(model, {}), k, delta)


def note_session(sid, now=None, baseline=False, **fields):
  """Merge a session's facts. Token and usd fields are cumulative totals: only growth
  counts (monotonic), and it lands on today. baseline=True makes a session's first sighting
  of its totals a starting point, not spend (a field that first appears later counts in
  full). Other fields are ignored; returns True if written."""
  sid = _ident(sid)
  if not sid:
    return False
  vals = {}
  for k in CUMULATIVE:
    v = _amount(k, fields.get(k))
    if v is not None:
      vals[k] = v
  source, model = _ident(fields.get("source"), MAX_SOURCE), _model(fields.get("model"))
  if not vals and not source and not model:
    return False

  def fn(day, index):
    name = day["day"]
    isessions = index["sessions"]
    ie = isessions.get(sid)
    ie_before = None if ie is None else dict(ie)
    ie = dict(ie) if ie is not None else {}
    seen_totals = any(k in ie for k in CUMULATIVE)
    new_entry = sid not in day["sessions"]
    e = _session(day, sid)
    before = dict(e)
    for k in ("source", "model"):  # a new day's entry inherits what the session is
      if new_entry and isinstance(ie.get(k), str) and ie[k]:
        e[k] = ie[k]
    on = model or ie.get("model")
    for k, v in vals.items():
      e.setdefault(k, 0)
      if k not in ie:
        ie[k] = v
        if not baseline or seen_totals:  # the baseline is the session's first sighting
          _add(e, k, v)
          _add_model(e, on, k, v)
      elif v > ie[k]:
        _add(e, k, v - ie[k])
        _add_model(e, on, k, v - ie[k])
        ie[k] = v
    if source:
      e["source"] = ie["source"] = source
    if model:
      e["model"] = ie["model"] = model
    ie["seen"] = name
    if ie != ie_before:
      isessions.pop(sid, None)
      isessions[sid] = ie
      _trim_index(index)
      return e != before, True
    return e != before, False

  return _txn(now, fn, need_index=True)


def _bump(sid, now, key, n):
  sid = _ident(sid)
  if not sid:
    return False

  def fn(day, index):
    e = _session(day, sid)
    _add(e, key, n)
    _add_model(e, e.get("model"), key, n)
    return True, False

  return _txn(now, fn)


def note_turn(sid, now=None):
  return _bump(sid, now, "turns", 1)


def note_tool(sid, n=1, now=None):
  """Add n tool calls (a whole number, one write however large) to the session."""
  if isinstance(n, bool) or not isinstance(n, int) or n < 1:
    return False
  return _bump(sid, now, "tools", min(n, MAX_TOKENS))


def note_active(sid, seconds, now=None):
  v = _cnt(seconds, MAX_SECONDS)
  if not v:
    return False
  return _bump(sid, now, "active_s", round(v, 1))


def note_estimate(model=None, tokens_in=0, tokens_out=0, cache_read=0, cache_write=0, usd=0.0,
                  purpose="grade", agent=None, ok=True, latency_ms=None, source=None, now=None,
                  **_ignored):
  """One estimator call. usd must be a usable amount, else nothing is noted. Other keyword
  arguments (a prompt, a path) are dropped on the floor."""
  cost = _amount("usd", usd)
  if cost is None:
    return False
  call = {"t": int(time.time() if now is None else now),
          "model": _model(model) or "unknown",
          "purpose": purpose if purpose in PURPOSES else "other",
          "ok": ok is not False}
  who = _ident(agent)
  if who:
    call["agent"] = who
  src = _ident(source, MAX_SOURCE)
  if src:
    call["source"] = src
  for k, v in (("tokens_in", tokens_in), ("tokens_out", tokens_out), ("cache_read", cache_read),
               ("cache_write", cache_write)):
    call[k] = _amount(k, v) or 0
  call["usd"] = cost
  ms = _cnt(latency_ms, 3600 * 1000)
  if ms is not None:
    call["ms"] = int(ms)

  def fn(day, index):
    day["calls"].append(call)
    while len(day["calls"]) > MAX_CALLS:
      _roll(day, "rolled_calls", day["calls"].pop(0))
    return True, False

  return _txn(now, fn, wait=ESTIMATE_WAIT)


# ---------- reads ----------

def _kind(kind):
  if kind not in KINDS:
    raise ValueError("unknown kind %r" % (kind,))
  return kind


def _agent_usd(day):
  return sum(_cnt(s.get("usd"), MAX_USD) or 0 for s in day["sessions"].values()) \
    + (_cnt(day["rolled_sessions"].get("usd"), MAX_USD) or 0)


def _estimator_usd(day):
  return sum(_cnt(c.get("usd"), MAX_USD) or 0 for c in day["calls"]) \
    + (_cnt(day["rolled_calls"].get("usd"), MAX_USD) or 0)


def _kind_usd(day, kind):
  total = 0.0
  if kind in ("estimator", "all"):
    total += _estimator_usd(day)
  if kind in ("agent", "all"):
    total += _agent_usd(day)
  return total


def spent_today(kind="estimator", now=None):
  """USD spent on the local day of `now`: the estimator (the daily cap), agents, or all."""
  _kind(kind)
  name = day_of(now)
  # Concurrent estimators check this before spending, not under the lock, so they can
  # overshoot a cap by about (agents in flight) x (cost per call).
  return round(_kind_usd(_load_day(name), kind), 6)


def _names(days, now):
  today = datetime.date.fromisoformat(day_of(now))
  return [(today - datetime.timedelta(days=n)).isoformat() for n in range(days - 1, -1, -1)]


def _span(days):
  try:
    return max(1, min(RETAIN_DAYS + 1, int(days)))
  except (TypeError, ValueError):
    return RETAIN_DAYS


def day_paths(days=7, now=None):
  """The day files of the last `days` local days, oldest first (for change detection)."""
  return [os.path.join(ledger_dir(), n + ".json") for n in _names(_span(days), now)]


def daily(days=7, kind="agent", now=None):
  """USD per local day over the last `days` days (1 to 31), oldest first, ending today."""
  _kind(kind)
  return [round(_kind_usd(_load_day(n), kind), 6) for n in _names(_span(days), now)]


def month_total(kind="estimator", now=None):
  """USD from the first of the local month of `now` up to and including today."""
  _kind(kind)
  today = datetime.date.fromisoformat(day_of(now))
  total = 0.0
  for n in range(today.day):
    name = (today - datetime.timedelta(days=n)).isoformat()
    total += _kind_usd(_load_day(name), kind)
  return round(total, 6)


def _zero_group():
  return {"sessions": 0, "turns": 0, "tools": 0, "active_s": 0.0, "usd": 0.0, "tokens_in": 0,
          "tokens_out": 0, "cache_read": 0, "cache_write": 0, "_usd_t": 0.0, "_usd_h": 0.0,
          "_act_h": 0.0}


def _fold(group, s):
  group["sessions"] += 1
  for k in ("turns", "tools", "active_s", "usd", "tokens_in", "tokens_out", "cache_read",
            "cache_write"):
    group[k] += s[k]
  if s["turns"] > 0:
    group["_usd_t"] += s["usd"]
  if s["active_s"] > 0:
    group["_usd_h"] += s["usd"]
    group["_act_h"] += s["active_s"]


def _finish(group):
  turns, act = group["turns"], group.pop("_act_h")
  usd_t, usd_h = group.pop("_usd_t"), group.pop("_usd_h")
  group["usd_per_turn"] = usd_t / turns if turns > 0 else None
  group["usd_per_hour"] = usd_h / (act / 3600.0) if act >= 60 else None
  group["usd"] = round(group["usd"], 6)
  group["active_s"] = round(group["active_s"], 1)
  return group


def summary(days=30, now=None, cap=None):
  """Digest for `swd stats` over the last `days` local days (1 to 31), zero-filled.

  days: [{day, agent_usd, estimator_usd}] oldest first. agents / sources: groups by
  (source, model) / source, biggest spend first, with usd_per_turn and usd_per_hour taken
  over the sessions that have turns / active time only (hook-less spend stays out of the
  ratios). A session that switched model counts in each model's group with what grew on it;
  sources take whole sessions. estimator: cap, today_usd, month_usd, models [{model, calls,
  failed, usd, usd_per_call, avg_ms, plan, grade, tokens...}]. Rolled-up overflow counts in
  the day and month totals only."""
  names = _names(_span(days), now)
  per_day, sessions, parts, models = [], {}, {}, {}
  zero = lambda: dict.fromkeys(COUNTERS, 0)
  num = lambda d, k: _cnt(d.get(k), MAX_USD if k == "usd" else MAX_TOKENS) or 0
  for name in names:
    day = _load_day(name)
    per_day.append({"day": name, "agent_usd": round(_agent_usd(day), 6),
                    "estimator_usd": round(_estimator_usd(day), 6)})
    for sid, s in day["sessions"].items():
      t = sessions.setdefault(sid, zero())
      t["source"] = t.get("source", "unknown")
      for k in COUNTERS:
        t[k] += num(s, k)
      if isinstance(s.get("source"), str) and s["source"]:
        t["source"] = s["source"]
      own = s["model"] if isinstance(s.get("model"), str) and s["model"] else "unknown"
      rest = {k: num(s, k) for k in COUNTERS}
      for m, b in (s.get("by_model") or {}).items():
        p = parts.setdefault((sid, m), zero())
        for k in COUNTERS:
          v = min(num(b, k), rest[k])
          p[k] += v
          rest[k] -= v
      if any(rest.values()) or (sid, own) not in parts:
        p = parts.setdefault((sid, own), zero())
        for k in COUNTERS:
          p[k] += rest[k]
    for c in day["calls"]:
      m = models.setdefault(str(c.get("model") or "unknown"), {
        "model": str(c.get("model") or "unknown"), "calls": 0, "failed": 0, "usd": 0.0,
        "tokens_in": 0, "tokens_out": 0, "cache_read": 0, "cache_write": 0, "plan": 0,
        "grade": 0, "_ms": 0, "_msn": 0})
      m["calls"] += 1
      m["failed"] += 0 if c.get("ok") is not False else 1
      m["usd"] += _cnt(c.get("usd"), MAX_USD) or 0
      for k in ("tokens_in", "tokens_out", "cache_read", "cache_write"):
        m[k] += _cnt(c.get(k), MAX_TOKENS) or 0
      if c.get("purpose") in PURPOSES:
        m[c["purpose"]] += 1
      ms = _cnt(c.get("ms"), 3600 * 1000)
      if ms is not None:
        m["_ms"] += ms
        m["_msn"] += 1
  by_model, by_source = {}, {}
  busy = {sid for (sid, _), p in parts.items() if any(p.values())}
  for (sid, m), p in parts.items():
    if any(p.values()) or sid not in busy:  # a session with nothing at all still counts once
      _fold(by_model.setdefault((sessions[sid]["source"], m), _zero_group()), p)
  for t in sessions.values():
    _fold(by_source.setdefault(t["source"], _zero_group()), t)
  agents = []
  for (src, mod), g in by_model.items():
    agents.append(dict(_finish(g), source=src, model=mod))
  sources = [dict(_finish(g), source=src) for src, g in by_source.items()]
  for rows in (agents, sources):
    rows.sort(key=lambda r: (-r["usd"], r["source"], r.get("model", "")))
  est_models = []
  for m in models.values():
    ms, msn = m.pop("_ms"), m.pop("_msn")
    m["usd"] = round(m["usd"], 6)
    m["usd_per_call"] = m["usd"] / m["calls"]
    m["avg_ms"] = int(round(ms / msn)) if msn else None
    est_models.append(m)
  est_models.sort(key=lambda r: (-r["usd"], r["model"]))
  return {"days": per_day, "agents": agents, "sources": sources,
          "estimator": {"cap": cap, "today_usd": spent_today("estimator", now),
                        "month_usd": month_total("estimator", now), "models": est_models}}
