"""Socket Mode lifecycle pieces of ``SlackAdapter``: start, watchdog cancel and the drain-time inbound stop."""

import asyncio
import logging
from collections.abc import Awaitable, Callable

logger = logging.getLogger("plugins.platforms.slack.adapter")


class SlackSocketLifecycleMixin:
    _start_socket_mode_handler: Callable[[], None]
    _stop_socket_mode_handler: Callable[[], Awaitable[None]]
    _ensure_socket_watchdog: Callable[[], None]

    async def _start_socket_mode(self) -> None:
        """Start the handler and its watchdog. ``_running`` turns True only once the handler is alive
        (the watchdog needs the live task) and stays False on failure, so ``connect()`` releases the lock."""
        try:
            self._start_socket_mode_handler()
            self._running = True
            self._ensure_socket_watchdog()
        except Exception:
            self._running = False
            try:
                await self._stop_socket_mode_handler()
            except Exception:  # pragma: no cover - defensive logging
                logger.debug("[Slack] Cleanup after failed start raised", exc_info=True)
            raise

    async def _cancel_socket_watchdog(self, failure_msg: str) -> None:
        """Cancel and await the watchdog task (if any); exceptions are debug-logged."""
        watchdog_task = self._socket_watchdog_task
        self._socket_watchdog_task = None
        if watchdog_task is None or watchdog_task.done():
            return
        watchdog_task.cancel()
        try:
            await watchdog_task
        except asyncio.CancelledError:
            pass
        except Exception:  # pragma: no cover - defensive logging
            logger.debug(failure_msg, exc_info=True)

    async def stop_inbound(self) -> None:
        """Gateway drain: close Socket Mode while the message handler is still installed (#143122).
        Under ``event_delivery: http`` ``_running=False`` alone does it: ``dispatch_http_event`` refuses, so the route answers 503.

        Bolt acks an envelope before the listener runs, so one received after the handler
        withdrawal is dropped and never redelivered. ``_running=False`` first keeps the watchdog and
        the task-done callback from reconnecting; the reconnect lock waits out a restart already past
        its ``_running`` check, so its replacement socket is the one closed here. Web API clients
        (egress) stay open.
        """
        self._running = False
        await self._cancel_socket_watchdog("[Slack] Watchdog task raised during stop_inbound")
        async with self._socket_reconnect_lock:
            await self._stop_socket_mode_handler()
