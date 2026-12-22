import io
from pathlib import Path
import runpy
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


r = SimpleNamespace(
    **runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "scripts/driver-rehearsal.py")
    )
)
dongle = "usr/lib/modules/k/updates/dkms/xone_dongle.ko.zst"


def archive(rows):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        for name, data in rows:
            entry = tarfile.TarInfo(name)
            if data is None:
                entry.type = tarfile.SYMTYPE
                entry.linkname = "../other"
                tar.addfile(entry)
            else:
                entry.size = len(data)
                entry.mode = 0o666
                tar.addfile(entry, io.BytesIO(data))
    return stream.getvalue()


class RehearsalTests(unittest.TestCase):
    def test_certificate_symbols_and_size_must_fit_one_section(self):
        data = bytes(16) + b"test" + bytes(4) + (4).to_bytes(8, "little")
        sections = "  [ 3] .init.data PROGBITS 00002000 000010 000010 00 WA"
        symbols = (
            "10: 2000 0 NOTYPE GLOBAL DEFAULT 3 system_certificate_list\n"
            "11: 2008 0 NOTYPE GLOBAL DEFAULT 3 system_certificate_list_size\n"
        )
        self.assertEqual(r.embedded_certificate(data, sections, symbols), b"test")
        for image, rows in (
            (data[:-1], symbols),
            (data, symbols * 2),
            (data, ""),
            (data, symbols.replace("2008", "2010")),
            (data, symbols.replace("DEFAULT 3", "DEFAULT 4", 1)),
            (data[:-8] + (20).to_bytes(8, "little"), symbols),
        ):
            with self.assertRaises(ValueError):
                r.embedded_certificate(image, sections, rows)

    def test_wrong_certificate_control_rejects_unrelated_errors_and_success(self):
        with tempfile.TemporaryDirectory() as work, patch.dict(
            r.verify_signed.__globals__,
            run=lambda *args: b"data",
            split_module=lambda data: (data, b"sig"),
        ), patch("subprocess.run") as proc:
            proc.return_value = SimpleNamespace(
                returncode=4, stderr=b"signer certificate not found"
            )
            r.verify_signed("module", Path(work), "cert", expect_other_signer=True)
            for code, message in (
                (0, b""),
                (4, b"bad signature"),
                (1, b"missing file"),
            ):
                proc.return_value = SimpleNamespace(returncode=code, stderr=message)
                with self.assertRaises(ValueError):
                    r.verify_signed(
                        "module", Path(work), "cert", expect_other_signer=True
                    )

    def test_signed_payload_boundary(self):
        body = b"fake-elf"
        sig = b"detached"
        trailer = (
            bytes([0, 0, 2, 0, 0, 0, 0, 0]) + len(sig).to_bytes(4, "big") + r.MARKER
        )
        self.assertEqual(r.split_module(body + sig + trailer), (body, sig))
        for data in (
            body,
            body + trailer,
            b"body" + sig + bytes(12) + r.MARKER,
            body + sig + trailer[:-1],
        ):
            with self.assertRaises(ValueError):
                r.split_module(data)

    def test_fresh_restore_checks_content_and_reports_original_modes(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work) / "scratch"
            manifest = f"{r.sha(b'data')}  {dongle}\n".encode()
            data = archive([(dongle, b"data")])
            modes = r.restore(data, manifest, root)
            self.assertEqual(modes[dongle], 0o666)
            self.assertEqual((root / dongle).read_bytes(), b"data")
            with self.assertRaisesRegex(ValueError, "fresh"):
                r.restore(data, manifest, root)
            with self.assertRaisesRegex(ValueError, "Digest mismatch"):
                r.pinned(root / dongle, r.sha(b"other"))

    def test_corrupt_incomplete_unsafe_and_duplicate_inputs(self):
        pair = (dongle, b"data")
        manifest = f"{r.sha(b'data')}  {dongle}\n".encode()
        for rows in (
            [],
            [pair, pair],
            [(dongle, b"wrong")],
            [(dongle, None)],
            [("../outside", b"data")],
            [pair, ("extra", b"other")],
        ):
            with self.subTest(rows=rows), tempfile.TemporaryDirectory() as work:
                with self.assertRaises(ValueError):
                    r.restore(archive(rows), manifest, Path(work) / "scratch")
                self.assertFalse((Path(work) / "outside").exists())
