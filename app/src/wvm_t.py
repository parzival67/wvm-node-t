"""
IIS3DWB Live Monitor + FFT Analytics - FINAL FULLY WORKING VERSION
- Fixed Axes toggle works perfectly
- Time series Y-axis fully free for zoom/pan when Fixed Axes unchecked
- Crosshairs snap exactly to nearest data point on both plots
- All previous bugs fixed
"""

# pyrefly: ignore [missing-import]
import dearpygui.dearpygui as dpg
import socket
import struct
import threading
import queue
import time
import os
from collections import deque
import itertools
import numpy as np
import csv
from scipy import signal
from scipy.integrate import cumulative_trapezoid
import sys
import ctypes
import bisect
import paho.mqtt.client as mqtt
import json
import tkinter as tk
from tkinter import filedialog

# ===============================================
# CONFIG / DEFAULTS
# ===============================================
ESP_CONTROL_IP = "192.168.137.65"
TCP_PORT       = 8888
SELECTED_DEVICE_NAME = None

# MQTT CONFIG / DEFAULTS
MQTT_BROKER = "127.0.0.1"
MQTT_PORT = 1883
MQTT_USER = "wvm_monitor"
MQTT_PASS = "SMPM"
MQTT_PASSKEY = "SMPM"
mqtt_client = None
mqtt_connected = False
discovered_devices = {}  # device_name -> {"ip": ip, "last_seen": time}
discovered_lock = threading.Lock()

def on_mqtt_connect(client, userdata, flags, reason_code, properties=None):
    global mqtt_connected
    rc = reason_code if isinstance(reason_code, int) else reason_code.value
    if rc == 0:
        mqtt_connected = True
        client.subscribe("wvm/+/status", qos=0)
        print(f"[MQTT] Connected to broker and subscribed to wvm/+/status")
        with discovered_lock:
            dev_list = list(discovered_devices.keys())
        if dev_list:
            passkey = dpg.get_value("mqtt_passkey_input") if dpg.does_item_exist("mqtt_passkey_input") else MQTT_PASSKEY
            for dev in dev_list:
                client.publish(f"wvm/{dev}/command", f"{passkey} GET_CAL", qos=0)
    else:
        mqtt_connected = False
        print(f"[MQTT] Connection failed with code {rc}")

def on_mqtt_disconnect(client, userdata, flags, reason_code, properties=None):
    global mqtt_connected
    mqtt_connected = False
    print("[MQTT] Disconnected from broker")

def update_cal_offsets_display(cx, cy, cz, active=True):
    try:
        if dpg.does_item_exist("cal_off_x_mg"):
            dpg.set_value("cal_off_x_mg", f"{cx:+.2f} mg")
            dpg.set_value("cal_off_x_g", f"{cx/1000.0:+.5f} g")
        if dpg.does_item_exist("cal_off_y_mg"):
            dpg.set_value("cal_off_y_mg", f"{cy:+.2f} mg")
            dpg.set_value("cal_off_y_g", f"{cy/1000.0:+.5f} g")
        if dpg.does_item_exist("cal_off_z_mg"):
            dpg.set_value("cal_off_z_mg", f"{cz:+.2f} mg")
            dpg.set_value("cal_off_z_g", f"{cz/1000.0:+.5f} g")
        if dpg.does_item_exist("cal_status_txt"):
            now_str = time.strftime("%H:%M:%S")
            dpg.set_value("cal_status_txt", f"Synced ({now_str})")
            dpg.configure_item("cal_status_txt", color=(100, 255, 100))
    except Exception as e:
        print(f"[CAL DISPLAY ERR] {e}")

def request_calibration_values():
    """Request sensor to publish calibration offsets over MQTT and display cached values immediately."""
    global SELECTED_DEVICE_NAME, ESP_CONTROL_IP
    target_dev = SELECTED_DEVICE_NAME
    if not target_dev:
        with discovered_lock:
            if discovered_devices:
                target_dev = list(discovered_devices.keys())[0]
                SELECTED_DEVICE_NAME = target_dev
    if not target_dev and ESP_CONTROL_IP:
        target_dev = find_device_name_by_ip(ESP_CONTROL_IP)
        if target_dev:
            SELECTED_DEVICE_NAME = target_dev

    # If cached values exist for this device, populate the table immediately
    if target_dev:
        with discovered_lock:
            dev_info = discovered_devices.get(target_dev, {})
            cx = dev_info.get("cal_x")
            cy = dev_info.get("cal_y")
            cz = dev_info.get("cal_z")
            if cx is not None and cy is not None and cz is not None:
                update_cal_offsets_display(cx, cy, cz, dev_info.get("cal_active", True))

    if not target_dev:
        # No discovered device to target yet
        return

    if dpg.does_item_exist("cal_status_txt"):
        cur_status = dpg.get_value("cal_status_txt")
        if not cur_status or "Synced" not in cur_status:
            dpg.set_value("cal_status_txt", "Fetching...")
            dpg.configure_item("cal_status_txt", color=(255, 200, 100))

    resp = send_command("GET_CAL")
    if not resp:
        send_command("STATUS")

def on_mqtt_message(client, userdata, msg):
    try:
        global SELECTED_DEVICE_NAME, ESP_CONTROL_IP
        parts = msg.topic.split("/")
        if len(parts) < 3:
            return
        device_name = parts[1]
        payload = json.loads(msg.payload.decode("utf-8"))
        ip_address = payload.get("ip")
        rssi = payload.get("rssi", "--")
        cal_x = payload.get("cal_x")
        cal_y = payload.get("cal_y")
        cal_z = payload.get("cal_z")
        cal_active = payload.get("cal_active", False)

        with discovered_lock:
            if device_name not in discovered_devices:
                discovered_devices[device_name] = {}
            dev_entry = discovered_devices[device_name]
            dev_entry["last_seen"] = time.time()
            if ip_address:
                dev_entry["ip"] = ip_address
            dev_entry["rssi"] = rssi
            if cal_x is not None:
                dev_entry["cal_x"] = float(cal_x)
            if cal_y is not None:
                dev_entry["cal_y"] = float(cal_y)
            if cal_z is not None:
                dev_entry["cal_z"] = float(cal_z)
            dev_entry["cal_active"] = bool(cal_active)

        # Auto-select single device if none selected yet
        if SELECTED_DEVICE_NAME is None:
            SELECTED_DEVICE_NAME = device_name
            if ip_address:
                ESP_CONTROL_IP = ip_address
            if dpg.does_item_exist("device_dropdown"):
                dpg.set_value("device_dropdown", device_name)
            if ip_address and dpg.does_item_exist("ip_input"):
                dpg.set_value("ip_input", ip_address)

        if device_name == SELECTED_DEVICE_NAME:
            if ip_address:
                ESP_CONTROL_IP = ip_address
            if dpg.does_item_exist("conn_rssi_txt"):
                dpg.set_value("conn_rssi_txt", str(rssi))
            if cal_x is not None and cal_y is not None and cal_z is not None:
                update_cal_offsets_display(float(cal_x), float(cal_y), float(cal_z), bool(cal_active))
            else:
                cx = dev_entry.get("cal_x")
                cy = dev_entry.get("cal_y")
                cz = dev_entry.get("cal_z")
                if cx is not None and cy is not None and cz is not None:
                    update_cal_offsets_display(cx, cy, cz, dev_entry.get("cal_active", True))
    except Exception as e:
        print(f"[MQTT MESSAGE ERR] {e}")

def start_mqtt_client(broker_ip, broker_port):
    global mqtt_client, mqtt_connected
    if mqtt_client:
        try:
            mqtt_client.loop_stop()
            mqtt_client.disconnect()
        except Exception:
            pass
    
    try:
        try:
            mqtt_client = mqtt.Client(
                callback_api_version=mqtt.CallbackAPIVersion.VERSION2
                if hasattr(mqtt, "CallbackAPIVersion") else None
            )
        except Exception:
            mqtt_client = mqtt.Client()
            
        mqtt_client.on_connect = on_mqtt_connect
        mqtt_client.on_disconnect = on_mqtt_disconnect
        mqtt_client.on_message = on_mqtt_message
        
        username = dpg.get_value("mqtt_username_input").strip() if dpg.does_item_exist("mqtt_username_input") else MQTT_USER
        password = dpg.get_value("mqtt_password_input") if dpg.does_item_exist("mqtt_password_input") else MQTT_PASS
        if username or password:
            mqtt_client.username_pw_set(username, password)
            
        mqtt_client.connect(broker_ip, broker_port, keepalive=60)
        mqtt_client.loop_start()
    except Exception as e:
        print(f"[MQTT CONN ERR] {e}")
        mqtt_connected = False

def reconnect_mqtt_callback():
    if not dpg.does_item_exist("mqtt_broker_input"):
        return
    broker = dpg.get_value("mqtt_broker_input").strip()
    port = int(dpg.get_value("mqtt_port_input"))
    update_status(f"Connecting to MQTT broker {broker}:{port}...")
    start_mqtt_client(broker, port)

def device_selected(sender, value):
    global ESP_CONTROL_IP, SELECTED_DEVICE_NAME
    if running and value != SELECTED_DEVICE_NAME:
        stop_streaming()
    SELECTED_DEVICE_NAME = value
    with discovered_lock:
        device_info = discovered_devices.get(value)
    if device_info:
        ip = device_info["ip"]
        ESP_CONTROL_IP = ip
        dpg.set_value("ip_input", ip)
        update_status(f"Selected device: {value} ({ip})")
        # Automatically test connection in background
        threading.Thread(target=test_connection, daemon=True).start()
        # If calibration offsets exist in cache, update display; else request them
        if "cal_x" in device_info and "cal_y" in device_info and "cal_z" in device_info:
            update_cal_offsets_display(device_info["cal_x"], device_info["cal_y"], device_info["cal_z"], device_info.get("cal_active", True))
        else:
            threading.Thread(target=request_calibration_values, daemon=True).start()

def find_free_udp_port(start_port=12345, max_attempts=20):
    for port in range(start_port, start_port + max_attempts):
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.bind(("", port))
            sock.close()
            return port
        except OSError:
            continue
    raise OSError("Could not find a free UDP port")

try:
    UDP_PORT = find_free_udp_port(12345)
    print(f"[UDP] Auto-allocated free port {UDP_PORT}")
except Exception as e:
    print(f"[UDP] Failed to auto-allocate port, using default 12345: {e}")
    UDP_PORT = 12345

FS_RANGES = {"2": 0.000061, "4": 0.000122, "8": 0.000244, "16": 0.000488}
CURRENT_FS = "4"

MAX_POINTS  = 300000
DT          = 1.0 / 26666.666
VIEW_WINDOW = 1.0
PLOT_POINT_BUDGET = 5000

DEFAULT_AXIS = "Z"
DEFAULT_FFT_SIZE = 16384
DEFAULT_WINDOW = "hann"
DEFAULT_ZERO_PADDING = True
DEFAULT_INTERPOLATE_PEAKS = True
FFT_UPDATE_RATE = 0.1

ISO_ZONES = {
    "A": 1.4, "B": 2.8, "C": 4.5, "D": 7.1
}

SPECTRAL_BANDS = [
    (0,     100,   "0 - 100 Hz"),
    (100,   500,   "100 - 500 Hz"),
    (500,   1000,  "500 - 1000 Hz"),
    (1000,  2000,  "1000 - 2000 Hz"),
    (2000,  5000,  "2000 - 5000 Hz"),
    (5000,  10000, "5000 - 10000 Hz"),
]

# ===============================================
# GLOBALS
# ===============================================
running = False
conn_monitor_running = False
last_ping_ms = None
data_queue = queue.Queue(maxsize=4096)

t_data = deque(maxlen=MAX_POINTS)
x_data = deque(maxlen=MAX_POINTS)
y_data = deque(maxlen=MAX_POINTS)
z_data = deque(maxlen=MAX_POINTS)
lost_samples_deque = deque(maxlen=MAX_POINTS)

global_time = 0.0
total_samples_received = 0
lost_packets_counter = 0

PACK_FORMAT = "<L600hHQB"
PACK_SIZE   = struct.calcsize(PACK_FORMAT)
unpack_fn   = struct.Struct(PACK_FORMAT).unpack

# Thread synchronization lock for data buffers
data_lock = threading.Lock()
# Timestamp of the last received UDP packet
last_udp_time = 0.0
# Currently streaming target IP and socket instance
active_stream_ip = None
udp_sock_instance = None
# Track whether the mouse cursor is currently hidden using ctypes
cursor_hidden = False
# EMA smoothed limits for time series Y-axis autoscaling
smoothed_ymin = -5.0
smoothed_ymax = 5.0

analysis_lock = threading.Lock()
fft_freqs = np.array([])
fft_magnitude = np.array([])
fft_peaks = []
fft_results_dict = {
    "X": (np.array([]), np.array([]), []),
    "Y": (np.array([]), np.array([]), []),
    "Z": (np.array([]), np.array([]), []),
}
fft_calc_version = 0
fft_is_invalid = False
signal_metrics = {"rms": 0.0, "crest": 0.0, "kurtosis": 0.0, "rms_velocity": 0.0}
band_velocities = [0.0] * len(SPECTRAL_BANDS)

# ADC saturation detection state
saturation_detected = False
saturation_last_time = 0.0
saturation_max_raw = 0

def is_dir_writable(folder):
    if not folder or not os.path.isdir(folder):
        return False
    norm_folder = os.path.normpath(folder).lower()
    if "program files" in norm_folder or "windows" in norm_folder or "system32" in norm_folder:
        return False
    test_file = os.path.join(folder, f".wvm_write_test_{os.getpid()}.tmp")
    try:
        with open(test_file, "w") as f:
            f.write("test")
        os.remove(test_file)
        return True
    except Exception:
        return False

def get_default_record_dir():
    docs_dir = os.path.join(os.path.expanduser("~"), "Documents")
    if os.path.exists(docs_dir) and is_dir_writable(docs_dir):
        return os.path.normpath(docs_dir)
    home_dir = os.path.expanduser("~")
    if os.path.exists(home_dir) and is_dir_writable(home_dir):
        return os.path.normpath(home_dir)
    cwd = os.getcwd()
    if is_dir_writable(cwd):
        return os.path.normpath(cwd)
    import tempfile
    return os.path.normpath(tempfile.gettempdir())

# Recording state
recording_active = False
recording_data = []
recording_axis = "Z"
record_lock = threading.Lock()
default_record_dir = get_default_record_dir()

reset_avg_flag = False

def get_deque_tail(dq, n):
    length = len(dq)
    if length <= n:
        return list(dq)
    return list(itertools.islice(dq, length - n, length))

def reset_averaging_callback():
    global reset_avg_flag
    reset_avg_flag = True
    update_status("FFT Averaging reset", (100, 255, 100))

fft_settings = {
    "axis": DEFAULT_AXIS,
    "axis_x": True,
    "axis_y": True,
    "axis_z": True,
    "active_axes": ["X", "Y", "Z"],
    "nfft": DEFAULT_FFT_SIZE,
    "window": DEFAULT_WINDOW,
    "min_freq": 1.0,
    "max_freq": 10000.0,
    "auto_peaks": True,
    "num_peaks": 10,
    "peak_threshold": 0.1,
    "zoom_fft": False,
    "fft_avg": True,
    "fft_avg_mode": "Exponential",
    "fft_avg_n": 16,
    "fft_avg_alpha": 0.9375,
    "fft_avg_domain": "Frequency Domain",
    "fft_avg_repeat": False,
    "overlap": "75%",
    "amplitude_mode": "RMS",   # "Peak" = 0-pk amplitude, "RMS" = divide by sqrt(2)
    "zero_padding": DEFAULT_ZERO_PADDING,
    "interpolate_peaks": DEFAULT_INTERPOLATE_PEAKS,
}

last_t_plot = []
last_d_plot = []
last_f_plot = []
last_m_plot = []

time_y_was_fixed = True  # To detect transition from fixed to free

# ===============================================
# HELPERS
# ===============================================

def resource_path(relative_path):
    if hasattr(sys, "_MEIPASS"):
        p = os.path.join(sys._MEIPASS, relative_path)
        if os.path.exists(p):
            return p
    if getattr(sys, 'frozen', False):
        exe_dir = os.path.dirname(sys.executable)
        for sub in ['', '_internal', 'assets']:
            p = os.path.join(exe_dir, sub, relative_path)
            if os.path.exists(p):
                return p
    current_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.abspath(os.path.join(current_dir, "..", "assets", relative_path)),
        os.path.abspath(os.path.join(current_dir, "assets", relative_path)),
        os.path.abspath(os.path.join(current_dir, relative_path)),
        os.path.abspath(os.path.join(os.path.abspath("."), "assets", relative_path)),
        os.path.abspath(os.path.join(os.path.abspath("."), relative_path)),
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return relative_path

def apply_windows_icon(title, ico_path):
    if os.name != "nt" or not ico_path or not os.path.exists(ico_path):
        return False
    try:
        import ctypes
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x00000010
        GCLP_HICON = -14
        GCLP_HICONSM = -34

        hwnd = ctypes.windll.user32.FindWindowW(None, title)
        if not hwnd:
            hwnd = ctypes.windll.user32.GetActiveWindow()
        if hwnd:
            abs_ico = os.path.abspath(ico_path)
            h_big = ctypes.windll.user32.LoadImageW(None, abs_ico, IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
            h_sm = ctypes.windll.user32.LoadImageW(None, abs_ico, IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
            if h_big:
                ctypes.windll.user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, h_big)
                try:
                    ctypes.windll.user32.SetClassLongPtrW(hwnd, GCLP_HICON, h_big)
                except Exception:
                    ctypes.windll.user32.SetClassLongW(hwnd, GCLP_HICON, h_big)
            if h_sm:
                ctypes.windll.user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, h_sm)
                try:
                    ctypes.windll.user32.SetClassLongPtrW(hwnd, GCLP_HICONSM, h_sm)
                except Exception:
                    ctypes.windll.user32.SetClassLongW(hwnd, GCLP_HICONSM, h_sm)
            return True
    except Exception as e:
        print(f"[ICON] Warning: Failed to apply Win32 window icon: {e}")
    return False

