import contextlib
import glob
import io
import json
import os
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from swarmdeck import cli, hook_claude, setup_claude

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
OTHER = {"type": "command", "command": "$HOME/.claude/hooks/other.sh"}


class SetupCase(unittest.TestCase):
  def setUp(self):
    self.home = tempfile.mkdtemp(prefix="swdtest-home")
    self.addCleanup(shutil.rmtree, self.home, True)
    p = mock.patch.dict(os.environ, {"HOME": self.home})
    p.start()
    self.addCleanup(p.stop)
    self.claude = os.path.join(self.home, ".claude")
    self.path = os.path.join(self.claude, "settings.json")

  def write(self, data, mode=None):
    os.makedirs(self.claude, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data, indent=2) + "\n"
    with open(self.path, "w") as f:
      f.write(text)
    if mode:
      os.chmod(self.path, mode)

  def read(self):
    with open(self.path) as f:
      return json.load(f)

  def raw(self):
    with open(self.path) as f:
      return f.read()

  def backups(self):
    return sorted(glob.glob(self.path + ".swarmdeck-*.bak"))

  def run_cli(self, *argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
      code = cli.main(["setup", "claude"] + list(argv))
    return code, out.getvalue(), err.getvalue()


class AddTest(SetupCase):
  def test_a_missing_file_is_created_with_every_event_and_no_backup(self):
    code, out, err = self.run_cli()
    self.assertEqual((code, err), (0, ""))
    self.assertIn("added 17 events", out)
    hooks = self.read()["hooks"]
    self.assertEqual(set(hooks), set(hook_claude.KNOWN))
    for event, entries in hooks.items():
      self.assertEqual(entries, [setup_claude.entry(event)], event)
    self.assertEqual(self.backups(), [])
    self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

  def test_the_entries_are_the_ones_the_plugin_ships(self):
    with open(os.path.join(ROOT, "integrations", "claude", "hooks", "hooks.json")) as f:
      shipped = json.load(f)["hooks"]
    # the plugin's one extra, the install hint, is not a settings hook
    start = shipped["SessionStart"][0]["hooks"]
    self.assertEqual(len(start), 2)
    self.assertIn("hint.sh", start[1]["command"])
    shipped["SessionStart"] = [{"hooks": start[:1]}]
    self.assertEqual(shipped, {e: [setup_claude.entry(e)] for e in setup_claude.EVENTS})
    self.assertEqual(set(setup_claude.EVENTS), set(hook_claude.KNOWN))

  def test_other_keys_and_hooks_are_kept_and_a_backup_is_made_first(self):
    original = {
      "permissions": {"allow": ["Bash(ls)"]}, "model": "opus",
      "hooks": {
        "Stop": [{"hooks": [OTHER]}],
        "PreToolUse": [{"matcher": "Bash", "hooks": [OTHER]}],
        "Custom": [{"hooks": [OTHER]}],
      },
    }
    self.write(original, mode=0o644)
    before = self.raw()
    code, out, err = self.run_cli()
    self.assertEqual(code, 0, err)
    data = self.read()
    self.assertEqual(data["permissions"], original["permissions"])
    self.assertEqual(data["model"], "opus")
    self.assertEqual(data["hooks"]["Custom"], original["hooks"]["Custom"])
    self.assertEqual(data["hooks"]["Stop"][0], original["hooks"]["Stop"][0])
    self.assertEqual(data["hooks"]["Stop"][1], setup_claude.entry("Stop"))
    self.assertEqual(data["hooks"]["PreToolUse"][0], original["hooks"]["PreToolUse"][0])
    (backup,) = self.backups()
    with open(backup) as f:
      self.assertEqual(f.read(), before)
    self.assertIn(backup, out)
    self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o644)

  def test_a_second_run_changes_nothing(self):
    self.write({"model": "opus"})
    self.run_cli()
    first, backups = self.raw(), self.backups()
    code, out, _ = self.run_cli()
    self.assertEqual(code, 0)
    self.assertIn("already set up", out)
    self.assertEqual(self.raw(), first)
    self.assertEqual(self.backups(), backups)

  def test_an_existing_swd_hook_for_an_event_is_not_doubled(self):
    old = {"hooks": [{"type": "command", "command": '"$HOME/bin/swd" hook claude Stop; true'}]}
    self.write({"hooks": {"Stop": [old]}})
    self.run_cli()
    self.assertEqual(self.read()["hooks"]["Stop"], [old])
    self.assertEqual(len(self.read()["hooks"]), 17)

  def test_a_run_takes_out_its_own_hooks_for_retired_events(self):
    self.run_cli()
    want, data = self.read(), self.read()
    data["hooks"].update({e: [setup_claude.entry(e)] for e in setup_claude.RETIRED})
    data["hooks"]["TaskCreated"].append({"hooks": [OTHER]})
    self.write(data)
    before = self.raw()
    code, out, err = self.run_cli()
    self.assertEqual((code, err), (0, ""))
    self.assertIn("removed 2 retired events from", out)
    self.assertNotIn("added", out)
    want["hooks"]["TaskCreated"] = [{"hooks": [OTHER]}]
    self.assertEqual(self.read(), want)
    (backup,) = self.backups()
    with open(backup) as f:
      self.assertEqual(f.read(), before)
    self.assertIn("already set up", self.run_cli()[1])
    self.assertEqual(self.backups(), [backup])

  def test_a_run_leaves_a_command_with_more_in_it_than_ours(self):
    self.run_cli()
    data = self.read()
    commands = ["~/log.sh; swd hook claude TaskCreated", "my-swd hook claude TaskCreated"]
    data["hooks"]["TaskCreated"] = [{"hooks": [{"type": "command", "command": c} for c in commands]}]
    self.write(data)
    self.assertIn("already set up", self.run_cli()[1])
    self.assertEqual(self.read(), data)

  def test_a_run_that_adds_and_removes_says_both(self):
    self.write({"hooks": {"TaskCompleted": [setup_claude.entry("TaskCompleted")]}})
    out = self.run_cli()[1]
    self.assertIn("added 17 events", out)
    self.assertIn("removed 1 retired events from", out)
    self.assertNotIn("TaskCompleted", self.read()["hooks"])

  def test_the_notification_matcher_is_kept(self):
    self.run_cli()
    self.assertIn("elicitation_dialog", self.read()["hooks"]["Notification"][0]["matcher"])

  def test_session_end_is_synchronous_with_a_timeout(self):
    self.run_cli()
    hook = self.read()["hooks"]["SessionEnd"][0]["hooks"][0]
    self.assertEqual((hook.get("timeout"), "async" in hook), (2, False))

  def test_a_symlinked_settings_file_stays_a_symlink(self):
    real = os.path.join(self.home, "vault-settings.json")
    with open(real, "w") as f:
      f.write('{"model": "opus"}\n')
    os.makedirs(self.claude)
    os.symlink(real, self.path)
    self.assertEqual(self.run_cli()[0], 0)
    self.assertTrue(os.path.islink(self.path))
    with open(real) as f:
      data = json.load(f)
    self.assertEqual((data["model"], len(data["hooks"])), ("opus", 17))

  def test_the_result_satisfies_doctor(self):
    self.run_cli()
    status, detail, _ = cli._check_hooks()
    self.assertEqual(status, "ok", detail)
    self.assertIn("16 events", detail)
    self.assertIn("Interrupt present", detail)


