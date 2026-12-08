import asyncio
import io
import json
import mimetypes
import os
import re
import uuid
from datetime import datetime
from typing import List, Optional, Dict
from uuid import UUID

import mrcfile
import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, File, Form, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from pathlib import Path
from starlette.responses import FileResponse, StreamingResponse

from config import MAGELLON_JOBS_DIR, app_settings
from core.helper import dispatch_ctf_task, create_motioncor_task
from dependencies.auth import get_current_user_id
from services.mrc_image_service import MrcImageService

import logging

motioncor_router = APIRouter()

logger = logging.getLogger(__name__)


@motioncor_router.get('/do_ctf')
async def get_do_image_ctf_route(
    full_image_path: str,
    user_id: UUID = Depends(get_current_user_id)  # ✅ Authentication required
):
    """
    Dispatch a CTF (Contrast Transfer Function) processing task.

    **Requires:** Authentication
    **Security:** Authenticated users can trigger CTF processing
    **Note:** This is a CPU-intensive operation
    """
    logger.info(f"User {user_id} dispatching CTF task for image: {full_image_path}")

    # full_image_path="/gpfs/research/stagg/leginondata/23oct13x/rawdata/23oct13x_23oct13a_a_00034gr_00008sq_v02_00017hl_00003ex.mrc"
    # session_name = "23oct13x"
    # file_name = "23oct13x_23oct13a_a_00034gr_00008sq_v02_00017hl_00003ex"

    # Extract file name without extension
    result = await dispatch_ctf_task(uuid.uuid4(), full_image_path)
    logger.info(f"User {user_id} successfully dispatched CTF task for: {full_image_path}")
    return result




class DirectoryNode(BaseModel):
    id: str
    label: str
    abs_path: str  # Absolute path for each directory or file
    children: Optional[List["DirectoryNode"]] = None

def get_directory_structure(root_path: str) -> List[DirectoryNode]:
    if not os.path.isdir(root_path):
        raise HTTPException(status_code=400, detail="Invalid root directory path")

    def build_tree(path: str) -> DirectoryNode:
        label = os.path.basename(path) or path  # Root may not have a basename

        node_id = str(uuid.uuid4())  # Unique ID for each node
        children = []

        try:
            for entry in os.scandir(path):
                if entry.is_dir():
                    children.append(build_tree(entry.path))
                elif entry.is_file() and (entry.name.endswith('.mrc') or entry.name.endswith('.tiff')):
                    # Including the absolute path for each file
                    children.append(DirectoryNode(id=str(uuid.uuid4()), label=entry.name, abs_path=entry.path))
        except PermissionError:
            pass  # Skip directories/files that can't be accessed

        # Return node with the absolute path
        return DirectoryNode(id=node_id, label=label, abs_path=path, children=children or None)

    return [build_tree(root_path)]




# @motioncor_router.get("/directory-tree", response_model=List[DirectoryNode])
# def directory_tree(root_path: str):
#     root_path=r"C:\temp\test"
#     return get_directory_structure(root_path)



class ImageResponse(BaseModel):
    images: List[List[List[float]]]
    total_images: int
    height: int
    width: int

class MetadataResponse(BaseModel):
    metadata: Dict[str, List[int]]



def read_images_from_mrc(file_path: str, start_idx: int, count: int) -> ImageResponse:
    """Read a subset of images from an MRC file."""
    try:
        with mrcfile.mmap(file_path, mode='r', permissive=True) as mrc:
            data = mrc.data
            total_images = data.shape[0]

            # Validate indices
            if start_idx >= total_images:
                raise HTTPException(status_code=400, message="Start index out of range")

            end_idx = min(start_idx + count, total_images)
            subset = data[start_idx:end_idx]

            # Normalize the data
            data_min = subset.min()
            data_max = subset.max()
            normalized_data = ((subset - data_min) / (data_max - data_min) * 255).tolist()

            return ImageResponse(
                images=normalized_data,
                total_images=total_images,
                height=data.shape[1],
                width=data.shape[2]
            )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

def _readable_mrc(file_path: str) -> str:
    """An MRC file under GPFS, Magellon's home or the jobs folder; anything
    else is refused."""
    from config import MAGELLON_GPFS_DIR, MAGELLON_HOME_DIR
    from core.paths import from_canonical_gpfs_path
    path = os.path.realpath(from_canonical_gpfs_path(file_path))
    roots = [os.path.realpath(r) for r in (MAGELLON_GPFS_DIR, MAGELLON_HOME_DIR, MAGELLON_JOBS_DIR) if r]
    if not path.lower().endswith((".mrc", ".mrcs")) or not any(path == r or path.startswith(r + os.sep) for r in roots):
        raise HTTPException(status_code=403, detail="Only MRC files in the data folders can be shown")
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="File not found")
    return path


@motioncor_router.get("/mrc/info")
async def mrc_file_info(file_path: str, user_id: UUID = Depends(get_current_user_id)):
    """How many slices an MRC file has, and their size."""
    from services.mrc_preview import mrc_info
    return mrc_info(_readable_mrc(file_path))