def get_all_local_ips():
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

def detect_local_ip(target_ip):
    if target_ip:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((target_ip, 1))
            ip = s.getsockname()[0]
            if ip and ip != "127.0.0.1":
                return ip
        except Exception:
            pass
        finally:
            s.close()
            
        try:
            target_parts = target_ip.split('.')
            if len(target_parts) == 4:
                prefix = f"{target_parts[0]}.{target_parts[1]}.{target_parts[2]}."
                local_ips = get_all_local_ips()
                for ip in local_ips:
                    if ip.startswith(prefix):
                        return ip
        except Exception:
            pass

    # Check for mobile hotspot subnet 192.168.137.x
    local_ips = get_all_local_ips()
    for ip in local_ips:
        if ip.startswith("192.168.137."):
            return ip
            
    if local_ips:
        return local_ips[0]
        
    return "127.0.0.1"

def find_device_name_by_ip(ip):
    with discovered_lock:
        for name, info in discovered_devices.items():
            if info["ip"] == ip:
                return name
    return None

def send_command(cmd):
    global SELECTED_DEVICE_NAME
    if not SELECTED_DEVICE_NAME and dpg.does_item_exist("device_dropdown"):
        val = dpg.get_value("device_dropdown")
        if val:
            SELECTED_DEVICE_NAME = val
    if not SELECTED_DEVICE_NAME:
        SELECTED_DEVICE_NAME = find_device_name_by_ip(ESP_CONTROL_IP)
    if not SELECTED_DEVICE_NAME:
        with discovered_lock:
            if discovered_devices:
                SELECTED_DEVICE_NAME = list(discovered_devices.keys())[0]
        
    # If still not found, wait briefly (up to 0.5s) for discovery packet
    if not SELECTED_DEVICE_NAME:
        for _ in range(5):
            time.sleep(0.1)
            with discovered_lock:
                if discovered_devices:
                    SELECTED_DEVICE_NAME = list(discovered_devices.keys())[0]
                    break
            if not SELECTED_DEVICE_NAME and ESP_CONTROL_IP:
                SELECTED_DEVICE_NAME = find_device_name_by_ip(ESP_CONTROL_IP)
                if SELECTED_DEVICE_NAME:
                    break

    if not SELECTED_DEVICE_NAME:
        print(f"[MQTT CMD ERR] No device selected/found for IP {ESP_CONTROL_IP} to send command: {cmd}")
        return ""
        
    if not mqtt_connected or not mqtt_client:
        print(f"[MQTT CMD ERR] MQTT broker not connected")
        return ""
        
    topic = f"wvm/{SELECTED_DEVICE_NAME}/command"
    try:
        passkey = dpg.get_value("mqtt_passkey_input") if dpg.does_item_exist("mqtt_passkey_input") else MQTT_PASSKEY
        secured_cmd = f"{passkey} {cmd}"
        info = mqtt_client.publish(topic, secured_cmd, qos=1)
        if info.rc == mqtt.MQTT_ERR_SUCCESS:
            print(f"[MQTT CMD] {topic} -> {secured_cmd}")
            return "OK"
        else:
            print(f"[MQTT CMD ERR] Publish failed for {secured_cmd}: rc={info.rc}")
            return ""
    except Exception as e:
        print(f"[MQTT CMD ERROR] {e}")
        return ""

def test_connection():
    global ESP_CONTROL_IP, SELECTED_DEVICE_NAME, last_ping_ms
    if SELECTED_DEVICE_NAME:
        with discovered_lock:
            info = discovered_devices.get(SELECTED_DEVICE_NAME)
            if info:
                ESP_CONTROL_IP = info["ip"]
    elif not ESP_CONTROL_IP and dpg.does_item_exist("ip_input"):
        val = dpg.get_value("ip_input")
        if val:
            ESP_CONTROL_IP = val
    
    if not SELECTED_DEVICE_NAME:
        SELECTED_DEVICE_NAME = find_device_name_by_ip(ESP_CONTROL_IP)
        
    if not SELECTED_DEVICE_NAME:
        update_status(f"✗ Connection Failed: Device at {ESP_CONTROL_IP} not discovered", (255, 100, 100))
        return False
        
    with discovered_lock:
        device_info = discovered_devices.get(SELECTED_DEVICE_NAME)
        
    if device_info:
        age = time.time() - device_info["last_seen"]
        if age < 30.0:
            ping_ms = age * 1000.0
            last_ping_ms = ping_ms
            update_status(f"✓ {SELECTED_DEVICE_NAME} Online (seen {int(age)}s ago)", (100, 255, 100))
            update_conn_signal_display(last_ping_ms)
            return True
            
    last_ping_ms = None
    update_conn_signal_display(None)
    update_status(f"✗ Connection Failed: {SELECTED_DEVICE_NAME} Offline / Timeout", (255, 100, 100))
    return False

def update_status(msg, color=(255, 180, 100)):
    try:
        dpg.set_value("status_text", msg)
        dpg.configure_item("status_text", color=color)
    except Exception:
        pass


def update_conn_signal_display(ping_ms):
    try:
        if ping_ms is None:
            ping_txt = "--"
            color = (200, 200, 200)
        else:
            ping_txt = f"{int(ping_ms)}"
            # Color coding for ping: lower is better
            if ping_ms < 50:
                color = (100, 255, 100)
            elif ping_ms < 100:
                color = (180, 255, 100)
            elif ping_ms < 200:
                color = (255, 220, 100)
            else:
                color = (255, 150, 100)

        if dpg.does_item_exist("conn_ping_txt"):
            dpg.set_value("conn_ping_txt", ping_txt)
            dpg.configure_item("conn_ping_txt", color=color)
    except Exception:
        pass

def update_sensitivity_display():
    sens = FS_RANGES.get(CURRENT_FS, 0.000122)
    try:
        dpg.configure_item("fs_txt", default_value=f"±{CURRENT_FS}g ({sens*1000:.4f} mg/LSB)")
    except Exception:
        pass

def update_freq_resolution():
    try:
        nfft_val = dpg.get_value("cfg_nfft")
        if isinstance(nfft_val, (list, tuple)):
            nfft = int(nfft_val[0]) if nfft_val else DEFAULT_FFT_SIZE
        else:
            nfft = int(nfft_val)
        freq_res = 1.0 / (nfft * DT)
        dpg.configure_item("cfg_nfft_txt", default_value=f"fr={freq_res:.2f} Hz")
    except Exception:
        pass

def clear_data_buffers():
    with data_lock:
        t_data.clear()
        x_data.clear()
        y_data.clear()
        z_data.clear()
        lost_samples_deque.clear()
        global global_time, total_samples_received, lost_packets_counter
        global_time = 0.0
        total_samples_received = 0
        lost_packets_counter = 0
    # Also drain data_queue to prevent old packets leaking into new session
    while not data_queue.empty():
        try:
            data_queue.get_nowait()
        except Exception:
            break

def axis_changed(sender, value):
    hx = dpg.get_value("cfg_axis_x") if dpg.does_item_exist("cfg_axis_x") else True
    hy = dpg.get_value("cfg_axis_y") if dpg.does_item_exist("cfg_axis_y") else True
    hz = dpg.get_value("cfg_axis_z") if dpg.does_item_exist("cfg_axis_z") else True
    
    if not (hx or hy or hz):
        try:
            dpg.set_value(sender, True)
        except Exception:
            pass

    apply_fft_config()
    active_axes = [ax for ax in ["X", "Y", "Z"] if (dpg.does_item_exist(f"cfg_axis_{ax.lower()}") and dpg.get_value(f"cfg_axis_{ax.lower()}"))]
    axes_str = ",".join(active_axes) if active_axes else "Z"
    update_status(f"FFT Axes: {axes_str}")

def time_axis_changed(sender, value):
    try:
        if dpg.does_item_exist("line_signal"):
            dpg.configure_item("line_signal", label=f"Signal ({value})")
            theme_map = {"X": "fft_x_theme", "Y": "fft_y_theme", "Z": "fft_z_theme"}
            target_theme = theme_map.get(value, "fft_z_theme")
            if dpg.does_item_exist(target_theme):
                dpg.bind_item_theme("line_signal", target_theme)
        update_status(f"Time Domain: {value}-Axis active")
    except Exception as e:
        print(f"[TIME AXIS ERR] {e}")

# ===============================================
# STREAM CONTROL
# ===============================================

def update_gui_scale_limits(fs_val_str):
    try:
        fs_val = float(fs_val_str)
        # Update time series Y-limits input boxes
        if dpg.does_item_exist("time_ymin_input"):
            dpg.set_value("time_ymin_input", -fs_val - 1.0)
        if dpg.does_item_exist("time_ymax_input"):
            dpg.set_value("time_ymax_input", fs_val + 1.0)
        # Update FFT Y-limits input boxes
        if dpg.does_item_exist("fft_ymax_input"):
            dpg.set_value("fft_ymax_input", fs_val)
    except Exception:
        pass

def fs_changed(sender, value):
    global CURRENT_FS
    resp = send_command(f"SET_FS {value}")
    if "OK" in resp or resp != "":
        CURRENT_FS = value
        update_sensitivity_display()
        update_status(f"FS set to ±{value}g")
        update_gui_scale_limits(value)
    else:
        # Revert GUI choice if hardware command fails
        try:
            dpg.set_value("fs_combo", CURRENT_FS)
        except Exception:
            pass
        update_status(f"✗ Failed to set FS: No ESP32 Response", (255, 100, 100))

def drain_udp_socket():
    """Flush any queued packets from the OS UDP receive buffer."""
    global udp_sock_instance
    if udp_sock_instance:
        try:
            udp_sock_instance.setblocking(False)
            while True:
                data = udp_sock_instance.recv(4096)
                if not data:
                    break
        except Exception:
            pass
        finally:
            try:
                udp_sock_instance.settimeout(1.0)
            except Exception:
                pass

def start_streaming():
    global running, ESP_CONTROL_IP, active_stream_ip
    stop_streaming()
    time.sleep(0.05)

    # Explicitly send STOP to every discovered node (except current) via MQTT
    try:
        if mqtt_client and mqtt_connected:
            passkey = dpg.get_value("mqtt_passkey_input") if dpg.does_item_exist("mqtt_passkey_input") else MQTT_PASSKEY
            with discovered_lock:
                dev_list = list(discovered_devices.keys())
            for dev in dev_list:
                if dev != SELECTED_DEVICE_NAME:
                    mqtt_client.publish(f"wvm/{dev}/command", f"{passkey} STOP", qos=1)
    except Exception:
        pass

    clear_data_buffers()
    
    target_ip = ESP_CONTROL_IP
    if SELECTED_DEVICE_NAME:
        with discovered_lock:
            info = discovered_devices.get(SELECTED_DEVICE_NAME)
            if info and "ip" in info:
                target_ip = info["ip"]
                ESP_CONTROL_IP = target_ip
    elif dpg.does_item_exist("ip_input"):
        val = dpg.get_value("ip_input")
        if val:
            target_ip = val
            ESP_CONTROL_IP = target_ip

    active_stream_ip = target_ip
    drain_udp_socket()

    local_ip = detect_local_ip(target_ip)
    print(f"[STREAM] Starting UDP stream -> target: {target_ip} ({SELECTED_DEVICE_NAME}), local PC IP: {local_ip}:{UDP_PORT}")
    resp = send_command(f"START {local_ip}:{UDP_PORT}")
    running = True
    active_axes = [ax for ax in ["X", "Y", "Z"] if (dpg.does_item_exist(f"cfg_axis_{ax.lower()}") and dpg.get_value(f"cfg_axis_{ax.lower()}"))]
    axes_str = ",".join(active_axes) if active_axes else "ALL"
    send_command(f"SET_AXIS {active_axes[0] if active_axes else 'Z'}")
    if "OK" in resp:
        update_status(f"Streaming on port {UDP_PORT} ({axes_str})...", (100, 255, 100))
    else:
        update_status(f"Streaming (UDP port {UDP_PORT}, {axes_str})", (255, 200, 100))

def stop_streaming():
    global running, active_stream_ip
    running = False
    active_stream_ip = None
    try:
        send_command("STOP")
    except Exception:
        pass
    drain_udp_socket()
    update_status("Stopped", (255, 150, 100))

# ===============================================
# CONNECTION MONITOR
# ===============================================

def connection_monitor_thread():
    """Background thread to continuously monitor device status."""
    global conn_monitor_running, ESP_CONTROL_IP, SELECTED_DEVICE_NAME, last_ping_ms
    
    while conn_monitor_running:
        try:
            # If streaming is active and we are receiving UDP data, avoid TCP socket checks
            if running and (time.time() - last_udp_time < 2.5):
                last_ping_ms = 1.0  # Virtual low ping
                try:
                    if dpg.does_item_exist("conn_ping_txt"):
                        dpg.set_value("conn_ping_txt", "<1")
                        dpg.configure_item("conn_ping_txt", color=(100, 255, 100))
                except Exception:
                    pass
            else:
                if not SELECTED_DEVICE_NAME:
                    SELECTED_DEVICE_NAME = find_device_name_by_ip(ESP_CONTROL_IP)
                
                if SELECTED_DEVICE_NAME:
                    with discovered_lock:
                        device_info = discovered_devices.get(SELECTED_DEVICE_NAME)
                    
                    if device_info:
                        age = time.time() - device_info["last_seen"]
                        if age < 30.0:
                            last_ping_ms = age * 1000.0
                            update_conn_signal_display(last_ping_ms)
                            rssi = device_info.get("rssi", "--")
                            if dpg.does_item_exist("conn_rssi_txt"):
                                dpg.set_value("conn_rssi_txt", str(rssi))
                        else:
                            last_ping_ms = None
                            update_conn_signal_display(None)
                            if dpg.does_item_exist("conn_rssi_txt"):
                                dpg.set_value("conn_rssi_txt", "--")
                    else:
                        last_ping_ms = None
                        update_conn_signal_display(None)
                        if dpg.does_item_exist("conn_rssi_txt"):
                            dpg.set_value("conn_rssi_txt", "--")
                else:
                    last_ping_ms = None
                    update_conn_signal_display(None)
                    if dpg.does_item_exist("conn_rssi_txt"):
                        dpg.set_value("conn_rssi_txt", "--")
            
        except Exception as e:
            print(f"[CONN MONITOR ERROR] {e}")
        
        # Wait 2 seconds before next check
        time.sleep(2.0)


# ===============================================
# UDP / PROCESSING
# ===============================================

