"""
Example: Oogbewegingen & Knipperdetectie
=========================================
Visualiseert oogbewegingen aan de hand van de frontale EEG-kanalen van de Muse S.

Detecteert:
  - Knipperingen  : grote gelijkzijdige uitslag op AF7 + AF8
  - Links kijken  : AF7 - AF8 < -HEOG_THRESHOLD
  - Rechts kijken : AF7 - AF8 > +HEOG_THRESHOLD
  - Ogen dicht    : alpha-vermogen (8-12 Hz) stijgt boven drempelwaarde
  - Ogen open     : alpha-vermogen daalt terug naar basisniveau

EEG-kanalen van de Muse S (Athena):
  AF7  →  links frontaal   (gevoelig voor horizontale oogbewegingen)
  AF8  →  rechts frontaal  (idem)
  TP9  →  links temporaal  (gebruikt voor alpha-vermogen)
  TP10 →  rechts temporaal (idem)

Scherm-indeling:
  Rij 1 : scrollend tijdsignaal van AF7 (rood) en AF8 (blauw) — knipperingen zichtbaar als pieken
  Rij 2 : HEOG-signaal (AF7 - AF8) — negatief = links, positief = rechts
  Rij 3 : statuslabels  (KNIPPERT / LINKS / RECHTS / OGEN OPEN / OGEN DICHT)
"""

import sys
import time
import asyncio
import threading
import queue
from collections import deque

import numpy as np
import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtGui, QtWidgets

import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Fix Windows Qt/Bleak conflict
try:
    from bleak.backends.winrt.util import allow_sta
    allow_sta()
except (ImportError, AttributeError, OSError):
    pass

from muse_stream_client import MuseStreamClient
from muse_discovery import find_muse_devices

# ---------------------------------------------------------------------------
# Instelbare parameters
# ---------------------------------------------------------------------------
SAMPLE_RATE   = 256      # Hz — Muse S EEG samplefrequentie
SCROLL_SECS   = 3        # seconden zichtbaar in scrollende plots
BUFFER_SECS   = 4        # seconden data vastgehouden voor FFT
UPDATE_MS     = 50       # display-update interval (ms)

BLINK_THRESHOLD    = 60.0   # µV — minimale blink-drempel (ook adaptief op ruisniveau)
BLINK_STD_FACTOR   = 4.0    # drempel = max(BLINK_THRESHOLD, std * BLINK_STD_FACTOR)
HEOG_THRESHOLD     = 15.0   # µV — drempel voor links/rechts detectie (AF7-AF8)
VEOG_THRESHOLD     = 10.0   # µV — drempel voor boven/onder detectie (AF7+AF8)/2
ALPHA_CLOSED_RATIO = 1.20   # factor boven lopend gemiddelde → ogen dicht

SCROLL_SAMPLES = SAMPLE_RATE * SCROLL_SECS
BUFFER_SAMPLES = SAMPLE_RATE * BUFFER_SECS

BLINK_HOLD_SECS    = 0.6   # seconden dat "KNIPPERT" zichtbaar blijft
BLINK_REFRACT_SECS = 0.4   # refractaire periode na knippering (geen nieuwe detectie)
GAZE_HOLD_SECS     = 0.4   # seconden dat richtingslabel zichtbaar blijft

# IIR high-pass filter (fc = 0.5 Hz) voor stabiele DC-verwijdering
# alpha = 1 / (1 + 2*pi*fc/fs)
HP_ALPHA = 1.0 / (1.0 + 2.0 * np.pi * 0.5 / SAMPLE_RATE)  # ≈ 0.988


# ---------------------------------------------------------------------------
# Hulpfuncties
# ---------------------------------------------------------------------------

def bandpower(signal: np.ndarray, fs: int, lo: float, hi: float) -> float:
    """Bereken relatief vermogen in een frequentieband via FFT."""
    if len(signal) < fs // 2:
        return 0.0
    data = signal - signal.mean()
    window = np.hanning(len(data))
    fft_vals = np.abs(np.fft.rfft(data * window)) ** 2
    freqs = np.fft.rfftfreq(len(data), 1 / fs)
    mask = (freqs >= lo) & (freqs <= hi)
    total = fft_vals.sum()
    return float(fft_vals[mask].sum() / total) if total > 0 else 0.0


