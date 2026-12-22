"""The full-screen dashboard's tmux tab reads `swd`, whatever format names the window, and the
window's own settings come back on exit or, after a kill, at the next tick."""
import os
import signal
import sys
import time
import unittest

from swarmdeck import tabname
from swarmdeck.tests.tmuxharness import SWD, ServerBase, cleanup, tmux, wait_for

FMT = "automatic-rename-format"
# what tmux-onebar sets: the window's first pane, never `[tmux]`
ONEBAR = ("#{P:#{?#{==:#{pane_index},#{pane-base-index}},#{pane_current_command}"
          "#{?pane_dead,[dead],},}}")
# a label while a certain program runs in the window, else its first pane, as a tab-naming hook sets
LABEL = "#{?#{P:#{?#{==:#{pane_current_command},sleep},1,}},CL-demo," + ONEBAR + "}"


def tearDownModule():
  cleanup()


class TabNameTest(ServerBase):
  load = False

  def setUp(self):
    super().setUp()
    self.default = self.opt(FMT, "-gw")

  def window(self, *setup):
    """An automatic window with a shell, and its id."""
    win = tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-t", "t:", "/bin/sh")[1].strip()
    for args in setup:
      tmux("set", "-w", "-t", win, *args)
    self.assertEqual(self.get(win, "#{automatic-rename}"), "1")
    # until its prompt is there, the pane can still be tmux or the default shell on its way to /bin/sh
    self.assertTrue(wait_for(lambda: tmux("capture-pane", "-p", "-t", win)[1].strip(), 8))
    self.shell = self.get(win, "#{pane_current_command}")  # macOS says bash for /bin/sh
    return win

  def get(self, target, fmt):
    return tmux("display", "-p", "-t", target, fmt)[1].rstrip("\n")

  def own(self, win):
    """Every window option set on the window itself, minus tmux's own bookkeeping."""
    out = tmux("show", "-w", "-t", win)[1].splitlines()
    return sorted(x for x in out if not x.startswith("automatic-rename "))

  def dash(self, target):
    tmux("send-keys", "-t", target, "%s -S %s" % (sys.executable, SWD), "Enter")

  def named(self, win, name, msg=None):
    ok = wait_for(lambda: self.get(win, "#{window_name}") == name, 8)
    self.assertTrue(ok, "%s: tab is %r, not %r" % (msg, self.get(win, "#{window_name}"), name))

  def python(self, win):
    """What tmux calls the python in the pane."""
    return self.get(win, "#{pane_current_command}")

  def up(self, win):
    wait_for(lambda: "python" in self.python(win).lower(), 8)
    self.named(win, "swd")

  def test_the_tab_says_swd_and_comes_back(self):
    for quit_key in ("q", "C-c"):
      win = self.window()
      before = self.own(win)
      self.dash(win)
      self.up(win)
      tmux("send-keys", "-t", win, quit_key)
      self.assertTrue(wait_for(lambda: self.own(win) == before, 8), (quit_key, self.own(win)))
      tmux("send-keys", "-t", win, "", "Enter")
      self.named(win, self.shell, quit_key)
      self.assertEqual(self.get(win, "#{@swd_dash}"), "")

  def test_a_signal_puts_it_back_too(self):
    win = self.window()
    before = self.own(win)
    self.dash(win)
    self.up(win)
    os.kill(int(self.get(win, "#{@swd_dash_pid}")), signal.SIGTERM)
    self.assertTrue(wait_for(lambda: self.own(win) == before, 8), self.own(win))

  def test_under_onebar_and_a_tab_naming_tools_window_format(self):
    tmux("set", "-gw", FMT, ONEBAR)
    for setup in ((), ((FMT, LABEL),)):
      win = self.window(*setup)
      before = self.own(win)
      self.dash(win)
      self.up(win)
      # another pane does not take the name: it is the first pane's
      tmux("split-window", "-t", win, "while :; do echo x; read -t 1 y || sleep 1; done")
      time.sleep(1.2)
      self.assertIn(self.get(win, "#{window_name}"), ("CL-demo", "swd") if setup else ("swd",))
      tmux("kill-pane", "-t", win + ".1")
      tmux("send-keys", "-t", win + ".0", "q")
      self.assertTrue(wait_for(lambda: self.own(win) == before, 8), self.own(win))

  def test_a_second_pane_keeps_the_name_it_gives_the_window(self):
    tmux("set", "-gw", FMT, ONEBAR)
    win = self.window()
    pane = tmux("split-window", "-P", "-F", "#{pane_id}", "-t", win, "/bin/sh")[1].strip()
    self.dash(pane)
    self.assertTrue(wait_for(lambda: self.get(pane, "#{@swd_dash}"), 8))
    time.sleep(1.2)
    self.assertEqual(self.get(win, "#{window_name}"), self.shell)

  def test_a_name_set_by_hand_stays(self):
    win = self.window()
    tmux("rename-window", "-t", win, "mine")
    before = self.own(win)
    self.dash(win)
    wait_for(lambda: "python" in self.python(win).lower(), 8)
    time.sleep(1.2)
    self.assertEqual((self.get(win, "#{window_name}"), self.own(win)), ("mine", before))

  def test_killed_it_heals_at_once_and_the_tick_clears_up(self):
    win = self.window((FMT, LABEL))
    before = self.own(win)
    self.dash(win)
    self.up(win)
    os.kill(int(self.get(win, "#{@swd_dash_pid}")), signal.SIGKILL)
    wait_for(lambda: "python" not in self.python(win).lower(), 8)
    tmux("send-keys", "-t", win, "", "Enter")
    self.named(win, self.shell)
    self.assertNotEqual(self.own(win), before)
    self.sweep()
    self.assertEqual((self.own(win), self.get(win, "#{@swd_dash}")), (before, ""))

  def sweep(self):
    from unittest import mock
    from swarmdeck import tmuxio
    with mock.patch.dict(os.environ, {"SWD_TMUX_SOCKET": self.get("t:", "#{socket_path}")}):
      tabname.sweep(tmuxio.pane_table())

  def test_the_sweep_leaves_a_live_dashboard_alone(self):
    win = self.window()
    self.dash(win)
    self.up(win)
    self.sweep()
    time.sleep(1.2)
    self.assertEqual(self.get(win, "#{window_name}"), "swd")

  def test_a_format_changed_meanwhile_is_kept(self):
    win = self.window()
    self.dash(win)
    self.up(win)
    tmux("set", "-w", "-t", win, FMT, "other")
    tmux("send-keys", "-t", win, "q")
    self.assertTrue(wait_for(lambda: not self.get(win, "#{@swd_rename}"), 8))
    self.assertEqual(self.get(win, "#{%s}" % FMT), "other")

  def test_the_popup_leaves_the_window_alone(self):
    win = self.window()
    before = self.own(win)
    tmux("send-keys", "-t", win, "%s -S %s dash --popup" % (sys.executable, SWD), "Enter")
    wait_for(lambda: "python" in self.python(win).lower(), 8)
    time.sleep(1.2)
    self.assertEqual(self.own(win), before)
    self.assertEqual(self.get(win, "#{@swd_dash}"), "")


if __name__ == "__main__":
  unittest.main()
