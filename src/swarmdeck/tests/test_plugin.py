import json
import os
import re
import unittest

from swarmdeck import hook_claude

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
PLUGIN = os.path.join(ROOT, "integrations", "claude")


def load(*parts):
  with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
    return json.load(f)


class MarketplaceTest(unittest.TestCase):
  def test_one_plugin_pointing_at_the_integration_folder(self):
    m = load(".claude-plugin", "marketplace.json")
    self.assertEqual(m["name"], "swarmdeck")
    self.assertEqual([p["name"] for p in m["plugins"]], ["swarmdeck"])
    self.assertEqual(m["plugins"][0]["source"], "./integrations/claude")
    self.assertTrue(os.path.isdir(os.path.join(ROOT, m["plugins"][0]["source"])))

  def test_the_manifest_names_the_plugin_and_matches_the_package_version(self):
    p = load("integrations", "claude", ".claude-plugin", "plugin.json")
    self.assertEqual(p["name"], "swarmdeck")
    from swarmdeck import __version__ as version
    self.assertEqual(p["version"], version)
    self.assertEqual(load(".claude-plugin", "marketplace.json")["plugins"][0]["version"], version)


class HooksTest(unittest.TestCase):
  def setUp(self):
    self.hooks = load("integrations", "claude", "hooks", "hooks.json")["hooks"]

  def test_it_covers_every_event_swd_knows(self):
    self.assertEqual(set(self.hooks), set(hook_claude.KNOWN))
    self.assertEqual(len(self.hooks), 19)

  def test_each_event_runs_the_guarded_command(self):
    for event, entries in self.hooks.items():
      self.assertEqual(len(entries), 1, event)
      h = entries[0]["hooks"][0]
      self.assertEqual(len(entries[0]["hooks"]), 2 if event == "SessionStart" else 1, event)
      self.assertEqual(h["type"], "command", event)
      self.assertEqual(h["command"],
                       "command -v swd >/dev/null 2>&1 && swd hook claude %s; true" % event)

  def test_only_session_end_is_synchronous_with_its_two_second_timeout(self):
    for event, entries in self.hooks.items():
      h = entries[0]["hooks"][0]
      if event == "SessionEnd":
        self.assertEqual((h.get("async"), h.get("timeout")), (None, 2))
      else:
        self.assertEqual((h.get("async"), h.get("timeout")), (True, None), event)

  def test_session_start_has_one_more_synchronous_hook_for_the_install_hint(self):
    # sync: an async hook's systemMessage is delivered to the model, not shown to the user
    hint = self.hooks["SessionStart"][0]["hooks"][1]
    self.assertEqual(hint["type"], "command")
    self.assertNotIn("async", hint)
    self.assertEqual(hint["timeout"], 5)
    self.assertEqual(hint["command"],
                     'command -v swd >/dev/null 2>&1 || bash "${CLAUDE_PLUGIN_ROOT}/hooks/hint.sh"; true')
    self.assertTrue(os.path.isfile(os.path.join(PLUGIN, "hooks", "hint.sh")))
    self.assertTrue(os.access(os.path.join(PLUGIN, "hooks", "hint.sh"), os.X_OK))

  def test_only_notification_has_a_matcher(self):
    for event, entries in self.hooks.items():
      self.assertEqual("matcher" in entries[0], event == "Notification", event)
    self.assertEqual(self.hooks["Notification"][0]["matcher"],
                     "elicitation_dialog|elicitation_url_dialog|elicitation_response|elicitation_complete")


if __name__ == "__main__":
  unittest.main()
