import socket
import struct
import time
import threading


class WVMDevice:
    STALE_TIMEOUT_SEC = 30  # Remove device if no status received for this many seconds

    def __init__(self, name, udp_port):
        self.name = name
        self.udp_port = udp_port
        self.ip_address = "—"
        self.ota_progress = 0

        # Live state
        self.state = "UNKNOWN"
        self.rssi = -127
        self.last_seen = time.time()

        # Configurable parameters
        self.selected_axis = "X"
        self.selected_range = "4"

        # Metrics (protected by metrics_lock)
        self.metrics_lock = threading.Lock()
        self.total_packets = 0
        self.lost_packets = 0
        self.last_seq = None
        self.packet_count_sec = 0
        self.sample_count_sec = 0
        self.byte_count_sec = 0
        self.latencies = []
        self.time_offset = None
        self._raw_jitter = 0.0      # Instantaneous jitter (for EMA input)
        self._ema_jitter = 0.0      # Smoothed jitter (EMA, alpha=0.05)
        self._EMA_ALPHA = 0.05      # Low alpha = very smooth, slow-moving

        # Rolling display metrics (safe to read without lock after update)
        self.packet_rate = 0.0
        self.sample_rate = 0.0
        self.throughput_kbps = 0.0
        self.jitter_ms = 0.0
        self.loss_pct = 0.0

        # Receiver thread management
        self._streaming_active = False
        self._udp_sock = None
        self._udp_thread = None
        self._stream_lock = threading.Lock()

    @property
    def is_stale(self):
        return (time.time() - self.last_seen) > self.STALE_TIMEOUT_SEC

    @property
    def is_streaming(self):
        return self._streaming_active

    def start_streaming(self):
        """Bind UDP socket and start receiver thread. Returns (ok, message)."""
        with self._stream_lock:
            self._stop_streaming_locked()

            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.settimeout(1.0)  # Allow graceful thread exit on stop
            try:
                sock.bind(("0.0.0.0", self.udp_port))
            except OSError as e:
                sock.close()
                return False, f"Cannot bind UDP port {self.udp_port}: {e}"

            # Reset all metrics on fresh stream start
            with self.metrics_lock:
                self.total_packets = 0
                self.lost_packets = 0
                self.last_seq = None
                self.packet_count_sec = 0
                self.sample_count_sec = 0
                self.byte_count_sec = 0
                self.latencies.clear()
                self.time_offset = None
                self._raw_jitter = 0.0
                self._ema_jitter = 0.0
                self.packet_rate = 0.0
                self.sample_rate = 0.0
                self.throughput_kbps = 0.0
                self.jitter_ms = 0.0
                self.loss_pct = 0.0

            self._udp_sock = sock
            self._streaming_active = True
            self._udp_thread = threading.Thread(
                target=self._udp_receiver_worker, daemon=True, name=f"udp_{self.name}"
            )
            self._udp_thread.start()
            return True, f"UDP listener bound to port {self.udp_port}"

    def stop_streaming(self):
        """Gracefully stop the UDP receiver thread."""
        with self._stream_lock:
            self._stop_streaming_locked()

    def _stop_streaming_locked(self):
        """Must be called with _stream_lock held."""
        self._streaming_active = False
        if self._udp_sock:
            try:
                self._udp_sock.close()
            except Exception:
                pass
            self._udp_sock = None
        if self._udp_thread and self._udp_thread.is_alive():
            self._udp_thread.join(timeout=1.5)
        self._udp_thread = None

    def update_periodic_metrics(self):
        """Called every second to compute rolling display metrics."""
        with self.metrics_lock:
            pkts = self.packet_count_sec
            samples = self.sample_count_sec
            byt = self.byte_count_sec
            self.packet_count_sec = 0
            self.sample_count_sec = 0
            self.byte_count_sec = 0

            self.packet_rate = float(pkts)
            self.sample_rate = float(samples)
            self.throughput_kbps = byt / 1024.0

            total_attempted = self.total_packets + self.lost_packets
            self.loss_pct = (
                (self.lost_packets / total_attempted * 100.0)
                if total_attempted > 0
                else 0.0
            )

    def _udp_receiver_worker(self):
        packet_format = "<I1024hHQB"
        expected_size = 2063

        while self._streaming_active:
            sock = self._udp_sock
            if sock is None:
                break
            try:
                data, addr = sock.recvfrom(2200)
            except socket.timeout:
                continue  # Allow checking _streaming_active
            except OSError:
                break  # Socket was closed externally

            if len(data) != expected_size:
                continue

            try:
                local_arrival_us = time.perf_counter() * 1_000_000.0
                unpacked = struct.unpack(packet_format, data)
                seq = unpacked[0]
                count = unpacked[1025]
                timestamp_us = unpacked[1026]

                if addr and len(addr) > 0:
                    self.ip_address = addr[0]

                with self.metrics_lock:
                    if self.last_seq is not None:
                        diff = seq - self.last_seq
                        if diff > 1:
                            self.lost_packets += diff - 1
                        elif diff <= 0:
                            # Sequence wrapped or reset
                            self.last_seq = None

                    self.total_packets += 1
                    self.last_seq = seq
                    self.packet_count_sec += 1
                    self.sample_count_sec += count
                    self.byte_count_sec += len(data)

                    if self.time_offset is None:
                        self.time_offset = local_arrival_us - timestamp_us

                    rel_ms = ((local_arrival_us - timestamp_us) - self.time_offset) / 1000.0
                    self.latencies.append(rel_ms)
                    if len(self.latencies) > 50:
                        self.latencies.pop(0)

                    if self.latencies:
                        avg = sum(self.latencies) / len(self.latencies)
                        self._raw_jitter = sum(abs(x - avg) for x in self.latencies) / len(self.latencies)
                        # EMA smoothing — jitter_ms only updated here; display reads it
                        self._ema_jitter = (
                            self._EMA_ALPHA * self._raw_jitter
                            + (1.0 - self._EMA_ALPHA) * self._ema_jitter
                        )
                        self.jitter_ms = self._ema_jitter

            except Exception:
                continue  # Malformed packet — skip silently
