"""System audio capture (WASAPI loopback on Windows) and FFT/beat analyzer."""

from __future__ import annotations

import cmath
import math
import queue
import struct
import sys
import threading
from dataclasses import dataclass, field
from typing import Callable

try:
    import numpy as np  # type: ignore
except ImportError:  # pragma: no cover - fallback when NumPy isn't installed
    np = None


@dataclass
class AudioFeatures:
    """Normalized audio features extracted from the latest audio window."""

    bass: float = 0.0
    mid: float = 0.0
    treble: float = 0.0
    level: float = 0.0
    beat: bool = False
    bands: list[float] = field(default_factory=lambda: [0.0] * 32)


def _fft_radix2(samples: list[float]) -> list[float]:
    """Pure-Python Cooley-Tukey radix-2 FFT magnitudes fallback (expects power-of-2 length)."""
    n = len(samples)
    x = [complex(s, 0.0) for s in samples]
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j ^= bit
        if i < j:
            x[i], x[j] = x[j], x[i]

    length = 2
    while length <= n:
        ang = -2.0 * math.pi / length
        wlen = complex(math.cos(ang), math.sin(ang))
        half = length // 2
        for i in range(0, n, length):
            w = 1.0 + 0.0j
            for k in range(half):
                u = x[i + k]
                v = x[i + k + half] * w
                x[i + k] = u + v
                x[i + k + half] = u - v
                w *= wlen
        length <<= 1

    return [abs(c) for c in x[: n // 2 + 1]]


class AudioAnalyzer:
    """Computes Bass/Mid/Treble, 32-band spectrum, adaptive AGC, and beat detection."""

    def __init__(self, sample_rate: int = 48000, fft_size: int = 1024, sensitivity: float = 1.0) -> None:
        self.sample_rate = sample_rate
        self.fft_size = fft_size
        self.sensitivity = sensitivity
        self._agc_peak = 0.08
        self._bass_avg = 0.02
        self._smooth_bass = 0.0
        self._smooth_mid = 0.0
        self._smooth_treble = 0.0
        self._smooth_bands = [0.0] * 32
        self._beat_cooldown = 0
        if np is not None:
            self._window = np.hanning(fft_size).astype(np.float32)
            self._freqs = np.fft.rfftfreq(fft_size, 1.0 / sample_rate)
        else:
            self._window = [0.5 * (1.0 - math.cos(2.0 * math.pi * i / (fft_size - 1))) for i in range(fft_size)]
            self._freqs = [i * (sample_rate / fft_size) for i in range(fft_size // 2 + 1)]

    def process(self, mono_samples: object, smoothing: float = 0.35) -> AudioFeatures:
        """Analyze a mono float frame in [-1, 1] and return normalized AudioFeatures."""
        if np is not None:
            arr = np.asarray(mono_samples, dtype=np.float32)
            if arr.size < self.fft_size:
                arr = np.pad(arr, (0, self.fft_size - arr.size))
            else:
                arr = arr[-self.fft_size :]
            spec = np.abs(np.fft.rfft(arr * self._window)) / (self.fft_size * 0.25)
            freqs = self._freqs
            bass_raw = float(spec[(freqs >= 20) & (freqs < 180)].mean() or 0.0)
            mid_raw = float(spec[(freqs >= 180) & (freqs < 2200)].mean() or 0.0)
            treble_raw = float(spec[(freqs >= 2200) & (freqs <= 12000)].mean() or 0.0)
            spec_list = spec.tolist()
        else:
            buf = [float(x) for x in mono_samples]  # type: ignore[union-attr]
            if len(buf) < self.fft_size:
                buf = [0.0] * (self.fft_size - len(buf)) + buf
            else:
                buf = buf[-self.fft_size :]
            windowed = [buf[i] * self._window[i] for i in range(self.fft_size)]
            mags = _fft_radix2(windowed)
            scale = self.fft_size * 0.25
            spec_list = [m / scale for m in mags]
            bass_vals = [spec_list[i] for i, f in enumerate(self._freqs) if 20 <= f < 180]
            mid_vals = [spec_list[i] for i, f in enumerate(self._freqs) if 180 <= f < 2200]
            treble_vals = [spec_list[i] for i, f in enumerate(self._freqs) if 2200 <= f <= 12000]
            bass_raw = sum(bass_vals) / max(1, len(bass_vals))
            mid_raw = sum(mid_vals) / max(1, len(mid_vals))
            treble_raw = sum(treble_vals) / max(1, len(treble_vals))

        # Adaptive AGC so quiet and loud tracks both look expressive
        frame_peak = max(bass_raw * 1.15, mid_raw, treble_raw, 1e-4)
        if frame_peak > self._agc_peak:
            self._agc_peak = 0.7 * self._agc_peak + 0.3 * frame_peak
        else:
            self._agc_peak = max(0.03, 0.992 * self._agc_peak + 0.008 * frame_peak)

        gain = max(0.2, self.sensitivity) / self._agc_peak
        bass = min(1.0, bass_raw * gain)
        mid = min(1.0, mid_raw * gain * 1.25)
        treble = min(1.0, treble_raw * gain * 1.45)

        alpha = max(0.05, min(0.9, 1.0 - smoothing))
        self._smooth_bass = self._smooth_bass * (1 - alpha) + bass * alpha
        self._smooth_mid = self._smooth_mid * (1 - alpha) + mid * alpha
        self._smooth_treble = self._smooth_treble * (1 - alpha) + treble * alpha

        # Beat onset detection on bass energy
        self._bass_avg = self._bass_avg * 0.94 + bass * 0.06
        beat = False
        if self._beat_cooldown > 0:
            self._beat_cooldown -= 1
        elif bass > max(0.32, self._bass_avg * 1.45):
            beat = True
            self._beat_cooldown = 7

        # 32 log-spaced frequency bands (30 Hz .. 12 kHz)
        bands: list[float] = []
        min_f, max_f = 30.0, min(12000.0, self.sample_rate * 0.45)
        for b in range(32):
            f0 = min_f * ((max_f / min_f) ** (b / 32.0))
            f1 = min_f * ((max_f / min_f) ** ((b + 1) / 32.0))
            i0 = max(1, int(f0 * self.fft_size / self.sample_rate))
            i1 = max(i0 + 1, int(f1 * self.fft_size / self.sample_rate))
            i1 = min(len(spec_list), i1)
            val = sum(spec_list[i0:i1]) / max(1, i1 - i0)
            norm = min(1.0, val * gain * (1.0 + b * 0.025))
            self._smooth_bands[b] = self._smooth_bands[b] * (1 - alpha) + norm * alpha
            bands.append(self._smooth_bands[b])

        level = min(1.0, 0.5 * self._smooth_bass + 0.35 * self._smooth_mid + 0.15 * self._smooth_treble)
        return AudioFeatures(
            bass=self._smooth_bass,
            mid=self._smooth_mid,
            treble=self._smooth_treble,
            level=level,
            beat=beat,
            bands=bands,
        )


@dataclass
class AudioDevice:
    index: int
    name: str
    sample_rate: int
    channels: int
    is_loopback: bool = False


class DesktopAudioCapture:
    """Captures desktop audio via WASAPI loopback on Windows (pyaudiowpatch) or sounddevice fallback."""

    def __init__(self) -> None:
        self._pa = None
        self._stream = None
        self._sd_stream = None
        self._queue: queue.Queue[list[float]] = queue.Queue(maxsize=8)
        self._running = False
        self.sample_rate = 48000

    @staticmethod
    def list_devices() -> list[AudioDevice]:
        devices: list[AudioDevice] = []
        if sys.platform == "win32":
            try:
                import pyaudiowpatch as pyaudio  # type: ignore

                with pyaudio.PyAudio() as p:
                    for i in range(p.get_device_count()):
                        info = p.get_device_info_by_index(i)
                        if info.get("isLoopbackDevice", False) or info.get("maxInputChannels", 0) > 0:
                            devices.append(
                                AudioDevice(
                                    index=i,
                                    name=str(info.get("name", f"Device {i}")),
                                    sample_rate=int(info.get("defaultSampleRate", 48000)),
                                    channels=max(1, int(info.get("maxInputChannels", 2))),
                                    is_loopback=bool(info.get("isLoopbackDevice", False)),
                                )
                            )
                return devices
            except Exception:
                pass

        try:
            import sounddevice as sd  # type: ignore

            for idx, info in enumerate(sd.query_devices()):
                if info.get("max_input_channels", 0) > 0:
                    devices.append(
                        AudioDevice(
                            index=idx,
                            name=str(info.get("name", f"Device {idx}")),
                            sample_rate=int(info.get("default_samplerate", 48000)),
                            channels=max(1, int(info.get("max_input_channels", 2))),
                            is_loopback="monitor" in str(info.get("name", "")).lower(),
                        )
                    )
        except Exception:
            pass
        return devices

    @staticmethod
    def default_loopback_device() -> AudioDevice | None:
        if sys.platform == "win32":
            try:
                import pyaudiowpatch as pyaudio  # type: ignore

                with pyaudio.PyAudio() as p:
                    wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
                    default_out = p.get_device_info_by_index(wasapi["defaultOutputDevice"])
                    if not default_out.get("isLoopbackDevice", False):
                        for loopback in p.get_loopback_device_info_generator():
                            if default_out["name"] in loopback["name"]:
                                return AudioDevice(
                                    index=int(loopback["index"]),
                                    name=str(loopback["name"]),
                                    sample_rate=int(loopback["defaultSampleRate"]),
                                    channels=max(1, int(loopback["maxInputChannels"])),
                                    is_loopback=True,
                                )
            except Exception:
                pass
        devs = DesktopAudioCapture.list_devices()
        for d in devs:
            if d.is_loopback:
                return d
        return devs[0] if devs else None

    def start(self, device: AudioDevice | None = None, on_error: Callable[[str], None] | None = None) -> None:
        if self._running:
            return
        dev = device or self.default_loopback_device()
        if dev is None:
            raise RuntimeError("Аудиоустройство не найдено (проверьте pyaudiowpatch / звук Windows).")

        self.sample_rate = dev.sample_rate
        self._running = True

        if sys.platform == "win32":
            try:
                import pyaudiowpatch as pyaudio  # type: ignore

                self._pa = pyaudio.PyAudio()
                channels = max(1, dev.channels)

                def _cb(in_data: bytes, frame_count: int, time_info: object, status: int) -> tuple[None, int]:
                    if not self._running:
                        return (None, pyaudio.paComplete)
                    if np is not None:
                        samples = np.frombuffer(in_data, dtype=np.int16).astype(np.float32) / 32768.0
                        if channels > 1:
                            samples = samples.reshape(-1, channels).mean(axis=1)
                        chunk = samples
                    else:
                        total = len(in_data) // 2
                        ints = struct.unpack(f"<{total}h", in_data)
                        chunk = [
                            sum(ints[i : i + channels]) / (channels * 32768.0)
                            for i in range(0, total, channels)
                        ]
                    if self._queue.full():
                        try:
                            self._queue.get_nowait()
                        except queue.Empty:
                            pass
                    self._queue.put_nowait(chunk)  # type: ignore[arg-type]
                    return (None, pyaudio.paContinue)

                self._stream = self._pa.open(
                    format=pyaudio.paInt16,
                    channels=channels,
                    rate=dev.sample_rate,
                    frames_per_buffer=1024,
                    input=True,
                    input_device_index=dev.index,
                    stream_callback=_cb,
                )
                self._stream.start_stream()
                return
            except Exception as exc:
                self._running = False
                if on_error:
                    on_error(str(exc))
                raise

        import sounddevice as sd  # type: ignore

        def _sd_cb(indata: object, frames: int, time_info: object, status: object) -> None:
            if not self._running:
                return
            if np is not None:
                arr = np.asarray(indata, dtype=np.float32)
                mono = arr.mean(axis=1) if arr.ndim > 1 else arr
            else:
                mono = [float(r[0]) for r in indata]  # type: ignore[index]
            if self._queue.full():
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    pass
            self._queue.put_nowait(mono)  # type: ignore[arg-type]

        self._sd_stream = sd.InputStream(
            device=dev.index,
            channels=min(2, dev.channels),
            samplerate=dev.sample_rate,
            blocksize=1024,
            callback=_sd_cb,
        )
        self._sd_stream.start()

    def read_latest(self) -> object | None:
        latest = None
        while True:
            try:
                latest = self._queue.get_nowait()
            except queue.Empty:
                break
        return latest

    def stop(self) -> None:
        self._running = False
        if self._stream is not None:
            try:
                self._stream.stop_stream()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None
        if self._sd_stream is not None:
            try:
                self._sd_stream.stop()
                self._sd_stream.close()
            except Exception:
                pass
            self._sd_stream = None
