"""
IMU Diagnose — Muse 2
=====================
Test direct of de Muse 2 versnellingsmeter- en gyroscoop-data stuurt.
Luistert op ALLE 273e-karakteristieken om te zien waar data vandaan komt.

Start: python examples/test_imu_raw.py
"""
import asyncio
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bleak import BleakClient
from muse_discovery import find_muse_devices
import muse2_protocol as proto2

CTRL_UUID = "273e0001-4c4d-454d-96be-f03bac821358"

counts = defaultdict(int)


def make_handler(uuid_short):
    def handler(sender, data):
        counts[uuid_short] += 1
        n = counts[uuid_short]
        if n <= 3:
            print(f"  {uuid_short}: pakket #{n}  len={len(data)}  hex={data[:8].hex()}")
        elif n == 4:
            print(f"  {uuid_short}: ... (meer pakketten)")
    return handler


async def main():
    print("=" * 60)
    print("Muse 2 — Volledige IMU Diagnose")
    print("=" * 60)

    print("\nZoeken naar Muse-apparaat...")
    devices = await find_muse_devices(timeout=8.0)
    if not devices:
        print("Geen apparaat gevonden.")
        return

    device = devices[0]
    print(f"Gevonden: {device.name}  ({device.address})")
    ble_target = getattr(device, "ble_device", None) or device.address

    async with BleakClient(ble_target) as client:
        print("Verbonden!\n")

        available = {str(c.uuid) for s in client.services for c in s.characteristics}

        print("Abonneren op alle 273e-karakteristieken...")
        for uuid in sorted(u for u in available if "273e" in u):
            if uuid == CTRL_UUID:
                continue
            short = uuid.split("-")[0][-4:]
            try:
                await client.start_notify(uuid, make_handler(short))
                print(f"  OK: {uuid}")
            except Exception as e:
                print(f"  SKIP: {uuid}  ({e})")

        for preset in ["p21", "p23"]:
            print(f"\n--- Preset {preset} ---")
            for desc, cmd, delay in proto2.get_init_sequence(preset):
                print(f"  {desc}")
                try:
                    await client.write_gatt_char(CTRL_UUID, cmd, response=True)
                except Exception:
                    await client.write_gatt_char(CTRL_UUID, cmd, response=False)
                await asyncio.sleep(delay)

            print("Wachten 8 seconden op data...")
            counts.clear()
            await asyncio.sleep(8)

            LABELS = {
                "0003": "EEG-TP9", "0004": "EEG-AF7", "0005": "EEG-AF8",
                "0006": "EEG-TP10", "0007": "EEG-AUX",
                "0008": "PPG1", "0009": "PPG2",
                "000a": "ACC", "000b": "Battery", "000c": "???",
                "000d": "GYRO", "000e": "PPG3", "000f": "PPG4",
                "0010": "PPG5", "0011": "???",
            }
            print(f"\nResultaten na preset {preset}:")
            if not counts:
                print("  Geen data op enige karakteristiek!")
            for uuid_short, n in sorted(counts.items()):
                label = LABELS.get(uuid_short, "?")
                print(f"  273e{uuid_short}  ({label}): {n} pakketten")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nGestopt.")
