"""Regression tests for safe legacy imports and durable state reloads."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import bot_persistence


class FakeConnection:
    def __init__(self, rows: dict[str, dict], inserts: list[tuple[str, dict]]) -> None:
        self.rows = rows
        self.inserts = inserts
        self._result: tuple[dict] | None = None

    def execute(self, query: str, params: tuple) -> FakeConnection:
        statement = " ".join(query.split())
        if statement.startswith("SELECT data FROM discord_bot_state"):
            store_key = params[0]
            data = self.rows.get(store_key)
            self._result = (copy.deepcopy(data),) if data is not None else None
        elif statement.startswith("INSERT INTO discord_bot_state"):
            store_key, jsonb_data = params
            data = copy.deepcopy(jsonb_data.obj)
            self.inserts.append((store_key, data))
            self.rows.setdefault(store_key, data)
            self._result = None
        else:
            raise AssertionError(f"Unexpected database query: {statement}")
        return self

    def fetchone(self) -> tuple[dict] | None:
        return self._result


class FakePool:
    def __init__(self, rows: dict[str, dict] | None = None) -> None:
        self.rows = copy.deepcopy(rows or {})
        self.inserts: list[tuple[str, dict]] = []

    @contextmanager
    def connection(self):
        yield FakeConnection(self.rows, self.inserts)


class LoadDocumentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.directory = Path(self.temp_dir.name)

    def make_legacy_file(self, name: str, contents: str) -> Path:
        path = self.directory / name
        path.write_text(contents, encoding="utf-8")
        return path

    def test_legacy_file_is_imported_only_while_database_record_is_absent(self) -> None:
        store_key = "guild:42"
        legacy_data = {"members": {"7": {"xp": 25}}}
        legacy_path = self.make_legacy_file(
            "legacy.json", json.dumps(legacy_data)
        )
        pool = FakePool()

        with patch.object(bot_persistence, "_get_pool", return_value=pool):
            self.assertEqual(
                bot_persistence.load_document(store_key, legacy_path, {}),
                legacy_data,
            )
            self.assertEqual(pool.rows[store_key], legacy_data)
            self.assertEqual(len(pool.inserts), 1)

            stale_data = {"members": {"7": {"xp": 1}}}
            legacy_path.write_text(json.dumps(stale_data), encoding="utf-8")
            self.assertEqual(
                bot_persistence.load_document(store_key, legacy_path, {}),
                legacy_data,
            )

        self.assertEqual(pool.rows[store_key], legacy_data)
        self.assertEqual(len(pool.inserts), 1)

    def test_database_state_wins_over_stale_file_and_survives_fileless_reload(self) -> None:
        store_key = "guild:42"
        database_data = {"members": {"7": {"xp": 120}}}
        stale_data = {"members": {"7": {"xp": 5}}}
        legacy_path = self.make_legacy_file(
            "legacy.json", json.dumps(stale_data)
        )
        pool = FakePool({store_key: database_data})

        with patch.object(bot_persistence, "_get_pool", return_value=pool):
            self.assertEqual(
                bot_persistence.load_document(store_key, legacy_path, {}),
                database_data,
            )

            legacy_path.unlink()
            self.assertEqual(
                bot_persistence.load_document(store_key, legacy_path, {}),
                database_data,
            )

        self.assertEqual(pool.rows[store_key], database_data)
        self.assertEqual(pool.inserts, [])

    def test_malformed_legacy_file_does_not_create_database_state(self) -> None:
        invalid_documents = ("{not valid json", "[]")

        for index, contents in enumerate(invalid_documents):
            with self.subTest(contents=contents):
                store_key = f"guild:{index}"
                legacy_path = self.make_legacy_file(
                    f"malformed-{index}.json", contents
                )
                pool = FakePool()

                with patch.object(bot_persistence, "_get_pool", return_value=pool):
                    with self.assertRaisesRegex(RuntimeError, "Legacy bot state"):
                        bot_persistence.load_document(store_key, legacy_path, {})

                self.assertNotIn(store_key, pool.rows)
                self.assertEqual(pool.inserts, [])

    def test_malformed_legacy_file_cannot_overwrite_existing_database_state(self) -> None:
        store_key = "guild:42"
        database_data = {"members": {"7": {"xp": 120}}}
        legacy_path = self.make_legacy_file("malformed.json", "{not valid json")
        pool = FakePool({store_key: database_data})

        with patch.object(bot_persistence, "_get_pool", return_value=pool):
            self.assertEqual(
                bot_persistence.load_document(store_key, legacy_path, {}),
                database_data,
            )

        self.assertEqual(pool.rows[store_key], database_data)
        self.assertEqual(pool.inserts, [])


if __name__ == "__main__":
    unittest.main()
