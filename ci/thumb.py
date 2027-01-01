#!/usr/bin/env python3
"""Color JPEG thumbnails, at most 240 px wide."""
from __future__ import annotations

from pathlib import Path

from PIL import Image

MAX_WIDTH = 240


def write_thumb(src: Path, dest_jpg: Path) -> Path:
    with Image.open(src) as image:
        image = image.convert("RGB")
        if image.width > MAX_WIDTH:
            height = max(1, round(image.height * MAX_WIDTH / image.width))
            image = image.resize((MAX_WIDTH, height))
        dest_jpg.parent.mkdir(parents=True, exist_ok=True)
        image.save(dest_jpg, "JPEG", quality=70, optimize=True)
    return dest_jpg
