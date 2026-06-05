"""
EEG Visual — frequentiebanden (GUI)
====================================
Toont in real-time de vermogensverdeling per frequentieband voor alle
4 EEG-kanalen van de Muse S als staafdiagrammen.

Frequentiebanden:
  Delta  0.5–4 Hz   (diepe slaap)
  Theta  4–8  Hz    (ontspanning / slaap)
  Alpha  8–12 Hz    (ontspannen wakker, ogen dicht)
  Beta   12–30 Hz   (actief denken, focus)
  Gamma  30–50 Hz   (hoge cognitieve belasting)

Gebruik: python eeg_visual.py
Stop : venster sluiten
"""

import sys
import os
import asyncio
import threading
import queue
from collections import deque

import numpy as np
import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtWidgets

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Fix Windows Qt/Bleak conflict
try:
    from bleak.backends.winrt.util import allow_sta
    allow_sta()
except (ImportError, AttributeError, OSError):
    pass

from muse_stream_client import MuseStreamClient
from muse_discovery import find_muse_devices

# --- Instellingen ---
UPDATE_MS    = 100   # update-interval (ms)
SAMPLE_RATE  = 256   # Muse S EEG Hz
BUFFER_SIZE  = 512   # samples voor FFT (~2 seconden)
SMOOTHING    = 0.85  # smoothingfactor (0–1, hoger = vlotter)

CHANNELS    = ['TP9', 'AF7', 'AF8', 'TP10']
BANDS       = ['Delta\n0.5–4 Hz', 'Theta\n4–8 Hz', 'Alpha\n8–12 Hz',
               'Beta\n12–30 Hz', 'Gamma\n30–50 Hz']
BAND_RANGES = [(0.5, 4), (4, 8), (8, 12), (12, 30), (30, 50)]
BAND_COLORS = ['#9C27B0', '#3F51B5', '#4CAF50', '#FF9800', '#F44336']


class EEGBandPlot(pg.GraphicsLayoutWidget):
    """Real-time EEG-frequentieband visualisatie."""

    def __init__(self):
        super().__init__()
        self.setWindowTitle('EEG Frequentiebanden — AMused')
        self.resize(1400, 820)
        self.setBackground('#1e1e1e')

        # Data-buffers
        self.buffers = {ch: deque(maxlen=BUFFER_SIZE) for ch in CHANNELS}
        self.powers  = {ch: {b: 0.0 for b in BANDS} for ch in CHANNELS}

        self.data_queue: queue.Queue = queue.Queue()
        self._build_ui()
        self._find_device()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _build_ui(self):
        title = self.addLabel('', row=0, col=0, colspan=4)
        title.setText('<h2 style="color:#4ECDC4;">EEG Frequentiebanden (real-time)</h2>')

        self.bar_items: dict[str, list] = {}

        for idx, ch in enumerate(CHANNELS):
            col = idx % 4
            row = (idx // 4) + 1

            plot = self.addPlot(row=row, col=col)
            plot.setTitle(f'<span style="color:#E0E0E0;">{ch}</span>')
            plot.setLabel('left', 'Vermogen (%)')
            plot.setYRange(0, 55)
            plot.showGrid(y=True, alpha=0.3)

            bars = []
            for i, (band, color) in enumerate(zip(BANDS, BAND_COLORS)):
                bar = pg.BarGraphItem(x=[i], height=[0], width=0.8, brush=color)
                plot.addItem(bar)
                bars.append(bar)

            axis = plot.getAxis('bottom')
            axis.setTicks([[(i, b.split('\n')[0]) for i, b in enumerate(BANDS)]])

            self.bar_items[ch] = bars

        self.status = self.addLabel('Zoeken naar Muse-apparaat...', row=3, col=0, colspan=4)

    # ------------------------------------------------------------------
    # Apparaat zoeken / verbinden
    # ------------------------------------------------------------------
    def _find_device(self):
        def _run():
            try:
                devices = asyncio.run(find_muse_devices(timeout=8.0))
                if devices:
                    self.data_queue.put(('status', f'Verbonden met {devices[0].name}'))
                    self._start_stream(devices[0])
                else:
                    self.data_queue.put(('status', 'Geen apparaat gevonden — controleer Bluetooth'))
            except Exception as exc:
                self.data_queue.put(('status', f'Fout: {exc}'))

        threading.Thread(target=_run, daemon=True).start()

    def _start_stream(self, device):
        def _run():
            async def _stream():
                client = MuseStreamClient(save_raw=False, decode_realtime=True, verbose=False)

                def on_eeg(data):
                    if 'channels' in data:
                        self.data_queue.put(('eeg', data['channels']))

                client.on_eeg(on_eeg)
                await client.connect_and_stream(device, duration_seconds=0, preset='p22')

            asyncio.run(_stream())

        threading.Thread(target=_run, daemon=True).start()

    # ------------------------------------------------------------------
    # Timer-update
    # ------------------------------------------------------------------
    def start(self):
        self.timer = QtCore.QTimer()
        self.timer.timeout.connect(self._update)
        self.timer.start(UPDATE_MS)

    def _update(self):
        # Verwerk wachtrij
        for _ in range(60):
            try:
                kind, data = self.data_queue.get_nowait()
            except queue.Empty:
                break

            if kind == 'status':
                self.status.setText(data)
            elif kind == 'eeg':
                for ch in CHANNELS:
                    if ch in data:
                        self.buffers[ch].extend(data[ch])

        # Bereken en toon vermogen
        for ch in CHANNELS:
            buf = self.buffers[ch]
            n = len(buf)
            if n < 128:     # wacht op minimaal 128 samples (~0.5 s)
                continue
            use = min(n, BUFFER_SIZE)

            sig = np.array(list(buf)[-use:])
            sig -= sig.mean()
            sig *= np.hanning(len(sig))

            fft   = np.fft.rfft(sig)
            freqs = np.fft.rfftfreq(use, 1 / SAMPLE_RATE)
            power = np.abs(fft) ** 2

            total = sum(
                np.sum(power[(freqs >= lo) & (freqs < hi)])
                for lo, hi in BAND_RANGES
            ) or 1.0

            for i, (band, (lo, hi)) in enumerate(zip(BANDS, BAND_RANGES)):
                bp  = np.sum(power[(freqs >= lo) & (freqs < hi)]) / total * 100
                old = self.powers[ch][band]
                new = SMOOTHING * old + (1 - SMOOTHING) * bp
                self.powers[ch][band] = new
                self.bar_items[ch][i].setOpts(height=[new])

    def closeEvent(self, event):
        if hasattr(self, 'timer'):
            self.timer.stop()
        event.accept()


if __name__ == '__main__':
    app = QtWidgets.QApplication(sys.argv)
    win = EEGBandPlot()
    win.show()
    win.start()
    sys.exit(app.exec())
