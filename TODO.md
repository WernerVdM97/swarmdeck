# TODO

File and line references are checked against `src/swarmdeck/`. Tick items rather than renumbering. The O numbers (O1 to O12) are stable item ids.

## backlog

- [ ] improve colours, especially hourglass
- [ ] help button bottom right, explain symbols and keys
- [ ] keys footer?

## Bugs

- [ ] A session opened from agent view does not get the tab of the pane that shows it (seen on 0.2.0, Claude 2.1.358, tmux 3.7b, macOS). The dashboard and the tile do count it
  - to reproduce: start `claude` in a pane, press the left arrow on the empty session, open another background session from agent view. Claude stops the empty one
  - result: the tab has no face or state at all. If the first job is still alive, the tab should stay on that one instead, so it shows the wrong session (so far only in a test)
  - cause: Claude does not update `parkedJobId` in `sessions/<pid>.json` when the viewer opens another job, so `bg_claude.adopt` finds no viewer for it, and `_attached` only knows `claude attach <id>`. Once the first job ends, no record holds the pane
  - for a fix: the pane title was the job's `name` (`jobs/<id>/state.json`), which could tie them when the pane's claude has a `parkedJobId` and exactly one job has that name. `settle` also has to stop trusting `view_pid` alone, as that process stays the same

## Agent lifecycle

- [x] Long-idle agents sleep once the cache runs cold: the `asleep` state (zzz) and a snowflake on the row. The old icon only counted down the last ten warm minutes and went away when the cache was cold
- [x] Dashboard "reset" key: `r` clears stale rows and finished subagents after a yes, and keeps every agent whose process is alive (`state.plan_reset`, `reap.py`)

## Headless and background sessions

- [x] Stop (`s`, `claude stop`) and remove (`x`, hides only, never `claude rm`) from the dashboard, and exited sessions in its list
- [ ] Background sessions, what is left
  - not checked: stopping a session that a pane shows, and Enter on an exited one
  - `s`, `x` and `r` are keys only: no tap target on a phone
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
- [x] O6b, ledger and cost for pi: running totals on `swd emit`, counted as pi's footer counts them
- [x] O6b, the rest of the pi adapter: the estimator for pi (DeepSeek Flash through `pi -p`), `harness_pi.py` (the folders pi ran in, for the face picker), `install.sh --pi`, the extension in the pi presets, and the glyph widths on Linux (every glyph as wide as tmux makes it, tmux 3.5a and 3.7b)
- [x] When the tool that started last ends first, the row shows the earlier one that still runs
- [ ] O7, pulse reports to swd: `swd emit` from the pulse task runner, guarded by `command -v swd`, shows as headless
- [ ] Compaction details

## Checks (do last)

- [ ] O8, popup border title `swd` sometimes missing (paused). tmux draws the border; your guess is the Claude pane behind repainting. Test over a pane that repaints constantly
- [ ] O9, phone probes from a phone SSH client: bell, OSC 9 banner and focus over ssh (`swd alert --test`), and the `prefix a` popup at 62 columns with taps
- [ ] O10, watch the 15 Dec estimator and layout changes in real use: drift only after 2 grades, goal context for short prompts, sticky done steps, the denser drill-in
- [x] O11, the task-list roadmap: dropped, the estimator is the only source of steps

## Release

- [ ] For the notes of the next release: `install.sh --pi` needs that release (v0.2.0 has no pi extension), the todo list is gone, and with `estimator 1` the text of pi sessions now goes to the model in `estimator_model_pi` too
- [x] Fast-forward `main` from `dev` and release `v0.1.1` with a GitHub release (the installers use `releases/latest`). Your push and your call

## Closed, do not reopen

Resume cost (`--resume` keeps the session id and restores `total_cost_usd`); the ledger writes the day file before the index on purpose; a PreToolUse blocked by a deny rule keeps the agent running until Stop; `kill-window` and `kill-session` fire no hook (reaped at the next tick); `WIDE_CLI` stays 90.

## Left behind on purpose

Tracked with the dotfiles, not here: `SWARMDECK_REF` and the plugin `ref` switch, the optional swd pill in the nocap bar. Tile and tab rendering under onebar, including the click on the swd tile, is in tmux-onebar's TODO.md.
