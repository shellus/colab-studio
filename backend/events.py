from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Optional


class EventBroadcaster:
    """进程内 SSE 事件广播器：统一分配递增事件 ID，支持按用户过滤，不阻塞慢客户端。"""

    def __init__(self, max_queue_size: int = 64):
        self._max_queue_size = max_queue_size
        self._subscribers: dict[asyncio.Queue[tuple[int, str, dict[str, Any]]], Optional[str]] = {}
        self._seq: int = 0

    @property
    def current_seq(self) -> int:
        return self._seq

    def next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def subscribed_owners(self) -> set[Optional[str]]:
        return set(self._subscribers.values())

    @asynccontextmanager
    async def subscribe(
        self, owner: Optional[str] = None
    ) -> AsyncIterator[asyncio.Queue[tuple[int, str, dict[str, Any]]]]:
        q: asyncio.Queue[tuple[int, str, dict[str, Any]]] = asyncio.Queue(maxsize=self._max_queue_size)
        self._subscribers[q] = owner
        try:
            yield q
        finally:
            self._subscribers.pop(q, None)

    def publish(
        self,
        event_type: str,
        data: dict[str, Any],
        target_owner: Optional[str] = None,
        *,
        admin_only: bool = False,
        include_admin_scope: bool = True,
    ) -> int:
        seq = self.next_seq()
        if not self._subscribers:
            return seq
        item = (seq, event_type, data)
        for q, sub_owner in list(self._subscribers.items()):
            if admin_only:
                if sub_owner is not None:
                    continue
            elif target_owner is not None:
                if sub_owner is None:
                    if not include_admin_scope:
                        continue
                elif sub_owner != target_owner:
                    continue
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(item)
            except asyncio.QueueFull:
                pass
        return seq


def format_sse_event(seq: int, event_type: str, data: dict[str, Any]) -> str:
    payload = json.dumps(data, ensure_ascii=False)
    return f"id: {seq}\nevent: {event_type}\ndata: {payload}\n\n"
