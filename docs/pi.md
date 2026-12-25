# pi

The pi extension in `integrations/pi/` turns pi's events into `swd emit` calls, so a pi session shows on the deck as a Claude Code one does: tab, tile, dashboard and alerts. It was recorded against pi 1.11.0.

## Install

`install.sh --pi` ([install.md](install.md)) does it, and `--uninstall` then removes it again. By hand:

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
| `ui_prompt_start` during a run: `confirm`, `input`, `editor`, `select`, `custom` | `wait` (`permission`, `input`, `input`, `question`, `question`) until `ui_prompt_end`; then the tool in flight shows again. A `custom` one counts only when a tool is in flight as it opens, and its wait ends with the last tool in flight |
| `session_before_compact`; `session_compact`, `session_compact_failed` | `compact`; `compact_end` |
| `agent_settled` | `done`, `interrupt` after Escape, `error` when the last answer failed |
| `session_shutdown`, except a reload | `end`, waited for up to 2 s; an event still being stored is let finish within that |

The session name goes along as `label`, the context use with `prompt` and `done`, and the path of the session file, when there is one, as `transcript` with `spawn` and `prompt`. No prompt, tool argument, result or dialog title is sent. Events go one at a time; a tool call that starts and ends while an earlier event is still being stored is not sent, unless its end carries new totals.

## Spend

pi sessions count in `swd stats` and in today's spend, and the drill-in shows their model, context and tokens. The extension adds up what pi's footer and `/session` add up (answers, tool results with a usage of their own, `appendUsage` entries, compaction and branch summaries) and sends the running totals with `spawn`, `prompt`, `done`, `error`, `interrupt`, `end`, and with `tool_end` when they changed. The cost is pi's own; a model without a price has tokens and no cost. A side call pi records as a `usage` entry counts under the model of the answers, not its own. A resumed or forked session starts from what it had spent.

A background run of pi-subagents that loads the extension books its own session, and `bg_wait` hands its usage to the parent too. Such a run adds a `swarmdeck` entry to its session file, and the parent leaves out the runs whose file has one, or cannot be read (pi-subagents deletes forked ones after 7 idle days). So the parent can show less on the deck than in its footer, while the total over both is right. A foreground run has no session of its own and counts in its parent.

Limits: a tool call that was not sent is not in the tool count, a run over before its `prompt` was stored is not counted as a turn, and what a resumed session spent while swarmdeck was not loaded counts on the day it is resumed. A background run without the extension whose session file cannot be read is not counted at all. With two pi processes on one session only the larger total counts, and the smaller share is booked at the next resume.

## Estimator

With the [progress estimator](estimator.md#pi-sessions) on (it is off by default) swd reads the session file and shows steps, a percentage and a short title for a pi session too. That sends text of the session to the provider in `estimator_model_pi`, by default OpenRouter, whatever model the session itself runs on. A session without a file (`--no-session`) and a headless one are not graded.

## Questions and dialogs

pi reports one prompt span for all the dialogs that are open at once. A questionnaire such as [rpiv-ask-user-question](https://www.npmjs.com/package/@juicesharp/rpiv-ask-user-question) is a `custom` dialog opened by its tool, so it shows as `waiting`. A panel that the user opens while a tool runs shows as `waiting` too, until that tool ends.

A panel that opens a `custom` dialog and keeps it open, such as a side panel, is not taken as a wait when it opens with no tool in flight. While it is open pi reports no other dialog, the questionnaire included, and the agent stays `running`.

## Subagents and headless runs

Only the TUI takes its tmux pane. `pi -p`, RPC and JSON runs are headless.

The extension puts its session id in `SWD_PI_SESSION`. A headless pi that inherits it (`pi -p` from the bash tool, a background run of pi-subagents) is listed under that session. A run nested more than one level inside a pi-subagents runner is listed under the same session or one of its subagents.

A foreground run of pi-subagents happens inside the parent's process without your extensions, so it does not show: the parent is `running` the `subagent` tool. A background run loads the extensions of your settings, so it shows only when swarmdeck's was installed with `pi install`, not loaded with `--extension`.

A reload of an idle session shows it as new until its next prompt.

## Not yet

No `progress` tool for pi, and no list of past sessions. The [face picker](cli.md) does know the folders pi has run in, from the names, times and header lines of its session files, never a message. It looks in `sessions` in pi's agent folder (`PI_CODING_AGENT_DIR`, else `~/.pi/agent`) and in a session folder of your own (`PI_CODING_AGENT_SESSION_DIR`, else `sessionDir` in that agent folder's `settings.json`), as swd's environment has them. Not found there: a folder named with `--session-dir`, a relative path, or a project's own `sessionDir`. In a session folder of your own only the 500 newest sessions are read.
