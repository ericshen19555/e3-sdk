# `e3_sdk.domains.mail`

## Purpose

Read-only internal mail client supporting both NYCU's `local_dcpcmail` and CCU's `local_mail` Moodle plugins, which share the same web service interface.

## Upstream Origin

Adapted from EM3 (`https://github.com/elvisdragonmao/EM3`) at commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:

- `src/features/mail/api.ts`

## Read-Only Boundary & Read-State Side Effects

Web service functions used by this module (all verified in EM3 `mail/api.ts`):

- `local_{plugin}_get_unread_count`
- `local_{plugin}_get_menu`
- `local_{plugin}_get_index`
- `local_{plugin}_search_index`
- `local_{plugin}_get_message`

Web service functions **explicitly excluded**:

- `local_{plugin}_set_unread` (write operation — never called by `e3-sdk`).

> **Important read-state caveat**: EM3 separates `get_message` from `set_unread`,
> which indicates EM3 treats `get_message` as its read call. However, whether
> calling `local_dcpcmail_get_message` or `local_mail_get_message` triggers a
> server-side `unread = false` transition depends on the exact plugin version
> deployed on the Moodle server (upstream `local_mail` web views mark messages
> read on open). Callers requiring strictly zero server-side state changes on
> unread mail should stick to `get_unread_count`, `get_mail_menu`, `list_mail`,
> and `search_mail`, and inspect `get_mail_message` only when opening a message
> is acceptable.

## Plugin Detection

- Automatically resolves the plugin from `find_site_by_url(client.base_url)` using the preset's `mail_plugin` attribute (`"dcpcmail"` for NYCU E3, `"mail"` for CCU eCourse2).
- Every public function accepts an explicit `plugin` override (`"dcpcmail"`, `"local_dcpcmail"`, `"mail"`, or `"local_mail"`).
- Sites without either plugin raise `ValueError` (or return `False` from `mail_supported`).

## Public API

### Dataclasses

- `MailPerson`, `MailLabel`, `MailCourse`, `MailAttachment`
- `MailSummary`, `MailReference`, `MailMessage`, `MailMenu`

Each dataclass exposes `.from_dict(...)` and `.to_dict()`.

### Functions

- `detect_mail_plugin(base_url, *, plugin=None) -> str | None`
- `mail_supported(client, *, plugin=None) -> bool`
- `get_unread_count(client, *, plugin=None) -> int`
- `get_mail_menu(client, *, plugin=None) -> MailMenu`
- `list_mail(client, *, folder="inbox", itemid=0, query="", page=0, limit=30, plugin=None) -> dict`
- `search_mail(client, query, *, folder="inbox", itemid=0, limit=30, plugin=None) -> dict`
- `get_mail_message(client, message_id, *, plugin=None) -> MailMessage`
- `mail_url(base_url, message_id=None, *, plugin=None) -> str`

## Key Differences from EM3

- Replaces React Query hooks with stateless Python functions and typed dataclasses.
- Drops `useSetUnread` mutation to enforce the read-only boundary.
- Validates folder names (`inbox`, `starred`, `sent`, `drafts`, `trash`, `course`) and plugin overrides eagerly.

## Moodle 4.5 & E3 Edge Cases

- Neither `local_dcpcmail` nor `local_mail` exposes composing or replying via web service; `mail_url` returns the web UI link for interactive actions.
- `search_index` may omit `totalcount` on some plugin versions; `list_mail` normalizes missing `totalcount` to `None`.
- Pagination differs between `get_index` (`offset` + `limit`) and `search_index` (`query.limit` without `offset`).
