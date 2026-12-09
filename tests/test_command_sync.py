"""Regression tests for safe, retryable Discord slash-command sync."""

from __future__ import annotations

import asyncio
import unittest

from command_sync import ApplicationCommandSync


class ApplicationCommandSyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_successful_sync_runs_only_once_across_reconnects(self) -> None:
        sync_guard = ApplicationCommandSync()
        calls = 0

        async def sync():
            nonlocal calls
            calls += 1
            return ["help", "profile"]

        first = await sync_guard.sync_once(sync)
        second = await sync_guard.sync_once(sync)

        self.assertEqual(first, ["help", "profile"])
        self.assertIsNone(second)
        self.assertEqual(calls, 1)
        self.assertTrue(sync_guard.synced)

    async def test_failed_sync_does_not_mark_commands_synced(self) -> None:
        sync_guard = ApplicationCommandSync()
        calls = 0

        async def sync():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OSError("temporary Discord API failure")
            return ["help"]

        with self.assertRaisesRegex(OSError, "temporary Discord API failure"):
            await sync_guard.sync_once(sync)

        self.assertFalse(sync_guard.synced)
        self.assertEqual(await sync_guard.sync_once(sync), ["help"])
        self.assertTrue(sync_guard.synced)
        self.assertEqual(calls, 2)

    async def test_concurrent_ready_events_share_one_sync_attempt(self) -> None:
        sync_guard = ApplicationCommandSync()
        calls = 0
        release_sync = asyncio.Event()

        async def sync():
            nonlocal calls
            calls += 1
            await release_sync.wait()
            return ["help"]

        first = asyncio.create_task(sync_guard.sync_once(sync))
        second = asyncio.create_task(sync_guard.sync_once(sync))
        await asyncio.sleep(0)
        release_sync.set()
        results = await asyncio.gather(first, second)

        self.assertEqual(calls, 1)
        self.assertEqual(sum(result is not None for result in results), 1)
        self.assertTrue(sync_guard.synced)


if __name__ == "__main__":
    unittest.main()
