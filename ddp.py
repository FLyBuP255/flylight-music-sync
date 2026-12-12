"""Distributed Display Protocol (DDP) UDP sender for WLED."""

from __future__ import annotations

import socket
import struct
from typing import Iterable

DDP_PORT = 4048
DDP_HEADER_LEN = 10
MAX_LEDS_PER_PACKET = 480  # 480 * 3 = 1440 bytes (fits inside standard Ethernet MTU)

VER1 = 0x40
PUSH = 0x01
DATA_TYPE_RGB_8BIT = 0x01
OUTPUT_ID_DEFAULT = 0x01


def frame_to_bytes(frame: object, led_count: int) -> bytes:
    """Convert an RGB frame (NumPy uint8 array, bytes, or nested RGB sequence) to raw RGB bytes."""
    if hasattr(frame, "tobytes"):
        raw = frame.tobytes()
    elif isinstance(frame, (bytes, bytearray)):
        raw = bytes(frame)
    else:
        buf = bytearray()
        for rgb in frame:  # type: ignore[union-attr]
            buf.append(max(0, min(255, int(rgb[0]))))
            buf.append(max(0, min(255, int(rgb[1]))))
            buf.append(max(0, min(255, int(rgb[2]))))
        raw = bytes(buf)

    expected = led_count * 3
    if len(raw) < expected:
        raw = raw + b"\x00" * (expected - len(raw))
    elif len(raw) > expected:
        raw = raw[:expected]
    return raw


def build_ddp_packets(rgb_bytes: bytes, seq: int = 1) -> list[bytes]:
    """Build one or more DDP packets for the given flat RGB byte buffer."""
    total_len = len(rgb_bytes)
    chunk_size = MAX_LEDS_PER_PACKET * 3
    packets: list[bytes] = []
    seq_nibble = ((seq - 1) % 15) + 1

    if total_len == 0:
        header = struct.pack(
            "!BBBBIH",
            VER1 | PUSH,
            seq_nibble,
            DATA_TYPE_RGB_8BIT,
            OUTPUT_ID_DEFAULT,
            0,
            0,
        )
        return [header]

    # struct format "!BBBBIH" = 4 bytes + 4-byte uint32 offset + 2-byte uint16 length = 10 bytes
    for offset in range(0, total_len, chunk_size):
        chunk = rgb_bytes[offset : offset + chunk_size]
        is_last = (offset + len(chunk)) >= total_len
        flags = VER1 | (PUSH if is_last else 0)
        header = struct.pack(
            "!BBBBIH",
            flags,
            seq_nibble,
            DATA_TYPE_RGB_8BIT,
            OUTPUT_ID_DEFAULT,
            offset,
            len(chunk),
        )
        packets.append(header + chunk)

    return packets


class DDPSender:
    """Streams RGB frames to WLED over UDP port 4048 using DDP."""

    def __init__(self, host: str, led_count: int = 355, port: int = DDP_PORT) -> None:
        self.host = host
        self.led_count = led_count
        self.port = port
        self._seq = 1
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def send_frame(self, frame: object) -> None:
        """Send one RGB frame to the WLED controller."""
        rgb = frame_to_bytes(frame, self.led_count)
        for pkt in build_ddp_packets(rgb, self._seq):
            self._sock.sendto(pkt, (self.host, self.port))
        self._seq = (self._seq % 15) + 1

    def send_blackout(self) -> None:
        """Send an all-off frame cleanly."""
        self.send_frame(b"\x00" * (self.led_count * 3))

    def close(self) -> None:
        """Close the UDP socket."""
        try:
            self._sock.close()
        except OSError:
            pass
