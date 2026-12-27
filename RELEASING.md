# Publish the Steam Deck preview

Use [MaxwellMetzner/xone-decky-plugin](https://github.com/MaxwellMetzner/xone-decky-plugin)
as the release host. Driver installation always uses the reviewed upstream
xone release pinned in the maintenance helper; the custom driver fork is not
packaged.

## Create one prerelease

1. Use a complete, verified output folder. If you already have it, skip the build below. In that folder run `sha256sum -c SHA256SUMS`. Every entry must pass. Check the commit field in `manifest.json` matches the plugin commit you plan to tag and the `dirty` flag is false. Compare against `git rev-parse HEAD` in the clean publication checkout.
2. Open [New release in the plugin fork](https://github.com/MaxwellMetzner/xone-decky-plugin/releases/new). Create the version tag targeting **main**. If the branch has moved, stop and build from its new tip under a new version or select the exact original commit.
3. Use the title **Xone Driver Manager 0.4.0-rc.2 for Steam Deck**. Copy the Markdown from [RELEASE_NOTES.md](RELEASE_NOTES.md). Its install link resolves once the release tag exists.
4. Upload the plugin ZIP, pinned xone source tarball, `manifest.json`, `SHA256SUMS`, `xone-steam-deck-repair.desktop` and `xone-steam-deck-repair.sh` from the same build. Exclude local journals, captures, settings, firmware, keys and compiled modules. GitHub's automatic source archives contain plugin source only.
5. Mark **Set as a pre-release**, leave latest release off and save a draft. Review the target, filenames, warnings and install steps. Publish only for opt-in testing. After publication, download every asset in a new directory and recheck all applicable checksum entries. See [GitHub's release guide](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository).

Release only after clean install, update, rollback, controller input and repeated
sleep/wake checks on the target kernel. Use a new tag for any changed bytes. Do
not replace a published ZIP silently.

## Build on Linux

Use a clean x86-64 Linux checkout, Git, Node 24, pnpm 11, Python 3.10+, Black 25.1.0, ShellCheck, curl and running Docker. Build on a development computer. The commands below only build and validate local output.

```bash
git clone --single-branch https://github.com/MaxwellMetzner/xone-decky-plugin.git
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

Use a fresh output path. The packager rejects a dirty checkout, an unrecognized CLI or builder image and any source hash mismatch. If the latest builder changes, use the reviewed image digest from [package-dev.py](scripts/package-dev.py) in an isolated Docker environment. Do not relax the checks. The release command builds the upstream profile and validates its ZIP contents and pinned driver archive. It never loads a module, contacts a Deck or publishes to GitHub.

For future revisions, test the selected upstream release first. Update the commit,
release version, source archive digest and build-input digest together in
[the helper](defaults/scripts/xone_maintenance.py). Review the source before
changing a pin. Recheck adapter module identity, update the version files,
changelog and instructions, and run both test suites. Keep driver test code
outside DKMS. Do not use a generic Decky build for a release as it lacks the
release manifest.
