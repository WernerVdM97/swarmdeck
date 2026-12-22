"""`delegating`: a parent that ended its turn while subagents still work.

Derived in the roll-up and never stored: the parent's record stays done or idle. Four layers:
the pure rule, the Claude hooks that feed it, the bell that waits for the last subagent
(delivery mocked), and every surface that shows it (a private tmux server for the tabs).
"""
import contextlib
import io
import itertools
import json
import os
import shutil
import time
import unittest
from unittest import mock

from swarmdeck import cli, emit, hook_claude, render_tmux, rollup, state, store, tmuxio
from swarmdeck.ui import glyphs, layout

from . import tmuxharness as h
from .test_deliver import WiringBase
from .test_hook_claude import AGENT, SID, SUB, HookBase, doc_payload, fx
from .test_layout import NOW, cell_style, ctx_of, rec as row, text, texts
from .tmuxharness import ServerBase, tmux

HOURGLASS = glyphs.STATE_GLYPH["nerd"].get("delegating")
LIVE = ("spawned", "running", "quiet")


def tearDownModule():
  h.cleanup()


def agent(id, st, ts=100.0, **kw):
  r = {"id": id, "state": st, "ts": ts, "state_since": ts, "pane": "%1", "window": "@1"}
  r.update(kw)
  return r


def kid(id, st, parent="p", **kw):
  return agent(id, st, parent=parent, **kw)


def eff(parent, *subs):
  return state.effective_state(parent, list(subs))


def stop(*ids):
  return dict(fx("Stop"), background_tasks=[
    {"id": i, "type": "subagent", "status": "running", "description": "x"} for i in ids])


class RuleTest(unittest.TestCase):
  def test_a_parent_at_rest_with_a_live_subagent_is_delegating(self):
    for own in ("done", "idle"):
      for st in LIVE:
        self.assertEqual(eff(agent("p", own), kid("s", st)), "delegating", (own, st))

  def test_without_a_live_one_it_is_its_own_state(self):
    for own in ("done", "idle"):
      self.assertEqual(eff(agent("p", own)), own)
      self.assertEqual(eff(agent("p", own), kid("s", "done"), kid("t", "idle"), kid("u", "error")), own)

  def test_an_active_or_failed_parent_is_not(self):
    for own in ("spawned", "running", "waiting", "quiet", "error"):
      self.assertEqual(eff(agent("p", own), kid("s", "running")), own)

  def test_a_waiting_or_failed_subagent_still_lifts_it(self):
    for own in ("done", "idle"):
      for hot in ("waiting", "error"):
        self.assertEqual(eff(agent("p", own), kid("s", "running"), kid("t", hot)), hot, (own, hot))
      self.assertEqual(eff(agent("p", own), kid("t", "waiting")), "waiting", own)

  def test_nested_subagents_hold_the_root(self):
    recs = [agent("p", "done"), kid("s", "done"), kid("g", "running", parent="s")]
    self.assertEqual(state.window_rollup(recs)["@1"]["state"], "delegating")
    g = state.global_rollup(recs)
    self.assertEqual((g["counts"]["delegating"], g["counts"]["done"], g["total"]), (1, 0, 1))
    recs[2]["state"] = "done"
    self.assertEqual(state.global_rollup(recs)["state"], "done")

  def test_it_sits_between_quiet_and_running(self):
    order = list(state.URGENCY)
    at = order.index("delegating")
    self.assertEqual((order[at - 1], order[at + 1]), ("quiet", "running"))

  def test_the_parents_record_is_untouched_by_time(self):
    p = agent("p", "done")
    self.assertIs(state.derive_quiet(p, 1e6), p)
    self.assertEqual(eff(state.derive_quiet(p, 100 + state.QUIET_AFTER + 1),
                         state.derive_quiet(kid("s", "running"), 100 + state.QUIET_AFTER + 1)), "delegating")

  def test_no_event_can_set_it(self):
    for name in list(emit.EVENTS):
      _, r = state.apply_event(agent("p", "running"), {"id": "p", "event": name, "ts": 200.0,
                                                       "state": "delegating"})
      self.assertNotEqual(r["state"], "delegating", name)


