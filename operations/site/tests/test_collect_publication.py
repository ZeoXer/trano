import subprocess

import pytest

from scripts.collect_publication import collect_publications


JOB = "0123456789abcdef0123456789abcdef"
PATH = "operations/journal/documents/2026/測試/index.md"


def git(repo, *args, name="Alice Chen", date="2026-10-12T06:14:49+00:00"):
    env = {
        "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": "a@example.test", "GIT_AUTHOR_DATE": date,
        "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": "a@example.test", "GIT_COMMITTER_DATE": date,
        "HOME": str(repo), "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
    }
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "master")
    (tmp_path / "README.md").write_text("root")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-q", "-m", "init")
    return tmp_path


def merge_branch(repo, branch, files, **identity):
    """Mimic a GitLab merge commit for an MR from `branch` into master."""
    git(repo, "switch", "-q", "-C", branch, "master")
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", f"docs: {branch}")
    git(repo, "switch", "-q", "master")
    git(repo, "merge", "-q", "--no-ff", "-m", f"Merge branch '{branch}' into 'master'", branch, **identity)


def document(job=JOB, body="Text"):
    return {PATH: f'---\ntitle: Test\njob_id: "{job}"\n---\n{body}'}


def test_exact_branch_uses_merge_commit_author_and_time(repo):
    merge_branch(repo, f"docs/operation-log-{JOB}", document(), name="Leo", date="2026-10-09T07:24:19+00:00")
    result = collect_publications(repo, repo / "operations/journal", "master")
    assert result == {JOB: {"name": "Leo", "merged_at": "2026-10-09T07:24:19Z"}}


def test_renamed_branch_requires_file_introduction(repo):
    merge_branch(repo, f"docs/operation-log-{JOB}-review", document(), name="EN XU")
    assert collect_publications(repo, repo / "operations/journal", "master")[JOB]["name"] == "EN XU"


def test_later_edits_and_management_merges_do_not_replace_publication(repo):
    merge_branch(repo, f"docs/operation-log-{JOB}", document(), name="Alice")
    merge_branch(repo, "docs/operation-log-legacy-edit", document(body="Edited"), name="Ted")
    merge_branch(repo, f"docs/operation-log-management-{JOB}", document(body="Archived"), name="Bob")
    merge_branch(repo, "docs/revise-report", document(body="Revised"), name="Leo")
    assert collect_publications(repo, repo / "operations/journal", "master")[JOB]["name"] == "Alice"


def test_ambiguous_publication_stays_unknown(repo):
    merge_branch(repo, f"docs/operation-log-{JOB}", document(), name="Alice")
    merge_branch(repo, f"docs/operation-log-{JOB}", document(body="Again"), name="Leo")
    assert collect_publications(repo, repo / "operations/journal", "master") == {}


def test_merges_into_other_branches_are_ignored(repo):
    merge_branch(repo, f"docs/operation-log-{JOB}", document())
    git(repo, "commit", "-q", "--amend", "-m", f"Merge branch 'docs/operation-log-{JOB}' into 'release'")
    assert collect_publications(repo, repo / "operations/journal", "master") == {}


def test_shallow_clone_is_rejected(repo, tmp_path_factory):
    merge_branch(repo, f"docs/operation-log-{JOB}", document())
    clone = tmp_path_factory.mktemp("clone")
    git(clone, "clone", "-q", "--depth", "1", f"file://{repo}", ".")
    with pytest.raises(RuntimeError, match="GIT_DEPTH"):
        collect_publications(clone, clone / "operations/journal", "master")
