"""An import's overall progress and time left, worked out here so every viewer
sees the same numbers and a page reload doesn't reset the estimate.

Overall progress weighs each step by how long it takes (MotionCor most).
Time left: the completion rate over the last few minutes, smoothed so it
settles instead of jumping, kept in memory per import (one backend process).
Before there's a history, the average rate since the import was created.
"""
import threading
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

STEP_WEIGHTS = {"png": 1, "fft": 1, "ctf": 2, "motioncor": 7}
_WINDOW_S = 180
_SMOOTHING = 0.3
_SAMPLE_EVERY_S = 30
_estimates: Dict[str, dict] = {}
_lock = threading.Lock()


def overall_percent(step_counts: Optional[dict], step_totals: Optional[dict], terminal: int, total: int) -> int:
    work_total = sum(w * (step_totals or {}).get(k, 0) for k, w in STEP_WEIGHTS.items())
    if work_total > 0:
        work_done = sum(w * (step_counts or {}).get(k, 0) for k, w in STEP_WEIGHTS.items())
        return min(100, round(work_done / work_total * 100))
    return round(terminal / total * 100) if total > 0 else 0


def problem_count(problems: List[dict], totals: dict) -> int:
    return sum(int(p.get("count") or 0) for p in problems or []) or int((totals or {}).get("failed") or 0)


def seconds_left(job_id: str, terminal: int, total: int, created_at: Optional[datetime]) -> Optional[int]:
    now = time.time()
    with _lock:
        state = _estimates.setdefault(job_id, {"samples": [], "rate": None})
        samples = state["samples"]
        if not samples or samples[-1][1] != terminal or now - samples[-1][0] > _SAMPLE_EVERY_S:
            samples.append((now, terminal))
        while len(samples) > 2 and now - samples[0][0] > _WINDOW_S:
            samples.pop(0)
        remaining = total - terminal
        if remaining <= 0 or terminal <= 0:
            if remaining <= 0:
                _estimates.pop(job_id, None)
            return None
        rate = None
        first_t, first_done = samples[0]
        if len(samples) >= 2 and terminal > first_done and now > first_t:
            rate = (terminal - first_done) / (now - first_t)
        elif created_at is not None:
            created = created_at if created_at.tzinfo else created_at.replace(tzinfo=timezone.utc)
            elapsed = now - created.timestamp()
            if elapsed > 0:
                rate = terminal / elapsed
        if rate and rate > 0:
            state["rate"] = rate if state["rate"] is None else _SMOOTHING * rate + (1 - _SMOOTHING) * state["rate"]
        return round(remaining / state["rate"]) if state["rate"] else None
