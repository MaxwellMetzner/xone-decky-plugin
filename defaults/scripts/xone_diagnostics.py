"""Passive Xbox Wireless Adapter diagnostics. Also executable without Decky Loader."""

import argparse
import errno
import itertools
import json
import os
import re
import selectors
import signal
import stat
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, TypedDict


PRODUCTS = {"02e6", "02fe", "02f9", "091e"}
RADIO_STAGES = {
    "select_queue",
    "power_on",
    "load_cr",
    "clear_keys",
    "crystal",
    "address",
    "idle_time",
    "calibrate",
    "channels",
    "wow_traffic",
    "wow_disable",
    "pairing",
}
PORT = r"[0-9]+-[0-9]+(?:\.[0-9]+)*"
LAYERS = (
    "usb",
    "configuration",
    "installation",
    "module",
    "binding",
    "firmware",
    "radio",
    "controllers",
    "input",
    "steam_input",
)
State = Literal["healthy", "degraded", "failed", "unknown", "not_applicable"]
STORE = Path("/var/lib/xone-decky-diagnostics")
CHUNK = 64 * 1024


class Finding(TypedDict):
    status: State
    code: str
    evidence: str
    errno: int | None


class Snapshot(TypedDict):
    schema_version: int
    snapshot_id: str
    timestamp: str
    duration_ms: int
    boot_id: str | None
    kernel: str
    plugin_commit: str | None
    loaded_driver: dict | None
    usb_topology: dict | None
    adapters: list[dict]
    layers: dict[str, Finding]
    kernel_events: list[dict]
    kernel_log_status: str
    next_action: str


def finding(status: State, code: str, evidence: str, number=None) -> Finding:
    return dict(status=status, code=code, evidence=evidence, errno=number)


def unknown(error):
    return finding(
        "unknown", "STATUS_UNKNOWN", "Probe unavailable", getattr(error, "errno", None)
    )


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def failed_snapshot(commit, duration_ms, number):
    """Keep a lifecycle/operation record even when the isolated probe fails."""
    try:
        boot = str(uuid.UUID(read(Path("/proc/sys/kernel/random/boot_id"))))
    except (OSError, ValueError):
        boot = None
    return dict(
        schema_version=1,
        snapshot_id=uuid.uuid4().hex,
        timestamp=timestamp(),
        duration_ms=duration_ms,
        boot_id=boot,
        kernel=os.uname().release,
        plugin_commit=(
            commit
            if isinstance(commit, str) and re.fullmatch("[a-f0-9]{40}", commit)
            else None
        ),
        adapters=[],
        loaded_driver=None,
        usb_topology=None,
        layers={
            key: finding(
                "unknown", "PROBE_UNAVAILABLE", "Collector unavailable", number
            )
            for key in LAYERS
        },
        kernel_events=[],
        kernel_log_status="unavailable",
        next_action="Retry the read-only health check.",
    )


_RUNNING = set()