class LostSubagentTest(unittest.TestCase):
  """One that died without a stop event must not hold its parent for ever."""

  def test_long_silence_ends_it_whatever_it_was_running(self):
    for extra in ({"state": "running"}, {"state": "quiet"}, {"state": "spawned"},
                  {"state": "running", "tool": "Bash", "tool_since": 100.0, "tool_fps": {"t": ["Bash", ""]}}):
      s = dict(kid("s", "running"), **extra)
      before = state.derive_quiet(s, 100 + state.LOST_AFTER - 1)
      self.assertEqual(eff(agent("p", "done"), before), "delegating", extra)
      after = state.derive_quiet(s, 100 + state.LOST_AFTER)
      self.assertEqual((after["state"], after["state_since"]), ("idle", 100 + state.LOST_AFTER), extra)
      self.assertNotIn("tool", after)
      self.assertNotIn("tool_fps", after)
      self.assertEqual(eff(agent("p", "done"), after), "done", extra)

  def test_one_that_waits_for_the_user_is_never_written_off(self):
    s = kid("s", "waiting")
    self.assertIs(state.derive_quiet(s, 1e6), s)

  def test_a_top_level_agent_is_not_either(self):
    r = dict(agent("p", "running"), tool="Bash")
    self.assertIs(state.derive_quiet(r, 1e6), r)

  def test_one_the_ended_turn_did_not_list_is_left_behind(self):
    p = agent("p", "done", bg_at=100.0, bg_agents=["b"])
    self.assertEqual(eff(p, kid("s", "running", ts=90.0)), "done")
    self.assertEqual(eff(p, kid("b", "running", ts=90.0)), "delegating")
    # one that did something since is alive, listed or not
    self.assertEqual(eff(p, kid("s", "running", ts=110.0)), "delegating")
    self.assertEqual(eff(p, kid("s", "waiting", ts=90.0), kid("b", "running", ts=90.0)), "delegating")

  def test_an_odd_list_reads_as_empty(self):
    for bad in (None, 5, "s", {}):
      self.assertEqual(eff(agent("p", "done", bg_at=100.0, bg_agents=bad), kid("s", "running", ts=90.0)), "done")
    self.assertEqual(eff(agent("p", "done", bg_at="x"), kid("s", "running", ts=90.0)), "delegating")


