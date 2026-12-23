"""Claude Code behind the interface of harness.py. How it is done is in bg_claude.py and
folders_claude.py."""
from . import bg_claude, folders_claude
from .harness import Harness


class Claude(Harness):
  source = "claude"
  stop_note = "The conversation is kept."

  def sessions(self):
    return bg_claude.sessions()

  def folders(self):
    return folders_claude.folders()

  def can_stop(self, rec):
    return bg_claude.can_stop(rec)

  def stop(self, rec):
    return bg_claude.stop(rec)

  def attach(self, rec, popup=False):
    return bg_claude.attach(rec, popup=popup)

  def processes(self):
    return bg_claude.processes()

  def left(self, records, panes, procs):
    return bg_claude.left(records, panes, procs)

  def settle(self, records, panes, procs, now=None):
    return bg_claude.settle(records, panes, procs, now)


ADAPTER = Claude()
