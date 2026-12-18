#!/usr/bin/env python3
"""Fake estimator model for tests: stands in for `claude -p` via SWD_ESTIMATOR_CMD.

Called as `fake_model.py <purpose>` with the prompt on stdin; prints the outer JSON a
`claude -p --output-format json` run would. Behaviour comes from the environment:
FAKE_LOG (file to append a JSON record of the call to), FAKE_REPLY (the model's text),
FAKE_USD, FAKE_EXIT (exit code), FAKE_SLEEP (seconds), FAKE_RAW (print this instead).
"""
import json
import os
import sys
import time

prompt = sys.stdin.read()
log = os.environ.get("FAKE_LOG")
if log:
  with open(log, "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "prompt": prompt,
                        "marker": os.environ.get("SWD_ESTIMATOR"),
                        "pane": os.environ.get("TMUX_PANE")}) + "\n")
time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
if os.environ.get("FAKE_RAW") is not None:
  sys.stdout.write(os.environ["FAKE_RAW"])
  sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
default = {"pct": 42, "milestones_done": [1], "next": "write the tests", "confidence": 0.7}
if sys.argv[1:2] == ["plan"]:
  default["milestones"] = ["read the code", "write the tests", "implement", "verify"]
  default["milestones_done"] = []
  default["pct"] = 0
reply = os.environ.get("FAKE_REPLY", json.dumps(default))
out = {"type": "result", "is_error": False, "result": reply, "total_cost_usd":
       float(os.environ.get("FAKE_USD", "0.0004")),
       "usage": {"input_tokens": 2, "output_tokens": 90, "cache_read_input_tokens": 1000,
                 "cache_creation_input_tokens": 300},
       "modelUsage": {"claude-haiku-fake": {}}}
sys.stdout.write(json.dumps(out))
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
