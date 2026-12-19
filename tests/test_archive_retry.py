"""Tests for retrying incomplete course archives."""

import json

import pytest

from e3_sdk.archive import ArchiveOptions, CourseArchiver
from e3_sdk.core.errors import E3Error
from e3_sdk.archive import exporter
from e3_sdk.domains.materials import build_course_materials


@pytest.mark.parametrize("failure", ["download", "domain"])
def test_incomplete_course_is_retried_even_without_updates(tmp_path, monkeypatch, failure):
    course = {
        "id": 10,
        "shortname": "1151.123456",
        "fullname": "1151.123456.Calculus",
        "categoryname": "1151",
    }
    monkeypatch.setattr(exporter, "get_enrolled_courses", lambda *a, **kw: [course])
    monkeypatch.setattr(exporter, "get_user_course_roles", lambda *a: [])
    monkeypatch.setattr(exporter, "get_course_materials", lambda *a: build_course_materials(10, []))
    monkeypatch.setattr(exporter, "get_updates_since", lambda *a: [])
    attempts = []

    class Archiver(CourseArchiver):
        def _archive_materials(self, parsed, course_dir, materials, report, commits):
            attempts.append(parsed.id)
            if len(attempts) == 1:
                if failure == "download":
                    report.files_failed += 1
                    report.warnings.append("Download failed")
                else:
                    raise E3Error("Unavailable")

        def _archive_announcements(self, *args):
            pass

        def _archive_assignments(self, *args):
            pass

    archiver = Archiver(
        object(),
        ArchiveOptions(tmp_path, include_site_news=False, include_quizzes=False,
                       include_grades=False, git_commit=False),
    )
    first = archiver.run()
    assert first.warnings
    second = archiver.run()
    assert attempts == [10, 10]
    assert second.courses_processed == 1
    state = json.loads((tmp_path / ".e3-archive-state.json").read_text())
    assert not state["courses"]["10"].get("needs_retry", False)

