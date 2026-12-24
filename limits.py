"""Limits to what one person can do in a short time, so that they cannot leave the others without the app."""

import time
from collections import deque
from threading import Lock

WINDOW_MINUTES = 15
# Enough for any real use. Beyond it the oldest are forgotten, so an attack cannot fill the memory.
MAX_REMEMBERED = 10_000


class Limiter:
    """Allows each one to do something a number of times in the last minutes. It is kept in memory only."""

    def __init__(self, limit: int):
        """Set how many times are allowed."""
        self.limit = limit
        self.done: deque[tuple[float, str]] = deque(maxlen=MAX_REMEMBERED)
        self.lock = Lock()

    def allow(self, who: str) -> bool:
        """Count one more time, or return False if there have been too many."""
        # Unlike the time of day, this clock never goes back.
        now = time.monotonic()
        with self.lock:
            while self.done and self.done[0][0] <= now - WINDOW_MINUTES * 60:
                self.done.popleft()
            if sum(name == who for _, name in self.done) >= self.limit:
                return False
            self.done.append((now, who))
        return True
