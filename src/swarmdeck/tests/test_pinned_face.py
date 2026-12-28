"""An agent's face is fixed by the folder it was started in and never changes in its life."""
import contextlib
import io
import json
import os
import subprocess
import time
import unittest
from unittest import mock

from swarmdeck import alert, cli, config, emit, faces, gitinfo, render_tmux, store, tmuxio
from swarmdeck.ui import app, glyphs, layout
from swarmdeck.tests.test_hook_claude import ENV, SID, SUB, HookBase, doc_payload, fx

POOL = {glyphs.NERD: {g for _, g in glyphs.SPECIES}, glyphs.PLAIN: set(glyphs.GREEK)}
OTHER = "0c0c0c0c-1111-4222-8333-444444444444"


def git(*args):
  subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"] + list(args),
                 check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class FaceBase(HookBase):
  def setUp(self):
    super().setUp()
    self.now = time.time() - 100  # the dashboard reads the real clock
    self.tmp = os.path.realpath(self.tmp)
    self.a, self.b = self.repo("alpha"), self.repo("beta")
    self.plain = self.folder("plain")
    for name in ("first", "beta", "alpha"):  # so no repo under test holds a pool's first face
      faces.face(name, glyphs.NERD)

  def folder(self, name):
    path = os.path.join(self.tmp, name)
    os.makedirs(path)
    return path

  def repo(self, name):
    path = self.folder(name)
    git("init", "-q", path)
    return path

  def shown(self, sid=SID):
    """{tier: face}: the one face every surface shows for the agent."""
    d = app.Dash("popup")
    d.refresh(force=True)
    d.records = recs = [dict(r, window="@1") for r in d.records if r["id"] == sid]
    out = {}
    for i, tier in enumerate((glyphs.NERD, glyphs.PLAIN)):
      d.tier = tier
      popup, wide = d.view(62, 40).ctx, d.view(132, 40).ctx
      got = {
        "native tab": render_tmux.window_strings(recs, tier),
        "onebar tab": render_tmux.onebar_tab(recs)[i],
        "popup": self.text(layout.agent_list(popup, 62).lines[0]),
        "dashboard": self.text(layout.agent_list(wide, layout.LIST_W).lines[0]),
        "drill-in": self.text(layout.panel_head(popup, sid, back=True)[0]),
      }
      got = {k: set(v) & POOL[tier] for k, v in got.items()}
      self.assertEqual({k: len(v) for k, v in got.items()}, dict.fromkeys(got, 1), got)
      self.assertEqual(len(set.union(*got.values())), 1, got)
      out[tier] = got["popup"].pop()
    return out

  @staticmethod
  def text(line):
    return "".join(r[0] for r in line.r)

  @staticmethod
  def face_of(repo):
    return {t: faces.face(repo, t) for t in (glyphs.NERD, glyphs.PLAIN)}

  @staticmethod
  def fill_pools():
    """Every face goes to some new repo."""
    for i in range(12):
      faces.face("new%d" % i, glyphs.NERD)


