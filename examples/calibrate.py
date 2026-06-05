"""
Kalibratie — Muse 2
====================
Voert twee kalibraties uit en slaat het resultaat op:

  Stap 1 — IMU          : gyroscoop-bias en versnellingsmeter-offset (6 seconden)
  Stap 2 — EEG basislijn: persoonlijke alfa-rustbasislijn (30 seconden)
  Stap 3 — Biofeedback  : knipper, oogbeweging links/rechts, kaakspanning

Resultaat: muse_calibration.json (naast dit script)

Gebruik: python examples/calibrate.py
"""
import asyncio
import os
import sys
import json
import winsound
from datetime import datetime
from collections import deque

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from muse_stream_client import MuseStreamClient
from muse_discovery import find_muse_devices
import muse_calibration as cal

# ---------------------------------------------------------------------------
# Constanten
# ---------------------------------------------------------------------------
IMU_SECONDS      = 6     # Stilstand-meetduur voor IMU
EEG_SECONDS      = 30    # Rustduur voor EEG basislijn
EEG_RATE         = 256   # Hz
BLINK_REST_SECS  = 3
BLINK_ACT_SECS   = 8
EYE_REST_SECS    = 3
EYE_ACT_SECS     = 9
JAW_REST_SECS    = 3
JAW_ACT_SECS     = 9
BANDS = {
    'delta': (1,   4),
    'theta': (4,   8),
    'alpha': (8,  13),
    'beta':  (13, 30),
    'gamma': (30, 45),
}

# ---------------------------------------------------------------------------
# Geluid-helper
# ---------------------------------------------------------------------------

def _beep(freq: int = 880, duration_ms: int = 300) -> None:
    """Speelt een sinus-piep via de audiokaart (WAV in geheugen, geen PC-speaker nodig)."""
    import io, wave, struct, math
    sample_rate = 44100
    n_samples   = int(sample_rate * duration_ms / 1000)
    fade_len    = min(n_samples, sample_rate // 50)   # 20 ms fade-in/out
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_samples):
            env    = min(i, n_samples - 1 - i, fade_len) / max(fade_len, 1)
            sample = int(32767 * env * math.sin(2 * math.pi * freq * i / sample_rate))
            frames += struct.pack('<h', sample)
        wf.writeframes(bytes(frames))
    try:
        winsound.PlaySound(buf.getvalue(), winsound.SND_MEMORY)
    except Exception:
        try:
            winsound.Beep(freq, duration_ms)
        except Exception:
            pass

# ---------------------------------------------------------------------------
# EEG hulpfuncties
# ---------------------------------------------------------------------------

def _band_power(samples: list, fs: int = EEG_RATE) -> dict:
    """Berekent spectrale vermogensinhoud per EEG-band (µV²)."""
    n = len(samples)
    if n < fs // 2:
        return {b: 0.0 for b in BANDS}
    arr   = np.array(samples, dtype=float)
    arr  -= arr.mean()                         # verwijder DC-offset
    freqs = np.fft.rfftfreq(n, d=1.0 / fs)
    psd   = (np.abs(np.fft.rfft(arr)) ** 2) / n
    result = {}
    for band, (lo, hi) in BANDS.items():
        mask = (freqs >= lo) & (freqs < hi)
        result[band] = float(np.mean(psd[mask])) if mask.any() else 0.0
    return result


def _emg_power(samples: list, fs: int = EEG_RATE, lo: int = 30, hi: int = 100) -> float:
    """Berekent EMG-vermogen in het 30-100 Hz bereik (µV²)."""
    n = len(samples)
    if n < fs // 2:
        return 0.0
    arr   = np.array(samples, dtype=float)
    arr  -= arr.mean()
    freqs = np.fft.rfftfreq(n, d=1.0 / fs)
    psd   = (np.abs(np.fft.rfft(arr)) ** 2) / n
    mask  = (freqs >= lo) & (freqs < hi)
    return float(np.mean(psd[mask])) if mask.any() else 0.0


def _progress_bar(done: int, total: int, width: int = 30) -> str:
    filled = int(width * done / total)
    return f"[{'█' * filled}{'░' * (width - filled)}] {done}/{total}s"

# ---------------------------------------------------------------------------
# Stap 1 — IMU-kalibratie
# ---------------------------------------------------------------------------

