"""
VirtualMic Server — Turns an Android phone into a virtual microphone on Linux.

Exposes the server-side components responsible for:
- mDNS service advertisement (ZeroConf)
- UDP audio packet reception
- Opus decode
- PipeWire virtual sink output
- Client heartbeat tracking
"""

__version__ = "0.1.0"
