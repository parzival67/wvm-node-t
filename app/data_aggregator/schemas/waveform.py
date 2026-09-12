from datetime import datetime
from typing import Optional, List
from pydantic import BaseModel


class WaveformChunkBase(BaseModel):
    checkpoint_id: int
    axis: str
    start_time: datetime
    sample_rate: float
    sample_count: int
    sensitivity: float
    compression: str


class WaveformChunk(WaveformChunkBase):
    id: int

    class Config:
        from_attributes = True


class WaveformSamplesResponse(BaseModel):
    id: int
    checkpoint_id: int
    axis: str
    start_time: datetime
    sample_rate: float
    sample_count: int
    samples: List[float]
