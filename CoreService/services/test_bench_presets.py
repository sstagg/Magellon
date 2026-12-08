"""Starting values for the plugin test bench (Plugins page), and the pixel
size of a test image or template, so the page never carries scientific data.

Pixel size, in order: the image's record in Magellon (pixel size x binning,
as the CTF and picking steps use it); a known test file; the MRC header,
unless it holds a placeholder (0 or 1, as these templates' headers do).
"""
import os
import re
from typing import Dict, List, Optional

import mrcfile

_TEMPLATE_PICKER_DEFAULTS = {
    "diameter_angstrom": 220,
    "invert_templates": True,
    "bin_factor": 4,
    "lowpass_resolution": 12.0,
    "threshold": 0.35,
}
# The plugin's ids as they reach the page (names vary with how it was installed).
_TEMPLATE_PICKER_IDS = {"pp/template-picker", "particle_picking/template picker", "particle_picking/template-picker",
                        "particle_picking/template picker - particle picking"}

# Test files whose headers don't say (from the plugins' own sandbox READMEs).
_KNOWN_IMAGES = [(re.compile(r"24may23b", re.I), 1.230), (re.compile(r"25may06y", re.I), 0.830)]
_KNOWN_TEMPLATES = [(re.compile(r"origTemplate", re.I), 2.646)]


def _plugin_key(plugin_id: str) -> str:
    return re.sub(r"\s+", " ", (plugin_id or "").lower()).strip().replace("—", "-")


def defaults_for(plugin_id: str) -> Dict:
    return dict(_TEMPLATE_PICKER_DEFAULTS) if _plugin_key(plugin_id) in _TEMPLATE_PICKER_IDS else {}


def _header_pixel_size(path: str) -> Optional[float]:
    try:
        with mrcfile.open(path, header_only=True, permissive=True) as mrc:
            size = float(mrc.voxel_size.x)
    except (OSError, ValueError):
        return None
    return round(size, 4) if size > 0 and abs(size - 1.0) > 1e-6 else None


def _record_pixel_size(name: str) -> Optional[float]:
    from database import session_local
    from models.sqlalchemy_models import Image
    from services.session_export import raw_pixel_size
    with session_local() as db:
        image = db.query(Image).filter(Image.name == name, Image.GCRecord.is_(None)).first()
        return round(raw_pixel_size(image), 4) if image is not None and raw_pixel_size(image) else None


def image_pixel_size(path: str) -> Optional[float]:
    name = os.path.splitext(os.path.basename(path))[0]
    found = _record_pixel_size(name)
    if found:
        return found
    for pattern, size in _KNOWN_IMAGES:
        if pattern.search(name):
            return size
    return _header_pixel_size(path)


def template_pixel_size(paths: List[str]) -> Optional[float]:
    """One size for all the templates, or None when they disagree or aren't known."""
    sizes = set()
    for path in paths:
        name = os.path.basename(path)
        size = next((s for pattern, s in _KNOWN_TEMPLATES if pattern.search(name)), None) or _header_pixel_size(path)
        if size is None:
            return None
        sizes.add(size)
    return sizes.pop() if len(sizes) == 1 else None
