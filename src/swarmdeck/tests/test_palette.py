import os
import shutil
import tempfile
import unittest
from unittest import mock

from swarmdeck import config, palette

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "palette")
MOCHA = os.path.join(FIX, "catppuccin-mocha.env")


class FixtureCase(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.conf = os.path.join(self.tmp, "swarmdeck.conf")
    p = mock.patch.dict(os.environ, {"SWD_CONFIG": self.conf})
    p.start()
    self.addCleanup(p.stop)
    os.environ.pop("SWD_PALETTE", None)

  def palette(self, text, name="p.env"):
    path = os.path.join(self.tmp, name)
    with open(path, "w") as f:
      f.write(text)
    os.environ["SWD_PALETTE"] = path
    return path


class ParseTest(FixtureCase):
  def names(self, text):
    self.palette(text)
    return palette.load()

  def test_name_equals_hex(self):
    p = self.names("red=#111111\nbar=#222222\n")
    self.assertEqual((p["red"], p["bar"]), ("#111111", "#222222"))

  def test_spaced_and_quoted_lines_are_accepted(self):
    p = self.names('red = "#111111"\nblue= \'#222222\'\ngreen   =   #333333\n')
    self.assertEqual((p["red"], p["blue"], p["green"]), ("#111111", "#222222", "#333333"))

  def test_comments_sections_and_junk_skipped(self):
    p = self.names("# Catppuccin\n[colors]\nred=#111111\nnot a pair\n\n  # indented\n")
    self.assertEqual(p["red"], "#111111")
    self.assertEqual(p["blue"], palette.BUILTIN["blue"])

  def test_value_cut_at_first_space(self):
    self.assertEqual(self.names("red=#111111 trailing words\n")["red"], "#111111")

  def test_invalid_hex_skipped(self):
    p = self.names("red=#fff\nblue=f38ba8\ngreen=#f38ba8f\nteal=#gggggg\nsky=#123456\n")
    for name in ("red", "blue", "green", "teal"):
      self.assertEqual(p[name], palette.BUILTIN[name], name)
    self.assertEqual(p["sky"], "#123456")

  def test_key_must_be_lowercase_alnum_underscore(self):
    p = self.names("Red=#111111\nsub-text=#222222\nsub_text=#333333\n")
    self.assertEqual(p["red"], palette.BUILTIN["red"])
    self.assertNotIn("sub-text", p)
    self.assertEqual(p["sub_text"], "#333333")

  def test_uppercase_hex_accepted(self):
    self.assertEqual(self.names("red=#F38BA8\n")["red"], "#F38BA8")

  def test_last_line_without_newline(self):
    self.assertEqual(self.names("red=#111111\nbar=#222222")["bar"], "#222222")

  def test_later_duplicate_wins(self):
    self.assertEqual(self.names("red=#111111\nred=#222222\n")["red"], "#222222")

  def test_equals_inside_value_is_not_a_pair(self):
    self.assertEqual(self.names("red=#111111=x\n")["red"], palette.BUILTIN["red"])

  def test_bad_byte_keeps_the_rest(self):
    path = os.path.join(self.tmp, "bad.env")
    with open(path, "wb") as f:
      f.write(b"red=#111111\nbad=\xff\xfe\nblue=#222222\n")
    os.environ["SWD_PALETTE"] = path
    p = palette.load()
    self.assertEqual((p["red"], p["blue"]), ("#111111", "#222222"))


class BuiltinTest(FixtureCase):
  def test_no_palette_is_catppuccin_mocha(self):
    p = palette.load()
    self.assertEqual(p["red"], "#f38ba8")
    self.assertEqual(p["base"], "#1e1e2e")
    self.assertEqual(palette.mode(), "dark")
    self.assertIsNone(palette.palette_path())

  def test_missing_file_is_the_built_in_palette(self):
    os.environ["SWD_PALETTE"] = os.path.join(self.tmp, "nope.env")
    self.assertEqual(palette.load(), palette._merge({}))
    self.assertIsNone(palette.palette_path())

  def test_unreadable_file_is_the_built_in_palette(self):
    path = self.palette("red=#111111\n")
    os.chmod(path, 0)
    self.addCleanup(os.chmod, path, 0o600)
    if os.access(path, os.R_OK):
      self.skipTest("root reads anything")
    self.assertEqual(palette.hex("red"), "#f38ba8")

  def test_an_empty_file_is_the_built_in_palette(self):
    self.palette("")
    self.assertEqual(palette.hex("accent"), "#fab387")

  def test_the_bundled_fixture_equals_the_built_in_names(self):
    os.environ["SWD_PALETTE"] = MOCHA
    got = palette.load()
    for name, value in palette.BUILTIN.items():
      self.assertEqual(got[name], value, name)


class RolesTest(FixtureCase):
  def test_every_role_resolves_from_the_built_in_palette(self):
    p = palette.load()
    expect = {"bg_sunk": "mantle", "bg": "base", "surface_1": "surface0", "surface_2": "surface1",
              "surface_3": "surface2", "border": "overlay0", "fg": "text", "fg_dim": "subtext0",
              "fg_mute": "overlay1", "on_accent": "crust", "accent": "peach", "ok": "green",
              "warn": "yellow", "error": "red", "info": "sapphire", "muted": "overlay1"}
    self.assertEqual(set(palette.ROLES), set(expect))
    for role, cat in expect.items():
      self.assertEqual(p[role], palette.BUILTIN[cat], role)

  def test_roles_derive_from_the_files_catppuccin_names(self):
    self.palette("peach=#010203\ntext=#040506\n")
    p = palette.load()
    self.assertEqual((p["accent"], p["fg"]), ("#010203", "#040506"))
    self.assertEqual(p["ok"], palette.BUILTIN["green"])

  def test_roles_in_the_file_win_over_derivation(self):
    self.palette("peach=#010203\naccent=#0a0b0c\n")
    self.assertEqual(palette.load()["accent"], "#0a0b0c")

  def test_role_only_file_fills_the_rest_from_the_default(self):
    os.environ["SWD_PALETTE"] = os.path.join(FIX, "latte-roles.env")
    p = palette.load()
    self.assertEqual((p["bg"], p["fg"], p["accent"], p["ok"]),
                     ("#eff1f5", "#4c4f69", "#fe640b", "#40a02b"))
    self.assertEqual(p["error"], palette.BUILTIN["red"])
    self.assertEqual(palette.mode(), "light")

  def test_omarchy_style_file(self):
    os.environ["SWD_PALETTE"] = os.path.join(FIX, "omarchy-colors.toml")
    p = palette.load()
    self.assertEqual((p["bg"], p["fg"], p["error"], p["accent"]),
                     ("#faf4ed", "#575279", "#b4637a", "#d7827e"))
    self.assertEqual(palette.mode(), "light")

  def test_mode_ignores_other_values(self):
    self.palette("mode=sepia\n")
    self.assertEqual(palette.mode(), "dark")


class SelectionTest(FixtureCase):
  def test_env_names_the_file(self):
    self.palette("red=#111111\n")
    self.assertEqual(palette.hex("red"), "#111111")

  def test_config_key_names_the_file(self):
    path = os.path.join(self.tmp, "cfg.env")
    with open(path, "w") as f:
      f.write("red=#222222\n")
    with open(self.conf, "w") as f:
      f.write("palette=%s\n" % path)
    self.assertEqual(palette.hex("red"), "#222222")
    self.assertEqual(palette.palette_path(), path)

  def test_env_wins_over_the_config_key(self):
    other = os.path.join(self.tmp, "cfg.env")
    with open(other, "w") as f:
      f.write("red=#222222\n")
    with open(self.conf, "w") as f:
      f.write("palette=%s\n" % other)
    self.palette("red=#111111\n")
    self.assertEqual(palette.hex("red"), "#111111")

  def test_config_key_expands_the_home_folder(self):
    with open(os.path.join(self.tmp, "h.env"), "w") as f:
      f.write("red=#333333\n")
    with open(self.conf, "w") as f:
      f.write("palette=~/h.env\n")
    with mock.patch.dict(os.environ, {"HOME": self.tmp}):
      self.assertEqual(palette.hex("red"), "#333333")

  def test_config_change_is_picked_up(self):
    self.assertEqual(palette.hex("red"), "#f38ba8")
    path = os.path.join(self.tmp, "late.env")
    with open(path, "w") as f:
      f.write("red=#444444\n")
    config.set("palette", path)
    self.assertEqual(palette.hex("red"), "#444444")

  def replace(self, path, text, keep_mtime=False):
    old = os.stat(path)
    tmp = path + ".new"
    with open(tmp, "w") as f:
      f.write(text)
    if keep_mtime:
      os.utime(tmp, ns=(old.st_atime_ns, old.st_mtime_ns))
    os.replace(tmp, path)

  def test_rewritten_file_is_picked_up(self):
    path = self.palette("red=#111111\n")
    self.assertEqual(palette.hex("red"), "#111111")
    self.replace(path, "red=#222222\n")
    self.assertEqual(palette.hex("red"), "#222222")

  def test_same_size_same_mtime_replacement_is_picked_up(self):
    # a coarse filesystem clock can give the new file the old mtime: the inode tells them apart
    path = self.palette("red=#111111\n")
    self.assertEqual(palette.hex("red"), "#111111")
    self.replace(path, "red=#222222\n", keep_mtime=True)
    self.assertEqual(palette.hex("red"), "#222222")


class HelperTest(FixtureCase):
  def setUp(self):
    super().setUp()
    self.palette("red=#f38ba8\nbar=#1c1c1c\n")

  def test_rgb(self):
    self.assertEqual(palette.rgb("red"), (243, 139, 168))
    self.assertIsNone(palette.rgb("missing"))

  def test_fg_bg_truecolour(self):
    self.assertEqual(palette.fg("red"), "\x1b[38;2;243;139;168m")
    self.assertEqual(palette.bg("bar"), "\x1b[48;2;28;28;28m")

  def test_missing_name_falls_back_to_terminal_default(self):
    self.assertEqual(palette.fg("missing"), "\x1b[39m")
    self.assertEqual(palette.bg("missing"), "\x1b[49m")

  def test_reset(self):
    self.assertEqual(palette.RESET, "\x1b[0m")

  def test_tmux_helpers(self):
    self.assertEqual(palette.tmux_fg("red"), "#[fg=#f38ba8]")
    self.assertEqual(palette.tmux_bg("bar"), "#[bg=#1c1c1c]")
    self.assertEqual(palette.tmux_style(fg_name="red", bg_name="bar"), "#[fg=#f38ba8,bg=#1c1c1c]")
    self.assertEqual(palette.tmux_style(fg_name="red"), "#[fg=#f38ba8]")
    self.assertEqual(palette.tmux_style("red", "bar"), "#[fg=#f38ba8,bg=#1c1c1c]")
    self.assertEqual(palette.tmux_style(bg_name="bar"), "#[bg=#1c1c1c]")

  def test_tmux_missing_name_is_default(self):
    self.assertEqual(palette.tmux_fg("missing"), "#[fg=default]")
    self.assertEqual(palette.tmux_bg("missing"), "#[bg=default]")


class BundledFixtureTest(FixtureCase):
  """The default theme has every name the dashboard draws with."""

  def test_default_theme_has_the_names_swd_uses(self):
    os.environ["SWD_PALETTE"] = MOCHA
    for name in ("bar", "crust", "base", "surface0", "surface1", "surface2",
                 "overlay0", "overlay1", "overlay2", "subtext0", "subtext1", "text",
                 "red", "maroon", "peach", "yellow", "green", "teal", "sky",
                 "sapphire", "blue", "lavender", "mauve", "pink", "flamingo"):
      self.assertRegex(palette.hex(name) or "", r"^#[0-9a-fA-F]{6}$", name)


if __name__ == "__main__":
  unittest.main()