@motioncor_router.get("/mrc/slice.png")
async def mrc_slice_picture(file_path: str, index: int = 0, brightness: float = Query(50, ge=0, le=200),
                            contrast: float = Query(50, ge=0, le=200), max_size: int = Query(1024, ge=16, le=4096),
                            user_id: UUID = Depends(get_current_user_id)):
    """One slice of an MRC file as a PNG, with brightness and contrast applied here."""
    from services.mrc_preview import mrc_slice_png
    try:
        png = mrc_slice_png(_readable_mrc(file_path), index, brightness, contrast, max_size)
    except IndexError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return StreamingResponse(io.BytesIO(png), media_type="image/png")


@motioncor_router.get("/mrc/")
async def get_images(
    file_path: str,
    start_idx: int = 0,
    count: int = 10,
    user_id: UUID = Depends(get_current_user_id)  # ✅ Authentication required
) -> ImageResponse:
    """
    Get a subset of images from an MRC file.

    **Requires:** Authentication
    **Security:** Authenticated users can read MRC files
    **Note:** This allows direct file system access
    """
    logger.debug(f"User {user_id} reading MRC file: {file_path} (start: {start_idx}, count: {count})")
    return read_images_from_mrc(file_path, start_idx, count)



class FileItem(BaseModel):
    id: int
    name: str = Field(..., description="The name of the file or folder")
    is_directory: bool = Field(..., description="True if the item is a folder, False if it's a file")
    path: str = Field(..., description="The full path of the item")
    parent_id: Optional[int] = Field(None, description="The ID of the parent folder")
    size: Optional[int] = Field(None, description="The size of the file in bytes (only for files)")
    mime_type: Optional[str] = Field(None, description="The MIME type of the file (only for files)")
    created_at: datetime
    updated_at: datetime

@motioncor_router.get("/files/browse", response_model=List[FileItem])
async def browse_directory(
    path: str = "/gpfs",
    user_id: UUID = Depends(get_current_user_id),
):
    """List one directory in the GPFS data plane.

    **Path contract.** Wire form is canonical ``/gpfs/...`` only.
    Browsing outside the configured ``MAGELLON_GPFS_PATH`` is refused
    (400). Item ``path`` values come back canonical too — those paths
    flow into plugin task DTOs and must be openable by every consumer
    (CoreService, Dockerized plugins, Linux pods), so a host-absolute
    Windows path leaking out would break the moment a Linux plugin
    tried to open it.

    See :func:`core.helper.to_canonical_gpfs_path` /
    :func:`from_canonical_gpfs_path` for the round-trip and
    ``Documentation/DATA_PLANE.md`` for why the convention exists.

    **Requires:** Authentication.
    """
    from core.paths import (
        MAGELLON_SHARED_DIRS,
        from_canonical_gpfs_path,
        is_magellon_wire_path,
        is_under_gpfs_root,
        resolve_magellon_shared_path,
        to_canonical_gpfs_path,
        to_magellon_wire_path,
    )

    logger.warning(f"SECURITY: User {user_id} browsing filesystem path: {path}")

    norm = (path or "").replace("\\", "/")
    if not norm:
        norm = "/gpfs"

    # Magellon's own storage: only the shared folders (uploads, templates)
    # are browsable; the rest holds per-user session results.
    if is_magellon_wire_path(norm):
        try:
            directory = resolve_magellon_shared_path(norm)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if not directory.is_dir():
            raise HTTPException(status_code=404, detail=f"Directory not found: {path}")
        at_root = to_magellon_wire_path(directory) == "/magellon"
        items: List[FileItem] = []
        for item in directory.iterdir():
            if at_root and item.name not in MAGELLON_SHARED_DIRS:
                continue
            try:
                stat = item.stat()
            except OSError:
                continue
            wire_path = to_magellon_wire_path(item)
            items.append(FileItem(
                id=hash(wire_path),
                name=item.name,
                is_directory=item.is_dir(),
                path=wire_path,
                parent_id=None,
                size=stat.st_size if not item.is_dir() else None,
                mime_type=mimetypes.guess_type(item.name)[0] if not item.is_dir() else None,
                created_at=datetime.fromtimestamp(stat.st_ctime),
                updated_at=datetime.fromtimestamp(stat.st_mtime),
            ))
        items.sort(key=lambda x: (not x.is_directory, x.name))
        return items

    if not (norm == "/gpfs" or norm.startswith("/gpfs/")):
        raise HTTPException(
            status_code=400,
            detail=(
                f"Path {path!r} is outside the GPFS data plane. "
                "Use canonical paths under /gpfs."
            ),
        )

    host_path_str = from_canonical_gpfs_path(norm)
    directory = Path(host_path_str)

    if not is_under_gpfs_root(directory):
        # Defense-in-depth — catches odd casing, symlink escapes, or a
        # canonical path that resolves outside the root after normalization.
        raise HTTPException(
            status_code=400,
            detail=f"Path {path!r} resolves outside the configured GPFS root.",
        )
    if not directory.exists():
        raise HTTPException(status_code=404, detail=f"Directory not found: {path}")
    if not directory.is_dir():
        raise HTTPException(status_code=400, detail=f"Path is not a directory: {path}")

    items: List[FileItem] = []
    for item in directory.iterdir():
        try:
            stat = item.stat()
        except OSError:
            # Skip permission errors / broken symlinks rather than
            # 500ing the whole listing.
            continue
        canonical_item_path = to_canonical_gpfs_path(str(item))
        canonical_parent = to_canonical_gpfs_path(str(item.parent))
        items.append(FileItem(
            id=hash(canonical_item_path),
            name=item.name,
            is_directory=item.is_dir(),
            path=canonical_item_path,
            parent_id=hash(canonical_parent) if canonical_parent != norm else None,
            size=stat.st_size if not item.is_dir() else None,
            mime_type=mimetypes.guess_type(item.name)[0] if not item.is_dir() else None,
            created_at=datetime.fromtimestamp(stat.st_ctime),
            updated_at=datetime.fromtimestamp(stat.st_mtime),
        ))

    items.sort(key=lambda x: (not x.is_directory, x.name))
    logger.debug(f"User {user_id} retrieved {len(items)} items from path: {norm}")
    return items


