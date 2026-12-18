"""`swd stats`: the ledger summary as text lines.

render(summary, width, tier) takes what `ledger.summary` returns and gives one string per
line, each at most `width` cells. Colours come from the palette (muted labels, plain values,
the gauge ramp for the estimator against its cap); the plain tier uses no Nerd glyphs.
Anything missing from the summary is absent from the output, never a fake zero.
"""
import datetime
import math

from . import palette
from .ui import cells, glyphs
from .ui.cells import Line

LABEL = 12  # the label column of the headline rows
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
MAX_DAYS_SHOWN = 7
MIN_NAME = 18
MAX_NAME = 26

MUTED = "overlay0"
VALUE = "text"
SPARK = "subtext0"
BAD = "red"


# ---------- formatting ----------

def _num(v):
  if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
    return None
  return v


def _dict(v):
  return v if isinstance(v, dict) else {}


def _list(v):
  return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def fmt_usd(v):
  """USD without the unit: 123, 12.35, 3.10, 0.05, 0.006, 0.0004; two decimals at least."""
  v = _num(v)
  if v is None or v < 0.00005:
    return "0"
  if round(v, 2) >= 100:
    return "%.0f" % v
  s = "%.*f" % (2 if v >= 1 else 3 if v >= 0.001 else 4, v)
  head, _, tail = s.partition(".")
  return head + "." + (tail.rstrip("0").ljust(2, "0") if len(tail) > 2 else tail)


def fmt_count(v):
  """Compact counts: 812, 3.1k, 32k, 1.2M, 1G; nothing for none. A count that rounds up
  to the next unit moves to it (never 1000k)."""
  v = _num(v)
  if v is None or v <= 0:
    return ""
  if v < 1e3:
    return "%d" % v
  for div, unit in ((1e3, "k"), (1e6, "M"), (1e9, "G")):
    x = v / div
    s = ("%.1f" % x if x < 10 else "%.0f" % x).replace(".0", "")
    if float(s) < 1000 or unit == "G":
      return s + unit


