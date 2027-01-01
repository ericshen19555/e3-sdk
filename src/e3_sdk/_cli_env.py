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

"""CLI-only env file loading, atomic token persistence, and AuthError relogin."""

from __future__ import annotations

import argparse
import getpass
import os
import stat
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from e3_sdk._cli_cache import CachingMoodleClient, DiskCacheStore, default_cache_path
from e3_sdk._cli_prompt import is_interactive
from e3_sdk._cli_ui import render_message
from e3_sdk.core.client import MoodleClient
from e3_sdk.core.errors import AuthError, E3Error, MoodleError
from e3_sdk.core.site import normalize_base_url
from e3_sdk.core.sites import SitePreset, find_site_by_url, get_site_preset

_T = TypeVar("_T")
_RAW_VALUE_KEYS: frozenset[str] = frozenset({"E3_PASSWORD"})
_SECRET_KEYS: tuple[str, ...] = ("E3_PASSWORD", "E3_TOKEN", "E3_PRIVATE_TOKEN")
_RETRYABLE_ERRORCODES: frozenset[str] = frozenset({"notloggedin"})


class NotLoggedInError(E3Error):
    """Raised when no saved or explicit credentials are available."""


@dataclass(frozen=True)
class CliEnvConfig:
    """Resolved CLI site, credential, and env-file configuration."""

    base_url: str
    site_id: str | None
    site_preset: SitePreset | None
    token: str | None
    saved_token: bool
    saved_password: bool
    explicit_token: bool
    username: str | None
    password: str | None
    env_path: Path | None
    env_enabled: bool
    env_exists: bool
    url_source: str  # "flag", "env", "file", or "default"
    private_token: str | None = None

    @property
    def sso_only(self) -> bool:
        return bool(self.site_preset and self.site_preset.sso_only)

    @property
    def auto_relogin_allowed(self) -> bool:
        return (
            not self.explicit_token
            and self.env_enabled
            and not self.sso_only
            and bool(self.username)
            and bool(self.password)
        )


def default_env_path() -> Path:
    """Return the default CLI env file path (``~/.config/e3-sdk/env``)."""
    return Path.home() / ".config" / "e3-sdk" / "env"


def _strip_matching_quotes(value: str) -> str:
    stripped = value.strip()
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in ("'", '"'):
        return stripped[1:-1]
    return stripped


def parse_env_text(text: str) -> dict[str, str]:
    """Parse ``KEY=VALUE`` lines without shell expansion.

    ``E3_PASSWORD`` is preserved verbatim (quotes, ``$``, ``&``, and whitespace
    are not stripped). Other keys strip outer whitespace and one matching pair
    of quotes.
    """
    values: dict[str, str] = {}
    for raw_line in text.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        if "=" not in raw_line:
            continue
        key, raw_value = raw_line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        if key in _RAW_VALUE_KEYS:
            values[key] = raw_value
        else:
            values[key] = _strip_matching_quotes(raw_value)
    return values


def _check_password_permissions(path: Path, values: Mapping[str, str]) -> None:
    if os.name != "posix":
        return
    present = [key for key in _SECRET_KEYS if values.get(key)]
    if not present:
        return
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return
    if mode & 0o077:
        keys = " and ".join(present)
        render_message(
            f"{path} contains {keys} with overly permissive mode "
            f"({mode:04o}); run 'chmod 600 {path}'",
            level="warning",
        )


