import hashlib
import json
import os
import shutil
import stat
import fcntl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from swarmdeck import store

SRC = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

WORKER = """
import sys
from swarmdeck import store

def bump(r):
  n = (r["n"] if r else 0) + 1
  return {"id": "c", "state": "running", "ts": 1.0, "n": n}

for _ in range(int(sys.argv[1])):
  store.update("c", bump)
"""


def mode(p):
  return stat.S_IMODE(os.stat(p).st_mode)


class StoreTest(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest")
    self.root = os.path.join(self.tmp, "state")
    patcher = mock.patch.dict(os.environ, {"SWD_STATE_DIR": self.root})
    patcher.start()
    self.addCleanup(patcher.stop)
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.agents = os.path.join(self.root, "agents")

  def rec(self, id="a1", **kw):
    r = {"id": id, "state": "running", "ts": 1.0}
    r.update(kw)
    return r

  def test_roundtrip(self):
    r = self.rec(pane="%1", progress={"done": 1, "total": 3})
    store.save(r)
    self.assertEqual(store.load("a1"), r)

  def test_file_location(self):
    store.save(self.rec())
    self.assertTrue(os.path.isfile(os.path.join(self.agents, "a1.json")))

  def test_dir_and_file_permissions(self):
    old = os.umask(0)
    self.addCleanup(os.umask, old)
    store.save(self.rec())
    self.assertEqual(mode(self.agents), 0o700)
    self.assertEqual(mode(os.path.join(self.agents, "a1.json")), 0o600)

  def test_preexisting_loose_dir_is_tightened(self):
    os.makedirs(self.agents, mode=0o755)
    os.chmod(self.agents, 0o755)
    store.save(self.rec())
    self.assertEqual(mode(self.agents), 0o700)

  def test_overwrite_keeps_0600(self):
    store.save(self.rec())
    store.save(self.rec(state="done"))
    p = os.path.join(self.agents, "a1.json")
    self.assertEqual(mode(p), 0o600)
    self.assertEqual(store.load("a1")["state"], "done")

  def test_no_temp_files_left(self):
    for i in range(5):
      store.save(self.rec(ts=float(i)))
    self.assertEqual(os.listdir(self.agents), ["a1.json"])

  def test_atomic_replace_in_same_dir(self):
    calls = []
    real = os.replace

    def spy(src, dst):
      calls.append((src, dst))
      return real(src, dst)

    with mock.patch("os.replace", spy):
      store.save(self.rec())
    self.assertEqual(len(calls), 1)
    src, dst = calls[0]
    self.assertEqual(os.path.dirname(src), os.path.dirname(dst))
    self.assertNotEqual(src, dst)

  def test_failed_replace_keeps_old_file_and_cleans_temp(self):
    store.save(self.rec(state="running"))
    with mock.patch("os.replace", side_effect=OSError("boom")):
      with self.assertRaises(OSError):
        store.save(self.rec(state="done"))
    self.assertEqual(store.load("a1")["state"], "running")
    self.assertEqual(os.listdir(self.agents), ["a1.json"])

  def test_reader_sees_old_content_until_replace(self):
    store.save(self.rec(state="running"))
    seen = []
    real = os.replace

    def spy(src, dst):
      seen.append(store.load("a1"))
      return real(src, dst)

    with mock.patch("os.replace", spy):
      store.save(self.rec(state="done"))
    self.assertEqual(seen[0]["state"], "running")
    self.assertEqual(store.load("a1")["state"], "done")

  def test_load_missing_is_none(self):
    self.assertIsNone(store.load("nope"))

  def test_load_all_empty_without_dir(self):
    self.assertEqual(store.load_all(), [])
    self.assertFalse(os.path.exists(self.root))

  def test_load_all_sorted(self):
    for i in ("b", "c", "a"):
      store.save(self.rec(id=i))
    self.assertEqual([r["id"] for r in store.load_all()], ["a", "b", "c"])

  def test_delete(self):
    store.save(self.rec())
    store.delete("a1")
    self.assertIsNone(store.load("a1"))
    store.delete("a1")
    store.delete("never")

  def test_corrupt_files_skipped(self):
    store.save(self.rec(id="good"))
    bad = {
      "trunc.json": b'{"id": "trunc", "state": "run',
      "empty.json": b"",
      "list.json": b"[1, 2]",
      "binary.json": b"\xff\xfe\x00\x01",
      "noid.json": b'{"state": "running"}',
      "numid.json": b'{"id": 5}',
    }
    for name, data in bad.items():
      with open(os.path.join(self.agents, name), "wb") as f:
        f.write(data)
    self.assertEqual([r["id"] for r in store.load_all()], ["good"])
    self.assertIsNone(store.load("trunc"))
    self.assertIsNone(store.load("binary"))

  def test_unreadable_entry_skipped(self):
    store.save(self.rec(id="good"))
    os.mkdir(os.path.join(self.agents, "dir.json"))
    self.assertEqual([r["id"] for r in store.load_all()], ["good"])

  def test_temp_and_foreign_files_ignored(self):
    store.save(self.rec(id="good"))
    for name in (".good.123.tmp", ".hidden.json", "notes.txt"):
      with open(os.path.join(self.agents, name), "w") as f:
        json.dump({"id": "x"}, f)
    self.assertEqual([r["id"] for r in store.load_all()], ["good"])

  def test_hostile_ids_stay_inside_dir(self):
    for i in ("../evil", "a/b", "..", ".", "x\x00y", "%3"):
      store.save(self.rec(id=i))
      self.assertEqual(store.load(i)["id"], i)
    self.assertFalse(os.path.exists(os.path.join(self.root, "evil.json")))
    self.assertEqual(len(store.load_all()), 6)
    for name in os.listdir(self.agents):
      self.assertNotIn("/", name)
      self.assertFalse(name.startswith("."))

  def test_save_requires_id(self):
    with self.assertRaises(ValueError):
      store.save({"state": "running"})

  def test_update_creates_modifies_and_deletes(self):
    seen = []

    def make(r):
      seen.append(r)
      return self.rec(id="u", n=1)

    self.assertEqual(store.update("u", make), self.rec(id="u", n=1))
    self.assertEqual(store.load("u")["n"], 1)
    store.update("u", lambda r: dict(r, n=r["n"] + 1))
    self.assertEqual(store.load("u")["n"], 2)
    self.assertEqual(seen, [None])
    self.assertIsNone(store.update("u", lambda r: None))
    self.assertIsNone(store.load("u"))
    self.assertIsNone(store.update("never", lambda r: None))

  def test_update_rejects_a_different_id(self):
    with self.assertRaises(ValueError):
      store.update("u", lambda r: self.rec(id="other"))
    self.assertEqual(store.load_all(), [])

  def test_update_fn_error_leaves_record_and_releases_lock(self):
    store.save(self.rec(id="u", n=1))
    def boom(r):
      raise RuntimeError("boom")

    with self.assertRaises(RuntimeError):
      store.update("u", boom)
    self.assertEqual(store.load("u")["n"], 1)
    store.update("u", lambda r: dict(r, n=2))
    self.assertEqual(store.load("u")["n"], 2)

  def test_lock_file_is_hidden_private_and_never_loaded(self):
    old = os.umask(0)
    self.addCleanup(os.umask, old)
    store.update("u", lambda r: self.rec(id="u"))
    locks = [n for n in os.listdir(self.agents) if n.endswith(".lock")]
    self.assertEqual(locks, [".u.lock"])
    self.assertEqual(mode(os.path.join(self.agents, locks[0])), 0o600)
    with open(os.path.join(self.agents, ".other.lock"), "w") as f:
      json.dump(self.rec(id="other"), f)
    self.assertEqual([r["id"] for r in store.load_all()], ["u"])

  def test_concurrent_processes_lose_no_update(self):
    workers, each = 4, 60
    env = dict(os.environ, PYTHONPATH=SRC)
    procs = [subprocess.Popen([sys.executable, "-c", WORKER, str(each)], env=env,
                              stderr=subprocess.PIPE) for _ in range(workers)]
    for p in procs:
      _, err = p.communicate(timeout=120)
      self.assertEqual(p.returncode, 0, err.decode())
    self.assertEqual(store.load("c")["n"], workers * each)

  def test_agents_dir_chmod_even_if_root_preexists_loose(self):
    os.makedirs(self.root, mode=0o755)
    os.chmod(self.root, 0o755)
    store.save(self.rec())
    self.assertEqual(mode(self.agents), 0o700)
    self.assertEqual(mode(self.root), 0o755)

  def test_root_tightened_only_when_this_call_created_it(self):
    old = os.umask(0)
    self.addCleanup(os.umask, old)
    store.save(self.rec())
    self.assertEqual(mode(self.root), 0o700)
    os.chmod(self.root, 0o750)
    store.save(self.rec(ts=2.0))
    self.assertEqual(mode(self.root), 0o750)

  def test_long_id_stored_under_a_hash(self):
    long = "x" * 150 + "\u00e9" * 60
    store.save(self.rec(id=long))
    names = [n for n in os.listdir(self.agents) if n.endswith(".json")]
    self.assertEqual(len(names), 1)
    self.assertLessEqual(len(names[0].encode()), 255)
    digest = hashlib.sha1(long.encode("utf-8")).hexdigest()
    self.assertEqual(names[0], "h-%s.json" % digest)
    self.assertEqual(store.load(long)["id"], long)
    self.assertEqual([r["id"] for r in store.load_all()], [long])
    store.update(long, lambda r: dict(r, n=1))
    self.assertEqual(store.load(long)["n"], 1)
    store.delete(long)
    self.assertIsNone(store.load(long))

  def test_long_id_lock_name_fits(self):
    store.update("y" * 5000, lambda r: self.rec(id="y" * 5000))
    for n in os.listdir(self.agents):
      self.assertLessEqual(len(n.encode()), 255)

  def test_id_just_under_the_limit_keeps_its_name(self):
    ok = "z" * 195
    store.save(self.rec(id=ok))
    self.assertTrue(os.path.isfile(os.path.join(self.agents, ok + ".json")))

  def test_short_ids_are_unchanged(self):
    store.save(self.rec(id="a b"))
    self.assertTrue(os.path.isfile(os.path.join(self.agents, "a%20b.json")))

  def test_load_rejects_a_record_stored_under_another_id(self):
    store.save(self.rec(id="a"))
    os.replace(os.path.join(self.agents, "a.json"), os.path.join(self.agents, "b.json"))
    self.assertIsNone(store.load("b"))

  def test_sweep_tmp_removes_only_old_tmp_files(self):
    store.save(self.rec())
    old, new = ".old.tmp", ".new.tmp"
    for n in (old, new, ".keep.lock", "notes.txt"):
      with open(os.path.join(self.agents, n), "w") as f:
        f.write("x")
    t = time.time() - 7200
    os.utime(os.path.join(self.agents, old), (t, t))
    os.utime(os.path.join(self.agents, "notes.txt"), (t, t))
    os.utime(os.path.join(self.agents, ".keep.lock"), (t, t))
    self.assertEqual(store.sweep_tmp(), 1)
    self.assertEqual(sorted(os.listdir(self.agents)),
                     [".keep.lock", ".new.tmp", "a1.json", "notes.txt"])
    self.assertEqual(store.sweep_tmp(max_age=0), 1)
    self.assertEqual(store.load("a1")["id"], "a1")

  def test_sweep_tmp_without_dir_creates_nothing(self):
    self.assertEqual(store.sweep_tmp(), 0)
    self.assertFalse(os.path.exists(self.root))

  def test_temp_names_are_random_dotfiles_and_unshared_modules_stay_unloaded(self):
    names = []
    real = os.replace

    def spy(src, dst):
      names.append(os.path.basename(src))
      return real(src, dst)

    with mock.patch("os.replace", spy):
      store.save(self.rec())
      store.save(self.rec(ts=2.0))
    self.assertEqual(len(set(names)), 2)
    for n in names:
      self.assertRegex(n, r"^\.[0-9a-f]{12}\.tmp$")
    self.assertFalse(hasattr(store, "tempfile"))
    self.assertFalse(hasattr(store, "hashlib"))

  def test_update_retries_when_its_lock_file_was_unlinked(self):
    store.save(self.rec())
    lockpath = os.path.join(self.agents, ".a1.lock")
    real = fcntl.flock
    calls = []

    def flock(fd, op):
      calls.append(op)
      if len(calls) == 1:
        os.unlink(lockpath)
      return real(fd, op)

    with mock.patch("swarmdeck.store.fcntl.flock", flock):
      store.update("a1", lambda r: dict(r, n=1))
    self.assertEqual(len(calls), 2)
    self.assertEqual(store.load("a1")["n"], 1)
    self.assertTrue(os.path.exists(lockpath))

  def test_update_gives_up_after_bounded_retries(self):
    store.save(self.rec())
    lockpath = os.path.join(self.agents, ".a1.lock")
    real = fcntl.flock

    def flock(fd, op):
      os.unlink(lockpath)
      return real(fd, op)

    with mock.patch("swarmdeck.store.fcntl.flock", flock):
      with self.assertRaises(OSError):
        store.update("a1", lambda r: r)

  def orphan(self, id, age):
    d = store._ensure_dir()
    p = os.path.join(d, "." + id + ".lock")
    open(p, "w").close()
    t = time.time() - age
    os.utime(p, (t, t))
    return p

  def test_sweep_locks_removes_old_orphan(self):
    p = self.orphan("gone", 7200)
    self.assertEqual(store.sweep_locks(), 1)
    self.assertFalse(os.path.exists(p))

  def test_sweep_locks_keeps_young_orphan(self):
    p = self.orphan("fresh", 10)
    self.assertEqual(store.sweep_locks(), 0)
    self.assertTrue(os.path.exists(p))
    self.assertEqual(store.sweep_locks(max_age=0), 1)

  def test_sweep_locks_keeps_lock_with_live_record(self):
    store.save(self.rec(id="a1"))
    p = self.orphan("a1", 7200)
    self.assertEqual(store.sweep_locks(), 0)
    self.assertTrue(os.path.exists(p))

  def test_sweep_locks_keeps_a_held_lock(self):
    p = self.orphan("busy", 7200)
    fd = os.open(p, os.O_RDWR)
    self.addCleanup(os.close, fd)
    fcntl.flock(fd, fcntl.LOCK_EX)
    self.assertEqual(store.sweep_locks(), 0)
    self.assertTrue(os.path.exists(p))

  def test_sweep_locks_leaves_other_files_and_missing_dir_alone(self):
    self.assertEqual(store.sweep_locks(), 0)
    self.assertFalse(os.path.exists(self.root))
    store.save(self.rec())
    for n in (".x.tmp", "notes.lock", "a1.json"):
      p = os.path.join(self.agents, n)
      if not os.path.exists(p):
        open(p, "w").close()
      t = time.time() - 7200
      os.utime(p, (t, t))
    self.assertEqual(store.sweep_locks(), 0)
    self.assertEqual(sorted(os.listdir(self.agents)), [".x.tmp", "a1.json", "notes.lock"])

  def test_sweeping_never_breaks_mutual_exclusion(self):
    stop = threading.Event()
    box = {"in": 0, "overlaps": 0, "runs": 0}

    def critical(rec):
      box["in"] += 1
      if box["in"] != 1:
        box["overlaps"] += 1
      time.sleep(0.0005)
      box["runs"] += 1
      box["in"] -= 1
      # alternate create and delete so the record is often absent
      return None if rec else {"id": "r", "state": "running", "ts": 1.0}

    def sweeper():
      while not stop.is_set():
        store.sweep_locks(max_age=0)

    def worker():
      for _ in range(150):
        while True:
          try:
            store.update("r", critical)
            break
          except OSError:  # this sweeper never rests, so it can take the lock away five times in a row
            pass

    threads = [threading.Thread(target=worker) for _ in range(3)]
    sw = threading.Thread(target=sweeper)
    sw.start()
    for t in threads:
      t.start()
    for t in threads:
      t.join(60)
    stop.set()
    sw.join(60)
    self.assertEqual((box["overlaps"], box["runs"]), (0, 450))

  def test_malformed_records_are_skipped(self):
    store.save(self.rec(id="good", pane="%1", pid=5))
    bad = {
      "state.json": {"id": "state", "state": "bogus", "ts": 1.0},
      "nostate.json": {"id": "nostate", "ts": 1.0},
      "listState.json": {"id": "listState", "state": ["running"], "ts": 1.0},
      "ts.json": {"id": "ts", "state": "running", "ts": "soon"},
      "nots.json": {"id": "nots", "state": "running"},
      "boolts.json": {"id": "boolts", "state": "running", "ts": True},
      "parent.json": {"id": "parent", "state": "running", "ts": 1.0, "parent": 5},
      "window.json": {"id": "window", "state": "running", "ts": 1.0, "window": ["@1"]},
      "pane.json": {"id": "pane", "state": "running", "ts": 1.0, "pane": 3},
      "pid.json": {"id": "pid", "state": "running", "ts": 1.0, "pid": "abc"},
      "pidf.json": {"id": "pidf", "state": "running", "ts": 1.0, "pid": 1.5},
      "pidb.json": {"id": "pidb", "state": "running", "ts": 1.0, "pid": True},
    }
    for name, data in bad.items():
      with open(os.path.join(self.agents, name), "w") as f:
        json.dump(data, f)
    for name, raw in (("nan.json", b'{"id":"nan","state":"running","ts":NaN}'),
                      ("inf.json", b'{"id":"inf","state":"running","ts":Infinity}'),
                      ("deep.json", b"[" * 200000)):
      with open(os.path.join(self.agents, name), "wb") as f:
        f.write(raw)
    self.assertEqual([r["id"] for r in store.load_all()], ["good"])
    for name in bad:
      self.assertIsNone(store.load(name[:-5]), name)
    self.assertIsNone(store.load("nan"))
    self.assertIsNone(store.load("deep"))

  def test_numeric_string_pid_is_coerced(self):
    with open(os.path.join(self.agents_ensure(), "p.json"), "w") as f:
      json.dump({"id": "p", "state": "running", "ts": 1.0, "pid": "123"}, f)
    self.assertEqual(store.load("p")["pid"], 123)
    self.assertEqual(store.load_all()[0]["pid"], 123)

  def test_tombstone_and_absent_optionals_load(self):
    store.save({"id": "g", "state": "gone", "ts": 5.0})
    store.save(self.rec(id="n", pane=None, pid=None))
    self.assertEqual(store.load("g")["state"], "gone")
    self.assertEqual({r["id"] for r in store.load_all()}, {"g", "n"})

  def agents_ensure(self):
    os.makedirs(self.agents, exist_ok=True)
    return self.agents


class DefaultPathTest(unittest.TestCase):
  def test_default_under_home_and_nothing_created(self):
    tmp = tempfile.mkdtemp(prefix="swdtest")
    self.addCleanup(shutil.rmtree, tmp, True)
    env = {k: v for k, v in os.environ.items() if k not in ("SWD_STATE_DIR", "XDG_STATE_HOME")}
    env["HOME"] = tmp
    with mock.patch.dict(os.environ, env, clear=True):
      self.assertEqual(store.state_root(), os.path.join(tmp, ".local", "state", "swarmdeck"))
      self.assertEqual(store.agents_dir(),
                       os.path.join(tmp, ".local", "state", "swarmdeck", "agents"))
      self.assertEqual(store.load_all(), [])
    self.assertEqual(os.listdir(tmp), [])

  def test_xdg_state_home_moves_the_default(self):
    env = {k: v for k, v in os.environ.items() if k != "SWD_STATE_DIR"}
    env["XDG_STATE_HOME"] = "/x/st"
    with mock.patch.dict(os.environ, env, clear=True):
      self.assertEqual(store.state_root(), "/x/st/swarmdeck")

  def test_env_override(self):
    with mock.patch.dict(os.environ, {"SWD_STATE_DIR": "/x/y"}):
      self.assertEqual(store.state_root(), "/x/y")
      self.assertEqual(store.agents_dir(), "/x/y/agents")


if __name__ == "__main__":
  unittest.main()
