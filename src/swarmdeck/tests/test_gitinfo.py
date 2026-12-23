"""Git facts: repo, branch, worktree, Jira key, with an on-disk cache."""
import json
import os
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from swarmdeck import gitinfo, store

KEYS = {"repo", "branch", "worktree", "jira", "pr"}


def _clean_env(home):
  env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
  env.update({
    "HOME": home,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_TERMINAL_PROMPT": "0",
  })
  return env


class GitCase(unittest.TestCase):
  def setUp(self):
    self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="swdgit"))
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.home = os.path.join(self.tmp, "home")
    os.makedirs(self.home)
    self.state = os.path.join(self.tmp, "state")
    self.env = _clean_env(self.home)
    env_patch = mock.patch.dict(os.environ, self.env, clear=True)
    env_patch.start()
    self.addCleanup(env_patch.stop)
    os.environ["SWD_STATE_DIR"] = self.state

  def git(self, cwd, *args):
    cmd = ["git", "-c", "user.name=T", "-c", "user.email=t@example.com",
           "-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main"]
    subprocess.run(cmd + list(args), cwd=cwd, env=self.env, check=True,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)

  def make_repo(self, name="myrepo"):
    path = os.path.join(self.tmp, "work", name)
    os.makedirs(path)
    self.git(path, "init", "-q")
    self.git(path, "commit", "-q", "--allow-empty", "-m", "first")
    return path

  def cache_path(self):
    return os.path.join(self.state, "git.json")


