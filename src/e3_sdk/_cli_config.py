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

"""Unified CLI/TUI/archive TOML configuration schema, lenient loader, and default template."""

from __future__ import annotations

import json
import os
import tempfile
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from e3_sdk.archive.config import default_archive_config_path

SECTION_ORDER: tuple[str, ...] = ("archive", "tui", "update")
OVERVIEW_INCLUDE_CHOICES: tuple[str, ...] = (
    "announcements",
    "qa",
    "materials",
    "assignments",
    "quizzes",
    "grades",
    "mail",
    "calendar",
)
_TRUTHY: frozenset[str] = frozenset({"1", "true", "yes", "on"})
_FALSY: frozenset[str] = frozenset({"0", "false", "no", "off"})


@dataclass(frozen=True)
class ConfigField:
    """Schema entry for a single ``config.toml`` key."""

    key: str
    section: str
    name: str
    value_type: str  # "str" | "path" | "int" | "nonneg_int" | "bool" | "enum" | "enum_list" | "int_list" | "ext_rules"
    default: Any
    description: str
    choices: tuple[str, ...] = ()
    env_var: str | None = None
    env_inverted: bool = False
    comment_hint: str = ""
    min_value: int | None = None


CONFIG_SCHEMA: tuple[ConfigField, ...] = (
    # [archive] (14 keys)
    ConfigField(
        "archive.output_dir", "archive", "output_dir", "path", None,
        "Default archive output directory",
        comment_hint="required unless --output is passed (set an absolute path)",
    ),
    ConfigField("archive.max_workers", "archive", "max_workers", "int", 4, "Concurrent file download workers"),
    ConfigField(
        "archive.commit_locale", "archive", "commit_locale", "enum", "zh",
        "Git commit message language", choices=("zh", "en"), comment_hint='"zh" or "en"',
    ),
    ConfigField("archive.incremental", "archive", "incremental", "bool", True, "Use incremental sync watermarks"),
    ConfigField("archive.skip_existing_files", "archive", "skip_existing_files", "bool", True, "Skip downloading files already on disk"),
    ConfigField("archive.git_commit", "archive", "git_commit", "bool", True, "Create batched Git commits during archive"),
    ConfigField("archive.include_site_news", "archive", "include_site_news", "bool", True, "Include site-wide news forum"),
    ConfigField("archive.include_quizzes", "archive", "include_quizzes", "bool", True, "Include quiz metadata and attempts"),
    ConfigField("archive.include_grades", "archive", "include_grades", "bool", True, "Include course grade reports"),
    ConfigField("archive.include_teaching", "archive", "include_teaching", "bool", True, "Include teaching/TA exports when permitted"),
    ConfigField("archive.include_mail", "archive", "include_mail", "bool", False, "Include internal E3 mail"),
    ConfigField("archive.include_test_zone", "archive", "include_test_zone", "bool", False, "Include ICT.0112-NN test-zone courses"),
    ConfigField(
        "archive.include_course_ids", "archive", "include_course_ids", "int_list", [],
        "Allowlist of course IDs to archive", comment_hint="e.g. [25280, 25287]",
    ),
    ConfigField(
        "archive.exclude_course_ids", "archive", "exclude_course_ids", "int_list", [],
        "Denylist of course IDs to skip", comment_hint="e.g. [27532, 7528]",
    ),
    # [tui] (8 keys)
    ConfigField(
        "tui.copy_text_default", "tui", "copy_text_default", "enum", "content",
        "Default y copy mode for text/code files",
        choices=("content", "file"), env_var="E3_COPY_TEXT_DEFAULT", comment_hint='"content" or "file"',
    ),
    ConfigField(
        "tui.copy_ext_rules", "tui", "copy_ext_rules", "ext_rules", {},
        "Per-extension copy overrides (.ext=content|file)",
        env_var="E3_COPY_EXT_RULES", comment_hint='e.g. { ".md" = "content", ".pdf" = "file" }',
    ),
    ConfigField(
        "tui.copy_max_mb", "tui", "copy_max_mb", "int", 50,
        "Max single-file copy size in MiB", env_var="E3_COPY_MAX_MB",
    ),
    ConfigField(
        "tui.copy_cache_mb", "tui", "copy_cache_mb", "int", 256,
        "Clipboard staging cache budget in MiB", env_var="E3_COPY_CACHE_MB",
    ),
    ConfigField(
        "tui.download_dir", "tui", "download_dir", "path", None,
        "Default download directory for interactive browser",
        env_var="E3_DOWNLOAD_DIR", comment_hint="defaults to ~/Downloads",
    ),
    ConfigField(
        "tui.copy_on_download", "tui", "copy_on_download", "bool", True,
        "Copy downloaded file/folder refs to clipboard", env_var="E3_COPY_ON_DOWNLOAD",
    ),
    ConfigField(
        "tui.open_on_download", "tui", "open_on_download", "bool", False,
        "Open downloaded file/folder in system viewer", env_var="E3_OPEN_ON_DOWNLOAD",
    ),
    ConfigField(
        "tui.overview_include", "tui", "overview_include", "enum_list", list(OVERVIEW_INCLUDE_CHOICES),
        "Item categories included in course overview",
        choices=OVERVIEW_INCLUDE_CHOICES, env_var="E3_OVERVIEW_INCLUDE",
        comment_hint='subset of ["announcements", "qa", "materials", "assignments", "quizzes", "grades", "mail", "calendar"]',
    ),
    ConfigField(
        "tui.overview_terms", "tui", "overview_terms", "nonneg_int", 1,
        "Number of recent active terms included in global overview (0 = all)",
        env_var="E3_OVERVIEW_TERMS", comment_hint="1 = current term, 0 = all terms",
    ),
    ConfigField(
        "tui.link_auto_expand", "tui", "link_auto_expand", "bool", False,
        "Auto-expand preview pane when entering link mode", env_var="E3_LINK_AUTO_EXPAND",
    ),
    ConfigField(
        "tui.link_exit_on_open", "tui", "link_exit_on_open", "bool", False,
        "Exit link mode after opening a link", env_var="E3_LINK_EXIT_ON_OPEN",
    ),
    ConfigField(
        "tui.browser_autologin", "tui", "browser_autologin", "bool", True,
        "Use Moodle autologin when opening E3 pages in browser (o)",
        env_var="E3_BROWSER_AUTOLOGIN",
    ),
    ConfigField(
        "tui.browser_autologin_cooldown", "tui", "browser_autologin_cooldown", "int", 1800,
        "Minimum seconds between browser autologin requests (min 360)",
        env_var="E3_BROWSER_AUTOLOGIN_COOLDOWN",
        comment_hint="1800 = 30 min (min 360)",
        min_value=360,
    ),
    ConfigField(
        "tui.open_file_default", "tui", "open_file_default", "enum", "browser",
        "Default action for o on remote files (browser or local)",
        choices=("browser", "local"), env_var="E3_OPEN_FILE_DEFAULT", comment_hint='"browser" or "local"',
    ),
    # [update] (1 key)
    ConfigField(
        "update.check", "update", "check", "bool", True,
        "Enable background update checks on interactive CLI/TUI",
        env_var="E3_NO_UPDATE_CHECK", env_inverted=True,
        comment_hint="set false (or E3_NO_UPDATE_CHECK=1) to disable update checks",
    ),
)

