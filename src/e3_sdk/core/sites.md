# `sites.py`

## Purpose
Zero-dependency registry of built-in Taiwan university Moodle sites adapted directly from EM3, with lookup helpers by site ID or URL.

## Public API
- `MailPlugin`: `Literal["dcpcmail", "local_mail"]`.
- `DEFAULT_MOODLE_URL`: `"https://e3p.nycu.edu.tw"`.
- `SitePreset`: Frozen dataclass with `id`, `label`, `origin`, `sso_only`, `mail_plugin`, `email_domain`, `host_aliases`, plus optional upstream metadata (`name_zh`, `sso_provider`, `sso_page_name`).
- `BUILTIN_SITES`: Tuple of all 9 built-in university presets from EM3.
- `get_site_preset(site_id) -> SitePreset | None`: Case-insensitive ID lookup.
- `find_site_by_url(url) -> SitePreset | None`: Matches hostname (or alias) and subdirectory base path (longest prefix wins).

## Upstream EM3 Origin
Adapted from EM3 commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/lib/moodle/sites.ts`

## Key Differences
- Contains zero third-party imports so `scripts/sync_upstream.py` can compare/sync it cleanly.
- Upstream `mailPlugin: "mail"` (used by CCU) is normalized to `"local_mail"`.
- `origin` preserves subdirectory installations verbatim (e.g., NUTN uses `https://moodle.nutn.edu.tw/moodle`).
- `label` uses each university's official English name; `name_zh` preserves the Chinese name verbatim from upstream.

## Moodle 4.5 Edge Cases
- NUTN is hosted under a `/moodle` subdirectory rather than domain root; always combine with `site.join_site_url()` rather than assuming root paths.
- CCU (`ecourse2.ccu.edu.tw`) disables password login (`sso_only=True`, `sso_provider=1`).
