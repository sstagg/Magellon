import os
import re
import logging
from typing import Optional
import uuid
from uuid import UUID

from fastapi import APIRouter, HTTPException, Depends, BackgroundTasks, Query
from sqlalchemy.orm import Session
from sqlalchemy import func

from database import get_db, session_local
from models.pydantic_models import MagellonImportJobDto, EpuImportJobDto, SerialEMImportJobDto
from models.sqlalchemy_models import ImageJob, ImageJobTask, ImportJobQueue
from services.importers.MagellonImporter import MagellonImporter
from dependencies.auth import get_current_user_id
from dependencies.permissions import require_permission
from core.session_ownership import set_import_owner
from services import import_queue, import_runners

import_router = APIRouter()
logger = logging.getLogger(__name__)

_TASK_STATUS_LABEL = {
    0: "queued",
    1: "running",
    2: "completed",
    3: "failed",
    4: "cancelled",
}

_TASK_STAGE_LABEL = {
    0: "import",
    1: "motioncor",
    2: "ctf",
    3: "processing",
    4: "processing",
    5: "particle_picking",
    6: "micrograph_denoise",
    7: "particle_extraction",
    8: "two_d_classification",
}


def _resolve_gpfs_path(path: str) -> str:
    """Resolve browser/container GPFS paths to this host's configured root."""

    normalized = path.replace("\\", "/")
    if normalized == "/gpfs" or normalized.startswith("/gpfs/"):
        try:
            from config import app_settings
            gpfs_root = app_settings.directory_settings.MAGELLON_GPFS_PATH
        except Exception:  # noqa: BLE001
            gpfs_root = None
        if gpfs_root:
            suffix = normalized.removeprefix("/gpfs").lstrip("/")
            return os.path.normpath(os.path.join(gpfs_root, suffix))
    return path


def gpfs_path_from_input(text: Optional[str]) -> str:
    """A folder or file the user typed (or chose) below the GPFS root, as this
    container sees it; '' when nothing is left. Accepts the host's root
    (e.g. /gpfs/research/stagg/...), /gpfs/..., or a path below the root, and
    tidies backslashes, doubled slashes and spaces around slashes (spaces
    inside a folder name are kept). Refuses a path that leaves the root."""
    path = (text or "").strip().replace("\\", "/")
    path = re.sub(r"\s*/\s*", "/", path)
    path = re.sub(r"/{2,}", "/", path)
    host_root = (os.environ.get("GPFS_PATH") or "/gpfs").rstrip("/")
    for root in (host_root, "/gpfs", host_root.lstrip("/"), "gpfs"):
        if root and (path == root or path.startswith(root + "/")):
            path = path[len(root):]
            break
    relative = path.strip("/")
    if not relative:
        return ""
    if os.path.normpath(relative).split("/")[0] == "..":
        raise HTTPException(status_code=422, detail=f"Not a folder below the GPFS root: {text}")
    return _resolve_gpfs_path("/gpfs/" + relative)


