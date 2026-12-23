"""Alert decisions and delivery plans (spec R10, R11). Pure: no tmux, no clock, no I/O.

decide() says whether a state change deserves an alert and what dedupe marker to store;
plan() turns an alert into actions for the caller to run. Settings keys: see config.py.

A plan is a list of dicts, executed in order:
  {"op": "tty", "pane": "%3", "data": b"..."}    write the bytes to #{pane_tty} of that pane
  {"op": "message", "pane": "%3", "client": "/dev/ttys004", "text": "...", "ms": 3000}
      tmux display-message -c client -d ms -t pane -- text; text is already escaped for tmux
      formats (# and %). client is the tty of the client to show it on, or None
  {"op": "client_tty", "client": "/dev/ttys004", "tty": "/dev/ttys004", "data": b"..."}
      write the bytes straight to the client's own terminal (#{client_tty}); tmux sends a
      client nothing for a pane in a session it is not viewing, so this is how a client
      on another session hears and sees an alert
"""
import os
import re
import unicodedata
from collections import namedtuple

from . import state

BANNER_MAX = 40
OSC_MAX = 200
SOFT_MS = 3000
ELLIPSIS = "\u2026"

# pin, home: the record's `face` and `home` fields, None for an agent that has none yet
Alert = namedtuple("Alert", "id state repo label pane since duration marker pin home", defaults=(None, None))

# alert state -> toggle key
_TOGGLE = {"waiting": "alert_waiting", "done": "alert_done",
           "error": "alert_error", "quiet": "alert_quiet"}
_PHRASE = {"waiting": "needs you", "done": "done", "error": "hit an error",
           "quiet": "went quiet"}
ALERT_STATES = frozenset(_TOGGLE)
_PANE = re.compile(r"%[0-9]+\Z")
_RUN_STATES = frozenset(["spawned", "running", "waiting", "quiet"])


def _repo(rec):
  repo = rec.get("repo")
  if not isinstance(repo, str) or not repo.strip():
    cwd = rec.get("cwd")
    repo = os.path.basename(cwd.rstrip("/")) if isinstance(cwd, str) else ""
  if not repo:
    repo = rec.get("label") if isinstance(rec.get("label"), str) else ""
  return repo.strip() or "agent"


def _duration(old, new, end):
  """Seconds the run lasted until `end`, or None when its start is unknown."""
  start = new.get("run_since")
  if not state.finite_number(start):
    start = old.get("state_since") if old.get("state") in _RUN_STATES else None
  if not state.finite_number(start):
    return None
  return float(end) - float(start)


def decide(old_rec, new_rec, settings, now, due=None, lifts=False):
  """Alert for the change old_rec -> new_rec, or None. Never raises. `due`: when it fell due,
  for one that was held back; default the change itself. `lifts`: a subagent's wait that
  counts as its parent's, so `alert_subagents` does not mute it."""
  try:
    return _decide(old_rec, new_rec, settings, now, due, lifts)
  except (TypeError, AttributeError, ValueError, KeyError):
    return None


def _decide(old, new, s, now, due, lifts):
  if not isinstance(new, dict):
    return None
  st, since = new.get("state"), new.get("state_since")
  if st not in _TOGGLE or not state.finite_number(since):
    return None
  if not s.get_bool("alerts") or not s.get_bool(_TOGGLE[st]):
    return None
  # no pane, no tty to ring and nothing to look at
  pane = new.get("pane")
  if new.get("headless") or not isinstance(pane, str) or not _PANE.match(pane):
    return None
  if new.get("parent") and not (lifts or (s.get_bool("alert_subagents") and st in ("waiting", "error"))):
    return None
  old = old if isinstance(old, dict) else {}
  if old.get("state") == st:
    return None
  marker = {"state": st, "since": float(since)}
  if marker in (new.get("alerted"), old.get("alerted")):
    return None
  due = since if due is None else due
  if state.finite_number(now) and now - due > s.get_float("alert_max_age"):
    return None
  dur = _duration(old, new, due)
  if st == "done" and (dur is None or dur <= s.get_float("alert_done_min")):
    return None
  label = new.get("label") if isinstance(new.get("label"), str) else None
  return Alert(new.get("id"), st, _repo(new), label, pane, float(since), dur, marker, new.get("face"),
               new.get("home"))


def next_marker(new_rec, alert=None):
  """Dedupe marker to store as new_rec["alerted"], or None to remove the key.

  The alert's own marker when one fired; the stored one while it still describes the
  record's current episode; otherwise None (focus, resume or a new episode clears it).
  """
  if alert is not None:
    return dict(alert.marker)
  if not isinstance(new_rec, dict):
    return None
  m = new_rec.get("alerted")
  if (isinstance(m, dict) and m.get("state") == new_rec.get("state")
      and state.finite_number(m.get("since")) and m.get("since") == new_rec.get("state_since")):
    return dict(m)
  return None


