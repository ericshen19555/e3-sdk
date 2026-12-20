"""Tests for archive course selection and configuration."""

import subprocess
import sys

import pytest

from e3_sdk.archive import ArchiveOptions, CourseArchiver
from e3_sdk.archive import exporter
from e3_sdk.cli import build_parser


def test_archive_excludes_courses_before_sync(tmp_path, monkeypatch):
    courses = [{"id": 1}, {"id": 2}, {"id": 3}]
    monkeypatch.setattr(exporter, "get_enrolled_courses", lambda *a, **kw: courses)
    seen = []

    class StopAfterSelection(CourseArchiver):
        def _emit_event(self, payload):
            if payload["type"] == "course_start":
                seen.append(payload["course"])
                raise StopIteration

    # Inspect selection through the first course event without making network calls.
    courses[0].update(shortname="one", fullname="One")
    courses[1].update(shortname="two", fullname="Two")
    courses[2].update(shortname="three", fullname="Three")
    archiver = StopAfterSelection(object(), ArchiveOptions(
        tmp_path, course_ids=[1, 2], exclude_course_ids=[1],
        include_site_news=False, git_commit=False,
    ))
    with pytest.raises(StopIteration):
        archiver.run()
    assert seen == ["Two"]


def test_cli_accepts_archive_config_and_exclusions(tmp_path):
    config = tmp_path / "archive.toml"
    config.write_text("[archive]\ninclude_course_ids = [1, 2]\nexclude_course_ids = [2]\n")
    args = build_parser().parse_args(["archive", "--config", str(config), "--exclude-course-id", "3"])
    assert args.config == config
    assert args.exclude_course_id == [3]


def test_sdk_core_import_does_not_load_archive():
    result = subprocess.run(
        [sys.executable, "-c", "import sys, e3_sdk.core; assert 'e3_sdk.archive' not in sys.modules"],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_config_and_cli_selection_precedence(tmp_path, monkeypatch):
    from contextlib import nullcontext

    from e3_sdk import cli
    from e3_sdk.archive import ArchiveReport

    config = tmp_path / "archive.toml"
    config.write_text(
        '[archive]\noutput_dir = "courses"\nmax_workers = 2\n'
        'include_course_ids = [1, 2]\nexclude_course_ids = [2]\ninclude_grades = false\n'
    )
    captured = []
    monkeypatch.setattr(cli, "_resolve_client", lambda args: nullcontext(object()))

    def run(client, options, **kwargs):
        captured.append(options)
        return ArchiveReport(options.output_dir)

    monkeypatch.setattr(cli, "run_archive_with_ui", run)
    args = build_parser().parse_args([
        "archive", "--config", str(config), "--course-id", "3",
        "--exclude-course-id", "4", "--workers", "5", "--quiet",
    ])
    assert cli._cmd_archive(args) == 0
    options = captured[0]
    assert options.output_dir == tmp_path / "courses"
    assert options.max_workers == 5
    assert options.course_ids == [3]
    assert options.exclude_course_ids == [2, 4]
    assert options.include_grades is False


@pytest.mark.parametrize("contents", [
    '[archive]\nexclude_course_ids = [true]\n',
    '[archive]\nmax_workers = 0\n',
    '[archive]\nunknown_option = true\n',
    '[other]\ninclude_course_ids = [1]\n',
])
def test_invalid_config_is_rejected(tmp_path, contents):
    from e3_sdk.archive.config import load_archive_config

    config = tmp_path / "archive.toml"
    config.write_text(contents)
    with pytest.raises(ValueError):
        load_archive_config(config)


def test_archive_path_matches_legacy_layout():
    from e3_sdk.archive.paths import build_archive_path
    from e3_sdk.domains.courses import parse_course

    for raw in [
        {"id": 1, "shortname": "1151.515505", "fullname": "1151.515505.演算法概論"},
        {"id": 2, "shortname": "GEEOC2022", "fullname": "性別平等教育線上課程"},
        {"id": 3, "shortname": "ICT.0112-01", "fullname": "Test"},
    ]:
        course = parse_course(raw)
        assert build_archive_path(course) == course.archive_path


def test_empty_allowlist_selects_no_courses():
    from e3_sdk.archive.policy import select_courses

    courses = [{"id": 1}, {"id": 2}]
    assert select_courses(courses) == courses
    assert select_courses(courses, []) == []
    assert select_courses(courses, [1, 2], [2]) == [{"id": 1}]


def test_archive_does_not_commit_unrelated_local_files(tmp_path, monkeypatch):
    from e3_sdk.archive.git_sync import GitArchive

    repo = GitArchive(tmp_path)
    repo.init_if_needed()
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True)
    repo.commit_remaining()
    (tmp_path / "excluded").mkdir()
    (tmp_path / "excluded" / "notes.md").write_text("Local notes")
    monkeypatch.setattr(exporter, "get_enrolled_courses", lambda *a, **kw: [{"id": 2}])

    report = CourseArchiver(object(), ArchiveOptions(
        tmp_path, include_site_news=False, exclude_course_ids=[2],
    )).run()
    assert report.commits == []
    assert "excluded/notes.md" in repo.changed_paths()


