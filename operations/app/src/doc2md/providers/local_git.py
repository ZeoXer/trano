"""Commit a note bundle to the local checkout. Nothing is pushed."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Iterator

from ..models import PublishFile, PublishResult

if sys.platform == "win32":
    import msvcrt

    def _lock_exclusive(handle: IO[str]) -> None:
        """Wait for the lock; Windows releases it when the handle is closed."""
        handle.seek(0)
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except PermissionError:
                time.sleep(0.1)

else:
    from fcntl import LOCK_EX, flock

    def _lock_exclusive(handle: IO[str]) -> None:
        flock(handle.fileno(), LOCK_EX)


class LocalGitPublisher:
    """Write one bundle under the journal root and commit only those paths.

    Other staged, unstaged, or untracked work in the checkout is left exactly as
    it was: the commit uses an explicit pathspec, so unrelated staged changes stay
    staged and out of the note commit. Pushing is left to the user.
    """

    def __init__(self, *, repo_root: Path, allowed_root: str):
        self.repo_root = repo_root.expanduser().resolve()
        self.allowed_root = allowed_root.strip("/")

    def publish(self, *, message: str, files: list[PublishFile]) -> PublishResult:
        if not files:
            raise RuntimeError("No files to publish")
        if "\n" in message.strip():
            raise ValueError("Commit subject must be a single line")
        with self._lock():
            return self._publish_locked(message=message.strip(), files=files)

    def _publish_locked(self, *, message: str, files: list[PublishFile]) -> PublishResult:
        top = Path(self._git("rev-parse", "--show-toplevel").strip()).resolve()
        if top != self.repo_root:
            raise RuntimeError(f"{self.repo_root} is not the root of its Git checkout")
        destinations = [self._safe_destination(item.path) for item in files]
        bundle_dirs = {destination.parent for destination in destinations}
        bundle_root = min(bundle_dirs, key=lambda path: len(path.parts))
        if bundle_root.exists():
            raise RuntimeError(f"Note directory already exists: {bundle_root.relative_to(self.repo_root)}")

        written: list[str] = []
        try:
            for item, destination in zip(files, destinations, strict=True):
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(item.content)
                written.append(destination.relative_to(self.repo_root).as_posix())
            self._git("add", "--", *written)
            self._git("commit", "-m", message, "--", *written)
        except Exception:
            # Leave the checkout as it was: unstage and remove only this bundle.
            if written:
                self._run(["git", "reset", "-q", "--", *written], check=False)
            shutil.rmtree(bundle_root, ignore_errors=True)
            raise
        branch = self._git("rev-parse", "--abbrev-ref", "HEAD").strip()
        commit_sha = self._git("rev-parse", "HEAD").strip()
        index = next((path for path in written if path.endswith("/index.md")), written[0])
        return PublishResult(branch=branch, commit_sha=commit_sha, document_path=index)

    @contextmanager
    def _lock(self) -> Iterator[None]:
        common = Path(self._git("rev-parse", "--git-common-dir").strip())
        if not common.is_absolute():
            common = self.repo_root / common
        with (common.resolve() / "trano.lock").open("a+", encoding="utf-8") as handle:
            _lock_exclusive(handle)
            yield

    def _safe_destination(self, value: str) -> Path:
        relative = Path(value)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError(f"Unsafe publish path: {value}")
        normalized = relative.as_posix().lstrip("/")
        if not normalized.startswith(self.allowed_root + "/"):
            raise ValueError(f"Note output is outside {self.allowed_root}: {value}")
        destination = (self.repo_root / relative).resolve()
        if self.repo_root not in destination.parents:
            raise ValueError(f"Unsafe publish path: {value}")
        return destination

    def _git(self, *args: str) -> str:
        return self._run(["git", *args]).stdout

    def _run(self, command: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                command,
                cwd=self.repo_root,
                check=check,
                text=True,
                encoding="utf-8",
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except subprocess.CalledProcessError as error:
            detail = (error.stderr or error.stdout or "").strip()
            raise RuntimeError(f"{' '.join(command[:2])} failed: {detail}") from error
