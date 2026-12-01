"""Page furniture: headers, footers, signatures and watermarks.

Headers and footers are the top / bottom bands of a page. Text differences that fall inside a band are re-labelled
as header / footer issues (so they can be filtered on their own) and logos / images in the bands are compared too.
Signatures (digital signature fields, signature images, typed signature lines) and watermarks (rotated or pale
large text, stamps, background images, layers) are detected in both PDFs and then matched page by page.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

import pikepdf
import pymupdf

from ..schemas import Category as C
from ..schemas import CompareOptions
from ..schemas import Severity as S
from .compare import Comparer, _box, _short
from .extract import DocData

BAND = 0.07  # top / bottom 7 % of the page height (about 0.6 inch on A4 or Letter)
RETAG = {C.text_missing, C.text_extra, C.text_changed, C.font, C.font_size, C.color, C.alignment, C.position, C.spacing}
SIGN_WORDS = re.compile(r"sign(?:ature|ed)?\b|authori[sz]ed|signatory|regards|sincerely|yours (?:faithfully|truly)|"
                        r"director|manager|principal|registrar|stamp|seal", re.I)
SIGN_LINE = re.compile(r"^\s*(?:signature|signed(?: by)?|authori[sz]ed signatory|digitally signed by|sign here)\b", re.I)
UNDERSCORES = re.compile(r"_{6,}|\.{10,}")
WM_WORDS = {"DRAFT", "CONFIDENTIAL", "SAMPLE", "COPY", "VOID", "CANCELLED", "CANCELED", "ORIGINAL", "DUPLICATE", "PAID",
            "APPROVED", "REJECTED", "SPECIMEN", "PREVIEW", "INTERNAL", "FINAL", "NOT FOR DISTRIBUTION", "FOR REVIEW",
            "WATERMARK", "UNOFFICIAL", "TEST", "DEMO"}
RISKY_EXTRA = {"DRAFT", "SAMPLE", "COPY", "VOID", "CANCELLED", "CANCELED", "SPECIMEN", "PREVIEW", "UNOFFICIAL",
               "DUPLICATE", "TEST", "DEMO", "REJECTED"}


def _norm_digits(t: str) -> str:
    return re.sub(r"\d+", "#", " ".join(t.split())).strip().lower()


def _band_of(b: list[float] | tuple, height: float) -> str | None:
    cy = (b[1] + b[3]) / 2
    return "header" if cy < BAND * height else "footer" if cy > (1 - BAND) * height else None


def _center_dist(a, b) -> float:
    return math.hypot((a[0] + a[2]) / 2 - (b[0] + b[2]) / 2, (a[1] + a[3]) / 2 - (b[1] + b[3]) / 2)


def _area(b) -> float:
    return max(b[2] - b[0], 0) * max(b[3] - b[1], 0)


def _lum(rgb: int) -> float:
    r, g, b = (rgb >> 16) & 255, (rgb >> 8) & 255, rgb & 255
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255


# ============================================================================================================
# headers & footers
# ============================================================================================================
def _band_issues(cmp: Comparer, ref: DocData, test: DocData) -> dict[str, int]:
    """Re-label issues that sit inside a header / footer band; text that differs only by digits is minor."""
    counts = {"header": 0, "footer": 0}
    for iss in cmp.issues:
        if iss.category not in RETAG or iss.page < 1:
            continue
        box = iss.bbox_test or iss.bbox_ref
        pages = test.pages if iss.bbox_test else ref.pages
        if not box or iss.page > len(pages):
            continue
        zone = _band_of(box, pages[iss.page - 1].height)
        if not zone:
            continue
        pure_digits = (iss.category == C.text_changed and iss.expected and iss.actual
                       and _norm_digits(iss.expected) == _norm_digits(iss.actual))
        iss.message = f"{zone.capitalize()}: {iss.message[0].lower()}{iss.message[1:]}"
        iss.category = C.header if zone == "header" else C.footer
        if pure_digits:
            iss.severity = S.minor
            iss.message += " (only numbers differ, for example a page number)"
        counts[zone] += 1
    return counts


def _band_images(cmp: Comparer, ref: DocData, test: DocData, o: CompareOptions) -> dict[str, int]:
    """Logos and pictures inside the header / footer bands."""
    counts = {"header": 0, "footer": 0}
    for rp, tp in zip(ref.pages, test.pages):
        pn = rp.number
        for zone, cat in (("header", C.header), ("footer", C.footer)):
            ri = [im for im in rp.image_info if _band_of(im.bbox, rp.height) == zone]
            ti = [im for im in tp.image_info if _band_of(im.bbox, tp.height) == zone]
            left = list(ti)
            for a in ri:
                same = next((b for b in left if a.digest and a.digest == b.digest), None)
                near = next((b for b in left if _center_dist(a.bbox, b.bbox) < max(40, o.pos_tol * 4)), None)
                b = same or near
                if b is None:
                    cmp.add(pn, cat, S.major, f"{zone.capitalize()}: logo or image missing in candidate",
                            _box(a.bbox), None, f"{a.px_w}×{a.px_h}px image")
                    counts[zone] += 1
                    continue
                left.remove(b)
                if a.digest and b.digest and a.digest != b.digest:
                    cmp.add(pn, cat, S.major, f"{zone.capitalize()}: logo or image was replaced",
                            _box(a.bbox), _box(b.bbox), f"{a.px_w}×{a.px_h}px", f"{b.px_w}×{b.px_h}px")
                    counts[zone] += 1
                elif _center_dist(a.bbox, b.bbox) > max(o.pos_tol * 2, 6):
                    cmp.add(pn, cat, S.minor, f"{zone.capitalize()}: logo or image moved",
                            _box(a.bbox), _box(b.bbox))
                    counts[zone] += 1
                else:
                    wa, wb = a.bbox[2] - a.bbox[0], b.bbox[2] - b.bbox[0]
                    if wa and abs(wa - wb) / wa > 0.15:
                        cmp.add(pn, cat, S.minor, f"{zone.capitalize()}: logo or image was resized",
                                _box(a.bbox), _box(b.bbox), f"{wa:.0f}pt wide", f"{wb:.0f}pt wide")
                        counts[zone] += 1
            for b in left:
                cmp.add(pn, cat, S.minor, f"{zone.capitalize()}: extra logo or image in candidate", None, _box(b.bbox))
                counts[zone] += 1
    return counts


def _band_consistency(cmp: Comparer, ref: DocData, test: DocData) -> int:
    """A header / footer that is identical on every reference page should also be identical on every candidate page."""
    n = 0
    for zone, cat in (("header", C.header), ("footer", C.footer)):
        def texts(doc: DocData) -> set[str]:
            out = set()
            for p in doc.pages:
                t = " ".join(l.text for l in p.lines if _band_of(l.bbox, p.height) == zone)
                if t.strip():
                    out.add(_norm_digits(t))
            return out
        tr, tt = texts(ref), texts(test)
        if len(ref.pages) > 1 and len(tr) == 1 and len(tt) > 1:
            cmp.add(0, cat, S.minor, f"{zone.capitalize()} is the same on every reference page but differs between "
                    f"candidate pages ({len(tt)} variants)")
            n += 1
    return n


# ============================================================================================================
# signatures
# ============================================================================================================
@dataclass
class Sig:
    page: int
    bbox: list[float]
    kind: str  # field | image | text
    label: str
    signed: bool | None = None
    digest: str | None = None


def _signed_fields(path: str) -> dict[str, bool]:
    out: dict[str, bool] = {}
    try:
        with pikepdf.open(path) as pdf:
            form = pdf.Root.get("/AcroForm")
            if form is None:
                return out

            def walk(fields):
                for f in fields:
                    if "/Kids" in f:
                        walk(f.Kids)
                    if f.get("/FT") == pikepdf.Name("/Sig"):
                        out[str(f.get("/T", ""))] = "/V" in f
            walk(form.get("/Fields", []))
    except Exception:  # noqa: BLE001
        pass
    return out


def detect_signatures(path: str) -> list[Sig]:
    sigs: list[Sig] = []
    signed = _signed_fields(path)
    with pymupdf.open(path) as doc:
        for pn, page in enumerate(doc, start=1):
            area = max(page.rect.width * page.rect.height, 1)
            try:
                for w in page.widgets() or []:
                    if w.field_type == pymupdf.PDF_WIDGET_TYPE_SIGNATURE:
                        sigs.append(Sig(pn, _box((w.rect.x0, w.rect.y0, w.rect.x1, w.rect.y1)), "field",
                                        w.field_name or "signature field", signed.get(w.field_name or "")))
            except Exception:  # noqa: BLE001
                pass
            lines = []
            for blk in page.get_text("dict")["blocks"]:
                for ln in blk.get("lines", []):
                    t = "".join(s["text"] for s in ln["spans"]).strip()
                    if t:
                        lines.append((t, ln["bbox"]))
            try:
                images = page.get_image_info(hashes=True)
            except Exception:  # noqa: BLE001
                images = []
            for im in images:
                b = im["bbox"]
                w, h = b[2] - b[0], b[3] - b[1]
                if w < 36 or h < 12 or w * h > 0.12 * area or not (1.2 <= w / max(h, 1) <= 9):
                    continue
                if (b[1] + b[3]) / 2 < 0.40 * page.rect.height:
                    continue  # signatures sit in the lower part of a page
                near = any(SIGN_WORDS.search(t) and abs((bb[1] + bb[3]) / 2 - (b[1] + b[3]) / 2) < 90
                           and bb[0] < b[2] + 160 and bb[2] > b[0] - 160 for t, bb in lines)
                if near:
                    dg = im.get("digest") or b""
                    sigs.append(Sig(pn, _box(b), "image", "signature image", None,
                                    dg.hex() if isinstance(dg, bytes) else str(dg)))
            for t, bb in lines:
                if SIGN_LINE.match(t) or (UNDERSCORES.search(t) and any(
                        SIGN_WORDS.search(t2) and abs(bb2[1] - bb[1]) < 40 for t2, bb2 in lines)):
                    if not any(s.kind == "field" and _center_dist(s.bbox, bb) < 40 for s in sigs):
                        sigs.append(Sig(pn, _box(bb), "text", _short(t, 50)))
    return sigs


def _match(a: list[Sig], b: list[Sig]):
    """Pair signatures of the same kind that are close together; returns (pairs, only_a, only_b)."""
    left, pairs, only_a = list(b), [], []
    for s in a:
        cand = [t for t in left if t.kind == s.kind]
        best = min(cand, key=lambda t: _center_dist(s.bbox, t.bbox), default=None)
        if best is not None and _center_dist(s.bbox, best.bbox) < 160:
            left.remove(best)
            pairs.append((s, best))
        else:
            only_a.append(s)
    return pairs, only_a, left


def check_signatures(cmp: Comparer, ref_path: str, test_path: str, pages: int, o: CompareOptions) -> dict:
    rs, ts = detect_signatures(ref_path), detect_signatures(test_path)
    n = 0
    for pn in range(1, pages + 1):
        pairs, miss, extra = _match([s for s in rs if s.page == pn], [s for s in ts if s.page == pn])
        for s in miss:
            cmp.add(pn, C.signature, S.critical, f"Signature missing in candidate ({s.kind}: {s.label})",
                    s.bbox, None, s.label, "not found")
            n += 1
        for s in extra:
            cmp.add(pn, C.signature, S.major, f"Signature added in candidate ({s.kind}: {s.label}), not in the reference",
                    None, s.bbox, "not present", s.label)
            n += 1
        for a, b in pairs:
            if a.kind == "image" and a.digest and b.digest and a.digest != b.digest:
                cmp.add(pn, C.signature, S.major, "Signature image was replaced", a.bbox, b.bbox,
                        "reference signature", "different signature image")
                n += 1
            if a.kind == "field" and a.signed is not None and a.signed != b.signed:
                cmp.add(pn, C.signature, S.critical if a.signed else S.major,
                        "Digital signature is " + ("missing: the reference field is signed, the candidate's is empty"
                                                   if a.signed else "present in the candidate but the reference is unsigned"),
                        a.bbox, b.bbox, "signed" if a.signed else "unsigned", "signed" if b.signed else "unsigned")
                n += 1
            d = _center_dist(a.bbox, b.bbox)
            if d > max(15, o.pos_tol * 6):
                cmp.add(pn, C.signature, S.minor, f"Signature moved by {d:.0f}pt", a.bbox, b.bbox)
                n += 1
            else:
                wa, wb = a.bbox[2] - a.bbox[0], b.bbox[2] - b.bbox[0]
                if wa and abs(wa - wb) / wa > 0.2:
                    cmp.add(pn, C.signature, S.minor, "Signature was resized", a.bbox, b.bbox,
                            f"{wa:.0f}pt wide", f"{wb:.0f}pt wide")
                    n += 1
    return {"reference": len(rs), "candidate": len(ts), "issues": n}


# ============================================================================================================
# watermarks
# ============================================================================================================
@dataclass
class Mark:
    page: int
    kind: str  # text | stamp | image | layer
    text: str
    bbox: list[float]
    angle: float = 0.0


def detect_watermarks(path: str) -> list[Mark]:
    marks: list[Mark] = []
    with pymupdf.open(path) as doc:
        try:
            for cfg in doc.layer_ui_configs() or []:
                if "watermark" in str(cfg.get("text", "")).lower():
                    marks.append(Mark(0, "layer", str(cfg.get("text")), [0, 0, 0, 0]))
        except Exception:  # noqa: BLE001
            pass
        for pn, page in enumerate(doc, start=1):
            area = max(page.rect.width * page.rect.height, 1)
            try:
                for blk in page.get_text("dict")["blocks"]:
                    for ln in blk.get("lines", []):
                        spans = [s for s in ln["spans"] if s["text"].strip()]
                        if not spans:
                            continue
                        dom = max(spans, key=lambda s: s["size"])
                        text = " ".join("".join(s["text"] for s in spans).split())
                        dx, dy = ln.get("dir", (1.0, 0.0))
                        angle = round(math.degrees(math.atan2(-dy, dx)), 1)
                        rotated = abs(angle) > 8 and abs(abs(angle) - 180) > 8
                        pale = _lum(dom["color"]) >= 0.68
                        keyword = text.upper().strip(" .:-") in WM_WORDS
                        if dom["size"] >= 24 and (rotated or pale or (keyword and dom["size"] >= 30)):
                            marks.append(Mark(pn, "text", text.upper(), _box(ln["bbox"]), angle))
            except Exception:  # noqa: BLE001
                pass
            try:
                for a in page.annots() or []:
                    kind = a.type[1]
                    if kind == "Watermark":
                        marks.append(Mark(pn, "stamp", "watermark annotation", _box(tuple(a.rect))))
                    elif kind == "Stamp":
                        label = (a.info.get("content") or a.info.get("subject") or "stamp").strip().upper()
                        marks.append(Mark(pn, "stamp", label or "STAMP", _box(tuple(a.rect))))
            except Exception:  # noqa: BLE001
                pass
            try:
                has_text = len(page.get_text("text").strip()) > 40
                for im in page.get_image_info(hashes=True):
                    if has_text and _area(im["bbox"]) > 0.30 * area:
                        dg = im.get("digest") or b""
                        marks.append(Mark(pn, "image", f"background image {dg.hex()[:10] if isinstance(dg, bytes) else ''}".strip(),
                                          _box(im["bbox"])))
            except Exception:  # noqa: BLE001
                pass
    return marks


def check_watermarks(cmp: Comparer, ref_path: str, test_path: str, pages: int, o: CompareOptions) -> dict:
    rm, tm = detect_watermarks(ref_path), detect_watermarks(test_path)
    n = 0
    for pn in range(0, pages + 1):
        a = [m for m in rm if m.page == pn]
        b = [m for m in tm if m.page == pn]
        left = list(b)
        for m in a:
            hit = next((t for t in left if t.kind == m.kind and t.text == m.text), None)
            if hit is None:
                cmp.add(pn, C.watermark, S.major, f"Watermark “{_short(m.text, 40)}” is missing in candidate",
                        m.bbox if m.page else None, None, m.text, "not found")
                n += 1
                continue
            left.remove(hit)
            if m.kind == "text" and abs(m.angle - hit.angle) > 10:
                cmp.add(pn, C.watermark, S.minor, f"Watermark “{_short(m.text, 30)}” angle changed",
                        m.bbox, hit.bbox, f"{m.angle:.0f}°", f"{hit.angle:.0f}°")
                n += 1
            elif m.page and _area(m.bbox) and abs(_area(hit.bbox) - _area(m.bbox)) / _area(m.bbox) > 0.35:
                cmp.add(pn, C.watermark, S.minor, f"Watermark “{_short(m.text, 30)}” size changed", m.bbox, hit.bbox)
                n += 1
        for t in left:
            risky = t.text.strip(" .:-") in RISKY_EXTRA
            cmp.add(pn, C.watermark, S.critical if risky else S.major,
                    f"Candidate has a “{_short(t.text, 40)}” watermark that the reference does not"
                    + (" (it marks the file as not final)" if risky else ""),
                    None, t.bbox if t.page else None, "no watermark", t.text)
            n += 1
    return {"reference": len(rm), "candidate": len(tm), "issues": n}


# ============================================================================================================
def run_regions(cmp: Comparer, ref: DocData, test: DocData, ref_path: str, test_path: str, opts: CompareOptions) -> dict:
    info: dict = {}
    pages = min(len(ref.pages), len(test.pages))
    if opts.header_footer:
        c1 = _band_issues(cmp, ref, test)
        c2 = _band_images(cmp, ref, test, opts)
        extra = _band_consistency(cmp, ref, test)
        info["header"] = c1["header"] + c2["header"]
        info["footer"] = c1["footer"] + c2["footer"]
        info["band_consistency"] = extra
        info["header_present"] = sum(1 for p in test.pages if any(_band_of(l.bbox, p.height) == "header" for l in p.lines))
        info["footer_present"] = sum(1 for p in test.pages if any(_band_of(l.bbox, p.height) == "footer" for l in p.lines))
    if opts.signatures:
        try:
            info["signatures"] = check_signatures(cmp, ref_path, test_path, pages, opts)
        except Exception:  # noqa: BLE001 - detection is heuristic; never fail the whole comparison
            info["signatures"] = {"reference": 0, "candidate": 0, "issues": 0, "error": True}
    if opts.watermarks:
        try:
            info["watermarks"] = check_watermarks(cmp, ref_path, test_path, pages, opts)
        except Exception:  # noqa: BLE001
            info["watermarks"] = {"reference": 0, "candidate": 0, "issues": 0, "error": True}
    return info
