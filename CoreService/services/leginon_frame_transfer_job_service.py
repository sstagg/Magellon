import re
import time
from collections import deque
from datetime import datetime
import os
import json
import uuid
from typing import Dict, Optional
import concurrent.futures
import logging

import pymysql
from config import FFT_SUB_URL, IMAGE_SUB_URL, MAGELLON_GPFS_DIR, MAGELLON_HOME_DIR, THUMBNAILS_SUB_URL, ORIGINAL_IMAGES_SUB_URL, FRAMES_SUB_URL, \
    FFT_SUFFIX, FRAMES_SUFFIX, app_settings, ATLAS_SUB_URL, CTF_SUB_URL, FAO_SUB_URL, GAINS_SUB_URL, DEFECTS_SUB_URL

from core.helper import dispatch_ctf_task, dispatch_motioncor_task
from core.file_utils import find_matching_file
from services import import_task_problems
from models.pydantic_models import LeginonFrameTransferJobDto, LeginonFrameTransferTaskDto, ImportTaskDto
from models.sqlalchemy_models import Image, Project, Msession, ImageJob, ImageJobTask, Atlas
from services.atlas import create_atlas_images
from services.file_service import copy_file, create_directory, check_file_exists
from core.helper import custom_replace
from services.mrc_image_service import MrcImageService
from sqlalchemy.orm import Session

MAX_RETRIES = 3
logger = logging.getLogger(__name__)


class TaskFailedException(Exception):
    pass


def _find_sidecar_file(frames_dir: str, directory_names: tuple[str, ...], filename_tokens: tuple[str, ...]):
    for directory_name in directory_names:
        sidecar_dir = os.path.join(frames_dir, directory_name)
        if os.path.isdir(sidecar_dir):
            candidates = sorted(
                os.path.join(sidecar_dir, name)
                for name in os.listdir(sidecar_dir)
                if os.path.isfile(os.path.join(sidecar_dir, name))
            )
            if candidates:
                return candidates[0]

    if os.path.isdir(frames_dir):
        candidates = sorted(
            os.path.join(frames_dir, name)
            for name in os.listdir(frames_dir)
            if os.path.isfile(os.path.join(frames_dir, name))
            and any(token in name.lower() for token in filename_tokens)
        )
        if candidates:
            return candidates[0]
    return None


def find_session_layout(data_dir: str, image_names, frame_names):
    """A Leginon session's data folder holds ``original/`` (images),
    ``frames/`` (movies) and ``gains/`` (gain reference). Returns
    ``(images_dir, frames_dir)``; ``frames_dir`` is None when none of the
    session's movies are there (images still import, without MotionCor)."""
    image_names = [n for n in image_names if n][:20]
    frame_names = [n for n in frame_names if n][:20]
    images_dir = os.path.join(data_dir, ORIGINAL_IMAGES_SUB_URL.strip("/"))
    if not any(os.path.isfile(os.path.join(images_dir, n)) for n in image_names):
        raise FileNotFoundError(
            f"Couldn't find this session's images (e.g. {image_names[0] if image_names else '?'}) "
            f"in {images_dir}. Check the data folder.")
    frames_dir = os.path.join(data_dir, FRAMES_SUB_URL.strip("/"))
    if not any(check_file_exists(frames_dir, n) for n in frame_names):
        frames_dir = None
    return images_dir, frames_dir


# How far below the chosen images and frames folders files are looked for:
# the folder itself, its subfolders and theirs (e.g. framesdata/<session>/rawdata).
FILE_SEARCH_DEPTH = 2
_MOVIE_EXTENSIONS = (".eer", ".tiff", ".tif", ".mrc")


def index_files(root: str, depth: int = FILE_SEARCH_DEPTH) -> dict:
    """The folder holding each file under ``root`` (up to ``depth`` levels of
    subfolders), by file name; a file higher up wins over a same-named one below."""
    folders = {}
    level = [root]
    for _ in range(depth + 1):
        below = []
        for folder in level:
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        if entry.is_file():
                            folders.setdefault(entry.name, folder)
                        elif entry.is_dir():
                            below.append(entry.path)
            except OSError:
                continue
        level = below
    return folders


def index_movies(root: str) -> dict:
    """The folder holding each movie under ``root``, by Leginon frame name:
    the file name without its movie extension (``x.mrc.tif`` is frame ``x.mrc``)."""
    movies = {}
    for name, folder in index_files(root).items():
        stem, ext = os.path.splitext(name)
        if ext.lower() in _MOVIE_EXTENSIONS and "gain" not in name.lower():
            movies.setdefault(stem, folder)
            movies.setdefault(stem.split(".")[0], folder)
    return movies


def find_movie(movies: dict, frame_name, image_name) -> tuple:
    """An image's movie in ``movies`` (see index_movies): its name and folder.
    Movies are normally named after Leginon's frame name; some sessions' files
    were renamed after their image instead. The folder is None if not found."""
    if not frame_name:
        return None, None
    folder = movies.get(frame_name) or movies.get(frame_name.split(".")[0])
    if folder:
        return frame_name, folder
    folder = movies.get(image_name)
    return (image_name, folder) if folder else (frame_name, None)


def recorded_parents(leginon_images) -> dict:
    """Each image's parent as Leginon recorded it (the image its target was
    picked on), by file name. Images with no parent in the list are left out."""
    names = {image["image_id"]: image["filename"] for image in leginon_images}
    return {image["filename"]: names[image["parent_image_id"]] for image in leginon_images
            if names.get(image.get("parent_image_id"))}


def update_levels(image_list: list[Image], parent_id=None, level=0):
    queue = deque([(image, level) for image in image_list if image.parent_id == parent_id])

    while queue:
        image, level = queue.popleft()
        image.level = level

        children = [child for child in image_list if child.parent_id == image.Oid]
        queue.extend([(child, level + 1) for child in children])