PREVIEW_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}
PREVIEW_MRC_EXTS = {".mrc", ".mrcs", ".map"}


def _render_mrc_to_png_bytes(abs_path: str, height: int = 1024) -> bytes:
    """Open an MRC file and return normalized PNG bytes (in-memory, no disk writes)."""
    with mrcfile.open(abs_path, permissive=True) as mrc:
        data = mrc.data
        # Collapse stacks: take first frame if the file is a movie/tilt series.
        if data.ndim == 3:
            frame = data[0]
        elif data.ndim == 2:
            frame = data
        else:
            frame = np.asarray(data).reshape(data.shape[-2], data.shape[-1])

    img = MrcImageService().scale_image(frame, height)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf.getvalue()


@motioncor_router.get("/files/preview")
async def preview_file(
    path: str,
    user_id: UUID = Depends(get_current_user_id)
):
    """Serve a file from the GPFS data plane for preview.

    **Path contract.** Same as ``/files/browse`` — canonical
    ``/gpfs/...`` only. Anything else is refused. Image extensions are
    whitelisted; MRC/MRCS/MAP get rendered to PNG via MrcImageService.

    **Requires:** Authentication.
    """
    from core.paths import (
        from_canonical_gpfs_path,
        is_magellon_wire_path,
        is_under_gpfs_root,
        resolve_magellon_shared_path,
    )

    logger.warning(f"SECURITY: User {user_id} previewing file: {path}")

    norm = (path or "").replace("\\", "/")
    if is_magellon_wire_path(norm):
        try:
            target = resolve_magellon_shared_path(norm)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    elif not (norm == "/gpfs" or norm.startswith("/gpfs/")):
        raise HTTPException(
            status_code=400,
            detail=f"Path {path!r} is outside the GPFS data plane.",
        )
    else:
        target = Path(from_canonical_gpfs_path(norm))
    if not is_magellon_wire_path(norm) and not is_under_gpfs_root(target):
        raise HTTPException(
            status_code=400,
            detail=f"Path {path!r} resolves outside the configured GPFS root.",
        )
    ext = target.suffix.lower()

    if ext in PREVIEW_MRC_EXTS:
        if not target.exists() or not target.is_file():
            raise HTTPException(status_code=404, detail="File not found")
        try:
            png_bytes = _render_mrc_to_png_bytes(str(target))
        except Exception as e:
            logger.error(f"MRC preview failed for {path}: {e}")
            raise HTTPException(status_code=500, detail=f"MRC render failed: {e}")
        return StreamingResponse(io.BytesIO(png_bytes), media_type="image/png")

    if ext in PREVIEW_IMAGE_EXTS:
        if not target.exists() or not target.is_file():
            raise HTTPException(status_code=404, detail="File not found")
        mime, _ = mimetypes.guess_type(target.name)
        return FileResponse(str(target), media_type=mime or "application/octet-stream")

    raise HTTPException(status_code=415, detail="Unsupported file type for preview")


class UploadedFileInfo(BaseModel):
    """One row per uploaded file in the upload response."""
    name: str
    path: str
    size: int
    mime_type: Optional[str] = None
    overwritten: bool = False


