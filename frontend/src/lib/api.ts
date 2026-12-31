const BACKEND_URL = process.env.NEXT_PUBLIC_BACKEND_URL || "http://localhost:8001";

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

async function request<T>(
  path: string,
  token: string,
  init?: RequestInit
): Promise<T> {
  const res = await fetch(`${BACKEND_URL}${path}`, {
    cache: "no-store",
    ...init,
    headers: {
      Authorization: `Bearer ${token}`,
      ...(init?.body && !(init.body instanceof FormData) ? { "Content-Type": "application/json" } : {}),
      ...init?.headers,
    },
  });

  if (!res.ok) {
    let message = `Request failed with status ${res.status}`;
    try {
      const data = await res.json();
      // A list = the backend's field-by-field validation errors.
      const detail = Array.isArray(data.detail) ? data.detail.map((d: { msg?: string }) => d.msg).join(". ") : data.detail;
      message = detail || data.error || message;
    } catch {
      // ignore body parse errors
    }
    throw new ApiError(message, res.status);
  }

  if (res.status === 204) return undefined as T;
  const contentType = res.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    return res.json();
  }
  return res.blob() as unknown as T;
}

// ─────────────────────────── Types ───────────────────────────

// Project mode of the Description Finder section (descriptions only). Every
// other mode runs the full entities/roles + products analysis.
export const DESCRIPTION_MODE = "description" as const;

export interface Project {
  id: string;
  name: string;
  description: string | null;
  mode: "classification" | "generation" | "both" | typeof DESCRIPTION_MODE;
  total_companies: number;
  created_at: string;
  updated_at: string;
  latest_job_status: string | null;
  // Companies per status; only when one project is asked for.
  counts: Partial<Record<CompanyStatus, number>> | null;
}

export type JobStatus = "PENDING" | "QUEUED" | "RUNNING" | "PAUSED" | "COMPLETED" | "FAILED" | "CANCELLED";

export interface Job {
  id: string;
  project_id: string;
  status: JobStatus;
  mode: string;
  concurrency: number;
  total: number;
  done: number;
  failed: number;
  needs_source: number | null;
  error_message: string | null;
  note: string | null; // why a running job is waiting right now
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
}

/** What a new run should process. */
export type JobScope = "pending" | "failed" | "needs_source";

/** Which columns of the uploaded file hold what. */
export interface ColumnChoice {
  native_id: string | null;
  company_name: string | null;
  url: string | null;
  location: string[];
}

export interface UploadCsvResult {
  saved: boolean; // false = only a preview, nothing was changed
  columns: string[];
  chosen: ColumnChoice;
  total_rows: number;
  with_website: number;
  with_email_website: number;
  skipped: number;
  problems: { row: number; message: string }[];
  duplicate_ids: number;
  unusable_websites: number;
  emails_removed: number;
  preview: { native_id: string | null; company_name: string; location: string | null; url: string | null }[];
}

export type CompanyStatus = "pending" | "done" | "needs_source" | "failed";
export type CompanyFilter = CompanyStatus | "no_products";

export interface Company {
  id: string;
  row_index: number;
  native_id: string | null;
  company_name: string;
  location: string | null;
  url: string | null;
  status: CompanyStatus;
  url_read_source: "direct_fetch" | "jina_reader" | "compound_beta" | "web_search" | "name_location" | "none" | null;
  url_error: string | null;
  source_url: string | null; // the page the facts came from
  description: string | null;
  display_label: string | null;
  confidence_level: string | null; // High | Medium | Low
  products_count: number;
  error_message: string | null;
}

export interface CompanyProduct {
  name: string;
  kind: "product" | "service";
  source: "website" | "web_search";
  proof_text: string | null; // the sentence that names it
  proof_url: string | null; // the page it is on
  role: string; // "" = no listed role
  entity: string;
  business_types: string;
}

export interface ProjectStats {
  total_companies: number;
  with_products: number;
  needs_source: number;
  no_listed_role: number;
  total_products: number;
  quoted_products: number;
  hidden_products: number;
  by_category: Record<string, number>;
}

export type ExportKind = "entities" | "products" | "descriptions";

export interface CompanyPage {
  companies: Company[];
  next_cursor: string | null;
  total: number;
}

export interface ApiKey {
  id: string;
  provider: string;
  label: string;
  masked_key: string;
  model_name: string | null;
  base_url: string | null;
  is_active: boolean;
  created_at: string;
  problem: string | null; // why the provider refuses this key
  checked_at: string | null;
}

export interface ModelUsage {
  tag: string;
  requests_today: number;
  tokens_today: number;
  cached_tokens_today: number;
  requests_month: number;
  tokens_month: number;
  limit_requests_per_day: number | null;
  limit_tokens_per_day: number | null;
  remaining_requests_today: number | null;
  remaining_tokens_today: number | null;
  live_remaining_tokens: number | null;
  live_limit_tokens: number | null;
  live_reset_tokens_s: number | null;
  last_used_at: string | null;
}

export interface KeyUsage {
  key_ref: string;
  provider: string;
  label: string;
  masked_key: string;
  is_system: boolean;
  requests_today: number;
  tokens_today: number;
  requests_month: number;
  tokens_month: number;
  last_used_at: string | null;
  models: ModelUsage[];
}

export interface ProviderUsageSummary {
  provider: string;
  key_count: number;
  requests_today: number;
  tokens_today: number;
  requests_month: number;
  tokens_month: number;
}

