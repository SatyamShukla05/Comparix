"""Tests for the Redline additions: pre-flight, page planning, page furniture, snip tool."""
import io
import os

import openpyxl
import pymupdf
import pytest
from PIL import Image, ImageDraw

from redline_core.engine.pages import auto_match, fingerprints, make_plan, parse_pages
from redline_core.engine.pipeline import run_validation
from redline_core.engine.preflight import compare_pair, inspect_pdf
from redline_core.engine.snip import snip_compare
from redline_core.schemas import CompareOptions

LOREM = {
    1: [
        "Master Services Agreement between Acme and Globex",
        "This agreement governs consulting work performed by Acme.",
        "Payment terms are thirty days from invoice date.",
    ],
    2: [
        "Schedule A: deliverables and milestones",
        "Milestone one: discovery workshop and requirements document.",
        "Milestone two: prototype delivery and user acceptance testing.",
    ],
    3: [
        "Schedule B: confidentiality and data protection",
        "Both parties shall protect confidential information.",
        "Personal data is processed only on documented instructions.",
    ],
}


def make_pdf(path, pages, header=None, footer=None, extra_first=None, size=12, watermark=None, signature=None, scan_dpi=None):
    doc = pymupdf.open()
    seq = ([extra_first] if extra_first else []) + [pages[k] for k in sorted(pages)]
    for lines in seq:
        p = doc.new_page(width=595, height=842)
        if header:
            p.insert_text((72, 30), header, fontsize=10)
        if footer:
            p.insert_text((72, 820), footer, fontsize=9)
        y = 120
        for t in lines:
            p.insert_text((72, y), t, fontsize=size)
            y += 26
        if watermark:
            p.insert_text(
                (120, 560),
                watermark,
                fontsize=90,
                color=(0.86, 0.86, 0.86),
                morph=(pymupdf.Point(120, 560), pymupdf.Matrix(40)),
            )
        if signature:
            im = Image.new("RGB", (240, 70), "white")
            ImageDraw.Draw(im).line([(5, 50), (60, 10), (110, 55), (170, 15), (235, 45)], fill="black", width=4)
            buf = io.BytesIO()
            im.save(buf, "PNG")
            p.insert_text((72, 700), "Authorized Signatory", fontsize=11)
            p.insert_image(pymupdf.Rect(72, 705, 72 + 120, 705 + 35), stream=buf.getvalue())
    if scan_dpi:
        out = pymupdf.open()
        for pg in doc:
            pix = pg.get_pixmap(dpi=scan_dpi)
            np_ = out.new_page(width=595, height=842)
            np_.insert_image(np_.rect, stream=pix.tobytes("png"))
        doc = out
    doc.save(path)
    doc.close()
    return path


@pytest.fixture()
def d(tmp_path):
    return tmp_path


def test_clean_digital_pdf(d):
    r = inspect_pdf(make_pdf(d / "a.pdf", LOREM, header="ACME", footer="Page 1"))
    assert r["status"] == "ok" and r["kind"] == "digital" and r["match_quality"] == "perfect" and r["pages"] == 3
    assert r["size_label"] == "A4 portrait"


