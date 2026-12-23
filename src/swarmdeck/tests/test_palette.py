import os
import re
import shutil
import tempfile
import unittest
from unittest import mock

from swarmdeck import config, palette, render_tmux, stats
from swarmdeck.ui import cells, glyphs, layout

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "palette")
MOCHA = os.path.join(FIX, "catppuccin-mocha.env")
HUEMAX_MOCHA = os.path.join(FIX, "huemax-catppuccin-mocha.env")
NAMES = set(palette.HUES + palette.ROLES)


class FixtureCase(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.conf = os.path.join(self.tmp, "swarmdeck.conf")
    self.state = os.path.join(self.tmp, "state")
    p = mock.patch.dict(os.environ, {"SWD_CONFIG": self.conf, "XDG_STATE_HOME": self.state})
    p.start()
    self.addCleanup(p.stop)
    os.environ.pop("SWD_PALETTE", None)

  def palette(self, text, name="p.env"):
    path = os.path.join(self.tmp, name)
    with open(path, "w") as f:
      f.write(text)
    os.environ["SWD_PALETTE"] = path
    return path

  def huemax(self, text, state=None, theme="nord"):
    """A huemax state folder with `theme` current, as `huemax set` leaves it."""
    root = os.path.join(state or self.state, "huemax")
    folder = os.path.join(root, "themes", theme)
    os.makedirs(folder)
    with open(os.path.join(folder, "palette.env"), "w") as f:
      f.write(text)
    os.symlink(os.path.join("themes", theme), os.path.join(root, "current"))
    return os.path.join(root, "current", "palette.env")

  def own(self, text, theme="paper"):
    """The same for swarmdeck alone, as `huemax set THEME --app swarmdeck` leaves it."""
    folder = os.path.join(self.state, "huemax", "themes", theme)
    apps = os.path.join(self.state, "huemax", "apps")
    os.makedirs(folder)
    os.makedirs(apps, exist_ok=True)
    with open(os.path.join(folder, "palette.env"), "w") as f:
      f.write(text)
    link = os.path.join(apps, "swarmdeck")
    os.symlink(os.path.join("..", "themes", theme), link + ".new")
    os.replace(link + ".new", link)
    return os.path.join(link, "palette.env")


class ParseTest(FixtureCase):
  def names(self, text):
    self.palette(text)
    return palette.load()

  def test_name_equals_hex(self):
    p = self.names("red=#111111\nbg_sunk=#222222\n")
    self.assertEqual((p["red"], p["bg_sunk"]), ("#111111", "#222222"))

  def test_spaced_and_quoted_lines_are_accepted(self):
    p = self.names('red = "#111111"\nblue= \'#222222\'\ngreen   =   #333333\n')
    self.assertEqual((p["red"], p["blue"], p["green"]), ("#111111", "#222222", "#333333"))

  def test_comments_sections_and_junk_skipped(self):
    p = self.names("# a theme\n[colors]\nred=#111111\nnot a pair\n\n  # indented\n")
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
    p = self.names("Red=#111111\nfg-dim=#222222\nfg_dim=#333333\n")
    self.assertEqual(p["red"], palette.BUILTIN["red"])
    self.assertNotIn("fg-dim", p)
    self.assertEqual(p["fg_dim"], "#333333")

  def test_unknown_names_are_ignored(self):
    p = self.names("twin=#111111\nnord8=#222222\nred=#333333\n")
    self.assertEqual(set(p), NAMES)
    self.assertEqual(p["red"], "#333333")

  def test_uppercase_hex_accepted(self):
    self.assertEqual(self.names("red=#F38BA8\n")["red"], "#F38BA8")

  def test_last_line_without_newline(self):
    self.assertEqual(self.names("red=#111111\nbg=#222222")["bg"], "#222222")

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
  def test_the_built_in_names_are_the_16_hues_and_17_roles(self):
    self.assertEqual((len(palette.HUES), len(palette.ROLES)), (16, 17))
    self.assertEqual(list(palette.BUILTIN), list(palette.HUES + palette.ROLES))
    self.assertEqual(set(palette.load()), NAMES)

  def test_the_built_in_palette_is_huemax_catppuccin_mocha(self):
    os.environ["SWD_PALETTE"] = HUEMAX_MOCHA
    self.assertEqual(palette.load(), palette.BUILTIN)
    self.assertEqual(palette.mode(), "dark")

  def test_no_palette_is_catppuccin_mocha(self):
    p = palette.load()
    self.assertEqual((p["red"], p["bg"], p["accent"]), ("#f38ba8", "#1e1e2e", "#fab387"))
    self.assertEqual(palette.mode(), "dark")
    self.assertIsNone(palette.palette_path())

  def test_missing_file_is_the_built_in_palette(self):
    os.environ["SWD_PALETTE"] = os.path.join(self.tmp, "nope.env")
    self.assertEqual(palette.load(), palette.BUILTIN)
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
    self.assertEqual(palette.load(), palette.BUILTIN)


class NamesTest(FixtureCase):
  def test_a_file_with_every_name(self):
    os.environ["SWD_PALETTE"] = MOCHA
    self.assertEqual(palette.load(), dict(palette.BUILTIN, bg_sunk="#1c1c1c"))

  def test_a_role_the_file_leaves_out_follows_its_hue(self):
    self.palette("orange=#010101\ngreen=#020202\nyellow=#030303\nred=#040404\ncyan=#050505\n"
                 "fg_mute=#060606\nbg_sunk=#070707\n")
    p = palette.load()
    self.assertEqual([p[n] for n in ("accent", "ok", "warn", "error", "info", "muted", "on_accent")],
                     ["#0%d0%d0%d" % (i, i, i) for i in range(1, 8)])

  def test_a_role_in_the_file_wins_over_its_hue(self):
    self.palette("orange=#010203\naccent=#0a0b0c\n")
    p = palette.load()
    self.assertEqual((p["accent"], p["orange"]), ("#0a0b0c", "#010203"))
    self.assertEqual((p["ok"], p["info"]), (palette.BUILTIN["ok"], palette.BUILTIN["info"]))

  def test_sky_is_our_sky(self):
    self.palette("sky=#010203\nred=#040506\n")
    p = palette.load()
    self.assertEqual((p["sky"], p["cyan"]), ("#010203", palette.BUILTIN["cyan"]))

  def test_role_only_file_fills_the_rest_from_the_default(self):
    os.environ["SWD_PALETTE"] = os.path.join(FIX, "latte-roles.env")
    p = palette.load()
    self.assertEqual((p["bg"], p["fg"], p["accent"], p["ok"]),
                     ("#eff1f5", "#4c4f69", "#fe640b", "#40a02b"))
    self.assertEqual(p["error"], palette.BUILTIN["error"])
    self.assertEqual(palette.mode(), "light")

  def test_colors_toml_style_file(self):
    os.environ["SWD_PALETTE"] = os.path.join(FIX, "quoted-colors.toml")
    p = palette.load()
    self.assertEqual((p["bg"], p["fg"], p["error"], p["accent"]),
                     ("#faf4ed", "#575279", "#b4637a", "#d7827e"))
    self.assertEqual(palette.mode(), "light")

  def test_mode_ignores_other_values(self):
    self.palette("mode=sepia\n")
    self.assertEqual(palette.mode(), "dark")


class CatppuccinTest(FixtureCase):
  """A palette in Catppuccin's names is huemax's to read."""

  def test_it_is_left_alone(self):
    self.palette("mode=light\nbase=#eff1f5\ntext=#4c4f69\nred=#d20f39\nsky=#04a5e5\nmauve=#8839ef\naccent=#1e66f5\n")
    self.assertTrue(palette.is_catppuccin())
    self.assertEqual((palette.load(), palette.mode(), palette.unknown()), (palette.BUILTIN, "dark", []))

  def test_one_catppuccin_name_does_not_make_it_one(self):
    for name in ("text", "base", "mauve", "peach", "crust"):
      self.palette("mode=light\nbg=#000000\nred=#010101\n%s=#030303\n" % name, name)
      self.assertFalse(palette.is_catppuccin(), name)
      self.assertEqual(palette.load(), dict(palette.BUILTIN, bg="#000000", red="#010101", error="#010101"), name)
      self.assertEqual((palette.mode(), palette.unknown()), ("light", [name]))

  def test_accents_without_base_and_text_are_read_for_the_names_we_share(self):
    self.palette("red=#010101\nsky=#020202\nmauve=#030303\npeach=#040404\n")
    self.assertEqual(palette.load(), dict(palette.BUILTIN, red="#010101", error="#010101", sky="#020202"))
    self.assertEqual(palette.unknown(), ["mauve", "peach"])

  def test_our_bg_and_fg_make_it_our_file(self):
    self.palette("bg=#000000\nfg=#ffffff\nbase=#010203\ntext=#010203\nsky=#070809\n")
    self.assertFalse(palette.is_catppuccin())
    self.assertEqual((palette.hex("bg"), palette.hex("sky")), ("#000000", "#070809"))

  def test_no_file_is_not_one(self):
    self.assertFalse(palette.is_catppuccin())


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


class HuemaxTest(FixtureCase):
  """With no palette set, the current huemax theme, as tmux-onebar and nocap read it."""

  def test_the_current_huemax_theme_is_the_default(self):
    path = self.huemax("mode=dark\nred=#bf616a\naccent=#88c0d0\n")
    self.assertEqual(palette.palette_path(), path)
    self.assertEqual((palette.hex("red"), palette.hex("accent")), ("#bf616a", "#88c0d0"))

  def test_a_theme_switch_is_picked_up(self):
    root = os.path.dirname(os.path.dirname(self.huemax("red=#bf616a\n")))
    self.assertEqual(palette.hex("red"), "#bf616a")
    other = os.path.join(root, "themes", "gruvbox-dark")
    os.makedirs(other)
    with open(os.path.join(other, "palette.env"), "w") as f:
      f.write("red=#fb4934\n")
    tmp = os.path.join(root, "current.new")
    os.symlink(os.path.join("themes", "gruvbox-dark"), tmp)
    os.replace(tmp, os.path.join(root, "current"))
    self.assertEqual(palette.hex("red"), "#fb4934")

  def test_a_relative_xdg_state_home_is_ignored(self):
    home = os.path.join(self.tmp, "home")
    self.huemax("red=#bf616a\n", state=os.path.join(home, ".local", "state"))
    with mock.patch.dict(os.environ, {"HOME": home, "XDG_STATE_HOME": "rel/state"}):
      self.assertEqual(palette.hex("red"), "#bf616a")

  def test_env_and_config_key_win_over_huemax(self):
    self.huemax("red=#bf616a\n")
    path = os.path.join(self.tmp, "cfg.env")
    with open(path, "w") as f:
      f.write("red=#222222\n")
    with open(self.conf, "w") as f:
      f.write("palette=%s\n" % path)
    self.assertEqual(palette.hex("red"), "#222222")
    self.palette("red=#111111\n")
    self.assertEqual(palette.hex("red"), "#111111")

  def test_a_set_but_missing_file_is_the_built_in_palette_not_huemax(self):
    self.huemax("red=#bf616a\n")
    os.environ["SWD_PALETTE"] = os.path.join(self.tmp, "nope.env")
    self.assertIsNone(palette.palette_path())
    self.assertEqual(palette.hex("red"), palette.BUILTIN["red"])


class OwnThemeTest(FixtureCase):
  """huemax can give swarmdeck a theme of its own. The dashboard takes it; what lands on another
  background (the tmux bar, a shell) stays with the current theme."""

  def setUp(self):
    super().setUp()
    self.current = self.huemax("mode=dark\nred=#bf616a\nbg=#2e3440\nfg=#d8dee9\n")

  def test_the_dashboard_takes_it(self):
    path = self.own("mode=light\nred=#d20f39\n")
    self.assertEqual((palette.palette_path(), palette.hex("red"), palette.mode()), (path, "#d20f39", "light"))
    self.assertEqual((palette.load()["red"], palette.rgb("red")), ("#d20f39", (210, 15, 57)))

  def test_tabs_tile_and_shell_output_do_not(self):
    self.own("red=#d20f39\n")
    self.assertEqual((palette.tmux_fg("red"), palette.tmux_bg("red")), ("#[fg=#bf616a]", "#[bg=#bf616a]"))
    self.assertEqual(palette.tmux_style("red", "red"), "#[fg=#bf616a,bg=#bf616a]")
    self.assertEqual((palette.fg("red"), palette.bg("red")), ("\x1b[38;2;191;97;106m", "\x1b[48;2;191;97;106m"))

  def test_env_and_config_key_win_over_it_everywhere(self):
    self.own("red=#d20f39\n")
    path = os.path.join(self.tmp, "cfg.env")
    with open(path, "w") as f:
      f.write("red=#222222\n")
    with open(self.conf, "w") as f:
      f.write("palette=%s\n" % path)
    self.assertEqual((palette.hex("red"), palette.tmux_fg("red")), ("#222222", "#[fg=#222222]"))
    self.assertIsNone(palette.unset("bg"))
    self.palette("red=#111111\n")
    self.assertEqual((palette.hex("red"), palette.tmux_fg("red")), ("#111111", "#[fg=#111111]"))

  def test_a_change_is_picked_up_and_so_is_its_end(self):
    self.assertEqual(palette.hex("red"), "#bf616a")
    link = os.path.dirname(self.own("red=#d20f39\n"))
    self.assertEqual(palette.hex("red"), "#d20f39")
    self.own("red=#fb4934\n", theme="gruvbox-dark")
    self.assertEqual(palette.hex("red"), "#fb4934")
    os.remove(link)
    self.assertEqual(palette.hex("red"), "#bf616a")

  def test_a_link_to_a_theme_that_is_gone_means_the_current_one(self):
    shutil.rmtree(os.path.realpath(os.path.dirname(self.own("red=#d20f39\n"))))
    self.assertEqual((palette.palette_path(), palette.hex("red")), (self.current, "#bf616a"))

  def test_without_a_current_theme_the_rest_is_built_in(self):
    os.remove(os.path.dirname(self.current))
    self.own("red=#d20f39\n")
    self.assertEqual((palette.hex("red"), palette.tmux_fg("red")), ("#d20f39", "#[fg=#f38ba8]"))

  def test_only_with_its_own_theme_the_dashboard_paints_its_ground(self):
    # Text for a light theme on a dark terminal cannot be read
    grid = cells.Grid(2, 1)
    grid.put(0, 0, "a")
    self.assertNotIn("8;2;", cells.to_ansi(grid))
    self.own("bg=#eff1f5\nfg=#4c4f69\n")
    out = cells.to_ansi(grid)
    self.assertIn("38;2;76;79;105;48;2;239;241;245ma", out)
    self.assertNotIn("49m", out)

  def test_both_palettes_stay_cached(self):
    self.own("red=#d20f39\n")
    both = lambda: (palette.hex("red"), palette.tmux_fg("red"))
    want = both()
    with mock.patch.object(palette, "_parse", side_effect=AssertionError("read again")):
      self.assertEqual(both(), want)

  def test_the_look_changes_with_the_colours_and_with_the_ground(self):
    before = palette.look()
    self.assertEqual(palette.look(), before)
    with open(self.current) as f:
      same = f.read()
    self.own(same)
    self.assertNotEqual(palette.look(), before)


class HelperTest(FixtureCase):
  def setUp(self):
    super().setUp()
    self.palette("red=#f38ba8\nbg_sunk=#1c1c1c\n")

  def test_rgb(self):
    self.assertEqual(palette.rgb("red"), (243, 139, 168))
    self.assertIsNone(palette.rgb("missing"))

  def test_fg_bg_truecolour(self):
    self.assertEqual(palette.fg("red"), "\x1b[38;2;243;139;168m")
    self.assertEqual(palette.bg("bg_sunk"), "\x1b[48;2;28;28;28m")

  def test_missing_name_falls_back_to_terminal_default(self):
    self.assertEqual(palette.fg("missing"), "\x1b[39m")
    self.assertEqual(palette.bg("missing"), "\x1b[49m")

  def test_reset(self):
    self.assertEqual(palette.RESET, "\x1b[0m")

  def test_tmux_helpers(self):
    self.assertEqual(palette.tmux_fg("red"), "#[fg=#f38ba8]")
    self.assertEqual(palette.tmux_bg("bg_sunk"), "#[bg=#1c1c1c]")
    self.assertEqual(palette.tmux_style(fg_name="red", bg_name="bg_sunk"), "#[fg=#f38ba8,bg=#1c1c1c]")
    self.assertEqual(palette.tmux_style(fg_name="red"), "#[fg=#f38ba8]")
    self.assertEqual(palette.tmux_style("red", "bg_sunk"), "#[fg=#f38ba8,bg=#1c1c1c]")
    self.assertEqual(palette.tmux_style(bg_name="bg_sunk"), "#[bg=#1c1c1c]")

  def test_tmux_missing_name_is_default(self):
    self.assertEqual(palette.tmux_fg("missing"), "#[fg=default]")
    self.assertEqual(palette.tmux_bg("missing"), "#[bg=default]")


class VocabularyTest(unittest.TestCase):
  """swd draws with hue and role names only (spec 2.3)."""

  def test_every_colour_constant_is_a_hue_or_role(self):
    used = set(glyphs.STATE_COLOUR.values()) | set(render_tmux.SESSION_COLOURS)
    used |= set(layout.EFFORT.values())
    used |= {layout.ON_FILL, layout.GROUND, layout.GREY, layout.STRIP_BG, layout.BORDER}
    used |= {stats.MUTED, stats.VALUE, stats.SPARK, stats.BAD}
    used |= {cells.ramp(p, kind) for p in range(0, 101) for kind in ("lim", "ctx")}
    self.assertLessEqual(used, NAMES)

  def test_no_catppuccin_name_in_the_source(self):
    # "text" is also a JSON key in the hook and alert code, so it is left out
    names = ("rosewater flamingo mauve maroon peach sapphire lavender subtext1 subtext0 overlay2 overlay1 "
             "overlay0 surface2 surface1 surface0 base mantle crust bar").split()
    rx = re.compile(r"[\"'](%s)[\"']" % "|".join(names))
    root = os.path.dirname(palette.__file__)
    hits = []
    for folder, dirs, files in os.walk(root):
      dirs[:] = [d for d in dirs if d not in ("tests", "__pycache__")]
      for name in files:
        path = os.path.join(folder, name)
        if not name.endswith(".py") or path == palette.__file__:
          continue
        with open(path, encoding="utf-8") as f:
          for n, line in enumerate(f, 1):
            if rx.search(line):
              hits.append("%s:%d" % (os.path.relpath(path, root), n))
    self.assertEqual(hits, [])


if __name__ == "__main__":
  unittest.main()
