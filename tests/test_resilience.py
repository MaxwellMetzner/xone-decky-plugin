import asyncio
import errno
import importlib
import os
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
            (device / "idVendor").write_text("045e")
            (device / "idProduct").write_text("02fe")
            driver = Path(temp) / "xone-dongle"
            driver.mkdir()
            (interface / "driver").symlink_to(driver, target_is_directory=True)
            pairing = interface / "pairing"
            pairing.write_text("0")
            real_open = open

            def pairing_error(path, *args, **kwargs):
                if str(path) == str(pairing):
                    raise OSError(71, "Protocol error")
                return real_open(path, *args, **kwargs)

            with (
                patch.object(main, "DONGLE_PAIRING_GLOB", str(pairing)),
                patch.object(
                    main, "USB_DEVICE_GLOB", str(Path(temp) / "*" / "idVendor")
                ),
                patch.object(main, "XONE_DRIVER_BIND", str(driver / "bind")),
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

        with (
            patch.object(main.runtime, "run", new=AsyncMock(side_effect=run)),
            patch.object(
                main.os,
                "uname",
                return_value=types.SimpleNamespace(release="current-kernel"),
            ),
        ):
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
                    main.os,
                    "uname",
                    return_value=types.SimpleNamespace(release="new-kernel"),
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
            patch.object(main.diagnostics, "command", return_value=(0, "")),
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

    def test_connect_never_detaches_a_returned_driver(self):
        dongle = self.device("1-1")
        interface = dongle / "1-1:1.0"
        target = main.diagnostics.inventory(self.root)[0]
        (interface / "driver").symlink_to(self.driver)
        plugin = main.Plugin()
        with patch.object(plugin, "_recovery_matches", return_value=True):
            result = asyncio.run(plugin.refresh_dongle(target, True))
        self.assertEqual(result["code"], "ADAPTER_CHANGED")
        self.assertEqual(self.unbind.read_text(), "")
        self.assertEqual(self.bind.read_text(), "")

    def test_connect_rechecks_configuration_and_active_clients(self):
        dongle = self.device("1-1")
        interface = dongle / "1-1:1.0"
        target = main.diagnostics.inventory(self.root)[0]
        (dongle / "bConfigurationValue").write_text("1")
        (dongle / "authorized").write_text("1")
        (interface / "authorized").write_text("1")
        for path, changed in [
            (dongle / "bConfigurationValue", "2"),
            (dongle / "authorized", "0"),
            (interface / "authorized", "0"),
            (interface / "active_clients", "Active clients: 1"),
        ]:
            path.write_text(changed)
            result = asyncio.run(main.Plugin().refresh_dongle(target, True))
            self.assertEqual(result["code"], "REFRESH_STOPPED")
            path.write_text("1")
        self.assertEqual(self.bind.read_text(), "")
        self.assertEqual(self.unbind.read_text(), "")

    def test_only_matching_dongle_is_reprobed_and_driver_is_checked(self):
        dongle = self.device("1-1")
        self.device("1-2", vendor="28de", product="1142")
        (dongle / "bConfigurationValue").write_text("1")
        (dongle / "authorized").write_text("1")
        (dongle / "1-1:1.0/authorized").write_text("1")

        async def driver_detected(_delay):
            if (dongle / "1-1:1.0" / "driver").is_symlink():
                return
            (dongle / "1-1:1.0" / "driver").symlink_to(
                self.driver, target_is_directory=True
            )
            (dongle / "1-1:1.0" / "pairing").write_text("0")

        with patch.object(
            main.asyncio, "sleep", new_callable=AsyncMock, side_effect=driver_detected
        ):
            target = main.diagnostics.inventory(self.root)[0]
            result = asyncio.run(main.Plugin().refresh_dongle(target, True))
        self.assertTrue(result["success"])
        self.assertEqual(result["code"], "DRIVER_BOUND_UNVERIFIED")
        self.assertEqual(self.bind.read_text(), "1-1:1.0")

    def test_legacy_refresh_waits_for_late_firmware_failure_and_records_it(self):
        # The real Deck's rebind returned in milliseconds, firmware failed 5.137 s later.
        device = self.device("1-1.3", product="02e6")
        interface = device / "1-1.3:1.0"
        plugin = main.Plugin()
        observed = []
        plugin._diagnostic_recorder = Mock()
        plugin._observe = AsyncMock()

        async def delay(seconds):
            observed.append(seconds)
            if len(observed) == 1:
                (interface / "driver").symlink_to(self.driver)
                (interface / "pairing").write_text("0")

        def journal(argv):
            self.assertEqual(argv[0], "journalctl")
            records = (
                "[0.001] usb 1-1.3: new high-speed USB device number 4 using xhci_hcd\n"
            )
            if sum(observed) >= 6:
                records += (
                    f"[{main.time.monotonic():.6f}] xone-dongle 1-1.3:1.0: "
                    "xone_dongle_fw_load: load firmware failed: -71"
                )
            return 0, records

        with (
            patch.object(main.asyncio, "sleep", side_effect=delay),
            patch.object(main.diagnostics, "command", side_effect=journal),
        ):
            result = asyncio.run(plugin.refresh_dongle())
        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "REFRESH_INIT_FAILED")
        self.assertEqual(result["errno"], 71)
        self.assertEqual(plugin._operation["stage"], "failed")
        self.assertEqual(plugin._observe.await_args.args[-1]["code"], result["code"])
        self.assertEqual(self.unbind.read_text(), "")
        self.assertEqual(self.bind.read_text(), "1-1.3:1.0")

    def test_init_state_pending_then_error_is_not_binding_success(self):
        interface = self.device("1-1") / "1-1:1.0"
        steps = iter(("pending", "error"))

        async def delay(seconds):
            if not (interface / "driver").is_symlink():
                (interface / "driver").symlink_to(self.driver)
                (interface / "pairing").write_text("0")
            (interface / "init_state").write_text(next(steps))

        with patch.object(main.asyncio, "sleep", side_effect=delay):
            result = asyncio.run(main.Plugin().refresh_dongle())
        self.assertEqual(result["code"], "REFRESH_INIT_FAILED")
        self.assertFalse(result["success"])

    def test_pending_initialization_stops_at_budget_with_unknown_outcome(self):
        interface = self.device("1-1") / "1-1:1.0"
        plugin = main.Plugin()

        async def delay(seconds):
            if not (interface / "driver").is_symlink():
                (interface / "driver").symlink_to(self.driver)
                (interface / "init_state").write_text("pending")

        with patch.object(main.asyncio, "sleep", side_effect=delay) as sleep:
            result = asyncio.run(plugin.refresh_dongle())
        self.assertEqual(sleep.await_count, main.REFRESH_TIMEOUT_SECONDS)
        self.assertEqual(result["code"], "REFRESH_UNCONFIRMED")
        self.assertEqual(plugin._operation["stage"], "outcome_unknown")
        self.assertEqual(self.unbind.read_text(), "")

    def test_suspend_during_refresh_invalidates_verification(self):
        interface = self.device("1-1") / "1-1:1.0"
        with patch.object(main.runtime, "sleep_offset", return_value=0) as offset:

            async def delay(seconds):
                offset.return_value = 16
                (interface / "driver").symlink_to(self.driver)
                (interface / "pairing").write_text("0")

            with patch.object(main.asyncio, "sleep", side_effect=delay):
                result = asyncio.run(main.Plugin().refresh_dongle())
        self.assertFalse(result["success"])
        self.assertIn("sleep state changed", result["error"])
        self.assertEqual(self.unbind.read_text(), "")

    def test_refresh_refuses_wireless_clients_even_before_gip_registration(self):
        interface = self.device("1-1") / "1-1:1.0"
        (interface / "driver").symlink_to(self.driver)
        pairing = interface / "pairing"
        pairing.write_text("0")
        plugin = main.Plugin()
        plugin._record_pairing_error(OSError(errno.EPROTO, "protocol"), str(pairing))
        for state in ("Active clients: 1\n", "unknown"):
            (interface / "active_clients").write_text(state)
            result = asyncio.run(plugin.refresh_dongle())
            self.assertFalse(result["success"])
            self.assertIn("wireless clients", result["error"])
            self.assertEqual(self.unbind.read_text(), "")
            self.assertEqual(self.bind.read_text(), "")

    def test_wireless_idle_requires_an_empty_table_if_present(self):
        count = "Active clients: 0"
        idle = count + "\n" + "\n".join(f"[{i:02}]\t[{i+8:02}]" for i in range(8))
        self.assertTrue(main._wireless_clients_idle(count))
        self.assertTrue(main._wireless_clients_idle(idle))
        for slot in range(16):
            self.assertFalse(
                main._wireless_clients_idle(
                    idle.replace(f"[{slot:02}]", f"[{slot:02}]*")
                )
            )
        for state in ("", idle[:-4], idle.replace("[15]", "[14]"), count + "\nunknown"):
            self.assertFalse(main._wireless_clients_idle(state))

    def test_refresh_rechecks_client_slots_during_association(self):
        interface = self.device("1-1") / "1-1:1.0"
        (interface / "driver").symlink_to(self.driver)
        pairing = interface / "pairing"
        pairing.write_text("0")
        plugin = main.Plugin()
        plugin._record_pairing_error(OSError(errno.EPROTO, "protocol"), str(pairing))
        clients = interface / "active_clients"
        idle = "Active clients: 0\n" + "".join(
            f"[{i:02}]\t[{i+8:02}]\n" for i in range(8)
        )
        clients.write_text(idle)

        def associate(*args):
            clients.write_text(idle.replace("[15]", "[15]*"))
            return 0

        with patch.object(
            main.runtime.RecoveryBudget, "reserve", side_effect=associate
        ) as reserve:
            result = asyncio.run(plugin.refresh_dongle())
        reserve.assert_called_once()
        self.assertFalse(result["success"])
        self.assertIn("wireless clients", result["error"])
        self.assertEqual(self.unbind.read_text(), "")
        self.assertEqual(self.bind.read_text(), "")

    def test_replacement_during_post_bind_log_check_is_not_accepted(self):
        device = self.device("1-1")
        interface = device / "1-1:1.0"

        async def attach(seconds):
            (interface / "driver").symlink_to(self.driver)
            (interface / "pairing").write_text("0")
            (interface / "init_state").write_text("ready")

        def replace(argv):
            (device / "devnum").write_text("7")
            return 0, ""

        with (
            patch.object(main.asyncio, "sleep", side_effect=attach),
            patch.object(main.diagnostics, "command", side_effect=replace),
        ):
            result = asyncio.run(main.Plugin().refresh_dongle())
        self.assertFalse(result["success"])
        self.assertIn("changed", result["error"])

    def test_refresh_confirmation_cannot_be_reused_after_replug(self):
        dongle = self.device("1-1")
        selected = main.diagnostics.inventory(self.root)[0]
        (dongle / "devnum").write_text("7")
        result = asyncio.run(main.Plugin().refresh_dongle(selected))
        self.assertEqual(result["code"], "ADAPTER_CHANGED")
        self.assertEqual(self.bind.read_text(), "")
        self.assertEqual(self.unbind.read_text(), "")

    def test_pairing_refuses_two_adapters_without_writing_either(self):
        attributes = []
        for name in ("1-1", "1-2"):
            iface = self.device(name) / f"{name}:1.0"
            (iface / "driver").symlink_to(self.driver)
            attributes.append(iface / "pairing")
            attributes[-1].write_text("0")
        with patch.object(
            main, "DONGLE_PAIRING_GLOB", str(self.root / "*" / "*" / "pairing")
        ):
            result = asyncio.run(main.Plugin().enable_pairing())
        self.assertFalse(result["success"])
        self.assertEqual([attr.read_text() for attr in attributes], ["0", "0"])

    def test_replacement_during_pairing_open_cannot_receive_write(self):
        device = self.device("1-1")
        interface = device / "1-1:1.0"
        (interface / "driver").symlink_to(self.driver)
        pairing = interface / "pairing"
        pairing.write_text("0")
        original = open

        def replace_on_open(path, *args, **kwargs):
            handle = original(path, *args, **kwargs)
            if path == str(pairing):
                (device / "devnum").write_text("5")
            return handle

        with (
            patch.object(main, "DONGLE_PAIRING_GLOB", str(pairing)),
            patch("builtins.open", side_effect=replace_on_open),
        ):
            result = asyncio.run(main.Plugin().enable_pairing())
        self.assertFalse(result["success"])
        self.assertEqual(pairing.read_text(), "0")

    def test_recovery_refuses_bound_and_unresolved_gip_clients(self):
        device = self.device("1-1")
        interface = device / "1-1:1.0"
        (interface / "driver").symlink_to(self.driver)
        client = interface / "gip0" / "gip0.0"
        client.mkdir(parents=True)
        plugin = main.Plugin()
        self.assertTrue(
            plugin._record_pairing_error(
                OSError(errno.EPROTO, "protocol"), str(interface / "pairing")
            )
        )
        gamepad = self.root / "xone-gip-gamepad"
        gamepad.mkdir()
        for bound in (False, True):
            if bound:
                (client / "driver").symlink_to(gamepad)
            result = asyncio.run(plugin.refresh_dongle())
            self.assertFalse(result["success"])
            self.assertIn("GIP client", result["error"])
            self.assertEqual(self.unbind.read_text(), "")
            self.assertEqual(self.bind.read_text(), "")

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
        (interface / "driver").symlink_to(self.driver, target_is_directory=True)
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

    def test_pairing_respects_optional_driver_init_state_at_write_time(self):
        interface = self.device("1-1") / "1-1:1.0"
        (interface / "driver").symlink_to(self.driver, target_is_directory=True)
        pairing = interface / "pairing"
        pairing.write_text("0")
        state = interface / "init_state"
        plugin = main.Plugin()
        with patch.object(main, "DONGLE_PAIRING_GLOB", str(pairing)):
            for value in ("pending", "stopping", "error", "unexpected", "x" * 257):
                state.write_text(value)
                status = asyncio.run(plugin.get_pairing_status())
                self.assertFalse(status["available"])
                result = asyncio.run(plugin.enable_pairing())
                self.assertFalse(result["success"])
                self.assertFalse(result["recovery_available"])
                self.assertEqual(pairing.read_text(), "0")
            state.write_text("ready")
            self.assertTrue(asyncio.run(plugin.get_pairing_status())["available"])
            state.write_text("error")
            self.assertFalse(asyncio.run(plugin.enable_pairing())["success"])
            self.assertEqual(pairing.read_text(), "0")
            state.write_text("ready")
            self.assertTrue(asyncio.run(plugin.enable_pairing())["success"])
            self.assertEqual(pairing.read_text(), "1")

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
            with patch.object(main.asyncio, "sleep", new_callable=AsyncMock):
                result = asyncio.run(plugin.refresh_dongle())
            status_after_refresh = asyncio.run(plugin.get_pairing_status())
        self.assertEqual(plugin._operation["stage"], "waiting_for_operator")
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

    def test_unbind_write_without_observed_disconnect_is_inconclusive(self):
        device = self.device("1-1")
        interface = device / "1-1:1.0"
        (interface / "driver").symlink_to(self.driver)
        pairing = interface / "pairing"
        pairing.write_text("0")
        plugin = main.Plugin()
        plugin._record_pairing_error(OSError(errno.EPROTO, "protocol"), str(pairing))
        with patch.object(main, "DONGLE_PAIRING_GLOB", str(pairing)):
            result = asyncio.run(plugin.refresh_dongle())
        self.assertFalse(result["success"])
        self.assertIn("verify", result["error"])
        self.assertEqual(self.bind.read_text(), "")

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
                if (dongle / "1-1:1.0" / "driver").is_symlink():
                    return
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


class DriverStatusTests(unittest.TestCase):
    def test_installed_requires_unambiguous_current_kernel_and_module(self):
        kernel = os.uname().release
        good = f"xone/unknown, {kernel}, x86_64: installed"
        for value in (
            good,
            good.replace("installed", "not installed"),
            good + "\n" + good,
            good.replace(kernel, "other"),
            good.replace("xone/", "unrelated/"),
        ):

            async def read(args, **kwargs):
                text = (
                    value
                    if "xone" in args
                    else good.replace("xone/unknown", "xpad-noone/1.0")
                )
                return subprocess.CompletedProcess(args, 0, text, "")

            with self.subTest(value=value), patch.object(main.runtime, "run", read):
                result = asyncio.run(main.Plugin().get_install_status())
                self.assertEqual(result["fully_installed"], value == good)
                self.assertEqual("error" in result, value != good)


if __name__ == "__main__":
    unittest.main()
