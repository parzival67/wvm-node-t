import os
import sys
import sqlite3
import hashlib
import secrets
import dearpygui.dearpygui as dpg

# Hardcoded Access Credentials Default Seeding
AUTH_USER = "CMTI"
AUTH_PASS = "SMPM"

DB_FILE = os.path.abspath(os.path.join(os.path.dirname(__file__), "users.db"))
_service = None

def _hash_password(password, salt=None):
    if not salt:
        salt = secrets.token_hex(16)
    # Using PBKDF2-HMAC-SHA256 with 100,000 iterations for secure password storage
    pwd_hash = hashlib.pbkdf2_hmac(
        'sha256',
        password.encode('utf-8'),
        salt.encode('utf-8'),
        100000
    ).hex()
    return salt, pwd_hash

def _init_database():
    """Create local SQLite database if not exists and seed/migrate default user."""
    try:
        conn = sqlite3.connect(DB_FILE)
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                username TEXT PRIMARY KEY,
                password_hash TEXT NOT NULL,
                salt TEXT NOT NULL
            );
        """)
        conn.commit()
        
        # Check if default user exists
        cursor.execute("SELECT password_hash, salt FROM users WHERE username = ?", (AUTH_USER,))
        row = cursor.fetchone()
        if not row:
            salt, pwd_hash = _hash_password(AUTH_PASS)
            cursor.execute("INSERT INTO users (username, password_hash, salt) VALUES (?, ?, ?)",
                           (AUTH_USER, pwd_hash, salt))
            conn.commit()
        else:
            # Check if default user CMTI has the old SHA-256 hash, and migrate if so
            stored_hash, salt = row
            old_hash = hashlib.sha256((AUTH_PASS + salt).encode('utf-8')).hexdigest()
            if stored_hash == old_hash:
                new_salt, new_hash = _hash_password(AUTH_PASS)
                cursor.execute("UPDATE users SET password_hash = ?, salt = ? WHERE username = ?",
                               (new_hash, new_salt, AUTH_USER))
                conn.commit()
                print("[AUTH] Successfully migrated default user 'CMTI' to PBKDF2-HMAC-SHA256")
        conn.close()
    except Exception as e:
        print(f"[AUTH DB INIT ERROR] {e}")

def _cb_login(sender, app_data):
    username = dpg.get_value("login_username").strip()
    password = dpg.get_value("login_password")
    
    authenticated = False
    try:
        conn = sqlite3.connect(DB_FILE)
        cursor = conn.cursor()
        cursor.execute("SELECT password_hash, salt FROM users WHERE username = ?", (username,))
        row = cursor.fetchone()
        conn.close()
        
        if row:
            stored_hash, salt = row
            _, computed_hash = _hash_password(password, salt)
            if computed_hash == stored_hash:
                authenticated = True
    except Exception as e:
        print(f"[AUTH DB LOGIN ERROR] {e}")
        
    if authenticated:
        # Hide login interface
        if dpg.does_item_exist("login_root"):
            dpg.configure_item("login_root", show=False)
        if dpg.does_item_exist("login_card"):
            dpg.configure_item("login_card", show=False)
            
        # Show main dashboard
        if dpg.does_item_exist("main"):
            dpg.configure_item("main", show=True)
            dpg.set_primary_window("main", True)
            
        # Clean up resize callback
        dpg.set_viewport_resize_callback(None)
    else:
        dpg.set_value("login_error_msg", "Invalid Username or Password!")
        dpg.configure_item("login_error_msg", color=(239, 68, 68))

def _on_viewport_resize():
    """Position the login card exactly in the center of the viewport."""
    if dpg.does_item_exist("login_card"):
        vp_w = dpg.get_viewport_width() or 1280
        vp_h = dpg.get_viewport_height() or 720
        card_w = 390
        card_h = 380
        dpg.configure_item(
            "login_card", 
            pos=[(vp_w - card_w) // 2, (vp_h - card_h) // 2],
            width=card_w,
            height=card_h
        )

def _resource_path(relative_path):
    try:
        base = sys._MEIPASS
        return os.path.join(base, relative_path)
    except AttributeError:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        path_in_assets = os.path.abspath(os.path.join(base_dir, "..", "..", "assets", relative_path))
        if os.path.exists(path_in_assets):
            return path_in_assets
        path_sibling = os.path.abspath(os.path.join(base_dir, "..", relative_path))
        if os.path.exists(path_sibling):
            return path_sibling
        return os.path.join(base_dir, relative_path)

def build_login_gui(service):
    global _service
    _service = service
    
    # Initialize the local database file
    _init_database()
    
    # Resolve and load premium font assets with large sizes
    font_bold = _resource_path("fonts/JetBrainsMono-Bold.ttf")
    font_reg = _resource_path("fonts/JetBrainsMono-Regular.ttf")
    
    font_title = None
    font_input = None
    font_button = None
    font_icon = None
    
    try:
        reg = dpg.add_font_registry()
        if os.path.exists(font_bold):
            font_title = dpg.add_font(font_bold, 30, parent=reg)
            font_button = dpg.add_font(font_bold, 18, parent=reg)
        if os.path.exists(font_reg):
            font_input = dpg.add_font(font_reg, 16, parent=reg)
            
        # Load Segoe UI Symbol for icons on Windows
        if os.path.exists("C:\\Windows\\Fonts\\seguisym.ttf"):
            with dpg.font("C:\\Windows\\Fonts\\seguisym.ttf", 18, parent=reg) as f_icon:
                dpg.add_font_chars([0x1F464, 0x1F512, 0x1F441])  # 👤, 🔒, and 👁
                font_icon = f_icon
    except Exception as e:
        print(f"[AUTH FONT ERROR] {e}")

    # ── Login Background Canvas ─────────────────────────────────────────
    with dpg.window(
        tag="login_root", 
        no_scrollbar=True, 
        no_title_bar=True, 
        no_resize=True, 
        no_move=True
    ):
        pass
    
    with dpg.theme(tag="login_root_theme"):
        with dpg.theme_component(dpg.mvAll):
            dpg.add_theme_color(dpg.mvThemeCol_WindowBg, (10, 10, 12))  # Obsidian dark canvas background
    dpg.bind_item_theme("login_root", "login_root_theme")

    # ── Login Card (Floating Window) ────────────────────────────────────
    with dpg.window(
        tag="login_card", 
        label="LOGIN", 
        no_scrollbar=True, 
        no_title_bar=True, 
        no_resize=True, 
        no_move=True
    ):
        dpg.add_spacer(height=30)
        
        # Centered bold header "Login"
        title_item = dpg.add_text("LOGIN", color=(255, 255, 255), indent=120)
        if font_title:
            dpg.bind_item_font(title_item, font_title)
            
        dpg.add_spacer(height=32)
        
        # Username Input wrapper (styled rounded charcoal pill)
        with dpg.group(horizontal=True):
            with dpg.child_window(tag="user_wrapper", width=326, height=38, no_scrollbar=True, border=True):
                with dpg.group(horizontal=True):
                    input_usr = dpg.add_input_text(tag="login_username", hint="username", width=265)
                    if font_input:
                        dpg.bind_item_font(input_usr, font_input)
                    icon_usr = dpg.add_text("👤", color=(160, 160, 175))
                    if font_icon:
                        dpg.bind_item_font(icon_usr, font_icon)
                        
        dpg.add_spacer(height=20)
        
        # Password Input wrapper (styled rounded charcoal pill)
        with dpg.group(horizontal=True):
            with dpg.child_window(tag="pass_wrapper", width=326, height=38, no_scrollbar=True, border=True):
                with dpg.group(horizontal=True):
                    input_pwd = dpg.add_input_text(tag="login_password", hint="Password", password=True, width=265, on_enter=True, callback=_cb_login)
                    if font_input:
                        dpg.bind_item_font(input_pwd, font_input)
                    
                    def _cb_toggle_visibility(sender, app_data):
                        current = dpg.get_item_configuration("login_password")["password"]
                        new_state = not current
                        dpg.configure_item("login_password", password=new_state)
                        dpg.bind_item_theme("eye_toggle", "eye_hidden_theme" if new_state else "eye_visible_theme")

                    eye_btn = dpg.add_button(label="👁", tag="eye_toggle", callback=_cb_toggle_visibility, width=25, height=22)
                    if font_icon:
                        dpg.bind_item_font(eye_btn, font_icon)
            
        dpg.add_spacer(height=4)
        err_msg = dpg.add_text("", tag="login_error_msg")
        if font_input:
            dpg.bind_item_font(err_msg, font_input)
            
        dpg.add_spacer(height=0)
        
        # Access Button (White pill shape with dark text)
        btn_login = dpg.add_button(label="Log in", tag="btn_login_action", callback=_cb_login, width=-1, height=40)
        if font_button:
            dpg.bind_item_font(btn_login, font_button)
            
        with dpg.theme(tag="login_btn_theme"):
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Button,        (255, 255, 255)) # Solid white
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (225, 225, 230)) # Light grey hover
                dpg.add_theme_color(dpg.mvThemeCol_ButtonActive,  (200, 200, 205)) # Grey active
                dpg.add_theme_color(dpg.mvThemeCol_Text,          (20,  20,  25))  # Dark text
                dpg.add_theme_style(dpg.mvStyleVar_FrameRounding, 18, category=dpg.mvThemeCat_Core)
        dpg.bind_item_theme("btn_login_action", "login_btn_theme")

    # ── Styling Theme for Card & Inputs ─────────────────────────────────
    with dpg.theme(tag="login_card_theme"):
        with dpg.theme_component(dpg.mvAll):
            # Card styling (translucent dark obsidian acrylic look)
            dpg.add_theme_color(dpg.mvThemeCol_WindowBg,           (25, 29, 39, 210))  # glassmorphic card bg
            dpg.add_theme_color(dpg.mvThemeCol_Border,             (60, 65, 80))        # graphite outline
            dpg.add_theme_color(dpg.mvThemeCol_Text,               (230, 230, 240))
            
            # Layout parameters
            dpg.add_theme_style(dpg.mvStyleVar_WindowRounding,    24,  category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_WindowBorderSize,  1,   category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_WindowPadding,     32,  28,  category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_ItemSpacing,        8,   6,   category=dpg.mvThemeCat_Core)
            
    dpg.bind_item_theme("login_card", "login_card_theme")

    # ── Theme for Inner Input Wrapper Child Windows ────────────────────
    with dpg.theme(tag="input_wrapper_theme"):
        with dpg.theme_component(dpg.mvChildWindow):
            dpg.add_theme_color(dpg.mvThemeCol_ChildBg,          (15, 18, 26)) # dark pill fill
            dpg.add_theme_color(dpg.mvThemeCol_Border,           (50, 55, 68)) # graphite border
            dpg.add_theme_style(dpg.mvStyleVar_ChildRounding,    18, category=dpg.mvThemeCat_Core) # Pill corners
            dpg.add_theme_style(dpg.mvStyleVar_WindowPadding,     12,  8,   category=dpg.mvThemeCat_Core) # Inner alignment
            dpg.add_theme_style(dpg.mvStyleVar_WindowBorderSize,  1,   category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_ItemSpacing,        8,   0,   category=dpg.mvThemeCat_Core)
    dpg.bind_item_theme("user_wrapper", "input_wrapper_theme")
    dpg.bind_item_theme("pass_wrapper", "input_wrapper_theme")

    # ── Theme for Borderless Transparent Input Fields ───────────────────
    with dpg.theme(tag="borderless_input_theme"):
        with dpg.theme_component(dpg.mvInputText):
            dpg.add_theme_color(dpg.mvThemeCol_FrameBg,            (0, 0, 0, 0)) # fully transparent
            dpg.add_theme_color(dpg.mvThemeCol_FrameBgHovered,     (0, 0, 0, 0))
            dpg.add_theme_color(dpg.mvThemeCol_FrameBgActive,      (0, 0, 0, 0))
            dpg.add_theme_color(dpg.mvThemeCol_Text,               (240, 240, 240))
            dpg.add_theme_style(dpg.mvStyleVar_FrameBorderSize,    0, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_FrameRounding,      0, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_FramePadding,       0, 0, category=dpg.mvThemeCat_Core) # no internal padding
    dpg.bind_item_theme("login_username", "borderless_input_theme")
    dpg.bind_item_theme("login_password", "borderless_input_theme")

    # ── Styling Theme for Eye Button ────────────────────────────────────
    with dpg.theme(tag="eye_hidden_theme"):
        with dpg.theme_component(dpg.mvButton):
            dpg.add_theme_color(dpg.mvThemeCol_Button,        (0, 0, 0, 0)) # transparent
            dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (0, 0, 0, 0))
            dpg.add_theme_color(dpg.mvThemeCol_ButtonActive,  (0, 0, 0, 0))
            dpg.add_theme_color(dpg.mvThemeCol_Text,          (160, 160, 175)) # grey
            dpg.add_theme_style(dpg.mvStyleVar_FramePadding,  0, 0, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_FrameBorderSize, 0, category=dpg.mvThemeCat_Core)

    with dpg.theme(tag="eye_visible_theme"):
        with dpg.theme_component(dpg.mvButton):
            dpg.add_theme_color(dpg.mvThemeCol_Button,        (0, 0, 0, 0)) # transparent
            dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (0, 0, 0, 0))
            dpg.add_theme_color(dpg.mvThemeCol_ButtonActive,  (0, 0, 0, 0))
            dpg.add_theme_color(dpg.mvThemeCol_Text,          (59, 130, 246)) # blue
            dpg.add_theme_style(dpg.mvStyleVar_FramePadding,  0, 0, category=dpg.mvThemeCat_Core)
            dpg.add_theme_style(dpg.mvStyleVar_FrameBorderSize, 0, category=dpg.mvThemeCat_Core)

    dpg.bind_item_theme("eye_toggle", "eye_hidden_theme")

    # Set up window structures and register resize hook to keep card centered
    dpg.set_primary_window("login_root", True)
    dpg.set_viewport_resize_callback(_on_viewport_resize)
    
    # Run a manual layout calculation on load
    _on_viewport_resize()
