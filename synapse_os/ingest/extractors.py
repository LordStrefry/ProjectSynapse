"""Local text extraction for every supported file type. Nothing here contacts the network.

Each extractor returns an :class:`Extracted` with the text (per page/slide where the format has
pages), format metadata, and for spreadsheets a deterministic column profile, so numerical data is
described from the numbers themselves rather than by a language model.
"""

from __future__ import annotations

import csv
import io
import json
import re
import statistics
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

MAX_PAGES = 2000
MAX_TEXT = 3_000_000
MAX_ZIP_UNCOMPRESSED = 600 * 1024 * 1024
MAX_ROWS_PROFILED = 200_000

CODE_LANGS = {
    ".py": "python", ".r": "r", ".sas": "sas", ".sql": "sql", ".js": "javascript", ".ts": "typescript",
    ".tsx": "tsx", ".jsx": "jsx", ".java": "java", ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp", ".cs": "csharp",
    ".go": "go", ".rs": "rust", ".rb": "ruby", ".php": "php", ".sh": "bash", ".ps1": "powershell", ".m": "matlab",
    ".jl": "julia", ".do": "stata", ".kt": "kotlin", ".swift": "swift", ".scala": "scala", ".lua": "lua",
    ".yaml": "yaml", ".yml": "yaml", ".toml": "toml", ".ini": "ini", ".rmd": "rmarkdown", ".qmd": "quarto",
}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".tif", ".tiff", ".bmp"}
TEXT_EXTS = {".txt", ".text", ".log"}
MARKDOWN_EXTS = {".md", ".markdown"}
SUPPORTED = ({".pdf", ".docx", ".pptx", ".xlsx", ".xlsm", ".csv", ".tsv", ".html", ".htm", ".json", ".bib", ".ris",
              ".ipynb", ".epub"} | set(CODE_LANGS) | IMAGE_EXTS | TEXT_EXTS | MARKDOWN_EXTS)
EPUB_MAX_CHAPTER = 8 * 1024 * 1024  # bytes of one chapter file read from a book
IDENTIFIER_COLUMNS = re.compile(
    r"^(?:.*[_\s-])?(?:ssn|social[_\s-]?security|mrn|medical[_\s-]?record|patient[_\s-]?(?:id|name)|participant[_\s-]?"
    r"(?:id|name)|subject[_\s-]?name|first[_\s-]?name|last[_\s-]?name|surname|full[_\s-]?name|dob|date[_\s-]?of[_\s-]?"
    r"birth|birth[_\s-]?date|address|street|zip(?:code)?|postal[_\s-]?code|phone|telephone|email|e-mail|"
    r"credit[_\s-]?card|card[_\s-]?(?:number|no)|ccn|account[_\s-]?(?:number|no)|(?:driver'?s?[_\s-]?)?licen[cs]e[_\s-]?"
    r"(?:number|no)|(?:medicaid|medicare|insurance|member|policy|beneficiary)[_\s-]?(?:id|number|no))(?:[_\s-].*)?$",
    re.I)
SENSITIVE_SCAN_VALUES = 20_000


from ..sentinel import scan_sensitive  # noqa: E402 - after the constants it may use


class UnsupportedFile(ValueError):
    pass


@dataclass
class Extracted:
    kind: str
    text: str = ""
    pages: list[str] | None = None
    page_label: str = "page"
    title: str | None = None
    metadata: dict = field(default_factory=dict)
    tables: list[dict] = field(default_factory=list)
    records: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    language: str | None = None

    @property
    def char_count(self) -> int:
        return len(self.text)


def decode_text(data: bytes) -> str:
    encodings = ("utf-16", "utf-8-sig") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",)
    for encoding in encodings:
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    try:
        return data.decode("cp1252")
    except UnicodeDecodeError:
        return data.decode("latin-1", errors="replace")


def _check_zip(data: bytes) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            total = sum(i.file_size for i in zf.infolist())
    except zipfile.BadZipFile as exc:
        raise UnsupportedFile("The file is damaged, or it is not the kind of file its name says.") from exc
    if total > MAX_ZIP_UNCOMPRESSED:
        raise UnsupportedFile("The document expands to an unusually large size and was not opened (possible zip bomb).")


def _clip(text: str, warnings: list[str]) -> str:
    if len(text) > MAX_TEXT:
        warnings.append(f"Text truncated to the first {MAX_TEXT:,} characters.")
        return text[:MAX_TEXT]
    return text