def _resolve_upload_dir(target_path: str) -> Path:
    """Translate the wire-form ``target_path`` to the real directory to
    write into, refusing anything Magellon may not write.

    Uploads only ever land in Magellon's own storage: the shared folders
    ``/magellon/uploads`` and ``/magellon/templates`` (under
    MAGELLON_HOME_DIR). ``/gpfs`` is the read-only research data tree, so
    uploads aimed there are refused rather than written into lab storage.
    ``..``/symlink escapes and every other location are rejected.
    """
    from core.paths import is_magellon_wire_path, resolve_magellon_shared_path

    requested = (target_path or "").replace("\\", "/")
    if requested == "/gpfs" or requested.startswith("/gpfs/"):
        raise HTTPException(
            status_code=400,
            detail="Research storage (/gpfs) is read-only. Upload into /magellon/uploads "
                   "or /magellon/templates instead.",
        )
    if not is_magellon_wire_path(requested):
        raise HTTPException(
            status_code=400,
            detail=f"Target {target_path!r} is not an upload location "
                   "(use /magellon/uploads or /magellon/templates).",
        )
    try:
        target = resolve_magellon_shared_path(requested)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if requested.rstrip("/") == "/magellon":
        raise HTTPException(
            status_code=400,
            detail="Choose /magellon/uploads or /magellon/templates as the upload folder.",
        )

    if not target.exists():
        raise HTTPException(status_code=404, detail=f"Directory not found: {target_path}")
    if not target.is_dir():
        raise HTTPException(status_code=400, detail=f"Path is not a directory: {target_path}")

    return target


@motioncor_router.post("/files/upload", response_model=List[UploadedFileInfo])
async def upload_files(
    path: str = Form(..., description="Target folder: /magellon/uploads or /magellon/templates."),
    files: List[UploadFile] = File(..., description="One or more files to upload."),
    overwrite: bool = Form(
        False,
        description="When False (default), existing files cause 409. "
                    "When True, existing files are overwritten in place.",
    ),
    user_id: UUID = Depends(get_current_user_id),
) -> List[UploadedFileInfo]:
    """Stream uploaded files into a shared folder of Magellon's own storage.

    Used by the React file picker's drop zone so an operator can drag
    a local file onto the picker dialog and have it land in the
    currently-browsed directory. The listing in the dialog refreshes
    after the upload returns.

    **Requires:** Authentication.
    **Security notes:**

    * Target must be ``/magellon/uploads`` or ``/magellon/templates`` (or
      below); ``/gpfs`` is read-only research data and anything else is
      refused (path traversal, absolute paths to ``/etc``, etc).
    * Filenames are stripped of any directory components — the upload
      is always written as a leaf file in the resolved target directory.
    * Existing files cause a 409 by default; pass ``overwrite=true``
      explicitly to replace.
    """
    target = _resolve_upload_dir(path)

    logger.warning(
        "SECURITY: User %s uploading %d file(s) to %s", user_id, len(files), target,
    )

    out: List[UploadedFileInfo] = []
    for upload in files:
        if not upload.filename:
            raise HTTPException(status_code=400, detail="Upload missing filename.")
        # Strip any parent-dir components in the client's filename.
        # Multi-file drops on Windows can send "subdir\file.mrc"; we
        # treat that as just "file.mrc" since we don't yet support
        # creating subdirectories on upload.
        base_name = Path(upload.filename).name
        if not base_name:
            raise HTTPException(status_code=400, detail=f"Invalid filename: {upload.filename}")
        dest = target / base_name
        # Re-check after join — defense in depth against odd filenames
        # that could resolve elsewhere.
        try:
            dest.resolve().relative_to(target)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Refusing to write outside target: {base_name!r}")

        existed = dest.exists()
        if existed and not overwrite:
            raise HTTPException(
                status_code=409,
                detail=f"File already exists: {base_name}. Pass overwrite=true to replace.",
            )

        # Stream in 1 MB chunks so a large MRC doesn't load fully into RAM.
        size = 0
        try:
            with open(dest, "wb") as out_fh:
                while True:
                    chunk = await upload.read(1024 * 1024)
                    if not chunk:
                        break
                    out_fh.write(chunk)
                    size += len(chunk)
        except Exception as exc:
            # On partial write, remove the half-written file so we
            # don't leave corrupted state for the operator to puzzle over.
            dest.unlink(missing_ok=True)
            logger.exception("upload failed for %s", base_name)
            raise HTTPException(status_code=500, detail=f"Upload failed: {exc}")

        # Return the /magellon/... wire form so the React side can use it
        # directly as a plugin task input (plugins mount MAGELLON_HOME_DIR
        # at /magellon) — same convention as the browse endpoint.
        from core.paths import to_magellon_wire_path
        mime, _ = mimetypes.guess_type(dest.name)
        out.append(UploadedFileInfo(
            name=dest.name,
            path=to_magellon_wire_path(dest),
            size=size,
            mime_type=mime,
            overwritten=existed,
        ))

    return out


async def _save_test_upload(upload: UploadFile, task_id) -> Path:
    """Stream a single-file test upload into /jobs/{task_id}/input/."""
    folder = Path(MAGELLON_JOBS_DIR) / str(task_id) / "input"
    folder.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename((upload.filename or "upload").replace("\\", "/")))
    path = folder / (name or "upload")
    with open(path, "wb") as f:
        while chunk := await upload.read(16 * 1024 * 1024):
            f.write(chunk)
    return path


