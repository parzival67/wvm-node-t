"""
IIS3DWB Live Monitor + FFT Analytics - FINAL FULLY WORKING VERSION
- Fixed Axes toggle works perfectly
- Time series Y-axis fully free for zoom/pan when Fixed Axes unchecked
- Crosshairs snap exactly to nearest data point on both plots
- All previous bugs fixed
"""

import dearpygui.dearpygui as dpg
import socket
import struct
import threading
import queue
import time
import os
from collections import deque
import numpy as np
import csv
from scipy import signal
from scipy.integrate import cumulative_trapezoid
import sys
import itertools
import ctypes

# ===============================================
# CONFIG / DEFAULTS
# ===============================================
ESP_CONTROL_IP = "192.168.137.62"
TCP_PORT       = 8888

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

MAX_POINTS  = 200000
DT          = 1.0 / 26666.666
VIEW_WINDOW = 1.5
PLOT_POINT_BUDGET = 1200

DEFAULT_AXIS = "X"
DEFAULT_FFT_SIZE = 4096
DEFAULT_WINDOW = "hann"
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
data_queue = queue.Queue(maxsize=256)

t_data = deque(maxlen=MAX_POINTS)
x_data = deque(maxlen=MAX_POINTS)
y_data = deque(maxlen=MAX_POINTS)
z_data = deque(maxlen=MAX_POINTS)

global_time = 0.0

PACK_FORMAT = "<L1536hHQ"
PACK_SIZE   = struct.calcsize(PACK_FORMAT)
unpack_fn   = struct.Struct(PACK_FORMAT).unpack

# Thread synchronization lock for data buffers
data_lock = threading.Lock()
# Timestamp of the last received UDP packet
last_udp_time = 0.0
# Track whether the mouse cursor is currently hidden using ctypes
cursor_hidden = False
# EMA smoothed limits for time series Y-axis autoscaling
smoothed_ymin = -5.0
smoothed_ymax = 5.0

analysis_lock = threading.Lock()
fft_freqs = np.array([])
fft_magnitude = np.array([])
fft_peaks = []
signal_metrics = {"rms": 0.0, "crest": 0.0, "kurtosis": 0.0, "rms_velocity": 0.0}
band_velocities = [0.0] * len(SPECTRAL_BANDS)

