# Claude Code

Claude Code is swarmdeck's reference adapter: `swd hook claude EVENT` reads one hook payload on stdin and turns it into the same events any harness can send with `swd emit`.

## Hooks

Two routes, never both.

- The plugin in `integrations/claude/`: `hooks/hooks.json` for the 17 events. It needs `swd` on your PATH; without it each hook does nothing. Install with `install.sh --claude` or `/plugin install swarmdeck --marketplace WernerVdM97/swarmdeck`.
- The install hint: a second, synchronous `SessionStart` hook runs `hooks/hint.sh` only when `swd` is missing. It prints a `systemMessage` with the install one-liner at most once a day (a stamp file in `${CLAUDE_PLUGIN_DATA}`, or `~/.cache/swarmdeck` when that is unset). A synchronous `systemMessage` is shown to you and stays out of the model's context (checked on Claude Code 2.1.348); it must not become `async`, because Claude Code delivers an async hook's `systemMessage` to the model instead. Every other hook stays silent.
- `swd setup claude`: writes the same entries into `~/.claude/settings.json` after a timestamped backup (`settings.json.swarmdeck-<timestamp>.bak`), leaves every other key and hook alone, and does nothing the second time. Run after an update, it also takes out swarmdeck's own entries for events it no longer uses. `swd setup claude --remove` deletes only swarmdeck's entries. It refuses to install while the plugin is enabled; `--remove` still works then.

Each entry runs `command -v swd >/dev/null 2>&1 && swd hook claude EVENT; true`, with `"async": true` on all but `SessionEnd`, which stays synchronous with `"timeout": 2` so the agent's record is reaped before Claude exits. Only `Notification` has a matcher, for the MCP elicitation types. The events:

`SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `PermissionRequest`, `PermissionDenied`, `Notification`, `SubagentStart`, `SubagentStop`, `PreCompact`, `PostCompact`, `Stop`, `StopFailure`, `Interrupt`, `CwdChanged`, `SessionEnd`.

`Interrupt` needs Claude Code 2.1.335 or later. On older versions leave it out: Claude Code before 2.1.89 ignores a whole settings file that names an unknown event, so check `claude --version` before the hooks reach a machine (2.1.101 or later recommended). `swd doctor` lists the events it expects and reports `Interrupt` as optional.

A hook never fails, prints or blocks: it takes no part in an agent's error handling, exits 0 and writes nothing to stdout.

## Statusline

The statusline JSON carries limits, context, cache and tokens that the hooks do not. Feed it to swd from your statusline command, in the background and guarded:

```sh
command -v swd >/dev/null && ( printf '%s\n' "$input" | swd statusline --mcp "$mcp_count" >/dev/null 2>&1 & )
```

after the block that counts MCP servers (the payload has no MCP count; leave `--mcp` out if your bar does not count them). `swd statusline` prints nothing, always exits 0 and never creates an agent. [nocap](https://github.com/WernerVdM97/nocap) does this for you and reads swarmdeck's `facts.json` back for limits and cache.

`swd doctor` checks that the configured `statusLine` command, or the script it runs, calls `swd statusline`.

## Notes

- A background subagent finishing injects a `<task-notification>` prompt, or an `<agent-message>` one when it hands its report back. swd treats both as the same run: the clock, plan and subagents stay, and a run that had finished resumes. Subagent `SessionStart`, `PreCompact` and `PostCompact` events are ignored, so they cannot reset the parent.
- The cache facts behind `asleep` and the snowflake come from the statusline feed alone (`prompt_cache` in its payload). Without the feed no agent is ever shown as cold.
- A parent shows as `delegating` while background subagents outlive its turn. `Stop` lists the ones still running (`background_tasks`); one that is not listed, or that was in the foreground at an `Interrupt`, no longer counts unless it does something afterwards, so a killed one does not hold the parent. `SubagentStart` fires again when Claude resumes a finished subagent, and it counts again.
- Claude can compact an idle session (`idleCompaction`) or start a turn with a compaction. The first stays idle; in the second the prompt counts even when its async hook is stored after `PreCompact`.
- `claude -p` (headless) inherits `$TMUX_PANE` from the pane that started it. swd detects it and records the run as headless, with no pane.
- Background sessions (`claude --bg`, `/bg`, or the left arrow in a session; checked on 2.1.355) are real agents without a pane. Their hooks carry `$CLAUDE_JOB_DIR` and never `$TMUX_PANE`, even while you are attached. A blank one that Claude keeps ready is left out until it gets a prompt.
- The left arrow gives the session a new id while the pane's `claude` stays on as its viewer. The new record takes over the tab, with its face, when Claude's own session file says that this pane shows it (`parkedJobId`; older versions do not write it, and then the tab stays as it was). If you open another session from that viewer, the tab stays on the first one.
- The dashboard lists exited background sessions from `claude agents --json --all` and stops a running one with `claude stop <id>` (checked with a real session on 2.1.357: it fires `SessionEnd`, the process ends, and the session is listed as exited). It never runs `claude rm`. The listing covers one config folder, the one `CLAUDE_CONFIG_DIR` names where swd runs.
- A pane that runs `claude attach` gets the session's tab at the next `swd tick`, within about 10 s. Attaching by name instead of id is not recognised.
- `swd tick` drops a record whose `claude` still runs but no longer in the pane it was recorded in.
- The trust dialog in a new project defaults to "No, exit"; no hook runs until you accept.
- Resuming a session is safe: Claude restores its cost total (checked on 2.1.347), so only new spend counts.
