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

  def test_a_used_up_set_is_followed_by_the_others(self):
    got = [faces.species("repo%d" % i) for i in range(len(glyphs.SPECIES))]
    self.assertEqual(got, [n for n, _ in glyphs.SPECIES])

  def test_only_when_every_set_is_used_up_the_least_used_repeats(self):
    for i in range(len(glyphs.SPECIES)):
      faces.species("repo%d" % i)
    self.assertEqual(faces.species("late0"), "robot")
    self.assertEqual(faces.species("late1"), "invader")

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
      "set": "arcade",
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


CARROT, OWL = dict(glyphs.SPECIES)["carrot"], dict(glyphs.SPECIES)["owl"]
SETS = {name: [n for n, _ in members] for name, members in glyphs.SETS}


def repos(*names):
  return [("repo", n) for n in names]


class SetsTest(FacesCase):
  def test_a_saved_face_of_any_set_survives_the_next_deal(self):
    self.write(json.dumps({"species": {"a": "carrot"}, "greek": {"a": PI}}))
    self.assertEqual(faces.species("b"), "robot")
    self.assertEqual(faces.species("a"), "carrot")
    self.assertEqual(self.saved()["species"], {"a": "carrot", "b": "robot"})
    self.assertEqual(faces.face("a", "nerd"), CARROT)

  def test_what_this_version_does_not_know_stays_in_the_file(self):
    old = {"species": {"a": "dragon", "b": 7}, "greek": {"a": "q"}, "later": {"x": [1]},
           "dirs": {"/n": {"species": "dragon", "greek": PI, "mood": "good"}}}
    self.write(json.dumps(old))
    self.assertEqual(faces.species("c"), "robot")  # nor does it raise
    now = self.saved()
    self.assertEqual(now["species"], {"a": "dragon", "c": "robot"})
    self.assertEqual((now["greek"]["a"], now["later"], now["dirs"]), ("q", {"x": [1]}, old["dirs"]))

  def test_an_agent_with_a_face_of_a_later_set_draws_it(self):
    self.assertEqual(faces.pinned({"species": "carrot", "greek": PI}, "nerd"), CARROT)
    self.assertIsNone(faces.pinned({"species": "dragon", "greek": PI}, "nerd"))

  def test_new_repos_take_from_the_chosen_set_then_from_the_others(self):
    faces.species("old")
    faces.choose_set("harvest")
    got = [faces.species("r%d" % i) for i in range(16)]
    self.assertEqual(got, SETS["harvest"] + ["invader", "alien"])
    self.assertEqual(faces.species("old"), "robot")

  def test_an_unknown_set_reads_as_the_first_and_stays(self):
    self.write(json.dumps({"species": {}, "greek": {}, "set": "later"}))
    self.assertEqual(faces.species("a"), "robot")
    self.assertEqual(self.saved()["set"], "later")
    with self.assertRaises(ValueError):
      faces.choose_set("later")

  def test_a_face_the_user_gave_is_taken_and_may_be_a_repeat(self):
    faces.adopt([(r, None) for r in repos("a", "b")])
    faces.choose(("repo", "b"), {"species": "robot"})
    self.assertEqual([faces.species(r) for r in ("a", "b", "c")], ["robot", "robot", "invader"])
    faces.choose(("repo", "new"), {"species": "alien", "greek": OMEGA})
    self.assertEqual((faces.species("new"), faces.greek("new")), ("alien", OMEGA))
    self.assertEqual(faces.species("d"), "ghost")

  def test_an_unknown_pick_is_not_saved(self):
    faces.choose(("repo", "a"), {"species": "dragon", "greek": "q"})
    self.assertFalse(os.path.exists(self.path))


