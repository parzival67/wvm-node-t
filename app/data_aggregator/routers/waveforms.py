import zlib
import numpy as np
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from db import get_db
from models.models import WaveformChunk as WaveformChunkModel
from schemas.waveform import WaveformChunk, WaveformSamplesResponse

router = APIRouter(prefix="/waveforms", tags=["waveforms"])


@router.get("/checkpoint/{checkpoint_id}", response_model=List[WaveformChunk])
def list_waveform_chunks(
    checkpoint_id: int,
    axis: Optional[str] = Query(None, description="Filter by axis: X, Y, or Z"),
    limit: int = Query(100, le=1000),
    db: Session = Depends(get_db)
):
    """
    List available raw waveform chunks for a given checkpoint (without fetching large binary payloads).
    """
    query = db.query(
        WaveformChunkModel.id,
        WaveformChunkModel.checkpoint_id,
        WaveformChunkModel.axis,
        WaveformChunkModel.start_time,
        WaveformChunkModel.sample_rate,
        WaveformChunkModel.sample_count,
        WaveformChunkModel.sensitivity,
        WaveformChunkModel.compression
    ).filter(WaveformChunkModel.checkpoint_id == checkpoint_id)
    
    if axis:
        query = query.filter(WaveformChunkModel.axis == axis.upper())
        
    chunks = query.order_by(WaveformChunkModel.start_time.asc()).limit(limit).all()
    return chunks


@router.get("/{chunk_id}/samples", response_model=WaveformSamplesResponse)
def get_waveform_samples(chunk_id: int, db: Session = Depends(get_db)):
    """
    Retrieve and decompress a specific waveform block into an array of calibrated acceleration values (in g).
    Ideal for Web Application FFT, Hilbert envelope demodulation, and high-resolution time-domain plotting.
    """
    chunk = db.query(WaveformChunkModel).filter(WaveformChunkModel.id == chunk_id).first()
    if not chunk:
        raise HTTPException(status_code=404, detail="Waveform chunk not found")
        
    # Decompress zlib payload
    try:
        raw_bytes = zlib.decompress(chunk.raw_bytes)
        raw_int16 = np.frombuffer(raw_bytes, dtype=np.int16)
        samples_g = (raw_int16 * chunk.sensitivity).tolist()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Decompression error: {e}")
        
    return {
        "id": chunk.id,
        "checkpoint_id": chunk.checkpoint_id,
        "axis": chunk.axis,
        "start_time": chunk.start_time,
        "sample_rate": chunk.sample_rate,
        "sample_count": chunk.sample_count,
        "samples": samples_g
    }


@router.get("/checkpoint/{checkpoint_id}/latest/samples", response_model=WaveformSamplesResponse)
def get_latest_waveform_samples(
    checkpoint_id: int,
    axis: Optional[str] = Query(None, description="Axis: X, Y, or Z"),
    db: Session = Depends(get_db)
):
    """
    Get the most recent 1-second raw waveform buffer for instant FFT / spectral rendering on the frontend.
    """
    query = db.query(WaveformChunkModel).filter(WaveformChunkModel.checkpoint_id == checkpoint_id)
    if axis:
        query = query.filter(WaveformChunkModel.axis == axis.upper())
        
    chunk = query.order_by(WaveformChunkModel.start_time.desc()).first()
    if not chunk:
        raise HTTPException(status_code=404, detail="No waveform chunk found for this checkpoint")
        
    try:
        raw_bytes = zlib.decompress(chunk.raw_bytes)
        raw_int16 = np.frombuffer(raw_bytes, dtype=np.int16)
        samples_g = (raw_int16 * chunk.sensitivity).tolist()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Decompression error: {e}")
        
    return {
        "id": chunk.id,
        "checkpoint_id": chunk.checkpoint_id,
        "axis": chunk.axis,
        "start_time": chunk.start_time,
        "sample_rate": chunk.sample_rate,
        "sample_count": chunk.sample_count,
        "samples": samples_g
    }
