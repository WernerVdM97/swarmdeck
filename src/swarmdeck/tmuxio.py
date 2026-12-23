"""Publish agent facts and pre-rendered strings to tmux, in a few chained calls.

Options written (the render store; .tmux.conf formats only pick a variant):
  pane    @swd_id @swd_state @swd_since @swd_progress @swd_estimate @swd_cwd @swd_label
          allow-passthrough all, only on a pane that carries @swd_id (see _build)
  window  @swd_win_nf @swd_win_plain   (windows without an interactive agent: unset)
          @onebar_tab_icon @onebar_tab_icon_plain @onebar_tab_note, only while tmux-onebar is
          loaded (@onebar_version set); never @onebar_tab_text, which belongs to a tab-naming tool
  global  @swd_pill_nf @swd_pill_plain ("" when there is nothing to show)
          @swd_tile_state @swd_tile_text  (the onebar tile: roll-up state, counts; "" likewise)

The server is $TMUX's, or SWD_TMUX_SOCKET (a -L name, or a path for -S) so tests can
target a throwaway server. Nothing here raises: outside tmux, with tmux missing or the
server gone, publish does nothing and live_panes returns None.

Change-only: the scan reads the values tmux already holds, so only what differs is written
and `refresh-client -S` (which re-runs every #() job) goes out only after a write. A publish
with no change is one tmux call.

Writes go out as chains of at most CHUNK bytes and MAX_ARGS arguments (tmux 3.7 refuses a
command line past ~16 KB or ~1000 arguments), the global pill first. tmux stops a chain at its first failing command, so a chunk that
fails (a pane or client vanished since the scan) triggers one rescan and a retry of
whatever was not yet applied.
"""
import os
import subprocess
import time

from swarmdeck import alert as alert_mod, render_tmux, state

TIMEOUT = 1
BUDGET = 0.2     # seconds one delivery may take in all
CALL_MAX = 0.15  # and any one tmux call within it
CHUNK = 12000
MAX_ARGS = 800
FACT_MAX = 120
PANE_OPTS = ("@swd_id", "@swd_state", "@swd_since", "@swd_progress", "@swd_estimate",
             "@swd_cwd", "@swd_label")
WIN_OPTS = ("@swd_win_nf", "@swd_win_plain")
TAB_OPTS = ("@onebar_tab_icon", "@onebar_tab_icon_plain", "@onebar_tab_note")
WIN_ALL = WIN_OPTS + TAB_OPTS
ONEBAR = "@onebar_version"
PILL_OPTS = ("@swd_pill_nf", "@swd_pill_plain")
TILE_OPTS = ("@swd_tile_state", "@swd_tile_text")
GLOBAL_OPTS = PILL_OPTS + TILE_OPTS

RS = "\x1e"
US = "\x1f"
UNKNOWN = "\x00"
# One record per pane: ids, then the values tmux holds. The window and global options
# resolve through the pane's own lookup. Values may hold newlines, hence RS/US separators.
PASSTHROUGH = "allow-passthrough"
# the pane's effective value: set on the pane, else inherited
_HELD = PANE_OPTS + WIN_ALL + GLOBAL_OPTS + (ONEBAR, PASSTHROUGH)
_SCAN = ["list-panes", "-a", "-F",
         RS + US.join(["P", "#{pane_id}", "#{window_id}"] + ["#{%s}" % o for o in _HELD]),
         ";", "list-clients", "-F", RS + "C" + US + "#{client_name}"]


def _socket_args():
  """tmux's server selection args; None when there is no server to talk to."""
  sock = os.environ.get("SWD_TMUX_SOCKET")
  if sock:
    return ["-S", sock] if "/" in sock else ["-L", sock]
  return [] if os.environ.get("TMUX") else None


def server_socket(env=None):
  """Path of the server in play ($SWD_TMUX_SOCKET first, as for the calls), else the first
  field of $TMUX; None outside tmux. A -L name resolves the way tmux does, so records
  stamped by different shells compare equal."""
  env = os.environ if env is None else env
  sock = env.get("SWD_TMUX_SOCKET")
  if sock:
    if "/" not in sock:
      sock = os.path.join(env.get("TMUX_TMPDIR") or "/tmp", "tmux-%d" % os.getuid(), sock)
    return os.path.realpath(sock)
  value = env.get("TMUX")
  if not value:
    return None
  return value.rsplit(",", 2)[0] if value.count(",") >= 2 else value.split(",")[0]


