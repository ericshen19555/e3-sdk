# `e3_sdk._cli_overview`

Chronological per-course `overview/` timeline builder and two-stage folder compaction for the interactive CLI browser.

## Read-Only Boundary

- Never invokes write WS functions or per-assignment `mod_assign_get_submission_status` (passes `include_status=False` to avoid O(N) network calls when hovering over courses).
- Never calls `get_user_course_roles` so course previews preserve deferred role loading.
- Mail entries reuse header-only index records without opening message bodies.

## Design Decisions & Trade-offs

- **Two-stage folder compaction**:
  - **Stage 1 (`cluster_folder_item_events`)**: Groups file `timemodified` timestamps by `(cmid, subdir_parts)` and greedily clusters descending timestamps within a 24-hour window (`anchor - ts <= 86400`). Modifications more than 24 hours apart remain distinct events so multi-day upload history is preserved.
  - **Stage 2 (`compact_timeline_folder_events`)**: Runs an O(N^2) order-preserving interval partition DP over maximal contiguous runs of `folder_event` entries (non-folder events such as announcements/grades act as hard boundaries). Only contiguous slices sharing the same `mod_folder` (`cmid`, depth 1 — never merging across course sections), spanning `<= 24h`, and having `max_depth - lca.depth <= 2` may merge, with cost `1.0 + 0.2 * depth_diff`.
- **Quiz & grade filtering**: Only real E3 quizzes (`sumgrades > 0` or `hasquestions is True`) with `timeclose > 0` appear as `[QUIZ]` using `timeclose`. Grade-only paper-exam shells are omitted from `[QUIZ]` and still appear under `[GRADE]` once released with `gradedategraded > 0`. Graded real E3 quizzes keep both entries because their close date and grade release date carry distinct information.
- **Upcoming / Recent partition**: Entries with `timestamp > now` are sorted ascending (soonest deadline first) with `meta["overview_bucket"] = "upcoming"`; entries with `timestamp <= now` are sorted descending (newest first) with `meta["overview_bucket"] = "recent"`. Pinned announcements do not override chronological order (retaining `PIN` in their badge).
- **Non-downloadable overview container**: `overview/` itself sets `downloadable=False` to prevent duplicate full-course exports, while each child node preserves its normal `downloadable` flag and export collector.
- **Unique IDs & canonical jump metadata**: Multi-batch folder events embed the cluster timestamp in `VfsNode.id` (`ov:{cid}:mat:{cmid}:{subdir}:{ts}`) to avoid cursor/selection collisions. Nodes belonging to in-course domains attach `meta["overview_jump"]` (`domain`, `target_id`, `path_ids`) for `tui.overview_open_mode = "jump"`.
- **HTML stripping in grade badges**: Strips inline HTML icons (`<i class="icon ...">`) from Moodle's `gradeformatted` so overview rows display clean scores.
