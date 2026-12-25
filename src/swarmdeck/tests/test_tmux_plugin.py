"""swarmdeck.tmux on a private tmux server (see tmuxharness: the default server is never used).

Ported from the vault's conf tests: hooks, the tick job, the popup and the passthrough rule.
They skip when tmux is missing.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from swarmdeck import integration

from . import tmuxharness as h
from .tmuxharness import ServerBase, tmux, wait_for

HERE = os.path.dirname(os.path.abspath(__file__))
BASHES = sorted({b for b in ("/bin/bash", shutil.which("bash")) if b and os.path.exists(b)})


def tearDownModule():
  h.cleanup()


class GuardTest(unittest.TestCase):
  def test_the_plugin_is_executable_and_bash_3_2_clean(self):
    self.assertTrue(os.access(h.PLUGIN, os.X_OK))
    p = subprocess.run(["/bin/bash", "-n", h.PLUGIN], stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True)
    self.assertEqual((p.returncode, p.stderr), (0, ""))

  def test_nothing_reads_or_sets_the_generic_tab_name_option(self):
    bare = re.compile(r"@" + r"tab_name")  # a name other tools use; swarmdeck's is @swd_tab_name
    skip = {os.path.join(HERE, "test_tmux_plugin.py")}
    for top in ("src", "docs", "integrations", "swarmdeck.tmux", "install.sh", "README.md",
                "CONVENTIONS.md"):
      path = os.path.join(h.ROOT, top)
      files = [path] if os.path.isfile(path) else [
        os.path.join(d, n) for d, _, names in os.walk(path) for n in names]
      for f in files:
        if f in skip or f.endswith(".pyc"):
          continue
        with open(f, encoding="utf-8", errors="replace") as fh:
          self.assertIsNone(bare.search(fh.read()), f)

  def test_every_tmux_call_in_the_tests_names_a_private_socket(self):
    for name in ("tmuxharness.py", "test_tmux_tabs.py"):  # this file holds the pattern itself
      path = os.path.join(HERE, name)
      if not os.path.exists(path):
        continue
      with open(path, encoding="utf-8") as f:
        text = f.read()
      self.assertEqual(re.findall(r'\["tmux",\s*(?!\s|"-L"|"-V")', text), [], name)
      self.assertEqual(re.findall(r"""subprocess\.\w+\(\s*\[\s*['"]tmux['"]\s*\]""", text), [], name)


class LoadTest(ServerBase):
  def test_the_plugin_loads_with_no_errors_and_reloads_cleanly(self):
    rc, out, err = tmux("run-shell", h.PLUGIN)
    self.assertEqual((rc, out, err), (0, "", ""))

  def test_focus_events_on_and_passthrough_never_set_globally(self):
    self.assertEqual(self.opt("focus-events"), "on")
    self.assertEqual(self.opt("allow-passthrough"), "off")
    with open(h.PLUGIN, encoding="utf-8") as f:
      live = [l for l in f.read().splitlines() if not l.lstrip().startswith("#")]
    self.assertEqual([l for l in live if "allow-passthrough" in l], [])

  def test_the_width_pickers_are_published_for_doctor_and_hand_written_configs(self):
    for name in ("@swd_win_pick", "@swd_pill_pick"):
      self.assertIn("client_width},63", self.opt(name), name)

  def test_swd_tab_name_defaults_to_the_window_name_and_keeps_the_users(self):
    self.assertEqual(self.opt("@swd_tab_name"), "#W")
    tmux("set", "-g", "@swd_tab_name", "#{b:pane_current_path}")
    self.run_plugin()
    self.assertEqual(self.opt("@swd_tab_name"), "#{b:pane_current_path}")

  def test_the_tmux_binary_missing_is_silent(self):
    p = subprocess.run(["/bin/bash", h.PLUGIN], env={"PATH": "/nonexistent"},
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))


