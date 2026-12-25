#!/usr/bin/env bash
# swarmdeck tmux integration (TPM entry; others: run-shell this file from tmux.conf).
#
#   @swd_key   the dashboard key in the prefix table (default a)
#
# Sets the width pickers (@swd_win_pick, @swd_pill_pick) and @swd_tab_name (default #W), the dashboard popup binding, the focus hook (swd seen), the close hooks (swd tick) and
# focus-events. Without tmux-onebar (@onebar_version unset) it also appends a guarded tick
# to status-right, once; with onebar loaded the tick is the tile's job and that one stays quiet. allow-passthrough is never set here: swd turns it on for agent
# panes only. Safe to run again: hooks use fixed slots, the binding is replaced, the tick
# is added once. Everything is guarded on `command -v swd`, so a machine without swd is silent.

SLOT=20
SWD='command -v swd >/dev/null 2>&1'

# The stamp guard is load-bearing: swd publishes with refresh-client, and any #() job in the
# status line re-runs on every refresh, so an unguarded job re-triggers itself in a loop.
# It runs swd tick at most once per 10 s, kept in @swd_tick_at. %% survives tmux's strftime.
# It does nothing while @onebar_version is set, checked on every run: onebar keeps a foreign
# #() job it finds in status-right (spec 4.4) and runs the tile's own job, so a fallback left
# in place would tick twice.
# shellcheck disable=SC2016  # the $ are for the job's shell, not this one
TICK='#('"$SWD"' && [ -z "$(tmux show -gqv @onebar_version)" ] && n=$(date +%%s) && l=$(tmux show -gqv @swd_tick_at) && d=$((n - ${l:-0})) && { [ $d -ge 10 ] || [ $d -lt 0 ]; } && tmux set -g @swd_tick_at $n && swd tick >/dev/null 2>&1; true)'

opt() {
  local v
  v="$(tmux show -gqv "$1")"
  printf '%s' "${v:-$2}"
}

hooks() {
  local quiet="run-shell -b '$SWD && swd tick >/dev/null 2>&1; true'"
  # compared with nothing: a bare if -F takes an id that starts with 0 for false
  tmux set-hook -g "pane-focus-in[$SLOT]" \
    "if -F '#{!=:#{@swd_id},}' \"run-shell -b '$SWD && swd seen --pane #{pane_id} >/dev/null 2>&1; true'\""
  local h
  for h in pane-exited after-kill-pane window-unlinked session-closed; do
    tmux set-hook -g "${h}[$SLOT]" "$quiet"
  done
  tmux set -g focus-events on
}

# the width switch for the published strings: plain glyphs and Greek faces under 63 columns
picks() {
  # the published tabs print the window name through @swd_tab_name; default to the plain name
  [ -n "$(tmux show -gqv @swd_tab_name)" ] || tmux set -g @swd_tab_name '#W'
  tmux set -g @swd_win_pick '#{?#{e|<:#{client_width},63},#{E:@swd_win_plain},#{E:@swd_win_nf}}'
  tmux set -g @swd_pill_pick '#{?#{e|<:#{client_width},63},#{E:@swd_pill_plain},#{E:@swd_pill_nf}}'
}

# display-popup takes -b, -e, -S and -T from tmux 3.3. The leading major.minor of `tmux -V` decides
# (3.2a is 3.2, 3.5 is 3.5); anything unparseable (master, next-3.6, openbsd-7.5) is new.
popup_borders() {
  local v major minor
  v="$(tmux -V 2>/dev/null)"
  if [[ $v =~ ^tmux[[:space:]]+([0-9]+)\.([0-9]+) ]]; then
    major=${BASH_REMATCH[1]}
    minor=${BASH_REMATCH[2]}
    # 10# so a leading zero is not read as octal
    if [ $((10#$major)) -lt 3 ] || { [ $((10#$major)) -eq 3 ] && [ $((10#$minor)) -lt 3 ]; }; then
      return 1
    fi
  fi
  return 0
}

popup() {
  local key bound
  key="$(opt @swd_key a)"
  bound="$(tmux show -gqv @swd_key_bound)"
  if [ -n "$bound" ] && [ "$bound" != "$key" ]; then
    tmux unbind-key "$bound"
  fi
  # a square (heavy) border and a title where tmux has them; older tmux gets a plain popup.
  # A link opens or is copied depending on the client that opened the popup (links.py); a
  # variable, because an swd older than this plugin would refuse a flag it does not know.
  local look="" style
  if popup_borders; then
    style="$(tmux show -gqv @swd_popup_style)"
    look="-e SWD_CLIENT_PID=#{client_pid} -b heavy "
    [ -n "$style" ] && look="$look-S '$style' "
    look="$look-T ' swd ' "
  fi
  tmux bind-key -N "Agents dashboard" "$key" if-shell "$SWD" \
    "run -C \"display-popup -E -w '#{?#{e|<:#{client_width},58},#{client_width},58}' -h '#{?#{e|<:#{client_height},22},#{client_height},22}' -x R -y S ${look}'swd dash --popup --client-width #{client_width}'\""
  tmux set -g @swd_key_bound "$key"
}

tick() {
  local sr
  sr="$(tmux show -gqv status-right)"
  # onebar runs the tick as the tile's job: nothing to add; an earlier fallback goes quiet by itself
  [ -n "$(tmux show -gqv @onebar_version)" ] && return 0
  case "$sr" in
    *'tmux set -g @swd_tick_at'*) ;;  # ours is there, whichever version wrote it
    *) tmux set -ga status-right "$TICK" ;;  # append: 3.4 shows $x as \$x, so never write $sr back
  esac
}

main() {
  command -v tmux >/dev/null 2>&1 || exit 0
  hooks
  picks
  popup
  tick
}

main "$@"
