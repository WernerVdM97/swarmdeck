"""What swd asks of the harness an agent runs in, beyond the events that harness sends.

The dashboard, the tick and the CLI know this module only. An adapter is a `Harness` that
overrides what its harness can do; the defaults stand for "it cannot". It lives in a module named
for the harness, as `ADAPTER`, and is listed in ADAPTERS under the `source` its records carry.
"""
import importlib
from collections import namedtuple

# source -> the module that holds its adapter (or the adapter itself)
ADAPTERS = {"claude": "harness_claude", "pi": "harness_pi"}

# A background session as its harness lists it, running or exited. id: the agent id its events
# carry; bg: the harness's own id for it, as on a record; since: when it last did something (epoch
# seconds); fields: more record fields that the adapter wants to see again
Session = namedtuple("Session", "id bg alive title cwd since fields")

# A folder the harness has run agents in. last: when (epoch seconds), agent: the id of the agent
# that ran there last, as its events carry it; None when it does not know
Folder = namedtuple("Folder", "path last agent")


class Harness(object):
  source = None
  stop_note = ""  # what becomes of a stopped session, for the question that comes first

  def sessions(self):
    """Its background sessions, or None when it cannot say. May take seconds."""
    return None

  def folders(self):
    """Folder tuples for where its agents have run, or None when it cannot say. Quick: the picker
    waits for it. From folder names and paths only, never from what was said."""
    return None

  def can_stop(self, rec):
    """Whether `stop` can work on this record. Quick: it runs on a key press."""
    return False

  def stop(self, rec):
    """Stop a background session the harness's own way: (went well, why not). May take seconds."""
    return False, "%s has no way to stop a session" % (rec.get("source") or "its harness")

  def attach(self, rec, popup=False):
    """Show a background session in a new tmux window. False when that is not possible."""
    return False

  def processes(self):
    """What `left` and `settle` need to know about the running processes; None when unknown."""
    return None

  def left(self, records, panes, procs):
    """Ids of agents that run on, but no longer in their pane. panes: tmuxio.pane_table."""
    return set()

  def settle(self, records, panes, procs, now=None):
    """Tie each background session to the pane that shows it, or untie it."""
    return False


_NONE = Harness()


def _adapter(source):
  found = ADAPTERS.get(source) if isinstance(source, str) else None
  if isinstance(found, str):
    found = importlib.import_module("swarmdeck." + found).ADAPTER
  return found or _NONE


def of(rec):
  """The adapter for a record's harness; one that can do nothing when there is none."""
  return _adapter(rec.get("source"))


def looks(records):
  """[(adapter, its records, their processes)] for one look at the running agents."""
  out = []
  for source in ADAPTERS:
    mine = [r for r in records if r.get("source") == source]
    if mine:
      a = _adapter(source)
      out.append((a, mine, a.processes()))
  return out


def exited():
  """The background sessions that have exited, as rows for the dashboard: record fields, with
  `exited` set. Asks every harness, so it may take seconds."""
  out = []
  for source in ADAPTERS:
    try:
      found = _adapter(source).sessions() or []
    except Exception:
      continue
    out += [dict(s.fields or {}, id=s.id, bg=s.bg, source=source, title=s.title, cwd=s.cwd, ts=s.since,
                 state="idle", state_since=s.since, exited=True) for s in found if not s.alive]
  return out


def folders():
  """Where the agents of every harness have run: [Folder], in no order. The same path may come
  from more than one."""
  out = []
  for source in ADAPTERS:
    try:
      out += _adapter(source).folders() or []
    except Exception:
      continue
  return out
