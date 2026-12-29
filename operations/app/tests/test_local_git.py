import subprocess
import threading
from pathlib import Path

import pytest

from doc2md.models import PublishFile
from doc2md.providers.local_git import LocalGitPublisher


ROOT = "operations/journal/documents"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, text=True, capture_output=True
    ).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.name", "Tester")
    git(path, "config", "user.email", "tester@example.invalid")
    (path / "README.md").write_text("readme\n")
    git(path, "add", "README.md")
    git(path, "commit", "-q", "-m", "init")
    return path


def bundle(name: str = "first") -> list[PublishFile]:
    base = f"{ROOT}/2026/11/{name}"
    return [
        PublishFile(path=f"{base}/index.md", content=b"---\ntitle: x\n---\n\nbody\n"),
        PublishFile(path=f"{base}/assets/source-1/0.png", content=b"\x89PNG binary"),
    ]


def test_commits_only_the_bundle_and_never_pushes(repo):
    publisher = LocalGitPublisher(repo_root=repo, allowed_root=ROOT)

    result = publisher.publish(message="note: First", files=bundle())

    assert result.branch == "main"
    assert result.document_path == f"{ROOT}/2026/11/first/index.md"
    assert git(repo, "log", "-1", "--format=%s").strip() == "note: First"
    changed = git(repo, "show", "--name-only", "--format=", "HEAD").split()
    assert changed == [f"{ROOT}/2026/11/first/assets/source-1/0.png", f"{ROOT}/2026/11/first/index.md"]
    assert git(repo, "remote").strip() == ""


def test_leaves_other_staged_unstaged_and_untracked_work_alone(repo):
    (repo / "README.md").write_text("staged change\n")
    git(repo, "add", "README.md")
    (repo / "README.md").write_text("staged change\nplus unstaged\n")
    (repo / "scratch.txt").write_text("untracked\n")

    LocalGitPublisher(repo_root=repo, allowed_root=ROOT).publish(message="note: First", files=bundle())

    assert git(repo, "show", "HEAD:README.md") == "readme\n"
    assert git(repo, "show", ":README.md") == "staged change\n"
    assert (repo / "README.md").read_text() == "staged change\nplus unstaged\n"
    status = git(repo, "status", "--porcelain")
    assert "MM README.md" in status
    assert "?? scratch.txt" in status


def test_refuses_to_overwrite_an_existing_note(repo):
    publisher = LocalGitPublisher(repo_root=repo, allowed_root=ROOT)
    publisher.publish(message="note: First", files=bundle())

    with pytest.raises(RuntimeError, match="already exists"):
        publisher.publish(message="note: Again", files=bundle())
    assert git(repo, "rev-list", "--count", "HEAD").strip() == "2"


@pytest.mark.parametrize("path", ["README.md", f"{ROOT}/../escape.md", "/tmp/abs.md", ROOT])
def test_rejects_paths_outside_the_journal(repo, path):
    with pytest.raises(ValueError):
        LocalGitPublisher(repo_root=repo, allowed_root=ROOT).publish(
            message="note: Bad", files=[PublishFile(path=path, content=b"x")]
        )


def test_failed_commit_removes_the_bundle_and_keeps_history(repo):
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho blocked >&2\nexit 1\n")
    hook.chmod(0o755)

    with pytest.raises(RuntimeError, match="blocked"):
        LocalGitPublisher(repo_root=repo, allowed_root=ROOT).publish(message="note: First", files=bundle())

    assert not (repo / ROOT / "2026" / "11" / "first").exists()
    assert git(repo, "status", "--porcelain").strip() == ""
    assert git(repo, "rev-list", "--count", "HEAD").strip() == "1"


def test_concurrent_publishes_wait_for_the_lock(repo):
    publisher = LocalGitPublisher(repo_root=repo, allowed_root=ROOT)
    done = threading.Event()

    def publish() -> None:
        LocalGitPublisher(repo_root=repo, allowed_root=ROOT).publish(message="note: 第二篇", files=bundle())
        done.set()

    worker = threading.Thread(target=publish, daemon=True)
    with publisher._lock():
        worker.start()
        assert not done.wait(0.5)
    worker.join(timeout=20)
    assert done.is_set()
    assert git(repo, "rev-list", "--count", "HEAD").strip() == "2"


def test_rejects_multiline_commit_subject(repo):
    with pytest.raises(ValueError, match="single line"):
        LocalGitPublisher(repo_root=repo, allowed_root=ROOT).publish(message="a\nb", files=bundle())
