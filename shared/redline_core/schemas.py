from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class Category(str, Enum):
    text_missing = "text_missing"
    text_extra = "text_extra"
    text_changed = "text_changed"
    font = "font"
    font_size = "font_size"
    color = "color"
    alignment = "alignment"
    spacing = "spacing"
    margin = "margin"
    position = "position"
    page_structure = "page_structure"
    visual = "visual"
    link = "link"
    placeholder = "placeholder"
    data_format = "data_format"
    spelling = "spelling"
    table = "table"
    image = "image"
    accessibility = "accessibility"
    security = "security"
    outline = "outline"
    form_field = "form_field"
    rule = "rule"
    header = "header"
    footer = "footer"
    signature = "signature"
    watermark = "watermark"


class Severity(str, Enum):
    critical = "critical"
    major = "major"
    minor = "minor"


class CompareOptions(BaseModel):
    pos_tol: float = Field(2.0, ge=0, description="Horizontal/vertical shift tolerance (pt)")
    size_tol: float = Field(0.5, ge=0, description="Font size tolerance (pt)")
    margin_tol: float = Field(3.0, ge=0, description="Margin tolerance (pt)")
    color_tol: float = Field(24.0, ge=0, description="RGB distance tolerance")
    ignore_case: bool = False
    visual: bool = True
    dpi: int = Field(100, ge=50, le=200)
    diff_threshold: int = Field(40, ge=5, le=255)
    tables: bool = True
    highlight: bool = True
    links: bool = True
    placeholders: bool = True
    formats: bool = True
    spelling: bool = True
    table_cells: bool = True
    images: bool = True
    accessibility: bool = True
    security: bool = True
    outline_forms: bool = True
    ocr: bool = False
    auto_ocr: bool = True  # switch OCR on by itself when scanned pages are found (needs Tesseract)
    header_footer: bool = True
    signatures: bool = True
    watermarks: bool = True
    page_mode: Literal["all", "start", "end", "custom", "auto"] = "all"
    ref_pages: str = Field("", max_length=200, description="custom page list for the reference, e.g. '1-3, 5'")
    test_pages: str = Field("", max_length=200, description="custom page list for the candidate")
    must_contain: list[str] = []
    must_not_contain: list[str] = []


class Issue(BaseModel):
    id: str
    page: int  # 1-based; 0 = document level
    category: Category
    severity: Severity
    message: str
    bbox_ref: list[float] | None = None  # [x0, y0, x1, y1] in PDF points (top-left origin)
    bbox_test: list[float] | None = None
    expected: str | None = None
    actual: str | None = None


class PageSummary(BaseModel):
    page: int
    in_reference: bool = True
    in_candidate: bool = True
    text_similarity: float = 0.0
    ssim: float | None = None
    diff_pct: float | None = None
    issue_count: int = 0
    score: float = 0.0
    by_category: dict[str, int] = {}
    ref_size: list[float] | None = None
    test_size: list[float] | None = None
    diff_image: str | None = None


class UsageRow(BaseModel):
    name: str
    reference: int
    candidate: int


class PagePair(BaseModel):
    page: int  # page number inside the aligned view documents
    ref_page: int
    test_page: int
    similarity: float | None = None


class PagePlan(BaseModel):
    mode: str = "all"
    identity: bool = True  # True -> page n of one PDF is compared with page n of the other
    pairs: list[PagePair] = []
    unmatched_ref: list[int] = []
    unmatched_test: list[int] = []
    reordered: bool = False
    note: str = ""


class Check(BaseModel):
    key: str
    label: str
    status: str  # pass | warn | fail
    detail: str


class Summary(BaseModel):
    overall_score: float
    text_score: float
    format_score: float
    layout_score: float
    visual_score: float | None
    verdict: str  # PASS | REVIEW | FAIL
    total_issues: int
    by_severity: dict[str, int]
    by_category: dict[str, int]
    pages_reference: int
    pages_candidate: int
    words_added: int = 0
    words_removed: int = 0
    words_modified: int = 0
    typography_changes: int = 0


class CompareResult(BaseModel):
    reference_name: str
    candidate_name: str
    summary: Summary
    pages: list[PageSummary]
    issues: list[Issue]
    insights: list[str]
    font_usage: list[UsageRow]
    size_usage: list[UsageRow]
    color_usage: list[UsageRow]
    checks: list[Check] = []
    ocr_pages: list[int] = []
    page_plan: PagePlan | None = None
    preflight: dict[str, Any] = {}
    notes: list[str] = []
    files: dict[str, Any] = {}


class RecentJob(BaseModel):
    id: str
    status: str
    progress_pct: int = 0
    progress_stage: str = "Queued"
    reference_name: str
    candidate_name: str
    created_at: str
    score: float | None = None
    verdict: str | None = None
    issues: int | None = None
    owner: str | None = None
    approval: str | None = None


class TrendPoint(BaseModel):
    id: str
    label: str
    score: float
    issues: int
    verdict: str


class DailyPoint(BaseModel):
    date: str  # YYYY-MM-DD (UTC)
    comparisons: int
    differences: int


class StorageUsage(BaseModel):
    bytes: int
    documents: int  # uploaded PDFs (2 per comparison) + saved references
    reports: int


class Stats(BaseModel):
    total: int
    completed: int
    failed: int
    avg_score: float
    pass_rate: float
    total_issues: int
    verdicts: dict[str, int]
    severities: dict[str, int]
    categories: dict[str, int]
    dimensions: dict[str, float]
    trend: list[TrendPoint]
    recent: list[RecentJob]
    daily: list[DailyPoint] = []
    storage: StorageUsage | None = None


class ReferenceOut(BaseModel):
    id: str
    name: str
    size: int
    created_at: str


class BatchOut(BaseModel):
    batch_id: str
    jobs: list[RecentJob]


class JobOut(BaseModel):
    id: str
    status: str
    progress_pct: int = 0
    progress_stage: str = "Queued"
    issue_reviews: dict[str, dict[str, Any]] = Field(default_factory=dict)
    reference_name: str
    candidate_name: str
    error: str | None = None
    created_at: str
    finished_at: str | None = None
    options: dict | None = None
    owner: str | None = None
    approval: dict | None = None
    result: CompareResult | None = None


class UserOut(BaseModel):
    id: str
    username: str
    email: str | None = None
    role: str
    created_at: str


class SignupIn(BaseModel):
    username: str = Field(..., min_length=3, max_length=32)
    password: str = Field(..., min_length=6, max_length=128)
    email: str | None = Field(None, max_length=255)
    invite_token: str | None = Field(None, max_length=100)


class LoginIn(BaseModel):
    username: str
    password: str


class ApprovalIn(BaseModel):
    status: Literal["approved", "changes_requested", "none"]
    note: str = Field("", max_length=500)


class IssueReviewIn(BaseModel):
    status: Literal["open", "accepted"]
    note: str = Field("", max_length=500)


class ShareCreateIn(BaseModel):
    expires_in_days: int = Field(30, ge=1, le=365)


class SnipIn(BaseModel):
    side: Literal["reference", "candidate"]
    page: int = Field(..., ge=1)
    bbox: list[float] = Field(..., min_length=4, max_length=4)
    all_pages: bool = True


class AuditRow(BaseModel):
    id: int
    at: str
    user: str
    action: str
    target: str | None = None
    detail: str | None = None
