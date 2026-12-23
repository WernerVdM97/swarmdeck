"""Claude statusline feed: `swd statusline` pipes the statusline JSON here.

Per-agent fields go onto the record of the session the payload names (never creating one:
the hooks own lifecycle); global facts go in `<state root>/facts.json`. Both are written
only when something changed. `ingest` never raises: it runs in the background of every
statusline refresh.

Record fields: model (family, lower case), effort, context (%), tokens_in, tokens_out
(session totals summed from the transcript like the statusline bar, one count per
message id, else the payload's own figures; tokens_cr and tokens_cw are the cache read and
write parts of tokens_in, for the ledger), pr (number), pr_url (and the PR title's
Jira keys through prinfo); `tok_src` is [sha1 of the
transcript path, read offset, last message id, inode, mtime_ns, size]: the file is read
afresh when its inode, or its size or mtime against the last read, shows it was replaced.
`mcp` is not in the payload: the statusline script counts the configured servers for its bar
and passes the same number (`swd statusline --mcp N`), stored on the record. The ultracode
marker is not in the payload.

facts.json: limits {h5, wk: {pct, resets_at}} (per window the later resets_at wins, equal
takes the higher pct; a resets_at beyond the window's length is treated as missing, else it
would win forever) and cache {id: {expires, hit}}. Spend is not kept here: the usage
ledger is the single source (its max-merge of a session's cumulative cost copes with late
payloads and resumed sessions), and the payload's cost goes there. An old file's `usage` and
`cost` sections are ignored and dropped on the next write. `facts()` turns it into what the
dashboard reads: limits {pct, reset text}, cache, and usage_7d from the ledger.
"""
import fcntl
import hashlib
import json
import math
import os
import sys
import time

from . import ledger, prinfo, state, store
from .shown import facts_path, load_facts as _load

MAX_CACHE = 32
MAX_CHUNK = 4 * 1024 * 1024
MAX_STDIN = 1024 * 1024
MAX_ID = 100
TMP_AGE = 60
LOCK_TRIES = 10
LOCK_WAIT = 0.02
SECTIONS = ("limits", "cache")
# Each limit window's length; the slack covers a window rounded up to the hour.
WINDOW = {"h5": 5 * 3600, "wk": 7 * 86400}
WINDOW_SLACK = 3600
FAMILIES = ("opus", "sonnet", "haiku")


def _num(v):
  if isinstance(v, bool) or not isinstance(v, (int, float)):
    return None
  return v if math.isfinite(v) else None


def _str(v):
  return v if isinstance(v, str) and v else None


def _dict(v):
  return v if isinstance(v, dict) else {}


def _tidy(x):
  return int(x) if x == int(x) else round(x, 1)


def _reset_at(key, at, now):
  """at when it is a plausible resets_at for window key, else None."""
  if at is None or at <= 0 or at > now + WINDOW.get(key, WINDOW["wk"]) + WINDOW_SLACK:
    return None
  return at


# ---------- payload -> record fields ----------

def _model(m):
  m = _dict(m)
  name = (_str(m.get("display_name")) or "").lower()
  ident = (_str(m.get("id")) or "").lower()
  for fam in FAMILIES:
    if fam in name or fam in ident:
      return fam
  first = name.split(" ")[0] if name else ""
  return first[:24] or None


def _fields(p):
  """Record fields from the payload; None means the field goes (never the model)."""
  eff = _str(_dict(p.get("effort")).get("level"))
  cw = _dict(p.get("context_window"))
  ctx = _num(cw.get("used_percentage"))
  pr = _dict(p.get("pr")).get("number")
  ok = isinstance(pr, int) and not isinstance(pr, bool) and pr > 0
  out = {"effort": eff[:16] if eff else None,
         "context": int(math.floor(ctx + 0.5)) if ctx is not None and 0 <= ctx <= 1000 else None,
         "pr": pr if ok else None}
  model = _model(p.get("model"))
  if model:
    out["model"] = model
  return out


def _usage_total(o):
  u = _dict(_dict(o.get("message")).get("usage"))
  n = [_num(u.get(k)) or 0 for k in ("input_tokens", "cache_creation_input_tokens",
                                       "cache_read_input_tokens")]
  return sum(n), _num(u.get("output_tokens")) or 0, n[2], n[1]