# ---------------------------------------------------------------------------
# Hoofdvenster
# ---------------------------------------------------------------------------

class EyeMovementDisplay(pg.GraphicsLayoutWidget):
    """Real-time visualisatie van oogbewegingen en knipperingen."""

    def __init__(self):
        super().__init__()

        self.setWindowTitle("Oogbewegingen & Knipperdetectie — Muse S")
        self.resize(1000, 700)
        self.setBackground("#1e1e1e")

        # Ruwe data-buffers (onbewerkt, voor alpha-FFT)
        self.buf_tp9  = deque(maxlen=BUFFER_SAMPLES)
        self.buf_tp10 = deque(maxlen=BUFFER_SAMPLES)

        # Scrollende weergave-arrays (al gefilterd)
        self.scroll_af7  = np.zeros(SCROLL_SAMPLES)
        self.scroll_af8  = np.zeros(SCROLL_SAMPLES)
        self.scroll_heog = np.zeros(SCROLL_SAMPLES)
        self.scroll_veog = np.zeros(SCROLL_SAMPLES)   # (AF7+AF8)/2 — verticaal
        self.x_axis      = np.linspace(-SCROLL_SECS, 0, SCROLL_SAMPLES)

        # IIR high-pass filter state per kanaal
        # Formaat: (vorige_input, vorige_output)
        self._hp = {ch: [0.0, 0.0] for ch in ("AF7", "AF8", "TP9", "TP10")}

        # Alpha-basislijn (bidirectionele EMA)
        self.alpha_baseline   = None
        self.alpha_ema_up   = 0.02   # traag omhoog (sluit ogen → niet meteen volgen)
        self.alpha_ema_down = 0.05   # sneller omlaag (open ogen → snel bijstellen)

        # Status-tijdstempels
        self.blink_until        = 0.0
        self.blink_refract_until = 0.0  # geen nieuwe blink binnen refractaire periode
        self.gaze_until         = 0.0
        self.last_gaze          = ""
        self.veog_until         = 0.0
        self.last_veog          = ""

        self.data_queue = queue.Queue()
        self._update_timer_started = False
        self._init_ui()
        self._find_and_connect()

        # Check-timer moet in de hoofd-thread worden aangemaakt
        self._check_timer = QtCore.QTimer()
        self._check_timer.timeout.connect(self._try_start_timer)
        self._check_timer.start(100)

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------

    def _init_ui(self):
        pen_af7  = pg.mkPen(color="#EF5350", width=1)  # rood
        pen_af8  = pg.mkPen(color="#42A5F5", width=1)  # blauw
        pen_heog = pg.mkPen(color="#FFCA28", width=1)  # geel
        pen_zero = pg.mkPen(color="#555555", width=1, style=QtCore.Qt.PenStyle.DashLine)
        pen_thr  = pg.mkPen(color="#80FFCA28", width=1, style=QtCore.Qt.PenStyle.DotLine)

        # ── Rij 0: titel ──────────────────────────────────────────────
        title = self.addLabel("", row=0, col=0, colspan=2)
        title.setText(
            '<span style="color:#4ECDC4; font-size:18pt; font-weight:bold;">'
            "Oogbewegingen &amp; Knipperdetectie</span>"
        )

        # ── Rij 1: scrollend raw signaal (AF7 + AF8) ──────────────────
        p1 = self.addPlot(row=1, col=0, colspan=2)
        p1.setTitle('<span style="color:#ccc;">Frontale EEG-signalen (AF7 / AF8)</span>')
        p1.setLabel("left", "µV")
        p1.setLabel("bottom", "Tijd (s)")
        p1.setYRange(-80, 80)
        p1.showGrid(x=True, y=True, alpha=0.25)
        p1.addLegend(offset=(10, 5))
        p1.addItem(pg.InfiniteLine(pos=0, angle=0, pen=pen_zero))

        self.curve_af7  = p1.plot(self.x_axis, self.scroll_af7,  pen=pen_af7,  name="AF7 (links)")
        self.curve_af8  = p1.plot(self.x_axis, self.scroll_af8,  pen=pen_af8,  name="AF8 (rechts)")
        self.plot_raw   = p1

        # ── Rij 2: HEOG-signaal (AF7 − AF8) ──────────────────────────
        p2 = self.addPlot(row=2, col=0, colspan=2)
        p2.setTitle('<span style="color:#ccc;">HEOG (AF7 − AF8)  —  links ← 0 → rechts</span>')
        p2.setLabel("left", "µV")
        p2.setLabel("bottom", "Tijd (s)")
        p2.setYRange(-60, 60)
        p2.showGrid(x=True, y=True, alpha=0.25)

        # nul-lijn
        p2.addItem(pg.InfiniteLine(pos=0, angle=0, pen=pen_zero))
        # drempellijnen
        p2.addItem(pg.InfiniteLine(pos= HEOG_THRESHOLD, angle=0, pen=pen_thr))
        p2.addItem(pg.InfiniteLine(pos=-HEOG_THRESHOLD, angle=0, pen=pen_thr))

        # gekleurde achtergrondregio's
        self.rgn_right = pg.LinearRegionItem(
            values=[HEOG_THRESHOLD, 60],
            orientation="horizontal",
            brush=pg.mkBrush(color=(66, 165, 245, 30)),
            movable=False,
        )
        self.rgn_left = pg.LinearRegionItem(
            values=[-60, -HEOG_THRESHOLD],
            orientation="horizontal",
            brush=pg.mkBrush(color=(239, 83, 80, 30)),
            movable=False,
        )
        p2.addItem(self.rgn_right)
        p2.addItem(self.rgn_left)

        self.curve_heog = p2.plot(self.x_axis, self.scroll_heog, pen=pen_heog)
        self.plot_heog  = p2

        # ── Rij 3: statuslabels ───────────────────────────────────────
        status_row = self.addLayout(row=3, col=0, colspan=2)

        def make_status_box(text, color):
            vb = pg.ViewBox()
            vb.setAspectLocked(False)
            item = pg.TextItem(text=text, anchor=(0.5, 0.5), color=color)
            item.setFont(QtGui.QFont("Arial", 28, QtGui.QFont.Weight.Bold))
            vb.addItem(item)
            item.setPos(0.5, 0.5)
            vb.setRange(QtCore.QRectF(0, 0, 1, 1))
            return vb, item

        self.vb_blink,  self.lbl_blink  = make_status_box("·",          "#555555")
        self.vb_gaze,   self.lbl_gaze   = make_status_box("·",          "#555555")
        self.vb_veog,   self.lbl_veog   = make_status_box("·",          "#555555")
        self.vb_eyes,   self.lbl_eyes   = make_status_box("OGEN OPEN",  "#4CAF50")

        status_row.addItem(self.vb_blink,  row=0, col=0)
        status_row.addItem(self.vb_gaze,   row=0, col=1)
        status_row.addItem(self.vb_veog,   row=0, col=2)
        status_row.addItem(self.vb_eyes,   row=0, col=3)

        # ── Rij 4: statusbalk onderaan ────────────────────────────────
        self.status_label = self.addLabel(
            "Muse S zoeken…", row=4, col=0, colspan=2
        )

    # ------------------------------------------------------------------
    # Verbinding
    # ------------------------------------------------------------------

    def _find_and_connect(self):
        def connect_async():
            try:
                devices = asyncio.run(find_muse_devices(timeout=6.0))
                if devices:
                    self.device_address = devices[0]
                    self.data_queue.put(("status", f"Verbonden met {devices[0].name}"))
                    self._start_streaming()
                else:
                    self.data_queue.put(("status", "Geen Muse gevonden — controleer Bluetooth"))
            except Exception as exc:
                self.data_queue.put(("status", f"Fout: {exc}"))

        threading.Thread(target=connect_async, daemon=True).start()

    def _start_streaming(self):
        async def stream():
            client = MuseStreamClient(save_raw=False, decode_realtime=True, verbose=False)

            def on_eeg(data):
                if "channels" in data:
                    self.data_queue.put(("eeg", data["channels"]))

            client.on_eeg(on_eeg)
            await client.connect_and_stream(
                self.device_address,
                duration_seconds=0,
                preset="p1035",
            )

        threading.Thread(
            target=lambda: asyncio.run(stream()), daemon=True
        ).start()
        self.data_queue.put(("start_timer", None))

    def _try_start_timer(self):
        try:
            while True:
                kind, data = self.data_queue.get_nowait()
                if kind == "status":
                    self.status_label.setText(data)
                elif kind == "start_timer" and not self._update_timer_started:
                    self._update_timer_started = True
                    self._check_timer.stop()
                    self._update_timer = QtCore.QTimer()
                    self._update_timer.timeout.connect(self._update)
                    self._update_timer.start(UPDATE_MS)
                    return
        except queue.Empty:
            pass

    # ------------------------------------------------------------------
    # Update-lus
    # ------------------------------------------------------------------

    def _update(self):
        # ── Verwerk inkomende samples door HP-filter ──────────────────
        # Nieuwe gefilterde samples worden hier verzameld
        new_af7, new_af8, new_heog = [], [], []

        for _ in range(80):
            try:
                kind, data = self.data_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "status":
                self.status_label.setText(data)
                continue
            if kind != "eeg":
                continue
            for ch in ("AF7", "AF8", "TP9", "TP10"):
                if ch not in data:
                    continue
                raw = data[ch] if isinstance(data[ch], list) else [data[ch]]
                st = self._hp[ch]
                for x in raw:
                    y = HP_ALPHA * (st[1] + x - st[0])
                    st[0], st[1] = x, y
                    if ch == "AF7":
                        new_af7.append(y)
                    elif ch == "AF8":
                        new_af8.append(y)
                    elif ch in ("TP9", "TP10"):
                        self.buf_tp9.append(x) if ch == "TP9" else self.buf_tp10.append(x)

        # Minimale hoeveelheid nodig voor HEOG
        n_new = min(len(new_af7), len(new_af8))
        if n_new == 0 and np.all(self.scroll_af7 == 0):
            return

        if n_new > 0:
            af7_new   = np.array(new_af7[:n_new])
            af8_new   = np.array(new_af8[:n_new])
            heog_new  = af7_new - af8_new
            veog_new  = 0.5 * (af7_new + af8_new)

            # Schuif scroll-buffers op en voeg nieuwe samples toe
            shift = min(n_new, SCROLL_SAMPLES)
            self.scroll_af7  = np.roll(self.scroll_af7,  -shift)
            self.scroll_af8  = np.roll(self.scroll_af8,  -shift)
            self.scroll_heog = np.roll(self.scroll_heog, -shift)
            self.scroll_veog = np.roll(self.scroll_veog, -shift)
            self.scroll_af7[-shift:]  = af7_new[-shift:]
            self.scroll_af8[-shift:]  = af8_new[-shift:]
            self.scroll_heog[-shift:] = heog_new[-shift:]
            self.scroll_veog[-shift:] = veog_new[-shift:]

        self.curve_af7.setData(self.x_axis, self.scroll_af7)
        self.curve_af8.setData(self.x_axis, self.scroll_af8)
        self.curve_heog.setData(self.x_axis, self.scroll_heog)

        now = time.monotonic()

        # ── Knipperdetectie ───────────────────────────────────────────
        # Adaptieve drempel: hoog genoeg boven het ruisniveau van het signaal
        noise_std    = float(np.std(self.scroll_veog[-SAMPLE_RATE:]))  # 1s ruis
        blink_thresh = max(BLINK_THRESHOLD, noise_std * BLINK_STD_FACTOR)
        blink_win    = 8   # ≈ 30 ms piekvenster
        blink_amp    = float(np.max(np.abs(self.scroll_veog[-blink_win:])))
        blink_detected = (
            blink_amp > blink_thresh
            and now > self.blink_refract_until   # buiten refractaire periode
        )

        # ── HEOG detectie (laatste 300 ms ≈ 75 samples) ───────────────
        heog_win  = min(75, SCROLL_SAMPLES)
        heog_mean = float(np.mean(self.scroll_heog[-heog_win:]))

        # ── VEOG detectie (boven/onder, buiten knipperperiode) ─────────
        # Mediaan over 600 ms — resistent tegen korte pieken (knipperingen)
        veog_win  = min(150, SCROLL_SAMPLES)
        veog_med  = float(np.median(self.scroll_veog[-veog_win:]))
        veog_detected = (
            abs(veog_med) > VEOG_THRESHOLD
            and now > self.blink_refract_until   # ook na knippering even wachten
        )

        # ── Alpha-vermogen (ogen open/dicht) ──────────────────────────
        # Gebruik TP9 én TP10 voor betrouwbaardere meting
        eyes_closed = False
        alpha_ratio_str = ""
        n_tp9  = len(self.buf_tp9)
        n_tp10 = len(self.buf_tp10)
        if n_tp9 >= SAMPLE_RATE or n_tp10 >= SAMPLE_RATE:
            alphas = []
            if n_tp9  >= SAMPLE_RATE:
                alphas.append(bandpower(np.array(self.buf_tp9),  SAMPLE_RATE, 8, 12))
            if n_tp10 >= SAMPLE_RATE:
                alphas.append(bandpower(np.array(self.buf_tp10), SAMPLE_RATE, 8, 12))
            alpha = float(np.mean(alphas))

            if self.alpha_baseline is None:
                self.alpha_baseline = alpha
            else:
                rate = self.alpha_ema_down if alpha < self.alpha_baseline else self.alpha_ema_up
                self.alpha_baseline = (1 - rate) * self.alpha_baseline + rate * alpha

            eyes_closed = alpha > self.alpha_baseline * ALPHA_CLOSED_RATIO
            ratio = alpha / self.alpha_baseline if self.alpha_baseline > 0 else 0
            alpha_ratio_str = f"  |α-ratio: {ratio:.2f} (drempel {ALPHA_CLOSED_RATIO:.2f})"

        # ── UI-labels bijwerken ───────────────────────────────────────

        # Knipperlabel
        if blink_detected:
            self.blink_until         = now + BLINK_HOLD_SECS
            self.blink_refract_until = now + BLINK_HOLD_SECS + BLINK_REFRACT_SECS

        if now < self.blink_until:
            self.lbl_blink.setText("KNIPPERT")
            self.lbl_blink.setColor("#FFCA28")
        else:
            self.lbl_blink.setText("·")
            self.lbl_blink.setColor("#444444")

        # Richting
        if abs(heog_mean) > HEOG_THRESHOLD:
            direction = "← LINKS" if heog_mean < 0 else "RECHTS →"
            self.last_gaze  = direction
            self.gaze_until = now + GAZE_HOLD_SECS

        if now < self.gaze_until:
            color = "#EF5350" if "LINKS" in self.last_gaze else "#42A5F5"
            self.lbl_gaze.setText(self.last_gaze)
            self.lbl_gaze.setColor(color)
        else:
            self.lbl_gaze.setText("·")
            self.lbl_gaze.setColor("#444444")

        # VEOG: boven/onder
        if veog_detected:
            direction_v = "↑ BOVEN" if veog_med > 0 else "↓ ONDER"
            self.last_veog  = direction_v
            self.veog_until = now + GAZE_HOLD_SECS

        if now < self.veog_until:
            color_v = "#CE93D8" if "BOVEN" in self.last_veog else "#80CBC4"
            self.lbl_veog.setText(self.last_veog)
            self.lbl_veog.setColor(color_v)
        else:
            self.lbl_veog.setText("·")
            self.lbl_veog.setColor("#444444")

        # Ogen open/dicht
        if eyes_closed:
            self.lbl_eyes.setText("OGEN DICHT")
            self.lbl_eyes.setColor("#EF5350")
        else:
            self.lbl_eyes.setText("OGEN OPEN")
            self.lbl_eyes.setColor("#4CAF50")

        # Debug: alpha-ratio in statusbalk
        if alpha_ratio_str:
            self.status_label.setText(
                self.status_label.text.split("|α")[0].rstrip() + alpha_ratio_str
            )

    def closeEvent(self, event):
        if hasattr(self, "_update_timer"):
            self._update_timer.stop()
        event.accept()


# ---------------------------------------------------------------------------
# Opstarten
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    app = QtWidgets.QApplication(sys.argv)
    app.setStyle("Fusion")

    palette = QtGui.QPalette()
    palette.setColor(QtGui.QPalette.ColorRole.Window,     QtGui.QColor(30, 30, 30))
    palette.setColor(QtGui.QPalette.ColorRole.WindowText, QtGui.QColor(255, 255, 255))
    app.setPalette(palette)

    window = EyeMovementDisplay()
    window.show()

    sys.exit(app.exec())
