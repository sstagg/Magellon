"""A session's gain reference as MRC, converted once and kept with the session.

MotionCor reads MRC gains. Before, each movie's task converted the TIFF/.gain
again in its own scratch folder (about 0.5 GB of disk traffic per movie for a
K3 super-resolution gain). The import now converts it once into
<home>/<session>/gains/<name>.mrc and every task uses that file; the MotionCor
plugin skips conversion for MRC gains.

The conversion matches the plugin's (float32, same orientation).
"""
import logging
import os
import shutil
import uuid

import mrcfile
import numpy as np

from config import MAGELLON_HOME_DIR, GAINS_SUB_URL

logger = logging.getLogger(__name__)


def gain_as_mrc(gain_path: str, session_name: str) -> str:
    """The MRC copy of this gain in the session's gains folder (made if
    missing or older than the original). Returns the original path when it is
    MRC already, or when converting fails (the plugin can still convert it)."""
    if not gain_path or not os.path.isfile(gain_path):
        return gain_path
    if gain_path.lower().endswith(".mrc") and _is_mrc(gain_path):
        return gain_path
    folder = os.path.join(MAGELLON_HOME_DIR, session_name, GAINS_SUB_URL.strip("/\\"))
    target = os.path.join(folder, os.path.splitext(os.path.basename(gain_path))[0] + ".mrc")
    try:
        if _is_mrc(target) and os.path.getmtime(target) >= os.path.getmtime(gain_path):
            return target
        os.makedirs(folder, exist_ok=True)
        partial = f"{target}.{uuid.uuid4().hex}.part"   # renamed when complete: no task reads half a file
        if _is_mrc(gain_path):          # an MRC with another extension (some .gain files)
            shutil.copy2(gain_path, partial)
        else:
            import tifffile
            data = tifffile.imread(gain_path).astype(np.float32)
            with mrcfile.new(partial, overwrite=True) as mrc:
                mrc.set_data(data)
        os.replace(partial, target)
        logger.info("Gain %s converted once to %s", gain_path, target)
        return target
    except Exception:   # noqa: BLE001 - the plugin converts it per movie as before
        logger.exception("Could not convert the gain %s; MotionCor will convert it per movie", gain_path)
        try:
            os.remove(partial)
        except (OSError, UnboundLocalError):
            pass
        return gain_path


def _is_mrc(path: str) -> bool:
    """A real MRC file: the format's "MAP " marker at byte 208. (mrcfile's
    permissive mode also opens TIFFs, so it can't be used to tell them apart.)"""
    try:
        with open(path, "rb") as f:
            f.seek(208)
            return f.read(4) == b"MAP "
    except OSError:
        return False
