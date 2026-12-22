from copy import deepcopy
import json
from pathlib import Path
import runpy
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


scripts = Path(__file__).resolve().parents[1] / "scripts"
preflight = SimpleNamespace(**runpy.run_path(str(scripts / "driver-preflight.py")))
stock = next(
    b
    for b in json.loads((scripts / "driver-builds.json").read_text())
    if not b["patch_tips"]
)


class DriverPreflightTests(unittest.TestCase):
    def setUp(self):
        self.report = dict(
            kernel=stock["kernel"],
            modules={
                "xone_dongle.ko": dict(signed_payload=stock["payload_sha256"]),
                "xone_gip.ko": dict(metadata=dict(srcversion="GIP")),
            },
        )
        item = dict(
            kernel=stock["kernel"],
            kernel_build_id=json.loads((scripts / "driver-controls.json").read_text())[
                stock["kernel"]
            ]["build_id"],
            sig_enforce="N",
            lockdown="[none] integrity confidentiality",
            steam_receivers=[{"port": "1-1.1"}],
            boot="1" * 32,
            adapter=dict(port="1-1.3", device=10),
            topology=dict(hubs=[]),
            bound=True,
            live=True,
            loaded=dict(
                inode=12, build_id=stock["build_id"], srcversion=stock["srcversion"]
            ),
            gip_source="GIP",
            refs=0,
            holders=0,
            gip_clients=0,
            pairing="0",
            active_clients="Active clients: 0\n"
            + "\n".join(f"[{i:02}]\t[{i + 8:02}]" for i in range(8)),
            default_address=True,
            default_search=True,
            default_firmware=True,
            module_changes_disabled="0",
            module_taint="O",
            kernel_taint=4096,
        )
        self.baseline = dict(
            kernel=item["kernel"],
            boot_id=item["boot"],
            adapters=[deepcopy(item["adapter"])],
            usb_topology=deepcopy(item["topology"]),
        )
        self.expected = {"dongle": "a" * 64}
        self.data = dict(
            first=deepcopy(item),
            second=item,
            slept=False,
            hashes=dict(self.expected),
            resolved=True,
            dependencies=True,
            registrations=[
                f"{name}, {stock['kernel']}, x86_64: installed"
                for name in ("xone/unknown", "xpad-noone/1.0")
            ],
            alternate_firmware=False,
            usb_history=[],
            loader="active",
        )

    def issues(self, **changes):
        return preflight.evaluate(
            {**self.data, **changes}, self.baseline, self.report, self.expected
        )

    def test_module_references_cannot_establish_idle_or_signature_status(self):
        self.assertEqual(self.issues(), [])
        sample = self.data["second"]
        sample.update(
            active_clients=sample["active_clients"].replace("[00]", "[00]*"),
            gip_clients=1,
            module_taint="OE",
            kernel_taint=12288,
            default_firmware=None,
        )
        self.assertCountEqual(
            self.issues(first=deepcopy(sample)),
            [
                "wireless_idle",
                "gip_idle",
                "kernel_signature_verified",
                "firmware_override_readable",
            ],
        )

    def test_nonzero_override_is_distinct_from_a_protected_read(self):
        sample = dict(self.data["second"], default_firmware=False)
        self.assertEqual(
            self.issues(first=sample, second=sample), ["firmware_override_off"]
        )

    def test_changed_boot_path_or_module_is_not_the_baseline(self):
        for key, value, issue in (
            ("kernel_build_id", None, "kernel_build"),
            ("steam_receivers", [], "receiver_present"),
            (
                "lockdown",
                "none [integrity] confidentiality",
                "signature_policy_unchanged",
            ),
            ("sig_enforce", "Y", "signature_policy_unchanged"),
            ("boot", "2" * 32, "boot"),
            ("adapter", {}, "device"),
            ("topology", None, "hub_path"),
            ("bound", False, "device"),
            ("loaded", None, "stock_build"),
            ("gip_source", "unknown", "dependencies"),
            ("kernel_taint", 512, "kernel_health"),
            ("holders", 1, "module_free"),
            ("refs", 1, "module_free"),
            ("pairing", "1", "pairing_off"),
            ("module_changes_disabled", "1", "module_changes_enabled"),
            ("active_clients", "Active clients: 0", "wireless_idle"),
        ):
            with self.subTest(key=key):
                sample = {**self.data["second"], key: value}
                self.assertCountEqual(self.issues(second=sample), ["stable", issue])
        loaded = dict(self.data["second"]["loaded"], build_id="0" * 40)
        self.assertIn(
            "stock_build", self.issues(second=dict(self.data["second"], loaded=loaded))
        )

    def test_disk_dependency_and_suspend_drift_block_review(self):
        for field, value, issue in (
            ("hashes", {}, "disk"),
            ("resolved", False, "disk"),
            ("dependencies", False, "dependencies"),
            ("registrations", [], "dkms"),
            ("loader", "inactive", "loader"),
            ("slept", True, "stable"),
            ("alternate_firmware", True, "parameters"),
            ("usb_history", ["usb_reset"], "history_clear"),
        ):
            self.assertEqual(self.issues(**{field: value}), [issue])

    def test_kernel_notes_require_one_complete_gnu_build_id(self):
        header = bytes.fromhex("040000001400000003000000474e5500")
        note = header + bytes(range(20))
        padded = bytes.fromhex("0100000001000000010000000100000002000000")
        self.assertEqual(
            preflight.kernel_build_id(padded + note), bytes(range(20)).hex()
        )
        for bad in (note[:-1], note + note, b"", padded, note + b"x"):
            self.assertIsNone(preflight.kernel_build_id(bad))

    def test_history_stops_at_the_current_instance_and_keeps_no_raw_text(self):
        def history(*lines, rc=0):
            def run(argv, **kwargs):
                self.assertIn("--reverse", argv)
                return rc, "\n".join(lines)

            return preflight.usb_history(self.data["first"]["adapter"], run)

        marker = "usb 1-1.3: new high-speed USB device number 10 using xhci_hcd"
        failed = (
            "xone-dongle 1-1.3:1.0: xone_dongle_fw_load: init radio failed: -71 private"
        )
        self.assertEqual(history(marker, failed), [])
        self.assertEqual(history(failed.replace("1-1.3", "1-113"), marker), [])
        self.assertCountEqual(
            history(
                "xone-dongle 1-1.3:1.0: resume error -71",
                "xone-dongle 1-1.3:1.0: reset_resume error -32",
                "usb 1-1.3: reset high-speed USB device number 10",
                "xone-dongle 1-1.3:1.0: process failed: -22",
                failed,
                marker,
            ),
            ["resume_error", "startup_error", "usb_reset", "receive_error"],
        )
        for rows in (
            (failed,),
            ("usb 1-1.3: USB disconnect, device number 10", marker),
            (marker.replace("10", "11"), marker),
        ):
            self.assertEqual(history(*rows), ["enumeration_unconfirmed"])
        self.assertEqual(history(rc=1), ["journal_unavailable"])

    def test_pinned_driver_evidence_must_agree(self):
        with tempfile.TemporaryDirectory() as path:
            p = Path(path) / "data"
            p.write_bytes(b"unexpected")
            with self.assertRaisesRegex(ValueError, "Digest mismatch"):
                preflight.pinned(p, "a" * 64)
        modules = {
            f"test{i}.ko": dict(signed_archive_member="a" * 64) for i in range(10)
        }
        report = dict(modules=modules, kernel="kernel")
        files = [f"usr/lib/modules/kernel/updates/dkms/{m}.zst" for m in modules]
        files += [f"usr/lib/firmware/xone_dongle_{i}.bin" for i in range(4)]
        manifest = "".join("a" * 64 + "  " + name + "\n" for name in files).encode()
        self.assertEqual(len(preflight.reference_files(report, manifest)), 14)
        for change in (
            manifest.replace(b"a" * 64, b"b" * 64),
            manifest + manifest,
            b"",
        ):
            with self.assertRaises(ValueError):
                preflight.reference_files(report, change)

    def test_only_pinned_noninteractive_ssh_with_stdin_script(self):
        with patch.object(subprocess, "run") as invoke:
            with self.assertRaises(ValueError):
                preflight.capture("-other", "ssh")
            invoke.assert_not_called()
            invoke.return_value.stdout = b"{}"
            preflight.capture("example", "ssh")
            args = invoke.call_args.args[0]
            self.assertEqual(args[-2:], ["example", "/usr/bin/python3 -I -B -"])
            self.assertIn("StrictHostKeyChecking=yes", args)
            self.assertIn("BatchMode=yes", args)
            self.assertIn("UpdateHostKeys=no", args)
            source = invoke.call_args.kwargs["input"]
            compile(source, "<read-only>", "exec")
            self.assertIn(b'"--show-depends"', source)
            self.assertNotIn(b"sudo", source)
            self.assertNotIn(b"Recorder", source)
            self.assertNotIn(b"write_text", source)
