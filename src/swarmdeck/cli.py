"""swd command line: dispatch and the small subcommands (ls, clear, tick, seen)."""
import errno
import fcntl
import json
import math
import os
import re
import sys
import time

from . import __version__, emit, hook_claude, reap, shown, state, store

USAGE = ("usage: swd {dash [--popup] | faces | emit [-] [--id ID --event EV ...] | ls [--json]"
         " | clear (ID | --all) | tick | seen --pane PANE | alert --test [waiting|done|error]"
         " [--soft] | stats [--days N] | config (get KEY | set KEY VALUE | list) | doctor"
         " | estimate ID [plan|grade|final] | prtitle ID | statusline | setup claude [--remove]"
         " | integration (onebar | nocap)"
         " | hook claude EVENT | --version}; no arguments in a terminal opens the dashboard")

DASH_HELP = """usage: swd dash [--popup | --cli] [--tier nerd|plain] [--client-width N]

The agents dashboard, live. Plain `swd` in a terminal runs it too. Needs a terminal.

  --popup          the compact layout for tmux's popup (prefix a runs this); Enter jumps and exits
  --cli            list and detail side by side (the default); under 90 columns the compact layout
  --tier           nerd or plain glyphs; default follows the width
  --client-width   the attached tmux client's width, which picks the tier in a popup

Keys: up/down move, Enter jumps to the pane, Space or right/left open and close the drill-in
(compact layout), e and b toggle the estimator and the bell and banner, q or Esc quits (Esc
closes a drill-in first). Tap a face or state glyph to jump, elsewhere on a row to drill in.

  f   the face picker, also a click on the faces chip (see swd faces --help)
  s   stop the selected background session (asks first)
  x   remove it from swd's lists until it is active again; nothing is stopped or deleted
  r   reset: clear stale rows and finished subagents (asks first); no agent is stopped

A question takes y or a tap on (y)es; anything else means no.
"""

FACES_HELP = """usage: swd faces [--tier nerd|plain]
       swd faces --json DIR...

Pick the glyph each repo shows in the tabs and the dashboard: a card for every repo and folder
agents have run in, the newest first, then the repos beside them where none has. Needs a terminal.
Also f in the dashboard, or a click on its faces chip.

  --tier   nerd (glyph sets) or plain (Greek letters); default follows the width
  --json   print the glyphs that the repos of these folders have by now, without a terminal

Cards: arrows move, Enter opens one, Tab picks the set for new repos, D deals it to all again
(asks first), u undoes the last deal (asks first), Esc leaves. On a folder outside git x hides
it, o puts it in the "other" group (asks first) and . shows the hidden ones. Looking saves nothing;
what has a question mark gets a glyph from its next agent, or from you.

Opened: arrows pick a glyph, Tab goes to the letter for narrow screens and back, 0 takes a free
one, Enter saves, Esc changes nothing. On the group a digit takes a folder out and m shows more of
them. Every key on the screen is also a button.
"""

STATUSLINE_HELP = """usage: swd statusline [--mcp N] < payload.json

Feeds Claude Code's statusline JSON (limits, context, cache, tokens, cost) to swd's facts
file and usage ledger. --mcp N is the MCP server count the statusline worked out for its bar
(the payload has none), kept on the agent's record. Reads stdin, prints nothing and always
exits 0, so a statusline script can run it in the background. It never creates an agent.
"""

ESTIMATE_HELP = """usage: swd estimate ID [plan|grade|final]

One progress-estimator checkpoint for an agent: asks the model, stores the result on the
agent's record and refreshes tmux. Run by the hooks and swd emit as a detached child, never by hand in
normal use. Prints nothing and exits 0 whatever happens (nothing due, over the daily cap,
a failed model call); 2 only for a malformed command line.
"""

STATS_HELP = """usage: swd stats [--days N] [--tier nerd|plain] [--width COLS] [--no-colour]

Spend and usage from the ledger: per day, per model, per turn and per active hour, and the
estimator's cap and month total.

  --days N        window of 1 to 31 local days (default 30, the most the ledger keeps)
  --tier          nerd or plain glyphs; default follows the width
  --width COLS    layout width; default the terminal's, else 80
  --no-colour     no escapes (also when output is not a terminal or NO_COLOR is set;
                  --no-color is the same)
"""

DOCTOR_HELP = """usage: swd doctor [--no-colour]

Reads, never writes. Checks that swd is wired in: swd on PATH, the Claude hooks (in
~/.claude/settings.json or through the swarmdeck plugin, never both), the statusline feed, the
pi extension, swarmdeck's tmux setup on the current server, the palette file, the Jira site and old paths left
over from before the rename. Each line says ok, warn, missing or error and, when it is not ok,
the fix. Exit status 1 when anything is missing or in error. The tmux line reads n/a outside
tmux, the jira line off without a site, and the pi line n/a without pi or off without the
extension.

  --no-colour     no escapes (also when output is not a terminal or NO_COLOR is set;
                  --no-color is the same). Otherwise ok is green, warn yellow, missing
                  and error red, in the palette's ok, warn and error roles.
"""

SETUP_HELP = """usage: swd setup claude [--remove]

Wire swarmdeck's hooks into ~/.claude/settings.json: one entry per event, added beside your own
hooks, which stay untouched. The old file is copied to settings.json.swarmdeck-<timestamp>.bak
first. Running it again only takes out entries it no longer needs. --remove takes swarmdeck's
entries out again and nothing else. It refuses while the swarmdeck plugin is enabled, because the
two would both fire (--remove still works then). Exit 1 when it cannot read or write the file.
"""

