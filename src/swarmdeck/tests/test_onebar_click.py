"""A real click on the swd tile in tmux-onebar opens the dashboard, whichever was installed or
loaded first. Needs a tmux-onebar checkout with clicks beside this one and tmux 3.4; both plugins
run from a tmux.conf in a temporary home, on private servers."""
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from swarmdeck.tests import test_install, tmuxharness as h
from swarmdeck.tests.tmuxharness import Screen, tmux, wait_for

UTF8 = "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8"
OLD = "v0.1.1"  # the last onebar tag before tiles could be clicked


def _onebar():
  """A checkout that knows `click`: a plain clone beside this one, or one in a folder of worktrees."""
  up = os.path.dirname(h.ROOT)
  beside = os.path.join(os.path.dirname(up), "tmux-onebar")
  places = [os.path.join(up, "tmux-onebar"), beside, os.path.join(beside, "base"), os.path.join(beside, "main")]
  for path in places + sorted(glob.glob(os.path.join(beside, "*"))):
    if os.path.exists(os.path.join(path, "lib", "clicks.sh")):
      return path


ONEBAR = _onebar()


def setUpModule():
  if ONEBAR:
    test_install.setUpModule()


def tearDownModule():
  if ONEBAR:
    test_install.tearDownModule()
  h.cleanup()


