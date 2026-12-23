from datetime import datetime
import os
import shutil
import uuid
from abc import ABC, abstractmethod
from typing import Optional, Any, Dict, List, Tuple

from pydantic import BaseModel
from sqlalchemy.orm import Session

from config import DEFECTS_SUB_URL, FFT_SUB_URL, IMAGE_SUB_URL, THUMBNAILS_SUB_URL, ORIGINAL_IMAGES_SUB_URL, FRAMES_SUB_URL, \
    FFT_SUFFIX, FRAMES_SUFFIX, app_settings, ATLAS_SUB_URL, CTF_SUB_URL, FAO_SUB_URL, MAGELLON_HOME_DIR, GAINS_SUB_URL
from models.sqlalchemy_models import Project, Msession, ImageJob, ImageJobTask, Image, Atlas

import logging

from core.helper import (
    custom_replace,
    create_directory,
    dispatch_ctf_task,
    dispatch_micrograph_denoise_task,
    dispatch_motioncor_task,
    dispatch_topaz_pick_task,
)

from services.importers.import_database_service import ImportDatabaseService
from services.importers.import_file_service import (
    ImportFileService,
    TaskError,
    FileError as ImportFileServiceError,
)
from services.importers.post_import_steps import (
    ImportTaskPipeline,
    ImportTaskRecipe,
    build_standard_import_task_recipe,
)
from services.atlas import create_atlas_images as build_atlas_images
from services.mrc_image_service import MrcImageService
from services.file_service import copy_file, check_file_exists
from services import import_task_problems
from core.file_utils import find_matching_file
logger = logging.getLogger(__name__)


class ImportError(Exception):
    """Base exception for all import-related errors"""
    pass


class DatabaseError(ImportError):
    """Exception for database operation errors"""
    pass

class FileError(ImportError):
    """Exception for file operation errors"""
    pass

class TaskFailedException(Exception):
    pass

# Names of the recipe's plugin steps as they appear in problems and logs.
_STEP_LABELS = {"ctf": "CTF", "motioncor": "MotionCor", "topaz_pick": "Topaz", "topaz_denoise": "Denoise"}


def _sent_to_plugin(results: Dict[str, Any], steps) -> bool:
    """Whether any of these recipe steps dispatched work to a plugin."""
    for name in steps:
        result = results.get(name)
        if not isinstance(result, dict):
            continue
        message = str(result.get("message", ""))
        if result.get("status") == "skipped" or "error" in result or message.startswith("Skipping"):
            continue
        return True
    return False


