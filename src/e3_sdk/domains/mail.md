# `e3_sdk.domains.mail`

Read-only internal mail client supporting both NYCU's `local_dcpcmail` and CCU's `local_mail` Moodle plugins.

## Upstream EM3 Origin

Adapted from EM3 (`https://github.com/elvisdragonmao/EM3`) at commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/features/mail/api.ts`

## Read-Only Boundary & Read-State Side Effects

- Only calls `local_{plugin}_get_unread_count`, `get_menu`, `get_index`, `search_index`, and `get_message`.
- Explicitly excludes `local_{plugin}_set_unread` (write operation) and drops EM3's `useSetUnread` mutation.

> **Important read-state caveat**: EM3 separates `get_message` from `set_unread`, which indicates EM3 treats `get_message` as its read call. However, whether calling `local_dcpcmail_get_message` or `local_mail_get_message` triggers a server-side `unread = false` transition depends on the exact plugin version deployed on the Moodle server (upstream `local_mail` web views mark messages read on open). Callers requiring strictly zero server-side state changes on unread mail should stick to `get_unread_count`, `get_mail_menu`, `list_mail`, and `search_mail`, and inspect `get_mail_message` only when opening a message is acceptable.

## Design Decisions & Trade-offs

- **Plugin auto-detection with override**: Resolves the plugin from `find_site_by_url(client.base_url)` (`"dcpcmail"` for NYCU E3, `"mail"` for CCU eCourse2) and allows explicit `plugin` overrides. Unsupported sites raise `ValueError` (or return `False` from `mail_supported`).
- **Eager validation**: Validates folder names (`inbox`, `starred`, `sent`, `drafts`, `trash`, `course`) and plugin overrides up front.
- **Headless dataclasses**: Replaces React Query hooks with stateless functions and typed dataclasses.

## Moodle 4.5 / E3 Quirks

- Neither `local_dcpcmail` nor `local_mail` exposes composing or replying via web service; `mail_url` returns the web UI link for interactive actions.
- `search_index` may omit `totalcount` on some plugin versions; `list_mail` normalizes missing `totalcount` to `None`.
- Pagination differs between `get_index` (`offset` + `limit`) and `search_index` (`query.limit` without `offset`).
