"""Fetch a PDF from a Google Drive / Docs link (must be shared as "Anyone with the link").

Hardened to re-validate the URL scheme and hostname after every HTTP redirect.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx

HOSTS = {"drive.google.com", "docs.google.com", "drive.usercontent.google.com"}
MAX_REDIRECTS = 5


def _validate_drive_url(url: str) -> urlparse.__class__:
    u = urlparse(url.strip())
    if u.scheme != "https" or (u.hostname or "").lower() not in HOSTS:
        raise ValueError("Paste a Google Drive link (https://drive.google.com/...). Other websites are not supported")
    return u


def _target(url: str) -> tuple[str, str]:
    """-> (download url, fallback name)"""
    u = _validate_drive_url(url)
    m = re.search(r"/(document|presentation|spreadsheets)/d/([\w-]{10,})", u.path)
    if m:
        return f"https://docs.google.com/{m.group(1)}/d/{m.group(2)}/export?format=pdf", f"google-{m.group(1)}.pdf"
    m = re.search(r"/file/d/([\w-]{10,})", u.path) or re.search(r"/d/([\w-]{10,})", u.path)
    fid = m.group(1) if m else (parse_qs(u.query).get("id") or [None])[0]
    if not fid or not re.fullmatch(r"[\w-]{10,}", fid):
        raise ValueError("That link does not point to a Drive file. Copy the file's share link")
    return f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t", f"drive-{fid[:8]}.pdf"


def fetch_drive_pdf(url: str, max_upload_mb: int = 30) -> tuple[bytes, str]:
    target, fallback = _target(url)
    limit = max_upload_mb * 1024 * 1024
    try:
        with httpx.Client(follow_redirects=False, timeout=45) as client:
            current = target
            for _ in range(MAX_REDIRECTS + 1):
                _validate_drive_url(current)
                with client.stream("GET", current) as r:
                    if r.is_redirect:
                        loc = r.headers.get("location")
                        if not loc:
                            raise ValueError("Drive returned an empty redirect")
                        current = urljoin(current, loc)
                        _validate_drive_url(current)
                        continue

                    if r.status_code in (401, 403, 404):
                        raise ValueError("Drive refused the download. Share the file as “Anyone with the link” and try again")
                    r.raise_for_status()
                    if "text/html" in r.headers.get("content-type", ""):
                        raise ValueError(
                            "Drive did not return a PDF. Share the file as “Anyone with the link” and make sure it is a PDF"
                        )
                    buf = bytearray()
                    for chunk in r.iter_bytes():
                        buf += chunk
                        if len(buf) > limit:
                            raise ValueError(f"The Drive file is larger than {max_upload_mb} MB")
                    name = fallback
                    cd = r.headers.get("content-disposition", "")
                    m = re.search(r"filename\*=UTF-8''([^;]+)", cd) or re.search(r'filename="?([^";]+)"?', cd)
                    if m:
                        name = unquote(m.group(1)).strip() or fallback
                    return bytes(buf), name
            raise ValueError("Too many redirects while fetching the Google Drive file")
    except httpx.HTTPError as e:
        raise ValueError(f"Could not reach Google Drive ({type(e).__name__}). Check your internet connection") from e
