"""Pre-flight inspection of one PDF (named preflight to stay clear of the stdlib inspect module): is it sound, is it scanned, how sharp is it, is it risky to open.

Used before a comparison starts (upload validation + the "Check files" step in the UI) so the user hears about a
corrupted, locked, scanned or low-resolution file *before* waiting for a result that cannot be trusted.
"""
from __future__ import annotations

import os
import shutil
import statistics

import pikepdf
import pymupdf

TEXT_MIN = 25  # fewer characters than this on a page = "no real text layer"
PAGE_SIZES = {
    "A3": (842, 1191), "A4": (595, 842), "A5": (420, 595), "Letter": (612, 792), "Legal": (612, 1008),
    "Tabloid": (792, 1224),
}


def ocr_available() -> bool:
    return shutil.which("tesseract") is not None


def size_label(w: float, h: float) -> str:
    short, long_ = sorted((w, h))
    for name, (sw, sh) in PAGE_SIZES.items():
        if abs(short - sw) <= 4 and abs(long_ - sh) <= 4:
            return f"{name} {'landscape' if w > h else 'portrait'}"
    return f"{w:.0f}×{h:.0f} pt"


def _raw_checks(path: str) -> tuple[list[str], list[str]]:
    """Header / trailer sanity straight from the bytes."""
    problems: list[str] = []
    warnings: list[str] = []
    size = os.path.getsize(path)
    if size == 0:
        return ["The file is empty (0 bytes)"], warnings
    with open(path, "rb") as f:
        head = f.read(1024)
        f.seek(max(0, size - 2048))
        tail = f.read()
    if b"%PDF-" not in head:
        problems.append("Not a PDF: the %PDF header is missing")
    if b"%%EOF" not in tail:
        warnings.append("The end-of-file marker is missing, so the file may be cut off (incomplete download?)")
    return problems, warnings


def _page_kind(page: pymupdf.Page) -> tuple[str, int, float, list[float]]:
    """-> (kind, characters, image coverage 0..1, effective dpi of the big images).

    kind: digital | scanned | scanned_text (scan with an invisible OCR text layer) | blank
    """
    chars = len(page.get_text("text").strip())
    area = max(page.rect.width * page.rect.height, 1.0)
    cover, dpis = 0.0, []
    try:
        for im in page.get_image_info():
            r = pymupdf.Rect(im["bbox"]) & page.rect
            if r.is_empty:
                continue
            c = r.get_area() / area
            cover = max(cover, c)
            if c >= 0.3 and r.width > 1:
                dpis.append(im["width"] / (r.width / 72.0))
    except Exception:  # noqa: BLE001
        pass
    if cover >= 0.6:
        if chars < TEXT_MIN:
            return "scanned", chars, cover, dpis
        invisible = 0
        try:
            total = 0
            for t in page.get_texttrace():
                n = len(t.get("chars", ()))
                total += n
                if t.get("type") == 3:  # render mode 3 = invisible text (OCR layer)
                    invisible += n
            if total and invisible / total > 0.6:
                return "scanned_text", chars, cover, dpis
        except Exception:  # noqa: BLE001
            pass
        return "digital", chars, cover, dpis
    if chars < TEXT_MIN and cover < 0.05:
        return "blank", chars, cover, dpis
    return "digital", chars, cover, dpis


def _risk(path: str) -> dict:
    out = {"javascript": False, "launch": False, "attachments": 0}
    try:
        with pymupdf.open(path) as d:
            out["attachments"] = d.embfile_count()
        with pikepdf.open(path) as pdf:
            names = pdf.Root.get("/Names")
            if names is not None and "/JavaScript" in names:
                out["javascript"] = True
            for obj in pdf.objects:
                if isinstance(obj, pikepdf.Dictionary):
                    s = obj.get("/S")
                    if s == pikepdf.Name("/JavaScript") or "/JS" in obj:
                        out["javascript"] = True
                    if s == pikepdf.Name("/Launch"):
                        out["launch"] = True
    except Exception:  # noqa: BLE001
        pass
    return out


