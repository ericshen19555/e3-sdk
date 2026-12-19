# `params.py`

## Purpose
Zero-dependency encoder that flattens nested Python dicts, lists, and tuples into Moodle's PHP-style form parameter format (`a[0][b]=c`).

## Public API
- `encode_moodle_params(params) -> dict[str, str]`: Recursively flattens nested mappings and sequences (`list`/`tuple`), encodes booleans as `"1"`/`"0"`, and omits `None` entries.
- `urlencode_moodle_params(params) -> str`: Encodes the flattened dict with `urllib.parse.urlencode`.

## Upstream EM3 Origin
Adapted from EM3 commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/lib/moodle/params.ts`

## Key Differences
- Returns a flat `dict[str, str]` (matching Python idioms) rather than mutating a `URLSearchParams` object.
- Skips `None` instead of JS `undefined`.
- Explicitly excludes strings/bytes from sequence indexing (only `list` and `tuple` are expanded).

## Moodle 4.5 Edge Cases
- Moodle's REST endpoint expects PHP array syntax (`courseids[0]=123`, `requests[0][function]=...`).
- Moodle treats `"1"`/`"0"` as canonical booleans; Python's `str(True)` (`"True"`) fails validation on strict parameters.
