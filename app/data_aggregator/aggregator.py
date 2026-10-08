import os
import time
import socket
import struct
import threading
import json
import zlib
from datetime import datetime, timezone
from typing import Dict, List, Optional, Any
import numpy as np
import paho.mqtt.client as mqtt
import psycopg2
from psycopg2.extras import execute_values
from psycopg2.pool import ThreadedConnectionPool
from loguru import logger

from db import DATABASE_URL, SessionLocal
from config import (
    MQTT_BROKER,
    MQTT_PORT,
    MQTT_USER,
    MQTT_PASSKEY,
    BASE_UDP_PORT,
    GATEWAY_IP,
    AUTO_SCHEDULER_ENABLED,
    MEASUREMENT_INTERVAL_SEC,
    SAMPLE_DURATION_SEC,
    MEASUREMENT_AXIS
)
from models.models import (
    MasterTable as MasterTableModel,
    Checkpoint as CheckpointModel,
    Machine as MachineModel,
    TrendMetric as TrendMetricModel,
    WaveformChunk as WaveformChunkModel
)
from services.signal_processing import compute_time_domain_metrics

# Clean DSN for psycopg2
DB_DSN = DATABASE_URL.replace("postgresql+psycopg2://", "postgresql://")

# Full-scale range sensitivity multipliers (g/LSB)
FS_RANGES = {
    "2": 0.000061,
    "4": 0.000122,
    "8": 0.000244,
    "16": 0.000488
}
DEFAULT_SENSITIVITY = 0.000122  # ±4g
SAMPLING_RATE = 26666.666

# UDP packet layout: Seq (uint32), 200 tri-axial samples (600 int16), Scale (uint16), Timestamp (uint64), Axis (uint8)
PACKET_FORMAT = "<I600hHQB"
PACKET_SIZE = struct.calcsize(PACKET_FORMAT)  # 1215 bytes


def detect_local_ip(target_ip: str) -> str:
    """Auto-detect which local IP interface (e.g. 10.42.0.1 or 172.18.x.x) routes to the target node."""
    if GATEWAY_IP:
        return GATEWAY_IP
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target_ip, 1))
        ip = s.getsockname()[0]
        return ip if ip and not ip.startswith("127.") else "127.0.0.1"
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


