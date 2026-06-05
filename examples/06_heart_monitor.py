"""
Example 14: Simple Heart Rate Monitor
Just displays heart rate - clean and simple

Shows:
- Current heart rate (big and clear)
- Heart rate trend
- Connection status
"""

import asyncio
import sys
import os
import threading
import numpy as np
from collections import deque
from scipy.signal import find_peaks, butter, filtfilt, detrend

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from bleak.backends.winrt.util import allow_sta
    allow_sta()
except (ImportError, AttributeError, OSError):
    pass

import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtWidgets, QtGui

from muse_stream_client import MuseStreamClient
from muse_discovery import find_muse_devices

# Global state
current_hr = 0
hr_history = deque(maxlen=60)  # Last 60 heart rate values
ppg_buffer = deque(maxlen=640)  # 10 seconds at 64 Hz for local HR calc
connected = False
ppg_total = 0          # debug: total PPG samples received
hr_from_callback = False  # did we ever get HR from the stream client?

import queue
data_queue = queue.Queue()

SAMPLE_RATE = 64  # Muse PPG Hz

def _compute_hr_from_buffer(buf):
    """Compute heart rate from a PPG sample buffer. Returns BPM or 0.

    Works for both Muse 2 (inverted PPG: dips = heartbeats) and
    Muse S (normal PPG: peaks = heartbeats) by trying both polarities
    and keeping whichever gives the most regular inter-beat intervals.
    """
    if len(buf) < SAMPLE_RATE * 3:
        return 0
    sig = np.array(buf, dtype=float)
    sig = detrend(sig)
    nyq = SAMPLE_RATE / 2
    # Upper limit 2.5 Hz (150 BPM) to cut second harmonic and noise
    b, a = butter(4, [0.5 / nyq, 2.5 / nyq], btype='band')
    sig = filtfilt(b, a, sig)
    sig = (sig - np.mean(sig)) / (np.std(sig) + 1e-9)
    dist = int(0.4 * SAMPLE_RATE)  # minimum distance = max ~150 BPM

    best_hr = 0
    best_std = float('inf')
    for polarity in (1, -1):  # try peaks, then dips (Muse 2 is inverted)
        peaks, _ = find_peaks(polarity * sig, distance=dist, prominence=0.6)
        if len(peaks) < 3:
            continue
        ibis = np.diff(peaks / SAMPLE_RATE)
        valid = ibis[(ibis > 0.4) & (ibis < 2.0)]  # 30–150 BPM range
        if len(valid) < 2:
            continue
        hr = 60.0 / np.mean(valid)
        if not (40 < hr < 150):
            continue
        ibi_std = np.std(valid)
        if ibi_std < best_std:  # prefer the more regular (= more realistic) result
            best_std = ibi_std
            best_hr = round(hr, 1)
    return best_hr

def process_ppg(data):
    global ppg_total
    channels = data.get('channels', {})
    if channels:
        # Use first available channel (works for Muse 2: PPG1/PPG3,
        # and Muse S: auto-selected by stream client)
        for ch_name, samples in channels.items():
            if len(samples) > 0:
                ppg_total += len(samples)
                data_queue.put(('ppg', list(samples)))
                if ppg_total % 320 == 0:   # print every ~5 s
                    print(f"[PPG] {ppg_total} samples ontvangen (kanaal: {ch_name})")
                break

def process_heart_rate(hr):
    global hr_from_callback
    if hr and hr > 0:
        print(f"[HR] Hartslag via callback: {hr:.0f} BPM")
        hr_from_callback = True
        data_queue.put(('hr', hr))

async def stream_data(device):
    global connected
    
    client = MuseStreamClient(
        save_raw=False,
        decode_realtime=True,
        verbose=True
    )
    
    client.on_ppg(process_ppg)
    client.on_heart_rate(process_heart_rate)
    
    print(f"Connecting to Muse...")
    connected = await client.connect_and_stream(
        device,
        duration_seconds=300,  # 5 minutes
        preset='p22'           # EEG + PPG (geen ACC nodig voor hartslag)
    )
    
    if not connected:
        print("Connection failed")

def update_display():
    """Update the display"""
    global current_hr

    # Process queued data
    for _ in range(20):
        try:
            data_type, data = data_queue.get_nowait()

            if data_type == 'ppg':
                ppg_buffer.extend(data)

            elif data_type == 'hr':
                current_hr = data
                hr_history.append(data)

        except queue.Empty:
            break

    # Fallback: compute HR locally from PPG buffer when callback hasn't fired
    if not hr_from_callback and len(ppg_buffer) >= SAMPLE_RATE * 5:
        computed = _compute_hr_from_buffer(ppg_buffer)
        if computed > 0:
            current_hr = computed
            hr_history.append(computed)
    
    # Update heart rate display
    if current_hr > 0:
        # Update main display
        hr_text.setText(f"{current_hr:.0f}")
        
        # Color based on HR zones
        if current_hr < 60:
            color = '#00BCD4'  # Cyan - Low
            zone = "REST"
        elif current_hr < 100:
            color = '#4CAF50'  # Green - Normal
            zone = "NORMAL"
        elif current_hr < 140:
            color = '#FFC107'  # Amber - Elevated
            zone = "ELEVATED"
        else:
            color = '#F44336'  # Red - High
            zone = "HIGH"
        
        hr_text.setColor(color)
        zone_text.setText(zone)
        zone_text.setColor(color)
        
        # Update graph
        if len(hr_history) > 1:
            x_data = np.arange(len(hr_history))
            y_data = np.array(hr_history)
            hr_curve.setData(x_data, y_data)
            
            # Update trend
            if len(hr_history) > 10:
                recent = np.mean(list(hr_history)[-5:])
                older = np.mean(list(hr_history)[-10:-5])
                
                if recent > older + 2:
                    trend_text.setText("↑")
                    trend_text.setColor('#FF5252')
                elif recent < older - 2:
                    trend_text.setText("↓")
                    trend_text.setColor('#4CAF50')
                else:
                    trend_text.setText("→")
                    trend_text.setColor('#FFC107')
    
    # Update status based on actual data reception
    if current_hr > 0:
        src = "callback" if hr_from_callback else "lokaal berekend"
        status_text.setText(f"Ontvangen  ({src})")
        status_text.setColor('#4CAF50')
    elif ppg_total > 0:
        status_text.setText(f"PPG actief: {ppg_total} samples — hartslag berekenen...")
        status_text.setColor('#FFC107')
    else:
        status_text.setText("Verbinden...")
        status_text.setColor('#9E9E9E')