def _flag(v):
  if isinstance(v, str):
    return v not in ("", "0")
  return bool(v)


def looking(pane_active, window_active, client_focused, client_on_session):
  """True when the agent's pane is on screen, the client has focus and that client views
  the pane's session (a client focused on another session is not looking). Accepts
  tmux's "1"/"0" format strings as well as booleans."""
  return (_flag(pane_active) and _flag(window_active) and _flag(client_focused)
          and _flag(client_on_session))


def nested(client_termname):
  """True when the attached client is itself a tmux or screen (spec R11)."""
  return isinstance(client_termname, str) and client_termname.startswith(("tmux", "screen"))


def sanitise(text, limit=None):
  """One line of plain text: controls and format characters dropped, `;` made `,`
  (it separates OSC fields), whitespace collapsed, capped at limit with an ellipsis."""
  out = []
  for ch in "" if text is None else str(text):
    cat = unicodedata.category(ch)
    if ch in "\t\n\r\v\f" or cat in ("Zl", "Zp") or ch == "\x85":
      out.append(" ")
    elif ch == ";":
      out.append(",")
    elif cat not in ("Cc", "Cf", "Cs"):
      out.append(ch)
  s = " ".join("".join(out).split())
  if limit and len(s) > limit:
    s = s[:limit - 1] + ELLIPSIS
  return s


def bell():
  return b"\x07"


def osc9(text):
  return b"\x1b]9;" + sanitise(text, OSC_MAX).encode("utf-8") + b"\x07"


def osc777(title, body):
  return (b"\x1b]777;notify;" + sanitise(title, OSC_MAX).encode("utf-8") + b";"
          + sanitise(body, OSC_MAX).encode("utf-8") + b"\x07")


def wrap_passthrough(seq, depth=1):
  """tmux passthrough: ESC P tmux; <seq, ESCs doubled> ESC \\, depth times."""
  for _ in range(depth):
    seq = b"\x1bPtmux;" + seq.replace(b"\x1b", b"\x1b\x1b") + b"\x1b\\"
  return seq


def message(alert, face=""):
  """Alert text, at most BANNER_MAX characters: face, repo, what happened. Leads with
  the essentials because iTerm2 prefixes its own session label to a banner."""
  face = sanitise(face, 4)
  prefix = face + " " if face else ""
  suffix = " " + _PHRASE[alert.state]
  room = max(BANNER_MAX - len(prefix) - len(suffix), 1)
  return sanitise(prefix + sanitise(alert.repo, room) + suffix, BANNER_MAX)


def plan(alert, settings, is_looking, client_termname=None, face="", client=None,
         client_tty=None):
  """Actions for an alert (see the module docstring); [] for None.

  Looking at the pane with alert_soft on gives only a status message. Otherwise the
  bell and the banner each follow their toggle. One passthrough layer per tmux between
  the pane and the terminal: two when the client is itself a tmux. `client` addresses
  the soft message.

  `client_tty` is set when the client views another session than the pane's: the bell
  and banner then go to that tty, wrapped once only when the client's terminal is itself
  a tmux (nothing sits between us and it otherwise), and the soft message is shown too.
  """
  if alert is None:
    return []
  text = message(alert, face)
  # display-message expands strftime (%) as well as formats (#)
  soft = {"op": "message", "pane": alert.pane, "client": client,
          "text": text.replace("#", "##").replace("%", "%%"), "ms": SOFT_MS}
  if is_looking and settings.get_bool("alert_soft"):
    return [soft]
  acts = []
  if settings.get_bool("alert_bell"):
    acts.append(_tty_op(alert, client_tty, client, bell()))
  if settings.get_bool("alert_banner"):
    flavour = (settings.get_str("alert_osc") or "9").strip().lower()
    seqs = {"777": [osc777("swd", text)],
            "both": [osc9(text), osc777("swd", text)]}.get(flavour, [osc9(text)])
    if client_tty:
      depth = 1 if nested(client_termname) else 0
    else:
      depth = 2 if nested(client_termname) else 1
    for seq in seqs:
      acts.append(_tty_op(alert, client_tty, client, wrap_passthrough(seq, depth)))
  if client_tty and settings.get_bool("alert_soft"):
    acts.append(soft)
  return acts


def _tty_op(alert, client_tty, client, data):
  if client_tty:
    return {"op": "client_tty", "client": client, "tty": client_tty, "data": data}
  return {"op": "tty", "pane": alert.pane, "data": data}
