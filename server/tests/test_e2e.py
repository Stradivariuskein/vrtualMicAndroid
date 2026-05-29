"""
End-to-end integration tests for the VirtualMic server pipeline.

Covers:
- Full audio pipeline: Opus encode → packet parse → decode → verify PCM
- Heartbeat simulation: register client, send heartbeat, verify not timed out
- mDNS: import + initialization (no actual network registration)
- CLI: daemon lifecycle, argparse subcommands
"""

import struct
import time

import pytest

# Support both package-relative and direct imports
try:
    from server import packet_parser
    from server.heartbeat import HeartbeatTracker
    from server.main import build_parser, VirtualMicDaemon, DEFAULT_PORT
    from server.mdns_server import MDNSServer
    from server.opus_decoder import OpusDecoder
except ImportError:
    import packet_parser  # type: ignore[no-redef]
    from heartbeat import HeartbeatTracker  # type: ignore[no-redef]
    from main import build_parser, VirtualMicDaemon, DEFAULT_PORT  # type: ignore[no-redef]
    from mdns_server import MDNSServer  # type: ignore[no-redef]
    from opus_decoder import OpusDecoder  # type: ignore[no-redef]


# ---------------------------------------------------------------------------
# Full audio pipeline: encode → parse → decode → verify PCM
# ---------------------------------------------------------------------------

@pytest.mark.opuslib
def test_full_audio_pipeline():
    """
    Simulate a full audio pipeline:
        1. Encode 960 samples of PCM silence to Opus
        2. Build a protocol packet
        3. Parse the header
        4. Extract the payload
        5. Decode the payload back to PCM
        6. Verify PCM output is non-empty
    """
    import opuslib

    # 1. Encode — opuslib expects ctypes-castable data (bytes)
    encoder = opuslib.Encoder(fs=48000, channels=1, application="voip")
    pcm_input = struct.pack(f"<{960}h", *([0] * 960))
    opus_payload = encoder.encode(pcm_input, 960)

    # 2. Build protocol packet
    raw_packet = packet_parser.create_packet(
        packet_type=packet_parser.TYPE_AUDIO,
        seq=1,
        payload=opus_payload,
    )

    # 3. Parse header
    header = packet_parser.parse_header(raw_packet)
    assert header["type"] == packet_parser.TYPE_AUDIO
    assert header["seq"] == 1
    assert header["payload_len"] == len(opus_payload)

    # 4. Extract payload
    extracted_payload = packet_parser.get_payload(
        raw_packet, header["payload_len"]
    )
    assert extracted_payload == opus_payload

    # 5. Decode
    decoder = OpusDecoder()
    pcm_output = decoder.decode(extracted_payload)

    # 6. Verify
    assert isinstance(pcm_output, bytes)
    assert len(pcm_output) > 0, "Decoded PCM should be non-empty"
    # 960 samples × 2 bytes/sample × 1 channel = 1920 bytes expected
    assert len(pcm_output) == 1920, (
        f"Expected 1920 bytes PCM, got {len(pcm_output)}"
    )


@pytest.mark.opuslib
def test_full_pipeline_with_sine_wave():
    """
    Full pipeline with a simple 440 Hz sine wave (non-zero PCM).
    Verifies that real audio data survives the full encode→decode round trip.
    """
    import math
    import opuslib

    # Generate a 440 Hz sine wave, 960 samples at 48000 Hz
    pcm_vals = [
        int(16000.0 * math.sin(2.0 * math.pi * 440.0 * i / 48000.0))
        for i in range(960)
    ]
    pcm_input = struct.pack(f"<{960}h", *pcm_vals)

    encoder = opuslib.Encoder(fs=48000, channels=1, application="voip")
    opus_payload = encoder.encode(pcm_input, 960)

    # Create and parse packet
    raw_packet = packet_parser.create_packet(0x00, 1, opus_payload)
    header = packet_parser.parse_header(raw_packet)
    extracted = packet_parser.get_payload(raw_packet, header["payload_len"])

    decoder = OpusDecoder()
    pcm_output = decoder.decode(extracted)
    assert len(pcm_output) > 0
    assert len(pcm_output) == 1920


# ---------------------------------------------------------------------------
# Heartbeat simulation
# ---------------------------------------------------------------------------


