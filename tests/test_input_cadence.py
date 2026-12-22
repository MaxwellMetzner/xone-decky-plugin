from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.input_cadence import EVENT, Timing, identify


def event(us, kind=0, code=0):
    return EVENT.pack(1234, us, kind, code)


class TimingTests(unittest.TestCase):
    def test_batched_stick_changes_ignore_keys_triggers_and_idle_edges(self):
        t = Timing()
        t.consume(
            event(0, 1, 304)
            + event(1)
            + event(2, 3, 2)
            + event(3)
            + event(10, 3, 0)
            + event(20, 3, 1)
            + event(100)
            + event(8100, 3, 4),
            1234008200,
        )
        t.consume(event(8100) + event(41000, 3, 3) + event(42100), 1234043100)
        result = t.summary()
        self.assertEqual(result["stick_reports"], 3)
        self.assertEqual(result["gap_count"], 2)
        self.assertEqual(
            result["stick_interval_ms"], dict(p50=8, p95=34, p99=34, p100=34)
        )
        self.assertEqual(result["gaps_over_33_33ms"], 1)
        self.assertEqual(result["event_to_reader_ms"]["p50"], 8.1)

    def test_overflow_does_not_bridge_gaps(self):
        t = Timing()
        t.consume(
            event(0, 3)
            + event(1)
            + event(2, 3)
            + event(3, 0, 3)
            + event(4, 3)
            + event(5)
            + event(6, 3)
            + event(7),
            1234000100,
        )
        self.assertEqual(t.summary()["reader_overflows"], 1)
        self.assertEqual(t.summary()["stick_reports"], 2)
        self.assertIsNone(t.summary()["stick_interval_ms"])

    def test_clock_error_rejected(self):
        with self.assertRaises(ValueError):
            Timing().consume(event(0, 3) + event(10), 0)

    def test_only_one_gamepad_below_dongle(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "devnum").write_text("10")
            pad = root / "1-1:1.0/gip0/gip0.0"
            node = pad / "input/input7/event18"
            node.mkdir(parents=True)
            (node / "dev").write_text("13:82")
            with self.assertRaises(ValueError):
                identify(root)
            (pad / "driver").symlink_to(root / "xone-gip-gamepad")
            self.assertEqual(identify(root)[-2:], (root.name, 10))
            (node.parent / "event19").mkdir()
            with self.assertRaises(ValueError):
                identify(root)
