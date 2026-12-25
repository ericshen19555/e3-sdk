# CLI command tests

`test_cli.py` covers default login/SSO persistence, stateless `--print-token`, `--no-save`, secret-redacted auth status, complete logout cleanup, interactive opt-in plaintext password saving, plain-text status output under captured/non-TTY streams, and removal of the legacy `--save` option.
