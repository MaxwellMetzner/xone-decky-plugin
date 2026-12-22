"""Desktop entry point for approved plugin transactions. Sudo prompts on the terminal."""

import argparse
import hashlib
from pathlib import Path
import re
import shlex
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=("stage", "activate", "status", "rollback", "recover-baseline"),
    )
    parser.add_argument("host")
    parser.add_argument("transaction")
    parser.add_argument("--ssh", choices=("ssh", "ssh.exe"), default="ssh")
    parser.add_argument("--zip", type=Path)
    parser.add_argument("--sha256")
    parser.add_argument("--baseline")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", args.host) or not re.fullmatch(
        r"[a-z0-9-]{1,48}", args.transaction
    ):
        parser.error("invalid SSH alias or transaction name")
    ssh = [
        args.ssh,
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "UpdateHostKeys=no",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "ConnectTimeout=5",
        "-o",
        "ServerAliveInterval=5",
        "-o",
        "ServerAliveCountMax=2",
    ]
    parent = ".local/state/xone-phase0"
    dest = parent + "/" + args.transaction
    if args.action in ("activate", "stage") and not re.fullmatch(
        r"[0-9a-f]{64}", args.sha256 or ""
    ):
        parser.error("provide the expected SHA-256 from the trusted desktop manifest")
    if args.action == "stage":
        if not args.zip or args.zip.stat().st_size > 32 * 1024 * 1024:
            parser.error("provide a reviewed package under 32 MiB")
        payload = args.zip.read_bytes()
        if hashlib.sha256(payload).hexdigest() != args.sha256:
            parser.error("local package differs from approved digest")
        cmd = (
            f"umask 077 && mkdir -p {parent} && mkdir {dest} && cd {dest} "
            f"&& cat > incoming && echo '{args.sha256}  incoming' | sha256sum -c - "
            "&& mv incoming package.zip"
        )
        return subprocess.run(
            [*ssh, "-T", args.host, cmd], input=payload, timeout=60
        ).returncode
    code = Path(__file__).with_name("deck-transaction.py").read_text()
    argv = [
        "sudo",
        "--",
        "/usr/bin/python3",
        "-I",
        "-c",
        code,
        args.action,
        args.transaction,
    ]
    if args.action == "activate":
        if not re.fullmatch(r"[0-9a-f]{64}", args.baseline or ""):
            parser.error("provide the live tree digest from the trusted desktop backup")
        argv += ["--archive", args.sha256, "--baseline", args.baseline]
    cmd = shlex.join(argv)
    if args.action == "activate":
        cmd += f" < {dest}/package.zip"
    # The remote shell opens the upload as deck. Root validates a bounded byte copy
    # against the separately supplied desktop digest before extracting any file.
    return subprocess.run([*ssh, "-t", args.host, cmd], timeout=180).returncode


if __name__ == "__main__":
    sys.exit(main())