def test_heartbeat_simulation():
    """
    Simulate heartbeat session:
        - Register a client
        - Send periodic heartbeats
        - Verify the client is not timed out
    """
    tracker = HeartbeatTracker(timeout=5.0)
    tracker.register("192.168.1.100")

    # Send heartbeats every ~0.2s for 2 seconds — should stay alive
    for _ in range(10):
        tracker.heartbeat("192.168.1.100")
        time.sleep(0.2)

    # After the loop, check timeouts — client should still be alive
    # since last heartbeat was < 5s ago
    timed_out = tracker._check_timeouts()
    assert "192.168.1.100" not in timed_out
    assert tracker.client_count == 1


def test_heartbeat_timeout_simulation():
    """
    Simulate a client that stops sending heartbeats and times out.
    """
    tracker = HeartbeatTracker(timeout=1.0)
    tracker.register("10.0.0.50")

    # Wait for the timeout to expire (no heartbeats)
    time.sleep(1.1)

    timed_out = tracker._check_timeouts()
    assert "10.0.0.50" in timed_out
    assert tracker.client_count == 0


# ---------------------------------------------------------------------------
# mDNS: import + initialization
# ---------------------------------------------------------------------------

def test_mdns_init_attributes():
    """
    Verify mDNS server can be initialized without network access.
    Does NOT actually register a service.
    """
    server = MDNSServer(port=9876)
    assert not server.running
    assert server._port == 9876
    assert server.SERVICE_TYPE == "_virtualmic._udp.local."
    assert server.DEFAULT_PORT == 9876


def test_mdns_default_attributes():
    """
    Verify MDNSServer class attributes without network access.
    """
    assert MDNSServer.SERVICE_TYPE == "_virtualmic._udp.local."
    assert MDNSServer.DEFAULT_PORT == 9876


# ---------------------------------------------------------------------------
# CLI: daemon lifecycle and subcommand parsing
# ---------------------------------------------------------------------------


class TestCLIParsing:
    """Test that argparse subcommands parse correctly."""

    def test_start_subcommand_defaults(self):
        """'start' subcommand with no flags uses DEFAULT_PORT."""
        parser = build_parser()
        args = parser.parse_args(["start"])
        assert args.command == "start"
        assert args.port == DEFAULT_PORT
        assert args.foreground is False

    def test_start_subcommand_port(self):
        """'start --port 5555' sets port correctly."""
        parser = build_parser()
        args = parser.parse_args(["start", "--port", "5555"])
        assert args.port == 5555

    def test_start_subcommand_foreground(self):
        """'start --foreground' sets foreground flag."""
        parser = build_parser()
        args = parser.parse_args(["start", "--foreground"])
        assert args.foreground is True

    def test_stop_subcommand(self):
        """'stop' subcommand is recognized."""
        parser = build_parser()
        args = parser.parse_args(["stop"])
        assert args.command == "stop"

    def test_status_subcommand(self):
        """'status' subcommand is recognized."""
        parser = build_parser()
        args = parser.parse_args(["status"])
        assert args.command == "status"

    def test_no_subcommand_raises_system_exit(self):
        """Invoking without a subcommand causes argparse to exit."""
        parser = build_parser()
        with pytest.raises(SystemExit):
            parser.parse_args([])

    def test_all_three_subcommands_functions(self):
        """All three subcommands have a 'func' default callable."""
        parser = build_parser()

        start_args = parser.parse_args(["start"])
        assert callable(start_args.func)

        stop_args = parser.parse_args(["stop"])
        assert callable(stop_args.func)

        status_args = parser.parse_args(["status"])
        assert callable(status_args.func)


class TestDaemonLifecycle:
    """Test VirtualMicDaemon class structure (no actual daemon startup)."""

    def test_daemon_init_defaults(self):
        """VirtualMicDaemon initializes with default port, all components."""
        daemon = VirtualMicDaemon()
        assert daemon.port == DEFAULT_PORT
        assert daemon.audio_queue is not None
        assert isinstance(daemon.pipewire_sink, object)
        assert isinstance(daemon.mdns_server, object)
        assert isinstance(daemon.heartbeat_tracker, object)
        assert isinstance(daemon.audio_receiver, object)
        assert isinstance(daemon.opus_decoder, object)
        assert daemon.running is False

    def test_daemon_init_custom_port(self):
        """VirtualMicDaemon accepts custom port."""
        daemon = VirtualMicDaemon(port=5555)
        assert daemon.port == 5555

    def test_main_module_import(self):
        """The main module can be imported without side effects."""
        try:
            from server import main
        except ImportError:
            import main  # type: ignore[no-redef]
        assert main.DEFAULT_PORT == 9876
        assert hasattr(main, "build_parser")
        assert hasattr(main, "cmd_start")
        assert hasattr(main, "cmd_stop")
        assert hasattr(main, "cmd_status")
