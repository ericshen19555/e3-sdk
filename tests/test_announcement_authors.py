"""Tests for announcement author rendering in course archives."""

from types import SimpleNamespace

from e3_sdk.archive import ArchiveOptions, CourseArchiver, exporter


def test_announcement_authors_render_as_names(tmp_path, monkeypatch):
    monkeypatch.setattr(exporter, "get_course_announcements", lambda *a, **kw: {
        "news_discussions": [{
            "id": 12,
            "subject": "Notice",
            "forum_name": "News",
            "posts": [
                {"id": 1, "depth": 0, "author": {"fullname": "Dept / CS Alice", "id": 7},
                 "author_clean": "Alice", "message": "<p>Hello</p>"},
                {"id": 2, "depth": 1, "author": {"fullname": "Dept / CS Bob", "id": 8}},
                {"id": 3, "depth": 1, "userfullname": "Carol"},
                {"id": 4, "depth": 1, "author": {"id": 9}},
            ],
        }],
    })
    archiver = CourseArchiver(SimpleNamespace(base_url="https://example.com"), ArchiveOptions(tmp_path, git_commit=False))
    archiver._archive_announcements(
        SimpleNamespace(id=1, title_zh="Course", display_title="Course"), tmp_path / "course",
        exporter.ArchiveReport(tmp_path), [],
    )
    rendered = (tmp_path / "course/announcements/News/12_Notice.md").read_text()
    assert "## Alice (" in rendered
    assert "### Bob (" in rendered
    assert "### Carol (" in rendered
    assert "### Unknown (" in rendered
    assert "fullname" not in rendered
    assert "'id':" not in rendered
