import io
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

import swarmdeck
from swarmdeck import cli

from .test_isolation import ROOT


class VersionTest(unittest.TestCase):
  def test_the_version_is_a_dotted_number(self):
    self.assertRegex(swarmdeck.__version__, r"^\d+\.\d+\.\d+")

  def test_cli_main_prints_it_and_exits_zero(self):
    for flag in ("--version", "-V"):
      out = io.StringIO()
      with mock.patch("sys.stdout", out):
        self.assertEqual(cli.main([flag]), 0)
      self.assertEqual(out.getvalue(), "swarmdeck %s\n" % swarmdeck.__version__)

  def test_both_commands_agree(self):
    expect = "swarmdeck %s\n" % swarmdeck.__version__
    got = subprocess.run([os.path.join(ROOT, "bin", "swd"), "--version"], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
    self.assertEqual((got.returncode, got.stdout), (0, expect))
    # the `swarmdeck` console script is the same entry point
    code = ("import sys; sys.path.insert(0, %r); from swarmdeck.cli import main; "
            "sys.exit(main())" % os.path.join(ROOT, "src"))
    got = subprocess.run([sys.executable, "-c", code, "--version"], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
    self.assertEqual((got.returncode, got.stdout), (0, expect))

  def test_pyproject_reads_the_one_version_dynamically(self):
    with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as f:
      text = f.read()
    self.assertNotRegex(text, r'(?m)^version\s*=\s*"')
    self.assertIn('dynamic = ["version"]', text)
    self.assertIn('version = { attr = "swarmdeck.__version__" }', text)

  def test_the_plugin_and_marketplace_versions_match(self):
    for parts in (("integrations", "claude", ".claude-plugin", "plugin.json"),
                  (".claude-plugin", "marketplace.json")):
      with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        data = json.load(f)
      version = data["version"] if "version" in data else data["plugins"][0]["version"]
      self.assertEqual(version, swarmdeck.__version__, parts)


if __name__ == "__main__":
  unittest.main()