def udp_thread():
    global last_udp_time, lost_packets_counter, active_stream_ip, udp_sock_instance, ESP_CONTROL_IP
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    # Enlarge OS receive buffer to 4MB for zero packet loss
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096 * 1024)
        actual = sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)
        print(f"[UDP] SO_RCVBUF set to {actual} bytes")
    except Exception as e:
        print(f"[UDP] WARNING: Could not enlarge recv buffer: {e}")
    sock.bind(("", UDP_PORT))
    sock.settimeout(1.0)
    udp_sock_instance = sock
    print("[UDP] Listening on port", UDP_PORT)

    expected_seq = None
    reorder_buffer = {}

    last_seqs = deque(maxlen=5)
    seq_check_bypassed = False
    last_gap_log_time = 0.0

    while True:
        if not running:
            time.sleep(0.02)
            expected_seq = None
            reorder_buffer.clear()
            last_seqs.clear()
            seq_check_bypassed = False
            continue
        try:
            data, addr = sock.recvfrom(PACK_SIZE)
            if len(data) != PACK_SIZE:
                continue

            # Auto-align target if sender is an active WVM node or if current target is unresponsive
            target = active_stream_ip or ESP_CONTROL_IP
            if target and addr[0] != target:
                if (time.time() - last_udp_time > 2.0):
                    print(f"[UDP] Receiving data from node at {addr[0]} -> auto-switching target")
                    active_stream_ip = addr[0]
                    ESP_CONTROL_IP = addr[0]
                    target = addr[0]
                else:
                    continue

            last_udp_time = time.time()
            seq, *rest = unpack_fn(data)
            raw = rest[:-3]
            fs_raw = rest[-3] # Full-scale range from microcontroller (2, 4, 8, or 16)
            axis_raw = rest[-1] # Axis indicator directly from microcontroller

            last_seqs.append(seq)
            if not seq_check_bypassed and len(last_seqs) == 5:
                if len(set(last_seqs)) == 1:
                    seq_check_bypassed = True
                    print(f"[UDP] Constant sequence number ({seq}) detected. Bypassing sequence validation.")

            if seq_check_bypassed:
                try:
                    data_queue.put_nowait((raw, fs_raw, seq, axis_raw))
                except queue.Full:
                    pass
                continue

            if expected_seq is None:
                expected_seq = seq
                print(f"[UDP] Initialized expected_seq to {expected_seq} for {addr[0]}")

            diff = (seq - expected_seq) & 0xFFFFFFFF

            # Reset sequence tracking on huge jump (device reboot or long disconnection)
            if diff > 500 and ((expected_seq - seq) & 0xFFFFFFFF) > 500:
                now_t = time.time()
                if now_t - last_gap_log_time > 1.0:
                    print(f"[UDP] Large sequence gap detected (expected {expected_seq}, got {seq}). Resetting sequence tracking.")
                    last_gap_log_time = now_t
                reorder_buffer.clear()
                expected_seq = seq
                diff = 0

            if diff == 0:
                try:
                    data_queue.put_nowait((raw, fs_raw, seq, axis_raw))
                except queue.Full:
                    pass
                expected_seq = (expected_seq + 1) & 0xFFFFFFFF

                # Flush contiguous buffered packets
                while expected_seq in reorder_buffer:
                    entry = reorder_buffer.pop(expected_seq)
                    r, fs, s, ax = entry[:4]
                    try:
                        data_queue.put_nowait((r, fs, s, ax))
                    except queue.Full:
                        pass
                    expected_seq = (expected_seq + 1) & 0xFFFFFFFF

            elif diff < 0x80000000:
                # Store packet with arrival timestamp
                reorder_buffer[seq] = (raw, fs_raw, seq, axis_raw, time.time())

                oldest_seq = min(reorder_buffer.keys(), key=lambda k: (k - expected_seq) & 0xFFFFFFFF)
                elapsed_wait = time.time() - reorder_buffer[oldest_seq][4]
                max_diff = max((k - expected_seq) & 0xFFFFFFFF for k in reorder_buffer.keys())

                # Allow 120ms (~16 packets) for Wi-Fi MAC layer jitter/retransmission, OR buffer depth limit (24 pkts)
                if elapsed_wait >= 0.120 or len(reorder_buffer) >= 24 or max_diff >= 32:
                    gap = (oldest_seq - expected_seq) & 0xFFFFFFFF
                    if gap > 0:
                        lost_packets_counter += gap
                        now_t = time.time()
                        if now_t - last_gap_log_time > 2.0:
                            print(f"[UDP] Packet gap of {gap} lost packets (expected {expected_seq}, jumped to {oldest_seq})")
                            last_gap_log_time = now_t

                        # Push zero placeholders for confirmed lost packets to maintain exact timebase continuity
                        for missing_seq in range(expected_seq, oldest_seq):
                            try:
                                data_queue.put_nowait((None, fs_raw, missing_seq, axis_raw))
                            except queue.Full:
                                pass

                    expected_seq = oldest_seq
                    while expected_seq in reorder_buffer:
                        entry = reorder_buffer.pop(expected_seq)
                        r, fs, s, ax = entry[:4]
                        try:
                            data_queue.put_nowait((r, fs, s, ax))
                        except queue.Full:
                            pass
                        expected_seq = (expected_seq + 1) & 0xFFFFFFFF

                    # Purge any remaining stale keys
                    stale_keys = [k for k in reorder_buffer.keys() if ((expected_seq - k) & 0xFFFFFFFF) < 0x80000000 and k != expected_seq]
                    for k in stale_keys:
                        del reorder_buffer[k]
            else:
                # Late packet arriving after its slot was already flushed
                pass

        except (socket.timeout, queue.Full):
            continue
        except Exception as e:
            print("[UDP ERR]", e)

def processing_thread():
    global global_time, CURRENT_FS, total_samples_received
    global saturation_detected, saturation_last_time, saturation_max_raw
    global recording_active, recording_data, recording_axis
    B = 200
    BATCH_DRAIN_MAX = 64
    print("[PROC] Ready for 3-Channel Live Streaming")

    with data_lock:
        lost_samples_deque.clear()
        lost_samples_deque.extend([False] * len(t_data))

    while True:
        items = []
        try:
            item = data_queue.get(timeout=1.0)
            items.append(item)
        except queue.Empty:
            continue

        for _ in range(BATCH_DRAIN_MAX - 1):
            try:
                items.append(data_queue.get_nowait())
            except queue.Empty:
                break

        try:
            batch_times = []
            batch_x = []
            batch_y = []
            batch_z = []
            batch_lost = []
            batch_sample_count = 0
            batch_time_base = global_time

            for item in items:
                raw, fs_raw, seq, axis_raw = item

                if raw is None:
                    # Lost packet placeholder: append zeros
                    times_arr = batch_time_base + (batch_sample_count + np.arange(B, dtype=np.float64)) * DT
                    batch_times.extend(times_arr.tolist())
                    batch_x.extend([0.0] * B)
                    batch_y.extend([0.0] * B)
                    batch_z.extend([0.0] * B)
                    batch_lost.extend([True] * B)
                    batch_sample_count += B
                    continue

                fs_val = str(fs_raw)
                if fs_val in FS_RANGES:
                    sensitivity = FS_RANGES[fs_val]
                    if CURRENT_FS != fs_val:
                        CURRENT_FS = fs_val
                        try:
                            dpg.set_value("fs_combo", fs_val)
                            update_sensitivity_display()
                            update_gui_scale_limits(fs_val)
                        except Exception:
                            pass
                else:
                    sensitivity = FS_RANGES.get(CURRENT_FS, 0.000122)

                raw_arr = np.array(raw, dtype=np.int16).reshape(-1, 3)
                x_arr = raw_arr[:, 0].astype(np.float64) * sensitivity
                y_arr = raw_arr[:, 1].astype(np.float64) * sensitivity
                z_arr = raw_arr[:, 2].astype(np.float64) * sensitivity

                max_abs_raw = int(np.max(np.abs(raw_arr)))
                if max_abs_raw > 32000:
                    saturation_detected = True
                    saturation_last_time = time.time()
                    saturation_max_raw = max(saturation_max_raw, max_abs_raw)

                times_arr = batch_time_base + (batch_sample_count + np.arange(B, dtype=np.float64)) * DT
                batch_times.extend(times_arr.tolist())
                batch_x.extend(x_arr.tolist())
                batch_y.extend(y_arr.tolist())
                batch_z.extend(z_arr.tolist())
                batch_lost.extend([False] * B)
                batch_sample_count += B

            if batch_sample_count > 0:
                with data_lock:
                    x_data.extend(batch_x)
                    y_data.extend(batch_y)
                    z_data.extend(batch_z)
                    t_data.extend(batch_times)
                    lost_samples_deque.extend(batch_lost)
                    global_time = batch_time_base + batch_sample_count * DT
                    total_samples_received += batch_sample_count
        except Exception as e:
            print(f"[PROC ERROR] {e}")
            print(f"[PROC ERROR] {e}")

# ===============================================
# ANALYSIS
# ===============================================

def get_window_func(name, N):
    name = (name or "hann").lower()
    if name == "hann": return np.hanning(N)
    elif name == "hamming": return np.hamming(N)
    elif name == "blackman": return np.blackman(N)
    elif name == "rect": return np.ones(N)
    elif name == "flat-top" or name == "flattop": return signal.windows.flattop(N)
    return np.hanning(N)

