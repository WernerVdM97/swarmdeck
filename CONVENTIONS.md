# Adapter conventions

How to connect an agent harness to swarmdeck. An adapter turns whatever its harness exposes (hooks, an extension API, log lines) into `swd emit` calls. swarmdeck does the rest: state, tmux, dashboard, alerts. Claude Code is the reference adapter: `swd hook claude EVENT` (`src/swarmdeck/hook_claude.py`) with the plugin in `integrations/claude/`. The pi adapter (`integrations/pi/`) is the second: an extension that calls `swd emit` itself.

## Events

One event per call. State follows from the event; the adapter never sets state directly.

| Event | Means | Resulting state |
| --- | --- | --- |
| `spawn` | the session exists, nobody has prompted it | `spawned` (only from `idle`) |
| `prompt` | the user sent a prompt, a run starts | `running` |
| `tool_start` | a tool call began | `running` |
| `tool_end` | a tool call finished | `running` (only from an active state); the tool shown stays when it was another call that ended |
| `compact` | context compaction began | `running`, with the tool shown as `compacting` |
| `compact_end` | compaction finished | `running`, or `idle` after a manual compaction (only after `compact`) |
| `wait` | the agent needs the user: permission, a question, input | `waiting` |
| `done` | the run finished | `done` (only from an active state) |
| `error` | the run failed | `error` |
| `interrupt` | the user interrupted | `idle` (needs an existing record) |
| `seen` | the user looked at a finished run | `idle` (only from `done` or `error`; needs a record) |
| `end` | the session is over | the record is reaped |

States, most urgent first: `waiting`, `error`, `done`, `quiet`, `delegating`, `running`, `spawned`, `idle`, `asleep`. `quiet` is not an event: `swd tick` derives it when a running agent has been silent for five minutes with no tool in flight, and settles a `spawned` session nobody prompted for ten minutes to `idle`, as it does a subagent silent for 30 minutes (it died without a `done`). `delegating` is not one either, and no record holds it: it is how a `done` or `idle` parent shows while a subagent still works, so end every subagent with `done` or `end`. `asleep` is derived in the same way: an `idle` agent whose prompt cache is known to be cold. An event that does not apply (a `done` for an agent that is idle, a late `tool_end` after an interrupt) is accepted and ignored, never an error.

## Calling it

```sh
swd emit --id SESSION --event prompt --pane "$TMUX_PANE" --cwd "$PWD" --pid "$AGENT_PID" --source myharness
echo '{"id":"SESSION","event":"tool_start","tool":"Bash","tool_id":"t1"}' | swd emit -
```

Flags and JSON keys are the same. With a lone `-` swd reads one JSON object from stdin first, and flags override it. A flag takes `--name value` or `--name=value`; a boolean one alone (`--headless`, `--again`) means true.

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | string, required | the agent's stable identity, see below |
| `event` | string, required | one of the events above |
| `ts` | seconds | when it happened; milliseconds are accepted when above 1e11; omitted means now; a future time is clamped to now |
| `pane` | string | the tmux pane id (`%3`) the agent runs in |
| `window` | string | the tmux window id, when known |
| `pid` | integer | the agent process, never the adapter's shell |
| `cwd` | string | the working directory; swd resolves the git repo from it. The first one an agent sends fixes its face for life, so send the folder it was started in with `spawn` |
| `source` | string | the harness's lowercase name, the same as its `integrations/<harness>/` folder (`claude`); swd gates harness-specific work on it |
| `headless` | boolean | no interactive UI: counted, and listed in a group of its own |
| `bg` | string | the harness's id for an interactive session that runs in the background, without a pane: listed with the agents, with a background glyph. A later event with a `pane` clears it |
| `parent` | string | the parent agent's `id`, for a subagent |
| `tool`, `tool_id` (`--tool-id`) | string | the tool name and a unique id per call; `tool_end` and `wait` match on the id |
| `kind` | string | for `wait`: `permission`, `question` or `input` |
| `label` | string | a short title for the agent or subagent |
| `transcript` | string | the absolute path of the session's own log file; only the estimator reads it, and only for a harness it knows |
| `progress` | number or text | for example `2/5` |
| `estimate` | number | estimated completion, in percent |
| `context` | number | context window use, in percent |
| `model` | string | the model id as `swd stats` should show it, short and without the provider |
| `usd`, `tokens_in`, `tokens_out`, `cache_read`, `cache_write` | number | the session's running totals, see [Spend](#spend); `tokens_in` is without the cache |
| `again` | boolean | a `tool_start` that shows a call again after a dialog, not a new call |

