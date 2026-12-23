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
    self.path = os.path.join(self.root, "faces2.json")
    self.old = os.path.join(self.root, "faces.json")

  def saved(self, path=None):
    with open(path or self.path) as f:
      return json.load(f)

  def write(self, text, path=None):
    os.makedirs(self.root, exist_ok=True)
    with open(path or self.path, "w") as f:
      f.write(text)


class PathTest(FacesCase):
  def test_lives_in_the_state_root(self):
    self.assertEqual(faces.faces_path(), os.path.join(store.state_root(), "faces2.json"))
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

  def test_a_section_of_another_shape_is_kept_aside(self):
    text = json.dumps({"species": ["x"], "greek": {}, "other": {"dirs": "x"}, "hidden": 1})
    self.write(text)
    faces.species("devtools")
    with open(self.path + ".bad") as f:
      self.assertEqual(f.read(), text)

  def test_tier_validated(self):
    with self.assertRaises(ValueError):
      faces.face("acmepc", "emoji")

  def test_no_temp_files_left_behind(self):
    faces.face("acmepc", "nerd")
    self.assertEqual(sorted(n for n in os.listdir(self.root) if not n.endswith(".lock")), ["faces2.json"])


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
    faces.species("a"), faces.species("b")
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

  def deal(self, refs, key="species"):
    """Deals with what the refs have, and gives (how many change, how many do not)."""
    saved = faces.Book().saved
    first = [(ref, saved.get(ref, {})) for ref in refs]
    plan, all_ = faces.plan_deal(first, key), len([f for f in saved.values() if key in f])
    self.assertTrue(faces.deal(first, key, plan))
    now = faces.Book().saved
    self.assertEqual({ref: (saved[ref][key], now[ref][key]) for ref in now if saved[ref][key] != now[ref][key]}, plan)
    return len(plan), all_ - len(plan)

  def test_it_ends_every_repeat(self):
    self.state(a="owl", b="owl", c="owl", d="robot")
    refs = repos("a", "b", "c", "d")
    self.assertEqual(self.deal(refs), (2, 2))
    self.assertEqual(self.saved()["species"], {"a": "owl", "b": "invader", "c": "alien", "d": "robot"})
    self.assertEqual(self.deal(refs), (0, 4))
    self.assertEqual(set(self.saved()["greek"].values()), {DELTA})

  def test_it_moves_every_repo_to_the_chosen_set(self):
    self.state(a="owl", b="corn", c="robot", gone="ghost")
    faces.choose_set("harvest")
    self.deal(repos("a", "b", "c"))  # and to what is not listed, last
    self.assertEqual(self.saved()["species"], {"a": "apple", "b": "corn", "c": "cherries", "gone": "citrus"})

  def test_the_first_repos_get_the_chosen_set_when_it_is_too_small(self):
    names = ["r%02d" % i for i in range(20)]
    self.state(**dict({n: "robot" for n in names}, r19="apple", r18="cat"))
    faces.choose_set("harvest")
    self.deal(repos(*names))
    got = self.saved()["species"]
    self.assertEqual({got[n] for n in names[:14]}, set(SETS["harvest"]))
    self.assertEqual(len(set(got.values())), 20)
    self.assertEqual(got["r18"], "cat")

  def test_repeats_only_when_there_are_more_repos_than_glyphs(self):
    names = ["r%02d" % i for i in range(70)]
    self.state(**{n: "owl" for n in names})
    self.deal(repos(*names))
    got = [self.saved()["species"][n] for n in names]
    self.assertEqual(len(set(got[:64])), 64)
    self.assertEqual(max(got.count(g) for g in got), 2)

  def test_letters(self):
    self.state(devtools="owl", dash="owl", pear="owl")
    self.deal(repos("dash", "devtools", "pear"), "greek")
    self.assertEqual(self.saved()["greek"], {"dash": DELTA, "devtools": THETA, "pear": PI})
    self.assertEqual(set(self.saved()["species"].values()), {"owl"})

  def test_folders_and_the_group_are_dealt_too(self):
    self.state(a="owl")
    faces.choose(("dir", "/n"), {"species": "owl", "greek": PI})
    faces.group("/papers")
    faces.choose(faces.OTHER, {"species": "owl"})
    self.deal([("dir", "/n"), ("repo", "a"), faces.OTHER])
    s = self.saved()
    self.assertEqual((s["dirs"]["/n"]["species"], s["species"]["a"], s["other"]["species"]),
                     ("owl", "robot", "invader"))

  def test_a_face_that_is_only_on_a_record_counts(self):
    self.state(a="owl")
    first = [(("repo", "a"), {"species": "owl"}), (("dir", "/n"), {"species": "owl", "greek": PI})]
    self.assertEqual(faces.plan_deal(first, "species"), {("dir", "/n"): ("owl", "robot")})
    faces.deal(first, "species")
    self.assertEqual(faces.folder("/n", {"species": "owl", "greek": PI}), {"species": "robot", "greek": PI})
    faces.undo()
    self.assertEqual(faces.folder("/n", {"species": "owl", "greek": PI}), {"species": "owl", "greek": PI})

  def test_nothing_is_dealt_when_the_plan_is_out_of_date(self):
    self.state(a="owl", b="owl")
    first = [(ref, {}) for ref in repos("a", "b")]
    plan = faces.plan_deal(first, "species")
    faces.choose(("repo", "b"), {"species": "cat"})
    before = self.saved()
    self.assertFalse(faces.deal(first, "species", plan))
    self.assertEqual(self.saved(), before)

  def test_undo(self):
    self.state(a="owl", b="owl", c="owl", gone="ufo")
    before = self.saved()
    faces.choose_set("harvest")
    self.assertIsNone(faces.Book().undo)
    self.assertEqual(self.deal(repos("a", "b", "c")), (4, 0))
    faces.choose(("repo", "b"), {"species": "cat"})  # since
    late = faces.species("late")
    key, back, since = faces.Book().undo
    self.assertEqual((key, since), ("species", 1))
    self.assertEqual(back, {("repo", "a"): "owl", ("repo", "c"): "owl", ("repo", "gone"): "ufo"})
    faces.undo()
    s = self.saved()
    self.assertEqual(s["species"], dict(before["species"], b="cat", late=late))
    self.assertNotIn("undo", s)
    faces.undo()  # nothing left to do
    self.assertEqual(self.saved(), s)

  def test_an_undo_this_version_cannot_read_is_none(self):
    self.state(a="owl")
    for odd in (1, {}, {"key": "species"}, {"key": "hue", "faces": []}, {"key": "species", "faces": [7]},
                {"key": "species", "faces": [["repo", "a", 1, "owl"]]},
                {"key": "species", "faces": [["repo", "a", "dragon", "owl"]]}):
      self.write(json.dumps({"species": {"a": "owl"}, "greek": {}, "set": "arcade", "undo": odd}))
      self.assertIsNone(faces.Book().undo, odd)


