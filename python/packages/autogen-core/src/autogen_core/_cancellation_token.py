import asyncio
import threading
from asyncio import Future
from typing import Any, Callable, List


class CancellationToken:
    """A token used to cancel pending async calls"""

    def __init__(self) -> None:
        self._cancelled: bool = False
        self._lock: threading.Lock = threading.Lock()
        self._callbacks: List[Callable[[], None]] = []

    def cancel(self) -> None:
        """Cancel pending async calls linked to this cancellation token."""
        with self._lock:
            if not self._cancelled:
                self._cancelled = True
                for callback in self._callbacks:
                    callback()

    def is_cancelled(self) -> bool:
        """Check if the CancellationToken has been used"""
        with self._lock:
            return self._cancelled

    def add_callback(self, callback: Callable[[], None]) -> None:
        """Attach a callback that will be called when cancel is invoked"""
        with self._lock:
            if self._cancelled:
                callback()
            else:
                self._callbacks.append(callback)

    def link_future(self, future: Future[Any]) -> Future[Any]:
        """Link a pending async call to a token to allow its cancellation.

        The future is cancelled on its owning event loop thread. When cancelled
        from that same thread the call happens directly; when cancelled from
        another thread (for example from a signal handler or a worker thread)
        the cancellation is scheduled via ``loop.call_soon_threadsafe`` so it
        cannot corrupt the future's state.
        """
        loop = asyncio.get_running_loop()
        loop_thread_id = threading.get_ident()

        def _cancel() -> None:
            if threading.get_ident() == loop_thread_id:
                future.cancel()
            else:
                loop.call_soon_threadsafe(future.cancel)

        with self._lock:
            if self._cancelled:
                _cancel()
            else:
                self._callbacks.append(_cancel)
        return future
