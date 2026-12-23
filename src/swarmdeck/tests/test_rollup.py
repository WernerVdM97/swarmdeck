import contextlib
import io
import os
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from swarmdeck import cli, emit, integration, rollup, state, store
from swarmdeck.ui import glyphs

BASH = shutil.which("bash")
TMUX_ENV = ("TMUX", "TMUX_PANE", "SWD_TMUX_SOCKET")


def rec(i, st, **kw):
  return dict({"id": i, "state": st, "ts": 1.0}, **kw)


class Base(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest-rollup")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.root = os.path.join(self.tmp, "state")
    p = mock.patch.dict(os.environ, {"SWD_STATE_DIR": self.root})
    p.start()
    self.addCleanup(p.stop)
    for k in TMUX_ENV:
      q = mock.patch.dict(os.environ)
      q.start()
      self.addCleanup(q.stop)
      os.environ.pop(k, None)

  def read(self):
    with open(os.path.join(self.root, "rollup")) as f:
      return f.read()

  def emit(self, *argv):
    with contextlib.redirect_stderr(io.StringIO()):
      return emit.run(list(argv), stdin=None)


class StringsTest(unittest.TestCase):
  def test_the_glyph_tables_equal_the_plain_tier(self):
    self.assertEqual(rollup.GLYPH, glyphs.STATE_GLYPH["plain"])
    for key, glyph in rollup.TAG.items():
      self.assertEqual(glyph, glyphs.glyph(key, "plain"))
      self.assertEqual(glyph + "3", glyphs.tag(key, 3, "plain"))

  def test_nothing_running_is_two_empty_values(self):
    self.assertEqual(rollup.strings([]), ("", ""))
    self.assertEqual(rollup.strings([rec("a", state.GONE)]), ("", ""))

  def test_the_most_urgent_state_and_plain_counts_in_urgency_order(self):
    pane = {"pane": "%1", "window": "@1"}
    recs = [rec("a", "running", **pane), rec("b", "running", **pane), rec("c", "waiting", **pane),
            rec("d", "idle", **pane)]
    top, text = rollup.strings(recs)
    self.assertEqual(top, "waiting")
    g = glyphs.state_glyph
    self.assertEqual(text, "%s1 %s2 %s1" % (g("waiting", "plain"), g("running", "plain"), g("idle", "plain")))

  def test_no_tmux_styles_and_no_nerd_glyphs(self):
    top, text = rollup.strings([rec("a", "error"), rec("b", "done", loop=True)])
    self.assertNotIn("#[", text)
    self.assertTrue(all(ord(c) < 0xE000 for c in text), text)

  def test_loops_and_drifts_are_counted_on_top_level_agents(self):
    top, text = rollup.strings([rec("a", "running", loop=True), rec("b", "running", drift=True),
                                rec("c", "running", loop=True, parent="a")])
    self.assertIn(glyphs.tag("loop", 1, "plain"), text)
    self.assertIn(glyphs.tag("drift", 1, "plain"), text)

  def test_headless_runs_count_with_the_rest(self):
    # outside tmux no record has a pane, so every agent is headless
    top, text = rollup.strings([rec("a", "running", headless=True), rec("b", "waiting")])
    self.assertEqual(top, "waiting")
    self.assertEqual(text, "%s1 %s1" % (glyphs.state_glyph("waiting", "plain"),
                                        glyphs.state_glyph("running", "plain")))
    self.assertEqual(rollup.strings([rec("a", "running", headless=True)]),
                     ("running", glyphs.state_glyph("running", "plain") + "1"))

  def test_invalid_records_are_ignored(self):
    self.assertEqual(rollup.strings([{"id": "x"}, None, "junk", rec("a", "bogus")]), ("", ""))


class WriteTest(Base):
  def test_write_is_two_lines_and_replaces_atomically(self):
    rollup.write([rec("a", "waiting")])
    first = self.read()
    self.assertEqual(first.count("\n"), 2)
    self.assertEqual(first.split("\n")[0], "waiting")
    ino = os.stat(os.path.join(self.root, "rollup")).st_ino
    rollup.write([rec("a", "done")])
    self.assertEqual(self.read().split("\n")[0], "done")
    self.assertEqual([n for n in os.listdir(self.root) if n.endswith(".tmp")], [])
    self.assertNotEqual(os.stat(os.path.join(self.root, "rollup")).st_ino, ino)

  def test_nothing_running_writes_two_empty_lines(self):
    rollup.write([])
    self.assertEqual(self.read(), "\n\n")

  def test_a_failed_write_leaves_no_tmp_and_the_old_file(self):
    rollup.write([rec("a", "waiting")])
    with mock.patch("swarmdeck.rollup.os.replace", side_effect=OSError("full")):
      with self.assertRaises(OSError):
        rollup.write([rec("a", "done")])
    self.assertEqual(self.read().split("\n")[0], "waiting")
    self.assertEqual([n for n in os.listdir(self.root) if n.endswith(".tmp")], [])

  def test_the_file_is_private(self):
    rollup.write([rec("a", "waiting")])
    self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.root, "rollup")).st_mode) & 0o077, 0)


