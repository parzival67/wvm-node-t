import math
from typing import Dict, Optional


def calculate_defects(
    no_of_balls: int,
    ball_circle_diameter: float,
    pitch_circle_diameter: float,
    angle: float,
    rpm: Optional[float] = None
) -> Dict[str, float]:
    """
    Calculate bearing defect frequency multipliers (orders) and exact frequencies (Hz if RPM is provided).
    
    Formulas based on standard ISO & Harris Rolling Bearing Kinematics:
    - BPFO (Ball Pass Frequency Outer Race): (N/2) * (1 - (d/D) * cos(θ))
    - BPFI (Ball Pass Frequency Inner Race): (N/2) * (1 + (d/D) * cos(θ))
    - BSF  (Ball Spin Frequency): (D / 2d) * (1 - (d/D)^2 * cos^2(θ))
    - FTF  (Fundamental Train Frequency / Cage): (1/2) * (1 - (d/D) * cos(θ))
    
    Args:
        no_of_balls: Number of rolling elements (N)
        ball_circle_diameter: Ball/Roller diameter (d)
        pitch_circle_diameter: Pitch circle diameter (D)
        angle: Contact angle (θ) in degrees
        rpm: Shaft rotational speed in RPM (optional)
        
    Returns:
        Dictionary containing orders (multiple of shaft running speed 1X)
        and frequencies in Hz (if rpm > 0).
    """
    if pitch_circle_diameter <= 0 or ball_circle_diameter <= 0 or no_of_balls <= 0:
        return {
            "outer_race_order": 0.0,
            "inner_race_order": 0.0,
            "ball_spin_order": 0.0,
            "cage_defect_order": 0.0
        }

    # Convert angle to radians
    angle_rad = math.radians(angle)
    
    # Diameter ratio (d / D)
    d_D_ratio = ball_circle_diameter / pitch_circle_diameter
    cos_angle = math.cos(angle_rad)
    
    # 1. Outer race defect multiplier (BPFO in orders)
    bpfo_order = (no_of_balls / 2.0) * (1.0 - d_D_ratio * cos_angle)
    
    # 2. Inner race defect multiplier (BPFI in orders)
    bpfi_order = (no_of_balls / 2.0) * (1.0 + d_D_ratio * cos_angle)
    
    # 3. Ball spin defect multiplier (BSF in orders)
    bsf_order = (pitch_circle_diameter / (2.0 * ball_circle_diameter)) * (1.0 - (d_D_ratio ** 2) * (cos_angle ** 2))
    
    # 4. Cage defect multiplier (FTF in orders)
    ftf_order = 0.5 * (1.0 - d_D_ratio * cos_angle)
    
    result = {
        "outer_race_order": round(bpfo_order, 4),
        "inner_race_order": round(bpfi_order, 4),
        "ball_spin_order": round(bsf_order, 4),
        "cage_defect_order": round(ftf_order, 4)
    }
    
    if rpm is not None and rpm > 0:
        freq_1x = rpm / 60.0
        result.update({
            "shaft_speed_rpm": rpm,
            "shaft_freq_1x_hz": round(freq_1x, 3),
            "outer_race_hz": round(bpfo_order * freq_1x, 3),
            "inner_race_hz": round(bpfi_order * freq_1x, 3),
            "ball_spin_hz": round(bsf_order * freq_1x, 3),
            "cage_defect_hz": round(ftf_order * freq_1x, 3),
            "harmonics": {
                "2x_outer_race_hz": round(2 * bpfo_order * freq_1x, 3),
                "2x_inner_race_hz": round(2 * bpfi_order * freq_1x, 3),
                "2x_ball_spin_hz": round(2 * bsf_order * freq_1x, 3)
            }
        })
        
    return result