def _scan(data, last=None):
  """(in, out, cache read, cache write, last id) over the complete JSON lines of data; a
  message id counts once. `in` includes the cache counts, as the header shows it."""
  ti = to = cr = cw = 0
  seen = set()
  for line in data.split(b"\n"):
    if b'"usage"' not in line:
      continue
    try:
      o = json.loads(line)
    except ValueError:
      continue
    if not isinstance(o, dict):
      continue
    mid = _str(_dict(o.get("message")).get("id"))
    if mid:
      mid = mid[:MAX_ID]
      dup = mid == last or mid in seen
      seen.add(mid)
      last = mid
      if dup:
        continue
    i, out, r, w = _usage_total(o)
    ti, to, cr, cw = ti + i, to + out, cr + r, cw + w
  return ti, to, cr, cw, last


def _tokens(rec, p):
  """tokens_in, tokens_out, tok_src: transcript totals read from where the last ingest
  stopped; the payload's figures when the transcript cannot be read."""
  cw = _dict(p.get("context_window"))
  path = _str(p.get("transcript_path"))
  if path:
    h = hashlib.sha1(path.encode("utf-8", "surrogatepass")).hexdigest()
    src = rec.get("tok_src")
    off = ti = to = cr_ = cwr = 0
    last = None
    prev = None
    if (isinstance(src, list) and len(src) == 6 and src[0] == h and isinstance(src[1], int)
        and isinstance(src[2], (str, type(None))) and all(isinstance(x, int) for x in src[3:])):
      off, last, prev = src[1], src[2], src[3:]
      ti, to = rec.get("tokens_in") or 0, rec.get("tokens_out") or 0
      cr_, cwr = rec.get("tokens_cr") or 0, rec.get("tokens_cw") or 0
    try:
      with open(path, "rb") as f:
        st = os.fstat(f.fileno())
        if prev and (st.st_ino != prev[0] or st.st_size < max(off, prev[2])
                     or (st.st_size == prev[2] and st.st_mtime_ns != prev[1])):
          off = ti = to = cr_ = cwr = 0
          last = None
        f.seek(off)
        data = f.read(MAX_CHUNK)
      cut = data.rfind(b"\n") + 1
      if not cut and len(data) >= MAX_CHUNK:
        cut = len(data)
      i, o, r, w, last = _scan(data[:cut], last)
      ti, to, cr_, cwr = ti + i, to + o, cr_ + r, cwr + w
      return {"tokens_in": ti or None, "tokens_out": to or None,
              "tokens_cr": cr_ or None, "tokens_cw": cwr or None,
              "tok_src": [h, off + cut, last, st.st_ino, st.st_mtime_ns, st.st_size]}
    except (OSError, ValueError):
      pass
  i, o = _num(cw.get("total_input_tokens")), _num(cw.get("total_output_tokens"))
  return {"tokens_in": int(i) if i and i > 0 else None,
          "tokens_out": int(o) if o and o > 0 else None,
          "tokens_cr": None, "tokens_cw": None, "tok_src": None}


def _differs(rec, fields):
  return any((rec.get(k) != v) if v is not None else (k in rec) for k, v in fields.items())


def _apply(fields):
  def fn(rec):
    if rec is None or rec.get("state") == state.GONE:
      return rec
    new = dict(rec)
    for k, v in fields.items():
      if v is None:
        new.pop(k, None)
      else:
        new[k] = v
    return new
  return fn


# ---------- facts.json ----------

def _sweep(root):
  """Drop temp files a crashed writer left behind."""
  try:
    names = os.listdir(root)
  except OSError:
    return
  cutoff = time.time() - TMP_AGE
  for n in names:
    if n.startswith(".facts.") and n.endswith(".tmp"):
      try:
        path = os.path.join(root, n)
        if os.stat(path).st_mtime < cutoff:
          os.unlink(path)
      except OSError:
        pass