def server_pid(env=None):
  """The tmux server's pid from $TMUX ("socket,pid,session"), None when unknown or when
  $SWD_TMUX_SOCKET names another server. A restart on the same socket reuses pane ids but
  not the pid, so this tells an old server's panes from the new one's."""
  env = os.environ if env is None else env
  value = env.get("TMUX") or ""
  if value.count(",") < 2:
    return None
  path, pid, _ = value.rsplit(",", 2)
  if env.get("SWD_TMUX_SOCKET") and server_socket(env) != os.path.realpath(path):
    return None
  return int(pid) if pid.isdigit() and 0 < int(pid) < 2 ** 31 else None


def local_records(records):
  """Records that belong to this server: no stamp counts as ours (older records), and
  the subagents of a record that is not ours go with it."""
  here = server_socket()
  if here is None:
    return list(records)
  records = list(records)
  gone = {r["id"] for r in records
          if isinstance(r, dict) and r.get("tmux_socket") not in (None, here)}
  grew = True
  while grew:
    grew = False
    for r in records:
      if isinstance(r, dict) and r.get("parent") in gone and r.get("id") not in gone:
        gone.add(r.get("id"))
        grew = True
  return [r for r in records if not isinstance(r, dict) or r.get("id") not in gone]


def _arg(value):
  """One argv value. tmux reads a trailing ; as a command separator unless escaped."""
  value = str(value)
  return value[:-1] + "\\;" if value.endswith(";") else value


def _tmux(args, timeout=TIMEOUT):
  sock = _socket_args()
  if sock is None:
    return None
  try:
    p = subprocess.run(["tmux"] + sock + args, stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True, timeout=timeout)
  except (OSError, subprocess.SubprocessError, ValueError):
    return None
  return p


def _records(text):
  """The RS/US separated records of a tmux reply, each a list of fields. tmux 3.4
  and 3.5 print the separators as the text \\036 and \\037."""
  if RS not in text:
    text = text.replace("\\036", RS).replace("\\037", US)
  return [(r[:-1] if r.endswith("\n") else r).split(US) for r in text.split(RS)[1:]]


def _scan():
  """The server's panes, clients and the swd values it holds, or None when unreadable:
  {"panes": {pane id: (window id, has swd pane facts)},
   "held_pane": {pane id: {option: value}}, "held_pt": {pane id: effective
   allow-passthrough}, "held_win": {window id: {option: value}},
   "held_pill": {option: value}, "tab_windows": {window ids with a published tab},
   "clients": [names]}. A record that does not parse still counts as a live pane; its
  values read as unknown, so everything is rewritten. The held pill is read from the first
  pane only: a session or window level shadow of it makes the other panes disagree, and
  the pill is then rewritten (accepted)."""
  p = _tmux(_SCAN)
  if p is None or p.returncode != 0:
    return None
  out = {"panes": {}, "held_pane": {}, "held_pt": {}, "held_win": {}, "held_pill": None,
         "tab_windows": set(), "clients": [], "onebar": False}
  for f in _records(p.stdout):
    if f[0] == "C" and len(f) == 2 and f[1]:
      out["clients"].append(f[1])
    elif f[0] == "P" and len(f) >= 3 and f[1]:
      pane, win = f[1], f[2]
      vals = f[3:] if len(f) == 3 + len(_HELD) else [UNKNOWN] * len(_HELD)
      held = dict(zip(_HELD, vals))
      out["held_pane"][pane] = {o: held[o] for o in PANE_OPTS}
      out["held_pt"][pane] = held[PASSTHROUGH]
      out["held_win"][win] = {o: held[o] for o in WIN_ALL}
      if out["held_pill"] is None:
        out["held_pill"] = {o: held[o] for o in GLOBAL_OPTS}
        out["onebar"] = held[ONEBAR] not in ("", UNKNOWN)
      out["panes"][pane] = (win, any(out["held_pane"][pane].values()))
      # only a window swd published a tab to is its to clean; another tool's tab options stay
      if any(out["held_win"][win][o] for o in WIN_OPTS):
        out["tab_windows"].add(win)
  if out["held_pill"] is None:
    out["held_pill"] = {o: UNKNOWN for o in GLOBAL_OPTS}
  return out