def _run_magellon_import(
    request: MagellonImportJobDto,
    job_id: UUID,
    user_id: UUID,
) -> None:
    """Run MagellonImporter on its own DB session, out of the request lifecycle.

    Scheduled by the ``/magellon-import`` endpoint via FastAPI's
    ``BackgroundTasks``. The request-scoped ``Session`` from ``get_db``
    has already been closed by the time this runs, so a fresh session
    is opened from ``session_local`` and closed deterministically.

    Exceptions are logged but never re-raised — the HTTP response has
    already been sent; the failure surfaces on the job row (status_id=5)
    and in the server log.
    """
    set_import_owner(user_id)  # sessions created by this import belong to the importer
    def _notify(event: str, **extra):
        try:
            # Relay-aware: works in the web backend and in import workers.
            from services.import_progress import publish as schedule_import_progress
            schedule_import_progress(str(job_id), {"job_id": str(job_id), "event": event, **extra})
        except Exception:
            pass

    from services.job_manager import job_manager as _jm

    db = session_local()
    try:
        _notify("started")
        importer = MagellonImporter()
        importer.pre_assigned_job_id = job_id
        importer.setup(request, db)
        result = importer.process(db)
        if result.get("status") == "failure":
            logger.error(
                "Magellon import job %s (user %s) failed: %s | error: %s",
                job_id, user_id, result.get("message"), result.get("error"),
            )
            try:
                _jm.fail_job(str(job_id), error=result.get("message") or "Import failed")
            except Exception:
                logger.exception("Could not mark import job %s as failed in DB", job_id)
            _notify("failed", message=result.get("message"))
        else:
            logger.info(
                "Magellon import job %s (user %s) completed: session=%s",
                job_id, user_id, result.get("session_name"),
            )
            try:
                _jm.complete_job(
                    str(job_id),
                    result={"session_name": result.get("session_name")},
                )
            except Exception:
                logger.exception("Could not mark import job %s as completed in DB", job_id)
            _notify("dispatched", session_name=result.get("session_name"))
    except Exception:  # noqa: BLE001 — background task must not propagate
        logger.exception(
            "Magellon import job %s (user %s) raised unhandled exception",
            job_id, user_id,
        )
        try:
            _jm.fail_job(str(job_id), error="Unhandled exception during import")
        except Exception:
            logger.exception("Could not mark import job %s as failed after exception", job_id)
        _notify("failed", message="Unhandled exception during import")
    finally:
        try:
            db.close()
        except Exception:
            logger.exception("Failed to close import background db session")


@import_router.get("/validate-magellon-directory")
def validate_directory(
    source_dir: str,
    user_id: UUID = Depends(get_current_user_id)  # ✅ Authentication required
):
    """
    Validate that a directory contains valid Magellon data structure.

    **Requires:** Authentication
    **Security:** Authenticated users can validate directory structures

    Returns:
    - Dict with validation status and message
    """
    try:
        source_dir = _resolve_gpfs_path(source_dir)
        logger.info(f"User {user_id} validating Magellon directory: {source_dir}")
        # Check source directory exists
        if not os.path.exists(source_dir):
            raise HTTPException(status_code=404, detail="Source directory not found")

        # Check session.json exists
        session_file = os.path.join(source_dir, "session.json")
        if not os.path.exists(session_file):
            raise HTTPException(status_code=400, detail="session.json not found")

        # Check required directories exist
        images_dir = os.path.join(source_dir,"home", "original")
        frames_dir = os.path.join(source_dir,"home", "frames")
        gains_dir = os.path.join(source_dir, "home", "gains")

        if not os.path.exists(images_dir):
            raise HTTPException(status_code=400, detail="original directory not found")

        if not os.path.exists(frames_dir):
            raise HTTPException(status_code=400, detail="frames directory not found")

        if not os.path.exists(gains_dir):
            raise HTTPException(status_code=400, detail="gains directory not found")

        logger.debug(f"Directory validation successful for user {user_id}")
        return {"status": "valid", "message": "Directory structure is valid"}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error validating directory for user {user_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))


