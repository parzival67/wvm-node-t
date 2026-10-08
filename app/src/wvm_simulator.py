#!/usr/bin/env python3
"""
WVM (Wireless Vibration Monitor) Value Stream Simulator
Simulates the IIS3DWB vibration sensor data stream to test the GUI (wvm_t.py).
Listens to MQTT commands, periodically broadcasts status, and streams UDP packets.
Includes a matching flat, sharp dark-themed GUI for real-time waveform parameter tuning.
"""

# pyrefly: ignore [missing-import]
import sys
import os
import time
import socket
import struct
import json
import threading
import math
import random
import numpy as np
import paho.mqtt.client as mqtt
import dearpygui.dearpygui as dpg

# ===============================================
# CONFIGURATION & DEFAULTS
# ===============================================
DEFAULT_DEVICE_NAME = "WVM-SIMULATOR"
DEFAULT_MQTT_BROKER = "127.0.0.1"
DEFAULT_MQTT_PORT = 1883
SAMPLING_RATE = 26666.666  # Hz (matches DT = 1.0 / 26666.666)
DT = 1.0 / SAMPLING_RATE
SAMPLES_PER_PACKET = 200
PACKET_DURATION = SAMPLES_PER_PACKET / SAMPLING_RATE  # ~7.5 ms

broker_ip = DEFAULT_MQTT_BROKER
broker_port = DEFAULT_MQTT_PORT

FS_RANGES = {
    "2": 0.000061,
    "4": 0.000122,
    "8": 0.000244,
    "16": 0.000488
}

# State variables
streaming = False
streaming_lock = threading.Lock()
target_ip = None
target_port = None
seq_counter = 0
active_axis = "Z"
fs_range = 4  # Default ±4g
cli_clipping_forced = False

# Waveform Configuration for X, Y, and Z axes
# Components list contains tuples: [frequency_hz, amplitude_g, phase_rad]
axis_cfgs = {
    "X": {
        "components": [(50.0, 1.0, 0.0)],
        "offset": 0.0,
        "noise_std": 0.0,
        "sweep": None
    },
    "Y": {
        "components": [(35.0, 0.25, 0.0), (80.0, 0.12, 0.0)],
        "offset": 0.0,
        "noise_std": 0.015,
        "sweep": None
    },
    "Z": {
        "components": [(50.0, 1.0, 0.0)],
        "offset": 0.0,
        "noise_std": 0.0,
        "sweep": None
    }
}

# ===============================================
# SIGNAL GENERATION
# ===============================================
def generate_samples(axis, num_samples, sample_offset):
    """
    Generates simulated acceleration values (in g) for the given axis.
    """
    cfg = axis_cfgs[axis]
    t_arr = (sample_offset + np.arange(num_samples)) * DT
    
    # Initialize with offset
    val = np.zeros(num_samples) + cfg["offset"]
    
    # Add regular frequency components
    for freq, amp, phase in cfg["components"]:
        val += amp * np.sin(2 * np.pi * freq * t_arr + phase)
        
    # Add frequency sweep (chirp) if active
    sweep = cfg["sweep"]
    if sweep:
        if not sweep.get("initialized", False):
            sweep["start_sample"] = sample_offset
            sweep["initialized"] = True
            
        t_start = sweep["start_sample"] * DT
        t_elapsed = t_arr - t_start
        duration = sweep["duration"]
        
        # Mask samples that fall inside the sweep duration
        in_sweep = (t_elapsed >= 0) & (t_elapsed <= duration)
        if np.any(in_sweep):
            t_s = t_elapsed[in_sweep]
            f0 = sweep["start_f"]
            f1 = sweep["end_f"]
            amp = sweep["amp"]
            chirp_phase = 2 * np.pi * (f0 * t_s + (f1 - f0) / (2 * duration) * (t_s ** 2))
            val[in_sweep] += amp * np.sin(chirp_phase)
            
    # Add noise
    if cfg["noise_std"] > 0:
        val += np.random.normal(0, cfg["noise_std"], size=num_samples)
        
    # If clipping is forced, boost amplitude to saturate int16
    global cli_clipping_forced
    if cli_clipping_forced:
        val *= 100.0  # Force extreme acceleration to clip
        
    return val

