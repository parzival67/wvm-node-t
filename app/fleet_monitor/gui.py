import os
import sys
import time
import threading
import dearpygui.dearpygui as dpg

DEFAULT_BROKER      = "192.168.137.1"
DEFAULT_PORT        = 1883
DEFAULT_BASE_UDP    = 12345

_service = None          # Global ref set in build_gui
_font_bold = None
_known_devices = set()   # Last rendered device set for dirty-check
_table_lock = threading.Lock()


# ------------------------------------------------------------------ #
#  Resource helpers
# ------------------------------------------------------------------ #

def _resource_path(relative_path):
    try:
        base = sys._MEIPASS
    except AttributeError:
        base = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    return os.path.join(base, relative_path)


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
    if _service.mqtt_connected:
        _service.stop()
        dpg.configure_item("btn_connect_mqtt", label="CONNECT MQTT")
        dpg.set_value("lbl_mqtt_status", "DISCONNECTED")
        dpg.configure_item("lbl_mqtt_status", color=(239, 68, 68))
    else:
        _service.broker_ip   = dpg.get_value("broker_input").strip()
        _service.broker_port = int(dpg.get_value("port_input"))
        _service.base_udp_port = int(dpg.get_value("udp_port_input"))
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
_cal_callbacks    = {}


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

    def _cal(s, a):
        if _service:
            _service.send_calibrate(name)

    _start_callbacks[name]  = _start
    _stop_callbacks[name]   = _stop
    _axis_callbacks[name]   = _axis
    _range_callbacks[name]  = _range
    _test_callbacks[name]   = _test
    _cal_callbacks[name]    = _cal


def _remove_device_callbacks(name):
    for d in (_start_callbacks, _stop_callbacks, _axis_callbacks,
              _range_callbacks, _test_callbacks, _cal_callbacks):
        d.pop(name, None)


# ------------------------------------------------------------------ #
#  Fleet table helpers
# ------------------------------------------------------------------ #

def _rebuild_table_columns():
    dpg.add_table_column(parent="fleet_table", label="Device Name",   width_fixed=True,  init_width_or_weight=160)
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
            dpg.add_button(label="CAL",  width=38, tag=f"btn_cal_{name}",
                           callback=_cal_callbacks[name])


def _remove_device_row(name):
    """Remove the row and all tagged items for a device."""
    tags = [
        f"row_{name}",
        f"state_{name}", f"rssi_{name}", f"port_{name}",
        f"rate_{name}", f"tput_{name}", f"loss_{name}", f"jitter_{name}",
        f"axis_{name}", f"range_{name}",
        f"btn_start_{name}", f"btn_stop_{name}", f"btn_test_{name}", f"btn_cal_{name}",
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
    global _known_devices

    # 1 — MQTT status badge
    if service.mqtt_connected:
        if dpg.get_value("lbl_mqtt_status") != "CONNECTED":
            dpg.set_value("lbl_mqtt_status", "CONNECTED")
            dpg.configure_item("lbl_mqtt_status", color=(34, 197, 94))
            dpg.configure_item("btn_connect_mqtt", label="DISCONNECT MQTT")
    else:
        current_lbl = dpg.get_value("lbl_mqtt_status")
        if current_lbl not in ("DISCONNECTED", "CONNECTING..."):
            dpg.set_value("lbl_mqtt_status", "DISCONNECTED")
            dpg.configure_item("lbl_mqtt_status", color=(239, 68, 68))
            dpg.configure_item("btn_connect_mqtt", label="CONNECT MQTT")

    # 2 — Sync device rows with service device registry
    with service.devices_lock:
        current = set(service.devices.keys())

    with _table_lock:
        # Add rows for newly discovered devices
        for name in current - _known_devices:
            if dpg.does_item_exist("fleet_table"):
                try:
                    _create_device_row(name)
                except Exception as e:
                    service.log(f"[GUI] Error adding row for {name}: {e}")

        # Remove rows for stale/removed devices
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
            if dev.is_streaming:
                dpg.configure_item(f"btn_start_{name}", enabled=False)
                dpg.configure_item(f"btn_stop_{name}",  enabled=True)
            else:
                dpg.configure_item(f"btn_start_{name}", enabled=True)
                dpg.configure_item(f"btn_stop_{name}",  enabled=False)

        except Exception:
            pass  # Row may be mid-rebuild; skip silently


# ------------------------------------------------------------------ #
#  GUI construction
# ------------------------------------------------------------------ #

def build_gui(service):
    global _service, _font_bold, _known_devices
    _service = service
    _known_devices = set()
    service.log_callback = handle_log_line

    dpg.create_context()
    dpg.create_viewport(
        title="WVM Multi-Device Fleet Manager",
        width=1280, height=720, resizable=True,
    )

    # Fonts
    font_reg_path  = _resource_path(os.path.join("fonts", "JetBrainsMono-Regular.ttf"))
    font_bold_path = _resource_path(os.path.join("fonts", "JetBrainsMono-Bold.ttf"))
    try:
        reg = dpg.add_font_registry()
        if os.path.exists(font_reg_path):
            dpg.bind_font(dpg.add_font(font_reg_path, 14, parent=reg))
        if os.path.exists(font_bold_path):
            _font_bold = dpg.add_font(font_bold_path, 15, parent=reg)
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

    # ---- Layout ----
    with dpg.window(tag="main", label="WVM Fleet Controller", no_scrollbar=True):

        # TOP BAR — connection controls
        with dpg.child_window(height=68, border=False):
            with dpg.group(horizontal=True):
                with dpg.group():
                    dpg.add_text("Broker IP", color=(160, 160, 160))
                    dpg.add_input_text(default_value=DEFAULT_BROKER, tag="broker_input", width=170)
                dpg.add_spacer(width=8)
                with dpg.group():
                    dpg.add_text("Port", color=(160, 160, 160))
                    dpg.add_input_int(default_value=DEFAULT_PORT, tag="port_input", step=0, width=70)
                dpg.add_spacer(width=8)
                with dpg.group():
                    dpg.add_text("Base UDP Port", color=(160, 160, 160))
                    dpg.add_input_int(default_value=DEFAULT_BASE_UDP, tag="udp_port_input", step=0, width=90)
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

    dpg.setup_dearpygui()
    dpg.show_viewport()
    dpg.set_primary_window("main", True)
