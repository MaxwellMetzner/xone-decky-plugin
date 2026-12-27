# Xone Driver Manager preview

Independent AI-assisted Decky preview for managing the upstream xone and
xpad-noone drivers on Steam Deck.

## Highlights

- Pins upstream xone v0.6.1, including the first-generation Xbox Wireless
  Adapter reconnect fix for `045e:02e6`.
- Supports driver installation, verification, reinstallation, update and
  rollback.
- Recognizes the reviewed legacy upstream DKMS installation instead of
  reporting valid generated version substitutions as an unknown driver.
- Repairs known `0666` firmware/source permissions created by older installers.
- Shows wireless controllers, battery and firmware information.
- Passively warns when a connected controller never produces input.
- Supports short rumble from the compact controller row and bulk message dismissal.
- Keeps driver changes behind confirmation and records a rollback point.

The plugin does not bundle a kernel module or firmware. Installation downloads
and verifies the pinned source and firmware, and may temporarily disable the
SteamOS read-only filesystem.

Read [README.md](README.md) before installing. A plugin ZIP replaces the panel;
it does not by itself update or remove drivers.