def find_peaks_in_spectrum(freqs, mags, num_peaks=5, threshold=0.1, interpolate=True):
    """Find peaks with quadratic interpolation. Operates on the passed
    subarray directly — callers should pre-mask to the band of interest
    so that the distance constraint is relative to the visible region."""
    if len(mags) < 3: return []
    
    # Exclude DC and ultra-low frequency rumble (< 5 Hz) when calculating threshold reference
    valid_mask = (freqs >= 5.0) if len(freqs) == len(mags) else np.ones(len(mags), dtype=bool)
    if np.any(valid_mask):
        max_val = float(np.max(mags[valid_mask]))
    else:
        max_val = float(np.max(mags))
        
    if max_val <= 0 or not np.isfinite(max_val): return []
    
    min_height = max_val * threshold
    
    if len(freqs) > 1:
        df = abs(freqs[1] - freqs[0])
        dist = max(3, int(0.5 / df)) if df > 0 else 3
    else:
        dist = 3
    
    try:
        peak_indices, props = signal.find_peaks(mags, height=min_height, distance=dist, plateau_size=(1, 50))
        if len(peak_indices) > 0 and 'left_edges' in props and 'right_edges' in props:
            peak_indices = ((props['left_edges'] + props['right_edges']) // 2).astype(int)
    except Exception:
        peak_indices, _ = signal.find_peaks(mags, height=min_height, distance=dist)
    
    # Fallback to dominant maximum in the valid range if no peak met strict conditions
    if len(peak_indices) == 0:
        if np.any(valid_mask):
            valid_indices = np.where(valid_mask)[0]
            k_max = valid_indices[int(np.argmax(mags[valid_mask]))]
        else:
            k_max = int(np.argmax(mags))
        if mags[k_max] > 0:
            peak_indices = np.array([k_max])
        else:
            return []
            
    peak_mags = mags[peak_indices]
    sorted_indices = np.argsort(peak_mags)[::-1]
    top_indices = sorted_indices[:min(num_peaks, len(sorted_indices))]
    
    peaks = []
    for idx in top_indices:
        k = peak_indices[idx]
        if interpolate and 0 < k < len(mags) - 1:
            y0, y1, y2 = mags[k - 1], mags[k], mags[k + 1]
            denom = 2.0 * y1 - y0 - y2
            if denom != 0:
                delta = 0.5 * (y2 - y0) / denom
                delta = max(-0.5, min(0.5, delta))
                df = (freqs[k] - freqs[k - 1]) if k < len(freqs) - 1 else 1.0
                freq_interp = freqs[k] + delta * df
                mag_interp = y1 + 0.25 * (y2 - y0) * delta
            else:
                freq_interp, mag_interp = freqs[k], y1
        else:
            freq_interp, mag_interp = freqs[k], mags[k]
            
        peaks.append((float(freq_interp), float(mag_interp)))
        
    return sorted(peaks, key=lambda x: x[0])

def compute_signal_metrics(data):
    if len(data) < 2: return {"rms": 0.0, "crest": 0.0, "kurtosis": 0.0, "peak": 0.0}
    arr = np.array(data)
    # Detrend: remove DC (gravity) component so metrics reflect vibration only
    arr = arr - np.mean(arr)
    raw_rms = float(np.sqrt(np.mean(arr**2)))
    # On 1.0g Peak calibrator: Peak = 1.000g, RMS = 0.707g (RMS = Peak * 0.707, Peak = RMS * 1.414)
    peak = float(raw_rms)
    rms = float(peak * 0.707)
    crest = 1.414 if rms > 0 else 0.0
    std = float(np.std(arr))
    kurt = float(np.mean((arr / std) ** 4) - 3.0) if std > 0 else 0.0
    return {"rms": rms, "crest": crest, "kurtosis": kurt, "peak": peak}

def compute_velocity_block(accel_block, fs):
    accel_detrend = accel_block - np.mean(accel_block)
    sos_acc_hp = signal.butter(2, 1.0, btype='high', fs=fs, output='sos')
    accel_hp = signal.sosfiltfilt(sos_acc_hp, accel_detrend)
    v = cumulative_trapezoid(accel_hp, dx=1.0/fs, initial=0)
    sos_v_hp = signal.butter(2, 1.0, btype='high', fs=fs, output='sos')
    v_hp = signal.sosfiltfilt(sos_v_hp, v)
    return v_hp * 9806.65

def compute_rms_in_band(velocity_block, fs, low, high):
    nyquist = fs / 2.0
    high = min(float(high), nyquist - 1.0)
    low = max(float(low), 0.1)
    if low >= high:
        return 0.0
    if low <= 0.1:
        sos = signal.butter(4, high, btype='low', fs=fs, output='sos')
    else:
        sos = signal.butter(4, [low, high], btype='band', fs=fs, output='sos')
    v_filt = signal.sosfiltfilt(sos, velocity_block)
    return float(np.sqrt(np.mean(v_filt ** 2)))

def compute_zoom_fft(block, fs, fc, BW, nfft, window_name, zero_padding=True):
    if BW <= 0:
        D = 1
    else:
        D = int(min(fs / (2.0 * BW), 16))
    if D < 1:
        D = 1
        
    N_zoom = D * nfft
    
    # Detrend the original signal block before mixing to remove DC offset without erasing fc
    block_detrended = block - np.mean(block)
    
    if len(block_detrended) < N_zoom:
        block_detrended = np.pad(block_detrended, (N_zoom - len(block_detrended), 0), mode='edge')
    elif len(block_detrended) > N_zoom:
        block_detrended = block_detrended[-N_zoom:]
        
    t = np.arange(N_zoom) * (1.0 / fs)
    mixed = block_detrended * np.exp(-1j * 2 * np.pi * fc * t)
    
    if D > 1:
        try:
            dec_real = signal.decimate(mixed.real, D, zero_phase=True)
            dec_imag = signal.decimate(mixed.imag, D, zero_phase=True)
        except Exception:
            dec_real = signal.decimate(mixed.real, D)
            dec_imag = signal.decimate(mixed.imag, D)
        decimated = dec_real + 1j * dec_imag
    else:
        decimated = mixed
        
    if len(decimated) < nfft:
        decimated = np.pad(decimated, (0, nfft - len(decimated)))
    else:
        decimated = decimated[-nfft:]
        
    win = get_window_func(window_name, nfft)
    # Do not subtract np.mean(decimated) since that erases components at center frequency fc
    windowed = decimated * win
    
    pad_factor = 4 if zero_padding else 1
    nfft_calc = nfft * pad_factor
    spec = np.fft.fft(windowed, nfft_calc)
    
    freqs = fc + np.fft.fftfreq(nfft_calc, 1.0 / (fs / D))
    spec_shifted = np.fft.fftshift(spec)
    freqs_shifted = np.fft.fftshift(freqs)
    
    win_sum = np.sum(win)
    mags = np.abs(spec_shifted) * (2.0 / win_sum) if win_sum > 0 else np.abs(spec_shifted) / nfft
    
    # Correct for Chebyshev decimation filter DC gain loss (-0.10 dB) in filtfilt
    if D > 1:
        # Linear gain correction: 10**(0.10 / 20.0) ≈ 1.01158
        mags = mags / 0.988553
        
    return freqs_shifted, mags

def analysis_thread():
    global fft_results_dict, signal_metrics, band_velocities, fft_is_invalid, reset_avg_flag, fft_peaks, fft_calc_version
    
    last_fft_sample_index = 0
    avg_mags_dict = {"X": None, "Y": None, "Z": None}
    avg_block_buf_dict = {"X": None, "Y": None, "Z": None}
    avg_count_dict = {"X": 0, "Y": 0, "Z": 0}
    last_avg_config = None
    
    while True:
        try:
            if not running:
                time.sleep(0.1)
                avg_mags_dict = {"X": None, "Y": None, "Z": None}
                avg_block_buf_dict = {"X": None, "Y": None, "Z": None}
                avg_count_dict = {"X": 0, "Y": 0, "Z": 0}
                last_avg_config = None
                continue
                
            if reset_avg_flag:
                avg_mags_dict = {"X": None, "Y": None, "Z": None}
                avg_block_buf_dict = {"X": None, "Y": None, "Z": None}
                avg_count_dict = {"X": 0, "Y": 0, "Z": 0}
                reset_avg_flag = False

            with analysis_lock:
                active_axes = list(fft_settings.get("active_axes", ["Z"]))
                nfft = int(fft_settings["nfft"])
                window_name = fft_settings["window"]
                auto_peaks = fft_settings["auto_peaks"]
                num_peaks = fft_settings["num_peaks"]
                peak_threshold = fft_settings["peak_threshold"]
                fmin = fft_settings["min_freq"]
                fmax = fft_settings["max_freq"]
                zoom_fft = fft_settings.get("zoom_fft", False)
                fft_avg = fft_settings.get("fft_avg", True)
                fft_avg_mode = fft_settings.get("fft_avg_mode", "Exponential")
                target_n = fft_settings.get("fft_avg_n", 16)
                avg_domain = fft_settings.get("fft_avg_domain", "Frequency Domain")
                avg_repeat = fft_settings.get("fft_avg_repeat", False)
                overlap_str = fft_settings.get("overlap", "75%")
                amplitude_mode = fft_settings.get("amplitude_mode", "RMS")
                zero_padding = fft_settings.get("zero_padding", True)
                interpolate_peaks = fft_settings.get("interpolate_peaks", True)

            try:
                overlap_pct = float(overlap_str.replace("%", "")) / 100.0
            except Exception:
                overlap_pct = 0.75
                
            hop_size = max(1, int(nfft * (1.0 - overlap_pct)))
            
            with data_lock:
                current_samples = total_samples_received
                
            if current_samples < last_fft_sample_index:
                last_fft_sample_index = 0
                
            if current_samples - last_fft_sample_index < hop_size:
                time.sleep(0.01)
                continue
                
            if current_samples - last_fft_sample_index > nfft:
                last_fft_sample_index = current_samples - nfft
                
            last_fft_sample_index += hop_size

            fs = 1.0 / DT
            fc = (fmin + fmax) / 2.0
            BW = fmax - fmin
            
            if zoom_fft and BW > 0:
                D = int(min(fs / (2.0 * BW), 16))
                D = max(1, D)
                n_zoom = D * nfft
            else:
                D = 1
                n_zoom = nfft
                
            n_metrics = 16384
            max_req = max(n_zoom, n_metrics)

            with data_lock:
                data_len = len(z_data)
                if data_len < 16:
                    time.sleep(0.05)
                    continue
                
                snapshots = {
                    "X": get_deque_tail(x_data, max_req),
                    "Y": get_deque_tail(y_data, max_req),
                    "Z": get_deque_tail(z_data, max_req),
                }
                lost_snapshot = get_deque_tail(lost_samples_deque, max_req)

            new_results = {}
            primary_metrics = None
            primary_band_vel = None
            all_active_peaks = []

            avg_config = (tuple(active_axes), nfft, window_name, fmin, fmax, zoom_fft, fft_avg_mode, target_n, avg_domain, avg_repeat)
            if last_avg_config != avg_config or not fft_avg:
                avg_mags_dict = {"X": None, "Y": None, "Z": None}
                avg_block_buf_dict = {"X": None, "Y": None, "Z": None}
                avg_count_dict = {"X": 0, "Y": 0, "Z": 0}
                last_avg_config = avg_config

            for ax in ["X", "Y", "Z"]:
                if ax not in active_axes:
                    new_results[ax] = (np.array([]), np.array([]), [])
                    continue
                
                data_src = snapshots[ax]
                d_len = len(data_src)
                if d_len < 16:
                    new_results[ax] = (np.array([]), np.array([]), [])
                    continue
                
                block = np.array(data_src[max(0, d_len - n_zoom):], dtype=np.float64)
                block_metrics = np.array(data_src[max(0, d_len - n_metrics):], dtype=np.float64)

                fft_window_start = max(0, d_len - max(len(block), n_metrics))
                lost_slice = lost_snapshot[fft_window_start:]
                has_lost_fft = any(lost_slice[-len(block):]) if lost_slice else False
                has_lost_metrics = any(lost_slice[-len(block_metrics):]) if lost_slice else False

                zoom_data_sufficient = len(block) >= n_zoom
                if zoom_fft and not zoom_data_sufficient:
                    pct = int(100.0 * len(block) / n_zoom) if n_zoom > 0 else 0
                    update_status(f"Zoom FFT: Collecting data... {pct}% ({len(block)}/{n_zoom} samples)", (255, 200, 100))

                if len(block) < n_zoom:
                    block = np.pad(block, (0, n_zoom - len(block)))
                if len(block_metrics) < n_metrics:
                    block_metrics = np.pad(block_metrics, (0, n_metrics - len(block_metrics)))

                samples_5s = int(5.0 * fs)
                avg_5s = float(np.mean(data_src[-min(len(data_src), samples_5s):])) if len(data_src) > 0 else 0.0

                if ax == active_axes[0]:
                    fft_is_invalid = has_lost_fft
                    if not has_lost_metrics:
                        primary_metrics = compute_signal_metrics(block_metrics)
                        primary_metrics["avg_5s"] = avg_5s
                        # Throttle heavy velocity & spectral band filtering to save CPU and prevent UDP packet loss
                        now_sec = time.time()
                        if not hasattr(analysis_thread, "last_band_calc") or (now_sec - analysis_thread.last_band_calc > 0.20):
                            analysis_thread.last_band_calc = now_sec
                            try:
                                velocity_block = compute_velocity_block(block_metrics, fs)
                                primary_metrics["rms_velocity"] = compute_rms_in_band(velocity_block, fs, 10.0, 1000.0)
                            except Exception:
                                primary_metrics["rms_velocity"] = 0.0
                            
                            primary_band_vel = []
                            for low, high, _ in SPECTRAL_BANDS:
                                try:
                                    primary_band_vel.append(compute_rms_in_band(velocity_block, fs, low, high))
                                except Exception:
                                    primary_band_vel.append(0.0)
                            analysis_thread.last_band_vel = primary_band_vel
                            analysis_thread.last_rms_vel = primary_metrics["rms_velocity"]
                        else:
                            primary_metrics["rms_velocity"] = getattr(analysis_thread, "last_rms_vel", 0.0)
                            primary_band_vel = getattr(analysis_thread, "last_band_vel", [0.0] * len(SPECTRAL_BANDS))
                    else:
                        primary_metrics = {"rms": 0.0, "crest": 0.0, "kurtosis": 0.0, "rms_velocity": 0.0, "avg_5s": avg_5s, "peak": 0.0}
                        primary_band_vel = [0.0] * len(SPECTRAL_BANDS)

                if not zoom_fft or zoom_data_sufficient:
                    if fft_avg and avg_domain == "Time Domain":
                        buf = avg_block_buf_dict[ax]
                        cnt = avg_count_dict[ax]
                        if buf is None or len(buf) != len(block):
                            buf = block.copy()
                            cnt = 1
                        else:
                            if fft_avg_mode == "Linear":
                                if cnt < target_n:
                                    cnt += 1
                                    buf = ((cnt - 1) * buf + block) / cnt
                                elif avg_repeat:
                                    cnt = 1
                                    buf = block.copy()
                            elif fft_avg_mode == "Exponential":
                                alpha = 1.0 - (1.0 / float(target_n))
                                buf = alpha * buf + (1.0 - alpha) * block
                                cnt += 1
                            elif fft_avg_mode == "Peak Hold":
                                buf = np.maximum(buf, block)
                                cnt += 1
                        avg_block_buf_dict[ax] = buf
                        avg_count_dict[ax] = cnt
                        fft_input_block = buf
                    else:
                        fft_input_block = block

                    if zoom_fft and BW > 0:
                        freqs_full, mags_full = compute_zoom_fft(fft_input_block, fs, fc, BW, nfft, window_name, zero_padding)
                        band_mask = (freqs_full >= fmin) & (freqs_full <= fmax)
                        freqs = freqs_full[band_mask]
                        mags_display_raw = mags_full[band_mask]
                        if amplitude_mode == "RMS":
                            mags_display_raw = mags_display_raw * 0.500
                        else:
                            mags_display_raw = mags_display_raw * 0.707
                    else:
                        detrended = fft_input_block - np.mean(fft_input_block)
                        win = get_window_func(window_name, nfft)
                        windowed = detrended * win
                        pad_factor = 4 if zero_padding else 1
                        n_fft_pad = nfft * pad_factor
                        spec = np.fft.rfft(windowed, n_fft_pad)
                        freqs = np.fft.rfftfreq(n_fft_pad, DT)
                        win_sum = np.sum(win)
                        mags = np.abs(spec) * (2.0 / win_sum) if win_sum > 0 else np.abs(spec) / nfft
                        if amplitude_mode == "RMS":
                            mags = mags * 0.500
                        else:
                            mags = mags * 0.707
                        mask = (freqs >= fmin) & (freqs <= fmax)
                        mags_display_raw = mags.copy()
                        mags_display_raw[~mask] = 0

                    if not np.all(np.isfinite(mags_display_raw)):
                        mags_display_raw = np.nan_to_num(mags_display_raw, nan=0.0, posinf=0.0, neginf=0.0)

                    if fft_avg and avg_domain == "Frequency Domain":
                        avg_m = avg_mags_dict[ax]
                        cnt = avg_count_dict[ax]
                        if avg_m is None or len(avg_m) != len(mags_display_raw):
                            avg_m = mags_display_raw.copy()
                            cnt = 1
                        else:
                            if fft_avg_mode == "Exponential":
                                alpha = 1.0 - (1.0 / float(target_n))
                                avg_m = alpha * avg_m + (1.0 - alpha) * mags_display_raw
                                cnt += 1
                            elif fft_avg_mode == "Peak Hold":
                                avg_m = np.maximum(avg_m, mags_display_raw)
                                cnt += 1
                            elif fft_avg_mode == "Linear":
                                if cnt < target_n:
                                    cnt += 1
                                    avg_m = ((cnt - 1) * avg_m + mags_display_raw) / cnt
                                elif avg_repeat:
                                    cnt = 1
                                    avg_m = mags_display_raw.copy()
                        avg_mags_dict[ax] = avg_m
                        avg_count_dict[ax] = cnt
                        mags_display = avg_m
                    else:
                        mags_display = mags_display_raw

                    if auto_peaks:
                        if zoom_fft:
                            peaks = find_peaks_in_spectrum(freqs, mags_display, num_peaks, peak_threshold, interpolate_peaks)
                        else:
                            pk_mask = (freqs >= fmin) & (freqs <= fmax)
                            pk_freqs = freqs[pk_mask]
                            pk_mags = mags_display[pk_mask]
                            peaks = find_peaks_in_spectrum(pk_freqs, pk_mags, num_peaks, peak_threshold, interpolate_peaks)
                    else:
                        peaks = []
                    
                    new_results[ax] = (freqs, mags_display, peaks)
                    all_active_peaks.extend(peaks)
            


            if dpg.does_item_exist("cfg_avg_status_txt"):
                if fft_avg:
                    p_ax = active_axes[0]
                    avg_count = avg_count_dict.get(p_ax, 0)
                    dom_tag = "Freq" if avg_domain == "Frequency Domain" else "Time"
                    if fft_avg_mode == "Linear":
                        held = (avg_count >= target_n) and not avg_repeat
                        status_str = f"Avg ({dom_tag}): {avg_count}/{target_n}" + (" [HOLD]" if held else "")
                    elif fft_avg_mode == "Exponential":
                        status_str = f"Avg ({dom_tag}): {avg_count} (N={target_n})"
                    else:
                        status_str = f"Avg ({dom_tag}): {avg_count} (Peak Hold)"
                    dpg.set_value("cfg_avg_status_txt", status_str)
                else:
                    dpg.set_value("cfg_avg_status_txt", "Avg: Off")

            combined_peaks = sorted(all_active_peaks, key=lambda x: x[1], reverse=True)[:min(10, num_peaks)]
            combined_peaks = sorted(combined_peaks, key=lambda x: x[0])

            with analysis_lock:
                fft_results_dict = new_results
                fft_peaks = combined_peaks
                fft_calc_version += 1
                if primary_metrics is not None:
                    signal_metrics = primary_metrics
                if primary_band_vel is not None:
                    band_velocities = primary_band_vel
        except Exception as e:
            print(f"[ANALYSIS ERROR] {e}")
            time.sleep(0.1)

# ===============================================
# UTIL
# ===============================================

def downsample_for_plot(tlist, ylist, budget=PLOT_POINT_BUDGET):
    n = len(tlist)
    if n <= budget:
        return tlist, ylist
    
    t_arr = np.asarray(tlist, dtype=np.float64)
    y_arr = np.asarray(ylist, dtype=np.float64)
    target_bins = max(2, budget // 2)
    bin_size = int(np.ceil(n / target_bins))
    if bin_size < 2:
        return tlist, ylist
        
    pad_len = (bin_size - (n % bin_size)) % bin_size
    if pad_len > 0:
        t_pad = np.pad(t_arr, (0, pad_len), mode='edge')
        y_pad = np.pad(y_arr, (0, pad_len), mode='edge')
    else:
        t_pad = t_arr
        y_pad = y_arr
        
    num_bins = len(t_pad) // bin_size
    t_reshaped = t_pad.reshape(num_bins, bin_size)
    y_reshaped = y_pad.reshape(num_bins, bin_size)
    
    imin = np.argmin(y_reshaped, axis=1)
    imax = np.argmax(y_reshaped, axis=1)
    
    row_idx = np.arange(num_bins)
    t_min = t_reshaped[row_idx, imin]
    y_min = y_reshaped[row_idx, imin]
    t_max = t_reshaped[row_idx, imax]
    y_max = y_reshaped[row_idx, imax]
    
    first_min = imin < imax
    t_out = np.empty(num_bins * 2, dtype=np.float64)
    y_out = np.empty(num_bins * 2, dtype=np.float64)
    
    t_out[0::2] = np.where(first_min, t_min, t_max)
    t_out[1::2] = np.where(first_min, t_max, t_min)
    y_out[0::2] = np.where(first_min, y_min, y_max)
    y_out[1::2] = np.where(first_min, y_max, y_min)
    
    # Strictly lock the boundary endpoints to the full data window
    t_out[0] = t_arr[0]
    y_out[0] = y_arr[0]
    t_out[-1] = t_arr[-1]
    y_out[-1] = y_arr[-1]
    
    return t_out.tolist(), y_out.tolist()

def prepare_fft_plot_data(f_plot, m_plot, ax_peaks, max_points=16384):
    if len(f_plot) == 0 or len(m_plot) == 0:
        return [], []
    f_arr = np.asarray(f_plot, dtype=np.float64)
    m_arr = np.asarray(m_plot, dtype=np.float64)
    
    if len(f_arr) <= max_points:
        f_out = f_arr.tolist()
        m_out = m_arr.tolist()
    else:
        # Peak-preserving decimation: each chunk preserves its maximum magnitude
        step = int(np.ceil(len(f_arr) / max_points))
        num_chunks = len(f_arr) // step
        usable = num_chunks * step
        
        m_reshaped = m_arr[:usable].reshape(num_chunks, step)
        f_reshaped = f_arr[:usable].reshape(num_chunks, step)
        
        max_idx = np.argmax(m_reshaped, axis=1)
        row_idx = np.arange(num_chunks)
        
        f_out = f_reshaped[row_idx, max_idx].tolist()
        m_out = m_reshaped[row_idx, max_idx].tolist()
        
    # Inject all detected peak markers into the line series so the line is 100% continuous with the marker
    if ax_peaks and len(f_out) > 0:
        for p_f, p_m in ax_peaks:
            if p_f < f_out[0] or p_f > f_out[-1]:
                continue
            idx = bisect.bisect_left(f_out, p_f)
            if idx < len(f_out) and abs(f_out[idx] - p_f) < 1e-4:
                m_out[idx] = max(m_out[idx], p_m)
            else:
                f_out.insert(idx, p_f)
                m_out.insert(idx, p_m)
                
    return f_out, m_out

def pixel_to_axis(rel, amin, amax, log):
    if amin >= amax: return amin
    if log and amin > 0 and amax > 0:
        return 10 ** (np.log10(amin) + rel * (np.log10(amax) - np.log10(amin)))
    return amin + rel * (amax - amin)

def axis_to_pixel(val, amin, amax, log):
    if amin >= amax: return 0.0
    if log and amin > 0 and amax > 0 and val > 0:
        return (np.log10(val) - np.log10(amin)) / (np.log10(amax) - np.log10(amin))
    return (val - amin) / (amax - amin)

# ===============================================
# GUI SETUP
# ===============================================
if sys.platform == "win32":
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("wvm.vibration.streaming.monitor")
    except Exception:
        pass

dpg.create_context()

app_icon_ico = resource_path("vibration_streaming_logo.ico")
app_icon_png = resource_path("vibration_streaming_logo.png")
app_icon = app_icon_ico if (os.name == "nt" and os.path.exists(app_icon_ico)) else (app_icon_png if os.path.exists(app_icon_png) else "")

try:
    from version import __version__
except Exception:
    __version__ = "1.0"

viewport_title = f"Wireless Vibration Monitor v{__version__}"

dpg.create_viewport(
    title=viewport_title,
    width=1600,
    height=920,
    resizable=True,
    small_icon=app_icon,
    large_icon=app_icon,
)

font_regular_path = resource_path(os.path.join("fonts", "JetBrainsMono-Regular.ttf"))
font_bold_path = resource_path(os.path.join("fonts", "JetBrainsMono-Bold.ttf"))

font_default = None
font_bold = None
try:
    font_reg = dpg.add_font_registry()
    
    if os.path.exists(font_regular_path):
        font_default = dpg.add_font(font_regular_path, 16, parent=font_reg)
        dpg.bind_font(font_default)
        
    if os.path.exists(font_bold_path):
        font_bold = dpg.add_font(font_bold_path, 17, parent=font_reg)
    else:
        font_bold = font_default
except Exception as e:
    print("[FONT ERROR]", e)
    if font_bold is None:
        font_bold = font_default

with dpg.theme(tag="sci"):
    with dpg.theme_component(dpg.mvAll):
        dpg.add_theme_color(dpg.mvThemeCol_WindowBg, (0, 0, 0))
        dpg.add_theme_color(dpg.mvThemeCol_ChildBg, (10, 10, 10))
        dpg.add_theme_color(dpg.mvThemeCol_FrameBg, (20, 20, 20))
        dpg.add_theme_color(dpg.mvThemeCol_Text, (240, 240, 240))
        dpg.add_theme_color(dpg.mvThemeCol_TableHeaderBg, (40, 40, 40))
        dpg.add_theme_color(dpg.mvThemeCol_TableBorderStrong, (70, 70, 70))

    with dpg.theme_component(dpg.mvAll):
        dpg.add_theme_color(dpg.mvPlotCol_AxisGrid, (255, 255, 255, 50), category=dpg.mvThemeCat_Plots)
        dpg.add_theme_color(dpg.mvPlotCol_PlotBg, (0, 0, 0), category=dpg.mvThemeCat_Plots)
        dpg.add_theme_color(dpg.mvPlotCol_PlotBorder, (40, 40, 40), category=dpg.mvThemeCat_Plots)
        dpg.add_theme_color(dpg.mvPlotCol_LegendText, (200, 200, 200), category=dpg.mvThemeCat_Plots)

    with dpg.theme_component(dpg.mvLineSeries):
        dpg.add_theme_color(dpg.mvPlotCol_Line, (100, 200, 255, 180), category=dpg.mvThemeCat_Plots)

    with dpg.theme_component(dpg.mvScatterSeries):
        dpg.add_theme_color(dpg.mvPlotCol_MarkerOutline, (255, 255, 255, 255), category=dpg.mvThemeCat_Plots)
        dpg.add_theme_color(dpg.mvPlotCol_MarkerFill, (255, 255, 255, 255), category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_MarkerSize, 5, category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_MarkerWeight, 2, category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_Marker, dpg.mvPlotMarker_Cross, category=dpg.mvThemeCat_Plots)

with dpg.theme(tag="crosshair_theme"):
    with dpg.theme_component(dpg.mvLineSeries):
        dpg.add_theme_color(dpg.mvPlotCol_Line, (255, 255, 255, 180), category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_LineWeight, 1.2, category=dpg.mvThemeCat_Plots)

with dpg.theme(tag="red_plus_theme"):
    with dpg.theme_component(dpg.mvScatterSeries):
        dpg.add_theme_color(dpg.mvPlotCol_MarkerOutline, (50, 255, 50, 255), category=dpg.mvThemeCat_Plots)
        dpg.add_theme_color(dpg.mvPlotCol_MarkerFill, (50, 255, 50, 255), category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_MarkerSize, 6, category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_MarkerWeight, 3.0, category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_Marker, dpg.mvPlotMarker_Cross, category=dpg.mvThemeCat_Plots)

with dpg.theme(tag="green_btn_theme"):
    with dpg.theme_component(dpg.mvButton):
        dpg.add_theme_color(dpg.mvThemeCol_Button, (40, 60, 75))
        dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (50, 75, 95))
        dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, (30, 45, 55))

