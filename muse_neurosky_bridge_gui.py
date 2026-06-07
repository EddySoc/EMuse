#!/usr/bin/env python3
"""
muse_neurosky_bridge_gui.py
===========================
Muse 2 → NeuroSky Bridge  —  Grafische interface

Vertaalt Muse 2 EEG-data naar het ThinkGear Connector protocol zodat
applicaties die een MindWave-headset verwachten gewoon blijven werken.

Mogelijkheden
-------------
* TCP op localhost:13854  (JSON — werkt met de meeste apps)
* Optioneel: ThinkGear binair protocol via virtuele COM-poort (com0com)
* Kalibratie-profielen per gebruiker opgeslagen op schijf
* EEG-basislijn meten voor betere attention/meditatie-waarden

Exporteren als EXE (eenmalig)
------------------------------
  pip install pyinstaller
  pyinstaller --onefile --noconsole muse_neurosky_bridge_gui.py

Voor COM-poort ondersteuning, voeg ook toe:
  --hidden-import=serial --hidden-import=serial.tools.list_ports

COM-poort instellen (eenmalig, Windows)
----------------------------------------
  1. Download com0com gesigneerd:
       https://sourceforge.net/projects/com0com/files/com0com/2.2.2.0/
  2. Pak uit, run setup.exe als beheerder
  3. Open 'Setup Command Prompt' als beheerder en typ:
       install PortName=COM10 PortName=COM11
  4. Zet in Instellingen COM-poort = COM10
  5. Wijs COM11 aan in je MindWave-app
"""

import asyncio
import datetime
import json
import os
import queue
import sys
import threading
import shlex
import subprocess
import re
import struct
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog, filedialog
from typing import Optional, Dict, List

import numpy as np

# ---------------------------------------------------------------------------
# Pad-correctie: werkt zowel als .py als als PyInstaller --onefile exe
# ---------------------------------------------------------------------------
if getattr(sys, 'frozen', False):
    _BASE = sys._MEIPASS   # type: ignore[attr-defined]
else:
    _BASE = os.path.dirname(os.path.abspath(__file__))

if _BASE not in sys.path:
    sys.path.insert(0, _BASE)

try:
    from muse_discovery import find_muse_devices
    from muse_stream_client import MuseStreamClient
    _IMPORTS_OK = True
    _IMPORT_ERROR = ""
except ImportError as _e:
    _IMPORTS_OK = False
    _IMPORT_ERROR = str(_e)
    find_muse_devices = None  # type: ignore[assignment]
    MuseStreamClient = None   # type: ignore[assignment]

try:
    import serial  # noqa: F401  (optioneel)
    HAS_SERIAL = True
except ImportError:
    HAS_SERIAL = False

try:
    import winsound as _winsound
    def _beep(freq: int, ms: int) -> None:
        """Speelt een toon via de PC-speaker (Windows)."""
        try:
            _winsound.Beep(freq, ms)
        except Exception:
            pass
except ImportError:
    def _beep(freq: int, ms: int) -> None:  # type: ignore[misc]
        pass  # niet-Windows: stil

# ---------------------------------------------------------------------------
# Profiel-opslag
# ---------------------------------------------------------------------------
APP_NAME = "MuseNeuroBridge"


def _profiles_dir() -> str:
    """Geeft de profielenmap; maakt aan als nodig."""
    if getattr(sys, 'frozen', False):
        base = os.environ.get("APPDATA", os.path.expanduser("~"))
        d = os.path.join(base, APP_NAME, "profiles")
    else:
        d = os.path.join(_BASE, "bridge_profiles")
    os.makedirs(d, exist_ok=True)
    return d


def list_profiles() -> List[str]:
    d = _profiles_dir()
    return sorted(
        os.path.splitext(f)[0]
        for f in os.listdir(d)
        if f.endswith(".json")
    )


