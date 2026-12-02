import type {
  AdminUser, AdminInvitation, AuditRow, Batch, InvitationCreated, Job, Limits, Options, Precheck, Reference, SnipResult, Stats, RecentJob, User, ShareCreated, ShareLink, SharedJob,
} from "./types";

/** Where a PDF comes from: an uploaded file, a Google Drive link, or a reference saved in the library. */
export type Source = File | { url: string; name?: string } | { id: string; name: string };
/** Kept for older imports. */
export type RefSource = Source;

export const isFile = (s: Source | null | undefined): s is File => s instanceof File;
export const isLink = (s: Source | null | undefined): s is { url: string; name?: string } => !!s && !isFile(s) && "url" in s;
export const isSaved = (s: Source | null | undefined): s is { id: string; name: string } => !!s && !isFile(s) && "id" in s;
export const sourceName = (s: Source) => (isFile(s) ? s.name : isLink(s) ? s.name || "Google Drive file" : s.name);

export const SIGNED_OUT = "redline:signed-out";

const errText = async (r: Response, what: string) => {
  const body = await r.json().catch(() => ({}));
  const d = body?.detail;
  if (typeof d === "string") return d;
  if (Array.isArray(d) && d[0]?.msg) return String(d[0].msg).replace(/^Value error, /, "");
  return `${what} failed (${r.status})`;
};

/** fetch + error handling. A 401 on a protected call tells the app to show the sign-in screen. */
async function req(url: string, init: RequestInit | undefined, what: string): Promise<Response> {
  let r: Response;
  try {
    r = await fetch(url, { credentials: "same-origin", ...init });
  } catch {
    throw new Error("Cannot reach the Redline server. Is the backend running on port 8081?");
  }
  if (r.status === 401 && !url.startsWith("/api/auth/login") && !url.startsWith("/api/auth/signup")) {
    window.dispatchEvent(new Event(SIGNED_OUT));
  }
  if (!r.ok) throw new Error(await errText(r, what));
  return r;
}

const json = (body: unknown, method = "POST"): RequestInit => ({
  method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
});

function append(fd: FormData, key: "reference" | "candidate", s: Source) {
  if (isFile(s)) fd.append(key, s);
  else if (isLink(s)) fd.append(`${key}_url`, s.url);
  else if (key === "reference") fd.append("reference_id", s.id);
}

// ---------------------------------------------------------------- public
export async function health(): Promise<boolean> {
  try {
    return (await fetch("/api/health")).ok;
  } catch {
    return false;
  }
}

export async function getLimits(): Promise<Limits | null> {
  try {
    const r = await fetch("/api/limits");
    return r.ok ? r.json() : null;
  } catch {
    return null;
  }
}

// ---------------------------------------------------------------- accounts
export async function me(): Promise<User | null> {
  try {
    const r = await fetch("/api/auth/me", { credentials: "same-origin" });
    return r.ok ? r.json() : null;
  } catch {
    return null;
  }
}
export const login = async (username: string, password: string): Promise<User> =>
  (await req("/api/auth/login", json({ username, password }), "Sign in")).json();
export const signup = async (username: string, password: string, email?: string, inviteToken?: string): Promise<User> =>
  (await req("/api/auth/signup", json({ username, password, email: email || null, invite_token: inviteToken || null }), "Sign up")).json();
export const logout = async (): Promise<void> => {
  await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" }).catch(() => undefined);
};
export const adminUsers = async (): Promise<AdminUser[]> => (await req("/api/admin/users", undefined, "Loading users")).json();
export const adminSetRole = async (id: string, role: "admin" | "user"): Promise<User> =>
  (await req(`/api/admin/users/${id}/role`, json({ role }), "Changing role")).json();
export const adminAudit = async (limit = 200): Promise<AuditRow[]> =>
  (await req(`/api/admin/audit?limit=${limit}`, undefined, "Loading audit log")).json();
export const adminInvitations = async (): Promise<AdminInvitation[]> =>
  (await req("/api/admin/invitations", undefined, "Loading invitations")).json();
export const createInvitation = async (email?: string, expiresInDays = 7): Promise<InvitationCreated> =>
  (await req("/api/admin/invitations", json({ email: email || null, expires_in_days: expiresInDays }), "Creating invitation")).json();
export async function revokeInvitation(id: string): Promise<void> {
  await req(`/api/admin/invitations/${id}`, { method: "DELETE" }, "Revoking invitation");
}

// ---------------------------------------------------------------- checks + scanning
export async function precheck(reference: Source, candidate: Source): Promise<Precheck> {
  const fd = new FormData();
  append(fd, "reference", reference);
  append(fd, "candidate", candidate);
  return (await req("/api/precheck", { method: "POST", body: fd }, "Checking files")).json();
}

