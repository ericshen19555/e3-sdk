# Copyright (c) 2026 e3-sdk Contributors
#
# Adapted from EM3 (https://github.com/elvisdragonmao/EM3)
# Copyright (c) EM3 Contributors (Elvis Dragon Mao and contributors)
# Licensed under the Apache License, Version 2.0 (http://www.apache.org/licenses/LICENSE-2.0)
# Upstream commit: bca683c05101d1ab11494aab4adf8e5e6ba99d2d
# Upstream source(s):
#   - src/features/mail/api.ts
# Modifications:
#   - Ported read-only internal mail WS functions for local_dcpcmail (NYCU) and
#     local_mail (CCU) into typed Python dataclasses and helpers.
#   - Excluded local_*_set_unread to preserve the strictly read-only SDK boundary.

"""Read-only internal mail client for ``local_dcpcmail`` (NYCU) and ``local_mail`` (CCU).

.. warning::
   While this module strictly omits ``local_*_set_unread`` and only invokes read
   web service functions verified in EM3, some server-side versions of
   ``local_mail`` / ``local_dcpcmail`` may mark an unread message as read when
   ``get_message`` is called. See ``mail.md`` for details.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from e3_sdk.core.client import MoodleClient
from e3_sdk.core.sites import find_site_by_url

SUPPORTED_MAIL_PLUGINS: tuple[str, ...] = ("dcpcmail", "mail")
VALID_FOLDERS: tuple[str, ...] = (
    "inbox",
    "starred",
    "sent",
    "drafts",
    "trash",
    "course",
)
PAGE_SIZE: int = 30


@dataclass(slots=True)
class MailPerson:
    """Sender or recipient metadata in an internal mail message."""

    id: int
    fullname: str
    pictureurl: str | None = None
    type: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MailPerson:
        return cls(
            id=int(data["id"]),
            fullname=str(data.get("fullname") or ""),
            pictureurl=data.get("pictureurl"),
            type=data.get("type"),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MailLabel:
    """A user-defined mail label."""

    id: int
    name: str
    color: str
    unread: int | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MailLabel:
        unread = data.get("unread")
        return cls(
            id=int(data["id"]),
            name=str(data.get("name") or ""),
            color=str(data.get("color") or ""),
            unread=int(unread) if unread is not None else None,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MailCourse:
    """Course descriptor associated with a mail item or menu entry."""

    id: int
    shortname: str
    fullname: str | None = None
    unread: int | None = None
    visible: bool | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MailCourse:
        unread = data.get("unread")
        visible = data.get("visible")
        return cls(
            id=int(data["id"]),
            shortname=str(data.get("shortname") or ""),
            fullname=data.get("fullname"),
            unread=int(unread) if unread is not None else None,
            visible=bool(visible) if visible is not None else None,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MailAttachment:
    """Attachment metadata attached to a mail message or reference."""

    filename: str
    mimetype: str
    filesize: int
    fileurl: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MailAttachment:
        return cls(
            filename=str(data.get("filename") or ""),
            mimetype=str(data.get("mimetype") or ""),
            filesize=int(data.get("filesize") or 0),
            fileurl=str(data.get("fileurl") or ""),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MailSummary:
    """Summary entry returned by mail index and search endpoints."""

    id: int
    subject: str
    attachments: int
    draft: bool
    time: int
    unread: bool
    starred: bool
    course: MailCourse
    sender: MailPerson
    recipients: list[MailPerson] = field(default_factory=list)
    labels: list[MailLabel] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MailSummary:
        return cls(
            id=int(data["id"]),
            subject=str(data.get("subject") or ""),
            attachments=int(data.get("attachments") or 0),
            draft=bool(data.get("draft")),
            time=int(data.get("time") or 0),
            unread=bool(data.get("unread")),
            starred=bool(data.get("starred")),
            course=MailCourse.from_dict(data.get("course") or {"id": 0, "shortname": ""}),
            sender=MailPerson.from_dict(data.get("sender") or {"id": 0, "fullname": ""}),
            recipients=[MailPerson.from_dict(r) for r in (data.get("recipients") or [])],
            labels=[MailLabel.from_dict(lbl) for lbl in (data.get("labels") or [])],
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MailReference:
    """Quoted/previous message in a thread reference chain."""

    id: int
    subject: str
    content: str
    format: int
    time: int
    sender: MailPerson
    attachments: list[MailAttachment] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MailReference:
        return cls(
            id=int(data["id"]),
            subject=str(data.get("subject") or ""),
            content=str(data.get("content") or ""),
            format=int(data.get("format") or 0),
            time=int(data.get("time") or 0),
            sender=MailPerson.from_dict(data.get("sender") or {"id": 0, "fullname": ""}),
            attachments=[MailAttachment.from_dict(a) for a in (data.get("attachments") or [])],
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MailMessage:
    """Full internal mail message returned by ``local_*_get_message``.

    Note: Calling ``get_mail_message`` on an unread message may trigger a
    server-side read-state update on some Moodle ``local_mail`` /
    ``local_dcpcmail`` deployments.
    """

    id: int
    subject: str
    draft: bool
    time: int
    unread: bool
    starred: bool
    course: MailCourse
    sender: MailPerson
    content: str
    format: int
    recipients: list[MailPerson] = field(default_factory=list)
    labels: list[MailLabel] = field(default_factory=list)
    attachments: list[MailAttachment] = field(default_factory=list)
    references: list[MailReference] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MailMessage:
        return cls(
            id=int(data["id"]),
            subject=str(data.get("subject") or ""),
            draft=bool(data.get("draft")),
            time=int(data.get("time") or 0),
            unread=bool(data.get("unread")),
            starred=bool(data.get("starred")),
            course=MailCourse.from_dict(data.get("course") or {"id": 0, "shortname": ""}),
            sender=MailPerson.from_dict(data.get("sender") or {"id": 0, "fullname": ""}),
            content=str(data.get("content") or ""),
            format=int(data.get("format") or 0),
            recipients=[MailPerson.from_dict(r) for r in (data.get("recipients") or [])],
            labels=[MailLabel.from_dict(lbl) for lbl in (data.get("labels") or [])],
            attachments=[MailAttachment.from_dict(a) for a in (data.get("attachments") or [])],
            references=[MailReference.from_dict(ref) for ref in (data.get("references") or [])],
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MailMenu:
    """Folder counts, courses, and labels returned by ``local_*_get_menu``."""

    unread: int
    drafts: int
    courses: list[MailCourse] = field(default_factory=list)
    labels: list[MailLabel] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MailMenu:
        return cls(
            unread=int(data.get("unread") or 0),
            drafts=int(data.get("drafts") or 0),
            courses=[MailCourse.from_dict(c) for c in (data.get("courses") or [])],
            labels=[MailLabel.from_dict(lbl) for lbl in (data.get("labels") or [])],
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _normalize_plugin_name(plugin: str) -> str:
    short = plugin.strip().lower().removeprefix("local_")
    if short not in SUPPORTED_MAIL_PLUGINS:
        raise ValueError(
            f"Unsupported mail plugin {plugin!r}; expected one of {SUPPORTED_MAIL_PLUGINS}"
        )
    return short


def detect_mail_plugin(
    base_url: str, *, plugin: str | None = None
) -> str | None:
    """Resolve the mail plugin short name (``dcpcmail`` or ``mail``) for a site URL."""
    if plugin is not None:
        return _normalize_plugin_name(plugin)
    preset = find_site_by_url(base_url)
    if preset is None:
        return None
    detected = getattr(preset, "mail_plugin", None) or getattr(
        preset, "mailPlugin", None
    )
    if not detected:
        return None
    return _normalize_plugin_name(str(detected))


def _require_plugin(client: MoodleClient, plugin: str | None = None) -> str:
    resolved = detect_mail_plugin(client.base_url, plugin=plugin)
    if not resolved:
        raise ValueError(
            f"Internal mail plugin could not be detected for {client.base_url!r}; "
            "pass plugin='dcpcmail' or plugin='mail' explicitly."
        )
    return resolved


def _validate_folder(folder: str) -> str:
    normalized = folder.strip().lower()
    if normalized not in VALID_FOLDERS:
        raise ValueError(
            f"Invalid mail folder {folder!r}; expected one of {VALID_FOLDERS}"
        )
    return normalized


def mail_supported(client: MoodleClient, *, plugin: str | None = None) -> bool:
    """Return True if the client's site supports ``local_dcpcmail`` or ``local_mail``."""
    try:
        return detect_mail_plugin(client.base_url, plugin=plugin) is not None
    except ValueError:
        return False


