"""swd hook claude <Event>: one Claude Code hook payload on stdin -> emits.

Runs inside a hook, so it never blocks and never speaks: it always exits 0, writes
nothing to stdout (some hooks feed stdout back to Claude) and at most one line to
stderr.

Events the probe never saw (TaskCreated, TaskCompleted, CwdChanged, StopFailure,
PostToolUseFailure, PermissionDenied, Notification elicitation) follow the hooks reference.

Subagents (observed live on Claude 2.1.340): SubagentStart
carries only agent_id and agent_type; the subagent's own tool events carry both; its
description is in the parent's PreToolUse of the Agent tool, which comes just before the
SubagentStart, so descriptions are queued on the parent and taken first in, first out. A
subagent's row goes done at SubagentStop and stays until the parent's next prompt; one still
running in the background then stays on (see _bg_from). A parent at rest with one still at work
shows as `delegating` (state.effective_state), so a killed one must not count: see `bg_at`.

Beyond state, the hook keeps on the record: repo (the git repo, resolved at SessionStart,
on a cd and at a prompt while unknown; nogit outside one), title (the transcript's last
custom or ai title, at a prompt and at Stop), todos (the agent's own task list), home and face
(the folder Claude was started in, $CLAUDE_PROJECT_DIR, and the face it fixes: see home.py).
"""
import hashlib
import json
import math
import os
import re
import signal
import sys
import time

from . import bg_claude, emit, home, state, store

QUESTION_TOOL = "AskUserQuestion"
AGENT_TOOLS = frozenset(["Agent", "Task"])
MAX_PENDING = 16
PENDING_TTL = 60  # seconds a queued subagent description waits for its SubagentStart
TITLE_BYTES = 64 * 1024
MAX_TITLE = 120
MAX_TODOS = 30
# Notification types that mean "an MCP server wants input"; permission_prompt is
# already covered by PermissionRequest and idle_prompt is not a state
_INPUT_NOTES = frozenset(["elicitation_dialog", "elicitation_url_dialog"])
# Notification types that mean "the MCP elicitation was answered or finished"
_INPUT_DONE = frozenset(["elicitation_response", "elicitation_complete"])
MAX_STDIN = 16 * 1024 * 1024
MAX_TASKS = 500
MAX_BG = 50
LATE_PROMPT = 1.0  # seconds a prompt may be overtaken by the compaction that starts its turn
# Hard stop for a hook that hangs (a stuck lock or stdin): Claude would wait on it
HOOK_TIMEOUT = 10
# Tool events a subagent also fires, carrying its agent_id
_TOOL_EVENTS = frozenset(["PreToolUse", "PostToolUse", "PostToolUseFailure",
                          "PermissionRequest", "PermissionDenied"])
_SUB_LIVE = frozenset(["running", "quiet"])
# Events that end a run: the active time is noted when the record was active before them
_RUN_ENDS = frozenset(["Stop", "StopFailure", "Interrupt", "SessionEnd"])
_ACTIVE = frozenset(["spawned", "running", "waiting", "quiet"])

# hook event -> emit event, for the plain one-to-one cases
_SIMPLE = {
  "SessionStart": "spawn",
  "UserPromptSubmit": "prompt",
  "Stop": "done",
  "StopFailure": "error",
  "Interrupt": "interrupt",
  "PreCompact": "compact",
  "PostCompact": "compact_end",
  "SessionEnd": "end",
}
KNOWN = frozenset(_SIMPLE) | frozenset([
  "PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest", "PermissionDenied",
  "Notification",
  "SubagentStart", "SubagentStop", "TaskCreated", "TaskCompleted", "CwdChanged"])


def _str(v):
  return v if isinstance(v, str) and v else None


def _interactive(env):
  """False for `claude -p` (probed on 2.1.339: ATTENDED=0, ENTRYPOINT=sdk-cli), which
  inherits $TMUX_PANE from the pane that started it."""
  return (env.get("CLAUDE_CODE_SESSION_ATTENDED") != "0"
          and not str(env.get("CLAUDE_CODE_ENTRYPOINT") or "").startswith("sdk"))