def live_panes():
  """Pane ids that exist now, or None when tmux cannot be asked."""
  try:
    p = _tmux(["list-panes", "-a", "-F", "#{pane_id}"])
    if p is None or p.returncode != 0:
      return None
    panes = {line for line in p.stdout.split("\n") if line}
    # a server always has a pane: none listed is a failed read, never "everything died"
    return panes or None
  except Exception:
    return None


def pane_table():
  """{pane id: (tty without /dev/, pane pid, window id, "1" when tabname wrapped the window's
  name, pid of the dashboard named there or "")}, or None when tmux cannot be asked."""
  p = _tmux(["list-panes", "-a", "-F",
             RS + US.join(["#{pane_id}", "#{pane_tty}", "#{pane_pid}", "#{window_id}",
                           "#{?@swd_rename,1,}", "#{@swd_dash_pid}"])])
  if p is None or p.returncode != 0:
    return None
  out = {}
  for f in _records(p.stdout):
    if len(f) == 6 and f[2].isdigit():
      out[f[0]] = (f[1][5:] if f[1].startswith("/dev/") else f[1], int(f[2]), f[3], f[4], f[5])
  return out or None


def _set(scope, target, name, value):
  return ["set-option", scope, "-t", target, "--", name, _arg(value)]


def _unset(scope, target, name):
  return ["set-option", scope, "-u", "-t", target, name]


def _clean(value):
  """Text as tmux will hand it back: C0 controls (incl. the RS/US separators of the scan)
  become spaces, so what is written equals what is read."""
  return "".join(" " if c < " " else c for c in str(value))


def _pane_facts(rec, eff):
  facts = {"@swd_id": rec["id"], "@swd_state": eff}
  since = rec.get("state_since")
  if state.finite_number(since):
    facts["@swd_since"] = since
  measured = render_tmux._measured(rec.get("progress"))
  if measured:
    facts["@swd_progress"] = "%d/%d" % measured
  est = render_tmux._estimate(rec, eff)
  if est is not None:
    facts["@swd_estimate"] = est
  for opt, key in (("@swd_cwd", "cwd"), ("@swd_label", "label")):
    if isinstance(rec.get(key), str) and rec[key]:
      facts[opt] = rec[key][:FACT_MAX]
  return {k: _clean(v) for k, v in facts.items()}


def _family(top_id, kids):
  return [top_id] + [c["id"] for c in render_tmux._descendants(top_id, kids)]


def _usable(records, panes):
  """Records worth showing: a top-level agent needs a pane tmux still has (headless runs and
  background sessions need none), and only the newest top-level record per pane counts."""
  out, newest = [], {}
  for r in records:
    if r.get("parent") or state._headless(r):
      out.append(r)
    elif r.get("pane") in panes:
      cur = newest.get(r["pane"])
      if cur is None or r["ts"] >= cur["ts"]:
        newest[r["pane"]] = r
    elif r.get("bg"):
      out.append(r)
  return out + list(newest.values())


def _diff(cmds, scope, target, name, want, have):
  """Queue the write that brings `name` from what tmux holds (`have`) to `want`
  (None: not set). Nothing is queued when they already agree."""
  if want is None:
    if have:
      cmds.append(_unset(scope, target, name))
  elif str(want) != have:
    cmds.append(_set(scope, target, name, want))


def _refreshes(scan):
  return [["refresh-client", "-S", "-t", client] for client in scan["clients"]]


