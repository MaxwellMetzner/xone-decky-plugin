# Xone Driver Manager for Steam Deck

**What changed?** This fork of [SavageCore's Decky plugin](https://github.com/SavageCore/xone-decky-plugin) adds a compact adapter and controller view, connection diagnostics, read-only driver checks and managed installation, update and rollback of the upstream xone driver.

**Why a fork?** I used AI to generate code and chose to maintain and test these changes here instead of submitting an upstream pull request.

**RC2 is a preview.** If your Xbox adapter already works, keep its driver. Installing a plugin ZIP changes the panel. Driver installation is a separate, privileged action.

## Driver source

The plugin manages the upstream
[dlundqvist/xone v0.6.1](https://github.com/dlundqvist/xone/releases/tag/v0.6.1)
release. The custom driver fork is no longer installed or packaged. The manager
records the previous reviewed upstream version during an update so it can be
rolled back if the new build is not usable.

The plugin does not bundle a kernel module. It uses the same pinned
[xpad-noone](https://github.com/forkymcforkface/xpad-noone), and source and
firmware downloads require internet. Before a release is posted, see the build
guide in [RELEASING.md](./RELEASING.md).

## Install the panel

1. Keep a known-good plugin ZIP and a backup of its settings. Make sure you can use the Deck's built-in controls. This plugin runs as root. Review the [Decky safety guide](https://github.com/SteamDeckHomebrew/wiki/blob/main/user-guide/plugin-safety.md).
2. Download the chosen plugin ZIP and `SHA256SUMS` from the same release. In Desktop Mode, run `sha256sum -c --ignore-missing SHA256SUMS` in their folder. Confirm the chosen ZIP specifically says `OK`. Keep the ZIP intact. GitHub's automatic source archives cannot be installed in Decky.
3. In Gaming Mode open Decky settings, enable Developer Mode under General and use the Developer option to install a plugin from a ZIP file. Choose the verified file. Reopen **Xone Driver Manager**.
4. With existing drivers, select **Advanced > Drivers > Verify drivers**. Test buttons in Steam and check the controller row and battery. Stop here if your driver works. A different ZIP never switches an existing driver automatically.

The panel counts only controllers connected through the Xbox Wireless adapter.
Bluetooth controllers are excluded. Controller rows passively watch for real
button and stick input and show a warning icon on a silent controller.
Controllers are numbered by their current connection so identical models are
easy to tell apart. The number can change after reconnecting.
Select a controller row, or press Y while it is highlighted, to rumble it.
Controllers turn rumble off themselves at low battery, so the row is not
selectable then. To turn a controller off, hold its Xbox button.
The panel has no disconnect button: with xone 0.6.1, a power-off sent by the
host can leave the adapter holding the controller's slot, so it shows a solid
light but sends no input when turned back on. If a slot stays stuck, the panel
reports it and offers **Reset adapter**, which restarts the adapter driver and
turns every wireless controller off.

The Microsoft Xbox Wireless Adapter managed by xone is for Xbox One-family and
Xbox Series X|S wireless controllers. Xbox 360 wireless controllers use the
separate Xbox 360 receiver/protocol and are not supported by this dongle path.

## Repair after a SteamOS update

SteamOS updates can remove or invalidate Decky Loader, DKMS and kernel modules.
Download `xone-steam-deck-repair.desktop` from the latest release and keep it on
the Deck's Desktop. It downloads the current repair script from `main` each time,
so the Desktop file does not need to be replaced for every script update. After
an update:

1. Double-click **Repair Xone after SteamOS Update** in Desktop Mode.
2. The launcher restores Decky Loader if its service is missing, then runs the
   installed plugin's verified driver maintenance helper for the running
   kernel.
3. Reboot and rerun the launcher only if the helper reports that a kernel or
   headers change requires it.

The launcher intentionally remains a manual action because repair requires sudo,
network access and privileged kernel changes. Do not run it automatically at
boot. If Decky is already healthy, opening **Advanced > Drivers** and choosing
the existing repair or verification action is sufficient for driver-only
maintenance.

## Manage drivers

Open **Advanced > Drivers > Driver options**. The manager distinguishes
installation, reinstallation, updating to the pinned release and uninstalling.
Updating a reviewed legacy installation records a rollback point. After an
update, **Roll back to previous xone** restores that version from its retained
source tree.

Maintenance may temporarily disable filesystem protection, rebuild DKMS
modules, download Microsoft dongle firmware and disconnect controllers. The
helper refuses unknown source, ambiguous DKMS state and conflicting drivers.
If maintenance reports interrupted work, use the diagnostic export and inspect
the system before retrying.

## Evidence and limitations

A sysfs controller entry and an input event node are not proof that controls
are reaching Linux. Use the panel's input check and then test in Steam. A recent
upstream xone release includes a reconnect fix for the first-generation
`045e:02e6` Xbox Wireless Adapter, which is why the managed pin is v0.6.1.

The plugin retains its BSD 3-Clause license. xone is installed directly from
the upstream project and retains its GPL license and upstream history. This
work is independent of the upstream maintainers, Valve and Decky.
