"""
VirtualMic Server — CLI entry point and daemon orchestrator.

Usage:
    python -m server.main start      # Start the daemon
    python -m server.main stop       # Stop the daemon
    python -m server.main status     # Show daemon status

Also supports direct execution:
    python virtualmic/server/main.py start --foreground
"""

import argparse
import json
import logging
import os
import queue
import signal
import socket
import sys
import time
from pathlib import Path
from typing import Optional

# Support both ``python -m server.main`` (package) and direct script execution.
try:
    from .audio_receiver import AudioReceiver
    from .heartbeat import HeartbeatTracker
    from .http_server import HttpServer
    from .mdns_server import MDNSServer
    from .opus_decoder import OpusDecoder
    from .pipewire_sink import PipeWireSink
    from .connect_page import open_connect_page
except ImportError:
    from audio_receiver import AudioReceiver  # type: ignore[no-redef]
    from heartbeat import HeartbeatTracker  # type: ignore[no-redef]
    from http_server import HttpServer  # type: ignore[no-redef]
    from mdns_server import MDNSServer  # type: ignore[no-redef]
    from opus_decoder import OpusDecoder  # type: ignore[no-redef]
    from pipewire_sink import PipeWireSink  # type: ignore[no-redef]
    from connect_page import open_connect_page  # type: ignore[no-redef]

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_PORT: int = 9876
DEFAULT_HTTP_PORT: int = 8080
PID_FILE: str = "/tmp/virtualmicd.pid"
LOG_FILE: str = "/tmp/virtualmicd.log"
STATUS_FILE: str = "/tmp/virtualmicd.status"
AUDIO_QUEUE_SIZE: int = 256

# First-run detection
FIRST_RUN_DIR: Path = Path.home() / ".virtualmic"
FIRST_RUN_MARKER: Path = FIRST_RUN_DIR / "first_run_done"


def is_first_run() -> bool:
    """Return ``True`` if this is the first time the server has been started."""
    return not FIRST_RUN_MARKER.exists()


def mark_first_run_done() -> None:
    """Create the marker file so we do not show the connect page again."""
    FIRST_RUN_DIR.mkdir(parents=True, exist_ok=True)
    FIRST_RUN_MARKER.touch()