def _build(records, scan):
  """Commands (argv lists, no separators) for what differs from what tmux holds: the
  global pill first, then panes and tabs, then a refresh per client when anything was
  written. No difference, no commands."""
  panes = scan["panes"]
  records = [r for r in records if state.valid_record(r) and r["state"] != state.GONE]
  # tmux is the authority on which window a pane is in
  adj = [r if r.get("parent") else dict(r, window=panes[r["pane"]][0] if r.get("pane") in panes else None)
         for r in _usable(records, panes)]
  by_id = {r["id"]: r for r in adj}
  kids = state.children(adj)
  agents = render_tmux._window_agents(adj)

  tops = [r for r in adj if not r.get("parent")]
  nf, plain = render_tmux.pill_strings(
    state.global_rollup(adj), loops=sum(1 for r in tops if r.get("loop")),
    drifts=sum(1 for r in tops if r.get("drift")))
  tile_state, tile_text = render_tmux.tile_strings(
    state.global_rollup(adj), loops=sum(1 for r in tops if r.get("loop")),
    drifts=sum(1 for r in tops if r.get("drift")))
  cmd = []
  for opt, want in zip(GLOBAL_OPTS, (nf, plain, tile_state, tile_text)):
    held = scan["held_pill"][opt]
    # the pill is always set, to "" when empty; an unset option reads as ""
    if want != held:
      cmd.append(["set-option", "-g", "--", opt, _arg(want)])

  # pane facts: one top-level agent per pane
  chosen = {top["pane"]: (top, eff) for top, eff in agents}
  for pane in panes:
    facts = _pane_facts(*chosen[pane]) if pane in chosen else {}
    held = scan["held_pane"].get(pane, {})
    for opt in PANE_OPTS:
      _diff(cmd, "-p", pane, opt, facts.get(opt), held.get(opt, UNKNOWN))
    # Banners are OSC passthrough from a (usually background) pane, which tmux drops unless
    # that pane allows it; only agent panes do. Compared on the effective value, so a user's
    # own global `all` costs no write; cleared where @swd_id is, whatever the global says.
    if pane in chosen:
      if scan["held_pt"].get(pane, UNKNOWN) != "all":
        cmd.append(["set-option", "-p", "-t", pane, PASSTHROUGH, "all"])
    elif held.get("@swd_id", UNKNOWN):
      cmd.append(["set-option", "-p", "-u", "-t", pane, PASSTHROUGH])

  # window tabs
  groups = {}
  for top, _ in agents:
    groups.setdefault(top["window"], []).extend(by_id[i] for i in _family(top["id"], kids))
  for win, group in groups.items():
    held = scan["held_win"].get(win, {})
    for opt, tier in zip(WIN_OPTS, ("nerd", "plain")):
      _diff(cmd, "-w", win, opt, render_tmux.window_strings(group, tier), held.get(opt, UNKNOWN))
    # tmux-onebar's tab options, only while it is loaded; unset again when it is not
    tab = render_tmux.onebar_tab(group) if scan["onebar"] else (None, None, None)
    for opt, want in zip(TAB_OPTS, tab):
      _diff(cmd, "-w", win, opt, want or None, held.get(opt, UNKNOWN))
  for win in scan["tab_windows"] - set(groups):
    for opt in WIN_ALL:
      _diff(cmd, "-w", win, opt, None, scan["held_win"][win][opt])

  return cmd + _refreshes(scan) if cmd else cmd


def _size(cmd):
  return sum(len(a.encode("utf-8")) + 1 for a in cmd) + 2


def _chunks(cmds, limit=CHUNK, max_args=MAX_ARGS):
  """Group commands into chains of at most `limit` bytes and `max_args` arguments."""
  out, size, nargs = [], 0, 0
  for c in cmds:
    if not out or size + _size(c) > limit or nargs + len(c) + 1 > max_args:
      out.append([])
      size = nargs = 0
    out[-1].append(c)
    size += _size(c)
    nargs += len(c) + 1
  return out


def _argv(chunk):
  argv = []
  for c in chunk:
    argv += c + [";"]
  return argv[:-1]


def _run(chunk):
  """The tmux return code of one chain; -1 when tmux could not be run."""
  p = _tmux(_argv(chunk))
  return -1 if p is None else p.returncode


def publish(records):
  """Write what differs for `records` (all live agent records), in chains.

  Returns the tmux return codes of the chains: [] when tmux already holds everything
  (the scan was the only call), None when tmux cannot be read.
  """
  try:
    scan = _scan()
    if scan is None:
      return None
    records = local_records(records)
    rcs, applied = [], set()
    for chunk in _chunks(_build(records, scan)):
      rc = _run(chunk)
      rcs.append(rc)
      if rc == 0:
        applied.update(tuple(c) for c in chunk)
        continue
      # something vanished since the scan: rescan once and redo what is not applied; a
      # chain may have half-applied, so the refresh goes out regardless
      scan = _scan()
      if scan is not None:
        rest = [c for c in _build(records, scan)
                if c[0] != "refresh-client" and tuple(c) not in applied]
        rcs += [_run(ch) for ch in _chunks(rest + _refreshes(scan))]
      break
    return rcs
  except Exception:
    return None


# Alert delivery. The pane's own facts and the clients in one read: the pane's tty, whether
# its pane and window are the active ones, its session, its effective allow-passthrough and @swd_id; per client name, flags, session,
# terminal type, last activity, tty and whether it is in control mode.
_CTX = ["display-message", "-p", "-t", None,
        RS + US.join(["P", "#{pane_tty}", "#{pane_active}", "#{window_active}", "#{session_name}",
                    "#{allow-passthrough}", "#{@swd_id}"]),
        ";", "list-clients", "-F",
        RS + US.join(["C", "#{client_name}", "#{client_flags}", "#{client_session}",
                      "#{client_termname}", "#{client_activity}", "#{client_tty}",
                      "#{client_control_mode}"])]


