"""
Muse Stream Client with Binary Storage
Efficient streaming with real-time processing and compact binary storage

This client combines the best of both worlds:
- Real-time data processing and callbacks
- Efficient binary storage (10x smaller than CSV)
- On-the-fly decoding when needed
"""

import asyncio
from bleak import BleakClient, BleakScanner
import datetime
from typing import Optional, Callable, Dict, Any
import os
import numpy as np

from muse_raw_stream import MuseRawStream
from muse_realtime_decoder import MuseRealtimeDecoder, DecodedData
from muse_ppg_heart_rate import PPGHeartRateExtractor
import muse_athena_protocol as proto
import muse2_protocol as proto2

# Athena (Muse S) BLE UUIDs
MUSE_SERVICE_UUID = proto.MUSE_SERVICE_UUID
CONTROL_CHAR_UUID = proto.CONTROL_UUID
SENSOR_CHAR_UUID  = proto.SENSOR_UUID

# Athena commands
COMMANDS = proto.COMMANDS

class MuseStreamClient:
    """
    Modern Muse S client with binary storage and real-time processing
    
    Features:
    - Saves raw data in compact binary format
    - Real-time decoding with callbacks
    - Simple API for researchers
    - Automatic file management
    """
    
    def __init__(self, 
                 save_raw: bool = False,  # Default to NOT saving
                 decode_realtime: bool = True,
                 data_dir: str = "muse_data",
                 verbose: bool = True):
        """
        Initialize streaming client
        
        Args:
            save_raw: Save raw binary data to file (default: False)
            decode_realtime: Decode packets in real-time (default: True)
            data_dir: Directory for data files (only created if save_raw=True)
            verbose: Print status messages
        """
        self.save_raw = save_raw
        self.decode_realtime = decode_realtime
        self.data_dir = data_dir
        self.verbose = verbose
        
        # Only create data directory if we're saving
        if save_raw:
            os.makedirs(data_dir, exist_ok=True)
        
        # BLE client
        self.client: Optional[BleakClient] = None
        
        # Raw stream handler
        self.raw_stream: Optional[MuseRawStream] = None
        
        # Real-time decoder
        self.decoder = MuseRealtimeDecoder() if decode_realtime else None
        
        # Session info
        self.session_start = None
        self.is_streaming = False
        self.packet_count = 0
        
        # Device info
        self.device_info = {}
        self.device_type: Optional[str] = None  # 'athena' or 'muse2'
        self._muse2_low_battery_candidate: Optional[int] = None
        self._muse2_low_battery_candidate_count = 0

        # Muse 2 PPG heart rate state
        self._muse2_ppg_buffer: list = []
        self._ppg_extractor = PPGHeartRateExtractor(
            sample_rate=proto2.PPG_SAMPLE_RATE,
            inverted=proto2.PPG_INVERTED,
        )
        self._muse2_last_hr_packet = 0  # packet count when HR was last computed
        self._ppg_hr_channel: Optional[str] = None  # first PPG channel to send data
        
        # User callbacks
        self.user_callbacks = {
            'eeg': None,
            'ppg': None,
            'imu': None,
            'heart_rate': None,
            'packet': None  # Called for every packet
        }
        
        # We'll add cleanup later when we have the method defined
    
    def on_eeg(self, callback: Callable[[Dict[str, Any]], None]):
        """Register callback for EEG data"""
        self.user_callbacks['eeg'] = callback
        if self.decoder:
            self.decoder.register_callback('eeg', 
                lambda data: callback({'channels': data.eeg, 'timestamp': data.timestamp}))
    
    def on_ppg(self, callback: Callable[[Dict[str, Any]], None]):
        """Register callback for PPG data"""
        self.user_callbacks['ppg'] = callback
        if self.decoder:
            self.decoder.register_callback('ppg',
                lambda data: callback({'samples': data.ppg.get('samples', []) if data.ppg else [], 'timestamp': data.timestamp}))
    
    def on_heart_rate(self, callback: Callable[[float], None]):
        """Register callback for heart rate"""
        self.user_callbacks['heart_rate'] = callback
        if self.decoder:
            self.decoder.register_callback('heart_rate',
                lambda data: callback(data.heart_rate))
    
    def on_imu(self, callback: Callable[[Dict[str, Any]], None]):
        """Register callback for IMU data"""
        self.user_callbacks['imu'] = callback
        if self.decoder:
            self.decoder.register_callback('imu',
                lambda data: callback({'accel': data.imu.get('accel'), 'gyro': data.imu.get('gyro')}))
    
    def on_packet(self, callback: Callable[[bytes], None]):
        """Register callback for raw packets"""
        self.user_callbacks['packet'] = callback
    
    def log(self, message: str, level: str = "INFO"):
        """Log message with timestamp"""
        if self.verbose:
            timestamp = datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]
            print(f"[{timestamp}] {message}")

    def _normalize_battery_percent(self, value: Any) -> Optional[int]:
        """Normalize battery value to 0..100 percent.

        Some Muse firmwares report battery as bars (0..5) via control JSON.
        In that case map bars to percentage (5 -> 100).
        """
        try:
            iv = int(float(value))
        except Exception:
            return None

        if 0 <= iv <= 5:
            return iv * 20
        if 10 <= iv <= 100:
            return iv
        if iv in (6, 7, 8, 9):
            return None
        return None
    
    async def find_device(self, name_filter: str = "Muse") -> Optional[Any]:
        """Find Muse device
        
        Args:
            name_filter: Name filter for device search
        
        Returns:
            Device object or None
        """
        self.log("Scanning for Muse devices...")
        devices = await BleakScanner.discover(timeout=5.0)
        
        for device in devices:
            if device.name and name_filter in device.name:
                self.log(f"Found: {device.name} ({device.address})")
                return device
        
        return None
    
    def handle_sensor_notification(self, sender: int, data: bytearray):
        """Handle incoming sensor data"""
        self.packet_count += 1
        timestamp = datetime.datetime.now()
        
        # First packet - streaming confirmed
        if not self.is_streaming:
            self.is_streaming = True
            self.session_start = timestamp
            self.log("Streaming started!")
            
            # Initialize raw stream file
            if self.save_raw:
                filename = f"{self.data_dir}/muse_{timestamp.strftime('%Y%m%d_%H%M%S')}.bin"
                self.raw_stream = MuseRawStream(filename)
                self.raw_stream.open_write()
                self.log(f"Saving to: {filename}")
        
        # Save raw data
        if self.save_raw and self.raw_stream:
            self.raw_stream.write_packet(bytes(data), timestamp)
        
        # Decode in real-time
        if self.decode_realtime and self.decoder:
            decoded = self.decoder.decode(bytes(data), timestamp)
        
        # User callback for raw packets
        if self.user_callbacks['packet']:
            self.user_callbacks['packet'](bytes(data))
        
        # Status update every 100 packets
        if self.packet_count % 100 == 0:
            self.log(f"Packets: {self.packet_count}")
            if self.decoder:
                stats = self.decoder.get_stats()
                if stats['last_heart_rate']:
                    self.log(f"Heart Rate: {stats['last_heart_rate']:.0f} BPM")
    
    def handle_control_notification(self, sender: int, data: bytearray):
        """Handle control responses"""
        try:
            text = data.decode('utf-8', errors='ignore').strip()
            if self.verbose:
                self.log(f"Control response: {text!r}")
            if '{' in text and '}' in text:
                # Extract JSON portion
                start = text.index('{')
                end = text.rindex('}') + 1
                json_str = text[start:end]

                import json
                info = json.loads(json_str)

                if 'bp' in info:
                    bp_norm = self._normalize_battery_percent(info.get('bp'))
                    if bp_norm is not None:
                        info['bp'] = bp_norm

                self.device_info.update(info)

                if self.verbose:
                    if 'fw' in info:
                        self.log(f"Firmware: {info['fw']}")
                    if 'bp' in info:
                        self.log(f"Battery: {info['bp']}%")
        except Exception as e:
            if self.verbose:
                self.log(f"Control notification error: {e} raw={data.hex()}")

    def _update_muse2_battery(self, data: bytes) -> None:
        """Update Muse 2 battery state from raw characteristic bytes."""
        try:
            if not data:
                return

            def _pick_percent(buf: bytes) -> Optional[int]:
                # 1-byte payload can be a direct Battery Level characteristic.
                if len(buf) == 1:
                    iv = int(buf[0])
                    return iv if 0 <= iv <= 100 else None

                # Muse 2 packets often start with a 2-byte sequence number.
                payload = buf[2:] if len(buf) >= 3 else buf

                candidates = [int(v) for v in payload if 0 <= int(v) <= 100]
                if not candidates:
                    return None

                # Prefer realistic percentages first.
                normal = [v for v in candidates if v >= 10]
                if normal:
                    return max(normal)

                # Only low values seen (0..9): return candidate; caller decides if stable enough.
                return max(candidates)

                return None

            bp = _pick_percent(data)
            if bp is None:
                return

            bp_norm = self._normalize_battery_percent(bp)
            if bp_norm is None:
                return

            if bp_norm <= 20:
                # Low bytes are often flags in custom payloads.
                # Accept only when repeated consistently.
                if self._muse2_low_battery_candidate == bp_norm:
                    self._muse2_low_battery_candidate_count += 1
                else:
                    self._muse2_low_battery_candidate = bp_norm
                    self._muse2_low_battery_candidate_count = 1

                if self._muse2_low_battery_candidate_count < 5:
                    return
            else:
                self._muse2_low_battery_candidate = None
                self._muse2_low_battery_candidate_count = 0

            self.device_info['bp'] = bp_norm
            if self.verbose:
                self.log(f"Battery: {bp_norm}%")
        except Exception as e:
            if self.verbose:
                self.log(f"Battery notification error: {e} raw={data.hex()}")

    def _handle_muse2_battery_notification(self, sender: int, data: bytearray):
        """Handle Muse 2 battery notifications."""
        self._update_muse2_battery(bytes(data))
    
    async def connect_and_stream(self,
                                 address,
                                 duration_seconds: int = 30,
                                 preset: str = 'p1034') -> bool:
        """
        Connect and stream data. Auto-detects Muse 2 vs Muse S (Athena).

        Args:
            address: Device MAC address string, or a MuseDevice/BLEDevice object.
            duration_seconds: Streaming duration in seconds (0 = run until Ctrl+C).
            preset: Sensor preset.
                    Athena: 'p21' (basic), 'p1034'/'p1035' (full).
                    Muse 2: 'p20' (EEG only), 'p21' (EEG+ACC), 'p23' (all sensors).

        Returns:
            True on success.
        """
        # Resolve BLE target — handle MuseDevice, raw BLEDevice, or plain address string.
        # Never pass a MuseDevice to BleakClient; it needs a BLEDevice object or address string.
        ble_device_obj = getattr(address, 'ble_device', None)
        addr_str       = getattr(address, 'address', None) or str(address)

        if ble_device_obj is not None:
            ble_target = ble_device_obj   # best: direct BLEDevice, no re-scan on Windows
        elif isinstance(address, str):
            ble_target = address           # plain MAC address string
        else:
            ble_target = addr_str          # fallback to address string

        address_str = addr_str

        try:
            self.log(f"Connecting to {address_str}...")

            async with BleakClient(ble_target) as client:
                self.client = client
                self.log("Connected!")

                # --- Auto-detect device type from available characteristics ---
                available = {str(c.uuid)
                             for s in client.services
                             for c in s.characteristics}

                if SENSOR_CHAR_UUID in available:
                    self.device_type = 'athena'
                    self.log("Device: Muse S (Athena)")
                    ok = await self._init_athena(client, preset)
                elif proto2.EEG_UUIDS["TP9"] in available:
                    self.device_type = 'muse2'
                    self.log("Device: Muse 2")
                    ok = await self._init_muse2(client, available, preset)
                else:
                    self.log("Unknown device. Available characteristics:")
                    for u in sorted(available):
                        self.log(f"  {u}")
                    return False

                if not ok:
                    return False

                # Re-register user callbacks with decoder (Athena only)
                if self.device_type == 'athena' and self.decoder:
                    for callback_type in ['eeg', 'ppg', 'heart_rate', 'imu']:
                        if self.user_callbacks.get(callback_type):
                            self.decoder.callbacks[callback_type] = []
                    if self.user_callbacks['eeg']:
                        self.decoder.register_callback('eeg',
                            lambda data: self.user_callbacks['eeg'](
                                {'channels': data.eeg, 'timestamp': data.timestamp}))
                    if self.user_callbacks['ppg']:
                        self.decoder.register_callback('ppg',
                            lambda data: self.user_callbacks['ppg'](
                                {'channels': data.ppg if data.ppg else {}, 'timestamp': data.timestamp}))
                    if self.user_callbacks['heart_rate']:
                        self.decoder.register_callback('heart_rate',
                            lambda data: self.user_callbacks['heart_rate'](data.heart_rate)
                            if data.heart_rate else None)
                    if self.user_callbacks['imu']:
                        self.decoder.register_callback('imu',
                            lambda data: self.user_callbacks['imu'](
                                {'accel': data.imu.get('accel'), 'gyro': data.imu.get('gyro')}))

                # Wait for first data packet — poll every 50 ms, max 5 s
                for _ in range(100):
                    if self.is_streaming:
                        break
                    await asyncio.sleep(0.05)
                if not self.is_streaming:
                    self.log("Streaming failed to start — no data received")
                    return False

                # Stream for the requested duration
                if duration_seconds > 0:
                    self.log(f"Streaming for {duration_seconds} seconds...")
                    await asyncio.sleep(duration_seconds)
                else:
                    self.log("Streaming continuously (Ctrl+C to stop)...")
                    while True:
                        await asyncio.sleep(1)

                # Stop
                self.log("Stopping stream...")
                await client.write_gatt_char(
                    CONTROL_CHAR_UUID, COMMANDS['h'], response=False)
                return True

        except Exception as e:
            self.log(f"Error: {e}")
            return False

        finally:
            if self.raw_stream:
                self.raw_stream.close()
                if self.verbose:
                    info = self.raw_stream.get_file_info()
                    self.log(f"Saved {info['packet_count']} packets "
                             f"({info['file_size_mb']:.1f} MB)")
            self.client = None

    # ------------------------------------------------------------------
    # Athena (Muse S) init
    # ------------------------------------------------------------------
    async def _init_athena(self, client, preset: str) -> bool:
        """Subscribe to the multiplexed sensor characteristic and run init."""
        await client.start_notify(CONTROL_CHAR_UUID, self.handle_control_notification)
        try:
            await client.start_notify(SENSOR_CHAR_UUID, self.handle_sensor_notification)
            self.log("Sensor notifications enabled")
        except Exception as e:
            self.log(f"Failed to enable sensor notifications: {e}")
            return False

        for description, cmd, delay in proto.get_init_sequence(preset):
            self.log(f"Init: {description}")
            await client.write_gatt_char(CONTROL_CHAR_UUID, cmd, response=False)
            await asyncio.sleep(delay)
        return True

    # ------------------------------------------------------------------
    # Muse 2 init
    # ------------------------------------------------------------------
    async def _init_muse2(self, client, available: set, preset: str) -> bool:
        """Subscribe to per-channel EEG/PPG/IMU characteristics and start stream."""
        await client.start_notify(CONTROL_CHAR_UUID, self.handle_control_notification)

        # EEG channels
        subscribed_eeg = []
        for ch_name, uuid in proto2.EEG_UUIDS.items():
            if uuid in available:
                await client.start_notify(uuid, self._make_muse2_eeg_handler(ch_name))
                subscribed_eeg.append(ch_name)
        if not subscribed_eeg:
            self.log("No Muse 2 EEG characteristics found")
            return False
        self.log(f"EEG channels: {', '.join(subscribed_eeg)}")

        # PPG channels (optional)
        subscribed_ppg = []
        for ch_name, uuid in proto2.PPG_UUIDS.items():
            if uuid in available:
                await client.start_notify(uuid, self._make_muse2_ppg_handler(ch_name))
                subscribed_ppg.append(ch_name)
        if subscribed_ppg:
            self.log(f"PPG channels: {', '.join(subscribed_ppg)}")
        else:
            self.log("WARNING: No PPG characteristics found — PPG data will not stream")
            self.log(f"  Expected UUIDs: {list(proto2.PPG_UUIDS.values())}")
            self.log(f"  Available UUIDs (subset): {[u for u in sorted(available) if '273e' in u]}")

        # Battery level (optional)
        if proto2.BATTERY_UUID in available:
            try:
                battery_data = await client.read_gatt_char(proto2.BATTERY_UUID)
                self._update_muse2_battery(bytes(battery_data))
            except Exception:
                pass
            await client.start_notify(proto2.BATTERY_UUID, self._handle_muse2_battery_notification)

        # Accelerometer (optional)
        if proto2.ACC_UUID in available:
            await client.start_notify(proto2.ACC_UUID, self._muse2_acc_handler)

        # Gyroscope (optional)
        if proto2.GYRO_UUID in available:
            await client.start_notify(proto2.GYRO_UUID, self._muse2_gyro_handler)

        # Choose a compatible preset: Muse 2 uses p20-p23; map Athena presets
        muse2_preset = preset
        if preset in ('p1034', 'p1035'):
            muse2_preset = 'p21'   # p21 = EEG + ACC + GYRO (p23 disables IMU!)

        for description, cmd, delay in proto2.get_init_sequence(muse2_preset):
            self.log(f"Init: {description}")
            try:
                await client.write_gatt_char(CONTROL_CHAR_UUID, cmd, response=True)
            except Exception:
                # Fall back to Write Without Response if Write With Response fails
                await client.write_gatt_char(CONTROL_CHAR_UUID, cmd, response=False)
            await asyncio.sleep(delay)

        # Request firmware version so we can see it in the log
        try:
            await client.write_gatt_char(CONTROL_CHAR_UUID, proto2.COMMANDS["v1"], response=True)
        except Exception:
            await client.write_gatt_char(CONTROL_CHAR_UUID, proto2.COMMANDS["v1"], response=False)
        await asyncio.sleep(0.3)

        # Ask status explicitly; many firmwares include reliable JSON with "bp".
        try:
            await client.write_gatt_char(CONTROL_CHAR_UUID, proto2.COMMANDS["s"], response=True)
        except Exception:
            await client.write_gatt_char(CONTROL_CHAR_UUID, proto2.COMMANDS["s"], response=False)
        await asyncio.sleep(0.3)

        return True

    # ------------------------------------------------------------------
    # Muse 2 notification handlers
    # ------------------------------------------------------------------
    def _make_muse2_eeg_handler(self, channel_name: str):
        """Return a BLE notification handler for one EEG channel."""
        def handler(sender, data: bytearray):
            self.packet_count += 1
            ts = datetime.datetime.now()

            if not self.is_streaming:
                self.is_streaming = True
                self.session_start = ts
                self.log("Streaming started!")
                if self.save_raw:
                    filename = (f"{self.data_dir}/muse_"
                                f"{ts.strftime('%Y%m%d_%H%M%S')}.bin")
                    self.raw_stream = MuseRawStream(filename)
                    self.raw_stream.open_write()
                    self.log(f"Saving to: {filename}")

            if self.save_raw and self.raw_stream:
                self.raw_stream.write_packet(bytes(data), ts)

            _, samples = proto2.decode_eeg_packet(bytes(data))

            if self.user_callbacks['eeg']:
                self.user_callbacks['eeg'](
                    {'channels': {channel_name: samples}, 'timestamp': ts})

            if self.user_callbacks['packet']:
                self.user_callbacks['packet'](bytes(data))

            if self.packet_count % 500 == 0:
                self.log(f"Packets: {self.packet_count}")
        return handler

    def _make_muse2_ppg_handler(self, channel_name: str):
        """Return a BLE notification handler for one PPG channel.
        Auto-detects the first channel that sends data and uses it for HR."""
        def handler(sender, data: bytearray):
            ts = datetime.datetime.now()
            try:
                _, samples = proto2.decode_ppg_packet(bytes(data))
            except Exception as exc:
                self.log(f"PPG decode error on {channel_name}: {exc}")
                return

            if self.user_callbacks['ppg']:
                self.user_callbacks['ppg'](
                    {'channels': {channel_name: samples}, 'timestamp': ts})

            # Use the first channel that sends data for heart rate accumulation
            if self._ppg_hr_channel is None:
                self._ppg_hr_channel = channel_name
                self.log(f"PPG active channel: {channel_name} (auto-detected)")

            if channel_name == self._ppg_hr_channel:
                self._muse2_ppg_buffer.extend(samples)
                # Keep a rolling 30-second window (30 * 64 = 1920 samples)
                if len(self._muse2_ppg_buffer) > 1920:
                    self._muse2_ppg_buffer = self._muse2_ppg_buffer[-1920:]

                # Compute heart rate every ~10 seconds of new data
                # 10s * 64Hz / 6 samples_per_packet ≈ every 107 packets
                pkts_since_last = (self.packet_count - self._muse2_last_hr_packet)
                if (len(self._muse2_ppg_buffer) >= proto2.PPG_SAMPLE_RATE * 5
                        and pkts_since_last >= 107):
                    self._muse2_last_hr_packet = self.packet_count
                    signal = np.array(self._muse2_ppg_buffer, dtype=float)
                    result = self._ppg_extractor.extract_heart_rate(
                        signal, sample_rate=proto2.PPG_SAMPLE_RATE)
                    if result.heart_rate_bpm > 0 and self.user_callbacks['heart_rate']:
                        self.user_callbacks['heart_rate'](result.heart_rate_bpm)
        return handler

    def _muse2_acc_handler(self, sender, data: bytearray):
        ts = datetime.datetime.now()
        _, vectors = proto2.decode_imu_packet(bytes(data), proto2.ACC_SCALE)
        if self.user_callbacks['imu']:
            self.user_callbacks['imu']({'accel': vectors, 'gyro': None, 'timestamp': ts})

    def _muse2_gyro_handler(self, sender, data: bytearray):
        ts = datetime.datetime.now()
        _, vectors = proto2.decode_imu_packet(bytes(data), proto2.GYRO_SCALE)
        if self.user_callbacks['imu']:
            self.user_callbacks['imu']({'accel': None, 'gyro': vectors, 'timestamp': ts})
    
    def get_summary(self) -> Dict[str, Any]:
        """Get session summary"""
        summary = {
            'packets_received': self.packet_count,
            'session_start': self.session_start,
            'device_info': self.device_info
        }
        
        if self.decoder:
            stats = self.decoder.get_stats()
            summary.update({
                'eeg_samples': stats['eeg_samples'],
                'ppg_samples': stats['ppg_samples'],
                'imu_samples': stats['imu_samples'],
                'last_heart_rate': stats['last_heart_rate'],
                'decode_errors': stats['decode_errors']
            })
        
        if self.raw_stream:
            info = self.raw_stream.get_file_info()
            summary['file_info'] = info
        
        return summary

