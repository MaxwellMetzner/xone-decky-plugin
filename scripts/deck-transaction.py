"""One operator-approved plugin exchange. Run from trusted desktop-supplied code."""

import argparse
import ctypes
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from zipfile import ZipFile


NAME = "Xone Driver Manager"
FILES = {
    "LICENSE",
    "README.md",
    "main.py",
    "package.json",
    "plugin.json",
    "dist/index.js",
    "dist/index.js.map",
    "scripts/install.sh",
    "scripts/uninstall.sh",
}
DIRS = {"dist", "scripts"}
DIAGNOSTIC_FILE = "scripts/xone_diagnostics.py"
RUNTIME_FILE = "scripts/xone_runtime.py"
RUNTIME_FILES = FILES | {DIAGNOSTIC_FILE, RUNTIME_FILE}
MAINTENANCE_FILES = RUNTIME_FILES | {"scripts/xone_maintenance.py"}
# Recognize the withdrawn build for inspection and rollback only.
SUPPORTED_FILES = MAINTENANCE_FILES | {"scripts/xone_reset.py"}
LIMIT = 32 * 1024 * 1024
SERVICE = "plugin_loader.service"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(tree, owner=None):
    found = {}
    if not stat.S_ISDIR(tree.lstat().st_mode):
        raise ValueError("active plugin must be a directory")
    for path in [tree, *tree.rglob("*")]:
        info = path.lstat()
        name = path.relative_to(tree).as_posix()
        if owner is not None and (info.st_uid != owner or info.st_mode & 0o022):
            raise ValueError(f"unexpected owner or permissions on {name}")
        if stat.S_ISDIR(info.st_mode) and name in DIRS | {"."}:
            continue
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or name not in SUPPORTED_FILES
            or info.st_size > LIMIT
        ):
            raise ValueError(f"unexpected entry {name}")
        found[name] = digest(path.read_bytes())
    if set(found) not in (
        FILES,
        FILES | {DIAGNOSTIC_FILE},
        RUNTIME_FILES,
        MAINTENANCE_FILES,
        SUPPORTED_FILES,
    ):
        raise ValueError("incomplete plugin tree")
    return digest(json.dumps(found, sort_keys=True).encode())


def unpack(data, expected, target):
    if len(data) > LIMIT or digest(data) != expected:
        raise ValueError("package digest or size mismatch")
    with ZipFile(io.BytesIO(data)) as archive:
        seen = set()
        total = 0
        for entry in archive.infolist():
            prefix = NAME + "/"
            if not entry.filename.startswith(prefix):
                raise ValueError("unexpected archive root")
            rel = entry.filename[len(prefix) :]
            kind = stat.S_IFMT(entry.external_attr >> 16)
            if entry.filename in seen:
                raise ValueError("duplicate archive entry")
            seen.add(entry.filename)
            if (
                entry.is_dir()
                and rel in {"", "dist/", "scripts/"}
                and kind in {0, stat.S_IFDIR}
            ):
                continue
            total += entry.file_size
            if (
                rel not in MAINTENANCE_FILES
                or kind not in {0, stat.S_IFREG}
                or total > LIMIT
            ):
                raise ValueError(f"unexpected archive member {rel}")
            path = target / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as out:
                out.write(archive.read(entry))
                out.flush()
                os.fsync(out.fileno())
            path.chmod(0o755 if rel.endswith(".sh") else 0o644)
    return fingerprint(target)


def exchange(active, spare):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(-100, os.fsencode(active), -100, os.fsencode(spare), 2) != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def service(action):
    return subprocess.check_output(
        ["/usr/bin/systemctl", "--no-ask-password", action, SERVICE],
        text=True,
        timeout=30,
    ).strip()


