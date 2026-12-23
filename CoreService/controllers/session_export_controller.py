"""Export part of a session as a folder of links and star files."""
import logging
import os
from typing import Literal, Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.sqlalchemy_row_level_security import check_session_access
from database import get_db, session_local
from dependencies.auth import get_current_user_id
from models.sqlalchemy_models import ImageJob, Msession
from services.job_manager import job_manager
from services import session_processing
from services.session_export import (
    ExportCancelled, ExportSelection, build_plan, export_root, host_path, run_export,
)

logger = logging.getLogger(__name__)
session_export_router = APIRouter()
_JOB_KIND = "session-export"


class ExportStart(ExportSelection):
    name: str


class NewPicks(BaseModel):
    """A new Topaz run, for a session without picks."""
    diameter_angstrom: float = Field(gt=0, le=2000)
    threshold: float = Field(default=-3.0, ge=-8, le=8)


class ProcessMissing(ExportSelection):
    step: Literal["motioncor", "ctf", "picks"]
    new_picks: Optional[NewPicks] = None


def _session(db: Session, name: str, user_id: UUID, action: str = "read") -> Msession:
    session = db.query(Msession).filter(Msession.name == name, Msession.GCRecord.is_(None)).first()
    if not session:
        raise HTTPException(404, "Session not found")
    if not check_session_access(user_id, session.oid, action=action):
        raise HTTPException(403, "Access denied to this session")
    return session


def _validate(sel: ExportSelection) -> None:
    if not (sel.images or sel.ctf or sel.picks or sel.particles or sel.atlas):
        raise HTTPException(422, "Choose at least one thing to export")
    if sel.wants_picks and not sel.picking_run_name:
        raise HTTPException(422, "Choose which picks to export")


@session_export_router.post("/session/preview")
def preview(sel: ExportSelection, db: Session = Depends(get_db), user_id: UUID = Depends(get_current_user_id)):
    """What this selection would export, without writing anything."""
    session = _session(db, sel.session_name, user_id)
    summary = build_plan(db, session, sel).summary()
    # Space the particle stacks will take: one float32 box per particle.
    summary["stack_bytes"] = summary["particles"] * sel.box_size ** 2 * 4 if sel.particles else 0
    picks = summary["steps"].get("picks")
    if picks and picks["missing"]:
        picker = session_processing.picker_of_run(db, session.name, sel.picking_run_name)
        picks["picker"] = session_processing.describe_picker(picker) if picker else None
    for step, kind in session_processing.JOB_KINDS.items():
        if step in summary["steps"]:
            summary["steps"][step]["running_job"] = session_processing.active_job(db, session, kind)
    # Picking may be making a run the selection doesn't name yet.
    summary["picking_job"] = session_processing.picking_job(db, session)
    return summary


@session_export_router.post("/session/process")
async def process_missing(request: ProcessMissing, background: BackgroundTasks, db: Session = Depends(get_db),
                          user_id: UUID = Depends(get_current_user_id)):
    """Run MotionCor, CTF or picking on the images of this selection that lack it."""
    session = _session(db, request.session_name, user_id, action="write")
    sel = ExportSelection(**request.model_dump(exclude={"step", "new_picks"}))
    if request.step == "ctf":
        sel.ctf = True
    picker = None
    if request.step == "picks" and request.new_picks:
        sel.picks, sel.images = True, True
        sel.picking_run_name = session_processing.new_run_name(db, session)
    elif request.step == "picks" and not sel.picking_run_name:
        raise HTTPException(422, "Choose which picks to complete")
    if request.step != "picks":
        sel.max_resolution = None      # the limit needs CTF: run on all of them
    plan = await run_in_threadpool(build_plan, db, session, sel)
    missing = plan.missing.get(request.step) or []
    try:
        if request.step == "picks":
            if request.new_picks:
                if not missing:
                    raise session_processing.CannotRun("No motion-corrected images match this selection.")
                picker = session_processing.topaz_picker(db, session, missing, request.new_picks.diameter_angstrom,
                                                         request.new_picks.threshold)
            return session_processing.start_picks(db, session, sel.picking_run_name, missing, user_id, picker)
        job, new = session_processing.start_step(db, session, request.step, missing, str(user_id))
    except session_processing.CannotRun as exc:
        raise HTTPException(422, str(exc))
    if new:
        background.add_task(session_processing.send, job["job_id"], session.name, request.step)
    return job


_PROCESS_KINDS = (*session_processing.JOB_KINDS.values(), session_processing.PICKING_KIND)


def _process_job(db: Session, job_id: UUID, user_id: UUID, action: str) -> ImageJob:
    job = db.query(ImageJob).filter(ImageJob.oid == job_id, ImageJob.plugin_id.in_(_PROCESS_KINDS)).first()
    if not job or not job.msession_id:
        raise HTTPException(404, "Run not found")
    if not check_session_access(user_id, UUID(str(job.msession_id)), action=action):
        raise HTTPException(403, "Access denied")
    return job


@session_export_router.get("/session/process/{job_id}")
def process_status(job_id: UUID, db: Session = Depends(get_db), user_id: UUID = Depends(get_current_user_id)):
    _process_job(db, job_id, user_id, "read")
    return job_manager.get_job(str(job_id))


@session_export_router.post("/session/process/{job_id}/stop")
def process_stop(job_id: UUID, db: Session = Depends(get_db), user_id: UUID = Depends(get_current_user_id)):
    """Stop sending images, and stop waiting for the ones already sent
    (their results are still saved when they come). Also clears a run whose
    results were lost, e.g. after a restart."""
    job = _process_job(db, job_id, user_id, "write")
    job_manager.request_cancel(str(job_id))
    stopped = job_manager.cancel_job(str(job_id), reason="Stopped")
    if job.plugin_id == session_processing.PICKING_KIND:
        # cancel_job clears the flag the picking loop checks: set it again so
        # the loop stops before its next image.
        job_manager.request_cancel(str(job_id))
    return stopped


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
