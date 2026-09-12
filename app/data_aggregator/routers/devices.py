from typing import List, Dict, Any, Optional
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

router = APIRouter(prefix="/devices", tags=["devices"])

# Global aggregator instance will be injected from main
aggregator_instance = None


def set_aggregator(aggregator):
    global aggregator_instance
    aggregator_instance = aggregator


class CommandRequest(BaseModel):
    command: str


class SchedulerConfigRequest(BaseModel):
    interval_seconds: Optional[int] = None
    sample_duration_seconds: Optional[int] = None
    measurement_axis: Optional[str] = None
    enabled: Optional[bool] = None


@router.get("", include_in_schema=False)
@router.get("/")
def list_fleet_devices() -> List[Dict[str, Any]]:
    """
    Get real-time fleet health and telemetry for all discovered WVM sensor nodes on the shopfloor.
    """
    if not aggregator_instance:
        raise HTTPException(status_code=503, detail="Aggregator service not initialized")
    return aggregator_instance.get_fleet_status()


@router.get("/scheduler")
def get_scheduler_status() -> Dict[str, Any]:
    """
    Get current automated sampling scheduler configuration and countdown to the next 10-minute cycle.
    """
    if not aggregator_instance:
        raise HTTPException(status_code=503, detail="Aggregator service not initialized")
    return aggregator_instance.get_scheduler_status()


@router.post("/scheduler/trigger")
def trigger_immediate_sampling():
    """
    Manually trigger an immediate sample burst across all connected nodes without waiting for the 10-minute timer.
    """
    if not aggregator_instance:
        raise HTTPException(status_code=503, detail="Aggregator service not initialized")
    aggregator_instance.trigger_all_nodes_now()
    return {"status": "triggered_sampling_cycle"}


@router.post("/scheduler/config")
def update_scheduler_config(req: SchedulerConfigRequest):
    """
    Dynamically update scheduler parameters (interval, duration, axis, enabled/disabled).
    """
    if not aggregator_instance:
        raise HTTPException(status_code=503, detail="Aggregator service not initialized")
        
    if req.interval_seconds is not None:
        aggregator_instance.interval_sec = req.interval_seconds
    if req.sample_duration_seconds is not None:
        aggregator_instance.duration_sec = req.sample_duration_seconds
    if req.measurement_axis is not None:
        aggregator_instance.axis = req.measurement_axis.upper()
    if req.enabled is not None:
        aggregator_instance.scheduler_enabled = req.enabled
        
    return aggregator_instance.get_scheduler_status()


@router.post("/{device_id}/command")
def send_device_command(device_id: str, req: CommandRequest):
    """
    Send a raw command to a shopfloor sensor node over MQTT (e.g. 'SET_FS 8', 'CALIBRATE', 'SELF_TEST').
    """
    if not aggregator_instance:
        raise HTTPException(status_code=503, detail="Aggregator service not initialized")
        
    success = aggregator_instance.send_command(device_id, req.command)
    if not success:
        raise HTTPException(status_code=500, detail=f"Failed to deliver command to device '{device_id}'")
        
    return {"status": "success", "device_id": device_id, "command": req.command}


@router.post("/{device_id}/start")
def start_streaming(
    device_id: str,
    target_ip: str = Query(..., description="Destination IP for UDP stream"),
    port: int = Query(12345, description="Destination UDP port")
):
    """
    Instruct a sensor node to start high-speed UDP streaming to a specific IP and Port.
    """
    if not aggregator_instance:
        raise HTTPException(status_code=503, detail="Aggregator service not initialized")
        
    cmd = f"START {target_ip}:{port}"
    success = aggregator_instance.send_command(device_id, cmd)
    if not success:
        raise HTTPException(status_code=500, detail="Failed to start stream")
    return {"status": "streaming_requested", "device_id": device_id, "target": f"{target_ip}:{port}"}


@router.post("/{device_id}/stop")
def stop_streaming(device_id: str):
    """
    Instruct a sensor node to stop streaming.
    """
    if not aggregator_instance:
        raise HTTPException(status_code=503, detail="Aggregator service not initialized")
        
    success = aggregator_instance.send_command(device_id, "STOP")
    if not success:
        raise HTTPException(status_code=500, detail="Failed to stop stream")
    return {"status": "stopped_requested", "device_id": device_id}
