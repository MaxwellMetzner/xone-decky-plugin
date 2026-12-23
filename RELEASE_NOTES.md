## Xone Driver Manager 0.4.0-rc.2 for Steam Deck

Independent, AI-assisted preview. This fork adds a compact controller and battery view, diagnostics and read-only driver verification. It does not issue USB resets.

**Choose one plugin ZIP.** Both install as Xone Driver Manager. The ZIP installs the panel. Installing drivers takes a separate confirmation.

- **Working Deck** - Choose `xone-decky-0.4.0-rc.2-upstream.zip` and keep your driver.
- **Clean test system only** - Choose `xone-decky-0.4.0-rc.2-experimental.zip` for the [modified driver](https://github.com/MaxwellMetzner/xone/tree/530281fff8687cd42bf3e15ba948e2c81c33e256). The attached xone tarball is its source. No kernel binaries or firmware are distributed.

Verify your ZIP against `SHA256SUMS`. In Decky settings enable Developer Mode and install the intact ZIP from the Developer menu. Open **Advanced > Drivers > Verify drivers** on existing installations.

The release also includes `xone-steam-deck-repair.desktop` for repeated SteamOS
update recovery. It downloads the current repair helper from this repository's
`main` branch and runs it manually with sudo.

[Read the prerequisites and recovery instructions before installing drivers.](https://github.com/MaxwellMetzner/xone-decky-plugin/blob/steam-deck-0.4.0-rc.2/README.md#install-the-experimental-driver-on-a-clean-test-system) On a clean, backed-up test system, check for **Experimental xone installer** under **Advanced > Drivers > Driver options**, then choose **Install drivers**. Verify `experimental (530281fff868)`. Repair cannot convert a working stock installation. Driver changes can affect other USB devices. Restoring a plugin ZIP cannot restore drivers.

Both RC2 packages and the modified driver's installation and rollback still need hardware validation. Earlier gameplay checks used stock xone. Long sleep can leave the adapter offline. No latency improvement is claimed. Please keep reports about this preview with the forks.
