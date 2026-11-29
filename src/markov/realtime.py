"""In-process change notification for long-poll wait endpoints.

Markov ships as a modular monolith: one API process owns the SQLite file. A
condition variable is enough to wake waiting HTTP requests the moment an event
is emitted, without turning the database into a notification bus or holding
SQLite read transactions open. Multi-instance PostgreSQL deployments do not
share this signal, so wait endpoints also re-check the database on a slow
fallback interval; correctness never depends on the notification arriving.
"""

from __future__ import annotations

import threading


class EventBroker:
    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._generation = 0

    def notify(self) -> None:
        with self._condition:
            self._generation += 1
            self._condition.notify_all()

    def wait(self, timeout: float) -> None:
        with self._condition:
            self._condition.wait(timeout)


broker = EventBroker()