export async function scanToPdf(images: Blob[], mode: "color" | "gray" | "bw", crop: boolean): Promise<File> {
  const fd = new FormData();
  images.forEach((b, i) => fd.append("images", b, `page-${i + 1}.jpg`));
  fd.append("mode", mode);
  fd.append("crop", String(crop));
  const r = await req("/api/scan-to-pdf", { method: "POST", body: fd }, "Scanning");
  return new File([await r.blob()], `scan-${new Date().toISOString().slice(0, 10)}.pdf`, { type: "application/pdf" });
}

// ---------------------------------------------------------------- comparisons
export async function createJob(reference: Source, candidate: Source, options: Options): Promise<Job> {
  const fd = new FormData();
  append(fd, "reference", reference);
  append(fd, "candidate", candidate);
  fd.append("options", JSON.stringify(options));
  return (await req("/api/jobs", { method: "POST", body: fd }, "Upload")).json();
}

export async function rerunJob(id: string, options: Options): Promise<Job> {
  return (await req(`/api/jobs/${id}/rerun`, json(options), "Re-run")).json();
}

export async function createBatch(
  reference: Source | null, candidates: File[], options: Options, mode: "one_to_many" | "chain" = "one_to_many",
): Promise<Batch> {
  const fd = new FormData();
  if (reference && mode === "one_to_many") append(fd, "reference", reference);
  candidates.forEach((c) => fd.append("candidates", c));
  fd.append("options", JSON.stringify(options));
  fd.append("mode", mode);
  return (await req("/api/batch", { method: "POST", body: fd }, "Batch upload")).json();
}

export const getBatch = async (id: string): Promise<Batch> => (await req(`/api/batch/${id}`, undefined, "Loading batch")).json();
export const getJob = async (id: string): Promise<Job> => (await req(`/api/jobs/${id}`, undefined, "Loading comparison")).json();
export const createDemo = async (): Promise<Job> => (await req("/api/demo", { method: "POST" }, "Starting sample")).json();
export const getStats = async (): Promise<Stats> => (await req("/api/stats", undefined, "Loading dashboard")).json();
export const getHistory = async (limit = 200): Promise<RecentJob[]> =>
  (await req(`/api/history?limit=${limit}`, undefined, "Loading history")).json();

export async function deleteJob(id: string): Promise<void> {
  const r = await fetch(`/api/jobs/${id}`, { method: "DELETE", credentials: "same-origin" });
  if (!r.ok && r.status !== 404) throw new Error(await errText(r, "Delete"));
}

export async function snipJob(
  id: string, side: "reference" | "candidate", page: number, bbox: number[], allPages: boolean,
): Promise<SnipResult> {
  return (await req(`/api/jobs/${id}/snip`, json({ side, page, bbox, all_pages: allPages }), "Snip")).json();
}

export async function setApproval(id: string, status: "approved" | "changes_requested" | "none", note = ""): Promise<Job> {
  return (await req(`/api/jobs/${id}/approval`, json({ status, note }), "Saving decision")).json();
}

// ---------------------------------------------------------------- reference library
export const listReferences = async (): Promise<Reference[]> => (await req("/api/references", undefined, "Loading library")).json();
export async function saveReference(file: File, name?: string): Promise<Reference> {
  const fd = new FormData();
  fd.append("file", file);
  if (name) fd.append("name", name);
  return (await req("/api/references", { method: "POST", body: fd }, "Saving reference")).json();
}
export async function deleteReference(id: string): Promise<void> {
  const r = await fetch(`/api/references/${id}`, { method: "DELETE", credentials: "same-origin" });
  if (!r.ok && r.status !== 404) throw new Error(await errText(r, "Delete"));
}

export async function reviewIssue(id: string, issueId: string, status: "open" | "accepted", note = ""): Promise<Job> {
  return (await req(`/api/jobs/${id}/issues/${encodeURIComponent(issueId)}`, json({ status, note }, "PATCH"), "Saving issue review")).json();
}
export const listShares = async (id: string): Promise<ShareLink[]> => (await req(`/api/jobs/${id}/shares`, undefined, "Loading share links")).json();
export async function createShare(id: string, expiresInDays = 30): Promise<ShareCreated> {
  return (await req(`/api/jobs/${id}/shares`, json({ expires_in_days: expiresInDays }), "Creating share link")).json();
}
export async function revokeShare(jobId: string, shareId: string): Promise<void> {
  await req(`/api/jobs/${jobId}/shares/${shareId}`, { method: "DELETE" }, "Revoking share link");
}
export const getSharedJob = async (token: string): Promise<SharedJob> => (await req(`/api/shared/${encodeURIComponent(token)}`, undefined, "Opening shared comparison")).json();
export const fileUrl = (id: string, name: string, download = false, shareToken?: string) =>
  shareToken ? `/api/shared/${encodeURIComponent(shareToken)}/files/${name}` : `/api/jobs/${id}/files/${name}${download ? "?download=true" : ""}`;
