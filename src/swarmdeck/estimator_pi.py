"""The pi side of the estimator (see estimator.py): reading a pi session file and calling the
model through `pi -p`. Loaded only for a record whose source is pi.

`lines` turns the entries of a session file into the line shape of a Claude transcript, so
estimator.py's rules for goals, notes and tools hold for both. Only what the user typed, the
assistant's text and tool names are taken over.

The call sends its text to the provider named in `estimator_model_pi`. pi tells the model its
working directory, so the call runs in an empty folder in /tmp: one under the state root would
name the user's home, and TMPDIR can hold the login name.
"""
import json
import os
import re
import tempfile

from . import estimator, state

SETTING = "estimator_model_pi"
# No update check and no catalog refresh; the model is then looked up in pi's own catalog
ENV = {"PI_OFFLINE": "1"}
# The prompt of a run can lie further back than estimator.TAIL_BYTES: a long run, or an image in it
LONG_BYTES = 16 * 1024 * 1024
FAILED = ("error", "aborted")
# As pi writes them, always with an absolute path; one without is the user's own text
_TAG = re.compile(r'<file name="/|<skill name="([^"]+)" location="/')
_FAMILY = re.compile(r"opus|sonnet|haiku")


# ---------- the session file ----------

def _branch(entries):
  """The entries from the last one back to the root, or as far as they are here, oldest first.
  A session file is a tree: what was left through /tree is still in it."""
  entries = [e for e in entries if e.get("type") != "session" and isinstance(e.get("id"), str)]
  by_id = {e["id"]: e for e in entries}
  out, seen = [], set()
  e = entries[-1] if entries else None
  while e is not None and e["id"] not in seen:
    seen.add(e["id"])
    out.append(e)
    parent = e.get("parentId")
    e = by_id.get(parent) if isinstance(parent, str) else None
  return out[::-1]


def _after(text, skill):
  """What follows a block. Its contents can hold a closing tag too, so it goes up to the last one.
  That one can lie in a later block of the other kind, and then it goes up to the end of that."""
  own, other = ("</skill>", "</file>") if skill else ("</file>", "</skill>")
  inside, found, rest = text.rpartition(own)
  if any(bool(t.group(1)) != skill for t in _TAG.finditer(inside)):
    rest = rest.rpartition(other)[2]
  return rest if found else ""


def typed(text):
  """What the user typed, without the files (`@file`) and the skill (`/skill:name`) that pi puts
  into a message; an extension or a piped stdin can come before them. A skill with nothing else
  gives `skill <name>`."""
  name, kept = None, []
  while True:
    tag = _TAG.search(text)
    if not tag:
      break
    kept.append(text[:tag.start()])
    name = name or tag.group(1)
    text = _after(text[tag.end():], bool(tag.group(1)))
  return "".join(kept + [text]).strip() or ("skill " + name if name else "")


def _line(entry):
  """An entry as a transcript line, None when it is not a user or assistant message."""
  message = entry.get("message")
  if entry.get("type") != "message" or not isinstance(message, dict):
    return None
  role, content = message.get("role"), message.get("content")
  if role not in ("user", "assistant"):
    return None
  if isinstance(content, str):
    content = [{"type": "text", "text": content}]
  blocks = []
  for b in content if isinstance(content, list) else []:
    if not isinstance(b, dict):
      continue
    if b.get("type") == "text" and isinstance(b.get("text"), str):
      blocks.append({"type": "text", "text": typed(b["text"]) if role == "user" else b["text"]})
    elif b.get("type") == "toolCall" and role == "assistant":
      blocks.append({"type": "tool_use", "name": b.get("name")})
  return {"type": role, "timestamp": entry.get("timestamp"), "message": {"content": blocks}}


def lines(path, size=None):
  """Transcript lines of the current branch, from the last `size` bytes of a session file."""
  got = (_line(e) for e in _branch(estimator._chunk(path, True, size)))
  return [o for o in got if o is not None]


