#!/usr/bin/env bash

set -euo pipefail

DECKY_INSTALL_URL="${DECKY_INSTALL_URL:-https://github.com/SteamDeckHomebrew/decky-installer/releases/latest/download/user_install_script.sh}"
HOME_DIR="${XONE_REPAIR_HOME:-$HOME}"
PLUGINS_DIR="$HOME_DIR/homebrew/plugins"
TEMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/xone-repair.XXXXXX")"
REBOOT_REQUIRED=0
ORIGINAL_READONLY="unknown"

cleanup() {
    restore_readonly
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

restore_readonly() {
    if [ "$ORIGINAL_READONLY" = "enabled" ]; then
        sudo steamos-readonly enable
    fi
}

repair_packages() {
    local kernel_pkg kernel_version header_target headers_match=1
    ORIGINAL_READONLY="$(steamos-readonly status 2>/dev/null || echo unknown)"
    kernel_pkg="$(cat "/usr/lib/modules/$(uname -r)/pkgbase" 2>/dev/null || true)"
    [ -n "$kernel_pkg" ] ||
        fail "Could not identify the package owning the running kernel."
    read -r kernel_pkg kernel_version < <(pacman -Q "$kernel_pkg")
    header_target="${kernel_pkg}-headers=${kernel_version}"

    if [ "$ORIGINAL_READONLY" = "enabled" ]; then
        log "Temporarily disabling SteamOS filesystem protection..."
        sudo steamos-readonly disable
    fi

    if ! sudo pacman-key --list-keys >/dev/null 2>&1; then
        sudo pacman-key --init
    fi
    sudo pacman-key --populate archlinux holo

    log "Restoring build packages..."
    for required_tool in gcc make dkms; do
        if ! command -v "$required_tool" >/dev/null 2>&1; then
            log "$required_tool executable is missing; forcing package repair..."
            sudo pacman -S --noconfirm "$required_tool"
        fi
    done

    for required in Makefile Module.symvers include/config/kernel.release; do
        [ -f "/usr/lib/modules/$(uname -r)/build/$required" ] || headers_match=0
    done
    if [ "$headers_match" -ne 1 ] ||
        [ "$(cat "/usr/lib/modules/$(uname -r)/build/include/config/kernel.release" 2>/dev/null)" != "$(uname -r)" ]; then
        log "Matching kernel headers are missing; forcing package repair..."
        sudo pacman -S --noconfirm "$header_target"
    fi

    restore_readonly
    ORIGINAL_READONLY="unknown"
}

find_plugin_dir() {
    python3 - "$PLUGINS_DIR" <<'PY'
import json
import pathlib
import sys

plugins_dir = pathlib.Path(sys.argv[1])
matches = []
for manifest in plugins_dir.glob("*/plugin.json"):
    try:
        if json.loads(manifest.read_text()).get("name") == "Xone Driver Manager":
            matches.append(manifest.parent)
    except (OSError, ValueError):
        continue
if len(matches) != 1:
    raise SystemExit("Expected exactly one Xone Driver Manager plugin installation")
print(matches[0])
PY
}

repair_drivers() {
    local plugin_dir installer
    plugin_dir="$(find_plugin_dir)" ||
        fail "Xone Driver Manager is missing. Reinstall the verified plugin ZIP first."
    installer="$plugin_dir/scripts/install.sh"
    [ -f "$installer" ] ||
        fail "The installed plugin does not contain its driver maintenance helper."

    repair_packages
    log "Restoring packages and installing xone for $(uname -r)..."
    local status=0
    sudo bash "$installer" || status=$?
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
    require_command pacman
    require_command python3
    require_command sudo
    require_command systemctl

    ensure_decky
    repair_drivers
    restart_decky

    if [ "$REBOOT_REQUIRED" -eq 1 ]; then
        log "The kernel or headers changed. Reboot, then run this launcher once more."
    else
        log "Repair complete."
    fi
}

main "$@"
