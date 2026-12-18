import os
import re
import shutil
import tempfile
import time
import unittest
from unittest import mock

from swarmdeck import ledger, stats
from swarmdeck.ui.cells import width

HERE = os.path.dirname(os.path.abspath(__file__))
DAY = 86400
T0 = time.mktime((2026, 12, 9, 12, 0, 0, 0, 0, -1))
SID = "00000000-0000-4000-8000-000000000001"
SID2 = "00000000-0000-4000-8000-000000000002"
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def plain(lines):
  return [ANSI.sub("", ln) for ln in lines]


def has_pua(text):
  return any(0xE000 <= ord(c) <= 0xF8FF or ord(c) >= 0xF0000 for c in text)


class Case(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest-stats")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    p = mock.patch.dict(os.environ, {"SWD_STATE_DIR": os.path.join(self.tmp, "state")})
    p.start()
    self.addCleanup(p.stop)

  def seed(self):
    ledger.note_session(SID, now=T0, source="claude", model="opus", usd=4.0, tokens_in=1200,
                        tokens_out=800, cache_read=90000, cache_write=3000)
    for _ in range(6):
      ledger.note_turn(SID, now=T0)
    ledger.note_active(SID, 3600, now=T0)
    ledger.note_session(SID2, now=T0 - DAY, source="claude", model="opus", usd=2.0)
    for _ in range(4):
      ledger.note_turn(SID2, now=T0 - DAY)
    ledger.note_active(SID2, 3600, now=T0 - DAY)
    ledger.note_session("pi1", now=T0, source="pi", model="deepseek/deepseek-v4.1-flash", usd=0.3)
    for _ in range(3):
      ledger.note_turn("pi1", now=T0)
    ledger.note_active("pi1", 1800, now=T0)
    ledger.note_estimate(model="haiku", usd=0.004, tokens_in=1000, tokens_out=100, latency_ms=900,
                         purpose="plan", now=T0)
    ledger.note_estimate(model="haiku", usd=0.002, ok=False, now=T0)
    ledger.note_estimate(model="deepseek/deepseek-v4.1-flash", usd=0.001, latency_ms=2100,
                         now=T0 - DAY)
    return ledger.summary(now=T0, cap=0.05)


class RenderTest(Case):
  def test_every_line_fits_at_80_and_40_in_both_tiers(self):
    s = self.seed()
    for w in (80, 62, 40):
      for tier in ("nerd", "plain"):
        for colour in (True, False):
          lines = stats.render(s, w, tier, colour=colour)
          self.assertGreater(len(lines), 5)
          for ln in lines:
            self.assertLessEqual(width(ANSI.sub("", ln)), w, (w, tier, ln))

  def test_plain_tier_has_no_nerd_glyphs_and_nerd_has(self):
    s = self.seed()
    self.assertFalse(has_pua("\n".join(stats.render(s, 62, "plain"))))
    self.assertTrue(has_pua("\n".join(stats.render(s, 62, "nerd"))))

  def test_uncoloured_output_has_no_escapes_and_coloured_has(self):
    s = self.seed()
    self.assertNotIn("\x1b", "".join(stats.render(s, 62, "plain", colour=False)))
    self.assertIn("\x1b[38;2", "".join(stats.render(s, 62, "plain")))

  def test_the_figures_show_up(self):
    text = "\n".join(plain(stats.render(self.seed(), 80, "plain")))
    for want in ("09 Dec", "08 Dec", "4.30", "2.00", "claude", "pi", "Opus", "DeepSeek Flash",
                 "Haiku", "0.60", "3.00", "0.10", "0.006", "0.05", "0.007", "USD"):
      self.assertIn(want, text)

  def test_currency_is_always_named(self):
    for tier in ("nerd", "plain"):
      text = "\n".join(plain(stats.render(self.seed(), 62, tier)))
      self.assertNotIn("$", text)
      self.assertIn("USD", text)

  def test_days_without_spend_are_absent(self):
    text = "\n".join(plain(stats.render(self.seed(), 80, "plain")))
    self.assertNotIn("07 Dec", text)

  def test_per_turn_rows_are_grouped_by_source(self):
    lines = plain(stats.render(self.seed(), 80, "plain"))
    claude = [ln for ln in lines if ln.startswith("claude")]
    pi = [ln for ln in lines if ln.startswith("pi")]
    self.assertEqual((len(claude), len(pi)), (1, 1))
    self.assertIn("Opus", claude[0])
    self.assertIn("DeepSeek Flash", pi[0])

  def test_a_source_with_two_models_gets_a_header_and_indented_rows(self):
    ledger.note_session(SID, now=T0, source="claude", model="opus", usd=4.0)
    ledger.note_session(SID2, now=T0, source="claude", model="sonnet", usd=1.0)
    ledger.note_turn(SID, now=T0)
    ledger.note_turn(SID2, now=T0)
    lines = plain(stats.render(ledger.summary(now=T0), 80, "plain"))
    i = next(n for n, ln in enumerate(lines) if ln.startswith("claude"))
    self.assertIn("5.00", lines[i])
    self.assertTrue(lines[i + 1].startswith("  Opus"))
    self.assertTrue(lines[i + 2].startswith("  Sonnet"))

  def test_the_estimator_is_compared_by_model(self):
    lines = plain(stats.render(self.seed(), 80, "plain"))
    haiku = next(ln for ln in lines if ln.startswith("Haiku"))
    self.assertIn("0.003", haiku)
    self.assertIn("0.9s", haiku)
    flash = next(ln for ln in lines if ln.startswith("DeepSeek Flash"))
    self.assertIn("2.1s", flash)

  def test_narrow_drops_columns_not_the_label(self):
    wide = plain(stats.render(self.seed(), 80, "plain"))
    narrow = plain(stats.render(self.seed(), 40, "plain"))
    self.assertTrue(any("tok" in ln for ln in wide))
    self.assertFalse(any("tok" in ln for ln in narrow))
    self.assertTrue(any("USD/turn" in ln for ln in narrow))
    self.assertTrue(any(ln.startswith("DeepSeek Flash") for ln in narrow))

  def test_today_against_the_cap(self):
    lines = plain(stats.render(self.seed(), 80, "plain"))
    est = next(ln for ln in lines if ln.startswith("estimator"))
    self.assertIn("0.006 of 0.05", est)
    self.assertIn("month 0.007", est)

  def test_past_the_cap_it_says_paused(self):
    s = self.seed()
    s["estimator"]["today_usd"] = 0.05
    text = "\n".join(plain(stats.render(s, 80, "plain")))
    self.assertIn("paused", text)
    s["estimator"]["today_usd"] = 0.01
    self.assertNotIn("paused", "\n".join(plain(stats.render(s, 80, "plain"))))

  def test_no_cap_no_of(self):
    s = self.seed()
    s["estimator"]["cap"] = None
    text = "\n".join(plain(stats.render(s, 80, "plain")))
    self.assertNotIn(" of ", text)

  def test_an_empty_ledger_says_so_once(self):
    for w in (80, 40):
      lines = plain(stats.render(ledger.summary(now=T0), w, "plain"))
      self.assertEqual(len(lines), 1)
      self.assertIn("no usage", lines[0])

  def test_garbage_summaries_never_raise(self):
    for s in ({}, {"days": None}, {"agents": [{}], "estimator": {"models": [{}]}},
              {"days": [{"day": "x"}], "estimator": None},
              {"days": [{"day": "2026-12-09", "agent_usd": float("nan")}]}, None, []):
      self.assertIsInstance(stats.render(s, 40, "plain"), list)
      self.assertIsInstance(stats.render(s, 0, "nerd"), list)

  def test_long_names_are_cut_to_the_width(self):
    ledger.note_session(SID, now=T0, source="claude", model="x" * 40, usd=1.0)
    ledger.note_turn(SID, now=T0)
    for ln in plain(stats.render(ledger.summary(now=T0), 40, "plain")):
      self.assertLessEqual(width(ln), 40)

  def test_labels_for_known_models(self):
    self.assertEqual(stats.model_label("haiku"), "Haiku")
    self.assertEqual(stats.model_label("claude-haiku-5-5"), "Haiku")
    self.assertEqual(stats.model_label("deepseek/deepseek-v4.1-flash"), "DeepSeek Flash")
    self.assertEqual(stats.model_label("acme/other-model"), "other-model")
    self.assertEqual(stats.model_label(None), "unknown")

  def test_usd_formatting(self):
    f = stats.fmt_usd
    self.assertEqual([f(v) for v in (0, 0.006, 0.05, 0.6, 3.1, 12.346, 123.4, 0.0004, 0.00004)],
                     ["0", "0.006", "0.05", "0.60", "3.10", "12.35", "123", "0.0004", "0"])

  def test_counts_never_read_1000k(self):
    f = stats.fmt_count
    self.assertEqual([f(v) for v in (812, 3100, 32000, 999499, 999900, 1e6, 1.2e6, 999.96e6, 3e12)],
                     ["812", "3.1k", "32k", "999k", "1M", "1M", "1.2M", "1G", "3000G"])

  def test_usd_rounding_up_to_100_reads_as_100(self):
    self.assertEqual(stats.fmt_usd(99.996), "100")
    self.assertEqual(stats.fmt_usd(99.994), "99.99")
    self.assertLessEqual(len(stats.fmt_usd(999999.9)), 7)

  def test_odd_model_names_get_a_readable_label(self):
    for name in ("\u6a21\u578b", "___", "/", "\u00e9\u00e8"):
      self.assertEqual(stats.model_label(name), "unknown", name)
    self.assertEqual(stats.model_label("caf\u00e9-model"), "caf_-model")

  def test_a_non_ascii_model_renders_as_a_readable_label(self):
    row = {"source": "claude", "model": "\u6a21\u578b", "usd": 1.0, "turns": 2, "sessions": 1,
           "tokens_in": 0, "tokens_out": 0, "cache_read": 0, "cache_write": 0,
           "usd_per_turn": 0.5, "usd_per_hour": None, "active_s": 0.0}
    out = "\n".join(plain(stats.render({"agents": [row], "sources": [row]}, 60, "plain")))
    self.assertIn("claude unknown", out)
    self.assertNotIn("\u6a21", out)

  def test_source_is_ascii(self):
    for name in ("stats.py", "ledger.py"):
      with open(os.path.join(os.path.dirname(HERE), name), "rb") as f:
        f.read().decode("ascii")


if __name__ == "__main__":
  unittest.main()
