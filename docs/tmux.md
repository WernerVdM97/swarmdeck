# tmux

swarmdeck publishes pre-rendered strings as tmux options and tmux formats only pick a variant, so a status line never waits on swd.

## What swd publishes

| Option | Scope | Holds |
| --- | --- | --- |
| `@swd_win_nf`, `@swd_win_plain` | window, on windows with agents | the tab for the Nerd Font tier and the plain tier |
| `@onebar_tab_icon`, `@onebar_tab_icon_plain`, `@onebar_tab_note` | window, on windows with agents, only while tmux-onebar is loaded (`@onebar_version` set) | the tab's icon tokens and dim text for tmux-onebar, see below |
| `@swd_pill_nf`, `@swd_pill_plain` | global | the tile counting agents per state; empty when nothing runs |
| `@swd_tile_state`, `@swd_tile_text` | global | the roll-up state (the most urgent state, a headless run counts) and the per-state counts for the tmux-onebar tile; both empty when nothing runs |
| `@swd_rename`, `@swd_rename_own` | window, while the full-screen dashboard runs in it | the window's own `automatic-rename-format`, see [the dashboard's tab](#the-dashboards-tab) |
| `@swd_dash`, `@swd_dash_pid` | pane, while the full-screen dashboard runs in it | the command tmux sees there, and the dashboard's pid |
| `@swd_id`, `@swd_state`, `@swd_since`, `@swd_progress`, `@swd_label`, `@swd_estimate`, `@swd_cwd` | pane | the agent in that pane |

Clients narrower than 63 columns should get the plain glyph tier and Greek faces: pick a variant with `#{?#{e|<:#{client_width},63},#{E:@swd_pill_plain},#{E:@swd_pill_nf}}`.

## tmux-onebar tile

`swd integration onebar` prints swarmdeck's tile for [tmux-onebar](https://github.com/WernerVdM97/tmux-onebar) (save it as `swd.tile`, or let onebar's registry run the command). The tile has the swd glyph as its icon block, the colour of the roll-up state (`@swd_tile_state`, hidden when empty), the counts as its text (`@swd_tile_text`, Nerd or plain by client width) and runs `swd tick` as its job, at most once per 10 s. Colours use the shared hue and role names; waiting is `warn`, error `error`, done `ok`, quiet `muted`, delegating `info`, running `blue`, spawned `purple`, idle `fg_faint` and asleep `indigo`. The tile file lists them, so print it again (or run `onebar rebuild`) after an update that adds a state.

A click on the tile opens the dashboard, in the same popup as the dashboard key and for the client that clicked. The tile says so itself (`click=`) and onebar does the binding, so swarmdeck binds no mouse key and it makes no difference which of the two is installed or loaded first. It needs tmux 3.4, `set -g mouse on` and a tmux-onebar that knows `click`; an older one shows the tile as before, and `onebar doctor` says what is missing. After an update of swarmdeck, run `onebar rebuild` or reload your config once so that onebar reads the tile again.

`swd integration nocap` prints swarmdeck's segment for the [nocap](https://github.com/WernerVdM97/nocap) statusline (save it as `~/.local/share/nocap/segments/swd.sh`; list `swd` in nocap's `right=` if you set that list yourself). It works outside tmux. Each time swd publishes (every event and every tick) it also writes `$SWD_STATE_DIR/rollup`, two lines: the roll-up state word and the counts as plain text (headless runs included), both empty when nothing is running. The segment reads that file with `read`, so there is no Python start-up on the statusline's path, and hides itself when the file is missing, empty or older than 10 minutes. It shows a tile at rank 30 on the right, in the state's hue.

## Links

The dashboard prints Jira keys and PRs as hyperlinks (OSC 8) and opens the one you click by itself, so clicking works in any terminal (inside tmux with `set -g mouse on`). tmux 3.4 and newer also passes the hyperlinks on to a terminal it knows to support them, for your terminal's own hover and cmd or ctrl click (tmux 3.5a loses those of an open popup when it redraws the whole screen, 3.7b does not; swd's own click works either way). If yours supports them and tmux does not know it, add this, with your outer `$TERM`:

```tmux
set -as terminal-features ',xterm-256color:hyperlinks'
```

`tmux display -p '#{client_termfeatures}'` shows what tmux has detected.

## Tabs under tmux-onebar

When `@onebar_version` is set, swd also publishes tab content per window and onebar draws it in its own styling:

| Option | Holds |
| --- | --- |
| `@onebar_tab_icon` | `hue:face hue:glyph`, for example `purple:<face> warn:<glyph>`: the face in its session's hue, then the lead agent's state glyph in the state's hue (a loop or drift swaps glyph and hue) |
| `@onebar_tab_icon_plain` | the same with plain glyphs and Greek faces, for narrow and no-Nerd-Font clients |
| `@onebar_tab_note` | the dim text after the title: `d/t` or, while the run lasts, the estimate, then `+n` for the other agents |

