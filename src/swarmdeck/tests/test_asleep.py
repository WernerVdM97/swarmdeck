"""`asleep`: an idle agent whose prompt cache has gone cold.

Worked out from the cache facts like `delegating` and never stored. The rule, every surface
that shows it, and the snowflake that a cold agent has whatever its state.
"""
import json
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

from swarmdeck import cli, emit, integration, render_tmux, rollup, shown, state, statusfeed, store, tmuxio
from swarmdeck.ui import glyphs, layout

from . import tmuxharness as h
from .test_delegating import LsTest as LsBase
from .test_layout import NOW, cell_style, ctx_of, rec as row, text, texts
from .tmuxharness import ServerBase, tmux

ZZZ = "\U000F04B2"
SNOW = "\U000F0717"
COLD = {"1": {"expires": NOW - 60}}


def tearDownModule():
  h.cleanup()


def agent(id, st, ts=100.0, **kw):
  r = {"id": id, "state": st, "ts": ts, "state_since": ts, "pane": "%1", "window": "@1"}
  r.update(kw)
  return r


def eff(st, expires, now=1000, *subs):
  (top,) = state.mark_cold([agent("p", st)], {"p": {"expires": expires}}, now)
  return state.effective_state(top, list(subs))


class RuleTest(unittest.TestCase):
  def test_an_idle_agent_with_a_cold_cache_is_asleep(self):
    for expires in (0, 999, 1000):
      self.assertEqual(eff("idle", expires), "asleep", expires)
    self.assertEqual(eff("idle", 1001), "idle")

  def test_one_that_needs_attention_or_works_keeps_its_state(self):
    for st in ("waiting", "error", "done", "running", "quiet", "spawned"):
      self.assertEqual(eff(st, 0), st)

  def test_no_cache_fact_is_not_asleep(self):
    for cache in ({}, None, {"p": {}}, {"p": None}, {"p": {"hit": 80}}, {"p": {"expires": None}},
                  {"p": {"expires": "0"}}, {"p": {"expires": True}}, {"q": {"expires": 0}}):
      (r,) = state.mark_cold([agent("p", "idle")], cache, 1000)
      self.assertEqual(state.effective_state(r, []), "idle", cache)

  def test_working_subagents_come_first(self):
    self.assertEqual(eff("idle", 0, 1000, agent("s", "running", parent="p")), "delegating")
    self.assertEqual(eff("idle", 0, 1000, agent("s", "done", parent="p")), "asleep")

  def test_marking_changes_no_record_and_forgets_an_old_mark(self):
    r = agent("p", "idle")
    self.assertIs(state.mark_cold([r], {}, 1000)[0], r)
    (cold,) = state.mark_cold([r], {"p": {"expires": 0}}, 1000)
    self.assertNotIn("cold", r)
    self.assertEqual(state.effective_state(state.mark_cold([cold], {}, 1000)[0], []), "idle")

  def test_a_subagent_is_never_marked(self):
    s = agent("s", "idle", parent="p")
    self.assertIs(state.mark_cold([s], {"s": {"expires": 0}}, 1000)[0], s)

  def test_no_event_can_set_it(self):
    for name in list(emit.EVENTS):
      _, r = state.apply_event(agent("p", "running"), {"id": "p", "event": name, "ts": 200.0,
                                                       "state": "asleep", "cold": True})
      self.assertNotEqual(r["state"], "asleep", name)
      self.assertNotIn("cold", r)

  def test_it_is_the_least_urgent(self):
    self.assertEqual(state.URGENCY[-2:], ("idle", "asleep"))

  def test_the_rollups_count_it_apart(self):
    recs = state.mark_cold([agent("p", "idle"), agent("q", "idle"), agent("r", "idle", headless=True)],
                           {"p": {"expires": 0}, "r": {"expires": 0}}, 1000)
    g = state.global_rollup(recs)
    self.assertEqual((g["counts"]["asleep"], g["counts"]["idle"], g["state"]), (1, 1, "idle"))
    self.assertEqual(g["headless"]["state"], "asleep")
    w = state.window_rollup(recs)["@1"]
    self.assertEqual((w["counts"]["asleep"], w["state"]), (1, "idle"))
    self.assertEqual(state.window_rollup(recs[:1])["@1"]["state"], "asleep")


class GlyphTest(unittest.TestCase):
  def test_the_zzz_is_its_own_and_quiet_looks_different(self):
    self.assertEqual([glyphs.state_glyph("asleep", t) for t in glyphs.TIERS], [ZZZ, "z"])
    for tier in glyphs.TIERS:
      table = glyphs.STATE_GLYPH[tier]
      self.assertEqual(len(set(table.values())), len(table))


