"""
Opus audio decoder.

Decodes incoming Opus-encoded packets to raw PCM (16-bit signed integer,
little-endian) via opuslib (ctypes wrapper around system libopus).

Decode parameters (from design):
    - Sample rate: 48000 Hz
    - Channels: 1 (mono)
    - Frame size: 20 ms = 960 samples

Design: runs in the decode+PipeWire-write thread (T06).
"""

import logging
import struct
from typing import Optional

import opuslib

logger = logging.getLogger(__name__)

# Expected PCM output size per frame:
#   960 samples × 2 bytes/sample (int16) × 1 channel = 1920 bytes
_FRAME_SIZE_BYTES = 960 * 2 * 1


class OpusDecoder:
    """
    Wraps opuslib.Decoder for decoding Opus audio frames to PCM.

    Usage:
        decoder = OpusDecoder()
        pcm_bytes = decoder.decode(opus_payload)

    Returns decoded PCM as bytes (16-bit signed integer, little-endian,
    48000 Hz mono).  On decode failure, returns empty bytes and logs a
    warning (rate-limited to once per burst to avoid log spam).
    """

    SAMPLE_RATE: int = 48000
    CHANNELS: int = 1
    FRAME_SAMPLES: int = 960  # 20 ms at 48000 Hz

    def __init__(
        self,
        sample_rate: int = SAMPLE_RATE,
        channels: int = CHANNELS,
    ) -> None:
        self._sample_rate: int = sample_rate
        self._channels: int = channels
        self._decoder = opuslib.Decoder(sample_rate, channels)
        self._error_count: int = 0
        self._last_error_logged: bool = False

    def decode(self, opus_payload: bytes) -> bytes:
        """
        Decode a single audio frame to raw PCM bytes.
        
        Tries Opus decode first. If it fails and the payload looks like
        raw PCM (large, even-byte count), returns it as-is (Android fallback).

        Args:
            opus_payload: Opus-encoded data or raw PCM bytes.

        Returns:
            16-bit signed PCM bytes (little-endian, 48000 Hz mono),
            or empty ``b""`` on error.
        """
        # Try Opus decode first (real Opus packets are 20-200 bytes)
        try:
            pcm = self._decoder.decode(opus_payload, self.FRAME_SAMPLES)
            if isinstance(pcm, bytes):
                pcm_bytes = pcm
            elif isinstance(pcm, list):
                pcm_bytes = struct.pack(f"<{len(pcm)}h", *pcm)
            else:
                pcm_bytes = bytes(pcm)
            self._error_count = 0
            self._last_error_logged = False
            return pcm_bytes
        except Exception:
            # Opus decode failed — maybe it's raw PCM from Android fallback
            if len(opus_payload) >= 320 and len(opus_payload) % 2 == 0:
                return opus_payload  # raw PCM
            # Log once per burst
            self._error_count += 1
            if self._error_count == 1:
                logger.warning(
                    "Opus decode failed (%d bytes) — possibly corrupted packet",
                    len(opus_payload),
                )
            return b""

    def __del__(self) -> None:
        """Destroy the underlying opuslib decoder."""
        try:
            if hasattr(self, "_decoder") and self._decoder is not None:
                del self._decoder
        except Exception:
            pass  # Best-effort cleanup; ignore errors during GC

    @property
    def sample_rate(self) -> int:
        """Sample rate of the decoder in Hz."""
        return self._sample_rate

    @property
    def channels(self) -> int:
        """Number of audio channels."""
        return self._channels
