import os
import shutil
import tempfile
import unittest
from unittest import mock

from swarmdeck import config, ledger
from swarmdeck.ui import app, glyphs, layout
from swarmdeck.tests.test_layout import LayoutCase, cell_style, sample, text, NOW


def ctx_with(est, tier, toggles=None):
  s = sample()
  s["facts"]["estimator"] = est
  if toggles is not None:
    s["facts"]["toggles"] = toggles
  return layout.Ctx(s["records"], facts=s["facts"], tier=tier, now=NOW)


PAUSED = {"on": True, "cap": 0.05, "today": 0.05, "month": 0.22, "paused": True, "unreadable": False}
OK = {"on": True, "cap": 0.05, "today": 0.01, "month": 0.22, "paused": False, "unreadable": False}


class DashEnv(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest-estfooter")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    p = mock.patch.dict(os.environ, {"SWD_STATE_DIR": os.path.join(self.tmp, "state"),
                                     "SWD_CONFIG": os.path.join(self.tmp, "swd.conf")})
    p.start()
    self.addCleanup(p.stop)

  def facts(self):
    d = app.Dash("popup")
    d.refresh(force=True)
    return d.facts


class FactsTest(DashEnv):
  def test_estimator_off_still_reports_the_month_for_its_pill(self):
    est = self.facts()["estimator"]
    self.assertEqual((est["on"], est["paused"]), (False, False))

  def test_estimator_on_merges_status(self):
    config.set("estimator", True)
    config.set("estimator_cap", 0.05)
    ledger.note_estimate(usd=0.01)
    est = self.facts()["estimator"]
    self.assertEqual((est["on"], est["cap"], est["today"], est["paused"]), (True, 0.05, 0.01, False))
    self.assertAlmostEqual(est["month"], 0.01)

  def test_past_the_cap_is_paused(self):
    config.set("estimator", True)
    config.set("estimator_cap", 0.05)
    ledger.note_estimate(usd=0.06)
    self.assertTrue(self.facts()["estimator"]["paused"])

  def test_toggling_off_drops_it_again(self):
    config.set("estimator", True)
    self.assertIn("estimator", self.facts())
    config.set("estimator", False)
    self.assertFalse(self.facts()["estimator"]["on"])


class PausedFooterTest(LayoutCase):
  def test_popup_nerd_pill_says_paused_in_error(self):
    f = layout.footer(ctx_with(PAUSED, "nerd"), 62)
    self.assertIn(glyphs.glyph("estimator", "nerd") + " paused 0.22 $/m", text(f))
    self.assertEqual(cell_style(f, glyphs.glyph("estimator", "nerd"))[0], "error")
    self.assertEqual(cell_style(f, "paused")[0], "error")

  def test_popup_plain_label_is_error(self):
    f = layout.footer(ctx_with(PAUSED, "plain"), 62)
    self.assertIn(" est paused 0.22 $/m ", text(f))
    self.assertEqual(cell_style(f, "est")[0], "error")
    self.assertEqual(cell_style(f, "paused")[0], "error")

  def test_cli_nerd_shows_today_against_the_cap_and_paused(self):
    f = layout.footer(ctx_with(PAUSED, "nerd"), 132, "cli")
    gl = lambda k: glyphs.glyph(k, "nerd")
    self.assertIn(gl("estimator") + " estimator 0.05/0.05 $/d paused 0.22 $/m", text(f))
    self.assertEqual(cell_style(f, gl("estimator"))[0], "error")
    self.assertEqual(cell_style(f, "paused")[0], "error")

  def test_cli_plain(self):
    f = layout.footer(ctx_with(PAUSED, "plain"), 132, "cli")
    self.assertIn(" estimator 0.05/0.05 $/d paused 0.22 $/m ", text(f))

  def test_unreadable_reads_as_paused(self):
    est = dict(PAUSED, paused=True, unreadable=True)
    self.assertIn("est paused", text(layout.footer(ctx_with(est, "plain"), 62)))
    # unreadable alone (no paused key) also pauses
    est = {"month": 0.22, "unreadable": True}
    self.assertIn("est paused", text(layout.footer(ctx_with(est, "plain"), 62)))

  def test_not_paused_is_unchanged(self):
    f = layout.footer(ctx_with(OK, "plain"), 132, "cli")
    self.assertIn(" estimator 0.01/0.05 $/d 0.22 $/m ", text(f))
    self.assertNotIn("paused", text(f))
    self.assertEqual(cell_style(f, "estimator")[0], "ok")

  def test_an_estimator_toggled_off_is_struck_not_paused(self):
    f = layout.footer(ctx_with(PAUSED, "plain", {"est": False, "bell": True}), 62)
    self.assertEqual(cell_style(f, "est")[0], "fg_faint")
    self.assertIn("s", cell_style(f, "est")[2])
    self.assertNotIn("paused", text(f))


if __name__ == "__main__":
  unittest.main()
