import os
import sys
import time
import threading
import dearpygui.dearpygui as dpg

try:
    from fleet_monitor.version import __version__
except Exception:
    try:
        from version import __version__
    except Exception:
        __version__ = "1.0"


DEFAULT_BROKER      = "127.0.0.1"
DEFAULT_PORT        = 1883
DEFAULT_BASE_UDP    = 12345

_service = None          # Global ref set in build_gui
_font_bold = None
_known_devices = set()   # Last rendered device set for dirty-check
_known_devices_ota = set()
_known_devices_config = set()
_table_lock = threading.Lock()
_icon_applied = False
_cached_viewport_title = ""
_cached_app_icon = ""


# ------------------------------------------------------------------ #
#  Resource helpers
# ------------------------------------------------------------------ #

def _resource_path(relative_path):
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
    base_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.abspath(os.path.join(base_dir, "..", "..", "assets", relative_path)),
        os.path.abspath(os.path.join(base_dir, "..", "assets", relative_path)),
        os.path.abspath(os.path.join(base_dir, "..", relative_path)),
        os.path.abspath(os.path.join(base_dir, relative_path)),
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


# ------------------------------------------------------------------ #
#  Log console
# ------------------------------------------------------------------ #

def handle_log_line(log_line):
    """Called from service thread — safely appends to DPG log container."""
    if not dpg.does_item_exist("log_container"):
        return
    try:
        dpg.add_text(log_line, parent="log_container")
        children = dpg.get_item_children("log_container", 1) or []
        if len(children) > 200:
            dpg.delete_item(children[0])
        dpg.set_y_scroll("log_container", -1.0)
    except Exception:
        pass


# ------------------------------------------------------------------ #
#  Button callbacks (defined at module level — no closure capture bug)
# ------------------------------------------------------------------ #

def _cb_toggle_mqtt(sender, app_data):
    if not _service:
        return
    if _service._running:
        _service.stop()
        dpg.configure_item("btn_connect_mqtt", label="CONNECT MQTT")
        dpg.set_value("lbl_mqtt_status", "DISCONNECTED")
        dpg.configure_item("lbl_mqtt_status", color=(239, 68, 68))
    else:
        usr = dpg.get_value("mqtt_username_input").strip()
        pwd = dpg.get_value("mqtt_password_input")
        if usr not in ("wvm_monitor", "CMTI") or pwd != "SMPM":
            dpg.set_value("lbl_mqtt_status", "AUTH FAILURE")
            dpg.configure_item("lbl_mqtt_status", color=(239, 68, 68))
            _service.log("MQTT connection aborted: Invalid MQTT Username or Password.")
            return

        _service.broker_ip   = dpg.get_value("broker_input").strip()
        _service.broker_port = int(dpg.get_value("port_input"))
        _service.base_udp_port = int(dpg.get_value("udp_port_input"))
        _service.mqtt_user   = usr
        _service.mqtt_pass   = pwd
        _service.local_ip    = _service._detect_local_ip()
        _service.start()
        dpg.configure_item("btn_connect_mqtt", label="DISCONNECT MQTT")
        dpg.set_value("lbl_mqtt_status", "CONNECTING...")
        dpg.configure_item("lbl_mqtt_status", color=(251, 191, 36))


def _cb_clear_logs(sender, app_data):
    if _service:
        _service.clear_logs()


def _cb_copy_logs(sender, app_data):
    if _service:
        _service.copy_logs()


def _cb_refresh_fleet(sender, app_data):
    """Force-evict stale devices and rebuild the fleet table immediately."""
    global _known_devices
    if not _service:
        return

    _service.log("[REFRESH] Manual fleet refresh triggered.")

    # 1. Stop streaming on any device that is stale right now
    removed = []
    with _service.devices_lock:
        for name, dev in list(_service.devices.items()):
            if dev.is_stale:
                try:
                    dev.stop_streaming()
                except Exception:
                    pass
                del _service.devices[name]
                removed.append(name)

    for name in removed:
        _service.log(f"[REFRESH] Evicted stale device '{name}'")

    # 2. Remove GUI rows for evicted devices
    with _table_lock:
        for name in removed:
            try:
                _remove_device_row(name)
            except Exception as e:
                _service.log(f"[REFRESH] Row removal error for {name}: {e}")

        # 3. Reconcile any rows that exist in GUI but not in service (ghost rows)
        with _service.devices_lock:
            live = set(_service.devices.keys())
        ghost = _known_devices - live
        for name in ghost:
            try:
                _remove_device_row(name)
            except Exception as e:
                _service.log(f"[REFRESH] Ghost row removal error for {name}: {e}")

        _known_devices = live.copy()

    # 4. Flash the button label briefly as visual confirmation
    if dpg.does_item_exist("btn_refresh_fleet"):
        dpg.configure_item("btn_refresh_fleet", label="REFRESHED")
        threading.Timer(
            1.0,
            lambda: dpg.configure_item("btn_refresh_fleet", label="REFRESH")
            if dpg.does_item_exist("btn_refresh_fleet") else None
        ).start()


# Per-device callbacks keyed by device name.
# Populated in _create_device_row(); no lambda closures.
_start_callbacks  = {}
_stop_callbacks   = {}
_axis_callbacks   = {}
_range_callbacks  = {}
_test_callbacks   = {}


def _make_device_callbacks(name):
    """Generate and register all callbacks for a device row."""
    def _start(s, a):
        if _service:
            _service.send_start(name)

    def _stop(s, a):
        if _service:
            _service.send_stop(name)

    def _axis(s, a):
        if _service:
            _service.send_axis(name, a)

    def _range(s, a):
        if _service:
            _service.send_range(name, a)

    def _test(s, a):
        if _service:
            _service.send_self_test(name)

    _start_callbacks[name]  = _start
    _stop_callbacks[name]   = _stop
    _axis_callbacks[name]   = _axis
    _range_callbacks[name]  = _range
    _test_callbacks[name]   = _test