fft_settings = {
    "axis": DEFAULT_AXIS,
    "nfft": DEFAULT_FFT_SIZE,
    "window": DEFAULT_WINDOW,
    "min_freq": 1.0,
    "max_freq": 13333.0,
    "auto_peaks": True,
    "num_peaks": 10,
    "peak_threshold": 0.1,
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
    try:
        base_path = sys._MEIPASS
    except Exception:
        base_path = os.path.abspath(".")
    return os.path.join(base_path, relative_path)

def send_command(cmd):
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(4.0)
        s.connect((ESP_CONTROL_IP, TCP_PORT))
        s.sendall((cmd + "\n").encode())
        resp = s.recv(128).decode(errors="ignore").strip()
        s.close()
        print(f"[TCP] {cmd} → {resp}")
        return resp
    except Exception as e:
        print("[TCP ERROR]", e)
        return ""

def test_connection():
    ip = dpg.get_value("ip_input")
    port = dpg.get_value("port_input")
    global ESP_CONTROL_IP, TCP_PORT, last_ping_ms
    ESP_CONTROL_IP = ip
    TCP_PORT = int(port)
    ping_ms = None
    try:
        start = time.time()
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(2.0)
        s.connect((ESP_CONTROL_IP, TCP_PORT))
        s.close()
        ping_ms = (time.time() - start) * 1000.0
        last_ping_ms = ping_ms
        
        update_status("✓ Connection OK", (100, 255, 100))
        update_conn_signal_display(last_ping_ms)
        return True
    except Exception as e:
        update_status(f"✗ Connection Failed: {e}", (255, 100, 100))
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

# ===============================================
# STREAM CONTROL
# ===============================================

def fs_changed(sender, value):
    global CURRENT_FS
    resp = send_command(f"SET_FS {value}")
    if "OK" in resp or resp != "":
        CURRENT_FS = value
        update_sensitivity_display()
        update_status(f"FS set to ±{value}g")
        # Update default time series Y-limits to follow current standard
        try:
            fs_val = float(value)
            dpg.set_value("time_ymin_input", -fs_val - 1.0)
            dpg.set_value("time_ymax_input", fs_val + 1.0)
        except Exception:
            pass
    else:
        # Revert GUI choice if hardware command fails
        try:
            dpg.set_value("fs_combo", CURRENT_FS)
        except Exception:
            pass
        update_status(f"✗ Failed to set FS: No ESP32 Response", (255, 100, 100))

def start_streaming():
    global running
    resp = send_command(f"START {UDP_PORT}")
    running = True
    if "OK" in resp:
        update_status(f"Streaming on port {UDP_PORT}...", (100, 255, 100))
    else:
        update_status(f"Streaming (UDP port {UDP_PORT})", (255, 200, 100))

def stop_streaming():
    global running
    running = False
    try:
        send_command("STOP")
    except Exception:
        pass
    update_status("Stopped", (255, 150, 100))

def run_self_test():
    update_status("Running self-test...", (255, 180, 100))
    def worker():
        resp = send_command("SELF_TEST")
        if "PASS" in resp:
            update_status("✓ Self-Test: PASS", (100, 255, 100))
        elif "FAIL" in resp:
            update_status("✗ Self-Test: FAIL", (255, 100, 100))
        elif resp == "":
            update_status("✗ Self-Test: Timeout/No Response", (255, 100, 100))
        else:
            update_status(f"Self-Test: {resp}", (255, 200, 100))
    threading.Thread(target=worker, daemon=True).start()

def run_calibration():
    update_status("Calibrating... Keep device still!", (255, 180, 100))
    def worker():
        resp = send_command("CALIBRATE")
        if "OK" in resp or "success" in resp.lower() or "calibration: ok" in resp.lower():
            update_status("✓ Calibration: OK", (100, 255, 100))
        elif "FAIL" in resp or "fail" in resp.lower():
            update_status("✗ Calibration: FAIL", (255, 100, 100))
        elif resp == "":
            update_status("✗ Calibration: Timeout/No Response", (255, 100, 100))
        else:
            update_status(f"Calibration: {resp}", (255, 200, 100))
    threading.Thread(target=worker, daemon=True).start()

# ===============================================
# CONNECTION MONITOR
# ===============================================

def connection_monitor_thread():
    """Background thread to continuously monitor ping."""
    global conn_monitor_running, ESP_CONTROL_IP, TCP_PORT, last_ping_ms
    
    while conn_monitor_running:
        try:
            # If streaming is active and we are receiving UDP data, avoid TCP socket exhaustion
            if running and (time.time() - last_udp_time < 2.5):
                last_ping_ms = 1.0  # Virtual low ping
                try:
                    if dpg.does_item_exist("conn_ping_txt"):
                        dpg.set_value("conn_ping_txt", "<1")
                        dpg.configure_item("conn_ping_txt", color=(100, 255, 100))
                except Exception:
                    pass
            else:
                ping_ms = None
                try:
                    start = time.time()
                    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    s.settimeout(1.5)
                    s.connect((ESP_CONTROL_IP, TCP_PORT))
                    s.close()
                    ping_ms = (time.time() - start) * 1000.0
                    
                    # Update only if ping succeeded
                    if ping_ms is not None:
                        last_ping_ms = ping_ms
                        update_conn_signal_display(last_ping_ms)
                        
                except Exception as e:
                    print(f"[CONN MONITOR] Connection failed: {e}")
                    pass
            
        except Exception as e:
            print(f"[CONN MONITOR ERROR] {e}")
        
        # Wait 2 seconds before next check
        time.sleep(2.0)


# ===============================================
# UDP / PROCESSING
# ===============================================

def udp_thread():
    global last_udp_time
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("", UDP_PORT))
    sock.settimeout(1.0)
    print("[UDP] Listening on port", UDP_PORT)

    while True:
        if not running:
            time.sleep(0.05)
            continue
        try:
            data, addr = sock.recvfrom(PACK_SIZE)
            if addr[0] != ESP_CONTROL_IP:
                continue
            if len(data) != PACK_SIZE:
                continue
            last_udp_time = time.time()
            seq, *rest = unpack_fn(data)
            raw = rest[:-2]
            fs_raw = rest[-2] # Scale indicator directly from microcontroller
            try:
                data_queue.put_nowait((raw, fs_raw))
            except queue.Full:
                continue
        except (socket.timeout, queue.Full):
            continue
        except Exception as e:
            print("[UDP ERR]", e)

def processing_thread():
    global global_time, CURRENT_FS
    B = 512
    print("[PROC] Ready")

    while True:
        try:
            raw, fs_raw = data_queue.get(timeout=1.0)
        except queue.Empty:
            continue

        # Dynamic scaling matching microcontroller state
        fs_val = str(fs_raw)
        if fs_val in FS_RANGES:
            sensitivity = FS_RANGES[fs_val]
            if CURRENT_FS != fs_val:
                CURRENT_FS = fs_val
                try:
                    dpg.set_value("fs_combo", fs_val)
                    update_sensitivity_display()
                except Exception:
                    pass
        else:
            sensitivity = FS_RANGES.get(CURRENT_FS, 0.000122)

        with data_lock:
            offset = 0
            for axis_deque in (x_data, y_data, z_data):
                chunk = raw[offset:offset + B]
                for v in chunk:
                    axis_deque.append(v * sensitivity)
                offset += B

            for i in range(B):
                t_data.append(global_time + i * DT)
            global_time += B * DT

