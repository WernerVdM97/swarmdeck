#!/usr/bin/env bash
# swarmdeck installer. Usage:
#   curl -fsSL https://raw.githubusercontent.com/WernerVdM97/swarmdeck/main/install.sh | bash
#   curl -fsSL https://raw.githubusercontent.com/WernerVdM97/swarmdeck/main/install.sh | bash -s -- --claude
# or download it, read it, run it. Options: --ref REF, --claude, --uninstall, --help.
# No sudo: everything goes under ~/.local. Runs on macOS bash 3.2 and bash 5.
OWNER=WernerVdM97
REPO=swarmdeck
# Overrides, for testing: SWARMDECK_TARBALL=<local .tar.gz>, SWARMDECK_URL_BASE, SWARMDECK_API_BASE.

main() {
  set -eu

  local url_base="${SWARMDECK_URL_BASE:-https://github.com/$OWNER/$REPO/archive}"
  local api_base="${SWARMDECK_API_BASE:-https://api.github.com/repos/$OWNER/$REPO}"
  local data="${XDG_DATA_HOME:-$HOME/.local/share}/swarmdeck"
  local bin="$HOME/.local/bin"
  local ref="" want_claude=0 uninstall=0 rc=0

  while [ $# -gt 0 ]; do
    case "$1" in
      --ref) [ $# -ge 2 ] || die "--ref needs a branch or tag"; ref="$2"; shift 2 ;;
      --ref=*) ref="${1#--ref=}"; shift ;;
      --claude) want_claude=1; shift ;;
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
  local tmp
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/swarmdeck-install.XXXXXX")"
  # shellcheck disable=SC2064
  trap "rm -rf '$tmp'" EXIT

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

  local made_bin=0
  if [ ! -d "$bin" ]; then made_bin=1; fi
  mkdir -p "$data" "$bin"
  if [ ! -f "$data/.installer" ]; then
    : >"$data/.installer"
    if [ "$made_bin" = 1 ]; then echo "created-bin-dir" >>"$data/.installer"; fi
  fi

  rm -rf "${data:?}/${version:?}"
  mv "$tmp/x" "$data/$version"
  ln -sfn "$version" "$data/current"
  say "installed $data/$version"
  say "linked    $data/current -> $version"

  # drop older versions; the new one is live
  local d
  for d in "$data"/*; do
    if [ -d "$d" ] && [ ! -L "$d" ] && [ "$(basename "$d")" != "$version" ]; then rm -rf "$d"; fi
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

  case ":$PATH:" in
    *":$bin:"*) ;;
    *) warn "$bin is not on your PATH; add it to your shell profile:  export PATH=\"\$HOME/.local/bin:\$PATH\"" ;;
  esac
  command -v tmux >/dev/null 2>&1 || warn "tmux not found: the dashboard works, the tmux tabs and tile need tmux"
  say "tmux: with TPM add  set -g @plugin '$OWNER/$REPO'  to tmux.conf, or without it add this line:"
  say "  run-shell $data/current/swarmdeck.tmux"
  say "done. Check the setup with:  swd doctor"
  return "$rc"
}

usage() {
  cat <<'USAGE'
usage: install.sh [--ref REF] [--claude] [--uninstall]

  --ref REF     install a branch or tag (default: the latest release tag)
  --claude      also install the Claude Code plugin (needs the claude command)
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

link() {
  local target="$1" at="$2"
  if [ -e "$at" ] || [ -L "$at" ]; then
    if [ -L "$at" ]; then
      case "$(readlink "$at")" in
        */swarmdeck/*) ;;
        *) die "$at exists and is not a swarmdeck link; move it away and re-run" ;;
      esac
    else
      die "$at exists and is not a link; move it away and re-run"
    fi
  fi
  ln -sfn "$target" "$at"
  say "linked    $at -> $target"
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
  for l in "$bin/swd" "$bin/swarmdeck"; do
    if [ -L "$l" ]; then
      case "$(readlink "$l")" in
        */swarmdeck/*) rm -f "$l"; say "removed   $l"; found=1 ;;
      esac
    fi
  done
  if [ -d "$data" ]; then
    local made_bin=0 real
    real="$(cd "$data" && pwd -P)"
    if [ -f "$data/.installer" ] && grep -q '^created-bin-dir$' "$data/.installer"; then made_bin=1; fi
    rm -rf "${data:?}"
    say "removed   $data"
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
