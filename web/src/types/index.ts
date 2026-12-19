export type Theme = "light" | "dark" | "system";
export type LandingPage = "studio" | "chat" | "admin";

export interface User {
  id: string;
  username: string;
  display_name: string;
  department: string | null;
  employee_no: string | null;
  phone_ext: string | null;
  role: string;
  status: string;
  created_at: string;
}

export interface UserSettings {
  theme: Theme;
  language: "zh-CN" | "en-US";
  default_landing_page: LandingPage;
  notification_config: Record<string, unknown>;
}

export interface AuthPayload {
  access_token: string;
  expires_in: number;
  user: User;
  settings: UserSettings;
}

export interface MePayload { user: User; settings: UserSettings }
export interface ProfilePayload { user: User; workspace_name: string }

export interface AdminUser extends User {
  workspace_name: string;
}

export interface RegistrationInvite {
  id: string;
  code_hint: string;
  note: string | null;
  max_uses: number;
  used_count: number;
  expires_at: string | null;
  disabled: boolean;
  created_by: string | null;
  created_at: string;
}

export interface RegistrationSettings {
  allow_self_registration: boolean;
  require_invite: boolean;
  active_invite_count: number;
  master_code_configured: boolean;
}

export interface Assistant {
  id: string;
  workspace_id: string;
  owner_id: string;
  name: string;
  description: string | null;
  system_prompt: string;
  variables: string[];
  model_id: string | null;
  status: "draft" | "published";
  config: { model_params?: Record<string, unknown>; [key: string]: unknown };
  kb_ids: string[];
  params_source: "assistant" | "model_default" | "fallback";
  created_at: string;
  updated_at: string;
}

export interface ChatSession {
  id: string;
  assistant_id: string | null;
  title: string;
  summary: string | null;
  summary_version: number;
  message_count: number;
  last_active_at: string;
  created_at: string;
  /** 置顶时间；为空表示未置顶。 */
  pinned_at?: string | null;
  /** 会话所属分组；为空表示未分组。 */
  group_id?: string | null;
}

/** 通用对话的用户自定义分组。 */
export interface ConversationGroup {
  id: string;
  name: string;
  sort_order: number;
  session_count?: number;
}

export interface MessageReferenceItem {
  index?: number;
  id: string;
  document_id: string | null;
  chunk_id: string | null;
  page_no: number | null;
  snippet: string;
  filename: string;
}

/** 对话附件元数据；文件/图片二进制通过受保护的 /attachments/{id}/content 获取。 */
export interface ChatAttachment {
  id: string;
  filename: string;
  mime_type: string;
  size: number;
  kind: "image" | "file";
  /** 文本类附件是否已成功提取可读正文；图片通常为 false。 */
  text_ready: boolean;
  /** 后端生成的简短摘要；历史消息只带摘要，不重复注入原文。 */
  summary?: string;
  /** 文档分片数量；图片为 0。 */
  chunk_count?: number;
  /** 后端由 storage_path 派生的稳定文件身份；克隆附件（新 ID）共享同一值。 */
  content_key?: string;
}

/** 文档目录中的单个片段预览（正文由模型按需读取，前端只展示短预览）。 */
export interface AttachmentOutlineChunk {
  index: number;
  page_no: number | null;
  section_title: string;
  token_count: number;
  preview: string;
}

/** 按章节连续分组的片段范围；勾选即选中范围内全部片段。 */
export interface AttachmentOutlineSection {
  title: string;
  start_index: number;
  end_index: number;
  chunk_count: number;
  page_start: number | null;
  page_end: number | null;
}

/** 按页码分组的片段范围。 */
export interface AttachmentOutlinePage {
  page_no: number;
  start_index: number;
  end_index: number;
  chunk_count: number;
}

/** GET /attachments/{id}/outline 返回的文档阅读目录。 */
export interface AttachmentOutline {
  attachment: ChatAttachment;
  chunks: AttachmentOutlineChunk[];
  sections: AttachmentOutlineSection[];
  pages: AttachmentOutlinePage[];
}

/** 每个用户消息保存的附件阅读记录：按附件 ID 索引。 */
export interface AttachmentUsage {
  used: Record<string, number[]>;
  unread: Record<string, number[]>;
  total: Record<string, number>;
  modes?: Record<string, "all" | "relevant" | "manual" | "continue" | "full">;
}

