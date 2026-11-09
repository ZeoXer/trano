import json
import subprocess
from contextlib import contextmanager
from pathlib import Path

import pytest

from doc2md.models import PublishFile
from doc2md.providers.repo import RepoPublisher


class FakeRepoPublisher(RepoPublisher):
    def __init__(self, repo_root: Path, *, current="master", dirty=False):
        super().__init__(
            repo_root=repo_root,
            target_branch="master",
            allowed_root="operations/journal/documents",
        )
        self.commands: list[list[str]] = []
        self.written_content: dict[str, bytes] = {}
        self.current = current
        self.dirty = dirty
        self.remote_branch = ""
        self.local_branch_exists = False
        self.existing_mrs = "[]\n"
        self.mr_verified = True
        self.mr_create_output = (
            "https://gitlab.example.com/group/trano/-/merge_requests/9\n"
        )
        self.fail_command: list[str] | None = None
        self.filter_attribute = "unspecified"
        self.staged_content: dict[str, bytes] = {}

    @contextmanager
    def _publish_lock(self):
        yield

    def _run(self, command: list[str], *, check: bool = True):
        self.commands.append(command)
        if self.fail_command and command[: len(self.fail_command)] == self.fail_command:
            raise subprocess.CalledProcessError(1, command, "simulated failure")
        output = ""
        returncode = 0
        if command[:3] == ["git", "branch", "--show-current"]:
            output = self.current + "\n"
        elif command[:3] == ["git", "status", "--porcelain"]:
            output = " M dirty\n" if self.dirty else ""
        elif command[:3] == ["git", "switch", "-c"]:
            self.current = command[3]
        elif command[:2] == ["git", "switch"]:
            self.current = command[2]
        elif command[:3] == ["git", "show-ref", "--verify"]:
            returncode = 0 if self.local_branch_exists else 1
        elif command[:3] == ["git", "branch", "-D"]:
            self.local_branch_exists = False
        elif command[:2] == ["git", "add"]:
            for path in command[3:]:
                self.written_content[path] = (self.repo_root / path).read_bytes()
        elif command[:2] == ["git", "rev-parse"]:
            output = "abc123\n"
        elif command[:3] == ["git", "ls-remote", "origin"]:
            output = self.remote_branch
        elif command[:3] == ["glab", "mr", "list"]:
            output = self.existing_mrs
            if (output == "[]\n" and self.mr_verified
                    and any(c[:2] == ["git", "push"] or c[:3] == ["glab", "mr", "create"]
                            for c in self.commands)):
                output = json.dumps([{
                    "source_branch": command[4], "target_branch": "master", "state": "opened",
                    "web_url": "https://git.example/-/merge_requests/9",
                }])
        elif command[:3] == ["glab", "mr", "create"]:
            output = self.mr_create_output
        elif command[:3] == ["git", "check-attr", "filter"]:
            output = "".join(
                f"{path}: filter: {self.filter_attribute}\n" for path in command[4:]
            )
        return subprocess.CompletedProcess(command, returncode, output, "")

    def _staged_blob(self, path: str) -> bytes:
        return self.staged_content.get(path, (self.repo_root / path).read_bytes())


def test_repo_publisher_writes_only_journal_and_creates_mr(tmp_path):
    publisher = FakeRepoPublisher(tmp_path)
    result = publisher.publish(
        job_id="job123",
        title="docs: Test",
        description="Source",
        files=[
            PublishFile(
                path="operations/journal/documents/2026/08/test/index.md",
                content=b"# Test\n",
            )
        ],
    )

    assert result.branch == "docs/operation-log-job123"
    assert result.commit_sha == "abc123"
    assert result.merge_request_url.endswith("/9")
    assert publisher.written_content["operations/journal/documents/2026/08/test/index.md"] == b"# Test\n"
    assert not (tmp_path / "operations/journal").exists()
    assert any(c[:4] == ["git", "push", "origin", f"HEAD:refs/heads/{result.branch}"]
               and "merge_request.create" in c for c in publisher.commands)
    assert not any(c[:3] == ["glab", "mr", "create"] for c in publisher.commands)
    assert publisher.commands[-1][:4] == ["git", "worktree", "remove", "--force"]
    assert not any(command[:2] == ["git", "lfs"] for command in publisher.commands)