async def _run_imu_calibration(client: MuseStreamClient) -> dict:
    acc_samples:  list = []
    gyro_samples: list = []

    def on_imu(data: dict) -> None:
        for v in (data.get('accel') or []):
            if len(v) >= 3:
                acc_samples.append(v[:3])
        for g in (data.get('gyro') or []):
            if len(g) >= 3:
                gyro_samples.append(g[:3])

    client.on_imu(on_imu)
    print(f"  Meting bezig ({IMU_SECONDS} s)...", flush=True)
    await asyncio.sleep(IMU_SECONDS)
    client.on_imu(None)

    n_acc  = len(acc_samples)
    n_gyro = len(gyro_samples)

    if n_acc < 20:
        print(f"  ✗ Te weinig ACC-data ({n_acc} samples). Probeer opnieuw.")
        return {}

    acc  = np.array(acc_samples)
    gyro = np.array(gyro_samples) if n_gyro >= 20 else np.zeros((1, 3))

    # ACC-offset: verwachte rustwaarden = [0, 0, 1g]
    acc_offset = [
        float(acc[:, 0].mean()),
        float(acc[:, 1].mean()),
        float(acc[:, 2].mean() - 1.0),
    ]
    # Gyro-bias: verwachte rustwaarden = [0, 0, 0] °/s
    gyro_bias = [
        float(gyro[:, 0].mean()),
        float(gyro[:, 1].mean()),
        float(gyro[:, 2].mean()),
    ]

    print(f"  ACC offset : X={acc_offset[0]:+.4f}  Y={acc_offset[1]:+.4f}  Z={acc_offset[2]:+.4f}  g")
    print(f"  Gyro bias  : X={gyro_bias[0]:+.2f}  Y={gyro_bias[1]:+.2f}  Z={gyro_bias[2]:+.2f}  °/s")
    print(f"  Samples    : ACC={n_acc}, GYRO={n_gyro}")

    return {
        'acc_offset': acc_offset,
        'gyro_bias':  gyro_bias,
        'samples':    n_acc,
    }

# ---------------------------------------------------------------------------
# Stap 2 — EEG basislijn
# ---------------------------------------------------------------------------

async def _run_eeg_calibration(client: MuseStreamClient) -> dict:
    eeg_buf: dict = {ch: [] for ch in ['TP9', 'AF7', 'AF8', 'TP10']}
    received: list = [0]

    def on_eeg(data: dict) -> None:
        for ch, samples in (data.get('channels') or {}).items():
            if ch in eeg_buf and samples:
                eeg_buf[ch].extend(samples)
        received[0] += 1
        # Voortgangsindicator elke ~256 pakketten (~1 s)
        elapsed = len(eeg_buf.get('TP9', [])) // EEG_RATE
        if received[0] % 22 == 0 and elapsed <= EEG_SECONDS:
            bar = _progress_bar(min(elapsed, EEG_SECONDS), EEG_SECONDS)
            print(f"\r  {bar}", end="", flush=True)

    client.on_eeg(on_eeg)
    await asyncio.sleep(EEG_SECONDS)
    client.on_eeg(None)
    print()  # nieuwe regel na voortgangsbalk

    baseline: dict = {}
    for ch, samples in eeg_buf.items():
        min_samples = EEG_RATE * 5  # minstens 5 seconden
        if len(samples) >= min_samples:
            baseline[ch] = _band_power(samples)
            alpha = baseline[ch].get('alpha', 0)
            print(f"  {ch}: alfa={alpha:.2f} µV²  ({len(samples)//EEG_RATE}s)")
        else:
            print(f"  {ch}: ✗ te weinig data ({len(samples)} samples)")

    return {'baseline_band_power': baseline} if baseline else {}

# ---------------------------------------------------------------------------
# Stap 3 — Biofeedback: knipper / oogbeweging / kaakspanning
# ---------------------------------------------------------------------------

