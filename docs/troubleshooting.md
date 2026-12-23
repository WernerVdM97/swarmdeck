# Troubleshooting

Start with `swd doctor`, run inside tmux so the tmux line is checked.

- Nothing on the tabs: run `swd doctor`, then `swd ls`. An empty `swd ls` means no events arrived: check the hooks and that the pane has `$TMUX_PANE` (a `claude -p` run has none and shows as headless, a background session has none and shows with a background glyph).
- `hooks` is an `error` in doctor: the plugin and the `settings.json` hooks are both on, so every event fires twice. Run `swd setup claude --remove`, or disable the plugin.
- Esc does not interrupt in the tile: with `editorMode: vim` the first Esc leaves INSERT, and `Interrupt` fires on the second. Without the `Interrupt` hook, Esc mid-tool stays `running` and Esc on a dialog stays `waiting` until the next prompt or session end.
- The trust dialog in a new project defaults to "No, exit"; no hook runs until you accept.
- No banner: run `swd alert --test`, see [alerts.md](alerts.md) for what each terminal needs.
- Alerts never fire for the pane you are looking at (pane, window and client focus). Set `alert_soft 0` to ring anyway.
- Tabs look stale after editing your tmux config: reload it with `tmux source-file`.
- A background subagent finishing injects a `<task-notification>` prompt. swd treats it as the same run: the clock, plan and subagents stay, and a run that had finished resumes. Subagent `SessionStart`, `PreCompact` and `PostCompact` events are ignored, so they cannot reset the parent.
- Enter on a background session does nothing: `claude` is not on the PATH swd was started with, or that version has no `claude attach` (check `claude attach --help`).
- `s` in the dashboard says that this version of claude has no stop command: check `claude stop --help`. The PATH that counts is the one swd was started with.
- After an update the onebar tile or the nocap segment has the accent colour while every agent sleeps: both files are copies that list the states they know, and `asleep` is new to them. Run `onebar rebuild`, and write nocap's `swd.sh` again with `swd integration nocap`.
- Rows that stay although their agent is long over: press `r` in the dashboard, or drop one with `swd clear ID`.
- A background session is missing: you may have removed it with `x`. It is back when it is active again; to see it sooner delete `hidden.json` in the state folder.
- After a tmux server restart, pane ids start again at `%0`. Records are stamped with the server's pid (from `$TMUX`), so `swd tick` drops an earlier server's agents even when their pane id is live again; a record from before the stamp existed relies on Claude's pid.
- `swd doctor` reports `paths` as `warn`: an old `~/.local/state/swd` or `~/.config/swarm-dash` is still there beside the new `swarmdeck` folders. swd copies the old paths and never changes or removes them, so this is only a reminder. The new ones are in use; delete the old ones once the old swd is gone.
- A `jira_projects` key shows odd text such as `UTF-8` as a Jira key: set `jira_projects` to your project keys.
- A Jira key is not underlined and cannot be clicked: set `jira_url` (`swd doctor` shows it), see [configuration.md](configuration.md). A PR without an underline has no address yet, it comes with the agent's next statusline.
- A click on a link copies it and the footer says `SSH or not is unclear`: more than one client is attached, and the popup came from a key binding of your own or from an onebar tile older than your swd. Run `onebar rebuild`, or copy the `-e SWD_CLIENT_PID` part of the binding in `swarmdeck.tmux` (tmux 3.3).
- A click on a link copies it although you are not on SSH: `open` or `xdg-open` is missing. Name another command in `SWD_OPENER` (under WSL for example `wslview`).
- A click on the swd tile in tmux-onebar does nothing: run `onebar doctor`, and see [tmux.md](tmux.md#tmux-onebar-tile).
- Settings are ignored: `swd config list` shows what is read, and `swd config --help` prints the file it reads.
- The hooks do nothing: they run `command -v swd` first, so a missing `swd` is silent. Check `swd` is on the PATH that Claude Code starts with.
