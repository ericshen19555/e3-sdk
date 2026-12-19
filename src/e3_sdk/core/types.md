# `types.py`

## Purpose
`TypedDict` definitions mirroring the Moodle 4.5 web service response shapes used by EM3 and `e3_sdk`.

## Public API
- `SiteInfo`, `EnrolledCourse`
- `ContentFile`, `ModuleDate`, `ContentsInfo`, `CourseModule`, `CourseSection`
- `ForumInfo`, `InlineFile`, `ForumDiscussion`
- `AssignConfig`, `Assignment`, `AssignmentsCourse`, `AssignmentsResponse`
- `SubmissionFileArea`, `SubmissionEditorField`, `SubmissionPlugin`, `Submission`, `LastAttempt`, `FeedbackGrade`, `SubmissionFeedback`, `AssignmentData`, `SubmissionStatus`
- `CalendarEventIcon`, `CalendarEventCourse`, `CalendarEventAction`, `CalendarEvent`
- `Notification`

## Upstream EM3 Origin
Adapted from EM3 commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/lib/moodle/types.ts`

## Key Differences
- Uses `total=False` on all `TypedDict` classes so partial or null-prone Moodle responses type-check cleanly without false negatives.
- Flattens inline TypeScript object literals into named `TypedDict` types for reuse.

## Moodle 4.5 Edge Cases
- Closed quizzes and restricted modules omit fields or return `null`.
- `CalendarEvent.instance` is the module `cmid`, not the assignment ID.
- `EnrolledCourse.courseimage` in timeline responses is often a large inline base64 SVG.
