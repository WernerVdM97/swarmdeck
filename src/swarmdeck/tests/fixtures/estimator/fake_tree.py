#!/usr/bin/env python3
"""Fake estimator model that leaves a grandchild behind: for the timeout test.

Starts `sleep 8` (its pid goes to FAKE_PIDFILE), then sleeps itself.
"""
import os
import subprocess
import sys
import time

sys.stdin.read()
child = subprocess.Popen(["sleep", "8"])
with open(os.environ["FAKE_PIDFILE"], "w") as f:
  f.write(str(child.pid))
time.sleep(8)
