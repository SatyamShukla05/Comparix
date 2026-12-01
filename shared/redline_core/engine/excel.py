"""Excel report: summary, every issue, page-by-page differences, document checks."""
from __future__ import annotations

from ..schemas import CompareResult

INK, WHITE = "1F2347", "FFFFFF"
SEV = {"critical": "FDE2E4", "major": "FFEDD5", "minor": "FEF9C3"}
VERDICT = {"PASS": "D1FAE5", "REVIEW": "FEF3C7", "FAIL": "FEE2E2"}


def write_excel(result: CompareResult, out_path: str) -> bool:
    """Returns False (and writes nothing) when openpyxl is not installed."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError:
        return False

    s = result.summary
    plan = result.page_plan
    wb = Workbook()

    def head(ws, row: int, cols: list[str]) -> None:
        for i, c in enumerate(cols, start=1):
            cell = ws.cell(row=row, column=i, value=c)
            cell.font = Font(bold=True, color=WHITE)
            cell.fill = PatternFill("solid", fgColor=INK)
            cell.alignment = Alignment(vertical="center", wrap_text=True)

    def widths(ws, w: list[int]) -> None:
        for i, x in enumerate(w, start=1):
            ws.column_dimensions[get_column_letter(i)].width = x

    # ---- Summary -------------------------------------------------------------------------------------------
    ws = wb.active
    ws.title = "Summary"
    ws["A1"] = "Redline comparison report"
    ws["A1"].font = Font(bold=True, size=16, color=INK)
    rows = [
        ("Reference PDF", result.reference_name), ("Candidate PDF", result.candidate_name),
        ("Verdict", s.verdict), ("Overall similarity", f"{s.overall_score:.1%}"),
        ("Text score", f"{s.text_score:.1%}"), ("Formatting score", f"{s.format_score:.1%}"),
        ("Layout score", f"{s.layout_score:.1%}"),
        ("Visual score", f"{s.visual_score:.1%}" if s.visual_score is not None else "off"),
        ("Pages (reference / candidate)", f"{s.pages_reference} / {s.pages_candidate}"),
        ("Words added", s.words_added), ("Words removed", s.words_removed), ("Words modified", s.words_modified),
        ("Font / size / colour changes", s.typography_changes),
        ("Total issues", s.total_issues), ("Critical", s.by_severity.get("critical", 0)),
        ("Major", s.by_severity.get("major", 0)), ("Minor", s.by_severity.get("minor", 0)),
    ]
    if plan and not plan.identity:
        rows.append(("Page matching", plan.note))
    for i, (k, v) in enumerate(rows, start=3):
        ws.cell(row=i, column=1, value=k).font = Font(bold=True)
        c = ws.cell(row=i, column=2, value=v)
        c.alignment = Alignment(horizontal="left", wrap_text=True)
        if k == "Verdict":
            c.fill = PatternFill("solid", fgColor=VERDICT.get(str(v), WHITE))
            c.font = Font(bold=True)
    r0 = len(rows) + 5
    ws.cell(row=r0, column=1, value="Issues by category").font = Font(bold=True, size=12, color=INK)
    head(ws, r0 + 1, ["Category", "Count"])
    for i, (k, v) in enumerate(sorted(s.by_category.items(), key=lambda kv: -kv[1]), start=r0 + 2):
        ws.cell(row=i, column=1, value=k.replace("_", " ").capitalize())
        ws.cell(row=i, column=2, value=v)
    widths(ws, [34, 60])

    # ---- Issues ----------------------------------------------------------------------------------------------
    wi = wb.create_sheet("Issues")
    cols = ["ID", "Page", "Reference page", "Candidate page", "Severity", "Category", "Message", "Expected", "Actual",
            "Expected chars", "Actual chars"]
    head(wi, 1, cols)
    pm = {p.page: p for p in (plan.pairs if plan else [])}
    order = {"critical": 0, "major": 1, "minor": 2}
    for r, i in enumerate(sorted(result.issues, key=lambda x: (order[x.severity.value], x.page, x.id)), start=2):
        pair = pm.get(i.page)
        vals = [i.id, i.page or "Document", pair.ref_page if pair else (i.page or ""), pair.test_page if pair else (i.page or ""),
                i.severity.value, i.category.value.replace("_", " "), i.message, i.expected or "", i.actual or "",
                len(i.expected or ""), len(i.actual or "")]
        for c, v in enumerate(vals, start=1):
            cell = wi.cell(row=r, column=c, value=v)
            cell.alignment = Alignment(vertical="top", wrap_text=c in (7, 8, 9))
        wi.cell(row=r, column=5).fill = PatternFill("solid", fgColor=SEV[i.severity.value])
    wi.freeze_panes = "A2"
    wi.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{max(2, len(result.issues) + 1)}"
    widths(wi, [8, 10, 11, 11, 10, 16, 52, 36, 36, 10, 10])

    # ---- Pages -----------------------------------------------------------------------------------------------
    wp = wb.create_sheet("Pages")
    cols = ["Page", "Reference page", "Candidate page", "Page score", "Text similarity", "SSIM", "Changed pixels %",
            "Issues", "Status"]
    head(wp, 1, cols)
    for r, p in enumerate(result.pages, start=2):
        pair = pm.get(p.page)
        status = "missing in candidate" if not p.in_candidate else "extra in candidate" if not p.in_reference \
            else ("identical" if p.issue_count == 0 else "differences")
        vals = [p.page, pair.ref_page if pair else p.page, pair.test_page if pair else p.page, round(p.score, 4),
                round(p.text_similarity, 4), p.ssim if p.ssim is not None else "", p.diff_pct if p.diff_pct is not None else "",
                p.issue_count, status]
        for c, v in enumerate(vals, start=1):
            wp.cell(row=r, column=c, value=v)
    wp.freeze_panes = "A2"
    widths(wp, [8, 15, 15, 12, 15, 10, 16, 8, 22])

    # ---- Checks ----------------------------------------------------------------------------------------------
    if result.checks:
        wc = wb.create_sheet("Checks")
        head(wc, 1, ["Check", "Status", "Detail"])
        for r, c in enumerate(result.checks, start=2):
            wc.cell(row=r, column=1, value=c.label)
            cell = wc.cell(row=r, column=2, value=c.status.upper())
            cell.fill = PatternFill("solid", fgColor={"pass": "D1FAE5", "warn": "FEF3C7", "fail": "FEE2E2"}[c.status])
            wc.cell(row=r, column=3, value=c.detail).alignment = Alignment(wrap_text=True)
        widths(wc, [30, 10, 80])

    wb.save(out_path)
    return True
