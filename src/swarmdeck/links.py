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
# in an environment with NUL or, from ps, a space between the variables
_SSH = re.compile(r"(?:^|[\0 ])SSH_(?:CONNECTION|CLIENT|TTY)=[^\0 ]")
_TERM = re.compile(r"(?:^|[\0 ])TERM=")


def safe(url):
  """url when it may be printed and opened, else None."""
  return url if isinstance(url, str) and len(url) <= MAX and _SAFE.match(url) else None


def jira_base(site):
  """The address in front of a Jira key, for the `jira_url` setting: the site, with or without
  /browse, as lidless takes it. None without a usable one."""
  base = safe(site) and site.rstrip("/")
  return safe(base if base.endswith("/browse") else base + "/browse") if base else None


def jira_url(site, key):
  """The page of a Jira key on that site, None without one."""
  base = jira_base(site)
  return safe(base + "/" + key) if base and key else None


def _clients():
  """The tmux clients a click may come from, as (pid, name): only one when it is known which."""
  p = tmuxio._tmux(["list-clients", "-F", "#{client_pid} #{client_name}"])
  if p is None or p.returncode != 0:
    return []
  every = dict(line.split(" ", 1) for line in p.stdout.splitlines() if " " in line)
  pid, pane = os.environ.get("SWD_CLIENT_PID"), os.environ.get("TMUX_PANE")  # the first is set by the popup's key
  if pid not in every and pane:
    # tmux names the client that was used last, and that is the one that clicked
    p = tmuxio._tmux(["display-message", "-p", "-t", pane, "#{client_pid}"])
    pid = p.stdout.strip() if p is not None and p.returncode == 0 else None
  return [(pid, every[pid])] if pid in every else sorted(every.items())


def _over_ssh(pid):
  """Whether a process belongs to an SSH login, None when its environment cannot be read. Linux
  has that in /proc; ps prints it on macOS."""
  try:
    with open("/proc/%s/environ" % pid, encoding="utf-8", errors="replace") as f:
      env = f.read()
  except OSError:
    try:
      env = subprocess.run(["ps", "-Eww", "-o", "command=", "-p", pid], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8",
                           errors="replace", timeout=tmuxio.TIMEOUT).stdout
    except (OSError, subprocess.SubprocessError):
      return None
  if _SSH.search(env):
    return True
  return False if _TERM.search(env) else None  # a tmux client always has TERM


def _remote(clients):
  """Whether the user who clicked sits at another machine, None when that is unclear."""
  if tmuxio._socket_args() is None:
    return bool(os.environ.get("SSH_CONNECTION"))
  where = {_over_ssh(pid) for pid, _ in clients}
  return where.pop() if len(where) == 1 else None


def _copy(url, write, clients=()):
  # tmux drops an OSC 52 from inside by default, so there it is asked to send one itself
  sent = [tmuxio._tmux(["set-buffer", "-w", "-t", name, tmuxio._arg(url)]) for _, name in clients]
  if not sent or any(p is None or p.returncode != 0 for p in sent):
    write("\x1b]52;c;%s\x07" % base64.b64encode(url.encode("ascii")).decode("ascii"))
  return "link copied"


def follow(url, write):
  """Open url in the browser, or copy it where no browser can be reached. write: puts text on
  the terminal. Returns what to tell the user, None when the browser says it all."""
  if not safe(url):
    return None
  clients = _clients()
  remote = _remote(clients)
  if remote is None:
    return _copy(url, write, clients) + ", SSH or not is unclear"
  if remote:
    return _copy(url, write, clients)
  opener = os.environ.get("SWD_OPENER") or ("open" if sys.platform == "darwin" else "xdg-open")
  try:
    subprocess.Popen([opener, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
  except OSError:
    return _copy(url, write, clients)
  return None