# ---------------------------------------------------------------------------------------------- formats
def extract_pdf(data: bytes) -> Extracted:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    out = Extracted(kind="pdf")
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception as exc:  # noqa: BLE001
                raise UnsupportedFile("The PDF is password-protected; SYNAPSE does not bypass protection.") from exc
        n = len(reader.pages)
    except PdfReadError as exc:
        raise UnsupportedFile(f"The PDF could not be read: {exc}") from exc
    if n > MAX_PAGES:
        out.warnings.append(f"Only the first {MAX_PAGES} of {n} pages were read.")
    pages = []
    for i, page in enumerate(reader.pages[:MAX_PAGES]):
        try:
            pages.append(page.extract_text() or "")
        except Exception as exc:  # noqa: BLE001 - one bad page must not lose the document
            pages.append("")
            out.warnings.append(f"Page {i + 1} could not be read ({type(exc).__name__}).")
    out.pages = [_tidy_pdf_text(p) for p in pages]
    out.text = _clip("\n\n".join(out.pages), out.warnings)
    meta = {}
    try:
        info = reader.metadata or {}
        for key, name in (("/Title", "title"), ("/Author", "author"), ("/Subject", "subject"), ("/Keywords", "keywords"),
                          ("/CreationDate", "created"), ("/Producer", "producer")):
            value = info.get(key)
            if value:
                meta[name] = str(value).strip()
    except Exception:  # noqa: BLE001
        pass
    meta["pages"] = n
    out.metadata = meta
    title = meta.get("title", "")
    if title and not re.match(r"^(microsoft (word|powerpoint)|untitled|document\d*|\S+\.(docx?|pdf|tex))", title, re.I):
        out.title = title
    if sum(len(p.strip()) for p in out.pages) < 40 * max(1, min(n, 5)):
        out.metadata["scanned_suspected"] = True
        reason = ocr_unavailable_reason()
        if reason:
            out.warnings.append(f"Very little text was found: this may be a scanned PDF. It was not read with OCR "
                                f"because {reason}.")
        else:
            empty = [i for i, p in enumerate(out.pages) if len(p.strip()) < 40]
            recognised = ocr_pdf_pages(reader, empty, out.warnings)
            for i, text in recognised.items():
                out.pages[i] = _tidy_pdf_text(text)
            out.metadata["ocr"] = f"Tesseract, {len(recognised)} page(s)"
            out.text = _clip("\n\n".join(out.pages), out.warnings)
            if len(empty) > OCR_MAX_PAGES:
                out.warnings.append(f"OCR was limited to the first {OCR_MAX_PAGES} scanned pages.")
    return out


OCR_MAX_PAGES = 150


def ocr_unavailable_reason() -> str | None:
    """None when local OCR can run; otherwise why it cannot (both parts are optional, free downloads)."""
    try:
        import pytesseract
        from PIL import Image  # noqa: F401
    except ImportError:
        return "optional OCR is not installed (pip install pytesseract Pillow, plus the free Tesseract program)"
    try:
        pytesseract.get_tesseract_version()
    except Exception:  # noqa: BLE001 - binary missing or broken
        return "the Tesseract program was not found (install it and make sure it is on PATH)"
    return None


def ocr_pdf_pages(reader, page_indexes: list[int], warnings: list[str]) -> dict[int, str]:
    """Run Tesseract on the images embedded in the given pages (a scanned page is one image). Local only."""
    import pytesseract

    out: dict[int, str] = {}
    for i in page_indexes[:OCR_MAX_PAGES]:
        try:
            texts = [pytesseract.image_to_string(img.image) for img in reader.pages[i].images]
        except Exception as exc:  # noqa: BLE001 - one unreadable page must not lose the document
            warnings.append(f"OCR failed on page {i + 1} ({type(exc).__name__}).")
            continue
        text = "\n".join(t.strip() for t in texts if t and t.strip())
        if text:
            out[i] = text
    return out


def _tidy_pdf_text(text: str) -> str:
    text = text.replace("­", "")                      # soft hyphens
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)           # words hyphenated across lines
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_docx(data: bytes) -> Extracted:
    import docx

    _check_zip(data)
    document = docx.Document(io.BytesIO(data))
    out = Extracted(kind="docx")
    lines: list[str] = []
    body = document.element.body
    para_map = {p._p: p for p in document.paragraphs}
    table_map = {t._tbl: t for t in document.tables}
    for child in body.iterchildren():
        if child in para_map:
            para = para_map[child]
            text = para.text.strip()
            if not text:
                continue
            style = (para.style.name or "").lower() if para.style is not None else ""
            m = re.match(r"heading (\d)", style)
            if style == "title":
                out.title = out.title or text
                lines.append(f"# {text}")
            elif m:
                lines.append("#" * min(6, int(m.group(1)) + 1) + " " + text)
            elif "list" in style:
                lines.append(f"- {text}")
            else:
                lines.append(text)
        elif child in table_map:
            lines.append(_markdown_table([[c.text.strip() for c in row.cells] for row in table_map[child].rows]))
    out.text = _clip("\n\n".join(lines), out.warnings)
    props = document.core_properties
    out.metadata = {k: str(v) for k, v in (("title", props.title), ("author", props.author), ("created", props.created),
                                           ("subject", props.subject), ("keywords", props.keywords)) if v}
    out.title = out.title or (props.title or None)
    return out


