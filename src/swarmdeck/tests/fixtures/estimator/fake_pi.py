#!/usr/bin/env python3
"""Fake `pi -p --mode json` for tests: linked as `pi` in a folder on the PATH.

FAKE_LOG: file to append a JSON record of the call to. FAKE_PI: a JSON list of the answers, each
{text, usd, stopReason, tokens}; by default one good answer to the system prompt it got.
FAKE_RAW: print this instead. FAKE_SLEEP and FAKE_EXIT as in fake_model.py. FAKE_KILL: end by a
signal instead of an exit.
"""
import json
import os
import signal
import sys
import time

argv = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as f:
  f.write(json.dumps({"argv": argv, "stdin": sys.stdin.read(), "cwd": os.getcwd(), "files": os.listdir("."),
                      "marker": os.environ.get("SWD_ESTIMATOR"), "offline": os.environ.get("PI_OFFLINE"),
                      "tmux": os.environ.get("TMUX"), "pane": os.environ.get("TMUX_PANE")}) + "\n")
time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
code = int(os.environ.get("FAKE_EXIT", "0"))


def leave():
  sys.stdout.flush()
  if "FAKE_KILL" in os.environ:
    os.kill(os.getpid(), signal.SIGKILL)
  sys.exit(code)


if "FAKE_RAW" in os.environ:
  sys.stdout.write(os.environ["FAKE_RAW"])
  leave()

good = {"pct": 42, "milestones_done": [1], "next": "write the tests", "confidence": 0.7}
if "3 to 7" in argv[argv.index("--system-prompt") + 1]:
  good.update(milestones=["read", "write", "check"], short_title="parser", milestones_done=[])
answers = json.loads(os.environ.get("FAKE_PI", "null")) or [{"text": json.dumps(good), "usd": 0.0002}]


def out(event):
  print(json.dumps(event))


out({"type": "session", "version": 3, "id": "x", "cwd": os.getcwd()})
out({"type": "agent_start"})
out({"type": "message_end", "message": {"role": "user", "content": [{"type": "text", "text": argv[-1]}]}})
for a in answers:
  n = a.get("tokens", 1)
  message = {"role": "assistant", "provider": "openrouter", "model": "deepseek/deepseek-v4.1-flash",
             "content": [{"type": "thinking", "thinking": "hm"}, {"type": "text", "text": a["text"]}] if a["text"] else [],
             "usage": {"input": 900 * n, "output": 80 * n, "cacheRead": 100 * n, "cacheWrite": 5 * n,
                       "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": a["usd"]}},
             "stopReason": a.get("stopReason", "stop")}
  out({"type": "message_update", "usage": message["usage"], "assistantMessageEvent": {"type": "text_delta", "delta": a["text"]}})
  out({"type": "message_end", "message": message})
  out({"type": "turn_end", "message": message, "toolResults": []})
out({"type": "agent_settled", "aborted": False})
leave()
