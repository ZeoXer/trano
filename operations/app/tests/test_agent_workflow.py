import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from pydantic import ValidationError

from doc2md.agent_workflow import doctor, prepare_agent_job, publish_agent_job, validate_agent_job
from doc2md.config import Settings
from doc2md.models import PublishResult


class FakePublisher:
    def __init__(self) -> None:
        self.kwargs = None

    def publish(self, **kwargs):
        self.kwargs = kwargs
        return PublishResult(
            branch="docs/agent-job123",
            commit_sha="abc123",
            merge_request_url="https://gitlab.example/mr/1",
        )


def organized(category: str = "reference") -> dict:
    return {
        "title": "Agent operated test",
        "summary": "整理摘要",
        "category": category,
        "tags": ["agent-test"],
        "key_points": ["重點"],
        "decisions": [],
        "checklist_items": [],
        "action_items": [],
        "risks": [],
        "source_notes": ["本機測試"],
    }


class AgentWorkflowTests(TestCase):
    def test_prepare_creates_agent_job_with_private_original_copy(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "input.csv"
            source.write_text("message\noperation log\n", encoding="utf-8")
            settings = Settings(work_dir=root / "work")

            job_dir = prepare_agent_job(
                settings,
                [source],
                message_text="測試脈絡",
                job_id="job123",
                created_at="2026-08-21T00:00:00+00:00",
            )

            self.assertTrue((job_dir / "AGENT_TASK.md").is_file())
            self.assertTrue((job_dir / "extracted.md").is_file())
            self.assertTrue((job_dir / "organized-document.schema.json").is_file())
            self.assertTrue((job_dir / "organized.template.json").is_file())
            self.assertTrue((job_dir / "originals" / "01-input.csv").is_file())
            self.assertIn("operation log", (job_dir / "extracted.md").read_text())
            request = json.loads((job_dir / "request.json").read_text())
            self.assertEqual(
                request["message"]["files"][0]["local_path"],
                str((job_dir / "originals" / "01-input.csv").resolve()),
            )
            self.assertEqual(request["originals"][0]["name"], "input.csv")

    def test_validate_rejects_unknown_category(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "input.csv"
            source.write_text("message\noperation log\n", encoding="utf-8")
            job_dir = prepare_agent_job(
                Settings(work_dir=root / "work"), [source], job_id="job123"
            )
            (job_dir / "organized.json").write_text(
                json.dumps(organized("made-up"), ensure_ascii=False), encoding="utf-8"
            )

            with self.assertRaises(ValidationError):
                validate_agent_job(job_dir)

    def test_publish_uses_shared_agent_contract_and_cleans_job(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "input.csv"
            source.write_text("message\noperation log\n", encoding="utf-8")
            settings = Settings(work_dir=root / "work", journal_root="journal/documents")
            job_dir = prepare_agent_job(
                settings,
                [source],
                source_url="https://example.slack.com/thread",
                job_id="job123456789",
                created_at="2026-08-21T00:00:00+00:00",
            )
            (job_dir / "organized.json").write_text(
                json.dumps(organized(), ensure_ascii=False), encoding="utf-8"
            )
            publisher = FakePublisher()

            result = publish_agent_job(settings, job_dir, publisher=publisher)

            self.assertEqual(result.merge_request_url, "https://gitlab.example/mr/1")
            self.assertEqual(publisher.kwargs["branch_prefix"], "docs/operation-log")
            self.assertIn("Raw attachments saved: `true`", publisher.kwargs["description"])
            self.assertIn("lfs_bypassed: `true`", publisher.kwargs["description"])
            self.assertIn("ordinary Git blobs", publisher.kwargs["description"])
            paths = [item.path for item in publisher.kwargs["files"]]
            self.assertTrue(any(path.endswith("/index.md") for path in paths))
            self.assertTrue(any(path.endswith("/source.md") for path in paths))
            self.assertTrue(any(path.endswith("01-input.csv") for path in paths))
            metadata_file = next(item for item in publisher.kwargs["files"] if item.path.endswith("metadata.json"))
            metadata = json.loads(metadata_file.content)
            self.assertEqual(metadata["agent"]["model"], "repo-agent")
            self.assertEqual(metadata["agent"]["prompt_version"], "organizing-rules-v1")
            self.assertTrue(metadata["output"]["raw_attachments_saved"])
            self.assertEqual(metadata["output"]["binary_storage"], "git_blob")
            self.assertTrue(metadata["output"]["lfs_bypassed"])
            self.assertEqual(metadata["source"]["type"], "slack_thread")
            self.assertEqual(
                metadata["source"]["slack_permalink"],
                "https://example.slack.com/thread",
            )
            self.assertFalse(job_dir.exists())

    def test_publish_rejects_asset_outside_generated_directory(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "input.csv"
            source.write_text("message\noperation log\n", encoding="utf-8")
            settings = Settings(work_dir=root / "work")
            job_dir = prepare_agent_job(settings, [source], job_id="job123")
            (job_dir / "organized.json").write_text(
                json.dumps(organized(), ensure_ascii=False), encoding="utf-8"
            )
            request_file = job_dir / "request.json"
            request = json.loads(request_file.read_text())
            request["pipeline"]["generated_assets"] = [
                {"local_path": str(source), "git_path": "assets/input.csv"}
            ]
            request_file.write_text(json.dumps(request), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "outside the generated directory"):
                publish_agent_job(settings, job_dir, publisher=FakePublisher())

            self.assertTrue(job_dir.exists())

    def test_repo_config_contract(self) -> None:
        settings = Settings.from_repo()
        self.assertEqual(settings.target_branch, "master")
        self.assertEqual(settings.binary_storage, "git_blob")
        self.assertEqual(
            settings.allowed_extensions,
            {".pdf", ".pptx", ".docx", ".xlsx", ".csv",
             ".png", ".jpg", ".jpeg", ".gif", ".webp"},
        )

    @patch("subprocess.run")
    @patch("doc2md.agent_workflow.shutil.which", return_value="/usr/bin/tool")
    def test_doctor_does_not_probe_git_lfs(self, _which, run) -> None:
        doctor(Settings())

        run.assert_not_called()

    def test_repo_binary_attributes_disable_lfs(self) -> None:
        settings = Settings.from_repo()
        paths = [
            "operations/journal/documents/example/originals/file.pptx",
            "operations/journal/documents/example/assets/image.png",
        ]
        result = subprocess.run(
            ["git", "check-attr", "filter", "--", *paths],
            cwd=settings.repo_root,
            check=True,
            text=True,
            stdout=subprocess.PIPE,
        )

        self.assertNotIn(": filter: lfs", result.stdout)

    def test_prepare_rejects_unsupported_extension_before_conversion(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "notes.txt"
            source.write_text("not allowed", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "不支援的附件格式"):
                prepare_agent_job(Settings(work_dir=root / "work"), [source])

    def test_prepare_supports_thread_without_attachment(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            job_dir = prepare_agent_job(
                Settings(work_dir=root / "work"),
                [],
                message_text="Alice: root\nBob: reply",
                source_url="https://example.slack.com/thread",
                job_id="threadjob",
            )
            self.assertIn("Alice: root", (job_dir / "extracted.md").read_text())
            request = json.loads((job_dir / "request.json").read_text())
            self.assertEqual(request["source_type"], "slack_thread")

def test_prepare_pdf_contains_anydoc_text_and_original_model_path(text_pdf, tmp_path) -> None:
    job_dir = prepare_agent_job(
        Settings(work_dir=tmp_path / "work"),
        [text_pdf],
        job_id="pdfjob",
        created_at="2026-08-21T00:00:00+00:00",
    )

    assert "Operation PDF source text" in (job_dir / "extracted.md").read_text()
    request = json.loads((job_dir / "request.json").read_text())
    assert request["pipeline"]["model_files"] == ["originals/01-searchable.pdf"]
    assert not (job_dir / text_pdf.name).exists()
    assert (job_dir / "originals" / "01-searchable.pdf").is_file()
