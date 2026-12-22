"""The tab strings swd publishes, picked by swarmdeck.tmux's @swd_win_pick on a private server.

Ported from the vault's TabTest. The server never is the default one (see tmuxharness).
"""
import os
import re
import unittest
from unittest import mock

from swarmdeck import tmuxio

from . import tmuxharness as h
from .tmuxharness import ServerBase, tmux


def tearDownModule():
  h.cleanup()


# what a tmux.conf puts in window-status-format to use the published strings
FORMAT = "#{?#{@swd_win_nf},#{E:@swd_win_pick},BASE-#I-#W}"


class TabTest(ServerBase):
  def setUp(self):
    super().setUp()
    for opt in ("window-status-format", "window-status-current-format"):
      tmux("set", "-g", opt, FORMAT)
    self.attach(100)
    tmux("select-window", "-t", "t:w0")
    tmux("set", "-w", "-t", "t:w1", "@swd_win_nf", "NF#{window_index}")
    tmux("set", "-w", "-t", "t:w1", "@swd_win_plain", "PL#{window_index}")

  def test_agent_tab_follows_client_width(self):
    for fmt in ("#{E:window-status-format}", "#{E:window-status-current-format}"):
      self.width(100)
      self.assertEqual(self.expand(fmt), "NF1")
      self.width(63)
      self.assertEqual(self.expand(fmt), "NF1")
      self.width(62)
      self.assertEqual(self.expand(fmt), "PL1")

  def test_window_without_agents_shows_the_base_tab(self):
    self.width(100)
    self.assertEqual(self.expand("#{E:window-status-format}", "w2"), "BASE-2-w2")
    self.width(62)
    self.assertEqual(self.expand("#{E:window-status-format}", "w2"), "BASE-2-w2")

  def test_unsetting_the_agent_falls_back_to_the_base(self):
    tmux("set", "-wu", "-t", "t:w1", "@swd_win_nf")
    self.assertEqual(self.expand("#{E:window-status-format}"), "BASE-1-w1")

  def publish(self, records, **env):
    with mock.patch.dict(os.environ, dict(SWD_TMUX_SOCKET=h.SOCK, TMUX_TMPDIR=h.tmpdir(),
                                          SWD_STATE_DIR=self.state, **env)):
      os.environ.pop("TMUX", None)
      return tmuxio.publish(records)

  def record(self, win, st="waiting", **kw):
    r = {"id": "a", "state": st, "ts": 1000.0, "state_since": 1000.0,
         "cwd": "/home/u/devtools", "repo": "devtools", "pane": self.pane(win),
         "window": tmux("display", "-p", "-t", self.pane(win), "#{window_id}")[1].strip()}
    r.update(kw)
    return r

  def test_published_strings_reach_the_tabs(self):
    tmux("set", "-wu", "-t", "t:w1", "@swd_win_nf")
    tmux("set", "-wu", "-t", "t:w1", "@swd_win_plain")
    self.assertIsNotNone(self.publish([self.record("w1")]))
    self.width(100)
    wide = self.expand("#{E:window-status-format}")
    self.assertIn("\U000F0E47", wide)
    self.assertIn("w1", wide)
    self.width(62)
    narrow = self.expand("#{E:window-status-format}")
    self.assertNotIn("\U000F0E47", narrow)
    self.assertNotEqual(narrow, "BASE-1-w1")

  def test_the_estimate_reaches_the_screen_as_one_percent_sign(self):
    self.width(100)
    self.publish([self.record("w1", "running", estimate=30)])
    tmux("refresh-client", "-S", "-t", self.cname)
    self.assertTrue(h.wait_for(lambda: re.search(rb"30%(?!%)", bytes(self.client.buf))))
    for fmt in ("#{E:window-status-format}", "#{E:window-status-current-format}"):
      self.assertRegex(self.expand(fmt), r"30%#\[noitalics\]")
      # a muted copy-mode tab is the same text with its styles stripped
      self.assertRegex(self.expand(r"#{s/#\[[^]]*\]//:%s}" % fmt), r" 30% ?$")

  def test_a_finished_agents_tab_and_pane_drop_the_estimate(self):
    self.width(100)
    for st, shown in (("running", True), ("done", False), ("idle", False)):
      self.publish([self.record("w1", st, estimate=30)])
      self.assertEqual("30%" in self.expand("#{E:window-status-format}"), shown, st)
      pane = tmux("show", "-pv", "-t", self.pane("w1"), "@swd_estimate")[1].strip()
      self.assertEqual(pane, "30" if shown else "", st)

  def test_onebar_options_ride_along_with_the_swd_strings(self):
    tmux("set", "-g", "@onebar_version", "1")
    self.publish([self.record("w1", progress="1/2")])
    self.assertEqual(tmux("show", "-wv", "-t", "t:w1", "@onebar_tab_note")[1].strip(), "1/2")
    icon = tmux("show", "-wv", "-t", "t:w1", "@onebar_tab_icon")[1].strip()
    self.assertIn("warn:\U000F0E47", icon)
    self.assertEqual(tmux("show", "-wv", "-t", "t:w1", "@onebar_tab_text")[1].strip(), "")
    self.width(100)
    self.assertIn("\U000F0E47", self.expand("#{E:window-status-format}"))
    self.publish([])
    self.assertEqual(tmux("show", "-w", "-t", "t:w1")[1].count("@onebar_tab"), 0)


if __name__ == "__main__":
  unittest.main()
