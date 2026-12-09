"""Regression tests for non-blocking, durable XP persistence."""

from __future__ import annotations

import asyncio
import copy
import threading
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

import bot_persistence
import leveling_system
from leveling_system import LevelingSystem


class AsyncDocumentSaveTests(unittest.IsolatedAsyncioTestCase):
    async def test_sync_database_write_does_not_block_event_loop(self) -> None:
        started = threading.Event()
        release = threading.Event()

        def slow_save(_store_key: str, _data: dict) -> None:
            started.set()
            if not release.wait(timeout=3):
                raise TimeoutError("test did not release the database write")

        with patch.object(bot_persistence, "save_document", side_effect=slow_save):
            save_task = asyncio.create_task(
                bot_persistence.save_document_async("level_data", {"xp": 1})
            )
            try:
                self.assertTrue(
                    await asyncio.to_thread(started.wait, 1),
                    "background database write did not start",
                )
                await asyncio.sleep(0.01)
                self.assertFalse(save_task.done())
            finally:
                release.set()
            await save_task


class LevelingSystemSaveQueueTests(unittest.IsolatedAsyncioTestCase):
    def make_system(self) -> LevelingSystem:
        with patch.object(leveling_system, "load_document", return_value={}):
            return LevelingSystem(bot=object())

    async def test_coalesces_pending_snapshots_and_flushes_latest_on_close(self) -> None:
        system = self.make_system()
        first_save_started = asyncio.Event()
        release_first_save = asyncio.Event()
        saved: list[dict] = []

        async def controlled_save(snapshot: dict) -> None:
            saved.append(copy.deepcopy(snapshot))
            if len(saved) == 1:
                first_save_started.set()
                await release_first_save.wait()

        with patch.object(system, "_save_level_data", side_effect=controlled_save):
            system.level_data = {"42": {"7": {"xp": 10}}}
            system._safe_save_level_data()
            await asyncio.wait_for(first_save_started.wait(), timeout=1)

            system.level_data["42"]["7"]["xp"] = 25
            system._safe_save_level_data()
            system.level_data["42"]["8"] = {"xp": 5}
            system._safe_save_level_data()
            release_first_save.set()

            await asyncio.wait_for(system.close(), timeout=1)

        self.assertEqual(len(saved), 2)
        self.assertEqual(
            saved[-1],
            {"42": {"7": {"xp": 25}, "8": {"xp": 5}}},
        )
        self.assertIsNone(system.last_level_data_save_error)

    async def test_failed_save_is_visible_retained_and_retried_before_close(self) -> None:
        system = self.make_system()
        attempts = 0
        saved: list[dict] = []

        async def fail_once(snapshot: dict) -> None:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError("temporary database outage")
            saved.append(copy.deepcopy(snapshot))

        output = StringIO()
        with patch.object(
            system, "_save_level_data", side_effect=fail_once
        ), redirect_stdout(output):
            system.level_data = {"42": {"7": {"xp": 35}}}
            system._safe_save_level_data()
            await asyncio.wait_for(system.close(), timeout=3)

        self.assertEqual(attempts, 2)
        self.assertEqual(saved, [{"42": {"7": {"xp": 35}}}])
        self.assertIn("temporary database outage", output.getvalue())
        self.assertIsNone(system.last_level_data_save_error)

    async def test_close_restarts_cancelled_writer_with_pending_snapshot(self) -> None:
        system = self.make_system()
        save_started = asyncio.Event()
        saved: list[dict] = []

        async def interrupted_save(_snapshot: dict) -> None:
            save_started.set()
            await asyncio.Event().wait()

        async def successful_save(snapshot: dict) -> None:
            saved.append(copy.deepcopy(snapshot))

        system.level_data = {"42": {"7": {"xp": 50}}}
        with patch.object(system, "_save_level_data", side_effect=interrupted_save):
            system._safe_save_level_data()
            await asyncio.wait_for(save_started.wait(), timeout=1)
            writer = system._level_data_save_task
            writer.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await writer

        with patch.object(system, "_save_level_data", side_effect=successful_save):
            await asyncio.wait_for(system.close(), timeout=1)

        self.assertEqual(saved, [{"42": {"7": {"xp": 50}}}])


if __name__ == "__main__":
    unittest.main()
