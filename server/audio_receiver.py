"""
UDP audio packet receiver.

Binds a UDP socket on the configured port, receives incoming audio and
heartbeat packets, parses the protocol header, and enqueues valid audio
payloads for decoding.

Design: dedicated I/O thread, pushes to a thread-safe queue (T05).

Single-client enforcement: once an audio packet is accepted from a source
address, audio from any other address is discarded.  Heartbeat packets are
forwarded unconditionally to the heartbeat tracker.
"""

import logging
import queue
import socket
import threading
from typing import Optional

# Support both package-relative and direct imports
try:
    from . import packet_parser
except ImportError:
    import packet_parser  # type: ignore[no-redef]

logger = logging.getLogger(__name__)


class AudioReceiver:
    """
    Listens for incoming UDP audio and heartbeat packets.

    Packet format (5-byte header):
        Byte 0:    type (0x00=audio, 0x01=heartbeat)
        Bytes 1-2: sequence number (uint16, big-endian)
        Bytes 3-4: payload length  (uint16, big-endian)
        Bytes 5+:  payload (Opus-encoded audio, or empty for heartbeat)

    Usage::

        receiver = AudioReceiver()
        receiver.start(port=9876, audio_queue=queue.Queue(), heartbeat_mod=tracker)
        # … packets arrive and are pushed to audio_queue …
        receiver.stop()
    """

    DEFAULT_PORT: int = 9876
    BUFFER_SIZE: int = 1500  # Ethernet MTU-safe

    def __init__(self) -> None:
        self._port: int = 0
        self._socket: Optional[socket.socket] = None
        self._running: bool = False
        self._thread: Optional[threading.Thread] = None
        self._audio_queue: Optional[queue.Queue] = None
        self._heartbeat_mod = None

        # Single-client tracking
        self._current_client_addr: Optional[str] = None
        self._last_seq: Optional[int] = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(
        self,
        port: int,
        audio_queue: queue.Queue,
        heartbeat_mod,
    ) -> None:
        """
        Bind the UDP socket and begin the receive loop in a background thread.

        Args:
            port:          UDP port to listen on (0.0.0.0:{port}).
            audio_queue:   Thread-safe queue where ``(seq_num, payload)``
                           tuples are pushed for decode.
            heartbeat_mod: HeartbeatTracker instance — its ``heartbeat()``
                           method is called for every heartbeat packet.
        """
        if self._running:
            return

        self._port = port
        self._audio_queue = audio_queue
        self._heartbeat_mod = heartbeat_mod
        self._current_client_addr = None
        self._last_seq = None

        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._socket.settimeout(1.0)  # clean stoppability
        self._socket.bind(("0.0.0.0", port))

        self._running = True
        self._thread = threading.Thread(
            target=self._recv_loop,
            name="AudioReceiver",
            daemon=True,
        )
        self._thread.start()
        logger.info("Audio receiver started on 0.0.0.0:%d", port)

    def stop(self) -> None:
        """
        Close the UDP socket and join the receiver thread.

        After this call no further packets are received.  Any packets still
        in the audio queue remain available for processing by the caller.
        """
        self._running = False

        # Close the socket to unblock recvfrom() with an OSError.
        sock = self._socket
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
            self._socket = None

        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=3.0)

        logger.info("Audio receiver stopped")

    def reset_client(self) -> None:
        """
        Reset client tracking so a new client can connect.

        Called by the daemon when the heartbeat tracker detects a timeout
        and there is no longer an active client.
        """
        if self._current_client_addr is not None:
            logger.info(
                "Client %s disconnected — resetting receiver",
                self._current_client_addr,
            )
        self._current_client_addr = None
        self._last_seq = None

    # ------------------------------------------------------------------
    # Receive loop
    # ------------------------------------------------------------------

    def _recv_loop(self) -> None:
        """Background thread: receive, parse, and dispatch UDP packets."""
        sock = self._socket
        heartbeat_mod = self._heartbeat_mod
        audio_q = self._audio_queue
        assert sock is not None
        assert heartbeat_mod is not None
        assert audio_q is not None

        while self._running:
            try:
                data, addr = sock.recvfrom(self.BUFFER_SIZE)
            except socket.timeout:
                # Expected — set via sock.settimeout(1.0) for clean stop
                continue
            except OSError as exc:
                if self._running:
                    logger.warning("Receive error: %s", exc)
                continue

            # Parse the 5-byte protocol header
            try:
                header = packet_parser.parse_header(data)
            except ValueError as exc:
                logger.debug("Malformed packet from %s:%d: %s", addr[0], addr[1], exc)
                continue

            client_ip = addr[0]  # extract IP string for tracking
            pkt_type = header["type"]
            seq_num = header["seq"]
            payload_len = header["payload_len"]

            # --- Dispatch by packet type ---

            if pkt_type == packet_parser.TYPE_AUDIO:
                self._handle_audio(data, addr, seq_num, payload_len)

            elif pkt_type == packet_parser.TYPE_HEARTBEAT:
                heartbeat_mod.heartbeat(client_ip)
                # Respond with ACK so IP sweep fallback on Android can detect us
                try:
                    ack = packet_parser.create_packet(
                        packet_parser.TYPE_ACK, seq_num, b""
                    )
                    self._socket.sendto(ack, addr)
                except OSError:
                    pass  # best-effort

            else:
                logger.debug(
                    "Unknown packet type 0x%02x from %s:%d — discarded",
                    pkt_type,
                    addr[0],
                    addr[1],
                )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _handle_audio(
        self,
        data: bytes,
        addr: tuple,
        seq_num: int,
        payload_len: int,
    ) -> None:
        """
        Validate and enqueue an audio packet.

        Enforces single-client and detects sequence gaps.
        """
        client_ip = addr[0]

        # --- Single-client enforcement ---
        if self._current_client_addr is None:
            self._current_client_addr = client_ip
            logger.info("Client connected: %s:%d", client_ip, addr[1])
        elif self._current_client_addr != client_ip:
            logger.warning(
                "Rejected audio packet from %s:%d — "
                "already connected to %s",
                client_ip,
                addr[1],
                self._current_client_addr,
            )
            return

        # --- Sequence gap detection ---
        if self._last_seq is not None:
            expected = (self._last_seq + 1) % 65536
            if seq_num != expected:
                gap = (seq_num - expected) % 65536
                logger.warning(
                    "Sequence gap: expected %d, got %d (gap of %d packet%s)",
                    expected,
                    seq_num,
                    gap,
                    "" if gap == 1 else "s",
                )
        self._last_seq = seq_num

        # --- Extract payload ---
        try:
            payload = packet_parser.get_payload(data, payload_len)
        except ValueError as exc:
            logger.debug(
                "Payload extraction failed for seq %d from %s:%d: %s",
                seq_num,
                client_ip,
                addr[1],
                exc,
            )
            return

        # --- Enqueue for the decode + PipeWire pipeline ---
        audio_q = self._audio_queue
        assert audio_q is not None
        try:
            audio_q.put_nowait((seq_num, payload))
        except queue.Full:
            logger.warning(
                "Audio queue full — dropping packet seq %d from %s:%d",
                seq_num,
                client_ip,
                addr[1],
            )

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def running(self) -> bool:
        """Return whether the receiver is currently listening."""
        return self._running

    @property
    def current_client(self) -> Optional[str]:
        """
        IP address of the currently connected client, or ``None``.

        The daemon uses this to display connected-device information and to
        detect when the heartbeat tracker has timed out the current client.
        """
        return self._current_client_addr
