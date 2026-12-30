# Copyright (c) 2026 e3-sdk Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Unit tests for e3_sdk.archive (HTML-MD, downloader, Git sync, exporter)."""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import requests

from e3_sdk.archive import (
    ArchiveOptions,
    ConcurrentDownloader,
    CourseArchiver,
    DownloadTask,
    GitArchive,
    PendingCommit,
    format_commit_subject,
    html_to_markdown,
)
from e3_sdk.core import MoodleClient


def test_html_to_markdown_cleans_and_rewrites() -> None:
    html = """
    <div style="color:red" class="msg">
      <style>.x{}</style>
      <h2>Notice</h2>
      <p>Read <a href="https://e3p.nycu.edu.tw/pluginfile.php/1/a.pdf">Slides</a> and https://nycu.edu.tw.</p>
      <p><img src="https://e3p.nycu.edu.tw/webservice/pluginfile.php/2/fig.png" alt="diagram"></p>
      <table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>
    </div>
    """
    md = html_to_markdown(
        html,
        base_url="https://e3p.nycu.edu.tw",
        asset_rewriter=lambda u: "assets/fig.png" if "fig.png" in u else "assets/a.pdf",
    )
    assert "## Notice" in md
    assert "[Slides](assets/a.pdf)" in md
    assert "![diagram](assets/fig.png)" in md
    assert "<https://nycu.edu.tw>" in md
    assert "| A | B |" in md
    assert ".x{}" not in md


def test_concurrent_downloader(tmp_path: Path) -> None:
    class _FakeClient:
        def download_stream(self, url: str, dest: Path, chunk_size: int = 1024) -> int:
            data = url.encode("utf-8")
            dest.write_bytes(data)
            return len(data)

    dl = ConcurrentDownloader(_FakeClient(), max_workers=2)
    tasks = [
        DownloadTask(url="https://example.com/a", dest_path=tmp_path / "doc.pdf"),
        DownloadTask(url="https://example.com/b", dest_path=tmp_path / "doc.pdf"),
    ]
    results = dl.download_all(tasks, deduplicate=True)
    assert [r.status for r in results] == ["downloaded", "downloaded"]
    assert results[0].task.dest_path.name == "doc.pdf"
    assert results[1].task.dest_path.name == "doc (1).pdf"


def test_git_archive_batched_commits(tmp_path: Path) -> None:
    assert format_commit_subject("微積分", "公告", "期末考時間") == "[微積分](公告): 期末考時間"
    repo = GitArchive(tmp_path / "repo")
    repo.init_if_needed()
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo.repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo.repo_dir, check=True)

    (repo.repo_dir / "a.md").write_text("hello\n", encoding="utf-8")
    (repo.repo_dir / "b.md").write_text("world\n", encoding="utf-8")
    shas = repo.commit_all_grouped(
        [
            PendingCommit(course="微積分", change_type="公告", message="第一則", paths=("a.md",)),
            PendingCommit(course="微積分", change_type="教材", message="講義", paths=("b.md",)),
        ]
    )
    assert len(shas) == 2
    log = subprocess.run(["git", "log", "--format=%s"], cwd=repo.repo_dir, capture_output=True, text=True, check=True)
    lines = log.stdout.splitlines()
    assert lines == ["[微積分](教材): 講義", "[微積分](公告): 第一則"]


def test_git_archive_commits_remaining_unicode_paths(tmp_path: Path) -> None:
    repo = GitArchive(tmp_path / "repo")
    repo.init_if_needed()
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo.repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo.repo_dir, check=True)
    subprocess.run(["git", "config", "core.quotepath", "true"], cwd=repo.repo_dir, check=True)
    course = repo.repo_dir / "1151" / "微積分甲(一)"
    course.mkdir(parents=True)
    (course / "course.json").write_text("{}\n", encoding="utf-8")

    assert "1151/微積分甲(一)/course.json" in repo.changed_paths()
    assert repo.commit_remaining() is not None
    assert repo.changed_paths() == []


