"""Async process execution and passive Linux lifecycle signals for Xone."""

import asyncio
import errno
import json
import math
import os
import signal
import socket
import subprocess
import time
import stat
import tempfile
from pathlib import Path


async def _capture(stream, limit):
    # Keep both the introduction and the final failure context while draining pipes.
    head = bytearray()
    tail = bytearray()
    count = 0
    while True:
        block = await stream.read(16384)
        if not block:
            break
        count += len(block)
        split = min(len(block), limit // 2 - len(head))
        head.extend(block[:split])
        tail.extend(block[split:])
        if len(tail) > limit - limit // 2:
            del tail[: len(tail) - (limit - limit // 2)]
    middle = b"\n[output truncated]\n" if count > limit else b""
    return (head + middle + tail).decode("utf-8", "replace")


async def run(argv, *, timeout, env, limit=65536, check=False, pass_fds=()):
    proc = await asyncio.create_subprocess_exec(
        *argv,
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
        pass_fds=pass_fds,
    )
    completion = asyncio.gather(
        proc.wait(), _capture(proc.stdout, limit), _capture(proc.stderr, limit)
    )
    try:
        rc, out, err = await asyncio.wait_for(asyncio.shield(completion), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError) as error:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                break
            if sig == signal.SIGTERM:
                try:
                    await asyncio.wait_for(asyncio.shield(completion), 2)
                except asyncio.TimeoutError:
                    continue
                # Check the group even if its leader and both pipes have exited.
        # Keep ownership until the process is reaped and its pipes are closed.
        await asyncio.shield(completion)
        if isinstance(error, asyncio.TimeoutError):
            raise subprocess.TimeoutExpired(
                argv,
                timeout,
                output=completion.result()[1],
                stderr=completion.result()[2],
            ) from None
        raise
    result = subprocess.CompletedProcess(argv, rc, out, err)
    if check:
        result.check_returncode()
    return result


def sleep_offset():
    return time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()


class RecoveryBudget:
    """Called under the shared mutation lock immediately before a sysfs write."""

    def __init__(self, directory=None):
        self.directory = directory
        self.attempts = []

    def reserve(self, instance, boot, now):
        attempts = self.attempts
        if self.directory is not None:
            path = self.directory / "recovery-budget.json"
            try:
                with path.open("rb") as f:
                    data = json.loads(f.read(32769))
                if data["schema_version"] != 1:
                    raise ValueError("Unknown recovery budget format")
                attempts = data["attempts"] if data["boot"] == boot else []
            except FileNotFoundError:
                attempts = []
        recent = [(key, at) for key, at in attempts if now - at < 300]
        used = sorted(at for key, at in recent if key == instance)
        if len(used) >= 2:
            return max(1, math.ceil(300 - (now - used[0])))
        if used and now - used[-1] < 20:
            return max(1, math.ceil(20 - (now - used[-1])))
        if len(recent) >= 128:
            return 300
        recent.append((instance, now))
        if self.directory is not None:
            with tempfile.NamedTemporaryFile(
                mode="w", dir=self.directory, delete=False
            ) as f:
                temp = Path(f.name)
                try:
                    json.dump(dict(schema_version=1, boot=boot, attempts=recent), f)
                    f.flush()
                    os.fsync(f.fileno())
                    temp.replace(path)
                finally:
                    temp.unlink(missing_ok=True)
        self.attempts = recent
        return 0


def mutation_lock(directory):
    import fcntl

    directory.mkdir(mode=0o700, exist_ok=True)
    st = directory.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise PermissionError("operation state directory is not private")
    fd = os.open(
        directory / "operation.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
    )
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except BaseException:
        os.close(fd)
        raise


def lifecycle_event(data, products):
    """Return an allowlisted event type. Never retain the raw environment."""
    fields = dict(f.split(b"=", 1) for f in data.split(b"\0") if b"=" in f)
    action = fields.get(b"ACTION")
    if action not in (b"add", b"remove", b"bind", b"unbind"):
        return None
    if fields.get(b"SUBSYSTEM") == b"gip":
        return "gip_" + action.decode()
    product = fields.get(b"PRODUCT", b"").split(b"/")
    if fields.get(b"SUBSYSTEM") == b"usb" and len(product) == 3:
        try:
            if (
                int(product[0], 16) == 0x045E
                and f"{int(product[1],16):04x}" in products
            ):
                return "usb_" + action.decode()
        except ValueError:
            pass
    return None


def watch_uevents(loop, products, notify):
    """Kernel-sourced hints only. Periodic snapshots remain authoritative."""
    sock = socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, 15)

    def ready():
        try:
            data, _, flags, sender = sock.recvmsg(8192)
        except BlockingIOError:
            return
        except OSError as error:
            if error.errno == errno.ENOBUFS:
                notify("events_lost")
            else:
                loop.remove_reader(sock.fileno())
            return
        if sender[0] != 0 or flags & socket.MSG_TRUNC:
            return
        event = lifecycle_event(data, products)
        if event:
            notify(event)

    try:
        sock.setblocking(False)
        sock.bind((0, 1))
        loop.add_reader(sock.fileno(), ready)
    except BaseException:
        sock.close()
        raise
    return sock
