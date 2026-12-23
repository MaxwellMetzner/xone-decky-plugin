# Xone Driver Manager for Steam Deck

**What changed?** This fork of [SavageCore's Decky plugin](https://github.com/SavageCore/xone-decky-plugin) adds a compact adapter and battery view, connection diagnostics, read-only driver checks and an optional [experimental driver](https://github.com/MaxwellMetzner/xone/tree/steam-deck-reliability).

**Why a fork?** I used AI to generate code and chose to maintain and test these changes here instead of submitting an upstream pull request.

**RC2 is a preview.** If your Xbox adapter already works, keep its driver. Installing a plugin ZIP changes the panel. Driver installation is a separate, privileged action.

## Pick one ZIP

| File in the [fork's releases](https://github.com/MaxwellMetzner/xone-decky-plugin/releases) | Driver used for a new installation |
| --- | --- |
| `xone-decky-0.4.0-rc.2-upstream.zip` | [dlundqvist/xone](https://github.com/dlundqvist/xone/tree/80d3cfa58ecef6324110281f17b01abd40393601) at `80d3cfa58ece`. Recommended for the panel trial with existing drivers. |
| `xone-decky-0.4.0-rc.2-experimental.zip` | [MaxwellMetzner/xone](https://github.com/MaxwellMetzner/xone/tree/530281fff8687cd42bf3e15ba948e2c81c33e256) at `530281fff868`. For a clean, recoverable test system only. |

Both files use the same plugin name and replace each other. Neither bundles a kernel module. Both use the same pinned [xpad-noone](https://github.com/forkymcforkface/xpad-noone). Source and firmware downloads require internet. Updates are manual. Before a release is posted, see [the build guide](https://github.com/MaxwellMetzner/xone-decky-plugin/blob/steam-deck-reliability/RELEASING.md).

## Install the panel

1. Keep a known-good plugin ZIP and a backup of its settings. Make sure you can use the Deck's built-in controls. This plugin runs as root. Review the [Decky safety guide](https://github.com/SteamDeckHomebrew/wiki/blob/main/user-guide/plugin-safety.md).
2. Download the chosen plugin ZIP and `SHA256SUMS` from the same release. In Desktop Mode, run `sha256sum -c --ignore-missing SHA256SUMS` in their folder. Confirm the chosen ZIP specifically says `OK`. Keep the ZIP intact. GitHub's automatic source archives cannot be installed in Decky.
3. In Gaming Mode open Decky settings, enable Developer Mode under General and use the Developer option to install a plugin from a ZIP file. Choose the verified file. Reopen **Xone Driver Manager**.
4. With existing drivers, select **Advanced > Drivers > Verify drivers**. Test buttons in Steam and check the controller row and battery. Stop here if your driver works. A different ZIP never switches an existing driver automatically.

The panel counts only controllers connected through the Xbox Wireless adapter. Bluetooth controllers are excluded. Open **Advanced** to identify a numbered controller or inspect connection diagnostics.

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

The published `upstream` panel is the recommended recovery profile when the
currently installed driver is upstream. Do not use the experimental ZIP to
migrate a working installation.

## Install the experimental driver on a clean test system

**Live install and rollback are unverified.** Use a spare x86-64 SteamOS installation with no existing xone or xpad-noone, a tested restorable system backup and independent local controls. Keep a route to recovery that works without the dock or Wi-Fi. Leave a working Deck on its current driver.

1. Start with the experimental ZIP above. Have matching running-kernel headers, DKMS, GCC, make, curl and bsdtar installed. The helper leaves missing OS packages for separate review. If a prerequisite or conflict blocks installation, stop. Do not disable safeguards or force-unload drivers.
2. Outside a game, open **Advanced > Drivers > Driver options**. Look for **Experimental xone installer** and **Install drivers**. If the label is missing or you see **Repair drivers**, stop. Repair cannot migrate a stock installation.
3. Read the confirmation. Installation may temporarily disable filesystem protection, fetch pinned driver source and Microsoft firmware, build and load modules through DKMS and blacklist xpad and mt76x2u. This can affect older controllers and USB Wi-Fi. Confirm only if prepared for those changes. Wait for completion.
4. Run **Verify drivers**. Expect `Installed xone: experimental (530281fff868)`. Check `dkms status` for the running kernel and `cat /sys/module/xone_dongle/version` for `530281fff868` on the loaded module. Confirm actual controller input through Xbox Wireless, then check sleep and wake. Record unexpected behavior before trying recovery.

If maintenance stops or returns an unexpected version, keep the error and diagnostics. Avoid repeated retries. Restore the known-good system backup if necessary. Reinstalling the previous plugin ZIP only restores the panel. It cannot undo kernel, firmware or configuration changes.

## Evidence and limitations

A previous panel build with the stock driver passed input, gameplay and a short sleep/wake test. Some longer sleeps left the radio unavailable despite a bound USB interface. Check the controller's connection type first. If the adapter remains unavailable, leave the game and reconnect only the Xbox adapter. Software USB reset was withdrawn after a shared dock disconnected.

The experimental driver changes USB request handling, startup, teardown and resume cleanup. Desktop tests and a kernel build do not establish a wake fix or latency improvement. Neither RC2 ZIP has been tested on hardware.

The plugin retains the [BSD 3-Clause license](https://github.com/MaxwellMetzner/xone-decky-plugin/blob/steam-deck-reliability/LICENSE). The [driver fork](https://github.com/MaxwellMetzner/xone/tree/steam-deck-reliability) retains its own GPL license and upstream history from dlundqvist and medusalix. This work is independent of those maintainers, Valve and Decky. Keep feedback about this build in the forks.
