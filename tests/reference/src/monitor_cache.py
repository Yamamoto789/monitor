"""Small process-local cache. A producer holds no lock during I/O."""

from collections import OrderedDict
from collections.abc import Callable, Hashable
from concurrent.futures import Future
from threading import Lock
from time import monotonic
from typing import Any, TypeVar

T = TypeVar("T")


class SnapshotCache:
    def __init__(self, capacity: int = 64, clock: Callable[[], float] = monotonic) -> None:
        self.capacity = capacity
        self.clock = clock
        self._lock = Lock()
        self._entries: OrderedDict[Hashable, tuple[float, Any]] = OrderedDict()
        self._pending: dict[Hashable, Future] = {}

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def get(self, key: Hashable, ttl: float, load: Callable[[], T], *, refresh: bool = False) -> T:
        with self._lock:
            pending = self._pending.get(key)
            if pending is None:
                cached = self._entries.get(key)
                if not refresh and cached and cached[0] > self.clock():
                    self._entries.move_to_end(key)
                    return cached[1]
                self._entries.pop(key, None)
                producer: Future = Future()
                self._pending[key] = producer
        if pending is not None:
            return pending.result()
        try:
            result = load()
            if isinstance(result, dict) and result.get("status") in {
                "UNAVAILABLE",
                "DEGRADED_STALE_FALLBACK",
            }:
                ttl = min(30, ttl)
            with self._lock:
                self._entries[key] = (self.clock() + ttl, result)
                if len(self._entries) > self.capacity:
                    self._entries.popitem(last=False)
            producer.set_result(result)
            return result
        except BaseException as exc:
            producer.set_exception(exc)
            raise
        finally:
            with self._lock:
                self._pending.pop(key, None)
