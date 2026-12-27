import os
import asyncio
import subprocess
import glob
import json
import hashlib
import shutil
import zipfile
import ctypes
import struct
import errno
import re
import select
import functools
import runpy
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
import decky

_diagnostic_script = Path(__file__).resolve().parent / "scripts/xone_diagnostics.py"
if not _diagnostic_script.is_file():
    _diagnostic_script = (
        Path(__file__).resolve().parent / "defaults/scripts/xone_diagnostics.py"
    )
diagnostics = SimpleNamespace(**runpy.run_path(str(_diagnostic_script)))
runtime = SimpleNamespace(
    **runpy.run_path(str(_diagnostic_script.with_name("xone_runtime.py")))
)
maintenance = SimpleNamespace(
    **runpy.run_path(str(_diagnostic_script.with_name("xone_maintenance.py")))
)

# Constants
DONGLE_PAIRING_GLOB = "/sys/bus/usb/drivers/xone-dongle/*/pairing"
USB_DEVICE_GLOB = "/sys/bus/usb/devices/*/idVendor"
XONE_DONGLE_PRODUCTS = diagnostics.PRODUCTS
XONE_DRIVER_BIND = "/sys/bus/usb/drivers/xone-dongle/bind"
XONE_DRIVER_UNBIND = "/sys/bus/usb/drivers/xone-dongle/unbind"
# A failed firmware load on the Deck surfaced 5.137 seconds after binding.
LEGACY_SETTLE_SECONDS = 7
REFRESH_TIMEOUT_SECONDS = 35
INPUT_SILENT_SECONDS = 15
# xone drops slots that never start a handshake after 30 seconds; anything
# clientless for longer is held by the adapter until the driver is rebound.
STUCK_SLOT_SECONDS = 45
ADAPTER_RESET_TIMEOUT_SECONDS = 15
# Device events trigger their own samples; the timer only fills quiet gaps.
DIAGNOSTIC_SAMPLE_SECONDS = 900
SHORT_CONNECTION_SECONDS = 30

MAINTENANCE_ENV = {
    "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
    "LC_ALL": "C",
    "HOME": "/root",
}


def packaged_metadata() -> dict:
    try:
        with open(os.path.join(os.path.dirname(__file__), "package.json")) as file:
            metadata = json.load(file)
            return metadata if isinstance(metadata, dict) else {}
    except (OSError, ValueError):
        return {}


def development_updates_disabled() -> bool:
    return packaged_metadata().get("xoneUpdateChannel") != "upstream"


class FFEnvelope(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_uint16)
        for name in ("attack_length", "attack_level", "fade_length", "fade_level")
    ]


class FFPeriodic(ctypes.Structure):
    _fields_ = [
        ("waveform", ctypes.c_uint16),
        ("period", ctypes.c_uint16),
        ("magnitude", ctypes.c_int16),
        ("offset", ctypes.c_int16),
        ("phase", ctypes.c_uint16),
        ("envelope", FFEnvelope),
        ("custom_len", ctypes.c_uint32),
        ("custom_data", ctypes.POINTER(ctypes.c_int16)),
    ]


class FFCondition(ctypes.Structure):
    _fields_ = [
        ("right_saturation", ctypes.c_uint16),
        ("left_saturation", ctypes.c_uint16),
        ("right_coeff", ctypes.c_int16),
        ("left_coeff", ctypes.c_int16),
        ("deadband", ctypes.c_uint16),
        ("center", ctypes.c_int16),
    ]


class FFRumble(ctypes.Structure):
    _fields_ = [
        ("strong_magnitude", ctypes.c_uint16),
        ("weak_magnitude", ctypes.c_uint16),
    ]


class FFUnion(ctypes.Union):
    _fields_ = [
        ("periodic", FFPeriodic),
        ("condition", FFCondition * 2),
        ("rumble", FFRumble),
    ]


class FFEffect(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint16),
        ("id", ctypes.c_int16),
        ("direction", ctypes.c_uint16),
        ("trigger_button", ctypes.c_uint16),
        ("trigger_interval", ctypes.c_uint16),
        ("replay_length", ctypes.c_uint16),
        ("replay_delay", ctypes.c_uint16),
        ("effect", FFUnion),
    ]


def _read_optional(path: str) -> str:
    try:
        with open(path, "r") as f:
            return f.read().strip() or "Unknown"
    except FileNotFoundError:
        return "Unknown"


def _wireless_gamepads() -> tuple:
    """Find gamepad clients underneath xone dongle interfaces."""
    pairing_paths = glob.glob(DONGLE_PAIRING_GLOB)
    clients = []
    for pairing_path in sorted(pairing_paths):
        interface = os.path.realpath(os.path.dirname(pairing_path))
        for client in sorted(glob.glob(os.path.join(interface, "gip*", "gip*.*"))):
            driver = os.path.realpath(os.path.join(client, "driver"))
            if os.path.basename(driver) == "xone-gip-gamepad":
                clients.append(client)
    return bool(pairing_paths), clients


def _empty_wireless_slots() -> list:
    """Find xone wireless slots (gipN adapters) that hold no GIP client."""
    empty = []
    for pairing_path in sorted(glob.glob(DONGLE_PAIRING_GLOB)):
        interface = os.path.realpath(os.path.dirname(pairing_path))
        for adapter in sorted(glob.glob(os.path.join(interface, "gip*"))):
            if re.fullmatch(r"gip\d+", os.path.basename(adapter)) and not glob.glob(
                os.path.join(adapter, "gip*.*")
            ):
                empty.append(adapter)
    return empty


def _wireless_clients_idle(status: str) -> bool:
    # xone publishes a slot before association increments the active count.
    lines = status.splitlines()
    if not lines or lines[0] != "Active clients: 0":
        return False
    if len(lines) == 1:
        return True
    # With a slot table, require all 16 entries, in order, with no markers.
    return lines[1:] == [f"[{i:02}]\t[{i+8:02}]" for i in range(8)]


def _dongle_usb_devices() -> list:
    devices = []
    for vendor_path in glob.glob(USB_DEVICE_GLOB):
        try:
            with open(vendor_path, "r") as f:
                vendor = f.read().strip().lower()
            if vendor != "045e":
                continue
            with open(
                os.path.join(os.path.dirname(vendor_path), "idProduct"), "r"
            ) as f:
                product = f.read().strip().lower()
            if product in XONE_DONGLE_PRODUCTS:
                devices.append(os.path.dirname(vendor_path))
        except FileNotFoundError:
            continue
    return devices


def _usb_device_identity(device: str) -> tuple:
    info = os.stat(device)
    with open(os.path.join(device, "busnum"), "r") as f:
        bus = f.read().strip()
    with open(os.path.join(device, "devnum"), "r") as f:
        number = f.read().strip()
    if not bus.isdigit() or not number.isdigit():
        raise ValueError("Invalid USB device identity")
    return info.st_dev, info.st_ino, bus, number


def _pairing_blocker(interface: str) -> str | None:
    init = diagnostics.initialization(Path(interface))
    if init is not None and init["code"] != "INIT_READY":
        return init["evidence"]
    return None


def _pairing_target():
    paths = glob.glob(DONGLE_PAIRING_GLOB)
    if not paths:
        raise ValueError(_dongle_unavailable_message())
    devices = _dongle_usb_devices()
    if len(paths) != 1 or len(devices) != 1:
        raise ValueError("Pairing requires exactly one identified wireless adapter.")
    interface = os.path.realpath(os.path.dirname(paths[0]))
    device = os.path.realpath(devices[0])
    if (
        os.path.dirname(interface) != device
        or not re.fullmatch(
            re.escape(os.path.basename(device)) + r":\d+\.\d+",
            os.path.basename(interface),
        )
        or os.path.realpath(os.path.join(interface, "driver"))
        != os.path.realpath(os.path.dirname(XONE_DRIVER_BIND))
    ):
        raise ValueError("Pairing interface identity or driver changed.")
    if blocker := _pairing_blocker(interface):
        raise ValueError(blocker)
    return os.path.join(interface, "pairing"), _usb_device_identity(device)


