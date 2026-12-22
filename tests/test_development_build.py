import asyncio
import importlib
import io
from pathlib import Path
import runpy
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

sys.modules.setdefault("decky", types.SimpleNamespace(logger=Mock()))
main = importlib.import_module("main")


class DevelopmentUpdateTests(unittest.TestCase):
    def test_withdrawn_reset_cannot_be_called_or_staged(self):
        self.assertFalse(hasattr(main.Plugin, "reset_dongle"))
        root = Path(__file__).resolve().parents[1]
        self.assertFalse((root / "defaults/scripts/xone_reset.py").exists())
        worker = runpy.run_path(str(root / "scripts/deck-transaction.py"))
        archive = io.BytesIO()
        with ZipFile(archive, "w") as output:
            for name in worker["SUPPORTED_FILES"]:
                output.writestr(worker["NAME"] + "/" + name, b"")
        data = archive.getvalue()
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(
            ValueError, "unexpected archive member scripts/xone_reset"
        ):
            worker["unpack"](data, worker["digest"](data), Path(tmp))

    def test_all_update_entry_points_are_disabled_before_io(self):
        plugin = main.Plugin()
        with patch.object(main.subprocess, "run") as run:
            self.assertFalse(
                asyncio.run(plugin.check_for_updates())["update_available"]
            )
            self.assertFalse(
                asyncio.run(plugin.download_latest_release("unused"))["success"]
            )
            self.assertFalse(asyncio.run(plugin.apply_update())["success"])
            run.assert_not_called()
