"""
mindwave_bridge.py — Muse 2 → MindWave-brug (TCP + optioneel COM-poort)

Uitvoer op twee manieren:
  1. TCP localhost:13854  — ThinkGear Connector JSON  (de meeste apps)
  2. Virtuele COM-poort  — ThinkGear binair protocol  (apps die COM-poort vereisen)

Gebruik:
  python examples/mindwave_bridge.py
  python examples/mindwave_bridge.py --com COM11

Voor COM-poort ondersteuning heb je een virtueel COM-poortpaar nodig:
  Download de gesigneerde versie (werkt op Windows 10/11 zonder extra instellingen):
    https://sourceforge.net/projects/com0com/files/com0com/2.2.2.0/com0com-2.2.2.0-x64-fre-signed.zip
  Pak het zip-bestand uit en voer setup.exe uit als beheerder.
  Open daarna "Setup Command Prompt" (als beheerder) en typ:
    install PortName=COM10 PortName=COM11
  Start de bridge met:  --com COM10
  Wijs in je app COM11 aan als hoofdband-poort
"""

import argparse
import asyncio
import json
import time
import sys
import os

import numpy as np

try:
    import serial
    HAS_SERIAL = True
except ImportError:
    HAS_SERIAL = False

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from muse_discovery import find_muse_devices
from muse_stream_client import MuseStreamClient

# ---------------------------------------------------------------------------
# Configuratie
# ---------------------------------------------------------------------------
EEG_FS   = 256       # Muse 2 sample rate (Hz)
BUF_SECS = 2         # FFT-venster
TCP_HOST = "127.0.0.1"
TCP_PORT = 13854     # Standaard ThinkGear Connector poort

