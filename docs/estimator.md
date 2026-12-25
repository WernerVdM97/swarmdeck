# Progress estimator

Optional, and off by default (`estimator 0`): everything else in swarmdeck is free. Turned on (`swd config set estimator 1`, or `e` in the dashboard), it grades an agent's progress against a plan so the dashboard can show steps, a short title, loop and drift warnings. It works for Claude sessions and for [pi](#pi-sessions) ones, with one switch for both: turned on for Claude, it sends the text of pi sessions as well.

## Cost

It makes one `claude -p --model haiku` call per checkpoint: a plan once a run is about 8 s old, then a grade every 5 tool calls or 2 minutes (never two tries within 20 s), and one last grade when a run ends that marks each step done, skipped or still to do. A step once graded done stays done. The plan covers only what the latest prompt asks (an investigation is read, trace, write up), with up to three suggested follow-ups and a short title.

Measured cost is about USD 0.0003 warm and USD 0.0013 cold per call (about 1.5K tokens of overhead plus the digest). A hard cap of USD 0.05 per local day (`estimator_cap`) stops it, and `swd stats` shows it as paused. In daily use a Haiku call came to about USD 0.0005, so the cap lasts about 100 calls, or two and a half hours of agent work. Once it is reached there are no steps until the next day. Three failed calls end the estimator for that run. The cap fails closed: a call of unknown cost is charged USD 0.002. `swd stats` shows spend per day, model, turn and active hour, plus the cap and the month total.

| Key | Default | Meaning |
| --- | --- | --- |
| `estimator` | `0` | on or off |
| `estimator_cap` | `0.05` | hard spend cap per local day, USD, over all sessions |
| `estimator_model` | `haiku` | for Claude sessions: model alias handed to `claude -p --model` |
| `estimator_model_pi` | `openrouter/deepseek/deepseek-v4.1-flash` | for pi sessions: model handed to `pi -p --model` |
| `estimator_ticks` | `5` | tool calls between grades |
| `estimator_minutes` | `2` | minutes between grades while running |

## pi sessions

Every pi session with a pane is graded, whatever model it runs, by the same rules, prompts and cap. What differs:

- The call is `pi -p` with the model in `estimator_model_pi`, by default DeepSeek Flash through OpenRouter. pi uses the login or key it has for that provider. Without one, or without `pi` on the PATH, the calls fail, and three failures end the estimator for that run. A call that fails without an answer (no key, an unknown provider, a refused login) costs nothing, so it leaves the cap to Claude's sessions. One that timed out is charged USD 0.01, and one that was killed or whose answer broke off USD 0.002 when its cost is unknown.
- The checkpoints follow the [extension's](pi.md) `tool_end` and `done` events.
- pi reports the cost: what OpenRouter says it charged, when it says so, else the tokens at the prices in pi's own list. A model that pi does not know gets the prices of another one of that provider, so without a charge from OpenRouter its cost can be booked too low. A model without a price has an unknown cost, so each call is charged USD 0.002.
- pi has no limit on the length of a reply, only the 60 s timeout holds, so choose a cheap model.
- It reads the branch of the session file you are on: nothing you left through `/tree`.

Measured with DeepSeek Flash through OpenRouter, a call costs about USD 0.0001 and takes about 2 s (400 tokens in, 55 to 140 out), and one with a full digest costs about USD 0.00015. So the cap is good for some 350 to 500 calls a day, at about 40 calls per hour of agent work.

## What it sends

For a Claude session the text goes to Anthropic, through `claude -p`. For a pi session it goes to the provider in `estimator_model_pi`: by default OpenRouter, which passes it on to a company that hosts DeepSeek Flash.

> [!IMPORTANT]
> The text of a pi session goes there even when the session itself runs on another provider or on a local model. The estimator is off by default; to keep the text where it is, leave it off or set `estimator_model_pi` to a model you trust with it. A name that swd does not take (over 64 characters, or with other characters than letters, digits and `._:/[]-`) is not replaced by the default, since you chose another provider: no call is made, nothing is booked, and it counts as a failed try. An empty one does the same.

It sends the goal, the session title, the last few assistant notes and tool names, at most about 5,000 characters in all. The goal is the latest prompt (up to 600 characters); when it is short (under 200 characters) it also carries up to two earlier prompts and the head and tail of the agent message they answer (up to 1,200 characters), so "yes, go" or "sorry continue" is graded against what it agreed to. The goal is at most 2,000 characters.

Of a pi prompt it leaves out the files (`@file`) and the skill text that pi puts in it, wherever they are; a prompt that is only a skill is sent as its name. The text of a prompt template, and whatever an extension or a piped stdin adds to a prompt, count as the prompt, since pi stores them as such.

It runs with no tools, no MCP, no slash commands, no session persistence and an empty working directory, and carries `SWD_ESTIMATOR=1` so swd's own hooks ignore it. It never sends a tool result, a tool input or a path of its own; a path you or the agent wrote in a message stays in it. The working directory is under the state root for `claude -p`. pi tells the model its directory, so `pi -p` gets a new one in `/tmp`, removed after the call. It also runs without your extensions, skills, prompt templates, context files and `APPEND_SYSTEM.md`.

## What it keeps

With the estimator on, a record keeps the goal it sent until the next prompt, so later grades judge against the same goal. That is the only prompt or agent text swarmdeck stores on disk. The dashboard shows the plan's steps, the estimator's short title and the loop and drift opinions; the hooks detect loops (three identical tool calls in a row) without it.