class LaterVersionTest(FacesCase):
  """What a later version wrote: drawn with a stand-in, and never lost."""
  LATER = {"version": 0, "species": {"a": "dragon", "b": 7, "c": "robot"}, "greek": {"a": "q", "c": DELTA},
           "set": "later", "later": {"x": [1]}, "empty": [], "hidden": [7, "/h", "rel"],
           "dirs": {"/n": {"species": "dragon", "greek": PI, "mood": "good"}, "/m": "dragon",
                    "rel": {"species": "owl"}},
           "other": {"dirs": ["/papers", 7], "species": "dragon", "greek": PI, "mood": "bad"}}

  def setUp(self):
    super().setUp()
    self.write(json.dumps(self.LATER))

  def kept(self, was, now, but=()):
    """Everything in was is still in now."""
    if isinstance(was, dict):
      for k, v in was.items():
        if k not in but:
          self.assertIn(k, now)
          self.kept(v, now[k], but)
    elif isinstance(was, list):
      self.assertEqual([v for v in was if v not in now], [])
    else:
      self.assertEqual(was, now)

  def test_every_write_keeps_all_of_it(self):
    for ref in ("a", "b", "c", "fresh"):
      faces.face(ref, "nerd"), faces.face(ref, "plain")
    for home in ("/n", "/m", "/papers/x", "/new"):
      faces.give(home)
    faces.settle([("/old", None)])
    faces.hide("/x")
    faces.group("/y")
    faces.ungroup("/y")
    faces.choose(("repo", "c"), {"species": "cat"})
    faces.choose(("dir", "/new"), {"species": "dog"})
    book = faces.Book()
    faces.deal(list(book.saved.items()), "species")
    faces.undo()
    self.kept(self.LATER, self.saved(), ("c",))
    self.assertFalse(os.path.exists(self.path + ".bad"))

  def test_a_stand_in_is_free_and_does_not_move(self):
    before = {r: faces.species(r) for r in "abc"}
    self.assertEqual(len(set(before.values())), 3)
    self.assertEqual(faces.folder("/n")["greek"], PI)
    names = ["r%d" % i for i in range(30)]
    got = [faces.species(r) for r in names]
    self.assertEqual({r: faces.species(r) for r in "abc"}, before)
    self.assertEqual(len(set(got) | set(before.values())), 33)

  def test_the_users_own_pick_replaces_it_and_the_old_file_is_kept(self):
    faces.choose(("repo", "a"), {"species": "cat"})
    self.assertEqual(faces.species("a"), "cat")
    self.assertEqual(self.saved()["greek"]["a"], "q")
    self.assertEqual(self.saved(self.path + ".bad"), self.LATER)


