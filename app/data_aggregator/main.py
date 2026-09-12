import os
import asyncio
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from loguru import logger

from db import engine, Base
from config import (
    MQTT_BROKER,
    MQTT_PORT,
    BASE_UDP_PORT,
    MQTT_PASSKEY,
    MEASUREMENT_INTERVAL_SEC,
    SAMPLE_DURATION_SEC,
    MEASUREMENT_AXIS,
    AUTO_SCHEDULER_ENABLED
)
from models.models import Machine, MasterTable, Checkpoint, Record, TrendMetric, WaveformChunk
from routers import (
    machine,
    master_table,
    checkpoint,
    record,
    trends,
    waveforms,
    devices,
    defects,
    stream_ws
)
from aggregator import VibrationDataAggregator

app = FastAPI(
    title="WVM Shopfloor Vibration Edge Gateway Daemon",
    description="Edge aggregation daemon and REST/WebSocket API for automated multi-sensor vibration monitoring (10-minute periodic single-axis sampling).",
    version="2.0.0"
)

aggregator = None


@app.on_event("startup")
def startup_event():
    # 1. Create standard relational tables
    Base.metadata.create_all(bind=engine)
    
    # 2. TimescaleDB hypertable setup (optional acceleration)
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;"))
            
            check_trend_hypertable = conn.execute(text(
                "SELECT * FROM timescaledb_information.hypertables WHERE hypertable_name = 'trend_metric';"
            )).fetchone()
            
            if not check_trend_hypertable:
                logger.info("TimescaleDB: Converting 'trend_metric' table to hypertable...")
                conn.execute(text(
                    "SELECT create_hypertable('trend_metric', 'timestamp', chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE);"
                ))
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS idx_trend_checkpoint_time ON trend_metric (checkpoint_id, timestamp DESC);"
                ))
    except Exception as e:
        logger.warning(f"TimescaleDB notice: {e} (Standard PostgreSQL mode active)")

    # 3. Start Vibration Data Aggregator & Automated Scheduler
    global aggregator
    
    loop = asyncio.get_event_loop()
    def live_broadcast_cb(device_name, payload):
        try:
            asyncio.run_coroutine_threadsafe(
                stream_ws.ws_manager.broadcast_to_device(device_name, payload),
                loop
            )
        except Exception:
            pass

    aggregator = VibrationDataAggregator(
        broker_ip=MQTT_BROKER,
        broker_port=MQTT_PORT,
        base_udp_port=BASE_UDP_PORT,
        passkey=MQTT_PASSKEY,
        interval_sec=MEASUREMENT_INTERVAL_SEC,
        duration_sec=SAMPLE_DURATION_SEC,
        axis=MEASUREMENT_AXIS,
        scheduler_enabled=AUTO_SCHEDULER_ENABLED
    )
    aggregator.start()
    
    devices.set_aggregator(aggregator)
    logger.info("Edge Gateway Daemon initialized and running.")


@app.on_event("shutdown")
def shutdown_event():
    global aggregator
    if aggregator:
        aggregator.stop()
        logger.info("Edge Gateway Daemon stopped.")


# CORS middleware configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include all API routers
app.include_router(devices.router)
app.include_router(trends.router)
app.include_router(waveforms.router)
app.include_router(defects.router)
app.include_router(machine.router)
app.include_router(master_table.router)
app.include_router(checkpoint.router)
app.include_router(record.router)
app.include_router(stream_ws.router)


@app.get("/")
def root():
    scheduler_status = aggregator.get_scheduler_status() if aggregator else {}
    return {
        "service": "WVM Shopfloor Vibration Edge Gateway Daemon",
        "version": "2.0.0",
        "scheduler": scheduler_status,
        "endpoints": {
            "docs": "/docs",
            "fleet_devices": "/devices",
            "scheduler_status": "/devices/scheduler",
            "trigger_sampling_now": "/devices/scheduler/trigger (POST)",
            "trends": "/trends/checkpoint/{checkpoint_id}",
            "waveforms": "/waveforms/checkpoint/{checkpoint_id}/latest/samples",
            "defects": "/defects/machine/{machine_id}",
            "websocket_live": "/ws/live/{device_id}"
        }
    }


@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "aggregator_active": aggregator is not None and aggregator._running
    }