def test_git_archive_stages_literal_paths(tmp_path: Path) -> None:
    repo = GitArchive(tmp_path / "repo")
    repo.init_if_needed()
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo.repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo.repo_dir, check=True)
    (repo.repo_dir / "[a].md").write_text("literal\n", encoding="utf-8")
    (repo.repo_dir / "a.md").write_text("other\n", encoding="utf-8")

    assert repo.commit_batch(PendingCommit("course", "materials", "update", ("[a].md",)))
    assert "a.md" in repo.changed_paths()
    assert "[a].md" not in repo.changed_paths()


def test_course_archiver_end_to_end(tmp_path: Path) -> None:
    class _StubArchiverClient:
        base_url = "https://e3p.nycu.edu.tw"
        token = "TOK"

        def get_site_info(self) -> dict[str, Any]:
            return {"userid": 7}

        def call(self, wsfunction: str, params: dict[str, Any] | None = None) -> Any:
            if wsfunction == "core_enrol_get_users_courses":
                return [
                    {
                        "id": 10,
                        "shortname": "1151.123456",
                        "fullname": "1151.123456.微積分 Calculus",
                        "categoryname": "115上學期",
                    },
                    {
                        "id": 11,
                        "shortname": "ICT.0112-01",
                        "fullname": "個人測試課程",
                        "categoryname": "測試區",
                    },
                ]
            if wsfunction == "core_user_get_course_user_profiles":
                return [{"roles": [{"shortname": "student"}]}]
            if wsfunction == "core_course_get_contents":
                return [
                    {
                        "id": 1,
                        "name": "Week 1",
                        "modules": [
                            {"id": 90, "instance": 1, "modname": "supervideo", "name": "Intro Video"},
                            {
                                "id": 91,
                                "instance": 2,
                                "modname": "resource",
                                "name": "Syllabus",
                                "contents": [
                                    {
                                        "filename": "syllabus.pdf",
                                        "filepath": "/",
                                        "fileurl": "https://e3p.nycu.edu.tw/webservice/pluginfile.php/1/syllabus.pdf",
                                        "filesize": 4,
                                    }
                                ],
                            },
                        ],
                    }
                ]
            if wsfunction == "mod_folder_get_folders_by_courses":
                return {"folders": []}
            if wsfunction == "mod_forum_get_forums_by_courses":
                return [{"id": 200, "type": "news", "name": "公告", "cmid": 5}]
            if wsfunction == "mod_forum_get_forum_discussions":
                return {"discussions": []}
            if wsfunction == "mod_assign_get_assignments":
                return {"courses": [{"id": 10, "assignments": []}]}
            if wsfunction == "mod_quiz_get_quizzes_by_courses":
                return {"quizzes": []}
            if wsfunction == "gradereport_user_get_grade_items":
                return {"usergrades": [{"gradeitems": [{"itemname": "Midterm", "itemtype": "manual", "gradeformatted": "88"}]}]}
            return {}

        def call_many_safe(self, reqs):
            return [{"ok": True, "data": self.call(fn, p)} for fn, p in reqs]

        def download_stream(self, url: str, dest: Path, chunk_size: int = 1024) -> int:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"PDF!")
            return 4

    out_dir = tmp_path / "archive"
    archiver = CourseArchiver(
        _StubArchiverClient(),
        ArchiveOptions(
            output_dir=out_dir,
            include_site_news=False,
            git_commit=False,
        ),
    )
    report = archiver.run()
    assert report.courses_processed == 1
    assert report.files_downloaded == 1
    assert report.supervideos_skipped == 1
    assert (out_dir / "1151" / "123456_微積分" / "materials" / "supervideos_skipped.md").exists()
    assert (out_dir / "1151" / "123456_微積分" / "grades" / "grades.md").exists()


