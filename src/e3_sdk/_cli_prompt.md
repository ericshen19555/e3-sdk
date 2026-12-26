# `e3_sdk._cli_prompt`

Generic interactive selection menu, subsequence course matching, and unified non-interactive mode guard for the CLI.

## API

- `is_no_input(args) -> bool`: returns `True` when `--no-input` is passed or `E3_NO_INPUT` is truthy (`1`/`true`/`yes`/`on`).
- `is_interactive(args) -> bool`: returns `False` when `is_no_input(args)` is `True`, `--json` is set, or `stdin` is not a TTY.
- `is_subsequence(query, text) -> bool`: case-insensitive subsequence match.
- `CourseMatcher`: callable signature `(query, ParsedCourse) -> bool` kept pluggable so fuzzy matching can be introduced later without changing CLI handlers.
- `subsequence_course_matcher(query, course) -> bool`: default matcher over course ID, code, shortname, titles, and term.
- `match_courses(courses, query, *, matcher=None) -> list[ParsedCourse]`: prioritizes numeric ID and exact code/shortname matches before delegating to `matcher` (default: subsequence).
- `select_option(items, *, title, label_fn, input_fn=input, output=None)`: stdlib interactive prompt written to `stderr`; supports 1-based index selection, incremental subsequence filtering, and `q` to cancel.
- `resolve_course_id(client, raw_course, *, interactive, include_test_zone=False, matcher=None)`: returns positive numeric IDs immediately without an extra API call; otherwise resolves subsequence queries or launches the interactive selector when allowed.
- `resolve_item(items, query, *, interactive, title, label_fn, id_fn=None, kind="item")`: resolves a single item by exact ID, case-insensitive subsequence query, automatic selection when only one item exists, or interactive selection when allowed.