_FIELDS_BY_SECTION: dict[str, dict[str, ConfigField]] = {sec: {} for sec in SECTION_ORDER}
for _field in CONFIG_SCHEMA:
    _FIELDS_BY_SECTION[_field.section][_field.name] = _field


def default_config_path() -> Path:
    """Return the unified CLI/TUI/archive config path (``~/.config/e3-sdk/config.toml``)."""
    return Path.home() / ".config" / "e3-sdk" / "config.toml"


def legacy_archive_config_warning() -> str | None:
    """Return a soft migration warning if legacy ``archive.toml`` exists, without migrating."""
    legacy = default_archive_config_path()
    if not legacy.exists():
        return None
    primary = default_config_path()
    if primary.exists():
        return (
            f"Legacy config {legacy} found alongside {primary}. "
            "It is no longer loaded automatically; migrate any needed settings into "
            "config.toml manually and remove archive.toml."
        )
    return (
        f"Legacy config {legacy} detected and is no longer loaded automatically. "
        f"Please migrate manually to {primary} (run 'e3 config show --default' for the "
        "new template) and remove archive.toml."
    )


@dataclass(frozen=True)
class ConfigIssue:
    """Validation or parse issue recorded during lenient config loading."""

    location: str
    message: str


@dataclass
class LoadedConfig:
    """Result of lenient config loading with per-key fallback defaults."""

    path: Path
    exists: bool
    raw_valid: bool
    sections: dict[str, dict[str, Any]] = field(
        default_factory=lambda: {sec: {} for sec in SECTION_ORDER}
    )
    issues: list[ConfigIssue] = field(default_factory=list)


