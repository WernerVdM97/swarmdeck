"""A private tmux server for the integration tests.

Every tmux call goes through `tmux()` or `Client`, which always pass `-L <private socket>` and
a private TMUX_TMPDIR, and drop TMUX and TMUX_PANE from the environment. So nothing here can
reach the default server, even through a bug: the default socket would be a fresh one inside
the private folder. The module snapshots the real default socket at import and `default_server_untouched()` compares it
afterwards.
"""
import fcntl
import os
import pty
import re
import shutil
import signal
import struct
import sys
import subprocess
import tempfile
import termios
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
PLUGIN = os.path.join(ROOT, "swarmdeck.tmux")
SWD = os.path.join(ROOT, "bin", "swd")
HAVE_TMUX = shutil.which("tmux") is not None
SOCK = "swd-test-%d" % os.getpid()


def _version():
  """tmux's (major, minor); a version without numbers (master) is the newest."""
  out = subprocess.run(["tmux", "-V"], stdout=subprocess.PIPE, universal_newlines=True).stdout if HAVE_TMUX else ""
  m = re.search(r"(\d+)\.(\d+)", out)
  return (int(m.group(1)), int(m.group(2))) if m else (99, 0)


needs_tmux_34 = unittest.skipUnless(HAVE_TMUX and _version() >= (3, 4), "needs tmux 3.4")

_real_default = os.path.join(os.environ.get("TMUX_TMPDIR") or "/tmp", "tmux-%d" % os.getuid(),
                             "default")


def _stat(path):
  try:
    st = os.stat(path)
  except OSError:
    return None
  return (st.st_ino, st.st_mtime_ns)


_default_before = _stat(_real_default)
_tmpdir = {}


def tmpdir():
  """TMUX_TMPDIR for this run: short, because a socket path is limited to about 100 bytes."""
  if "dir" not in _tmpdir:
    _tmpdir["dir"] = tempfile.mkdtemp(prefix="swdt", dir="/tmp" if os.path.isdir("/tmp") else None)
  return _tmpdir["dir"]


def default_server_untouched():
  return _stat(_real_default) == _default_before


def cleanup():
  if "dir" in _tmpdir:
    shutil.rmtree(_tmpdir.pop("dir"), True)


def clean_env(env=None):
  out = {k: v for k, v in (env or os.environ).items() if k not in ("TMUX", "TMUX_PANE")}
  out["TMUX_TMPDIR"] = tmpdir()
  return out


def tmux(*args, **kw):
  env = clean_env(kw.pop("env", None))
  p = subprocess.run(["tmux", "-L", SOCK] + list(args), stdin=subprocess.DEVNULL, env=env,
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                     timeout=30, **kw)
  return p.returncode, p.stdout, p.stderr


class Client:
  """An attached tmux client on a pty, so #{client_width} exists."""

  def __init__(self, env, cols, rows=30, target="t"):
    self.master, slave = pty.openpty()
    self._size(self.master, cols, rows)
    self.proc = subprocess.Popen(["tmux", "-L", SOCK, "attach", "-t", target], stdin=slave,
                                 stdout=slave, stderr=slave, env=clean_env(env),
                                 start_new_session=True)
    os.close(slave)
    self.stop = False
    self.buf = bytearray()
    self.thread = threading.Thread(target=self._drain, daemon=True)
    self.thread.start()

  @staticmethod
  def _size(fd, cols, rows):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

  def _drain(self):
    while not self.stop:
      try:
        data = os.read(self.master, 65536)
        if not data:
          return
        self.buf += data
      except OSError:
        return

  def resize(self, cols, rows=30):
    self._size(self.master, cols, rows)
    self.proc.send_signal(signal.SIGWINCH)

  def send(self, data):
    os.write(self.master, data)

  def close(self):
    self.stop = True
    self.proc.kill()
    self.proc.wait(timeout=10)
    try:
      os.close(self.master)
    except OSError:
      pass


def wait_for(fn, timeout=5.0, step=0.05):
  end = time.time() + timeout
  while time.time() < end:
    v = fn()
    if v:
      return v
    time.sleep(step)
  return fn()


