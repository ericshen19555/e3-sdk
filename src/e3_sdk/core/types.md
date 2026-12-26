# `e3_sdk.core.types`

`TypedDict` definitions mirroring the Moodle 4.5 web service response shapes used by EM3 and `e3_sdk`.

## Upstream EM3 Origin

Adapted from EM3 commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/lib/moodle/types.ts`

## Design Decisions & Trade-offs

- **`total=False` everywhere**: Every `TypedDict` uses `total=False` so partial or null-prone Moodle responses type-check cleanly without false negatives.
- **Named types**: Flattens inline TypeScript object literals into named `TypedDict` classes for reuse across modules.

## Moodle 4.5 Quirks

- Closed quizzes and restricted modules omit fields or return `null`.
- `CalendarEvent.instance` is the module `cmid`, not the assignment ID.
- `EnrolledCourse.courseimage` in timeline responses is often a large inline base64 SVG.