def extract_pptx(data: bytes) -> Extracted:
    from pptx import Presentation

    _check_zip(data)
    deck = Presentation(io.BytesIO(data))
    out = Extracted(kind="pptx", page_label="slide")
    slides = []
    for i, slide in enumerate(deck.slides, 1):
        parts = []
        title = slide.shapes.title.text.strip() if slide.shapes.title is not None and slide.shapes.title.has_text_frame else ""
        if title:
            parts.append(f"### {title}")
            if i == 1:
                out.title = title
        for shape in slide.shapes:
            if shape == slide.shapes.title:
                continue
            if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
                for para in shape.text_frame.paragraphs:
                    text = "".join(run.text for run in para.runs).strip()
                    if text:
                        parts.append(("  " * para.level) + f"- {text}")
            elif getattr(shape, "has_table", False) and shape.has_table:
                parts.append(_markdown_table([[c.text.strip() for c in row.cells] for row in shape.table.rows]))
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip() if slide.notes_slide.notes_text_frame else ""
            if notes:
                parts.append(f"Speaker notes: {notes}")
        slides.append("\n".join(parts))
    out.pages = slides
    out.text = _clip("\n\n".join(f"[Slide {i}]\n{s}" for i, s in enumerate(slides, 1)), out.warnings)
    props = deck.core_properties
    out.metadata = {k: str(v) for k, v in (("title", props.title), ("author", props.author), ("created", props.created))
                    if v}
    out.metadata["slides"] = len(slides)
    out.title = out.title or props.title or None
    return out


def _markdown_table(rows: list[list[str]], max_rows: int = 30) -> str:
    rows = [[re.sub(r"\s+", " ", c).replace("|", "\\|") for c in r] for r in rows if any(c.strip() for c in r)]
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    head, body = rows[0], rows[1:max_rows + 1]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(r) + " |" for r in body]
    if len(rows) - 1 > max_rows:
        lines.append(f"*({len(rows) - 1 - max_rows} more rows not shown)*")
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------- datasets
def _parse_number(value: str) -> float | None:
    v = value.strip().replace(",", "") if value else ""
    if not v or len(v) > 40:
        return None
    try:
        return float(v.rstrip("%"))
    except ValueError:
        return None


def _parse_date(value: str) -> bool:
    v = (value or "").strip()
    if not (6 <= len(v) <= 30):
        return False
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%d/%m/%Y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%d-%b-%Y"):
        try:
            datetime.strptime(v[:len(fmt) + 4], fmt)
            return True
        except ValueError:
            continue
    return False


def profile_table(name: str, header: list[str], rows: list[list[str]], total_rows: int | None = None) -> dict:
    """Deterministic description of a table: column types, missingness and summary statistics."""
    columns = []
    n = len(rows)
    for j, col in enumerate(header):
        values = [(r[j] if j < len(r) else "") for r in rows]
        present = [v for v in values if str(v).strip() not in ("", "NA", "N/A", "na", "null", "NULL", ".", "NaN")]
        info: dict = {"name": col, "missing": n - len(present), "identifier_like": bool(IDENTIFIER_COLUMNS.match(col or ""))}
        found = sorted({f.kind for f in scan_sensitive("\n".join(str(v) for v in present[:SENSITIVE_SCAN_VALUES]))
                        if f.severity == "block"})
        if found:
            info["sensitive"] = found  # identifiers in the values themselves (e.g. social security numbers)
        numbers = [x for x in (_parse_number(str(v)) for v in present) if x is not None]
        if present and len(numbers) >= 0.9 * len(present):
            info["type"] = "numeric"
            info.update({"min": min(numbers), "max": max(numbers), "mean": round(statistics.fmean(numbers), 4),
                         "median": statistics.median(numbers)})
            if len(numbers) > 1:
                info["sd"] = round(statistics.stdev(numbers), 4)
        elif present and sum(_parse_date(str(v)) for v in present[:200]) >= 0.9 * min(len(present), 200):
            info["type"] = "date"
            info["min"], info["max"] = min(map(str, present)), max(map(str, present))
        else:
            counts: dict[str, int] = {}
            for v in present:
                counts[str(v)] = counts.get(str(v), 0) + 1
            unique = len(counts)
            info["unique"] = unique
            info["type"] = "categorical" if unique <= max(20, int(0.05 * max(1, len(present)))) else "text"
            if info["type"] == "categorical":
                info["top"] = sorted(counts.items(), key=lambda kv: -kv[1])[:6]
        columns.append(info)
    return {"name": name, "rows": total_rows if total_rows is not None else n, "profiled_rows": n,
            "columns": columns, "preview": [header] + rows[:8]}


