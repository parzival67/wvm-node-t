import os
import socket
import threading
import time
from http.server import SimpleHTTPRequestHandler, HTTPServer
import tkinter as tk
from tkinter import filedialog, messagebox
from tkinter import ttk

class OTAPusherApp:
    def __init__(self, root):
        self.root = root
        self.root.title("WVM Node OTA Uploader")
        self.root.geometry("620x600")
        self.root.minsize(580, 520)

        # Style configuration
        self.style = ttk.Style()
        self.style.theme_use("clam")
        
        # Color palette
        self.bg_color = "#f4f6f9"
        self.text_color = "#2c3e50"
        self.accent_color = "#3498db"
        self.root.configure(background=self.bg_color)
        
        self.style.configure("TFrame", background=self.bg_color)
        self.style.configure("TLabelframe", background=self.bg_color, foreground=self.text_color)
        self.style.configure("TLabelframe.Label", background=self.bg_color, foreground=self.text_color, font=("Helvetica", 10, "bold"))
        self.style.configure("TLabel", background=self.bg_color, foreground=self.text_color, font=("Helvetica", 9))
        self.style.configure("TButton", font=("Helvetica", 9, "bold"))

        self.server_thread = None
        self.httpd = None
        self.selected_filepath = ""

        # Layout grids
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(2, weight=1)

        self.create_widgets()
        self.auto_detect_ips()
        self.log("Welcome to WVM Node OTA Uploader!")
        self.log("To start, select your compiled firmware binary (*.bin).")

    def create_widgets(self):
        # 1. Connection settings frame
        conn_frame = ttk.LabelFrame(self.root, text=" ESP32 Connection Settings ")
        conn_frame.grid(row=0, column=0, padx=15, pady=10, sticky="ew")
        conn_frame.columnconfigure(1, weight=1)

        ttk.Label(conn_frame, text="ESP32 Static IP:").grid(row=0, column=0, padx=10, pady=5, sticky="w")
        self.esp_ip_entry = ttk.Entry(conn_frame)
        self.esp_ip_entry.insert(0, "192.168.137.63")
        self.esp_ip_entry.grid(row=0, column=1, padx=10, pady=5, sticky="ew")

        ttk.Label(conn_frame, text="TCP Control Port:").grid(row=0, column=2, padx=10, pady=5, sticky="w")
        self.esp_port_entry = ttk.Entry(conn_frame, width=8)
        self.esp_port_entry.insert(0, "8888")
        self.esp_port_entry.grid(row=0, column=3, padx=10, pady=5, sticky="e")

        # 2. Local HTTP Server settings frame
        server_frame = ttk.LabelFrame(self.root, text=" Local HTTP Server Settings ")
        server_frame.grid(row=1, column=0, padx=15, pady=5, sticky="ew")
        server_frame.columnconfigure(1, weight=1)

        ttk.Label(server_frame, text="PC Host IP:").grid(row=0, column=0, padx=10, pady=5, sticky="w")
        self.host_ip_entry = ttk.Entry(server_frame)
        self.host_ip_entry.grid(row=0, column=1, padx=10, pady=5, sticky="ew")

        ttk.Label(server_frame, text="Server Port:").grid(row=0, column=2, padx=10, pady=5, sticky="w")
        self.host_port_entry = ttk.Entry(server_frame, width=8)
        self.host_port_entry.insert(0, "8080")
        self.host_port_entry.grid(row=0, column=3, padx=10, pady=5, sticky="e")

        # Select file row
        ttk.Label(server_frame, text="Firmware File:").grid(row=1, column=0, padx=10, pady=5, sticky="w")
        self.file_entry = ttk.Entry(server_frame, state="readonly")
        self.file_entry.grid(row=1, column=1, columnspan=2, padx=10, pady=5, sticky="ew")
        
        self.select_btn = ttk.Button(server_frame, text="Browse...", command=self.browse_file)
        self.select_btn.grid(row=1, column=3, padx=10, pady=5, sticky="e")

        # Action Buttons row
        btn_frame = ttk.Frame(server_frame)
        btn_frame.grid(row=2, column=0, columnspan=4, pady=10, sticky="ew")
        btn_frame.columnconfigure(0, weight=1)
        btn_frame.columnconfigure(1, weight=1)
        btn_frame.columnconfigure(2, weight=1)

        self.start_server_btn = ttk.Button(btn_frame, text="Start HTTP Server", command=self.toggle_server)
        self.start_server_btn.grid(row=0, column=0, padx=5, sticky="ew")

        self.trigger_ota_btn = ttk.Button(btn_frame, text="Push Code via OTA", command=self.start_ota_process, state="disabled")
        self.trigger_ota_btn.grid(row=0, column=1, padx=5, sticky="ew")

        # 3. Log console frame
        log_frame = ttk.LabelFrame(self.root, text=" Activity Log ")
        log_frame.grid(row=2, column=0, padx=15, pady=10, sticky="nsew")
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)

        self.log_text = tk.Text(log_frame, wrap="word", height=12, font=("Consolas", 9), bg="#1e1e1e", fg="#d4d4d4")
        self.log_text.grid(row=0, column=0, sticky="nsew", padx=5, pady=5)

        scrollbar = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.log_text.config(yscrollcommand=scrollbar.set)

    def log(self, message):
        timestamp = time.strftime("%H:%M:%S")
        formatted = f"[{timestamp}] {message}\n"
        self.log_text.config(state="normal")
        self.log_text.insert(tk.END, formatted)
        self.log_text.see(tk.END)
        self.log_text.config(state="disabled")

    def auto_detect_ips(self):
        # Auto-detect local PC IP
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            local_ip = s.getsockname()[0]
            s.close()
        except Exception:
            local_ip = "192.168.137.1"
        self.host_ip_entry.insert(0, local_ip)

        # Look for default binary path
        default_bin = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "build", "wvm-node-t.bin"))
        if os.path.exists(default_bin):
            self.set_selected_file(default_bin)
            self.log(f"Auto-detected compiled binary in build folder: {os.path.basename(default_bin)}")

    def browse_file(self):
        initial_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        filename = filedialog.askopenfilename(
            initialdir=initial_dir,
            title="Select Firmware Binary",
            filetypes=[("Binary files", "*.bin"), ("All files", "*.*")]
        )
        if filename:
            self.set_selected_file(filename)

    def set_selected_file(self, filepath):
        self.selected_filepath = filepath
        self.file_entry.config(state="normal")
        self.file_entry.delete(0, tk.END)
        self.file_entry.insert(0, filepath)
        self.file_entry.config(state="readonly")
        self.trigger_ota_btn.config(state="normal" if self.httpd else "disabled")

    def toggle_server(self):
        if self.httpd is None:
            # Start Server
            host = self.host_ip_entry.get().strip()
            try:
                port = int(self.host_port_entry.get().strip())
            except ValueError:
                messagebox.showerror("Invalid Input", "Server port must be a number.")
                return

            if not self.selected_filepath:
                messagebox.showerror("No File Selected", "Please select a firmware binary file first.")
                return

            directory = os.path.dirname(self.selected_filepath)
            
            def run_server():
                class Handler(SimpleHTTPRequestHandler):
                    def __init__(self, *args, **kwargs):
                        super().__init__(*args, directory=directory, **kwargs)
                    def log_message(self, format, *args):
                        self.outer_app.log(f"[Server Log] {format % args}")

                Handler.outer_app = self
                try:
                    self.httpd = HTTPServer((host, port), Handler)
                    self.log(f"HTTP Server started on http://{host}:{port}/")
                    self.root.after(0, self.server_started_gui)
                    self.httpd.serve_forever()
                except Exception as e:
                    self.outer_app.log(f"HTTP Server failed to start: {e}")
                    self.root.after(0, self.server_stopped_gui)

            self.server_thread = threading.Thread(target=run_server, daemon=True)
            self.server_thread.start()
        else:
            # Stop Server
            self.stop_http_server()

    def server_started_gui(self):
        self.start_server_btn.config(text="Stop HTTP Server")
        self.host_ip_entry.config(state="disabled")
        self.host_port_entry.config(state="disabled")
        self.select_btn.config(state="disabled")
        if self.selected_filepath:
            self.trigger_ota_btn.config(state="normal")

    def server_stopped_gui(self):
        self.start_server_btn.config(text="Start HTTP Server")
        self.host_ip_entry.config(state="normal")
        self.host_port_entry.config(state="normal")
        self.select_btn.config(state="normal")
        self.trigger_ota_btn.config(state="disabled")
        self.httpd = None

    def stop_http_server(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.log("HTTP Server stopped.")
            self.server_stopped_gui()

    def start_ota_process(self):
        esp_ip = self.esp_ip_entry.get().strip()
        try:
            esp_port = int(self.esp_port_entry.get().strip())
        except ValueError:
            messagebox.showerror("Invalid Input", "ESP32 TCP port must be a number.")
            return

        host_ip = self.host_ip_entry.get().strip()
        host_port = self.host_port_entry.get().strip()
        filename = os.path.basename(self.selected_filepath)

        self.trigger_ota_btn.config(state="disabled")
        
        def ota_worker():
            # Step 1: Send STOP command to stop any active streaming
            self.log(f"Sending STOP command to ESP32 ({esp_ip}:{esp_port})...")
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.settimeout(3.0)
                s.connect((esp_ip, esp_port))
                s.sendall(b"STOP\n")
                resp = s.recv(128).decode(errors="ignore").strip()
                s.close()
                self.log(f"ESP32 STOP response: {resp}")
            except Exception as e:
                self.log(f"Warning: Could not communicate STOP (sensor might already be stopped): {e}")

            time.sleep(0.5)

            # Step 2: Send OTA command
            ota_url = f"http://{host_ip}:{host_port}/{filename}"
            self.log(f"Requesting ESP32 OTA from: {ota_url}")
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.settimeout(5.0)
                s.connect((esp_ip, esp_port))
                s.sendall(f"OTA {ota_url}\n".encode())
                resp = s.recv(128).decode(errors="ignore").strip()
                s.close()
                self.log(f"ESP32 OTA response: {resp}")
                
                if "OK" in resp or "started" in resp.lower():
                    self.log("SUCCESS: OTA update initiated. Check the ESP32 Serial Monitor to watch progress.")
                    self.log("The board will reboot into the new firmware upon completion.")
                else:
                    self.log("ERROR: ESP32 rejected the OTA command.")
            except Exception as e:
                self.log(f"ERROR: Communication failed: {e}")
            
            self.root.after(0, lambda: self.trigger_ota_btn.config(state="normal"))

        threading.Thread(target=ota_worker, daemon=True).start()

    def on_closing(self):
        self.stop_http_server()
        self.root.destroy()

if __name__ == "__main__":
    root = tk.Tk()
    app = OTAPusherApp(root)
    root.protocol("WM_DELETE_WINDOW", app.on_closing)
    root.mainloop()
