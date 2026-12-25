# Usage ledger

swd keeps a 30-day ledger of tokens, cost and limits per day and model, from the statusline feed, the hooks and the totals adapters send. It holds counters, model names and timestamps only: no prompt, no tool input and no tool result.

Files live under the state root (`~/.local/state/swarmdeck/ledger/`, mode `600`): one JSON file per local day plus `sessions.json`. Today and the 30 days before it stay; older days are pruned.

## Reading it

`swd stats [--days N] [--tier nerd|plain] [--width COLS] [--no-colour]` shows spend and usage from the ledger: per day, per model, per turn and per active hour, plus the estimator's cap and the month total. `--days` takes 1 to 31 local days (default 30, the most the ledger keeps). The dashboard footer shows today's spend across agents.

A session that switches model (`/model`) counts under each model with what it spent there. Resuming a session is safe: Claude restores its cost total (checked on 2.1.347), so only new spend counts.

## Feeding it

The ledger fills from three places:

- `swd statusline`, fed the Claude statusline JSON (see [claude.md](claude.md)), which carries cost, tokens, limits, context and cache.
- the hooks, which note active time and tool counts when a run ends.
- `swd emit`, for a session that sends its running totals or model (see [../CONVENTIONS.md](../CONVENTIONS.md#spend)): spend, tokens, turns, tool counts and active time. The [pi extension](pi.md#spend) does.

Neither needs the estimator. With no statusline feed the ledger still records run counts and active time but no spend.

## Privacy and cost

Reading and writing the ledger is free: no network, no model call.
