"""Web links: which are safe to print and open, where a Jira key lives, and following one.

`SWD_OPENER` overrides the command that opens a link, which else is `open` or `xdg-open`.
"""
import base64
import os
import re
import subprocess
import sys

from swarmdeck import tmuxio

# printable ASCII only: a link goes into an escape sequence as it is
_SAFE = re.compile(r"https?://[!-~]+\Z")
MAX = 2000


def safe(url):
  """url when it may be printed and opened, else None."""
  return url if isinstance(url, str) and len(url) <= MAX and _SAFE.match(url) else None


def jira_url(base, key):
  """The page of a Jira key under the `jira_base` setting, None without a usable one."""
  return safe(base.rstrip("/") + "/" + key) if safe(base) and key else None


def _remote():
  """Whether the user sits at another machine. The environment of a pane dates from when the
  pane was made, so tmux is asked who attached last."""
  if os.environ.get("TMUX_PANE"):
    p = tmuxio._tmux(["show-environment", "SSH_CONNECTION"])
    if p is not None and p.returncode == 0:
      return not p.stdout.startswith("-")
  return bool(os.environ.get("SSH_CONNECTION"))


def _copy(url, write):
  # tmux drops an OSC 52 from inside by default, so there it is asked to send one itself
  p = tmuxio._tmux(["set-buffer", "-w", tmuxio._arg(url)])
  if p is None or p.returncode != 0:
    write("\x1b]52;c;%s\x07" % base64.b64encode(url.encode("ascii")).decode("ascii"))
  return "link copied"


def follow(url, write):
  """Open url in the browser, or copy it where no browser can be reached. write: puts text on
  the terminal. Returns what to tell the user, None when the browser says it all."""
  if not safe(url):
    return None
  if _remote():
    return _copy(url, write)
  opener = os.environ.get("SWD_OPENER") or ("open" if sys.platform == "darwin" else "xdg-open")
  try:
    subprocess.Popen([opener, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
  except OSError:
    return _copy(url, write)
  return None
