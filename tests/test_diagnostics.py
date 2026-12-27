import asyncio
import errno
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.modules.setdefault("decky", types.SimpleNamespace(logger=Mock()))
main = importlib.import_module("main")
d = main.diagnostics


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux sysfs fixtures")
class SnapshotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dev = self.root / "sys/bus/usb/devices/1-1.3"
        self.interface = self.dev / "1-1.3:1.0"
        self.interface.mkdir(parents=True)
        self.driver = self.root / "sys/bus/usb/drivers/xone-dongle"
        self.driver.mkdir(parents=True)
        (self.interface / "driver").symlink_to(self.driver)
        (self.root / "sys/module/xone_dongle").mkdir(parents=True)
        fw = self.root / "usr/lib/firmware/xone_dongle_02e6.bin"
        fw.parent.mkdir(parents=True)
        fw.touch()
        for name, value in dict(
            idVendor="045e",
            idProduct="02e6",
            devnum="4",
            busnum="1",
            authorized="1",
            bConfigurationValue="1",
        ).items():
            (self.dev / name).write_text(value)
        (self.interface / "pairing").write_text("0")
        self.dkms = (0, "")
        self.modinfo = (0, f"/lib/modules/{os.uname().release}/xone_dongle.ko")
        self.journal = (0, "")

    def run_probe(self, argv):
        return {"dkms": self.dkms, "modinfo": self.modinfo, "journalctl": self.journal}[
            argv[0]
        ]

    def snapshot(self):
        return d.collect(self.root, run=self.run_probe)

    def test_loaded_driver_uses_binary_note_and_ignores_private_attributes(self):
        folder = self.root / "sys/module/xone_dongle"
        notes = folder / "notes"
        notes.mkdir()
        note = notes / ".note.gnu.build-id"
        header = bytes.fromhex("040000001400000003000000474e5500")
        note.write_bytes(header + b"\xab" * 20)
        (folder / "version").write_text("unknown")
        (folder / "srcversion").write_text("a" * 23)
        snapshot = self.snapshot()
        self.assertEqual(snapshot["loaded_driver"]["build_id"], "ab" * 20)
        self.assertEqual(snapshot["loaded_driver"]["srcversion"], "A" * 23)
        self.assertIn("ab" * 20, d.text_report({"snapshot": snapshot}))
        (folder / "srcversion").write_text("private-marker")
        for payload in (b"private-marker", header + b"x" * 21, bytes(16) + b"x" * 20):
            note.write_bytes(payload)
            snapshot = self.snapshot()
            self.assertIsNone(snapshot["loaded_driver"]["build_id"])
            self.assertIsNone(snapshot["loaded_driver"]["srcversion"])
            self.assertNotIn("private-marker", json.dumps(snapshot))
            self.assertEqual(snapshot["layers"]["binding"]["code"], "DRIVER_BOUND")

    def test_hub_path_is_ordered_and_does_not_read_identifying_strings(self):
        self.assertIsNone(self.snapshot()["usb_topology"])
        for port, pid in (("1-1", "2817"), ("1-1.3", "0001")):
            hub = self.dev.parent / port
            hub.mkdir(exist_ok=True)
            for attr, value in dict(
                idVendor="2109",
                idProduct=pid,
                bDeviceClass="09",
                busnum="1",
                devnum="2",
                serial="private-serial",
            ).items():
                (hub / attr).write_text(value)
            if port == "1-1":
                single = self.snapshot()
                self.assertEqual(single["usb_topology"]["hubs"][0]["product"], "2817")
                self.assertNotIn("private-serial", json.dumps(single))
                self.assertIn(
                    "1-1 (2109:2817) -> 1-1.3", d.text_report({"snapshot": single})
                )
        path = d.usb_topology(self.dev.parent, dict(bus=1, port="1-1.3.4"))
        self.assertEqual([h["port"] for h in path["hubs"]], ["1-1", "1-1.3"])
        (self.dev / "idVendor").write_text("invalid")
        self.assertIsNone(d.usb_topology(self.dev.parent, dict(bus=1, port="1-1.3.4")))
        self.assertEqual(
            d.usb_topology(self.dev.parent, dict(bus=1, port="1-4"))["hubs"], []
        )

    def test_changing_driver_or_parent_invalidates_evidence(self):
        with patch.dict(
            d.collect.__globals__,
            loaded_driver=Mock(side_effect=[{"inode": 1}, {"inode": 2}]),
        ):
            snapshot = self.snapshot()
        self.assertIsNone(snapshot["loaded_driver"])
        self.assertEqual(snapshot["layers"]["module"]["code"], "STALE_OBSERVATION")
        self.assertEqual(snapshot["layers"]["binding"]["code"], "STALE_OBSERVATION")
        self.assertIn("settle", snapshot["next_action"])
        self.assertEqual(snapshot["kernel_events"], [])
        with patch.dict(
            d.collect.__globals__,
            usb_topology=Mock(side_effect=[{"port": "1-1.3"}, None]),
        ):
            snapshot = self.snapshot()
        self.assertEqual(snapshot["layers"]["usb"]["code"], "STALE_OBSERVATION")
        self.assertIsNone(snapshot["usb_topology"])
        self.assertEqual(snapshot["adapters"], [])

    def test_passive_recorder_retains_driver_and_hub_changes(self):
        folder = self.root / "history"
        recorder = d.Recorder(folder)
        snap = self.snapshot()
        recorder.append(snap, "observe", "sample")
        changed = dict(snap, loaded_driver={"inode": 991})
        recorder.append(changed, "observe", "sample")
        recorder.append(
            dict(changed, usb_topology={"port": "1-1.3", "hubs": []}),
            "observe",
            "sample",
        )
        self.assertEqual(len(d.history(folder)), 3)

    def test_bound_idle_adapter_and_controller_with_event_node(self):
        s = self.snapshot()
        self.assertEqual(s["layers"]["binding"]["code"], "DRIVER_BOUND")
        self.assertEqual(s["layers"]["controllers"]["code"], "NO_CONTROLLER_CONNECTED")
        self.assertEqual(s["layers"]["radio"]["code"], "RADIO_UNVERIFIED")
        client = self.interface / "gip0/gip0.0"
        client.mkdir(parents=True)
        drv = self.driver.parent / "xone-gip-gamepad"
        drv.mkdir()
        (client / "driver").symlink_to(drv)
        self.assertEqual(
            self.snapshot()["layers"]["input"]["code"], "INPUT_DEVICE_MISSING"
        )
        (client / "input/input2/event5").mkdir(parents=True)
        s = self.snapshot()
        self.assertEqual(s["layers"]["controllers"]["code"], "CONTROLLER_CONNECTED")
        self.assertEqual(s["layers"]["input"]["code"], "INPUT_DEVICE_PRESENT")
        self.assertEqual(s["layers"]["steam_input"]["status"], "unknown")

    def test_absent_unauthorized_unbound_and_wrong_driver(self):
        extra = self.dev / "1-1.3:1.1"
        extra.mkdir()
        self.assertEqual(
            self.snapshot()["layers"]["configuration"]["code"], "INTERFACE_AMBIGUOUS"
        )
        extra.rmdir()
        (self.dev / "authorized").write_text("0")
        self.assertEqual(
            self.snapshot()["layers"]["configuration"]["code"], "USB_NOT_AUTHORIZED"
        )
        (self.dev / "authorized").write_text("1")
        (self.interface / "driver").unlink()
        self.assertEqual(self.snapshot()["layers"]["binding"]["code"], "UNBOUND")
        (self.interface / "driver").symlink_to(self.root)
        self.assertEqual(
            self.snapshot()["layers"]["binding"]["code"], "OTHER_DRIVER_BOUND"
        )
        (self.dev / "idProduct").write_text("0000")
        absent = self.snapshot()
        self.assertEqual(absent["layers"]["usb"]["code"], "ADAPTER_ABSENT")
        self.assertIn("only the Xbox adapter", absent["next_action"])

    def test_missing_driver_kernel_mismatch_and_unavailable_tools(self):
        self.modinfo = (1, "modinfo: ERROR: Module xone_dongle not found.")
        self.assertEqual(
            self.snapshot()["layers"]["installation"]["code"], "DRIVER_MISSING"
        )
        self.dkms = (0, "xone/unknown, other-kernel, x86_64: installed")
        self.assertEqual(
            self.snapshot()["layers"]["installation"]["code"], "KERNEL_MISMATCH"
        )
        s = d.collect(
            self.root, run=Mock(side_effect=FileNotFoundError(errno.ENOENT, "missing"))
        )
        self.assertEqual(s["layers"]["installation"]["status"], "unknown")
        self.assertEqual(s["layers"]["binding"]["status"], "healthy")

    def test_errno_and_replacement_race(self):
        original = d.read

        def protocol_error(path):
            if path.name == "pairing":
                raise OSError(errno.EPROTO, "protocol error")
            return original(path)

        with patch.dict(d.collect.__globals__, read=protocol_error):
            s = self.snapshot()
        self.assertEqual(s["layers"]["radio"]["code"], "USB_PROTOCOL_ERROR")
        self.assertEqual(s["layers"]["radio"]["errno"], 71)
        original_devices = d.inventory(self.dev.parent)
        with patch.dict(
            d.collect.__globals__, inventory=Mock(side_effect=[original_devices, []])
        ):
            s = self.snapshot()
        self.assertEqual(s["layers"]["usb"]["code"], "STALE_OBSERVATION")
        self.assertEqual(s["layers"]["binding"]["status"], "unknown")
        self.assertEqual(s["kernel_events"], [])

    def test_real_radio_init_failure_is_attributed_only_to_its_enumeration(self):
        # Sanitized records from the operator's Deck on 2026-12-10, newest first.
        lines = (
            "[    5.052025] kernel: xone-dongle 1-1.3:1.0: xone_dongle_fw_load: init radio failed: -71\n"
            "[    4.386603] kernel: usb 1-1.3: new high-speed USB device number 4 using xhci_hcd"
        )
        self.journal = (0, lines)
        s = self.snapshot()
        self.assertEqual(s["layers"]["firmware"]["code"], "FIRMWARE_INIT_FAILED")
        self.assertEqual(s["kernel_events"][0]["errno"], 71)
        self.assertEqual(s["layers"]["radio"]["code"], "RADIO_UNVERIFIED")
        self.journal = (
            0,
            lines
            + "\n[   12.234567] kernel: usb 1-1.3: USB disconnect, device number 4",
        )
        self.assertEqual(self.snapshot()["kernel_events"], [])
        self.journal = (0, lines.replace("device number 4", "device number 5"))
        self.assertEqual(self.snapshot()["kernel_events"], [])

    def test_driver_state_is_optional_and_never_certifies_wireless_input(self):
        state = self.interface / "init_state"
        for value, code, status in (
            ("ready", "INIT_READY", "unknown"),
            ("pending", "INIT_PENDING", "unknown"),
            ("stopping", "INIT_STOPPING", "unknown"),
            ("error", "INIT_FAILED", "failed"),
            ("private-value", "INIT_UNAVAILABLE", "unknown"),
        ):
            with self.subTest(value=value):
                state.write_text(value + "\n")
                snapshot = self.snapshot()
                self.assertEqual(snapshot["layers"]["radio"]["code"], code)
                self.assertEqual(snapshot["layers"]["radio"]["status"], status)
                self.assertNotIn("private-value", json.dumps(snapshot))
        state.write_text("x" * 257)
        self.assertEqual(self.snapshot()["layers"]["radio"]["errno"], errno.EOVERFLOW)
        state.unlink()
        self.assertEqual(self.snapshot()["layers"]["radio"]["code"], "RADIO_UNVERIFIED")

    def test_stage_is_allowlisted_and_scoped_to_the_current_enumeration(self):
        lines = (
            "[3.797035] xone-dongle 1-1.3:1.0: xone_dongle_fw_load: init radio failed: -71 stage=power_on\n"
            "[3.053188] usb 1-1.3: new high-speed USB device number 4 using xhci_hcd"
        )
        self.journal = (0, lines)
        state = self.interface / "init_state"
        state.write_text("error")
        s = self.snapshot()
        self.assertEqual(len(s["kernel_events"]), 1)
        self.assertEqual(s["kernel_events"][0]["errno"], 71)
        self.assertIn("init radio failed at power on", d.text_report({"snapshot": s}))
        state.write_text("ready")
        s = self.snapshot()
        self.assertEqual(s["layers"]["radio"]["code"], "INIT_READY")
        self.assertEqual(s["layers"]["firmware"]["code"], "FIRMWARE_INIT_FAILED")
        self.journal = (0, lines.replace("power_on", "private_token"))
        self.assertNotIn("private_token", json.dumps(self.snapshot()))
        self.journal = (0, lines.replace("device number 4", "device number 5"))
        self.assertEqual(self.snapshot()["kernel_events"], [])

    def test_normal_resume_error_is_independent_of_firmware_and_worker_state(self):
        (self.interface / "init_state").write_text("ready")
        for stage, label in d.RESUME_STAGES.items():
            self.journal = (
                0,
                "[1.0] usb 1-1.3: new high-speed USB device number 4\n"
                "[5.0] xone-dongle 1-1.3:1.0: xone_dongle_resume: "
                f"resume_ms=2500 resume failed: -71 stage={stage}\n",
            )
            s = self.snapshot()
            self.assertEqual(s["layers"]["radio"]["code"], "INIT_READY")
            self.assertEqual(s["layers"]["firmware"]["code"], "FIRMWARE_PRESENT")
            (event,) = s["kernel_events"]
            self.assertEqual(event["code"], "DONGLE_RESUME_FAILED")
            self.assertNotIn("timing", event)
            self.assertEqual(event["resume_ms"], 2500)
            self.assertEqual(event["errno"], 71)
            self.assertIn(
                f"while {label} after 2500 ms", d.text_report({"snapshot": s})
            )
            self.assertIn("wake error", s["next_action"])

    def test_normal_resume_requires_known_stage_callback_and_matching_device(self):
        line = (
            "[1.0] usb 1-1.3: new high-speed USB device number 4\n"
            "[5.0] xone-dongle 1-1.3:1.0: xone_dongle_resume: "
            "resume_ms=1500 resume failed: -32 stage=submit_in"
        )
        for old, new in (
            ("submit_in", "private_token"),
            ("submit_in", "submit_in other"),
            ("xone_dongle_resume", "xone_dongle_fw_load"),
            ("1500", "100000000"),
            ("-32", "-9999"),
            ("number 4", "number 5"),
            ("1-1.3:1.0", "1-1.4:1.0"),
        ):
            self.journal = (0, line.replace(old, new))
            self.assertEqual(self.snapshot()["kernel_events"], [])

    def test_receive_burst_retains_both_worker_and_normal_wake_errors(self):
        self.journal = (
            0,
            "[1.0] usb 1-1.3: new high-speed USB device number 4\n"
            "[2.0] xone-dongle 1-1.3:1.0: xone_dongle_fw_load: init radio failed: -71\n"
            "[3.0] xone-dongle 1-1.3:1.0: xone_dongle_resume: "
            "resume_ms=1500 resume failed: -32 stage=submit_in\n"
            + "".join(
                f"[{i}.0] xone-dongle 1-1.3:1.0: xone_dongle_process_buffer: process failed: -22\n"
                for i in range(4, 14)
            ),
        )
        events = self.snapshot()["kernel_events"]
        self.assertEqual(
            [e["since_boot_s"] for e in events], [2, 3, 8, 9, 10, 11, 12, 13]
        )
        self.assertEqual(events[1]["resume_ms"], 1500)

    def test_worker_timing_identifies_reset_resume_without_reclassifying_error(self):
        lines = (
            "[3.053188] usb 1-1.3: new high-speed USB device number 4 using xhci_hcd\n"
            "[5.797035] xone-dongle 1-1.3:1.0: xone_dongle_fw_load: via=reset_resume "
            "queue_ms=17 worker_ms=500 radio_ms=0 init radio failed: -71 stage=power_on"
        )
        self.journal = (0, lines)
        snapshot = self.snapshot()
        (event,) = snapshot["kernel_events"]
        self.assertEqual(
            event["timing"],
            dict(origin="reset_resume", queue_ms=17, worker_ms=500, radio_ms=0),
        )
        self.assertEqual(event["operation"], "init radio failed at power on")
        self.assertEqual(event["errno"], 71)
        self.assertIn(
            "resume after USB reset", snapshot["layers"]["firmware"]["evidence"]
        )
        self.assertIn(
            "queued 17 ms / worker 500 ms (includes radio 0 ms)",
            d.text_report({"snapshot": snapshot}),
        )
        for old, new in (
            ("reset_resume", "private_origin"),
            ("17", "-17"),
            ("500", "123456789"),
            ("radio_ms=0", "radio_ms=501"),
            ("radio_ms=0 ", ""),
            ("fw_load", "other"),
        ):
            self.journal = (0, lines.replace(old, new))
            snapshot = self.snapshot()
            (event,) = snapshot["kernel_events"]
            self.assertNotIn("timing", event)
            self.assertNotIn("private_origin", json.dumps(snapshot))
            self.assertEqual(event["errno"], 71)
        self.journal = (0, lines.replace("number 4", "number 9"))
        self.assertEqual(self.snapshot()["kernel_events"], [])

    def test_worker_timing_for_firmware_errors_and_legacy_logs(self):
        start = (
            "[3.1] usb 1-1.3: new high-speed USB device number 4 using xhci_hcd\n"
            "[9.2] xone-dongle 1-1.3:1.0: xone_dongle_fw_load: "
        )
        for origin in ("probe", "post_reset", "resume", "reset_resume"):
            prefix = f"via={origin} queue_ms=6 worker_ms=5000 "
            for reason in ("request firmware failed: -2", "load firmware failed: -71"):
                self.journal = (0, start + prefix + reason)
                (event,) = self.snapshot()["kernel_events"]
                self.assertEqual(
                    event["timing"], dict(origin=origin, queue_ms=6, worker_ms=5000)
                )
                for invalid in ("", prefix + "radio_ms=1 "):
                    self.journal = (0, start + invalid + reason)
                    self.assertNotIn("timing", self.snapshot()["kernel_events"][0])

    def test_replug_separates_radio_error_from_one_logged_receive_failure(self):
        # Sanitized hotplug sequence from the Deck, newest first.
        (self.dev / "devnum").write_text("6")
        lines = (
            "[107.202638] xone-dongle 1-1.3:1.0: xone_dongle_complete_in: process failed: -22\n"
            "[107.201949] xone-dongle 1-1.3:1.0: xone_dongle_process_buffer: process failed: -22\n"
            "[101.000000] xone-dongle 1-1.1:1.0: xone_dongle_process_buffer: process failed: -71\n"
            "[13.080158] usb 1-1.3: new high-speed USB device number 6 using xhci_hcd\n"
            "[11.061086] usb 1-1.3: USB disconnect, device number 4\n"
            "[3.797035] xone-dongle 1-1.3:1.0: xone_dongle_fw_load: init radio failed: -71\n"
            "[3.053188] usb 1-1.3: new high-speed USB device number 4 using xhci_hcd"
        )
        self.journal = (0, lines)
        snapshot = self.snapshot()
        self.assertEqual(snapshot["layers"]["firmware"]["code"], "FIRMWARE_PRESENT")
        self.assertEqual(snapshot["layers"]["radio"]["code"], "RADIO_UNVERIFIED")
        self.assertEqual(len(snapshot["kernel_events"]), 1)
        event = snapshot["kernel_events"][0]
        self.assertEqual(event["code"], "DONGLE_RECEIVE_ERROR")
        self.assertEqual(event["errno"], 22)
        self.assertEqual(event["since_boot_s"], 107.201949)
        self.assertIn("DONGLE_RECEIVE_ERROR", d.text_report({"snapshot": snapshot}))
        self.journal = (0, lines.split("[13.080158]")[0])
        self.assertEqual(self.snapshot()["kernel_events"], [])

    def test_long_sleep_reset_late_failure_does_not_follow_replacement(self):
        # Device 10 disappeared during the December 13 USB reset. Its worker
        # reported ENODEV after disconnect, before device 11 appeared.
        devnum = self.dev / "devnum"
        devnum.write_text("10")
        lines = [
            "[4098.816049] usb 1-1.3: new high-speed USB device number 10 using xhci_hcd",
            "[16035.941329] usb 1-1.3: reset high-speed USB device number 10 using xhci_hcd",
            "[16035.942565] xone-dongle 1-1.3:1.0: xone_dongle_fw_load: init radio failed: -71",
            "[16280.905468] usb 1-1.3: USB disconnect, device number 10",
            "[16286.038071] xone-dongle 1-1.3:1.0: xone_dongle_fw_load: load firmware failed: -19",
            "[16286.162069] usb 1-1.3: new high-speed USB device number 11 using xhci_hcd",
            "[16296.276067] xone-dongle 1-1.3:1.0: xone_dongle_process_buffer: process failed: -22",
        ]
        self.journal = (0, "\n".join(lines[:3]))
        self.assertEqual(self.snapshot()["layers"]["firmware"]["errno"], 71)
        self.journal = (0, "\n".join(lines[:5]))
        self.assertEqual(self.snapshot()["kernel_events"], [])
        devnum.write_text("11")
        self.journal = (0, "\n".join(reversed(lines)))
        s = self.snapshot()
        self.assertEqual(s["layers"]["firmware"]["code"], "FIRMWARE_PRESENT")
        self.assertEqual(
            [(e["code"], e["errno"]) for e in s["kernel_events"]],
            [("DONGLE_RECEIVE_ERROR", 22)],
        )

    def test_resume_and_failed_rebind_share_an_enumeration_until_replug(self):
        # Condensed Deck pilot, 2026-12-12. Binding and pairing remained readable.
        devnum = self.dev / "devnum"
        devnum.write_text("9")
        lines = (
            "[3858.374046] usb 1-1.3: new high-speed USB device number 9 using xhci_hcd\n"
            "[3913.064594] usb 1-1.3: reset high-speed USB device number 9 using xhci_hcd\n"
            "[3913.065774] xone-dongle 1-1.3:1.0: xone_dongle_fw_load: init radio failed: -71\n"
            "[4051.589043] xone-dongle 1-1.3:1.0: xone_mt76_read_register: control message failed: -121\n"
            "[4051.589575] xone-dongle 1-1.3:1.0: xone_mt76_write_register: control message failed: -121\n"
            "[4056.726079] xone-dongle 1-1.3:1.0: xone_dongle_fw_load: load firmware failed: -71\n"
        )
        self.journal = (0, lines)
        s = self.snapshot()
        self.assertEqual(s["layers"]["binding"]["code"], "DRIVER_BOUND")
        self.assertEqual(s["layers"]["radio"]["code"], "RADIO_UNVERIFIED")
        firmware = s["layers"]["firmware"]
        self.assertEqual(firmware["code"], "FIRMWARE_INIT_FAILED")
        self.assertEqual(firmware["errno"], 71)
        self.assertIn("load firmware failed", firmware["evidence"])
        failures = [
            e["operation"]
            for e in s["kernel_events"]
            if e["code"] == "FIRMWARE_INIT_FAILED"
        ]
        self.assertEqual(failures, ["init radio failed", "load firmware failed"])

        devnum.write_text("10")
        self.journal = (
            0,
            lines + "[4096.796048] usb 1-1.3: USB disconnect, device number 9\n"
            "[4098.816049] usb 1-1.3: new high-speed USB device number 10 using xhci_hcd\n"
            "[4102.878048] xone-dongle 1-1.3:1.0: xone_dongle_process_buffer: process failed: -22",
        )
        s = self.snapshot()
        self.assertEqual(s["layers"]["firmware"]["code"], "FIRMWARE_PRESENT")
        self.assertEqual([e["errno"] for e in s["kernel_events"]], [22])

    def test_refresh_excludes_pre_bind_failures_even_on_the_same_usb_instance(self):
        adapter = d.inventory(self.dev.parent)[0]
        log = (
            "[3858.374046] usb 1-1.3: new high-speed USB device number 4 using xhci_hcd\n"
            "[3913.065774] xone-dongle 1-1.3:1.0: xone_dongle_fw_load: init radio failed: -71\n"
        )
        self.journal = (0, log)
        result = d.refresh_result(self.interface, adapter, 4051.58, self.run_probe)
        self.assertEqual(result["code"], "DRIVER_BOUND_UNVERIFIED")
        self.assertIn("unverified", result["message"])
        self.journal = (
            0,
            log
            + "[4056.726079] xone-dongle 1-1.3:1.0: xone_dongle_fw_load: load firmware failed: -71",
        )
        result = d.refresh_result(self.interface, adapter, 4051.58, self.run_probe)
        self.assertEqual(result["code"], "REFRESH_INIT_FAILED")
        self.assertIn("load firmware failed", result["error"])
        self.assertEqual(result["errno"], 71)

    def test_refresh_unavailable_logs_and_ready_flag_cannot_prove_input(self):
        adapter = d.inventory(self.dev.parent)[0]
        run = Mock(side_effect=TimeoutError(errno.ETIMEDOUT, "timeout"))

        def check():
            return d.refresh_result(self.interface, adapter, 1.0, run)

        self.assertIn("unavailable", check()["message"])
        (self.interface / "init_state").write_text("ready")
        self.assertEqual(check()["code"], "DRIVER_BOUND_UNVERIFIED")
        (self.interface / "pairing").write_text("?")
        self.assertEqual(check()["code"], "REFRESH_UNCONFIRMED")
        (self.interface / "pairing").write_text("0")
        client = self.interface / "gip0/gip0.0"
        client.mkdir(parents=True)
        drv = self.driver.parent / "xone-gip-gamepad"
        drv.mkdir()
        (client / "driver").symlink_to(drv)
        self.assertEqual(check()["code"], "REFRESH_UNCONFIRMED")
        (client / "input/input2/event5").mkdir(parents=True)
        self.assertEqual(check()["code"], "INPUT_DEVICE_PRESENT")
        self.assertIn("Verify buttons", check()["message"])

    def test_receive_burst_preserves_firmware_evidence_and_export_bound(self):
        records = [
            "[1.00] usb 1-1.3: new high-speed USB device number 4 using xhci_hcd",
            "[2.00] xone-dongle 1-1.3:1.0: xone_dongle_fw_load: init radio failed: -71",
        ]
        records.extend(
            f"[{n}.00] xone-dongle 1-1.3:1.0: xone_dongle_process_buffer: process failed: -22"
            for n in range(3, 15)
        )
        self.journal = (0, "\n".join(records))
        snapshot = self.snapshot()
        self.assertEqual(len(snapshot["kernel_events"]), 8)
        self.assertEqual(snapshot["kernel_events"][-1]["since_boot_s"], 14.0)
        self.assertEqual(snapshot["layers"]["firmware"]["errno"], 71)

    def test_history_survives_reload_deduplicates_and_rotates(self):
        s = self.snapshot()
        folder = self.root / "history"
        recorder = d.Recorder(folder)
        recorder.append(s, "observe", "sample")
        recorder.append(self.snapshot(), "observe", "sample")
        self.assertEqual(len(d.history(folder)), 1)
        for _ in range(100):
            recorder.append(s, "refresh_dongle", "before", "op1")
        d.Recorder(folder).append(
            s, "refresh_dongle", "after", "op1", {"status": "failed", "errno": 71}
        )
        log = d.history(folder)
        self.assertEqual(log[-1]["outcome"]["errno"], 71)
        self.assertEqual(log[-1]["operation_id"], "op1")
        self.assertLess(len(log), 101)
        self.assertLessEqual(
            sum(f.stat().st_size for f in folder.glob("*.jsonl")), 2 * d.CHUNK
        )
        self.assertIn(
            "RADIO_UNVERIFIED", d.text_report({"snapshot": s, "history": log})
        )

    def test_deadlines_and_output_limits(self):
        with self.assertRaises(TimeoutError):
            d.command([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.1)
        with self.assertRaises(OSError) as failure:
            d.command([sys.executable, "-c", "print('x'*10000)"], limit=100)
        self.assertEqual(failure.exception.errno, errno.EOVERFLOW)

    def test_stop_commands_releases_a_running_probe(self):
        import threading
        import time

        result = {}
        worker = threading.Thread(
            target=lambda: result.update(
                rc=d.command(
                    [sys.executable, "-c", "import time; time.sleep(30)"], timeout=30
                )[0]
            )
        )
        worker.start()
        deadline = time.monotonic() + 5
        while not d._RUNNING and time.monotonic() < deadline:
            time.sleep(0.01)
        started = time.monotonic()
        d.stop_commands()
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(result["rc"], -9)
        self.assertFalse(d._RUNNING)

    def test_backend_snapshot_and_export_include_persisted_history(self):
        plugin = main.Plugin()
        plugin._diagnostic_recorder = d.Recorder(self.root / "history")
        snapshot = self.snapshot()

        async def exercise():
            plugin._diagnostic_lock = asyncio.Lock()
            await plugin._observe("plugin", "load")
            report = await plugin.export_diagnostics("json")
            exported = json.loads(report["content"])
            self.assertEqual(
                exported["snapshot"]["snapshot_id"], snapshot["snapshot_id"]
            )
            self.assertEqual(exported["history"][0]["action"], "plugin")
            panel = await plugin.export_diagnostics("text")
            self.assertEqual(panel["snapshot"]["snapshot_id"], snapshot["snapshot_id"])
            self.assertIsNone(panel["history_error"])
            self.assertEqual(panel["recent_events"][0]["action"], "plugin")
            self.assertEqual(panel["recent_events"][0]["usb"], "ADAPTER_PRESENT")
            self.assertNotIn("snapshot", panel["recent_events"][0])
            self.assertIn(panel["snapshot"]["timestamp"], panel["content"])
            self.assertIn("Kernel log:", panel["content"])

        with patch.object(
            d, "command", return_value=(0, json.dumps({"snapshot": snapshot}))
        ):
            asyncio.run(exercise())

    def test_failed_probe_preserves_operation_outcome(self):
        plugin = main.Plugin()
        folder = self.root / "history"
        plugin._diagnostic_recorder = d.Recorder(folder)
        plugin._diagnostic_lock = asyncio.Lock()
        with patch.object(
            d, "command", side_effect=TimeoutError(errno.ETIMEDOUT, "test")
        ):
            result = asyncio.run(
                plugin._observe("install_drivers", "after", "op", {"status": "failed"})
            )
        self.assertEqual(
            result["snapshot"]["layers"]["usb"]["code"], "PROBE_UNAVAILABLE"
        )
        self.assertEqual(d.history(folder)[0]["outcome"]["status"], "failed")

    def test_backend_operation_records_before_and_after_with_same_id(self):
        plugin = main.Plugin()
        plugin._diagnostic_recorder = Mock()
        plugin._observe = AsyncMock()
        with patch.object(main.glob, "glob", return_value=[]), patch.object(
            main, "_dongle_unavailable_message", return_value="absent"
        ):
            result = asyncio.run(plugin.enable_pairing())
        self.assertFalse(result["success"])
        before, after = plugin._observe.await_args_list
        self.assertEqual(before.args[:2], ("enable_pairing", "before"))
        self.assertEqual(after.args[:3], ("enable_pairing", "after", before.args[2]))
        self.assertEqual(after.args[3]["status"], "failed")