def create_directories(target_dir: str):
    create_directory(target_dir)
    create_directory(os.path.join(target_dir, ORIGINAL_IMAGES_SUB_URL))
    create_directory(os.path.join(target_dir, FRAMES_SUB_URL))
    create_directory(os.path.join(target_dir, FFT_SUB_URL))
    create_directory(os.path.join(target_dir, IMAGE_SUB_URL))
    create_directory(os.path.join(target_dir, THUMBNAILS_SUB_URL))
    create_directory(os.path.join(target_dir, ATLAS_SUB_URL))
    create_directory(os.path.join(target_dir, CTF_SUB_URL))
    create_directory(os.path.join(target_dir, FAO_SUB_URL))



def infer_image_levels(name):
    presets = {'sq', 'gr', 'ex', 'hl', 'fc'}
    return sum(1 for preset in presets if preset in name)


def infer_image_levels_reg(name):
    return len(re.findall(r'sq|gr|ex|hl|fc', name))


def get_image_levels(name, pattern):
    return len(re.findall(pattern, name))


def remove_v_b_substrings(input_string):
    # Define the regular expression pattern to match "_v01", "_v02", "-b", "-DW"
    pattern = r"(_[vV]\d{2})|(-[bB])|(-[dD][wW])"
    # Use re.sub() to remove the matched substrings
    return re.sub(pattern, '', input_string)


def frame_dose(total_dose, frame_count):
    """MotionCor's -FmDose: the exposure's total dose (e/A^2) over its number
    of frames, or None when either is missing or not positive."""
    try:
        total_dose, frame_count = float(total_dose), int(frame_count)
    except (TypeError, ValueError):
        return None
    if total_dose <= 0 or frame_count <= 0:
        return None
    return round(total_dose / frame_count, 4)


