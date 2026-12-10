"""Small PDF and EPUB books for the library tests, built on the fly (no binary fixtures are committed)."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Callable

from pypdf import PdfReader, PdfWriter
from pypdf.constants import PageLabelStyle
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

FRONT = """Biology 2e

OpenStax

Copyright 2024 OpenStax.

This book is licensed under a Creative Commons Attribution 4.0 International License (CC BY 4.0).

Second edition. Hardcover ISBN-13: 978-1-947172-52-4. Paperback ISBN-13: 978-1-947172-51-7.
"""


def default_text(i: int, label: str) -> list[str]:
    return [f"Page {i + 1} of the test book ({label}).", f"This page discusses topic{i % 7} and the token zeta{i:04d}."]


def make_pdf(path: str | Path, pages: int = 60, front: int = 4, *, text: Callable[[int, str], list[str]] | None = None,
             title: str | None = "A Test Book of Biology", author: str | None = "Ada Example; Ben Sample",
             outline: bool = True, front_matter: str | None = None, encrypt: str | None = None,
             blank: tuple[int, ...] = ()) -> Path:
    """A PDF with roman then decimal page labels, chapters and sections as bookmarks, and one unique token per page."""
    path = Path(path)
    raw = path.with_suffix(".raw")
    c = canvas.Canvas(str(raw), pagesize=letter)
    make_text = text or default_text
    for i in range(pages):
        label = f"roman {i + 1}" if i < front else f"printed {i - front + 1}"
        c.setFont("Helvetica", 11)
        if i not in blank:
            lines = make_text(i, label)
            if i == 1 and front_matter:
                lines = front_matter.splitlines()
            for n, line in enumerate(lines):
                c.drawString(72, 720 - 16 * n, line)
        c.showPage()
    c.save()
    reader, writer = PdfReader(str(raw)), PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    if front:
        writer.set_page_label(0, front - 1, style=PageLabelStyle.LOWERCASE_ROMAN)
    writer.set_page_label(front, pages - 1, style=PageLabelStyle.DECIMAL, start=1)
    if outline:
        for n, start in enumerate(range(front, pages, 20), 1):
            chapter = writer.add_outline_item(title=f"Chapter {n}: Topic {n}", page_number=start)
            writer.add_outline_item(title=f"{n}.1 First section", page_number=start, parent=chapter)
            writer.add_outline_item(title=f"{n}.2 Second section", page_number=min(start + 10, pages - 1),
                                    parent=chapter)
    meta = {}
    if title:
        meta["/Title"] = title
    if author:
        meta["/Author"] = author
    if meta:
        writer.add_metadata(meta)
    if encrypt:
        writer.encrypt(encrypt)
    with open(path, "wb") as fh:
        writer.write(fh)
    raw.unlink(missing_ok=True)
    return path


def make_epub(path: str | Path, chapters: list[str], *, title: str = "Open Immunology", drm: bool = False) -> Path:
    path = Path(path)
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:'
                   'tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type='
                   '"application/oebps-package+xml"/></rootfiles></container>')
        items = "".join(f'<item id="c{i}" href="text/ch{i}.xhtml" media-type="application/xhtml+xml"/>'
                        for i in range(len(chapters)))
        spine = "".join(f'<itemref idref="c{i}"/>' for i in range(len(chapters)))
        z.writestr("OEBPS/content.opf", '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version='
                   '"3.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                   f'<dc:title>{title}</dc:title><dc:creator>A. Author</dc:creator><dc:identifier>urn:isbn:978-1-'
                   f'947172-00-0</dc:identifier><dc:language>en</dc:language></metadata><manifest>{items}</manifest>'
                   f'<spine>{spine}</spine></package>')
        for i, c in enumerate(chapters):
            z.writestr(f"OEBPS/text/ch{i}.xhtml", f"<html><body><h1>Chapter {i + 1}</h1><p>{c}</p></body></html>")
        if drm:
            z.writestr("META-INF/encryption.xml", '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:'
                       'container" xmlns:enc="http://www.w3.org/2001/04/xmlenc#"><enc:EncryptedData><enc:Encryption'
                       'Method Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/></enc:EncryptedData>'
                       '</encryption>')
    path.write_bytes(b.getvalue())
    return path
