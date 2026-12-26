"""Tests for interactive selection menu, subsequence course matching, and --no-input."""

from __future__ import annotations

import io
import pytest

from e3_sdk import _cli_prompt as prompt
from e3_sdk import cli
from e3_sdk.core.errors import E3Error
from e3_sdk.domains.courses import parse_course


def _courses():
    return [
        parse_course({"id": 101, "shortname": "1141_CS101", "fullname": "1141 CS101 Linear Algebra 線性代數"}),
        parse_course({"id": 202, "shortname": "1141_CS202", "fullname": "1141 CS202 Operating Systems 作業系統"}),
        parse_course({"id": 303, "shortname": "1141_EE105", "fullname": "1141 EE105 Linear Circuits 線性電路"}),
    ]


def test_is_subsequence_case_insensitive():
    assert prompt.is_subsequence("lna", "Linear Algebra") is True
    assert prompt.is_subsequence("OS", "Operating Systems") is True
    assert prompt.is_subsequence("zxy", "Linear Algebra") is False
    assert prompt.is_subsequence("", "Anything") is True


def test_match_courses_numeric_exact_subsequence_and_pluggable_matcher():
    courses = _courses()
    assert [c.id for c in prompt.match_courses(courses, "202")] == [202]
    assert [c.id for c in prompt.match_courses(courses, "1141_EE105")] == [303]
    assert [c.id for c in prompt.match_courses(courses, "線代")] == [101]
    assert [c.id for c in prompt.match_courses(courses, "lnr")] == [101, 303]
    assert [c.id for c in prompt.match_courses(courses, "custom", matcher=lambda q, c: c.id == 202)] == [202]


def test_select_option_index_and_filter():
    items = ["Linear Algebra", "Operating Systems", "Linear Circuits"]
    buf = io.StringIO()
    answers = iter(["99", "2"])
    assert prompt.select_option(
        items, title="Pick", label_fn=lambda x: x, input_fn=lambda _: next(answers), output=buf
    ) == "Operating Systems"

    answers = iter(["op"])
    assert prompt.select_option(
        items, title="Pick", label_fn=lambda x: x, input_fn=lambda _: next(answers), output=buf
    ) == "Operating Systems"

    with pytest.raises(E3Error, match="cancelled"):
        prompt.select_option(
            items, title="Pick", label_fn=lambda x: x, input_fn=lambda _: "q", output=buf
        )


def test_resolve_course_id_fast_path_and_non_interactive(monkeypatch):
    def fail_fetch(*args, **kwargs):
        raise AssertionError("numeric ID must not fetch courses")

    monkeypatch.setattr(prompt, "get_enrolled_courses", fail_fetch)
    assert prompt.resolve_course_id(object(), "42", interactive=False) == 42

    raw_courses = [
        {"id": 101, "shortname": "1141_CS101", "fullname": "1141 CS101 Linear Algebra 線性代數"},
        {"id": 303, "shortname": "1141_EE105", "fullname": "1141 EE105 Linear Circuits 線性電路"},
    ]
    monkeypatch.setattr(prompt, "get_enrolled_courses", lambda client, **kw: raw_courses)

    assert prompt.resolve_course_id(object(), "線代", interactive=False) == 101

    with pytest.raises(E3Error, match="non-interactive"):
        prompt.resolve_course_id(object(), None, interactive=False)

    with pytest.raises(E3Error, match="Multiple courses match"):
        prompt.resolve_course_id(object(), "linear", interactive=False)

    buf = io.StringIO()
    assert prompt.resolve_course_id(
        object(), "linear", interactive=True, input_fn=lambda _: "2", output=buf
    ) == 303


def test_is_interactive_respects_no_input_and_env(monkeypatch):
    monkeypatch.delenv("E3_NO_INPUT", raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    args = cli.build_parser().parse_args(["get", "assignments"])
    assert prompt.is_interactive(args) is True

    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    assert prompt.is_interactive(args) is False
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)

    args_no_input = cli.build_parser().parse_args(["get", "assignments", "--no-input"])
    assert prompt.is_interactive(args_no_input) is False

    args_json = cli.build_parser().parse_args(["get", "assignments", "--json"])
    assert prompt.is_interactive(args_json) is False

    monkeypatch.setenv("E3_NO_INPUT", "1")
    assert prompt.is_interactive(args) is False


def test_select_option_writes_prompt_to_stderr_not_stdout(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("2\n"))
    assert prompt.select_option(["Alpha", "Beta"], title="Pick", label_fn=lambda x: x) == "Beta"
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Select number or type filter (q to cancel): " in captured.err


def test_login_no_input_refuses_prompt_even_on_tty(monkeypatch, capsys):
    monkeypatch.delenv("E3_USERNAME", raising=False)
    monkeypatch.delenv("E3_PASSWORD", raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(
        "builtins.input",
        lambda *a: (_ for _ in ()).throw(AssertionError("must not prompt")),
    )
    assert cli.main(["login", "--site", "nycu", "--no-input", "--no-env-file"]) == 1
    assert "--no-input" in capsys.readouterr().err


def test_assignments_no_input_without_course_errors(monkeypatch, capsys):
    monkeypatch.setattr(cli, "run_with_client", lambda args, fn: fn(object()))
    monkeypatch.setattr(prompt, "get_enrolled_courses", lambda client, **kw: [{"id": 101, "shortname": "CS101", "fullname": "CS101"}])
    assert cli.main(["get", "assignments", "--no-input"]) == 1
    assert "--no-input" in capsys.readouterr().err
