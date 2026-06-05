"""
Muse 2 BLE Protocol

The Muse 2 uses separate per-channel GATT characteristics, unlike the
Muse S (Athena) which multiplexes everything onto a single characteristic.

Key differences from Athena:
- 5 EEG characteristics, one per channel (TP9, AF7, AF8, TP10, AUX)
- 3 PPG characteristics (IR, Red, Ambient)
- Separate accelerometer and gyroscope characteristics
- 12-bit big-endian EEG packing (not 14-bit LSB-first)
- Simple 'd' start command (not dc001/L1 sequence)
"""

import struct
from typing import List, Tuple, Dict

# ---------------------------------------------------------------------------
# BLE UUIDs
# ---------------------------------------------------------------------------
MUSE_SERVICE_UUID = "0000fe8d-0000-1000-8000-00805f9b34fb"
CONTROL_UUID      = "273e0001-4c4d-454d-96be-f03bac821358"

EEG_UUIDS: Dict[str, str] = {
    "TP9":  "273e0003-4c4d-454d-96be-f03bac821358",
    "AF7":  "273e0004-4c4d-454d-96be-f03bac821358",
    "AF8":  "273e0005-4c4d-454d-96be-f03bac821358",
    "TP10": "273e0006-4c4d-454d-96be-f03bac821358",
    "AUX":  "273e0007-4c4d-454d-96be-f03bac821358",
}

# Two Muse 2 hardware/firmware variants use different PPG UUIDs:
#   "Blackcomb" (fw 1.x, e.g. 1.0.17): single channel on 273e0008
#   "Kalahari"  (fw 2.x+):             three channels on 273e000e/000f/0010
# We subscribe to all known UUIDs; _make_muse2_ppg_handler auto-detects
# the first channel that actually sends data and uses it for heart rate.
PPG_UUIDS: Dict[str, str] = {
    # Blackcomb (older firmware)
    "PPG1": "273e0008-4c4d-454d-96be-f03bac821358",
    # Kalahari (newer firmware)
    "PPG3": "273e000e-4c4d-454d-96be-f03bac821358",
    "PPG4": "273e000f-4c4d-454d-96be-f03bac821358",
    "PPG5": "273e0010-4c4d-454d-96be-f03bac821358",
}

ACC_UUID     = "273e000a-4c4d-454d-96be-f03bac821358"
# 273e0009 is GYRO on the Muse 2 (confirmed by BLE sniff).
# Note: some documentation lists 273e000d, but that UUID sends no data.
GYRO_UUID    = "273e0009-4c4d-454d-96be-f03bac821358"
BATTERY_UUID = "273e000b-4c4d-454d-96be-f03bac821358"

# Reverse map: UUID -> channel name (for auto-subscribe loops)
UUID_TO_EEG_CHANNEL = {v: k for k, v in EEG_UUIDS.items()}
UUID_TO_PPG_CHANNEL = {v: k for k, v in PPG_UUIDS.items()}

# ---------------------------------------------------------------------------
# Sensor parameters
# ---------------------------------------------------------------------------
EEG_SCALE_UV           = 0.1686   # µV per 12-bit LSB
EEG_SAMPLE_RATE        = 256      # Hz
EEG_SAMPLES_PER_PACKET = 12

PPG_SAMPLE_RATE        = 64       # Hz
PPG_SAMPLES_PER_PACKET = 6

ACC_SCALE              = 0.0000610352   # g per LSB (16-bit)
GYRO_SCALE             = 0.0074768     # deg/s per LSB (16-bit)
IMU_SAMPLE_RATE        = 52            # Hz
IMU_SAMPLES_PER_PACKET = 3

# Muse 2 PPG uses reflected IR: blood absorption causes dips (not peaks)
# at each heartbeat. Set True so heart-rate code searches for valleys.
PPG_INVERTED = True

# ---------------------------------------------------------------------------
# Command encoding
# ---------------------------------------------------------------------------
def encode_cmd(cmd: str) -> bytes:
    """Encode command as [len(cmd+newline)] [cmd] [newline].

    e.g. 'd'  -> b'\\x02\\x64\\x0a'
         'p21' -> b'\\x04\\x70\\x32\\x31\\x0a'
    """
    encoded = cmd.encode("utf-8") + b"\n"
    return bytes([len(encoded)]) + encoded