def _normalize_ext(raw_ext: str) -> str:
    ext = raw_ext.strip().lower()
    if not ext:
        return ""
    return ext if ext.startswith(".") else f".{ext}"


def _clone_default(value: Any) -> Any:
    if isinstance(value, list):
        return list(value)
    if isinstance(value, dict):
        return dict(value)
    return value


def _validate_ext_rules_value(
    field_key: str,
    value: Any,
    issues: list[ConfigIssue],
) -> tuple[bool, dict[str, str]]:
    """Validate an ``ext_rules`` value (dict or comma-separated string).

    Invalid individual entries are recorded as issues while valid entries are kept.
    """
    rules: dict[str, str] = {}
    if isinstance(value, dict):
        for raw_ext, raw_mode in value.items():
            if not isinstance(raw_ext, str) or not _normalize_ext(raw_ext):
                issues.append(ConfigIssue(field_key, f"{field_key}: extension key must be a nonempty string"))
                continue
            ext = _normalize_ext(raw_ext)
            if not isinstance(raw_mode, str) or raw_mode.strip().lower() not in ("content", "file"):
                issues.append(ConfigIssue(field_key, f"{field_key}.{ext}: must be 'content' or 'file'"))
                continue
            rules[ext] = raw_mode.strip().lower()
        return (True, rules)

    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return (True, {})
        for part in stripped.split(","):
            item = part.strip()
            if not item:
                continue
            if "=" not in item:
                issues.append(ConfigIssue(field_key, f"{field_key}: invalid rule {item!r} (expected ext=content|file)"))
                continue
            raw_ext, raw_mode = item.split("=", 1)
            ext = _normalize_ext(raw_ext)
            mode = raw_mode.strip().lower()
            if not ext or mode not in ("content", "file"):
                issues.append(ConfigIssue(field_key, f"{field_key}: invalid rule {item!r} (expected ext=content|file)"))
                continue
            rules[ext] = mode
        return (True, rules)

    issues.append(ConfigIssue(field_key, f"{field_key} must be a table of ext = 'content'|'file' or a rule string"))
    return (False, {})


def _validate_value(cfg_field: ConfigField, value: Any, issues: list[ConfigIssue]) -> tuple[bool, Any]:
    vtype = cfg_field.value_type
    key = cfg_field.key
    if vtype == "bool":
        if type(value) is not bool:
            issues.append(ConfigIssue(key, f"{key} must be a boolean"))
            return (False, None)
        return (True, value)
    if vtype == "int":
        if type(value) is not int or value < 1:
            issues.append(ConfigIssue(key, f"{key} must be a positive integer"))
            return (False, None)
        if cfg_field.min_value is not None and value < cfg_field.min_value:
            issues.append(ConfigIssue(key, f"{key} must be >= {cfg_field.min_value}"))
            return (False, None)
        return (True, value)
    if vtype == "nonneg_int":
        if type(value) is not int or value < 0:
            issues.append(ConfigIssue(key, f"{key} must be a non-negative integer"))
            return (False, None)
        return (True, value)
    if vtype == "enum":
        if not isinstance(value, str) or value not in cfg_field.choices:
            choices_str = ", ".join(cfg_field.choices)
            issues.append(ConfigIssue(key, f"{key} must be one of: {choices_str}"))
            return (False, None)
        return (True, value)
    if vtype in ("path", "str"):
        if not isinstance(value, str) or not value.strip():
            issues.append(ConfigIssue(key, f"{key} must be a nonempty string"))
            return (False, None)
        return (True, value)
    if vtype == "enum_list":
        if not isinstance(value, list):
            choices_str = ", ".join(cfg_field.choices)
            issues.append(ConfigIssue(key, f"{key} must be an array of choices ({choices_str})"))
            return (False, None)
        valid_items: list[str] = []
        seen: set[str] = set()
        for item in value:
            if not isinstance(item, str):
                issues.append(ConfigIssue(key, f"{key}: expected string choice, got {item!r}"))
                continue
            norm = item.strip().lower()
            if norm not in cfg_field.choices:
                choices_str = ", ".join(cfg_field.choices)
                issues.append(ConfigIssue(key, f"{key}: invalid choice {item!r} (expected one of: {choices_str})"))
                continue
            if norm not in seen:
                seen.add(norm)
                valid_items.append(norm)
        if value and not valid_items:
            return (False, None)
        return (True, valid_items)
    if vtype == "int_list":
        if not isinstance(value, list) or any(type(x) is not int or x <= 0 for x in value):
            issues.append(ConfigIssue(key, f"{key} must be an array of positive integers"))
            return (False, None)
        return (True, list(value))
    if vtype == "ext_rules":
        return _validate_ext_rules_value(key, value, issues)
    issues.append(ConfigIssue(key, f"unsupported config type for {key}"))
    return (False, None)


