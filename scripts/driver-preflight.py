"""Compare the running Deck with an offline signed driver rehearsal. Read only."""

import argparse
from datetime import datetime, timezone
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import uuid

HERE = Path(__file__).resolve().parent


def usb_history(adapter, command):
    """Return only classified findings since the current enumeration."""
    port = re.escape(adapter["port"])
    source = rf"\b(?:usb {port}: |(?:xone-dongle|usb) {port}:\d+\.\d+: )"
    rc, text = command(
        [
            "journalctl",
            "-k",
            "-b",
            "--no-pager",
            "-o",
            "cat",
            "--reverse",
            "-n",
            "128",
            "--grep",
            source + r".*(?:new .*USB device number|disconnect|reset|error|failed)",
        ],
        timeout=5,
        limit=65536,
    )
    if rc:
        return ["journal_unavailable"]
    findings = set()
    # journalctl --reverse puts the newest record first. Never cross a disconnect.
    for line in text.splitlines():
        if not re.match(source, line):
            continue
        new = re.match(rf"usb {port}: new .* USB device number (\d+)\b", line)
        if new:
            if int(new[1]) == adapter["device"]:
                return sorted(findings)
            break
        if line.startswith(f"usb {adapter['port']}: USB disconnect"):
            break
        if re.search(r"\breset .* USB device number\b", line):
            findings.add("usb_reset")
        elif re.search(r"\b(?:reset_)?resume (?:error|failed)\b", line):
            findings.add("resume_error")
        elif re.search(
            r"\b(?:init radio|(?:load|request) firmware|firmware load) failed\b", line
        ):
            findings.add("startup_error")
        elif "process failed:" in line:
            findings.add("receive_error")
        elif re.search(r"\b(?:failed|error)\b", line):
            findings.add("other_error")
    return ["enumeration_unconfirmed"]


def kernel_build_id(notes):
    """The Deck's x86-64 /sys/kernel/notes uses four-byte aligned ELF notes."""
    ids = []
    while notes:
        if len(notes) < 12:
            return None
        n, size, kind = (int.from_bytes(notes[i : i + 4], "little") for i in (0, 4, 8))
        pos = 12 + ((n + 3) & ~3)
        end = pos + ((size + 3) & ~3)
        if end > len(notes):
            return None
        if kind == 3 and notes[12 : 12 + n] == b"GNU\0" and size == 20:
            ids.append(notes[pos : pos + size].hex())
        notes = notes[end:]
    return ids[0] if len(ids) == 1 else None