def extract_csv(data: bytes, delimiter: str | None = None) -> Extracted:
    text = decode_text(data)
    out = Extracted(kind="csv")
    sample = text[:20000]
    if delimiter is None:
        try:
            delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
        except csv.Error:
            delimiter = ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    try:
        header = next(reader)
    except StopIteration:
        raise UnsupportedFile("The CSV file is empty.") from None
    rows, total = [], 0
    for row in reader:
        total += 1
        if len(rows) < MAX_ROWS_PROFILED:
            rows.append(row)
    if total > MAX_ROWS_PROFILED:
        out.warnings.append(f"Profiled the first {MAX_ROWS_PROFILED:,} of {total:,} rows.")
    table = profile_table("data", [h.strip() for h in header], rows, total)
    out.tables = [table]
    out.metadata = {"rows": total, "columns": len(header), "delimiter": delimiter}
    out.text = describe_tables(out.tables)
    return out


def extract_xlsx(data: bytes) -> Extracted:
    from openpyxl import load_workbook

    _check_zip(data)
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = Extracted(kind="xlsx", page_label="sheet")
    for ws in wb.worksheets[:30]:
        rows_iter = ws.iter_rows(values_only=True)
        header = None
        rows: list[list[str]] = []
        total = 0
        for row in rows_iter:
            cells = ["" if v is None else (v.isoformat() if hasattr(v, "isoformat") else str(v)) for v in row]
            if header is None:
                if any(c.strip() for c in cells):
                    header = [c.strip() or f"column_{i + 1}" for i, c in enumerate(cells)]
                continue
            if not any(c.strip() for c in cells):
                continue
            total += 1
            if len(rows) < MAX_ROWS_PROFILED:
                rows.append(cells)
        if header:
            out.tables.append(profile_table(ws.title, header, rows, total))
    wb.close()
    if len(wb.worksheets) > 30:
        out.warnings.append("Only the first 30 sheets were read.")
    out.metadata = {"sheets": len(out.tables), "rows": sum(t["rows"] for t in out.tables)}
    out.text = describe_tables(out.tables)
    return out


def describe_tables(tables: list[dict]) -> str:
    parts = []
    for t in tables:
        parts.append(f"Table '{t['name']}': {t['rows']} rows, {len(t['columns'])} columns.")
        for c in t["columns"]:
            parts.append(f"- {c['name']} ({c.get('type')})")
    return "\n".join(parts)


# ---------------------------------------------------------------------------------------------- web / text / code
def extract_html(data: bytes | str, url: str | None = None) -> Extracted:
    from bs4 import BeautifulSoup

    html = data if isinstance(data, str) else decode_text(data)
    soup = BeautifulSoup(html, "html.parser")
    out = Extracted(kind="html")
    meta: dict = {}
    if soup.title and soup.title.string:
        out.title = re.sub(r"\s+", " ", soup.title.string).strip()
    for tag in soup.find_all("meta"):
        key = (tag.get("name") or tag.get("property") or "").lower()
        value = (tag.get("content") or "").strip()
        if not value:
            continue
        if key in ("og:title", "citation_title", "dc.title") and not meta.get("title"):
            meta["title"] = value
        elif key in ("description", "og:description"):
            meta.setdefault("description", value)
        elif key in ("author", "citation_author", "dc.creator"):
            meta.setdefault("authors", []).append(value)
        elif key in ("citation_doi", "dc.identifier") and value.lower().startswith(("10.", "doi:")):
            meta["doi"] = value.removeprefix("doi:")
        elif key in ("citation_publication_date", "article:published_time", "dc.date", "citation_date"):
            meta.setdefault("published", value)
        elif key in ("citation_journal_title", "og:site_name"):
            meta.setdefault("venue", value)
    canonical = soup.find("link", rel="canonical")
    if canonical and canonical.get("href"):
        meta["canonical"] = canonical["href"]
    for bad in soup(["script", "style", "noscript", "iframe", "svg", "form", "nav", "footer", "header", "aside",
                     "button", "input", "select", "template"]):
        bad.decompose()
    root = soup.find("article") or soup.find("main") or soup.body or soup
    lines: list[str] = []
    for el in root.find_all(["h1", "h2", "h3", "h4", "p", "li", "blockquote", "pre", "td", "th", "figcaption"]):
        if el.find_parent(["li", "blockquote", "td", "th"]) is not None and el.name not in ("li",):
            continue
        text = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
        if not text or len(text) < 2:
            continue
        if el.name in ("h1", "h2", "h3", "h4"):
            lines.append("#" * (int(el.name[1]) + 1) + " " + text)
        elif el.name == "li":
            lines.append(f"- {text}")
        elif el.name == "blockquote":
            lines.append(f"> {text}")
        else:
            lines.append(text)
    deduped, seen = [], set()
    for line in lines:
        if line in seen and len(line) < 200:
            continue
        seen.add(line)
        deduped.append(line)
    out.text = _clip("\n\n".join(deduped), out.warnings)
    out.title = meta.get("title") or out.title
    if url:
        meta["url"] = url
    out.metadata = meta
    return out


