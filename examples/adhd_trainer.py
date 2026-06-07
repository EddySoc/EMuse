"""
adhd_trainer.py — Neurofeedback focus trainer voor kinderen met ADHD

Theta/bèta-protocol (standaard ADHD neurofeedback):
  - Gefocust  = veel bèta (13-30 Hz) en weinig theta (4-8 Hz) → raket stijgt
  - Afgeleid  = veel theta (dagdromen)                         → raket daalt
  - Ster verdienen na 3 seconden boven de focuslijn

Gebruik:
  python examples/adhd_trainer.py

Muse 2 moet aan staan en Bluetooth moet actief zijn.
"""

import asyncio
import json
import tkinter as tk
from tkinter import ttk
import threading
import time
import sys
import os
import random

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from muse_discovery import find_muse_devices
from muse_stream_client import MuseStreamClient
from muse_neurosky_bridge_gui import load_profile, list_profiles, DEFAULT_PROFILE

# ---------------------------------------------------------------------------
# Configuratie
# ---------------------------------------------------------------------------
EEG_FS       = 256    # Muse 2 sample rate (Hz)
BUF_SECS     = 2      # FFT-venster
MIN_SAMP     = 128    # Minimum samples voor FFT
FOCUS_THRESH = 55     # Focus % voor beloning (0-100)
REWARD_SECS  = 3.0    # Seconden boven drempel voor een ster
UPDATE_MS    = 150    # Animatie-interval (ms)
COMPUTE_SECS = 0.5    # EEG-berekenings-interval (seconden)

# Aanmoedigingsteksten per focusniveau
MESSAGES = [
    (0,  30, "Adem diep in... 💭"),
    (30, 50, "Bijna! Concentreer je... 🎯"),
    (50, 65, "Goed bezig! 👍"),
    (65, 80, "Super gefocust! 🌟"),
    (80, 101, "GEWELDIG!! 🚀⭐"),
]

# ---------------------------------------------------------------------------
# EEG berekeningen
# ---------------------------------------------------------------------------
def _band_power(samples: list, fs: int, lo: float, hi: float) -> float:
    n = len(samples)
    if n < 32:
        return 0.001
    arr   = np.array(samples, dtype=float)
    arr  -= arr.mean()
    freqs = np.fft.rfftfreq(n, d=1.0 / fs)
    psd   = (np.abs(np.fft.rfft(arr)) ** 2) / n
    mask  = (freqs >= lo) & (freqs < hi)
    return float(np.mean(psd[mask])) if mask.any() else 0.001


def compute_focus(eeg_buf: dict) -> tuple:
    """
    Berekent focuspercentage (0–100) via theta/bèta-protocol.
    Geeft (focus_pct, theta, beta) terug.
    Gebruikt het frontale kanaal met de meeste data (bij voorkeur AF7/AF8).
    """
    best_ch, best_n = None, 0
    for ch in ('AF7', 'AF8', 'TP9', 'TP10'):
        n = len(eeg_buf.get(ch, []))
        if n > best_n:
            best_n, best_ch = n, ch
    if not best_ch or best_n < MIN_SAMP:
        return 50.0, 0.0, 0.0
    samp  = eeg_buf[best_ch]
    theta = _band_power(samp, EEG_FS, 4,  8)
    beta  = _band_power(samp, EEG_FS, 13, 30)
    focus = beta / (theta + beta) * 100.0
    return max(0.0, min(100.0, focus)), theta, beta

# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------
class FocusTrainer:
    """Tkinter venster met raket-animatie en score."""

    def __init__(self, root: tk.Tk, shared: dict, lock: threading.Lock):
        self.root    = root
        self.shared  = shared
        self.lock    = lock
        self.running = True

        # Weergavestatus (smooth)
        self.focus_disp = 50.0
        self.rocket_y   = 300.0      # pixel-y op canvas (60=top, 320=bodem)
        self.score      = 0
        self.focus_hist: list = []
        self.star_anims: list = []   # [[x, y, grootte, alpha], ...]
        self.reward_since       = None  # tijdstip >= drempel

        # Vaste achtergrondsterren (herhaaldelijke seed)
        rng = random.Random(42)
        self.bg_stars = [
            (rng.randint(5, 455), rng.randint(5, 355), rng.uniform(0.5, 2.0))
            for _ in range(50)
        ]

        self._build_ui()
        self._poll()

    # ------------------------------------------------------------------
    # UI opbouw
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        self.root.title("Focus Trainer 🚀")
        self.root.configure(bg="#07071e")
        self.root.geometry("480x720")
        self.root.resizable(False, False)

        # Header
        hdr = tk.Frame(self.root, bg="#07071e")
        hdr.pack(fill='x', padx=15, pady=(12, 0))
        tk.Label(hdr, text="🚀 Focus Trainer",
                 font=("Arial", 20, "bold"),
                 fg="white", bg="#07071e").pack(side='left')
        self.lbl_timer = tk.Label(hdr, text="⏱ 0:00",
                                   font=("Arial", 14),
                                   fg="#aaaaff", bg="#07071e")
        self.lbl_timer.pack(side='right')

        # Score
        self.lbl_score = tk.Label(self.root, text="⭐ 0 sterren",
                                   font=("Arial", 15, "bold"),
                                   fg="#ffee55", bg="#07071e")
        self.lbl_score.pack(pady=(4, 0))

        # Status (verbindingsinformatie)
        self.lbl_status = tk.Label(self.root, text="Opstarten...",
                                    font=("Arial", 11),
                                    fg="#888888", bg="#07071e")
        self.lbl_status.pack()

        # Canvas: raket-animatie
        self.canvas = tk.Canvas(self.root, width=460, height=360,
                                 bg="#07071e", highlightthickness=0)
        self.canvas.pack(padx=10, pady=4)

        # Focusbalk
        bar_frame = tk.Frame(self.root, bg="#0d0d30")
        bar_frame.pack(fill='x', padx=20, pady=(0, 3))
        self.bar_canvas = tk.Canvas(bar_frame, height=38,
                                     bg="#0d0d30", highlightthickness=0)
        self.bar_canvas.pack(fill='x')

        # Aanmoedigingstekst
        self.lbl_msg = tk.Label(self.root, text="",
                                 font=("Arial", 13, "bold"),
                                 fg="#ffee55", bg="#07071e")
        self.lbl_msg.pack(pady=(2, 0))

        # Geschiedenis (60 seconden)
        self.hist_canvas = tk.Canvas(self.root, width=460, height=70,
                                      bg="#0b0b28", highlightthickness=1,
                                      highlightbackground="#223366")
        self.hist_canvas.pack(padx=10, pady=(2, 4))

        # Aandacht en meditatie balken
        meter_frame = tk.Frame(self.root, bg="#07071e")
        meter_frame.pack(fill='x', padx=20, pady=(2, 8))
        self._attn_var = tk.IntVar(value=0)
        self._medi_var = tk.IntVar(value=0)
        for label, var in [("Aandacht", self._attn_var), ("Meditatie", self._medi_var)]:
            row = tk.Frame(meter_frame, bg="#07071e")
            row.pack(fill='x', pady=2)
            tk.Label(row, text=label, width=9, anchor='w',
                     fg="#cccccc", bg="#07071e",
                     font=("Arial", 10)).pack(side='left')
            ttk.Progressbar(row, variable=var, maximum=99, length=300).pack(side='left', padx=(4, 6))
            tk.Label(row, textvariable=var, width=3,
                     fg="#aaddff", bg="#07071e",
                     font=("Arial", 10, "bold")).pack(side='left')

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _lerp(a: float, b: float, t: float) -> float:
        return a + (b - a) * t

    @staticmethod
    def _focus_color(pct: float) -> str:
        """Rood (0%) → geel (50%) → groen (100%)."""
        t = max(0.0, min(1.0, pct / 100.0))
        if t < 0.5:
            r, g, b = 220, int(220 * t * 2), 0
        else:
            r, g, b = int(220 * (1 - (t - 0.5) * 2)), 200, 0
        return f"#{r:02x}{g:02x}{b:02x}"

    # ------------------------------------------------------------------
    # Canvas tekenen
    # ------------------------------------------------------------------
    def _draw_all(self) -> None:
        c = self.canvas
        c.delete('all')

        # Achtergrond
        c.create_rectangle(0, 0, 460, 360, fill="#050518", outline="")

        # Sterrenachtergrond
        for sx, sy, sr in self.bg_stars:
            br = int(100 + 80 * min(1.0, sr / 2.0))
            col = f"#{br:02x}{br:02x}{br:02x}"
            c.create_oval(sx - sr, sy - sr, sx + sr, sy + sr, fill=col, outline="")

        # Aarde onderaan
        c.create_arc(-100, 280, 560, 610,
                      start=0, extent=180,
                      fill="#1a5c28", outline="#0d4018", style='chord')
        # Atmosfeer
        c.create_arc(-130, 260, 590, 630,
                      start=8, extent=164,
                      fill="", outline="#3366ff", width=4, style='arc')

        # Drempellijn
        thresh_y = 360 - (FOCUS_THRESH / 100.0) * 300
        c.create_line(0, thresh_y, 460, thresh_y,
                       fill="#ffffff", dash=(5, 8), width=1)
        c.create_text(432, thresh_y - 9, text="doel",
                       fill="#888888", font=("Arial", 8))

        # Ster-beloningsanimaties
        for star in self.star_anims:
            alpha, sz = star[3], int(star[2] * star[3])
            if sz >= 6:
                bv = int(255 * alpha)
                c.create_text(star[0], star[1], text="⭐",
                               font=("Arial", sz),
                               fill=f"#{bv:02x}{min(238, bv):02x}00")

        # Raket
        rx, ry = 230, int(self.rocket_y)
        self._draw_rocket(c, rx, ry)

        # Focus-halo rond raket
        fc      = self._focus_color(self.focus_disp)
        hsize   = 38 + int(self.focus_disp / 12)
        c.create_oval(rx - hsize, ry - hsize - 10,
                       rx + hsize, ry + hsize + 10,
                       outline=fc, width=3)

    def _draw_rocket(self, c, cx: int, cy: int) -> None:
        s = 18  # schaal-eenheid

        # Raketlichaam
        c.create_polygon(
            cx - s*0.45, cy + s*1.4,
            cx + s*0.45, cy + s*1.4,
            cx + s*0.35, cy - s*0.4,
            cx - s*0.35, cy - s*0.4,
            fill="#ccccee", outline="#8888bb", width=1
        )
        # Neus (rood)
        c.create_polygon(
            cx - s*0.35, cy - s*0.4,
            cx + s*0.35, cy - s*0.4,
            cx,           cy - s*2.2,
            fill="#ff3333", outline="#cc1111"
        )
        # Linker vleugel
        c.create_polygon(
            cx - s*0.45, cy + s*1.4,
            cx - s*1.1,  cy + s*2.0,
            cx - s*0.45, cy + s*0.5,
            fill="#8888bb", outline=""
        )
        # Rechter vleugel
        c.create_polygon(
            cx + s*0.45, cy + s*1.4,
            cx + s*1.1,  cy + s*2.0,
            cx + s*0.45, cy + s*0.5,
            fill="#8888bb", outline=""
        )
        # Raam
        c.create_oval(cx - s*0.22, cy - s*0.15,
                       cx + s*0.22, cy + s*0.38,
                       fill="#aaddff", outline="#6699cc", width=1)

        # Vlam (flickert bij verbonden)
        if self.shared.get('connected', False):
            fl = random.uniform(0.75, 1.15)
            c.create_polygon(
                cx - s*0.35, cy + s*1.4,
                cx + s*0.35, cy + s*1.4,
                cx,           cy + s*(1.4 + 2.2 * fl),
                fill="#ff6600", outline=""
            )
            c.create_polygon(
                cx - s*0.18, cy + s*1.4,
                cx + s*0.18, cy + s*1.4,
                cx,           cy + s*(1.4 + 1.5 * fl),
                fill="#ffcc00", outline=""
            )

    def _draw_bar(self) -> None:
        bc = self.bar_canvas
        bc.delete('all')
        w      = bc.winfo_width() or 440
        filled = int(w * self.focus_disp / 100)
        bc.create_rectangle(0, 0, w, 38, fill="#0d0d30", outline="")
        if filled > 2:
            bc.create_rectangle(2, 2, filled, 36,
                                  fill=self._focus_color(self.focus_disp),
                                  outline="")
        # Drempelmarkering
        tx = int(w * FOCUS_THRESH / 100)
        bc.create_line(tx, 0, tx, 38, fill="#ffffff", width=2, dash=(4, 3))
        bc.create_text(w // 2, 19,
                        text=f"FOCUS  {self.focus_disp:.0f}%",
                        fill="white", font=("Arial", 13, "bold"))

    def _draw_history(self) -> None:
        hc = self.hist_canvas
        hc.delete('all')
        w, h = hc.winfo_width() or 460, 70
        n    = len(self.focus_hist)
        if n < 2:
            hc.create_text(w // 2, h // 2,
                            text="Geschiedenis wordt bijgehouden...",
                            fill="#334466", font=("Arial", 10))
            return
        # Drempellijn
        ty = h - (FOCUS_THRESH / 100.0) * h
        hc.create_line(0, ty, w, ty, fill="#445577", dash=(3, 4), width=1)
        # Balken
        bw = max(1.0, w / n)
        for i, val in enumerate(self.focus_hist):
            x0 = i * bw
            x1 = x0 + bw - 1
            bar_h = (val / 100.0) * h
            hc.create_rectangle(x0, h - bar_h, x1, h,
                                  fill=self._focus_color(val), outline="")
        hc.create_text(5, 5, text="Geschiedenis (60 s)", anchor='nw',
                        fill="#445566", font=("Arial", 8))

    # ------------------------------------------------------------------
    # Polling loop (vanuit tkinter main thread via root.after)
    # ------------------------------------------------------------------
    def _poll(self) -> None:
        if not self.running:
            return

        with self.lock:
            focus     = self.shared.get('focus', 50.0)
            connected = self.shared.get('connected', False)
            status    = self.shared.get('status', '')
            elapsed   = self.shared.get('elapsed', 0)

        # Smooth focus naar weergavewaarde
        self.focus_disp = self._lerp(self.focus_disp, focus, 0.12)

        # Raket-positie: focus=0% → y=320 (vlak boven aarde), focus=100% → y=60 (ruimte)
        target_y    = 320 - (self.focus_disp / 100.0) * 260
        self.rocket_y = self._lerp(self.rocket_y, target_y, 0.08)

        # Status
        self.lbl_status.config(text=status,
                                fg="#44ff88" if connected else "#888888")

        # Timer
        m, s = divmod(elapsed, 60)
        self.lbl_timer.config(text=f"⏱ {m}:{s:02d}")

        # Sterren verdienen
        now = time.time()
        if focus >= FOCUS_THRESH:
            if self.reward_since is None:
                self.reward_since = now
            elif now - self.reward_since >= REWARD_SECS:
                self.score += 1
                self.reward_since = now
                self.star_anims.append([
                    random.randint(40, 420),
                    random.randint(40, 280),
                    random.randint(20, 34),
                    1.0,
                ])
                s_word = "ster" if self.score == 1 else "sterren"
                self.lbl_score.config(text=f"⭐ {self.score} {s_word}")
        else:
            self.reward_since = None

        # Ster-animaties vervagen
        self.star_anims = [
            [s[0], s[1], s[2], max(0.0, s[3] - 0.018)]
            for s in self.star_anims
        ]
        self.star_anims = [s for s in self.star_anims if s[3] > 0]

        # Aanmoedigingstekst
        msg = ""
        for lo, hi, text in MESSAGES:
            if lo <= focus < hi:
                msg = text
                break
        self.lbl_msg.config(text=msg)

        # Geschiedenis (max 60 seconden bij 1 meting per seconde)
        self.focus_hist.append(focus)
        if len(self.focus_hist) > 60:
            self.focus_hist.pop(0)

        # Meters bijwerken
        with self.lock:
            self._attn_var.set(self.shared.get('attention', 0))
            self._medi_var.set(self.shared.get('meditation', 0))

        # Tekenen
        self._draw_all()
        self._draw_bar()
        self._draw_history()

        self.root.after(UPDATE_MS, self._poll)

    def stop(self) -> None:
        self.running = False

