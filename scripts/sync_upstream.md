# `scripts/sync_upstream.py`

Tracks diffs inside a pinned EM3 whitelist (`scripts/upstream_manifest.json`) instead of maintaining a full fork or merge history.

## Design Decisions & Trade-offs

- **Two tracking tiers in `upstream_manifest.json`**:
  - `data_files` (`sites.ts`, `params.ts`, `types.ts`): zero-dependency files tracked with SHA-256 hashes so upstream updates can be verified and ported faithfully.
  - `adapted_files`: decoupled modules rewritten in Python (`core/`, `domains/`), monitored via `git log`/`git diff` so fixes are manually translated alongside their sibling `.md` docs.
- **Pre-commit friendly defaults**: `--check` exits `0` when no local EM3 clone is present (so contributors without the upstream checkout aren't blocked), while `--strict` fails when whitelist diffs exist.
- **Override paths**: respects `EM3_REPO` and `--upstream` so checks aren't tied to a single clone location.
