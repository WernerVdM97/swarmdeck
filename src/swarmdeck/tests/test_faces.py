import json
import multiprocessing
import os
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from swarmdeck import faces, store
from swarmdeck.ui import glyphs

DELTA, ZETA, PI, THETA, OMEGA = "\u03b4", "\u03b6", "\u03c0", "\u0398", "\u03a9"


def _race(root, repo, barrier, out):
  os.environ["SWD_STATE_DIR"] = root
  barrier.wait()
  out.put((repo, faces.species(repo), faces.greek(repo)))


class FacesCase(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.root = os.path.join(self.tmp, "state")
    p = mock.patch.dict(os.environ, {"SWD_STATE_DIR": self.root})
    p.start()
    self.addCleanup(p.stop)
    self.path = os.path.join(self.root, "faces.json")

  def saved(self):
    with open(self.path) as f:
      return json.load(f)

  def write(self, text):
    os.makedirs(self.root, exist_ok=True)
    with open(self.path, "w") as f:
      f.write(text)


class PathTest(FacesCase):
  def test_lives_in_the_state_root(self):
    self.assertEqual(faces.faces_path(), os.path.join(store.state_root(), "faces.json"))
    self.assertEqual(faces.faces_path(), self.path)

  def test_nothing_written_without_a_repo(self):
    self.assertEqual(faces.species(""), "robot")
    self.assertFalse(os.path.exists(self.root))

  def test_permissions(self):
    faces.face("acmepc", "nerd")
    self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
    self.assertEqual(stat.S_IMODE(os.stat(self.root).st_mode), 0o700)


  def test_lock_is_private(self):
    faces.face("acmepc", "nerd")
    self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.root, "faces.lock")).st_mode), 0o600)

  def test_existing_lock_is_tightened(self):
    os.makedirs(self.root)
    lock = os.path.join(self.root, "faces.lock")
    with open(lock, "w"):
      pass
    os.chmod(lock, 0o644)
    faces.face("acmepc", "nerd")
    self.assertEqual(stat.S_IMODE(os.stat(lock).st_mode), 0o600)

  def test_existing_root_keeps_its_mode(self):
    os.makedirs(self.root)
    os.chmod(self.root, 0o755)
    faces.face("acmepc", "nerd")
    self.assertEqual(stat.S_IMODE(os.stat(self.root).st_mode), 0o755)
    self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)


class PlainTierTest(FacesCase):
  def test_name_sound_letters(self):
    # ux.md round 8: devtools delta, observer omega, acmepc pi, notes theta
    for repo, letter in (("acmepc", PI), ("devtools", DELTA), ("observer", OMEGA), ("notes", THETA)):
      self.assertEqual(faces.face(repo, "plain"), letter, repo)

  def test_sound_letter_is_independent_of_order(self):
    self.assertEqual(faces.face("devtools", "plain"), DELTA)

  def test_taken_sound_falls_to_the_next_free_letter(self):
    faces.face("devtools", "plain")
    # d is taken; a, s, h make no sound: first free letter of the set
    self.assertEqual(faces.face("dash", "plain"), ZETA)

  def test_later_sound_in_the_name_is_tried_before_the_next_free(self):
    faces.face("devtools", "plain")
    faces.face("observer", "plain")
    # d taken, o taken, then t is free
    self.assertEqual(faces.face("dot-orb-test", "plain"), THETA)

  def test_every_face_is_a_greek_letter_until_the_set_runs_out(self):
    got = [faces.face("repo%d" % i, "plain") for i in range(10)]
    self.assertEqual(sorted(got), sorted(glyphs.GREEK))

  def test_exhausted_set_reuses_the_least_used_letter(self):
    for i in range(10):
      faces.face("repo%d" % i, "plain")
    self.assertEqual(faces.face("repo10", "plain"), glyphs.GREEK[0])
    self.assertEqual(faces.face("repo11", "plain"), glyphs.GREEK[1])

  def test_no_repo_is_a_hash(self):
    self.assertEqual(faces.face("", "plain"), "#")
    self.assertEqual(faces.face(None, "plain"), "#")

  def test_plain_face_never_pua(self):
    for i in range(12):
      for ch in faces.face("repo%d" % i, "plain"):
        self.assertFalse(0xE000 <= ord(ch) <= 0xF8FF or ord(ch) >= 0xF0000)


