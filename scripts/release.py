"""Build two plugin profiles and verify the exact public DKMS inputs. No upload."""

import argparse
import hashlib
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(dest):
    if dest.exists():
        raise ValueError("Use a new output directory")
    rev = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()
    version = json.loads((ROOT / "package.json").read_text())["version"]
    validator = runpy.run_path(str(ROOT / "scripts/deck-transaction.py"))
    records = []
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        assets = work / "assets"
        assets.mkdir()
        for profile in ("upstream", "experimental"):
            output = work / profile
            cmd = [sys.executable, "scripts/package-dev.py", output]
            if profile == "experimental":
                cmd.append("--experimental-xone")
            subprocess.run(cmd, cwd=ROOT, check=True)
            manifest = json.loads((output / "manifest.json").read_text())
            archive = output / manifest["artifact"]
            if manifest["commit"] != rev or manifest["xone_profile"] != profile:
                raise ValueError("Unexpected plugin revision or profile")
            tree = work / ("unpacked-" + profile)
            manifest["tree_sha256"] = validator["unpack"](
                archive.read_bytes(), manifest["sha256"], tree
            )
            if not (tree / "scripts/xone_maintenance.py").is_file():
                raise ValueError("Incomplete plugin")
            helper = runpy.run_path(str(tree / "scripts/xone_maintenance.py"))
            owner, commit, expected = helper["PINS"]["xone"]
            if commit != manifest["xone_commit"] or (owner == "MaxwellMetzner") != (
                profile == "experimental"
            ):
                raise ValueError("Wrong packaged driver")
            for name, (account, pin, sha) in helper["PINS"].items():
                src = work / f"{name}-{pin}.tar.gz"
                if not src.exists():
                    helper["download"](
                        f"https://codeload.github.com/{account}/{name}/tar.gz/{pin}",
                        src,
                    )
                helper["extract_source"](name, src, work / f"{profile}-{name}")
            if profile == "experimental":
                shutil.copyfile(
                    work / f"xone-{commit}.tar.gz", assets / f"xone-{commit}.tar.gz"
                )
            manifest["xone_archive_sha256"] = expected
            manifest["xone_dkms"] = helper["VERSIONS"]["xone"]
            manifest["artifact"] = f"xone-decky-{version}-{profile}.zip"
            shutil.copyfile(archive, assets / manifest["artifact"])
            records.append(manifest)
        repair_assets = (
            (
                ROOT / "assets" / "xone-steam-deck-repair.desktop",
                assets / "xone-steam-deck-repair.desktop",
            ),
            (
                ROOT / "scripts" / "steam-deck-repair.sh",
                assets / "xone-steam-deck-repair.sh",
            ),
        )
        for source, destination in repair_assets:
            shutil.copyfile(source, destination)
        (assets / "manifest.json").write_text(json.dumps(records, indent=2) + "\n")
        sums = "".join(f"{digest(p)}  {p.name}\n" for p in sorted(assets.iterdir()))
        (assets / "SHA256SUMS").write_text(sums)
        shutil.copytree(assets, dest)
        print(sums)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    build(parser.parse_args().output.resolve())
