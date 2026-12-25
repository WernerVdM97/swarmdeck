import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
INSTALL = os.path.join(ROOT, "install.sh")
SKIP = {".git", "__pycache__", ".venv", "build", "dist"}
_work = {}


def setUpModule():
  _work["dir"] = tempfile.mkdtemp(prefix="swdtest-inst")
  _work["tar"] = os.path.join(_work["dir"], "swarmdeck.tar.gz")

  def keep(info):
    parts = info.name.split("/")
    if any(p in SKIP or p.endswith(".egg-info") or p.endswith(".pyc") for p in parts):
      return None
    return info

  with tarfile.open(_work["tar"], "w:gz") as t:
    t.add(ROOT, arcname="swarmdeck-test", filter=keep)


def tearDownModule():
  shutil.rmtree(_work["dir"], True)


class InstallCase(unittest.TestCase):
  bash = shutil.which("bash")

  def setUp(self):
    self.home = tempfile.mkdtemp(prefix="swdtest-home")
    self.addCleanup(shutil.rmtree, self.home, True)
    self.stubs = os.path.join(self.home, "stubs")
    os.makedirs(self.stubs)
    # a path with the running python and the system tools only: never the user's claude or tmux
    self.pybin = os.path.join(self.home, "pybin")
    os.makedirs(self.pybin)
    os.symlink(sys.executable, os.path.join(self.pybin, "python3"))
    self.path = self.stubs + ":" + self.pybin + ":/usr/bin:/bin"
    self.data = os.path.join(self.home, ".local", "share", "swarmdeck")
    self.bin = os.path.join(self.home, ".local", "bin")

  def env(self, **extra):
    env = {"HOME": self.home, "PATH": self.path,
           "SWARMDECK_TARBALL": _work["tar"], "TMPDIR": self.home, "PYTHONDONTWRITEBYTECODE": "1"}
    env.update(extra)
    return env

  def install(self, *args, **extra):
    p = subprocess.run([self.bash, INSTALL] + list(args), env=self.env(**extra),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                       timeout=120)
    return p.returncode, p.stdout, p.stderr

  def stub(self, name, body):
    path = os.path.join(self.stubs, name)
    with open(path, "w") as f:
      f.write("#!/bin/sh\n" + body)
    os.chmod(path, 0o755)

  def files(self):
    """Every file and symlink under HOME except the stubs and temporary dirs."""
    out = []
    for d, dirs, names in os.walk(self.home):
      if d.startswith((self.stubs, self.pybin)) or os.path.basename(d) in ("tools",):
        continue
      out += [os.path.join(d, n) for n in names]
      out += [os.path.join(d, n) for n in dirs if os.path.islink(os.path.join(d, n))]
    return out

  def run_swd(self, *args):
    p = subprocess.run([os.path.join(self.bin, "swd")] + list(args),
                       env=dict(self.env(), SWD_STATE_DIR=os.path.join(self.home, "st"),
                                SWD_CONFIG=os.path.join(self.home, "c.conf")),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                       timeout=60)
    return p.returncode, p.stdout, p.stderr