def load_config_lenient(path: Path | None = None) -> LoadedConfig:
    """Load TOML configuration leniently, recording issues and omitting invalid keys."""
    target = Path(path).expanduser() if path is not None else default_config_path()
    sections: dict[str, dict[str, Any]] = {sec: {} for sec in SECTION_ORDER}
    if not target.exists():
        return LoadedConfig(path=target, exists=False, raw_valid=True, sections=sections, issues=[])

    try:
        with target.open("rb") as stream:
            data = tomllib.load(stream)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return LoadedConfig(
            path=target,
            exists=True,
            raw_valid=False,
            sections=sections,
            issues=[ConfigIssue(str(target), str(exc))],
        )

    issues: list[ConfigIssue] = []
    for section_name, section_val in data.items():
        if section_name not in _FIELDS_BY_SECTION:
            issues.append(ConfigIssue(str(section_name), f"unknown section [{section_name}]"))
            continue
        if not isinstance(section_val, dict):
            issues.append(ConfigIssue(section_name, f"[{section_name}] must be a table"))
            continue
        schema_section = _FIELDS_BY_SECTION[section_name]
        for key_name, raw_value in section_val.items():
            cfg_field = schema_section.get(key_name)
            if cfg_field is None:
                dotted = f"{section_name}.{key_name}"
                issues.append(ConfigIssue(dotted, f"unknown key {dotted}"))
                continue
            ok, validated = _validate_value(cfg_field, raw_value, issues)
            if ok:
                sections[section_name][key_name] = validated

    return LoadedConfig(path=target, exists=True, raw_valid=True, sections=sections, issues=issues)


def format_config_error(loaded: LoadedConfig, *, compact: bool = False) -> str:
    """Format validation/parse issues for CLI stderr or TUI sticky status bar."""
    if not loaded.issues:
        return ""
    name = loaded.path.name
    if not loaded.raw_valid:
        detail = loaded.issues[0].message
        if compact:
            return f"Config error in {name}: {detail}; using defaults"
        return f"Config error in {loaded.path}: {detail}; using default values."

    first = loaded.issues[0].message
    extra = len(loaded.issues) - 1
    if compact:
        suffix = f" (+{extra} more)" if extra > 0 else ""
        return f"Config error in {name}: {first}{suffix}; using defaults"
    if extra == 0:
        return f"Config error in {loaded.path}: {first}; using default for invalid entries."
    details = "; ".join(issue.message for issue in loaded.issues[:5])
    if len(loaded.issues) > 5:
        details += f"; +{len(loaded.issues) - 5} more"
    return f"Config error in {loaded.path}: {details}; using defaults for invalid entries."


def archive_config_issues(loaded: LoadedConfig) -> list[ConfigIssue]:
    """Return parse or ``[archive]`` validation issues that must fail ``e3 archive``."""
    if not loaded.raw_valid:
        return list(loaded.issues)
    return [
        issue
        for issue in loaded.issues
        if issue.location == "archive" or issue.location.startswith("archive.")
    ]


