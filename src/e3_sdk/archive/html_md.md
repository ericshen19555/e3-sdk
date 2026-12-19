# `e3_sdk.archive.html_md`

Converts Moodle HTML fragments (forum posts, folder introductions, assignment descriptions, feedback) into clean, diff-friendly Markdown using BeautifulSoup4.

## Public API

- `is_pluginfile_url(url) -> bool`: detects `/pluginfile.php/` and `/webservice/pluginfile.php/` references.
- `extract_pluginfile_urls(html_text) -> list[str]`: collects unique embedded link and image URLs pointing to Moodle pluginfile endpoints so callers can download them before rendering Markdown.
- `clean_html(html_text, *, base_url=None, asset_rewriter=None, linkify=True) -> BeautifulSoup`: removes `<script>`/`<style>`/`<noscript>`, strips inline style/class/data attributes, rewrites pluginfile URLs, and linkifies bare HTTP(S) URLs outside `<a>`/`<code>`/`<pre>`.
- `html_to_markdown(html_text, *, base_url=None, asset_rewriter=None, linkify=True) -> str`: renders headings, paragraphs, lists, blockquotes, code blocks, links, images, horizontal rules, and GFM tables into normalized Markdown.

## Notes

- Zero extra dependencies beyond `beautifulsoup4`.
- Preserves LaTeX delimiters (`$...$`, `$$...$$`, `\(...\)`, `\[...\]`) untouched.
- Embedded URLs in E3 forum posts, folder intros, and assignment intros never use `@@PLUGINFILE@@` and often omit the `token=` query parameter; `asset_rewriter` lets the exporter substitute downloaded relative paths cleanly.