def test_truncated_and_garbage_are_corrupted(d):
    make_pdf(d / "a.pdf", LOREM)
    data = open(d / "a.pdf", "rb").read()
    (d / "cut.pdf").write_bytes(data[: len(data) // 3])
    (d / "junk.pdf").write_bytes(b"%PDF-1.7\nthis is not really a pdf at all")
    (d / "txt.pdf").write_bytes(b"hello")
    assert inspect_pdf(str(d / "cut.pdf"))["status"] in ("corrupted", "warning")
    assert inspect_pdf(str(d / "junk.pdf"))["status"] == "corrupted"
    assert inspect_pdf(str(d / "txt.pdf"))["status"] == "corrupted"


def test_password_protected_is_blocked(d):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "secret")
    doc.save(str(d / "enc.pdf"), encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="pw")
    r = inspect_pdf(str(d / "enc.pdf"))
    assert r["status"] == "blocked" and "password" in r["problems"][0].lower()


def test_page_limit(d):
    r = inspect_pdf(make_pdf(d / "a.pdf", LOREM), max_pages=2)
    assert r["status"] == "blocked" and "limit" in r["problems"][0]


def test_scanned_and_resolution(d):
    hi = inspect_pdf(make_pdf(d / "hi.pdf", LOREM, scan_dpi=300))
    lo = inspect_pdf(make_pdf(d / "lo.pdf", LOREM, scan_dpi=72))
    assert hi["kind"] == "scanned" and hi["resolution"] == "high" and hi["effective_dpi"] >= 250
    assert hi["match_quality"] == "good"
    assert lo["kind"] == "scanned" and lo["resolution"] in ("low", "very_low") and lo["match_quality"] == "poor"


def test_compare_pair_page_options(d):
    a = inspect_pdf(make_pdf(d / "a.pdf", LOREM))
    b = inspect_pdf(make_pdf(d / "b.pdf", LOREM, extra_first=["Cover page", "Prepared for Globex"]))
    c = compare_pair(a, b)
    assert not c["same_page_count"] and c["difference"] == 1
    assert [o["mode"] for o in c["options"]] == ["start", "end", "auto", "custom"]
    assert c["options"][1]["test"] == "2-4"
    assert compare_pair(a, a)["options"] == []


def test_parse_pages():
    assert parse_pages("1-3, 5", 6, "x") == [1, 2, 3, 5]
    assert parse_pages("2-last", 4, "x") == [2, 3, 4]
    assert parse_pages("3 - 1", 4, "x") == [3, 2, 1]
    for bad in ("0", "9", "a-b", ""):
        with pytest.raises(ValueError):
            parse_pages(bad, 4, "x")


def test_auto_match_shifted_pages(d):
    a = make_pdf(d / "a.pdf", LOREM)
    b = make_pdf(d / "b.pdf", LOREM, extra_first=["Cover page", "Prepared for Globex Industries"])
    pairs, um_r, um_t = auto_match(fingerprints(str(a)), fingerprints(str(b)))
    assert [(p[0], p[1]) for p in pairs] == [(1, 2), (2, 3), (3, 4)]
    assert um_r == [] and um_t == [1]


def test_auto_match_reordered(d):
    a = make_pdf(d / "a.pdf", LOREM)
    b = make_pdf(d / "b.pdf", {1: LOREM[3], 2: LOREM[1], 3: LOREM[2]})
    plan = make_plan(CompareOptions(page_mode="auto"), 3, 3, str(a), str(b))
    assert {(p[0], p[1]) for p in plan.pairs} == {(1, 2), (2, 3), (3, 1)} and plan.reordered


def test_pipeline_auto_shifted_has_no_text_issues(d):
    a = make_pdf(d / "a.pdf", LOREM)
    b = make_pdf(d / "b.pdf", LOREM, extra_first=["Cover page", "Prepared for Globex Industries"])
    res = run_validation(str(a), str(b), str(d / "out"), CompareOptions(page_mode="auto"))
    cats = {i.category.value for i in res.issues}
    assert "text_missing" not in cats and "text_changed" not in cats
    assert res.page_plan.unmatched_test == [1] and not res.page_plan.identity
    assert any("Candidate page 1 has no matching" in i.message for i in res.issues)
    assert os.path.exists(d / "out" / "reference_view.pdf") and res.summary.pages_reference == 3


def test_pipeline_start_and_end_modes(d):
    a = make_pdf(d / "a.pdf", LOREM)
    b = make_pdf(d / "b.pdf", LOREM, extra_first=["Cover page", "Prepared for Globex Industries"])
    end = run_validation(str(a), str(b), str(d / "o1"), CompareOptions(page_mode="end"))
    assert not any(i.category.value in ("text_missing", "text_changed") for i in end.issues)
    start = run_validation(str(a), str(b), str(d / "o2"), CompareOptions(page_mode="start"))
    assert any(i.category.value in ("text_missing", "text_changed") for i in start.issues)
    cust = run_validation(str(a), str(b), str(d / "o3"), CompareOptions(page_mode="custom", ref_pages="1-3", test_pages="2-4"))
    assert not any(i.category.value in ("text_missing", "text_changed") for i in cust.issues)
    with pytest.raises(ValueError):
        run_validation(str(a), str(b), str(d / "o4"), CompareOptions(page_mode="custom", ref_pages="1-3", test_pages="2"))


def test_pipeline_refuses_corrupted(d):
    a = make_pdf(d / "a.pdf", LOREM)
    (d / "bad.pdf").write_bytes(b"%PDF-1.7\nnot a pdf")
    with pytest.raises(ValueError, match="cannot be compared"):
        run_validation(str(a), str(d / "bad.pdf"), str(d / "o"))


def cats_of(res):
    return {i.category.value for i in res.issues}


def test_header_footer_changes(d):
    a = make_pdf(d / "a.pdf", LOREM, header="ACME CORP CONFIDENTIAL", footer="Acme Corp, 1 Main St")
    b = make_pdf(d / "b.pdf", LOREM, header="GLOBEX INC", footer="Acme Corp, 1 Main St")
    res = run_validation(str(a), str(b), str(d / "o"))
    hdr = [i for i in res.issues if i.category.value == "header"]
    assert hdr and all(i.message.startswith("Header:") for i in hdr)
    assert "footer" not in cats_of(res)
    assert {"header", "footer"} <= {c.key for c in res.checks}
    assert next(c for c in res.checks if c.key == "header").status != "pass"


def test_header_page_number_only_is_minor(d):
    a = make_pdf(d / "a.pdf", {1: LOREM[1]}, footer="Page 1 of 3")
    b = make_pdf(d / "b.pdf", {1: LOREM[1]}, footer="Page 1 of 4")
    res = run_validation(str(a), str(b), str(d / "o"))
    foot = [i for i in res.issues if i.category.value == "footer"]
    assert foot and all(i.severity.value == "minor" for i in foot)


def test_watermark_added_and_missing(d):
    a = make_pdf(d / "a.pdf", LOREM)
    b = make_pdf(d / "b.pdf", LOREM, watermark="DRAFT")
    added = run_validation(str(a), str(b), str(d / "o1"))
    wm = [i for i in added.issues if i.category.value == "watermark"]
    assert wm and wm[0].severity.value == "critical" and "DRAFT" in wm[0].message
    missing = run_validation(str(b), str(a), str(d / "o2"))
    assert any(i.category.value == "watermark" and "missing" in i.message for i in missing.issues)
    same = run_validation(str(b), str(b), str(d / "o3"))
    assert "watermark" not in cats_of(same)


def test_signature_missing_and_replaced(d):
    a = make_pdf(d / "a.pdf", {1: LOREM[1]}, signature=True)
    b = make_pdf(d / "b.pdf", {1: LOREM[1]})
    res = run_validation(str(a), str(b), str(d / "o"))
    sig = [i for i in res.issues if i.category.value == "signature"]
    assert sig and sig[0].severity.value == "critical"
    assert next(c for c in res.checks if c.key == "signatures").status == "fail"
    same = run_validation(str(a), str(a), str(d / "o2"))
    assert "signature" not in cats_of(same)


def test_outputs_exist(d):
    a = make_pdf(d / "a.pdf", LOREM)
    b = make_pdf(d / "b.pdf", LOREM, size=14)
    res = run_validation(str(a), str(b), str(d / "o"))
    for f in ("report.pdf", "report.xlsx", "summary.html", "highlighted.pdf", "result.json"):
        assert os.path.getsize(d / "o" / f) > 500, f
    assert res.summary.typography_changes > 0
    wb = openpyxl.load_workbook(d / "o" / "report.xlsx")
    assert {"Summary", "Issues", "Pages"} <= set(wb.sheetnames)
    assert "Redline" in open(d / "o" / "summary.html", encoding="utf-8").read()


def test_word_stats(d):
    a = make_pdf(d / "a.pdf", {1: ["alpha beta gamma delta", "epsilon zeta"]})
    b = make_pdf(d / "b.pdf", {1: ["alpha BETA gamma delta extra words", "epsilon zeta"]})
    s = run_validation(str(a), str(b), str(d / "o")).summary
    assert s.words_modified == 1 and s.words_added == 2 and s.words_removed == 0


def test_snip_finds_moved_and_edited_text(d):
    a = make_pdf(d / "a.pdf", LOREM)
    doc = pymupdf.open()
    for k in sorted(LOREM):
        p = doc.new_page(width=595, height=842)
        y = 300 if k == 2 else 120
        for t in LOREM[k]:
            p.insert_text((72, y), t.replace("prototype", "pilot") if k == 2 else t, fontsize=12)
            y += 26
    doc.save(str(d / "b.pdf"))
    rect = [60, 140, 560, 200]
    out = snip_compare(str(a), 2, rect, str(d / "b.pdf"))
    assert out["found"] and out["target_page"] == 2 and out["verdict"] in ("similar", "different")
    assert out["bbox_target"][1] > 250
    assert "prototype" in out["words_removed"] and "pilot" in out["words_added"]
    assert out["images"]["source"].startswith("data:image/png")
    ident = snip_compare(str(a), 1, [60, 100, 560, 180], str(a))
    assert ident["verdict"] == "identical" and ident["score"] > 0.9


def test_snip_not_found(d):
    a = make_pdf(d / "a.pdf", LOREM)
    blank = pymupdf.open()
    blank.new_page(width=595, height=842).insert_text((72, 700), "Something else entirely", fontsize=12)
    blank.save(str(d / "b.pdf"))
    out = snip_compare(str(a), 1, [60, 100, 560, 180], str(d / "b.pdf"))
    assert out["verdict"] == "not_found" or out["verdict"] == "different"
