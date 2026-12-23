"""Which records are over: the facts `swd tick` and the dashboard's reset judge them by."""
from collections import namedtuple

from . import emit, harness, state, store

# records: the live ones of this tmux server (all of them when it cannot be asked); alive: pids not
# known to be dead; panes: tmuxio.live_panes, None when unknown; old: ids whose pane is not theirs
# any more; table: tmuxio.pane_table; looks: harness.looks
Facts = namedtuple("Facts", "records alive panes old table looks")


def _is_pid(v):
  return isinstance(v, int) and not isinstance(v, bool) and v > 0


def facts():
  from .cli import _pid_alive
  records = emit.live(store.load_all())
  alive = set()
  for r in records:
    pid = r.get("pid")
    # A malformed or unprobeable pid is unknown, not dead
    if pid and (not _is_pid(pid) or _pid_alive(pid) is not False):
      alive.add(pid)
  panes = table = None
  old, looks = set(), []
  if emit._in_tmux():
    from . import tmuxio
    # None (tmux unreadable) is unknown, never a reason to reap
    panes = tmuxio.live_panes()
    if panes is not None:
      # panes are this server's: another server's agents are neither judged by them nor reaped
      records = tmuxio.local_records(records)
      here = tmuxio.server_pid()
      if here:
        # same socket, earlier server: its pane ids are being reused by this one
        old = {r["id"] for r in records if state.coerce_pid(r.get("tmux_pid")) not in (None, here)}
      table = tmuxio.pane_table()
      if table:
        looks = harness.looks(records)
        for h, mine, procs in looks:
          old |= h.left(mine, table, procs)
  return Facts(records, alive, panes, old, table, looks)


def drop(ids, records):
  """Delete the records in `ids` that are still as they were in `records`: a newer event means
  the agent is alive. How many went."""
  seen = {r["id"]: r for r in records}
  gone = []
  for i in ids:
    def fn(cur):
      if cur is not None and cur == seen[i]:
        gone.append(i)
        return None
      return cur
    store.update(i, fn)
  return len(gone)
