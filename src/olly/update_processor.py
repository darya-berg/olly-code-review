"""Parallel users, sequential updates within one user, including callbacks."""
from __future__ import annotations

import asyncio
from typing import Any, Awaitable
from weakref import WeakValueDictionary

from telegram.ext import BaseUpdateProcessor


class UserUpdateProcessor(BaseUpdateProcessor):
    def __init__(self, max_concurrent_updates: int = 16):
        super().__init__(max_concurrent_updates)
        self._locks: WeakValueDictionary = WeakValueDictionary()

    async def initialize(self) -> None:
        pass

    async def shutdown(self) -> None:
        self._locks.clear()

    async def do_process_update(self, update: object, coroutine: Awaitable[Any]) -> None:
        user = getattr(update, 'effective_user', None)
        chat = getattr(update, 'effective_chat', None)
        key = ('user', user.id) if user else ('chat', chat.id) if chat else ('other', 0)
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            await coroutine