def test_batch_commit_preserves_unrelated_staged_changes(tmp_path):
    from e3_sdk.archive.git_sync import GitArchive, PendingCommit

    repo = GitArchive(tmp_path)
    repo.init_if_needed()
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True)
    repo.commit_remaining()
    (tmp_path / "manual.md").write_text("Manual")
    subprocess.run(["git", "add", "manual.md"], cwd=tmp_path, check=True)
    (tmp_path / "course.md").write_text("Course")
    repo.commit_batch(PendingCommit("course", "materials", "update", ("course.md",)))
    changed = subprocess.check_output(["git", "diff", "--cached", "--name-only"], cwd=tmp_path, text=True)
    assert changed.splitlines() == ["manual.md"]


def test_course_metadata_is_committed_without_unrelated_files(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True)
    monkeypatch.setattr(exporter, "get_enrolled_courses", lambda *a, **kw: [
        {"id": 1, "shortname": "1151.515505", "fullname": "1151.515505.Algorithms"},
    ])
    monkeypatch.setattr(exporter, "get_user_course_roles", lambda *a: ["student"])
    monkeypatch.setattr(exporter, "get_course_materials", lambda *a: None)

    class MetadataArchiver(CourseArchiver):
        def _archive_materials(self, *args):
            pass

        def _archive_pages(self, *args):
            pass

        def _archive_announcements(self, *args):
            pass

        def _archive_assignments(self, *args):
            pass

    archiver = MetadataArchiver(object(), ArchiveOptions(
        tmp_path, incremental=False, include_site_news=False,
        include_quizzes=False, include_grades=False,
    ))
    first = archiver.run()
    assert first.courses_processed == 1
    tracked = subprocess.check_output(["git", "ls-files"], cwd=tmp_path, text=True).splitlines()
    assert ".gitignore" in tracked
    assert any(path.endswith("/course.json") for path in tracked)
    (tmp_path / "manual.md").write_text("Local")
    subprocess.run(["git", "add", "manual.md"], cwd=tmp_path, check=True)
    second = archiver.run()
    assert second.commits == []
    staged = subprocess.check_output(["git", "diff", "--cached", "--name-only"], cwd=tmp_path, text=True)
    assert staged.splitlines() == ["manual.md"]


def test_repository_exclusions_cannot_be_overridden_by_allowlist(tmp_path, monkeypatch):
    import json

    from e3_sdk.archive.git_sync import GitArchive

    repo = GitArchive(tmp_path)
    repo.init_if_needed()
    (tmp_path / ".git" / "e3-archive-policy.toml").write_text(
        "[archive]\nexclude_course_ids = [1, 2]\n"
    )
    state_path = tmp_path / ".git" / "e3-archive-state.json"
    state_path.write_text(json.dumps({"courses": {"1": {"last_sync": 10}, "3": {"last_sync": 20}}}))
    monkeypatch.setattr(exporter, "get_enrolled_courses", lambda *a, **kw: [
        {"id": 1, "shortname": "one", "fullname": "One"},
        {"id": 2, "shortname": "two", "fullname": "Two"},
    ])
    events = []
    result = CourseArchiver(object(), ArchiveOptions(
        tmp_path, course_ids=[1, 2], include_site_news=False, git_commit=False,
        event_callback=events.append,
    )).run()
    assert result.courses_processed == 0
    assert not any(event["type"] == "course_start" for event in events)
    assert json.loads(state_path.read_text())["courses"] == {"3": {"last_sync": 20}}


def test_invalid_repository_policy_stops_before_fetching_courses(tmp_path, monkeypatch):
    from e3_sdk.archive.git_sync import GitArchive

    GitArchive(tmp_path).init_if_needed()
    (tmp_path / ".git" / "e3-archive-policy.toml").write_text(
        "[archive]\nexclude_course_ids = [false]\n"
    )

    def unexpected_fetch(*args, **kwargs):
        pytest.fail("Course listing must not start with an invalid local policy")

    monkeypatch.setattr(exporter, "get_enrolled_courses", unexpected_fetch)
    with pytest.raises(ValueError):
        CourseArchiver(object(), ArchiveOptions(
            tmp_path, include_site_news=False, git_commit=False,
        )).run()
