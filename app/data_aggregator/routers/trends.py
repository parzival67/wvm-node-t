from typing import List, Optional
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from db import get_db
from models.models import TrendMetric as TrendMetricModel, Checkpoint as CheckpointModel
from schemas.trend import TrendMetric

router = APIRouter(prefix="/trends", tags=["trends"])


@router.get("/checkpoint/{checkpoint_id}", response_model=List[TrendMetric])
def get_checkpoint_trends(
    checkpoint_id: int,
    axis: Optional[str] = Query(None, description="Filter by axis: X, Y, or Z"),
    limit: int = Query(500, le=5000),
    db: Session = Depends(get_db)
):
    """
    Retrieve 1 Hz statistical metrics (RMS, Peak, Kurtosis, ISO 10816 Velocity RMS) for a checkpoint session.
    Used by Web Applications for rapid time-series trending over hours or days without heavy payload transfer.
    """
    query = db.query(TrendMetricModel).filter(TrendMetricModel.checkpoint_id == checkpoint_id)
    if axis:
        query = query.filter(TrendMetricModel.axis == axis.upper())
        
    records = query.order_by(TrendMetricModel.timestamp.asc()).limit(limit).all()
    return records


@router.get("/summary/{checkpoint_id}")
def get_checkpoint_summary(checkpoint_id: int, db: Session = Depends(get_db)):
    """
    Get aggregated summary statistics and overall ISO 10816 health status for a checkpoint.
    """
    trends = db.query(TrendMetricModel).filter(TrendMetricModel.checkpoint_id == checkpoint_id).all()
    if not trends:
        raise HTTPException(status_code=404, detail="No trend metrics found for this checkpoint")
        
    rms_values = [t.accel_rms for t in trends]
    vel_values = [t.velocity_rms for t in trends]
    kurt_values = [t.kurtosis for t in trends]
    
    # Determine dominant ISO severity zone
    zones = [t.iso_zone for t in trends]
    dominant_zone = max(set(zones), key=zones.count) if zones else "A"
    
    return {
        "checkpoint_id": checkpoint_id,
        "total_seconds": len(trends),
        "mean_accel_rms": round(float(sum(rms_values) / len(rms_values)), 4),
        "max_accel_rms": round(float(max(rms_values)), 4),
        "mean_velocity_rms": round(float(sum(vel_values) / len(vel_values)), 3),
        "max_velocity_rms": round(float(max(vel_values)), 3),
        "mean_kurtosis": round(float(sum(kurt_values) / len(kurt_values)), 3),
        "dominant_iso_zone": dominant_zone,
        "alarm_status": "NORMAL" if dominant_zone in ("A", "B") else ("WARNING" if dominant_zone == "C" else "CRITICAL")
    }