class InstallTest(InstallCase):
  def test_install_links_both_commands_and_they_run(self):
    code, out, err = self.install()
    self.assertEqual(code, 0, err)
    self.assertTrue(os.path.isdir(os.path.join(self.data, "current", "src", "swarmdeck")))
    for name in ("swd", "swarmdeck"):
      link = os.path.join(self.bin, name)
      self.assertTrue(os.path.islink(link), name)
      self.assertIn("usage: swd", self.run_swd("--help")[1])
    swarmdeck = subprocess.run([os.path.join(self.bin, "swarmdeck"), "--help"], env=self.env(),
                               stdout=subprocess.PIPE, universal_newlines=True)
    self.assertIn("usage: swd", swarmdeck.stdout)

  def test_every_written_path_is_printed(self):
    code, out, _ = self.install()
    for path in (os.path.join(self.bin, "swd"), os.path.join(self.bin, "swarmdeck"), self.data):
      self.assertIn(path, out)

  def test_it_prints_the_tmux_lines_for_tpm_and_for_run_shell(self):
    code, out, _ = self.install()
    self.assertIn("run-shell %s/current/swarmdeck.tmux" % self.data, out)
    self.assertIn("set -g @plugin 'WernerVdM97/swarmdeck'", out)
    self.assertTrue(os.access(os.path.join(self.data, "current", "swarmdeck.tmux"), os.X_OK))

  def test_the_version_comes_from_the_package_for_a_local_tarball(self):
    self.install()
    from swarmdeck import __version__ as version
    self.assertEqual(os.readlink(os.path.join(self.data, "current")), version)

  def test_reinstall_upgrades_in_place_and_drops_the_old_version(self):
    self.assertEqual(self.install("--ref", "v1.0.0")[0], 0)
    self.assertEqual(self.install("--ref", "v1.1.0")[0], 0)
    self.assertEqual(os.readlink(os.path.join(self.data, "current")), "v1.1.0")
    self.assertEqual(sorted(n for n in os.listdir(self.data) if not n.startswith(".")),
                     ["current", "v1.1.0"])
    self.assertIn("usage: swd", self.run_swd("--help")[1])

  def test_an_update_names_onebar_rebuild_where_onebar_is_installed(self):
    hint = "onebar rebuild"
    self.assertNotIn(hint, self.install("--ref", "one")[1])
    self.assertNotIn(hint, self.install("--ref", "two")[1])
    self.stub("onebar", "exit 0\n")
    self.assertIn(hint, self.install("--ref", "three")[1])
    self.assertEqual(self.install("--uninstall")[0], 0)
    self.assertNotIn(hint, self.install("--ref", "one")[1])  # a first install needs a new config line anyway

  def test_the_same_version_twice_is_idempotent(self):
    self.install()
    first = sorted(self.files())
    self.assertEqual(self.install()[0], 0)
    self.assertEqual(sorted(self.files()), first)

  def test_it_never_writes_outside_local(self):
    self.install()
    for path in self.files():
      rel = os.path.relpath(path, self.home)
      self.assertTrue(rel.startswith(".local" + os.sep), rel)

  def test_a_foreign_file_in_the_way_stops_it(self):
    os.makedirs(self.bin)
    with open(os.path.join(self.bin, "swd"), "w") as f:
      f.write("mine")
    code, _, err = self.install()
    self.assertEqual(code, 1)
    self.assertIn("not a link", err)
    with open(os.path.join(self.bin, "swd")) as f:
      self.assertEqual(f.read(), "mine")

  def test_a_failed_or_interrupted_run_keeps_the_version_that_worked(self):
    self.assertEqual(self.install()[0], 0)
    for stub in ("exit 1", 'case "$1" in */x) kill -INT $PPID; sleep 1; exit 1;; esac; exec /bin/mv "$@"',
                 'case "$1" in */.new.*) exit 1;; esac; exec /bin/mv "$@"'):
      self.stub("mv", stub + "\n")
      self.assertNotEqual(self.install()[0], 0, stub)
      self.assertIn("usage: swd", self.run_swd("--help")[1], stub)
      self.assertEqual([n for n in os.listdir(self.data) if n.startswith((".new", ".old"))], [], stub)
    os.remove(os.path.join(self.stubs, "mv"))
    self.assertEqual(self.install()[0], 0)

  def test_a_link_to_something_else_is_left_alone(self):
    os.makedirs(self.bin)
    for name in ("swd", "swarmdeck"):
      link = os.path.join(self.bin, name)
      for target in ("/opt/pipx/venvs/swarmdeck/bin/swd", "/code/swarmdeck/main/bin/swd"):
        os.symlink(target, link)
        self.assertEqual(self.install()[0], 1)
        self.assertFalse(os.path.exists(self.data))
        self.install("--uninstall")
        self.assertEqual(os.readlink(link), target)
        os.remove(link)

  def test_files_it_did_not_write_are_left_alone(self):
    self.install()
    mine = os.path.join(self.data, "mine", "f")
    os.makedirs(os.path.dirname(mine))
    open(mine, "w").close()
    self.install("--ref", "v9")
    self.install("--uninstall")
    self.assertEqual(os.listdir(self.data), ["mine"])
    self.assertTrue(os.path.exists(mine))

  def test_odd_refs_and_a_relative_data_home(self):
    for ref in ("current", "..", ".x", "-x"):
      self.assertEqual(self.install("--ref=" + ref)[0], 1, ref)
    self.assertEqual(self.install(XDG_DATA_HOME="rel")[0], 0)
    self.assertIn("usage: swd", self.run_swd("--help")[1])

  def test_a_bin_folder_off_path_is_warned_about(self):
    _, _, err = self.install()
    self.assertIn("is not on your PATH", err)
    code, _, err = self.install(PATH=self.bin + ":" + self.path)
    self.assertNotIn("is not on your PATH", err)

  def test_python_older_than_3_9_is_refused(self):
    self.stub("python3", 'if [ "$1" = -c ]; then case "$2" in *version_info\\ \\>=*) exit 1;; esac; fi\n'
                         'echo 3.8\n')
    code, _, err = self.install()
    self.assertEqual(code, 1)
    self.assertIn("3.9 or newer", err)
    self.assertEqual(self.files(), [])

  def test_a_missing_python_is_named(self):
    tools = os.path.join(self.home, "tools")
    os.makedirs(tools)
    for name in ("tar", "uname", "mktemp", "mkdir", "rm", "mv", "ln", "sed", "head", "tr",
                 "basename", "grep", "cat", "dirname", "readlink", "rmdir", "xcode-select", "sh"):
      found = shutil.which(name)
      if found:
        os.symlink(found, os.path.join(tools, name))
    code, _, err = self.install(PATH=tools)
    self.assertEqual(code, 1)
    self.assertIn("python3", err)

  def test_not_a_release_tarball_is_refused(self):
    bad = os.path.join(self.home, "bad.tar.gz")
    with tarfile.open(bad, "w:gz") as t:
      t.add(INSTALL, arcname="x/install.sh")
    code, _, err = self.install(SWARMDECK_TARBALL=bad)
    self.assertEqual(code, 1)
    self.assertIn("does not look like a swarmdeck release", err)

  def test_unknown_option_and_help(self):
    code, _, err = self.install("--frobnicate")
    self.assertEqual(code, 1)
    self.assertIn("unknown option", err)
    code, out, _ = self.install("--help")
    self.assertEqual(code, 0)
    self.assertIn("--uninstall", out)
    self.assertEqual(self.files(), [])

  def test_the_download_path_and_latest_tag_through_file_urls(self):
    web = os.path.join(self.home, "web")
    os.makedirs(os.path.join(web, "archive"))
    os.makedirs(os.path.join(web, "api", "releases"))
    shutil.copy(_work["tar"], os.path.join(web, "archive", "v2.0.0.tar.gz"))
    with open(os.path.join(web, "api", "releases", "latest"), "w") as f:
      f.write('{\n  "url": "x",\n  "tag_name": "v2.0.0",\n  "name": "two"\n}\n')
    code, out, err = self.install(SWARMDECK_TARBALL="", SWARMDECK_URL_BASE="file://%s/archive" % web,
                                  SWARMDECK_API_BASE="file://%s/api" % web)
    self.assertEqual(code, 0, err)
    self.assertEqual(os.readlink(os.path.join(self.data, "current")), "v2.0.0")
    self.assertIn("downloading", out)

  def test_no_release_and_no_ref_says_how_to_continue(self):
    web = os.path.join(self.home, "web")
    os.makedirs(web)
    code, _, err = self.install(SWARMDECK_TARBALL="", SWARMDECK_URL_BASE="file://%s/a" % web,
                                SWARMDECK_API_BASE="file://%s/api" % web)
    self.assertEqual(code, 1)
    self.assertIn("--ref", err)


