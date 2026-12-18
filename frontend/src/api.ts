export interface DesktopNotifyPreferences {
  enabled: boolean;
  jobs: boolean;
  instance: boolean;
}

export interface UserPreferences {
  blur_thumbs: boolean;
  desktop_notify: DesktopNotifyPreferences;
}

export interface CurrentUser {
  username: string;
  role: "admin" | "user";
}

export interface ModelInfo {
  key: string;
  name: string;
  family: string;
  supports_edit: boolean;
  qwen_variant: string | null;
  sampler: string;
  steps: number;
  cfg: number;
  clip_skip: number;
  prompt_prefix: string;
  negative_prompt: string;
}

export interface GrabberStatus {
  enabled: boolean;
  online: boolean;
  account: string | null;
  version: string | null;
  connected_at: string | null;
  request_id: string | null;
  state: string | null;
  gpu: string | null;
  attempt: number | null;
  detail: string | null;
}

export interface NotificationEvent {
  id: string;
  event_key: string;
  level: string;
  title: string;
  body: string;
  created_at: string;
}

export interface InstanceStatus {
  state: "stopped" | "starting" | "idle" | "busy" | "stopping" | "error";
  gpu: string;
  session_name: string;
  idle_timeout_minutes: number;
  idle_remaining_seconds: number | null;
  balance: number | null;
  usage_rate: number | null;
  active_assignments: number;
  queued_jobs: number;
  current_job_id: string | null;
  last_error: string | null;
  attempting_gpu: string | null;
  waiting_gpu: boolean;
  adopt_web_sessions: boolean;
  upload_max_mb: number;
  edit_max_reference_images: number;
  edit_model_key: string;
  last_keepalive_at?: string | null;
  last_keepalive_ok?: boolean | null;
  last_keepalive_error?: string | null;
  keepalive_fail_streak?: number;
  grabber?: GrabberStatus;
  latest_notification?: NotificationEvent | null;
}

export type JobStage = "queued" | "gpu" | "env" | "load" | "generate" | "transfer";

export interface JobProgress {
  stage: JobStage;
  detail: string;
  pct: number | null;
  i: number | null;
  n: number;
  step: number | null;
  steps: number | null;
  attempt_gpu: string | null;
  attempt_round: number | null;
  max_rounds: number | null;
  web_gpu_detected: string | null;
  cli_gpu_unavailable: boolean;
  failed_stage: JobStage | null;
  stage_timings: Record<string, number>;
  elapsed_sec: number | null;
  estimated_remaining_sec: number | null;
  eta_note?: string | null;
  eta_computed_at?: number | null;
  can_cancel: boolean;
}

