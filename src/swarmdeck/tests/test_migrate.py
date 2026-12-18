import os
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from swarmdeck import cli, config, migrate, store


def mode(path):
  return stat.S_IMODE(os.stat(path).st_mode)


class MigrateCase(unittest.TestCase):
  def setUp(self):
    self.home = tempfile.mkdtemp(prefix="swdtest-home")
    self.addCleanup(shutil.rmtree, self.home, True)
    env = {k: v for k, v in os.environ.items()
           if k not in ("SWD_STATE_DIR", "SWD_CONFIG", "XDG_STATE_HOME", "XDG_CONFIG_HOME")}
    env["HOME"] = self.home
    p = mock.patch.dict(os.environ, env, clear=True)
    p.start()
    self.addCleanup(p.stop)
    self.old_state = os.path.join(self.home, ".local", "state", "swd")
    self.new_state = os.path.join(self.home, ".local", "state", "swarmdeck")
    self.old_conf = os.path.join(self.home, ".config", "swarm-dash", "swd.conf")
    self.new_conf = os.path.join(self.home, ".config", "swarmdeck", "swarmdeck.conf")

  def make_state(self, path, marker):
    os.makedirs(os.path.join(path, "agents"), mode=0o700)
    os.chmod(path, 0o700)
    f = os.path.join(path, "agents", "a.json")
    with open(f, "w") as fh:
      fh.write(marker)
    os.chmod(f, 0o600)

  def make_conf(self, path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
      f.write(text)
    os.chmod(path, 0o600)

  def read(self, path):
    with open(path) as f:
      return f.read()

  def tree(self, path):
    """(relative path, mode, mtime, content) of everything under path, for before/after."""
    out = []
    for d, dirs, files in os.walk(path):
      for n in sorted(dirs + files):
        p = os.path.join(d, n)
        st = os.lstat(p)
        body = self.read(p) if os.path.isfile(p) else None
        out.append((os.path.relpath(p, path), stat.S_IMODE(st.st_mode), st.st_mtime_ns, body))
    st = os.lstat(path)
    return sorted(out) + [(".", stat.S_IMODE(st.st_mode), st.st_mtime_ns, None)]


class StateTest(MigrateCase):
  def test_old_only_is_copied_with_its_permissions_and_the_old_is_untouched(self):
    self.make_state(self.old_state, "old")
    before = self.tree(self.old_state)
    copied = migrate.run()
    self.assertIn((self.old_state, self.new_state), copied)
    self.assertEqual(self.tree(self.old_state), before)
    self.assertEqual(self.read(os.path.join(self.new_state, "agents", "a.json")), "old")
    self.assertEqual(mode(self.new_state), 0o700)
    self.assertEqual(mode(os.path.join(self.new_state, "agents")), 0o700)
    self.assertEqual(mode(os.path.join(self.new_state, "agents", "a.json")), 0o600)

  def test_new_only_is_left_alone(self):
    self.make_state(self.new_state, "new")
    self.assertEqual(migrate.run(), [])
    self.assertEqual(self.read(os.path.join(self.new_state, "agents", "a.json")), "new")

  def test_both_use_the_new_one_and_keep_the_old_for_doctor(self):
    self.make_state(self.old_state, "old")
    self.make_state(self.new_state, "new")
    self.assertEqual(migrate.run(), [])
    self.assertEqual(self.read(os.path.join(self.new_state, "agents", "a.json")), "new")
    self.assertEqual(self.read(os.path.join(self.old_state, "agents", "a.json")), "old")
    self.assertEqual(migrate.leftovers(), [self.old_state])

  def test_neither_does_nothing_and_creates_nothing(self):
    self.assertEqual(migrate.run(), [])
    self.assertEqual(os.listdir(self.home), [])
    self.assertEqual(migrate.leftovers(), [])

  def test_second_run_is_a_noop_and_the_old_is_still_reported(self):
    self.make_state(self.old_state, "old")
    migrate.run()
    self.assertEqual(migrate.run(), [])
    self.assertEqual(migrate.leftovers(), [self.old_state])

  def test_xdg_state_home_decides_the_new_path(self):
    xdg = os.path.join(self.home, "xdg-state")
    self.make_state(self.old_state, "old")
    with mock.patch.dict(os.environ, {"XDG_STATE_HOME": xdg}):
      migrate.run()
    self.assertEqual(self.read(os.path.join(xdg, "swarmdeck", "agents", "a.json")), "old")

  def test_an_override_means_no_state_migration(self):
    self.make_state(self.old_state, "old")
    with mock.patch.dict(os.environ, {"SWD_STATE_DIR": os.path.join(self.home, "elsewhere")}):
      self.assertEqual(migrate.run(), [])
    self.assertTrue(os.path.isdir(self.old_state))

  def test_a_failed_copy_leaves_no_new_path_and_no_sibling_and_the_old_untouched(self):
    self.make_state(self.old_state, "old")
    before = self.tree(self.old_state)

    def half(src, dst, *a, **k):
      os.makedirs(os.path.join(dst, "agents"))  # a partial copy
      raise OSError("disk full")
    with mock.patch("shutil.copytree", side_effect=half):
      self.assertEqual(migrate.run(), [])
    self.assertFalse(os.path.lexists(self.new_state))
    self.assertEqual([n for n in os.listdir(os.path.dirname(self.new_state))
                      if n != "swd"], [])
    self.assertEqual(self.tree(self.old_state), before)

  def test_a_failed_rename_removes_the_sibling(self):
    self.make_state(self.old_state, "old")
    with mock.patch("os.rename", side_effect=OSError("nope")):
      self.assertEqual(migrate.run(), [])
    self.assertFalse(os.path.lexists(self.new_state))
    self.assertEqual([n for n in os.listdir(os.path.dirname(self.new_state))
                      if n != "swd"], [])
    self.assertEqual(self.read(os.path.join(self.old_state, "agents", "a.json")), "old")

  def test_a_symlink_in_the_old_state_is_copied_as_a_link(self):
    self.make_state(self.old_state, "old")
    os.symlink("agents", os.path.join(self.old_state, "link"))
    migrate.run()
    self.assertTrue(os.path.islink(os.path.join(self.new_state, "link")))


class ConfigTest(MigrateCase):
  def test_old_only_is_copied_into_a_700_folder_and_the_old_is_untouched(self):
    self.make_conf(self.old_conf, "alerts=0\n")
    before = self.tree(os.path.dirname(self.old_conf))
    migrate.run()
    self.assertEqual(self.read(self.new_conf), "alerts=0\n")
    self.assertEqual(mode(self.new_conf), 0o600)
    self.assertEqual(mode(os.path.dirname(self.new_conf)), 0o700)
    self.assertEqual(self.tree(os.path.dirname(self.old_conf)), before)

  def test_a_failed_copy_leaves_no_new_config(self):
    self.make_conf(self.old_conf, "alerts=0\n")
    with mock.patch("shutil.copy2", side_effect=OSError("nope")):
      self.assertEqual(migrate.run(), [])
    self.assertFalse(os.path.lexists(self.new_conf))
    self.assertEqual(os.listdir(os.path.dirname(self.new_conf)), [])
    self.assertEqual(self.read(self.old_conf), "alerts=0\n")

  def test_a_second_run_does_not_copy_again(self):
    self.make_conf(self.old_conf, "alerts=0\n")
    migrate.run()
    self.make_conf(self.new_conf, "alerts=1\n")
    self.assertEqual(migrate.run(), [])
    self.assertEqual(self.read(self.new_conf), "alerts=1\n")

  def test_new_only_is_left_alone(self):
    self.make_conf(self.new_conf, "alerts=1\n")
    self.assertEqual(migrate.run(), [])
    self.assertEqual(self.read(self.new_conf), "alerts=1\n")

  def test_both_use_the_new_one_and_keep_the_old_for_doctor(self):
    self.make_conf(self.old_conf, "alerts=0\n")
    self.make_conf(self.new_conf, "alerts=1\n")
    self.assertEqual(migrate.run(), [])
    self.assertEqual(self.read(self.new_conf), "alerts=1\n")
    self.assertEqual(self.read(self.old_conf), "alerts=0\n")
    self.assertEqual(migrate.leftovers(), [self.old_conf])

  def test_neither_does_nothing(self):
    self.assertEqual(migrate.run(), [])
    self.assertEqual(os.listdir(self.home), [])

  def test_an_override_means_no_config_migration(self):
    self.make_conf(self.old_conf, "alerts=0\n")
    with mock.patch.dict(os.environ, {"SWD_CONFIG": os.path.join(self.home, "x.conf")}):
      self.assertEqual(migrate.run(), [])
    self.assertTrue(os.path.exists(self.old_conf))

  def test_config_set_creates_its_folder_at_700(self):
    config.set("alerts", "0")
    self.assertEqual(mode(os.path.dirname(self.new_conf)), 0o700)


class EntryPointTest(MigrateCase):
  def test_cli_main_migrates_before_it_runs(self):
    self.make_state(self.old_state, "old")
    self.make_conf(self.old_conf, "alerts=0\n")
    with mock.patch("sys.stdout"), mock.patch("sys.stderr"):
      cli.main(["config", "get", "alerts"])
    self.assertTrue(os.path.isdir(self.new_state))
    self.assertEqual(self.read(self.new_conf), "alerts=0\n")
    self.assertEqual(store.state_root(), self.new_state)

  def test_a_broken_migration_never_stops_a_command(self):
    with mock.patch("swarmdeck.migrate.run", side_effect=RuntimeError("boom")), \
        mock.patch("sys.stdout"), mock.patch("sys.stderr"):
      self.assertEqual(cli.main(["config", "get", "alerts"]), 0)


if __name__ == "__main__":
  unittest.main()