def _common(p, env, ts):
  """Fields every emit carries. The pid is Claude's own ($CLAUDE_PID), never the
  hook shell's; no pane means a headless run, or a background session (`bg`)."""
  ev = {"ts": ts, "source": "claude"}
  job = bg_claude.job(env)
  if job:
    ev["bg"], ev["job_dir"] = job
  elif _str(env.get("TMUX_PANE")) and _interactive(env):
    ev["pane"] = env["TMUX_PANE"]
    emit.stamp_socket(ev, env)
  pid = state.coerce_pid(env.get("CLAUDE_PID"))
  if pid is not None and 1 <= pid <= emit.MAX_PID:
    ev["pid"] = pid
  if _str(p.get("cwd")):
    ev["cwd"] = p["cwd"]
  return ev


def _usable_tool_id(rec, tid):
  return bool(tid) and tid not in (rec.get("ended_tools") or ())


def _fingerprint(tool, tool_input):
  """Same call, same fingerprint: PermissionRequest has no tool_use_id, so it is
  matched to its PreToolUse by tool name and canonical input."""
  blob = "%s\n%s" % (tool, json.dumps(tool_input, sort_keys=True))
  return hashlib.sha1(blob.encode("utf-8", "replace")).hexdigest()


def _bind(rec, tool, fp):
  """tool_use_id of the in-flight tool a PermissionRequest is about, or None: the
  same fingerprint, else the only in-flight tool of that name."""
  fps = (rec or {}).get("tool_fps") or {}
  same = [i for i, v in fps.items() if v[1] == fp]
  if same:
    return same[0]
  named = [i for i, v in fps.items() if v[0] == tool]
  return named[0] if len(named) == 1 else None


def _adjust_permission(tool, fp):
  def adjust(rec, ev):
    tid = _bind(rec, tool, fp)
    return dict(ev, tool_id=tid) if tid else ev
  return adjust


def _adjust_tool_end(rec, ev):
  """A wait recorded by tool name (the request beat PreToolUse) is matched by name."""
  if rec and rec.get("state") == "waiting":
    wt = rec.get("wait_tool")
    if wt and wt != ev.get("tool_id") and wt == ev.get("tool"):
      return {k: v for k, v in ev.items() if k != "tool_id"}
  return ev


def _adjust_elicitation(rec, ev):
  """Input wanted by an MCP tool: wait on it, unless we are already waiting."""
  if not rec or rec.get("state") not in ("running", "quiet"):
    return None
  tid = rec.get("tool_id")
  if rec.get("tool") and rec.get("tool") != "compacting" and _usable_tool_id(rec, tid):
    return dict(ev, tool_id=tid)
  return ev


def _adjust_elicitation_done(rec, ev):
  """The elicitation was answered: end the input wait, nothing else."""
  if not rec or rec.get("state") != "waiting" or rec.get("kind") != "input":
    return None
  return dict(ev, tool_id=rec["wait_tool"]) if rec.get("wait_tool") else ev


def _adjust_session_start(source):
  def adjust(rec, ev):
    if source == "compact" and rec and rec.get("state") != state.GONE:
      # the same session goes on, never a new one; it ends a compaction whose PostCompact is
      # late or lost
      return dict(ev, event="compact_end") if rec.get("tool") == "compacting" else None
    return ev
  return adjust


def _adjust_prompt(rec, ev):
  """A turn that starts with a compaction fires both hooks at once, and they are async: the
  compaction may be stored first with the later time. The prompt still counts then, or the
  agent would show at rest for the whole turn."""
  if rec and ev["ts"] < rec["ts"] <= ev["ts"] + LATE_PROMPT and (
      rec.get("state") in ("idle", "spawned") or rec.get("tool") == "compacting"):
    return dict(ev, ts=rec["ts"])
  return ev


def _sub_live(rec, ev):
  return ev if rec and rec.get("state") in _SUB_LIVE else None


