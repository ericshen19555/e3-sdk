"""Tests for archiving material descriptions."""

from e3_sdk.archive import ArchiveOptions, CourseArchiver
from e3_sdk.archive import exporter


def test_material_page_and_label_descriptions_are_archived(tmp_path):
    from types import SimpleNamespace

    from e3_sdk.domains.materials import build_course_materials

    materials = build_course_materials(10, [{
        "id": 1, "name": "Week 1", "modules": [
            {"id": 20, "modname": "page", "name": "Reading", "description": "<p>Read chapter one.</p>"},
            {"id": 21, "modname": "label", "name": "Notice", "description": "<p>Bring notes.</p>"},
        ],
    }])
    archiver = CourseArchiver(
        SimpleNamespace(base_url="https://example.com"),
        ArchiveOptions(tmp_path, git_commit=False),
    )
    parsed = SimpleNamespace(title_zh="Calculus")
    report = exporter.ArchiveReport(tmp_path)
    commits = []
    archiver._archive_materials(parsed, tmp_path, materials, report, commits)
    assert "Read chapter one." in (tmp_path / "materials/Week 1/20_Reading/intro.md").read_text()
    assert "Bring notes." in (tmp_path / "materials/Week 1/21_Notice/intro.md").read_text()
