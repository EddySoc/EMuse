"""
Amused - A Muse S Direct
Open source BLE protocol implementation for Muse S EEG headsets

No proprietary SDK required - just pure Python and BLE!
"""

__version__ = "1.1.0"
__author__ = "nexon33 & Claude"

# Core streaming client
from .muse_stream_client import MuseStreamClient

# Raw binary format
from .muse_raw_stream import MuseRawStream, RawPacket

# Real-time decoding
from .muse_realtime_decoder import MuseRealtimeDecoder, DecodedData

# Biometric analysis
from .muse_ppg_heart_rate import PPGHeartRateExtractor, HeartRateResult

# Device discovery
from .muse_discovery import (
    MuseDevice,
    find_muse_devices,
    select_device,
    connect_to_address,
    quick_connect
)

__all__ = [
    "MuseStreamClient",
    "MuseRawStream",
    "RawPacket",
    "MuseRealtimeDecoder",
    "DecodedData",
    "PPGHeartRateExtractor",
    "HeartRateResult",
    "MuseDevice",
    "find_muse_devices",
    "select_device",
    "connect_to_address",
    "quick_connect",
]

def get_version():
    """Get the current version of Amused"""
    return __version__

def about():
    """Print information about Amused"""
    print(f"""
    ╔═══════════════════════════════════════════╗
    ║            Amused v{__version__}             ║
    ║       A Muse S Direct Protocol            ║
    ╚═══════════════════════════════════════════╝
    
    Open source BLE implementation for Muse S
    
    Features:
    - EEG streaming
    - PPG heart rate monitoring
    - IMU motion tracking
    - Device discovery & selection
    - Device discovery & selection
    
    No proprietary SDK required!
    
    Usage:
      import amused
      client = amused.MuseStreamClient()
      # Start streaming...
    
    For more info: https://github.com/nexon33/amused
    """)

if __name__ == "__main__":
    about()