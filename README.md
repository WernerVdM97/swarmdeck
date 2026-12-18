# swarmdeck

A cyberdeck for your agent swarm.

Your agents do the work; you are the bottleneck. swarmdeck shows which one needs you next, so the rest keep running. Claude Code works out of the box; any other harness plugs in through a small event API.

## Features

- Live dashboard: run `swd`, or open it as a tmux popup.
- Agent state on tmux tabs, plus a tile counting agents per state.
- Alerts when an agent waits for you, finishes or fails: bell, desktop banner, or a quiet note when you are already looking.
- Subagents tracked under their parent.
- 30-day usage ledger: tokens, cost and limits per day and model. Digests only, no prompts.
- Optional progress estimator with a hard daily spend cap. Off by default.
- No daemon, no dependencies: Python 3.9 standard library.

## Install

```sh
curl -fsSL https://raw.githubusercontent.com/WernerVdM97/swarmdeck/main/install.sh | bash
```

Add `-s -- --claude` to wire Claude Code too. Options and the read-first route: [docs/install.md](docs/install.md).

Claude Code plugin only (hooks; needs `swd` on your PATH):

```
/plugin install swarmdeck --marketplace WernerVdM97/swarmdeck
```

## Usage

```sh
swd            # dashboard
swd ls         # agents as a list (--json)
swd stats      # usage over recent days
swd doctor     # check every integration
```

Full reference: [docs/cli.md](docs/cli.md).

## Integrations

| With | How |
| --- | --- |
| Claude Code | plugin, or `swd setup claude` ([docs/claude.md](docs/claude.md)) |
| tmux | [docs/tmux.md](docs/tmux.md); with [tmux-onebar](https://github.com/WernerVdM97/tmux-onebar) the tile and tabs appear on their own |
| [nocap](https://github.com/WernerVdM97/nocap) | shares limits and cache facts across sessions |
| [hue-maxxing](https://github.com/WernerVdM97/hue-maxxing) | `huemax set <name>` recolours swd, with no config ([docs/configuration.md](docs/configuration.md#palette)) |
| your harness | [CONVENTIONS.md](CONVENTIONS.md) |

## Configuration

`~/.config/swarmdeck/swarmdeck.conf`, one `KEY=value` per line, or `swd config set KEY VALUE`. Keys: [docs/configuration.md](docs/configuration.md).

## Contributing

Adapters for other agent harnesses are welcome. Start with [CONVENTIONS.md](CONVENTIONS.md).

## License

[MIT](LICENSE)