class FactsTests(GitCase):
  def test_plain_repo(self):
    repo = self.make_repo()
    f = gitinfo.facts(repo)
    self.assertEqual(set(f), KEYS)
    self.assertEqual(f["repo"], "myrepo")
    self.assertEqual(f["branch"], "main")
    self.assertIsNone(f["worktree"])
    self.assertIsNone(f["jira"])
    self.assertIsNone(f["pr"])

  def test_subdirectory_reports_the_repo(self):
    repo = self.make_repo()
    sub = os.path.join(repo, "a", "b")
    os.makedirs(sub)
    f = gitinfo.facts(sub)
    self.assertEqual((f["repo"], f["branch"]), ("myrepo", "main"))

  def test_jira_from_branch(self):
    repo = self.make_repo()
    self.git(repo, "checkout", "-q", "-b", "AB-1234-thing")
    f = gitinfo.facts(repo)
    self.assertEqual(f["branch"], "AB-1234-thing")
    self.assertEqual(f["jira"], "AB-1234")

  def test_jira_with_prefix_and_other_project(self):
    repo = self.make_repo()
    self.git(repo, "checkout", "-q", "-b", "feature/CD-987_fix-it")
    self.assertEqual(gitinfo.facts(repo)["jira"], "CD-987")

  def test_jira_keys_in_order_distinct_and_filtered(self):
    k = gitinfo.jira_keys
    self.assertEqual(k("AB-1933: dispatch note, CD-5 and AB-1933 again"), ["AB-1933", "CD-5"])
    self.assertEqual(k("Fix UTF-8 export for AB-12"), ["UTF-8", "AB-12"])
    self.assertEqual(k("Fix UTF-8 export for AB-12", frozenset(["AB", "CD"])), ["AB-12"])
    self.assertEqual(k(" ".join("AB-%d" % n for n in range(9))), ["AB-%d" % n for n in range(5)])
    self.assertEqual(k("ab-12 lower, fooAB-1"), [])
    self.assertEqual(k(None), [])
    self.assertEqual(k("x" * 30000 + " AB-1"), [])

  def test_projects_setting(self):
    self.assertEqual(gitinfo.projects(" ab, CD ,,"), frozenset(["AB", "CD"]))
    self.assertEqual(gitinfo.projects(""), frozenset())
    self.assertEqual(gitinfo.projects(None), frozenset())

  def test_jira_parse(self):
    p = gitinfo.parse_jira
    self.assertEqual(p("AB-1234-thing"), "AB-1234")
    self.assertEqual(p("bugfix/AB-1979"), "AB-1979")
    self.assertEqual(p("CD-987"), "CD-987")
    self.assertEqual(p("hotfix/x-AB-12-y"), "AB-12")
    self.assertIsNone(p("main"))
    self.assertIsNone(p("utf-8-fix"))
    self.assertIsNone(p("ab-1234-lower"))
    self.assertIsNone(p("fooAB-12"))
    self.assertIsNone(p("AB-12abc"))
    self.assertIsNone(p(None))

  def test_linked_worktree_reports_parent_repo(self):
    repo = self.make_repo("parent")
    wt = os.path.join(self.tmp, "work", "AB-55-wt")
    self.git(repo, "worktree", "add", "-q", "-b", "AB-55-wt", wt)
    f = gitinfo.facts(wt)
    self.assertEqual(f["repo"], "parent")
    self.assertEqual(f["worktree"], "AB-55-wt")
    self.assertEqual(f["branch"], "AB-55-wt")
    self.assertEqual(f["jira"], "AB-55")
    self.assertIsNone(gitinfo.facts(repo)["worktree"])

  def test_detached_head_is_short_sha(self):
    repo = self.make_repo()
    self.git(repo, "checkout", "-q", "--detach")
    f = gitinfo.facts(repo)
    self.assertRegex(f["branch"], r"^[0-9a-f]{7,12}$")
    self.assertIsNone(f["jira"])

  def test_unborn_branch(self):
    path = os.path.join(self.tmp, "work", "fresh")
    os.makedirs(path)
    self.git(path, "init", "-q")
    f = gitinfo.facts(path)
    self.assertEqual((f["repo"], f["branch"]), ("fresh", "main"))

  def test_not_a_repo(self):
    d = os.path.join(self.tmp, "plain")
    os.makedirs(d)
    f = gitinfo.facts(d)
    self.assertEqual(f, {k: None for k in KEYS})

  def test_missing_dir_and_bad_input(self):
    blank = {k: None for k in KEYS}
    self.assertEqual(gitinfo.facts(os.path.join(self.tmp, "nope")), blank)
    self.assertEqual(gitinfo.facts(""), blank)
    self.assertEqual(gitinfo.facts(None), blank)

  def test_git_missing(self):
    repo = self.make_repo()
    empty = os.path.join(self.tmp, "emptybin")
    os.makedirs(empty)
    with mock.patch.dict(os.environ, {"PATH": empty}):
      f = gitinfo.facts(repo)
    self.assertEqual(f, {k: None for k in KEYS})

  def test_timeout_never_raises(self):
    repo = self.make_repo()
    boom = subprocess.TimeoutExpired("git", 1)
    with mock.patch.object(gitinfo.subprocess, "run", side_effect=boom):
      self.assertEqual(gitinfo.facts(repo), {k: None for k in KEYS})

  def test_one_git_call_cold_with_one_second_timeout(self):
    repo = self.make_repo()
    real = subprocess.run
    with mock.patch.object(gitinfo.subprocess, "run", side_effect=real) as m:
      gitinfo.facts(repo)
    self.assertEqual(m.call_count, 1)
    self.assertEqual(m.call_args[1].get("timeout"), 1)

  def test_result_is_a_copy(self):
    repo = self.make_repo()
    a = gitinfo.facts(repo)
    a["branch"] = "mutated"
    self.assertEqual(gitinfo.facts(repo)["branch"], "main")

  def test_git_env_vars_do_not_leak_into_the_probe(self):
    a = self.make_repo("a")
    b = self.make_repo("b")
    plain = os.path.join(self.tmp, "plain")
    os.makedirs(plain)
    os.environ["GIT_DIR"] = os.path.join(a, ".git")
    os.environ["GIT_WORK_TREE"] = a
    fb = gitinfo.facts(b)
    self.assertEqual((fb["repo"], fb["branch"]), ("b", "main"))
    self.assertEqual(gitinfo.facts(plain), {k: None for k in KEYS})
    with open(self.cache_path(), encoding="utf-8") as f:
      entries = json.load(f)["entries"]
    self.assertEqual(entries[b]["facts"]["repo"], "b")
    self.assertNotIn("facts", entries.get(plain, {}))

  def test_bare_dot_dir_layout_reports_parent_name(self):
    src = self.make_repo("src")
    top = os.path.join(self.tmp, "work", "proj")
    os.makedirs(top)
    self.git(top, "clone", "-q", "--bare", src, ".bare")
    with open(os.path.join(top, ".git"), "w", encoding="utf-8") as f:
      f.write("gitdir: ./.bare\n")
    wt = os.path.join(top, "main")
    self.git(top, "worktree", "add", "-q", wt, "main")
    f = gitinfo.facts(wt)
    self.assertEqual((f["repo"], f["worktree"], f["branch"]),
                     ("proj", "main", "main"))
    self.git(top, "config", "core.bare", "false")
    f = gitinfo.facts(top)
    self.assertEqual((f["repo"], f["worktree"]), ("proj", None))

  def test_repo_name_strips_dot_prefixed_dir(self):
    self.assertEqual(gitinfo._repo_name("/x/proj/.bare", "/x/proj/wt", True), "proj")
    self.assertEqual(gitinfo._repo_name("/x/proj/.hidden", "/x/proj/wt", True), "proj")
    self.assertEqual(gitinfo._repo_name("/x/proj/.git", "/x/proj", False), "proj")
    self.assertEqual(gitinfo._repo_name("/x/r.git", "/x/w", False), "r")

  def test_non_ascii_path(self):
    repo = self.make_repo("caf\u00e9-\u65e5\u672c")
    f = gitinfo.facts(repo)
    self.assertEqual(f["repo"], os.path.basename(repo))
    self.assertEqual(f["branch"], "main")

  def test_form_feed_in_path(self):
    repo = self.make_repo("a\x0cb")
    f = gitinfo.facts(repo)
    self.assertEqual((f["repo"], f["branch"]), ("a\x0cb", "main"))

  def test_reftable_placeholder_head_gives_no_branch(self):
    repo = self.make_repo()
    with open(os.path.join(repo, ".git", "HEAD"), "w", encoding="utf-8") as f:
      f.write("ref: refs/heads/.invalid\n")
    f = gitinfo.facts(repo)
    self.assertEqual(f["repo"], "myrepo")
    self.assertIsNone(f["branch"])
    self.assertIsNone(f["jira"])

  def test_cwd_inside_git_dir_is_blank(self):
    repo = self.make_repo()
    blank = {k: None for k in KEYS}
    self.assertEqual(gitinfo.facts(os.path.join(repo, ".git")), blank)
    self.assertEqual(gitinfo.facts(os.path.join(repo, ".git", "refs")), blank)

  def test_branch_with_slashes(self):
    repo = self.make_repo()
    self.git(repo, "checkout", "-q", "-b", "feature/x")
    f = gitinfo.facts(repo)
    self.assertEqual((f["branch"], f["jira"]), ("feature/x", None))

  def test_symlinked_cwd(self):
    repo = self.make_repo()
    os.makedirs(os.path.join(repo, "a"))
    link = os.path.join(self.tmp, "link")
    os.symlink(os.path.join(repo, "a"), link)
    f = gitinfo.facts(link)
    self.assertEqual((f["repo"], f["branch"]), ("myrepo", "main"))
    with mock.patch.object(gitinfo.subprocess, "run") as m:
      self.assertEqual(gitinfo.facts(link), f)
    self.assertEqual(m.call_count, 0)

  def test_submodule(self):
    src = self.make_repo("subsrc")
    parent = self.make_repo("parent")
    self.git(parent, "-c", "protocol.file.allow=always", "submodule", "add",
             "-q", src, "sub")
    f = gitinfo.facts(os.path.join(parent, "sub"))
    self.assertEqual((f["repo"], f["worktree"]), ("sub", None))
    self.assertIsNotNone(f["branch"])
    self.assertEqual(gitinfo.facts(parent)["repo"], "parent")


