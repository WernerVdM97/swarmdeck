#!/usr/bin/env python3
"""Run the tests beside this file in parallel: python3 tests/run.py [-j N] [-t SECONDS] [-v] [NAME ...]

Finds what `python3 -m unittest discover` finds in this folder and runs one process per test file,
largest file first, N at a time. NAME keeps what contains it: a file runs whole when its name matches,
otherwise only the classes or tests that match. Exits 0 only when every file ran and passed. A test file
is stopped with its process group after SECONDS, and what it started outside that group is its own to end.

  -j N, TEST_JOBS    test files at once; 6, or the number of cores when that is lower
  TEST_SLOTS=N       share N slots with every other run of this user on the machine; off by default, or 0
  TEST_SLOTS=auto    one slot per core (os.cpu_count()), at most 6: the same number for every tool
  TEST_SLOTS_DIR     the folder with the slots, /tmp/test-slots-<uid>

The slots work across projects. Any tool that follows these rules takes part:

  1. The folder is made with mode 700. One that exists is used only when it is a real folder of this user
     that nobody else may write to, and its mode is never changed.
  2. Its files are `turn` and `0` to `N-1`, opened with O_RDWR | O_CREAT | O_NOFOLLOW, mode 600, and
     locked with flock(LOCK_EX | LOCK_NB). After locking, set the file's times to now (utime), because
     macOS deletes files in /tmp that look unused. Give back with flock(LOCK_UN), then close.
  3. A job first gets `turn`, looks for a free slot while it holds it, and gives it back once it has one.
     Without that a busy run takes back every slot it frees.
  4. The runner holds the slot for as long as the test process lives. The test process never inherits the
     descriptor, and gets an environment without TEST_SLOTS, so that a run inside a test takes none.
  5. Whoever holds one of the files, a slot or `turn`, renews its times every 10 s. A job watches what it
     waits for: `turn`, or the slots once it has `turn`. After 120 s without a new time there, the holder is
     suspended: the run goes on without slots and says so. How long a test takes does not matter.
  6. Waiting longer than 1 s is said once, without holding `turn` while printing.

swarmdeck, nocap, tmux-onebar, lidless and hue-maxxing carry this same file. Its tests are in tmux-onebar
(tests/test_run.py), so change it there and copy it.
"""
import argparse
import concurrent.futures
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest

SELF = os.path.abspath(__file__)
HERE = os.path.dirname(SELF)
GRACE = 10  # seconds a stopped test file gets to clean up after itself
RENEW = 10  # seconds between the new times a runner gives to what it holds
STUCK = 120  # seconds without a new time on what a job waits for


def upwards(folder, done):
  """The first folder from FOLDER upwards that is DONE; None when there is none."""
  while not done(folder):
    folder, last = os.path.dirname(folder), folder
    if folder == last:
      return None
  return folder


TOP = upwards(HERE, lambda d: not os.path.exists(os.path.join(d, "__init__.py"))) or HERE
ROOT = upwards(TOP, lambda d: os.path.exists(os.path.join(d, ".git"))) or TOP


# --- the child processes: they alone import the tests

def flatten(suite):
  for item in suite:
    if isinstance(item, unittest.TestSuite):
      yield from flatten(item)
    else:
      yield item


def stand_in(test):
  """unittest's own test for a file or package it could not load, or that skipped itself."""
  return type(test).__module__ == "unittest.loader"


def module_name(path):
  return os.path.relpath(path, TOP)[:-3].replace(os.sep, ".") if path else "(packages)"


def load(path, names=()):
  """The tests discover finds when PATH is the only test file; with no PATH, those of broken packages."""
  class OneFile(unittest.TestLoader):
    def _match_path(self, name, full_path, pattern):
      return full_path == path

  suite = OneFile().discover(HERE, top_level_dir=TOP)
  tests = list(flatten(suite))
  own = path and module_name(path) + "."

  def keep(t):
    if stand_in(t):  # its id ends in the name of the file or package: ours, and any package above
      return own.startswith(t.id().split(".", 3)[3] + ".")
    return not names or any(n in t.id() for n in names)
  kept = [t for t in tests if not path or keep(t)]
  return suite if len(kept) == len(tests) else unittest.TestSuite(kept)


