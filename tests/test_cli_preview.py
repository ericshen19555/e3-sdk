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

"""Tests for image, Office/ODF, archive, and Markdown inline image previews."""

from __future__ import annotations

import base64
import io
import struct
import tarfile
import zipfile
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from e3_sdk._cli_preview import (
    ARCHIVE_PREVIEW_MAX_BYTES,
    IMAGE_PREVIEW_MAX_BYTES,
    MD_INLINE_MAX_IMAGES,
    OFFICE_PREVIEW_MAX_BYTES,
    PreviewTempCache,
    TerminalCapabilities,
    _decode_bmp_to_rgb,
    _decode_png_to_rgb,
    detect_image_preview_level,
    extract_archive_markdown,
    extract_docx_markdown,
    extract_markdown_image_urls,
    extract_odf_markdown,
    extract_pptx_markdown,
    extract_xlsx_markdown,
    fetch_markdown_inline_images,
    fit_image_cells,
    inspect_image_basic,
    is_archive_filename,
    is_image_filename,
    is_office_filename,
    load_remote_file_preview,
    render_image_halfblock,
    render_image_png,
    split_markdown_inline_images,
)
from e3_sdk.core.errors import MoodleError


def _make_png(
    width: int,
    height: int,
    *,
    color_type: int = 2,
    row_filter: int = 0,
    rgba_pixel: tuple[int, int, int, int] = (200, 60, 40, 255),
) -> bytes:
    """Create a valid non-interlaced 8-bit PNG using only stdlib."""

    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    r, g, b, a = rgba_pixel
    if color_type == 0:
        px = bytes([r])
        bpp = 1
    elif color_type == 2:
        px = bytes([r, g, b])
        bpp = 3
    elif color_type == 3:
        px = bytes([1])
        bpp = 1
    elif color_type == 4:
        px = bytes([r, a])
        bpp = 2
    elif color_type == 6:
        px = bytes([r, g, b, a])
        bpp = 4
    else:
        raise ValueError(color_type)

    stride = width * bpp
    raw_rows = bytearray()
    prev = bytes(stride)
    for _ in range(height):
        line = px * width
        if row_filter == 0:
            filt = line
        elif row_filter == 1:  # Sub
            filt = bytes(
                (line[i] - (line[i - bpp] if i >= bpp else 0)) & 0xFF for i in range(stride)
            )
        elif row_filter == 2:  # Up
            filt = bytes((line[i] - prev[i]) & 0xFF for i in range(stride))
        elif row_filter == 3:  # Average
            filt = bytes(
                (line[i] - (((line[i - bpp] if i >= bpp else 0) + prev[i]) >> 1)) & 0xFF
                for i in range(stride)
            )
        elif row_filter == 4:  # Paeth
            out = bytearray(stride)
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                up = prev[i]
                ul = prev[i - bpp] if i >= bpp else 0
                p = left + up - ul
                pa, pb, pc = abs(p - left), abs(p - up), abs(p - ul)
                pr = left if (pa <= pb and pa <= pc) else (up if pb <= pc else ul)
                out[i] = (line[i] - pr) & 0xFF
            filt = bytes(out)
        else:
            raise ValueError(row_filter)
        raw_rows.append(row_filter)
        raw_rows.extend(filt)
        prev = line

    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    parts = [b"\x89PNG\r\n\x1a\n", chunk(b"IHDR", ihdr)]
    if color_type == 3:
        plte = bytes([0, 0, 0, r, g, b])
        trns = bytes([255, a])
        parts.append(chunk(b"PLTE", plte))
        parts.append(chunk(b"tRNS", trns))
    parts.append(chunk(b"IDAT", zlib.compress(bytes(raw_rows))))
    parts.append(chunk(b"IEND", b""))
    return b"".join(parts)


