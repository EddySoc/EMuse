"""
Sensor Launcher GUI
Kies een sensor (EEG, Hart, Beweging) en start het bijbehorende voorbeeld.
"""

import sys
import os
import subprocess
import asyncio

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) + "/..")  # noqa
import muse_calibration as cal  # noqa

# Fix Windows Qt/Bleak conflict
try:
    from bleak.backends.winrt.util import allow_sta
    allow_sta()
except (ImportError, AttributeError, OSError):
    pass

from pyqtgraph.Qt import QtCore, QtWidgets, QtGui

EXAMPLES_DIR = os.path.dirname(os.path.abspath(__file__))
PYTHON_EXE = sys.executable  # Gebruik dezelfde Python als waarmee dit script draait

# -------------------------------------------------------------------
# Sensor definities
# -------------------------------------------------------------------
SENSORS = [
    {
        "key": "eeg",
        "label": "Hersengolven",
        "sublabel": "EEG",
        "color": "#3A7BD5",
        "hover_color": "#2563C0",
        "description": (
            "Meet hersenactiviteit via elektro-encefalografie (EEG).\n"
            "De Muse S heeft 4 elektroden: TP9, AF7, AF8, TP10.\n\n"
            "Kies een weergavemodus:"
        ),
        "examples": [
            {
                "name": "▶  Stream — console",
                "file": "eeg_stream.py",
                "desc": "Verbindt met de Muse en toont amplitude & frequentie per kanaal in de console.",
            },
            {
                "name": "📊 Visual — frequentiebanden",
                "file": "eeg_visual.py",
                "desc": "Real-time staafdiagrammen van delta, theta, alpha, beta en gamma per kanaal.",
            },
            {
                "name": "📊 Visual — dominante frequentie",
                "file": "09_frequency_display.py",
                "desc": "Toont de dominante frequentie per kanaal als grote getallen — stabiel en duidelijk.",
            },
            {
                "name": "📊 Visual — oogbewegingen",
                "file": "08_eye_movement.py",
                "desc": "Detecteert links/rechts kijken, knipperingen en ogen open/dicht via AF7 en AF8.",
            },
        ],
    },
    {
        "key": "hart",
        "label": "Hartslag",
        "sublabel": "PPG",
        "color": "#E53935",
        "hover_color": "#C62828",
        "description": (
            "Meet hartslag en hartslagvariabiliteit (HRV)\n"
            "via fotoplethysmografie (PPG).\n\n"
            "Kies een weergavemodus:"
        ),
        "examples": [
            {
                "name": "▶  Stream — console",
                "file": "heart_stream.py",
                "desc": "Drukt hartslag (BPM) en HRV af in de console — geen venster nodig.",
            },
            {
                "name": "📊 Visual — hartslag monitor",
                "file": "heart_visual.py",
                "desc": "Groot BPM-getal, trendpijl, hartslagzone en historiek-grafiek.",
            },
        ],
    },
    {
        "key": "beweging",
        "label": "Beweging",
        "sublabel": "IMU",
        "color": "#43A047",
        "hover_color": "#2E7D32",
        "description": (
            "Meet hoofd-beweging via de ingebouwde versnellingsmeter\n"
            "en gyroscoop (IMU).\n\n"
            "Kies een weergavemodus:"
        ),
        "examples": [
            {
                "name": "▶  Stream — console",
                "file": "movement_stream.py",
                "desc": "Toont accel & gyro-waarden per as en detecteert stilstand / beweging / schudden.",
            },
            {
                "name": "📊 Visual — bewegingsmonitor",
                "file": "movement_visual.py",
                "desc": "Scrollende grafieken van accel X/Y/Z, gyro X/Y/Z en totale bewegingsmagnitude.",
            },
        ],
    },
    {
        "key": "neurofeedback",
        "label": "Neurofeedback",
        "sublabel": "ADHD",
        "color": "#7B1FA2",
        "hover_color": "#6A1B9A",
        "description": (
            "Neurofeedback-training op basis van het theta/bèta-protocol.\n"
            "Veel gebruikte aanpak bij ADHD: gefocust zijn beloond.\n\n"
            "Kies een tool:"
        ),
        "examples": [
            {
                "name": "🚀 Focus Trainer — kinderspel",
                "file": "adhd_trainer.py",
                "desc": (
                    "Raket stijgt op bij goede concentratie. "
                    "Sterren verdienen na 3 s boven de focuslijn. "
                    "Gebaseerd op theta/bèta-verhouding (EEG AF7/AF8)."
                ),
            },
            {
                "name": "🔌 MindWave Bridge — spelletjes",
                "file": "mindwave_bridge.py",
                "desc": (
                    "Emuleert een NeuroSky MindWave via TCP (localhost:13854) "
                    "én optioneel via een virtuele COM-poort voor apps die dat vereisen. "
                    "Vereist com0com (gesigneerd): sourceforge.net/projects/com0com versie 2.2.2.0"
                ),
            },
        ],
    },
]


