"""Repository-owned configuration for the Trano note workflow."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


DEFAULT_EXTENSIONS = frozenset(
    {".pdf", ".pptx", ".docx", ".xlsx", ".csv", ".png", ".jpg", ".jpeg", ".gif", ".webp"}
)


def find_repo_root(start: Path | str | None = None) -> Path:
    current = Path(start or Path.cwd()).expanduser().resolve()
    if current.is_file():
        current = current.parent
    for candidate in (current, *current.parents):
        if (candidate / "operations" / "config" / "workflow.json").is_file():
            return candidate
    raise RuntimeError("Cannot find repository root containing operations/config/workflow.json")


def _read_json(path: Path) -> dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return value


@dataclass(frozen=True)
class Settings:
    repo_root: Path = Path(".")
    work_dir: Path = Path("operations/.work")
    journal_root: str = "operations/journal/documents"
    commit_prefix: str = "note"
    allowed_extensions: frozenset[str] = field(default_factory=lambda: DEFAULT_EXTENSIONS)

    @classmethod
    def from_repo(cls, start: Path | None = None) -> "Settings":
        root = find_repo_root(start)
        config_root = root / "operations" / "config"
        workflow = _read_json(config_root / "workflow.json")
        upload = _read_json(config_root / "upload_policy.json")
        allowed = frozenset(str(value).lower() for value in upload["allowed_extensions"])
        if not allowed or any(not value.startswith(".") for value in allowed):
            raise ValueError("allowed_extensions must contain dot-prefixed extensions")
        journal_root = str(workflow["journal_root"]).strip("/")
        if not journal_root or ".." in Path(journal_root).parts:
            raise ValueError("journal_root must be a relative path inside the repository")
        commit_prefix = str(workflow.get("commit_prefix", "note")).strip()
        if not commit_prefix or "\n" in commit_prefix:
            raise ValueError("commit_prefix must be a single non-empty line")
        return cls(
            repo_root=root,
            work_dir=root / "operations" / ".work",
            journal_root=journal_root,
            commit_prefix=commit_prefix,
            allowed_extensions=allowed,
        )
