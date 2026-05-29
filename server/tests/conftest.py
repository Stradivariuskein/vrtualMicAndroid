"""
Shared pytest fixtures for VirtualMic server tests.

Provides fixtures for PCM data, Opus encoder/decoder pairs, and
skip markers for tests that require PipeWire (not available in CI).
"""

import struct

import pytest

try:
    import opuslib
    OPUSLIB_AVAILABLE = True
except ImportError:
    OPUSLIB_AVAILABLE = False


# ---------------------------------------------------------------------------
# Markers (register to avoid UnknownMarkWarning)
# ---------------------------------------------------------------------------

def pytest_configure(config):
    config.addinivalue_line("markers", "opuslib: tests that require opuslib")
    config.addinivalue_line("markers", "pipewire: tests that require PipeWire daemon")


# ---------------------------------------------------------------------------
# Skip markers (for use as decorators)
# ---------------------------------------------------------------------------

requires_pipewire = pytest.mark.skip(
    reason="Requires PipeWire daemon — not available in CI",
)

requires_opuslib = pytest.mark.skipif(
    not OPUSLIB_AVAILABLE,
    reason="opuslib not installed",
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def silence_pcm_960() -> bytes:
    """
    960 samples of 16-bit signed integer PCM silence (mono).

    960 samples × 2 bytes = 1920 bytes.  All zeros.
    Uses struct.pack which produces bytes (ctypes-castable).
    """
    return struct.pack(f"<{960}h", *([0] * 960))


@pytest.fixture
def silence_pcm_960_shorts() -> list:
    """
    960 samples of silence as Python integers (0, 0, 0, ...).

    Kept for compatibility — prefer silence_pcm_960 (bytes) for
    opuslib.encode() which expects ctypes-castable data.
    """
    return [0] * 960


@pytest.fixture
def opus_encoder():
    """
    Create an opuslib Encoder at 48000 Hz, 1 channel, VOIP mode.

    Skip the test if opuslib is not installed.
    """
    if not OPUSLIB_AVAILABLE:
        pytest.skip("opuslib not installed")
    return opuslib.Encoder(fs=48000, channels=1, application="voip")


@pytest.fixture
def opus_decoder():
    """
    Create an opuslib Decoder at 48000 Hz, 1 channel.

    Skip the test if opuslib is not installed.
    """
    if not OPUSLIB_AVAILABLE:
        pytest.skip("opuslib not installed")
    return opuslib.Decoder(fs=48000, channels=1)


@pytest.fixture
def encoded_silence_packet(opus_encoder):
    """
    A valid Opus-encoded packet: encode 960 samples of silence.

    Returns the raw Opus bytes (may be bytes type).
    """
    pcm_bytes = struct.pack(f"<{960}h", *([0] * 960))
    result = opus_encoder.encode(pcm_bytes, 960)
    return result
