import os
import time
import socket
import json
import threading
from http.server import HTTPServer, SimpleHTTPRequestHandler, ThreadingHTTPServer
import paho.mqtt.client as mqtt
from .device import WVMDevice


class WVMService:
    RECONNECT_DELAY_SEC = 5
    STALE_CHECK_INTERVAL_SEC = 10

    def __init__(self, broker_ip="192.168.68.51", broker_port=1883, base_udp_port=12345, mqtt_user="", mqtt_pass=""):
        self.broker_ip = broker_ip
        self.broker_port = broker_port
        self.base_udp_port = base_udp_port
        self.mqtt_user = mqtt_user
        self.mqtt_pass = mqtt_pass
        self.mqtt_auth_failed = False
        self.next_udp_port = base_udp_port
        self.system_passkey = "SMPM"

        self.devices = {}          # name -> WVMDevice
        self.devices_lock = threading.Lock()

        # Log storage
        self.logs_list = []
        self.logs_lock = threading.Lock()
        self.log_callback = None   # Set by GUI to receive live updates

        # MQTT state
        self.mqtt_connected = False
        self._client = None
        self._running = False
        self._reconnect_thread = None

        # Local IP of the hotspot / bridge interface
        self.local_ip = self._detect_local_ip()

        # OTA HTTP Server state
        self.ota_server = None
        self.ota_server_thread = None
        self.ota_server_port = 8082
        self.ota_directory = ""

    # ------------------------------------------------------------------ #
    #  Logging
    # ------------------------------------------------------------------ #

    def log(self, message):
        timestamp = time.strftime("[%H:%M:%S]")
        line = f"{timestamp} {message}"
        with self.logs_lock:
            self.logs_list.append(line)
            if len(self.logs_list) > 300:
                self.logs_list.pop(0)
        cb = self.log_callback
        if cb:
            try:
                cb(line)
            except Exception:
                pass
        else:
            print(line)

    def clear_logs(self, sender=None, app_data=None):
        with self.logs_lock:
            self.logs_list.clear()
        try:
            import dearpygui.dearpygui as dpg
            if dpg.does_item_exist("log_container"):
                dpg.delete_item("log_container", children_only=True)
        except Exception:
            pass
        self.log("Logs cleared.")

    def copy_logs(self, sender=None, app_data=None):
        try:
            import dearpygui.dearpygui as dpg
            with self.logs_lock:
                text = "\n".join(self.logs_list)
            dpg.set_clipboard_text(text)
            self.log("Logs copied to clipboard.")
        except Exception as e:
            self.log(f"Copy failed: {e}")

    # ------------------------------------------------------------------ #
    #  Network helpers
    # ------------------------------------------------------------------ #

    def _detect_local_ip(self):
        # 1. Try routing query for a public IP to get the primary physical interface
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 1))
            ip = s.getsockname()[0]
            if ip and ip != "127.0.0.1":
                return ip
        except Exception:
            pass
        finally:
            s.close()

        # 2. Try routing query to the broker IP
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((self.broker_ip, 1))
            ip = s.getsockname()[0]
            if ip and ip != "127.0.0.1":
                return ip
        except Exception:
            pass
        finally:
            s.close()

        # Fallback
        return "192.168.68.51"

    # ------------------------------------------------------------------ #
    #  Lifecycle
    # ------------------------------------------------------------------ #

    def start(self):
        if self._running:
            return
        self._running = True
        self.local_ip = self._detect_local_ip()
        self.log(f"WVM Service starting — local IP: {self.local_ip}")
        self._connect_mqtt()

        # Background threads
        threading.Thread(target=self._metrics_loop, daemon=True, name="MetricsLoop").start()
        threading.Thread(target=self._stale_device_loop, daemon=True, name="StaleLoop").start()
        threading.Thread(target=self._discovery_broadcast_loop, daemon=True, name="DiscoveryBroadcast").start()

    def stop(self):
        self._running = False
        self._disconnect_mqtt()
        self.stop_ota_server()
        with self.devices_lock:
            for dev in list(self.devices.values()):
                try:
                    dev.stop_streaming()
                except Exception:
                    pass
        self.log("Service stopped.")

    def restart_mqtt(self):
        """Disconnect and reconnect MQTT without affecting devices."""
        self.log("Restarting MQTT connection...")
        self._disconnect_mqtt()
        time.sleep(1.0)
        self._connect_mqtt()

    # ------------------------------------------------------------------ #
    #  MQTT internal
    # ------------------------------------------------------------------ #

    def _build_client(self):
        try:
            client = mqtt.Client(
                callback_api_version=mqtt.CallbackAPIVersion.VERSION2
                if hasattr(mqtt, "CallbackAPIVersion") else None
            )
        except Exception:
            client = mqtt.Client()
        client.on_connect    = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message    = self._on_message
        if self.mqtt_user or self.mqtt_pass:
            client.username_pw_set(self.mqtt_user, self.mqtt_pass)
        elif self.system_passkey:
            client.username_pw_set("wvm_monitor", self.system_passkey)
        return client

    def _connect_mqtt(self):
        self._disconnect_mqtt()
        self.mqtt_auth_failed = False
        try:
            self._client = self._build_client()
            self._client.connect(self.broker_ip, self.broker_port, keepalive=60)
            self._client.loop_start()
        except Exception as e:
            self.log(f"MQTT connect error: {e}. Will retry in {self.RECONNECT_DELAY_SEC}s.")
            self.mqtt_connected = False
            self._schedule_reconnect()

    def _disconnect_mqtt(self):
        self.mqtt_connected = False
        if self._client:
            try:
                self._client.loop_stop()
                self._client.disconnect()
            except Exception:
                pass
            self._client = None

    def _schedule_reconnect(self):
        if self._reconnect_thread and self._reconnect_thread.is_alive():
            return

        def _reconnect():
            time.sleep(self.RECONNECT_DELAY_SEC)
            if self._running and not self.mqtt_connected:
                self.log("Attempting MQTT reconnect...")
                self._connect_mqtt()

        self._reconnect_thread = threading.Thread(target=_reconnect, daemon=True, name="MqttReconnect")
        self._reconnect_thread.start()

    # ------------------------------------------------------------------ #
    #  MQTT callbacks
    # ------------------------------------------------------------------ #

    def _on_connect(self, client, userdata, flags, rc, *args, **kwargs):
        code = rc
        if hasattr(code, "value"):
            code = code.value
        if code == 0:
            self.mqtt_connected = True
            self.log(f"MQTT connected to {self.broker_ip}:{self.broker_port}")
            client.subscribe("wvm/+/status", qos=0)
            self.log("Subscribed to wvm/+/status (wildcard)")
        else:
            if code in (4, 5, 134, 135):
                self.mqtt_auth_failed = True
                self.log(f"MQTT connection refused (code {code}): Bad username or password. Aborting connection.")
                self.stop()
            else:
                self.log(f"MQTT connection refused (code {code}). Will retry.")
                self._schedule_reconnect()

    def _on_disconnect(self, client, userdata, *args, **kwargs):
        # Support both paho-mqtt v1 (3 args: client, userdata, rc)
        # and v2 (5 args: client, userdata, flags, reason_code, properties)
        rc = None
        if len(args) == 1:
            rc = args[0]
        elif len(args) >= 2:
            rc = args[1]

        if rc is not None and hasattr(rc, "value"):
            rc = rc.value

        self.mqtt_connected = False
        if self._running:
            self.log(f"MQTT disconnected (code {rc}). Reconnecting...")
            self._schedule_reconnect()

    def _on_message(self, client, userdata, msg):
        try:
            parts = msg.topic.split("/")
            if len(parts) < 3:
                return
            device_name = parts[1]

            try:
                payload = json.loads(msg.payload.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as e:
                self.log(f"Bad payload on {msg.topic}: {e}")
                return

            state = payload.get("state", "UNKNOWN")
            rssi  = payload.get("rssi", -127)
            ip_address = payload.get("ip", "—")
            progress = payload.get("progress", 0)

            # Evict old device ID immediately upon successful OTA (since it is rebooting)
            if state == "OTA_DONE" or progress >= 100:
                with self.devices_lock:
                    if device_name in self.devices:
                        old_dev = self.devices[device_name]
                        try:
                            old_dev.stop_streaming()
                        except Exception:
                            pass
                        del self.devices[device_name]
                        self.log(f"[OTA] Evicted updating device '{device_name}' (OTA complete, rebooting...)")
                return

            with self.devices_lock:
                if len(device_name) >= 12:
                    mac_suffix = device_name[-12:].lower()
                    to_remove = []
                    for existing_name in list(self.devices.keys()):
                        if existing_name.lower() != device_name.lower() and existing_name.lower().endswith(mac_suffix):
                            to_remove.append(existing_name)
                    for name in to_remove:
                        old_dev = self.devices[name]
                        try:
                            old_dev.stop_streaming()
                        except Exception:
                            pass
                        del self.devices[name]
                        self.log(f"[STALE] Evicted old device ID '{name}' (new ID '{device_name}' registered)")

                if device_name not in self.devices:
                    port = self.next_udp_port
                    self.next_udp_port += 1
                    self.devices[device_name] = WVMDevice(device_name, port)
                    self.log(f"[DISCOVERY] '{device_name}' appeared — UDP port {port} assigned")

                dev = self.devices[device_name]
                dev.state     = state
                dev.rssi      = rssi
                dev.ip_address = ip_address
                dev.ota_progress = progress
                dev.last_seen = time.time()

        except Exception as e:
            self.log(f"_on_message error ({msg.topic}): {e}")

    # ------------------------------------------------------------------ #
    #  Commands
    # ------------------------------------------------------------------ #

    def publish_cmd(self, device_name, cmd_str):
        if not self.mqtt_connected or not self._client:
            self.log(f"[!] Cannot send to '{device_name}': MQTT not connected")
            return False
        topic = f"wvm/{device_name}/command"
        secured_cmd = f"{self.system_passkey} {cmd_str}"
        try:
            result = self._client.publish(topic, secured_cmd, qos=1)
            if result.rc != mqtt.MQTT_ERR_SUCCESS:
                self.log(f"[!] Publish error for '{device_name}': rc={result.rc}")
                return False
            self.log(f"[CMD → {device_name}] '{cmd_str}'")
            return True
        except Exception as e:
            self.log(f"[!] Publish exception for '{device_name}': {e}")
            return False

    def send_start(self, device_name):
        with self.devices_lock:
            dev = self.devices.get(device_name)
        if not dev:
            self.log(f"[!] send_start: device '{device_name}' not found")
            return

        if dev.is_streaming:
            self.log(f"[{device_name}] Already streaming — stopping first")
            dev.stop_streaming()

        # Resolve correct local IP for the interface facing the device
        target_ip = dev.ip_address
        resolved_local_ip = self.local_ip
        if target_ip and target_ip != "—":
            connected = False
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.connect((target_ip, 1))
                ip = s.getsockname()[0]
                s.close()
                if ip and ip != "127.0.0.1":
                    resolved_local_ip = ip
                    connected = True
            except Exception:
                pass
            
            if not connected:
                try:
                    parts = target_ip.split('.')
                    if len(parts) == 4:
                        prefix = f"{parts[0]}.{parts[1]}.{parts[2]}."
                        local_ips = self._get_all_local_ips()
                        for ip in local_ips:
                            if ip.startswith(prefix):
                                resolved_local_ip = ip
                                break
                except Exception:
                    pass

        self.log(f"[{device_name}] Sending start command targeting port {dev.udp_port}")
        self.publish_cmd(device_name, f"START {resolved_local_ip}:{dev.udp_port}")

    def send_stop(self, device_name):
        with self.devices_lock:
            dev = self.devices.get(device_name)
        if not dev:
            self.log(f"[!] send_stop: device '{device_name}' not found")
            return

        dev.stop_streaming()
        self.publish_cmd(device_name, "STOP")
        self.log(f"[{device_name}] Stopped streaming.")

    def send_axis(self, device_name, axis):
        with self.devices_lock:
            dev = self.devices.get(device_name)
        if dev:
            dev.selected_axis = axis
        self.publish_cmd(device_name, f"SET_AXIS {axis}")

    def send_range(self, device_name, scale):
        with self.devices_lock:
            dev = self.devices.get(device_name)
        if dev:
            dev.selected_range = scale
        self.publish_cmd(device_name, f"SET_FS {scale}")

    def send_self_test(self, device_name):
        self.publish_cmd(device_name, "SELF_TEST")

    def send_calibrate(self, device_name):
        self.publish_cmd(device_name, "CALIBRATE")

    def send_ota(self, device_name, url):
        self.publish_cmd(device_name, f"OTA {url}")

    def send_reboot(self, device_name):
        self.publish_cmd(device_name, "REBOOT")

    def publish_config(self, device_name, config_json_str):
        if not self.mqtt_connected or not self._client:
            self.log(f"[!] Cannot send config to '{device_name}': MQTT not connected")
            return False
        topic = f"wvm/{device_name}/config"
        try:
            try:
                config_data = json.loads(config_json_str)
                config_data["passkey"] = self.system_passkey
                config_json_str = json.dumps(config_data)
            except Exception as e:
                self.log(f"[!] JSON parsing error for config passkey injection: {e}")
                return False

            result = self._client.publish(topic, config_json_str, qos=1)
            if result.rc != mqtt.MQTT_ERR_SUCCESS:
                self.log(f"[!] Config publish error for '{device_name}': rc={result.rc}")
                return False
            self.log(f"[CONFIG → {device_name}] '{config_json_str}'")
            return True
        except Exception as e:
            self.log(f"[!] Config publish exception for '{device_name}': {e}")
            return False

    # ------------------------------------------------------------------ #
    #  Background loops
    # ------------------------------------------------------------------ #

    def _metrics_loop(self):
        while self._running:
            with self.devices_lock:
                devs = list(self.devices.values())
            for dev in devs:
                try:
                    dev.update_periodic_metrics()
                except Exception:
                    pass
            time.sleep(1.0)

    def _stale_device_loop(self):
        """Periodically prune devices that have not reported status recently."""
        while self._running:
            time.sleep(self.STALE_CHECK_INTERVAL_SEC)
            removed = []
            with self.devices_lock:
                for name, dev in list(self.devices.items()):
                    if dev.is_stale:
                        try:
                            dev.stop_streaming()
                        except Exception:
                            pass
                        del self.devices[name]
                        removed.append(name)
            for name in removed:
                self.log(f"[STALE] '{name}' removed (no status for {WVMDevice.STALE_TIMEOUT_SEC}s)")

    def _get_all_local_ips(self):
        ips = set()
        try:
            hostname = socket.gethostname()
            for ip in socket.gethostbyname_ex(hostname)[2]:
                if not ip.startswith("127."):
                    ips.add(ip)
        except Exception:
            pass
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ips.add(s.getsockname()[0])
            s.close()
        except Exception:
            pass
        return list(ips)

    def _discovery_broadcast_loop(self):
        self.log(f"[DISCOVERY] Started UDP broker IP broadcast/unicast subnet sweep on port 12344.")
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        
        while self._running:
            try:
                local_ips = self._get_all_local_ips()
                for ip in local_ips:
                    msg = f"WVM_BROKER:{ip}".encode('utf-8')
                    # 1. Standard broadcast on this interface
                    sock.sendto(msg, ('255.255.255.255', 12344))
                    # 2. Subnet sweep (unicast to all IPs in the local /24 subnet for mobile hotspots)
                    parts = ip.split('.')
                    if len(parts) == 4:
                        prefix = f"{parts[0]}.{parts[1]}.{parts[2]}."
                        for i in range(1, 255):
                            target_ip = f"{prefix}{i}"
                            if target_ip != ip:
                                sock.sendto(msg, (target_ip, 12344))
            except Exception as e:
                pass
            time.sleep(3.0)
        sock.close()

    def start_ota_server(self, directory):
        if self.ota_server:
            if self.ota_directory == directory:
                return True
            self.stop_ota_server()

        self.ota_directory = directory
        outer_service = self

        class DualStackServer(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                pass

        class Handler(SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=directory, **kwargs)
            def log_message(self, format, *args):
                outer_service.log(f"[OTA Server] {format % args}")

        Handler.protocol_version = "HTTP/1.1"
        Handler.outer_service = self

        try:
            self.ota_server = DualStackServer(("0.0.0.0", self.ota_server_port), Handler)
            self.ota_server_thread = threading.Thread(
                target=self.ota_server.serve_forever, daemon=True, name="OtaServer"
            )
            self.ota_server_thread.start()
            self.log(f"[OTA Server] Started HTTP server on http://{self.local_ip}:{self.ota_server_port}/ serving {directory}")
            return True
        except Exception as e:
            self.log(f"[OTA Server] Failed to start HTTP server: {e}")
            self.ota_server = None
            return False

    def stop_ota_server(self):
        if self.ota_server:
            try:
                self.ota_server.shutdown()
                self.ota_server.server_close()
            except Exception:
                pass
            self.ota_server = None
        if self.ota_server_thread:
            self.ota_server_thread.join(timeout=1.0)
            self.ota_server_thread = None
        self.log("[OTA Server] Stopped HTTP server.")
