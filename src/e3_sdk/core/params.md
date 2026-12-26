# `e3_sdk.core.params`

Zero-dependency encoder flattening nested Python mappings and sequences into Moodle's PHP-style form parameters.

## Upstream EM3 Origin

Adapted from EM3 commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/lib/moodle/params.ts`

## Design Decisions & Trade-offs

- **Idiomatic return value**: Returns a flat `dict[str, str]` instead of mutating a `URLSearchParams` object.
- **Explicit type handling**: Skips `None` (equivalent to JS `undefined`) and expands only `list`/`tuple` sequences so strings and bytes are never indexed character-by-character.

## Moodle 4.5 Quirks

- Moodle's REST endpoint expects PHP array syntax (`courseids[0]=123`, `requests[0][function]=...`).
- Moodle treats `"1"`/`"0"` as canonical booleans; Python's `str(True)` (`"True"`) fails validation on strict parameters.
