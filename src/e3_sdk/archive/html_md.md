# `e3_sdk.archive.html_md`

Converts Moodle HTML fragments into clean, diff-friendly Markdown using BeautifulSoup4.

## Design Decisions & Trade-offs

- **Minimal dependency**: Uses only `beautifulsoup4`; no extra HTML-to-Markdown packages.
- **Diff-friendly cleanup**: Removes `<script>`/`<style>`/`<noscript>`, strips inline style/class/data attributes, and linkifies bare HTTP(S) URLs outside `<a>`/`<code>`/`<pre>`.
- **LaTeX preservation**: Leaves math delimiters (`$...$`, `$$...$$`, `\(...\)`, `\[...\]`) untouched.

## Moodle 4.5 / E3 Quirks

- Embedded URLs in forum posts, folder intros, and assignment intros never use `@@PLUGINFILE@@` and often omit the `token=` query parameter; callers extract pluginfile URLs, download them first, and rewrite them to relative local paths via `asset_rewriter`.
