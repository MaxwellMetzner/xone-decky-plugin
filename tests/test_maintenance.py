"""Linux-only fake SteamOS filesystem. Never invoke real package or module tools."""

import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from defaults.scripts import xone_maintenance as m


def archive(name, relative="dkms.conf", kind=tarfile.REGTYPE):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as stream:
        entry = tarfile.TarInfo(f"{name}-{m.PINS[name][1]}/{relative}")
        entry.type = kind
        content = b"version=#VERSION#"
        entry.size = len(content)
        stream.addfile(entry, io.BytesIO(content))
    return data.getvalue()


class MaintenanceTests(unittest.TestCase):
    def setup_patch(self, obj):
        self.addCleanup(obj.stop)
        return obj.start()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.driver = m.Maintenance(self.root, self.command, self.fetch)
        self.kernel = self.driver.kernel
        self.protection = "enabled"
        self.calls = []
        self.rows = {}
        self.packages = "gcc\nmake\ndkms"
        self.plan = "linux-neptune-72-headers 1.2"
        self.failure = self.ignore = None
        self.setup_patch(patch.object(m.shutil, "which", return_value="/fake/tool"))
        self.setup_patch(patch.dict(m.PINS))
        self.setup_patch(patch.dict(m.BUILD_HASHES))
        self.setup_patch(patch.dict(m.FIRMWARE))
        self.sources = {}
        for name, version in m.VERSIONS.items():
            self.sources[name] = archive(name)
            m.PINS[name] = (*m.PINS[name][:2], m.sha(self.sources[name]))
            files = {"dkms.conf": m.sha(f"version={version}".encode())}
            m.BUILD_HASHES[name, version] = m.sha(
                json.dumps(files, sort_keys=True).encode()
            )
        for rel in (
            "usr/src",
            "var/lib/dkms",
            "sys/module",
            "usr/lib/firmware",
            "sys/bus/usb/devices",
            "etc/modprobe.d",
            "etc/modules-load.d",
        ):
            (self.root / rel).mkdir(parents=True)
        build = self.driver.modules / "build"
        (build / "include/config").mkdir(parents=True)
        (build / "Makefile").touch()
        (build / "Module.symvers").touch()
        self.release = build / "include/config/kernel.release"
        self.release.write_text(self.kernel)
        (self.driver.modules / "pkgbase").write_text("linux-neptune-72")
        (self.driver.modules / "updates/dkms").mkdir(parents=True)
        for pid in m.FIRMWARE:
            m.FIRMWARE[pid] = (*m.FIRMWARE[pid][:-1], m.sha(pid.encode()))
            self.driver.firmware(pid).write_text(pid)

    def fetch(self, url, path):
        self.calls.append(("fetch", url))
        self.assertTrue(url.startswith("https://codeload.github.com/"))
        path.write_bytes(self.sources[url.split("/")[-3]])

    def module(self, mod):
        return (
            self.driver.modules
            / "updates/dkms"
            / (("xpad-noone" if mod == "xpad_noone" else mod) + ".ko.zst")
        )

    def command(self, *args):
        self.calls.append(args)
        if self.failure and args[: len(self.failure)] == self.failure:
            raise subprocess.CalledProcessError(100, args)
        if self.ignore and args[: len(self.ignore)] == self.ignore:
            return ""
        tool, action, *rest = args
        if tool == "steamos-readonly":
            if action == "status":
                return self.protection
            self.protection = action + "d"
            return ""
        if tool == "pacman":
            return {
                "-Qq": self.packages,
                "-Qoq": "linux-neptune-72",
                "-Q": "linux-neptune-72 1.2",
                "-Sp": self.plan,
            }[action]
        if tool == "dkms":
            name = rest[1]
            if action == "status":
                return self.rows.get(name, "")
            _, _, v, version, k, kernel = rest
            self.assertEqual((v, k, kernel), ("-v", "-k", self.kernel))
            link = self.root / "var/lib/dkms" / name / version / "source"
            if action == "install":
                self.assertNotIn(name, self.rows)
                self.rows[name] = f"{name}/{version}, {self.kernel}, x86_64: installed"
                link.parent.mkdir(parents=True)
                link.symlink_to(self.driver.source(name, version))
            elif action == "remove":
                del self.rows[name]
                link.unlink()
                link.parent.rmdir()
            else:
                raise AssertionError(args)
            for mod in m.MODULES:
                if (name == "xpad-noone") == (mod == "xpad_noone"):
                    if action == "install":
                        self.module(mod).touch()
                    else:
                        self.module(mod).unlink()
            return ""
        if tool == "modinfo":
            if "srcversion" in args:
                return "ABC"
            if "version" in args:
                return m.VERSIONS["xone"]
            return str(self.module(args[-1])) if "-n" in args else self.kernel + " SMP"
        if tool in ("modprobe", "rmmod"):
            path = self.root / "sys/module" / args[-1]
            if tool == "rmmod":
                (path / "srcversion").unlink()
                path.rmdir()
            else:
                path.mkdir()
                (path / "srcversion").write_text("ABC")
            return ""
        raise AssertionError(args)

    def assert_untouched(self):
        self.assertFalse(self.driver.journal.exists())
        for c in self.calls:
            self.assertIn(
                c[:2],
                (
                    ("steamos-readonly", "status"),
                    ("pacman", "-Qq"),
                    ("pacman", "-Q"),
                    ("pacman", "-Qoq"),
                    ("pacman", "-Sp"),
                    ("dkms", "status"),
                    ("modinfo", "-k"),
                ),
            )

    def test_verification_identifies_the_registered_driver(self):
        self.driver.execute()
        self.assertIn(f"upstream ({m.VERSIONS['xone']})", self.driver.verify())

    def test_versions_accepts_exact_reviewed_legacy_upstream_registration(self):
        version = "0.5.8-92-ge3785d7"
        commit = m.LEGACY_UPSTREAM_XONE[version]
        source = self.root / "usr/src" / f"xone-{version}"
        source.mkdir()
        (source / ".git").mkdir()
        rows = f"xone/{version}, {self.kernel}, x86_64: installed"

        def run(*args):
            if args[:2] == ("dkms", "status"):
                return rows
            if args[:3] == ("git", "-C", str(source)):
                operation = args[3:]
                return {
                    ("config", "--get", "remote.origin.url"): (
                        "https://github.com/dlundqvist/xone"
                    ),
                    ("describe", "--tags"): f"v{version}",
                    ("rev-parse", "HEAD"): commit,
                    ("status", "--porcelain"): "",
                }[operation]
            raise AssertionError(args)

        with (
            patch.object(m, "trusted"),
            patch.object(self.driver, "run", side_effect=run),
        ):
            self.assertEqual(
                self.driver.versions("xone"),
                {self.kernel: (version, "installed")},
            )

    def test_versions_rejects_unknown_legacy_upstream_commit(self):
        version = "0.5.8-92-ge3785d7"
        source = self.root / "usr/src" / f"xone-{version}"
        source.mkdir()
        (source / ".git").mkdir()

        def run(*args):
            if args[:3] == ("git", "-C", str(source)):
                operation = args[3:]
                return {
                    ("config", "--get", "remote.origin.url"): (
                        "https://github.com/dlundqvist/xone"
                    ),
                    ("describe", "--tags"): f"v{version}",
                    ("rev-parse", "HEAD"): "f" * 40,
                    ("status", "--porcelain"): "",
                }[operation]
            raise AssertionError(args)

        with (
            patch.object(m, "trusted"),
            patch.object(self.driver, "run", side_effect=run),
        ):
            self.assertFalse(self.driver.legacy_upstream("xone", version))

    def test_versions_accepts_only_version_placeholder_legacy_changes(self):
        version = "0.5.8-92-ge3785d7"
        source = self.root / "usr/src" / f"xone-{version}"
        source.mkdir()
        (source / ".git").mkdir()

        def run(*args):
            if args[:3] == ("git", "-C", str(source)):
                operation = args[3:]
                return {
                    ("config", "--get", "remote.origin.url"): (
                        "https://github.com/dlundqvist/xone"
                    ),
                    ("describe", "--tags"): f"v{version}",
                    ("rev-parse", "HEAD"): m.LEGACY_UPSTREAM_XONE[version],
                    ("status", "--porcelain"): " M Kbuild",
                    (
                        "diff",
                        "--no-ext-diff",
                        "--unified=0",
                        "--",
                    ): (
                        "diff --git a/Kbuild b/Kbuild\n"
                        "--- a/Kbuild\n"
                        "+++ b/Kbuild\n"
                        "@@ -1 +1 @@\n"
                        '-MODULE_VERSION("#VERSION#");\n'
                        f'+MODULE_VERSION("{version}");\n'
                    ),
                }[operation]
            raise AssertionError(args)

        with (
            patch.object(m, "trusted"),
            patch.object(self.driver, "run", side_effect=run),
        ):
            self.assertTrue(self.driver.legacy_upstream("xone", version))

    def test_versions_rejects_other_legacy_source_changes(self):
        with patch.object(
            m,
            "LEGACY_UPSTREAM_XONE",
            {"0.5.8-92-ge3785d7": "e3785d761005f8287d560bc6725234c12825022f"},
        ):
            version = next(iter(m.LEGACY_UPSTREAM_XONE))
            source = self.root / "usr/src" / f"xone-{version}"
            source.mkdir()
            (source / ".git").mkdir()

            def run(*args):
                operation = args[3:]
                return {
                    ("config", "--get", "remote.origin.url"): (
                        "https://github.com/dlundqvist/xone"
                    ),
                    ("describe", "--tags"): f"v{version}",
                    ("rev-parse", "HEAD"): m.LEGACY_UPSTREAM_XONE[version],
                    ("status", "--porcelain"): " M Kbuild",
                    (
                        "diff",
                        "--no-ext-diff",
                        "--unified=0",
                        "--",
                    ): "-old code\n+new code\n",
                }[operation]

            with (
                patch.object(m, "trusted"),
                patch.object(self.driver, "run", side_effect=run),
            ):
                self.assertFalse(self.driver.legacy_upstream("xone", version))

    def test_install_verify_no_rebuild_and_remove(self):
        self.assertIn("No Xbox adapter", self.driver.execute())
        self.assertEqual(self.protection, "enabled")
        data = m.read_state(self.driver.journal)
        self.assertEqual(data["versions"], m.VERSIONS)
        self.assertEqual(data["kernel"], self.kernel)
        self.assertEqual(data["stage"], "complete")
        self.calls.clear()
        self.driver.execute()
        self.assertFalse(
            any(
                c[0] in ("fetch", "modprobe")
                or c[:2] in (("dkms", "install"), ("steamos-readonly", "disable"))
                for c in self.calls
            )
        )
        self.driver.execute(remove=True)
        self.assertFalse(self.rows)
        self.assertFalse(any((self.root / r).exists() for r in m.CONFIG))
        self.assertTrue(all(self.driver.firmware(pid).exists() for pid in m.FIRMWARE))
        self.assertTrue(
            all(self.driver.source(n, v).exists() for n, v in m.VERSIONS.items())
        )
        self.calls.clear()
        self.driver.execute()
        self.assertFalse(any(c[0] == "fetch" for c in self.calls))

    def test_reviewed_legacy_driver_updates_and_rolls_back(self):
        old = next(iter(m.LEGACY_UPSTREAM_XONE))
        self.driver.execute()
        self.rows["xone"] = f"xone/{old}, {self.kernel}, x86_64: installed"
        (self.root / "usr/src" / f"xone-{old}").mkdir()
        link = self.root / "var/lib/dkms/xone/0.6.1/source"
        link.unlink()
        link.parent.rmdir()
        link = self.root / "var/lib/dkms/xone" / old / "source"
        link.parent.mkdir()
        link.symlink_to(self.root / "usr/src" / f"xone-{old}")
        self.calls.clear()
        with (
            patch.object(self.driver, "legacy_upstream", return_value=True),
            patch.object(self.driver, "check_registration"),
            patch.object(self.driver, "check_modules"),
        ):
            self.driver.execute()
            self.assertEqual(
                self.rows["xone"], f"xone/0.6.1, {self.kernel}, x86_64: installed"
            )
            self.assertEqual(m.read_state(self.driver.rollback)["xone"], old)
            self.driver.execute(rollback=True)
        self.assertEqual(
            self.rows["xone"], f"xone/{old}, {self.kernel}, x86_64: installed"
        )
        self.assertFalse(self.driver.rollback.exists())

    def test_existing_sources_and_unmanaged_or_changed_config_survive(self):
        rel = list(m.CONFIG)
        preexisting = self.root / rel[0]
        preexisting.write_bytes(m.CONFIG[rel[0]])
        self.driver.execute()
        edited = self.root / rel[1]
        edited.write_text("local settings")
        replaced = self.root / rel[2]
        old = replaced.with_suffix(".old")
        replaced.rename(old)
        replaced.write_bytes(old.read_bytes())
        self.driver.execute(remove=True)
        self.assertTrue(preexisting.exists() and replaced.exists())
        self.assertEqual(edited.read_text(), "local settings")

    def test_loaded_modules_still_get_missing_config_and_firmware(self):
        self.driver.execute()
        path = self.root / next(iter(m.CONFIG))
        path.unlink()
        self.driver.firmware("02fe").unlink()

        def stage(pid, work):
            (work / (pid + ".bin")).write_text(pid)

        self.calls.clear()
        with patch.object(self.driver, "stage_firmware", side_effect=stage) as download:
            self.driver.execute()
        download.assert_called_once()
        self.assertTrue(path.exists())
        self.driver.verify_firmware("02fe")
        self.assertFalse(any(c[0] == "modprobe" for c in self.calls))

    def test_modified_firmware_and_conflicting_config_block_mutation(self):
        path = self.root / next(iter(m.CONFIG))
        path.write_text("custom")
        with self.assertRaisesRegex(ValueError, "Configuration conflict"):
            self.driver.execute()
        path.unlink()
        self.driver.firmware("02fe").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.driver.execute()
        self.assert_untouched()

    def test_bad_archive_and_unsafe_members_do_not_reach_dkms(self):
        for data in (
            b"junk",
            archive("xone", "../bad.c"),
            archive("xone", "dkms.conf", tarfile.SYMTYPE),
            archive("xone", "tampered.c"),
        ):
            if data != b"junk":
                m.PINS["xone"] = (*m.PINS["xone"][:2], m.sha(data))
            self.sources["xone"] = data
            with self.assertRaises(ValueError):
                self.driver.execute()
        self.assertFalse(self.driver.journal.exists())
        self.assertFalse(any(self.driver.state.iterdir()))
        self.assertEqual(self.protection, "enabled")

    def test_unavailable_exact_headers_and_package_failure_stop_before_mutation(self):
        self.release.write_text("other")
        for plan in (
            "",
            "linux-neptune-72-headers 1.3",
            "linux-neptune-72-headers 1.2\nlinux-neptune-72 1.2",
            self.plan,
        ):
            self.plan = plan
            with self.assertRaisesRegex(ValueError, "package"):
                self.driver.execute()
        self.failure = ("pacman", "-Sp")
        with self.assertRaisesRegex(ValueError, "resolution failed"):
            self.driver.execute()
        self.assert_untouched()

    def test_missing_build_package_does_not_initialize_keys_or_install(self):
        self.packages = "gcc\nmake"
        self.plan = "dkms 3"
        with self.assertRaisesRegex(ValueError, "separately.*dkms"):
            self.driver.execute()
        self.assert_untouched()

    def test_unknown_protection_for_both_actions(self):
        self.protection = "unknown"
        for remove in (False, True):
            with self.assertRaisesRegex(ValueError, "protection"):
                self.driver.execute(remove)
        self.assert_untouched()

    def test_disk_tools_and_live_conflicts_block_install(self):
        with patch.object(
            m.shutil, "disk_usage", return_value=m.shutil._ntuple_diskusage(1, 1, 0)
        ):
            with self.assertRaisesRegex(ValueError, "MiB"):
                self.driver.execute()
        with patch.object(m.shutil, "which", return_value=None):
            with self.assertRaisesRegex(ValueError, "Missing maintenance tool"):
                self.driver.execute()
        (self.root / "sys/module/mt76x2u").mkdir()
        with self.assertRaisesRegex(ValueError, "mt76x2u"):
            self.driver.execute()
        self.assert_untouched()

    def test_small_separate_var_and_disk_pressure_after_staging(self):
        def space(mib):
            return m.shutil._ntuple_diskusage(600 << 20, (600 - mib) << 20, mib << 20)

        with patch.object(
            m.shutil,
            "disk_usage",
            side_effect=[space(559), space(163), space(559), space(95)],
        ):
            with self.assertRaisesRegex(ValueError, "96 MiB available on /var/lib"):
                self.driver.execute()
        self.assertTrue(any(c[0] == "fetch" for c in self.calls))
        self.assertFalse(self.driver.journal.exists())
        self.assertNotIn(("steamos-readonly", "disable"), self.calls)

    def test_repair_fixes_matching_legacy_firmware_permissions(self):
        firmware = self.driver.firmware("02fe")
        firmware.chmod(0o666)
        self.driver.execute()
        self.assertEqual(firmware.stat().st_mode & 0o777, 0o644)

    def test_verify_checks_existing_files_without_install_or_protection_changes(self):
        self.driver.execute()
        self.calls.clear()
        before = {f: f.stat().st_ctime_ns for f in self.root.rglob("*")}
        self.assertIn("passed", self.driver.verify())
        self.assertEqual(
            before, {f: f.stat().st_ctime_ns for f in self.root.rglob("*")}
        )
        self.assertTrue(
            all(c[:2] in (("dkms", "status"), ("modinfo", "-k")) for c in self.calls)
        )
        for pid in m.FIRMWARE:
            firmware = self.driver.firmware(pid)
            firmware.chmod(0o666)
            with self.assertRaisesRegex(ValueError, f"{pid}.bin.*0666"):
                self.driver.verify()
            self.assertEqual(firmware.stat().st_mode & 0o777, 0o666)
            firmware.chmod(0o644)
        self.assertIn("passed", self.driver.verify())
        firmware.write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.driver.verify()
        self.assertEqual(firmware.read_bytes(), b"modified")

    def test_verify_incomplete_install_never_repairs(self):
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.driver.verify()
        self.assert_untouched()
        self.driver.execute()
        path = self.root / next(iter(m.CONFIG))
        path.unlink()
        with self.assertRaisesRegex(ValueError, "Missing autoload"):
            self.driver.verify()
        self.assertFalse(path.exists())

    def test_only_exact_disabled_status_allows_predicate_exit_one(self):
        with patch.object(m.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, "disabled\n")
            self.assertEqual(m.command("steamos-readonly", "status"), "disabled")
            for args in [("steamos-readonly", "disable"), ("dkms", "status")]:
                with self.assertRaises(subprocess.CalledProcessError):
                    m.command(*args)
            for rc, out in [
                (1, "enabled"),
                (1, ""),
                (1, "disabled, but loaded sysexts"),
                (2, "disabled"),
            ]:
                run.return_value = subprocess.CompletedProcess([], rc, out)
                with self.assertRaises(subprocess.CalledProcessError):
                    m.command("steamos-readonly", "status")

    def test_incomplete_install_preserves_progress_and_blocks_retry(self):
        self.failure = ("dkms", "install", "-m", "xpad-noone")
        with self.assertRaises(subprocess.CalledProcessError):
            self.driver.execute()
        self.assertEqual(self.protection, "enabled")
        record = m.read_state(self.driver.journal)
        self.assertEqual(record["stage"], "install-xpad-noone")
        self.assertEqual(set(self.rows), {"xone"})
        self.calls.clear()
        self.failure = None
        for remove in (False, True):
            with self.assertRaisesRegex(ValueError, "incomplete"):
                self.driver.execute(remove)
        self.assertFalse(self.calls)
        observed = self.driver.inspect()
        self.assertEqual(observed["operation"], record)
        self.assertEqual(observed["protection"], "enabled")
        self.assertEqual(observed["registrations"]["xpad-noone"], {})
        self.assertIn(self.kernel, observed["registrations"]["xone"])
        self.assertEqual(m.read_state(self.driver.journal), record)
        self.assertTrue(
            all(
                c[:2] in [("dkms", "status"), ("steamos-readonly", "status")]
                for c in self.calls
            )
        )

    def test_interrupt_and_restore_failure_are_not_success(self):
        with patch.object(self.driver, "install", side_effect=InterruptedError()):
            with self.assertRaises(InterruptedError):
                self.driver.execute()
        self.assertEqual(self.protection, "enabled")
        self.assertNotEqual(m.read_state(self.driver.journal)["stage"], "complete")

    def test_failed_restore_stops_completion(self):
        self.ignore = ("steamos-readonly", "enable")
        with self.assertRaisesRegex(ValueError, "restoration failed"):
            self.driver.execute()
        self.assertNotEqual(m.read_state(self.driver.journal)["stage"], "complete")

    def test_failed_module_load_is_not_success_even_if_command_returned_zero(self):
        self.protection = "disabled"
        self.ignore = ("modprobe", "xone_dongle")
        with self.assertRaisesRegex(ValueError, "did not load"):
            self.driver.execute()
        self.assertEqual(self.protection, "disabled")
        self.assertNotIn(("steamos-readonly", "enable"), self.calls)

    def test_unload_failure_aborts_before_dkms_removal(self):
        self.driver.execute()
        self.ignore = ("rmmod",)
        with self.assertRaisesRegex(ValueError, "still loaded"):
            self.driver.execute(True)
        self.assertEqual(len(self.rows), 2)
        self.assertEqual(self.protection, "enabled")

    def test_partial_removal_preserves_config(self):
        self.driver.execute()
        self.ignore = ("dkms", "remove", "-m", "xpad-noone")
        with self.assertRaisesRegex(ValueError, "registration remains"):
            self.driver.execute(True)
        self.assertEqual(self.protection, "enabled")
        self.assertTrue(all((self.root / r).exists() for r in m.CONFIG))
        self.assertEqual(
            m.read_state(self.driver.journal)["stage"], "remove-xpad-noone"
        )

    def test_broken_registration_foreign_kernel_or_modified_source_block_remove(self):
        self.driver.execute()
        good = self.rows["xone"]
        self.calls.clear()
        for row in (
            good.replace("installed", "not installed"),
            good.replace("unknown", "foreign").replace(m.VERSIONS["xone"], "foreign"),
            good + "\n" + good.replace(self.kernel, "other"),
        ):
            self.rows["xone"] = row
            with self.assertRaises(ValueError):
                self.driver.execute(True)
        self.rows["xone"] = good
        (self.driver.source("xone", m.VERSIONS["xone"]) / "dkms.conf").write_text(
            "changed"
        )
        with self.assertRaisesRegex(ValueError, "build inputs"):
            self.driver.execute(True)
        self.assertNotIn(("steamos-readonly", "disable"), self.calls)

    def test_binding_is_independent_of_module_load(self):
        dev = self.root / "sys/bus/usb/devices/1-1.3"
        interface = dev / "1-1.3:1.0"
        interface.mkdir(parents=True)
        (dev / "idVendor").write_text("045e")
        (dev / "idProduct").write_text("02fe")
        with self.assertRaisesRegex(ValueError, "binding failed"):
            self.driver.binding()
        driver = self.root / "xone-dongle"
        driver.mkdir()
        (interface / "driver").symlink_to(driver)
        self.assertIn("Adapter bound", self.driver.execute())

    def test_foreign_loaded_module_blocks_removal(self):
        self.driver.execute()
        (self.root / "sys/module/xone_dongle/srcversion").write_text("XYZ")
        with self.assertRaisesRegex(ValueError, "differs from disk"):
            self.driver.execute(True)
        self.assertFalse(any(c[0] == "rmmod" for c in self.calls))

    def test_firmware_checked_before_and_after_extraction(self):
        work = self.root / "var"
        self.driver.fetch = lambda url, path: path.write_bytes(b"cab")
        with patch.object(m.subprocess, "run") as extractor:
            with self.assertRaisesRegex(ValueError, "cabinet digest"):
                self.driver.stage_firmware("02fe", work)
            extractor.assert_not_called()
            with patch.dict(m.CAB_HASHES, {"02fe": m.sha(b"cab")}):
                with self.assertRaisesRegex(ValueError, "firmware digest"):
                    self.driver.stage_firmware("02fe", work)
                extractor.assert_called_once()

    def test_unsafe_existing_build_paths_block_install(self):
        src = self.driver.source("xone", m.VERSIONS["xone"])
        src.mkdir()
        (src / "dkms.conf").symlink_to(self.release)
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            self.driver.execute()
        self.assert_untouched()

    def test_changed_plan_during_download_stops_before_system_writes(self):
        def changed(url, path):
            self.fetch(url, path)
            self.protection = "disabled"

        self.driver.fetch = changed
        with self.assertRaisesRegex(ValueError, "changed during preflight"):
            self.driver.execute()
        self.assertFalse(self.driver.journal.exists())
        self.assertFalse(self.rows)


class PackageLayoutTests(unittest.TestCase):
    def test_rollback_layouts_and_missing_dependencies(self):
        worker = runpy.run_path(
            str(Path(__file__).resolve().parents[1] / "scripts/deck-transaction.py")
        )
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp)
            for rel in worker["FILES"]:
                path = tree / rel
                path.parent.mkdir(exist_ok=True)
                path.touch()
            fingerprints = [worker["fingerprint"](tree)]
            for rel in (
                "xone_diagnostics.py",
                "xone_runtime.py",
                "xone_maintenance.py",
                "xone_reset.py",
            ):
                (tree / "scripts" / rel).touch()
                fingerprints.append(worker["fingerprint"](tree))
            self.assertEqual(len(set(fingerprints)), 5)
            (tree / "scripts/xone_runtime.py").unlink()
            with self.assertRaisesRegex(ValueError, "incomplete"):
                worker["fingerprint"](tree)