ALERT_HELP = """usage: swd alert --test [waiting|done|error] [--soft]

Fire a test alert at the pane you run it in, through the same delivery code as a real
one, so you can check what your terminal does. Run it inside tmux.

  waiting|done|error  which alert to fire (default waiting)
  --soft              show the soft status message instead (what you get while looking
                      at the pane); without it the bell and banner always fire, even
                      though you are looking at the pane

The tier toggles alert_bell, alert_banner, alert_osc and alert_soft in swd.conf apply;
the per-state toggles and the master switch do not, so a test always runs.

Bell: sound is whatever your terminal does with a BEL, and the tab is marked in tmux.
Banner: needs a terminal that shows OSC 9 (iTerm2 does; OSC 777 it ignores). tmux only
relays it from a pane that allows passthrough: swd sets allow-passthrough on agent panes,
and for a test in any other pane it switches it on for a moment and puts it back. When
your client views another session than the pane's, the bell and banner go straight to its
terminal and no passthrough is involved. In iTerm2 allow notifications for it in macOS System
Settings > Notifications, and tick Settings > Profiles > Terminal > "Send escape
sequence-generated alerts". Windows Terminal rings the bell only.
"""


class Usage(Exception):
  pass


def fmt_age(secs):
  secs = max(0, int(secs))
  for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
    if secs >= size:
      return "%d%s" % (secs // size, unit)
  return "%ds" % secs


def short_cwd(cwd, width=30):
  if not cwd:
    return "-"
  home = os.path.expanduser("~")
  if cwd == home or cwd.startswith(home + os.sep):
    cwd = "~" + cwd[len(home):]
  if len(cwd) > width:
    cwd = ".../" + "/".join(cwd.rstrip("/").split("/")[-2:])
  return cwd


def _tree(records):
  """(interactive roots, headless roots), each with a 'subagents' list nested."""
  by_parent = {}
  ids = {r["id"] for r in records}
  for r in records:
    if r.get("parent") in ids:
      by_parent.setdefault(r["parent"], []).append(r)

  def node(rec, seen):
    out = dict(rec)
    out["subagents"] = [node(c, seen | {rec["id"]}) for c in by_parent.get(rec["id"], [])
                        if c["id"] not in seen]
    return out

  roots = [r for r in records if r.get("parent") not in ids]
  head = [r for r in roots if state._headless(r)]
  return ([node(r, set()) for r in roots if r not in head], [node(r, set()) for r in head])


def _walk(nodes, depth=0):
  for n in nodes:
    yield depth, n
    for item in _walk(n["subagents"], depth + 1):
      yield item


def _line(depth, rec, st, now, idw):
  where = rec.get("label") if rec.get("headless") else None
  if not where and rec.get("bg") and not rec.get("pane"):
    where = "bg:%s" % rec["bg"]
  if not where:
    where = "%s/%s" % (rec.get("window") or "-", rec.get("pane") or "-")
  age = fmt_age(now - rec.get("state_since", rec.get("ts", now)))
  return "%s%-*s %-10s %4s  %-9s %s" % ("  " * depth, idw, rec["id"], st,
                                        age, where, short_cwd(rec.get("cwd")))


LS_VERSION = 1  # of `ls --json`, see docs/cli.md
FACES_VERSION = 1  # of `faces --json`, the same


def _glyph(rec):
  """{tier: face} as the dashboard draws the agent, or None when its record makes none."""
  from . import faces
  from .ui import glyphs
  try:
    return {tier: faces.of(rec, tier, persist=False) for tier in glyphs.TIERS}
  except Exception:  # one odd record must not fail the listing
    return None


def cmd_ls(args):
  as_json = False
  for a in args:
    if a == "--json":
      as_json = True
    else:
      raise Usage("ls takes only --json")
  records = shown.visible(emit.live(store.load_all()))
  agents, headless = _tree(records)
  records = shown.shown(records)
  if as_json:
    for node in agents + headless:
      glyph = _glyph(node)
      if glyph:
        node["glyph"] = glyph
    json.dump({"version": LS_VERSION, "agents": agents, "headless": headless,
               "rollup": state.global_rollup(records)}, sys.stdout)
    sys.stdout.write("\n")
    return 0
  now = time.time()
  rows = [(d, n) for grp in (agents, headless) for d, n in _walk(grp)]
  idw = max([len(n["id"]) + 2 * d for d, n in rows] + [1])
  # a top-level agent as the tabs and the dashboard show it, a subagent as it is
  eff = {top["id"]: state.effective_state(top, subs) for top, subs in state._families(records)}
  line = lambda d, n: _line(d, n, eff.get(n["id"], n["state"]), now, idw - 2 * d)
  out = [line(d, n) for d, n in _walk(agents)]
  if headless:
    out.append("headless:")
    out += [line(d, n) for d, n in _walk(headless)]
  if out:
    sys.stdout.write("\n".join(out) + "\n")
  return 0


def _descendants(records, root_id):
  out, todo = {root_id}, [root_id]
  while todo:
    cur = todo.pop()
    for r in records:
      if r.get("parent") == cur and r["id"] not in out:
        out.add(r["id"])
        todo.append(r["id"])
  return out


def cmd_clear(args):
  if args == ["--all"]:
    ids = [r["id"] for r in store.load_all()]
  elif len(args) == 1 and not args[0].startswith("--"):
    ids = _descendants(store.load_all(), args[0])
  else:
    raise Usage("clear needs an id or --all")
  for i in ids:
    store.update(i, lambda cur: None)
  emit.safe_publish()
  return 0


def _pid_alive(pid):
  """True, False, or None when the pid cannot be probed (unknown, not dead)."""
  try:
    os.kill(pid, 0)
  except ProcessLookupError:
    return False
  except (OverflowError, ValueError, TypeError):
    return None
  except OSError:
    return True
  return True


TICK_GAP = 1.0  # seconds; SWD_TICK_GAP overrides (0 turns the debounce off, max 10)
MAX_TICK_GAP = 10.0


def _tick_gap():
  try:
    gap = float(os.environ.get("SWD_TICK_GAP", TICK_GAP))
  except ValueError:
    return TICK_GAP
  return min(MAX_TICK_GAP, max(0.0, gap)) if math.isfinite(gap) else TICK_GAP


def _in_tmux():
  return bool(os.environ.get("TMUX") or os.environ.get("SWD_TMUX_SOCKET"))


def _tick_work():
  now = time.time()
  f = reap.facts()
  reap.drop(state.plan_reap(f.records, alive_pids=f.alive, live_panes=f.panes, old_server=f.old), f.records)
  if f.table:
    from . import tabname
    for h, mine, procs in f.looks:
      h.settle(mine, f.table, procs, now)
    tabname.sweep(f.table)
  shown.prune(store.load_all())
  for i in state.purge_gone(store.load_all(), now):
    store.update(i, lambda cur: None if cur and state.purge_gone([cur], now) else cur)
  store.sweep_tmp()
  store.sweep_locks()
  _sweep_estimator()
  alerts = {}
  for r in emit.live(store.load_all()):
    if state.derive_quiet(r, now) is not r:
      store.update(r["id"], emit.stage_alert(
        lambda cur: state.derive_quiet(cur, now) if cur else None, alerts))
  emit.release_held(now, alerts)
  emit.deliver_alerts(alerts)
  emit.safe_publish()


SPAWN_STALE = 60  # seconds; the estimator's own throttle is 20


def _sweep_estimator():
  """Remove the estimator's lock and spawn-marker files of agents whose record is gone, and
  spawn markers older than SPAWN_STALE. A lock is only unlinked while we hold it."""
  d = os.path.join(store.state_root(), "estimator")
  try:
    names = os.listdir(d)
  except OSError:
    return
  agents = store.agents_dir()
  cutoff = time.time() - SPAWN_STALE
  for name in names:
    stem, dot, kind = name.rpartition(".")
    if not stem or kind not in ("lock", "spawn"):
      continue
    p = os.path.join(d, name)
    gone = not os.path.exists(os.path.join(agents, stem + ".json"))
    try:
      if kind == "spawn":
        if gone or os.stat(p).st_mtime < cutoff:
          os.unlink(p)
      elif gone:
        fd = os.open(p, os.O_RDWR)
        try:
          fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
          os.unlink(p)
        finally:
          os.close(fd)
    except OSError:
      pass


def _age(stamp):
  """Seconds since the last run, or None when unknown or from the future (clock stepped
  back)."""
  try:
    with open(stamp, "r") as f:
      delta = time.time() - float(f.read())
  except (OSError, ValueError):
    return None
  return delta if delta >= 0 else None


def _touch(path):
  os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))


