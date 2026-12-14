"""A small SQLite cache with per-entry expiry, so live results survive restarts and are shared across workers."""

import json
import sqlite3
import threading
import time
from pathlib import Path


class TTLCache:
    """Stores JSON-serializable values by string key. ":memory:" (the default) keeps everything in this process."""

    def __init__(self, path: str | Path = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False, timeout=5)
        self._lock = threading.Lock()
        with self._lock, self._db:
            if path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, expires REAL, value TEXT)")

    def get(self, key: str):
        with self._lock:
            row = self._db.execute("SELECT expires, value FROM cache WHERE key = ?", (key,)).fetchone()
        if row is None or row[0] < time.time():
            return None
        return json.loads(row[1])

    def set(self, key: str, value, ttl: float) -> None:
        with self._lock, self._db:
            now = time.time()
            self._db.execute(
                "INSERT OR REPLACE INTO cache (key, expires, value) VALUES (?, ?, ?)",
                (key, now + ttl, json.dumps(value)),
            )
            self._db.execute("DELETE FROM cache WHERE expires < ?", (now,))
