from __future__ import annotations

from collections.abc import Callable
from threading import Event, Thread


class LeaseHeartbeat:
    """Renew an expiring external-work lease while synchronous work is running."""

    def __init__(self, renew: Callable[[], bool], interval_seconds: float) -> None:
        self._renew = renew
        self._interval_seconds = max(0.05, float(interval_seconds))
        self._stop = Event()
        self._lost = Event()
        self._thread: Thread | None = None
        self.last_error: Exception | None = None

    @property
    def lost(self) -> bool:
        return self._lost.is_set()

    def __enter__(self) -> LeaseHeartbeat:
        self._thread = Thread(
            target=self._run,
            name="call-baxter-lease-heartbeat",
            daemon=True,
        )
        self._thread.start()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(1.0, self._interval_seconds * 2.0))

    def _run(self) -> None:
        while not self._stop.wait(self._interval_seconds):
            try:
                if not self._renew():
                    self._lost.set()
                    return
                self.last_error = None
            except Exception as exc:  # a later tick or final ownership check may recover
                self.last_error = exc