class OldProcessTest(FacesCase):
  """swd from before the sets still runs: it draws from faces.json and rewrites it whole."""

  def old_draws(self, repo):
    """What its faces._lookup did."""
    try:
      data = self.saved(self.old)
    except OSError:
      data = {}
    pools = {"species": glyphs.ORIGINAL, "greek": glyphs.GREEK}
    data = {key: {r: v for r, v in data.get(key, {}).items() if v in pool} for key, pool in pools.items()}
    for key, pool in pools.items():
      taken = list(data[key].values())
      data[key].setdefault(repo, min(pool, key=lambda v: (taken.count(v), pool.index(v))))
    self.write(json.dumps(data), self.old)
    return data["species"][repo], data["greek"][repo]

  def test_nothing_it_writes_takes_anything_away(self):
    was = {r: self.old_draws(r) for r in ("a", "b", "c")}
    self.assertEqual({r: (faces.species(r), faces.greek(r)) for r in was}, was)
    faces.choose_set("critters")
    faces.choose(("repo", "a"), {"species": "cat"})
    faces.group("/papers")
    faces.hide("/n")
    fresh = faces.species("fresh")
    before = self.saved()
    for repo in ("a", "b", "fresh", "late"):
      self.old_draws(repo)
    self.assertEqual(self.saved(), before)
    self.assertEqual((faces.species("a"), faces.species("fresh")), ("cat", fresh))

  def test_a_repo_it_adds_keeps_the_face_it_gave(self):
    self.old_draws("a")
    faces.species("mine")
    late = self.old_draws("late")
    self.assertEqual((faces.species("late"), faces.greek("late")), late)
    self.assertIn(("repo", "late"), faces.Book().saved)
    faces.species("next")
    self.assertEqual(self.saved()["species"]["late"], late[0])
    self.old_draws("late")
    faces.choose(("repo", "late"), {"species": "cat"})
    self.assertEqual(faces.species("late"), "cat")

  def test_faces_json_is_never_written(self):
    self.old_draws("a")
    before = self.saved(self.old)
    faces.species("b")
    faces.choose(("repo", "a"), {"species": "cat"})
    faces.settle([("/n", None)])
    faces.deal([(("repo", "a"), {})], "species")
    self.assertEqual(self.saved(self.old), before)

  def test_a_faces_json_that_cannot_be_read(self):
    self.write("{not json", self.old)
    self.assertEqual(faces.species("a"), "robot")
    self.assertEqual(self.saved()["set"], "arcade")

  def test_it_helps_when_the_new_file_is_broken(self):
    self.old_draws("a")
    self.old_draws("b")
    self.write("{not json")
    self.assertEqual(faces.species("b"), "invader")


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

  def test_a_folder_gets_a_face_of_its_own_at_its_first_agent(self):
    faces.species("a")
    homes = ["/f%d" % i for i in range(40)]
    got = [faces.give(home)["species"] for home in homes]
    self.assertEqual(len(set(got + ["robot"])), 41)
    self.assertEqual([faces.give(home)["species"] for home in homes], got)
    self.assertEqual(faces.give("/n", self.PIN), self.PIN)
    self.assertEqual(self.saved()["dirs"]["/n"], self.PIN)

  def test_a_folder_not_worth_keeping_still_gets_a_free_one(self):
    faces.species("a")
    held = [faces.give("/tmp/x", keep=False)]
    for i in range(20):
      held.append(faces.give("/tmp/x%d" % i, None, held + [{"repo": "a"}, {"species": []}], False))
    self.assertEqual(len({f["species"] for f in held} | {"robot"}), 22)
    self.assertNotIn("dirs", self.saved())

  def test_a_folder_in_the_group_gets_its_own_when_it_comes_out(self):
    faces.group("/papers")
    shared = faces.give("/papers/a")
    self.assertNotIn("dirs", self.saved())
    self.assertEqual(faces.folder("/papers/b"), shared)
    faces.ungroup("/papers", ["/papers/a", "/papers/b", "/elsewhere"])
    got = [faces.folder("/papers/" + n, shared)["species"] for n in "ab"]
    self.assertEqual(len(set(got)), 2)
    self.assertEqual(set(self.saved()["dirs"]), {"/papers/a", "/papers/b"})