def _write_private(path, text):
  """Write `text` to `path` as 0600, like the other state files."""
  with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
    os.fchmod(f.fileno(), 0o600)  # one an older swd made 644 is put right too
    f.write(text)


def _tick_gated(root, fd, gap):
  """Closing a session fires one tick per window. A request is a `pending` file made
  before the lock is tried; the tick holding the lock clears it as it starts, so a
  request that finds the lock busy is either covered by that run or picked up by its
  one re-run. A request that finds a run finished less than `gap` seconds ago lets go
  of the lock and sleeps out the gap; if `pending` is still there afterwards nobody ran
  for it, so it runs. At most one wait and two runs."""
  pending = os.path.join(root, ".tick.pending")
  stamp = os.path.join(root, ".tick.stamp")
  waited = False
  ran = 0
  for turn in range(3):
    try:
      fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
      if e.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
        return
      _tick_work()  # cannot lock here: no coalescing, but still a tick
      return
    try:
      age = _age(stamp) if turn == 0 and gap else None
      if age is not None and age < gap:
        wait = gap - age
      else:
        wait = None
        if waited and not os.path.exists(pending):
          return  # a tick ran after our request
        try:
          os.unlink(pending)
        except OSError:
          pass
        _tick_work()
        ran += 1
        try:
          _write_private(stamp, repr(time.time()))
        except OSError:
          pass
    finally:
      fcntl.flock(fd, fcntl.LOCK_UN)
    if wait is not None:
      time.sleep(wait)
      waited = True
      continue
    if ran >= 2 or not os.path.exists(pending):
      return