class HookTest(HookBase):
  def effective(self):
    (fam,) = [f for f in state._families(store.load_all()) if f[0]["id"] == SID]
    return state.effective_state(*fam)

  def sub(self, payload, id=SUB):
    return dict(payload, agent_id=id, agent_type="general-purpose")

  def rest(self, *ids):
    """A parent that launched `ids` in the background and ended its turn."""
    self.start()
    for i in ids:
      self.fire(dict(fx("SubagentStart"), agent_id=i))
    self.fire(stop(*ids))

  def test_the_turn_ends_and_the_last_subagent_ends_it(self):
    self.rest(SUB, "b")
    self.assertEqual((self.rec()["state"], self.effective()), ("done", "delegating"))
    self.fire(self.sub(self.pre("s1")))
    self.fire(fx("SubagentStop"))
    self.assertEqual(self.effective(), "delegating")
    self.fire(dict(fx("SubagentStop"), agent_id="b"))
    self.assertEqual(self.effective(), "done")
    self.assertEqual(self.published[-1][0]["state"], "done")

  def test_a_seen_parent_falls_back_to_idle(self):
    self.rest(SUB)
    with contextlib.redirect_stdout(io.StringIO()):
      with mock.patch.object(cli.time, "time", lambda: self.now + 1):
        cli.cmd_seen(["--pane", "%0"])
    self.assertEqual((self.rec()["state"], self.effective()), ("idle", "delegating"))
    self.tick(5)
    self.fire(fx("SubagentStop"))
    self.assertEqual(self.effective(), "idle")

  def test_a_new_prompt_runs_and_a_background_one_holds_it_again(self):
    self.rest(SUB)
    self.fire(fx("UserPromptSubmit"))
    self.assertEqual(self.effective(), "running")
    self.fire(stop(SUB))
    self.assertEqual(self.effective(), "delegating")

  def test_a_compaction_at_rest_comes_back_to_it(self):
    self.rest(SUB)
    self.fire(fx("PreCompact"))
    self.assertEqual(self.effective(), "running")
    self.fire(fx("PostCompact"))
    self.assertEqual((self.rec()["state"], self.effective()), ("idle", "delegating"))
    self.fire(fx("SubagentStop"))
    self.assertEqual(self.effective(), "idle")

  def test_one_killed_before_the_turn_ended_does_not_hold_it(self):
    self.start()
    self.fire(fx("SubagentStart"))
    self.fire(self.sub(self.pre("s1")))
    self.fire(stop())
    self.assertEqual((self.rec(SUB)["state"], self.effective()), ("running", "done"))

  def test_a_start_stored_after_the_stop_of_its_turn_does_not_either(self):
    self.start()
    self.fire(stop())
    self.now -= 3
    self.fire(fx("SubagentStart"))
    self.assertEqual((self.rec(SUB)["state"], self.effective()), ("spawned", "done"))

  def test_esc_drops_a_foreground_subagent_and_keeps_a_background_one(self):
    self.start()
    self.fire(fx("SubagentStart"))
    self.fire(self.sub(self.pre("s1")))
    self.fire(fx("Interrupt.stop"), event="Interrupt")
    self.assertEqual((self.rec()["state"], self.effective()), ("idle", "idle"))
    shutil.rmtree(self.root, True)
    self.start()
    self.fire(fx("SubagentStart"))
    self.fire(dict(self.post(AGENT, "Agent", {"prompt": "go"}),
                   tool_response={"isAsync": True, "agentId": SUB}))
    self.fire(fx("Interrupt.stop"), event="Interrupt")
    self.assertEqual(self.effective(), "delegating")

  def test_an_older_stop_stored_late_does_not_replace_the_list(self):
    self.rest(SUB)
    self.now -= 3
    self.fire(stop())
    self.assertEqual(self.effective(), "delegating")

  def test_a_written_off_one_that_speaks_again_counts_again(self):
    self.rest(SUB)
    self.fire(self.sub(self.pre("s1", "Agent")))
    self.tick(state.LOST_AFTER)
    for r in store.load_all():
      store.update(r["id"], lambda cur: state.derive_quiet(cur, self.now))
    self.assertEqual(self.effective(), "done")
    for payload in (self.post("s1", "Agent"), self.pre("s2")):
      store.update(SUB, lambda cur: dict(cur, state="idle"))
      self.fire(self.sub(payload))
      self.assertEqual((self.rec(SUB)["state"], self.effective()), ("running", "delegating"))

  def test_a_resumed_subagent_counts_again(self):
    self.rest(SUB)
    self.fire(fx("SubagentStop"))
    self.assertEqual(self.effective(), "done")
    self.fire(fx("SubagentStart"))
    self.assertEqual((self.rec(SUB)["state"], self.effective()), ("running", "delegating"))
    self.fire(fx("SubagentStop"))
    self.assertEqual(self.effective(), "done")

  def test_a_permission_request_lifts_it_to_waiting_and_the_answer_ends_that(self):
    ask = {"command": "rm x"}
    for name, answer in (("post", self.post("s1", inp=ask)), ("denied", self.denied("s1", inp=ask))):
      shutil.rmtree(self.root, True)
      self.rest(SUB)
      self.fire(self.sub(self.pre("s1", inp=ask)))
      self.fire(self.sub(self.perm(inp=ask)))
      self.assertEqual((self.rec()["state"], self.rec(SUB)["kind"], self.effective()),
                       ("done", "permission", "waiting"), name)
      self.fire(self.sub(answer))
      self.assertEqual((self.rec()["state"], self.effective()), ("done", "delegating"), name)

  def test_one_already_waiting_when_the_turn_ends_still_waits(self):
    self.start()
    self.fire(fx("SubagentStart"))
    self.fire(self.sub(self.pre("s1")))
    self.fire(self.sub(self.perm()))
    self.assertEqual(self.effective(), "waiting")
    self.fire(stop(SUB))
    self.assertEqual((self.rec()["state"], self.effective()), ("done", "waiting"))

  def test_a_permission_request_never_creates_a_subagent(self):
    self.start()
    self.fire(self.sub(self.perm(), id="nobody"))
    self.assertIsNone(self.rec("nobody"))


