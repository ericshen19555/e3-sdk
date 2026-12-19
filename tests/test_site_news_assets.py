"""Tests for site announcement attachments."""

from e3_sdk.archive import ArchiveOptions, CourseArchiver
from e3_sdk.archive import exporter


def test_site_news_assets_are_downloaded_and_linked(tmp_path, monkeypatch):
    class Client:
        base_url = "https://example.com"

        def download_stream(self, url, dest, chunk_size):
            dest.write_bytes(b"image")
            return 5

    monkeypatch.setattr(exporter, "get_site_news", lambda *a, **kw: [{
        "id": 12,
        "subject": "Notice",
        "posts": [{
            "id": 13,
            "parentid": 0,
            "message": '<p><img src="https://example.com/pluginfile.php/1/figure.png"></p>',
            "attachments": [{"filename": "notes.pdf", "fileurl": "https://example.com/pluginfile.php/2/notes.pdf"}],
        }],
    }])
    archiver = CourseArchiver(Client(), ArchiveOptions(tmp_path, git_commit=False))
    report = exporter.ArchiveReport(tmp_path)
    commits = []
    archiver._archive_site_news(report, commits)
    text = (tmp_path / "site_news/12_Notice.md").read_text()
    assert "assets/d_12/figure.png" in text
    assert "assets/d_12/notes.pdf" in text
    assert (tmp_path / "site_news/assets/d_12/figure.png").read_bytes() == b"image"
    assert (tmp_path / "site_news/assets/d_12/notes.pdf").read_bytes() == b"image"
    assert report.files_downloaded == 2
