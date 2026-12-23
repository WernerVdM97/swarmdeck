"""Dashboard layout: header, needs-you strip, agent list, drill-in detail, footer, popup, CLI.

A port of the prototype picker to the cell engine. Every
function is pure: records, facts, tier, clock and selection in (a `Ctx`), `Line`s or a
`Grid` out. Nothing reads the state dir, tmux or the clock (except `Ctx.now` defaulting
to time.time()); faces are the one lookup, and they come from swarmdeck.faces.

Two layouts. The compact one (`popup_body`) is the popup's and any terminal under
WIDE_CLI columns (a phone): header, rule, strips, the list or, with `Ctx.open`, the
selected agent's drill-in (heading, then the whole detail), a rule and the footer. tmux
draws the popup's border in production (`display-popup -b heavy` with the title " swd " on
tmux 3.3 or newer), so the dashboard paints only the inside; `popup(boxed=True)` draws a
frame of its own for the golden snapshots. The wide one (`cli_body`, WIDE_CLI columns or more) adds the
state counts to the header and shows the list (LIST_W columns) beside the selected
agent's detail.

Every pill and fact row keeps its place when its value is unknown: a dim `-` stands in
(never a fake zero), so nothing jumps and the click targets stay put. Facts that other
modules provide come through `Ctx.facts`, each optional:

  clock       "HH:MM" text; default is `now` in local time
  limits      {"h5": {"pct": 42, "reset": "2.1h"}, "wk": {"pct": 18, "reset": "4d"}}
  usage_7d    agents' USD per day, oldest first (sparkline; the last is today's spend)
  cache       {agent id: {"expires": epoch seconds, "hit": 88}}   (0 or past = cold)
  git         {agent id: {"repo", "branch", "worktree", "jira", "pr"}}; else the record's
  estimator   {"month": 0.22, "today": 0.01, "cap": 0.05, "paused": False}
  toggles     {"est": True, "bell": True}                (footer pills; off is struck)
  jira_projects  the `jira_projects` setting ("AB,CD"): only those keys count; empty is any
  jira_url       the `jira_url` setting: a Jira key links to its page on that site; empty is no link

Record fields read: id, state, state_since, ts, window, pane, cwd, repo, nogit, label,
title, short_title, branch, worktree, progress, estimate, loop, loop_est, drift,
why/kind (strip), parent, headless, bg, source, agent_type (sub-agents); for the detail: tool,
tool_since (activity), next (the agent's next action), todos [{"label", "status"}] (the
agent's own task list: pending, in_progress, completed) else milestones [{"label",
"status"}] (the estimator's: done, skipped, pending, followup; an old {"label", "done"}
still reads), loop_text, drift_text, model, effort, context (%), mcp (count), tokens_in,
tokens_out (numbers or text such as "233k"), pr_jira, prompt_jira, jira (Jira keys, see
_jira_keys), pr, pr_url (its page).
"""
import math
import os
import re
import time
from collections import namedtuple

from swarmdeck import faces, gitinfo, links, palette, render_tmux, state
from swarmdeck.ui import cells, glyphs
from swarmdeck.ui.cells import Grid, L

ON_FILL = "on_accent"  # text on a coloured fill
GROUND = "bg"         # what a colour fades towards
GREY = "surface_1"
COLD_WARN = 600      # seconds of warm cache left that earn a row flag
SUB_INDENT = 5
SPARK_DAYS = 8
STRIP_BG = "warn"
BORDER = "accent"
TITLE = " swd "
LIST_W = 50          # the CLI's list column
WIDE_CLI = 90        # below this a terminal gets the compact (popup) layout
LABEL_COLS = (10, 14)  # fact label column, then two value columns
FACT_X = (1, 12, 26, 38)  # the drill-in's four fact columns
FACT_ROWS = 2
NEXT_MIN = 8         # room the next action needs beside the progress pill
EFFORT = {"low": "teal", "medium": "green", "high": "yellow", "xhigh": "pink", "max": "rose"}
REST = render_tmux.REST
COLD_SHOWN = REST + ("waiting",)  # a working agent warms its cache again
JUMP_X = 6           # a tap this far into a list row (face, state glyph) jumps to the pane
AHEAD = 2            # roadmap steps shown after the current one when rows are short
MAX_FOLLOWUPS = 3
# the wide header's count pills; a new session ("spawned") counts as idle
COUNT_STATES = ("waiting", "error", "done", "quiet", state.DELEGATING, "running", "idle", state.ASLEEP)
DASH = "-"           # the stand-in for an unknown value

# starts: where to scroll to for each agent (a heading above it included); spans: its own rows,
# [(Agent, first, end)]; sel_start and sel_end: the selected one's
Listing = namedtuple("Listing", "lines starts sel_end sel_start spans")


def _num(v):
  return v if state.finite_number(v) else None


def _dict(v):
  return v if isinstance(v, dict) else {}


def _str(v):
  return v if isinstance(v, str) and v else None


def _nat(v):
  v = _num(v)
  return int(v) if v is not None and v >= 0 else None


def _pct(v):
  v = _num(v)
  return None if v is None else int(min(100, max(0, math.floor(v + 0.5))))


def fmt_tokens(v):
  """233000 -> "233k"; text passes through; anything else None."""
  if isinstance(v, str):
    return v.strip() or None
  n = _num(v)
  if n is None or n < 0:
    return None
  if n < 1000:
    return "%d" % n
  k = int(math.floor(n / 1000.0 + 0.5))
  if k < 1000:
    return "%dk" % k
  return ("%.1f" % (n / 1e6)).replace(".0", "") + "M"


MILESTONE_STATUS = ("done", "skipped", "pending", "followup")
TODO_STATUS = ("pending", "in_progress", "completed")


def _milestones(v):
  """[(label, status)] from the record's milestones (done, skipped, pending, followup; an
  old {"done": bool} reads as done or pending), junk items dropped; None when there are
  none."""
  out = []
  for m in v if isinstance(v, list) else []:
    label = _str(m.get("label")) if isinstance(m, dict) else None
    if not label:
      continue
    st = m.get("status")
    if st not in MILESTONE_STATUS:
      st = "done" if m.get("done") else "pending"
    out.append((label, st))
  return out or None


def _todos(v):
  """[(label, status)] from the agent's own task list, or None."""
  out = []
  for t in v if isinstance(v, list) else []:
    label = _str(t.get("label")) if isinstance(t, dict) else None
    if label and t.get("status") in TODO_STATUS:
      out.append((label, t["status"]))
  return out or None


def _cents(v):
  return ("%.1f" % (v * 100)).rstrip("0").rstrip(".") or "0"


def money(v, per):
  """(number, unit) for a USD amount per day or month: ("5.92", " $/d"), and in cents
  below one cent: ("0.6", "\u00a2/m")."""
  if 0 < v < 0.01:
    return _cents(v), "\u00a2/" + per
  return "%.2f" % v, " $/" + per


