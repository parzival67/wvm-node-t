import os

# =====================================================================
# WVM EDGE AGGREGATOR CONFIGURATION
# =====================================================================

# Database Connection (PostgreSQL / TimescaleDB on Central Server 172.18.7.91)
DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg2://postgres:postgres@172.18.7.91:5432/cmf_vibration"
)

# MQTT Broker Settings
MQTT_BROKER = os.getenv("MQTT_BROKER", "127.0.0.1")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USER = os.getenv("MQTT_USER", "wvm_monitor")
MQTT_PASSKEY = os.getenv("MQTT_PASSKEY", "SMPM")

# Network & Ingestion
BASE_UDP_PORT = int(os.getenv("BASE_UDP_PORT", "12345"))
GATEWAY_IP = os.getenv("GATEWAY_IP", "")  # If empty, auto-detects Raspberry Pi local IP

# Automated Sampling Scheduler
AUTO_SCHEDULER_ENABLED = os.getenv("AUTO_SCHEDULER_ENABLED", "true").lower() in ("true", "1", "yes")
MEASUREMENT_INTERVAL_SEC = int(os.getenv("MEASUREMENT_INTERVAL_SEC", "600"))  # 10 minutes (600s)
SAMPLE_DURATION_SEC = int(os.getenv("SAMPLE_DURATION_SEC", "5"))             # 5 seconds burst
MEASUREMENT_AXIS = os.getenv("MEASUREMENT_AXIS", "Z").upper()                # Single Axis: "Z", "X", or "Y"
