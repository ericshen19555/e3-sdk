# `e3_sdk._cli_browser`

Superfile-inspired dual-pane interactive CLI browser over the E3 virtual filesystem (`_cli_vfs.VfsNode`).

## Design Decisions & Trade-offs

- **Pure state machine**: `BrowserState` is decoupled from terminal I/O so navigation, filtering, selection, preview scrolling, and key dispatch are unit-testable without a PTY.
- **Raw input without staircasing**: `_set_input_raw_keep_opost` intentionally keeps `OPOST | ONLCR` enabled so Rich output never staircases, and always restores terminal settings in `finally`.
- **CJK-aware width budgeting**: Uses `rich.cells.cell_len` / `set_cell_size` with visual line wrapping so long titles, badges, or CJK preview lines never overflow panel bounds.
- **Dynamic resize handling**: Combines `SIGWINCH` with polling resize detection and collapses to a single preview pane below 56 columns.
- **Optional Rich fallback**: Falls back to `_run_plain_browser` when `rich` is not installed.
- **Shared export pipeline**: Selective and batch downloads reuse `ConcurrentDownloader` with collision-safe paths.
