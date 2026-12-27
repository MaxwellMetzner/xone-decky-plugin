import asyncio
import importlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.modules.setdefault("decky", types.SimpleNamespace(logger=Mock()))
main = importlib.import_module("main")
runtime = main.runtime


@unittest.skipUnless(
    sys.platform.startswith("linux"), "Linux process and sysfs behavior"
)
class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_verify_uses_only_isolated_read_only_helper(self):
        plugin = main.Plugin()
        with patch.object(runtime, "run", new_callable=AsyncMock) as run:
            run.return_value = subprocess.CompletedProcess([], 0, "Verified\n", "")
            self.assertEqual(
                await plugin.verify_drivers(), {"success": True, "message": "Verified"}
            )
            self.assertEqual(run.await_count, 1)
            self.assertEqual(
                run.call_args.args[0],
                [
                    "/usr/bin/python3",
                    "-I",
                    "-B",
                    str(main._diagnostic_script.with_name("xone_maintenance.py")),
                    "verify",
                ],
            )
            run.return_value = subprocess.CompletedProcess(
                [], 1, "", "Maintenance stopped: Invalid firmware\n"
            )
            self.assertEqual(
                (await plugin.verify_drivers())["error"], "Invalid firmware"
            )
            run.side_effect = subprocess.TimeoutExpired("verify", 30)
            self.assertFalse((await plugin.verify_drivers())["success"])
            self.assertTrue(all(c.args[0][-1] == "verify" for c in run.await_args_list))

    async def test_command_drains_both_streams_and_keeps_event_loop_responsive(self):
        source = "import sys,time; print('a'*80000+'last'); print('b'*80000+'err',file=sys.stderr); time.sleep(.15); sys.exit(7)"
        job = asyncio.create_task(
            runtime.run([sys.executable, "-c", source], env={}, timeout=5, limit=512)
        )
        await asyncio.sleep(0.02)
        self.assertFalse(job.done())
        result = await job
        self.assertEqual(result.returncode, 7)
        for output, tail in ((result.stdout, "last"), (result.stderr, "err")):
            self.assertLess(len(output), 540)
            self.assertIn("truncated", output)
            self.assertTrue(output.strip().endswith(tail))

    async def test_command_timeout_and_cancellation_reap_child(self):
        with tempfile.TemporaryDirectory() as temp:
            for cancel in (False, True):
                pidfile = Path(temp) / str(cancel)
                source = "import os,sys,time; open(sys.argv[1],'w').write(str(os.getpid())); time.sleep(20)"
                job = asyncio.create_task(
                    runtime.run(
                        [sys.executable, "-c", source, str(pidfile)],
                        env={},
                        timeout=2 if cancel else 0.5,
                    )
                )
                for _ in range(100):
                    if pidfile.exists() and pidfile.stat().st_size:
                        break
                    await asyncio.sleep(0.01)
                pid = int(pidfile.read_text())
                if cancel:
                    job.cancel()
                with self.assertRaises(
                    asyncio.CancelledError if cancel else subprocess.TimeoutExpired
                ):
                    await job
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)

    async def test_lost_rpc_keeps_mutation_exclusive_until_completion(self):
        plugin = main.Plugin()
        entered, finish = asyncio.Event(), asyncio.Event()

        async def slow(_):
            entered.set()
            await finish.wait()
            return {"success": True}

        with tempfile.TemporaryDirectory() as temp:
            plugin._state_dir = Path(temp)
            caller = asyncio.create_task(main.observed_operation(slow)(plugin))
            await asyncio.wait_for(entered.wait(), 2)
            caller.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await caller
            before = await plugin.get_operation_status()
            self.assertTrue(before["active"])
            self.assertEqual(before["operation"]["stage"], "running")
            self.assertEqual((await plugin.install_drivers())["code"], "OPERATION_BUSY")
            second = main.Plugin()
            second._state_dir = Path(temp)
            self.assertEqual(
                (await second.uninstall_drivers())["code"], "OPERATION_BUSY"
            )
            unloading = asyncio.create_task(plugin._unload())
            await asyncio.sleep(0)
            self.assertFalse(unloading.done())
            self.assertEqual(
                (await plugin.enable_pairing())["code"], "PLUGIN_UNLOADING"
            )
            finish.set()
            await unloading
            status = await plugin.get_operation_status()
            self.assertFalse(status["active"])
            self.assertEqual(status["operation"]["stage"], "succeeded")
            self.assertEqual(status["operation"]["id"], before["operation"]["id"])
            os.close(runtime.mutation_lock(Path(temp)))

    async def test_unload_finishes_without_yielding_to_the_loop(self):
        plugin = main.Plugin()
        plugin._controller_input_task = asyncio.create_task(asyncio.sleep(60))
        plugin._diagnostic_task = asyncio.create_task(asyncio.sleep(60))
        with patch.object(main.diagnostics, "stop_commands") as stop:
            # Decky's socket listener can starve the loop during shutdown.
            with self.assertRaises(StopIteration):
                plugin._unload().send(None)
        stop.assert_called_once()
        await asyncio.sleep(0)
        self.assertTrue(plugin._controller_input_task.cancelled())
        self.assertTrue(plugin._diagnostic_task.cancelled())

    async def test_unload_during_preflight_never_starts_mutation(self):
        plugin = main.Plugin()
        before, release = asyncio.Event(), asyncio.Event()
        plugin._diagnostic_recorder = Mock()

        async def observe(action, stage, *args):
            if stage == "before":
                before.set()
                await release.wait()

        plugin._observe = observe
        mutation = AsyncMock(return_value={"success": True})

        async def work(_):
            return await mutation()

        caller = asyncio.create_task(main.observed_operation(work)(plugin))
        await before.wait()
        unloading = asyncio.create_task(plugin._unload())
        await asyncio.sleep(0)
        release.set()
        self.assertEqual((await caller)["code"], "PLUGIN_UNLOADING")
        await unloading
        mutation.assert_not_awaited()

    async def test_recovery_budget_survives_reload_and_expires(self):
        with tempfile.TemporaryDirectory() as temp:
            store = Path(temp)
            reserve = lambda key, boot, now: runtime.RecoveryBudget(store).reserve(
                key, boot, now
            )
            self.assertEqual(reserve("one", "boot", 10), 0)
            self.assertEqual(reserve("one", "boot", 12), 18)
            self.assertEqual(reserve("two", "boot", 12), 0)
            self.assertEqual(reserve("one", "boot", 30), 0)
            self.assertEqual(reserve("one", "boot", 60), 250)
            self.assertEqual(reserve("one", "boot", 310), 0)
            self.assertEqual(reserve("one", "newboot", 1), 0)

    async def test_uevent_filter_and_resume_invalidate_fault(self):
        def hint(subsystem, product):
            return runtime.lifecycle_event(
                b"ACTION=add\0SUBSYSTEM=" + subsystem + b"\0PRODUCT=" + product + b"\0",
                main.XONE_DONGLE_PRODUCTS,
            )

        self.assertIsNone(hint(b"usb", b"28de/1102/1"))
        self.assertIsNone(hint(b"usb", b"bad"))
        self.assertEqual(hint(b"usb", b"45e/2e6/100"), "usb_add")
        self.assertEqual(hint(b"gip", b""), "gip_add")
        plugin = main.Plugin()
        plugin._recovery_sleep_offset = 2
        plugin._recovery_interface = "/old"
        with patch.object(runtime, "sleep_offset", return_value=30):
            self.assertFalse(plugin._recovery_matches("/old"))
        self.assertIsNone(plugin._recovery_interface)

    async def test_uevent_burst_is_one_reconciliation_and_never_starts_recovery(self):
        plugin = main.Plugin()
        plugin._lifecycle_hints = set()
        plugin._diagnostic_wakeup = asyncio.Event()
        plugin._diagnostic_fault = None
        plugin._sleep_offset = 5
        plugin._recovery_interface = "/old"
        plugin.refresh_dongle = AsyncMock()
        for _ in range(100):
            plugin._on_device_event("usb_remove")
            plugin._on_device_event("usb_add")
        reconciled = asyncio.Event()

        async def observed(action, stage, **kwargs):
            if action == "lifecycle":
                self.assertEqual(
                    kwargs["outcome"]["events"],
                    ["usb_add", "usb_remove", "resume_observed"],
                )
                reconciled.set()

        plugin._observe = AsyncMock(side_effect=observed)
        with patch.object(runtime, "sleep_offset", return_value=12), patch.object(
            main.asyncio, "sleep", new_callable=AsyncMock
        ):
            watcher = asyncio.create_task(plugin._observe_changes())
            try:
                await asyncio.wait_for(reconciled.wait(), timeout=2)
            finally:
                watcher.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await watcher
        self.assertEqual(plugin._observe.await_count, 2)
        self.assertIsNone(plugin._recovery_interface)
        plugin.refresh_dongle.assert_not_awaited()