# ---------------------------------------------------------------------------
# Async BLE loop (draait in achtergrond-thread)
# ---------------------------------------------------------------------------
async def run_trainer(shared: dict, lock: threading.Lock,
                       stop_evt: threading.Event) -> None:
    eeg_buf = {ch: [] for ch in ['TP9', 'AF7', 'AF8', 'TP10']}

    def on_eeg(data: dict) -> None:
        for ch, samp in (data.get('channels') or {}).items():
            if ch in eeg_buf and samp:
                eeg_buf[ch].extend(samp)
                cap = EEG_FS * BUF_SECS * 3
                if len(eeg_buf[ch]) > cap:
                    eeg_buf[ch] = eeg_buf[ch][-cap:]

    # Gebruik het opgeslagen MAC-adres uit het actieve profiel (indien beschikbaar).
    # Op Windows is directe verbinding via MAC veel betrouwbaarder dan opnieuw scannen
    # na een BLE-disconnect, omdat de Windows BLE-stack de scan-cache traag bijwerkt.
    _saved_mac  = ""
    _saved_name = ""
    try:
        _profiles = list_profiles()
        if _profiles:
            _prof = load_profile(_profiles[0])
            _saved_mac  = _prof.get("last_device", "").strip()
            _saved_name = _prof.get("name", "Muse").strip()
    except Exception:
        pass
    if _saved_mac:
        os.environ["MUSE_ADDRESS"] = _saved_mac
        os.environ["MUSE_NAME"]    = _saved_name
    else:
        os.environ.pop("MUSE_ADDRESS", None)
        os.environ.pop("MUSE_NAME",    None)

    # Probeer tot 4 keer de Muse 2 te vinden; na bridge-disconnect
    # heeft de Muse 2 enkele seconden nodig om weer te adverteren.
    devices = []
    for attempt in range(4):
        with lock:
            shared['status'] = f"Zoeken naar Muse 2… (poging {attempt + 1}/4)"
        devices = await find_muse_devices(timeout=12.0)
        if devices:
            break
        if attempt < 3:
            with lock:
                shared['status'] = f"Niet gevonden — wachten en opnieuw proberen…"
            await asyncio.sleep(6.0)

    # Na mislukken: verwijder env-var zodat volgende poging opnieuw scant
    os.environ.pop("MUSE_ADDRESS", None)
    os.environ.pop("MUSE_NAME",    None)

    if not devices:
        with lock:
            shared['status'] = "Geen Muse gevonden na 4 pogingen. Zet het apparaat aan."
        return

    device = devices[0]
    with lock:
        shared['status'] = f"Verbinden met {device.name}..."

    client = MuseStreamClient(save_raw=False, decode_realtime=False, verbose=False)
    addr   = getattr(device, 'address', str(device))
    client.on_eeg(on_eeg)

    # Geef de Windows BLE-stack even tijd na de scan
    await asyncio.sleep(2.0)

    stream_task = asyncio.create_task(
        client.connect_and_stream(addr, duration_seconds=0, preset='p21')
    )

    for _ in range(300):  # max 15 s
        if client.is_streaming:
            break
        if stream_task.done():  # taak gecrasht — toon de werkelijke fout
            exc = stream_task.exception()
            with lock:
                shared['status'] = f"Verbindingsfout: {exc}"
            return
        await asyncio.sleep(0.05)

    if not client.is_streaming:
        stream_task.cancel()
        try:
            await stream_task
        except (asyncio.CancelledError, Exception):
            pass
        with lock:
            shared['status'] = "Verbinding mislukt — zet Muse 2 dichter bij de PC."
        return

    with lock:
        shared['status'] = f"Verbonden! Zet de hoofdband op."
        shared['connected'] = True

    start_time = time.time()
    try:
        while not stop_evt.is_set():
            await asyncio.sleep(COMPUTE_SECS)
            focus, theta, beta = compute_focus(eeg_buf)
            elapsed = int(time.time() - start_time)
            # Aandacht en meditatie (zelfde formule als de bridge)
            samp = None
            for ch in ('AF7', 'AF8', 'TP9', 'TP10'):
                if len(eeg_buf.get(ch, [])) >= MIN_SAMP:
                    samp = eeg_buf[ch]
                    break
            if samp is not None:
                alpha      = _band_power(samp, EEG_FS, 8, 13)
                profile    = shared.get('profile', {})
                attn_sc    = float(profile.get('attention_scale',  1.0))
                medi_sc    = float(profile.get('meditation_scale', 1.0))
                calib      = profile.get('calibration', {})
                base_alpha = float(calib.get('baseline_alpha', 0.0))
                base_theta = float(calib.get('baseline_theta', 0.0))
                base_beta  = float(calib.get('baseline_beta',  0.0))
                if base_alpha > 0 and base_theta > 0 and base_beta > 0:
                    a = alpha / base_alpha
                    t = theta / base_theta
                    b = beta  / base_beta
                    attention  = int(min(99, max(1, b / (t + b) * 100 * attn_sc)))
                    meditation = int(min(99, max(1, a / (a + b) * 100 * medi_sc)))
                else:
                    attention  = int(min(99, max(1, beta  / (theta + beta)  * 100 * attn_sc)))
                    meditation = int(min(99, max(1, alpha / (alpha + beta)  * 100 * medi_sc)))
            else:
                attention, meditation = 0, 0
            with lock:
                shared['focus']      = focus
                shared['elapsed']    = elapsed
                shared['attention']  = attention
                shared['meditation'] = meditation
    except asyncio.CancelledError:
        pass
    finally:
        stream_task.cancel()
        try:
            await stream_task
        except (asyncio.CancelledError, Exception):
            pass
        with lock:
            shared['connected'] = False
            shared['status']    = "Verbinding verbroken."