class BellTest(WiringBase):
  """The done bell waits for the last subagent, then rings once, from the tick."""

  def setUp(self):
    super().setUp()
    self.t = time.time() - 100

  def fired(self):
    return [c[0].state for c in self.deliver.calls]

  def family(self, *ids):
    self.hook("SessionStart", ts=self.t)
    self.hook("UserPromptSubmit", ts=self.t + 1)
    for i in ids:
      self.hook("SubagentStart", dict(fx("SubagentStart"), agent_id=i), ts=self.t + 2)

  def end(self, id, ts):
    self.hook("SubagentStop", dict(fx("SubagentStop"), agent_id=id), ts=ts)

  def test_it_rings_after_the_last_one_and_only_once(self):
    self.family("a", "b")
    self.hook("Stop", stop("a", "b"), ts=self.t + 50)
    self.end("a", self.t + 60)
    cli._tick_work()
    self.assertEqual(self.fired(), [])
    self.end("b", self.t + 90)
    cli._tick_work()
    self.assertEqual(self.fired(), ["done"])
    self.assertEqual(self.deliver.calls[0][0].id, SID)
    cli._tick_work()
    cli._tick_work()
    self.assertEqual(self.fired(), ["done"])
    self.assertNotIn("alert_held", self.rec())

  def test_any_order_of_the_ends_rings_once(self):
    for order in itertools.permutations(("a", "b", "stop")):
      with self.subTest(order=order):
        shutil.rmtree(os.environ["SWD_STATE_DIR"], True)
        self.deliver.calls[:] = []
        self.family("a", "b")
        for i, what in enumerate(order):
          # all within a few ms, stored in this order whatever their time
          ts = self.t + 90 + {"a": 0.001, "b": 0.002, "stop": 0.003}[what]
          if what == "stop":
            self.hook("Stop", stop("a", "b"), ts=ts)
          else:
            self.end(what, ts)
        cli._tick_work()
        cli._tick_work()
        self.assertEqual(self.fired(), ["done"])

  def test_a_short_turn_with_long_subagents_still_rings(self):
    self.family("a")
    self.hook("Stop", stop("a"), ts=self.t + 5)
    self.end("a", self.t + 90)
    cli._tick_work()
    self.assertEqual(self.fired(), ["done"])

  def test_a_short_family_run_stays_under_the_threshold(self):
    self.t = time.time() - 20
    self.family("a")
    self.hook("Stop", stop("a"), ts=self.t + 5)
    self.end("a", self.t + 10)
    cli._tick_work()
    self.assertEqual(self.fired(), [])
    self.assertNotIn("alert_held", self.rec())

  def test_its_age_counts_from_the_last_end_not_from_the_turn(self):
    self.t = time.time() - 3000
    self.family("a")
    self.hook("Stop", stop("a"), ts=self.t + 50)
    self.end("a", self.t + 2990)
    cli._tick_work()
    self.assertEqual(self.fired(), ["done"])
    shutil.rmtree(os.environ["SWD_STATE_DIR"], True)
    self.family("a")
    self.hook("Stop", stop("a"), ts=self.t + 50)
    self.end("a", self.t + 1000)
    cli._tick_work()
    self.assertEqual(self.fired(), ["done"])

  def test_a_parent_that_resumes_rings_for_that_run_alone(self):
    # Claude prompts the parent right after a background subagent ends: one bell, at its Stop
    self.family("a")
    self.hook("Stop", stop("a"), ts=self.t + 50)
    now = time.time()
    self.end("a", now - 0.5)
    cli._tick_work()
    self.assertEqual(self.fired(), [])
    self.hook("UserPromptSubmit", dict(fx("UserPromptSubmit"), prompt="<task-notification>x"), ts=now - 0.4)
    cli._tick_work()
    self.assertEqual(self.fired(), [])
    self.hook("Stop", stop(), ts=now)
    cli._tick_work()
    self.assertEqual(self.fired(), ["done"])

  def test_a_seen_parent_does_not_ring(self):
    self.family("a")
    self.hook("Stop", stop("a"), ts=self.t + 50)
    cli.cmd_seen(["--pane", self.pane])
    self.end("a", time.time())
    cli._tick_work()
    with mock.patch.object(emit, "HELD_SETTLE", 0):
      cli._tick_work()
    self.assertEqual(self.fired(), [])
    self.assertEqual(self.rec()["state"], "idle")

  def test_a_lost_subagent_lets_it_ring(self):
    self.t = time.time() - state.LOST_AFTER - 100
    self.family("a")
    self.hook("Stop", stop("a"), ts=self.t + 50)
    self.hook("PreToolUse", dict(fx("PreToolUse"), agent_id="a", agent_type="x"), ts=self.t + 60)
    cli._tick_work()
    self.assertEqual(store.load("a")["state"], "idle")
    cli._tick_work()
    self.assertEqual(self.fired(), ["done"])

  def test_one_ended_without_a_trace_lets_it_ring(self):
    self.family("a")
    self.hook("Stop", stop("a"), ts=self.t + 50)
    self.emit("--id", "a", "--event", "end")
    cli._tick_work()
    self.assertEqual(self.fired(), ["done"])

  def test_a_parent_whose_pane_is_gone_is_reaped_in_silence(self):
    self.family("a")
    self.hook("Stop", stop("a"), ts=self.t + 50)
    with mock.patch.object(tmuxio, "live_panes", lambda: {"%77"}):
      cli._tick_work()
    self.assertEqual(store.load_all(), [])
    self.assertEqual(self.fired(), [])

  def test_another_servers_parent_is_left_to_its_own_tick(self):
    self.family("a")
    self.hook("Stop", stop("a"), ts=self.t + 50)
    store.update(SID, lambda r: dict(r, tmux_socket="/elsewhere/tmux-1/default"))
    self.end("a", self.t + 90)
    cli._tick_work()
    self.assertEqual(self.fired(), [])
    self.assertIn("alert_held", self.rec())

  def test_muted_stays_muted(self):
    self.conf(alert_done="0")
    self.family("a")
    self.hook("Stop", stop("a"), ts=self.t + 50)
    self.end("a", self.t + 90)
    cli._tick_work()
    self.assertEqual(self.fired(), [])

  def test_a_background_permission_request_rings_and_the_done_still_waits(self):
    self.family("a")
    self.hook("Stop", stop("a"), ts=self.t + 50)
    now = time.time()
    ask = dict(fx("PermissionRequest.Bash"), agent_id="a", agent_type="x")
    self.hook("PermissionRequest", ask, ts=now - 10)
    self.assertEqual(self.fired(), ["waiting"])
    self.hook("PostToolUse", dict(fx("PostToolUse"), tool_name=ask["tool_name"], agent_id="a",
                                  agent_type="x"), ts=now - 9)
    self.end("a", now - 5)
    cli._tick_work()
    self.assertEqual(self.fired(), ["waiting", "done"])

  def test_a_permission_request_of_an_active_parents_subagent_rings_once(self):
    self.conf(alert_subagents="1")
    self.family("a")
    self.hook("PermissionRequest", dict(fx("PermissionRequest.Bash"), agent_id="a", agent_type="x"),
              ts=time.time() - 1)
    self.assertEqual(self.fired(), ["waiting"])

  def test_delegating_itself_never_alerts(self):
    self.conf(alert_quiet="1", alert_subagents="1")
    self.family("a")
    self.hook("Stop", stop("a"), ts=self.t + 50)
    for _ in range(3):
      cli._tick_work()
    self.assertEqual(self.fired(), [])


