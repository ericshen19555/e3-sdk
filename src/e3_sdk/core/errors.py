# Copyright (c) EM3 Contributors (elvisdragonmao/EM3)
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
#
# Adapted from EM3 commit bca683c05101d1ab11494aab4adf8e5e6ba99d2d:
#   - src/lib/moodle/client.ts
#   - src/lib/moodle/site.ts
# Modifications:
#   - Extracted exception hierarchy and Moodle error payload detection into a standalone stdlib module.
#   - Added ReadOnlyViolationError, InvalidSiteError, and AuthError subclass.

from __future__ import annotations

from typing import Any, TypeGuard

AUTH_ERROR_CODES: frozenset[str] = frozenset(
    {
        "invalidtoken",
        "requireloginerror",
    }
)


class E3Error(Exception):
    """Base exception for all e3-sdk errors."""


class MoodleError(E3Error):
    """Error returned by a Moodle web service or transport layer."""

    def __init__(
        self,
        message: str,
        errorcode: str = "unknown",
        *,
        exception: str | None = None,
        raw: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message: str = message
        self.errorcode: str = errorcode
        self.exception: str | None = exception
        self.raw: dict[str, Any] = dict(raw) if raw is not None else {}

    @property
    def is_auth_error(self) -> bool:
        """True when the token is missing, invalid, or revoked."""
        return self.errorcode in AUTH_ERROR_CODES

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> MoodleError:
        """Build an AuthError or MoodleError from a Moodle JSON error object."""
        errorcode = str(payload.get("errorcode") or "unknown")
        message = str(payload.get("message") or payload.get("error") or errorcode)
        exc_name = payload.get("exception")
        exc_str = str(exc_name) if exc_name is not None else None
        target_cls = AuthError if errorcode in AUTH_ERROR_CODES else cls
        return target_cls(message, errorcode=errorcode, exception=exc_str, raw=payload)


class AuthError(MoodleError):
    """Authentication or token failure returned by Moodle."""


class ReadOnlyViolationError(E3Error):
    """Raised when a non-read-only Moodle web service function is blocked."""


class InvalidSiteError(E3Error):
    """Raised when a Moodle base URL is missing, insecure, or malformed."""


class DownloadCancelledError(E3Error):
    """Raised when a download or export plan is cancelled."""


def is_moodle_error_payload(payload: Any) -> TypeGuard[dict[str, Any]]:
    """Return True when a decoded JSON payload represents a Moodle error.

    Matches both web service errors (``{"exception", "errorcode", "message"}``)
    and login token errors (``{"error", "errorcode"}``).
    """
    return (
        isinstance(payload, dict)
        and "errorcode" in payload
        and ("exception" in payload or "error" in payload)
    )
