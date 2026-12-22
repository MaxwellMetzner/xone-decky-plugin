"""Package a committed revision in isolation; keep the manifest beside its ZIP."""

import argparse
import hashlib
import json
import runpy
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZipFile


IMAGE = "ghcr.io/steamdeckhomebrew/builder"
IMAGE_DIGEST = "sha256:e2616e391f3ae9a46c4cf906b1091220c2506e7fb1301e16a2a72409efbce7c5"
CLI_SHA = "f30c23f822e7d0570f48b2e7d7cab22206473f27b6bb1c821b85df8903dd32aa"


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(source, commit, experimental):
    package = source / "package.json"
    plugin = source / "plugin.json"
    helper = source / "defaults/scripts/xone_maintenance.py"
    meta = json.loads(package.read_text())
    info = json.loads(plugin.read_text())
    if (
        meta["version"] != info["version"]
        or meta.get("xoneUpdateChannel") != "development"
    ):
        raise ValueError("Unexpected version or updater policy")
    original = "EXPERIMENTAL_XONE = False"
    text = helper.read_text()
    if text.count(original) != 1:
        raise ValueError("Expected one stock driver selector")
    if experimental:
        if "-" not in meta["version"]:
            raise ValueError("Use a prerelease version for experimental drivers")
        helper.write_text(text.replace(original, "EXPERIMENTAL_XONE = True"))
        meta["version"] += ".xone.1"
        info["version"] = meta["version"]
        plugin.write_text(json.dumps(info, indent=4) + "\n")
    cfg = runpy.run_path(str(helper))
    if (
        cfg["EXPERIMENTAL_XONE"] != experimental
        or (cfg["PINS"]["xone"] == cfg["FORK"]) != experimental
    ):
        raise ValueError("Driver selection mismatch")
    meta["xoneBuildCommit"] = commit
    meta["xoneDriverCommit"] = cfg["PINS"]["xone"][1]
    meta["xoneDriverProfile"] = "experimental" if experimental else "upstream"
    package.write_text(json.dumps(meta, indent=2) + "\n")
    return meta


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="new output directory")
    parser.add_argument("--experimental-xone", action="store_true")
    args = parser.parse_args()
    dest = args.destination.resolve()
    if dest.exists():
        parser.error("use a new directory for each build")
    cli = shutil.which("decky")
    if not cli or sha(Path(cli)) != CLI_SHA:
        parser.error("run bash scripts/setup-decky.sh and check PATH")
    image = output(
        "docker",
        "image",
        "inspect",
        IMAGE + ":latest",
        "--format",
        "{{json .RepoDigests}}",
    )
    if IMAGE + "@" + IMAGE_DIGEST not in json.loads(image):
        parser.error("installed builder:latest differs from the reviewed image digest")
    commit = output("git", "rev-parse", "HEAD")
    dirty = bool(output("git", "status", "--porcelain"))
    if dirty:
        parser.error("commit the intended files before building a deployment artifact")
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        source = work / "source"
        subprocess.run(
            ["git", "clone", "--quiet", "--local", "--no-hardlinks", ".", source],
            check=True,
        )
        subprocess.run(
            ["git", "-C", source, "checkout", "--quiet", "--detach", commit], check=True
        )
        meta = prepare(source, commit, args.experimental_xone)
        subprocess.run(
            [
                cli,
                "plugin",
                "build",
                str(source),
                "-o",
                str(work / "out"),
                "-t",
                str(work / "stage"),
            ],
            check=True,
            timeout=300,
        )
        archive = work / "out" / "Xone Driver Manager.zip"
        if list(archive.parent.iterdir()) != [archive]:
            raise ValueError("unexpected package output")
        with ZipFile(archive) as zipped:
            if "Xone Driver Manager/scripts/xone_reset.py" in zipped.namelist():
                raise ValueError("withdrawn USB reset helper in package")
            embedded = json.loads(zipped.read("Xone Driver Manager/package.json"))
            if zipped.testzip() or embedded != meta:
                raise ValueError("package integrity or build metadata mismatch")
            for name in ("main.py", "plugin.json"):
                if (
                    zipped.read("Xone Driver Manager/" + name)
                    != (source / name).read_bytes()
                ):
                    raise ValueError(f"packaged {name} differs from source")
            for helper in (
                "xone_diagnostics.py",
                "xone_runtime.py",
                "xone_maintenance.py",
                "install.sh",
                "uninstall.sh",
            ):
                if (
                    zipped.read("Xone Driver Manager/scripts/" + helper)
                    != (source / "defaults/scripts" / helper).read_bytes()
                ):
                    raise ValueError(f"packaged {helper} differs from source")
        manifest = dict(
            version=meta["version"],
            xone_profile=meta["xoneDriverProfile"],
            xone_commit=meta["xoneDriverCommit"],
            commit=commit,
            dirty=dirty,
            sha256=sha(archive),
            built_at=datetime.now(timezone.utc).isoformat(),
            builder=IMAGE_DIGEST,
            decky_cli_sha256=CLI_SHA,
            artifact=archive.name,
        )
        dest.mkdir(mode=0o700, parents=True)
        shutil.copy2(archive, dest / archive.name)
        (dest / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        print(json.dumps(manifest))


if __name__ == "__main__":
    main()
