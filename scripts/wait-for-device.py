"""Observe one Steam Deck from the desktop. This command never initiates a reboot."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid


PROBE = """set -eu
cat /proc/sys/kernel/random/boot_id
systemctl is-active plugin_loader.service || true
for interface in /sys/bus/usb/drivers/xone-dongle/*:*; do
    [ -f "$interface/pairing" ] || continue
    device=$(dirname "$(readlink -f "$interface")")
    cat "$device/idVendor" "$device/idProduct" | paste -sd:
done
"""


def ssh(args, script, timeout):
    return subprocess.run(
        [
            args.ssh,
            "-T",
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
            "ServerAliveInterval=3",
            "-o",
            "ServerAliveCountMax=1",
            args.host,
            "bash",
            "-s",
        ],
        input=script,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def wait(args):
    # Each readiness stage has its own deadline. An interruption cannot reset it.
    stage = 2
    deadline = time.monotonic() + args.timeout
    state = {}
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        try:
            response = ssh(args, PROBE, max(0.1, min(8, remaining)))
            lines = response.stdout.splitlines()
            if response.returncode:
                raise ValueError(response.stderr.strip()[-300:] or "SSH command failed")
            boot = str(uuid.UUID(lines[0]))
            state = {"boot_id": boot, "service": lines[1], "bound_adapters": lines[2:]}
            if args.previous_boot and boot == args.previous_boot:
                observed = 3
            elif lines[1] != "active":
                observed = 4
            elif lines[2:] != [args.adapter]:
                observed = 5
            else:
                return 0, state
        except (IndexError, ValueError, OSError, subprocess.TimeoutExpired) as error:
            state["transport_error"] = str(error)
            observed = 2
        if observed > stage:
            stage = observed
            deadline = time.monotonic() + args.timeout
        time.sleep(max(0, min(2, deadline - time.monotonic())))
    return observed, state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("--ssh", choices=["ssh", "ssh.exe"], default="ssh")
    parser.add_argument("--previous-boot", type=lambda s: str(uuid.UUID(s)))
    parser.add_argument("--adapter", default="045e:02e6")
    parser.add_argument("--timeout", type=int, default=30, help="seconds per stage")
    parser.add_argument(
        "--output", type=Path, required=True, help="new private run directory"
    )
    parser.add_argument(
        "--artifact", required=True, help="commit, digest or installed reference"
    )
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args.host):
        parser.error("use a configured SSH host alias")
    if not 1 <= args.timeout <= 300 or not re.fullmatch(
        r"[0-9a-f]{4}:[0-9a-f]{4}", args.adapter
    ):
        parser.error("check timeout and USB vendor/product")
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    started = time.time()
    code, state = wait(args)
    if code == 0:
        script = Path(__file__).with_name("deck-baseline.sh").read_text()
        try:
            logs = ssh(args, script, 30)
            if logs.returncode:
                state["log_error"] = logs.stderr.strip()[-300:]
            else:
                (args.output / "baseline.txt").write_text(logs.stdout)
        except (OSError, subprocess.TimeoutExpired) as error:
            state["log_error"] = str(error)
    report = dict(
        state,
        exit_code=code,
        started=started,
        ended=time.time(),
        artifact=args.artifact,
    )
    (args.output / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))
    return code


if __name__ == "__main__":
    sys.exit(main())
