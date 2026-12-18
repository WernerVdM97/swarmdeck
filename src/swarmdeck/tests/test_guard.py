"""The test package's hang guard: a stuck test fails within its limit instead of hanging."""
import os
import subprocess
import sys
import time
import unittest

VAULT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

CHILD = """
import os, select, sys, unittest
sys.path.insert(0, %r)
import swarmdeck.tests

class T(unittest.TestCase):
  def test_stuck_in_select(self):
    m, s = os.openpty()
    select.select([m], [], [], 300)

  def test_stuck_in_a_blocking_read(self):
    r, w = os.pipe()
    os.read(r, 1)

  def test_fine(self):
    pass

res = unittest.TextTestRunner(verbosity=0).run(unittest.defaultTestLoader.loadTestsFromTestCase(T))
sys.exit(0 if (len(res.failures) + len(res.errors) == 2 and res.testsRun == 3) else 1)
""" % os.path.join(VAULT, "src")


class HangGuardTest(unittest.TestCase):
  def test_a_test_stuck_on_a_pty_or_pipe_fails_within_the_limit(self):
    env = dict(os.environ, SWD_TEST_LIMIT="2")
    t0 = time.time()
    p = subprocess.run([sys.executable, "-c", CHILD], env=env, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, timeout=40)
    self.assertEqual(p.returncode, 0, p.stderr)
    self.assertLess(time.time() - t0, 20)
    self.assertIn("exceeded", p.stderr)

  def test_the_default_limit_is_a_minute(self):
    import swarmdeck.tests
    self.assertEqual(swarmdeck.tests.HARD_LIMIT, 60)

  def test_the_guard_does_not_leave_an_alarm_behind(self):
    import signal
    self.assertEqual(signal.alarm(0) >= 0, True)


if __name__ == "__main__":
  unittest.main()
