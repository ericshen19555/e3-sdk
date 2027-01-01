# e3-sdk

English | [繁體中文](README.zh-TW.md)

Headless, strictly read-only Python SDK and CLI for **NYCU E3** and compatible **Moodle** systems across Taiwan universities.

Built on protocol knowledge and pure logic adapted from [EM3](https://github.com/elvisdragonmao/EM3) (Apache License 2.0), decoupled from React/DOM/browser state so it can power one-click Git-versioned course archives, scheduled sync scripts, automation pipelines, and AI / MCP tool backends.

## Features

- **Stateless Core SDK (`e3_sdk.core`)**: `MoodleClient(base_url, token)` with zero global account state, PHP-style nested form encoding (`a[0][b]=c`, booleans as `1`/`0`), batched `tool_mobile_call_external_functions` calls, HTTP 200 JSON error detection, `/pluginfile.php` -> `/webservice/pluginfile.php` rewriting with token handling, and a strict read-only guard.
- **Multi-School & Auth**: Built-in presets for Taiwan university Moodle instances (from EM3), custom HTTPS base URLs (including subdirectory installs like `/moodle`), username/password login (`/login/token.php`), SSO launch (`admin/tool/mobile/launch.php` with MD5 passport check), and optional local cookie loading via `browser-cookie3`.
- **Rich Domain Layer (`e3_sdk.domains`)**:
  - `courses`: NYCU/CCU shortname & term parsing, test-zone filtering (`ICT.0112-NN`), base64 SVG stripping, reliable role shortnames.
  - `materials`: course contents, `mod_folder_get_folders_by_courses` intro/introfile backfill, subdirectory `filepath` preservation, extension-based file typing, incremental `core_course_get_updates_since`, and explicit `mod_supervideo` skip markers.
  - `assignments`: specs, attachments, open/due timestamps (with `00:00` midnight flagging), local late detection, submissions, feedback, and filetype group expansion.
  - `announcements`: news/Q&A/site news forums, `parentid` thread reconstruction, NYCU author cleanup, internal E3 link detection.
  - `grades`: overview grades & per-course grade items (auto-passing `userid` for student accounts).
  - `quizzes`: quiz metadata, attempts, structured HTML review parsing, question HTML cleanup, and attempt rules (never calls `mod_quiz_get_attempt_data`).
  - `mail`: read-only adapters for `local_dcpcmail` (NYCU) and `local_mail` (CCU).
  - `teaching`: teacher/TA detection, roster merge with real student IDs via `core_grades_get_gradable_users`, assignment bundles, and UTF-8 BOM/Big5 CSV & ZIP helpers.
  - `timetable` & `notifications`: NYCU/CCU period tables, public NYCU syllabus API, calendar action/upcoming events, and read-only popup notifications.
- **Archiver & Git Sync (`e3_sdk.archive`)**: HTML-to-Markdown conversion with local asset path rewriting, bounded concurrent streaming downloads (default 4 workers), incremental state tracking, and batched Git commits formatted `[course](type): msg`.
- **Interactive CLI Browser & Local Cache (`e3`, `e3 open`, `e3 cache`)**: Bare `e3` opens the non-blocking dual-pane TUI on a TTY (or prints help on non-TTY); headless domain queries live under `e3 get ...` (static output or `--json`). Includes loading indicators, Moodle `call_many_safe` batching, pause-debounced (`250ms`) windowed batch preload, and a CLI-only two-tier read-only cache (L1 session memory + L2 SQLite `0600` with zlib compression, tiered TTL, and TUI stale-while-revalidate; pass `--no-cache` to bypass). Real read-only NYCU E3 timings (20 courses, 21 forums, 59 discussions):

  | Operation | Before | After Batching / Inline | Cached (L2 SQLite / L1) |
  | :--- | ---: | ---: | ---: |
  | `get_all_announcements` (`all_pages=True`, `qa=True`) | `4.634s` (24 req) | `3.254s` (4 req) / `0.637s` (2 req)\* | `3.4ms` / `1.5ms` (0 req) |
  | Announcements preview switch (10 items) | `1.755s` (10 req) | `0.145s` (1 req) | — |
  | Courses preview switch (5 courses) | `0.463s` (10 req) | `0.000s` (0 req) | `0.000s` (0 req) |
  | `get_course_materials` (1 course) | `0.311s` (2 req) | `0.180s` (1 req) | — |
  | `get_enrolled_courses` | `2.885s` (2 req) | `0.302s` (2 req) | `1.4ms` / `0.6ms` (0 req) |
  | Grades overview | `0.523s` (3 req) | `0.412s` (3 req) | `0.8ms` / `0.7ms` (0 req) |

  \* `0.637s` (2 req) was measured with `site_info` and `get_enrolled_courses` already warm in the same benchmark run.

## Installation

One-line installer (macOS / Linux; installs `uv` automatically if needed):

```sh
curl -LsSf https://raw.githubusercontent.com/ericshen19555/e3-sdk/main/install.sh | sh
```

Or install globally directly with `uv`:

```sh
uv tool install --upgrade "e3-sdk[cli] @ git+https://github.com/ericshen19555/e3-sdk.git"
```

For development / contributors:

```sh
uv sync --extra dev          # core SDK + CLI + pytest + mypy
uv sync --extra cookies      # optional browser-cookie3 support
```

Runtime dependencies are intentionally minimal: `requests` and `beautifulsoup4`.

> **Windows / WSL2**: Running `e3` inside WSL2 with Windows Terminal is recommended for the full interactive TUI. When WSL interop is enabled, clipboard copy (text and files) and opening URLs/files integrate with the Windows host automatically. Keep `e3 archive` repositories on the native Linux filesystem (e.g., `~/...`) rather than `/mnt/c/...` for fast Git I/O.

## Quick Start

```sh
# List built-in university sites
uv run e3 sites

# Interactive login (saves token for later commands)
uv run e3 login --site nycu --username YOUR_ID

# Print a token for a shell pipeline without saving local credentials
uv run e3 login --site nycu --username YOUR_ID --print-token

# SSO login flow (e.g., CCU eCourse2)
uv run e3 sso --site ccu

# Open interactive TUI browser (or `uv run e3 open [COURSE]`)
uv run e3

# Headless domain queries (static output or --json)
uv run e3 get grades --json
uv run e3 get announcements --short

# Guided archive setup (saves ~/.config/e3-sdk/config.toml and credentials)
e3 archive init

# Inspect active settings, print the commented default template, or edit config.toml
e3 config show
e3 config show --default
e3 config edit

# Run archive (reads ~/.config/e3-sdk/config.toml by default, asks [y/N] on TTY,
# guards output_dir with .e3-archive.lock; pass -y/--yes to skip confirmation)
e3 archive

# Set up automatic periodic background sync (systemd / launchd / Task Scheduler)
e3 schedule install --every 30m
e3 schedule status
e3 schedule uninstall

# Inspect a read-only Moodle Web Service function directly
uv run e3 ws core_course_get_contents courseid=25283

# Check for or install CLI updates (uv tool Git installs)
e3 update --check
e3 update
```

### Configuration & archive selection

Non-secret preferences live in `~/.config/e3-sdk/config.toml` under `[archive]`, `[tui]`, and `[update]` (credentials remain in `~/.config/e3-sdk/env`). Run `e3 config show` to inspect active values and sources, `e3 config show --default` to view the full commented template for this version, or `e3 config edit` to open it in `$EDITOR`. Process environment variables (`E3_COPY_*`, `E3_OPEN_ON_DOWNLOAD`, `E3_NO_UPDATE_CHECK`) override `config.toml`.

```toml
[archive]
output_dir = "./my-e3-archive"
max_workers = 4
exclude_course_ids = [27532, 7528]
# include_course_ids = [25280, 25287]
include_grades = false
```

```sh
e3 archive --site nycu --config config.toml
e3 archive --site nycu --exclude-course-id 27532 --exclude-course-id 7528
```

When `--config`, `--output`, and `--no-env-file` are omitted, `e3 archive` loads `~/.config/e3-sdk/config.toml` automatically if it exists, and locks `<output_dir>/.e3-archive.lock` so overlapping runs skip cleanly. In interactive terminals it shows a summary and asks `Proceed with archive? [y/N]` unless `-y` / `--yes` is passed.

### Roadmap / TODO

- GitHub Actions workflow template for serverless scheduled syncing to a private repository.

Without an allowlist, all enrolled courses are eligible. Exclusions take precedence. CLI `--course-id` values replace the configured allowlist, and `--exclude-course-id` values extend the configured exclusions. Excluded courses and their existing files are left untouched. Site news and mail have separate options.

The archive package depends on Core and Domains. Its configuration, selection rules, directory layout, downloads and Git workflow live under `e3_sdk.archive`. Legacy top-level archive exports remain available on demand.

### Shell completion

With `e3` on your PATH, enable completion in your current shell using the matching command.

```sh
# Bash
eval "$(e3 completion bash)"
# Zsh, after compinit
eval "$(e3 completion zsh)"
# Fish
e3 completion fish | source
```

Add the command to your shell startup file for persistent completion.

### Python SDK

```python
from e3_sdk.core import MoodleClient
from e3_sdk.domains import get_enrolled_courses, get_course_materials
from e3_sdk.archive import ArchiveOptions, CourseArchiver

client = MoodleClient.login("https://e3p.nycu.edu.tw", "USER", "PASS")
courses = get_enrolled_courses(client)
for c in courses:
    print(c["archive_path"], c["display_title"])

report = CourseArchiver(client, ArchiveOptions(output_dir="./my-e3-archive")).run()
print(f"Downloaded {report.files_downloaded} files, {len(report.commits)} commits")
```

## Read-Only Safety Boundary

All SDK and CLI calls default to `read_only=True`:
- Never saves Moodle preferences, stars/hides courses, marks notifications or announcements read, submits assignments, or starts quiz attempts.
- Blocks `mod_quiz_get_attempt_data` (a read-named endpoint that mutates attempt pages).
- Explicitly skips `mod_supervideo` because its WS APIs expose no video URL and only mutate watch progress.

## Upstream Tracking & License

This repository is licensed under the **Apache License 2.0**. See [`LICENSE`](LICENSE), [`NOTICE`](NOTICE), and [`scripts/upstream_manifest.json`](scripts/upstream_manifest.json).

Enable the pre-commit upstream monitor hook with:

```sh
git config core.hooksPath .githooks
```

Check upstream EM3 whitelist changes manually anytime (uses a local clone when `EM3_REPO` is set, otherwise falls back to the GitHub Compare API):

```sh
python3 scripts/sync_upstream.py --check --diff
```

To raise the GitHub API rate limit (60 → 5,000 req/hr) or point to a local EM3 clone for offline checks, copy `.env.example` to `.env.local` (gitignored) and set `GITHUB_TOKEN` (or `GH_TOKEN`) and/or `EM3_REPO`:

```sh
cp .env.example .env.local
```

Shell environment variables override `.env.local`. Pass `--remote` to force the GitHub API check or `--upstream /path/to/EM3` to override the local clone path.

For a Git archive, a persistent local policy can be placed at `.git/e3-archive-policy.toml`:

```toml
[archive]
exclude_course_ids = [27532, 7528]
```

These exclusions apply to every archive run for that repository, including SDK calls. They are stored locally and do not transfer when cloning the repository.