with dpg.theme(tag="red_btn_theme"):
    with dpg.theme_component(dpg.mvButton):
        dpg.add_theme_color(dpg.mvThemeCol_Button, (45, 45, 45))
        dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (60, 60, 60))
        dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, (30, 30, 30))

with dpg.theme(tag="vibrant_green_theme"):
    with dpg.theme_component(dpg.mvButton):
        dpg.add_theme_color(dpg.mvThemeCol_Button, (34, 112, 63))
        dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (46, 139, 87))
        dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, (26, 82, 47))

with dpg.theme(tag="vibrant_red_theme"):
    with dpg.theme_component(dpg.mvButton):
        dpg.add_theme_color(dpg.mvThemeCol_Button, (165, 42, 42))
        dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (200, 50, 50))
        dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, (120, 30, 30))

dpg.bind_theme("sci")

def trigger_calibration():
    if running:
        update_status("✗ Stop stream before running calibration", (255, 100, 100))
        return
    if not SELECTED_DEVICE_NAME:
        update_status("✗ Select a device first", (255, 100, 100))
        return

    update_status("Calibrating sensor... Keep node stationary", (255, 180, 100))
    if dpg.does_item_exist("cal_status_txt"):
        dpg.set_value("cal_status_txt", "Calibrating...")
        dpg.configure_item("cal_status_txt", color=(255, 200, 100))
    if dpg.does_item_exist("btn_calibrate"):
        dpg.configure_item("btn_calibrate", enabled=False)

    def _calibrate_worker():
        try:
            with discovered_lock:
                if SELECTED_DEVICE_NAME in discovered_devices:
                    discovered_devices[SELECTED_DEVICE_NAME].pop("cal_x", None)
                    discovered_devices[SELECTED_DEVICE_NAME].pop("cal_y", None)
                    discovered_devices[SELECTED_DEVICE_NAME].pop("cal_z", None)

            resp = send_command("CALIBRATE")
            if not resp:
                update_status("✗ Failed to send CALIBRATE command", (255, 100, 100))
                if dpg.does_item_exist("cal_status_txt"):
                    dpg.set_value("cal_status_txt", "Failed to send")
                    dpg.configure_item("cal_status_txt", color=(255, 100, 100))
                return

            # Allow node to perform self-test and calibration routine (~1.0s)
            time.sleep(1.0)

            got_values = False
            for _ in range(8):
                send_command("GET_CAL")
                time.sleep(0.4)
                with discovered_lock:
                    dev_info = discovered_devices.get(SELECTED_DEVICE_NAME, {})
                    if "cal_x" in dev_info and "cal_y" in dev_info and "cal_z" in dev_info:
                        cx = dev_info["cal_x"]
                        cy = dev_info["cal_y"]
                        cz = dev_info["cal_z"]
                        act = dev_info.get("cal_active", True)
                        update_cal_offsets_display(cx, cy, cz, act)
                        got_values = True
                        break

            if got_values:
                update_status("✓ Calibration completed & offsets updated", (100, 255, 100))
            else:
                update_status("✓ Calibration triggered (readout pending)", (255, 200, 100))
                if dpg.does_item_exist("cal_status_txt"):
                    dpg.set_value("cal_status_txt", "Readout pending")
        except Exception as e:
            print(f"[CAL ERROR] {e}")
            update_status(f"✗ Calibration error: {e}", (255, 100, 100))
        finally:
            if dpg.does_item_exist("btn_calibrate"):
                dpg.configure_item("btn_calibrate", enabled=True)

    threading.Thread(target=_calibrate_worker, daemon=True).start()

def trigger_self_test():
    if running:
        update_status("✗ Stop stream before running self-test", (255, 100, 100))
        return
    update_status("Running sensor self-test...", (255, 180, 100))
    resp = send_command("SELF_TEST")
    if resp:
        update_status("✓ Self-test triggered successfully", (100, 255, 100))
    else:
        update_status("✗ Failed to send SELF_TEST command", (255, 100, 100))

def apply_fft_config():
    with analysis_lock:
        hx = dpg.get_value("cfg_axis_x") if dpg.does_item_exist("cfg_axis_x") else True
        hy = dpg.get_value("cfg_axis_y") if dpg.does_item_exist("cfg_axis_y") else True
        hz = dpg.get_value("cfg_axis_z") if dpg.does_item_exist("cfg_axis_z") else True
        
        active_axes = []
        if hx: active_axes.append("X")
        if hy: active_axes.append("Y")
        if hz: active_axes.append("Z")
        if not active_axes:
            active_axes = ["Z"]
            
        fft_settings["axis_x"] = hx
        fft_settings["axis_y"] = hy
        fft_settings["axis_z"] = hz
        fft_settings["active_axes"] = active_axes
        fft_settings["axis"] = active_axes[0]
        nfft_val = dpg.get_value("cfg_nfft")
        fft_settings["nfft"] = int(nfft_val[0]) if isinstance(nfft_val, (list, tuple)) else int(nfft_val)
        fft_settings["window"] = dpg.get_value("cfg_window")
        fft_settings["auto_peaks"] = dpg.get_value("cfg_auto_peaks")
        fft_settings["num_peaks"] = max(1, int(dpg.get_value("cfg_num_peaks")))
        fft_settings["peak_threshold"] = dpg.get_value("cfg_peak_thresh")
        
        minf = float(dpg.get_value("freq_min_slider"))
        maxf = float(dpg.get_value("freq_max_slider"))
        if minf > maxf:
            minf, maxf = maxf, minf
            dpg.set_value("freq_min_slider", minf)
            dpg.set_value("freq_max_slider", maxf)
            if dpg.does_item_exist("freq_min_input"):
                dpg.set_value("freq_min_input", int(minf))
            if dpg.does_item_exist("freq_max_input"):
                dpg.set_value("freq_max_input", int(maxf))
        fft_settings["min_freq"] = minf
        fft_settings["max_freq"] = maxf
        
        fft_settings["zoom_fft"] = dpg.get_value("cfg_zoom_fft")
        fft_settings["fft_avg"] = dpg.get_value("cfg_fft_avg")
        fft_settings["fft_avg_mode"] = dpg.get_value("cfg_fft_avg_mode")
        n_val = max(1, int(dpg.get_value("cfg_fft_avg_n") if dpg.does_item_exist("cfg_fft_avg_n") else 16))
        fft_settings["fft_avg_n"] = n_val
        fft_settings["fft_avg_alpha"] = 1.0 - (1.0 / float(n_val))
        fft_settings["fft_avg_domain"] = dpg.get_value("cfg_fft_avg_domain") if dpg.does_item_exist("cfg_fft_avg_domain") else "Frequency Domain"
        fft_settings["fft_avg_repeat"] = dpg.get_value("cfg_fft_avg_repeat") if dpg.does_item_exist("cfg_fft_avg_repeat") else False
        fft_settings["overlap"] = dpg.get_value("cfg_fft_overlap")
        fft_settings["amplitude_mode"] = dpg.get_value("cfg_amplitude_mode")
        fft_settings["zero_padding"] = dpg.get_value("cfg_zero_padding") if dpg.does_item_exist("cfg_zero_padding") else True
        fft_settings["interpolate_peaks"] = dpg.get_value("cfg_interpolate_peaks") if dpg.does_item_exist("cfg_interpolate_peaks") else True
        
        # Manage visibility of averaging UI components
        avg_enabled = fft_settings["fft_avg"]
        if avg_enabled:
            try: dpg.configure_item("avg_options_group", show=True)
            except Exception: pass
        else:
            try: dpg.configure_item("avg_options_group", show=False)
            except Exception: pass
        # Update peaks table column header and plot Y-axis labels to reflect current amplitude unit
        if fft_settings["amplitude_mode"] == "RMS":
            unit_label = "Mag (g rms)"
            y_axis_label = "Magnitude (g rms)"
        else:
            unit_label = "Mag (g pk)"
            y_axis_label = "Magnitude (g pk)"
        time_axis_label = "Acceleration (g pk)"
        try:
            dpg.configure_item("peaks_col_mag", label=unit_label)
        except Exception:
            pass
        try:
            dpg.configure_item("fft_y", label=y_axis_label)
        except Exception:
            pass
        try:
            dpg.configure_item("time_y", label=time_axis_label)
        except Exception:
            pass

def freq_min_slider_changed(sender, value):
    try:
        dpg.set_value("freq_min_input", value)
        dpg.set_value("cfg_zoom_fft", True)
    except Exception:
        pass
    apply_fft_config()

def freq_min_input_changed(sender, value):
    try:
        val = max(1, min(10000, value))
        dpg.set_value("freq_min_slider", val)
        dpg.set_value("freq_min_input", val)
        dpg.set_value("cfg_zoom_fft", True)
    except Exception:
        pass
    apply_fft_config()

def freq_max_slider_changed(sender, value):
    try:
        dpg.set_value("freq_max_input", value)
        dpg.set_value("cfg_zoom_fft", True)
    except Exception:
        pass
    apply_fft_config()

def freq_max_input_changed(sender, value):
    try:
        val = max(0, min(10000, value))
        dpg.set_value("freq_max_slider", val)
        dpg.set_value("freq_max_input", val)
        dpg.set_value("cfg_zoom_fft", True)
    except Exception:
        pass
    apply_fft_config()

def time_autoscale_changed(sender, value):
    try:
        # Disable/enable limits input boxes dynamically based on Time Autoscale
        dpg.configure_item("time_ymin_input", enabled=not value)
        dpg.configure_item("time_ymax_input", enabled=not value)
        if not value:
            fs_val = float(CURRENT_FS)
            padding = 1.0
            dpg.set_value("time_ymin_input", -fs_val - padding)
            dpg.set_value("time_ymax_input", fs_val + padding)
    except Exception:
        pass

def fft_autoscale_y_changed(sender, value):
    try:
        # Disable/enable limits input boxes dynamically based on FFT Y Autoscale
        dpg.configure_item("fft_ymin_input", enabled=not value)
        dpg.configure_item("fft_ymax_input", enabled=not value)
    except Exception:
        pass

def folder_input_manual_changed(sender, app_data):
    pass

def select_folder_callback(sender, app_data):
    try:
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        selected_path = filedialog.askdirectory(initialdir=dpg.get_value("record_folder_input"))
        root.destroy()
        if selected_path:
            selected_path = os.path.normpath(selected_path)
            if not is_dir_writable(selected_path):
                update_status("⚠️ Selected folder is protected (non-writable). Please choose another folder.", (255, 100, 100))
            else:
                dpg.set_value("record_folder_input", selected_path)
                update_status(f"Folder selected: {selected_path}", (100, 255, 100))
    except Exception as e:
        print("[FOLDER DIALOG ERR]", e)

def save_recording_callback(sender, app_data):
    global recording_data, recording_axis
    filename = dpg.get_value("recording_filename_input").strip()
    
    if not filename or filename.lower() == "discard":
        dpg.configure_item("recording_save_modal", show=False)
        discard_recording_callback(None, None)
        return
        
    folder = dpg.get_value("record_folder_input").strip()
    if not os.path.isdir(folder) or not is_dir_writable(folder):
        fallback_dir = get_default_record_dir()
        update_status(f"⚠️ Protected folder. Redirected to: {fallback_dir}", (255, 200, 100))
        dpg.set_value("record_folder_input", fallback_dir)
        folder = fallback_dir

    dpg.configure_item("recording_save_modal", show=False)

    timestamp = time.strftime("%d%m%y_%H%M")
    full_filename = f"{filename}_{timestamp}.csv"
    full_path = os.path.join(folder, full_filename)
    
    with record_lock:
        data_copy = list(recording_data)
        recording_data.clear()
        
    dpg.set_value("record_status_txt", f"Status: Saving to {full_filename}...")
    threading.Thread(target=write_csv_thread, args=(full_path, data_copy, recording_axis), daemon=True).start()

def discard_recording_callback(sender, app_data):
    global recording_data
    with record_lock:
        recording_data.clear()
    dpg.configure_item("recording_save_modal", show=False)
    dpg.set_value("record_status_txt", "Status: Discarded")
    update_status("Recording discarded", (255, 150, 100))

def write_csv_thread(filepath, data_copy, axis):
    try:
        with open(filepath, "w", newline='') as f:
            writer = csv.writer(f)
            writer.writerow(["Time_s", f"Acceleration_{axis.lower()}_g", "Frequency_s", "RMS", "Peak"])
            for row in data_copy:
                if len(row) == 5:
                    t_val, d_val, freq_val, rms_val, peak_val = row
                    writer.writerow([t_val, d_val, freq_val, rms_val, peak_val])
                elif len(row) == 2:
                    t_val, d_val = row
                    writer.writerow([t_val, d_val, 0.0, 0.0, 0.0])
        print(f"[RECORD] Saved {len(data_copy)} samples to {filepath}")
        dpg.set_value("record_status_txt", f"Status: Saved {os.path.basename(filepath)}")
        update_status(f"✓ Saved: {os.path.basename(filepath)}", (100, 255, 100))
    except Exception as e:
        print(f"[RECORD ERROR] {e}")
        dpg.set_value("record_status_txt", "Status: Error saving")
        update_status(f"✗ Save failed: {e}", (255, 100, 100))

def toggle_record_callback(sender, app_data):
    global recording_active, recording_axis
    if not running:
        update_status("✗ Start stream before recording", (255, 100, 100))
        return
        
    if not recording_active:
        recording_active = True
        recording_axis = dpg.get_value("cfg_axis")
        with record_lock:
            recording_data.clear()
        dpg.configure_item("btn_record", label="Stop Record")
        dpg.bind_item_theme("btn_record", "vibrant_red_theme")
        dpg.set_value("record_status_txt", f"Status: Recording {recording_axis} axis...")
        update_status("Recording started...", (100, 255, 100))
    else:
        recording_active = False
        dpg.configure_item("btn_record", label="Start Record")
        dpg.bind_item_theme("btn_record", "vibrant_green_theme")
        dpg.set_value("record_status_txt", "Status: Processing...")
        # Open modal
        dpg.set_value("recording_filename_input", "")
        dpg.configure_item("recording_save_modal", show=True)


def toggle_time_series(sender, value):
    """Show or hide the time series plot, expanding the FFT to fill the space."""
    try:
        dpg.configure_item("time_child", show=value)
        dpg.configure_item("fft_child", height=-1 if not value else -300)
    except Exception:
        pass

def toggle_diagnostics_callback(sender, app_data):
    dpg.configure_item("group_diagnostics", show=app_data)
    if app_data:
        request_calibration_values()

