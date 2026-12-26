# `_cli_browser.py`

Superfile-inspired dual-pane interactive CLI browser for navigating, previewing, selecting, and batch-downloading E3 virtual filesystem nodes (`_cli_vfs.VfsNode`).

## Features

- Dual-pane Rich TUI layout: directory list with icons, badges, sizes, short dates, and multi-select checkboxes on the left; live scrollable preview pane on the right.
- Breadcrumb header bar with live filter query and cross-directory selection count.
- Vim- and arrow-friendly navigation (`↑/↓/j/k`, `→/l/Enter`, `←/h/Backspace`, `g/G`, `J/K/PgDn/PgUp`, `Tab` wide preview).
- Live subsequence filtering (`/`), multi-select (`Space`, `a`, `c`), refresh (`r`), help overlay (`?`).
- Selective download (`d`) and batch download (`D`) reusing `ConcurrentDownloader` with live progress bars and collision-safe paths.
- Strict terminal-cell width budgeting (CJK-aware `rich.cells.cell_len` / `set_cell_size`) and visual line wrapping so long titles, badges, or preview lines never overflow panel bounds.
- Dynamic `SIGWINCH` + polling resize detection: redraws automatically when the terminal window is resized, collapsing to a single preview pane below 56 columns.
- Plain-text interactive fallback (`_run_plain_browser`) when `rich` is not installed.

## Public API

- `BrowserState`: pure, testable state machine handling navigation, filtering, selection, preview scrolling, and key events.
- `run_browser(client, root, *, output_dir=None) -> int`: launches the interactive browser (uses `_set_input_raw_keep_opost` to keep `OPOST | ONLCR` enabled so Rich output never staircases, and always restores terminal settings in `finally`).
