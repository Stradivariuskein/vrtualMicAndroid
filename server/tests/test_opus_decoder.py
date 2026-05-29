"""
Tests for the opus_decoder module (T06).

Covers OpusDecoder initialization, valid decode, invalid/corrupted
data handling (no crash), and sequential decoding.
"""

import struct

import pytest

try:
    from server.opus_decoder import OpusDecoder
except ImportError:
    from opus_decoder import OpusDecoder  # type: ignore[no-redef]

# Re-use conftest fixtures for opuslib availability checks
pytestmark = pytest.mark.opuslib


# ---------------------------------------------------------------------------
# Initialization tests
# ---------------------------------------------------------------------------


def test_decoder_initializes_defaults():
    """Decoder initializes at 48000 Hz, 1 channel by default."""
    decoder = OpusDecoder()
    assert decoder.sample_rate == 48000
    assert decoder.channels == 1


def test_decoder_initializes_custom_params():
    """Decoder accepts custom sample_rate and channels."""
    decoder = OpusDecoder(sample_rate=48000, channels=1)
    assert decoder.sample_rate == 48000
    assert decoder.channels == 1


def test_decoder_has_expected_class_constants():
    """Class-level constants match design spec (48000 Hz, 1 ch, 960 samples)."""
    assert OpusDecoder.SAMPLE_RATE == 48000
    assert OpusDecoder.CHANNELS == 1
    assert OpusDecoder.FRAME_SAMPLES == 960


# ---------------------------------------------------------------------------
# Decode valid data
# ---------------------------------------------------------------------------


def test_decode_valid_silence_returns_bytes():
    """
    Encode 960 samples of silence with opuslib.Encoder, then decode
    with our OpusDecoder.  The output must be non-empty bytes.
    """
    import opuslib

    enc = opuslib.Encoder(fs=48000, channels=1, application="voip")
    # Pass PCM as bytes (struct.pack) — opuslib expects ctypes-castable data
    pcm_bytes = struct.pack(f"<{960}h", *([0] * 960))

    opus_packet = enc.encode(pcm_bytes, 960)

    decoder = OpusDecoder()
    result = decoder.decode(opus_packet)
    assert isinstance(result, bytes)
    assert len(result) > 0, "Decoded PCM must be non-empty"


def test_decode_with_bytes_input():
    """
    Decode accepts payload as bytes — opuslib handles the underlying type.
    """
    import opuslib

    enc = opuslib.Encoder(fs=48000, channels=1, application="voip")
    # Very quiet non-zero signal
    pcm_bytes = struct.pack(f"<{960}h", *([1] * 960))
    opus_packet = enc.encode(pcm_bytes, 960)

    decoder = OpusDecoder()
    result = decoder.decode(opus_packet)
    assert isinstance(result, bytes)
    assert len(result) > 0


# ---------------------------------------------------------------------------
# Decode invalid / corrupted data — must not crash
# ---------------------------------------------------------------------------


def test_decode_short_random_bytes_no_crash():
    """
    Decoding random garbage does NOT crash the decoder.
    opuslib may or may not throw on invalid data depending on the version,
    so we only assert the decoder returns bytes without exception.
    """
    decoder = OpusDecoder()
    result = decoder.decode(b"\x00\x01\x02\x03\x04")
    assert isinstance(result, bytes)


def test_decode_empty_bytes_no_crash():
    """Decoding empty bytes does NOT crash the decoder."""
    decoder = OpusDecoder()
    result = decoder.decode(b"")
    assert isinstance(result, bytes)


def test_decode_zeroed_bytes_no_crash():
    """Decoding all-zeros does NOT crash the decoder."""
    decoder = OpusDecoder()
    result = decoder.decode(b"\x00" * 40)
    assert isinstance(result, bytes)


def test_decode_long_random_bytes_no_crash():
    """Decoding a large block of random data does NOT crash."""
    decoder = OpusDecoder()
    result = decoder.decode(b"\xff\xfe\xfd\xfc" * 100)
    assert isinstance(result, bytes)


# ---------------------------------------------------------------------------
# Sequential decode test
# ---------------------------------------------------------------------------


def test_sequential_decodes_no_degradation():
    """Multiple sequential decodes of valid Opus packets all succeed."""
    import opuslib

    enc = opuslib.Encoder(fs=48000, channels=1, application="voip")

    decoder = OpusDecoder()
    for i in range(20):
        # Vary the PCM slightly each time (amplitude ramp)
        pcm_vals = [(i * 10) % 32767 for _ in range(960)]
        pcm_bytes = struct.pack(f"<{960}h", *pcm_vals)
        encoded = enc.encode(pcm_bytes, 960)
        result = decoder.decode(encoded)
        assert isinstance(result, bytes)
        assert len(result) > 0, f"Decode {i} returned empty bytes"


def test_mix_valid_then_invalid_then_valid():
    """
    Decode valid → invalid → valid: valid after invalid still works
    (error burst tracking resets on success).
    """
    import opuslib

    enc = opuslib.Encoder(fs=48000, channels=1, application="voip")
    pcm_bytes = struct.pack(f"<{960}h", *([0] * 960))
    valid_packet = enc.encode(pcm_bytes, 960)

    decoder = OpusDecoder()

    # Valid
    r1 = decoder.decode(valid_packet)
    assert len(r1) > 0

    # Corrupted / garbage (may or may not return empty depending on opuslib)
    r2 = decoder.decode(b"\x00\x00\x00\x00\x00")
    assert isinstance(r2, bytes)

    # Valid again — must recover
    r3 = decoder.decode(valid_packet)
    assert len(r3) > 0