class ClaudeTest(FaceBase):
  def env(self, home):
    return dict(ENV, CLAUDE_PROJECT_DIR=home) if home else ENV

  def begin(self, home, cwd=None, sid=SID):
    self.fire(dict(fx("SessionStart"), session_id=sid, cwd=cwd or home), env=self.env(home))

  def cd(self, to, home=None, sid=SID):
    self.fire(dict(doc_payload("CwdChanged", old_cwd="/", new_cwd=to), session_id=sid, cwd=to),
              env=self.env(home))

  def test_a_cd_into_another_repo_keeps_the_face(self):
    for home in (self.a, None):  # None: a Claude that does not name the launch folder
      store.delete(SID)
      self.begin(home, cwd=self.a)
      self.assertEqual(self.shown(), self.face_of("alpha"))
      self.cd(self.b, home)
      self.assertEqual(self.shown(), self.face_of("alpha"))
      self.assertEqual(self.rec()["repo"], "beta")  # the row's text still follows the work
      self.fire(dict(fx("UserPromptSubmit"), cwd=self.b), env=self.env(home))
      self.assertEqual(self.shown(), self.face_of("alpha"))

  def test_a_cd_out_of_any_repo_keeps_the_face(self):
    for home in (self.a, None):
      store.delete(SID)
      self.begin(home, cwd=self.a)
      self.cd(self.plain, home)
      self.assertEqual(self.shown(), self.face_of("alpha"))

  def test_a_session_started_outside_a_repo_keeps_its_face_inside_one(self):
    for home in (self.plain, None):
      store.delete(SID)
      self.begin(home, cwd=self.plain)
      was = self.shown()
      self.cd(self.a, home)
      self.assertEqual(self.rec()["repo"], "alpha")
      self.assertEqual(self.shown(), was)

  def test_resume_and_compaction_elsewhere_keep_the_face(self):
    for home in (self.a, None):
      store.delete(SID)
      self.begin(home, cwd=self.a)
      # a start counts for an idle session, and ends a compaction that is still running
      for before, source in (("Interrupt", "resume"), ("PreCompact", "compact")):
        self.fire(doc_payload(before, cwd=self.b), env=self.env(home))
        self.fire(dict(fx("SessionStart"), source=source, cwd=self.b), env=self.env(home))
        self.assertEqual(self.rec()["repo"], "beta")
        self.assertEqual(self.shown(), self.face_of("alpha"), source)

  def test_a_session_ended_and_resumed_in_a_traversed_folder_takes_its_launch_folder(self):
    self.begin(self.a)
    self.fire(fx("SessionEnd"))
    self.fire(dict(fx("SessionStart"), source="resume", cwd=self.b), env=self.env(self.a))
    self.assertEqual(self.shown(), self.face_of("alpha"))

  def test_the_first_event_seen_may_come_after_a_cd(self):
    self.fire(dict(fx("PreToolUse"), cwd=self.b), env=self.env(self.a))
    self.assertEqual(self.shown(), self.face_of("alpha"))

  def test_a_new_repo_taking_a_face_leaves_a_session_outside_git_alone(self):
    self.begin(self.plain)
    was = self.shown()
    self.assertNotIn(was[glyphs.NERD], {faces.face(r, glyphs.NERD) for r in ("alpha", "beta", "first")})
    self.fill_pools()
    self.assertEqual(self.shown(), was)
    self.fire(dict(fx("UserPromptSubmit"), cwd=self.plain), env=self.env(self.plain))
    self.assertEqual(self.shown(), was)

  def test_sessions_in_the_same_folder_outside_git_share_a_face(self):
    self.begin(self.plain)
    was = self.shown()
    self.fill_pools()
    self.begin(self.plain + "/", sid=OTHER)
    self.assertEqual(self.shown(OTHER), was)

  def test_a_worktree_has_the_face_of_its_repo(self):
    tree = os.path.join(self.tmp, "tree")
    git("-C", self.a, "commit", "-q", "--allow-empty", "-m", "x")
    git("-C", self.a, "worktree", "add", "-q", tree)
    self.begin(tree)
    self.assertEqual(self.shown(), self.face_of("alpha"))

  def test_a_failing_git_does_not_pin_the_wrong_face(self):
    tree = os.path.join(self.tmp, "tree")
    git("-C", self.a, "commit", "-q", "--allow-empty", "-m", "x")
    git("-C", self.a, "worktree", "add", "-q", tree)
    for home in (self.a, tree):
      store.delete(SID)
      with mock.patch.object(gitinfo, "_probe", lambda cwd: None):
        self.begin(home)
      self.assertEqual(self.shown(), self.face_of("alpha"), home)

  def test_a_record_from_before_settles_at_its_next_event(self):
    old = {"id": SID, "state": "running", "ts": self.now, "state_since": self.now, "source": "claude",
           "pane": "%0", "cwd": self.b, "repo": "beta", "repo_cwd": self.b}
    store.save(old)
    self.assertEqual(self.shown(), self.face_of("beta"))  # still drawn, the same everywhere
    self.fire(dict(fx("PostToolUse"), cwd=self.b), env=self.env(self.a))
    self.assertEqual(self.shown(), self.face_of("alpha"))
    self.cd(self.b, self.a)
    self.assertEqual(self.shown(), self.face_of("alpha"))

  def test_a_record_from_before_settles_on_a_cd_too(self):
    store.save({"id": SID, "state": "running", "ts": self.now, "state_since": self.now,
                "source": "claude", "pane": "%0", "cwd": self.a, "repo": "alpha", "repo_cwd": self.a})
    self.cd(self.b)
    self.assertEqual(self.shown(), self.face_of("alpha"))

  def test_looking_at_an_old_record_does_not_settle_it(self):
    # `swd seen` runs from tmux and does not know the launch folder; the next hook does
    store.save({"id": SID, "state": "done", "ts": self.now, "state_since": self.now,
                "source": "claude", "pane": "%0", "cwd": self.b, "repo": "beta"})
    cli.cmd_seen(["--pane", "%0"])
    self.assertEqual(self.rec()["state"], "idle")
    self.now = time.time()
    self.fire(dict(fx("UserPromptSubmit"), cwd=self.b), env=self.env(self.a))
    self.assertEqual(self.shown(), self.face_of("alpha"))

  def alert_face(self, rec):
    """The face in the alert for rec going to `waiting`."""
    new = dict(rec, state="waiting", state_since=self.now, pane="%0")
    found = alert.decide(rec, new, config.Settings(), self.now, lifts=True)
    return tmuxio.alert_face(found)

  def test_an_alert_shows_the_same_face(self):
    self.begin(self.plain)
    self.cd(self.a, self.plain)
    self.assertEqual(self.alert_face(self.rec()), self.shown()[glyphs.PLAIN])

  def test_a_subagent_alert_shows_its_parents_face(self):
    self.begin(self.a)
    self.fire(dict(fx("SubagentStart"), cwd=self.b), env=self.env(self.a))
    self.assertEqual(self.alert_face(self.rec(SUB)), self.shown()[glyphs.PLAIN])