class ViewTest(unittest.TestCase):
  """The dashboard, the roll-up file and the tab strings."""

  def ctx(self, st="idle", tier="nerd", expires=NOW - 60, **kw):
    cache = {} if expires is None else {"cache": {"1": {"expires": expires}}}
    return ctx_of([row("1", st, 7200, estimate=60)], tier, facts=cache, **kw)

  def meta(self, *args, **kw):
    ctx = self.ctx(*args, **kw)
    lines = layout.agent_list(ctx, 62).lines
    self.assertEqual({l.w for l in lines}, {62})
    return lines[1]

  def test_the_list_row_has_the_zzz_and_the_snowflake(self):
    for tier, flag in (("nerd", SNOW), ("plain", "cold")):
      ctx = self.ctx(tier=tier)
      a = ctx.agents[0]
      self.assertEqual((a.st, a.since, a.estimate), ("asleep", NOW - 7200, None))
      top, sub = layout.agent_list(ctx, 62).lines
      self.assertEqual(cell_style(top, glyphs.state_glyph("asleep", tier))[0], glyphs.STATE_COLOUR["asleep"])
      self.assertIn(flag, text(sub))
      self.assertIn("2h", text(sub))

  def test_a_cold_agent_that_needs_attention_has_only_the_snowflake(self):
    for st in ("waiting", "error", "done"):
      self.assertEqual(self.ctx(st).agents[0].st, st)
      self.assertIn(SNOW, text(self.meta(st)), st)
      self.assertIn("cold", text(self.meta(st, "plain")), st)

  def test_a_working_agent_has_none(self):
    for st in ("running", "quiet", "spawned"):
      self.assertNotIn(SNOW, text(self.meta(st)), st)
      self.assertNotIn("cold", text(self.meta(st, "plain")), st)
    recs = [row("1", "idle", 300), row("s", "running", 20, parent="1")]
    ctx = ctx_of(recs, facts={"cache": COLD})
    self.assertEqual(ctx.agents[0].st, "delegating")
    self.assertNotIn(SNOW, text(layout.agent_list(ctx, 62).lines[1]))

  def test_a_warm_or_unknown_cache_has_none(self):
    for expires in (NOW + 601, None):
      self.assertEqual(self.ctx(expires=expires).agents[0].st, "idle")
      self.assertNotIn(SNOW, text(self.meta(expires=expires)))

  def test_never_warm_counts_as_cold(self):
    self.assertEqual(self.ctx(expires=0).agents[0].st, "asleep")
    self.assertIn(SNOW, text(self.meta(expires=0)))

  def test_rows_stay_aligned_at_every_width(self):
    for tier in glyphs.TIERS:
      for w in list(range(36, 63)) + [layout.LIST_W]:
        for l in layout.agent_list(self.ctx(tier=tier), w).lines:
          self.assertEqual(l.w, w, (tier, w))

  def test_the_face_fades_and_no_step_is_current(self):
    run = ctx_of([row("1", "running")])
    ctx = self.ctx()
    self.assertNotEqual(layout._portrait(ctx, ctx.agents[0]).r, layout._portrait(run, run.agents[0]).r)
    ctx.agents[0].steps = [("one", "done"), ("two", "pending")]
    self.assertEqual(layout._steps(ctx.agents[0]), [("one", "done"), ("two", "todo")])

  def test_the_detail_says_why(self):
    for tier in glyphs.TIERS:
      ctx = self.ctx(tier=tier, selected="1")
      for compact in (True, False):
        self.assertIn("cache cold", " ".join(texts(layout.detail(ctx, "1", 60, 20, compact=compact))))

  def test_the_wide_header_counts_it(self):
    (head,) = layout.header(self.ctx(), 150, mode="cli")
    self.assertRegex(text(head), ZZZ + r"\s+1 ")
    self.assertRegex(text(head), glyphs.state_glyph("idle", "nerd") + r"\s+0 ")

  def test_it_sorts_last(self):
    recs = [row("1", "idle", 9), row("2", "idle", 9), row("3", "done", 9)]
    ctx = ctx_of(recs, facts={"cache": COLD})
    self.assertEqual([a.id for a in ctx.agents], ["3", "2", "1"])

  def test_every_text_surface_agrees(self):
    recs = state.mark_cold([row("1", "idle", 300, estimate=60)], COLD, NOW)
    col = glyphs.STATE_COLOUR["asleep"]
    self.assertEqual(rollup.strings(recs), ("asleep", "z1"))
    self.assertIn(ZZZ, render_tmux.window_strings(recs, "nerd"))
    self.assertNotIn("60%", render_tmux.window_strings(recs, "nerd"))
    icon, plain, note = render_tmux.onebar_tab(recs)
    self.assertTrue(icon.endswith(" %s:%s" % (col, ZZZ)), icon)
    self.assertTrue(plain.endswith(" %s:z" % col), plain)
    self.assertEqual(note, "")
    g = state.global_rollup(recs)
    self.assertIn(ZZZ + " 1", render_tmux.pill_strings(g)[0])
    top, counts = render_tmux.tile_strings(g)
    self.assertEqual(top, "asleep")
    self.assertIn(ZZZ + " 1", counts)
    self.assertIn("color.asleep=%s\n" % col, integration.onebar_tile())
    self.assertIn("asleep) hue=%s ;;" % col, integration.nocap_segment())


