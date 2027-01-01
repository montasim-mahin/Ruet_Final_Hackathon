"""Stops password guessing: after some wrong passwords, a username is closed to that address for ten minutes."""
import threading
import time
from typing import Callable, Dict, List, Tuple

Who = Tuple[str, str]  # username and address, so a guesser elsewhere can't lock the real user out

MAX_FAILURES = 5
WINDOW_SECONDS = 600
_REMEMBER = 5000


class LoginGuard:
    def __init__(self, now: Callable[[], float] = time.monotonic):
        self._now = now
        self._failures: Dict[Who, List[float]] = {}
        self._lock = threading.Lock()

    def seconds_to_wait(self, who: Who) -> int:
        with self._lock:
            recent = self._recent(who)
            return int(recent[-1] + WINDOW_SECONDS - self._now()) + 1 if len(recent) >= MAX_FAILURES else 0

    def failed(self, who: Who) -> None:
        with self._lock:
            if len(self._failures) >= _REMEMBER:
                self._failures = {w: times for w in list(self._failures) if (times := self._recent(w))}
            self._failures[who] = [*self._recent(who), self._now()]

    def succeeded(self, who: Who) -> None:
        with self._lock:
            self._failures.pop(who, None)

    def _recent(self, who: Who) -> List[float]:
        return [t for t in self._failures.get(who, []) if self._now() - t < WINDOW_SECONDS]