def _dongle_unavailable_message() -> str:
    try:
        if _dongle_usb_devices():
            return (
                "Xbox wireless adapter detected by USB, but the xone driver is not "
                "reporting it. Reconnect the adapter or try another USB port; if "
                "it remains unavailable, check the driver and kernel logs."
            )
    except OSError as e:
        decky.logger.error(f"Could not inspect USB devices: {e}")
    return (
        "No xone wireless adapter is available. Unplug and reconnect the Xbox adapter "
        "itself or try another USB port; a lit adapter does not mean Linux detected it."
    )


def _pairing_error(error: OSError) -> str:
    if error.errno in {errno.EPROTO, errno.EREMOTEIO}:
        return (
            f"Xbox adapter communication error (errno {error.errno}). "
            "Unplug and reconnect the Xbox adapter itself, then try pairing again. "
            "Other USB devices can stay connected."
        )
    return str(error)


def get_clean_env():
    """Get a clean environment for subprocess calls.

    Decky's environment can have LD_LIBRARY_PATH/LD_PRELOAD that conflict
    with system binaries like bash/readline. We need to clean these.
    """
    env = os.environ.copy()
    # Add common binary paths
    env["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin:" + env.get("PATH", "")
    # Remove library overrides that can cause conflicts
    env.pop("LD_LIBRARY_PATH", None)
    env.pop("LD_PRELOAD", None)
    return env


def observed_operation(method):
    @functools.wraps(method)
    async def wrapped(self, *args, **kwargs):
        if getattr(self, "_closing", False):
            return {
                "success": False,
                "code": "PLUGIN_UNLOADING",
                "error": "Plugin is unloading.",
            }
        task = getattr(self, "_mutation", None)
        if task is not None and not task.done():
            return {
                "success": False,
                "code": "OPERATION_BUSY",
                "error": "A device operation is already in progress.",
                "operation_id": self._operation["id"],
            }
        lock = None
        if getattr(self, "_state_dir", None) is not None:
            try:
                lock = runtime.mutation_lock(self._state_dir)
            except OSError as e:
                return {
                    "success": False,
                    "code": (
                        "OPERATION_BUSY"
                        if isinstance(e, BlockingIOError)
                        else "OPERATION_LOCK_FAILED"
                    ),
                    "error": "Another device operation is active or its lock is unavailable.",
                    "errno": e.errno,
                }
        state = dict(
            id=uuid.uuid4().hex,
            action=method.__name__,
            stage="preflight",
            started=diagnostics.timestamp(),
            finished=None,
        )
        self._operation = state
        self._mutation_fd = lock
        self._mutation = asyncio.create_task(
            self._execute_operation(method, args, kwargs, state)
        )
        return await asyncio.shield(self._mutation)

    return wrapped


class Plugin:
    """Xone Driver Manager Decky Plugin"""

    async def _main(self):
        """Called when the plugin loads"""
        self.loop = asyncio.get_event_loop()
        commit = packaged_metadata().get("xoneBuildCommit", "")
        suffix = (
            f" ({commit})"
            if isinstance(commit, str) and re.fullmatch(r"[a-f0-9]{40}", commit)
            else ""
        )
        decky.logger.info(f"Xone Driver Manager loaded{suffix}")
        self._diagnostic_recorder = diagnostics.Recorder()
        self._state_dir = self._diagnostic_recorder.directory
        self._closing = False
        self._diagnostic_lock = asyncio.Lock()
        self._diagnostic_wakeup = asyncio.Event()
        self._lifecycle_hints = set()
        self._sleep_offset = runtime.sleep_offset()
        try:
            self._uevents = runtime.watch_uevents(
                self.loop, XONE_DONGLE_PRODUCTS, self._on_device_event
            )
        except (OSError, AttributeError, NotImplementedError):
            self._uevents = None
        self._diagnostic_fault = None
        self._last_diagnostic_fault = None
        self._controller_inputs = {}
        self._controller_input_fds = {}
        self._controller_input_task = asyncio.create_task(
            self._monitor_controller_inputs()
        )
        self._diagnostic_task = asyncio.create_task(self._observe_changes())

        # Check for SteamOS updates on startup
        await self._check_kernel_mismatch()

    async def _unload(self):
        """Called when the plugin unloads; Decky kills plugins still running after 5 s.

        Decky's socket listener can spin without yielding once the loader
        disconnects, so cleanup must finish without suspending.
        """
        self._closing = True
        sock = getattr(self, "_uevents", None)
        if sock is not None:
            self.loop.remove_reader(sock.fileno())
            sock.close()
            self._uevents = None
        mutation = getattr(self, "_mutation", None)
        if mutation is not None and not mutation.done():
            await asyncio.shield(mutation)
        for name in ("_controller_input_task", "_diagnostic_task"):
            task = getattr(self, name, None)
            if task is not None:
                task.cancel()
        # Python joins executor threads at exit, so a probe left running would
        # keep the process alive until Decky's SIGKILL.
        diagnostics.stop_commands()
        for fd in getattr(self, "_controller_input_fds", {}).values():
            os.close(fd)
        self._controller_input_fds = {}
        decky.logger.info("Xone Driver Manager unloaded")

    def _track_stuck_slots(self) -> list:
        """Return wireless slots that have stayed clientless past xone's own reaper."""
        now = time.monotonic()
        seen = getattr(self, "_empty_slots", {})
        current = {}
        for adapter in _empty_wireless_slots():
            try:
                key = (adapter, os.stat(adapter).st_ino)
            except FileNotFoundError:
                continue
            current[key] = seen.get(key, now)
        self._empty_slots = current
        return sorted(
            os.path.basename(adapter)
            for (adapter, _), since in current.items()
            if now - since >= STUCK_SLOT_SECONDS
        )

    async def _monitor_controller_inputs(self):
        """Passively observe real input without depending on panel interactions."""
        while True:
            try:
                self._track_stuck_slots()
                _, clients = _wireless_gamepads()
                observed = set()
                for client in clients:
                    client_id = os.path.basename(client)
                    events = sorted(
                        glob.glob(os.path.join(client, "input", "input*", "event*"))
                    )
                    if not events:
                        continue
                    event = events[0]
                    event_name = os.path.basename(event)
                    if (
                        not event_name.startswith("event")
                        or not event_name[5:].isdigit()
                    ):
                        continue
                    observed.add(client_id)
                    device_number = _read_optional(os.path.join(event, "dev"))
                    current = self._controller_input_fds.get(client_id)
                    state = self._controller_inputs.get(client_id)
                    if (
                        current is None
                        or state is None
                        or state["device_number"] != device_number
                    ):
                        if current is not None:
                            self._forget_controller(client_id)
                        fd = os.open(
                            os.path.join("/dev/input", event_name),
                            os.O_RDONLY | os.O_NONBLOCK,
                        )
                        self._controller_input_fds[client_id] = fd
                        self._controller_inputs[client_id] = {
                            "device_number": device_number,
                            "connected_at": time.monotonic(),
                            "input_seen": False,
                            "last_input_at": None,
                        }

                for client_id in set(self._controller_input_fds) - observed:
                    self._forget_controller(client_id)

                fds = list(self._controller_input_fds.values())
                if not fds:
                    await asyncio.sleep(0.5)
                    continue
                readable, _, _ = await asyncio.to_thread(
                    select.select, fds, [], [], 0.5
                )
                fd_to_client = {
                    fd: client_id
                    for client_id, fd in self._controller_input_fds.items()
                }
                for fd in readable:
                    client_id = fd_to_client.get(fd)
                    if client_id is None:
                        continue
                    try:
                        while True:
                            data = os.read(fd, 24 * 64)
                            if not data:
                                break
                            for offset in range(0, len(data) - 23, 24):
                                _, _, event_type, code, value = struct.unpack_from(
                                    "@llHHi", data, offset
                                )
                                if event_type in (1, 2, 3) and (
                                    event_type != 2 or value != 0
                                ):
                                    state = self._controller_inputs[client_id]
                                    state["input_seen"] = True
                                    state["last_input_at"] = time.monotonic()
                    except BlockingIOError:
                        pass
                    except OSError as e:
                        if e.errno != errno.ENODEV:
                            raise
                        self._forget_controller(client_id)
            except asyncio.CancelledError:
                raise
            except OSError as e:
                decky.logger.warning(
                    f"Controller input monitoring unavailable (errno {e.errno})"
                )
                await asyncio.sleep(2)

    def _forget_controller(self, client_id):
        os.close(self._controller_input_fds.pop(client_id))
        state = self._controller_inputs.pop(client_id, None)
        if state is None:
            return
        # Kernel logs only record connections; short drops need this line.
        connected_for = time.monotonic() - state["connected_at"]
        if connected_for < SHORT_CONNECTION_SECONDS:
            decky.logger.info(
                f"Controller {client_id} disconnected after {connected_for:.1f} s"
                f" (input {'seen' if state['input_seen'] else 'not seen'})"
            )

    async def _observe_changes(self):
        await self._observe("plugin", "load")
        while True:
            try:
                await asyncio.wait_for(
                    self._diagnostic_wakeup.wait(), timeout=DIAGNOSTIC_SAMPLE_SECONDS
                )
            except asyncio.TimeoutError:
                pass
            if self._lifecycle_hints:
                await asyncio.sleep(2)
            self._diagnostic_wakeup.clear()
            hints = sorted(self._lifecycle_hints)
            self._lifecycle_hints.clear()
            offset = runtime.sleep_offset()
            if offset - self._sleep_offset > 1:
                hints.append("resume_observed")
                self._invalidate_recovery()
            self._sleep_offset = offset
            fault, self._diagnostic_fault = self._diagnostic_fault, None
            if fault:
                await self._observe("pairing_status", "error", outcome=fault)
            if hints:
                await self._observe("lifecycle", "reconcile", outcome={"events": hints})
                self._lifecycle_revision = uuid.uuid4().hex
            elif not fault:
                await self._observe("observe", "sample")

    def _on_device_event(self, event):
        self._lifecycle_hints.add(event)
        self._diagnostic_wakeup.set()

    def _invalidate_recovery(self):
        self._recovery_interface = None
        self._recovery_identity = None
        self._recovery_error = None
        self._last_diagnostic_fault = None

    async def _observe(self, action, stage, operation=None, outcome=None):
        try:
            return await asyncio.wait_for(
                self._capture_diagnostics(action, stage, operation, outcome), timeout=12
            )
        except asyncio.TimeoutError:
            return {"error": "Diagnostic request timed out"}

    async def _capture_diagnostics(self, action, stage, operation, outcome):
        async with self._diagnostic_lock:
            started = time.monotonic()
            try:
                rc, raw = await asyncio.to_thread(
                    diagnostics.command,
                    [
                        "/usr/bin/python3",
                        "-I",
                        "-B",
                        str(_diagnostic_script),
                        "--plugin-dir",
                        str(Path(__file__).resolve().parent),
                    ],
                    9,
                    32768,
                )
                if rc:
                    raise ValueError(f"collector exited {rc}")
                snapshot = json.loads(raw)["snapshot"]
            except (OSError, ValueError, KeyError) as e:
                decky.logger.warning(
                    f"Diagnostic collection unavailable ({type(e).__name__})"
                )
                snapshot = diagnostics.failed_snapshot(
                    packaged_metadata().get("xoneBuildCommit"),
                    round((time.monotonic() - started) * 1000),
                    getattr(e, "errno", None),
                )
            report = {"snapshot": snapshot, "schema_version": 1}
            snapshot["operation"] = await self.get_operation_status()
            try:
                await asyncio.to_thread(
                    self._diagnostic_recorder.append,
                    snapshot,
                    action,
                    stage,
                    operation,
                    outcome,
                )
            except (OSError, ValueError) as e:
                report["history_error"] = (
                    f"Diagnostic history unavailable ({type(e).__name__})"
                )
            return report

    async def get_health_snapshot(self) -> dict:
        return await self._observe("observe", "sample")

    async def export_diagnostics(self, format: str = "json") -> dict:
        if format not in ("json", "text"):
            return {"error": "Choose json or text"}
        report = await self.get_health_snapshot()
        if "snapshot" not in report:
            return report
        try:
            async with self._diagnostic_lock:
                report["history"] = await asyncio.to_thread(
                    diagnostics.history, self._diagnostic_recorder.directory
                )
        except OSError as e:
            report["history_error"] = f"History read failed (errno {e.errno})"
        if format == "json":
            return {
                "format": format,
                "content": json.dumps(report, separators=(",", ":")),
            }
        return {
            "format": format,
            "snapshot": report["snapshot"],
            "history_error": report.get("history_error"),
            "recent_events": [
                {
                    "timestamp": event["snapshot"]["timestamp"],
                    "action": event["action"],
                    "stage": event["stage"],
                    "status": (event.get("outcome") or {}).get("status"),
                    "events": (event.get("outcome") or {}).get("events", []),
                    "usb": event["snapshot"]["layers"]["usb"]["code"],
                    "controllers": event["snapshot"]["layers"]["controllers"]["code"],
                }
                for event in reversed(report.get("history", [])[-6:])
            ],
            "content": diagnostics.text_report(report),
        }

    async def _uninstall(self):
        """Called when plugin is uninstalled"""
        decky.logger.info("Xone Driver Manager uninstalled")

    # =========================================================================
    # Status Methods
    # =========================================================================

    async def get_install_status(self) -> dict:
        """Check if xone and xpad-noone drivers are installed"""
        # Read version from plugin.json first - this is unrelated to dkms/driver
        # state and must stay correct even if dkms is missing (e.g. wiped by a
        # SteamOS update), otherwise check_for_updates() sees a fake "0.0.0" and
        # shows a false "Update Available" banner tied to driver status.
        plugin_dir = os.environ.get(
            "DECKY_PLUGIN_DIR", os.path.dirname(os.path.abspath(__file__))
        )
        version = "0.0.0"
        try:
            plugin_json_path = os.path.join(plugin_dir, "plugin.json")
            if os.path.exists(plugin_json_path):
                with open(plugin_json_path, "r") as f:
                    version = json.load(f).get("version", "0.0.0")
        except Exception as e:
            decky.logger.error(f"Error reading plugin version: {e}")

        xone_installed = False
        xpad_installed = False
        driver_version = None
        error = None
        try:
            env = get_clean_env()

            current_kernel = os.uname().release
            xone_result = await runtime.run(
                ["dkms", "status", "-m", "xone", "-k", current_kernel],
                timeout=5,
                env=env,
            )
            xpad_result = await runtime.run(
                ["dkms", "status", "-m", "xpad-noone", "-k", current_kernel],
                timeout=5,
                env=env,
            )

            for result in (xone_result, xpad_result):
                if result.returncode != 0:
                    raise RuntimeError(result.stderr.strip() or "dkms status failed")

            # Log the results for debugging
            decky.logger.info(
                f"dkms status xone: stdout='{xone_result.stdout.strip()}' stderr='{xone_result.stderr.strip()}' rc={xone_result.returncode}"
            )
            decky.logger.info(
                f"dkms status xpad-noone: stdout='{xpad_result.stdout.strip()}' stderr='{xpad_result.stderr.strip()}' rc={xpad_result.returncode}"
            )

            def installed_version(name, output):
                if not output.strip():
                    return None
                match = re.fullmatch(
                    rf"{re.escape(name)}/([^,\s]+), {re.escape(current_kernel)}, x86_64: installed",
                    output.strip(),
                )
                if not match:
                    raise ValueError(
                        f"Unexpected DKMS status for {name}. Inspect before maintenance."
                    )
                return match[1]

            driver_version = installed_version("xone", xone_result.stdout)
            xone_installed = driver_version is not None
            xpad_installed = (
                installed_version("xpad-noone", xpad_result.stdout) is not None
            )

            decky.logger.info(
                f"Install status: xone={xone_installed}, xpad={xpad_installed}"
            )
        except Exception as e:
            decky.logger.error(f"Error checking dkms status: {e}")
            error = str(e)

        result = {
            "xone_installed": xone_installed,
            "xpad_installed": xpad_installed,
            "fully_installed": xone_installed and xpad_installed,
            "version": version,
            "driver_version": driver_version,
            "target_driver_version": maintenance.VERSIONS["xone"],
            "driver_update_available": xone_installed
            and driver_version != maintenance.VERSIONS["xone"],
            "rollback_available": os.path.exists(
                "/var/lib/xone-decky-maintenance/rollback.json"
            ),
            "update_channel": (
                "development" if development_updates_disabled() else "upstream"
            ),
        }
        if error:
            result["error"] = error
        return result

    def _calculate_hash(self, file_path: str) -> str:
        """Calculate SHA256 hash of a file"""
        sha256_hash = hashlib.sha256()
        with open(file_path, "rb") as f:
            # Read in 4KB chunks
            for byte_block in iter(lambda: f.read(4096), b""):
                sha256_hash.update(byte_block)
        return sha256_hash.hexdigest()

    def _get_checksum_file(self) -> str:
        """Get path to the checksums file"""
        settings_dir = os.environ.get("DECKY_PLUGIN_SETTINGS_DIR", "/tmp")
        return os.path.join(settings_dir, "checksums.json")

    def _save_checksum(self, version: str, hash_val: str):
        """Save checksum for a specific version"""
        try:
            checksum_file = self._get_checksum_file()
            data = {}
            if os.path.exists(checksum_file):
                with open(checksum_file, "r") as f:
                    data = json.load(f)

            data[version] = hash_val
            with open(checksum_file, "w") as f:
                json.dump(data, f)
        except Exception as e:
            decky.logger.error(f"Error saving checksum: {e}")

    def _verify_checksum(self, version: str, file_path: str) -> bool:
        """Verify file checksum against saved value"""
        try:
            checksum_file = self._get_checksum_file()
            if not os.path.exists(checksum_file):
                return False

            with open(checksum_file, "r") as f:
                data = json.load(f)

            saved_hash = data.get(version)
            if not saved_hash:
                return False

            current_hash = self._calculate_hash(file_path)
            return current_hash == saved_hash
        except Exception as e:
            decky.logger.error(f"Error verifying checksum: {e}")
            return False

    def parse_version(self, version_str: str):
        """Parse version string into a comparison-ready tuple."""
        import re

        # Remove leading 'v' and split by dot
        version_str = version_str.lstrip("v").split("-")[0]  # Ignore suffixes for now
        parts = []
        for p in re.split(r"(\d+)", version_str):
            if p.isdigit():
                parts.append(int(p))
            elif p:
                parts.append(p)
        return tuple(parts)

    async def check_for_updates(self) -> dict:
        """Check for updates on GitHub"""
        if development_updates_disabled():
            return {"update_available": False}
        try:
            # Read current version
            status = await self.get_install_status()
            current_version_str = status.get("version", "0.0.0")

            # Fetch latest release from GitHub
            # Use curl to avoid SSL issues and handle environment cleaning
            url = (
                "https://api.github.com/repos/"
                "MaxwellMetzner/xone-decky-plugin/releases/latest"
            )
            result = await runtime.run(
                ["curl", "-s", "-H", "Accept: application/vnd.github.v3+json", url],
                timeout=10,
                env=get_clean_env(),
            )

            if result.returncode != 0:
                return {
                    "update_available": False,
                    "error": "Failed to fetch update info",
                }

            data = json.loads(result.stdout)
            latest_version_str = data.get("tag_name", "0.0.0")

            # Robust version comparison
            update_available = self.parse_version(
                latest_version_str
            ) > self.parse_version(current_version_str)

            # Find the zip asset
            download_url = None
            filename = None
            for asset in data.get("assets", []):
                if asset.get("name", "").endswith(".zip"):
                    download_url = asset.get("browser_download_url")
                    filename = asset.get("name")
                    break

            # Check if file exists locally and matches hash
            file_exists = False
            if filename:
                downloads_dir = "/home/deck/Downloads"
                local_path = os.path.join(downloads_dir, filename)
                if os.path.exists(local_path):
                    file_exists = await asyncio.to_thread(
                        self._verify_checksum, latest_version_str, local_path
                    )

            return {
                "update_available": update_available,
                "latest_version": latest_version_str.lstrip("v"),
                "latest_tag": latest_version_str,
                "current_version": current_version_str.lstrip("v"),
                "download_url": download_url,
                "filename": filename,
                "file_exists": file_exists,
                "release_notes": data.get("body", ""),
            }
        except Exception as e:
            decky.logger.error(f"Error checking for updates: {e}")
            return {"update_available": False, "error": str(e)}

    @observed_operation
    async def download_latest_release(self, url: str) -> dict:
        """Download the latest release zip to Downloads folder"""
        if development_updates_disabled():
            return {"success": False, "error": "Updates disabled for this build"}
        try:
            if not url:
                return {"success": False, "error": "No download URL provided"}

            # Get latest version for checksumming
            update_status = await self.check_for_updates()
            latest_tag = update_status.get("latest_tag")
            if url != update_status.get("download_url") or not url.startswith(
                "https://github.com/MaxwellMetzner/"
                "xone-decky-plugin/releases/download/"
            ):
                return {"success": False, "error": "Unrecognized release asset"}

            downloads_dir = "/home/deck/Downloads"
            os.makedirs(downloads_dir, exist_ok=True)

            filename = url.split("/")[-1]
            dest_path = os.path.join(downloads_dir, filename)

            decky.logger.info(f"Downloading update from {url} to {dest_path}")

            # Use curl for download
            result = await runtime.run(
                [
                    "curl",
                    "--fail",
                    "--proto",
                    "=https",
                    "--proto-redir",
                    "=https",
                    "--max-filesize",
                    "33554432",
                    "-L",
                    "-o",
                    dest_path,
                    url,
                ],
                timeout=60,
                env=get_clean_env(),
            )

            if result.returncode != 0:
                return {"success": False, "error": result.stderr or "Download failed"}

            # Calculate and save hash
            if latest_tag:
                file_hash = await asyncio.to_thread(self._calculate_hash, dest_path)
                self._save_checksum(latest_tag, file_hash)

            return {"success": True, "path": dest_path}
        except Exception as e:
            decky.logger.error(f"Error downloading update: {e}")
            return {"success": False, "error": str(e)}

    @observed_operation
    async def apply_update(self) -> dict:
        """Replace current plugin files with the downloaded update"""
        if development_updates_disabled():
            return {"success": False, "error": "Updates disabled for this build"}
        try:
            # 1. Verify file
            update_status = await self.check_for_updates()
            if not update_status.get("file_exists"):
                return {
                    "success": False,
                    "error": "Update file not found or corrupted. Please redownload.",
                }

            filename = update_status.get("filename")
            zip_path = os.path.join("/home/deck/Downloads", filename)

            # 2. Setup paths
            current_plugin_dir = os.path.dirname(os.path.abspath(__file__))
            temp_extract = "/tmp/xone_update_extract"

            # Cleanup temp
            if os.path.exists(temp_extract):
                shutil.rmtree(temp_extract)
            os.makedirs(temp_extract)

            # 3. Extract
            decky.logger.info(f"Extracting {zip_path} to {temp_extract}")
            with zipfile.ZipFile(zip_path, "r") as zip_ref:
                zip_ref.extractall(temp_extract)

            # Find the inner folder (e.g. xone-decky-plugin)
            inner_folders = [
                f
                for f in os.listdir(temp_extract)
                if os.path.isdir(os.path.join(temp_extract, f))
            ]
            if not inner_folders:
                return {
                    "success": False,
                    "error": "Invalid zip structure: no folder found",
                }

            new_files_dir = os.path.join(temp_extract, inner_folders[0])

            # 4. Backup and Replace
            backup_dir = current_plugin_dir + ".bak"
            if os.path.exists(backup_dir):
                shutil.rmtree(backup_dir)

            decky.logger.info(f"Replacing {current_plugin_dir} with {new_files_dir}")
            # Renaming the current running dir is allowed on Linux
            os.rename(current_plugin_dir, backup_dir)
            shutil.move(new_files_dir, current_plugin_dir)

            # cleanup
            shutil.rmtree(temp_extract)

            # Remove the ZIP file after successful extraction/replacement
            if os.path.exists(zip_path):
                os.remove(zip_path)
                decky.logger.info(f"Removed update ZIP: {zip_path}")

            # Remove the backup directory as requested
            if os.path.exists(backup_dir):
                shutil.rmtree(backup_dir)
                decky.logger.info(f"Removed backup directory: {backup_dir}")

            return {"success": True}

        except Exception as e:
            decky.logger.error(f"Error applying update: {e}")
            return {"success": False, "error": str(e)}

    async def get_pairing_status(self) -> dict:
        """Check if dongle is in pairing mode"""
        pairing_path = None
        observed_identity = None
        try:
            pairing_paths = glob.glob(DONGLE_PAIRING_GLOB)
            if not pairing_paths:
                return {
                    "available": False,
                    "pairing": False,
                    "error": _dongle_unavailable_message(),
                }

            if len(pairing_paths) != 1:
                return {
                    "available": False,
                    "pairing": False,
                    "error": "Multiple pairing interfaces detected.",
                    "recovery_available": False,
                }
            pairing_path = pairing_paths[0]
            interface = os.path.realpath(os.path.dirname(pairing_path))
            if blocker := _pairing_blocker(interface):
                self._invalidate_recovery()
                return {
                    "available": False,
                    "pairing": False,
                    "error": blocker,
                    "recovery_available": False,
                }
            try:
                observed_identity = _usb_device_identity(os.path.dirname(interface))
            except (OSError, ValueError):
                pass
            with open(pairing_path, "r") as f:
                status = f.read().strip()

            recovery_interface = getattr(self, "_recovery_interface", None)
            recovery_available = recovery_interface is not None and any(
                self._recovery_matches(os.path.dirname(path)) for path in pairing_paths
            )
            if recovery_interface is not None and not recovery_available:
                self._recovery_interface = None
                self._recovery_identity = None
                self._recovery_error = None
            result = {
                "available": True,
                "pairing": status == "1",
                "recovery_available": recovery_available,
            }
            if recovery_available and getattr(self, "_recovery_error", None):
                result["error"] = self._recovery_error
            return result
        except OSError as e:
            decky.logger.error(f"Error checking pairing status: {e}")
            return {
                "available": False,
                "pairing": False,
                "error": _pairing_error(e),
                "recovery_available": observed_identity is not None
                and self._record_pairing_error(e, pairing_path, observed_identity),
            }

    async def get_controllers(self) -> dict:
        """List currently connected gamepads on xone wireless dongles."""
        try:
            available, clients = _wireless_gamepads()
            controllers = []
            for client in clients:
                client_id = os.path.basename(client)
                names = sorted(
                    glob.glob(os.path.join(client, "input", "input*", "name"))
                )
                controller = {
                    "id": client_id,
                    "name": _read_optional(names[0]) if names else "Xbox Controller",
                    "battery": _read_optional(
                        os.path.join(
                            client, "power_supply", client_id, "capacity_level"
                        )
                    ),
                    "firmware": _read_optional(
                        os.path.join(client, "firmware_version")
                    ),
                    "input_available": bool(
                        glob.glob(os.path.join(client, "input", "input*", "event*"))
                    ),
                }
                state = getattr(self, "_controller_inputs", {}).get(client_id)
                if state is not None:
                    connected_for = time.monotonic() - state["connected_at"]
                    controller["input_seen"] = state["input_seen"]
                    controller["input_silent"] = (
                        not state["input_seen"]
                        and connected_for >= INPUT_SILENT_SECONDS
                    )
                controllers.append(controller)
            return {
                "available": available,
                "controllers": controllers,
                "stuck_slots": self._track_stuck_slots(),
            }
        except OSError as e:
            decky.logger.error(f"Error reading controllers: {e}")
            return {"error": str(e)}

    async def identify_controller(self, client_id: str) -> dict:
        """Play a short rumble on a currently connected wireless gamepad."""
        import fcntl

        try:
            _, clients = _wireless_gamepads()
            client = next(
                (p for p in clients if os.path.basename(p) == client_id), None
            )
            if client is None:
                return {
                    "success": False,
                    "code": "CONTROLLER_GONE",
                    "error": "Controller is no longer connected",
                }
            events = sorted(
                glob.glob(os.path.join(client, "input", "input*", "event*"))
            )
            if not events:
                return {"success": False, "error": "Controller input is not available"}

            event_name = os.path.basename(events[0])
            if not event_name.startswith("event") or not event_name[5:].isdigit():
                return {"success": False, "error": "Invalid controller input device"}
            fd = os.open(
                os.path.join("/dev/input", event_name), os.O_RDWR | os.O_NONBLOCK
            )
            try:
                # The event node may have been reused during a disconnect.
                device_number = _read_optional(os.path.join(events[0], "dev"))
                stat = os.fstat(fd)
                if (
                    device_number
                    != f"{os.major(stat.st_rdev)}:{os.minor(stat.st_rdev)}"
                ):
                    raise OSError("Controller input changed; try again")

                effect = FFEffect()
                effect.type = 0x50  # FF_RUMBLE
                effect.id = -1
                effect.replay_length = 700
                effect.effect.rumble.strong_magnitude = 0xFFFF
                effect.effect.rumble.weak_magnitude = 0xFFFF
                data = bytearray(effect)
                upload = (
                    (1 << 30) | (ctypes.sizeof(FFEffect) << 16) | (ord("E") << 8) | 0x80
                )
                fcntl.ioctl(fd, upload, data, True)
                effect_id = FFEffect.from_buffer_copy(data).id
                try:
                    event = struct.pack("@llHHi", 0, 0, 0x15, effect_id, 1)
                    if os.write(fd, event) != len(event):
                        raise OSError("Could not start controller vibration")
                    await asyncio.sleep(0.8)
                finally:
                    fcntl.ioctl(
                        fd, (1 << 30) | (4 << 16) | (ord("E") << 8) | 0x81, effect_id
                    )
            finally:
                os.close(fd)
            return {"success": True}
        except OSError as e:
            if e.errno in (errno.ENODEV, errno.ENOENT):
                return {
                    "success": False,
                    "code": "CONTROLLER_GONE",
                    "error": "Controller is no longer connected",
                }
            decky.logger.error(f"Error identifying controller {client_id}: {e}")
            return {"success": False, "error": str(e)}

    @observed_operation
    async def reset_adapter(self) -> dict:
        """Rebind xone to clear a wireless slot the adapter never released."""
        try:
            stuck = self._track_stuck_slots()
            interfaces = {
                os.path.realpath(os.path.dirname(adapter))
                for adapter, _ in getattr(self, "_empty_slots", {})
                if os.path.basename(adapter) in stuck
            }
            if len(interfaces) != 1:
                return {
                    "success": False,
                    "error": "No stuck controller slot found. Nothing was reset.",
                }
            interface = interfaces.pop()
            name = os.path.basename(interface)
            if not re.fullmatch(r"\d+-\d+(?:\.\d+)*:\d+\.\d+", name):
                raise ValueError("Invalid adapter interface")
            xone_driver = os.path.realpath(os.path.dirname(XONE_DRIVER_BIND))
            if os.path.realpath(os.path.join(interface, "driver")) != xone_driver:
                raise ValueError("The adapter is not bound to xone")

            def rebind():
                # xone powers every controller off before releasing the adapter.
                with open(XONE_DRIVER_UNBIND, "w") as f:
                    f.write(name)
                with open(XONE_DRIVER_BIND, "w") as f:
                    f.write(name)

            self._operation["stage"] = "rebinding"
            await asyncio.to_thread(rebind)
            self._operation["stage"] = "verifying"
            pairing = os.path.join(interface, "pairing")
            deadline = time.monotonic() + ADAPTER_RESET_TIMEOUT_SECONDS
            while not os.path.exists(pairing):
                if time.monotonic() >= deadline:
                    return {
                        "success": False,
                        "error": "The adapter did not come back. Reconnect the Xbox adapter.",
                    }
                await asyncio.sleep(0.5)
            self._empty_slots = {}
            return {"success": True}
        except (OSError, ValueError) as e:
            decky.logger.error(f"Error resetting adapter: {e}")
            return {"success": False, "error": str(e)}

    async def _check_kernel_mismatch(self):
        """Check if the kernel has changed since last install and emit event if so"""
        try:
            # Get current kernel version
            current_kernel = os.uname().release

            # Read saved kernel version
            settings_dir = os.environ.get("DECKY_PLUGIN_SETTINGS_DIR")
            if not settings_dir:
                return
            kernel_file = os.path.join(settings_dir, "installed_kernel_version")

            if os.path.exists(kernel_file):
                with open(kernel_file, "r") as f:
                    saved_kernel = f.read().strip()

                if saved_kernel != current_kernel:
                    decky.logger.info(
                        f"Kernel mismatch detected: was {saved_kernel}, now {current_kernel}"
                    )
                    await decky.emit(
                        "kernel_update_detected", saved_kernel, current_kernel
                    )
            elif (await self.get_install_status()).get("fully_installed"):
                # First run after install, save current kernel
                await self._save_kernel_version(current_kernel)

        except Exception as e:
            decky.logger.error(f"Error checking kernel mismatch: {e}")

    async def _save_kernel_version(self, version: str = None):
        """Save current kernel version to settings"""
        try:
            if version is None:
                version = os.uname().release

            settings_dir = os.environ.get("DECKY_PLUGIN_SETTINGS_DIR")
            if not settings_dir:
                return
            os.makedirs(settings_dir, exist_ok=True)
            kernel_file = os.path.join(settings_dir, "installed_kernel_version")

            with open(kernel_file, "w") as f:
                f.write(version)

            decky.logger.info(f"Saved kernel version: {version}")
        except Exception as e:
            decky.logger.error(f"Error saving kernel version: {e}")

    # =========================================================================
    # Pairing Methods
    # =========================================================================

    def _record_pairing_error(
        self, error: OSError, pairing_path: str | None, observed_identity=None
    ) -> bool:
        if error.errno not in {errno.EPROTO, errno.EREMOTEIO} or pairing_path is None:
            return False
        interface = os.path.realpath(os.path.dirname(pairing_path))
        try:
            identity = _usb_device_identity(os.path.dirname(interface))
        except (OSError, ValueError) as e:
            decky.logger.error(f"Could not identify adapter for recovery: {e}")
            self._recovery_interface = None
            self._recovery_identity = None
            self._recovery_error = None
            return False
        if observed_identity is not None and observed_identity != identity:
            return False
        self._recovery_interface = interface
        self._recovery_identity = identity
        self._recovery_sleep_offset = runtime.sleep_offset()
        self._recovery_error = _pairing_error(error)
        if hasattr(self, "_diagnostic_wakeup"):
            key = (identity, error.errno)
            last = self._last_diagnostic_fault
            now = time.monotonic()
            if last is None or key != last[0] or now - last[1] >= 60:
                self._last_diagnostic_fault = (key, now)
                self._diagnostic_fault = dict(
                    status="failed",
                    subsystem="pairing",
                    errno=error.errno,
                    timestamp=diagnostics.timestamp(),
                    inode=identity[1],
                    bus=identity[2],
                    device=identity[3],
                )
                self._diagnostic_wakeup.set()
        return True

    def _recovery_matches(self, interface: str) -> bool:
        observed = getattr(self, "_recovery_sleep_offset", None)
        if observed is not None and runtime.sleep_offset() - observed > 1:
            self._invalidate_recovery()
            return False
        interface = os.path.realpath(interface)
        if interface != getattr(self, "_recovery_interface", None):
            return False
        try:
            return _usb_device_identity(os.path.dirname(interface)) == getattr(
                self, "_recovery_identity", None
            )
        except (OSError, ValueError) as e:
            decky.logger.error(f"Could not verify adapter for recovery: {e}")
            return False

    @observed_operation
    async def refresh_dongle(
        self, expected_adapter: dict | None = None, bind_only: bool = False
    ) -> dict:
        """Retry xone on one adapter, reconnecting only a failed interface."""
        if bind_only and expected_adapter is None:
            return {
                "success": False,
                "error": "Check the adapter again before connecting.",
            }
        if getattr(self, "_refresh_in_progress", False):
            return {
                "success": False,
                "error": "An adapter refresh is already in progress.",
            }
        self._refresh_in_progress = True
        try:
            recovery_interface = getattr(self, "_recovery_interface", None)
            if glob.glob(DONGLE_PAIRING_GLOB) and recovery_interface is None:
                return {
                    "success": False,
                    "error": "The adapter is already detected; no refresh was needed.",
                }
            devices = _dongle_usb_devices()
            if not devices:
                return {
                    "success": False,
                    "error": "Linux could not identify an Xbox adapter, so its driver cannot be refreshed. Unplug and reconnect the Xbox adapter itself, leaving other USB devices connected.",
                }
            if len(devices) != 1:
                return {
                    "success": False,
                    "error": "Multiple Xbox wireless adapters were detected; no refresh was performed.",
                }

            device = devices[0]
            identity = _usb_device_identity(device)
            name = os.path.basename(device)
            product = diagnostics.read(Path(device) / "idProduct").lower()
            current = {
                "port": name,
                "product": product,
                "bus": int(identity[2]),
                "device": int(identity[3]),
                "inode": identity[1],
            }
            if expected_adapter is not None and current != expected_adapter:
                return {
                    "success": False,
                    "code": "ADAPTER_CHANGED",
                    "error": "The selected adapter changed. Check adapter health again.",
                }
            if not re.fullmatch(r"\d+-\d+(?:\.\d+)*", name):
                raise ValueError("Invalid USB adapter identity")
            interfaces = glob.glob(os.path.join(device, f"{name}:*"))
            if len(interfaces) != 1:
                return {
                    "success": False,
                    "error": "The adapter has no single identifiable USB interface; unplug and reconnect the Xbox adapter itself.",
                }
            interface = interfaces[0]
            interface_name = os.path.basename(interface)
            if not re.fullmatch(
                re.escape(name) + r":\d+\.\d+", interface_name
            ) or os.path.dirname(os.path.realpath(interface)) != os.path.realpath(
                device
            ):
                raise ValueError("USB adapter interface changed")
            if not os.path.exists(XONE_DRIVER_BIND):
                return {
                    "success": False,
                    "error": "The xone dongle driver is not loaded. Reinstall the drivers or reconnect the adapter.",
                }
            driver_path = os.path.join(interface, "driver")
            xone_driver = os.path.realpath(os.path.dirname(XONE_DRIVER_BIND))
            bound = os.path.lexists(driver_path)
            if bind_only and bound:
                return {
                    "success": False,
                    "code": "ADAPTER_CHANGED",
                    "error": "A driver is already connected. No changes made.",
                }
            if bound and (
                os.path.realpath(driver_path) != xone_driver
                or not self._recovery_matches(interface)
            ):
                return {
                    "success": False,
                    "error": "The adapter is bound to another driver or has no recorded USB protocol error. No driver was disconnected.",
                }
            if bound and not os.path.exists(XONE_DRIVER_UNBIND):
                raise OSError("The xone driver unbind control is unavailable")
            if (
                devices != _dongle_usb_devices()
                or identity != _usb_device_identity(device)
                or (not bound and glob.glob(DONGLE_PAIRING_GLOB))
            ):
                raise ValueError("USB adapter changed or was detected")

            def write_driver_control(path: str):
                with open(path, "w") as f:
                    f.write(interface_name)

            sleep_offset = runtime.sleep_offset()

            def verify_device():
                if bind_only:
                    # A detached driver can return while the confirmation is open.
                    # Never promote a bind request into a disconnect and rebind.
                    dev = Path(device)
                    config = diagnostics.read(dev / "bConfigurationValue")
                    if (
                        not config.isdigit()
                        or int(config) == 0
                        or not interface_name.startswith(f"{name}:{config}.")
                        or diagnostics.read(dev / "authorized") != "1"
                        or diagnostics.read(Path(interface) / "authorized") != "1"
                    ):
                        raise ValueError(
                            "USB configuration changed. Check the adapter again."
                        )
                if (
                    devices != _dongle_usb_devices()
                    or identity != _usb_device_identity(device)
                    or product != diagnostics.read(Path(device) / "idProduct").lower()
                    or glob.glob(os.path.join(device, f"{name}:*")) != [interface]
                    or os.path.dirname(os.path.realpath(interface))
                    != os.path.realpath(device)
                    or runtime.sleep_offset() - sleep_offset > 1
                ):
                    raise ValueError(
                        "USB adapter or sleep state changed during recovery"
                    )

            def reconnect_interface():
                def verify_no_clients():
                    try:
                        clients = diagnostics.read(Path(interface) / "active_clients")
                    except FileNotFoundError:
                        pass  # Older drivers only expose the GIP tree.
                    else:
                        if not _wireless_clients_idle(clients):
                            raise ValueError(
                                "Cannot confirm zero active wireless clients."
                            )
                    for adapter in Path(interface).iterdir():
                        if re.fullmatch(r"gip\d+", adapter.name) and any(
                            re.fullmatch(r"gip\d+\.\d+", client.name)
                            for client in adapter.iterdir()
                        ):
                            raise ValueError(
                                "A GIP client is present. Disconnect it before refreshing."
                            )

                verify_device()
                verify_no_clients()
                if not hasattr(self, "_recovery_budget"):
                    self._recovery_budget = runtime.RecoveryBudget(
                        getattr(self, "_state_dir", None)
                    )

                def reserve_attempt():
                    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
                    key = f"{name}/{identity[0]}/{identity[1]}/{identity[2]}/{identity[3]}"
                    return self._recovery_budget.reserve(
                        key, boot, time.clock_gettime(time.CLOCK_BOOTTIME)
                    )

                if bound:
                    # Only this identified xone interface may be disconnected.
                    if os.path.realpath(
                        driver_path
                    ) != xone_driver or not self._recovery_matches(interface):
                        raise ValueError("Adapter driver changed")
                    wait = reserve_attempt()
                    if wait:
                        return wait, None
                    verify_device()
                    verify_no_clients()
                    if _pairing_blocker(interface):
                        raise ValueError(
                            "Check adapter initialization before refreshing."
                        )
                    if (
                        not self._recovery_matches(interface)
                        or os.path.realpath(driver_path) != xone_driver
                    ):
                        raise ValueError("Adapter binding changed before disconnect")
                    write_driver_control(XONE_DRIVER_UNBIND)
                    if (
                        devices != _dongle_usb_devices()
                        or identity != _usb_device_identity(device)
                    ):
                        raise ValueError("USB adapter changed after driver disconnect")
                else:
                    wait = reserve_attempt()
                    if wait:
                        return wait, None
                verify_device()
                verify_no_clients()
                if os.path.lexists(driver_path):
                    raise ValueError(
                        "Cannot verify that the interface is unbound before reconnecting"
                    )
                started = time.monotonic()
                write_driver_control(XONE_DRIVER_BIND)
                return 0, started

            wait, started = await asyncio.to_thread(reconnect_interface)
            if wait:
                return {
                    "success": False,
                    "code": "RECOVERY_COOLDOWN",
                    "retry_after_seconds": wait,
                    "error": f"Adapter refresh budget reached. Check diagnostics and wait {wait} seconds before retrying.",
                }

            self._operation["stage"] = "verifying"
            target = Path(interface)

            def check_binding(elapsed):
                verify_device()
                if (
                    os.path.lexists(driver_path)
                    and os.path.realpath(driver_path) != xone_driver
                ):
                    raise ValueError("Another driver took the interface")
                if os.path.realpath(driver_path) != xone_driver:
                    return None
                init = diagnostics.initialization(target)
                if init is None:
                    if (
                        elapsed < LEGACY_SETTLE_SECONDS
                        or not (target / "pairing").exists()
                    ):
                        return None
                elif (
                    init["code"] in ("INIT_PENDING", "INIT_STOPPING")
                    and elapsed < REFRESH_TIMEOUT_SECONDS
                ):
                    return None
                result = diagnostics.refresh_result(
                    target, current, started, diagnostics.command
                )
                verify_device()
                if os.path.realpath(driver_path) != xone_driver:
                    raise ValueError("Adapter binding changed during verification")
                return result

            for attempt in range(REFRESH_TIMEOUT_SECONDS + 1):
                result = await asyncio.to_thread(check_binding, attempt)
                if result is not None:
                    if result["code"] == "REFRESH_INIT_FAILED":
                        self._invalidate_recovery()
                    return result
                if attempt < REFRESH_TIMEOUT_SECONDS:
                    await asyncio.sleep(1)
            return {
                "success": False,
                "error": "The adapter is still not detected by xone. Unplug and reconnect the Xbox adapter itself and check the kernel logs.",
            }
        except ValueError as e:
            return {"success": False, "code": "REFRESH_STOPPED", "error": str(e)}
        except OSError as e:
            decky.logger.error(f"Could not refresh Xbox wireless adapter: {e}")
            return {
                "success": False,
                "errno": getattr(e, "errno", None),
                "error": f"Adapter refresh failed: {e}. Unplug and reconnect the Xbox adapter itself and try again.",
            }
        finally:
            self._refresh_in_progress = False

    async def _set_pairing(self, enabled: bool) -> dict:
        path = identity = None
        try:
            path, identity = await asyncio.to_thread(_pairing_target)

            def write():
                if _pairing_target() != (path, identity):
                    raise ValueError("Adapter changed before pairing")
                # Pin the sysfs attribute before the last identity check. Do not
                # create or truncate an attribute if the interface disappears.
                with open(
                    path,
                    "w",
                    opener=lambda name, _: os.open(name, os.O_WRONLY | os.O_NOFOLLOW),
                ) as f:
                    current = os.stat(path, follow_symlinks=False)
                    opened = os.fstat(f.fileno())
                    if not os.path.samestat(current, opened) or _pairing_target() != (
                        path,
                        identity,
                    ):
                        raise ValueError("Adapter changed before pairing")
                    f.write("1" if enabled else "0")

            await asyncio.to_thread(write)
            if enabled:
                self._invalidate_recovery()
            return {"success": True}
        except (OSError, ValueError) as e:
            recovery = False
            if isinstance(e, OSError) and path is not None:
                try:
                    if _pairing_target() == (path, identity):
                        recovery = self._record_pairing_error(e, path, identity)
                except (OSError, ValueError):
                    pass
            return {
                "success": False,
                "error": _pairing_error(e) if isinstance(e, OSError) else str(e),
                "errno": getattr(e, "errno", None),
                "recovery_available": recovery,
            }

    @observed_operation
    async def enable_pairing(self) -> dict:
        return await self._set_pairing(True)

    @observed_operation
    async def disable_pairing(self) -> dict:
        return await self._set_pairing(False)

    # =========================================================================
    # Installation Methods
    # =========================================================================

    @observed_operation
    async def verify_drivers(self) -> dict:
        """Read installed driver evidence without invoking install or repair."""
        helper = _diagnostic_script.with_name("xone_maintenance.py")
        try:
            result = await runtime.run(
                ["/usr/bin/python3", "-I", "-B", str(helper), "verify"],
                timeout=30,
                limit=4096,
                env=MAINTENANCE_ENV,
                pass_fds=(self._mutation_fd,) if self._mutation_fd is not None else (),
            )
        except subprocess.TimeoutExpired:
            return {"success": False, "error": "Driver check timed out."}
        if result.returncode:
            return {
                "success": False,
                "error": result.stderr.strip().removeprefix("Maintenance stopped: ")
                or "Driver check unavailable.",
            }
        return {"success": True, "message": result.stdout.strip()}

    @observed_operation
    async def install_drivers(self) -> dict:
        """Install xone and xpad-noone drivers"""
        try:
            decky.logger.info("Starting driver installation...")

            # Get plugin directory for scripts
            plugin_dir = os.environ.get(
                "DECKY_PLUGIN_DIR", os.path.dirname(os.path.abspath(__file__))
            )
            install_script = os.path.join(plugin_dir, "scripts", "install.sh")

            if not os.path.exists(install_script):
                return {"success": False, "error": "Install script not found"}

            # Run install script with clean environment
            result = await runtime.run(
                ["/usr/bin/bash", install_script],
                pass_fds=(self._mutation_fd,) if self._mutation_fd is not None else (),
                timeout=600,  # 10 minute timeout
                env=MAINTENANCE_ENV,
            )

            if result.returncode != 0:
                decky.logger.error(f"Install failed: {result.stderr}")
                return {
                    "success": False,
                    "returncode": result.returncode,
                    "error": result.stderr or result.stdout or "Installation failed",
                    "output": result.stdout,
                }

            # Save kernel version after successful install
            await self._save_kernel_version()

            decky.logger.info("Driver installation completed successfully")
            return {
                "success": True,
                "output": result.stdout,
                "message": (
                    result.stdout.strip().splitlines()[-1]
                    if result.stdout.strip()
                    else None
                ),
            }

        except subprocess.TimeoutExpired:
            return {
                "success": False,
                "code": "COMMAND_TIMEOUT",
                "error": "Installation timed out. Check the current driver and filesystem state before retrying.",
            }
        except Exception as e:
            decky.logger.error(f"Error during installation: {e}")
            return {"success": False, "error": str(e)}

    @observed_operation
    async def uninstall_drivers(self) -> dict:
        """Uninstall xone and xpad-noone drivers"""
        try:
            decky.logger.info("Starting driver uninstallation...")

            # Get plugin directory for scripts
            plugin_dir = os.environ.get(
                "DECKY_PLUGIN_DIR", os.path.dirname(os.path.abspath(__file__))
            )
            uninstall_script = os.path.join(plugin_dir, "scripts", "uninstall.sh")

            if not os.path.exists(uninstall_script):
                return {"success": False, "error": "Uninstall script not found"}

            # Run uninstall script with clean environment
            result = await runtime.run(
                ["/usr/bin/bash", uninstall_script],
                pass_fds=(self._mutation_fd,) if self._mutation_fd is not None else (),
                timeout=300,  # 5 minute timeout
                env=MAINTENANCE_ENV,
            )

            if result.returncode != 0:
                decky.logger.error(f"Uninstall failed: {result.stderr}")
                return {
                    "success": False,
                    "returncode": result.returncode,
                    "error": result.stderr or "Uninstallation failed",
                    "output": result.stdout,
                }

            settings_dir = os.environ.get("DECKY_PLUGIN_SETTINGS_DIR")
            if settings_dir:
                (Path(settings_dir) / "installed_kernel_version").unlink(
                    missing_ok=True
                )

            decky.logger.info("Driver uninstallation completed successfully")
            return {
                "success": True,
                "output": result.stdout,
                "message": (
                    result.stdout.strip().splitlines()[-1]
                    if result.stdout.strip()
                    else None
                ),
            }

        except subprocess.TimeoutExpired:
            return {
                "success": False,
                "code": "COMMAND_TIMEOUT",
                "error": "Uninstallation timed out. Check the current driver and filesystem state before retrying.",
            }
        except Exception as e:
            decky.logger.error(f"Error during uninstallation: {e}")
            return {"success": False, "error": str(e)}

    @observed_operation
    async def rollback_drivers(self) -> dict:
        """Restore the reviewed driver version replaced by the last update."""
        helper = _diagnostic_script.with_name("xone_maintenance.py")
        try:
            result = await runtime.run(
                ["/usr/bin/python3", "-I", "-B", str(helper), "rollback"],
                pass_fds=(self._mutation_fd,) if self._mutation_fd is not None else (),
                timeout=600,
                env=MAINTENANCE_ENV,
            )
        except subprocess.TimeoutExpired:
            return {"success": False, "error": "Driver rollback timed out."}
        if result.returncode:
            return {
                "success": False,
                "error": result.stderr.strip().removeprefix("Maintenance stopped: ")
                or "Driver rollback unavailable.",
                "output": result.stdout,
            }
        await self._save_kernel_version()
        return {
            "success": True,
            "message": "Previous xone driver restored.",
            "output": result.stdout,
        }

    async def _execute_operation(self, method, args, kwargs, state):
        start = time.monotonic()
        recording = getattr(self, "_diagnostic_recorder", None) is not None
        outcome = {"status": "outcome_unknown"}
        try:
            if recording:
                await self._observe(method.__name__, "before", state["id"])
            if getattr(self, "_closing", False):
                result = {
                    "success": False,
                    "code": "PLUGIN_UNLOADING",
                    "error": "Plugin unloaded before the operation started.",
                }
            else:
                state["stage"] = "running"
                result = await method(self, *args, **kwargs)
            outcome["status"] = "succeeded" if result.get("success") else "failed"
            if (
                result.get("reboot_required")
                or result.get("code") == "DRIVER_BOUND_UNVERIFIED"
            ):
                outcome["status"] = "waiting_for_operator"
            elif result.get("code") in ("COMMAND_TIMEOUT", "REFRESH_UNCONFIRMED"):
                outcome["status"] = "outcome_unknown"
            elif result.get("code") == "PLUGIN_UNLOADING":
                outcome["status"] = "interrupted"
            if isinstance(result.get("code"), str):
                outcome["code"] = result["code"]
            for field in ("errno", "returncode", "retry_after_seconds"):
                if isinstance(result.get(field), int):
                    outcome[field] = result[field]
            return result
        except Exception as e:
            decky.logger.error(f"{method.__name__} failed: {e}")
            return {"success": False, "error": str(e), "code": "OUTCOME_UNKNOWN"}
        finally:
            try:
                state["stage"] = "verifying"
                outcome["duration_ms"] = round((time.monotonic() - start) * 1000)
                if recording:
                    await self._observe(method.__name__, "after", state["id"], outcome)
            finally:
                state.update(
                    stage=outcome["status"],
                    finished=diagnostics.timestamp(),
                    duration_ms=outcome["duration_ms"],
                    outcome=dict(outcome),
                )
                if self._mutation_fd is not None:
                    os.close(self._mutation_fd)
                    self._mutation_fd = None

    async def get_operation_status(self):
        state = getattr(self, "_operation", None)
        task = getattr(self, "_mutation", None)
        return {
            "schema_version": 1,
            "active": task is not None and not task.done(),
            "operation": dict(state) if state else None,
            "lifecycle_revision": getattr(self, "_lifecycle_revision", None),
        }
