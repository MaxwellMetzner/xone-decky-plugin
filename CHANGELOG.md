# Changelog

### Unreleased

- Merge the Steam Deck reliability panel, diagnostics and managed driver lifecycle into `main`.
- Add a manual Desktop repair launcher for restoring Decky and repairing the installed driver after SteamOS updates.
- Recognize the exact reviewed legacy upstream DKMS registration, including its generated `#VERSION#` substitutions, while rejecting other source changes.
- Pin the upstream xone v0.6.1 release and provide install, update, reinstall, verification and rollback.
- Repair safely recoverable firmware and source permissions that were created by older installers.
- Force-repair missing DKMS/tool/header executables after SteamOS updates and package the Desktop recovery assets with releases.
- Passively detect controllers that never produce input and add rumble identification to the compact controller rows.
- Fix Decky switch thumb sizing and add dismiss-all for plugin messages.

### 0.4.0-rc.2

- Distinguish controllers on this adapter from controllers using other connections.
- Build separate upstream and experimental installers. Verify the installed xone version and block automatic switches between driver families.
- Include the experimental driver source, build manifest and checksums alongside the two plugin ZIPs. Updates are manual.

### 0.4.0-rc.1

- Show adapter status, numbered controllers and battery levels in a compact view. Open one Advanced section at a time.
- Surface connection issues and offer a read-only status check. Only offer driver attachment for a recognized, detached adapter.
- Add diagnostic history, report export and read-only driver verification. Keep driver changes behind confirmation.
- Withdraw USB reset after a shared dock disconnect. A failed wake can still require physically reconnecting the Xbox adapter.
- Keep in-panel upstream updates disabled. The package contains no experimental kernel modules. Driver repair and removal still need hardware validation.

### 0.3.3

 - Fix headers being installed for the wrong kernel package on SteamOS preview/beta builds (e.g. `-drm-exec`), causing an unbreakable DKMS "kernel headers mismatch" reboot loop ([xone-steam-deck-installer#1](https://github.com/SavageCore/xone-steam-deck-installer/issues/1)). Kernel package is now derived from the actual running kernel via `pkgbase` instead of guessing the latest installed `linux-neptune-N`
 - Fail with a clear message instead of rebooting when no headers package exists for the running kernel

### 0.3.2

 - Fix false "Update Available" banner after dkms is wiped by a SteamOS update
 - Deploy plugins by extracting as root on the Deck, not via unprivileged rsync
 - Switch local build/deploy to the official Decky CLI

### 0.3.1

 - Fix `set -e` / exit-code bugs in install.sh and improve error surfacing
 - Fix build artifact name
 - Remove leftover update zip and backup folder once an update finishes

### 0.3.0

 - Implement auto-update
 - Fix incorrect zip name when adding version, now finds any zip
 - Rename "Xone Manager" to "Xone Driver Manager"

### 0.2.1

 - Fix path to scripts dir after packaging moved to Decky CLI
 - Update README to reflect new update procedure

### 0.2.0

 - Implement update check system
 - Enhance UI with always-visible pairing toggle and version display
 - Fix package command for building the plugin
 - Standardize build process with official decky-cli
 - Switch local builds (Windows) to a custom remote builder

### 0.1.1

 - Add real-time pairing status polling
 - Clarify building-from-source installation steps

### 0.1.0

 - Initial release: Decky Loader plugin to manage xone and xpad-noone drivers on Steam Deck
