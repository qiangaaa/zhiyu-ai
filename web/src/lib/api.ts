import type { AdminUser, AiModel, Assistant, AttachmentOutline, AuthPayload, ChatAttachment, ChatMessage, ChatSession, CollabBlockItem, CollabFriendRelation, CollabFriendRequestItem, CollabUserBrief, ConversationGroup, GeneralKbCategory, InternalKbInfo, KbDocument, KnowledgeBase, LandingPage, MePayload, ModelProvider, NotificationItem, NotificationPage, ProfilePayload, RegistrationInvite, RegistrationSettings, RetrievalHit, StatsOverview, SystemNotice, SystemNoticeInput, Theme, TrendPoint, User, UserSettings } from "@/types";

const API_PREFIX = "/api/v1";
let accessToken: string | null = null;
let refreshPromise: Promise<AuthPayload> | null = null;
const sessionExpiredListeners = new Set<() => void>();

export function onSessionExpired(listener: () => void) {
  sessionExpiredListeners.add(listener);
  return () => sessionExpiredListeners.delete(listener);
}

function expireSession() {
  accessToken = null;
  sessionExpiredListeners.forEach((listener) => listener());
}

/** FastAPI RequestValidationError 落在 data 里的单条问题。 */
export interface ValidationIssue {
  loc: (string | number)[];
  msg: string;
  type?: string;
  ctx?: Record<string, unknown>;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public details?: ValidationIssue[],
  ) { super(message); }
}

/** nginx 只能按请求总量拦（100m），单文件 20MB 在前端先挡一道，避免白传。 */
const MAX_UPLOAD_FILE_BYTES = 20 * 1024 * 1024;
function assertUploadSize(files: FileList | File[]) {
  const oversized = Array.from(files).find((file) => file.size > MAX_UPLOAD_FILE_BYTES);
  if (oversized) {
    throw new ApiError(400, `文件过大：${oversized.name}（单文件上限 20MB）`);
  }
}

const FIELD_LABELS: Record<string, string> = {
  max_tokens: "最大 token",
  temperature: "温度",
  top_p: "top_p",
  presence_penalty: "存在惩罚",
  frequency_penalty: "频率惩罚",
  stop: "停止词",
  seed: "随机种子",
  enable_thinking: "深度思考",
};

/**
 * 把 422 的 data[0].loc/msg 映射成中文提示。
 * 只有识别出已知参数字段才返回，避免误伤其他接口的错误结构。
 */
function formatValidationIssues(issues: unknown): string | null {
  if (!Array.isArray(issues) || issues.length === 0) return null;
  const parts: string[] = [];
  for (const item of issues) {
    if (!item || typeof item !== "object") continue;
    const issue = item as ValidationIssue;
    if (!Array.isArray(issue.loc)) continue;
    const field = [...issue.loc].reverse().find((part) => typeof part === "string") as string | undefined;
    if (!field) continue;
    const label = FIELD_LABELS[field] ?? field;
    const ctx = issue.ctx ?? {};
    // label 可能以英文结尾（如「最大 token」），与中文提示之间留空格避免读成「token不能」。
    if (issue.type === "less_than_equal" && typeof ctx.le === "number") {
      parts.push(`${label} 不能超过 ${ctx.le}`);
    } else if (issue.type === "greater_than_equal" && typeof ctx.ge === "number") {
      parts.push(`${label} 不能小于 ${ctx.ge}`);
    } else if (issue.type === "extra_forbidden") {
      parts.push(`不支持参数：${label}`);
    } else if (issue.type === "string_too_long" && typeof ctx.max_length === "number") {
      parts.push(`${label} 不能超过 ${ctx.max_length} 个字符`);
    } else {
      parts.push(`${label}${issue.msg ? `：${issue.msg}` : "格式不正确"}`);
    }
  }
  return parts.length ? parts.join("；") : null;
}

async function parseResponse<T>(response: Response): Promise<T> {
  // nginx 413 返回的是 HTML，先给统一中文提示，避免前端拿到解析错误。
  if (response.status === 413) {
    throw new ApiError(413, "请求体过大（单文件上限 20MB，请减少批次或压缩文件）");
  }
  const body = await response.json().catch(() => null);
  if (!body) {
    // 后端宕机时 Vite 代理会返回 HTML 500 页面，这里转成明确的中文提示。
    if (response.status >= 500) {
      throw new ApiError(response.status, "后端服务未启动或不可用，请先启动后端（127.0.0.1:8080）");
    }
    throw new ApiError(response.status, "服务响应格式错误");
  }
  if (!response.ok || body.code !== 0) {
    const code = typeof body.code === "number" ? body.code : response.status;
    const details = code === 422 ? body.data as ValidationIssue[] | undefined : undefined;
    const friendly = formatValidationIssues(details);
    throw new ApiError(response.status, friendly || body.message || "请求失败", details);
  }
  return body.data as T;
}