def test_repo_publisher_accepts_plain_binary_blob(tmp_path):
    publisher = FakeRepoPublisher(tmp_path)
    path = "operations/journal/documents/2026/08/test/originals/test.pptx"

    publisher.publish(
        job_id="job123",
        title="docs: Test",
        description="Source",
        files=[PublishFile(path=path, content=b"PK\x03\x04plain-office-binary")],
    )

    assert ["git", "check-attr", "filter", "--", path] in publisher.commands


def test_repo_publisher_rejects_lfs_filter_for_binary_output(tmp_path):
    publisher = FakeRepoPublisher(tmp_path)
    publisher.filter_attribute = "lfs"

    with pytest.raises(RuntimeError, match="Git LFS.*temporarily disabled"):
        publisher.publish(
            job_id="job123",
            title="docs: Test",
            description="Source",
            files=[
                PublishFile(
                    path="operations/journal/documents/2026/08/test/originals/test.pptx",
                    content=b"PK\x03\x04plain-office-binary",
                )
            ],
        )


def test_repo_publisher_rejects_staged_lfs_pointer(tmp_path):
    publisher = FakeRepoPublisher(tmp_path)
    path = "operations/journal/documents/2026/08/test/originals/test.pptx"
    publisher.staged_content[path] = (
        b"version https://git-lfs.github.com/spec/v1\n"
        b"oid sha256:0123456789abcdef\nsize 123\n"
    )

    with pytest.raises(RuntimeError, match="staged as a Git LFS pointer"):
        publisher.publish(
            job_id="job123",
            title="docs: Test",
            description="Source",
            files=[PublishFile(path=path, content=b"PK\x03\x04plain-office-binary")],
        )


def test_repo_publisher_rejects_output_outside_operations_journal(tmp_path):
    publisher = FakeRepoPublisher(tmp_path)
    with pytest.raises(ValueError, match="outside operations/journal/documents"):
        publisher.publish(
            job_id="job123",
            title="docs: Test",
            description="Source",
            files=[PublishFile(path="public/index.html", content=b"bad")],
        )


@pytest.mark.parametrize("current,dirty", [("master", True), ("feature", False), ("feature", True)])
def test_repo_publisher_accepts_dirty_or_non_target_checkout(tmp_path, current, dirty):
    publisher = FakeRepoPublisher(tmp_path, current=current, dirty=dirty)
    publisher.publish(
        job_id="job123", title="docs: Test", description="Source",
        files=[PublishFile(path="operations/journal/documents/test.md", content=b"x")],
    )
    assert publisher.current == current
    assert publisher.dirty == dirty
    assert not any(command[:2] in (["git", "switch"], ["git", "stash"], ["git", "clean"])
                   for command in publisher.commands)


def test_repo_publisher_removes_worktree_after_mr_failure(tmp_path):
    publisher = FakeRepoPublisher(tmp_path)
    publisher.mr_verified = False
    with pytest.raises(RuntimeError, match="no open Merge Request"):
        publisher.publish(
            job_id="job123", title="docs: Test", description="Source",
            files=[PublishFile(path="operations/journal/documents/test.md", content=b"x")],
        )
    assert publisher.current == "master"
    assert publisher.commands[-1][:4] == ["git", "worktree", "remove", "--force"]


def test_repo_publisher_reuses_existing_mr(tmp_path):
    publisher = FakeRepoPublisher(tmp_path)
    publisher.existing_mrs = json.dumps([{
        "source_branch": "docs/operation-log-job123", "target_branch": "master",
        "state": "opened", "web_url": "https://git.example/-/merge_requests/7",
    }])
    publisher.remote_branch = "dddddddddddddddddddddddddddddddddddddddd\trefs/heads/docs/operation-log-job123\n"
    result = publisher.publish(
        job_id="job123", title="docs: Test", description="Source",
        files=[PublishFile(path="operations/journal/documents/test.md", content=b"x")],
    )
    assert result.commit_sha == "dddddddddddddddddddddddddddddddddddddddd"
    assert result.merge_request_url.endswith("/7")


