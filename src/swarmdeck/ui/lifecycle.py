"""Reset: what the dashboard's `r` key does.

`act` takes the actions that `app.reduce` returns: a key asks, and the action with a `!` is what a
yes does.
"""
from swarmdeck import emit, reap, state
from swarmdeck.ui.confirm import Confirm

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


class Lifecycle(object):
  def __init__(self, dash):
    self.dash = dash

  def act(self, action):
    verb, arg = action[0], action[1] if len(action) > 1 else None
    getattr(self, {"reset": "ask_reset", "reset!": "reset"}[verb])(*(() if arg is None else (arg,)))

  def _ask(self, *args):
    self.dash.state = self.dash.state._replace(confirm=Confirm(*args))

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