# ThinkGear heeft 8 banden (naam, lo Hz, hi Hz)
BANDS = [
    ('delta',     1,  4),
    ('theta',     4,  8),
    ('lowAlpha',  8, 10),
    ('highAlpha',10, 13),
    ('lowBeta',  13, 20),
    ('highBeta', 20, 30),
    ('lowGamma', 30, 41),
    ('midGamma', 41, 50),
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


def compute_tgc_payload(eeg_buf: dict) -> dict:
    """
    Berekent ThinkGear Connector JSON vanuit Muse 2 EEG-data.
    Geeft leeg dict terug als er nog niet genoeg data is.
    """
    samp = None
    for ch in ('AF7', 'AF8', 'TP9', 'TP10'):
        data = eeg_buf.get(ch, [])
        if len(data) >= EEG_FS:
            samp = data[-EEG_FS * BUF_SECS:]
            break
    if samp is None:
        return {}

    # Acht bandvermogens (schaal naar ThinkGear-bereik ~0–200000)
    eeg_power = {}
    for name, lo, hi in BANDS:
        eeg_power[name] = int(_band_power(samp, EEG_FS, lo, hi) * 5000)

    theta = _band_power(samp, EEG_FS, 4,  8)
    beta  = _band_power(samp, EEG_FS, 13, 30)
    alpha = _band_power(samp, EEG_FS, 8,  13)

    # Attention:  hoge bèta t.o.v. theta = gefocust
    attention  = int(min(99, max(1, beta  / (theta + beta)  * 130)))
    # Meditation: hoge alfa t.o.v. bèta  = ontspannen
    meditation = int(min(99, max(1, alpha / (alpha + beta)  * 130)))

    return {
        "poorSignalLevel": 0,
        "eSense": {
            "attention":  attention,
            "meditation": meditation,
        },
        "eegPower": eeg_power,
        "blinkStrength": 0,
    }

# ---------------------------------------------------------------------------
# ThinkGear binair protocol (voor COM-poort / serieel)
# Specificatie: ThinkGear Serial Stream Protocol v2.3
# ---------------------------------------------------------------------------
def _thinkgear_packet(entries: list) -> bytes:
    """
    Bouwt een ThinkGear binair pakket:
      0xAA 0xAA [PLENGTH] [PAYLOAD...] [CHKSUM]
    entries = [(code, waarde_bytes), ...]
    Codes < 0x80: vaste lengte (1 byte waarde)
    Codes >= 0x80: variabele lengte (1 byte lengte + data)
    """
    payload = bytearray()
    for code, value in entries:
        payload.append(code)
        if code >= 0x80:
            payload.append(len(value))
        payload.extend(value)
    checksum = (~sum(payload)) & 0xFF
    return bytes([0xAA, 0xAA, len(payload)]) + bytes(payload) + bytes([checksum])


def build_serial_packet(attention: int, meditation: int, eeg_power: dict) -> bytes:
    """ThinkGear pakket met POOR_SIGNAL, ATTENTION, MEDITATION en EEG_POWER."""
    band_order = [
        'delta', 'theta', 'lowAlpha', 'highAlpha',
        'lowBeta', 'highBeta', 'lowGamma', 'midGamma',
    ]
    eeg_bytes = bytearray()
    for band in band_order:
        val = min(0xFFFFFF, max(0, eeg_power.get(band, 0)))
        eeg_bytes += bytes([(val >> 16) & 0xFF, (val >> 8) & 0xFF, val & 0xFF])

    return _thinkgear_packet([
        (0x02, bytes([0x00])),          # POOR_SIGNAL = 0 (goed signaal)
        (0x04, bytes([attention])),      # ATTENTION eSense
        (0x05, bytes([meditation])),     # MEDITATION eSense
        (0x83, bytes(eeg_bytes)),       # EEG_POWER (8 × 3 bytes)
    ])


# ---------------------------------------------------------------------------
# TCP server (ThinkGear Connector protocol)
# Elke verbonden app krijgt JSON-regels gestuurd, 1× per seconde.
# ---------------------------------------------------------------------------
_tcp_clients: set = set()
_last_event: str = ""  # laatste verbindings-event voor tabelkolom


async def run_bridge(com_port_name: str | None = None) -> None:
    """Hoofdfunctie: Muse 2 verbinden + TGC server starten."""
    eeg_buf     = {ch: [] for ch in ['TP9', 'AF7', 'AF8', 'TP10']}
    payload_ref = {}   # Gedeeld dict: run_bridge schrijft, handle_client leest

    def on_eeg(data: dict) -> None:
        for ch, samp in (data.get('channels') or {}).items():
            if ch in eeg_buf and samp:
                eeg_buf[ch].extend(samp)
                cap = EEG_FS * BUF_SECS * 2
                if len(eeg_buf[ch]) > cap:
                    eeg_buf[ch] = eeg_buf[ch][-cap:]

    async def handle_client(reader, writer) -> None:
        addr = writer.get_extra_info('peername')
        global _last_event
        _last_event = f"verbonden  :{addr[1]}"
        _tcp_clients.add(writer)
        try:
            while True:
                if payload_ref:
                    line = json.dumps(payload_ref) + "\r"
                    writer.write(line.encode())
                    try:
                        await writer.drain()
                    except (ConnectionResetError, BrokenPipeError):
                        break
                await asyncio.sleep(1.0)
        except asyncio.CancelledError:
            pass
        finally:
            _tcp_clients.discard(writer)
            try:
                writer.close()
            except Exception:
                pass
            _last_event = f"verbroken  :{addr[1]}"

    # ------------------------------------------------------------------
    # Muse 2 zoeken en verbinden
    # ------------------------------------------------------------------
    print("Zoeken naar Muse 2...")
    devices = await find_muse_devices(timeout=10.0)
    if not devices:
        print("Geen apparaat gevonden. Zet Muse 2 aan en probeer opnieuw.")
        return

    device = devices[0]
    print(f"Gevonden: {device.name}  ({device.address})")

    client = MuseStreamClient(save_raw=False, decode_realtime=False, verbose=False)
    addr   = getattr(device, 'address', str(device))
    client.on_eeg(on_eeg)

    # Geef de Windows BLE-stack even tijd na de scan
    print("Verbinden...")
    await asyncio.sleep(2.0)

    stream_task = asyncio.create_task(
        client.connect_and_stream(addr, duration_seconds=0, preset='p21')
    )

    for _ in range(300):  # max 15 s
        if client.is_streaming:
            break
        if stream_task.done():  # taak gecrasht — toon de werkelijke fout
            exc = stream_task.exception()
            print(f"Verbindingsfout: {exc}")
            return
        await asyncio.sleep(0.05)

    if not client.is_streaming:
        stream_task.cancel()
        try:
            await stream_task
        except (asyncio.CancelledError, Exception):
            pass
        print("Verbinding mislukt — zet Muse 2 dichter bij de PC en probeer opnieuw.")
        return

    print(f"Verbonden met {device.name}!\n")

    # ------------------------------------------------------------------
    # Optioneel: virtuele COM-poort openen (ThinkGear binair protocol)
    # ------------------------------------------------------------------
    com_port = None
    if com_port_name:
        if not HAS_SERIAL:
            print("pyserial niet gevonden — COM-poort niet beschikbaar.")
            print("Installeer met:  pip install pyserial\n")
        else:
            try:
                com_port = serial.Serial(
                    com_port_name, baudrate=57600,
                    bytesize=serial.EIGHTBITS,
                    parity=serial.PARITY_NONE,
                    stopbits=serial.STOPBITS_ONE,
                    timeout=0,
                    write_timeout=0,   # nooit blokkeren; gooit SerialTimeoutException
                )
                print(f"COM-poort open : {com_port_name}  (57600 baud, ThinkGear binair)")
                print(f"Wijs in je app de ANDERE poort van het paar aan als hoofdband.")
            except Exception as exc:
                print(f"COM-poort {com_port_name} niet beschikbaar: {exc}")
                print("Controleer of com0com geïnstalleerd is en de poort bestaat.\n")

    # ------------------------------------------------------------------
    # TCP server starten
    # ------------------------------------------------------------------
    server = await asyncio.start_server(handle_client, TCP_HOST, TCP_PORT)
    print(f"\nThinkGear Connector actief op  {TCP_HOST}:{TCP_PORT}  (JSON)")
    if com_port:
        print(f"ThinkGear binair protocol op   {com_port_name}  (serieel)")
    print("Start nu je MindWave-app of -spelletje.")
    print("Druk Ctrl+C om te stoppen.\n")
    print(f"  {'Aandacht':>10}  {'Meditatie':>10}  {'TCP-apps':>9}  {(com_port_name or 'COM'):>5}  {'Status':<20}")
    print("  " + "─" * 64)

    try:
        while True:
            await asyncio.sleep(1.0)
            try:
                payload = compute_tgc_payload(eeg_buf)
            except Exception as exc:
                payload = {}
            if payload:
                payload_ref.update(payload)
                attn = payload['eSense']['attention']
                medi = payload['eSense']['meditation']
                n_cl = len(_tcp_clients)
                com_ok = ""
                if com_port and com_port.is_open:
                    try:
                        pkt = build_serial_packet(attn, medi, payload.get('eegPower', {}))
                        loop = asyncio.get_event_loop()
                        await loop.run_in_executor(None, com_port.write, pkt)
                        com_ok = "OK"
                    except Exception:
                        com_ok = "ERR"
                print(f"\r  {attn:>10}  {medi:>10}  {n_cl:>9}  {com_ok:>5}  {_last_event:<20}",
                      end="", flush=True)
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        print(f"\n[Fout]: {exc}")
    finally:
        print("\nAfsluiten...")
        if com_port and com_port.is_open:
            com_port.close()
        server.close()
        try:
            await server.wait_closed()
        except Exception:
            pass
        stream_task.cancel()
        try:
            await stream_task
        except (asyncio.CancelledError, Exception):
            pass


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Muse 2 → MindWave-brug (TCP + optioneel COM-poort)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Voorbeelden:\n"
            "  Alleen TCP (standaard):\n"
            "    python mindwave_bridge.py\n"
            "  Met virtuele COM-poort:\n"
            "    python mindwave_bridge.py --com COM10\n\n"
            "COM-poort instellen (eenmalig):\n"
            "  1. Download com0com gesigneerd (werkt op Win10/11):\n"
            "       https://sourceforge.net/projects/com0com/files/com0com/2.2.2.0/\n"
            "       Bestand: com0com-2.2.2.0-x64-fre-signed.zip\n"
            "  2. Pak uit en voer setup.exe uit als beheerder\n"
            "  3. Open 'Setup Command Prompt' als beheerder en typ:\n"
            "       install PortName=COM10 PortName=COM11\n"
            "  4. Start bridge met --com COM10\n"
            "  5. Wijs COM11 aan in je MindWave-app\n"
        ),
    )
    parser.add_argument(
        "--com", default=None, metavar="COMx",
        help="Schrijf ThinkGear binair protocol naar deze COM-poort (bijv. COM10)",
    )
    args = parser.parse_args()

    try:
        asyncio.run(run_bridge(com_port_name=args.com))
    except KeyboardInterrupt:
        print("\nBridge gestopt.")


if __name__ == "__main__":
    main()
