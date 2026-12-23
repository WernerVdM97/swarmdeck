"""`swd stop-confirmed`: stops a background session once the dashboard's question had its yes.

It is a process of its own, in a session of its own, so that a confirmed stop runs to its end even
when the dashboard, its popup or its terminal closes at once. The record comes on stdin, what
became of it goes to stdout. Not in the usage text: it does not ask, so it is not for typing.
"""
import json
import os
import subprocess
import sys
import tempfile
import time

from . import emit, harness, state, store

END_WAIT = 3.0  # seconds a stopped process gets to exit


def command():
  from .prinfo import _swd
  return [_swd(), "stop-confirmed"]


def start(rec):
  """Start it for `rec`; `result` reads its answer. Raises OSError."""
  with tempfile.TemporaryFile() as f:  # written before the start: nothing is left to do after it
    f.write(json.dumps(rec).encode("utf-8"))
    f.seek(0)
    return subprocess.Popen(command(), stdin=f, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            start_new_session=True, close_fds=True)


def result(p):
  """Wait for what `stop` returned. Raises ValueError when it did not get that far."""
  with p:
    return json.loads(p.stdout.read().decode("utf-8"))


def _over(rec, h):
  """Whether the stopped session has gone, as far as can be told within END_WAIT."""
  pid, end = state.coerce_pid(rec.get("pid")), time.monotonic() + END_WAIT
  while pid and time.monotonic() < end:
    try:
      os.kill(pid, 0)
    except OSError:
      return True
    time.sleep(0.05)
  # its process may serve another session by now: then the harness's own list decides
  return not pid or any(s.bg == rec["bg"] and not s.alive for s in h.sessions() or ())


def stop(rec):
  """[went well, why not, whether the session is over]. Ends its record when it is; else its own
  end event or a later tick does."""
  h = harness.of(rec)
  ok, why = h.stop(rec)
  over = ok and _over(rec, h)
  if over:
    subs = next((subs for top, subs in state._families(store.load_all()) if top["id"] == rec["id"]), [])
    for r in [rec] + subs:
      emit.apply({"id": r["id"], "event": "end"})
    emit.safe_publish()
  return [ok, why, over]


def run():
  out = json.dumps(stop(json.load(sys.stdin)))
  try:
    sys.stdout.write(out + "\n")
    sys.stdout.flush()
  except OSError:
    os.dup2(os.open(os.devnull, os.O_WRONLY), 1)  # the dashboard has closed
  return 0