def format_archive_config_error(loaded: LoadedConfig, issues: Sequence[ConfigIssue]) -> str:
    """Format fatal config errors for ``e3 archive`` without claiming fallback defaults."""
    if not loaded.raw_valid:
        detail = issues[0].message if issues else "syntax error"
        return (
            f"Invalid config {loaded.path}: {detail}. "
            "Fix it with 'e3 config edit' before running 'e3 archive'."
        )
    details = "; ".join(issue.message for issue in issues[:5])
    if len(issues) > 5:
        details += f"; +{len(issues) - 5} more"
    return (
        f"Invalid [archive] config in {loaded.path}: {details}. "
        "Fix it with 'e3 config edit' before running 'e3 archive'."
    )


def archive_settings_from_loaded(loaded: LoadedConfig) -> dict[str, Any]:
    """Return validated ``[archive]`` settings with relative ``output_dir`` resolved."""
    result = dict(loaded.sections.get("archive", {}))
    if "output_dir" in result:
        output = Path(str(result["output_dir"])).expanduser()
        result["output_dir"] = output if output.is_absolute() else loaded.path.parent / output
    return result


def _format_template_literal(value: Any) -> str:
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is int:
        return str(value)
    if isinstance(value, Path):
        return json.dumps(str(value), ensure_ascii=False)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        if all(isinstance(x, str) for x in value):
            return "[" + ", ".join(json.dumps(x, ensure_ascii=False) for x in value) + "]"
        return "[" + ", ".join(str(x) for x in value) + "]"
    if isinstance(value, dict):
        return "{}"
    return json.dumps(str(value), ensure_ascii=False)


def render_default_config_template(
    *,
    output_dir: Path | str | None = None,
    exclude_course_ids: Sequence[int] | None = None,
) -> str:
    """Render the self-documenting commented ``config.toml`` template.

    When *output_dir* is provided (e.g. expanded by ``e3 archive init``), it is
    written uncommented as the only active default option (alongside non-empty
    ``exclude_course_ids``). When omitted, all keys stay commented out so
    ``e3 config show --default`` / ``e3 config edit`` never writes a relative
    path or unexpected home directory path.
    """
    clean_excludes = sorted({int(cid) for cid in (exclude_course_ids or ()) if int(cid) > 0})

    lines = [
        "# e3-sdk configuration",
        "# Run 'e3 config show --default' anytime to view all options for your current version.",
        "# Run 'e3 config show' to inspect currently active values and any syntax/validation errors.",
        "# Credentials remain in ~/.config/e3-sdk/env (0600).",
    ]
    for sec in SECTION_ORDER:
        lines.append("")
        lines.append(f"[{sec}]")
        for cfg_field in CONFIG_SCHEMA:
            if cfg_field.section != sec:
                continue
            if cfg_field.key == "archive.output_dir":
                if output_dir is not None:
                    lines.append(f"output_dir = {_format_template_literal(str(output_dir))}")
                else:
                    raw_line = '# output_dir = "/path/to/e3-archive"'
                    lines.append(f"{raw_line:<38} # {cfg_field.comment_hint}")
                continue
            if cfg_field.key == "archive.exclude_course_ids":
                if clean_excludes:
                    lines.append(f"exclude_course_ids = {_format_template_literal(clean_excludes)}")
                else:
                    raw_line = f"# {cfg_field.name} = {_format_template_literal(cfg_field.default)}"
                    lines.append(f"{raw_line:<38} # {cfg_field.comment_hint}")
                lines.append(
                    "# Per-repo mandatory exclusions (local-only, overrides all options): "
                    "<output_dir>/.git/e3-archive-policy.toml"
                )
                continue
            raw_line = f"# {cfg_field.name} = {_format_template_literal(cfg_field.default)}"
            if cfg_field.comment_hint:
                lines.append(f"{raw_line:<38} # {cfg_field.comment_hint}")
            else:
                lines.append(raw_line)
    return "\n".join(lines) + "\n"


def write_default_config_template(
    path: Path | str,
    *,
    output_dir: Path | str | None = None,
    exclude_course_ids: Sequence[int] | None = None,
) -> Path:
    """Atomically write a new commented ``config.toml`` template file."""
    target = Path(path).expanduser()
    content = render_default_config_template(
        output_dir=output_dir,
        exclude_course_ids=exclude_course_ids,
    )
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


def _parse_env_bool(raw: str | None) -> bool | None:
    if raw is None:
        return None
    val = raw.strip().casefold()
    if val in _TRUTHY:
        return True
    if val in _FALSY:
        return False
    return None


