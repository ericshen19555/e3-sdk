# `e3_sdk.core.sites`

Zero-dependency registry of built-in Taiwan university Moodle presets adapted from EM3.

## Upstream EM3 Origin

Adapted from EM3 commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/lib/moodle/sites.ts`

## Design Decisions & Trade-offs

- **Zero third-party imports**: Kept dependency-free so `scripts/sync_upstream.py` can SHA-256 track and diff it cleanly against upstream.
- **Normalized plugin names**: Upstream `mailPlugin: "mail"` (used by CCU) is normalized to `"local_mail"`.
- **Subdirectory-safe lookup**: `find_site_by_url` matches hostname/aliases and subdirectory path prefix using longest-prefix-wins semantics.
- **Naming convention**: `label` holds each university's official English name while `name_zh` preserves the upstream Chinese name verbatim.

## Moodle 4.5 Quirks

- NUTN is hosted under a `/moodle` subdirectory rather than domain root; always join paths with `site.join_site_url()`.
- CCU (`ecourse2.ccu.edu.tw`) disables password login (`sso_only=True`, `sso_provider=1`).
