# pi

The pi extension in `integrations/pi/` turns pi's events into `swd emit` calls, so a pi session shows on the deck as a Claude Code one does: tab, tile, dashboard and alerts. It was recorded against pi 1.11.0.

## Install

```sh
pi install ~/.local/share/swarmdeck/current/integrations/pi
```

`swd doctor` says whether pi's `settings.json` lists it. To try it for one run, or with `--no-extensions`, pass `--extension ~/.local/share/swarmdeck/current/integrations/pi`. It needs `swd` on your PATH; without it the extension does nothing.

## What it sends

| pi | swd |
| --- | --- |
| `session_start`, any reason | `spawn` |
| the first `agent_start` of a run | `prompt` |
| `tool_execution_start`, `tool_execution_end` | `tool_start`, `tool_end`; calls made by another tool are left out |
| a call of `ask_user_question` | `wait` (`question`) until the call ends, and until the last one ends when several are open |
| `ui_prompt_start` during a run: `confirm`, `input`, `editor`, `select` | `wait` (`permission`, `input`, `input`, `question`) until `ui_prompt_end`; then back to the question of an open `ask_user_question`, else the tool in flight shows again |
| `session_before_compact`; `session_compact`, `session_compact_failed` | `compact`; `compact_end` |
| `agent_settled` | `done`, `interrupt` after Escape, `error` when the last answer failed |
| `session_shutdown`, except a reload | `end`, waited for up to 2 s |

The session name goes along as `label` and the context use with `prompt` and `done`. No prompt, tool argument, result or dialog title is sent. Events go one at a time; a tool call that starts and ends while an earlier event is still being stored is not sent.

## Questions and dialogs

pi reports one prompt span for all the dialogs that are open at once. A side panel such as pi-sidepanel is a `custom` dialog that stays open for as long as it shows, so:

- `custom` dialogs are not taken as waits. The questionnaire of [rpiv-ask-user-question](https://www.npmjs.com/package/@juicesharp/rpiv-ask-user-question) is found by its tool call instead. Another extension's `custom` dialog does not show as `waiting`.
- While such a panel is open, pi reports no `confirm`, `input`, `editor` or `select` dialog either, and the agent stays `running`.

## Subagents and headless runs

Only the TUI takes its tmux pane. `pi -p`, RPC and JSON runs are headless.

The extension puts its session id in `SWD_PI_SESSION`. A headless pi that inherits it (`pi -p` from the bash tool, a background run of pi-subagents) is listed under that session. A run nested more than one level inside a pi-subagents runner is listed under the same session or one of its subagents.

A foreground run of pi-subagents happens inside the parent's process without your extensions, so it does not show: the parent is `running` the `subagent` tool. A background run loads the extensions of your settings, so it shows only when swarmdeck's was installed with `pi install`, not loaded with `--extension`.

A reload of an idle session shows it as new until its next prompt.

## Not yet

No `progress` tool, estimator, ledger or cost for pi, and no list of past sessions.
