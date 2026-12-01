"""Snip tool: take a rectangle from one PDF, find the same part in the other PDF and compare the two.

1. Look for the clipped image in the other document with multi-scale template matching (same page first, then the rest).
2. If that does not find it (the part was edited), look for the lines whose text is closest to the clipped text.
3. Compare the two crops: text similarity, SSIM, pixel difference, plus an overlay picture.
"""
from __future__ import annotations

import base64
import difflib
import io

import cv2
import numpy as np
import pymupdf
from PIL import Image
from skimage.metrics import structural_similarity

SEARCH_DPI = 100
CROP_DPI = 200
MAX_SEARCH_PAGES = 80


def _render(page: pymupdf.Page, dpi: int, clip: pymupdf.Rect | None = None) -> np.ndarray:
    pix = page.get_pixmap(dpi=dpi, clip=clip, colorspace=pymupdf.csRGB, alpha=False)
    return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3).copy()


def _data_uri(img: np.ndarray, max_w: int = 900) -> str:
    im = Image.fromarray(img)
    if im.width > max_w:
        im = im.resize((max_w, max(1, round(im.height * max_w / im.width))), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def _norm(t: str) -> str:
    return " ".join(t.split())


def _template_search(page_gray: np.ndarray, tpl: np.ndarray) -> tuple[float, tuple[int, int, int, int]] | None:
    """Best (score, x, y, w, h) of the template inside the page image over a few scales."""
    best = None
    for s in (1.0, 0.92, 1.08, 0.85, 1.18):
        t = tpl if s == 1.0 else cv2.resize(tpl, None, fx=s, fy=s, interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
        th, tw = t.shape[:2]
        if th >= page_gray.shape[0] or tw >= page_gray.shape[1] or th < 8 or tw < 8:
            continue
        if float(t.std()) < 2.0:  # an almost flat template (blank area) matches everything
            continue
        res = cv2.matchTemplate(page_gray, t, cv2.TM_CCOEFF_NORMED)
        _min, mx, _mn, loc = cv2.minMaxLoc(res)
        if best is None or mx > best[0]:
            best = (float(mx), (loc[0], loc[1], tw, th))
        if mx >= 0.93:
            break
    return best


def _snap(page_img: np.ndarray, tpl_gray: np.ndarray, rough: pymupdf.Rect, score: float) -> tuple[int, int, float] | None:
    """Coarse hits come from a low-resolution search. Snap to the exact pixel on the full-resolution page render,
    so identical content gives identical crops. Returns (x, y, score) in pixels."""
    k = CROP_DPI / 72.0
    pad = 28
    x0, y0 = max(0, int(rough.x0 * k) - pad), max(0, int(rough.y0 * k) - pad)
    x1, y1 = int(rough.x1 * k) + pad, int(rough.y1 * k) + pad
    sub = cv2.cvtColor(page_img[y0:y1, x0:x1], cv2.COLOR_RGB2GRAY)
    th, tw = tpl_gray.shape
    if sub.shape[0] < th or sub.shape[1] < tw or float(tpl_gray.std()) < 2.0:
        return None
    res = cv2.matchTemplate(sub, tpl_gray, cv2.TM_CCOEFF_NORMED)
    _mn, mx, _mi, loc = cv2.minMaxLoc(res)
    if mx < score - 0.08:
        return None
    return x0 + loc[0], y0 + loc[1], float(mx)


def _text_search(doc: pymupdf.Document, text: str, order: list[int]) -> tuple[float, int, pymupdf.Rect] | None:
    """Window of consecutive lines whose text is closest to `text`."""
    want = _norm(text).lower()
    if len(want) < 6:
        return None
    k = max(1, text.count("\n") + 1)
    best = None
    for pi in order:
        lines = []
        for blk in doc[pi].get_text("dict")["blocks"]:
            for ln in blk.get("lines", []):
                t = _norm("".join(s["text"] for s in ln["spans"]))
                if t:
                    lines.append((t, pymupdf.Rect(ln["bbox"])))
        lines.sort(key=lambda x: (round(x[1].y0 / 3), x[1].x0))
        for size in {max(1, k - 1), k, k + 1}:
            for i in range(0, max(1, len(lines) - size + 1)):
                chunk = lines[i:i + size]
                got = " ".join(c[0] for c in chunk).lower()
                r = difflib.SequenceMatcher(None, want, got).ratio()
                if best is None or r > best[0]:
                    rect = chunk[0][1]
                    for c in chunk[1:]:
                        rect = rect | c[1]
                    best = (r, pi, rect)
    return best


def _words(a: str, b: str) -> tuple[list[str], list[str]]:
    wa, wb = a.split(), b.split()
    removed, added = [], []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, wa, wb, autojunk=False).get_opcodes():
        if tag in ("delete", "replace"):
            removed += wa[i1:i2]
        if tag in ("insert", "replace"):
            added += wb[j1:j2]
    return removed[:40], added[:40]


def snip_compare(src_path: str, src_page: int, bbox: list[float], dst_path: str, all_pages: bool = True) -> dict:
    x0, y0, x1, y1 = bbox
    k = CROP_DPI / 72.0
    with pymupdf.open(src_path) as sd, pymupdf.open(dst_path) as dd:
        if not 1 <= src_page <= len(sd):
            raise ValueError("That page does not exist")
        sp = sd[src_page - 1]
        rect = pymupdf.Rect(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)) & sp.rect
        if rect.width < 8 or rect.height < 8:
            raise ValueError("The selected area is too small. Drag a larger rectangle")
        src_text = _norm(sp.get_textbox(rect))
        src_img = _render(sp, CROP_DPI)
        sx0, sy0, sx1, sy1 = (int(round(v * k)) for v in (rect.x0, rect.y0, rect.x1, rect.y1))
        src_crop = src_img[sy0:sy1, sx0:sx1]
        h, w = src_crop.shape[:2]
        src_gray = cv2.cvtColor(src_crop, cv2.COLOR_RGB2GRAY)

        # ---- 1) where is it in the other document? (same page number first) ----------------------------------
        order = [src_page - 1] if src_page - 1 < len(dd) else []
        if all_pages:
            order += [i for i in range(min(len(dd), MAX_SEARCH_PAGES)) if i not in order]
        scale = SEARCH_DPI / CROP_DPI
        tpl = cv2.resize(src_gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        best = None  # (score, page index, rough rect in points)
        for pi in order:
            g = cv2.cvtColor(_render(dd[pi], SEARCH_DPI), cv2.COLOR_RGB2GRAY)
            hit = _template_search(g, tpl)
            if hit is None:
                continue
            sc, (px, py, pw, ph) = hit
            if best is None or sc > best[0]:
                m = 72.0 / SEARCH_DPI
                best = (sc, pi, pymupdf.Rect(px * m, py * m, (px + pw) * m, (py + ph) * m))
            if sc >= 0.93:
                break

        base = {"found": False, "method": None, "score": 0.0, "source_page": src_page, "target_page": None,
                "bbox_source": [round(v, 1) for v in rect], "bbox_target": None, "source_text": src_text,
                "target_text": "", "text_similarity": None, "ssim": None, "diff_pct": None, "verdict": "not_found",
                "words_removed": [], "words_added": [], "images": {"source": _data_uri(src_crop)}}

        method, score, tpage, tgt_img, box = None, 0.0, None, None, None  # box = (px, py) top-left in pixels
        if best and best[0] >= 0.55:
            img = _render(dd[best[1]], CROP_DPI)
            snapped = _snap(img, src_gray, best[2], best[0])
            if snapped:
                method, score, tpage, tgt_img, box = "image", snapped[2], best[1], img, (snapped[0], snapped[1])
            else:  # a scaled match: keep the coarse position
                method, score, tpage, tgt_img = "image", best[0], best[1], img
                box = (int(best[2].x0 * k), int(best[2].y0 * k))
        # ---- 2) fall back to the closest text ---------------------------------------------------------------------
        if method is None or score < 0.8:
            txt = _text_search(dd, src_text, order)
            if txt and txt[0] >= 0.55 and (method is None or txt[0] > score):
                _r, tpage, tr = txt
                method, score = "text", _r
                tgt_img = _render(dd[tpage], CROP_DPI)
                box = (int(round(tr.x0 * k)), int(round(tr.y0 * k)))
        if method is None or tgt_img is None or box is None:
            return base

        bx = max(0, min(box[0], tgt_img.shape[1] - 1))
        by = max(0, min(box[1], tgt_img.shape[0] - 1))
        tgt_crop = tgt_img[by:by + h, bx:bx + w]
        if tgt_crop.shape[:2] != (h, w):  # window ran off the page edge: pad with white
            pad = np.full((h, w, 3), 255, np.uint8)
            pad[:tgt_crop.shape[0], :tgt_crop.shape[1]] = tgt_crop
            tgt_crop = pad
        trect = pymupdf.Rect(bx / k, by / k, (bx + w) / k, (by + h) / k) & dd[tpage].rect
        tgt_text = _norm(dd[tpage].get_textbox(trect))

        g1, g2 = src_gray, cv2.cvtColor(tgt_crop, cv2.COLOR_RGB2GRAY)
        ssim = float(structural_similarity(g1, g2, data_range=255)) if min(h, w) >= 7 else 0.0
        mask = cv2.absdiff(cv2.GaussianBlur(g1, (3, 3), 0), cv2.GaussianBlur(g2, (3, 3), 0)) > 40
        diff_pct = float(mask.mean() * 100)
        over = (tgt_crop.astype(np.float32) * 0.55 + 255 * 0.45).astype(np.uint8)
        over[mask] = (0.3 * over[mask] + 0.7 * np.array([239, 68, 68])).astype(np.uint8)

        tsim = None
        if src_text or tgt_text:
            tsim = difflib.SequenceMatcher(None, src_text.lower(), tgt_text.lower(), autojunk=False).ratio()
        removed, added = _words(src_text, tgt_text)
        if ssim >= 0.97 and (tsim is None or tsim >= 0.98):
            verdict = "identical"
        elif ssim >= 0.80 or (tsim is not None and tsim >= 0.85):
            verdict = "similar"
        else:
            verdict = "different"
        base.update(found=True, method=method, score=round(score, 3), target_page=tpage + 1,
                    bbox_target=[round(v, 1) for v in trect], target_text=tgt_text,
                    text_similarity=round(tsim, 3) if tsim is not None else None, ssim=round(ssim, 3),
                    diff_pct=round(diff_pct, 2), verdict=verdict, words_removed=removed, words_added=added)
        base["images"].update(target=_data_uri(tgt_crop), diff=_data_uri(over))
        return base
