"""Which page of the reference goes with which page of the candidate.

Modes: all (page n with page n), start / end (the first / last N pages when the counts differ), custom (ranges typed
by the user) and auto (pages are matched by their *content*, so a shifted, reordered or padded candidate still lines up).
The chosen pages are cut into two aligned "view" PDFs so the rest of the engine can keep comparing page i with page i.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import cv2
import numpy as np
import pymupdf

from ..schemas import CompareOptions
from .preflight import TEXT_MIN

AUTO_MIN_SIM = 0.25


@dataclass
class Plan:
    mode: str = "all"
    identity: bool = True
    pairs: list[tuple[int, int, float | None]] = field(default_factory=list)  # (ref page, test page, similarity)
    unmatched_ref: list[int] = field(default_factory=list)
    unmatched_test: list[int] = field(default_factory=list)
    reordered: bool = False
    note: str = ""


# ---- page ranges --------------------------------------------------------------------------------------------
def parse_pages(spec: str, n: int, label: str) -> list[int]:
    """'1-3, 5, 7-last' -> [1, 2, 3, 5, 7, ..., n]. Raises ValueError with a readable message."""
    spec = re.sub(r"\s*[-–:]\s*", "-", (spec or "").strip().lower())
    out: list[int] = []
    for part in re.split(r"[,\s;]+", spec):
        if not part:
            continue
        m = re.fullmatch(r"(\d+|last|end)(?:-(\d+|last|end))?", part)
        if not m:
            raise ValueError(f"{label}: '{part}' is not a page number or range (use for example 1-3, 5)")
        a = n if m.group(1) in ("last", "end") else int(m.group(1))
        b = a if m.group(2) is None else (n if m.group(2) in ("last", "end") else int(m.group(2)))
        for p in (a, b):
            if p < 1 or p > n:
                raise ValueError(f"{label}: page {p} does not exist (the PDF has {n} page{'s' if n != 1 else ''})")
        out += list(range(a, b + 1)) if a <= b else list(range(a, b - 1, -1))
    if not out:
        raise ValueError(f"{label}: enter at least one page, for example 1-3, 5")
    return out


# ---- content fingerprints -------------------------------------------------------------------------------------
def fingerprints(path: str) -> list[dict]:
    out = []
    with pymupdf.open(path) as doc:
        for page in doc:
            text = " ".join(page.get_text("text").split())
            words = set(re.findall(r"[a-z0-9]{2,}", text.lower()))
            thumb = None
            if len(text) < TEXT_MIN:  # image-only page: compare a tiny normalised thumbnail instead
                s = 48.0 / max(page.rect.width, 1)
                pix = page.get_pixmap(matrix=pymupdf.Matrix(s, s), colorspace=pymupdf.csGRAY, alpha=False)
                g = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
                g = cv2.resize(g, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
                sd = float(g.std())
                thumb = (g - g.mean()) / sd if sd > 1e-3 else np.zeros_like(g)
            out.append({"words": words, "nchars": len(text), "thumb": thumb})
    return out


def _sim(a: dict, b: dict) -> float:
    if a["nchars"] >= TEXT_MIN and b["nchars"] >= TEXT_MIN:
        u = len(a["words"] | b["words"])
        return len(a["words"] & b["words"]) / u if u else 0.0
    if a["nchars"] < TEXT_MIN and b["nchars"] < TEXT_MIN:
        ta, tb = a["thumb"], b["thumb"]
        if ta is None or tb is None:
            return 0.0
        if not ta.any() and not tb.any():
            return 1.0  # blank page vs blank page
        if not ta.any() or not tb.any():
            return 0.0
        return max(0.0, float((ta * tb).mean()))
    return 0.0


def auto_match(ref: list[dict], test: list[dict], min_sim: float = AUTO_MIN_SIM):
    """Best one-to-one page assignment by content similarity (ties prefer staying near the same position)."""
    n, m = len(ref), len(test)
    sim = np.zeros((n, m))
    for i in range(n):
        for j in range(m):
            sim[i, j] = _sim(ref[i], test[j])
    bias = np.fromfunction(lambda i, j: 0.03 * np.abs(i - j) / max(n, m, 1), (n, m))
    try:
        from scipy.optimize import linear_sum_assignment

        rows, cols = linear_sum_assignment(-(sim - bias))
        picked = list(zip(rows.tolist(), cols.tolist()))
    except Exception:  # noqa: BLE001 - greedy fallback if scipy is unavailable
        picked, used = [], set()
        for i in range(n):
            j = int(np.argmax(np.where([c in used for c in range(m)], -1, sim[i])))
            if j not in used and sim[i, j] > 0:
                used.add(j)
                picked.append((i, j))
    pairs = sorted((i + 1, j + 1, round(float(sim[i, j]), 3)) for i, j in picked if sim[i, j] >= min_sim)
    got_r, got_t = {p[0] for p in pairs}, {p[1] for p in pairs}
    return (pairs, [i for i in range(1, n + 1) if i not in got_r], [j for j in range(1, m + 1) if j not in got_t])


# ---- planning ---------------------------------------------------------------------------------------------------
def make_plan(opts: CompareOptions, n_ref: int, n_test: int, ref_path: str, test_path: str) -> Plan:
    mode = opts.page_mode
    if mode == "all":
        return Plan(mode="all", identity=True)

    if mode in ("start", "end"):
        n = min(n_ref, n_test)
        r0 = 1 if mode == "start" else n_ref - n + 1
        t0 = 1 if mode == "start" else n_test - n + 1
        pairs = [(r0 + k, t0 + k, None) for k in range(n)]
        where = "first" if mode == "start" else "last"
        note = f"Compared the {where} {n} page{'s' if n != 1 else ''} of each PDF"
        if n_ref != n_test:
            note += f" (reference has {n_ref}, candidate has {n_test})"
        return Plan(mode=mode, identity=False, pairs=pairs, note=note)

    if mode == "custom":
        rp = parse_pages(opts.ref_pages, n_ref, "Reference pages")
        tp = parse_pages(opts.test_pages or opts.ref_pages, n_test, "Candidate pages")
        if len(rp) != len(tp):
            raise ValueError(f"You picked {len(rp)} reference page(s) but {len(tp)} candidate page(s). Pick the same number of pages on both sides")
        pairs = [(a, b, None) for a, b in zip(rp, tp)]
        return Plan(mode="custom", identity=False, pairs=pairs, note=f"Compared {len(pairs)} hand-picked page pair(s)")

    pairs, um_r, um_t = auto_match(fingerprints(ref_path), fingerprints(test_path))
    order = [p[1] for p in pairs]
    reordered = order != sorted(order)
    shifted = [p for p in pairs if p[0] != p[1]]
    note = f"Matched {len(pairs)} page(s) by content"
    if shifted:
        note += f"; {len(shifted)} sit at a different page number in the candidate"
    return Plan(mode="auto", identity=False, pairs=pairs, unmatched_ref=um_r, unmatched_test=um_t,
                reordered=reordered, note=note)


def build_view(src: str, pages: list[int], out: str) -> None:
    """Write a new PDF that holds just these pages, in this order."""
    with pymupdf.open(src) as doc:
        doc.select([p - 1 for p in pages])
        doc.save(out, garbage=3, deflate=True)
