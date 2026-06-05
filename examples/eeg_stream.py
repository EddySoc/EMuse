"""
EEG Stream — console
====================
Verbindt met een Muse S en drukt real-time EEG-waarden af in de console.
Toont per kanaal (TP9, AF7, AF8, TP10) de gemiddelde amplitude (µV) en
een ruwe frequentieschatting elke seconde.

Gebruik: python eeg_stream.py
Stop : Ctrl+C
"""

import asyncio
import sys
import os
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from muse_stream_client import MuseStreamClient
from muse_discovery import find_muse_devices

# --- Instellingen ---
SAMPLE_RATE  = 256   # Hz — Muse S EEG
PRINT_EVERY  = 256   # print na elk volledig venster (= 1 seconde)

# --- Buffers per kanaal ---
CHANNELS = ['TP9', 'AF7', 'AF8', 'TP10']
buffers  = {ch: [] for ch in CHANNELS}
counters = {ch: 0  for ch in CHANNELS}


def process_eeg(data: dict) -> None:
    """Callback: verwerkt elk EEG-datapakket."""
    channels = data.get('channels', {})
    for ch in CHANNELS:
        if ch not in channels:
            continue
        samples = channels[ch]
        buffers[ch].extend(samples)
        counters[ch] += len(samples)

        # Print zodra er minstens 128 samples zijn, daarna elk venster
        if len(buffers[ch]) >= min(128, PRINT_EVERY):
            window = np.array(buffers[ch][-PRINT_EVERY:])
            amplitude = np.mean(np.abs(window))
            crossings  = np.sum(np.diff(np.sign(window)) != 0)
            freq_est   = crossings / 2.0  # ruwe nulkruisings-schatting

            print(f"  {ch:>5}: {amplitude:6.1f} µV   ~{freq_est:5.1f} Hz"
                  f"   (totaal: {counters[ch]} samples)")

            # Houd buffer klein
            buffers[ch] = buffers[ch][-PRINT_EVERY:]


async def main() -> None:
    print("=" * 60)
    print("AMused — EEG Stream (console)")
    print("=" * 60)

    print("\nZoeken naar Muse-apparaat...")
    devices = await find_muse_devices(timeout=8.0)

    if not devices:
        print("\nGeen apparaat gevonden. Controleer:")
        print("  • Muse S is ingeschakeld")
        print("  • Bluetooth is actief")
        print("  • Apparaat staat in koppelingsmodus")
        return

    device = devices[0]
    print(f"Gevonden: {device.name}  ({device.address})\n")

    client = MuseStreamClient(
        save_raw=False,
        decode_realtime=True,
        verbose=False
    )
    client.on_eeg(process_eeg)

    print("Streaming EEG-data (Ctrl+C om te stoppen)...\n")
    print(f"  {'Kanaal':>5}   {'Amplitude':>10}   {'Freq.':>8}   Totaal")
    print("  " + "-" * 52)

    await client.connect_and_stream(
        device,
        duration_seconds=0,   # continu — stop met Ctrl+C
        preset='p22'          # EEG + PPG (standaard Muse S preset)
    )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n\nStream gestopt.")
        total = sum(counters.values())
        print(f"Totaal ontvangen samples (alle kanalen): {total}")
    except Exception as exc:
        print(f"Fout: {exc}")