def _task_meta(kind, task_id):
  def fields(rec):
    created = list(rec.get("task_ids") or ())
    done = list(rec.get("task_done") or ())
    if task_id not in created and len(created) < MAX_TASKS:
      created.append(task_id)
    if kind == "completed" and task_id not in done and len(done) < MAX_TASKS:
      done.append(task_id)
    return {"task_ids": created, "task_done": done,
            "progress": "%d/%d" % (len(done), len(created))}
  return fields


def _existing(rec, ev):
  """Only for a record that exists and is not finished or gone: a subagent's own events
  never create or revive it. An idle one was written off for its silence (state.LOST_AFTER),
  so any tool event brings it back."""
  st = (rec or {}).get("state")
  if st == "idle":
    return dict(ev, event="prompt") if ev["event"] == "tool_end" else ev
  return ev if st in _ACTIVE else None


def _adjust_sub_wait(tool, fp):
  bind = _adjust_permission(tool, fp)

  def adjust(rec, ev):
    ev = _existing(rec, ev)
    return ev and bind(rec, ev)
  return adjust


def _adjust_sub_tool_end(rec, ev):
  ev = _existing(rec, ev)
  return ev and _adjust_tool_end(rec, ev)


def _adjust_sub_start(rec, ev):
  """SubagentStart also fires when Claude resumes a finished subagent."""
  return dict(ev, event="prompt") if rec and rec.get("state") in ("done", "error", "idle") else ev


def _plan_subagent_tool(name, op, key, kind, sid, sub, tool, tid, fp):
  """A subagent's tool events never touch the parent's in-flight tool, nor create or
  revive a record. A permission request (the user must act) and its resolution reach
  the parent, keyed by agent and tool name; the subagent's own record runs and ends its
  tools like a top-level agent's. It waits too: a parent at rest stores no wait, so there the
  subagent's lifts it and rings."""
  if name == "PermissionRequest":
    return [op("wait", kind=kind, wait_on=key, adjust=_sub_live),
            dict(op("wait", agent_id=sub, kind=kind, tool=tool, tool_id=tid,
                    adjust=_adjust_sub_wait(tool, fp)), lifts=sid)]

  def clears(rec, ev):
    return ev if rec and rec.get("state") == "waiting" and rec.get("wait_tool") == key else None
  if name == "PreToolUse":
    # counted on the parent's record, written to the ledger when its run ends
    return [{"id": sid, "count": "sub_ticks"},
            dict(op("tool_start", agent_id=sub, tool=tool, tool_id=tid, adjust=_existing), quiet=True)]
  return [op("tool_end", wait_on=key, adjust=clears),
          dict(op("tool_end", agent_id=sub, tool=tool, tool_id=tid, adjust=_adjust_sub_tool_end), quiet=True)]


def _push_pending(desc, ts):
  def fields(rec):
    q = [x for x in (rec.get("agent_pending") or []) if isinstance(x, list) and len(x) == 2
         and isinstance(x[1], (int, float)) and ts - x[1] < PENDING_TTL]
    return {"agent_pending": (q + [[desc, ts]])[-MAX_PENDING:]}
  return fields


def _pop_pending(sid, ts):
  """The oldest queued subagent description on the parent, removed; None when there is
  none fresh. Never raises."""
  box = {}

  def fn(rec):
    if rec is None or not rec.get("agent_pending"):
      return rec
    q = [x for x in rec["agent_pending"] if isinstance(x, list) and len(x) == 2
         and isinstance(x[1], (int, float)) and ts - x[1] < PENDING_TTL]
    if q:
      box["desc"] = q.pop(0)[0]
    r = dict(rec)
    if q:
      r["agent_pending"] = q
    else:
      r.pop("agent_pending", None)
    return r
  try:
    store.update(sid, fn)
  except Exception:
    return None
  d = box.get("desc")
  return d if isinstance(d, str) and d else None


_NOT_THE_USERS = re.compile(r"\s*(?:<task-notification>|(?:Another Claude session sent a message:\s*)?"
                            r"<agent-message\b)")


def _synthetic(prompt):
  """Whether a UserPromptSubmit is not the user's: Claude's own <task-notification>, or a
  message from another agent (a subagent's hand-back)."""
  return isinstance(prompt, str) and _NOT_THE_USERS.match(prompt) is not None