def _parse_env_int(raw: str | None) -> int | None:
    if raw is None or not raw.strip():
        return None
    try:
        val = int(raw.strip())
    except ValueError:
        return None
    return val if val >= 1 else None


def _parse_env_nonneg_int(raw: str | None) -> int | None:
    if raw is None or not raw.strip():
        return None
    try:
        val = int(raw.strip())
    except ValueError:
        return None
    return val if val >= 0 else None


def _parse_env_ext_rules(raw: str | None) -> dict[str, str]:
    rules: dict[str, str] = {}
    if not raw:
        return rules
    for part in raw.split(","):
        item = part.strip()
        if not item or "=" not in item:
            continue
        raw_ext, raw_mode = item.split("=", 1)
        ext = _normalize_ext(raw_ext)
        mode = raw_mode.strip().lower()
        if ext and mode in ("content", "file"):
            rules[ext] = mode
    return rules


def _parse_env_enum_list(raw: str, choices: Sequence[str]) -> list[str]:
    stripped = raw.strip()
    if not stripped:
        return []
    allowed = set(choices)
    out: list[str] = []
    seen: set[str] = set()
    for part in stripped.split(","):
        cand = part.strip().lower()
        if cand in allowed and cand not in seen:
            seen.add(cand)
            out.append(cand)
    return out