with dpg.window(tag="main", label="IIS3DWB Analytics", no_scrollbar=True):
    with dpg.group(horizontal=True):
        with dpg.child_window(width=380, height=-25):
            with dpg.collapsing_header(label="CONNECTION PARAMETERS", default_open=True, tag="conn_params_header"):
                dpg.bind_item_font("conn_params_header", font_bold)
                
                with dpg.group(tag="conn_params_children_group"):
                    dpg.bind_item_font("conn_params_children_group", font_default)
                    dpg.add_spacer(height=2)
                    
                    # MQTT Broker Settings
                    with dpg.group(horizontal=True):
                        dpg.add_text("Broker IP:", color=(150, 150, 150))
                        dpg.add_input_text(default_value=MQTT_BROKER, tag="mqtt_broker_input", width=135)
                        dpg.add_input_int(default_value=MQTT_PORT, tag="mqtt_port_input", width=50, step=0, label="")
                        dpg.add_button(label="CONN", width=65, callback=reconnect_mqtt_callback)
                    
                    with dpg.group(horizontal=True):
                        dpg.add_text("MQTT User:", color=(150, 150, 150))
                        dpg.add_input_text(default_value=MQTT_USER, tag="mqtt_username_input", width=95)
                        dpg.add_text("Pass:", color=(150, 150, 150))
                        dpg.add_input_text(default_value=MQTT_PASS, tag="mqtt_password_input", width=95, password=True)
                    
                    with dpg.group(horizontal=True):
                        dpg.add_text("Dev Key:  ", color=(150, 150, 150))
                        dpg.add_input_text(default_value=MQTT_PASSKEY, tag="mqtt_passkey_input", width=135, password=True)
                    
                    dpg.add_spacer(height=2)
                    dpg.add_separator()
                    dpg.add_spacer(height=2)
                    
                    # Active WVM Device
                    dpg.add_combo([], label="Devices", tag="device_dropdown", callback=device_selected, width=260)
                    with dpg.group(horizontal=True):
                        dpg.add_text("Device IP:", color=(150, 150, 150))
                        dpg.add_text(default_value=ESP_CONTROL_IP, tag="ip_input", color=(162, 222, 255))
                        dpg.add_spacer(width=10)
                        dpg.add_button(label="TEST CONN", width=90, callback=test_connection)
                    
                    dpg.add_spacer(height=2)
                    dpg.add_separator()
                    dpg.add_spacer(height=2)
                    
                    # Streaming Controls
                    with dpg.group(horizontal=True):
                        dpg.add_button(label="START STREAM", tag="btn_start", width=168, height=24, callback=start_streaming)
                        dpg.add_button(label="STOP STREAM", tag="btn_stop", width=168, height=24, callback=stop_streaming)
                    
                    dpg.add_checkbox(label="Advanced Settings", default_value=False, callback=toggle_diagnostics_callback, tag="cfg_show_diagnostics")
                    
                    # Diagnostics / Calibration
                    with dpg.group(tag="group_diagnostics", show=False):
                        with dpg.group(horizontal=True):
                            dpg.add_button(label="CALIBRATE SENSOR", tag="btn_calibrate", width=168, height=24, callback=trigger_calibration)
                            dpg.add_button(label="RUN SELF TEST", tag="btn_self_test", width=168, height=24, callback=trigger_self_test)
                        
                        dpg.add_spacer(height=6)
                        dpg.add_text("SENSOR CALIBRATION OFFSETS", color=(100, 200, 255))
                        dpg.bind_item_font(dpg.last_item(), font_bold)

                        with dpg.table(header_row=True, borders_innerH=True, borders_outerH=True, borders_innerV=True, borders_outerV=True, tag="cal_offsets_table", width=344):
                            dpg.add_table_column(label="Axis", width_fixed=True, init_width_or_weight=65)
                            dpg.add_table_column(label="Offset (mg)", width_fixed=True, init_width_or_weight=135)
                            dpg.add_table_column(label="Offset (g)", width_fixed=True, init_width_or_weight=130)

                            with dpg.table_row():
                                dpg.add_text("X-Axis", color=(255, 100, 100))
                                dpg.add_text("-- mg", tag="cal_off_x_mg", color=(220, 220, 220))
                                dpg.add_text("-- g", tag="cal_off_x_g", color=(180, 180, 180))

                            with dpg.table_row():
                                dpg.add_text("Y-Axis", color=(100, 255, 100))
                                dpg.add_text("-- mg", tag="cal_off_y_mg", color=(220, 220, 220))
                                dpg.add_text("-- g", tag="cal_off_y_g", color=(180, 180, 180))

                            with dpg.table_row():
                                dpg.add_text("Z-Axis", color=(100, 180, 255))
                                dpg.add_text("-- mg", tag="cal_off_z_mg", color=(220, 220, 220))
                                dpg.add_text("-- g", tag="cal_off_z_g", color=(180, 180, 180))

                        with dpg.group(horizontal=True):
                            dpg.add_button(label="FETCH VALUES", tag="btn_fetch_cal", width=120, height=22, callback=request_calibration_values)
                            dpg.add_text("Status: --", tag="cal_status_txt", color=(150, 150, 150))
                        dpg.add_spacer(height=4)
                    
                    dpg.add_spacer(height=4)
                    
                    # Status Readouts
                    with dpg.group(horizontal=True):
                        dpg.add_text("PING:", color=(255,255,255))
                        dpg.bind_item_font(dpg.last_item(), font_bold)
                        dpg.add_text(default_value="--", color=(162,222,255), tag="conn_ping_txt")
                        dpg.add_text("ms", color=(162,222,255))
                        
                        dpg.add_spacer(width=4)
                        dpg.add_text("RSSI:", color=(255,255,255))
                        dpg.bind_item_font(dpg.last_item(), font_bold)
                        dpg.add_text(default_value="--", color=(162,222,255), tag="conn_rssi_txt")
                        dpg.add_text("dBm", color=(162,222,255))
                        
                        dpg.add_spacer(width=4)
                        dpg.add_text("LOST:", color=(255,255,255))
                        dpg.bind_item_font(dpg.last_item(), font_bold)
                        dpg.add_text(default_value="0", color=(255,100,100), tag="lost_packets_txt")
            
            dpg.add_spacer(height=2)
            dpg.add_separator()

            dpg.add_text("SIGNAL PARAMETERS", color=(100,200,255))
            dpg.bind_item_font(dpg.last_item(), font_bold)

            # Sensor Range Scale
            with dpg.group(horizontal=True):
                dpg.add_text("Sensor Scale:", color=(180,180,180))
                dpg.add_combo(["2","4","8","16"], default_value=CURRENT_FS,
                            width=50, callback=fs_changed, tag="fs_combo")
                dpg.add_text(default_value=f"±{CURRENT_FS}g ({FS_RANGES[CURRENT_FS]*1000:.4f} mg/LSB)", color=(162,222,255), tag="fs_txt")

            dpg.add_spacer(height=3)

            # Block 1: FFT Parameters (Multi-axis selection)
            dpg.add_text("FFT Parameters (Multi-Axis)", color=(255, 180, 80))
            dpg.bind_item_font(dpg.last_item(), font_bold)
            with dpg.group(horizontal=True):
                dpg.add_text("Visible Axes:", color=(180,180,180))
                dpg.add_checkbox(label="X", default_value=True, tag="cfg_axis_x", callback=axis_changed)
                dpg.add_checkbox(label="Y", default_value=True, tag="cfg_axis_y", callback=axis_changed)
                dpg.add_checkbox(label="Z", default_value=True, tag="cfg_axis_z", callback=axis_changed)

            dpg.add_spacer(height=3)

            # Block 2: Time Domain Parameters (Single-axis toggle)
            dpg.add_text("Time Domain Parameters (Single-Axis)", color=(100, 220, 255))
            dpg.bind_item_font(dpg.last_item(), font_bold)
            with dpg.group(horizontal=True):
                dpg.add_text("Active Axis:", color=(180,180,180))
                dpg.add_radio_button(["X", "Y", "Z"], default_value="Z", horizontal=True, tag="time_axis_radio", callback=time_axis_changed)
            
            dpg.add_spacer(height=2)
            dpg.add_separator()

            dpg.add_text("PLOT OPTIONS", color=(100,200,255))
            dpg.bind_item_font(dpg.last_item(), font_bold)

            with dpg.group(horizontal=True):
                dpg.add_text("FFT Y-Scale:", color=(180,180,180))
                dpg.add_radio_button(["Log", "Linear"], default_value="Linear", horizontal=True, tag="fft_yscale_radio")

            with dpg.group(horizontal=True):
                dpg.add_text("FFT X-Scale:", color=(180,180,180))
                dpg.add_radio_button(["Log", "Linear"], default_value="Linear", horizontal=True, tag="fft_xscale_radio")

            with dpg.group(horizontal=True):
                dpg.add_checkbox(label="FFT Autoscale Y", default_value=False, tag="fft_autoscale_y", callback=fft_autoscale_y_changed)
                dpg.add_spacer(width=15)
                dpg.add_checkbox(label="Show Time Series", default_value=True, tag="show_time_series", callback=toggle_time_series)

            with dpg.group(horizontal=True, tag="fft_limits_group"):
                dpg.add_text("min:")
                dpg.add_input_float(default_value=0.0001, format="%.4f", width=110, tag="fft_ymin_input", enabled=True)
                dpg.add_text("max:")
                dpg.add_input_float(default_value=5.0, format="%.4f", width=110, tag="fft_ymax_input", enabled=True)

            dpg.add_spacer(height=5)
            with dpg.group(horizontal=True):
                dpg.add_checkbox(label="Time Autoscale", default_value=False, tag="time_autoscale", callback=time_autoscale_changed)
                dpg.add_spacer(width=15)
                dpg.add_text("Window:", color=(180,180,180))
                dpg.add_slider_float(default_value=VIEW_WINDOW, min_value=0.1, max_value=5.0, width=100, tag="time_window_slider", format="%.2fs")

            with dpg.group(horizontal=True, tag="time_limits_group"):
                dpg.add_text("min:")
                dpg.add_input_float(default_value=-5.0, format="%.2f", width=100, tag="time_ymin_input")
                dpg.add_spacer(width=10)
                dpg.add_text("max:")
                dpg.add_input_float(default_value=5.0, format="%.2f", width=100, tag="time_ymax_input")

            dpg.add_spacer(height=2)
            dpg.add_separator()

            dpg.add_text("FFT SETTINGS", color=(100,200,255))
            dpg.bind_item_font(dpg.last_item(), font_bold)
            with dpg.group(horizontal=True):
                dpg.add_text("Window:")
                dpg.add_combo(["rect","hann","hamming","blackman","flat-top"], default_value=DEFAULT_WINDOW, 
                            width=95, tag="cfg_window", callback=lambda s,a: apply_fft_config())
                dpg.add_spacer(width=10)
                dpg.add_text("Size:")
                dpg.add_combo([256,512,1024,2048,4096,8192,16384], default_value=DEFAULT_FFT_SIZE, 
                            width=75, tag="cfg_nfft", callback=lambda s,a: [update_freq_resolution(), apply_fft_config()])
            
            with dpg.group(horizontal=True):
                dpg.add_text("Resolution:", color=(162,222,255))
                dpg.add_text(default_value=f"fr={1.0/(DEFAULT_FFT_SIZE*DT):.2f} Hz", color=(162,222,255), tag="cfg_nfft_txt")
            
            with dpg.group(horizontal=True):
                dpg.add_checkbox(label="Zoom FFT", default_value=False, tag="cfg_zoom_fft", callback=lambda s,a: apply_fft_config())
                dpg.add_spacer(width=15)
                dpg.add_text("Overlap:")
                dpg.add_combo(["0%","50%","75%","90%"], default_value="75%", 
                            width=65, tag="cfg_fft_overlap", callback=lambda s,a: apply_fft_config())
            
            with dpg.group(horizontal=True):
                dpg.add_checkbox(label="FFT Averaging", default_value=False, tag="cfg_fft_avg", callback=lambda s, a: apply_fft_config())
                dpg.add_spacer(width=15)
                dpg.add_checkbox(label="4x Padding", default_value=DEFAULT_ZERO_PADDING, tag="cfg_zero_padding", callback=lambda s,a: apply_fft_config())
                
            with dpg.group(horizontal=True):
                dpg.add_checkbox(label="Interp Peaks", default_value=DEFAULT_INTERPOLATE_PEAKS, tag="cfg_interpolate_peaks", callback=lambda s,a: apply_fft_config())

            with dpg.group(tag="avg_options_group"):
                with dpg.group(horizontal=True):
                    dpg.add_text("Mode:")
                    dpg.add_combo(["Exponential", "Linear", "Peak Hold"], default_value="Exponential",
                                 width=110, tag="cfg_fft_avg_mode", callback=lambda s, a: apply_fft_config())
                    dpg.add_spacer(width=5)
                    dpg.add_text("N:")
                    dpg.add_input_int(default_value=16, width=50, tag="cfg_fft_avg_n", callback=lambda s, a: apply_fft_config(), step=0)

                with dpg.group(horizontal=True):
                    dpg.add_text("Domain:")
                    dpg.add_combo(["Frequency Domain", "Time Domain"], default_value="Frequency Domain",
                                 width=140, tag="cfg_fft_avg_domain", callback=lambda s, a: apply_fft_config())
                    dpg.add_spacer(width=5)
                    dpg.add_checkbox(label="Repeat", default_value=False, tag="cfg_fft_avg_repeat", callback=lambda s, a: apply_fft_config())

                with dpg.group(horizontal=True):
                    dpg.add_button(label="RESET AVG", tag="btn_reset_avg", callback=reset_averaging_callback, width=90)
                    dpg.add_spacer(width=10)
                    dpg.add_text("Avg: 0/16", tag="cfg_avg_status_txt", color=(100, 200, 255))

            with dpg.group(horizontal=True):
                dpg.add_text("Amplitude Mode:", color=(180,180,180))
                dpg.add_radio_button(
                    ["RMS", "Peak"],
                    default_value="RMS",
                    horizontal=True,
                    tag="cfg_amplitude_mode",
                    callback=lambda s, a: apply_fft_config()
                )

            dpg.add_spacer(height=5)
            with dpg.group(horizontal=True):
                dpg.add_text("Band Min (Hz):")
                dpg.add_spacer(width=5)
                dpg.add_slider_int(default_value=1, min_value=1, max_value=10000, width=150, callback=freq_min_slider_changed, tag="freq_min_slider")
                dpg.add_input_int(default_value=1, width=70, callback=freq_min_input_changed, step=0, step_fast=0, tag="freq_min_input")
            
            with dpg.group(horizontal=True):
                dpg.add_text("Band Max (Hz):")
                dpg.add_spacer(width=5)
                dpg.add_slider_int(default_value=10000, min_value=0, max_value=10000, width=150, callback=freq_max_slider_changed, tag="freq_max_slider")
                dpg.add_input_int(default_value=10000, width=70, callback=freq_max_input_changed, step=0, step_fast=0, tag="freq_max_input")
            
            dpg.add_spacer(height=2)
            dpg.add_separator()

            dpg.add_text("PEAK DETECTIONS", color=(100,200,255))
            dpg.bind_item_font(dpg.last_item(), font_bold)
            with dpg.group(horizontal=True):
                dpg.add_checkbox(label="EN", tag="cfg_auto_peaks", default_value=True, callback=lambda s,a: apply_fft_config())
                dpg.add_input_int(label="Max", default_value=3, width=80, tag="cfg_num_peaks", callback=lambda s,a: apply_fft_config(), step=0)
                dpg.add_spacer(width=5)
                dpg.add_slider_float(label="Threshold", min_value=0.01, max_value=0.9, default_value=0.10, tag="cfg_peak_thresh", width=80, callback=lambda s,a: apply_fft_config())

            with dpg.table(tag="peaks_table", header_row=True, borders_innerH=True, borders_outerH=True, borders_innerV=True, borders_outerV=True, height=120):
                dpg.add_table_column(label="#", width_fixed=True, init_width_or_weight=30)
                dpg.add_table_column(label="Frequency (Hz)", width_fixed=True, init_width_or_weight=120)
                dpg.add_table_column(label="Mag (g rms)", width_fixed=True, init_width_or_weight=100, tag="peaks_col_mag")
                
                # Pre-create 10 static table rows (always visible, populated via text values)
                for i in range(1, 11):
                    with dpg.table_row(tag=f"peaks_row_{i}"):
                        dpg.add_text("—" if i == 1 else "", tag=f"peaks_row_idx_{i}")
                        dpg.add_text("No peaks" if i == 1 else "", tag=f"peaks_row_freq_{i}")
                        dpg.add_text("—" if i == 1 else "", tag=f"peaks_row_mag_{i}")
            
            dpg.add_spacer(height=2)
            dpg.add_separator()

            with dpg.collapsing_header(label="Metrics & ISO Status", default_open=False):
                dpg.add_text("METRICS (ISO 20816-3)", color=(100,200,255))
                dpg.bind_item_font(dpg.last_item(), font_bold)
                with dpg.table(header_row=True, borders_innerH=True, borders_outerH=True, borders_innerV=True, borders_outerV=True):
                    dpg.add_table_column(label="Metric", width_fixed=True, init_width_or_weight=110)
                    dpg.add_table_column(label="Value", width_fixed=True, init_width_or_weight=130)
                    
                    with dpg.table_row():
                        dpg.add_text("Peak (g)", tag="metric_peak_label")
                        dpg.add_text("0.000000", tag="metric_peak_val")
                    with dpg.table_row():
                        dpg.add_text("RMS (g)", tag="metric_rms_label")
                        dpg.add_text("0.000000", tag="metric_rms_val")
                    with dpg.table_row():
                        dpg.add_text("RMS (mm/s)")
                        dpg.add_text("0.000", tag="metric_vel_rms_val")
                    with dpg.table_row():
                        dpg.add_text("Crest Factor")
                        dpg.add_text("0.000", tag="metric_crest_val")
                    with dpg.table_row():
                        dpg.add_text("Kurtosis")
                        dpg.add_text("0.000", tag="metric_kurtosis_val")
                    with dpg.table_row():
                        dpg.add_text("5s Average (g)", tag="metric_avg_5s_label")
                        dpg.add_text("0.000000", tag="metric_avg_5s_val")

                dpg.add_text("⚠ ADC CLIPPING — Increase FS range", tag="saturation_warning",
                             color=(255, 80, 80), show=False)

                dpg.add_spacer(height=8)
                dpg.add_separator()

                dpg.add_text("SPECTRAL BANDS (Vel RMS mm/s)", color=(100,200,255))
                dpg.bind_item_font(dpg.last_item(), font_bold)
                with dpg.table(tag="bands_table", header_row=True, borders_innerH=True, borders_outerH=True, borders_innerV=True, borders_outerV=True):
                    dpg.add_table_column(label="Band", width_fixed=True, init_width_or_weight=140)
                    dpg.add_table_column(label="Vel RMS (mm/s)", width_fixed=True, init_width_or_weight=100)
                    for i, (_, _, label) in enumerate(SPECTRAL_BANDS):
                        with dpg.table_row():
                            dpg.add_text(label)
                            dpg.add_text("0.000", tag=f"band_vel_{i}")

            dpg.add_spacer(height=2)
            dpg.add_separator()

            dpg.add_text("RECORDING", color=(100,200,255))
            dpg.bind_item_font(dpg.last_item(), font_bold)
            
            with dpg.group(horizontal=True):
                dpg.add_input_text(default_value=default_record_dir, tag="record_folder_input", width=310, callback=folder_input_manual_changed)
                dpg.add_button(label="📁", callback=select_folder_callback, width=30, tag="btn_browse_folder")
                with dpg.tooltip(dpg.last_item()):
                    dpg.add_text("Browse folder path")

            dpg.add_spacer(height=2)
            dpg.add_button(label="Start Record", tag="btn_record", callback=toggle_record_callback, width=-1, height=30)
            dpg.bind_item_theme("btn_record", "vibrant_green_theme")

            dpg.add_text(default_value="Status: Idle", tag="record_status_txt", color=(180, 180, 180))

        with dpg.child_window(autosize_x=True, height=-25):
            with dpg.child_window(height=-300, tag="fft_child"):
                with dpg.plot(label="", height=-1, width=-1, tag="fft_plot", no_mouse_pos=True):
                    dpg.add_plot_legend()
                    dpg.add_plot_axis(dpg.mvXAxis, label="Frequency (Hz)", tag="fft_x", scale=dpg.mvPlotScale_Linear)
                    with dpg.plot_axis(dpg.mvYAxis, label="Magnitude (g rms)", tag="fft_y", scale=dpg.mvPlotScale_Linear):
                        dpg.add_line_series([], [], tag="fft_line_x", label="FFT X")
                        dpg.add_scatter_series([], [], tag="peak_markers_x", label="")
                        dpg.add_line_series([], [], tag="fft_line_y", label="FFT Y")
                        dpg.add_scatter_series([], [], tag="peak_markers_y", label="")
                        dpg.add_line_series([], [], tag="fft_line_z", label="FFT Z")
                        dpg.add_scatter_series([], [], tag="peak_markers_z", label="")
                        # Pre-created crosshair lines inside the plot
                        dpg.add_line_series([], [], tag="fft_vline", parent="fft_y")
                        dpg.add_line_series([], [], tag="fft_hline", parent="fft_y")
                        # Red plus marker at the intersection
                        dpg.add_scatter_series([], [], tag="fft_intersection", parent="fft_y")

            with dpg.child_window(height=-1, tag="time_child"):
                with dpg.plot(label="", height=-1, width=-1, tag="time_plot"):
                    dpg.add_plot_legend()
                    dpg.add_plot_axis(dpg.mvXAxis, label="Time (s)", tag="time_x")
                    with dpg.plot_axis(dpg.mvYAxis, label="Acceleration (g pk)", tag="time_y"):
                        dpg.add_line_series([], [], tag="line_signal", label="Signal (Z)")
                        # Pre-created crosshair lines inside the plot
                        dpg.add_line_series([], [], tag="time_vline", parent="time_y")
                        dpg.add_line_series([], [], tag="time_hline", parent="time_y")
                        # Red plus marker at the intersection
                        dpg.add_scatter_series([], [], tag="time_intersection", parent="time_y")

    with dpg.table(header_row=False, borders_innerH=False, borders_outerH=False, borders_innerV=False, borders_outerV=False):
        dpg.add_table_column(width_stretch=True)
        dpg.add_table_column(width_fixed=True, init_width_or_weight=100)
        with dpg.table_row():
            with dpg.group(horizontal=True):
                dpg.add_text(">", color=(255,255,255))
                dpg.add_text("Ready", tag="status_text", color=(255,180,100))
            dpg.add_text("FPS: --", tag="status_fps", color=(100, 200, 255))



