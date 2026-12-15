#!/usr/bin/env bash
set -euo pipefail
version=0.0.4
digest=f30c23f822e7d0570f48b2e7d7cab22206473f27b6bb1c821b85df8903dd32aa
dest="$HOME/.local/bin/decky"
if [[ $(uname -sm) != 'Linux x86_64' ]]; then
  echo 'This asset requires Linux x86_64.' >&2
  exit 1
fi
mkdir -p "$(dirname "$dest")"
if [[ -e $dest ]]; then
  echo "$digest  $dest" | sha256sum -c -
else
  tmp=$(mktemp "${dest}.XXXXXX")
  trap 'rm -f -- "$tmp"' EXIT
  curl -fLsS --max-time 120 "https://github.com/SteamDeckHomebrew/cli/releases/download/$version/decky-linux-x86_64" -o "$tmp"
  echo "$digest  $tmp" | sha256sum -c -
  chmod 755 "$tmp"
  ln "$tmp" "$dest"
fi
"$dest" plugin build --help >/dev/null
