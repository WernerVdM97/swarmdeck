"""Where pi has run, from its session files. The sessions here are made up."""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from swarmdeck import folders_pi, harness, harness_pi

SECRET = "never read this out"


def header(cwd, id, **kw):
  return dict({"type": "session", "version": 3, "id": id, "cwd": cwd}, **kw)


class FoldersTest(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    p = mock.patch.dict(os.environ, {"HOME": self.tmp})
    p.start()
    self.addCleanup(p.stop)
    os.environ.pop("PI_CODING_AGENT_DIR", None)
    os.environ.pop("PI_CODING_AGENT_SESSION_DIR", None)
    self.agent = os.path.join(self.tmp, ".pi", "agent")

  def write(self, d, name, lines, at):
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, name + ".jsonl")
    with open(path, "w") as f:
      f.write("".join((l if isinstance(l, str) else json.dumps(l)) + "\n" for l in lines))
    os.utime(path, (at, at))

  def session(self, folder, name, *lines, **kw):
    self.write(os.path.join(kw.get("agent", self.agent), "sessions", folder), name, lines, kw.get("at", 1000))

  def settings(self, value):
    os.makedirs(self.agent, exist_ok=True)
    with open(os.path.join(self.agent, "settings.json"), "w") as f:
      f.write(value if isinstance(value, str) else json.dumps(value))

  def got(self):
    return sorted(tuple(f) for f in folders_pi.folders())

  def test_nothing_there(self):
    self.assertEqual(self.got(), [])

  def test_a_folder_with_the_id_and_time_of_its_newest_session(self):
    self.session("--w-pear--", "2026-01-01_a", header("/w/pear", "a"), at=1000)
    self.session("--w-pear--", "2026-01-02_b", header("/w/pear", "b"), at=2000)
    self.session("--w-plum--", "2026-01-01_c", header("/w/plum", "c"), at=3000)
    self.assertEqual(self.got(), [("/w/pear", 2000, "b"), ("/w/plum", 3000, "c")])

  def test_a_header_it_cannot_use(self):
    bad = ["", "{not json", '{"type": "session", "id": "x", "cwd": "/cut', "[1]", "7", "[" * 100000,
           header("relative", "x"), header(7, "x"), header("/w/x", 7), header("/w/x", ""),
           header("/w/x", "x", type="message"), {"type": "session", "id": "x"}]
    for i, line in enumerate(bad):
      self.session("--bad%d--" % i, "a", line)
    self.session("--empty--", "a")
    self.assertEqual(self.got(), [])

  def test_an_older_session_names_the_folder_when_the_newest_cannot(self):
    self.session("--w--", "old", header("/w", "old"), at=1000)
    self.session("--w--", "new", "{cut off", at=2000)
    self.assertEqual(self.got(), [("/w", 2000, "old")])

  def test_only_a_few_files_of_a_folder_are_opened(self):
    self.session("--w--", "named", header("/w", "named"), at=1000)
    for i in range(folders_pi.TRIES):
      self.session("--w--", "n%d" % i, "{", at=2000 + i)
    self.assertEqual(self.got(), [])

  def test_only_the_header_line_is_used(self):
    self.session("--w--", "a", {"type": "message", "text": SECRET}, header("/w/no", "a"))
    self.session("--v--", "a", header("/v", "a"), header("/w/no", "b"), {"message": SECRET, "cwd": "/w/no"})
    self.session("--long--", "a", header("/w/no", "a", pad="x" * folders_pi.HEAD))
    self.assertEqual(self.got(), [("/v", 1000, "a")])
    self.assertNotIn(SECRET, repr(folders_pi.folders()))

  def test_other_files_and_folders_are_left_alone(self):
    self.session("--w--", "a", header("/w", "a"))
    self.session(os.path.join("--w--", "a", "deeper"), "b", header("/no", "b"))
    self.session("", "stray", header("/no", "c"))
    with open(os.path.join(self.agent, "sessions", "--w--", "notes.txt"), "w") as f:
      f.write(json.dumps(header("/no", "d")))
    self.assertEqual(self.got(), [("/w", 1000, "a")])

  def test_only_regular_files_are_opened(self):
    self.session("--w--", "a", header("/w", "a"))
    own = os.path.join(self.tmp, "own")
    self.write(own, "a", [header("/v", "a")], 1000)
    self.settings({"sessionDir": own})
    for d in (own, os.path.join(self.agent, "sessions", "--w--")):
      os.mkfifo(os.path.join(d, "x.jsonl"))  # newer than the rest, and opening it waits for a writer
      os.mkdir(os.path.join(d, "y.jsonl"))
    opened, read = [], folders_pi._header

    def header_of(path):
      opened.append(os.path.basename(path))
      return read(path) if os.path.isfile(path) else None
    with mock.patch.object(folders_pi, "_header", header_of):
      self.assertEqual(self.got(), [("/v", 1000, "a"), ("/w", 1000, "a")])
    self.assertEqual(opened, ["a.jsonl"] * 2)

  def test_another_agent_folder(self):
    self.session("--no--", "a", header("/no", "a"))
    other = os.path.join(self.tmp, "elsewhere")
    self.session("--t--", "a", header("/t", "a"), agent=other)
    for value in (other, "~/elsewhere"):
      with mock.patch.dict(os.environ, {"PI_CODING_AGENT_DIR": value}):
        self.assertEqual([f.path for f in folders_pi.folders()], ["/t"], value)

  def test_a_session_folder_of_the_users_own_holds_many_folders(self):
    own = os.path.join(self.tmp, "own")
    self.session("--w--", "a", header("/w", "a"))
    self.write(own, "1", [header("/v", "old")], 1000)
    self.write(own, "2", [header("/v", "new")], 3000)
    self.write(own, "3", [header("/u", "u")], 2000)
    self.write(own, "4", ["{"], 4000)
    want = [("/u", 2000, "u"), ("/v", 3000, "new"), ("/w", 1000, "a")]
    for value in (own, "~/own"):
      self.settings({"sessionDir": value})
      self.assertEqual(self.got(), want, value)
    self.settings({})
    with mock.patch.dict(os.environ, {"PI_CODING_AGENT_SESSION_DIR": own}):
      self.assertEqual(self.got(), want)

  def test_the_variable_comes_before_the_setting(self):
    one, two = os.path.join(self.tmp, "one"), os.path.join(self.tmp, "two")
    self.write(one, "a", [header("/one", "a")], 1000)
    self.write(two, "a", [header("/two", "a")], 1000)
    self.settings({"sessionDir": two})
    with mock.patch.dict(os.environ, {"PI_CODING_AGENT_SESSION_DIR": one}):
      self.assertEqual([f.path for f in folders_pi.folders()], ["/one"])
    with mock.patch.dict(os.environ, {"PI_CODING_AGENT_SESSION_DIR": ""}):
      self.assertEqual([f.path for f in folders_pi.folders()], ["/two"])

  def test_only_the_newest_files_of_an_own_folder_are_opened(self):
    own = os.path.join(self.tmp, "own")
    for i in range(5):
      self.write(own, "s%d" % i, [header("/w/%d" % i, str(i))], 1000 + i)
    self.settings({"sessionDir": own})
    with mock.patch.object(folders_pi, "OPEN", 2):
      self.assertEqual([f.path for f in folders_pi.folders()], ["/w/4", "/w/3"])

  def test_a_setting_it_cannot_use(self):
    self.write(os.path.join(self.tmp, "own"), "a", [header("/no", "a")], 1000)
    self.session("--w--", "a", header("/w", "a"))
    # a relative one is relative to where pi ran, which is not known here
    for value in ("{", "[]", {"sessionDir": 3}, {"sessionDir": "own"}, {"sessionDir": ""},
                  {"sessionDir": "/nowhere/at/all"}):
      self.settings(value)
      self.assertEqual(self.got(), [("/w", 1000, "a")], value)

  def test_the_adapter_says_so_and_nothing_else(self):
    self.session("--w--", "a", header("/w", "a"))
    self.assertIn(harness.Folder("/w", 1000, "a"), harness.folders())
    a = harness.of({"source": "pi"})
    self.assertIsInstance(a, harness_pi.Pi)
    rec = {"id": "a", "source": "pi", "bg": "a", "state": "idle"}
    self.assertEqual((a.sessions(), a.can_stop(rec), a.attach(rec), a.processes(), a.left([rec], {}, None),
                      a.settle([rec], {}, None)), (None, False, False, None, set(), False))
    self.assertFalse(a.stop(rec)[0])


if __name__ == "__main__":
  unittest.main()