def load_profile(name: str) -> dict:
    path = os.path.join(_profiles_dir(), f"{name}.json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_profile(name: str, data: dict) -> None:
    data = dict(data)
    data["name"] = name
    path = os.path.join(_profiles_dir(), f"{name}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def delete_profile(name: str) -> None:
    path = os.path.join(_profiles_dir(), f"{name}.json")
    if os.path.exists(path):
        os.remove(path)


# ---------------------------------------------------------------------------
# App-lijst opslag
# ---------------------------------------------------------------------------

_DEFAULT_APPS: list = [
    {"name": "ADHD Trainer",    "path": "examples/adhd_trainer.py",       "args": "{profile}", "python": True,  "conn": "tcp"},
    {"name": "EEG Visualizer",  "path": "examples/eeg_visual.py",         "args": "", "python": True,  "conn": "ble"},
    {"name": "Hart Monitor",    "path": "examples/heart_visual.py",       "args": "", "python": True,  "conn": "ble"},
    {"name": "Beweging",        "path": "examples/movement_visual.py",    "args": "", "python": True,  "conn": "ble"},
    {"name": "LSL Visualizer",  "path": "examples/07_lsl_style_viz.py",  "args": "", "python": True,  "conn": "ble"},
]


def _apps_file() -> str:
    return os.path.join(_profiles_dir(), "apps.json")


def load_apps() -> list:
    f = _apps_file()
    if os.path.exists(f):
        try:
            with open(f, encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            pass
    save_apps(list(_DEFAULT_APPS))
    return list(_DEFAULT_APPS)


def save_apps(apps: list) -> None:
    with open(_apps_file(), "w", encoding="utf-8") as fh:
        json.dump(apps, fh, indent=2, ensure_ascii=False)


DEFAULT_PROFILE: dict = {
    "name":             "Standaard",
    "last_device":      "",
    "tcp_host":         "127.0.0.1",
    "tcp_port":         13854,
    "com_port":         "",
    "attention_scale":  1.30,
    "meditation_scale": 1.30,
    "eeg_window_secs":  2,
    "calibration":      {},
}

# ---------------------------------------------------------------------------
# EEG berekeningen
# ---------------------------------------------------------------------------
EEG_FS = 256

BANDS = [
    ("delta",    1,  4),
    ("theta",    4,  8),
    ("lowAlpha", 8, 10),
    ("highAlpha", 10, 13),
    ("lowBeta",  13, 20),
    ("highBeta", 20, 30),
    ("lowGamma", 30, 41),
    ("midGamma", 41, 50),
]


# Drempelwaarde boven welke een venster als oogknipperartifact beschouwd wordt (µV).
# Normale EEG in een 2-seconden venster kan 100-200 µV piek-tot-piek bereiken;
# echte oogknipperartefacten zijn typisch 300-600 µV.
_BLINK_THRESHOLD_UV: float = 300.0
# Amplitude waarbij blinkStrength zijn maximum (255) bereikt (µV).
_BLINK_MAX_UV: float = 700.0
# Beneden deze RMS is contact meestal te zwak/niet gedragen (µV).
_MIN_CONTACT_RMS_UV: float = 5.0
# Boven deze RMS is contactkwaliteit in de praktijk meestal bruikbaar (µV).
_GOOD_CONTACT_RMS_UV: float = 20.0


def _band_power(samples: list, fs: int, lo: float, hi: float) -> float:
    n = len(samples)
    if n < 32:
        return 0.001
    arr = np.array(samples, dtype=float)
    arr -= arr.mean()
    freqs = np.fft.rfftfreq(n, d=1.0 / fs)
    psd = (np.abs(np.fft.rfft(arr)) ** 2) / n
    mask = (freqs >= lo) & (freqs < hi)
    return float(np.mean(psd[mask])) if mask.any() else 0.001


def _calc_blink_strength(samples: list) -> int:
    """Berekent blinkStrength (0–255). 0 = geen knipperartifact."""
    if len(samples) < 32:
        return 0
    arr = np.array(samples, dtype=float)
    pp = float(arr.max() - arr.min())   # piek-tot-piek in µV
    if pp < _BLINK_THRESHOLD_UV:
        return 0
    # Lineair schalen tussen drempel en maximum naar 1–255
    strength = (pp - _BLINK_THRESHOLD_UV) / (_BLINK_MAX_UV - _BLINK_THRESHOLD_UV)
    return int(min(255, max(1, round(strength * 255))))


def _calc_eye_gaze(af7: list, af8: list) -> int:
    """
    Schat horizontale oogpositie op basis van AF7 – AF8 gemiddelde.
    Geeft een waarde van -100 (volledig links) tot +100 (volledig rechts).
    0 = rechtuitkijken.

    Fysiologie: bij blik naar links stijgt AF7 (links frontaal) relatief
    t.o.v. AF8 (rechts frontaal), en omgekeerd.
    """
    n = min(len(af7), len(af8))
    if n < 32:
        return 0
    diff = np.mean(af7[-n:]) - np.mean(af8[-n:])   # µV
    # Schaal: ±200 µV ≈ maximale blikafwijking → ±100
    gaze = int(min(100, max(-100, round(diff / 2.0))))
    return gaze


def _estimate_poor_signal_level(eeg_buf: dict, win_samples: int) -> int:
    """Estimate ThinkGear-like poorSignalLevel (0 good .. 200 poor)."""
    channel_rms = []
    for ch in ("TP9", "AF7", "AF8", "TP10"):
        data = eeg_buf.get(ch, [])
        if len(data) < max(32, win_samples // 2):
            continue
        arr = np.array(data[-win_samples:], dtype=float)
        arr -= arr.mean()
        rms = float(np.sqrt(np.mean(arr * arr)))
        channel_rms.append(rms)

    if len(channel_rms) < 2:
        return 200

    score = float(np.mean(channel_rms))
    if score <= _MIN_CONTACT_RMS_UV:
        return 200
    if score >= _GOOD_CONTACT_RMS_UV:
        return 0

    # Lineair tussen drempels: lage RMS => slechter signaal.
    t = (score - _MIN_CONTACT_RMS_UV) / (_GOOD_CONTACT_RMS_UV - _MIN_CONTACT_RMS_UV)
    return int(round((1.0 - t) * 200.0))


def compute_tgc_payload(eeg_buf: dict, profile: dict) -> dict:
    """Berekent ThinkGear JSON vanuit Muse 2 EEG-data."""
    win        = int(profile.get("eeg_window_secs", 2))
    attn_sc    = float(profile.get("attention_scale", 1.3))
    medi_sc    = float(profile.get("meditation_scale", 1.3))
    calib      = profile.get("calibration", {})

    samp = None
    for ch in ("AF7", "AF8", "TP9", "TP10"):
        data = eeg_buf.get(ch, [])
        if len(data) >= EEG_FS:
            samp = data[-(EEG_FS * win):]
            break
    if samp is None:
        return {}

    poor_signal = _estimate_poor_signal_level(eeg_buf, EEG_FS * win)

    # Bereken blinkStrength en oogpositie (AF7/AF8 nodig voor gaze)
    af7 = eeg_buf.get("AF7", [])
    af8 = eeg_buf.get("AF8", [])
    blink_strength = _calc_blink_strength(samp)
    eye_gaze = _calc_eye_gaze(af7, af8)

    # Slecht contact: geen nieuwe attention/meditatie berekenen.
    if poor_signal >= 120:
        return {
            "poorSignalLevel": poor_signal,
            "no_contact": True,
            "blinkStrength": 0,
            "eyeGaze": eye_gaze,
        }

    # Bij knipperartifact: geef blink door maar vries attention/meditatie in
    if blink_strength > 0:
        return {
            "artifact": True,
            "poorSignalLevel": poor_signal,
            "blinkStrength": blink_strength,
            "eyeGaze": eye_gaze,
        }

    # Acht ThinkGear bandvermogens
    eeg_power = {
        name: int(_band_power(samp, EEG_FS, lo, hi) * 5000)
        for name, lo, hi in BANDS
    }

    theta = _band_power(samp, EEG_FS, 4, 8)
    beta  = _band_power(samp, EEG_FS, 13, 30)
    alpha = _band_power(samp, EEG_FS, 8, 13)

    # Kalibratie toepassen
    if calib:
        base_alpha = float(calib.get("baseline_alpha", 0.0))
        base_theta = float(calib.get("baseline_theta", 0.0))
        base_beta  = float(calib.get("baseline_beta",  0.0))
        if base_alpha > 0 and base_theta > 0 and base_beta > 0:
            a = alpha / base_alpha
            t = theta / base_theta
            b = beta  / base_beta
            attention  = int(min(99, max(1, b / (t + b) * 100 * attn_sc)))
            meditation = int(min(99, max(1, a / (a + b) * 100 * medi_sc)))
        else:
            attention  = int(min(99, max(1, beta  / (theta + beta)  * 130 * attn_sc / 1.3)))
            meditation = int(min(99, max(1, alpha / (alpha + beta)  * 130 * medi_sc / 1.3)))
    else:
        attention  = int(min(99, max(1, beta  / (theta + beta)  * 130 * attn_sc / 1.3)))
        meditation = int(min(99, max(1, alpha / (alpha + beta)  * 130 * medi_sc / 1.3)))

    return {
        "poorSignalLevel": poor_signal,
        "eSense": {"attention": attention, "meditation": meditation},
        "eegPower": eeg_power,
        "blinkStrength": 0,
        "eyeGaze": eye_gaze,
    }


# ---------------------------------------------------------------------------
# ThinkGear binair protocol
# ---------------------------------------------------------------------------
def _thinkgear_packet(entries: list) -> bytes:
    payload = bytearray()
    for code, value in entries:
        payload.append(code)
        if code >= 0x80:
            payload.append(len(value))
        payload.extend(value)
    checksum = (~sum(payload)) & 0xFF
    return bytes([0xAA, 0xAA, len(payload)]) + bytes(payload) + bytes([checksum])


def build_serial_packet(attention: int, meditation: int, eeg_power: dict, raw_wave: int = 0) -> bytes:
    band_order = [
        "delta", "theta", "lowAlpha", "highAlpha",
        "lowBeta", "highBeta", "lowGamma", "midGamma",
    ]
    eeg_bytes = bytearray()
    for band in band_order:
        val = min(0xFFFFFF, max(0, eeg_power.get(band, 0)))
        eeg_bytes += bytes([(val >> 16) & 0xFF, (val >> 8) & 0xFF, val & 0xFF])

    # ThinkGear RAW wave (0x80) is a signed 16-bit sample, big-endian.
    raw_wave = int(max(-32768, min(32767, raw_wave)))
    raw_bytes = struct.pack(">h", raw_wave)

    return _thinkgear_packet([
        (0x02, bytes([0x00])),
        (0x04, bytes([attention])),
        (0x05, bytes([meditation])),
        (0x80, raw_bytes),
        (0x83, bytes(eeg_bytes)),
    ])


# ---------------------------------------------------------------------------
# Bridge-engine (asyncio in een daemon-thread)
# ---------------------------------------------------------------------------

class BridgeEngine:
    """Beheert de asyncio-loop en de BLE-verbinding in een achtergrondthread."""

    def __init__(self, log_queue: queue.Queue, state: dict) -> None:
        self.log_q  = log_queue
        self.state  = state
        self._loop:              Optional[asyncio.AbstractEventLoop] = None
        self._thread:            Optional[threading.Thread] = None
        self._stop_event:        Optional[asyncio.Event]    = None
        self._eeg_buf:           dict = {ch: [] for ch in ("TP9", "AF7", "AF8", "TP10")}
        self._tcp_clients:       set  = set()
        self._profile:           dict = {}
        # Kalibratie via live bridge-stroom
        self._calib_collecting:  bool = False
        self._calib_buf:         dict = {ch: [] for ch in ("TP9", "AF7", "AF8", "TP10")}
        # EMA-smoothing voor aandacht/meditatie (initieel neutraal)
        self._smooth_attn: float = 50.0
        self._smooth_medi: float = 50.0

    # ── Logging ────────────────────────────────────────────────────────────

    def log(self, msg: str) -> None:
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self.log_q.put(f"[{ts}]  {msg}")

    # ── Start / stop bridge ────────────────────────────────────────────────

    def start(self, profile: dict) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._profile = dict(profile)
        self._thread  = threading.Thread(target=self._run_bridge, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._loop and self._stop_event:
            self.state["status"] = "Stoppen…"
            self._loop.call_soon_threadsafe(self._stop_event.set)

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    # ── Interne bridge-thread ──────────────────────────────────────────────

    def _run_bridge(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._bridge_main())
        finally:
            loop.close()
            self._loop        = None
            self._stop_event  = None
            self.state["running"]     = False
            self.state["connected"]   = False
            self.state["device_name"] = ""
            self.state["status"]      = "Standby"
            self.state["attention"]   = 0
            self.state["meditation"]  = 0
            self.state["eeg_power"]   = {}
            self.state["eye_gaze"]    = 0
            self.state["poor_signal"] = 200
            self.state["com_status"]  = ""
            self.state["com_pps"]     = 0
            self.state["rx_pps"]      = 0
            self.state["rx_total"]    = 0
            self.state["com_port_active"] = ""
            self.log("Bridge gestopt.")

    async def _bridge_main(self) -> None:
        if not _IMPORTS_OK:
            self.log(f"Importfout: {_IMPORT_ERROR}")
            return
        assert find_muse_devices is not None
        assert MuseStreamClient is not None

        self._stop_event = asyncio.Event()
        stop_event = self._stop_event
        profile = self._profile

        # ── Apparaat zoeken ──────────────────────────────────────────────
        self.log("Zoeken naar Muse 2…")
        self.state["status"] = "Zoeken…"

        last_addr = profile.get("last_device", "").strip()
        if last_addr:
            os.environ["MUSE_ADDRESS"] = last_addr
        elif "MUSE_ADDRESS" in os.environ:
            del os.environ["MUSE_ADDRESS"]

        devices = await find_muse_devices(timeout=12.0)
        if not devices:
            self.log("Geen Muse 2 gevonden. Zet het apparaat aan.")
            self.state["status"] = "Niet gevonden"
            return

        device = devices[0]
        self.state["device_name"] = device.name
        self.state["device_addr"] = device.address   # bewaar MAC voor kalibratie
        self.state["battery_pct"] = None
        self.log(f"Gevonden: {device.name}  ({device.address})")

        # ── Verbinden ────────────────────────────────────────────────────
        self.log("Verbinden…")
        self.state["status"] = "Verbinden…"

        win = int(profile.get("eeg_window_secs", 2))
        self._eeg_buf = {ch: [] for ch in ("TP9", "AF7", "AF8", "TP10")}
        cap = EEG_FS * win * 4

        def on_eeg(data: dict) -> None:
            for ch, samp in (data.get("channels") or {}).items():
                if ch in self._eeg_buf and samp:
                    self._eeg_buf[ch].extend(samp)
                    if len(self._eeg_buf[ch]) > cap:
                        self._eeg_buf[ch] = self._eeg_buf[ch][-cap:]
                # Voed kalibratie-buffer mee als kalibratie loopt
                if self._calib_collecting and ch in self._calib_buf and samp:
                    self._calib_buf[ch].extend(samp)

        rx_total = 0
        rx_count = 0

        def on_packet(_: bytes) -> None:
            nonlocal rx_total, rx_count
            rx_total += 1
            rx_count += 1
            bp = muse_client.device_info.get("bp")
            if bp is not None:
                try:
                    self.state["battery_pct"] = int(max(0, min(100, round(float(bp)))))
                except Exception:
                    pass

        await asyncio.sleep(1.5)    # Windows BLE-stack stabiliseren

        muse_client = MuseStreamClient(save_raw=False, decode_realtime=True, verbose=False)
        muse_client.on_eeg(on_eeg)
        muse_client.on_packet(on_packet)

        stream_task = asyncio.create_task(
            muse_client.connect_and_stream(device.address, duration_seconds=0, preset="p21")
        )

        for _ in range(400):           # max 20 s wachten
            if muse_client.is_streaming:
                break
            if stream_task.done():
                try:
                    exc = stream_task.exception()
                except Exception:
                    exc = "onbekende fout"
                self.log(f"Verbindingsfout: {exc}")
                self.state["status"] = "Verbindingsfout"
                return
            await asyncio.sleep(0.05)

        if not muse_client.is_streaming:
            stream_task.cancel()
            self.log("Verbinding mislukt — zet Muse 2 dichter bij de PC.")
            self.state["status"] = "Verbinding mislukt"
            return

        self.state["connected"] = True
        self.state["running"]   = True
        self.state["status"]    = "Verbonden"
        self.log(f"Verbonden met {device.name}!")

        # ── Optionele COM-poort ──────────────────────────────────────────
        com_port      = None
        com_port_name = profile.get("com_port", "").strip()
        active_com_port_name = com_port_name

        def _paired_com_port(name: str) -> str:
            m = re.fullmatch(r"COM(\d+)", name.upper())
            if not m:
                return ""
            n = int(m.group(1))
            # com0com wordt vaak als opeenvolgend paar ingericht (COM10<->COM11).
            return f"COM{n + 1}" if n % 2 == 0 else f"COM{n - 1}"

        fallback_com_name = _paired_com_port(com_port_name)

        def _open_com(name: str):
            import serial as _serial
            port = _serial.Serial(
                name, baudrate=57600,
                bytesize=_serial.EIGHTBITS,
                parity=_serial.PARITY_NONE,
                stopbits=_serial.STOPBITS_ONE,
                timeout=0,
                write_timeout=0.2,
                xonxoff=False,
                rtscts=False,
                dsrdtr=False,
            )
            # Some Windows/.NET serial consumers only start reading when
            # modem control lines are asserted.
            try:
                port.dtr = True
                port.rts = True
            except Exception:
                pass
            return port

        def _write_all_serial(port, data: bytes) -> None:
            """Write a full packet; raise if only a partial write succeeds."""
            mv = memoryview(data)
            sent = 0
            while sent < len(data):
                n = port.write(mv[sent:])
                if not n:
                    raise RuntimeError("serial partial write (0 bytes)")
                sent += int(n)

        if com_port_name:
            if not HAS_SERIAL:
                self.log("pyserial niet beschikbaar — COM-poort overgeslagen.")
            else:
                try:
                    com_port = _open_com(com_port_name)
                    active_com_port_name = com_port_name
                    self.log(f"COM-poort open: {com_port_name}  (57600 baud, ThinkGear binair)")
                except Exception as exc_primary:
                    self.log(f"COM-poort {com_port_name!r} niet beschikbaar: {exc_primary}")
                    if fallback_com_name and fallback_com_name != com_port_name:
                        try:
                            com_port = _open_com(fallback_com_name)
                            active_com_port_name = fallback_com_name
                            self.log(f"Fallback COM-poort open: {fallback_com_name}  (57600 baud)")
                        except Exception as exc_fallback:
                            self.log(f"Fallback COM-poort {fallback_com_name!r} niet beschikbaar: {exc_fallback}")

        # ── TCP-server ───────────────────────────────────────────────────
        tcp_host    = profile.get("tcp_host", "127.0.0.1")
        tcp_port    = int(profile.get("tcp_port", 13854))
        payload_ref: dict = {}

        async def handle_tcp_client(reader, writer) -> None:
            addr = writer.get_extra_info("peername")
            self._tcp_clients.add(writer)
            self.state["tcp_clients"] = len(self._tcp_clients)
            self.log(f"TCP-app verbonden: {addr[0]}:{addr[1]}")
            try:
                while not stop_event.is_set():
                    if payload_ref:
                        try:
                            writer.write((json.dumps(payload_ref) + "\r").encode())
                            await writer.drain()
                        except (ConnectionResetError, BrokenPipeError):
                            break
                    await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                pass
            finally:
                self._tcp_clients.discard(writer)
                self.state["tcp_clients"] = len(self._tcp_clients)
                self.log(f"TCP-app verbroken: {addr[0]}:{addr[1]}")
                try:
                    writer.close()
                except Exception:
                    pass

        try:
            server = await asyncio.start_server(handle_tcp_client, tcp_host, tcp_port)
        except OSError as exc:
            self.log(f"TCP-server kon niet starten op {tcp_host}:{tcp_port}: {exc}")
            server = None

        if server:
            self.log(f"TCP-server actief op  {tcp_host}:{tcp_port}")
        if com_port:
            self.log(f"ThinkGear binair op   {active_com_port_name}")
            # Nog geen reader aan de andere kant? Houd UI informatief en
            # probeer in de hoofdlus non-blocking writes.
            self.state["com_status"] = "WACHT"
            self.state["com_pps"] = 0
            self.state["com_port_active"] = active_com_port_name
        else:
            self.state["com_port_active"] = ""

        # ── Hoofdlus ─────────────────────────────────────────────────────
        loop = asyncio.get_event_loop()
        serial_tx_count = 0
        serial_tx_mark = loop.time()
        contact_ok = False
        good_contact_count = 0
        bad_contact_count = 0
        good_signal_threshold = 80
        bad_signal_threshold = 130
        try:
            while not stop_event.is_set():
                # Keep a more headset-like cadence for NeuroSky apps.
                await asyncio.sleep(0.05)
                try:
                    try:
                        payload = compute_tgc_payload(self._eeg_buf, profile)
                    except Exception:
                        payload = {}

                    poor_signal = int(payload.get("poorSignalLevel", 200)) if payload else 200
                    self.state["poor_signal"] = poor_signal

                    # Contact-hysterese: voorkom flapperen tussen wel/niet gedragen.
                    if poor_signal <= good_signal_threshold:
                        good_contact_count += 1
                        bad_contact_count = 0
                    elif poor_signal >= bad_signal_threshold:
                        bad_contact_count += 1
                        good_contact_count = 0

                    if not contact_ok and good_contact_count >= 10:
                        contact_ok = True
                    elif contact_ok and bad_contact_count >= 6:
                        contact_ok = False

                    if (not contact_ok) or (payload and payload.get("no_contact")):
                        # Zonder stabiel contact: houd eSense vast op 0 om ruiswaarden te onderdrukken.
                        self._smooth_attn = 0.0
                        self._smooth_medi = 0.0
                        attn = 0
                        medi = 0
                        hold_pkt = {
                            "poorSignalLevel": poor_signal,
                            "eSense": {"attention": 0, "meditation": 0},
                            "eegPower": payload_ref.get("eegPower", {}),
                            "blinkStrength": 0,
                            "eyeGaze": 0,
                        }
                        payload_ref.update(hold_pkt)
                        self.state["attention"] = 0
                        self.state["meditation"] = 0
                        self.state["eye_gaze"] = 0
                        self.state["eeg_power"] = payload_ref.get("eegPower", {})
                    elif payload and payload.get("artifact"):
                        # Knipperartifact: stuur blinkStrength door, vries attention/meditatie in.
                        attn = int(round(self._smooth_attn))
                        medi = int(round(self._smooth_medi))
                        blink_pkt = {
                            "poorSignalLevel": poor_signal,
                            "eSense": {"attention": attn, "meditation": medi},
                            "eegPower": payload_ref.get("eegPower", {}),
                            "blinkStrength": payload.get("blinkStrength", 0),
                            "eyeGaze": payload.get("eyeGaze", 0),
                        }
                        payload_ref.update(blink_pkt)
                        self.state["attention"] = attn
                        self.state["meditation"] = medi
                        self.state["eye_gaze"] = payload.get("eyeGaze", 0)
                    elif payload and isinstance(payload.get("eSense"), dict):
                        # EMA-smoothing (alpha=0.35): nieuwe waarde weegt 35%, vorige 65%
                        _ema = 0.35
                        self._smooth_attn = _ema * payload["eSense"]["attention"] + (1 - _ema) * self._smooth_attn
                        self._smooth_medi = _ema * payload["eSense"]["meditation"] + (1 - _ema) * self._smooth_medi
                        attn = int(round(self._smooth_attn))
                        medi = int(round(self._smooth_medi))
                        payload["eSense"]["attention"] = attn
                        payload["eSense"]["meditation"] = medi
                        payload_ref.update(payload)
                        self.state["attention"] = attn
                        self.state["meditation"] = medi
                        self.state["eeg_power"] = payload.get("eegPower", {})
                        self.state["eye_gaze"] = payload.get("eyeGaze", 0)
                    elif payload:
                        # Onvolledige payload: houd laatste stabiele waarden aan.
                        attn = int(round(self._smooth_attn))
                        medi = int(round(self._smooth_medi))
                        safe_pkt = {
                            "poorSignalLevel": poor_signal,
                            "eSense": {"attention": attn, "meditation": medi},
                            "eegPower": payload_ref.get("eegPower", {}),
                            "blinkStrength": payload.get("blinkStrength", 0),
                            "eyeGaze": payload.get("eyeGaze", 0),
                        }
                        payload_ref.update(safe_pkt)
                    else:
                        attn = int(round(self._smooth_attn))
                        medi = int(round(self._smooth_medi))

                    # COM-poort schrijven na elk geldig resultaat
                    if (payload or True) and com_port and com_port.is_open:
                        try:
                            raw_src = self._eeg_buf.get("AF7") or self._eeg_buf.get("TP9") or []
                            raw_wave = int(raw_src[-1]) if raw_src else 0
                            pkt = build_serial_packet(attn, medi, self.state.get("eeg_power", {}), raw_wave)
                            await loop.run_in_executor(None, _write_all_serial, com_port, pkt)
                            self.state["com_status"] = "OK"
                            serial_tx_count += 1
                        except Exception:
                            self.state["com_status"] = "FOUT"
                except Exception as loop_exc:
                    self.log(f"Loopfout hersteld: {type(loop_exc).__name__}: {loop_exc}")
                    continue

                now = loop.time()
                if now - serial_tx_mark >= 1.0:
                    self.state["com_pps"] = serial_tx_count
                    self.state["rx_pps"] = rx_count
                    self.state["rx_total"] = rx_total
                    serial_tx_count = 0
                    rx_count = 0
                    serial_tx_mark = now

        except asyncio.CancelledError:
            pass
        finally:
            self.state["com_pps"] = 0
            self.state["rx_pps"] = 0
            if com_port and com_port.is_open:
                com_port.close()
            if server:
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
            self.log("BLE disconnect afgerond; headset kan terug advertising gaan.")

    # ── Kalibratie ─────────────────────────────────────────────────────────

    def run_calibration(self, profile: dict, done_cb) -> None:
        """Start kalibratie in een aparte thread; roept done_cb(result) aan als klaar."""
        def _thread_fn() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                result = loop.run_until_complete(self._calibrate_main(profile))
            finally:
                loop.close()
            done_cb(result)

        threading.Thread(target=_thread_fn, daemon=True).start()

    async def _calibrate_main(self, profile: dict) -> dict:
        if not _IMPORTS_OK:
            self.log(f"Importfout: {_IMPORT_ERROR}")
            return {}
        assert find_muse_devices is not None
        assert MuseStreamClient is not None

        # Als de bridge al verbonden is, hergebruik dan de live BLE-stroom.
        # De Muse 2 ondersteunt maar één verbinding tegelijk.
        if self.state.get("connected") and self._calib_collecting is False:
            dev_name = self.state.get("device_name", "Muse")
            self.log(f"Kalibratie: bridge actief — gebruik live data van {dev_name}")
            return await self._calibrate_from_live(dev_name)

        # Bridge is niet actief — maak een verse BLE-verbinding.
        self.log("Kalibratie: zoeken naar Muse 2…")
        last_addr = (self.state.get("device_addr") or
                     profile.get("last_device", "")).strip()
        if last_addr:
            os.environ["MUSE_ADDRESS"] = last_addr
        elif "MUSE_ADDRESS" in os.environ:
            del os.environ["MUSE_ADDRESS"]

        devices = await find_muse_devices(timeout=12.0)
        if not devices:
            self.log("Kalibratie: geen apparaat gevonden.")
            return {}

        device = devices[0]
        self.log(f"Kalibratie: gevonden {device.name}")

        buf: dict = {ch: [] for ch in ("TP9", "AF7", "AF8", "TP10")}

        def on_eeg(data: dict) -> None:
            for ch, samp in (data.get("channels") or {}).items():
                if ch in buf and samp:
                    buf[ch].extend(samp)

        await asyncio.sleep(1.5)

        cal_client = MuseStreamClient(save_raw=False, decode_realtime=True, verbose=False)
        cal_client.on_eeg(on_eeg)

        stream_task = asyncio.create_task(
            cal_client.connect_and_stream(device.address, duration_seconds=0, preset="p21")
        )

        for _ in range(400):
            if cal_client.is_streaming:
                break
            await asyncio.sleep(0.05)

        if not cal_client.is_streaming:
            stream_task.cancel()
            self.log("Kalibratie: verbinding mislukt.")
            return {}

        result = await self._run_calib_measurement(buf, device.name)

        stream_task.cancel()
        try:
            await stream_task
        except (asyncio.CancelledError, Exception):
            pass
        return result

    async def _calibrate_from_live(self, device_name: str) -> dict:
        """Kalibratie via de al-actieve bridge-verbinding (geen tweede BLE-connect)."""
        # Reset kalibratie-buffer en zet vlag aan
        self._calib_buf = {ch: [] for ch in ("TP9", "AF7", "AF8", "TP10")}
        self._calib_collecting = True
        try:
            result = await self._run_calib_measurement(self._calib_buf, device_name)
        finally:
            self._calib_collecting = False
        return result

    async def _run_calib_measurement(self, buf: dict, device_name: str) -> dict:
        """30-seconden meting + piepen + basislijn berekening."""
        self.log("Kalibratie: doe ogen dicht en ontspan (30 seconden)…")
        loop = asyncio.get_event_loop()
        # Startpiep: oplopend
        await loop.run_in_executor(None, _beep, 880, 200)
        await asyncio.sleep(0.05)
        await loop.run_in_executor(None, _beep, 1100, 300)

        for sec in range(30, 0, -5):
            await asyncio.sleep(5.0)
            self.log(f"Kalibratie: nog {sec - 5} seconden…" if sec > 5 else "Kalibratie: bijna klaar…")

        # Eindpiep: aflopend
        await loop.run_in_executor(None, _beep, 1100, 200)
        await asyncio.sleep(0.05)
        await loop.run_in_executor(None, _beep,  880, 200)
        await asyncio.sleep(0.05)
        await loop.run_in_executor(None, _beep,  660, 400)

        # Basislijn berekenen
        per_channel: dict = {}
        for ch, samples in buf.items():
            if len(samples) >= EEG_FS:
                per_channel[ch] = {
                    "alpha": _band_power(samples, EEG_FS,  8, 13),
                    "theta": _band_power(samples, EEG_FS,  4,  8),
                    "beta":  _band_power(samples, EEG_FS, 13, 30),
                    "delta": _band_power(samples, EEG_FS,  1,  4),
                }

        if not per_channel:
            self.log("Kalibratie mislukt: onvoldoende EEG-data.")
            return {}

        avg = lambda band: sum(v[band] for v in per_channel.values()) / len(per_channel)
        result = {
            "timestamp":      datetime.datetime.now().isoformat(),
            "device":         device_name,
            "baseline_alpha": avg("alpha"),
            "baseline_theta": avg("theta"),
            "baseline_beta":  avg("beta"),
            "per_channel":    per_channel,
        }
        self.log(
            f"Kalibratie klaar!  α={result['baseline_alpha']:.4f}"
            f"  θ={result['baseline_theta']:.4f}"
            f"  β={result['baseline_beta']:.4f}"
        )
        return result

    @staticmethod
    def beep_start() -> None:
        """Startpiep buiten async-context (bijv. vanuit GUI-thread)."""
        _beep(880, 200)

    @staticmethod
    def beep_end() -> None:
        """Eindpiep buiten async-context."""
        _beep(660, 400)


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

class App(tk.Tk):
    _POLL_MS = 350

    def __init__(self) -> None:
        super().__init__()
        self.title("Muse 2 → NeuroSky Bridge")
        self.minsize(560, 580)
        self.resizable(True, True)

        # Gedeelde toestand (lichte thread-safety via GIL voor primitieven)
        self._state: dict = {
            "running":     False,
            "connected":   False,
            "device_name": "",
            "battery_pct": None,
            "status":      "Niet verbonden",
            "attention":   0,
            "meditation":  0,
            "poor_signal": 200,
            "eeg_power":   {},
            "tcp_clients": 0,
            "com_status":  "",
            "com_pps":     0,
            "rx_pps":      0,
            "rx_total":    0,
            "com_port_active": "",
        }
        self._log_q:          queue.Queue = queue.Queue()
        self._engine          = BridgeEngine(self._log_q, self._state)
        self._profile:        dict = dict(DEFAULT_PROFILE)
        self._apps:           list = load_apps()
        self._running_procs:  dict = {}   # name -> subprocess.Popen
        self._poll_tick:      int  = 0

        self._build_ui()
        self._refresh_profile_list(select_first=True)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._poll()

    # ─── Opbouw UI ────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        s = ttk.Style(self)
        s.theme_use("clam")
        s.configure("Green.TLabel", foreground="green")
        s.configure("Red.TLabel",   foreground="red")
        s.configure("Gray.TLabel",  foreground="gray")

        # Profielbalk
        top = ttk.Frame(self, padding=(8, 6))
        top.pack(fill="x")

        ttk.Label(top, text="Profiel:").pack(side="left")
        self._prof_var = tk.StringVar()
        self._prof_cb  = ttk.Combobox(top, textvariable=self._prof_var, width=22, state="readonly")
        self._prof_cb.pack(side="left", padx=4)
        self._prof_cb.bind("<<ComboboxSelected>>", self._on_profile_select)

        ttk.Button(top, text="Nieuw",       command=self._new_profile).pack(side="left", padx=2)
        ttk.Button(top, text="Opslaan",     command=self._save_profile).pack(side="left", padx=2)
        ttk.Button(top, text="Verwijderen", command=self._delete_profile).pack(side="left", padx=2)

        ttk.Separator(self, orient="horizontal").pack(fill="x")

        # Status-balk
        sb = ttk.Frame(self, padding=(8, 4))
        sb.pack(fill="x")
        ttk.Label(sb, text="Status:").pack(side="left")
        self._status_lbl = ttk.Label(sb, text="Niet verbonden", foreground="red", width=24)
        self._status_lbl.pack(side="left", padx=4)
        ttk.Label(sb, text="Apparaat:").pack(side="left", padx=(12, 0))
        self._device_lbl = ttk.Label(sb, text="—", width=16, anchor="w")
        self._device_lbl.pack(side="left", padx=4)
        ttk.Label(sb, text="Batterij:").pack(side="left", padx=(6, 0))
        self._battery_bar = ttk.Progressbar(sb, maximum=100, length=92, mode="determinate")
        self._battery_bar.pack(side="left", padx=(4, 4))
        self._battery_lbl = ttk.Label(sb, text="—", width=4, anchor="w")
        self._battery_lbl.pack(side="left")
        ttk.Label(sb, text="Signaal:").pack(side="left", padx=(10, 0))
        self._signal_lbl = ttk.Label(sb, text="—", width=12, anchor="w", foreground="gray")
        self._signal_lbl.pack(side="left", padx=(4, 0))

        ttk.Separator(self, orient="horizontal").pack(fill="x")

        # Tabs
        self._nb = ttk.Notebook(self)
        self._nb.pack(fill="both", expand=True, padx=6, pady=4)

        tab_bridge   = ttk.Frame(self._nb, padding=10)
        tab_calib    = ttk.Frame(self._nb, padding=10)
        tab_settings = ttk.Frame(self._nb, padding=10)
        tab_apps     = ttk.Frame(self._nb, padding=10)
        self._nb.add(tab_bridge,   text="  Bridge  ")
        self._nb.add(tab_calib,    text="  Kalibratie  ")
        self._nb.add(tab_settings, text="  Instellingen  ")
        self._nb.add(tab_apps,     text="  App Lijst  ")

        self._build_bridge_tab(tab_bridge)
        self._build_calib_tab(tab_calib)
        self._build_settings_tab(tab_settings)
        self._build_apps_tab(tab_apps)

    # ── Bridge-tab ────────────────────────────────────────────────────────

    def _build_bridge_tab(self, f: ttk.Frame) -> None:
        # Knoppen
        btn_f = ttk.Frame(f)
        btn_f.pack(fill="x", pady=(0, 6))
        self._btn_start = ttk.Button(btn_f, text="▶  Start Bridge", command=self._start_bridge, width=18)
        self._btn_start.pack(side="left", padx=(0, 6))
        self._btn_stop  = ttk.Button(btn_f, text="■  Stop Bridge",  command=self._stop_bridge,  width=18, state="disabled")
        self._btn_stop.pack(side="left")

        # App starten
        af = ttk.LabelFrame(f, text="App starten", padding=(8, 4))
        af.pack(fill="x", pady=(0, 6))
        self._launch_var = tk.StringVar()
        self._launch_cb  = ttk.Combobox(af, textvariable=self._launch_var, width=26, state="readonly")
        self._launch_cb.pack(side="left", padx=(0, 4))
        ttk.Button(af, text="Start", width=8,  command=self._launch_selected_bridge).pack(side="left", padx=2)
        ttk.Button(af, text="Stop",  width=8,  command=self._stop_selected_bridge).pack(side="left", padx=2)
        self._launch_status_lbl = ttk.Label(af, text="", foreground="gray", width=20)
        self._launch_status_lbl.pack(side="left", padx=8)
        self._refresh_launch_cb()

        # Meters
        mf = ttk.LabelFrame(f, text="Live waarden", padding=8)
        mf.pack(fill="x", pady=4)

        self._attn_var   = tk.IntVar(value=0)
        self._medi_var   = tk.IntVar(value=0)
        self._sv_attn_sc = tk.StringVar(value="1.3")
        self._sv_medi_sc = tk.StringVar(value="1.3")

        self._build_meter(mf, "Aandacht",  self._attn_var, row=0)
        ttk.Label(mf, text="Schaal:", foreground="gray").grid(row=0, column=3, sticky="e", padx=(14, 2))
        ttk.Spinbox(mf, textvariable=self._sv_attn_sc, from_=0.5, to=2.0,
                    increment=0.1, width=5, format="%.1f").grid(row=0, column=4, sticky="w")

        self._build_meter(mf, "Meditatie", self._medi_var, row=1)
        ttk.Label(mf, text="Schaal:", foreground="gray").grid(row=1, column=3, sticky="e", padx=(14, 2))
        ttk.Spinbox(mf, textvariable=self._sv_medi_sc, from_=0.5, to=2.0,
                    increment=0.1, width=5, format="%.1f").grid(row=1, column=4, sticky="w")

        # Verbindings-info
        cf = ttk.LabelFrame(f, text="Verbindingen", padding=8)
        cf.pack(fill="x", pady=4)

        ttk.Label(cf, text="TCP:").grid(row=0, column=0, sticky="w")
        self._tcp_addr_lbl  = ttk.Label(cf, text="—", width=24)
        self._tcp_addr_lbl.grid(row=0, column=1, sticky="w", padx=8)
        ttk.Label(cf, text="Verbonden apps:").grid(row=0, column=2, sticky="w")
        self._tcp_apps_lbl  = ttk.Label(cf, text="0")
        self._tcp_apps_lbl.grid(row=0, column=3, sticky="w", padx=8)

        ttk.Label(cf, text="COM:").grid(row=1, column=0, sticky="w")
        self._com_port_lbl  = ttk.Label(cf, text="—", width=24)
        self._com_port_lbl.grid(row=1, column=1, sticky="w", padx=8)
        ttk.Label(cf, text="Status:").grid(row=1, column=2, sticky="w")
        self._com_status_lbl = ttk.Label(cf, text="—")
        self._com_status_lbl.grid(row=1, column=3, sticky="w", padx=8)

        ttk.Label(cf, text="COM uitstuur:").grid(row=2, column=0, sticky="w")
        self._com_pps_lbl = ttk.Label(cf, text="0 pkt/s", width=24)
        self._com_pps_lbl.grid(row=2, column=1, sticky="w", padx=8)

        ttk.Label(cf, text="Muse ontvangst:").grid(row=3, column=0, sticky="w")
        self._rx_pps_lbl = ttk.Label(cf, text="0 pkt/s  (totaal 0)", width=24)
        self._rx_pps_lbl.grid(row=3, column=1, sticky="w", padx=8)

        # Log
        lf = ttk.LabelFrame(f, text="Log", padding=4)
        lf.pack(fill="both", expand=True, pady=4)

        self._log_text = tk.Text(lf, height=9, state="disabled", wrap="word",
                                 font=("Consolas", 9), bg="#f8f8f8")
        sb_log = ttk.Scrollbar(lf, command=self._log_text.yview)
        self._log_text.configure(yscrollcommand=sb_log.set)
        self._log_text.pack(side="left", fill="both", expand=True)
        sb_log.pack(side="right", fill="y")

    def _build_meter(self, parent: tk.Misc, label: str, var: tk.IntVar, row: int) -> None:
        ttk.Label(parent, text=label, width=12).grid(row=row, column=0, sticky="w")
        bar = ttk.Progressbar(parent, variable=var, maximum=99, length=280)
        bar.grid(row=row, column=1, padx=6, pady=3)
        ttk.Label(parent, textvariable=var, width=4).grid(row=row, column=2, sticky="w")

    # ── Kalibratie-tab ────────────────────────────────────────────────────

    def _build_calib_tab(self, f: ttk.Frame) -> None:
        ttk.Label(
            f,
            text=(
                "De kalibratie meet je persoonlijke EEG-basislijn (ruststand).\n"
                "Dit verbetert de nauwkeurigheid van de attention- en meditatie-waarden.\n\n"
                "Zorg dat je Muse 2 aan hebt en goed past.\n"
                "Doe je ogen dicht en ontspan gedurende 30 seconden."
            ),
            justify="left",
        ).pack(anchor="w", pady=(0, 10))

        btn_f = ttk.Frame(f)
        btn_f.pack(fill="x")
        self._btn_calib = ttk.Button(
            btn_f, text="▶  Start kalibratie  (30 seconden)",
            command=self._start_calibration,
        )
        self._btn_calib.pack(side="left")

        self._calib_status_lbl = ttk.Label(f, text="", foreground="gray")
        self._calib_status_lbl.pack(anchor="w", pady=6)

        res_f = ttk.LabelFrame(f, text="Huidig kalibratie-profiel", padding=8)
        res_f.pack(fill="x", pady=4)
        self._calib_result_lbl = ttk.Label(res_f, text="Geen kalibratie in dit profiel.",
                                            foreground="gray", justify="left")
        self._calib_result_lbl.pack(anchor="w")

        ttk.Button(f, text="Kalibratie wissen uit profiel",
                   command=self._clear_calibration).pack(anchor="w", pady=(8, 0))

        self._update_calib_display()

    # ── App Lijst tab ────────────────────────────────────────────────────────────────

    def _build_apps_tab(self, f: ttk.Frame) -> None:
        # Treeview
        tree_f = ttk.Frame(f)
        tree_f.pack(fill="both", expand=True)

        cols = ("name", "path", "args", "conn", "type", "status")
        self._apps_tree = ttk.Treeview(tree_f, columns=cols, show="headings", height=14,
                                       selectmode="browse")
        self._apps_tree.heading("name",   text="Naam")
        self._apps_tree.heading("path",   text="Pad")
        self._apps_tree.heading("args",   text="Argumenten")
        self._apps_tree.heading("conn",   text="Verbinding")
        self._apps_tree.heading("type",   text="Type")
        self._apps_tree.heading("status", text="Status")
        self._apps_tree.column("name",   width=130, minwidth=80,  stretch=False)
        self._apps_tree.column("path",   width=260, minwidth=100, stretch=True)
        self._apps_tree.column("args",   width=80,  minwidth=40,  stretch=False)
        self._apps_tree.column("conn",   width=60,  minwidth=50,  stretch=False)
        self._apps_tree.column("type",   width=55,  minwidth=40,  stretch=False)
        self._apps_tree.column("status", width=60,  minwidth=40,  stretch=False)
        self._apps_tree.tag_configure("running", foreground="green")

        sb_tree = ttk.Scrollbar(tree_f, command=self._apps_tree.yview)
        self._apps_tree.configure(yscrollcommand=sb_tree.set)
        self._apps_tree.pack(side="left", fill="both", expand=True)
        sb_tree.pack(side="left", fill="y")

        # Knoppen
        btn_f = ttk.Frame(f)
        btn_f.pack(fill="x", pady=(6, 0))
        ttk.Button(btn_f, text="+ Toevoegen",  command=self._add_app,    width=14).pack(side="left", padx=2)
        ttk.Button(btn_f, text="Bewerken",     command=self._edit_app,   width=12).pack(side="left", padx=2)
        ttk.Button(btn_f, text="Verwijderen",  command=self._delete_app, width=12).pack(side="left", padx=2)
        ttk.Separator(btn_f, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(btn_f, text="Start",        command=self._launch_selected_tree, width=8).pack(side="left", padx=2)
        ttk.Button(btn_f, text="Stop",         command=self._stop_selected_tree,   width=8).pack(side="left", padx=2)

        self._refresh_apps_tree()

    # ── Instellingen tab ──────────────────────────────────────────────────────────

    def _build_settings_tab(self, f: ttk.Frame) -> None:
        self._sv_tcp_host  = tk.StringVar()
        self._sv_tcp_port  = tk.StringVar()
        self._sv_com_port  = tk.StringVar()
        self._sv_eeg_win   = tk.StringVar()
        self._sv_last_dev  = tk.StringVar()

        rows = [
            ("TCP host:",              self._sv_tcp_host, "IP-adres voor de ThinkGear TCP-server  (altijd actief)"),
            ("TCP poort:",             self._sv_tcp_port, "Standaard: 13854  (altijd actief naast COM)"),
            ("COM poort:",             self._sv_com_port, "Bijv. COM10  (leeg = COM uitgeschakeld, TCP blijft actief)"),
            ("EEG venster (s):",       self._sv_eeg_win,  "FFT-venster in seconden  (1–4)"),
            ("Laatste apparaat MAC:",  self._sv_last_dev, "Leeg = automatisch scannen"),
        ]

        for i, (label, var, hint) in enumerate(rows):
            ttk.Label(f, text=label).grid(row=i, column=0, sticky="w", pady=3)
            ttk.Entry(f, textvariable=var, width=22).grid(row=i, column=1, sticky="w", padx=8, pady=3)
            ttk.Label(f, text=hint, foreground="gray").grid(row=i, column=2, sticky="w", padx=4)

        if not HAS_SERIAL:
            ttk.Label(
                f,
                text="⚠  pyserial niet geïnstalleerd — COM-poort niet beschikbaar.\n"
                     "   Installeer met:  pip install pyserial",
                foreground="orange",
            ).grid(row=len(rows), column=0, columnspan=3, sticky="w", pady=8)

        ttk.Button(
            f, text="Instellingen toepassen",
            command=self._apply_settings,
        ).grid(row=len(rows) + 1, column=0, columnspan=2, sticky="w", pady=8)

        self._sync_settings_to_ui()

    # ─── Profiel-beheer ───────────────────────────────────────────────────

    def _refresh_profile_list(self, select_first: bool = False) -> None:
        profiles = list_profiles()
        if not profiles:
            save_profile("Standaard", DEFAULT_PROFILE)
            profiles = ["Standaard"]
        self._prof_cb["values"] = profiles
        if select_first or self._prof_var.get() not in profiles:
            self._prof_var.set(profiles[0])
            self._load_profile(profiles[0])

    def _load_profile(self, name: str) -> None:
        try:
            self._profile = load_profile(name)
        except Exception:
            self._profile = dict(DEFAULT_PROFILE)
            self._profile["name"] = name
        self._sync_settings_to_ui()
        self._update_calib_display()
        self._update_conn_labels()

    def _sync_settings_to_ui(self) -> None:
        p = self._profile
        self._sv_tcp_host.set(p.get("tcp_host",         "127.0.0.1"))
        self._sv_tcp_port.set(str(p.get("tcp_port",     13854)))
        self._sv_com_port.set(p.get("com_port",         ""))
        self._sv_attn_sc.set( str(p.get("attention_scale",  1.3)))
        self._sv_medi_sc.set( str(p.get("meditation_scale", 1.3)))
        self._sv_eeg_win.set( str(p.get("eeg_window_secs",  2)))
        self._sv_last_dev.set(p.get("last_device",      ""))

    def _collect_settings_from_ui(self) -> dict:
        p = dict(self._profile)
        try:
            p["tcp_host"]         = self._sv_tcp_host.get().strip()
            p["tcp_port"]         = int(self._sv_tcp_port.get().strip())
            p["com_port"]         = self._sv_com_port.get().strip()
            p["attention_scale"]  = float(self._sv_attn_sc.get().strip())
            p["meditation_scale"] = float(self._sv_medi_sc.get().strip())
            p["eeg_window_secs"]  = int(self._sv_eeg_win.get().strip())
            p["last_device"]      = self._sv_last_dev.get().strip()
        except ValueError:
            pass
        return p

    def _on_profile_select(self, _event=None) -> None:
        self._load_profile(self._prof_var.get())

    def _new_profile(self) -> None:
        name = simpledialog.askstring("Nieuw profiel", "Naam voor het nieuwe profiel:", parent=self)
        if not name or not name.strip():
            return
        name = name.strip()
        new_p = dict(DEFAULT_PROFILE)
        new_p["name"] = name
        save_profile(name, new_p)
        self._profile = new_p
        self._refresh_profile_list()
        self._prof_var.set(name)
        self._sync_settings_to_ui()
        self._update_calib_display()

    def _save_profile(self) -> None:
        p    = self._collect_settings_from_ui()
        name = self._prof_var.get()
        save_profile(name, p)
        self._profile = p
        messagebox.showinfo("Opgeslagen", f"Profiel '{name}' opgeslagen.", parent=self)

    def _delete_profile(self) -> None:
        name = self._prof_var.get()
        if name == "Standaard":
            messagebox.showwarning("Niet mogelijk",
                                   "Het standaard-profiel kan niet verwijderd worden.", parent=self)
            return
        if not messagebox.askyesno("Verwijderen", f"Profiel '{name}' verwijderen?", parent=self):
            return
        delete_profile(name)
        self._refresh_profile_list(select_first=True)

    # ─── App-beheer ───────────────────────────────────────────────────────

    def _refresh_launch_cb(self) -> None:
        names = [a["name"] for a in self._apps]
        self._launch_cb["values"] = names
        if names and self._launch_var.get() not in names:
            self._launch_var.set(names[0])

    def _refresh_apps_tree(self) -> None:
        # Huidige selectie onthouden
        sel_name = self._selected_app_name()

        _CONN_LABEL = {"ble": "BLE", "tcp": "TCP", "com": "COM", "none": "—"}

        self._apps_tree.delete(*self._apps_tree.get_children())
        for app in self._apps:
            name   = app["name"]
            ptype  = "Python" if app.get("python", True) else "EXE"
            conn   = _CONN_LABEL.get(app.get("conn", "ble"), app.get("conn", "BLE"))
            proc   = self._running_procs.get(name)
            status = "Actief" if (proc and proc.poll() is None) else ""
            tags   = ("running",) if status == "Actief" else ()
            iid = self._apps_tree.insert("", "end",
                values=(name, app["path"], app.get("args", ""), conn, ptype, status),
                tags=tags)
            # Selectie herstellen
            if name == sel_name:
                self._apps_tree.selection_set(iid)
                self._apps_tree.see(iid)

    def _selected_app_name(self) -> Optional[str]:
        sel = self._apps_tree.selection()
        if not sel:
            return None
        return self._apps_tree.item(sel[0], "values")[0]

    def _add_app(self) -> None:
        result = self._show_app_dialog()
        if result:
            if any(a["name"] == result["name"] for a in self._apps):
                messagebox.showwarning("Naam bestaat al",
                    f"Er bestaat al een app met de naam '{result['name']}'.", parent=self)
                return
            self._apps.append(result)
            save_apps(self._apps)
            self._refresh_apps_tree()
            self._refresh_launch_cb()

    def _edit_app(self) -> None:
        name = self._selected_app_name()
        if not name:
            messagebox.showinfo("Selecteer een app", "Selecteer eerst een app in de lijst.", parent=self)
            return
        idx = next((i for i, a in enumerate(self._apps) if a["name"] == name), None)
        if idx is None:
            return
        result = self._show_app_dialog(dict(self._apps[idx]))
        if result:
            old_name = self._apps[idx]["name"]
            if old_name != result["name"] and old_name in self._running_procs:
                self._running_procs[result["name"]] = self._running_procs.pop(old_name)
            self._apps[idx] = result
            save_apps(self._apps)
            self._refresh_apps_tree()
            self._refresh_launch_cb()

    def _delete_app(self) -> None:
        name = self._selected_app_name()
        if not name:
            messagebox.showinfo("Selecteer een app", "Selecteer eerst een app in de lijst.", parent=self)
            return
        if not messagebox.askyesno("Verwijderen", f"App '{name}' verwijderen uit de lijst?", parent=self):
            return
        self._apps = [a for a in self._apps if a["name"] != name]
        save_apps(self._apps)
        self._refresh_apps_tree()
        self._refresh_launch_cb()

    def _launch_app(self, name: str) -> None:
        app = next((a for a in self._apps if a["name"] == name), None)
        if not app:
            return
        proc = self._running_procs.get(name)
        if proc and proc.poll() is None:
            return  # al actief

        # Stop de bridge automatisch als de app via BLE verbindt en de bridge actief is
        conn = app.get("conn", "ble")
        if self._engine.is_running() and conn == "ble":
            self._engine.stop()
            self._btn_stop.config(state="disabled")
            self._btn_start.config(state="normal")
            self._append_log(f"Bridge automatisch gestopt voor '{name}' (BLE vrijgegeven).")

        path = app["path"]
        if not os.path.isabs(path):
            path = os.path.join(_BASE, path)
        # Vervang {profile} in args door de naam van het actieve profiel
        active_profile_name = self._profile.get("name", "").strip()
        args_str = app.get("args", "").strip()
        if active_profile_name:
            args_str = args_str.replace("{profile}", active_profile_name)
        args = shlex.split(args_str) if args_str else []
        try:
            is_python = app.get("python", True)
            cmd = ([sys.executable, path] + args) if is_python else ([path] + args)
            launch_env = os.environ.copy()
            launch_env["AMUSED_CONN"] = str(conn).lower()
            launch_env["AMUSED_TCP_HOST"] = str(self._profile.get("tcp_host", "127.0.0.1"))
            launch_env["AMUSED_TCP_PORT"] = str(int(self._profile.get("tcp_port", 13854)))

            # External Windows apps (NeuroSky tools) often load DLLs via
            # relative paths like "./ThinkGear.dll" and therefore require
            # their own folder as working directory.
            launch_cwd = _BASE if is_python else os.path.dirname(path)

            proc = subprocess.Popen(cmd, cwd=launch_cwd, env=launch_env)
            self._running_procs[name] = proc
            ts = datetime.datetime.now().strftime("%H:%M:%S")
            self._append_log(f"[{ts}]  [{name}] gestart (PID {proc.pid})")
        except Exception as exc:
            messagebox.showerror("Start mislukt", f"Kon '{name}' niet starten:\n{exc}", parent=self)

    def _stop_app(self, name: str) -> None:
        proc = self._running_procs.get(name)
        if proc and proc.poll() is None:
            proc.terminate()

    def _launch_selected_bridge(self) -> None:
        name = self._launch_var.get()
        if name:
            self._launch_app(name)

    def _stop_selected_bridge(self) -> None:
        name = self._launch_var.get()
        if name:
            self._stop_app(name)

    def _launch_selected_tree(self) -> None:
        name = self._selected_app_name()
        if name:
            self._launch_app(name)
            self._refresh_apps_tree()

    def _stop_selected_tree(self) -> None:
        name = self._selected_app_name()
        if name:
            self._stop_app(name)

    def _show_app_dialog(self, app: Optional[dict] = None) -> Optional[dict]:
        is_new = app is None
        dlg    = tk.Toplevel(self)
        dlg.title("App toevoegen" if is_new else "App bewerken")
        dlg.resizable(True, False)
        dlg.grab_set()
        dlg.transient(self)

        sv_name   = tk.StringVar(value=app["name"]             if app else "")
        sv_path   = tk.StringVar(value=app["path"]             if app else "")
        sv_args   = tk.StringVar(value=app.get("args", "")     if app else "")
        bv_python = tk.BooleanVar(value=app.get("python", True) if app else True)
        sv_conn   = tk.StringVar(value=app.get("conn", "ble")   if app else "ble")

        _CONN_OPTS = [
            ("ble",  "BLE  (direct naar Muse — stopt bridge bij conflict)"),
            ("tcp",  "TCP  (verbindt via bridge op localhost:13854)"),
            ("com",  "COM  (verbindt via bridge op COM-poort)"),
            ("none", "Geen (geen verbinding nodig / eigen instelling)"),
        ]

        ttk.Label(dlg, text="Naam:").grid(row=0, column=0, sticky="w", padx=8, pady=4)
        ttk.Entry(dlg, textvariable=sv_name, width=44).grid(
            row=0, column=1, columnspan=2, sticky="ew", padx=8, pady=4
        )

        ttk.Label(dlg, text="Pad:").grid(row=1, column=0, sticky="w", padx=8, pady=4)
        ttk.Entry(dlg, textvariable=sv_path, width=44).grid(
            row=1, column=1, sticky="ew", padx=8, pady=4
        )

        def browse():
            p = filedialog.askopenfilename(
                parent=dlg, title="Selecteer script of exe",
                filetypes=[("Python scripts", "*.py"),
                           ("Uitvoerbare bestanden", "*.exe"),
                           ("Alle bestanden", "*.*")],
                initialdir=_BASE,
            )
            if p:
                try:
                    p = os.path.relpath(p, _BASE).replace("\\", "/")
                except ValueError:
                    pass
                sv_path.set(p)

        ttk.Button(dlg, text="…", width=3, command=browse).grid(row=1, column=2, padx=(0, 8), pady=4)

        ttk.Label(dlg, text="Argumenten:").grid(row=2, column=0, sticky="w", padx=8, pady=4)
        ttk.Entry(dlg, textvariable=sv_args, width=44).grid(
            row=2, column=1, columnspan=2, sticky="ew", padx=8, pady=4
        )

        ttk.Checkbutton(dlg, text="Python script  (start met huidige Python-interpreter)",
                        variable=bv_python).grid(row=3, column=0, columnspan=3, sticky="w", padx=8, pady=4)

        ttk.Label(dlg, text="Verbinding:").grid(row=4, column=0, sticky="w", padx=8, pady=4)
        conn_cb = ttk.Combobox(
            dlg, textvariable=sv_conn, state="readonly", width=44,
            values=[v for _, v in _CONN_OPTS],
        )
        conn_cb.grid(row=4, column=1, columnspan=2, sticky="ew", padx=8, pady=4)
        # Zet combobox op beschrijving i.p.v. sleutel
        _key2desc = {k: d for k, d in _CONN_OPTS}
        _desc2key = {d: k for k, d in _CONN_OPTS}
        conn_cb.set(_key2desc.get(sv_conn.get(), _CONN_OPTS[0][1]))

        result: list = [None]

        def on_ok():
            name = sv_name.get().strip()
            path = sv_path.get().strip()
            if not name or not path:
                messagebox.showwarning("Ontbrekende invoer",
                    "Naam en pad zijn verplicht.", parent=dlg)
                return
            conn_key = _desc2key.get(conn_cb.get(), "ble")
            result[0] = {"name": name, "path": path,
                         "args": sv_args.get().strip(),
                         "python": bv_python.get(),
                         "conn": conn_key}
            dlg.destroy()

        btn_f = ttk.Frame(dlg)
        btn_f.grid(row=5, column=0, columnspan=3, pady=8)
        ttk.Button(btn_f, text="OK",        command=on_ok,       width=10).pack(side="left", padx=4)
        ttk.Button(btn_f, text="Annuleren", command=dlg.destroy, width=10).pack(side="left", padx=4)

        dlg.columnconfigure(1, weight=1)
        dlg.wait_window()
        return result[0]

    def _start_bridge(self) -> None:
        p = self._collect_settings_from_ui()
        self._profile = p
        self._state["status"] = "Starten…"
        self._engine.start(p)
        self._btn_start.config(state="disabled")
        self._btn_stop.config(state="normal")
        self._update_conn_labels()

    def _stop_bridge(self) -> None:
        self._state["status"] = "Gestopt"
        self._engine.stop()
        self._btn_stop.config(state="disabled")

    # ─── Kalibratie ───────────────────────────────────────────────────────

    def _start_calibration(self) -> None:
        self._btn_calib.config(state="disabled")
        self._calib_status_lbl.config(text="Kalibratie bezig… (30 s)", foreground="blue")
        p = self._collect_settings_from_ui()

        def on_done(result: dict) -> None:
            self.after(0, lambda: self._on_calib_done(result))

        self._engine.run_calibration(p, on_done)

    def _on_calib_done(self, result: dict) -> None:
        self._btn_calib.config(state="normal")
        if result:
            self._profile["calibration"] = result
            self._calib_status_lbl.config(text="Kalibratie geslaagd!", foreground="green")
            self._update_calib_display()
            if messagebox.askyesno("Opslaan?",
                                   "Kalibratie opslaan in het huidige profiel?", parent=self):
                self._save_profile()
        else:
            self._calib_status_lbl.config(text="Kalibratie mislukt.", foreground="red")

    def _clear_calibration(self) -> None:
        if messagebox.askyesno("Wissen",
                               "Kalibratie-data verwijderen uit dit profiel?", parent=self):
            self._profile["calibration"] = {}
            self._update_calib_display()
            self._calib_status_lbl.config(text="Kalibratie gewist.", foreground="gray")

    def _update_calib_display(self) -> None:
        calib = self._profile.get("calibration", {})
        if calib:
            ts  = calib.get("timestamp", "")[:16].replace("T", "  ")
            dev = calib.get("device", "?")
            a   = calib.get("baseline_alpha", 0)
            t   = calib.get("baseline_theta", 0)
            b   = calib.get("baseline_beta",  0)
            self._calib_result_lbl.config(
                foreground="black",
                text=(
                    f"Apparaat : {dev}\n"
                    f"Gemeten  : {ts}\n"
                    f"α (alfa) : {a:.5f}\n"
                    f"θ (theta): {t:.5f}\n"
                    f"β (bèta) : {b:.5f}"
                ),
            )
        else:
            self._calib_result_lbl.config(
                text="Geen kalibratie in dit profiel.", foreground="gray"
            )

    # ─── Instellingen ─────────────────────────────────────────────────────

    def _apply_settings(self) -> None:
        self._profile = self._collect_settings_from_ui()
        self._update_conn_labels()
        messagebox.showinfo("Toegepast",
                            "Instellingen toegepast.\n(Gebruik 'Opslaan' om ze permanent te bewaren.)",
                            parent=self)

    def _update_conn_labels(self) -> None:
        h    = self._profile.get("tcp_host", "127.0.0.1")
        port = self._profile.get("tcp_port", 13854)
        self._tcp_addr_lbl.config(text=f"{h}:{port}")
        com = self._profile.get("com_port", "")
        self._com_port_lbl.config(text=com if com else "—")

    # ─── Poll (GUI refreshen vanuit achtergrond) ───────────────────────────

    def _poll(self) -> None:
        try:
            # Log-berichten uit de achtergrond
            while not self._log_q.empty():
                try:
                    self._append_log(self._log_q.get_nowait())
                except queue.Empty:
                    break

            s         = self._state
            connected = s.get("connected", False)
            status    = s.get("status", "Niet verbonden")
            device    = s.get("device_name", "")

            # Status-label
            if connected:
                self._status_lbl.config(text="Verbonden", foreground="green")
            elif self._engine.is_running():
                self._status_lbl.config(text=status, foreground="orange")
            else:
                self._status_lbl.config(text=status, foreground="gray" if status == "Standby" else "red")
                # Herstel start-knop als engine klaar is
                if str(self._btn_start.cget("state")) == "disabled":
                    self._btn_start.config(state="normal")
                    self._btn_stop.config(state="disabled")

            self._device_lbl.config(text=device or "—")
            battery = s.get("battery_pct")
            if isinstance(battery, int):
                self._battery_bar.config(value=battery)
                self._battery_lbl.config(text=f"{battery}%")
            else:
                self._battery_bar.config(value=0)
                self._battery_lbl.config(text="—")

            poor_signal = int(s.get("poor_signal", 200))
            quality_pct = int(max(0, min(100, round((200 - poor_signal) / 2))))
            if not connected:
                self._signal_lbl.config(text="—", foreground="gray")
            elif poor_signal <= 60:
                self._signal_lbl.config(text=f"Goed ({quality_pct}%)", foreground="green")
            elif poor_signal <= 120:
                self._signal_lbl.config(text=f"Matig ({quality_pct}%)", foreground="orange")
            else:
                self._signal_lbl.config(text=f"Slecht ({quality_pct}%)", foreground="red")

            # Meters
            self._attn_var.set(s.get("attention", 0))
            self._medi_var.set(s.get("meditation", 0))

            # TCP / COM
            self._tcp_apps_lbl.config(text=str(s.get("tcp_clients", 0)))
            cs    = s.get("com_status", "")
            color = "green" if cs == "OK" else "red" if cs == "FOUT" else "black"
            self._com_status_lbl.config(text=cs or "—", foreground=color)
            self._com_pps_lbl.config(text=f"{int(s.get('com_pps', 0))} pkt/s")
            self._rx_pps_lbl.config(
                text=f"{int(s.get('rx_pps', 0))} pkt/s  (totaal {int(s.get('rx_total', 0))})"
            )
            active_com = s.get("com_port_active", "")
            if active_com:
                self._com_port_lbl.config(text=active_com)

            # App-processen: opruimen beëindigde processen
            for pname in [n for n, p in self._running_procs.items() if p.poll() is not None]:
                del self._running_procs[pname]

            # Launcher-status in bridge-tab
            sel = self._launch_var.get()
            if sel:
                proc = self._running_procs.get(sel)
                if proc and proc.poll() is None:
                    self._launch_status_lbl.config(text="Actief", foreground="green")
                else:
                    self._launch_status_lbl.config(text="Gestopt", foreground="gray")

            # Treeview periodiek verversen (elke ~2 seconden)
            self._poll_tick += 1
            if self._poll_tick % 6 == 0:
                self._refresh_apps_tree()

        except Exception as exc:
            # Nooit een uitzondering uit de poll laten ontsnappen naar tkinter
            try:
                self._append_log(f"[poll-fout] {exc}")
            except Exception:
                pass
        finally:
            # Altijd opnieuw inplannen, ook na een fout
            self.after(self._POLL_MS, self._poll)

    def _append_log(self, msg: str) -> None:
        self._log_text.config(state="normal")
        self._log_text.insert("end", msg + "\n")
        self._log_text.see("end")
        self._log_text.config(state="disabled")

    def _on_close(self) -> None:
        """Sluit de app netjes af: stop de bridge en alle gestarte processen."""
        self._btn_start.config(state="disabled")
        self._btn_stop.config(state="disabled")
        self._engine.stop()

        def _finish_close() -> None:
            if self._engine.is_running():
                self.after(100, _finish_close)
                return

            for proc in self._running_procs.values():
                try:
                    if proc.poll() is None:
                        proc.terminate()
                except Exception:
                    pass
            self.destroy()

        _finish_close()


# ---------------------------------------------------------------------------
# Entry-point
# ---------------------------------------------------------------------------

def main() -> None:
    # Gebruik op Windows de SelectorEventLoop om WinRT/tkinter-conflicten
    # (nep-KeyboardInterrupt in mainloop) te voorkomen.
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    if not _IMPORTS_OK:
        root = tk.Tk()
        root.title("Importfout — MuseNeuroBridge")
        tk.Label(
            root,
            text=(
                f"Importfout:\n{_IMPORT_ERROR}\n\n"
                "Zorg dat je de app start vanuit de AMused-projectmap,\n"
                "of dat de modules beschikbaar zijn in de exe-bundle."
            ),
            padx=24, pady=24, justify="left", fg="red",
        ).pack()
        root.mainloop()
        return

    app = App()
    try:
        app.mainloop()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
