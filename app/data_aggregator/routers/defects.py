from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from db import get_db
from models.models import MasterTable as MasterTableModel
from services.defect import calculate_defects

router = APIRouter(prefix="/defects", tags=["defects"])


@router.get("/machine/{machine_id}")
def get_machine_defects(
    machine_id: int,
    override_rpm: Optional[float] = Query(None, description="Optional override shaft speed in RPM"),
    db: Session = Depends(get_db)
):
    """
    Get calculated bearing defect frequencies (BPFO, BPFI, BSF, FTF in Orders & Hz) for all measurement points on a machine.
    """
    master_tables = db.query(MasterTableModel).filter(
        MasterTableModel.machine_id == machine_id
    ).all()
    
    if not master_tables:
        raise HTTPException(status_code=404, detail="No master tables found for this machine")
    
    results = []
    for master_table in master_tables:
        if (master_table.no_of_balls is None or 
            master_table.ball_circle_diameter is None or 
            master_table.pitch_circle_diameter is None or 
            master_table.angle is None):
            results.append({
                "master_table_id": master_table.id,
                "device_id": master_table.device_id,
                "measurement_point": master_table.measurement_point,
                "error": "Missing bearing geometry parameters in master table configuration"
            })
            continue
        
        effective_rpm = override_rpm if override_rpm is not None else master_table.rpm
        
        defects = calculate_defects(
            no_of_balls=master_table.no_of_balls,
            ball_circle_diameter=master_table.ball_circle_diameter,
            pitch_circle_diameter=master_table.pitch_circle_diameter,
            angle=master_table.angle,
            rpm=effective_rpm
        )
        
        results.append({
            "master_table_id": master_table.id,
            "device_id": master_table.device_id,
            "measurement_point": master_table.measurement_point,
            "parameters": {
                "no_of_balls": master_table.no_of_balls,
                "ball_circle_diameter_mm": master_table.ball_circle_diameter,
                "pitch_circle_diameter_mm": master_table.pitch_circle_diameter,
                "contact_angle_deg": master_table.angle,
                "rpm": effective_rpm
            },
            "defect_frequencies": defects
        })
    
    return {
        "machine_id": machine_id,
        "total_measurement_points": len(results),
        "results": results
    }
