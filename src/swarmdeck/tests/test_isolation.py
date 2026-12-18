import contextlib
import io
import os
import pwd
import subprocess
import unittest

import swarmdeck.tests as suite
from swarmdeck import cli

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
REAL_HOME = pwd.getpwuid(os.getuid()).pw_dir
WATCHED = (".config/swarm-dash", ".config/swarmdeck", ".local/state/swd", ".local/state/swarmdeck")


def snapshot():
  """(exists, mtime_ns) of each watched path in the real home, and of the files in it."""
  out = {}
  for rel in WATCHED:
    path = os.path.join(REAL_HOME, rel)
    seen = {}
    if os.path.lexists(path):
      seen[path] = os.lstat(path).st_mtime_ns
      for d, dirs, files in os.walk(path):
        for n in dirs + files:
          p = os.path.join(d, n)
          seen[p] = os.lstat(p).st_mtime_ns
    out[rel] = seen
  return out


class IsolationTest(unittest.TestCase):
  def test_home_and_xdg_are_inside_the_temporary_root(self):
    self.assertNotEqual(os.path.realpath(os.environ["HOME"]), os.path.realpath(REAL_HOME))
    self.assertEqual(os.path.expanduser("~"), os.environ["HOME"])
    self.assertTrue(os.environ["HOME"].startswith(suite.ROOT))
    for key in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
      self.assertTrue(os.environ[key].startswith(os.environ["HOME"]), key)

  def test_state_and_config_overrides_are_in_the_root(self):
    for key in ("SWD_STATE_DIR", "SWD_CONFIG"):
      self.assertTrue(os.environ[key].startswith(suite.ROOT), key)

  def test_the_cli_and_the_launcher_leave_the_real_home_alone(self):
    before = snapshot()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
      cli.main(["--help"])
      cli.main(["doctor"])
      cli.main(["ls"])
    subprocess.run([os.path.join(ROOT, "bin", "swd"), "--help"], stdout=subprocess.PIPE,
                   stderr=subprocess.PIPE, timeout=30)
    self.assertEqual(snapshot(), before)

  def test_migration_with_the_default_paths_stays_in_the_temporary_home(self):
    # even with the overrides cleared, the default paths resolve under the temporary HOME
    from swarmdeck import migrate, store, config
    env = {k: v for k, v in os.environ.items() if k not in ("SWD_STATE_DIR", "SWD_CONFIG")}
    from unittest import mock
    with mock.patch.dict(os.environ, env, clear=True):
      for path in (migrate.legacy_state(), migrate.legacy_config(), store.default_state_root(),
                   config.default_path()):
        self.assertTrue(path.startswith(suite.ROOT), path)


if __name__ == "__main__":
  unittest.main()