def test_archive_preserves_dots_in_announcement_and_site_news_filenames(tmp_path: Path) -> None:
    class _StubDottedClient:
        base_url = "https://e3p.nycu.edu.tw"
        token = "TOK"

        def get_site_info(self) -> dict[str, Any]:
            return {"userid": 7}

        def call(self, wsfunction: str, params: dict[str, Any] | None = None) -> Any:
            if wsfunction == "core_enrol_get_users_courses":
                return [
                    {
                        "id": 10,
                        "shortname": "1151.123456",
                        "fullname": "1151.123456.微積分 Calculus",
                        "categoryname": "115上學期",
                    }
                ]
            if wsfunction == "core_user_get_course_user_profiles":
                return [{"roles": [{"shortname": "student"}]}]
            if wsfunction == "core_course_get_contents":
                return []
            if wsfunction == "mod_folder_get_folders_by_courses":
                return {"folders": []}
            if wsfunction == "mod_assign_get_assignments":
                return {"courses": [{"id": 10, "assignments": []}]}
            if wsfunction == "mod_forum_get_forums_by_courses":
                return [{"id": 200, "type": "news", "name": "公告", "cmid": 5}]
            if wsfunction == "mod_forum_get_forum_discussions":
                forum_id = (params or {}).get("forumid")
                if forum_id == 1:
                    return {
                        "discussions": [
                            {"discussion": 501, "subject": "v2.0 Maintenance", "created": 1700000000},
                        ]
                    }
                return {
                    "discussions": [
                        {"discussion": 101, "subject": "HW 1.1 Notice", "created": 1700000000},
                        {"discussion": 102, "subject": "HW 1.2 Notice", "created": 1700000001},
                    ]
                }
            if wsfunction == "mod_forum_get_discussion_posts":
                did = (params or {}).get("discussionid")
                return {
                    "posts": [
                        {"id": did, "parentid": 0, "userfullname": "Teacher", "message": "<p>body</p>", "created": 1700000000}
                    ]
                }
            return {}

        def call_many_safe(self, reqs):
            return [{"ok": True, "data": self.call(fn, p)} for fn, p in reqs]

    out_dir = tmp_path / "archive"
    archiver = CourseArchiver(
        _StubDottedClient(),
        ArchiveOptions(
            output_dir=out_dir,
            include_quizzes=False,
            include_grades=False,
            include_site_news=True,
            git_commit=False,
        ),
    )
    archiver.run()
    ann_dir = out_dir / "1151" / "123456_微積分" / "announcements" / "公告"
    assert (ann_dir / "101_HW 1.1 Notice.md").exists()
    assert (ann_dir / "102_HW 1.2 Notice.md").exists()
    assert (out_dir / "site_news" / "501_v2.0 Maintenance.md").exists()


def test_concurrent_downloader_uses_thread_local_sessions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lock = threading.Lock()
    barrier = threading.Barrier(3)
    seen_by_thread: dict[int, requests.Session] = {}
    closed: list[requests.Session] = []
    orig_close = requests.Session.close

    class _StreamResponse:
        def __init__(self, body: bytes) -> None:
            self.ok = True
            self.status_code = 200
            self.headers = {"Content-Type": "application/octet-stream", "Content-Length": str(len(body))}
            self._body = body

        def iter_content(self, chunk_size: int = 1024):
            yield self._body

        def __enter__(self) -> _StreamResponse:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    def fake_get(
        self: requests.Session,
        url: str,
        stream: bool = False,
        timeout: float | None = None,
        headers: Any = None,
    ) -> _StreamResponse:
        tid = threading.get_ident()
        with lock:
            seen_by_thread[tid] = self
        barrier.wait(timeout=5.0)
        return _StreamResponse(url.encode("utf-8"))

    def fake_close(self: requests.Session) -> None:
        with lock:
            closed.append(self)
        orig_close(self)

    monkeypatch.setattr(requests.Session, "get", fake_get)
    monkeypatch.setattr(requests.Session, "close", fake_close)

    client = MoodleClient("https://e3p.nycu.edu.tw", token="TOK")
    downloader = ConcurrentDownloader(client, max_workers=3)
    tasks = [
        DownloadTask(url=f"https://e3p.nycu.edu.tw/file-{i}.bin", dest_path=tmp_path / f"file-{i}.bin")
        for i in range(3)
    ]
    results = downloader.download_all(tasks)
    assert [r.status for r in results] == ["downloaded", "downloaded", "downloaded"]

    assert len(seen_by_thread) == 3
    worker_sessions = set(seen_by_thread.values())
    assert len(worker_sessions) == 3
    assert client._session not in worker_sessions

    client.close()
    assert set(closed) == worker_sessions | {client._session}
    assert len(closed) == 4