# ===============================================
# UDP STREAMER THREAD
# ===============================================
def streamer_thread_fn():
    global streaming, seq_counter, target_ip, target_port, active_axis, fs_range
    print(f"\n[STREAM] Starting UDP stream to {target_ip}:{target_port} on axis {active_axis}...")
    
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    start_time = time.perf_counter()
    packets_sent = 0
    sample_index = 0
    seq_counter = 0
    
    while True:
        with streaming_lock:
            if not streaming:
                break
            ip = target_ip
            port = target_port
            axis = active_axis
            fs = fs_range
            
        vib_x = generate_samples("X", SAMPLES_PER_PACKET, sample_index)
        vib_y = generate_samples("Y", SAMPLES_PER_PACKET, sample_index)
        vib_z = generate_samples("Z", SAMPLES_PER_PACKET, sample_index)
        sample_index += SAMPLES_PER_PACKET

        sensitivity = FS_RANGES.get(str(fs), 0.000122)
        raw_x = np.clip(vib_x / sensitivity, -32768, 32767).astype(np.int16)
        raw_y = np.clip(vib_y / sensitivity, -32768, 32767).astype(np.int16)
        raw_z = np.clip(vib_z / sensitivity, -32768, 32767).astype(np.int16)

        # Interleave X, Y, Z: [X0, Y0, Z0, X1, Y1, Z1, ...]
        raw_interleaved = np.column_stack((raw_x, raw_y, raw_z)).ravel()

        timestamp_us = int(time.time() * 1e6)
        packet_axis_byte = ord('A')  # 'A' = All 3 channels

        try:
            packet = struct.pack(
                f"<L600hHQB",
                seq_counter,
                *raw_interleaved,
                int(fs),
                timestamp_us,
                packet_axis_byte
            )
            sock.sendto(packet, (ip, port))
        except Exception as e:
            print(f"\n[STREAM ERROR] Failed to send packet: {e}")
            break
            
        seq_counter = (seq_counter + 1) & 0xFFFFFFFF
        packets_sent += 1
        
        # Check if active sweep has completed
        cfg = axis_cfgs[axis]
        if cfg["sweep"] and cfg["sweep"].get("initialized", False):
            elapsed = (sample_index - cfg["sweep"]["start_sample"]) * DT
            if elapsed > cfg["sweep"]["duration"]:
                print(f"\n[SWEEP] Sweep completed on axis {axis}.")
                cfg["sweep"] = None
        
        target_time = start_time + packets_sent * PACKET_DURATION
        sleep_time = target_time - time.perf_counter()
        if sleep_time > 0:
            time.sleep(sleep_time)
            
    sock.close()
    print("[STREAM] UDP stream stopped.")

# ===============================================
# MQTT CLIENT
# ===============================================
def on_connect(client, userdata, flags, reason_code, properties=None):
    rc = reason_code if isinstance(reason_code, int) else reason_code.value
    if rc == 0:
        print("[MQTT] Connected to broker successfully.")
        command_topic = f"wvm/{DEFAULT_DEVICE_NAME}/command"
        client.subscribe(command_topic, qos=1)
        print(f"[MQTT] Subscribed to command topic: {command_topic}")
    else:
        print(f"[MQTT] Connection failed with code {rc}")

