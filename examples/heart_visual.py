"""
Hartslag Visual — GUI monitor
==============================
Toont de hartslag van de Muse S real-time in een grafische monitor:
  • Groot BPM-getal (kleurgecodeerd per zone)
  • Trendpijl (↑ stijgend / → stabiel / ↓ dalend)
  • Historiek-grafiek (laatste 60 metingen)
  • Hartslagzone (RUST / NORMAAL / VERHOOGD / HOOG)

Gebruik: python heart_visual.py
Stop : venster sluiten
"""

import asyncio
import sys
import os
import threading
import queue
from collections import deque

import numpy as np
from scipy.signal import find_peaks, butter, filtfilt, detrend

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Fix Windows Qt/Bleak conflict
try:
    from bleak.backends.winrt.util import allow_sta
    allow_sta()
except (ImportError, AttributeError, OSError):
    pass

import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtWidgets, QtGui

from muse_stream_client import MuseStreamClient
from muse_discovery import find_muse_devices

# --- Instellingen ---
SAMPLE_RATE  = 64    # Muse S PPG Hz
UPDATE_MS    = 100   # display-refresh (ms)

# --- Globale toestand ---
current_hr  = 0.0
hr_history  = deque(maxlen=60)
ppg_buffer  = deque(maxlen=SAMPLE_RATE * 10)   # 10 s ring-buffer
ppg_total   = 0
hr_from_cb  = False
data_queue: queue.Queue = queue.Queue()


# -------------------------------------------------------------------------
# Hulpfunctie: HR berekenen vanuit PPG-buffer
# -------------------------------------------------------------------------
def _compute_hr(buf: deque) -> float:
    if len(buf) < SAMPLE_RATE * 3:
        return 0.0
    sig = np.array(buf, dtype=float)
    sig = detrend(sig)
    nyq = SAMPLE_RATE / 2.0
    b, a = butter(4, [0.5 / nyq, 2.5 / nyq], btype='band')
    sig  = filtfilt(b, a, sig)
    sig  = (sig - sig.mean()) / (sig.std() + 1e-9)
    dist = int(0.4 * SAMPLE_RATE)

    best_hr, best_std = 0.0, float('inf')
    for polarity in (1, -1):
        peaks, _ = find_peaks(polarity * sig, distance=dist, prominence=0.6)
        if len(peaks) < 3:
            continue
        ibis  = np.diff(peaks / SAMPLE_RATE)
        valid = ibis[(ibis > 0.4) & (ibis < 2.0)]
        if len(valid) < 2:
            continue
        hr      = 60.0 / np.mean(valid)
        ibi_std = np.std(valid)
        if 40 < hr < 150 and ibi_std < best_std:
            best_std = ibi_std
            best_hr  = round(hr, 1)
    return best_hr


# -------------------------------------------------------------------------
# Callbacks
# -------------------------------------------------------------------------
def on_ppg(data: dict) -> None:
    global ppg_total
    channels = data.get('channels', {})
    for samples in channels.values():
        if samples:
            ppg_total += len(samples)
            data_queue.put(('ppg', list(samples)))
            break


def on_hr(hr: float) -> None:
    global hr_from_cb
    if hr and hr > 0:
        hr_from_cb = True
        data_queue.put(('hr', hr))


# -------------------------------------------------------------------------
# Stream-thread
# -------------------------------------------------------------------------
async def _stream(device) -> None:
    client = MuseStreamClient(save_raw=False, decode_realtime=True, verbose=False)
    client.on_ppg(on_ppg)
    client.on_heart_rate(on_hr)
    await client.connect_and_stream(device, duration_seconds=0, preset='p22')


# -------------------------------------------------------------------------
# Display-update (QtTimer)
# -------------------------------------------------------------------------
def make_updater(hr_text, zone_text, trend_text, hr_curve, status_text):
    def update():
        global current_hr, hr_from_cb

        for _ in range(20):
            try:
                kind, val = data_queue.get_nowait()
                if kind == 'ppg':
                    ppg_buffer.extend(val)
                elif kind == 'hr':
                    current_hr = val
                    hr_history.append(val)
            except queue.Empty:
                break

        # Lokale HR-berekening als fallback
        if not hr_from_cb and len(ppg_buffer) >= SAMPLE_RATE * 5:
            computed = _compute_hr(ppg_buffer)
            if computed > 0:
                current_hr = computed
                hr_history.append(computed)

        if current_hr > 0:
            hr_text.setText(f"{current_hr:.0f}")

            if current_hr < 60:
                color, zone = '#00BCD4', 'RUST'
            elif current_hr < 100:
                color, zone = '#4CAF50', 'NORMAAL'
            elif current_hr < 140:
                color, zone = '#FFC107', 'VERHOOGD'
            else:
                color, zone = '#F44336', 'HOOG'

            hr_text.setColor(color)
            zone_text.setText(zone)
            zone_text.setColor(color)

            if len(hr_history) > 1:
                x = np.arange(len(hr_history))
                y = np.array(hr_history)
                hr_curve.setData(x, y)

                if len(hr_history) > 10:
                    recent = np.mean(list(hr_history)[-5:])
                    older  = np.mean(list(hr_history)[-10:-5])
                    if recent > older + 2:
                        trend_text.setText('↑')
                        trend_text.setColor('#FF5252')
                    elif recent < older - 2:
                        trend_text.setText('↓')
                        trend_text.setColor('#4CAF50')
                    else:
                        trend_text.setText('→')
                        trend_text.setColor('#FFC107')

        # Status
        if current_hr > 0:
            bron = "apparaat" if hr_from_cb else "lokaal"
            status_text.setText(f"Ontvangen  ({bron})")
            status_text.setColor('#4CAF50')
        elif ppg_total > 0:
            status_text.setText(f"PPG actief: {ppg_total} samples — hartslag berekenen...")
            status_text.setColor('#FFC107')
        else:
            status_text.setText("Verbinden met Muse...")
            status_text.setColor('#9E9E9E')

    return update


