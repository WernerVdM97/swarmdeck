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
| `palette` | empty | path to a palette file; empty uses the built-in Catppuccin Mocha |
| `jira_projects` | empty | Jira project keys that count (`AB,CD`); empty takes any `KEY-123`, so text such as `UTF-8` can show up as a key |

## Environment

| Variable | Meaning |
| --- | --- |
| `SWD_STATE_DIR` | state root, replacing `~/.local/state/swarmdeck` |
| `SWD_CONFIG` | settings file, replacing `~/.config/swarmdeck/swarmdeck.conf` |
| `SWD_PALETTE` | palette file; wins over the `palette` key |
| `SWD_TMUX_SOCKET` | publish to this tmux server even outside tmux |

## Palette

swarmdeck draws with a built-in Catppuccin Mocha palette and needs no theme file. To use your own, point `palette` (or `SWD_PALETTE`) at a file of `name=#rrggbb` lines. `#` starts a comment line, unknown keys are ignored, and `mode=dark` or `mode=light` is read. Lines like `name = "#rrggbb"` work too, so an Omarchy `colors.toml` can be used as it is.

Every palette resolves to the Catppuccin names plus the roles below. A file may define the roles itself; otherwise each role is taken from the Catppuccin name in the file, and anything still missing comes from the built-in palette. The dashboard itself still draws with the Catppuccin names, so a palette that only defines roles recolours what reads roles, not yet the dashboard.

| Role | Meaning | Catppuccin name |
| --- | --- | --- |
| `bg_sunk` | the bar strip | `mantle` |
| `bg` | background | `base` |
| `surface_1` | text blocks | `surface0` |
| `surface_2` | | `surface1` |
| `surface_3` | selection and borders only | `surface2` |
| `border` | | `overlay0` |
| `fg` | main text | `text` |
| `fg_dim` | secondary text | `subtext0` |
| `fg_mute` | hints, skeletons | `overlay1` |
| `on_accent` | text on an accent block | `crust` |
| `accent` | identity colour | `peach` |
| `ok` | | `green` |
| `warn` | | `yellow` |
| `error` | | `red` |
| `info` | | `sapphire` |
| `muted` | inactive state | `overlay1` |

`swd doctor` says whether the palette file is readable.
