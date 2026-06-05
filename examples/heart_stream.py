"""
Hartslag Stream — console
==========================
Verbindt met een Muse S en drukt real-time hartslag (BPM) af in de console
via PPG (fotoplethysmografie).  Berekent ook een eenvoudige HRV-score.

Gebruik: python heart_stream.py
Stop : Ctrl+C
"""

import asyncio
import sys
import os
import numpy as np
from collections import deque
from scipy.signal import find_peaks, butter, filtfilt, detrend

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from muse_stream_client import MuseStreamClient
from muse_discovery import find_muse_devices

# --- Instellingen ---
SAMPLE_RATE  = 64    # Muse S PPG Hz
MIN_BUF_SECS = 3     # seconden data nodig vóór eerste schatting
PRINT_EVERY  = SAMPLE_RATE * 2   # print elke 2 seconden

# --- Globale toestand ---
ppg_buffer  = deque(maxlen=SAMPLE_RATE * 30)   # 30 s ring-buffer
hr_history  = deque(maxlen=60)
ppg_counter = 0
hr_from_cb  = False   # heeft de callback al een BPM gegeven?


# -------------------------------------------------------------------------
# Hulpfunctie: HR berekenen vanuit PPG-buffer
# -------------------------------------------------------------------------
def _compute_hr(buf: deque) -> float:
    """Bereken hartslag (BPM) via piekdetectie op bandgefiltered PPG-signaal.
    Werkt zowel voor Muse 2 (omgekeerde PPG) als Muse S (normale PPG).
    """
    if len(buf) < SAMPLE_RATE * MIN_BUF_SECS:
        return 0.0

    sig = np.array(buf, dtype=float)
    sig = detrend(sig)
    nyq = SAMPLE_RATE / 2.0
    b, a = butter(4, [0.5 / nyq, 2.5 / nyq], btype='band')
    sig  = filtfilt(b, a, sig)
    sig  = (sig - sig.mean()) / (sig.std() + 1e-9)

    dist     = int(0.4 * SAMPLE_RATE)   # ≥ 0.4 s tussen slagen (max ~150 BPM)
    best_hr  = 0.0
    best_std = float('inf')

    for polarity in (1, -1):            # probeer pieken en dalen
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
    global ppg_counter
    channels = data.get('channels', {})
    for samples in channels.values():
        if samples:
            ppg_buffer.extend(samples)
            ppg_counter += len(samples)
            break   # gebruik eerste kanaal

    # Bereken HR lokaal als callback nog niets heeft gegeven
    if not hr_from_cb and ppg_counter % PRINT_EVERY == 0 and ppg_counter > 0:
        hr = _compute_hr(ppg_buffer)
        if hr > 0:
            _print_hr(hr, bron="lokaal berekend")


def on_hr(hr: float) -> None:
    global hr_from_cb
    if hr and hr > 0:
        hr_from_cb = True
        _print_hr(hr, bron="apparaat")


def _print_hr(hr: float, bron: str = "") -> None:
    hr_history.append(hr)

    if hr < 60:
        zone = "RUST"
    elif hr < 100:
        zone = "NORMAAL"
    elif hr < 140:
        zone = "VERHOOGD"
    else:
        zone = "HOOG"

    hrv = np.std(list(hr_history)) if len(hr_history) >= 3 else 0.0
    hrv_str = f"  HRV: {hrv:.1f}" if hrv > 0 else ""

    print(f"  Hartslag: {hr:5.1f} BPM   [{zone}]{hrv_str}   ({bron})")


# -------------------------------------------------------------------------
# Main
# -------------------------------------------------------------------------
async def main() -> None:
    print("=" * 60)
    print("AMused — Hartslag Stream (console)")
    print("=" * 60)

    print("\nZoeken naar Muse-apparaat...")
    devices = await find_muse_devices(timeout=8.0)

    if not devices:
        print("\nGeen apparaat gevonden. Controleer:")
        print("  • Muse S is ingeschakeld")
        print("  • Bluetooth is actief")
        return

    device = devices[0]
    print(f"Gevonden: {device.name}  ({device.address})\n")

    client = MuseStreamClient(save_raw=False, decode_realtime=True, verbose=False)
    client.on_ppg(on_ppg)
    client.on_heart_rate(on_hr)

    print("Streaming hartslag (Ctrl+C om te stoppen)...")
    print("(Even geduld — eerste schatting na ~5 seconden)\n")

    await client.connect_and_stream(device, duration_seconds=0, preset='p22')


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n\nStream gestopt.")
        if hr_history:
            hrs = list(hr_history)
            print(f"Gemiddelde hartslag  : {np.mean(hrs):.0f} BPM")
            print(f"Min / Max            : {min(hrs):.0f} / {max(hrs):.0f} BPM")
            print(f"HRV (std)            : {np.std(hrs):.1f} BPM")
    except Exception as exc:
        print(f"Fout: {exc}")
