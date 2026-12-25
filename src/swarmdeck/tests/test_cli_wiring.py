"""CLI wiring: dash, statusline, stats, config and doctor."""
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

VAULT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
SWD = os.path.join(VAULT, "bin", "swd")
sys.path.insert(0, os.path.join(VAULT, "src"))

from swarmdeck import cli, config, hook_claude, ledger  # noqa: E402

FIXTURES = os.path.join(VAULT, "src", "swarmdeck", "tests", "fixtures", "claude")
TMUX_ENV = ("TMUX", "TMUX_PANE", "SWD_TMUX_SOCKET")


class Base(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="swdwire")
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.root = os.path.join(self.tmp, "state")
    self.conf = os.path.join(self.tmp, "cfg", "swd.conf")
    p = mock.patch.dict(os.environ, {"SWD_STATE_DIR": self.root, "SWD_CONFIG": self.conf,
                                     "HOME": os.path.join(self.tmp, "home")})
    p.start()
    self.addCleanup(p.stop)
    for k in TMUX_ENV + ("NO_COLOR",):
      os.environ.pop(k, None)
    os.makedirs(os.environ["HOME"])

  def main(self, *argv, stdin=None):
    """(exit code, stdout, stderr) of cli.main run in this process."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
      if stdin is not None:
        with mock.patch.object(sys, "stdin", io.StringIO(stdin)):
          code = cli.main(list(argv))
      else:
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()

  def swd(self, *args, stdin=""):
    env = {k: v for k, v in os.environ.items() if k not in TMUX_ENV}
    p = subprocess.run([SWD] + list(args), input=stdin, env=env, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
    return p.returncode, p.stdout, p.stderr

  def conf_text(self):
    with open(self.conf) as f:
      return f.read()


class UsageTest(Base):
  def test_usage_names_every_subcommand_on_one_line(self):
    self.assertEqual(len(cli.USAGE.splitlines()), 1)
    for word in ("dash", "faces", "statusline", "stats", "config", "doctor", "estimate", "setup claude"):
      self.assertIn(word, cli.USAGE)

  def test_each_new_subcommand_has_help(self):
    for sub in ("dash", "faces", "statusline", "stats", "config", "doctor", "setup"):
      for flag in ("-h", "--help"):
        code, out, err = self.main(sub, flag)
        self.assertEqual((code, err), (0, ""), sub)
        self.assertTrue(out.startswith("usage: swd %s" % sub), (sub, out[:40]))


class FacesTest(Base):
  def test_faces_hands_its_arguments_to_the_picker(self):
    from swarmdeck.ui import picker
    with mock.patch.object(picker, "main", return_value=7) as m:
      self.assertEqual(self.main("faces", "--tier", "plain")[0], 7)
    m.assert_called_once_with(["--tier", "plain"])


class DashTest(Base):
  def test_dash_hands_its_arguments_to_the_app(self):
    from swarmdeck.ui import app
    with mock.patch.object(app, "main", return_value=7) as m:
      self.assertEqual(self.main("dash", "--popup", "--client-width", "120")[0], 7)
    m.assert_called_once_with(["--popup", "--client-width", "120"])

  def test_bare_swd_on_a_terminal_opens_the_dashboard(self):
    from swarmdeck.ui import app
    with mock.patch.object(cli, "_on_tty", return_value=True), \
        mock.patch.object(app, "main", return_value=0) as m:
      self.assertEqual(self.main()[0], 0)
    m.assert_called_once_with([])

  def test_bare_swd_off_a_terminal_is_the_usage_error(self):
    with mock.patch.object(cli, "_on_tty", return_value=False):
      code, out, err = self.main()
    self.assertEqual((code, out), (2, ""))
    self.assertIn("usage: swd", err)

  def test_dash_without_a_terminal_says_so(self):
    code, out, err = self.swd("dash", "--popup")
    self.assertEqual((code, out), (2, ""))
    self.assertIn("needs a terminal", err)
    self.assertNotIn("Traceback", err)

  def test_dash_failure_is_one_line(self):
    from swarmdeck.ui import app
    with mock.patch.object(app, "main", side_effect=OSError("no tty\nmore")):
      code, out, err = self.main("dash")
    self.assertEqual((code, err.splitlines()), (1, ["swd dash: no tty"]))


class StatuslineTest(Base):
  def payload(self, name="statusline_full"):
    with open(os.path.join(FIXTURES, name + ".json")) as f:
      return f.read()

  def test_feeds_the_facts_file_silently(self):
    code, out, err = self.swd("statusline", stdin=self.payload())
    self.assertEqual((code, out, err), (0, "", ""))
    self.assertTrue(os.path.exists(os.path.join(self.root, "facts.json")))

  def test_garbage_and_empty_input_exit_zero_silently(self):
    for data in ("{{{", "", "[]", "\x00"):
      self.assertEqual(self.swd("statusline", stdin=data), (0, "", ""), repr(data))

  def test_does_not_create_agents(self):
    self.swd("statusline", stdin=self.payload())
    self.assertFalse(os.path.exists(os.path.join(self.root, "agents")))

  def test_a_broken_module_still_exits_zero(self):
    with mock.patch("swarmdeck.statusfeed.run", side_effect=RuntimeError("x")):
      self.assertEqual(self.main("statusline", stdin="{}"), (0, "", ""))

  def test_does_not_import_the_ui_or_the_hook_paths_extras(self):
    code = ("import sys\nsys.path.insert(0, %r)\nfrom swarmdeck import cli\n"
            "cli.main(['statusline'])\n"
            "print(sorted(m for m in sys.modules if m in ('swarmdeck.ui', 'swarmdeck.stats', 'swarmdeck.estimator')))"
            % os.path.join(VAULT, "src"))
    p = subprocess.run([sys.executable, "-S", "-c", code], input="{}", stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, timeout=30,
                       env=dict(os.environ))
    self.assertEqual((p.returncode, p.stdout.strip()), (0, "[]"), p.stderr)


class StatsTest(Base):
  def test_no_usage_says_so(self):
    code, out, err = self.main("stats", "--no-colour")
    self.assertEqual((code, err), (0, ""))
    self.assertEqual(out.count("\n"), len(out.splitlines()))
    self.assertNotIn("\x1b", out)

  def test_renders_ledger_spend_without_escapes_when_piped(self):
    ledger.note_session("s1", source="claude", model="claude-sonnet-4-5", usd=1.25,
                        tokens_in=1000, tokens_out=500)
    ledger.note_turn("s1")
    code, out, err = self.main("stats", "--width", "100", "--tier", "plain")
    self.assertEqual((code, err), (0, ""))
    self.assertIn("1.25", out)
    self.assertNotIn("\x1b", out)

  def test_no_color_spelling_is_accepted_too(self):
    self.assertEqual(self.main("stats", "--no-color")[0], 0)

  def test_days_tier_and_width_reach_the_modules(self):
    with mock.patch.object(ledger, "summary", return_value={}) as summ, \
        mock.patch("swarmdeck.stats.render", return_value=["x"]) as render:
      self.assertEqual(self.main("stats", "--days", "7", "--tier", "nerd", "--width", "90")[0], 0)
    self.assertEqual(summ.call_args[0][0] if summ.call_args[0] else summ.call_args[1]["days"], 7)
    self.assertEqual(render.call_args[0][1:3], (90, "nerd"))

  def test_the_estimator_cap_comes_from_the_settings(self):
    config.set("estimator_cap", "0.5")
    with mock.patch.object(ledger, "summary", return_value={}) as summ, \
        mock.patch("swarmdeck.stats.render", return_value=[]):
      self.main("stats")
    self.assertEqual(summ.call_args[1]["cap"], 0.5)

  def test_width_defaults_to_the_terminal_and_picks_the_tier(self):
    size = os.terminal_size((50, 24))
    with mock.patch("shutil.get_terminal_size", return_value=size), \
        mock.patch("swarmdeck.stats.render", return_value=[]) as render:
      self.main("stats")
    self.assertEqual(render.call_args[0][1:3], (50, "plain"))

  def test_bad_arguments_are_usage_errors(self):
    for args in (["--days", "0"], ["--days", "32"], ["--days", "x"], ["--days"],
                 ["--tier", "bogus"], ["--width", "0"], ["--width", "x"], ["extra"], ["--nope"]):
      code, out, err = self.main("stats", *args)
      self.assertEqual((code, out), (2, ""), args)
      self.assertIn("swd stats:", err)
      self.assertNotIn("Traceback", err)


class ConfigTest(Base):
  def test_get_returns_the_default_without_a_file(self):
    self.assertEqual(self.main("config", "get", "alert_bell"), (0, "1\n", ""))
    self.assertFalse(os.path.exists(self.conf))

  def test_set_then_get(self):
    self.assertEqual(self.main("config", "set", "alert_done_min", "45"),
                     (0, "alert_done_min=45\n", ""))
    self.assertEqual(self.main("config", "get", "alert_done_min")[1], "45\n")
    self.assertIn("alert_done_min=45", self.conf_text().splitlines())

  def test_booleans_are_stored_as_one_or_zero(self):
    for given, want in (("on", "1"), ("No", "0"), ("TRUE", "1"), ("off", "0"), ("1", "1")):
      self.main("config", "set", "alert_bell", given)
      self.assertEqual(self.main("config", "get", "alert_bell")[1], want + "\n", given)

  def test_keys_are_case_insensitive(self):
    self.assertEqual(self.main("config", "set", "ALERT_BELL", "0")[0], 0)
    self.assertEqual(self.main("config", "get", "Alert_Bell")[1], "0\n")

  def test_a_bad_value_names_the_key_and_what_it_takes_and_writes_nothing(self):
    bad = [("alert_bell", "maybe"), ("alerts", ""), ("estimator", "2"),
           ("alert_done_min", "-1"), ("alert_done_min", "x"), ("alert_done_min", "1.5"),
           ("alert_max_age", "1e3"), ("estimator_ticks", "0"), ("estimator_minutes", "0"),
           ("estimator_cap", "nan"), ("estimator_cap", "inf"), ("estimator_cap", "-1"),
           ("estimator_cap", "abc"), ("alert_osc", "10"), ("alert_osc", ""),
           ("estimator_model", "--evil"), ("estimator_model", "a b"), ("estimator_model", ""),
           ("estimator_model_pi", "--evil"), ("estimator_model_pi", ""), ("estimator_model_pi", "a/b+c"),
           ("estimator_model_pi", "a" * 65)]
    for key, val in bad:
      code, out, err = self.main("config", "set", key, val)
      self.assertEqual((code, out), (2, ""), (key, val))
      self.assertIn(key, err)
      self.assertEqual(len(err.strip().splitlines()), 2, err)  # message plus usage
      self.assertNotIn("Traceback", err)
    self.assertFalse(os.path.exists(self.conf))

  def test_good_values_of_each_kind(self):
    for key, val in (("alert_osc", "777"), ("alert_osc", "both"), ("alert_osc", "9"),
                     ("estimator_cap", "0.10"), ("estimator_cap", "0"), ("estimator_ticks", "30"),
                     ("estimator_model", "claude-haiku-4.5"),
                     ("estimator_model_pi", "openrouter/deepseek/deepseek-v4.1-flash"), ("alert_done_min", "0")):
      self.assertEqual(self.main("config", "set", key, val)[0], 0, (key, val))
      self.assertEqual(self.main("config", "get", key)[1], val + "\n")

  def test_unknown_setting_points_at_list(self):
    for argv in (("get", "nope"), ("set", "nope", "1")):
      code, out, err = self.main("config", *argv)
      self.assertEqual((code, out), (2, ""))
      self.assertIn("unknown setting 'nope'", err)
      self.assertIn("swd config list", err)

  def test_wrong_argument_counts_are_usage_errors(self):
    for argv in ((), ("get",), ("get", "a", "b"), ("set", "alert_bell"),
                 ("set", "alert_bell", "1", "2"), ("list", "x"), ("zap",)):
      code, out, err = self.main("config", *argv)
      self.assertEqual((code, out), (2, ""), argv)
      self.assertIn("usage: swd", err)

  def test_list_shows_every_setting_in_order_and_marks_changes(self):
    config.set("alert_bell", "0")
    config.set("future_key", "x")
    code, out, err = self.main("config", "list")
    self.assertEqual((code, err), (0, ""))
    lines = out.splitlines()
    names = [l.split("=")[0] for l in lines]
    self.assertEqual(names[:len(config.DEFAULTS)], list(config.DEFAULTS))
    row = [l for l in lines if l.startswith("alert_bell=")][0]
    self.assertEqual(row, "alert_bell=0  (default: 1)")
    self.assertIn("alerts=1", lines)
    self.assertEqual(lines[-1], "future_key=x  (unknown setting)")

  def test_list_is_read_only(self):
    self.main("config", "list")
    self.assertFalse(os.path.exists(self.conf))

  def test_set_keeps_other_lines(self):
    os.makedirs(os.path.dirname(self.conf))
    with open(self.conf, "w") as f:
      f.write("# mine\nalert_bell=1\n")
    self.main("config", "set", "alert_bell", "0")
    self.assertEqual(self.conf_text(), "# mine\nalert_bell=0\n")

  def test_an_unwritable_file_is_one_line_exit_one(self):
    blocker = os.path.join(self.tmp, "file")
    open(blocker, "w").close()
    os.environ["SWD_CONFIG"] = os.path.join(blocker, "swd.conf")
    code, out, err = self.main("config", "set", "alert_bell", "0")
    self.assertEqual(code, 1)
    self.assertEqual(len(err.strip().splitlines()), 1)
    self.assertTrue(err.startswith("swd config:"))


EVENTS = sorted(hook_claude.KNOWN - {"Interrupt"})


def settings_with(events, cmd="/home/x/bin/swd hook claude %s"):
  hooks = {e: [{"hooks": [{"type": "command", "command": cmd % e, "async": True}]}]
           for e in events}
  return {"permissions": {}, "hooks": hooks}


class EstimateTest(Base):
  def test_runs_the_estimator_and_publishes_on_ok_or_failed(self):
    for res, published in (("ok", 1), ("failed", 1), ("stale", 0), ("skipped", 0)):
      with mock.patch("swarmdeck.estimator.run", return_value=res) as run, \
          mock.patch("swarmdeck.emit.safe_publish") as pub:
        code, out, err = self.main("estimate", "agent-1", "grade")
      self.assertEqual((code, out, err), (0, "", ""), res)
      run.assert_called_once_with("agent-1", "grade")
      self.assertEqual(pub.call_count, published, res)

  def test_the_purpose_is_optional(self):
    with mock.patch("swarmdeck.estimator.run", return_value="skipped") as run:
      self.assertEqual(self.main("estimate", "a")[0], 0)
    run.assert_called_once_with("a", None)

  def test_bad_arguments_are_usage_errors(self):
    for args in ([], ["a", "nope"], ["a", "plan", "x"], ["--evil"], [""]):
      code, out, err = self.main("estimate", *args)
      self.assertEqual((code, out), (2, ""), args)
      self.assertIn("swd estimate:", err)

  def test_an_estimator_that_raises_still_exits_zero_silently(self):
    with mock.patch("swarmdeck.estimator.run", side_effect=RuntimeError("boom")):
      code, out, err = self.main("estimate", "a", "plan")
    self.assertEqual((code, out, err), (0, "", ""))  # a detached child has nobody to tell

  def test_end_to_end_with_the_fake_model(self):
    from swarmdeck import store
    fx = os.path.join(VAULT, "src", "swarmdeck", "tests", "fixtures", "estimator")
    os.makedirs(os.path.dirname(self.conf))
    with open(self.conf, "w") as f:
      f.write("estimator=1\n")
    store.save({"id": "a1", "state": "running", "ts": 1.0, "pane": "%1", "source": "claude",
                "run_since": 1.0, "ticks": 5, "transcript": os.path.join(fx, "transcript.jsonl")})
    env = {k: v for k, v in os.environ.items() if k not in TMUX_ENV}
    env["SWD_ESTIMATOR_CMD"] = os.path.join(fx, "fake_model.py")
    p = subprocess.run([SWD, "estimate", "a1", "plan"], env=env, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
    self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))
    self.assertEqual(len(store.load("a1")["milestones"]), 4)

  def test_help(self):
    code, out, err = self.main("estimate", "--help")
    self.assertEqual((code, err), (0, ""))
    self.assertTrue(out.startswith("usage: swd estimate"))


class RulesTest(unittest.TestCase):
  def test_every_default_has_a_rule_and_the_default_passes_it(self):
    self.assertEqual(set(cli._SETTING_RULES), set(config.DEFAULTS))
    for key, default in config.DEFAULTS.items():
      self.assertEqual(cli._SETTING_RULES[key][1](default), default, key)


class JiraProjectsRuleTest(Base):
  def test_jira_projects_is_a_known_setting_with_a_rule(self):
    self.assertEqual(config.DEFAULTS["jira_projects"], "")
    self.assertEqual(self.main("config", "set", "jira_projects", "AB, CD")[1], "jira_projects=AB,CD\n")
    self.assertEqual(self.main("config", "get", "jira_projects")[1], "AB,CD\n")
    self.assertEqual(self.main("config", "set", "jira_projects", "")[1], "jira_projects=\n")

  def test_a_bad_project_key_is_refused(self):
    code, _, err = self.main("config", "set", "jira_projects", "AB,1X")
    self.assertNotEqual(code, 0)
    self.assertIn("jira_projects takes", err)

  def test_config_list_shows_it_as_known(self):
    self.assertNotIn("unknown", self.main("config", "list")[1])
    self.assertIn("jira_projects=", self.main("config", "list")[1])


class JiraUrlRuleTest(Base):
  def test_it_takes_a_web_address_or_nothing(self):
    self.assertEqual(config.DEFAULTS["jira_url"], "")
    for site in ("https://example.invalid", "https://example.invalid/browse/"):
      self.assertEqual(self.main("config", "set", "jira_url", " %s " % site)[1], "jira_url=%s\n" % site)
      self.assertEqual(self.main("config", "get", "jira_url")[1], site + "\n")
    self.assertEqual(self.main("config", "set", "jira_url", "")[1], "jira_url=\n")

  def test_anything_else_is_refused(self):
    for bad in ("example.invalid/browse", "file:///etc/", "javascript:x", "https://", "https://a b/",
                "https://a/\x1b[2J"):
      code, _, err = self.main("config", "set", "jira_url", bad)
      self.assertEqual(code, 2, bad)
      self.assertIn("jira_url takes the address of your Jira site", err)


STAGED = '[ -x "$HOME/bin/swd" ] && "$HOME/bin/swd" hook claude %s; true'  # the live-gate hooks


class DoctorBase(Base):
  def setUp(self):
    super().setUp()
    self.home = os.environ["HOME"]
    os.makedirs(os.path.join(self.home, ".claude"))
    self.bindir = os.path.join(self.tmp, "pathbin")
    os.makedirs(self.bindir)
    p = mock.patch.dict(os.environ, {"PATH": self.bindir})
    p.start()
    self.addCleanup(p.stop)
    self.tmux_answers = None
    p = mock.patch.object(cli, "_tmux_out", side_effect=self._tmux_out)
    p.start()
    self.addCleanup(p.stop)

  def _tmux_out(self, args):
    if self.tmux_answers is None:
      return None
    return self.tmux_answers.get(" ".join(args), "")

  def write(self, path, text):
    with open(path, "w") as f:
      f.write(text)

  @property
  def settings_path(self):
    return os.path.join(self.home, ".claude", "settings.json")

  def settings(self, data):
    self.write(self.settings_path, json.dumps(data))

  def set_statusline(self, command):
    with open(self.settings_path) as f:
      data = json.load(f)
    data["statusLine"] = {"type": "command", "command": command}
    self.settings(data)

  def make_all_ok(self):
    data = settings_with(EVENTS)
    data["statusLine"] = {"type": "command",
                          "command": "printf '%s\\n' \"$input\" | swd statusline"}
    self.settings(data)
    swd = os.path.join(self.bindir, "swd")
    self.write(swd, "#!/bin/sh\n")
    os.chmod(swd, 0o755)
    self.tmux_answers = {"show -gqv @swd_pill_pick": "#{?x,y,z}\n",
                         "list-keys -T prefix":
                           "bind-key -T prefix p run-shell x\n"
                           "bind-key    -T prefix a       if-shell run-shell -C display-popup swd dash\n"}

  def doctor(self):
    return self.main("doctor")

  def line(self, out, name):
    lines = out.splitlines()
    at = [i for i, l in enumerate(lines) if l.split()[:1] == [name]]
    self.assertEqual(len(at), 1, (name, out))
    nxt = lines[at[0] + 1] if at[0] + 1 < len(lines) else ""
    return lines[at[0]] + (" " + nxt.strip() if nxt.startswith(" ") else "")


STATUS_CMD = "printf '%s\\n' \"$input\" | swd statusline"
ROWS = ("launcher", "hooks", "statusline", "pi", "tmux", "palette", "jira", "settings", "paths")


class DoctorTest(DoctorBase):
  def with_hooks(self, events, cmd="/home/x/bin/swd hook claude %s", **extra):
    data = settings_with(events, cmd=cmd)
    data["statusLine"] = {"type": "command", "command": STATUS_CMD}
    data.update(extra)
    self.settings(data)

  def test_everything_in_place_is_all_ok_and_exit_zero(self):
    self.make_all_ok()
    config.set("jira_url", "https://example.invalid")
    code, out, err = self.doctor()
    self.assertEqual((code, err), (0, ""))
    for name in ROWS:
      if name != "pi":  # no pi on this PATH
        self.assertIn(" ok", self.line(out, name) + " ", name)
    self.assertNotIn("missing", out)

  def test_the_jira_site_and_a_quiet_note_without_one(self):
    self.make_all_ok()
    config.set("jira_url", "https://example.invalid")
    self.assertRegex(self.doctor()[1], r"(?m)^jira +ok +https://example\.invalid/browse$")
    config.set("jira_url", "")
    code, out, _ = self.doctor()
    self.assertEqual(code, 0)
    row = self.line(out, "jira")
    self.assertRegex(row, r"^jira +off +keys will not be links; .*swd config set jira_url 'https://<your-site>\.atlassian\.net'$")
    self.assertNotIn("fix:", row)
    config.set("jira_url", "example.invalid")
    code, out, _ = self.doctor()
    self.assertEqual(code, 0)
    self.assertRegex(self.line(out, "jira"), r"^jira +warn .*fix: swd config set jira_url")

  def test_a_bare_machine_is_missing_each_with_a_fix(self):
    code, out, err = self.doctor()
    self.assertEqual((code, err), (1, ""))
    for name in ("launcher", "hooks", "statusline"):
      row = self.line(out, name)
      self.assertIn("missing", row, name)
      self.assertIn("fix:", row, name)
    self.assertIn("n/a", self.line(out, "tmux"))  # not inside tmux
    self.assertIn("ok", self.line(out, "palette"))
    self.assertIn("ok", self.line(out, "paths"))

  def test_the_report_has_no_vault_specifics(self):
    out = self.doctor()[1]
    for word in ("stow", "pipreset", "statusline-command"):
      self.assertNotIn(word, out)
    self.assertEqual([l.split()[0] for l in out.splitlines() if not l.startswith(" ")], list(ROWS))

  def fake_pi(self, settings=None, agent=(".pi", "agent")):
    pi = os.path.join(self.bindir, "pi")
    self.write(pi, "#!/bin/sh\n")
    os.chmod(pi, 0o755)
    folder = os.path.join(self.home, *agent)
    os.makedirs(folder, exist_ok=True)
    if settings is not None:
      self.write(os.path.join(folder, "settings.json"), json.dumps(settings))
    return folder

  def test_the_pi_row(self):
    self.make_all_ok()
    self.assertRegex(self.line(self.doctor()[1], "pi"), r"^pi +n/a ")
    adapter = os.path.join(VAULT, "integrations", "pi")
    for settings in (None, {"packages": ["npm:pi-lens"]}, {"packages": [os.path.join(self.tmp, "gone")]},
                     {"packages": [{"source": adapter, "extensions": []}]}):
      self.fake_pi(settings)
      code, out, _ = self.doctor()
      self.assertEqual(code, 0, settings)
      self.assertRegex(self.line(out, "pi"), r"^pi +off .*pi install .*integrations/pi", settings)
    folder = self.fake_pi()
    for settings in ({"packages": [adapter]}, {"packages": [{"source": adapter}]},
                     {"packages": [os.path.relpath(adapter, os.path.realpath(folder))]},
                     {"extensions": [os.path.join(adapter, "swarmdeck.js")]}):
      self.fake_pi(settings)
      self.assertRegex(self.line(self.doctor()[1], "pi"), r"^pi +ok ", settings)

  def test_the_pi_row_with_a_linked_pi_folder(self):
    # pi writes and reads relative paths without following the link
    self.make_all_ok()
    adapter = os.path.join(self.home, "share", "swarmdeck", "integrations", "pi")
    os.makedirs(adapter)
    self.write(os.path.join(adapter, "package.json"), json.dumps({"name": "swarmdeck-pi"}))
    real = os.path.join(self.home, "vault", ".pi")
    os.makedirs(real)
    os.symlink(real, os.path.join(self.home, ".pi"))
    folder = os.path.join(self.home, ".pi", "agent")
    self.fake_pi({"packages": [os.path.relpath(adapter, folder)]})
    self.assertRegex(self.line(self.doctor()[1], "pi"), r"^pi +ok ")

  def test_the_pi_row_follows_pis_own_folder_override(self):
    self.make_all_ok()
    folder = self.fake_pi({"packages": [os.path.join(VAULT, "integrations", "pi")]}, agent=("elsewhere",))
    with mock.patch.dict(os.environ, {"PI_CODING_AGENT_DIR": folder}):
      self.assertRegex(self.line(self.doctor()[1], "pi"), r"^pi +ok ")

  def test_the_launcher_is_found_on_path_and_not_elsewhere(self):
    self.make_all_ok()
    self.assertIn(os.path.join(self.bindir, "swd"), self.line(self.doctor()[1], "launcher"))
    os.chmod(os.path.join(self.bindir, "swd"), 0o644)
    row = self.line(self.doctor()[1], "launcher")
    self.assertIn("missing", row)
    self.assertIn("not on PATH", row)

  def test_missing_hooks_are_named(self):
    self.make_all_ok()
    self.with_hooks([e for e in EVENTS if e not in ("Stop", "PreToolUse")])
    code, out, _ = self.doctor()
    row = self.line(out, "hooks")
    self.assertEqual(code, 1)
    self.assertIn("missing", row)
    self.assertIn("PreToolUse", row)
    self.assertIn("Stop", row)
    self.assertNotIn("SessionStart", row)
    self.assertIn("swd setup claude", row)

  def test_the_plugin_command_form_counts(self):
    self.make_all_ok()
    cmd = "command -v swd >/dev/null 2>&1 && swd hook claude %s; true"
    self.with_hooks(EVENTS + ["Interrupt"], cmd=cmd)
    code, out, _ = self.doctor()
    self.assertEqual(code, 0, out)
    self.assertIn("16 events", self.line(out, "hooks"))
    self.assertIn("Interrupt present", self.line(out, "hooks"))

  def test_the_staged_quoted_commands_count(self):
    self.make_all_ok()
    self.with_hooks(EVENTS + ["Interrupt"], cmd=STAGED)
    code, out, _ = self.doctor()
    self.assertEqual(code, 0, out)
    self.assertIn("16 events", self.line(out, "hooks"))

  def test_single_quoted_and_unquoted_forms_count_but_lookalikes_do_not(self):
    self.make_all_ok()
    for cmd, ok in (("'/x/bin/swd' hook claude %s", True), ("swd hook claude %s || true", True),
                    ("myswd hook claude %s", False), ("swd hook claude %sX", False),
                    ("swd hook other %s", False)):
      self.with_hooks(EVENTS, cmd=cmd)
      row = self.line(self.doctor()[1], "hooks")
      self.assertEqual(" ok " in row + " ", ok, (cmd, row))

  def test_a_hook_for_another_command_does_not_count(self):
    self.make_all_ok()
    self.with_hooks(EVENTS, cmd="echo %s")
    self.assertIn("missing", self.line(self.doctor()[1], "hooks"))

  def test_interrupt_is_optional_and_reported(self):
    self.make_all_ok()
    out = self.doctor()[1]
    self.assertIn("Interrupt", self.line(out, "hooks"))
    self.with_hooks(EVENTS + ["Interrupt"])
    code, out, _ = self.doctor()
    self.assertEqual(code, 0)
    self.assertIn("Interrupt", self.line(out, "hooks"))

  def test_unreadable_or_wrong_shaped_settings_are_missing(self):
    self.make_all_ok()
    for text in ("{not json", "[]", '{"hooks": []}', '{"hooks": {"Stop": 5}}'):
      self.write(self.settings_path, text)
      code, out, err = self.doctor()
      self.assertEqual((code, err), (1, ""), text)
      self.assertIn("missing", self.line(out, "hooks"), text)

  def test_the_plugin_alone_is_ok(self):
    self.make_all_ok()
    self.with_hooks([], enabledPlugins={"swarmdeck@swarmdeck": True})
    code, out, _ = self.doctor()
    self.assertEqual(code, 0, out)
    self.assertIn("plugin enabled", self.line(out, "hooks"))

  def test_a_disabled_plugin_does_not_count(self):
    self.make_all_ok()
    self.with_hooks([], enabledPlugins={"swarmdeck@swarmdeck": False})
    self.assertIn("missing", self.line(self.doctor()[1], "hooks"))

  def test_another_plugin_does_not_count(self):
    self.make_all_ok()
    self.with_hooks([], enabledPlugins={"nocap@nocap": True, "swarmdeckish@x": True})
    self.assertIn("missing", self.line(self.doctor()[1], "hooks"))

  def test_the_plugin_and_settings_hooks_together_are_an_error(self):
    self.make_all_ok()
    self.with_hooks(EVENTS, enabledPlugins={"swarmdeck@swarmdeck": True})
    code, out, _ = self.doctor()
    row = self.line(out, "hooks")
    self.assertEqual(code, 1)
    self.assertIn("error", row)
    self.assertIn("twice", row)
    self.assertIn("swd setup claude --remove", row)

  def test_a_partial_set_of_hooks_beside_the_plugin_is_still_an_error(self):
    self.make_all_ok()
    self.with_hooks(["Stop"], enabledPlugins={"swarmdeck@swarmdeck": True})
    self.assertIn("error", self.line(self.doctor()[1], "hooks"))

  def test_statusline_command_calling_swd_is_ok(self):
    self.make_all_ok()
    row = self.line(self.doctor()[1], "statusline")
    self.assertIn("ok", row)

  def test_statusline_script_calling_swd_is_ok(self):
    self.make_all_ok()
    script = os.path.join(self.home, "bar.sh")
    self.write(script, "input=$(cat)\n( printf '%s\\n' \"$input\" | swd statusline >/dev/null 2>&1 & )\n")
    for cmd in (script, "bash " + script, "~/bar.sh", '"$HOME/bar.sh"'):
      self.set_statusline(cmd)
      row = self.line(self.doctor()[1], "statusline")
      self.assertIn(" ok ", row + " ", cmd)
      self.assertIn("bar.sh", row, cmd)

  def test_statusline_script_without_the_feed_is_missing(self):
    self.make_all_ok()
    script = os.path.join(self.home, "bar.sh")
    self.write(script, "input=$(cat)\n")
    self.set_statusline(script)
    self.assertIn("missing", self.line(self.doctor()[1], "statusline"))

  def test_nocap_counts_as_a_feed(self):
    self.make_all_ok()
    for cmd in ("~/.local/bin/nocap", "nocap --width 80"):
      self.set_statusline(cmd)
      self.assertIn(" ok ", self.line(self.doctor()[1], "statusline") + " ", cmd)

  def test_no_statusline_is_missing(self):
    self.make_all_ok()
    with open(self.settings_path) as f:
      data = json.load(f)
    del data["statusLine"]
    self.settings(data)
    row = self.line(self.doctor()[1], "statusline")
    self.assertIn("missing", row)
    self.assertIn("no statusLine", row)

  def test_the_statusline_fix_is_one_line(self):
    code, out, err = self.doctor()
    fix = [l for l in out.splitlines() if "swd statusline" in l and "fix:" in l]
    self.assertEqual(len(fix), 1, out)
    for l in out.splitlines():  # no line is a stray continuation of a fix
      self.assertTrue(l.split()[0] in ROWS + ("fix:",), l)

  def test_a_configured_palette_that_cannot_be_read_is_missing(self):
    self.make_all_ok()
    with mock.patch.dict(os.environ, {"SWD_PALETTE": os.path.join(self.tmp, "nope.env")}):
      code, out, _ = self.doctor()
    row = self.line(out, "palette")
    self.assertEqual(code, 1)
    self.assertIn("missing", row)
    self.assertIn("nope.env", row)

  def test_a_readable_palette_is_ok_and_named(self):
    self.make_all_ok()
    path = os.path.join(self.tmp, "p.env")
    self.write(path, "mode=light\nred=#111111\n")
    with mock.patch.dict(os.environ, {"SWD_PALETTE": path}):
      row = self.line(self.doctor()[1], "palette")
    self.assertIn(" ok ", row + " ")
    self.assertIn("p.env (light)", row)

  def test_a_catppuccin_palette_is_a_warning_that_points_to_huemax(self):
    self.make_all_ok()
    path = os.path.join(self.tmp, "p.env")
    self.write(path, "base=#1e1e2e\ntext=#cdd6f4\nmauve=#cba6f7\n")
    with mock.patch.dict(os.environ, {"SWD_PALETTE": path}):
      code, out, _ = self.doctor()
    row = self.line(out, "palette")
    self.assertEqual(code, 0)
    self.assertIn("warn", row)
    self.assertIn("p.env has Catppuccin's colour names", row)
    self.assertIn("huemax reads those", out)

  def test_unknown_names_in_the_palette_are_a_warning_that_lists_them(self):
    self.make_all_ok()
    path = os.path.join(self.tmp, "p.env")
    self.write(path, "red=#111111\ntext=#222222\nnord8=#333333\n")
    with mock.patch.dict(os.environ, {"SWD_PALETTE": path}):
      code, out, _ = self.doctor()
    row = self.line(out, "palette")
    self.assertEqual(code, 0)
    self.assertIn("warn", row)
    self.assertIn("p.env (dark), unknown names: text, nord8", row)

  def test_the_palette_row_says_where_it_comes_from(self):
    self.make_all_ok()
    state = os.path.join(self.tmp, "xdg")
    for theme, mode in (("nord", "dark"), ("paper", "light")):
      folder = os.path.join(state, "huemax", "themes", theme)
      os.makedirs(folder)
      self.write(os.path.join(folder, "palette.env"), "mode=%s\n" % mode)
    row = lambda: " ".join(self.line(self.doctor()[1], "palette").split())
    with mock.patch.dict(os.environ, {"XDG_STATE_HOME": state}):
      self.assertEqual(row(), "palette ok built-in Catppuccin Mocha")
      os.symlink("themes/nord", os.path.join(state, "huemax", "current"))
      current = "%s/huemax/current/palette.env (dark)" % state
      self.assertEqual(row(), "palette ok the current huemax theme, nord: " + current)
      os.mkdir(os.path.join(state, "huemax", "apps"))
      os.symlink("../themes/paper", os.path.join(state, "huemax", "apps", "swarmdeck"))
      self.assertEqual(row(), "palette ok swarmdeck's own huemax theme, paper: %s/huemax/apps/swarmdeck/palette.env (light); "
                              "tabs and tile use the current huemax theme, nord" % state)
      path = os.path.join(self.tmp, "p.env")
      self.write(path, "red=#111111\n")
      with mock.patch.dict(os.environ, {"SWD_PALETTE": path}):
        self.assertEqual(row(), "palette ok SWD_PALETTE: %s (dark)" % path)

  def test_an_own_theme_that_cannot_be_read_is_a_warning(self):
    self.make_all_ok()
    state = os.path.join(self.tmp, "xdg")
    root = os.path.join(state, "huemax")
    for folder in ("themes/nord", "themes/paper", "apps"):
      os.makedirs(os.path.join(root, folder))
    current, paper = os.path.join(root, "themes/nord/palette.env"), os.path.join(root, "themes/paper/palette.env")
    self.write(current, "mode=dark\n")
    self.write(paper, "mode=light\n")
    os.symlink("themes/nord", os.path.join(root, "current"))
    os.symlink("../themes/paper", os.path.join(root, "apps", "swarmdeck"))

    def check(in_use):
      code, out, _ = self.doctor()
      self.assertEqual(code, 0)
      self.assertEqual(" ".join(self.line(out, "palette").split()),
                       "palette warn swarmdeck's own huemax theme, paper, cannot be read: "
                       "%s/apps/swarmdeck/palette.env; in use: %s fix: huemax set paper --app swarmdeck "
                       "writes it again, huemax unset swarmdeck drops it" % (root, in_use))

    nord = "the current huemax theme, nord: %s/current/palette.env (dark)" % root
    with mock.patch.dict(os.environ, {"XDG_STATE_HOME": state}):
      os.chmod(paper, 0)
      if not os.access(paper, os.R_OK):  # root reads anything
        check(nord)
      shutil.rmtree(os.path.dirname(paper))
      check(nord)
      os.unlink(os.path.join(root, "current"))
      check("built-in Catppuccin Mocha")
      mine = os.path.join(self.tmp, "p.env")
      self.write(mine, "red=#111111\n")
      with mock.patch.dict(os.environ, {"SWD_PALETTE": mine}):  # wins, so the own theme is not missed
        self.assertIn(" ok ", self.line(self.doctor()[1], "palette"))

  def test_old_paths_left_over_are_a_warning_not_a_failure(self):
    self.make_all_ok()
    with mock.patch("swarmdeck.migrate.leftovers", return_value=["/h/.local/state/swd"]):
      code, out, _ = self.doctor()
    row = self.line(out, "paths")
    self.assertEqual(code, 0, out)
    self.assertIn("warn", row)
    self.assertIn("/h/.local/state/swd", row)

  def write_conf(self, text):
    os.makedirs(os.path.dirname(self.conf), exist_ok=True)
    self.write(self.conf, text)

  def test_unknown_config_keys_warn_with_their_line_numbers(self):
    self.make_all_ok()
    self.write_conf("# settings\nalerts=1\nbogus=1\n\nTypo_Key = x\njira_projects=AB\n")
    code, out, _ = self.doctor()
    row = self.line(out, "settings")
    self.assertEqual(code, 0, out)
    self.assertIn("warn", row)
    self.assertIn("bogus (line 3)", row)
    self.assertIn("typo_key (line 5)", row)
    self.assertNotIn("jira_projects", row)
    self.assertNotIn("alerts", row)

  def test_known_keys_and_no_config_file_are_ok(self):
    self.make_all_ok()
    self.assertIn("ok", self.line(self.doctor()[1], "settings"))
    self.write_conf("jira_projects=AB,CD\nalert_bell=0\n")
    self.assertIn("ok", self.line(self.doctor()[1], "settings"))

  def test_tmux_without_the_conf_is_missing(self):
    self.make_all_ok()
    self.tmux_answers = {}
    row = self.line(self.doctor()[1], "tmux")
    self.assertIn("missing", row)
    self.assertIn("source-file", row)

  def test_tmux_pill_without_the_popup_binding_is_missing(self):
    self.make_all_ok()
    self.tmux_answers["list-keys -T prefix"] = "bind-key -T prefix p run-shell x\n"
    row = self.line(self.doctor()[1], "tmux")
    self.assertIn("missing", row)
    self.assertIn("prefix a", row)

  def test_it_never_writes(self):
    self.make_all_ok()

    def snapshot():
      seen = {}
      for base in (self.home, self.bindir, os.path.dirname(self.conf)):
        for d, dirs, files in os.walk(base):
          for n in files + dirs:
            p = os.path.join(d, n)
            st = os.stat(p)
            seen[p] = (st.st_mtime_ns, st.st_size)
      return seen

    before = snapshot()
    self.doctor()
    self.assertEqual(snapshot(), before)
    self.assertFalse(os.path.exists(self.root))
    self.assertFalse(os.path.exists(self.conf))

  def test_a_broken_check_is_reported_not_raised(self):
    self.make_all_ok()
    with mock.patch.object(cli, "_check_hooks", side_effect=RuntimeError("boom")):
      code, out, err = self.doctor()
    self.assertEqual((code, err), (1, ""))
    self.assertIn("hooks", out)
    self.assertIn("boom", out)

  def test_arguments_are_refused(self):
    code, out, err = self.main("doctor", "--fix")
    self.assertEqual((code, out), (2, ""))
    self.assertIn("doctor takes only --no-colour, got '--fix'", err)


class TtyIO(io.StringIO):
  def isatty(self):
    return True


SGR = re.compile(r"\x1b\[[0-9;]*m")


class DoctorColourTest(DoctorBase):
  def setUp(self):
    super().setUp()
    from swarmdeck import palette
    self.pal = palette
    # ok, warn, missing and n/a in one report
    self.make_all_ok()
    os.unlink(os.path.join(self.bindir, "swd"))
    self.tmux_answers = None
    p = mock.patch("swarmdeck.migrate.leftovers", return_value=["/h/.local/state/swd"])
    p.start()
    self.addCleanup(p.stop)

  def tty(self, *args):
    out, err = TtyIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
      code = cli.main(["doctor"] + list(args))
    self.assertEqual(err.getvalue(), "")
    return code, out.getvalue()

  def paint(self, role, word):
    return self.pal.fg(role) + word + self.pal.RESET

  def test_piped_output_keeps_its_exact_layout(self):
    code, out, err = self.doctor()
    self.assertEqual((code, err), (1, ""))
    self.assertNotIn("\x1b", out)
    self.assertIn("\npaths      warn     old paths still present: /h/.local/state/swd\n"
                  "%s fix: the new paths are in use;" % (" " * 19), out)
    self.assertIn("\ntmux       n/a      not inside tmux", out)

  def test_a_terminal_gets_the_status_words_coloured_by_severity(self):
    code, out = self.tty()
    self.assertEqual(code, 1)
    self.assertTrue(self.line(out, "launcher").startswith(
      "launcher   " + self.paint("error", "missing") + "  swd is not on PATH"), out)
    self.assertIn("hooks      " + self.paint("ok", "ok") + "       ", out)
    self.assertIn("paths      " + self.paint("warn", "warn") + "     old paths", out)
    self.assertIn("tmux       " + self.paint("muted", "n/a") + "      not inside", out)
    self.assertIn(" " * 19 + " " + self.paint("muted", "fix:") + " the new paths", out)

  def test_an_error_is_red_like_missing(self):
    row = cli._doctor_row("hooks", "error", "both on", "remove one", True)
    self.assertTrue(row.startswith("hooks      " + self.paint("error", "error") + "    both on"))

  def test_the_columns_survive_the_escapes(self):
    plain = self.doctor()[1]
    code, out = self.tty()
    self.assertNotEqual(out, plain)
    self.assertEqual(SGR.sub("", out), plain)

  def test_no_colour_flags_and_no_color_turn_it_off(self):
    plain = self.doctor()[1]
    for flag in ("--no-colour", "--no-color"):
      self.assertEqual(self.tty(flag), (1, plain), flag)
    with mock.patch.dict(os.environ, {"NO_COLOR": "1"}):
      self.assertEqual(self.tty(), (1, plain))
    with mock.patch.dict(os.environ, {"NO_COLOR": ""}):
      self.assertIn("\x1b", self.tty()[1])


if __name__ == "__main__":
  unittest.main()
