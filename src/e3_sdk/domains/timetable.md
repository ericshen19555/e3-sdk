# `e3_sdk.domains.timetable`

Period tables, schedule code parsers/formatters for NYCU and CCU, and a read-only client for NYCU's public syllabus API.

## Upstream EM3 Origin

Adapted from EM3 (`https://github.com/elvisdragonmao/EM3`) at commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/features/timetable/periods.ts`
- `src/features/timetable/syllabus.ts`
- `worker/nycu.ts`

## Design Decisions & Trade-offs

- **Stateless direct HTTP client**: Replaces Cloudflare Worker D1 cache and batch HTTP route with a direct, stateless `requests` call (no server cache, no secrets) and an injectable `requests.Session` for stubbed unit tests.
- **Explicit school context**: Requires explicit `school_or_url` rather than reading global browser session state.
- **Block merging threshold**: `slot_blocks` merges consecutive periods when the break is ≤ 20 minutes.

## Quirks & Edge Cases

- **Duplicate CORS headers**: NYCU's syllabus API sends `Access-Control-Allow-Origin` twice, which blocks browser `fetch()` calls but does not affect Python `requests`.
- **Read-only POST**: `timetable.nycu.edu.tw/?r=main/getCrsOutlineBase` is a public read-only endpoint that requires form-encoded `POST` parameters (`acy`, `sem`, `cos_id`).
- **Unknown course payload**: When a course key is unknown, NYCU returns JSON `false` instead of an object; `read_cos_time` returns `""` in that case.
- **Campus suffixes**: NYCU syllabus strings often append campus tags such as `R34-EC114[GF]`; `parse_nycu_schedule` strips bracketed suffixes from `room`.
- **CCU overlapping axes**: CCU mixes hourly periods (`1`–`15`) and 75-minute lettered periods (`A`–`J`). Compact letters like `EF` split into `E` and `F`, while multi-digit tokens like `12` stay intact.