Unknown flags are an error; unknown JSON keys are kept on the record unless swd owns them. The state machine's own fields (`state`, `state_since`, `tool_since`, `ticks`, `est` and the like) cannot be set from outside.

Exit codes: `0` done, including events that were stale or ignored; `1` an internal failure (the state directory is unwritable, say); `2` invalid input, with one line on stderr. Both non-zero codes are for the adapter's own log: it must not pass them on to the agent.

## Spend

A session that sends any of the totals, or `model`, goes into the usage ledger ([docs/ledger.md](docs/ledger.md)): `swd stats` and today's spend.

- Totals are cumulative for the session, never the last message's. Only growth counts, and a total that goes down counts nothing.
- The first sighting of a session is its starting point, not spend. Send them with `spawn`: 0 for a new session, what it had spent already for a resumed or forked one.
- Without a price send the tokens and no `usd`.
- A switch of model counts under each: send `model` with the totals, naming the model that did the spending.
- Send them with any event; `spawn` and `end` alone are enough. On such events `prompt` also counts a turn, and `done`, `error`, `interrupt` and `end` book the run's tool calls (its `tool_start`s) and active time. An event with neither totals nor `model` books nothing.
- A spend must be sent once. If a parent is handed the usage of a subagent that has its own session on the deck, leave it out of the parent's totals.

A bad value (negative, not a number, absurdly large) is dropped and the event still applies. An older swd keeps the unknown JSON keys and books nothing.

## Behaviour rules