def alert_context(pane, timeout=CALL_MAX):
  """{"tty", "pane_active", "window_active", "session", "passthrough", "swd_id", "clients": [{"name", "flags",
  "session", "termname", "activity", "tty", "control"}]} for the pane, or None when tmux cannot say (no
  server, no such pane). One tmux call."""
  args = list(_CTX)
  args[3] = pane
  p = _tmux(args, timeout)
  if p is None or p.returncode != 0:
    return None
  ctx = {"tty": None, "pane_active": "0", "window_active": "0", "session": "",
         "passthrough": "", "swd_id": "", "clients": []}
  for f in _records(p.stdout):
    if f[0] == "P" and len(f) == 7:
      ctx.update(tty=f[1], pane_active=f[2], window_active=f[3], session=f[4],
                 passthrough=f[5], swd_id=f[6])
    elif f[0] == "C" and len(f) == 8 and f[1]:
      try:
        act = float(f[5])
      except ValueError:
        act = 0.0
      ctx["clients"].append({"name": f[1], "flags": f[2], "session": f[3],
                             "termname": f[4], "activity": act, "tty": f[6],
                             "control": f[7] == "1"})
  return ctx if ctx["tty"] else None


def _focused(client):
  return "focused" in client["flags"].split(",")


def best_client(ctx):
  """The client an alert is about: one on the pane's session first, then a focused one,
  then the most recently active. None when nothing is attached."""
  if not ctx["clients"]:
    return None
  return max(ctx["clients"], key=lambda c: (c["session"] == ctx["session"], _focused(c),
                                            c["activity"]))