def _turn_over(ts, fields=None):
  """Fields for the end of a turn: `bg_at`, when `bg_agents` was last known to be complete,
  and `fields`. Nothing when a later end is stored already."""
  def fn(rec):
    at = rec.get("bg_at")
    return {} if _is_num(at) and ts < at else dict(fields or {}, bg_at=ts)
  return fn


def _bg_from(tasks, ts):
  """Fields holding the ids of the subagents still running in the background, from the
  background_tasks of a Stop. They outlive the user's next prompt."""
  ids = [t["id"] for t in tasks if isinstance(t, dict) and _str(t.get("id"))
         and t.get("type") == "subagent" and t.get("status") == "running"]
  return _turn_over(ts, {"bg_agents": ids[:MAX_BG] or None})


def _bg_add(agent_id):
  def fields(rec):
    ids = [i for i in rec.get("bg_agents") or () if i != agent_id]
    return {"bg_agents": (ids + [agent_id])[-MAX_BG:]}
  return fields


def _clean_text(v, n):
  return " ".join(v.split())[:n] if isinstance(v, str) else None


def _todos_from(tool_input):
  """[{label, status}] from a TodoWrite input; None when it is not one."""
  items = tool_input.get("todos") if isinstance(tool_input, dict) else None
  if not isinstance(items, list):
    return None
  out = []
  for t in items[:MAX_TODOS]:
    if isinstance(t, dict) and t.get("status") in ("pending", "in_progress", "completed"):
      label = _clean_text(t.get("content") or t.get("subject"), 80)
      if label:
        out.append({"label": label, "status": t["status"]})
  return out


def _task_todo(kind, task_id, subject, status=None):
  """Fields that add or update one task in the record's todos (task tools)."""
  def fields(rec):
    todos = [dict(t) for t in (rec.get("todos") or []) if isinstance(t, dict)]
    hit = next((t for t in todos if t.get("id") == task_id), None)
    if hit is None:
      if kind != "created" or not subject or len(todos) >= MAX_TODOS:
        return {}
      hit = {"id": task_id, "label": subject, "status": "pending"}
      todos.append(hit)
    if subject:
      hit["label"] = subject
    if kind == "completed":
      hit["status"] = "completed"
    elif status in ("pending", "in_progress", "completed"):
      hit["status"] = status
    return {"todos": todos}
  return fields


def read_title(path):
  """The last custom title, else the last ai title, from the end of a transcript; None."""
  if not isinstance(path, str) or not os.path.isabs(path):
    return None
  try:
    with open(path, "rb") as f:
      size = os.fstat(f.fileno()).st_size
      f.seek(max(0, size - TITLE_BYTES))
      data = f.read(TITLE_BYTES)
  except OSError:
    return None
  ai = custom = None
  for raw in data.split(b"\n"):
    if b'-title"' not in raw:
      continue
    try:
      o = json.loads(raw)
    except (ValueError, RecursionError):
      continue
    if not isinstance(o, dict):
      continue
    if o.get("type") == "custom-title":
      custom = _clean_text(o.get("customTitle") or o.get("title"), MAX_TITLE) or custom
    elif o.get("type") == "ai-title":
      ai = _clean_text(o.get("aiTitle") or o.get("title"), MAX_TITLE) or ai
  return custom or ai


def _repo_fields(rec, cwd, force):
  """The git repo of cwd as `repo` (and that cwd as `repo_cwd`, where the dashboard reads the
  branch while the agent is outside the repo); outside one keep the last repo, else `nogit`.
  Without force only when nothing is known yet."""
  rec = rec or {}
  if not force and (rec.get("repo") or rec.get("nogit")):
    return {}
  where = cwd or rec.get("cwd")
  if not where:
    return {}
  from . import gitinfo
  repo = gitinfo.facts(where).get("repo")
  if repo:
    return {"repo": repo, "repo_cwd": where, "nogit": None}
  return {} if rec.get("repo") else {"nogit": True}


