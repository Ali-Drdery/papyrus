"""Bounded, process-local storage for a single event loop."""

from collections import OrderedDict
from collections.abc import Sequence

from papyrus.core.interfaces import EngineFailure
from papyrus.core.models import OpenResponse


class MemorySliceStore:
    def __init__(self, capacity: int = 512) -> None:
        if capacity < 1:
            raise ValueError("capacity must be positive")
        self._capacity = capacity
        self._entries: OrderedDict[tuple[str, bytes, str], str] = OrderedDict()

    async def save(self, url: str, scope: bytes, slices: Sequence[OpenResponse]) -> None:
        # Serialize first to detach mutable warning lists. No awaits during the commit.
        if len(slices) > self._capacity:
            raise EngineFailure("internal")
        pending: dict[tuple[str, bytes, str], str] = {}
        for item in slices:
            key = (url, scope, item.slice_id)
            payload = item.model_dump_json()
            if key in pending or self._entries.get(key, payload) != payload:
                raise EngineFailure("internal")
            pending[key] = payload
        for key, payload in pending.items():
            self._entries[key] = payload
            self._entries.move_to_end(key)
        while len(self._entries) > self._capacity:
            self._entries.popitem(last=False)

    async def get(self, url: str, scope: bytes, slice_id: str) -> OpenResponse | None:
        key = (url, scope, slice_id)
        if key not in self._entries:
            return None
        self._entries.move_to_end(key)
        return OpenResponse.model_validate_json(self._entries[key])
