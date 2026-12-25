# Architecture

`swd` shows what your coding agents are doing without opening their panes. Each tmux tab carries a face, a state glyph and progress; one tile in the status line counts agents per state; a popup or full-screen dashboard lists them; transitions can ring the bell or raise a banner. It also keeps statusline facts (limits, context, cache), a 30-day usage ledger and an optional progress estimator.

## How it fits

There is no daemon. Agents push events, swd stores them as files and publishes pre-rendered strings as tmux options; tmux formats only pick a variant.

```
Claude hooks -> swd hook claude EVENT --\
pi extension, others -> swd emit -------+-> <state>/agents/<id>.json -> tmux options -> tabs, tile
statusline   -> swd statusline ---------/        |
                                                 +-> ledger/, facts.json, estimator/
```

- The [pi extension](pi.md) sends `swd emit` events itself, one at a time and unawaited except `end`.
- Hooks are silent and never fail: a missing, slow or failing swd prints nothing and does not stop an agent. Every hook is `async` except `SessionEnd`, which runs synchronously with a 2 s timeout so the agent's record is reaped before Claude exits.
- Time-based work (quiet after N minutes, reaping dead panes, timers) runs in `swd tick`, called from a `#()` job in the tmux status line at most once per 10 s per server.
- tmux hooks run `swd seen` on pane focus (a `done` turns `idle`) and `swd tick` when a pane, window or session goes away.
- The launcher is stdlib-only Python 3.9+ and resolves its own real path, so a symlink to `bin/swd` finds `src/swarmdeck/`.

## Files

| Path | Holds |
| --- | --- |
| `bin/swd`, `src/swarmdeck/` | launcher and package; `src/swarmdeck/tests/` is `unittest`, stdlib only |
| `~/.local/state/swarmdeck/` | state root, `700`; override with `SWD_STATE_DIR` (default follows `$XDG_STATE_HOME`) |
| `…/agents/<id>.json` | one record per agent, atomic writes, `700` dir |
| `…/ledger/` | one JSON file per local day plus `sessions.json`, 30 days, digests only |
| `…/estimator/` | locks, spawn markers, the per-day unbooked-cost sidecar and an empty working dir for `claude -p` |
| `…/facts.json`, `…/faces2.json` | statusline facts; the faces, below |
| `…/hidden.json` | the background sessions you removed from the dashboard, and when |
| `~/.config/swarmdeck/swarmdeck.conf` | settings, `KEY=value`, parsed and never sourced; override with `SWD_CONFIG` (default follows `$XDG_CONFIG_HOME`) |

All files under the state root are `600` and its directories `700`. swd sets these itself.

## Dashboard

Two layouts. The compact one is the popup and any terminal under 90 columns (a phone over ssh): header with the limits, sparkline and clock, the agent list, a drill-in per agent, and the footer. The wide CLI (90 columns or more) adds the SWD chip and one count pill per state (waiting, error, done, quiet, delegating, running, idle, asleep; a new session counts as idle) to the header and shows the detail beside the list.

