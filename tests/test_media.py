"""jpeg_copy on large images. All images are synthetic."""

from io import BytesIO

import pytest
from PIL import Image, ImageOps

from shilpsaathi import media


def encoded(fmt, size, mode="RGB"):
    output = BytesIO()
    Image.new(mode, size).save(output, fmt)
    return output.getvalue()


@pytest.mark.parametrize("fmt,mode", [("JPEG", "RGB"), ("PNG", "RGBA")])
def test_a_large_image_is_reduced_before_it_is_oriented_or_converted(monkeypatch, fmt, mode):
    seen = []
    transpose = ImageOps.exif_transpose

    def record(image, **kwargs):
        seen.append(image.size)
        return transpose(image, **kwargs)

    monkeypatch.setattr(ImageOps, "exif_transpose", record)

    copy = media.jpeg_copy(encoded(fmt, (3000, 2000), mode), 300)

    assert Image.open(BytesIO(copy)).size == (300, 200)
    assert seen and max(seen[0]) <= 300


def test_an_image_over_the_pixel_limit_is_refused(monkeypatch):
    monkeypatch.setattr(media, "MAX_PIXELS", 100 * 100)

    assert media.jpeg_copy(encoded("PNG", (100, 100)), 50) is not None
    assert media.jpeg_copy(encoded("PNG", (101, 100)), 50) is None