def inspect_pdf(path: str, name: str = "", max_pages: int | None = None) -> dict:
    """Open the PDF, touch every page and report on soundness, scan status, resolution and risky content."""
    r: dict = {
        "name": name or os.path.basename(path), "size_bytes": os.path.getsize(path), "pages": 0,
        "status": "ok",  # ok | warning | corrupted | blocked
        "problems": [], "warnings": [], "bad_pages": [], "encrypted": False, "repaired": False,
        "kind": "digital", "scanned_pages": [], "searchable_scan": False, "effective_dpi": None,
        "resolution": "n/a", "match_quality": "perfect", "match_note": "", "page_width": None, "page_height": None,
        "size_label": "", "uniform_size": True, "page_sizes": [], "risk": {}, "ocr_available": ocr_available(),
    }
    problems, warnings = _raw_checks(path)
    r["problems"], r["warnings"] = list(problems), list(warnings)

    doc = None
    try:
        doc = pymupdf.open(path)
    except Exception as e:  # noqa: BLE001
        r["problems"].append(f"The file cannot be opened ({type(e).__name__}); it is damaged or not a real PDF")
    if doc is not None:
        try:
            if doc.needs_pass:
                r["encrypted"] = True
                r["status"] = "blocked"
                r["problems"].append("The PDF is password protected. Remove the password and upload it again")
            else:
                r["pages"] = len(doc)
                r["encrypted"] = bool(doc.is_encrypted)
                if getattr(doc, "is_repaired", False):
                    r["repaired"] = True
                    r["warnings"].append("The internal index of this PDF was broken and had to be repaired to read it")
                if r["pages"] == 0:
                    r["problems"].append("The PDF has no pages")
                elif max_pages and r["pages"] > max_pages:
                    r["problems"].append(f"{r['pages']} pages is over the limit of {max_pages} pages per PDF")
                else:
                    _scan_pages(doc, r)
        except Exception as e:  # noqa: BLE001
            r["problems"].append(f"Reading the pages failed ({type(e).__name__}: {e})")
        finally:
            doc.close()

    # a second opinion on the file structure (only meaningful when pymupdf could open it)
    if r["pages"] and not r["problems"]:
        try:
            with pikepdf.open(path) as pdf:
                check = getattr(pdf, "check_pdf_syntax", None) or pdf.check
                found = [str(x) for x in check()][:3]
                if found:
                    r["warnings"].append("Structure problems: " + "; ".join(found))
        except Exception as e:  # noqa: BLE001
            if not r["repaired"]:
                r["warnings"].append(f"The PDF structure is not fully valid ({type(e).__name__}); it opened after recovery")
        r["risk"] = _risk(path)
        if r["risk"].get("launch"):
            r["warnings"].append("Contains a Launch action that can start other programs")
        if r["risk"].get("javascript"):
            r["warnings"].append("Contains embedded JavaScript")
        if r["risk"].get("attachments"):
            r["warnings"].append(f"Contains {r['risk']['attachments']} embedded file(s)")

    if r["problems"]:
        r["status"] = "blocked" if r["status"] == "blocked" else "corrupted"
        if r["problems"] and "over the limit" in r["problems"][0]:
            r["status"] = "blocked"
        r["match_quality"], r["match_note"] = "poor", "This file cannot be compared."
    elif r["warnings"]:
        r["status"] = "warning"
    return r


def _scan_pages(doc: pymupdf.Document, r: dict) -> None:
    kinds: list[str] = []
    dpis: list[float] = []
    sizes: list[tuple[float, float]] = []
    for i, page in enumerate(doc, start=1):
        try:
            # rendering a tiny thumbnail proves the page content stream is readable
            page.get_pixmap(matrix=pymupdf.Matrix(0.08, 0.08), colorspace=pymupdf.csGRAY, alpha=False)
            kind, _chars, _cover, page_dpis = _page_kind(page)
        except Exception:  # noqa: BLE001
            r["bad_pages"].append(i)
            kinds.append("digital")
            sizes.append((page.rect.width, page.rect.height))
            continue
        kinds.append(kind)
        sizes.append((round(page.rect.width, 1), round(page.rect.height, 1)))
        if kind in ("scanned", "scanned_text"):
            dpis += page_dpis
    if r["bad_pages"]:
        shown = ", ".join(map(str, r["bad_pages"][:8]))
        r["problems"].append(f"Page(s) {shown} are damaged and cannot be read")

    r["page_sizes"] = [list(s) for s in sizes]
    r["page_width"], r["page_height"] = sizes[0]
    r["size_label"] = size_label(*sizes[0])
    r["uniform_size"] = all(abs(w - sizes[0][0]) < 2 and abs(h - sizes[0][1]) < 2 for w, h in sizes)

    scanned = [i for i, k in enumerate(kinds, 1) if k in ("scanned", "scanned_text")]
    r["scanned_pages"] = scanned
    r["searchable_scan"] = bool(scanned) and all(kinds[i - 1] == "scanned_text" for i in scanned)
    n = len(kinds)
    if not scanned:
        r["kind"] = "blank" if all(k == "blank" for k in kinds) else "digital"
    elif len(scanned) == n:
        r["kind"] = "scanned_text" if r["searchable_scan"] else "scanned"
    else:
        r["kind"] = "mixed"
    if dpis:
        r["effective_dpi"] = round(statistics.median(dpis))
        d = r["effective_dpi"]
        r["resolution"] = "high" if d >= 250 else "medium" if d >= 150 else "low" if d >= 100 else "very_low"
    _grade(r)