def load_env_file(path: Path) -> dict[str, str]:
    """Read and parse an env file, warning if secrets (``E3_PASSWORD`` / ``E3_TOKEN`` / ``E3_PRIVATE_TOKEN``) are group/world accessible."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise E3Error(f"Failed to read env file {path}: {exc}") from exc
    values = parse_env_text(text)
    _check_password_permissions(path, values)
    return values


def resolve_env_path(
    args: argparse.Namespace,
    *,
    require_explicit_exists: bool = True,
) -> tuple[Path | None, bool]:
    """Return ``(env_path, env_enabled)`` for the given parsed CLI arguments."""
    if getattr(args, "no_env_file", False):
        return None, False

    flag_path = getattr(args, "env_file", None)
    if flag_path is not None:
        path = Path(str(flag_path)).expanduser()
        if require_explicit_exists and not path.exists():
            raise E3Error(f"Env file not found: {path}")
        return path, True

    env_override = os.environ.get("E3_ENV_FILE")
    if env_override:
        path = Path(env_override).expanduser()
        if require_explicit_exists and not path.exists():
            raise E3Error(f"Env file not found: {path}")
        return path, True

    return default_env_path(), True


def resolve_config(
    args: argparse.Namespace,
    *,
    require_explicit_exists: bool = True,
) -> CliEnvConfig:
    """Resolve effective CLI configuration obeying strict precedence.

    Precedence: CLI flags > process environment variables > env file > default (``nycu``).
    """
    env_path, env_enabled = resolve_env_path(args, require_explicit_exists=require_explicit_exists)
    env_exists = bool(env_path is not None and env_path.exists())
    file_values = load_env_file(env_path) if env_exists and env_path is not None else {}

    flag_url = getattr(args, "url", None)
    flag_site = getattr(args, "site", None)
    proc_url = os.environ.get("E3_URL") or None
    proc_site = os.environ.get("E3_SITE") or None
    file_url = file_values.get("E3_URL") or None
    file_site = file_values.get("E3_SITE") or None

    site_id: str | None = None
    preset: SitePreset | None = None
    if flag_url:
        base_url = normalize_base_url(flag_url)
        preset = find_site_by_url(base_url)
        site_id = preset.id if preset else None
        url_source = "flag"
    elif flag_site:
        preset = get_site_preset(flag_site)
        if preset is None:
            raise E3Error(f"Unknown site preset {flag_site!r}. Run 'e3 sites' to list presets.")
        base_url = normalize_base_url(preset.origin)
        site_id = preset.id
        url_source = "flag"
    elif proc_url:
        base_url = normalize_base_url(proc_url)
        preset = find_site_by_url(base_url)
        site_id = preset.id if preset else None
        url_source = "env"
    elif proc_site:
        preset = get_site_preset(proc_site)
        if preset is None:
            raise E3Error(f"Unknown site preset {proc_site!r}. Run 'e3 sites' to list presets.")
        base_url = normalize_base_url(preset.origin)
        site_id = preset.id
        url_source = "env"
    elif file_url:
        base_url = normalize_base_url(file_url)
        preset = find_site_by_url(base_url)
        site_id = preset.id if preset else None
        url_source = "file"
    elif file_site:
        preset = get_site_preset(file_site)
        if preset is None:
            raise E3Error(f"Unknown site preset {file_site!r}. Run 'e3 sites' to list presets.")
        base_url = normalize_base_url(preset.origin)
        site_id = preset.id
        url_source = "file"
    else:
        preset = get_site_preset("nycu")
        assert preset is not None
        base_url = normalize_base_url(preset.origin)
        site_id = preset.id
        url_source = "default"

    flag_token = getattr(args, "token", None)
    proc_token = os.environ.get("E3_TOKEN") or None
    file_token = file_values.get("E3_TOKEN") or None

    explicit_token = bool(flag_token or proc_token)
    token = flag_token or proc_token or file_token or None
    proc_private_token = os.environ.get("E3_PRIVATE_TOKEN") or None
    file_private_token = file_values.get("E3_PRIVATE_TOKEN") or None
    private_token = proc_private_token or file_private_token or None

    flag_username = getattr(args, "username", None)
    proc_username = os.environ.get("E3_USERNAME") or None
    file_username = file_values.get("E3_USERNAME") or None
    username = flag_username or proc_username or file_username or None

    proc_password = os.environ.get("E3_PASSWORD")
    file_password = file_values.get("E3_PASSWORD")
    password = proc_password if proc_password else (file_password if file_password else None)

    return CliEnvConfig(
        base_url=base_url,
        site_id=site_id,
        site_preset=preset,
        token=token,
        saved_token=bool(file_token),
        saved_password=bool(file_password),
        explicit_token=explicit_token,
        username=username,
        password=password,
        env_path=env_path,
        env_enabled=env_enabled,
        env_exists=env_exists,
        url_source=url_source,
        private_token=private_token,
    )


def _is_managed_env_dir(parent: Path) -> bool:
    try:
        return parent.resolve() == default_env_path().parent.resolve()
    except OSError:
        return False


def _ensure_private_parent(parent: Path) -> None:
    created = not parent.exists()
    if created:
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "posix" and (created or _is_managed_env_dir(parent)):
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass


def update_env_file(path: Path, updates: Mapping[str, str]) -> None:
    """Atomically update ``KEY=VALUE`` entries in ``path`` with mode ``0600``.

    Rejects keys or values containing ``\\n`` or ``\\r`` before touching disk.
    Preserves comments, blank lines, and ordering of untouched keys.
    Never modifies ``path`` on failure.
    """
    for key, value in updates.items():
        if "\n" in key or "\r" in key:
            raise E3Error(f"Invalid env key {key!r}: must not contain newlines.")
        if "\n" in value or "\r" in value:
            raise E3Error(f"Invalid value for env key {key!r}: must not contain newlines.")
    _ensure_private_parent(path.parent)
    existing_lines: list[str] = []
    if path.exists():
        try:
            existing_lines = path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            raise E3Error(f"Failed to read env file {path}: {exc}") from exc

    remaining = dict(updates)
    new_lines: list[str] = []
    for line in existing_lines:
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            new_lines.append(line)
            continue
        key, _ = line.split("=", 1)
        clean_key = key.strip()
        if clean_key in remaining:
            new_lines.append(f"{clean_key}={remaining.pop(clean_key)}")
        else:
            new_lines.append(line)

    for key, value in remaining.items():
        new_lines.append(f"{key}={value}")

    content = "\n".join(new_lines) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            if hasattr(os, "fchmod"):
                try:
                    os.fchmod(fh.fileno(), 0o600)
                except OSError:
                    pass
            fh.write(content)
            fh.flush()
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def save_password(path: Path, password: str, username: str | None = None) -> None:
    """Persist a password explicitly chosen by the user in plaintext."""
    updates: dict[str, str] = {}
    if username:
        updates["E3_USERNAME"] = username
    updates["E3_PASSWORD"] = password
    update_env_file(path, updates)


def offer_password_save(
    config: CliEnvConfig,
    username: str,
    password: str,
    *,
    interactive: bool,
) -> bool:
    """Ask an interactive user before saving their password in plaintext."""
    if not interactive or not config.env_enabled or config.env_path is None:
        return False
    render_message(
        "saving your password stores it as plaintext in the local env file. "
        "The file is restricted to your OS user (0600), but processes running as you, "
        "root, and exposed backups can still read it.",
        level="warning",
    )
    try:
        print("Save password for automatic token refresh? [y/N] ", end="", file=sys.stderr, flush=True)
        answer = input("").strip().lower()
    except EOFError:
        return False
    if answer not in {"y", "yes"}:
        return False
    save_password(config.env_path, password, username)
    render_message(f"saved E3_USERNAME and E3_PASSWORD to {config.env_path}", level="note")
    return True


def clear_saved_credentials(path: Path) -> None:
    """Remove saved token, username, and password while preserving other env lines."""
    if not path.exists():
        return
    try:
        existing_lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise E3Error(f"Failed to read env file {path}: {exc}") from exc

    credential_keys = {"E3_TOKEN", "E3_PRIVATE_TOKEN", "E3_USERNAME", "E3_PASSWORD"}
    retained = [
        line
        for line in existing_lines
        if "=" not in line or line.split("=", 1)[0].strip() not in credential_keys
    ]
    if len(retained) == len(existing_lines):
        return

    content = "\n".join(retained) + ("\n" if retained else "")
    _ensure_private_parent(path.parent)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            if hasattr(os, "fchmod"):
                try:
                    os.fchmod(fh.fileno(), 0o600)
                except OSError:
                    pass
            fh.write(content)
            fh.flush()
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def save_login_token(
    args: argparse.Namespace,
    config: CliEnvConfig,
    token: str,
    *,
    private_token: str | None = None,
) -> Path:
    """Persist ``E3_TOKEN``, optional ``E3_PRIVATE_TOKEN``, and ``E3_SITE``/``E3_URL`` (never ``E3_PASSWORD``)."""
    if not config.env_enabled or config.env_path is None:
        raise E3Error("Cannot persist credentials together with --no-env-file.")
    updates: dict[str, str] = {"E3_TOKEN": token}
    if private_token:
        updates["E3_PRIVATE_TOKEN"] = private_token
    if getattr(args, "url", None) or (config.site_id is None):
        updates["E3_URL"] = config.base_url
    elif config.site_id:
        updates["E3_SITE"] = config.site_id
    else:
        updates["E3_URL"] = config.base_url
    update_env_file(config.env_path, updates)
    return config.env_path


def _is_auth_failure(exc: BaseException) -> bool:
    return isinstance(exc, AuthError) or (
        isinstance(exc, MoodleError) and exc.errorcode in _RETRYABLE_ERRORCODES
    )


def _sso_hint_message(config: CliEnvConfig, detail: str) -> str:
    label = config.site_id or config.base_url
    return f"{detail} Site {label!r} is SSO-only; run 'e3 sso' to refresh your token."


def _login_and_persist(config: CliEnvConfig, *, reason: str) -> MoodleClient:
    assert config.username and config.password
    client = MoodleClient.login(config.base_url, config.username, config.password, read_only=True)
    if config.env_path is not None and config.env_exists and client.token:
        updates: dict[str, str] = {"E3_TOKEN": client.token}
        if client.private_token:
            updates["E3_PRIVATE_TOKEN"] = client.private_token
        update_env_file(config.env_path, updates)
        render_message(f"{reason}; refreshed E3_TOKEN in {config.env_path}", level="note")
    return client


def _interactive_login(config: CliEnvConfig, username: str, password: str, *, reason: str) -> MoodleClient:
    client = MoodleClient.login(config.base_url, username, password, read_only=True)
    if config.env_enabled and config.env_path is not None:
        if config.env_exists:
            updates: dict[str, str] = {"E3_TOKEN": client.token or ""}
            if client.private_token:
                updates["E3_PRIVATE_TOKEN"] = client.private_token
            update_env_file(config.env_path, updates)
            render_message(f"{reason}; refreshed E3_TOKEN in {config.env_path}", level="note")
        offer_password_save(config, username, password, interactive=True)
    return client


def _invoke_with_cache(
    args: argparse.Namespace,
    config: CliEnvConfig,
    client: MoodleClient,
    fn: Callable[[Any], _T],
) -> _T:
    if getattr(args, "no_cache", False):
        return fn(client)
    disk_store = DiskCacheStore(default_cache_path()) if config.env_enabled else None
    try:
        with CachingMoodleClient(client, disk_store=disk_store) as cached:
            return fn(cached)
    finally:
        if disk_store is not None:
            disk_store.close()


def run_with_client(args: argparse.Namespace, fn: Callable[[MoodleClient], _T]) -> _T:
    """Execute ``fn(client)`` with env-file resolution and optional AuthError relogin."""
    config = resolve_config(args)

    if config.token:
        try:
            with MoodleClient(
                config.base_url,
                config.token,
                private_token=config.private_token,
                read_only=True,
            ) as client:
                return _invoke_with_cache(args, config, client, fn)
        except MoodleError as exc:
            if not _is_auth_failure(exc):
                raise
            if config.sso_only:
                raise AuthError(
                    _sso_hint_message(config, str(exc)),
                    errorcode=exc.errorcode,
                    exception=exc.exception,
                    raw=exc.raw,
                ) from exc
            if not config.auto_relogin_allowed:
                if (
                    config.env_enabled
                    and not config.sso_only
                    and config.username
                    and not config.password
                    and not config.explicit_token
                    and is_interactive(args)
                ):
                    password = getpass.getpass(
                        f"Password for {config.username} ({config.base_url}): "
                    )
                    with _interactive_login(
                        config, config.username, password, reason="token expired"
                    ) as refreshed:
                        return _invoke_with_cache(args, config, refreshed, fn)
                raise
            with _login_and_persist(config, reason="token expired") as refreshed:
                return _invoke_with_cache(args, config, refreshed, fn)

    if config.sso_only:
        raise NotLoggedInError(_sso_hint_message(config, "No E3_TOKEN available."))

    if config.auto_relogin_allowed:
        with _login_and_persist(config, reason="no cached E3_TOKEN") as client:
            return _invoke_with_cache(args, config, client, fn)

    if config.username and config.password:
        with MoodleClient.login(
            config.base_url, config.username, config.password, read_only=True
        ) as client:
            return _invoke_with_cache(args, config, client, fn)

    if config.username:
        if not is_interactive(args):
            raise E3Error(
                "No E3_TOKEN or E3_PASSWORD available in non-interactive mode. "
                "Configure ~/.config/e3-sdk/env or pass --token."
            )
        password = getpass.getpass(f"Password for {config.username} ({config.base_url}): ")
        with _interactive_login(
            config, config.username, password, reason="no cached E3_TOKEN"
        ) as client:
            return _invoke_with_cache(args, config, client, fn)

    raise NotLoggedInError(
        "Not logged in. Run 'e3 login' (or 'e3 sso' for SSO-only sites), "
        "or pass --token / set E3_TOKEN."
    )
