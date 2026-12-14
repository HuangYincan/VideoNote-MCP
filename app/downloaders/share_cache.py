"""Briefly reuse successful page metadata between inspection and clip requests."""

import hashlib
import threading
import time
from collections import OrderedDict


class ShareCache:
    """Bounded per-process cache. Never store account credentials as keys."""

    def __init__(self, ttl=90, limit=16):
        self.ttl = ttl
        self.limit = limit
        self._items = OrderedDict()
        self._lock = threading.Lock()

    @staticmethod
    def key(url, account=""):
        return hashlib.sha256(f"{url}\0{account or ''}".encode()).digest()

    def get(self, key):
        with self._lock:
            now = time.monotonic()
            while self._items and next(iter(self._items.values()))[0] <= now:
                self._items.popitem(last=False)
            entry = self._items.get(key)
            return entry[1] if entry else None

    def put(self, key, value):
        with self._lock:
            self._items[key] = (time.monotonic() + self.ttl, value)
            self._items.move_to_end(key)
            while len(self._items) > self.limit:
                self._items.popitem(last=False)

    def clear(self):
        with self._lock:
            self._items.clear()
