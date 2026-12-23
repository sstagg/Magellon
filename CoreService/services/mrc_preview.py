"""MRC slices as PNG pictures for the page, so the browser never handles pixel data.

Brightness and contrast use the formula the page used (50 = unchanged):
value * brightness/50, then 128 + contrast/50 * (value - 128).
"""
import io
from typing import Dict

import mrcfile
import numpy as np
from PIL import Image


def mrc_info(path: str) -> Dict[str, int]:
    with mrcfile.mmap(path, mode="r", permissive=True) as mrc:
        shape = mrc.data.shape
    if len(shape) == 2:
        return {"total_images": 1, "height": int(shape[0]), "width": int(shape[1])}
    return {"total_images": int(shape[0]), "height": int(shape[1]), "width": int(shape[2])}


def mrc_slice_png(path: str, index: int = 0, brightness: float = 50, contrast: float = 50,
                  max_size: int = 1024) -> bytes:
    """One slice, scaled 0..255 on its own min..max, adjusted, at most max_size pixels across."""
    with mrcfile.mmap(path, mode="r", permissive=True) as mrc:
        data = mrc.data
        if data.ndim == 3:
            if not 0 <= index < data.shape[0]:
                raise IndexError(f"Slice {index} is out of range (0..{data.shape[0] - 1})")
            data = data[index]
        elif index != 0:
            raise IndexError("This file has a single image")
        pixels = np.asarray(data, dtype=np.float32)
    # Shrink first (block average), so the work below is on the small picture.
    step = max(1, int(np.ceil(max(pixels.shape) / max(16, max_size))))
    if step > 1:
        h, w = (pixels.shape[0] // step) * step, (pixels.shape[1] // step) * step
        pixels = pixels[:h, :w].reshape(h // step, step, w // step, step).mean(axis=(1, 3))
    low, high = float(np.min(pixels)), float(np.max(pixels))
    scaled = (pixels - low) / ((high - low) or 1.0) * 255.0
    scaled = scaled * (brightness / 50.0)
    scaled = 128.0 + (contrast / 50.0) * (scaled - 128.0)
    picture = Image.fromarray(np.clip(scaled, 0, 255).astype(np.uint8), mode="L")
    buffer = io.BytesIO()
    picture.save(buffer, format="PNG")
    return buffer.getvalue()
