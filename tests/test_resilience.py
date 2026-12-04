import asyncio
import errno
import importlib
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

sys.modules.setdefault("decky", types.SimpleNamespace(logger=Mock()))
main = importlib.import_module("main")


class PairingRecoveryTests(unittest.TestCase):
    def test_protocol_error_explains_recovery(self):
        with tempfile.TemporaryDirectory() as temp:
            device = Path(temp) / "1-1"
            interface = device / "1-1:1.0"
            interface.mkdir(parents=True)
            (device / "busnum").write_text("1")
            (device / "devnum").write_text("4")
            pairing = interface / "pairing"
            pairing.write_text("0")
            real_open = open

            def pairing_error(path, *args, **kwargs):
                if str(path) == str(pairing):
                    raise OSError(71, "Protocol error")
                return real_open(path, *args, **kwargs)

            with (
                patch.object(main, "DONGLE_PAIRING_GLOB", str(pairing)),
                patch.object(main.errno, "EPROTO", 71),
                patch("builtins.open", side_effect=pairing_error),
            ):
                result = asyncio.run(main.Plugin().enable_pairing())
        self.assertFalse(result["success"])
        self.assertIn("USB", result["error"])
        self.assertIn("reconnect", result["error"].lower())
        self.assertIn("71", result["error"])
        self.assertTrue(result["recovery_available"])

    def test_usb_detected_without_driver_has_specific_guidance(self):
        with tempfile.TemporaryDirectory() as temp:
            device = Path(temp) / "1-1"
            device.mkdir()
            (device / "idVendor").write_text("045e")
            (device / "idProduct").write_text("02fe")
            with (
                patch.object(main, "DONGLE_PAIRING_GLOB", str(Path(temp) / "pairing")),
                patch.object(
                    main, "USB_DEVICE_GLOB", str(Path(temp) / "*" / "idVendor")
                ),
            ):
                result = asyncio.run(main.Plugin().get_pairing_status())
        self.assertFalse(result["available"])
        self.assertIn("USB", result["error"])
        self.assertIn("driver", result["error"].lower())

    def test_other_microsoft_usb_device_is_not_reported_as_a_dongle(self):
        with tempfile.TemporaryDirectory() as temp:
            device = Path(temp) / "1-1"
            device.mkdir()
            (device / "idVendor").write_text("045e")
            (device / "idProduct").write_text("1234")
            with patch.object(
                main, "USB_DEVICE_GLOB", str(Path(temp) / "*" / "idVendor")
            ):
                message = main._dongle_unavailable_message()
        self.assertNotIn("detected by USB", message)

    def test_driver_status_is_filtered_to_running_kernel(self):
        calls = []

        def run(args, **kwargs):
            calls.append(args)
            if args[0] == "uname":
                return subprocess.CompletedProcess(
                    args, 0, stdout="current-kernel\n", stderr=""
                )
            if "-k" in args and "current-kernel" in args:
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(
                args, 0, stdout="old-kernel: installed", stderr=""
            )

        with patch.object(main.subprocess, "run", side_effect=run):
            result = asyncio.run(main.Plugin().get_install_status())
        self.assertFalse(result["fully_installed"])
        self.assertTrue(all("-k" in call for call in calls if call[0] == "dkms"))

    def test_kernel_change_is_not_hidden_when_current_kernel_has_no_driver(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "installed_kernel_version").write_text("old-kernel")
            plugin = main.Plugin()
            with (
                patch.dict(os.environ, {"DECKY_PLUGIN_SETTINGS_DIR": temp}),
                patch.object(
                    plugin,
                    "get_install_status",
                    new=AsyncMock(return_value={"fully_installed": False}),
                ),
                patch.object(
                    main.subprocess,
                    "run",
                    return_value=subprocess.CompletedProcess(
                        [], 0, stdout="new-kernel\n", stderr=""
                    ),
                ),
                patch.object(main.decky, "emit", new=AsyncMock(), create=True) as emit,
            ):
                asyncio.run(plugin._check_kernel_mismatch())
        emit.assert_awaited_once_with(
            "kernel_update_detected", "old-kernel", "new-kernel"
        )


class DongleRefreshTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.pairing = self.root / "driver" / "pairing"
        self.driver = self.root / "xone-dongle"
        self.driver.mkdir()
        self.bind = self.driver / "bind"
        self.unbind = self.driver / "unbind"
        self.bind.write_text("")
        self.unbind.write_text("")
        self.patches = [
            patch.object(main, "USB_DEVICE_GLOB", str(self.root / "*" / "idVendor")),
            patch.object(main, "DONGLE_PAIRING_GLOB", str(self.pairing)),
            patch.object(main, "XONE_DRIVER_BIND", str(self.bind), create=True),
            patch.object(main, "XONE_DRIVER_UNBIND", str(self.unbind), create=True),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def device(self, name, vendor="045e", product="02fe"):
        device = self.root / name
        device.mkdir()
        for attribute, value in {
            "idVendor": vendor,
            "idProduct": product,
            "busnum": "1",
            "devnum": "4",
        }.items():
            (device / attribute).write_text(value)
        (device / f"{name}:1.0").mkdir()
        return device

    def test_only_matching_dongle_is_reprobed_and_driver_is_checked(self):
        dongle = self.device("1-1")
        self.device("1-2", vendor="1234", product="5678")

        async def driver_detected(_delay):
            (dongle / "1-1:1.0" / "driver").symlink_to(
                self.driver, target_is_directory=True
            )
            (dongle / "1-1:1.0" / "pairing").write_text("0")

        with patch.object(
            main.asyncio, "sleep", new_callable=AsyncMock, side_effect=driver_detected
        ):
            result = asyncio.run(main.Plugin().refresh_dongle())
        self.assertTrue(result["success"])
        self.assertEqual(self.bind.read_text(), "1-1:1.0")

    def test_absent_multiple_or_already_detected_adapters_are_not_reprobed(self):
        absent = asyncio.run(main.Plugin().refresh_dongle())
        self.assertFalse(absent["success"])
        self.assertIn("driver cannot be refreshed", absent["error"])
        self.assertIn("adapter itself", absent["error"])
        self.assertEqual(self.unbind.read_text(), "")
        self.device("1-1")
        self.device("1-2")
        self.assertFalse(asyncio.run(main.Plugin().refresh_dongle())["success"])
        self.pairing.parent.mkdir()
        self.pairing.write_text("0")
        self.assertFalse(asyncio.run(main.Plugin().refresh_dongle())["success"])
        self.assertEqual(self.bind.read_text(), "")

    def test_adapter_bound_to_another_driver_is_never_unbound(self):
        device = self.device("1-1")
        other_driver = self.root / "other-driver"
        other_driver.mkdir()
        (device / "1-1:1.0" / "driver").symlink_to(other_driver)
        result = asyncio.run(main.Plugin().refresh_dongle())
        self.assertFalse(result["success"])
        self.assertEqual(self.bind.read_text(), "")
        self.assertTrue((device / "1-1:1.0" / "driver").is_symlink())

    def test_protocol_error_never_unbinds_a_different_driver(self):
        device = self.device("1-1")
        interface = device / "1-1:1.0"
        pairing = interface / "pairing"
        pairing.write_text("0")
        other_driver = self.root / "other-driver"
        other_driver.mkdir()
        (interface / "driver").symlink_to(other_driver, target_is_directory=True)
        plugin = main.Plugin()
        plugin._recovery_interface = str(interface)
        plugin._recovery_identity = main._usb_device_identity(str(device))
        with patch.object(main, "DONGLE_PAIRING_GLOB", str(pairing)):
            result = asyncio.run(plugin.refresh_dongle())
        self.assertFalse(result["success"])
        self.assertEqual(self.unbind.read_text(), "")
        self.assertEqual((interface / "driver").resolve(), other_driver)

    def test_protocol_error_enables_recovery_for_failed_interface_only(self):
        device = self.device("1-1")
        interface = device / "1-1:1.0"
        pairing = interface / "pairing"
        pairing.write_text("0")
        (interface / "driver").symlink_to(self.driver, target_is_directory=True)
        plugin = main.Plugin()
        real_open = open

        def pairing_error(path, *args, **kwargs):
            if str(path) == str(pairing):
                raise OSError(errno.EPROTO, "Protocol error")
            return real_open(path, *args, **kwargs)

        with (
            patch.object(main, "DONGLE_PAIRING_GLOB", str(pairing)),
            patch("builtins.open", side_effect=pairing_error),
        ):
            error = asyncio.run(plugin.enable_pairing())
        self.assertTrue(error["recovery_available"])
        with patch.object(main, "DONGLE_PAIRING_GLOB", str(pairing)):
            status = asyncio.run(plugin.get_pairing_status())
        self.assertTrue(status["recovery_available"])
        self.assertIn("Unplug and reconnect the Xbox adapter", status["error"])
        self.assertIn("71", status["error"])

    def test_pairing_error_stays_visible_until_adapter_changes_or_pairing_succeeds(
        self,
    ):
        device = self.device("1-1")
        interface = device / "1-1:1.0"
        pairing = interface / "pairing"
        pairing.write_text("0")
        plugin = main.Plugin()
        real_open = open
        pairing_writes = []

        def fake_open(path, mode="r", *args, **kwargs):
            if str(path) == str(pairing) and mode == "w":
                pairing_writes.append(path)
                raise OSError(errno.EREMOTEIO, "Remote I/O error")
            return real_open(path, mode, *args, **kwargs)

        with patch.object(main, "DONGLE_PAIRING_GLOB", str(pairing)):
            with patch("builtins.open", side_effect=fake_open):
                result = asyncio.run(plugin.enable_pairing())
                status = asyncio.run(plugin.get_pairing_status())
            self.assertFalse(result["success"])
            self.assertIn("121", result["error"])
            self.assertEqual(status["error"], result["error"])
            self.assertEqual(len(pairing_writes), 1)

            asyncio.run(plugin.disable_pairing())
            self.assertIn("error", asyncio.run(plugin.get_pairing_status()))
            (device / "devnum").write_text("5")
            status = asyncio.run(plugin.get_pairing_status())
            self.assertNotIn("error", status)
            self.assertFalse(status["recovery_available"])

            plugin._record_pairing_error(
                OSError(errno.EPROTO, "Protocol error"), str(pairing)
            )
            self.assertTrue(asyncio.run(plugin.enable_pairing())["success"])
            self.assertNotIn("error", asyncio.run(plugin.get_pairing_status()))

    def test_recovery_rebinds_only_failed_xone_interface(self):
        device = self.device("1-1")
        interface = device / "1-1:1.0"
        pairing = interface / "pairing"
        pairing.write_text("0")
        (interface / "driver").symlink_to(self.driver, target_is_directory=True)
        other = self.device("1-2", vendor="28de", product="1102")
        steam_driver = self.root / "hid-steam"
        steam_driver.mkdir()
        (other / "1-2:1.0" / "driver").symlink_to(
            steam_driver, target_is_directory=True
        )
        plugin = main.Plugin()
        writes = []
        real_open = open

        class FakeSysfsWrite:
            def __init__(self, path):
                self.path = path

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def write(self, value):
                writes.append((self.path, value))
                if self.path == str(self_unbind):
                    (interface / "driver").unlink()
                    pairing.unlink()
                else:
                    (interface / "driver").symlink_to(
                        self_driver, target_is_directory=True
                    )
                    pairing.write_text("0")
                return len(value)

        self_driver = self.driver
        self_unbind = self.unbind

        def fake_open(path, mode="r", *args, **kwargs):
            if str(path) == str(pairing) and mode == "w":
                raise OSError(errno.EPROTO, "Protocol error")
            if str(path) in (str(self.bind), str(self.unbind)) and mode == "w":
                return FakeSysfsWrite(str(path))
            return real_open(path, mode, *args, **kwargs)

        with (
            patch.object(main, "DONGLE_PAIRING_GLOB", str(pairing)),
            patch("builtins.open", side_effect=fake_open),
        ):
            error = asyncio.run(plugin.enable_pairing())
            self.assertTrue(error["recovery_available"])
            self.assertTrue(
                asyncio.run(plugin.get_pairing_status())["recovery_available"]
            )
            result = asyncio.run(plugin.refresh_dongle())
            status_after_refresh = asyncio.run(plugin.get_pairing_status())
        self.assertTrue(result["success"])
        self.assertIn("Unplug and reconnect", status_after_refresh["error"])
        self.assertEqual(
            writes, [(str(self.unbind), "1-1:1.0"), (str(self.bind), "1-1:1.0")]
        )
        self.assertEqual((other / "1-2:1.0" / "driver").resolve(), steam_driver)

    def test_already_bound_adapter_without_protocol_error_is_untouched(self):
        device = self.device("1-1")
        interface = device / "1-1:1.0"
        pairing = interface / "pairing"
        pairing.write_text("0")
        (interface / "driver").symlink_to(self.driver, target_is_directory=True)
        with patch.object(main, "DONGLE_PAIRING_GLOB", str(pairing)):
            result = asyncio.run(main.Plugin().refresh_dongle())
        self.assertFalse(result["success"])
        self.assertEqual(self.unbind.read_text(), "")

    def test_replaced_adapter_is_not_rebound_after_old_protocol_error(self):
        device = self.device("1-1")
        interface = device / "1-1:1.0"
        pairing = interface / "pairing"
        pairing.write_text("0")
        (interface / "driver").symlink_to(self.driver, target_is_directory=True)
        plugin = main.Plugin()
        plugin._recovery_interface = str(interface)
        plugin._recovery_identity = (-1, -1)
        with patch.object(main, "DONGLE_PAIRING_GLOB", str(pairing)):
            self.assertFalse(
                asyncio.run(plugin.get_pairing_status())["recovery_available"]
            )
            result = asyncio.run(plugin.refresh_dongle())
        self.assertFalse(result["success"])
        self.assertEqual(self.unbind.read_text(), "")

    def test_unbind_failure_is_reported_without_binding(self):
        device = self.device("1-1")
        interface = device / "1-1:1.0"
        pairing = interface / "pairing"
        pairing.write_text("0")
        (interface / "driver").symlink_to(self.driver, target_is_directory=True)
        plugin = main.Plugin()
        plugin._recovery_interface = str(interface)
        plugin._recovery_identity = main._usb_device_identity(str(device))
        real_open = open

        def fake_open(path, mode="r", *args, **kwargs):
            if str(path) == str(self.unbind) and mode == "w":
                raise PermissionError("driver unbind denied")
            return real_open(path, mode, *args, **kwargs)

        with (
            patch.object(main, "DONGLE_PAIRING_GLOB", str(pairing)),
            patch("builtins.open", side_effect=fake_open),
        ):
            result = asyncio.run(plugin.refresh_dongle())
        self.assertFalse(result["success"])
        self.assertIn("driver unbind denied", result["error"])
        self.assertEqual(self.bind.read_text(), "")
        self.assertEqual((interface / "driver").resolve(), self.driver)

    def test_adapter_replaced_during_unbind_is_not_rebound(self):
        device = self.device("1-1")
        interface = device / "1-1:1.0"
        pairing = interface / "pairing"
        pairing.write_text("0")
        (interface / "driver").symlink_to(self.driver, target_is_directory=True)
        plugin = main.Plugin()
        plugin._recovery_interface = str(interface)
        plugin._recovery_identity = main._usb_device_identity(str(device))
        real_open = open

        class FakeUnbind:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def write(self, value):
                (interface / "driver").unlink()
                pairing.unlink()
                (device / "devnum").write_text("5")
                return len(value)

        def fake_open(path, mode="r", *args, **kwargs):
            if str(path) == str(self.unbind) and mode == "w":
                return FakeUnbind()
            return real_open(path, mode, *args, **kwargs)

        with (
            patch.object(main, "DONGLE_PAIRING_GLOB", str(pairing)),
            patch("builtins.open", side_effect=fake_open),
        ):
            result = asyncio.run(plugin.refresh_dongle())
        self.assertFalse(result["success"])
        self.assertIn("changed", result["error"])
        self.assertEqual(self.bind.read_text(), "")

    def test_ambiguous_interface_is_not_reprobed(self):
        device = self.device("1-1")
        (device / "1-1:1.1").mkdir()
        result = asyncio.run(main.Plugin().refresh_dongle())
        self.assertFalse(result["success"])
        self.assertEqual(self.bind.read_text(), "")

    def test_device_removed_during_discovery_is_not_reprobed(self):
        device = self.device("1-1")
        with patch.object(main, "_dongle_usb_devices", side_effect=[[str(device)], []]):
            result = asyncio.run(main.Plugin().refresh_dongle())
        self.assertFalse(result["success"])
        self.assertEqual(self.bind.read_text(), "")

    def test_interface_pointing_outside_adapter_is_not_reprobed(self):
        device = self.device("1-1")
        interface = device / "1-1:1.0"
        interface.rmdir()
        other = self.root / "other-interface"
        other.mkdir()
        interface.symlink_to(other, target_is_directory=True)
        result = asyncio.run(main.Plugin().refresh_dongle())
        self.assertFalse(result["success"])
        self.assertEqual(self.bind.read_text(), "")

    def test_missing_driver_is_reported_without_reprobing(self):
        self.device("1-1")
        self.bind.unlink()
        result = asyncio.run(main.Plugin().refresh_dongle())
        self.assertFalse(result["success"])
        self.assertIn("not loaded", result["error"])
        self.assertFalse(self.bind.exists())

    def test_concurrent_refreshes_do_not_repeat_the_probe(self):
        dongle = self.device("1-1")
        plugin = main.Plugin()

        async def run():
            started = asyncio.Event()
            release = asyncio.Event()

            async def delay(_seconds):
                started.set()
                await release.wait()
                (dongle / "1-1:1.0" / "driver").symlink_to(
                    self.driver, target_is_directory=True
                )
                (dongle / "1-1:1.0" / "pairing").write_text("0")

            with patch.object(main.asyncio, "sleep", side_effect=delay):
                first = asyncio.create_task(plugin.refresh_dongle())
                await started.wait()
                second = await plugin.refresh_dongle()
                release.set()
                return await first, second

        first, second = asyncio.run(run())
        self.assertTrue(first["success"])
        self.assertFalse(second["success"])
        self.assertIn("already in progress", second["error"])
        self.assertEqual(self.bind.read_text(), "1-1:1.0")

    def test_reprobe_without_driver_recovery_is_reported_as_failure(self):
        self.device("1-1")
        with patch.object(main.asyncio, "sleep", new_callable=AsyncMock):
            result = asyncio.run(main.Plugin().refresh_dongle())
        self.assertFalse(result["success"])
        self.assertIn("not detected", result["error"].lower())

    def test_driver_detected_at_timeout_boundary_is_successful(self):
        dongle = self.device("1-1")
        attempts = 0

        async def delay(_seconds):
            nonlocal attempts
            attempts += 1
            if attempts == 35:
                (dongle / "1-1:1.0" / "driver").symlink_to(
                    self.driver, target_is_directory=True
                )
                (dongle / "1-1:1.0" / "pairing").write_text("0")

        with patch.object(main.asyncio, "sleep", side_effect=delay):
            result = asyncio.run(main.Plugin().refresh_dongle())
        self.assertTrue(result["success"])
        self.assertEqual(attempts, 35)


class InstallerRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        bash = shutil.which("bash")
        if os.name == "nt":
            git_bash = (
                Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
                / "Git"
                / "bin"
                / "bash.exe"
            )
            if git_bash.exists():
                bash = str(git_bash)
        if not bash:
            raise unittest.SkipTest("bash is unavailable")
        cls.bash = bash
        installer = (
            Path(__file__).resolve().parents[1] / "defaults" / "scripts" / "install.sh"
        )
        script = installer.read_text()
        cls.script = script.rsplit('main "$@"', 1)[0].replace(
            "/etc/modules-load.d", "$TEST_MODULES_DIR"
        )
        cls.script = cls.script.replace(
            "/usr/src/xpad-noone-$XPAD_NOONE_VERSION",
            "$XONE_TEST_DIR/src/xpad-noone-$XPAD_NOONE_VERSION",
        )

    def run_script(self, commands, temp):
        env = os.environ.copy()
        env["XONE_TEST_DIR"] = str(temp)
        setup = """
if command -v cygpath >/dev/null 2>&1; then
    XONE_TEST_DIR=$(cygpath -u "$XONE_TEST_DIR")
fi
TEST_MODULES_DIR="$XONE_TEST_DIR/modules"
XONE_LOCAL_REPO="$XONE_TEST_DIR/repo"
XPAD_NOONE_LOCAL_REPO="$XONE_TEST_DIR/xpad-repo"
"""
        harness = temp / "installer-test.sh"
        harness.write_text(self.script + setup + commands)
        return subprocess.run(
            [self.bash, str(harness)],
            capture_output=True,
            text=True,
            env=env,
        )

    def test_existing_driver_still_checks_missing_firmware(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            firmware = root / "repo" / "install" / "firmware.sh"
            firmware.parent.mkdir(parents=True)
            firmware.write_text("#!/bin/bash\necho firmware-checked\n")
            firmware.chmod(0o755)
            result = self.run_script(
                'dkms() { echo "xone, 1, kernel: installed"; }\ninstall_xone\n', root
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("firmware-checked", result.stdout)

    def test_autoload_configuration_is_written_when_modules_already_loaded(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            modules = root / "modules"
            modules.mkdir()
            result = self.run_script(
                'lsmod() { printf "xone_dongle\\nxpad_noone\\n"; }\nload_modules\n',
                root,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                (modules / "xone-dongle.conf").read_text().strip(), "xone-dongle"
            )
            self.assertEqual(
                (modules / "xpad-noone.conf").read_text().strip(), "xpad-noone"
            )

    def test_module_load_failure_is_not_reported_as_success(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "modules").mkdir()
            result = self.run_script(
                "lsmod() { return 0; }\nmodprobe() { return 1; }\nload_modules\n", root
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Failed to load", result.stderr)

    def test_retry_uses_existing_xpad_source_without_nesting_it(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "src" / "xpad-noone-1.0"
            source.mkdir(parents=True)
            (root / "xpad-repo").mkdir()
            result = self.run_script(
                'dkms() { if [ "$1" = status ]; then return 0; fi; }\n'
                "modprobe() { return 0; }\ninstall_xpad_noone\n",
                root,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((source / "xpad-repo").exists())

    def test_keyring_population_failure_is_not_ignored(self):
        with tempfile.TemporaryDirectory() as temp:
            result = self.run_script(
                'pacman-key() { if [ "$1" = "--populate" ]; then echo "gpg failure" >&2; return 1; fi; }\ninit_pacman\n',
                Path(temp),
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("gpg failure", result.stderr)

    def test_kernel_upgrade_preserves_pacman_error(self):
        with tempfile.TemporaryDirectory() as temp:
            result = self.run_script(
                "running_kernel_pkg() { echo linux-neptune-1; }\n"
                'pacman() { if [ "$1" = "-S" ]; then echo "gpg failure" >&2; return 1; fi; }\n'
                'check_kernel_header_mismatch "Your kernel headers for kernel test cannot be found"\n',
                Path(temp),
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("gpg failure", result.stderr)

    def test_reboot_required_stops_install_and_restores_readonly(self):
        with tempfile.TemporaryDirectory() as temp:
            result = self.run_script(
                "check_readonly_state() { :; }\n"
                "disable_readonly() { :; }\n"
                "restore_readonly() { echo readonly-restored; }\n"
                "init_pacman() { :; }\n"
                "fix_fakeroot_conf() { :; }\n"
                "install_linux_headers() { :; }\n"
                "install_packages() { :; }\n"
                "setup_xone_repo() { :; }\n"
                "setup_xpad_noone_repo() { :; }\n"
                "install_xone() { echo REBOOT_REQUIRED; return 100; }\n"
                "install_xpad_noone() { echo unexpected-install; }\n"
                "main\n",
                Path(temp),
            )
        self.assertEqual(result.returncode, 100)
        self.assertIn("REBOOT_REQUIRED", result.stdout)
        self.assertIn("readonly-restored", result.stdout)
        self.assertNotIn("unexpected-install", result.stdout)


if __name__ == "__main__":
    unittest.main()
