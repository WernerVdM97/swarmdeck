import fcntl
import os
import tempfile
import threading
import unittest
from unittest import mock

from swarmdeck import config


class ParseTest(unittest.TestCase):
  def test_key_value_lines(self):
    v = config.parse("a=1\nb = two words \nc=\n")
    self.assertEqual(v, {"a": "1", "b": "two words", "c": ""})

  def test_comments_and_blank_lines(self):
    self.assertEqual(config.parse("# note\n\n  # indented\nk=v\n"), {"k": "v"})

  def test_value_may_contain_equals_and_hash(self):
    self.assertEqual(config.parse("k=a=b#c\n"), {"k": "a=b#c"})

  def test_matching_quotes_stripped(self):
    self.assertEqual(config.parse("a=\"x y\"\nb='z'\nc=\"odd\n"),
                     {"a": "x y", "b": "z", "c": "\"odd"})

  def test_bad_lines_skipped(self):
    v = config.parse("novalue\n=nokey\n1bad=x\nbad key=x\ngood=1\n$(rm -rf x)\n")
    self.assertEqual(v, {"good": "1"})

  def test_last_wins(self):
    self.assertEqual(config.parse("k=1\nk=2\n"), {"k": "2"})

  def test_crlf_and_nul(self):
    self.assertEqual(config.parse("a=1\r\nb=2\x00x\r\n"), {"a": "1", "b": "2\x00x"})

  def test_never_executes(self):
    self.assertEqual(config.parse("k=$(echo hi)\nj=`id`\n"), {"k": "$(echo hi)", "j": "`id`"})

  def test_keys_are_lower_cased(self):
    self.assertEqual(config.parse("ALERT_BELL=0\nAlert_Osc=777\n"),
                     {"alert_bell": "0", "alert_osc": "777"})
    self.assertEqual(config.parse("A=1\na=2\n"), {"a": "2"})
    s = config.Settings(config.parse("ALERT_DONE_MIN=45\n"))
    self.assertEqual(s.get_float("alert_done_min"), 45.0)

  def test_no_inline_comments(self):
    self.assertEqual(config.parse("alert_osc=777 # banner\n"), {"alert_osc": "777 # banner"})

  def test_non_string_input(self):
    self.assertEqual(config.parse(None), {})
    self.assertEqual(config.parse(b"a=1"), {})


class UnknownKeysTest(unittest.TestCase):
  def setUp(self):
    d = tempfile.mkdtemp(prefix="swdtest-unk")
    self.addCleanup(__import__("shutil").rmtree, d, True)
    self.file = os.path.join(d, "c.conf")

  def write(self, text):
    with open(self.file, "w") as f:
      f.write(text)

  def test_unknown_keys_come_with_their_line_numbers(self):
    self.write("# c\nalerts=1\nnope=1\nbad line\nOther = 2\njira_projects=AB\n")
    self.assertEqual(config.unknown_keys(self.file), [(3, "nope"), (5, "other")])

  def test_a_repeated_unknown_key_is_listed_each_time(self):
    self.write("x=1\nx=2\n")
    self.assertEqual(config.unknown_keys(self.file), [(1, "x"), (2, "x")])

  def test_missing_file_has_none(self):
    self.assertEqual(config.unknown_keys(self.file + ".absent"), [])

  def test_every_key_the_code_reads_is_a_default(self):
    self.assertIn("jira_projects", config.DEFAULTS)


class PathTest(unittest.TestCase):
  def test_env_override(self):
    with mock.patch.dict(os.environ, {"SWD_CONFIG": "/x/y.conf"}):
      self.assertEqual(config.path(), "/x/y.conf")

  def test_default_location(self):
    env = {k: v for k, v in os.environ.items() if k not in ("SWD_CONFIG", "XDG_CONFIG_HOME")}
    with mock.patch.dict(os.environ, env, clear=True):
      self.assertEqual(config.path(), os.path.join(
        os.path.expanduser("~"), ".config", "swarmdeck", "swarmdeck.conf"))

  def test_xdg_config_home_moves_the_default(self):
    env = {k: v for k, v in os.environ.items() if k != "SWD_CONFIG"}
    env["XDG_CONFIG_HOME"] = "/x/cfg"
    with mock.patch.dict(os.environ, env, clear=True):
      self.assertEqual(config.path(), "/x/cfg/swarmdeck/swarmdeck.conf")


