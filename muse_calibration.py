"""
muse_calibration.py
===================
Laden en toepassen van Muse 2 kalibratie-data.

Kalibratie wordt opgeslagen in muse_calibration.json naast dit bestand.
Gebruik examples/calibrate.py om de kalibratie uit te voeren.
"""
import json
import os
from typing import Optional, Dict, List

CALIBRATION_FILE = os.path.join(os.path.dirname(__file__), "muse_calibration.json")

_calib: Optional[dict] = None


def load() -> Optional[dict]:
    """Laad kalibratie vanuit bestand. Geeft None als er geen kalibratie is."""
    global _calib
    if _calib is not None:
        return _calib
    if os.path.exists(CALIBRATION_FILE):
        try:
            with open(CALIBRATION_FILE, encoding="utf-8") as f:
                _calib = json.load(f)
        except (json.JSONDecodeError, OSError):
            _calib = None
    return _calib


def save(data: dict) -> None:
    """Sla kalibratie-data op naar bestand."""
    global _calib
    _calib = data
    with open(CALIBRATION_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def is_calibrated() -> bool:
    """Geeft True als er een geldige kalibratie beschikbaar is."""
    c = load()
    return c is not None and ('imu' in c or 'eeg' in c)


# ---------------------------------------------------------------------------
# IMU-correcties
# ---------------------------------------------------------------------------

def apply_acc(sample: List[float]) -> List[float]:
    """Pas ACC-offset kalibratie toe op een [x, y, z]-sample (in g)."""
    c = load()
    if not c or 'imu' not in c:
        return sample
    offset = c['imu'].get('acc_offset', [0.0, 0.0, 0.0])
    return [sample[i] - offset[i] for i in range(3)]


def apply_gyro(sample: List[float]) -> List[float]:
    """Pas gyro-bias kalibratie toe op een [gx, gy, gz]-sample (in °/s)."""
    c = load()
    if not c or 'imu' not in c:
        return sample
    bias = c['imu'].get('gyro_bias', [0.0, 0.0, 0.0])
    return [sample[i] - bias[i] for i in range(3)]


def apply_imu_vectors(accel_vectors: list, gyro_vectors: list):
    """
    Pas kalibratie toe op lijsten van vectoren (zoals uit decode_imu_packet).

    Returns:
        (gecorrigeerde_accel_lijst, gecorrigeerde_gyro_lijst)
    """
    corrected_acc  = [apply_acc(v)  for v in accel_vectors] if accel_vectors else []
    corrected_gyro = [apply_gyro(v) for v in gyro_vectors]  if gyro_vectors  else []
    return corrected_acc, corrected_gyro


# ---------------------------------------------------------------------------
# EEG-basislijn
# ---------------------------------------------------------------------------

def get_eeg_baseline() -> Optional[Dict[str, Dict[str, float]]]:
    """
    Geeft EEG basislijn-bandvermogen per kanaal, of None als niet gekalibreerd.

    Structuur: {'TP9': {'alpha': ..., 'theta': ..., ...}, 'AF7': {...}, ...}
    """
    c = load()
    if c and 'eeg' in c:
        return c['eeg'].get('baseline_band_power')
    return None


def get_eeg_alpha_baseline() -> Optional[Dict[str, float]]:
    """Geeft alfa-vermogen per kanaal, of None als niet gekalibreerd."""
    baseline = get_eeg_baseline()
    if not baseline:
        return None
    return {ch: powers.get('alpha', 0.0) for ch, powers in baseline.items()}


# ---------------------------------------------------------------------------
# Biofeedback-drempelwaarden
# ---------------------------------------------------------------------------

def get_blink_threshold() -> Optional[float]:
    """Geeft de knipperdrempel (µV) op basis van kalibratie, of None."""
    c = load()
    if c and 'biofeedback' in c and 'blink' in c['biofeedback']:
        return c['biofeedback']['blink'].get('threshold')
    return None


def get_eye_movement_threshold() -> Optional[float]:
    """Geeft de horizontale oogbewegingsdrempel (µV) op basis van kalibratie, of None."""
    c = load()
    if c and 'biofeedback' in c and 'eye_movement' in c['biofeedback']:
        return c['biofeedback']['eye_movement'].get('threshold')
    return None


def get_jaw_tension_threshold() -> Optional[float]:
    """Geeft de kaakspanningsdrempel (µV²) op basis van kalibratie, of None."""
    c = load()
    if c and 'biofeedback' in c and 'jaw_tension' in c['biofeedback']:
        return c['biofeedback']['jaw_tension'].get('threshold')
    return None


# ---------------------------------------------------------------------------
# Info
# ---------------------------------------------------------------------------

def describe() -> str:
    """Geeft een leesbare beschrijving van de huidige kalibratie."""
    c = load()
    if not c:
        return "Geen kalibratie beschikbaar."

    lines = [f"Kalibratie: {c.get('device', '?')}  ({c.get('timestamp', '?')[:10]})"]

    if 'imu' in c:
        imu = c['imu']
        off = imu.get('acc_offset', [0, 0, 0])
        bias = imu.get('gyro_bias', [0, 0, 0])
        lines.append(
            f"  ACC offset:  X={off[0]:+.4f}  Y={off[1]:+.4f}  Z={off[2]:+.4f}  g"
        )
        lines.append(
            f"  Gyro bias:   X={bias[0]:+.2f}  Y={bias[1]:+.2f}  Z={bias[2]:+.2f}  °/s"
        )

    if 'eeg' in c:
        baseline = c['eeg'].get('baseline_band_power', {})
        for ch, powers in baseline.items():
            alpha = powers.get('alpha', 0)
            lines.append(f"  EEG {ch}: alfa={alpha:.2f}")

    if 'biofeedback' in c:
        bio = c['biofeedback']
        if 'blink' in bio:
            lines.append(f"  Knipper drempel:     {bio['blink']['threshold']:.1f} µV")
        if 'eye_movement' in bio:
            lines.append(f"  Oogbeweging drempel: {bio['eye_movement']['threshold']:.1f} µV")
        if 'jaw_tension' in bio:
            lines.append(f"  Kaakspanning drempel:{bio['jaw_tension']['threshold']:.1f} µV²")

    return "\n".join(lines)