@unittest.skipUnless(ONEBAR, "no tmux-onebar checkout with clickable tiles beside this one")
@h.needs_tmux_34
class OnebarClickTest(unittest.TestCase):
  def setUp(self):
    self.home = tempfile.mkdtemp(prefix="swdtest-click")
    self.addCleanup(shutil.rmtree, self.home, True)
    os.mkdir(os.path.join(self.home, "bin"))
    for name, target in (("python3", sys.executable), ("tmux", shutil.which("tmux"))):
      os.symlink(target, os.path.join(self.home, "bin", name))
    self.swd = os.path.join(self.home, ".local", "bin", "swd")
    os.makedirs(os.path.dirname(self.swd))
    self.env = {k: v for k, v in os.environ.items() if not k.startswith(("SWD_", "XDG_", "TMUX", "ONEBAR"))}
    self.env.update(HOME=self.home, TERM="xterm-256color", LC_ALL=UTF8, SWD_TMUX_SOCKET=h.SOCK,
                    PATH="%s:%s/bin:/usr/bin:/bin" % (os.path.dirname(self.swd), self.home))
    self.conf = os.path.join(self.home, "tmux.conf")
    self.onebar = os.path.join(ONEBAR, "onebar.tmux")

  def tmux(self, *args):
    return tmux(*args, env=self.env)

  def add(self, *lines):
    with open(self.conf, "a") as f:
      f.write("".join(line + "\n" for line in lines))

  def install(self):
    """What a user does: run install.sh, add the line it prints. Returns that plugin."""
    p = subprocess.run(["bash", test_install.INSTALL], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, universal_newlines=True, timeout=120,
                       env=dict(h.clean_env(self.env), SWARMDECK_TARBALL=test_install._work["tar"], TMPDIR=self.home))
    self.assertEqual(p.returncode, 0, p.stdout)
    return re.search(r"run-shell (\S+)", p.stdout).group(1)

  def start(self, *plugins, cols=120, swd=True, later=None):
    """A server with those plugins in its config and an agent. swd: whether that is installed from
    the start; later: returns the plugin to add once the server runs."""
    if swd:
      os.symlink(h.SWD, self.swd)
    # a long host name, as on a CI runner, leaves no room for the tabs and the tile
    self.add("set -g mouse on", "set -g @onebar_os off", *["run-shell '%s'" % p for p in plugins])
    rc, _, err = h.start_server(self.tmux, "-f", self.conf, "new-session", "-d", "-s", "t",
                                "-n", "w0", "-x", str(cols), "-y", "30", "cat")
    self.addCleanup(self.tmux, "kill-server")
    self.assertEqual(rc, 0, err)
    self.tmux("new-window", "-d", "-n", "w1", "-t", "t:", "cat")
    if later:
      click = lambda: "SWD_CLIENT_PID" in self.tmux("show", "-g")[1]  # onebar keeps the click in an option
      self.assertFalse(click())
      self.add("run-shell '%s'" % later())
      self.tmux("source-file", self.conf)
      self.assertTrue(wait_for(click, 15))
    pane = self.tmux("display", "-p", "-t", "t:w0", "#{pane_id}")[1].strip()
    subprocess.run([self.swd, "emit", "--id", "click-1", "--event", "prompt", "--pane", pane, "--cwd", "/tmp/sample",
                    "--pid", str(os.getpid()), "--source", "test"], env=h.clean_env(self.env),
                   stdin=subprocess.DEVNULL, check=True, timeout=20)
    self.screen = Screen(self.env, cols, 30)
    self.addCleanup(self.screen.close)
    # the glyphs depend on the client's width
    self.assertTrue(wait_for(lambda: self.tmux("list-clients")[1]), "no client attached")
    text = wait_for(lambda: self.tmux("display", "-p", "-t", pane, "#{E:@swd_tile_text}")[1].strip(), 15)
    self.tile = re.sub(r"#\[[^]]*\]", "", text).strip()
    self.assertTrue(self.tile, "swd published no tile text")
    self.assertTrue(wait_for(lambda: self.screen.find(self.tile), 15),
                    "no %r in:\n%s" % (self.tile, "\n".join(self.screen.lines())))

  def popup(self):
    lines = self.screen.lines()
    return any("\u250f" in l for l in lines) and any("sample" in l for l in lines)

  def check(self):
    for name in ("w1", "w0"):  # a click on a tab still switches to it
      self.screen.click(name)
      self.assertTrue(wait_for(lambda: self.tmux("display", "-p", "-t", "t:", "#W")[1].strip() == name), name)
    self.screen.click(self.tile)
    self.assertTrue(wait_for(self.popup, 15), "no dashboard:\n" + "\n".join(self.screen.lines()))
    self.screen.send("q")
    self.assertTrue(wait_for(lambda: not self.screen.find("\u250f"), 10), "q did not close it")

  def test_onebar_then_swarmdeck(self):
    self.start(self.onebar, h.PLUGIN)
    self.check()
    p = subprocess.run([os.path.join(ONEBAR, "bin", "onebar"), "doctor"], stdin=subprocess.DEVNULL,
                       env=dict(h.clean_env(self.env), ONEBAR_SOCKET=h.SOCK), stdout=subprocess.PIPE,
                       universal_newlines=True, timeout=30)
    self.assertRegex(p.stdout, r"(?m)^clicks +swd$")

  def test_swarmdeck_then_onebar(self):
    self.add("set -g @swd_popup_style 'fg=colour208'")
    self.start(h.PLUGIN, self.onebar)
    self.check()

  def test_swarmdeck_installed_later_on_a_phone(self):
    self.start(self.onebar, cols=62, swd=False, later=self.install)
    self.check()

  def test_onebar_added_later_on_a_phone(self):
    self.start(h.PLUGIN, cols=62, later=lambda: self.onebar)
    self.check()

  def test_without_the_swarmdeck_plugin(self):
    self.start(self.onebar)
    self.check()

  def test_an_older_onebar_still_shows_the_tile(self):
    old = os.path.join(self.home, "onebar")
    os.mkdir(old)
    tar = subprocess.run(["git", "-C", ONEBAR, "archive", OLD], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if tar.returncode != 0:
      self.skipTest("this onebar checkout has no tag " + OLD)
    subprocess.run(["tar", "-x", "-C", old], input=tar.stdout, check=True)
    self.assertFalse(os.path.exists(os.path.join(old, "lib", "clicks.sh")))
    self.start(os.path.join(old, "onebar.tmux"), h.PLUGIN)  # it waits for the tile
    self.screen.click(self.tile)
    time.sleep(0.5)
    self.assertFalse(self.popup())


if __name__ == "__main__":
  unittest.main()