def main():
    global hr_text, zone_text, trend_text, hr_curve, status_text
    
    print("Heart Rate Monitor")
    print("=" * 60)
    
    # Find device
    print("Searching for Muse device...")
    devices = asyncio.run(find_muse_devices(timeout=10.0))
    if not devices:
        print("No device found!")
        return
    
    device = devices[0]
    print(f"Found: {device.name}\n")
    
    # Create app
    app = QtWidgets.QApplication([])
    
    # Window
    win = pg.GraphicsLayoutWidget(show=True, title="Muse Heart Rate")
    win.resize(800, 600)
    win.setBackground('#1e1e1e')  # Dark background
    
    # Title
    title = win.addLabel("♥ HEART RATE MONITOR ♥", row=0, col=0, colspan=3)
    title.setText("♥ HEART RATE MONITOR ♥", size='16pt', bold=True, color='#E91E63')
    
    # Main heart rate display
    hr_box = win.addViewBox(row=1, col=0, colspan=2, rowspan=2)
    hr_text = pg.TextItem(text="--", anchor=(0.5, 0.5))
    hr_text.setFont(QtGui.QFont('Arial', 96, QtGui.QFont.Weight.Bold))
    hr_text.setColor('#E91E63')
    hr_box.addItem(hr_text)
    hr_text.setPos(0.5, 0.5)
    
    # BPM label
    bpm_box = win.addViewBox(row=3, col=0, colspan=2)
    bpm_text = pg.TextItem(text="BPM", anchor=(0.5, 0))
    bpm_text.setFont(QtGui.QFont('Arial', 24))
    bpm_text.setColor('#9E9E9E')
    bpm_box.addItem(bpm_text)
    bpm_text.setPos(0.5, 0.8)
    
    # Zone indicator
    zone_box = win.addViewBox(row=1, col=2)
    zone_text = pg.TextItem(text="---", anchor=(0.5, 0.5))
    zone_text.setFont(QtGui.QFont('Arial', 18, QtGui.QFont.Weight.Bold))
    zone_box.addItem(zone_text)
    zone_text.setPos(0.5, 0.5)
    
    # Trend arrow
    trend_box = win.addViewBox(row=2, col=2)
    trend_text = pg.TextItem(text="→", anchor=(0.5, 0.5))
    trend_text.setFont(QtGui.QFont('Arial', 48))
    trend_text.setColor('#9E9E9E')
    trend_box.addItem(trend_text)
    trend_text.setPos(0.5, 0.5)
    
    # Heart rate graph
    hr_plot = win.addPlot(title="Heart Rate History", row=4, col=0, colspan=3)
    hr_plot.setLabel('left', 'BPM')
    hr_plot.setLabel('bottom', 'Time')
    hr_plot.setYRange(40, 160)
    hr_plot.showGrid(y=True, alpha=0.3)
    hr_curve = hr_plot.plot(pen=pg.mkPen(color='#E91E63', width=3))
    
    # Add zone lines
    hr_plot.addLine(y=60, pen=pg.mkPen('#00BCD4', width=1, style=QtCore.Qt.PenStyle.DashLine))
    hr_plot.addLine(y=100, pen=pg.mkPen('#FFC107', width=1, style=QtCore.Qt.PenStyle.DashLine))
    hr_plot.addLine(y=140, pen=pg.mkPen('#F44336', width=1, style=QtCore.Qt.PenStyle.DashLine))
    
    # Status bar
    status_box = win.addViewBox(row=5, col=0, colspan=3)
    status_text = pg.TextItem(text="Connecting...", anchor=(0.5, 0.5))
    status_text.setFont(QtGui.QFont('Arial', 12))
    status_box.addItem(status_text)
    status_text.setPos(0.5, 0.5)
    
    # Timer
    timer = QtCore.QTimer()
    timer.timeout.connect(update_display)
    timer.start(100)  # 10 Hz updates
    
    # Start streaming
    stream_thread = threading.Thread(
        target=lambda: asyncio.run(stream_data(device)),
        daemon=True
    )
    stream_thread.start()
    
    print("Monitoring heart rate...")
    print("Close window to stop\n")
    
    app.exec()
    print("\nDone")

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped")
    except Exception as e:
        print(f"Error: {e}")
        import traceback
        traceback.print_exc()