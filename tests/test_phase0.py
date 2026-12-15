import importlib.util
import io
import json
import os
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo


def load_script(name):
    path = Path(__file__).resolve().parents[1] / "scripts" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


txn = load_script("deck-transaction") if os.name == "posix" else None
waiter = load_script("wait-for-device")
comparison = load_script("compare-snapshots")


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.first = dict(
            snapshot_id="first",
            timestamp="2026-12-11T21:00:00+00:00",
            kernel="test",
            boot_id="11111111-1111-4111-8111-111111111111",
            plugin_commit="a" * 40,
            adapters=[dict(port="1-1.3", bus=1, product="02e6", device=4, inode=50)],
            layers={"usb": {"code": "ADAPTER_PRESENT"}},
            kernel_log_status="current enumeration matched",
            kernel_events=[{"errno": 22, "since_boot_s": 107.2}],
        )
        self.second = dict(
            self.first, snapshot_id="second", timestamp="2026-12-11T21:01:00+00:00"
        )

    def test_event_delta_requires_same_boot_and_enumeration(self):
        extra = {"errno": 22, "since_boot_s": 120.0}
        self.second["kernel_events"] = self.first["kernel_events"] + [extra]
        result = comparison.compare(self.first, self.second)
        self.assertEqual(result["newly_reported_events"], [extra])
        self.assertEqual(result["interval_seconds"], 60)
        for change, expected in [
            ({"kernel_log_status": "unavailable"}, "same_enumeration"),
            ({"adapters": []}, "unknown"),
            (
                {"adapters": [dict(self.first["adapters"][0], inode=51)]},
                "different_enumeration",
            ),
            ({"boot_id": "22222222-2222-4222-8222-222222222222"}, "different_boot"),
        ]:
            result = comparison.compare(self.first, dict(self.second, **change))
            self.assertEqual(result["instance"], expected)
            self.assertIsNone(result["newly_reported_events"])

    def test_rejects_out_of_order_or_reused_evidence(self):
        with self.assertRaises(ValueError):
            comparison.compare(self.second, self.first)
        with self.assertRaises(ValueError):
            comparison.compare(self.first, dict(self.second, snapshot_id="first"))

    def test_revision_requires_exact_kernel_source_and_elf_build_id(self):
        self.assertIsNone(comparison.driver_reference(self.first))
        for build in comparison.DRIVER_BUILDS:
            driver = dict(
                inode=20, build_id=build["build_id"], srcversion=build["srcversion"]
            )
            snap = dict(self.first, loaded_driver=driver, kernel=build["kernel"])
            reference = comparison.driver_reference(snap)
            self.assertEqual(reference["patch_tips"], build["patch_tips"])
            self.assertEqual(reference["payload_sha256"], build["payload_sha256"])
            self.assertIsNone(comparison.driver_reference(dict(snap, kernel="other")))
            for key in ("srcversion", "build_id"):
                self.assertIsNone(
                    comparison.driver_reference(
                        dict(snap, loaded_driver={**driver, key: None})
                    )
                )

    def test_same_port_does_not_hide_replacement_module_or_hub(self):
        hub = dict(port="1-1", vendor="2109", product="2817", device=2, inode=30)
        path = dict(port="1-1.3", hubs=[hub])
        driver = dict(inode=20, build_id="a" * 40, srcversion="B" * 23)
        first = dict(self.first, usb_topology=path, loaded_driver=driver)
        second = dict(self.second, usb_topology=path, loaded_driver=driver)
        steady = comparison.compare(first, second)
        self.assertEqual(steady["topology_comparison"], "same_path")
        self.assertEqual(steady["driver_comparison"], "same_build")
        self.assertEqual(steady["newly_reported_events"], [])
        for changed, key, result in (
            (
                dict(loaded_driver=dict(driver, inode=21)),
                "driver_comparison",
                "new_module_instance",
            ),
            (
                dict(loaded_driver=dict(driver, build_id="c" * 40)),
                "driver_comparison",
                "different_build",
            ),
            (
                dict(usb_topology=dict(path, hubs=[dict(hub, inode=31)])),
                "topology_comparison",
                "new_hub_instance",
            ),
            (
                dict(usb_topology=dict(path, hubs=[dict(hub, product="0002")])),
                "topology_comparison",
                "different_path",
            ),
        ):
            out = comparison.compare(first, dict(second, **changed))
            self.assertEqual(out[key], result)
            self.assertIsNone(out["newly_reported_events"])
        reboot = comparison.compare(
            first,
            dict(
                second,
                boot_id="22222222-2222-4222-8222-222222222222",
                loaded_driver=dict(driver, inode=21),
                usb_topology=dict(path, hubs=[dict(hub, inode=31)]),
            ),
        )
        self.assertEqual(reboot["instance"], "different_boot")
        self.assertEqual(reboot["topology_comparison"], "same_path")
        self.assertEqual(reboot["driver_comparison"], "same_build")
        self.assertIsNone(reboot["newly_reported_events"])