class OnDiskTests(GitCase):
  def test_the_files_say_what_git_says(self):
    repo = self.make_repo("parent")
    work = os.path.join(self.tmp, "work")
    self.git(repo, "worktree", "add", "-q", "-b", "AB-55-wt", os.path.join(work, "wt"))
    bare = os.path.join(work, "proj", ".git")
    self.git(work, "clone", "-q", "--bare", repo, bare)
    self.git(bare, "worktree", "add", "-q", os.path.join(work, "proj", "base"), "main")
    self.git(self.make_repo("loose"), "checkout", "-q", "--detach")
    self.git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", self.make_repo("src"), "sub")
    os.makedirs(os.path.join(repo, "a", "b"))
    os.makedirs(os.path.join(work, "plain"))
    folders = [os.path.join(work, *p.split("/")) for p in
               ("parent", "parent/a/b", "parent/sub", "wt", "proj/base", "loose", "plain", "absent")]
    want = [gitinfo.facts(f) for f in folders]
    self.assertEqual([w["repo"] for w in want], ["parent", "parent", "sub", "parent", "proj", "loose", None, None])
    os.unlink(self.cache_path())
    with mock.patch.object(gitinfo.subprocess, "run") as run:
      self.assertEqual([gitinfo.on_disk(f) for f in folders], want)
    self.assertFalse(run.called)
    self.assertFalse(os.path.exists(self.cache_path()))

  def test_junk(self):
    for cwd in (None, "", 7, "a\0b"):
      self.assertEqual(gitinfo.on_disk(cwd), gitinfo._blank())


