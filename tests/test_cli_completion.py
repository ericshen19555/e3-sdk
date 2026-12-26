import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from e3_sdk.cli import main
from e3_sdk.completion import shell_script


def complete(capsys, *words):
    assert main(["__complete", "--", *words]) == 0
    return capsys.readouterr().out.splitlines()


def test_completes_commands_and_options(capsys):
    assert complete(capsys, "arc") == ["archive"]
    assert complete(capsys, "archive", "--no-g") == ["--no-git", "--no-grades"]
    assert complete(capsys, "o") == ["open"]
    assert complete(capsys, "g") == ["get"]
    assert complete(capsys, "get", "t") == ["teaching"]
    assert complete(capsys, "get", "teaching", "r") == ["roster"]
    assert complete(capsys, "get", "teaching", "roster", "--j") == ["--json"]
    assert complete(capsys, "auth", "s") == ["status"]


def test_completes_option_values(capsys):
    assert complete(capsys, "get", "courses", "--site", "cc") == ["ccu"]
    assert complete(capsys, "archive", "--commit-locale", "e") == ["en"]
    assert complete(capsys, "get", "mail", "--plugin", "local") == ["local_mail"]


def test_completes_inline_option_values(capsys):
    assert complete(capsys, "get", "courses", "--site=cc") == ["--site=ccu"]


def test_completes_shell_names_and_mail_folders(capsys):
    assert complete(capsys, "completion", "z") == ["zsh"]
    assert complete(capsys, "get", "mail", "--folder", "st") == ["starred"]


def test_empty_prefix_offers_options_after_command(capsys):
    assert "--site" in complete(capsys, "get", "courses", "")
    assert complete(capsys, "unknown", "--") == []


def test_completion_scripts_are_available(capsys):
    for shell in ("bash", "zsh", "fish"):
        assert main(["completion", shell]) == 0
        script = capsys.readouterr().out
        assert "__complete" in script
        assert "e3" in script


def test_completes_output_directories(capsys, tmp_path):
    (tmp_path / "archive-one").mkdir()
    (tmp_path / "archive-file").write_text("data")
    assert complete(capsys, "archive", "--output", str(tmp_path / "archive")) == [
        str(tmp_path / "archive-one") + "/"
    ]


def test_bash_completes_split_equals_arguments(tmp_path):
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("Bash is unavailable")
    executable = tmp_path / "e3"
    executable.write_text('#!/bin/sh\nexec "$TEST_PYTHON" -m e3_sdk.cli "$@"\n')
    executable.chmod(0o755)
    script = tmp_path / "completion.bash"
    script.write_text(shell_script("bash"))
    env = {
        **os.environ,
        "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
        "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        "TEST_PYTHON": sys.executable,
    }
    result = subprocess.run(
        [
            bash,
            "-c",
            'source "$1"; COMP_WORDS=(e3 get courses --site = cc); '
            'COMP_CWORD=5; _e3_complete; printf "%s\\n" "${COMPREPLY[@]}"',
            "bash",
            str(script),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.splitlines() == ["ccu"]
