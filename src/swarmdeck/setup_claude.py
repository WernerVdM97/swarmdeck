"""`swd setup claude`: wire swarmdeck's hooks into ~/.claude/settings.json, or take them out.

Only swarmdeck's own hook commands are added or removed. Everything else in the file is kept,
the old file is copied to a timestamped backup first, and the write is atomic. The same
hooks ship in the plugin (integrations/claude/hooks/hooks.json), so the two never run together.
"""
import json
import os
import shutil
import tempfile
import time

EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure",
          "PermissionRequest", "PermissionDenied", "Notification", "SubagentStart",
          "SubagentStop", "PreCompact", "PostCompact", "Stop", "StopFailure", "Interrupt",
          "CwdChanged", "SessionEnd")
# Events an older version added: any run takes them out
RETIRED = ("TaskCreated", "TaskCompleted")
MATCHERS = {
  "Notification": "elicitation_dialog|elicitation_url_dialog|elicitation_response|elicitation_complete",
}
COMMAND = "command -v swd >/dev/null 2>&1 && swd hook claude %s; true"


class SetupError(Exception):
  pass


def settings_path():
  return os.path.join(os.path.expanduser("~"), ".claude", "settings.json")


def entry(event):
  """The settings entry for one event: what hooks.json holds, too."""
  hook = {"type": "command", "command": COMMAND % event}
  if event == "SessionEnd":
    hook["timeout"] = 2  # the one synchronous hook: it must finish before the session closes
  else:
    hook["async"] = True
  out = {"hooks": [hook]}
  if event in MATCHERS:
    out = {"matcher": MATCHERS[event], **out}
  return out


def _load(path):
  try:
    with open(path, "r", encoding="utf-8") as f:
      text = f.read()
  except FileNotFoundError:
    return {}
  except OSError as e:
    raise SetupError("cannot read %s (%s)" % (path, e.strerror or e))
  if not text.strip():
    return {}
  try:
    data = json.loads(text)
  except ValueError as e:
    raise SetupError("%s is not valid JSON (%s); nothing was changed" % (path, e))
  if not isinstance(data, dict):
    raise SetupError("%s is not a JSON object; nothing was changed" % path)
  return data


def _mine(hook, event):
  from .cli import _command_has
  return _command_has({"hooks": [hook]}, event)


def _add(data):
  hooks = data.setdefault("hooks", {})
  if not isinstance(hooks, dict):
    raise SetupError('"hooks" in settings.json is not an object; nothing was changed')
  from .cli import _command_has
  added = []
  for event in EVENTS:
    entries = hooks.setdefault(event, [])
    if not isinstance(entries, list):
      raise SetupError('"hooks.%s" in settings.json is not a list; nothing was changed' % event)
    if any(_command_has(e, event) for e in entries):
      continue
    entries.append(entry(event))
    added.append(event)
  return added


def _exactly_ours(hook, event):
  return hook.get("command") == COMMAND % event


def _remove(data, events=EVENTS + RETIRED, mine=_mine):
  hooks = data.get("hooks")
  if not isinstance(hooks, dict):
    return []
  removed = []
  for event in events:
    entries = hooks.get(event)
    if not isinstance(entries, list):
      continue
    kept, changed = [], False
    for e in entries:
      inner = e.get("hooks") if isinstance(e, dict) else None
      if not isinstance(inner, list):
        kept.append(e)
        continue
      rest = [h for h in inner if not (isinstance(h, dict) and mine(h, event))]
      if len(rest) == len(inner):
        kept.append(e)
        continue
      changed = True
      if rest:
        kept.append(dict(e, hooks=rest))
    if changed:
      removed.append(event)
      if kept:
        hooks[event] = kept
      else:
        del hooks[event]
  if removed and not hooks:
    del data["hooks"]
  return removed


def _backup(path):
  stamp = time.strftime("%Y%m%d-%H%M%S")
  for n in range(100):
    dest = "%s.swarmdeck-%s%s.bak" % (path, stamp, "" if n == 0 else "-%d" % n)
    if not os.path.lexists(dest):
      shutil.copy2(path, dest)
      return dest
  raise SetupError("could not find a free backup name beside %s" % path)


def _write(path, data):
  target = os.path.realpath(path)  # a symlinked settings.json stays a symlink
  folder = os.path.dirname(target)
  os.makedirs(folder, exist_ok=True)
  try:
    mode = os.stat(target).st_mode & 0o777
  except OSError:
    mode = 0o600
  fd, tmp = tempfile.mkstemp(dir=folder, prefix=".settings.", suffix=".tmp")
  try:
    with os.fdopen(fd, "w", encoding="utf-8") as f:
      json.dump(data, f, indent=2, ensure_ascii=False)
      f.write("\n")
      f.flush()
      os.fsync(f.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, target)
  except BaseException:
    try:
      os.unlink(tmp)
    except OSError:
      pass
    raise


def run(remove=False, path=None):
  """Apply or remove; returns the lines to print. Raises SetupError."""
  from .cli import _plugin_enabled
  path = path or settings_path()
  data = _load(path)
  if not remove and _plugin_enabled(data):
    raise SetupError(
      "the swarmdeck plugin is enabled in %s, and its hooks would fire alongside these. "
      "Use the plugin alone, or disable it first (/plugin disable swarmdeck@swarmdeck)." % path)
  changed = _remove(data) if remove else _add(data)
  # nobody asked for this one: a command somebody changed stays
  retired = [] if remove else _remove(data, RETIRED, _exactly_ours)
  if not changed and not retired:
    return ["%s: no swarmdeck hooks to remove" % path if remove
            else "%s: swarmdeck hooks already set up" % path]
  lines = []
  if os.path.exists(path):
    lines.append("backup: %s" % _backup(path))
  _write(path, data)
  if changed:
    lines.append("%s %d events in %s" % ("removed" if remove else "added", len(changed), path))
  if retired:
    lines.append("removed %d retired events from %s" % (len(retired), path))
  return lines
