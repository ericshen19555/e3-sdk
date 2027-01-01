# `e3_sdk._cli_theme`

Pure-data semantic color token table and `NO_COLOR` helper shared by `_cli_ui`, `_cli_browser`, and `_cli_download`.

## Design Decisions & Trade-offs

- **Zero reverse dependencies**: Imports only Python stdlib (`os`, `dataclasses`, `collections.abc`)—no Rich, VFS, or UI coupling—so any terminal layer can consume tokens without circular imports or extra weight.
- **Mode-color binding**: Cursor and focus indicators track their active window border (`cyan` for normal browse and downloads; `yellow` for Link Mode and path editing) so the user can identify the active interaction mode at a glance.
- **Light-terminal safety**: Strong foreground emphasis uses `"bold"` and normal emphasis uses `""` (default terminal foreground) instead of hardcoded `"bold white"` / `"white"`, keeping text readable on both dark and light backgrounds.
- **Disabled cursor contrast**: Non-downloadable cursor rows use `"dim italic"` instead of `"bold dim"` because SGR 1 (bold) and SGR 2 (dim) conflict in several terminal emulators.
- **`no-color.org` semantics**: `no_color_active()` checks `bool(env.get("NO_COLOR"))` so an empty `NO_COLOR=""` does not suppress ANSI color, while any non-empty value or `TERM=dumb` does.