def _remove_device_callbacks(name):
    for d in (_start_callbacks, _stop_callbacks, _axis_callbacks,
              _range_callbacks, _test_callbacks):
        d.pop(name, None)


# ------------------------------------------------------------------ #
#  Fleet table helpers
# ------------------------------------------------------------------ #

# ------------------------------------------------------------------ #
#  OTA Table & callback helpers
# ------------------------------------------------------------------ #

def _cb_browse_bin(sender, app_data):
    import tkinter as tk
    from tkinter import filedialog
    try:
        root = tk.Tk()
        root.withdraw()
        filepath = filedialog.askopenfilename(
            title="Select Firmware Binary",
            filetypes=[("Binary files", "*.bin"), ("All files", "*.*")]
        )
        root.destroy()
        if filepath:
            dpg.set_value("txt_ota_bin_path", filepath)
    except Exception as e:
        if _service:
            _service.log(f"[GUI] Browse error: {e}")

def _cb_update_server_port(sender, app_data):
    if _service:
        _service.ota_server_port = int(dpg.get_value("txt_ota_server_port"))

def _cb_ota_select_all(sender, app_data):
    global _known_devices_ota
    for name in _known_devices_ota:
        chk_tag = f"chk_ota_{name}"
        if dpg.does_item_exist(chk_tag):
            dpg.set_value(chk_tag, True)

def _cb_ota_clear_all(sender, app_data):
    global _known_devices_ota
    for name in _known_devices_ota:
        chk_tag = f"chk_ota_{name}"
        if dpg.does_item_exist(chk_tag):
            dpg.set_value(chk_tag, False)

