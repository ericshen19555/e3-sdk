# CLI Credential Lifecycle Design

## Intent

Make the CLI convenient for interactive users while preserving explicit, composable credential input for shell scripts. Keep `e3_sdk.core` stateless: filesystem access, saved credentials, and token refresh remain CLI responsibilities.

## Goals

- `e3 login` and `e3 sso` save the resulting token and site by default.
- Offer an explicit token-printing path that does not save credentials.
- Add commands to inspect auth state without revealing secrets and to log out completely.
- Offer interactive users an explicit choice to save a typed password in the local env file for automatic token refresh.
- Preserve current CLI overrides and centralize credential resolution.
- Remove `--save`; no compatibility alias is required.

## Non-goals

- No multi-profile management in this change. Keep the CLI auth boundary ready for profiles without broad refactoring.
- No OS keyring integration or encrypted password store in this change.
- No changes to the stateless SDK client contract.

## Commands and behavior

| Command | Behavior |
|---|---|
| `e3 login` | Authenticate and persist `E3_TOKEN` plus site configuration. Prompt for missing username/password in an interactive terminal. Report success and saved path without printing token. |
| `e3 login --print-token` | Authenticate, print only the token to stdout, and do not persist token or site changes. |
| `e3 login --no-save` | Authenticate without persisting. With `--print-token`, print only the token. |
| `e3 sso` | Complete SSO and persist token plus site configuration by default. |
| `e3 sso --print-token` / `--no-save` | Provide the same non-persisting output behavior as `login`. |
| `e3 auth status` | Show selected site, env-file path, whether a token exists, and whether a saved password exists. Never show secret values. |
| `e3 auth logout` | Remove `E3_TOKEN`, `E3_USERNAME`, and `E3_PASSWORD` from the selected env file; preserve site settings and unrelated entries. |

`--print-token` implies no persistence. Reject combining it with any future persistence-only option. `--no-save` remains useful for non-printing one-off authentication.

## Credential resolution and refresh

The precedence remains CLI flags, process environment, local env file, then the existing default site. `--no-env-file` disables local reads and writes; explicit flags and process environment remain usable. Data commands use one shared CLI auth resolver and construct `MoodleClient(base_url, token, read_only=True)`.

Existing `E3_PASSWORD` environment and env-file support remains available. For a password entered interactively during `login`, or during an interactive refresh after an authentication failure, ask after successful authentication whether to save that password. Default the answer to no. Do not copy passwords from process environment into the file. A saved password enables the current one-retry automatic refresh behavior. SSO-only sites never use password refresh.

The env file stores a saved password as plaintext. Tell the user before asking: the file is restricted to the current OS user (`0600`; new parent directory `0700`), but another process running as that user, root, or an exposed backup can still read it. Do not describe this as secure or encrypted. Continue warning when an existing password-bearing env file has permissive mode.

`logout` clears token, username, and password so the next data command cannot silently log back in. It preserves site selection and unrelated settings. With `--no-env-file`, status reports that local storage is disabled and logout does not mutate a file.

## Approaches considered

- Keep the current single env-file model and add lifecycle commands. This is the selected approach: it is a small evolution of the existing resolver and keeps dependencies minimal.
- Introduce named profiles immediately. Deferred: profile switching is a future goal, but does not need to be part of the first lifecycle improvement.
- Use shell-session-only credentials. Not selected as the main workflow because it does not satisfy login-once convenience; explicit environment and token flags remain available for scripts.

## Constraints

- Keep all E3/Moodle requests read-only.
- Keep the SDK core free of filesystem and CLI credential state.
- Use only existing dependencies; no keyring package in this change.
- Update the sibling Markdown documentation for every modified Python file and add regression coverage for behavior changes.