def on_message(client, userdata, msg):
    global streaming, target_ip, target_port, active_axis, fs_range
    payload = msg.payload.decode("utf-8").strip()
    print(f"\n[MQTT RECV] Command: {msg.topic} -> {payload}")
    
    if payload.startswith("START "):
        try:
            addr_str = payload.split(" ")[1]
            ip, port_str = addr_str.split(":")
            port = int(port_str)
            
            with streaming_lock:
                target_ip = ip
                target_port = port
                if not streaming:
                    streaming = True
                    threading.Thread(target=streamer_thread_fn, daemon=True).start()
                else:
                    print("[STREAM] Stream already running; updated destination address.")
        except Exception as e:
            print(f"[MQTT ERR] Invalid START command format: {e}")
            
    elif payload == "STOP":
        with streaming_lock:
            streaming = False
            
    elif payload.startswith("SET_AXIS "):
        try:
            axis = payload.split(" ")[1].upper()
            if axis in ("X", "Y", "Z"):
                with streaming_lock:
                    active_axis = axis
                print(f"[STATUS] Switched active axis to {axis}")
            else:
                print(f"[MQTT ERR] Invalid axis: {axis}")
        except Exception as e:
            print(f"[MQTT ERR] Failed to parse SET_AXIS: {e}")
            
    elif payload.startswith("SET_FS "):
        try:
            fs_val = int(payload.split(" ")[1])
            if str(fs_val) in FS_RANGES:
                with streaming_lock:
                    fs_range = fs_val
                print(f"[STATUS] Set Full Scale range to ±{fs_val}g")
            else:
                print(f"[MQTT ERR] Invalid Full Scale range: {fs_val}")
        except Exception as e:
            print(f"[MQTT ERR] Failed to parse SET_FS: {e}")
            
    elif payload == "CALIBRATE":
        print("[CALIBRATION] Calibrating sensor (simulated offset correction)...")
        time.sleep(1.0)
        print("[CALIBRATION] Calibration complete!")
        
    elif payload == "SELF_TEST":
        print("[SELF TEST] Running sensor self-test...")
        time.sleep(0.5)
        print("[SELF TEST] Self-test PASSED")

def mqtt_discovery_publisher(client):
    status_topic = f"wvm/{DEFAULT_DEVICE_NAME}/status"
    while True:
        local_ip = "127.0.0.1"
        if broker_ip not in ("127.0.0.1", "localhost"):
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.connect((broker_ip, broker_port))
                local_ip = s.getsockname()[0]
                s.close()
            except Exception:
                try:
                    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    s.connect(("8.8.8.8", 80))
                    local_ip = s.getsockname()[0]
                    s.close()
                except Exception:
                    local_ip = "127.0.0.1"
            
        payload = {
            "ip": local_ip,
            "rssi": -35
        }
        try:
            client.publish(status_topic, json.dumps(payload), qos=0)
        except Exception as e:
            print(f"[MQTT PUB ERR] Discovery failed: {e}")
            
        time.sleep(5.0)

# ===============================================
# GUI CONTROLS & UTILITIES
# ===============================================
def resource_path(relative_path):
    try:
        base_path = sys._MEIPASS
        return os.path.join(base_path, relative_path)
    except Exception:
        current_dir = os.path.dirname(os.path.abspath(__file__))
        path_in_assets = os.path.abspath(os.path.join(current_dir, "..", "assets", relative_path))
        if os.path.exists(path_in_assets):
            return path_in_assets
        path_sibling = os.path.abspath(os.path.join(current_dir, relative_path))
        if os.path.exists(path_sibling):
            return path_sibling
        return os.path.join(os.path.abspath("."), relative_path)

def update_waveform_preview(axis):
    """
    Renders exactly one cycle of the lowest configured frequency component on the selected axis.
    """
    cfg = axis_cfgs[axis]
    freqs = [f for f, a, p in cfg["components"]]
    
    # Calculate period of lowest frequency component
    if freqs:
        min_freq = min(freqs)
        T = 1.0 / min_freq if min_freq > 0 else 0.04
    else:
        T = 0.04  # Default to 40 ms if no components are active
        
    t = np.linspace(0, T, 300)
    y = np.zeros_like(t) + cfg["offset"]
    
    for freq, amp, phase in cfg["components"]:
        y += amp * np.sin(2 * np.pi * freq * t + phase)
        
    # Update line plot
    if dpg.does_item_exist("preview_line"):
        dpg.set_value("preview_line", [list(t), list(y)])
        
    # Adjust axis limits dynamically to fit exactly
    if dpg.does_item_exist("preview_x_axis") and dpg.does_item_exist("preview_y_axis"):
        dpg.set_axis_limits("preview_x_axis", 0, T)
        y_min = np.min(y)
        y_max = np.max(y)
        y_range = y_max - y_min
        if y_range < 0.01:
            y_range = 0.01
        # Add 10% padding
        dpg.set_axis_limits("preview_y_axis", y_min - 0.1 * y_range, y_max + 0.1 * y_range)

