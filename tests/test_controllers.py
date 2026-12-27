import asyncio
import importlib
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

sys.modules.setdefault("decky", types.SimpleNamespace(logger=Mock()))
main = importlib.import_module("main")


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.interface = self.root / "dongle"
        self.interface.mkdir()
        (self.interface / "pairing").write_text("0")
        self.pairing_glob = patch.object(
            main, "DONGLE_PAIRING_GLOB", str(self.root / "*" / "pairing")
        )
        self.pairing_glob.start()
        self.addCleanup(self.pairing_glob.stop)

    def client(self, name, driver="xone-gip-gamepad"):
        client = self.interface / name.split(".")[0] / name
        client.mkdir(parents=True)
        driver_dir = self.root / driver
        driver_dir.mkdir(exist_ok=True)
        (client / "driver").symlink_to(driver_dir)
        return client

    def test_lists_only_wireless_gamepads_with_battery_and_firmware(self):
        client = self.client("gip0.0")
        battery = client / "power_supply" / "gip0.0"
        battery.mkdir(parents=True)
        (battery / "capacity_level").write_text("Normal\n")
        (client / "firmware_version").write_text("5.13.3146.0\n")
        self.client("gip1.0", "xone-gip-headset")
        self.client("gip2.0")
        other = self.root / "wired" / "gip3" / "gip3.0"
        other.mkdir(parents=True)
        (other / "driver").symlink_to(self.root / "xone-gip-gamepad")

        result = asyncio.run(main.Plugin().get_controllers())
        self.assertEqual(
            result,
            {
                "available": True,
                "controllers": [
                    {
                        "id": "gip0.0",
                        "battery": "Normal",
                        "firmware": "5.13.3146.0",
                        "input_available": False,
                    },
                    {
                        "id": "gip2.0",
                        "battery": "Unknown",
                        "firmware": "Unknown",
                        "input_available": False,
                    },
                ],
            },
        )

    def test_missing_optional_data_and_dongle_disconnect(self):
        self.client("gip0.0")
        result = asyncio.run(main.Plugin().get_controllers())
        self.assertEqual(result["controllers"][0]["battery"], "Unknown")
        self.assertEqual(result["controllers"][0]["firmware"], "Unknown")
        (self.interface / "pairing").unlink()
        self.assertEqual(
            asyncio.run(main.Plugin().get_controllers()),
            {"available": False, "controllers": []},
        )

    def test_read_error_is_not_reported_as_zero_controllers(self):
        self.client("gip0.0")
        with patch.object(
            main, "_read_optional", side_effect=PermissionError("denied")
        ):
            result = asyncio.run(main.Plugin().get_controllers())
        self.assertEqual(result, {"error": "denied"})

    def test_identify_targets_selected_input_and_cleans_up(self):
        self.client("gip0.0")
        client = self.client("gip1.0")
        event = client / "input" / "input2" / "event7"
        event.mkdir(parents=True)
        (event / "dev").write_text("13:71")
        calls = []

        def ioctl(fd, request, arg, *args):
            calls.append((fd, request))
            if isinstance(arg, bytearray):
                effect = main.FFEffect.from_buffer(arg)
                self.assertEqual(effect.type, 0x50)
                self.assertEqual(effect.id, -1)
                self.assertEqual(effect.replay_length, 700)
                self.assertEqual(effect.effect.rumble.strong_magnitude, 0xFFFF)
                self.assertEqual(effect.effect.rumble.weak_magnitude, 0xFFFF)
                effect.id = 3
            else:
                self.assertEqual(arg, 3)

        with (
            patch("fcntl.ioctl", side_effect=ioctl),
            patch.object(main.os, "open", return_value=42) as open_device,
            patch.object(
                main.os,
                "fstat",
                return_value=types.SimpleNamespace(st_rdev=os.makedev(13, 71)),
            ),
            patch.object(
                main.os, "write", side_effect=lambda fd, data: len(data)
            ) as write,
            patch.object(main.os, "close") as close,
            patch.object(main.asyncio, "sleep", new_callable=AsyncMock),
        ):
            result = asyncio.run(main.Plugin().identify_controller("gip1.0"))
        self.assertEqual(result, {"success": True})
        self.assertEqual(open_device.call_args.args[0], "/dev/input/event7")
        self.assertEqual(
            main.struct.unpack("@llHHi", write.call_args.args[1])[2:], (0x15, 3, 1)
        )
        self.assertEqual(calls, [(42, 0x40304580), (42, 0x40044581)])
        close.assert_any_call(42)

    def test_identify_surfaces_rumble_errors_and_closes_input(self):
        client = self.client("gip0.0")
        event = client / "input" / "input0" / "event0"
        event.mkdir(parents=True)
        (event / "dev").write_text("13:64")
        with (
            patch.object(main.os, "open", return_value=42),
            patch.object(
                main.os,
                "fstat",
                return_value=types.SimpleNamespace(st_rdev=os.makedev(13, 64)),
            ),
            patch.object(main.os, "close") as close,
            patch("fcntl.ioctl", side_effect=OSError("Rumble unavailable")),
        ):
            result = asyncio.run(main.Plugin().identify_controller("gip0.0"))
        self.assertEqual(result, {"success": False, "error": "Rumble unavailable"})
        close.assert_any_call(42)

    def test_identify_refuses_reused_or_missing_input(self):
        client = self.client("gip0.0")
        self.assertFalse(
            asyncio.run(main.Plugin().identify_controller("gip1.0"))["success"]
        )
        self.assertFalse(
            asyncio.run(main.Plugin().identify_controller("gip0.0"))["success"]
        )
        event = client / "input" / "input0" / "event0"
        event.mkdir(parents=True)
        (event / "dev").write_text("13:64")
        with (
            patch.object(main.os, "open", return_value=42),
            patch.object(
                main.os,
                "fstat",
                return_value=types.SimpleNamespace(st_rdev=os.makedev(13, 65)),
            ),
            patch.object(main.os, "close") as close,
            patch("fcntl.ioctl") as ioctl,
        ):
            result = asyncio.run(main.Plugin().identify_controller("gip0.0"))
        self.assertFalse(result["success"])
        ioctl.assert_not_called()
        close.assert_any_call(42)

    def test_input_check_requires_an_observed_button_or_axis_event(self):
        client = self.client("gip0.0")
        event = client / "input" / "input0" / "event0"
        event.mkdir(parents=True)
        button = main.struct.pack("@llHHi", 0, 0, 1, 304, 1)
        sync = main.struct.pack("@llHHi", 0, 0, 0, 0, 0)
        with (
            patch.object(main.os, "open", return_value=42),
            patch.object(main.os, "read", return_value=sync + button),
            patch.object(main.os, "close") as close,
            patch.object(main.select, "select", return_value=([42], [], [])),
        ):
            result = asyncio.run(main.Plugin().check_controller_input("gip0.0"))
        self.assertTrue(result["success"])
        self.assertIn("1 event", result["message"])
        close.assert_any_call(42)

    def test_input_check_reports_connected_but_inactive_controller(self):
        client = self.client("gip0.0")
        (client / "input" / "input0" / "event0").mkdir(parents=True)
        with (
            patch.object(main.os, "open", return_value=42),
            patch.object(main.select, "select", return_value=([], [], [])),
            patch.object(main, "INPUT_CHECK_TIMEOUT_SECONDS", 0.01),
            patch.object(main.os, "close") as close,
        ):
            result = asyncio.run(main.Plugin().check_controller_input("gip0.0"))
        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "INPUT_NOT_OBSERVED")
        close.assert_any_call(42)


if __name__ == "__main__":
    unittest.main()