class RefuseTest(SetupCase):
  def test_the_enabled_plugin_blocks_setup_and_nothing_is_written(self):
    self.write({"enabledPlugins": {"swarmdeck@swarmdeck": True}})
    before = self.raw()
    code, out, err = self.run_cli()
    self.assertEqual((code, out), (1, ""))
    self.assertIn("plugin is enabled", err)
    self.assertEqual(self.raw(), before)
    self.assertEqual(self.backups(), [])

  def test_a_disabled_plugin_does_not_block(self):
    self.write({"enabledPlugins": {"swarmdeck@swarmdeck": False}})
    self.assertEqual(self.run_cli()[0], 0)

  def test_invalid_json_is_left_alone(self):
    self.write("{not json")
    code, out, err = self.run_cli()
    self.assertEqual((code, out), (1, ""))
    self.assertIn("not valid JSON", err)
    self.assertEqual(self.raw(), "{not json")
    self.assertEqual(self.backups(), [])

  def test_wrong_shapes_are_left_alone(self):
    for text in ("[]", '{"hooks": []}', '{"hooks": {"Stop": 5}}'):
      self.write(text)
      code, _, err = self.run_cli()
      self.assertEqual(code, 1, text)
      self.assertIn("nothing was changed", err, text)
      self.assertEqual(self.raw(), text)

  def test_usage_errors(self):
    for argv in (["setup"], ["setup", "pi"], ["setup", "claude", "--bogus"],
                 ["setup", "claude", "--remove", "x"]):
      out, err = io.StringIO(), io.StringIO()
      with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        self.assertEqual(cli.main(argv), 2, argv)
      self.assertIn("usage: swd", err.getvalue())
    self.assertFalse(os.path.exists(self.path))

  def test_help(self):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
      self.assertEqual(cli.main(["setup", "--help"]), 0)
      self.assertEqual(cli.main(["setup", "claude", "-h"]), 0)
    self.assertEqual(out.getvalue().count("usage: swd setup claude"), 2)