def _extras(adjust=None, cwd=None, path=None, repo=None):
  """An adjust that adds the repo (repo: "force" or "missing") and the transcript's title to
  the event, under the same lock and in the same write as the state change."""
  def fn(rec, ev):
    if adjust:
      ev = adjust(rec, ev)
      if ev is None:
        return None
    ev = dict(ev)
    try:
      if repo:
        ev.update((k, v) for k, v in _repo_fields(rec, cwd, repo == "force").items() if v is not None)
      if path is not False:
        t = read_title(path or (rec or {}).get("transcript"))
        if t:
          ev["title"] = t
    except Exception:
      pass
    return ev
  return fn


def _repo_meta(cwd):
  def fields(rec):
    return _repo_fields(rec, cwd, True)
  return fields


def plan(name, p, env, ts):
  """[op]: op is {"id", "ev", "adjust"} for a state event (see _apply_state), {"id", "meta"} for a
  field update that leaves state and time alone (meta(rec) -> fields)."""
  sid = _str(p.get("session_id")) or _str(env.get("CLAUDE_CODE_SESSION_ID"))
  if not sid:
    return []
  base = _common(p, env, ts)

  def op(event, agent_id=sid, adjust=None, **kw):
    ev = dict(base, id=agent_id, event=event)
    ev.update((k, v) for k, v in kw.items() if v)
    return {"id": agent_id, "ev": ev, "adjust": adjust}

  tool, tid = _str(p.get("tool_name")), _str(p.get("tool_use_id"))
  fp = _fingerprint(tool, p.get("tool_input"))
  kind = "question" if tool == QUESTION_TOOL else "permission"
  sub = _str(p.get("agent_id"))
  if name in ("PreCompact", "PostCompact", "SessionStart") and sub:
    return []  # a subagent's compaction or restart is not the parent's
  todos = _todos_from(p.get("tool_input")) if name == "PostToolUse" and tool == "TodoWrite" else None
  if name in _TOOL_EVENTS and sub:
    ops = _plan_subagent_tool(name, op, "sub:%s:%s" % (sub, tool), kind, sid, sub, tool, tid, fp)
    if todos is not None:
      ops.append({"id": sub, "meta": lambda rec: {"todos": todos}})
    return ops
  cwd = _str(p.get("cwd"))
  if name == "SessionStart":
    if bg_claude.is_spare(p.get("source"), env):
      return []  # not an agent yet; its first prompt makes the record
    return [op("spawn", adjust=_extras(_adjust_session_start(p.get("source")), cwd, False, "force"))]
  if name in _SIMPLE:
    if name == "UserPromptSubmit":
      path = _str(p.get("transcript_path"))
      if _synthetic(p.get("prompt")):
        # a background agent or shell reporting back: the run goes on, its children stay
        return [op("prompt", transcript=path, resume_run=True,
                   adjust=_extras(_adjust_prompt, cwd, path, "missing"))]
      ops = [op("prompt", transcript=path, adjust=_extras(_adjust_prompt, cwd, path, "missing")),
             {"id": sid, "end_children": True}]
      from . import gitinfo
      keys = gitinfo.jira_keys(p.get("prompt"))
      if keys:  # the first prompt naming a ticket; the text itself is never stored
        ops.append({"id": sid, "meta": lambda rec: None if rec.get("prompt_jira") else {"prompt_jira": keys}})
      return ops
    if name == "Stop":
      stop = op("done", adjust=_extras(None, None, _str(p.get("transcript_path"))))
      if isinstance(p.get("background_tasks"), list):
        stop["also"] = _bg_from(p["background_tasks"], ts)
      return [stop]
    if name == "Interrupt":  # Esc also ends the foreground subagents, and no event says so
      return [dict(op("interrupt"), also=_turn_over(ts))]
    return [op(_SIMPLE[name])]
  if name == "PreToolUse":
    if tool == QUESTION_TOOL:
      return [op("wait", kind="question", tool=tool, tool_id=tid, fp=fp)]
    ops = [op("tool_start", tool=tool, tool_id=tid, fp=fp)]
    ti = p.get("tool_input")
    desc = _clean_text(ti.get("description"), 80) if tool in AGENT_TOOLS and isinstance(ti, dict) else None
    if desc:
      ops.append({"id": sid, "meta": _push_pending(desc, ts)})
    return ops
  if name == "PermissionRequest":
    return [op("wait", kind=kind, tool=tool, tool_id=tid, adjust=_adjust_permission(tool, fp))]
  if name in ("PostToolUse", "PostToolUseFailure", "PermissionDenied"):
    ops = [op("tool_end", tool=tool, tool_id=tid, adjust=_adjust_tool_end)]
    if todos is not None:
      ops.append({"id": sid, "meta": lambda rec: {"todos": todos}})
    elif name == "PostToolUse" and tool == "TaskUpdate" and isinstance(p.get("tool_input"), dict):
      ti = p["tool_input"]
      task_id = ti.get("taskId") or ti.get("task_id")
      if isinstance(task_id, (str, int)) and not isinstance(task_id, bool):
        ops.append({"id": sid, "meta": _task_todo("updated", str(task_id), _clean_text(ti.get("subject"), 80),
                                                 ti.get("status"))})
    elif name == "PostToolUse" and tool in AGENT_TOOLS and isinstance(p.get("tool_response"), dict):
      launched = p["tool_response"]
      if launched.get("isAsync") is True and _str(launched.get("agentId")):
        ops.append({"id": sid, "meta": _bg_add(launched["agentId"])})
    return ops
  if name == "Notification":
    if p.get("notification_type") in _INPUT_NOTES:
      return [op("wait", kind="input", adjust=_adjust_elicitation)]
    if p.get("notification_type") in _INPUT_DONE:
      return [op("tool_end", adjust=_adjust_elicitation_done)]
    return []
  if name == "SubagentStart":
    aid = _str(p.get("agent_id"))
    if not aid:
      return []
    return [dict(op("spawn", agent_id=aid, parent=sid, agent_type=_str(p.get("agent_type")),
                    adjust=_adjust_sub_start), label_from=sid)]
  if name == "SubagentStop":
    # internal helper agents stop without ever starting and have no type; a real one stays
    # listed, finished, until the parent's next prompt. It carries no parent, so it never
    # creates a record: that would be a stray top-level row
    aid = _str(p.get("agent_id"))
    return [op("done", agent_id=aid, adjust=_existing)] if aid and _str(p.get("agent_type")) else []
  if name in ("TaskCreated", "TaskCompleted"):
    task_id = p.get("task_id")
    task_id = str(task_id) if isinstance(task_id, (str, int)) and not isinstance(task_id, bool) \
      and str(task_id) else None
    kind = "created" if name == "TaskCreated" else "completed"
    subject = _clean_text(p.get("task_subject"), 80)
    target = _str(p.get("agent_id")) or sid
    return [{"id": sid, "meta": _task_meta(kind, task_id)},
            {"id": target, "meta": _task_todo(kind, task_id, subject)}] if task_id else []
  if name == "CwdChanged":
    cwd = _str(p.get("new_cwd")) or _str(p.get("cwd"))
    return [{"id": sid, "meta": lambda rec: dict(_repo_meta(cwd)(rec), cwd=cwd)}] if cwd else []
  return []


