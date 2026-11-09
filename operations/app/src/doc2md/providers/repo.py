"""Publish a document through the repository's existing Git and glab identity."""

from __future__ import annotations

import json
import re
import subprocess
import time
import warnings
from contextlib import contextmanager
from copy import copy
from fcntl import LOCK_EX, flock
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Iterator, TextIO

from ..models import PublishFile, PublishResult


class RepoPublisher:
    _LFS_POINTER_HEADER = b"version https://git-lfs.github.com/spec/v1\n"
    _BINARY_SUFFIXES = (
        ".pdf",
        ".pptx",
        ".docx",
        ".xlsx",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".bmp",
        ".tiff",
        ".ico",
        ".emf",
        ".wmf",
    )

    def __init__(
        self,
        *,
        repo_root: Path,
        target_branch: str,
        allowed_root: str,
        binary_storage: str = "git_blob",
    ):
        self.repo_root = repo_root.expanduser().resolve()
        self.target_branch = target_branch
        self.allowed_root = allowed_root.strip("/")
        if binary_storage != "git_blob":
            raise ValueError("RepoPublisher currently supports only binary_storage=git_blob")
        self.binary_storage = binary_storage

    def publish(
        self,
        *,
        job_id: str,
        title: str,
        description: str,
        files: list[PublishFile],
        branch_prefix: str = "docs/operation-log",
    ) -> PublishResult:
        with self._publish_lock():
            return self._publish_locked(
                job_id=job_id,
                title=title,
                description=description,
                files=files,
                branch_prefix=branch_prefix,
            )

    def _publish_locked(
        self,
        *,
        job_id: str,
        title: str,
        description: str,
        files: list[PublishFile],
        branch_prefix: str,
    ) -> PublishResult:
        branch_prefix = branch_prefix.rstrip("/")
        if not branch_prefix.startswith("docs/"):
            raise ValueError("Document publishing branches must use the docs/ prefix")
        if not files:
            raise RuntimeError("No files to publish")
        branch = f"{branch_prefix}-{job_id}"
        for item in files:
            self._safe_destination(item.path)

        existing = self._find_merge_request(branch)
        remote_sha = self._remote_branch_sha(branch)
        if existing:
            if not remote_sha:
                raise RuntimeError("Merge Request exists but its source branch is missing")
            return PublishResult(
                branch=branch, commit_sha=remote_sha, merge_request_url=existing
            )
        if remote_sha:
            return self._resume_merge_request(
                branch=branch, commit_sha=remote_sha, title=title,
                description=description, files=files,
            )

        with self._publication_worktree() as publisher:
            written: list[str] = []
            for item in files:
                destination = publisher._safe_destination(item.path)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(item.content)
                written.append(destination.relative_to(publisher.repo_root).as_posix())
            publisher._git("add", "--", *written)
            publisher._assert_plain_git_blobs(written)
            publisher._git("commit", "-m", f"docs(slack): {title.removeprefix('docs: ').strip()}")
            commit_sha = publisher._git("rev-parse", "HEAD").strip()
            merge_request_url = publisher._push_merge_request(
                branch=branch, title=title, description=description
            )
        return PublishResult(
            branch=branch,
            commit_sha=commit_sha,
            merge_request_url=merge_request_url,
        )

    def _remote_branch_sha(self, branch: str) -> str | None:
        ref = f"refs/heads/{branch}"
        for attempt in range(3):
            result = self._run(["git", "ls-remote", "origin", ref], check=False)
            output = result.stdout.strip()
            diagnostics = result.stderr or ""
            match = re.fullmatch(r"([0-9a-f]{40}|[0-9a-f]{64})\s+" + re.escape(ref), output)
            error = re.search(r"fatal:|error:|GnuTLS|TLS|SSL", diagnostics, re.IGNORECASE)
            if result.returncode == 0 and not error:
                if match:
                    return match.group(1)
                if not output:
                    return None
            if attempt < 2:
                time.sleep(0.25 * (attempt + 1))
        raise RuntimeError(
            "Unable to verify remote document branch after 3 attempts; "
            "ls-remote failed or returned invalid ref data. Retry this same job."
        )

    def _find_merge_request(self, branch: str) -> str | None:
        result = self._run([
            "glab", "mr", "list", "--source-branch", branch,
            "--target-branch", self.target_branch, "--output", "json",
        ])
        for item in json.loads(result.stdout):
            if (item.get("source_branch") == branch
                    and item.get("target_branch") == self.target_branch
                    and item.get("state") == "opened"):
                url = item.get("web_url", "")
                if re.fullmatch(r"https?://[^\s]+/-/merge_requests/\d+", url):
                    return url
        return None

    def _wait_for_merge_request(self, branch: str) -> str:
        for attempt in range(3):
            url = self._find_merge_request(branch)
            if url:
                return url
            if attempt < 2:
                time.sleep(0.25 * (attempt + 1))
        raise RuntimeError(
            "Branch pushed but no open Merge Request was verified for its source and target. "
            "Retry this same job to recover."
        )

    def _push_merge_request(self, *, branch: str, title: str, description: str) -> str:
        # Git rejects literal newlines in push options; GitLab expands escaped ones.
        option_title = title.replace("\n", " ").replace("\r", " ")
        option_description = description.replace("\r\n", "\n").replace("\r", "\n").replace("\n", r"\n")
        self._git(
            "push", "origin", f"HEAD:refs/heads/{branch}",
            "-o", "merge_request.create",
            "-o", f"merge_request.target={self.target_branch}",
            "-o", f"merge_request.title={option_title}",
            "-o", f"merge_request.description={option_description}",
            "-o", "merge_request.remove_source_branch",
        )
        return self._wait_for_merge_request(branch)

    def _resume_merge_request(
        self, *, branch: str, commit_sha: str, title: str,
        description: str, files: list[PublishFile],
    ) -> PublishResult:
        try:
            self._create_merge_request(branch=branch, title=title, description=description)
        except subprocess.CalledProcessError as error:
            diagnostics = (error.stdout or "") + (error.stderr or "")
            if "insufficient_scope" not in diagnostics.lower():
                raise
            warnings.warn(
                "GitLab API token lacks api scope; recovering the document MR via Git push options.",
                RuntimeWarning,
            )
            # Recheck before adding a commit: an earlier attempt may have succeeded.
            existing = self._find_merge_request(branch)
            if existing:
                return PublishResult(branch=branch, commit_sha=commit_sha, merge_request_url=existing)
            with self._publication_worktree(base_branch=branch) as publisher:
                if publisher._git("rev-parse", "HEAD").strip() != commit_sha:
                    raise RuntimeError("Remote document branch changed; retry this same job")
                # Only recover this job's exact document output, never another branch's work.
                for item in files:
                    if publisher._safe_destination(item.path).read_bytes() != item.content:
                        raise RuntimeError("Remote document branch does not match this job's files")
                publisher._git("fetch", "origin", f"refs/heads/{self.target_branch}")
                changed = publisher._git("diff", "--name-only", "FETCH_HEAD...HEAD").splitlines()
                if not set(changed).issubset({item.path for item in files}):
                    raise RuntimeError("Remote document branch contains unrelated changes")
                # An unchanged push does not trigger GitLab's MR push options.
                publisher._git("commit", "--allow-empty", "-m", "docs(slack): recover merge request creation")
                commit_sha = publisher._git("rev-parse", "HEAD").strip()
                url = publisher._push_merge_request(branch=branch, title=title, description=description)
        else:
            url = self._wait_for_merge_request(branch)
        return PublishResult(branch=branch, commit_sha=commit_sha, merge_request_url=url)

    def _assert_plain_git_blobs(self, written: list[str]) -> None:
        """Confirm journal binaries are staged as ordinary Git blobs."""
        binaries = [
            path for path in written if path.lower().endswith(self._BINARY_SUFFIXES)
        ]
        if not binaries:
            return
        result = self._run(["git", "check-attr", "filter", "--", *binaries])
        for line in result.stdout.splitlines():
            if line.strip().endswith(": filter: lfs"):
                raise RuntimeError(
                    "Git LFS is temporarily disabled for Operations Journal binaries, "
                    f"but this path is still routed through its filter: {line.strip()}"
                )
        for path in binaries:
            if self._staged_blob(path).startswith(self._LFS_POINTER_HEADER):
                raise RuntimeError(
                    f"Operations Journal binary is staged as a Git LFS pointer: {path}"
                )

    def _staged_blob(self, path: str) -> bytes:
        return subprocess.run(
            ["git", "show", f":{path}"],
            cwd=self.repo_root,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ).stdout

    def _create_merge_request(self, *, branch: str, title: str, description: str) -> str:
        result = self._run(
            [
                "glab",
                "mr",
                "create",
                "--source-branch",
                branch,
                "--target-branch",
                self.target_branch,
                "--title",
                title,
                "--description",
                description,
                "--remove-source-branch",
                "--yes",
            ]
        )
        match = re.search(r"https?://\S+/-/merge_requests/\d+", result.stdout)
        if not match:
            raise RuntimeError(f"glab did not return a Merge Request URL: {result.stdout.strip()}")
        return match.group(0)

    @contextmanager
    def _publication_worktree(self, *, base_branch: str | None = None) -> Iterator[RepoPublisher]:
        """Publish from the remote target without touching the caller's checkout."""
        self._git("fetch", "origin", f"refs/heads/{base_branch or self.target_branch}")
        base = self._git("rev-parse", "FETCH_HEAD").strip()
        with TemporaryDirectory(prefix="trano-publish-") as temporary:
            worktree = Path(temporary) / "checkout"
            self._git("worktree", "add", "--detach", str(worktree), base)
            try:
                publisher = copy(self)
                publisher.repo_root = worktree.resolve()
                yield publisher
            finally:
                # Only this invocation's disposable checkout may be removed.
                self._git("worktree", "remove", "--force", str(worktree))

    @contextmanager
    def _publish_lock(self) -> Iterator[None]:
        common = Path(self._git("rev-parse", "--git-common-dir").strip())
        if not common.is_absolute():
            common = self.repo_root / common
        lock_path = common.resolve() / "operations-journal.lock"
        with lock_path.open("a+", encoding="utf-8") as handle:
            self._lock(handle)
            yield

    @staticmethod
    def _lock(handle: TextIO) -> None:
        flock(handle.fileno(), LOCK_EX)

    def _safe_destination(self, value: str) -> Path:
        relative = Path(value)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError(f"Unsafe publish path: {value}")
        normalized = relative.as_posix().lstrip("/")
        if normalized != self.allowed_root and not normalized.startswith(self.allowed_root + "/"):
            raise ValueError(f"Document output is outside {self.allowed_root}: {value}")
        destination = (self.repo_root / relative).resolve()
        if self.repo_root not in destination.parents:
            raise ValueError(f"Unsafe publish path: {value}")
        return destination

    def _git(self, *args: str) -> str:
        return self._run(["git", *args]).stdout

    def _run(self, command: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            command,
            cwd=self.repo_root,
            check=check,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