export interface JobItem {
  id: string;
  owner?: string;
  last_operator?: string | null;
  global_priority?: number;
  status: "queued" | "running" | "done" | "failed" | "cancelled";
  job_type: "txt2img" | "edit" | "upload";
  model_key: string;
  model_name: string;
  prompt: string;
  effective_prompt: string;
  negative_prompt: string;
  width: number;
  height: number;
  count: number;
  seed: number | null;
  steps: number;
  cfg: number;
  sampler: string;
  clip_skip: number;
  source_image_id: string | null;
  reference_image_ids: string[];
  stage_timings?: Record<string, number>;
  gpu_name?: string | null;
  cold_load?: boolean | null;
  failed_stage?: JobStage | null;
  queue_position?: number | null;
  ahead_total?: number | null;
  ahead_other_users?: number | null;
  priority?: number;
  batched?: boolean;
  discarded?: boolean;
  dismissed?: boolean;
  error: string | null;
  log?: string | null;
  progress?: JobProgress;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface ImageItem {
  id: string;
  owner?: string;
  job_id: string;
  model_key: string;
  model_name: string;
  prompt: string;
  effective_prompt: string;
  negative_prompt: string;
  width: number;
  height: number;
  seed: number;
  steps: number;
  cfg: number;
  sampler: string;
  clip_skip: number;
  elapsed_sec: number | null;
  source: "txt2img" | "edit" | "upload";
  source_image_id: string | null;
  reference_image_ids: string[];
  edit_instruction: string | null;
  created_at: string;
}

export type ImageNode = ImageItem | { id: string; deleted: true };

export interface ImageDetailResponse {
  image: ImageItem;
  chain: ImageNode[];
  references: ImageNode[];
}

export interface AdminUserStat {
  username: string;
  role: "admin" | "user" | "removed" | string;
  job_count: number;
  image_count: number;
  failed_count: number;
  last_active_at: string | null;
  total_gpu_service_sec: number;
}

export interface SessionEventItem {
  id: string;
  source: "extension" | "server" | string;
  event_type: string;
  severity: "info" | "warning" | "error" | string;
  occurred_at: string;
  received_at: string;
  gpu: string | null;
  endpoint: string | null;
  conn_state: string | null;
  tab_visible: boolean | null;
  tab_active: boolean | null;
  summary: string;
  detail_text: string;
  screenshot_path: string | null;
  screenshot_note: string | null;
  has_screenshot: boolean;
  meta: Record<string, unknown>;
}

export type AspectOption = "portrait" | "square" | "landscape";

export function dimsToAspect(width: number, height: number): AspectOption {
  if (width === height) return "square";
  return width > height ? "landscape" : "portrait";
}

export class ApiError extends Error {
  status: number;
  isNetworkError: boolean;

  constructor(message: string, status: number, isNetworkError = false) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.isNetworkError = isNetworkError;
  }
}

export function getErrorMessage(err: unknown, fallback = "请求失败，请稍后重试"): string {
  if (err instanceof Error && err.message.trim()) return err.message;
  if (typeof err === "string" && err.trim()) return err.trim();
  return fallback;
}

type UnauthorizedHandler = (detail: string) => void;
let unauthorizedHandler: UnauthorizedHandler | null = null;

export function setUnauthorizedHandler(handler: UnauthorizedHandler | null) {
  unauthorizedHandler = handler;
}

const HTTP_STATUS_FALLBACK: Record<number, string> = {
  400: "请求参数错误",
  401: "未登录或会话已过期",
  403: "没有权限执行此操作",
  404: "请求的资源不存在",
  409: "当前状态不允许此操作",
  413: "上传内容超过大小限制",
  422: "提交的数据格式不正确",
  429: "请求过于频繁，请稍后再试",
  500: "服务器内部错误，请稍后重试",
  502: "服务暂时不可用（502），请稍后重试",
  503: "服务暂时不可用（503），请稍后重试",
  504: "服务响应超时（504），请稍后重试",
};

function formatFastApiDetail(detail: unknown): string | null {
  if (typeof detail === "string") {
    const trimmed = detail.trim();
    return trimmed || null;
  }
  if (Array.isArray(detail)) {
    const parts: string[] = [];
    for (const item of detail) {
      if (typeof item === "string" && item.trim()) {
        parts.push(item.trim());
        continue;
      }
      if (item && typeof item === "object") {
        const rec = item as { loc?: unknown[]; msg?: unknown; message?: unknown };
        const rawMsg =
          typeof rec.msg === "string"
            ? rec.msg.trim()
            : typeof rec.message === "string"
              ? rec.message.trim()
              : "";
        if (!rawMsg) continue;
        const locParts = Array.isArray(rec.loc)
          ? rec.loc
              .filter((p) => p !== "body" && p !== "query" && p !== "path")
              .map((p) => String(p))
          : [];
        const formatted = locParts.length > 0 ? `${locParts.join(".")}: ${rawMsg}` : rawMsg;
        if (!parts.includes(formatted)) parts.push(formatted);
      }
    }
    return parts.length > 0 ? parts.join("；") : null;
  }
  return null;
}

