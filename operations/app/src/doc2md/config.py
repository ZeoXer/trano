"""Repository-owned configuration for the agent-operated journal workflow."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


DEFAULT_EXTENSIONS = frozenset({".pdf", ".pptx", ".docx", ".xlsx", ".csv"})
SUPPORTED_BINARY_STORAGE = frozenset({"git_blob"})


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
    target_branch: str = "master"
    branch_prefix: str = "docs/operation-log"
    allowed_extensions: frozenset[str] = field(default_factory=lambda: DEFAULT_EXTENSIONS)
    retain_originals: bool = True
    binary_storage: str = "git_blob"

    @classmethod
    def from_repo(cls, start: Path | None = None) -> "Settings":
        root = find_repo_root(start)
        config_root = root / "operations" / "config"
        workflow = _read_json(config_root / "workflow.json")
        upload = _read_json(config_root / "upload_policy.json")
        allowed = frozenset(str(value).lower() for value in upload["allowed_extensions"])
        if not allowed or any(not value.startswith(".") for value in allowed):
            raise ValueError("allowed_extensions must contain dot-prefixed extensions")
        if workflow.get("auto_merge") is not False:
            raise ValueError("Operations Journal auto_merge must remain false")
        if workflow.get("retain_originals") is not True:
            raise ValueError("Operations Journal must retain original attachments")
        binary_storage = str(workflow.get("binary_storage", ""))
        if binary_storage not in SUPPORTED_BINARY_STORAGE:
            raise ValueError(
                "binary_storage must be one of: "
                + ", ".join(sorted(SUPPORTED_BINARY_STORAGE))
            )
        branch_prefix = str(workflow["branch_prefix"]).rstrip("/")
        if not branch_prefix.startswith("docs/"):
            raise ValueError("branch_prefix must start with docs/")
        return cls(
            repo_root=root,
            work_dir=root / "operations" / ".work",
            journal_root=str(workflow["journal_root"]).strip("/"),
            target_branch=str(workflow["target_branch"]),
            branch_prefix=branch_prefix,
            allowed_extensions=allowed,
            retain_originals=True,
            binary_storage=binary_storage,
        )
