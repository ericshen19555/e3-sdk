# `scripts/sync_upstream.py`

Tracks diffs inside a pinned EM3 whitelist (`scripts/upstream_manifest.json`) instead of maintaining a full fork or merge history.

## Design Decisions & Trade-offs

- **Two tracking tiers in `upstream_manifest.json`**:
  - `data_files` (`sites.ts`, `params.ts`, `types.ts`): zero-dependency files tracked with SHA-256 hashes so upstream updates can be verified and ported faithfully.
  - `adapted_files`: decoupled modules rewritten in Python (`core/`, `domains/`), monitored via `git log`/`git diff` so fixes are manually translated alongside their sibling `.md` docs.
- **Source resolution order**:
  1. `--remote`: force GitHub Compare API (`GET /repos/{owner}/{repo}/compare/{pinned}...HEAD`), bypassing any local clone.
  2. `--upstream <path>`: use the explicit local EM3 clone (never silently falls back to the network if missing).
  3. `EM3_REPO` (from shell env or gitignored `.env.local`): use the local clone when `<path>/.git` exists; otherwise warn and fall back to the GitHub Compare API.
  4. Default (no local path configured): fall back to the GitHub Compare API.
- **No hardcoded local paths**: `upstream_manifest.json` stores only `upstream_url`, `pinned_commit`, and file mappings. Personal settings live in environment variables or a gitignored `.env.local` (template: `.env.example`), with shell env vars taking precedence over `.env.local`.
- **Rate-limit & auth support**: respects `GITHUB_TOKEN` or `GH_TOKEN` (env or `.env.local`) to send `Authorization: Bearer <token>` and raise the GitHub API limit from 60 to 5,000 req/hr.
- **Stdlib-only**: uses `urllib.request` instead of `requests` because `.githooks/pre-commit` invokes system `python3` outside the project virtualenv.
- **Pre-commit friendly defaults & error handling**:
  - Network failures, rate limits (`403`/`429` with `X-RateLimit-Remaining: 0` or `"rate limit"` body), and `5xx` HTTP errors print a warning to stderr (including `GITHUB_TOKEN`/`EM3_REPO` hints on rate limits) and return `0` without `--strict` or `1` with `--strict`.
  - Auth/configuration errors (`401`, `404`, `422`) always return `1`.
  - Fatal local git errors (`git diff --quiet` exit codes outside `{0, 1}` such as `128`, and non-zero `git log` exits) print stderr and return `1` even without `--strict`, preventing broken checks from reporting "no changes".
