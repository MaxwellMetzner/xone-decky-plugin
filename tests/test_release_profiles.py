import json
from pathlib import Path
import runpy
import shutil
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
prepare = runpy.run_path(str(ROOT / "scripts/package-dev.py"))["prepare"]


class ReleaseProfiles(unittest.TestCase):
    def checkout(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        target = Path(temp.name)
        for rel in (
            "package.json",
            "plugin.json",
            "defaults/scripts/xone_maintenance.py",
        ):
            (target / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, target / rel)
        return target

    def test_package_identifies_its_pinned_upstream_source(self):
        dest = self.checkout()
        package = prepare(dest, "c" * 40)
        plugin = json.loads((dest / "plugin.json").read_text())
        cfg = runpy.run_path(str(dest / "defaults/scripts/xone_maintenance.py"))
        owner, pin, archive = cfg["PINS"]["xone"]
        self.assertEqual(package["version"], plugin["version"])
        self.assertFalse(package["version"].endswith(".xone.1"))
        self.assertEqual(owner, "dlundqvist")
        self.assertEqual(package["xoneDriverCommit"], pin)
        self.assertIn(("xone", cfg["VERSIONS"]["xone"]), cfg["BUILD_HASHES"])
        self.assertEqual(len(archive), 64)
        self.assertEqual(package["xoneUpdateChannel"], "development")
        self.assertEqual(cfg["PINS"]["xpad-noone"][0], "forkymcforkface")