@unittest.skipUnless(os.name == "posix", "requires Linux directory exchange")
class TransactionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.active = self.root / "active"
        self.spare = self.root / "spare"
        for tree in (self.active, self.spare):
            for name in txn.FILES:
                path = tree / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(tree.name + name)
        self.state = dict(
            baseline=txn.fingerprint(self.active),
            candidate=txn.fingerprint(self.spare),
            baseline_inode=self.active.stat().st_ino,
            candidate_inode=self.spare.stat().st_ino,
        )
        fingerprint = txn.fingerprint
        self.enter(
            patch.object(
                txn,
                "fingerprint",
                lambda tree, owner=None: fingerprint(tree, os.getuid()),
            )
        )
        self.service = self.enter(patch.object(txn, "service", return_value="active"))
        self.enter(
            patch.object(txn.subprocess, "check_output", return_value="inactive")
        )

    def enter(self, item):
        self.addCleanup(item.stop)
        return item.start()

    def switch(self, rollback):
        txn.switch(self.active, self.spare, self.root, self.state, rollback)

    def test_activation_and_rollback_preserve_original_inode_and_files(self):
        self.switch(False)
        self.assertEqual(txn.fingerprint(self.active), self.state["candidate"])
        self.switch(True)
        self.assertEqual(self.active.stat().st_ino, self.state["baseline_inode"])
        self.assertEqual(txn.fingerprint(self.active), self.state["baseline"])
        with self.assertRaises(ValueError):
            self.switch(True)

    def test_restart_timeout_can_reconcile_from_durable_state(self):
        self.service.side_effect = ["active", "", TimeoutExpired("start", 30)]
        with self.assertRaises(TimeoutExpired):
            self.switch(False)
        disk = json.loads((self.root / "journal.json").read_text())
        self.assertEqual(disk["phase"], "needs-inspection")
        self.service.side_effect = None
        txn.recover_baseline(self.active, self.spare, self.root, disk)
        self.assertEqual(txn.fingerprint(self.active), disk["baseline"])

    def test_lost_reply_after_exchange_uses_actual_inode(self):
        self.switch(False)
        with self.assertRaises(ValueError):
            self.switch(False)
        txn.recover_baseline(self.active, self.spare, self.root, self.state)
        self.assertEqual(self.active.stat().st_ino, self.state["baseline_inode"])

    def test_damaged_rollback_point_stops_before_service_change(self):
        self.switch(False)
        self.service.reset_mock()
        (self.spare / "main.py").write_text("changed")
        with self.assertRaises(ValueError):
            self.switch(True)
        self.service.assert_not_called()

    def test_corrupt_partial_unexpected_and_link_entries_fail_in_staging(self):
        for case in ("checksum", "partial", "traversal", "link", "incomplete"):
            with self.subTest(case=case):
                buf = io.BytesIO()
                with ZipFile(buf, "w") as archive:
                    for name in sorted(txn.FILES):
                        if case == "incomplete" and name == "main.py":
                            continue
                        info = ZipInfo(txn.NAME + "/" + name)
                        if case == "link" and name == "main.py":
                            info.external_attr = 0o120777 << 16
                        archive.writestr(info, b"ok")
                    if case == "traversal":
                        archive.writestr(txn.NAME + "/../outside", "bad")
                data = buf.getvalue()
                expected = txn.digest(data)
                target = self.root / case
                target.mkdir()
                if case == "partial":
                    data = data[:32]
                if case == "checksum":
                    expected = "0" * 64
                with self.assertRaises(ValueError):
                    txn.unpack(data, expected, target)
                self.assertFalse((self.root / "outside").exists())
        self.service.assert_not_called()


class ReconnectTests(unittest.TestCase):
    def test_timeout_classifications_and_success(self):
        boot = "00000000-0000-4000-8000-000000000001"
        args = SimpleNamespace(timeout=1, adapter="045e:02e6", previous_boot=None)
        for output, previous, expected in (
            ("", None, 2),
            (boot + "\nactive\n045e:02e6", boot, 3),
            (boot + "\ninactive", None, 4),
            (boot + "\nactive", None, 5),
            (boot + "\nactive\n045e:02e6", None, 0),
        ):
            with self.subTest(expected=expected):
                args.previous_boot = previous
                times = iter([n * 0.12 for n in range(100)])
                with patch.object(
                    waiter.time, "monotonic", side_effect=times
                ), patch.object(waiter.time, "sleep"), patch.object(
                    waiter, "ssh", return_value=CompletedProcess([], 0, output, "")
                ):
                    self.assertEqual(waiter.wait(args)[0], expected)
