# `e3_sdk.domains.quizzes`

## Purpose

Strictly read-only Moodle quiz APIs, BeautifulSoup4 review/question HTML parsers, and pure attempt validation/grading helpers.

## Upstream Origin

Adapted from EM3 (`https://github.com/elvisdragonmao/EM3`) at commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:

- `src/features/quizzes/api.ts`
- `src/features/quizzes/review.ts`
- `src/features/quizzes/attempt.ts`
- `src/features/quizzes/questionHtml.ts`

## Read-Only Boundary

This module **only** calls read-only Moodle quiz web services:

- `mod_quiz_get_quizzes_by_courses`
- `mod_quiz_get_user_attempts`
- `mod_quiz_get_attempt_review`
- `mod_quiz_get_user_best_grade`

It **never** calls:

- `mod_quiz_get_attempt_data` (side effect: moves the attempt's current page pointer)
- `mod_quiz_view_attempt_review` (logs a review view)
- `mod_quiz_start_attempt`, `mod_quiz_save_attempt`, or `mod_quiz_process_attempt`

## Public API

### Moodle WS Functions

- `get_quizzes_by_courses(client, course_ids) -> dict[int, list[dict]]`
- `get_user_attempts(client, quiz_id, *, userid=None, status="all") -> list[dict]`
- `get_attempt_review(client, attempt_id, *, page=-1) -> dict`
- `get_user_best_grade(client, quiz_id, *, userid=None) -> dict`
- `get_course_quizzes(client, course_id, *, include_reviews=True) -> list[dict]`

### HTML Parsers & Cleanup (BeautifulSoup4)

- `parse_review_html(html_text) -> dict`: Parses either a single `.que` question fragment or a full multi-question review page into `{"questions": [...], "question_count": int}`. Each question includes `slot`, `number`, `type`, `status`, `state`, `verdict`, `mark`, `maxmark`, `text_html`, `text`, `options`, `selected_answers`, `formulation_html`, `formulation_text`, `right_answer`, `specific_feedback`, `specific_feedback_text`, `general_feedback`, `general_feedback_text`.
- `parse_review_question(question_raw) -> dict`: Parses a raw question dict from `mod_quiz_get_attempt_review`.
- `clean_question_html(html_text, ...) -> dict`: Removes scripts, styles, Moodle flag widgets, and `.info` headers; converts `ddwtos` drag-words hidden inputs into `<select>` elements; detects unsupported inputs (files, canvas, objects, drop areas); and extracts HTML-formatted essay textareas.
- `html_to_plain(html_text) -> str`: Converts essay HTML into plain text with blank-line paragraphs.

### Pure Constants & Helpers

- `SUPPORTED_QTYPES`, `HANDLED_ACCESS_RULES`, `SEB_RULES`, `SKIPPED_FIELD_TYPES`
- `attempt_blockers(access, qtypes, attempt_access=None, has_unfinished=False)`
- `needs_password(access)`
- `page_count(layout, questions=())`
- `unanswered_questions(questions)` / `is_answered(question)`
- `warning_level(seconds_left)` / `format_clock(seconds)`
- `quiz_state(quiz, attempts, *, now=None)`
- `scaled_grade(quiz, sumgrades)` / `grade_from_attempts(quiz, attempts)` / `format_grade(value, quiz=None)`

## Key Differences from EM3

- Browser `DOMParser` is replaced with BeautifulSoup4 (`html.parser`), so the module works headlessly in Python without a DOM.
- Form-submission helpers (`collectFields`, `wsData`, `withFlags`) and write calls (`startAttempt`) are omitted to preserve the read-only SDK boundary.
- Study-prompt localization strings (`PROMPT_LANG_LABEL`, `buildStudyPrompt`) are omitted from the domain module.

## Moodle 4.5 & E3 Edge Cases

- **Nullable fields on closed quizzes**: When a quiz is closed or restricted, Moodle may omit or return `null` for `navmethod`, `hasquestions`, `timeopen`, `timeclose`, or `visible`. `_normalize_quiz` safely normalizes these fields.
- **Hidden best grade during open attempts**: `mod_quiz_get_user_best_grade` hides the grade while an attempt is in progress, even though earlier finished attempts still expose `sumgrades`. `get_course_quizzes` computes `computed_grade` via `grade_from_attempts` alongside `best_grade`.
- **Review permission errors**: Teachers can disable attempt reviews; `get_course_quizzes` fetches reviews via `call_many_safe` so inaccessible reviews are skipped instead of failing the whole course query.
- **Image/input text extraction**: `_readable_text` spells out `<img>` tags as `[Image: alt]`, typed inputs as quoted strings or `(no answer)`, and `<select>` values while ignoring empty/`"0"` placeholders.
