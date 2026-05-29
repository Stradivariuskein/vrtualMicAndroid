# VirtualMic Protocol Specification

## Overview

VirtualMic uses UDP datagrams to stream Opus-encoded audio from the Android client to the Linux server. Service discovery is handled via mDNS (multicast DNS), eliminating the need for manual IP or port configuration.

## mDNS Service

- **Service type**: `_virtualmic._udp.local`
- **Transport**: UDP
- **Default port**: `9876`

### TXT Records

| Key | Value | Description |
|-----|-------|-------------|
| `version` | `0.1.0` | Protocol version |
| `hostname` | e.g. `my-pc` | Server hostname for display |
| `port` | `9876` | UDP port the server is listening on |
| `codecs` | `opus` | Supported audio codecs (comma-separated) |

## UDP Packet Format

Every packet consists of a fixed 5-byte header followed by a variable-length payload.

```
Byte 0:    Type           (1 byte, uint8)
Bytes 1-2: Sequence Number (2 bytes, uint16, big-endian)
Bytes 3-4: Payload Length  (2 bytes, uint16, big-endian)
Bytes 5+:  Payload         (N bytes)
```

### Packet Types

| Type | Value | Payload | Description |
|------|-------|---------|-------------|
| AUDIO | `0x00` | Opus-encoded frame | Carries a single Opus audio frame |
| HEARTBEAT | `0x01` | Empty (`payload_len = 0`) | Client liveness check |
| ACK | `0x02` | Empty (`payload_len = 0`) | Server acknowledgment (reserved) |

### Sequence Numbers

- Unsigned 16-bit integer, big-endian.
- Wraps from `65535` back to `0`.
- Monotonically increasing per audio stream.
- Heartbeat and ACK packets also carry sequence numbers but are not part of the audio sequence.

## Connection Lifecycle

### Client → Server

1. Client discovers server via mDNS (`NsdManager` on Android).
2. Client begins sending `AUDIO` (type `0x00`) and `HEARTBEAT` (type `0x01`) packets to the discovered IP and port.
3. The first `AUDIO` packet from a client address registers that client with the server.

### Heartbeat Protocol

- **Client interval**: Send a `HEARTBEAT` packet every **5 seconds**.
- **Server timeout**: If no heartbeat is received for **15 seconds**, the client is considered disconnected.
- On timeout: the server drains the PipeWire stream and becomes ready to accept a new client.

### Single-Client Constraint

The server accepts exactly **one** client at a time. If a second client sends audio packets while a connection is active, those packets are silently discarded.

## Audio Encoding

| Parameter | Value |
|-----------|-------|
| Codec | Opus (RFC 6716) |
| Sample rate | 48000 Hz |
| Channels | 1 (mono) |
| Frame size | 20 ms (960 samples) |
| Bitrate | 32 kbps (VOIP mode) |
| PCM format | 16-bit signed integer, little-endian |

### Decoding

The server uses `libopus` (via `opuslib` ctypes wrapper) to decode incoming Opus packets to raw PCM. The decoded PCM is written to a PipeWire virtual source named "VirtualMic":

```
Android: AudioRecord (PCM 48kHz/16bit/mono)
  → OpusEncoder.encode() (32kbps VOIP)
  → DatagramSocket.send() (UDP packet)

Server: socket.recvfrom()
  → packet_parser.parse_header()
  → opuslib.Decoder.decode()
  → PipeWire sink ("VirtualMic")
  → System audio input (Discord, OBS, browser, etc.)
```

## Error Handling

- **Malformed packets** (shorter than 5 bytes, unknown type): silently discarded.
- **Payload length mismatch**: packet discarded with a debug log.
- **Opus decode failure**: packet discarded. The first error in a burst is logged at WARNING level; subsequent errors in the same burst are suppressed.
- **Sequence gaps**: logged at WARNING level but do not interrupt streaming.

## Default Port

- **UDP**: `9876`