1. Never fail the agent. An adapter swallows every error, exits 0 to the harness and prints nothing into the agent's context. Some harnesses feed a hook's stdout back to the model.
2. Never block the agent. Run asynchronously, except for the end event: `end` is the one call that should finish before the harness exits, so the record is reaped (Claude's `SessionEnd` is synchronous with a 2 second timeout).
3. Be safe when late or out of order. Send the time the event happened as `ts`: swd drops an event older than the stored one as stale, so an async call that lands after its successor cannot undo it. A stale `tool_end`, or one for a call other than the one waited on, still takes its own call (`tool_id`) off the record, and moves neither state nor time. After `end` only a newer `spawn` revives an agent.
4. Guard for a missing swd. `command -v swd >/dev/null 2>&1 && swd emit ...; true`. A machine without swarmdeck must behave as before.
5. Pick one stable `id` per agent and use it for every event. Use the harness's session id. A subagent gets its own `id` and `parent` set to the parent's; when the harness gives it none, derive one from the parent id and the subagent's own. Never use the working directory or the process id as the `id`: both repeat.
6. Find the pane from `$TMUX_PANE`. A run with no pane, or one that inherits the pane of the process that started it without being interactive (Claude's `claude -p` does), should send `--headless` and no pane.
7. Send the agent's own pid. A hook or extension often runs in a short-lived shell: find the agent's pid (an environment variable the harness sets, or a parent walk), because swd reaps records whose process has gone.
8. Do not send content. No prompt, no tool input, no tool result. `label` is a short title, not a transcript, and `transcript` is a path, not the text.
9. Send `wait` when the agent needs the user, with the tool and its id so the matching `tool_end` resumes it, and `kind`. Send `done` when the run finishes and `error` when it fails. Send `interrupt` for a user interrupt when the harness reports one.
10. One-time work belongs in `spawn`, not in every event: `cwd` and `source` are cheap, but resolving anything costly (git, a transcript) is swd's job.

## Beyond events

Events are enough for a harness to show up. What swd wants to ask it is in `src/swarmdeck/harness.py`: a `Harness` with defaults that mean "it cannot", so override only what your harness can do.

| Method | Answers |
| --- | --- |
| `sessions()` | its background sessions, running and exited, as `Session` tuples; `None` when it cannot say. The dashboard lists the exited ones |
| `folders()` | where its agents have run, for the face picker: a `Folder(path, last, agent)` each, with the time and the id of the last one or `None`. Read names and folders only, never a conversation |
| `can_stop(rec)`, `stop(rec)` | whether a background session can be stopped, and doing it with the harness's own command: `(went well, why not)` |
| `stop_note` | one line for the question that comes first: what becomes of a stopped session |
| `attach(rec, popup)` | show a background session in a new tmux window |
| `processes()`, `left(...)`, `settle(...)` | the tick's part: which agents have left their pane, and which pane shows a background session |

`sessions` and `stop` run in a thread and may take seconds; `can_stop` runs on a key press, and `folders` before the picker's first screen, so keep it to a few milliseconds. Put the adapter in `src/swarmdeck/harness_<harness>.py` as `ADAPTER` and list it in `ADAPTERS` under its `source`. The UI, the tick and the CLI never name a harness for any of this; `tests/test_harness.py` holds them to it with a made-up second one.

## Layout of an adapter

```
integrations/<harness>/
  README.md             what it hooks, which versions it was recorded against
  <the harness files>   hooks.json, an extension, a plugin manifest

src/swarmdeck/tests/
  fixtures/<harness>/<Event>.json   one recorded payload per event, scrubbed of real names and paths
  test_hook_<harness>.py            the replay tests
```

`integrations/<harness>/` holds only the harness's own files and a README. The replay tests stay under `src/swarmdeck/tests/` so one suite command runs everything. For Claude that is the plugin in `integrations/claude/` (`hooks/hooks.json`, `.claude-plugin/plugin.json`), with `fixtures/claude/` and `test_hook_claude.py`: one JSON payload per hook event, fed to the adapter with a fake clock and a temporary state directory, then the stored record and the tmux options are asserted. pi is all in `integrations/pi/swarmdeck.js`: `test_hook_pi.py` runs it under node (skipped without node) with recorded payloads from `fixtures/pi/`. Do the same for a new harness: record real payloads once, strip anything personal, and replay them in tests that run without the harness installed.

Adapters live in this repository so one change can update the event API and every adapter together. The event core (`emit.py`, `state.py`, `store.py`) never knows a harness: no names, versions or fixtures. Harness-specific code lives in modules named for the harness (`hook_claude.py`, `setup_claude.py`, `bg_claude.py`, `folders_claude.py`, `harness_claude.py`, `folders_pi.py`, `harness_pi.py`, `estimator_pi.py`) or is gated on `source` (the Claude statusline feed in `statusfeed.py`, the `claude -p` estimator calls in `estimator.py`, the wiring in `cli.py`).

## Compatibility

Events and fields are stable within a major version and may be added in minor ones. An adapter already ignores non-zero exits, so an older swd rejecting a newer event is harmless: the event is lost, nothing breaks. `swd --version` prints the installed version (`swarmdeck 0.1.0`) for an adapter or a bug report to quote.

## Checklist for a new adapter

1. Map each harness event to an `swd emit` event; list the ones you ignore and why.
2. Choose `id`, `pane`, `pid` and `headless` as above.
3. Record a payload per event and write replay tests.
4. Wrap every call: silent, async (except `end`), guarded by `command -v swd`.
5. Run `swd doctor` and add a check for the new wiring if it can be detected.
6. Add a row to the integrations table in the README.
7. If it has background sessions, write its `harness_<harness>.py` (see Beyond events).
