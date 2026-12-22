"""The full-screen dashboard's tmux tab reads `swd`; tmux would name it after `python`.

Only a window tmux names itself (`automatic-rename` on). Its format is wrapped, not replaced:
whatever the format in force gives (tmux's own, tmux-onebar's, a tab-naming tool's) stays, unless
that is the command of a pane where a dashboard runs. So the tab heals by itself when swd is
killed: the pane then runs its shell again. `named` puts everything back on exit, `sweep` (the
tick) what a killed one left.

  window  @swd_rename the wrapped format, @swd_rename_own set when it was the window's own
  pane    @swd_dash the command tmux sees for this dashboard, @swd_dash_pid its process
"""
import contextlib
import os

from . import tmuxio

OPT = "automatic-rename-format"
_INNER = "#{E:@swd_rename}"
FORMAT = ("#{?#{m:*|" + _INNER + "|*,#{P:#{?#{&&:#{@swd_dash},#{==:#{@swd_dash},#{pane_current_command}}},"
          "|#{@swd_dash}|,}}},swd," + _INNER + "}")
PANE_OPTS = ("@swd_dash", "@swd_dash_pid")
WIN_OPTS = ("@swd_rename", "@swd_rename_own")


def _read(target, *fmts):
  """The formats' values for a pane or window, or None."""
  p = tmuxio._tmux(["display-message", "-p", "-t", target, tmuxio.RS + tmuxio.US.join(fmts)])
  rows = tmuxio._records(p.stdout) if p is not None and p.returncode == 0 else []
  return rows[0] if rows and len(rows[0]) == len(fmts) else None


def _write(cmds):
  tmuxio._tmux(tmuxio._argv(cmds))


def _alive(pid):
  from .cli import _pid_alive
  return pid.isdigit() and _pid_alive(int(pid)) is not False


def _start(pane):
  """Name the pane's window; its id, or None when it is left alone."""
  got = _read(pane, "#{window_id}", "#{automatic-rename}", "#{pane_current_command}", "#{%s}" % OPT)
  if not got or got[1] != "1" or "python" not in got[2].lower():
    return None
  win, _, command, held = got
  cmds = [tmuxio._set("-p", pane, "@swd_dash", command),
          tmuxio._set("-p", pane, "@swd_dash_pid", os.getpid())]
  if held != FORMAT:
    own = tmuxio._tmux(["show-options", "-w", "-t", win, OPT])
    own = own is not None and own.stdout.strip()
    cmds += [tmuxio._set("-w", win, "@swd_rename", held),
             tmuxio._set("-w", win, "@swd_rename_own", 1) if own else tmuxio._unset("-w", win, "@swd_rename_own"),
             tmuxio._set("-w", win, OPT, FORMAT)]
  _write(cmds)
  return win


def _restore(win):
  got = _read(win, "#{%s}" % OPT, "#{@swd_rename}", "#{@swd_rename_own}")
  if not got:
    return
  cmds = [tmuxio._unset("-w", win, o) for o in WIN_OPTS]
  if got[0] == FORMAT:  # else someone changed it meanwhile: theirs stays
    cmds.insert(0, tmuxio._set("-w", win, OPT, got[1]) if got[2] else tmuxio._unset("-w", win, OPT))
  _write(cmds)


def sweep(panes, gone=None):
  """Put back every window whose dashboards have gone. `panes`: see tmuxio.pane_table; `gone`: a
  pane whose dashboard is about to exit."""
  wrapped, live = set(), set()
  for pane, (_, _, win, held, pid) in (panes or {}).items():
    if held:
      wrapped.add(win)
    if pid and pane != gone and _alive(pid):
      live.add(win)
    elif pid:
      _write([tmuxio._unset("-p", pane, o) for o in PANE_OPTS])
  for win in wrapped - live:
    _restore(win)


@contextlib.contextmanager
def named():
  """The tab of the pane swd runs in reads `swd` meanwhile. Never raises, silent outside tmux."""
  pane = os.environ.get("TMUX_PANE")
  try:
    win = _start(pane) if pane else None
  except Exception:
    win = None
  try:
    yield
  finally:
    if win:
      try:
        sweep(tmuxio.pane_table(), gone=pane)
      except Exception:
        pass