- Skeleton: every slot renders even when nothing is known yet, as a dim `-`, so pills stay in place. A pill that is switched off is dimmed and struck through.
- Footer: `Σ 5.92 USD/d` is today's spend across agents; the estimator pill shows today against the cap and the month, `paused` in red past the cap. The wide CLI says "estimator", the compact layout only its glyph.
- States: a session that has not been prompted yet is `spawned`, drawn in lavender with its own glyph; it counts as idle and turns idle after 10 minutes. A parent that ended its turn while subagents still work is `delegating`, an hourglass (`»` on the plain tier): worked out for display from its own `done` or `idle` record (`state.effective_state`), never stored. It keeps the estimate and the current step, does not count as needing you and does not turn quiet; a subagent that waits or failed still lifts it. The drill-in says how many still work.
- Cold cache: an `idle` agent whose prompt cache has run out is `asleep`, the zzz glyph (`z` on the plain tier), least urgent of all. It is worked out like `delegating`, from the cache facts of the statusline feed (`state.mark_cold`, `shown.py`), and never stored; no process is touched. A `waiting` or failed agent and a `done` one you have not looked at keep their own state. All of them show a snowflake (`cold` on the plain tier) in the list while the cache is cold; in its last ten minutes the row counts down beside a lightning bolt instead (Nerd tier only). Without a cache fact an agent stays `idle`, however old it is.
- Titles: the row title is the transcript's custom title, else its AI title, else worktree, branch or repo. When it does not fit, the estimator's short title (24 characters) is used.
- Faces: one per git repo, and an agent keeps one face for life: that of the repo it was started in, whatever it does later (a `cd`, a resume, a compaction). The start folder is `$CLAUDE_PROJECT_DIR` in a Claude hook, else the first `cwd` an event carries; a git worktree counts as its repo. Outside any repo the folder has the face, saved at its first agent (a temporary folder's is only on the record), and sessions running in the same folder share it. Both are stored on the agent's record at its first event (`home` and `face`, see `home.py`), and tabs, dashboard and alerts all read them there (`faces.of`); a subagent has its parent's. The repo and branch text does follow the agent: the last repo it worked in, which it keeps when it `cd`s out of git. A tab with several agents shows the face of the most urgent one.
- Glyphs: a face is a glyph and, for the plain tier, a Greek letter. The glyphs come in five sets of 12 to 14 (`ui/glyphs.py`). A new repo gets a free one from the chosen set, then from the other sets, and a repeat only when all 64 are taken; with ten letters, those repeat sooner. The colour is not part of a face: it is the agent's, from its id.
- `faces2.json` holds `species` and `greek` per repo, the chosen `set`, for folders outside git their faces (`dirs`), the `hidden` ones and the `other` group, whose folders share one face, and `undo`, what the last deal changed. What swd does not know in it, from a later version, is left alone, and a repo with a glyph it does not know is drawn with a free one instead.
- `faces.json` is the file from before the glyph sets. It is only read, so a dashboard of that time that is still open can go on rewriting it without harm, and a repo that is only in there has the face it says. The folders outside git were never saved there: at the first agent that starts after the update they get what the old rule gave them (`faces.settle`).
- Face picker: `ui/picker.py`, on its own (`swd faces`) or inside the dashboard. Its list (`facelist.py`) is made of the agents' records, the folders each harness says its agents ran in (`Harness.folders`, for Claude the projects its settings list and the names and `cwd` of its session files, for pi the header line of its session files, never what was said), and the repos one level into the folders that hold those. Temporary folders are left out, and nothing scans the disk. Looking saves nothing. Its frames are painted as the dashboard's, in the dashboard's theme; the tab previews have the theme of the tmux bar.
- Subagents: listed under their parent with title (the parent's Agent description, else the agent type), progress and time, no git line. They turn done at `SubagentStop` and leave at the parent's next prompt; one still running in the background stays until it has finished. One that says nothing for 30 minutes counts as dead and turns idle, until it speaks again; one that waits for you never does.
- Background sessions: a session its harness hosts without a pane (Claude's `--bg`, `/bg` and left arrow) is listed with the agents, with a background glyph (`bg` on the plain tier) before its repo. It takes the tab of the pane that shows it, if there is one, and stays in the list when that pane goes. What makes one, and which pane shows it, is worked out in `bg_claude.py`. One that has exited is listed in a group of its own at the end, from its harness's own list; it is no record and counts nowhere.
- Harnesses: what the dashboard and the tick need from a harness beyond its events (list, stop and open background sessions, tell which pane shows one) goes through `harness.py`. The adapters are `harness_claude.py` and `harness_pi.py`, which only knows the folders, see [../CONVENTIONS.md](../CONVENTIONS.md).
- Removed sessions: `hidden.json` marks them, and `shown.py` leaves them out of tabs, tile, roll-up file, `swd ls` and dashboard alike. A record remembers when its agent last came to life or needed you (`active_at`); later than the mark, the session shows again and the next publish drops the mark. A subagent of it that needs you counts too.
- Questions: `ui/confirm.py` draws an "are you sure" box over any layout and reads the answer. Put a `Confirm` in the dashboard's `State` with the action a yes stands for. Stop and reset use it (`ui/lifecycle.py`); so should anything else that cannot be undone. The stop itself is a detached process, `swd stop-confirmed` (`stopper.py`), so closing the dashboard does not cancel it.
- Headless runs: a group of their own at the end of the same scrolled list, in the same cursor order and with the same rows and drill-in, named by their source (`claude`). There is no pane to jump to, so Enter and a tap open the drill-in.
- Roadmap: the estimator's steps, for Claude and pi sessions (`estimator.py`; what pi does differently is in `estimator_pi.py`); an agent's own task list is not read. Steps are done, skipped (struck), pending or suggested follow-ups (italic with a lightbulb icon, at most three). The drill-in shows the current step and the next two, then `+N more`.
- Drill-in (compact layout): the heading carries the progress pill beside the timer and the links on the git row (`myrepo ⑂ main · AB-1933 · #2044`). The running tool sits at the right of the current step when it fits. The next action shows under the current step only when it says something the step does not (under 60 % of the step's words). The facts are two rows of icons in four columns at the bottom, like the statusline; the plain tier names the bare numbers (`ctx`, `mcp`, `cache`). The wide CLI keeps the progress row and the labelled facts.
- Loop and drift: a loop is three identical tool calls in a row (free, from the hooks) or the estimator's opinion; drift (work the prompt did not ask for) comes from the estimator only and shows after two grades in a row say so (the count restarts with each plan). Both wrap to two rows, the second ending in an ellipsis when the text is longer.
- Links: the Jira key comes from the first source that has one: the branch, the open PR's title, the session title, then the first prompt that names a key. More than one key in that source shows the first and `+N`. The PR title is not in the statusline payload, so the feed runs `gh pr view` detached when a PR appears and at most hourly after that (every 5 minutes after a failure); without `gh` the PR source is skipped. A link is part of a line and of the cells it covers (`ui/cells.py`): the same cell gives the OSC 8 hyperlink and, on a click, the address that `links.py` opens or copies. It copies when the client that clicked belongs to an SSH login. That client's own environment says so (`/proc` on Linux, `ps` on macOS), because the session's is that of whoever attached last. The dashboard key and the onebar tile name the client in `SWD_CLIENT_PID`; in a pane tmux knows which one was used last. Only printable `http` and `https` addresses become a link, and the opener gets them as one argument, never through a shell. While a question is open the click is the question's.

## Privacy

Agent records hold facts, not conversation: state, working directory, the folder the agent was started in, repo, branch, tool name, progress, the session title Claude wrote into the transcript, Jira keys found in a prompt or the PR title (the keys only) and the path of the session's log (Claude's transcript, pi's session file). The ledger holds counters, model names and timestamps only, for 30 days. Neither stores a tool input or a tool result. With the estimator on, what it sends and keeps is described in [estimator.md](estimator.md).
