"""In-process result writer — folded in from the out-of-tree
``magellon_result_processor`` plugin (P3).

The plugin used to own this logic and reach into the Magellon DB
directly. That broke invariant I2 ("plugins never touch the DB"):
schema migrations had to chase a separate deploy artefact, and a
plugin crash could leave half-written rows. Promoting the writer
into CoreService gives us:

  - One process owning the per-task DB write (status_id + stage),
    same session that records the metadata.
  - A clear contract for plugins: publish ``TaskResultMessage`` to your
    out-queue and stop. The platform projects it.

Shape and behaviour are kept identical to the old plugin so the
existing characterization tests keep their value — see
``tests/test_task_output_processor.py``.
"""
from __future__ import annotations

import json
import logging
import math
import os
import shutil
import uuid
from datetime import datetime
from typing import Any, Dict, Iterable, Optional

from sqlalchemy.exc import DBAPIError, IntegrityError, InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from config import MAGELLON_HOME_DIR
from magellon_sdk.models import TaskResultMessage
from models.pydantic_models_settings import OutQueueConfig, OutQueueType
from magellon_sdk.errors import RetryableError
from models.sqlalchemy_models import Artifact, ImageJob, ImageJobTask, ImageMetaData, TaskResultReceipt

logger = logging.getLogger(__name__)

# ImageJobTask.status_id values — must match services.job_manager.
STATUS_QUEUED = 0
STATUS_RUNNING = 1
STATUS_COMPLETED = 2
STATUS_FAILED = 3

# ImageJobTask.stage values — per task-type code. The stage is the
# position of that step in the per-image (or aggregate) pipeline:
#   1 = MotionCor              (TaskCategory.code == 5)
#   2 = CTF                    (TaskCategory.code == 2)
#   3 = SquareDetection        (TaskCategory.code == 6)
#   4 = HoleDetection          (TaskCategory.code == 7)
#   5 = TopazParticlePicking   (TaskCategory.code == 8)
#   6 = MicrographDenoising    (TaskCategory.code == 9)
#   7 = ParticleExtraction     (TaskCategory.code == 10)  Phase 5
#   8 = TwoDClassification     (TaskCategory.code == 4)   Phase 7
#  12 = ParticlePicking        (TaskCategory.code == 3)   manual step
# Unknown task types land at 99 so operators can spot them in the UI.
_TASK_TYPE_TO_STAGE = {5: 1, 2: 2, 6: 3, 7: 4, 8: 5, 9: 6, 10: 7, 4: 8, 3: 12}
_DEFAULT_STAGE = 99

# TaskCategory codes for the artifact-producing categories handled below.
# Kept as bare ints (matching the SDK constants) so we don't pull a
# magellon_sdk import into this hot path just for two switch-cases.
_TASK_TYPE_PARTICLE_PICKING = 3          # PARTICLE_PICKING (template-picker / boxnet)
_TASK_TYPE_TOPAZ_PARTICLE_PICKING = 8   # TOPAZ_PARTICLE_PICKING — separate queue/code
_TASK_TYPE_PARTICLE_EXTRACTION = 10     # PARTICLE_EXTRACTION
_TASK_TYPE_TWO_D_CLASSIFICATION = 4     # TWO_D_CLASSIFICATION

# Artifact.kind discriminator values. Mirrors magellon_sdk.models.artifact.ArtifactKind
# but kept local to avoid a cross-package coupling on the enum string.
_ARTIFACT_KIND_PARTICLE_STACK = "particle_stack"
_ARTIFACT_KIND_CLASS_AVERAGES = "class_averages"

# Default category id when no OutQueueConfig matches — preserves the
# old plugin's fallback so existing rows keep their lineage.
_DEFAULT_CATEGORY_ID = 10
# Result values bigger than this (e.g. MotionCor's patch-alignment data,
# CTFFIND's rotational average) are written to a file in the session folder;
# the database keeps {"file": path, "bytes": n}.
OFFLOAD_BYTES = 8 * 1024
# Wait before retrying a result that failed on a transient database error.
TRANSIENT_RETRY_SECONDS = 5


def offload_to_file(destination_dir: str, stem: str, key: str, text: str, ext: str) -> Dict[str, Any]:
    """Write one large result value to a file in ``destination_dir`` and
    return the reference the database keeps instead."""
    os.makedirs(destination_dir, exist_ok=True)
    path = os.path.join(destination_dir, f"{stem}_{key}{ext}")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    return {"file": path, "bytes": len(text.encode("utf-8"))}


def _is_transient(exc: BaseException) -> bool:
    """A database error worth retrying: lost connection, deadlock, lock
    timeout, server restarting."""
    return isinstance(exc, (OperationalError, InterfaceError)) or (
        isinstance(exc, DBAPIError) and exc.connection_invalidated)