class HookTest(ServerBase):
  def test_swd_hooks_are_registered(self):
    h_ = self.all_hooks()
    self.assertRegex(h_, r"(?m)^pane-focus-in\[\d+\] if-shell -F .*@swd_id.*run-shell -b .*swd seen --pane #\{pane_id\}")
    self.assertRegex(h_, r"(?m)^pane-exited\[\d+\] run-shell -b .*swd tick")
    self.assertRegex(h_, r"(?m)^after-kill-pane\[\d+\] run-shell -b .*swd tick")
    self.assertRegex(h_, r"(?m)^window-unlinked\[\d+\] run-shell -b .*swd tick")
    self.assertRegex(h_, r"(?m)^session-closed\[\d+\] run-shell -b .*swd tick")

  def test_swd_hooks_are_guarded_so_a_missing_swd_is_silent(self):
    names = ("pane-focus-in", "pane-exited", "after-kill-pane", "window-unlinked", "session-closed")
    lines = [ln for ln in self.all_hooks().splitlines() if ln.split("[")[0] in names]
    self.assertEqual(len(lines), 5)
    for ln in lines:
      self.assertIn("run-shell -b", ln)
      self.assertIn("command -v swd >/dev/null 2>&1 &&", ln)
      self.assertTrue(ln.rstrip("'\"").endswith("; true"), ln)

  def test_reloading_does_not_duplicate_the_hooks(self):
    before = (self.hooks("-g"), self.hooks("-gw"))
    self.run_plugin()
    self.assertEqual((self.hooks("-g"), self.hooks("-gw")), before)

  def test_a_hook_the_user_already_has_survives(self):
    tmux("set-hook", "-g", "client-attached[3]", "display-message mine")
    self.run_plugin()
    self.assertIn("client-attached[3] display-message mine", self.hooks("-g"))

  def test_focus_in_runs_seen_for_the_focused_pane(self):
    self.attach()
    pane = tmux("display", "-p", "-c", self.cname, "#{pane_id}")[1].strip()
    tmux("set", "-p", "-t", pane, "@swd_id", "a1")
    self.client.send(b"\x1b[O")
    self.client.send(b"\x1b[I")
    want = "seen --pane %s" % pane
    self.assertTrue(wait_for(lambda: want in self.logged()), self.logged())

  def test_focus_in_works_for_an_id_that_starts_with_a_zero(self):
    # if-shell -F takes any such value for false; every pi id is one
    self.attach()
    pane = tmux("display", "-p", "-c", self.cname, "#{pane_id}")[1].strip()
    tmux("set", "-p", "-t", pane, "@swd_id", "01a2")
    self.client.send(b"\x1b[O")
    self.client.send(b"\x1b[I")
    want = "seen --pane %s" % pane
    self.assertTrue(wait_for(lambda: want in self.logged()), self.logged())

  def test_pane_exit_runs_tick(self):
    tmux("new-window", "-d", "-n", "gone", "-t", "t:", "sleep 0.3")
    self.assertTrue(wait_for(lambda: "tick" in self.logged()), self.logged())

  def test_kill_pane_runs_tick(self):
    tmux("kill-pane", "-t", self.pane("w2"))
    self.assertTrue(wait_for(lambda: "tick" in self.logged()), self.logged())

  def test_focus_in_skips_a_pane_without_an_agent(self):
    self.attach()
    pane = tmux("display", "-p", "-c", self.cname, "#{pane_id}")[1].strip()
    self.client.send(b"\x1b[O")
    self.client.send(b"\x1b[I")
    time.sleep(1.0)
    self.assertEqual([ln for ln in self.logged() if ln.startswith("seen")], [])
    tmux("set", "-p", "-t", pane, "@swd_id", "a1")
    self.client.send(b"\x1b[O")
    self.client.send(b"\x1b[I")
    self.assertTrue(wait_for(lambda: "seen --pane %s" % pane in self.logged()), self.logged())

  def test_window_unlinked_runs_tick(self):
    tmux("kill-window", "-t", "t:w2")
    self.assertTrue(wait_for(lambda: "tick" in self.logged()), self.logged())

  def test_session_closed_runs_tick(self):
    tmux("set-hook", "-gu", "window-unlinked[20]")
    tmux("new-session", "-d", "-s", "x")
    tmux("kill-session", "-t", "x")
    self.assertTrue(wait_for(lambda: "tick" in self.logged()), self.logged())

  def test_swd_hooks_discard_output(self):
    self.loud_stub()
    self.attach()
    pane = tmux("display", "-p", "-c", self.cname, "#{pane_id}")[1].strip()
    tmux("set", "-p", "-t", pane, "@swd_id", "a1")
    self.client.send(b"\x1b[O")
    self.client.send(b"\x1b[I")
    tmux("new-window", "-d", "-n", "gone", "-t", "t:", "sleep 0.3")
    tmux("kill-pane", "-t", self.pane("w2"))
    tmux("kill-window", "-t", "t:w1")
    tmux("new-session", "-d", "-s", "x")
    tmux("kill-session", "-t", "x")
    self.assertTrue(wait_for(lambda: any(ln.startswith("seen") for ln in self.logged())))
    self.assertTrue(wait_for(lambda: self.logged().count("tick") >= 2), self.logged())
    time.sleep(1.0)
    self.assertEqual(self.panes_in_mode(), [])

  def test_missing_swd_is_silent(self):
    os.unlink(os.path.join(self.home, "bin", "swd"))
    tmux("new-window", "-d", "-n", "gone", "-t", "t:", "sleep 0.3")
    tmux("kill-pane", "-t", self.pane("w2"))
    time.sleep(1.0)
    self.assertEqual(self.logged(), [])
    self.assertNotIn("returned", tmux("show-messages")[1])
    self.assertEqual(tmux("list-sessions")[0], 0)


