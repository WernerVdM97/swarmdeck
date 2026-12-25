# TODO

File and line references are checked against `src/swarmdeck/`. Tick items rather than renumbering. The O numbers (O1 to O12) are stable item ids.

## backlog

- [ ] improve colours, especially hourglass

## Bugs

None open.

## Agent lifecycle

- [x] Long-idle agents sleep once the cache runs cold: the `asleep` state (zzz) and a snowflake on the row. The old icon only counted down the last ten warm minutes and went away when the cache was cold
- [x] Dashboard "reset" key: `r` clears stale rows and finished subagents after a yes, and keeps every agent whose process is alive (`state.plan_reset`, `reap.py`)

## Headless and background sessions

- [x] Stop (`s`, `claude stop`) and remove (`x`, hides only, never `claude rm`) from the dashboard, and exited sessions in its list
- [ ] Background sessions, what is left
  - not checked: stopping a session that a pane shows, and Enter on an exited one
  - `s`, `x` and `r` are keys only: no tap target on a phone
  - not checked: a viewer that opens another session from agent view. The tab is expected to stay on the first one
  - not checked: `claude --bg` without a prompt, and versions before 2.1.355. Without `parkedJobId` nothing is adopted and the old tab stays frozen
  - `claude attach <name>` is not matched to its pane, only `claude attach <id>`

## Features

- [x] O1, clickable links: Jira keys (with `jira_url` set) and PRs are OSC 8 hyperlinks, and a click opens them or, over SSH, copies them. The swd tile in tmux-onebar opens the dashboard on a click
  - not checked: a tap from a phone, and `xdg-open` on a real Linux desktop or WSL
- [ ] O2, lazy roadmap: call haiku only once a chat's detail is opened, plus a key to force a plan or summary for one session (this covers the on-demand "where is this at?" estimate). Open: what counts as "opened" (selected row, drill-in or pane focus), roadmap only or also a one-line summary, and how stats show the saving
- [x] O4, face picker: `swd faces`, `f` or the `faces` chip. Five glyph sets, a set for new repos, dealing it to all again, folders outside git hidden or in one group
  - possible later: a set per parent folder, or one glyph per worktree
  - not checked: taps from a phone
- [ ] O5, popup fit-to-content (on hold): tmux cannot resize an open popup, so a `swd popup-size` subcommand would size it before `display-popup`
- [x] O6a, pi adapter, events: the extension in `integrations/pi/` ([docs/pi.md](docs/pi.md)) and the `pi` row of `swd doctor`
- [ ] O6b, the rest of the pi adapter: a `progress` tool, the pi estimator (DeepSeek Flash), ledger and cost, `harness_pi.py`, an installer flag, registering the extension with the pi presets; the `python3 -I` glyph-width probe p7b on Linux
- [ ] When the tool that started last ends first, the row shows no tool name while an earlier one still runs. `tool_fps` holds the names of those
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

Resume cost (`--resume` keeps the session id and restores `total_cost_usd`); the ledger writes the day file before the index on purpose; a PreToolUse blocked by a deny rule keeps the agent running until Stop; `kill-window` and `kill-session` fire no hook (reaped at the next tick); `WIDE_CLI` stays 90.

## Left behind on purpose

Tracked with the dotfiles, not here: `SWARMDECK_REF` and the plugin `ref` switch, the optional swd pill in the nocap bar. Tile and tab rendering under onebar, including the click on the swd tile, is in tmux-onebar's TODO.md.