class ClaudeFlagTest(InstallCase):
  def setUp(self):
    super().setUp()
    self.log = os.path.join(self.home, "claude.log")

  def claude_stub(self, rc=0):
    self.stub("claude", 'echo "$*" >> "%s"\nexit %d\n' % (self.log, rc))

  def logged(self):
    try:
      with open(self.log) as f:
        return f.read().splitlines()
    except OSError:
      return []

  def test_the_plugin_is_installed_only_with_the_flag(self):
    self.claude_stub()
    self.install()
    self.assertEqual(self.logged(), [])
    self.assertEqual(self.install("--claude")[0], 0)
    self.assertEqual(self.logged(), ["plugin marketplace add WernerVdM97/swarmdeck",
                                     "plugin install swarmdeck@swarmdeck"])

  def test_the_flag_without_claude_warns_and_still_installs(self):
    code, _, err = self.install("--claude")
    self.assertEqual(code, 1)
    self.assertIn("claude is not on PATH", err)
    self.assertTrue(os.path.islink(os.path.join(self.bin, "swd")))

  def test_a_failing_plugin_step_is_reported(self):
    self.claude_stub(rc=1)
    code, _, err = self.install("--claude")
    self.assertEqual(code, 1)
    self.assertIn("claude plugin install swarmdeck@swarmdeck", err)

  def test_uninstall_removes_the_plugin_only_if_the_installer_added_it(self):
    self.claude_stub()
    self.install()
    self.install("--uninstall")
    self.assertEqual(self.logged(), [])
    self.install("--claude")
    self.install("--uninstall")
    self.assertEqual(self.logged()[2:], ["plugin uninstall swarmdeck@swarmdeck",
                                         "plugin marketplace remove swarmdeck"])