def test_repo_publisher_creates_mr_for_already_pushed_branch(tmp_path):
    publisher = FakeRepoPublisher(tmp_path)
    publisher.remote_branch = "cccccccccccccccccccccccccccccccccccccccc\trefs/heads/docs/operation-log-job123\n"
    result = publisher.publish(
        job_id="job123", title="docs: Test", description="Source",
        files=[PublishFile(path="operations/journal/documents/test.md", content=b"x")],
    )
    assert result.commit_sha == "cccccccccccccccccccccccccccccccccccccccc"
    assert result.merge_request_url.endswith("/9")
    assert not any(command[:3] == ["git", "switch", "-c"] for command in publisher.commands)


def test_repo_publisher_leaves_existing_local_document_branch_untouched(tmp_path):
    publisher = FakeRepoPublisher(tmp_path)
    publisher.local_branch_exists = True
    publisher.publish(
        job_id="job123", title="docs: Test", description="Source",
        files=[PublishFile(path="operations/journal/documents/test.md", content=b"x")],
    )
    assert ["git", "branch", "-D", "docs/operation-log-job123"] not in publisher.commands
    assert publisher.local_branch_exists


def test_repo_publisher_removes_worktree_after_push_failure(tmp_path):
    publisher = FakeRepoPublisher(tmp_path)
    publisher.fail_command = ["git", "push"]
    with pytest.raises(subprocess.CalledProcessError):
        publisher.publish(
            job_id="job123", title="docs: Test", description="Source",
            files=[PublishFile(path="operations/journal/documents/test.md", content=b"x")],
        )
    assert publisher.current == "master"
    assert publisher.commands[-1][:4] == ["git", "worktree", "remove", "--force"]