def _apply_state(op, alerts=None, launch=None):
  """Apply a state op; `alerts` (a dict) collects alerts that fell due, see emit.stage_alert.
  launch: the folder Claude was started in, for home.pin.
  op["also"](rec) -> fields to store in the same write, even when the event is ignored.
  op["lifts"]: the parent whose rest makes a subagent's wait ring; an active one rang itself."""
  box = {}
  lifts = "lifts" in op
  if lifts and (store.load(op["lifts"]) or {}).get("state") not in state.AT_REST:
    alerts = None

  def fn(rec):
    ev = op["ev"]
    if op.get("adjust"):
      ev = op["adjust"](rec, dict(ev))
      if ev is None:
        return rec
    flush = _flush_of(rec, ev["ts"]) if op.get("flush") else None
    if flush and flush[0]:
      # marked in the update that ends the run: whoever stores it owns the flush
      ev = dict(ev, tools_noted=flush[2], sub_noted=flush[3])
    status, new = state.apply_event(rec, ev)
    box["changed"] = status in ("applied", "gone")
    if op.get("quiet"):  # a subagent's own tool: publish only when its state moves
      box["changed"] = box["changed"] and (rec or {}).get("state") != new.get("state")
    if box["changed"] and flush:
      op["flushed"] = flush[:2]
    fields = op["also"](new) if op.get("also") and new and new.get("state") != state.GONE else None
    if fields:
      box["changed"] = True
      new = _merged(new, fields)
    return new if new is rec else home.pin(new, launch, (rec or {}).get("cwd"))

  store.update(op["id"], fn if alerts is None else emit.stage_alert(fn, alerts, lifts))
  return box.get("changed", False)