def list_files(names):
  """The test files, each with its test ids when NAMES are to be looked up in them."""
  files = []

  class Lister(unittest.TestLoader):
    def _match_path(self, name, full_path, pattern):
      if super()._match_path(name, full_path, pattern):
        files.append(full_path)
      return False

  broken = Lister().discover(HERE, top_level_dir=TOP).countTestCases() > 0
  found = []
  for path in files:
    tests = list(flatten(load(path))) if names else []
    found.append([path, [t.id() for t in tests], any(map(stand_in, tests))])
  return {"files": found, "broken": broken}


class Stopped(Exception):
  """Raised inside a test the runner gave up on, so its clean-ups still run."""


class Result(unittest.TextTestResult):
  def startTestRun(self):
    def give_up(*_):
      self.stop()
      raise Stopped("the runner stopped this test")
    signal.signal(signal.SIGTERM, give_up)


def run_file(path, names):
  suite = load(path, names)
  count = suite.countTestCases()  # before the run, which empties the suite
  result = unittest.TextTestRunner(verbosity=2, resultclass=Result,
                                   warnings=None if sys.warnoptions else "default").run(suite)
  why = ""
  if result.shouldStop:  # even when the test swallowed `Stopped`: what came after it never ran
    why = "stopped before its end"
  elif path and not count and module_name(path) not in sys.modules:  # it was never imported
    why = "loaded none of its tests"
  return {"ok": result.wasSuccessful() and not why, "why": why, "count": count, "tests": result.testsRun,
          "skipped": len(result.skipped),
          "failed": len(result.failures) + len(result.errors) + len(result.unexpectedSuccesses)}


def child(kind, result_path, *args):
  signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
  os.chdir(ROOT)
  sys.path[0] = ROOT  # as with `python3 -m unittest` started there, not the folder of this file
  data = list_files(args) if kind == "--list" else run_file(args[0], args[1:])
  with open(result_path, "w") as f:
    json.dump(data, f)
  return 0 if data.get("ok", True) else 1


# --- the slots

stopping = []  # the signals that asked for it; no Event, whose lock a second Ctrl-C would deadlock on
alone = []  # why this run no longer shares its slots
waited = threading.Lock()  # taken, and never released, by the first job that waits for another run


def private_folder(path):
  """PATH as a folder of this user alone, made if need be; None when it cannot be one. Anyone can take
  the name in /tmp first."""
  try:
    try:
      os.mkdir(path, 0o700)
    except FileExistsError:
      pass
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
      return None
  except OSError:
    return None
  return path


def slot_folder():
  return os.environ.get("TEST_SLOTS_DIR") or "/tmp/test-slots-%d" % os.getuid()


def lock(path):
  """A descriptor that locks PATH until it is unlocked or its process dies; None when it is locked already.
  No child inherits it, as os.open makes none that is."""
  import fcntl
  fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
  try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.utime(fd)
    return fd
  except OSError as e:
    os.close(fd)
    if isinstance(e, BlockingIOError):
      return None
    raise


def unlock(fd):
  import fcntl
  fcntl.flock(fd, fcntl.LOCK_UN)  # closing is not enough: a child being started has a copy until it execs
  os.close(fd)


def renew(fd):
  """Shows that whoever holds FD is alive."""
  try:
    os.utime(fd)
  except OSError:  # the lock is what counts
    pass


def take_slot(folder, count):
  """The locked descriptor of one of COUNT slots. None when the run is being stopped, or goes on without."""
  turn_file, turn, stamp = os.path.join(folder, "turn"), None, None
  start = moved = renewed = time.monotonic()
  try:
    while not stopping and not alone:
      try:
        if turn is None:
          turn = lock(turn_file)
        if turn is not None:
          for i in range(count):
            slot = lock(os.path.join(folder, str(i)))
            if slot is not None:
              return slot
        # it watches what it waits for, the turn or with the turn a slot: whoever holds that renews it
        watched = [turn_file] if turn is None else [os.path.join(folder, str(i)) for i in range(count)]
        last, stamp = stamp, [(name, os.stat(name).st_mtime_ns) for name in watched]
      except (OSError, ImportError) as e:  # the folder was deleted, or there is no flock here
        alone.append(str(e))
        break
      now = time.monotonic()
      if stamp != last:
        moved = now
      if turn is not None and now - renewed >= RENEW:
        renew(turn)
        renewed = now
      if now - start > 1 and waited.acquire(False):  # another run: this one has at most COUNT jobs
        if turn is not None:  # output can block, and must not hold up the others
          unlock(turn)
          turn = None
        print("(waiting for another run)", flush=True)
      elif now - moved > STUCK:
        alone.append("no sign of life for %g s from the run it waited for, is that suspended?" % STUCK)
      time.sleep(0.02)
  finally:
    if turn is not None:
      unlock(turn)
  return None