class TickJobTest(ServerBase):
  def test_status_right_carries_the_job_once_and_reload_keeps_it_once(self):
    sr = self.opt("status-right")
    self.assertEqual(sr.count("@swd_tick_at"), 2, sr)  # read and write
    self.assertEqual(sr.count("swd tick"), 1, sr)
    self.assertIn("date +%%s", sr)
    for _ in range(2):
      self.run_plugin()
    self.assertEqual(self.opt("status-right"), sr)

  def test_the_job_is_appended_after_what_status_right_already_has(self):
    tmux("set", "-g", "status-right", "#{session_name} ")
    self.run_plugin()
    self.assertTrue(self.opt("status-right").startswith("#{session_name} #("))

  def test_with_onebar_the_fallback_is_not_added(self):
    tmux("kill-server")
    self.start_server()
    tmux("set", "-g", "@onebar_version", "1")
    before = self.opt("status-right")
    self.run_plugin()
    self.assertEqual(self.opt("status-right"), before)
    self.assertNotIn("swd tick", before)

  def test_a_fallback_from_before_onebar_loaded_does_not_tick_while_onebar_is_set(self):
    # onebar keeps the foreign #() job it finds in status-right and runs its own tile job
    self.assertIn("swd tick", self.opt("status-right"))
    tmux("set", "-g", "@onebar_version", "1")
    self.run_plugin()  # loading again leaves status-right as it is
    self.assertIn("swd tick", self.opt("status-right"))
    self.attach(100)

    def refresh():
      tmux("set", "-g", "@swd_tick_at", "0")
      tmux("refresh-client", "-S", "-t", self.cname)

    for _ in range(12):
      refresh()
      time.sleep(0.25)
    self.assertEqual(self.logged().count("tick"), 0, self.logged())
    # the job itself still works: it ticks as soon as onebar is gone
    tmux("set", "-gu", "@onebar_version")

    def ticked():
      refresh()
      return "tick" in self.logged()

    self.assertTrue(wait_for(ticked, timeout=10, step=0.3), self.logged())

  def test_the_job_checks_onebar_at_run_time_not_at_load_time(self):
    sr = self.opt("status-right")
    self.assertLess(sr.index("@onebar_version"), sr.index("swd tick"))

  def test_a_fallback_an_older_version_wrote_is_not_added_twice(self):
    old = '#(command -v swd >/dev/null 2>&1 && n=$(date +%%s) && tmux set -g @swd_tick_at $n && swd tick; true)'
    tmux("set", "-g", "status-right", old)
    before = self.opt("status-right")
    self.run_plugin()
    self.assertEqual(self.opt("status-right"), before)

  def test_the_job_is_added_without_changing_what_is_there(self):
    tmux("set", "-g", "status-right", "#(n=1; echo $n) ")
    before = self.opt("status-right")
    self.run_plugin()
    self.assertTrue(self.opt("status-right").startswith(before))

  def test_job_runs_once_per_interval_and_prints_nothing(self):
    tmux("set", "-g", "status-right", "")  # the job alone, so what it prints is what shows
    self.run_plugin()
    self.attach(100)
    self.assertTrue(wait_for(lambda: "tick" in self.logged()), "tick job never ran")
    for _ in range(5):
      tmux("refresh-client", "-S", "-t", self.cname)
      time.sleep(0.1)
    self.assertEqual(self.logged().count("tick"), 1, self.logged())
    self.assertEqual(self.expand("#{E:status-right}").strip(), "")

  def test_a_publishing_tick_does_not_trigger_itself(self):
    # swd's publish ends in refresh-client -S, which re-runs any #() that is not running
    self.attach(100)
    self.assertTrue(wait_for(lambda: "tick" in self.logged()), "tick job never ran")
    time.sleep(4)
    self.assertEqual(self.logged().count("tick"), 1, self.logged())

  def test_tick_runs_again_once_the_stamp_is_old(self):
    self.attach(100)
    self.assertTrue(wait_for(lambda: "tick" in self.logged()), "tick job never ran")
    tmux("set", "-g", "@swd_tick_at", "0")

    # tmux skips a refresh while the previous #() is still running, so keep refreshing
    def ticked_again():
      tmux("refresh-client", "-S", "-t", self.cname)
      return self.logged().count("tick") >= 2

    self.assertTrue(wait_for(ticked_again, timeout=10), self.logged())
    time.sleep(1)
    self.assertEqual(self.logged().count("tick"), 2, self.logged())

  def test_job_command_is_stable_across_draws(self):
    # tmux runs strftime over the job string: a bare %s would become the epoch and make a
    # new command (a new job) every second
    self.stub("date", 'echo "$*" >> "$HOME/date.log"\nexec /bin/date "$@"')
    self.attach(100)
    self.assertTrue(wait_for(lambda: "tick" in self.logged()), "tick job never ran")
    with open(os.path.join(self.home, "date.log")) as f:
      args = f.read().split()
    self.assertIn("+%s", args)
    self.assertEqual([a for a in args if a.startswith("+") and a[1:].isdigit()], [])

  def test_tick_runs_when_the_clock_stepped_back(self):
    now = 2000000000
    self.stub("date", "echo %d" % now)
    self.attach(100)
    self.assertTrue(wait_for(lambda: "tick" in self.logged()), "tick job never ran")

    # each attempt re-arms the stamp, and the pace leaves a job time to finish
    def ticked_again():
      if self.logged().count("tick") >= 2:
        return True
      tmux("set", "-g", "@swd_tick_at", str(now + 1000))
      tmux("refresh-client", "-S", "-t", self.cname)
      return False

    self.assertTrue(wait_for(ticked_again, timeout=15, step=0.5), self.logged())
    self.assertEqual(self.opt("@swd_tick_at"), str(now))

  def test_job_runs_for_a_narrow_client_too(self):
    self.attach(62)
    self.assertTrue(wait_for(lambda: "tick" in self.logged()), "tick job never ran")