def _merged(rec, fields):
  """rec with fields set; a None value removes the field."""
  r = dict(rec)
  for k, v in fields.items():
    if v is None:
      r.pop(k, None)
    else:
      r[k] = v
  return r


def _apply_meta(op, launch=None):
  """Field updates; a None value removes the field. Never creates or revives a record, and
  leaves state and ts alone."""
  box = {}

  def fn(rec):
    if rec is None or rec.get("state") == state.GONE:
      return rec
    fields = op["meta"](rec)
    if not fields:
      return rec
    box["changed"] = True
    return home.pin(_merged(rec, fields), launch, rec.get("cwd"))

  store.update(op["id"], fn)
  return box.get("changed", False)


def _end_children(parent_id, ts):
  """End the parent's subagents (a new prompt: last turn's rows go), except those still
  running in the background. Never raises."""
  changed = False
  try:
    running = (store.load(parent_id) or {}).get("bg_agents") or ()
    for r in store.load_all():
      if isinstance(r, dict) and r.get("parent") == parent_id and r.get("state") != state.GONE \
          and isinstance(r.get("id"), str) and not (r["id"] in running and r["state"] in _ACTIVE):
        changed = _apply_state({"id": r["id"], "ev": {"id": r["id"], "event": "end", "ts": ts}}) or changed
  except Exception:
    pass
  return changed


MAX_COUNT = 10 ** 12


def _is_num(v):
  return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _count(v):
  """A counter as a whole number from 0 to MAX_COUNT; anything else is 0."""
  return int(min(max(v, 0), MAX_COUNT)) if _is_num(v) else 0


def _gap(rec, count, noted):
  return max(0, _count(rec.get(count)) - _count(rec.get(noted)))


def _flush_of(rec, ts):
  """(tool calls, active seconds, ticks, sub_ticks) a record owes the ledger when its run
  ends, or None. Worked out under the lock that stores the run end. Never raises."""
  try:
    if rec is None:
      return None
    ticks, subs = _count(rec.get("ticks")), _count(rec.get("sub_ticks"))
    n = max(0, ticks - _count(rec.get("tools_noted"))) + max(0, subs - _count(rec.get("sub_noted")))
    since = rec.get("run_since")
    secs = ts - since if rec.get("state") in _ACTIVE and _is_num(since) and ts > since else 0
    return (n, secs, ticks, subs) if n or secs else None
  except Exception:
    return None


def _note_ledger(name, payload, sid, ops, ts):
  """Count a turn at a prompt; at the end of a run write the tool calls and active time the
  run-end op owned (see _flush_of) to the usage ledger. A tool start only bumps a counter on
  the record, so PreToolUse never touches the ledger. The ledger module is imported only when
  there is something to write. Never raises."""
  try:
    if name == "UserPromptSubmit" and not _str(payload.get("agent_id")):
      from . import ledger
      ledger.note_turn(sid, now=ts)
    for op in ops:
      n, secs = op.get("flushed") or (0, 0)
      if n or secs:
        from . import ledger
        if n:
          ledger.note_tool(sid, n, now=ts)
        if secs:
          ledger.note_active(sid, secs, now=ts)
  except Exception:
    pass


