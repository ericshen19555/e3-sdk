# `e3_sdk._cli_prompt`

Generic interactive selection menu, course matching, and unified non-interactive mode guard for the CLI.

## Design Decisions & Trade-offs

- **Unified non-interactive guard**: Interactive prompts are disabled whenever `--no-input` is passed, `E3_NO_INPUT` is truthy (`1`/`true`/`yes`/`on`), `--json` is set, or either `stdin` or `stdout` is not a TTY.
- **Clean stdout contract**: Interactive menus and prompts write to `stderr` with `flush=True` and call `input("")` (because Python's `input(prompt)` writes `prompt` to `sys.stdout`), keeping `stdout` safe for pipes and JSON consumers.
- **Fast path for numeric IDs**: Positive numeric course IDs return immediately without an extra API lookup.
- **Match priority & pluggable matcher**: Numeric ID and exact code/shortname matches take precedence before delegating to a pluggable `CourseMatcher` (default: case-insensitive subsequence), so fuzzy matching can be swapped in later without changing CLI handlers.
- **Unambiguous auto-select**: Single-item resolution selects automatically when only one candidate exists.
