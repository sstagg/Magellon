"""What the page shows about a set of picks, worked out here: whether a picker
made it, and how many picks it has in each class."""
import json
import re
from typing import Any, Dict, List, Optional

_AUTOMATIC_NAME = re.compile(r"^(auto-pick|topaz|template|batch)", re.I)


def picks_summary(name: Optional[str], points: Any) -> Dict[str, Any]:
    """automatic: made by a picker (Topaz, template, a batch), not by hand.
    classes: counts per class, or None for picks a picker made and nobody has
    sorted (no pick added by hand)."""
    if isinstance(points, str):
        try:
            points = json.loads(points)
        except ValueError:
            points = []
    points: List[dict] = [p for p in points if isinstance(p, dict)] if isinstance(points, list) else []
    automatic = bool(_AUTOMATIC_NAME.match(name or "")) or any(p.get("type") == "auto" for p in points)
    classes: Dict[str, int] = {}
    for p in points:
        key = str(p.get("class") or "1")
        classes[key] = classes.get(key, 0) + 1
    by_hand = any(p.get("type") == "manual" for p in points)
    return {"automatic": automatic, "total": len(points), "classes": None if automatic and not by_hand else classes}
