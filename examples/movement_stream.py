"""
Beweging Stream — console
==========================
Verbindt met een Muse S en drukt real-time IMU-gegevens af in de console:
  • Versnellingsmeter (X, Y, Z in g)
  • Gyroscoop (X, Y, Z in °/s)
  • Bewegingsintensiteit (magnitude + detectie stilstand/beweging/schudden)

Gebruik: python movement_stream.py
Stop : Ctrl+C
"""

import asyncio
import sys
import os
import numpy as np
from collections import deque

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from muse_stream_client import MuseStreamClient
from muse_discovery import find_muse_devices
import muse_calibration as cal

# --- Instellingen ---
STILL_THRESHOLD   = 0.05  # variantiedrempel voor "stilstand"
SHAKE_THRESHOLD   = 0.80  # variantiedrempel voor "schudden"

# --- Buffers / toestand ---
# Muse 2 stuurt acc en gyro als APARTE BLE-pakketten, elk met de andere
# waarde als None.  We bewaren de laatste gyro-meting zodat we die bij
# elke acc-print kunnen tonen.
accel_buf      = deque(maxlen=50)   # laatste ~2 s bij 52 Hz
imu_counter    = 0
_acc_packets   = 0
_last_gyro     = [0.0, 0.0, 0.0]   # meest recente gyro-sample


def _classify(variance: float) -> str:
    if variance < STILL_THRESHOLD:
        return "STIL"
    if variance < SHAKE_THRESHOLD:
        return "BEWEEGT"
    return "SCHUDDEN"


def on_imu(data: dict) -> None:
    global imu_counter, _acc_packets, _last_gyro

    # Muse 2: accel en gyro kunnen elk None zijn
    accel_samples = data.get('accel') or []
    gyro_samples  = data.get('gyro')  or []

    # Pas kalibratie toe (offset/bias-correctie)
    accel_samples = [cal.apply_acc(v)  for v in accel_samples]
    gyro_samples  = [cal.apply_gyro(v) for v in gyro_samples]

    # Bewaar laatste gyro-waarde (komt in apart pakket)
    if gyro_samples:
        _last_gyro = list(gyro_samples[-1][:3])

    if not accel_samples:
        return   # alleen gyro-pakket — al opgeslagen, niets te printen

    for sample in accel_samples:
        if len(sample) >= 3:
            accel_buf.append(sample)

    imu_counter  += len(accel_samples)
    _acc_packets += 1

    # Print elke 4 acc-pakketten (~0.23 s bij 52 Hz x 3 samples)
    if _acc_packets % 4 != 0:
        return

    last_accel = accel_samples[-1]
    ax, ay, az = last_accel[0], last_accel[1], last_accel[2]
    mag = np.sqrt(ax**2 + ay**2 + az**2)
    gx, gy, gz = _last_gyro

    if len(accel_buf) >= 10:
        mags     = [np.sqrt(s[0]**2 + s[1]**2 + s[2]**2) for s in accel_buf]
        variance = float(np.var(mags))
        beweging = _classify(variance)
    else:
        variance = 0.0
        beweging = "..."

    print(
        f"  Accel: X={ax:+6.3f}  Y={ay:+6.3f}  Z={az:+6.3f}  g    "
        f"Mag={mag:.3f}  [{beweging}]"
    )
    print(
        f"  Gyro:  X={gx:+7.2f}  Y={gy:+7.2f}  Z={gz:+7.2f}  °/s  "
        f"var={variance:.4f}"
    )
    print()


async def main() -> None:
    print("=" * 65)
    print("AMused — Beweging Stream (console)")
    print("=" * 65)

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
    client.on_imu(on_imu)

    print("Streaming IMU-data (Ctrl+C om te stoppen)...")
    print("  Drempels: STIL < 0.05, BEWEEGT 0.05–0.80, SCHUDDEN > 0.80")
    if cal.is_calibrated():
        print("  Kalibratie: actief ✓")
    else:
        print("  Kalibratie: geen  (run examples/calibrate.py voor betere nauwkeurigheid)")
    print()

    await client.connect_and_stream(device, duration_seconds=0, preset='p21')


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n\nStream gestopt.")
        print(f"Totaal IMU-samples ontvangen: {imu_counter}")
    except Exception as exc:
        print(f"Fout: {exc}")
