"""Make public copies of approved photos with Pillow."""

import hashlib
from pathlib import Path

from shilpsaathi.media import jpeg_copy


def public_jpeg(root: Path, digest: str) -> bytes | None:
    """Read the approved bytes and encode only the oriented, resized pixels."""
    for extension in ("jpg", "png", "webp", "heic"):
        try:
            data = (root / f"{digest}.{extension}").read_bytes()
        except OSError:
            continue
        if hashlib.sha256(data).hexdigest() != digest:
            continue
        return jpeg_copy(data, 1600)
    return None
