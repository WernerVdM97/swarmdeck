# Install

swarmdeck is Python 3.9 standard library only: no dependencies, no daemon. It needs Python 3.9 or newer, and tmux for the tabs and the tile (the dashboard works without it).

## Installer

```sh
curl -fsSL https://raw.githubusercontent.com/WernerVdM97/swarmdeck/main/install.sh | bash
```

To read it first, download it, read it, then run it:

```sh
curl -fsSLO https://raw.githubusercontent.com/WernerVdM97/swarmdeck/main/install.sh
less install.sh
bash install.sh
```

The installer needs no sudo. It downloads the latest release tag to `~/.local/share/swarmdeck/<version>` (under `$XDG_DATA_HOME` when set), points a `current` symlink at it and links `swd` and `swarmdeck` into `~/.local/bin`. It prints every path it writes. Running it again upgrades in place and drops the old version.

| Option | Does |
| --- | --- |
| `--ref REF` | install a branch or tag instead of the latest release (`--ref dev` for the development version) |
| `--claude` | also install the Claude Code plugin; needs the `claude` command on PATH |
| `--pi` | also install the [pi](pi.md) extension; needs the `pi` command on PATH, and a release newer than v0.2.0 or `--ref dev` |
| `--uninstall` | remove everything the installer wrote |
| `--help` | usage |

It checks that `python3` is 3.9 or newer and says what is missing. On macOS without the command line tools it tells you to run `xcode-select --install`. It warns when `~/.local/bin` is not on your `PATH` and when tmux is missing.

Pass options through the pipe with `bash -s --`:

```sh
curl -fsSL https://raw.githubusercontent.com/WernerVdM97/swarmdeck/main/install.sh | bash -s -- --claude
```

## Stable and dev

`main` is stable, and the installer's default is the latest release made from it. `dev` is the cutting edge and may break. To follow it:

```sh
curl -fsSL https://raw.githubusercontent.com/WernerVdM97/swarmdeck/dev/install.sh | bash -s -- --ref dev
```

Run that again to pick up new commits; run the plain installer to go back to stable. For the Claude Code plugin use `claude plugin marketplace add WernerVdM97/swarmdeck#dev`, with TPM `set -g @plugin 'WernerVdM97/swarmdeck#dev'`.

## pip

```sh
pip install .
```

from a checkout installs the `swd` and `swarmdeck` commands too. The installer is the route this project tests most.

## Claude Code

Two ways to wire the hooks, never both (they would fire twice, and `swd doctor` reports it as an error).

1. The plugin. `install.sh --claude`, or:

   ```
   /plugin install swarmdeck --marketplace WernerVdM97/swarmdeck
   ```

   or `claude plugin marketplace add WernerVdM97/swarmdeck` then `claude plugin install swarmdeck@swarmdeck`. The plugin only holds hooks and needs `swd` on your PATH: with `swd` missing the hooks do nothing.

2. `swd setup claude`. It writes the same hooks into `~/.claude/settings.json`, after copying the old file to `settings.json.swarmdeck-<timestamp>.bak`, and touches nothing else. It is safe to run again. `swd setup claude --remove` takes swarmdeck's entries out. It refuses to run while the plugin is enabled.

Details and the statusline feed: [claude.md](claude.md).

## pi

`install.sh --pi`, which may be given together with `--claude`, or by hand:

```sh
pi install ~/.local/share/swarmdeck/current/integrations/pi
```

Details: [pi.md](pi.md).

## Check

```sh
swd doctor
```

prints one line per part (launcher, hooks, statusline, tmux, palette, settings, old paths) with the fix next to anything missing. Run it inside tmux, or the tmux line reads `n/a`.

## Uninstall

```sh
curl -fsSL https://raw.githubusercontent.com/WernerVdM97/swarmdeck/main/install.sh | bash -s -- --uninstall
```

removes the links, the data folder and, if the installer added them, the Claude Code plugin and the pi extension. Your settings (`~/.config/swarmdeck`) and state (`~/.local/state/swarmdeck`) are kept; delete them yourself if you want them gone. If you used `swd setup claude`, run `swd setup claude --remove` first.

## Upgrading from the pre-release `swd`

The first run of any `swd` command copies `~/.local/state/swd` to `~/.local/state/swarmdeck` and `~/.config/swarm-dash/swd.conf` to `~/.config/swarmdeck/swarmdeck.conf`, keeping the permissions. The old paths are never changed or removed, so an older swd keeps working. When both old and new exist, the new one is used and `swd doctor` lists the old; delete them once the old swd is gone.

## Run the tests

`python3 -m unittest discover -s src/swarmdeck/tests -t src` runs the suite, as CI does. `python3 src/swarmdeck/tests/run.py` runs the same tests in a fraction of the time: one process per test file, several at once. Add names to run only the files, classes or tests that contain them. A check that compares the end of the suite with its start sees only its own file here; `discover` covers the whole run.

| Setting | Meaning | Default |
| --- | --- | --- |
| `-j N` or `TEST_JOBS` | test files at once, never more than there are slots | one per core, at most 6 |
| `TEST_SLOTS=N` or `auto` | share N slots with every other run of yours on the machine; `auto` is one per core, at most 6 | off |
| `TEST_SLOTS_DIR` | the folder with the slots | `/tmp/test-slots-<uid>` |

`TEST_SLOTS` helps when several test runs go on at once, in this project or in others: together they never run more test files than there are slots, and they take turns. Use the same number everywhere, as `auto` does: a run with fewer slots can hold up one with more. Any tool can join, the rules are at the top of `src/swarmdeck/tests/run.py`.