class RemoveTest(SetupCase):
  def test_it_removes_only_swarmdeck_and_restores_the_original(self):
    original = {
      "model": "opus",
      "hooks": {
        "Stop": [{"hooks": [OTHER]}],
        "SessionStart": [{"hooks": [OTHER]}],
        "Custom": [{"hooks": [OTHER]}],
      },
    }
    self.write(original)
    self.run_cli()
    code, out, err = self.run_cli("--remove")
    self.assertEqual((code, err), (0, ""))
    self.assertIn("removed 17 events", out)
    self.assertEqual(self.read(), original)
    self.assertEqual(len(self.backups()), 2)

  def test_a_file_with_no_other_hooks_loses_the_hooks_key(self):
    self.write({"model": "opus"})
    self.run_cli()
    self.run_cli("--remove")
    self.assertEqual(self.read(), {"model": "opus"})

  def test_a_hook_sharing_an_entry_with_swarmdeck_survives(self):
    mixed = {"matcher": "x", "hooks": [OTHER, setup_claude.entry("Stop")["hooks"][0]]}
    self.write({"hooks": {"Stop": [mixed]}})
    self.run_cli("--remove")
    self.assertEqual(self.read(), {"hooks": {"Stop": [{"matcher": "x", "hooks": [OTHER]}]}})

  def test_hooks_only_an_older_version_added_are_removed_too(self):
    old = {e: [setup_claude.entry(e)] for e in ("Stop", "TaskCreated", "TaskCompleted")}
    old["TaskCreated"].append({"hooks": [OTHER]})
    self.write({"hooks": old})
    self.run_cli("--remove")
    self.assertEqual(self.read(), {"hooks": {"TaskCreated": [{"hooks": [OTHER]}]}})

  def test_nothing_to_remove_writes_and_backs_up_nothing(self):
    self.write({"hooks": {"Stop": [{"hooks": [OTHER]}]}})
    before = self.raw()
    code, out, _ = self.run_cli("--remove")
    self.assertEqual(code, 0)
    self.assertIn("no swarmdeck hooks to remove", out)
    self.assertEqual(self.raw(), before)
    self.assertEqual(self.backups(), [])

  def test_a_missing_file_is_fine(self):
    code, out, _ = self.run_cli("--remove")
    self.assertEqual(code, 0)
    self.assertFalse(os.path.exists(self.path))

  def test_remove_works_while_the_plugin_is_enabled(self):
    self.write({"enabledPlugins": {"swarmdeck@swarmdeck": True},
                "hooks": {"Stop": [setup_claude.entry("Stop")]}})
    self.assertEqual(self.run_cli("--remove")[0], 0)
    self.assertEqual(self.read(), {"enabledPlugins": {"swarmdeck@swarmdeck": True}})

  def test_the_old_staged_form_is_removed_too(self):
    staged = {"hooks": [{"type": "command", "async": True,
                         "command": '[ -x "$HOME/bin/swd" ] && "$HOME/bin/swd" hook claude Stop; true'}]}
    self.write({"hooks": {"Stop": [{"hooks": [OTHER]}, staged]}})
    self.run_cli("--remove")
    self.assertEqual(self.read(), {"hooks": {"Stop": [{"hooks": [OTHER]}]}})


class HomeGuardTest(unittest.TestCase):
  def test_the_path_follows_home(self):
    with mock.patch.dict(os.environ, {"HOME": "/nowhere"}):
      self.assertEqual(setup_claude.settings_path(), "/nowhere/.claude/settings.json")


if __name__ == "__main__":
  unittest.main()
