"""Camera / photo scans -> one tidy PDF (optional edge detection + perspective fix, grey or black-and-white filter)."""
from __future__ import annotations

import cv2
import numpy as np
import pymupdf

MAX_SIDE = 3000


def _order(pts: np.ndarray) -> np.ndarray:
    s, d = pts.sum(axis=1), np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], dtype=np.float32)


def _crop_document(img: np.ndarray) -> np.ndarray:
    """Find the page outline (largest four-corner shape) and flatten it. Returns the input when unsure."""
    h, w = img.shape[:2]
    small = 800.0 / max(h, w)
    g = cv2.GaussianBlur(cv2.cvtColor(cv2.resize(img, None, fx=small, fy=small), cv2.COLOR_BGR2GRAY), (5, 5), 0)
    edges = cv2.dilate(cv2.Canny(g, 60, 160), np.ones((3, 3), np.uint8), iterations=1)
    cnts, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    area = g.shape[0] * g.shape[1]
    for c in sorted(cnts, key=cv2.contourArea, reverse=True)[:5]:
        a = cv2.contourArea(c)
        if a < 0.25 * area or a > 0.97 * area:
            continue
        approx = cv2.approxPolyDP(c, 0.02 * cv2.arcLength(c, True), True)
        if len(approx) == 4:
            quad = _order(approx.reshape(4, 2).astype(np.float32) / small)
            tw = int(max(np.linalg.norm(quad[0] - quad[1]), np.linalg.norm(quad[3] - quad[2])))
            th = int(max(np.linalg.norm(quad[0] - quad[3]), np.linalg.norm(quad[1] - quad[2])))
            if tw > 200 and th > 200:
                dst = np.array([[0, 0], [tw, 0], [tw, th], [0, th]], dtype=np.float32)
                return cv2.warpPerspective(img, cv2.getPerspectiveTransform(quad, dst), (tw, th))
    return img


def images_to_pdf(blobs: list[bytes], mode: str = "color", crop: bool = True) -> bytes:
    if not blobs:
        raise ValueError("Add at least one photo or scan")
    doc = pymupdf.open()
    for n, blob in enumerate(blobs, start=1):
        img = cv2.imdecode(np.frombuffer(blob, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError(f"Image {n} could not be read. Use JPG or PNG files")
        s = min(1.0, MAX_SIDE / max(img.shape[:2]))
        if s < 1:
            img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        if crop:
            img = _crop_document(img)
        png = False
        if mode in ("gray", "bw"):
            img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            if mode == "bw":
                img = cv2.adaptiveThreshold(img, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 15)
                png = True
        ok, buf = cv2.imencode(".png" if png else ".jpg", img, [] if png else [cv2.IMWRITE_JPEG_QUALITY, 88])
        if not ok:
            raise ValueError(f"Image {n} could not be converted")
        h, w = img.shape[:2]
        pw, ph = (842, 595) if w > h else (595, 842)
        page = doc.new_page(width=pw, height=ph)
        page.insert_image(page.rect, stream=buf.tobytes(), keep_proportion=True)
    data = doc.tobytes(deflate=True, garbage=3)
    doc.close()
    return data
