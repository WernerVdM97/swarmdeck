"""The roll-up as a two-line file, for tools that are not tmux (the nocap segment reads it).

$SWD_STATE_DIR/rollup: line 1 the roll-up state word, line 2 the counts as plain text (the
plain tier of @swd_tile_text, headless runs included, no tmux styles); both empty when nothing is running. Written
atomically each time swd publishes (emit and tick), in or out of tmux.
"""
import os
import tempfile

from . import state, store

NAME = "rollup"

# The plain glyph tier, copied from ui/glyphs.py because emit must not import the UI (a test
# pins that); test_rollup checks the two stay equal.
GLYPH = {"running": ">", "waiting": "!", "done": "\u2713", "quiet": "=", "error": "\u2717",
         "idle": "-", "spawned": "+", "delegating": "\u00bb", "asleep": "z"}
TAG = {"loop": "\u21bb", "drift": "\u219d"}


def path():
  return os.path.join(store.state_root(), NAME)


def strings(records):
  """(state, text) for `records`; ("", "") when nothing is running.

  Interactive and headless runs are counted together: outside tmux no agent has a pane, so
  every one of them is headless, and the file has to say something there too.
  """
  records = [r for r in records if state.valid_record(r) and r["state"] != state.GONE]
  g = state.global_rollup(records)
  hl = g.get("headless") or {}
  if not (g.get("total") or 0) + (hl.get("total") or 0):
    return "", ""
  top = state.most_urgent([s for s in (g.get("state"), hl.get("state")) if s])
  counts = {st: (g["counts"].get(st) or 0) + (hl.get("counts", {}).get(st) or 0) for st in state.URGENCY}
  tops = [r for r in records if not r.get("parent")]
  items = []
  for st in state.URGENCY:
    if counts[st]:
      items.append(GLYPH[st] + str(counts[st]))
  for key, n in (("loop", sum(1 for r in tops if r.get("loop"))),
                 ("drift", sum(1 for r in tops if r.get("drift")))):
    if n:
      items.append(TAG[key] + str(n))
  return top, " ".join(items)


def write(records):
  """Replace the file with the roll-up of `records`. Raises OSError on failure."""
  top, text = strings(records)
  target = path()
  folder = os.path.dirname(target)
  os.makedirs(folder, mode=0o700, exist_ok=True)
  fd, tmp = tempfile.mkstemp(dir=folder, prefix=".rollup.", suffix=".tmp")
  try:
    with os.fdopen(fd, "w", encoding="utf-8") as f:
      f.write("%s\n%s\n" % (top, text))
    os.replace(tmp, target)
  except BaseException:
    try:
      os.unlink(tmp)
    except OSError:
      pass
    raise