async def _collect_phased_eeg(client: MuseStreamClient, rest_secs: int, action_secs: int,
                               channels: list, action_prompt) -> tuple:
    """
    Neemt EEG op via een al-verbonden client, in rust-fase dan actie-fase.
    Piepen markeren start-rust, start-actie (dubbel) en einde (lang).
    Geeft (rest_buf, action_buf) terug; elk {ch: [samples]}.
    """
    rest_buf   = {ch: [] for ch in channels}
    action_buf = {ch: [] for ch in channels}
    phase      = ['rest']

    def on_eeg(data: dict) -> None:
        buf = rest_buf if phase[0] == 'rest' else action_buf
        for ch, samples in (data.get('channels') or {}).items():
            if ch in buf and samples:
                buf[ch].extend(samples)

    client.on_eeg(on_eeg)
    loop = asyncio.get_running_loop()

    # Piep 1: begin rust-fase
    await loop.run_in_executor(None, _beep, 660, 200)

    # Rust-fase
    await asyncio.sleep(rest_secs)

    # Overgang: prompt + dubbele piep
    action_prompt()
    await loop.run_in_executor(None, _beep, 880, 180)
    await loop.run_in_executor(None, _beep, 880, 180)
    phase[0] = 'action'

    # Actie-fase
    await asyncio.sleep(action_secs)

    # Einde: lange piep
    await loop.run_in_executor(None, _beep, 660, 700)

    # Verwijder de tijdelijke callback zodat data tussendoor genegeerd wordt
    client.on_eeg(None)
    return rest_buf, action_buf


async def _calib_blink(client: MuseStreamClient) -> dict:
    """Kalibreer knipperdrempel via AF7 + AF8 gecombineerde amplitude."""
    print("\n  \u2500\u2500 Sub-stap: Knipperen \u2500\u2500")
    print("  Kijk recht vooruit (3 s rust \u2014 NIET knipperen).")
    print("  Na de piep: knipper 5 \u00d7 duidelijk met beide ogen.")
    input("  Druk Enter om te beginnen...")

    def _action() -> None:
        print("\n  >>> Knipper nu 5 \u00d7 <<<", flush=True)

    rest_buf, act_buf = await _collect_phased_eeg(
        client, BLINK_REST_SECS, BLINK_ACT_SECS,
        channels=['AF7', 'AF8'], action_prompt=_action,
    )

    af7r = np.array(rest_buf.get('AF7', []), dtype=float)
    af8r = np.array(rest_buf.get('AF8', []), dtype=float)
    af7a = np.array(act_buf.get('AF7',  []), dtype=float)
    af8a = np.array(act_buf.get('AF8',  []), dtype=float)

    if len(af7r) < 50 or len(af7a) < 50:
        print("  \u2717 Te weinig data.")
        return {}

    rest_std  = float(np.std(np.abs((af7r + af8r) / 2)))
    act_p90   = float(np.percentile(np.abs((af7a + af8a) / 2), 90))
    threshold = max(rest_std * 4.0, 30.0)

    print(f"  Rust std:   {rest_std:.1f} \u00b5V")
    print(f"  Actie 90p:  {act_p90:.1f} \u00b5V  \u2192  drempel = {threshold:.1f} \u00b5V")
    return {'threshold': threshold, 'rest_std': rest_std}


async def _calib_eye_movement(client: MuseStreamClient) -> dict:
    """Kalibreer horizontale oogbeweging via AF7 - AF8 differentieel signaal."""
    print("\n  \u2500\u2500 Sub-stap: Oogbewegingen links / rechts \u2500\u2500")
    print("  Kijk 3 s recht vooruit (rust).")
    print("  Na de piep: kijk langzaam 3 \u00d7 naar links en 3 \u00d7 naar rechts.")
    input("  Druk Enter om te beginnen...")

    def _action() -> None:
        print("\n  >>> Kijk links / rechts (3 \u00d7 elk) <<<", flush=True)

    rest_buf, act_buf = await _collect_phased_eeg(
        client, EYE_REST_SECS, EYE_ACT_SECS,
        channels=['AF7', 'AF8'], action_prompt=_action,
    )

    af7r = np.array(rest_buf.get('AF7', []), dtype=float)
    af8r = np.array(rest_buf.get('AF8', []), dtype=float)
    af7a = np.array(act_buf.get('AF7',  []), dtype=float)
    af8a = np.array(act_buf.get('AF8',  []), dtype=float)

    if len(af7r) < 50 or len(af7a) < 50:
        print("  \u2717 Te weinig data.")
        return {}

    rest_std  = float(np.std(af7r - af8r))
    act_p90   = float(np.percentile(np.abs(af7a - af8a), 90))
    threshold = max(act_p90 * 0.5, rest_std * 3.0, 20.0)

    print(f"  Rust std:   {rest_std:.1f} \u00b5V")
    print(f"  Actie 90p:  {act_p90:.1f} \u00b5V  \u2192  drempel = {threshold:.1f} \u00b5V")
    return {'threshold': threshold, 'rest_std': rest_std}