# -------------------------------------------------------------------
# Stijlen
# -------------------------------------------------------------------
STYLE_WINDOW = """
    QMainWindow, QWidget#central {
        background-color: #1A1A2E;
    }
"""

STYLE_TITLE = """
    color: #E0E0E0;
    font-size: 22px;
    font-weight: bold;
    font-family: Segoe UI, Arial, sans-serif;
"""

STYLE_SUBTITLE = """
    color: #9E9E9E;
    font-size: 12px;
    font-family: Segoe UI, Arial, sans-serif;
"""

STYLE_DESC = """
    color: #BDBDBD;
    font-size: 13px;
    font-family: Segoe UI, Arial, sans-serif;
    padding: 8px 4px;
"""

STYLE_EXAMPLE_NORMAL = """
    QFrame {
        background-color: #252545;
        border: 2px solid #3A3A6A;
        border-radius: 10px;
    }
    QFrame:hover {
        border: 2px solid #6060AA;
        background-color: #2D2D55;
    }
"""

STYLE_EXAMPLE_SELECTED = """
    QFrame {
        background-color: #2D2D5A;
        border: 2px solid #7C7CCC;
        border-radius: 10px;
    }
"""

STYLE_EXAMPLE_NAME = """
    color: #E0E0E0;
    font-size: 13px;
    font-weight: bold;
    font-family: Segoe UI, Arial, sans-serif;
"""

STYLE_EXAMPLE_DESC = """
    color: #9E9E9E;
    font-size: 11px;
    font-family: Segoe UI, Arial, sans-serif;
"""

STYLE_LAUNCH_BTN = """
    QPushButton {
        background-color: #3A7BD5;
        color: white;
        font-size: 14px;
        font-weight: bold;
        font-family: Segoe UI, Arial, sans-serif;
        border: none;
        border-radius: 10px;
        padding: 12px 32px;
    }
    QPushButton:hover {
        background-color: #2563C0;
    }
    QPushButton:pressed {
        background-color: #1A4FA8;
    }
    QPushButton:disabled {
        background-color: #555555;
        color: #888888;
    }
"""

STYLE_STATUS = """
    color: #81C784;
    font-size: 11px;
    font-family: Segoe UI, Arial, sans-serif;
"""

STYLE_STATUS_ERROR = """
    color: #E57373;
    font-size: 11px;
    font-family: Segoe UI, Arial, sans-serif;
"""

STYLE_CALIB_BTN = """
    QPushButton {
        background-color: #5D4037;
        color: #FFD54F;
        font-size: 12px;
        font-weight: bold;
        font-family: Segoe UI, Arial, sans-serif;
        border: 2px solid #8D6E63;
        border-radius: 8px;
        padding: 6px 16px;
    }
    QPushButton:hover {
        background-color: #795548;
        border-color: #FFD54F;
    }
    QPushButton:pressed {
        background-color: #4E342E;
    }
"""

