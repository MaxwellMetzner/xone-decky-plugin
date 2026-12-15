"""Read aggregate stick report timing from one wireless xone gamepad on SteamOS."""

import fcntl
import json
import math
import os
from pathlib import Path
import select
import stat
import struct
import time

# Native 64-bit Linux input_event. Skip the value field entirely.
EVENT = struct.Struct("@llHH4x")
EVIOCSCLOCKID = 0x400445A0  # _IOW('E', 0xa0, int), private to this open fd
EV_SYN, EV_ABS, SYN_REPORT, SYN_DROPPED = 0, 3, 0, 3
STICKS = (0, 1, 3, 4)  # ABS_X, ABS_Y, ABS_RX, ABS_RY


def identify(root=Path("/sys/bus/usb/drivers/xone-dongle")):
    targets = []
    for interface in root.glob("*:*"):
        for pad in interface.glob("gip*/gip*.*"):
            if (pad / "driver").resolve().name != "xone-gip-gamepad":
                continue
            targets.extend(pad.glob("input/input*/event[0-9]*"))
    if len(targets) != 1:
        raise ValueError("Expected one wireless Xbox gamepad with one event node")
    event = targets[0]
    usb = event.resolve(strict=True).parents[5]
    major, minor = map(int, (event / "dev").read_text().strip().split(":"))
    return (
        event.name,
        os.makedev(major, minor),
        event.stat().st_ino,
        usb.name,
        int((usb / "devnum").read_text()),
    )


def distribution(samples):
    if not samples:
        return None
    values = sorted(samples)

    def percentile(p):
        return round(values[math.ceil(len(values) * p / 100) - 1] / 1000, 3)

    return {f"p{p}": percentile(p) for p in (50, 95, 99, 100)}


class Timing:
    def __init__(self):
        self.gaps = []
        self.delivery = []
        self.drops = 0
        self.last = None
        self.moved = self.dropping = False

    def consume(self, data, read_us):
        for sec, usec, kind, code in EVENT.iter_unpack(data):
            if kind == EV_ABS and code in STICKS and not self.dropping:
                self.moved = True
            if kind != EV_SYN:
                continue
            if code == SYN_DROPPED:
                self.drops += 1
                self.last = None
                self.dropping = True
            if code != SYN_REPORT:
                continue
            if self.moved and not self.dropping:
                stamp = sec * 1000000 + usec
                if stamp > read_us or (self.last is not None and stamp < self.last):
                    raise ValueError("Inconsistent event clock")
                if self.last is not None:
                    self.gaps.append(stamp - self.last)
                self.delivery.append(read_us - stamp)
                self.last = stamp
            self.moved = self.dropping = False

    def summary(self):
        return dict(
            stick_reports=len(self.delivery),
            reader_overflows=self.drops,
            gap_count=len(self.gaps),
            stick_interval_ms=distribution(self.gaps),
            event_to_reader_ms=distribution(self.delivery),
            gaps_over_16_67ms=sum(g > 16670 for g in self.gaps),
            gaps_over_33_33ms=sum(g > 33330 for g in self.gaps),
        )


def measure(seconds=25):
    if EVENT.size != 24 or not 1 <= seconds <= 30:
        raise ValueError("Requires 64-bit SteamOS and a 1-30 second sample")
    identity = identify()
    node, number, _, port, device = identity
    timing = Timing()
    fd = os.open("/dev/input/" + node, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISCHR(info.st_mode)
            or info.st_rdev != number
            or identify() != identity
        ):
            raise ValueError("Gamepad changed before sampling")
        fcntl.ioctl(fd, EVIOCSCLOCKID, struct.pack("i", time.CLOCK_MONOTONIC))
        deadline = time.monotonic() + seconds
        while (remaining := deadline - time.monotonic()) > 0:
            if not select.select([fd], [], [], remaining)[0]:
                break
            data = os.read(fd, EVENT.size * 128)
            if not data:
                raise ValueError("Gamepad disconnected")
            timing.consume(data, time.monotonic_ns() // 1000)
        if identify() != identity:
            raise ValueError("Gamepad changed during sampling")
    finally:
        os.close(fd)
    return dict(port=port, device=device, seconds=seconds, **timing.summary())


if __name__ == "__main__":
    print(json.dumps(measure(), sort_keys=True))