def resolve_tui_overview_include(
    loaded: LoadedConfig | None = None,
    *,
    toml_values: Mapping[str, Any] | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Resolve ``overview_include`` respecting ``env > config.toml > default``."""
    proc = os.environ if environ is None else environ
    sec: Mapping[str, Any]
    if toml_values is not None:
        sec = toml_values
    elif loaded is not None:
        sec = loaded.sections.get("tui", {})
    else:
        sec = {}

    include_items: list[str] = list(OVERVIEW_INCLUDE_CHOICES)
    raw_toml_inc = sec.get("overview_include")
    if isinstance(raw_toml_inc, list):
        allowed = set(OVERVIEW_INCLUDE_CHOICES)
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in raw_toml_inc:
            if isinstance(item, str):
                norm = item.strip().lower()
                if norm in allowed and norm not in seen:
                    seen.add(norm)
                    cleaned.append(norm)
        include_items = cleaned
    if "E3_OVERVIEW_INCLUDE" in proc:
        raw_env_inc = proc["E3_OVERVIEW_INCLUDE"]
        if not raw_env_inc.strip():
            include_items = []
        else:
            parsed = _parse_env_enum_list(raw_env_inc, OVERVIEW_INCLUDE_CHOICES)
            if parsed:
                include_items = parsed

    return tuple(include_items)


def resolve_tui_download_dir(
    loaded: LoadedConfig | None = None,
    *,
    toml_values: Mapping[str, Any] | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path | None:
    """Resolve ``tui.download_dir`` respecting ``E3_DOWNLOAD_DIR > config.toml > None``."""
    proc = os.environ if environ is None else environ
    sec: Mapping[str, Any]
    if toml_values is not None:
        sec = toml_values
    elif loaded is not None:
        sec = loaded.sections.get("tui", {})
    else:
        sec = {}

    raw_env = proc.get("E3_DOWNLOAD_DIR")
    if raw_env is not None and raw_env.strip():
        return Path(raw_env.strip()).expanduser()
    raw_toml = sec.get("download_dir")
    if isinstance(raw_toml, str) and raw_toml.strip():
        return Path(raw_toml.strip()).expanduser()
    return None


def resolve_tui_overview_terms(
    loaded: LoadedConfig | None = None,
    *,
    toml_values: Mapping[str, Any] | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Resolve ``tui.overview_terms`` (``0`` = all) respecting ``env > config.toml > default``."""
    proc = os.environ if environ is None else environ
    sec: Mapping[str, Any]
    if toml_values is not None:
        sec = toml_values
    elif loaded is not None:
        sec = loaded.sections.get("tui", {})
    else:
        sec = {}

    terms = 1
    raw_toml = sec.get("overview_terms")
    if type(raw_toml) is int and raw_toml >= 0:
        terms = raw_toml
    if "E3_OVERVIEW_TERMS" in proc and proc["E3_OVERVIEW_TERMS"].strip():
        parsed = _parse_env_nonneg_int(proc["E3_OVERVIEW_TERMS"])
        if parsed is not None:
            terms = parsed
    return terms


def format_config_value(value: Any) -> str:
    """Format a Python config value cleanly for CLI tables and plain output."""
    if value is None:
        return "(unset)"
    if type(value) is bool:
        return "true" if value else "false"
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(str(x) for x in value) + "]"
    if isinstance(value, dict):
        if not value:
            return "{}"
        return ", ".join(f"{k}={v}" for k, v in value.items())
    return str(value)


def resolve_effective_entries(
    loaded: LoadedConfig,
    *,
    environ: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Compute effective value and source for every schema key (``env > config.toml > default``)."""
    proc = os.environ if environ is None else environ
    config_source = loaded.path.name if loaded.exists else "config.toml"
    issue_locations = {issue.location for issue in loaded.issues}

    entries: list[dict[str, Any]] = []
    for cfg_field in CONFIG_SCHEMA:
        value: Any = _clone_default(cfg_field.default)
        source = "unset" if cfg_field.default is None else "default"
        has_key_issue = cfg_field.key in issue_locations or cfg_field.section in issue_locations
        env_name = cfg_field.env_var
        toml_sec = loaded.sections.get(cfg_field.section, {})

        if cfg_field.value_type == "enum_list":
            if env_name and env_name in proc:
                raw_env = proc[env_name]
                if not raw_env.strip():
                    value = []
                    source = f"env ({env_name})"
                else:
                    parsed_list = _parse_env_enum_list(raw_env, cfg_field.choices)
                    if parsed_list:
                        value = parsed_list
                        source = f"env ({env_name})"
                    elif cfg_field.name in toml_sec:
                        value = list(toml_sec[cfg_field.name])
                        source = config_source
                    elif has_key_issue or not loaded.raw_valid:
                        source = "default (fallback)"
            elif cfg_field.name in toml_sec:
                value = list(toml_sec[cfg_field.name])
                source = config_source
            elif has_key_issue or not loaded.raw_valid:
                source = "default (fallback)"
        elif cfg_field.value_type == "ext_rules":
            merged: dict[str, str] = {}
            used_sources: list[str] = []
            if cfg_field.name in toml_sec:
                merged.update(dict(toml_sec[cfg_field.name]))
                used_sources.append(config_source)
            if env_name and env_name in proc:
                proc_raw = proc[env_name].strip()
                if not proc_raw:
                    merged = {}
                else:
                    merged.update(_parse_env_ext_rules(proc_raw))
                used_sources.append(f"env ({env_name})")
            if used_sources:
                value = merged
                source = used_sources[-1]
            elif has_key_issue or not loaded.raw_valid:
                source = "default (fallback)"
        else:
            resolved = False
            if env_name and env_name in proc and proc[env_name].strip() != "":
                raw_env = proc[env_name]
                parsed_env: Any = None
                if cfg_field.value_type == "bool":
                    parsed_bool = _parse_env_bool(raw_env)
                    if parsed_bool is not None:
                        if cfg_field.env_inverted:
                            # Match should_check_updates(): only truthy E3_NO_UPDATE_CHECK overrides.
                            if parsed_bool:
                                parsed_env = False
                        else:
                            parsed_env = parsed_bool
                elif cfg_field.value_type == "int":
                    parsed_env = _parse_env_int(raw_env)
                elif cfg_field.value_type == "nonneg_int":
                    parsed_env = _parse_env_nonneg_int(raw_env)
                elif cfg_field.value_type == "enum":
                    cand = raw_env.strip().lower()
                    if cand in cfg_field.choices:
                        parsed_env = cand
                elif cfg_field.value_type == "path":
                    parsed_env = str(Path(raw_env.strip()).expanduser())
                if parsed_env is not None:
                    value = parsed_env
                    source = f"env ({env_name})"
                    resolved = True

            if not resolved and cfg_field.name in toml_sec:
                value = toml_sec[cfg_field.name]
                source = config_source
                resolved = True

            if not resolved and (has_key_issue or not loaded.raw_valid):
                source = "unset (invalid)" if cfg_field.default is None else "default (fallback)"

        entries.append(
            {
                "key": cfg_field.key,
                "section": cfg_field.section,
                "name": cfg_field.name,
                "value": value,
                "default": _clone_default(cfg_field.default),
                "source": source,
                "description": cfg_field.description,
                "env_var": cfg_field.env_var,
            }
        )
    return entries
