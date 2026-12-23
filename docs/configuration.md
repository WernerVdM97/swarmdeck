# Configuration

Settings live in `~/.config/swarmdeck/swarmdeck.conf` (`$XDG_CONFIG_HOME/swarmdeck/swarmdeck.conf`; override the whole path with `SWD_CONFIG`). One `KEY=value` per line, `#` comment lines, parsed and never sourced. Unknown keys are ignored.

Edit the file, run `swd config set KEY VALUE` (values are checked), or toggle `e` (estimator) and `b` (bell and banner together) in the dashboard. Booleans take `1/0`, `on/off`, `yes/no` or `true/false`. A bad value falls back to the default.

| Key | Default | Meaning |
| --- | --- | --- |
| `alerts` | `1` | master switch for every alert |
| `alert_waiting` | `1` | alert when an agent starts waiting for you |
| `alert_done` | `1` | alert when a run finishes, see `alert_done_min` |
| `alert_done_min` | `30` | seconds a run must exceed for a done alert |
| `alert_error` | `1` | alert on an error |
| `alert_quiet` | `0` | alert when an agent goes quiet |
| `alert_subagents` | `0` | alert for a subagent's own waiting or error |
| `alert_soft` | `1` | while you are looking at the pane, a short tmux message instead of bell and banner |
| `alert_banner` | `1` | OSC banner through tmux passthrough |
| `alert_bell` | `1` | BEL to the pane |
| `alert_osc` | `9` | banner flavour: `9`, `777` or `both` (iTerm2 shows only OSC 9; Ghostty and WezTerm show both, so `both` raises two banners there) |
| `alert_max_age` | `120` | seconds after which a late transition no longer alerts |
| `estimator` | `0` | progress estimator on; off costs no tokens |
| `estimator_cap` | `0.05` | hard spend cap per local day, USD; past it the estimator pauses |
| `estimator_model` | `haiku` | model alias handed to `claude -p --model` |
| `estimator_ticks` | `5` | tool calls between grades |
| `estimator_minutes` | `2` | minutes between grades while running |
| `palette` | empty | path to a palette file; empty uses the current huemax theme, else the built-in Catppuccin Mocha |
| `jira_projects` | empty | Jira project keys that count (`AB,CD`); empty takes any `KEY-123`, so text such as `UTF-8` can show up as a key |
| `jira_url` | empty | your Jira site, which makes keys clickable; empty shows the bare key |

Jira keys link to their pages once swd knows your site:

```sh
swd config set jira_url 'https://<your-site>.atlassian.net'
```

It is the same value as `jira_url` in lidless; one that ends in `/browse` works too. Only `http` and `https` addresses are taken. A PR needs no setting, its address comes from the agent's statusline. What a click does is in [cli.md](cli.md#dashboard-keys).

## Environment

| Variable | Meaning |
| --- | --- |
| `SWD_STATE_DIR` | state root, replacing `~/.local/state/swarmdeck` |
| `SWD_CONFIG` | settings file, replacing `~/.config/swarmdeck/swarmdeck.conf` |
| `SWD_PALETTE` | palette file; wins over the `palette` key |
| `SWD_TMUX_SOCKET` | publish to this tmux server even outside tmux |
| `SWD_OPENER` | the command that opens a link, replacing `open` (macOS) or `xdg-open`; it gets the address as its one argument |

## Palette

swarmdeck draws with the shared colour names: 16 hues and 17 roles, the same ones tmux-onebar and nocap use. Without a `palette` key or `SWD_PALETTE` it reads the current [huemax](https://github.com/WernerVdM97/hue-maxxing) theme, `${XDG_STATE_HOME:-~/.local/state}/huemax/current/palette.env`, so `huemax set <name>` recolours swd on its next frame. Without huemax it uses Catppuccin Mocha. A palette that is set but not readable means Catppuccin Mocha, not huemax.

A palette file holds `name=#rrggbb` lines. `#` starts a comment line, unknown names are ignored, and `mode=dark` or `mode=light` is read. Lines like `name = "#rrggbb"` work too, so an Omarchy `colors.toml` can be used as it is. A name missing from the file is read from its Catppuccin name when the file has one (last column), else taken from the built-in palette. In a file with Catppuccin names, `sky` is Catppuccin's sky, our `cyan`.

| Hue | Catppuccin | Hue | Catppuccin |
| --- | --- | --- | --- |
| `red` | `red` | `cyan` | `sky` |
| `coral` | `flamingo` | `sky` | `sapphire` |
| `orange` | `peach` | `blue` | `blue` |
| `amber` | | `indigo` | `lavender` |
| `yellow` | `yellow` | `purple` | `mauve` |
| `lime` | | `magenta` | |
| `green` | `green` | `pink` | `pink` |
| `teal` | `teal` | `rose` | `maroon` |

| Role | Meaning | Catppuccin |
| --- | --- | --- |
| `bg_sunk` | the bar strip | `bar` if set, else `mantle` |
| `bg` | background | `base` |
| `surface_1` | text blocks, pill grounds | `surface0` |
| `surface_2` | rules, rails, tab face blocks | `surface1` |
| `surface_3` | selection and borders only | `surface2` |
| `border` | | `overlay0` |
| `fg` | main text | `text` |
| `fg_dim` | secondary text | `subtext0` |
| `fg_mute` | hints, units | `overlay1` |
| `fg_faint` | placeholders, idle, empty values | `overlay0` |
| `on_accent` | text on a coloured fill | `crust` |
| `accent` | the popup frame and the current tab | `peach` |
| `ok` | done | `green` |
| `warn` | waiting | `yellow` |
| `error` | error | `red` |
| `info` | delegating, links | `sapphire` |
| `muted` | quiet | `overlay1` |

Agent states draw in `warn`, `error`, `ok`, `muted`, `info` (delegating), `blue` (running), `purple` (spawned), `fg_faint` (idle) and `indigo` (asleep). Gauges, effort levels and session faces use hues.

`swd doctor` says whether the palette file is readable.