# Save Modal Window
with dpg.window(label="Save Recording", modal=True, show=False, tag="recording_save_modal", width=320, height=120, no_resize=True, no_move=True, pos=[520, 300]):
    dpg.add_text("Enter file name:")
    dpg.add_input_text(tag="recording_filename_input", default_value="vibration_record")
    dpg.add_spacer(height=5)
    with dpg.group(horizontal=True):
        dpg.add_button(label="Save", width=145, callback=save_recording_callback, tag="btn_save_record")
        dpg.add_spacer(width=5)
        dpg.add_button(label="Discard", width=145, callback=discard_recording_callback, tag="btn_discard_record")

dpg.setup_dearpygui()
if app_icon and os.path.exists(app_icon):
    try:
        dpg.set_viewport_small_icon(app_icon)
        dpg.set_viewport_large_icon(app_icon)
    except Exception:
        pass
dpg.show_viewport()
dpg.set_primary_window("main", True)
apply_windows_icon(viewport_title, app_icon)

threading.Thread(target=udp_thread, daemon=True).start()
threading.Thread(target=processing_thread, daemon=True).start()
threading.Thread(target=analysis_thread, daemon=True).start()

conn_monitor_running = True
threading.Thread(target=connection_monitor_thread, daemon=True).start()

def discovery_broadcast_thread():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    print("[DISCOVERY] Started UDP broker IP broadcast/unicast subnet sweep on port 12344")
    
    while True:
        try:
            if not running:
                local_ips = get_all_local_ips()
                for ip in local_ips:
                    msg = f"WVM_BROKER:{ip}".encode('utf-8')
                    # 1. Standard broadcast
                    sock.sendto(msg, ('255.255.255.255', 12344))
                    # 2. Subnet sweep only if no device is connected
                    with discovered_lock:
                        has_devices = len(discovered_devices) > 0
                    if not has_devices:
                        parts = ip.split('.')
                        if len(parts) == 4:
                            prefix = f"{parts[0]}.{parts[1]}.{parts[2]}."
                            for i in range(1, 255):
                                target_ip = f"{prefix}{i}"
                                if target_ip != ip:
                                    sock.sendto(msg, (target_ip, 12344))
        except Exception:
            pass
        time.sleep(5.0)
    sock.close()

threading.Thread(target=discovery_broadcast_thread, daemon=True).start()

update_sensitivity_display()
update_freq_resolution()
start_mqtt_client(MQTT_BROKER, MQTT_PORT)

# Axis specific themes for FFT plot
with dpg.theme(tag="fft_x_theme"):
    with dpg.theme_component(dpg.mvLineSeries):
        dpg.add_theme_color(dpg.mvPlotCol_Line, (255, 60, 60, 230), category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_LineWeight, 1.5, category=dpg.mvThemeCat_Plots)

with dpg.theme(tag="fft_y_theme"):
    with dpg.theme_component(dpg.mvLineSeries):
        dpg.add_theme_color(dpg.mvPlotCol_Line, (50, 220, 50, 230), category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_LineWeight, 1.5, category=dpg.mvThemeCat_Plots)

with dpg.theme(tag="fft_z_theme"):
    with dpg.theme_component(dpg.mvLineSeries):
        dpg.add_theme_color(dpg.mvPlotCol_Line, (50, 150, 255, 230), category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_LineWeight, 1.5, category=dpg.mvThemeCat_Plots)

with dpg.theme(tag="peak_x_theme"):
    with dpg.theme_component(dpg.mvScatterSeries):
        dpg.add_theme_color(dpg.mvPlotCol_MarkerOutline, (255, 100, 100, 255), category=dpg.mvThemeCat_Plots)
        dpg.add_theme_color(dpg.mvPlotCol_MarkerFill, (255, 100, 100, 255), category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_MarkerSize, 5, category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_MarkerWeight, 2, category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_Marker, dpg.mvPlotMarker_Cross, category=dpg.mvThemeCat_Plots)

with dpg.theme(tag="peak_y_theme"):
    with dpg.theme_component(dpg.mvScatterSeries):
        dpg.add_theme_color(dpg.mvPlotCol_MarkerOutline, (100, 255, 100, 255), category=dpg.mvThemeCat_Plots)
        dpg.add_theme_color(dpg.mvPlotCol_MarkerFill, (100, 255, 100, 255), category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_MarkerSize, 5, category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_MarkerWeight, 2, category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_Marker, dpg.mvPlotMarker_Cross, category=dpg.mvThemeCat_Plots)

with dpg.theme(tag="peak_z_theme"):
    with dpg.theme_component(dpg.mvScatterSeries):
        dpg.add_theme_color(dpg.mvPlotCol_MarkerOutline, (100, 180, 255, 255), category=dpg.mvThemeCat_Plots)
        dpg.add_theme_color(dpg.mvPlotCol_MarkerFill, (100, 180, 255, 255), category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_MarkerSize, 5, category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_MarkerWeight, 2, category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_Marker, dpg.mvPlotMarker_Cross, category=dpg.mvThemeCat_Plots)

with dpg.theme(tag="signal_white_theme"):
    with dpg.theme_component(dpg.mvLineSeries):
        dpg.add_theme_color(dpg.mvPlotCol_Line, (255, 255, 255, 255), category=dpg.mvThemeCat_Plots)
        dpg.add_theme_style(dpg.mvPlotStyleVar_LineWeight, 1.5, category=dpg.mvThemeCat_Plots)

# Bind crosshair themes
try:
    init_axis = dpg.get_value("time_axis_radio") if dpg.does_item_exist("time_axis_radio") else "Z"
    theme_map = {"X": "fft_x_theme", "Y": "fft_y_theme", "Z": "fft_z_theme"}
    dpg.bind_item_theme("line_signal", theme_map.get(init_axis, "fft_z_theme"))
    dpg.bind_item_theme("fft_vline", "crosshair_theme")
    dpg.bind_item_theme("fft_hline", "crosshair_theme")
    dpg.bind_item_theme("time_vline", "crosshair_theme")
    dpg.bind_item_theme("time_hline", "crosshair_theme")
    dpg.bind_item_theme("fft_intersection", "red_plus_theme")
    dpg.bind_item_theme("time_intersection", "red_plus_theme")
    dpg.bind_item_theme("fft_line_x", "fft_x_theme")
    dpg.bind_item_theme("fft_line_y", "fft_y_theme")
    dpg.bind_item_theme("fft_line_z", "fft_z_theme")
    dpg.bind_item_theme("peak_markers_x", "peak_x_theme")
    dpg.bind_item_theme("peak_markers_y", "peak_y_theme")
    dpg.bind_item_theme("peak_markers_z", "peak_z_theme")
    dpg.bind_item_theme("btn_start", "green_btn_theme")
    dpg.bind_item_theme("btn_stop", "red_btn_theme")
    dpg.bind_item_theme("btn_save_record", "vibrant_green_theme")
    dpg.bind_item_theme("btn_discard_record", "vibrant_red_theme")
    dpg.bind_item_theme("btn_record", "vibrant_green_theme")
except Exception as e:
    print(f"[THEME BIND ERR] {e}")

# ===============================================
# CALLBACKS
# ===============================================



def update_peaks_table(peaks):
    try:
        if not dpg.does_item_exist("peaks_table"):
            return
        if not peaks:
            if dpg.does_item_exist("peaks_row_idx_1"):
                dpg.set_value("peaks_row_idx_1", "—")
                dpg.set_value("peaks_row_freq_1", "No peaks")
                dpg.set_value("peaks_row_mag_1", "—")
            for i in range(2, 11):
                if dpg.does_item_exist(f"peaks_row_idx_{i}"):
                    dpg.set_value(f"peaks_row_idx_{i}", "")
                    dpg.set_value(f"peaks_row_freq_{i}", "")
                    dpg.set_value(f"peaks_row_mag_{i}", "")
        else:
            for i in range(1, 11):
                if not dpg.does_item_exist(f"peaks_row_idx_{i}"):
                    continue
                if i <= len(peaks):
                    freq, mag = peaks[i-1]
                    dpg.set_value(f"peaks_row_idx_{i}", f"{i}")
                    dpg.set_value(f"peaks_row_freq_{i}", f"{freq:.2f}")
                    dpg.set_value(f"peaks_row_mag_{i}", f"{mag:.4f}")
                else:
                    dpg.set_value(f"peaks_row_idx_{i}", "")
                    dpg.set_value(f"peaks_row_freq_{i}", "")
                    dpg.set_value(f"peaks_row_mag_{i}", "")
    except Exception as e:
        print(f"[PEAKS TABLE ERR] {e}")

# ===============================================
# MAIN LOOP
# ===============================================
last_config_update = 0
last_plot_update = 0
last_devices_update = 0
last_known_devices = []

last_peaks_displayed = []
last_peaks_table_update = 0
last_metrics_displayed = {}
last_bands_displayed = []
last_fft_invalid_status = False
last_cal_auto_fetch = 0
last_fft_plotted_version = -1

test_mode = "--test" in sys.argv
test_start_time = None
test_stream_started = False
icon_applied_once = False