class LeginonFrameTransferJobService:

    def __init__(self):
        self.params: LeginonFrameTransferJobDto = None
        self.mrc_service = MrcImageService()
        self.leginon_db_connection: pymysql.Connection = None
        self.leginon_cursor: pymysql.cursors.Cursor = None
        self.gains_path: str = None
        self.defects_path: str = None
        self.images_dir: str = None  # set when importing from a data folder
        # With separate images/frames folders: where each file actually is.
        self.image_folders: dict = {}
        self.frame_folders: dict = {}
        # Per-step progress counters (set up in run_tasks).
        self._step_counts = {"png": 0, "fft": 0, "ctf": 0, "motioncor": 0}
        self._step_totals: dict = {}
        self._step_start_time = datetime.now()
        self._step_sent_at = 0.0
        # Kinds of problem already shown in the Logs panel for this import.
        self._logged_problems: set = set()
        # A missing dose or frame count is logged once per import.
        self._warned_dose = False

    def setup(self, input_json: str):
        input_data = json.loads(input_json)
        self.params = LeginonFrameTransferJobDto(**input_data)

    def setup_data(self, input_data: LeginonFrameTransferJobDto):
        self.params = input_data

    def process(self, db_session: Session) -> Dict[str, str]:
        try:
            start_time = time.time()  # Start measuring the time
            result = self.create_job(db_session)
            end_time = time.time()  # Stop measuring the time

            execution_time = end_time - start_time
            return result

        except Exception as e:
            return {'status': 'failure', 'message': f'Job failed with error: {str(e)} Job ID: {self.params.job_id}'}

    def create_job(self, db_session: Session):
        logger.info("Creating job with parameters: %s", self.params)
        try:
            magellon_project = self._ensure_project(db_session)
            magellon_session_name = self.params.magellon_session_name or self.params.session_name
            magellon_session = self._ensure_session(db_session, magellon_session_name, magellon_project)

            self.open_leginon_connection()
            session_result, presets_pattern = self._fetch_leginon_session_data()
            if session_result is None:
                raise FileNotFoundError(f"There is no session '{self.params.session_name}' in the Leginon database.")
            leginon_image_list = self._fetch_leginon_images(self.params.session_name)

            if not leginon_image_list:
                return {'status': 'success', 'message': 'No images found in Leginon.'}

            self.images_dir = None
            if self.params.images_directory:
                self.images_dir = self.params.images_directory
                # Files may sit in subfolders (rawdata/, frames/, ...): find each one.
                self.image_folders = index_files(self.images_dir)
                self.frame_folders = (index_movies(self.params.frames_directory)
                                      if self.params.frames_directory else {})
                self.params.camera_directory = self.params.frames_directory
                logger.info("Leginon folders: images in %s (%d files), frames in %s (%d movies)",
                            self.images_dir, len(self.image_folders),
                            self.params.frames_directory, len(self.frame_folders))
            elif self.params.data_directory:
                # Find images and frames inside the chosen data folder by name.
                self.images_dir, frames_dir = find_session_layout(
                    self.params.data_directory,
                    [image["image_name"] for image in leginon_image_list],
                    [image.get("frame_names") for image in leginon_image_list])
                self.params.camera_directory = frames_dir
                logger.info("Leginon layout: images in %s, frames in %s", self.images_dir, frames_dir)
            if self.params.camera_directory or not (self.params.data_directory or self.images_dir):
                self._setup_gains_defects(magellon_session_name)

            job = self._create_image_job(db_session, session_result, magellon_session)
            db_image_list, db_job_item_list, image_dict = self._build_image_records(
                leginon_image_list, session_result, presets_pattern, job, magellon_session
            )
            self._link_parent_images(db_image_list, image_dict, recorded_parents(leginon_image_list))
            self._check_image_files(db_image_list)

            db_session.bulk_save_objects(db_image_list)
            db_session.bulk_save_objects(db_job_item_list)
            db_session.commit()

            if getattr(self.params, 'if_do_subtasks', True):
                self.run_tasks(db_session, magellon_session)

            return {'status': 'success', 'message': 'Job completed successfully.', 'job_id': job.oid}

        except FileNotFoundError as e:
            logger.error("File not found: %s", e, exc_info=True)
            return {"error": str(e), "exception": str(e)}
        except OSError as e:
            logger.error("OS error: %s", e, exc_info=True)
            return {"error": str(e), "exception": str(e)}
        except Exception as e:
            logger.error("Unexpected error: %s", e, exc_info=True)
            return {"error": str(e), "exception": str(e)}

    def _ensure_project(self, db_session: Session):
        if self.params.magellon_project_name is None:
            return None
        project = db_session.query(Project).filter(
            Project.name == self.params.magellon_project_name).first()
        if not project:
            project = Project(name=self.params.magellon_project_name)
            db_session.add(project)
            db_session.commit()
            db_session.refresh(project)
        return project

    def _ensure_session(self, db_session: Session, session_name: str, project):
        if self.params.magellon_session_name is None:
            return None
        session = db_session.query(Msession).filter(Msession.name == session_name).first()
        if not session:
            session = Msession(name=session_name, project_id=project.oid)
            db_session.add(session)
            db_session.commit()
            db_session.refresh(session)
        return session

    def _setup_gains_defects(self, session_name: str):
        camera_directory = (self.params.camera_directory or '').replace('\\', '/')
        if self.params.images_directory:
            frames_dir = self.params.frames_directory  # a defects file may sit with the movies
        elif self.params.data_directory:
            frames_dir = self.params.data_directory  # gains/ sits beside frames/
        elif camera_directory:
            camera_directory = os.path.normpath(camera_directory)
            camera_leaf = os.path.basename(camera_directory).lower()
            camera_parent = os.path.dirname(camera_directory)
            parent_leaf = os.path.basename(camera_parent).lower()
            if camera_leaf == 'rawdata' or (camera_leaf == 'frames' and parent_leaf == 'home'):
                frames_dir = camera_parent
            else:
                frames_dir = camera_directory
        else:
            gpfs_root = os.environ.get('MAGELLON_GPFS_PATH', MAGELLON_GPFS_DIR)
            frames_dir = os.path.join(gpfs_root, session_name, 'home')

        gains_dir_names = (GAINS_SUB_URL.rstrip('/\\'), 'gain')
        defects_dir_names = (DEFECTS_SUB_URL.rstrip('/\\'), 'defect')

        def save_uploaded_file(upload, canonical_directory):
            sidecar_dir = os.path.join(
                MAGELLON_HOME_DIR,
                session_name,
                canonical_directory.rstrip('/\\'),
            )
            os.makedirs(sidecar_dir, exist_ok=True)
            filename = os.path.basename(upload.filename.replace('\\', '/'))
            destination = os.path.join(sidecar_dir, filename)
            with open(destination, 'wb') as output_file:
                output_file.write(upload.file.read())
            return destination

        # Browser uploads belong in the writable Magellon home mount, not the source tree.
        if getattr(self.params, 'gains_file', None) is not None:
            self.gains_path = save_uploaded_file(
                self.params.gains_file, GAINS_SUB_URL
            )

        if getattr(self.params, 'defects_file', None) is not None:
            self.defects_path = save_uploaded_file(
                self.params.defects_file, DEFECTS_SUB_URL
            )

        if self.gains_path is None and getattr(self.params, 'gain_path', None):
            self.gains_path = self.params.gain_path

        # Fall back to existing files on GPFS
        if self.gains_path is None:
            self.gains_path = _find_sidecar_file(
                frames_dir, gains_dir_names, ('gain',)
            )
            if self.gains_path is None:
                raise FileNotFoundError(
                    f"No gain file found for session '{session_name}' under '{frames_dir}'. "
                    "Provide one in the frontend, a gain/gains folder, or as a named file in the session root."
                )

        if self.defects_path is None:
            self.defects_path = _find_sidecar_file(
                frames_dir, defects_dir_names, ('defect',)
            )

        # MotionCor reads MRC gains: convert once into the session's gains
        # folder, instead of every movie's task converting it again.
        from services.gain_reference import gain_as_mrc
        self.gains_path = gain_as_mrc(self.gains_path, session_name)

    def _fetch_leginon_session_data(self):
        session_name = self.params.session_name
        self.leginon_cursor.execute("SELECT * FROM SessionData WHERE name = %s", (session_name,))
        session_result = self.leginon_cursor.fetchone()

        presets_query = """
            SELECT GROUP_CONCAT(DISTINCT p.name ORDER BY LENGTH(p.name) DESC SEPARATOR '|') AS regex_pattern
            FROM PresetData p
            LEFT JOIN SessionData s ON p.`REF|SessionData|session` = s.DEF_id
            WHERE s.DEF_id = %s;
        """
        self.leginon_cursor.execute(presets_query, (session_result["DEF_id"],))
        presets_result = self.leginon_cursor.fetchone()

        return session_result, presets_result["regex_pattern"]

    def _fetch_leginon_images(self, session_name: str):
        query = """
            SELECT DISTINCT
                ai.DEF_id AS image_id,
                ai.filename,
                ai.`MRC|image` AS image_name,
                ai.label,
                SQRT(ai.pixels) AS dimx,
                t.`delta row` AS delta_row,
                t.`delta column` AS delta_column,
                t.`REF|AcquisitionImageData|image` AS parent_image_id,
                sem.magnification AS mag,
                sem.defocus,
                sem.`SUBD|stage position|a` AS stage_alpha_tilt,
                sem.`SUBD|stage position|x` AS stage_x,
                sem.`SUBD|stage position|y` AS stage_y,
                cem.`exposure time` AS camera_exposure_time,
                cem.`save frames` AS save_frames,
                cem.`frames name` AS frame_names,
                cem.nframes AS nframes,
                cem.`SUBD|binning|x` AS bining_x,
                cem.`SUBD|binning|y` AS bining_y,
                pd.dose AS preset_dose,
                pd.`exposure time` AS preset_exposure_time,
                pd.dose * POWER(10, -20) * cem.`exposure time` / pd.`exposure time` AS calculated_dose,
                psc.pixelsize AS pixelsize,
                sem.`high tension` / 1000 AS acceleration_voltage,
                psc.pixelsize * cem.`SUBD|binning|x` AS result_pixelSize,
                TemInstrumentData.cs AS spherical_aberration
            FROM AcquisitionImageData ai
            LEFT OUTER JOIN ScopeEMData sem ON ai.`REF|ScopeEMData|scope` = sem.DEF_id
            LEFT OUTER JOIN CameraEMData cem ON ai.`REF|CameraEMData|camera` = cem.DEF_id
            LEFT OUTER JOIN PresetData pd ON ai.`REF|PresetData|preset` = pd.DEF_id
            LEFT OUTER JOIN AcquisitionImageTargetData t ON ai.`REF|AcquisitionImageTargetData|target` = t.DEF_id
            LEFT OUTER JOIN InstrumentData TemInstrumentData ON pd.`REF|InstrumentData|tem` = TemInstrumentData.DEF_id
            LEFT OUTER JOIN InstrumentData CameraInstrumentData ON pd.`REF|InstrumentData|ccdcamera` = CameraInstrumentData.DEF_id
            LEFT OUTER JOIN PixelSizeCalibrationData psc ON
                psc.`REF|InstrumentData|tem` = pd.`REF|InstrumentData|tem`
                AND psc.`REF|InstrumentData|ccdcamera` = pd.`REF|InstrumentData|ccdcamera`
                AND psc.magnification = sem.magnification
                AND psc.DEF_id = (
                    SELECT MAX(psc_inner.DEF_id)
                    FROM PixelSizeCalibrationData psc_inner
                    WHERE psc_inner.`REF|InstrumentData|tem` = pd.`REF|InstrumentData|tem`
                        AND psc_inner.`REF|InstrumentData|ccdcamera` = pd.`REF|InstrumentData|ccdcamera`
                        AND psc_inner.magnification = sem.magnification
                )
            WHERE ai.filename LIKE %s
        """
        self.leginon_cursor.execute(query, (session_name + "%",))
        return self.leginon_cursor.fetchall()

    def _create_image_job(self, db_session: Session, session_result, magellon_session):
        session_name = self.params.session_name
        job = ImageJob(
            # Must match the job_id already handed back to the frontend in
            # the POST response — /export/job/{job_id}/summary looks up
            # ImageJob.oid by that value, and a mismatch (e.g. letting this
            # default-generate its own) means the frontend polls a job_id
            # that will never resolve to a row, so progress silently never
            # appears. Mirrors BaseImporter._create_image_job's pattern.
            oid=self.params.job_id or uuid.uuid4(),
            name=f"Leginon Import: {self.params.magellon_session_name or session_name}",
            description=f"Leginon Import for session: {session_name} in directory: {session_result['image path']}",
            created_date=datetime.now(),
            output_directory=self.params.camera_directory,
            msession_id=magellon_session.oid,
        )
        db_session.add(job)
        db_session.flush()
        return job

    def _check_image_files(self, db_image_list):
        """Stop before queuing any work when the images aren't where the import
        looks for them (usually a Replace Pattern that doesn't match): every
        task would otherwise run without its image, leaving the session with
        no pictures, FFTs or CTF."""
        paths = [image.path for image in db_image_list if image.path]
        missing = [path for path in paths if not os.path.exists(path)]
        if paths and len(missing) == len(paths):
            raise FileNotFoundError(
                f"None of the {len(paths)} images were found, e.g. {missing[0]}. "
                "Check the Replace Type/Pattern/With settings: the pattern must match "
                "the start of this path."
            )
        if missing:
            logger.warning("%d of %d images not found, e.g. %s", len(missing), len(paths), missing[0])

    def _get_default(self, field, fallback):
        return getattr(self.params.default_data, field, fallback) if self.params.default_data else fallback

    def _safe_value(self, value, field, fallback):
        if value is not None and value > 0:
            return value
        return self._get_default(field, fallback)

    def _build_image_records(self, leginon_image_list, session_result, presets_pattern, job, magellon_session):
        db_image_list = []
        db_job_item_list = []
        image_dict = {}
        gpfs_root = os.environ.get('MAGELLON_GPFS_PATH', MAGELLON_GPFS_DIR)

        for image in leginon_image_list:
            filename = image["filename"]

            db_image = Image(
                oid=uuid.uuid4(),
                name=filename,
                magnification=image["mag"],
                defocus=image["defocus"],
                dose=image["calculated_dose"],
                pixel_size=self._safe_value(image["pixelsize"], 'pixel_size', 0.739),
                binning_x=image["bining_x"],
                stage_x=image["stage_x"],
                stage_y=image["stage_y"],
                stage_alpha_tilt=image["stage_alpha_tilt"],
                atlas_dimxy=image["dimx"],
                atlas_delta_row=image["delta_row"],
                atlas_delta_column=image["delta_column"],
                binning_y=image["bining_y"],
                level=0,  # computed after creation via compute_level()
                previous_id=image["image_id"],
                acceleration_voltage=self._safe_value(image["acceleration_voltage"], 'acceleration_voltage', 300),
                spherical_aberration=self._safe_value(
                    (image["spherical_aberration"] * 1000) if image["spherical_aberration"] is not None and image["spherical_aberration"] > 0 else None,
                    'spherical_aberration', 2.7
                ),
                session_id=magellon_session.oid,
            )
            db_image.level = db_image.compute_level(presets_pattern)
            logger.info(f"Created Image for {filename}: spherical_aberration={db_image.spherical_aberration}")
            db_image_list.append(db_image)
            image_dict[filename] = db_image.oid

            frame_name, frame_folder = find_movie(
                self.frame_folders, image.get("frame_names") if self.params.camera_directory else None, filename)
            frame_folder = frame_folder or self.params.camera_directory
            source_frame_path = os.path.join(frame_folder, frame_name) if frame_name else None
            if self.images_dir:
                source_image_path = os.path.join(
                    self.image_folders.get(image["image_name"], self.images_dir), image["image_name"])
            else:
                source_image_path = os.path.join(
                    gpfs_root, session_result["name"], 'home', ORIGINAL_IMAGES_SUB_URL, image["image_name"]
                )

            if not self.images_dir and self.params.replace_type in ("regex", "standard"):
                source_frame_path = custom_replace(
                    source_frame_path, self.params.replace_type,
                    self.params.replace_pattern, self.params.replace_with)
                source_image_path = custom_replace(
                    source_image_path, self.params.replace_type,
                    self.params.replace_pattern, self.params.replace_with)

            # Same gap EPUImporter had: db_image is never constructed with
            # path=, so without this Image.path stays NULL for every
            # Leginon import — breaking anything that resolves an image's
            # file location from the DB instead of the in-flight task DTO
            # (e.g. particle-picking's manual dispatch/batch endpoints).
            db_image.path = source_image_path

            task_oid = uuid.uuid4()
            db_job_task = ImageJobTask(
                oid=task_oid,
                job_id=job.oid,
                frame_name=frame_name or None,
                frame_path=source_frame_path if frame_name else None,
                image_path=source_image_path,
                status_id=1,
                stage=0,
                image_id=db_image.oid,
            )
            db_job_item_list.append(db_job_task)

            # task_id MUST equal db_job_task.oid (FK target on
            # job_event.task_id), and job_id MUST be the actual ImageJob
            # oid — not db_job_task.oid as it was historically.
            task_dto = LeginonFrameTransferTaskDto(
                task_id=task_oid,
                task_alias=f"lftj_{filename}_{task_oid}",
                file_name=filename,
                image_id=db_image.oid,
                image_name=image["image_name"],
                frame_name=frame_name,
                image_path=source_image_path,
                job_id=job.oid,
                frame_path=source_frame_path,
                job_dto=self.params,
                status=1,
                pixel_size=self._safe_value(image["pixelsize"], 'pixel_size', 0.739),
                # Leginon's pixel size is unbinned; CTF multiplies it by this.
                # MotionCor reads the movie, so it keeps the unbinned size.
                binning_x=image["bining_x"] or 1,
                acceleration_voltage=self._safe_value(image["acceleration_voltage"], 'acceleration_voltage', 300),
                spherical_aberration=self._safe_value(
                    (image["spherical_aberration"] * 1000) if image["spherical_aberration"] is not None and image["spherical_aberration"] > 0 else None,
                    'spherical_aberration', 2.7
                ),
                flip_gain=self._get_default('flip_gain', 0),
                rot_gain=self._get_default('rot_gain', 0),
                total_dose=image.get("calculated_dose"),
                frame_count=image.get("nframes"),
            )
            logger.info(f"Created task_dto for {filename}: spherical_aberration={task_dto.spherical_aberration}")
            self.params.task_list.append(task_dto)

        return db_image_list, db_job_item_list, image_dict

    def _link_parent_images(self, db_image_list, image_dict, recorded=None):
        """Link images to the parent Leginon recorded; without one, to the
        parent their name implies (which tilt series names don't: "..._00002hl_v02_00002tom2_001"
        belongs to "..._00002hl_v02")."""
        for db_image in db_image_list:
            parent_name = (recorded or {}).get(db_image.name) or db_image.derive_parent_name()
            if parent_name in image_dict:
                db_image.parent_id = image_dict[parent_name]

    def run_tasks(self, db_session: Session,magellon_session :Msession):
        try:
            create_directories(self.params.target_directory)
            # Per-step counters for the progress window, as the Magellon
            # importer reports them: totals are what each step will be sent.
            tasks = self.params.task_list
            self._step_counts = {"png": 0, "fft": 0, "ctf": 0, "motioncor": 0}
            self._step_totals = {
                "png": len(tasks),
                "fft": len(tasks),
                "ctf": sum(1 for t in tasks if t.pixel_size and t.pixel_size * (t.binning_x or 1) * 10 ** 10 <= 5),
                "motioncor": sum(1 for t in tasks if t.frame_name),
            }
            self._step_start_time = datetime.now()
            self._emit_step_progress(force=True)
            # The atlas is made of the grid images' pictures: make those first,
            # then the atlas, so it shows while the rest is imported.
            def make_atlas():
                try:
                    atlas = self.create_atlas_pics(self.params.session_name, db_session, magellon_session)
                    if isinstance(atlas, dict) and atlas.get("error"):
                        logger.error("No atlas for %s: %s", self.params.session_name, atlas["error"])
                except Exception:   # a missing atlas mustn't stop the import
                    logger.exception("No atlas for %s", self.params.session_name)

            grid = self._grid_image_names()
            for task in tasks:
                if task.file_name in grid:
                    self.run_task(task, magellon_session)
            if grid:
                make_atlas()
            for task in tasks:
                if task.file_name not in grid:
                    self.run_task(task, magellon_session)
            if not grid:   # the grid images couldn't be listed: try at the end
                make_atlas()
            self._emit_step_progress(force=True)
        except Exception as e:
            logger.exception("Import of %s stopped early: %s", self.params.session_name, e)
        finally:
            self.close_connections()



    def run_task(self, task_dto: LeginonFrameTransferTaskDto, magellon_session: Msession = None) -> Dict[str, str]:
        """Process one image: its pictures, then its plugin steps."""
        self._send_to_plugins(task_dto, self._make_pictures(task_dto))
        return {'status': 'success', 'message': 'Task completed successfully.'}

    def _make_pictures(self, task_dto: LeginonFrameTransferTaskDto) -> list:
        """Picture, thumbnail and FFT of one image.
        The movie is copied into the session only when the import asked
        for it (to export the session); plugins read it where it is.
        Returns the problems met."""
        problems = []
        try:
            if task_dto.job_dto.copy_frames:
                try:
                    self.copy_frame(task_dto)
                except Exception as e:
                    problems.append(("Copy movie", str(e)))
            if task_dto.job_dto.copy_images:
                target_image_path = task_dto.job_dto.target_directory + "/" + ORIGINAL_IMAGES_SUB_URL + task_dto.image_name
                copy_file(task_dto.image_path, target_image_path)
                task_dto.image_path = target_image_path
            for step, make in (("png", self.convert_image_to_png_task), ("fft", self.compute_fft_png_task)):
                result = make(task_dto.image_path, task_dto.job_dto.target_directory) or {}
                if "error" in result:
                    problems.append(("Pictures", result["error"]))
                self._step_counts[step] += 1
        except Exception as e:  # one bad image mustn't stop the import
            problems.append(("Pictures", str(e)))
        return problems

    def _send_to_plugins(self, task_dto: LeginonFrameTransferTaskDto, problems: list) -> None:
        """Send one image's CTF and MotionCor to their plugins. Steps that
        can't be sent fail now: nothing would ever report them, and the
        import would never finish."""
        from services.job_manager import job_manager
        problems = list(problems)
        ctf_sent = motioncor_sent = False
        # The task waits for each step it sends; listed before sending, as a
        # fast result could otherwise arrive first. Unsent ones are dropped below.
        steps = ["ctf"] + (["motioncor"] if task_dto.frame_name else [])
        try:
            job_manager.expect_task_steps(str(task_dto.task_id), steps)
        except Exception:
            logger.debug("could not record the task's steps", exc_info=True)
        try:
            ctf = self.compute_ctf_task(task_dto.image_path, task_dto) or {}
            ctf_sent = "on the way" in ctf.get("message", "")
            if ctf_sent:
                self._step_counts["ctf"] += 1
            elif "error" in ctf:
                problems.append(("CTF", ctf["error"]))

            if task_dto.frame_name:
                motioncor = self.compute_motioncor_task(task_dto.image_path, task_dto) or {}
                motioncor_sent = "on the way" in motioncor.get("message", "")
                if motioncor_sent:
                    self._step_counts["motioncor"] += 1
                else:
                    problems.append(("MotionCor", motioncor.get("error") or "MotionCor was not started"))
        except Exception as e:
            problems.append(("Import", str(e)))

        unsent = [step for step, sent in (("ctf", ctf_sent), ("motioncor", motioncor_sent))
                  if step in steps and not sent]
        try:
            job_manager.skip_task_steps(str(task_dto.job_id), str(task_dto.task_id), unsent)
        except LookupError:
            pass
        # With nothing sent to a plugin (e.g. an atlas overview, or every
        # step failed to start) nothing will ever report this image: it's
        # done once its pictures are.
        import_task_problems.report(
            task_dto, problems, sent=ctf_sent or motioncor_sent, logged=self._logged_problems,
            session=self.params.magellon_session_name or self.params.session_name)
        self._emit_step_progress()

    def copy_frame(self, task_dto) -> None:
        """Copy the image's movie into the session's frames folder."""
        if not task_dto.frame_name:
            return
        frame_dir = os.path.dirname(task_dto.frame_path) if task_dto.frame_path else self.params.camera_directory
        # The movie itself: a file beside it can share its name (x.tif, x.txt).
        frame_path = find_matching_file(frame_dir, task_dto.frame_name) if frame_dir else None
        if frame_path:
            _, file_extension = os.path.splitext(frame_path)
            copy_file(frame_path, os.path.join(task_dto.job_dto.target_directory, FRAMES_SUB_URL,
                                               task_dto.file_name + FRAMES_SUFFIX + file_extension))

    def _emit_step_progress(self, force: bool = False) -> None:
        """Send the per-step counters to the progress window (best effort,
        at most once a second unless forced)."""
        now = time.monotonic()
        if not force and now - self._step_sent_at < 1.0:
            return
        self._step_sent_at = now
        try:
            # Relay-aware: works in the web backend and in import workers.
            from services.import_progress import publish as schedule_import_progress
            job_id = str(self.params.job_id)
            schedule_import_progress(job_id, {
                "job_id": job_id,
                "event": "step_progress",
                "step_counts": dict(self._step_counts),
                "step_totals": dict(self._step_totals),
                "elapsed_ms": int((datetime.now() - self._step_start_time).total_seconds() * 1000),
            })
        except Exception:
            pass

    def open_leginon_connection(self):
        if self.leginon_db_connection is None:
            self.leginon_db_connection = pymysql.connect(
                host=self.params.leginon_mysql_host,
                port=self.params.leginon_mysql_port,
                user=self.params.leginon_mysql_user,
                password=self.params.leginon_mysql_pass,
                database=self.params.leginon_mysql_db,
                cursorclass=pymysql.cursors.DictCursor
            )
            self.leginon_cursor = self.leginon_db_connection.cursor()
            # self.leginon_cursor = self.leginon_db_connection.cursor()

    def close_connections(self):
        if self.leginon_cursor is not None:
            self.leginon_cursor.close()
            self.leginon_cursor = None
        if self.leginon_db_connection is not None:
            self.leginon_db_connection.close()
            self.leginon_db_connection = None

    def convert_image_to_png_task(self, abs_file_path, out_dir):
        try:
            # generates png and thumbnails
            self.mrc_service.convert_mrc_to_png(abs_file_path=abs_file_path, out_dir=out_dir)
            return {"message": "MRC file successfully converted to PNG!"}
        except Exception as e:
            return {"error": str(e)}

    def compute_fft_png_task(self, abs_file_path: str, out_dir: str):
        try:
            fft_path = os.path.join(out_dir, FFT_SUB_URL,
                                    os.path.splitext(os.path.basename(abs_file_path))[0] + FFT_SUFFIX)
            # self.create_image_directory(fft_path)
            # self.compute_fft(img=mic, abs_out_file_name=fft_path)
            self.mrc_service.compute_mrc_fft(mrc_abs_path=abs_file_path, abs_out_file_name=fft_path)
            return {"message": "MRC file successfully converted to fft PNG!"}

        except Exception as e:
            return {"error": str(e)}

    def compute_ctf_task(self, abs_file_path: str, task_dto: LeginonFrameTransferTaskDto):
        try:
            # Validate CTF prerequisites
            pixel_size = task_dto.pixel_size * (task_dto.binning_x or 1) if task_dto.pixel_size else None
            spherical_aberration = task_dto.spherical_aberration
            acceleration_voltage = task_dto.acceleration_voltage
            
            logger.info(f"compute_ctf_task: Input values - pixel_size={pixel_size}, spherical_aberration={spherical_aberration}, acceleration_voltage={acceleration_voltage}")
            
            # Validate pixel size (should be <= 5 Angstroms for CTF)
            if pixel_size is None or (pixel_size * 10 ** 10) > 5:
                logger.warning(f"Skipping CTF: pixel size {pixel_size} exceeds 5 Angstroms or is None")
                return {"message": f"Skipping CTF computation (pixel size {pixel_size} too large or invalid)"}
            
            # Validate spherical aberration (should be non-zero and in reasonable range: 1-4 mm typically)
            if spherical_aberration is None or spherical_aberration <= 0 or spherical_aberration > 10:
                logger.warning(f"Skipping CTF: spherical aberration {spherical_aberration} is invalid (should be 1-4 mm)")
                return {"message": f"Skipping CTF computation (invalid spherical aberration {spherical_aberration})"}
            
            # Validate acceleration voltage (should be 100-400 kV typically)
            if acceleration_voltage is None or acceleration_voltage < 100 or acceleration_voltage > 400:
                logger.warning(f"Skipping CTF: acceleration voltage {acceleration_voltage} is out of range (should be 100-400 kV)")
                return {"message": f"Skipping CTF computation (invalid acceleration voltage {acceleration_voltage})"}
            
            if not dispatch_ctf_task(task_dto.task_id, abs_file_path, task_dto):
                return {"error": "Could not send the image to the CTF plugin"}
            return {"message": "Converting to ctf on the way! " + abs_file_path}

        except Exception as e:
            logger.error(f"Error in compute_ctf_task: {str(e)}", exc_info=True)
            return {"error": str(e)}

    def _frame_dose(self, task_dto) -> Optional[float]:
        """The movie's dose per frame: the total dose the user typed, else
        Leginon's, over the movie's frames. None means no dose weighting:
        MotionCor then writes only the plain aligned sum."""
        typed = getattr(self.params, "total_dose", None)
        total = typed if typed else getattr(task_dto, "total_dose", None)
        dose = frame_dose(total, getattr(task_dto, "frame_count", None))
        if dose is None and not self._warned_dose:
            self._warned_dose = True
            logger.warning("No dose for %s in Leginon (dose=%s, frames=%s) and none typed: "
                           "MotionCor runs without dose weighting",
                           task_dto.file_name, total, getattr(task_dto, "frame_count", None))
        return dose

    def compute_motioncor_task(self, abs_file_path: str, task_dto: ImportTaskDto):
        try:
            if task_dto.frame_name:
                dose = self._frame_dose(task_dto)
                settings = {
                    'FmDose': dose,
                    'PatchesX': 5,
                    'PatchesY': 5,
                    'Group': 4
                }
                if task_dto.acceleration_voltage:
                    settings['kV'] = int(round(task_dto.acceleration_voltage))

                # Use gains/defects paths prepared in `create_job` (saved to GPFS)
                gain_path = getattr(self, 'gains_path', None)
                defects_path = getattr(self, 'defects_path', None)

                if not gain_path:
                    raise FileNotFoundError(f"Gains file not configured for session '{task_dto.job_dto.session_name}'. Ensure a gains file was uploaded or placed under GPFS for the session.")

                frame_dir = (os.path.dirname(task_dto.frame_path) if task_dto.frame_path
                             else self.params.camera_directory)
                if not frame_dir or not find_matching_file(frame_dir, task_dto.frame_name):
                    searched = self.params.frames_directory or frame_dir
                    return {"error": f"Movie not found: {task_dto.frame_name} (looked in {searched}"
                                     + (" and its subfolders)" if self.params.frames_directory else ")")}

                sent = dispatch_motioncor_task(
                    task_id=task_dto.task_id,
                    gain_path=gain_path,
                    full_image_path=abs_file_path,
                    task_dto=task_dto,
                    defects_path=defects_path,
                    motioncor_settings=settings
                )
                if not sent:
                    return {"error": "Could not send the movie to the MotionCor plugin"}

                return {"message": f"Converting to motioncor on the way! {abs_file_path}"}

        except Exception as e:
            return {"error": str(e)}

    def _grid_image_names(self) -> set:
        """File names of the session's grid images: the atlas tiles."""
        try:
            self.open_leginon_connection()
            self.leginon_db_connection.ping(reconnect=True)
            self.leginon_cursor.execute(
                "SELECT a.filename FROM AcquisitionImageData a JOIN SessionData s ON a.`REF|SessionData|session` = s.DEF_id "
                "WHERE s.name = %s AND a.label = %s", (self.params.session_name, "Grid"))
            return {row["filename"] for row in self.leginon_cursor.fetchall()}
        except Exception:
            logger.exception("Could not list the grid images of %s; the atlas comes last", self.params.session_name)
            return set()

    def create_atlas_pics(self, session_name: str, db_session: Session,magellon_session :Msession):
        try:
            # The atlas comes after every image: a long import leaves the
            # Leginon connection idle past the server's wait_timeout (8 h),
            # which closed it and lost the atlas. Reconnect first.
            self.open_leginon_connection()
            self.leginon_db_connection.ping(reconnect=True)
            # Execute the first query to get session_id
            query = "SELECT SessionData.DEF_id FROM SessionData WHERE SessionData.name = %s"
            self.leginon_cursor.execute(query, (session_name,))
            session_result = self.leginon_cursor.fetchone()
            leginon_session_id = session_result["DEF_id"]

        except Exception as e:
            logger.error("Atlas for %s: could not read the Leginon session: %s", session_name, e)
            return {"error": f"Error fetching session_id: {e}"}

        query1 = "SELECT * FROM ImageTargetListData WHERE `REF|SessionData|session` = %s AND mosaic = %s"
        mosaic_value = 1  # Execute the first query with parameters
        self.leginon_cursor.execute(query1, (leginon_session_id, mosaic_value))

        label_values = [row['label'] for row in
                        self.leginon_cursor.fetchall()]  # Define the SQL query for the second query

        query2 = """
            SELECT a.DEF_id, SQRT(a.pixels) as dimx, SQRT(a.pixels) as dimy, a.filename,
                   t.`delta row`, t.`delta column`
            FROM AcquisitionImageData a
            LEFT JOIN AcquisitionImageTargetData t ON a.`REF|AcquisitionImageTargetData|target` = t.DEF_id
            WHERE a.`REF|SessionData|session` = %s AND a.label = %s
        """
        label = "Grid"
        # Execute the second query with parameters
        self.leginon_cursor.execute(query2, (leginon_session_id, label))
        # Fetch all the results from the second query
        second_query_results = self.leginon_cursor.fetchall()
        # Create a dictionary to store grouped objects by label

        label_objects = {}

        for row in second_query_results:
            filename_parts = row['filename'].split("_")
            combined_parts = "_".join(filename_parts[1:-1])
            label_match = None
            if combined_parts in label_values:
                label_match = combined_parts

            obj = {
                "id": row['DEF_id'],
                "dimx": row['dimx'],
                "dimy": row['dimy'],
                "filename": row['filename'],
                "delta_row": row['delta row'],
                "delta_column": row['delta column']
            }
            label_objects.setdefault(label_match or "", []).append(obj)

        # images = create_atlas_images(session_id, label_objects)
        # Leginon is queried by its session name; the pictures go to the
        # Magellon session's folder.
        images = create_atlas_images(magellon_session.name if magellon_session else session_name, label_objects)
        atlases_to_insert = []
        for image in images:
            file_name = os.path.basename(image['imageFilePath'])
            file_name_without_extension = os.path.splitext(file_name)[0]
            atlas = Atlas(oid=str(uuid.uuid4()), name=file_name_without_extension, meta=image['imageMap'] , session_id=magellon_session.oid)
            atlases_to_insert.append(atlas)
        # db_session.add_all(atlases_to_insert)
        db_session.bulk_save_objects(atlases_to_insert)
        db_session.commit()

        return {"images": images}


