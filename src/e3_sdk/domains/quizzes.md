# `e3_sdk.domains.quizzes`

Strictly read-only Moodle quiz APIs, BeautifulSoup4 review/question HTML parsers, and pure attempt/grading helpers.

## Upstream EM3 Origin

Adapted from EM3 (`https://github.com/elvisdragonmao/EM3`) at commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/features/quizzes/api.ts`
- `src/features/quizzes/review.ts`
- `src/features/quizzes/attempt.ts`
- `src/features/quizzes/questionHtml.ts`

## Read-Only Boundary

- Only calls `mod_quiz_get_quizzes_by_courses`, `mod_quiz_get_user_attempts`, `mod_quiz_get_attempt_review`, and `mod_quiz_get_user_best_grade`.
- Never calls `mod_quiz_get_attempt_data` (moves the attempt's current page pointer), `mod_quiz_view_attempt_review` (logs a review view), `mod_quiz_start_attempt`, `mod_quiz_save_attempt`, or `mod_quiz_process_attempt`.

## Design Decisions & Trade-offs

- **Headless HTML parsing**: Replaces browser `DOMParser` with BeautifulSoup4 (`html.parser`) and drops form-submission helpers (`collectFields`, `wsData`, `withFlags`), write calls (`startAttempt`), and study-prompt localization strings.
- **Resilient review fetching**: `get_course_quizzes` fetches reviews via `call_many_safe` so inaccessible attempts (when teachers disable review) are skipped rather than failing the whole course query.
- **Normalized readable text**: `_readable_text` spells out `<img>` tags as `[Image: alt]`, typed inputs as quoted strings or `(no answer)`, and `<select>` values while ignoring empty/`"0"` placeholders. `clean_question_html` converts `ddwtos` drag-words hidden inputs into `<select>` elements and detects unsupported inputs.

## Moodle 4.5 / E3 Quirks

- **Nullable fields on closed quizzes**: Closed or restricted quizzes may omit or return `null` for `navmethod`, `hasquestions`, `timeopen`, `timeclose`, or `visible`; `_normalize_quiz` normalizes these safely.
- **Hidden best grade during open attempts**: `mod_quiz_get_user_best_grade` hides the grade while an attempt is in progress even though earlier finished attempts expose `sumgrades`; `get_course_quizzes` computes `computed_grade` via `grade_from_attempts` alongside `best_grade`.
