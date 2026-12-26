# `e3_sdk.completion`

Offline shell completion generator and candidate resolver for the `e3` CLI.

## Design Decisions & Trade-offs

- **Original to `e3-sdk`, strictly offline**: Runs locally via the internal `e3 __complete --` entrypoint without credentials or network access.
- **Single source of truth**: Derives completion candidates directly from `argparse` definitions (including nested subcommands like `e3 auth` and `e3 get teaching`), built-in site IDs, mail values, and local output directories so completions stay in sync with the CLI parser.
