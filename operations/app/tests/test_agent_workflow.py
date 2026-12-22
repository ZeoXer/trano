import json
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from doc2md.agent_workflow import doctor, prepare_agent_job, publish_agent_job, validate_agent_job
from doc2md.config import Settings
from doc2md.models import PublishResult


REPO_ROOT = Path(__file__).resolve().parents[3]


class FakePublisher:
    def __init__(self) -> None:
        self.kwargs = None

    def publish(self, **kwargs):
        self.kwargs = kwargs
        return PublishResult(branch="main", commit_sha="abc123", document_path="x/index.md")


def organized(**overrides) -> dict:
    value = {
        "title": "Agent operated test",
        "slug": "agent-operated-test",
        "summary": "整理摘要",
        "category": "note",
        "tags": ["agent-test"],
        "body": "開頭段落。\n\n## 重點\n\n- 一\n- 二",
        "source_notes": ["本機測試"],
    }
    value.update(overrides)
    return value


def png(path: Path) -> Path:
    from PIL import Image

    Image.new("RGB", (8, 6), "red").save(path, "PNG")
    return path


def settings_for(root: Path) -> Settings:
    return Settings(repo_root=root, work_dir=root / "work")


def test_prepare_creates_job_with_private_original_copy(tmp_path):
    source = png(tmp_path / "input.png")

    job_dir = prepare_agent_job(
        settings_for(tmp_path), [source], text="背景說明", kind="file",
        job_id="job123", created_at="2026-11-14T00:00:00+00:00",
    )

    for name in ("AGENT_TASK.md", "extracted.md", "organized-document.schema.json", "organized.template.json"):
        assert (job_dir / name).is_file()
    request = json.loads((job_dir / "request.json").read_text(encoding="utf-8"))
    assert request["workflow_version"] == 3
    assert request["source"]["kind"] == "file"
    assert request["source"]["reference"] == "local://input.png"
    stored = Path(request["source"]["files"][0]["local_path"])
    assert stored.parent == job_dir / "originals"
    assert stored.read_bytes() == source.read_bytes()
    task = (job_dir / "AGENT_TASK.md").read_text(encoding="utf-8")
    assert "Source kind: `file`" in task
    assert "`howto`（操作紀錄）" in task
    assert "Slack" not in task


@pytest.mark.parametrize("kind", ["chat", "slack", "web", "note"])
def test_prepare_accepts_text_only_sources_from_any_interface(tmp_path, kind):
    job_dir = prepare_agent_job(
        settings_for(tmp_path), [], text="今天學到的事", kind=kind,
        reference="https://example.com/page", job_id=f"job-{kind}",
    )
    request = json.loads((job_dir / "request.json").read_text(encoding="utf-8"))
    assert request["source"]["kind"] == kind
    assert request["source"]["reference"] == "https://example.com/page"
    assert "今天學到的事" in (job_dir / "extracted.md").read_text(encoding="utf-8")


def test_prepare_rejects_unknown_kind_unsupported_extension_and_empty_input(tmp_path):
    settings = settings_for(tmp_path)
    archive = tmp_path / "input.zip"
    archive.write_bytes(b"zip")
    with pytest.raises(ValueError, match="來源類型"):
        prepare_agent_job(settings, [], text="x", kind="email")
    with pytest.raises(ValueError, match="不支援的附件格式"):
        prepare_agent_job(settings, [archive])
    with pytest.raises(ValueError, match="文字內容或至少一個附件"):
        prepare_agent_job(settings, [], text="  ")
    assert not (tmp_path / "work" / "agent-jobs").exists() or not any((tmp_path / "work" / "agent-jobs").iterdir())