def _save(d):
  root = store.state_root()
  made = not os.path.isdir(root)
  os.makedirs(root, mode=0o700, exist_ok=True)
  if made:
    os.chmod(root, 0o700)
  _sweep(root)
  tmp = os.path.join(root, ".facts.%s.tmp" % os.urandom(6).hex())
  fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
  try:
    with os.fdopen(fd, "w", encoding="utf-8") as f:
      json.dump(d, f, separators=(",", ":"))
    os.replace(tmp, facts_path())
  except BaseException:
    try:
      os.unlink(tmp)
    except OSError:
      pass
    raise


def _section(d, key):
  v = d.get(key)
  return dict(v) if isinstance(v, dict) else {}


def _clean(d):
  """The known sections of d that hold something."""
  return {k: v for k, v in ((k, _section(d, k)) for k in SECTIONS) if v}


def _next_facts(old, sid, p, has_agent, now, live=()):
  """The facts after this payload (a copy; old is untouched). live: the ids whose cache entry
  goes last when there are too many, because an agent that sleeps has the oldest one."""
  new = {k: _section(old, k) for k in SECTIONS}
  rl = _dict(p.get("rate_limits"))
  for key, win in (("h5", "five_hour"), ("wk", "seven_day")):
    w = _dict(rl.get(win))
    pct, at = _num(w.get("used_percentage")), _reset_at(key, _num(w.get("resets_at")), now)
    if pct is not None and 0 <= pct <= 1000:
      e = {"pct": _tidy(pct)}
      if at is not None:
        e["resets_at"] = int(at)
        have = _dict(new["limits"].get(key))
        have_at = _reset_at(key, _num(have.get("resets_at")), now)
        have_pct = _num(have.get("pct"))
        if have_at is not None and e["resets_at"] < have_at:
          continue
        if have_at == e["resets_at"] and have_pct is not None:
          e["pct"] = max(e["pct"], have_pct)
      new["limits"][key] = e
  pc = _dict(p.get("prompt_cache"))
  if has_agent:
    if pc.get("caching_observed") is True:
      exp, hit = _num(pc.get("expires_at")), _num(pc.get("hit_ratio"))
      e = {"expires": int(exp) if pc.get("warm") is True and exp and exp > 0 else 0}
      if hit is not None and 0 <= hit <= 10:
        e["hit"] = int(math.floor(hit * 100 + 0.5))
      new["cache"][sid] = e
    else:
      new["cache"].pop(sid, None)
  if len(new["cache"]) > MAX_CACHE:
    keep = sorted(new["cache"].items(), key=lambda kv: (kv[0] in live, _num(kv[1].get("expires")) or 0, kv[0]),
                  reverse=True)
    new["cache"] = dict(keep[:MAX_CACHE])
  return new


def _lock(fd):
  """Take the facts lock, waiting ~200 ms at most; False means give up."""
  for _ in range(LOCK_TRIES):
    try:
      fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
      return True
    except OSError:
      time.sleep(LOCK_WAIT)
  return False


def _update_facts(sid, p, has_agent, now):
  root = store.state_root()
  if not os.path.isdir(root) and not _worth(p):
    return
  os.makedirs(root, mode=0o700, exist_ok=True)
  fd = os.open(os.path.join(root, ".facts.lock"), os.O_RDWR | os.O_CREAT, 0o600)
  try:
    if not _lock(fd):
      return
    old = _load()
    live = ()
    if len(_section(old, "cache")) >= MAX_CACHE:
      live = {r["id"] for r in store.load_all() if r["state"] != state.GONE}
    new = _clean(_next_facts(old, sid, p, has_agent, now, live))
    if new != _clean(old):
      _save(new)
  finally:
    os.close(fd)


def _worth(p):
  """Whether the payload carries anything for facts.json (so a bare payload creates no
  state directory)."""
  return bool(_dict(p.get("rate_limits")) or _dict(p.get("prompt_cache")))


# ---------- entry point ----------

def ingest(payload, env=None, now=None, mcp=None):
  try:
    _ingest(payload, os.environ if env is None else env, time.time() if now is None else now, mcp)
  except Exception:
    pass


