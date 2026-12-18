import os
import re
import subprocess
import unittest

from swarmdeck import cli, integration, state
from swarmdeck.ui import glyphs

from .test_isolation import ROOT

# spec 4.2 and 2.3
TILE_KEYS = {"tile", "rank", "side", "icon", "color", "text", "plain", "when", "requires",
             "min_cols", "state", "job", "every"}
PER_STATE = {"icon", "color", "text"}
HUES = {"red", "coral", "orange", "amber", "yellow", "lime", "green", "teal", "cyan", "sky",
        "blue", "indigo", "purple", "magenta", "pink", "rose"}
ROLES = {"bg_sunk", "bg", "surface_1", "surface_2", "surface_3", "border", "fg", "fg_dim",
         "fg_mute", "fg_faint", "on_accent", "accent", "ok", "warn", "error", "info", "muted"}
NAME = re.compile(r"[a-z0-9-]+\Z")


def parse(text):
  out = {}
  for line in text.splitlines():
    if not line.strip() or line.startswith("#"):
      continue
    key, eq, val = line.partition("=")
    assert eq, line
    out[key] = val
  return out


class TileTest(unittest.TestCase):
  def setUp(self):
    self.text = integration.onebar_tile()
    self.tile = parse(self.text)

  def test_only_valid_keys(self):
    for key in self.tile:
      base, dot, state_name = key.partition(".")
      self.assertIn(base, PER_STATE if dot else TILE_KEYS, key)
      if dot:
        self.assertIn(state_name, state.URGENCY, key)

  def test_contract_version_and_required_parts(self):
    self.assertEqual(self.tile["tile"], "1")
    self.assertIn(self.tile["side"], ("left", "right", "top"))
    self.assertRegex(self.tile["rank"], r"^\d+$")
    self.assertEqual(self.tile["requires"], "swd")

  def test_every_colour_is_a_hue_or_a_role(self):
    names = {v for k, v in self.tile.items() if k == "color" or k.startswith("color.")}
    self.assertTrue(names)
    self.assertLessEqual(names, HUES | ROLES)

  def test_a_colour_for_every_state_and_none_a_catppuccin_name(self):
    for st in state.URGENCY:
      self.assertIn("color.%s" % st, self.tile)
    self.assertFalse({"mauve", "peach", "sapphire", "lavender", "overlay0", "overlay1", "overlay2"}
                     & set(self.tile.values()))

  def test_colours_follow_the_catppuccin_column(self):
    # spec 2.3: peach -> orange, lavender -> indigo, overlay0 -> fg_faint, sky -> cyan, ...
    self.assertEqual(integration.onebar_name("peach"), "orange")
    self.assertEqual(integration.onebar_name("lavender"), "indigo")
    self.assertEqual(integration.onebar_name("mauve"), "purple")
    self.assertEqual(integration.onebar_name("sapphire"), "sky")
    self.assertEqual(integration.onebar_name("sky"), "cyan")
    self.assertEqual(integration.onebar_name("flamingo"), "coral")
    self.assertEqual(integration.onebar_name("maroon"), "rose")
    self.assertEqual(integration.onebar_name("overlay0"), "fg_faint")
    self.assertEqual(integration.onebar_name("overlay1"), "fg_mute")
    for st, cat in glyphs.STATE_COLOUR.items():
      self.assertEqual(self.tile["color.%s" % st], integration.onebar_name(cat), st)

  def test_every_name_swd_draws_with_has_a_translation(self):
    for cat in set(glyphs.STATE_COLOUR.values()):
      self.assertIn(integration.onebar_name(cat), HUES | ROLES)

  def test_the_icon_is_the_swd_glyph_as_byte_escapes(self):
    self.assertEqual(self.tile["icon"], "\\xf3\\xb0\\xaf\\x89")
    raw = bytes(int(h, 16) for h in re.findall(r"\\x([0-9a-f]{2})", self.tile["icon"]))
    self.assertEqual(raw.decode("utf-8"), glyphs.glyph("swd", glyphs.NERD))
    self.assertNotIn(glyphs.glyph("swd", glyphs.NERD), self.text)  # no raw glyph bytes

  def test_state_and_text_come_from_the_new_tile_options_not_the_pane_option(self):
    self.assertEqual(self.tile["state"], "#{@swd_tile_state}")
    self.assertEqual(self.tile["text"], "#{E:@swd_tile_text}")
    self.assertNotIn("@swd_state", self.text.replace("@swd_tile_state", ""))

  def test_the_job_is_swd_tick_every_ten_seconds_like_the_plugin_guard(self):
    self.assertEqual(self.tile["job"], "swd tick")
    self.assertEqual(self.tile["every"], "10")
    with open(os.path.join(ROOT, "swarmdeck.tmux"), encoding="utf-8") as f:
      self.assertIn("-ge %s ]" % self.tile["every"], f.read())

  def test_the_tile_is_named_swd(self):
    # the file is swd.tile and its overrides are @onebar_swd_<key>; `_` separates name and key
    self.assertRegex("swd", NAME)
    self.assertTrue(self.text.splitlines()[0].startswith("#"))
    self.assertIn("swd.tile", self.text.splitlines()[0])

  def test_no_tabs_no_long_lines_and_one_trailing_newline(self):
    self.assertNotIn("\t", self.text)
    self.assertTrue(self.text.endswith("\n") and not self.text.endswith("\n\n"))


class CommandTest(unittest.TestCase):
  def run_cli(self, *args):
    import io
    from unittest import mock
    out, err = io.StringIO(), io.StringIO()
    with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
      code = cli.main(list(args))
    return code, out.getvalue(), err.getvalue()

  def test_prints_the_tile(self):
    code, out, err = self.run_cli("integration", "onebar")
    self.assertEqual((code, out), (0, integration.onebar_tile()))

  def test_the_launcher_prints_the_same(self):
    p = subprocess.run([os.path.join(ROOT, "bin", "swd"), "integration", "onebar"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                       timeout=30)
    self.assertEqual((p.returncode, p.stdout), (0, integration.onebar_tile()))

  def test_other_targets_are_a_usage_error(self):
    for args in (["integration"], ["integration", "tmux"], ["integration", "onebar", "x"],
                 ["integration", "nocap", "x"]):
      code, out, err = self.run_cli(*args)
      self.assertEqual((code, out), (2, ""), args)
      self.assertIn("integration needs a target: onebar or nocap", err)

  def test_prints_the_nocap_segment(self):
    code, out, err = self.run_cli("integration", "nocap")
    self.assertEqual((code, out), (0, integration.nocap_segment()))
    self.assertIn("seg_swd()", out)

  def test_help(self):
    code, out, _ = self.run_cli("integration", "--help")
    self.assertEqual(code, 0)
    self.assertIn("swd integration (onebar | nocap)", out)


if __name__ == "__main__":
  unittest.main()
