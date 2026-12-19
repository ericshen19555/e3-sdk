# `e3_sdk.core`

## Purpose
Re-exports the stateless, read-only Moodle Core SDK modules: client, errors, read-only guard, URL normalization, built-in site registry, parameter encoding, file/HTML helpers, SSO helpers, and response `TypedDict`s.

## Public API
All public classes, constants, functions, and `TypedDict`s from:
- `client.py`
- `errors.py`
- `files.py`
- `guard.py`
- `params.py`
- `site.py`
- `sites.py`
- `sso.py`
- `types.py`

## Upstream EM3 Origin
Re-export barrel for modules adapted from EM3 commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`.

## Key Differences
- Exposes a single clean import surface (`from e3_sdk.core import MoodleClient, ...`) with zero global mutable state.
