"""Standalone HTML briefing: one self-contained file (inline CSS) that can be mailed or opened anywhere."""
from __future__ import annotations

from datetime import datetime
from html import escape as e

from ..schemas import CompareResult

LOGO = ('<svg width="34" height="34" viewBox="0 0 40 40" aria-hidden="true"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0" stop-color="#ff5a5f"/><stop offset="1" stop-color="#7c3aed"/></linearGradient></defs>'
        '<rect width="40" height="40" rx="11" fill="url(#g)"/><path d="M12 10h11l6 6v14a2 2 0 0 1-2 2H12a2 2 0 0 1-2-2V12a2 2 0 0 1 2-2z" '
        'fill="#fff" fill-opacity=".95"/><path d="M14 22h12" stroke="#ff2d55" stroke-width="2.6" stroke-linecap="round"/>'
        '<path d="M14 26.5h8" stroke="#94a3b8" stroke-width="2" stroke-linecap="round"/></svg>')

CSS = """
:root{--ink:#1f2347;--mut:#667085;--line:#e8e9f5;--bg:#f6f5ff}
*{box-sizing:border-box}body{margin:0;font:14px/1.5 'Segoe UI',system-ui,sans-serif;color:var(--ink);background:var(--bg)}
.wrap{max-width:1080px;margin:0 auto;padding:28px 20px 60px}
header{display:flex;align-items:center;gap:12px;margin-bottom:18px}
.brand{font-weight:800;font-size:24px;letter-spacing:-.02em}.brand b{color:#ff2d55}
.hero{background:linear-gradient(120deg,#6d4aff,#ff4d6d 70%,#ff9a3c);color:#fff;border-radius:20px;padding:26px 28px;display:flex;flex-wrap:wrap;gap:24px;align-items:center}
.hero h1{margin:0 0 4px;font-size:22px}.hero p{margin:0;opacity:.9}
.score{font-size:54px;font-weight:800;line-height:1}.badge{display:inline-block;border-radius:999px;padding:4px 12px;font-weight:700;font-size:12px;background:#fff;color:var(--ink)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:18px 0}
.tile{background:#fff;border:1px solid var(--line);border-radius:14px;padding:14px 16px}.tile b{display:block;font-size:26px}.tile span{color:var(--mut);font-size:12px}
.add b{color:#12a150}.rem b{color:#e5383b}.mod b{color:#e8890c}.typ b{color:#7c3aed}
section{background:#fff;border:1px solid var(--line);border-radius:16px;padding:18px 20px;margin:16px 0}
h2{margin:0 0 12px;font-size:16px}table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:left;color:var(--mut);font-weight:600;padding:8px 10px;border-bottom:2px solid var(--line)}td{padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}
.sev{border-radius:6px;padding:2px 8px;font-size:11px;font-weight:700;text-transform:uppercase}
.critical{background:#fee2e2;color:#b91c1c}.major{background:#ffedd5;color:#c2410c}.minor{background:#fef9c3;color:#a16207}
.bar{height:10px;border-radius:99px;background:#eef0fb;overflow:hidden;display:flex}.bar i{display:block;height:100%}
.chk{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px}.c{border-radius:12px;padding:10px 12px;border:1px solid var(--line)}
.pass{background:#ecfdf5}.warn{background:#fffbeb}.fail{background:#fef2f2}.c small{color:var(--mut);display:block}
footer{color:var(--mut);font-size:12px;margin-top:24px;text-align:center}
@media print{body{background:#fff}.wrap{padding:0}}
"""


def write_summary_html(result: CompareResult, out_path: str, user: str | None = None) -> None:
    s = result.summary
    plan = result.page_plan
    pm = {p.page: p for p in (plan.pairs if plan else [])}
    total = max(s.total_issues, 1)
    bar = "".join(f'<i style="width:{s.by_severity.get(k, 0) / total * 100:.1f}%;background:{c}"></i>'
                  for k, c in (("critical", "#e5383b"), ("major", "#f59e0b"), ("minor", "#facc15")))
    cats = "".join(f"<tr><td>{e(k.replace('_', ' ').capitalize())}</td><td>{v}</td></tr>"
                   for k, v in sorted(s.by_category.items(), key=lambda kv: -kv[1]))
    pages = "".join(
        f"<tr><td>{p.page}</td><td>{pm[p.page].ref_page if p.page in pm else p.page}</td>"
        f"<td>{pm[p.page].test_page if p.page in pm else p.page}</td><td>{p.score:.0%}</td><td>{p.issue_count}</td></tr>"
        for p in result.pages)
    order = {"critical": 0, "major": 1, "minor": 2}
    issues = "".join(
        f'<tr><td>{e(i.id)}</td><td>{i.page or "Doc"}</td><td><span class="sev {i.severity.value}">{i.severity.value}</span></td>'
        f"<td>{e(i.category.value.replace('_', ' '))}</td><td>{e(i.message)}"
        + (f"<br><small>{e(i.expected or '')} → {e(i.actual or '')}</small>" if i.expected or i.actual else "") + "</td></tr>"
        for i in sorted(result.issues, key=lambda x: (order[x.severity.value], x.page))[:400])
    checks = "".join(f'<div class="c {c.status}"><b>{e(c.label)}</b><small>{e(c.detail)}</small></div>' for c in result.checks)
    more = f"<p><small>Showing the first 400 of {len(result.issues)} issues. The Excel report lists all of them.</small></p>" \
        if len(result.issues) > 400 else ""
    note = f"<p><b>Page matching:</b> {e(plan.note)}</p>" if plan and plan.note else ""
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Redline summary: {e(result.candidate_name)}</title><style>{CSS}</style></head><body><div class="wrap">
<header>{LOGO}<div class="brand">red<b>line</b></div></header>
<div class="hero"><div><div class="score">{s.overall_score:.0%}</div><span class="badge">{e(s.verdict)}</span></div>
<div><h1>{e(result.candidate_name)}</h1><p>compared with {e(result.reference_name)} · {s.pages_reference} vs {s.pages_candidate} pages</p></div></div>
<div class="grid">
<div class="tile"><b>{len(result.pages)}</b><span>Pages analysed</span></div>
<div class="tile add"><b>+{s.words_added}</b><span>Words added</span></div>
<div class="tile rem"><b>−{s.words_removed}</b><span>Words removed</span></div>
<div class="tile mod"><b>~{s.words_modified}</b><span>Words modified</span></div>
<div class="tile typ"><b>{s.typography_changes}</b><span>Font / size / colour changes</span></div>
<div class="tile"><b>{s.total_issues}</b><span>Total issues</span></div></div>
<section><h2>Severity</h2><div class="bar">{bar}</div>
<p><span class="sev critical">critical {s.by_severity.get('critical', 0)}</span> <span class="sev major">major {s.by_severity.get('major', 0)}</span>
<span class="sev minor">minor {s.by_severity.get('minor', 0)}</span></p>{note}</section>
<section><h2>Document checks</h2><div class="chk">{checks}</div></section>
<section><h2>Issues by category</h2><table><tr><th>Category</th><th>Count</th></tr>{cats}</table></section>
<section><h2>Pages</h2><table><tr><th>Page</th><th>Reference page</th><th>Candidate page</th><th>Score</th><th>Issues</th></tr>{pages}</table></section>
<section><h2>All issues</h2><table><tr><th>ID</th><th>Page</th><th>Severity</th><th>Category</th><th>Details</th></tr>{issues}</table>{more}</section>
<footer>Generated by Redline on {datetime.now():%d %b %Y, %H:%M}{(' for ' + e(user)) if user else ''}</footer>
</div></body></html>"""
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)
