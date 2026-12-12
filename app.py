"""FlyLight Music Sync — on-demand Windows desktop app for WLED UDP DDP music sync."""

from __future__ import annotations

import json
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from audio_engine import AudioAnalyzer, AudioDevice, AudioFeatures, DesktopAudioCapture
from ddp import DDPSender
from effects import EFFECT_NAMES, PALETTES, EffectRenderer

DEFAULT_WLED_IP = "192.168.1.223"
DEFAULT_LED_COUNT = 355
DEFAULT_CENTER_LED = 197
TARGET_FPS = 60
CONFIG_PATH = Path(__file__).resolve().parent / "config.json"


class MusicSyncApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("FlyLight — Цветомузыка для ПК")
        self.root.geometry("430x610")
        self.root.resizable(False, False)
        self.root.configure(bg="#0b0d12")

        self.running = False
        self._thread: threading.Thread | None = None
        self._capture: DesktopAudioCapture | None = None
        self._sender: DDPSender | None = None
        self._devices: list[AudioDevice] = []
        self._latest_features = AudioFeatures()
        self._saved = self._load_config()

        self._build_ui()
        self._refresh_devices()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _load_config(self) -> dict[str, object]:
        try:
            if CONFIG_PATH.is_file():
                data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
        return {}

    def _save_config(self) -> None:
        data = {
            "ip": self.ip_var.get().strip() or DEFAULT_WLED_IP,
            "leds": self.leds_var.get().strip() or str(DEFAULT_LED_COUNT),
            "center": int(self._cfg["center"]),
            "mode": str(self._cfg["mode"]),
            "pal": str(self._cfg["pal"]),
            "sens": round(float(self._cfg["sens"]), 2),
            "bri": round(float(self._cfg["bri"]), 2),
            "smooth": round(float(self._cfg["smooth"]), 2),
        }
        try:
            CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def _build_ui(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TCombobox", fieldbackground="#1c2230", background="#1c2230", foreground="#f3f6fc")

        pad = {"padx": 16, "pady": 6}

        header = tk.Frame(self.root, bg="#0b0d12")
        header.pack(fill="x", padx=16, pady=(14, 6))
        tk.Label(header, text="FlyLight Цветомузыка", font=("Segoe UI", 16, "bold"), bg="#0b0d12", fg="#f3f6fc").pack(anchor="w")
        tk.Label(
            header,
            text="Запускается по кнопке. После остановки лента вернётся в обычный режим.",
            font=("Segoe UI", 9),
            bg="#0b0d12",
            fg="#8b95a7",
        ).pack(anchor="w")

        self.toggle_btn = tk.Button(
            self.root,
            text="▶  Запустить цветомузыку",
            font=("Segoe UI", 12, "bold"),
            bg="#3b82f6",
            fg="#ffffff",
            activebackground="#2563eb",
            activeforeground="#ffffff",
            relief="flat",
            height=2,
            cursor="hand2",
            command=self._toggle,
        )
        self.toggle_btn.pack(fill="x", padx=16, pady=10)

        # Live meters
        meters = tk.Frame(self.root, bg="#151923", bd=0, highlightthickness=1, highlightbackground="#252c3d")
        meters.pack(fill="x", **pad)
        self.meter_bars: dict[str, tk.Canvas] = {}
        for key, label, color in [("bass", "Бас", "#a855f7"), ("mid", "Середина", "#3b82f6"), ("treble", "Верх", "#22d3ee")]:
            row = tk.Frame(meters, bg="#151923")
            row.pack(fill="x", padx=10, pady=5)
            tk.Label(row, text=label, width=9, anchor="w", bg="#151923", fg="#cbd5e1", font=("Segoe UI", 9)).pack(side="left")
            c = tk.Canvas(row, height=10, bg="#0b0d12", highlightthickness=0)
            c.pack(side="left", fill="x", expand=True)
            c.create_rectangle(0, 0, 0, 10, fill=color, width=0, tags="bar")
            self.meter_bars[key] = c

        # Settings card
        card = tk.Frame(self.root, bg="#151923", highlightthickness=1, highlightbackground="#252c3d")
        card.pack(fill="x", **pad)

        mode_saved = str(self._saved.get("mode", EFFECT_NAMES[0]))
        pal_saved = str(self._saved.get("pal", list(PALETTES.keys())[0]))
        self.ip_var = tk.StringVar(value=str(self._saved.get("ip", DEFAULT_WLED_IP)))
        self.leds_var = tk.StringVar(value=str(self._saved.get("leds", DEFAULT_LED_COUNT)))
        self.center_var = tk.IntVar(value=int(self._saved.get("center", DEFAULT_CENTER_LED)))
        self.mode_var = tk.StringVar(value=mode_saved if mode_saved in EFFECT_NAMES else EFFECT_NAMES[0])
        self.pal_var = tk.StringVar(value=pal_saved if pal_saved in PALETTES else list(PALETTES.keys())[0])
        self.dev_var = tk.StringVar()
        self.sens_var = tk.DoubleVar(value=float(self._saved.get("sens", 1.1)))
        self.bri_var = tk.DoubleVar(value=float(self._saved.get("bri", 1.0)))
        self.smooth_var = tk.DoubleVar(value=float(self._saved.get("smooth", 0.35)))

        # Thread-safe plain-Python snapshot read by background audio/DDP loop
        self._cfg: dict[str, object] = {
            "center": int(self.center_var.get()),
            "mode": self.mode_var.get(),
            "pal": self.pal_var.get(),
            "sens": float(self.sens_var.get()),
            "bri": float(self.bri_var.get()),
            "smooth": float(self.smooth_var.get()),
        }
        self._bind_cfg_trace(self.center_var, "center")
        self._bind_cfg_trace(self.mode_var, "mode")
        self._bind_cfg_trace(self.pal_var, "pal")
        self._bind_cfg_trace(self.sens_var, "sens")
        self._bind_cfg_trace(self.bri_var, "bri")
        self._bind_cfg_trace(self.smooth_var, "smooth")

        self._row_entry(card, "IP контроллера WLED", self.ip_var)
        self._row_entry(card, "Количество диодов", self.leds_var)
        self._row_combo(card, "Режим светомузыки", self.mode_var, EFFECT_NAMES)
        self._row_combo(card, "Палитра цветов", self.pal_var, list(PALETTES.keys()))

        dev_row = tk.Frame(card, bg="#151923")
        dev_row.pack(fill="x", padx=10, pady=5)
        tk.Label(dev_row, text="Источник звука", bg="#151923", fg="#cbd5e1", font=("Segoe UI", 9)).pack(anchor="w")
        self.dev_combo = ttk.Combobox(dev_row, textvariable=self.dev_var, state="readonly")
        self.dev_combo.pack(fill="x", pady=(2, 0))

        self._row_center_scale(card)
        self._row_scale(card, "Чувствительность", self.sens_var, 0.4, 2.5, 0.05)
        self._row_scale(card, "Яркость", self.bri_var, 0.1, 1.0, 0.05)
        self._row_scale(card, "Плавность", self.smooth_var, 0.05, 0.75, 0.05)

        self.status_lbl = tk.Label(self.root, text="Остановлено", bg="#0b0d12", fg="#8b95a7", font=("Segoe UI", 9))
        self.status_lbl.pack(anchor="w", padx=16, pady=(4, 10))

    def _bind_cfg_trace(self, var: tk.Variable, key: str) -> None:
        def _on_write(*_: object) -> None:
            try:
                self._cfg[key] = var.get()
            except tk.TclError:
                pass

        var.trace_add("write", _on_write)

    def _row_entry(self, parent: tk.Frame, label: str, var: tk.StringVar) -> None:
        row = tk.Frame(parent, bg="#151923")
        row.pack(fill="x", padx=10, pady=4)
        tk.Label(row, text=label, width=22, anchor="w", bg="#151923", fg="#cbd5e1", font=("Segoe UI", 9)).pack(side="left")
        tk.Entry(row, textvariable=var, bg="#1c2230", fg="#f3f6fc", insertbackground="#f3f6fc", relief="flat").pack(side="right", fill="x", expand=True)

    def _row_combo(self, parent: tk.Frame, label: str, var: tk.StringVar, values: list[str]) -> None:
        row = tk.Frame(parent, bg="#151923")
        row.pack(fill="x", padx=10, pady=4)
        tk.Label(row, text=label, width=22, anchor="w", bg="#151923", fg="#cbd5e1", font=("Segoe UI", 9)).pack(side="left")
        ttk.Combobox(row, textvariable=var, values=values, state="readonly").pack(side="right", fill="x", expand=True)

    def _row_center_scale(self, parent: tk.Frame) -> None:
        row = tk.Frame(parent, bg="#151923")
        row.pack(fill="x", padx=10, pady=3)
        tk.Label(row, text="Центр линии", width=15, anchor="w", bg="#151923", fg="#cbd5e1", font=("Segoe UI", 9)).pack(side="left")
        val_lbl = tk.Label(row, textvariable=self.center_var, width=4, anchor="e", bg="#151923", fg="#f3f6fc", font=("Segoe UI", 9, "bold"))
        val_lbl.pack(side="right")
        tk.Scale(
            row,
            variable=self.center_var,
            from_=1,
            to=DEFAULT_LED_COUNT - 2,
            resolution=1,
            orient="horizontal",
            showvalue=False,
            bg="#151923",
            fg="#f3f6fc",
            troughcolor="#0b0d12",
            highlightthickness=0,
            bd=0,
        ).pack(side="right", fill="x", expand=True)

    def _row_scale(self, parent: tk.Frame, label: str, var: tk.DoubleVar, frm: float, to: float, res: float) -> None:
        row = tk.Frame(parent, bg="#151923")
        row.pack(fill="x", padx=10, pady=3)
        tk.Label(row, text=label, width=18, anchor="w", bg="#151923", fg="#cbd5e1", font=("Segoe UI", 9)).pack(side="left")
        tk.Scale(
            row,
            variable=var,
            from_=frm,
            to=to,
            resolution=res,
            orient="horizontal",
            showvalue=False,
            bg="#151923",
            fg="#f3f6fc",
            troughcolor="#0b0d12",
            highlightthickness=0,
            bd=0,
        ).pack(side="right", fill="x", expand=True)

    def _refresh_devices(self) -> None:
        self._devices = DesktopAudioCapture.list_devices()
        default = DesktopAudioCapture.default_loopback_device()
        names = [f"{'[Loopback] ' if d.is_loopback else ''}{d.name}" for d in self._devices]
        self.dev_combo["values"] = names
        if default:
            for idx, d in enumerate(self._devices):
                if d.index == default.index:
                    self.dev_combo.current(idx)
                    break
        elif names:
            self.dev_combo.current(0)

    def _toggle(self) -> None:
        if self.running:
            self._stop()
        else:
            self._start()

    def _start(self) -> None:
        ip = self.ip_var.get().strip()
        try:
            led_count = max(1, int(self.leds_var.get().strip()))
        except ValueError:
            messagebox.showerror("Ошибка", "Укажите корректное число диодов.")
            return

        dev_idx = self.dev_combo.current()
        device = self._devices[dev_idx] if 0 <= dev_idx < len(self._devices) else None

        self._capture = DesktopAudioCapture()
        try:
            self._capture.start(device=device)
        except Exception as exc:
            messagebox.showerror("Ошибка аудио", str(exc))
            self._capture = None
            return

        self._save_config()
        self._sender = DDPSender(ip, led_count=led_count)
        self.running = True
        self.toggle_btn.configure(text="⏹  Остановить цветомузыку", bg="#ef4444", activebackground="#dc2626")
        self.status_lbl.configure(text=f"Стрим DDP 60 FPS → {ip}:4048", fg="#22c55e")

        self._thread = threading.Thread(target=self._loop, args=(led_count,), daemon=True)
        self._thread.start()
        self._update_meters()

    def _loop(self, led_count: int) -> None:
        assert self._capture is not None and self._sender is not None
        analyzer = AudioAnalyzer(
            sample_rate=self._capture.sample_rate,
            sensitivity=float(self._cfg["sens"]),
        )
        renderer = EffectRenderer(led_count=led_count)
        interval = 1.0 / TARGET_FPS

        while self.running:
            t0 = time.perf_counter()
            analyzer.sensitivity = float(self._cfg["sens"])
            chunk = self._capture.read_latest()
            if chunk is not None:
                self._latest_features = analyzer.process(chunk, smoothing=float(self._cfg["smooth"]))
            else:
                self._latest_features = AudioFeatures(
                    bass=self._latest_features.bass * 0.9,
                    mid=self._latest_features.mid * 0.9,
                    treble=self._latest_features.treble * 0.9,
                    level=self._latest_features.level * 0.9,
                    beat=False,
                    bands=[b * 0.9 for b in self._latest_features.bands],
                )
            frame = renderer.render(
                mode=str(self._cfg["mode"]),
                palette_name=str(self._cfg["pal"]),
                features=self._latest_features,
                brightness=float(self._cfg["bri"]),
                center_led=int(self._cfg["center"]),
            )
            try:
                self._sender.send_frame(frame)
            except OSError:
                pass
            dt = time.perf_counter() - t0
            if dt < interval:
                time.sleep(interval - dt)

    def _update_meters(self) -> None:
        if not self.running:
            for c in self.meter_bars.values():
                c.coords("bar", 0, 0, 0, 10)
            return
        f = self._latest_features
        vals = {"bass": f.bass, "mid": f.mid, "treble": f.treble}
        for key, c in self.meter_bars.items():
            w = max(1, c.winfo_width())
            c.coords("bar", 0, 0, int(w * min(1.0, vals[key])), 10)
        self.root.after(33, self._update_meters)

    def _stop(self) -> None:
        self.running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        if self._capture:
            self._capture.stop()
            self._capture = None
        if self._sender:
            try:
                self._sender.send_blackout()
            except OSError:
                pass
            self._sender.close()
            self._sender = None
        self._save_config()
        self.toggle_btn.configure(text="▶  Запустить цветомузыку", bg="#3b82f6", activebackground="#2563eb")
        self.status_lbl.configure(text="Остановлено (лента вернётся в обычный режим через ~2.5 сек)", fg="#8b95a7")

    def _on_close(self) -> None:
        self._stop()
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    MusicSyncApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
