# `scripts/sync_upstream.py`

Tracks changes inside the pinned EM3 whitelist (`scripts/upstream_manifest.json`) without doing a full repository fork or merge.

## Usage

```sh
python3 scripts/sync_upstream.py --check          # pre-commit friendly check (exit 0 if repo absent)
python3 scripts/sync_upstream.py --diff           # show diffs for modified whitelist files
python3 scripts/sync_upstream.py --check --strict # exit 1 when whitelist diffs exist
python3 scripts/sync_upstream.py --update-pin     # advance pinned_commit and data SHA-256 hashes
```

Set `EM3_REPO=/path/to/EM3` or pass `--upstream` to override the default clone path.

## Manifest Structure

- `data_files`: zero-dependency EM3 files (`sites.ts`, `params.ts`, `types.ts`) tracked with SHA-256 hashes so updates can be verified and ported faithfully.
- `adapted_files`: decoupled modules rewritten in Python (`core/`, `domains/`), monitored via `git log`/`git diff` so fixes are manually translated and sibling `.md` docs are updated together.

## Pre-Commit Hook

Enable the hook with:

```sh
git config core.hooksPath .githooks
```
