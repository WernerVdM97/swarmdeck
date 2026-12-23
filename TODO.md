# TODO

File and line references are checked against `src/swarmdeck/`. Tick items rather than renumbering. The O numbers (O1 to O12) are stable item ids.

## backlog

- [ ] improve colours, especially hourglass

## Bugs

None open.

## Agent lifecycle

- [x] Long-idle agents sleep once the cache runs cold: the `asleep` state (zzz) and a snowflake on the row. The old icon only counted down the last ten warm minutes and went away when the cache was cold
- [ ] Dashboard "reset" key: clear stale records like `swd clear --all` but keep records whose pane and pid are alive and that are not strays, with a confirm. Today only the CLI can clear, and stale records do not recover by themselves (`reap_reason`, `tmuxio._usable` at `tmuxio.py:229`). Seen again 17 Dec 2026: 5 strays at 2.9 to 3.1h, cleared by hand with `swd clear ID`

## Headless and background sessions

- [ ] Background sessions, what is left
  - stop and remove from the dashboard (`claude stop`, `claude rm`)
  - not checked: a viewer that opens another session from agent view. The tab is expected to stay on the first one
  - not checked: `claude --bg` without a prompt, and versions before 2.1.355. Without `parkedJobId` nothing is adopted and the old tab stays frozen
  - `claude attach <name>` is not matched to its pane, only `claude attach <id>`

## Features

- [ ] O1, clickable links: Jira keys and the PR show but cannot be clicked. A hyperlink field in `ui/cells.py`, OSC 8 output in the CLI (tmux needs `hyperlinks` in `terminal-features`), click-to-open in the popup (`open` on macOS, `xdg-open` on Linux) and a `jira_base` setting (default unset: bare key; for example `https://<your-site>.atlassian.net/browse/<KEY>`). `pr_url` is already stored
- [ ] O2, lazy roadmap: call haiku only once a chat's detail is opened, plus a key to force a plan or summary for one session (this covers the on-demand "where is this at?" estimate). Open: what counts as "opened" (selected row, drill-in or pane focus), roadmap only or also a one-line summary, and how stats show the saving
- [ ] O4, faces picker (deferred): the `faces` chip is a static label. Build a per-repo species picker saved to `faces.json`, or hide the chip until then
- [ ] O5, popup fit-to-content (on hold): tmux cannot resize an open popup, so a `swd popup-size` subcommand would size it before `display-popup`
- [ ] O6, pi adapter, on Linux: `.pi/agent/extensions/swd`, a `progress` tool, registering the extension with the pi presets, the pi estimator (DeepSeek Flash) and ledger; first the `python3 -I` glyph-width probe p7b and the full suite on bash 5 and GNU
- [ ] O7, pulse reports to swd: `swd emit` from the pulse task runner, guarded by `command -v swd`, shows as headless
- [ ] Compaction details

## Checks (do last)

- [ ] O8, popup border title `swd` sometimes missing (paused). tmux draws the border; your guess is the Claude pane behind repainting. Test over a pane that repaints constantly
- [ ] O9, phone probes from a phone SSH client: bell, OSC 9 banner and focus over ssh (`swd alert --test`), and the `prefix a` popup at 62 columns with taps
- [ ] O10, watch the 15 Dec estimator and layout changes in real use: drift only after 2 grades, goal context for short prompts, sticky done steps, the denser drill-in
- [ ] O11, the task-list roadmap is unverified live: Claude 2.1.347 offers no TodoWrite or Task tools, so only unit tests cover it. Re-check when a Claude version brings them back

## Release

- [x] Fast-forward `main` from `dev` and release `v0.1.1` with a GitHub release (the installers use `releases/latest`). Your push and your call

## Closed, do not reopen

Resume cost (`--resume` keeps the session id and restores `total_cost_usd`); the ledger writes the day file before the index on purpose; two repos can share a face (8 species, by design); a PreToolUse blocked by a deny rule keeps the agent running until Stop; `kill-window` and `kill-session` fire no hook (reaped at the next tick); `WIDE_CLI` stays 90.

## Left behind on purpose

Tracked with the dotfiles, not here: `SWARMDECK_REF` and the plugin `ref` switch, the optional swd pill in the nocap bar. Tile and tab rendering under onebar, including the click on the swd tile, is in tmux-onebar's TODO.md.
