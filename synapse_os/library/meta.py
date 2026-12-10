"""Bibliographic details of a book, read from the file itself, and how to cite it.

Nothing here is guessed or looked up: a detail is reported only when the file says it (the PDF's own metadata, an
EPUB's package file, or the front matter: title page, copyright page). Each detail records where it came from, so
the book's note can say "from the copyright page" and you can check it. A detail that is not in the file is simply
missing, and the citation says so rather than inventing it.
"""

from __future__ import annotations

import re
from typing import Any

GENERIC_TITLE = re.compile(r"^(microsoft (word|powerpoint|excel)\b.*|powerpoint presentation|untitled\b.*|document\d*"
                           r"|.*\.(docx?|pdf|tex|indd|epub|pptx?|rtf|odt))$", re.I)
ISBN13 = re.compile(r"(?<![\d-])97[89](?:[- ]?\d){10}(?![\d])")
ISBN10 = re.compile(r"ISBN(?:-10)?[:\s]*((?:\d[- ]?){9}[\dXx])(?![\d])", re.I)
DOI = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>]+)", re.I)
YEAR_LINE = re.compile(r"(?:©|\(c\)|copyright)\s*(?:[^\d\n]{0,24})?((?:19|20)\d{2})", re.I)
HOLDER = re.compile(r"(?:©|\(c\)|(?i:copyright))\s*(?:©|\(c\))?\s*(?:19|20)\d{2}\s+"
                    r"([A-Z][A-Za-z0-9&.,' -]{2,60}?)(?:[.\n]|\s{2,}|$)")
PUBLISHER = re.compile(r"(?:^|\n)\s*(?:published by|publisher)\s*[:\-]?\s*([^\n]{3,90})", re.I)
CC = re.compile(r"CC[ -]BY(?:[- ](?:NC|SA|ND))*(?:[ -]\d\.\d)?", re.I)
CC_LONG = re.compile(r"Creative\s+Commons\s+Attribution(?P<mods>(?:[- ]+(?:Non-?Commercial|ShareAlike|Share\s?Alike|"
                     r"No\s?Derivs|NoDerivatives))*)(?:[^.\n]{0,40}?(?P<ver>\d\.\d))?", re.I)
EDITION = re.compile(r"\b((?:\d+(?:st|nd|rd|th)|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)\s+"
                     r"edition)\b", re.I)
FORMATS = ("hardcover", "paperback", "digital", "pdf", "ebook", "e-book", "print", "epub")


def isbn13_ok(digits: str) -> bool:
    if len(digits) != 13 or not digits.isdigit():
        return False
    total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(digits[:12]))
    return (10 - total % 10) % 10 == int(digits[12])


def isbn10_ok(digits: str) -> bool:
    if len(digits) != 10 or not re.fullmatch(r"\d{9}[\dX]", digits):
        return False
    total = sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(digits))
    return total % 11 == 0


def find_isbns(text: str) -> list[dict]:
    """Valid ISBNs in ``text`` (the check digit is verified, so a random digit run is not taken for one), each with
    the format printed beside it when there is one ("Hardcover", "Paperback", "Digital")."""
    found: dict[str, dict] = {}
    for m in ISBN13.finditer(text):
        digits = re.sub(r"[- ]", "", m.group(0))
        if isbn13_ok(digits) and digits not in found:
            line_end = text.find("\n", m.end())
            line = text[max(0, text.rfind("\n", 0, m.start()) + 1):(line_end if line_end != -1 else len(text))]
            fmt = next((f for f in FORMATS if f in line.lower()), None)
            found[digits] = {"isbn": digits, "format": fmt}
    for m in ISBN10.finditer(text):
        digits = re.sub(r"[- ]", "", m.group(1)).upper()
        if isbn10_ok(digits) and digits not in found:
            found[digits] = {"isbn": digits, "format": None}
    return list(found.values())


def pick_isbn(isbns: list[dict]) -> dict | None:
    """The identifier of the copy SYNAPSE holds: a digital or PDF ISBN when the book lists several."""
    for wanted in ("digital", "pdf", "ebook", "e-book", "epub"):
        for item in isbns:
            if item["format"] == wanted:
                return item
    return isbns[0] if isbns else None