class EmitTest(FaceBase):
  def emit(self, event, cwd=None, **kw):
    ev = dict({"id": "x", "event": event, "pane": "%0", "source": "pi"}, **kw)
    if cwd:
      ev["cwd"] = cwd
    self.assertEqual(emit.run(["-"], stdin=mock.Mock(read=lambda: json.dumps(ev))), 0)

  def test_the_first_cwd_fixes_the_face(self):
    self.emit("spawn", self.a)
    self.assertEqual(self.shown("x"), self.face_of("alpha"))
    for cwd in (self.b, self.plain, None):
      self.emit("prompt", cwd)
      self.assertEqual(self.shown("x"), self.face_of("alpha"))

  def test_outside_a_repo_the_pick_stays(self):
    self.emit("spawn", self.plain)
    was = self.shown("x")
    self.fill_pools()
    self.emit("prompt", self.a)
    self.assertEqual(self.shown("x"), was)

  def test_an_agent_that_never_says_where_it_is_keeps_one_face(self):
    self.emit("spawn")
    was = self.shown("x")
    self.fill_pools()
    self.emit("prompt")
    self.assertEqual(self.shown("x"), was)

  def test_a_first_cwd_after_the_first_event_still_counts(self):
    self.emit("spawn")
    self.emit("prompt", self.a)
    self.emit("prompt", self.b)
    self.assertEqual(self.shown("x"), self.face_of("alpha"))

  def test_a_record_from_before_takes_the_cwd_it_has(self):
    store.save({"id": "x", "state": "running", "ts": self.now, "state_since": self.now,
                "pane": "%0", "cwd": self.a})
    self.emit("prompt", self.b)
    self.assertEqual(self.shown("x"), self.face_of("alpha"))

  def test_an_event_cannot_set_the_pin(self):
    self.emit("spawn", self.a, home=self.b, face={"repo": "beta"})
    self.assertEqual(self.shown("x"), self.face_of("alpha"))


