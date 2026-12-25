import atexit, os, shutil, tempfile
for _k in ("TMUX", "TMUX_PANE", "SWD_TMUX_SOCKET", "SWD_PALETTE", "CLAUDE_PROJECT_DIR", "SSH_CONNECTION",
           "PI_CODING_AGENT_DIR", "PI_CODING_AGENT_SESSION_DIR"):
  os.environ.pop(_k, None)
# Nothing in the suite may touch the real home: HOME and every XDG folder point at a
# temporary root for the whole run (test_isolation pins it). swd moves old paths on first
# run, so a leak here would change a developer's live settings.
ROOT = tempfile.mkdtemp(prefix="swdtest-root")
atexit.register(shutil.rmtree, ROOT, True)
os.environ["HOME"] = os.path.join(ROOT, "home")
os.makedirs(os.environ["HOME"])
for _k, _d in (("XDG_CONFIG_HOME", ".config"), ("XDG_STATE_HOME", ".local/state"),
               ("XDG_DATA_HOME", ".local/share"), ("XDG_CACHE_HOME", ".cache")):
  os.environ[_k] = os.path.join(os.environ["HOME"], _d)
# Overrides inside the root, never inherited from the caller: a test that wants the default
# paths clears them itself.
os.environ["SWD_STATE_DIR"] = os.path.join(ROOT, "state")
_c = os.path.join(ROOT, "conf")
os.makedirs(_c)
# Never the user's settings, never a real model: an empty config, and an estimator command
# that fails at once (tests that want a fake model set their own).
open(os.path.join(_c, "swd.conf"), "w").close()
_stub = os.path.join(_c, "no-model")
with open(_stub, "w") as _f:
  _f.write("#!/bin/sh\nexit 1\n")
os.chmod(_stub, 0o755)
os.environ["SWD_CONFIG"] = os.path.join(_c, "swd.conf")
os.environ["SWD_ESTIMATOR_CMD"] = _stub
os.environ["SWD_GH"] = _stub  # never the real gh
os.environ["SWD_OPENER"] = _stub  # nor a browser
os.environ["SWD_CLAUDE"] = _stub  # nor the real claude: it would list and stop real sessions

# Hang guard: a test that blocks (select, read, wait) fails after HARD_LIMIT seconds instead of
# hanging the run. SIGALRM interrupts the blocking call in the main thread.
import signal, unittest
HARD_LIMIT = 60
if hasattr(signal, "SIGALRM") and not getattr(unittest.TestCase, "_swd_guarded", False):
  _run = unittest.TestCase.run

  def _guarded_run(self, result=None):
    try:
      limit = int(os.environ.get("SWD_TEST_LIMIT") or HARD_LIMIT)
    except ValueError:
      limit = HARD_LIMIT

    def _hung(*_):
      raise AssertionError("test exceeded %d s and was stopped (hung?)" % limit)
    old = signal.signal(signal.SIGALRM, _hung)
    signal.alarm(limit)
    try:
      return _run(self, result)
    finally:
      signal.alarm(0)
      signal.signal(signal.SIGALRM, old)

  unittest.TestCase.run = _guarded_run
  unittest.TestCase._swd_guarded = True
