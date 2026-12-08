"""Run what an export needs but a session is missing: MotionCor, CTF or picks.

MotionCor and CTF are sent exactly as the Leginon import sent them (same
code, same settings, same gain), using what the import stored: its request
(import_job_queue), each image's movie (image_job_task) and the image record.
Only the frame count isn't stored; it is read from Leginon (read only).

Picks repeat the picker and settings of the latest job that wrote the run.
A run of hand picks has none, so it can't be repeated here. A session with no
picks gets a new Topaz run from the particle diameter the user gives.

Each run is a job with one task per image. Results come back through the
usual result processor, which settles the job when every image has reported.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import text
from sqlalchemy.orm import Session

from config import GAINS_SUB_URL, DEFECTS_SUB_URL, MAGELLON_HOME_DIR, app_settings
from database import session_local
from models.pydantic_models import LeginonFrameTransferJobDto, LeginonFrameTransferTaskDto
from models.sqlalchemy_models import Image, ImageJob, ImageJobTask, Msession
from services.job_manager import STATUS_QUEUED, STATUS_RUNNING, job_manager

logger = logging.getLogger(__name__)

STEPS = {"motioncor": "MotionCor", "ctf": "CTF"}
JOB_KINDS = {"motioncor": "session-motioncor", "ctf": "session-ctf"}
PICKING_KIND = "particle-picking/template-picker"   # what batch picking jobs are filed under


class CannotRun(Exception):
    """Why a step can't be re-run for this session (shown to the user)."""


# --- MotionCor and CTF ------------------------------------------------------

def import_request(db: Session, session_name: str) -> Dict[str, Any]:
    """The newest Leginon import request that made this session."""
    rows = db.execute(text(
        "SELECT kind, payload FROM import_job_queue WHERE label = :name "
        "AND status IN ('done', 'running', 'stopping') ORDER BY created_at DESC"), {"name": session_name})
    for kind, payload in rows:
        payload = json.loads(payload) if isinstance(payload, str) else payload
        dto = (payload or {}).get("dto") or {}
        if (dto.get("magellon_session_name") or dto.get("session_name")) != session_name:
            continue
        if kind != "leginon":
            raise CannotRun("Re-running is only available for sessions imported from Leginon so far.")
        return payload
    raise CannotRun("The import that made this session isn't recorded, so its settings aren't known.")


def active_job(db: Session, session: Msession, kind: str) -> Optional[str]:
    job = (db.query(ImageJob.oid)
           .filter(ImageJob.msession_id == str(session.oid), ImageJob.plugin_id == kind,
                   ImageJob.status_id.in_((STATUS_QUEUED, STATUS_RUNNING)))
           .order_by(ImageJob.created_date.desc()).first())
    return str(job[0]) if job else None


def start_step(db: Session, session: Msession, step: str, image_ids: List[Any], user_id: str) -> Tuple[Dict[str, Any], bool]:
    """Create the job (one task per image); send() does the work. Returns
    (job, new): a run already going for this step is returned instead."""
    if step not in STEPS:
        raise CannotRun(f"Unknown step {step}")
    if not image_ids:
        raise CannotRun("Nothing is missing.")
    import_request(db, session.name)          # fail now, not in the background
    running = active_job(db, session, JOB_KINDS[step])
    if running:
        return job_manager.get_job(running), False
    task_ids = [uuid.uuid4() for _ in image_ids]
    return job_manager.create_job(
        plugin_id=JOB_KINDS[step],
        name=f"{STEPS[step]} for missing images: {session.name} ({len(image_ids)})",
        settings={"session_name": session.name, "step": step},
        task_ids=task_ids, image_ids=[str(i) for i in image_ids],
        user_id=user_id, msession_id=str(session.oid)), True


def send(job_id: str, session_name: str, step: str) -> None:
    """Send each of the job's images to its plugin (runs in the background)."""
    from services.leginon_frame_transfer_job_service import LeginonFrameTransferJobService

    service = None
    try:
        job_manager.mark_running(job_id, progress=0)
        with session_local() as db:
            payload = import_request(db, session_name)
            tasks = (db.query(ImageJobTask, Image)
                     .join(Image, Image.oid == ImageJobTask.image_id)
                     .filter(ImageJobTask.job_id == uuid.UUID(job_id)).all())
            movies = _movies(db, [image.oid for _, image in tasks])
            work = [(str(task.oid), image, movies.get(image.oid)) for task, image in tasks]
            for _, image in tasks:
                db.expunge(image)

        dto = LeginonFrameTransferJobDto.model_validate(payload["dto"])
        dto.leginon_mysql_pass = dto.leginon_mysql_pass or app_settings.leginon_db_settings.PASSWORD
        dto.job_id = uuid.UUID(job_id)
        dto.task_list = []
        service = LeginonFrameTransferJobService()
        service.setup_data(dto)
        if dto.images_directory:
            dto.camera_directory = dto.frames_directory      # as the import did
        frames = {}
        if step == "motioncor":
            _use_import_gain(service, payload, dto)
            service.open_leginon_connection()
            frames = _frame_counts(service, [image.previous_id for _, image, _ in work])

        for task_id, image, movie in work:
            if job_manager.is_cancelled(job_id):
                break
            _send_one(service, dto, job_id, task_id, image, movie, step, frames)
    except Exception as exc:  # noqa: BLE001 - the job must settle
        logger.exception("Re-running %s for %s failed", step, session_name)
        job_manager.fail_job(job_id, error=str(exc))
    finally:
        if service is not None:
            service.close_connections()


