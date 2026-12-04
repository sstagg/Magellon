"""Export part of a session as a folder of links and star files."""
import logging
import os
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy.orm import Session

from core.sqlalchemy_row_level_security import check_session_access
from database import get_db, session_local
from dependencies.auth import get_current_user_id
from models.sqlalchemy_models import ImageJob, Msession
from services.job_manager import job_manager
from services.session_export import (
    ExportCancelled, ExportSelection, build_plan, export_root, host_path, run_export,
)

logger = logging.getLogger(__name__)
session_export_router = APIRouter()
_JOB_KIND = "session-export"


class ExportStart(ExportSelection):
    name: str


def _session(db: Session, name: str, user_id: UUID) -> Msession:
    session = db.query(Msession).filter(Msession.name == name, Msession.GCRecord.is_(None)).first()
    if not session:
        raise HTTPException(404, "Session not found")
    if not check_session_access(user_id, session.oid, action="read"):
        raise HTTPException(403, "Access denied to this session")
    return session


def _validate(sel: ExportSelection) -> None:
    if not (sel.images or sel.ctf or sel.picks or sel.particles or sel.motioncorr or sel.atlas):
        raise HTTPException(422, "Choose at least one thing to export")
    if sel.wants_picks and not sel.picking_run_name:
        raise HTTPException(422, "Choose which picks to export")


@session_export_router.post("/session/preview")
def preview(sel: ExportSelection, db: Session = Depends(get_db), user_id: UUID = Depends(get_current_user_id)):
    """What this selection would export, without writing anything."""
    return build_plan(db, _session(db, sel.session_name, user_id), sel).summary()


@session_export_router.post("/session/start")
def start(request: ExportStart, background: BackgroundTasks, db: Session = Depends(get_db),
          user_id: UUID = Depends(get_current_user_id)):
    session = _session(db, request.session_name, user_id)
    _validate(request)
    try:
        target = export_root(session.name, request.name)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if os.path.lexists(target) or os.path.lexists(target + ".part"):
        raise HTTPException(409, "An export with this name already exists. Choose another name.")
    job = job_manager.create_job(
        plugin_id=_JOB_KIND, name=f"Export: {session.name} / {request.name}",
        settings=request.model_dump(mode="json"), user_id=str(user_id), msession_id=str(session.oid))
    sel = ExportSelection(**request.model_dump(exclude={"name"}))
    background.add_task(_run, job["job_id"], sel, target)
    return {"job_id": job["job_id"], "folder": host_path(os.path.dirname(target)) + "/" + request.name}


def _run(job_id: str, sel: ExportSelection, target: str) -> None:
    try:
        job_manager.mark_running(job_id)
        with session_local() as db:
            session = db.query(Msession).filter(Msession.name == sel.session_name,
                                                Msession.GCRecord.is_(None)).first()
            if session is None:
                raise RuntimeError("The session no longer exists")
            plan = build_plan(db, session, sel)
            name = session.name
        if not plan.images and not plan.overview:
            raise RuntimeError("Nothing matches this selection")
        result = run_export(
            plan, name, sel, target,
            progress=lambda n, total: job_manager.update_progress(job_id, progress=min(99, n * 100 // total)),
            cancelled=lambda: job_manager.is_cancelled(job_id))
        job_manager.complete_job(job_id, result=result, num_items=result["images"])
    except ExportCancelled:
        job_manager.cancel_job(job_id)
    except Exception as exc:  # noqa: BLE001 - the job must settle
        logger.exception("Session export %s failed", job_id)
        job_manager.fail_job(job_id, error=str(exc))


def _job(db: Session, job_id: UUID, user_id: UUID) -> ImageJob:
    job = db.query(ImageJob).filter(ImageJob.oid == job_id, ImageJob.plugin_id == _JOB_KIND).first()
    if not job:
        raise HTTPException(404, "Export not found")
    if not job.msession_id or not check_session_access(user_id, UUID(str(job.msession_id)), action="read"):
        raise HTTPException(403, "Access denied to this export")
    return job


@session_export_router.get("/session/jobs/{job_id}")
def job_status(job_id: UUID, db: Session = Depends(get_db), user_id: UUID = Depends(get_current_user_id)):
    _job(db, job_id, user_id)
    return job_manager.get_job(str(job_id))


@session_export_router.post("/session/jobs/{job_id}/stop")
def stop(job_id: UUID, db: Session = Depends(get_db), user_id: UUID = Depends(get_current_user_id)):
    job = _job(db, job_id, user_id)
    if str(job.user_id or "") not in ("", str(user_id)):
        raise HTTPException(403, "Only the person who started this export can stop it")
    job_manager.request_cancel(str(job_id))
    return {"stopping": True}