class UpgradeTest(FacesCase):
  """From a faces.json of before the sets: eight species, repeats, no folders."""
  FULL = {"r%d" % i: n for i, n in enumerate(glyphs.ORIGINAL)}

  def old_rule(self, path, species=()):
    n = faces._crc(path) % 8
    ring = glyphs.ORIGINAL[n:] + glyphs.ORIGINAL[:n]
    return next((v for v in ring if v not in species), ring[0])

  def test_repeats_stay_and_new_repos_get_free_ones(self):
    species = dict(self.FULL, x="owl", y="owl")
    self.write(json.dumps({"species": species, "greek": {r: DELTA for r in species}}), self.old)
    self.assertEqual({r: faces.species(r) for r in species}, species)
    self.assertFalse(os.path.exists(self.path))  # drawing what is there saves nothing
    self.assertEqual(faces.species("fresh"), "controller")
    self.assertEqual({r: v for r, v in self.saved()["species"].items() if r != "fresh"}, species)

  def test_a_folder_keeps_what_it_got_from_the_old_rule(self):
    for species in (self.FULL, {"a": "robot"}):
      with self.subTest(len(species)):
        if os.path.exists(self.path):
          os.unlink(self.path)
        self.write(json.dumps({"species": species, "greek": {}}), self.old)
        self.assertTrue(faces.unsettled())
        pin = {"species": "ufo", "greek": PI}
        homes = ["/n%d" % i for i in range(9)]
        folders = [(home, None) for home in homes] + [("/live", pin)]
        want = {home: self.old_rule(home, species.values()) for home in homes}
        book = faces.Book(folders=folders)  # looking already shows them
        self.assertEqual({home: book.has(("dir", home))["species"] for home in homes}, want)
        faces.choose(("repo", "a"), {"species": species.get("a", "cat")})
        self.assertTrue(faces.unsettled())
        faces.settle(folders)
        self.assertFalse(faces.unsettled())
        self.assertEqual({home: faces.folder(home)["species"] for home in homes}, want)
        self.assertEqual(faces.folder("/live"), pin)
        self.assertNotIn(faces.folder("/new")["species"], set(want.values()) | {"ufo"})
        faces.settle([("/late", None)])  # once
        self.assertNotIn("/late", self.saved()["dirs"])

  def test_a_new_install_has_nothing_to_carry_over(self):
    self.assertFalse(faces.unsettled())
    faces.species("a")
    self.assertFalse(faces.unsettled())


if __name__ == "__main__":
  unittest.main()