def get_unread_count(client: MoodleClient, *, plugin: str | None = None) -> int:
    """Fetch total unread mail count via ``local_{plugin}_get_unread_count``."""
    short = _require_plugin(client, plugin)
    result = client.call(f"local_{short}_get_unread_count")
    return int(result or 0)


def get_mail_menu(client: MoodleClient, *, plugin: str | None = None) -> MailMenu:
    """Fetch mail menu counts, courses, and labels via ``local_{plugin}_get_menu``."""
    short = _require_plugin(client, plugin)
    result = client.call(f"local_{short}_get_menu")
    return MailMenu.from_dict(result)


def list_mail(
    client: MoodleClient,
    *,
    folder: str = "inbox",
    itemid: int = 0,
    query: str = "",
    page: int = 0,
    limit: int = PAGE_SIZE,
    plugin: str | None = None,
) -> dict[str, Any]:
    """List or search messages in a mail folder.

    Uses ``local_{plugin}_get_index`` when ``query`` is empty and
    ``local_{plugin}_search_index`` when ``query`` is non-empty.
    """
    short = _require_plugin(client, plugin)
    folder_name = _validate_folder(folder)
    if query:
        result = client.call(
            f"local_{short}_search_index",
            {
                "type": folder_name,
                "itemid": int(itemid),
                "query": {"content": query, "limit": int(limit)},
            },
        )
    else:
        result = client.call(
            f"local_{short}_get_index",
            {
                "type": folder_name,
                "itemid": int(itemid),
                "offset": int(page) * int(limit),
                "limit": int(limit),
            },
        )
    raw_total = result.get("totalcount")
    return {
        "plugin": short,
        "folder": folder_name,
        "totalcount": int(raw_total) if raw_total is not None else None,
        "messages": [MailSummary.from_dict(m) for m in (result.get("messages") or [])],
    }


