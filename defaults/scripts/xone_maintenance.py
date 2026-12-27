"""SteamOS driver maintenance. Called only by the explicit maintenance actions."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid

# Keep the archive digest separate from the normalized DKMS build input digest.
# Changing either pin requires a new upstream review and desktop build.
# Only the isolated release builder changes this literal. Never take a
# repository, revision or driver choice from the UI or a settings file.
PINS = {
    "xone": (
        "dlundqvist",
        "31c30eb3cb2694a20d17bdf146d5e72aac94a721",
        "cb676ecd71f0e1e8dee124818e93bdd906ce34ee47c7b6ec6e0a25cd769aea13",
    ),
    "xpad-noone": (
        "forkymcforkface",
        "bc5faaaa72e01129fd10cbb42e8a996d46d2fa8a",
        "e6ec1ace74fa278a3a77cc1bfa80c673d048a209cdb692d90e75c902caffdcf3",
    ),
}
VERSIONS = {"xone": "0.6.1", "xpad-noone": "1.0"}
BUILD_HASHES = {
    (
        "xone",
        "0.6.1",
    ): "e019e1cdaaa7382b5aa30c488190d1232d19efbcd99ffb2ecaabebc4a63fb17a",
    (
        "xone",
        "unknown",
    ): "e9cebe7dd9eead00cda80911b8f1fd172a9c1770f5b10ae22e8fdf355ad15c11",
    (
        "xpad-noone",
        "1.0",
    ): "f77de229fc23c12a9c85e4366c6b03030779d6a8fb472ca0e5a52dc7f971422e",
}
LEGACY_UPSTREAM_XONE = {
    "0.5.8-92-ge3785d7": "e3785d761005f8287d560bc6725234c12825022f",
    "80d3cfa58ece": "80d3cfa58ecef6324110281f17b01abd40393601",
}
CAB_HASHES = {
    "02e6": "d89a72e8dc10b7c4f16d5c887fe7f54c34c22005ac1f360704d5d9462258ef32",
    "02fe": "65736a84ff4036645b8f8ec602bed91ab6353019c9cb3233decab9feec0f6f04",
    "02f9": "90dd91fb67460d387407fd8109c0e7d0f18f4b659be0f62db858a1849ead2ee0",
    "091e": "5a8fbad9521e58cc697a8734720ca497673098022d61d91a88be433002ccd8f2",
}
FIRMWARE = {
    "02e6": (
        "00U",
        "d",
        "03",
        "2ea9591b-f751-442c-80ce-8f4692cdc67b_6b555a3a288153cf04aec6e03cba360afe2fce34",
        "080ce4091e53a4ef3e5fe29939f51fd91f46d6a88be6d67eb6e99a5723b3a223",
    ),
    "02fe": (
        "00U",
        "c",
        "07",
        "1cd6a87c-623f-4407-a52d-c31be49e925c_e19f60808bdcbfbd3c3df6be3e71ffc52e43261e",
        "48084d9fa53b9bb04358f3bb127b7495dc8f7bb0b3ca1437bd24ef2b6eabdf66",
    ),
    "02f9": (
        "CL",
        "c",
        "06",
        "1dbd7cb4-53bc-4857-a5b0-5955c8acaf71_9081931e7d664429a93ffda0db41b7545b7ac257",
        "0023a7bae02974834500c665a281e25b1ba52c9226c84989f9084fa5ce591d9b",
    ),
    "091e": (
        "BR",
        "d",
        "08",
        "aeff215c-3bc4-4d36-a3ea-e14bfa8fa9d2_e58550c4f74a27e51e5cb6868b10ff633fa77164",
        "e2710daf81e7b36d35985348f68a81d18bc537a2b0c508ffdfde6ac3eae1bad7",
    ),
}
CONFIG = {
    "etc/modules-load.d/xone-dongle.conf": b"xone-dongle\n",
    "etc/modules-load.d/xpad-noone.conf": b"xpad-noone\n",
    "etc/modprobe.d/xone-blacklist.conf": b"blacklist xpad\nblacklist mt76x2u\n",
}
MODULES = (
    "xone_gip_gamepad",
    "xone_gip_headset",
    "xone_gip_chatpad",
    "xone_gip_madcatz_strat",
    "xone_gip_madcatz_glam",
    "xone_gip_pdp_jaguar",
    "xone_wired",
    "xone_dongle",
    "xone_gip",
    "xpad_noone",
)
LIMIT = 16 * 1024 * 1024


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def command(*args):
    result = subprocess.run(args, stdout=subprocess.PIPE, text=True, umask=0o022)
    # holo-readonly uses shell predicate semantics for status on SteamOS.
    if (
        args == ("steamos-readonly", "status")
        and result.returncode == 1
        and result.stdout.strip() == "disabled"
    ):
        return "disabled"
    if result.returncode:
        print(result.stdout[-4096:], file=sys.stderr)
        result.check_returncode()
    return result.stdout.strip()


def download(url, path):
    command(
        "curl",
        "-q",
        "--proto",
        "=https",
        "--fail",
        "--silent",
        "--show-error",
        "--max-time",
        "60",
        "--max-filesize",
        str(LIMIT),
        "--output",
        str(path),
        url,
    )
    require(path.stat().st_size <= LIMIT, "Download too large")


def build_input(path):
    return path in ("Makefile", "Kbuild", "dkms.conf") or path.endswith((".c", ".h"))


def version_only_diff(diff, version):
    removed = []
    added = []
    paths = []
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            parts = line.split()
            if (
                len(parts) == 4
                and parts[2].startswith("a/")
                and parts[3].startswith("b/")
            ):
                paths.extend((parts[2][2:], parts[3][2:]))
            else:
                return False
            continue
        elif line.startswith(("index ", "--- ", "+++ ", "@@")):
            continue
        if line.startswith("-"):
            removed.append(line[1:])
        elif line.startswith("+"):
            added.append(line[1:])
        elif line:
            return False
    return (
        bool(removed)
        and bool(paths)
        and len(paths) == 2 * len(set(paths))
        and all(build_input(path) for path in paths)
        and len(removed) == len(added)
        and all(
            old != new and new == old.replace("#VERSION#", version)
            for old, new in zip(removed, added)
        )
    )


def extract_source(name, archive, target):
    _, rev, digest = PINS[name]
    require(
        archive.stat().st_size <= LIMIT and sha(archive.read_bytes()) == digest,
        f"{name} source archive digest mismatch",
    )
    target.mkdir(mode=0o755)
    total = 0
    with tarfile.open(archive, "r:gz") as stream:
        for entry in stream:
            if entry.isdir():
                continue
            prefix, _, rel = entry.name.partition("/")
            require(
                entry.isfile()
                and prefix == f"{name}-{rev}"
                and rel
                and not Path(rel).is_absolute()
                and ".." not in Path(rel).parts,
                "Unexpected source archive entry",
            )
            # Keep userspace test sources out of the production DKMS tree.
            if name == "xone" and rel.startswith("tests/"):
                continue
            if not build_input(rel):
                continue
            total += entry.size
            require(total <= LIMIT, "Oversized build inputs")
            path = target / rel
            path.parent.mkdir(parents=True, mode=0o755, exist_ok=True)
            path.parent.chmod(0o755)
            data = stream.extractfile(entry).read()
            with path.open("xb") as dest:
                dest.write(data.replace(b"#VERSION#", VERSIONS[name].encode()))
                os.fchmod(dest.fileno(), 0o644)
    verify_source(target, name, VERSIONS[name])


def trusted(path, directory=False):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    require(
        kind(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o022,
        f"Unsafe ownership or mode on {path}",
    )


def verify_source(path, name, version):
    trusted(path, True)
    hashes = {}
    for child in path.rglob("*"):
        rel = str(child.relative_to(path))
        if child.is_dir():
            trusted(child, True)
        else:
            trusted(child)
            require(
                child.name not in ("GNUmakefile", "makefile"), "Unexpected makefile"
            )
            if not build_input(rel):
                continue
            require(child.stat().st_size <= LIMIT, "Oversized driver input")
            hashes[rel] = sha(child.read_bytes())
    require(
        sha(json.dumps(hashes, sort_keys=True).encode())
        == BUILD_HASHES.get((name, version)),
        f"Unrecognized {name}/{version} build inputs. Existing sources preserved.",
    )


def source_mode_repairs(path):
    repairs = []
    for child in (path, *path.rglob("*")):
        expected = 0o755 if child.is_dir() else 0o644
        if child.stat().st_mode & 0o777 != expected:
            repairs.append((child, expected))
    return repairs


def normalize_source_modes(path):
    for child, expected in source_mode_repairs(path):
        child.chmod(expected)


def publish(path, data):
    """Publish a complete new file without ever replacing an existing entry."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fchmod(f.fileno(), 0o644)
            os.fsync(f.fileno())
            os.link(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(data, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read_state(path):
    if not os.path.lexists(path):
        return {}
    trusted(path)
    require(path.stat().st_size < 16384, "Oversized maintenance record")
    data = json.loads(path.read_bytes())
    require(isinstance(data, dict) and data, "Invalid maintenance record")
    return data


class Maintenance:
    def __init__(self, root=Path("/"), run=command, fetch=download):
        self.root = root
        self.run = run
        self.fetch = fetch
        self.kernel = os.uname().release
        self.modules = root / "usr/lib/modules" / self.kernel
        self.state = root / "var/lib/xone-decky-maintenance"
        self.journal = self.state / "operation.json"
        self.ownership = self.state / "config.json"
        self.rollback = self.state / "rollback.json"
        self.record = {}

    def phase(self, stage):
        self.record.update(stage=stage, updated=int(time.time()))
        save(self.journal, self.record)
        print(f"[{stage}] kernel {self.kernel}", flush=True)

    def headers_match(self):
        build = self.modules / "build"
        release = build / "include/config/kernel.release"
        return (
            (build / "Makefile").is_file()
            and (build / "Module.symvers").is_file()
            and release.is_file()
            and release.read_text().strip() == self.kernel
        )

    def package_plan(self):
        targets = []
        if not self.headers_match():
            base = self.modules / "pkgbase"
            package = base.read_text().strip()
            require(
                re.fullmatch(r"linux-[a-zA-Z0-9.+_-]+", package)
                and self.run("pacman", "-Qoq", "--", str(base)) == package,
                "Cannot identify the package owning the running kernel",
            )
            owner, version = self.run("pacman", "-Q", "--", package).split()
            require(owner == package, "Kernel package identity mismatch")
            targets.append(f"{package}-headers={version}")
        installed = set(self.run("pacman", "-Qq").splitlines())
        require(installed, "Cannot read installed packages")
        required = {"gcc", "dkms", "make"}
        targets.extend(sorted(required - installed))
        if targets:
            try:
                rows = self.run(
                    "pacman", "-Sp", "--print-format", "%n %v", "--", *targets
                )
            except subprocess.CalledProcessError as error:
                raise ValueError(
                    f"Package resolution failed for {', '.join(targets)}. Review SteamOS packages separately."
                ) from error
            resolved = {}
            for row in rows.splitlines():
                name, version = row.split()
                require(
                    not name.startswith("linux") or f"{name}={version}" in targets,
                    f"Refusing unplanned kernel package {name}",
                )
                resolved[name] = version
            for target in targets:
                name, _, version = target.partition("=")
                require(
                    name in resolved and (not version or resolved[name] == version),
                    f"Cannot resolve exact package {target}",
                )
        return targets

    def versions(self, name):
        rows = self.run("dkms", "status", "-m", name)
        found = {}
        for row in rows.splitlines():
            match = re.fullmatch(
                rf"{re.escape(name)}/([^, ]+), ([^, ]+), x86_64: (installed|built)", row
            )
            require(
                match,
                f"Unrecognized or partial DKMS status for {name}. Inspect before retrying.",
            )
            require(match[2] not in found, f"Ambiguous {name} registration")
            found[match[2]] = (match[1], match[3])
        require(len({v for v, _ in found.values()}) <= 1, f"Multiple {name} versions")
        for version, _status in found.values():
            require(
                (name, version) in BUILD_HASHES or self.legacy_upstream(name, version),
                f"Unrecognized or partial DKMS status for {name}. Inspect before retrying.",
            )
        return found

    def source(self, name, version):
        return self.root / "usr/src" / f"{name}-{version}"

    def legacy_upstream(self, name, version):
        if name != "xone":
            return False
        expected = LEGACY_UPSTREAM_XONE.get(version)
        if expected is None:
            return False
        src = self.source(name, version)
        if not src.is_dir() or not (src / ".git").is_dir():
            return False
        trusted(src, True)
        self.check_tools("git")
        try:
            origin = self.run(
                "git", "-C", str(src), "config", "--get", "remote.origin.url"
            )
            described = self.run("git", "-C", str(src), "describe", "--tags").lstrip(
                "v"
            )
            commit = self.run(
                "git",
                "-C",
                str(src),
                "rev-parse",
                "HEAD",
            )
            dirty = self.run("git", "-C", str(src), "status", "--porcelain")
        except subprocess.CalledProcessError:
            return False
        exact_source = (
            origin.removesuffix(".git") == "https://github.com/dlundqvist/xone"
            and described == version
            and commit == expected
        )
        if not exact_source:
            return False
        if not dirty:
            return True
        diff = self.run(
            "git",
            "-C",
            str(src),
            "diff",
            "--no-ext-diff",
            "--unified=0",
            "--",
        )
        return version_only_diff(diff, version)

    def check_registration(self, name, version):
        src = self.source(name, version)
        if (name, version) in BUILD_HASHES:
            verify_source(src, name, version)
        else:
            require(
                self.legacy_upstream(name, version),
                f"Unrecognized {name}/{version} registration. Existing sources preserved.",
            )
        link = self.root / "var/lib/dkms" / name / version / "source"
        trusted(link.parent, True)
        require(
            link.is_symlink() and link.resolve(strict=True) == src.resolve(strict=True),
            f"Unexpected DKMS source for {name}",
        )

    def firmware(self, pid):
        return self.root / "usr/lib/firmware" / f"xone_dongle_{pid}.bin"

    def verify_firmware(self, pid, allow_unsafe_mode=False):
        path = self.firmware(pid)
        info = path.lstat()
        if (
            not allow_unsafe_mode
            and stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
        ):
            require(
                not info.st_mode & 0o022,
                f"Unsafe ownership or mode on {path.name}. Permissions "
                f"{stat.S_IMODE(info.st_mode):04o} allow writes by other users. "
                "Review the file permissions and checksum before repair.",
            )
        if allow_unsafe_mode:
            require(
                stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid(),
                f"Unsafe ownership on {path.name}.",
            )
        else:
            trusted(path)
        require(
            path.stat().st_size <= LIMIT
            and sha(path.read_bytes()) == FIRMWARE[pid][-1],
            f"Firmware digest mismatch for {pid}. Existing file preserved.",
        )

    def stage_firmware(self, pid, work):
        file_id, branch, month, cab, expected = FIRMWARE[pid]
        url = f"https://catalog.s.download.windowsupdate.com/{branch}/msdownload/update/driver/drvs/2017/{month}/{cab}.cab"
        bundle = work / f"{pid}.cab"
        self.fetch(url, bundle)
        require(
            bundle.stat().st_size <= LIMIT
            and sha(bundle.read_bytes()) == CAB_HASHES[pid],
            f"Firmware cabinet digest mismatch for {pid}",
        )
        target = work / f"{pid}.bin"
        with target.open("xb") as dest:
            subprocess.run(
                ["bsdtar", "-xOf", str(bundle), f"FW_ACC_{file_id}.bin"],
                stdout=dest,
                check=True,
                timeout=30,
            )
        require(
            target.stat().st_size <= LIMIT and sha(target.read_bytes()) == expected,
            f"Downloaded firmware digest mismatch for {pid}",
        )

    def config(self, remove=False, check=False):
        owned = read_state(self.ownership)
        for rel, data in CONFIG.items():
            path = self.root / rel
            trusted(path.parent, True)
            if os.path.lexists(path):
                trusted(path)
                st = path.stat()
                same = st.st_size == len(data) and path.read_bytes() == data
                if remove:
                    if (
                        rel in owned
                        and same
                        and owned[rel]
                        == [st.st_dev, st.st_ino, st.st_ctime_ns, sha(data)]
                    ):
                        if not check:
                            path.unlink()
                            require(
                                not os.path.lexists(path), f"Failed to remove {rel}"
                            )
                    else:
                        if not check:
                            print(f"Preserved existing or edited {rel}")
                else:
                    require(same, f"Configuration conflict. Preserved {rel}")
            elif not remove and not check:
                publish(path, data)
                st = path.stat()
                owned[rel] = [st.st_dev, st.st_ino, st.st_ctime_ns, sha(data)]
                save(self.ownership, owned)
        if remove and not check:
            self.ownership.unlink(missing_ok=True)

    def protection(self):
        status = self.run("steamos-readonly", "status")
        require(
            status in ("enabled", "disabled"),
            "Unknown SteamOS filesystem protection state",
        )
        return status

    def loaded(self, mod):
        return (self.root / "sys/module" / mod).exists()

    def module_files(self, mod):
        stem = "xpad-noone" if mod == "xpad_noone" else mod
        return list((self.modules / "updates/dkms").glob(stem + ".ko*"))

    def check_loaded(self, mod):
        version_path = self.root / "sys/module" / mod / "srcversion"
        disk = self.run("modinfo", "-k", self.kernel, "-F", "srcversion", mod)
        require(
            disk
            and version_path.is_file()
            and version_path.read_text().strip() == disk,
            f"Loaded {mod} differs from disk or has no source version",
        )

    def check_modules(self, name, installed, version=None):
        for mod in MODULES:
            if (name == "xpad-noone") != (mod == "xpad_noone"):
                continue
            files = self.module_files(mod)
            if not installed:
                require(
                    not self.loaded(mod) and not files,
                    f"Unexpected remaining module {mod}",
                )
                continue
            require(len(files) == 1, f"Expected one DKMS module file for {mod}")
            trusted(files[0])
            filename = Path(self.run("modinfo", "-k", self.kernel, "-n", mod))
            require(
                filename.is_absolute() and filename.samefile(files[0]),
                f"Unexpected module path for {mod}",
            )
            vermagic = self.run("modinfo", "-k", self.kernel, "-F", "vermagic", mod)
            require(
                vermagic.startswith(self.kernel + " "), f"Kernel mismatch for {mod}"
            )
            if name == "xone":
                require(
                    self.run("modinfo", "-k", self.kernel, "-F", "version", mod)
                    == version,
                    f"DKMS and module versions differ for {mod}",
                )
            if self.loaded(mod):
                self.check_loaded(mod)

    def registrations(self, remove):
        versions = {}
        ready = []
        for name in PINS:
            dkms_dir = self.root / "var/lib/dkms" / name
            if os.path.lexists(dkms_dir):
                trusted(dkms_dir, True)
            require(
                not any((self.root / "etc/dkms").glob(name + "*.conf")),
                f"Review DKMS overrides for {name}",
            )
            rows = self.versions(name)
            if remove:
                require(
                    set(rows) == {self.kernel},
                    f"Removal requires only the running kernel for {name}",
                )
            if rows:
                version = next(iter(rows.values()))[0]
                self.check_registration(name, version)
            else:
                version = VERSIONS[name]
                src = self.source(name, version)
                if os.path.lexists(src):
                    verify_source(src, name, version)
                require(
                    not os.path.lexists(dkms_dir) or not any(dkms_dir.iterdir()),
                    f"Unreported DKMS state for {name}",
                )
            versions[name] = version
            if self.kernel in rows:
                require(
                    rows[self.kernel][1] == "installed", f"Partial {name} installation"
                )
                ready.append(name)
            self.check_modules(name, name in ready, version)
        return versions, ready

    def check_tools(self, *tools):
        for tool in tools:
            require(shutil.which(tool), f"Missing maintenance tool {tool}")

    def inspect(self):
        """Read independent observations even if a previous action stopped midway."""
        trusted(self.root / "var/lib", True)
        if os.path.lexists(self.state):
            trusted(self.state, True)

        def observe(check):
            try:
                return check()
            except (ValueError, OSError, subprocess.SubprocessError) as error:
                return {"error": str(error)}

        def digest(path):
            if not os.path.lexists(path):
                return None
            trusted(path)
            require(path.stat().st_size <= LIMIT, "File too large")
            return sha(path.read_bytes())

        return dict(
            kernel=self.kernel,
            protection=observe(self.protection),
            operation=observe(lambda: read_state(self.journal)),
            ownership=observe(lambda: read_state(self.ownership)),
            registrations={name: observe(lambda: self.versions(name)) for name in PINS},
            modules={
                mod: dict(
                    loaded=self.loaded(mod),
                    files=[p.name for p in self.module_files(mod)],
                )
                for mod in MODULES
            },
            configuration={
                rel: observe(lambda: digest(self.root / rel)) for rel in CONFIG
            },
            firmware={
                pid: observe(lambda: digest(self.firmware(pid))) for pid in FIRMWARE
            },
            binding=observe(self.binding),
        )

    def verify(self):
        """Check the installation without staging, loading or repairing anything."""
        trusted(self.root / "var/lib", True)
        if os.path.lexists(self.state):
            trusted(self.state, True)
        previous = read_state(self.journal)
        require(
            not previous
            or (previous.get("schema") == 1 and previous.get("stage") == "complete"),
            "Inspect interrupted maintenance before continuing.",
        )
        trusted(self.root / "usr/src", True)
        trusted(self.root / "var/lib/dkms", True)
        versions, ready = self.registrations(False)
        require(len(ready) == len(PINS), "Drivers incomplete for the running kernel.")
        trusted(self.root / "usr/lib/firmware", True)
        for pid in FIRMWARE:
            self.verify_firmware(pid)
        self.config(check=True)
        require(
            all((self.root / rel).is_file() for rel in CONFIG),
            "Missing autoload or blacklist configuration.",
        )
        version = versions["xone"]
        return f"Driver files, firmware and configuration passed checks for this kernel. Installed xone: upstream ({version})."

    def preflight(self, remove, rollback=False):
        trusted(self.root / "var/lib", True)
        if os.path.lexists(self.state):
            trusted(self.state, True)
        previous = read_state(self.journal)
        require(
            not previous
            or (previous.get("schema") == 1 and previous.get("stage") == "complete"),
            f"Inspect incomplete maintenance at {self.journal} before retrying",
        )
        self.check_tools("steamos-readonly", "modinfo", "modprobe", "pacman")
        readonly = self.protection()
        require(
            self.modules.is_dir() and os.uname().machine == "x86_64",
            "Unsupported running kernel",
        )
        if remove:
            self.check_tools("rmmod")
        require(
            not (self.root / "var/lib/pacman/db.lck").exists(), "Package manager busy"
        )
        if not remove:
            # Never initialize keyrings or start package transactions as a side effect.
            targets = self.package_plan()
            require(
                not targets,
                f"Review required packages separately before installation: {', '.join(targets)}",
            )
            self.check_tools("gcc", "make")
            for conflict in ("xpad", "mt76x2u"):
                require(
                    not self.loaded(conflict),
                    f"{conflict} is active. Refusing to unload it.",
                )
            require(
                not os.path.lexists(self.root / "etc/modules-load.d/xpad.conf"),
                "Preserved conflicting xpad.conf",
            )
            trusted(self.root / "usr/lib/firmware", True)
        self.check_tools("dkms")
        trusted(self.root / "usr/src", True)
        if os.path.lexists(self.root / "var/lib/dkms"):
            trusted(self.root / "var/lib/dkms", True)
        versions, ready = self.registrations(remove)
        previous = {}
        source_modes = []
        if rollback:
            record = read_state(self.rollback)
            require(
                record.get("schema") == 1
                and record.get("xone") in LEGACY_UPSTREAM_XONE,
                "No reviewed driver rollback is available.",
            )
            require(
                versions.get("xone") == VERSIONS["xone"]
                and "xone" in ready
                and len(ready) == len(PINS),
                "The installed driver no longer matches the rollback point.",
            )
            previous["xone"] = versions["xone"]
            versions["xone"] = record["xone"]
            require(
                self.source("xone", versions["xone"]).is_dir(),
                "The previous xone source is unavailable.",
            )
            require(
                self.legacy_upstream("xone", versions["xone"]),
                "The previous xone source is not reviewed upstream.",
            )
        elif (
            versions["xone"] != VERSIONS["xone"]
            and "xone" in ready
            and len(ready) == len(PINS)
        ):
            previous["xone"] = versions["xone"]
            versions["xone"] = VERSIONS["xone"]
            self.check_registration("xone", previous["xone"])
        for name, version in versions.items():
            src = self.source(name, version)
            if (name, version) in BUILD_HASHES and src.is_dir():
                verify_source(src, name, version)
                source_modes.extend(str(child) for child, _ in source_mode_repairs(src))
        self.config(remove=remove, check=True)
        missing = []
        firmware_mode_repairs = []
        if not remove:
            for pid in FIRMWARE:
                if os.path.lexists(self.firmware(pid)):
                    self.verify_firmware(pid, allow_unsafe_mode=True)
                    if self.firmware(pid).stat().st_mode & 0o022:
                        firmware_mode_repairs.append(pid)
                else:
                    missing.append(pid)
            if missing:
                self.check_tools("bsdtar", "curl")
            if any(not self.source(n, v).exists() for n, v in versions.items()):
                self.check_tools("curl")
        # SteamOS has a small, separate /var. The measured xone build used
        # 18 MiB, xpad-noone 2 MiB. Recheck after downloads before DKMS.
        for base, build_minimum in (("usr/src", 256), ("var/lib", 96)):
            minimum = build_minimum if len(ready) != len(PINS) else 32
            require(
                shutil.disk_usage(self.root / base).free >= minimum * 1024**2,
                f"Need at least {minimum} MiB available on /{base}",
            )
        return dict(
            readonly=readonly,
            versions=versions,
            installed=ready,
            previous=previous,
            source_mode_repairs=source_modes,
            missing_firmware=missing,
            firmware_mode_repairs=firmware_mode_repairs,
        )

    def stage(self, plan, work):
        for name, version in plan["versions"].items():
            if not self.source(name, version).exists():
                owner, rev, _ = PINS[name]
                archive = work / f"{name}.tar.gz"
                self.fetch(
                    f"https://codeload.github.com/{owner}/{name}/tar.gz/{rev}", archive
                )
                extract_source(name, archive, work / name)
        for pid in plan["missing_firmware"]:
            self.stage_firmware(pid, work)

    def install(self, plan, work):
        self.phase("firmware")
        for pid in plan["missing_firmware"]:
            publish(self.firmware(pid), (work / f"{pid}.bin").read_bytes())
        for pid in plan["firmware_mode_repairs"]:
            self.firmware(pid).chmod(0o644)
        for pid in FIRMWARE:
            self.verify_firmware(pid)
        for name, version in plan["versions"].items():
            previous = plan["previous"].get(name)
            src = self.source(name, version)
            if (name, version) in BUILD_HASHES and src.exists():
                verify_source(src, name, version)
                normalize_source_modes(src)
            if name in plan["installed"] and previous is None:
                continue
            if previous is not None:
                self.phase(f"replace-{name}")
                for mod in MODULES:
                    if (name == "xpad-noone") != (mod == "xpad_noone"):
                        continue
                    if self.loaded(mod):
                        self.run("rmmod", mod)
                        require(not self.loaded(mod), f"{mod} still loaded")
                self.run(
                    "dkms",
                    "remove",
                    "-m",
                    name,
                    "-v",
                    previous,
                    "-k",
                    self.kernel,
                )
                require(not self.versions(name), f"Old {name} registration remains")
            self.phase(f"install-{name}")
            if (work / name).exists():
                with tempfile.TemporaryDirectory(dir=src.parent) as tmp:
                    tree = Path(tmp) / name
                    shutil.copytree(work / name, tree)
                    verify_source(tree, name, version)
                    require(not os.path.lexists(src), f"Source path changed for {name}")
                    tree.rename(src)
            if (name, version) in BUILD_HASHES:
                verify_source(src, name, version)
            else:
                require(
                    self.legacy_upstream(name, version),
                    f"Unrecognized {name}/{version} rollback source",
                )
            if (name, version) in BUILD_HASHES:
                normalize_source_modes(src)
            try:
                self.run(
                    "dkms", "install", "-m", name, "-v", version, "-k", self.kernel
                )
            except Exception as error:
                if previous is None:
                    raise
                recovery_error = None
                try:
                    partial = self.versions(name)
                    if self.kernel in partial:
                        self.run(
                            "dkms",
                            "remove",
                            "-m",
                            name,
                            "-v",
                            partial[self.kernel][0],
                            "-k",
                            self.kernel,
                        )
                    self.run(
                        "dkms",
                        "install",
                        "-m",
                        name,
                        "-v",
                        previous,
                        "-k",
                        self.kernel,
                    )
                except Exception as recovery:
                    recovery_error = recovery
                if recovery_error is not None:
                    raise RuntimeError(
                        f"{name} update failed and automatic DKMS restoration "
                        f"also failed: {recovery_error}"
                    ) from error
                raise RuntimeError(
                    f"{name} update failed; the previous DKMS registration "
                    "was restored"
                ) from error
        self.phase("verify-install")
        versions, ready = self.registrations(False)
        require(
            versions == plan["versions"] and len(ready) == len(PINS),
            "DKMS installation incomplete",
        )
        self.config()
        self.config(check=True)
        require(
            all((self.root / rel).is_file() for rel in CONFIG),
            "Missing autoload or blacklist configuration",
        )
        for mod in ("xone_dongle", "xpad_noone"):
            if not self.loaded(mod):
                self.phase(f"load-{mod}")
                self.run("modprobe", mod)
            require(self.loaded(mod), f"{mod} did not load")
            self.check_loaded(mod)
        return self.binding()

    def binding(self):
        devices = self.root / "sys/bus/usb/devices"
        found = []
        for path in devices.glob("*/idVendor"):
            if path.read_text().strip().lower() != "045e":
                continue
            dev = path.parent
            if (dev / "idProduct").read_text().strip().lower() not in FIRMWARE:
                continue
            driver = dev / (dev.name + ":1.0") / "driver"
            found.append(
                driver.is_symlink()
                and driver.resolve(strict=True).name == "xone-dongle"
            )
        if not found:
            return "No Xbox adapter detected. Binding and radio unverified."
        require(
            all(found),
            "Drivers installed but adapter binding failed. Inspect diagnostics.",
        )
        return "Adapter bound. Check radio and controller input separately."

    def remove(self, plan):
        self.phase("unload")
        for mod in MODULES:
            if self.loaded(mod):
                self.run("rmmod", mod)
                require(not self.loaded(mod), f"{mod} still loaded")
        for name, version in plan["versions"].items():
            self.phase(f"remove-{name}")
            require(
                self.versions(name) == {self.kernel: (version, "installed")},
                f"{name} registration changed",
            )
            self.check_registration(name, version)
            self.run("dkms", "remove", "-m", name, "-v", version, "-k", self.kernel)
            require(not self.versions(name), f"{name} registration remains")
            self.check_modules(name, False)
        self.phase("remove-configuration")
        self.config(remove=True)
        return (
            "Drivers removed. Firmware, sources and unmanaged configuration retained."
        )

    def execute(self, remove=False, rollback=False):
        plan = self.preflight(remove, rollback)
        self.state.mkdir(mode=0o700, exist_ok=True)
        trusted(self.state, True)
        require(
            not self.state.stat().st_mode & 0o077, "Maintenance state must be private"
        )
        fd = os.open(self.state, os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with tempfile.TemporaryDirectory(dir=self.state) as tmp:
                work = Path(tmp)
                if not remove:
                    self.stage(plan, work)
                require(
                    self.preflight(remove, rollback) == plan,
                    "System changed during preflight",
                )
                writable = (
                    remove
                    or bool(plan["previous"])
                    or bool(plan["source_mode_repairs"])
                    or len(plan["installed"]) != len(PINS)
                    or bool(plan["missing_firmware"])
                    or bool(plan["firmware_mode_repairs"])
                    or any(not (self.root / rel).exists() for rel in CONFIG)
                )
                self.record = dict(
                    schema=1,
                    id=uuid.uuid4().hex,
                    kernel=self.kernel,
                    action=(
                        "uninstall" if remove else "rollback" if rollback else "install"
                    ),
                    commits={n: p[1] for n, p in PINS.items()},
                    **plan,
                )
                self.phase("prepared")
                toggle = writable and plan["readonly"] == "enabled"
                try:
                    if toggle:
                        self.phase("disable-protection")
                        self.run("steamos-readonly", "disable")
                        require(
                            self.protection() == "disabled",
                            "Filesystem is still protected",
                        )
                    message = self.remove(plan) if remove else self.install(plan, work)
                finally:
                    # A failed disable may already have changed the filesystem.
                    if toggle:
                        self.run("steamos-readonly", "enable")
                    require(
                        self.protection() == plan["readonly"],
                        "SteamOS protection restoration failed",
                    )
                self.record["result"] = message
                if rollback:
                    self.rollback.unlink(missing_ok=True)
                elif plan["previous"].get("xone"):
                    save(
                        self.rollback,
                        {
                            "schema": 1,
                            "kernel": self.kernel,
                            "xone": plan["previous"]["xone"],
                        },
                    )
                self.phase("complete")
                return message
        finally:
            os.close(fd)


def interrupted(signum, frame):
    raise InterruptedError("Maintenance interrupted")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=("install", "uninstall", "rollback", "inspect", "verify")
    )
    action = parser.parse_args().action
    require(os.geteuid() == 0, "Driver maintenance requires root")
    os.chdir("/")
    os.environ.clear()
    os.environ.update(PATH="/usr/sbin:/usr/bin:/sbin:/bin", HOME="/root", LC_ALL="C")
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupted)
    maintenance = Maintenance()
    if action == "verify":
        print(maintenance.verify())
        return
    if action == "inspect":
        print(json.dumps(maintenance.inspect(), indent=2, sort_keys=True))
        return
    try:
        print(
            maintenance.execute(
                remove=action == "uninstall", rollback=action == "rollback"
            )
        )
    except Exception:
        if maintenance.record:
            print(
                f"Check SteamOS protection and inspect {maintenance.journal} before retrying.",
                file=sys.stderr,
            )
        raise


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"Maintenance stopped: {error}", file=sys.stderr)
        sys.exit(1)