# -------------------------------------------------------------------------
# Main
# -------------------------------------------------------------------------
def main() -> None:
    print("=" * 60)
    print("AMused — Hartslag Visual")
    print("=" * 60)

    print("\nZoeken naar Muse-apparaat...")
    devices = asyncio.run(find_muse_devices(timeout=10.0))
    if not devices:
        print("Geen apparaat gevonden!")
        return

    device = devices[0]
    print(f"Gevonden: {device.name}\n")

    app = QtWidgets.QApplication([])

    win = pg.GraphicsLayoutWidget(show=True, title="AMused — Hartslag Monitor")
    win.resize(860, 640)
    win.setBackground('#1e1e1e')

    # Titel
    t = win.addLabel('', row=0, col=0, colspan=3)
    t.setText('<h2 style="color:#E91E63;">♥ HARTSLAG MONITOR ♥</h2>')

    # Groot BPM-getal
    hr_vb   = win.addViewBox(row=1, col=0, colspan=2, rowspan=2)
    hr_text = pg.TextItem(text='--', anchor=(0.5, 0.5))
    hr_text.setFont(QtGui.QFont('Arial', 96, QtGui.QFont.Weight.Bold))
    hr_text.setColor('#E91E63')
    hr_vb.addItem(hr_text)
    hr_text.setPos(0.5, 0.5)

    # BPM-label
    bpm_vb  = win.addViewBox(row=3, col=0, colspan=2)
    bpm_lbl = pg.TextItem(text='BPM', anchor=(0.5, 0))
    bpm_lbl.setFont(QtGui.QFont('Arial', 24))
    bpm_lbl.setColor('#9E9E9E')
    bpm_vb.addItem(bpm_lbl)
    bpm_lbl.setPos(0.5, 0.8)

    # Zone-label
    zone_vb   = win.addViewBox(row=1, col=2)
    zone_text = pg.TextItem(text='---', anchor=(0.5, 0.5))
    zone_text.setFont(QtGui.QFont('Arial', 18, QtGui.QFont.Weight.Bold))
    zone_vb.addItem(zone_text)
    zone_text.setPos(0.5, 0.5)

    # Trendpijl
    trend_vb   = win.addViewBox(row=2, col=2)
    trend_text = pg.TextItem(text='→', anchor=(0.5, 0.5))
    trend_text.setFont(QtGui.QFont('Arial', 48))
    trend_text.setColor('#9E9E9E')
    trend_vb.addItem(trend_text)
    trend_text.setPos(0.5, 0.5)

    # Historiek-grafiek
    hr_plot = win.addPlot(title='Hartslag historiek', row=4, col=0, colspan=3)
    hr_plot.setLabel('left', 'BPM')
    hr_plot.setLabel('bottom', 'Metingen')
    hr_plot.setYRange(40, 160)
    hr_plot.showGrid(y=True, alpha=0.3)
    hr_curve = hr_plot.plot(pen=pg.mkPen(color='#E91E63', width=3))

    hr_plot.addLine(y=60,  pen=pg.mkPen('#00BCD4', width=1, style=QtCore.Qt.PenStyle.DashLine))
    hr_plot.addLine(y=100, pen=pg.mkPen('#FFC107', width=1, style=QtCore.Qt.PenStyle.DashLine))
    hr_plot.addLine(y=140, pen=pg.mkPen('#F44336', width=1, style=QtCore.Qt.PenStyle.DashLine))

    # Status
    status_vb   = win.addViewBox(row=5, col=0, colspan=3)
    status_text = pg.TextItem(text='Verbinden...', anchor=(0.5, 0.5))
    status_text.setFont(QtGui.QFont('Arial', 12))
    status_text.setColor('#9E9E9E')
    status_vb.addItem(status_text)
    status_text.setPos(0.5, 0.5)

    # Timer
    timer = QtCore.QTimer()
    timer.timeout.connect(
        make_updater(hr_text, zone_text, trend_text, hr_curve, status_text)
    )
    timer.start(UPDATE_MS)

    # Stream-thread
    threading.Thread(
        target=lambda: asyncio.run(_stream(device)),
        daemon=True
    ).start()

    print("Hartslag monitor actief — sluit venster om te stoppen\n")
    app.exec()
    print("Klaar.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nGestopt.")
    except Exception as exc:
        print(f"Fout: {exc}")
        import traceback
        traceback.print_exc()