def test_archive_sanitizes_traversal_server_ids(tmp_path: Path) -> None:
    malicious_id = "../../escape"
    long_cjk_attempt = "測" * 100
    att_url = "https://e3p.nycu.edu.tw/webservice/pluginfile.php/1/note.txt"

    class _StubTraversalClient:
        base_url = "https://e3p.nycu.edu.tw"
        token = "TOK"

        def get_site_info(self) -> dict[str, Any]:
            return {"userid": 7}

        def call(self, wsfunction: str, params: dict[str, Any] | None = None) -> Any:
            if wsfunction == "core_enrol_get_users_courses":
                return [
                    {
                        "id": 10,
                        "shortname": "1151.123456",
                        "fullname": "1151.123456.微積分 Calculus",
                        "categoryname": "115上學期",
                    }
                ]
            if wsfunction == "core_user_get_course_user_profiles":
                return [{"roles": [{"shortname": "student"}]}]
            if wsfunction == "core_course_get_contents":
                return []
            if wsfunction == "mod_folder_get_folders_by_courses":
                return {"folders": []}
            if wsfunction == "mod_assign_get_assignments":
                return {"courses": [{"id": 10, "assignments": []}]}
            if wsfunction == "mod_quiz_get_quizzes_by_courses":
                return {"quizzes": [{"id": 5, "course": 10, "coursemodule": 50, "name": "Midterm"}]}
            if wsfunction == "mod_quiz_get_user_attempts":
                return {
                    "attempts": [
                        {"id": 42, "attempt": malicious_id, "state": "finished"},
                        {"id": None, "attempt": "", "state": "inprogress"},
                        {"id": 43, "attempt": long_cjk_attempt, "state": "finished"},
                    ]
                }
            if wsfunction == "mod_quiz_get_user_best_grade":
                return {"hasgrade": True, "grade": 90}
            if wsfunction == "mod_quiz_get_attempt_review":
                return {"grade": 90, "attempt": {"id": (params or {}).get("attemptid")}, "questions": []}
            return {}

        def call_many_safe(self, reqs: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
            return [{"ok": True, "data": self.call(fn, p)} for fn, p in reqs]

        def download_stream(self, url: str, dest: Path, chunk_size: int = 1024) -> int:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"ok")
            return 2

    out_dir = tmp_path / "archive"
    archiver = CourseArchiver(
        _StubTraversalClient(),
        ArchiveOptions(
            output_dir=out_dir,
            include_quizzes=True,
            include_grades=False,
            include_site_news=True,
            git_commit=False,
        ),
    )

    ann_payload = {
        "news_discussions": [
            {
                "discussion": malicious_id,
                "subject": "Notice",
                "forum_name": "公告",
                "created": 1700000000,
                "posts": [
                    {
                        "id": 1,
                        "parentid": 0,
                        "userfullname": "Teacher",
                        "message": "<p>body</p>",
                        "created": 1700000000,
                        "attachments": [{"filename": "note.txt", "fileurl": att_url, "filesize": 2}],
                    }
                ],
            }
        ],
        "qa_discussions": [],
    }
    site_news_payload = [
        {
            "discussion": malicious_id,
            "subject": "Site Notice",
            "created": 1700000000,
            "posts": [
                {
                    "id": 2,
                    "parentid": 0,
                    "message": "<p>site</p>",
                    "attachments": [{"filename": "note.txt", "fileurl": att_url, "filesize": 2}],
                }
            ],
        }
    ]

    # Upstream domains/announcements.py coerces IDs to int when all_pages=True;
    # patch at the importer boundary to test exporter defense-in-depth directly.
    with (
        patch("e3_sdk.archive.exporter.get_course_announcements", autospec=True, return_value=ann_payload),
        patch("e3_sdk.archive.exporter.get_site_news", autospec=True, return_value=site_news_payload),
    ):
        report = archiver.run()

    assert report.files_failed == 0
    assert report.files_downloaded == 2

    all_files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert all_files
    resolved_out = out_dir.resolve()
    for path in all_files:
        assert path.resolve().is_relative_to(resolved_out), f"Escaped output_dir: {path}"
        assert len(path.name.encode("utf-8")) <= 255

    ann_dir = out_dir / "1151" / "123456_微積分" / "announcements" / "公告"
    assert (ann_dir / "assets" / "d_.._.._escape" / "note.txt").exists()
    assert (ann_dir / ".._.._escape_Notice.md").exists()

    sn_dir = out_dir / "site_news"
    assert (sn_dir / "assets" / "d_.._.._escape" / "note.txt").exists()
    assert (sn_dir / ".._.._escape_Site Notice.md").exists()

    q_dir = out_dir / "1151" / "123456_微積分" / "quizzes" / "5_Midterm"
    assert (q_dir / "attempt_.._.._escape.json").exists()
    assert (q_dir / "attempt_.._.._escape_review.json").exists()
    assert (q_dir / "attempt_unknown.json").exists()
    long_attempts = [p for p in q_dir.glob("attempt_*.json") if p.name not in {
        "attempt_.._.._escape.json",
        "attempt_.._.._escape_review.json",
        "attempt_unknown.json",
    }]
    assert len(long_attempts) == 2
    assert all(len(p.name.encode("utf-8")) <= 220 for p in long_attempts)


