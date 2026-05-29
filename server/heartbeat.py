"""
Client heartbeat tracker.

Tracks the last-seen time for each connected client address and marks
a client as disconnected after a 15-second timeout without heartbeat
packets.  Only a single client is supported (REQ-NFR-02).

Design: dedicated polling thread (T09), polls every 1 second.
"""

import logging
import threading
import time
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)


class HeartbeatTracker:
    """
    Monitors client heartbeat liveness.

    On each heartbeat packet received (type 0x01), the tracker updates
    the last-seen timestamp for the client address.  If no heartbeat is
    received within ``TIMEOUT_SECONDS``, the client is considered
    disconnected and its address is returned from ``_check_timeouts()``.

    Only one client is supported per the REQ-NFR-02 design constraint.
    A second client registration is rejected.

    Thread safety: all operations on ``_clients`` are guarded by
    ``threading.Lock``.
    """

    TIMEOUT_SECONDS: float = 15.0
    POLL_INTERVAL: float = 1.0

    def __init__(self, timeout: float = TIMEOUT_SECONDS) -> None:
        self._timeout: float = timeout
        self._clients: Dict[str, float] = {}  # {address: last_seen_timestamp}
        self._running: bool = False
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        """
        Begin the heartbeat polling loop in a background daemon thread.

        The thread calls ``_check_timeouts()`` every ``POLL_INTERVAL``
        seconds and stops cleanly when ``stop()`` is called or the
        ``_stop_event`` is set.
        """
        if self._running:
            return

        self._running = True
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._poll_loop,
            name="HeartbeatTracker",
            daemon=True,
        )
        self._thread.start()
        logger.info(
            "Heartbeat tracker started — timeout: %.1fs, poll: %.1fs",
            self._timeout,
            self.POLL_INTERVAL,
        )

    def stop(self) -> None:
        """
        Stop the heartbeat polling loop and wait for the thread to exit.

        After this call, the tracker stops detecting timeouts.  Callers
        should drain any remaining timed-out clients before stopping.
        """
        if not self._running:
            return

        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2 * self.POLL_INTERVAL + 1)
        self._running = False
        logger.info("Heartbeat tracker stopped")

    # ------------------------------------------------------------------
    # Client management
    # ------------------------------------------------------------------

    def register(self, client_addr: str) -> None:
        """
        Register a new client.

        Args:
            client_addr: Client address string (e.g. ``"192.168.1.5"``).

        Raises:
            RuntimeError: If a client is already registered (single-client
                          constraint per REQ-NFR-02).
        """
        with self._lock:
            if len(self._clients) > 0:
                existing = next(iter(self._clients))
                raise RuntimeError(
                    f"Client already registered: {existing}. "
                    f"Only one client is supported (REQ-NFR-02). "
                    f"Rejecting registration of {client_addr}."
                )
            self._clients[client_addr] = time.time()
            logger.info("Client registered: %s", client_addr)

    def unregister(self, client_addr: str) -> None:
        """
        Remove a client from tracking.

        Args:
            client_addr: Client address to remove.  No-op if the address
                         is not currently tracked.
        """
        with self._lock:
            if client_addr in self._clients:
                del self._clients[client_addr]
                logger.info("Client unregistered: %s", client_addr)

    def heartbeat(self, client_addr: str) -> None:
        """
        Record a heartbeat from a client.

        Called by the audio receiver when a type=0x01 packet arrives.
        Updates the last-seen timestamp for the given address.

        If the address is not registered, it is automatically registered
        (first heartbeat from a new client).

        Args:
            client_addr: Client address string (e.g. ``"192.168.1.5"``).
        """
        with self._lock:
            self._clients[client_addr] = time.time()

    # ------------------------------------------------------------------
    # Internal polling
    # ------------------------------------------------------------------

    def _poll_loop(self) -> None:
        """
        Background thread entry point.

        Calls ``_check_timeouts()`` every ``POLL_INTERVAL`` seconds until
        the ``_stop_event`` is set or ``stop()`` is called.
        """
        while not self._stop_event.is_set():
            timed_out = self._check_timeouts()
            if timed_out:
                logger.warning(
                    "Heartbeat timeout detected for: %s",
                    ", ".join(timed_out),
                )
            # Sleep in small increments so we can respond to stop quickly.
            self._stop_event.wait(timeout=self.POLL_INTERVAL)

    def _check_timeouts(self) -> List[str]:
        """
        Check all tracked clients for heartbeat timeout.

        Iterates the clients dict and removes any entry where
        ``now - last_seen > self._timeout``.

        Returns:
            List of addresses that have timed out (to be acted on by the
            caller, e.g., draining the PipeWire stream and allowing a new
            client to connect).
        """
        now = time.time()
        timed_out: List[str] = []

        with self._lock:
            for addr, last_seen in list(self._clients.items()):
                if now - last_seen > self._timeout:
                    timed_out.append(addr)
                    del self._clients[addr]

        return timed_out

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def client_count(self) -> int:
        """Return the number of currently connected clients."""
        with self._lock:
            return len(self._clients)

    @property
    def running(self) -> bool:
        """Return whether the heartbeat poller thread is active."""
        return self._running
