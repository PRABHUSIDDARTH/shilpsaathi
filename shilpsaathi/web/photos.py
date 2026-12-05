"""Make public copies of approved photos with Pillow."""

import hashlib
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

register_heif_opener(thumbnails=False)


def public_jpeg(root: Path, digest: str) -> bytes | None:
    """Read the approved bytes and encode only the oriented, resized pixels."""
    for extension in ("jpg", "png", "webp", "heic"):
        try:
            data = (root / f"{digest}.{extension}").read_bytes()
        except OSError:
            continue
        if hashlib.sha256(data).hexdigest() != digest:
            continue
        try:
            with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP", "HEIF")) as image:
                oriented = ImageOps.exif_transpose(image)
                oriented.thumbnail((1600, 1600))
                pixels = oriented.convert("RGB")
                pixels.info.clear()
                output = BytesIO()
                pixels.save(output, "JPEG")
                return output.getvalue()
        except (OSError, ValueError, SyntaxError, RuntimeError, EOFError, Image.DecompressionBombError):
            return None
    return None
