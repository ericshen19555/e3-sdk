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


def test_forum_post_attachment_url_fallback_and_normalization(tmp_path, monkeypatch):
    from e3_sdk.domains.announcements import get_discussion_posts

    raw_att = {"filename": "slides.pdf", "url": "https://example.com/pluginfile.php/9/slides.pdf"}

    class PostsClient:
        base_url = "https://example.com"

        def call(self, wsfunction, params=None):
            assert wsfunction == "mod_forum_get_discussion_posts"
            return {
                "posts": [
                    {
                        "id": 99,
                        "parentid": 0,
                        "timecreated": 1700000000,
                        "userfullname": "Teacher",
                        "message": "<p>Attached</p>",
                        "attachments": [raw_att],
                    }
                ]
            }

        def download_stream(self, url, dest, chunk_size):
            dest.write_bytes(b"pdf")
            return 3

    threads = get_discussion_posts(PostsClient(), 99)
    assert threads[0]["attachments"][0]["fileurl"] == "https://example.com/pluginfile.php/9/slides.pdf"
    # Raw caller attachment dict must not be mutated in place.
    assert "fileurl" not in raw_att

    # Exporter also falls back from fileurl to url for unnormalized payloads.
    monkeypatch.setattr(exporter, "get_site_news", lambda *a, **kw: [{
        "id": 15,
        "subject": "UrlOnly",
        "posts": [{
            "id": 16,
            "parentid": 0,
            "message": "<p>Body</p>",
            "attachments": [{"filename": "url_only.pdf", "url": "https://example.com/pluginfile.php/3/url_only.pdf"}],
        }],
    }])
    archiver = CourseArchiver(PostsClient(), ArchiveOptions(tmp_path, git_commit=False))
    report = exporter.ArchiveReport(tmp_path)
    archiver._archive_site_news(report, [])
    text = (tmp_path / "site_news/15_UrlOnly.md").read_text()
    assert "assets/d_15/url_only.pdf" in text
    assert (tmp_path / "site_news/assets/d_15/url_only.pdf").read_bytes() == b"pdf"
    assert report.files_downloaded == 1