def test_validate_rejects_old_style_and_unknown_category(tmp_path):
    job_dir = prepare_agent_job(settings_for(tmp_path), [], text="x", job_id="job-validate")
    (job_dir / "organized.json").write_text(json.dumps(organized(category="report")), encoding="utf-8")
    with pytest.raises(ValidationError):
        validate_agent_job(job_dir)
    legacy = {key: value for key, value in organized().items() if key != "body"}
    legacy.update(key_points=[], decisions=[], action_items=[], risks=[])
    (job_dir / "organized.json").write_text(json.dumps(legacy), encoding="utf-8")
    with pytest.raises(ValidationError):
        validate_agent_job(job_dir)


def test_publish_commits_article_without_originals_and_cleans_job(tmp_path):
    attachment = png(tmp_path / "input.png")
    settings = settings_for(tmp_path)
    job_dir = prepare_agent_job(
        settings, [attachment], text="ctx", kind="file", job_id="job-publish",
        created_at="2026-11-14T00:00:00+00:00",
    )
    (job_dir / "organized.json").write_text(json.dumps(organized()), encoding="utf-8")
    publisher = FakePublisher()

    result = publish_agent_job(settings, job_dir, publisher=publisher)

    assert result.commit_sha == "abc123"
    assert publisher.kwargs["message"] == "note: Agent operated test"
    paths = [item.path for item in publisher.kwargs["files"]]
    base = "operations/journal/documents/2026/11/agent-operated-test"
    assert paths == [
        f"{base}/index.md", f"{base}/source.md", f"{base}/assets/source-1/0.png", f"{base}/metadata.json",
    ]
    assert not job_dir.exists()


def test_publish_picks_a_free_directory_when_the_slug_exists(tmp_path):
    settings = settings_for(tmp_path)
    (tmp_path / "operations/journal/documents/2026/11/agent-operated-test").mkdir(parents=True)
    job_dir = prepare_agent_job(settings, [], text="x", job_id="job-dup", created_at="2026-11-14T00:00:00+00:00")
    (job_dir / "organized.json").write_text(json.dumps(organized()), encoding="utf-8")
    publisher = FakePublisher()

    publish_agent_job(settings, job_dir, publisher=publisher)

    assert publisher.kwargs["files"][0].path.endswith("/2026/11/agent-operated-test-2/index.md")


def test_publish_rejects_asset_outside_generated_directory(tmp_path):
    settings = settings_for(tmp_path)
    job_dir = prepare_agent_job(settings, [], text="x", job_id="job-asset")
    (job_dir / "organized.json").write_text(json.dumps(organized()), encoding="utf-8")
    request_file = job_dir / "request.json"
    request = json.loads(request_file.read_text(encoding="utf-8"))
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"png")
    request["pipeline"]["generated_assets"] = [{"local_path": str(outside), "git_path": "assets/x.png"}]
    request_file.write_text(json.dumps(request), encoding="utf-8")

    with pytest.raises(ValueError, match="outside the generated directory"):
        publish_agent_job(settings, job_dir, publisher=FakePublisher())


def test_publish_rejects_tampered_original(tmp_path):
    attachment = png(tmp_path / "input.png")
    settings = settings_for(tmp_path)
    job_dir = prepare_agent_job(settings, [attachment], job_id="job-hash")
    (job_dir / "organized.json").write_text(json.dumps(organized()), encoding="utf-8")
    next((job_dir / "originals").iterdir()).write_text("changed", encoding="utf-8")

    with pytest.raises(ValueError, match="hash mismatch"):
        publish_agent_job(settings, job_dir, publisher=FakePublisher())


def test_repo_config_contract():
    settings = Settings.from_repo(REPO_ROOT)
    assert settings.journal_root == "operations/journal/documents"
    assert settings.commit_prefix == "note"
    assert ".pdf" in settings.allowed_extensions
    assert not (REPO_ROOT / ".gitattributes").exists() or "lfs" not in (REPO_ROOT / ".gitattributes").read_text()


@patch("doc2md.agent_workflow.shutil.which", return_value=None)
def test_doctor_requires_git_but_not_glab(which):
    with pytest.raises(RuntimeError, match="git"):
        doctor(Settings())
    which.assert_called_once_with("git")