def _jira_keys(rec, git, projects):
  """Jira keys from the first source that has any: the branch, the PR title, the session
  title, then the first prompt naming one. Within a source, in order of appearance."""
  def keys(*vals):
    words = []
    for v in vals:
      words += [x for x in (v if isinstance(v, list) else [v]) if isinstance(x, str)]
    return gitinfo.jira_keys(" ".join(words), projects)
  for src in ((git.get("branch") if git.get("jira") else None, git.get("jira")),
              (rec.get("pr_jira"),), (rec.get("title"),), (rec.get("prompt_jira"),),
              (rec.get("jira"),)):
    found = keys(*src)
    if found:
      return found
  return []


def compact(mode, w):
  """True when the popup layout applies: the popup itself, or a terminal under WIDE_CLI."""
  return mode == "popup" or w < WIDE_CLI


def fmt_age(s):
  s = max(0, s)
  if s < 60:
    return "%ds" % s
  if s < 3600:
    return "%dm" % (s // 60)
  if s < 36000:
    return ("%.1f" % (s / 3600.0)).replace(".0", "") + "h"
  return "%dh" % (s // 3600) if s < 360000 else "%dd" % (s // 86400)


def _mix(a, b, t):
  """Palette colour a towards b by t, as #rrggbb (the picker's mix); a itself when the
  palette is unreadable."""
  ha, hb = palette.hex(a), palette.hex(b)
  if ha is None or hb is None:
    return a
  out = []
  for i in (1, 3, 5):
    x, y = int(ha[i:i + 2], 16), int(hb[i:i + 2], 16)
    out.append(int(math.floor(x * (1 - t) + y * t + 0.5)))
  return "#%02x%02x%02x" % tuple(out)


def _window_key(w):
  m = re.search(r"\d+", w) if isinstance(w, str) else None
  return (0, int(m.group()), "") if m else (1, 0, str(w or ""))


class Agent(object):
  """A top-level agent as the layout reads it: its record, effective state, subagents."""

  def __init__(self, rec, subs, facts):
    self.rec = rec
    self.id = rec["id"]
    self.subs = subs
    self.st = state.effective_state(rec, subs)
    self.working = len(state.working(rec, subs))
    self.since = self._since()
    cwd = _str(rec.get("cwd"))
    folder = os.path.basename(cwd.rstrip("/")) if cwd and cwd.strip("/") else None
    facts_git = _dict(facts.get("git"))
    git = _dict(facts_git.get(self.id))
    self.repo = _str(rec.get("repo")) or _str(git.get("repo")) or folder
    self.wt = _str(git.get("worktree")) or _str(rec.get("worktree"))
    self.br = _str(git.get("branch")) or _str(rec.get("branch"))
    self.title = _str(rec.get("label")) or _str(rec.get("title")) or self.wt or self.br or self.repo or self.id
    self.short_title = _str(rec.get("short_title"))
    self.todos = _todos(rec.get("todos"))
    self.measured = render_tmux.measured(rec.get("progress")) or self._todo_count()
    self.estimate = render_tmux.estimate(rec, self.st)
    self.loop = _num(rec.get("loop")) or (True if rec.get("loop_est") else None)
    self.drift = bool(rec.get("drift"))
    cache = _dict(_dict(facts.get("cache")).get(self.id))
    self.expires = _num(cache.get("expires"))
    self.cold = bool(rec.get("cold"))
    self.hit = _pct(cache.get("hit"))
    self.model, self.effort = _str(rec.get("model")), _str(rec.get("effort"))
    self.context, self.mcp = _pct(rec.get("context")), _nat(rec.get("mcp"))
    self.tin, self.tout = fmt_tokens(rec.get("tokens_in")), fmt_tokens(rec.get("tokens_out"))
    self.next = _str(rec.get("next"))
    self.steps = _milestones(rec.get("milestones"))
    self.loop_text, self.drift_text = _str(rec.get("loop_text")), _str(rec.get("drift_text"))
    self.tool, self.tool_since = _str(rec.get("tool")), _num(rec.get("tool_since"))
    self.jira_keys = _jira_keys(rec, git, gitinfo.projects(facts.get("jira_projects")))
    self.jira = self.jira_keys[0] if self.jira_keys else None
    pr = _nat(git.get("pr")) or _nat(rec.get("pr"))
    self.pr = pr or None
    self.jira_url = links.jira_url(facts.get("jira_url"), self.jira)
    self.pr_url = links.safe(rec.get("pr_url")) if self.pr == _nat(rec.get("pr")) else None

  def _todo_count(self):
    if not self.todos:
      return None
    return sum(1 for _, s in self.todos if s == "completed"), len(self.todos)

  def _since(self):
    if self.st in (state.DELEGATING, state.ASLEEP):  # no record has these: since the turn ended
      pick = [self.rec]
    else:
      pick = [r for r in [self.rec] + self.subs if r["state"] == self.st]
    times = [r.get("state_since", r.get("ts")) for r in pick]
    times = [t for t in times if state.finite_number(t)]
    return min(times) if times else None


def _depth_first(rec_id, kids, seen):
  out = []
  for c in kids.get(rec_id, []):
    if c["id"] not in seen:
      seen.add(c["id"])
      out.append(c)
      out.extend(_depth_first(c["id"], kids, seen))
  return out


class Ctx(object):
  """Everything a render reads. records: swd records (invalid and gone ones are ignored);
  facts: see the module doc; tier: glyphs.NERD or PLAIN; now: epoch seconds; selected:
  an agent id; t_ms: animation clock in milliseconds, None for a still frame; open: the
  popup shows the selected agent's detail instead of the list (Space toggles it); exited: rows
  for background sessions that only their harness still lists (harness.exited), never counted.
  note: a line that takes the footer's place."""

  def __init__(self, records, facts=None, tier=glyphs.NERD, now=None, selected=None, t_ms=None,
               rollups=None, open=False, exited=()):
    if tier not in glyphs.TIERS:
      raise ValueError("unknown tier %r" % (tier,))
    self.facts = facts if isinstance(facts, dict) else {}
    self.tier = tier
    self.now = time.time() if now is None else now
    self.selected = selected
    self.t_ms = t_ms
    self.open = bool(open)
    self.note = None
    live = [r for r in (records or []) if state.valid_record(r) and r["state"] != state.GONE]
    live = state.mark_cold(live, self.facts.get("cache"), self.now)
    self.records = live
    self._rollups = rollups
    kids = state.children(live)
    ids = {r["id"] for r in live}
    self.agents, self.headless = [], []
    for r in live:
      if r.get("parent"):
        continue
      subs = _depth_first(r["id"], kids, {r["id"]})
      subs.sort(key=lambda s: state.urgency_rank(s["state"]))
      a = Agent(r, subs, self.facts)
      (self.headless if state._headless(r) else self.agents).append(a)
    for group in (self.agents, self.headless):
      group.sort(key=lambda a: (state.urgency_rank(a.st), _window_key(a.rec.get("window")), a.id))
    self.exited = sorted((Agent(r, [], self.facts) for r in exited), key=lambda a: (-(a.since or 0), a.id))
    self.order = self.agents + self.headless + self.exited  # as listed, and as the cursor moves
    self.orphans = [r for r in live if r.get("parent") and r["parent"] not in ids]

  def agent(self, agent_id):
    """The top-level agent with that id, headless and exited ones included, or None."""
    return next((a for a in self.order if a.id == agent_id), None) if agent_id else None

  @property
  def nf(self):
    return self.tier == glyphs.NERD

  @property
  def rollups(self):
    if self._rollups is None:
      self._rollups = state.global_rollup(self.records)
    return self._rollups

  def age(self, since):
    return int(max(0, self.now - since)) if state.finite_number(since) else 0

  def clock(self):
    c = self.facts.get("clock")
    text = c if isinstance(c, str) and c else time.strftime("%H:%M", time.localtime(self.now))
    return text.replace(":", " ") if self.t_ms is not None and (self.t_ms // 1000) % 2 else text

  def flash(self):
    return self.t_ms is not None and (self.t_ms // 500) % 2 == 1

  def usage(self):
    v = self.facts.get("usage_7d")
    return [x for x in v if _num(x) is not None] if isinstance(v, list) else []


# ---------- small pieces ----------

def _gi(ctx, key):
  return glyphs.glyph_sp(key, ctx.tier)


def _sglyph(ctx, st):
  if ctx.t_ms is not None and st == "running":
    return glyphs.spinner_frame(ctx.tier, ctx.t_ms)
  return glyphs.state_glyph(st, ctx.tier)


def _scol(st):
  return glyphs.STATE_COLOUR.get(st, glyphs.STATE_COLOUR["idle"])


def _pad_left(line, n):
  line.cut(n)
  return L().sp(n - line.w).cat(line)


def _clip(line, n):
  """Cut to n cells with an ellipsis in the style of the last run."""
  if line.w <= n:
    return line
  last = line.r[-1] if line.r else (None, None, None, "")
  line.cut(max(0, n - 1))
  if n > 0:
    line.add(cells.ELLIPSIS, last[1], last[2], last[3])
  return line


def _pill(head, head_bg, tail, tight=False):
  """Square pill: coloured head, grey tail for the secondary text."""
  l = L().add(" " + head if tight else " " + head + " ", ON_FILL, head_bg, "b")
  if tail is not None:
    l.add(tail + " " if tight else " " + tail + " ", "fg_dim", GREY)
  return l


def _rule(w):
  return L().add(glyphs.STRUCT["rule"] * w, "surface_2")


def _sparkline(ctx):
  """The 7-day spend; a flat dim line holds its place until there is any."""
  vals = ctx.usage()[-SPARK_DAYS:]
  if vals:
    return L().add(cells.spark(vals), "fg_dim")
  return L().add(glyphs.SPARK[0] * SPARK_DAYS, "surface_2")


# ---------- header ----------

def _limit_pills(ctx, no_reset):
  r = L()
  limits = _dict(ctx.facts.get("limits"))
  for key, icon in (("h5", "five_hour"), ("wk", "seven_day")):
    d = _dict(limits.get(key))
    pct = _num(d.get("pct"))
    if r.w:
      r.add(" ")
    if pct is None:
      r.add(" " + _gi(ctx, icon) + DASH + " ", "fg_mute", "surface_2", "b")
      continue
    pct = int(math.floor(pct + 0.5))
    reset = None if no_reset else _str(d.get("reset"))
    r.cat(_pill(_gi(ctx, icon) + "%d%%" % pct, cells.ramp(pct, "lim"), reset))
  return r


def _count_pill(ctx, st, n):
  if n:
    return _pill(_sglyph(ctx, st), _scol(st), str(n))
  return L().add(" " + _sglyph(ctx, st) + " ", "fg_faint", "surface_2", "b").add(" 0 ", "fg_faint", GREY)


def header(ctx, w, mode="popup"):
  """Compact: limits, 7-day sparkline, clock (the tmux pill carries the counts). Wide
  (H2): the SWD chip and one count pill per state lead, a dim 0 when empty; the limits
  follow; a second row when they do not fit."""
  clk = L().add(" " + ctx.clock() + " ", "fg_dim", GREY)
  spark = _sparkline(ctx)
  if compact(mode, w):
    l = _limit_pills(ctx, False)
    if l.w + clk.w + 1 > w:
      l = _limit_pills(ctx, True)
    r = L().cat(spark).add("  ").cat(clk)
    return [l.right(r if l.w + r.w + 1 <= w else clk, w)]
  l = L().add(" " + _gi(ctx, "swd") + "SWD ", ON_FILL, "fg", "b")
  counts = ctx.rollups["counts"]
  for st in COUNT_STATES:
    n = counts.get(st, 0) + (counts.get("spawned", 0) if st == "idle" else 0)
    l.add(" ").cat(_count_pill(ctx, st, n))
  heads = ctx.rollups["headless"]["total"]
  if ctx.nf and heads:
    l.add("  ").add(_gi(ctx, "headless") + str(heads), "fg_mute")
  r = _limit_pills(ctx, False).add("  ").cat(spark).add("  ").cat(clk)
  if l.w + r.w + 1 > w:
    return [l, L().right(r, w)]
  return [l.right(r, w)]


# ---------- needs-you strip ----------

def _why(rec):
  return _str(rec.get("why")) or _str(rec.get("kind"))


def _strip_row(ctx, w, a):
  where = a.wt or a.br
  extras = []
  if a.repo:
    extras.append("  " + a.repo + (" " + where if where else ""))
  why = _why(a.rec)
  if why:
    extras.append("   " + why)
  fg = _mix(ON_FILL, STRIP_BG, 0.6) if ctx.flash() else ON_FILL
  l = L(STRIP_BG).add(" " + _sglyph(ctx, "waiting") + " ", ON_FILL, None, "b").add(a.title, ON_FILL, None, "b")
  r = L().add(fmt_age(ctx.age(a.since)), fg, None, "b").add("  \u21b5 jump ", ON_FILL, None, "b")
  for x in extras:
    if l.w + cells.width(x) + r.w + 1 <= w:
      l.add(x, ON_FILL)
  l.cut(w - r.w - 1)
  return l.right(r, w)


def strip(ctx, w):
  """One strip per waiting agent (A2), then a pad row; nothing at all when none wait."""
  out = [_strip_row(ctx, w, a) for a in ctx.agents if a.st == "waiting"]
  if out:
    out.append(L())
  return out


# ---------- agent list ----------

def _portrait(ctx, a):
  fg = render_tmux.session_colour(a.id)
  if a.st in ("quiet", "idle", state.ASLEEP):
    fg = _mix(fg, GROUND, 0.45)
  return L().add(faces.of(a.rec, ctx.tier), fg, None, "b")


def _git_line(ctx, a):
  """Repo and branch, after what marks an agent that has no tab of its own: the background
  glyph, or a headless run's source."""
  l = L()
  if a.rec.get("bg"):
    l.add(_gi(ctx, "background"), "fg_mute")
  elif state._headless(a.rec) and _str(a.rec.get("source")):
    l.add(a.rec["source"] + " ", "fg_faint")
  if a.repo:
    l.add(a.repo + " ", "fg_mute")
  where = a.wt or a.br
  if where:
    l.add(_gi(ctx, "worktree" if a.wt else "branch"), "fg_mute").add(where, "fg_mute", None, "i")
  return l


def _flags(ctx, a):
  l = L()
  gap = lambda: "  " if l.w else ""
  if a.loop is True:  # the estimator's opinion, no repeat count
    l.add(glyphs.glyph("loop", ctx.tier), "rose", None, "b")
  elif a.loop:
    l.add(glyphs.tag("loop", a.loop, ctx.tier), "rose", None, "b")
  if a.drift:
    l.add((" " if l.w else "") + glyphs.glyph("drift", ctx.tier), "orange", None, "b")
  left = a.expires - ctx.now if a.expires else 0
  if a.cold and a.st in COLD_SHOWN:
    l.add(gap() + (glyphs.glyph("cold", ctx.tier) or "cold"), "cyan")
  elif ctx.nf and 0 < left <= COLD_WARN:
    l.add(gap() + glyphs.tag("cache", fmt_age(int(left)), ctx.tier), "cyan", None, "b")
  return l


def _count(ctx, a, slot):
  """Measured d/t, else the estimate while the run lasts (a finished run's guess says
  nothing the roadmap does not)."""
  if a.measured:
    d, t = a.measured
    txt, col, fl = "%d/%d" % (d, t), "ok" if a.st == "done" else "fg_dim", ""
  elif a.estimate is not None:
    txt, col, fl = "%d%%" % a.estimate, "fg_mute", "i"
  else:
    return L()
  l = L().add(_gi(ctx, "tasks"), "fg_faint").add(txt, col, None, fl)
  if l.w > slot:  # a long count loses its icon before it loses digits
    l = L().add(txt, col, None, fl)
  return l


def _timer(ctx, a):
  t = fmt_age(ctx.age(a.since))
  if a.st == "waiting":
    col = _mix("warn", GROUND, 0.5) if ctx.flash() else "warn"
    return L().add(_gi(ctx, "timer"), "warn").add(t, col, None, "b")
  return L().add(_gi(ctx, "timer"), "fg_faint").add(t, "fg_mute")


def _slots(ctx):
  return (6, 6) if ctx.nf else (5, 4)


def _meta(ctx, a):
  """Flags float left of the two fixed slots, so counts and timers line up down the list."""
  cw, tw = _slots(ctx)
  f, l = _flags(ctx, a), L()
  if f.w:
    l.cat(f).add("  ")
  return l.cat(_pad_left(_count(ctx, a, cw), cw)).add("  ").cat(_pad_left(_timer(ctx, a), tw))


def _finish(l):
  """One background per row: chips inside a selected row give up their fill."""
  if l.bg:
    l.r = [(t, fg, None, f) if bg and bg != l.bg else (t, fg, bg, f) for t, fg, bg, f in l.r]
  return l


def _title(a, room):
  """The full title, or the estimator's short one when the full one does not fit."""
  t = a.title
  if cells.width(t) > room and a.short_title and cells.width(a.short_title) < cells.width(t):
    t = a.short_title
  return t


def _item(ctx, a, w, sel):
  bg = GREY if sel else None
  left = L().add(glyphs.STRUCT["select"] if sel else " ", "fg" if sel else None)
  left.cat(_portrait(ctx, a)).add(" ").add(_sglyph(ctx, a.st), _scol(a.st), None, "b").add(" ")
  right = _meta(ctx, a)
  room = w - left.w - right.w - 2  # line 1 keeps clear of line 2's meta
  main = _clip(L().add(_title(a, room), "fg_mute" if a.rec.get("exited") else "fg", None, "b"), room)
  sub = _clip(_git_line(ctx, a), room)
  return [_finish(L(bg).cat(left).cat(main).to(w)),
          _finish(L(bg).sp(left.w).cat(sub).to(w - right.w).cat(right))]


class _Sub(object):
  """A subagent row read like an agent: title, state, progress, timer."""

  def __init__(self, rec):
    self.rec, self.st = rec, rec["state"]
    self.since = rec.get("state_since", rec.get("ts"))
    self.title = _str(rec.get("label")) or _str(rec.get("agent_type")) or "subagent"
    self.type = _str(rec.get("agent_type")) if _str(rec.get("label")) else None
    self.todos = _todos(rec.get("todos"))
    self.measured = render_tmux.measured(rec.get("progress")) or Agent._todo_count(self)
    self.estimate = None


def _kids(ctx, a, w):
  """One row per subagent: tree branch, state, title, then its count and timer in the
  parent's slots."""
  cw, tw = _slots(ctx)
  out = []
  for i, s in enumerate(a.subs):
    sub = _Sub(s)
    right = _pad_left(_count(ctx, sub, cw), cw).add("  ").cat(_pad_left(_timer(ctx, sub), tw))
    branch = glyphs.STRUCT["tree_last" if i == len(a.subs) - 1 else "tree_mid"]
    l = L().sp(SUB_INDENT).add(branch + " ", "surface_3")
    l.add(_sglyph(ctx, sub.st), _scol(sub.st), None, "b").add(" ")
    l.add(sub.title, "fg_dim" if sub.st not in REST else "fg_mute")
    if sub.type:
      l.add("  " + sub.type, "fg_faint", None, "i")
    _clip(l, w - right.w - 2)
    out.append(l.to(w - right.w).cat(right))
  return out


def _listing(ctx, agents, w, heading=()):
  """Rows for `agents` (R2 rows, sub-agents as a tree); the heading scrolls with the first."""
  out, starts, spans, sel = list(heading), [], [], (0, 0)
  for a in agents:
    lo = len(out)
    starts.append(lo if spans else 0)
    out.extend(_item(ctx, a, w, a.id == ctx.selected))
    out.extend(_kids(ctx, a, w))
    spans.append((a, lo, len(out)))
    if a.id == ctx.selected:
      sel = (starts[-1], len(out))
  return Listing(out, starts, sel[1], sel[0], spans)


def agent_list(ctx, w):
  """The agents with a tab or in the background, in urgency order."""
  return _listing(ctx, ctx.agents, w)


def _group(ctx, name, agents, w):
  """A group under its heading; empty when there is none."""
  if not agents:
    return _listing(ctx, (), w)
  head = L().add(" " + _gi(ctx, "chevron"), "fg_faint").add(name, "fg_dim", None, "b")
  return _listing(ctx, agents, w, [head])


def headless_list(ctx, w):
  return _group(ctx, "headless", ctx.headless, w)


def visible_list(ctx, w, avail):
  """(Listing of all groups, the row it is scrolled to). It scrolls by whole items, so that the
  selected agent is in view, from its first row when it does not fit."""
  r = agent_list(ctx, w)
  for h in (headless_list(ctx, w), _group(ctx, "exited", ctx.exited, w)):
    if not h.lines:
      continue
    gap = [L()] if r.lines else []
    n = len(r.lines) + len(gap)
    sel = (h.sel_end + n, h.sel_start + n) if h.sel_end else (r.sel_end, r.sel_start)
    r = Listing(r.lines + gap + h.lines, r.starts + [s + n for s in h.starts], sel[0], sel[1],
                r.spans + [(a, lo + n, hi + n) for a, lo, hi in h.spans])
  if len(r.lines) <= avail:
    return r, 0
  return r, min(next((s for s in r.starts if s >= r.sel_end - avail), r.sel_start), r.sel_start)


# ---------- detail (D3 drill-in) ----------

def _doing(ctx, a):
  """The activity line: the running tool, what a waiting or failed agent says, quiet time,
  the subagents a resting parent waits on."""
  st = a.st
  if a.rec.get("exited"):
    return L().add("exited", "fg_mute", None, "i")
  if st == "running" and a.tool:
    t = a.tool + (" " + fmt_age(ctx.age(a.tool_since)) if a.tool_since is not None else "")
    return L().add(_gi(ctx, "tool"), "fg_mute").add(t, "fg_dim")
  if st == "waiting":
    return L().add(_gi(ctx, "question"), "warn").add(_why(a.rec) or "needs you", "warn")
  if st == "error":
    return L().add(_gi(ctx, "error"), "error").add(_why(a.rec) or "failed", "error")
  if st == "quiet":
    return L().add("no events for " + fmt_age(ctx.age(a.since)), "fg_mute", None, "i")
  if st == "done":
    return L().add("finished, unread", "ok")
  if st == state.DELEGATING:
    n = "%d subagent%s working" % (a.working, "" if a.working == 1 else "s")
    return L().add(_sglyph(ctx, st) + " ", _scol(st)).add(n, "fg_dim")
  if st == state.ASLEEP:
    return L().add(_sglyph(ctx, st) + " ", _scol(st)).add("cache cold", "fg_mute")
  return L()


def _steps(a):
  """[(label, kind)]: done, current, todo, skipped or followup. The agent's own task list
  wins over the estimator's milestones. One step is current, and only while the agent is
  active: the task in progress, else the first one not done. A finished run has no current
  step; what it left undone stays to do (or skipped, when the estimator says so)."""
  active = a.st not in REST
  if a.todos:
    cur = active and not any(s == "in_progress" for _, s in a.todos)
    out = []
    for label, s in a.todos:
      if s == "completed":
        out.append((label, "done"))
      elif active and (s == "in_progress" or cur):
        out.append((label, "current"))
        cur = False
      else:
        out.append((label, "todo"))
    return out
  if not a.steps:
    return None
  out, cur = [], active
  for label, s in a.steps:
    if s == "pending" and cur:
      out.append((label, "current"))
      cur = False
    else:
      out.append((label, "todo" if s == "pending" else s))
  return out


def _step_col(a, k):
  if k == "done":
    return "ok"
  if k == "current":
    return "warn" if a.st == "waiting" else "blue"
  if k == "followup":
    return "warn"
  return "fg_mute" if k == "skipped" else "fg_faint"


def _step_text(k):
  return {"done": ("fg_dim", ""), "current": ("fg", "b"), "skipped": ("fg_faint", "s"),
          "followup": ("fg_mute", "i")}.get(k, ("fg_faint", ""))


def _progress_pill(ctx, a):
  """The grey progress pill: tasks icon, estimate, measured count; a dim dash until
  anything is known."""
  est = a.estimate
  l = L().add(" " + _gi(ctx, "tasks"), "fg_dim", GREY)
  sp = lambda: "" if l.r[-1][0].endswith(" ") else " "
  if est is not None:
    l.add(sp() + "%d%%" % est, "fg_dim", GREY, "i")
  if a.measured:
    d, t = a.measured
    l.add(sp() + "%d/%d" % (d, t), "ok" if a.st == "done" else "fg", GREY, "b")
  if est is None and not a.measured:
    l.add(sp() + DASH, "fg_faint", GREY)
  return l.add(" ", None, GREY)


_WORD = re.compile(r"[a-z0-9]+")


def _redundant(nxt, label):
  """Whether the next action mostly restates the current step (most of its words)."""
  lw = set(_WORD.findall((label or "").lower()))
  nw = set(_WORD.findall((nxt or "").lower()))
  return bool(lw and nw) and len(lw & nw) >= 0.6 * len(lw)


def _next(a):
  """The next action unless it restates the current step."""
  cur = next((label for label, k in _steps(a) or () if k == "current"), None)
  return None if not a.next or _redundant(a.next, cur) else a.next


def _progress(ctx, a, w):
  """The progress pill and the next action (the wide layout's first detail row)."""
  l = _progress_pill(ctx, a)
  nxt, text = _gi(ctx, "next"), _next(a)
  room = w - l.w - 1 - cells.width(nxt)
  if text and room >= NEXT_MIN:
    l.add(" ").add(nxt, "fg_mute").add(cells.fit(text, room).rstrip(), "fg_dim", None, "i")
  return l


def _rail(kind):
  return glyphs.STRUCT["rail_done" if kind in ("done", "current") else "rail_todo"]


def _step_row(ctx, a, label, kind, w):
  gl = glyphs.MILESTONE[ctx.tier]
  rc = _step_col(a, kind) if kind in ("done", "current") else "surface_2"
  tc, tf = _step_text(kind)
  return (L().add(" ").add(_rail(kind), rc).add(" ")
          .add(gl[kind] + " ", _step_col(a, kind), None, "b")
          .add(cells.fit(label, w - 6).rstrip(), tc, None, tf))


def _roadmap(ctx, a, w, fold, window=None, compact=False):
  """J1 rail: done steps gain a colour and a check, to-do steps stay muted, skipped ones
  are struck, then up to MAX_FOLLOWUPS suggested follow-ups, marked by their icon. Short of
  rows, `fold` leading done steps collapse into one row, and with `window` set only the
  current step and the `window` after it show, the rest as a `+N more` row. compact (the
  drill-in, whose heading carries the pill): the activity sits at the right of the current
  step when it fits, and the next action follows it unless it restates the step."""
  gl = glyphs.MILESTONE[ctx.tier]
  act = _doing(ctx, a)
  steps = _steps(a)
  nxt = _next(a) if compact else None
  nrow = lambda: L().add("   ").add(_gi(ctx, "next"), "fg_mute").add(
    cells.fit(nxt, w - 4 - cells.width(_gi(ctx, "next"))).rstrip(), "fg_dim", None, "i")
  out = []
  if steps is None:
    if a.measured:
      d, t = a.measured
      if d:
        out.append(L().add(" ").add(glyphs.STRUCT["rail_done"], "ok").add(" ")
                   .add(gl["done"] + " ", "ok", None, "b").add("%d done" % d, "fg_dim"))
      if t > d:
        out.append(L().add(" ").add(glyphs.STRUCT["rail_todo"], "surface_2").add(" ")
                   .add(gl["todo"] + " ", "fg_faint", None, "b").add("%d to do" % (t - d), "fg_faint"))
    elif not act.w:
      out.append(L().add(" ").add(glyphs.STRUCT["rail_todo"], "surface_2").add("   ").add(DASH, "fg_faint"))
    if act.w:
      out.append(L().add("   ").cat(act))
    if nxt:
      out.append(nrow())
    return out
  plan = [x for x in steps if x[1] != "followup"]
  ideas = [x for x in steps if x[1] == "followup"][:MAX_FOLLOWUPS]
  hidden = 0
  if window is not None:
    # everything before the current step is one row, the rest past the window one more
    at = next((i for i, (_, k) in enumerate(plan) if k == "current"), None)
    if at is None:
      at = next((i for i, (_, k) in enumerate(plan) if k != "done"), len(plan))
    fold = at
    rest = plan[at:at + 1 + window]
    hidden = len(plan) - at - len(rest) + len(ideas)
    ideas = []
  else:
    lead = next((i for i, (_, k) in enumerate(plan) if k != "done"), len(plan))
    fold = min(fold, lead)
    fold = fold if fold > 1 else 0  # one step folded into one row saves nothing
    rest = plan[fold:]
  if fold:
    before = plan[:fold]
    n = sum(1 for _, k in before if k == "done")
    row = L().add(" ").add(glyphs.STRUCT["rail_done"], "ok").add(" ")
    row.add(gl["done"] + " ", "ok", None, "b").add("%d done" % n, "fg_dim")
    if n < len(before):
      row.add(", %d skipped" % (len(before) - n), "fg_faint")
    room = w - row.w - 2
    first, last = before[0][0], before[-1][0]
    if len(before) > 1 and cells.width(first) + cells.width(last) + 3 <= room:
      names = first + " " + cells.ELLIPSIS + " " + last
    elif len(before) > 1:  # too long for both: the latest one
      names = cells.ELLIPSIS + " " + last
    else:
      names = first
    if room > 4:
      row.add("  " + cells.fit(names, room).rstrip(), "fg_faint", None, "i")
    out.append(row)
  has_cur = False
  for label, kind in rest:
    row = _step_row(ctx, a, label, kind, w)
    beside = compact and kind == "current" and act.w and row.w + 2 + act.w <= w
    out.append(row.right(act, w) if beside else row)
    if kind == "current":
      has_cur = True
      if act.w and not beside:
        out.append(L().add(" ").add(glyphs.STRUCT["rail_done"], _step_col(a, kind)).add("   ").cat(act))
      if nxt:
        out.append(nrow())
  if hidden > 0:
    out.append(L().add(" ").add(glyphs.STRUCT["rail_todo"], "surface_2").add("   ")
               .add("+%d more" % hidden, "fg_faint", None, "i"))
  if not has_cur and act.w:
    out.append(L().add("   ").cat(act))
  if not has_cur and nxt:
    out.append(nrow())
  for label, kind in ideas:
    out.append(L().add("   ").add(gl["followup"] + " ", "warn", None, "b")
               .add(cells.fit(label, w - 6).rstrip(), "fg_mute", None, "i"))
  return out


def _wrap(text, n, rows=2):
  """Word-wrap into at most `rows` lines of n cells, the last ending in an ellipsis when
  text is left over."""
  if n < 1:
    return []
  words, out = text.split(), []
  while words and len(out) < rows:
    line = ""
    while words:
      cand = line + " " + words[0] if line else words[0]
      if cells.width(cand) <= n:
        line, words = cand, words[1:]
      elif line:
        break
      else:  # one word wider than the row
        head = cells._take(words[0], n)[0] or words[0][0]
        line, words = head, [words[0][len(head):]] + words[1:]
    out.append(line)
  if words and out:
    out[-1] = cells.fit(out[-1] + " " + " ".join(words), n).rstrip()
  return out


def _alerts(ctx, a, w):
  """Loop and drift lines, each wrapped to two rows under its glyph: drift is the line the
  user most needs to read in full."""
  flags = []
  if a.loop:
    flags.append(("loop", "rose",
                  a.loop_text or ("looping" if a.loop is True else "looping, %d repeats" % a.loop)))
  if a.drift:
    flags.append(("drift", "orange", a.drift_text or "drifting from the goal"))
  out = []
  for key, col, text in flags:
    g = _gi(ctx, key)
    for i, part in enumerate(_wrap(text, w - cells.width(g))):
      head = L().add(g, col, None, "b") if i == 0 else L().sp(cells.width(g))
      out.append(head.add(part, col))
  return out


def _grid(w, *cols):
  """Cells starting at fixed columns (LABEL_COLS, then the rest), so values line up."""
  l, x = L(), 0
  for i, c in enumerate(cols):
    cw = LABEL_COLS[i] if i < len(LABEL_COLS) else w
    if c is not None:
      l.to(x).cat(c.cut(cw - 1))
    x += cw if i < len(LABEL_COLS) else 0
  return l.cut(w)


def _hit_col(p):
  return "teal" if p >= 90 else "green" if p >= 75 else "yellow" if p >= 50 else "orange"


def _facts(ctx, a, w):
  """F1: a muted label on the left, two value columns; only the icons carry colour (the
  statusline's), values stay plain text. Every row always shows, a dim dash for a row
  with nothing known yet."""
  left = a.expires - ctx.now if a.expires else 0
  seg = lambda ic, col, v, vc="fg": L().add(ic, col, None, "b").add(v, vc)
  lab = lambda t: L().add(" " + t, "fg_faint")
  model = seg(_gi(ctx, "model"), "purple", a.model) if a.model else None
  effort = seg(_gi(ctx, "estimator"), EFFORT.get(a.effort, "red"), a.effort) if a.effort else None
  context = seg(_gi(ctx, "context"), cells.ramp(a.context, "ctx"), "%d%%" % a.context) \
    if a.context is not None else None
  mcp = seg(_gi(ctx, "mcp"), "red" if a.mcp else "fg_faint", str(a.mcp),
            "fg" if a.mcp else "fg_faint") if a.mcp is not None else None
  hit = None
  if a.hit is not None:
    warm = left > 0
    hit = seg(_gi(ctx, "cache" if warm else "cold") if ctx.nf else "", _hit_col(a.hit) if warm else "fg",
              "%d%%" % a.hit)
  if left > 0:
    short = left <= COLD_WARN
    time_left = L().add(fmt_age(int(left)), "cyan" if short else "fg", None, "b" if short else "")
  else:
    time_left = None if ctx.nf or a.hit is None else L().add("cold", "fg")
  up = seg(_gi(ctx, "up"), "orange", a.tin) if a.tin else None
  down = seg(_gi(ctx, "down"), "orange", a.tout) if a.tout else None
  jira = _link(ctx, "jira", a.jira, a.jira_url) if a.jira else None
  if jira and len(a.jira_keys) > 1:
    jira.add(" +%d" % (len(a.jira_keys) - 1), "fg_mute")
  pr = _link(ctx, "pr", "#%d" % a.pr, a.pr_url) if a.pr else None
  rows = []
  for label, c1, c2 in (("model", model, effort), ("context", context, mcp), ("cache", hit, time_left),
                        ("tokens", up, down), ("links", jira, pr)):
    if c1 is None and c2 is None:
      c1 = L().add(DASH, "fg_faint")
    rows.append(_grid(w, lab(label), c1, c2))
  return rows


def _facts_compact(ctx, a, w):
  """The drill-in's facts: two rows of icons and values in four columns, like the
  statusline (model, effort, context, MCP; cache, time left, tokens up, down). The plain
  tier, which has no icons, names the bare numbers. A dim dash for a row with nothing."""
  left = a.expires - ctx.now if a.expires else 0
  ic = lambda key, plain="": _gi(ctx, key) if ctx.nf else plain
  seg = lambda key, col, v, plain="", vc="fg": L().add(ic(key, plain), col, None, "b").add(v, vc)
  model = seg("model", "purple", a.model) if a.model else None
  effort = seg("estimator", EFFORT.get(a.effort, "red"), a.effort) if a.effort else None
  context = seg("context", cells.ramp(a.context, "ctx"), "%d%%" % a.context, "ctx ") \
    if a.context is not None else None
  mcp = seg("mcp", "red" if a.mcp else "fg_faint", str(a.mcp), "mcp ",
            "fg" if a.mcp else "fg_faint") if a.mcp is not None else None
  hit = None
  if a.hit is not None:
    warm = left > 0
    hit = seg("cache" if warm else "cold", _hit_col(a.hit) if warm else "fg", "%d%%" % a.hit, "cache ")
  if left > 0:
    short = left <= COLD_WARN
    time_left = L().add(fmt_age(int(left)), "cyan" if short else "fg", None, "b" if short else "")
  else:
    time_left = None if ctx.nf or a.hit is None else L().add("cold", "fg")
  up = seg("up", "orange", a.tin, glyphs.glyph_sp("up", ctx.tier)) if a.tin else None
  down = seg("down", "orange", a.tout, glyphs.glyph_sp("down", ctx.tier)) if a.tout else None
  rows = []
  for cols in ((model, effort, context, mcp), (hit, time_left, up, down)):
    l = L()
    if not any(cols):
      rows.append(l.add(" " + DASH, "fg_faint"))
      continue
    for x, c in zip(FACT_X, cols):
      if c is not None:
        l.to(x).cat(c)
    rows.append(l.cut(w))
  return rows


def _link(ctx, icon, text, url):
  """Icon and text of a Jira key or PR, underlined where a click opens it."""
  return L().add(_gi(ctx, icon), "info", None, "b", url).add(text, "fg", None, "u" if url else "", url)


def _links(ctx, a):
  """Jira key (+N more) and PR number, for the drill-in heading's git row."""
  l = L()
  if a.jira:
    l.cat(_link(ctx, "jira", a.jira, a.jira_url))
    if len(a.jira_keys) > 1:
      l.add(" +%d" % (len(a.jira_keys) - 1), "fg_mute")
  if a.pr:
    if l.w:
      l.add(" \u00b7 ", "fg_faint")
    l.cat(_link(ctx, "pr", "#%d" % a.pr, a.pr_url))
  return l


def _detail_rows(ctx, a, w, fold, window=None, compact=False):
  iw = w - 1
  top = [] if compact else [_progress(ctx, a, iw)]
  body = top + _roadmap(ctx, a, iw, fold, window, compact) + _alerts(ctx, a, iw)
  out = [L().add(" ")] + [L().add(" ").cat(l.cut(iw)) for l in body] + [L().add(" ")]
  facts = _facts_compact(ctx, a, iw) if compact else _facts(ctx, a, iw)
  return out + [L().add(" ").cat(l.cut(iw)) for l in facts]


def _blank(l):
  return not any(r[0].strip() for r in l.r)


def _drop_pads(d, h):
  i = len(d) - 1
  while i > 0 and len(d) > h:
    if _blank(d[i]):
      del d[i]
    i -= 1
  return d


def detail(ctx, agent_id, w, h, compact=False):
  """At most h rows of the agent's detail: progress pill and next action, the roadmap rail,
  loop and drift lines, then the facts. compact is the drill-in under panel_head: the pill
  is in the heading and the facts take two rows. Short of rows, leading done steps fold
  into one row first, then pad rows go, then the roadmap narrows to the current step and
  the AHEAD after it (then fewer), then the end is cut. [] for an unknown agent."""
  a = ctx.agent(agent_id)
  if a is None or h <= 0 or w < 1:
    return []
  d = _detail_rows(ctx, a, w, 0, None, compact)
  if len(d) > h:
    d = _detail_rows(ctx, a, w, len(d) - h + 1, None, compact)
  d = _drop_pads(d, h)
  for window in range(AHEAD, -1, -1):
    if len(d) <= h:
      break
    d = _drop_pads(_detail_rows(ctx, a, w, 10 ** 6, window, compact), h)
  d = d[:h]
  if compact and len(d) < h:  # the facts sit at the bottom, in the same place every time
    d = d[:-FACT_ROWS] + [L() for _ in range(h - len(d))] + d[-FACT_ROWS:]
  return d


def panel_head(ctx, agent_id, back=False, w=None):
  """The drill-in's heading: face and title (the session timer at the right), then repo
  and git. back adds the left marker that closes it."""
  a = ctx.agent(agent_id)
  if a is None:
    return []
  top = L().add(" ").cat(_portrait(ctx, a)).add(" ")
  sub = L().add("   ").cat(_git_line(ctx, a))
  if back:
    top = L().add(" ‹", "fg_mute").cat(top)
    sub = L().add(" ").cat(sub)
  links = _links(ctx, a)
  if links.w:
    sub.add(" \u00b7 " if sub.w > 4 else "", "fg_faint").cat(links)
  if w is None:
    return [top.add(a.title, "fg", None, "b"), sub]
  tm = L().cat(_progress_pill(ctx, a)).add(" ").cat(_timer(ctx, a))
  room = w - top.w - tm.w - 2
  top.cat(_clip(L().add(_title(a, room), "fg", None, "b"), room))
  return [top.right(tm, w).cut(w), sub.cut(w)]


def head_jump_x(back=True):
  """Cells of the heading's title row whose tap jumps (the marker and the face)."""
  return 5 if back else 3


# ---------- footer ----------

def _total_pill(ctx):
  """Today's agent spend: Σ 5.92 $/d."""
  usage = ctx.usage()
  l = L().add(" " + glyphs.glyph("sum", ctx.tier) + " ", "fg_mute", GREY)
  if usage:
    num, unit = money(usage[-1], "d")
    return l.add(num, "fg", GREY, "b").add(unit + " ", "fg_mute", GREY)
  return l.add(DASH, "fg_faint", GREY).add(" $/d ", "fg_faint", GREY)


def _pair(today, cap):
  """Today's estimator spend against its cap, in cents while both are small."""
  if today < 0.01 and cap < 1:
    return "%s/%s" % (_cents(today), _cents(cap)), "¢/d"
  return "%.2f/%.2f" % (today, cap), " $/d"


def _est_pill(ctx, wide):
  """The estimator: its icon (the word on the plain tier; spelt out wide), today against
  the cap (wide only), the month's spend. Off is dim and struck through, paused is red."""
  est = _dict(ctx.facts.get("estimator"))
  toggles = _dict(ctx.facts.get("toggles"))
  on = toggles.get("est", bool(est.get("on", True)))
  paused = on and bool(est.get("paused") or est.get("unreadable"))
  icol = "ok" if on and not paused else ("error" if paused else "fg_faint")
  tcol, vcol, fl = ("fg_dim", "fg", "") if on else ("fg_faint", "fg_faint", "s")
  l = L().add(" ", None, GREY)
  if ctx.nf:
    l.add(_gi(ctx, "estimator"), icol, GREY, "b")
    if wide:
      l.add("estimator", tcol, GREY, fl).add(" ", None, GREY)
  else:
    l.add("estimator" if wide else "est", icol, GREY, "b" + fl).add(" ", None, GREY)
  today, cap = (_num(est.get(k)) for k in ("today", "cap"))
  if wide and today is not None and cap is not None:
    num, unit = _pair(today, cap)
    l.add(num, vcol, GREY, fl).add(unit + " ", "fg_mute", GREY, fl)
  if paused:
    l.add("paused ", "error", GREY, "b")
  month = _num(est.get("month"))
  if month is None:
    l.add(DASH, "fg_faint", GREY).add(" $/m", "fg_faint", GREY)
  else:
    num, unit = money(month, "m")
    l.add(num, vcol, GREY, fl).add(unit, "fg_mute", GREY, fl)
  return l.add(" ", None, GREY)


def _bell_pill(ctx):
  on = _dict(ctx.facts.get("toggles")).get("bell", True)
  l = L().add(" ", None, GREY)
  if ctx.nf:
    l.add(_gi(ctx, "bell"), "warn" if on else "fg_faint", GREY, "b")
    l.add("bell", "fg_dim" if on else "fg_faint", GREY, "" if on else "s")
  else:
    l.add("bell", "warn" if on else "fg_faint", GREY, "b" if on else "bs")
  return l.add(" ", None, GREY)


def footer_spans(ctx, w, mode="popup"):
  """(footer Line, [(x0, x1, key)] of the est and bell pills). Every pill keeps its place:
  the day's total, the estimator, the bell, and (wide) faces; a group that does not fit
  drops from the end. A note takes the place of them all."""
  if ctx.note:
    return L().add(" " + cells.fit(ctx.note, w - 2).rstrip(), "fg_dim"), []
  wide = not compact(mode, w)
  pills = [("est", _est_pill(ctx, wide)), ("bell", _bell_pill(ctx))]
  groups = [[(None, _total_pill(ctx))], pills]
  if wide:
    groups.append([(None, L().add(" " + _gi(ctx, "faces") + "faces ", "fg_dim", GREY))])
  l, spans = L(), []
  for g in groups:
    gw = sum(p.w for _, p in g) + len(g) - 1
    if l.w + (3 if l.w else 0) + gw > w:
      continue
    if l.w:
      l.add(" " + glyphs.STRUCT["vbar"] + " ", "surface_2")
    for i, (key, p) in enumerate(g):
      if i:
        l.add(" ")
      if key:
        spans.append((l.w, l.w + p.w, key))
      l.cat(p)
  return l, spans


def footer(ctx, w, mode="popup"):
  return footer_spans(ctx, w, mode)[0]


# ---------- popup ----------

def _list_rows(ctx, w, avail):
  """The list in at most `avail` rows."""
  r, cut = visible_list(ctx, w, avail)
  lines = r.lines[cut:] or [L().add(" no agents", "fg_faint", None, "i")]
  return lines[:max(0, avail)]


def _fill(rows, n):
  rows = rows[:max(0, n)]
  return rows + [L() for _ in range(n - len(rows))]


def popup_body(ctx, w, h):
  """The popup's inside, exactly h Lines: header, rule, strips, then the list (scrolled so
  the selected agent stays in view) or, when ctx.open, the selected agent's detail; a rule
  and the footer."""
  top = header(ctx, w) + [_rule(w)] + strip(ctx, w)
  avail = h - len(top) - 2
  sel = ctx.agent(ctx.selected) if ctx.open else None
  if sel is not None:
    hd = panel_head(ctx, sel.id, back=True, w=w)
    body = hd + detail(ctx, sel.id, w, avail - len(hd), compact=True)
  else:
    body = _list_rows(ctx, w, avail)
  return (top + _fill(body, avail) + [_rule(w), footer(ctx, w)])[:h]


def _box(ctx, w, h):
  inner = popup_body(ctx, w - 2, h - 2)
  top = L().add("\u256d\u2500", BORDER).add(TITLE, "fg", None, "b")
  top.add("\u2500" * (w - top.w - 1), BORDER).add("\u256e", BORDER)
  out = [top]
  for l in inner:
    l.cut(w - 2).to(w - 2)
    out.append(L().add(glyphs.STRUCT["vbar"], BORDER).cat(l).add(glyphs.STRUCT["vbar"], BORDER))
  out.append(L().add("\u2570" + "\u2500" * (w - 2) + "\u256f", BORDER))
  return out


def popup(ctx, w, h, boxed=True):
  """The popup as a w x h Grid; boxed draws the accent rounded frame and title round the
  w-2 x h-2 inside (what tmux draws in production), unboxed is the inside alone."""
  return Grid.from_lines(_box(ctx, w, h) if boxed else popup_body(ctx, w, h), w, h)


# ---------- CLI: swd in a terminal ----------

def cli_body(ctx, w, h):
  """The B layout as exactly h Lines of at most w cells: the full header (H2), strips, the
  list (LIST_W columns) beside the selected agent's detail, a rule and the full footer. The
  list scrolls so the footer always shows. Under WIDE_CLI columns this is the compact
  layout, `popup_body`."""
  if compact("cli", w):
    return [l.cut(w) for l in popup_body(ctx, w, h)]
  top = header(ctx, w, "cli") + [_rule(w)] + strip(ctx, w)
  n = h - len(top) - 2
  sel = ctx.agent(ctx.selected)
  rw = w - LIST_W - 1
  left = _list_rows(ctx, LIST_W, n)
  right = detail(ctx, sel.id, rw, n) if sel else []
  body = []
  for i in range(max(0, n)):
    l = (left[i] if i < len(left) else L()).cut(LIST_W).to(LIST_W)
    body.append(L().cat(l).add(glyphs.STRUCT["vbar"], "surface_2").cat(right[i].cut(rw) if i < len(right) else L()))
  lines = top + _fill(body, n) + [_rule(w), footer(ctx, w, "cli")]
  return [l.cut(w) for l in _fill(lines, h)]


def cli(ctx, w, h):
  """The CLI view as a w x h Grid."""
  return Grid.from_lines(cli_body(ctx, w, h), w, h)
