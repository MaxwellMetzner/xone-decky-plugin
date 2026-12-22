#!/usr/bin/env bash

set -euo pipefail

PLUGIN_REPO="${XONE_PLUGIN_REPO:-MaxwellMetzner/xone-decky-plugin}"
DECKY_INSTALL_URL="${DECKY_INSTALL_URL:-https://github.com/SteamDeckHomebrew/decky-installer/releases/latest/download/user_install_script.sh}"
HOME_DIR="${XONE_REPAIR_HOME:-$HOME}"
PLUGINS_DIR="$HOME_DIR/homebrew/plugins"
PLUGIN_DIR="$PLUGINS_DIR/xone-driver-manager"
TEMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/xone-repair.XXXXXX")"
REBOOT_REQUIRED=0

cleanup() {
    rm -rf "$TEMP_DIR"
}
trap cleanup EXIT

log() {
    echo "[xone-repair] $*"
}

fail() {
    echo "[xone-repair] ERROR: $*" >&2
    exit 1
}

require_command() {
    command -v "$1" >/dev/null 2>&1 || fail "Required command is unavailable: $1"
}

ensure_not_root() {
    [ "$(id -u)" -ne 0 ] ||
        fail "Run this launcher as the deck user; it will request sudo when needed."
}

ensure_decky() {
    if systemctl is-active --quiet plugin_loader.service; then
        log "Decky Loader is already running."
        return
    fi

    if systemctl cat plugin_loader.service >/dev/null 2>&1; then
        log "Restarting the existing Decky Loader service..."
        sudo systemctl enable --now plugin_loader.service
        return
    fi

    log "Decky Loader is missing; running the official Decky installer..."
    curl -fL --retry 3 "$DECKY_INSTALL_URL" -o "$TEMP_DIR/install-decky.sh"
    bash "$TEMP_DIR/install-decky.sh"
    systemctl is-active --quiet plugin_loader.service ||
        fail "Decky Loader is still unavailable after installation."
}

latest_plugin_url() {
    local release_json
    release_json="$(
        curl -fLsS --retry 3 \
            "https://api.github.com/repos/$PLUGIN_REPO/releases/latest"
    )"
    python3 -c '
import json
import sys

release = json.load(sys.stdin)
for asset in release.get("assets", []):
    name = asset.get("name", "")
    if name.startswith("xone-driver-manager-") and name.endswith(".zip"):
        print(asset["browser_download_url"])
        raise SystemExit(0)
raise SystemExit("No xone-driver-manager ZIP found in the latest release")
' <<<"$release_json"
}

install_latest_plugin() {
    local plugin_url
    plugin_url="$(latest_plugin_url)"
    [ -n "$plugin_url" ] || fail "Could not determine the latest plugin download."

    log "Downloading the latest Xone Driver Manager release..."
    curl -fL --retry 3 "$plugin_url" -o "$TEMP_DIR/plugin.zip"
    bsdtar -tf "$TEMP_DIR/plugin.zip" >/dev/null

    sudo mkdir -p "$PLUGINS_DIR"
    log "Replacing the existing Xone Driver Manager installation..."
    python3 - "$PLUGINS_DIR" <<'PY' | while IFS= read -r existing; do
import json
import pathlib
import sys

plugins_dir = pathlib.Path(sys.argv[1])
for manifest in plugins_dir.glob("*/plugin.json"):
    try:
        if json.loads(manifest.read_text()).get("name") == "Xone Driver Manager":
            print(manifest.parent)
    except (OSError, ValueError):
        continue
PY
        [ -n "$existing" ] && sudo rm -rf -- "$existing"
    done

    sudo rm -rf "$PLUGIN_DIR"
    sudo mkdir -p "$PLUGIN_DIR"
    sudo bsdtar -xpf "$TEMP_DIR/plugin.zip" -C "$PLUGIN_DIR" --strip-components=1
    [ -x "$PLUGIN_DIR/defaults/scripts/install.sh" ] ||
        fail "The downloaded plugin does not contain its driver installer."
}

repair_drivers() {
    log "Restoring packages and installing xone for $(uname -r)..."
    local status=0
    sudo bash "$PLUGIN_DIR/defaults/scripts/install.sh" || status=$?
    if [ "$status" -eq 100 ]; then
        REBOOT_REQUIRED=1
        return 0
    fi
    [ "$status" -eq 0 ] || return "$status"
}

restart_decky() {
    log "Restarting Decky Loader..."
    sudo systemctl restart plugin_loader.service
}

main() {
    ensure_not_root
    require_command curl
    require_command python3
    require_command bsdtar
    require_command sudo
    require_command systemctl

    ensure_decky
    install_latest_plugin
    repair_drivers
    restart_decky

    if [ "$REBOOT_REQUIRED" -eq 1 ]; then
        log "The kernel or headers changed. Reboot, then run this launcher once more."
    else
        log "Repair complete."
    fi
}

main "$@"
