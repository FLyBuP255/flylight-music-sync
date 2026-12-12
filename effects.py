"""Audio-reactive 60 FPS LED effects for FlyLight."""

from __future__ import annotations

import math
from typing import Sequence

from audio_engine import AudioFeatures

try:
    import numpy as np  # type: ignore
except ImportError:  # pragma: no cover
    np = None

PALETTES: dict[str, list[tuple[int, int, int]]] = {
    "Неон": [(255, 20, 140), (140, 40, 255), (0, 220, 255)],
    "Закат": [(255, 65, 20), (255, 145, 30), (180, 35, 160)],
    "Океан": [(10, 40, 200), (0, 190, 255), (60, 255, 190)],
    "Огонь": [(255, 20, 0), (255, 110, 0), (255, 230, 80)],
    "Радуга": [(255, 40, 40), (255, 220, 30), (40, 240, 120), (40, 140, 255), (210, 40, 255)],
}

EFFECT_NAMES = [
    "Волна от центра",
    "Бас-пульс",
    "Спектр по потолку",
    "Искра бита",
    "Энергия потока",
]


def _sample_palette(palette: Sequence[tuple[int, int, int]], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    if len(palette) == 1:
        return palette[0]
    scaled = t * (len(palette) - 1)
    idx = min(len(palette) - 2, int(scaled))
    frac = scaled - idx
    c0, c1 = palette[idx], palette[idx + 1]
    return (
        int(c0[0] + (c1[0] - c0[0]) * frac),
        int(c0[1] + (c1[1] - c0[1]) * frac),
        int(c0[2] + (c1[2] - c0[2]) * frac),
    )


class EffectRenderer:
    """Stateful 60 FPS audio-reactive renderer producing RGB frames."""

    def __init__(self, led_count: int = 355) -> None:
        self.led_count = led_count
        self._buf: list[list[float]] = [[0.0, 0.0, 0.0] for _ in range(led_count)]
        self._phase = 0.0
        self._beat_flash = 0.0

    def resize(self, led_count: int) -> None:
        if led_count != self.led_count:
            self.led_count = led_count
            self._buf = [[0.0, 0.0, 0.0] for _ in range(led_count)]

    def render(
        self,
        mode: str,
        palette_name: str,
        features: AudioFeatures,
        brightness: float = 1.0,
        center_led: int | None = None,
    ) -> object:
        """Render next frame and return (led_count, 3) uint8 NumPy array (or list if NumPy missing)."""
        n = self.led_count
        pal = PALETTES.get(palette_name, PALETTES["Неон"])
        bri = max(0.05, min(1.0, brightness))
        self._phase = (self._phase + 0.02 + features.level * 0.05) % 1000.0
        if features.beat:
            self._beat_flash = 1.0
        else:
            self._beat_flash *= 0.84

        # Fade trail
        fade = 0.78 if mode == "Искра бита" else 0.85
        for i in range(n):
            self._buf[i][0] *= fade
            self._buf[i][1] *= fade
            self._buf[i][2] *= fade

        mid_idx = n // 2 if center_led is None else max(1, min(n - 2, int(center_led)))
        max_span = max(1, mid_idx, n - 1 - mid_idx)

        if mode == "Волна от центра":
            # Scroll outwards from center
            for i in range(n - 1, mid_idx, -1):
                self._buf[i] = [v * 0.94 for v in self._buf[i - 1]]
            for i in range(0, mid_idx):
                self._buf[i] = [v * 0.94 for v in self._buf[i + 1]]
            c = _sample_palette(pal, (math.sin(self._phase) * 0.5 + 0.5) * 0.7 + features.treble * 0.3)
            amp = min(1.0, 0.15 + features.bass * 0.95 + self._beat_flash * 0.35)
            seed = [c[0] * amp, c[1] * amp, c[2] * amp]
            for k in range(max(0, mid_idx - 2), min(n, mid_idx + 3)):
                self._buf[k] = seed[:]

        elif mode == "Бас-пульс":
            c_base = _sample_palette(pal, (self._phase * 0.08) % 1.0)
            c_hi = _sample_palette(pal, 1.0)
            glow = min(1.0, features.bass * 0.95 + self._beat_flash * 0.4)
            for i in range(n):
                dist = abs(i - mid_idx) / max_span
                wave = max(0.0, 1.0 - dist * (1.25 - glow * 0.85))
                r = c_base[0] * wave * glow + c_hi[0] * features.treble * 0.35
                g = c_base[1] * wave * glow + c_hi[1] * features.treble * 0.35
                b = c_base[2] * wave * glow + c_hi[2] * features.treble * 0.35
                self._buf[i] = [min(255.0, r), min(255.0, g), min(255.0, b)]

        elif mode == "Спектр по потолку":
            bands = features.bands
            nb = len(bands)
            for i in range(n):
                pos = abs(i - mid_idx) / max_span  # bass in center, treble on edges
                b_idx = min(nb - 1, int(pos * (nb - 1)))
                val = min(1.0, bands[b_idx] * 1.15)
                c = _sample_palette(pal, pos)
                self._buf[i] = [c[0] * val, c[1] * val, c[2] * val]

        elif mode == "Искра бита":
            if features.beat or features.bass > 0.55:
                step = max(3, int(n / 26))
                offset = int((self._phase * 30) % step)
                c = _sample_palette(pal, (self._phase * 0.25) % 1.0)
                for i in range(offset, n, step):
                    for w in range(3):
                        if i + w < n:
                            self._buf[i + w] = [float(c[0]), float(c[1]), float(c[2])]
            c_amb = _sample_palette(pal, 0.5)
            amb = features.mid * 0.25
            for i in range(n):
                self._buf[i][0] = min(255.0, max(self._buf[i][0], c_amb[0] * amb))
                self._buf[i][1] = min(255.0, max(self._buf[i][1], c_amb[1] * amb))
                self._buf[i][2] = min(255.0, max(self._buf[i][2], c_amb[2] * amb))

        else:  # "Энергия потока"
            span = int(max_span * min(1.0, features.level * 1.2 + 0.06))
            for i in range(n):
                dist = abs(i - mid_idx)
                if dist <= span:
                    c = _sample_palette(pal, dist / max_span)
                    boost = 0.7 + 0.3 * self._beat_flash
                    self._buf[i] = [min(255.0, c[0] * boost), min(255.0, c[1] * boost), min(255.0, c[2] * boost)]

        if np is not None:
            arr = np.asarray(self._buf, dtype=np.float32) * bri
            return np.clip(arr, 0, 255).astype(np.uint8)

        return [
            (
                max(0, min(255, int(px[0] * bri))),
                max(0, min(255, int(px[1] * bri))),
                max(0, min(255, int(px[2] * bri))),
            )
            for px in self._buf
        ]
