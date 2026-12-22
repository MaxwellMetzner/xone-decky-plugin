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
import decky

# Constants
XONE_LOCAL_REPO = "/home/deck/repos/xone"
XPAD_NOONE_LOCAL_REPO = "/home/deck/repos/xpad-noone"
XONE_REMOTE_REPO = "https://github.com/dlundqvist/xone"
XPAD_NOONE_REMOTE_REPO = "https://github.com/forkymcforkface/xpad-noone"
PLUGIN_RELEASE_API = (
    "https://api.github.com/repos/MaxwellMetzner/xone-decky-plugin/releases/latest"
)
XPAD_NOONE_VERSION = "1.0"
DONGLE_PAIRING_GLOB = "/sys/bus/usb/drivers/xone-dongle/*/pairing"
USB_DEVICE_GLOB = "/sys/bus/usb/devices/*/idVendor"
XONE_DONGLE_PRODUCTS = {"02e6", "02fe", "02f9", "091e"}
XONE_DRIVER_BIND = "/sys/bus/usb/drivers/xone-dongle/bind"
XONE_DRIVER_UNBIND = "/sys/bus/usb/drivers/xone-dongle/unbind"

REQUIRED_PACKAGES = [
    "curl",
    "wget",
    "git",
    "gcc",
    "cabextract",
    "dkms",
    "libisl",
    "libmpc",
    "plymouth",
]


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


