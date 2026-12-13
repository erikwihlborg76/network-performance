#!/usr/bin/env bash
set -euo pipefail

fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }
need() { command -v "$1" >/dev/null 2>&1 || fail "Missing dependency: $1"; }

case ${1:-} in
    -h|--help)
        printf 'Usage: bash scripts/install.sh [--check]\nInstall RRUL client packages on Ubuntu or Debian, or check an existing installation.\n'
        exit 0
        ;;
    --check) ;;
    '')
        need apt-get
        if ((EUID == 0)); then
            elevate=()
        else
            need sudo
            elevate=(sudo)
        fi
        "${elevate[@]}" apt-get update
        "${elevate[@]}" apt-get install flent netperf python3 python3-matplotlib imagemagick iputils-ping fping
        ;;
    *) fail 'Unknown option (see --help)' ;;
esac

for tool in flent netperf python3 ping; do need "$tool"; done
command -v magick >/dev/null 2>&1 || command -v convert >/dev/null 2>&1 \
    || fail 'ImageMagick is required (magick or convert)'
python3 -c 'import matplotlib' || fail 'Python Matplotlib is unavailable'
printf 'RRUL client dependencies found. A reachable netserver with compatible netperf is still required.\n'