def _grade(r: dict) -> None:
    """How suitable is this file for a trustworthy comparison?"""
    ocr = r["ocr_available"]
    res, dpi, kind = r["resolution"], r["effective_dpi"], r["kind"]
    if kind == "blank":
        r["match_quality"], r["match_note"] = "fair", "Every page looks blank, so there is nothing to compare."
    elif kind == "digital":
        r["match_quality"] = "perfect"
        r["match_note"] = "Digital PDF with real text. Ideal for text, format and layout matching."
    elif kind == "scanned_text":
        r["match_quality"] = "good" if res in ("high", "medium") else "fair"
        r["match_note"] = (f"Scanned PDF at about {dpi} DPI with a hidden OCR text layer. Text matching works but "
                           "can contain recognition errors; the visual comparison is the most reliable part.")
    else:  # scanned / mixed without text layer
        ocr_hint = "OCR will be switched on automatically." if ocr else \
            "Install Tesseract OCR to compare the text, otherwise only the visual comparison is used."
        if res == "high":
            r["match_quality"] = "good"
            r["match_note"] = f"Scanned at about {dpi} DPI (sharp). {ocr_hint}"
        elif res == "medium":
            r["match_quality"] = "fair"
            r["match_note"] = f"Scanned at about {dpi} DPI (acceptable). Small text may be misread. {ocr_hint}"
        else:
            r["match_quality"] = "poor"
            r["match_note"] = (f"Scanned at only {dpi or 'unknown'} DPI (low). Results will be unreliable. "
                               "Rescan at 200 to 300 DPI.")
        if kind == "mixed":
            r["match_note"] = f"{len(r['scanned_pages'])} of {r['pages']} pages are scans. " + r["match_note"]


def compare_pair(a: dict, b: dict) -> dict:
    """Do the two PDFs line up well enough to compare? Pages, size, and what to do if they do not."""
    out: dict = {"ref_pages": a["pages"], "test_pages": b["pages"], "same_page_count": a["pages"] == b["pages"],
                 "difference": abs(a["pages"] - b["pages"]), "ref_size": a["size_label"], "test_size": b["size_label"],
                 "same_page_size": True, "blockers": [], "options": [], "can_compare": True}
    for who, x in (("Reference", a), ("Candidate", b)):
        if x["status"] in ("corrupted", "blocked"):
            out["blockers"].append(f"{who}: {x['problems'][0] if x['problems'] else 'cannot be read'}")
    out["can_compare"] = not out["blockers"]
    if a["page_width"] and b["page_width"]:
        out["same_page_size"] = (abs(a["page_width"] - b["page_width"]) < 2 and abs(a["page_height"] - b["page_height"]) < 2
                                 and a["uniform_size"] and b["uniform_size"])
    if out["can_compare"] and not out["same_page_count"]:
        n = min(a["pages"], b["pages"])
        out["options"] = [
            {"mode": "start", "label": f"Compare from the start (first {n} pages)", "ref": f"1-{n}", "test": f"1-{n}"},
            {"mode": "end", "label": f"Compare from the end (last {n} pages)",
             "ref": f"{a['pages'] - n + 1}-{a['pages']}", "test": f"{b['pages'] - n + 1}-{b['pages']}"},
            {"mode": "auto", "label": "Match pages automatically by their content", "ref": "", "test": ""},
            {"mode": "custom", "label": "Choose the pages myself", "ref": "", "test": ""},
        ]
    return out