@import_router.post("/magellon-import")
def import_directory(
    request: MagellonImportJobDto,
    background_tasks: BackgroundTasks,
    _: None = Depends(require_permission('msession', 'create')),  # ✅ Permission check
    user_id: UUID = Depends(get_current_user_id)  # ✅ Audit trail
):
    """
    Schedule import of a session from a directory containing session.json and image files.

    **Requires:** 'create' permission on 'msession' resource
    **Security:** Only users with session creation permission can import data

    The endpoint returns immediately with a generated ``job_id``; the
    full import runs in a FastAPI background task. Progress is surfaced
    via the existing Socket.IO channel; the job row can be polled via
    ``GET /job/{job_id}``. On a large session there is a brief window
    between the 202-style response and the first ImageJob row insert —
    the status endpoint will 404 during that window.

    Directory structure should be:
    /source_directory
        /session.json
        /images/
            image1.mrc
            image2.mrc
            ...
        /frames/
            image1_frames.mrc
            image2_frames.mrc
            ...
    """
    try:
        request.source_dir = _resolve_gpfs_path(request.source_dir)
        logger.info(f"User {user_id} scheduling Magellon import from: {request.source_dir}")
        # Validate source directory exists — fail fast before scheduling.
        if not os.path.exists(request.source_dir):
            raise HTTPException(status_code=404, detail=f"Source directory not found: {request.source_dir}")

        job_id = uuid.uuid4()
        import_runners.enqueue_magellon(request, job_id, user_id)

        return {
            "message": "Import scheduled",
            "job_id": str(job_id),
            "status": "scheduled",
            "imported_by": str(user_id),
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error scheduling import by user {user_id}: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@import_router.get("/jobs/active")
def get_active_job(
    all_users: bool = Query(False, description="Everyone's imports (administrators only)"),
    db_session: Session = Depends(get_db),
    user_id: UUID = Depends(get_current_user_id),
):
    """Return the most recently created import job that is still queued or running.

    Used by the frontend on mount to auto-resume progress monitoring after a
    page navigation or browser refresh. Returns 404 when no active job exists.
    """
    # The user's own imports (it used to return anyone's, so a member opening
    # the import page could be shown someone else's progress). The top-level
    # fields are the newest; "jobs" lists all of them for the top-bar chips.
    rows = import_queue.all_active_for_user(None if all_users and _is_admin(user_id) else user_id)
    if not rows:
        raise HTTPException(status_code=404, detail="No active import job")
    jobs = [{"job_id": row.id, "name": import_queue.job_name(row.kind, row.label),
             "status": row.status,
             "created_at": row.created_at.isoformat() if row.created_at else None}
            for row in rows]
    return {**jobs[0], "jobs": jobs}


@import_router.get("/job/{job_id}")
def get_job_status(
    job_id: str,
    db_session: Session = Depends(get_db),
    user_id: UUID = Depends(get_current_user_id)  # ✅ Authentication required
):
    """
    Get the current status of a job by job_id using the JobManager.

    **Requires:** Authentication
    **Security:** Authenticated users can check job status

    Returns:
        dict: Current job status including progress, current task, and completion status
    """
    try:
        logger.debug(f"User {user_id} checking job status: {job_id}")
        job = db_session.query(ImageJob).filter(ImageJob.oid == job_id).first()

        if not job:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")

        status_map = {
            0: "queued",
            1: "running",
            2: "completed",
            3: "failed",
            4: "cancelled",
        }

        return {
            "job_id": job_id,
            "name": job.name,
            "description": job.description,
            "status": status_map.get(job.status_id, "unknown"),
            "created_at": job.created_date.isoformat() if job.created_date else None,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving job status for user {user_id}: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"Error retrieving job status: {str(e)}"
        )


def _is_admin(user_id) -> bool:
    from services.casbin_service import CasbinService
    return "Administrator" in CasbinService.get_roles_for_user(str(user_id))


@import_router.post("/job/{job_id}/stop")
def stop_import(job_id: str, user_id: UUID = Depends(get_current_user_id)):
    """Stop an import and remove everything it created.

    Allowed for the user who started it and for administrators. A queued
    import is withdrawn. A running one is ended by its worker (even while
    still reading its session); its waiting CTF / MotionCor tasks are
    cancelled and late results dropped; then its session — which this
    import created, one name being one import — is deleted with its files.
    """
    import time

    from services import session_deletion
    from services.job_manager import job_manager

    row = import_queue.get(job_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Import not found: {job_id}")
    if row.owner_id != str(user_id) and not _is_admin(user_id):
        raise HTTPException(status_code=403, detail="You can only stop your own imports")

    if row.status == import_queue.QUEUED and import_queue.cancel(job_id):
        import_runners.cleanup(job_id)
        logger.warning("[import-stop] job=%s withdrawn from the queue by %s", job_id, user_id)
        return {"job_id": job_id, "status": "cancelled", "session_deleted": False}

    row = import_queue.get(job_id)
    if row.status in (import_queue.RUNNING, import_queue.STOPPING):
        # The worker checks every couple of seconds and ends the import.
        import_queue.request_stop(job_id)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and import_queue.get(job_id).status == import_queue.STOPPING:
            time.sleep(1)
    elif row.status == import_queue.DONE:
        job = job_manager.get_job(job_id, include_result=False) if _job_exists(job_id) else None
        if job is None or job["status"] not in ("queued", "running"):
            raise HTTPException(status_code=409, detail="This import has already finished; delete its session instead.")
    else:
        raise HTTPException(status_code=409, detail=f"This import is already {row.status}.")

    # From here on, late plugin results for this job are dropped.
    import_queue.mark_stopped(job_id)
    try:
        job_manager.request_cancel(job_id)  # tells CTF / MotionCor to skip its tasks
    except LookupError:
        pass  # stopped before it created its job
    except Exception:
        logger.warning("[import-stop] job=%s: cancel message not sent", job_id, exc_info=True)
    # With no other import queued or running, everything waiting for CTF /
    # MotionCor is this import's: drop it now. (Otherwise the plugins skip
    # this import's tasks as they reach them, by job id.)
    if not any(import_queue.stats()[k] for k in ("running", "waiting")):
        _purge_import_task_queues(job_id)

    deleted = None
    session = session_deletion.find_session(row.label) if row.label else None
    if session is not None:
        if session_deletion.other_jobs(session.oid, UUID(job_id)) == 0:
            deleted = session_deletion.delete_session(session.oid)
        else:
            logger.warning("[import-stop] job=%s: session %s also holds other imports; kept", job_id, row.label)
    if not deleted:
        try:
            job_manager.cancel_job(job_id, reason="Stopped by the user")
        except LookupError:
            pass
    logger.warning("[import-stop] job=%s stopped by %s; session deleted: %s", job_id, user_id, bool(deleted))
    return {"job_id": job_id, "status": "cancelled", "session_deleted": bool(deleted),
            "session_name": row.label, "removed": deleted}


def _job_exists(job_id: str) -> bool:
    db = session_local()
    try:
        return db.query(ImageJob.oid).filter(ImageJob.oid == UUID(job_id)).first() is not None
    finally:
        db.close()


@import_router.delete("/session/{session_name}")
def delete_session(session_name: str, user_id: UUID = Depends(get_current_user_id)):
    """Delete a session: its records and its files in Magellon's storage.

    Allowed for its owner (with a role that can import) and administrators.
    Refused while an import or processing for it is still running — stop it
    first. Research storage is never touched.
    """
    from core.sqlalchemy_row_level_security import check_session_access
    from services import session_deletion

    session = session_deletion.find_session(session_name)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_name}")
    if not (_is_admin(user_id) or check_session_access(user_id, session.oid, "delete")):
        raise HTTPException(status_code=403, detail="You can only delete your own sessions")
    db = session_local()
    try:
        active_import = (db.query(ImportJobQueue).filter(
            ImportJobQueue.label == session_name, ImportJobQueue.status.in_(import_queue.ACTIVE)).first())
        running_job = (db.query(ImageJob).filter(
            ImageJob.msession_id == str(session.oid), ImageJob.status_id.in_((0, 1))).first())
    finally:
        db.close()
    if active_import is not None or running_job is not None:
        raise HTTPException(status_code=409, detail=f"'{session_name}' is still being imported or processed; stop it first.")
    result = session_deletion.delete_session(session.oid)
    logger.warning("[session-delete] %s deleted by %s", session_name, user_id)
    return result


@import_router.get("/session-name/check")
def check_session_name(name: str, user_id: UUID = Depends(get_current_user_id)):
    """Whether a new import may use this session name (one name, one import)."""
    from services import session_names

    reason = session_names.problem(name)
    return {"name": name, "available": reason is None, "reason": reason}


@import_router.delete("/job/{job_id}/queue")
def cancel_queued_import(
    job_id: str,
    user_id: UUID = Depends(get_current_user_id),
):
    """Withdraw an import that is still waiting in the queue.

    Allowed for the user who submitted it and for administrators. An import
    that has already started can't be withdrawn this way.
    """
    from services.casbin_service import CasbinService

    row = import_queue.get(job_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
    is_admin = "Administrator" in CasbinService.get_roles_for_user(str(user_id))
    if row.owner_id != str(user_id) and not is_admin:
        raise HTTPException(status_code=403, detail="You can only cancel your own imports")
    if row.status != "queued":
        raise HTTPException(status_code=409, detail=f"The import is already {row.status} and can't be cancelled")
    if not import_queue.cancel(job_id):
        raise HTTPException(status_code=409, detail="The import started just now and can't be cancelled")
    import_runners.cleanup(job_id)
    logger.warning("[import-queue] job=%s cancelled by %s", job_id, user_id)
    return {"job_id": job_id, "status": "cancelled"}


def _step_results(db_session, job_id) -> list:
    """Per plugin step: results back, failures and the commonest reason."""
    try:
        from plugins.controller_jobs import import_step_results
        return import_step_results(db_session, job_id)
    except Exception:
        logger.debug("step results unavailable for %s", job_id, exc_info=True)
        return []


def _latest_step_counts(job_id) -> dict:
    """The import's latest per-step counters (``step_counts`` / ``step_totals``)."""
    from core.socketio_server import _step_progress_cache
    data = _step_progress_cache.get(str(job_id)) or {}
    return {key: data[key] for key in ("step_counts", "step_totals") if key in data}


def _purge_import_task_queues(job_id) -> None:
    """Empty the CTF and MotionCor task queues (only imports use them)."""
    from config import app_settings
    from magellon_sdk.bus.binders.rmq._client import RabbitmqClient

    settings = app_settings.rabbitmq_settings
    client = RabbitmqClient(settings)
    try:
        client.connect()
        for queue in (settings.CTF_QUEUE_NAME or "ctf_tasks_queue",
                      settings.MOTIONCOR_QUEUE_NAME or "motioncor_tasks_queue"):
            removed = client.channel.queue_purge(queue=queue).method.message_count
            logger.warning("[import-stop] job=%s: removed %d waiting task(s) from %s", job_id, removed, queue)
    except Exception:
        logger.warning("[import-stop] job=%s: could not empty the plugin queues", job_id, exc_info=True)
    finally:
        try:
            client.close_connection()
        except Exception:
            pass


@import_router.get("/job/{job_id}/summary")
def get_job_summary(
    job_id: str,
    db_session: Session = Depends(get_db),
    user_id: UUID = Depends(get_current_user_id),
):
    """Return import job status plus task counts grouped for operator UI."""
    try:
        logger.debug("User %s checking import job summary: %s", user_id, job_id)
        job = db_session.query(ImageJob).filter(ImageJob.oid == job_id).first()
        if not job:
            # Not started yet (its image_job row is created when it runs), or it
            # ended before getting that far: answer from the durable queue.
            queued = import_queue.get(job_id)
            if queued is not None:
                queue = import_queue.stats()
                # "done" with no image_job row: the importer stopped before it
                # created its job (e.g. an invalid path) — that's a failure.
                derived = {"queued": "queued", "running": "running", "stopping": "running", "done": "failed",
                           "failed": "failed", "cancelled": "cancelled"}.get(queued.status, queued.status)
                error = queued.error or (
                    "The import stopped before it started processing; check the import "
                    "settings (paths, session name) and try again."
                    if queued.status == "done" else None)
                return {
                    "job_id": job_id,
                    "name": import_queue.job_name(queued.kind, queued.label),
                    "status": derived,
                    "derived_status": derived,
                    "error": error,
                    "queue_position": import_queue.position(job_id) if queued.status == "queued" else None,
                    "queue_waiting": queue["waiting"],
                    "queue_limit": queue["limit"],
                    "total_tasks": 0,
                    "terminal_tasks": 0,
                    "totals": {},
                    "by_category": {},
                    "created_at": queued.created_at.isoformat() if queued.created_at else None,
                }
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")

        rows = (
            db_session.query(
                ImageJobTask.stage,
                ImageJobTask.status_id,
                func.count(ImageJobTask.oid),
            )
            .filter(ImageJobTask.job_id == job_id)
            .group_by(ImageJobTask.stage, ImageJobTask.status_id)
            .all()
        )

        by_category: dict[str, dict[str, int]] = {}
        totals = {label: 0 for label in _TASK_STATUS_LABEL.values()}
        total = 0
        for stage, status_id, count in rows:
            category = _TASK_STAGE_LABEL.get(stage or 0, f"stage_{stage}")
            status = _TASK_STATUS_LABEL.get(status_id or 0, "unknown")
            by_category.setdefault(category, {})
            by_category[category][status] = by_category[category].get(status, 0) + count
            totals[status] = totals.get(status, 0) + count
            total += count

        terminal = (
            totals.get("completed", 0)
            + totals.get("failed", 0)
            + totals.get("cancelled", 0)
        )
        status_map = {
            0: "queued",
            1: "running",
            2: "completed",
            3: "failed",
            4: "cancelled",
        }
        job_status = status_map.get(job.status_id, "unknown")
        if job_status in ("failed", "cancelled"):
            # The job can fail before its tasks run (e.g. a missing gains/
            # folder); tasks then stay queued forever, so the job's own
            # terminal state wins or the UI would show "running" indefinitely.
            derived_status = job_status
        elif total > 0 and terminal >= total:
            # Partial success: completed unless every task failed; the
            # failures are listed under "problems" (JobManager.record_task_finished).
            if totals.get("failed", 0) >= total:
                derived_status = "failed"
            elif totals.get("cancelled", 0) >= total:
                derived_status = "cancelled"
            else:
                derived_status = "completed"
        elif total > 0:
            derived_status = "running"
        else:
            derived_status = job_status

        processed = job.processed_json or {}
        result = processed.get("result") if isinstance(processed.get("result"), dict) else {}
        problems = result.get("problems")
        if problems is None and processed.get("failed_tasks"):
            from collections import Counter
            grouped = Counter((f.get("step"), f.get("reason")) for f in processed["failed_tasks"].values())
            problems = [{"step": st, "reason": rs, "count": n} for (st, rs), n in grouped.most_common()]
        from services.import_progress_math import overall_percent, problem_count, seconds_left
        step_info = _latest_step_counts(job_id)
        return {
            "job_id": job_id,
            "name": job.name,
            "status": job_status,
            "derived_status": derived_status,
            # Worked out here for the progress window (services/import_progress_math.py).
            "overall_percent": overall_percent(step_info.get("step_counts"), step_info.get("step_totals"), terminal, total),
            "task_percent": round(terminal / total * 100) if total > 0 else 0,
            "problem_count": problem_count(problems or [], totals),
            "eta_seconds": seconds_left(job_id, terminal, total, job.created_date) if derived_status == "running" else None,
            "error": processed.get("error"),
            "warning": processed.get("warning"),
            "problems": problems or [],
            "queue_position": None,
            "total_tasks": total,
            "terminal_tasks": terminal,
            "totals": totals,
            "by_category": by_category,
            "created_at": job.created_date.isoformat() if job.created_date else None,
            **step_info,
            "step_results": _step_results(db_session, job_id),
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error retrieving import job summary for user %s: %s", user_id, e)
        raise HTTPException(
            status_code=500,
            detail=f"Error retrieving import job summary: {str(e)}",
        )


class _ImportFailedBeforeJob(RuntimeError):
    """An import failed before its image_job row existed; raised so the import
    queue (services/import_queue.py) records the reason for the UI."""


def _has_epu_metadata(path: str) -> bool:
    """Whether an EPU folder holds any .xml metadata (stops at the first)."""
    for _, _, files in os.walk(path):
        if any(name.lower().endswith(".xml") for name in files):
            return True
    return False


def _run_epu_import(request: EpuImportJobDto, job_id: UUID, user_id: UUID) -> None:
    set_import_owner(user_id)  # sessions created by this import belong to the importer
    def _notify(event: str, **extra):
        try:
            # Relay-aware: works in the web backend and in import workers.
            from services.import_progress import publish as schedule_import_progress
            schedule_import_progress(str(job_id), {"job_id": str(job_id), "event": event, **extra})
        except Exception:
            pass

    from services.importers.EPUImporter import EPUImporter
    from services.job_manager import job_manager as _jm
    db = session_local()
    try:
        logger.warning("[EPU] background import started: job=%s user=%s path=%s", job_id, user_id, request.epu_dir_path)
        _notify("started")
        importer = EPUImporter()
        importer.pre_assigned_job_id = job_id
        importer.setup(request, db)
        result = importer.process(db)
        if result.get("status") == "failure":
            error = result.get("message") or "EPU import failed"
            _notify("failed", message=error)
            try:
                _jm.fail_job(str(job_id), error=error)
            except LookupError:
                # Failed before its job row existed: raise so the import
                # queue records the reason for the progress window.
                raise _ImportFailedBeforeJob(error)
        else:
            _jm.complete_job(str(job_id), result={"session_name": result.get("session_name")})
            _notify("dispatched", session_name=result.get("session_name"))
            logger.info("[EPU] background import completed: job=%s session=%s", job_id, result.get("session_name"))
    except _ImportFailedBeforeJob:
        raise
    except Exception as exc:
        logger.exception("[EPU] unhandled exception in background import for job=%s", job_id)
        _notify("failed", message="Unhandled exception during EPU import")
        try:
            from services.job_manager import job_manager as _jm2
            _jm2.fail_job(str(job_id), error=f"Unhandled exception during EPU import: {exc}")
        except LookupError:
            raise _ImportFailedBeforeJob(f"Unhandled exception during EPU import: {exc}")
    finally:
        db.close()


@import_router.post("/epu-import")
def import_epu_directory(
    request: EpuImportJobDto,
    background_tasks: BackgroundTasks,
    _: None = Depends(require_permission('msession', 'create')),
    user_id: UUID = Depends(get_current_user_id)
):
    if not os.path.exists(request.epu_dir_path):
        raise HTTPException(
            status_code=404,
            detail=f"EPU directory not found: {request.epu_dir_path}"
        )
    if not _has_epu_metadata(request.epu_dir_path):
        raise HTTPException(
            status_code=422,
            detail=(f"No EPU metadata (.xml files) found in {request.epu_dir_path}. "
                    "Choose the EPU session folder (the one holding the grid-square folders), "
                    "not a sub-folder such as gains."),
        )
    job_id = uuid.uuid4()
    logger.warning("[EPU] scheduling background import: job=%s user=%s", job_id, user_id)
    import_runners.enqueue_epu(request, job_id, user_id)
    return {"message": "Import scheduled", "job_id": str(job_id), "imported_by": str(user_id)}




@import_router.get("/validate-epu-directory")
def validate_epu_directory(
    source_dir: str,
    user_id: UUID = Depends(get_current_user_id)  # ✅ Authentication required
):
    """
    Validate that a directory contains valid EPU data structure.

    **Requires:** Authentication
    **Security:** Authenticated users can validate directory structures

    Parameters:
    - source_dir: Path to the EPU directory

    Returns:
    - Dict with validation status and message
    """
    try:
        logger.info(f"User {user_id} validating EPU directory: {source_dir}")
        # Check source directory exists
        if not os.path.exists(source_dir):
            raise HTTPException(status_code=404, detail="Source directory not found")

        # Check for XML files
        xml_files = [f for f in os.listdir(source_dir) if f.endswith('.xml')]
        if not xml_files:
            raise HTTPException(status_code=400, detail="No XML metadata files found in directory")

        # Check for image files (TIFF)
        image_files = [f for f in os.listdir(source_dir) if f.endswith('.tiff') or f.endswith('.tif')]
        if not image_files:
            raise HTTPException(status_code=400, detail="No TIFF image files found in directory")

        # Verify matching between XML and image files
        xml_basenames = [os.path.splitext(f)[0] for f in xml_files]
        image_basenames = [os.path.splitext(f)[0] for f in image_files]

        matching_files = set(xml_basenames).intersection(set(image_basenames))
        if not matching_files:
            raise HTTPException(status_code=400, detail="No matching XML and image files found")

        logger.debug(f"EPU directory validation successful for user {user_id}: {len(matching_files)} matching files")
        return {
            "status": "valid",
            "message": f"Directory contains valid EPU data with {len(matching_files)} matching files"
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error validating EPU directory for user {user_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))


def _run_serialem_import(
    request: SerialEMImportJobDto,
    job_id: UUID,
    user_id: UUID,
) -> None:
    """Run SerialEmImporter in a background task so the HTTP response returns immediately.

    Opens its own DB session (the request-scoped session is already closed).
    Exceptions are caught and logged; failure surfaces on the job row and server log.
    """
    set_import_owner(user_id)  # sessions created by this import belong to the importer
    def _notify(event: str, **extra):
        try:
            # Relay-aware: works in the web backend and in import workers.
            from services.import_progress import publish as schedule_import_progress
            schedule_import_progress(str(job_id), {"job_id": str(job_id), "event": event, **extra})
        except Exception:
            pass

    from services.importers.SerialEmImporter import SerialEmImporter
    from services.job_manager import job_manager as _jm

    db = session_local()
    try:
        _notify("started")
        importer = SerialEmImporter()
        importer.pre_assigned_job_id = job_id
        importer.setup(request, db)
        result = importer.process(db)
        if result.get("status") == "failure":
            logger.error(
                "SerialEM import job %s (user %s) failed: %s | error: %s",
                job_id, user_id, result.get("message"), result.get("error"),
            )
            try:
                _jm.fail_job(str(job_id), error=result.get("message") or "Import failed")
            except Exception:
                logger.exception("Could not mark SerialEM import job %s as failed", job_id)
            _notify("failed", message=result.get("message"))
        else:
            logger.info(
                "SerialEM import job %s (user %s) completed: session=%s",
                job_id, user_id, result.get("session_name"),
            )
            try:
                _jm.complete_job(str(job_id), result={"session_name": result.get("session_name")})
            except Exception:
                logger.exception("Could not mark SerialEM import job %s as completed", job_id)
            _notify("dispatched", session_name=result.get("session_name"))
    except Exception:
        logger.exception("SerialEM import job %s (user %s) raised unhandled exception", job_id, user_id)
        try:
            _jm.fail_job(str(job_id), error="Unhandled exception during import")
        except Exception:
            logger.exception("Could not mark SerialEM import job %s as failed after exception", job_id)
        _notify("failed", message="Unhandled exception during import")
    finally:
        try:
            db.close()
        except Exception:
            logger.exception("Failed to close SerialEM import background db session")


@import_router.post("/serialem-import")
def import_serialem_directory(
    request: SerialEMImportJobDto,
    background_tasks: BackgroundTasks,
    _: None = Depends(require_permission('msession', 'create')),  # ✅ Permission check
    user_id: UUID = Depends(get_current_user_id)  # ✅ Audit trail
):
    """
    Import SerialEM data from a directory containing metadata and image files.

    **Requires:** 'create' permission on 'msession' resource
    **Security:** Only users with session creation permission can import SerialEM data

    Returns immediately with a job_id; the import runs in the background.
    Poll /export/job/{job_id}/summary for progress.
    """
    if not os.path.exists(request.serial_em_dir_path):
        raise HTTPException(
            status_code=404,
            detail=f"SerialEM directory not found: {request.serial_em_dir_path}"
        )

    job_id = uuid.uuid4()
    logger.warning("User %s scheduling SerialEM import from %s (job=%s)", user_id, request.serial_em_dir_path, job_id)
    import_runners.enqueue_serialem(request, job_id, user_id)

    return {
        "message": "Import scheduled",
        "job_id": str(job_id),
        "imported_by": str(user_id),
    }
