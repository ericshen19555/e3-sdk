# Copyright (c) 2026 e3-sdk Contributors
# Licensed under the Apache License, Version 2.0 (see LICENSE).
#
# Adapted from EM3 (https://github.com/elvisdragonmao/EM3)
#   Source: src/features/course/materials.ts
#   Commit: bca683c05101d1ab11494aab4adf8e5e6ba99d2d
#   Copyright (c) EM3 Contributors (Elvis Dragon Mao and contributors)
#
# Modifications: Ported material normalization and folder intro backfilling
# to pure Python dataclasses, removed browser zip/download helpers, added
# batch fetching via call_many_safe, explicit mod_supervideo skip tracking,
# dates[] keying by dataid, and incremental update summarization.

"""Course contents, materials normalization, folder backfill, and updates."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from e3_sdk.core.client import MoodleClient
from e3_sdk.core.files import guess_extension, is_video_filename

MATERIAL_MODS: dict[str, str] = {
    "folder": "folder",
    "resource": "resource",
    "url": "url",
    "supervideo": "video",
    "page": "page",
    "book": "page",
    "label": "other",
}

SUPERVIDEO_SKIPPED_REASON = "mod_supervideo exposes no read-only source URL"

_SLIDES_EXTS = {"ppt", "pptx", "key", "odp"}
_DOC_EXTS = {"doc", "docx", "odt", "rtf", "txt", "md"}
_SHEET_EXTS = {"xls", "xlsx", "csv", "ods"}
_VIDEO_EXTS = {"mp4", "mov", "webm", "mkv", "m4v"}
_IMAGE_EXTS = {"png", "jpg", "jpeg", "gif", "webp", "svg", "heic"}
_ARCHIVE_EXTS = {"zip", "rar", "7z", "tar", "gz"}
_AUDIO_EXTS = {"mp3", "m4a", "wav"}
_CODE_EXTS = {
    "c", "cpp", "h", "py", "java", "js", "ts", "ipynb", "v", "sv", "sh", "json",
}


@dataclass
class MaterialFile:
    """Normalized file entry inside a course module or folder intro."""

    key: str
    filename: str
    filepath: str
    url: str
    size: int
    ext: str
    kind: str
    is_video: bool
    timemodified: int
    is_intro_file: bool = False
    server_mimetype: str = ""


@dataclass
class MaterialDate:
    """Structured date metadata keyed by Moodle ``dataid``."""

    dataid: str
    label: str
    timestamp: int


@dataclass
class MaterialItem:
    """Normalized course material module."""

    cmid: int
    instance: int
    modname: str
    kind: str
    title: str
    section_id: int
    section_name: str
    visible: bool
    description: str
    afterlink: str
    url: str | None
    href: str | None
    files: list[MaterialFile]
    intro_files: list[MaterialFile]
    dates: dict[str, int]
    raw_dates: list[MaterialDate]
    timemodified: int
    skipped_reason: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class CourseMaterials:
    """Normalized materials for a single course."""

    course_id: int
    sections: list[dict[str, Any]]
    items: list[MaterialItem]
    folders: list[MaterialItem]
    resources: list[MaterialItem]
    urls: list[MaterialItem]
    pages: list[MaterialItem]
    labels: list[MaterialItem]
    supervideo_items: list[MaterialItem]
    other_items: list[MaterialItem] = field(default_factory=list)


def _normalize_ext(filename: str) -> str:
    """Return lowercase extension without leading dot using ``guess_extension``."""
    return guess_extension(filename).lstrip(".").lower()


def infer_file_kind(filename: str) -> str:
    """Infer file category strictly from filename extension, never server mimetype."""
    if is_video_filename(filename):
        return "video"
    ext = _normalize_ext(filename)
    if ext == "pdf":
        return "pdf"
    if ext in _SLIDES_EXTS:
        return "slides"
    if ext in _DOC_EXTS:
        return "doc"
    if ext in _SHEET_EXTS:
        return "sheet"
    if ext in _VIDEO_EXTS:
        return "video"
    if ext in _IMAGE_EXTS:
        return "image"
    if ext in _ARCHIVE_EXTS:
        return "archive"
    if ext in _AUDIO_EXTS:
        return "audio"
    if ext in _CODE_EXTS:
        return "code"
    return "file"


def _normalize_filepath(filepath: str | None) -> str:
    """Preserve subdirectory structure with consistent leading/trailing slashes."""
    if not filepath:
        return "/"
    parts = [p for p in filepath.replace("\\", "/").split("/") if p]
    if not parts:
        return "/"
    return "/" + "/".join(parts) + "/"


def _parse_file_entry(
    cmid: int,
    entry: dict[str, Any],
    *,
    is_intro_file: bool = False,
) -> MaterialFile:
    filename = str(entry.get("filename") or "")
    filepath = _normalize_filepath(entry.get("filepath"))
    url = str(entry.get("fileurl") or entry.get("url") or "")
    prefix = f"{cmid}:intro:" if is_intro_file else f"{cmid}:"
    return MaterialFile(
        key=f"{prefix}{filepath}{filename}",
        filename=filename,
        filepath=filepath,
        url=url,
        size=int(entry.get("filesize") or 0),
        ext=_normalize_ext(filename),
        kind=infer_file_kind(filename),
        is_video=bool(is_video_filename(filename)),
        timemodified=int(entry.get("timemodified") or 0),
        is_intro_file=is_intro_file,
        server_mimetype=str(entry.get("mimetype") or ""),
    )


def _parse_dates(raw_dates: Any) -> tuple[dict[str, int], list[MaterialDate]]:
    """Extract Moodle ``dates[]`` keyed by ``dataid`` rather than localized labels."""
    by_id: dict[str, int] = {}
    parsed: list[MaterialDate] = []
    if not isinstance(raw_dates, list):
        return by_id, parsed
    for entry in raw_dates:
        if not isinstance(entry, dict):
            continue
        dataid = str(entry.get("dataid") or "").strip()
        ts = entry.get("timestamp")
        if not dataid or ts is None:
            continue
        timestamp = int(ts)
        by_id[dataid] = timestamp
        parsed.append(
            MaterialDate(
                dataid=dataid,
                label=str(entry.get("label") or ""),
                timestamp=timestamp,
            )
        )
    return by_id, parsed


def _module_href(base_url: str | None, modname: str, cmid: int) -> str | None:
    if not base_url:
        return f"/mod/{modname}/view.php?id={cmid}"
    return f"{base_url.rstrip('/')}/mod/{modname}/view.php?id={cmid}"


def get_pages_by_courses(client: MoodleClient, course_ids: Sequence[int]) -> list[dict[str, Any]]:
    """Fetch page bodies and content files for the specified courses."""
    ids = sorted({int(cid) for cid in course_ids})
    if not ids:
        return []
    result = client.call("mod_page_get_pages_by_courses", {"courseids": ids})
    return list(result.get("pages") or []) if isinstance(result, dict) else []


def build_course_materials(
    course_id: int,
    sections: Sequence[dict[str, Any]],
    *,
    folder_map: dict[int, dict[str, Any]] | None = None,
    base_url: str | None = None,
) -> CourseMaterials:
    """Normalize raw ``core_course_get_contents`` sections into :class:`CourseMaterials`."""
    folders_lookup = folder_map or {}
    items: list[MaterialItem] = []
    folders: list[MaterialItem] = []
    resources: list[MaterialItem] = []
    urls: list[MaterialItem] = []
    pages: list[MaterialItem] = []
    labels: list[MaterialItem] = []
    supervideo_items: list[MaterialItem] = []
    other_items: list[MaterialItem] = []

    for section in sections:
        if section.get("uservisible") is False:
            continue
        section_id = int(section.get("id") or 0)
        section_name = str(section.get("name") or "")
        for mod in section.get("modules") or []:
            modname = str(mod.get("modname") or "")
            kind = MATERIAL_MODS.get(modname)
            if kind is None or mod.get("uservisible") is False:
                continue

            cmid = int(mod.get("id") or 0)
            instance = int(mod.get("instance") or 0)
            description = str(mod.get("description") or "")
            afterlink = str(mod.get("afterlink") or "")
            contents = mod.get("contents") or []
            dates_map, raw_dates = _parse_dates(mod.get("dates"))
            contents_info = mod.get("contentsinfo") or {}

            files: list[MaterialFile] = []
            intro_files: list[MaterialFile] = []
            folder_timemodified = 0
            url_target: str | None = None
            href: str | None = None
            skipped_reason: str | None = None

            if modname == "supervideo":
                skipped_reason = SUPERVIDEO_SKIPPED_REASON
                href = _module_href(base_url, modname, cmid)
            else:
                files = [
                    _parse_file_entry(cmid, entry)
                    for entry in contents
                    if isinstance(entry, dict)
                    and (entry.get("type") == "file" or (
                        not entry.get("type") and entry.get("filename") and entry.get("fileurl")
                    ))
                ]
                if modname == "url":
                    for entry in contents:
                        if isinstance(entry, dict) and entry.get("type") == "url":
                            url_target = str(entry.get("fileurl") or entry.get("url") or "") or None
                            break
                    href = url_target
                elif modname == "folder":
                    folder_info = folders_lookup.get(cmid)
                    if folder_info:
                        folder_timemodified = int(folder_info.get("timemodified") or 0)
                        folder_intro = str(folder_info.get("intro") or "")
                        if folder_intro:
                            description = folder_intro
                        intro_files = [
                            _parse_file_entry(cmid, entry, is_intro_file=True)
                            for entry in (folder_info.get("introfiles") or [])
                            if isinstance(entry, dict)
                        ]
                elif modname in ("page", "book"):
                    href = _module_href(base_url, modname, cmid)

            all_times = [
                *(f.timemodified for f in files),
                *(f.timemodified for f in intro_files),
                int(contents_info.get("lastmodified") or 0),
                folder_timemodified,
            ]
            latest_time = max(all_times, default=0)

            item = MaterialItem(
                cmid=cmid,
                instance=instance,
                modname=modname,
                kind=kind,
                title=str(mod.get("name") or ""),
                section_id=section_id,
                section_name=section_name,
                visible=bool(mod.get("uservisible", True)),
                description=description,
                afterlink=afterlink,
                url=url_target,
                href=href,
                files=files,
                intro_files=intro_files,
                dates=dates_map,
                raw_dates=raw_dates,
                timemodified=latest_time,
                skipped_reason=skipped_reason,
                raw=mod,
            )
            items.append(item)
            if modname == "folder":
                folders.append(item)
            elif modname == "resource":
                resources.append(item)
            elif modname == "url":
                urls.append(item)
            elif modname in ("page", "book"):
                pages.append(item)
            elif modname == "label":
                labels.append(item)
            elif modname == "supervideo":
                supervideo_items.append(item)
            else:
                other_items.append(item)

    return CourseMaterials(
        course_id=int(course_id),
        sections=list(sections),
        items=items,
        folders=folders,
        resources=resources,
        urls=urls,
        pages=pages,
        labels=labels,
        supervideo_items=supervideo_items,
        other_items=other_items,
    )


def get_course_contents(client: MoodleClient, course_id: int) -> list[dict[str, Any]]:
    """Fetch raw course sections and modules via ``core_course_get_contents``."""
    res = client.call("core_course_get_contents", {"courseid": int(course_id)})
    return list(res) if isinstance(res, list) else []


def get_folders_by_courses(
    client: MoodleClient,
    course_ids: Sequence[int],
) -> list[dict[str, Any]]:
    """Fetch folder intros and ``introfiles`` via ``mod_folder_get_folders_by_courses``.

    ``core_course_get_contents`` omits folder descriptions when
    ``showdescription`` is disabled, so empty folders with embedded videos or
    external links are only visible here.
    """
    unique_ids = sorted({int(cid) for cid in course_ids})
    if not unique_ids:
        return []
    res = client.call("mod_folder_get_folders_by_courses", {"courseids": unique_ids})
    return list(res.get("folders", [])) if isinstance(res, dict) else []


def _index_folders_by_cmid(folders: Sequence[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    return {
        int(f["coursemodule"]): f
        for f in folders
        if isinstance(f, dict) and f.get("coursemodule") is not None
    }


def get_course_materials(
    client: MoodleClient,
    course_id: int,
    *,
    folder_map: dict[int, dict[str, Any]] | None = None,
) -> CourseMaterials:
    """Fetch and normalize all materials for one course, backfilling folder intros."""
    cid = int(course_id)
    if folder_map is None and hasattr(client, "call_many_safe"):
        results = client.call_many_safe(
            [
                ("core_course_get_contents", {"courseid": cid}),
                ("mod_folder_get_folders_by_courses", {"courseids": [cid]}),
            ]
        )
        contents_entry, folders_entry = results
        if not contents_entry.get("ok"):
            raise contents_entry["error"]
        if not folders_entry.get("ok"):
            raise folders_entry["error"]
        raw_sections = contents_entry.get("data")
        raw_folders = folders_entry.get("data")
        sections = list(raw_sections) if isinstance(raw_sections, list) else []
        folders = list(raw_folders.get("folders", [])) if isinstance(raw_folders, dict) else []
        resolved_folders = _index_folders_by_cmid(folders)
    else:
        sections = get_course_contents(client, cid)
        resolved_folders = (
            folder_map
            if folder_map is not None
            else _index_folders_by_cmid(get_folders_by_courses(client, [cid]))
        )
    return build_course_materials(
        cid,
        sections,
        folder_map=resolved_folders,
        base_url=client.base_url,
    )


def get_courses_materials_batch(
    client: MoodleClient,
    course_ids: Sequence[int],
) -> dict[int, CourseMaterials]:
    """Fetch materials and folder intros for multiple courses in one ``call_many_safe`` batch."""
    unique_ids = sorted({int(cid) for cid in course_ids})
    if not unique_ids:
        return {}

    requests_list: list[tuple[str, dict[str, Any]]] = [
        ("core_course_get_contents", {"courseid": cid})
        for cid in unique_ids
    ]
    requests_list.append(("mod_folder_get_folders_by_courses", {"courseids": unique_ids}))
    results = client.call_many_safe(requests_list)
    contents_results = results[: len(unique_ids)]
    folders_entry = results[len(unique_ids)]
    if not folders_entry.get("ok"):
        raise folders_entry["error"]
    raw_folders = folders_entry.get("data")
    folders = list(raw_folders.get("folders", [])) if isinstance(raw_folders, dict) else []
    folder_map = _index_folders_by_cmid(folders)

    out: dict[int, CourseMaterials] = {}
    for cid, entry in zip(unique_ids, contents_results):
        sections = entry.get("data") if isinstance(entry, dict) and entry.get("ok") else None
        if not isinstance(sections, list):
            continue
        out[cid] = build_course_materials(
            cid,
            sections,
            folder_map=folder_map,
            base_url=client.base_url,
        )
    return out


def get_updates_since(
    client: MoodleClient,
    course_id: int,
    since_timestamp: int,
) -> list[dict[str, Any]]:
    """Return incremental module updates via ``core_course_get_updates_since``."""
    res = client.call(
        "core_course_get_updates_since",
        {"courseid": int(course_id), "since": int(since_timestamp)},
    )
    return list(res.get("instances", [])) if isinstance(res, dict) else []


def summarize_updated_cmids(updates: Sequence[dict[str, Any]]) -> dict[int, list[str]]:
    """Map updated module ``cmid`` -> deduplicated update area names."""
    summary: dict[int, list[str]] = {}
    for instance in updates:
        if not isinstance(instance, dict):
            continue
        if instance.get("contextlevel") != "module":
            continue
        raw_cmid = instance.get("id")
        if raw_cmid is None:
            continue
        cmid = int(raw_cmid)
        names = summary.setdefault(cmid, [])
        for entry in instance.get("updates") or []:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            if name and name not in names:
                names.append(name)
    return summary