def _feed_ledger(sid, p, fields, now):
  """Session totals to the usage ledger: spend from the payload (every session the
  statusline sees), tokens from the record's transcript totals (tracked agents only; the
  payload's own figures, with no transcript behind them, include the cache and are left
  out). A session's first sighting is a baseline."""
  vals = {}
  cost = _num(_dict(p.get("cost")).get("total_cost_usd"))
  if cost is not None and cost >= 0:
    vals["usd"] = cost
  if fields and fields.get("tok_src") is not None:
    ti = fields.get("tokens_in")
    cr, cw = fields.get("tokens_cr"), fields.get("tokens_cw")
    if ti:
      vals["tokens_in"] = max(0, ti - (cr or 0) - (cw or 0))
    for key, v in (("tokens_out", fields.get("tokens_out")), ("cache_read", cr),
                   ("cache_write", cw)):
      if v:
        vals[key] = v
  if vals:
    ledger.note_session(sid, now=now, baseline=True, source="claude", model=_model(p.get("model")),
                        **vals)


def _ingest(p, env, now, mcp=None):
  if not isinstance(p, dict) or env.get("SWD_ESTIMATOR") not in (None, "", "0"):
    return
  sid = _str(p.get("session_id"))
  if not sid or len(sid) > 200:
    return
  rec = store.load(sid)
  has_agent = rec is not None and rec.get("state") != state.GONE
  fields = None
  if has_agent:
    fields = _fields(p)
    fields.update(_tokens(rec, p))
    if mcp is not None:
      fields["mcp"] = mcp
    url = prinfo.url_of(p) if fields.get("pr") else None
    fields["pr_url"] = url
    fetch = prinfo.due(rec, url, now)
    if fetch:
      fields.update(prinfo.claim(url, now))
    if _differs(rec, fields):
      store.update(sid, _apply(fields))
    if fetch:
      prinfo.spawn(sid)
  _update_facts(sid, p, has_agent, now)
  try:
    _feed_ledger(sid, p, fields, now)
  except Exception:
    pass


def mcp_arg(argv):
  """The count from `--mcp N`: a whole number 0..999, else None."""
  try:
    i = argv.index("--mcp")
    v = argv[i + 1]
  except (ValueError, IndexError, AttributeError):
    return None
  return int(v) if isinstance(v, str) and v.isascii() and v.isdigit() and len(v) <= 3 else None


def run(stdin=None, argv=()):
  """Exit code of `swd statusline [--mcp N]`: the payload on stdin, always 0, never a word
  out."""
  try:
    stdin = sys.stdin if stdin is None else stdin
    if getattr(stdin, "isatty", lambda: False)():
      return 0
    ingest(json.loads(stdin.read(MAX_STDIN)), mcp=mcp_arg(list(argv)))
  except (Exception, RecursionError):
    pass
  return 0


# ---------- dashboard reader ----------

def fmt_left(secs):
  """Time left as the statusline writes it: <1m, 12m, 2.1h, 4.5d."""
  if secs < 60:
    return "<1m"
  if secs < 3600:
    return "%dm" % (secs // 60)
  div, unit = (86400.0, "d") if secs >= 86400 else (3600.0, "h")
  v = "%.1f" % (secs / div)
  return (v[:-2] if v.endswith(".0") else v) + unit


def facts(now=None):
  """limits, cache and usage_7d (the ledger's agent spend per day, omitted when none) for
  the dashboard's facts; {} when there is nothing."""
  now = time.time() if now is None else now
  d = _load()
  out = {}
  limits = {}
  for key, v in _dict(d.get("limits")).items():
    pct, at = _num(_dict(v).get("pct")), _num(_dict(v).get("resets_at"))
    if pct is None or (at is not None and (at <= now or _reset_at(key, at, now) is None)):
      continue
    limits[key] = {"pct": pct}
    if at is not None:
      limits[key]["reset"] = fmt_left(at - now)
  if limits:
    out["limits"] = limits
  vals = ledger.daily(7, "agent", now)
  if any(vals):
    out["usage_7d"] = vals
  cache = {}
  for sid, v in _dict(d.get("cache")).items():
    exp, hit = _num(_dict(v).get("expires")), _num(_dict(v).get("hit"))
    if exp is not None:
      cache[sid] = {"expires": exp} if hit is None else {"expires": exp, "hit": hit}
  if cache:
    out["cache"] = cache
  return out
