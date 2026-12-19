"""Tests for exporting teaching submissions."""

from types import SimpleNamespace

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
