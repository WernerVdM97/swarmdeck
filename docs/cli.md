# Command line

`swd` and `swarmdeck` are the same command.

| Command | Does |
| --- | --- |
| `swd` | in a terminal, opens the dashboard (full layout: list and detail) |
| `swd dash [--popup] [--tier nerd\|plain] [--client-width N]` | the dashboard; `--popup` is the compact layout tmux's popup runs |
| `swd faces [--tier nerd\|plain]` | the face picker: which glyph each repo shows, see [Faces](#faces) |
| `swd faces --json DIR...` | the glyphs that the repos of these folders have, see [Faces](#faces) |
| `swd ls [--json]` | agents and their states, as the tabs show them; in `--json` each record has its own stored state and `rollup` counts what the tabs show |
| `swd clear ID\|--all` | drop an agent record |
| `swd emit [-] [--id ID --event EV …]` | one event in, by flags or JSON on stdin, with the session's totals for the ledger if it has them (what adapters call, see [../CONVENTIONS.md](../CONVENTIONS.md)) |
| `swd hook claude EVENT` | Claude hook payload on stdin, mapped to an emit; never fails or prints |
| `swd statusline [--mcp N]` | Claude statusline JSON on stdin to the facts file and ledger, plus the bar's MCP count; silent, exit 0 |
| `swd tick`, `swd seen --pane PANE` | time-based upkeep; mark a pane's done as seen (tmux calls both) |
| `swd alert --test [waiting\|done\|error] [--soft]` | fire a test alert at the current pane |
| `swd stats [--days N]` | spend and usage from the ledger |
| `swd config get KEY \| set KEY VALUE \| list` | read or change settings, see [configuration.md](configuration.md) |
| `swd estimate ID [plan\|grade\|final]` | one estimator checkpoint; run by the hooks and `swd emit`, not by hand |
| `swd prtitle ID` | the PR title's Jira keys onto the record; started by the statusline feed, not by hand |
| `swd integration onebar` | prints swarmdeck's tile for tmux-onebar, see [tmux.md](tmux.md) |
| `swd integration nocap` | prints swarmdeck's segment for the nocap statusline, see [tmux.md](tmux.md) |
| `swd setup claude [--remove]` | wire swarmdeck's hooks into `~/.claude/settings.json`, or take them out, see [claude.md](claude.md) |
| `swd --version` | the installed version, from one `__version__` in the package |
| `swd doctor [--no-colour]` | read-only wiring check, exit 1 when something is missing or in error |

`swd COMMAND --help` prints the options of the commands that have them.

`swd ls --json` has a `version` at the top, now 1. It is raised when a key changes its meaning or goes, not when one is added. Each record in `agents` and `headless` (not in `subagents`) has a `glyph`, `{"nerd": "…", "plain": "…"}`: the one cell the dashboard draws as its [face](#faces) on each tier. It is made for the output and not part of the record (`face` is what the record stores), and a record that no face can be made from has none.

## Dashboard keys

Up and down or `j` and `k` move, Enter jumps to the pane (a background session without one opens in a new tmux window with `claude attach`, a headless run opens its drill-in), `g` and `G`, Home and End and PgUp and PgDn jump further, `e` and `b` toggle the estimator and the bell and banner, `f` opens the [face picker](#faces), `s`, `x` and `r` stop, remove and reset (below), `q`, Esc or ctrl-c quits (Esc closes an open drill-in first). In the compact layout the detail is a drill-in, closed by default: Space toggles it, right or `l` opens it and left or `h` closes it. The wide CLI always shows the detail beside the list, so those keys do nothing there.

Mouse and touch: a tap on an agent's face or state glyph jumps to its pane; anywhere else on its rows opens its drill-in (selects it in the wide CLI). A headless run has no pane, so its face opens it too. In the drill-in a tap on the heading's face jumps and anywhere else on the heading goes back. A needs-you strip jumps, the est and bell pills toggle, the faces chip opens the face picker, and the wheel scrolls.

Links: an underlined Jira key or PR number opens in your browser when you click it, and the dashboard stays open. Over SSH the browser would open on the wrong machine, so the link is copied to your clipboard instead and the footer says so; the same happens when there is no command to open it with. With a desktop and a phone on the same session, the one that clicks counts; when swd cannot tell which that is, it copies. Jira keys need [`jira_url`](configuration.md). Terminals that know hyperlinks can also open them their own way (usually cmd or ctrl and a click), see [tmux.md](tmux.md#links) for inside tmux.

### Stop, remove, reset

- `s` stops the selected background session with its harness's own command (`claude stop`, which keeps the conversation). It asks first, and says so when the session or its subagents are still working. After a yes the stop runs to its end even when you close the dashboard. A session in a pane is yours to end there.
- `x` removes the selected background session, running or exited, from everything swd shows. It only hides: nothing is stopped or deleted, so it does not ask. The session is back as soon as it gets a prompt, starts working or needs you. One that is removed while it works stays away, and quiet, until its next prompt or question.
- `r` clears rows that are over, and asks first with a count per kind: what `swd tick` would drop, an older agent of a pane that shows a newer one in the same process, an agent without a pane that has no process on record, and the finished subagents of live agents. No agent is stopped. Unlike `swd clear --all` it keeps every agent whose process is alive.

The question is a box with a `(y)es` and a `(n)o` tile: `y` or a tap on yes goes ahead, anything else means no, and so do Esc and a change of the terminal's size. What came of it shows in the footer until the next key.

Background sessions that have exited are a group of their own at the end of the list, as their harness lists them (`claude agents`). swd asks when the dashboard opens, when a background session goes and every 5 minutes. They count nowhere and `swd ls` leaves them out. Enter opens one again.

## Faces

`swd faces`, `f` in the dashboard or a click on its faces chip shows a card for every repo and folder your agents have run in, the newest first, with the glyph it has in the tabs. A glyph has the colour of the agent that is there now, else of the last one. A question mark means no glyph yet: the next agent there gets one, or you choose it. Repos beside them where no agent has run come last, dimmed; you can give those a glyph in advance. Looking changes nothing. Two cards with the same glyph name each other.

Open a card with Enter or a click to see all the glyph sets, with the dashboard row and the tmux tab as they would look. Nothing is saved until Enter or a click on save, and then only what you changed; Esc changes nothing. A glyph that is in use elsewhere can be had, after a warning that names the other repo. On a narrow or plain terminal the picker shows the Greek letters instead.

| Key | On the cards | On an opened card |
| --- | --- | --- |
| arrows, `h` `j` `k` `l`, wheel | move | pick a glyph, up and down go to another set |
| Home, End, PgUp, PgDn | first, last, a page | first and last of the set |
| Enter | open | save |
| Tab | the set for new repos | from the glyph to the Greek letter and back |
| `D` | deal the chosen set to every repo and folder again (asks) | |
| `u` | undo the last deal (asks) | |
| `0` | | a free one |
| `x` | hide a folder outside git, or bring it back | the same |
| `o`, `O` | put the folder, or the one around it, in the other group (asks) | the same |
| `.` | show or fold the hidden folders | |
| `1` to `9`, `m` | | on the group: take a folder out, show more of them |
| Esc, `q` | leave | back, nothing saved |

Everything on the screen can be clicked: cards, glyphs, sets, the keys at the bottom, the tiles and the scrollbar.

- No two repos get the same glyph while there is a free one, in the chosen set first and then in the others. Repos that shared one before this version keep it until you deal again. Dealing leaves those alone that already have a glyph of the set for themselves. The question says how many change, and how many of them are not on the list (hidden, in the group or gone). `u` gives everything back that you have not changed since, also later on.
- The other group is for folders outside git that need no glyph of their own: they share one, and so does everything below them. Taken out, a folder has its own again. Repos are never grouped or hidden.
- On the plain tier `D` deals the Greek letters. There are ten, so with more repos some repeat.

`swd faces --json DIR...` prints them for another program, whether an agent runs there or not: `{"version": 1, "faces": {"<DIR>": {"nerd": "…", "plain": "…"}}}`, with each folder as it was given. The version is raised as that of `swd ls --json` is. A folder in no repo, and one in a repo that has no glyph yet, is left out. It gives out no glyphs and saves nothing.

## Doctor

`swd doctor` reads and never writes. One line per part, each `ok`, `warn`, `missing`, `error`, `n/a` or `off` (Jira without a site, pi without the extension), with the fix beside anything that is not ok.

On a terminal the status is coloured from the palette's roles: `ok` green, `warn` yellow, `missing` and `error` red, `n/a` and the `fix:` label muted. Piped output, `NO_COLOR` or `--no-colour` (`--no-color`) prints it plain, the same text without escapes.

| Part | Checks |
| --- | --- |
| launcher | `swd` is on PATH |
| hooks | swarmdeck's hooks are in `~/.claude/settings.json` or the `swarmdeck` plugin is enabled; both at once is an `error` because every event would fire twice |
| statusline | the `statusLine` command in `~/.claude/settings.json`, or the script file it runs, calls `swd statusline`, or is nocap |
| pi | pi's settings (`~/.pi/agent/settings.json`, or under `$PI_CODING_AGENT_DIR`) list the [pi extension](pi.md); `n/a` without pi on PATH, `off` with the install command when it is not listed |
| tmux | the swd options and the dashboard key are on the current server; `n/a` outside tmux |
| palette | which palette is in use, and that a configured file is readable |
| settings | `warn` for each key in the config file that swd does not know, with its line number |
| paths | `warn` when old paths from before the rename are still present |

The exit status is 1 when anything is `missing` or in `error`.