class Screen:
  """A client of the server under test, drawn in a pane of a second one so its cells can be read."""
  SOCK = SOCK + "-screen"

  def __init__(self, env, cols, rows, name=""):
    """name: tells screens apart that are open at the same time."""
    self.SOCK = self.SOCK + name
    self.env = clean_env(env)
    rc, _, err = start_server(self._run, "-f", "/dev/null", "new-session", "-d", "-s", "o", "-x", str(cols),
                              "-y", str(rows), "exec env -u TMUX -u TMUX_PANE tmux -L %s attach -t t" % SOCK,
                              ";", "set", "-g", "status", "off")
    if rc:
      raise AssertionError("screen: " + err)
    self._tmux("resize-window", "-t", "o", "-x", str(cols), "-y", str(rows))

  def _run(self, *args):
    p = subprocess.run(["tmux", "-L", self.SOCK] + list(args), stdin=subprocess.DEVNULL, env=self.env,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
    return p.returncode, p.stdout, p.stderr

  def _tmux(self, *args):
    rc, out, err = self._run(*args)
    if rc:
      raise AssertionError("screen: " + err)
    return out

  def raw(self):
    """What is on the screen with its colours and hyperlinks."""
    return self._tmux("capture-pane", "-p", "-e", "-t", "o")

  def lines(self):
    return self._tmux("capture-pane", "-p", "-N", "-t", "o").split("\n")

  def find(self, text):
    """One-based (x, y) of text, looked for from the bottom."""
    for y, line in reversed(list(enumerate(self.lines(), 1))):
      if text in line:
        return line.index(text) + 1, y

  def send(self, text):
    self._tmux("send-keys", "-t", "o", "-l", text)

  def click(self, text):
    time.sleep(0.4)  # tmux takes two clicks within 300 ms for a double click
    # found right before the click: tiles move when the one beside them changes
    x, y = wait_for(lambda: self.find(text), 15) or (0, 0)
    for end in "Mm":
      self.send("\x1b[<0;%d;%d%s" % (x, y, end))

  def close(self):
    self._run("kill-server")


def start_server(run, *args):
  """run(*args), a new-session on a socket whose last server was just killed: that can lose a
  race ("server exited unexpectedly"), so retry that one message. Returns (rc, out, err)."""
  for _ in range(4):
    r = run(*args)
    if r[0] == 0 or "server exited unexpectedly" not in r[2]:
      break
    time.sleep(0.2)
  return r


@unittest.skipUnless(HAVE_TMUX, "tmux not installed")
class ServerBase(unittest.TestCase):
  """A throwaway server with a stubbed $HOME: ~/bin/swd logs its arguments.

  `load` says whether swarmdeck.tmux is run into the server (a test can start from a bare one).
  """

  load = True

  def setUp(self):
    self.home = tempfile.mkdtemp(prefix="swdtest-home")
    self.addCleanup(shutil.rmtree, self.home, True)
    self.addCleanup(self.kill_server)
    os.mkdir(os.path.join(self.home, "bin"))
    self.state = os.path.join(self.home, "state")
    self.log = os.path.join(self.home, "swd.log")
    # Like swd's publish, a tick ends by refreshing every client's status line.
    self.stub("swd", 'printf "%s\\n" "$*" >> "$HOME/swd.log"\n'
              'if [ "$1" = tick ]; then\n'
              "  tmux list-clients -F '#{client_name}' | while read -r c; do\n"
              '    tmux refresh-client -S -t "$c"\n'
              "  done\n"
              "fi")
    self.env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
    # the stub, python3 and tmux only: never an swd the developer has installed
    for name, target in (("python3", sys.executable), ("tmux", shutil.which("tmux"))):
      os.symlink(target, os.path.join(self.home, "bin", name))
    self.env.update(HOME=self.home, SWD_STATE_DIR=self.state,
                    XDG_STATE_HOME=os.path.join(self.home, "xdg"), TERM="xterm-256color",
                    PATH=os.path.join(self.home, "bin") + os.pathsep + "/usr/bin:/bin",
                    SWD_TMUX_SOCKET=SOCK)
    self.start_server()
    for n in ("w1", "w2"):
      self.assertEqual(tmux("new-window", "-d", "-n", n, "-t", "t:")[0], 0)
    if self.load:
      self.run_plugin()
    self.client = None

  def start_server(self):
    def start():
      return subprocess.run(["tmux", "-L", SOCK, "-f", "/dev/null", "new-session", "-d", "-s", "t",
                             "-x", "120", "-y", "30", "-n", "w0"], env=clean_env(self.env),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
    # a server recreated on the socket the previous test just killed can lose a race
    # ("server exited unexpectedly"); retry that one message, every other failure is real
    p = start()
    for _ in range(3):
      if p.returncode == 0 or "server exited unexpectedly" not in p.stderr:
        break
      time.sleep(0.2)
      p = start()
    self.assertEqual(p.returncode, 0, p.stderr)

  def run_plugin(self):
    """What `run-shell swarmdeck.tmux` in a tmux.conf does, on the private server."""
    rc, out, err = tmux("run-shell", PLUGIN)
    self.assertEqual((rc, out, err), (0, "", ""))

  def kill_server(self):
    if self.client:
      self.client.close()
    subprocess.run(["tmux", "-L", SOCK, "kill-server"], stdin=subprocess.DEVNULL,
                   env=clean_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=30)

  def stub(self, name, body):
    path = os.path.join(self.home, "bin", name)
    with open(path, "w") as f:
      f.write("#!/bin/sh\n%s\n" % body)
    os.chmod(path, 0o755)

  def logged(self):
    try:
      with open(self.log) as f:
        return f.read().splitlines()
    except OSError:
      return []

  def attach(self, cols=100, rows=30):
    self.client = Client(self.env, cols, rows)
    self.cname = wait_for(lambda: tmux("list-clients", "-F", "#{client_name}")[1].split()[:1])[0]
    return self.client

  def width(self, cols):
    self.client.resize(cols)
    ok = wait_for(lambda: tmux("display", "-p", "-c", self.cname, "#{client_width}")[1].strip()
                  == str(cols))
    self.assertTrue(ok, "client did not resize to %d" % cols)

  def opt(self, name, scope="-g"):
    return tmux("show", scope, "-v", name)[1].rstrip("\n")

  def pane(self, win):
    return tmux("list-panes", "-t", "t:" + win, "-F", "#{pane_id}")[1].split()[0]

  def expand(self, fmt, win="w1"):
    rc, out, err = tmux("display", "-p", "-c", self.cname, "-t", self.pane(win), fmt)
    self.assertEqual(rc, 0, err)
    return out.rstrip("\n")

  def hooks(self, scope):
    return tmux("show-hooks", scope)[1]

  def all_hooks(self):
    return self.hooks("-g") + self.hooks("-gw")

  def loud_stub(self):
    """swd logs its arguments and also prints to stdout and stderr."""
    self.stub("swd", 'printf "%s\\n" "$*" >> "$HOME/swd.log"\necho LOUD-OUT\necho LOUD-ERR >&2')

  def panes_in_mode(self):
    out = tmux("list-panes", "-a", "-F", "#{pane_id} #{pane_in_mode}")[1].split("\n")
    return [ln for ln in out if ln and not ln.endswith(" 0")]

  def tag_agent(self, win):
    tmux("set", "-p", "-t", self.pane(win), "@swd_id", "a1")
