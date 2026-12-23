"""Reset, stop and remove: what the dashboard's `r`, `s` and `x` keys do.

`act` takes the actions that `app.reduce` returns: the three keys ask or explain, and the ones
with a `!` are what a yes does. What a harness can do is asked through harness.py. Slow calls run
in a thread, a stop in a process that outlives the dashboard (stopper.py), and `poll`, called by the
dashboard's loop, picks up what they found.
"""
import threading
import time

from swarmdeck import emit, gitinfo, harness, reap, shown, state, stopper
from swarmdeck.ui import cells
from swarmdeck.ui.confirm import Confirm

LIST_S = 300   # seconds between two looks at the harnesses' own lists
AGAIN_S = 5    # a session that has just gone may take this long to be listed as exited
NAME_W = 28

REASONS = (("sub_done", "finished subagent"), ("superseded", "agent replaced in its pane"),
           ("dead_pid", "ended agent"), ("pane_gone", "agent whose pane has closed"),
           ("no_proof", "agent without a process"), ("no_session", "stray record"),
           ("parent_gone", "subagent of one that goes"))
_PLURAL = {"agent replaced in its pane": "agents replaced in their pane",
           "agent whose pane has closed": "agents whose pane has closed",
           "agent without a process": "agents without a process",
           "subagent of one that goes": "subagents of those"}


def _count(n, noun):
  return "%d %s" % (n, noun if n == 1 else _PLURAL.get(noun, noun + "s"))


class Later(object):
  """A slow call in a thread of its own. `value` counts once `done`; None when it raised."""

  def __init__(self, fn):
    self.value, self.done = None, False
    threading.Thread(target=self._run, args=(fn,), daemon=True).start()

  def _run(self, fn):
    try:
      self.value = fn()
    except Exception:
      pass
    self.done = True


def _title(rec):
  title = rec.get("label") or rec.get("title") or rec.get("repo") or rec["id"]
  return cells.fit(title, NAME_W).rstrip()


def _exited():
  """Runs in a thread: the exited sessions, and what their folders say. There may be hundreds."""
  rows = harness.exited()
  return rows, {r["id"]: gitinfo.on_disk(r["cwd"]) for r in rows}


class Lifecycle(object):
  def __init__(self, dash):
    self.dash = dash
    self.rows = []       # exited sessions as harness.exited lists them
    self.git = {}        # {id: the git facts of an exited session's folder}
    self.listing = self.stopping = None
    self.bg = set()      # the background sessions shown at the last poll
    self.looks = [0.0]   # when to ask the harnesses next (time.monotonic)

  def act(self, action):
    verb, arg = action[0], action[1] if len(action) > 1 else None
    getattr(self, {"reset": "ask_reset", "stop": "ask_stop", "hide": "hide",
                   "reset!": "reset", "stop!": "stop"}[verb])(*(() if arg is None else (arg,)))

  def _ask(self, *args):
    self.dash.state = self.dash.state._replace(confirm=Confirm(*args))

  # ---------- reset ----------

  def ask_reset(self):
    f = reap.facts()
    here = {r["id"] for r in self.dash.records}
    plan = {i: why for i, why in state.plan_reset(f.records, f.alive, f.panes, f.old).items() if i in here}
    blind = emit._in_tmux() and f.panes is None
    if not plan:
      self.dash.note = "tmux did not answer, nothing to reset" if blind else "nothing to reset"
      return
    why = list(plan.values())
    notes = [_count(why.count(k), noun) for k, noun in REASONS if k in why]
    if blind:
      notes.append("panes not checked: tmux did not answer")
    notes.append("No agent is stopped.")
    self._ask("reset", "Clear %s?" % _count(len(plan), "stale row"), notes, ("reset!", (list(plan), f.records)))

  def reset(self, plan):
    n = reap.drop(*plan)
    emit.safe_publish()
    self.dash.refresh(force=True)
    self.dash.note = "cleared %s" % _count(n, "row")

  # ---------- stop ----------

  def ask_stop(self, agent_id):
    rec = self.dash.rec(agent_id)
    if rec is None:
      return
    h = harness.of(rec)
    if rec.get("exited"):
      self.dash.note = "it has already exited"
    elif not rec.get("bg") or not h.can_stop(rec):
      self.dash.note = "only a background session can be stopped"
    elif self.stopping:
      self.dash.note = "still stopping another one"
    else:
      notes = ["It is still working."] if rec["state"] in ("running", "waiting", "quiet") else []
      busy = [state.working(top, subs) for top, subs in state._families(self.dash.records) if top["id"] == rec["id"]]
      if busy and busy[0]:
        n = len(busy[0])
        notes.append("%s still working and will be stopped too." % ("1 subagent is" if n == 1 else "%d subagents are" % n))
      self._ask("stop", "Stop %s?" % _title(rec), notes + ([h.stop_note] if h.stop_note else []), ("stop!", rec))

  def stop(self, rec):
    try:
      p = stopper.start(rec)
    except OSError:
      self.dash.note = "could not stop it"
      return
    self.dash.note = "stopping %s" % _title(rec)
    self.stopping = Later(lambda: (rec, stopper.result(p)))

  def _stopped(self, result):
    if result is None:
      self.dash.note = "could not stop it"
      return
    rec, (ok, why, over) = result
    if not ok:
      self.dash.note = "not stopped: %s" % why
      return
    self.dash.note = ("stopped %s" if over else "%s is still shutting down") % _title(rec)
    self.dash.refresh(force=True)

  # ---------- remove ----------

  def hide(self, agent_id):
    rec = self.dash.rec(agent_id)
    if rec is None:
      return
    if not rec.get("bg"):
      self.dash.note = "only a background session can be removed"
      return
    try:
      shown.hide(rec)
    except OSError:
      self.dash.note = "could not save that"
      return
    emit.safe_publish()
    self.dash.refresh(force=True)
    self.dash.note = "removed %s until it is active again" % _title(rec)

  # ---------- what the threads found ----------

  def exited(self, records):
    """The rows for sessions that only their harness still lists. records: every live one stored."""
    known = {shown._key(r) for r in records if r.get("bg")} | set(shown._marks())
    ids = {r["id"] for r in records}
    return [r for r in self.rows if r["id"] not in ids and shown._key(r) not in known]

  def poll(self):
    """Start and collect the slow calls. True when there is something new to show."""
    new = False
    if self.stopping and self.stopping.done:
      done, self.stopping = self.stopping.value, None
      self._stopped(done)
      new = True
    if self.listing and self.listing.done:
      found, self.listing = self.listing.value, None
      if found is not None and found != (self.rows, self.git):
        self.rows, self.git = found
        self.dash.refresh(force=True)
        new = True
    now, bg = time.monotonic(), {r["id"] for r in self.dash.records if r.get("bg")}
    if self.bg - bg:
      self.looks = [now, now + AGAIN_S]
    self.bg = bg
    if not self.listing and now >= self.looks[0]:
      self.looks = self.looks[1:] or [now + LIST_S]
      self.listing = Later(_exited)
    return new