def rebuild_components_table(axis):
    """
    Dynamically rebuilds the table displaying the components for the selected axis.
    """
    if dpg.does_item_exist("components_table"):
        dpg.delete_item("components_table")
        
    with dpg.table(tag="components_table", header_row=True, parent="components_table_group",
                   borders_innerH=True, borders_outerH=True, borders_innerV=True, borders_outerV=True,
                   height=100, width=-1):
        dpg.add_table_column(label="Freq (Hz)", init_width_or_weight=0.35)
        dpg.add_table_column(label="Amp (g)", init_width_or_weight=0.35)
        dpg.add_table_column(label="Phase (rad)", init_width_or_weight=0.18)
        dpg.add_table_column(label="Action", width_fixed=True, init_width_or_weight=45)
        
        cfg = axis_cfgs[axis]
        for i, (freq, amp, phase) in enumerate(cfg["components"]):
            with dpg.table_row():
                # Drag floats fit perfectly, support double-click-to-type, and edit in real time
                dpg.add_drag_float(default_value=freq, width=-1, speed=0.5, min_value=0.1, max_value=5000.0, format="%.2f",
                                   user_data=(axis, i, "freq"), callback=component_edited_callback)
                dpg.add_drag_float(default_value=amp, width=-1, speed=0.01, min_value=0.0, max_value=100.0, format="%.4f",
                                   user_data=(axis, i, "amp"), callback=component_edited_callback)
                dpg.add_drag_float(default_value=phase, width=-1, speed=0.1, min_value=-2*math.pi, max_value=2*math.pi, format="%.2f",
                                   user_data=(axis, i, "phase"), callback=component_edited_callback)
                
                dpg.add_button(label="Del", user_data=(axis, i), callback=delete_component_callback)
                dpg.bind_item_theme(dpg.last_item(), "red_btn_theme")

    update_waveform_preview(axis)

# ===============================================
# GUI CALLBACKS
# ===============================================
def component_edited_callback(sender, app_data, user_data):
    axis, idx, field = user_data
    cfg = axis_cfgs[axis]
    try:
        val = float(app_data)
        if field == "freq" and val < 0:
            return
        if field == "amp" and val < 0:
            return
            
        freq, amp, phase = cfg["components"][idx]
        if field == "freq":
            freq = val
        elif field == "amp":
            amp = val
        elif field == "phase":
            phase = val
            
        cfg["components"][idx] = (freq, amp, phase)
        print(f"[GUI EDIT] {axis} component {idx}: set {field} = {val:.4f}")
        update_waveform_preview(axis)
    except ValueError:
        pass

def axis_changed_callback(sender, app_data):
    global active_axis
    axis = app_data
    with streaming_lock:
        active_axis = axis
    print(f"[GUI STATUS] Switched active axis to {axis}")
    cfg = axis_cfgs[axis]
    dpg.set_value("offset_input", cfg["offset"])
    dpg.set_value("noise_input", cfg["noise_std"])
    rebuild_components_table(axis)

def offset_changed_callback(sender, app_data):
    axis = dpg.get_value("axis_dropdown")
    axis_cfgs[axis]["offset"] = app_data
    update_waveform_preview(axis)

def noise_changed_callback(sender, app_data):
    axis = dpg.get_value("axis_dropdown")
    axis_cfgs[axis]["noise_std"] = app_data

def add_component_callback(sender, app_data):
    axis = dpg.get_value("axis_dropdown")
    freq = dpg.get_value("add_freq_input")
    amp = dpg.get_value("add_amp_input")
    phase = dpg.get_value("add_phase_input")
    
    if freq <= 0:
        return
        
    axis_cfgs[axis]["components"].append((freq, amp, phase))
    rebuild_components_table(axis)
    
    # Reset input fields
    dpg.set_value("add_freq_input", 50.0)
    dpg.set_value("add_amp_input", 0.5)
    dpg.set_value("add_phase_input", 0.0)

def delete_component_callback(sender, app_data, user_data):
    axis, idx = user_data
    axis_cfgs[axis]["components"].pop(idx)
    rebuild_components_table(axis)

