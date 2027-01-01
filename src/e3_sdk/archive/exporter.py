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

"""High-level incremental course archiver producing Git-friendly directory trees."""

from __future__ import annotations

import json
import os
import posixpath
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlsplit

from .downloader import ConcurrentDownloader, DownloadTask
from .config import load_local_exclusions
from .git_sync import GitArchive, PendingCommit, localize_change_type
from .html_md import extract_pluginfile_urls, html_to_markdown
from .paths import build_archive_path
from .policy import select_courses
from e3_sdk.core.client import MoodleClient
from e3_sdk.core.errors import E3Error
from e3_sdk.core.files import deduplicate_filename, sanitize_filename
from e3_sdk.domains.announcements import (
    clean_author,
    flatten_thread,
    get_course_announcements,
    get_site_news,
)
from e3_sdk.domains.assignments import get_course_assignments
from e3_sdk.domains.courses import (
    ParsedCourse,
    get_enrolled_courses,
    get_user_course_roles,
    parse_course,
)
from e3_sdk.domains.grades import get_course_grade_items
from e3_sdk.domains.mail import list_mail, mail_supported
from e3_sdk.domains.materials import (
    CourseMaterials,
    MaterialItem,
    get_course_materials,
    get_pages_by_courses,
    get_updates_since,
    summarize_updated_cmids,
)
from e3_sdk.domains.quizzes import get_course_quizzes
from e3_sdk.domains.teaching import (
    folder_name,
    get_assignment_teaching_bundle,
    get_enrolled_roster,
    is_teacher_role,
)

STATE_FILENAME = ".e3-archive-state.json"
_TAIPEI_TZ = timezone(timedelta(hours=8))


@dataclass(slots=True)
class ArchiveOptions:
    """Configuration for :class:`CourseArchiver`."""

    output_dir: Path | str
    max_workers: int = 4
    incremental: bool = True
    include_test_zone: bool = False
    include_site_news: bool = True
    include_quizzes: bool = True
    include_grades: bool = True
    include_mail: bool = False
    include_teaching: bool = True
    git_commit: bool = True
    skip_existing_files: bool = True
    course_ids: list[int] | None = None
    commit_locale: Literal["zh", "en"] = "zh"
    progress_callback: Callable[[str], None] | None = None
    event_callback: Callable[[dict[str, Any]], None] | None = None
    exclude_course_ids: list[int] = field(default_factory=list)


@dataclass(slots=True)
class ArchiveReport:
    """Summary returned after an archive run."""

    output_dir: Path
    courses_processed: int = 0
    courses_skipped_unchanged: int = 0
    files_downloaded: int = 0
    files_skipped: int = 0
    files_failed: int = 0
    supervideos_skipped: int = 0
    commits: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _format_ts(ts: int | None) -> str:
    if not ts or ts <= 0:
        return "-"
    dt = datetime.fromtimestamp(ts, tz=_TAIPEI_TZ)
    return dt.strftime("%Y-%m-%d %H:%M UTC+8")


def _safe_segment(text: str, fallback: str = "item") -> str:
    cleaned = sanitize_filename((text or "").strip())
    return cleaned or fallback


def _safe_rel_subpath(filepath: str) -> Path:
    parts = [sanitize_filename(p) for p in filepath.replace("\\", "/").split("/") if p and p != "."]
    parts = [p for p in parts if p != ".."]
    return Path(*parts) if parts else Path()


def _url_basename(url: str, fallback: str = "asset") -> str:
    path = unquote(urlsplit(url).path)
    base = posixpath.basename(path)
    return sanitize_filename(base) if base else fallback


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _write_text_if_changed(path: Path, content: str, *, atomic: bool = False) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            if path.read_text(encoding="utf-8") == content:
                return False
        except OSError:
            pass
    if atomic:
        _atomic_write_text(path, content)
    else:
        path.write_text(content, encoding="utf-8")
    return True


def _write_json_if_changed(path: Path, data: Any, *, atomic: bool = False) -> bool:
    rendered = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    return _write_text_if_changed(path, rendered, atomic=atomic)


