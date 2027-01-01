"""Cooperative cancellation primitives for managed job execution."""

import threading


class JobCancelledError(Exception):
    """Raised cooperatively by a worker when cancellation is observed."""


class JobCancellationToken:
    """Thread-safe cooperative cancellation token.

    Allows both asynchronous and synchronous workers to poll for cancellation
    without forcibly terminating OS threads.
    """

    def __init__(self) -> None:
        self._event = threading.Event()

    @property
    def is_cancelled(self) -> bool:
        """Return True if cancellation has been requested."""
        return self._event.is_set()

    def cancel(self) -> None:
        """Signal that cancellation has been requested."""
        self._event.set()

    def wait(self, timeout: float | None = None) -> bool:
        """Wait until cancellation is requested or timeout expires."""
        return self._event.wait(timeout=timeout)

    def raise_if_cancelled(self) -> None:
        """Raise JobCancelledError if cancellation has been requested."""
        if self._event.is_set():
            raise JobCancelledError("Job execution cancelled cooperatively.")