def trigger_sweep_callback(sender, app_data):
    axis = dpg.get_value("axis_dropdown")
    f0 = dpg.get_value("sweep_f0_input")
    f1 = dpg.get_value("sweep_f1_input")
    dur = dpg.get_value("sweep_dur_input")
    amp = dpg.get_value("sweep_amp_input")
    
    axis_cfgs[axis]["sweep"] = {
        "start_f": f0,
        "end_f": f1,
        "duration": dur,
        "amp": amp,
        "initialized": False
    }
    print(f"[SWEEP] Triggered sweep on {axis} from {f0}Hz to {f1}Hz for {dur}s")

def toggle_clipping_callback(sender, app_data):
    global cli_clipping_forced
    cli_clipping_forced = app_data

# ===============================================
# GUI SYNC THREAD
# ===============================================
def gui_update_thread_fn():
    """
    Background worker to synchronize GUI widgets/labels with background streaming 
    variables (especially when changed dynamically by MQTT commands).
    """
    global streaming, seq_counter, active_axis, fs_range, target_ip, target_port
    last_gui_axis = None
    last_gui_streaming = None
    
    while dpg.is_dearpygui_running():
        try:
            with streaming_lock:
                curr_streaming = streaming
                curr_seq = seq_counter
                curr_axis = active_axis
                curr_fs = fs_range
                curr_ip = target_ip
                curr_port = target_port
                
            # 1. Update dropdown if active axis changed via MQTT command
            if curr_axis != last_gui_axis:
                last_gui_axis = curr_axis
                if dpg.does_item_exist("axis_dropdown"):
                    dpg.set_value("axis_dropdown", curr_axis)
                    rebuild_components_table(curr_axis)
                    cfg = axis_cfgs[curr_axis]
                    dpg.set_value("offset_input", cfg["offset"])
                    dpg.set_value("noise_input", cfg["noise_std"])
                    
            # 2. Update streaming status label
            if curr_streaming != last_gui_streaming:
                last_gui_streaming = curr_streaming
                if dpg.does_item_exist("status_stream_txt"):
                    if curr_streaming:
                        dpg.set_value("status_stream_txt", "ACTIVE")
                        dpg.configure_item("status_stream_txt", color=(34, 197, 94))
                    else:
                        dpg.set_value("status_stream_txt", "IDLE")
                        dpg.configure_item("status_stream_txt", color=(239, 68, 68))
                        
            # 3. Update sequence and destination readouts
            if dpg.does_item_exist("status_seq_txt"):
                dpg.set_value("status_seq_txt", str(curr_seq))
            if dpg.does_item_exist("status_fs_txt"):
                dpg.set_value("status_fs_txt", f"±{curr_fs}g")
            if dpg.does_item_exist("status_dest_txt"):
                if curr_ip and curr_port:
                    dpg.set_value("status_dest_txt", f"{curr_ip}:{curr_port}")
                else:
                    dpg.set_value("status_dest_txt", "None")
                    
        except Exception:
            pass
        time.sleep(0.1)

