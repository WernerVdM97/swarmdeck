"""What the picker lists. The harness is a made-up one: nothing here may depend on Claude."""
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from swarmdeck import facelist, faces, gitinfo, harness, home, store

NOWHERE = facelist._nowhere


def git(*args):
  subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"] + list(args), check=True,
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Fake(harness.Harness):
  source = "fake"

  def __init__(self):
    self.ran_in = []

  def folders(self):
    return self.ran_in


class ListCase(unittest.TestCase):
  """A home with ~/code, an empty state, and one harness that ran where `ran` says."""

  def setUp(self):
    self.home = os.path.realpath(tempfile.mkdtemp(prefix="swdtest"))
    self.addCleanup(shutil.rmtree, self.home, True)
    self.fake = Fake()
    for p in (mock.patch.dict(os.environ, {"HOME": self.home, "SWD_STATE_DIR": os.path.join(self.home, "state")}),
              mock.patch.dict(harness.ADAPTERS, {"fake": self.fake}, clear=True),
              mock.patch.object(facelist, "_nowhere", lambda: ("/nowhere/",))):
      p.start()
      self.addCleanup(p.stop)
    self.code = self.folder("code")

  def folder(self, *parts):
    path = os.path.join(self.home, *parts)
    os.makedirs(path, exist_ok=True)
    return path

  def repo(self, *parts):
    """A clone, as far as swd looks at one."""
    path = self.folder(*parts)
    self.folder(*(parts + (".git",)))
    with open(os.path.join(path, ".git", "HEAD"), "w") as f:
      f.write("ref: refs/heads/main\n")
    return path

  def ran(self, path, last=None, agent=None):
    self.fake.ran_in.append(harness.Folder(path, last, agent))

  def agent(self, id, home, st="running", **kw):
    now = time.time()
    r = {"id": id, "state": st, "ts": now, "state_since": now, "home": home, "source": "fake"}
    store.save(dict(r, **kw))

  def names(self, entries=None):
    return [e.name for e in (facelist.ran() if entries is None else entries)]


class RanTest(ListCase):
  def test_newest_first_and_undated_ones_last(self):
    self.ran(self.repo("code", "pear"), 100)
    self.ran(self.folder("notes"), 300)
    self.ran(self.repo("code", "plum"), None)
    self.ran(self.repo("code", "apple"), 200)
    self.assertEqual(self.names(), ["notes", "apple", "pear", "plum"])
    self.assertEqual([e.ref for e in facelist.ran()][:2], [("dir", os.path.join(self.home, "notes")), ("repo", "apple")])
    self.assertTrue(all(e.ran for e in facelist.ran()))

  def test_worktrees_beside_a_bare_clone_are_one_repo(self):
    box = self.folder("code", "orchard")
    git("init", "-q", os.path.join(self.home, "seed"))
    git("-C", os.path.join(self.home, "seed"), "commit", "-q", "--allow-empty", "-m", "x")
    git("clone", "-q", "--bare", os.path.join(self.home, "seed"), os.path.join(box, ".git"))
    for name in ("base", "late-blocks", "gone"):
      git("--git-dir", os.path.join(box, ".git"), "worktree", "add", "-q", "-b", name, os.path.join(box, name))
      self.ran(os.path.join(box, name), 100)
    shutil.rmtree(os.path.join(box, "gone"))
    e, = facelist.ran()
    self.assertEqual((e.ref, e.path, e.folders), (("repo", "orchard"), box, 2))
    self.assertEqual(facelist.unused([e]), [])

  def test_what_is_gone_or_temporary_is_left_out(self):
    self.ran(os.path.join(self.home, "deleted"), 100)
    self.ran("/nowhere/scratch", 100)
    self.assertEqual(self.names(), [])

  def test_temporary_folders_and_swds_own_are_nowhere(self):
    with mock.patch.dict(os.environ, {"SWD_STATE_DIR": "/var/lib/swd"}):
      roots = NOWHERE()
    real = [os.path.realpath(p) + "/" for p in ("/tmp", tempfile.gettempdir(), "/var/lib/swd")]
    self.assertTrue(set(real) <= set(roots))

  def test_the_home_folder_is_called_by_its_sign(self):
    self.ran(self.home, 1)
    self.assertEqual(self.names(), ["~"])

  def test_agents_count_when_their_harness_cannot_tell(self):
    self.agent("a", self.repo("code", "pear"), source="other")
    self.agent("kid", self.repo("code", "plum"), parent="a")
    e, = facelist.ran()
    self.assertEqual((e.name, e.agent, e.rec["id"]), ("pear", "a", "a"))

  def test_the_agent_that_is_there_wins_over_the_last_one(self):
    pear = self.repo("code", "pear")
    self.ran(pear, time.time() + 50, "newest")
    self.assertEqual(facelist.ran()[0][5:7], ("newest", None))
    self.agent("resting", pear, "idle", ts=time.time() + 90)
    self.assertEqual(facelist.ran()[0].agent, "resting")
    self.agent("working", pear, "running", ts=time.time() - 90)
    self.assertEqual(facelist.ran()[0].agent, "working")

  def test_a_look_at_a_pane_does_not_make_its_agent_the_last(self):
    pear, now = self.repo("code", "pear"), time.time()
    self.agent("finished", pear, "idle", ts=now, heard_at=now - 500)
    self.agent("later", pear, "idle", ts=now - 100, heard_at=now - 100)
    e, = facelist.ran()
    self.assertEqual((e.agent, e.last), ("later", now - 100))

  def test_a_harness_that_fails_hides_nothing(self):
    class Broken(harness.Harness):
      def folders(self):
        raise RuntimeError("boom")
    self.ran(self.repo("code", "pear"), 1)
    with mock.patch.dict(harness.ADAPTERS, {"broken": Broken(), "mute": harness.Harness()}):
      self.assertEqual(self.names(), ["pear"])

  def test_a_folder_carries_the_face_its_agent_has(self):
    pin = {"species": "owl", "greek": "\u03c0"}
    self.agent("a", self.folder("notes"), face=pin)
    self.assertEqual(facelist.ran()[0].pin, pin)