class LoadTest(unittest.TestCase):
  def setUp(self):
    self.dir = tempfile.TemporaryDirectory()
    self.addCleanup(self.dir.cleanup)
    self.file = os.path.join(self.dir.name, "swd.conf")

  def write(self, text, mode="w"):
    with open(self.file, mode) as f:
      f.write(text)

  def load(self):
    with mock.patch.dict(os.environ, {"SWD_CONFIG": self.file}):
      return config.load()

  def test_missing_file_is_defaults(self):
    s = self.load()
    self.assertEqual(s.raw, {})
    self.assertIs(s.get_bool("alerts"), True)

  def test_reads_file(self):
    self.write("alert_done_min=45\nextra=kept\n")
    s = self.load()
    self.assertEqual(s.get_float("alert_done_min"), 45.0)
    self.assertEqual(s.get_str("extra"), "kept")
    self.assertIn("extra", s.raw)

  def test_unreadable_or_binary_file_never_raises(self):
    self.write(b"\xff\xfe\x00a=1\n", "wb")
    self.assertIsInstance(self.load(), config.Settings)
    os.mkdir(self.file + ".d")
    with mock.patch.dict(os.environ, {"SWD_CONFIG": self.file + ".d"}):
      self.assertEqual(config.load().raw, {})

  def test_utf8_bom_is_ignored(self):
    self.write(b"\xef\xbb\xbfalert_bell=0\nalert_osc=777\n", "wb")
    s = self.load()
    self.assertEqual(s.raw, {"alert_bell": "0", "alert_osc": "777"})
    self.assertIs(s.get_bool("alert_bell"), False)

  def test_explicit_path(self):
    self.write("alert_bell=0\n")
    self.assertIs(config.load(self.file).get_bool("alert_bell"), False)


class GetterTest(unittest.TestCase):
  def test_bool_words(self):
    s = config.Settings({"a": "yes", "b": "Off", "c": "TRUE", "d": "0", "e": "maybe"})
    self.assertIs(s.get_bool("a"), True)
    self.assertIs(s.get_bool("b"), False)
    self.assertIs(s.get_bool("c"), True)
    self.assertIs(s.get_bool("d"), False)
    self.assertIs(s.get_bool("e", True), True)
    self.assertIs(s.get_bool("e", False), False)

  def test_int_and_float(self):
    s = config.Settings({"i": "12", "f": "2.5", "bad": "x", "inf": "inf", "nan": "nan"})
    self.assertEqual(s.get_int("i"), 12)
    self.assertEqual(s.get_int("f", 7), 7)
    self.assertEqual(s.get_float("f"), 2.5)
    self.assertEqual(s.get_float("i"), 12.0)
    self.assertEqual(s.get_float("bad", 9.0), 9.0)
    self.assertEqual(s.get_float("inf", 1.0), 1.0)
    self.assertEqual(s.get_float("nan", 1.0), 1.0)

  def test_str_and_missing(self):
    s = config.Settings({"s": "hi"})
    self.assertEqual(s.get_str("s"), "hi")
    self.assertEqual(s.get_str("nope", "dflt"), "dflt")
    self.assertIsNone(s.get_str("nope"))
    self.assertIsNone(s.get_int("nope"))

  def test_documented_defaults(self):
    s = config.Settings()
    self.assertIs(s.get_bool("alerts"), True)
    self.assertIs(s.get_bool("alert_waiting"), True)
    self.assertIs(s.get_bool("alert_done"), True)
    self.assertEqual(s.get_float("alert_done_min"), 30.0)
    self.assertIs(s.get_bool("alert_error"), True)
    self.assertIs(s.get_bool("alert_quiet"), False)
    self.assertIs(s.get_bool("alert_soft"), True)
    self.assertIs(s.get_bool("alert_banner"), True)
    self.assertIs(s.get_bool("alert_bell"), True)
    self.assertEqual(s.get_str("alert_osc"), "9")

  def test_bad_value_falls_back_to_default(self):
    s = config.Settings({"alert_done_min": "soon", "alert_bell": "perhaps"})
    self.assertEqual(s.get_float("alert_done_min"), 30.0)
    self.assertIs(s.get_bool("alert_bell"), True)

  def test_settings_does_not_alias_input(self):
    src = {"a": "1"}
    s = config.Settings(src)
    src["a"] = "2"
    self.assertEqual(s.get_str("a"), "1")