async def _calib_jaw_tension(client: MuseStreamClient) -> dict:
    """Kalibreer kaakspanning via EMG-vermogen (30-100 Hz) op TP9 en TP10."""
    print("\n  \u2500\u2500 Sub-stap: Kaakspanning \u2500\u2500")
    print("  Laat de kaak 3 s ontspannen (rust).")
    print("  Na de piep: span de kaak 3 \u00d7 stevig aan (~2 s aan, 1 s los).")
    input("  Druk Enter om te beginnen...")

    def _action() -> None:
        print("\n  >>> Span de kaak nu 3 \u00d7 aan <<<", flush=True)

    rest_buf, act_buf = await _collect_phased_eeg(
        client, JAW_REST_SECS, JAW_ACT_SECS,
        channels=['TP9', 'TP10'], action_prompt=_action,
    )

    tp9r  = rest_buf.get('TP9',  [])
    tp10r = rest_buf.get('TP10', [])
    tp9a  = act_buf.get('TP9',   [])
    tp10a = act_buf.get('TP10',  [])

    if len(tp9r) < 50 or len(tp9a) < 50:
        print("  \u2717 Te weinig data.")
        return {}

    rest_power   = (_emg_power(tp9r)  + _emg_power(tp10r))  / 2
    action_power = (_emg_power(tp9a)  + _emg_power(tp10a))  / 2
    threshold    = (
        float(np.sqrt(rest_power * action_power))
        if rest_power > 0 else float(action_power * 0.3)
    )

    print(f"  Rust EMG:   {rest_power:.1f} \u00b5V\u00b2")
    print(f"  Actie EMG:  {action_power:.1f} \u00b5V\u00b2  \u2192  drempel = {threshold:.1f} \u00b5V\u00b2")
    return {'threshold': threshold, 'rest_power': rest_power}


async def _run_biofeedback_calibration(client: MuseStreamClient) -> dict:
    """Voert biofeedback-kalibraties uit via een al-verbonden client."""
    result: dict = {}

    if _ask_yn("  Knipper kalibratie uitvoeren?"):
        blink = await _calib_blink(client)
        if blink:
            result['blink'] = blink
            _beep(880, 300)

    if _ask_yn("  Oogbeweging (links/rechts) kalibratie uitvoeren?"):
        eye = await _calib_eye_movement(client)
        if eye:
            result['eye_movement'] = eye
            _beep(880, 300)

    if _ask_yn("  Kaakspanning kalibratie uitvoeren?"):
        jaw = await _calib_jaw_tension(client)
        if jaw:
            result['jaw_tension'] = jaw
            _beep(660, 200); _beep(880, 200); _beep(1100, 400)

    return result

# ---------------------------------------------------------------------------
# Hulpfunctie
# ---------------------------------------------------------------------------

def _ask_yn(vraag: str) -> bool:
    """Geeft True bij ja/j/y/enter, False bij nee/n."""
    antwoord = input(f"{vraag} (j/n): ").strip().lower()
    return antwoord not in ('n', 'nee', 'no')

# ---------------------------------------------------------------------------
# Hoofdprogramma
# ---------------------------------------------------------------------------

