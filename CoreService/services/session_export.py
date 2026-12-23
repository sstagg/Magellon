"""Session export: a folder of links plus star files, for RELION and cryoSPARC.

Layout (only the parts the user ticked are made):

    <home>/exports/<session>/<name>/
        Images/      motion-corrected, dose-weighted images, <image>_DW.mrc (links)
        Picks/       one .star of positions per image
        Particles/   per image: a .mrcs stack of cut-out particles and its .star
        MotionCorr/  each image's whole-frame shifts, MotionCor's -patch-Full.log (links)
        Atlas/       the session's atlas pictures (links)
        micrographs_ctf.star (or micrographs.star without CTF), picks.star,
        particles.star, README.txt

CTF values go in the star files only: outside Magellon nobody needs the
CTF fit images, plots and logs.

Links hold the server's real paths (Docker's /magellon and /gpfs mean nothing
outside the containers). Work happens in "<name>.part" and is renamed when done.
"""
from __future__ import annotations

import json
import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

import mrcfile
import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from config import MAGELLON_HOME_DIR
from models.sqlalchemy_models import Image, ImageJobTask, ImageMetaData, Msession

PICKING_TYPE = 5
CTF_MAX_PIXEL = 5.0      # Å: imports send coarser images to CTF no more
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")


class ExportSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_name: str
    images: bool = True
    ctf: bool = True
    picks: bool = False
    particles: bool = False              # needs picks and CTF
    box_size: int = Field(default=256, ge=32, le=1024)   # pixels of the corrected image
    invert: bool = True                  # RELION and cryoSPARC expect light particles
    atlas: bool = False
    picking_run_name: Optional[str] = None
    particle_classes: List[str] = Field(default_factory=lambda: ["1"])
    max_resolution: Optional[float] = Field(default=None, gt=0)
    magnification: Optional[int] = Field(default=None, gt=0)

    @field_validator("box_size")
    @classmethod
    def _even(cls, value: int) -> int:
        if value % 2:
            raise ValueError("The box size must be an even number")
        return value

    @property
    def wants_ctf(self) -> bool:
        return self.ctf or self.particles

    @property
    def wants_picks(self) -> bool:
        return self.picks or self.particles


class ExportCancelled(Exception):
    pass


@dataclass
class ExportImage:
    name: str
    mrc: str
    expected_pixel: Optional[float]      # Å of the raw image, from its record
    voltage: float
    cs: float
    ctf: Optional[Dict[str, float]] = None
    picks: List[Tuple[float, float, float]] = field(default_factory=list)
    picks_shape: Optional[Tuple[int, int]] = None


@dataclass
class ExportPlan:
    images: List[ExportImage]
    overview: List[Tuple[str, str]]      # (link name, file)
    skipped: Dict[str, int]
    # Images a step hasn't produced a usable result for yet: step -> image oids
    missing: Dict[str, List[Any]] = field(default_factory=dict)
    done: Dict[str, int] = field(default_factory=dict)

    def summary(self) -> Dict[str, Any]:
        return {
            "images": len(self.images),
            "with_ctf": sum(1 for i in self.images if i.ctf),
            "with_picks": sum(1 for i in self.images if i.picks),
            "particles": sum(len(i.picks) for i in self.images),
            "overview": len(self.overview),
            "skipped": self.skipped,
            "steps": {step: {"done": self.done.get(step, 0), "missing": len(ids)}
                      for step, ids in self.missing.items()},
        }


def safe_name(name: str) -> str:
    """The export folder's name, or ValueError (no paths, no hidden files)."""
    if not _NAME.fullmatch(name) or name.endswith((".part", ".")):
        raise ValueError("Use letters, numbers, dots, dashes and underscores only.")
    return name


def export_root(session_name: str, name: str) -> str:
    return os.path.join(MAGELLON_HOME_DIR, "exports", safe_name(session_name), safe_name(name))


