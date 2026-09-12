from datetime import datetime
from typing import Optional
from pydantic import BaseModel


class TrendMetricBase(BaseModel):
    checkpoint_id: int
    timestamp: datetime
    axis: str
    accel_rms: float
    accel_peak: float
    accel_p2p: float
    crest_factor: float
    kurtosis: float
    velocity_rms: float
    iso_zone: str


class TrendMetricCreate(TrendMetricBase):
    pass


class TrendMetric(TrendMetricBase):
    id: int

    class Config:
        from_attributes = True