def _cb_start_ota_updates(sender, app_data):
    if not _service:
        return

    bin_path = dpg.get_value("txt_ota_bin_path").strip()
    if not bin_path:
        _service.log("[!] OTA Error: Please select a firmware binary file first.")
        return
    if not os.path.exists(bin_path):
        _service.log(f"[!] OTA Error: Selected file does not exist: {bin_path}")
        return

    targets = []
    global _known_devices_ota
    for name in _known_devices_ota:
        chk_tag = f"chk_ota_{name}"
        if dpg.does_item_exist(chk_tag) and dpg.get_value(chk_tag):
            targets.append(name)

    if not targets:
        _service.log("[!] OTA Error: No devices selected for update.")
        return

    # Show confirmation popup centered
    vp_w = dpg.get_viewport_width() or 1280
    vp_h = dpg.get_viewport_height() or 720
    dpg.configure_item("ota_confirm_popup", show=True, pos=[(vp_w - 550) // 2, (vp_h - 120) // 2], width=550, height=120)

def _cb_start_ota_updates_confirmed(sender, app_data):
    dpg.configure_item("ota_confirm_popup", show=False)
    if not _service:
        return

    bin_path = dpg.get_value("txt_ota_bin_path").strip()
    directory = os.path.dirname(bin_path)
    filename = os.path.basename(bin_path)

    if not _service.start_ota_server(directory):
        return

    ota_url = f"http://{_service.local_ip}:{_service.ota_server_port}/{filename}"
    
    targets = []
    global _known_devices_ota
    for name in _known_devices_ota:
        chk_tag = f"chk_ota_{name}"
        if dpg.does_item_exist(chk_tag) and dpg.get_value(chk_tag):
            targets.append(name)

    _service.log(f"Initiating OTA update for devices: {', '.join(targets)}")

    def push_ota_thread():
        threads = []
        for name in targets:
            t = threading.Thread(target=_run_device_ota, args=(name, ota_url), name=f"ota_worker_{name}")
            t.start()
            threads.append(t)
        for t in threads:
            t.join()
        
        time.sleep(2.0)
        _service.log("OTA commands sent. Broadcasting STATUS refresh request...")
        for name in list(_service.devices.keys()):
            _service.publish_cmd(name, "STATUS")

    threading.Thread(target=push_ota_thread, daemon=True, name="OtaPusherMain").start()

def _run_device_ota(device_name, ota_url):
    dev = _service.devices.get(device_name)
    if not dev:
        return

    if dev.is_streaming:
        _service.log(f"[OTA → {device_name}] Device is streaming. Sending STOP...")
        _service.send_stop(device_name)
        for _ in range(10):
            time.sleep(0.5)
            if not dev.is_streaming:
                break
    
    _service.log(f"[OTA → {device_name}] Sending OTA command with URL: {ota_url}")
    _service.send_ota(device_name, ota_url)

def _create_ota_row(name):
    with dpg.table_row(parent="ota_table", tag=f"ota_row_{name}"):
        dpg.add_checkbox(default_value=False, tag=f"chk_ota_{name}")
        dpg.add_text(name, color=(100, 200, 255))
        dpg.add_text("—",       tag=f"ota_ip_{name}")
        dpg.add_text("UNKNOWN", tag=f"ota_state_{name}", color=(251, 191, 36))
        dpg.add_progress_bar(tag=f"ota_progress_{name}", default_value=0.0, overlay="0%", width=180)

def _remove_ota_row(name):
    tags = [
        f"ota_row_{name}", f"chk_ota_{name}", f"ota_ip_{name}", f"ota_state_{name}", f"ota_progress_{name}"
    ]
    for tag in tags:
        try:
            if dpg.does_item_exist(tag):
                dpg.delete_item(tag)
        except Exception:
            pass

# Config callbacks and row helpers
_reboot_callbacks = {}

def _make_config_callbacks(name):
    def _reboot(sender, app_data):
        if _service:
            _service.log(f"[MANUAL REBOOT] Requesting reboot for '{name}'...")
            _service.send_reboot(name)
            if dpg.does_item_exist(f"cfg_status_{name}"):
                dpg.set_value(f"cfg_status_{name}", "REBOOT SENT")
                dpg.configure_item(f"cfg_status_{name}", color=(96, 165, 250))
            
            # Evict device from registry after manual reboot for post-reboot rediscovery
            def manual_evict():
                time.sleep(1.0)
                with _service.devices_lock:
                    if name in _service.devices:
                        old_dev = _service.devices[name]
                        try:
                            old_dev.stop_streaming()
                        except Exception:
                            pass
                        del _service.devices[name]
                        _service.log(f"[CONFIG] Evicted device '{name}' after manual reboot")
            threading.Thread(target=manual_evict, daemon=True).start()
    _reboot_callbacks[name] = _reboot

def _remove_config_callbacks(name):
    _reboot_callbacks.pop(name, None)

def _create_config_row(name):
    _make_config_callbacks(name)
    with dpg.table_row(parent="config_table", tag=f"cfg_row_{name}"):
        dpg.add_checkbox(default_value=False, tag=f"chk_cfg_{name}")
        dpg.add_text(name, color=(100, 200, 255))
        dpg.add_text("—",       tag=f"cfg_ip_{name}")
        dpg.add_text("UNKNOWN", tag=f"cfg_state_{name}", color=(251, 191, 36))
        dpg.add_text("READY",   tag=f"cfg_status_{name}", color=(160, 160, 160))
        dpg.add_button(label="REBOOT", tag=f"btn_reboot_{name}", callback=_reboot_callbacks[name], width=65)
        if dpg.does_item_exist("red_btn_theme"):
            dpg.bind_item_theme(f"btn_reboot_{name}", "red_btn_theme")

def _remove_config_row(name):
    tags = [
        f"cfg_row_{name}", f"chk_cfg_{name}", f"cfg_ip_{name}", 
        f"cfg_state_{name}", f"cfg_status_{name}", f"btn_reboot_{name}"
    ]
    for tag in tags:
        try:
            if dpg.does_item_exist(tag):
                dpg.delete_item(tag)
        except Exception:
            pass
    _remove_config_callbacks(name)

def _cb_config_select_all(sender, app_data):
    global _known_devices_config
    for name in _known_devices_config:
        chk_tag = f"chk_cfg_{name}"
        if dpg.does_item_exist(chk_tag):
            dpg.set_value(chk_tag, True)

def _cb_config_clear_all(sender, app_data):
    global _known_devices_config
    for name in _known_devices_config:
        chk_tag = f"chk_cfg_{name}"
        if dpg.does_item_exist(chk_tag):
            dpg.set_value(chk_tag, False)

def _cb_write_configs(sender, app_data):
    if not _service:
        return

    import json
    config_json = dpg.get_value("txt_config_json").strip()
    if not config_json:
        _service.log("[!] Config Error: Config JSON is empty.")
        return

    try:
        json.loads(config_json)
    except Exception as e:
        _service.log(f"[!] Config Error: Invalid JSON syntax: {e}")
        return

    targets = []
    global _known_devices_config
    for name in _known_devices_config:
        chk_tag = f"chk_cfg_{name}"
        if dpg.does_item_exist(chk_tag) and dpg.get_value(chk_tag):
            targets.append(name)

    if not targets:
        _service.log("[!] Config Error: No devices selected.")
        return

    # Show confirmation popup centered
    vp_w = dpg.get_viewport_width() or 1280
    vp_h = dpg.get_viewport_height() or 720
    dpg.configure_item("config_confirm_popup", show=True, pos=[(vp_w - 550) // 2, (vp_h - 120) // 2], width=550, height=120)

def _cb_write_configs_confirmed(sender, app_data):
    dpg.configure_item("config_confirm_popup", show=False)
    if not _service:
        return

    config_json = dpg.get_value("txt_config_json").strip()
    
    # Save the config locally to persist last used SSID/password/broker settings
    try:
        with open("gui_config.json", "w") as f:
            f.write(config_json)
        _service.log("[CONFIG] Saved configuration payload to gui_config.json")
    except Exception as e:
        _service.log(f"[CONFIG] Failed to save gui_config.json locally: {e}")
    targets = []
    global _known_devices_config
    for name in _known_devices_config:
        chk_tag = f"chk_cfg_{name}"
        if dpg.does_item_exist(chk_tag) and dpg.get_value(chk_tag):
            targets.append(name)

    autoreboot = dpg.get_value("chk_config_autoreboot")
    _service.log(f"Writing NVS Config to devices: {', '.join(targets)} (Auto-reboot: {autoreboot})")

    def push_config_thread():
        for name in targets:
            if dpg.does_item_exist(f"cfg_status_{name}"):
                dpg.set_value(f"cfg_status_{name}", "WRITING...")
                dpg.configure_item(f"cfg_status_{name}", color=(251, 191, 36))

            # Send config
            success = _service.publish_config(name, config_json)
            
            if success:
                if dpg.does_item_exist(f"cfg_status_{name}"):
                    dpg.set_value(f"cfg_status_{name}", "WRITTEN")
                    dpg.configure_item(f"cfg_status_{name}", color=(34, 197, 94))
                
                if autoreboot:
                    time.sleep(1.0)
                    _service.log(f"[CONFIG] Auto-rebooting device '{name}' after config write...")
                    if dpg.does_item_exist(f"cfg_status_{name}"):
                        dpg.set_value(f"cfg_status_{name}", "REBOOTING...")
                        dpg.configure_item(f"cfg_status_{name}", color=(96, 165, 250))
                    _service.send_reboot(name)
                    
                    # Evict device from registry so it is clean-slated for rediscovery
                    time.sleep(1.0)
                    with _service.devices_lock:
                        if name in _service.devices:
                            old_dev = _service.devices[name]
                            try:
                                old_dev.stop_streaming()
                            except Exception:
                                pass
                            del _service.devices[name]
                            _service.log(f"[CONFIG] Evicted device '{name}' for post-reboot rediscovery")
            else:
                if dpg.does_item_exist(f"cfg_status_{name}"):
                    dpg.set_value(f"cfg_status_{name}", "WRITE FAILED")
                    dpg.configure_item(f"cfg_status_{name}", color=(239, 68, 68))

    threading.Thread(target=push_config_thread, daemon=True, name="ConfigPusher").start()

def _rebuild_table_columns():
    dpg.add_table_column(parent="fleet_table", label="Device Name",   width_fixed=True,  init_width_or_weight=160)
    dpg.add_table_column(parent="fleet_table", label="IP Address",    width_fixed=True,  init_width_or_weight=130)
    dpg.add_table_column(parent="fleet_table", label="State",         width_fixed=True,  init_width_or_weight=90)
    dpg.add_table_column(parent="fleet_table", label="RSSI",          width_fixed=True,  init_width_or_weight=80)
    dpg.add_table_column(parent="fleet_table", label="UDP Port",      width_fixed=True,  init_width_or_weight=80)
    dpg.add_table_column(parent="fleet_table", label="Packet Rate",   width_fixed=True,  init_width_or_weight=90)
    dpg.add_table_column(parent="fleet_table", label="Throughput",    width_fixed=True,  init_width_or_weight=90)
    dpg.add_table_column(parent="fleet_table", label="Lost",          width_fixed=True,  init_width_or_weight=110)
    dpg.add_table_column(parent="fleet_table", label="Jitter",        width_fixed=True,  init_width_or_weight=80)
    dpg.add_table_column(parent="fleet_table", label="Params",        width_fixed=True,  init_width_or_weight=100)
    dpg.add_table_column(parent="fleet_table", label="Actions",       width_stretch=True, init_width_or_weight=0)


def _create_device_row(name):
    """Add a new row to the fleet table for device `name`."""
    _make_device_callbacks(name)

    with dpg.table_row(parent="fleet_table", tag=f"row_{name}"):
        dpg.add_text(name, color=(100, 200, 255))
        dpg.add_text("—",       tag=f"ip_{name}")

        dpg.add_text("UNKNOWN", tag=f"state_{name}", color=(251, 191, 36))
        dpg.add_text("—",       tag=f"rssi_{name}")
        dpg.add_text("—",       tag=f"port_{name}")
        dpg.add_text("0 pk/s",  tag=f"rate_{name}")
        dpg.add_text("0 KB/s",  tag=f"tput_{name}")
        dpg.add_text("0 (0%)",  tag=f"loss_{name}")
        dpg.add_text("0 ms",    tag=f"jitter_{name}", color=(96, 165, 250))

        with dpg.group(horizontal=True):
            dpg.add_combo(
                ["X", "Y", "Z"], default_value="X",
                width=40, tag=f"axis_{name}",
                callback=_axis_callbacks[name],
            )
            dpg.add_combo(
                ["2", "4", "8", "16"], default_value="4",
                width=40, tag=f"range_{name}",
                callback=_range_callbacks[name],
            )

        with dpg.group(horizontal=True):
            dpg.add_button(label="START", width=50, tag=f"btn_start_{name}",
                           callback=_start_callbacks[name])
            if dpg.does_item_exist("green_btn_theme"):
                dpg.bind_item_theme(f"btn_start_{name}", "green_btn_theme")

            dpg.add_button(label="STOP",  width=50, tag=f"btn_stop_{name}",
                           callback=_stop_callbacks[name])
            if dpg.does_item_exist("red_btn_theme"):
                dpg.bind_item_theme(f"btn_stop_{name}", "red_btn_theme")

            dpg.add_button(label="TEST", width=44, tag=f"btn_test_{name}",
                           callback=_test_callbacks[name])


def _remove_device_row(name):
    """Remove the row and all tagged items for a device."""
    tags = [
        f"row_{name}",
        f"ip_{name}",
        f"state_{name}", f"rssi_{name}", f"port_{name}",
        f"rate_{name}", f"tput_{name}", f"loss_{name}", f"jitter_{name}",
        f"axis_{name}", f"range_{name}",
        f"btn_start_{name}", f"btn_stop_{name}", f"btn_test_{name}",
    ]
    for tag in tags:
        try:
            if dpg.does_item_exist(tag):
                dpg.delete_item(tag)
        except Exception:
            pass
    _remove_device_callbacks(name)


# ------------------------------------------------------------------ #
#  Main update loop (called every frame from main.py)
# ------------------------------------------------------------------ #

def update_ui(service):
    global _known_devices, _known_devices_ota, _known_devices_config, _icon_applied
    if not _icon_applied and _cached_viewport_title and _cached_app_icon:
        _icon_applied = True
        apply_windows_icon(_cached_viewport_title, _cached_app_icon)

    # 1 — MQTT status badge
    if service.mqtt_connected:
        if dpg.get_value("lbl_mqtt_status") != "CONNECTED":
            dpg.set_value("lbl_mqtt_status", "CONNECTED")
            dpg.configure_item("lbl_mqtt_status", color=(34, 197, 94))
            dpg.configure_item("btn_connect_mqtt", label="DISCONNECT MQTT")
    else:
        current_lbl = dpg.get_value("lbl_mqtt_status")
        if service.mqtt_auth_failed:
            if current_lbl != "AUTH FAILURE":
                dpg.set_value("lbl_mqtt_status", "AUTH FAILURE")
                dpg.configure_item("lbl_mqtt_status", color=(239, 68, 68))
                dpg.configure_item("btn_connect_mqtt", label="CONNECT MQTT")
        else:
            if current_lbl not in ("DISCONNECTED", "CONNECTING..."):
                dpg.set_value("lbl_mqtt_status", "DISCONNECTED")
                dpg.configure_item("lbl_mqtt_status", color=(239, 68, 68))
                dpg.configure_item("btn_connect_mqtt", label="CONNECT MQTT")

    # 2 — Sync device rows with service device registry
    with service.devices_lock:
        current = set(service.devices.keys())

    with _table_lock:
        # Add rows for newly discovered devices in fleet table
        for name in current - _known_devices:
            if dpg.does_item_exist("fleet_table"):
                try:
                    _create_device_row(name)
                except Exception as e:
                    service.log(f"[GUI] Error adding row for {name}: {e}")

        # Remove rows for stale/removed devices in fleet table
        for name in _known_devices - current:
            try:
                _remove_device_row(name)
            except Exception as e:
                service.log(f"[GUI] Error removing row for {name}: {e}")

        # Ghost-row guard: any tag in _known_devices whose row widget no longer exists
        dangling = {n for n in _known_devices if not dpg.does_item_exist(f"row_{n}")}
        for name in dangling:
            _remove_device_callbacks(name)

        _known_devices = (current | _known_devices) - dangling
        _known_devices = current.copy()

        # Sync device rows in OTA table
        for name in current - _known_devices_ota:
            if dpg.does_item_exist("ota_table"):
                try:
                    _create_ota_row(name)
                except Exception as e:
                    service.log(f"[GUI] Error adding OTA row for {name}: {e}")

        for name in _known_devices_ota - current:
            try:
                _remove_ota_row(name)
            except Exception as e:
                service.log(f"[GUI] Error removing OTA row for {name}: {e}")

        dangling_ota = {n for n in _known_devices_ota if not dpg.does_item_exist(f"ota_row_{n}")}
        _known_devices_ota = (current | _known_devices_ota) - dangling_ota
        _known_devices_ota = current.copy()

        # Sync device rows in Config table
        for name in current - _known_devices_config:
            if dpg.does_item_exist("config_table"):
                try:
                    _create_config_row(name)
                except Exception as e:
                    service.log(f"[GUI] Error adding Config row for {name}: {e}")

        for name in _known_devices_config - current:
            try:
                _remove_config_row(name)
            except Exception as e:
                service.log(f"[GUI] Error removing Config row for {name}: {e}")

        dangling_cfg = {n for n in _known_devices_config if not dpg.does_item_exist(f"cfg_row_{n}")}
        _known_devices_config = (current | _known_devices_config) - dangling_cfg
        _known_devices_config = current.copy()

    # 2b — Live device count label
    n_dev = len(current)
    n_stream = sum(
        1 for n in current
        if hasattr(service.devices.get(n), "is_streaming") and service.devices[n].is_streaming
    )
    if dpg.does_item_exist("lbl_device_count"):
        dpg.set_value(
            "lbl_device_count",
            f"{n_dev} device{'s' if n_dev != 1 else ''}  |  {n_stream} streaming"
        )

    # 3 — Update metrics cells in place
    with service.devices_lock:
        snapshot = {n: d for n, d in service.devices.items()}

    for name, dev in snapshot.items():
        if not dpg.does_item_exist(f"row_{name}"):
            continue
        try:
            import time as _time
            age_sec = int(_time.time() - dev.last_seen)

            # IP Address
            dpg.set_value(f"ip_{name}", dev.ip_address)

            # State — colour-coded; orange-red if going stale
            state_txt = dev.state
            if age_sec > 15:
                state_txt = f"{dev.state}  [{age_sec}s]"
            dpg.set_value(f"state_{name}", state_txt)

            if age_sec > 20:
                state_color = (200, 100, 50)   # amber-red: nearly stale
            elif dev.state == "STREAMING":
                state_color = (80, 210, 110)   # green
            else:
                state_color = (220, 175, 60)   # amber: idle/unknown

            dpg.configure_item(f"state_{name}", color=state_color)

            # Signal
            dpg.set_value(f"rssi_{name}", f"{dev.rssi} dBm")

            # Port
            dpg.set_value(f"port_{name}", str(dev.udp_port))

            # Streaming metrics (safe read — no lock needed for display values)
            dpg.set_value(f"rate_{name}",   f"{dev.packet_rate:.0f} pk/s")
            dpg.set_value(f"tput_{name}",   f"{dev.throughput_kbps:.1f} KB/s")
            dpg.set_value(f"jitter_{name}", f"{dev.jitter_ms:.2f} ms")

            loss_label = f"{dev.lost_packets} ({dev.loss_pct:.1f}%)"
            dpg.set_value(f"loss_{name}", loss_label)
            loss_color = (220, 70, 70) if dev.lost_packets > 0 else (160, 160, 160)
            dpg.configure_item(f"loss_{name}", color=loss_color)

            # Enable/disable START and STOP based on streaming state
            if dev.is_streaming or dev.state == "STREAMING":
                dpg.configure_item(f"btn_start_{name}", enabled=False)
                dpg.configure_item(f"btn_stop_{name}",  enabled=True)
            else:
                dpg.configure_item(f"btn_start_{name}", enabled=True)
                dpg.configure_item(f"btn_stop_{name}",  enabled=False)

            # Update OTA table cells
            if dpg.does_item_exist(f"ota_row_{name}"):
                dpg.set_value(f"ota_ip_{name}", dev.ip_address)
                dpg.set_value(f"ota_state_{name}", dev.state)
                
                if dev.state == "OTA_UPDATING":
                    dpg.configure_item(f"ota_state_{name}", color=(96, 165, 250))
                elif dev.state == "OTA_DONE":
                    dpg.configure_item(f"ota_state_{name}", color=(34, 197, 94))
                elif dev.state == "OTA_FAILED":
                    dpg.configure_item(f"ota_state_{name}", color=(239, 68, 68))
                else:
                    dpg.configure_item(f"ota_state_{name}", color=(220, 175, 60))

                val = dev.ota_progress / 100.0
                dpg.set_value(f"ota_progress_{name}", val)
                dpg.configure_item(f"ota_progress_{name}", overlay=f"{dev.ota_progress}%")

            # Update Config table cells
            if dpg.does_item_exist(f"cfg_row_{name}"):
                dpg.set_value(f"cfg_ip_{name}", dev.ip_address)
                dpg.set_value(f"cfg_state_{name}", dev.state)
                
                # Color code device state
                if age_sec > 20:
                    state_color = (200, 100, 50)
                elif dev.state == "STREAMING":
                    state_color = (80, 210, 110)
                else:
                    state_color = (220, 175, 60)
                dpg.configure_item(f"cfg_state_{name}", color=state_color)

        except Exception:
            pass  # Row may be mid-rebuild; skip silently


# ------------------------------------------------------------------ #
#  GUI construction
# ------------------------------------------------------------------ #

def build_gui(service):
    global _service, _font_bold, _known_devices, _known_devices_ota, _known_devices_config
    _service = service
    _known_devices = set()
    _known_devices_ota = set()
    _known_devices_config = set()
    service.log_callback = handle_log_line

    import json
    config_file_path = "gui_config.json"
    loaded_config = None
    default_json = ""
    
    if os.path.exists(config_file_path):
        try:
            with open(config_file_path, "r") as f:
                default_json = f.read()
            loaded_config = json.loads(default_json)
        except Exception:
            pass

    local_ip = service.local_ip if service else "127.0.0.1"
    
    broker_ip = DEFAULT_BROKER
    broker_port = DEFAULT_PORT
    base_udp_port = DEFAULT_BASE_UDP
    
    if loaded_config:
        broker_url = loaded_config.get("broker", "")
        if "://" in broker_url:
            broker_url = broker_url.split("://")[1]
        if ":" in broker_url:
            parts = broker_url.split(":")
            broker_ip = parts[0]
            try:
                broker_port = int(parts[1])
            except ValueError:
                pass
        elif broker_url:
            broker_ip = broker_url
        
        try:
            base_udp_port = int(loaded_config.get("udp_port", DEFAULT_BASE_UDP))
        except ValueError:
            pass

    if not default_json:
        default_json = f'{{\n  "ssid": "WINSDC-20",\n  "pass": "#1A2B3C4D#",\n  "broker": "mqtt://{local_ip}:1883",\n  "udp_ip": "{local_ip}",\n  "udp_port": 12345,\n  "meas_int": 60,\n  "str_dur": 10,\n  "idle_to": 30\n}}'

    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("wvm.fleet.monitor.controller")
        except Exception:
            pass

    dpg.create_context()
    app_icon_ico = _resource_path("fleet_monitoring_logo.ico")
    app_icon_png = _resource_path("fleet_monitoring_logo.png")
    app_icon = app_icon_ico if (os.name == "nt" and os.path.exists(app_icon_ico)) else (app_icon_png if os.path.exists(app_icon_png) else "")

    viewport_title = f"WVM Multi-Device Fleet Manager v{__version__}"
    global _cached_viewport_title, _cached_app_icon
    _cached_viewport_title = viewport_title
    _cached_app_icon = app_icon

    dpg.create_viewport(
        title=viewport_title,
        width=1280, height=720, resizable=True,
        small_icon=app_icon,
        large_icon=app_icon,
    )

    # Fonts
    font_reg_path  = _resource_path(os.path.join("fonts", "JetBrainsMono-Regular.ttf"))
    font_bold_path = _resource_path(os.path.join("fonts", "JetBrainsMono-Bold.ttf"))
    try:
        reg = dpg.add_font_registry()
        if os.path.exists(font_reg_path):
            dpg.bind_font(dpg.add_font(font_reg_path, 16, parent=reg))
        if os.path.exists(font_bold_path):
            _font_bold = dpg.add_font(font_bold_path, 18, parent=reg)
    except Exception as e:
        print(f"[FONT] {e}")

    # ── Global theme ──────────────────────────────────────────────────
    with dpg.theme(tag="global_theme"):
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

            # ── ZERO rounding everywhere — flat and sharp ──────────────
            dpg.add_theme_style(dpg.mvStyleVar_FrameRounding,    0, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_GrabRounding,     0, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_WindowRounding,   0, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_ChildRounding,    0, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_PopupRounding,    0, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_ScrollbarRounding, 0, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_TabRounding,      0, category=dpg.mvThemeCat_Core)

            # ── Tight spacing ──────────────────────────────────────────
            dpg.add_theme_style(dpg.mvStyleVar_FrameBorderSize,  1, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_ItemSpacing,      8, 4, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_CellPadding,      6, 3, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_FramePadding,     5, 3, category=dpg.mvThemeCat_Core)

    # ── Action button themes ───────────────────────────────────────────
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

    dpg.bind_theme("global_theme")

    # ---- Confirmation Popups ----
    # OTA Confirmation
    with dpg.window(label="Confirm OTA Update", modal=True, show=False, tag="ota_confirm_popup", no_resize=True, no_move=True):
        dpg.add_text("Are you sure you want to flash the selected devices with the new firmware?")
        dpg.add_spacer(height=8)
        with dpg.group(horizontal=True):
            dpg.add_button(label="Proceed", callback=_cb_start_ota_updates_confirmed, width=80)
            if dpg.does_item_exist("green_btn_theme"):
                dpg.bind_item_theme(dpg.last_item(), "green_btn_theme")
            dpg.add_button(label="Cancel", callback=lambda: dpg.configure_item("ota_confirm_popup", show=False), width=80)

    # Config Confirmation
    with dpg.window(label="Confirm Config Write", modal=True, show=False, tag="config_confirm_popup", no_resize=True, no_move=True):
        dpg.add_text("Are you sure you want to write the NVS configuration to the selected devices?")
        dpg.add_spacer(height=8)
        with dpg.group(horizontal=True):
            dpg.add_button(label="Proceed", callback=_cb_write_configs_confirmed, width=80)
            if dpg.does_item_exist("green_btn_theme"):
                dpg.bind_item_theme(dpg.last_item(), "green_btn_theme")
            dpg.add_button(label="Cancel", callback=lambda: dpg.configure_item("config_confirm_popup", show=False), width=80)

    # ---- Layout ----
    with dpg.window(tag="main", label=f"WVM Fleet Controller v{__version__}", no_scrollbar=True, show=True):

        # TOP BAR — connection controls
        with dpg.child_window(height=68, border=False):
            with dpg.group(horizontal=True):
                with dpg.group():
                    dpg.add_text("Broker IP", color=(160, 160, 160))
                    dpg.add_input_text(default_value=broker_ip, tag="broker_input", width=135)
                dpg.add_spacer(width=8)
                with dpg.group():
                    dpg.add_text("Port", color=(160, 160, 160))
                    dpg.add_input_int(default_value=broker_port, tag="port_input", step=0, width=60)
                dpg.add_spacer(width=8)
                with dpg.group():
                    dpg.add_text("Base UDP Port", color=(160, 160, 160))
                    dpg.add_input_int(default_value=base_udp_port, tag="udp_port_input", step=0, width=75)
                dpg.add_spacer(width=8)
                with dpg.group():
                    dpg.add_text("MQTT Username", color=(160, 160, 160))
                    dpg.add_input_text(default_value="wvm_monitor", tag="mqtt_username_input", width=110)
                dpg.add_spacer(width=8)
                with dpg.group():
                    dpg.add_text("MQTT Password", color=(160, 160, 160))
                    dpg.add_input_text(default_value="SMPM", tag="mqtt_password_input", password=True, width=110)
                dpg.add_spacer(width=16)
                with dpg.group():
                    dpg.add_text("MQTT", color=(160, 160, 160))
                    dpg.add_text("DISCONNECTED", tag="lbl_mqtt_status", color=(239, 68, 68))
                dpg.add_spacer(width=12)
                with dpg.group():
                    dpg.add_text(" ", color=(0, 0, 0))  # vertical align spacer
                    dpg.add_button(
                        label="CONNECT MQTT", tag="btn_connect_mqtt",
                        callback=_cb_toggle_mqtt, width=155,
                    )

        dpg.add_separator()
        dpg.add_spacer(height=3)

        # Tab Bar containing Fleet Monitor and OTA updates
        with dpg.tab_bar(tag="main_tabs"):
            with dpg.tab(label="Fleet Monitor", tag="tab_monitor"):
                # FLEET TABLE PANEL — header row with title + refresh button
                with dpg.group(horizontal=True):
                    dpg.add_text("ACTIVE WVM FLEET", color=(100, 200, 255))
                    if _font_bold:
                        dpg.bind_item_font(dpg.last_item(), _font_bold)
                    dpg.add_spacer(width=10)
                    dpg.add_button(
                        label="REFRESH", tag="btn_refresh_fleet",
                        callback=_cb_refresh_fleet, width=80,
                    )
                    dpg.add_spacer(width=8)
                    dpg.add_text("", tag="lbl_device_count", color=(110, 110, 120))

                with dpg.child_window(height=-200, border=True):
                    with dpg.table(
                        tag="fleet_table",
                        header_row=True,
                        borders_innerH=True, borders_outerH=True,
                        borders_innerV=True, borders_outerV=True,
                        resizable=True,
                        policy=dpg.mvTable_SizingFixedFit,
                    ):
                        _rebuild_table_columns()

            with dpg.tab(label="OTA Updates", tag="tab_ota"):
                with dpg.group(horizontal=True):
                    # LEFT PANEL: Configuration
                    with dpg.child_window(width=360, height=-200, border=True):
                        dpg.add_text("OTA UPDATE CONFIGURATION", color=(100, 200, 255))
                        if _font_bold:
                            dpg.bind_item_font(dpg.last_item(), _font_bold)
                        dpg.add_spacer(height=8)
                        
                        dpg.add_text("Firmware Binary File:", color=(160, 160, 160))
                        with dpg.group(horizontal=True):
                            dpg.add_input_text(tag="txt_ota_bin_path", width=250)
                            dpg.add_button(label="Browse", callback=_cb_browse_bin, width=70)
                        
                        dpg.add_spacer(height=12)
                        dpg.add_text("HTTP Server Port:", color=(160, 160, 160))
                        dpg.add_input_int(default_value=8082, tag="txt_ota_server_port", step=0, width=100, callback=_cb_update_server_port)
                        
                        dpg.add_spacer(height=24)
                        dpg.add_button(
                            label="START OTA UPDATE", tag="btn_start_ota",
                            callback=_cb_start_ota_updates, width=-1, height=45
                        )
                        if dpg.does_item_exist("green_btn_theme"):
                            dpg.bind_item_theme("btn_start_ota", "green_btn_theme")
                    
                    # RIGHT PANEL: Target selection and progress
                    with dpg.child_window(width=-1, height=-200, border=True):
                        with dpg.group(horizontal=True):
                            dpg.add_text("SELECT DEVICES FOR UPDATE", color=(100, 200, 255))
                            if _font_bold:
                                dpg.bind_item_font(dpg.last_item(), _font_bold)
                            dpg.add_spacer(width=20)
                            dpg.add_button(label="SELECT ALL", callback=_cb_ota_select_all, width=90)
                            dpg.add_button(label="CLEAR ALL", callback=_cb_ota_clear_all, width=90)

                        dpg.add_spacer(height=8)
                        with dpg.table(
                            tag="ota_table",
                            header_row=True,
                            borders_innerH=True, borders_outerH=True,
                            borders_innerV=True, borders_outerV=True,
                            resizable=True,
                            policy=dpg.mvTable_SizingFixedFit,
                        ):
                            dpg.add_table_column(parent="ota_table", label="Update?",       width_fixed=True,  init_width_or_weight=65)
                            dpg.add_table_column(parent="ota_table", label="Device Name",   width_fixed=True,  init_width_or_weight=160)
                            dpg.add_table_column(parent="ota_table", label="IP Address",    width_fixed=True,  init_width_or_weight=130)
                            dpg.add_table_column(parent="ota_table", label="State",         width_fixed=True,  init_width_or_weight=90)
                            dpg.add_table_column(parent="ota_table", label="OTA Progress",  width_fixed=True,  init_width_or_weight=200)

            with dpg.tab(label="Config", tag="tab_config"):
                with dpg.group(horizontal=True):
                    # LEFT PANEL: Configuration Inputs / JSON
                    with dpg.child_window(width=380, height=-200, border=True):
                        dpg.add_text("NVS CONFIGURATION", color=(100, 200, 255))
                        if _font_bold:
                            dpg.bind_item_font(dpg.last_item(), _font_bold)
                        dpg.add_spacer(height=8)
                        
                        dpg.add_text("Editable JSON Payload:", color=(160, 160, 160))
                        dpg.add_input_text(multiline=True, tag="txt_config_json", width=-1, height=220, default_value=default_json)
                        
                        dpg.add_spacer(height=12)
                        dpg.add_checkbox(label="Auto-reboot on write?", default_value=True, tag="chk_config_autoreboot")
                            
                        dpg.add_spacer(height=12)
                        dpg.add_button(
                            label="WRITE NVS CONFIG", tag="btn_write_config",
                            callback=_cb_write_configs, width=-1, height=40
                        )
                        if dpg.does_item_exist("green_btn_theme"):
                            dpg.bind_item_theme("btn_write_config", "green_btn_theme")

                    # RIGHT PANEL: Target selection and write status
                    with dpg.child_window(width=-1, height=-200, border=True):
                        with dpg.group(horizontal=True):
                            dpg.add_text("SELECT DEVICES FOR CONFIG", color=(100, 200, 255))
                            if _font_bold:
                                dpg.bind_item_font(dpg.last_item(), _font_bold)
                            dpg.add_spacer(width=20)
                            dpg.add_button(label="SELECT ALL", callback=_cb_config_select_all, width=90)
                            dpg.add_button(label="CLEAR ALL", callback=_cb_config_clear_all, width=90)

                        dpg.add_spacer(height=8)
                        with dpg.table(
                            tag="config_table",
                            header_row=True,
                            borders_innerH=True, borders_outerH=True,
                            borders_innerV=True, borders_outerV=True,
                            resizable=True,
                            policy=dpg.mvTable_SizingFixedFit,
                        ):
                            dpg.add_table_column(parent="config_table", label="Select?",     width_fixed=True,  init_width_or_weight=65)
                            dpg.add_table_column(parent="config_table", label="Device Name",   width_fixed=True,  init_width_or_weight=160)
                            dpg.add_table_column(parent="config_table", label="IP Address",    width_fixed=True,  init_width_or_weight=130)
                            dpg.add_table_column(parent="config_table", label="State",         width_fixed=True,  init_width_or_weight=90)
                            dpg.add_table_column(parent="config_table", label="Config Status",  width_fixed=True,  init_width_or_weight=140)
                            dpg.add_table_column(parent="config_table", label="Actions",       width_stretch=True, init_width_or_weight=0)
 
        dpg.add_spacer(height=4)

        # LOG CONSOLE
        with dpg.group(horizontal=True):
            dpg.add_text("FLEET LOG CONSOLE", color=(100, 200, 255))
            if _font_bold:
                dpg.bind_item_font(dpg.last_item(), _font_bold)
            dpg.add_spacer(width=14)
            dpg.add_button(label="COPY", callback=_cb_copy_logs, width=60)
            dpg.add_button(label="CLEAR", callback=_cb_clear_logs, width=60)

        with dpg.child_window(tag="log_container", width=-1, height=-1):
            with service.logs_lock:
                for line in service.logs_list:
                    dpg.add_text(line)
            dpg.set_y_scroll("log_container", -1.0)

    dpg.set_primary_window("main", True)
    dpg.setup_dearpygui()
    if app_icon and os.path.exists(app_icon):
        try:
            dpg.set_viewport_small_icon(app_icon)
            dpg.set_viewport_large_icon(app_icon)
        except Exception:
            pass
    dpg.show_viewport()
    apply_windows_icon(viewport_title, app_icon)
    
    # Auto-connect if a saved configuration is loaded
    if loaded_config:
        _cb_toggle_mqtt(None, None)
        
    dpg.set_primary_window("main", True)