class DealTest(FacesCase):
  def state(self, **species):
    self.write(json.dumps({"species": species, "greek": {r: DELTA for r in species}, "set": "arcade"}))

  def test_it_ends_every_repeat(self):
    self.state(a="owl", b="owl", c="owl", d="robot")
    refs = repos("a", "b", "c", "d")
    self.assertEqual(faces.plan_deal(refs, "species"), (2, 2))
    faces.deal(refs, "species")
    self.assertEqual(self.saved()["species"], {"a": "owl", "b": "invader", "c": "alien", "d": "robot"})
    self.assertEqual(faces.plan_deal(refs, "species"), (0, 4))
    self.assertEqual(set(self.saved()["greek"].values()), {DELTA})

  def test_it_moves_every_repo_to_the_chosen_set(self):
    self.state(a="owl", b="corn", c="robot", gone="ghost")
    faces.choose_set("harvest")
    faces.deal(repos("a", "b", "c"), "species")  # and to what is not listed, last
    self.assertEqual(self.saved()["species"], {"a": "apple", "b": "corn", "c": "cherries", "gone": "citrus"})

  def test_the_first_repos_get_the_chosen_set_when_it_is_too_small(self):
    names = ["r%02d" % i for i in range(20)]
    self.state(**dict({n: "robot" for n in names}, r19="apple", r18="cat"))
    faces.choose_set("harvest")
    faces.deal(repos(*names), "species")
    got = self.saved()["species"]
    self.assertEqual({got[n] for n in names[:14]}, set(SETS["harvest"]))
    self.assertEqual(len(set(got.values())), 20)
    self.assertEqual(got["r18"], "cat")

  def test_repeats_only_when_there_are_more_repos_than_glyphs(self):
    names = ["r%02d" % i for i in range(70)]
    self.state(**{n: "owl" for n in names})
    faces.deal(repos(*names), "species")
    got = [self.saved()["species"][n] for n in names]
    self.assertEqual(len(set(got[:64])), 64)
    self.assertEqual(max(got.count(g) for g in got), 2)

  def test_letters(self):
    self.state(devtools="owl", dash="owl", pear="owl")
    faces.deal(repos("dash", "devtools", "pear"), "greek")
    self.assertEqual(self.saved()["greek"], {"dash": DELTA, "devtools": THETA, "pear": PI})
    self.assertEqual(set(self.saved()["species"].values()), {"owl"})

  def test_folders_and_the_group_are_dealt_too(self):
    self.state(a="owl")
    faces.adopt([(("dir", "/n"), {"species": "owl", "greek": PI})])
    faces.group("/papers")
    faces.choose(faces.OTHER, {"species": "owl"})
    faces.deal([("dir", "/n"), ("repo", "a"), faces.OTHER], "species")
    s = self.saved()
    self.assertEqual((s["dirs"]["/n"]["species"], s["species"]["a"], s["other"]["species"]), ("owl", "robot", "invader"))