def _get_lan_ip() -> str:
    """Determine the primary LAN IP address."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.1)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


# ---------------------------------------------------------------------------
# PID / process helpers
# ---------------------------------------------------------------------------

def write_pid_file(pid: int) -> None:
    """Write the daemon PID to ``/tmp/virtualmicd.pid``."""
    with open(PID_FILE, "w") as f:
        f.write(str(pid))


def read_pid_file() -> Optional[int]:
    """Read the PID from the PID file, or ``None`` if not found / unreadable."""
    try:
        with open(PID_FILE, "r") as f:
            return int(f.read().strip())
    except (FileNotFoundError, ValueError):
        return None


def remove_pid_file() -> None:
    """Remove the PID file if it exists."""
    try:
        os.remove(PID_FILE)
    except FileNotFoundError:
        pass


def is_process_alive(pid: int) -> bool:
    """Return ``True`` if a process with *pid* exists, ``False`` otherwise."""
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def get_process_uptime(pid: int) -> Optional[float]:
    """
    Return the uptime of *pid* in seconds, or ``None`` if unavailable.

    Reads ``/proc/{pid}/stat`` to extract the process start time and
    compares it against ``/proc/uptime``.
    """
    try:
        with open(f"/proc/{pid}/stat", "r") as f:
            stat_fields = f.read().split()
        # Field 21 (0-indexed) = starttime in clock ticks since boot
        starttime_ticks = int(stat_fields[21])

        with open("/proc/uptime", "r") as f:
            system_uptime = float(f.read().split()[0])

        clk_tck = os.sysconf(os.sysconf_names["SC_CLK_TCK"])
        process_start = starttime_ticks / clk_tck
        return max(0.0, system_uptime - process_start)
    except (FileNotFoundError, IndexError, ValueError, KeyError):
        return None


# ---------------------------------------------------------------------------
# Status file helpers
# ---------------------------------------------------------------------------

def write_status(port: int, device: Optional[str], started_at: float) -> None:
    """Persist server status to ``/tmp/virtualmicd.status`` (JSON)."""
    status = {
        "port": port,
        "device": device,
        "started_at": started_at,
    }
    try:
        with open(STATUS_FILE, "w") as f:
            json.dump(status, f)
    except OSError:
        pass  # best-effort; failing to write status is non-fatal


def read_status() -> Optional[dict]:
    """Read server status from ``/tmp/virtualmicd.status``, or ``None``."""
    try:
        with open(STATUS_FILE, "r") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


# ---------------------------------------------------------------------------
# Daemon orchestrator
# ---------------------------------------------------------------------------

class VirtualMicDaemon:
    """
    Orchestrates all server components in the correct lifecycle order.

    Component start order (matches design):
        1. PipeWire sink
        2. mDNS advertisement
        3. Heartbeat tracker
        4. UDP audio receiver

    Shutdown order is the reverse.
    """

    def __init__(self, port: int = DEFAULT_PORT, http_port: int = DEFAULT_HTTP_PORT) -> None:
        self.port: int = port
        self.http_port: int = http_port
        self.lan_ip: str = _get_lan_ip()

        # Shared queue — producer (audio_receiver), consumer (main loop)
        self.audio_queue: queue.Queue = queue.Queue(maxsize=AUDIO_QUEUE_SIZE)

        self.pipewire_sink: PipeWireSink = PipeWireSink()
        self.mdns_server: MDNSServer = MDNSServer(port=port)
        self.http_server: HttpServer = HttpServer(lan_ip=self.lan_ip, port=http_port)
        self.heartbeat_tracker: HeartbeatTracker = HeartbeatTracker()
        self.audio_receiver: AudioReceiver = AudioReceiver()
        self.opus_decoder: OpusDecoder = OpusDecoder()

        self._running: bool = False
        self._started_at: float = 0.0

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start_modules(self) -> None:
        """Initialise and start every server module."""
        self._started_at = time.time()
        self._running = True

        # 1. PipeWire sink (creates "VirtualMic" node)
        self.pipewire_sink.start()
        logger.info("PipeWire sink started")

        # 2. mDNS advertisement
        self.mdns_server.start()
        logger.info("mDNS advertisement started")

        # 2.5 HTTP server (serves connect page + APK on LAN)
        self.http_server.start()
        logger.info("HTTP server started on %s", self.http_server.url)

        # 3. Heartbeat tracker (background polling thread)
        self.heartbeat_tracker.start()
        logger.info("Heartbeat tracker started")

        # 4. UDP audio receiver (background recv thread)
        self.audio_receiver.start(
            port=self.port,
            audio_queue=self.audio_queue,
            heartbeat_mod=self.heartbeat_tracker,
        )
        logger.info("Audio receiver started on port %d", self.port)

        write_status(self.port, None, self._started_at)

    def stop_modules(self) -> None:
        """Stop all modules in reverse start order."""
        self._running = False

        # 1. UDP receiver
        self.audio_receiver.stop()
        logger.info("Audio receiver stopped")

        # 2. Heartbeat tracker
        self.heartbeat_tracker.stop()
        logger.info("Heartbeat tracker stopped")

        # 3. mDNS
        self.mdns_server.stop()
        logger.info("mDNS server stopped")

        # 3.5 HTTP server
        self.http_server.stop()

        # 4. PipeWire sink
        self.pipewire_sink.stop()
        logger.info("PipeWire sink stopped")

        # Clean up filesystem artifacts
        remove_pid_file()
        try:
            os.remove(STATUS_FILE)
        except FileNotFoundError:
            pass

    def run_main_loop(self) -> None:
        """
        Consume audio packets from the shared queue, decode, and write PCM.

        This is the daemon's main thread.  On heartbeat timeout the receiver
        is reset so a new client can connect.
        """
        last_client: Optional[str] = None

        while self._running:
            # --- Drain the audio queue ---
            try:
                seq_num, payload = self.audio_queue.get(timeout=0.5)
            except queue.Empty:
                # No audio — check for heartbeat-disconnected clients
                self._check_heartbeat_timeout()
                self._update_status_if_changed(last_client)
                continue

            # --- Opus decode → PCM → PipeWire ---
            pcm = self.opus_decoder.decode(payload)
            if pcm:
                self.pipewire_sink.write(pcm)

            # --- Status file maintenance ---
            new_client = self.audio_receiver.current_client
            if new_client != last_client:
                self._update_status_if_changed(last_client)
                last_client = new_client

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _check_heartbeat_timeout(self) -> None:
        """
        If the heartbeat tracker has no clients but the audio receiver still
        thinks one is connected, reset the receiver.
        """
        if (
            self.heartbeat_tracker.client_count == 0
            and self.audio_receiver.current_client is not None
        ):
            logger.info("Client disconnected (heartbeat timeout)")
            self.audio_receiver.reset_client()
            write_status(self.port, None, self._started_at)

    def _update_status_if_changed(self, last_client: Optional[str]) -> None:
        """Persist status JSON when the connected device changes."""
        current = self.audio_receiver.current_client
        if current == last_client:
            return  # unchanged — skip write

        if current is None:
            write_status(self.port, None, self._started_at)
            return

        # Try to resolve hostname for a friendlier display
        device_name: Optional[str] = None
        try:
            device_name = socket.gethostbyaddr(current)[0]
        except (socket.herror, socket.gaierror):
            device_name = current  # fall back to IP

        write_status(self.port, device_name, self._started_at)

    @property
    def running(self) -> bool:
        """Return whether the daemon main loop is active."""
        return self._running


# ---------------------------------------------------------------------------
# Signal handling
# ---------------------------------------------------------------------------

_daemon_instance: Optional[VirtualMicDaemon] = None


def _signal_handler(signum: int, _frame) -> None:
    """Set the ``_running`` flag to ``False`` so the main loop exits cleanly."""
    global _daemon_instance
    sig_name = signal.Signals(signum).name
    logger.info("Received signal %s — initiating graceful shutdown", sig_name)
    if _daemon_instance is not None:
        _daemon_instance._running = False


# ---------------------------------------------------------------------------
# Daemonization
# ---------------------------------------------------------------------------

def daemonize(port: int) -> None:
    """
    Fork the process into a background daemon.

    Performs the UNIX double-fork dance:
      1. First fork — parent exits (shell regains prompt).
      2. Child calls ``setsid()`` to become session leader.
      3. Second fork — new child exits (prevents re-acquiring a terminal).
      4. Grandchild: redirects stdio, writes PID file, calls ``run_daemon()``.
    """
    # First fork
    pid = os.fork()
    if pid > 0:
        # Original parent returns to shell
        sys.exit(0)

    # Child: become session leader, detach from controlling terminal
    os.setsid()

    # Second fork
    pid = os.fork()
    if pid > 0:
        sys.exit(0)

    # Grandchild: the actual daemon process
    # Redirect stdout/stderr to log file; stdin to /dev/null
    sys.stdout.flush()
    sys.stderr.flush()
    log_fd = os.open(LOG_FILE, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    os.dup2(log_fd, sys.stdout.fileno())
    os.dup2(log_fd, sys.stderr.fileno())
    os.close(log_fd)
    os.close(sys.stdin.fileno())
    os.open(os.devnull, os.O_RDONLY)

    # Record our PID so the ``stop`` command can find us
    write_pid_file(os.getpid())

    run_daemon(port)


def run_daemon(port: int) -> None:
    """
    Start the full daemon lifecycle with signal handlers.

    This function is called both by the foreground path and by the daemonized
    grandchild.  It blocks until a signal is received or a fatal error occurs.
    """
    global _daemon_instance

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Ensure PID file exists even in foreground mode (so ``stop`` works).
    write_pid_file(os.getpid())

    _daemon_instance = VirtualMicDaemon(port=port)

    signal.signal(signal.SIGTERM, _signal_handler)
    signal.signal(signal.SIGINT, _signal_handler)

    logger.info(
        "VirtualMic daemon starting on port %d (PID: %d)",
        port,
        os.getpid(),
    )

    try:
        _daemon_instance.start_modules()
        logger.info("All modules started — entering main loop")
        _daemon_instance.run_main_loop()
    except Exception:
        logger.exception("Fatal error in daemon")
    finally:
        logger.info("Shutting down…")
        _daemon_instance.stop_modules()
        logger.info("VirtualMic daemon stopped")


# ---------------------------------------------------------------------------
# CLI subcommands
# ---------------------------------------------------------------------------

def cmd_start(args: argparse.Namespace) -> None:
    """Start the VirtualMic server daemon (or run in foreground)."""
    port: int = getattr(args, "port", DEFAULT_PORT)
    show_connect: bool = getattr(args, "connect", False)
    pid = read_pid_file()
    already_running: bool = pid is not None and is_process_alive(pid)

    # First-run detection: auto-show connect page on initial start.
    _first_run = is_first_run()
    if _first_run and not show_connect:
        show_connect = True
        mark_first_run_done()

    # Show connect page if requested (before the "already running" check
    # so that ``virtualmic start -c`` always works, even if the daemon
    # is already active).
    if show_connect:
        print("[virtualmic] Opening connect page with QR code and instructions…")
        try:
            lan_ip = _get_lan_ip()
            open_connect_page(lan_ip=lan_ip, http_port=DEFAULT_HTTP_PORT)
        except Exception:
            logger.exception("Failed to open connect page — continuing anyway")
        if _first_run:
            mark_first_run_done()

        # If server is already running and user just wanted the QR,
        # exit cleanly without trying to start a second instance.
        if already_running:
            print(f"[virtualmic] Server is already running (PID: {pid})")
            sys.exit(0)

    # Don't start a second instance unless --connect was combined with
    # a start request on a stopped daemon.
    if already_running:
        print(f"[virtualmic] Server is already running (PID: {pid})")
        sys.exit(1)

    if args.foreground:
        print(f"[virtualmic] Starting server in foreground on port {port}…")
        run_daemon(port)
    else:
        print(f"[virtualmic] Starting server daemon on port {port}…")
        daemonize(port)
        # If we reach here we are the pre-fork parent — daemonize() already
        # called sys.exit(0) so this line is unreachable in that case.
        # The child (daemon) runs run_daemon() independently.


def cmd_stop(args: argparse.Namespace) -> None:  # pylint: disable=unused-argument
    """Stop the VirtualMic server daemon."""
    pid = read_pid_file()

    if pid is None:
        print("[virtualmic] Server is not running (no PID file)")
        sys.exit(0)

    if not is_process_alive(pid):
        print(f"[virtualmic] Server is not running (stale PID file for {pid})")
        remove_pid_file()
        sys.exit(0)

    print(f"[virtualmic] Stopping server (PID: {pid})…")

    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        print(f"[virtualmic] Process {pid} already exited")
        remove_pid_file()
        sys.exit(0)

    # Wait up to 5 seconds for graceful exit
    for _ in range(50):
        time.sleep(0.1)
        if not is_process_alive(pid):
            break

    if is_process_alive(pid):
        print("[virtualmic] Server did not stop gracefully — sending SIGKILL")
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    remove_pid_file()
    try:
        os.remove(STATUS_FILE)
    except FileNotFoundError:
        pass
    print("[virtualmic] Server stopped")


def cmd_status(args: argparse.Namespace) -> None:  # pylint: disable=unused-argument
    """Show the current status of the VirtualMic server daemon."""
    pid = read_pid_file()

    if pid is None or not is_process_alive(pid):
        print("Server: stopped")
        if pid is not None:
            remove_pid_file()  # clean up stale PID file
        return

    status_data = read_status()

    print("Server: running")
    port = status_data.get("port", DEFAULT_PORT) if status_data else DEFAULT_PORT
    print(f"Port: {port}")

    device = "none"
    if status_data and status_data.get("device"):
        device = status_data["device"]
    print(f"Device: {device}")

    uptime_seconds = get_process_uptime(pid)
    if uptime_seconds is not None:
        hours, rem = divmod(int(uptime_seconds), 3600)
        minutes, seconds = divmod(rem, 60)
        print(f"Uptime: {hours}h {minutes}m {seconds}s")
    else:
        print("Uptime: unknown")


# ---------------------------------------------------------------------------
# CLI setup
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    """Construct the argument parser with subcommands."""
    parser = argparse.ArgumentParser(
        prog="virtualmic",
        description="VirtualMic Server — Android-to-Linux virtual microphone",
    )
    subparsers = parser.add_subparsers(
        dest="command",
        required=True,
        help="Available subcommands",
    )

    # start
    parser_start = subparsers.add_parser(
        "start",
        help="Start the VirtualMic server daemon",
    )
    parser_start.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"UDP listen port (default: {DEFAULT_PORT})",
    )
    parser_start.add_argument(
        "--foreground",
        action="store_true",
        help="Run in foreground instead of daemonizing (for debugging)",
    )
    parser_start.add_argument(
        "-c",
        "--connect",
        action="store_true",
        help="Open browser with QR code and Android install instructions "
             "(shown automatically on first run)",
    )
    parser_start.set_defaults(func=cmd_start)

    # stop
    parser_stop = subparsers.add_parser(
        "stop",
        help="Stop the VirtualMic server daemon",
    )
    parser_stop.set_defaults(func=cmd_stop)

    # status
    parser_status = subparsers.add_parser(
        "status",
        help="Show server daemon status",
    )
    parser_status.set_defaults(func=cmd_status)

    return parser


def main() -> None:
    """Parse args and dispatch to the selected subcommand."""
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