def _confidence_from_score(score: float, *, is_log_likelihood: bool) -> float:
    """Return a 0..1 display confidence for saved particle-picking points."""
    if not math.isfinite(score):
        return 0.0
    if is_log_likelihood:
        # Topaz scores are log-likelihood ratios. Sigmoid keeps the raw
        # score available while making the UI confidence/stat widgets sane.
        if score >= 0:
            z = math.exp(-score)
            return 1.0 / (1.0 + z)
        z = math.exp(score)
        return z / (1.0 + z)
    return max(0.0, min(score, 1.0))


def _move_file_to_directory(file_path: str, destination_dir: str) -> bool:
    """Move ``file_path`` into ``destination_dir``, creating it if missing.

    Plugins write output under their canonical ``/gpfs/jobs/...`` path.
    On Windows (or any host where MAGELLON_GPFS_PATH != /gpfs) that path
    is not a real filesystem path — translate it first so shutil.move
    finds the file.

    Best-effort: a missing source or a failed move (e.g. a permission
    error on the destination) is logged and skipped rather than raised
    — the metadata write should still happen so the UI can surface the
    failure. Returns whether the file now actually lives at the
    destination; callers must not treat the destination path as
    authoritative when this is False, or they'll silently read
    whatever (possibly stale) file already happens to be sitting there
    instead of the one that was just produced.
    """
    try:
        if not file_path:
            return False
        from core.paths import from_canonical_gpfs_path
        host_path = from_canonical_gpfs_path(file_path)
        os.makedirs(destination_dir, exist_ok=True)
        filename = os.path.basename(host_path)
        target = os.path.join(destination_dir, filename)
        if not os.path.exists(host_path) and os.path.exists(target):
            return True  # moved by an earlier delivery of the same result
        shutil.move(host_path, target)
        return True
    except Exception as exc:
        logger.warning("Could not move %s to %s: %s", file_path, destination_dir, exc)
        return False



# (job, step, reason) already shown in the Logs panel: an import whose every
# movie fails the same way logs it once, not once per image.
_logged_failures: set = set()


def _log_failure(task_result, step: str, reason: str) -> None:
    """Show a failed plugin task in the frontend's Logs panel."""
    key = (str(task_result.job_id), step, reason)
    if key in _logged_failures:
        return
    if len(_logged_failures) > 10000:
        _logged_failures.clear()
    _logged_failures.add(key)
    image = os.path.basename(getattr(task_result, "image_path", None) or "") or "an image"
    session = getattr(task_result, "session_name", None) or "?"
    try:
        from core.socketio_server import schedule_log
        schedule_log("error", step.lower(),
                     f"{step} failed for {image} in {session}: {reason} "
                     "(other images with the same error aren't listed again)")
    except Exception:
        logger.debug("could not send the failure to the Logs panel", exc_info=True)


