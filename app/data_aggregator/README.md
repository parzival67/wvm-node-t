# WVM Industrial Vibration Data Aggregator & Edge Gateway Daemon

A high-performance edge daemon designed to run on industrial Raspberry Pi / Edge Linux gateways. It orchestrates automated cyclic burst sampling across wireless vibration sensors (WVM Nodes), ingests high-frequency raw accelerometer streams over UDP, computes real-time ISO 10816 velocity severity & bearing kinematics, manages tiered PostgreSQL time-series storage, and exposes REST and WebSocket APIs for frontend monitoring dashboards.

---

## 🚀 Key Features

- **Automated Periodic Burst Scheduling**: Automatically wakes up nodes every $N$ minutes (default: 10 mins), streams single-axis (Z) high-frequency vibration data for a configurable duration (default: 5 seconds), and puts nodes into low-power sleep.
- **Zero-Packet-Drop UDP Ingestion**: Multi-threaded socket listener with large OS buffer allocation and dynamic port multiplexing.
- **Real-Time Edge Signal Processing**:
  - Statistical vibration metrics ($g\text{ RMS}$, $g\text{ Peak}$, $g\text{ Pk-Pk}$, Crest Factor, Kurtosis).
  - Frequency-domain spectral integration to compute ISO 10816 Velocity RMS ($\text{mm/s}$) and automatic severity zoning (`Zone A: Good`, `Zone B: Acceptable`, `Zone C: Unsatisfactory`, `Zone D: Unacceptable`).
  - Bearing defect frequency markers ($BPFO, BPFI, BSF, FTF$).
- **Tiered Database Storage**:
  - `trend_metric`: 1 Hz lightweight scalar summaries for long-term health trending.
  - `waveform_chunk`: Compressed raw high-resolution acceleration waveform blobs (`BYTEA` with zlib) for on-demand deep FFT and defect analysis.
- **REST & Live WebSocket APIs**: Fast interactive endpoints for web dashboards and diagnostic clients.

---

## 🛠️ Directory Structure

```text
/home/op/wvm_data_aggregator/
├── .env                  # Runtime environment configuration
├── aggregator.py         # Ingestion, UDP workers & scheduler daemon
├── config.py             # Pydantic environment settings
├── db.py                 # SQLAlchemy connection & session management
├── main.py               # FastAPI application & lifecycle startup
├── requirements.txt      # Python dependencies
├── README.md             # Documentation
├── models/
│   └── models.py         # Relational & Time-Series DB models
├── routers/
│   ├── devices.py        # Device fleet & scheduler control APIs
│   ├── trends.py         # 1 Hz statistical metric history APIs
│   ├── waveforms.py      # High-res raw waveform retrieval & decomp APIs
│   ├── defects.py        # Bearing defect kinematics APIs
│   ├── stream_ws.py      # Real-time WebSocket vibration streaming
│   ├── checkpoint.py     # Checkpoint management APIs
│   ├── machine.py        # Machine configuration APIs
│   └── master_table.py   # Sensor mapping APIs
├── schemas/              # Pydantic request/response validation schemas
├── services/
│   ├── signal_processing.py # ISO 10816 velocity & metrics engine
│   └── defect.py            # Bearing kinematic frequency calculator
└── venv/                 # Standalone Python 3.10 virtual environment
```

---

## ⚙️ Configuration (`.env`)

Edit `/home/op/wvm_data_aggregator/.env`:

```env
# PostgreSQL Database Connection
DATABASE_URL=postgresql+psycopg2://postgres:postgres@172.18.7.91:5432/wvm_vibration_db

# Mosquitto MQTT Broker (Local on Edge Gateway)
MQTT_BROKER=127.0.0.1
MQTT_PORT=1883
MQTT_USER=wvm_monitor
MQTT_PASSKEY=SMPM

# UDP Streaming Ingestion
BASE_UDP_PORT=12345

# Automated Scheduler Settings
AUTO_SCHEDULER_ENABLED=true
MEASUREMENT_INTERVAL_SEC=600     # Measurement interval (600s = 10 minutes)
SAMPLE_DURATION_SEC=5            # Continuous stream duration per burst (5 seconds)
MEASUREMENT_AXIS=Z               # Measurement axis: Z (single-axis) or X, Y, ALL
```

---

## 🚦 Systemd Service Management

The aggregator runs as a system background service (`wvm-aggregator.service`).

### Check Service Status
```bash
sudo systemctl status wvm-aggregator
```

### View Live Logs
```bash
sudo journalctl -u wvm-aggregator -f
```

### Restart Service (after changing `.env` or code)
```bash
sudo systemctl restart wvm-aggregator
```

### Stop / Start Service
```bash
sudo systemctl stop wvm-aggregator
sudo systemctl start wvm-aggregator
```

---

## 🌐 API Reference

Interactive Swagger Documentation is accessible at:
👉 **`http://<GATEWAY_IP>:8000/docs`** (e.g. `http://172.18.101.64:8000/docs`)

### Core Endpoints

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/` | Edge service health & scheduler status |
| `GET` | `/devices` | List registered & active vibration nodes |
| `GET` | `/devices/scheduler` | Inspect current periodic burst schedule state |
| `POST`| `/devices/scheduler/trigger` | Manually trigger an immediate burst measurement across nodes |
| `GET` | `/trends/checkpoint/{checkpoint_id}` | Retrieve 1 Hz vibration trends & ISO 10816 severity zones |
| `GET` | `/waveforms/checkpoint/{checkpoint_id}/latest/samples` | Get uncompressed float32 samples of the latest waveform chunk |
| `GET` | `/defects/machine/{machine_id}` | Get calculated bearing defect frequencies |
| `WS`  | `/ws/live/{device_id}` | Real-time live WebSocket stream for live gauges and spectrums |

---

## 🧪 Manual Execution & Testing

To test the application directly inside the standalone virtual environment:

```bash
cd /home/op/wvm_data_aggregator
source venv/bin/activate
uvicorn main:app --host 0.0.0.0 --port 8000
```
