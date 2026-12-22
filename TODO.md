# TODO

File and line references are checked against `src/swarmdeck/`. Tick items rather than renumbering. The O numbers (O1 to O12) are stable item ids.

## backlog

- [ ] improve colours, especially hourglass

## Bugs

- [x] The popup lists far more agents than there are tabs. Seen 17 Dec 2026: 3 tabs (one agent each), 9 rows: 3 sessions, 1 live subagent and 5 stray idle `main` rows (`<repo> ⑂ main`, 2.5 to 2.7h old)
  - triage: the strays are finished `requestShape: background` subagents of one session. Their records (`swd ls --json`, `~/.local/state/swarmdeck/agents/a*.json`) have a subagent id (`a` + 16 hex) but no `parent`, `agent_type` or `label`, state `idle`, the parent's pane and pid
  - the normal path is fine: a replayed SessionStart, SubagentStart, SubagentStop and a new prompt on a throwaway `SWD_STATE_DIR` leaves a tombstone with its `parent`. So something creates a parentless record under a subagent id. Most likely a `spawn` (`derive_quiet` turns an unprompted parentless `spawned` into `idle` after `NEW_FOR`, 600 s, `state.py:275`) after the parent's next prompt tombstoned the child (`_end_children`, `hook_claude.py:500`). Not confirmed: which hook event, and whether background agents fire hooks without `agent_id`
  - why they never leave: the reaper (`state.py:381`, `reap_reason`) only drops a record with a `parent` whose parent is gone, and the parent's pid and pane are alive
  - the pill showed 3 agents (correct), so only the popup list is affected; compare `swd dash` with the pill's roll-up
  - next: capture raw hook payloads (event, `session_id`, `agent_id`) while a background agent starts and finishes across a new prompt; fix at the source (ignore or parent the event); add a reaper rule for a parentless record whose id is not a session id; add a test in `src/swarmdeck/tests/`
  - done 22 Dec 2026. The event is `SubagentStop`, not a `spawn`: a prompt tombstoned every subagent, running ones too, the tombstone was purged after 60 s, and the late `SubagentStop` (no parent in it) then made a new top-level `done` record, `idle` once seen. Proven by replaying payloads captured from a real `claude -p` run (2.1.355)
  - what tombstoned the five on 17 Dec was not your typing but another subagent's hand-back, which arrives as a prompt (`Another Claude session sent a message: <agent-message ...`). Inferred, not captured as a hook payload: applied to that session's transcript it predicts exactly the five stray ids out of eleven subagents
  - fixed: `SubagentStop` never creates a record, a hand-back carries the run on like a `<task-notification>`, a subagent still running in the background survives a prompt (`bg_agents` on the parent, from `background_tasks` and the Agent tool's reply), and `plan_reap` drops a top-level Claude record whose id is not a UUID (`no_session`)
- [x] After compacting, swd does not show the agent in progress, nor its subagent
  - done 22 Dec 2026. A turn that starts with a compaction fires `UserPromptSubmit` and `PreCompact` together, and the hooks are async: when the compaction was stored first the prompt was dropped as stale, so the agent sat at `idle` or `spawned` for the turn and its `Stop` could be ignored (16 of 40 tries with real hook processes started together, 0 of 120 after the fix). The prompt also hid subagents that were still running (see the item above)
  - also fixed: a compaction at rest (`/compact`, or Claude's idle compaction) could turn the agent into a new session (`spawned`), because `SessionStart` (compact) counted as a spawn
  - the sighting itself was not recorded, so that this was its cause is inferred. Reopen if it comes back
- [x] The tab's progress estimate does not clear once the agent is done. Seen 17 Dec 2026: the idle tab still showed `20` while the popup's progress pill showed `-` and its roadmap had 1 of 5 steps ticked although the answer was finished. Expected: clear it when done, or show the same value in both
  - done 22 Dec 2026: the tab hid it only for `error`, the popup for `done`, `idle` and `error`. Tab, onebar note, `@swd_estimate` and popup now share one rule (`render_tmux.estimate`): no estimate at rest. A measured `d/t` stays
- [x] The native tab's progress estimate shows `30` instead of `30%`: tmux runs the tab text through `strftime` on each of its two expansions. Fix in `render_tmux.py:126` (`_dim_text`): emit four `%` to tmux, eight in the Python string, `"#[italics] %d%%%%%%%%#[noitalics]" % est` (four checked on a throwaway tmux 3.7b server; one or two still show `30`). Update the estimate tests in `tests/test_render_tmux.py` (`:198`, `:361`) and check the muted copy-mode tabs (`@copy_mute_wcf`, `@copy_mute_wsf`). The onebar path (`@onebar_tab_note`) is checked in tmux-onebar's TODO.md
  - done 22 Dec 2026, checked on the screen of a client on a throwaway tmux 3.7b server. `@copy_mute_wcf` and `@copy_mute_wsf` no longer exist in the dotfiles or onebar; a tab with its styles stripped, as onebar mutes it, also shows one `%`
- [x] A finished agent's tab renders reversed under onebar. Not a swarmdeck fault (onebar never sets `window-status-bell-style`, so tmux's `reverse` applies to a tab with a bell flag), but the bell comes from `alert.py` (`alert_bell`). Tracked and diagnosed in tmux-onebar's TODO.md; decide here whether the bell should reach the tab at all
  - decided 22 Dec 2026: the bell keeps reaching the tab, no change here. The fix is in tmux-onebar

## Agent lifecycle

- [x] idle agents with pending propts (half written) should show a little notepad edit icon/status? or substatus like idea. I guess it still falls under idle but is now like a type of idle? idk does this make sense? woudl it be worth grouping in a similar way to what we want to do with in progress idle?
  - dropped 22 Dec 2026
- [ ] Long-idle agents should sleep after the cache runs cold. Also check the cold-cache icon: is it shown at all?
- [x] New state for a parent that has ended its turn but still has live subagents. Seen 17 Dec 2026: `<placeholder-user> skill research` showed `idle` (○) while its "Blind judge, PRs 6-10" subagent was running
  - today the roll-up uses the parent's own state, and subagents only lift it for `waiting` or `error`, and only while the parent is active (`effective_state`, `state.py:332`), so a parent at `done` or `idle` hides working children
  - `idle` and `sleeping` are both wrong. Treat it as running-like and acceptably blocked: no alert, not urgent, not counted as needing you. It must not be called `waiting` (top urgency, drives alerts). Candidates: `delegating`, `blocked`, `holding`; an hourglass glyph with a tier-plain fallback (`glyphs.state_glyph`)
  - needs a slot in `URGENCY` (probably between `running` and `quiet`), the tab, the pill count, the dashboard row and the drill-in, plus `NEW_FOR` and `QUIET_AFTER` rules so it does not decay to `quiet` while children run
  - derived, not stored: the parent's own state stays `done` or `idle`; the roll-up becomes the new state while any child is in `_SUB_LIVE` (`hook_claude.py:49`: `running`, `quiet`) and falls back when the last child ends (a `done` not yet seen must still ring)
  - depends on the stray-subagent bug: orphaned records would keep a parent in this state for ever
  - done 22 Dec 2026: `delegating`, an hourglass in `info`, derived in `state.effective_state`. The `done` bell waits for the last subagent (`emit.release_held`); a killed one stops counting at the end of the turn (`bg_at`) or after 30 minutes of silence (`LOST_AFTER`)
- [ ] Dashboard "reset" key: clear stale records like `swd clear --all` but keep records whose pane and pid are alive and that are not strays, with a confirm. Today only the CLI can clear, and stale records do not recover by themselves (`reap_reason`, `tmuxio._usable` at `tmuxio.py:229`). Seen again 17 Dec 2026: 5 strays at 2.9 to 3.1h, cleared by hand with `swd clear ID`
  - better than a button alone: auto-recover, reaping a parentless record whose id is not a session id after a short grace period (see the stray-subagent bug). This part is done (22 Dec 2026, no grace period needed); the key is not

## Headless and background sessions

- [x] Headless agents: the pill counts them (`▣ 2`) but the full-screen `swd` shows them only as `claude <session id>`: not selectable, clickable or scrollable, and no detail. The record already holds title, repo, model, context, tokens and state, so show them like a tab agent
  - cause: `ctx.headless` rows are drawn after the list as plain lines (`ui/layout.py:610` to `:615`) and `agent()` returns none for them (`ui/layout.py:300`); the compact popup has the same group but the row limit cuts it off
  - needs: selectable rows in the same cursor order, Enter and click opening the drill-in, and scrolling that reaches them
  - done 22 Dec 2026, cause confirmed by failing tests. One scrolled list (`layout.visible_list`) and one cursor order (`Ctx.order`), full screen and popup; Enter and a tap open the drill-in
- [x] Background sessions are not headless. A `claude --bg` session (hosted by the `cc-daemon` as `--bg-pty-host ... --fork-session`) has no `$TMUX_PANE` and lands in the headless group although it is a real agent. `claude -p` runs are the true headless ones
  - tell them apart in the hook: the daemon-hosted process (parent command has `--bg-pty-host`, or whatever `claude agents` uses; not checked) versus `claude -p` (`CLAUDE_CODE_ENTRYPOINT=sdk-cli`, already handled in `hook_claude._interactive`, `:75`). Show them in the normal list with a background glyph
  - jump: no pane, so Enter should run `claude attach <id|name>` in a new tmux window or popup; `claude agents`, `logs`, `stop` and `rm` also exist, so the dashboard could offer stop
  - attaching inside tmux should move the session into that pane's tab: map by tty (the record has `pid`, the pane has `pane_tty`). Needs a probe; unknown whether the hook env then carries `$TMUX_PANE`
  - the tab goes dead: sending a session to the background (`--bg`, fork) leaves the pane running a plain `claude` that only views the daemon's pty (`--session-id <new id> --fork-session --resume <old id>`). Hook events then come from the new id with no `$TMUX_PANE`, so the tab's record (old id, its pane) froze at `idle` while the pane showed a running turn. Inferred from the process tree and timings, not proven
  - fix: when a record is headless and its command line has `--resume <old id>` (or its pty socket is held open by a client on a pane's tty), adopt that old record's pane and drop the old record. Also make the tick drop a record whose pane's foreground process is no longer the process that owns it
  - done 22 Dec 2026, proven with throwaway sessions on 2.1.355. The hook tells them by `$CLAUDE_JOB_DIR`; `$TMUX_PANE` is never there, attached or not. The process tree is no guide: the command line is that of a claimed spare
  - the frozen tab comes from the left arrow, not from `--bg` or `/bg` (`/bg` ends the old session). The pane's `claude` keeps its pid and stays as a viewer, so a check on the pane's process could not have caught it. Its session file names the job it shows (`parkedJobId`), and that is what lets the new record adopt the pane (`bg_claude.adopt`), with the old one's face
  - Enter opens `claude attach` in a new window. A pane that runs it is found by its tty at the next tick. The tick also drops a record whose process has left its pane
- [ ] Background sessions, what is left
  - stop and remove from the dashboard (`claude stop`, `claude rm`)
  - not checked: a viewer that opens another session from agent view. The tab is expected to stay on the first one
  - not checked: `claude --bg` without a prompt, and versions before 2.1.355. Without `parkedJobId` nothing is adopted and the old tab stays frozen
  - `claude attach <name>` is not matched to its pane, only `claude attach <id>`
- [x] `bg-spare` processes show as a headless agent. `claude bg-spare --bg-spare .../spare/<id>.claim.sock` is a pre-warmed spare (inferred from the name and socket path) that never gets a prompt and sits `idle` (seen 17 Dec 2026). Hide a record with no prompt, no transcript and no title whose process command contains `bg-spare`. It comes back on the next hook event if cleared by hand
  - done 22 Dec 2026, but not by the command line: real background sessions run in a claimed `bg-spare` too, and a blank one can be started without it (both seen live). What shows is the blank session agent view keeps ready: one `SessionStart` (`startup`) while its job folder has no `state.json` yet. That event makes no record, its first prompt does
- [x] The full-screen `swd` tab is called `python`
  - done 22 Dec 2026: `tabname.py` wraps the window's `automatic-rename-format` while it runs, only where `automatic-rename` is on. Checked with tmux's own format, onebar's and a per-window one, after a quit, ctrl-c and `kill -9`

## Features

- [ ] O1, clickable links: Jira keys and the PR show but cannot be clicked. A hyperlink field in `ui/cells.py`, OSC 8 output in the CLI (tmux needs `hyperlinks` in `terminal-features`), click-to-open in the popup (`open` on macOS, `xdg-open` on Linux) and a `jira_base` setting (default unset: bare key; for example `https://<your-site>.atlassian.net/browse/<KEY>`). `pr_url` is already stored
- [ ] O2, lazy roadmap: call haiku only once a chat's detail is opened, plus a key to force a plan or summary for one session (this covers the on-demand "where is this at?" estimate). Open: what counts as "opened" (selected row, drill-in or pane focus), roadmap only or also a one-line summary, and how stats show the saving
- [ ] O4, faces picker (deferred): the `faces` chip is a static label. Build a per-repo species picker saved to `faces.json`, or hide the chip until then
- [ ] O5, popup fit-to-content (on hold): tmux cannot resize an open popup, so a `swd popup-size` subcommand would size it before `display-popup`
- [ ] O6, pi adapter, on Linux: `.pi/agent/extensions/swd`, a `progress` tool, registering the extension with the pi presets, the pi estimator (DeepSeek Flash) and ledger; first the `python3 -I` glyph-width probe p7b and the full suite on bash 5 and GNU
- [ ] O7, pulse reports to swd: `swd emit` from the pulse task runner, guarded by `command -v swd`, shows as headless
- [ ] Compaction details
- [x] Do not change the icon when traversing directories
  - done 22 Dec 2026: the face is fixed at the agent's first event by the folder it was started in (`$CLAUDE_PROJECT_DIR`, else the first `cwd`) and kept on its record (`home.py`). A `cd` into another repo swapped it, as did a resume or compaction elsewhere; outside a repo it moved whenever a repo got a face; and for agents without Claude hooks the tab and the dashboard could disagree. A record from before settles at its next event
- [x] Recolour from the 16 hues plus roles: the dashboard still draws with Catppuccin names, so a roles-only palette does not recolour it (review F4, phase 5). Done: swd draws with hue and role names only, and reads the current huemax theme by default
- [x] F5: `swd doctor` should report unknown config keys (spec 2.4). Add `jira_projects` to `config.DEFAULTS` first (it is there now, `config.py:59`), then implement and test the check. Done: `_check_settings` in `cli.py`, tested by `test_unknown_config_keys_warn_with_their_line_numbers` in `tests/test_cli_wiring.py` (checked 22 Dec 2026)
- [x] NF1: the swd Nerd glyph (U+F0BC9) is also nocap's model glyph, so the optional swd segment looks like a second model pill. Needs a glyph choice from you; touches `glyphs.py`, the tile icon and `swd integration nocap`. Decided 22 Dec 2026: keep both glyphs

## Checks (do last)

- [ ] O8, popup border title `swd` sometimes missing (paused). tmux draws the border; your guess is the Claude pane behind repainting. Test over a pane that repaints constantly
- [ ] O9, phone probes from a phone SSH client: bell, OSC 9 banner and focus over ssh (`swd alert --test`), and the `prefix a` popup at 62 columns with taps
- [ ] O10, watch the 15 Dec estimator and layout changes in real use: drift only after 2 grades, goal context for short prompts, sticky done steps, the denser drill-in
- [ ] O11, the task-list roadmap is unverified live: Claude 2.1.347 offers no TodoWrite or Task tools, so only unit tests cover it. Re-check when a Claude version brings them back

## Release

- [ ] Fast-forward `main` from `dev` and release `v0.1.1` with a GitHub release (the installers use `releases/latest`). Your push and your call

## Closed, do not reopen

Resume cost (`--resume` keeps the session id and restores `total_cost_usd`); the ledger writes the day file before the index on purpose; two repos can share a face (8 species, by design); a PreToolUse blocked by a deny rule keeps the agent running until Stop; `kill-window` and `kill-session` fire no hook (reaped at the next tick); `WIDE_CLI` stays 90.

## Left behind on purpose

Tracked with the dotfiles, not here: `SWARMDECK_REF` and the plugin `ref` switch, the optional swd pill in the nocap bar. Tile and tab rendering under onebar, including the click on the swd tile, is in tmux-onebar's TODO.md.
