"""Pure functions (no camera or DB needed) so they are easy to unit test."""
import numpy as np

def eye_aspect_ratio(eye):
    p = np.array(eye, dtype=float)
    a, b = np.linalg.norm(p[1] - p[5]), np.linalg.norm(p[2] - p[4])
    return (a + b) / (2.0 * np.linalg.norm(p[0] - p[3]))

def attendance_status(start, now, late_after_min=10):
    return "late" if (now - start).total_seconds() / 60 > late_after_min else "present"

def is_at_risk(attended, total, threshold=75.0):
    return total > 0 and (attended / total * 100) < threshold