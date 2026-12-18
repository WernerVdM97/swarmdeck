# Progress estimator

Optional, and off by default (`estimator 0`): everything else in swarmdeck is free. Turned on (`swd config set estimator 1`, or `e` in the dashboard), it grades an agent's progress against a plan so the dashboard can show steps, a short title, loop and drift warnings.

## Cost

It makes one `claude -p --model haiku` call per checkpoint: a plan once a run is about 8 s old, then a grade every 5 tool calls or 2 minutes (never two tries within 20 s), and one last grade when a run ends that marks each step done, skipped or still to do. A step once graded done stays done. The plan covers only what the latest prompt asks (an investigation is read, trace, write up), with up to three suggested follow-ups and a short title.

Measured cost is about USD 0.0003 warm and USD 0.0013 cold per call (about 1.5K tokens of overhead plus the digest). A hard cap of USD 0.05 per local day (`estimator_cap`) stops it, and `swd stats` shows it as paused; three failed calls end the estimator for that run. The cap fails closed: a call of unknown cost is charged USD 0.002. `swd stats` shows spend per day, model, turn and active hour, plus the cap and the month total.

| Key | Default | Meaning |
| --- | --- | --- |
| `estimator` | `0` | on or off |
| `estimator_cap` | `0.05` | hard spend cap per local day, USD |
| `estimator_model` | `haiku` | model alias handed to `claude -p --model` |
| `estimator_ticks` | `5` | tool calls between grades |
| `estimator_minutes` | `2` | minutes between grades while running |

## What it sends

The goal, the session title, todo state, the last few assistant notes and tool names, at most about 5,000 characters in all, to Anthropic through `claude -p`. The goal is the latest prompt (up to 600 characters); when it is short (under 200 characters) it also carries up to two earlier prompts and the head and tail of the agent message they answer (up to 1,200 characters), so "yes, go" or "sorry continue" is graded against what it agreed to. The goal is at most 2,000 characters.

It runs with no tools, no MCP, no slash commands, no session persistence and an empty working directory under the state root, and carries `SWD_ESTIMATOR=1` so swd's own hooks ignore it. It never sends a tool result, a tool input or a file path.

## What it keeps

With the estimator on, a record keeps the goal it sent until the next prompt, so later grades judge against the same goal. That is the only prompt or agent text swarmdeck stores on disk. The dashboard shows the plan's steps, the estimator's short title and the loop and drift opinions; the hooks detect loops (three identical tool calls in a row) without it.