# ===============================================
# MAIN
# ===============================================
if __name__ == "__main__":
    print("====================================================")
    print("      WVM Value Stream Simulator Starting...       ")
    print("====================================================")
    
    # Read command line arguments to allow minor overrides
    broker_ip = DEFAULT_MQTT_BROKER
    broker_port = DEFAULT_MQTT_PORT
    
    if len(sys.argv) > 1:
        if "--broker" in sys.argv:
            try:
                idx = sys.argv.index("--broker")
                broker_ip = sys.argv[idx + 1]
            except Exception:
                pass
        if "--port" in sys.argv:
            try:
                idx = sys.argv.index("--port")
                broker_port = int(sys.argv[idx + 1])
            except Exception:
                pass

    print(f"[INIT] Configuring MQTT Broker at {broker_ip}:{broker_port}")
    
    # Setup MQTT client
    try:
        if hasattr(mqtt, "CallbackAPIVersion"):
            client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2)
        else:
            client = mqtt.Client()
    except Exception:
        client = mqtt.Client()
        
    client.on_connect = on_connect
    client.on_message = on_message
    
    try:
        client.connect(broker_ip, broker_port, keepalive=60)
        client.loop_start()
    except Exception as e:
        print(f"[MQTT ERROR] Failed to connect to broker {broker_ip}:{broker_port} -> {e}")
        
    # Start MQTT discovery publisher thread
    discovery_thread = threading.Thread(target=mqtt_discovery_publisher, args=(client,), daemon=True)
    discovery_thread.start()
    
    # Setup Dear PyGui context
    dpg.create_context()
    dpg.create_viewport(title="WVM Simulator Control Panel", width=920, height=620, resizable=True)
    
    # Configure custom font to match wvm_t
    font_regular_path = resource_path(os.path.join("fonts", "JetBrainsMono-Regular.ttf"))
    try:
        if os.path.exists(font_regular_path):
            font_reg = dpg.add_font_registry()
            font_default = dpg.add_font(font_regular_path, 16, parent=font_reg)
            dpg.bind_font(font_default)
    except Exception as e:
        print("[FONT ERROR] Failed to bind JetBrainsMono:", e)

    # Establish flat, sharp dark-theme from fleet_monitor/gui.py
    with dpg.theme(tag="sci"):
        with dpg.theme_component(dpg.mvAll):
            # Backgrounds
            dpg.add_theme_color(dpg.mvThemeCol_WindowBg,           ( 8,  8,  8))
            dpg.add_theme_color(dpg.mvThemeCol_ChildBg,            (14, 14, 14))
            dpg.add_theme_color(dpg.mvThemeCol_PopupBg,            (18, 18, 18))

            # Text fields — clearly distinct from background
            dpg.add_theme_color(dpg.mvThemeCol_FrameBg,            (28, 28, 32))
            dpg.add_theme_color(dpg.mvThemeCol_FrameBgHovered,     (38, 38, 46))
            dpg.add_theme_color(dpg.mvThemeCol_FrameBgActive,      (48, 48, 58))

            # Text
            dpg.add_theme_color(dpg.mvThemeCol_Text,               (220, 220, 220))
            dpg.add_theme_color(dpg.mvThemeCol_TextDisabled,       (100, 100, 100))

            # Borders — visible on inputs
            dpg.add_theme_color(dpg.mvThemeCol_Border,             ( 55,  55,  65))
            dpg.add_theme_color(dpg.mvThemeCol_BorderShadow,       (  0,   0,   0, 0))

            # Buttons — flat dark
            dpg.add_theme_color(dpg.mvThemeCol_Button,             (38, 38, 50))
            dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered,      (55, 55, 72))
            dpg.add_theme_color(dpg.mvThemeCol_ButtonActive,       (28, 28, 40))

            # Table
            dpg.add_theme_color(dpg.mvThemeCol_TableHeaderBg,     (22, 22, 28))
            dpg.add_theme_color(dpg.mvThemeCol_TableBorderStrong,  (50, 50, 60))
            dpg.add_theme_color(dpg.mvThemeCol_TableBorderLight,   (35, 35, 45))
            dpg.add_theme_color(dpg.mvThemeCol_TableRowBg,         ( 0,  0,  0, 0))
            dpg.add_theme_color(dpg.mvThemeCol_TableRowBgAlt,      (20, 20, 26))

            # Separator / scrollbar
            dpg.add_theme_color(dpg.mvThemeCol_Separator,          (50, 50, 60))
            dpg.add_theme_color(dpg.mvThemeCol_ScrollbarBg,        ( 8,  8,  8))
            dpg.add_theme_color(dpg.mvThemeCol_ScrollbarGrab,      (55, 55, 70))
            dpg.add_theme_color(dpg.mvThemeCol_ScrollbarGrabHovered, (75, 75, 95))
            dpg.add_theme_color(dpg.mvThemeCol_ScrollbarGrabActive,  (95, 95, 115))

            # Combo / header chevron
            dpg.add_theme_color(dpg.mvThemeCol_Header,             (40, 40, 55))
            dpg.add_theme_color(dpg.mvThemeCol_HeaderHovered,      (55, 55, 75))
            dpg.add_theme_color(dpg.mvThemeCol_HeaderActive,       (30, 30, 45))

            # ZERO rounding everywhere — flat and sharp
            dpg.add_theme_style(dpg.mvStyleVar_FrameRounding,    0, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_GrabRounding,     0, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_WindowRounding,   0, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_ChildRounding,    0, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_PopupRounding,    0, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_ScrollbarRounding, 0, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_TabRounding,      0, category=dpg.mvThemeCat_Core)

            # Tight spacing
            dpg.add_theme_style(dpg.mvStyleVar_FrameBorderSize,  1, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_ItemSpacing,      8, 4, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_CellPadding,      6, 3, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_FramePadding,     5, 3, category=dpg.mvThemeCat_Core)

        with dpg.theme_component(dpg.mvAll):
            dpg.add_theme_color(dpg.mvPlotCol_AxisGrid, (255, 255, 255, 30), category=dpg.mvThemeCat_Plots)
            dpg.add_theme_color(dpg.mvPlotCol_PlotBg, (0, 0, 0), category=dpg.mvThemeCat_Plots)
            dpg.add_theme_color(dpg.mvPlotCol_PlotBorder, (40, 40, 40), category=dpg.mvThemeCat_Plots)
            
        with dpg.theme_component(dpg.mvLineSeries):
            dpg.add_theme_color(dpg.mvPlotCol_Line, (100, 200, 255, 200), category=dpg.mvThemeCat_Plots)

    with dpg.theme(tag="green_btn_theme"):
        with dpg.theme_component(dpg.mvButton):
            dpg.add_theme_color(dpg.mvThemeCol_Button,        ( 25, 120,  60))
            dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, ( 35, 150,  75))
            dpg.add_theme_color(dpg.mvThemeCol_ButtonActive,  ( 15,  95,  48))
            dpg.add_theme_style(dpg.mvStyleVar_FrameRounding, 0, category=dpg.mvThemeCat_Core)

    with dpg.theme(tag="red_btn_theme"):
        with dpg.theme_component(dpg.mvButton):
            dpg.add_theme_color(dpg.mvThemeCol_Button,        (160,  38,  38))
            dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (190,  50,  50))
            dpg.add_theme_color(dpg.mvThemeCol_ButtonActive,  (130,  28,  28))
            dpg.add_theme_style(dpg.mvStyleVar_FrameRounding, 0, category=dpg.mvThemeCat_Core)

    dpg.bind_theme("sci")

    # Main GUI Window layout
    with dpg.window(tag="main", label="WVM Signal Simulator", no_scrollbar=True):
        with dpg.group(horizontal=True):
            # Left Panel: Controls (Wider and compacted to prevent scrollbars or cutoffs)
            with dpg.child_window(width=450, height=-1, no_scrollbar=True):
                dpg.add_text("SIGNAL SIMULATOR CONFIG", color=(100, 200, 255))
                dpg.add_spacer(height=2)
                
                # Dropdown for active axis selection
                dpg.add_combo(["X", "Y", "Z"], default_value=active_axis, label="Active Axis", 
                              tag="axis_dropdown", callback=axis_changed_callback, width=100)
                dpg.add_separator()
                
                # Physical parameters (Offset, noise, clipping)
                dpg.add_text("Physical Offsets", color=(150, 150, 150))
                with dpg.group(horizontal=True):
                    dpg.add_input_double(tag="offset_input", default_value=axis_cfgs[active_axis]["offset"],
                                         callback=offset_changed_callback, format="%.2f", step=0.1, step_fast=0.5, width=105)
                    dpg.add_text("Offset (g)")
                    dpg.add_spacer(width=5)
                    dpg.add_input_double(tag="noise_input", default_value=axis_cfgs[active_axis]["noise_std"],
                                         callback=noise_changed_callback, format="%.4f", step=0.001, step_fast=0.01, width=105)
                    dpg.add_text("Noise (g)")
                dpg.add_checkbox(label="Force ADC Saturation (Clipping)", default_value=cli_clipping_forced, callback=toggle_clipping_callback)
                dpg.add_separator()
                
                # List of active sine components (Group placeholder)
                dpg.add_text("Vibration Frequencies (Edit Inline)", color=(150, 150, 150))
                with dpg.group(tag="components_table_group"):
                    pass  # Populated dynamically via rebuild_components_table
                    
                dpg.add_separator()
                
                # Panel to add a new sine component (Compacted horizontally)
                dpg.add_text("Add Frequency Component", color=(150, 150, 150))
                with dpg.group(horizontal=True):
                    dpg.add_input_float(tag="add_freq_input", default_value=50.0, format="%.1f", step=0, width=65)
                    dpg.add_text("Freq (Hz)")
                    dpg.add_spacer(width=5)
                    dpg.add_input_float(tag="add_amp_input", default_value=0.5, format="%.3f", step=0, width=65)
                    dpg.add_text("Amp (g)")
                    dpg.add_spacer(width=5)
                    dpg.add_input_float(tag="add_phase_input", default_value=0.0, format="%.2f", step=0, width=65)
                    dpg.add_text("Phase (rad)")
                dpg.add_spacer(height=2)
                dpg.add_button(label="Add Component", callback=add_component_callback, width=-1, height=25)
                dpg.bind_item_theme(dpg.last_item(), "green_btn_theme")
                dpg.add_separator()
                
                # Sweep parameters (Compacted horizontally)
                dpg.add_text("Frequency Sweep Controls", color=(150, 150, 150))
                with dpg.group(horizontal=True):
                    dpg.add_input_float(tag="sweep_f0_input", default_value=10.0, width=65, step=0)
                    dpg.add_text("Start (Hz)")
                    dpg.add_spacer(width=10)
                    dpg.add_input_float(tag="sweep_f1_input", default_value=500.0, width=65, step=0)
                    dpg.add_text("End (Hz)")
                with dpg.group(horizontal=True):
                    dpg.add_input_float(tag="sweep_dur_input", default_value=5.0, width=65, step=0)
                    dpg.add_text("Duration (s)")
                    dpg.add_spacer(width=10)
                    dpg.add_input_float(tag="sweep_amp_input", default_value=0.3, width=65, step=0)
                    dpg.add_text("Amp (g)")
                dpg.add_spacer(height=2)
                dpg.add_button(label="Trigger Sweep", callback=trigger_sweep_callback, width=-1, height=25)
                dpg.bind_item_theme(dpg.last_item(), "green_btn_theme")

            # Right Panel: Preview and Status
            with dpg.group():
                # Status panel
                with dpg.child_window(height=110, width=-1):
                    dpg.add_text("SIMULATOR RUNTIME STATUS", color=(100, 200, 255))
                    with dpg.group(horizontal=True):
                        dpg.add_text("Stream Status:")
                        dpg.add_text("IDLE", tag="status_stream_txt", color=(239, 68, 68))
                        dpg.add_spacer(width=20)
                        dpg.add_text("Scale:")
                        dpg.add_text("±4g", tag="status_fs_txt", color=(162, 222, 255))
                        
                    with dpg.group(horizontal=True):
                        dpg.add_text("Destination IP/Port:")
                        dpg.add_text("None", tag="status_dest_txt", color=(162, 222, 255))
                        
                    with dpg.group(horizontal=True):
                        dpg.add_text("Packets Sent:")
                        dpg.add_text("0", tag="status_seq_txt", color=(162, 222, 255))

                # Waveform Preview panel
                with dpg.child_window(height=-1, width=-1):
                    with dpg.plot(label="Waveform Preview (1 Cycle)", height=-1, width=-1, no_mouse_pos=True):
                        dpg.add_plot_axis(dpg.mvXAxis, label="Time (s)", tag="preview_x_axis")
                        with dpg.plot_axis(dpg.mvYAxis, label="Acceleration (g)", tag="preview_y_axis"):
                            dpg.add_line_series([], [], tag="preview_line")

    dpg.setup_dearpygui()
    dpg.show_viewport()
    dpg.set_primary_window("main", True)

    # Initial table rebuild and waveform render
    rebuild_components_table(active_axis)

    # Launch GUI sync helper thread
    threading.Thread(target=gui_update_thread_fn, daemon=True).start()

    # Hand over main thread execution to Dear PyGui window loop
    dpg.start_dearpygui()
    
    # GUI closed, clean up background loops and exit cleanly
    print("[CLEANUP] Stopping simulator streaming and MQTT threads...")
    with streaming_lock:
        streaming = False
    try:
        client.loop_stop()
        client.disconnect()
    except Exception:
        pass
        
    dpg.destroy_context()
    print("Exiting simulator.")
    os._exit(0)