def _failure_reason(task_result) -> str:
    """The most useful one-line reason a plugin gave for a failed task.

    Plugins put the specific cause in ``description`` (an exception text or
    the tool's stderr) and a generic phrase in ``message``.
    """
    import re

    text = (getattr(task_result, "description", None) or "").strip()
    lines = [re.sub(r"^An error occurred:\s*", "", ln).strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    # Prefer a line that names the error; else the last line of the output.
    reason = next((ln for ln in reversed(lines) if re.search(r"error|fail|mismatch|not found|invalid", ln, re.I)), None)
    reason = reason or (lines[-1] if lines else None) or getattr(task_result, "message", None) or "task failed"
    return reason[:200]

class TaskOutputProcessor:
    """Project a ``TaskResultMessage`` into the Magellon DB + on-disk layout.

    One instance is built per delivered message. It owns the SQLAlchemy
    session for the duration of ``process()`` and closes it in the
    ``finally`` block — the broker thread keeps no long-lived ORM state.
    """

    def __init__(
        self,
        db: Session,
        out_queues: Optional[Iterable[OutQueueConfig]] = None,
        magellon_home_dir: Optional[str] = None,
    ) -> None:
        self.db = db
        self.magellon_home_dir = magellon_home_dir or MAGELLON_HOME_DIR
        self._queue_type_output_config = self._build_queue_type_output_config(
            out_queues or []
        )

    @staticmethod
    def _build_queue_type_output_config(
        out_queues: Iterable[OutQueueConfig],
    ) -> Dict[str, Dict[str, Any]]:
        """Map ``queue_type`` → ``{dir_name, category}`` for fast lookup.

        Keyed by the enum's *string value* (e.g. ``"ctf"``) because
        ``task_result.type.name.lower()`` produces a string, not the enum.
        """
        return {
            cfg.queue_type.value: {"dir_name": cfg.dir_name, "category": cfg.category}
            for cfg in out_queues
        }

    def _get_queue_type_output_dir(self, queue_type: str) -> Optional[str]:
        return self._queue_type_output_config.get(queue_type, {}).get("dir_name")

    def _get_queue_type_category(self, queue_type: str) -> Optional[int]:
        return self._queue_type_output_config.get(queue_type, {}).get("category")

    def _use_task_session_name(self, task_result: TaskResultMessage) -> None:
        """Results belong to the session their task's job imported into.

        The name a plugin echoes back is whatever the dispatcher put on the
        task; for a Leginon import under a custom name that was the Leginon
        session name, so results landed in another session's folder. The
        database knows the real session: use it.
        """
        if not task_result.task_id:
            return
        try:
            from models.sqlalchemy_models import ImageJob, Msession
            job_id = (self.db.query(ImageJobTask.job_id)
                      .filter(ImageJobTask.oid == task_result.task_id).scalar())
            session_id = job_id and self.db.query(ImageJob.msession_id).filter(ImageJob.oid == job_id).scalar()
            row = session_id and self.db.query(Msession.name).filter(Msession.oid == uuid.UUID(str(session_id))).first()
        except Exception:
            logger.debug("session lookup for task %s failed", task_result.task_id, exc_info=True)
            return
        if row and row[0] and row[0] != task_result.session_name:
            logger.info("Result for task %s: session %r → %r (the task's own session)",
                        task_result.task_id, task_result.session_name, row[0])
            task_result.session_name = row[0]

    def _get_destination_dir(self, task_result: TaskResultMessage) -> str:
        task_type = task_result.type.name.lower() if task_result.type else "unknown"
        dir_name = self._get_queue_type_output_dir(task_type) or task_type
        file_name = os.path.splitext(os.path.basename(task_result.image_path or ""))[0]
        return os.path.join(
            self.magellon_home_dir,
            task_result.session_name or "",
            dir_name,
            file_name,
        )

    def _process_output_files(
        self, task_result: TaskResultMessage, destination_dir: str
    ) -> Dict[str, str]:
        """Move every plugin-emitted output file under ``destination_dir``.

        Returns a ``{original_path: final_path}`` map so the caller can
        rewrite path-shaped fields on ``output_data`` before the
        artifact writer reads them (2026-05-04 reviewer-flagged High #3).
        Files that fail to move keep their original path in the map so
        downstream code at least surfaces something (the warning is
        logged in ``_move_file_to_directory``).
        """
        remap: Dict[str, str] = {}
        for output_file in task_result.output_files or []:
            src = output_file.path
            if not src:
                continue
            new_path = os.path.join(destination_dir, os.path.basename(src))
            moved = _move_file_to_directory(src, destination_dir)
            if moved:
                # Update the OutputFile in place so the result's
                # ``output_files`` list also points at the post-move path.
                output_file.path = new_path
                remap[src] = new_path
            else:
                # The move failed (e.g. permission denied) — the file is
                # still sitting at `src`. Mapping to `new_path` here would
                # make downstream readers (_save_particle_picks et al.)
                # load whatever file happens to already exist at the
                # destination — stale data from a previous successful
                # run, or nothing at all — instead of the result that was
                # just produced. Keep pointing at the real, current file.
                remap[src] = src
        return remap

    # Path-shaped output_data keys whose values get rewritten when
    # _process_output_files moves their target. Listed explicitly so
    # we never accidentally rewrite scalar/non-path fields. New
    # artifact-producing categories should add their canonical path
    # keys here (or the artifact row will store stale paths).
    _PATH_KEYS_FOR_REWRITE = (
        # extraction
        "mrcs_path",
        "star_path",
        "json_path",
        # 2D classification
        "class_averages_path",
        "assignments_csv_path",
        "class_counts_csv_path",
        "run_summary_path",
        "iteration_history_path",
        "aligned_stack_path",
        # generic
        "output_path",
        "particles_json_path",
        "diagnostic_image_path",
        "artifact_path",
        "log_path",
        "aligned_mrc_path",
    )

    def _rewrite_output_paths(
        self,
        task_result: TaskResultMessage,
        remap: Dict[str, str],
    ) -> None:
        """Apply the file-move remap to ``task_result.output_data`` so
        the artifact writer (and any downstream consumer) sees the
        post-move paths. Only path-shaped keys are touched (see
        :attr:`_PATH_KEYS_FOR_REWRITE`); scalars round-trip untouched.
        """
        out = task_result.output_data
        if not out or not remap:
            return
        for key in self._PATH_KEYS_FOR_REWRITE:
            v = out.get(key)
            if isinstance(v, str) and v in remap:
                out[key] = remap[v]
        task_result.output_data = out

    def _save_particle_picks(self, task_result: TaskResultMessage) -> None:
        """Persist particle picks from a PARTICLE_PICKING task result.

        Reads the picks from ``particles_json_path`` in ``output_data``,
        converts to the UI point shape, and writes an ``ImageMetaData``
        row (type=5) under the image.  No-ops gracefully when the image_id
        or path is missing so a bad delivery doesn't abort the whole result.
        """
        if not task_result.image_id:
            logger.warning("_save_particle_picks: no image_id — skipping save")
            return

        out = task_result.output_data or {}
        json_path = out.get("particles_json_path")
        ipp_name = out.get("ipp_name") or "Auto-pick"

        # Plugin writes picks to disk; load them back here.
        particles_payload: list[dict] = []
        # Prefer the exact micrograph shape the plugin reported; the
        # bounding-box estimate below is only a fallback for plugins
        # that don't echo image_shape.
        image_shape: list[int] | None = None
        out_shape = out.get("image_shape")
        if isinstance(out_shape, (list, tuple)) and len(out_shape) == 2:
            image_shape = [int(out_shape[0]), int(out_shape[1])]
        if json_path:
            try:
                from core.paths import from_canonical_gpfs_path
                host_path = from_canonical_gpfs_path(json_path)
                if os.path.exists(host_path):
                    with open(host_path, "r") as f:
                        raw = json.load(f)
                    if isinstance(raw, list):
                        import time as _time
                        now_ms = int(_time.time() * 1000)
                        type_code = task_result.type.code if task_result.type else None
                        is_topaz = type_code == _TASK_TYPE_TOPAZ_PARTICLE_PICKING
                        threshold = float(out.get("threshold", -3.0 if is_topaz else 0.35))
                        max_x, max_y, max_radius = 0, 0, 0
                        for idx, p in enumerate(raw):
                            if isinstance(p, dict):
                                score = float(p.get("score", 0.0))
                                center = p.get("center")
                                if isinstance(center, (list, tuple)) and len(center) >= 2:
                                    px, py = float(center[0]), float(center[1])
                                else:
                                    px, py = float(p.get("x", 0)), float(p.get("y", 0))
                                radius = int(p.get("radius", 0))
                                max_x = max(max_x, int(px))
                                max_y = max(max_y, int(py))
                                max_radius = max(max_radius, radius)
                                point = {
                                    "x": px,
                                    "y": py,
                                    "id": f"auto-{now_ms}-{idx}",
                                    "type": "auto",
                                    "confidence": _confidence_from_score(
                                        score,
                                        is_log_likelihood=is_topaz,
                                    ),
                                    "score": score,
                                    "class": "1" if score >= threshold else "4",
                                    "timestamp": now_ms,
                                }
                                if radius > 0 and not is_topaz:   # Topaz's is its pick spacing
                                    point["radius"] = radius
                                particles_payload.append(point)
                        if particles_payload and image_shape is None:
                            # Fallback: derive image dimensions from the
                            # bounding box of picks when the plugin didn't
                            # report image_shape. The actual image edge is
                            # roughly max_coord + radius pixels away.
                            image_w = max_x + max_radius
                            image_h = max_y + max_radius
                            image_shape = [image_h, image_w]
            except Exception:
                logger.exception("_save_particle_picks: failed to read %s", json_path)

        meta_data = json.dumps({"image_shape": image_shape}) if image_shape else None

        # Upsert: if a record with the same name already exists for this
        # image, update it; otherwise create a new one.
        existing = (
            self.db.query(ImageMetaData)
            .filter(
                ImageMetaData.image_id == task_result.image_id,
                ImageMetaData.name == ipp_name,
            )
            .first()
        )
        if existing:
            existing.data_json = particles_payload
            existing.data = meta_data
            existing.last_modified_date = __import__("datetime").datetime.now()
        else:
            self.db.add(
                ImageMetaData(
                    oid=uuid.uuid4(),
                    name=ipp_name,
                    created_date=__import__("datetime").datetime.now(),
                    image_id=task_result.image_id,
                    type=5,
                    data=meta_data,
                    data_json=particles_payload,
                )
            )

    def _replace_old_result(self, task_result: TaskResultMessage, name: str) -> None:
        """A re-run of CTF or MotionCor replaces the image's earlier result
        (e.g. a CTF measured with the wrong pixel size), so pages that read
        one result per image read the new one."""
        failed = task_result.status is not None and task_result.status.code == STATUS_FAILED
        if (not failed and task_result.type and task_result.type.name in ("CTF", "MotionCor")
                and task_result.image_id):
            self.db.query(ImageMetaData).filter(
                ImageMetaData.image_id == task_result.image_id, ImageMetaData.name == name,
            ).delete(synchronize_session=False)

    def _save_output_data(self, task_result: TaskResultMessage) -> None:
        if task_result.output_data:
            self._replace_old_result(task_result, f"{task_result.type.name} Data")
            self.db.add(
                ImageMetaData(
                    oid=uuid.uuid4(),
                    name=f"{task_result.type.name} Data",
                    data=json.dumps(task_result.output_data).encode("utf-8"),
                    image_id=task_result.image_id,
                )
            )

    def _save_metadata(self, task_result: TaskResultMessage) -> None:
        if not task_result.meta_data:
            return
        try:
            meta_list_dicts = [m.dict(exclude_none=True) for m in task_result.meta_data]
            task_type = task_result.type.name.lower() if task_result.type else "unknown"
            category_id = (
                self._get_queue_type_category(task_type) or _DEFAULT_CATEGORY_ID
            )
            self._replace_old_result(task_result, f"{task_result.type.name} Meta Data")
            self.db.add(
                ImageMetaData(
                    oid=uuid.uuid4(),
                    name=f"{task_result.type.name} Meta Data",
                    data_json=meta_list_dicts,
                    image_id=task_result.image_id,
                    category_id=category_id,
                )
            )
        except (ValueError, TypeError, json.JSONDecodeError) as json_err:
            logger.error("JSON error saving metadata: %s", json_err)

    def _cache_fields_for_task(
        self, task_id: Optional[uuid.UUID],
    ) -> Dict[str, Optional[str]]:
        """Look up the dispatch-cache fields for a result's originating task.

        PE2 (PIPELINE_ERGONOMICS_PLAN §PE2) stamps four fields onto every
        new Artifact row:

          - ``producer_plugin_id``      from ``ImageJobTask.plugin_id``
          - ``producer_plugin_version`` from ``ImageJobTask.plugin_version``
          - ``params_hash``             SHA-256 of the task's input params
          - ``input_set_hash``          SHA-256 of the input artifact OID set

        Returns ``{}``-equivalent values when the task can't be found or
        the originating task didn't carry plugin provenance — the
        artifact row still writes, the cache lookup just won't be able
        to hit on it. Non-fatal by design.
        """
        if task_id is None:
            return {
                "producer_plugin_id": None,
                "producer_plugin_version": None,
                "params_hash": None,
                "input_set_hash": None,
            }
        task = (
            self.db.query(ImageJobTask)
            .filter(ImageJobTask.oid == task_id)
            .first()
        )
        if task is None:
            return {
                "producer_plugin_id": None,
                "producer_plugin_version": None,
                "params_hash": None,
                "input_set_hash": None,
            }

        # Lazy import to avoid a cross-package dependency at module
        # load time — the cache helpers live in magellon_sdk.
        from magellon_sdk.cache import (
            compute_input_set_hash,
            compute_params_hash,
        )

        params = task.data_json or {}
        # The "input set" is the artifact OIDs the task consumed.
        # Today only TWO_D_CLASSIFICATION carries an explicit
        # particle_stack_id; PARTICLE_EXTRACTION feeds an image_id
        # which isn't an Artifact yet (per the rollout doc) — use the
        # subject_id when subject_kind names an artifact-typed subject.
        input_oids: list = []
        ps_id = params.get("particle_stack_id") if isinstance(params, dict) else None
        if ps_id:
            input_oids.append(ps_id)
        # Subject-axis fallback — when subject_kind is an artifact kind,
        # subject_id is the input OID even without an explicit field.
        if task.subject_kind in ("particle_stack", "class_averages") and task.subject_id:
            input_oids.append(task.subject_id)

        return {
            "producer_plugin_id": task.plugin_id,
            "producer_plugin_version": task.plugin_version,
            "params_hash": compute_params_hash(params if isinstance(params, dict) else None),
            "input_set_hash": compute_input_set_hash(input_oids),
        }

    def _maybe_write_artifact(self, task_result: TaskResultMessage) -> Optional[uuid.UUID]:
        """If this result belongs to an artifact-producing category,
        write a new ``artifact`` row and return its id.

        Per ratified rule 6 (project_artifact_bus_invariants.md):
        artifacts are immutable. A re-run produces a *new* row; we
        never UPDATE an existing one. Per rule 1: only refs and
        scalar summaries cross from ``output_data`` into the row —
        the file content stays on disk.

        Categories handled today:

          * PARTICLE_EXTRACTION (code 10) → kind=``particle_stack``
            with ``mrcs_path`` / ``star_path`` / ``particle_count`` /
            ``apix`` / ``box_size`` populated.
          * TWO_D_CLASSIFICATION (code 4) → kind=``class_averages``
            with ``mrcs_path`` set to the class-averages stack;
            ``data_json`` carries the assignments / counts paths and
            ``source_particle_stack_id`` for lineage.

        Anything else returns ``None`` — the rest of the projection
        runs unchanged (status_id, stage, ImageMetaData, etc.).

        PE2 (2026-05-12): every artifact row also carries dispatch-cache
        fields (``producer_plugin_id`` / ``producer_plugin_version`` /
        ``params_hash`` / ``input_set_hash``) computed from the
        originating task — see :meth:`_cache_fields_for_task`.
        """
        if task_result.type is None:
            return None

        type_code = task_result.type.code
        out = task_result.output_data or {}
        artifact_id = uuid.uuid4()
        cache_fields = self._cache_fields_for_task(task_result.task_id)

        if type_code == _TASK_TYPE_PARTICLE_EXTRACTION:
            row = Artifact(
                oid=artifact_id,
                kind=_ARTIFACT_KIND_PARTICLE_STACK,
                producing_job_id=task_result.job_id,
                producing_task_id=task_result.task_id,
                msession_id=task_result.session_name,
                mrcs_path=out.get("mrcs_path"),
                star_path=out.get("star_path"),
                particle_count=out.get("particle_count"),
                apix=out.get("apix"),
                box_size=out.get("box_size"),
                data_json={
                    "json_path": out.get("json_path"),
                    "source_micrograph_path": task_result.image_path,
                    "edge_width": out.get("edge_width"),
                },
                **cache_fields,
            )
            self.db.add(row)
            return artifact_id

        if type_code == _TASK_TYPE_TWO_D_CLASSIFICATION:
            # 2026-05-04 reviewer-flagged High #5: lineage as a real
            # FK column. Pre-fix this lived only in data_json; "all
            # classifications of stack X" was a JSON scan with no
            # integrity. data_json keeps the same key as a back-compat
            # copy for one release.
            source_id = out.get("source_particle_stack_id")
            source_artifact_id = None
            if source_id:
                if isinstance(source_id, str):
                    try:
                        source_artifact_id = uuid.UUID(source_id)
                    except ValueError:
                        source_artifact_id = None
                else:
                    source_artifact_id = source_id

            row = Artifact(
                oid=artifact_id,
                kind=_ARTIFACT_KIND_CLASS_AVERAGES,
                producing_job_id=task_result.job_id,
                producing_task_id=task_result.task_id,
                msession_id=task_result.session_name,
                source_artifact_id=source_artifact_id,
                mrcs_path=out.get("class_averages_path"),
                # No star_path — class averages don't carry STAR
                # metadata, only assignments + counts CSV.
                particle_count=out.get("num_particles_classified"),
                apix=out.get("apix"),
                data_json={
                    "assignments_csv_path": out.get("assignments_csv_path"),
                    "class_counts_csv_path": out.get("class_counts_csv_path"),
                    "run_summary_path": out.get("run_summary_path"),
                    "iteration_history_path": out.get("iteration_history_path"),
                    "aligned_stack_path": out.get("aligned_stack_path"),
                    "num_classes_emitted": out.get("num_classes_emitted"),
                    # Back-compat copy; downstream readers should
                    # prefer artifact.source_artifact_id.
                    "source_particle_stack_id": out.get("source_particle_stack_id"),
                },
                **cache_fields,
            )
            self.db.add(row)
            return artifact_id

        return None

    def _advance_task_state(
        self,
        task_result: TaskResultMessage,
        *,
        status_id: int,
    ) -> None:
        """Advance the ``image_job_task`` row for this result.

        Sets ``status_id`` (COMPLETED / FAILED) and ``stage`` (derived
        from task-type code). Without this the frontend's progress bar
        stalls at "pending" regardless of actual outcome.
        """
        if task_result.task_id is None:
            logger.warning("TaskResultMessage has no task_id — skipping ImageJobTask advance")
            return

        db_task = (
            self.db.query(ImageJobTask)
            .filter(ImageJobTask.oid == task_result.task_id)
            .first()
        )
        if db_task is None:
            logger.warning(
                "ImageJobTask %s not found — cannot advance state", task_result.task_id
            )
            return

        db_task.status_id = status_id
        type_code = task_result.type.code if task_result.type else None
        db_task.stage = _TASK_TYPE_TO_STAGE.get(type_code, _DEFAULT_STAGE)

        # Provenance (P4). Only overwrite when the plugin sent values —
        # leaving them None would erase the previous attempt's record on
        # a retry, and we want the audit trail to favour what we know.
        if task_result.plugin_id is not None:
            db_task.plugin_id = task_result.plugin_id
        if task_result.plugin_version is not None:
            db_task.plugin_version = task_result.plugin_version

        # Subject axis backfill (Phase 3c, 2026-05-03). The runner
        # echoes subject_kind/subject_id from TaskMessage onto every
        # TaskResultMessage (Phase 3b). Use those values to backfill
        # the ``image_job_task`` row when dispatch left them unset —
        # specifically for tasks created before the importer was
        # taught the subject axis. We do not OVERWRITE a non-default
        # subject because dispatch is the authoritative writer.
        if (
            getattr(task_result, "subject_kind", None) is not None
            and getattr(db_task, "subject_kind", None) in (None, "image")
            and task_result.subject_kind != "image"
        ):
            # Only escalate beyond the DDL default ('image') when the
            # result asserts a richer subject. This protects the
            # back-compat path where importers haven't been migrated
            # yet — they leave subject_kind at its 'image' default
            # and we accept the result's stronger claim.
            db_task.subject_kind = task_result.subject_kind
        if (
            getattr(task_result, "subject_id", None) is not None
            and getattr(db_task, "subject_id", None) is None
        ):
            db_task.subject_id = task_result.subject_id

    def _job_gone(self, job_id: str, task_id: str) -> bool:
        """Whether the result's job and task no longer exist (session deleted)."""
        return (self.db.get(ImageJob, uuid.UUID(job_id)) is None
                and self.db.get(ImageJobTask, uuid.UUID(task_id)) is None)

    def _already_processed(self, task_id, step: str) -> bool:
        return self.db.get(TaskResultReceipt, (str(task_id), step)) is not None

    def _offload_large_values(self, task_result: TaskResultMessage, destination_dir: str) -> None:
        """Write result values bigger than OFFLOAD_BYTES to files next to the
        result's other outputs, keeping only a reference in the database."""
        stem = (os.path.splitext(os.path.basename(task_result.image_path or ""))[0]
                or str(task_result.task_id or uuid.uuid4()))
        for item in task_result.meta_data or []:
            value = getattr(item, "value", None)
            if isinstance(value, str) and len(value) > OFFLOAD_BYTES:
                item.value = json.dumps(offload_to_file(destination_dir, stem, item.key, value, ".json"))
        output = task_result.output_data
        if isinstance(output, dict):
            for key, value in list(output.items()):
                text = value if isinstance(value, str) else json.dumps(value)
                if len(text) > OFFLOAD_BYTES:
                    output[key] = offload_to_file(destination_dir, stem, key, text,
                                                  ".txt" if isinstance(value, str) else ".json")

    def process(self, task_result: TaskResultMessage) -> Dict[str, Any]:
        """Project the result. Returns a small dict for caller logging.

        For artifact-producing categories (PARTICLE_EXTRACTION,
        TWO_D_CLASSIFICATION) we also write one ``artifact`` row per
        result and project its id back into ``output_data`` under a
        category-specific key (``particle_stack_id`` for extraction,
        ``class_averages_id`` for classification) so downstream
        consumers can address by id without joining through the
        producing task.

        Each (task, step) result is applied once: its receipt, outputs,
        task state and effect on the job commit in one transaction, and a
        redelivered result finds its receipt and is skipped. Failures raise
        (``RetryableError`` for transient database errors) so the consumer
        retries the result and, if it keeps failing, dead-letters it —
        never drops it.
        """
        type_name = task_result.type.name if task_result.type else "unknown"
        step = type_name.lower()
        task_id = str(task_result.task_id) if task_result.task_id else None
        job_id = str(task_result.job_id) if task_result.job_id else None
        try:
            if task_id and self._already_processed(task_id, step):
                logger.info("TaskOutputProcessor: %s result for task %s already applied — skipped",
                            type_name, task_id)
                return {"message": f"{type_name} result already processed"}

            if job_id and task_id and self._job_gone(job_id, task_id):
                # Its session was deleted: nothing left to attach it to.
                logger.info("TaskOutputProcessor: %s result for task %s of deleted job %s ignored",
                            type_name, task_id, job_id)
                return {"message": f"{type_name} result of a deleted job ignored"}

            self._use_task_session_name(task_result)
            destination_dir = self._get_destination_dir(task_result)

            # 2026-05-04 fix (reviewer-flagged High #3). Pre-fix order
            # was: move files → write artifact rows pointing at the
            # ORIGINAL paths. The artifact rows then advertised paths
            # that no longer existed, so downstream consumers (CAN
            # classifier reading a ``particle_stack`` artifact)
            # 404'd. Fix: rewrite ``output_data`` paths to their
            # post-move destinations BEFORE the artifact write reads
            # them. ``_process_output_files`` returns the source→dest
            # map; we apply it to the path-shaped fields the artifact
            # writer cares about.
            path_remap = self._process_output_files(task_result, destination_dir)
            if path_remap:
                self._rewrite_output_paths(task_result, path_remap)

            # Artifact write must happen BEFORE _save_output_data so the
            # projected id rides into the ImageMetaData blob the latter
            # serialises. Failed (status=FAILED) tasks don't produce an
            # artifact — there's no ``mrcs_path`` to record — so guard
            # on the reported status.
            reported_code = task_result.status.code if task_result.status else None
            artifact_id = None
            if reported_code != STATUS_FAILED:
                artifact_id = self._maybe_write_artifact(task_result)
                if artifact_id is not None:
                    type_code = task_result.type.code if task_result.type else None
                    out = task_result.output_data or {}
                    if type_code == _TASK_TYPE_PARTICLE_EXTRACTION:
                        out["particle_stack_id"] = str(artifact_id)
                    elif type_code == _TASK_TYPE_TWO_D_CLASSIFICATION:
                        out["class_averages_id"] = str(artifact_id)
                    task_result.output_data = out

            if reported_code != STATUS_FAILED:
                type_code = task_result.type.code if task_result.type else None
                if type_code in (_TASK_TYPE_PARTICLE_PICKING, _TASK_TYPE_TOPAZ_PARTICLE_PICKING):
                    self._save_particle_picks(task_result)

            # Large values go to files only now: the picks and artifacts
            # above read them from the result as sent.
            self._offload_large_values(task_result, destination_dir)
            self._save_output_data(task_result)
            self._save_metadata(task_result)

            final_status = (
                STATUS_FAILED if reported_code == STATUS_FAILED else STATUS_COMPLETED
            )
            failed = final_status == STATUS_FAILED
            if job_id and task_id:
                # Lock the job, then its task (the order every job update
                # uses, so concurrent updates can't deadlock), reading their
                # latest committed rows: populate_existing replaces copies
                # this session read earlier from its snapshot, which could
                # otherwise overwrite a concurrent update.
                self.db.query(ImageJob).filter(ImageJob.oid == uuid.UUID(job_id)) \
                    .with_for_update().populate_existing().first()
                self.db.query(ImageJobTask).filter(ImageJobTask.oid == uuid.UUID(task_id)) \
                    .with_for_update().populate_existing().first()
            self._advance_task_state(task_result, status_id=final_status)

            if task_id:
                self.db.add(TaskResultReceipt(task_id=task_id, step=step, job_id=job_id,
                                              processed_at=datetime.utcnow()))
                if job_id:
                    # Same transaction: the result and its effect on the job
                    # (the task's step ticked off, the job settled when all
                    # are done) commit together or not at all.
                    from services.job_manager import job_manager as _jm
                    try:
                        _jm.record_task_finished(
                            job_id, task_id, failed=failed, step=type_name,
                            reason=_failure_reason(task_result) if failed else None, db=self.db,
                        )
                    except LookupError:
                        pass  # the job is gone (e.g. its session was deleted)

            self.db.commit()
            logger.info("TaskOutputProcessor: %s projected", type_name)

        except IntegrityError:
            # The same result applied concurrently by another delivery.
            self.db.rollback()
            if task_id and self._already_processed(task_id, step):
                return {"message": f"{type_name} result already processed"}
            raise
        except Exception as exc:
            self.db.rollback()
            logger.error("TaskOutputProcessor: %s failed: %s", type_name, exc, exc_info=True)
            if _is_transient(exc):
                raise RetryableError(f"{type_name} result: transient database error: {exc}",
                                     retry_after_seconds=TRANSIENT_RETRY_SECONDS) from exc
            raise
        finally:
            try:
                self.db.close()
            except Exception as close_err:
                logger.error("Error closing DB session: %s", close_err)

        outcome = "failed" if failed else "completed"
        if failed:
            _log_failure(task_result, type_name, _failure_reason(task_result))
        if job_id and not task_id:
            # Single-shot job without task ids: its result is the job's.
            try:
                from services.job_manager import job_manager as _jm
                if failed:
                    _jm.fail_job(job_id, error=_failure_reason(task_result))
                else:
                    _jm.complete_job(job_id, result={})
            except Exception:
                logger.warning("TaskOutputProcessor: could not settle job %s", job_id, exc_info=True)

        # Structured operational event — queryable later via DuckDB.
        try:
            from services.ops_event_logger import get_logger as _ops
            _ops().log_task_result(
                job_id=job_id,
                task_id=task_id,
                category=type_name.lower(),
                status=outcome,
                session_name=task_result.session_name,
                image_name=os.path.splitext(
                    os.path.basename(task_result.image_path or "")
                )[0] or None,
            )
        except Exception:
            pass

        # Push a lightweight wake-up to any UI watching this job.
        # Best-effort: never blocks the writer or affects DLQ routing.
        try:
            from core.socketio_server import schedule_import_progress
            if job_id:
                schedule_import_progress(job_id, {
                    "job_id": job_id,
                    "event": "task_complete",
                    "category": type_name.lower(),
                    "status": outcome,
                })
        except Exception:
            pass

        return {
            "message": f"{type_name} successfully processed",
            "artifact_id": str(artifact_id) if artifact_id else None,
        }


__all__ = [
    "STATUS_COMPLETED",
    "STATUS_FAILED",
    "STATUS_QUEUED",
    "STATUS_RUNNING",
    "TaskOutputProcessor",
]
