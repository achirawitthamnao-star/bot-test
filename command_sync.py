"""Retryable, once-per-process synchronization for Discord application commands."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from typing import Any


class ApplicationCommandSync:
    """Serialize command sync attempts and remember only successful syncs."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._synced = False

    @property
    def synced(self) -> bool:
        return self._synced

    async def sync_once(
        self,
        sync: Callable[[], Awaitable[Sequence[Any]]],
    ) -> Sequence[Any] | None:
        async with self._lock:
            if self._synced:
                return None

            commands = await sync()
            self._synced = True
            return commands