// ─────────────────────────── Projects ───────────────────────────

export const api = {
  listProjects: (token: string) => request<Project[]>("/api/projects", token),

  createProject: (token: string, body: { name: string; description?: string; mode: string }) =>
    request<Project>("/api/projects", token, { method: "POST", body: JSON.stringify(body) }),

  getProject: (token: string, id: string) => request<Project>(`/api/projects/${id}`, token),

  deleteProject: (token: string, id: string) =>
    request<{ status: string }>(`/api/projects/${id}`, token, { method: "DELETE" }),

  /**
   * `preview`: only reports what would be imported (nothing is changed), so
   * the user can check the columns first. `columns` null = detect them.
   */
  uploadCsv: (token: string, projectId: string, file: File, columns: ColumnChoice | null, preview: boolean) => {
    const form = new FormData();
    form.append("file", file);
    form.append("preview", String(preview));
    if (columns) form.append("columns", JSON.stringify(columns));
    return request<UploadCsvResult>(`/api/projects/${projectId}/upload-csv`, token, { method: "POST", body: form });
  },

  // ─────────────────────────── Jobs ───────────────────────────

  createJob: (token: string, body: { project_id: string; concurrency?: number; what?: JobScope }) =>
    request<Job>("/api/jobs", token, { method: "POST", body: JSON.stringify(body) }),

  getJob: (token: string, id: string) => request<Job>(`/api/jobs/${id}`, token),

  listJobsForProject: (token: string, projectId: string) =>
    request<Job[]>(`/api/jobs/project/${projectId}`, token),

  pauseJob: (token: string, id: string) =>
    request<{ status: string }>(`/api/jobs/${id}/pause`, token, { method: "POST" }),

  resumeJob: (token: string, id: string) =>
    request<{ status: string }>(`/api/jobs/${id}/resume`, token, { method: "POST" }),

  cancelJob: (token: string, id: string) =>
    request<{ status: string }>(`/api/jobs/${id}/cancel`, token, { method: "POST" }),

  // ─────────────────────────── Companies ───────────────────────────

  listCompanies: (
    token: string,
    params: { projectId: string; cursor?: string; limit?: number; status?: CompanyFilter; search?: string }
  ) => {
    const query = new URLSearchParams({ project_id: params.projectId });
    if (params.cursor) query.set("cursor", params.cursor);
    if (params.limit) query.set("limit", String(params.limit));
    if (params.status) query.set("status", params.status);
    if (params.search) query.set("search", params.search);
    return request<CompanyPage>(`/api/companies?${query.toString()}`, token);
  },

  getCompanyProducts: (token: string, companyId: string) =>
    request<{ company_id: string; products: CompanyProduct[] }>(
      `/api/companies/${companyId}/products`,
      token
    ),

  // ─────────────────────────── Export ───────────────────────────

  /** Builds the file on the server; the returned link works for one hour. */
  prepareExport: async (token: string, projectId: string, fmt: "csv" | "json", kind: ExportKind) => {
    const ready = await request<{ download_path: string; filename: string; size_bytes: number }>(
      `/api/export/${projectId}?fmt=${fmt}&kind=${kind}`,
      token,
      { method: "POST" }
    );
    return { ...ready, url: `${BACKEND_URL}${ready.download_path}` };
  },

  getStats: (token: string, projectId: string) => request<ProjectStats>(`/api/export/${projectId}/stats`, token),

  // ─────────────────────────── Settings ───────────────────────────

  listApiKeys: (token: string) => request<ApiKey[]>("/api/settings/keys", token),

  addApiKey: (
    token: string,
    body: { provider: string; label: string; api_key: string; model_name?: string; base_url?: string }
  ) => request<ApiKey>("/api/settings/keys", token, { method: "POST", body: JSON.stringify(body) }),

  /**
   * Accepts one label plus one-or-more comma/newline-separated keys.
   * A single key keeps the label as typed; multiple keys are auto-numbered
   * "<label> 1", "<label> 2", ... server-side.
   */
  addApiKeysBulk: (
    token: string,
    body: { provider: string; label: string; api_keys: string; model_name?: string; base_url?: string }
  ) => request<ApiKey[]>("/api/settings/keys/bulk", token, { method: "POST", body: JSON.stringify(body) }),

  toggleApiKey: (token: string, id: string) =>
    request<{ id: string; is_active: boolean }>(`/api/settings/keys/${id}/toggle`, token, { method: "PATCH" }),

  deleteApiKey: (token: string, id: string) =>
    request<{ status: string }>(`/api/settings/keys/${id}`, token, { method: "DELETE" }),

  getKeyUsage: (token: string) => request<KeyUsage[]>("/api/settings/usage", token),

  getUsageSummary: (token: string) => request<ProviderUsageSummary[]>("/api/settings/usage/summary", token),

  checkApiKeys: (token: string) => request<ApiKey[]>("/api/settings/keys/check", token, { method: "POST" }),

  /** A link to one job's live progress. Holds a ticket for just that, not the login. */
  streamUrl: async (token: string, jobId: string) => {
    const { ticket } = await request<{ ticket: string }>(`/api/stream/${jobId}/ticket`, token, { method: "POST" });
    return `${BACKEND_URL}/api/stream/${jobId}?ticket=${encodeURIComponent(ticket)}`;
  },
};

export { BACKEND_URL };