class UDPStreamIngester:
    """
    Handles high-throughput UDP ingestion, real-time metric extraction,
    and tiered database writes (1 Hz Trend Metrics + Compressed Waveform Chunks).
    """
    def __init__(self, device_name: str, port: int, checkpoint_id: int, pool: ThreadedConnectionPool, broadcast_callback=None):
        self.device_name = device_name
        self.port = port
        self.checkpoint_id = checkpoint_id
        self.pool = pool
        self.broadcast_callback = broadcast_callback
        
        self.stop_event = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self.sock: Optional[socket.socket] = None
        
        self.axis: Optional[str] = None
        self.current_fs: str = "4"
        self.sensitivity: float = DEFAULT_SENSITIVITY
        self.records_flushed = 0
        self.chunks_flushed = 0
        self.time_offset_us: Optional[int] = None
        self.last_packet_time = time.time()
        
        # 1-second rolling accumulation buffer (~26,624 samples)
        self.second_raw_int16 = []
        self.second_start_time: Optional[datetime] = None

    def start(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1048576)  # 1 MB OS buffer
        except OSError as e:
            logger.warning(f"[{self.device_name}] Could not enlarge SO_RCVBUF: {e}")
            
        self.sock.bind(("0.0.0.0", self.port))
        self.sock.settimeout(1.0)
        
        self.thread = threading.Thread(
            target=self._run_loop, 
            name=f"ingest_{self.device_name}_{self.port}", 
            daemon=True
        )
        self.thread.start()
        logger.info(f"[{self.device_name}] Ingestion engine listening on UDP port {self.port} (Checkpoint {self.checkpoint_id})")

    def stop(self):
        self.stop_event.set()
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
        if self.thread:
            self.thread.join(timeout=2.0)
        logger.info(f"[{self.device_name}] Ingestion stopped. Flushed {self.records_flushed} trend records & {self.chunks_flushed} waveform chunks.")

    def _flush_second_block(self, conn, raw_int16_list: List[int], start_dt: datetime, axis: str, sensitivity: float):
        if not raw_int16_list:
            return

        raw_array = np.array(raw_int16_list, dtype=np.int16)
        samples_g = raw_array * sensitivity
        
        # Compute Time-Domain & ISO 10816 Metrics
        metrics = compute_time_domain_metrics(samples_g, SAMPLING_RATE)
        
        # Compress Raw int16 binary buffer with zlib
        compressed_bytes = zlib.compress(raw_array.tobytes(), level=4)
        
        try:
            with conn.cursor() as cur:
                # Insert 1 Hz trend metric
                sql_trend = """
                    INSERT INTO trend_metric (
                        checkpoint_id, timestamp, axis,
                        accel_rms, accel_peak, accel_p2p,
                        crest_factor, kurtosis, velocity_rms, iso_zone
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """
                cur.execute(sql_trend, (
                    self.checkpoint_id, start_dt, axis,
                    metrics["accel_rms"], metrics["accel_peak"], metrics["accel_p2p"],
                    metrics["crest_factor"], metrics["kurtosis"],
                    metrics["velocity_rms"], metrics["iso_zone"]
                ))
                
                # Insert compressed waveform chunk
                sql_chunk = """
                    INSERT INTO waveform_chunk (
                        checkpoint_id, axis, start_time,
                        sample_rate, sample_count, sensitivity,
                        compression, raw_bytes
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """
                cur.execute(sql_chunk, (
                    self.checkpoint_id, axis, start_dt,
                    SAMPLING_RATE, len(raw_array), sensitivity,
                    'zlib', psycopg2.Binary(compressed_bytes)
                ))
                
            conn.commit()
            self.records_flushed += 1
            self.chunks_flushed += 1
            
            if self.broadcast_callback:
                self.broadcast_callback(self.device_name, {
                    "checkpoint_id": self.checkpoint_id,
                    "timestamp": start_dt.isoformat(),
                    "axis": axis,
                    "metrics": metrics,
                    "sample_count": len(raw_array)
                })
        except Exception as e:
            conn.rollback()
            logger.error(f"[{self.device_name}] Failed to flush block: {e}")

    def _run_loop(self):
        conn = None
        try:
            conn = self.pool.getconn()
        except Exception as e:
            logger.critical(f"[{self.device_name}] Failed to acquire DB connection from pool: {e}")
            return

        unpack_fn = struct.Struct(PACKET_FORMAT).unpack
        
        try:
            while not self.stop_event.is_set():
                try:
                    data, _ = self.sock.recvfrom(PACKET_SIZE + 100)
                except socket.timeout:
                    continue
                except OSError:
                    break

                if len(data) != PACKET_SIZE:
                    continue

                self.last_packet_time = time.time()

                try:
                    unpacked = unpack_fn(data)
                    seq = unpacked[0]
                    raw_samples = unpacked[1:1025]
                    fs_raw = unpacked[1025]
                    timestamp_us = unpacked[1026]
                    axis_raw = unpacked[1027]
                    
                    axis_char = chr(axis_raw) if axis_raw in (ord('X'), ord('Y'), ord('Z')) else 'Z'
                    self.axis = axis_char
                    
                    fs_val = str(fs_raw)
                    if fs_val in FS_RANGES:
                        self.current_fs = fs_val
                        self.sensitivity = FS_RANGES[fs_val]
                        
                    if self.time_offset_us is None:
                        host_now_us = int(time.time() * 1000000.0)
                        self.time_offset_us = host_now_us - timestamp_us
                        
                    packet_dt = datetime.fromtimestamp((self.time_offset_us + timestamp_us) / 1000000.0)
                    
                    if self.second_start_time is None:
                        self.second_start_time = packet_dt
                        
                    self.second_raw_int16.extend(raw_samples)
                    
                    # Accumulate 1 full second of samples (~26 packets)
                    if len(self.second_raw_int16) >= 26624:
                        block_data = list(self.second_raw_int16)
                        block_start = self.second_start_time
                        self.second_raw_int16.clear()
                        self.second_start_time = None
                        
                        self._flush_second_block(conn, block_data, block_start, self.axis, self.sensitivity)

                except Exception as e:
                    logger.error(f"[{self.device_name}] Packet unpack error: {e}")
                    
            if self.second_raw_int16 and self.second_start_time:
                if len(self.second_raw_int16) >= 13000:
                    self._flush_second_block(conn, self.second_raw_int16, self.second_start_time, self.axis or 'Z', self.sensitivity)
                
        finally:
            if conn:
                self.pool.putconn(conn)


