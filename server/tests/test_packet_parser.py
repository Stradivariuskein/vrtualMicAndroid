"""
Tests for the packet_parser module (T04).

Covers parse_header(), get_payload(), and create_packet() for all
three packet types: AUDIO (0x00), HEARTBEAT (0x01), ACK (0x02).
"""

import struct

import pytest

# Support running tests both from within the package and directly.
try:
    from server import packet_parser
except ImportError:
    import packet_parser  # type: ignore[no-redef]


# ---------------------------------------------------------------------------
# parse_header() tests
# ---------------------------------------------------------------------------


def test_parse_header_audio():
    """Valid audio packet (type=0x00) parses correctly."""
    payload = b"\x01\x02\x03\x04"
    data = struct.pack(">BHH", 0x00, 42, len(payload)) + payload
    result = packet_parser.parse_header(data)
    assert result["type"] == 0x00
    assert result["seq"] == 42
    assert result["payload_len"] == len(payload)


def test_parse_header_heartbeat():
    """Valid heartbeat packet (type=0x01, empty payload) parses correctly."""
    data = struct.pack(">BHH", 0x01, 100, 0)
    result = packet_parser.parse_header(data)
    assert result["type"] == 0x01
    assert result["seq"] == 100
    assert result["payload_len"] == 0


def test_parse_header_ack():
    """Valid ACK packet (type=0x02) parses correctly."""
    data = struct.pack(">BHH", 0x02, 77, 0)
    result = packet_parser.parse_header(data)
    assert result["type"] == 0x02
    assert result["seq"] == 77
    assert result["payload_len"] == 0


def test_parse_header_shorter_than_header():
    """Packet shorter than HEADER_SIZE (5 bytes) raises ValueError."""
    with pytest.raises(ValueError, match="too short"):
        packet_parser.parse_header(b"\x00\x01\x02\x03")  # 4 bytes < 5


def test_parse_header_zero_length():
    """Empty bytes (0 bytes) raises ValueError."""
    with pytest.raises(ValueError, match="too short"):
        packet_parser.parse_header(b"")


def test_parse_header_seq_zero():
    """Sequence number of 0 is valid (uint16 range 0–65535)."""
    data = struct.pack(">BHH", 0x00, 0, 0)
    result = packet_parser.parse_header(data)
    assert result["seq"] == 0


def test_parse_header_seq_max():
    """Sequence number 65535 (max uint16) parses correctly."""
    data = struct.pack(">BHH", 0x00, 65535, 0)
    result = packet_parser.parse_header(data)
    assert result["seq"] == 65535


def test_parse_header_high_payload_len():
    """Payload length 65535 (max uint16) parses correctly."""
    payload = b"X" * 65535
    data = struct.pack(">BHH", 0x00, 1, 65535) + payload
    result = packet_parser.parse_header(data)
    assert result["payload_len"] == 65535


def test_parse_header_unknown_type():
    """Unknown packet type byte (e.g. 0xFF) still parses — validation is
       the caller's responsibility."""
    data = struct.pack(">BHH", 0xFF, 5, 10) + b"0123456789"
    result = packet_parser.parse_header(data)
    assert result["type"] == 0xFF
    assert result["seq"] == 5
    assert result["payload_len"] == 10


# ---------------------------------------------------------------------------
# get_payload() tests
# ---------------------------------------------------------------------------


def test_get_payload_extracts_correct_bytes():
    """get_payload extracts the exact payload bytes from a packet."""
    payload = b"hello_opus_data"
    data = struct.pack(">BHH", 0x00, 1, len(payload)) + payload
    extracted = packet_parser.get_payload(data, len(payload))
    assert extracted == payload


def test_get_payload_heartbeat_empty():
    """Heartbeat packet (type 0x01) yields empty payload."""
    data = struct.pack(">BHH", 0x01, 1, 0)
    payload = packet_parser.get_payload(data, 0)
    assert payload == b""


def test_get_payload_mismatch_too_short():
    """get_payload raises ValueError when declared length exceeds available data."""
    payload = b"short"
    data = struct.pack(">BHH", 0x00, 1, len(payload) + 100) + payload
    with pytest.raises(ValueError, match="mismatch"):
        packet_parser.get_payload(data, len(payload) + 100)


def test_get_payload_declared_zero_extra_data():
    """get_payload with payload_len=0 returns empty bytes,
       even if extra bytes exist after the header."""
    data = struct.pack(">BHH", 0x01, 1, 0) + b"extra_data"
    payload = packet_parser.get_payload(data, 0)
    assert payload == b""


# ---------------------------------------------------------------------------
# create_packet() round-trip tests
# ---------------------------------------------------------------------------


def test_create_packet_roundtrip_audio():
    """create_packet → parse_header → get_payload: all fields match."""
    original_payload = b"\xde\xad\xbe\xef\xca\xfe\xba\xbe"
    packet = packet_parser.create_packet(
        packet_type=0x00,
        seq=42,
        payload=original_payload,
    )
    header = packet_parser.parse_header(packet)
    assert header["type"] == 0x00
    assert header["seq"] == 42
    assert header["payload_len"] == len(original_payload)

    extracted = packet_parser.get_payload(packet, header["payload_len"])
    assert extracted == original_payload


def test_create_packet_roundtrip_heartbeat():
    """create_packet for heartbeat (empty payload) round-trips correctly."""
    packet = packet_parser.create_packet(packet_type=0x01, seq=99, payload=b"")
    header = packet_parser.parse_header(packet)
    assert header["type"] == 0x01
    assert header["seq"] == 99
    assert header["payload_len"] == 0

    extracted = packet_parser.get_payload(packet, 0)
    assert extracted == b""


def test_create_packet_roundtrip_ack():
    """create_packet for ACK (type 0x02) round-trips correctly."""
    packet = packet_parser.create_packet(packet_type=0x02, seq=7, payload=b"")
    header = packet_parser.parse_header(packet)
    assert header["type"] == 0x02
    assert header["seq"] == 7
    assert header["payload_len"] == 0


def test_create_packet_roundtrip_seq_wrap():
    """Sequence number 65535 wraps correctly in round-trip."""
    original_payload = b"wrap_test"
    packet = packet_parser.create_packet(
        packet_type=0x00, seq=65535, payload=original_payload
    )
    header = packet_parser.parse_header(packet)
    assert header["seq"] == 65535


def test_create_packet_length():
    """create_packet total length equals HEADER_SIZE + len(payload)."""
    payload = b"a" * 150
    packet = packet_parser.create_packet(0x00, 10, payload)
    assert len(packet) == packet_parser.HEADER_SIZE + len(payload)
