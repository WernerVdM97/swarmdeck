# Alerts

An alert fires once per transition into `waiting`, `done`, `error` or (when enabled) `quiet`. Each can ring the bell, raise a desktop banner, or, when you are already looking at the pane, show a short tmux message instead.

A parent that is done while its subagents still work (`delegating`) does not ring yet. The `done` alert waits for the last subagent and then rings once, from `swd tick`: 3 to 13 seconds later, because Claude usually prompts the parent again at once with the result, and then the end of that run rings instead. It does not ring when you have looked at the pane since. `alert_done_min` counts from the prompt to the end of the last subagent. A background subagent that asks for permission meanwhile rings as `waiting` whatever `alert_subagents` says.

Alerts never fire for the pane you are looking at (pane, window and client focus), except the soft message: with `alert_soft` on, a transition in the pane in front of you shows a 3 s `tmux display-message` on the status line (for example "myrepo needs you") instead of a bell and banner. Set `alert_soft 0` to ring anyway. The dashboard's bell pill is on while either `alert_bell` or `alert_banner` is on, and `b` sets both; the soft message has its own key.

All keys are in [configuration.md](configuration.md): `alerts` (master switch), `alert_waiting`, `alert_done` with `alert_done_min`, `alert_error`, `alert_quiet`, `alert_subagents`, `alert_soft`, `alert_banner`, `alert_bell`, `alert_osc` and `alert_max_age`.

## Testing

`swd alert --test [waiting|done|error] [--soft]` fires a test alert at the pane you run it in, through the same delivery code as a real one. Without `--soft` the bell and banner always fire, even though you are looking at the pane. The tier toggles apply; the per-state toggles and the master switch do not, so a test always runs. Run it inside tmux.

## How a banner reaches your terminal

- Bell: sound is whatever your terminal does with a BEL, and the tab is marked in tmux.
- Banner: an OSC 9 or OSC 777 sequence sent through tmux passthrough. iTerm2 shows OSC 9 only; Ghostty and WezTerm show both, so `alert_osc both` raises two banners there. Windows Terminal rings the bell only.
- From another session: tmux drops BEL and OSC to clients on sessions the pane is not in, so swd writes them straight to the viewing client's terminal. It needs a client attached to some session.
- `allow-passthrough` is per pane, not global: swd switches it on for agent panes only. A test in a plain pane turns it on briefly and puts it back. If banners fail in an agent pane, check `tmux show -pv allow-passthrough` there.
- iTerm2 needs macOS notifications allowed for it and Settings, Profiles, Terminal, "Send escape sequence-generated alerts"; it prefixes its own session label.