swd never sets `@onebar_tab_text`, so a tool that names tabs keeps the title. The three options are unset on a window with no agents, and on every window when onebar is not loaded. `@swd_win_*` and `@swd_pill_*` are published either way, for hand-written configs. Hues use the shared names (waiting `warn`, error `error`, done `ok`, quiet `muted`, delegating `info`, running `blue`, spawned `purple`, idle `fg_faint`, asleep `indigo`, loop `rose`, drift `orange`).

`@swd_state` is not the roll-up: it is the per-pane option above, so the tile reads `@swd_tile_state`.

## The dashboard's tab

tmux names a window after the command in it, so `swd` in a pane would read `python`. While it runs full screen swd wraps the window's `automatic-rename-format`: the tab reads `swd` where the format would have given that pane's command, and whatever the format gives otherwise. That holds for tmux's own format, onebar's and one set by a tab-naming tool. A window you named yourself (`automatic-rename` off) is left alone, and so is the popup.

Quitting puts the format back. After a `kill -9` the tab is right again at once, because the pane no longer runs python, and the next `swd tick` removes the options.

## Wiring

`swarmdeck.tmux` at the repo root is the tmux entry. It sets the dashboard key, the focus and close hooks, `focus-events` and the tick, and nothing else. With [TPM](https://github.com/tmux-plugins/tpm):

```tmux
set -g @plugin 'WernerVdM97/swarmdeck'
```

Without it, `install.sh` prints the line to add to `tmux.conf`, and `swd doctor` checks it took effect on the server you run it in:

```tmux
run-shell ~/.local/share/swarmdeck/current/swarmdeck.tmux
```

| Option | Default | Meaning |
| --- | --- | --- |
| `@swd_key` | `a` | the key, in the prefix table, that opens the dashboard popup (up to 58 by 22, top right); changing it and reloading releases the old key |
| `@swd_tab_name` | `#W` | the tmux format the published tabs print the window name through; set it to rename tabs, for example `#{b:pane_current_path}` |
| `@swd_popup_style` | empty | a tmux style for the popup border, such as `fg=colour208`; needs tmux 3.3 or newer |

What it does:

- Binds the key to `swd dash --popup`, guarded so that without swd the key does nothing. The popup has a square (`heavy`) border and the title ` swd ` on tmux 3.3 or newer; older tmux (Ubuntu 22.04 ships 3.2a) gets a plain popup, because `display-popup` takes `-b`, `-S` and `-T` only from 3.3. The version is the leading major.minor of `tmux -V`, and one that does not parse (`master`, `next-3.6`, `openbsd-7.5`) counts as new.
- Hooks `pane-focus-in` (`swd seen`, only for a pane with an agent) and `pane-exited`, `after-kill-pane`, `window-unlinked` and `session-closed` (`swd tick`), in slot 20 of each hook array so your own hooks are untouched and a reload never duplicates them.
- Sets `focus-events on`, which is what lets alerts know whether you are looking at the pane. `allow-passthrough` is deliberately not set: swd turns it on for agent panes only, so other panes cannot push OSC sequences to your terminal.
- Sets `@swd_tab_name` to `#W` unless you set it (the published tabs print the window name through it), and `@swd_win_pick` and `@swd_pill_pick`, which choose the Nerd Font or plain variant by client width (plain and Greek faces under 63 columns).
- Without tmux-onebar (`@onebar_version` unset), appends a guarded tick to `status-right`, once. With it, the tick is the tile's `job`, and a fallback that is already in `status-right` (onebar keeps foreign `#()` jobs) checks `@onebar_version` every time it runs and does nothing while it is set, so swd never ticks twice. Loading tmux-onebar first is still the tidy order.

Every command is guarded on `command -v swd`, so a machine without swd behaves as before. The plugin adds nothing to the bar: to show the pill, put `#{E:@swd_pill_pick}` in `status-right`, and `#{E:@swd_win_pick}` in a window status format for a tab, or use [tmux-onebar](https://github.com/WernerVdM97/tmux-onebar), where both appear on their own.

The stamp guard on the tick is load-bearing. swd publishes with `refresh-client`, and any `#()` job in the status line is re-run on every refresh, so an unguarded job re-triggers itself in a loop (about 90 runs a second). The job runs swd only if the last tick was 10 s ago or more, kept in `@swd_tick_at`, so a refresh costs one shell and nothing else.

After editing the config, reload it on the running server with `tmux source-file` and your config path.