class PopupTest(ServerBase):
  """The dashboard key opens `swd dash --popup` in a heavy-bordered popup, and does nothing without swd."""

  def dash_stub(self):
    """Logs every call, runs the real swd and logs how a `dash` run ended."""
    self.stub("swd", 'printf "%%s\\n" "$*" >> "$HOME/swd.log"\n'
              '%s "$@"\nrc=$?\n[ "$1" = dash ] && printf "dash exit %%s\\n" "$rc" >> "$HOME/swd.log"\n'
              'exit $rc' % h.SWD)

  def sample_agent(self):
    p = subprocess.run([h.SWD, "emit", "--id", "a1", "--event", "spawn", "--pane", "%0",
                        "--cwd", "/tmp/sample"], env=h.clean_env(self.env),
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True, timeout=20)
    self.assertEqual((p.returncode, p.stderr), (0, ""))

  def binding(self, key="a"):
    out = tmux("list-keys", "-T", "prefix")[1]
    return "\n".join(l for l in out.splitlines() if l.split()[:3] == ["bind-key", "-T", "prefix"]
                     and l.split()[3:4] == [key])

  def test_prefix_a_is_bound_with_a_note(self):
    out = tmux("list-keys", "-N", "-T", "prefix")[1]
    self.assertRegex(out, r"(?m)^(C-b )?a +Agents dashboard$")  # tmux 3.6 leaves the prefix out

  def test_the_popup_size_follows_the_client_up_to_58x22(self):
    b = self.binding()
    self.assertIn("#{?#{e|<:#{client_width},58},#{client_width},58}", b)
    self.assertIn("#{?#{e|<:#{client_height},22},#{client_height},22}", b)

  def test_the_binding_parses_and_is_guarded_on_swd(self):
    b = self.binding()
    self.assertIn("if-shell", b)
    self.assertIn("command -v swd", b)
    self.assertIn("display-popup", b)
    self.assertIn("-b heavy", b)
    self.assertNotIn("rounded", b)
    self.assertIn("-T ' swd '", b)
    self.assertIn("dash --popup --client-width", b)

  def test_reloading_keeps_one_binding(self):
    before = self.binding()
    self.run_plugin()
    self.assertEqual(self.binding(), before)

  def test_the_key_is_configurable_and_the_old_one_is_released(self):
    tmux("set", "-g", "@swd_key", "g")
    self.run_plugin()
    self.assertIn("swd dash", self.binding("g"))
    self.assertEqual(self.binding("a"), "")

  def test_a_key_the_user_bound_elsewhere_is_left_alone(self):
    tmux("bind-key", "h", "display-message mine")
    self.run_plugin()
    self.assertIn("display-message mine", self.binding("h"))

  def sample_agents(self):
    """The UI fixture's agents, shifted to now, into this server's state dir; returns
    {id: first step not done}, a label only the drill-in shows."""
    from swarmdeck import store
    with open(os.path.join(HERE, "fixtures", "ui", "sample_records.json")) as f:
      d = json.load(f)
    shift = time.time() - d["now"]
    with mock.patch.dict(os.environ, {"SWD_STATE_DIR": self.state}):
      for r in d["records"]:
        r = dict(r)
        for k in ("ts", "state_since", "run_since", "tool_since"):
          if isinstance(r.get(k), (int, float)):
            r[k] += shift
        store.save(r)
    todo = lambda r: [m["label"] for m in r.get("milestones") or [] if not m.get("done")]
    return {r["id"]: todo(r)[0] for r in d["records"] if todo(r)}

  def popup_session(self, cols, rows):
    """Open the popup on a cols x rows client, press Space and Down+Space, quit with q."""
    self.dash_stub()
    steps = self.sample_agents()
    self.attach(cols, rows)
    time.sleep(0.8)

    def shown(text):
      return sorted(i for i, n in steps.items() if n[:12] in text)

    def text(mark):
      return bytes(self.client.buf[mark:]).decode("utf-8", "replace")
    mark = len(self.client.buf)
    self.client.send(b"\x02a")
    self.assertTrue(wait_for(lambda: any("dash --popup --client-width %d" % cols in l
                                        for l in self.logged()), 10), self.logged())
    self.assertTrue(wait_for(lambda: "┏" in text(mark), 5), "no heavy border")
    self.assertTrue(wait_for(lambda: " swd " in text(mark), 5), "no title")
    # tmux draws the frame before swd is up, and entering raw mode drops keys typed until then
    self.assertTrue(wait_for(lambda: "Gizmos to Prawn" in text(mark), 20), "no list")
    mark = len(self.client.buf)
    self.client.send(b" ")
    first = wait_for(lambda: shown(text(mark)), 5)
    self.assertTrue(first, "Space opened no detail: %r" % text(mark)[-300:])
    self.client.send(b" ")  # close it again
    time.sleep(0.6)
    mark = len(self.client.buf)
    self.client.send(b"\x1b[B")
    time.sleep(0.5)
    self.client.send(b" ")
    second = wait_for(lambda: shown(text(mark)), 5)
    self.assertTrue(second, "Down then Space opened no detail")
    self.assertNotEqual(first, second, "Down did not move the selection")
    self.client.send(b"q")
    self.assertTrue(wait_for(lambda: "dash exit 0" in self.logged(), 10), self.logged())

  def test_popup_at_the_phone_size_62x23(self):
    self.popup_session(62, 23)

  def test_popup_at_70x29(self):
    self.popup_session(70, 29)

  def test_popup_at_120x40(self):
    self.popup_session(120, 40)

  def test_popup_opens_runs_swd_dash_and_q_closes_it(self):
    self.dash_stub()
    self.sample_agent()
    self.attach(100, 40)
    self.client.send(b"\x02a")
    ok = wait_for(lambda: any("dash --popup --client-width 100" in l for l in self.logged()), 10)
    self.assertTrue(ok, self.logged())
    self.assertTrue(wait_for(lambda: "┏".encode() in bytes(self.client.buf), 5))
    self.assertTrue(wait_for(lambda: b" swd " in bytes(self.client.buf), 5))
    self.assertTrue(wait_for(lambda: "sample" in bytes(self.client.buf).decode("utf-8", "replace"), 5))
    self.assertNotIn("dash exit 0", self.logged())
    self.client.send(b"q")
    self.assertTrue(wait_for(lambda: "dash exit 0" in self.logged(), 10), self.logged())

  def test_without_swd_the_key_does_nothing(self):
    os.unlink(os.path.join(self.home, "bin", "swd"))
    self.attach(100, 40)
    time.sleep(0.5)
    mark = len(self.client.buf)
    self.client.send(b"\x02a")
    time.sleep(1.0)
    self.assertNotIn("┏".encode(), bytes(self.client.buf[mark:]))
    self.assertEqual(self.logged(), [])
    self.assertEqual(tmux("list-clients", "-F", "#{client_name}")[0], 0)

  def test_doctor_sees_the_plugin_on_this_server(self):
    p = subprocess.run([h.SWD, "doctor"], env=h.clean_env(self.env), stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                       timeout=30)
    row = [l for l in p.stdout.splitlines() if l.startswith("tmux")][0]
    self.assertIn("ok", row, p.stdout)