def host_path(path: str) -> str:
    """A container path as the server (and RELION / cryoSPARC) sees it."""
    real = os.path.realpath(path)
    roots = (
        ("/magellon-live", os.getenv("MAGELLON_LIVE_HOME_PATH")),
        (os.path.realpath(MAGELLON_HOME_DIR), os.getenv("HOME_PATH")),
        ("/gpfs", os.getenv("GPFS_PATH")),
        ("/jobs", os.getenv("JOBS_PATH")),
    )
    for inside, outside in roots:
        if outside and (real == inside or real.startswith(inside + "/")):
            return outside.rstrip("/") + real[len(inside):]
    raise RuntimeError(f"No server path known for {path}")


def _json(value: Any) -> Any:
    if isinstance(value, (str, bytes)):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def ctf_values(data_json: Any) -> Optional[Dict[str, float]]:
    for item in _json(data_json) or []:
        if isinstance(item, dict) and item.get("key") == "CTF":
            value = _json(item.get("value"))
            if isinstance(value, dict) and value.get("defocus1") and value.get("defocus2"):
                return value
    return None


def raw_pixel_size(image: Image) -> Optional[float]:
    """Å per pixel of the stored image: the record holds metres, unbinned."""
    if not image.pixel_size:
        return None
    return float(image.pixel_size) * 1e10 * float(image.binning_x or 1)


def _close(a: float, b: float, tolerance: float = 0.02) -> bool:
    return abs(a - b) <= tolerance * max(abs(a), abs(b))


def read_picks(record: ImageMetaData, classes: set) -> Tuple[List[Tuple[float, float, float]], Optional[Tuple[int, int]]]:
    """Picks of the wanted classes and the [rows, cols] they were measured on."""
    picks = []
    for p in _json(record.data_json) or []:
        if not isinstance(p, dict) or (classes and str(p.get("class") or "1") not in classes):
            continue
        try:
            picks.append((float(p["x"]), float(p["y"]), float(p.get("score", p.get("confidence")) or 0)))
        except (KeyError, TypeError, ValueError):
            continue
    meta = _json(record.data)
    shape = meta.get("image_shape") if isinstance(meta, dict) else None
    ok = isinstance(shape, list) and len(shape) == 2 and all(isinstance(v, (int, float)) and v > 0 for v in shape)
    return picks, (int(shape[0]), int(shape[1])) if ok else None


