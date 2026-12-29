<div align="center">

<h1>👾<br>swarmdeck</h1>

**A cyberdeck for your agent swarm.**

Your agents do the work; you are the bottleneck.<br>
swarmdeck shows which one needs you next, so the rest keep running.

<img alt="Python 3.9 or later" src="https://img.shields.io/badge/python-3.9%2B-89b4fa?style=flat-square&labelColor=1e1e2e">
<img alt="No dependencies" src="https://img.shields.io/badge/dependencies-none-a6e3a1?style=flat-square&labelColor=1e1e2e">
<img alt="No daemon" src="https://img.shields.io/badge/daemon-none-a6e3a1?style=flat-square&labelColor=1e1e2e">
<img alt="Runs on macOS and Linux" src="https://img.shields.io/badge/runs%20on-macOS%20%C2%B7%20Linux-cba6f7?style=flat-square&labelColor=1e1e2e">
<a href="LICENSE"><img alt="MIT licence" src="https://img.shields.io/badge/licence-MIT-fab387?style=flat-square&labelColor=1e1e2e"></a>

[Install](#install) · [Use](#use) · [Works with](#works-with) · [Docs](#docs)

<img src="docs/assets/hero.png" alt="The swarmdeck dashboard: five agents and a headless run listed by urgency, the one waiting for an answer on top, its plan and usage on the right, and agent states on the tmux tabs below" width="100%">

<sub>One agent has a question. Press Enter and you are in its pane.</sub>

</div>

## Why

<table>
<tr>
<td width="33%" valign="top">

### ✋ Who needs you

Waiting agents sit on top with their question. Enter jumps straight to the pane.

</td>
<td width="33%" valign="top">

### 🔔 A tap on the shoulder

Bell, desktop banner, or a quiet note when you are already looking.

</td>
<td width="33%" valign="top">

### 🗂️ State on your tabs

With tmux-onebar, every tab shows its agent's state and one tile counts the whole swarm.

</td>
</tr>
<tr>
<td valign="top">

### 🐣 The whole brood

Subagents under their parent, plus headless and background sessions.

</td>
<td valign="top">

### 💸 What it costs

30 days of tokens and spend per model. Counters only, never your prompts.

</td>
<td valign="top">

### 🔌 Any harness

Claude Code and pi come with it. Others plug in with one small command.

</td>
</tr>
</table>

## Install

```sh
curl -fsSL https://raw.githubusercontent.com/WernerVdM97/swarmdeck/main/install.sh \
  | bash -s -- --claude
```

This also wires up Claude Code; drop `-s -- --claude` to skip that. For [pi](docs/pi.md), add `--pi` (needs a release newer than v0.2.0). For the tmux popup, add one line to `tmux.conf`:

```tmux
run-shell ~/.local/share/swarmdeck/current/swarmdeck.tmux
```

`swd doctor` checks the lot. The tabs and tile appear with [tmux-onebar](https://github.com/WernerVdM97/tmux-onebar), or [wire them into your own bar](docs/tmux.md#wiring). No Nerd Font? `swd dash --tier plain`.

TPM, the plugin on its own, and reading the script first: [docs/install.md](docs/install.md).

## Use

| | |
| --- | --- |
| `swd` | the dashboard |
| <kbd>prefix</kbd> <kbd>a</kbd> | the same, as a tmux popup |
| `swd ls` | agents as a list, or `--json` |
| `swd faces` | pick the glyph of each repo |
| `swd stats` | tokens and spend |

In the dashboard: <kbd>↑</kbd> <kbd>↓</kbd> move, <kbd>Enter</kbd> jump, <kbd>Space</kbd> drill in (popup), <kbd>b</kbd> alerts, <kbd>e</kbd> estimator, <kbd>s</kbd> stop and <kbd>x</kbd> remove a background session, <kbd>r</kbd> reset stale rows, <kbd>q</kbd> quit.

<table>
<tr>
<td width="54%"><img src="docs/assets/popup.png" alt="The dashboard as a tmux popup over a code diff"></td>
<td width="46%"><img src="docs/assets/stats.png" alt="swd stats: spend per day, per model and per turn"></td>
</tr>
<tr>
<td align="center"><sub>A popup over whatever you were doing</sub></td>
<td align="center"><sub><code>swd stats</code>: where the money went</sub></td>
</tr>
</table>

<p align="center">
<img src="docs/assets/phone.png" alt="The dashboard on a narrow client: the agent list, and one agent's plan" width="80%">
<br>
<sub>From your phone over SSH. No Nerd Font needed.</sub>
</p>

> [!NOTE]
> The plan steps and percentages come from the [progress estimator](docs/estimator.md). It is off by default, because it makes small model calls (Haiku for Claude sessions, DeepSeek Flash through OpenRouter for pi ones), and has a hard daily cap of USD 0.05. Limits, cache and spend need the [statusline feed](docs/claude.md#statusline), which nocap sets up for you.

## Works with

| | |
| --- | --- |
| 💍 [tmux-onebar](https://github.com/WernerVdM97/tmux-onebar) | the tmux bar; the tile and tabs above appear on their own |
| 👁️ [lidless](https://github.com/WernerVdM97/lidless) | what your agents left behind: every repo with work that was never pushed, each under its swarmdeck face |
| 🎨 [hue-maxxing](https://github.com/WernerVdM97/hue-maxxing) | one theme for all of it; `huemax set nord` and swarmdeck follows |

## Docs

| | |
| --- | --- |
| [Install](docs/install.md) | options, TPM, dev channel, uninstall |
| [Command line](docs/cli.md) | every command and key |
| [Configuration](docs/configuration.md) | settings and palette |
| [Claude Code](docs/claude.md) · [pi](docs/pi.md) · [tmux](docs/tmux.md) | how each one is wired |
| [Alerts](docs/alerts.md) · [Estimator](docs/estimator.md) · [Ledger](docs/ledger.md) | what they do, cost and store |
| [Troubleshooting](docs/troubleshooting.md) | when something looks off |
| [Architecture](docs/architecture.md) | how it fits together |

Want your own agent harness on the deck? Adapters are welcome: start with [CONVENTIONS.md](CONVENTIONS.md).

## Licence

[MIT](LICENSE)