def extract_text(data: bytes, ext: str) -> Extracted:
    text = decode_text(data)
    out = Extracted(kind="markdown" if ext in MARKDOWN_EXTS else "text")
    if ext in MARKDOWN_EXTS and text.startswith("---"):
        end = text.find("\n---", 3)
        if 0 < end < 5000:
            text = text[end + 4:].lstrip("\n")
    m = re.search(r"^#\s+(.+)$", text, re.M)
    out.title = m.group(1).strip() if m else None
    out.text = _clip(text, out.warnings)
    return out


def extract_code(data: bytes, ext: str, name: str) -> Extracted:
    text = decode_text(data)
    lang = CODE_LANGS.get(ext, "")
    out = Extracted(kind="code", language=lang, title=name)
    symbols = []
    patterns = {
        "python": r"^\s*(?:async\s+)?(?:def|class)\s+([A-Za-z_]\w*)",
        "r": r"^\s*([A-Za-z_.][\w.]*)\s*(?:<-|=)\s*function\b",
        "sas": r"^\s*(?:%macro\s+(\w+)|proc\s+(\w+))",
        "sql": r"^\s*create\s+(?:or\s+replace\s+)?(?:table|view|function|procedure)\s+([\w.\"]+)",
        "javascript": r"^\s*(?:export\s+)?(?:async\s+)?(?:function\s+(\w+)|class\s+(\w+)|const\s+(\w+)\s*=\s*\()",
        "typescript": r"^\s*(?:export\s+)?(?:async\s+)?(?:function\s+(\w+)|class\s+(\w+)|interface\s+(\w+)|type\s+(\w+))",
    }
    pattern = patterns.get(lang)
    if pattern:
        for m in re.finditer(pattern, text, re.M | re.I):
            name_found = next((g for g in m.groups() if g), None)
            if name_found and name_found not in symbols:
                symbols.append(name_found)
    out.metadata = {"language": lang, "lines": text.count("\n") + 1, "symbols": symbols[:200]}
    out.text = _clip(text, out.warnings)
    return out


def extract_notebook(data: bytes) -> Extracted:
    nb = json.loads(decode_text(data))
    out = Extracted(kind="code", language=(nb.get("metadata", {}).get("kernelspec", {}) or {}).get("language", "python"))
    parts = []
    for cell in nb.get("cells", [])[:2000]:
        source = "".join(cell.get("source", [])) if isinstance(cell.get("source"), list) else str(cell.get("source", ""))
        if cell.get("cell_type") == "markdown":
            parts.append(source)
        elif cell.get("cell_type") == "code":
            parts.append(f"```{out.language}\n{source}\n```")
    out.text = _clip("\n\n".join(parts), out.warnings)
    out.metadata = {"cells": len(nb.get("cells", [])), "language": out.language}
    return out


def extract_image(data: bytes, ext: str) -> Extracted:
    out = Extracted(kind="image")
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as img:
            out.metadata = {"width": img.width, "height": img.height, "format": img.format}
            reason = ocr_unavailable_reason()
            if reason:
                out.warnings.append(f"No text was extracted from the image because {reason}.")
            else:
                import pytesseract

                try:
                    out.text = pytesseract.image_to_string(img)[:MAX_TEXT]
                    out.metadata["ocr"] = "Tesseract"
                except Exception as exc:  # noqa: BLE001
                    out.warnings.append(f"OCR could not run ({type(exc).__name__}); the image was stored without text.")
    except ImportError:
        out.warnings.append("Image stored without analysis (Pillow is not installed).")
    except Exception as exc:  # noqa: BLE001
        raise UnsupportedFile(f"The image could not be opened: {exc}") from exc
    return out


