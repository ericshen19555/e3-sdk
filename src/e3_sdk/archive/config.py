# Copyright (c) 2026 e3-sdk Contributors
# Licensed under the Apache License, Version 2.0 (see LICENSE).

"""Load archive options from a TOML file without coupling them to Moodle APIs."""

from collections.abc import Mapping
import json
import os
from pathlib import Path
import tempfile
import tomllib
from typing import Any

_BOOL_KEYS = {
    "incremental", "include_test_zone", "include_site_news", "include_quizzes",
    "include_grades", "include_mail", "include_teaching", "git_commit", "skip_existing_files",
}
_KEYS = _BOOL_KEYS | {
    "output_dir", "max_workers", "include_course_ids", "exclude_course_ids", "commit_locale",
}


def default_archive_config_path() -> Path:
    """Return the default CLI archive config path (``~/.config/e3-sdk/archive.toml``)."""
    return Path.home() / ".config" / "e3-sdk" / "archive.toml"


def _validate_archive_settings(table: Mapping[str, Any]) -> dict[str, Any]:
    unknown = set(table) - _KEYS
    if unknown:
        raise ValueError(f"Unknown archive config keys: {', '.join(sorted(unknown))}")
    for key, value in table.items():
        if key in _BOOL_KEYS and type(value) is not bool:
            raise ValueError(f"{key} must be a boolean")
        if key in {"include_course_ids", "exclude_course_ids"}:
            if not isinstance(value, list) or any(type(x) is not int or x <= 0 for x in value):
                raise ValueError(f"{key} must be an array of positive integers")
        if key == "max_workers" and (type(value) is not int or value < 1):
            raise ValueError("max_workers must be a positive integer")
        if key == "commit_locale" and value not in ("zh", "en"):
            raise ValueError("commit_locale must be zh or en")
        if key == "output_dir" and (not isinstance(value, str) or not value):
            raise ValueError("output_dir must be a nonempty string")
    return dict(table)


def _format_toml_value(value: Any) -> str:
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is int:
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(str(x) for x in value) + "]"
    raise ValueError(f"Unsupported TOML value type: {type(value).__name__}")


def write_archive_config(path: Path | str, settings: Mapping[str, Any]) -> Path:
    """Validate and atomically write an ``[archive]`` TOML config file using stdlib only."""
    target = Path(path).expanduser()
    normalized: dict[str, Any] = dict(settings)
    if "output_dir" in normalized and isinstance(normalized["output_dir"], Path):
        normalized["output_dir"] = str(normalized["output_dir"])
    validated = _validate_archive_settings(normalized)

    lines = ["[archive]"]
    for key, value in validated.items():
        lines.append(f"{key} = {_format_toml_value(value)}")
    content = "\n".join(lines) + "\n"

    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


def load_archive_config(path: Path | str) -> dict[str, Any]:
    """Read and validate the [archive] table. Relative output paths use the config directory."""
    path = Path(path).expanduser()
    try:
        with path.open("rb") as stream:
            data = tomllib.load(stream)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"Cannot read archive config {path}: {exc}") from exc
    if "archive" not in data:
        raise ValueError("Archive config must contain an [archive] table")
    table = data["archive"]
    if not isinstance(table, dict):
        raise ValueError("The [archive] config must be a table")
    result = _validate_archive_settings(table)
    if "output_dir" in result:
        output = Path(result["output_dir"]).expanduser()
        result["output_dir"] = output if output.is_absolute() else path.parent / output
    return result


def load_local_exclusions(path: Path | None) -> list[int]:
    """Load mandatory exclusions from an existing repository-local policy."""
    if path is None or not path.exists():
        return []
    settings = load_archive_config(path)
    if set(settings) != {"exclude_course_ids"}:
        raise ValueError("Local archive policy must contain only exclude_course_ids")
    return settings["exclude_course_ids"]
