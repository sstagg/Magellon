"""CTF values as the page shows them, and what counts as good, in one place.

The CTF plugin stores defocus in metres, the astigmatism angle in radians and
the resolution in Å. Pages get defocus in µm and the angle in degrees, the
values derived from them, and a mark for each value that is in the good range.
"""
import math
from typing import Any, Dict, Optional

GOOD_DEFOCUS_UM = (0.5, 3.0)   # a defocus in this range is marked good
GOOD_RESOLUTION_A = 3.5        # a fit resolution at this or better is marked good


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def ctf_summary(raw: Dict[str, Any]) -> Dict[str, Any]:
    """The page's CTF values from the plugin's raw ones."""
    d1, d2 = _number(raw.get("defocus1")), _number(raw.get("defocus2"))
    angle, resolution = _number(raw.get("angle_astigmatism")), _number(raw.get("resolution_50_percent"))
    um1 = d1 * 1e6 if d1 is not None else None
    um2 = d2 * 1e6 if d2 is not None else None
    both = um1 is not None and um2 is not None
    mean = (um1 + um2) / 2 if both else None
    spread = abs(um1 - um2) if both else None

    def good_defocus(um: Optional[float]) -> bool:
        return um is not None and GOOD_DEFOCUS_UM[0] <= um <= GOOD_DEFOCUS_UM[1]

    return {
        "defocus1": round(um1, 2) if um1 is not None else None,
        "defocus2": round(um2, 2) if um2 is not None else None,
        "angleAstigmatism": round(math.degrees(angle), 2) if angle is not None else None,
        "resolution": round(resolution, 2) if resolution is not None else None,
        "astigmatism": round(spread, 3) if spread is not None else None,
        "meanDefocus": round(mean, 3) if mean is not None else None,
        "astigmatismPercent": round(spread / mean * 100, 1) if mean else None,
        "good": {
            "defocus1": good_defocus(um1),
            "defocus2": good_defocus(um2),
            "resolution": resolution is not None and resolution <= GOOD_RESOLUTION_A,
        },
    }