# ---------------------------------------------------------------------------------------------- bibliographies
def parse_bibtex(text: str) -> list[dict]:
    entries = []
    for m in re.finditer(r"@(\w+)\s*\{\s*([^,\s]*)\s*,", text):
        kind = m.group(1).lower()
        if kind in ("comment", "string", "preamble"):
            continue
        start = m.end()
        depth, i = 1, start
        while i < len(text) and depth:
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
            i += 1
        body = text[start:i - 1]
        fields: dict[str, str] = {}
        for fm in re.finditer(r"(\w+)\s*=\s*", body):
            key = fm.group(1).lower()
            j = fm.end()
            if j < len(body) and body[j] == "{":
                d, k = 1, j + 1
                while k < len(body) and d:
                    d += {"{": 1, "}": -1}.get(body[k], 0)
                    k += 1
                value = body[j + 1:k - 1]
            elif j < len(body) and body[j] == '"':
                k = body.find('"', j + 1)
                value = body[j + 1:k if k > 0 else len(body)]
            else:
                vm = re.match(r"[^,\n]+", body[j:])
                value = vm.group(0) if vm else ""
            fields.setdefault(key, re.sub(r"\s+", " ", value.replace("{", "").replace("}", "")).strip())
        authors = [a.strip() for a in re.split(r"\s+and\s+", fields.get("author", "")) if a.strip()]
        year = re.search(r"\d{4}", fields.get("year", ""))
        entries.append({"type": kind, "key": m.group(2), "title": fields.get("title", ""), "authors": authors,
                        "year": int(year.group(0)) if year else None,
                        "venue": fields.get("journal") or fields.get("booktitle") or fields.get("publisher"),
                        "doi": fields.get("doi"), "url": fields.get("url"), "abstract": fields.get("abstract"),
                        "pmid": fields.get("pmid"), "keywords": fields.get("keywords")})
    return entries


RIS_MAP = {"TI": "title", "T1": "title", "AU": "authors", "A1": "authors", "PY": "year", "Y1": "year", "JO": "venue",
           "JF": "venue", "T2": "venue", "DO": "doi", "UR": "url", "AB": "abstract", "N2": "abstract", "TY": "type",
           "KW": "keywords", "AN": "pmid"}


def parse_ris(text: str) -> list[dict]:
    entries, current = [], None
    for line in text.splitlines():
        m = re.match(r"^([A-Z][A-Z0-9])  - ?(.*)$", line)
        if not m:
            continue
        tag, value = m.group(1), m.group(2).strip()
        if tag == "TY":
            current = {"type": value.lower(), "authors": [], "keywords": []}
            continue
        if current is None:
            continue
        if tag == "ER":
            year = re.search(r"\d{4}", str(current.get("year") or ""))
            current["year"] = int(year.group(0)) if year else None
            current["keywords"] = ", ".join(current.get("keywords") or [])
            entries.append(current)
            current = None
            continue
        key = RIS_MAP.get(tag)
        if key == "authors":
            current["authors"].append(value)
        elif key == "keywords":
            current["keywords"].append(value)
        elif key and not current.get(key):
            current[key] = value
    return entries


def parse_csl_json(data) -> list[dict] | None:
    """Recognise CSL-JSON (Zotero "CSL JSON" export, Better BibTeX, citeproc): a list of items with a title and
    a CSL ``type`` or ``issued``/``author`` fields. Returns records in the same shape as BibTeX and RIS."""
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list) or not items or not all(isinstance(i, dict) for i in items[:50]):
        return None
    csl_keys = {"issued", "container-title", "author", "DOI", "citation-key", "id"}
    if not all("title" in i and ("type" in i or csl_keys & i.keys()) for i in items[:50]):
        return None
    if any("mapping" in i or "chat_messages" in i for i in items[:5]):
        return None
    entries = []
    for item in items:
        title = _csl_text(item.get("title"))
        if not title:
            continue
        authors = []
        for person in item.get("author") or []:
            if not isinstance(person, dict):
                continue
            name = person.get("literal") or ", ".join(
                p for p in (_csl_text(person.get("family")), _csl_text(person.get("given"))) if p)
            if name:
                authors.append(_csl_text(name))
        year = None
        for key in ("issued", "published-print", "published-online", "created"):
            parts = (item.get(key) or {}).get("date-parts") if isinstance(item.get(key), dict) else None
            raw = str(parts[0][0]) if parts and parts[0] else str((item.get(key) or {}).get("raw", "")
                                                                   if isinstance(item.get(key), dict) else "")
            m = re.search(r"(1[5-9]|20)\d{2}", raw)
            if m:
                year = int(m.group(0))
                break
        pmid = _csl_text(item.get("PMID"))
        keywords = item.get("keyword") or ""
        entries.append({
            "type": _csl_text(item.get("type")).lower() or "article", "title": title, "authors": authors,
            "year": year, "venue": _csl_text(item.get("container-title")) or None,
            "doi": _csl_text(item.get("DOI")) or None, "pmid": pmid if pmid.isdigit() else None,
            "url": _csl_text(item.get("URL")) or None, "abstract": _csl_text(item.get("abstract")) or None,
            "keywords": ", ".join(keywords) if isinstance(keywords, list) else _csl_text(keywords),
        })
    return entries or None


def _csl_text(value) -> str:
    if isinstance(value, list):
        value = value[0] if value else ""
    return re.sub(r"\s+", " ", str(value or "")).strip()