def fmt_secs(ms):
  ms = _num(ms)
  if ms is None:
    return ""
  return "%.1fs" % (ms / 1000.0) if ms < 60000 else "%dm" % (ms // 60000)


def fmt_day(day):
  try:
    d = datetime.date.fromisoformat(day)
  except (TypeError, ValueError):
    return None
  return "%02d %s" % (d.day, MONTHS[d.month - 1])


def model_label(model):
  m = str(model).strip() if model else ""
  if not m:
    return "unknown"
  low = m.lower()
  for fam in ("haiku", "sonnet", "opus"):
    if fam in low:
      return fam.capitalize()
  if "deepseek" in low:
    return "DeepSeek Flash" if "flash" in low else "DeepSeek"
  tail = m.rsplit("/", 1)[-1]
  if not any(c.isascii() and c.isalnum() for c in tail):
    return "unknown"
  return "".join(c if c.isascii() and c.isprintable() else "_" for c in tail)


# ---------- line output ----------

def _sgr(fg, flags):
  out = ""
  if "b" in flags:
    out += "\x1b[1m"
  if "i" in flags:
    out += "\x1b[3m"
  if fg:
    out += palette.fg(fg)
  return out


def _ansi(line, colour):
  if not colour:
    return "".join(t for t, _, _, _ in line.r)
  out = []
  for text, fg, _, flags in line.r:
    sgr = _sgr(fg, flags)
    out.append(sgr + text + palette.RESET if sgr else text)
  return "".join(out)


def _ln():
  return Line()


def _label(ln, text, tier, glyph=None, col=LABEL):
  g = glyphs.glyph_sp(glyph, tier) if glyph else ""
  ln.add(g + text, MUTED)
  return ln.to(col)


def _flow(label, glyph, segments, width, tier):
  """Label then segments [(muted, value, unit, fg, flags)], wrapped under the label column."""
  lines, ln = [], _label(_ln(), label, tier, glyph)
  for muted, value, unit, fg, flags in segments:
    w = (cells.width(muted) + 1 if muted else 0) + cells.width(value) \
      + (1 + cells.width(unit) if unit else 0)
    if ln.w > LABEL and ln.w + 2 + w > width:
      lines.append(ln)
      ln = _ln().sp(LABEL)
    if ln.w > LABEL:
      ln.sp(2)
    if muted:
      ln.add(muted + " ", MUTED)
    ln.add(value, fg or VALUE, f=flags)
    if unit:
      ln.add(" " + unit, MUTED)
  lines.append(ln)
  return lines


# ---------- tables ----------

class Col:
  def __init__(self, head, width, rank, value):
    self.head, self.width, self.rank, self.value = head, width, rank, value


def _table(title, rows, cols, width, tier, glyph=None):
  """rows: [(label, indent, bold, record)]; columns go lowest-ranked first until the names
  keep MIN_NAME cells."""
  cols = sorted(cols, key=lambda c: c.rank)
  while cols and MIN_NAME + sum(c.width for c in cols) > width:
    cols.pop()
  longest = max([cells.width(lab) + ind for lab, ind, _, _ in rows] + [MIN_NAME])
  name_w = max(1, min(longest, MAX_NAME, width - sum(c.width for c in cols)))
  head = _label(_ln(), title, tier, glyph, col=0).cut(name_w).to(name_w)
  for c in cols:
    head.add(cells.fit(c.head, c.width, "r"), MUTED)
  out = [head]
  for lab, ind, bold, rec in rows:
    ln = _ln().sp(ind).add(cells.fit(lab, name_w - ind), VALUE, f="b" if bold else "")
    for c in cols:
      text, fg = c.value(rec)
      ln.add(cells.fit(text, c.width, "r"), fg or VALUE)
    out.append(ln)
  return out


def _ratio(rec, key):
  v = _num(rec.get(key))
  return (fmt_usd(v), None) if v is not None else ("", None)


def _total(r):
  return (fmt_usd(r.get("usd")), None) if _num(r.get("usd")) is not None else ("", None)


def _tokens(r):
  return fmt_count((_num(r.get("tokens_in")) or 0) + (_num(r.get("tokens_out")) or 0)), None


def _cache(r):
  return fmt_count((_num(r.get("cache_read")) or 0) + (_num(r.get("cache_write")) or 0)), None


def _agent_cols():
  return [
    Col("USD/turn", 9, 0, lambda r: _ratio(r, "usd_per_turn")),
    Col("USD/h", 8, 1, lambda r: _ratio(r, "usd_per_hour")),
    Col("turns", 6, 2, lambda r: (fmt_count(r.get("turns")), None)),
    Col("USD", 8, 3, _total),
    Col("tok", 7, 4, _tokens),
    Col("cache", 7, 5, _cache),
  ]


def _est_cols(any_failed):
  cols = [
    Col("USD/call", 9, 0, lambda r: _ratio(r, "usd_per_call")),
    Col("calls", 6, 1, lambda r: (fmt_count(r.get("calls")), None)),
    Col("time", 7, 3, lambda r: (fmt_secs(r.get("avg_ms")), None)),
    Col("USD", 8, 4, _total),
    Col("tok", 7, 5, _tokens),
  ]
  if any_failed:
    cols.append(Col("failed", 7, 2, lambda r: (fmt_count(r.get("failed")), BAD)))
  return cols


def _agent_rows(summary):
  groups = _list(summary.get("agents"))
  by_src = {}
  for g in groups:
    by_src.setdefault(str(g.get("source") or "unknown"), []).append(g)
  totals = {str(g.get("source") or "unknown"): g for g in _list(summary.get("sources"))}
  rows = []
  for src, models in by_src.items():
    if len(models) == 1:
      rows.append(("%s %s" % (src, model_label(models[0].get("model"))), 0, False, models[0]))
      continue
    rows.append((src, 0, True, totals.get(src) or _sum_group(models)))
    rows.extend((model_label(m.get("model")), 2, False, m) for m in models)
  return rows


def _sum_group(models):
  out = {}
  for k in ("usd", "turns", "tokens_in", "tokens_out", "cache_read", "cache_write"):
    out[k] = sum(_num(m.get(k)) or 0 for m in models)
  return out


# ---------- sections ----------

def _spend(summary, width, tier):
  days = _list(summary.get("days"))
  vals = [max(0.0, _num(d.get("agent_usd")) or 0.0) for d in days]
  lines = []
  if any(vals):
    cols = width - LABEL
    ln = _label(_ln(), "usage", tier)
    ln.add(cells.spark(vals[-cols:] if cols > 0 else []), SPARK)
    lines.append(ln)
  return lines


def _headline(summary, width, tier):
  days = _list(summary.get("days"))
  today = _num(days[-1].get("agent_usd")) if days else None
  total = sum(max(0.0, _num(d.get("agent_usd")) or 0.0) for d in days)
  segs = []
  if today:
    segs.append(["today", fmt_usd(today), "", None, "b"])
  if total and len(days) > 1 and total > (today or 0) + 1e-9:
    segs.append(["%dd" % len(days), fmt_usd(total), "", None, ""])
  if segs:
    segs[-1][2] = "USD"
  return _flow("agents", "model", segs, width, tier) if segs else []


def _estimator(summary, width, tier):
  e = _dict(summary.get("estimator"))
  today, month, cap = _num(e.get("today_usd")), _num(e.get("month_usd")), _num(e.get("cap"))
  segs = []
  if cap is not None and cap > 0 and today is not None:
    pct = today / cap * 100
    fg = cells.ramp(pct)
    segs.append(("today", "%s of %s" % (fmt_usd(today), fmt_usd(cap)), "USD",
                 BAD if today >= cap else fg, ""))
    if today >= cap:
      segs.append(("", "paused", "", BAD, "b"))
  elif today:
    segs.append(("today", fmt_usd(today), "USD", None, ""))
  if month:
    segs.append(("month", fmt_usd(month), "" if segs else "USD", None, ""))
  return _flow("estimator", "estimator", segs, width, tier) if segs else []


def _day_rows(summary, width, tier):
  days = [d for d in _list(summary.get("days")) if fmt_day(d.get("day"))
          and ((_num(d.get("agent_usd")) or 0) > 0 or (_num(d.get("estimator_usd")) or 0) > 0)]
  days = days[-MAX_DAYS_SHOWN:][::-1]
  if not days:
    return []
  any_est = any((_num(d.get("estimator_usd")) or 0) > 0 for d in days)
  head = _label(_ln(), "day", tier, col=0).to(10)
  head.add(cells.fit("agents", 9, "r"), MUTED)
  if any_est:
    head.add(cells.fit("estimator", 11, "r"), MUTED)
  out = [head]
  for d in days:
    ln = _ln().add(fmt_day(d["day"]), VALUE).to(10)
    a = _num(d.get("agent_usd")) or 0
    ln.add(cells.fit(fmt_usd(a) if a > 0 else "", 9, "r"), VALUE)
    if any_est:
      e = _num(d.get("estimator_usd")) or 0
      ln.add(cells.fit(fmt_usd(e) if e > 0 else "", 11, "r"), VALUE)
    out.append(ln)
  return out


def _est_rows(summary):
  return [(model_label(m.get("model")), 0, False, m)
          for m in _list(_dict(summary.get("estimator")).get("models"))]


# ---------- entry point ----------

def render(summary, width, tier, colour=True):
  """Text lines of `swd stats`. tier is "nerd" or "plain"; colour=False drops the escapes."""
  tier = tier if tier in glyphs.TIERS else glyphs.PLAIN
  width = max(0, int(width)) if _num(width) is not None else 80
  s = _dict(summary)
  blocks = [
    _spend(s, width, tier) + _headline(s, width, tier) + _estimator(s, width, tier),
    _day_rows(s, width, tier),
  ]
  rows = _agent_rows(s)
  if rows:
    blocks.append(_table("per turn", rows, _agent_cols(), width, tier))
  erows = _est_rows(s)
  if erows:
    any_failed = any((_num(m.get("failed")) or 0) > 0 for m in _list(_dict(s.get("estimator"))
                                                                    .get("models")))
    blocks.append(_table("estimator", erows, _est_cols(any_failed), width, tier))
  blocks = [b for b in blocks if b]
  if not blocks:
    return [_ansi(Line().add("no usage yet", MUTED).cut(width), colour)]
  out = []
  for i, b in enumerate(blocks):
    if i:
      out.append("")
    out.extend(_ansi(ln.cut(width), colour) for ln in b)
  return out