_TEST_OUTPUT_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                      ".txt": "text/plain", ".mrc": "application/octet-stream"}


@motioncor_router.get("/test-output/{task_id}/{filename}/preview.png")
async def test_output_preview(task_id: str, filename: str, user_id: UUID = Depends(get_current_user_id)):
    """A test task's MRC output as a PNG picture of its first slice."""
    from services.mrc_preview import mrc_slice_png
    try:
        uuid.UUID(task_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid task id")
    if "/" in filename or "\\" in filename or not filename.lower().endswith((".mrc", ".mrcs")):
        raise HTTPException(status_code=403, detail="Only MRC outputs have a preview")
    path = os.path.join(MAGELLON_JOBS_DIR, task_id, filename)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="File not found (outputs are removed by the nightly clean-up)")
    return StreamingResponse(io.BytesIO(mrc_slice_png(path)), media_type="image/png")


@motioncor_router.get("/test-output/{task_id}/{filename}")
async def test_output_file(task_id: str, filename: str, user_id: UUID = Depends(get_current_user_id)):
    """A single-file test task's output (plots, power spectrum, text, MRC),
    from its scratch folder /jobs/{task_id}/, so the page can show it."""
    try:
        uuid.UUID(task_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid task id")
    ext = os.path.splitext(filename)[1].lower()
    if ext not in _TEST_OUTPUT_TYPES or "/" in filename or "\\" in filename:
        raise HTTPException(status_code=403, detail="This file type can't be downloaded")
    path = os.path.join(MAGELLON_JOBS_DIR, task_id, filename)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="File not found (outputs are removed by the nightly clean-up)")
    return FileResponse(path=path, filename=filename, media_type=_TEST_OUTPUT_TYPES[ext])


@motioncor_router.post("/test-motioncor")
async def test_motioncor(
        image_file: UploadFile = File(...),
        gain_file: UploadFile = File(...),
        defects_path: Optional[str] = Form(None),
        defects_file: Optional[UploadFile] = File(None),
        data: str = Form(...),  # JSON string
        session_name: str = Form("testing"),
        user_id: UUID = Depends(get_current_user_id)
):
    """
    Test motioncor task with uploaded image, gain, and config data.

    Sends task to motioncor test queue for processing.
    Returns immediately with task_id for WebSocket subscription.

    **Requires:** Authentication
    **Returns:** {status, task_id} - Client uses task_id to connect to WebSocket for updates
    """
    from services.motioncor_test_service import MotioncorTestTaskManager

    logger.warning(f"SECURITY: User {user_id} triggering test motioncor for session: {session_name}")

    task_id = uuid.uuid4()

    try:
        # Parse JSON parameters
        params: dict = json.loads(data)
        # Uploads go in the task's own scratch folder under /jobs (research
        # storage is read-only); the nightly clean-up removes it later.
        image_path = await _save_test_upload(image_file, task_id)
        gain_path = await _save_test_upload(gain_file, task_id)
        if defects_file is not None and defects_file.filename:
            defects_path = str(await _save_test_upload(defects_file, task_id))

        # Extract params from form data (params contains the actual form parameters directly)
        params.setdefault("magellon_project_name", "test_project")
        params.setdefault("magellon_session_name", session_name)

        # Log the incoming params for debugging
        logger.info(f"Received params: {params}")

        # Prepare motioncor settings with frontend parameters
        # Map frontend parameter names to backend parameter names
        motioncor_settings = {}

        param_mappings = {
            'FmDose': (float, 'FmDose'),
            'PixSize': (float, 'PixSize'),
            'kV': (float, 'kV'),
            'Patchrows': (int, 'PatchesX'),  # Frontend sends Patchrows -> backend uses PatchesX
            'Patchcols': (int, 'PatchesY'),  # Frontend sends Patchcols -> backend uses PatchesY
            'PatchesX': (int, 'PatchesX'),   # Also support direct PatchesX
            'PatchesY': (int, 'PatchesY'),   # Also support direct PatchesY
            'Group': (int, 'Group'),
            'FtBin': (float, 'FtBin'),
            'Iter': (int, 'Iter'),
            'Tol': (float, 'Tol'),
            'FlipGain': (int, 'FlipGain'),
            'RotGain': (int, 'RotGain'),
            'Bft_global': (int, 'Bft_global'),
            'Bft_local': (int, 'Bft_local')
        }

        for frontend_param, (param_type, backend_param) in param_mappings.items():
            if frontend_param in params and params[frontend_param] is not None:
                try:
                    motioncor_settings[backend_param] = param_type(params[frontend_param])
                except (ValueError, TypeError):
                    logger.warning(f"Invalid value for {frontend_param}: {params[frontend_param]}, skipping")

        logger.info(f"Built motioncor_settings: {motioncor_settings}")

        # Create the test task
        motioncor_task = MotioncorTestTaskManager.create_test_task(
            task_id=task_id,
            image_path=str(image_path),
            gain_path=str(gain_path),
            defects_path=defects_path,
            session_name=session_name,
            task_params=params,
            motioncor_settings=motioncor_settings
        )

        # Publish task to the test input queue
        if MotioncorTestTaskManager.publish_task_to_queue(motioncor_task):
            logger.info(f"Motioncor test task {task_id} queued successfully for user {user_id}")

            return {
                "status": "queued",
                "task_id": str(task_id),
                "message": "Task has been queued for processing. Connect to WebSocket with this task_id to receive updates.",
                "websocket_url": f"/ws/motioncor-test/{task_id}"
            }
        else:
            logger.error(f"Failed to queue motioncor test task {task_id}")
            raise HTTPException(
                status_code=500,
                detail="Failed to queue task. Please try again."
            )

    except json.JSONDecodeError as e:
        logger.error(f"Invalid JSON in test_motioncor data: {e}")
        raise HTTPException(status_code=400, detail="Invalid JSON in request data")
    except Exception as e:
        logger.error(f"Error in test_motioncor endpoint for user {user_id}: {e}")
        raise HTTPException(status_code=500, detail=f"Internal server error: {str(e)}")

