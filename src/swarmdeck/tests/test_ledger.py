import datetime
import json
import os
import shutil
import statistics
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from swarmdeck import ledger

SRC = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SID = "00000000-0000-4000-8000-000000000001"
SID2 = "00000000-0000-4000-8000-000000000002"


def local(y, mo, d, h=12, mi=0, s=0):
  return time.mktime((y, mo, d, h, mi, s, 0, 0, -1))


T0 = local(2026, 12, 9, 12)
DAY = 86400


def set_tz(tz):
  if tz is None:
    os.environ.pop("TZ", None)
  else:
    os.environ["TZ"] = tz
  time.tzset()


class Case(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest-ledger")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.root = os.path.join(self.tmp, "state")
    p = mock.patch.dict(os.environ, {"SWD_STATE_DIR": self.root})
    p.start()
    self.addCleanup(p.stop)
    old = os.environ.get("TZ")
    self.addCleanup(set_tz, old)
    set_tz("Africa/Johannesburg")
    self.dir = os.path.join(self.root, "ledger")

  def day_file(self, day):
    return os.path.join(self.dir, day + ".json")

  def day_files(self):
    return sorted(n for n in os.listdir(self.dir) if n.endswith(".json") and n[0].isdigit())

  def read_day(self, day):
    with open(self.day_file(day), "r", encoding="utf-8") as f:
      return json.load(f)

  def all_text(self):
    out = []
    for n in os.listdir(self.dir):
      with open(os.path.join(self.dir, n), "r", encoding="utf-8") as f:
        out.append(f.read())
    return "\n".join(out)

  def today(self, now=T0):
    return time.strftime("%Y-%m-%d", time.localtime(now))

  def session(self, sid=SID, now=T0):
    return self.read_day(self.today(now))["sessions"][sid]


class SessionCounterTest(Case):
  def test_session_fields_are_stored_under_the_local_day(self):
    ledger.note_session(SID, now=T0, source="claude", model="opus", tokens_in=100, tokens_out=20,
                        cache_read=5000, cache_write=300, usd=1.25)
    s = self.session()
    self.assertEqual((s["source"], s["model"]), ("claude", "opus"))
    self.assertEqual((s["tokens_in"], s["tokens_out"], s["cache_read"], s["cache_write"]),
                     (100, 20, 5000, 300))
    self.assertEqual(s["usd"], 1.25)

  def test_totals_are_monotonic_and_only_growth_counts(self):
    ledger.note_session(SID, now=T0, usd=1.0, tokens_out=10)
    ledger.note_session(SID, now=T0, usd=0.4, tokens_out=3)  # a late payload
    self.assertEqual(self.session()["usd"], 1.0)
    self.assertEqual(self.session()["tokens_out"], 10)
    ledger.note_session(SID, now=T0, usd=1.5, tokens_out=12)
    self.assertEqual(self.session()["usd"], 1.5)
    self.assertEqual(self.session()["tokens_out"], 12)

  def test_a_first_sighting_counts_in_full_unless_it_is_a_baseline(self):
    ledger.note_session(SID, now=T0, usd=2.0)
    self.assertEqual(self.session()["usd"], 2.0)
    ledger.note_session(SID2, now=T0, usd=3.0, tokens_out=50, baseline=True)
    self.assertEqual(self.session(SID2)["usd"], 0)
    self.assertEqual(self.session(SID2)["tokens_out"], 0)
    ledger.note_session(SID2, now=T0, usd=3.5, tokens_out=70, baseline=True)
    self.assertEqual(self.session(SID2)["usd"], 0.5)
    self.assertEqual(self.session(SID2)["tokens_out"], 20)

  def test_the_baseline_is_per_session_so_a_later_field_counts_from_zero(self):
    ledger.note_session(SID, now=T0, usd=3.0, baseline=True)
    ledger.note_session(SID, now=T0, usd=3.2, tokens_out=70, cache_read=900, baseline=True)
    s = self.session()
    self.assertAlmostEqual(s["usd"], 0.2, 6)
    self.assertEqual((s["tokens_out"], s["cache_read"]), (70, 900))
    ledger.note_session(SID, now=T0, tokens_out=100, baseline=True)
    self.assertEqual(self.session()["tokens_out"], 100)

  def test_a_first_note_without_totals_is_not_a_sighting(self):
    ledger.note_session(SID, now=T0, model="opus", baseline=True)
    ledger.note_session(SID, now=T0, usd=3.0, baseline=True)
    self.assertEqual(self.session()["usd"], 0)

  def test_growth_after_midnight_lands_on_the_new_day(self):
    ledger.note_session(SID, now=T0, usd=1.0, source="claude", model="opus")
    ledger.note_session(SID, now=T0 + DAY, usd=1.75)
    self.assertEqual(self.session(now=T0)["usd"], 1.0)
    self.assertEqual(self.session(now=T0 + DAY)["usd"], 0.75)
    self.assertEqual(self.session(now=T0 + DAY)["model"], "opus")

  def test_the_latest_model_wins(self):
    ledger.note_session(SID, now=T0, model="opus")
    ledger.note_session(SID, now=T0, model="sonnet")
    self.assertEqual(self.session()["model"], "sonnet")

  def test_an_unchanged_note_writes_nothing(self):
    ledger.note_session(SID, now=T0, usd=1.0, model="opus")
    with mock.patch.object(os, "replace", wraps=os.replace) as rep:
      self.assertFalse(ledger.note_session(SID, now=T0, usd=1.0, model="opus"))
      self.assertFalse(ledger.note_session(SID, now=T0, usd=0.5))
    self.assertEqual(rep.call_count, 0)

  def test_turns_tools_and_active_time_add_up(self):
    ledger.note_turn(SID, now=T0)
    ledger.note_turn(SID, now=T0)
    ledger.note_tool(SID, now=T0)
    ledger.note_active(SID, 90.5, now=T0)
    ledger.note_active(SID, 30, now=T0)
    s = self.session()
    self.assertEqual((s["turns"], s["tools"]), (2, 1))
    self.assertAlmostEqual(s["active_s"], 120.5, places=1)

  def test_a_tool_count_is_one_write_for_any_n(self):
    with mock.patch.object(os, "replace", wraps=os.replace) as rep:
      self.assertTrue(ledger.note_tool(SID, 40, now=T0))
    self.assertEqual(rep.call_count, 1)
    self.assertEqual(self.session()["tools"], 40)
    ledger.note_tool(SID, now=T0)
    ledger.note_tool(SID, n=2, now=T0)
    self.assertEqual(self.session()["tools"], 43)

  def test_a_bad_tool_count_is_ignored(self):
    for v in (0, -3, 1.5, float("nan"), "2", None, True):
      self.assertFalse(ledger.note_tool(SID, v, now=T0), v)
    self.assertFalse(os.path.exists(self.dir))

  def test_a_huge_tool_count_is_clamped(self):
    ledger.note_tool(SID, 10 ** 30, now=T0)
    self.assertEqual(self.session()["tools"], ledger.MAX_TOKENS)

  def test_bad_active_seconds_are_ignored(self):
    for v in (-5, 0, float("nan"), float("inf"), "x", None, True):
      ledger.note_active(SID, v, now=T0)
    self.assertFalse(os.path.exists(self.dir))

  def test_a_session_outlives_many_short_ones_in_the_index(self):
    with mock.patch.object(os, "fsync"):
      ledger.note_session(SID, now=T0, usd=5.0, baseline=True)
      for n in range(800):
        ledger.note_session("short%d" % n, now=T0, usd=0.0, baseline=True)
      ledger.note_session(SID, now=T0 + DAY, usd=6.0, baseline=True)
    self.assertEqual(ledger.spent_today("agent", now=T0 + DAY), 1.0)

  def test_session_fields_that_are_not_counters_are_ignored(self):
    ledger.note_session(SID, now=T0, turns=99, tools=99, active_s=99, usd=1.0)
    s = self.session()
    self.assertEqual((s.get("turns", 0), s.get("tools", 0), s.get("active_s", 0)), (0, 0, 0))

  def test_garbage_values_are_dropped(self):
    ledger.note_session(SID, now=T0, usd=float("nan"), tokens_in=-4, tokens_out="9",
                        cache_read=float("inf"), cache_write=True)
    self.assertFalse(os.path.exists(self.dir))
    ledger.note_session(SID, now=T0, usd=1e30, tokens_in=1e30)
    s = self.session()
    self.assertLessEqual(s["usd"], 1e6)
    self.assertLessEqual(s["tokens_in"], 1e12)

  def test_no_sid_no_note(self):
    for sid in (None, "", 7, b"x"):
      self.assertFalse(ledger.note_turn(sid, now=T0))
    self.assertFalse(os.path.exists(self.dir))


class EstimateTest(Case):
  def est(self, usd=0.002, now=T0, **kw):
    kw.setdefault("model", "haiku")
    kw.setdefault("purpose", "grade")
    return ledger.note_estimate(usd=usd, now=now, **kw)

  def test_an_estimate_call_is_stored_with_its_digest_fields(self):
    self.est(tokens_in=1200, tokens_out=80, cache_read=0, cache_write=900, agent=SID,
             ok=False, latency_ms=1500)
    c = self.read_day(self.today())["calls"][0]
    self.assertEqual((c["model"], c["purpose"], c["agent"], c["ok"]), ("haiku", "grade", SID, False))
    self.assertEqual((c["tokens_in"], c["tokens_out"], c["cache_write"]), (1200, 80, 900))
    self.assertEqual(c["usd"], 0.002)
    self.assertEqual(c["ms"], 1500)

  def test_purpose_is_limited(self):
    self.est(purpose="whatever the caller sends")
    self.assertEqual(self.read_day(self.today())["calls"][0]["purpose"], "other")
    self.est(purpose="plan")
    self.assertEqual(self.read_day(self.today())["calls"][1]["purpose"], "plan")

  def test_spent_today_sums_the_local_day_for_the_estimator_only(self):
    self.est(0.01)
    self.est(0.02, ok=False)
    ledger.note_session(SID, now=T0, usd=5.0)
    self.assertAlmostEqual(ledger.spent_today(now=T0), 0.03, places=6)
    self.assertAlmostEqual(ledger.spent_today("estimator", now=T0), 0.03, places=6)
    self.assertAlmostEqual(ledger.spent_today("agent", now=T0), 5.0, places=6)
    self.assertAlmostEqual(ledger.spent_today("all", now=T0), 5.03, places=6)

  def test_an_unknown_kind_is_a_programming_error(self):
    with self.assertRaises(ValueError):
      ledger.spent_today("nope", now=T0)
    with self.assertRaises(ValueError):
      ledger.month_total("nope", now=T0)

  def test_nothing_spent_is_zero_without_a_ledger(self):
    self.assertEqual(ledger.spent_today(now=T0), 0.0)
    self.assertEqual(ledger.month_total("estimator", now=T0), 0.0)
    self.assertFalse(os.path.exists(self.dir))

  def test_local_day_boundary(self):
    before = local(2026, 12, 9, 23, 59, 58)
    after = local(2026, 12, 10, 0, 0, 2)
    self.est(0.01, now=before)
    self.est(0.02, now=after)
    self.assertEqual(self.day_files(), ["2026-12-09.json", "2026-12-10.json"])
    self.assertAlmostEqual(ledger.spent_today(now=before), 0.01, places=6)
    self.assertAlmostEqual(ledger.spent_today(now=after), 0.02, places=6)

  def test_the_day_follows_the_local_zone_not_utc(self):
    # 23:30 UTC on 09 Dec is 01:30 SAST on 10 Dec
    utc = time.mktime((2026, 12, 9, 23, 30, 0, 0, 0, 0)) - time.timezone
    self.est(0.01, now=utc)
    self.assertEqual(self.day_files(), ["2026-12-10.json"])

  def test_month_total_is_the_calendar_month_to_date(self):
    self.est(0.5, now=local(2026, 11, 30, 12))
    self.est(0.1, now=local(2026, 12, 1, 8))
    self.est(0.2, now=local(2026, 12, 9, 8))
    self.assertAlmostEqual(ledger.month_total("estimator", now=T0), 0.3, places=6)
    self.assertAlmostEqual(ledger.month_total(now=T0), 0.3, places=6)
    ledger.note_session(SID, now=local(2026, 12, 5), usd=4.0)
    self.assertAlmostEqual(ledger.month_total("agent", now=T0), 4.0, places=6)

  def test_the_whole_month_is_still_retained_on_the_31st(self):
    self.est(0.1, now=local(2026, 12, 1, 8))
    self.est(0.2, now=local(2026, 12, 31, 8))
    self.assertAlmostEqual(ledger.month_total("estimator", now=local(2026, 12, 31, 9)), 0.3,
                           places=6)

  def test_bad_amounts_are_dropped(self):
    self.est(float("nan"))
    self.est(-1)
    self.assertEqual(ledger.spent_today(now=T0), 0.0)

  def test_a_missing_model_is_unknown_not_lost(self):
    ledger.note_estimate(usd=0.01, now=T0)
    c = self.read_day(self.today())["calls"][0]
    self.assertEqual(c["model"], "unknown")


class DailyTest(Case):
  def test_days_are_oldest_first_zero_filled_and_end_today(self):
    ledger.note_session(SID, now=T0 - 2 * DAY, usd=1.0)
    ledger.note_session(SID2, now=T0, usd=2.5)
    ledger.note_estimate(model="haiku", usd=0.5, now=T0)
    self.assertEqual(ledger.daily(7, now=T0), [0, 0, 0, 0, 1.0, 0, 2.5])
    self.assertEqual(ledger.daily(2, "estimator", now=T0), [0, 0.5])
    self.assertEqual(ledger.daily(1, "all", now=T0), [3.0])

  def test_it_agrees_with_spent_today_and_the_summary(self):
    ledger.note_session(SID, now=T0, usd=1.25)
    self.assertEqual(ledger.daily(7, now=T0)[-1], ledger.spent_today("agent", now=T0))
    self.assertEqual(ledger.summary(now=T0)["days"][-1]["agent_usd"], 1.25)

  def test_a_bad_count_or_kind(self):
    self.assertEqual(len(ledger.daily(0, now=T0)), 1)
    self.assertEqual(len(ledger.daily(999, now=T0)), ledger.RETAIN_DAYS + 1)
    with self.assertRaises(ValueError):
      ledger.daily(7, "x", now=T0)


class PruneTest(Case):
  def seed(self, days_ago):
    os.makedirs(self.dir, mode=0o700, exist_ok=True)
    day = (datetime.date(2026, 12, 9) - datetime.timedelta(days=days_ago)).isoformat()
    with open(self.day_file(day), "w") as f:
      json.dump({"v": 1, "day": day, "sessions": {}, "calls": []}, f)
    return day

  def test_days_past_30_are_pruned_on_the_next_new_day(self):
    keep = [self.seed(n) for n in (1, 29, 30)]
    gone = [self.seed(n) for n in (31, 45, 400)]
    ledger.note_turn(SID, now=T0)
    names = self.day_files()
    for d in keep:
      self.assertIn(d + ".json", names)
    for d in gone:
      self.assertNotIn(d + ".json", names)
    self.assertIn("2026-12-09.json", names)

  def test_a_clock_one_day_on_moves_the_edge(self):
    d30 = self.seed(30)
    ledger.note_turn(SID, now=T0 + DAY)
    self.assertNotIn(d30 + ".json", self.day_files())

  def test_other_files_are_left_alone_and_odd_names_are_ignored(self):
    self.seed(1)
    open(os.path.join(self.dir, "notes.json"), "w").close()
    open(os.path.join(self.dir, "2026-13-45.json"), "w").close()
    ledger.note_turn(SID, now=T0)
    self.assertTrue(os.path.exists(os.path.join(self.dir, "notes.json")))

  def test_session_totals_of_old_sessions_are_forgotten(self):
    old = T0 - 40 * DAY
    ledger.note_session(SID, now=old, usd=1.0)
    ledger.note_session(SID2, now=T0, usd=1.0)
    with open(os.path.join(self.dir, "sessions.json"), "r") as f:
      self.assertNotIn(SID, json.load(f)["sessions"])

  def test_summary_ignores_days_past_the_window_even_before_pruning(self):
    self.seed(1)
    d = self.seed(40)
    with open(self.day_file(d), "w") as f:
      json.dump({"v": 1, "day": d, "sessions": {"x": {"usd": 9.0, "turns": 1}}, "calls": []}, f)
    s = ledger.summary(days=30, now=T0)
    self.assertEqual(sum(x["agent_usd"] for x in s["days"]), 0)


class BoundsTest(Case):
  def test_files_are_private_and_nothing_is_left_behind(self):
    ledger.note_session(SID, now=T0, usd=1.0)
    ledger.note_estimate(model="haiku", usd=0.01, now=T0)
    self.assertEqual(stat.S_IMODE(os.stat(self.dir).st_mode), 0o700)
    for n in os.listdir(self.dir):
      self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.dir, n)).st_mode), 0o600, n)
    self.assertEqual([n for n in os.listdir(self.dir) if n.endswith(".tmp")], [])

  def test_sessions_per_day_are_bounded(self):
    n = ledger.MAX_SESSIONS + 40
    for i in range(n):
      ledger.note_turn("s%d" % i, now=T0)
    d = self.read_day(self.today())
    self.assertLessEqual(len(d["sessions"]), ledger.MAX_SESSIONS)
    self.assertIn("s%d" % (n - 1), d["sessions"])  # the newest survive
    self.assertGreater(d["rolled_sessions"]["turns"], 0)

  def test_estimator_calls_per_day_are_bounded_and_the_spend_is_kept(self):
    n = ledger.MAX_CALLS + 25
    for i in range(n):
      ledger.note_estimate(model="haiku", usd=0.001, now=T0, agent=SID)
    d = self.read_day(self.today())
    self.assertLessEqual(len(d["calls"]), ledger.MAX_CALLS)
    self.assertAlmostEqual(ledger.spent_today(now=T0), n * 0.001, places=6)
    self.assertLess(os.path.getsize(self.day_file(self.today())), ledger.MAX_FILE)

  def test_the_session_index_is_bounded(self):
    for i in range(ledger.MAX_INDEX + 30):
      ledger.note_session("s%d" % i, now=T0, usd=1.0)
    with open(os.path.join(self.dir, "sessions.json"), "r") as f:
      self.assertLessEqual(len(json.load(f)["sessions"]), ledger.MAX_INDEX)

  def test_long_ids_and_names_are_cut(self):
    ledger.note_session("s" * 500, now=T0, model="m" * 500, source="x" * 500, usd=1.0)
    s = self.read_day(self.today())["sessions"]
    (sid, rec), = s.items()
    self.assertLessEqual(len(sid), ledger.MAX_ID)
    self.assertLessEqual(len(rec["model"]), 40)
    self.assertLessEqual(len(rec["source"]), 16)

  def test_a_corrupt_or_odd_day_file_is_replaced_not_fatal(self):
    os.makedirs(self.dir, mode=0o700)
    for body in ("not json", "[]", '{"sessions": 7, "calls": "x"}', "\x00" * 10):
      with open(self.day_file(self.today()), "w") as f:
        f.write(body)
      self.assertTrue(ledger.note_turn(SID, now=T0))
      self.assertEqual(self.session()["turns"], 1)
      os.unlink(self.day_file(self.today()))

  def bad(self, name):
    return os.path.join(self.dir, name + ".bad")

  def test_a_truncated_day_file_is_kept_as_bad_not_overwritten(self):
    ledger.note_estimate(model="haiku", usd=0.1, now=T0)
    raw = '{"v":1,"calls":[{"usd":0.1},{"usd":0.2}'
    with open(self.day_file(self.today()), "w") as f:
      f.write(raw)
    self.assertEqual(ledger.spent_today(now=T0), 0.0)  # that day's spend is unknown
    self.assertTrue(ledger.note_estimate(model="haiku", usd=0.3, now=T0))
    with open(self.bad(self.today() + ".json")) as f:
      self.assertEqual(f.read(), raw)
    self.assertAlmostEqual(ledger.spent_today(now=T0), 0.3, 6)
    self.assertEqual(len(self.read_day(self.today())["calls"]), 1)

  def test_only_one_bad_copy_is_kept(self):
    name = self.bad(self.today() + ".json")
    ledger.note_turn(SID, now=T0)
    for body in ("first{", "second{"):
      with open(self.day_file(self.today()), "w") as f:
        f.write(body)
      self.assertTrue(ledger.note_turn(SID, now=T0))
    with open(name) as f:
      self.assertEqual(f.read(), "second{")
    self.assertEqual([n for n in os.listdir(self.dir) if n.endswith(".bad")],
                     [os.path.basename(name)])

  def test_what_a_valid_bad_file_holds_still_counts(self):
    ledger.note_estimate(model="haiku", usd=0.1, now=T0)
    with open(self.bad(self.today() + ".json"), "w") as f:
      json.dump({"calls": [{"usd": 0.25}], "sessions": {SID: {"usd": 1.0}}}, f)
    self.assertAlmostEqual(ledger.spent_today(now=T0), 0.35, 6)
    self.assertAlmostEqual(ledger.spent_today("agent", now=T0), 1.0, 6)
    self.assertAlmostEqual(ledger.summary(now=T0)["days"][-1]["agent_usd"], 1.0, 6)
    with open(self.bad(self.today() + ".json"), "w") as f:
      f.write("junk{")
    self.assertAlmostEqual(ledger.spent_today(now=T0), 0.1, 6)

  def test_a_corrupt_or_oversize_index_is_kept_as_bad(self):
    ledger.note_session(SID, now=T0, usd=1.0)
    idx = os.path.join(self.dir, "sessions.json")
    for body in ("{trunc", " " * (ledger.MAX_FILE + 10) + "{}"):
      with open(idx, "w") as f:
        f.write(body)
      ledger.note_session(SID, now=T0, usd=2.0)
      self.assertTrue(os.path.exists(idx + ".bad"))
      self.assertEqual(os.path.getsize(idx + ".bad"), len(body))
      os.unlink(idx + ".bad")

  def test_an_oversize_day_file_is_kept_as_bad(self):
    ledger.note_turn(SID, now=T0)
    pad = json.dumps({"junk": "x" * (ledger.MAX_FILE + 10)})
    with open(self.day_file(self.today()), "w") as f:
      f.write(pad)
    self.assertTrue(ledger.note_turn(SID, now=T0))
    self.assertEqual(os.path.getsize(self.bad(self.today() + ".json")), len(pad))
    self.assertEqual(self.session()["turns"], 1)

  def test_old_bad_files_are_pruned_with_their_day(self):
    ledger.note_turn(SID, now=T0 - 40 * DAY)
    old = self.bad(self.today(T0 - 40 * DAY) + ".json")
    with open(old, "w") as f:
      f.write("x")
    ledger.note_turn(SID, now=T0)
    self.assertFalse(os.path.exists(old))

  def test_a_write_is_synced_before_it_replaces(self):
    with mock.patch.object(os, "fsync", wraps=os.fsync) as sync:
      ledger.note_turn(SID, now=T0)
    self.assertGreaterEqual(sync.call_count, 1)

  def test_a_tampered_day_file_cannot_make_notes_drop(self):
    os.makedirs(self.dir, mode=0o700)
    tampered = {"v": 1, "day": self.today(),
                "sessions": {SID: {"usd": "x", "turns": "9", "tokens_in": [1], "active_s": None}},
                "calls": [{"usd": "z", "tokens_in": "q"}, {"usd": 0.1}],
                "rolled_sessions": {"n": "x", "usd": [1], "turns": {}},
                "rolled_calls": {"n": "x", "usd": "y", "failed": "f"}}
    with open(self.day_file(self.today()), "w") as f:
      json.dump(tampered, f)
    self.assertTrue(ledger.note_turn(SID, now=T0))
    self.assertTrue(ledger.note_estimate(model="haiku", usd=0.2, now=T0))
    self.assertTrue(ledger.note_session(SID, now=T0, usd=1.0))
    self.assertEqual(self.session()["turns"], 1)
    self.assertAlmostEqual(ledger.spent_today(now=T0), 0.3, 6)
    self.assertEqual(sum(m["calls"] for m in ledger.summary(now=T0)["estimator"]["models"]), 3)

  def test_a_tampered_rolled_total_cannot_stop_the_overflow_fold(self):
    os.makedirs(self.dir, mode=0o700)
    with open(self.day_file(self.today()), "w") as f:
      json.dump({"calls": [{"usd": 0.1}] * ledger.MAX_CALLS, "sessions": {},
                 "rolled_calls": {"n": "x", "usd": "y"}}, f)
    self.assertTrue(ledger.note_estimate(model="haiku", usd=0.1, now=T0))
    self.assertAlmostEqual(ledger.spent_today(now=T0), 0.1 * (ledger.MAX_CALLS + 1), 4)

  def test_a_tampered_index_cannot_make_session_notes_drop(self):
    ledger.note_session(SID, now=T0, usd=1.0)
    idx = os.path.join(self.dir, "sessions.json")
    with open(idx, "w") as f:
      json.dump({"sessions": {SID: {"usd": "x", "tokens_out": [], "seen": 5}}}, f)
    self.assertTrue(ledger.note_session(SID, now=T0, usd=2.0, tokens_out=3))

  def test_an_unwritable_root_never_raises(self):
    p = os.path.join(self.tmp, "afile")
    open(p, "w").close()
    with mock.patch.dict(os.environ, {"SWD_STATE_DIR": p}):
      self.assertFalse(ledger.note_turn(SID, now=T0))
      self.assertEqual(ledger.spent_today(now=T0), 0.0)
      self.assertEqual(ledger.summary(now=T0)["agents"], [])

  def test_a_held_lock_is_given_up_on_quickly(self):
    ledger.note_turn(SID, now=T0)
    import fcntl
    fd = os.open(os.path.join(self.dir, ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    self.addCleanup(os.close, fd)
    fcntl.flock(fd, fcntl.LOCK_EX)
    t = time.time()
    self.assertFalse(ledger.note_turn(SID, now=T0))
    self.assertLess(time.time() - t, 1.0)
    self.assertEqual(self.session()["turns"], 1)


class SensitiveTest(Case):
  def test_only_digests_are_stored(self):
    ledger.note_session(SID, now=T0, source="claude", model="opus", usd=1.0,
                        prompt="TOPSECRET prompt", cwd="/home/devusr/secret-repo",
                        tool_input={"command": "rm -rf TOPSECRET"}, transcript_path="/tmp/TOPSECRET",
                        label="TOPSECRET label")
    ledger.note_estimate(model="haiku", usd=0.01, now=T0, agent=SID, purpose="plan",
                         prompt="TOPSECRET digest", output="TOPSECRET out", cwd="/home/devusr/x")
    ledger.note_turn(SID, now=T0)
    ledger.note_tool(SID, now=T0)
    text = self.all_text()
    for bad in ("TOPSECRET", "/Users", "secret-repo", "rm -rf"):
      self.assertNotIn(bad, text)

  def test_ids_cannot_smuggle_paths_or_control_characters(self):
    ledger.note_turn("../../etc/passwd\n\x1b[31m weird", now=T0)
    (sid,), = [list(self.read_day(self.today())["sessions"])]
    self.assertNotIn("/", sid)
    self.assertNotIn("\n", sid)
    self.assertNotIn("\x1b", sid)
    self.assertEqual(self.day_files(), ["2026-12-09.json"])

  def test_the_stored_keys_are_a_closed_set(self):
    ledger.note_session(SID, now=T0, source="pi", model="deepseek/deepseek-v4.1-flash", usd=1.0,
                        tokens_in=1, tokens_out=2, cache_read=3, cache_write=4)
    ledger.note_turn(SID, now=T0)
    ledger.note_tool(SID, now=T0)
    ledger.note_active(SID, 5, now=T0)
    counters = {"tokens_in", "tokens_out", "cache_read", "cache_write", "usd", "turns", "tools",
                "active_s"}
    e = self.session()
    self.assertEqual(set(e), counters | {"source", "model", "by_model"})
    self.assertEqual(list(e["by_model"]), ["deepseek/deepseek-v4.1-flash"])
    self.assertEqual(set(e["by_model"]["deepseek/deepseek-v4.1-flash"]), counters)


class ConcurrencyTest(Case):
  CODE = """
import sys, time
from swarmdeck import ledger
who, n, now = sys.argv[1], int(sys.argv[2]), float(sys.argv[3])
end = time.monotonic() + 50
def note(fn, *a, **kw):  # False: gave up on the lock and wrote nothing, which a slow machine can hit
  while not fn(*a, now=now, **kw):
    assert time.monotonic() < end
for i in range(n):
  note(ledger.note_turn, "%s")
  note(ledger.note_tool, "%s")
  note(ledger.note_active, "%s", 2)
  note(ledger.note_estimate, model="haiku", usd=0.5, agent=who)
""" % (SID, SID, SID)

  def test_two_processes_lose_no_notes(self):
    env = dict(os.environ, PYTHONPATH=SRC)
    procs = [subprocess.Popen([sys.executable, "-c", self.CODE, who, "60", repr(T0)], env=env)
             for who in ("a", "b")]
    for pr in procs:
      self.assertEqual(pr.wait(timeout=60), 0)
    s = self.session()
    self.assertEqual((s["turns"], s["tools"]), (120, 120))
    self.assertAlmostEqual(s["active_s"], 240, places=1)
    self.assertAlmostEqual(ledger.spent_today(now=T0), 60.0, places=6)
    self.assertEqual([n for n in os.listdir(self.dir) if n.endswith(".tmp")], [])

  def test_sixteen_processes_lose_no_estimates(self):
    code = """
import sys
from swarmdeck import ledger
ok = sum(ledger.note_estimate(model="haiku", usd=0.01, agent="a" + sys.argv[1], now=%r)
         for _ in range(25))
sys.exit(0 if ok == 25 else 1)
""" % T0
    env = dict(os.environ, PYTHONPATH=SRC)
    procs = [subprocess.Popen([sys.executable, "-c", code, str(n)], env=env) for n in range(16)]
    self.assertEqual([pr.wait(timeout=60) for pr in procs], [0] * 16)
    self.assertEqual(len(self.read_day(self.today())["calls"]), 400)
    self.assertAlmostEqual(ledger.spent_today(now=T0), 4.0, 6)

  def test_an_estimate_gives_up_on_a_held_lock_after_about_two_seconds(self):
    import fcntl
    ledger.note_turn(SID, now=T0)
    fd = os.open(os.path.join(self.dir, ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    self.addCleanup(os.close, fd)
    fcntl.flock(fd, fcntl.LOCK_EX)
    t = time.time()
    self.assertFalse(ledger.note_estimate(model="haiku", usd=0.1, now=T0))
    took = time.time() - t
    self.assertGreater(took, 1.5)
    self.assertLess(took, 4.0)

  def test_two_processes_feeding_one_session_give_the_true_total(self):
    code = """
import sys
from swarmdeck import ledger
for k in range(int(sys.argv[1]), 61, 2):
  ledger.note_session("%s", now=%r, usd=k * 0.25, tokens_out=k * 10)
""" % (SID, T0)
    env = dict(os.environ, PYTHONPATH=SRC)
    ledger.note_session(SID, now=T0, usd=0, tokens_out=0, baseline=True)
    procs = [subprocess.Popen([sys.executable, "-c", code, str(s)], env=env) for s in (1, 2)]
    for pr in procs:
      self.assertEqual(pr.wait(timeout=60), 0)
    self.assertEqual(self.session()["usd"], 15.0)
    self.assertEqual(self.session()["tokens_out"], 600)


class SummaryTest(Case):
  def seed(self):
    # opus: 2 sessions, 10 turns, 2 active hours, USD 6; one more session without hooks
    ledger.note_session(SID, now=T0, source="claude", model="opus", usd=4.0, tokens_in=100,
                        tokens_out=50, cache_read=1000, cache_write=10)
    for _ in range(6):
      ledger.note_turn(SID, now=T0)
    ledger.note_active(SID, 3600, now=T0)
    ledger.note_session(SID2, now=T0 - DAY, source="claude", model="opus", usd=2.0)
    for _ in range(4):
      ledger.note_turn(SID2, now=T0 - DAY)
    ledger.note_active(SID2, 3600, now=T0 - DAY)
    ledger.note_session("nohooks", now=T0, source="claude", model="opus", usd=1.0)
    ledger.note_session("pi1", now=T0, source="pi", model="deepseek/deepseek-v4.1-flash", usd=0.3)
    for _ in range(3):
      ledger.note_turn("pi1", now=T0)
    ledger.note_active("pi1", 1800, now=T0)
    ledger.note_estimate(model="haiku", usd=0.004, tokens_in=1000, tokens_out=100, latency_ms=900,
                         purpose="plan", now=T0)
    ledger.note_estimate(model="haiku", usd=0.002, ok=False, purpose="grade", now=T0)
    ledger.note_estimate(model="deepseek/deepseek-v4.1-flash", usd=0.001, latency_ms=2100,
                         purpose="grade", now=T0 - DAY)

  def test_days_are_zero_filled_oldest_first(self):
    self.seed()
    s = ledger.summary(days=30, now=T0)
    self.assertEqual(len(s["days"]), 30)
    self.assertEqual(s["days"][-1]["day"], "2026-12-09")
    self.assertEqual(s["days"][0]["day"], "2026-11-10")
    self.assertAlmostEqual(s["days"][-1]["agent_usd"], 5.3, places=6)
    self.assertAlmostEqual(s["days"][-2]["agent_usd"], 2.0, places=6)
    self.assertEqual(s["days"][-3]["agent_usd"], 0)
    self.assertAlmostEqual(s["days"][-1]["estimator_usd"], 0.006, places=6)

  def test_days_argument_is_clamped(self):
    self.assertEqual(len(ledger.summary(days=0, now=T0)["days"]), 1)
    self.assertEqual(len(ledger.summary(days=999, now=T0)["days"]), 31)
    self.assertEqual(len(ledger.summary(days=7, now=T0)["days"]), 7)

  def test_groups_by_source_and_model_with_per_turn_and_per_hour(self):
    self.seed()
    a = {(g["source"], g["model"]): g for g in ledger.summary(now=T0)["agents"]}
    opus = a[("claude", "opus")]
    self.assertEqual(opus["sessions"], 3)
    self.assertEqual(opus["turns"], 10)
    self.assertAlmostEqual(opus["usd"], 7.0, places=6)
    # the hook-less session has spend but no turns: it stays out of the ratios
    self.assertAlmostEqual(opus["usd_per_turn"], 6.0 / 10, places=6)
    self.assertAlmostEqual(opus["usd_per_hour"], 6.0 / 2, places=6)
    pi = a[("pi", "deepseek/deepseek-v4.1-flash")]
    self.assertAlmostEqual(pi["usd_per_turn"], 0.1, places=6)
    self.assertAlmostEqual(pi["usd_per_hour"], 0.6, places=6)

  def test_a_group_without_turns_has_no_ratio(self):
    ledger.note_session("x", now=T0, source="claude", model="opus", usd=1.0)
    g = ledger.summary(now=T0)["agents"][0]
    self.assertIsNone(g["usd_per_turn"])
    self.assertIsNone(g["usd_per_hour"])

  def test_sources_roll_the_models_up(self):
    self.seed()
    src = {g["source"]: g for g in ledger.summary(now=T0)["sources"]}
    self.assertAlmostEqual(src["claude"]["usd"], 7.0, places=6)
    self.assertAlmostEqual(src["pi"]["usd"], 0.3, places=6)

  def test_a_session_across_days_keeps_one_identity(self):
    ledger.note_session(SID, now=T0 - DAY, source="claude", model="opus", usd=1.0)
    ledger.note_turn(SID, now=T0 - DAY)
    ledger.note_session(SID, now=T0, usd=3.0)
    ledger.note_turn(SID, now=T0)
    (g,) = ledger.summary(now=T0)["agents"]
    self.assertEqual((g["sessions"], g["turns"], g["model"]), (1, 2, "opus"))
    self.assertAlmostEqual(g["usd"], 3.0, places=6)

  def switch(self):
    """opus: USD 1.0, 2 turns; then sonnet: USD 0.5, 1 turn, 1 tool."""
    ledger.note_session(SID, now=T0, source="claude", model="opus", usd=1.0)
    ledger.note_turn(SID, now=T0)
    ledger.note_turn(SID, now=T0)
    ledger.note_session(SID, now=T0, model="sonnet", usd=1.0)  # the switch itself costs nothing
    ledger.note_turn(SID, now=T0)
    ledger.note_tool(SID, now=T0)
    ledger.note_session(SID, now=T0, model="sonnet", usd=1.5)

  def test_a_model_switch_splits_the_session_by_what_grew_on_each(self):
    self.switch()
    bm = self.session()["by_model"]
    self.assertEqual((bm["opus"]["usd"], bm["opus"]["turns"]), (1.0, 2))
    self.assertEqual((bm["sonnet"]["usd"], bm["sonnet"]["turns"], bm["sonnet"]["tools"]), (0.5, 1, 1))
    s = ledger.summary(now=T0)
    a = {g["model"]: g for g in s["agents"]}
    self.assertEqual((a["opus"]["sessions"], a["opus"]["turns"]), (1, 2))
    self.assertAlmostEqual(a["opus"]["usd"], 1.0, places=6)
    self.assertEqual((a["sonnet"]["sessions"], a["sonnet"]["turns"]), (1, 1))
    self.assertAlmostEqual(a["sonnet"]["usd"], 0.5, places=6)
    (src,) = s["sources"]
    self.assertEqual((src["sessions"], src["turns"]), (1, 3))
    self.assertAlmostEqual(src["usd"], 1.5, places=6)

  def test_a_switch_on_a_later_day_keeps_the_earlier_days_model(self):
    ledger.note_session(SID, now=T0 - DAY, source="claude", model="opus", usd=2.0)
    ledger.note_session(SID, now=T0, model="haiku", usd=2.25)
    a = {g["model"]: g["usd"] for g in ledger.summary(now=T0)["agents"]}
    self.assertAlmostEqual(a["opus"], 2.0, places=6)
    self.assertAlmostEqual(a["haiku"], 0.25, places=6)

  def raw_day(self, sessions):
    os.makedirs(ledger.ledger_dir(), exist_ok=True)
    with open(os.path.join(ledger.ledger_dir(), "2026-12-09.json"), "w") as f:
      json.dump({"v": 1, "day": "2026-12-09", "sessions": sessions, "calls": []}, f)

  def test_an_entry_without_buckets_counts_for_its_model(self):
    self.raw_day({SID: {"source": "claude", "model": "opus", "usd": 2.0, "turns": 3}})
    (g,) = ledger.summary(now=T0)["agents"]
    self.assertEqual((g["model"], g["turns"], g["sessions"]), ("opus", 3, 1))
    self.assertAlmostEqual(g["usd"], 2.0, places=6)

  def test_buckets_from_disk_are_cleaned_and_never_exceed_the_entry(self):
    self.raw_day({SID: {"source": "claude", "model": "opus", "usd": 2.0, "by_model": {
      "sonnet": {"usd": 5.0, "prompt": "secret", "turns": -3}, "bad model!": {"usd": 1.0},
      "haiku": "junk"}}})
    e = ledger._load_day("2026-12-09")["sessions"][SID]
    self.assertEqual(e["by_model"], {"sonnet": {"usd": 5.0, "turns": 0}})
    a = {g["model"]: g["usd"] for g in ledger.summary(now=T0)["agents"]}
    self.assertEqual(a, {"sonnet": 2.0})  # capped by the entry's own total; nothing left for opus

  def test_a_ninth_model_counts_for_the_entrys_model(self):
    ledger.note_session(SID, now=T0, source="claude", model="m0", usd=0.0)
    for i in range(1, 10):
      ledger.note_session(SID, now=T0, model="m%d" % i, usd=float(i))
    e = self.session()
    self.assertEqual(len(e["by_model"]), ledger.MAX_MODELS)
    self.assertNotIn("m9", e["by_model"])
    a = {g["model"]: g["usd"] for g in ledger.summary(now=T0)["agents"]}
    self.assertNotIn("m8", a)  # m0 to m7 hold the buckets; m8 and m9 grew past them
    self.assertAlmostEqual(a["m9"], 2.0, places=6)
    self.assertAlmostEqual(sum(a.values()), 9.0, places=6)

  def test_estimator_by_model(self):
    self.seed()
    e = ledger.summary(now=T0, cap=0.05)["estimator"]
    self.assertEqual(e["cap"], 0.05)
    self.assertAlmostEqual(e["today_usd"], 0.006, places=6)
    self.assertAlmostEqual(e["month_usd"], 0.007, places=6)
    m = {g["model"]: g for g in e["models"]}
    h = m["haiku"]
    self.assertEqual((h["calls"], h["failed"]), (2, 1))
    self.assertAlmostEqual(h["usd_per_call"], 0.003, places=6)
    self.assertEqual(h["avg_ms"], 900)
    self.assertEqual(h["plan"], 1)
    self.assertEqual(h["grade"], 1)
    d = m["deepseek/deepseek-v4.1-flash"]
    self.assertEqual(d["calls"], 1)
    self.assertEqual(d["avg_ms"], 2100)

  def test_an_empty_ledger_summarises_to_nothing(self):
    s = ledger.summary(now=T0)
    self.assertEqual(s["agents"], [])
    self.assertEqual(s["estimator"]["models"], [])
    self.assertEqual(s["estimator"]["today_usd"], 0.0)
    self.assertIsNone(s["estimator"]["cap"])
    self.assertEqual(sum(d["agent_usd"] for d in s["days"]), 0)


class TimingTest(Case):
  def test_a_note_is_cheap(self):
    ledger.note_turn(SID, now=T0)
    times = []
    for _ in range(300):
      t = time.perf_counter()
      ledger.note_turn(SID, now=T0)
      times.append(time.perf_counter() - t)
    med = statistics.median(times) * 1000
    print("note_turn median %.2f ms, max %.2f ms" % (med, max(times) * 1000), file=sys.stderr)
    self.assertLess(med, 5.0)

  def test_an_unchanged_session_note_is_cheap(self):
    ledger.note_session(SID, now=T0, usd=1.0, tokens_out=5, model="opus", source="claude")
    times = []
    for _ in range(300):
      t = time.perf_counter()
      ledger.note_session(SID, now=T0, usd=1.0, tokens_out=5, model="opus", source="claude")
      times.append(time.perf_counter() - t)
    med = statistics.median(times) * 1000
    print("note_session no-op median %.2f ms" % med, file=sys.stderr)
    self.assertLess(med, 5.0)


if __name__ == "__main__":
  unittest.main()
