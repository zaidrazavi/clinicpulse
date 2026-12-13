"""In-process pub/sub for live sync (Server-Sent Events).

Every signed-in team member holds an SSE stream. When a patient submits an enquiry, or a
teammate changes a lead / adds a note / edits clinic settings, the change is broadcast and
every open dashboard updates instantly — no refresh, no polling.

Single-process by design (one Render instance). For multiple instances, swap this for
Redis pub/sub behind the same two methods.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any


class Broadcaster:
    def __init__(self) -> None:
        self._subs: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)

    @property
    def listeners(self) -> int:
        return len(self._subs)

    def publish(self, event: str, data: Any) -> None:
        msg = f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"
        for q in list(self._subs):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:  # a stuck client; drop it rather than block everyone
                self._subs.discard(q)
