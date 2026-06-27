import time
import argparse
import sys
import os

# Adjust python path to allow executing from the project root directory
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from fleet_monitor.service import WVMService

def main():
    parser = argparse.ArgumentParser(description="WVM Node Fleet Monitor & Controller Service")
    parser.add_argument("--broker", default="192.168.137.1", help="MQTT Broker IP address")
    parser.add_argument("--port", type=int, default=1883, help="MQTT Broker Port")
    parser.add_argument("--udp-base", type=int, default=12345, help="Base UDP streaming port")
    parser.add_argument("--headless", action="store_true", help="Run in headless server mode without launching the DearPyGui window")
    
    args = parser.parse_args()
    
    service = WVMService(broker_ip=args.broker, broker_port=args.port, base_udp_port=args.udp_base)
    
    if args.headless:
        # HEADLESS SERVER MODE
        service.log("=== HEADLESS FLEET MONITOR SERVICE ACTIVE ===")
        service.start()
        try:
            while True:
                # Keep service alive on the terminal
                time.sleep(1.0)
        except KeyboardInterrupt:
            service.log("[!] KeyboardInterrupt received. Shutting down fleet service.")
        finally:
            service.stop()
    else:
        # HEADED GUI MODE
        from fleet_monitor.gui import build_gui, update_ui
        import dearpygui.dearpygui as dpg
        
        service.log("=== INITIALIZING FLEET MONITOR GUI ===")
        # Pre-connect the background service
        service.start()
        
        # Initialize and build GUI window layout
        build_gui(service)
        
        # Align UI toggle states
        if service.mqtt_connected:
            dpg.configure_item("btn_connect_mqtt", label="DISCONNECT MQTT")
            dpg.set_value("lbl_mqtt_status", "CONNECTED")
            dpg.configure_item("lbl_mqtt_status", color=(34, 197, 94))
            
        # Main DearPyGui Frame rendering loop
        try:
            while dpg.is_dearpygui_running():
                update_ui(service)
                dpg.render_dearpygui_frame()
        finally:
            service.stop()
            dpg.destroy_context()

if __name__ == "__main__":
    main()
