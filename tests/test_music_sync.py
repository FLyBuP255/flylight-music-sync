"""Unit tests for FlyLight music-sync (DDP framing, FFT analyzer, and 5 effects)."""

from __future__ import annotations

import math
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from audio_engine import AudioAnalyzer, AudioFeatures
from ddp import DDP_HEADER_LEN, PUSH, VER1, build_ddp_packets, frame_to_bytes
from effects import EFFECT_NAMES, PALETTES, EffectRenderer


class TestDDP(unittest.TestCase):
    def test_single_packet_355_leds(self) -> None:
        raw = bytes([(i % 256) for i in range(355 * 3)])
        packets = build_ddp_packets(raw, seq=3)
        self.assertEqual(len(packets), 1)
        pkt = packets[0]
        self.assertEqual(len(pkt), DDP_HEADER_LEN + 355 * 3)
        flags, seq, dtype, out_id, offset, length = struct.unpack("!BBBBIH", pkt[:10])
        self.assertEqual(flags, VER1 | PUSH)
        self.assertEqual(seq, 3)
        self.assertEqual(dtype, 0x01)
        self.assertEqual(out_id, 0x01)
        self.assertEqual(offset, 0)
        self.assertEqual(length, 355 * 3)

    def test_multi_packet_chunking(self) -> None:
        raw = b"\xaa" * (600 * 3)
        packets = build_ddp_packets(raw, seq=1)
        self.assertEqual(len(packets), 2)
        flags0, _, _, _, off0, len0 = struct.unpack("!BBBBIH", packets[0][:10])
        flags1, _, _, _, off1, len1 = struct.unpack("!BBBBIH", packets[1][:10])
        self.assertEqual(flags0, VER1)
        self.assertEqual(flags1, VER1 | PUSH)
        self.assertEqual(off0, 0)
        self.assertEqual(len0, 480 * 3)
        self.assertEqual(off1, 480 * 3)
        self.assertEqual(len1, 120 * 3)

    def test_empty_frame_header(self) -> None:
        packets = build_ddp_packets(b"", seq=2)
        self.assertEqual(len(packets), 1)
        self.assertEqual(len(packets[0]), DDP_HEADER_LEN)
        flags, seq, dtype, out_id, offset, length = struct.unpack("!BBBBIH", packets[0])
        self.assertEqual(flags, VER1 | PUSH)
        self.assertEqual(seq, 2)
        self.assertEqual(dtype, 0x01)
        self.assertEqual(out_id, 0x01)
        self.assertEqual(offset, 0)
        self.assertEqual(length, 0)

    def test_frame_to_bytes_from_tuples(self) -> None:
        raw = frame_to_bytes([(255, 0, 128), (10, 20, 30)], led_count=4)
        self.assertEqual(len(raw), 12)
        self.assertEqual(raw[:6], bytes([255, 0, 128, 10, 20, 30]))
        self.assertEqual(raw[6:], b"\x00" * 6)


class TestAudioAnalyzer(unittest.TestCase):
    def test_bass_sine_vs_treble_sine(self) -> None:
        sr = 48000
        n = 1024
        bass_wave = [0.8 * math.sin(2 * math.pi * 80 * i / sr) for i in range(n)]
        treble_wave = [0.8 * math.sin(2 * math.pi * 6000 * i / sr) for i in range(n)]

        a1 = AudioAnalyzer(sample_rate=sr, fft_size=n)
        f_bass = a1.process(bass_wave, smoothing=0.05)
        self.assertGreater(f_bass.bass, f_bass.treble)
        self.assertEqual(len(f_bass.bands), 32)

        a2 = AudioAnalyzer(sample_rate=sr, fft_size=n)
        f_treble = a2.process(treble_wave, smoothing=0.05)
        self.assertGreater(f_treble.treble, f_treble.bass)


class TestEffects(unittest.TestCase):
    def test_all_effects_render_valid_355_frames(self) -> None:
        renderer = EffectRenderer(led_count=355)
        feats = AudioFeatures(bass=0.8, mid=0.5, treble=0.4, level=0.7, beat=True, bands=[0.5] * 32)
        for mode in EFFECT_NAMES:
            for pal in PALETTES:
                frame = renderer.render(mode, pal, feats, brightness=0.9)
                raw = frame_to_bytes(frame, 355)
                self.assertEqual(len(raw), 355 * 3)
                self.assertTrue(any(b > 0 for b in raw), f"Effect {mode} produced empty frame")

    def test_custom_center_led_shifts_peak(self) -> None:
        renderer = EffectRenderer(led_count=355)
        feats = AudioFeatures(bass=1.0, mid=0.4, treble=0.2, level=0.9, beat=True, bands=[0.5] * 32)
        for mode in EFFECT_NAMES:
            frame = renderer.render(mode, "Неон", feats, brightness=1.0, center_led=192)
            raw = frame_to_bytes(frame, 355)
            self.assertEqual(len(raw), 355 * 3)

        # Specifically check center-outward wave seeds around 192 rather than 177
        wave_renderer = EffectRenderer(led_count=355)
        wave_frame = wave_renderer.render("Волна от центра", "Неон", feats, brightness=1.0, center_led=192)
        raw = frame_to_bytes(wave_frame, 355)
        bright_192 = sum(raw[192 * 3 : 192 * 3 + 3])
        bright_177 = sum(raw[177 * 3 : 177 * 3 + 3])
        self.assertGreater(bright_192, bright_177)


if __name__ == "__main__":
    unittest.main()