def search_mail(
    client: MoodleClient,
    query: str,
    *,
    folder: str = "inbox",
    itemid: int = 0,
    limit: int = PAGE_SIZE,
    plugin: str | None = None,
) -> dict[str, Any]:
    """Search internal mail via ``local_{plugin}_search_index``."""
    return list_mail(
        client,
        folder=folder,
        itemid=itemid,
        query=query,
        limit=limit,
        plugin=plugin,
    )


def get_mail_message(
    client: MoodleClient,
    message_id: int,
    *,
    plugin: str | None = None,
) -> MailMessage:
    """Fetch a single message and its thread references via ``local_{plugin}_get_message``.

    Side-effect note: ``e3-sdk`` never calls ``local_*_set_unread``, but some
    ``local_mail`` / ``local_dcpcmail`` server implementations may mark an
    unread message as read on the server when ``get_message`` is invoked.
    """
    short = _require_plugin(client, plugin)
    result = client.call(f"local_{short}_get_message", {"id": int(message_id)})
    return MailMessage.from_dict(result)


def mail_url(
    base_url: str,
    message_id: int | None = None,
    *,
    plugin: str | None = None,
) -> str:
    """Build the web URL for the internal mail inbox or a specific message."""
    short = detect_mail_plugin(base_url, plugin=plugin)
    if not short:
        raise ValueError(
            f"Internal mail plugin could not be detected for {base_url!r}; "
            "pass plugin='dcpcmail' or plugin='mail' explicitly."
        )
    root = base_url.rstrip("/")
    if message_id is not None:
        return f"{root}/local/{short}/view.php?t=inbox&m={int(message_id)}"
    return f"{root}/local/{short}/view.php?t=inbox&c=1"