def find_license(text: str) -> tuple[str, str] | None:
    """(code, the words found) for a Creative Commons licence stated in the text. When the text states it more than
    once, the most specific statement (the one with a version) wins."""
    found: list[tuple[str, str]] = []
    for m in CC.finditer(text):
        tokens = re.findall(r"BY|NC|SA|ND|\d\.\d", m.group(0).upper())
        terms = "-".join(t for t in tokens if t in ("BY", "NC", "SA", "ND"))
        version = next((t for t in tokens if t[0].isdigit()), None)
        found.append((f"CC {terms}" + (f" {version}" if version else ""), m.group(0).strip()))
    for m in CC_LONG.finditer(text):
        mods = (m.group("mods") or "").lower()
        code = "CC BY" + ("-NC" if "non" in mods else "") + ("-SA" if "share" in mods else "") + (
            "-ND" if "deriv" in mods else "")
        if m.group("ver"):
            code += " " + m.group("ver")
        found.append((code, re.sub(r"\s+", " ", m.group(0)).strip()))
    if not found:
        return None
    versioned = [f for f in found if re.search(r"\d\.\d", f[0])]
    return (versioned or found)[0]


def _clean(value: Any, limit: int = 300) -> str | None:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit] if text else None


def _split_authors(raw: str | None) -> list[str]:
    if not raw:
        return []
    parts = re.split(r"\s*(?:;|\band\b|&|\n)\s*", raw)
    return [p.strip() for p in parts if p.strip()][:40]


def detect(info: dict, filename: str) -> dict:
    """The details of a book: ``{"fields": {...}, "from": {field: where it was found}}``.

    ``info`` is what the reader returned when it opened the document (metadata, first pages)."""
    meta = info.get("metadata") or {}
    first = "\n".join(info.get("first_pages") or [])
    fields: dict[str, Any] = {}
    origin: dict[str, str] = {}

    title = _clean(meta.get("title"))
    if title and not GENERIC_TITLE.match(title):
        fields["title"] = title
        origin["title"] = "the file's own metadata"
    authors = info.get("authors") or _split_authors(meta.get("author"))
    if authors:
        fields["authors"] = [str(a)[:120] for a in authors][:40]
        origin["authors"] = "the file's own metadata"
    for key, label in (("publisher", "publisher"), ("language", "language")):
        if _clean(meta.get(key)):
            fields[key] = _clean(meta.get(key), 120)
            origin[key] = "the file's own metadata"
    if _clean(meta.get("rights")):
        fields["rights"] = _clean(meta["rights"], 400)
        origin["rights"] = "the file's own metadata"

    isbns = find_isbns(first)
    if info.get("isbn") and isbn13_ok(str(info["isbn"])) or (info.get("isbn") and isbn10_ok(str(info["isbn"]).upper())):
        isbns.insert(0, {"isbn": str(info["isbn"]).upper(), "format": None})
    chosen = pick_isbn(isbns)
    if chosen:
        fields["isbn"] = chosen["isbn"]
        origin["isbn"] = "the book's own metadata" if info.get("isbn") == chosen["isbn"] else "its front matter"
        others = [i for i in isbns if i["isbn"] != chosen["isbn"]]
        if others:
            fields["other_isbns"] = [({"isbn": i["isbn"], "format": i["format"]}) for i in others][:6]
    doi_text = info.get("doi") or (DOI.search(first).group(1).rstrip(".,;)") if DOI.search(first) else None)
    if doi_text:
        fields["doi"] = str(doi_text)
        origin["doi"] = "the book's own metadata" if info.get("doi") else "its front matter"

    year = YEAR_LINE.search(first)
    if year:
        fields["year"] = int(year.group(1))
        origin["year"] = "the copyright line"
    elif meta.get("published") and re.match(r"\d{4}", str(meta["published"])):
        fields["year"] = int(str(meta["published"])[:4])
        origin["year"] = "the file's own metadata"
    holder = HOLDER.search(first)
    if holder:
        fields["copyright_holder"] = _clean(holder.group(1).strip(" ,"), 80)
        origin["copyright_holder"] = "the copyright line"
    if "publisher" not in fields:
        pub = PUBLISHER.search(first)
        if pub:
            fields["publisher"] = _clean(pub.group(1), 120)
            origin["publisher"] = "its front matter"
    edition = EDITION.search(first)
    if edition:
        fields["edition"] = edition.group(1).lower()
        origin["edition"] = "its front matter"
    lic = find_license(first) or (find_license(fields["rights"]) if fields.get("rights") else None)
    if lic:
        fields["license"] = lic[0]
        origin["license"] = "its front matter" if first else "the file's own metadata"
    if "title" not in fields:
        stem = re.sub(r"[_]+", " ", re.sub(r"\.[A-Za-z0-9]{2,5}$", "", filename)).strip()
        fields["title"] = stem[:200] or "Untitled document"
        origin["title"] = "the file name (the file has no title of its own)"
    return {"fields": fields, "from": origin}