def cmd_tick(args):
  if args:
    raise Usage("tick takes no arguments")
  try:
    store._ensure_dir()
    root = store.state_root()
    fd = os.open(os.path.join(root, ".tick.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
      # the request comes before the lock attempt (see _tick_gated)
      _touch(os.path.join(root, ".tick.pending"))
    except OSError:
      os.close(fd)
      raise
  except OSError:
    # no writable state root: no coalescing, but the tick still matters
    _tick_work()
    return 0
  try:
    _tick_gated(root, fd, _tick_gap())
  finally:
    os.close(fd)
  return 0


def cmd_seen(args):
  if len(args) != 2 or args[0] != "--pane" or not args[1]:
    raise Usage("seen needs --pane PANE")
  now = time.time()
  changed = False
  for r in emit.live(store.load_all()):
    if r.get("pane") == args[1]:
      changed = emit.apply({"id": r["id"], "event": "seen", "ts": now}) or changed
  if changed:
    emit.safe_publish()
  return 0


_ALERT_STATES = ("waiting", "done", "error")
_PANE_ID = re.compile(r"%[0-9]+\Z")


def cmd_alert(args):
  if args[:1] in (["-h"], ["--help"]):
    sys.stdout.write(ALERT_HELP)
    return 0
  if args[:1] != ["--test"]:
    raise Usage("alert needs --test (see swd alert --help)")
  st, soft = None, False
  for a in args[1:]:
    if a == "--soft" and not soft:
      soft = True
    elif a in _ALERT_STATES and st is None:
      st = a
    else:
      raise Usage("unexpected argument %r" % a)
  st = st or "waiting"
  pane = os.environ.get("TMUX_PANE") or ""
  if not _in_tmux() or not _PANE_ID.match(pane):
    sys.stderr.write("swd alert: run this inside a tmux pane (no tmux or $TMUX_PANE here)\n")
    return 1
  from . import alert, config, tmuxio
  settings = config.load()
  if soft:
    settings = config.Settings(dict(settings.raw, alert_soft="1"))
  now = time.time()
  test = alert.Alert("swd-test", st, alert._repo({"cwd": os.getcwd()}), None, pane, now,
                     None, {"state": st, "since": now})
  focus = tmuxio.passthrough_state(pane)[1]
  res = tmuxio.deliver(test, settings, looking=soft, persist_face=False,
                       restore_passthrough=True)
  if res["error"] and not res["actions"]:
    if res["error"].startswith("tmux cannot see pane"):
      # a popup's $TMUX_PANE is a pseudo pane the server does not list
      res["error"] += " (in a popup? run this from a normal pane)"
    sys.stderr.write("swd alert: %s\n" % res["error"])
    return 1
  where = res["client"] or "no client attached"
  out = ["alert test: %s at %s (%s)" % (st, pane, where)]
  if res["route"] == "client":
    out.append("  route: client tty %s (client is on session %s, the pane is in %s)"
               % (res["client_tty"], res["client_session"], res["session"]))
  else:
    out.append("  route: pane tty (tmux relays it to the client)")
  for name, went in res["actions"]:
    out.append("  %s %s" % (name, "sent" if went else "FAILED"))
  if not soft:
    for tier in ("bell", "banner"):
      if not settings.get_bool("alert_" + tier):
        out.append("  %s off (alert_%s=0)" % (tier, tier))
  if res["passthrough"] == "skipped":
    out.append("  banner: not sent, could not read this pane's allow-passthrough (run it again)")
  if any(n == "banner" for n, _ in res["actions"]):
    out.append("  banner: OSC %s, %d passthrough layer%s" % (
      (settings.get_str("alert_osc") or "9"), 2 if alert.nested(res["termname"]) else 1,
      "s" if alert.nested(res["termname"]) else ""))
  if focus != "on":
    out.append("  warning: focus-events is %s, so soft-while-looking cannot tell when "
               "you look away (set -g focus-events on)" % (focus or "unreadable"))
  sys.stdout.write("\n".join(out) + "\n")
  return 0 if res["ok"] else 1


def cmd_estimate(args):
  if not 1 <= len(args) <= 2 or not args[0] or args[0].startswith("-") \
      or (len(args) == 2 and args[1] not in ("plan", "grade", "final")):
    raise Usage("estimate needs ID and optionally plan, grade or final")
  try:
    from . import estimator
    if estimator.run(args[0], args[1] if len(args) == 2 else None) in ("ok", "failed"):
      emit.safe_publish()
  except Exception:
    pass
  return 0


def cmd_prtitle(args):
  """Detached child of the statusline feed: the PR title's Jira keys onto the record."""
  if len(args) != 1 or not args[0] or args[0].startswith("-"):
    raise Usage("prtitle needs ID")
  try:
    from . import prinfo
    return prinfo.run(args[0])
  except Exception:
    return 1


def cmd_stop_confirmed(args):
  if args:
    raise Usage("stop-confirmed takes no arguments; stop a session with `s` in the dashboard")
  from . import stopper
  return stopper.run()


def cmd_dash(args):
  from .ui import app
  return app.main(args)


def cmd_faces(args):
  if args[:1] == ["--json"]:
    return _faces_json(args[1:])
  from .ui import picker
  return picker.main(args)


def _faces_json(dirs):
  if any(d.startswith("-") for d in dirs):
    raise Usage("faces --json takes only folders")
  from . import faces, gitinfo
  has = faces.saved()
  names = {d: gitinfo.on_disk(d)["repo"] for d in dirs}
  json.dump({"version": FACES_VERSION, "faces": {d: has[name] for d, name in names.items() if has.get(name)}}, sys.stdout)
  sys.stdout.write("\n")
  return 0


def _on_tty():
  try:
    return os.isatty(0) and os.isatty(1)
  except (OSError, ValueError):
    return False


def _want_colour(asked):
  """Escapes only when asked, stdout is a terminal and NO_COLOR is unset or empty."""
  isatty = getattr(sys.stdout, "isatty", lambda: False)()
  return bool(asked and isatty and not os.environ.get("NO_COLOR"))


def _int_arg(name, args, lo, hi=None):
  if not args:
    raise Usage("%s needs a number" % name)
  v = args.pop(0)
  if not re.match(r"[0-9]{1,9}\Z", v, re.ASCII) or int(v) < lo or (hi and int(v) > hi):
    raise Usage("%s takes a whole number from %d%s, got %r"
                % (name, lo, " to %d" % hi if hi else " up", v))
  return int(v)


def cmd_stats(args):
  import shutil
  days, tier, width, colour = 30, None, None, True
  args = list(args)
  while args:
    a = args.pop(0)
    if a == "--days":
      days = _int_arg(a, args, 1, 31)
    elif a == "--width":
      width = _int_arg(a, args, 1)
    elif a == "--tier":
      tier = args.pop(0) if args else None
      if tier not in ("nerd", "plain"):
        raise Usage("--tier takes nerd or plain, got %r" % (tier,))
    elif a in ("--no-colour", "--no-color"):
      colour = False
    else:
      raise Usage("unexpected argument %r" % a)
  from . import config, ledger, stats
  from .ui import glyphs
  if width is None:
    width = shutil.get_terminal_size((80, 24)).columns
  tier = tier or glyphs.tier_for_width(width)
  colour = _want_colour(colour)
  summary = ledger.summary(days, cap=config.load().get_float("estimator_cap"))
  sys.stdout.write("\n".join(stats.render(summary, width, tier, colour)) + "\n")
  return 0


# key -> (what it takes, check(value) -> stored text or None). Every key in config.DEFAULTS
# has a rule (test_cli_wiring pins it).
def _rule_bool(v):
  from . import config
  low = v.strip().lower()
  return "1" if low in config._TRUE else "0" if low in config._FALSE else None


def _rule_int(lo):
  return lambda v: v.strip() if re.match(r"[0-9]{1,9}\Z", v.strip(), re.ASCII) \
    and int(v) >= lo else None


def _rule_float(v):
  return v.strip() if re.match(r"[0-9]{1,9}(\.[0-9]{1,9})?\Z", v.strip(), re.ASCII) else None


def _rule_osc(v):
  return v.strip().lower() if v.strip().lower() in ("9", "777", "both") else None


def _rule_model(v):
  return v.strip() if re.match(r"[A-Za-z0-9][A-Za-z0-9._:/+-]*\Z", v.strip(), re.ASCII) else None


def _rule_model_pi(v):
  from .estimator import MODEL_OK  # one that it does not take would fail every call
  return v.strip() if MODEL_OK.match(v.strip()) else None


def _rule_palette(v):
  return v.strip() if "\n" not in v and "\r" not in v else None


def _rule_jira_projects(v):
  items = [x.strip() for x in v.split(",") if x.strip()]
  if "\n" in v or "\r" in v or not all(re.match(r"[A-Za-z][A-Za-z0-9_]*\Z", x, re.ASCII)
                                         for x in items):
    return None
  return ",".join(items)


def _rule_jira_url(v):
  from . import links
  return v.strip() if not v.strip() or links.jira_base(v.strip()) else None


_BOOL = ("1/0, on/off, yes/no or true/false", _rule_bool)
_SETTING_RULES = {
  "alerts": _BOOL, "alert_waiting": _BOOL, "alert_done": _BOOL, "alert_error": _BOOL,
  "alert_quiet": _BOOL, "alert_subagents": _BOOL, "alert_soft": _BOOL, "alert_banner": _BOOL,
  "alert_bell": _BOOL, "estimator": _BOOL,
  "alert_done_min": ("a whole number of seconds, 0 or more", _rule_int(0)),
  "alert_max_age": ("a whole number of seconds, 0 or more", _rule_int(0)),
  "alert_osc": ("9, 777 or both", _rule_osc),
  "estimator_cap": ("a USD amount per day, 0 or more, like 0.05", _rule_float),
  "estimator_model": ("a model alias such as haiku", _rule_model),
  "estimator_model_pi": ("a pi model such as openrouter/deepseek/deepseek-v4.1-flash", _rule_model_pi),
  "estimator_ticks": ("a whole number of tool calls, 1 or more", _rule_int(1)),
  "estimator_minutes": ("a whole number of minutes, 1 or more", _rule_int(1)),
  "palette": ("a path to a palette file, empty for the built-in one", _rule_palette),
  "jira_projects": ("a comma list of Jira project keys like AB,CD, empty for any key",
                    _rule_jira_projects),
  "jira_url": ("the address of your Jira site, like https://<your-site>.atlassian.net, empty for no"
               " links", _rule_jira_url),
}


def _config_help():
  rows = ["  %-18s %s (default %s)" % (k, _SETTING_RULES[k][0], d)
          for k, d in config_defaults().items()]
  return ("usage: swd config get KEY | set KEY VALUE | list\n\n"
          "Read or change settings in %s.\n"
          "Values are checked; `set` writes the file the dashboard also writes.\n\n%s\n"
          % (config_path(), "\n".join(rows)))


def config_defaults():
  from . import config
  return config.DEFAULTS


def config_path():
  from . import config
  return config.path()


def _setting_key(args):
  from . import config
  key = args[0].strip().lower()
  if key not in config.DEFAULTS:
    raise Usage("unknown setting %r (see swd config list)" % key)
  return key


def cmd_config(args):
  from . import config
  if not args or args[0] not in ("get", "set", "list"):
    raise Usage("config needs get KEY, set KEY VALUE or list")
  verb, rest = args[0], args[1:]
  if verb == "list":
    if rest:
      raise Usage("config list takes no arguments")
    raw = config.load().raw
    out = []
    for key, default in config.DEFAULTS.items():
      val = raw.get(key, default)
      out.append("%s=%s" % (key, val) + ("  (default: %s)" % default if val != default else ""))
    out += ["%s=%s  (unknown setting)" % (k, v) for k, v in raw.items()
            if k not in config.DEFAULTS]
    sys.stdout.write("\n".join(out) + "\n")
    return 0
  if verb == "get":
    if len(rest) != 1:
      raise Usage("config get needs one KEY")
    sys.stdout.write(config.load().get_str(_setting_key(rest)) + "\n")
    return 0
  if len(rest) != 2:
    raise Usage("config set needs KEY and VALUE")
  key = _setting_key(rest)
  takes, check = _SETTING_RULES[key]
  stored = check(rest[1])
  if stored is None:
    raise Usage("%s takes %s, got %r" % (key, takes, rest[1]))
  config.set(key, stored)
  sys.stdout.write("%s=%s\n" % (key, stored))
  return 0


# ---------- doctor ----------

def _tmux_out(args):
  """stdout of a read-only tmux call on the current server, None outside tmux or on failure."""
  from . import tmuxio
  p = tmuxio._tmux(list(args))
  return p.stdout if p is not None and p.returncode == 0 else None


def _home(*parts):
  return os.path.join(os.path.expanduser("~"), *parts)


def _read_text(path):
  with open(path, "r", encoding="utf-8", errors="replace") as f:
    return f.read()


def _check_launcher():
  import shutil
  found = shutil.which("swd")
  if found:
    return "ok", found, None
  return "missing", "swd is not on PATH", "run install.sh, or link bin/swd into a folder on PATH"


def _command_has(entry, name):
  pat = re.compile(r"\bswd[\"']?\s+hook\s+claude\s+%s(?![A-Za-z])" % re.escape(name))
  for h in entry.get("hooks") or [] if isinstance(entry, dict) else []:
    if isinstance(h, dict) and isinstance(h.get("command"), str) and pat.search(h["command"]):
      return True
  return False


def _settings():
  """~/.claude/settings.json as a dict; raises OSError or ValueError when unreadable."""
  data = json.loads(_read_text(_home(".claude", "settings.json")))
  if not isinstance(data, dict):
    raise ValueError("not a JSON object")
  return data


def _plugin_enabled(data):
  plugins = data.get("enabledPlugins")
  return isinstance(plugins, dict) and any(
    isinstance(k, str) and k.split("@")[0] == "swarmdeck" and v is True
    for k, v in plugins.items())


def _check_hooks():
  path = _home(".claude", "settings.json")
  fix = ("run `swd setup claude`, or install the swarmdeck plugin "
         "(/plugin install swarmdeck --marketplace WernerVdM97/swarmdeck)")
  try:
    data = _settings()
  except (OSError, ValueError) as e:
    return "missing", "cannot read %s (%s)" % (path, (str(e).splitlines() or ["?"])[0]), fix
  hooks = data.get("hooks")
  hooks = hooks if isinstance(hooks, dict) else {}

  def wired(name):
    entries = hooks.get(name)
    return isinstance(entries, list) and any(_command_has(e, name) for e in entries)

  need = sorted(hook_claude.KNOWN - {"Interrupt"})
  lost = [n for n in need if not wired(n)]
  plugin = _plugin_enabled(data)
  if plugin and any(wired(n) for n in need + ["Interrupt"]):
    return ("error", "the swarmdeck plugin and hooks in %s are both on, so every event fires twice" % path,
            "run `swd setup claude --remove`, or disable the plugin")
  if plugin:
    return "ok", "swarmdeck plugin enabled", None
  note = "Interrupt %s (optional, Claude 2.1.335+)" % ("present" if wired("Interrupt") else "absent")
  if lost:
    return "missing", "%d of %d events, missing %s; %s" % (
      len(need) - len(lost), len(need), ", ".join(lost), note), fix
  return "ok", "%d events in settings; %s" % (len(need), note), None


def _status_scripts(command):
  """Files a statusLine command runs: any word of it that is a readable file."""
  import shlex
  try:
    words = shlex.split(command)
  except ValueError:
    words = command.split()
  out = []
  for w in words:
    w = os.path.expandvars(os.path.expanduser(w))
    if os.path.isfile(w):
      out.append(w)
  return out


def _feeds_swd(text):
  return bool(re.search(r"\bswd\s+statusline\b", text) or re.search(r"\bnocap\b", text))


def _check_statusline():
  path = _home(".claude", "settings.json")
  fix = ("pipe the statusline JSON to `swd statusline` from your statusLine command "
         "(see docs/claude.md), or use nocap")
  try:
    line = _settings().get("statusLine")
  except (OSError, ValueError) as e:
    return "missing", "cannot read %s (%s)" % (path, (str(e).splitlines() or ["?"])[0]), fix
  command = line.get("command") if isinstance(line, dict) else None
  if not isinstance(command, str) or not command.strip():
    return "missing", "%s has no statusLine command" % path, fix
  if _feeds_swd(command):
    return "ok", "statusLine feeds swd statusline", None
  for script in _status_scripts(command):
    try:
      text = _read_text(script)
    except OSError:
      continue
    if _feeds_swd(text):
      return "ok", "%s feeds swd statusline" % script, None
  return "missing", "the statusLine command does not call swd statusline", fix


def _check_tmux():
  pick = _tmux_out(["show", "-gqv", "@swd_pill_pick"])
  keys = _tmux_out(["list-keys", "-T", "prefix"])
  if pick is None or keys is None:
    return "n/a", "not inside tmux (run swd doctor in a tmux pane)", None
  lost = []
  if not pick.strip():
    lost.append("@swd_pill_pick")
  if not any(re.match(r"bind-key\s+(-\S+\s+)*-T prefix\s+a\s", l) and "swd dash" in l
             for l in keys.splitlines()):
    lost.append("prefix a popup")
  if lost:
    return "missing", "this server lacks %s" % ", ".join(lost), "load swarmdeck.tmux (docs/tmux.md), then reload with tmux source-file ~/.tmux.conf"
  return "ok", "swd options and prefix a are on this server", None


def _palette_origin(origin, path):
  """With the name of the theme when huemax decides."""
  if path and origin.endswith("huemax theme"):
    origin += ", " + os.path.basename(os.path.dirname(os.path.realpath(path)))
  return origin


PI_PACKAGE = "swarmdeck-pi"  # the name in integrations/pi/package.json


def _is_pi_adapter(entry, agent_dir):
  """Whether an entry of pi's settings (`packages`, `extensions`) is swarmdeck's folder."""
  if isinstance(entry, dict):
    if entry.get("extensions") == []:
      return False
    entry = entry.get("source")
  if not isinstance(entry, str) or entry.startswith(("npm:", "git:", "-", "!")) or "://" in entry:
    return False
  # normpath: pi resolves ".." lexically, not through a symlinked ~/.pi
  path = os.path.normpath(os.path.join(agent_dir, os.path.expanduser(entry.lstrip("+"))))
  if os.path.isfile(path):
    path = os.path.dirname(path)
  try:
    return json.loads(_read_text(os.path.join(path, "package.json"))).get("name") == PI_PACKAGE
  except (OSError, ValueError, AttributeError):
    return False


def _pi_adapter():
  """The folder to install: under `current` when there is one, so that updates keep it."""
  data = os.environ.get("XDG_DATA_HOME") or _home(".local", "share")
  current = os.path.join(data, "swarmdeck", "current", "integrations", "pi")
  if os.path.isdir(current):
    return current
  root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
  return os.path.join(root, "integrations", "pi")


def _check_pi():
  import shutil
  if not shutil.which("pi"):
    return "n/a", "pi is not on PATH", None
  agent_dir = os.path.expanduser(os.environ.get("PI_CODING_AGENT_DIR") or _home(".pi", "agent"))
  try:
    data = json.loads(_read_text(os.path.join(agent_dir, "settings.json")))
  except (OSError, ValueError):
    data = {}
  data = data if isinstance(data, dict) else {}
  for key in ("packages", "extensions"):
    entries = data.get(key)
    if isinstance(entries, list) and any(_is_pi_adapter(e, agent_dir) for e in entries):
      return "ok", "pi extension listed in %s" % os.path.join(agent_dir, "settings.json"), None
  import shlex
  return "off", "pi sessions are not shown; to show them: pi install %s" % shlex.quote(_pi_adapter()), None


def _check_palette():
  from . import palette
  origin, path = palette.source()
  lost = palette.lost_own()
  if lost:
    used = "built-in Catppuccin Mocha"
    if path and not palette.is_catppuccin():
      used = "%s: %s (%s)" % (_palette_origin(origin, path), path, palette.mode())
    name = os.path.basename(os.path.dirname(os.path.realpath(lost)))
    return ("warn", "%s, cannot be read: %s; in use: %s" % (_palette_origin(palette.OWN, lost), lost, used),
            "huemax set %s --app swarmdeck writes it again, huemax unset swarmdeck drops it" % name)
  if path and palette.is_catppuccin():
    return ("warn", "not used: %s has Catppuccin's colour names" % path,
            "huemax reads those, make it a theme: " + palette.HUEMAX_DOCS)
  where = "%s: %s (%s)" % (_palette_origin(origin, path), path, palette.mode())
  if path and palette.unknown():
    return ("warn", "%s, unknown names: %s" % (where, ", ".join(palette.unknown())),
            "take them out, or use the names in docs/configuration.md")
  if origin == palette.OWN:
    where += "; tabs and tile use " + _palette_origin(*palette.source(dashboard=False))
  if path:
    return "ok", where, None
  asked = os.environ.get("SWD_PALETTE")
  if not asked:
    try:
      from . import config
      asked = config.load().get_str("palette")
    except Exception:
      asked = None
  if asked:
    return ("missing", "%s is not a readable file" % asked,
            "fix the path, or unset it for the current huemax theme or the built-in Catppuccin Mocha")
  return "ok", "built-in Catppuccin Mocha", None


def _check_jira():
  from . import config, links
  site = config.load().get_str("jira_url")
  how = "swd config set jira_url 'https://<your-site>.atlassian.net'"
  if not site:
    return "off", "keys will not be links; to make them so: %s" % how, None
  base = links.jira_base(site)
  return ("ok", base, None) if base else ("warn", "jira_url is no web address, so keys are not links", how)


def _check_settings():
  from . import config
  bad = config.unknown_keys()
  if not bad:
    return "ok", "no unknown keys in %s" % config.path(), None
  return ("warn", "unknown keys in %s: %s" % (
            config.path(), ", ".join("%s (line %d)" % (k, n) for n, k in bad)),
          "check the spelling against `swd config list`, or delete the line")


def _check_paths():
  from . import migrate
  old = migrate.leftovers()
  if not old:
    return "ok", "no old paths left over", None
  return ("warn", "old paths still present: %s" % ", ".join(old),
          "the new paths are in use; the old ones are safe to delete once the old swd is gone")


INTEGRATION_HELP = """usage: swd integration (onebar | nocap)

onebar  print swarmdeck's tile for tmux-onebar on stdout (save it as swd.tile). The tile shows
        the roll-up state and the counts per state, and runs `swd tick` as its job.
nocap   print swarmdeck's segment for the nocap statusline (save it as
        ~/.local/share/nocap/segments/swd.sh). It reads the roll-up file swd keeps up to date
        and works outside tmux; list `swd` in nocap's `right=` if you set that list yourself.
"""


def cmd_integration(args):
  if args in (["-h"], ["--help"]):
    sys.stdout.write(INTEGRATION_HELP)
    return 0
  if args not in (["onebar"], ["nocap"]):
    raise Usage("integration needs a target: onebar or nocap")
  from . import integration
  sys.stdout.write(integration.onebar_tile() if args == ["onebar"] else integration.nocap_segment())
  return 0


def cmd_setup(args):
  if args[:1] != ["claude"]:
    raise Usage("setup needs a target: claude")
  rest = args[1:]
  if rest in (["-h"], ["--help"]):
    sys.stdout.write(SETUP_HELP)
    return 0
  if rest not in ([], ["--remove"]):
    raise Usage("setup claude takes only --remove, got %s" % " ".join(map(repr, rest)))
  from . import setup_claude
  try:
    lines = setup_claude.run(remove=bool(rest))
  except setup_claude.SetupError as e:
    sys.stderr.write("swd setup: %s\n" % e)
    return 1
  sys.stdout.write("\n".join(lines) + "\n")
  return 0


# status -> palette role; anything else stays plain
_DOCTOR_ROLES = {"ok": "ok", "warn": "warn", "missing": "error", "error": "error", "n/a": "muted",
                 "off": "muted"}


def _doctor_row(name, status, detail, fix, colour):
  word, label = status, "fix:"
  if colour:
    from . import palette
    role = _DOCTOR_ROLES.get(status)
    # pad the plain word so the escapes do not shift the detail column
    if role:
      word = palette.fg(role) + status + palette.RESET + " " * max(0, 8 - len(status))
    label = palette.fg("muted") + label + palette.RESET
  row = "%-10s %-8s %s" % (name, word, detail)
  return row + ("\n%-19s %s %s" % ("", label, fix) if fix else "")


def cmd_doctor(args):
  if args not in ([], ["--no-colour"], ["--no-color"]):
    raise Usage("doctor takes only --no-colour, got %s" % " ".join(map(repr, args)))
  colour = _want_colour(not args)
  rows, bad = [], False
  for name, check in (("launcher", _check_launcher), ("hooks", _check_hooks),
                      ("statusline", _check_statusline), ("pi", _check_pi), ("tmux", _check_tmux),
                      ("palette", _check_palette), ("jira", _check_jira),
                      ("settings", _check_settings), ("paths", _check_paths)):
    try:
      status, detail, fix = check()
    except Exception as e:
      status, detail, fix = "missing", "check failed: %s" % (
        (str(e).splitlines() or [type(e).__name__])[0]), None
    bad = bad or status in ("missing", "error")
    rows.append(_doctor_row(name, status, detail, fix, colour))
  sys.stdout.write("\n".join(rows) + "\n")
  return 1 if bad else 0


_COMMANDS = {"ls": cmd_ls, "clear": cmd_clear, "tick": cmd_tick, "seen": cmd_seen,
             "alert": cmd_alert, "dash": cmd_dash, "faces": cmd_faces, "estimate": cmd_estimate, "stats": cmd_stats,
             "config": cmd_config, "doctor": cmd_doctor, "prtitle": cmd_prtitle,
             "setup": cmd_setup, "integration": cmd_integration, "stop-confirmed": cmd_stop_confirmed}
_HELP = {"dash": DASH_HELP, "faces": FACES_HELP, "estimate": ESTIMATE_HELP, "statusline": STATUSLINE_HELP,
         "stats": STATS_HELP, "doctor": DOCTOR_HELP, "setup": SETUP_HELP,
         "integration": INTEGRATION_HELP}


def main(argv=None):
  if argv is None:  # console-script entry
    argv = sys.argv[1:]
  if argv[:1] in (["--version"], ["-V"]) and len(argv) == 1:
    sys.stdout.write("swarmdeck %s\n" % __version__)
    return 0
  try:
    from . import migrate
    migrate.run()
  except Exception:
    pass
  if argv[:1] == ["hook"]:
    # a hook never fails, prints or blocks: it takes no part in the error handling below
    return hook_claude.run(argv[1:], sys.stdin)
  if argv[:1] == ["statusline"] and argv[1:] not in (["-h"], ["--help"]):
    # the same: silent, exit 0, and no import of anything the feed does not need
    try:
      from . import statusfeed
      return statusfeed.run(sys.stdin, argv[1:])
    except Exception:
      return 0
  if not argv and _on_tty():
    argv = ["dash"]
  if argv[:1] == ["config"] and argv[1:] in (["-h"], ["--help"]):
    sys.stdout.write(_config_help())
    return 0
  if argv[:1] and argv[0] in _HELP and argv[1:] in (["-h"], ["--help"]):
    sys.stdout.write(_HELP[argv[0]])
    return 0
  if not argv or argv[0] in ("-h", "--help"):
    (sys.stdout if argv else sys.stderr).write(USAGE + "\n")
    return 0 if argv else 2
  if argv[0] == "emit":
    def fn(args):
      return emit.run(args, sys.stdin)
  else:
    fn = _COMMANDS.get(argv[0])
  if fn is None:
    sys.stderr.write(USAGE + "\n")
    return 2
  try:
    return fn(argv[1:])
  except Usage as e:
    sys.stderr.write("swd %s: %s\n%s\n" % (argv[0], e, USAGE))
    return 2
  except Exception as e:
    sys.stderr.write("swd %s: %s\n" % (argv[0], (str(e).splitlines() or [type(e).__name__])[0]))
    return 1
