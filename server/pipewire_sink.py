"""
PipeWire virtual audio source via null-sink + pacat + remap.

Creates a virtual microphone input named "VirtualMic" using PulseAudio's
``module-null-sink``.  Raw PCM is piped to ``pacat`` which plays into the
null sink; the sink's monitor becomes the microphone via ``module-remap-source``.

Flow:  PCM bytes → pacat → VirtualMic_sink → VirtualMic.monitor → remap → "VirtualMic"
"""

import logging
import subprocess
import threading
from typing import Optional

logger = logging.getLogger(__name__)

_SOURCE_NAME: str = "VirtualMic"
_SINK_NAME: str = "VirtualMic_internal"
_SAMPLE_RATE: int = 48000
_CHANNELS: int = 1
_FORMAT: str = "s16le"


class PipeWireSink:
    """Manages a PipeWire virtual microphone via null-sink + pacat."""

    def __init__(self, source_name: str = _SOURCE_NAME) -> None:
        self._source_name = source_name
        self._sink_name = _SINK_NAME
        self._pacat: Optional[subprocess.Popen[bytes]] = None
        self._null_sink_id: Optional[int] = None
        self._remap_id: Optional[int] = None
        self._running: bool = False
        self._lock = threading.Lock()

    def start(self) -> None:
        """Create the virtual microphone."""
        # 1. Load null-sink (internal, not visible to user)
        result = subprocess.run(
            [
                "pactl", "load-module", "module-null-sink",
                f"sink_name={self._sink_name}",
                "sink_properties=device.description=VirtualMic Internal",
                f"format={_FORMAT}", f"rate={_SAMPLE_RATE}", f"channels={_CHANNELS}",
            ],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode != 0:
            raise RuntimeError(f"null-sink failed: {result.stderr.strip()}")
        self._null_sink_id = int(result.stdout.strip())
        logger.info("Null-sink '%s' loaded (module #%d)", self._sink_name, self._null_sink_id)

        # 2. Remap monitor to clean source name
        result = subprocess.run(
            [
                "pactl", "load-module", "module-remap-source",
                f"master={self._sink_name}.monitor",
                f"source_name={self._source_name}",
                "source_properties=device.description=Android Phone Microphone",
                f"format={_FORMAT}", f"rate={_SAMPLE_RATE}", f"channels={_CHANNELS}",
            ],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode != 0:
            self.stop()
            raise RuntimeError(f"remap-source failed: {result.stderr.strip()}")
        self._remap_id = int(result.stdout.strip())
        logger.info("Remap-source '%s' loaded (module #%d)", self._source_name, self._remap_id)

        # 3. Launch pacat to feed PCM into the null-sink
        self._pacat = subprocess.Popen(
            ["pacat", "--raw", f"--format={_FORMAT}",
             f"--rate={_SAMPLE_RATE}", f"--channels={_CHANNELS}",
             f"--device={self._sink_name}"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self._running = True
        logger.info("PipeWire sink started — source: '%s'", self._source_name)

    def stop(self) -> None:
        """Remove the virtual microphone."""
        with self._lock:
            self._running = False
            pacat = self._pacat
            self._pacat = None
            ids = (self._remap_id, self._null_sink_id)
            self._remap_id = None
            self._null_sink_id = None

        # Kill pacat
        if pacat:
            try:
                pacat.stdin.close()
                pacat.terminate()
                pacat.wait(timeout=3)
            except Exception:
                try:
                    pacat.kill()
                except Exception:
                    pass

        # Unload modules in reverse order
        for mid in ids:
            if mid is not None:
                try:
                    subprocess.run(["pactl", "unload-module", str(mid)], capture_output=True, timeout=5)
                except Exception:
                    pass

        logger.info("PipeWire sink stopped")

    def write(self, pcm_bytes: bytes) -> None:
        """Write raw PCM to the virtual microphone."""
        with self._lock:
            if not self._running or self._pacat is None:
                return
            try:
                stdin = self._pacat.stdin
                if stdin:
                    stdin.write(pcm_bytes)
                    stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                logger.error("pacat write failed: %s", exc)
                self._running = False
                self._pacat = None

    @property
    def running(self) -> bool:
        return self._running and self._pacat is not None and self._pacat.poll() is None