class ViewTest(unittest.TestCase):
  """The dashboard, the roll-up file and the tab strings."""

  def family(self, **kw):
    return [row("1", "done", 300, estimate=60, **kw), row("s", "running", 20, parent="1", label="judge"),
            row("t", "quiet", 400, parent="1"), row("u", "done", 30, parent="1")]

  def test_the_list_row_has_the_hourglass_the_estimate_and_the_parents_time(self):
    for tier in glyphs.TIERS:
      ctx = ctx_of(self.family(), tier)
      a = ctx.agents[0]
      self.assertEqual((a.st, a.since, a.estimate), ("delegating", NOW - 300, 60))
      lines = layout.agent_list(ctx, 62).lines
      g = glyphs.state_glyph("delegating", tier)
      self.assertEqual(cell_style(lines[0], g)[0], glyphs.STATE_COLOUR["delegating"])
      self.assertIn("60%", text(lines[1]))
      self.assertIn("5m", text(lines[1]))

  def test_no_strip_and_no_fading(self):
    ctx = ctx_of(self.family())
    self.assertEqual(layout.strip(ctx, 62), [])
    run = ctx_of([row("1", "running")])
    self.assertEqual(layout._portrait(ctx, ctx.agents[0]).r, layout._portrait(run, run.agents[0]).r)

  def test_the_drill_in_says_how_many_still_work(self):
    ctx = ctx_of(self.family(), selected="1")
    self.assertIn("2 subagents working", " ".join(texts(layout.detail(ctx, "1", 60, 20, compact=True))))
    ctx = ctx_of(self.family()[:2], selected="1")
    self.assertIn("1 subagent working", " ".join(texts(layout.detail(ctx, "1", 60, 20))))

  def test_the_current_step_shows_while_it_lasts(self):
    recs = self.family(milestones=[{"label": "one", "status": "done"}, {"label": "two", "status": "pending"}])
    self.assertEqual(layout._steps(ctx_of(recs).agents[0]), [("one", "done"), ("two", "current")])

  def test_the_wide_header_counts_it(self):
    (head,) = layout.header(ctx_of(self.family()), 140, mode="cli")
    self.assertRegex(text(head), HOURGLASS + r"\s+1 ")
    self.assertRegex(text(head), glyphs.state_glyph("done", "nerd") + r"\s+0 ")

  def test_the_colour_is_not_the_waiting_one(self):
    self.assertNotIn(glyphs.STATE_COLOUR["delegating"], ("warn", "accent", "muted", "fg_faint"))

  def test_the_rollup_file(self):
    self.assertEqual(rollup.strings(self.family()),
                     ("delegating", glyphs.state_glyph("delegating", "plain") + "1"))

  def test_every_tmux_surface_agrees(self):
    recs = self.family()
    col = glyphs.STATE_COLOUR["delegating"]
    self.assertIn(HOURGLASS, render_tmux.window_strings(recs, "nerd"))
    self.assertIn("60%", render_tmux.window_strings(recs, "nerd"))
    icon, plain, note = render_tmux.onebar_tab(recs)
    self.assertTrue(icon.endswith(" %s:%s" % (col, HOURGLASS)), icon)
    self.assertTrue(plain.endswith(" %s:%s" % (col, glyphs.state_glyph("delegating", "plain"))), plain)
    self.assertEqual(note, "60%")
    g = state.global_rollup(recs)
    self.assertIn(HOURGLASS + " 1", render_tmux.pill_strings(g)[0])
    top, counts = render_tmux.tile_strings(g)
    self.assertEqual(top, "delegating")
    self.assertIn(HOURGLASS + " 1", counts)


