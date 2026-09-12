import numpy as np
from scipy import signal
from scipy.integrate import cumulative_trapezoid
from typing import Dict, Tuple

# ISO 10816-3 Vibration Severity Thresholds for General Industrial Machines (Class II / Medium Machines 15-300 kW):
# Zone A: <= 1.4 mm/s RMS (Good)
# Zone B: 1.4 - 2.8 mm/s RMS (Acceptable / Continuous operation)
# Zone C: 2.8 - 4.5 mm/s RMS (Unsatisfactory / Warning)
# Zone D: > 4.5 mm/s RMS (Unacceptable / Danger / Shutdown)
ISO_SEVERITY_ZONES = {
    "A": 1.4,
    "B": 2.8,
    "C": 4.5
}


def compute_time_domain_metrics(samples: np.ndarray, fs: float = 26666.666) -> Dict[str, float]:
    """
    Compute key time-domain statistical metrics and ISO 10816 velocity RMS from an acceleration buffer.
    
    Args:
        samples: 1D numpy array of acceleration in g (already detrended or raw)
        fs: Sampling frequency in Hz (default 26666.666)
        
    Returns:
        Dictionary of computed metrics (RMS, Peak, Peak-to-Peak, Crest Factor, Kurtosis, ISO Velocity RMS, ISO Zone)
    """
    if len(samples) < 100:
        return {
            "accel_rms": 0.0,
            "accel_peak": 0.0,
            "accel_p2p": 0.0,
            "crest_factor": 0.0,
            "kurtosis": 0.0,
            "velocity_rms": 0.0,
            "iso_zone": "A"
        }
        
    # Remove DC bias / offset
    accel_g = samples - np.mean(samples)
    
    # 1. Acceleration Metrics (g)
    accel_rms = float(np.sqrt(np.mean(accel_g ** 2)))
    accel_peak = float(np.max(np.abs(accel_g)))
    accel_p2p = float(np.max(accel_g) - np.min(accel_g))
    crest_factor = float(accel_peak / (accel_rms + 1e-9))
    
    # Kurtosis (normalized, normal distribution = 3.0)
    std_dev = np.std(accel_g)
    if std_dev > 1e-9:
        kurtosis = float(np.mean((accel_g / std_dev) ** 4))
    else:
        kurtosis = 0.0
        
    # 2. ISO 10816-3 Bandpassed Velocity RMS (10 Hz - 1000 Hz) in mm/s
    # Convert g to mm/s²: 1 g = 9806.65 mm/s²
    accel_mms2 = accel_g * 9806.65
    
    # Apply 4th-order Butterworth bandpass filter (10 Hz to 1000 Hz)
    try:
        nyq = 0.5 * fs
        low = 10.0 / nyq
        high = min(1000.0 / nyq, 0.99)
        sos = signal.butter(4, [low, high], btype='bandpass', output='sos')
        filtered_accel = signal.sosfilt(sos, accel_mms2)
        
        # Numerical integration in time domain (trapezoid rule)
        dt = 1.0 / fs
        velocity = cumulative_trapezoid(filtered_accel, dx=dt, initial=0.0)
        # Detrend to remove integration drift
        velocity = signal.detrend(velocity)
        
        vel_rms = float(np.sqrt(np.mean(velocity ** 2)))
    except Exception:
        vel_rms = 0.0
        
    # Determine ISO 10816 Severity Zone
    if vel_rms <= ISO_SEVERITY_ZONES["A"]:
        zone = "A"
    elif vel_rms <= ISO_SEVERITY_ZONES["B"]:
        zone = "B"
    elif vel_rms <= ISO_SEVERITY_ZONES["C"]:
        zone = "C"
    else:
        zone = "D"
        
    return {
        "accel_rms": round(accel_rms, 6),
        "accel_peak": round(accel_peak, 6),
        "accel_p2p": round(accel_p2p, 6),
        "crest_factor": round(crest_factor, 3),
        "kurtosis": round(kurtosis, 3),
        "velocity_rms": round(vel_rms, 3),
        "iso_zone": zone
    }
