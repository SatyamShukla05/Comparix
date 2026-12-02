export type Severity = "critical" | "major" | "minor";
export type Category =
  | "text_missing" | "text_extra" | "text_changed" | "font" | "font_size" | "color"
  | "alignment" | "spacing" | "margin" | "position" | "page_structure" | "visual" | "link" | "placeholder"
  | "data_format" | "spelling" | "table" | "image" | "accessibility" | "security" | "outline" | "form_field" | "rule"
  | "header" | "footer" | "signature" | "watermark";

export interface Issue {
  id: string;
  page: number;
  category: Category;
  severity: Severity;
  message: string;
  bbox_ref: number[] | null;
  bbox_test: number[] | null;
  expected: string | null;
  actual: string | null;
}

export interface PageSummary {
  page: number;
  in_reference: boolean;
  in_candidate: boolean;
  text_similarity: number;
  ssim: number | null;
  diff_pct: number | null;
  issue_count: number;
  score: number;
  by_category: Record<string, number>;
  ref_size: number[] | null;
  test_size: number[] | null;
  diff_image: string | null;
}

export interface UsageRow { name: string; reference: number; candidate: number }

export interface Check { key: string; label: string; status: "pass" | "warn" | "fail"; detail: string }

export interface Summary {
  overall_score: number;
  text_score: number;
  format_score: number;
  layout_score: number;
  visual_score: number | null;
  verdict: "PASS" | "REVIEW" | "FAIL";
  total_issues: number;
  by_severity: Record<Severity, number>;
  by_category: Record<string, number>;
  pages_reference: number;
  pages_candidate: number;
  words_added?: number;
  words_removed?: number;
  words_modified?: number;
  typography_changes?: number;
}

export interface PagePair { page: number; ref_page: number; test_page: number; similarity: number | null }
export interface PagePlan {
  mode: string;
  identity: boolean;
  pairs: PagePair[];
  unmatched_ref: number[];
  unmatched_test: number[];
  reordered: boolean;
  note: string;
}

export interface CompareResult {
  reference_name: string;
  candidate_name: string;
  summary: Summary;
  pages: PageSummary[];
  issues: Issue[];
  insights: string[];
  font_usage: UsageRow[];
  size_usage: UsageRow[];
  color_usage: UsageRow[];
  checks?: Check[];
  ocr_pages?: number[];
  page_plan?: PagePlan | null;
  preflight?: Record<string, PdfInfo> | null;
  notes?: string[];
  files: Record<string, unknown>;
}

export interface Job {
  id: string;
  status: "queued" | "running" | "done" | "failed";
  progress_pct?: number;
  progress_stage?: string;
  issue_reviews?: Record<string, { status: "open" | "accepted"; note: string; at: string; by: string }>;
  reference_name: string;
  candidate_name: string;
  error: string | null;
  created_at: string;
  finished_at: string | null;
  result: CompareResult | null;
  options?: Partial<Options> | null;
  owner?: string | null;
  approval?: Approval | null;
}

export interface Approval { status: "approved" | "changes_requested"; note: string; by: string; at: string }
export interface IssueReview { status: "open" | "accepted"; note: string; by: string; at: string }
export interface ShareLink { id: string; job_id: string; created_at: string; expires_at: string; revoked_at?: string | null }
export interface ShareCreated extends ShareLink { token: string }
export interface SharedJob { job: Job; share: ShareLink }
export interface AdminInvitation { id: string; email: string | null; created_at: string; expires_at: string; accepted_at: string | null; revoked_at: string | null }
export interface InvitationCreated extends AdminInvitation { token: string }

export interface Options {
  pos_tol: number;
  size_tol: number;
  margin_tol: number;
  color_tol: number;
  ignore_case: boolean;
  visual: boolean;
  dpi: number;
  tables: boolean;
  highlight: boolean;
  links: boolean;
  placeholders: boolean;
  formats: boolean;
  spelling: boolean;
  table_cells: boolean;
  images: boolean;
  accessibility: boolean;
  security: boolean;
  outline_forms: boolean;
  ocr: boolean;
  auto_ocr: boolean;
  header_footer: boolean;
  signatures: boolean;
  watermarks: boolean;
  page_mode: PageMode;
  ref_pages: string;
  test_pages: string;
  must_contain: string[];
  must_not_contain: string[];
}

