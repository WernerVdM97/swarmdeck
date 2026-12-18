#!/usr/bin/env bash
# SessionStart, synchronous: when swd is missing, tell the user once a day how to install it.
# Prints {"systemMessage": "..."}, which Claude Code shows to the user and keeps out of the
# model's context (an async hook would deliver it to the model instead). Silent otherwise
# and always exit 0. The stamp is a file in ${CLAUDE_PLUGIN_DATA}, tested by its mtime.

DAY=86400
MESSAGE='swarmdeck is enabled but the swd command is not on your PATH, so agents will not show up. Install it with: curl -fsSL https://raw.githubusercontent.com/WernerVdM97/swarmdeck/main/install.sh | bash'

mtime() {
  # GNU stat takes -c, BSD stat takes -f
  if stat -c %Y / >/dev/null 2>&1; then stat -c %Y "$1"; else stat -f %m "$1"; fi
}

main() {
  command -v swd >/dev/null 2>&1 && return 0
  local dir stamp now mt
  dir="${CLAUDE_PLUGIN_DATA:-${XDG_CACHE_HOME:-$HOME/.cache}/swarmdeck}"
  stamp="$dir/install-hint"
  now="$(date +%s)"
  if [ -f "$stamp" ]; then
    mt="$(mtime "$stamp" 2>/dev/null)"
    case "$mt" in
      ''|*[!0-9]*) return 0 ;;  # cannot tell the age: silent, not a hint every session
      *) [ $((now - mt)) -ge $DAY ] || [ "$mt" -gt "$now" ] || return 0 ;;
    esac
  fi
  # no stamp, no message: better silent than a hint on every session
  mkdir -p "$dir" 2>/dev/null && touch "$stamp" 2>/dev/null || return 0
  printf '{"systemMessage": "%s"}\n' "$MESSAGE"
}

main "$@" 2>/dev/null
exit 0