def observe(d):
    """Streamed alongside the passive diagnostic helpers. No remote files."""
    import hashlib
    import os
    from pathlib import Path
    import pwd
    import re
    import time

    if os.geteuid() == 0 or pwd.getpwuid(os.geteuid()).pw_name != "deck":
        raise ValueError("Expected the ordinary deck account")
    kernel = os.uname().release
    boot = Path("/proc/sys/kernel/random/boot_id")
    module = Path("/sys/module/xone_dongle")
    driver = Path("/sys/bus/usb/drivers/xone-dongle")
    bus = Path("/sys/bus/usb/devices")
    dkms = Path("/usr/lib/modules") / kernel / "updates/dkms"
    firmware = Path("/usr/lib/firmware")
    with open("/sys/kernel/notes", "rb") as stream:
        build_id = kernel_build_id(stream.read(65536))
    if Path("/lib/firmware").resolve(strict=True) != firmware:
        raise ValueError("Unexpected firmware directory")

    def output(*argv):
        rc, value = d.command(argv, timeout=5)
        if rc:
            raise ValueError("Unavailable check: " + argv[0])
        return value.strip()

    def sample():
        (adapter,) = d.inventory(bus)
        port = adapter["port"]
        intf = bus / (port + ":1.0")
        attached = [n for n in d.entries(driver) if ":" in n]
        bound = (
            attached == [intf.name]
            and (driver / intf.name).resolve(strict=True) == intf.resolve(strict=True)
            and (intf / "driver/module").resolve(strict=True) == module
            and d.read(bus / port / "authorized") == d.read(intf / "authorized") == "1"
        )
        clients = sum(
            1
            for gip in d.entries(intf)
            if re.fullmatch(r"gip\d+", gip)
            for child in d.entries(intf / gip)
            if re.fullmatch(r"gip\d+\.\d+", child)
        )
        try:
            default_firmware = d.read(module / "parameters/fw_override") == "0"
        except PermissionError:
            default_firmware = None
        receivers = []
        for name in d.entries(bus):
            if not re.fullmatch(d.PORT, name):
                continue
            dev = bus / name
            if (
                d.read(dev / "idVendor") == "28de"
                and d.read(dev / "idProduct") == "1142"
            ):
                receivers.append(
                    dict(
                        port=name,
                        device=int(d.read(dev / "devnum")),
                        inode=dev.stat().st_ino,
                    )
                )
        return dict(
            boot=d.read(boot),
            kernel=kernel,
            kernel_build_id=build_id,
            steam_receivers=receivers,
            adapter=adapter,
            interface_inode=intf.stat().st_ino,
            topology=d.usb_topology(bus, adapter),
            bound=bound,
            loaded=d.loaded_driver(module),
            gip_source=d.read(Path("/sys/module/xone_gip/srcversion")),
            live=d.read(module / "initstate") == "live",
            refs=int(d.read(module / "refcnt")),
            holders=len(d.entries(module / "holders")),
            active_clients=d.read(intf / "active_clients"),
            gip_clients=clients,
            pairing=d.read(intf / "pairing"),
            module_changes_disabled=d.read(Path("/proc/sys/kernel/modules_disabled")),
            default_firmware=default_firmware,
            default_address=d.read(module / "parameters/override_mac") == "0,0,0,0,0,0",
            default_search=d.read(Path("/sys/module/firmware_class/parameters/path"))
            == "",
            module_taint=d.read(module / "taint"),
            kernel_taint=int(d.read(Path("/proc/sys/kernel/tainted"))),
            sig_enforce=d.read(Path("/sys/module/module/parameters/sig_enforce")),
            lockdown=d.read(Path("/sys/kernel/security/lockdown")),
        )

    def suspend_time():
        return time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()

    start = suspend_time()
    first = sample()
    paths = sorted(dkms.glob("*.ko*")) + sorted(firmware.glob("xone_dongle_*.bin*"))
    # A firmware override earlier in the search order invalidates the comparison.
    alternate = any(
        d.present(directory)
        and any(name.startswith("xone_dongle_") for name in d.entries(directory))
        for directory in (
            firmware / "updates" / kernel,
            firmware / "updates",
            firmware / kernel,
        )
    )
    hashes = {}
    for path in paths:
        info = path.lstat()
        if (
            path.is_symlink()
            or not path.is_file()
            or info.st_uid != 0
            or info.st_size > 32 << 20
            or os.access(path, os.W_OK)
            or (path.parent == dkms and info.st_mode & 0o022)
        ):
            raise ValueError("Unexpected or writable driver input")
        hashes[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
        after = path.lstat()
        if (after.st_ino, after.st_ctime_ns) != (info.st_ino, info.st_ctime_ns):
            raise ValueError("Driver input changed during hashing")
    resolved = Path(output("modinfo", "-n", "xone_dongle")).resolve(strict=True)
    deps = output("modprobe", "--show-depends", "xone_dongle").splitlines()
    expected = [
        "kernel/net/rfkill/rfkill.ko.zst",
        "kernel/net/wireless/cfg80211.ko.zst",
        "updates/dkms/xone_gip.ko.zst",
        "updates/dkms/xone_dongle.ko.zst",
    ]
    dependencies = len(deps) == len(expected) and all(
        line.split()
        in (
            ["insmod", f"/lib/modules/{kernel}/{name}"],
            ["insmod", f"/usr/lib/modules/{kernel}/{name}"],
        )
        for line, name in zip(deps, expected)
    )
    registrations = output("dkms", "status", "-k", kernel).splitlines()
    loader = output("systemctl", "is-active", "plugin_loader")
    history = usb_history(first["adapter"], d.command)
    second = sample()
    return dict(
        first=first,
        second=second,
        slept=abs(suspend_time() - start) > 0.1,
        hashes=hashes,
        alternate_firmware=alternate,
        resolved=resolved == dkms / "xone_dongle.ko.zst",
        dependencies=dependencies
        and all(
            (Path("/sys/module") / name).is_dir()
            for name in ("xone_gip", "cfg80211", "rfkill")
        ),
        registrations=sorted(registrations),
        loader=loader,
        usb_history=history,
    )


def observer_source():
    """Only include the diagnostic functions used by the SSH observer."""
    helper = runpy.run_path(str(HERE.parent / "defaults/scripts/xone_diagnostics.py"))
    names = (
        "command",
        "read",
        "entries",
        "present",
        "inventory",
        "loaded_driver",
        "usb_topology",
    )
    return "\n".join(
        [
            "import errno, itertools, json, os, re, selectors, signal, subprocess, sys, time",
            f"PRODUCTS = {sorted(helper['PRODUCTS'])!r}",
            f"PORT = {helper['PORT']!r}",
            *(inspect.getsource(helper[name]) for name in names),
            inspect.getsource(usb_history),
            inspect.getsource(kernel_build_id),
            inspect.getsource(observe),
            "print(json.dumps(observe(sys.modules[__name__])))",
        ]
    )


def capture(host, ssh):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", host):
        raise ValueError("Invalid SSH alias")
    source = observer_source().encode()
    result = subprocess.run(
        [
            ssh,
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
            host,
            "/usr/bin/python3 -I -B -",
        ],
        input=source,
        stdout=subprocess.PIPE,
        timeout=25,
        check=True,
    )
    return json.loads(result.stdout)


def evaluate(data, baseline, report, expected):
    """Evidence for human review only. Never authorize an operation."""
    first, end = data["first"], data["second"]
    kernel = report["kernel"]
    controls = json.loads((HERE / "driver-controls.json").read_text()).get(kernel)
    original = report["modules"]["xone_dongle.ko"]
    builds = json.loads((HERE / "driver-builds.json").read_text())
    (stock,) = [
        b
        for b in builds
        if not b["patch_tips"]
        and b["kernel"] == kernel
        and b["payload_sha256"] == original["signed_payload"]
    ]
    loaded = end["loaded"] or {}
    idle = "Active clients: 0\n" + "\n".join(f"[{i:02}]\t[{i+8:02}]" for i in range(8))
    checks = {
        "stable": first == end and not data["slept"],
        "boot": uuid.UUID(end["boot"]) == uuid.UUID(baseline["boot_id"]),
        "kernel": end["kernel"] == baseline["kernel"] == kernel,
        "kernel_build": bool(controls)
        and end["kernel_build_id"] == controls["build_id"],
        "receiver_present": len(end["steam_receivers"]) == 1,
        "history_clear": data["usb_history"] == [],
        "signature_policy_unchanged": end["sig_enforce"] == "N"
        and end["lockdown"].split() == ["[none]", "integrity", "confidentiality"],
        "device": baseline["adapters"] == [end["adapter"]] and end["bound"],
        "hub_path": end["topology"] is not None
        and end["topology"] == baseline["usb_topology"],
        "loader": data["loader"] == "active",
        "disk": data["hashes"] == expected and data["resolved"],
        "stock_build": end["live"]
        and bool(loaded.get("inode"))
        and all(loaded.get(k) == stock[k] for k in ("srcversion", "build_id")),
        "dependencies": data["dependencies"]
        and end["gip_source"]
        == report["modules"]["xone_gip.ko"]["metadata"]["srcversion"],
        "dkms": data["registrations"]
        == sorted(
            f"{name}, {kernel}, x86_64: installed"
            for name in ("xone/unknown", "xpad-noone/1.0")
        ),
        "module_free": end["holders"] == end["refs"] == 0,
        "wireless_idle": end["active_clients"] == idle,
        "gip_idle": end["gip_clients"] == 0,
        "pairing_off": end["pairing"] == "0",
        "parameters": end["default_address"]
        and end["default_search"]
        and not data["alternate_firmware"],
        "firmware_override_readable": end["default_firmware"] is not None,
        "firmware_override_off": end["default_firmware"] is not False,
        "module_changes_enabled": end["module_changes_disabled"] == "0",
        "kernel_signature_verified": end["module_taint"] == "O",
        "kernel_health": end["kernel_taint"] & ~((1 << 12) | (1 << 13)) == 0,
    }
    return [key for key, ok in checks.items() if not ok]


def pinned(path, digest):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError(f"Digest mismatch for {path.name}")
    return raw


def reference_files(report, manifest):
    kernel = report["kernel"]
    expected = {}
    for line in manifest.decode("ascii").splitlines():
        digest, name = line.split("  ", 1)
        if name.startswith(
            (f"usr/lib/modules/{kernel}/updates/dkms/", "usr/lib/firmware/")
        ):
            key = Path(name).name
            if key in expected or not re.fullmatch("[a-f0-9]{64}", digest):
                raise ValueError("Ambiguous driver manifest")
            expected[key] = digest
    modules = report["modules"]
    if (
        len(expected) != 14
        or len(modules) != 10
        or any(
            expected.get(name + ".zst") != entry["signed_archive_member"]
            for name, entry in modules.items()
        )
    ):
        raise ValueError("Backup and signature rehearsal disagree")
    return expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("--ssh", choices=("ssh", "ssh.exe"), default="ssh")
    for label in ("baseline", "report", "manifest"):
        parser.add_argument("--" + label, type=Path, required=True)
        parser.add_argument("--" + label + "-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    baseline = json.loads(pinned(args.baseline, args.baseline_sha256))["snapshot"]
    report = json.loads(pinned(args.report, args.report_sha256))
    expected = reference_files(report, pinned(args.manifest, args.manifest_sha256))
    data = capture(args.host, args.ssh)
    issues = evaluate(data, baseline, report, expected)
    evidence = dict(
        schema_version=1,
        timestamp=datetime.now(timezone.utc).isoformat(),
        baseline_sha256=args.baseline_sha256,
        report_sha256=args.report_sha256,
        manifest_sha256=args.manifest_sha256,
        observation=data,
        unresolved=issues,
    )
    with args.output.open("x") as stream:
        json.dump(evidence, stream, indent=2, sort_keys=True)
        stream.write("\n")
    print("Read-only. Manual review and explicit approval required for any change.")
    print("Loaded module taint:", data["second"]["module_taint"] or "none")
    print("Signature enforcement:", data["second"]["sig_enforce"])
    print("USB history:", ", ".join(data["usb_history"]) or "no matching warnings")
    print("Unresolved checks:", ", ".join(issues) or "none")
    return 2 if issues else 0


if __name__ == "__main__":
    sys.exit(main())