class LsTest(HookBase):
  def ls(self, *args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
      self.assertEqual(cli.cmd_ls(list(args)), 0)
    return out.getvalue()

  def test_the_parents_row_shows_it_and_the_record_does_not(self):
    self.start()
    self.fire(fx("SubagentStart"))
    self.fire(stop(SUB))
    lines = self.ls().splitlines()
    self.assertEqual(lines[0].split()[:2], [SID, "delegating"])
    self.assertEqual(lines[1].split()[:2], [SUB, "spawned"])
    self.assertEqual(lines[0].index("-/%0"), lines[1].index("-/%0"))
    data = json.loads(self.ls("--json"))
    self.assertEqual((data["rollup"]["state"], data["rollup"]["counts"]["delegating"]), ("delegating", 1))
    self.assertEqual(data["agents"][0]["state"], "done")


class TmuxTest(ServerBase):
  def publish(self, records):
    with mock.patch.dict(os.environ, dict(SWD_TMUX_SOCKET=h.SOCK, TMUX_TMPDIR=h.tmpdir(),
                                          SWD_STATE_DIR=self.state)):
      os.environ.pop("TMUX", None)
      return tmuxio.publish(records)

  def test_the_pane_tab_and_tile_options_follow_the_family(self):
    tmux("set", "-g", "@onebar_version", "1")
    p = {"repo": "devtools", "cwd": "/home/u/devtools", "pane": self.pane("w1"), "estimate": 40}
    recs = [agent("p", "done", **p), kid("s", "running", pane=p["pane"])]
    col = glyphs.STATE_COLOUR["delegating"]
    for child, st, shown in (("running", "delegating", True), ("done", "done", False)):
      recs[1]["state"] = child
      self.publish(recs)
      self.assertEqual(tmux("show", "-pv", "-t", p["pane"], "@swd_state")[1].strip(), st)
      self.assertEqual(self.opt("@swd_tile_state"), st)
      self.assertEqual(HOURGLASS in self.opt("@swd_tile_text"), shown)
      self.assertEqual(HOURGLASS in self.opt("@swd_pill_nf"), shown)
      win = lambda o: tmux("show", "-wv", "-t", "t:w1", o)[1].strip()
      self.assertEqual("%s:%s" % (col, HOURGLASS) in win("@onebar_tab_icon"), shown)
      self.assertEqual(win("@onebar_tab_note"), "40%" if shown else "")
      self.assertEqual(HOURGLASS in win("@swd_win_nf"), shown)
      self.assertEqual(tmux("show", "-pv", "-t", p["pane"], "@swd_estimate")[1].strip(), "40" if shown else "")


if __name__ == "__main__":
  unittest.main()