def stop_commands():
    """Kill in-flight probes so their worker threads cannot delay process exit."""
    for proc in list(_RUNNING):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def command(args, timeout=1.5, limit=16384):
    """Bound wall time and pipe bytes, including commands that spawn children."""
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
    proc = subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        env=env,
        start_new_session=True,
    )
    _RUNNING.add(proc)
    end = time.monotonic() + timeout
    data = bytearray()
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ)
            while True:
                left = end - time.monotonic()
                if left <= 0 or not sel.select(left):
                    raise TimeoutError(errno.ETIMEDOUT, "probe timed out")
                chunk = os.read(proc.stdout.fileno(), 4096)
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > limit:
                    raise OSError(errno.EOVERFLOW, "probe output limit")
        try:
            rc = proc.wait(timeout=max(0, end - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise TimeoutError(errno.ETIMEDOUT, "probe timed out") from None
        return rc, data.decode("utf-8", "replace")
    finally:
        _RUNNING.discard(proc)
        proc.stdout.close()
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                pass


def read(path):
    with path.open("rb") as f:
        value = f.read(257)
    if len(value) > 256:
        raise OSError(errno.EOVERFLOW, "attribute too large")
    return value.decode("ascii", "replace").strip()


def entries(path, maximum=256):
    with os.scandir(path) as scan:
        names = [e.name for e in itertools.islice(scan, maximum + 1)]
    if len(names) > maximum:
        raise OSError(errno.EOVERFLOW, "directory limit")
    return sorted(names)


def present(path):
    try:
        path.stat()
        return True
    except FileNotFoundError:
        return False


def inventory(bus):
    devices = []
    for name in entries(bus):
        if not re.fullmatch(PORT, name):
            continue
        dev = bus / name
        if read(dev / "idVendor") != "045e":
            continue
        pid = read(dev / "idProduct")
        if pid not in PRODUCTS:
            continue
        number = int(read(dev / "devnum"))
        devices.append(
            dict(
                port=name,
                product=pid,
                bus=int(read(dev / "busnum")),
                device=number,
                inode=dev.stat().st_ino,
            )
        )
    return devices


def loaded_driver(module):
    """Sample the loaded object, which can differ from the file modinfo resolves."""
    try:
        inode = module.stat().st_ino
    except OSError:
        return None
    try:
        src = read(module / "srcversion").upper()
        if not re.fullmatch("[A-F0-9]{23,24}", src):
            src = None
    except OSError:
        src = None
    build_id = None
    try:
        # A single little-endian NT_GNU_BUILD_ID note on the Valve x86_64 kernel.
        with (module / "notes/.note.gnu.build-id").open("rb") as stream:
            note = stream.read(37)
        if len(note) == 36 and note[:16] == bytes.fromhex(
            "040000001400000003000000474e5500"
        ):
            build_id = note[16:].hex()
    except OSError:
        pass
    return dict(inode=inode, srcversion=src, build_id=build_id)


def usb_topology(bus, adapter):
    """Read only the adapter's parent hubs, from the root port outward."""
    path = adapter["port"]
    parts = path.split(".")
    if len(parts) > 6 or not path.startswith(f"{adapter['bus']}-"):
        return None
    hubs = []
    try:
        for index in range(1, len(parts)):
            port = ".".join(parts[:index])
            dev = bus / port
            if (
                read(dev / "bDeviceClass") != "09"
                or int(read(dev / "busnum")) != adapter["bus"]
            ):
                return None
            vendor = read(dev / "idVendor").lower()
            product = read(dev / "idProduct").lower()
            number = int(read(dev / "devnum"))
            if (
                not all(re.fullmatch("[a-f0-9]{4}", v) for v in (vendor, product))
                or not 1 <= number <= 127
            ):
                return None
            hubs.append(
                dict(
                    port=port,
                    vendor=vendor,
                    product=product,
                    device=number,
                    inode=dev.stat().st_ino,
                )
            )
    except (OSError, ValueError):
        return None
    return dict(port=path, hubs=hubs)


def installation(kernel, run):
    try:
        rc, dkms = run(["dkms", "status", "-m", "xone"])
    except OSError as e:
        rc, dkms = -abs(e.errno or errno.EIO), ""
    kernels = (
        re.findall(r"^xone/[^,\n]+, ([^,\n]+), [^:\n]+: installed\b", dkms, re.M)
        if rc == 0
        else []
    )
    try:
        rc2, module = run(["modinfo", "-k", kernel, "-F", "filename", "xone_dongle"])
    except OSError as e:
        rc2, module = -abs(e.errno or errno.EIO), ""
    if rc2 == 0 and module.strip().startswith(
        ("/lib/modules/" + kernel + "/", "/usr/lib/modules/" + kernel + "/")
    ):
        detail = "Module present for running kernel"
        return finding(
            "healthy",
            "DRIVER_PRESENT",
            detail + ("; DKMS installed" if kernel in kernels else ""),
        )
    missing = rc2 != 0 and re.search(r"Module xone_dongle not found", module, re.I)
    if kernel in kernels and not missing:
        return finding(
            "healthy",
            "DKMS_INSTALLED",
            "DKMS reports xone installed for running kernel; module file unverified",
        )
    if missing and kernel not in kernels and kernels:
        return finding(
            "failed",
            "KERNEL_MISMATCH",
            "DKMS installation found only for another kernel; current module missing",
        )
    if missing and rc == 0:
        return finding(
            "failed",
            "DRIVER_MISSING",
            "No loadable xone_dongle module for running kernel",
        )
    return finding(
        "unknown",
        "STATUS_UNKNOWN",
        f"Module metadata unavailable (modinfo {rc2}, DKMS {rc})",
    )


RESUME_STAGES = {
    "submit_in": "resubmitting USB input requests",
    "wow_traffic": "restoring firmware traffic",
    "wow_disable": "disabling wireless wake",
    "channel": "restoring the radio channel",
    "pairing": "disabling pairing",
}

WORKER_ORIGINS = {
    "probe": "USB probe",
    "post_reset": "USB reset",
    "resume": "resume after interrupted load",
    "reset_resume": "resume after USB reset",
}


def worker_timing(prefix, operation):
    """Parse only the driver's bounded timing fields, never the raw prefix."""
    if operation not in (
        "request firmware failed",
        "load firmware failed",
        "init radio failed",
    ):
        return None
    match = re.search(
        r"\bxone_dongle_fw_load: via=([a-z_]+) queue_ms=([0-9]{1,8}) "
        r"worker_ms=([0-9]{1,8})(?: radio_ms=([0-9]{1,8}))? $",
        prefix,
    )
    if not match or match[1] not in WORKER_ORIGINS:
        return None
    if (match[4] is not None) != (operation == "init radio failed"):
        return None
    timing = dict(origin=match[1], queue_ms=int(match[2]), worker_ms=int(match[3]))
    if match[4] is not None:
        timing["radio_ms"] = int(match[4])
        if timing["radio_ms"] > timing["worker_ms"]:
            return None
    return timing


def kernel_events(adapter, run):
    """Only export classified records following this USB address's enumeration."""
    port = re.escape(adapter["port"])
    rc, output = run(
        [
            "journalctl",
            "-k",
            "-b",
            "-n",
            "64",
            "--no-pager",
            "-o",
            "short-monotonic",
            "--grep",
            rf"(usb {port}:|xone-dongle {port}:[0-9]+\.[0-9]+:)",
        ]
    )
    if rc:
        return [], f"unavailable (journalctl exit {rc})"
    records = []
    for line in output.splitlines():
        stamp = re.match(r"\[\s*([0-9]+\.[0-9]+)\]", line)
        if stamp:
            records.append((float(stamp[1]), line))
    active = False
    events = []
    for at, line in sorted(records, key=lambda item: item[0]):
        new = re.search(rf"\busb {port}: new .* USB device number (\d+)\b", line)
        if new or re.search(rf"\busb {port}: USB disconnect", line):
            active = bool(new and int(new[1]) == adapter["device"])
            events.clear()
        if not active or not re.search(rf"\bxone-dongle {port}:\d+\.\d+: ", line):
            continue
        resume = re.search(
            rf"\bxone-dongle {port}:\d+\.\d+: xone_dongle_resume: "
            r"resume_ms=([0-9]{1,8}) resume failed: -([1-9][0-9]{0,3}) stage=([a-z_]+)$",
            line,
        )
        if resume and resume[3] in RESUME_STAGES and int(resume[2]) <= 4095:
            events.append(
                dict(
                    code="DONGLE_RESUME_FAILED",
                    subsystem="xone-dongle",
                    operation=RESUME_STAGES[resume[3]],
                    resume_ms=int(resume[1]),
                    errno=int(resume[2]),
                    since_boot_s=at,
                    port=adapter["port"],
                )
            )
            continue
        # The caller (complete_in) logs the same receive error a second time.
        reason = re.search(
            r"\b(init radio failed|firmware load failed|loading firmware failed|"
            r"request firmware failed|load firmware failed|"
            r"xone_dongle_process_buffer: process failed):?\s+(-\d+)\b",
            line,
            re.I,
        )
        if reason:
            receive = reason[1].lower().startswith("xone_dongle_process_buffer:")
            operation = "receive processing failed" if receive else reason[1].lower()
            timing = worker_timing(line[: reason.start()], operation)
            if operation == "init radio failed":
                stage = re.fullmatch(r" stage=([a-z_]+)", line[reason.end() :])
                if stage and stage[1] in RADIO_STAGES:
                    operation += " at " + stage[1].replace("_", " ")
            event = dict(
                code="DONGLE_RECEIVE_ERROR" if receive else "FIRMWARE_INIT_FAILED",
                subsystem="xone-dongle",
                operation=operation,
                errno=abs(int(reason[2])),
                since_boot_s=at,
                port=adapter["port"],
            )
            if timing:
                event["timing"] = timing
            events.append(event)
    # Keep the latest failure of each kind even during a burst of receive errors.
    keep = {event["code"]: i for i, event in enumerate(events)}
    indices = set(keep.values())
    for i in reversed(range(len(events))):
        if len(indices) >= 8:
            break
        indices.add(i)
    recent = [events[i] for i in sorted(indices)]
    return recent, (
        "current enumeration matched" if active else "no retained enumeration anchor"
    )


def controller_layers(interface):
    clients = []
    unresolved = 0
    for name in entries(interface):
        if not re.fullmatch(r"gip\d+", name):
            continue
        adapter = interface / name
        for client in entries(adapter, 32):
            if not re.fullmatch(r"gip\d+\.\d+", client):
                continue
            path = adapter / client
            try:
                driver = (path / "driver").resolve(strict=True).name
            except FileNotFoundError:
                unresolved += 1
                continue
            if driver == "xone-gip-gamepad":
                clients.append(path)
    if not clients:
        if unresolved:
            return (
                finding(
                    "unknown",
                    "GIP_CLIENT_UNBOUND",
                    "GIP client present without a resolved driver",
                ),
                finding("unknown", "INPUT_UNVERIFIED", "Gamepad identity unresolved"),
            )
        return (
            finding(
                "healthy", "NO_CONTROLLER_CONNECTED", "No bound GIP gamepads observed"
            ),
            finding("not_applicable", "NO_GAMEPAD", "No connected gamepad to inspect"),
        )
    inputs = 0
    for client in clients:
        root = client / "input"
        if present(root) and any(
            re.fullmatch(r"event\d+", event)
            for slot in entries(root, 32)
            if re.fullmatch(r"input\d+", slot)
            for event in entries(root / slot, 64)
        ):
            inputs += 1
    return (
        finding(
            "healthy", "CONTROLLER_CONNECTED", f"{len(clients)} bound GIP gamepad(s)"
        ),
        finding(
            "healthy" if inputs == len(clients) else "degraded",
            (
                "INPUT_DEVICE_PRESENT"
                if inputs == len(clients)
                else "INPUT_DEVICE_MISSING"
            ),
            f"{inputs} of {len(clients)} gamepads have an event node; activity unverified",
        ),
    )


def initialization(interface: Path) -> Finding | None:
    """Only absence means a legacy interface. Never infer live RF from ready."""
    try:
        state = read(interface / "init_state")
    except FileNotFoundError:
        return None
    except OSError as e:
        return finding(
            "unknown",
            "INIT_UNAVAILABLE",
            "Cannot read adapter initialization state",
            e.errno,
        )
    if state == "ready":
        return finding(
            "unknown",
            "INIT_READY",
            "Driver initialization complete. Wireless input unverified.",
        )
    if state == "error":
        return finding(
            "failed", "INIT_FAILED", "Driver reports adapter initialization failed."
        )
    if state == "pending":
        return finding(
            "unknown", "INIT_PENDING", "Adapter initialization is in progress."
        )
    if state == "stopping":
        return finding(
            "unknown", "INIT_STOPPING", "Adapter initialization is stopping."
        )
    return finding(
        "unknown", "INIT_UNAVAILABLE", "Unrecognized adapter initialization state."
    )


def refresh_result(interface, adapter, started, run):
    """Classify a completed bind without treating a sysfs flag as proof of input."""
    try:
        events, status = kernel_events(adapter, run)
    except OSError:
        events, status = [], "unavailable"
    # journalctl short-monotonic shares the clock used at the bind write.
    # A rebind keeps the USB device number and its earlier failures.
    failure = next(
        (
            event
            for event in reversed(events)
            if event["code"] == "FIRMWARE_INIT_FAILED"
            and event["since_boot_s"] >= started
        ),
        None,
    )
    init = initialization(interface)
    if failure or (init and init["code"] == "INIT_FAILED"):
        reason = (
            f"{failure['operation']} (errno {failure['errno']})"
            if failure
            else "driver initialization failed"
        )
        return {
            "success": False,
            "code": "REFRESH_INIT_FAILED",
            "errno": failure["errno"] if failure else None,
            "error": f"Driver bound, but {reason}. If input fails, unplug and reconnect only the Xbox adapter.",
        }
    if init and init["code"] != "INIT_READY":
        return {
            "success": False,
            "code": "REFRESH_UNCONFIRMED",
            "error": init["evidence"] + " Check adapter health again before retrying.",
        }
    if read(interface / "pairing") not in ("0", "1"):
        return {
            "success": False,
            "code": "REFRESH_UNCONFIRMED",
            "error": "Unexpected pairing status. Check adapter health again.",
        }
    _, inputs = controller_layers(interface)
    if inputs["code"] == "INPUT_DEVICE_MISSING":
        return {
            "success": False,
            "code": "REFRESH_UNCONFIRMED",
            "error": "A controller has no input device yet. Wait and check adapter health again.",
        }
    if inputs["code"] == "INPUT_DEVICE_PRESENT":
        return {
            "success": True,
            "code": "INPUT_DEVICE_PRESENT",
            "message": "Controller input device detected. Verify buttons in Steam.",
        }
    if init:
        message = "Driver initialization completed."
    elif status == "current enumeration matched":
        message = "Driver bound. Radio operation is unverified."
    else:
        message = "Driver bound. Startup logs are unavailable for this device."
    # Preserve the original RPC's binding success flag for older panels.
    return {
        "success": True,
        "code": "DRIVER_BOUND_UNVERIFIED",
        "message": message + " Connect a controller and check input in Steam.",
    }


def inspect_adapter(layers, adapter, dev, firmware, events):
    init_errors = [e for e in events if e["code"] == "FIRMWARE_INIT_FAILED"]
    try:
        fw = "xone_dongle_" + adapter["product"] + ".bin"
        if not any(present(firmware / (fw + ext)) for ext in ("", ".zst", ".xz")):
            layers["firmware"] = finding(
                "failed", "FIRMWARE_MISSING", "Expected adapter firmware file absent"
            )
        elif init_errors:
            latest = init_errors[-1]
            timing = latest.get("timing")
            context = WORKER_ORIGINS[timing["origin"]] if timing else "this enumeration"
            layers["firmware"] = finding(
                "degraded",
                "FIRMWARE_INIT_FAILED",
                f"Firmware file present. Kernel recorded {latest['operation']} during {context}.",
                latest["errno"],
            )
        else:
            layers["firmware"] = finding(
                "unknown",
                "FIRMWARE_PRESENT",
                "Expected file present; successful initialization unverified",
            )
    except OSError as e:
        layers["firmware"] = unknown(e)
    authorized = read(dev / "authorized")
    if authorized == "0":
        layers["configuration"] = finding(
            "failed", "USB_NOT_AUTHORIZED", "USB authorization is off"
        )
        return
    if authorized != "1":
        raise ValueError("unexpected USB authorization")
    config = read(dev / "bConfigurationValue")
    if not config.isdigit() or int(config) == 0:
        layers["configuration"] = finding(
            "degraded", "USB_UNCONFIGURED", "No active USB configuration observed"
        )
        return
    interfaces = [
        x
        for x in entries(dev)
        if re.fullmatch(re.escape(dev.name) + r":" + config + r"\.\d+", x)
    ]
    if len(interfaces) != 1:
        layers["configuration"] = finding(
            "unknown",
            "INTERFACE_AMBIGUOUS",
            f"{len(interfaces)} matching USB interfaces",
        )
        return
    interface = dev / interfaces[0]
    layers["configuration"] = finding(
        "healthy", "USB_CONFIGURED", f"Authorized interface {interface.name}"
    )
    try:
        driver = (interface / "driver").resolve(strict=True).name
    except FileNotFoundError:
        layers["binding"] = finding(
            "degraded", "UNBOUND", "USB interface has no resolved driver"
        )
        return
    if driver != "xone-dongle":
        layers["binding"] = finding(
            "degraded", "OTHER_DRIVER_BOUND", "USB interface is bound to another driver"
        )
        return
    layers["binding"] = finding(
        "healthy", "DRIVER_BOUND", "USB interface bound to xone-dongle"
    )
    init = initialization(interface)
    if init is not None and init["code"] != "INIT_READY":
        layers["radio"] = init
    else:
        try:
            mode = read(interface / "pairing")
            layers["radio"] = init or finding(
                "unknown",
                "RADIO_UNVERIFIED",
                "Pairing attribute readable; radio operation unverified",
            )
            if mode not in ("0", "1"):
                layers["radio"] = finding(
                    "unknown", "RADIO_UNVERIFIED", "Unrecognized pairing status"
                )
        except OSError as e:
            layers["radio"] = (
                finding(
                    "failed",
                    "USB_PROTOCOL_ERROR",
                    "Passive pairing-status read failed",
                    e.errno,
                )
                if e.errno in (errno.EPROTO, errno.EREMOTEIO)
                else unknown(e)
            )
    try:
        layers["controllers"], layers["input"] = controller_layers(interface)
    except OSError as e:
        layers["controllers"] = layers["input"] = unknown(e)
    if (interface / "driver").resolve(strict=True).name != driver:
        raise FileNotFoundError(errno.ESTALE, "binding changed")


def collect(root=Path("/"), commit=None, run=command) -> Snapshot:
    start = time.monotonic()
    kernel = os.uname().release
    bus = root / "sys/bus/usb/devices"
    module_path = root / "sys/module/xone_dongle"
    driver = loaded_driver(module_path)
    topology = None
    layers = {
        k: finding("unknown", "STATUS_UNKNOWN", "No device-specific evidence")
        for k in LAYERS
    }
    layers["steam_input"] = finding(
        "unknown", "STEAM_INPUT_UNVERIFIED", "Requires observation in Gaming Mode"
    )
    try:
        boot = str(uuid.UUID(read(root / "proc/sys/kernel/random/boot_id")))
    except (OSError, ValueError):
        boot = None
    try:
        layers["installation"] = installation(kernel, run)
    except OSError as e:
        layers["installation"] = unknown(e)
    try:
        (root / "sys/module").stat()
        loaded = present(root / "sys/module/xone_dongle")
        layers["module"] = finding(
            "healthy" if loaded else "degraded",
            "DRIVER_LOADED" if loaded else "DRIVER_NOT_LOADED",
            (
                "xone_dongle present in sysfs"
                if loaded
                else "xone_dongle absent from sysfs"
            ),
        )
    except OSError as e:
        layers["module"] = unknown(e)
    adapters, events = [], []
    log_status = "no unique adapter"
    try:
        adapters = inventory(bus)
        if not adapters:
            layers["usb"] = finding(
                "degraded",
                "ADAPTER_ABSENT",
                "No supported Xbox Wireless Adapter enumerated",
            )
        elif len(adapters) > 1:
            layers["usb"] = finding(
                "degraded",
                "ADAPTER_AMBIGUOUS",
                f"{len(adapters)} supported adapters enumerated",
            )
        else:
            a = adapters[0]
            topology = usb_topology(bus, a)
            layers["usb"] = finding(
                "healthy",
                "ADAPTER_PRESENT",
                f"045e:{a['product']} at {a['port']} device {a['device']}",
            )
            try:
                events, log_status = kernel_events(a, run)
            except OSError as e:
                log_status = f"unavailable (errno {e.errno})"
            try:
                inspect_adapter(
                    layers, a, bus / a["port"], root / "usr/lib/firmware", events
                )
            except FileNotFoundError:
                raise
            except (OSError, ValueError) as e:
                layers["configuration"] = unknown(e)
        if topology is not None and topology != usb_topology(bus, adapters[0]):
            raise FileNotFoundError(errno.ESTALE, "hub path changed")
        if adapters != inventory(bus):
            raise FileNotFoundError(errno.ESTALE, "enumeration changed")
    except (OSError, ValueError) as e:
        topology = None
        adapters, events = [], []
        log_status = "identity unavailable"
        for k in (
            "usb",
            "configuration",
            "binding",
            "firmware",
            "radio",
            "controllers",
            "input",
        ):
            layers[k] = finding(
                "unknown",
                (
                    "STALE_OBSERVATION"
                    if isinstance(e, FileNotFoundError)
                    else "STATUS_UNKNOWN"
                ),
                "USB enumeration incomplete or changed during collection",
                getattr(e, "errno", None),
            )
    if driver != loaded_driver(module_path):
        driver = None
        for key in ("module", "binding", "firmware", "radio", "controllers", "input"):
            layers[key] = finding(
                "unknown",
                "STALE_OBSERVATION",
                "Loaded module changed during collection",
            )
        events = []
        log_status = "driver identity changed"
    action = "Check controller input in Gaming Mode when a controller is available."
    if layers["module"]["code"] == "STALE_OBSERVATION":
        action = "Wait for the driver to settle and collect another snapshot."
    elif layers["usb"]["code"] == "ADAPTER_ABSENT":
        action = (
            "If plugged in, reconnect only the Xbox adapter. Leave the dock connected."
        )
    elif layers["usb"]["code"] != "ADAPTER_PRESENT":
        action = "Check the adapter connection and collect another snapshot."
    elif layers["radio"]["code"] in (
        "INIT_PENDING",
        "INIT_STOPPING",
        "INIT_UNAVAILABLE",
    ):
        action = "Wait and check adapter initialization again before pairing."
    elif any(v["status"] in ("failed", "degraded") for v in layers.values()):
        action = "Compare this snapshot with a later capture and inspect the affected layer before recovery."
    elif any(e["code"] == "DONGLE_RESUME_FAILED" for e in events):
        action = "A wake error was recorded. Check controller input in Steam and compare captures before and after wake."
    elif any(e["code"] == "DONGLE_RECEIVE_ERROR" for e in events):
        action = "Check individual button presses in Steam's input test. Run the health check again if an input skips or repeats."
    return dict(
        schema_version=1,
        snapshot_id=uuid.uuid4().hex,
        timestamp=timestamp(),
        duration_ms=round((time.monotonic() - start) * 1000),
        boot_id=boot,
        kernel=kernel,
        plugin_commit=commit,
        loaded_driver=driver,
        usb_topology=topology,
        adapters=adapters,
        layers=layers,
        kernel_events=events,
        kernel_log_status=log_status,
        next_action=action,
    )


def history(directory=STORE):
    """Return only complete bounded records, oldest first."""
    records = []
    for name in ("previous.jsonl", "current.jsonl"):
        try:
            with (directory / name).open("rb") as f:
                data = f.read(CHUNK + 1)
        except FileNotFoundError:
            continue
        if len(data) > CHUNK:
            continue
        for line in data.splitlines():
            try:
                event = json.loads(line)
                if isinstance(event, dict) and event.get("schema_version") == 1:
                    records.append(event)
            except (UnicodeError, ValueError):
                continue
    return records


class Recorder:
    """Single writer on Decky's event loop, serialized by the plugin lock."""

    def __init__(self, directory=STORE):
        self.directory = directory
        self.last_signature = None

    def append(self, snapshot, action, stage, operation_id=None, outcome=None):
        state = {
            k: (v["status"], v["code"], v["evidence"], v["errno"])
            for k, v in snapshot["layers"].items()
        }
        signature = (
            snapshot["boot_id"],
            snapshot["adapters"],
            snapshot.get("loaded_driver"),
            snapshot.get("usb_topology"),
            state,
            snapshot["kernel_events"],
        )
        if action == "observe" and signature == self.last_signature:
            return
        event = dict(
            schema_version=1,
            action=action,
            stage=stage,
            operation_id=operation_id,
            outcome=outcome,
            snapshot=snapshot,
        )
        data = json.dumps(event, separators=(",", ":")).encode() + b"\n"
        if len(data) > CHUNK:
            raise ValueError("diagnostic record exceeds limit")
        self.directory.mkdir(mode=0o700, exist_ok=True)
        s = self.directory.lstat()
        if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.geteuid() or s.st_mode & 0o077:
            raise PermissionError("unsafe diagnostic directory")
        import fcntl

        directory_fd = os.open(self.directory, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(directory_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            current = self.directory / "current.jsonl"
            if current.exists() and current.stat().st_size + len(data) > CHUNK:
                current.replace(self.directory / "previous.jsonl")
            fd = os.open(
                current, os.O_APPEND | os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600
            )
            with os.fdopen(fd, "ab") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        self.last_signature = signature


def text_report(report):
    s = report["snapshot"]
    rows = [
        f"Xone diagnostics v1 | {s['timestamp']} | kernel {s['kernel']}",
        f"Boot {s['boot_id']} | commit {s['plugin_commit']} | collection {s['duration_ms']} ms",
    ]
    if driver := s.get("loaded_driver"):
        rows.append(
            f"Loaded xone_dongle | srcversion {driver['srcversion'] or 'unknown'} | build ID {driver['build_id'] or 'unknown'}"
        )
    if topology := s.get("usb_topology"):
        chain = [
            f"{h['port']} ({h['vendor']}:{h['product']})" for h in topology["hubs"]
        ]
        rows.append("USB path | " + " -> ".join(chain + [topology["port"]]))
    for layer, v in s["layers"].items():
        number = f" (errno {v['errno']})" if v["errno"] is not None else ""
        rows.append(f"{layer}: {v['status']} / {v['code']} — {v['evidence']}{number}")
    rows.append("Kernel log: " + s["kernel_log_status"])
    for event in s["kernel_events"]:
        rows.append(
            f"Kernel +{event['since_boot_s']}s: {event['code']} / errno {event['errno']} at {event['port']}"
        )
        if event["code"] == "DONGLE_RESUME_FAILED":
            rows.append(
                f"Normal resume failed while {event['operation']} after {event['resume_ms']} ms"
            )
        if timing := event.get("timing"):
            row = (
                f"{WORKER_ORIGINS[timing['origin']]} / {event['operation']} / "
                f"queued {timing['queue_ms']} ms / worker {timing['worker_ms']} ms"
            )
            if "radio_ms" in timing:
                row += f" (includes radio {timing['radio_ms']} ms)"
            rows.append(row)
    rows.append(s["next_action"])
    for e in report.get("history", []):
        old = e["snapshot"]
        codes = ", ".join(
            v["code"]
            for v in old["layers"].values()
            if v["status"] in ("failed", "degraded")
        )
        rows.append(
            f"{old['timestamp']} {e['action']} {e['stage']} {e['operation_id'] or ''} {e['outcome'] or ''} {codes}"
        )
    if "history_error" in report:
        rows.append("History unavailable: " + report["history_error"])
    return "\n".join(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--format", choices=("json", "text"), default="json")
    parser.add_argument(
        "--history",
        action="store_true",
        help="include bounded device-local history if readable",
    )
    parser.add_argument(
        "--plugin-dir",
        type=Path,
        default=Path("/home/deck/homebrew/plugins/Xone Driver Manager"),
    )
    args = parser.parse_args()
    try:
        with (args.plugin_dir / "package.json").open("rb") as f:
            commit = json.loads(f.read(8192)).get("xoneBuildCommit")
    except (OSError, ValueError, AttributeError):
        commit = None
    report = dict(
        schema_version=1,
        snapshot=collect(
            commit=(
                commit
                if isinstance(commit, str) and re.fullmatch("[0-9a-f]{40}", commit)
                else None
            )
        ),
    )
    if args.history:
        try:
            report["history"] = history()
        except OSError as e:
            report["history_error"] = f"read failed (errno {e.errno})"
    print(
        text_report(report)
        if args.format == "text"
        else json.dumps(report, separators=(",", ":"))
    )


if __name__ == "__main__":
    main()