# ---------------------------------------------------------------------------------------------- chat exports
def parse_chat_export(data) -> list[dict] | None:
    """Recognise conversation exports (ChatGPT-style ``mapping`` trees or Claude-style ``chat_messages``)."""
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        return None
    conversations = []
    if "mapping" in data[0]:
        for conv in data:
            nodes = conv.get("mapping") or {}
            messages = []
            for node in nodes.values():
                msg = (node or {}).get("message") or {}
                role = (msg.get("author") or {}).get("role")
                parts = ((msg.get("content") or {}).get("parts")) or []
                text = "\n".join(p for p in parts if isinstance(p, str)).strip()
                if role in ("user", "assistant") and text:
                    messages.append({"role": role, "text": text, "ts": msg.get("create_time") or 0})
            messages.sort(key=lambda m: m["ts"] or 0)
            conversations.append({"title": conv.get("title") or "Imported conversation",
                                  "created": _ts(conv.get("create_time")), "messages": messages, "origin": "chatgpt-export"})
        return conversations
    if "chat_messages" in data[0]:
        for conv in data:
            messages = []
            for msg in conv.get("chat_messages") or []:
                role = {"human": "user", "assistant": "assistant"}.get(msg.get("sender"), msg.get("sender"))
                text = msg.get("text") or "\n".join(c.get("text", "") for c in msg.get("content") or []
                                                    if isinstance(c, dict))
                if role in ("user", "assistant") and text.strip():
                    messages.append({"role": role, "text": text.strip(), "ts": msg.get("created_at")})
            conversations.append({"title": conv.get("name") or "Imported conversation", "created": conv.get("created_at"),
                                  "messages": messages, "origin": "claude-export"})
        return conversations
    return None


def _ts(value) -> str | None:
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if value else None
    except (TypeError, ValueError, OverflowError):
        return None


# ---------------------------------------------------------------------------------------------- EPUB
_OPF_NS = {"opf": "http://www.idpf.org/2007/opf", "dc": "http://purl.org/dc/elements/1.1/",
           "c": "urn:oasis:names:tc:opendocument:xmlns:container"}
# Font obfuscation is part of the EPUB standard and is not DRM; any other encryption of content is.
_FONT_OBFUSCATION = ("http://www.idpf.org/2008/embedding", "http://ns.adobe.com/pdf/enc#RC")


def _xml(data: bytes):
    """Parse a small XML file from a book. Entity declarations are refused (no entity expansion attacks)."""
    import xml.etree.ElementTree as ET

    if b"<!ENTITY" in data[:65536].upper():
        raise UnsupportedFile("The EPUB contains XML entity declarations and was not opened.")
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise UnsupportedFile(f"The EPUB is damaged ({exc}).") from exc


def _epub_drm(zf: zipfile.ZipFile, names: set[str]) -> bool:
    if "META-INF/rights.xml" in names:
        return True
    if "META-INF/encryption.xml" not in names:
        return False
    root = _xml(zf.read("META-INF/encryption.xml"))
    for method in root.iter():
        if method.tag.endswith("EncryptionMethod") and method.get("Algorithm", "") not in _FONT_OBFUSCATION:
            return True
    return False


def read_member(zf: zipfile.ZipFile, name, cap: int) -> bytes:
    """Read one file from an archive, never more than ``cap`` bytes, whatever its header claims."""
    with zf.open(name) as fh:
        data = fh.read(cap + 1)
    if len(data) > cap:
        label = name if isinstance(name, str) else name.filename
        raise UnsupportedFile(f"{label} is larger than {max(1, cap // (1024 * 1024))} MB.")
    return data


def _resolve_href(base: str, href: str) -> str:
    """A manifest href relative to the package file, as a path inside the archive (never outside it)."""
    from urllib.parse import unquote

    parts: list[str] = []
    for seg in (base + unquote(href.split("#", 1)[0])).split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if parts:
                parts.pop()
            continue
        parts.append(seg)
    return "/".join(parts)


def _epub_metadata(opf, out: Extracted) -> dict:
    meta: dict = {}
    md = opf.find("opf:metadata", _OPF_NS)
    if md is None:
        return meta

    def texts(tag: str) -> list[str]:
        return [re.sub(r"\s+", " ", e.text).strip() for e in md.findall(f"dc:{tag}", _OPF_NS) if e.text and e.text.strip()]

    if texts("title"):
        out.title = meta["title"] = texts("title")[0]
    if texts("creator"):
        meta["authors"] = texts("creator")[:30]
    for key, tag in (("publisher", "publisher"), ("published", "date"), ("language", "language"),
                     ("rights", "rights"), ("description", "description")):
        if texts(tag):
            meta[key] = texts(tag)[0][:500]
    for ident in texts("identifier"):
        bare = re.sub(r"^(urn:)?(isbn|doi):", "", ident, flags=re.I)
        digits = re.sub(r"[\s-]", "", bare)
        if re.fullmatch(r"97[89]\d{10}|\d{9}[\dXx]", digits):
            meta.setdefault("isbn", digits)
        elif bare.startswith("10."):
            meta.setdefault("doi", bare)
    return meta