COMMANDS: Dict[str, bytes] = {
    "v1":  encode_cmd("v1"),   # Request firmware version
    "s":   encode_cmd("s"),    # Request device status
    "h":   encode_cmd("h"),    # Halt / stop streaming
    "d":   encode_cmd("d"),    # Start data streaming
    "p20": encode_cmd("p20"),  # EEG only
    "p21": encode_cmd("p21"),  # EEG + accelerometer
    "p22": encode_cmd("p22"),  # EEG + PPG
    "p23": encode_cmd("p23"),  # EEG + accelerometer + PPG (all sensors)
    "p50": encode_cmd("p50"),  # Extended preset (all sensors, some firmware)
}


# ---------------------------------------------------------------------------
# Init sequence
# ---------------------------------------------------------------------------
def get_init_sequence(preset: str = "p23") -> List[Tuple[str, bytes, float]]:
    """Return the Muse 2 init command sequence.

    Each entry is (description, command_bytes, delay_after_seconds).
    Matches the sequence used by muse-lsl for reliable PPG + ACC activation.

    Args:
        preset: Sensor preset. Default 'p23' (EEG + accelerometer + PPG).
                Use 'p20' for EEG only, 'p21' for EEG+ACC, 'p22' for EEG+PPG.

    Returns:
        List of (description, command_bytes, delay_seconds) tuples.
    """
    preset_cmd = COMMANDS.get(preset, encode_cmd(preset))
    return [
        ("halt any existing stream",  COMMANDS["h"],  0.5),
        ("set sensor preset",         preset_cmd,     0.5),
        ("start data stream",         COMMANDS["d"],  0.1),
    ]


# ---------------------------------------------------------------------------
# Packet decoders
# ---------------------------------------------------------------------------
def decode_eeg_packet(data: bytes) -> Tuple[int, List[float]]:
    """Decode a Muse 2 EEG packet.

    Format: 2-byte big-endian sequence number + 18 bytes of 12 samples
    packed as 12-bit big-endian values (2 samples per 3 bytes):
        byte0 = high 8 bits of sample0
        byte1 = low 4 bits of sample0 | high 4 bits of sample1
        byte2 = low 8 bits of sample1

    Args:
        data: Raw BLE notification payload (>= 20 bytes).

    Returns:
        (sequence_number, list_of_12_floats_in_uV)
    """
    seq = struct.unpack(">H", data[0:2])[0]
    samples: List[float] = []
    payload = data[2:20]   # 18 bytes = 6 × 3-byte groups → 12 samples
    for i in range(0, 18, 3):
        b0, b1, b2 = payload[i], payload[i + 1], payload[i + 2]
        s0 = (b0 << 4) | (b1 >> 4)
        s1 = ((b1 & 0x0F) << 8) | b2
        # 12-bit two's complement
        if s0 >= 2048:
            s0 -= 4096
        if s1 >= 2048:
            s1 -= 4096
        samples.append(s0 * EEG_SCALE_UV)
        samples.append(s1 * EEG_SCALE_UV)
    return seq, samples[:EEG_SAMPLES_PER_PACKET]


def decode_ppg_packet(data: bytes) -> Tuple[int, List[int]]:
    """Decode a Muse 2 PPG packet.

    Format: 2-byte big-endian sequence number + 6 × 3-byte unsigned
    big-endian samples (24-bit ADC counts).

    Args:
        data: Raw BLE notification payload.

    Returns:
        (sequence_number, list_of_6_adc_counts)
    """
    seq = struct.unpack(">H", data[0:2])[0]
    samples: List[int] = []
    for i in range(2, 2 + PPG_SAMPLES_PER_PACKET * 3, 3):
        val = struct.unpack(">I", b"\x00" + bytes(data[i:i + 3]))[0]
        samples.append(val)
    return seq, samples


def decode_imu_packet(data: bytes, scale: float = ACC_SCALE) -> Tuple[int, List[List[float]]]:
    """Decode a Muse 2 accelerometer or gyroscope packet.

    Format: 2-byte big-endian sequence number + 3 × 6-byte samples,
    each sample being 3 × 2-byte signed big-endian axis values.

    Args:
        data:  Raw BLE notification payload.
        scale: ACC_SCALE for accelerometer, GYRO_SCALE for gyroscope.

    Returns:
        (sequence_number, list_of_3_vectors) where each vector is [x, y, z]
        in physical units (g or deg/s depending on scale).
    """
    seq = struct.unpack(">H", data[0:2])[0]
    samples: List[List[float]] = []
    for i in range(2, 2 + IMU_SAMPLES_PER_PACKET * 6, 6):
        x, y, z = struct.unpack(">hhh", bytes(data[i:i + 6]))
        samples.append([x * scale, y * scale, z * scale])
    return seq, samples