class CourseArchiver:
    """Headless, read-only course archiver with incremental sync and Git commits."""

    def __init__(self, client: MoodleClient, options: ArchiveOptions) -> None:
        self.client = client
        self.options = options
        self.output_dir = Path(options.output_dir).resolve()
        self.downloader = ConcurrentDownloader(
            client,
            max_workers=options.max_workers,
            skip_existing=options.skip_existing_files,
            chunk_size=256 * 1024 if options.event_callback else 1024 * 1024,
            progress_callback=self._on_download_event if options.event_callback else None,
        )
        self.git = GitArchive(self.output_dir)

    def _emit(self, message: str) -> None:
        if self.options.progress_callback is not None:
            self.options.progress_callback(message)

    def _emit_event(self, payload: dict[str, Any]) -> None:
        if self.options.event_callback is not None:
            self.options.event_callback(payload)

    def _on_download_event(self, payload: dict[str, Any]) -> None:
        self._emit_event({"type": "download", **payload})

    def _state_path(self) -> Path:
        return self.git.local_path("e3-archive-state.json") or self.output_dir / STATE_FILENAME

    def _load_state(self) -> dict[str, Any]:
        path = self._state_path()
        legacy = self.output_dir / STATE_FILENAME
        if not path.exists() and path != legacy and legacy.exists():
            try:
                data = json.loads(legacy.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("courses"), dict):
                    self._save_state(data)
                    was_tracked = self.options.git_commit and self.git.is_tracked(STATE_FILENAME)
                    legacy.unlink()
                    if was_tracked:
                        self.git.commit_batch(
                            PendingCommit("archive", "sync", "remove legacy sync state", (STATE_FILENAME,))
                        )
                    return data
            except (OSError, json.JSONDecodeError):
                pass
        if not path.exists():
            return {"courses": {}, "last_run": 0}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("courses", {})
                return data
        except (OSError, json.JSONDecodeError):
            pass
        return {"courses": {}, "last_run": 0}

    def _save_state(self, state: dict[str, Any]) -> None:
        _write_json_if_changed(self._state_path(), state, atomic=True)

    def _rel(self, path: Path) -> str:
        return os.path.relpath(path, self.output_dir)

    def _download_embedded_assets(
        self,
        html_text: str,
        assets_dir: Path,
        md_dir: Path,
        pending_tasks: list[DownloadTask],
        used_names: set[str],
    ) -> str:
        """Queue embedded pluginfile assets for download and return Markdown with relative links."""
        url_map: dict[str, str] = {}
        for url in extract_pluginfile_urls(html_text):
            fname = deduplicate_filename(_url_basename(url), used_names)
            dest = assets_dir / fname
            pending_tasks.append(DownloadTask(url=url, dest_path=dest))
            rel_link = os.path.relpath(dest, md_dir).replace(os.sep, "/")
            url_map[url] = rel_link

        def _rewrite(raw_url: str) -> str | None:
            return url_map.get(raw_url)

        return html_to_markdown(html_text, base_url=self.client.base_url, asset_rewriter=_rewrite)

    def _run_downloads(self, tasks: list[DownloadTask], report: ArchiveReport) -> list[Path]:
        if not tasks:
            return []
        results = self.downloader.download_all(tasks, deduplicate=False)
        touched: list[Path] = []
        for res in results:
            if res.status == "downloaded":
                report.files_downloaded += 1
                touched.append(res.task.dest_path)
            elif res.status == "skipped":
                report.files_skipped += 1
            else:
                report.files_failed += 1
                report.warnings.append(f"Download failed ({res.task.dest_path.name}): {res.error}")
        return touched

    def _course_label(self, parsed: ParsedCourse) -> str:
        return parsed.title_zh or parsed.display_title or parsed.shortname

    def _archive_materials(
        self,
        parsed: ParsedCourse,
        course_dir: Path,
        materials: CourseMaterials,
        report: ArchiveReport,
        commits: list[PendingCommit],
    ) -> None:
        mat_dir = course_dir / "materials"
        tasks: list[DownloadTask] = []
        changed_files: list[str] = []
        used_by_dir: dict[Path, set[str]] = {}

        def queue_file(
            target_dir: Path, filename: str, url: str, size: int | None, modified_time: int | None = None
        ) -> Path:
            used = used_by_dir.setdefault(target_dir, set())
            unique_name = deduplicate_filename(sanitize_filename(filename), used)
            dest = target_dir / unique_name
            tasks.append(DownloadTask(
                url=url, dest_path=dest, expected_size=size or None, modified_time=modified_time or None
            ))
            return dest

        items: list[MaterialItem] = [
            *materials.folders,
            *materials.resources,
            *materials.urls,
            *materials.pages,
            *materials.labels,
        ]
        for item in items:
            sec_dir = mat_dir / _safe_segment(item.section_name or f"section_{item.section_id}", "general")
            item_dir = sec_dir / _safe_segment(f"{item.cmid}_{item.title}", f"mod_{item.cmid}")

            if item.kind == "url" and (item.url or item.href):
                target_url = item.url or item.href or ""
                md = f"# {item.title}\n\n- URL: {target_url}\n"
                if item.description:
                    md += "\n" + html_to_markdown(item.description, base_url=self.client.base_url) + "\n"
                out = item_dir / "link.md"
                if _write_text_if_changed(out, md):
                    changed_files.append(self._rel(out))

            if item.kind != "url" and (item.description or item.intro_files):
                assets_dir = item_dir / "intro_assets"
                used_assets = used_by_dir.setdefault(assets_dir, set())
                intro_html = item.description or ""
                intro_md = self._download_embedded_assets(intro_html, assets_dir, item_dir, tasks, used_assets)
                lines = [f"# {item.title}", ""]
                if intro_md:
                    lines.extend([intro_md, ""])
                if item.intro_files:
                    lines.append("## Intro Files")
                    for mf in item.intro_files:
                        dest = queue_file(item_dir / "intro_files", mf.filename, mf.url, mf.size, mf.timemodified)
                        rel = os.path.relpath(dest, item_dir).replace(os.sep, "/")
                        lines.append(f"- [{mf.filename}]({rel}) ({mf.kind}, {mf.size} bytes)")
                    lines.append("")
                out = item_dir / "intro.md"
                if _write_text_if_changed(out, "\n".join(lines).rstrip() + "\n"):
                    changed_files.append(self._rel(out))

            for mf in item.files:
                sub = _safe_rel_subpath(mf.filepath)
                queue_file(item_dir / sub, mf.filename, mf.url, mf.size, mf.timemodified)

        if materials.supervideo_items:
            report.supervideos_skipped += len(materials.supervideo_items)
            sv_lines = [
                "# Skipped Supervideo Activities",
                "",
                "These `mod_supervideo` items were **not** downloaded because E3 exposes no read-only",
                "video source URL and its Web Service functions mutate watch progress.",
                "",
            ]
            for sv in materials.supervideo_items:
                sv_lines.append(
                    f"- `{sv.title}` (cmid `{sv.cmid}`): {sv.skipped_reason}"
                    + (f" — {sv.url}" if getattr(sv, "url", None) else "")
                )
            sv_path = mat_dir / "supervideos_skipped.md"
            if _write_text_if_changed(sv_path, "\n".join(sv_lines) + "\n"):
                changed_files.append(self._rel(sv_path))

        downloaded = self._run_downloads(tasks, report)
        changed_files.extend(self._rel(p) for p in downloaded)
        if changed_files:
            commits.append(
                PendingCommit(
                    course=self._course_label(parsed),
                    change_type=localize_change_type("materials", self.options.commit_locale),
                    message=f"update materials ({len(changed_files)} file(s))",
                    paths=tuple(sorted(set(changed_files))),
                )
            )

    def _archive_pages(
        self,
        parsed: ParsedCourse,
        course_dir: Path,
        materials: CourseMaterials,
        report: ArchiveReport,
        commits: list[PendingCommit],
    ) -> None:
        pages = {item.cmid: item for item in materials.pages if item.modname == "page"}
        if not pages:
            return
        changed: list[str] = []
        for page in get_pages_by_courses(self.client, [parsed.id]):
            item = pages.get(int(page.get("coursemodule") or 0))
            if item is None:
                continue
            section = _safe_segment(item.section_name or f"section_{item.section_id}", "general")
            page_dir = course_dir / "materials" / section / _safe_segment(f"{item.cmid}_{item.title}")
            tasks: list[DownloadTask] = []
            content = self._download_embedded_assets(
                str(page.get("content") or ""), page_dir / "content_assets", page_dir, tasks, set()
            )
            lines = [f"# {item.title}", "", content, ""]
            used: set[str] = set()
            for entry in page.get("contentfiles") or []:
                url = str(entry.get("fileurl") or "")
                if not url:
                    continue
                name = str(entry.get("filename") or _url_basename(url))
                unique = deduplicate_filename(sanitize_filename(name), used)
                dest = page_dir / "content_files" / unique
                tasks.append(DownloadTask(
                    url=url, dest_path=dest, expected_size=entry.get("filesize"),
                    modified_time=entry.get("timemodified"),
                ))
                lines.append(f"- [{name}](content_files/{unique})")
            downloaded = self._run_downloads(tasks, report)
            out = page_dir / "content.md"
            if _write_text_if_changed(out, "\n".join(lines).rstrip() + "\n"):
                changed.append(self._rel(out))
            changed.extend(self._rel(path) for path in downloaded)
        if changed:
            commits.append(PendingCommit(
                course=self._course_label(parsed),
                change_type=localize_change_type("materials", self.options.commit_locale),
                message="update page content",
                paths=tuple(sorted(set(changed))),
            ))

    def _archive_announcements(
        self,
        parsed: ParsedCourse,
        course_dir: Path,
        report: ArchiveReport,
        commits: list[PendingCommit],
    ) -> None:
        data = get_course_announcements(
            self.client, parsed.id, include_posts=True, include_qa=True, all_pages=True, filter_expired=False
        )
        ann_dir = course_dir / "announcements"
        label = self._course_label(parsed)
        ctype = localize_change_type("announcements", self.options.commit_locale)

        for bucket in ("news_discussions", "qa_discussions"):
            for disc in data.get(bucket, []) or []:
                disc_id = disc.get("discussion") or disc.get("id") or 0
                subject = str(disc.get("subject") or disc.get("name") or f"discussion_{disc_id}").strip()
                forum_name = _safe_segment(str(disc.get("forum_name") or bucket), bucket)
                disc_dir = ann_dir / forum_name
                md_path = disc_dir / f"{_safe_segment(f'{disc_id}_{subject}', f'disc_{disc_id}')}.md"
                assets_dir = disc_dir / "assets" / _safe_segment(f"d_{disc_id}", "d_0")
                tasks: list[DownloadTask] = []
                used_assets: set[str] = set()

                lines = [
                    f"# {subject}",
                    "",
                    f"- Discussion ID: `{disc_id}`",
                    f"- Forum: {disc.get('forum_name') or bucket}",
                    f"- Created: {_format_ts(disc.get('created') or disc.get('timestart'))}",
                    "",
                ]

                posts = flatten_thread(disc.get("posts") or []) if disc.get("posts") else []
                if not posts and disc.get("message"):
                    posts = [disc]

                for post in posts:
                    depth = int(post.get("depth", 0) or 0)
                    heading = "#" * min(6, 2 + depth)
                    raw_author = post.get("author")
                    if isinstance(raw_author, dict):
                        raw_author = raw_author.get("fullname")
                    name = post.get("author_clean") or raw_author or post.get("userfullname")
                    author = clean_author(name) if isinstance(name, str) else ""
                    author = author or "Unknown"
                    created = _format_ts(post.get("created") or post.get("timecreated"))
                    lines.extend([f"{heading} {author} ({created})", ""])
                    msg_html = str(post.get("message") or "")
                    if msg_html:
                        msg_md = self._download_embedded_assets(msg_html, assets_dir, disc_dir, tasks, used_assets)
                        lines.extend([msg_md, ""])
                    attachments = post.get("attachments") or []
                    if attachments:
                        lines.append("**Attachments:**")
                        for att in attachments:
                            att_url = str(att.get("fileurl") or att.get("url") or "")
                            att_name = str(att.get("filename") or _url_basename(att_url))
                            if not att_url:
                                continue
                            unique = deduplicate_filename(sanitize_filename(att_name), used_assets)
                            dest = assets_dir / unique
                            tasks.append(DownloadTask(url=att_url, dest_path=dest, expected_size=att.get("filesize")))
                            rel = os.path.relpath(dest, disc_dir).replace(os.sep, "/")
                            lines.append(f"- [{att_name}]({rel})")
                        lines.append("")

                downloaded = self._run_downloads(tasks, report)
                wrote = _write_text_if_changed(md_path, "\n".join(lines).rstrip() + "\n")
                if wrote or downloaded:
                    paths = [self._rel(md_path), *(self._rel(p) for p in downloaded)]
                    commits.append(
                        PendingCommit(
                            course=label,
                            change_type=ctype,
                            message=subject,
                            paths=tuple(sorted(set(paths))),
                        )
                    )

    def _archive_assignments(
        self,
        parsed: ParsedCourse,
        course_dir: Path,
        is_staff: bool,
        report: ArchiveReport,
        commits: list[PendingCommit],
    ) -> None:
        assignments = get_course_assignments(self.client, parsed.id, include_status=True)
        assign_root = course_dir / "assignments"
        label = self._course_label(parsed)
        ctype = localize_change_type("assignments", self.options.commit_locale)

        for assign in assignments:
            aid = assign.get("id") or 0
            name = str(assign.get("name") or f"assignment_{aid}").strip()
            a_dir = assign_root / _safe_segment(f"{aid}_{name}", f"assign_{aid}")
            tasks: list[DownloadTask] = []
            changed_paths: list[str] = []

            lines = [
                f"# {name}",
                "",
                f"- Assignment ID: `{aid}` (cmid `{assign.get('cmid')}`)",
                f"- State: `{assign.get('state', '-')}`",
                f"- Open: {_format_ts(assign.get('allowsubmissionsfromdate'))}",
                f"- Due: {_format_ts(assign.get('duedate'))}"
                + (" *(00:00 midnight convention)*" if assign.get("due_is_midnight") else ""),
                f"- Cutoff: {_format_ts(assign.get('cutoffdate'))}",
                f"- Late: `{assign.get('is_late', False)}`",
                f"- Grade-only: `{assign.get('is_grade_only', False)}`",
                "",
            ]

            intro_html = str(assign.get("intro") or "")
            if intro_html:
                used_assets: set[str] = set()
                intro_md = self._download_embedded_assets(
                    intro_html, a_dir / "intro_assets", a_dir, tasks, used_assets
                )
                lines.extend(["## Description", "", intro_md, ""])

            def add_file_section(heading: str, folder: str, entries: list[dict[str, Any]]) -> None:
                if not entries:
                    return
                used: set[str] = set()
                lines.extend([f"## {heading}", ""])
                for f in entries:
                    fname = str(f.get("filename") or "file")
                    furl = str(f.get("fileurl") or f.get("url") or "")
                    if not furl:
                        continue
                    unique = deduplicate_filename(sanitize_filename(fname), used)
                    dest = a_dir / folder / unique
                    tasks.append(DownloadTask(url=furl, dest_path=dest, expected_size=f.get("filesize")))
                    lines.append(f"- [{fname}]({folder}/{unique})")
                lines.append("")

            fb = assign.get("feedback")
            if "feedback_files" in assign and assign.get("feedback_files") is not None:
                feedback_files = [f for f in (assign.get("feedback_files") or []) if isinstance(f, dict)]
            else:
                sources: list[Any] = []
                if isinstance(fb, dict):
                    sources.extend(fb.get("files") or [])
                sources.extend(assign.get("editpdf_files") or [])
                feedback_files = []
                seen_fb: set[Any] = set()
                for f in sources:
                    if not isinstance(f, dict):
                        continue
                    url = str(f.get("fileurl") or f.get("url") or "").strip()
                    key: Any = url if url else (str(f.get("filename") or ""), f.get("filesize"))
                    if key in seen_fb:
                        continue
                    seen_fb.add(key)
                    feedback_files.append(f)

            add_file_section("Teacher Attachments", "attachments", assign.get("intro_attachments") or [])
            add_file_section("Submitted Files", "submitted", assign.get("submitted_files") or [])
            add_file_section("Feedback Files", "feedback_files", feedback_files)

            if assign.get("online_text"):
                lines.extend(
                    ["## Online Text Submission", "", html_to_markdown(str(assign["online_text"])), ""]
                )
            fb_lines: list[str] = []
            if assign.get("grade_for_display"):
                fb_lines.append(f"- Grade: {assign['grade_for_display']}")
            if isinstance(fb, dict):
                graded_date = fb.get("graded_date")
                if graded_date:
                    fb_lines.append(f"- Graded: {_format_ts(graded_date)}")
                grade_disp = fb.get("grade_for_display")
                if grade_disp and not assign.get("grade_for_display"):
                    fb_lines.append(f"- Grade: {grade_disp}")
                comments = str(fb.get("comments") or "").strip()
                if comments:
                    if fb_lines:
                        fb_lines.append("")
                    fb_lines.append(html_to_markdown(comments, base_url=self.client.base_url))
            elif isinstance(fb, str) and fb.strip():
                if fb_lines:
                    fb_lines.append("")
                fb_lines.append(html_to_markdown(fb, base_url=self.client.base_url))
            if fb_lines:
                lines.append("## Feedback & Grade")
                lines.append("")
                lines.extend(fb_lines)
                lines.append("")

            md_path = a_dir / "assignment.md"
            if _write_text_if_changed(md_path, "\n".join(lines).rstrip() + "\n"):
                changed_paths.append(self._rel(md_path))

            if is_staff and self.options.include_teaching and aid:
                try:
                    bundle = get_assignment_teaching_bundle(self.client, parsed.id, int(aid), fetch_statuses=True)
                    bundle_path = a_dir / "teaching" / "bundle.json"
                    if _write_json_if_changed(bundle_path, bundle):
                        changed_paths.append(self._rel(bundle_path))
                    for participant in bundle.get("participants") or []:
                        if not participant.get("submitted") and not participant.get("submitted_files") and not participant.get("online_text") and not participant.get("feedback_files") and not participant.get("feedback_comment"):
                            continue
                        student_dir = a_dir / "teaching" / "submissions" / _safe_segment(folder_name(participant))
                        student_lines = [f"# {participant.get('fullname') or participant['id']}", ""]
                        student_assets: set[str] = set()
                        for field_name, heading in (("online_text", "Online Text"), ("feedback_comment", "Feedback")):
                            if participant.get(field_name):
                                student_lines.extend([
                                    f"## {heading}", "",
                                    self._download_embedded_assets(
                                        str(participant[field_name]), student_dir / "assets",
                                        student_dir, tasks, student_assets,
                                    ), "",
                                ])
                        for field_name, folder in (("submitted_files", "files"), ("feedback_files", "feedback")):
                            used: set[str] = set()
                            for entry in participant.get(field_name) or []:
                                url = str(entry.get("fileurl") or entry.get("url") or "")
                                if not url:
                                    continue
                                name = str(entry.get("filename") or _url_basename(url))
                                unique = deduplicate_filename(sanitize_filename(name), used)
                                tasks.append(DownloadTask(
                                    url=url, dest_path=student_dir / folder / unique,
                                    expected_size=entry.get("filesize"), modified_time=entry.get("timemodified"),
                                ))
                                student_lines.append(f"- [{name}]({folder}/{unique})")
                        submission_path = student_dir / "submission.md"
                        if _write_text_if_changed(submission_path, "\n".join(student_lines).rstrip() + "\n"):
                            changed_paths.append(self._rel(submission_path))
                except E3Error as exc:
                    report.warnings.append(f"Teaching bundle skipped for assign {aid}: {exc}")

            downloaded = self._run_downloads(tasks, report)
            changed_paths.extend(self._rel(p) for p in downloaded)
            if changed_paths:
                commits.append(
                    PendingCommit(
                        course=label,
                        change_type=ctype,
                        message=name,
                        paths=tuple(sorted(set(changed_paths))),
                    )
                )

    def _archive_quizzes(
        self,
        parsed: ParsedCourse,
        course_dir: Path,
        report: ArchiveReport,
        commits: list[PendingCommit],
    ) -> None:
        quizzes = get_course_quizzes(self.client, parsed.id, include_reviews=True)
        q_root = course_dir / "quizzes"
        changed: list[str] = []
        for q in quizzes:
            qid = q.get("id") or 0
            name = str(q.get("name") or f"quiz_{qid}").strip()
            q_dir = q_root / _safe_segment(f"{qid}_{name}", f"quiz_{qid}")
            lines = [
                f"# {name}",
                "",
                f"- Quiz ID: `{qid}` (cmid `{q.get('cmid')}`)",
                f"- State: `{q.get('state', '-')}`",
                f"- Open: {_format_ts(q.get('timeopen'))}",
                f"- Close: {_format_ts(q.get('timeclose'))}",
                f"- Attempts allowed: `{q.get('attempts')}`",
                f"- Computed grade: `{q.get('computed_grade')}`",
                "",
            ]
            if q.get("intro"):
                lines.extend([html_to_markdown(str(q["intro"]), base_url=self.client.base_url), ""])
            q_md = q_dir / "quiz.md"
            if _write_text_if_changed(q_md, "\n".join(lines).rstrip() + "\n"):
                changed.append(self._rel(q_md))

            reviews = q.get("reviews") or {}
            for attempt in q.get("attempts_list") or []:
                att_id = attempt.get("id")
                att_num = attempt.get("attempt") or att_id
                raw_att = "" if att_num is None else str(att_num).strip()
                safe_att = _safe_segment(raw_att, "unknown") if raw_att else "unknown"
                att_json = q_dir / f"attempt_{safe_att}.json"
                if _write_json_if_changed(att_json, attempt):
                    changed.append(self._rel(att_json))
                review = reviews.get(att_id)
                if review:
                    rev_json = q_dir / f"attempt_{safe_att}_review.json"
                    if _write_json_if_changed(rev_json, review):
                        changed.append(self._rel(rev_json))

        if changed:
            commits.append(
                PendingCommit(
                    course=self._course_label(parsed),
                    change_type=localize_change_type("quizzes", self.options.commit_locale),
                    message=f"update quizzes ({len(changed)} file(s))",
                    paths=tuple(sorted(set(changed))),
                )
            )

    def _archive_grades(
        self,
        parsed: ParsedCourse,
        course_dir: Path,
        commits: list[PendingCommit],
    ) -> None:
        items = get_course_grade_items(self.client, parsed.id)
        g_dir = course_dir / "grades"
        changed: list[str] = []
        json_path = g_dir / "grades.json"
        if _write_json_if_changed(json_path, items):
            changed.append(self._rel(json_path))

        lines = [
            f"# Grades — {parsed.display_title}",
            "",
            "| Item | Grade | Range | Percentage | Weight | Hidden |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for item in items:
            name = str(item.get("itemname") or item.get("itemtype") or "-").replace("|", "\\|")
            grade = str(item.get("gradeformatted") or "-").replace("|", "\\|")
            rng = str(item.get("rangeformatted") or "-").replace("|", "\\|")
            pct = str(item.get("percentageformatted") or "-").replace("|", "\\|")
            wt = str(item.get("weightformatted") or "-").replace("|", "\\|")
            hidden = "yes" if item.get("gradeishidden") else "no"
            lines.append(f"| {name} | {grade} | {rng} | {pct} | {wt} | {hidden} |")
        md_path = g_dir / "grades.md"
        if _write_text_if_changed(md_path, "\n".join(lines) + "\n"):
            changed.append(self._rel(md_path))

        if changed:
            commits.append(
                PendingCommit(
                    course=self._course_label(parsed),
                    change_type=localize_change_type("grades", self.options.commit_locale),
                    message="update gradebook",
                    paths=tuple(sorted(set(changed))),
                )
            )

    def _archive_site_news(self, report: ArchiveReport, commits: list[PendingCommit]) -> None:
        try:
            discussions = get_site_news(
                self.client, forum_id=1, perpage=50, include_posts=True, all_pages=True, filter_expired=False
            )
        except E3Error as exc:
            report.warnings.append(f"Site news skipped: {exc}")
            return
        sn_dir = self.output_dir / "site_news"
        ctype = localize_change_type("site_news", self.options.commit_locale)
        for disc in discussions:
            did = disc.get("discussion") or disc.get("id") or 0
            subject = str(disc.get("subject") or disc.get("name") or f"news_{did}").strip()
            md_path = sn_dir / f"{_safe_segment(f'{did}_{subject}', f'news_{did}')}.md"
            assets_dir = sn_dir / "assets" / _safe_segment(f"d_{did}", "d_0")
            tasks: list[DownloadTask] = []
            used_assets: set[str] = set()
            lines = [f"# {subject}", "", f"- Created: {_format_ts(disc.get('created'))}", ""]
            for post in flatten_thread(disc.get("posts") or []):
                msg_html = str(post.get("message") or "")
                if msg_html:
                    lines.extend([self._download_embedded_assets(
                        msg_html, assets_dir, sn_dir, tasks, used_assets
                    ), ""])
                for attachment in post.get("attachments") or []:
                    url = str(attachment.get("fileurl") or attachment.get("url") or "")
                    if not url:
                        continue
                    name = str(attachment.get("filename") or _url_basename(url))
                    unique = deduplicate_filename(sanitize_filename(name), used_assets)
                    dest = assets_dir / unique
                    tasks.append(DownloadTask(url=url, dest_path=dest, expected_size=attachment.get("filesize")))
                    rel = os.path.relpath(dest, sn_dir).replace(os.sep, "/")
                    lines.extend([f"- [{name}]({rel})", ""])
            downloaded = self._run_downloads(tasks, report)
            wrote = _write_text_if_changed(md_path, "\n".join(lines).rstrip() + "\n")
            if wrote or downloaded:
                commits.append(
                    PendingCommit(
                        course="site",
                        change_type=ctype,
                        message=subject,
                        paths=tuple([self._rel(md_path), *(self._rel(path) for path in downloaded)]),
                    )
                )

    def _archive_mail_index(self, report: ArchiveReport, commits: list[PendingCommit]) -> None:
        if not mail_supported(self.client):
            return
        try:
            inbox = list_mail(self.client, folder="inbox", limit=50)
        except E3Error as exc:
            report.warnings.append(f"Mail index skipped: {exc}")
            return
        mail_path = self.output_dir / "mail" / "inbox.json"
        serializable = {
            **inbox,
            "messages": [m.to_dict() if hasattr(m, "to_dict") else m for m in inbox.get("messages", [])],
        }
        if _write_json_if_changed(mail_path, serializable):
            commits.append(
                PendingCommit(
                    course="mail",
                    change_type=localize_change_type("mail", self.options.commit_locale),
                    message="update inbox index (messages not opened to preserve read state)",
                    paths=(self._rel(mail_path),),
                )
            )

    def run(self) -> ArchiveReport:
        """Execute a full or incremental archive run across enrolled courses."""
        self.output_dir.mkdir(parents=True, exist_ok=True)
        gitignore = self.output_dir / ".gitignore"
        had_gitignore = gitignore.exists()
        if self.options.git_commit:
            self.git.init_if_needed()

        local_exclusions = load_local_exclusions(self.git.local_path("e3-archive-policy.toml"))
        report = ArchiveReport(output_dir=self.output_dir)
        state = self._load_state()
        for course_id in local_exclusions:
            state["courses"].pop(str(course_id), None)
        now_ts = int(time.time())
        initial_commits: list[PendingCommit] = []
        if self.options.git_commit and not had_gitignore and gitignore.exists():
            initial_commits.append(PendingCommit("archive", "sync", "initialize ignore rules", (".gitignore",)))

        self._emit("Fetching enrolled courses...")
        raw_courses = get_enrolled_courses(
            self.client,
            include_test_zone=self.options.include_test_zone,
            strip_images=True,
        )
        raw_courses = select_courses(
            raw_courses, self.options.course_ids, [*self.options.exclude_course_ids, *local_exclusions]
        )

        self._emit_event({"type": "courses_listed", "total": len(raw_courses)})
        if self.options.include_site_news:
            self._archive_site_news(report, initial_commits)
        if self.options.include_mail:
            self._archive_mail_index(report, initial_commits)

        if self.options.git_commit and initial_commits:
            self._emit_event({"type": "git_start", "count": len(initial_commits)})
            report.commits.extend(self.git.commit_all_grouped(initial_commits))

        for index, raw_course in enumerate(raw_courses):
            course_commits: list[PendingCommit] = []
            parsed = parse_course(raw_course)
            archive_path = build_archive_path(parsed)
            cid_key = str(parsed.id)
            course_state = state["courses"].get(cid_key, {})
            last_sync = int(course_state.get("last_sync", 0) or 0)

            if self.options.incremental and last_sync > 0 and not course_state.get("needs_retry"):
                try:
                    updates = get_updates_since(self.client, parsed.id, last_sync)
                    if not summarize_updated_cmids(updates):
                        report.courses_skipped_unchanged += 1
                        self._emit(f"[skip] {parsed.display_title} (no updates since {last_sync})")
                        self._emit_event({"type": "course_skip", "course": parsed.display_title,
                                          "archive_path": archive_path, "index": index,
                                          "total": len(raw_courses)})
                        continue
                except E3Error:
                    # Fall back to full refresh when updates_since is unavailable.
                    pass

            self._emit(f"[sync] {parsed.display_title} ({archive_path})")
            self._emit_event({"type": "course_start", "course": parsed.display_title,
                              "archive_path": archive_path, "index": index,
                              "total": len(raw_courses)})
            warning_count = len(report.warnings)
            failed_count = report.files_failed
            course_dir = self.output_dir / archive_path
            course_dir.mkdir(parents=True, exist_ok=True)

            roles: list[str] = []
            try:
                roles = get_user_course_roles(self.client, parsed.id)
            except E3Error as exc:
                report.warnings.append(f"Role lookup failed for course {parsed.id}: {exc}")
            is_staff = is_teacher_role(roles)

            meta_path = course_dir / "course.json"
            metadata_paths: list[str] = []
            if _write_json_if_changed(
                meta_path,
                {
                    "id": parsed.id,
                    "shortname": parsed.shortname,
                    "fullname": parsed.fullname,
                    "term": parsed.term,
                    "code": parsed.code,
                    "title_zh": parsed.title_zh,
                    "title_en": parsed.title_en,
                    "category": parsed.category,
                    "is_ict": parsed.is_ict,
                    "roles": roles,
                },
            ):
                metadata_paths.append(self._rel(meta_path))

            if is_staff and self.options.include_teaching:
                try:
                    roster = get_enrolled_roster(self.client, parsed.id)
                    roster_path = course_dir / "roster.json"
                    if _write_json_if_changed(roster_path, roster):
                        metadata_paths.append(self._rel(roster_path))
                except E3Error as exc:
                    report.warnings.append(f"Roster skipped for course {parsed.id}: {exc}")

            try:
                self._emit_event({"type": "course_stage", "course": parsed.display_title, "stage": "materials"})
                materials = get_course_materials(self.client, parsed.id)
                self._archive_materials(parsed, course_dir, materials, report, course_commits)
                self._archive_pages(parsed, course_dir, materials, report, course_commits)
            except E3Error as exc:
                report.warnings.append(f"Materials skipped for course {parsed.id}: {exc}")

            try:
                self._emit_event({"type": "course_stage", "course": parsed.display_title, "stage": "announcements"})
                self._archive_announcements(parsed, course_dir, report, course_commits)
            except E3Error as exc:
                report.warnings.append(f"Announcements skipped for course {parsed.id}: {exc}")

            try:
                self._emit_event({"type": "course_stage", "course": parsed.display_title, "stage": "assignments"})
                self._archive_assignments(parsed, course_dir, is_staff, report, course_commits)
            except E3Error as exc:
                report.warnings.append(f"Assignments skipped for course {parsed.id}: {exc}")

            if self.options.include_quizzes:
                try:
                    self._emit_event({"type": "course_stage", "course": parsed.display_title, "stage": "quizzes"})
                    self._archive_quizzes(parsed, course_dir, report, course_commits)
                except E3Error as exc:
                    report.warnings.append(f"Quizzes skipped for course {parsed.id}: {exc}")

            if self.options.include_grades:
                try:
                    self._emit_event({"type": "course_stage", "course": parsed.display_title, "stage": "grades"})
                    self._archive_grades(parsed, course_dir, course_commits)
                except E3Error as exc:
                    report.warnings.append(f"Grades skipped for course {parsed.id}: {exc}")

            incomplete = len(report.warnings) > warning_count or report.files_failed > failed_count
            if metadata_paths:
                course_commits.append(PendingCommit(
                    self._course_label(parsed),
                    localize_change_type("course", self.options.commit_locale),
                    "update course metadata",
                    tuple(metadata_paths),
                ))
            state["courses"][cid_key] = {
                "last_sync": last_sync if incomplete else now_ts,
                "archive_path": archive_path,
                "needs_retry": incomplete,
            }
            if self.options.git_commit and course_commits:
                self._emit_event({"type": "git_start", "count": len(course_commits)})
                report.commits.extend(self.git.commit_all_grouped(course_commits))
            self._save_state(state)
            report.courses_processed += 1
            self._emit_event({"type": "course_done", "course": parsed.display_title})

        state["last_run"] = now_ts
        self._save_state(state)

        return report