async function parseErrorDetail(res: Response): Promise<string> {
  try {
    const data = (await res.json()) as { detail?: unknown; message?: unknown };
    const fromDetail = formatFastApiDetail(data?.detail);
    if (fromDetail) return fromDetail;
    if (typeof data?.message === "string" && data.message.trim()) {
      return data.message.trim();
    }
  } catch {
    // 非 JSON 响应（如反代 502/413 HTML）走状态码中文兜底
  }
  return HTTP_STATUS_FALLBACK[res.status] || `请求失败（HTTP ${res.status}）`;
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const isFormData = typeof FormData !== "undefined" && init?.body instanceof FormData;
  const headers: HeadersInit | undefined = isFormData
    ? init?.headers
    : {
        "Content-Type": "application/json",
        ...(init?.headers || {}),
      };

  let res: Response;
  try {
    res = await fetch(url, {
      credentials: "same-origin",
      ...init,
      headers,
    });
  } catch {
    throw new ApiError("网络连接失败，请检查网络或服务状态", 0, true);
  }

  if (!res.ok) {
    const detail = await parseErrorDetail(res);
    if (res.status === 401 && url !== "/api/auth/login" && url !== "/api/auth/me") {
      unauthorizedHandler?.(detail);
    }
    throw new ApiError(detail, res.status);
  }
  return (await res.json()) as T;
}