def goal(path):
  """The goal when the usual tail of the file holds no prompt."""
  if os.path.getsize(path) <= estimator.TAIL_BYTES:
    return None
  return estimator.goal_of(lines(path, LONG_BYTES))


# ---------- the call ----------

def model_of(settings):
  """The model to call, None when the name is not taken: the default would send the text to a
  provider the user did not choose."""
  m = settings.get_str(SETTING)
  return m if isinstance(m, str) and estimator.MODEL_OK.match(m) else None


def argv(prompt, purpose, model):
  """A `pi -p` call that loads nothing of the user's but the credentials and the models."""
  if prompt[:1] in ("@", "/"):  # a file or a command, also after `--`
    prompt = " " + prompt
  # an empty --append-system-prompt keeps the user's APPEND_SYSTEM.md out
  return ["pi", "-p", "--mode", "json", "--model", model, "--thinking", "off", "--no-session",
          "--no-extensions", "--no-tools", "--no-mcp", "--no-skills", "--no-prompt-templates",
          "--no-themes", "--no-context-files", "--system-prompt", estimator.SYSTEM[purpose],
          "--append-system-prompt", "", "--", prompt]


def workdir():
  """A new empty folder, for the caller to remove. Raises OSError."""
  return tempfile.mkdtemp(prefix="swd-", dir="/tmp")


def model_name(model):
  """A model as integrations/pi names it: without the provider, a Claude one by its family."""
  name = model[model.rfind("/") + 1:]
  family = _FAMILY.search(name.lower())
  return family.group(0) if family else name


def _amount(v):
  return v if state.finite_number(v) and v > 0 else 0


def reply(stdout, code=0):
  """(text, usage, usd) from the JSON lines of a call that ended with exit code `code`, None when
  they hold no answer and it is not known what the call cost. text is None for one that failed.
  pi retries, so tokens and cost add up over all the answers, and the last one counts.
  usd is None when unknown: no answer has a cost, or one has tokens or text without a price and
  the rest cost less than COST_FLOOR. It is 0 when pi ended by itself with no answer (no key, an
  unknown provider), or with nothing but errors without tokens or text."""
  ended = 0 <= code <= 128  # pi exits with 129 or 143 on SIGHUP and SIGTERM
  last, usd, priced, errors = None, 0.0, True, True
  usage = {"tokens_in": 0, "tokens_out": 0, "cache_read": 0, "cache_write": 0}
  for raw in stdout.split("\n"):
    if "message_end" not in raw:  # spares parsing every delta
      continue
    try:
      event = json.loads(raw)
    except (ValueError, RecursionError):
      continue
    message = event.get("message") if isinstance(event, dict) else None
    if not isinstance(message, dict) or event.get("type") != "message_end" \
        or message.get("role") != "assistant":
      continue
    last = message
    u = message.get("usage") if isinstance(message.get("usage"), dict) else {}
    tokens = 0
    for k, src in (("tokens_in", "input"), ("tokens_out", "output"),
                   ("cache_read", "cacheRead"), ("cache_write", "cacheWrite")):
      n = int(_amount(u.get(src)))
      usage[k] += n
      tokens += n
    cost = _amount(u["cost"].get("total")) if isinstance(u.get("cost"), dict) else 0
    usd += cost
    used = tokens or message.get("content")  # an answer that broke off has text, but no tokens
    priced = priced and (cost > 0 or not used)
    errors = errors and message.get("stopReason") == "error" and not used
  if last is None:
    # an update without an end is an answer that broke off
    return (None, {}, 0.0) if ended and '"message_update"' not in stdout else None
  if isinstance(last.get("model"), str) and last["model"]:
    usage["model"] = model_name(last["model"])
  content = last.get("content")
  text = "".join(b["text"] for b in content if isinstance(b, dict) and b.get("type") == "text"
                 and isinstance(b.get("text"), str)) if isinstance(content, list) else ""
  if last.get("stopReason") in FAILED or not text.strip():
    text = None
  if not usd:
    return text, usage, 0.0 if errors and ended else None
  return text, usage, usd if priced or usd > estimator.COST_FLOOR else None