def extract_epub(data: bytes) -> Extracted:
    """An EPUB book: its metadata and the text of its chapters in reading order (one chapter per "page").

    DRM-protected books are refused: SYNAPSE does not remove DRM.
    """
    _check_zip(data)
    out = Extracted(kind="epub", page_label="chapter")
    chapters: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = set(zf.namelist())
        if _epub_drm(zf, names):
            raise UnsupportedFile("This EPUB is protected by DRM. SYNAPSE does not remove DRM; use a DRM-free copy "
                                  "(many open textbooks offer one).")
        if "META-INF/container.xml" not in names:
            raise UnsupportedFile("The file is not an EPUB book (it has no META-INF/container.xml).")
        rootfile = _xml(read_member(zf, "META-INF/container.xml", EPUB_MAX_CHAPTER)).find(".//c:rootfile", _OPF_NS)
        opf_path = rootfile.get("full-path") if rootfile is not None else None
        if not opf_path or opf_path not in names:
            raise UnsupportedFile("The EPUB does not say where its contents are.")
        opf = _xml(read_member(zf, opf_path, EPUB_MAX_CHAPTER))
        base = opf_path.rsplit("/", 1)[0] + "/" if "/" in opf_path else ""
        meta = _epub_metadata(opf, out)
        manifest = {i.get("id"): (i.get("href") or "", i.get("media-type") or "")
                    for i in opf.iterfind("opf:manifest/opf:item", _OPF_NS)}
        total = 0
        for ref in opf.iterfind("opf:spine/opf:itemref", _OPF_NS):
            href, media = manifest.get(ref.get("idref"), ("", ""))
            if media not in ("application/xhtml+xml", "text/html") or not href:
                continue
            path = _resolve_href(base, href)
            if path not in names:
                out.warnings.append(f"A chapter listed in the book is missing: {href}")
                continue
            text = extract_html(read_member(zf, path, EPUB_MAX_CHAPTER)).text.strip()
            if text:
                chapters.append(text)
                total += len(text)
            if len(chapters) >= MAX_PAGES or total > MAX_TEXT:
                out.warnings.append("The book is very long; only its first part was read.")
                break
    if not chapters:
        raise UnsupportedFile("No readable text was found in the EPUB.")
    out.pages = chapters
    out.text = _clip("\n\n".join(chapters), out.warnings)
    meta["chapters"] = len(chapters)
    out.metadata = meta
    out.language = meta.get("language")
    return out


# ---------------------------------------------------------------------------------------------- dispatch
def extract(data: bytes, filename: str) -> Extracted:
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED:
        raise UnsupportedFile(f"'{ext or filename}' files are not supported yet. Supported: "
                              + ", ".join(sorted(e for e in SUPPORTED if len(e) <= 5)))
    if ext == ".pdf":
        if not data.startswith(b"%PDF"):
            raise UnsupportedFile("The file does not look like a PDF.")
        return extract_pdf(data)
    if ext == ".docx":
        return extract_docx(data)
    if ext == ".pptx":
        return extract_pptx(data)
    if ext == ".epub":
        return extract_epub(data)
    if ext in (".xlsx", ".xlsm"):
        return extract_xlsx(data)
    if ext in (".csv", ".tsv"):
        return extract_csv(data, "\t" if ext == ".tsv" else None)
    if ext in (".html", ".htm"):
        return extract_html(data)
    if ext == ".ipynb":
        return extract_notebook(data)
    if ext == ".bib":
        out = Extracted(kind="bibliography", records=parse_bibtex(decode_text(data)))
        out.text = "\n".join(r["title"] for r in out.records)
        return out
    if ext == ".ris":
        out = Extracted(kind="bibliography", records=parse_ris(decode_text(data)))
        out.text = "\n".join(r.get("title", "") for r in out.records)
        return out
    if ext == ".json":
        text = decode_text(data)
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise UnsupportedFile(f"Invalid JSON: {exc}") from exc
        chats = parse_chat_export(parsed)
        if chats is not None:
            out = Extracted(kind="chat-export", records=chats)
            out.text = "\n".join(c["title"] for c in chats)
            return out
        refs = parse_csl_json(parsed)
        if refs is not None:
            out = Extracted(kind="bibliography", records=refs)
            out.text = "\n".join(r["title"] for r in refs)
            return out
        out = Extracted(kind="json", text=_clip(json.dumps(parsed, indent=2, ensure_ascii=False), []))
        return out
    if ext in IMAGE_EXTS:
        return extract_image(data, ext)
    if ext in CODE_LANGS:
        return extract_code(data, ext, Path(filename).name)
    return extract_text(data, ext)