class PublishTest(Base):
  def test_emit_writes_it_outside_tmux(self):
    self.assertEqual(self.emit("--id", "a", "--event", "prompt", "--ts", "1"), 0)
    self.assertEqual(self.read().split("\n")[0], "running")
    self.emit("--id", "b", "--event", "wait", "--ts", "2")
    self.assertEqual(self.read().split("\n")[0], "waiting")
    self.emit("--id", "a", "--event", "end", "--ts", "3")
    self.emit("--id", "b", "--event", "end", "--ts", "4")
    self.assertEqual(self.read(), "\n\n")

  def test_a_tick_writes_it_too(self):
    self.emit("--id", "a", "--event", "prompt", "--ts", "%f" % time.time())
    os.unlink(os.path.join(self.root, "rollup"))
    with contextlib.redirect_stderr(io.StringIO()):
      self.assertEqual(cli.main(["tick"]), 0)
    self.assertTrue(os.path.exists(os.path.join(self.root, "rollup")))

  def test_a_failing_rollup_never_fails_emit(self):
    with mock.patch("swarmdeck.rollup.write", side_effect=OSError("disk")):
      self.assertEqual(self.emit("--id", "a", "--event", "prompt", "--ts", "1"), 0)
    self.assertEqual(store.load("a")["state"], "running")


class SegmentTest(Base):
  """The segment `swd integration nocap` prints, run by bash with a stub `tile`."""

  def run_seg(self, now=None, icons="nerd", env=None):
    seg = os.path.join(self.tmp, "swd.sh")
    with open(seg, "w") as f:
      f.write(integration.nocap_segment())
    script = ('tile() { printf "tile|%s|%s|%s|%s|%s\\n" "$1" "$2" "$3" "$4" "$5"; }\n'
              'NC_NOW=%d; NC_ICONS=%s\n. "%s"\nseg_swd\n' % ("%s", "%s", "%s", "%s", "%s",
                                                             now or int(time.time()), icons, seg))
    e = {"PATH": "/usr/bin:/bin", "HOME": self.tmp, "SWD_STATE_DIR": self.root}
    e.update(env or {})
    p = subprocess.run([BASH, "-c", script], env=e, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True, timeout=30)
    return p.returncode, p.stdout, p.stderr

  def put(self, text, age=0):
    os.makedirs(self.root, exist_ok=True)
    path = os.path.join(self.root, "rollup")
    with open(path, "w") as f:
      f.write(text)
    t = time.time() - age
    os.utime(path, (t, t))

  def test_it_parses_as_bash_and_prints_nothing_when_sourced(self):
    seg = os.path.join(self.tmp, "swd.sh")
    with open(seg, "w") as f:
      f.write(integration.nocap_segment())
    p = subprocess.run([BASH, "-n", seg], stderr=subprocess.PIPE, universal_newlines=True)
    self.assertEqual((p.returncode, p.stderr), (0, ""))
    self.assertNotIn("\t", integration.nocap_segment())

  def test_a_fresh_roll_up_becomes_one_tile_with_the_state_hue_and_glyph(self):
    self.put("waiting\n!1 >2\n")
    rc, out, err = self.run_seg()
    self.assertEqual((rc, err), (0, ""))
    self.assertEqual(out, "tile|30|right|warn|%s|!1 >2\n" % glyphs.glyph("swd", "nerd"))

  def test_plain_icons_use_the_word(self):
    self.put("running\n>1\n")
    self.assertEqual(self.run_seg(icons="plain")[1], "tile|30|right|blue|swd|>1\n")

  def test_every_state_has_the_hue_the_tile_uses(self):
    for st in state.URGENCY:
      self.put("%s\n.1\n" % st)
      hue = self.run_seg()[1].split("|")[3]
      self.assertEqual(hue, glyphs.STATE_COLOUR[st], st)

  def test_headless_only_shows_the_state_word(self):
    self.put("running\n\n")
    self.assertEqual(self.run_seg(icons="plain")[1], "tile|30|right|blue|swd|running\n")

  def test_hidden_when_missing_empty_or_old(self):
    self.assertEqual(self.run_seg()[1], "")
    self.put("")
    self.assertEqual(self.run_seg()[1], "")
    self.put("\n\n")
    self.assertEqual(self.run_seg()[1], "")
    self.put("waiting\n!1\n", age=601)
    self.assertEqual(self.run_seg()[1], "")
    self.put("waiting\n!1\n", age=590)
    self.assertNotEqual(self.run_seg()[1], "")

  def test_the_state_dir_falls_back_to_xdg_and_works_outside_tmux(self):
    other = os.path.join(self.tmp, "xdg", "swarmdeck")
    os.makedirs(other)
    with open(os.path.join(other, "rollup"), "w") as f:
      f.write("done\n✓ 1\n".replace("✓", "v"))
    rc, out, err = self.run_seg(env={"SWD_STATE_DIR": "", "XDG_STATE_HOME": os.path.join(self.tmp, "xdg")})
    self.assertEqual(out.split("|")[3], "ok")

  def test_the_listed_hues_are_names_nocap_knows(self):
    text = integration.nocap_segment()
    import re
    hues = set(re.findall(r"hue=([a-z_]+)", text))
    self.assertLessEqual(hues, {"warn", "error", "ok", "muted", "blue", "purple", "indigo", "fg_faint", "accent",
                                "info"})


if __name__ == "__main__":
  unittest.main()
