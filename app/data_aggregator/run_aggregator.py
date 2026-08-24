import os
import sys
import time
# pyrefly: ignore [missing-import]
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

from db import engine, Base
import models.models  # Ensure models are registered
from aggregator import VibrationDataAggregator

def main():
    broker_ip = os.getenv("MQTT_BROKER", "192.168.68.51")
    broker_port = int(os.getenv("MQTT_PORT", 1883))
    base_port = int(os.getenv("BASE_UDP_PORT", 12345))
    
    print(f"=== STANDALONE RAW VIBRATION DATA AGGREGATOR SERVICE ===")
    print(f"MQTT Broker: {broker_ip}:{broker_port}")
    print(f"Base UDP Ingestion Port: {base_port}")
    
    # Initialize database tables
    try:
        print("Initializing database tables...")
        Base.metadata.create_all(bind=engine)
        print("Database tables initialized successfully.")
    except Exception as e:
        print(f"WARNING: Database table initialization failed: {e}")
        
    aggregator = VibrationDataAggregator(
        broker_ip=broker_ip,
        broker_port=broker_port,
        base_udp_port=base_port
    )
    
    aggregator.start()
    
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("\nStopping aggregator...")
    finally:
        aggregator.stop()

if __name__ == "__main__":
    main()
