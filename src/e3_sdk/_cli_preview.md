# `e3_sdk._cli_preview`

Preview classification, safe text decoding, session temp-file cache, syntax lexer detection, and tiered PDF rendering for the interactive CLI browser.

## Design Decisions & Trade-offs

- **Zero extra runtime dependencies**: Uses only Python stdlib (`tempfile`, `subprocess`, `base64`, `re`, `hashlib`, `atexit`) plus optional `rich.syntax.Syntax` when Rich is installed. No Pillow or PyMuPDF dependency is added.
- **Explicit size & decoding guardrails**: Remote auto-preview caps text/code files at `512 KB` (`120_000` chars / `2000` lines) and PDFs at `10 MB` (`20` extracted text pages, `5s` subprocess timeout). `decode_text_preview` sniffs the first `8 KB` for NUL bytes or excessive control characters before trying `utf-8-sig`, `cp950`, and `latin-1`.
- **Private, LRU-bounded session temp cache**: `PreviewTempCache` lazily allocates a `0o700` `tempfile.TemporaryDirectory(prefix="e3-preview-")`, writes atomically via temp file + `os.replace`, evicts LRU entries above `64 MB`, fetches outside the lock, and cleans up via `close()` (with an `atexit` fallback).
- **Four-tier PDF preview capability matrix**:
  1. `kitty`: Kitty Graphics Protocol APC overlay (disabled inside `tmux`/`screen` or with `NO_COLOR`) when `pdftoppm` or `mutool` is available.
  2. `halfblock`: Pure-stdlib PPM `P6` parser + nearest-neighbor scaler rendering upper-half-block (`▀`) rows in truecolor or xterm 256-color quantization when `pdftoppm` or `mutool` is available.
  3. `text`: Metadata + extracted text via `pdfinfo`/`pdftotext` or `mutool`.
  4. `basic`: Pure-Python regex inspection of `%PDF-` version, page count, and literal/hex info dictionary fields when no external PDF CLI tools exist.
- **Light/dark-safe lexer mapping**: Explicit extension/basename table covers common coursework formats (`json`, `python`, `c`, `cpp`, `verilog`, `systemverilog`, `tex`, `yaml`, `toml`, etc.) before falling back to `Syntax.guess_lexer`; plain formats (`.txt`, `.log`, `.csv`, `.tsv`) skip highlighting.