async def run_trainer_tcp(shared: dict,
                          lock: threading.Lock,
                          stop_evt: threading.Event,
                          host: str,
                          port: int) -> None:
    """Lees eSense-data via de lokale bridge TCP-stream."""
    start_time = time.time()

    while not stop_evt.is_set():
        with lock:
            shared['status'] = f"Bridge TCP verbinden met {host}:{port}..."

        reader = None
        writer = None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port),
                timeout=8.0,
            )

            with lock:
                shared['connected'] = True
                shared['status'] = "Verbonden via bridge (TCP)."

            buffer = ""
            while not stop_evt.is_set():
                chunk = await asyncio.wait_for(reader.read(4096), timeout=4.0)
                if not chunk:
                    raise ConnectionError("bridge TCP verbinding gesloten")

                buffer += chunk.decode("utf-8", errors="ignore")
                while "\r" in buffer:
                    line, buffer = buffer.split("\r", 1)
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        payload = json.loads(line)
                    except Exception:
                        continue

                    es = payload.get('eSense') or {}
                    attn = int(es.get('attention', 0) or 0)
                    medi = int(es.get('meditation', 0) or 0)
                    poor = int(payload.get('poorSignalLevel', 200) or 200)
                    elapsed = int(time.time() - start_time)

                    if poor >= 130:
                        status = "Verbonden via bridge (TCP) — zet de hoofdband op."
                    else:
                        status = "Verbonden via bridge (TCP)."

                    with lock:
                        shared['focus'] = float(attn)
                        shared['elapsed'] = elapsed
                        shared['attention'] = attn
                        shared['meditation'] = medi
                        shared['status'] = status
                        shared['connected'] = True

        except (asyncio.TimeoutError, ConnectionError, OSError):
            with lock:
                shared['connected'] = False
                shared['status'] = "Bridge TCP niet bereikbaar — opnieuw proberen..."
            await asyncio.sleep(1.5)
        finally:
            if writer is not None:
                try:
                    writer.close()
                    await writer.wait_closed()
                except Exception:
                    pass

    with lock:
        shared['connected'] = False
        shared['status'] = "Verbinding verbroken."