class FolderTest(FacesCase):
  """Folders outside git: what the user saves for them wins over what their agents carry."""
  PIN = {"species": "ghost", "greek": PI}

  def agent(self, home, id="x"):
    return {"id": id, "home": home, "face": dict(self.PIN)}

  def test_a_saved_face_reaches_the_agents_there(self):
    self.assertEqual(faces.of(self.agent("/n"), "nerd"), faces.drawn(self.PIN, "nerd"))
    faces.choose(("dir", "/n"), {"species": "carrot"})
    self.assertEqual(faces.of(self.agent("/n"), "nerd"), CARROT)
    self.assertEqual(faces.of(self.agent("/n"), "plain"), PI)  # the letter was not chosen
    self.assertEqual(faces.of(self.agent("/n/sub"), "nerd"), faces.drawn(self.PIN, "nerd"))

  def test_the_group_covers_everything_below_it(self):
    faces.choose(("dir", "/papers/a"), {"species": "owl", "greek": DELTA})
    faces.group("/papers/a")
    faces.group("/papers")
    faces.group("/papers/b")
    self.assertEqual(self.saved()["other"]["dirs"], ["/papers"])
    faces.choose(faces.OTHER, {"species": "carrot"})
    for home in ("/papers", "/papers/a", "/papers/a/b"):
      self.assertEqual(faces.of(self.agent(home), "nerd"), CARROT, home)
    self.assertNotEqual(faces.of(self.agent("/papers2"), "nerd"), CARROT)
    self.assertEqual(faces.of({"id": "y", "home": "/papers/r", "face": {"repo": "r"}}, "nerd"),
                     faces.face("r", "nerd"))  # a repo below it keeps its own
    faces.ungroup("/papers")
    self.assertEqual(faces.of(self.agent("/papers/a"), "nerd"), OWL)
    self.assertNotIn("other", self.saved())

  def test_a_group_at_the_root_covers_all(self):
    faces.group("/")
    self.assertTrue(faces.Book().grouped("/anything"))

  def test_a_new_group_takes_a_free_face(self):
    taken = {faces.species("r%d" % i) for i in range(5)}
    faces.group("/papers")
    self.assertNotIn(self.saved()["other"]["species"], taken)

  def test_a_repo_does_not_take_a_saved_folders_face(self):
    faces.choose(("dir", "/n"), {"species": "robot", "greek": PI})
    self.assertEqual((faces.species("p"), faces.greek("p")), ("invader", DELTA))

  def test_hiding_changes_no_face(self):
    before = faces.of(self.agent("/n"), "nerd")
    faces.hide("/n")
    self.assertEqual(faces.Book().hidden, {"/n"})
    self.assertEqual(faces.of(self.agent("/n"), "nerd"), before)
    faces.hide("/n", False)
    self.assertEqual(faces.Book().hidden, set())

  def test_adopting_keeps_what_the_agents_there_show(self):
    faces.species("a")
    faces.adopt([(("repo", "a"), None), (("dir", "/n"), self.PIN), (("dir", "/m"), None), (("repo", "b"), None)])
    s = self.saved()
    self.assertEqual(s["dirs"]["/n"], self.PIN)
    self.assertEqual(len(set(s["species"].values()) | {f["species"] for f in s["dirs"].values()}), 4)


class UpgradeTest(FacesCase):
  """A faces.json from before the sets: eight species, repeats, no `set`."""
  FULL = {"r%d" % i: n for i, n in enumerate(glyphs.ORIGINAL)}

  def old_rule(self, path):
    return glyphs.ORIGINAL[faces._crc(path) % 8]

  def test_repeats_stay_and_new_repos_get_free_ones(self):
    species = dict(self.FULL, x="owl", y="owl")
    self.write(json.dumps({"species": species, "greek": {r: DELTA for r in species}}))
    self.assertEqual({r: faces.species(r) for r in species}, species)
    self.assertEqual(faces.species("fresh"), "controller")
    self.assertEqual({r: v for r, v in self.saved()["species"].items() if r != "fresh"}, species)

  def test_a_folder_keeps_the_repeat_it_got_from_the_old_rule(self):
    self.write(json.dumps({"species": self.FULL, "greek": {}}))
    self.assertTrue(faces.from_before_the_sets())
    pin = {"species": "ufo", "greek": PI}
    faces.settle([("/n", None), ("/live", pin)])
    self.assertFalse(faces.from_before_the_sets())
    self.assertEqual(faces.folder("/n")["species"], self.old_rule("/n"))
    self.assertEqual(faces.folder("/live"), pin)
    self.assertNotIn(faces.folder("/new")["species"], glyphs.ORIGINAL)
    faces.settle([("/late", None)])  # once
    self.assertNotIn("/late", self.saved()["dirs"])

  def test_while_there_are_free_ones_nothing_needs_keeping(self):
    self.write(json.dumps({"species": {"a": self.old_rule("/n")}, "greek": {}}))
    before = faces.pick("/n")
    faces.settle([("/n", None)])
    self.assertNotIn("dirs", self.saved())
    self.assertEqual(faces.pick("/n"), before)
    self.assertIn(before["species"], glyphs.ORIGINAL)

  def test_a_new_file_needs_no_upgrade(self):
    self.assertFalse(faces.from_before_the_sets())
    faces.species("a")
    self.assertFalse(faces.from_before_the_sets())


if __name__ == "__main__":
  unittest.main()
