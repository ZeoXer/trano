"""Document category taxonomy shared by the prompt and output schema."""

from __future__ import annotations

import json
import re
from enum import StrEnum

from .config import find_repo_root


_CATEGORY_FILE = find_repo_root(__file__) / "operations" / "config" / "categories.json"
CATEGORY_DEFINITIONS: tuple[dict[str, str], ...] = tuple(
    json.loads(_CATEGORY_FILE.read_text(encoding="utf-8"))
)


def _validate_categories() -> None:
    values = [item.get("value", "") for item in CATEGORY_DEFINITIONS]
    if not values or len(values) != len(set(values)):
        raise RuntimeError("Document categories must be non-empty and unique")
    if any(not re.fullmatch(r"[a-z][a-z0-9-]*", value) for value in values):
        raise RuntimeError("Document category values must use lowercase kebab-case")
    if any(not item.get("description", "").strip() for item in CATEGORY_DEFINITIONS):
        raise RuntimeError("Every document category must have a description")
    if any(not item.get("label", "").strip() for item in CATEGORY_DEFINITIONS):
        raise RuntimeError("Every document category must have a display label")


_validate_categories()

DocumentCategory = StrEnum(
    "DocumentCategory",
    {item["value"].upper().replace("-", "_"): item["value"] for item in CATEGORY_DEFINITIONS},
    module=__name__,
)