def _write_tty(path, data):
  """Write bytes to a pane's tty without ever waiting on it; True when all went."""
  if not isinstance(path, str) or not path.startswith("/dev/"):
    return False
  try:
    fd = os.open(path, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
  except OSError:
    return False
  try:
    return os.write(fd, data) == len(data)
  except OSError:
    return False
  finally:
    os.close(fd)


def _face(repo, persist=True):
  try:
    from swarmdeck import faces
    return faces.greek(repo, persist)
  except Exception:
    return ""


def alert_face(alert, persist=True):
  """The Greek face in an alert: the agent's own, else its repo's."""
  if alert.pin:
    try:
      from swarmdeck import faces
      face = faces.pinned(alert.pin, "plain", alert.home)
      if face:
        return face
    except Exception:
      pass
  return _face(alert.repo, persist)


def _action_name(data):
  return "bell" if data == alert_mod.bell() else "banner"


PT_RELAY_WAIT = 0.25  # seconds tmux gets to relay a passthrough write before it is revoked


def deliver(alert, settings, looking=None, deadline=None, persist_face=True,
            restore_passthrough=False):
  """Run the delivery plan for `alert` (an alert.Alert) against the live server. Never
  raises and stays inside BUDGET (or until `deadline`, a time.monotonic() value).

  `looking` overrides the pane-on-screen test (the alert --test command); `persist_face`
  False keeps the face lookup from saving anything. A banner written to the pane's tty is
  dropped by tmux unless that pane allows passthrough, so it is switched on first when the
  pane does not (an agent pane keeps it, as publish would set it anyway); with
  `restore_passthrough` the pane's own value is put back afterwards (the --test command on
  a pane that is no agent's, which waits PT_RELAY_WAIT for tmux first). Returns {"ok": any action went,
  "client", "termname", "looking", "route", "client_tty", "client_session", "session",
  "passthrough", "actions": [(name, went)], "error"}; passthrough is None (not needed),
  "enabled" (switched on for the banner) or "skipped" (could not be made safe: the banner
  is not sent); route is "pane" (bytes go to the pane's tty and
  tmux relays them) or "client" (the client views another session, so they go to its own
  tty); ok is False and error says why when nothing could be done.

  A delivery that fails or runs out of time is not retried: the dedupe marker was stored
  before this ran, so that alert is lost, on purpose (a retry could ring twice).
  """
  res = {"ok": False, "client": None, "termname": None, "looking": False, "route": "pane",
         "client_tty": None, "client_session": None, "session": None, "passthrough": None,
         "actions": [], "error": None}
  try:
    end = deadline if deadline is not None else time.monotonic() + BUDGET

    def left():
      return min(CALL_MAX, end - time.monotonic())

    if _socket_args() is None:
      res["error"] = "not inside tmux"
      return res
    if left() <= 0:
      res["error"] = "out of time"
      return res
    ctx = alert_context(alert.pane, left())
    if ctx is None:
      res["error"] = "tmux cannot see pane %s" % alert.pane
      return res
    client = best_client(ctx)
    focused = client is not None and _focused(client)
    on_session = client is not None and client["session"] == ctx["session"]
    if looking is None:
      looking = alert_mod.looking(ctx["pane_active"], ctx["window_active"], focused, on_session)
    # a client on another session is sent nothing by tmux for this pane: write to its tty
    # (not a control-mode client: it has no terminal of its own; it gets the soft message)
    control = client is not None and not on_session and client["control"]
    cross = (client is not None and not on_session and not control
             and str(client["tty"]).startswith("/dev/"))
    res.update(client=client["name"] if client else None,
               termname=client["termname"] if client else None, looking=looking,
               route="client" if cross else "pane", session=ctx["session"],
               client_tty=client["tty"] if cross else None,
               client_session=client["session"] if client else None)
    acts = alert_mod.plan(alert, settings, looking or control, res["termname"],
                          alert_face(alert, persist_face), res["client"], res["client_tty"])
    revoke = enable = False
    if (any(a["op"] == "tty" and a["data"] != alert_mod.bell() for a in acts)
        and ctx["passthrough"] != "all"):
      if restore_passthrough:
        # --test on any pane: read the pane's own value first, so it can be put back; an
        # unreadable one means no switch and no banner rather than a pane left open
        p = _tmux(["show-options", "-p", "-v", "-t", alert.pane, PASSTHROUGH], TIMEOUT)
        if p is not None and p.returncode == 0:
          held = p.stdout.strip()
          revoke = (["set-option", "-p", "-t", alert.pane, PASSTHROUGH, held] if held
                    else ["set-option", "-p", "-u", "-t", alert.pane, PASSTHROUGH])
          enable = True
      else:
        # only a pane that holds @swd_id: publish has not cleared it (a SessionEnd)
        enable = bool(ctx["swd_id"]) and left() > 0
      res["passthrough"] = "enabled" if enable else "skipped"
      if restore_passthrough and not enable:
        acts = [a for a in acts if not (a["op"] == "tty" and a["data"] != alert_mod.bell())]
    try:
      if enable:
        _tmux(["set-option", "-p", "-t", alert.pane, PASSTHROUGH, "all"],
              TIMEOUT if revoke else max(left(), 0.01))
      for act in acts:
        if act["op"] in ("tty", "client_tty"):
          name = _action_name(act["data"])
          went = _write_tty(act["tty"] if act["op"] == "client_tty" else ctx["tty"],
                            act["data"])
        elif act["op"] == "message" and act["client"]:
          name = "message"
          p = None
          if left() > 0:
            # `--`: the text may start with a dash (a repo named -F)
            p = _tmux(["display-message", "-c", act["client"], "-d", str(act["ms"]),
                       "-t", act["pane"], "--", act["text"]], left())
          went = p is not None and p.returncode == 0
        else:
          continue
        res["actions"].append((name, went))
      if revoke:
        time.sleep(PT_RELAY_WAIT)
    finally:
      # on every exit, a Ctrl-C included; the interrupt then propagates
      if revoke:
        _tmux(revoke, TIMEOUT)
    res["ok"] = any(went for _, went in res["actions"])
    if not res["actions"]:
      res["error"] = "nothing to do (every tier is off, or no client for the soft message)"
  except Exception as e:
    res["error"] = (str(e).splitlines() or [type(e).__name__])[0]
  return res


def passthrough_state(pane=None):
  """(allow-passthrough, focus-events) as the server holds them: the effective value for
  `pane` when given, else the global one; None where unreadable."""
  if pane:
    first = ["display-message", "-p", "-t", pane, "#{allow-passthrough}"]
  else:
    first = ["show-options", "-gv", "allow-passthrough"]
  vals = []
  for args in (first, ["show-options", "-sv", "focus-events"]):
    p = _tmux(args)
    vals.append(p.stdout.strip() if p is not None and p.returncode == 0 else None)
  return tuple(vals)