class ShownBase(unittest.TestCase):
  def setUp(self):
    tmp = tempfile.mkdtemp(prefix="swdtest-shown")
    self.addCleanup(shutil.rmtree, tmp, True)
    p = mock.patch.dict(os.environ, {"SWD_STATE_DIR": tmp})
    p.start()
    self.addCleanup(p.stop)

  def cache(self, **expires):
    os.makedirs(store.state_root(), exist_ok=True)
    with open(shown.facts_path(), "w") as f:
      json.dump({"cache": {k: {"expires": v} for k, v in expires.items()}}, f)


class ShownTest(ShownBase):
  """What the emit path hands to tmux and the roll-up file."""

  def test_it_reads_the_file_the_statusline_feed_writes(self):
    self.assertEqual(shown.facts_path(), statusfeed.facts_path())

  def test_publishing_marks_what_is_cold_now(self):
    store.save(agent("a", "idle", ts=time.time()))
    for expires, st in ((time.time() + 60, "idle"), (time.time() - 1, "asleep"), (0, "asleep")):
      self.cache(a=expires)
      emit.publish(store.load_all())
      with open(rollup.path()) as f:
        self.assertEqual(f.readline().strip(), st)
    self.assertNotIn("cold", store.load("a"))
    self.assertEqual(store.load("a")["state"], "idle")

  def test_a_missing_or_broken_facts_file_marks_nothing(self):
    recs = [agent("a", "idle")]
    self.assertEqual(shown.shown(recs), recs)
    for junk in ("", "[]", '{"cache": 3}', '{"cache": {"a": 7}}', "{"):
      self.cache()
      with open(shown.facts_path(), "w") as f:
        f.write(junk)
      self.assertEqual(shown.shown(recs), recs, junk)


class LsTest(ShownBase):
  ls = LsBase.ls

  def test_the_row_shows_it_and_the_record_does_not(self):
    store.save(agent("a", "idle", ts=time.time()))
    self.cache(a=0)
    self.assertEqual(self.ls().split()[:2], ["a", "asleep"])
    data = json.loads(self.ls("--json"))
    self.assertEqual((data["rollup"]["state"], data["rollup"]["counts"]["asleep"]), ("asleep", 1))
    self.assertEqual(data["agents"][0]["state"], "idle")
    self.assertNotIn("cold", data["agents"][0])


class CacheKeptTest(unittest.TestCase):
  def test_a_live_agents_fact_outlives_those_of_ended_sessions(self):
    # the coldest expiry goes first, and that is the agent that sleeps
    old = {"cache": {"s%d" % i: {"expires": 5000 + i} for i in range(statusfeed.MAX_CACHE)}}
    old["cache"]["sleeper"] = {"expires": 0}
    p = {"prompt_cache": {"caching_observed": True, "warm": True, "expires_at": 9000}}
    keep = lambda live: statusfeed._next_facts(old, "new", p, True, 1000, live)["cache"]
    self.assertNotIn("sleeper", keep(()))
    kept = keep({"sleeper", "new"})
    self.assertEqual(kept["sleeper"], {"expires": 0})
    self.assertIn("new", kept)
    self.assertEqual(len(kept), statusfeed.MAX_CACHE)


class TmuxTest(ServerBase):
  def test_the_tick_puts_an_agent_to_sleep_and_a_prompt_wakes_it(self):
    tmux("set", "-g", "@onebar_version", "1")
    env = dict(SWD_TMUX_SOCKET=h.SOCK, TMUX_TMPDIR=h.tmpdir(), SWD_STATE_DIR=self.state)
    with mock.patch.dict(os.environ, env):
      os.environ.pop("TMUX", None)
      now, pane = time.time(), self.pane("w1")
      store.save(agent("a", "idle", ts=now, pane=pane, pid=os.getpid(), source="other"))
      for expires, st, seen in ((now + 60, "idle", False), (now - 1, "asleep", True)):
        with open(shown.facts_path(), "w") as f:
          json.dump({"cache": {"a": {"expires": expires}}}, f)
        cli._tick_work()
        self.check(pane, st, seen)
      emit.apply({"id": "a", "event": "prompt", "ts": time.time()})
      emit.safe_publish()
      self.check(pane, "running", False)

  def check(self, pane, st, seen):
    self.assertEqual(tmux("show", "-pv", "-t", pane, "@swd_state")[1].strip(), st)
    self.assertEqual(self.opt("@swd_tile_state"), st)
    self.assertEqual(ZZZ in self.opt("@swd_tile_text"), seen)
    win = lambda o: tmux("show", "-wv", "-t", "t:w1", o)[1].strip()
    self.assertEqual("%s:%s" % (glyphs.STATE_COLOUR["asleep"], ZZZ) in win("@onebar_tab_icon"), seen)
    self.assertEqual(ZZZ in win("@swd_win_nf"), seen)


if __name__ == "__main__":
  unittest.main()
