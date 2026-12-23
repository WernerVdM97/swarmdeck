"""The agent records as swd shows them: in tmux, the roll-up file, `swd ls` and the dashboard.

What time or the user decides is worked out here and never stored on a record: the agents whose
prompt cache has run out are marked cold (see state.mark_cold). Read on every publish, so this
module imports nothing heavy.
"""
import json
import os
import time

from . import state, store

FACTS_FILE = "facts.json"
MAX_FACTS = 256 * 1024


def facts_path():
  return os.path.join(store.state_root(), FACTS_FILE)


def load_facts():
  """The statusline facts file as a dict, {} when there is none."""
  try:
    with open(facts_path(), "rb") as f:
      d = json.loads(f.read(MAX_FACTS))
  except (OSError, ValueError, RecursionError):
    return {}
  return d if isinstance(d, dict) else {}


def shown(records, now=None):
  return state.mark_cold(records, load_facts().get("cache"), time.time() if now is None else now)