export interface ChatMessage {
  id: string;
  role: string;
  content: string;
  reasoning_content: string | null;
  token_usage: Record<string, unknown> | null;
  is_compacted: boolean;
  params_snapshot: Record<string, unknown> | null;
  created_at: string;
  references: MessageReferenceItem[];
  attachments?: ChatAttachment[];
  /** 本轮附件实际使用/尚未读取的片段与阅读模式。 */
  attachment_context?: AttachmentUsage | null;
}

export interface GeneralKbCategory {
  id: string;
  name: string;
  description: string;
  route_rules: string[];
  kb_id: string | null;
  enabled: boolean;
  priority: number;
}

/** 内部知识库概览：切片参数可由管理员调整，嵌入模型为创建时的只读快照。 */
export interface InternalKbInfo {
  id: string;
  name: string;
  description: string;
  chunk_size: number;
  chunk_overlap: number;
  embedding_model: string;
  embedding_dim: number;
  doc_count: number;
  size_bytes: number;
}

export type SseEvent =
  | { type: "route"; data: { category: string } }
  | { type: "reference"; data: MessageReferenceItem & { index: number } }
  | { type: "attachment_usage"; data: AttachmentUsage }
  | { type: "delta"; data: { content: string } }
  | { type: "reasoning"; data: { content: string } }
  | { type: "compact"; data: { summary_version: number } }
  | { type: "done"; data: { message_id: string | null; token_usage?: Record<string, unknown> } }
  | { type: "error"; data: { message: string } };
export interface StatsOverview {
  assistants: number;
  knowledge_bases: number;
  documents: number;
  monthly_conversations: number;
  local_model_calls: number;
}

export interface KnowledgeBase {
  id: string;
  name: string;
  description: string | null;
  chunk_size: number;
  chunk_overlap: number;
  embedding_model: string;
  embedding_dim: number;
  doc_count: number;
  size_bytes: number;
  created_at: string;
}

export interface KbDocument {
  id: string;
  kb_id: string;
  filename: string;
  size: number;
  mime_type: string | null;
  status: string;
  error_msg: string | null;
  page_count: number | null;
  text_page_count: number | null;
  chunk_count: number;
  created_at: string;
}

export interface ModelProvider {
  id: string;
  name: string;
  base_url: string;
  enabled: boolean;
  created_at: string;
}

export interface AiModel {
  id: string;
  provider_id: string;
  model_name: string;
  capability: string;
  display_name: string;
  enabled: boolean;
  params: Record<string, unknown>;
  /** P3：是否支持深度思考（来自 params.supports_thinking）。 */
  supports_thinking?: boolean;
}

export interface TrendPoint {
  date: string;
  messages: number;
}

export interface NotificationItem {
  id: string;
  type: string;
  content: string;
  read: boolean;
  created_at: string;
}

export interface NotificationPage {
  items: NotificationItem[];
  total: number;
  page: number;
  page_size: number;
  unread_count: number;
}

export interface RetrievalHit {
  chunk_id: string;
  document_id: string;
  content: string;
  page_no: number | null;
  score: number;
  score_kind?: "cosine" | "bm25" | "rrf" | "rerank" | "exact";
}

export type SystemNoticeCategory = "update" | "patch" | "maintenance" | "info";

export interface SystemNotice {
  id: string;
  title: string;
  category: SystemNoticeCategory;
  summary: string;
  content: string;
  pinned: boolean;
  published: boolean;
  published_at: string | null;
  created_at: string;
  updated_at: string;
}

export type SystemNoticeInput = Pick<
  SystemNotice,
  "title" | "category" | "summary" | "content" | "pinned" | "published"
>;

export interface CollabUserBrief {
  id: string;
  display_name: string;
  department: string | null;
  employee_no: string | null;
}

export type CollabFriendRequestStatus = "pending" | "accepted" | "rejected" | "cancelled";

export interface CollabFriendRequestItem {
  id: string;
  from_user_id: string;
  to_user_id: string;
  message: string | null;
  status: CollabFriendRequestStatus;
  created_at: string;
  handled_at: string | null;
  from_user: CollabUserBrief;
  to_user: CollabUserBrief;
}

export interface CollabFriendRelation {
  friendship_id: string;
  user: CollabUserBrief;
  created_at: string;
}

export interface CollabBlockItem {
  id: string;
  user: CollabUserBrief;
  created_at: string;
}
