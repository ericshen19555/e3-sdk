# Copyright (c) 2026 e3-sdk Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Pure-data semantic color palette and NO_COLOR helper for CLI/TUI output."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class CliTheme:
    """Semantic Rich style tokens shared across CLI and TUI renderers.

    Design principles:
    - Pure data: no imports from Rich, VFS, or UI modules.
    - Mode-color binding: cursor/focus markers match the active window border
      (browse/downloads = ``cyan``, link mode / path edit = ``yellow``).
    - Light-terminal safe: use ``bold`` / ``""`` instead of hardcoded
      ``bold white`` / ``white`` foregrounds so text inherits terminal fg.
    """

    # Borders & modes
    border_primary: str = "cyan"
    border_secondary: str = "blue"
    border_active_mode: str = "yellow"
    border_help: str = "magenta"
    border_muted: str = "dim"

    # Cursors & markers
    cursor_browse: str = "bold cyan"
    cursor_link: str = "bold yellow"
    highlight_marker: str = "bold yellow"

    # Text hierarchy (light-terminal safe)
    text_default: str = ""
    text_strong: str = "bold"
    text_muted: str = "dim"
    text_muted_strong: str = "bold dim"
    text_disabled: str = "dim"
    text_disabled_cursor: str = "dim italic"

    # Items & selection
    item_dir: str = "cyan"
    item_dir_cursor: str = "bold cyan"
    item_selected: str = "green"
    item_selected_cursor: str = "bold green"
    item_highlight: str = "yellow"
    item_highlight_cursor: str = "bold yellow"
    item_upcoming_meta: str = "yellow"
    item_prefix: str = "cyan"
    item_prefix_cursor: str = "bold cyan"
    item_forum: str = "magenta"

    # Semantic statuses
    status_success: str = "green"
    status_success_strong: str = "bold green"
    status_info: str = "cyan"
    status_info_strong: str = "bold cyan"
    status_warning: str = "yellow"
    status_warning_strong: str = "bold yellow"
    status_error: str = "red"
    status_error_strong: str = "bold red"

    # Link mode & URL risk badges
    link_focus: str = "bold black on cyan"
    link_hint_focus: str = "bold black on yellow"
    link_hint: str = "bold black on white"
    url_e3: str = "bold green"
    url_ext: str = "bold yellow"
    url_danger: str = "bold red"
    url_mail: str = "dim"

    # Markdown & Syntax
    md_h1: str = "bold cyan underline"
    md_h2: str = "bold cyan"
    md_h3: str = "bold"
    md_h4: str = "bold dim"
    md_h5: str = "dim"
    md_h6: str = "dim italic"
    syntax_theme: str = "ansi_dark"

    # Preview chrome
    preview_media_tag: str = "cyan"
    preview_media_meta: str = "dim"

    # CLI tables & panels
    table_header: str = "bold cyan"
    panel_border: str = "cyan"
    panel_border_ok: str = "green"
    panel_border_err: str = "red"


DEFAULT_THEME = CliTheme()


def no_color_active(environ: Mapping[str, str] | None = None) -> bool:
    """Return True when terminal color should be suppressed.

    Follows the no-color.org convention: an empty ``NO_COLOR=""`` value does
    not disable color, while any non-empty ``NO_COLOR`` or ``TERM=dumb`` does.
    """
    env = os.environ if environ is None else environ
    return bool(env.get("NO_COLOR")) or env.get("TERM") == "dumb"
