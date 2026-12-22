![GitHub Actions Workflow Status](https://img.shields.io/github/actions/workflow/status/MaxwellMetzner/xone-decky-plugin/shellcheck.yml?style=for-the-badge&label=ShellCheck)
![Black](https://img.shields.io/github/actions/workflow/status/MaxwellMetzner/xone-decky-plugin/black.yml?style=for-the-badge&label=Black)
![JS/TS Standard Style](https://img.shields.io/badge/code%20style-standard-brightgreen?style=for-the-badge)

![GitHub Downloads (all assets, all releases)](https://img.shields.io/github/downloads/MaxwellMetzner/xone-decky-plugin/total?style=for-the-badge)

# Xone Driver Manager - Decky Plugin

A [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) plugin to install and manage the [xone](https://github.com/MaxwellMetzner/xone) Linux kernel driver for Xbox One and Xbox Series X|S accessories.

xone is a modern replacement for xpad, aiming to be compatible with Microsoft's Game Input Protocol (GIP). Installing xone will disable the xpad kernel driver. If you still use Xbox or Xbox 360 peripherals, this plugin also installs [xpad-noone](https://github.com/forkymcforkface/xpad-noone) as a replacement for xpad.

The upstream xone installer also blacklists and may unload `mt76x2u`, which can
affect other USB Wi-Fi devices that use that driver.

## Features

- **One-click driver installation** - Install the xone and xpad-noone drivers directly from Gaming Mode
- **Easy uninstallation** - Remove drivers cleanly with a single click
- **Pairing mode control** - Enable/disable dongle pairing mode without leaving Gaming Mode
- **Wireless controller status** - See connected gamepads, coarse battery levels and firmware versions, and identify a controller with a short rumble
- **SteamOS update detection** - Automatically notifies you when drivers need reinstalling after a system update
- **Persistent messages** - Keep installation errors, reboot instructions, and diagnostic output visible until dismissed

## Screenshots

|               Not Installed                |              Installing              |             Installed              |            Pairing             |
| :----------------------------------------: | :----------------------------------: | :--------------------------------: | :----------------------------: |
| ![Not Installed](assets/not-installed.png) | ![Installing](assets/installing.png) | ![Installed](assets/installed.png) | ![Pairing](assets/pairing.png) |

## Installation

> [!NOTE]
> The Decky store does not accept plugins that disable read-only so you must install manually. See [the PR](https://github.com/SteamDeckHomebrew/decky-plugin-database/pull/968#pullrequestreview-3730477839) for more information.

1. Download the `.zip` from the latest [fork release](https://github.com/MaxwellMetzner/xone-decky-plugin/releases/latest) page.
2. Open the Decky settings and navigate to **Developer**.
3. Click **Install Plugin from ZIP File**.
4. Select the downloaded `.zip` file.

### Updates

Since this plugin is not on the Decky Store, you won't get automatic updates through the store/Decky Loader.

The plugin includes a built-in update system. When a release from this fork is
detected, a button allows the update to be downloaded and installed from within
Decky. The Quick Access Menu refreshes to apply the change.

The updater installs releases from this fork rather than replacing the customized
build with an upstream release.

### Building from Source

Building requires the [Decky CLI](https://github.com/SteamDeckHomebrew/cli) and Docker (or Podman).

1. Clone the repository
2. Run `pnpm install` to install dependencies
3. Run `pnpm setup:decky` once to install the Decky CLI
4. Run `pnpm package` to build and package the plugin - the `.zip` is written to `out/`
5. Transfer the `.zip` file to your Steam Deck and follow the manual installation steps above, or copy `.env.example` to `.env`, fill in your Deck's IP, SSH key and deck user password (needed for the remote `sudo` steps even though SSH login uses a key), and run `pnpm deploy` to build and push it directly

> [!NOTE]
> Because this plugin requests the `root` flag, Decky Loader re-chowns its install directory back to `root` whenever the plugin reloads (a security measure so an unprivileged user can't tamper with code that runs as root) - including via its live-reload file watcher, which can race an unprivileged copy. `pnpm deploy` (`scripts/deploy.sh`) sidesteps this by uploading the zip as `deck` and extracting it as `root` on the Deck directly, the same approach the official [decky-plugin-template](https://github.com/SteamDeckHomebrew/decky-plugin-template)'s VS Code tasks use, rather than using `decky plugin deploy`'s built-in unprivileged rsync.

VS Code tasks (`.vscode/tasks.json`) are also provided for the above via **Terminal → Run Task**.

## Usage

1. Open Quick Access Menu (⋯ button)
2. Navigate to the Decky tab (plug icon)
3. Click on "Xone Driver Manager"
4. Click **Install Drivers** to install the drivers

Messages and instructions remain in the plugin until dismissed, and are saved
in browser storage when available. Installation messages can include expandable
diagnostic output, including package manager errors. **Dismiss** permanently
removes the message when storage is available.

### Pairing a Controller to the Dongle

1. Click the toggle to enable pairing mode (dongle LED will blink)
2. Hold the pairing button on your Xbox controller until the Xbox logo blinks rapidly
3. The controller will connect automatically
4. Disable pairing mode after successful connection

If changing pairing mode reports a USB communication error, the plugin keeps
the reconnect instruction visible for that adapter even if its status can
still be read. Unplug and reconnect the Xbox adapter itself, then try pairing
again. The plugin does not automatically toggle pairing as a health check:
pairing changes the adapter's radio state, and reading status alone does not
prove that the adapter is working.

If the adapter is unavailable, **Refresh adapter** retries the xone driver on a
single recognized, unbound Xbox adapter interface. After a USB communication error,
it can also disconnect and reconnect xone on the same adapter; this can disconnect
its Xbox controllers. It does not reset or power-cycle the adapter, dock, or
other USB devices, and does not unbind another driver. This is not a physical
power cycle and may not fix a USB protocol error. If Linux cannot identify the
adapter (for example, because USB enumeration failed), refresh cannot reach it.
Unplug and reconnect the Xbox adapter itself, leaving the dock and other USB
devices connected. Try another port if needed. A lit adapter does not prove that
the xone driver is communicating with it. If the problem persists, inspect the
current boot's kernel messages in Desktop Mode:

```bash
journalctl -k -b --no-pager | grep -Ei 'xone|firmware|usb|xhci|hub|hid-steam'
```

Review the output before sharing it. USB errors can have several causes, including
shared dock or hub problems; a driver reinstall or reboot is not guaranteed to fix
them, and other devices may still be affected by such problems.

### Connected Controllers

The wireless controller list refreshes while the plugin is open. Controller numbers reflect the current list order and can change after reconnecting; they are not permanent identities. The underlying `gip` names are temporary driver identifiers, not model or pairing numbers. **Detect** plays a short rumble; it requires force feedback to be enabled in the xone driver. Battery level and firmware are shown as `Unknown` when the driver does not report them. Battery levels are coarse categories, not percentages.

The driver does not expose a reliable mapping from each gamepad to the dongle's power-off slots, so individual power-off is not offered. Firmware is displayed without an update warning because the driver does not provide authoritative model-specific latest versions.

## After SteamOS Updates

When SteamOS updates, Decky and DKMS-built kernel modules can be removed or stop
matching the running kernel. The maintainable recovery path is:

1. Keep `xone-steam-deck-repair.desktop` on the Deck's Desktop. Download it once
   from the latest plugin release and mark it as executable/trusted in Desktop
   Mode.
2. After an OS update, double-click the launcher. It:
   - leaves a working Decky Loader untouched;
   - restores Decky with the official installer when its service is missing;
   - installs the latest plugin ZIP;
   - repairs DKMS, kernel headers and both drivers using the same idempotent
     installer as the in-game panel;
   - restarts Decky Loader.
3. Reboot if the installer reports that the kernel or headers changed.

The Desktop launcher downloads the repair script from the latest release each
time, so the launcher itself normally does not need updating. The script is
idempotent: it can be rerun safely if a package install or download was
interrupted. It intentionally remains a manual action because it needs sudo and
internet access and may replace kernel modules.

Do not run the repair at boot. If Decky still starts normally after an update,
the plugin's **Install / Reinstall** button is the shorter in-game recovery path
and does not need the Desktop launcher.

## Requirements

- [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) installed
- Xbox One or Series controller (wired) or Xbox Wireless Adaptor for Windows (wireless)

## Credits

- [xone](https://github.com/dlundqvist/xone) - Modern Linux kernel driver for Xbox One and Xbox Series X|S accessories
- [xpad-noone](https://github.com/forkymcforkface/xpad-noone) - xpad replacement for legacy Xbox/Xbox 360 peripherals
- [Original install script](https://github.com/SavageCore/xone-steam-deck-installer) - My script this plugin is based on
- [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) - The plugin framework

## License

BSD-3-Clause License - See [LICENSE](LICENSE) for details.