@motioncor_router.get("/download-motioncor-output/{task_id}/{filename}")
async def download_motioncor_output(
    task_id: str,
    filename: str,
    user_id: UUID = Depends(get_current_user_id)
):
    """
    Download motioncor output files (_DW.mrc or _DWS.mrc file only)

    **Requires:** Authentication
    **Returns:** File download
    """
    if not user_id:
        raise HTTPException(status_code=401, detail="Not authenticated")

    logger.warning(f"SECURITY: User {user_id} downloading motioncor output: {filename}")

    try:
        # Construct the file path - files are stored in /jobs/{task_id}/
        file_path = os.path.join(MAGELLON_JOBS_DIR, task_id, filename)

        # Security: Ensure the file path is within the jobs directory
        file_path = os.path.abspath(file_path)
        jobs_dir = os.path.abspath(MAGELLON_JOBS_DIR)

        if not file_path.startswith(jobs_dir):
            logger.error(f"Security: Attempted to access file outside jobs directory: {file_path}")
            raise HTTPException(status_code=403, detail="Access denied")

        # Security: Only allow downloading _DW.mrc or _DWS.mrc files
        if not (filename.endswith("_DW.mrc") or filename.endswith("_DWS.mrc")):
            logger.error(f"Security: Attempted to download non-DW file: {filename}")
            raise HTTPException(status_code=403, detail="Only DW/DWS files can be downloaded")

        # Check if file exists
        if not os.path.exists(file_path):
            logger.error(f"File not found: {file_path}")
            raise HTTPException(status_code=404, detail="File not found")

        logger.info(f"Serving file for download: {file_path}")
        return FileResponse(
            path=file_path,
            filename=filename,
            media_type="application/octet-stream"
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error downloading motioncor output for user {user_id}: {e}")
        raise HTTPException(status_code=500, detail=f"Error downloading file: {str(e)}")

@motioncor_router.post("/test-ctf")
async def test_ctf(
        image_file: UploadFile = File(...),
        data: str = Form(...),  # JSON string with CTF params
        session_name: str = Form("testing"),
        user_id: UUID = Depends(get_current_user_id)
):
    """
    Test CTF estimation with an uploaded micrograph.

    Saves the file in /jobs/{task_id}/input/, publishes to ctf_test_inqueue, and
    returns task_id immediately. Client subscribes to the WebSocket
    /ws/ctf-test/{task_id} for the result.

    **Requires:** Authentication
    """
    from services.ctf_test_service import CTFTestTaskManager

    logger.warning(f"SECURITY: User {user_id} triggering test CTF for session: {session_name}")

    task_id = uuid.uuid4()

    try:
        params: dict = json.loads(data)
        image_path = await _save_test_upload(image_file, task_id)

        # CTF params from frontend: PixSize, kV, Cs, AmpContrast, SpectrumSize,
        # MinRes, MaxRes, MinDefocus, MaxDefocus, DefocusStep, Astigmatism, PhaseShift
        ctf_params = {
            "PixSize": float(params.get("PixSize", 1.0)),
            "kV": float(params.get("kV", 300.0)),
            "Cs": float(params.get("Cs", 2.7)),
            "AmpContrast": float(params.get("AmpContrast", 0.1)),
            "SpectrumSize": int(params.get("SpectrumSize", 512)),
            "MinRes": float(params.get("MinRes", 30.0)),
            "MaxRes": float(params.get("MaxRes", 5.0)),
            "MinDefocus": float(params.get("MinDefocus", 5000.0)),
            "MaxDefocus": float(params.get("MaxDefocus", 50000.0)),
            "DefocusStep": float(params.get("DefocusStep", 500.0)),
        }

        ctf_task = CTFTestTaskManager.create_test_task(
            task_id=task_id,
            image_path=str(image_path),
            session_name=session_name,
            ctf_params=ctf_params,
        )

        if CTFTestTaskManager.publish_task_to_queue(ctf_task):
            logger.info(f"CTF test task {task_id} queued for user {user_id}")
            return {
                "status": "queued",
                "task_id": str(task_id),
                "message": "CTF test task queued. Connect to WebSocket with this task_id.",
                "websocket_url": f"/ws/ctf-test/{task_id}",
            }
        else:
            raise HTTPException(status_code=500, detail="Failed to queue CTF test task.")

    except json.JSONDecodeError as e:
        raise HTTPException(status_code=400, detail=f"Invalid JSON in request data: {e}")
    except Exception as e:
        logger.error(f"Error in test_ctf endpoint: {e}")
        raise HTTPException(status_code=500, detail=f"Internal server error: {str(e)}")


@motioncor_router.websocket("/ws/ctf-test/{task_id}")
async def websocket_ctf_test(websocket: WebSocket, task_id: str):
    """
    WebSocket for real-time CTF test result delivery.

    Client connects with the task_id returned from POST /web/test-ctf.
    Authentication via ?token=<jwt> query param.
    """
    from services.ctf_test_service import (
        register_websocket_connection,
        unregister_websocket_connection,
    )
    from jose import JWTError, jwt

    await websocket.accept()

    token = websocket.query_params.get("token")
    if not token:
        await websocket.send_json({"type": "error", "error": "Unauthorized - token required"})
        await websocket.close(code=1008, reason="Unauthorized")
        return

    try:
        SECRET_KEY = os.getenv("JWT_SECRET_KEY", "your-secret-key-CHANGE-THIS-IN-PRODUCTION-min-32-chars")
        payload = jwt.decode(token, SECRET_KEY, algorithms=["HS256"])
        user_id_str = payload.get("sub")
        if not user_id_str:
            await websocket.send_json({"type": "error", "error": "Unauthorized - no user ID"})
            await websocket.close(code=1008, reason="Unauthorized")
            return
        user_id = UUID(user_id_str)
    except Exception as e:
        await websocket.send_json({"type": "error", "error": f"Unauthorized: {e}"})
        await websocket.close(code=1008, reason="Unauthorized")
        return

    connection = await register_websocket_connection(task_id, websocket)
    connection.is_connected = True
    logger.info(f"CTF WebSocket registered for task {task_id}, user {user_id}")

    await connection.send_json({
        "type": "connected",
        "task_id": task_id,
        "user_id": str(user_id),
        "message": "Connected. Waiting for CTF results...",
    })

    try:
        while True:
            try:
                data = await asyncio.wait_for(websocket.receive_json(), timeout=30)
            except asyncio.TimeoutError:
                try:
                    await connection.send_json({"type": "ping", "task_id": task_id})
                except Exception:
                    break
            except Exception:
                break
    except WebSocketDisconnect:
        pass
    finally:
        await unregister_websocket_connection(task_id, connection)
        logger.info(f"CTF WebSocket disconnected for task {task_id}")


def create_task(session_name="24mar28a", file_name="20241203_54449_integrated_movie",gain_path = "/gpfs/20241202_53597_gain_multi_ref.tif"):
    """
    Creates a motioncor task with specified session name and file name

    Args:
        session_name (str): Name of the session, defaults to "24mar28a"
        file_name (str): Base name of the file, defaults to "20241203_54449_integrated_movie"

    Returns:
        MotioncorTask: Created task object or False if error occurs
    """

    try:
        # Construct the full image path
        image_path = f"/gpfs/{file_name}.mrc.tif"

        # Use the consolidated create_motioncor_task function
        motioncor_task = create_motioncor_task(
            image_path=image_path,
            gain_path=gain_path,
            session_name=session_name,
            task_id=str(uuid.uuid4()),  # Generate new UUID for task
            job_id=uuid.uuid4()  # Generate new UUID for job
        )

        return motioncor_task

    except Exception as e:
        logger.error(f"Error publishing message: {e}")
        return False


@motioncor_router.websocket("/ws/motioncor-test/{task_id}")
async def websocket_motioncor_test(websocket: WebSocket, task_id: str):
    """
    WebSocket endpoint for real-time motioncor test task updates.

    Clients connect to this endpoint using the task_id returned from /test-motioncor.
    Receives status updates and final results as they become available.

    **Requires:** Authentication token via query parameter
    **Usage:**
        - Connect to: ws://host/ws/motioncor-test/{task_id}?token=<your_jwt_token>
        - Receive messages with: type (status_update/result/error), status, and data
    """
    from services.motioncor_test_service import (
        register_websocket_connection,
        unregister_websocket_connection
    )
    from jose import JWTError, jwt
    from uuid import UUID

    logger.info(f"WebSocket connection attempt for task {task_id}")

    # CRITICAL: Accept the WebSocket connection IMMEDIATELY
    # This must happen before any other WebSocket operations
    try:
        await websocket.accept()
        logger.debug(f"WebSocket accepted for task {task_id}")
    except Exception as e:
        logger.error(f"Failed to accept WebSocket for task {task_id}: {e}")
        return

    # NOW authenticate after accepting
    user_id = None

    # Get token from query parameters
    token = websocket.query_params.get("token")

    logger.debug(f"Token present: {bool(token)}")

    # If we have a token, validate it
    if token:
        try:
            # Manually decode JWT token to avoid HTTPException
            SECRET_KEY = os.getenv("JWT_SECRET_KEY", "your-secret-key-CHANGE-THIS-IN-PRODUCTION-min-32-chars")
            ALGORITHM = "HS256"

            logger.debug(f"Decoding JWT token for task {task_id}")
            payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
            user_id_str = payload.get("sub")

            if not user_id_str:
                logger.warning(f"WebSocket auth failed for task {task_id}: No user ID in token")
                await websocket.send_json({
                    "type": "error",
                    "error": "Unauthorized - no user ID in token"
                })
                await websocket.close(code=1008, reason="Unauthorized - no user ID")
                return

            # Convert to UUID
            try:
                user_id = UUID(user_id_str)
                logger.info(f"User {user_id} authenticated for WebSocket task {task_id}")
            except (ValueError, TypeError):
                logger.warning(f"WebSocket auth failed for task {task_id}: Invalid user ID format")
                await websocket.send_json({
                    "type": "error",
                    "error": "Unauthorized - invalid user format"
                })
                await websocket.close(code=1008, reason="Unauthorized - invalid user format")
                return

        except jwt.ExpiredSignatureError:
            logger.warning(f"WebSocket auth failed for task {task_id}: Token expired")
            await websocket.send_json({
                "type": "error",
                "error": "Unauthorized - token expired"
            })
            await websocket.close(code=1008, reason="Unauthorized - token expired")
            return
        except JWTError as e:
            logger.warning(f"WebSocket auth failed for task {task_id}: {e}")
            await websocket.send_json({
                "type": "error",
                "error": f"Unauthorized - invalid token: {str(e)}"
            })
            await websocket.close(code=1008, reason="Unauthorized - invalid token")
            return
        except Exception as e:
            logger.warning(f"WebSocket auth error for task {task_id}: {e}")
            await websocket.send_json({
                "type": "error",
                "error": f"Unauthorized - auth error: {str(e)}"
            })
            await websocket.close(code=1008, reason="Unauthorized")
            return
    else:
        # No token provided, reject connection
        logger.warning(f"WebSocket connection attempted without token for task {task_id}")
        await websocket.send_json({
            "type": "error",
            "error": "Unauthorized - token required"
        })
        await websocket.close(code=1008, reason="Unauthorized - token required")
        return

    # Register the WebSocket connection after authentication
    try:
        connection = await register_websocket_connection(task_id, websocket)
        # Mark the connection as accepted since we already called websocket.accept() above
        connection.is_connected = True
        logger.info(f"WebSocket registered for task {task_id}, user {user_id}")
    except Exception as e:
        logger.error(f"Failed to register WebSocket for task {task_id}: {e}")
        try:
            await websocket.send_json({
                "type": "error",
                "error": f"Failed to register connection: {str(e)}"
            })
            await websocket.close(code=1011, reason="Internal error")
        except:
            pass
        return

    # Send initial connection message
    try:
        await connection.send_json({
            "type": "connected",
            "task_id": task_id,
            "user_id": str(user_id),
            "message": "Connected to task updates. Waiting for task results..."
        })
        logger.debug(f"Sent connected message for task {task_id}")
    except Exception as e:
        logger.error(f"Failed to send initial message for task {task_id}: {e}")

    try:
        # Keep connection alive and listen for client messages
        while True:
            # Wait for any message from client (mainly for keep-alive)
            try:
                data = await asyncio.wait_for(websocket.receive_json(), timeout=30)
                logger.debug(f"Received message from client for task {task_id}: {data}")
            except asyncio.TimeoutError:
                # Send keep-alive ping
                try:
                    await connection.send_json({
                        "type": "ping",
                        "task_id": task_id,
                        "message": "Connection alive"
                    })
                except Exception as e:
                    logger.debug(f"Error sending ping for task {task_id}: {e}")
            except json.JSONDecodeError:
                # Client sent invalid JSON, but keep connection open
                logger.warning(f"Invalid JSON received from client for task {task_id}")

    except WebSocketDisconnect:
        logger.info(f"Client disconnected from WebSocket for task {task_id}")
        try:
            await unregister_websocket_connection(task_id, connection)
        except Exception as e:
            logger.error(f"Error unregistering connection for task {task_id}: {e}")
    except Exception as e:
        logger.error(f"Error in WebSocket connection for task {task_id}: {e}")
        try:
            await unregister_websocket_connection(task_id, connection)
        except:
            pass
