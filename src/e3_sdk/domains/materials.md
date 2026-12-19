# `materials.py`

Read-only course contents fetching, material normalization, folder intro backfilling, and incremental updates.

## Upstream Origin

- **EM3 file**: `src/features/course/materials.ts`
- **Pinned commit**: `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`
- **License**: Apache-2.0 (see repository `LICENSE` and `NOTICE`)

## Public API

- `get_pages_by_courses(client, course_ids)` — fetches Moodle page bodies and content files.

- `MATERIAL_MODS` — mapping from Moodle `modname` (`folder`, `resource`, `url`, `supervideo`, `page`, `book`, `label`) to normalized kind.
- `SUPERVIDEO_SKIPPED_REASON` — `"mod_supervideo exposes no read-only source URL"`.
- `MaterialFile`, `MaterialDate`, `MaterialItem`, `CourseMaterials` — normalized dataclasses.
- `infer_file_kind(filename) -> str` — classifies files (`pdf`, `slides`, `doc`, `sheet`, `video`, `image`, `archive`, `audio`, `code`, `file`) strictly from filename extension via `guess_extension` and `is_video_filename`.
- `build_course_materials(course_id, sections, *, folder_map=None, base_url=None) -> CourseMaterials` — pure normalizer preserving `filepath` subdirectories, folder intros/`introfiles`, URL targets, pages, labels, `dates[]` keyed by `dataid`, resource `afterlink`, and `supervideo_items`.
- `get_course_contents(client, course_id) -> list[dict]` — calls `core_course_get_contents`.
- `get_folders_by_courses(client, course_ids) -> list[dict]` — calls `mod_folder_get_folders_by_courses`.
- `get_course_materials(client, course_id, *, folder_map=None) -> CourseMaterials` — fetches contents and backfills folder intros unless `folder_map` is supplied.
- `get_courses_materials_batch(client, course_ids) -> dict[int, CourseMaterials]` — uses one `call_many_safe` batch for `core_course_get_contents` plus one `mod_folder_get_folders_by_courses` call.
- `get_updates_since(client, course_id, since_timestamp) -> list[dict]` — calls `core_course_get_updates_since`.
- `summarize_updated_cmids(updates) -> dict[int, list[str]]` — maps updated module `cmid` to deduplicated update area names.

## Key Differences from EM3

- File entries without a `type` are accepted when both `filename` and `fileurl` are present.

- Removes browser-only `fflate` zip streaming, `showSaveFilePicker`, and React Query cache hooks.
- Preserves `label` modules (in `.labels`) and explicitly surfaces `mod_supervideo` entries (in `.supervideo_items`) with `skipped_reason` instead of silently hiding them.
- Uses `e3_sdk.core.files.guess_extension` and `is_video_filename` rather than trusting Moodle's `mimetype`.
- Adds `get_updates_since` and `summarize_updated_cmids` for incremental archive sync.

## Moodle 4.5 / NYCU E3 Edge Cases

- `core_course_get_contents` omits folder `intro` and `introfiles` whenever `showdescription` is disabled; empty folders storing embedded videos or Google Drive links require `mod_folder_get_folders_by_courses`.
- Folder subdirectories are stored in `filepath` (e.g. `/1009講義/`) and are preserved with normalized slashes.
- Server `mimetype` is unreliable (`.f3d` -> `application/zip`, `.dxf` -> `text/plain`, `.py` -> `document/unknown`); always infer type from the filename extension.
- `dates[]` labels are localized; `build_course_materials` keys on `dataid` (`allowsubmissionsfromdate`, `duedate`, `timeclose`).
- Resource `afterlink` holds localized upload-timestamp HTML (e.g. `上傳於 …`).
- `mod_supervideo` exposes no source URL and only write WS functions (`view_supervideo`, `progress_save_mobile`), which this SDK never invokes.