export type PageMode = "all" | "start" | "end" | "custom" | "auto";

export const DEFAULT_OPTIONS: Options = {
  pos_tol: 2, size_tol: 0.5, margin_tol: 3, color_tol: 24,
  ignore_case: false, visual: true, dpi: 100, tables: true, highlight: true, links: true, placeholders: true,
  formats: true, spelling: true, table_cells: true, images: true, accessibility: true, security: true, outline_forms: true,
  ocr: false, auto_ocr: true, header_footer: true, signatures: true, watermarks: true,
  page_mode: "all", ref_pages: "", test_pages: "", must_contain: [], must_not_contain: [],
};

export interface RecentJob {
  id: string;
  status: string;
  progress_pct?: number;
  progress_stage?: string;
  reference_name: string;
  candidate_name: string;
  created_at: string;
  score: number | null;
  verdict: "PASS" | "REVIEW" | "FAIL" | null;
  issues: number | null;
  owner?: string | null;
  approval?: string | null;
}

export interface TrendPoint { id: string; label: string; score: number; issues: number; verdict: string }

export interface Stats {
  total: number;
  completed: number;
  failed: number;
  avg_score: number;
  pass_rate: number;
  total_issues: number;
  verdicts: Record<"PASS" | "REVIEW" | "FAIL", number>;
  severities: Record<Severity, number>;
  categories: Record<string, number>;
  dimensions: Record<"text" | "format" | "layout" | "visual", number>;
  trend: TrendPoint[];
  recent: RecentJob[];
  daily?: DailyPoint[];
  storage?: StorageUsage | null;
}

export interface DailyPoint { date: string; comparisons: number; differences: number }
export interface StorageUsage { bytes: number; documents: number; reports: number }

export interface Reference { id: string; name: string; size: number; created_at: string }
export interface Batch { batch_id: string; jobs: RecentJob[] }

export interface User { id: string; username: string; email: string | null; role: "admin" | "user"; created_at: string }
export interface AdminUser extends User { comparisons: number }
export interface Limits { max_upload_mb: number; max_pages: number; max_batch: number; ocr_available: boolean; signup_enabled: boolean; version: string }
export interface AuditRow { id: number; at: string; user: string; action: string; target: string | null; detail: string | null }

export interface PdfInfo {
  name: string;
  size_bytes: number;
  pages: number;
  status: "ok" | "warning" | "corrupted" | "blocked";
  problems: string[];
  warnings: string[];
  bad_pages: number[];
  encrypted: boolean;
  repaired: boolean;
  kind: string;
  scanned_pages: number[];
  searchable_scan: boolean;
  effective_dpi: number | null;
  resolution: string;
  match_quality: "perfect" | "good" | "poor" | "unsuitable" | string;
  match_note: string;
  page_width: number | null;
  page_height: number | null;
  size_label: string;
  uniform_size: boolean;
  risk: { javascript?: boolean; launch?: boolean; attachments?: number };
  ocr_available: boolean;
}

export interface PageOption { mode: Exclude<PageMode, "all">; label: string; ref: string; test: string }
export interface PairCheck {
  ref_pages: number;
  test_pages: number;
  same_page_count: boolean;
  difference: number;
  ref_size: string;
  test_size: string;
  same_page_size: boolean;
  blockers: string[];
  options: PageOption[];
  can_compare: boolean;
}
export interface Precheck {
  reference: PdfInfo;
  candidate: PdfInfo;
  comparison: PairCheck;
  auto_preview: { pairs: { ref_page: number; test_page: number; similarity: number }[]; unmatched_ref: number[]; unmatched_test: number[] } | null;
}

export interface SnipResult {
  found: boolean;
  method: "image" | "text" | null;
  score: number;
  source_side: "reference" | "candidate";
  target_side: "reference" | "candidate";
  source_page: number;
  target_page: number | null;
  bbox_source: number[];
  bbox_target: number[] | null;
  source_text: string;
  target_text: string;
  text_similarity: number | null;
  ssim: number | null;
  diff_pct: number | null;
  verdict: "identical" | "similar" | "different" | "not_found";
  words_removed: string[];
  words_added: string[];
  images: { source: string; target?: string; diff?: string };
}