STYLE_CONNECT_BTN = """
    QPushButton {
        background-color: #2D2D55;
        color: #B0B0E0;
        font-size: 12px;
        font-weight: bold;
        font-family: Segoe UI, Arial, sans-serif;
        border: 2px solid #5050AA;
        border-radius: 8px;
        padding: 6px 18px;
    }
    QPushButton:hover {
        background-color: #3A3A70;
        color: white;
        border-color: #7070CC;
    }
    QPushButton:pressed {
        background-color: #252545;
    }
    QPushButton:disabled {
        background-color: #222240;
        color: #555580;
        border-color: #333360;
    }
"""

STYLE_CONN_BAR = "background-color: #0F0F22; border-bottom: 1px solid #252545;"
STYLE_CONN_TEXT = "color: #B0B0E0; font-size: 12px; font-family: Segoe UI;"
STYLE_CONN_DEVICE = "color: #E0E0FF; font-size: 12px; font-weight: bold; font-family: Segoe UI;"


# -------------------------------------------------------------------
# Achtergrond-scanner (QThread)
# -------------------------------------------------------------------
class ScanWorker(QtCore.QThread):
    device_found = QtCore.Signal(str, str, int)   # name, address, rssi
    scan_done    = QtCore.Signal(bool)            # True = gevonden

    def run(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            result = loop.run_until_complete(self._scan(timeout=10.0))
        except Exception:
            result = None
        finally:
            loop.close()

        if result:
            name, address, rssi = result
            self.device_found.emit(name, address, rssi)
            self.scan_done.emit(True)
        else:
            self.scan_done.emit(False)

    @staticmethod
    async def _scan(timeout: float = 10.0):
        """Scan en stop zodra een Muse gevonden is."""
        from bleak import BleakScanner

        found = {}
        stop_event = asyncio.Event()

        def callback(device, adv_data):
            if device.name and "Muse" in device.name and device.address not in found:
                rssi = adv_data.rssi if adv_data.rssi is not None else -100
                found[device.address] = (device.name, device.address, rssi)
                stop_event.set()  # stop direct na eerste treffer

        async with BleakScanner(detection_callback=callback):
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                pass

        if found:
            return next(iter(found.values()))  # (name, address, rssi)
        return None


# -------------------------------------------------------------------
# Sensor knop widget
# -------------------------------------------------------------------
class SensorButton(QtWidgets.QPushButton):
    def __init__(self, sensor: dict, parent=None):
        super().__init__(parent)
        self.sensor = sensor
        self._selected = False
        self._base_color = sensor["color"]
        self._hover_color = sensor["hover_color"]
        self._apply_style(False)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setAlignment(QtCore.Qt.AlignCenter)
        layout.setSpacing(4)

        # Sublabel (EEG / PPG / IMU)
        sub = QtWidgets.QLabel(sensor["sublabel"])
        sub.setAlignment(QtCore.Qt.AlignCenter)
        sub.setStyleSheet("color: rgba(255,255,255,180); font-size: 12px; font-family: Segoe UI;")
        sub.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)

        # Hoofdlabel
        main = QtWidgets.QLabel(sensor["label"])
        main.setAlignment(QtCore.Qt.AlignCenter)
        main.setStyleSheet("color: white; font-size: 16px; font-weight: bold; font-family: Segoe UI;")
        main.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)

        layout.addWidget(sub)
        layout.addWidget(main)

        self.setFixedHeight(100)
        self.setCursor(QtCore.Qt.PointingHandCursor)

    def _apply_style(self, selected: bool):
        color = self._hover_color if selected else self._base_color
        border = "3px solid white" if selected else f"2px solid {color}"
        self.setStyleSheet(f"""
            QPushButton {{
                background-color: {color};
                border: {border};
                border-radius: 14px;
            }}
            QPushButton:hover {{
                background-color: {self._hover_color};
            }}
        """)

    def set_selected(self, selected: bool):
        self._selected = selected
        self._apply_style(selected)


