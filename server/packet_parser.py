"""
VirtualMic protocol packet parser.

Parses and constructs UDP packets according to the protocol format:
    Byte 0:    Type   (0x00=audio, 0x01=heartbeat, 0x02=ACK)
    Bytes 1-2: Sequence number (uint16, big-endian, unsigned)
    Bytes 3-4: Payload length  (uint16, big-endian, unsigned)
    Bytes 5+:  Payload (Opus frame or empty for heartbeat)

Design: pure functions, no state (T04).
"""

import logging
import struct

logger = logging.getLogger(__name__)

# Packet type constants
TYPE_AUDIO = 0x00
TYPE_HEARTBEAT = 0x01
TYPE_ACK = 0x02

HEADER_SIZE = 5  # type(1) + seq(2) + payload_len(2)


def parse_header(data: bytes) -> dict:
    """
    Parse the 5-byte protocol header from raw packet data.

    Args:
        data: Raw bytes received from the UDP socket. Must be at least
              HEADER_SIZE (5) bytes.

    Returns:
        dict with keys:
            type:        Packet type (TYPE_AUDIO, TYPE_HEARTBEAT, or TYPE_ACK).
            seq:         Sequence number (uint16, 0–65535).
            payload_len: Payload length in bytes (uint16, 0–65535).

    Raises:
        ValueError: If data is shorter than HEADER_SIZE.
    """
    if len(data) < HEADER_SIZE:
        raise ValueError(
            f"Packet too short to parse header: {len(data)} bytes "
            f"(minimum {HEADER_SIZE})"
        )

    packet_type = data[0]
    seq = struct.unpack(">H", data[1:3])[0]
    payload_len = struct.unpack(">H", data[3:5])[0]

    return {"type": packet_type, "seq": seq, "payload_len": payload_len}


def get_payload(data: bytes, payload_len: int) -> bytes:
    """
    Extract the payload bytes from a parsed packet.

    Args:
        data:        Raw packet bytes including the header.
        payload_len: Expected payload length (from parse_header).

    Returns:
        The payload bytes (may be empty, e.g. for heartbeat packets).

    Raises:
        ValueError: If the remaining data after the header is shorter
                    than the declared payload_len.
    """
    available = len(data) - HEADER_SIZE
    if available < payload_len:
        raise ValueError(
            f"Payload length mismatch: header declares {payload_len} bytes "
            f"but only {available} bytes available after header"
        )

    return data[HEADER_SIZE:HEADER_SIZE + payload_len]


def create_packet(packet_type: int, seq: int, payload: bytes) -> bytes:
    """
    Build a complete protocol packet from components.

    Args:
        packet_type: One of TYPE_AUDIO, TYPE_HEARTBEAT, or TYPE_ACK.
        seq:         Sequence number (uint16, 0–65535).
        payload:     Payload bytes (empty bytes for heartbeat/ACK).

    Returns:
        A bytes object containing the full packet:
        [type(1)][seq(2)][payload_len(2)][payload(N)].
    """
    header = struct.pack(">BHH", packet_type, seq, len(payload))
    return header + payload