class UnusedTest(ListCase):
  def test_the_repos_beside_the_known_ones(self):
    self.ran(self.repo("code", "pear"), 1)
    for name in ("Plum", "apple", ".hidden"):
      self.repo("code", name)
    self.repo("code", "deep", "nested")
    self.repo("elsewhere", "fig")
    self.folder("code", "not-a-repo")
    found = facelist.unused(facelist.ran())
    self.assertEqual(self.names(found), ["apple", "Plum"])
    self.assertEqual((found[0].ran, found[0].agent, found[0].last, found[0].folders), (False, None, None, 0))

  def test_the_folders_macos_guards_are_not_looked_into(self):
    self.ran(self.repo("dots"), 1)
    self.repo("Documents")
    self.repo("fig")
    self.assertEqual(self.names(facelist.unused(facelist.ran())), ["fig"])

  def test_folders_outside_git_lead_nowhere(self):
    self.ran(self.folder("notes"), 1)
    self.repo("fig")
    self.assertEqual(facelist.unused(facelist.ran()), [])


class PlaceTest(ListCase):
  def test_a_submodule_has_no_folder_of_its_own(self):
    top = self.repo("code", "pear")
    sub, real = self.folder("code", "pear", "lib"), self.folder("code", "pear", ".git", "modules", "lib")
    with open(os.path.join(real, "HEAD"), "w") as f:
      f.write("ref: refs/heads/main\n")
    with open(os.path.join(sub, ".git"), "w") as f:
      f.write("gitdir: ../.git/modules/lib\n")
    self.assertEqual(gitinfo.place(sub), ("lib", None))
    self.assertEqual(gitinfo.place(os.path.join(top, "src")), ("pear", top))
    self.assertEqual(gitinfo.place(self.home), (None, None))
    for odd in ("", None, "relative", 7):
      self.assertEqual(gitinfo.place(odd), (None, None))


class SettleTest(ListCase):
  def test_the_folders_of_an_old_file_keep_their_face(self):
    os.makedirs(store.state_root())
    with open(faces.old_path(), "w") as f:
      f.write('{"species": {%s}, "greek": {}}' % ", ".join(
        '"r%d": "%s"' % (i, n) for i, n in enumerate(faces.glyphs.ORIGINAL)))
    notes = self.folder("notes")
    self.ran(notes, 1)
    facelist.settle()
    want = faces.glyphs.ORIGINAL[faces._crc(notes) % 8]
    self.assertEqual(faces.folder(notes)["species"], want)
    with mock.patch.object(facelist, "ran", side_effect=AssertionError):
      facelist.settle()

  def test_it_does_nothing_for_a_new_file(self):
    with mock.patch.object(facelist, "ran", side_effect=AssertionError):
      facelist.settle()

  def test_agents_in_two_folders_never_get_the_same_face(self):
    homes = [self.folder("n%d" % i) for i in range(12)]
    got = [home.pin({"id": "s%d" % i, "state": "idle", "cwd": d})["face"] for i, d in enumerate(homes)]
    self.assertEqual(len({f["species"] for f in got}), 12)
    self.assertEqual(faces.Book().saved[("dir", homes[3])], got[3])

  def test_a_repo_has_one_from_its_first_agent_on(self):
    got = home.pin({"id": "s", "state": "idle", "cwd": self.repo("code", "pear")})
    self.assertEqual(got["face"], {"repo": "pear"})
    self.assertEqual(set(faces.Book().saved[("repo", "pear")]), {"species", "greek"})

  def test_nor_in_temporary_ones_which_are_not_remembered(self):
    with mock.patch.object(facelist, "_nowhere", return_value=(self.home + "/",)):
      for i in range(12):
        r = home.pin({"id": "s%d" % i, "state": "idle", "ts": 1, "state_since": 1, "source": "fake",
                      "cwd": self.folder("n%d" % i)})
        store.save(r)
    got = [r["face"]["species"] for r in store.load_all()]
    self.assertEqual((len(got), len(set(got))), (12, 12))
    self.assertEqual([ref for ref in faces.Book().saved if ref[0] == "dir"], [])


if __name__ == "__main__":
  unittest.main()
