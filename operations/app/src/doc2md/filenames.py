"""Shared filename normalization for private and published attachments."""

from __future__ import annotations

import re
from pathlib import Path


def safe_filename(value: str) -> str:
    name = Path(value).name.strip().replace("\x00", "")
    name = re.sub(r"[^A-Za-z0-9._()\-\u4e00-\u9fff]+", "-", name)
    return name.strip(".-")[:120] or "attachment.bin"