def _send_one(service, dto, job_id, task_id, image: Image, movie, step: str, frames: Dict[int, int]) -> None:
    frame_name, frame_path, image_path = movie or (None, None, image.path)
    task = LeginonFrameTransferTaskDto(
        task_id=uuid.UUID(task_id), job_id=uuid.UUID(job_id), task_alias=f"rerun_{step}_{image.name}",
        file_name=image.name, image_id=image.oid, image_name=os.path.basename(image_path or ""),
        image_path=image_path, frame_name=frame_name, frame_path=frame_path, job_dto=dto, status=1,
        pixel_size=float(image.pixel_size) if image.pixel_size else None,
        binning_x=int(image.binning_x or 1),
        acceleration_voltage=float(image.acceleration_voltage) if image.acceleration_voltage else None,
        spherical_aberration=float(image.spherical_aberration) if image.spherical_aberration else None,
        flip_gain=service._get_default("flip_gain", 0), rot_gain=service._get_default("rot_gain", 0),
        total_dose=float(image.dose) if image.dose is not None else None,
        frame_count=frames.get(image.previous_id),
    )
    job_manager.expect_task_steps(task_id, [step])
    if step == "motioncor" and not frame_name:
        outcome = {"error": "No movie recorded for this image"}
    elif step == "motioncor":
        outcome = service.compute_motioncor_task(image_path, task) or {}
    else:
        outcome = service.compute_ctf_task(image_path, task) or {}
    if "on the way" not in str(outcome.get("message", "")):
        reason = outcome.get("error") or outcome.get("message") or "Not sent"
        job_manager.record_task_finished(job_id, task_id, failed=True, step=STEPS[step], reason=reason)


def _movies(db: Session, image_ids) -> Dict[Any, Tuple[str, str, str]]:
    """Each image's movie as its import recorded it: (name, path, image path)."""
    found = {}
    for image_id, name, path, image_path in (
            db.query(ImageJobTask.image_id, ImageJobTask.frame_name, ImageJobTask.frame_path,
                     ImageJobTask.image_path)
            .filter(ImageJobTask.image_id.in_(image_ids), ImageJobTask.frame_name.isnot(None))):
        found.setdefault(image_id, (name, path, image_path))
    return found


def _use_import_gain(service, payload: Dict[str, Any], dto) -> None:
    """The gain and defects files the import used."""
    session = dto.magellon_session_name or dto.session_name
    for field, attr, folder in (("gains_file", "gains_path", GAINS_SUB_URL),
                                ("defects_file", "defects_path", DEFECTS_SUB_URL)):
        upload = (payload.get("uploads") or {}).get(field)
        if upload:   # uploaded in the browser: the import saved it in the session
            saved = os.path.join(MAGELLON_HOME_DIR, session, folder.rstrip("/\\"),
                                 os.path.basename(upload["filename"].replace("\\", "/")))
            if os.path.exists(saved):
                setattr(service, attr, saved)
    service._setup_gains_defects(session)


def _frame_counts(service, leginon_ids) -> Dict[int, int]:
    ids = [int(i) for i in leginon_ids if i]
    if not ids:
        return {}
    marks = ",".join(["%s"] * len(ids))
    service.leginon_cursor.execute(
        "SELECT ai.DEF_id AS id, cem.nframes AS n FROM AcquisitionImageData ai "
        "LEFT JOIN CameraEMData cem ON ai.`REF|CameraEMData|camera` = cem.DEF_id "
        f"WHERE ai.DEF_id IN ({marks})", ids)
    return {row["id"]: row["n"] for row in service.leginon_cursor.fetchall() if row["n"]}


# --- Picks ------------------------------------------------------------------