def test_archive_assignment_feedback_dict_and_files(tmp_path: Path) -> None:
    fb_url = "https://e3p.nycu.edu.tw/webservice/pluginfile.php/468043/assignfeedback_file/feedback_files/1444295/05-4.pdf"

    class _StubAssignClient:
        base_url = "https://e3p.nycu.edu.tw"
        token = "TOK"

        def get_site_info(self) -> dict[str, Any]:
            return {"userid": 7}

        def call(self, wsfunction: str, params: dict[str, Any] | None = None) -> Any:
            if wsfunction == "core_enrol_get_users_courses":
                return [
                    {
                        "id": 25287,
                        "shortname": "1151.515509",
                        "fullname": "1151.515509.計算機網路概論 Intro. to Computer Networks",
                        "categoryname": "115上學期",
                    }
                ]
            if wsfunction == "core_user_get_course_user_profiles":
                return [{"roles": [{"shortname": "student"}]}]
            if wsfunction == "core_course_get_contents":
                return []
            if wsfunction == "mod_folder_get_folders_by_courses":
                return {"folders": []}
            if wsfunction == "mod_assign_get_assignments":
                return {
                    "courses": [
                        {
                            "id": 25287,
                            "assignments": [
                                {"id": 51352, "cmid": 99, "course": 25287, "name": "Final - graded answer sheets", "nosubmissions": 1, "duedate": 0}
                            ],
                        }
                    ]
                }
            if wsfunction == "mod_assign_get_submission_status":
                return {
                    "lastattempt": {"graded": False, "gradingstatus": "notgraded"},
                    "feedback": {
                        "grade": {"id": 1444295, "assignment": 51352, "grade": None},
                        "gradefordisplay": None,
                        "gradeddate": 1798616401,
                        "plugins": [
                            {"type": "comments", "editorfields": [{"text": "<p>Checked sheet</p>"}]},
                            {"type": "editpdf", "fileareas": [{"area": "pages", "files": [{"filename": "image_page0.png", "fileurl": "https://e3p.nycu.edu.tw/page0.png", "filesize": 5571}]}]},
                            {"type": "file", "fileareas": [{"area": "feedback_files", "files": [{"filename": "05-4.pdf", "fileurl": fb_url, "filesize": 12}]}]},
                        ],
                    },
                }
            return {}

        def call_many_safe(self, reqs: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
            return [{"ok": True, "data": self.call(fn, p)} for fn, p in reqs]

        def download_stream(self, url: str, dest: Path, chunk_size: int = 1024) -> int:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"%PDF-1.4 ok\n")
            return 12

    out_dir = tmp_path / "archive"
    archiver = CourseArchiver(
        _StubAssignClient(),
        ArchiveOptions(
            output_dir=out_dir,
            include_quizzes=False,
            include_grades=False,
            include_site_news=False,
            git_commit=False,
        ),
    )
    report = archiver.run()
    assert report.files_failed == 0
    assert report.files_downloaded == 1

    a_dir = out_dir / "1151" / "515509_計算機網路概論" / "assignments" / "51352_Final - graded answer sheets"
    assert (a_dir / "feedback_files" / "05-4.pdf").exists()
    assert not (a_dir / "feedback_files" / "image_page0.png").exists()
    md = (a_dir / "assignment.md").read_text(encoding="utf-8")
    assert "{'grade'" not in md
    assert "Checked sheet" in md
    assert "[05-4.pdf](feedback_files/05-4.pdf)" in md
