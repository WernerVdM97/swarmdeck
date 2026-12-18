"""hooks/hint.sh: the once-a-day install hint, run with a temporary HOME and plugin folders."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from .test_isolation import ROOT

HINT = os.path.join(ROOT, "integrations", "claude", "hooks", "hint.sh")
BASHES = sorted({b for b in ("/bin/bash", shutil.which("bash"), "/opt/homebrew/bin/bash",
                             "/usr/local/bin/bash") if b and os.path.exists(b)})
DAY = 86400

# stat as only one userland has it: GNU takes -c, BSD takes -f; each refuses the other's flag
STAT_STUB = """#!%s
import os, sys
a = sys.argv[1:]
if a[:2] == [%r, %r]:
  print(int(os.stat(a[2]).st_mtime))
else:
  sys.exit(1)
"""


class HintCase(unittest.TestCase):
  def setUp(self):
    self.home = tempfile.mkdtemp(prefix="swdtest-hint")
    self.addCleanup(shutil.rmtree, self.home, True)
    self.data = os.path.join(self.home, "plugin-data")
    self.stamp = os.path.join(self.data, "install-hint")
    self.bin = os.path.join(self.home, "bin")
    os.makedirs(self.bin)
    self.stat_dir = None

  def env(self, **extra):
    path = ([self.stat_dir] if self.stat_dir else []) + [self.bin, "/usr/bin", "/bin"]
    env = {"HOME": self.home, "PATH": os.pathsep.join(path), "CLAUDE_PLUGIN_DATA": self.data}
    env.update(extra)
    return {k: v for k, v in env.items() if v is not None}

  def run_hint(self, bash="/bin/bash", **extra):
    p = subprocess.run([bash, HINT], env=self.env(**extra), stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                       timeout=30)
    return p.returncode, p.stdout, p.stderr

  def age(self, seconds):
    t = time.time() - seconds
    os.utime(self.stamp, (t, t))

  def force_stat(self, flavour):
    self.stat_dir = os.path.join(self.home, "stat-" + flavour)
    os.makedirs(self.stat_dir)
    flag = "-c" if flavour == "gnu" else "-f"
    fmt = "%Y" if flavour == "gnu" else "%m"
    path = os.path.join(self.stat_dir, "stat")
    with open(path, "w") as f:
      f.write(STAT_STUB % (sys.executable, flag, fmt))
    os.chmod(path, 0o755)


class HintTest(HintCase):
  def test_the_first_run_prints_one_json_object_with_only_a_system_message(self):
    code, out, err = self.run_hint()
    self.assertEqual((code, err), (0, ""))
    data = json.loads(out)
    self.assertEqual(list(data), ["systemMessage"])
    msg = data["systemMessage"]
    self.assertIn("curl -fsSL https://raw.githubusercontent.com/WernerVdM97/swarmdeck/main/install.sh | bash", msg)
    self.assertTrue(os.path.isfile(self.stamp))

  def test_it_never_adds_context_for_the_model(self):
    out = self.run_hint()[1]
    for word in ("additionalContext", "hookSpecificOutput", "initialUserMessage"):
      self.assertNotIn(word, out)

  def test_a_second_run_the_same_day_is_silent(self):
    self.run_hint()
    self.assertEqual(self.run_hint(), (0, "", ""))

  def test_a_stamp_under_a_day_old_is_silent_and_one_over_prints_again(self):
    self.run_hint()
    self.age(DAY - 120)
    self.assertEqual(self.run_hint(), (0, "", ""))
    self.age(DAY + 5)
    code, out, _ = self.run_hint()
    self.assertIn("systemMessage", out)
    self.assertEqual(self.run_hint(), (0, "", ""))  # the stamp moved to now

  def test_a_stamp_in_the_future_does_not_silence_it_for_good(self):
    self.run_hint()
    self.age(-3 * DAY)
    self.assertIn("systemMessage", self.run_hint()[1])

  def test_with_swd_on_the_path_it_prints_nothing_and_writes_nothing(self):
    swd = os.path.join(self.bin, "swd")
    with open(swd, "w") as f:
      f.write("#!/bin/sh\nexit 0\n")
    os.chmod(swd, 0o755)
    self.assertEqual(self.run_hint(), (0, "", ""))
    self.assertFalse(os.path.exists(self.data))

  def test_an_unset_plugin_data_falls_back_to_a_cache_folder_under_home(self):
    code, out, _ = self.run_hint(CLAUDE_PLUGIN_DATA=None)
    self.assertIn("systemMessage", out)
    self.assertTrue(os.path.isfile(os.path.join(self.home, ".cache", "swarmdeck", "install-hint")))
    self.assertEqual(self.run_hint(CLAUDE_PLUGIN_DATA=None), (0, "", ""))

  def test_when_the_stamp_cannot_be_written_it_stays_silent_rather_than_repeat(self):
    blocker = os.path.join(self.home, "file")
    with open(blocker, "w") as f:
      f.write("x")
    self.assertEqual(self.run_hint(CLAUDE_PLUGIN_DATA=os.path.join(blocker, "sub")), (0, "", ""))

  def test_a_stamp_whose_age_cannot_be_read_is_silent(self):
    self.run_hint()
    self.force_stat("gnu")
    with open(os.path.join(self.stat_dir, "stat"), "w") as f:
      f.write("#!/bin/sh\necho oops\n")
    self.assertEqual(self.run_hint(), (0, "", ""))

  def test_the_message_is_one_line_of_valid_json(self):
    out = self.run_hint()[1]
    self.assertEqual(out.count("\n"), 1)
    self.assertTrue(out.endswith("\n"))


class EveryBashAndStatTest(HintCase):
  def cycle(self, bash):
    self.assertIn("systemMessage", self.run_hint(bash)[1], bash)
    self.assertEqual(self.run_hint(bash), (0, "", ""), bash)
    self.age(DAY + 5)
    self.assertIn("systemMessage", self.run_hint(bash)[1], bash)
    self.age(60)
    self.assertEqual(self.run_hint(bash), (0, "", ""), bash)
    shutil.rmtree(self.data)

  def test_each_bash_on_this_machine(self):
    self.assertTrue(BASHES)
    for bash in BASHES:
      self.cycle(bash)

  def test_the_gnu_stat_branch(self):
    self.force_stat("gnu")
    for bash in BASHES:
      self.cycle(bash)

  def test_the_bsd_stat_branch(self):
    self.force_stat("bsd")
    for bash in BASHES:
      self.cycle(bash)


class ScriptTest(unittest.TestCase):
  def test_it_is_executable_and_bash_3_2_syntax_clean(self):
    self.assertTrue(os.access(HINT, os.X_OK))
    p = subprocess.run(["/bin/bash", "-n", HINT], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    self.assertEqual(p.returncode, 0, p.stderr)

  def test_the_hook_command_runs_it_only_when_swd_is_missing(self):
    with open(os.path.join(ROOT, "integrations", "claude", "hooks", "hooks.json")) as f:
      cmd = json.load(f)["hooks"]["SessionStart"][0]["hooks"][1]["command"]
    home = tempfile.mkdtemp(prefix="swdtest-hint")
    self.addCleanup(shutil.rmtree, home, True)
    plugin = os.path.join(home, "plugin root")  # a space in the path
    os.makedirs(os.path.join(plugin, "hooks"))
    shutil.copy(HINT, os.path.join(plugin, "hooks", "hint.sh"))
    env = {"HOME": home, "PATH": "/usr/bin:/bin", "CLAUDE_PLUGIN_ROOT": plugin,
           "CLAUDE_PLUGIN_DATA": os.path.join(home, "data")}
    p = subprocess.run(["/bin/sh", "-c", cmd], env=env, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
    self.assertEqual((p.returncode, p.stderr), (0, ""))
    self.assertIn("systemMessage", json.loads(p.stdout))
    bin_dir = os.path.join(home, "bin")
    os.makedirs(bin_dir)
    swd = os.path.join(bin_dir, "swd")
    with open(swd, "w") as f:
      f.write("#!/bin/sh\nexit 0\n")
    os.chmod(swd, 0o755)
    shutil.rmtree(env["CLAUDE_PLUGIN_DATA"])
    env["PATH"] = bin_dir + ":/usr/bin:/bin"
    p = subprocess.run(["/bin/sh", "-c", cmd], env=env, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
    self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))


if __name__ == "__main__":
  unittest.main()