class PiFlagTest(InstallCase):
  def setUp(self):
    super().setUp()
    self.log = os.path.join(self.home, "pi.log")
    self.ext = os.path.join(self.data, "current", "integrations", "pi")

  def pi_stub(self, rc=0):
    # logs the arguments, whether the extension was there, and whatever it could read from stdin
    self.stub("pi", 'echo "$*" >> "%s"\n[ -f "$2/package.json" ] && echo present >> "%s.files"\n'
                    'cat >> "%s.stdin"\nexit %d\n' % (self.log, self.log, self.log, rc))

  def logged(self, suffix=""):
    try:
      with open(self.log + suffix) as f:
        return f.read().splitlines()
    except OSError:
      return []

  def recorded(self):
    with open(os.path.join(self.data, ".installer")) as f:
      return f.read().splitlines().count("pi-extension")

  def test_the_extension_is_installed_only_with_the_flag(self):
    self.pi_stub()
    self.install()
    self.assertEqual(self.logged(), [])
    code, out, err = self.install("--pi")
    self.assertEqual(code, 0, err)
    self.assertIn("installed the pi extension", out)
    self.assertEqual(self.logged(), ["install " + self.ext])
    self.assertEqual(self.logged(".files"), ["present"])
    self.assertEqual(self.recorded(), 1)

  def test_installing_twice_records_it_once(self):
    self.pi_stub()
    self.install("--pi")
    self.assertEqual(self.install("--pi")[0], 0)
    self.assertEqual(self.recorded(), 1)

  def test_pi_does_not_read_the_installers_stdin(self):
    self.pi_stub()
    for args in (["--pi"], ["--uninstall"]):
      subprocess.run([self.bash, INSTALL] + args, env=self.env(), input="the rest of the script\n",
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                     timeout=120)
    self.assertEqual(len(self.logged()), 2)
    self.assertEqual(self.logged(".stdin"), [])

  def test_both_flags_together(self):
    self.pi_stub()
    claude = os.path.join(self.home, "claude.log")
    self.stub("claude", 'echo "$*" >> "%s"\n' % claude)
    self.assertEqual(self.install("--claude", "--pi")[0], 0)
    self.assertEqual(self.logged(), ["install " + self.ext])
    self.assertTrue(os.path.exists(claude))

  def test_the_flag_without_pi_warns_and_still_installs(self):
    code, _, err = self.install("--pi")
    self.assertEqual(code, 1)
    self.assertIn("pi is not on PATH", err)
    self.assertIn('pi install "%s"' % self.ext, err)
    self.assertTrue(os.path.islink(os.path.join(self.bin, "swd")))
    self.assertEqual(self.recorded(), 0)

  def test_a_failing_pi_install_is_reported(self):
    self.pi_stub(rc=1)
    code, _, err = self.install("--pi")
    self.assertEqual(code, 1)
    self.assertIn('pi install "%s"' % self.ext, err)
    self.assertTrue(os.path.islink(os.path.join(self.bin, "swd")))
    self.assertEqual(self.recorded(), 0)

  def old_release(self):
    """A tarball without the extension."""
    old = os.path.join(self.home, "old.tar.gz")
    with tarfile.open(_work["tar"]) as src, tarfile.open(old, "w:gz") as dst:
      for m in src.getmembers():
        if "/integrations/pi" not in m.name:
          dst.addfile(m, src.extractfile(m) if m.isfile() else None)
    return old

  def test_a_release_without_the_extension_is_said_and_pi_is_not_called(self):
    self.pi_stub()
    code, _, err = self.install("--pi", SWARMDECK_TARBALL=self.old_release())
    self.assertEqual(code, 1)
    self.assertIn("has no pi extension", err)
    self.assertEqual(self.logged(), [])
    self.assertEqual(self.recorded(), 0)
    self.assertTrue(os.path.islink(os.path.join(self.bin, "swd")))

  def test_going_back_to_a_release_without_the_extension_warns_when_pi_still_lists_it(self):
    self.pi_stub()
    old = self.old_release()
    remove = 'pi remove "%s"' % self.ext
    self.install()
    self.assertNotIn(remove, self.install(SWARMDECK_TARBALL=old)[2])  # pi never had it
    self.install("--pi")
    self.assertNotIn(remove, self.install()[2])
    code, _, err = self.install(SWARMDECK_TARBALL=old)
    self.assertEqual(code, 0)
    self.assertIn("pi sessions no longer show", err)
    self.assertIn(remove, err)
    self.assertEqual(self.logged(), ["install " + self.ext])
    code, _, err = self.install("--pi", SWARMDECK_TARBALL=old)
    self.assertEqual(code, 1)
    self.assertNotIn("no longer show", err)

  def test_uninstall_removes_the_extension_only_if_the_installer_added_it(self):
    self.pi_stub()
    self.install()
    self.install("--uninstall")
    self.assertEqual(self.logged(), [])
    self.install("--pi")
    code, out, _ = self.install("--uninstall")
    self.assertEqual(code, 0)
    self.assertIn("removed the pi extension", out)
    self.assertEqual(self.logged(), ["install " + self.ext, "remove " + self.ext])
    # the second "present": pi was asked while the files were still there
    self.assertEqual(self.logged(".files"), ["present", "present"])
    self.assertFalse(os.path.exists(self.data))

  def test_uninstall_without_pi_or_with_a_failing_pi_warns_and_carries_on(self):
    for rc, said in ((None, "pi is not on PATH"), (1, "could not remove the pi extension")):
      self.pi_stub()
      self.assertEqual(self.install("--pi")[0], 0)
      if rc is None:
        os.remove(os.path.join(self.stubs, "pi"))
      else:
        self.pi_stub(rc)
      code, out, err = self.install("--uninstall")
      self.assertEqual(code, 0, said)
      self.assertIn(said, err)
      self.assertIn('pi remove "%s"' % self.ext, err)
      self.assertNotIn("removed the pi extension", out)
      self.assertFalse(os.path.exists(self.data), said)

  def test_help_names_the_flag(self):
    self.assertIn("--pi", self.install("--help")[1])


