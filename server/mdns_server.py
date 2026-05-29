"""
mDNS advertisement for the VirtualMic service.

Publishes ``_virtualmic._udp.local`` via python-zeroconf so Android clients
can discover the server without manual IP/port configuration.

Service TXT records:
    version=0.1.0, hostname=<local>, port=<port>, codecs=opus

Design: registration on the calling thread (T08).  Zeroconf runs its own
listener thread internally.
"""

import logging
import socket
from typing import Optional

from zeroconf import ServiceInfo, Zeroconf

logger = logging.getLogger(__name__)


class MDNSServer:
    """
    Manages mDNS service registration for the VirtualMic UDP audio service.

    Publishes a Zeroconf service with TXT records so that Android clients
    using NsdManager can discover the server automatically on the LAN.

    Example TXT records:
        version=0.1.0
        hostname=my-pc
        port=9876
        codecs=opus
    """

    SERVICE_TYPE: str = "_virtualmic._udp.local."
    DEFAULT_PORT: int = 9876

    def __init__(self, port: int = DEFAULT_PORT) -> None:
        self._port: int = port
        self._hostname: str = socket.gethostname()
        self._running: bool = False
        self._zc: Optional[Zeroconf] = None
        self._service_info: Optional[ServiceInfo] = None

    def start(self) -> None:
        """
        Register the mDNS service and begin advertising on the LAN.

        Creates a Zeroconf instance, resolves the local IP address, builds
        a ServiceInfo with TXT records, and registers the
        ``_virtualmic._udp.local`` service.
        """
        self._zc = Zeroconf()

        # Resolve a routable local IP address by connecting a UDP socket
        # to a public address (no actual data is sent).
        local_ip = self._resolve_local_ip()

        # Build the service info with TXT properties.
        server_name = f"VirtualMic@{self._hostname}.{self.SERVICE_TYPE}"
        self._service_info = ServiceInfo(
            type_=self.SERVICE_TYPE,
            name=server_name,
            addresses=[socket.inet_aton(local_ip)],
            port=self._port,
            properties={
                b"version": b"0.1.0",
                b"hostname": self._hostname.encode("utf-8"),
                b"port": str(self._port).encode("utf-8"),
                b"codecs": b"opus",
            },
        )

        self._zc.register_service(self._service_info, allow_name_change=True)
        self._running = True
        logger.info(
            "mDNS service registered: %s on %s:%d",
            self.SERVICE_TYPE,
            local_ip,
            self._port,
        )

    def stop(self) -> None:
        """
        Unregister the mDNS service and clean up the Zeroconf instance.

        After this call, the ``_virtualmic._udp.local`` service is no
        longer discoverable on the network.
        """
        if self._zc is not None and self._service_info is not None:
            self._zc.unregister_service(self._service_info)
            logger.info("mDNS service unregistered: %s", self.SERVICE_TYPE)

        if self._zc is not None:
            self._zc.close()
            self._zc = None

        self._service_info = None
        self._running = False

    @property
    def running(self) -> bool:
        """Return whether the mDNS server is currently publishing."""
        return self._running

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_local_ip() -> str:
        """
        Determine the local routable IP address.

        Connects a UDP socket to a well-known public address (Google DNS)
        to let the kernel choose the outgoing interface, then reads the
        local address assigned by the OS.  No data is actually sent.
        """
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("8.8.8.8", 80))
                return s.getsockname()[0]
        except OSError:
            logger.warning(
                "Could not resolve routable IP; falling back to 127.0.0.1"
            )
            return "127.0.0.1"
