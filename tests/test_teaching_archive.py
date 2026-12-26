"""Tests for exporting teaching submissions."""

from types import SimpleNamespace
from unittest.mock import patch

from e3_sdk.archive import ArchiveOptions, CourseArchiver
from e3_sdk.archive import exporter


def test_staff_submission_files_are_saved(tmp_path, monkeypatch):
    class Client:
        base_url = "https://example.com"

        def download_stream(self, url, dest, chunk_size):
            dest.write_bytes(b"work")
            return 4

    monkeypatch.setattr(exporter, "get_course_assignments", lambda *a, **kw: [{"id": 4, "name": "HW"}])

    def bundle(client, course_id, assign_id, *, fetch_statuses=False):
        assert fetch_statuses
        return {"participants": [{
            "id": 8, "student_id": "S8", "fullname": "Alice",
            "submitted_files": [{"filename": "answer.pdf", "fileurl": "https://example.com/answer.pdf"}],
            "online_text": "<p>My answer</p>",
        }]}

    monkeypatch.setattr(exporter, "get_assignment_teaching_bundle", bundle)
    archiver = CourseArchiver(Client(), ArchiveOptions(tmp_path, git_commit=False))
    report = exporter.ArchiveReport(tmp_path)
    archiver._archive_assignments(SimpleNamespace(id=10, title_zh="Calculus"), tmp_path, True, report, [])
    files = list((tmp_path / "assignments/4_HW/teaching").rglob("answer.pdf"))
    assert len(files) == 1
    assert files[0].read_bytes() == b"work"
    assert "My answer" in next((tmp_path / "assignments/4_HW/teaching").rglob("submission.md")).read_text()


def test_staff_submission_deduplicates_embedded_assets_across_text_and_feedback(tmp_path):
    student_url = "https://example.com/webservice/pluginfile.php/10/mod_assign/onlinetext/1/image.png"
    feedback_url = "https://example.com/webservice/pluginfile.php/10/assignfeedback_comments/1/image.png"
    payloads = {student_url: b"student-img", feedback_url: b"teacher-img"}

    class Client:
        base_url = "https://example.com"

        def download_stream(self, url, dest, chunk_size):
            data = payloads[url]
            dest.write_bytes(data)
            return len(data)

    bundle_payload = {
        "participants": [{
            "id": 8,
            "student_id": "S8",
            "fullname": "Alice",
            "online_text": f'<p><img src="{student_url}" alt="student"></p>',
            "feedback_comment": f'<p><img src="{feedback_url}" alt="feedback"></p>',
        }]
    }

    with (
        patch.object(exporter, "get_course_assignments", autospec=True, return_value=[{"id": 4, "name": "HW"}]),
        patch.object(exporter, "get_assignment_teaching_bundle", autospec=True, return_value=bundle_payload) as mock_bundle,
    ):
        archiver = CourseArchiver(Client(), ArchiveOptions(tmp_path, git_commit=False))
        report = exporter.ArchiveReport(tmp_path)
        archiver._archive_assignments(SimpleNamespace(id=10, title_zh="Calculus"), tmp_path, True, report, [])

    assert mock_bundle.call_args.kwargs.get("fetch_statuses") is True
    assert report.files_downloaded == 2
    assert report.files_failed == 0

    assets_dir = next((tmp_path / "assignments/4_HW/teaching").rglob("assets"))
    assert sorted(p.name for p in assets_dir.iterdir()) == ["image (1).png", "image.png"]
    assert (assets_dir / "image.png").read_bytes() == b"student-img"
    assert (assets_dir / "image (1).png").read_bytes() == b"teacher-img"

    md = next((tmp_path / "assignments/4_HW/teaching").rglob("submission.md")).read_text()
    assert "![student](assets/image.png)" in md
    assert "![feedback](assets/image (1).png)" in md