def citation(fields: dict) -> str:
    """A plain reference line made only of what the file states. Missing details are named, not invented."""
    authors = fields.get("authors") or []
    holder = fields.get("copyright_holder")
    who = (", ".join(authors[:6]) + (" et al." if len(authors) > 6 else "")) if authors else (holder or "")
    year = fields.get("year")
    head = (f"{who} ({year})." if year else f"{who}.") if who else (f"({year})." if year else "")
    title = fields.get("title") or "Untitled"
    body = title + (f", {fields['edition']}" if fields.get("edition") else "") + "."
    publisher = fields.get("publisher") or (holder if holder and holder != who else None)
    ids = []
    if fields.get("isbn"):
        ids.append(f"ISBN {fields['isbn']}")
    if fields.get("doi"):
        ids.append(f"https://doi.org/{fields['doi']}")
    text = " ".join(x for x in (head, body, f"{publisher}." if publisher else "", ". ".join(ids) + "." if ids else "")
                    if x)
    missing = [name for name, present in (("authors", bool(authors or holder)), ("year", bool(year)),
                                          ("publisher", bool(fields.get("publisher") or holder))) if not present]
    if missing:
        text += f" [not stated in the file: {', '.join(missing)}]"
    return text


def sections_from_outline(outline: list[dict], pages: int, *, max_level: int = 1) -> list[dict]:
    """Chapters and sections for the contents list: each bookmark owns the pages up to the next bookmark of the same
    or a higher level. Bookmarks are cut at ``max_level`` (0 = chapters, 1 = chapters and sections)."""
    items = [o for o in outline if 0 <= o.get("page", -1) < pages and o.get("level", 0) <= max_level]
    items.sort(key=lambda o: (o["page"], o["level"]))
    out: list[dict] = []
    for n, item in enumerate(items):
        end = pages
        for later in items[n + 1:]:
            if later["level"] <= item["level"] and later["page"] > item["page"]:
                end = later["page"]
                break
            if later["level"] <= item["level"] and later["page"] == item["page"] and later is not item:
                end = later["page"] + 1 if later["page"] + 1 <= pages else pages
                break
        out.append({"ord": n, "title": item["title"], "level": item["level"], "start": item["page"],
                    "end": max(item["page"] + 1, min(end, pages))})
    return out


def sections_by_size(pages: int, size: int = 25) -> list[dict]:
    """When the book has no usable outline: even stretches of pages."""
    return [{"ord": n, "title": f"Pages {start + 1}–{min(start + size, pages)}", "level": 0, "start": start,
             "end": min(start + size, pages)} for n, start in enumerate(range(0, pages, size))]


def page_name(label: str | None, index: int, kind: str = "pdf") -> str:
    """How a page is named in a citation: its printed label when the book has one, otherwise its position.
    (An EPUB has chapters, not pages, so its units are named by chapter.)"""
    if kind == "epub":
        return f"chapter {index + 1}"
    if label and str(label) != str(index + 1):
        return f"p. {label} (PDF page {index + 1})"
    return f"p. {index + 1}"