def generate_delete_sql(session_name):
    sql_code = """
        SET FOREIGN_KEY_CHECKS = 0;
        SET @session_id = (SELECT Oid FROM msession WHERE name = %s);
        DELETE FROM image WHERE session_id = @session_id;
        DELETE FROM image_job_task WHERE job_id IN (SELECT oid FROM image_job WHERE msession_id = @session_id);
        DELETE FROM image_job WHERE msession_id = @session_id;
        DELETE FROM atlas WHERE session_id = @session_id;
        DELETE FROM msession WHERE oid = @session_id;
        SET FOREIGN_KEY_CHECKS = 1;
        """

    sql_commands = []
    # Disable foreign key checks
    sql_commands.append("SET FOREIGN_KEY_CHECKS = 0;")
    # Get the session ID based on the session name
    sql_commands.append("SET @session_id = (SELECT Oid FROM msession WHERE name = '{}');".format(session_name))
    # Delete records from image table
    sql_commands.append("DELETE FROM image WHERE session_id = @session_id;")
    # Delete records from frametransferjobitem table
    sql_commands.append(
        "DELETE FROM image_job_task WHERE job_id IN (SELECT Oid FROM image_job WHERE msession_id = @session_id);")
    # Delete records from frametransferjob table
    sql_commands.append("DELETE FROM image_job WHERE msession_id = @session_id;")
    # Delete records from atlas table
    sql_commands.append("DELETE FROM atlas WHERE session_id = @session_id;")
    # Delete records from msession table
    sql_commands.append("DELETE FROM msession WHERE Oid = @session_id;")
    # Re-enable foreign key checks
    sql_commands.append("SET FOREIGN_KEY_CHECKS = 1;")

    return sql_commands