def _make_bmp(width: int, height: int, *, bpp: int = 24, top_down: bool = False) -> bytes:
    """Create a valid uncompressed 24-bit or 32-bit BMP using only stdlib."""
    bytes_per_px = bpp // 8
    row_stride = ((width * bpp + 31) // 32) * 4
    pixel_data = bytearray()
    for y in range(height):
        row = bytearray(row_stride)
        for x in range(width):
            off = x * bytes_per_px
            # BGR(A)
            row[off] = 10  # B
            row[off + 1] = 200 if y == 0 else 40  # G
            row[off + 2] = 250  # R
            if bpp == 32:
                row[off + 3] = 0
        pixel_data.extend(row)
    pixel_offset = 14 + 40
    file_size = pixel_offset + len(pixel_data)
    file_hdr = struct.pack("<2sIHHI", b"BM", file_size, 0, 0, pixel_offset)
    dib_h = -height if top_down else height
    dib_hdr = struct.pack("<IiiHHIIiiII", 40, width, dib_h, 1, bpp, 0, len(pixel_data), 0, 0, 0, 0)
    return file_hdr + dib_hdr + bytes(pixel_data)


def _make_caps(**overrides: object) -> TerminalCapabilities:
    base = dict(
        color_system="truecolor",
        no_color=False,
        kitty_graphics=False,
        has_pdftoppm=False,
        has_pdftotext=False,
        has_pdfinfo=False,
        has_mutool=False,
        has_chafa=False,
        has_magick=False,
        has_ffmpeg=False,
        has_sips=False,
        has_soffice=False,
        has_rsvg_convert=False,
    )
    base.update(overrides)
    return TerminalCapabilities(**base)  # type: ignore[arg-type]


class _FakeClient:
    def __init__(self, mapping: dict[str, bytes | Exception], base_url: str = "https://e3.nycu.edu.tw") -> None:
        self._mapping = mapping
        self.base_url = base_url
        self.calls: list[str] = []

    def fetch_bytes(self, url: str, *, max_bytes: int | None = None) -> bytes:
        self.calls.append(url)
        val = self._mapping[url]
        if isinstance(val, Exception):
            raise val
        if max_bytes is not None and len(val) > max_bytes:
            raise MoodleError("too large", errorcode="toolarge")
        return val


def test_classifiers_image_office_archive() -> None:
    assert is_image_filename("slide.PNG")
    assert is_image_filename("blob", "image/webp; charset=binary")
    assert not is_image_filename("notes.md", "text/markdown")

    assert is_office_filename("week1.pptx")
    assert is_office_filename("report.DOCX")
    assert is_office_filename("sheet.xlsx")
    assert is_office_filename("slides.odp")
    assert is_office_filename("file", "application/vnd.openxmlformats-officedocument.presentationml.presentation")
    assert not is_office_filename("paper.pdf", "application/pdf")

    assert is_archive_filename("hw1.zip")
    assert is_archive_filename("src.tar.gz")
    assert is_archive_filename("backup.TBZ2")
    assert is_archive_filename("data.tar.xz")
    assert is_archive_filename("blob", "application/gzip")
    assert not is_archive_filename("readme.txt", "text/plain")


def test_inspect_image_basic_all_formats() -> None:
    png = _make_png(12, 8)
    assert inspect_image_basic(png, "a.png")["dimensions"] == "12x8"
    assert inspect_image_basic(png, "a.png")["format"] == "PNG"

    # Minimal JPEG header with SOF0 marker (width=64, height=48)
    jpeg = b"\xff\xd8\xff\xc0\x00\x0b\x08\x00\x30\x00\x40\x01\x01\x11\x00\xff\xd9"
    j_meta = inspect_image_basic(jpeg, "a.jpg")
    assert j_meta["format"] == "JPEG"
    assert j_meta["dimensions"] == "64x48"

    gif = b"GIF89a" + struct.pack("<HH", 32, 16) + b"\x00\x00\x00"
    g_meta = inspect_image_basic(gif, "a.gif")
    assert g_meta["format"] == "GIF"
    assert g_meta["dimensions"] == "32x16"

    # WebP VP8X (width=100, height=50 -> stored as w-1, h-1)
    vp8x = b"RIFF\x1e\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00\x00\x00\x00\x00" + (99).to_bytes(3, "little") + (49).to_bytes(3, "little")
    wx_meta = inspect_image_basic(vp8x, "a.webp")
    assert wx_meta["format"] == "WebP"
    assert wx_meta["dimensions"] == "100x50"

    # WebP VP8L (width=16, height=12)
    bits = (15) | (11 << 14)
    vp8l = b"RIFF\x19\x00\x00\x00WEBPVP8L\x0d\x00\x00\x00\x2f" + struct.pack("<I", bits) + b"\x00" * 4
    wl_meta = inspect_image_basic(vp8l, "b.webp")
    assert wl_meta["format"] == "WebP"
    assert wl_meta["dimensions"] == "16x12"

    bmp = _make_bmp(10, 6)
    b_meta = inspect_image_basic(bmp, "a.bmp")
    assert b_meta["format"] == "BMP"
    assert b_meta["dimensions"] == "10x6"

    svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 120"><rect/></svg>'
    s_meta = inspect_image_basic(svg, "a.svg")
    assert s_meta["format"] == "SVG"
    assert s_meta["dimensions"] == "240x120"


@pytest.mark.parametrize("color_type", [0, 2, 3, 4, 6])
@pytest.mark.parametrize("row_filter", [0, 1, 2, 3, 4])
def test_decode_png_all_color_types_and_filters(color_type: int, row_filter: int) -> None:
    png = _make_png(4, 4, color_type=color_type, row_filter=row_filter, rgba_pixel=(128, 64, 32, 255))
    decoded = _decode_png_to_rgb(png)
    assert decoded is not None
    w, h, rgb = decoded
    assert (w, h) == (4, 4)
    assert len(rgb) == 4 * 4 * 3
    if color_type in (0, 4):
        assert tuple(rgb[0:3]) == (128, 128, 128)
    else:
        assert tuple(rgb[0:3]) == (128, 64, 32)


def test_decode_png_alpha_compositing_and_bmp() -> None:
    # Alpha=0 blends cleanly to dark background (24, 24, 28)
    transparent = _make_png(2, 2, color_type=6, rgba_pixel=(255, 0, 0, 0))
    dec = _decode_png_to_rgb(transparent)
    assert dec is not None
    assert tuple(dec[2][0:3]) == (24, 24, 28)

    bmp24 = _make_bmp(4, 4, bpp=24, top_down=False)
    d24 = _decode_bmp_to_rgb(bmp24)
    assert d24 is not None and d24[0] == 4 and d24[1] == 4
    # Bottom-up: src row 0 (G=200) lands on bottom row y=3
    assert tuple(d24[2][3 * 4 * 3 : 3 * 4 * 3 + 3]) == (250, 200, 10)

    bmp32 = _make_bmp(4, 4, bpp=32, top_down=True)
    d32 = _decode_bmp_to_rgb(bmp32)
    assert d32 is not None and tuple(d32[2][0:3]) == (250, 200, 10)


def test_fit_image_cells_and_image_levels() -> None:
    cols, rows = fit_image_cells(1000, 500, max_cols=40, max_rows=20)
    assert cols == 40
    assert rows == 10

    assert detect_image_preview_level(_make_caps(kitty_graphics=True)) == "kitty"
    assert detect_image_preview_level(_make_caps(has_chafa=True)) == "chafa"
    assert detect_image_preview_level(_make_caps(color_system="256")) == "halfblock"
    assert detect_image_preview_level(_make_caps(color_system=None, no_color=True)) == "basic"


def test_load_remote_file_preview_image_and_chafa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    png_bytes = _make_png(16, 12, rgba_pixel=(30, 140, 220, 255))
    client = _FakeClient({"https://e3.nycu.edu.tw/img.png": png_bytes})
    cache = PreviewTempCache()
    try:
        payload = load_remote_file_preview(
            client,
            {"url": "https://e3.nycu.edu.tw/img.png", "filename": "img.png", "size": len(png_bytes), "mimetype": "image/png"},
            fallback_md="# img.png",
            temp_cache=cache,
            caps=_make_caps(color_system="truecolor"),
        )
        assert payload.mode == "image"
        assert payload.image_path is not None and payload.image_path.exists()
        assert payload.badge == "IMG 16x12"
        hb_lines = render_image_halfblock(
            payload.image_path, max_cols=16, max_rows=8, caps=_make_caps(color_system="truecolor")
        )
        assert hb_lines and any("▀" in line for line in hb_lines)
        assert render_image_png(payload.image_path, max_px=200, caps=_make_caps()) == png_bytes

        # Size limit skip
        big_p = load_remote_file_preview(
            client,
            {"url": "https://e3.nycu.edu.tw/big.png", "filename": "big.png", "size": IMAGE_PREVIEW_MAX_BYTES + 1, "mimetype": "image/png"},
            fallback_md="# big.png",
            temp_cache=cache,
            caps=_make_caps(),
        )
        assert big_p.mode == "markdown" and "exceeds" in big_p.text

        # Chafa path
        monkeypatch.setattr(
            "e3_sdk._cli_preview.subprocess.run",
            lambda *a, **kw: SimpleNamespace(returncode=0, stdout=b"\x1b[31m##\x1b[0m\n"),
        )
        chafa_lines = render_image_halfblock(
            payload.image_path, max_cols=16, max_rows=8, caps=_make_caps(has_chafa=True)
        )
        assert chafa_lines == ["\x1b[31m##\x1b[0m"]
    finally:
        cache.close()


def _build_pptx(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "ppt/slides/slide2.xml",
            """<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
                      xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
              <p:cSld><p:spTree>
                <p:sp><p:nvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>
                  <p:txBody><a:p><a:r><a:t>Second Slide</a:t></a:r></a:p></p:txBody>
                </p:sp>
                <p:sp><p:txBody><a:p><a:r><a:t>Bullet item</a:t></a:r></a:p></p:txBody></p:sp>
              </p:spTree></p:cSld>
            </p:sld>""",
        )
        zf.writestr(
            "ppt/slides/slide1.xml",
            """<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
                      xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
              <p:cSld><p:spTree>
                <p:sp><p:nvSpPr><p:nvPr><p:ph type="ctrTitle"/></p:nvPr></p:nvSpPr>
                  <p:txBody><a:p><a:r><a:t>Welcome</a:t></a:r></a:p></p:txBody>
                </p:sp>
              </p:spTree></p:cSld>
            </p:sld>""",
        )
        zf.writestr(
            "ppt/notesSlides/notesSlide1.xml",
            """<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
                        xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
              <p:cSld><p:spTree><p:sp><p:txBody>
                <a:p><a:r><a:t>Remember to introduce lab</a:t></a:r></a:p>
              </p:txBody></p:sp></p:spTree></p:cSld>
            </p:notes>""",
        )


def _build_docx(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "word/document.xml",
            """<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
              <w:body>
                <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Syllabus</w:t></w:r></w:p>
                <w:p><w:r><w:t>Grading details.</w:t></w:r></w:p>
                <w:tbl><w:tr><w:tc><w:p><w:r><w:t>Item</w:t></w:r></w:p></w:tc>
                             <w:tc><w:p><w:r><w:t>Weight</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
              </w:body>
            </w:document>""",
        )


def _build_xlsx(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "xl/workbook.xml",
            """<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheets><sheet name="Scores" sheetId="1"/></sheets>
            </workbook>""",
        )
        zf.writestr(
            "xl/sharedStrings.xml",
            """<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <si><t>Alice</t></si>
            </sst>""",
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            """<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1"><v>95</v></c></row>
              </sheetData>
            </worksheet>""",
        )


def _build_odp(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "content.xml",
            """<office:document-content
                 xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
                 xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"
                 xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">
              <office:body><office:presentation>
                <draw:page><text:p>ODP Slide One</text:p></draw:page>
              </office:presentation></office:body>
            </office:document-content>""",
        )


def test_office_extractors_and_soffice_conversion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pptx = tmp_path / "deck.pptx"
    _build_pptx(pptx)
    md_pptx, slide_count = extract_pptx_markdown(pptx)
    assert slide_count == 2
    assert md_pptx.index("Slide 1: Welcome") < md_pptx.index("Slide 2: Second Slide")
    assert "Bullet item" in md_pptx
    assert "Remember to introduce lab" in md_pptx

    docx = tmp_path / "doc.docx"
    _build_docx(docx)
    md_docx = extract_docx_markdown(docx)
    assert "# Syllabus" in md_docx
    assert "Grading details." in md_docx
    assert "| Item | Weight |" in md_docx

    xlsx = tmp_path / "book.xlsx"
    _build_xlsx(xlsx)
    md_xlsx = extract_xlsx_markdown(xlsx)
    assert "## Scores" in md_xlsx
    assert "| Alice | 95 |" in md_xlsx

    odp = tmp_path / "slides.odp"
    _build_odp(odp)
    assert "ODP Slide One" in extract_odf_markdown(odp, ".odp")

    # Wire through load_remote_file_preview (fallback extraction + legacy .ppt + soffice)
    pptx_bytes = pptx.read_bytes()
    client = _FakeClient(
        {
            "https://e3.nycu.edu.tw/deck.pptx": pptx_bytes,
            "https://e3.nycu.edu.tw/old.ppt": b"legacy",
        }
    )
    cache = PreviewTempCache()
    try:
        p_md = load_remote_file_preview(
            client,
            {"url": "https://e3.nycu.edu.tw/deck.pptx", "filename": "deck.pptx", "size": len(pptx_bytes)},
            fallback_md="# deck.pptx",
            temp_cache=cache,
            caps=_make_caps(has_soffice=False),
        )
        assert p_md.mode == "markdown"
        assert p_md.badge == "PPTX 2s"
        assert "Slide 1: Welcome" in p_md.text

        p_legacy = load_remote_file_preview(
            client,
            {"url": "https://e3.nycu.edu.tw/old.ppt", "filename": "old.ppt", "size": 6},
            fallback_md="# old.ppt",
            temp_cache=cache,
            caps=_make_caps(has_soffice=False),
        )
        assert p_legacy.mode == "markdown" and "soffice" in p_legacy.text

        p_big = load_remote_file_preview(
            client,
            {"url": "https://e3.nycu.edu.tw/huge.pptx", "filename": "huge.pptx", "size": OFFICE_PREVIEW_MAX_BYTES + 1},
            fallback_md="# huge.pptx",
            temp_cache=cache,
            caps=_make_caps(),
        )
        assert "exceeds" in p_big.text

        # Mock soffice conversion
        def _fake_soffice(cmd: list[str], **_kw: object) -> SimpleNamespace:
            if "soffice" in cmd[0] or "libreoffice" in cmd[0]:
                out_dir = Path(cmd[cmd.index("--outdir") + 1])
                src = Path(cmd[-1])
                (out_dir / f"{src.stem}.pdf").write_bytes(b"%PDF-1.4\n1 0 obj<</Type/Page>>endobj\n")
            return SimpleNamespace(returncode=0, stdout=b"")

        monkeypatch.setattr("e3_sdk._cli_preview.shutil.which", lambda name: f"/usr/bin/{name}" if name == "soffice" else None)
        monkeypatch.setattr("e3_sdk._cli_preview.subprocess.run", _fake_soffice)
        p_pdf = load_remote_file_preview(
            client,
            {"url": "https://e3.nycu.edu.tw/deck.pptx", "filename": "deck.pptx", "size": len(pptx_bytes)},
            fallback_md="# deck.pptx",
            temp_cache=cache,
            caps=_make_caps(has_soffice=True, has_pdftoppm=True),
            refresh=True,
        )
        assert p_pdf.mode == "pdf"
        assert p_pdf.pdf_path is not None and p_pdf.pdf_path.exists()
        assert p_pdf.badge.startswith("PPTX ")
    finally:
        cache.close()


def test_archive_extractors_zip_and_tar_gz(tmp_path: Path) -> None:
    zpath = tmp_path / "hw.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("hw/main.py", "print(1)\n")
        zf.writestr("hw/README.md", "# Hi\n")
    z_md, z_count = extract_archive_markdown(zpath, "hw.zip")
    assert z_count == 2
    assert "`hw/main.py`" in z_md

    tpath = tmp_path / "pkg.tar.gz"
    with tarfile.open(tpath, "w:gz") as tf:
        payload = b"hello world"
        info = tarfile.TarInfo("pkg/notes.txt")
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    t_md, t_count = extract_archive_markdown(tpath, "pkg.tar.gz")
    assert t_count == 1
    assert "`pkg/notes.txt`" in t_md

    cache = PreviewTempCache()
    client = _FakeClient({"https://e3.nycu.edu.tw/pkg.tar.gz": tpath.read_bytes()})
    try:
        p = load_remote_file_preview(
            client,
            {"url": "https://e3.nycu.edu.tw/pkg.tar.gz", "filename": "pkg.tar.gz", "size": tpath.stat().st_size},
            fallback_md="# pkg.tar.gz",
            temp_cache=cache,
            caps=_make_caps(),
        )
        assert p.mode == "markdown"
        assert p.badge == "TAR.GZ 1"
        p_big = load_remote_file_preview(
            client,
            {"url": "https://e3.nycu.edu.tw/big.zip", "filename": "big.zip", "size": ARCHIVE_PREVIEW_MAX_BYTES + 1},
            fallback_md="# big.zip",
            temp_cache=cache,
            caps=_make_caps(),
        )
        assert "exceeds" in p_big.text
    finally:
        cache.close()


def test_markdown_inline_image_split_and_fetch() -> None:
    png_b64 = base64.b64encode(_make_png(6, 4)).decode("ascii")
    data_uri = f"data:image/png;base64,{png_b64}"
    md = "\n".join(
        [
            "# Title",
            "```md",
            "![ignored](https://e3.nycu.edu.tw/ignored.png)",
            "```",
            "![Diagram](https://e3.nycu.edu.tw/diag.png)",
            f"Text before ![Inline]({data_uri}) text after.",
            "![Bad](file:///etc/passwd)",
            "![CrossHttp](http://evil.example/x.png)",
            "![SameHttp](http://e3.nycu.edu.tw/same.png)",
            *[f"![Extra{i}](https://e3.nycu.edu.tw/extra{i}.png)" for i in range(10)],
        ]
    )
    parts = split_markdown_inline_images(md)
    kinds = [k for k, _ in parts]
    assert "image" in kinds
    # Fenced image stays inside md chunk
    assert any("ignored.png" in str(v) for k, v in parts if k == "md")
    # Inline-in-paragraph keeps text line before emitting image
    text_idx = next(i for i, (k, v) in enumerate(parts) if k == "md" and "Text before" in str(v))
    assert parts[text_idx + 1][0] == "image" and parts[text_idx + 1][1].url == data_uri

    urls = extract_markdown_image_urls(md)
    assert len(urls) == MD_INLINE_MAX_IMAGES
    assert "https://e3.nycu.edu.tw/ignored.png" not in urls
    assert "file:///etc/passwd" not in urls

    client = _FakeClient(
        {
            "https://e3.nycu.edu.tw/diag.png": _make_png(8, 6),
            "http://e3.nycu.edu.tw/same.png": _make_png(4, 4),
            "http://evil.example/x.png": _make_png(4, 4),
            **{f"https://e3.nycu.edu.tw/extra{i}.png": _make_png(2, 2) for i in range(10)},
        },
        base_url="https://e3.nycu.edu.tw",
    )
    cache = PreviewTempCache()
    try:
        imgs, metas = fetch_markdown_inline_images(
            client,
            md,
            temp_cache=cache,
            base_url="https://e3.nycu.edu.tw",
        )
        assert "https://e3.nycu.edu.tw/diag.png" in imgs
        assert data_uri in imgs
        assert "http://e3.nycu.edu.tw/same.png" not in imgs
        assert "http://evil.example/x.png" not in imgs
        assert "file:///etc/passwd" not in imgs
        assert metas["https://e3.nycu.edu.tw/diag.png"]["dimensions"] == "8x6"
    finally:
        cache.close()
