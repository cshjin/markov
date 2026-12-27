"""In-process change notification for long-poll wait endpoints.

Markov ships as a modular monolith: one API process owns the SQLite file. A
condition variable is enough to wake waiting HTTP requests as soon as a
transaction with events commits, without turning the database into a notification
bus or holding SQLite read transactions open. Multi-instance PostgreSQL deployments
do not share this signal, so wait endpoints also re-check the database on a slow
fallback interval; correctness never depends on the notification arriving.
"""

from __future__ import annotations

import threading


class EventBroker:
    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._generation = 0

    def generation(self) -> int:
        """Take this before reading the database; pass it to `wait`."""
        with self._condition:
            return self._generation

    def notify(self) -> None:
        with self._condition:
            self._generation += 1
            self._condition.notify_all()

    def wake(self) -> None:
        """Wake waiting threads (for shutdown) without announcing a new commit."""
        with self._condition:
            self._condition.notify_all()

    def wait(self, timeout: float, since: int | None = None) -> None:
        """Sleep until a commit is announced. With `since`, a commit announced after
        that generation, while the caller was reading, returns at once instead of
        being missed."""
        with self._condition:
            if since is not None and self._generation != since:
                return
            self._condition.wait(timeout)


broker = EventBroker()
