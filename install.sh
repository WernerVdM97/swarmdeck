#!/usr/bin/env bash
# swarmdeck installer. Usage:
#   curl -fsSL https://raw.githubusercontent.com/WernerVdM97/swarmdeck/main/install.sh | bash
#   curl -fsSL https://raw.githubusercontent.com/WernerVdM97/swarmdeck/main/install.sh | bash -s -- --claude
# or download it, read it, run it. Options: --ref REF, --claude, --pi, --uninstall, --help.
# No sudo: everything goes under ~/.local. Runs on macOS bash 3.2 and bash 5.
OWNER=WernerVdM97
REPO=swarmdeck
# Overrides, for testing: SWARMDECK_TARBALL=<local .tar.gz>, SWARMDECK_URL_BASE, SWARMDECK_API_BASE.

main() {
  set -eu

  local url_base="${SWARMDECK_URL_BASE:-https://github.com/$OWNER/$REPO/archive}"
  local api_base="${SWARMDECK_API_BASE:-https://api.github.com/repos/$OWNER/$REPO}"
  local data="$HOME/.local/share/swarmdeck"
  case "${XDG_DATA_HOME:-}" in /*) data="$XDG_DATA_HOME/swarmdeck" ;; esac  # a relative one is invalid
  local bin="$HOME/.local/bin"
  local ref="" want_claude=0 want_pi=0 uninstall=0 rc=0

  while [ $# -gt 0 ]; do
    case "$1" in
      --ref) [ $# -ge 2 ] || die "--ref needs a branch or tag"; ref="$2"; shift 2 ;;
      --ref=*) ref="${1#--ref=}"; shift ;;
      --claude) want_claude=1; shift ;;
      --pi) want_pi=1; shift ;;
      --uninstall) uninstall=1; shift ;;
      -h|--help) usage; return 0 ;;
      *) usage >&2; die "unknown option: $1" ;;
    esac
  done

  if [ "$uninstall" = 1 ]; then
    do_uninstall "$data" "$bin"
    return $?
  fi

  check_prereqs
  # refuse before touching anything when a command name is someone else's
  check_link "$data" "$bin/swd"
  check_link "$data" "$bin/swarmdeck"
  local tmp stage="$data/.new.$$"
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/swarmdeck-install.XXXXXX")"
  # shellcheck disable=SC2064
  trap "rm -rf '$tmp' '$stage'" EXIT

  local tarball
  if [ -n "${SWARMDECK_TARBALL:-}" ]; then
    [ -f "$SWARMDECK_TARBALL" ] || die "SWARMDECK_TARBALL=$SWARMDECK_TARBALL is not a file"
    tarball="$SWARMDECK_TARBALL"
  else
    command -v curl >/dev/null 2>&1 || die "curl is required to download swarmdeck"
    [ -n "$ref" ] || ref="$(latest_tag "$api_base")"
    say "downloading $OWNER/$REPO $ref"
    tarball="$tmp/src.tar.gz"
    curl -fsSL -o "$tarball" "$url_base/$ref.tar.gz" || die "could not download $url_base/$ref.tar.gz"
  fi

  mkdir -p "$tmp/x"
  tar -xzf "$tarball" -C "$tmp/x" --strip-components=1 || die "could not unpack $tarball"
  if [ ! -x "$tmp/x/bin/swd" ] || [ ! -d "$tmp/x/src/swarmdeck" ]; then
    die "$tarball does not look like a swarmdeck release"
  fi

  local version="$ref"
  if [ -z "$version" ]; then
    version="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$tmp/x/src/swarmdeck/__init__.py" 2>/dev/null | head -n 1)"
    [ -n "$version" ] || version=local
  fi
  version="$(printf '%s' "$version" | tr '/ ' '--')"
  case "$version" in current|.*|-*) die "cannot install a version called $version" ;; esac

  local made_bin=0 update=0
  if [ -L "$data/current" ]; then update=1; fi
  if [ ! -d "$bin" ]; then made_bin=1; fi
  mkdir -p "$data" "$bin"
  if [ ! -f "$data/.installer" ]; then
    : >"$data/.installer"
    if [ "$made_bin" = 1 ]; then echo "created-bin-dir" >>"$data/.installer"; fi
  fi

  mv "$tmp/x" "$stage" || die "could not write to $data"
  put_in_place "$stage" "$data" "$version"
  say "installed $data/$version"
  say "linked    $data/current -> $version"

  # drop older versions, the folders that hold bin/swd; the new one is live
  local d
  for d in "$data"/*; do
    if [ -d "$d" ] && [ ! -L "$d" ] && [ -x "$d/bin/swd" ] && [ "$(basename "$d")" != "$version" ]; then rm -rf "$d"; fi
  done

  link "$data/current/bin/swd" "$bin/swd"
  link "$data/current/bin/swd" "$bin/swarmdeck"

  if [ "$want_claude" = 1 ]; then
    if command -v claude >/dev/null 2>&1; then
      if claude plugin marketplace add "$OWNER/$REPO" && claude plugin install "swarmdeck@$REPO"; then
        echo "claude-plugin" >>"$data/.installer"
        say "installed the Claude Code plugin swarmdeck@$REPO"
      else
        warn "the Claude Code plugin step failed; run these yourself:"
        warn "  claude plugin marketplace add $OWNER/$REPO"
        warn "  claude plugin install swarmdeck@$REPO"
        rc=1
      fi
    else
      warn "--claude given but claude is not on PATH; skipped the plugin"
      rc=1
    fi
  fi

  local ext="$data/current/integrations/pi"
  if [ "$want_pi" = 1 ]; then
    if [ ! -d "$ext" ]; then
      warn "--pi given but $version has no pi extension; skipped it (try a newer release, or --ref dev)"
      rc=1
    elif ! command -v pi >/dev/null 2>&1; then
      warn "--pi given but pi is not on PATH; skipped the extension, install it later with:"
      warn "  pi install \"$ext\""
      rc=1
    # under curl | bash stdin is this script
    elif pi install "$ext" </dev/null; then
      grep -q '^pi-extension$' "$data/.installer" || echo "pi-extension" >>"$data/.installer"
      say "installed the pi extension $ext"
    else
      warn "the pi extension step failed; run this yourself:"
      warn "  pi install \"$ext\""
      rc=1
    fi
  elif [ ! -d "$ext" ] && grep -q '^pi-extension$' "$data/.installer"; then
    warn "$version has no pi extension, so pi sessions no longer show; take the entry out of pi with:"
    warn "  pi remove \"$ext\""
  fi

  case ":$PATH:" in
    *":$bin:"*) ;;
    *) warn "$bin is not on your PATH; add it to your shell profile:  export PATH=\"\$HOME/.local/bin:\$PATH\"" ;;
  esac
  command -v tmux >/dev/null 2>&1 || warn "tmux not found: the dashboard works, the tmux tabs and tile need tmux"
  say "tmux: with TPM add  set -g @plugin '$OWNER/$REPO'  to tmux.conf, or without it add this line:"
  say "  run-shell $data/current/swarmdeck.tmux"
  if [ "$update" = 1 ] && { command -v onebar >/dev/null 2>&1 || [ -x "$bin/onebar" ]; }; then
    say "tmux-onebar keeps the old swd tile until you run:  onebar rebuild"
  fi
  say "done. Check the setup with:  swd doctor"
  return "$rc"
}

usage() {
  cat <<'USAGE'
usage: install.sh [--ref REF] [--claude] [--pi] [--uninstall]

  --ref REF     install a branch or tag (default: the latest release tag)
  --claude      also install the Claude Code plugin (needs the claude command)
  --pi          also install the pi extension (needs the pi command)
  --uninstall   remove everything this installer wrote; your settings and state stay

Installs under ~/.local/share/swarmdeck and links swd and swarmdeck into ~/.local/bin.
USAGE
}

say() { printf 'swarmdeck: %s\n' "$*"; }
warn() { printf 'swarmdeck: warning: %s\n' "$*" >&2; }
die() { printf 'swarmdeck: %s\n' "$*" >&2; exit 1; }

check_prereqs() {
  command -v tar >/dev/null 2>&1 || die "tar is required"
  if [ "$(uname -s)" = Darwin ] && ! xcode-select -p >/dev/null 2>&1; then
    # without the command line tools /usr/bin/python3 is a stub that opens an installer dialog
    case "$(command -v python3 2>/dev/null || true)" in
      ""|/usr/bin/python3) die "python3 needs the command line tools: run  xcode-select --install  and re-run this" ;;
    esac
  fi
  command -v python3 >/dev/null 2>&1 || die "python3 3.9 or newer is required (not found)"
  python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' \
    || die "python3 is $(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])') but 3.9 or newer is required"
}

latest_tag() {
  local api="$1" body tag
  body="$(curl -fsSL "$api/releases/latest" 2>/dev/null || true)"
  tag="$(printf '%s' "$body" | sed -n 's/.*"tag_name": *"\([^"]*\)".*/\1/p' | head -n 1)"
  if [ -z "$tag" ]; then
    body="$(curl -fsSL "$api/tags?per_page=1" 2>/dev/null || true)"
    tag="$(printf '%s' "$body" | sed -n 's/.*"name": *"\([^"]*\)".*/\1/p' | head -n 1)"
  fi
  [ -n "$tag" ] || die "no release found; pass --ref main (or another branch or tag)"
  printf '%s\n' "$tag"
}

# put_in_place STAGE DATA VERSION: only renames, so a run that fails or is interrupted leaves the
# version that worked
put_in_place() {
  local stage="$1" data="$2" version="$3" old="$2/.old.$$"
  trap '' INT TERM HUP
  if [ -d "$data/$version" ]; then mv "$data/$version" "$old"; fi
  if ! mv "$stage" "$data/$version"; then
    if [ -d "$old" ]; then mv "$old" "$data/$version"; fi
    die "could not write to $data"
  fi
  ln -sfn "$version" "$data/current"
  trap - INT TERM HUP
  rm -rf "${data:?}"/.old.* "${data:?}"/.new.*
}

# ours DATA LINK: is it a link this installer made, and not one to a clone or another package
ours() {
  [ -L "$2" ] || return 1
  case "$(readlink "$2")" in
    "$1/current/bin/swd"|*/share/swarmdeck/current/bin/swd) return 0 ;;
  esac
  return 1
}

check_link() {
  if ours "$1" "$2"; then return 0; fi
  if [ -L "$2" ]; then die "$2 exists and is not a link this installer made; move it away and re-run"; fi
  if [ -e "$2" ]; then die "$2 exists and is not a link; move it away and re-run"; fi
}

link() {
  ln -sfn "$1" "$2"
  say "linked    $2 -> $1"
}

do_uninstall() {
  local data="$1" bin="$2" l found=0
  if [ -f "$data/.installer" ] && grep -q '^claude-plugin$' "$data/.installer"; then
    if command -v claude >/dev/null 2>&1; then
      claude plugin uninstall "swarmdeck@$REPO" >/dev/null 2>&1 || warn "could not uninstall the Claude Code plugin"
      claude plugin marketplace remove "$REPO" >/dev/null 2>&1 || true
      say "removed the Claude Code plugin"
    else
      warn "claude is not on PATH: remove the plugin yourself with  claude plugin uninstall swarmdeck@$REPO"
    fi
  fi
  if [ -f "$data/.installer" ] && grep -q '^pi-extension$' "$data/.installer"; then
    local ext="$data/current/integrations/pi"
    if ! command -v pi >/dev/null 2>&1; then
      warn "pi is not on PATH: remove the extension yourself with  pi remove \"$ext\""
    elif pi remove "$ext" </dev/null >/dev/null 2>&1; then
      say "removed the pi extension"
    else
      warn "could not remove the pi extension; run  pi remove \"$ext\""
    fi
  fi
  for l in "$bin/swd" "$bin/swarmdeck"; do
    if ours "$data" "$l"; then rm -f "$l"; say "removed   $l"; found=1; fi
  done
  if [ -d "$data" ]; then
    local made_bin=0 real
    real="$(cd "$data" && pwd -P)"
    if [ -f "$data/.installer" ] && grep -q '^created-bin-dir$' "$data/.installer"; then made_bin=1; fi
    local d
    for d in "$data"/*; do
      if [ -d "$d" ] && [ ! -L "$d" ] && [ -x "$d/bin/swd" ]; then rm -rf "${d:?}"; fi
    done
    rm -rf "${data:?}"/.old.* "${data:?}"/.new.*
    rm -f "$data/current" "$data/.installer"
    if rmdir "$data" 2>/dev/null; then say "removed   $data"; else say "kept      $data (it holds files swarmdeck did not put there)"; fi
    found=1
    # macOS's python keeps bytecode under ~/Library/Caches, mirroring the source path
    if [ -d "$HOME/Library/Caches/com.apple.python$real" ]; then
      rm -rf "${HOME:?}/Library/Caches/com.apple.python${real:?}"
      say "removed   $HOME/Library/Caches/com.apple.python$real"
    fi
    if [ "$made_bin" = 1 ] && rmdir "$bin" 2>/dev/null; then say "removed   $bin (it was empty)"; fi
  fi
  [ "$found" = 1 ] || say "nothing to remove"
  say "if you added the run-shell line for swarmdeck.tmux to tmux.conf, remove it yourself"
  say "kept your settings and state: swd doctor lists them; delete ~/.config/swarmdeck and ~/.local/state/swarmdeck yourself if you want them gone"
}

main "$@"