class SetTest(unittest.TestCase):
  def setUp(self):
    self.dir = tempfile.TemporaryDirectory()
    self.addCleanup(self.dir.cleanup)
    self.file = os.path.join(self.dir.name, "sub", "swd.conf")
    p = mock.patch.dict(os.environ, {"SWD_CONFIG": self.file})
    p.start()
    self.addCleanup(p.stop)

  def read(self, file=None):
    with open(file or self.file, "r", encoding="utf-8") as f:
      return f.read()

  def test_waits_for_another_writer_and_leaves_no_lock_file(self):
    folder = os.path.dirname(self.file)
    os.makedirs(folder)
    held = os.open(folder, os.O_RDONLY)
    fcntl.flock(held, fcntl.LOCK_EX)
    t = threading.Thread(target=config.set, args=("alert_bell", "0"))
    try:
      t.start()
      t.join(0.3)
      self.assertTrue(t.is_alive())
      self.assertFalse(os.path.exists(self.file))
    finally:
      os.close(held)
    t.join(5)
    self.assertFalse(t.is_alive())
    self.assertEqual(self.read(), "alert_bell=0\n")
    self.assertEqual(os.listdir(folder), ["swd.conf"])

  def test_concurrent_writers_keep_every_key(self):
    keys = ["k%d" % n for n in range(24)]
    ts = [threading.Thread(target=config.set, args=(k, "1")) for k in keys]
    for t in ts:
      t.start()
    for t in ts:
      t.join(10)
    self.assertEqual(sorted(config.load().raw), sorted(keys))

  def test_creates_file_and_directory(self):
    config.set("alert_bell", "0")
    self.assertEqual(self.read(), "alert_bell=0\n")
    self.assertEqual(os.stat(self.file).st_mode & 0o777, 0o600)
    self.assertIs(config.load().get_bool("alert_bell"), False)

  def test_bool_values_are_written_as_digits(self):
    config.set("estimator", True)
    config.set("alert_bell", False)
    s = config.load()
    self.assertEqual(s.raw, {"estimator": "1", "alert_bell": "0"})

  def test_replaces_in_place_and_keeps_the_rest(self):
    os.makedirs(os.path.dirname(self.file))
    with open(self.file, "w") as f:
      f.write("# mine\nalert_bell=1\nother = x y\n\nalert_done_min=45\n")
    config.set("alert_bell", "0")
    self.assertEqual(self.read(), "# mine\nalert_bell=0\nother = x y\n\nalert_done_min=45\n")

  def test_appends_when_missing_and_adds_a_newline(self):
    os.makedirs(os.path.dirname(self.file))
    with open(self.file, "w") as f:
      f.write("a=1")
    config.set("b", "2")
    self.assertEqual(self.read(), "a=1\nb=2\n")

  def test_duplicates_collapse_to_the_last_line(self):
    os.makedirs(os.path.dirname(self.file))
    with open(self.file, "w") as f:
      f.write("k=1\nx=y\nK=2\n")
    config.set("k", "3")
    self.assertEqual(config.load().raw, {"k": "3", "x": "y"})
    self.assertEqual(self.read().lower().count("k="), 1)

  def test_keeps_an_existing_mode(self):
    os.makedirs(os.path.dirname(self.file))
    with open(self.file, "w") as f:
      f.write("a=1\n")
    os.chmod(self.file, 0o640)
    config.set("a", "2")
    self.assertEqual(os.stat(self.file).st_mode & 0o777, 0o640)

  def test_writes_through_a_symlink(self):
    os.makedirs(os.path.dirname(self.file))
    real = os.path.join(self.dir.name, "real.conf")
    with open(real, "w") as f:
      f.write("a=1\n")
    os.symlink(real, self.file)
    config.set("a", "2")
    self.assertTrue(os.path.islink(self.file))
    self.assertEqual(self.read(real), "a=2\n")

  def test_no_temp_files_left(self):
    config.set("a", "1")
    config.set("a", "2")
    self.assertEqual(os.listdir(os.path.dirname(self.file)), ["swd.conf"])

  def test_bad_key_or_value_is_refused_and_writes_nothing(self):
    for key, val in (("bad key", "1"), ("1x", "1"), ("", "1"), ("a=b", "1"),
                     ("a", "x\ny"), ("a", "x\ry")):
      with self.assertRaises(ValueError):
        config.set(key, val)
    self.assertFalse(os.path.exists(self.file))

  def test_a_value_that_splits_into_lines_is_refused(self):
    for val in ("9\x0balerts=0", "9\x0calerts=0", "9\x1ealerts=0", "9\x85alerts=0", "9\u2028alerts=0", "9\n"):
      with self.assertRaises(ValueError):
        config.set("a", val)
    self.assertFalse(os.path.exists(self.file))

  def test_an_unreadable_file_is_not_clobbered(self):
    os.makedirs(os.path.dirname(self.file))
    with open(self.file, "w") as f:
      f.write("# precious\nalert_bell=1\n")
    os.chmod(self.file, 0)
    self.addCleanup(os.chmod, self.file, 0o600)
    if os.access(self.file, os.R_OK):
      self.skipTest("permissions are not enforced (root)")
    with self.assertRaises(OSError):
      config.set("a", "2")
    os.chmod(self.file, 0o600)
    self.assertEqual(self.read(), "# precious\nalert_bell=1\n")
    self.assertEqual(os.listdir(os.path.dirname(self.file)), ["swd.conf"])

  def test_a_file_that_cannot_be_read_as_a_file_raises(self):
    os.makedirs(self.file)  # a directory where the file should be
    with self.assertRaises(OSError):
      config.set("a", "2")
    self.assertTrue(os.path.isdir(self.file))

  def test_the_temp_file_is_synced_before_the_rename(self):
    order = []
    real_sync, real_replace = os.fsync, os.replace
    with mock.patch("os.fsync", lambda fd: order.append("fsync") or real_sync(fd)), \
         mock.patch("os.replace", lambda a, b: order.append("replace") or real_replace(a, b)):
      config.set("a", "1")
    self.assertEqual(order, ["fsync", "replace"])

  def test_key_is_lower_cased(self):
    config.set("Alert_Bell", "0")
    self.assertEqual(self.read(), "alert_bell=0\n")

  def test_failed_write_leaves_the_old_file(self):
    os.makedirs(os.path.dirname(self.file))
    with open(self.file, "w") as f:
      f.write("a=1\n")
    with mock.patch("os.replace", side_effect=OSError("disk")):
      with self.assertRaises(OSError):
        config.set("a", "2")
    self.assertEqual(self.read(), "a=1\n")
    self.assertEqual(os.listdir(os.path.dirname(self.file)), ["swd.conf"])


if __name__ == "__main__":
  unittest.main()


class EstimatorDefaultsTest(unittest.TestCase):
  def test_defaults(self):
    d = config.DEFAULTS
    self.assertEqual(d["estimator"], "0")
    self.assertEqual(d["estimator_cap"], "0.05")
    self.assertEqual(d["estimator_model"], "haiku")
    self.assertEqual(d["estimator_model_pi"], "openrouter/deepseek/deepseek-v4.1-flash")
    self.assertEqual(d["estimator_ticks"], "5")
    self.assertEqual(d["estimator_minutes"], "2")
    s = config.Settings()
    self.assertFalse(s.get_bool("estimator"))
    self.assertEqual(s.get_float("estimator_cap"), 0.05)
    self.assertEqual(s.get_int("estimator_ticks"), 5)
    self.assertEqual(s.get_str("estimator_model"), "haiku")

  def test_values_from_a_file(self):
    s = config.Settings(config.parse("estimator=1\nestimator_cap=0.2\nestimator_cap_x=1\n"))
    self.assertTrue(s.get_bool("estimator"))
    self.assertEqual(s.get_float("estimator_cap"), 0.2)

