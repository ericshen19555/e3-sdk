# `e3_sdk.domains.materials`

Read-only course contents fetching, material normalization, folder intro backfilling, and incremental updates.

## Upstream EM3 Origin

- **EM3 file**: `src/features/course/materials.ts`
- **Pinned commit**: `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`
- **License**: Apache-2.0 (see repository `LICENSE` and `NOTICE`)

## Read-Only Boundary

`mod_supervideo` exposes no source URL and only write WS functions (`view_supervideo`, `progress_save_mobile`), which this SDK never invokes.

## Design Decisions & Trade-offs

- **Headless & explicit skips**: Drops browser-only `fflate` zip streaming, `showSaveFilePicker`, and React Query hooks. Preserves `label` modules (in `.labels`) and surfaces `mod_supervideo` entries (in `.supervideo_items`) with `skipped_reason` instead of silently hiding them.
- **Lenient file detection**: File entries without a `type` field are accepted when both `filename` and `fileurl` are present.
- **Extension-based typing**: Uses `e3_sdk.core.files.guess_extension` and `is_video_filename` rather than trusting Moodle's `mimetype`.
- **Incremental sync support**: Includes `get_updates_since` and `summarize_updated_cmids`, and batches `core_course_get_contents` together with `mod_folder_get_folders_by_courses` backfill into a single `call_many_safe` round-trip in both `get_course_materials` and `get_courses_materials_batch`.

## Moodle 4.5 / NYCU E3 Quirks

- `core_course_get_contents` omits folder `intro` and `introfiles` whenever `showdescription` is disabled; empty folders storing embedded videos or Google Drive links require `mod_folder_get_folders_by_courses`.
- `folder_info["timemodified"]` from `mod_folder_get_folders_by_courses` is included in `MaterialItem.timemodified` so empty or intro-only folders retain modification timestamps.
- Folder subdirectories are stored in `filepath` (e.g. `/1009講義/`) and are preserved with normalized slashes.
- Server `mimetype` is unreliable (`.f3d` -> `application/zip`, `.dxf` -> `text/plain`, `.py` -> `document/unknown`); always infer type from the filename extension.
- `dates[]` labels are localized; `build_course_materials` keys on `dataid` (`allowsubmissionsfromdate`, `duedate`, `timeclose`).
- Resource `afterlink` holds localized upload-timestamp HTML (e.g. `上傳於 …`).