@pytest.mark.parametrize("failure", [None, "push", "mr", "scope", "mismatch", "unrelated"])
def test_real_git_publication_preserves_other_work(tmp_path, failure):
    """Exercise actual indexes, refs and worktree cleanup against a local remote."""
    remote = tmp_path / "remote.git"
    checkout = tmp_path / "checkout"

    def git(*args, cwd=checkout):
        return subprocess.run(
            ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "--bare", str(remote), cwd=tmp_path)
    git("config", "receive.advertisePushOptions", "true", cwd=remote)
    hook = remote / "hooks/post-receive"
    hook.write_text("#!/bin/sh\nprintf '%s\\n' \"$GIT_PUSH_OPTION_COUNT\" \"$GIT_PUSH_OPTION_0\" > push-options\n")
    hook.chmod(0o755)
    git("init", "-b", "master", str(checkout), cwd=tmp_path)
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    (checkout / "existing.txt").write_text("base\n")
    git("add", "existing.txt")
    git("commit", "-m", "base")
    base = git("rev-parse", "HEAD")
    git("remote", "add", "origin", str(remote))
    git("push", "origin", "master")
    if failure in {"scope", "mismatch", "unrelated"}:
        git("switch", "-c", "docs/operation-log-isolation")
        seeded = checkout / "operations/journal/documents/test.md"
        seeded.parent.mkdir(parents=True)
        seeded.write_bytes(b"published document\n" if failure != "mismatch" else b"different job\n")
        git("add", "operations/journal/documents/test.md")
        if failure == "unrelated":
            (checkout / "unrelated.txt").write_text("someone else's change\n")
            git("add", "unrelated.txt")
        git("commit", "-m", "docs(slack): Interrupted publication")
        git("push", "origin", "docs/operation-log-isolation")
        git("switch", "master")
    git("switch", "-c", "someone-elses-feature")
    (checkout / "feature.txt").write_text("unrelated committed work\n")
    git("add", "feature.txt")
    git("commit", "-m", "unrelated feature")
    (checkout / "existing.txt").write_text("staged change\n")
    git("add", "existing.txt")
    (checkout / "existing.txt").write_text("unstaged change\n")
    # An untracked file even at the exact generated path must survive.
    document = "operations/journal/documents/test.md"
    local_document = checkout / document
    local_document.parent.mkdir(parents=True)
    local_document.write_bytes(b"someone else's draft\n")
    before = {
        "status": git("status", "--porcelain"),
        "head": git("rev-parse", "HEAD"),
        "index": (checkout / ".git/index").read_bytes(),
        "worktrees": git("worktree", "list", "--porcelain"),
    }

    class LocalPublisher(RepoPublisher):
        def _run(self, command, *, check=True):
            if command[:3] == ["glab", "mr", "list"]:
                if failure == "mr" and "merge_request.create" in (remote / "push-options").read_text():
                    raise RuntimeError("simulated MR failure")
                created = "merge_request.create" in (remote / "push-options").read_text()
                output = json.dumps([{
                    "source_branch": command[4], "target_branch": "master", "state": "opened",
                    "web_url": "https://git.example/-/merge_requests/1",
                }]) if created else "[]"
                return subprocess.CompletedProcess(command, 0, output, "")
            if command[:3] == ["glab", "mr", "create"]:
                if failure in {"scope", "mismatch", "unrelated"}:
                    raise subprocess.CalledProcessError(1, command, "", "403 insufficient_scope")
                if failure == "mr":
                    raise RuntimeError("simulated MR failure")
                return subprocess.CompletedProcess(
                    command, 0, "https://git.example/-/merge_requests/1", ""
                )
            if command[:2] == ["git", "push"] and failure == "push":
                raise RuntimeError("simulated push failure")
            return super()._run(command, check=check)

    publisher = LocalPublisher(
        repo_root=checkout, target_branch="master",
        allowed_root="operations/journal/documents",
    )
    args = dict(
        job_id="isolation", title="docs: Isolated", description="Source",
        files=[PublishFile(path=document, content=b"published document\n")],
    )
    if failure in {"push", "mr"}:
        with pytest.raises(RuntimeError, match="simulated"):
            publisher.publish(**args)
    elif failure in {"mismatch", "unrelated"}:
        expected = "does not match" if failure == "mismatch" else "unrelated changes"
        with pytest.warns(RuntimeWarning, match="lacks api scope"), pytest.raises(RuntimeError, match=expected):
            publisher.publish(**args)
    elif failure == "scope":
        with pytest.warns(RuntimeWarning, match="lacks api scope"):
            result = publisher.publish(**args)
        assert result.merge_request_url.endswith("/1")
        # Same job is idempotent once the MR exists.
        assert publisher.publish(**args) == result
    else:
        result = publisher.publish(**args)
        assert result.merge_request_url.endswith("/1")

    assert git("status", "--porcelain") == before["status"]
    assert git("rev-parse", "HEAD") == before["head"]
    assert git("branch", "--show-current") == "someone-elses-feature"
    assert (checkout / ".git/index").read_bytes() == before["index"]
    assert (checkout / "existing.txt").read_text() == "unstaged change\n"
    assert local_document.read_bytes() == b"someone else's draft\n"
    assert git("worktree", "list", "--porcelain") == before["worktrees"]
    if failure not in {"push", "mismatch", "unrelated"}:
        published = git("rev-parse", "refs/heads/docs/operation-log-isolation", cwd=remote)
        if failure == "scope":
            assert git("rev-parse", f"{published}^^", cwd=remote) == base
            assert git("diff-tree", "--no-commit-id", "--name-only", "-r", published, cwd=remote) == ""
            published = git("rev-parse", f"{published}^", cwd=remote)
        else:
            assert git("rev-parse", f"{published}^", cwd=remote) == base
        assert git("diff-tree", "--no-commit-id", "--name-only", "-r", published, cwd=remote) == document
        assert git("show", f"{published}:{document}", cwd=remote) == "published document"