class PopupVersionTest(unittest.TestCase):
  """display-popup takes -b, -S and -T from tmux 3.3: the plugin reads `tmux -V` to decide.

  A stub tmux answers -V and logs every other call, so no tmux server is involved at all.
  """

  def run_plugin(self, version, bash="/bin/bash", style=""):
    home = tempfile.mkdtemp(prefix="swdtest-popver")
    self.addCleanup(shutil.rmtree, home, True)
    log = os.path.join(home, "calls.log")
    stub = os.path.join(home, "tmux")
    with open(stub, "w") as f:
      f.write("#!/bin/sh\n"
              'case "$1" in -V) [ -n "$FAKE_V" ] && echo "$FAKE_V"; exit 0;; esac\n'
              'if [ "$1" = show ] && [ "$3" = @swd_popup_style ]; then echo "$FAKE_STYLE"; exit 0; fi\n'
              'case "$1" in show) exit 0;; esac\n'
              'printf "%s\\n" "$*" >> "$LOG"\n')
    os.chmod(stub, 0o755)
    env = {"PATH": home + ":/usr/bin:/bin", "HOME": home, "FAKE_V": version, "LOG": log,
           "FAKE_STYLE": style}
    p = subprocess.run([bash, h.PLUGIN], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
    self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""), (version, bash))
    with open(log) as f:
      calls = f.read().splitlines()
    (bind,) = [c for c in calls if c.startswith("bind-key")]
    return bind

  NEW = ("tmux 3.3", "tmux 3.3a", "tmux 3.4", "tmux 3.5", "tmux 3.5a", "tmux 3.6", "tmux 3.10",
         "tmux 4.0", "tmux 10.1", "tmux master", "tmux next-3.6", "tmux openbsd-7.5", "tmux 3",
         "tmux", "tmux 3.03", "")
  OLD = ("tmux 3.2a", "tmux 3.2", "tmux 3.1c", "tmux 3.1", "tmux 3.0a", "tmux 2.9a", "tmux 2.9",
         "tmux 1.8", "tmux 3.02", "tmux 0.9")

  def test_tmux_3_3_and_newer_and_unparseable_versions_get_the_square_border_and_title(self):
    for bash in BASHES:
      for v in self.NEW:
        bind = self.run_plugin(v, bash)
        self.assertIn(" -b heavy ", bind, (v, bash))
        self.assertIn(" -e SWD_CLIENT_PID=#{client_pid} ", bind, (v, bash))
        self.assertIn("-T ' swd '", bind, (v, bash))
        self.assertNotIn("rounded", bind)

  def test_older_tmux_gets_a_plain_popup(self):
    for bash in BASHES:
      for v in self.OLD:
        bind = self.run_plugin(v, bash)
        self.assertIn("display-popup -E -w", bind, v)
        for flag in (" -b ", " -e ", " -S ", " -T "):
          self.assertNotIn(flag, bind, (v, bash))
        self.assertIn("'swd dash --popup --client-width #{client_width}'", bind, v)

  def test_the_style_option_is_passed_only_where_the_flag_exists(self):
    new = self.run_plugin("tmux 3.5", style="fg=colour208")
    self.assertIn("-S 'fg=colour208' ", new)
    self.assertNotIn("-S", self.run_plugin("tmux 3.2a", style="fg=colour208"))

  def test_a_click_on_the_onebar_tile_opens_the_same_popup(self):
    bind = self.run_plugin("tmux 3.5", style="#{E:@swd_popup_style}")
    self.assertTrue(bind.endswith(" " + integration.CLICK), bind)
    self.assertIn("\nclick=%s\n" % integration.CLICK, integration.onebar_tile())

  def test_the_border_is_before_the_command_so_it_is_not_part_of_it(self):
    bind = self.run_plugin("tmux 3.5")
    self.assertLess(bind.index("-b heavy"), bind.index("'swd dash"))


class DefaultServerTest(unittest.TestCase):
  """Last, by name: the real default tmux socket is as it was when the module loaded."""

  def test_zz_the_default_server_was_never_touched(self):
    self.assertTrue(h.default_server_untouched())


if __name__ == "__main__":
  unittest.main()