class UninstallTest(InstallCase):
  def test_uninstall_leaves_no_files_and_not_even_its_empty_bin_folder(self):
    self.install()
    code, out, err = self.install("--uninstall")
    self.assertEqual((code, err), (0, ""))
    self.assertEqual(self.files(), [])
    self.assertFalse(os.path.exists(self.data))
    self.assertFalse(os.path.exists(self.bin))

  def test_uninstall_keeps_a_bin_folder_that_was_there_before(self):
    os.makedirs(self.bin)
    with open(os.path.join(self.bin, "other"), "w") as f:
      f.write("x")
    self.install()
    self.install("--uninstall")
    self.assertEqual(os.listdir(self.bin), ["other"])

  def test_uninstall_leaves_user_settings_and_state_alone(self):
    self.install()
    conf = os.path.join(self.home, ".config", "swarmdeck", "swarmdeck.conf")
    os.makedirs(os.path.dirname(conf))
    with open(conf, "w") as f:
      f.write("alerts=0\n")
    self.install("--uninstall")
    self.assertTrue(os.path.exists(conf))

  @unittest.skipUnless(sys.platform == "darwin", "the system python caches under ~/Library on macOS")
  def test_uninstall_clears_the_bytecode_macos_python_cached_for_it(self):
    self.install()
    env = dict(self.env(), SWD_STATE_DIR=os.path.join(self.home, "st"))
    env.pop("PYTHONDONTWRITEBYTECODE")
    subprocess.run([os.path.join(self.bin, "swd"), "--help"], env=env, stdout=subprocess.PIPE,
                   stderr=subprocess.PIPE, timeout=60)
    cache = os.path.join(self.home, "Library", "Caches", "com.apple.python")
    mine = [os.path.join(d, n) for d, _, ns in os.walk(cache) for n in ns if "/swarmdeck/" in d]
    if not mine:
      self.skipTest("this python writes its bytecode elsewhere")
    self.install("--uninstall")
    left = [os.path.join(d, n) for d, _, ns in os.walk(cache) for n in ns if "/swarmdeck/" in d]
    self.assertEqual(left, [])

  def test_uninstall_without_an_install_is_a_noop(self):
    code, out, _ = self.install("--uninstall")
    self.assertEqual(code, 0)
    self.assertIn("nothing to remove", out)

  def test_uninstall_leaves_a_foreign_swd_alone(self):
    os.makedirs(self.bin)
    with open(os.path.join(self.bin, "swd"), "w") as f:
      f.write("mine")
    self.install("--uninstall")
    self.assertTrue(os.path.exists(os.path.join(self.bin, "swd")))


@unittest.skipUnless(os.path.exists("/bin/bash") and sys.platform == "darwin", "macOS bash 3.2 only")
class SystemBashTest(InstallTest):
  """The same suite under /bin/bash, which is 3.2 on macOS."""
  bash = "/bin/bash"


@unittest.skipUnless(os.path.exists("/bin/bash") and sys.platform == "darwin", "macOS bash 3.2 only")
class SystemBashPiTest(PiFlagTest):
  bash = "/bin/bash"


if __name__ == "__main__":
  unittest.main()