# -------------------------------------------------------------------
# Voorbeeld-kaart widget
# -------------------------------------------------------------------
class ExampleCard(QtWidgets.QFrame):
    clicked = QtCore.Signal(object)

    def __init__(self, example: dict, parent=None):
        super().__init__(parent)
        self.example = example
        self._selected = False
        self.setStyleSheet(STYLE_EXAMPLE_NORMAL)
        self.setCursor(QtCore.Qt.PointingHandCursor)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setSpacing(2)
        layout.setContentsMargins(14, 10, 14, 10)

        name_lbl = QtWidgets.QLabel(example["name"])
        name_lbl.setStyleSheet(STYLE_EXAMPLE_NAME)
        name_lbl.setWordWrap(True)

        desc_lbl = QtWidgets.QLabel(example["desc"])
        desc_lbl.setStyleSheet(STYLE_EXAMPLE_DESC)
        desc_lbl.setWordWrap(True)

        layout.addWidget(name_lbl)
        layout.addWidget(desc_lbl)

    def set_selected(self, selected: bool):
        self._selected = selected
        self.setStyleSheet(STYLE_EXAMPLE_SELECTED if selected else STYLE_EXAMPLE_NORMAL)

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            self.clicked.emit(self.example)
        super().mousePressEvent(event)