class VibrationDataAggregator:
    """
    Fleet Coordinator & Edge Automated Scheduler:
    - Subscribes to MQTT status telemetry.
    - Automated 10-minute periodic burst scheduler (Single Axis, e.g. Z).
    - Remote MQTT command proxy for Web Applications.
    """
    def __init__(
        self,
        broker_ip: str = MQTT_BROKER,
        broker_port: int = MQTT_PORT,
        base_udp_port: int = BASE_UDP_PORT,
        passkey: str = MQTT_PASSKEY,
        interval_sec: int = MEASUREMENT_INTERVAL_SEC,
        duration_sec: int = SAMPLE_DURATION_SEC,
        axis: str = MEASUREMENT_AXIS,
        scheduler_enabled: bool = AUTO_SCHEDULER_ENABLED
    ):
        self.broker_ip = broker_ip
        self.broker_port = broker_port
        self.base_udp_port = base_udp_port
        self.passkey = passkey
        
        # Scheduler parameters (10 mins = 600s, 5s burst, Z axis)
        self.interval_sec = interval_sec
        self.duration_sec = duration_sec
        self.axis = axis
        self.scheduler_enabled = scheduler_enabled
        self.last_scheduled_run = time.time()  # Start countdown from now for 10 minutes
        
        self.active_streams: Dict[str, UDPStreamIngester] = {}
        self.streams_lock = threading.Lock()
        
        self.discovered_nodes: Dict[str, Dict[str, Any]] = {}
        self.nodes_lock = threading.Lock()
        
        self.pool = ThreadedConnectionPool(minconn=2, maxconn=30, dsn=DB_DSN)
        
        # MQTT Client
        try:
            self.mqtt_client = mqtt.Client(
                callback_api_version=mqtt.CallbackAPIVersion.VERSION2
                if hasattr(mqtt, "CallbackAPIVersion") else None
            )
        except Exception:
            self.mqtt_client = mqtt.Client()
            
        self.mqtt_client.on_connect = self._on_mqtt_connect
        self.mqtt_client.on_message = self._on_mqtt_message
        self.mqtt_client.on_disconnect = self._on_mqtt_disconnect
        
        self._running = False

    def start(self):
        if self._running:
            return
        self._running = True
        logger.info(f"Starting Edge Aggregator Daemon (Scheduler: Every {self.interval_sec}s, Duration: {self.duration_sec}s, Axis: {self.axis})...")
        
        try:
            self.mqtt_client.username_pw_set(MQTT_USER, self.passkey)
        except Exception:
            pass
            
        try:
            self.mqtt_client.connect_async(self.broker_ip, self.broker_port, keepalive=60)
            self.mqtt_client.loop_start()
        except Exception as e:
            logger.error(f"MQTT connection failed to start: {e}")
            
        # Start background threads
        threading.Thread(target=self._scheduler_loop, daemon=True, name="edge_scheduler").start()
        threading.Thread(target=self._stale_cleanup_loop, daemon=True, name="stale_cleaner").start()

    def stop(self):
        self._running = False
        self.mqtt_client.loop_stop()
        self.mqtt_client.disconnect()
        
        with self.streams_lock:
            for device_name, ingester in list(self.active_streams.items()):
                ingester.stop()
                self._close_checkpoint(ingester.checkpoint_id)
            self.active_streams.clear()
            
        self.pool.closeall()
        logger.info("Vibration Data Aggregator Service stopped.")

    def send_command(self, device_id: str, command: str) -> bool:
        """Send a remote command to a node via MQTT."""
        if not self._running or not self.mqtt_client:
            logger.error("Cannot send command: MQTT client is not connected.")
            return False
            
        topic = f"wvm/{device_id}/command"
        payload = f"{self.passkey} {command}"
        res = self.mqtt_client.publish(topic, payload, qos=1)
        if res.rc == mqtt.MQTT_ERR_SUCCESS:
            logger.info(f"Dispatched command to {topic} -> '{command}'")
            return True
        else:
            logger.error(f"Failed to dispatch command to {topic} (rc={res.rc})")
            return False

    def trigger_scheduled_burst_for_device(self, device_id: str, ip: str, port: int = BASE_UDP_PORT):
        """Executes a single-axis measurement burst on a node for the configured duration."""
        gateway_ip = detect_local_ip(ip)
        logger.info(f"[SCHEDULER] Triggering {self.duration_sec}s burst on '{device_id}' (Axis: {self.axis}, Stream destination: {gateway_ip}:{port})...")
        
        # 1. Set configured axis
        self.send_command(device_id, f"SET_AXIS {self.axis}")
        time.sleep(0.2)
        
        # 2. Start streaming
        self.send_command(device_id, f"START {gateway_ip}:{port}")
        
        # 3. Wait for configured sample duration
        time.sleep(self.duration_sec)
        
        # 4. Stop streaming
        self.send_command(device_id, "STOP")
        logger.info(f"[SCHEDULER] Completed {self.duration_sec}s burst on '{device_id}'.")

    def trigger_all_nodes_now(self):
        """Manually trigger immediate burst on all online nodes."""
        now = time.time()
        online_nodes = []
        with self.nodes_lock:
            for name, info in self.discovered_nodes.items():
                if (now - info.get("last_seen", 0)) < 30.0:
                    online_nodes.append((name, info.get("ip"), info.get("port", self.base_udp_port)))
                    
        for name, ip, port in online_nodes:
            threading.Thread(target=self.trigger_scheduled_burst_for_device, args=(name, ip, port), daemon=True).start()

    def get_scheduler_status(self) -> Dict[str, Any]:
        now = time.time()
        next_run_in = max(0, int(self.interval_sec - (now - self.last_scheduled_run)))
        return {
            "enabled": self.scheduler_enabled,
            "interval_seconds": self.interval_sec,
            "interval_minutes": round(self.interval_sec / 60.0, 1),
            "sample_duration_seconds": self.duration_sec,
            "measurement_axis": self.axis,
            "next_run_in_seconds": next_run_in,
            "active_streams_count": len(self.active_streams)
        }

    def _scheduler_loop(self):
        """Automated 10-minute periodic scheduler loop."""
        time.sleep(5.0)  # Initial wait for network / broker stabilization
        while self._running:
            now = time.time()
            if self.scheduler_enabled and (now - self.last_scheduled_run >= self.interval_sec):
                self.last_scheduled_run = now
                logger.info(f"[SCHEDULER] Running automated periodic measurement cycle (Interval: {self.interval_sec}s)...")
                
                online_nodes = []
                with self.nodes_lock:
                    for name, info in self.discovered_nodes.items():
                        if (now - info.get("last_seen", 0)) < 30.0:
                            online_nodes.append((name, info.get("ip"), info.get("port", self.base_udp_port)))
                
                if not online_nodes:
                    logger.info("[SCHEDULER] No online nodes discovered for this cycle.")
                else:
                    for name, ip, port in online_nodes:
                        threading.Thread(
                            target=self.trigger_scheduled_burst_for_device,
                            args=(name, ip, port),
                            daemon=True
                        ).start()
            
            time.sleep(2.0)

    def get_fleet_status(self) -> List[Dict[str, Any]]:
        now = time.time()
        result = []
        with self.nodes_lock:
            for name, info in self.discovered_nodes.items():
                is_online = (now - info.get("last_seen", 0)) < 30.0
                is_streaming = name in self.active_streams
                result.append({
                    "device_id": name,
                    "ip": info.get("ip"),
                    "port": info.get("port"),
                    "rssi": info.get("rssi"),
                    "state": "STREAMING" if is_streaming else (info.get("state") if is_online else "OFFLINE"),
                    "online": is_online,
                    "last_seen_sec_ago": int(now - info.get("last_seen", 0)),
                    "active_checkpoint_id": self.active_streams[name].checkpoint_id if is_streaming else None
                })
        return result

    def _on_mqtt_connect(self, client, userdata, flags, rc, *args, **kwargs):
        code = rc.value if hasattr(rc, "value") else rc
        if code == 0:
            logger.info(f"MQTT Connected to broker {self.broker_ip}:{self.broker_port}")
            client.subscribe("wvm/+/status", qos=0)
        else:
            logger.error(f"MQTT Connection refused (code {code})")

    def _on_mqtt_disconnect(self, client, userdata, *args, **kwargs):
        logger.warning("MQTT Disconnected from broker.")

    def _on_mqtt_message(self, client, userdata, msg):
        try:
            parts = msg.topic.split("/")
            if len(parts) < 3:
                return
            device_name = parts[1]
            
            payload = json.loads(msg.payload.decode("utf-8"))
            ip = payload.get("ip")
            state = payload.get("state", "UNKNOWN")
            port = payload.get("port", self.base_udp_port)
            rssi = payload.get("rssi", 0)
            
            with self.nodes_lock:
                self.discovered_nodes[device_name] = {
                    "ip": ip,
                    "state": state,
                    "port": port,
                    "rssi": rssi,
                    "last_seen": time.time()
                }
            
            if not ip or ip == "0.0.0.0":
                return
                
            if state == "STREAMING":
                self._start_device_ingestion(device_name, ip, port)
            elif state in ("STOPPED", "IDLE"):
                self._stop_device_ingestion(device_name)
                
        except Exception as e:
            logger.error(f"MQTT status parsing error: {e}")

    def _start_device_ingestion(self, device_name: str, device_ip: str, port: int):
        with self.streams_lock:
            if device_name in self.active_streams:
                return
                
            logger.info(f"Device '{device_name}' is STREAMING. Initializing ingestion on port {port}...")
            
            db = SessionLocal()
            try:
                master = db.query(MasterTableModel).filter(MasterTableModel.device_id == device_name).first()
                if not master:
                    machine = db.query(MachineModel).first()
                    if not machine:
                        machine = MachineModel(
                            work_center_id="SHOPFLOOR_MAIN",
                            type="CNC Machine",
                            make="Generic",
                            model="Generic",
                            remarks="Auto-created by Aggregator"
                        )
                        db.add(machine)
                        db.commit()
                        db.refresh(machine)
                        
                    master = MasterTableModel(
                        machine_id=machine.id,
                        device_id=device_name,
                        measurement_point="Main Spindle Bearing",
                        ball_circle_diameter=7.94,
                        pitch_circle_diameter=38.5,
                        no_of_balls=9,
                        angle=0.0,
                        rpm=1500.0
                    )
                    db.add(master)
                    db.commit()
                    db.refresh(master)
                
                # Create Checkpoint
                checkpoint = CheckpointModel(
                    master_id=master.id,
                    start=datetime.now(),
                    is_base=False
                )
                db.add(checkpoint)
                db.commit()
                db.refresh(checkpoint)
                checkpoint_id = checkpoint.id
            except Exception as e:
                logger.error(f"Database error during checkpoint creation: {e}")
                return
            finally:
                db.close()

            # Start Ingester
            ingester = UDPStreamIngester(
                device_name=device_name,
                port=port,
                checkpoint_id=checkpoint_id,
                pool=self.pool,
                broadcast_callback=self._broadcast_live_metric
            )
            ingester.start()
            self.active_streams[device_name] = ingester

    def _stop_device_ingestion(self, device_name: str):
        with self.streams_lock:
            ingester = self.active_streams.pop(device_name, None)
            if ingester:
                logger.info(f"Stopping ingestion stream for device '{device_name}'...")
                ingester.stop()
                self._close_checkpoint(ingester.checkpoint_id, exact_duration=float(ingester.chunks_flushed))

    def _close_checkpoint(self, checkpoint_id: int, exact_duration: Optional[float] = None):
        db = SessionLocal()
        try:
            checkpoint = db.query(CheckpointModel).filter(CheckpointModel.id == checkpoint_id).first()
            if checkpoint:
                end_time = datetime.now()
                checkpoint.end = end_time
                if exact_duration is not None and exact_duration > 0:
                    checkpoint.duration = round(float(exact_duration), 2)
                elif checkpoint.start:
                    checkpoint.duration = round((end_time - checkpoint.start).total_seconds(), 2)
                db.commit()
                logger.info(f"Finalized Checkpoint ID {checkpoint_id} (Duration: {checkpoint.duration:.1f}s)")
        except Exception as e:
            logger.error(f"Failed to close Checkpoint ID {checkpoint_id}: {e}")
        finally:
            db.close()

    def _stale_cleanup_loop(self):
        while self._running:
            time.sleep(10.0)
            now = time.time()
            with self.streams_lock:
                for name, ingester in list(self.active_streams.items()):
                    if now - ingester.last_packet_time > 30.0:
                        logger.warning(f"Device '{name}' has had no packets for 30s. Cleaning up session.")
                        self.active_streams.pop(name)
                        ingester.stop()
                        self._close_checkpoint(ingester.checkpoint_id)

    def _broadcast_live_metric(self, device_name: str, payload: Dict[str, Any]):
        pass
