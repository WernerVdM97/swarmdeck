import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

from swarmdeck import prinfo, store

SID = "00000000-0000-4000-8000-0000000000aa"
URL = "https://github.com/o/r/pull/2044"


class RunTest(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdtest-pr")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.gh = os.path.join(self.tmp, "gh")
    self.args = os.path.join(self.tmp, "args")
    p = mock.patch.dict(os.environ, {"SWD_STATE_DIR": os.path.join(self.tmp, "state"),
                                     "SWD_GH": self.gh})
    p.start()
    self.addCleanup(p.stop)

  def fake_gh(self, title, code=0):
    with open(self.gh, "w") as f:
      f.write("#!/bin/sh\nprintf '%%s\\n' \"$@\" > '%s'\nprintf '%%s\\n' '%s'\nexit %d\n"
              % (self.args, title, code))
    os.chmod(self.gh, 0o755)

  def save(self, **kw):
    r = {"id": SID, "state": "running", "ts": 1.0, "pr_title_url": URL, "pr_title_at": 1.0}
    r.update(kw)
    store.save(r)

  def test_keys_from_the_title_land_on_the_record(self):
    self.fake_gh("AB-1933: fix the dispatch note, see also CD-5")
    self.save()
    self.assertEqual(prinfo.run(SID), 0)
    r = store.load(SID)
    self.assertEqual(r["pr_jira"], ["AB-1933", "CD-5"])
    self.assertGreater(r["pr_title_at"], time.time() - 60)
    with open(self.args) as f:
      self.assertEqual(f.read().split("\n")[:7], ["pr", "view", URL, "--json", "title", "--jq", ".title"])

  def test_a_title_without_a_key_clears_old_keys(self):
    self.fake_gh("tidy up")
    self.save(pr_jira=["AB-1"])
    self.assertEqual(prinfo.run(SID), 0)
    self.assertNotIn("pr_jira", store.load(SID))

  def test_gh_failure_keeps_keys_and_retries_sooner(self):
    self.fake_gh("", code=1)
    self.save(pr_jira=["AB-1"])
    self.assertEqual(prinfo.run(SID), 1)
    r = store.load(SID)
    self.assertEqual(r["pr_jira"], ["AB-1"])
    left = prinfo.REFRESH - (time.time() - r["pr_title_at"])
    self.assertLessEqual(left, prinfo.RETRY + 1)
    self.assertTrue(prinfo.due(r, URL, time.time() + prinfo.RETRY + 1))

  def test_a_newer_claim_is_not_overwritten(self):
    self.fake_gh("AB-7 old")
    self.save()
    real = prinfo.title

    def racing(url):
      t = real(url)
      store.update(SID, lambda r: dict(r, pr_title_url=URL + "9"))
      return t
    with mock.patch.object(prinfo, "title", racing):
      prinfo.run(SID)
    self.assertNotIn("pr_jira", store.load(SID))

  def test_no_record_or_no_claim_does_nothing(self):
    self.fake_gh("AB-1")
    self.assertEqual(prinfo.run(SID), 1)
    store.save({"id": SID, "state": "running", "ts": 1.0})
    self.assertEqual(prinfo.run(SID), 1)
    self.assertFalse(os.path.exists(self.args))


class UrlTest(unittest.TestCase):
  def test_url_of(self):
    self.assertEqual(prinfo.url_of({"pr": {"number": 1, "url": URL}}), URL)
    for bad in (None, {}, {"pr": None}, {"pr": {"url": 5}}, {"pr": {"url": "http://x"}},
                {"pr": {"url": URL + "\n"}}, {"pr": {"url": "https://" + "x" * 400}}):
      self.assertIsNone(prinfo.url_of(bad))


class LauncherTest(unittest.TestCase):
  def test_beside_src_first_then_the_path(self):
    self.assertTrue(prinfo._swd().endswith(os.path.join("bin", "swd")))
    with mock.patch("os.path.isfile", return_value=False), \
        mock.patch("shutil.which", return_value="/usr/local/bin/swd"):
      self.assertEqual(prinfo._swd(), "/usr/local/bin/swd")


if __name__ == "__main__":
  unittest.main()