class Plugin:
    """Xone Driver Manager Decky Plugin"""

    async def _main(self):
        """Called when the plugin loads"""
        self.loop = asyncio.get_event_loop()
        decky.logger.info("Xone Driver Manager loaded")

        # Check for SteamOS updates on startup
        await self._check_kernel_mismatch()

    async def _unload(self):
        """Called when the plugin unloads"""
        decky.logger.info("Xone Driver Manager unloaded")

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
        error = None
        env = get_clean_env()
        if shutil.which("dkms", path=env["PATH"]) is None:
            error = (
                "DKMS is missing. This can happen after a SteamOS update. "
                "Select Install / Reinstall to restore the required packages and drivers."
            )
            decky.logger.warning(error)
        else:
            try:
                current_kernel = subprocess.run(
                    ["uname", "-r"],
                    capture_output=True,
                    text=True,
                    env=env,
                    check=True,
                ).stdout.strip()
                xone_result = subprocess.run(
                    ["dkms", "status", "-m", "xone", "-k", current_kernel],
                    capture_output=True,
                    text=True,
                    env=env,
                )
                xpad_result = subprocess.run(
                    ["dkms", "status", "-m", "xpad-noone", "-k", current_kernel],
                    capture_output=True,
                    text=True,
                    env=env,
                )

                for status in (xone_result, xpad_result):
                    if status.returncode != 0:
                        raise RuntimeError(
                            status.stderr.strip() or "dkms status failed"
                        )

                # Log the results for debugging
                decky.logger.info(
                    f"dkms status xone: stdout='{xone_result.stdout.strip()}' stderr='{xone_result.stderr.strip()}' rc={xone_result.returncode}"
                )
                decky.logger.info(
                    f"dkms status xpad-noone: stdout='{xpad_result.stdout.strip()}' stderr='{xpad_result.stderr.strip()}' rc={xpad_result.returncode}"
                )

                # Check for "installed" in the output (more reliable than just checking if non-empty)
                xone_installed = "installed" in xone_result.stdout.lower()
                xpad_installed = "installed" in xpad_result.stdout.lower()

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
        try:
            # Read current version
            status = await self.get_install_status()
            current_version_str = status.get("version", "0.0.0")

            # Fetch latest release from GitHub
            # Use curl to avoid SSL issues and handle environment cleaning
            url = PLUGIN_RELEASE_API
            result = subprocess.run(
                ["curl", "-s", "-H", "Accept: application/vnd.github.v3+json", url],
                capture_output=True,
                text=True,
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
                    file_exists = self._verify_checksum(latest_version_str, local_path)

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

    async def download_latest_release(self, url: str) -> dict:
        """Download the latest release zip to Downloads folder"""
        try:
            if not url:
                return {"success": False, "error": "No download URL provided"}

            # Get latest version for checksumming
            update_status = await self.check_for_updates()
            latest_tag = update_status.get("latest_tag")

            downloads_dir = "/home/deck/Downloads"
            os.makedirs(downloads_dir, exist_ok=True)

            filename = url.split("/")[-1]
            dest_path = os.path.join(downloads_dir, filename)

            decky.logger.info(f"Downloading update from {url} to {dest_path}")

            # Use curl for download
            result = subprocess.run(
                ["curl", "-L", "-o", dest_path, url],
                capture_output=True,
                text=True,
                env=get_clean_env(),
            )

            if result.returncode != 0:
                return {"success": False, "error": result.stderr or "Download failed"}

            # Calculate and save hash
            if latest_tag:
                file_hash = self._calculate_hash(dest_path)
                self._save_checksum(latest_tag, file_hash)

            return {"success": True, "path": dest_path}
        except Exception as e:
            decky.logger.error(f"Error downloading update: {e}")
            return {"success": False, "error": str(e)}

    async def apply_update(self) -> dict:
        """Replace current plugin files with the downloaded update"""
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
        try:
            pairing_paths = glob.glob(DONGLE_PAIRING_GLOB)
            if not pairing_paths:
                decky.logger.info("No pairing path found")
                return {
                    "available": False,
                    "pairing": False,
                    "error": _dongle_unavailable_message(),
                }

            pairing_path = pairing_paths[0]
            with open(pairing_path, "r") as f:
                status = f.read().strip()
                decky.logger.info(f"Pairing status from hardware: '{status}'")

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
                "recovery_available": self._record_pairing_error(e, pairing_path),
            }

    async def get_controllers(self) -> dict:
        """List currently connected gamepads on xone wireless dongles."""
        try:
            available, clients = _wireless_gamepads()
            controllers = []
            for client in clients:
                client_id = os.path.basename(client)
                controllers.append(
                    {
                        "id": client_id,
                        "battery": _read_optional(
                            os.path.join(
                                client, "power_supply", client_id, "capacity_level"
                            )
                        ),
                        "firmware": _read_optional(
                            os.path.join(client, "firmware_version")
                        ),
                    }
                )
            return {"available": available, "controllers": controllers}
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
                return {"success": False, "error": "Controller is no longer connected"}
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
                effect.replay_length = 500
                effect.effect.rumble.strong_magnitude = 0x8000
                effect.effect.rumble.weak_magnitude = 0x8000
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
                    await asyncio.sleep(0.6)
                finally:
                    fcntl.ioctl(
                        fd, (1 << 30) | (4 << 16) | (ord("E") << 8) | 0x81, effect_id
                    )
            finally:
                os.close(fd)
            return {"success": True}
        except OSError as e:
            decky.logger.error(f"Error identifying controller {client_id}: {e}")
            return {"success": False, "error": str(e)}

    async def _check_kernel_mismatch(self):
        """Check if the kernel has changed since last install and emit event if so"""
        try:
            # Get current kernel version
            current_kernel = subprocess.run(
                ["uname", "-r"], capture_output=True, text=True, env=get_clean_env()
            ).stdout.strip()

            # Read saved kernel version
            settings_dir = os.environ.get("DECKY_PLUGIN_SETTINGS_DIR", "/tmp")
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
                version = subprocess.run(
                    ["uname", "-r"], capture_output=True, text=True, env=get_clean_env()
                ).stdout.strip()

            settings_dir = os.environ.get("DECKY_PLUGIN_SETTINGS_DIR", "/tmp")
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

    def _record_pairing_error(self, error: OSError, pairing_path: str | None) -> bool:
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
        self._recovery_interface = interface
        self._recovery_identity = identity
        self._recovery_error = _pairing_error(error)
        return True

    def _recovery_matches(self, interface: str) -> bool:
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

    async def refresh_dongle(self) -> dict:
        """Retry xone on one adapter, reconnecting only a failed interface."""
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

            def reconnect_interface():
                if bound:
                    # Only this identified xone interface may be disconnected.
                    if os.path.realpath(
                        driver_path
                    ) != xone_driver or not self._recovery_matches(interface):
                        raise ValueError("Adapter driver changed")
                    write_driver_control(XONE_DRIVER_UNBIND)
                    if (
                        devices != _dongle_usb_devices()
                        or identity != _usb_device_identity(device)
                    ):
                        raise ValueError("USB adapter changed after driver disconnect")
                if os.path.lexists(driver_path):
                    if os.path.realpath(driver_path) != xone_driver:
                        raise ValueError("Another driver claimed the adapter")
                else:
                    write_driver_control(XONE_DRIVER_BIND)

            await asyncio.to_thread(reconnect_interface)

            for attempt in range(36):
                if (
                    os.path.exists(os.path.join(interface, "pairing"))
                    and os.path.realpath(driver_path) == xone_driver
                ):
                    return {
                        "success": True,
                        "message": "The xone driver reconnected to the adapter. Try pairing again; if the USB error returns, unplug and reconnect the Xbox adapter itself.",
                    }
                if attempt < 35:
                    await asyncio.sleep(1)
            return {
                "success": False,
                "error": "The adapter is still not detected by xone. Unplug and reconnect the Xbox adapter itself and check the kernel logs.",
            }
        except (OSError, ValueError) as e:
            decky.logger.error(f"Could not refresh Xbox wireless adapter: {e}")
            return {
                "success": False,
                "error": f"Adapter refresh failed: {e}. Unplug and reconnect the Xbox adapter itself and try again.",
            }
        finally:
            self._refresh_in_progress = False

    async def enable_pairing(self) -> dict:
        """Enable pairing mode on the dongle"""
        path = None
        try:
            pairing_paths = glob.glob(DONGLE_PAIRING_GLOB)
            if not pairing_paths:
                return {"success": False, "error": _dongle_unavailable_message()}

            for path in pairing_paths:
                with open(path, "w") as f:
                    f.write("1")

            decky.logger.info("Pairing mode enabled")
            self._recovery_interface = None
            self._recovery_identity = None
            self._recovery_error = None
            return {"success": True}
        except OSError as e:
            decky.logger.error(f"Error enabling pairing: {e}")
            return {
                "success": False,
                "error": _pairing_error(e),
                "recovery_available": self._record_pairing_error(e, path),
            }

    async def disable_pairing(self) -> dict:
        """Disable pairing mode on the dongle"""
        path = None
        try:
            pairing_paths = glob.glob(DONGLE_PAIRING_GLOB)
            if not pairing_paths:
                return {"success": False, "error": _dongle_unavailable_message()}

            for path in pairing_paths:
                with open(path, "w") as f:
                    f.write("0")

            decky.logger.info("Pairing mode disabled")
            return {"success": True}
        except OSError as e:
            decky.logger.error(f"Error disabling pairing: {e}")
            return {
                "success": False,
                "error": _pairing_error(e),
                "recovery_available": self._record_pairing_error(e, path),
            }

    # =========================================================================
    # Installation Methods
    # =========================================================================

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
            result = subprocess.run(
                ["bash", install_script],
                capture_output=True,
                text=True,
                timeout=600,  # 10 minute timeout
                env=get_clean_env(),
            )

            # Check for reboot required (exit code 100)
            if result.returncode == 100 or "REBOOT_REQUIRED" in result.stdout:
                decky.logger.info("Kernel upgraded, reboot required")
                return {
                    "success": False,
                    "reboot_required": True,
                    "message": "Kernel has been upgraded to match headers. Please reboot and try again.",
                    "output": result.stdout,
                }

            if result.returncode != 0:
                decky.logger.error(f"Install failed: {result.stderr}")
                return {
                    "success": False,
                    "error": result.stderr or result.stdout or "Installation failed",
                    "output": result.stdout,
                }

            # Save kernel version after successful install
            await self._save_kernel_version()

            decky.logger.info("Driver installation completed successfully")
            return {"success": True, "output": result.stdout}

        except subprocess.TimeoutExpired:
            return {"success": False, "error": "Installation timed out (10 minutes)"}
        except Exception as e:
            decky.logger.error(f"Error during installation: {e}")
            return {"success": False, "error": str(e)}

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
            result = subprocess.run(
                ["bash", uninstall_script],
                capture_output=True,
                text=True,
                timeout=300,  # 5 minute timeout
                env=get_clean_env(),
            )

            if result.returncode != 0:
                decky.logger.error(f"Uninstall failed: {result.stderr}")
                return {
                    "success": False,
                    "error": result.stderr or "Uninstallation failed",
                    "output": result.stdout,
                }

            # Clear saved kernel version
            settings_dir = os.environ.get("DECKY_PLUGIN_SETTINGS_DIR", "/tmp")
            kernel_file = os.path.join(settings_dir, "installed_kernel_version")
            if os.path.exists(kernel_file):
                os.remove(kernel_file)

            decky.logger.info("Driver uninstallation completed successfully")
            return {"success": True, "output": result.stdout}

        except subprocess.TimeoutExpired:
            return {"success": False, "error": "Uninstallation timed out (5 minutes)"}
        except Exception as e:
            decky.logger.error(f"Error during uninstallation: {e}")
            return {"success": False, "error": str(e)}