# ---------------------------------------------------------------------------
# Hoofdprogramma
# ---------------------------------------------------------------------------
def main() -> None:
    # Profielnaam via commandoregel: python adhd_trainer.py "Eddy"
    _profiles = list_profiles()
    if len(sys.argv) > 1:
        arg_name = sys.argv[1]
        if arg_name in _profiles:
            _profile_name = arg_name
        else:
            print(f"Profiel '{arg_name}' niet gevonden. Beschikbare profielen: {', '.join(_profiles) or '(geen)'}")
            print("Standaard profiel wordt gebruikt.")
            _profile_name = _profiles[0] if _profiles else None
    else:
        _profile_name = _profiles[0] if _profiles else None

    _profile = load_profile(_profile_name) if _profile_name else dict(DEFAULT_PROFILE)
    print(f"Profiel geladen: {_profile.get('name', _profile_name or 'Standaard')}")

    shared   = {
        'focus': 50.0, 'connected': False,
        'status': 'Opstarten...', 'elapsed': 0,
        'attention': 0, 'meditation': 0,
        'profile': _profile,
    }
    lock     = threading.Lock()
    stop_evt = threading.Event()

    root    = tk.Tk()
    trainer = FocusTrainer(root, shared, lock)

    conn_mode = os.environ.get("AMUSED_CONN", "ble").strip().lower()
    tcp_host  = os.environ.get("AMUSED_TCP_HOST", "127.0.0.1").strip() or "127.0.0.1"
    try:
        tcp_port = int(os.environ.get("AMUSED_TCP_PORT", "13854"))
    except Exception:
        tcp_port = 13854

    def run_async() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        if conn_mode == "tcp":
            loop.run_until_complete(run_trainer_tcp(shared, lock, stop_evt, tcp_host, tcp_port))
        else:
            loop.run_until_complete(run_trainer(shared, lock, stop_evt))
        loop.close()

    async_thread = threading.Thread(target=run_async, daemon=True)
    async_thread.start()

    def on_close() -> None:
        trainer.stop()
        stop_evt.set()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