def sync_dir(directory):
    fd = os.open(directory, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def record(directory, state):
    temporary = directory / "journal.new"
    with temporary.open("w") as f:
        json.dump(state, f, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    temporary.replace(directory / "journal.json")
    sync_dir(directory)


def switch(active, spare, directory, state, rollback):
    # Inodes distinguish a rehearsal with identical bytes from a completed rollback.
    old, new = (
        (state["candidate"], state["baseline"])
        if rollback
        else (state["baseline"], state["candidate"])
    )
    old_inode, new_inode = (
        (state["candidate_inode"], state["baseline_inode"])
        if rollback
        else (state["baseline_inode"], state["candidate_inode"])
    )
    if (active.stat().st_ino, spare.stat().st_ino) != (old_inode, new_inode):
        raise ValueError(
            "unexpected live/spare identity; inspect status before recovery"
        )
    if fingerprint(active, 0) != old or fingerprint(spare, 0) != new:
        raise ValueError("live or staged file hashes changed")
    if not rollback and service("is-active") != "active":
        raise ValueError("loader must be active before activation")
    state["phase"] = "stopping-for-rollback" if rollback else "stopping-for-activation"
    record(directory, state)
    service("stop")
    if (
        subprocess.check_output(
            ["/usr/bin/systemctl", "show", "-p", "ActiveState", "--value", SERVICE],
            text=True,
            timeout=5,
        ).strip()
        != "inactive"
    ):
        raise ValueError("loader did not quiesce")
    try:
        exchange(active, spare)
        sync_dir(active.parent)
        sync_dir(directory)
        if active.stat().st_ino != new_inode or fingerprint(active, 0) != new:
            raise ValueError("post-exchange verification failed")
        service("start")
        if service("is-active") != "active":
            raise ValueError("loader did not become active")
    except Exception:
        state["phase"] = "needs-inspection"
        record(directory, state)
        raise
    state["phase"] = (
        "baseline-awaiting-panel-check"
        if rollback
        else "candidate-awaiting-panel-check"
    )
    record(directory, state)


def recover_baseline(active, spare, directory, state):
    if active.stat().st_ino == state["candidate_inode"]:
        switch(active, spare, directory, state, True)
    elif (
        active.stat().st_ino == state["baseline_inode"]
        and fingerprint(active, 0) == state["baseline"]
    ):
        service("start")
        if service("is-active") != "active":
            raise ValueError("baseline service did not become active")
        state["phase"] = "baseline-awaiting-panel-check"
        record(directory, state)
    else:
        raise ValueError("unrecognized active plugin; manual inspection needed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=["activate", "rollback", "status", "recover-baseline"]
    )
    parser.add_argument("transaction")
    parser.add_argument("--archive")
    parser.add_argument("--baseline")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9-]{1,48}", args.transaction):
        parser.error("invalid transaction name")
    if os.geteuid() != 0:
        parser.error("this transaction requires interactive operator authorization")
    os.umask(0o077)
    home = Path("/home")
    if (
        home.lstat().st_uid
        or home.lstat().st_mode & 0o022
        or not stat.S_ISDIR(home.lstat().st_mode)
    ):
        raise ValueError("unsafe /home")
    store = home / ".xone-phase0"
    if args.action == "activate":
        store.mkdir(mode=0o700, exist_ok=True)
    info = store.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid or info.st_mode & 0o077:
        raise ValueError("unsafe transaction directory")
    with (store / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Traverse literal components without following symlinks. Hold the discovery
        # directory open across the exchange, including while the loader is stopped.
        flags = os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(home, flags)
        for component in ("deck", "homebrew", "plugins"):
            next_fd = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        info = os.fstat(fd)
        if info.st_uid or info.st_mode & 0o022 or info.st_dev != store.stat().st_dev:
            raise ValueError("unsafe discovery directory or different filesystem")
        active = Path(f"/proc/self/fd/{fd}") / NAME
        directory = store / args.transaction
        spare = directory / "spare"
        if args.action == "activate":
            if not all(
                re.fullmatch("[0-9a-f]{64}", v or "")
                for v in (args.baseline, args.archive)
            ):
                parser.error("supply trusted desktop baseline and artifact digests")
            baseline = fingerprint(active, 0)
            if baseline != args.baseline or len(list(store.glob("*/"))) >= 3:
                raise ValueError("unexpected baseline or retention limit reached")
            directory.mkdir()
            spare.mkdir()
            data = sys.stdin.buffer.read(LIMIT + 1)
            candidate = unpack(data, args.archive, spare)
            for path in (spare, spare / "dist", spare / "scripts"):
                path.chmod(0o755)
                sync_dir(path)
            sync_dir(store)
            state = dict(
                baseline=baseline,
                candidate=candidate,
                archive=args.archive,
                baseline_inode=active.stat().st_ino,
                candidate_inode=spare.stat().st_ino,
                phase="staged",
            )
            record(directory, state)
            try:
                switch(active, spare, directory, state, False)
            except Exception:
                if state["phase"] != "staged":
                    recover_baseline(active, spare, directory, state)
                raise
        else:
            state = json.loads((directory / "journal.json").read_text())
            if args.action == "rollback":
                switch(active, spare, directory, state, True)
            elif args.action == "recover-baseline":
                recover_baseline(active, spare, directory, state)
        print(
            json.dumps(
                dict(
                    state,
                    active_inode=active.stat().st_ino,
                    active_hash=fingerprint(active, 0),
                )
            )
        )


if __name__ == "__main__":
    main()