async def main() -> None:
    print("=" * 60)
    print("Muse 2 — Kalibratie")
    print("=" * 60)

    # Toon huidige kalibratie als die bestaat
    if cal.is_calibrated():
        print("\nHuidige kalibratie:")
        print(cal.describe())
        if not _ask_yn("\nNieuwe kalibratie uitvoeren?"):
            print("Kalibratie geannuleerd.")
            return

    print("\nZoeken naar Muse-apparaat...")
    devices = await find_muse_devices(timeout=8.0)
    if not devices:
        print("Geen apparaat gevonden. Controleer Bluetooth.")
        return

    device = devices[0]
    print(f"Gevonden: {device.name}  ({device.address})")

    calibration: dict = {
        'version':   2,
        'timestamp': datetime.now().isoformat(),
        'device':    device.name,
    }

    # Verbind EENMALIG voor de volledige kalibratie (preset p21 = EEG + ACC + GYRO)
    addr   = getattr(device, 'address', str(device))
    client = MuseStreamClient(save_raw=False, decode_realtime=False, verbose=False)
    print("\nVerbinden met Muse 2 (blijft verbonden voor alle stappen)...")
    stream_task = asyncio.create_task(
        client.connect_and_stream(addr, duration_seconds=0, preset='p21')
    )

    for _ in range(200):  # max 10 s wachten op data
        if client.is_streaming:
            break
        await asyncio.sleep(0.05)

    if not client.is_streaming:
        stream_task.cancel()
        try:
            await stream_task
        except (asyncio.CancelledError, Exception):
            pass
        print("✗ Verbinding mislukt. Controleer Bluetooth en probeer opnieuw.")
        return

    print("Verbonden!\n")

    try:
        # ------------------------------------------------------------------
        # Stap 1: IMU
        # ------------------------------------------------------------------
        print("─" * 60)
        print("Stap 1 van 3 — IMU-kalibratie")
        print("─" * 60)
        print("  Versnellingsmeter-offset en gyroscoop-bias.")
        print("  Apparaat PLAT neerleggen (hoeft niet gedragen te worden).")
        if _ask_yn("\nIMU kalibratie uitvoeren?"):
            input("  Leg het apparaat neer en druk Enter...")
            imu_result = await _run_imu_calibration(client)
            if imu_result:
                calibration['imu'] = imu_result
                print("  ✓ IMU-kalibratie geslaagd.\n")
                _beep(880, 300)
            else:
                print("  IMU-kalibratie mislukt — verder zonder IMU-correctie.\n")
        else:
            print("  Overgeslagen.\n")

        # ------------------------------------------------------------------
        # Stap 2: EEG
        # ------------------------------------------------------------------
        print("─" * 60)
        print("Stap 2 van 3 — EEG basislijn")
        print("─" * 60)
        print("  Persoonlijke alfa-rustbasislijn (30 s ogen gesloten).")
        print("  Zet het apparaat op en zorg voor goed elektrodencontact.")
        if _ask_yn("\nEEG basislijn uitvoeren?"):
            input(f"  Sluit ogen, ontspan {EEG_SECONDS} s. Druk Enter om te beginnen...")
            eeg_result = await _run_eeg_calibration(client)
            if eeg_result and eeg_result.get('baseline_band_power'):
                calibration['eeg'] = eeg_result
                print("  ✓ EEG basislijn opgeslagen.\n")
                _beep(660, 200); _beep(880, 200); _beep(1100, 400)
            else:
                print("  EEG basislijn mislukt — verder zonder EEG-correctie.\n")
        else:
            print("  Overgeslagen.\n")

        # ------------------------------------------------------------------
        # Stap 3: Biofeedback
        # ------------------------------------------------------------------
        print("─" * 60)
        print("Stap 3 van 3 — Biofeedback (knipper / oogbeweging / kaakspanning)")
        print("─" * 60)
        print("  Elk sub-proefje duurt ~12 s en kan ook individueel overgeslagen worden.")
        if _ask_yn("\nBiofeedback kalibratie uitvoeren?"):
            bio_result = await _run_biofeedback_calibration(client)
            if bio_result:
                calibration['biofeedback'] = bio_result
                print("  ✓ Biofeedback-kalibratie opgeslagen.\n")
            else:
                print("  Biofeedback-kalibratie mislukt of volledig overgeslagen.\n")
        else:
            print("  Overgeslagen.\n")

    finally:
        # Verbreek de verbinding pas helemaal aan het einde
        stream_task.cancel()
        try:
            await stream_task
        except (asyncio.CancelledError, Exception):
            pass

    # ------------------------------------------------------------------
    # Opslaan
    # ------------------------------------------------------------------
    if 'imu' in calibration or 'eeg' in calibration or 'biofeedback' in calibration:
        cal.save(calibration)
        print("=" * 60)
        print(f"Kalibratie opgeslagen: {cal.CALIBRATION_FILE}")
        print("De kalibratie wordt automatisch toegepast in de bewegings-")
        print("en EEG-voorbeelden.")
    else:
        print("Geen kalibratie-data om op te slaan.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n\nKalibratie afgebroken.")
