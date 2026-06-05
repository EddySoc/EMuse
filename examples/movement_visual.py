"""
Beweging Visual — GUI
======================
Toont IMU-gegevens van de Muse S real-time in scrollende grafieken:
  Rij 1 : Versnellingsmeter X / Y / Z (g)
  Rij 2 : Gyroscoop X / Y / Z (°/s)
  Rij 3 : Bewegingsmagnitude + statusbalk (STIL / BEWEEGT / SCHUDDEN)

Gebruik: python movement_visual.py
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
import muse_calibration as cal

# --- Instellingen ---
SAMPLE_RATE      = 52     # Muse S IMU Hz (ACC + GYRO)
SCROLL_SECS      = 5      # seconden zichtbaar in scrollende plots
UPDATE_MS        = 50     # display-refresh (ms)
STILL_THRESHOLD  = 0.05
SHAKE_THRESHOLD  = 0.80

SCROLL_SAMPLES = SAMPLE_RATE * SCROLL_SECS


class MovementPlot(pg.GraphicsLayoutWidget):
    """Real-time IMU-visualisatie voor de Muse S."""

    def __init__(self):
        super().__init__()
        calib_label = " [gekalibreerd]" if cal.is_calibrated() else " [niet gekalibreerd]"
        self.setWindowTitle(f'Beweging Monitor — AMused{calib_label}')
        self.resize(1300, 780)
        self.setBackground('#1a1a2e')

        # Data-buffers
        n = SCROLL_SAMPLES
        self.ax = deque([0.0] * n, maxlen=n)
        self.ay = deque([0.0] * n, maxlen=n)
        self.az = deque([0.0] * n, maxlen=n)
        self.gx = deque([0.0] * n, maxlen=n)
        self.gy = deque([0.0] * n, maxlen=n)
        self.gz = deque([0.0] * n, maxlen=n)
        self.mag = deque([0.0] * n, maxlen=n)

        self.data_queue: queue.Queue = queue.Queue()
        self._build_ui()
        self._find_device()

    # ------------------------------------------------------------------
    # UI opbouw
    # ------------------------------------------------------------------
    def _build_ui(self):
        self.addLabel(
            '<h2 style="color:#81C784;">Beweging Monitor (IMU)</h2>',
            row=0, col=0, colspan=1
        )

        x_vals = np.arange(SCROLL_SAMPLES)

        # ── Rij 1: Versnellingsmeter ──────────────────────────────────
        p_accel = self.addPlot(row=1, col=0)
        p_accel.setTitle('<span style="color:#E0E0E0;">Versnellingsmeter (g)</span>')
        p_accel.setLabel('left', 'g')
        p_accel.setYRange(-3, 3)
        p_accel.showGrid(y=True, alpha=0.3)
        p_accel.addLegend(offset=(10, 10))

        self.c_ax = p_accel.plot(x_vals, list(self.ax),
                                 pen=pg.mkPen('#F44336', width=2), name='X')
        self.c_ay = p_accel.plot(x_vals, list(self.ay),
                                 pen=pg.mkPen('#4CAF50', width=2), name='Y')
        self.c_az = p_accel.plot(x_vals, list(self.az),
                                 pen=pg.mkPen('#2196F3', width=2), name='Z')

        # ── Rij 2: Gyroscoop ─────────────────────────────────────────
        p_gyro = self.addPlot(row=2, col=0)
        p_gyro.setTitle('<span style="color:#E0E0E0;">Gyroscoop (°/s)</span>')
        p_gyro.setLabel('left', '°/s')
        p_gyro.setYRange(-300, 300)
        p_gyro.showGrid(y=True, alpha=0.3)
        p_gyro.addLegend(offset=(10, 10))

        self.c_gx = p_gyro.plot(x_vals, list(self.gx),
                                pen=pg.mkPen('#FF9800', width=2), name='X')
        self.c_gy = p_gyro.plot(x_vals, list(self.gy),
                                pen=pg.mkPen('#9C27B0', width=2), name='Y')
        self.c_gz = p_gyro.plot(x_vals, list(self.gz),
                                pen=pg.mkPen('#00BCD4', width=2), name='Z')

        # ── Rij 3: Magnitude + status ────────────────────────────────
        p_mag = self.addPlot(row=3, col=0)
        p_mag.setTitle('<span style="color:#E0E0E0;">Bewegingsmagnitude</span>')
        p_mag.setLabel('left', 'g')
        p_mag.setYRange(0, 4)
        p_mag.showGrid(y=True, alpha=0.3)

        # Drempellijnen
        p_mag.addLine(y=1 + STILL_THRESHOLD,
                      pen=pg.mkPen('#4CAF50', width=1,
                                   style=QtCore.Qt.PenStyle.DashLine))
        p_mag.addLine(y=1 + SHAKE_THRESHOLD,
                      pen=pg.mkPen('#F44336', width=1,
                                   style=QtCore.Qt.PenStyle.DashLine))

        self.c_mag = p_mag.plot(x_vals, list(self.mag),
                                pen=pg.mkPen('#81C784', width=2))

        # Status-label
        self.status = self.addLabel('Zoeken naar Muse-apparaat...', row=4, col=0)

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

                def on_imu(data):
                    # Muse 2 stuurt acc en gyro als aparte pakketten;
                    # elk kan None zijn — gebruik 'or []' als veilige fallback.
                    accel = [cal.apply_acc(v)  for v in (data.get('accel') or [])]
                    gyro  = [cal.apply_gyro(v) for v in (data.get('gyro')  or [])]
                    if accel or gyro:
                        self.data_queue.put(('imu', accel, gyro))

                client.on_imu(on_imu)
                await client.connect_and_stream(device, duration_seconds=0, preset='p21')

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
        changed = False
        for _ in range(40):
            try:
                item = self.data_queue.get_nowait()
            except queue.Empty:
                break

            if item[0] == 'status':
                self.status.setText(item[1])
                continue

            if item[0] != 'imu':
                continue

            _, accel_list, gyro_list = item

            # Acc en gyro komen als aparte pakketten (Muse 2);
            # verwerk ze onafhankelijk van elkaar.
            for a in accel_list:
                if len(a) >= 3:
                    ax, ay, az = a[0], a[1], a[2]
                    self.ax.append(ax)
                    self.ay.append(ay)
                    self.az.append(az)
                    self.mag.append(np.sqrt(ax**2 + ay**2 + az**2))

            for g in gyro_list:
                if len(g) >= 3:
                    self.gx.append(g[0])
                    self.gy.append(g[1])
                    self.gz.append(g[2])

            changed = accel_list or gyro_list

        if not changed:
            return

        x = np.arange(SCROLL_SAMPLES)

        self.c_ax.setData(x, np.array(self.ax))
        self.c_ay.setData(x, np.array(self.ay))
        self.c_az.setData(x, np.array(self.az))
        self.c_gx.setData(x, np.array(self.gx))
        self.c_gy.setData(x, np.array(self.gy))
        self.c_gz.setData(x, np.array(self.gz))
        self.c_mag.setData(x, np.array(self.mag))

        # Status tekst bepalen op basis van magnitude-variantie
        recent_mags = list(self.mag)[-26:]
        if len(recent_mags) >= 5:
            variance = float(np.var(recent_mags))
            if variance < STILL_THRESHOLD:
                status = 'STIL'
            elif variance < SHAKE_THRESHOLD:
                status = 'BEWEEGT'
            else:
                status = 'SCHUDDEN'
            self.status.setText(
                f'Verbonden   |   Status: {status}   |   var={variance:.4f}'
            )

    def closeEvent(self, event):
        if hasattr(self, 'timer'):
            self.timer.stop()
        event.accept()


# -------------------------------------------------------------------------
# Entry-point
# -------------------------------------------------------------------------
if __name__ == '__main__':
    app = QtWidgets.QApplication(sys.argv)
    win = MovementPlot()
    win.show()
    win.start()
    sys.exit(app.exec())
