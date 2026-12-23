"""Where Claude Code has run, from its own two records. The transcripts here are made up."""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from swarmdeck import folders_claude, harness

SECRET = "never read this out"


class FoldersTest(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    p = mock.patch.dict(os.environ, {"HOME": self.tmp})
    p.start()
    self.addCleanup(p.stop)
    os.environ.pop("CLAUDE_CONFIG_DIR", None)
    self.config = os.path.join(self.tmp, ".claude")

  def transcript(self, folder, name, *lines, **kw):
    d = os.path.join(self.config, "projects", folder)
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, name + ".jsonl")
    with open(path, "w") as f:
      f.write("\n".join(l if isinstance(l, str) else json.dumps(l) for l in lines) + "\n")
    at = kw.get("at", 1000)
    os.utime(path, (at, at))

  def projects(self, keys, where=None):
    with open(os.path.join(where or self.tmp, ".claude.json"), "w") as f:
      json.dump({"projects": keys}, f)

  def got(self):
    return sorted(tuple(f) for f in folders_claude.folders())

  def test_nothing_there(self):
    self.assertEqual(self.got(), [])

  def test_the_folder_comes_from_the_newest_transcript_that_names_it(self):
    self.transcript("-w-pear-tree", "old", {"cwd": "/w/pear-tree"}, at=1000)
    self.transcript("-w-pear-tree", "new", {"type": "summary"}, {"cwd": "/w/pear-tree"}, {"cwd": "/w/else"}, at=2000)
    self.transcript("-w-plum", "a", {"cwd": "/w/plum"}, at=1000)
    self.transcript("-w-plum", "b", {"type": "summary"}, at=3000)
    self.assertEqual(self.got(), [("/w/pear-tree", 2000, "new"), ("/w/plum", 3000, "b")])

  def test_only_the_top_level_field_counts(self):
    self.transcript("-w", "a", {"message": {"cwd": "/wrong", "text": '"cwd":"/wrong"'}}, "{not json \"cwd\"",
                    {"cwd": 7}, {"cwd": "relative"}, {"message": SECRET, "cwd": "/w"})
    self.assertEqual(self.got(), [("/w", 1000, "a")])
    self.assertNotIn(SECRET, repr(folders_claude.folders()))

  def test_only_the_head_of_a_file_is_read(self):
    self.transcript("-w", "a", {"text": "x" * folders_claude.HEAD}, {"cwd": "/w"})
    self.assertEqual(self.got(), [])

  def test_other_files_and_folders_are_left_alone(self):
    self.transcript("-w", "a", {"cwd": "/w"})
    os.makedirs(os.path.join(self.config, "projects", "-w", "a", "subagents"))
    os.makedirs(os.path.join(self.config, "projects", "empty"))
    open(os.path.join(self.config, "projects", "stray.jsonl"), "w").close()
    self.assertEqual(self.got(), [("/w", 1000, "a")])

  def test_the_settings_file_names_more(self):
    self.transcript("-w", "a", {"cwd": "/w"})
    self.projects({"/w": {"x": SECRET}, "/v": {}, "odd": {}})
    self.assertEqual(sorted(f.path for f in folders_claude.folders()), ["/v", "/w", "/w"])
    self.assertIn(harness.Folder("/v", None, None), folders_claude.folders())
    self.assertNotIn(SECRET, repr(folders_claude.folders()))

  def test_a_settings_file_it_cannot_use(self):
    for text in ("{", "[]", '{"projects": 3}', "{}"):
      with open(os.path.join(self.tmp, ".claude.json"), "w") as f:
        f.write(text)
      self.assertEqual(self.got(), [], text)

  def test_another_config_folder_has_both(self):
    other = os.path.join(self.tmp, "elsewhere")
    os.makedirs(other)
    self.projects({"/wrong": {}})
    self.projects({"/right": {}}, other)
    self.config = other
    self.transcript("-t", "a", {"cwd": "/t"})
    with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": other}):
      self.assertEqual([f.path for f in folders_claude.folders()], ["/t", "/right"])

  def test_the_adapter_says_so(self):
    self.projects({"/v": {}})
    self.assertEqual(harness.folders(), [harness.Folder("/v", None, None)])


if __name__ == "__main__":
  unittest.main()