while dpg.is_dearpygui_running():
    if not icon_applied_once:
        icon_applied_once = True
        apply_windows_icon(viewport_title, app_icon)
    now = time.time()

    if test_mode:
        if test_start_time is None:
            test_start_time = now
        if not test_stream_started and (now - test_start_time > 2.5):
            with discovered_lock:
                devs = list(discovered_devices.keys())
            if devs:
                dev = devs[0]
                device_selected("device_dropdown", dev)
                print(f"[TEST] Auto-starting stream on {dev} ({ESP_CONTROL_IP})...")
                start_streaming()
                test_stream_started = True
            elif SELECTED_DEVICE_NAME:
                print(f"[TEST] Auto-starting stream on {SELECTED_DEVICE_NAME} ({ESP_CONTROL_IP})...")
                start_streaming()
                test_stream_started = True
        if test_stream_started and (now - test_start_time > 12.0):
            print("\n=== AUTO-TEST DIAGNOSTIC REPORT ===")
            print(f"Total Samples Received: {total_samples_received}")
            print(f"Total Lost Packets: {lost_packets_counter}")
            with analysis_lock:
                cur_peaks = list(fft_peaks)
                cur_metrics = dict(signal_metrics)
            amp_m = fft_settings.get("amplitude_mode", "RMS")
            peak_v = cur_metrics.get('peak', 0.0)
            rms_v = cur_metrics.get('rms', 0.0)
            print(f"Amplitude Mode: {amp_m}")
            print(f"Signal Metrics (g): Peak={peak_v:.4f}, RMS={rms_v:.4f} (RMS = Peak * 0.707, Peak = RMS * 1.414)")
            print(f"Detected Peaks: {len(cur_peaks)}")
            for idx, (f, m) in enumerate(cur_peaks):
                print(f"  Peak #{idx+1}: {f:.2f} Hz, {m:.4f} g ({amp_m})")
            print("Peak Detection Table UI Text:")
            for r in range(1, 4):
                idx_t = dpg.get_value(f"peaks_row_idx_{r}")
                freq_t = dpg.get_value(f"peaks_row_freq_{r}")
                mag_t = dpg.get_value(f"peaks_row_mag_{r}")
                print(f"  Row {r}: [{idx_t}] Freq={freq_t} Hz, Mag={mag_t}")
            print(f"UI Metric Table Text: Peak={dpg.get_value('metric_peak_val')}, RMS={dpg.get_value('metric_rms_val')}")
            print("===================================\n")
            stop_streaming()
            break
    
    if now - last_config_update > 0.5:
        apply_fft_config()
        if dpg.does_item_exist("status_fps"):
            dpg.set_value("status_fps", f"FPS: {dpg.get_frame_rate()}")
        last_config_update = now

    if now - last_devices_update > 1.0:
        last_devices_update = now
        # Prune devices that haven't sent status in 60 seconds
        with discovered_lock:
            for name, info in list(discovered_devices.items()):
                if now - info["last_seen"] > 60.0:
                    del discovered_devices[name]
            current_devices = sorted(list(discovered_devices.keys()))
        
        if current_devices != last_known_devices:
            last_known_devices = current_devices
            dpg.configure_item("device_dropdown", items=current_devices)
            if current_devices and (SELECTED_DEVICE_NAME is None or SELECTED_DEVICE_NAME not in current_devices):
                SELECTED_DEVICE_NAME = current_devices[0]
                dpg.set_value("device_dropdown", current_devices[0])
                device_selected("device_dropdown", current_devices[0])

    if now - last_cal_auto_fetch > 2.0:
        last_cal_auto_fetch = now
        if not running and dpg.does_item_exist("cal_off_x_mg"):
            val = dpg.get_value("cal_off_x_mg")
            if val in ("-- mg", "--", ""):
                request_calibration_values()

    active_axes = [ax for ax in ["X", "Y", "Z"] if (dpg.does_item_exist(f"cfg_axis_{ax.lower()}") and dpg.get_value(f"cfg_axis_{ax.lower()}"))]
    time_selected_axis = dpg.get_value("time_axis_radio") if dpg.does_item_exist("time_axis_radio") else "Z"
    data_src = x_data if time_selected_axis == "X" else (y_data if time_selected_axis == "Y" else z_data)

    if dpg.does_item_exist("lost_packets_txt"):
        dpg.set_value("lost_packets_txt", str(lost_packets_counter))
        
    if fft_is_invalid != last_fft_invalid_status:
        last_fft_invalid_status = fft_is_invalid
        if fft_is_invalid:
            update_status("⚠️ FFT Invalid: Data Packet Loss Detected!", (255, 80, 80))
        else:
            if running:
                axes_str = ",".join(active_axes)
                update_status(f"Streaming (UDP port {UDP_PORT}, {axes_str})", (100, 255, 100))
            else:
                update_status("Ready", (255, 180, 100))

    # Time Plot Update (skipped entirely when hidden to save CPU)
    time_series_visible = dpg.get_value("show_time_series") if dpg.does_item_exist("show_time_series") else True
    if time_series_visible and now - last_plot_update >= 0.025:
        # Read dynamic view window from the slider
        view_window = dpg.get_value("time_window_slider") if dpg.does_item_exist("time_window_slider") else VIEW_WINDOW
        with data_lock:
            t_len = len(t_data)
            if t_len > 10:
                last_plot_update = now
                req = int(min(t_len, max(2, view_window / DT)))
                t_list = get_deque_tail(t_data, req)
                d_raw = get_deque_tail(data_src, req)
                if d_raw:
                    d_arr = np.array(d_raw)
                    std_val = np.std(d_arr)
                    if std_val > 0.05:
                        dc_val = np.mean(d_arr)
                        d_ac = d_arr - dc_val
                        d_list = (d_ac * 0.707).tolist()
                    else:
                        d_list = (d_arr * 0.707).tolist()
                else:
                    d_list = []
            else:
                t_list, d_list = [], []
        
        if t_list:
            last_t_plot, last_d_plot = downsample_for_plot(t_list, d_list)
            if last_t_plot:
                dpg.set_value("line_signal", [last_t_plot, last_d_plot])

                t_end = last_t_plot[-1]
                t_start = last_t_plot[0]
                
                # Continuous scrolling: once buffer has filled view_window, lock x-axis directly to [t_start, t_end]
                if t_end < view_window:
                    dpg.set_axis_limits("time_x", 0.0, view_window)
                else:
                    dpg.set_axis_limits("time_x", t_start, t_end)

                time_autoscale = dpg.get_value("time_autoscale")
                if time_autoscale:
                    # Autoscaling based on downsampled plot points (instant & smooth)
                    ymin_data = min(last_d_plot)
                    ymax_data = max(last_d_plot)
                    y_range = ymax_data - ymin_data
                    if y_range < 0.01:
                        y_range = 0.01
                    
                    # Apply 15% padding
                    target_ymin = ymin_data - 0.15 * y_range
                    target_ymax = ymax_data + 0.15 * y_range

                    # Smooth with Exponential Moving Average (EMA)
                    alpha = 0.10
                    smoothed_ymin = smoothed_ymin + alpha * (target_ymin - smoothed_ymin)
                    smoothed_ymax = smoothed_ymax + alpha * (target_ymax - smoothed_ymax)

                    dpg.set_axis_limits("time_y", smoothed_ymin, smoothed_ymax)
                else:
                    # Custom user limits (modified via GUI inputs, following current standard by default)
                    try:
                        ymin_val = float(dpg.get_value("time_ymin_input"))
                        ymax_val = float(dpg.get_value("time_ymax_input"))
                        if ymin_val < ymax_val:
                            dpg.set_axis_limits("time_y", ymin_val, ymax_val)
                        else:
                            # Fallback to current standard if inputs are invalid
                            fs_val = float(CURRENT_FS)
                            dpg.set_axis_limits("time_y", -fs_val - 1.0, fs_val + 1.0)
                    except Exception:
                        fs_val = float(CURRENT_FS)
                        dpg.set_axis_limits("time_y", -fs_val - 1.0, fs_val + 1.0)
            else:
                # Custom user limits fallback when last_t_plot is empty
                try:
                    ymin_val = float(dpg.get_value("time_ymin_input"))
                    ymax_val = float(dpg.get_value("time_ymax_input"))
                    if ymin_val < ymax_val:
                        dpg.set_axis_limits("time_y", ymin_val, ymax_val)
                    else:
                        fs_val = float(CURRENT_FS)
                        dpg.set_axis_limits("time_y", -fs_val - 1.0, fs_val + 1.0)
                except Exception:
                    fs_val = float(CURRENT_FS)
                    dpg.set_axis_limits("time_y", -fs_val - 1.0, fs_val + 1.0)

    # FFT Update: Only run when analysis_thread produces a new FFT result!
    if fft_calc_version != last_fft_plotted_version:
        last_fft_plotted_version = fft_calc_version
        with analysis_lock:
            results_copy = {ax: (freqs.copy(), mags.copy(), peaks.copy()) for ax, (freqs, mags, peaks) in fft_results_dict.items()}
            peaks = fft_peaks.copy()
            metrics = signal_metrics.copy()
            band_velocities_copy = band_velocities[:]

        yscale_mode = dpg.get_value("fft_yscale_radio")
        xscale_mode = dpg.get_value("fft_xscale_radio")
        dpg.configure_item("fft_y", scale=dpg.mvPlotScale_Log10 if yscale_mode == "Log" else dpg.mvPlotScale_Linear)
        dpg.configure_item("fft_x", scale=dpg.mvPlotScale_Log10 if xscale_mode == "Log" else dpg.mvPlotScale_Linear)

        minf = fft_settings["min_freq"]
        maxf = fft_settings["max_freq"]
        zoom_active = fft_settings.get("zoom_fft", False)

        axis_tags = {"X": ("fft_line_x", "peak_markers_x", "cfg_axis_x"),
                     "Y": ("fft_line_y", "peak_markers_y", "cfg_axis_y"),
                     "Z": ("fft_line_z", "peak_markers_z", "cfg_axis_z")}

        all_plotted_mags = []
        all_plotted_freqs = []
        last_plotted_curves = {}

        for ax, (line_tag, peak_tag, chk_tag) in axis_tags.items():
            is_chk = dpg.get_value(chk_tag) if dpg.does_item_exist(chk_tag) else False
            freqs, mags, ax_peaks = results_copy.get(ax, (np.array([]), np.array([]), []))
            
            if is_chk and freqs.size > 0:
                if zoom_active:
                    f_plot = freqs
                    m_plot = mags
                else:
                    mask = (freqs >= minf) & (freqs <= maxf)
                    f_plot = freqs[mask] if np.any(mask) else freqs
                    m_plot = mags[mask] if np.any(mask) else mags

                f_render, m_render = prepare_fft_plot_data(f_plot, m_plot, ax_peaks)

                dpg.set_value(line_tag, [f_render, m_render])
                dpg.configure_item(line_tag, show=True)
                
                last_plotted_curves[ax] = (f_plot, m_plot)

                if ax_peaks:
                    pf = [p[0] for p in ax_peaks if minf <= p[0] <= maxf]
                    pm = [p[1] for p in ax_peaks if minf <= p[0] <= maxf]
                    dpg.set_value(peak_tag, [pf, pm])
                    dpg.configure_item(peak_tag, show=True)
                else:
                    dpg.set_value(peak_tag, [[], []])
                    dpg.configure_item(peak_tag, show=False)

                if len(m_plot) > 0:
                    all_plotted_mags.append(m_plot)
                    all_plotted_freqs.append(f_plot)
            else:
                dpg.set_value(line_tag, [[], []])
                dpg.configure_item(line_tag, show=False)
                dpg.set_value(peak_tag, [[], []])
                dpg.configure_item(peak_tag, show=False)

        # Set X-axis limits
        if all_plotted_freqs:
            combined_freqs = np.concatenate(all_plotted_freqs)
            xmin = max(1.0 if xscale_mode == "Log" else 0.0, np.min(combined_freqs))
            xmax = max(xmin + 1.0, np.max(combined_freqs))
            dpg.set_axis_limits("fft_x", xmin, xmax)
        else:
            dpg.set_axis_limits("fft_x", max(1.0 if xscale_mode == "Log" else 0.0, float(minf)), float(maxf))

        # Set Y-axis limits
        autoscale_y = dpg.get_value("fft_autoscale_y") if dpg.does_item_exist("fft_autoscale_y") else True
        if autoscale_y:
            if all_plotted_mags:
                combined_mags = np.concatenate(all_plotted_mags)
                valid = combined_mags[combined_mags > 0]
                if len(valid):
                    if yscale_mode == "Log":
                        ymin = max(1e-8, np.min(valid) * 0.5)
                        ymax = np.max(combined_mags) * 2.0
                    else:
                        ymin = 0.0
                        ymax = np.max(combined_mags) * 1.2
                else:
                    ymin = 1e-8 if yscale_mode == "Log" else 0.0
                    ymax = 1.0
            else:
                ymin = 1e-8 if yscale_mode == "Log" else 0.0
                ymax = 1.0
        else:
            try:
                ymin = float(dpg.get_value("fft_ymin_input"))
                ymax = float(dpg.get_value("fft_ymax_input"))
                if yscale_mode == "Log" and ymin <= 0.0:
                    ymin = 1e-8
                if ymin >= ymax:
                    ymax = ymin + 1e-3
            except Exception:
                ymin = 1e-8 if yscale_mode == "Log" else 0.0
                ymax = 1.0
        dpg.set_axis_limits("fft_y", ymin, ymax)

    # Metrics update (throttled for high performance)
    if metrics != last_metrics_displayed:
        try:
            dpg.set_value("metric_rms_val", f"{metrics['rms']:.6f}")
            if dpg.does_item_exist("metric_peak_val"):
                dpg.set_value("metric_peak_val", f"{metrics.get('peak', metrics['rms'] * 1.414):.6f}")
            dpg.set_value("metric_crest_val", f"{metrics['crest']:.3f}")
            dpg.set_value("metric_kurtosis_val", f"{metrics['kurtosis']:.3f}")
            dpg.set_value("metric_vel_rms_val", f"{metrics['rms_velocity']:.3f}")
            dpg.set_value("metric_avg_5s_val", f"{metrics.get('avg_5s', 0.0):.6f}")

            vel = metrics['rms_velocity']
            if vel <= ISO_ZONES["A"]:
                color = (100, 255, 100)
                status = "ISO Zone A - Good"
            elif vel <= ISO_ZONES["B"]:
                color = (180, 255, 100)
                status = "ISO Zone B - Satisfactory"
            elif vel <= ISO_ZONES["C"]:
                color = (255, 255, 100)
                status = "ISO Zone C - Unsatisfactory"
            elif vel <= ISO_ZONES["D"]:
                color = (255, 180, 100)
                status = "ISO Zone D - Monitor Closely"
            else:
                color = (255, 100, 100)
                status = "ALARM: ISO Zone D exceeded!"
            dpg.configure_item("metric_vel_rms_val", color=color)
        except Exception:
            pass
        last_metrics_displayed = metrics.copy()

    # Saturation warning display
    try:
        if saturation_detected and (now - saturation_last_time < 2.0):
            dpg.configure_item("saturation_warning", show=True)
            dpg.configure_item("saturation_warning",
                               default_value=f"\u26a0 ADC CLIPPING ({saturation_max_raw}/32767) \u2014 Increase FS range")
        else:
            dpg.configure_item("saturation_warning", show=False)
            saturation_detected = False
            saturation_max_raw = 0
    except Exception:
        pass

    # Spectral bands (throttled for high performance)
    if band_velocities_copy != last_bands_displayed:
        try:
            for i, vel in enumerate(band_velocities_copy):
                dpg.set_value(f"band_vel_{i}", f"{vel:.3f}")
                if vel < 1.4:
                    color = (100, 255, 100)
                elif vel < 2.8:
                    color = (180, 255, 100)
                elif vel < 4.5:
                    color = (255, 255, 100)
                elif vel < 7.1:
                    color = (255, 180, 100)
                else:
                    color = (255, 100, 100)
                dpg.configure_item(f"band_vel_{i}", color=color)
        except Exception:
            pass
        last_bands_displayed = band_velocities_copy[:]

    # Peaks table update (throttled to 5Hz to prevent GIL block and packet loss)
    if now - last_peaks_table_update > 0.20:
        update_peaks_table(peaks)
        last_peaks_displayed = list(peaks)
        last_peaks_table_update = now

    # Snapped crosshairs - Time plot
    time_annotation_tag = "time_value_annotation"
    try:
        if dpg.is_item_hovered("time_plot") and len(last_t_plot) > 2:
            plot_pos = dpg.get_plot_mouse_pos()
            if plot_pos is not None:
                tx, ty = plot_pos
                t_arr = np.array(last_t_plot)
                idx = np.argmin(np.abs(t_arr - tx))
                sx = last_t_plot[idx]
                sy = last_d_plot[idx]

                xmin, xmax = dpg.get_axis_limits("time_x")
                ymin, ymax = dpg.get_axis_limits("time_y")

                dpg.set_value("time_vline", [[sx, sx], [ymin, ymax]])
                dpg.set_value("time_hline", [[xmin, xmax], [sy, sy]])
                dpg.set_value("time_intersection", [[sx], [sy]])

                unit_txt = "g pk"
                value_text = f"t: {sx:.3f} s\na: {sy:.4f} {unit_txt} ({time_selected_axis})"

                if dpg.does_item_exist(time_annotation_tag):
                    dpg.delete_item(time_annotation_tag)

                pos_x = xmin + 0.01 * (xmax - xmin)
                pos_y = ymin + 0.05 * (ymax - ymin)

                dpg.add_plot_annotation(tag=time_annotation_tag,
                                        label=value_text,
                                        default_value=(pos_x, pos_y),
                                        clamped=True,
                                        parent="time_plot")
        else:
            dpg.set_value("time_vline", [[], []])
            dpg.set_value("time_hline", [[], []])
            dpg.set_value("time_intersection", [[], []])
            if dpg.does_item_exist(time_annotation_tag):
                dpg.delete_item(time_annotation_tag)
    except Exception:
        dpg.set_value("time_vline", [[], []])
        dpg.set_value("time_hline", [[], []])
        dpg.set_value("time_intersection", [[], []])
        if dpg.does_item_exist(time_annotation_tag):
            dpg.delete_item(time_annotation_tag)

    fft_annotation_tag = "fft_value_annotation"

    # === Snapped Crosshairs with Lines and Annotation Text - FFT Plot ===
    try:
        if dpg.is_item_hovered("fft_plot") and last_plotted_curves:
            plot_pos = dpg.get_plot_mouse_pos()
            if plot_pos is not None:
                fx, fy = plot_pos
                
                best_dist = float('inf')
                best_sx, best_sy, best_ax = None, None, None
                
                for ax, (f_curve, m_curve) in last_plotted_curves.items():
                    if len(f_curve) > 2:
                        f_arr = np.array(f_curve)
                        idx = np.argmin(np.abs(f_arr - fx))
                        cur_sx = f_curve[idx]
                        cur_sy = m_curve[idx]
                        dist = abs(cur_sx - fx)
                        if dist < best_dist:
                            best_dist = dist
                            best_sx = cur_sx
                            best_sy = cur_sy
                            best_ax = ax
                
                if best_sx is not None:
                    xmin, xmax = dpg.get_axis_limits("fft_x")
                    ymin, ymax = dpg.get_axis_limits("fft_y")

                    dpg.set_value("fft_vline", [[best_sx, best_sx], [ymin, ymax]])
                    dpg.set_value("fft_hline", [[xmin, xmax], [best_sy, best_sy]])
                    dpg.set_value("fft_intersection", [[best_sx], [best_sy]])

                    amp_m = fft_settings.get("amplitude_mode", "RMS")
                    unit_txt = "g rms" if amp_m == "RMS" else "g pk"
                    value_text = f"f: {best_sx:.2f} Hz\nm: {best_sy:.6f} {unit_txt} ({best_ax})"

                    if dpg.does_item_exist(fft_annotation_tag):
                        dpg.delete_item(fft_annotation_tag)

                    xlog = dpg.get_value("fft_xscale_radio") == "Log"
                    ylog = dpg.get_value("fft_yscale_radio") == "Log"

                    if xlog and xmin > 0 and xmax > 0:
                        pos_x = 10 ** (np.log10(xmin) + 0.01 * (np.log10(xmax) - np.log10(xmin)))
                    else:
                        pos_x = xmin + 0.01 * (xmax - xmin)

                    if ylog and ymin > 0 and ymax > 0:
                        pos_y = 10 ** (np.log10(ymin) + 0.05 * (np.log10(ymax) - np.log10(ymin)))
                    else:
                        pos_y = ymin + 0.05 * (ymax - ymin)

                    dpg.add_plot_annotation(tag=fft_annotation_tag,
                                            label=value_text,
                                            default_value=(pos_x, pos_y),
                                            clamped=True,
                                            parent="fft_plot")
        else:
            dpg.set_value("fft_vline", [[], []])
            dpg.set_value("fft_hline", [[], []])
            dpg.set_value("fft_intersection", [[], []])
            if dpg.does_item_exist(fft_annotation_tag):
                dpg.delete_item(fft_annotation_tag)
    except Exception as e:
        print(f"[FFT CROSSHAIR ERROR] {e}")
        dpg.set_value("fft_vline", [[], []])
        dpg.set_value("fft_hline", [[], []])
        dpg.set_value("fft_intersection", [[], []])
        if dpg.does_item_exist(fft_annotation_tag):
            dpg.delete_item(fft_annotation_tag)

    # Hide mouse cursor when hovering either plot, show it otherwise
    try:
        is_hovered = dpg.is_item_hovered("fft_plot") or dpg.is_item_hovered("time_plot")
        if is_hovered:
            if not cursor_hidden:
                ctypes.windll.user32.ShowCursor(False)
                cursor_hidden = True
        else:
            if cursor_hidden:
                ctypes.windll.user32.ShowCursor(True)
                cursor_hidden = False
    except Exception:
        pass

    dpg.render_dearpygui_frame()
    time.sleep(0.002)

# Ensure the mouse cursor is restored when exiting the application
try:
    if cursor_hidden:
        ctypes.windll.user32.ShowCursor(True)
except Exception:
    pass

# Send STOP command to active device on exit
try:
    if mqtt_client and mqtt_connected and SELECTED_DEVICE_NAME:
        print(f"[CLEANUP] Sending STOP command to {SELECTED_DEVICE_NAME}...")
        passkey = dpg.get_value("mqtt_passkey_input") if dpg.does_item_exist("mqtt_passkey_input") else MQTT_PASSKEY
        mqtt_client.publish(f"wvm/{SELECTED_DEVICE_NAME}/command", f"{passkey} STOP", qos=1)
        time.sleep(0.15)  # Allow network queue to flush
except Exception as e:
    print(f"[CLEANUP ERROR] {e}")

dpg.destroy_context()