class FacesJsonTest(FaceBase):
  """`swd faces --json DIR...` lists the glyphs that repos have, for whoever wants to show them."""

  files = lambda self: LsGlyphTest.files(self)

  def asked(self, *args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
      code = cli.main(["faces"] + list(args))
    return code, out.getvalue(), err.getvalue()

  def said(self, *dirs):
    code, out, err = self.asked("--json", *dirs)
    self.assertEqual((code, err), (0, ""))
    return json.loads(out)

  def test_what_a_repo_has_with_no_agent_there(self):
    want = self.face_of("alpha")
    under = os.path.join(self.a, "src")
    os.makedirs(under)
    self.assertEqual(self.said(self.a, under, self.a + "/"), {"version": 1, "faces": {self.a: want, under: want, self.a + "/": want}})

  def test_a_worktree_and_a_bare_clone_have_that_of_the_repo(self):
    git("-C", self.a, "commit", "-q", "--allow-empty", "-m", "first")
    tree, bare = os.path.join(self.tmp, "tree"), self.folder("gamma")
    git("-C", self.a, "worktree", "add", "-q", tree)
    git("init", "-q", "--bare", os.path.join(bare, ".git"))
    faces.face("gamma", glyphs.NERD)
    self.assertEqual(self.said(tree, bare)["faces"], {tree: self.face_of("alpha"), bare: self.face_of("gamma")})

  def test_none_is_given_out(self):
    new, gone = self.repo("unseen"), os.path.join(self.tmp, "gone")
    before = self.files()
    self.assertEqual(self.said(new, self.plain, gone, "relative", ""), {"version": 1, "faces": {}})
    self.assertEqual(self.said(), {"version": 1, "faces": {}})
    self.assertEqual(self.files(), before)

  def test_a_picked_one_is_followed(self):
    faces.choose(("repo", "alpha"), {"species": "carrot", "greek": glyphs.GREEK[3]})
    self.assertEqual(self.said(self.a)["faces"][self.a], {glyphs.NERD: dict(glyphs.SPECIES)["carrot"], glyphs.PLAIN: glyphs.GREEK[3]})

  def test_a_file_that_cannot_be_read_gives_none(self):
    with open(faces.faces_path(), "w") as f:
      f.write("{")
    self.assertEqual(self.said(self.a), {"version": 1, "faces": {}})

  def test_the_picker_takes_no_folders(self):
    for args, why in (((self.a,), "usage: swd faces"), (("--tier", "nerd", "--json"), "usage: swd faces"), (("--json", "--tier", "nerd"), "takes only folders")):
      code, out, err = self.asked(*args)
      self.assertEqual((code, out), (2, ""), args)
      self.assertIn(why, err)


class LsGlyphTest(FaceBase):
  """`swd ls --json` gives each top-level agent the glyph the dashboard draws for it."""

  emit = EmitTest.emit

  def ls(self, *args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
      self.assertEqual(cli.cmd_ls(list(args)), 0)
    return out.getvalue()

  def listed(self):
    data = json.loads(self.ls("--json"))
    return {r["id"]: r for r in data["agents"] + data["headless"]}

  def files(self):
    out = {}
    for d, _, names in os.walk(os.environ["SWD_STATE_DIR"]):
      for name in names:
        path = os.path.join(d, name)
        with open(path, "rb") as f:
          out[path] = (f.read(), os.stat(path).st_mtime_ns)
    return out

  def test_both_tiers_are_what_the_dashboard_shows(self):
    self.emit("spawn", self.a)
    self.emit("spawn", self.plain, id="y", pane="%1")
    store.save({"id": "old", "state": "running", "ts": self.now, "pane": "%2", "repo": "beta"})
    got = self.listed()
    for sid in ("x", "y", "old"):
      self.assertEqual(got[sid]["glyph"], self.shown(sid), sid)
    self.assertEqual(got["x"]["glyph"], self.face_of("alpha"))
    self.assertEqual(got["x"]["face"], {"repo": "alpha"})

  def test_a_headless_run_has_one_and_a_subagent_none(self):
    self.emit("spawn", self.a, headless=True, pane=None)
    store.save({"id": "top", "state": "running", "ts": self.now, "pane": "%1", "repo": "beta"})
    store.save({"id": "kid", "state": "running", "ts": self.now, "pane": "%1", "parent": "top"})
    data = json.loads(self.ls("--json"))
    self.assertEqual([r["glyph"] for r in data["headless"]], [self.face_of("alpha")])
    top, = data["agents"]
    self.assertEqual(top["glyph"], self.face_of("beta"))
    self.assertNotIn("glyph", top["subagents"][0])

  def test_a_picked_face_is_followed(self):
    self.emit("spawn", self.a)
    was = self.listed()["x"]["glyph"]
    letter = next(c for c in glyphs.GREEK if c != was[glyphs.PLAIN])
    faces.choose(("repo", "alpha"), {"species": "carrot", "greek": letter})
    now = self.listed()["x"]["glyph"]
    self.assertEqual(now, self.shown("x"))
    for tier in glyphs.TIERS:
      self.assertNotEqual(now[tier], was[tier])

  def test_nothing_is_written(self):
    self.emit("spawn", self.a)
    self.emit("spawn", self.plain, id="y", pane="%1")
    before = self.files()
    self.assertIn("glyph", self.listed()["x"])
    self.assertEqual(self.files(), before)

  def test_a_repo_without_a_saved_face_is_shown_the_one_it_will_get_and_nothing_is_written(self):
    store.save({"id": "old", "state": "running", "ts": self.now, "pane": "%2", "repo": "never seen"})
    before = self.files()
    glyph = self.listed()["old"]["glyph"]
    self.assertEqual(self.files(), before)
    self.assertEqual(glyph, self.shown("old"))

  def test_a_record_that_makes_no_face_is_listed_without_one(self):
    self.emit("spawn", self.a)
    self.emit("spawn", self.b, id="y", pane="%1")
    of = faces.of

    def odd(rec, tier, **k):
      if rec["id"] == "x":
        raise ValueError("odd")
      return of(rec, tier, **k)

    with mock.patch.object(faces, "of", odd):
      got = self.listed()
    self.assertNotIn("glyph", got["x"])
    self.assertEqual(got["y"]["glyph"], self.face_of("beta"))

  def test_the_text_listing_makes_no_faces(self):
    self.emit("spawn", self.a)
    with mock.patch.object(faces, "of", side_effect=AssertionError):
      self.assertEqual(self.ls().split()[:2], ["x", "spawned"])


if __name__ == "__main__":
  unittest.main()