async function refreshRequest(): Promise<AuthPayload> {
  if (!refreshPromise) {
    refreshPromise = fetch(`${API_PREFIX}/auth/refresh`, { method: "POST", credentials: "include" })
      .then(parseResponse<AuthPayload>)
      .then((data) => { accessToken = data.access_token; return data; })
      .catch((error: unknown) => {
        if (error instanceof ApiError && error.status === 401) expireSession();
        throw error;
      })
      .finally(() => { refreshPromise = null; });
  }
  return refreshPromise;
}

async function request<T>(path: string, options: RequestInit = {}, retry = true): Promise<T> {
  const headers = new Headers(options.headers);
  if (typeof options.body === "string" && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  if (accessToken) headers.set("Authorization", `Bearer ${accessToken}`);
  let response: Response;
  try {
    response = await fetch(`${API_PREFIX}${path}`, { ...options, headers, credentials: "include" });
  } catch {
    throw new ApiError(0, "无法连接到服务，请确认后端（127.0.0.1:8080）和 Redis 已启动");
  }
  // 改密接口的 401 表示“当前密码不正确”，属于业务校验失败，不能触发 refresh/expireSession。
  const skipAuthRecovery = path === "/user/change-password";
  if (response.status === 401 && retry && !skipAuthRecovery
    && !["/auth/login", "/auth/refresh", "/auth/logout"].includes(path)) {
    await refreshRequest();
    return request<T>(path, options, false);
  }
  if (response.status === 401 && !skipAuthRecovery) expireSession();
  return parseResponse<T>(response);
}

// SSE 流：用 fetch + ReadableStream，现有 request() 是 JSON 封装不适用。
export async function requestStream(path: string, body: unknown, signal?: AbortSignal): Promise<Response> {
  const send = () => {
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (accessToken) headers.Authorization = `Bearer ${accessToken}`;
    return fetch(`${API_PREFIX}${path}`, {
      method: "POST", headers, body: JSON.stringify(body), credentials: "include", signal,
    });
  };
  let response = await send();
  // B5：access token 15 分钟过期，SSE 也要像普通请求一样自动续期。
  if (response.status === 401) {
    await refreshRequest();
    response = await send();
  }
  if (!response.ok) {
    // S3：把服务端的中文提示（如「模型已停用」）透传给前端 toast，
    // 不能统一替换成「对话服务不可用」而丢掉具体原因。
    let message = "对话服务不可用，请稍后重试";
    try {
      const body = await response.json() as { message?: string };
      if (body.message) message = body.message;
    } catch { /* 非 JSON 响应保留默认提示 */ }
    throw new ApiError(response.status, message);
  }
  return response;
}

/** 受保护二进制下载：附件图片/文件不能用裸 URL（img src 不带 Bearer），这里用内存 Blob 交由组件预览。 */
async function requestBlob(path: string, retry = true): Promise<Blob> {
  const send = () => fetch(`${API_PREFIX}${path}`, {
    headers: accessToken ? { Authorization: `Bearer ${accessToken}` } : {},
    credentials: "include",
  });
  let response = await send();
  if (response.status === 401 && retry) {
    await refreshRequest();
    response = await send();
  }
  if (response.status === 401) expireSession();
  if (!response.ok) {
    let message = "附件读取失败，请稍后重试";
    try {
      const body = await response.json() as { message?: string };
      if (body.message) message = body.message;
    } catch { /* 非 JSON 错误保留默认提示 */ }
    throw new ApiError(response.status, message);
  }
  return response.blob();
}

export const attachmentApi = {
  /** 上传单个对话附件；服务端会完成类型校验、提取文本和归属绑定。 */
  upload: (file: File) => {
    assertUploadSize([file]);
    const form = new FormData();
    form.append("file", file);
    return request<ChatAttachment>("/attachments", { method: "POST", body: form });
  },
  /** 删除尚未发送的附件。 */
  remove: (id: string) => request<null>(`/attachments/${id}`, { method: "DELETE" }),
  /** 获取受保护附件二进制，调用方负责把 Blob 转成和回收 object URL。 */
  content: (id: string) => requestBlob(`/attachments/${id}/content`),
  /** 获取文档附件的章节目录、页码分组与片段预览，用于阅读范围选择。 */
  outline: (id: string) => request<AttachmentOutline>(`/attachments/${id}/outline`),
};

export interface RegisterPayload {
  username: string;
  display_name: string;
  password: string;
  employee_no?: string;
  invite_code?: string;
  security_question: string;
  security_answer: string;
}

export const authApi = {
  registrationConfig: () => request<{ allow_self_registration: boolean; invite_required: boolean }>("/auth/registration-config"),
  register: (payload: RegisterPayload) => request<{ username: string }>("/auth/register", { method: "POST", body: JSON.stringify(payload) }),
  async login(username: string, password: string, rememberMe: boolean) {
    const data = await request<AuthPayload>("/auth/login", { method: "POST", body: JSON.stringify({ username, password, remember_me: rememberMe }) });
    accessToken = data.access_token;
    return data;
  },
  refresh: refreshRequest,
  async logout() {
    try { await request<null>("/auth/logout", { method: "POST" }); } finally { accessToken = null; }
  },
  me: () => request<MePayload>("/auth/me"),
  securityQuestion: (username: string) => request<{ question: string }>("/auth/security-question", { method: "POST", body: JSON.stringify({ username }) }),
  resetPassword: (username: string, security_answer: string) =>
    request<{ reset_token: string }>("/auth/reset-password", { method: "POST", body: JSON.stringify({ username, security_answer }) }),
  confirmReset: (reset_token: string, new_password: string) =>
    request<null>("/auth/confirm-reset", { method: "POST", body: JSON.stringify({ reset_token, new_password }) }),
};

export const userApi = {
  profile: () => request<ProfilePayload>("/user/profile"),
  patchProfile: (patch: Partial<Pick<User, "display_name" | "department" | "employee_no" | "phone_ext">>) =>
    request<ProfilePayload>("/user/profile", { method: "PATCH", body: JSON.stringify(patch) }),
  changePassword: (old_password: string, new_password: string) =>
    request<null>("/user/change-password", {
      method: "POST", body: JSON.stringify({ old_password, new_password }),
    }),
  settings: () => request<UserSettings>("/user/settings"),
  patchSettings: (patch: Partial<Pick<UserSettings, "language" | "notification_config">> & { theme?: Theme; default_landing_page?: LandingPage }) =>
    request<UserSettings>("/user/settings", { method: "PATCH", body: JSON.stringify(patch) }),
};

export const statsApi = {
  overview: () => request<StatsOverview>("/stats/overview"),
  trend: (days = 7) => request<TrendPoint[]>(`/stats/trend?days=${days}`),
};

export const notificationApi = {
  list: (unreadOnly = false, page = 1, pageSize = 20) =>
    request<NotificationPage>(`/notifications?unread_only=${unreadOnly}&page=${page}&page_size=${pageSize}`),
  read: (id: string) => request<NotificationItem>(`/notifications/${id}/read`, { method: "POST" }),
  readAll: () => request<{ updated: number }>("/notifications/read-all", { method: "POST" }),
};

export const systemNoticeApi = {
  listPublished: () => request<SystemNotice[]>("/system-notices"),
  adminList: () => request<SystemNotice[]>("/admin/system-notices"),
  create: (body: SystemNoticeInput) =>
    request<SystemNotice>("/admin/system-notices", { method: "POST", body: JSON.stringify(body) }),
  update: (id: string, body: Partial<SystemNoticeInput>) =>
    request<SystemNotice>(`/admin/system-notices/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  remove: (id: string) => request<null>(`/admin/system-notices/${id}`, { method: "DELETE" }),
};

export const collabApi = {
  searchUsers: (q: string) =>
    request<CollabUserBrief[]>(`/collab/users/search?q=${encodeURIComponent(q)}`),
  sendFriendRequest: (toUserId: string, message?: string) =>
    request<CollabFriendRequestItem>("/collab/friend-requests", {
      method: "POST",
      body: JSON.stringify({ to_user_id: toUserId, ...(message ? { message } : {}) }),
    }),
  listFriendRequests: (direction: "incoming" | "outgoing", status = "pending") =>
    request<CollabFriendRequestItem[]>(`/collab/friend-requests?direction=${direction}&status=${status}`),
  acceptFriendRequest: (id: string) =>
    request<CollabFriendRequestItem>(`/collab/friend-requests/${id}/accept`, { method: "POST" }),
  rejectFriendRequest: (id: string) =>
    request<CollabFriendRequestItem>(`/collab/friend-requests/${id}/reject`, { method: "POST" }),
  cancelFriendRequest: (id: string) =>
    request<CollabFriendRequestItem>(`/collab/friend-requests/${id}/cancel`, { method: "POST" }),
  friends: () => request<CollabFriendRelation[]>("/collab/friends"),
  deleteFriend: (userId: string) => request<null>(`/collab/friends/${encodeURIComponent(userId)}`, { method: "DELETE" }),
  blocks: () => request<CollabBlockItem[]>("/collab/blocks"),
  blockUser: (userId: string) =>
    request<CollabBlockItem>("/collab/blocks", { method: "POST", body: JSON.stringify({ user_id: userId }) }),
  unblockUser: (userId: string) =>
    request<null>(`/collab/blocks/${encodeURIComponent(userId)}`, { method: "DELETE" }),
};

export const generalApi = {
  createSession: (title?: string) =>
    request<ChatSession>("/general/sessions", { method: "POST", body: JSON.stringify({ title }) }),
  listSessions: () => request<ChatSession[]>("/general/sessions"),
  messages: (sessionId: string) =>
    request<ChatMessage[]>(`/general/sessions/${sessionId}/messages`),
  // S2：通用会话的读/改名/删除走 /general/*，与工作室会话严格隔离。
  get: (sessionId: string) => request<ChatSession>(`/general/sessions/${sessionId}`),
  patch: (sessionId: string, body: { title?: string; pinned?: boolean; group_id?: string | null }) =>
    request<ChatSession>(`/general/sessions/${sessionId}`, { method: "PATCH", body: JSON.stringify(body) }),
  remove: (sessionId: string) => request<null>(`/general/sessions/${sessionId}`, { method: "DELETE" }),
  groups: () => request<ConversationGroup[]>("/general/groups"),
  createGroup: (name: string) =>
    request<ConversationGroup>("/general/groups", { method: "POST", body: JSON.stringify({ name }) }),
  renameGroup: (groupId: string, name: string) =>
    request<ConversationGroup>(`/general/groups/${groupId}`, { method: "PATCH", body: JSON.stringify({ name }) }),
  deleteGroup: (groupId: string) =>
    request<{ moved_sessions: number }>(`/general/groups/${groupId}`, { method: "DELETE" }),
  batch: (body: { ids: string[]; action: "delete" | "move" | "pin" | "unpin"; group_id?: string | null }) =>
    request<{ updated?: number; deleted?: number }>("/general/sessions/batch", { method: "POST", body: JSON.stringify(body) }),
  fork: (sessionId: string) =>
    request<ChatSession>(`/general/sessions/${sessionId}/fork`, { method: "POST" }),
  chat: (sessionId: string, body: { content: string; model_id: string; enable_thinking: boolean; attachment_ids?: string[]; attachment_selection?: Record<string, number[]>; attachment_continue?: string[] }, signal?: AbortSignal) =>
    requestStream(`/general/sessions/${sessionId}/chat`, body, signal),
};

/** 通用对话内的内部知识管理：仅 admin 可调用，普通用户没有任何入口。 */
export const generalAdminApi = {
  categories: () => request<GeneralKbCategory[]>("/general/admin/categories"),
  createCategory: (body: {
    name: string; description?: string; route_rules?: string[]; enabled?: boolean; priority?: number;
  }) => request<GeneralKbCategory>("/general/admin/categories", {
    method: "POST", body: JSON.stringify(body),
  }),
  updateCategory: (id: string, body: Partial<GeneralKbCategory>) =>
    request<GeneralKbCategory>(`/general/admin/categories/${id}`, {
      method: "PATCH", body: JSON.stringify(body),
    }),
  deleteCategory: (id: string) => request<null>(`/general/admin/categories/${id}`, { method: "DELETE" }),
  orphanKbs: () => request<{
    id: string; name: string; doc_count: number; size_bytes: number; created_at: string | null;
  }[]>("/general/admin/orphan-knowledge-bases"),
  deleteOrphanKb: (id: string) =>
    request<null>(`/general/admin/orphan-knowledge-bases/${id}`, { method: "DELETE" }),
  createKb: (categoryId: string, body: {
    name: string; description?: string; chunk_size?: number; chunk_overlap?: number;
  }) => request<{ id: string; name: string }>(`/general/admin/categories/${categoryId}/knowledge-bases`, {
    method: "POST", body: JSON.stringify(body),
  }),
  /** 读取分类下内部知识库的切片参数与嵌入模型快照（管理员）。 */
  knowledgeBase: (categoryId: string) =>
    request<InternalKbInfo>(`/general/admin/categories/${categoryId}/knowledge-base`),
  /** 修改内部知识库切片参数；仅对之后上传或重建索引的文档生效。 */
  updateKnowledgeBase: (kbId: string, body: { chunk_size?: number; chunk_overlap?: number }) =>
    request<InternalKbInfo>(`/general/admin/knowledge-bases/${kbId}`, {
      method: "PATCH", body: JSON.stringify(body),
    }),
  documents: (categoryId: string) =>
    request<KbDocument[]>(`/general/admin/categories/${categoryId}/documents`),
  upload: (kbId: string, files: FileList | File[]) => {
    assertUploadSize(files);
    const form = new FormData();
    Array.from(files).forEach((file) => form.append("files", file));
    return request<{ document_id: string; task_id: string; filename: string }[]>(
      `/general/admin/knowledge-bases/${kbId}/documents`, { method: "POST", body: form },
    );
  },
  reindexDocument: (docId: string) =>
    request<{ task_id: string; status: string }>(`/general/admin/documents/${docId}/reindex`, {
      method: "POST", body: "{}",
    }),
  deleteDocument: (docId: string) =>
    request<null>(`/general/admin/documents/${docId}`, { method: "DELETE" }),
};

export const adminApi = {
  users: () => request<AdminUser[]>("/admin/users"),
  createUser: (body: {
    username: string; display_name: string; password?: string;
    role?: "admin" | "member"; department?: string; employee_no?: string; phone_ext?: string;
  }) => request<{ user: AdminUser; initial_password?: string }>("/admin/users", {
    method: "POST", body: JSON.stringify(body),
  }),
  invites: () => request<RegistrationInvite[]>("/admin/invites"),
  createInvite: (body: { note?: string; max_uses?: number; expires_in_days?: number }) =>
    request<{ id: string; code: string; hint: string; invite: RegistrationInvite }>("/admin/invites", {
      method: "POST", body: JSON.stringify(body),
    }),
  patchInvite: (id: string, disabled: boolean) =>
    request<RegistrationInvite>(`/admin/invites/${id}`, { method: "PATCH", body: JSON.stringify({ disabled }) }),
  registrationSettings: () => request<RegistrationSettings>("/admin/registration-settings"),
  patchRegistrationSettings: (body: { allow_self_registration?: boolean; require_invite?: boolean }) =>
    request<RegistrationSettings>("/admin/registration-settings", { method: "PATCH", body: JSON.stringify(body) }),
  updateUser: (id: string, patch: Partial<Pick<AdminUser, "display_name" | "department" | "employee_no" | "phone_ext" | "role" | "status">>) =>
    request<AdminUser>(`/admin/users/${id}`, { method: "PATCH", body: JSON.stringify(patch) }),
  resetPassword: (id: string, password: string) =>
    request<null>(`/admin/users/${id}/reset-password`, { method: "POST", body: JSON.stringify({ password }) }),
  deleteUser: (id: string) => request<null>(`/admin/users/${id}`, { method: "DELETE" }),
};

export const kbApi = {
  list: () => request<KnowledgeBase[]>("/knowledge-bases"),
  create: (body: { name: string; description?: string; chunk_size?: number; chunk_overlap?: number }) =>
    request<KnowledgeBase>("/knowledge-bases", { method: "POST", body: JSON.stringify(body) }),
  get: (id: string) => request<KnowledgeBase>(`/knowledge-bases/${id}`),
  patch: (id: string, body: Partial<Pick<KnowledgeBase, "name" | "description" | "chunk_size" | "chunk_overlap">>) =>
    request<KnowledgeBase>(`/knowledge-bases/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  remove: (id: string) => request<null>(`/knowledge-bases/${id}`, { method: "DELETE" }),
  documents: (kbId: string) => request<KbDocument[]>(`/knowledge-bases/${kbId}/documents`),
  upload: async (kbId: string, files: File[]) => {
    assertUploadSize(files);
    const form = new FormData();
    files.forEach((f) => form.append("files", f));
    return request<{ document_id: string; task_id: string; filename: string }[]>(
      `/knowledge-bases/${kbId}/documents`, { method: "POST", body: form },
    );
  },
  deleteDocument: (id: string) => request<null>(`/documents/${id}`, { method: "DELETE" }),
  reindex: (id: string) => request<{ task_id: string }>(`/documents/${id}/reindex`, { method: "POST" }),
  search: (kbId: string, query: string, top_k = 4) =>
    request<RetrievalHit[]>("/retrieval/search", {
      method: "POST", body: JSON.stringify({ kb_id: kbId, query, top_k }),
    }),
};

export const modelApi = {
  providers: () => request<ModelProvider[]>("/model-providers"),
  createProvider: (body: { name: string; base_url: string; api_key?: string }) =>
    request<ModelProvider>("/model-providers", { method: "POST", body: JSON.stringify(body) }),
  patchProvider: (id: string, body: Partial<Pick<ModelProvider, "name" | "base_url" | "enabled"> & { api_key?: string }>) =>
    request<ModelProvider>(`/model-providers/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteProvider: (id: string) => request<null>(`/model-providers/${id}`, { method: "DELETE" }),
  health: (id: string) => request<{ healthy: boolean; error?: string }>(`/model-providers/${id}/health`, { method: "POST" }),
  models: (capability?: string) => request<AiModel[]>(`/models${capability ? `?capability=${capability}` : ""}`),
  discover: (providerId: string) => request<{ found: number; created: number }>("/models/discover", {
    method: "POST", body: JSON.stringify({ provider_id: providerId }),
  }),
  createModel: (body: { provider_id: string; model_name: string; capability?: string; display_name?: string }) =>
    request<AiModel>("/models", { method: "POST", body: JSON.stringify(body) }),
  // 放开 params：管理员可为参数受限模型（如 Kimi K3.1 Pro 固定 temperature=1）预置默认值。
  patchModel: (id: string, body: Partial<Pick<AiModel, "display_name" | "enabled" | "params" | "supports_thinking">>) =>
    request<AiModel>(`/models/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteModel: (id: string) => request<null>(`/models/${id}`, { method: "DELETE" }),
};

export const assistantApi = {
  list: (status?: string) => request<Assistant[]>(`/assistants${status ? `?status=${status}` : ""}`),
  get: (id: string) => request<Assistant>(`/assistants/${id}`),
  create: (body: Partial<Assistant> & { name: string }) =>
    request<Assistant>("/assistants", { method: "POST", body: JSON.stringify(body) }),
  patch: (id: string, body: Partial<Assistant>) =>
    request<Assistant>(`/assistants/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  publish: (id: string) => request<Assistant>(`/assistants/${id}/publish`, { method: "POST" }),
  unpublish: (id: string) => request<Assistant>(`/assistants/${id}/unpublish`, { method: "POST" }),
  remove: (id: string) => request<null>(`/assistants/${id}`, { method: "DELETE" }),
  preview: (id: string, content: string, signal?: AbortSignal) =>
    requestStream(`/assistants/${id}/preview`, { content }, signal),
};

export const sessionApi = {
  create: (assistantId: string, title?: string) =>
    request<ChatSession>(`/assistants/${assistantId}/sessions`, {
      method: "POST", body: JSON.stringify({ title }),
    }),
  list: (assistantId: string) =>
    request<ChatSession[]>(`/assistants/${assistantId}/sessions`),
  get: (sessionId: string) => request<ChatSession>(`/sessions/${sessionId}`),
  messages: (sessionId: string) =>
    request<ChatMessage[]>(`/sessions/${sessionId}/messages`),
  patch: (sessionId: string, title: string) =>
    request<ChatSession>(`/sessions/${sessionId}`, { method: "PATCH", body: JSON.stringify({ title }) }),
  remove: (sessionId: string) => request<null>(`/sessions/${sessionId}`, { method: "DELETE" }),
  chat: (sessionId: string, body: { content: string; enable_thinking?: boolean; attachment_ids?: string[]; attachment_selection?: Record<string, number[]>; attachment_continue?: string[] }, signal?: AbortSignal) =>
    requestStream(`/sessions/${sessionId}/chat`, body, signal),
};