def _estimate(name, payload, env, sid, changed):
  """Ask the progress estimator whether a checkpoint is due: after a tool, and for a final
  grade once the Stop is stored. Top-level interactive agents only. With the estimator off
  this is one settings read, and the module is not imported."""
  try:
    if _str(payload.get("agent_id")) or not _interactive(env) or not _str(env.get("TMUX_PANE")):
      return
    final = name == "Stop" and changed
    if name != "PostToolUse" and not final:
      return
    from . import config
    if not config.load().get_bool("estimator"):
      return
    from . import estimator
    if final:
      estimator.maybe_spawn(sid, purpose="final")
    else:
      estimator.maybe_spawn(sid)
  except Exception:
    pass


def _apply_count(op):
  """Bump a counter on an existing record, touching nothing else (no state, no ts, no
  publish). Never creates or revives a record."""
  def fn(rec):
    if rec is None or rec.get("state") == state.GONE:
      return rec
    return dict(rec, **{op["count"]: (rec.get(op["count"]) or 0) + 1})

  store.update(op["id"], fn)
  return False


def _first_line(e):
  return (str(e).splitlines() or [type(e).__name__])[0]


def _arm_alarm():
  """Arm the hang guard; returns the function that disarms it."""
  try:
    old = signal.signal(signal.SIGALRM, lambda *_: os._exit(0))
  except (AttributeError, ValueError):
    return lambda: None  # no SIGALRM here, or not the main thread
  signal.alarm(HOOK_TIMEOUT)

  def disarm():
    signal.alarm(0)
    signal.signal(signal.SIGALRM, old)
  return disarm


def run(argv, stdin=None, environ=None, clock=time.time):
  """Exit code of `swd hook claude <Event>`: always 0."""
  ts = clock()
  disarm = _arm_alarm()
  try:
    return _run(argv, stdin, environ, ts)
  finally:
    disarm()


def _run(argv, stdin, environ, ts):
  try:
    env = os.environ if environ is None else environ
    if env.get("SWD_ESTIMATOR") not in (None, "", "0"):
      return 0
    if len(argv) != 2 or argv[0] != "claude" or argv[1] not in KNOWN:
      if len(argv) < 2 or argv[0] != "claude":
        sys.stderr.write("swd hook: usage: swd hook claude EVENT\n")
      return 0
    stdin = sys.stdin if stdin is None else stdin
    if getattr(stdin, "isatty", lambda: False)():
      return 0
    raw = stdin.read(MAX_STDIN)
    try:
      payload = json.loads(raw)
    except (ValueError, RecursionError):
      return 0
    if not isinstance(payload, dict):
      return 0
    changed = False
    alerts = {}
    sid = _str(payload.get("session_id")) or _str(env.get("CLAUDE_CODE_SESSION_ID"))
    launch = _str(env.get("CLAUDE_PROJECT_DIR"))
    ops = plan(argv[1], payload, env, ts)
    if argv[1] in _RUN_ENDS and not _str(payload.get("agent_id")) and ops and "ev" in ops[0]:
      ops[0]["flush"] = True
    bg = sid if bg_claude.job(env) else None
    with bg_claude.in_its_tmux(bg):
      try:
        for op in ops:
          if "count" in op:
            _apply_count(op)
            continue
          if op.get("end_children"):
            changed = _end_children(op["id"], ts) or changed
            continue
          if op.get("label_from"):
            desc = _pop_pending(op["label_from"], ts)
            if desc:
              op["ev"]["label"] = desc
          changed = (_apply_meta(op, launch) if "meta" in op else _apply_state(op, alerts, launch)) or changed
      finally:
        # the alert first: it is what the user is waiting for; the publish can follow. In a
        # finally so a later op's exception cannot drop alerts whose markers are already stored
        emit.deliver_alerts(alerts)
    if bg:
      changed = bg_claude.adopt(bg, ts) or changed
    elif argv[1] == "SessionEnd":
      changed = bg_claude.release(state.coerce_pid(env.get("CLAUDE_PID"))) or changed
    if changed:
      with bg_claude.in_its_tmux(bg):
        emit.safe_publish()
    if sid:
      _note_ledger(argv[1], payload, sid, ops, ts)
      _estimate(argv[1], payload, env, sid, changed)
  except BaseException as e:
    try:
      sys.stderr.write("swd hook: %s\n" % _first_line(e))
    except Exception:
      pass
  return 0