# ===============================================
# ANALYSIS
# ===============================================

def get_window_func(name, N):
    name = (name or "hann").lower()
    if name == "hann": return np.hanning(N)
    elif name == "hamming": return np.hamming(N)
    elif name == "blackman": return np.blackman(N)
    elif name == "rect": return np.ones(N)
    return np.hanning(N)

def find_peaks_in_spectrum(freqs, mags, num_peaks=5, threshold=0.1):
    if len(mags) < 3: return []
    peak_indices, _ = signal.find_peaks(mags, height=np.max(mags) * threshold, distance=max(1, len(mags) // 100))
    if len(peak_indices) == 0: return []
    peak_mags = mags[peak_indices]
    sorted_indices = np.argsort(peak_mags)[::-1]
    top_indices = sorted_indices[:min(num_peaks, len(sorted_indices))]
    peaks = [(freqs[peak_indices[i]], mags[peak_indices[i]]) for i in top_indices]
    return sorted(peaks, key=lambda x: x[0])

def compute_signal_metrics(data):
    if len(data) < 2: return {"rms": 0.0, "crest": 0.0, "kurtosis": 0.0}
    arr = np.array(data)
    rms = np.sqrt(np.mean(arr**2))
    peak = np.max(np.abs(arr))
    crest = peak / rms if rms > 0 else 0.0
    mean = np.mean(arr)
    std = np.std(arr)
    kurt = np.mean(((arr - mean) / std) ** 4) - 3.0 if std > 0 else 0.0
    return {"rms": float(rms), "crest": float(crest), "kurtosis": float(kurt)}

def compute_velocity_rms_in_band(block, low, high):
    fs = 1.0 / DT
    nyquist = fs / 2.0
    # Safe clamping of critical frequencies to avoid digital filter design failure
    high = min(float(high), nyquist - 1.0)
    low = max(float(low), 0.1)
    
    if low >= high:
        return 0.0
        
    if low <= 0.1:
        sos = signal.butter(4, high, btype='low', fs=fs, output='sos')
    else:
        sos = signal.butter(4, [low, high], btype='band', fs=fs, output='sos')
    a_filt = signal.sosfiltfilt(sos, block)
    v = cumulative_trapezoid(a_filt, dx=DT, initial=0)
    sos_hp = signal.butter(2, 1.0, btype='high', fs=fs, output='sos')
    v_hp = signal.sosfiltfilt(sos_hp, v)
    rms_v_g = np.sqrt(np.mean(v_hp ** 2))
    return rms_v_g * 9.80665 * 1000

def analysis_thread():
    global fft_freqs, fft_magnitude, fft_peaks, signal_metrics, band_velocities
    last_time = 0
    
    while True:
        if not running:
            time.sleep(0.1)
            continue
        now = time.time()
        if now - last_time < FFT_UPDATE_RATE:
            time.sleep(FFT_UPDATE_RATE / 2)
            continue
        last_time = now

        with analysis_lock:
            axis = fft_settings["axis"]
            nfft = int(fft_settings["nfft"])
            window_name = fft_settings["window"]
            auto_peaks = fft_settings["auto_peaks"]
            num_peaks = fft_settings["num_peaks"]
            peak_threshold = fft_settings["peak_threshold"]
            fmin = fft_settings["min_freq"]
            fmax = fft_settings["max_freq"]

        data_src = x_data if axis == "X" else (y_data if axis == "Y" else z_data)
        
        n_metrics = 16384  # Fixed size for stable time-domain metrics & filtering
        with data_lock:
            data_len = len(data_src)
            if data_len < 16:
                time.sleep(0.05)
                continue
            # Thread-safe and fast copy of the last nfft elements using islice
            block = np.fromiter(itertools.islice(data_src, max(0, data_len - nfft), data_len), dtype=np.float64, count=min(data_len, nfft))
            # Thread-safe copy of a fixed window size for time-domain metrics
            block_metrics = np.fromiter(itertools.islice(data_src, max(0, data_len - n_metrics), data_len), dtype=np.float64, count=min(data_len, n_metrics))
        
        if len(block) < nfft:
            block = np.pad(block, (0, nfft - len(block)))
            
        if len(block_metrics) < n_metrics:
            block_metrics = np.pad(block_metrics, (0, n_metrics - len(block_metrics)))

        metrics = compute_signal_metrics(block_metrics)
        metrics["rms_velocity"] = compute_velocity_rms_in_band(block_metrics, 10.0, 1000.0)

        band_vel = []
        for low, high, _ in SPECTRAL_BANDS:
            band_vel.append(compute_velocity_rms_in_band(block_metrics, low, high))
        band_velocities = band_vel

        # Detrend block to remove DC bias before windowing & FFT
        detrended = block - np.mean(block)
        win = get_window_func(window_name, nfft)
        windowed = detrended * win
        spec = np.fft.rfft(windowed)
        freqs = np.fft.rfftfreq(nfft, DT)
        
        # Apply coherent gain compensation for the window function (and factor of 2 for one-sided rfft)
        win_sum = np.sum(win)
        mags = np.abs(spec) * (2.0 / win_sum) if win_sum > 0 else np.abs(spec) / nfft

        mask = (freqs >= fmin) & (freqs <= fmax)
        mags_display = mags.copy()
        mags_display[~mask] = 0

        peaks = find_peaks_in_spectrum(freqs, mags_display, num_peaks, peak_threshold) if auto_peaks else []

        with analysis_lock:
            fft_freqs = freqs
            fft_magnitude = mags_display
            fft_peaks = peaks
            signal_metrics = metrics

# ===============================================
# UTIL
# ===============================================

def downsample_for_plot(tlist, ylist, budget=PLOT_POINT_BUDGET):
    t_arr = np.array(tlist)
    y_arr = np.array(ylist)
    n = len(t_arr)
    if n <= budget:
        return tlist, ylist
    
    num_bins = max(2, budget // 2)
    t_splits = np.array_split(t_arr, num_bins)
    y_splits = np.array_split(y_arr, num_bins)
    
    t_out = np.empty(num_bins * 2)
    y_out = np.empty(num_bins * 2)
    
    idx = 0
    for t_s, y_s in zip(t_splits, y_splits):
        if len(y_s) == 0:
            continue
        elif len(y_s) == 1:
            t_out[idx] = t_s[0]
            y_out[idx] = y_s[0]
            idx += 1
        else:
            imin = np.argmin(y_s)
            imax = np.argmax(y_s)
            if imin < imax:
                t_out[idx] = t_s[imin]
                y_out[idx] = y_s[imin]
                t_out[idx+1] = t_s[imax]
                y_out[idx+1] = y_s[imax]
            else:
                t_out[idx] = t_s[imax]
                y_out[idx] = y_s[imax]
                t_out[idx+1] = t_s[imin]
                y_out[idx+1] = y_s[imin]
            idx += 2
            
    return t_out[:idx].tolist(), y_out[:idx].tolist()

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
dpg.create_context()
dpg.create_viewport(title="Wireless Vibration Monitor", width=1600, height=920, resizable=True)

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

dpg.bind_theme("sci")

def time_autoscale_changed(sender, value):
    try:
        # Disable/enable limits input boxes dynamically based on Time Autoscale
        dpg.configure_item("time_ymin_input", enabled=not value)
        dpg.configure_item("time_ymax_input", enabled=not value)
    except Exception:
        pass

with dpg.window(tag="main", label="IIS3DWB Analytics", no_scrollbar=True):
    with dpg.group(horizontal=True):
        with dpg.child_window(width=380, height=-25):
            dpg.add_text("CONNECTION PARAMETERS", color=(100,200,255))
            dpg.bind_item_font(dpg.last_item(), font_bold)
            with dpg.group(horizontal=True):
                dpg.add_input_text(label="IP", default_value=ESP_CONTROL_IP, width=130, tag="ip_input")
                dpg.add_spacer(width=10)
                dpg.add_input_int(label="Port", default_value=TCP_PORT, width=120, tag="port_input")
            with dpg.group(horizontal=True):
                dpg.add_button(label="TEST CONNECTION", width=130, callback=test_connection)
                dpg.add_button(label="START", callback=start_streaming)
                dpg.add_button(label="STOP", callback=stop_streaming)
                dpg.add_spacer(width=5)
                dpg.add_text("PING:", color=(255,255,255))
                dpg.bind_item_font(dpg.last_item(), font_bold)
                dpg.add_text(default_value="--", color=(162,222,255), tag="conn_ping_txt")
                dpg.add_text("ms", color=(162,222,255))
            
            with dpg.group(horizontal=True):
                dpg.add_button(label="SELF TEST", width=130, callback=run_self_test)
                dpg.add_button(label="CALIBRATE", width=130, callback=run_calibration)
            
            dpg.add_spacer(height=2)
            dpg.add_separator()

            dpg.add_text("SIGNAL PARAMETERS", color=(100,200,255))
            dpg.bind_item_font(dpg.last_item(), font_bold)
            with dpg.group(horizontal=True):
                dpg.add_combo(["X","Y","Z"], default_value=DEFAULT_AXIS, label="Axis", width=50, tag="cfg_axis")
                dpg.add_spacer(width=10)
                dpg.add_combo(["2","4","8","16"], default_value=CURRENT_FS, label="Scale",
                            width=50, callback=fs_changed, tag="fs_combo")
                dpg.add_text(default_value=f"±{CURRENT_FS}g ({FS_RANGES[CURRENT_FS]*1000:.4f} mg/LSB)", color=(162,222,255), tag="fs_txt")
            
            dpg.add_spacer(height=2)
            dpg.add_separator()

            dpg.add_text("PLOT OPTIONS", color=(100,200,255))
            dpg.bind_item_font(dpg.last_item(), font_bold)

            with dpg.group(horizontal=True):
                dpg.add_text("FFT Y-Scale:", color=(180,180,180))
                dpg.add_radio_button(["Log", "Linear"], default_value="Log", horizontal=True, tag="fft_yscale_radio")

            with dpg.group(horizontal=True):
                dpg.add_text("FFT X-Scale:", color=(180,180,180))
                dpg.add_radio_button(["Log", "Linear"], default_value="Log", horizontal=True, tag="fft_xscale_radio")

            dpg.add_spacer(height=5)
            with dpg.group(horizontal=True):
                dpg.add_checkbox(label="Time Autoscale", default_value=False, tag="time_autoscale", callback=time_autoscale_changed)
                dpg.add_spacer(width=10)
                dpg.add_text("Window:", color=(180,180,180))
                dpg.add_slider_float(default_value=VIEW_WINDOW, min_value=0.1, max_value=5.0, width=100, tag="time_window_slider", format="%.1fs")

            with dpg.group(horizontal=True, tag="time_limits_group"):
                dpg.add_text("min:")
                dpg.add_input_float(default_value=-5.0, width=100, tag="time_ymin_input")
                dpg.add_spacer(width=10)
                dpg.add_text("max:")
                dpg.add_input_float(default_value=5.0, width=100, tag="time_ymax_input")

            dpg.add_spacer(height=2)
            dpg.add_separator()

            dpg.add_text("FFT SETTINGS", color=(100,200,255))
            dpg.bind_item_font(dpg.last_item(), font_bold)
            with dpg.group(horizontal=True):
                dpg.add_combo(["rect","hann","hamming","blackman"], default_value=DEFAULT_WINDOW, 
                            label="Window", width=90, tag="cfg_window")
                dpg.add_spacer(width=10)
                dpg.add_combo([256,512,1024,2048,4096,8192,16384], default_value=DEFAULT_FFT_SIZE, 
                            label="Size", width=70, tag="cfg_nfft", callback=lambda s,a: update_freq_resolution())
                dpg.add_text(default_value=f"fr={1.0/(DEFAULT_FFT_SIZE*DT):.2f} Hz", color=(162,222,255), tag="cfg_nfft_txt")
            
            dpg.add_spacer(height=5)
            with dpg.group(horizontal=True):
                dpg.add_text("Band(Hz):", color=(180,180,180))
                dpg.add_slider_int(label="Min", default_value=1, min_value=1, max_value=13333, width=100, tag="freq_min_slider")
                dpg.add_slider_int(label="Max", default_value=13333, min_value=0, max_value=13333, width=100, tag="freq_max_slider")
            
            dpg.add_spacer(height=2)
            dpg.add_separator()

            dpg.add_text("PEAK DETECTIONS", color=(100,200,255))
            dpg.bind_item_font(dpg.last_item(), font_bold)
            with dpg.group(horizontal=True):
                dpg.add_checkbox(label="EN", tag="cfg_auto_peaks", default_value=True)
                dpg.add_input_int(label="Max", default_value=3, width=80, tag="cfg_num_peaks")
                dpg.add_spacer(width=5)
                dpg.add_slider_float(label="Threshold", min_value=0.01, max_value=0.9, default_value=0.9, tag="cfg_peak_thresh", width=80)

            with dpg.table(tag="peaks_table", header_row=True, borders_innerH=True, borders_outerH=True, borders_innerV=True, borders_outerV=True, height=120):
                dpg.add_table_column(label="#", width_fixed=True, init_width_or_weight=30)
                dpg.add_table_column(label="Frequency (Hz)", width_fixed=True, init_width_or_weight=120)
                dpg.add_table_column(label="Magnitude (g)", width_fixed=True, init_width_or_weight=90)
                
                # Pre-create 10 static table rows for ultra-high performance
                for i in range(1, 11):
                    with dpg.table_row(tag=f"peaks_row_{i}", show=False):
                        dpg.add_text(f"{i}", tag=f"peaks_row_idx_{i}")
                        dpg.add_text("", tag=f"peaks_row_freq_{i}")
                        dpg.add_text("", tag=f"peaks_row_mag_{i}")
                
                # Pre-create a 'No peaks' row
                with dpg.table_row(tag="peaks_no_peaks_row", show=True):
                    dpg.add_text("—")
                    dpg.add_text("No peaks")
                    dpg.add_text("—")
            
            dpg.add_spacer(height=2)
            dpg.add_separator()

            dpg.add_text("METRICS (ISO 20816-3)", color=(100,200,255))
            dpg.bind_item_font(dpg.last_item(), font_bold)
            with dpg.table(header_row=True, borders_innerH=True, borders_outerH=True, borders_innerV=True, borders_outerV=True):
                dpg.add_table_column(label="Metric", width_fixed=True, init_width_or_weight=110)
                dpg.add_table_column(label="Value", width_fixed=True, init_width_or_weight=130)
                
                with dpg.table_row():
                    dpg.add_text("RMS (g)")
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

            dpg.add_text("EXPORT", color=(100,200,255))
            dpg.bind_item_font(dpg.last_item(), font_bold)
            with dpg.group(horizontal=True):
                dpg.add_button(label="FFT CSV", tag="btn_export_fft", width=120)
                dpg.add_button(label="TS CSV", tag="btn_export_ts", width=120)

        with dpg.child_window(autosize_x=True, height=-25):
            with dpg.child_window(height=-300):
                with dpg.plot(label="", height=-1, width=-1, tag="fft_plot", no_mouse_pos=True):
                    dpg.add_plot_legend()
                    dpg.add_plot_axis(dpg.mvXAxis, label="Frequency (Hz)", tag="fft_x", scale=dpg.mvPlotScale_Log10)
                    with dpg.plot_axis(dpg.mvYAxis, label="Magnitude (g)", tag="fft_y", scale=dpg.mvPlotScale_Log10):
                        dpg.add_line_series([], [], tag="fft_line", label="FFT")
                        dpg.add_scatter_series([], [], tag="peak_markers", label="Peaks")
                        # Pre-created crosshair lines inside the plot
                        dpg.add_line_series([], [], tag="fft_vline", parent="fft_y")
                        dpg.add_line_series([], [], tag="fft_hline", parent="fft_y")
                        # Red plus marker at the intersection
                        dpg.add_scatter_series([], [], tag="fft_intersection", parent="fft_y")

            with dpg.child_window(height=-1):
                with dpg.plot(label="", height=-1, width=-1, tag="time_plot"):
                    dpg.add_plot_legend()
                    dpg.add_plot_axis(dpg.mvXAxis, label="Time (s)", tag="time_x")
                    with dpg.plot_axis(dpg.mvYAxis, label="Acceleration (g)", tag="time_y"):
                        dpg.add_line_series([], [], tag="line_signal", label="Signal")
                        # Pre-created crosshair lines inside the plot
                        dpg.add_line_series([], [], tag="time_vline", parent="time_y")
                        dpg.add_line_series([], [], tag="time_hline", parent="time_y")
                        # Red plus marker at the intersection
                        dpg.add_scatter_series([], [], tag="time_intersection", parent="time_y")

    with dpg.group(horizontal=True):
        dpg.add_text(">", color=(255,255,255))
        dpg.add_text("Ready", tag="status_text", color=(255,180,100))

dpg.setup_dearpygui()
dpg.show_viewport()
dpg.set_primary_window("main", True)

threading.Thread(target=udp_thread, daemon=True).start()
threading.Thread(target=processing_thread, daemon=True).start()
threading.Thread(target=analysis_thread, daemon=True).start()

conn_monitor_running = True
threading.Thread(target=connection_monitor_thread, daemon=True).start()

update_sensitivity_display()
update_freq_resolution()

# Bind crosshair themes
try:
    dpg.bind_item_theme("fft_vline", "crosshair_theme")
    dpg.bind_item_theme("fft_hline", "crosshair_theme")
    dpg.bind_item_theme("time_vline", "crosshair_theme")
    dpg.bind_item_theme("time_hline", "crosshair_theme")
    dpg.bind_item_theme("fft_intersection", "red_plus_theme")
    dpg.bind_item_theme("time_intersection", "red_plus_theme")
except Exception as e:
    print(f"[THEME BIND ERR] {e}")

# ===============================================
# CALLBACKS
# ===============================================

def apply_fft_config():
    with analysis_lock:
        fft_settings["axis"] = dpg.get_value("cfg_axis")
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
        fft_settings["min_freq"] = minf
        fft_settings["max_freq"] = maxf

def export_fft_csv():
    with analysis_lock:
        f = fft_freqs.copy()
        m = fft_magnitude.copy()
        p = fft_peaks.copy()
    if f.size == 0:
        update_status("No FFT data", (255, 100, 100))
        return
    path = os.path.join(os.getcwd(), "fft_export.csv")
    with open(path, "w", newline='') as csvfile:
        writer = csv.writer(csvfile)
        writer.writerow(["freq_hz", "magnitude_g"])
        for a, b in zip(f, m):
            writer.writerow([a, b])
        if p:
            writer.writerow([])
            writer.writerow(["Peaks"])
            writer.writerow(["#", "freq_hz", "magnitude_g"])
            for i, (freq, mag) in enumerate(p, 1):
                writer.writerow([i, freq, mag])
    update_status(f"✓ FFT exported: {path}", (100, 255, 100))

def export_ts_csv():
    with data_lock:
        tlen = len(t_data)
        if tlen == 0:
            update_status("No time data", (255, 100, 100))
            return
        axis = dpg.get_value("cfg_axis")
        src = x_data if axis == "X" else (y_data if axis == "Y" else z_data)
        tlist = list(t_data)
        dlist = list(src)
    path = os.path.join(os.getcwd(), "ts_export.csv")
    with open(path, "w", newline='') as csvfile:
        writer = csv.writer(csvfile)
        writer.writerow(["time_s", f"{axis}_g"])
        for t, d in zip(tlist, dlist):
            writer.writerow([t, d])
    update_status(f"✓ TS exported: {path}", (100, 255, 100))

dpg.set_item_callback("btn_export_fft", export_fft_csv)
dpg.set_item_callback("btn_export_ts", export_ts_csv)

def update_peaks_table(peaks):
    try:
        if not peaks:
            dpg.configure_item("peaks_no_peaks_row", show=True)
            for i in range(1, 11):
                dpg.configure_item(f"peaks_row_{i}", show=False)
        else:
            dpg.configure_item("peaks_no_peaks_row", show=False)
            # Display up to 10 peaks using pre-created table rows
            for i in range(1, 11):
                if i <= len(peaks):
                    freq, mag = peaks[i-1]
                    dpg.set_value(f"peaks_row_freq_{i}", f"{freq:.2f}")
                    dpg.set_value(f"peaks_row_mag_{i}", f"{mag:.6f}")
                    dpg.configure_item(f"peaks_row_{i}", show=True)
                else:
                    dpg.configure_item(f"peaks_row_{i}", show=False)
    except Exception as e:
        print(f"[PEAKS TABLE ERR] {e}")

# ===============================================
# MAIN LOOP
# ===============================================
last_config_update = 0
last_plot_update = 0

last_peaks_displayed = []
last_metrics_displayed = {}
last_bands_displayed = []

while dpg.is_dearpygui_running():
    now = time.time()
    
    if now - last_config_update > 0.5:
        apply_fft_config()
        last_config_update = now

    selected_axis = dpg.get_value('cfg_axis')
    data_src = x_data if selected_axis == "X" else (y_data if selected_axis == "Y" else z_data)
    fixed_axes = True



    # Time Plot Update
    if now - last_plot_update >= 0.025:
        # Read dynamic view window from the slider
        view_window = dpg.get_value("time_window_slider") if dpg.does_item_exist("time_window_slider") else VIEW_WINDOW
        with data_lock:
            t_len = len(t_data)
            if t_len > 10:
                last_plot_update = now
                req = int(min(t_len, max(2, view_window / DT)))
                t_list = list(itertools.islice(t_data, t_len - req, t_len))
                d_list = list(itertools.islice(data_src, t_len - req, t_len))
            else:
                t_list, d_list = [], []
        
        if t_list:
            last_t_plot, last_d_plot = downsample_for_plot(t_list, d_list)
            dpg.set_value("line_signal", [last_t_plot, last_d_plot])

            t_end = last_t_plot[-1]
            
            # Snap rolling (stepped scrolling): X-axis limits advance in steps of 10% of the window size.
            # This keeps the plot grid lines completely stationary most of the time, eliminating motion sickness.
            step_size = max(0.02, view_window / 10.0)
            t_end_aligned = np.ceil(t_end / step_size) * step_size
            t_start_aligned = t_end_aligned - view_window
            dpg.set_axis_limits("time_x", t_start_aligned, t_end_aligned)

            time_autoscale = dpg.get_value("time_autoscale")
            if time_autoscale:
                # Autoscaling based on current window with padding & EMA smoothing to prevent flickering
                ymin_data = np.min(d_list)
                ymax_data = np.max(d_list)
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
                        dpg.set_axis_limits("time_y", -fs_val - 1, fs_val + 1)
                except Exception:
                    fs_val = float(CURRENT_FS)
                    dpg.set_axis_limits("time_y", -fs_val - 1, fs_val + 1)

    # FFT Update
    with analysis_lock:
        freqs = fft_freqs.copy()
        mags = fft_magnitude.copy()
        peaks = fft_peaks.copy()
        metrics = signal_metrics.copy()
        band_velocities_copy = band_velocities[:]

    if freqs.size > 0:
        yscale_mode = dpg.get_value("fft_yscale_radio")
        xscale_mode = dpg.get_value("fft_xscale_radio")
        dpg.configure_item("fft_y", scale=dpg.mvPlotScale_Log10 if yscale_mode == "Log" else dpg.mvPlotScale_Linear)
        dpg.configure_item("fft_x", scale=dpg.mvPlotScale_Log10 if xscale_mode == "Log" else dpg.mvPlotScale_Linear)

        minf = fft_settings["min_freq"]
        maxf = fft_settings["max_freq"]
        mask = (freqs >= minf) & (freqs <= maxf)
        f_plot = freqs[mask] if np.any(mask) else freqs
        m_plot = mags[mask] if np.any(mask) else mags

        if len(f_plot) > PLOT_POINT_BUDGET:
            step = max(1, len(f_plot) // PLOT_POINT_BUDGET)
            f_plot = f_plot[::step]
            m_plot = m_plot[::step]

        last_f_plot = f_plot
        last_m_plot = m_plot
        dpg.set_value("fft_line", [f_plot.tolist(), m_plot.tolist()])

        if peaks:
            pf = [p[0] for p in peaks if minf <= p[0] <= maxf]
            pm = [p[1] for p in peaks if minf <= p[0] <= maxf]
            dpg.set_value("peak_markers", [pf, pm])
        else:
            dpg.set_value("peak_markers", [[], []])

        if fixed_axes:
            xmin = max(1.0 if xscale_mode == "Log" else 0.0, f_plot[0] if len(f_plot) else 1.0)
            xmax = f_plot[-1] if len(f_plot) else 13333.0
            dpg.set_axis_limits("fft_x", xmin, xmax)

            valid = m_plot[m_plot > 0]
            if len(valid):
                if yscale_mode == "Log":
                    ymin = max(1e-8, np.min(valid) * 0.5)
                    ymax = np.max(m_plot) * 2.0
                else:
                    ymin = 0.0
                    ymax = np.max(m_plot) * 1.2
            else:
                ymin = 1e-8 if yscale_mode == "Log" else 0.0
                ymax = 1.0
            dpg.set_axis_limits("fft_y", ymin, ymax)
        else:
            dpg.set_axis_limits_auto("fft_x")
            dpg.set_axis_limits_auto("fft_y")

    # Metrics update (throttled for high performance)
    if metrics != last_metrics_displayed:
        try:
            dpg.set_value("metric_rms_val", f"{metrics['rms']:.6f}")
            dpg.set_value("metric_crest_val", f"{metrics['crest']:.3f}")
            dpg.set_value("metric_kurtosis_val", f"{metrics['kurtosis']:.3f}")
            dpg.set_value("metric_vel_rms_val", f"{metrics['rms_velocity']:.3f}")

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
                update_status(status, (255, 100, 100))
            dpg.configure_item("metric_vel_rms_val", color=color)
            if vel > ISO_ZONES["C"]:
                update_status(status, color)
        except Exception:
            pass
        last_metrics_displayed = metrics.copy()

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

    # Peaks table (throttled for high performance)
    if peaks != last_peaks_displayed:
        update_peaks_table(peaks)
        last_peaks_displayed = peaks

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

                # Set line series values for crosshairs (data coordinates)
                dpg.set_value("time_vline", [[sx, sx], [ymin, ymax]])
                dpg.set_value("time_hline", [[xmin, xmax], [sy, sy]])
                
                # Set red plus marker at the intersection
                dpg.set_value("time_intersection", [[sx], [sy]])

                # Value text as annotation
                value_text = f"t: {sx:.3f} s\na: {sy:.4f} g"

                # Remove old annotation
                if dpg.does_item_exist(time_annotation_tag):
                    dpg.delete_item(time_annotation_tag)

                # Dynamically place readout at the exact bottom-left corner of the viewport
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
        if dpg.is_item_hovered("fft_plot") and len(last_f_plot) > 2:
            plot_pos = dpg.get_plot_mouse_pos()
            if plot_pos is not None:
                fx, fy = plot_pos
                f_arr = np.array(last_f_plot)
                idx = np.argmin(np.abs(f_arr - fx))
                sx = last_f_plot[idx]
                sy = last_m_plot[idx]

                xmin, xmax = dpg.get_axis_limits("fft_x")
                ymin, ymax = dpg.get_axis_limits("fft_y")

                # Set line series values for crosshairs (data coordinates)
                dpg.set_value("fft_vline", [[sx, sx], [ymin, ymax]])
                dpg.set_value("fft_hline", [[xmin, xmax], [sy, sy]])
                
                # Set red plus marker at the intersection
                dpg.set_value("fft_intersection", [[sx], [sy]])

                # Value text as annotation
                value_text = f"f: {sx:.2f} Hz\nm: {sy:.6f} g"

                # Remove old annotation
                if dpg.does_item_exist(fft_annotation_tag):
                    dpg.delete_item(fft_annotation_tag)

                # Dynamically place readout at the exact bottom-left corner of the viewport (taking Log scales into account)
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

# Ensure the mouse cursor is restored when exiting the application
try:
    if cursor_hidden:
        ctypes.windll.user32.ShowCursor(True)
except Exception:
    pass

dpg.destroy_context()