# Convenience functions
async def stream_only(duration_seconds: int = 30, preset: str = 'p1034'):
    """
    Stream data without saving (real-time processing only)
    
    Args:
        duration_seconds: How long to stream
        preset: Sensor configuration
    """
    client = MuseStreamClient(save_raw=False, decode_realtime=True)
    
    # Find device
    device = await client.find_device()
    if not device:
        print("No Muse device found")
        return None
    
    # Stream without saving
    success = await client.connect_and_stream(
        device.address,
        duration_seconds=duration_seconds,
        preset=preset
    )
    
    if success:
        summary = client.get_summary()
        print(f"\nSession complete!")
        print(f"Packets: {summary['packets_received']}")
        if 'eeg_samples' in summary:
            print(f"EEG samples: {summary['eeg_samples']}")
        if 'last_heart_rate' in summary and summary['last_heart_rate']:
            print(f"Last heart rate: {summary['last_heart_rate']:.0f} BPM")
        return summary
    
    return None

async def stream_and_save(duration_seconds: int = 30, preset: str = 'p1034'):
    """
    Stream AND save data to binary file
    
    Args:
        duration_seconds: How long to stream
        preset: Sensor configuration
    """
    client = MuseStreamClient(save_raw=True, decode_realtime=True)
    
    # Find device
    device = await client.find_device()
    if not device:
        print("No Muse device found")
        return None
    
    # Stream and save
    success = await client.connect_and_stream(
        device.address,
        duration_seconds=duration_seconds,
        preset=preset
    )
    
    if success:
        summary = client.get_summary()
        print(f"\nSession complete!")
        print(f"Packets: {summary['packets_received']}")
        if 'file_info' in summary:
            print(f"Saved to: {summary['file_info']['filepath']}")
            print(f"File size: {summary['file_info']['file_size_mb']:.1f} MB")
        return summary
    
    return None

# Example usage
if __name__ == "__main__":
    import asyncio
    
    async def example():
        """Example with callbacks"""
        client = MuseStreamClient()
        
        # Register callbacks
        client.on_eeg(lambda data: print(f"EEG: {len(data['channels'])} channels"))
        client.on_heart_rate(lambda hr: print(f"Heart Rate: {hr:.0f} BPM"))
        
        # Find and connect
        device = await client.find_device()
        if device:
            await client.connect_and_stream(device.address, duration_seconds=30)
            
            # Show summary
            summary = client.get_summary()
            print(f"\nSummary: {summary}")
    
    # Run example
    asyncio.run(example())