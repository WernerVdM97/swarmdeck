# Command line

`swd` and `swarmdeck` are the same command.

| Command | Does |
| --- | --- |
| `swd` | in a terminal, opens the dashboard (full layout: list and detail) |
| `swd dash [--popup] [--tier nerd\|plain] [--client-width N]` | the dashboard; `--popup` is the compact layout tmux's popup runs |
| `swd ls [--json]` | agents and their states, as the tabs show them; in `--json` each record has its own stored state and `rollup` counts what the tabs show |
| `swd clear ID\|--all` | drop an agent record |
| `swd emit [-] [--id ID --event EV …]` | one event in, by flags or JSON on stdin (what adapters call, see [../CONVENTIONS.md](../CONVENTIONS.md)) |
| `swd hook claude EVENT` | Claude hook payload on stdin, mapped to an emit; never fails or prints |
| `swd statusline [--mcp N]` | Claude statusline JSON on stdin to the facts file and ledger, plus the bar's MCP count; silent, exit 0 |
| `swd tick`, `swd seen --pane PANE` | time-based upkeep; mark a pane's done as seen (tmux calls both) |
| `swd alert --test [waiting\|done\|error] [--soft]` | fire a test alert at the current pane |
| `swd stats [--days N]` | spend and usage from the ledger |
| `swd config get KEY \| set KEY VALUE \| list` | read or change settings, see [configuration.md](configuration.md) |
| `swd estimate ID [plan\|grade\|final]` | one estimator checkpoint; run by the hooks, not by hand |
| `swd prtitle ID` | the PR title's Jira keys onto the record; started by the statusline feed, not by hand |
| `swd integration onebar` | prints swarmdeck's tile for tmux-onebar, see [tmux.md](tmux.md) |
| `swd integration nocap` | prints swarmdeck's segment for the nocap statusline, see [tmux.md](tmux.md) |
| `swd setup claude [--remove]` | wire swarmdeck's hooks into `~/.claude/settings.json`, or take them out, see [claude.md](claude.md) |
| `swd --version` | the installed version, from one `__version__` in the package |
| `swd doctor [--no-colour]` | read-only wiring check, exit 1 when something is missing or in error |

`swd COMMAND --help` prints the options of the commands that have them.

## Dashboard keys

Up and down or `j` and `k` move, Enter jumps to the pane (a background session without one opens in a new tmux window with `claude attach`, a headless run opens its drill-in), `g` and `G`, Home and End and PgUp and PgDn jump further, `e` and `b` toggle the estimator and the bell and banner, `s`, `x` and `r` stop, remove and reset (below), `q`, Esc or ctrl-c quits (Esc closes an open drill-in first). In the compact layout the detail is a drill-in, closed by default: Space toggles it, right or `l` opens it and left or `h` closes it. The wide CLI always shows the detail beside the list, so those keys do nothing there.

Mouse and touch: a tap on an agent's face or state glyph jumps to its pane; anywhere else on its rows opens its drill-in (selects it in the wide CLI). A headless run has no pane, so its face opens it too. In the drill-in a tap on the heading's face jumps and anywhere else on the heading goes back. A needs-you strip jumps, the est and bell pills toggle, and the wheel scrolls.

Links: an underlined Jira key or PR number opens in your browser when you click it, and the dashboard stays open. Over SSH the browser would open on the wrong machine, so the link is copied to your clipboard instead and the footer says so; the same happens when there is no command to open it with. With a desktop and a phone on the same session, the one that clicks counts; when swd cannot tell which that is, it copies. Jira keys need [`jira_url`](configuration.md). Terminals that know hyperlinks can also open them their own way (usually cmd or ctrl and a click), see [tmux.md](tmux.md#links) for inside tmux.

### Stop, remove, reset

- `s` stops the selected background session with its harness's own command (`claude stop`, which keeps the conversation). It asks first, and says so when the session or its subagents are still working. After a yes the stop runs to its end even when you close the dashboard. A session in a pane is yours to end there.
- `x` removes the selected background session, running or exited, from everything swd shows. It only hides: nothing is stopped or deleted, so it does not ask. The session is back as soon as it gets a prompt, starts working or needs you. One that is removed while it works stays away, and quiet, until its next prompt or question.
- `r` clears rows that are over, and asks first with a count per kind: what `swd tick` would drop, an older agent of a pane that shows a newer one in the same process, an agent without a pane that has no process on record, and the finished subagents of live agents. No agent is stopped. Unlike `swd clear --all` it keeps every agent whose process is alive.

The question is a box with a `(y)es` and a `(n)o` tile: `y` or a tap on yes goes ahead, anything else means no, and so do Esc and a change of the terminal's size. What came of it shows in the footer until the next key.

Background sessions that have exited are a group of their own at the end of the list, as their harness lists them (`claude agents`). swd asks when the dashboard opens, when a background session goes and every 5 minutes. They count nowhere and `swd ls` leaves them out. Enter opens one again.

## Doctor

`swd doctor` reads and never writes. One line per part, each `ok`, `warn`, `missing`, `error`, `n/a` or `off` (Jira without a site), with the fix beside anything that is not ok.

On a terminal the status is coloured from the palette's roles: `ok` green, `warn` yellow, `missing` and `error` red, `n/a` and the `fix:` label muted. Piped output, `NO_COLOR` or `--no-colour` (`--no-color`) prints it plain, the same text without escapes.

| Part | Checks |
| --- | --- |
| launcher | `swd` is on PATH |
| hooks | swarmdeck's hooks are in `~/.claude/settings.json` or the `swarmdeck` plugin is enabled; both at once is an `error` because every event would fire twice |
| statusline | the `statusLine` command in `~/.claude/settings.json`, or the script file it runs, calls `swd statusline`, or is nocap |
| tmux | the swd options and the dashboard key are on the current server; `n/a` outside tmux |
| palette | the configured palette file is readable, or the built-in one is in use |
| settings | `warn` for each key in the config file that swd does not know, with its line number |
| paths | `warn` when old paths from before the rename are still present |

The exit status is 1 when anything is `missing` or in `error`.
