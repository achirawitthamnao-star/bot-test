"""Durable JSON-document storage for Discord bot state."""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from typing import Any

from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool


_pool: ConnectionPool | None = None
_pool_opened = False
_pool_lock = threading.Lock()


def _get_pool() -> ConnectionPool:
    global _pool, _pool_opened

    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError(
            "DATABASE_URL is required for durable Discord bot state storage"
        )

    with _pool_lock:
        if _pool is None:
            _pool = ConnectionPool(
                conninfo=database_url,
                min_size=1,
                max_size=4,
                open=False,
            )
        if not _pool_opened:
            _pool.open(wait=True, timeout=10)
            _pool_opened = True

    return _pool


def _read_legacy_document(path: str | os.PathLike[str], default: Any) -> Any:
    legacy_path = Path(path)
    if not legacy_path.exists():
        return default

    try:
        raw = legacy_path.read_text(encoding="utf-8")
    except OSError as error:
        raise RuntimeError(f"Could not read legacy bot state {legacy_path}: {error}") from error

    if not raw.strip():
        return default

    try:
        document = json.loads(raw)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"Legacy bot state {legacy_path} is not valid JSON; refusing to import it"
        ) from error

    if not isinstance(document, dict):
        raise RuntimeError(
            f"Legacy bot state {legacy_path} must contain a JSON object"
        )
    return document


def load_document(
    store_key: str,
    legacy_path: str | os.PathLike[str],
    default: Any,
) -> Any:
    """Load a JSON document, importing a legacy file only when the row is absent."""
    if not store_key:
        raise ValueError("store_key must not be empty")

    pool = _get_pool()
    with pool.connection() as connection:
        row = connection.execute(
            "SELECT data FROM discord_bot_state WHERE store_key = %s",
            (store_key,),
        ).fetchone()
        if row is not None:
            if not isinstance(row[0], dict):
                raise RuntimeError(
                    f"Stored Discord bot state {store_key!r} is not a JSON object"
                )
            return row[0]

        legacy_data = _read_legacy_document(legacy_path, default)
        connection.execute(
            """
            INSERT INTO discord_bot_state (store_key, data)
            VALUES (%s, %s)
            ON CONFLICT (store_key) DO NOTHING
            """,
            (store_key, Jsonb(legacy_data)),
        )
        row = connection.execute(
            "SELECT data FROM discord_bot_state WHERE store_key = %s",
            (store_key,),
        ).fetchone()

    if row is None:
        raise RuntimeError(f"Could not initialize Discord bot state {store_key!r}")
    if not isinstance(row[0], dict):
        raise RuntimeError(
            f"Stored Discord bot state {store_key!r} is not a JSON object"
        )
    return row[0]


def save_document(store_key: str, data: dict[str, Any]) -> None:
    """Persist a complete JSON document to PostgreSQL."""
    if not store_key:
        raise ValueError("store_key must not be empty")
    if not isinstance(data, dict):
        raise TypeError(f"Discord bot state {store_key!r} must be a JSON object")

    pool = _get_pool()
    with pool.connection() as connection:
        connection.execute(
            """
            INSERT INTO discord_bot_state (store_key, data, updated_at)
            VALUES (%s, %s, now())
            ON CONFLICT (store_key) DO UPDATE
            SET data = EXCLUDED.data, updated_at = now()
            """,
            (store_key, Jsonb(data)),
        )


async def save_document_async(store_key: str, data: dict[str, Any]) -> None:
    """Persist a JSON document without blocking the asyncio event loop."""
    await asyncio.to_thread(save_document, store_key, data)