def picker_of_run(db: Session, session_name: str, run_name: str) -> Optional[Dict[str, Any]]:
    """The picker and settings of the newest job that wrote this run, or None
    (hand picks, or a run older than its job records)."""
    rows = db.execute(text(
        "SELECT plugin_id, settings FROM image_job WHERE JSON_UNQUOTE(JSON_EXTRACT(settings, '$.ipp_name')) = :run "
        "ORDER BY created_date DESC LIMIT 50"), {"run": run_name})
    for plugin_id, settings in rows:
        settings = json.loads(settings) if isinstance(settings, str) else (settings or {})
        in_session = (settings.get("session_name") == session_name
                      or f"/{session_name}/" in str(settings.get("image_path") or ""))
        params = settings.get("picker_params") or settings.get("engine_opts")
        if not in_session or not isinstance(params, dict) or not params:
            continue
        backend = settings.get("backend") or settings.get("target_backend") or plugin_id or ""
        if "topaz" not in backend.lower():
            # Batches didn't record their picker: template files mean Template Picker.
            backend = "template-picker" if params.get("template_paths") else "topaz"
        return {"backend": "topaz" if "topaz" in backend.lower() else "template-picker", "params": params}
    return None


def describe_picker(picker: Dict[str, Any]) -> str:
    p = picker["params"]
    if picker["backend"] == "topaz":
        parts = [f"Topaz {p.get('model', '')}".strip(), f"threshold {p.get('threshold')}",
                 f"radius {p.get('radius')}"]
    else:
        parts = ["Template Picker", f"{len(p.get('template_paths') or [])} templates",
                 f"threshold {p.get('threshold')}"]
    if p.get("diameter_angstrom"):
        parts.append(f"diameter {p['diameter_angstrom']} Å")
    return ", ".join(parts)


TOPAZ_SCALE = 8      # Topaz shrinks the image this much before picking


def picking_job(db: Session, session: Msession) -> Optional[str]:
    """A batch picking job of this session that is still going."""
    job = (db.query(ImageJob.oid)
           .filter(ImageJob.msession_id == str(session.oid), ImageJob.plugin_id == PICKING_KIND,
                   ImageJob.status_id.in_((STATUS_QUEUED, STATUS_RUNNING)),
                   text("JSON_EXTRACT(image_job.settings, '$.num_images') IS NOT NULL"))
           .order_by(ImageJob.created_date.desc()).first())
    return str(job[0]) if job else None


def new_run_name(db: Session, session: Msession) -> str:
    from datetime import datetime
    from services.session_export import PICKING_TYPE
    from models.sqlalchemy_models import ImageMetaData
    taken = {r[0] for r in (db.query(ImageMetaData.name).join(Image, Image.oid == ImageMetaData.image_id)
                            .filter(Image.session_id == session.oid, ImageMetaData.type == PICKING_TYPE).distinct())}
    base = f"Topaz {datetime.now():%Y-%m-%d %H:%M}"
    name, n = base, 2
    while name in taken:
        name, n = f"{base} ({n})", n + 1
    return name


def topaz_picker(db: Session, session: Msession, image_ids: List[Any], diameter: float, threshold: float) -> Dict[str, Any]:
    """Topaz settings for a new run. Its radius is the closest two picks may
    be, in the shrunk image's pixels: one particle diameter, so touching
    particles are both picked but one particle isn't picked twice. Picking
    works on the original image, so its pixel size is used."""
    from services.session_export import raw_pixel_size
    pixel = next((p for p in (raw_pixel_size(i) for i in db.query(Image).filter(Image.oid.in_(image_ids[:5])).all()) if p), None)
    if not pixel:
        raise CannotRun("Could not read the pixel size of these images.")
    radius = max(1, round(diameter / (pixel * TOPAZ_SCALE)))
    return {"backend": "topaz", "params": {
        "model": "resnet16", "scale": TOPAZ_SCALE, "radius": radius, "threshold": threshold,
        "diameter_angstrom": diameter, "image_pixel_size": round(pixel, 4)}}


def start_picks(db: Session, session: Msession, run_name: str, image_ids: List[Any], user_id,
                picker: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    from controllers.particle_picking_controller import _run_batch_job
    from services.particle_picking.models import BatchImageEntry, BatchPickRequest

    if not image_ids:
        raise CannotRun("Nothing is missing.")
    picker = picker or picker_of_run(db, session.name, run_name)
    if picker is None:
        raise CannotRun("These picks have no saved picker settings (hand picks?). Pick the missing images on the picking page.")
    names = dict(db.query(Image.oid, Image.name).filter(Image.oid.in_(image_ids)).all())
    request = BatchPickRequest(
        session_name=session.name, ipp_name=run_name, picker_params=picker["params"],
        backend=picker["backend"],
        images=[BatchImageEntry(oid=str(i), name=names[i]) for i in image_ids if i in names])
    job = job_manager.create_job(
        plugin_id=PICKING_KIND, name=f"Batch particle picking ({len(request.images)} images)",
        settings={"session_name": session.name, "num_images": len(request.images), "ipp_name": run_name,
                  "picker_params": picker["params"], "backend": picker["backend"],
                  "image_ids": [e.oid for e in request.images]},
        user_id=str(user_id), msession_id=str(session.oid))
    asyncio.get_running_loop().create_task(_run_batch_job(job["job_id"], request, str(user_id), None))
    return job