class NerdTierTest(FacesCase):
  def test_first_free_species_in_pool_order(self):
    got = [faces.species(r) for r in ("acmepc", "devtools", "observer", "notes")]
    self.assertEqual(got, ["robot", "invader", "alien", "ghost"])

  def test_face_is_the_species_glyph(self):
    self.assertEqual(faces.face("acmepc", "nerd"), "\U000F06A9")
    self.assertEqual(faces.face("devtools", "nerd"), "\U000F0BC9")

  def test_species_are_distinct_until_the_pool_runs_out(self):
    got = [faces.species("repo%d" % i) for i in range(8)]
    self.assertEqual(len(set(got)), 8)

  def test_exhausted_pool_reuses_the_least_used_species(self):
    for i in range(8):
      faces.species("repo%d" % i)
    self.assertEqual(faces.species("repo8"), "robot")
    self.assertEqual(faces.species("repo9"), "invader")

  def test_no_repo_is_the_first_species(self):
    self.assertEqual(faces.face(None, "nerd"), "\U000F06A9")

  def test_assigning_one_tier_assigns_both(self):
    faces.face("acmepc", "plain")
    data = self.saved()
    self.assertEqual(data["species"], {"acmepc": "robot"})
    self.assertEqual(data["greek"], {"acmepc": PI})


class StabilityTest(FacesCase):
  def test_same_repo_same_face(self):
    a = (faces.face("acmepc", "nerd"), faces.face("acmepc", "plain"))
    faces.face("other", "nerd")
    self.assertEqual((faces.face("acmepc", "nerd"), faces.face("acmepc", "plain")), a)

  def test_persisted(self):
    faces.face("devtools", "nerd")
    faces.face("acmepc", "nerd")
    self.assertEqual(self.saved(), {
      "greek": {"devtools": DELTA, "acmepc": PI},
      "species": {"devtools": "robot", "acmepc": "invader"},
    })

  def test_face_on_disk_wins_over_a_fresh_assignment(self):
    self.write(json.dumps({"species": {"acmepc": "owl"}, "greek": {"acmepc": OMEGA}}))
    self.assertEqual(faces.species("acmepc"), "owl")
    self.assertEqual(faces.face("acmepc", "plain"), OMEGA)
    self.assertEqual(faces.species("fresh"), "robot")

  def test_taken_on_disk_counts_as_used(self):
    self.write(json.dumps({"species": {"acmepc": "robot"}, "greek": {"acmepc": DELTA}}))
    self.assertEqual(faces.species("other"), "invader")
    self.assertEqual(faces.face("dash", "plain"), ZETA)


class RobustnessTest(FacesCase):
  def test_corrupt_file_is_treated_as_empty_and_rewritten(self):
    self.write("{not json")
    self.assertEqual(faces.species("acmepc"), "robot")
    self.assertEqual(self.saved()["species"], {"acmepc": "robot"})

  def test_wrong_shape_is_treated_as_empty(self):
    self.write("[1, 2]")
    self.assertEqual(faces.face("devtools", "plain"), DELTA)
    self.write(json.dumps({"species": ["x"], "greek": "y"}))
    self.assertEqual(faces.species("devtools"), "robot")

  def test_unknown_species_or_letter_on_disk_is_reassigned(self):
    self.write(json.dumps({"species": {"acmepc": "dragon"}, "greek": {"acmepc": "q"}}))
    self.assertEqual(faces.species("acmepc"), "robot")
    self.assertEqual(faces.face("acmepc", "plain"), PI)

  def test_tier_validated(self):
    with self.assertRaises(ValueError):
      faces.face("acmepc", "emoji")

  def test_no_temp_files_left_behind(self):
    faces.face("acmepc", "nerd")
    self.assertEqual(sorted(n for n in os.listdir(self.root) if not n.endswith(".lock")), ["faces.json"])


