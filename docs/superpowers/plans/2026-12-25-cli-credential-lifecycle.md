# CLI Credential Lifecycle Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make interactive CLI authentication persist and manage credentials by default while retaining explicit stateless token output for scripts.

**Architecture:** Keep `MoodleClient` stateless. Extend the CLI credential resolver and env-file helpers, then route auth subcommands and existing data commands through the shared resolver.

**Tech Stack:** Python 3, argparse, pathlib, pytest, existing requests/BeautifulSoup dependencies.

**Spec:** `docs/superpowers/specs/2026-12-25-cli-credential-lifecycle-design.md`

## Global Constraints

- Keep all E3/Moodle requests read-only.
- Keep filesystem and credential state out of `e3_sdk.core` and `e3_sdk.domains`.
- Add no dependencies or profile framework.
- Store an opted-in saved password as plaintext only with an explicit warning; env file mode is `0600`, new parent directory mode is `0700`.
- Update the sibling Markdown file for every modified Python file.

## Review Focus

- `--print-token` must not persist token, site, or password; pin this in CLI tests.
- `--no-env-file` must prevent credential-file reads and writes; pin this for auth status/logout.
- Logout with a saved password must remove token, username, and password so the next command cannot auto-login; pin this in env helper tests.
- Non-interactive login or refresh must not block on password-save confirmation; pin this in CLI tests.
- Password persistence must only follow interactive consent and must never copy `E3_PASSWORD` from process environment; pin both paths in tests.

---

### Task 1: Credential file lifecycle helpers

**Files:**
- Modify: `src/e3_sdk/_cli_env.py`
- Modify: `src/e3_sdk/_cli_env.md`
- Test: `tests/test_cli_env.py`
- Test docs: `tests/test_cli_env.md`

**Interfaces:**
- `clear_saved_credentials(path: Path) -> None`: remove `E3_TOKEN`, `E3_USERNAME`, and `E3_PASSWORD`, preserving other lines and entries.
- Add a helper to save an explicitly consented password via `update_env_file`.

- [ ] **Step 1: Write failing lifecycle tests** for clearing all three credential keys while preserving site/unrelated lines, and storing a consented password without changing unrelated settings.
- [ ] **Step 2: Run focused tests** with `uv run pytest tests/test_cli_env.py -q`; confirm the new cases fail before implementation.
- [ ] **Step 3: Implement lifecycle helpers** using the existing atomic writer and file permissions.
- [ ] **Step 4: Run focused tests** and confirm all `tests/test_cli_env.py` cases pass.
- [ ] **Step 5: Update `_cli_env.md` and `tests/test_cli_env.md`** to document the helper behavior.

### Task 2: Login, SSO, status, and logout command behavior

**Files:**
- Modify: `src/e3_sdk/cli.py`
- Modify: `src/e3_sdk/cli.md`
- Test: `tests/test_cli.py` (create if no CLI behavior test module exists)
- Test docs: sibling `tests/test_cli.md` if a new test module is created

**Interfaces:**
- `login` and `sso` persist token/site by default; `--no-save` disables persistence; `--print-token` prints only the token and disables all persistence.
- Add `auth status` and `auth logout`; status redacts secrets, logout clears token/account/password while preserving site settings.
- Remove `--save` from parser and docs.

- [ ] **Step 1: Write failing parser/handler tests** for default save, no-save, print-token, status redaction, logout clearing, and removal of `--save`.
- [ ] **Step 2: Run focused CLI tests** with `uv run pytest tests/test_cli.py -q`; confirm the new cases fail.
- [ ] **Step 3: Implement CLI command behavior** and register `auth status` / `auth logout` parsers.
- [ ] **Step 4: Run focused CLI tests** and confirm all new and existing CLI cases pass.
- [ ] **Step 5: Update `cli.md`** with command semantics, credential precedence, and examples for interactive and shell use.

### Task 3: Interactive password-save consent and refresh integration

**Files:**
- Modify: `src/e3_sdk/_cli_env.py`
- Modify: `src/e3_sdk/_cli_env.md`
- Modify: `src/e3_sdk/cli.py`
- Modify: `src/e3_sdk/cli.md`
- Test: `tests/test_cli_env.py`
- Test: `tests/test_cli.py`

**Interfaces:**
- Ask after successful interactive password login or interactive password-based refresh whether to store the password in plaintext in the selected env file.
- Default to no, show the plaintext/user-only permissions warning before the prompt, and do not prompt in non-interactive execution or when `--no-save` / `--print-token` is active.
- Do not copy passwords from process environment to disk.

- [ ] **Step 1: Write failing tests** for consent=yes saving, default/no consent, env-password non-copy, and non-interactive refresh without prompting.
- [ ] **Step 2: Run focused auth tests** and confirm the new cases fail.
- [ ] **Step 3: Implement the consent flow** after successful authentication, using the env-file password helper.
- [ ] **Step 4: Run focused auth tests** and confirm they pass.
- [ ] **Step 5: Update docs** with exact warning, opt-in behavior, refresh behavior, and `logout` clearing semantics.

### Task 4: Full verification and review

**Files:**
- Review all files changed by Tasks 1–3.

- [ ] **Step 1: Run all unit tests** with `uv run pytest`.
- [ ] **Step 2: Run upstream manifest check** with `uv run python scripts/sync_upstream.py --check`.
- [ ] **Step 3: Run CLI help smoke check** with `uv run e3 --help` and `uv run e3 auth --help`.
- [ ] **Step 4: Review `git diff --check` and the full diff** for read-only boundaries, secret redaction, docs coverage, and accidental unrelated changes.