export const api = {
  me: () =>
    request<{ authenticated: boolean; username: string | null; role: "admin" | "user" | null }>(
      "/api/auth/me"
    ),
  login: (username: string, password: string) =>
    request<{ ok: boolean; username: string; role: "admin" | "user" }>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    }),
  logout: () => request<{ ok: boolean }>("/api/auth/logout", { method: "POST" }),
  getPreferences: () => request<UserPreferences>("/api/me/preferences"),
  updatePreferences: (body: UserPreferences) =>
    request<UserPreferences>("/api/me/preferences", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  models: () => request<ModelInfo[]>("/api/models"),
  instance: (refresh = false) =>
    request<InstanceStatus>(`/api/instance${refresh ? "?refresh=true" : ""}`),
  startInstance: () => request<InstanceStatus>("/api/instance/start", { method: "POST" }),
  stopInstance: () => request<InstanceStatus>("/api/instance/stop", { method: "POST" }),
  jobs: () => request<{ items: JobItem[] }>("/api/jobs?limit=30"),
  cancelJob: (id: string) =>
    request<JobItem>(`/api/jobs/${encodeURIComponent(id)}/cancel`, { method: "POST" }),
  moveJobToTop: (id: string) =>
    request<JobItem>(`/api/jobs/${encodeURIComponent(id)}/move-top`, { method: "POST" }),
  discardJob: (id: string) =>
    request<JobItem>(`/api/jobs/${encodeURIComponent(id)}/discard`, { method: "POST" }),
  dismissJob: (id: string) =>
    request<JobItem>(`/api/jobs/${encodeURIComponent(id)}/dismiss`, { method: "POST" }),
  clearQueue: () =>
    request<{ ok: boolean; cancelled: number }>("/api/jobs/clear-queue", { method: "POST" }),
  retryJob: (id: string) =>
    request<JobItem>(`/api/jobs/${encodeURIComponent(id)}/retry`, { method: "POST" }),
  createJob: (body: {
    job_type?: "txt2img" | "edit";
    model_key?: string;
    prompt: string;
    count?: number;
    aspect?: AspectOption;
    seed?: number | null;
    source_image_id?: string | null;
    reference_image_ids?: string[];
  }) =>
    request<JobItem>("/api/jobs", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  images: (
    params: { limit?: number; offset?: number; model_key?: string; include_uploads?: boolean } = {}
  ) => {
    const qs = new URLSearchParams();
    if (params.limit) qs.set("limit", String(params.limit));
    if (params.offset) qs.set("offset", String(params.offset));
    if (params.model_key) qs.set("model_key", params.model_key);
    if (params.include_uploads) qs.set("include_uploads", "true");
    return request<{ items: ImageItem[]; total: number; limit: number; offset: number }>(
      `/api/images?${qs.toString()}`
    );
  },
  imageDetail: (id: string) =>
    request<ImageDetailResponse>(`/api/images/${encodeURIComponent(id)}`),
  uploadImage: async (file: File): Promise<ImageItem> => {
    const fd = new FormData();
    fd.append("file", file);
    return request<ImageItem>("/api/images/upload", {
      method: "POST",
      body: fd,
    });
  },
  deleteImage: (id: string) =>
    request<{ ok: boolean }>(`/api/images/${encodeURIComponent(id)}`, { method: "DELETE" }),
  // --- 管理员独立视图 API ---
  adminUsers: () => request<{ items: AdminUserStat[] }>("/api/admin/users"),
  adminJobs: (
    params: {
      owner?: string;
      status?: string;
      model_key?: string;
      since?: string;
      until?: string;
      limit?: number;
      offset?: number;
    } = {}
  ) => {
    const qs = new URLSearchParams();
    if (params.owner) qs.set("owner", params.owner);
    if (params.status) qs.set("status", params.status);
    if (params.model_key) qs.set("model_key", params.model_key);
    if (params.since) qs.set("since", params.since);
    if (params.until) qs.set("until", params.until);
    if (params.limit) qs.set("limit", String(params.limit));
    if (params.offset) qs.set("offset", String(params.offset));
    return request<{ items: JobItem[]; total: number; limit: number; offset: number }>(
      `/api/admin/jobs?${qs.toString()}`
    );
  },
  adminCancelJob: (id: string) =>
    request<JobItem>(`/api/admin/jobs/${encodeURIComponent(id)}/cancel`, { method: "POST" }),
  adminMoveJobToTop: (id: string) =>
    request<JobItem>(`/api/admin/jobs/${encodeURIComponent(id)}/move-top`, { method: "POST" }),
  adminRetryJob: (id: string) =>
    request<JobItem>(`/api/admin/jobs/${encodeURIComponent(id)}/retry`, { method: "POST" }),
  adminDeleteJob: (id: string) =>
    request<{ ok: boolean; id: string }>(`/api/admin/jobs/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),
  adminImages: (
    params: {
      owner?: string;
      model_key?: string;
      include_uploads?: boolean;
      limit?: number;
      offset?: number;
    } = {}
  ) => {
    const qs = new URLSearchParams();
    if (params.owner) qs.set("owner", params.owner);
    if (params.model_key) qs.set("model_key", params.model_key);
    if (params.include_uploads) qs.set("include_uploads", "true");
    if (params.limit) qs.set("limit", String(params.limit));
    if (params.offset) qs.set("offset", String(params.offset));
    return request<{ items: ImageItem[]; total: number; limit: number; offset: number }>(
      `/api/admin/images?${qs.toString()}`
    );
  },
  adminImageDetail: (id: string) =>
    request<ImageDetailResponse>(`/api/admin/images/${encodeURIComponent(id)}`),
  adminDeleteImage: (id: string) =>
    request<{ ok: boolean }>(`/api/admin/images/${encodeURIComponent(id)}`, { method: "DELETE" }),
  adminSessionEvents: (
    params: {
      source?: string;
      event_type?: string;
      severity?: string;
      since?: string;
      until?: string;
      limit?: number;
      offset?: number;
    } = {}
  ) => {
    const qs = new URLSearchParams();
    if (params.source) qs.set("source", params.source);
    if (params.event_type) qs.set("event_type", params.event_type);
    if (params.severity) qs.set("severity", params.severity);
    if (params.since) qs.set("since", params.since);
    if (params.until) qs.set("until", params.until);
    if (params.limit) qs.set("limit", String(params.limit));
    if (params.offset) qs.set("offset", String(params.offset));
    return request<{ items: SessionEventItem[]; total: number; limit: number; offset: number }>(
      `/api/admin/session-events?${qs.toString()}`
    );
  },
};