# --- the runner

def kill_group(proc):
  try:
    if hasattr(os, "killpg"):
      os.killpg(proc.pid, signal.SIGKILL)
    else:
      proc.kill()
  except (ProcessLookupError, PermissionError):  # nothing left in it
    pass


def spawn(folder, timeout, args, slots=None):
  """Run a child of this file, holding a slot if SLOTS is (folder, count). Returns (why it failed, its
  result, its output, seconds), or None when the run is being stopped."""
  slot = take_slot(*slots) if slots else None
  try:
    if stopping:
      return None
    tmp, log, result_path = (os.path.join(folder, name) for name in ("tmp", "log", "result"))
    os.makedirs(tmp)
    env = dict(os.environ, TMPDIR=tmp)  # removed with the run, whatever the test leaves there
    env.pop("TEST_SLOTS", None)
    start = time.monotonic()
    # a file, not a pipe: a stray grandchild holding a pipe open would block the read
    with open(log, "wb") as out:
      proc = subprocess.Popen([sys.executable, "-u", SELF, args[0], result_path] + args[1:], env=env,
                              stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    why, renewed = "", start
    while proc.poll() is None and not why:
      time.sleep(0.02)
      if slot is not None and time.monotonic() - renewed >= RENEW:
        renew(slot)
        renewed = time.monotonic()
      if stopping or time.monotonic() - start > timeout:
        why = "timed out after %g s" % timeout
        proc.terminate()
        try:
          proc.wait(GRACE)
        except subprocess.TimeoutExpired:
          pass
    kill_group(proc)
    proc.wait()
    seconds = time.monotonic() - start
  finally:
    if slot is not None:
      unlock(slot)
  if stopping:
    return None
  with open(log, encoding="utf-8", errors="replace") as f:
    output = f.read()
  try:
    with open(result_path) as f:
      data = json.load(f)
  except (OSError, ValueError):
    data = None
    why = why or ("killed by signal %d" % -proc.returncode if proc.returncode < 0
                  else "crashed, exit status %d" % proc.returncode)
  if data and not why:
    why = data.get("why", "")
  if data and not why and data.get("ok", True):
    if proc.returncode != 0:
      why = "exit status %d after the tests had finished" % proc.returncode
    elif data.get("count") and not data["tests"] and not data["skipped"]:
      why = "ran none of its %d tests" % data["count"]
  return why, data, output, seconds


def parse(argv):
  """The arguments, with `jobs` and `slots` (0 for none) settled."""
  p = argparse.ArgumentParser(description="Run the tests in parallel, one process per file.")
  p.add_argument("names", nargs="*", metavar="NAME", help="only files, classes or tests whose name contains NAME")
  p.add_argument("-j", "--jobs", type=int, help="test files at once, instead of TEST_JOBS")
  p.add_argument("-t", "--timeout", type=float, default=600, metavar="SECONDS", help="per file, default 600")
  p.add_argument("-v", "--verbose", action="store_true", help="the output of every file, not only of failed ones")
  args = p.parse_args(argv)

  most = min(6, os.cpu_count() or 1)

  def setting(name, least, default, word=None):
    value = os.environ.get(name)
    if not value:
      return default
    if value == word:
      return most
    try:
      number = int(value)
    except ValueError:
      number = None
    if number is None or number < least:
      p.error("%s must be a number, %d or more%s, not %r" % (name, least, word and ", or " + word or "", value))
    return number

  if args.jobs is None:
    args.jobs = setting("TEST_JOBS", 1, most)
  if args.jobs < 1:
    p.error("-j must be at least 1")
  args.slots = setting("TEST_SLOTS", 0, 0, "auto")
  if args.slots:
    args.jobs = min(args.jobs, args.slots)
  return args


def select(listing, names):
  """[(path, the names to filter by)] and the names that match nothing."""
  units, matched = [], set()
  for path, ids, broken in listing["files"]:
    where = os.path.relpath(path, ROOT)
    whole = {n for n in names if n in module_name(path) or n in where or os.path.abspath(n) == path}
    some = {n for n in names if any(n in i for i in ids)}
    matched |= whole | some
    if not names or whole or broken:
      units.append((path, []))
    elif some:
      units.append((path, names))
  units.sort(key=lambda unit: os.path.getsize(unit[0]), reverse=True)
  if listing["broken"]:
    units.insert(0, ("", []))
  if listing["broken"] or any(broken for _, _, broken in listing["files"]):
    matched = set(names)  # the name may be in what cannot be imported
  return units, [n for n in names if n not in matched]


def shown(output):
  return output.rstrip().replace("\x1b", "\\x1b")  # a raw escape would act on this terminal


def main(argv):
  args = parse(argv)
  begin = time.monotonic()
  sys.stdout.reconfigure(errors="backslashreplace")  # failures quote anything, whatever the locale
  for sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", None)):
    if sig and signal.getsignal(sig) is not signal.SIG_IGN:  # nohup
      signal.signal(sig, lambda num, _: stopping.append(num))

  slots = None
  if args.slots and not hasattr(os, "getuid"):
    print("NOTE there are no user ids here, so this run does not share its slots", flush=True)
  elif args.slots:
    path = slot_folder()
    if private_folder(path):
      slots = (path, args.slots)
    else:
      print("NOTE this run does not share its slots: %s is no folder of yours alone" % path, flush=True)

  tmp = os.path.realpath(tempfile.mkdtemp(prefix="testrun-", dir="/tmp" if os.access("/tmp", os.W_OK) else None))
  units, done, failures = [], 0, []
  tests = failed = skipped = 0
  try:
    listed = spawn(os.path.join(tmp, "list"), args.timeout, ["--list"] + args.names)
    if listed:
      why, listing, output, _ = listed
      if why:
        print("%s\nFAILED  cannot list the tests: %s" % (output.rstrip(), why))
        return 1
      units, unknown = select(listing, args.names)
      if unknown or not units:
        print("no test matches: %s" % " ".join(unknown) if unknown else "no tests found", file=sys.stderr)
        return 2
    width = max((len(module_name(path)) for path, _ in units), default=0)
    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
      try:
        futures = {pool.submit(spawn, os.path.join(tmp, str(i)), args.timeout, ["--run", path] + list(names),
                               slots): module_name(path) for i, (path, names) in enumerate(units)}
        for future in concurrent.futures.as_completed(futures):
          if not future.result():
            continue
          why, data, output, seconds = future.result()
          data = data or {"ok": False, "tests": 0, "failed": 0, "skipped": 0}
          done += 1
          tests += data["tests"]
          skipped += data["skipped"]
          bad = why or not data["ok"]
          failed += max(data["failed"], 1) if bad else 0
          name = futures[future]
          print("%-*s  %4d tests  %6.1f s  %s" % (width, name, data["tests"], seconds, "FAILED" if bad else "ok"),
                flush=True)
          if bad:
            failures.append((name, why, output))
          elif args.verbose:
            print(shown(output), flush=True)
      except BaseException:  # a closed output, say: the pool must not go on to start the rest
        stopping.append(signal.SIGTERM)
        raise
  finally:
    shutil.rmtree(tmp, True)

  for name, why, output in failures:
    print("\n%s\nFAILED %s%s\n%s" % ("=" * 78, name, why and ": " + why, "-" * 78))
    print(shown(output))
  if failures:
    print("=" * 78)
  if alone:
    print("NOTE ran without slots: %s" % alone[0])
  summary = "%d of %d files, %d tests, %d failures, %d skipped, %.1f s with %d jobs" % (
    done, len(units), tests, failed, skipped, time.monotonic() - begin, args.jobs)
  if waited.locked():
    summary += ", waited for another run"
  if stopping:
    print("INTERRUPTED  " + summary)
    return 128 + stopping[0]
  print(("FAILED  " if failures else "OK  ") + summary)
  return 1 if failures else 0


if __name__ == "__main__":
  if sys.argv[1:2] in (["--list"], ["--run"]):
    sys.exit(child(*sys.argv[1:]))
  sys.exit(main(sys.argv[1:]))
