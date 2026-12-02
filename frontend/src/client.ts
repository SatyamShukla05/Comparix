import type { AdminUser, AuditRow, Batch, Job, Limits, Options, Precheck, Reference, RecentJob, Stats, User } from "../../frontend-contract/types";

export type ProgressJob = Job & { progress_pct?: number; progress_stage?: string; issue_reviews?: Record<string, { status: "open" | "accepted"; note: string; at: string; by: string }> };
export type ShareLink = { id: string; job_id: string; created_at: string; expires_at: string; revoked_at?: string | null };
export type ShareCreated = ShareLink & { token: string };
export type SharedJob = { job: ProgressJob; share: ShareLink };
export type AdminInvitation = { id:string; email:string|null; created_at:string; expires_at:string; accepted_at:string|null; revoked_at:string|null };
export type InvitationCreated = AdminInvitation & { token:string };
const request = async <T,>(url: string, init?: RequestInit): Promise<T> => {
  const response = await fetch(url, { credentials: "same-origin", ...init });
  if (response.status === 401) window.dispatchEvent(new Event("comparix:signed-out"));
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(typeof body.detail === "string" ? body.detail : `Request failed (${response.status})`);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
};
const json = (method: string, value?: unknown): RequestInit => ({ method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(value ?? {}) });

export const api = {
  me: () => request<User>("/api/auth/me").catch(() => null),
  health: () => fetch("/api/health").then(r => r.ok).catch(() => false),
  limits: () => fetch("/api/limits").then(r => r.ok ? r.json() as Promise<Limits> : null).catch(() => null),
  login: (username: string, password: string) => request<User>("/api/auth/login", json("POST", { username, password })),
  signup: (username: string, password: string, email: string, inviteToken?:string) => request<User>("/api/auth/signup", json("POST", { username, password, email: email || null, invite_token:inviteToken||null })),
  logout: () => request<void>("/api/auth/logout", { method: "POST" }),
  history: (limit = 500) => request<RecentJob[]>(`/api/history?limit=${limit}`),
  stats: () => request<Stats>("/api/stats"),
  job: (id: string) => request<ProgressJob>(`/api/jobs/${id}`),
  createDemo: () => request<ProgressJob>("/api/demo", { method: "POST" }),
  createJob: async (reference: File | { url: string } | { id: string }, candidate: File | { url: string }, options: Options) => {
    const form = new FormData();
    const add = (key: "reference" | "candidate", source: File | { url: string } | { id: string }) => {
      if (source instanceof File) form.append(key, source);
      else if ("url" in source) form.append(`${key}_url`, source.url);
      else if (key === "reference") form.append("reference_id", source.id);
    };
    add("reference", reference); add("candidate", candidate); form.append("options", JSON.stringify(options));
    return request<ProgressJob>("/api/jobs", { method: "POST", body: form });
  },
  createBatch: async (reference: File | { url: string } | { id: string } | null, candidates: File[], options: Options, mode: "one_to_many" | "chain") => {
    const form = new FormData();
    if (reference && mode === "one_to_many") {
      if (reference instanceof File) form.append("reference", reference);
      else if ("url" in reference) form.append("reference_url", reference.url);
      else form.append("reference_id", reference.id);
    }
    candidates.forEach(file => form.append("candidates", file)); form.append("options", JSON.stringify(options)); form.append("mode", mode);
    return request<Batch>("/api/batch", { method: "POST", body: form });
  },
  batch: (id: string) => request<Batch>(`/api/batch/${id}`),
  precheck: async (reference: File | { url: string } | { id: string }, candidate: File | { url: string }) => {
    const form = new FormData();
    const add = (key: "reference" | "candidate", source: File | { url: string } | { id: string }) => {
      if (source instanceof File) form.append(key, source);
      else if ("url" in source) form.append(`${key}_url`, source.url);
      else if (key === "reference") form.append("reference_id", source.id);
    };
    add("reference", reference); add("candidate", candidate);
    return request<Precheck>("/api/precheck", { method: "POST", body: form });
  },
  references: () => request<Reference[]>("/api/references"),
  saveReference: async (file: File) => { const form = new FormData(); form.append("file", file); return request<Reference>("/api/references", { method: "POST", body: form }); },
  scanToPdf: async (images: File[], mode: "color" | "gray" | "bw", crop: boolean) => { const form = new FormData(); images.forEach((f,i)=>form.append("images",f,`page-${i+1}.jpg`)); form.append("mode",mode); form.append("crop",String(crop)); const response=await fetch("/api/scan-to-pdf",{method:"POST",credentials:"same-origin",body:form}); if(!response.ok)throw new Error("Could not convert the selected scans to PDF"); return new File([await response.blob()],`scan-${new Date().toISOString().slice(0,10)}.pdf`,{type:"application/pdf"}); },
  deleteJob: (id: string) => request<void>(`/api/jobs/${id}`, { method: "DELETE" }),
  approve: (id: string, status: "approved" | "changes_requested" | "none", note: string) => request<ProgressJob>(`/api/jobs/${id}/approval`, json("POST", { status, note })),
  reviewIssue: (id: string, issueId: string, status: "open" | "accepted", note = "") => request<ProgressJob>(`/api/jobs/${id}/issues/${encodeURIComponent(issueId)}`, json("PATCH", { status, note })),
  shares: (id: string) => request<ShareLink[]>(`/api/jobs/${id}/shares`),
  createShare: (id: string, expiresInDays: number) => request<ShareCreated>(`/api/jobs/${id}/shares`, json("POST", { expires_in_days: expiresInDays })),
  revokeShare: (jobId: string, shareId: string) => request<void>(`/api/jobs/${jobId}/shares/${shareId}`, { method: "DELETE" }),
  shared: (token: string) => request<SharedJob>(`/api/shared/${encodeURIComponent(token)}`),
  users: () => request<AdminUser[]>("/api/admin/users"),
  setRole: (id: string, role: "admin" | "user") => request<User>(`/api/admin/users/${id}/role`, json("POST", { role })),
  audit: () => request<AuditRow[]>("/api/admin/audit?limit=300"),
  invitations: () => request<AdminInvitation[]>("/api/admin/invitations"),
  createInvitation: (email:string, expiresInDays:number) => request<InvitationCreated>("/api/admin/invitations",json("POST",{email:email||null,expires_in_days:expiresInDays})),
  revokeInvitation: (id:string) => request<void>(`/api/admin/invitations/${id}`,{method:"DELETE"}),
  file: (id: string, name: string, sharedToken?: string) => sharedToken ? `/api/shared/${encodeURIComponent(sharedToken)}/files/${name}` : `/api/jobs/${id}/files/${name}`,
};
