"""Tests for refreshing modified archive files."""

import os

from e3_sdk.archive import ConcurrentDownloader, DownloadTask


def test_same_size_file_is_refreshed_when_remote_timestamp_changes(tmp_path):
    class Client:
        def download_stream(self, url, dest, chunk_size):
            dest.write_bytes(b"new!")
            return 4

    dest = tmp_path / "lecture.pdf"
    dest.write_bytes(b"old!")
    os.utime(dest, (100, 100))
    downloader = ConcurrentDownloader(Client(), max_workers=1)
    task = DownloadTask("https://example.com/lecture.pdf", dest, expected_size=4, modified_time=200)
    first = downloader.download_all([task])[0]
    assert first.status == "downloaded"
    assert dest.read_bytes() == b"new!"
    assert downloader.download_all([task])[0].status == "skipped"
