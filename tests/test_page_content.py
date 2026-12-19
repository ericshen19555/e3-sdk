"""Tests for Moodle page content archives."""

from e3_sdk.archive import ArchiveOptions, CourseArchiver
from e3_sdk.archive import exporter
from e3_sdk.domains.materials import build_course_materials


def test_page_body_is_saved_with_local_images(tmp_path):
    class Client:
        base_url = "https://example.com"

        def call(self, function, params):
            assert function == "mod_page_get_pages_by_courses"
            assert params == {"courseids": [10]}
            return {"pages": [{
                "coursemodule": 20,
                "content": '<p>Chapter text <img src="https://example.com/pluginfile.php/1/figure.png"></p>',
            }]}

        def download_stream(self, url, dest, chunk_size):
            dest.write_bytes(b"image")
            return 5

    from types import SimpleNamespace

    materials = build_course_materials(10, [{"id": 1, "name": "Week", "modules": [
        {"id": 20, "modname": "page", "name": "Reading"}
    ]}])
    archiver = CourseArchiver(Client(), ArchiveOptions(tmp_path, git_commit=False))
    report = exporter.ArchiveReport(tmp_path)
    commits = []
    archiver._archive_pages(SimpleNamespace(id=10, title_zh="Calculus"), tmp_path, materials, report, commits)
    content = tmp_path / "materials/Week/20_Reading/content.md"
    assert "Chapter text" in content.read_text()
    assert "content_assets/figure.png" in content.read_text()
    assert (content.parent / "content_assets/figure.png").read_bytes() == b"image"
