import calendar
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import statistics
import stat
import tempfile
import threading
import time
import unittest
from unittest import mock

from swarmdeck import ledger, prinfo, statusfeed, store
from swarmdeck.ui import app

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures", "claude")
SID = "00000000-0000-4000-8000-000000000001"
NOW = 1796789000.0
DAY = time.strftime("%Y-%m-%d", time.localtime(NOW))
SID2 = "00000000-0000-4000-8000-000000000002"


def DAY_OF(now):
  return time.strftime("%Y-%m-%d", time.localtime(now))


def fixture(name):
  with open(os.path.join(FIX, name), "r", encoding="utf-8") as f:
    return json.load(f)


def record(sid=SID, **kw):
  r = {"id": sid, "state": "running", "ts": NOW - 5, "state_since": NOW - 5,
       "pane": "%1", "window": "@1", "label": "title"}
  r.update(kw)
  return r


class Case(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest-sf")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.root = os.path.join(self.tmp, "state")
    p = mock.patch.dict(os.environ, {"SWD_STATE_DIR": self.root,
                                     "SWD_CONFIG": os.path.join(self.tmp, "swd.conf")})
    p.start()
    self.addCleanup(p.stop)
    self.spawned = []
    sp = mock.patch.object(prinfo, "spawn", self.spawned.append)
    sp.start()
    self.addCleanup(sp.stop)

  def facts_path(self):
    return os.path.join(self.root, "facts.json")

  def raw(self):
    with open(self.facts_path(), "r", encoding="utf-8") as f:
      return json.load(f)

  def ingest(self, payload, **kw):
    statusfeed.ingest(payload, kw.pop("env", {}), now=kw.pop("now", NOW))


class MappingTest(Case):
  def test_full_payload_maps_to_the_record(self):
    store.save(record())
    self.ingest(fixture("statusline_full.json"))
    r = store.load(SID)
    self.assertEqual(r["model"], "haiku")
    self.assertEqual(r["effort"], "medium")
    self.assertEqual(r["context"], 9)
    self.assertEqual(r["tokens_in"], 37087)
    self.assertEqual(r["tokens_out"], 4)
    self.assertNotIn("pr", r)
    self.assertEqual(r["state"], "running")
    self.assertEqual(r["ts"], NOW - 5)
    self.assertEqual(r["label"], "title")

  def test_full_payload_maps_to_the_facts(self):
    store.save(record())
    self.ingest(fixture("statusline_full.json"))
    d = self.raw()
    self.assertEqual(d["limits"]["h5"], {"pct": 53, "resets_at": 1796800800})
    self.assertEqual(d["limits"]["wk"], {"pct": 41, "resets_at": 1797228000})
    self.assertEqual(d["cache"][SID], {"expires": 1796789970, "hit": 0})
    self.assertNotIn("usage", d)
    self.assertNotIn("cost", d)

  def test_early_payload_writes_nothing_it_does_not_know(self):
    store.save(record(context=40, effort="high"))
    self.ingest(fixture("statusline_start.json"))
    r = store.load(SID)
    self.assertEqual(r["model"], "haiku")
    self.assertEqual(r["effort"], "medium")
    self.assertNotIn("context", r)
    self.assertNotIn("tokens_in", r)
    self.assertFalse(os.path.exists(self.facts_path()) and "limits" in self.raw())

  def test_limits_without_context(self):
    store.save(record())
    self.ingest(fixture("statusline_limits.json"))
    self.assertEqual(self.raw()["limits"]["h5"]["pct"], 52)
    self.assertNotIn(SID, self.raw().get("cache", {}))
    self.assertNotIn("context", store.load(SID))

  def test_pr_number_comes_from_the_payload_and_goes_when_it_does(self):
    store.save(record())
    p = fixture("statusline_full.json")
    p["pr"] = {"number": 2044, "url": "https://example.invalid/pull/2044", "review_state": "pending"}
    self.ingest(p)
    self.assertEqual(store.load(SID)["pr"], 2044)
    del p["pr"]
    self.ingest(p)
    self.assertNotIn("pr", store.load(SID))

  def test_pr_url_is_kept_and_its_title_fetched_once_per_refresh(self):
    store.save(record())
    p = fixture("statusline_full.json")
    url = "https://github.com/o/r/pull/2044"
    p["pr"] = {"number": 2044, "url": url}
    self.ingest(p)
    r = store.load(SID)
    self.assertEqual((r["pr_url"], r["pr_title_url"], r["pr_title_at"]), (url, url, NOW))
    self.assertEqual(self.spawned, [SID])
    self.ingest(p, now=NOW + 60)
    self.assertEqual(self.spawned, [SID])
    self.ingest(p, now=NOW + prinfo.REFRESH)
    self.assertEqual(self.spawned, [SID, SID])
    p["pr"] = {"number": 2045, "url": url[:-4] + "2045"}
    self.ingest(p, now=NOW + prinfo.REFRESH + 1)
    self.assertEqual(len(self.spawned), 3)

  def test_pr_url_goes_with_the_pr_but_its_keys_stay(self):
    store.save(record(pr_jira=["AB-1933"]))
    p = fixture("statusline_full.json")
    p["pr"] = {"number": 2044, "url": "https://github.com/o/r/pull/2044"}
    self.ingest(p)
    del p["pr"]
    self.ingest(p, now=NOW + 1)
    r = store.load(SID)
    self.assertNotIn("pr_url", r)
    self.assertEqual(r["pr_jira"], ["AB-1933"])

  def test_no_fetch_without_gh_or_a_usable_url(self):
    store.save(record())
    p = fixture("statusline_full.json")
    with mock.patch.dict(os.environ, {"SWD_GH": ""}), mock.patch("shutil.which", return_value=None):
      p["pr"] = {"number": 2044, "url": "https://github.com/o/r/pull/2044"}
      self.ingest(p)
    self.assertNotIn("pr_title_url", store.load(SID))
    for bad in ("http://x/pull/1", "https://x/pull/1 2", 5, "https://" + "x" * 400):
      p["pr"] = {"number": 2044, "url": bad}
      self.ingest(p, now=NOW + 5)
      self.assertNotIn("pr_url", store.load(SID))
    self.assertEqual(self.spawned, [])

  def test_bad_pr_is_ignored(self):
    store.save(record())
    for bad in ({"number": "12"}, {"number": -1}, {"number": True}, {"number": 1.5}, "x", [], {}):
      p = fixture("statusline_full.json")
      p["pr"] = bad
      self.ingest(p)
      self.assertNotIn("pr", store.load(SID), bad)

  def test_model_family_names(self):
    store.save(record())
    for payload, want in (({"display_name": "Opus 5.5 (1M context)"}, "opus"),
                          ({"id": "claude-sonnet-4-6"}, "sonnet"),
                          ({"display_name": "Mystery"}, "mystery"),
                          ({"id": "x" * 200}, "mystery")):
      p = {"session_id": SID, "model": payload}
      self.ingest(p)
      self.assertEqual(store.load(SID).get("model"), want, payload)

  def test_effort_goes_when_the_payload_has_none(self):
    store.save(record(effort="high"))
    p = fixture("statusline_full.json")
    del p["effort"]
    self.ingest(p)
    self.assertNotIn("effort", store.load(SID))

  def test_context_is_rounded_to_a_whole_percent(self):
    store.save(record())
    p = fixture("statusline_full.json")
    p["context_window"]["used_percentage"] = 47.6
    self.ingest(p)
    self.assertEqual(store.load(SID)["context"], 48)


class AgentScopeTest(Case):
  def test_unknown_session_creates_nothing_but_still_feeds_the_globals(self):
    self.ingest(fixture("statusline_full.json"))
    self.assertEqual(store.load_all(), [])
    self.assertFalse(os.path.isdir(store.agents_dir()) and os.listdir(store.agents_dir()))
    d = self.raw()
    self.assertEqual(d["limits"]["h5"]["pct"], 53)
    self.assertNotIn(SID, d.get("cache", {}))

  def test_a_gone_tombstone_is_left_alone(self):
    store.save(record(state="gone"))
    self.ingest(fixture("statusline_full.json"))
    r = store.load(SID)
    self.assertEqual(r["state"], "gone")
    self.assertNotIn("model", r)

  def test_estimator_runs_are_ignored(self):
    store.save(record())
    self.ingest(fixture("statusline_full.json"), env={"SWD_ESTIMATOR": "1"})
    self.assertNotIn("model", store.load(SID))
    self.assertFalse(os.path.exists(self.facts_path()))

  def test_cache_off_removes_the_entry(self):
    store.save(record())
    p = fixture("statusline_full.json")
    self.ingest(p)
    self.assertIn(SID, self.raw()["cache"])
    p["prompt_cache"]["caching_observed"] = False
    self.ingest(p)
    self.assertNotIn(SID, self.raw().get("cache", {}))

  def test_a_cold_cache_has_expires_zero(self):
    store.save(record())
    p = fixture("statusline_full.json")
    p["prompt_cache"].update(warm=False, hit_ratio=0.884)
    self.ingest(p)
    self.assertEqual(self.raw()["cache"][SID], {"expires": 0, "hit": 88})


class ChangeOnlyTest(Case):
  def test_an_unchanged_payload_writes_nothing(self):
    store.save(record())
    p = fixture("statusline_full.json")
    self.ingest(p)
    with mock.patch.object(os, "replace", wraps=os.replace) as rep:
      self.ingest(p)
      self.ingest(p)
    self.assertEqual(rep.call_count, 0)

  def test_a_changed_field_writes_that_store_only(self):
    store.save(record())
    p = fixture("statusline_full.json")
    self.ingest(p)
    p["context_window"]["used_percentage"] = 12
    with mock.patch.object(os, "replace", wraps=os.replace) as rep:
      self.ingest(p)
    self.assertEqual(rep.call_count, 1)
    self.assertEqual(store.load(SID)["context"], 12)

  def test_a_changed_cache_expiry_writes_the_facts(self):
    store.save(record())
    p = fixture("statusline_full.json")
    self.ingest(p)
    p["prompt_cache"]["expires_at"] += 60
    with mock.patch.object(os, "replace", wraps=os.replace) as rep:
      self.ingest(p)
    self.assertEqual(rep.call_count, 1)
    self.assertEqual(self.raw()["cache"][SID]["expires"], 1796790030)


class GarbageTest(Case):
  def test_garbage_never_raises_and_changes_nothing(self):
    store.save(record(model="opus"))
    bad = [None, [], "x", 5, 1.5, True, {}, {"session_id": 5}, {"session_id": ""},
           {"session_id": SID, "model": "str", "context_window": [], "cost": 3,
            "rate_limits": "x", "prompt_cache": 7, "effort": [], "pr": 1},
           {"session_id": SID, "rate_limits": {"five_hour": {"used_percentage": "a"}}},
           {"session_id": SID, "rate_limits": {"five_hour": {"used_percentage": float("nan")}}},
           {"session_id": SID, "rate_limits": {"five_hour": {"used_percentage": 1e999,
                                                             "resets_at": -1e999}}},
           {"session_id": SID, "context_window": {"used_percentage": float("inf")}},
           {"session_id": SID, "cost": {"total_cost_usd": float("nan")}},
           {"session_id": SID, "cost": {"total_cost_usd": -4}},
           {"session_id": SID, "prompt_cache": {"caching_observed": True, "expires_at": "soon",
                                                "hit_ratio": [], "warm": True}},
           {"session_id": SID, "transcript_path": 5},
           {"session_id": SID, "transcript_path": self.tmp},
           {"session_id": "a/../../b" * 40}]
    for p in bad:
      self.ingest(p)
    statusfeed.ingest(None, None)
    statusfeed.ingest({"session_id": SID}, None, now=NOW)
    self.assertEqual(store.load(SID)["model"], "opus")
    if os.path.exists(self.facts_path()):
      d = self.raw()
      self.assertNotIn("limits", d)
      self.assertEqual(d.get("usage", {}), {})

  def test_a_corrupt_facts_file_is_replaced(self):
    os.makedirs(self.root)
    with open(self.facts_path(), "w") as f:
      f.write("{not json")
    self.ingest(fixture("statusline_full.json"))
    self.assertEqual(self.raw()["limits"]["h5"]["pct"], 53)

  def test_a_facts_file_of_the_wrong_shape_is_replaced(self):
    os.makedirs(self.root)
    with open(self.facts_path(), "w") as f:
      json.dump({"limits": 5, "cache": [], "usage": "x", "cost": None}, f)
    store.save(record())
    self.ingest(fixture("statusline_full.json"))
    d = self.raw()
    self.assertEqual(d["limits"]["h5"]["pct"], 53)
    self.assertIn(SID, d["cache"])


class FactsBoundsTest(Case):
  def test_file_is_private_and_atomic(self):
    self.ingest(fixture("statusline_full.json"))
    self.assertEqual(stat.S_IMODE(os.stat(self.facts_path()).st_mode), 0o600)
    leftovers = [n for n in os.listdir(self.root) if n.endswith(".tmp")]
    self.assertEqual(leftovers, [])

  def test_many_sessions_stay_bounded(self):
    for i in range(120):
      sid = "s%03d" % i
      store.save(record(sid))
      p = fixture("statusline_full.json")
      p["session_id"] = sid
      p["cost"]["total_cost_usd"] = 0.01 * i
      self.ingest(p)
      p["cost"]["total_cost_usd"] = 0.01 * i + 0.5
      self.ingest(p)
    d = self.raw()
    self.assertLessEqual(len(d["cache"]), statusfeed.MAX_CACHE)
    self.assertLess(os.path.getsize(self.facts_path()), 16 * 1024)

  def spend(self, steps, sid=SID, base=NOW):
    p = fixture("statusline_full.json")
    p["session_id"] = sid
    for i, (cost, ms) in enumerate(steps):
      p["cost"]["total_cost_usd"] = cost
      p["cost"]["total_duration_ms"] = ms
      self.ingest(p, now=base + i)

  def agent_today(self, now=NOW):
    return ledger.spent_today("agent", now=now)

  def test_a_late_payload_with_a_lower_duration_still_counts_the_growth(self):
    self.spend(((0.0, 1000), (1.05, 2000), (1.00, 1500), (1.10, 3000)))
    self.assertAlmostEqual(self.agent_today(NOW + 10), 1.10, 6)

  def test_a_cost_drop_is_not_a_reset(self):
    self.spend(((0.0, 1000), (2.0, 2000), (0.1, 3000)))
    self.assertAlmostEqual(self.agent_today(NOW + 10), 2.0, 6)

  def test_a_resumed_session_counts_its_growth_past_the_old_total(self):
    self.spend(((1.0, 1000), (3.0, 2000), (0.5, 100), (4.0, 200)))
    self.assertAlmostEqual(self.agent_today(NOW + 10), 3.0, 6)


class LimitsFreshnessTest(Case):
  def limits(self, h5=None, wk=None):
    p = {"session_id": SID, "rate_limits": {}}
    for win, v in (("five_hour", h5), ("seven_day", wk)):
      if v:
        p["rate_limits"][win] = {"used_percentage": v[0], "resets_at": v[1]}
    self.ingest(p)

  def test_an_idle_session_cannot_lower_the_pct_of_the_same_window(self):
    self.limits(h5=(80, 1796800800))
    self.limits(h5=(10, 1796800800))
    self.assertEqual(self.raw()["limits"]["h5"], {"pct": 80, "resets_at": 1796800800})

  def test_the_same_window_takes_the_higher_pct(self):
    self.limits(h5=(10, 1796800800))
    self.limits(h5=(30, 1796800800))
    self.assertEqual(self.raw()["limits"]["h5"]["pct"], 30)

  def test_an_older_window_is_ignored(self):
    self.limits(h5=(5, 1796800800))
    self.limits(h5=(90, 1796790000))
    self.assertEqual(self.raw()["limits"]["h5"], {"pct": 5, "resets_at": 1796800800})

  def test_a_newer_window_replaces(self):
    self.limits(h5=(80, 1796800800))
    self.limits(h5=(3, 1796804400))
    self.assertEqual(self.raw()["limits"]["h5"], {"pct": 3, "resets_at": 1796804400})

  def test_a_reset_beyond_the_window_is_treated_as_missing(self):
    self.limits(h5=(80, 1796800800), wk=(40, 1797228000))
    self.limits(h5=(31, 9999999999), wk=(55, int(NOW) + 9 * 86400))
    self.assertEqual(self.raw()["limits"], {"h5": {"pct": 31}, "wk": {"pct": 55}})

  def test_a_stored_reset_beyond_the_window_does_not_block_a_real_one(self):
    os.makedirs(self.root)
    with open(self.facts_path(), "w") as f:
      json.dump({"limits": {"h5": {"pct": 31, "resets_at": 9999999999},
                            "wk": {"pct": 55, "resets_at": 9999999999}}}, f)
    self.limits(h5=(12, 1796800800), wk=(60, 1797228000))
    self.assertEqual(self.raw()["limits"], {"h5": {"pct": 12, "resets_at": 1796800800},
                                            "wk": {"pct": 60, "resets_at": 1797228000}})

  def test_each_window_is_judged_on_its_own(self):
    self.limits(h5=(80, 1796800800), wk=(40, 1797228000))
    self.limits(h5=(10, 1796790000), wk=(41, 1797314400))
    self.assertEqual(self.raw()["limits"]["h5"], {"pct": 80, "resets_at": 1796800800})
    self.assertEqual(self.raw()["limits"]["wk"], {"pct": 41, "resets_at": 1797314400})


class TranscriptTest(Case):
  def line(self, i, o, cw=0, cr=0, mid=None):
    m = {"usage": {"input_tokens": i, "output_tokens": o,
                   "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr}}
    if mid:
      m["id"] = mid
    return json.dumps({"type": "assistant", "message": m}) + "\n"

  def setUp(self):
    Case.setUp(self)
    self.tx = os.path.join(self.tmp, "t.jsonl")
    store.save(record())

  def payload(self):
    p = fixture("statusline_full.json")
    p["transcript_path"] = self.tx
    return p

  def test_session_totals_are_summed_from_the_transcript(self):
    with open(self.tx, "w") as f:
      f.write(self.line(2, 10, 1000, 500))
      f.write(json.dumps({"type": "user", "message": {"content": "hi"}}) + "\n")
      f.write(self.line(3, 20, 0, 1500))
    self.ingest(self.payload())
    r = store.load(SID)
    self.assertEqual((r["tokens_in"], r["tokens_out"]), (1502 + 1503, 30))

  def test_later_ingests_read_only_the_new_lines(self):
    with open(self.tx, "w") as f:
      f.write(self.line(1, 1))
    self.ingest(self.payload())
    with open(self.tx, "a") as f:
      f.write(self.line(2, 5))
    self.ingest(self.payload())
    r = store.load(SID)
    self.assertEqual((r["tokens_in"], r["tokens_out"]), (3, 6))
    with mock.patch.object(statusfeed, "_scan", wraps=statusfeed._scan) as scan:
      self.ingest(self.payload())
    self.assertEqual(scan.call_count, 1)
    self.assertEqual(store.load(SID)["tokens_in"], 3)

  def test_a_half_written_line_waits_for_its_newline(self):
    with open(self.tx, "w") as f:
      f.write(self.line(1, 1))
      f.write(self.line(9, 9)[:20])
    self.ingest(self.payload())
    self.assertEqual(store.load(SID)["tokens_in"], 1)
    with open(self.tx, "w") as f:
      f.write(self.line(1, 1) + self.line(9, 9))
    self.ingest(self.payload())
    self.assertEqual(store.load(SID)["tokens_in"], 10)

  def test_a_shrunk_transcript_starts_again(self):
    with open(self.tx, "w") as f:
      f.write(self.line(100, 100) * 3)
    self.ingest(self.payload())
    with open(self.tx, "w") as f:
      f.write(self.line(7, 8))
    self.ingest(self.payload())
    r = store.load(SID)
    self.assertEqual((r["tokens_in"], r["tokens_out"]), (7, 8))

  def test_a_missing_transcript_falls_back_to_the_payload(self):
    self.ingest(self.payload())
    r = store.load(SID)
    self.assertEqual((r["tokens_in"], r["tokens_out"]), (37087, 4))

  def test_junk_lines_are_skipped(self):
    with open(self.tx, "wb") as f:
      f.write(b"not json \"usage\"\n\xff\xfe\n")
      f.write(self.line(4, 4).encode())
      f.write(b'{"message": {"usage": {"input_tokens": "x", "output_tokens": null}}}\n')
    self.ingest(self.payload())
    r = store.load(SID)
    self.assertEqual((r["tokens_in"], r["tokens_out"]), (4, 4))

  def totals(self):
    r = store.load(SID)
    return r.get("tokens_in"), r.get("tokens_out")

  def test_lines_sharing_a_message_id_count_once(self):
    with open(self.tx, "w") as f:
      f.write(self.line(5, 7, mid="m1") * 3)
      f.write(self.line(2, 3, mid="m2"))
      f.write(self.line(2, 3, mid="m2"))
      f.write(self.line(1, 1))
      f.write(self.line(1, 1))
    self.ingest(self.payload())
    self.assertEqual(self.totals(), (5 + 2 + 2, 7 + 3 + 2))

  def test_the_message_id_dedupe_survives_the_incremental_offset(self):
    with open(self.tx, "w") as f:
      f.write(self.line(5, 7, mid="m1"))
    self.ingest(self.payload())
    with open(self.tx, "a") as f:
      f.write(self.line(5, 7, mid="m1"))
      f.write(self.line(5, 7, mid="m1"))
      f.write(self.line(2, 3, mid="m2"))
    self.ingest(self.payload())
    self.assertEqual(self.totals(), (7, 10))
    with open(self.tx, "a") as f:
      f.write(self.line(2, 3, mid="m2"))
    self.ingest(self.payload())
    self.assertEqual(self.totals(), (7, 10))

  def test_tok_src_holds_a_hash_of_the_path_not_the_path(self):
    with open(self.tx, "w") as f:
      f.write(self.line(1, 1, mid="m1"))
    self.ingest(self.payload())
    src = store.load(SID)["tok_src"]
    self.assertEqual(src[0], hashlib.sha1(self.tx.encode()).hexdigest())
    self.assertNotIn(self.tx, json.dumps(src))
    self.assertNotIn(os.path.basename(self.tx), json.dumps(src))

  def test_a_replaced_transcript_with_a_new_inode_starts_again(self):
    with open(self.tx, "w") as f:
      f.write(self.line(100, 100) * 2)
    self.ingest(self.payload())
    new = self.tx + ".new"
    with open(new, "w") as f:
      f.write(self.line(7, 8) * 5)
    os.replace(new, self.tx)
    self.ingest(self.payload())
    self.assertEqual(self.totals(), (35, 40))

  def test_a_same_size_rewrite_with_a_new_mtime_starts_again(self):
    with open(self.tx, "w") as f:
      f.write(self.line(11, 11, mid="a"))
    st = os.stat(self.tx)
    self.ingest(self.payload())
    with open(self.tx, "w") as f:
      f.write(self.line(22, 22, mid="b"))
    self.assertEqual(os.stat(self.tx).st_size, st.st_size)
    os.utime(self.tx, ns=(st.st_atime_ns, st.st_mtime_ns + 5 * 10 ** 9))
    self.ingest(self.payload())
    self.assertEqual(self.totals(), (22, 22))

  def test_a_changed_transcript_path_restarts_the_totals(self):
    with open(self.tx, "w") as f:
      f.write(self.line(100, 100) * 3)
    self.ingest(self.payload())
    other = os.path.join(self.tmp, "other.jsonl")
    with open(other, "w") as f:
      f.write(self.line(2, 3) * 4 + self.line(1, 1))
    p = self.payload()
    p["transcript_path"] = other
    self.ingest(p)
    self.assertEqual(self.totals(), (9, 13))
    self.assertEqual(store.load(SID)["tok_src"][0], hashlib.sha1(other.encode()).hexdigest())

  def test_one_ingest_reads_a_bounded_chunk(self):
    with mock.patch.object(statusfeed, "MAX_CHUNK", 400):
      with open(self.tx, "w") as f:
        f.write(self.line(1, 1) * 20)
      self.ingest(self.payload())
      first = store.load(SID)["tokens_in"]
      self.assertLess(first, 20)
      for _ in range(40):
        self.ingest(self.payload())
    self.assertEqual(store.load(SID)["tokens_in"], 20)


class HygieneTest(Case):
  def aged(self, name, secs):
    path = os.path.join(self.root, name)
    with open(path, "w") as f:
      f.write("{}")
    t = time.time() - secs
    os.utime(path, (t, t))
    return path

  def test_stale_temp_files_are_swept_before_a_write(self):
    os.makedirs(self.root)
    stale = self.aged(".facts.aaaaaaaaaaaa.tmp", 120)
    fresh = self.aged(".facts.bbbbbbbbbbbb.tmp", 5)
    other = self.aged("other.tmp", 120)
    self.ingest(fixture("statusline_full.json"))
    self.assertFalse(os.path.exists(stale))
    self.assertTrue(os.path.exists(fresh))
    self.assertTrue(os.path.exists(other))
    self.assertTrue(os.path.exists(self.facts_path()))

  def test_nothing_is_swept_when_nothing_is_written(self):
    os.makedirs(self.root)
    stale = self.aged(".facts.aaaaaaaaaaaa.tmp", 120)
    self.ingest({"session_id": SID})
    self.assertTrue(os.path.exists(stale))

  def hold(self):
    os.makedirs(self.root, exist_ok=True)
    fd = os.open(os.path.join(self.root, ".facts.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    self.addCleanup(lambda: os.close(fd) if fd is not None else None)
    return fd

  def test_a_held_lock_is_given_up_on_quickly_and_silently(self):
    fd = self.hold()
    safety = threading.Timer(3, fcntl.flock, (fd, fcntl.LOCK_UN))
    safety.daemon = True
    safety.start()
    self.addCleanup(safety.cancel)
    t = time.perf_counter()
    self.ingest(fixture("statusline_full.json"))
    took = time.perf_counter() - t
    self.assertLess(took, 1.5)
    self.assertGreater(took, 0.1)
    self.assertFalse(os.path.exists(self.facts_path()))

  def test_a_lock_freed_within_the_retry_window_is_taken(self):
    fd = self.hold()
    timer = threading.Timer(0.06, fcntl.flock, (fd, fcntl.LOCK_UN))
    timer.start()
    self.addCleanup(timer.cancel)
    self.ingest(fixture("statusline_full.json"))
    timer.join(30)
    self.assertEqual(self.raw()["limits"]["h5"]["pct"], 53)

  def test_the_week_list_survives_a_short_day(self):
    old = os.environ.get("TZ")
    self.addCleanup(self.set_tz, old)
    self.set_tz("Europe/London")
    if time.strftime("%Z", time.localtime(0)) not in ("GMT", "BST"):
      self.skipTest("no tz database")
    # 00:30 BST on 01 Apr 2024; 31 Mar 2024 was the 23 hour day
    now = calendar.timegm((2024, 3, 31, 23, 30, 0))
    for at, usd in ((calendar.timegm((2024, 3, 26, 12, 0, 0)), 7.0),
                    (calendar.timegm((2024, 3, 29, 12, 0, 0)), 3.0),
                    (calendar.timegm((2024, 3, 30, 12, 0, 0)), 2.0),
                    (calendar.timegm((2024, 3, 31, 12, 0, 0)), 1.0),
                    (calendar.timegm((2024, 3, 31, 23, 10, 0)), 4.0)):
      ledger.note_session("d%d" % at, now=at, usd=usd)
    self.assertEqual(statusfeed.facts(now=now)["usage_7d"], [7.0, 0, 0, 3.0, 2.0, 1.0, 4.0])

  @staticmethod
  def set_tz(tz):
    if tz is None:
      os.environ.pop("TZ", None)
    else:
      os.environ["TZ"] = tz
    time.tzset()


class ConcurrencyTest(Case):
  CODE = """
import sys
from swarmdeck import statusfeed
ks = range(int(sys.argv[1]), 61, 2)
for k in ks:
  statusfeed.ingest({"session_id": "%s", "cost": {"total_cost_usd": k * 0.25,
                     "total_duration_ms": k * 1000}}, {}, now=%r)
""" % (SID, NOW)

  def test_two_processes_on_one_session_give_exactly_the_true_spend(self):
    self.ingest({"session_id": SID, "cost": {"total_cost_usd": 0.0, "total_duration_ms": 0}})
    env = dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(HERE)))
    procs = [subprocess.Popen([sys.executable, "-c", self.CODE, str(start)], env=env)
             for start in (1, 2)]
    for pr in procs:
      self.assertEqual(pr.wait(timeout=60), 0)
    self.assertEqual(ledger.spent_today("agent", now=NOW), 15.0)
    self.assertEqual([n for n in os.listdir(self.root) if n.endswith(".tmp")], [])


class LedgerFeedTest(Case):
  def led(self, sid=SID, now=NOW):
    path = os.path.join(self.root, "ledger", DAY_OF(now) + ".json")
    with open(path, "r") as f:
      return json.load(f)["sessions"][sid]

  def pay(self, cost, ms, sid=SID, **kw):
    p = fixture("statusline_full.json")
    p["session_id"] = sid
    p["cost"] = {"total_cost_usd": cost, "total_duration_ms": ms}
    p.update(kw)
    return p

  def test_a_session_feeds_model_source_and_spend(self):
    store.save(record())
    self.ingest(self.pay(0.0, 0))
    self.ingest(self.pay(0.5, 1000), now=NOW + 1)
    s = self.led(now=NOW + 1)
    self.assertEqual((s["source"], s["model"]), ("claude", "haiku"))
    self.assertAlmostEqual(s["usd"], 0.5, 6)

  def test_the_first_sighting_is_a_baseline_like_the_header_usage(self):
    store.save(record())
    self.ingest(self.pay(4.2, 1000))
    self.assertEqual(self.led()["usd"], 0)
    self.ingest(self.pay(4.25, 2000), now=NOW + 1)
    self.assertAlmostEqual(self.led(now=NOW + 1)["usd"], 0.05, 6)

  def test_the_header_and_stats_agree_for_every_session(self):
    store.save(record())
    for sid, steps in ((SID, ((0, 0), (1.0, 10), (0.4, 5), (2.5, 20))),
                       (SID2, ((0.2, 0), (0.7, 10)))):
      for cost, ms in steps:
        self.ingest(self.pay(cost, ms, sid=sid))
    self.assertAlmostEqual(ledger.spent_today("agent", now=NOW), 3.0, 6)
    self.assertAlmostEqual(statusfeed.facts(now=NOW)["usage_7d"][-1], 3.0, 6)

  def agree(self, now=NOW):
    """The header figure for today and the `swd stats` figure; they must be one number."""
    head = statusfeed.facts(now=now).get("usage_7d", [0])[-1]
    stats = ledger.summary(now=now)["days"][-1]["agent_usd"]
    self.assertAlmostEqual(head, stats, 6)
    return stats

  def test_a_late_payload_with_a_lower_duration_gives_one_figure(self):
    for cost, ms in ((1, 100), (2, 200), (3, 50)):
      self.ingest(self.pay(cost, ms))
    self.assertAlmostEqual(self.agree(), 2.0, 6)

  def test_an_evicted_session_gives_one_figure(self):
    for n in range(40):
      self.ingest(self.pay(1.0, 1, sid="s%d" % n))
    self.ingest(self.pay(3.0, 5, sid="s0"), now=NOW + 1)
    self.assertAlmostEqual(self.agree(NOW + 1), 2.0, 6)

  def test_the_facts_file_holds_no_spend(self):
    self.ingest(self.pay(0.0, 0))
    self.ingest(self.pay(0.5, 1000), now=NOW + 1)
    d = self.raw()
    self.assertNotIn("usage", d)
    self.assertNotIn("cost", d)

  def test_an_old_facts_file_with_usage_and_cost_is_tolerated_and_not_trusted(self):
    os.makedirs(self.root)
    with open(self.facts_path(), "w") as f:
      json.dump({"usage": {DAY: 9.0}, "cost": {SID: [1.0, 5]},
                 "limits": {"h5": {"pct": 12, "resets_at": int(NOW) + 3600}}}, f)
    out = statusfeed.facts(now=NOW)
    self.assertNotIn("usage_7d", out)
    self.assertEqual(out["limits"]["h5"]["pct"], 12)
    self.ingest(self.pay(0.0, 0))
    self.ingest(self.pay(0.5, 1000), now=NOW + 1)
    self.assertAlmostEqual(statusfeed.facts(now=NOW + 1)["usage_7d"][-1], 0.5, 6)

  def test_a_session_without_an_agent_record_still_counts_spend_but_has_no_tokens(self):
    self.ingest(self.pay(0.0, 0))
    self.ingest(self.pay(0.3, 10), now=NOW + 1)
    s = self.led(now=NOW + 1)
    self.assertAlmostEqual(s["usd"], 0.3, 6)
    self.assertNotIn("tokens_out", s)

  def test_tokens_come_split_from_the_transcript(self):
    store.save(record())
    tx = os.path.join(self.tmp, "t.jsonl")
    with open(tx, "w") as f:
      for i, o, cw, cr in ((2, 10, 1000, 500), (3, 20, 0, 1500)):
        f.write(json.dumps({"type": "assistant", "message": {"usage": {
          "input_tokens": i, "output_tokens": o, "cache_creation_input_tokens": cw,
          "cache_read_input_tokens": cr}}}) + "\n")
    self.ingest(self.pay(0.0, 0, transcript_path=tx))
    s = self.led()
    self.assertEqual((s["tokens_in"], s["tokens_out"], s["cache_read"], s["cache_write"]),
                     (0, 0, 0, 0))  # first sighting: a baseline
    with open(tx, "a") as f:
      f.write(json.dumps({"type": "assistant", "message": {"usage": {
        "input_tokens": 4, "output_tokens": 6, "cache_creation_input_tokens": 100,
        "cache_read_input_tokens": 200}}}) + "\n")
    self.ingest(self.pay(0.1, 5, transcript_path=tx), now=NOW + 1)
    s = self.led(now=NOW + 1)
    self.assertEqual((s["tokens_in"], s["tokens_out"], s["cache_read"], s["cache_write"]),
                     (4, 6, 200, 100))
    self.assertEqual(store.load(SID)["tokens_in"], 3309)

  def test_payload_token_totals_without_a_transcript_are_not_fed(self):
    store.save(record())
    for cost, ti, now in ((0.0, 1000, NOW), (0.1, 5000, NOW + 1)):
      p = self.pay(cost, 0)
      p["context_window"] = {"total_input_tokens": ti, "total_output_tokens": 50}
      self.ingest(p, now=now)
    self.assertEqual(store.load(SID)["tokens_in"], 5000)  # the record keeps its own figure
    s = self.led(now=NOW + 1)
    for k in ("tokens_in", "tokens_out", "cache_read", "cache_write"):
      self.assertNotIn(k, s)
    self.assertAlmostEqual(s["usd"], 0.1, 6)

  def test_an_unchanged_payload_writes_nothing_to_the_ledger(self):
    store.save(record())
    p = self.pay(0.5, 1000)
    self.ingest(p)
    with mock.patch.object(os, "replace", wraps=os.replace) as rep:
      self.ingest(p)
    self.assertEqual(rep.call_count, 0)

  def test_estimator_runs_never_reach_the_ledger(self):
    store.save(record())
    self.ingest(self.pay(0.5, 1000), env={"SWD_ESTIMATOR": "1"})
    self.assertFalse(os.path.exists(os.path.join(self.root, "ledger")))

  def test_a_bare_payload_creates_no_ledger(self):
    self.ingest({"session_id": SID, "model": {"display_name": "Haiku"}})
    self.assertFalse(os.path.exists(os.path.join(self.root, "ledger")))

  def test_a_ledger_failure_never_stops_the_facts(self):
    store.save(record())
    with mock.patch.object(ledger, "note_session", side_effect=RuntimeError("boom")):
      self.ingest(self.pay(0.0, 0))
      self.ingest(self.pay(0.5, 1000), now=NOW + 1)
    self.assertEqual(self.raw()["limits"]["h5"]["pct"], 53)

  def test_the_ledger_holds_no_paths_or_prompts(self):
    store.save(record(cwd="/home/devusr/secret-repo"))
    p = self.pay(0.5, 1000, transcript_path="/home/devusr/secret-repo/t.jsonl")
    p["cwd"] = "/home/devusr/secret-repo"
    self.ingest(p)
    self.ingest(self.pay(0.7, 2000, cwd="/home/devusr/secret-repo"), now=NOW + 1)
    d = os.path.join(self.root, "ledger")
    for n in os.listdir(d):
      with open(os.path.join(d, n), "r") as f:
        self.assertNotIn("secret-repo", f.read())


class ReaderTest(Case):
  def test_no_file_no_facts(self):
    self.assertEqual(statusfeed.facts(now=NOW), {})

  def test_limits_with_reset_text(self):
    store.save(record())
    self.ingest(fixture("statusline_full.json"))
    f = statusfeed.facts(now=1796800800 - 7500)
    self.assertEqual(f["limits"]["h5"], {"pct": 53, "reset": "2.1h"})
    self.assertEqual(f["limits"]["wk"]["pct"], 41)
    self.assertRegex(f["limits"]["wk"]["reset"], r"^\d+(\.\d)?d$")

  def test_fmt_left_matches_the_statusline(self):
    for secs, want in ((-5, "<1m"), (59, "<1m"), (60, "1m"), (3599, "59m"), (3600, "1h"),
                       (5400, "1.5h"), (86399, "24h"), (86400, "1d"), (4 * 86400 + 43200, "4.5d")):
      self.assertEqual(statusfeed.fmt_left(secs), want, secs)

  def test_a_reset_beyond_the_window_is_dropped(self):
    os.makedirs(self.root)
    with open(self.facts_path(), "w") as f:
      json.dump({"limits": {"h5": {"pct": 31, "resets_at": 9999999999},
                            "wk": {"pct": 55, "resets_at": int(NOW) + 3 * 86400}}}, f)
    self.assertEqual(statusfeed.facts(now=NOW)["limits"], {"wk": {"pct": 55, "reset": "3d"}})

  def test_a_passed_window_is_dropped(self):
    store.save(record())
    self.ingest(fixture("statusline_full.json"))
    f = statusfeed.facts(now=1796800800 + 1)
    self.assertNotIn("h5", f["limits"])
    self.assertIn("wk", f["limits"])
    self.assertNotIn("limits", statusfeed.facts(now=1797228000 + 1))

  def test_cache_passes_through(self):
    store.save(record())
    self.ingest(fixture("statusline_full.json"))
    self.assertEqual(statusfeed.facts(now=NOW)["cache"][SID], {"expires": 1796789970, "hit": 0})

  def test_usage_is_seven_days_oldest_first_ending_today(self):
    p = fixture("statusline_full.json")
    for n, cost in ((0, 0.0), (0, 1.0), (2, 1.5), (2, 3.5)):
      p["cost"]["total_cost_usd"] = cost
      self.ingest(p, now=NOW + n * 86400 + 1)
    self.assertEqual(statusfeed.facts(now=NOW)["usage_7d"][-1], 1.0)
    f = statusfeed.facts(now=NOW + 3 * 86400)
    self.assertEqual(len(f["usage_7d"]), 7)
    self.assertEqual(f["usage_7d"][-1], 0)
    self.assertAlmostEqual(f["usage_7d"][-2], 2.5, 6)
    self.assertAlmostEqual(f["usage_7d"][-4], 1.0, 6)
    self.assertEqual(f["usage_7d"][0], 0)

  def test_no_spend_no_sparkline(self):
    store.save(record())
    self.ingest(fixture("statusline_full.json"))
    self.assertNotIn("usage_7d", statusfeed.facts(now=NOW))

  def test_a_garbage_file_reads_as_nothing(self):
    os.makedirs(self.root)
    for body in ("{x", "[]", '{"limits": {"h5": {"pct": "x", "resets_at": []}}, "usage": {"d": "x"}}'):
      with open(self.facts_path(), "w") as f:
        f.write(body)
      out = statusfeed.facts(now=NOW)
      self.assertEqual(out.get("limits", {}), {})
      self.assertNotIn("usage_7d", out)


class DashMergeTest(Case):
  def test_the_dashboard_facts_hold_the_feed_and_the_old_keys(self):
    store.save(record(cwd=self.tmp))
    p = fixture("statusline_full.json")
    p["cost"]["total_cost_usd"] = 0.0
    p["rate_limits"]["five_hour"]["resets_at"] = int(time.time()) + 3700
    self.ingest(p, now=time.time())
    p["cost"]["total_cost_usd"] = 0.4
    p["cost"]["total_duration_ms"] += 1000
    self.ingest(p, now=time.time())
    d = app.Dash("popup", tier="nerd")
    d.refresh()
    f = d.facts
    self.assertEqual(f["limits"]["h5"]["pct"], 53)
    self.assertEqual(f["limits"]["h5"]["reset"], "1h")
    self.assertAlmostEqual(f["usage_7d"][-1], 0.4, 6)
    self.assertIn(SID, f["cache"])
    self.assertIn("toggles", f)
    self.assertIn("git", f)

  def test_refresh_sees_a_new_facts_file(self):
    store.save(record())
    d = app.Dash("popup", tier="nerd")
    d.refresh()
    self.assertFalse(d.refresh())
    self.ingest(fixture("statusline_full.json"))
    self.assertTrue(d.refresh())
    self.assertFalse(d.refresh())

  def test_refresh_sees_a_ledger_day_change_without_a_facts_change(self):
    store.save(record())
    ledger.note_session(SID, usd=1.0, baseline=True)
    d = app.Dash("popup", tier="nerd")
    d.refresh()
    self.assertNotIn("usage_7d", d.facts)
    self.assertFalse(d.refresh())
    time.sleep(0.02)  # file times move in kernel ticks, up to 10 ms apart
    ledger.note_session(SID, usd=1.5, baseline=True)
    self.assertTrue(d.refresh())
    self.assertAlmostEqual(d.facts["usage_7d"][-1], 0.5, 6)

  def test_no_facts_file_leaves_the_old_facts(self):
    d = app.Dash("popup", tier="nerd")
    d.refresh()
    self.assertNotIn("limits", d.facts)
    self.assertNotIn("usage_7d", d.facts)
    self.assertIn("toggles", d.facts)


class RunTest(Case):
  def test_run_reads_stdin_and_is_silent(self):
    import io
    store.save(record())
    raw = json.dumps(fixture("statusline_full.json"))
    self.assertEqual(statusfeed.run(io.StringIO(raw)), 0)
    self.assertEqual(store.load(SID)["model"], "haiku")

  def test_the_bars_mcp_count_lands_on_the_record(self):
    import io
    store.save(record())
    raw = json.dumps(fixture("statusline_full.json"))
    self.assertEqual(statusfeed.run(io.StringIO(raw), ["--mcp", "4"]), 0)
    self.assertEqual(store.load(SID)["mcp"], 4)
    statusfeed.run(io.StringIO(raw), ["--mcp", "0"])
    self.assertEqual(store.load(SID)["mcp"], 0)
    statusfeed.run(io.StringIO(raw))  # no count: the last one stays
    self.assertEqual(store.load(SID)["mcp"], 0)

  def test_a_bad_mcp_count_is_ignored(self):
    for argv in (["--mcp"], ["--mcp", "x"], ["--mcp", "-1"], ["--mcp", "1000"], ["--mcp", "\u0663"]):
      self.assertIsNone(statusfeed.mcp_arg(argv), argv)
    self.assertEqual(statusfeed.mcp_arg(["--mcp", "12"]), 12)

  def test_run_survives_junk(self):
    import io
    for raw in ("", "{", "[1]", "null", "\x00\xff", "[" * 100000):
      self.assertEqual(statusfeed.run(io.StringIO(raw)), 0)

  def test_estimator_runs_are_ignored_by_the_env_rule(self):
    store.save(record())
    self.ingest(fixture("statusline_full.json"), env={"SWD_ESTIMATOR": "0"})
    self.assertIn("model", store.load(SID))


class SpeedTest(Case):
  def test_an_ingest_stays_in_a_few_milliseconds(self):
    store.save(record())
    p = fixture("statusline_full.json")
    self.ingest(p)
    times = []
    for i in range(60):
      p["context_window"]["used_percentage"] = i % 90
      t = time.perf_counter()
      self.ingest(p)
      times.append((time.perf_counter() - t) * 1000)
    unchanged = []
    for _ in range(60):
      t = time.perf_counter()
      self.ingest(p)
      unchanged.append((time.perf_counter() - t) * 1000)
    self.assertLess(statistics.median(unchanged), 5)
    self.assertLess(statistics.median(times), 15)


if __name__ == "__main__":
  unittest.main()
