"""End-to-end validation pipeline: inspect -> plan pages -> extract -> compare -> visual -> analyse -> highlight -> reports."""
from __future__ import annotations

import os
from typing import Callable

from ..schemas import Category as C
from ..schemas import Check, CompareOptions, CompareResult, PagePair, PagePlan
from ..schemas import Severity as S
from .analysis import build_result
from .compare import Comparer
from .excel import write_excel
from .extract import extract_document
from .highlight import write_highlighted
from .html_summary import write_summary_html
from .integrity import build_checks, run_integrity
from .pages import build_view, make_plan
from .preflight import compare_pair, inspect_pdf
from .report import write_report
from .visual import compare_documents


def _preflight_checks(a: dict, b: dict) -> list[Check]:
    out: list[Check] = []
    bad = [x for x in (a, b) if x["status"] in ("corrupted", "blocked")]
    warn = [w for x in (a, b) for w in x["warnings"]]
    out.append(Check(key="integrity", label="File integrity",
                     status="fail" if bad else "warn" if warn else "pass",
                     detail=(bad[0]["problems"][0] if bad else warn[0] if warn else "Both PDFs open cleanly, no damage found")))
    if a["scanned_pages"] or b["scanned_pages"]:
        def d(x: dict, who: str) -> str:
            if not x["scanned_pages"]:
                return f"{who}: digital text"
            return f"{who}: scanned" + (f" ~{x['effective_dpi']} DPI ({x['resolution'].replace('_', ' ')})" if x["effective_dpi"] else "")
        worst = {"perfect": 0, "good": 1, "fair": 2, "poor": 3}
        w = max((a, b), key=lambda x: worst[x["match_quality"]])["match_quality"]
        out.append(Check(key="scan", label="Scan quality", status="fail" if w == "poor" else "warn" if w == "fair" else "pass",
                         detail=f"{d(a, 'Reference')} · {d(b, 'Candidate')}"))
    return out


def run_validation(
    ref_path: str,
    test_path: str,
    out_dir: str,
    opts: CompareOptions | None = None,
    ref_name: str = "reference.pdf",
    test_name: str = "candidate.pdf",
    progress: Callable[[int, str], None] | None = None,
) -> CompareResult:
    opts = opts or CompareOptions()
    os.makedirs(out_dir, exist_ok=True)
    notes: list[str] = []

    def report(value: int, stage: str) -> None:
        if progress is not None:
            try:
                progress(value, stage)
            except Exception:  # progress reporting must not fail the comparison
                pass

    report(3, "Checking PDF integrity")

    # 1) can both files be trusted?
    pre_ref, pre_test = inspect_pdf(ref_path, ref_name), inspect_pdf(test_path, test_name)
    for who, x in (("Reference", pre_ref), ("Candidate", pre_test)):
        if x["status"] in ("corrupted", "blocked"):
            raise ValueError(f"{who} PDF cannot be compared: {x['problems'][0]}")
    if (pre_ref["scanned_pages"] or pre_test["scanned_pages"]) and not opts.ocr and opts.auto_ocr:
        if pre_ref["ocr_available"]:
            opts = opts.model_copy(update={"ocr": True})
            notes.append("Scanned pages were found, so OCR was switched on automatically.")
        else:
            notes.append("Scanned pages were found but Tesseract OCR is not installed. Text on those pages cannot be read, "
                         "so only the visual comparison is reliable for them.")

    report(16, "Inspecting document structure")

    # 2) which pages go together?
    report(20, "Aligning pages")
    plan = make_plan(opts, pre_ref["pages"], pre_test["pages"], ref_path, test_path)
    ref_use, test_use = ref_path, test_path
    files: dict[str, object] = {}
    if not plan.identity:
        if not plan.pairs:
            raise ValueError("No matching pages could be found between the two PDFs. Pick the pages yourself with the Custom option.")
        ref_use, test_use = os.path.join(out_dir, "reference_view.pdf"), os.path.join(out_dir, "candidate_view.pdf")
        build_view(ref_path, [p[0] for p in plan.pairs], ref_use)
        build_view(test_path, [p[1] for p in plan.pairs], test_use)
        files["reference_view"], files["candidate_view"] = "reference_view.pdf", "candidate_view.pdf"
        notes.append(plan.note)

    report(34, "Extracting text and layout")
    ref = extract_document(ref_use, opts.tables or opts.table_cells, opts.ocr)
    test = extract_document(test_use, opts.tables or opts.table_cells, opts.ocr)
    report(54, "Comparing document content")

    cmp = Comparer(opts)
    cmp.run(ref, test)
    if not plan.identity:
        for r in plan.unmatched_ref:
            cmp.add(0, C.page_structure, S.major, f"Reference page {r} has no matching page in the candidate", expected=f"page {r}")
        for t in plan.unmatched_test:
            cmp.add(0, C.page_structure, S.major, f"Candidate page {t} has no matching page in the reference", actual=f"page {t}")
        if plan.reordered:
            cmp.add(0, C.page_structure, S.minor, "The pages are in a different order in the candidate")
    link_counts = run_integrity(cmp, ref, test, ref_use, test_use, opts)
    report(68, "Checking links, forms, and metadata")

    report(74, "Rendering visual differences")
    visual = compare_documents(ref_use, test_use, opts.dpi, opts.diff_threshold) if opts.visual else None
    result = build_result(ref_name, test_name, ref, test, cmp, visual)
    result.ocr_pages = sorted({p.number for p in (*ref.pages, *test.pages) if p.ocr})
    result.checks = _preflight_checks(pre_ref, pre_test) + build_checks(result.issues, ref, test, opts, link_counts)
    report(84, "Preparing review findings")
    result.page_plan = PagePlan(
        mode=plan.mode, identity=plan.identity, unmatched_ref=plan.unmatched_ref, unmatched_test=plan.unmatched_test,
        reordered=plan.reordered, note=plan.note,
        pairs=[PagePair(page=k, ref_page=p[0], test_page=p[1], similarity=p[2]) for k, p in enumerate(plan.pairs, start=1)])
    result.preflight = {"reference": pre_ref, "candidate": pre_test, "comparison": compare_pair(pre_ref, pre_test)}
    result.notes = notes

    if visual:
        pmap = {p.page: p for p in result.pages}
        for v in visual:
            name = f"diff_{v.page}.png"
            v.overlay.save(os.path.join(out_dir, name), optimize=True)
            pmap[v.page].diff_image = name
        files["diff_images"] = [f"diff_{v.page}.png" for v in visual]

    report(90, "Creating redline artifacts")
    if opts.highlight:
        write_highlighted(test_use, os.path.join(out_dir, "highlighted.pdf"), result.issues)
        files["highlighted"] = "highlighted.pdf"

    result.files = files
    report(95, "Writing comparison reports")
    write_report(result, os.path.join(out_dir, "report.pdf"), out_dir)
    files["report"] = "report.pdf"
    try:
        if write_excel(result, os.path.join(out_dir, "report.xlsx")):
            files["excel"] = "report.xlsx"
    except Exception:  # noqa: BLE001 - an optional export must never fail the comparison
        pass
    try:
        write_summary_html(result, os.path.join(out_dir, "summary.html"))
        files["summary"] = "summary.html"
    except Exception:  # noqa: BLE001
        pass
    result.files = files

    with open(os.path.join(out_dir, "result.json"), "w", encoding="utf-8") as f:
        f.write(result.model_dump_json(indent=1))
    report(98, "Finalizing comparison files")
    return result