@pytest.mark.parametrize("stdout,stderr,code", [
    ("fatal: GnuTLS recv error (-110)\n", "", 0),
    ("", "fatal: GnuTLS recv error (-110)\n", 0),
    ("a" * 40 + "\trefs/heads/other\n", "", 0),
    ("abc123\trefs/heads/docs/operation-log-job123\n", "", 0),
    ("a" * 40 + "\trefs/heads/docs/operation-log-job123\n", "TLS interrupted", 0),
    ("", "connection failed", 128),
])
def test_remote_branch_query_never_accepts_error_as_branch(tmp_path, monkeypatch, stdout, stderr, code):
    publisher = FakeRepoPublisher(tmp_path)
    monkeypatch.setattr("doc2md.providers.repo.time.sleep", lambda _: None)
    original = publisher._run

    def run(command, *, check=True):
        if command[:2] == ["git", "ls-remote"]:
            publisher.commands.append(command)
            return subprocess.CompletedProcess(command, code, stdout, stderr)
        return original(command, check=check)

    monkeypatch.setattr(publisher, "_run", run)
    with pytest.raises(RuntimeError, match="after 3 attempts"):
        publisher.publish(
            job_id="job123", title="docs: Test", description="Source",
            files=[PublishFile(path="operations/journal/documents/test.md", content=b"x")],
        )
    assert len([c for c in publisher.commands if c[:2] == ["git", "ls-remote"]]) == 3
    assert not any(c[:2] in (["git", "push"], ["git", "fetch"])
                   or c[:3] == ["glab", "mr", "create"] for c in publisher.commands)


def test_remote_query_retries_transient_tls_and_then_publishes(tmp_path, monkeypatch):
    publisher = FakeRepoPublisher(tmp_path)
    monkeypatch.setattr("doc2md.providers.repo.time.sleep", lambda _: None)
    original = FakeRepoPublisher._run
    attempts = []

    def run(self, command, *, check=True):
        if command[:2] == ["git", "ls-remote"]:
            attempts.append(command)
            if len(attempts) == 1:
                return subprocess.CompletedProcess(command, 0, "", "GnuTLS recv error (-110)")
        return original(self, command, check=check)

    monkeypatch.setattr(FakeRepoPublisher, "_run", run)
    publisher.publish(
        job_id="job123", title="docs: Test", description="First\n\nSecond",
        files=[PublishFile(path="operations/journal/documents/test.md", content=b"x")],
    )
    assert len(attempts) == 2
    push = next(c for c in publisher.commands if c[:2] == ["git", "push"])
    assert "merge_request.description=First\\n\\nSecond" in push
    assert "merge_request.target=master" in push
    assert not any("\n" in arg for arg in push)


@pytest.mark.parametrize("field,value", [("source_branch", "other"), ("target_branch", "other"), ("state", "closed")])
def test_mr_verification_rejects_wrong_or_closed_mr(tmp_path, field, value):
    publisher = FakeRepoPublisher(tmp_path)
    mr = {
        "source_branch": "docs/operation-log-job123", "target_branch": "master",
        "state": "opened", "web_url": "https://git.example/-/merge_requests/7",
    }
    mr[field] = value
    publisher.existing_mrs = json.dumps([mr])
    assert publisher._find_merge_request("docs/operation-log-job123") is None


def test_recovery_does_not_treat_other_api_errors_as_scope_failure(tmp_path, monkeypatch):
    publisher = FakeRepoPublisher(tmp_path)
    publisher.remote_branch = "a" * 40 + "\trefs/heads/docs/operation-log-job123\n"
    original = FakeRepoPublisher._run

    def run(self, command, *, check=True):
        if command[:3] == ["glab", "mr", "create"]:
            raise subprocess.CalledProcessError(1, command, "", "403 permission denied")
        return original(self, command, check=check)

    monkeypatch.setattr(FakeRepoPublisher, "_run", run)
    with pytest.raises(subprocess.CalledProcessError):
        publisher.publish(
            job_id="job123", title="docs: Test", description="Source",
            files=[PublishFile(path="operations/journal/documents/test.md", content=b"x")],
        )
    assert not any(c[:2] in (["git", "fetch"], ["git", "commit"], ["git", "push"])
                   for c in publisher.commands)
