"""One-time copy of the pre-rename state and config into their swarmdeck paths.

Only the default locations are copied: with SWD_STATE_DIR or SWD_CONFIG set there is nothing
to migrate. The old paths are never changed or removed, so an older swd keeps working; when
both exist the new one is used and `swd doctor` lists the old. A copy goes into a temporary
sibling that is renamed into place, so a partial copy never sits at the new path. Nothing
here raises: a failed copy just leaves the new path absent.
"""
import os
import shutil

from . import config, store


def legacy_state():
  return os.path.join(os.path.expanduser("~"), ".local", "state", "swd")


def legacy_config():
  return os.path.join(os.path.expanduser("~"), ".config", "swarm-dash", "swd.conf")


def _copy(old, new):
  parent = os.path.dirname(new)
  if not os.path.isdir(parent):
    os.makedirs(parent, mode=0o700, exist_ok=True)
  tmp = "%s.copying-%d" % (new, os.getpid())
  try:
    shutil.rmtree(tmp, ignore_errors=True)
    if os.path.isdir(old):
      shutil.copytree(old, tmp, symlinks=True)  # copy2: modes kept
    else:
      shutil.copy2(old, tmp)
    os.rename(tmp, new)
  except BaseException:
    if os.path.isdir(tmp) and not os.path.islink(tmp):
      shutil.rmtree(tmp, ignore_errors=True)
    elif os.path.lexists(tmp):
      os.unlink(tmp)
    raise


def run():
  """Copy what is copyable; returns the (old, new) pairs copied."""
  copied = []
  pairs = []
  if not os.environ.get("SWD_STATE_DIR"):
    pairs.append((legacy_state(), store.default_state_root(), os.path.isdir))
  if not os.environ.get("SWD_CONFIG"):
    pairs.append((legacy_config(), config.default_path(), os.path.isfile))
  for old, new, exists in pairs:
    try:
      if exists(old) and not os.path.lexists(new):
        _copy(old, new)
        copied.append((old, new))
    except OSError:
      pass
  return copied


def leftovers():
  """Old paths still present, for `swd doctor`."""
  return [p for p in (legacy_state(), legacy_config()) if os.path.lexists(p)]