def build_plan(db: Session, session: Msession, sel: ExportSelection) -> ExportPlan:
    home = os.path.join(MAGELLON_HOME_DIR, session.name)
    skipped: Dict[str, int] = {}

    def skip(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    rows = (db.query(Image)
            .filter(Image.session_id == session.oid, Image.GCRecord.is_(None))
            .order_by(Image.name).all())
    ids = {i.oid for i in rows}

    ctf: Dict[Any, Dict[str, float]] = {}
    if sel.wants_ctf or sel.max_resolution:
        q = (db.query(ImageMetaData.image_id, ImageMetaData.data_json)
             .join(Image, Image.oid == ImageMetaData.image_id)
             .filter(Image.session_id == session.oid, ImageMetaData.name == "CTF Meta Data",
                     ImageMetaData.GCRecord.is_(None))
             .order_by(ImageMetaData.created_date))
        for image_id, data in q:
            value = ctf_values(data)
            if value:
                ctf[image_id] = value          # the newest result wins

    picks: Dict[Any, ImageMetaData] = {}
    if sel.wants_picks and sel.picking_run_name:
        q = (db.query(ImageMetaData)
             .join(Image, Image.oid == ImageMetaData.image_id)
             .filter(Image.session_id == session.oid, ImageMetaData.type == PICKING_TYPE,
                     ImageMetaData.name == sel.picking_run_name, ImageMetaData.GCRecord.is_(None)))
        picks = {r.image_id: r for r in q if r.image_id in ids}

    fao = os.path.join(home, "fao")
    corrected = set(os.listdir(fao)) if os.path.isdir(fao) else set()
    images: List[ExportImage] = []
    overview: List[Tuple[str, str]] = []

    if not (sel.images or sel.wants_ctf or sel.wants_picks):
        rows = []   # atlas only: don't count or report images
    # Images that have a movie: the ones MotionCor should have corrected.
    movies = {r[0] for r in (db.query(ImageJobTask.image_id)
                             .join(Image, Image.oid == ImageJobTask.image_id)
                             .filter(Image.session_id == session.oid, ImageJobTask.frame_name.isnot(None))
                             .distinct())} if rows else set()
    missing: Dict[str, List[Any]] = {"motioncor": []}
    if sel.wants_ctf:
        missing["ctf"] = []
    if sel.wants_picks and sel.picking_run_name:
        missing["picks"] = []
    done = {step: 0 for step in missing}
    for row in rows:
        if sel.magnification and row.magnification != sel.magnification:
            continue
        mrc = os.path.join(fao, row.name, f"{row.name}_DW.mrc")
        if row.name not in corrected or not os.path.exists(mrc):
            if row.oid in movies:
                missing["motioncor"].append(row.oid)
                skip("No dose-weighted image")
            continue
        done["motioncor"] += 1
        value = ctf.get(row.oid)
        pixel = raw_pixel_size(row)
        # A CTF fitted with the wrong pixel size has the wrong defocus.
        if value and (not pixel or not _close(float(value.get("apix") or 0), pixel)):
            skip("CTF left out: measured with the wrong pixel size")
            value = None
        if "ctf" in missing:
            if value:
                done["ctf"] += 1
            elif pixel and pixel <= CTF_MAX_PIXEL:
                missing["ctf"].append(row.oid)
        if sel.max_resolution:
            res = (value or {}).get("resolution_50_percent")
            if not res or float(res) > sel.max_resolution:
                skip("CTF resolution worse than the limit, or unknown")
                continue
        if "picks" in missing:          # only the images being exported
            if row.oid in picks:
                done["picks"] += 1
            else:
                missing["picks"].append(row.oid)
        kv = float(row.acceleration_voltage or 300)
        item = ExportImage(name=row.name, mrc=mrc, expected_pixel=pixel,
                           voltage=kv / 1000 if kv > 1000 else kv,
                           cs=float(row.spherical_aberration or 2.7),
                           ctf=value if sel.wants_ctf else None)
        record = picks.get(row.oid)
        if record is not None:
            found, shape = read_picks(record, set(sel.particle_classes))
            if found and shape is None:
                skip("Picks left out: saved without the image size, so their scale is unknown")
            elif found:
                item.picks, item.picks_shape = found, shape
        images.append(item)

    if sel.atlas:
        atlases = os.path.join(home, "atlases")
        if os.path.isdir(atlases):
            overview += [(f, os.path.join(atlases, f)) for f in sorted(os.listdir(atlases))]
    return ExportPlan(images, overview, skipped, missing, done)


def _link(source: str, target: str) -> None:
    if not os.path.lexists(target):
        os.symlink(host_path(source), target)


def _loop(name: str, labels: List[str], rows: List[List[Any]]) -> str:
    def cell(v: Any) -> str:
        return f"{v:.6f}" if isinstance(v, float) else str(v)
    head = [f"data_{name}", "", "loop_"] + [f"_{label} #{i}" for i, label in enumerate(labels, 1)]
    return "\n".join(head + [" ".join(cell(v) for v in r) for r in rows]) + "\n\n"


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


SHIFTS_LOG = "-patch-full.log"      # MotionCor's whole-frame shifts per frame (MotionCor2: -patch-, 3: -Patch-)


def image_file(name: str) -> str:
    """Where an image's dose-weighted sum is in the export (star files use this path)."""
    return f"Images/{name}_DW.mrc"


def run_export(plan: ExportPlan, session_name: str, sel: ExportSelection, target: str,
               progress: Callable[[int, int], None], cancelled: Callable[[], bool]) -> Dict[str, Any]:
    part = target + ".part"
    os.makedirs(os.path.dirname(target), exist_ok=True)
    os.mkdir(part)                              # fails if one is being made already
    try:
        result = _fill(plan, session_name, sel, part, progress, cancelled)
        if os.path.lexists(target):
            raise RuntimeError("An export with this name already exists.")
        os.rename(part, target)
    except BaseException:
        shutil.rmtree(part, ignore_errors=True)  # removes links, never what they point to
        raise
    result["folder"] = host_path(target)
    from services.jobs_cleanup import EXPORT_KEEP_DAYS
    result["keep_days"] = EXPORT_KEEP_DAYS      # removed after this many days unchanged
    return result


def _fill(plan: ExportPlan, session_name: str, sel: ExportSelection, root: str,
          progress: Callable[[int, int], None], cancelled: Callable[[], bool]) -> Dict[str, Any]:
    need_images = sel.images or sel.wants_ctf or sel.wants_picks

    def folder(name: str) -> str:
        path = os.path.join(root, name)
        os.makedirs(path, exist_ok=True)
        return path

    skipped = dict(plan.skipped)
    optics: Dict[Tuple, int] = {}
    micrographs: List[List[Any]] = []
    pick_list: List[List[str]] = []
    particles = linked = 0
    jobs: List[Tuple[ExportImage, List[List[float]], int, float]] = []
    total = len(plan.images) or 1

    # Cutting out particles is most of the work, so linking is the first tenth.
    share = 10 if sel.particles else 1
    for n, im in enumerate(plan.images):
        if cancelled():
            raise ExportCancelled()
        if n % 25 == 0:
            progress(n, total * share)
        with mrcfile.open(im.mrc, header_only=True, permissive=True) as m:
            nx, ny, pixel = int(m.header.nx), int(m.header.ny), float(m.voxel_size.x)
        # The corrected image may be binned, but only by a whole factor.
        ratio = pixel / im.expected_pixel if im.expected_pixel and pixel > 0 else 0
        if not any(_close(ratio, f) for f in (0.5, 1, 2, 4)):
            key = "Image left out: its pixel size doesn't match the session"
            skipped[key] = skipped.get(key, 0) + 1
            continue

        if need_images:
            folder("Images")
            _link(im.mrc, os.path.join(root, image_file(im.name)))
            linked += 1
            # The shifts belong to the image; MotionCor's other logs mean little outside Magellon.
            directory = os.path.dirname(im.mrc)
            for f in sorted(os.listdir(directory)):
                if f.lower().endswith(SHIFTS_LOG):
                    _link(os.path.join(directory, f), os.path.join(folder("MotionCorr"), f"{im.name}-patch-Full.log"))

        if need_images and (im.ctf or not sel.wants_ctf):
            contrast = float((im.ctf or {}).get("amplitude_contrast", 0.1))
            group = optics.setdefault((round(pixel, 4), im.voltage, im.cs, contrast), len(optics) + 1)
            row: List[Any] = [image_file(im.name), group]
            if im.ctf:
                c = im.ctf                      # metres and radians -> Å and degrees
                u, v = float(c["defocus1"]) * 1e10, float(c["defocus2"]) * 1e10
                row += [u, v, abs(u - v),
                        float(c.get("angle_astigmatism") or 0) * 57.29577951,
                        float(c.get("extra_phase_shift") or 0) * 57.29577951,
                        float(c.get("confidence") or 0), float(c.get("resolution_50_percent") or 0)]
            micrographs.append(row)

        # Without CTF the image isn't in the star file, so its picks would point nowhere.
        if im.picks and im.picks_shape and (im.ctf or not sel.wants_ctf):
            rows_, cols = im.picks_shape
            sx, sy = nx / cols, ny / rows_
            if not _close(sx, sy, 0.01):
                key = "Picks left out: their image size doesn't match this image"
                skipped[key] = skipped.get(key, 0) + 1
                continue
            # Exactly one star file per image, named after it.
            inside = [[x * sx, y * sy, s] for x, y, s in im.picks if 0 <= x * sx < nx and 0 <= y * sy < ny]
            lost = len(im.picks) - len(inside)
            if lost:
                key = "Picks outside the image"
                skipped[key] = skipped.get(key, 0) + lost
            if inside:
                _write(os.path.join(folder("Picks"), f"{im.name}.star"),
                       _loop("", ["rlnCoordinateX", "rlnCoordinateY", "rlnAutopickFigureOfMerit"], inside))
                pick_list.append([image_file(im.name), f"Picks/{im.name}.star"])
                particles += len(inside)
                if sel.particles:
                    jobs.append((im, inside, group, pixel))

    for name, path in plan.overview:
        if cancelled():
            raise ExportCancelled()
        _link(path, os.path.join(folder("Atlas"), name))

    star = None
    if micrographs:
        star = "micrographs_ctf.star" if sel.wants_ctf else "micrographs.star"
        labels = ["rlnMicrographName", "rlnOpticsGroup"]
        if sel.wants_ctf:
            labels += ["rlnDefocusU", "rlnDefocusV", "rlnCtfAstigmatism", "rlnDefocusAngle",
                       "rlnPhaseShift", "rlnCtfFigureOfMerit", "rlnCtfMaxResolution"]
        groups = [[f"opticsGroup{g}", g, k[0], k[0], k[1], k[2], k[3]] for k, g in optics.items()]
        _write(os.path.join(root, star),
               _loop("optics", ["rlnOpticsGroupName", "rlnOpticsGroup", "rlnMicrographPixelSize",
                                "rlnMicrographOriginalPixelSize", "rlnVoltage", "rlnSphericalAberration",
                                "rlnAmplitudeContrast"], groups)
               + _loop("micrographs", labels, micrographs))
    if pick_list:
        _write(os.path.join(root, "picks.star"),
               _loop("coordinate_files", ["rlnMicrographName", "rlnMicrographCoordinates"], pick_list))

    stacked = _stacks(jobs, optics, sel, root, skipped, progress, cancelled) if jobs else 0

    result = {"images": linked, "stacked": stacked, "in_star": len(micrographs), "picked_images": len(pick_list),
              "particles": particles, "overview": len(plan.overview), "skipped": skipped, "star": star}
    _write(os.path.join(root, "README.txt"), _readme(session_name, sel, result, root))
    progress(total, total)
    return result


def cut_particles(mrc: str, positions: List[List[float]], box: int, invert: bool, target: str,
                  pixel: float) -> List[List[float]]:
    """Write one image's stack; returns the positions in it, in stack order.

    The particle centre lands on pixel box/2 (RELION's convention). Boxes that
    cross the image edge are dropped. Background (outside a circle of 3/4 of
    the box) becomes mean 0, standard deviation 1.
    """
    with mrcfile.mmap(mrc, permissive=True) as m:
        data = m.data if m.data.ndim == 2 else m.data[0]
        ny, nx = data.shape
        half = box // 2
        yy, xx = np.ogrid[:box, :box]
        outside = (yy - half) ** 2 + (xx - half) ** 2 > (0.375 * box) ** 2
        kept, boxes = [], []
        for pos in positions:
            x0, y0 = int(round(pos[0])) - half, int(round(pos[1])) - half
            if x0 < 0 or y0 < 0 or x0 + box > nx or y0 + box > ny:
                continue
            cut = np.array(data[y0:y0 + box, x0:x0 + box], dtype=np.float32)
            background = cut[outside]
            std = float(background.std())
            if not np.isfinite(std) or std <= 0:
                continue
            cut = (cut - background.mean()) / std
            boxes.append(-cut if invert else cut)
            kept.append(pos)
    if boxes:
        with mrcfile.new(target, overwrite=True) as out:
            out.set_data(np.stack(boxes))
            out.set_image_stack()
            out.voxel_size = pixel
    return kept


def _stacks(jobs, optics: Dict[Tuple, int], sel: ExportSelection, root: str, skipped: Dict[str, int],
            progress: Callable[[int, int], None], cancelled: Callable[[], bool]) -> int:
    folder = os.path.join(root, "Particles")
    os.makedirs(folder, exist_ok=True)

    def cut(job):
        if cancelled():
            return None
        im, positions, _, pixel = job
        return cut_particles(im.mrc, positions, sel.box_size, sel.invert,
                             os.path.join(folder, f"{im.name}.mrcs"), pixel)

    def optics_block(groups_used) -> str:
        groups = [[f"opticsGroup{g}", g, k[0], k[0], sel.box_size, 2, 0, k[1], k[2], k[3]]
                  for k, g in optics.items() if g in groups_used]
        return _loop("optics", ["rlnOpticsGroupName", "rlnOpticsGroup", "rlnMicrographOriginalPixelSize",
                                "rlnImagePixelSize", "rlnImageSize", "rlnImageDimensionality",
                                "rlnCtfDataAreCtfPremultiplied", "rlnVoltage", "rlnSphericalAberration",
                                "rlnAmplitudeContrast"], groups)

    def particles_block(rows_) -> str:
        return _loop("particles", ["rlnImageName", "rlnMicrographName", "rlnOpticsGroup", "rlnCoordinateX",
                                   "rlnCoordinateY", "rlnAutopickFigureOfMerit", "rlnDefocusU", "rlnDefocusV",
                                   "rlnDefocusAngle", "rlnPhaseShift"], rows_)

    rows: List[List[Any]] = []
    with ThreadPoolExecutor(max_workers=3) as pool:     # the web server shares these CPUs
        for n, (job, kept) in enumerate(zip(jobs, pool.map(cut, jobs))):
            if cancelled() or kept is None:
                pool.shutdown(wait=True, cancel_futures=True)
                raise ExportCancelled()
            if n % 10 == 0:
                progress(len(jobs) + 9 * n, len(jobs) * 10)
            im, positions, group, _ = job
            lost = len(positions) - len(kept)
            if lost:
                key = "Particles too close to the image edge"
                skipped[key] = skipped.get(key, 0) + lost
            c = im.ctf
            u, v = float(c["defocus1"]) * 1e10, float(c["defocus2"]) * 1e10
            angle = float(c.get("angle_astigmatism") or 0) * 57.29577951
            phase = float(c.get("extra_phase_shift") or 0) * 57.29577951
            mine = [[f"{i:06d}@Particles/{im.name}.mrcs", image_file(im.name), group,
                     x, y, score, u, v, angle, phase] for i, (x, y, score) in enumerate(kept, 1)]
            if mine:     # each stack has its own star file, next to it
                _write(os.path.join(folder, f"{im.name}.star"), optics_block({group}) + particles_block(mine))
            rows += mine
    if rows:             # and one star file with every particle
        _write(os.path.join(root, "particles.star"),
               optics_block({r[2] for r in rows}) + particles_block(rows))
    return len(rows)


def _readme(session_name: str, sel: ExportSelection, r: Dict[str, Any], root: str) -> str:
    about = {"Images": "motion-corrected, dose-weighted images, <image>_DW.mrc (links)",
             "Picks": "particle positions, in pixels of the images in Images/",
             "Particles": "per image: a stack (.mrcs) and its star file (.star), with CTF values",
             "MotionCorr": "whole-frame shifts of each image, MotionCor's -patch-Full.log (links)",
             "Atlas": "atlas pictures of the grid (links)"}
    lines = [f"Magellon export of session {session_name}",
             f"Made {datetime.utcnow():%Y-%m-%d %H:%M} UTC", "", "Folders"]
    lines += [f"  {k + '/':<13}{v}" for k, v in about.items() if os.path.isdir(os.path.join(root, k))]
    lines += ["", "Star files (paths are relative to this folder)"]
    if r["star"]:
        lines.append(f"  {r['star']:<22}{r['in_star']} images"
                     + (" with their CTF values" if sel.wants_ctf else ""))
    if r["picked_images"]:
        lines.append(f"  {'picks.star':<22}{r['particles']} particles on {r['picked_images']} images")
    if r["stacked"]:
        lines.append(f"  {'particles.star':<22}{r['stacked']} cut-out particles, box {sel.box_size} px")
    lines += ["", "Settings", f"  Particle picks: {sel.picking_run_name or '-'}",
              f"  CTF resolution limit: {sel.max_resolution or '-'}",
              f"  Magnification: {sel.magnification or 'all'}", "", "Left out"]
    lines += [f"  {n}  {why}" for why, n in r["skipped"].items()] or ["  nothing"]
    lines += ["", "The links point to files on this server's storage. They stop working if the",
              "session is deleted from Magellon."]
    return "\n".join(lines) + "\n"