class BaseImporter(ABC):
    """
       Abstract base class for all importers

       This class provides common functionality for all import processes, including:
       - Database operations (project, session, job management)
       - Directory structure creation
       - File processing (convert to PNG, compute FFT, dispatch CTF and motion correction)
       - Task management

       Concrete importers should override the abstract methods to implement their specific logic.
       """

    def __init__(self):
        self.params: Optional[BaseModel] = None
        self.db_project: Optional[Project] = None
        self.db_msession: Optional[Msession] = None
        self.db_job: Optional[ImageJob] = None

        self.db_service: Optional[ImportDatabaseService] = None

        self.file_service: Optional[ImportFileService] = None

        self.image_dict: Dict[str, uuid.UUID] = {}
        self.db_image_list: List[Image] = []
        self.db_job_task_list: List[ImageJobTask] = []
        self.task_dto_list: Optional[List] = []

        self.mrc_service = MrcImageService()

        # Optional pre-assigned ImageJob.oid set by callers that want to
        # return the job_id synchronously before ``process()`` runs
        # (e.g. the FastAPI endpoint scheduling import as a background
        # task). When None, ``process()`` generates its own UUID.
        self.pre_assigned_job_id: Optional[uuid.UUID] = None

    def setup(self, input_data: BaseModel, db_session: Session) -> None:
        """Initialize the importer with basic parameters"""
        self.params = input_data
        self.file_service = ImportFileService(target_directory= None, camera_directory= None  )
        self.db_service = ImportDatabaseService(db_session)

    @abstractmethod
    def process(self, db_session: Session) -> Dict[str, str]:
        """
        Main entry point for the import process

        Args:
            db_session: SQLAlchemy database session

        Returns:
            Dict with status and result information
        """
        pass

    def upsert_project(self, db_session: Session, project_name: str) -> Optional[Project]:
        """
        Create or update project record

        Args:
            db_session: SQLAlchemy database session
            project_name: Name of the project

        Returns:
            Project instance or None if project_name is None
        """
        if not project_name:
            return None

        project = db_session.query(Project).filter(  Project.name == project_name ).first()

        if not project:
            project = Project(
                oid=uuid.uuid4(),
                name=project_name,
                last_accessed_date=datetime.now()
            )
            db_session.add(project)
            db_session.flush()

        return project

    def upsert_project_from_data(
            self,
            db_session: Session,
            project_data: Optional[Dict[str, Any]],
    ) -> Optional[Project]:
        """Create or update a Project from serialized import manifest data."""
        if not project_data:
            return None

        project = db_session.query(Project).filter(
            Project.name == project_data["name"]
        ).first()

        if project:
            for key, value in project_data.items():
                if hasattr(project, key) and key != 'oid':
                    setattr(project, key, value)
        else:
            project = Project(
                oid=uuid.UUID(project_data["oid"]) if "oid" in project_data else uuid.uuid4(),
                name=project_data["name"],
                description=project_data.get("description"),
                start_on=datetime.fromisoformat(project_data["start_on"]) if project_data.get("start_on") else None,
                end_on=datetime.fromisoformat(project_data["end_on"]) if project_data.get("end_on") else None,
                owner_id=uuid.UUID(project_data["owner_id"]) if project_data.get("owner_id") else None,
                last_accessed_date=datetime.now()
            )
            db_session.add(project)

        db_session.flush()
        return project

    def upsert_session(self, db_session: Session, session_name: str, project_id: Optional[uuid.UUID] = None) -> Msession:
        """
        Create or update session record

        Args:
            db_session: SQLAlchemy database session
            session_name: Name of the session
            project_id: Optional project ID to associate with session

        Returns:
            Msession instance
        """
        if not session_name:
            raise ValueError("Session name must be provided")

        session = db_session.query(Msession).filter(
            Msession.name == session_name
        ).first()

        if not session:
            session = Msession(
                oid=uuid.uuid4(),
                name=session_name,
                project_id=project_id,
                last_accessed_date=datetime.now()
            )
            db_session.add(session)
            db_session.flush()

        return session

    def upsert_session_from_data(
            self,
            db_session: Session,
            session_data: Dict[str, Any],
            project_id: Optional[uuid.UUID],
    ) -> Msession:
        """Create or update an Msession from serialized import manifest data."""
        session = db_session.query(Msession).filter(
            Msession.name == session_data["name"]
        ).first()

        if session:
            for key, value in session_data.items():
                if hasattr(session, key) and key not in ('oid', 'project_id'):
                    setattr(session, key, value)
            if project_id is not None:
                session.project_id = project_id
        else:
            session = Msession(
                oid=uuid.UUID(session_data["oid"]) if "oid" in session_data else uuid.uuid4(),
                name=session_data["name"],
                project_id=project_id,
                description=session_data.get("description"),
                start_on=datetime.fromisoformat(session_data["start_on"]) if session_data.get("start_on") else None,
                end_on=datetime.fromisoformat(session_data["end_on"]) if session_data.get("end_on") else None,
                last_accessed_date=datetime.now()
            )
            db_session.add(session)

        db_session.flush()
        return session

    def create_job_record(self, db_session: Session, session_id: uuid.UUID, job_name: str,
                          description: str = None, output_directory: str = None) -> ImageJob:
        """Create job record for the import process.

        Compatibility wrapper for older importer code. New import paths should
        call `create_import_job_record()` directly.
        """
        return self.create_import_job_record(
            db_session,
            session_id,
            name=job_name,
            output_directory=output_directory,
            description=description,
        )

    def create_import_job_record(
            self,
            db_session: Session,
            session_id: uuid.UUID,
            *,
            name: str,
            description: str = None,
            output_directory: str = None,
            job_id: Optional[uuid.UUID] = None,
            status_id: int = 1,
            type_id: int = 1,
    ) -> ImageJob:
        """Create an ImageJob row for an import.

        `job_id` lets background endpoints pre-allocate and return a stable
        identifier before the importer runs.
        """
        if not session_id:
            raise ValueError("Session ID must be provided")

        job = ImageJob(
            oid=job_id or getattr(self, 'pre_assigned_job_id', None) or uuid.uuid4(),
            name=name,
            description=description or f"Import job: {name}",
            created_date=datetime.now(),
            msession_id=session_id,
            output_directory=output_directory,
            status_id=status_id,
            type_id=type_id,
        )
        db_session.add(job)
        db_session.flush()
        return job

    def create_image_job_task_record(
            self,
            *,
            job_id: uuid.UUID,
            image_id: uuid.UUID,
            image_path: str,
            image_name: Optional[str] = None,
            frame_path: Optional[str] = None,
            frame_name: Optional[str] = None,
            task_id: Optional[uuid.UUID] = None,
            status_id: int = 1,
            stage: int = 0,
    ) -> ImageJobTask:
        """Build an ImageJobTask row with the task id used by broker DTOs."""
        if not job_id:
            raise ValueError("Job ID must be provided")
        if not image_id:
            raise ValueError("Image ID must be provided")

        task_oid = task_id or uuid.uuid4()
        return ImageJobTask(
            oid=task_oid,
            job_id=job_id,
            frame_name=frame_name,
            frame_path=frame_path,
            image_name=image_name or os.path.splitext(os.path.basename(image_path))[0],
            image_path=image_path,
            status_id=status_id,
            stage=stage,
            image_id=image_id,
            subject_kind="image",
            subject_id=image_id,
        )

    def create_import_image_record(
            self,
            *,
            name: str,
            session_id: uuid.UUID,
            image_id: Optional[uuid.UUID] = None,
            frame_name: Optional[str] = None,
            path: Optional[str] = None,
            parent_id: Optional[uuid.UUID] = None,
            **metadata: Any,
    ) -> Image:
        """Build an Image row from normalized importer metadata."""
        properties = {
            "oid": image_id or uuid.uuid4(),
            "name": name,
            "session_id": session_id,
            "last_accessed_date": datetime.now(),
        }

        optional_fields = {
            "frame_name": frame_name,
            "path": path,
            "parent_id": parent_id,
        }
        properties.update({
            field: value
            for field, value in optional_fields.items()
            if value is not None
        })
        properties.update({
            field: value
            for field, value in metadata.items()
            if hasattr(Image, field) and field not in {"oid", "name", "session_id"}
        })

        return Image(**properties)


    def initialize_db_records(self, db_session: Session, project_name: str, session_name: str,
                              job_type: str = "Import") -> Tuple[Optional[Project], Msession, ImageJob]:
        """
        Initialize database records needed for import

        Creates or retrieves project and session records, and creates a new job record.

        Args:
            db_session: SQLAlchemy database session
            project_name: Name of the project
            session_name: Name of the session
            job_type: Type of job (prefix for job name)

        Returns:
            Tuple of (Project, Msession, ImageJob)
        """
        try:
            self.db_project = self.upsert_project(db_session, project_name)
            project_id = self.db_project.oid if self.db_project else None

            self.db_msession = self.upsert_session(db_session, session_name, project_id)

            job_name = f"{job_type} Import: {session_name}"
            description = f"{job_type} Import for session: {session_name}"

            target_dir = None
            if hasattr(self.params, 'target_directory') and self.params.target_directory:
                target_dir = self.params.target_directory
            elif hasattr(self.params, 'camera_directory') and self.params.camera_directory:
                target_dir = self.params.camera_directory

            self.db_job = self.create_job_record(
                db_session,
                self.db_msession.oid,
                job_name,
                description,
                target_dir
            )

            return self.db_project, self.db_msession, self.db_job

        except Exception as e:
            db_session.rollback()
            raise DatabaseError(f"Failed to initialize database records: {str(e)}")



    def create_directories(self, target_dir: str = None) -> None:
        """
        Create necessary directory structure for import

        Args:
            target_dir: Target directory path, if None uses target_directory from params
        """
        if not target_dir:
            if hasattr(self.params, 'target_directory') and self.params.target_directory:
                target_dir = self.params.target_directory
            else:
                # Default to session directory in MAGELLON_HOME_DIR
                session_name = self.get_session_name()
                if session_name:
                    target_dir = os.path.join(MAGELLON_HOME_DIR, session_name.lower())
                else:
                    raise ValueError("No target directory specified")

        create_directory(target_dir)
        create_directory(os.path.join(target_dir, ORIGINAL_IMAGES_SUB_URL))
        create_directory(os.path.join(target_dir, FRAMES_SUB_URL))
        create_directory(os.path.join(target_dir, FFT_SUB_URL))
        create_directory(os.path.join(target_dir, IMAGE_SUB_URL))
        create_directory(os.path.join(target_dir, THUMBNAILS_SUB_URL))
        create_directory(os.path.join(target_dir, ATLAS_SUB_URL))
        create_directory(os.path.join(target_dir, CTF_SUB_URL))
        create_directory(os.path.join(target_dir, GAINS_SUB_URL))
        create_directory(os.path.join(target_dir, DEFECTS_SUB_URL))
        create_directory(os.path.join(target_dir, FAO_SUB_URL))

    def copy_source_subdirectory(
            self,
            source_root: str,
            target_root: str,
            subdirectory: str,
            *,
            required: bool = False,
    ) -> bool:
        """Copy a source subdirectory into the import target tree."""
        source_path = os.path.join(source_root, subdirectory)
        target_path = os.path.join(target_root, subdirectory)

        if not os.path.exists(source_path):
            message = f"Source {subdirectory} folder does not exist: {source_path}"
            if required:
                raise FileNotFoundError(message)
            logger.info("%s, skipping copy.", message)
            return False

        shutil.copytree(source_path, target_path, dirs_exist_ok=True)
        return True

    def get_session_name(self) -> Optional[str]:
        """
        Get session name from params

        Returns:
            Session name or None if not found
        """
        if hasattr(self.params, 'magellon_session_name') and self.params.magellon_session_name:
            return self.params.magellon_session_name
        if hasattr(self.params, 'session_name') and self.params.session_name:
            return self.params.session_name
        return None

    def transfer_frame(self, task_dto: Any) -> None:
        """
        Transfer frame file to target directory

        Args:
            task_dto: Task data transfer object
        """
        try:
            # Handle different DTO structures
            if hasattr(task_dto, 'frame_name') and task_dto.frame_name and hasattr(task_dto, 'frame_path') and task_dto.frame_path:
                # Source frame path is directly specified
                frame_path = task_dto.frame_path
                if not os.path.exists(frame_path):
                    logger.warning(f"Frame path does not exist: {frame_path}")
                    return
            elif hasattr(task_dto, 'frame_name') and task_dto.frame_name and hasattr(self.params, 'camera_directory'):
                # Need to find frame in camera directory
                frame_path = check_file_exists(self.params.camera_directory, task_dto.frame_name)
                if not frame_path:
                    logger.warning(f"Frame file not found: {task_dto.frame_name}")
                    return
            else:
                # No frame to transfer
                return

            # Get target path
            target_directory = self.get_target_directory()
            _, file_extension = os.path.splitext(frame_path)

            if hasattr(task_dto, 'file_name'):
                target_path = os.path.join(
                    target_directory,
                    FRAMES_SUB_URL,
                    f"{task_dto.file_name}{FRAMES_SUFFIX}{file_extension}"
                )
            else:
                # Use frame name as base name if file_name not available
                target_path = os.path.join(
                    target_directory,
                    FRAMES_SUB_URL,
                    f"{os.path.splitext(os.path.basename(frame_path))[0]}{file_extension}"
                )

            # Copy the file
            copy_file(frame_path, target_path)

        except Exception as e:
            logger.error(f"Error transferring frame: {str(e)}")
            raise FileError(f"Failed to transfer frame: {str(e)}")

    def copy_image(self, task_dto: Any) -> None:
        """
        Copy original image to target directory

        Args:
            task_dto: Task data transfer object
        """
        try:
            # Check if image path exists
            if not hasattr(task_dto, 'image_path') or not task_dto.image_path:
                logger.warning("No image path specified for copying")
                return

            if not os.path.exists(task_dto.image_path):
                logger.warning(f"Image path does not exist: {task_dto.image_path}")
                return

            # Get target path
            target_directory = self.get_target_directory()

            # Determine file name and extension
            if hasattr(task_dto, 'image_name') and task_dto.image_name:
                base_name = task_dto.image_name
            else:
                base_name = os.path.splitext(os.path.basename(task_dto.image_path))[0]

            # Get file extension from source
            _, file_extension = os.path.splitext(task_dto.image_path)

            target_path = os.path.join(
                target_directory,
                ORIGINAL_IMAGES_SUB_URL,
                f"{base_name}{file_extension}"
            )

            # Copy the file
            copy_file(task_dto.image_path, target_path)

            # Update task DTO with new path
            task_dto.image_path = target_path

        except Exception as e:
            logger.error(f"Error copying image: {str(e)}")
            raise FileError(f"Failed to copy image: {str(e)}")

    def convert_image_to_png(self, abs_file_path: str, out_dir: str = None) -> dict:
        """
        Convert image to PNG format

        Args:
            abs_file_path: Absolute path to source image
            out_dir: Output directory, if None uses target_directory

        Returns:
            Dict with status message
        """
        try:
            if not out_dir:
                out_dir = self.get_target_directory()

            # Determine file type by extension
            _, ext = os.path.splitext(abs_file_path)
            ext = ext.lower()

            if ext in ['.mrc', '.mrcs']:
                # MRC file
                self.mrc_service.convert_mrc_to_png(abs_file_path=abs_file_path, out_dir=out_dir)
                return {"message": "MRC file successfully converted to PNG"}
            elif ext in ['.tif', '.tiff']:
                # TIFF file
                self.mrc_service.convert_tiff_to_png(abs_file_path=abs_file_path, out_dir=out_dir)
                return {"message": "TIFF file successfully converted to PNG"}
            else:
                raise ValueError(f"Unsupported file format: {ext}")

        except Exception as e:
            logger.error(f"Error converting image to PNG: {str(e)}")
            return {"error": str(e)}

    def compute_fft(self, abs_file_path: str, out_dir: str = None) -> dict:
        """
        Compute FFT for an image

        Args:
            abs_file_path: Absolute path to source image
            out_dir: Output directory, if None uses target_directory

        Returns:
            Dict with status message
        """
        try:
            if not out_dir:
                out_dir = self.get_target_directory()

            # Create FFT output path
            fft_path = os.path.join(
                out_dir,
                FFT_SUB_URL,
                f"{os.path.splitext(os.path.basename(abs_file_path))[0]}{FFT_SUFFIX}"
            )

            # Determine file type by extension
            _, ext = os.path.splitext(abs_file_path)
            ext = ext.lower()

            if ext in ['.mrc', '.mrcs']:
                # MRC file
                self.mrc_service.compute_mrc_fft(mrc_abs_path=abs_file_path, abs_out_file_name=fft_path)
                return {"message": "MRC file FFT computed successfully"}
            elif ext in ['.tif', '.tiff']:
                # TIFF file
                self.mrc_service.compute_tiff_fft(tiff_abs_path=abs_file_path, abs_out_file_name=fft_path)
                return {"message": "TIFF file FFT computed successfully"}
            else:
                raise ValueError(f"Unsupported file format for FFT: {ext}")

        except Exception as e:
            logger.error(f"Error computing FFT: {str(e)}")
            return {"error": str(e)}

    def compute_ctf(self, abs_file_path: str, task_dto: Any) -> dict:
        """
        Dispatch CTF computation task

        Args:
            abs_file_path: Absolute path to source image
            task_dto: Task data transfer object

        Returns:
            Dict with status message
        """
        try:
            # Check pixel size threshold
            pixel_size = getattr(task_dto, 'pixel_size', None)
            if not pixel_size:
                logger.warning("No pixel size available for CTF computation")
                return {"message": "Skipping CTF computation (no pixel size)"}

            if pixel_size * 10**10 > 5:
                logger.info(f"Pixel size {pixel_size} too large for CTF computation")
                return {"message": "Skipping CTF computation (pixel size too large)"}

            # Dispatch CTF task
            task_id = getattr(task_dto, 'task_id', uuid.uuid4())
            if not dispatch_ctf_task(task_id, abs_file_path, task_dto):
                return {"error": "Could not send the image to the CTF plugin"}
            return {"message": f"CTF computation dispatched for {abs_file_path}"}

        except Exception as e:
            logger.error(f"Error dispatching CTF computation: {str(e)}")
            return {"error": str(e)}

    def compute_topaz_pick(self, abs_file_path: str, task_dto: Any) -> dict:
        """Dispatch topaz particle-picking task for a high-mag exposure.

        Skip envelope mirrors :meth:`compute_ctf` — both run only on
        exposures with pixel size <= 5 A/px. Defaults match the topaz
        tutorial (resnet16, radius=14, threshold=-3, scale=8); session
        operators can override via the REST endpoint instead of the
        import path.
        """
        try:
            pixel_size = getattr(task_dto, 'pixel_size', None)
            if not pixel_size:
                return {"message": "Skipping topaz pick (no pixel size)"}
            if pixel_size * 10 ** 10 > 5:
                return {"message": "Skipping topaz pick (pixel size too large)"}

            task_id = getattr(task_dto, 'task_id', uuid.uuid4())
            session_name = self._extract_session_name(task_dto)
            dispatch_topaz_pick_task(
                image_path=abs_file_path,
                task_id=task_id,
                image_id=getattr(task_dto, 'image_id', None),
                session_name=session_name,
            )
            return {"message": f"Topaz pick dispatched for {abs_file_path}"}
        except Exception as e:
            logger.error(f"Error dispatching topaz pick: {str(e)}")
            return {"error": str(e)}

    def compute_topaz_denoise(self, abs_file_path: str, task_dto: Any) -> dict:
        """Dispatch topaz-denoise task for a high-mag exposure."""
        try:
            pixel_size = getattr(task_dto, 'pixel_size', None)
            if not pixel_size:
                return {"message": "Skipping denoise (no pixel size)"}
            if pixel_size * 10 ** 10 > 5:
                return {"message": "Skipping denoise (pixel size too large)"}

            task_id = getattr(task_dto, 'task_id', uuid.uuid4())
            session_name = self._extract_session_name(task_dto)
            dispatch_micrograph_denoise_task(
                image_path=abs_file_path,
                task_id=task_id,
                image_id=getattr(task_dto, 'image_id', None),
                session_name=session_name,
            )
            return {"message": f"Topaz denoise dispatched for {abs_file_path}"}
        except Exception as e:
            logger.error(f"Error dispatching topaz denoise: {str(e)}")
            return {"error": str(e)}

    @staticmethod
    def _extract_session_name(task_dto: Any) -> Optional[str]:
        """Best-effort session_name extraction; falls back to image-name prefix."""
        if hasattr(task_dto, 'job_dto') and task_dto.job_dto:
            jn = (getattr(task_dto.job_dto, 'magellon_session_name', None)
                  or getattr(task_dto.job_dto, 'session_name', None))
            if jn:
                return jn
        image_name = getattr(task_dto, 'image_name', None) or ''
        return image_name.split('_')[0] if image_name else None

    def compute_motioncor(self, abs_file_path: str, task_dto: Any, gain_path: str = None) -> dict:
        """
        Dispatch motion correction task

        Args:
            abs_file_path: Absolute path to source image
            task_dto: Task data transfer object
            gain_path: Optional path to gain reference file

        Returns:
            Dict with status message
        """
        try:
            # Check if frame exists
            frame_name = getattr(task_dto, 'frame_name', None)
            frame_path = getattr(task_dto, 'frame_path', None)
            logger.info(
                "[MOTIONCOR-4] compute_motioncor entry: abs_file_path=%r frame_name=%r frame_path=%r",
                abs_file_path, frame_name, frame_path,
            )
            if not frame_name:
                logger.info("[MOTIONCOR-4a] No frame_name — skipping motion correction")
                return {"message": "Skipping motion correction (no frame)"}

            # Setup motioncor settings
            settings = {
                'FmDose': 1.0,
                'PatchesX': 5,
                'PatchesY': 5,
                'Group': 4
            }

            # Find gain reference if not provided
            if not gain_path:
                gain_path = self._find_gain_reference()
            # MRC once per session, not converted again by every movie's task.
            if gain_path and getattr(self, "db_msession", None) is not None:
                from services.gain_reference import gain_as_mrc
                gain_path = gain_as_mrc(gain_path, self.db_msession.name)
            defects_path = None
            if not defects_path:
                defects_path = self._find_defects_reference()

            logger.info(
                "[MOTIONCOR-5] gain_path=%r defects_path=%r",
                gain_path, defects_path,
            )

            # Ensure file extension for full_image_path
            if not abs_file_path.endswith('.tif'):
                full_image_path = f"{abs_file_path}.tif"
            else:
                full_image_path = abs_file_path

            logger.info("[MOTIONCOR-6] full_image_path=%r (before dispatch)", full_image_path)

            # Dispatch motion correction task
            task_id = getattr(task_dto, 'task_id', uuid.uuid4())
            ok = dispatch_motioncor_task(
                task_id=task_id,
                gain_path=gain_path,
                defects_path=defects_path,
                full_image_path=full_image_path,
                task_dto=task_dto,
                motioncor_settings=settings
            )
            logger.info("[MOTIONCOR-7] dispatch_motioncor_task returned: %r", ok)
            if not ok:
                frame_path, frame_name = getattr(task_dto, 'frame_path', None), getattr(task_dto, 'frame_name', None)
                if frame_name and not (frame_path and find_matching_file(os.path.dirname(frame_path), frame_name)):
                    return {"error": f"Movie not found: {frame_name}"
                                     + (f" (looked in {os.path.dirname(frame_path)})" if frame_path else "")}
                return {"error": "Could not send the movie to the MotionCor plugin"}

            return {"message": f"Motion correction dispatched for {abs_file_path}"}

        except Exception as e:
            logger.error(f"[MOTIONCOR-ERR] Error dispatching motion correction: {str(e)}", exc_info=True)
            return {"error": str(e)}

    def _find_gain_reference(self) -> Optional[str]:
        """
        Find appropriate gain reference file

        Returns:
            Path to gain reference file or None if not found
        """
        target_dir = self.get_target_directory()
        gains_dir = os.path.join(target_dir, GAINS_SUB_URL)

        if os.path.exists(gains_dir):
            files = [f for f in os.listdir(gains_dir) if os.path.isfile(os.path.join(gains_dir, f))]
            if files:
                return os.path.normpath(os.path.join(gains_dir, files[0]))

        return None
    
    def _find_defects_reference(self) -> Optional[str]:
        """
        Find appropriate defects reference file

        Returns:
            Path to defects reference file or None if not found
        """
        target_dir = self.get_target_directory()
        defects_dir = os.path.join(target_dir, DEFECTS_SUB_URL)

        if os.path.exists(defects_dir):
            files = [f for f in os.listdir(defects_dir) if os.path.isfile(os.path.join(defects_dir, f))]
            if files:
                return os.path.normpath(os.path.join(defects_dir, files[0]))

        return None

    def get_target_directory(self) -> str:
        """
        Get target directory for file operations

        Returns:
            Target directory path

        Raises:
            ValueError: If no target directory is available
        """
        if hasattr(self.params, 'target_directory') and self.params.target_directory:
            return self.params.target_directory

        if self.file_service and self.file_service.target_directory:
            return self.file_service.target_directory

        # Try to use session directory in MAGELLON_HOME_DIR
        session_name = self.get_session_name()
        if session_name:
            return os.path.join(MAGELLON_HOME_DIR, session_name.lower())

        raise ValueError("No target directory specified")

    def process_task(self, task_dto: Any) -> Dict[str, str]:
        """
        Process a single import task

        This method handles the standard file processing operations:
        1. Transfer frame file
        2. Copy original image (optional)
        3. Convert to PNG
        4. Compute FFT
        5. Dispatch CTF computation
        6. Dispatch motion correction

        Args:
            task_dto: Task data transfer object

        Returns:
            Dict with status and message
        """
        try:
            self.run_standard_task(task_dto)
            return {'status': 'success', 'message': 'Task completed successfully.'}

        except Exception as e:
            logger.error(f"Task processing failed: {str(e)}", exc_info=True)
            raise TaskFailedException(f"Failed to process task: {str(e)}")

    def run_standard_task(
            self,
            task_dto: Any,
            *,
            image_path: str = None,
            transfer_frame: bool = None,
            copy_images: bool = None,
            ctf: bool = True,
            motioncor: bool = True,
            topaz_pick: bool = None,
            topaz_denoise: bool = None,
    ) -> Dict[str, Any]:
        """Run the shared post-import task template.

        Concrete importers choose optional strategies, but the common order
        lives here: transfer/copy, ensure image exists, PNG, FFT, dispatch.
        """
        if copy_images is None:
            copy_images = bool(getattr(self.params, 'copy_images', False))
        if transfer_frame is None:  # movies are copied only when the import asked for it
            transfer_frame = bool(getattr(self.params, 'copy_frames', False))
        if topaz_pick is None:
            topaz_pick = bool(getattr(app_settings, 'AUTO_DISPATCH_TOPAZ_PICK', False))
        if topaz_denoise is None:
            topaz_denoise = bool(getattr(app_settings, 'AUTO_DISPATCH_TOPAZ_DENOISE', False))

        recipe = build_standard_import_task_recipe(
            transfer_frame=transfer_frame,
            copy_image=copy_images,
            ctf=ctf,
            motioncor=motioncor,
            topaz_pick=topaz_pick,
            topaz_denoise=topaz_denoise,
        )
        return self.run_task_recipe(task_dto, recipe, image_path=image_path)

    def run_task_recipe(
            self,
            task_dto: Any,
            recipe: ImportTaskRecipe,
            *,
            image_path: str = None,
    ) -> Dict[str, Any]:
        """Run a named activity recipe for a single imported image."""
        pipeline = ImportTaskPipeline(recipe)
        results = pipeline.run(self, task_dto, image_path=image_path).results
        plugin_steps = ("ctf", "motioncor", "topaz_pick", "topaz_denoise")
        # Steps that couldn't reach their plugin fail now: nothing would ever
        # report them. With nothing sent at all (an atlas / grid / foil-hole
        # overview, or every step failed to start) the image is done once
        # its pictures are; otherwise its job never settles.
        problems = [(_STEP_LABELS[name], str(results[name]["error"])) for name in plugin_steps
                    if isinstance(results.get(name), dict) and "error" in results[name]]
        import_task_problems.report(
            task_dto, problems, sent=_sent_to_plugin(results, plugin_steps),
            logged=self.__dict__.setdefault("_logged_problems", set()),
            session=self.get_session_name() or "?")
        return results

    def run_tasks(self, task_list: List[Any] = None) -> None:
        """
        Run all processing tasks

        Args:
            task_list: List of task DTOs, if None uses self.task_dto_list
        """
        try:
            tasks = task_list or self.task_dto_list
            if not tasks:
                logger.warning("No tasks to process")
                return

            for task in tasks:
                self.process_task(task)

        except Exception as e:
            logger.error(f"Error running tasks: {str(e)}", exc_info=True)
            raise

    def create_atlas_images(self, db_session: Session, session_id: uuid.UUID = None) -> Dict[str, Any]:
        """
        Create atlas images for a session

        Args:
            db_session: SQLAlchemy database session
            session_id: Session ID, if None uses self.db_msession.oid

        Returns:
            Dict with atlas image information
        """
        try:
            if not session_id and hasattr(self, 'db_msession') and self.db_msession:
                session_id = self.db_msession.oid

            if not session_id:
                logger.warning("No session ID for atlas creation")
                return {"message": "Skipping atlas creation (no session)"}

            # Query to get all atlas-related images for the session
            query = db_session.query(Image).filter(
                Image.session_id == session_id,
                Image.atlas_delta_row.isnot(None),
                Image.atlas_delta_column.isnot(None),
                Image.parent_id.is_(None),
                Image.GCRecord.is_(None)
            ).order_by(Image.name).all()

            if not query:
                logger.warning("No atlas images found for this session")
                return {"message": "No atlas images found"}

            # Group images by grid label
            label_objects = {}
            for image in query:
                # Get grid label (can be customized in subclasses)
                grid_label = self._extract_grid_label(image.name)

                obj = {
                    "id": str(image.oid),
                    "dimx": float(image.atlas_dimxy) if image.atlas_dimxy else 0,
                    "dimy": float(image.atlas_dimxy) if image.atlas_dimxy else 0,
                    "filename": image.name,
                    "delta_row": float(image.atlas_delta_row) if image.atlas_delta_row else 0,
                    "delta_column": float(image.atlas_delta_column) if image.atlas_delta_column else 0
                }

                if grid_label in label_objects:
                    label_objects[grid_label].append(obj)
                else:
                    label_objects[grid_label] = [obj]

            # Get session name
            session = db_session.query(Msession).filter(Msession.oid == session_id).first()
            session_name = session.name if session else "unknown"

            # Create atlas images
            images = build_atlas_images(session_name, label_objects)

            # Create atlas records
            atlas_records = []
            for image in images:
                file_name = os.path.basename(image['imageFilePath'])
                file_name_without_extension = os.path.splitext(file_name)[0]
                atlas = Atlas(
                    oid=uuid.uuid4(),
                    name=file_name_without_extension,
                    meta=image['imageMap'],
                    session_id=session_id
                )
                atlas_records.append(atlas)

            db_session.bulk_save_objects(atlas_records)
            db_session.commit()

            return {"images": images, "count": len(atlas_records)}

        except Exception as e:
            logger.error(f"Error creating atlas images: {str(e)}", exc_info=True)
            db_session.rollback()
            raise

    def _extract_grid_label(self, filename: str) -> str:
        """
        Extract grid label from a filename

        Args:
            filename: Image filename

        Returns:
            Grid label string
        """
        # Default implementation - can be overridden in subclasses
        import re
        match = re.search(r'_([a-zA-Z0-9]+)_', filename)
        return match.group(1) if match else "default"


    def _init_database_records(self) -> None:
            """Initialize all necessary database records"""
            try:
                self.db_project, self.db_msession, self.db_job = self.db_service.initialize_import_records(self.params)
            except Exception as e:
                raise DatabaseError(f"Database initialization failed: {str(e)}")


    def _process_files(self) -> None:
        """Process all files using the file service"""
        try:
            self.file_service.create_required_directories()
            for task in self.params.task_list:
                self.file_service.process_task(
                    task,
                    copy_images=getattr(task.job_dto, 'copy_images', False)
                )
        except (FileError, ImportFileServiceError, TaskError) as e:
            raise ImportError(str(e))