class CacheTests(GitCase):
  def test_hit_makes_no_subprocess_call(self):
    repo = self.make_repo()
    first = gitinfo.facts(repo)
    with mock.patch.object(gitinfo.subprocess, "run",
                           side_effect=AssertionError("git called")) as m:
      again = gitinfo.facts(repo)
    self.assertEqual(m.call_count, 0)
    self.assertEqual(first, again)

  def test_hit_from_linked_worktree(self):
    repo = self.make_repo()
    wt = os.path.join(self.tmp, "work", "wt")
    self.git(repo, "worktree", "add", "-q", "-b", "other", wt)
    first = gitinfo.facts(wt)
    with mock.patch.object(gitinfo.subprocess, "run",
                           side_effect=AssertionError("git called")):
      self.assertEqual(gitinfo.facts(wt), first)

  def test_branch_switch_invalidates(self):
    repo = self.make_repo()
    self.assertEqual(gitinfo.facts(repo)["branch"], "main")
    self.git(repo, "checkout", "-q", "-b", "AB-9-next")
    f = gitinfo.facts(repo)
    self.assertEqual((f["branch"], f["jira"]), ("AB-9-next", "AB-9"))
    # and the new value is cached again
    with mock.patch.object(gitinfo.subprocess, "run",
                           side_effect=AssertionError("git called")):
      self.assertEqual(gitinfo.facts(repo)["branch"], "AB-9-next")

  def test_detach_invalidates(self):
    repo = self.make_repo()
    gitinfo.facts(repo)
    self.git(repo, "checkout", "-q", "--detach")
    self.assertRegex(gitinfo.facts(repo)["branch"], r"^[0-9a-f]{7,}$")

  def test_cache_file_mode_and_format(self):
    repo = self.make_repo()
    gitinfo.facts(repo)
    p = self.cache_path()
    self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
    with open(p, encoding="utf-8") as f:
      data = json.load(f)
    self.assertIn(repo, data["entries"])
    leftovers = [n for n in os.listdir(self.state) if n.endswith(".tmp")
                 or n.startswith(".")]
    self.assertEqual(leftovers, [])

  def test_non_repo_cached_for_30s_then_reprobed(self):
    d = os.path.join(self.tmp, "plain")
    os.makedirs(d)
    blank = {k: None for k in KEYS}
    clock = [1000.0]
    with mock.patch.object(gitinfo, "_clock", lambda: clock[0]):
      self.assertEqual(gitinfo.facts(d), blank)
      self.git(d, "init", "-q")
      clock[0] += 29
      with mock.patch.object(gitinfo.subprocess, "run",
                             side_effect=AssertionError("git called")) as m:
        self.assertEqual(gitinfo.facts(d), blank)
      self.assertEqual(m.call_count, 0)
      clock[0] += 2
      self.assertEqual(gitinfo.facts(d)["repo"], "plain")

  def test_failed_probe_is_cached_for_30s(self):
    repo = self.make_repo()
    clock = [1000.0]
    boom = subprocess.TimeoutExpired("git", 1)
    with mock.patch.object(gitinfo, "_clock", lambda: clock[0]):
      with mock.patch.object(gitinfo.subprocess, "run", side_effect=boom):
        self.assertEqual(gitinfo.facts(repo), {k: None for k in KEYS})
      clock[0] += 10
      with mock.patch.object(gitinfo.subprocess, "run",
                             side_effect=AssertionError("git called")) as m:
        self.assertEqual(gitinfo.facts(repo), {k: None for k in KEYS})
      self.assertEqual(m.call_count, 0)
      clock[0] += 25
      self.assertEqual(gitinfo.facts(repo)["repo"], "myrepo")

  def test_path_reuse_by_another_repo_reprobes(self):
    a = self.make_repo("a")
    b = self.make_repo("b")
    wt = os.path.join(self.tmp, "work", "wt")
    self.git(a, "worktree", "add", "-q", "-b", "topic", wt)
    self.assertEqual(gitinfo.facts(wt)["repo"], "a")
    shutil.rmtree(wt)  # a's worktree metadata stays behind
    self.git(b, "worktree", "add", "-q", "-b", "topic", wt)
    f = gitinfo.facts(wt)
    self.assertEqual((f["repo"], f["worktree"], f["branch"]),
                     ("b", "wt", "topic"))

  def test_nested_repo_reprobes(self):
    repo = self.make_repo()
    sub = os.path.join(repo, "sub")
    os.makedirs(sub)
    self.assertEqual(gitinfo.facts(sub)["repo"], "myrepo")
    self.git(sub, "init", "-q")
    self.assertEqual(gitinfo.facts(sub)["repo"], "sub")

  def _write_entry(self, cwd, **over):
    git_dir = os.path.join(cwd, ".git")
    entry = {"git_dir": git_dir, "head": "ref: refs/heads/main",
             "wit": os.path.realpath(git_dir),
             "facts": {"repo": "FAKE", "branch": "main", "worktree": None,
                       "jira": None, "pr": None},
             "t": time.time()}
    entry.update(over)
    os.makedirs(self.state, exist_ok=True)
    with open(self.cache_path(), "w", encoding="utf-8") as f:
      json.dump({"v": 1, "entries": {cwd: entry}}, f)

  def test_relative_git_dir_in_cache_is_rejected(self):
    repo = self.make_repo()
    self._write_entry(repo, git_dir=".git")
    old = os.getcwd()
    os.chdir(repo)
    self.addCleanup(os.chdir, old)
    self.assertEqual(gitinfo.facts(repo)["repo"], "myrepo")

  def test_cached_facts_are_coerced_to_str_or_none(self):
    repo = self.make_repo()
    self._write_entry(repo, facts={"repo": 5, "branch": ["x"], "worktree": {},
                                   "jira": "AB-1", "pr": 3})
    f = gitinfo.facts(repo)
    self.assertEqual(set(f), KEYS)
    self.assertEqual(f, {"repo": None, "branch": None, "worktree": None,
                         "jira": "AB-1", "pr": None})

  def test_corrupt_cache_is_ignored_and_replaced(self):
    repo = self.make_repo()
    os.makedirs(self.state, exist_ok=True)
    with open(self.cache_path(), "w", encoding="utf-8") as f:
      f.write("{not json")
    self.assertEqual(gitinfo.facts(repo)["repo"], "myrepo")
    with open(self.cache_path(), encoding="utf-8") as f:
      self.assertIn(repo, json.load(f)["entries"])

  def test_garbage_entries_are_ignored(self):
    repo = self.make_repo()
    os.makedirs(self.state, exist_ok=True)
    with open(self.cache_path(), "w", encoding="utf-8") as f:
      json.dump({"v": 1, "entries": {repo: "x", "y": {"head": 3}}}, f)
    self.assertEqual(gitinfo.facts(repo)["branch"], "main")

  def test_unwritable_state_dir_still_answers(self):
    repo = self.make_repo()
    blocker = os.path.join(self.tmp, "blocker")
    with open(blocker, "w") as f:
      f.write("x")
    os.environ["SWD_STATE_DIR"] = os.path.join(blocker, "sub")
    self.assertEqual(gitinfo.facts(repo)["repo"], "myrepo")

  def test_cache_is_bounded_and_prunes_oldest(self):
    repo = self.make_repo()
    os.makedirs(self.state, exist_ok=True)
    now = time.time()
    entries = {
      "/gone/%03d" % i: {"git_dir": "/gone/x", "head": "h", "facts": {},
                         "t": now - 1000 + i}
      for i in range(gitinfo.MAX_ENTRIES + 20)
    }
    with open(self.cache_path(), "w", encoding="utf-8") as f:
      json.dump({"v": 1, "entries": entries}, f)
    gitinfo.facts(repo)
    with open(self.cache_path(), encoding="utf-8") as f:
      got = json.load(f)["entries"]
    self.assertEqual(len(got), gitinfo.MAX_ENTRIES)
    self.assertIn(repo, got)
    self.assertNotIn("/gone/000", got)
    self.assertIn("/gone/%03d" % (gitinfo.MAX_ENTRIES + 19), got)

  def test_state_root_is_the_store_root(self):
    repo = self.make_repo()
    gitinfo.facts(repo)
    self.assertTrue(os.path.exists(os.path.join(store.state_root(), "git.json")))


if __name__ == "__main__":
  unittest.main()