# -------------------------------------------------------------------
# Hoofdvenster
# -------------------------------------------------------------------
class SensorLauncher(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("AMused — Sensor Launcher")
        self.setMinimumSize(820, 560)
        self.resize(900, 620)

        self._selected_sensor = None
        self._selected_example = None
        self._example_cards: list[ExampleCard] = []
        self._sensor_buttons: list[SensorButton] = []
        self._conn_device: dict | None = None  # {'name': ..., 'address': ..., 'rssi': ...}
        self._scanner: ScanWorker | None = None

        self._build_ui()

    # ------------------------------------------------------------------
    def _build_ui(self):
        central = QtWidgets.QWidget()
        central.setObjectName("central")
        central.setStyleSheet("background-color: #1A1A2E;")
        self.setCentralWidget(central)

        root = QtWidgets.QVBoxLayout(central)
        root.setSpacing(0)
        root.setContentsMargins(0, 0, 0, 0)

        # ── Header ──────────────────────────────────────────────────
        header = QtWidgets.QWidget()
        header.setStyleSheet("background-color: #12122A;")
        header_layout = QtWidgets.QHBoxLayout(header)
        header_layout.setContentsMargins(28, 18, 28, 18)

        title = QtWidgets.QLabel("AMused Sensor Launcher")
        title.setStyleSheet(STYLE_TITLE)
        subtitle = QtWidgets.QLabel("Kies een sensor en start een voorbeeld")
        subtitle.setStyleSheet(STYLE_SUBTITLE)

        title_col = QtWidgets.QVBoxLayout()
        title_col.setSpacing(2)
        title_col.addWidget(title)
        title_col.addWidget(subtitle)

        header_layout.addLayout(title_col)
        header_layout.addStretch()
        root.addWidget(header)

        # ── Verbindingsbalk ─────────────────────────────────────────
        conn_bar = QtWidgets.QWidget()
        conn_bar.setStyleSheet(STYLE_CONN_BAR)
        conn_layout = QtWidgets.QHBoxLayout(conn_bar)
        conn_layout.setContentsMargins(28, 10, 28, 10)
        conn_layout.setSpacing(10)

        # Status-bolletje
        self._dot_label = QtWidgets.QLabel("●")
        self._dot_label.setStyleSheet("color: #555580; font-size: 16px;")
        conn_layout.addWidget(self._dot_label)

        # Status-tekst + apparaatnaam
        conn_text_col = QtWidgets.QVBoxLayout()
        conn_text_col.setSpacing(0)
        self._conn_status_lbl = QtWidgets.QLabel("Niet verbonden")
        self._conn_status_lbl.setStyleSheet(STYLE_CONN_TEXT)
        self._conn_device_lbl = QtWidgets.QLabel("")
        self._conn_device_lbl.setStyleSheet(STYLE_CONN_DEVICE)
        self._conn_device_lbl.hide()
        conn_text_col.addWidget(self._conn_status_lbl)
        conn_text_col.addWidget(self._conn_device_lbl)
        conn_layout.addLayout(conn_text_col)

        conn_layout.addStretch()

        # Verbinden-knop
        self._connect_btn = QtWidgets.QPushButton("Verbinden")
        self._connect_btn.setStyleSheet(STYLE_CONNECT_BTN)
        self._connect_btn.setFixedHeight(36)
        self._connect_btn.setCursor(QtCore.Qt.PointingHandCursor)
        self._connect_btn.clicked.connect(self._start_scan)
        conn_layout.addWidget(self._connect_btn)

        root.addWidget(conn_bar)

        # ── Inhoud: links sensor-knoppen | rechts voorbeelden ───────
        body = QtWidgets.QWidget()
        body_layout = QtWidgets.QHBoxLayout(body)
        body_layout.setContentsMargins(24, 24, 24, 16)
        body_layout.setSpacing(24)

        # Linker kolom — sensor knoppen
        left = QtWidgets.QVBoxLayout()
        left.setSpacing(12)
        left_label = QtWidgets.QLabel("Sensor")
        left_label.setStyleSheet("color: #9E9E9E; font-size: 11px; font-family: Segoe UI; font-weight: bold;")
        left.addWidget(left_label)

        for sensor in SENSORS:
            btn = SensorButton(sensor)
            btn.clicked.connect(lambda checked, s=sensor: self._on_sensor_clicked(s))
            self._sensor_buttons.append(btn)
            left.addWidget(btn)

        left.addStretch()

        left_widget = QtWidgets.QWidget()
        left_widget.setFixedWidth(200)
        left_widget.setLayout(left)

        # Rechter kolom — beschrijving + voorbeelden
        right = QtWidgets.QVBoxLayout()
        right.setSpacing(12)

        self._desc_label = QtWidgets.QLabel("Selecteer een sensor aan de linkerkant om te beginnen.")
        self._desc_label.setStyleSheet(STYLE_DESC)
        self._desc_label.setWordWrap(True)
        right.addWidget(self._desc_label)

        # Scroll-gebied voor voorbeeld-kaarten
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setStyleSheet("background: transparent;")
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)

        self._cards_widget = QtWidgets.QWidget()
        self._cards_widget.setStyleSheet("background: transparent;")
        self._cards_layout = QtWidgets.QVBoxLayout(self._cards_widget)
        self._cards_layout.setSpacing(10)
        self._cards_layout.setContentsMargins(0, 0, 0, 0)
        self._cards_layout.addStretch()
        scroll.setWidget(self._cards_widget)
        right.addWidget(scroll, 1)

        body_layout.addWidget(left_widget)
        body_layout.addLayout(right, 1)
        root.addWidget(body, 1)

        # ── Onderbalk — launch knop + status ────────────────────────
        footer = QtWidgets.QWidget()
        footer.setStyleSheet("background-color: #12122A;")
        footer_layout = QtWidgets.QHBoxLayout(footer)
        footer_layout.setContentsMargins(28, 14, 28, 14)
        footer_layout.setSpacing(16)

        self._status_label = QtWidgets.QLabel("")
        self._status_label.setStyleSheet(STYLE_STATUS)
        footer_layout.addWidget(self._status_label, 1)

        # Kalibreer-knop
        calib_lbl = "Kalibreer ✓" if cal.is_calibrated() else "Kalibreer"
        self._calib_btn = QtWidgets.QPushButton(calib_lbl)
        self._calib_btn.setStyleSheet(STYLE_CALIB_BTN)
        self._calib_btn.setFixedHeight(44)
        self._calib_btn.setToolTip(
            "Voer IMU- en EEG-kalibratie uit (opent nieuw venster)\n"
            + cal.describe()
        )
        self._calib_btn.setCursor(QtCore.Qt.PointingHandCursor)
        self._calib_btn.clicked.connect(self._launch_calibration)
        footer_layout.addWidget(self._calib_btn)

        self._launch_btn = QtWidgets.QPushButton("Start voorbeeld")
        self._launch_btn.setStyleSheet(STYLE_LAUNCH_BTN)
        self._launch_btn.setFixedHeight(44)
        self._launch_btn.setEnabled(False)
        self._launch_btn.clicked.connect(self._launch_example)
        footer_layout.addWidget(self._launch_btn)

        root.addWidget(footer)

    # ------------------------------------------------------------------
    def _start_scan(self):
        """Start Bluetooth-scan in achtergrond."""
        if self._scanner and self._scanner.isRunning():
            return

        self._conn_device = None
        self._connect_btn.setEnabled(False)
        self._connect_btn.setText("Zoeken...")
        self._dot_label.setStyleSheet("color: #FFD54F; font-size: 16px;")
        self._conn_status_lbl.setText("Zoeken naar Muse-apparaat...")
        self._conn_device_lbl.hide()

        self._scanner = ScanWorker()
        self._scanner.device_found.connect(self._on_device_found)
        self._scanner.scan_done.connect(self._on_scan_done)
        self._scanner.start()

    # ------------------------------------------------------------------
    def _on_device_found(self, name: str, address: str, rssi: int):
        self._conn_device = {"name": name, "address": address, "rssi": rssi}

        if rssi > -60:
            signal_txt = "Signaal: sterk"
        elif rssi > -75:
            signal_txt = "Signaal: gemiddeld"
        else:
            signal_txt = "Signaal: zwak"

        self._dot_label.setStyleSheet("color: #66BB6A; font-size: 16px;")
        self._conn_status_lbl.setText(f"Verbonden  ·  {signal_txt}  ·  {address}")
        self._conn_device_lbl.setText(name)
        self._conn_device_lbl.show()

    # ------------------------------------------------------------------
    def _on_scan_done(self, found: bool):
        self._connect_btn.setEnabled(True)
        self._connect_btn.setText("Opnieuw zoeken" if found else "Opnieuw verbinden")
        if not found:
            self._dot_label.setStyleSheet("color: #EF5350; font-size: 16px;")
            self._conn_status_lbl.setText("Geen Muse-apparaat gevonden")
            self._conn_device_lbl.hide()

    # ------------------------------------------------------------------
    def _on_sensor_clicked(self, sensor: dict):
        self._selected_sensor = sensor
        self._selected_example = None

        # Update sensor knop stijlen
        for btn in self._sensor_buttons:
            btn.set_selected(btn.sensor is sensor)

        # Update launch knop kleur naar sensor-kleur
        color = sensor["color"]
        hover = sensor["hover_color"]
        self._launch_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {color};
                color: white;
                font-size: 14px;
                font-weight: bold;
                font-family: Segoe UI, Arial, sans-serif;
                border: none;
                border-radius: 10px;
                padding: 12px 32px;
            }}
            QPushButton:hover {{ background-color: {hover}; }}
            QPushButton:pressed {{ background-color: #1A4FA8; }}
            QPushButton:disabled {{ background-color: #555555; color: #888888; }}
        """)

        # Beschrijving bijwerken
        self._desc_label.setText(sensor["description"])

        # Bestaande kaarten verwijderen
        self._example_cards.clear()
        while self._cards_layout.count() > 1:  # bewaar de stretch
            item = self._cards_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        # Nieuwe kaarten toevoegen
        for example in sensor["examples"]:
            card = ExampleCard(example)
            card.clicked.connect(self._on_example_clicked)
            self._cards_layout.insertWidget(self._cards_layout.count() - 1, card)
            self._example_cards.append(card)

        self._launch_btn.setEnabled(False)
        self._status_label.setText("")

    # ------------------------------------------------------------------
    def _on_example_clicked(self, example: dict):
        self._selected_example = example

        for card in self._example_cards:
            card.set_selected(card.example is example)

        self._launch_btn.setEnabled(True)
        self._status_label.setStyleSheet(STYLE_STATUS)
        self._status_label.setText(f"Geselecteerd: {example['name']}")

    # ------------------------------------------------------------------
    def _launch_example(self):
        if not self._selected_example:
            return

        script = os.path.join(EXAMPLES_DIR, self._selected_example["file"])

        if not os.path.isfile(script):
            self._status_label.setStyleSheet(STYLE_STATUS_ERROR)
            self._status_label.setText(f"Bestand niet gevonden: {self._selected_example['file']}")
            return

        try:
            if self._scanner and self._scanner.isRunning():
                self._scanner.wait(1000)

            env = os.environ.copy()
            if self._conn_device:
                env["MUSE_ADDRESS"] = self._conn_device["address"]
                env["MUSE_NAME"]    = self._conn_device["name"]

            # MindWave Bridge: vraag optioneel naar COM-poort
            extra_args = []
            if self._selected_example["file"] == "mindwave_bridge.py":
                com_port, ok = QtWidgets.QInputDialog.getText(
                    self,
                    "COM-poort (optioneel)",
                    "Vul een COM-poort in als je apps hebt die geen TCP gebruiken.\n"
                    "Vereist com0com:  winget install --id com0com.com0com\n\n"
                    "COM-poort schrijfzijde (bijv. COM10) — leeg laten voor alleen TCP:",
                )
                if ok and com_port.strip():
                    extra_args = ["--com", com_port.strip()]

            subprocess.Popen(
                ["cmd", "/k", PYTHON_EXE, script] + extra_args,
                cwd=os.path.dirname(EXAMPLES_DIR),
                creationflags=subprocess.CREATE_NEW_CONSOLE,
                env=env,
            )
            self._status_label.setStyleSheet(STYLE_STATUS)
            self._status_label.setText(
                f"Gestart: {self._selected_example['name']}  "
                f"({self._selected_example['file']})"
            )
        except Exception as exc:
            self._status_label.setStyleSheet(STYLE_STATUS_ERROR)
            self._status_label.setText(f"Fout bij starten: {exc}")

    # ------------------------------------------------------------------
    def _launch_calibration(self):
        """Open kalibratie-script in een nieuw consolevenster."""
        script = os.path.join(EXAMPLES_DIR, "calibrate.py")
        if not os.path.isfile(script):
            self._status_label.setStyleSheet(STYLE_STATUS_ERROR)
            self._status_label.setText("calibrate.py niet gevonden.")
            return
        try:
            env = os.environ.copy()
            if self._conn_device:
                env["MUSE_ADDRESS"] = self._conn_device["address"]
                env["MUSE_NAME"]    = self._conn_device["name"]
            subprocess.Popen(
                ["cmd", "/k", PYTHON_EXE, script],
                cwd=os.path.dirname(EXAMPLES_DIR),
                creationflags=subprocess.CREATE_NEW_CONSOLE,
                env=env,
            )
            self._status_label.setStyleSheet(STYLE_STATUS)
            self._status_label.setText("Kalibratie-venster geopend — volg de instructies aldaar.")
        except Exception as exc:
            self._status_label.setStyleSheet(STYLE_STATUS_ERROR)
            self._status_label.setText(f"Fout bij starten kalibratie: {exc}")


# -------------------------------------------------------------------
# Entry point
# -------------------------------------------------------------------
def main():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    app.setStyle("Fusion")
    window = SensorLauncher()
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