class NeverRaiseTest(FacesCase):
  """A state root that cannot be written still gives a face: the in-memory pick."""

  def block_with_a_file(self):
    blocker = os.path.join(self.tmp, "blocker")
    with open(blocker, "w"):
      pass
    return os.path.join(blocker, "state")

  def block_read_only(self):
    os.makedirs(self.root)
    os.chmod(self.root, 0o500)
    self.addCleanup(os.chmod, self.root, 0o700)
    if os.access(self.root, os.W_OK):
      self.skipTest("root ignores directory modes")
    return self.root

  def check(self, root):
    with mock.patch.dict(os.environ, {"SWD_STATE_DIR": root}):
      self.assertEqual(faces.species("acmepc"), "robot")
      self.assertEqual(faces.greek("acmepc"), PI)
      self.assertEqual(faces.face("acmepc", "nerd"), "\U000F06A9")
      self.assertEqual(faces.face("acmepc", "plain"), PI)

  def test_root_under_a_file(self):
    self.check(self.block_with_a_file())

  def test_read_only_root(self):
    self.check(self.block_read_only())

  def test_pick_still_avoids_faces_already_on_disk(self):
    os.makedirs(self.root)
    self.write(json.dumps({"species": {"a": "robot"}, "greek": {"a": DELTA}}))
    os.chmod(self.root, 0o500)
    self.addCleanup(os.chmod, self.root, 0o700)
    if os.access(self.root, os.W_OK):
      self.skipTest("root ignores directory modes")
    self.assertEqual(faces.species("b"), "invader")
    self.assertEqual(faces.face("dash", "plain"), ZETA)


class DurabilityTest(FacesCase):
  def test_fsync_before_replace(self):
    calls = []
    real_fsync, real_replace = os.fsync, os.replace
    with mock.patch.object(os, "fsync", side_effect=lambda fd: (calls.append("fsync"), real_fsync(fd))[1]), \
         mock.patch.object(os, "replace", side_effect=lambda a, b: (calls.append("replace"), real_replace(a, b))[1]):
      faces.face("acmepc", "nerd")
    self.assertIn("fsync", calls)
    self.assertLess(calls.index("fsync"), calls.index("replace"))

  def test_unparseable_file_is_kept_as_bad_before_rewrite(self):
    self.write("{not json")
    faces.species("acmepc")
    with open(self.path + ".bad") as f:
      self.assertEqual(f.read(), "{not json")
    self.assertEqual(stat.S_IMODE(os.stat(self.path + ".bad").st_mode), 0o600)
    self.assertEqual(self.saved()["species"], {"acmepc": "robot"})

  def test_wrong_top_level_shape_is_kept_too(self):
    self.write("[1, 2]")
    faces.species("acmepc")
    with open(self.path + ".bad") as f:
      self.assertEqual(f.read(), "[1, 2]")

  def test_good_or_missing_file_leaves_no_bad_copy(self):
    faces.species("acmepc")
    faces.species("other")
    self.assertFalse(os.path.exists(self.path + ".bad"))


class ConcurrencyTest(FacesCase):
  def test_parallel_first_sight_gets_distinct_faces(self):
    ctx = multiprocessing.get_context("fork")
    n = 8
    barrier, out = ctx.Barrier(n), ctx.Queue()
    procs = [ctx.Process(target=_race, args=(self.root, "repo%d" % i, barrier, out)) for i in range(n)]
    for p in procs:
      p.start()
    got = [out.get(timeout=30) for _ in procs]
    for p in procs:
      p.join(30)
      self.assertEqual(p.exitcode, 0)
    self.assertEqual(len({sp for _, sp, _ in got}), n)
    self.assertEqual(len({gr for _, _, gr in got}), n)
    saved = self.saved()
    for repo, sp, gr in got:
      self.assertEqual(saved["species"][repo], sp)
      self.assertEqual(saved["greek"][repo], gr)


class SourceTest(unittest.TestCase):
  def test_no_raw_non_ascii_in_source(self):
    with open(faces.__file__, "rb") as f:
      self.assertTrue(all(b < 128 for b in f.read()))


class FreeFaceTest(FacesCase):
  def test_a_session_outside_any_repo_gets_a_face_no_repo_holds(self):
    taken_s = {faces.species("r%d" % i) for i in range(3)}
    taken_g = {faces.greek("r%d" % i) for i in range(3)}
    for aid in ("a", "b", "c", "d"):
      self.assertNotIn(faces.free_face(aid, glyphs.NERD), taken_s)
      self.assertNotIn(faces.free_face(aid, glyphs.PLAIN), taken_g)
    self.assertEqual(faces.free_face("a", glyphs.NERD), faces.free_face("a", glyphs.NERD))

  def test_it_is_never_saved(self):
    faces.species("r0")
    before = faces._read()
    faces.for_agent(None, "x", glyphs.NERD)
    self.assertEqual(faces._read(), before)

  def test_for_agent_prefers_the_repo(self):
    self.assertEqual(faces.for_agent("r0", "x", glyphs.PLAIN), faces.greek("r0"))


if __name__ == "__main__":
  unittest.main()
