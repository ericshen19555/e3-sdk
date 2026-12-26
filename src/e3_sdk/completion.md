# `e3_sdk.completion`

Provides offline shell completion for the CLI.

- `SHELLS` lists supported shells.
- `shell_script(shell)` returns a Bash, Zsh, or Fish registration script.
- `candidates(parser, words)` completes the final word using argparse definitions (including nested subcommands such as `e3 auth` and `e3 teaching`), built-in site IDs, mail values, and local output directories.

The shell scripts call the internal `e3 __complete --` entrypoint. Completion never contacts Moodle or requires credentials. This module is original to e3-sdk.
