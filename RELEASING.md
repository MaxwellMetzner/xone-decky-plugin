# Publish the Steam Deck preview

Use [MaxwellMetzner/xone-decky-plugin](https://github.com/MaxwellMetzner/xone-decky-plugin/tree/steam-deck-reliability) as the release host. Leave both forks' default branches alone. The [driver fork](https://github.com/MaxwellMetzner/xone/tree/530281fff8687cd42bf3e15ba948e2c81c33e256) supplies a pinned source revision. It needs no separate tag, binary release or upstream PR.

## Create one prerelease

1. Use a complete, verified RC2 output folder. If you already have it, skip the build below. In that folder run `sha256sum -c SHA256SUMS`. Each of four entries must pass. Check that both `commit` fields in `manifest.json` match the plugin commit you plan to tag and both `dirty` flags are false. Compare against `git rev-parse HEAD` in the clean publication checkout.
2. Open [New release in the plugin fork](https://github.com/MaxwellMetzner/xone-decky-plugin/releases/new). Create tag `steam-deck-0.4.0-rc.2` targeting **steam-deck-reliability**. If the branch has moved, stop and build from its new tip under a new version or select the exact original commit. Never tag the default branch by accident.
3. Use the title **Xone Driver Manager 0.4.0-rc.2 for Steam Deck**. Copy the Markdown from [RELEASE_NOTES.md](RELEASE_NOTES.md). Its install link resolves once the release tag exists.
4. Upload exactly five assets from the same build. Include both plugin ZIPs, `xone-530281fff8687cd42bf3e15ba948e2c81c33e256.tar.gz`, `manifest.json` and `SHA256SUMS`. Exclude local journals, captures, settings, firmware, keys and compiled modules. GitHub's automatic source archives contain plugin source only.
5. Mark **Set as a pre-release**, leave latest release off and save a draft. Review the target, filenames, warnings and install steps. Publish only for opt-in testing. After publication, download all five assets in a new directory and recheck the sums. See [GitHub's release guide](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository).

Keep the experimental package out of a stable release until a clean install, independent recovery, controller input, repeated long sleep/wake cycles and coexistence with other dock devices have been tested on the target kernel. Use a new tag for any changed bytes. Do not replace a published ZIP silently.

## Build on Linux

Use a clean x86-64 Linux checkout, Git, Node 24, pnpm 11, Python 3.10+, Black 25.1.0, ShellCheck, curl and running Docker. Build on a development computer. The commands below only build and validate local output.

```bash
git clone --branch steam-deck-reliability --single-branch https://github.com/MaxwellMetzner/xone-decky-plugin.git
cd xone-decky-plugin
export PATH="$HOME/.local/bin:$PATH"
pnpm install --frozen-lockfile
pnpm test
pnpm exec tsc --noEmit
pnpm run lint
pnpm run build
pnpm run setup:decky
docker pull ghcr.io/steamdeckhomebrew/builder:latest
python3 scripts/release.py out/0.4.0-rc.2
(cd out/0.4.0-rc.2 && sha256sum -c SHA256SUMS)
```

Use a fresh output path. The packager rejects a dirty checkout, an unrecognized CLI or builder image and any source hash mismatch. If the latest builder changes, use the reviewed image digest from [package-dev.py](scripts/package-dev.py) in an isolated Docker environment. Do not relax the checks. The release command builds both profiles independently and validates their ZIP contents and pinned driver archives. It never loads a module, contacts a Deck or publishes to GitHub.

For future revisions, test and publish the driver branch first. Update the experimental commit, source archive digest and version-specific build input digest together in [the helper](defaults/scripts/xone_maintenance.py). Review the actual source before changing a pin. Recheck adapter module identity, update the two plugin version files, changelog and instructions, and run both test suites. Keep driver test code outside DKMS. Do not use a generic Decky build for a release as it lacks the release manifest.
