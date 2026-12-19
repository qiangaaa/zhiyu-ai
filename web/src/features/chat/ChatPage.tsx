import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ClipboardEvent as ReactClipboardEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
  type UIEvent as ReactUIEvent,
} from "react";
import { createPortal } from "react-dom";
import { useQuery } from "@tanstack/react-query";
import { MarkdownText } from "@/components/common/MarkdownText";
import {
  ConversationAttachmentRail,
} from "@/components/chat/ConversationAttachmentRail";
import { attachmentRailIdentity, type ConversationAttachmentFile } from "@/components/chat/attachmentRailUtils";
import { ChatAttachmentDraftList, ChatAttachmentUploadButton, MessageAttachments } from "@/components/chat/ChatAttachmentViews";
import {
  clearFailedSession,
  dropTrailingFailedUserMessages,
  failedTurnOptions,
  resolvePendingTurn,
  retryTurnOptions,
  storedAttachmentRemap,
  type AttachmentTurnOptions,
  type SendTurnOptions,
} from "@/components/chat/chatTurnState";
import { useChatAttachmentDraft } from "@/components/chat/useChatAttachmentDraft";
import { useAttachmentReader } from "@/components/chat/useAttachmentReader";
import { ChatSkyBackdrop } from "@/components/layout/ChatSkyBackdrop";
import { SessionActivityIndicator } from "@/components/layout/SessionActivityIndicator";
import { SidebarNotice } from "@/components/layout/SidebarNotice";
import { SidebarUser } from "@/components/layout/SidebarUser";
import { WorkspaceTopbar } from "@/components/layout/WorkspaceTopbar";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { Select } from "@/components/ui/Select";
import { useToast } from "@/components/ui/Toast";
import { useSSE } from "@/hooks/useSSE";
import { generalApi, modelApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import type {
  AiModel,
  ChatAttachment,
  ChatMessage,
  ChatSession,
  ConversationGroup,
  MessageReferenceItem,
  SseEvent,
} from "@/types";
import "./general-chat.css";

/** 会话标题与服务端约束保持一致：1–100 字。 */
const MAX_TITLE_LENGTH = 100;
/** 分组名称与服务端约束保持一致：1–40 字。 */
const MAX_GROUP_NAME_LENGTH = 40;
/** 通用对话模型/深度思考偏好的本地记忆键；刷新后恢复上次选择。 */
const MODEL_PREFERENCE_KEY = "zhiyu.general.model";
const THINKING_PREFERENCE_KEY = "zhiyu.general.thinking";
/** 距消息区底部多少像素内仍视为“贴底”，用于流式输出时自动跟随。 */
const STICK_THRESHOLD = 80;
/** 历史菜单宽度与估算高度：用于把浮层限制在视口内，避免被裁切。 */
const MENU_WIDTH = 228;
const MENU_ESTIMATED_HEIGHT = 372;
/** 近一周时间显示用的星期文案，索引与 Date#getDay 对齐。 */
const WEEKDAY_LABELS = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"] as const;

/** 侧栏历史的一个分区：置顶、用户分组或日期分组。 */
interface HistorySection {
  key: string;
  label: string;
  /** 仅置顶与用户分组带图标；日期分组沿用设计稿不显示图标。 */
  icon?: "arrow-up" | "layers";
  items: ChatSession[];
}

/** 历史操作菜单的定位与视口约束。 */
interface MenuState {
  sessionId: string;
  left: number;
  top: number;
  /** 菜单最大高度，随菜单顶部坐标动态计算，保证底部不超出视口。 */
  maxHeight: number;
}

/** 删除确认弹窗的两种目标：单条会话或批量选中的会话集合。 */
type ConfirmState =
  | { kind: "single"; session: ChatSession }
  | { kind: "batch"; ids: string[] };

/** 从异常对象中提取可展示的错误文案，拿不到时使用调用方给的兜底文案。 */
function errorText(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback;
}

/** 把数值限制在 [min, max] 区间内；max 小于 min 时以 min 为准。 */
function clamp(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), Math.max(min, max));
}

/** 取某个时间戳在当前时区当天零点的毫秒值。 */
function startOfLocalDay(date: Date): number {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
}

/**
 * 计算目标时间相对“今天”的自然日差：0 表示今天、1 表示昨天、更大表示更早。
 * 非法时间返回 Infinity，让它归入“更早”，避免出现 NaN 比较。
 */
function dayDiff(value: string | Date): number {
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return Number.POSITIVE_INFINITY;
  return Math.round((startOfLocalDay(new Date()) - startOfLocalDay(date)) / 86_400_000);
}

/** 把日期格式化为两位“时:分”，不依赖运行环境的 locale 输出。 */
function formatClock(date: Date): string {
  return `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
}

/** 会话在侧栏与标题区的展示名；空标题统一回退为“新对话”。 */
function formatSessionTitle(session: ChatSession): string {
  return session.title?.trim() || "新对话";
}

/** 历史项右侧时间：今天显示时分、昨天显示“昨天”、近一周显示星期、更早显示月份/年份。 */
function formatHistoryTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const diff = dayDiff(date);
  if (diff <= 0) return formatClock(date);
  if (diff === 1) return "昨天";
  if (diff <= 7) return WEEKDAY_LABELS[date.getDay()];
  const now = new Date();
  if (date.getFullYear() === now.getFullYear()) return `${date.getMonth() + 1} 月`;
  return `${date.getFullYear()} 年`;
}

/** 会话标题区的时间：今天/昨天精确到时分，更早显示具体日期。 */
function formatThreadMeta(value: string | null): string {
  if (!value) return "今天";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "今天";
  const diff = dayDiff(date);
  if (diff <= 0) return `今天 ${formatClock(date)}`;
  if (diff === 1) return `昨天 ${formatClock(date)}`;
  const now = new Date();
  const day = `${date.getMonth() + 1} 月 ${date.getDate()} 日`;
  if (date.getFullYear() === now.getFullYear()) return `${day} ${formatClock(date)}`;
  return `${date.getFullYear()} 年 ${day}`;
}

/** 取会话最近活跃时间戳；last_active_at 异常时回退到 created_at。 */
function activeTimestamp(session: ChatSession): number {
  const active = Date.parse(session.last_active_at || "");
  if (!Number.isNaN(active)) return active;
  const created = Date.parse(session.created_at || "");
  return Number.isNaN(created) ? 0 : created;
}

/** 组内按最近活跃倒序，活跃时间相同再按创建时间倒序，保证顺序稳定。 */
function sortByActiveDesc(items: ChatSession[]): ChatSession[] {
  return [...items].sort((a, b) => {
    const byActive = activeTimestamp(b) - activeTimestamp(a);
    if (byActive !== 0) return byActive;
    const aCreated = Date.parse(a.created_at || "");
    const bCreated = Date.parse(b.created_at || "");
    return (Number.isNaN(bCreated) ? 0 : bCreated) - (Number.isNaN(aCreated) ? 0 : aCreated);
  });
}

/** 前端搜索：只按标题和摘要做不区分大小写的包含匹配，不做全文检索。 */
function matchesQuery(session: ChatSession, keyword: string): boolean {
  if (!keyword) return true;
  const title = formatSessionTitle(session).toLowerCase();
  const summary = (session.summary ?? "").toLowerCase();
  return title.includes(keyword) || summary.includes(keyword);
}

/**
 * 计算侧栏历史分区：置顶 → 用户分组（按 sort_order）→ 未分组的今天/昨天/更早。
 * - 空分组、空的日期段不返回；
 * - group_id 指向未知分组的会话回退到日期分组，避免会话从侧栏“消失”。
 */
function buildHistorySections(
  sessions: ChatSession[],
  groups: ConversationGroup[],
  query: string,
): HistorySection[] {
  const keyword = query.trim().toLowerCase();
  const filtered = sessions.filter((session) => matchesQuery(session, keyword));
  const knownGroupIds = new Set(groups.map((group) => group.id));
  const sections: HistorySection[] = [];

  // 1. 置顶：按 pinned_at 倒序，pinned_at 相同时按最近活跃倒序。
  const pinned = filtered.filter((session) => Boolean(session.pinned_at)).sort((a, b) => {
    const aPinned = Date.parse(a.pinned_at ?? "");
    const bPinned = Date.parse(b.pinned_at ?? "");
    const byPinned = (Number.isNaN(bPinned) ? 0 : bPinned) - (Number.isNaN(aPinned) ? 0 : aPinned);
    if (byPinned !== 0) return byPinned;
    return activeTimestamp(b) - activeTimestamp(a);
  });
  if (pinned.length > 0) {
    sections.push({ key: "pinned", label: "置顶", icon: "arrow-up", items: pinned });
  }

  // 2. 用户分组：保持服务端 sort_order 顺序；空分组不显示。
  const sortedGroups = [...groups].sort((a, b) => (a.sort_order ?? 0) - (b.sort_order ?? 0));
  sortedGroups.forEach((group) => {
    const items = sortByActiveDesc(
      filtered.filter((session) => !session.pinned_at && session.group_id === group.id),
    );
    if (items.length > 0) {
      sections.push({ key: `group-${group.id}`, label: group.name, icon: "layers", items });
    }
  });

  // 3. 未分组（含未知 group_id 兜底）按最近活跃时间划入今天/昨天/更早。
  const ungrouped = filtered.filter(
    (session) => !session.pinned_at && !(session.group_id && knownGroupIds.has(session.group_id)),
  );
  const buckets: { key: string; label: string; items: ChatSession[] }[] = [
    { key: "today", label: "今天", items: [] },
    { key: "yesterday", label: "昨天", items: [] },
    { key: "earlier", label: "更早", items: [] },
  ];
  ungrouped.forEach((session) => {
    const diff = dayDiff(session.last_active_at || session.created_at || "");
    if (diff <= 0) buckets[0].items.push(session);
    else if (diff === 1) buckets[1].items.push(session);
    else buckets[2].items.push(session);
  });
  buckets.forEach((bucket) => {
    if (bucket.items.length > 0) {
      sections.push({ key: `date-${bucket.key}`, label: bucket.label, items: sortByActiveDesc(bucket.items) });
    }
  });

  return sections;
}

/**
 * 删除当前会话后挑选下一条：优先取被删项之后最近的一条可见会话；
 * 若其后没有剩余项，则回退到列表最后一条；全部删完返回 null（回到空态）。
 */
function pickNextSession(ordered: ChatSession[], removedIds: string[]): ChatSession | null {
  const removed = new Set(removedIds);
  const remaining = ordered.filter((session) => !removed.has(session.id));
  if (remaining.length === 0) return null;
  const firstRemovedIndex = ordered.findIndex((session) => removed.has(session.id));
  if (firstRemovedIndex >= 0) {
    const after = ordered.slice(firstRemovedIndex + 1).find((session) => !removed.has(session.id));
    if (after) return after;
  }
  return remaining[remaining.length - 1];
}

/** 助手回答中的“深度思考过程”折叠块：live 为真时正文随流式输出自动滚到底部。 */
function ReasoningBlock({
  text,
  defaultOpen = false,
  live = false,
}: {
  text: string;
  defaultOpen?: boolean;
  live?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const bodyRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!live || !open) return;
    const body = bodyRef.current;
    if (body) body.scrollTop = body.scrollHeight;
  }, [live, open, text]);
  if (!text) return null;
  return (
    <div className={cn("gc-reasoning", open && "open")}>
      <button
        type="button"
        className="gc-reasoning-toggle"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
      >
        <Icon name="sparkles" />
        <span>深度思考过程</span>
        <Icon name="chevron-right" className="gc-chev" />
      </button>
      {open ? <div className="gc-reasoning-body" ref={bodyRef}>{text}</div> : null}
    </div>
  );
}

interface ConfirmDialogProps {
  title: string;
  description: string;
  target: string;
  confirmLabel: string;
  busy: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}

/** 通用二次确认弹窗：替代 window.confirm，支持遮罩点击/Esc 关闭与删除中禁用。 */
function ConfirmDialog({
  title,
  description,
  target,
  confirmLabel,
  busy,
  onCancel,
  onConfirm,
}: ConfirmDialogProps) {
  return createPortal(
    <div
      className="gc-dialog-backdrop"
      onClick={(event) => {
        if (event.target === event.currentTarget && !busy) onCancel();
      }}
    >
      <div className="gc-dialog" role="dialog" aria-modal="true" aria-labelledby="gc-dialog-title">
        <div className="gc-dialog-icon" aria-hidden="true"><Icon name="alert-triangle" /></div>
        <h3 id="gc-dialog-title">{title}</h3>
        <p>{description}</p>
        {target ? <div className="gc-dialog-target" title={target}>{target}</div> : null}
        <div className="gc-dialog-actions">
          <button type="button" className="gc-btn gc-btn-ghost" disabled={busy} onClick={onCancel}>
            取消
          </button>
          <button type="button" className="gc-btn gc-btn-danger" disabled={busy} onClick={onConfirm}>
            {busy ? "删除中…" : confirmLabel}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}

/** 通用对话页：独立全屏新布局，包含历史侧栏、对话区、菜单/批量/重命名/删除确认与输入框。 */
export function ChatPage() {
  const toast = useToast();
  const { start, abort, streaming } = useSSE();
  const {
    items: attachments,
    uploading: attachmentsUploading,
    addFiles: addAttachmentFiles,
    addExisting: addExistingAttachment,
    remove: removeAttachment,
    clear: clearAttachments,
  } = useChatAttachmentDraft();
  const {
    selections: attachmentSelections,
    setSelection: setAttachmentSelection,
  forgetSelection,
  remapSelections: remapAttachmentSelections,
  browserAttachment,
    openDocument: openAttachmentDocument,
    closeDocument: closeAttachmentDocument,
  } = useAttachmentReader();
  const attachmentSelectionCounts = useMemo(
    () => Object.fromEntries(Object.entries(attachmentSelections).map(([id, indices]) => [id, indices.length])),
    [attachmentSelections],
  );

  // ── 会话与消息 ───────────────────────────────────────────────
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [groups, setGroups] = useState<ConversationGroup[]>([]);
  const [sessionsLoading, setSessionsLoading] = useState(true);
  const [sessionsLoaded, setSessionsLoaded] = useState(false);
  const [sessionsError, setSessionsError] = useState<string | null>(null);
  const [current, setCurrent] = useState<ChatSession | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [loadingMessages, setLoadingMessages] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  // ── 输入框与流式生成 ─────────────────────────────────────────
  const [draft, setDraft] = useState("");
  const [modelId, setModelId] = useState(() => localStorage.getItem(MODEL_PREFERENCE_KEY) ?? "");
  const [thinking, setThinking] = useState(() => localStorage.getItem(THINKING_PREFERENCE_KEY) === "1");
  const [streamText, setStreamText] = useState("");
  const [streamReasoning, setStreamReasoning] = useState("");
  const [streamRefs, setStreamRefs] = useState<MessageReferenceItem[]>([]);
  const [routeCategory, setRouteCategory] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  /** 每个会话已生成完成、但用户尚未查看的回复数量；用于侧栏红色数字徽标。 */
  const [completedCounts, setCompletedCounts] = useState<Record<string, number>>({});

  // ── 侧栏交互状态 ─────────────────────────────────────────────
  const [query, setQuery] = useState("");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingValue, setEditingValue] = useState("");
  const [menu, setMenu] = useState<MenuState | null>(null);
  const [moveOpen, setMoveOpen] = useState(false);
  const [newGroupOpen, setNewGroupOpen] = useState(false);
  const [newGroupName, setNewGroupName] = useState("");
  const [groupCreating, setGroupCreating] = useState(false);
  /** 分组管理弹窗状态：空分组也能在这里重命名或删除。 */
  const [groupManagerOpen, setGroupManagerOpen] = useState(false);
  const [groupEditingId, setGroupEditingId] = useState<string | null>(null);
  const [groupEditValue, setGroupEditValue] = useState("");
  const [groupBusy, setGroupBusy] = useState(false);
  const [groupDeleteTarget, setGroupDeleteTarget] = useState<ConversationGroup | null>(null);
  const [batchMode, setBatchMode] = useState(false);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(() => new Set<string>());
  const [batchMoveOpen, setBatchMoveOpen] = useState(false);
  const [batchBusy, setBatchBusy] = useState(false);
  const [confirmState, setConfirmState] = useState<ConfirmState | null>(null);
  const [confirmBusy, setConfirmBusy] = useState(false);
  const [mobileSidebarOpen, setMobileSidebarOpen] = useState(false);
  // P3-5：手机宽度下默认折叠，避免首次进入时右侧浮层直接盖住消息/输入框。
  const [attachmentRailCollapsed, setAttachmentRailCollapsed] = useState(() => (
    typeof window !== "undefined" && Boolean(window.matchMedia?.("(max-width: 760px)").matches)
  ));

  /** 本对话所有附件（输入框待发送在前，历史消息从新到旧）；克隆记录按文件指纹聚合。 */
  const conversationFiles = useMemo<ConversationAttachmentFile[]>(() => {
    const seen = new Set<string>();
    const rows: ConversationAttachmentFile[] = [];
    const add = (attachment: ChatAttachment, pending: boolean) => {
      const identity = attachmentRailIdentity(attachment);
      if (seen.has(identity)) return;
      seen.add(identity);
      rows.push({ attachment, pending });
    };
    for (const attachment of attachments) add(attachment, true);
    for (let index = messages.length - 1; index >= 0; index -= 1) {
      for (const attachment of messages[index].attachments ?? []) add(attachment, false);
    }
    return rows;
  }, [attachments, messages]);

  /** 切换会话后关闭旧会话的文件详情，避免附件栏还停留在上一会话的文件上。 */
  useEffect(() => {
    closeAttachmentDocument();
  }, [current?.id, closeAttachmentDocument]);

  /** 当前详情附件若因发送/克隆换了代表 ID，自动跟随到同指纹的最新附件或关闭详情。 */
  useEffect(() => {
    if (!browserAttachment) return;
    if (conversationFiles.some(({ attachment }) => attachment.id === browserAttachment.id)) return;
    const identity = attachmentRailIdentity(browserAttachment);
    const replacement = conversationFiles.find(
      ({ attachment }) => attachmentRailIdentity(attachment) === identity,
    )?.attachment;
    if (replacement) openAttachmentDocument(replacement);
    else closeAttachmentDocument();
  }, [browserAttachment, conversationFiles, closeAttachmentDocument, openAttachmentDocument]);

  // ── DOM 与流式/请求序号引用 ──────────────────────────────────
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const threadRef = useRef<HTMLDivElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const historyRef = useRef<HTMLDivElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const batchMoveRef = useRef<HTMLDivElement>(null);
  /** 用户是否停留在消息区底部；只有贴底时才自动跟随。 */
  const stickRef = useRef(true);
  /** 打开会话后的首次滚动使用瞬时定位，避免长对话从顶部缓慢滚到底部。 */
  const scrollInstantRef = useRef(true);
  const textRef = useRef("");
  const reasoningRef = useRef("");
  const refsRef = useRef<MessageReferenceItem[]>([]);
  const routeRef = useRef<string | null>(null);
  /** 按会话保存失败状态，切换出去后返回时仍能看到失败与重试入口。 */
  const failedRef = useRef<Record<string, string>>({});
  /** 按会话保存失败时已上传的附件，重试时随同一问题再次提交。 */
  const failedAttachmentsRef = useRef<Record<string, ChatAttachment[]>>({});
  /** 按会话保存失败时的手动选片/继续读取选项，切回会话后重试不丢范围。 */
  const failedTurnOptionsRef = useRef<Record<string, AttachmentTurnOptions>>({});
  /** 当前后台流所属会话；切换会话时不清空，流结束后清理。 */
  const activeStreamSessionRef = useRef<string | null>(null);
  /** 当前正在查看的会话；用于判断流式回调是否应更新界面。 */
  const visibleSessionIdRef = useRef<string | null>(null);
  /** 流式序号：停止/新建/删除当前会话后让旧 SSE 回调自动失效。 */
  const streamSeqRef = useRef(0);
  /** 消息加载序号：快速切换会话时丢弃过期响应。 */
  const messagesSeqRef = useRef(0);
  /** 防止在 streaming 状态尚未更新前重复点击发送导致重复建会话。 */
  const sendingRef = useRef(false);
  /** 首屏只按 URL 的 ?session= 恢复一次当前会话。 */
  const restoredRef = useRef(false);

  // ── 模型列表（沿用现有查询与“所有已启用 LLM 可切换”逻辑）────
  const {
    data: models,
    isLoading: modelsLoading,
    isError: modelsError,
  } = useQuery({
    queryKey: ["models", "LLM"],
    queryFn: () => modelApi.models("LLM"),
  });
  const selectable = useMemo(
    () => (models ?? []).filter((model: AiModel) => model.enabled),
    [models],
  );
  const activeModel = selectable.find((model) => model.id === modelId) ?? null;
  const modelPlaceholder = modelsLoading
    ? "正在加载模型…"
    : modelsError
      ? "模型加载失败"
      : "暂无可用模型";
  const thinkingHint = !activeModel
    ? (modelsLoading ? "正在加载模型…" : "暂无可用对话模型")
    : !activeModel.supports_thinking
      ? "当前模型不支持深度思考"
      : "";

  /** 把当前会话 ID 写入/移出地址栏 ?session=，刷新后仍能恢复当前对话。 */
  const syncSessionParam = useCallback((sessionId: string | null) => {
    const url = new URL(window.location.href);
    if (sessionId) url.searchParams.set("session", sessionId);
    else url.searchParams.delete("session");
    window.history.replaceState(
      window.history.state,
      "",
      `${url.pathname}${url.search}${url.hash}`,
    );
  }, []);

  /** 关闭历史操作菜单及其子菜单/新建分组输入态。 */
  const closeMenu = useCallback(() => {
    setMenu(null);
    setMoveOpen(false);
    setNewGroupOpen(false);
    setNewGroupName("");
  }, []);

  /** 让当前流式回调失效并中止请求，同时清空流式中间态（保留输入框内容）。 */
  const stopActiveStream = useCallback((clearVisibleFailure = false) => {
    streamSeqRef.current += 1;
    abort();
    activeStreamSessionRef.current = null;
    textRef.current = "";
    reasoningRef.current = "";
    refsRef.current = [];
    routeRef.current = null;
    setStreamText("");
    setStreamReasoning("");
    setStreamRefs([]);
    setRouteCategory(null);
    if (clearVisibleFailure) setFailed(null);
  }, [abort]);

  /** 切换会话时只切换“可见”的流式状态，后台流的 ref 缓冲保持不动。 */
  const restoreVisibleStream = useCallback((sessionId: string | null) => {
    // 失败记录按会话独立于“是否仍在流式”恢复；错误后的 finally 会清掉
    // activeStreamSessionRef，旧逻辑因此永远走不到恢复分支，重试气泡丢失。
    setFailed(sessionId ? failedRef.current[sessionId] ?? null : null);
    if (sessionId && activeStreamSessionRef.current === sessionId) {
      setStreamText(textRef.current);
      setStreamReasoning(reasoningRef.current);
      setStreamRefs(refsRef.current);
      setRouteCategory(routeRef.current);
      return;
    }
    setStreamText("");
    setStreamReasoning("");
    setStreamRefs([]);
    setRouteCategory(null);
    if (!sessionId) setFailed(null);
  }, []);

  /** 流式回答完成时累加该会话的未查看完成数；侧栏立即由加载动画切换为红色数字。 */
  const markSessionCompleted = useCallback((sessionId: string) => {
    setCompletedCounts((previous) => ({
      ...previous,
      [sessionId]: (previous[sessionId] ?? 0) + 1,
    }));
  }, []);

  /** 用户点开会话或重新发送时清除该会话的红色完成提示。 */
  const clearSessionCompleted = useCallback((sessionId: string) => {
    setCompletedCounts((previous) => {
      if (!previous[sessionId]) return previous;
      const next = { ...previous };
      delete next[sessionId];
      return next;
    });
  }, []);

  /** 加载侧栏会话列表，并把当前会话对象同步为服务端最新值（标题/活跃时间等）。 */
  const loadSessions = useCallback(async (): Promise<void> => {
    try {
      const list = await generalApi.listSessions();
      setSessions(list);
      setSessionsError(null);
      setCurrent((prev) => (prev ? list.find((item) => item.id === prev.id) ?? prev : prev));
    } catch (error) {
      const message = errorText(error, "加载历史失败");
      setSessionsError(message);
      toast(message);
    } finally {
      setSessionsLoading(false);
      setSessionsLoaded(true);
    }
  }, [toast]);

  /** 加载用户会话分组；失败只提示不清空已有分组，侧栏会回退到日期分组展示。 */
  const loadGroups = useCallback(async (): Promise<void> => {
    try {
      setGroups(await generalApi.groups());
    } catch (error) {
      toast(errorText(error, "加载分组失败"));
    }
  }, [toast]);

  /** 打开会话：保留后台流、切换可见流式状态并加载消息；过期响应会被序号丢弃。 */
  const openSession = useCallback(async (session: ChatSession, remember = true) => {
    messagesSeqRef.current += 1;
    const seq = messagesSeqRef.current;
    visibleSessionIdRef.current = session.id;
    clearSessionCompleted(session.id);
    restoreVisibleStream(session.id);
    stickRef.current = true;
    scrollInstantRef.current = true;
    setCurrent(session);
    setMessages([]);
    setLoadError(null);
    setLoadingMessages(true);
    setEditingId(null);
    setEditingValue("");
    setMobileSidebarOpen(false);
    if (remember) syncSessionParam(session.id);
    try {
      const list = await generalApi.messages(session.id);
      if (messagesSeqRef.current !== seq) return;
      setMessages(list);
    } catch (error) {
      if (messagesSeqRef.current !== seq) return;
      const message = errorText(error, "加载消息失败");
      setLoadError(message);
      toast(message);
    } finally {
      if (messagesSeqRef.current === seq) setLoadingMessages(false);
    }
  }, [clearSessionCompleted, restoreVisibleStream, syncSessionParam, toast]);

  /** 回到“新对话”空态：清空当前视图与消息；已有后台流继续运行，但不再展示在空态上。 */
  const clearConversation = useCallback(() => {
    messagesSeqRef.current += 1;
    visibleSessionIdRef.current = null;
    restoreVisibleStream(null);
    setCurrent(null);
    setMessages([]);
    setLoadError(null);
    setLoadingMessages(false);
    setEditingId(null);
    setEditingValue("");
    stickRef.current = true;
    scrollInstantRef.current = true;
    setMobileSidebarOpen(false);
    syncSessionParam(null);
  }, [restoreVisibleStream, syncSessionParam]);

  /** 用返回/优化后的会话对象替换列表与当前会话中的同 ID 项；按字段合并避免丢失未返回字段。 */
  const replaceSession = useCallback((updated: ChatSession) => {
    setSessions((prev) => prev.map((item) => (item.id === updated.id ? { ...item, ...updated } : item)));
    setCurrent((prev) => (prev && prev.id === updated.id ? { ...prev, ...updated } : prev));
  }, []);

  /** 接口失败时把某条会话恢复为操作前的原始值，实现乐观更新的回滚。 */
  const revertSession = useCallback((original: ChatSession) => {
    setSessions((prev) => prev.map((item) => (item.id === original.id ? { ...item, ...original } : item)));
    setCurrent((prev) => (prev && prev.id === original.id ? { ...prev, ...original } : prev));
  }, []);

  // ── 首屏加载与 URL 恢复 ─────────────────────────────────────
  useEffect(() => {
    void loadSessions();
    void loadGroups();
  }, [loadSessions, loadGroups]);

  // 通用对话强制浅色稿：给 body 加标记，让挂到 body 的 Select 弹层也用浅色变量。
  useEffect(() => {
    document.body.classList.add("gc-light");
    return () => {
      document.body.classList.remove("gc-light");
    };
  }, []);

  // 离开页面时中止未完成的流，避免后台继续消耗模型调用。
  useEffect(() => {
    return () => {
      streamSeqRef.current += 1;
      abort();
    };
  }, [abort]);

  useEffect(() => {
    if (!sessionsLoaded || restoredRef.current) return;
    restoredRef.current = true;
    const requested = new URLSearchParams(window.location.search).get("session");
    if (!requested) return;
    const local = sessions.find((item) => item.id === requested);
    if (local) {
      void openSession(local, false);
      return;
    }
    // 列表里没有该会话：可能无权限或已删除。尝试直接读取，失败则静默忽略并清理 URL。
    void (async () => {
      try {
        const remote = await generalApi.get(requested);
        setSessions((prev) => (prev.some((item) => item.id === remote.id) ? prev : [remote, ...prev]));
        await openSession(remote, false);
      } catch {
        syncSessionParam(null);
      }
    })();
  }, [sessionsLoaded, sessions, openSession, syncSessionParam]);

  // ── 模型与深度思考联动（沿用旧逻辑：默认选第一个启用模型，不支持则关闭思考）──
  /** 模型列表就绪后默认选中第一个已启用模型；原选中模型被停用时回退到第一个可用模型。 */
  useEffect(() => {
    if (selectable.length === 0) return;
    if (!modelId || !selectable.some((model) => model.id === modelId)) {
      setModelId(selectable[0].id);
    }
  }, [modelId, selectable]);

  /** 切到不支持深度思考的模型时，自动关闭已开启的深度思考开关。 */
  useEffect(() => {
    if (activeModel && !activeModel.supports_thinking && thinking) setThinking(false);
  }, [activeModel, thinking]);

  /** 记住模型与深度思考偏好；只在本机浏览器保存，不影响其他账号或设备。 */
  useEffect(() => {
    if (modelId) localStorage.setItem(MODEL_PREFERENCE_KEY, modelId);
  }, [modelId]);
  useEffect(() => {
    localStorage.setItem(THINKING_PREFERENCE_KEY, thinking ? "1" : "0");
  }, [thinking]);

  /** 模型列表加载失败时给出一次明确提示，避免输入框底部只剩空下拉。 */
  useEffect(() => {
    if (modelsError) toast("加载模型列表失败，请检查模型配置");
  }, [modelsError, toast]);

  // ── 派生数据 ────────────────────────────────────────────────
  const sections = useMemo(
    () => buildHistorySections(sessions, groups, query),
    [sessions, groups, query],
  );
  const visibleOrderedSessions = useMemo(
    () => sections.flatMap((section) => section.items),
    [sections],
  );
  const visibleIds = useMemo(
    () => visibleOrderedSessions.map((session) => session.id),
    [visibleOrderedSessions],
  );
  const allVisibleSelected = visibleIds.length > 0 && visibleIds.every((id) => selectedIds.has(id));
  const menuSession = menu ? sessions.find((session) => session.id === menu.sessionId) ?? null : null;
  const menuTitle = menuSession ? formatSessionTitle(menuSession) : "";
  const activeSessionId = current?.id ?? null;
  // 只有“当前可见会话”确实是流所属会话时，才展示停止/流式气泡；
  // 切换去查看其他历史时，后台流继续写入 ref，等切回来时再恢复显示。
  const viewStreaming = streaming && activeStreamSessionRef.current === activeSessionId;
  const otherStreaming = streaming
    && activeStreamSessionRef.current !== null
    && activeStreamSessionRef.current !== activeSessionId;
  const hasStreamingContent = Boolean(
    streamText || streamReasoning || streamRefs.length > 0 || routeCategory,
  );
  const hasConversation = messages.length > 0
    || hasStreamingContent
    || viewStreaming
    || Boolean(failed)
    || loadingMessages
    || Boolean(loadError);
  const threadTitle = current ? formatSessionTitle(current) : "新对话";
  const threadMeta = formatThreadMeta(current?.last_active_at ?? null);

  const confirmTitle = confirmState?.kind === "batch" ? "批量删除对话" : "删除对话";
  const confirmDescription = confirmState?.kind === "batch"
    ? `确定删除选中的 ${confirmState.ids.length} 个对话吗？删除后消息与引用记录将一并清除，且不可恢复。`
    : "删除后，该对话的消息与引用记录将一并清除，且不可恢复。";
  const confirmTarget = confirmState
    ? confirmState.kind === "single"
      ? formatSessionTitle(confirmState.session)
      : `${confirmState.ids.length} 个对话`
    : "";
  const confirmLabel = confirmState?.kind === "batch" ? `删除 ${confirmState.ids.length} 个` : "删除";

  // ── 滚动、菜单、批量选择等副作用 ─────────────────────────────
  // 新消息/流式增量到达时贴底滚动；上翻查看历史时不打扰用户。
  useEffect(() => {
    if (!stickRef.current) return;
    const target = endRef.current;
    // 加载中/错误态下没有 endRef，此时不要消耗“瞬时滚动”标记，等消息真正渲染后再定位。
    if (!target) return;
    const behavior: ScrollBehavior = scrollInstantRef.current || viewStreaming ? "auto" : "smooth";
    // 按动画帧合并高频流式增量，避免每个 token 都触发布局与滚动计算。
    const frame = requestAnimationFrame(() => {
      if (!stickRef.current) return;
      target.scrollIntoView({ behavior, block: "end" });
      scrollInstantRef.current = false;
    });
    return () => cancelAnimationFrame(frame);
  }, [messages, streamText, streamReasoning, viewStreaming, failed]);

  // 会话列表变化（如批量/删除后）时，把已不存在的勾选项从批量选择中剔除。
  useEffect(() => {
    setSelectedIds((prev) => {
      if (prev.size === 0) return prev;
      const existing = new Set(sessions.map((session) => session.id));
      const next = new Set([...prev].filter((id) => existing.has(id)));
      return next.size === prev.size ? prev : next;
    });
  }, [sessions]);

  // 点击菜单外部关闭历史菜单；菜单内的点击（含子菜单）不关闭。
  useEffect(() => {
    if (!menu) return;
    const onPointerDown = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (target && menuRef.current?.contains(target)) return;
      closeMenu();
    };
    document.addEventListener("mousedown", onPointerDown);
    return () => document.removeEventListener("mousedown", onPointerDown);
  }, [menu, closeMenu]);

  // 历史列表滚动或窗口变化时关闭菜单，避免浮层与触发的列表项错位。
  useEffect(() => {
    if (!menu) return;
    const onViewportChange = () => closeMenu();
    const historyEl = historyRef.current;
    historyEl?.addEventListener("scroll", onViewportChange, { passive: true });
    window.addEventListener("resize", onViewportChange);
    return () => {
      historyEl?.removeEventListener("scroll", onViewportChange);
      window.removeEventListener("resize", onViewportChange);
    };
  }, [menu, closeMenu]);

  // 批量移动分组浮层：点击外部时收起。
  useEffect(() => {
    if (!batchMoveOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (target && batchMoveRef.current?.contains(target)) return;
      setBatchMoveOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    return () => document.removeEventListener("mousedown", onPointerDown);
  }, [batchMoveOpen]);

  // Esc 分层关闭：确认弹窗 → 新建分组输入 → 移动分组子菜单 → 主菜单 → 批量移动菜单。
  useEffect(() => {
    if (!menu && !batchMoveOpen && !confirmState) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (confirmState) {
        if (!confirmBusy) setConfirmState(null);
        return;
      }
      if (newGroupOpen) {
        setNewGroupOpen(false);
        setNewGroupName("");
        return;
      }
      if (moveOpen) {
        setMoveOpen(false);
        return;
      }
      if (menu) {
        closeMenu();
        return;
      }
      setBatchMoveOpen(false);
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [menu, moveOpen, newGroupOpen, batchMoveOpen, confirmState, confirmBusy, closeMenu]);

  // ── 单条会话操作：置顶 / 移动分组 / 改名 / 续写 / 删除 ───────
  /** 置顶/取消置顶：先乐观重排，失败回滚原值并提示。 */
  const togglePin = async (session: ChatSession): Promise<void> => {
    const nextPinned = !session.pinned_at;
    const optimistic: ChatSession = {
      ...session,
      pinned_at: nextPinned ? new Date().toISOString() : null,
    };
    replaceSession(optimistic);
    try {
      const updated = await generalApi.patch(session.id, { pinned: nextPinned });
      replaceSession({ ...optimistic, ...updated });
    } catch (error) {
      revertSession(session);
      toast(errorText(error, nextPinned ? "置顶失败" : "取消置顶失败"));
    }
  };

  /** 把会话移动到指定分组（null 表示未分组）；乐观更新，失败回滚并提示。 */
  const moveSessionToGroup = async (session: ChatSession, groupId: string | null): Promise<void> => {
    if ((session.group_id ?? null) === groupId) return;
    const optimistic: ChatSession = { ...session, group_id: groupId };
    replaceSession(optimistic);
    try {
      const updated = await generalApi.patch(session.id, { group_id: groupId });
      replaceSession({ ...optimistic, ...updated });
    } catch (error) {
      revertSession(session);
      toast(errorText(error, "移动分组失败"));
    }
  };

  /** 退出原地改名并丢弃未保存内容。 */
  const cancelEditing = () => {
    setEditingId(null);
    setEditingValue("");
  };

  /**
   * 提交原地改名：1–100 字校验；先乐观更新，Enter 即退出编辑态；
   * 接口失败时回滚原标题并 toast。校验不通过时保持输入框继续编辑。
   */
  const commitRename = async (session: ChatSession): Promise<void> => {
    const raw = editingValue.trim();
    const previousTitle = formatSessionTitle(session);
    if (!raw) {
      toast("名称不能为空（1–100 字）");
      return;
    }
    if (raw.length > MAX_TITLE_LENGTH) {
      toast(`名称不能超过 ${MAX_TITLE_LENGTH} 字`);
      return;
    }
    if (raw === previousTitle) {
      cancelEditing();
      return;
    }
    cancelEditing();
    const optimistic: ChatSession = { ...session, title: raw };
    replaceSession(optimistic);
    try {
      const updated = await generalApi.patch(session.id, { title: raw });
      replaceSession({ ...optimistic, ...updated });
    } catch (error) {
      revertSession(session);
      toast(errorText(error, "修改名称失败"));
    }
  };

  /** 改名输入框键盘：Enter 提交、Esc 取消；输入法组合态放行给输入法。 */
  const handleRenameKeyDown = (
    event: ReactKeyboardEvent<HTMLInputElement>,
    session: ChatSession,
  ) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === "Enter") {
      event.preventDefault();
      event.stopPropagation();
      void commitRename(session);
      return;
    }
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      cancelEditing();
    }
  };

  /** 进入原地改名：关闭菜单，输入框预填当前标题。 */
  const startEditing = (session: ChatSession) => {
    closeMenu();
    setEditingId(session.id);
    setEditingValue(formatSessionTitle(session));
  };

  /** 创建分组并把触发菜单的会话移入；失败保留输入并提示，成功关闭菜单。 */
  const submitNewGroup = async (): Promise<void> => {
    if (groupCreating) return;
    const name = newGroupName.trim();
    const targetId = menu?.sessionId;
    if (!targetId) return;
    if (!name) {
      toast("请输入分组名称");
      return;
    }
    if (name.length > MAX_GROUP_NAME_LENGTH) {
      toast(`分组名称不能超过 ${MAX_GROUP_NAME_LENGTH} 字`);
      return;
    }
    if (groups.some((group) => group.name === name)) {
      toast("已存在同名分组");
      return;
    }
    const targetSession = sessions.find((session) => session.id === targetId);
    setGroupCreating(true);
    try {
      const created = await generalApi.createGroup(name);
      setGroups((prev) => [...prev, created].sort((a, b) => (a.sort_order ?? 0) - (b.sort_order ?? 0)));
      setNewGroupOpen(false);
      setNewGroupName("");
      closeMenu();
      if (targetSession) await moveSessionToGroup(targetSession, created.id);
    } catch (error) {
      toast(errorText(error, "创建分组失败"));
    } finally {
      setGroupCreating(false);
    }
  };

  /** 打开分组管理弹窗并刷新列表，保证空分组也能被看到和清理。 */
  const openGroupManager = () => {
    setGroupEditingId(null);
    setGroupDeleteTarget(null);
    setGroupManagerOpen(true);
    void loadGroups();
  };

  /** 关闭分组管理弹窗；有请求进行中时不关闭，避免状态丢失。 */
  const closeGroupManager = () => {
    if (groupBusy) return;
    setGroupManagerOpen(false);
    setGroupEditingId(null);
    setGroupDeleteTarget(null);
  };

  /** 进入分组名称的内联编辑态。 */
  const startGroupRename = (group: ConversationGroup) => {
    setGroupDeleteTarget(null);
    setGroupEditingId(group.id);
    setGroupEditValue(group.name);
  };

  /** 保存分组重命名：本地校验长度/重名，成功后同步侧栏分组列表。 */
  const saveGroupRename = async (group: ConversationGroup): Promise<void> => {
    if (groupBusy) return;
    const name = groupEditValue.trim();
    if (!name) {
      toast("请输入分组名称");
      return;
    }
    if (name.length > MAX_GROUP_NAME_LENGTH) {
      toast(`分组名称不能超过 ${MAX_GROUP_NAME_LENGTH} 字`);
      return;
    }
    if (name === group.name) {
      setGroupEditingId(null);
      return;
    }
    if (groups.some((item) => item.id !== group.id && item.name === name)) {
      toast("已存在同名分组");
      return;
    }
    setGroupBusy(true);
    try {
      const updated = await generalApi.renameGroup(group.id, name);
      setGroups((prev) => prev.map((item) => (item.id === group.id ? { ...item, ...updated } : item)));
      setGroupEditingId(null);
      toast("分组已重命名");
    } catch (error) {
      toast(errorText(error, "重命名分组失败"));
    } finally {
      setGroupBusy(false);
    }
  };

  /** 确认删除分组：服务端把组内会话移到未分组，本地同步会话和当前对话。 */
  const confirmGroupDelete = async (): Promise<void> => {
    const group = groupDeleteTarget;
    if (!group || groupBusy) return;
    setGroupBusy(true);
    try {
      const result = await generalApi.deleteGroup(group.id);
      setGroups((prev) => prev.filter((item) => item.id !== group.id));
      setSessions((prev) => prev.map((session) => (
        session.group_id === group.id ? { ...session, group_id: null } : session
      )));
      setCurrent((prev) => (
        prev && prev.group_id === group.id ? { ...prev, group_id: null } : prev
      ));
      setGroupDeleteTarget(null);
      setGroupEditingId(null);
      toast(result.moved_sessions > 0
        ? `分组已删除，${result.moved_sessions} 个会话已移到未分组`
        : "分组已删除");
      void loadSessions();
    } catch (error) {
      toast(errorText(error, "删除分组失败"));
    } finally {
      setGroupBusy(false);
    }
  };

  /** 新建分组输入框键盘：Enter 创建、Esc 只关闭新建态；输入法组合态放行给输入法。 */
  const handleNewGroupKeyDown = (event: ReactKeyboardEvent<HTMLInputElement>) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === "Enter") {
      event.preventDefault();
      event.stopPropagation();
      void submitNewGroup();
      return;
    }
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      setNewGroupOpen(false);
      setNewGroupName("");
    }
  };

  /** 在新对话中继续（fork）：复制消息与引用后打开新会话，原会话保留。 */
  const forkSession = async (session: ChatSession): Promise<void> => {
    closeMenu();
    try {
      const created = await generalApi.fork(session.id);
      setSessions((prev) => [created, ...prev.filter((item) => item.id !== created.id)]);
      await openSession(created, true);
      toast("已在新对话中继续");
      void loadSessions();
    } catch (error) {
      toast(errorText(error, "新建对话失败，请稍后重试"));
    }
  };

  /** 打开单条会话的删除确认弹窗（自定义弹窗，不使用 window.confirm）。 */
  const requestDelete = (session: ChatSession) => {
    closeMenu();
    setConfirmState({ kind: "single", session });
  };

  /** 打开批量删除确认弹窗；未选择时不响应。 */
  const requestBatchDelete = () => {
    if (selectedIds.size === 0 || batchBusy) return;
    setBatchMoveOpen(false);
    setConfirmState({ kind: "batch", ids: [...selectedIds] });
  };

  /**
   * 执行删除（单条或批量）：删除当前会话或后台流所属会话前先终止其流式生成；
   * 成功后更新列表，当前会话被删时优先选中下一条可见会话，否则回到空态；失败保留弹窗并提示。
   */
  const confirmDelete = async (): Promise<void> => {
    if (!confirmState || confirmBusy) return;
    const ids = confirmState.kind === "single" ? [confirmState.session.id] : confirmState.ids;
    if (ids.length === 0) {
      setConfirmState(null);
      return;
    }
    const isBatch = confirmState.kind === "batch";
    const currentDeleted = Boolean(current && ids.includes(current.id));
    const streamDeleted = Boolean(
      activeStreamSessionRef.current && ids.includes(activeStreamSessionRef.current),
    );
    const nextSession = currentDeleted ? pickNextSession(visibleOrderedSessions, ids) : null;
    if (currentDeleted || streamDeleted) stopActiveStream(currentDeleted);
    setCompletedCounts((previous) => {
      const next = { ...previous };
      let changed = false;
      for (const id of ids) {
        if (id in next) {
          delete next[id];
          changed = true;
        }
      }
      return changed ? next : previous;
    });
    setConfirmBusy(true);
    try {
      if (isBatch) await generalApi.batch({ ids, action: "delete" });
      else await generalApi.remove(ids[0]);
      const removed = new Set(ids);
      for (const id of removed) {
        clearFailedSession(
          id, failedRef.current, failedAttachmentsRef.current, failedTurnOptionsRef.current,
        );
      }
      setSessions((prev) => prev.filter((session) => !removed.has(session.id)));
      setSelectedIds((prev) => {
        if (prev.size === 0) return prev;
        const next = new Set([...prev].filter((id) => !removed.has(id)));
        return next.size === prev.size ? prev : next;
      });
      setConfirmState(null);
      if (isBatch) exitBatchMode();
      if (currentDeleted) {
        if (nextSession) await openSession(nextSession, true);
        else clearConversation();
      }
      void loadSessions();
    } catch (error) {
      toast(errorText(error, isBatch ? "批量删除失败" : "删除失败"));
    } finally {
      setConfirmBusy(false);
    }
  };

  // ── 批量选择与批量移动 ──────────────────────────────────────
  /** 进入批量模式（初始不预选，由用户显式勾选）；同时退出改名态与已打开菜单。 */
  const enterBatchMode = () => {
    closeMenu();
    cancelEditing();
    setBatchMoveOpen(false);
    setBatchMode(true);
    setSelectedIds(new Set<string>());
  };

  /** 退出批量模式并清空所有勾选项。 */
  const exitBatchMode = () => {
    setBatchMode(false);
    setSelectedIds(new Set<string>());
    setBatchMoveOpen(false);
  };

  /** 批量模式下切换单个会话的勾选状态；批量请求进行中不响应。 */
  const toggleSelected = (sessionId: string) => {
    if (batchBusy) return;
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(sessionId)) next.delete(sessionId);
      else next.add(sessionId);
      return next;
    });
  };

  /** 全选/取消全选“当前列表”（搜索过滤后的全部可见会话）。 */
  const toggleSelectAll = () => {
    if (batchBusy) return;
    setSelectedIds((prev) => {
      const next = new Set(prev);
      const allSelected = visibleIds.length > 0 && visibleIds.every((id) => next.has(id));
      visibleIds.forEach((id) => {
        if (allSelected) next.delete(id);
        else next.add(id);
      });
      return next;
    });
  };

  /** 批量移动到分组（null 为未分组）：乐观更新选中项，失败恢复原分组并提示，成功后退出批量模式。 */
  const handleBatchMove = async (groupId: string | null): Promise<void> => {
    const ids = [...selectedIds];
    if (ids.length === 0 || batchBusy) return;
    const idSet = new Set(ids);
    const originals = new Map<string, ChatSession>();
    sessions.forEach((session) => {
      if (idSet.has(session.id)) originals.set(session.id, session);
    });
    const groupName = groupId
      ? groups.find((group) => group.id === groupId)?.name ?? "分组"
      : "未分组";
    setBatchMoveOpen(false);
    setBatchBusy(true);
    setSessions((prev) => prev.map((session) => (idSet.has(session.id) ? { ...session, group_id: groupId } : session)));
    setCurrent((prev) => (prev && idSet.has(prev.id) ? { ...prev, group_id: groupId } : prev));
    try {
      await generalApi.batch({ ids, action: "move", group_id: groupId });
      exitBatchMode();
      toast(`已移动到「${groupName}」`);
      void loadSessions();
    } catch (error) {
      setSessions((prev) => prev.map((session) => originals.get(session.id) ?? session));
      setCurrent((prev) => (prev && originals.has(prev.id) ? originals.get(prev.id) ?? prev : prev));
      toast(errorText(error, "批量移动失败"));
    } finally {
      setBatchBusy(false);
    }
  };

  // ── 新建对话 / 输入框交互 ───────────────────────────────────
  /** 新建对话：回到空态但保留已有后台流；真正建会话推迟到首次发送，避免列表出现空会话。 */
  const newChat = () => {
    closeMenu();
    exitBatchMode();
    cancelEditing();
    clearConversation();
    window.requestAnimationFrame(() => textareaRef.current?.focus());
  };

  /** 点击历史项：批量模式下切换勾选；普通模式下打开会话（当前会话仅关闭移动端抽屉）。 */
  const handleHistoryItemClick = (session: ChatSession, active: boolean) => {
    if (editingId === session.id) return;
    if (batchMode) {
      toggleSelected(session.id);
      return;
    }
    // 点击历史项视为已查看：清除红色数字；若仍处于后台生成则加载动画优先。
    clearSessionCompleted(session.id);
    if (active && !loadError) {
      setMobileSidebarOpen(false);
      return;
    }
    void openSession(session);
  };

  /** 打开历史菜单：依据 ⋯ 按钮位置计算坐标，并把浮层限制在视口内。 */
  const openMenu = (session: ChatSession, event: ReactMouseEvent<HTMLButtonElement>) => {
    event.stopPropagation();
    const rect = event.currentTarget.getBoundingClientRect();
    const maxLeft = Math.max(8, window.innerWidth - MENU_WIDTH - 8);
    const left = clamp(rect.right + 10, 8, maxLeft);
    const maxTop = Math.max(12, window.innerHeight - MENU_ESTIMATED_HEIGHT - 12);
    const top = clamp(rect.top - 8, 12, maxTop);
    setMoveOpen(false);
    setNewGroupOpen(false);
    setNewGroupName("");
    setBatchMoveOpen(false);
    setMenu({
      sessionId: session.id,
      left,
      top,
      maxHeight: Math.max(200, window.innerHeight - top - 12),
    });
  };

  /** 记录用户是否停留在消息区底部：距底 80px 内才自动跟随流式输出。 */
  const handleThreadScroll = (event: ReactUIEvent<HTMLDivElement>) => {
    const el = event.currentTarget;
    stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < STICK_THRESHOLD;
  };

  /** 输入框键盘：Enter 发送、Shift+Enter 换行；输入法选词中的 Enter 放行给输入法。 */
  const handleComposerKeyDown = (event: ReactKeyboardEvent<HTMLTextAreaElement>) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void send();
    }
  };

  /** 输入框粘贴图片/文件时转为附件上传，不把二进制当作文本插入。 */
  const handleComposerPaste = (event: ReactClipboardEvent<HTMLTextAreaElement>) => {
    const files = Array.from(event.clipboardData.files);
    if (files.length === 0) return;
    event.preventDefault();
    void addAttachmentFiles(files);
  };

  /** 停止当前生成：先让旧 SSE 回调失效，再 abort；已生成的片段保留在界面上。 */
  const handleStop = () => {
    streamSeqRef.current += 1;
    activeStreamSessionRef.current = null;
    abort();
  };

  /**
   * 发送消息：为空/生成中直接忽略；首次发送自动建会话；随后走 SSE 流式回答。
   * 关键边界：建会话失败时归还输入内容；已开始的流在切换会话后继续写入后台 ref。
   */
  const send = async (
    raw?: string,
    retryAttachments?: ChatAttachment[],
    turnOptions?: SendTurnOptions,
  ): Promise<void> => {
    const { usingRetryAttachments, pendingAttachments, continueIds, pendingSelection } =
      resolvePendingTurn(attachments, retryAttachments, turnOptions, attachmentSelections);
    const usingDraft = raw === undefined;
    const trimmed = (raw ?? draft).trim();
    // 允许只上传附件发送；用固定提示占位，后端仍要求非空 content。
    const content = trimmed || (pendingAttachments.length > 0 ? "请查看我上传的附件。" : "");
    // 历史消息尚在加载时不允许发送，避免新消息被稍后返回的历史消息覆盖。
    if (!content || sendingRef.current || loadingMessages) return;
    if (attachmentsUploading) {
      toast("附件正在上传，请稍候");
      return;
    }
    if (streaming) {
      if (activeStreamSessionRef.current && activeStreamSessionRef.current !== current?.id) {
        toast("另一会话正在生成回复，请稍候或先停止");
      }
      return;
    }
    if (!modelId) {
      toast("请先在设置中启用至少一个对话模型");
      return;
    }
    sendingRef.current = true;
    if (usingDraft) setDraft("");
    setFailed(null);
    setLoadError(null);
    stickRef.current = true;
    scrollInstantRef.current = false;
    textRef.current = "";
    reasoningRef.current = "";
    refsRef.current = [];
    routeRef.current = null;
    setStreamText("");
    setStreamReasoning("");
    setStreamRefs([]);
    setRouteCategory(null);
    const seq = ++streamSeqRef.current;
    const viewSeq = messagesSeqRef.current;
    let activeSessionId: string | null = null;

    try {
      let session = current;
      if (!session) {
        let created: ChatSession | null = null;
        try {
          created = await generalApi.createSession();
        } catch (error) {
          // 建会话失败时把用户输入还回输入框，避免内容丢失。
          setDraft((prev) => (prev ? prev : content));
          toast(errorText(error, "创建会话失败"));
          return;
        }
        if (!created) return;
        if (streamSeqRef.current !== seq || messagesSeqRef.current !== viewSeq) {
          // 建会话期间用户已切换/新建对话：清理刚建的空会话，避免侧栏留下空“新对话”。
          void generalApi.remove(created.id).catch(() => undefined);
          return;
        }
        setSessions((prev) => [created, ...prev.filter((item) => item.id !== created.id)]);
        setCurrent(created);
        visibleSessionIdRef.current = created.id;
        syncSessionParam(created.id);
        session = created;
      }
      const sessionId = session.id;
      activeSessionId = sessionId;
      activeStreamSessionRef.current = sessionId;
      visibleSessionIdRef.current = sessionId;
      clearSessionCompleted(sessionId);
      delete failedRef.current[sessionId];
      delete failedAttachmentsRef.current[sessionId];
      delete failedTurnOptionsRef.current[sessionId];
      setFailed(null);

      setMessages((prev) => [
        ...prev,
        {
          id: `temp-${Date.now()}`,
          role: "user",
          content,
          reasoning_content: null,
          token_usage: null,
          is_compacted: false,
          params_snapshot: null,
          created_at: new Date().toISOString(),
          references: [],
          attachments: pendingAttachments,
        },
      ]);
      if (!usingRetryAttachments) clearAttachments();

      await start(
        (signal) => generalApi.chat(
          sessionId,
          {
            content, model_id: modelId, enable_thinking: thinking,
            attachment_ids: pendingAttachments.map((item) => item.id),
            attachment_selection: pendingSelection,
            attachment_continue: continueIds,
          },
          signal,
        ),
        {
          onEvent: async (event: SseEvent) => {
            if (streamSeqRef.current !== seq) return;
            const visible = () => visibleSessionIdRef.current === sessionId;
            if (event.type === "attachment_usage") {
              // O13：后台流的 usage 事件只写当前可见会话，不能在切会话后写到最后一条消息。
              if (!visible()) return;
              // 流开始时就把本轮已用/未读片段挂到最后一条用户消息上，回答完成后回读消息仍保留。
              setMessages((previous) => {
                let index = previous.length - 1;
                while (index >= 0 && previous[index].role !== "user") index -= 1;
                if (index < 0) return previous;
                const next = [...previous];
                next[index] = { ...next[index], attachment_context: event.data };
                return next;
              });
              return;
            }
            if (event.type === "route") {
              routeRef.current = event.data.category;
              if (visible()) setRouteCategory(event.data.category);
              return;
            }
            if (event.type === "delta") {
              textRef.current += event.data.content;
              if (visible()) setStreamText(textRef.current);
              return;
            }
            if (event.type === "reasoning") {
              reasoningRef.current += event.data.content;
              if (visible()) setStreamReasoning(reasoningRef.current);
              return;
            }
            if (event.type === "reference") {
              // 同一引用 ID 只保留最新一条，避免重复事件把标签堆叠。
              const next = [...refsRef.current.filter((item) => item.id !== event.data.id), event.data];
              refsRef.current = next;
              if (visible()) setStreamRefs(next);
              return;
            }
            if (event.type === "error") {
              toast(event.data.message);
              failedRef.current[sessionId] = content;
              failedAttachmentsRef.current[sessionId] = pendingAttachments;
              failedTurnOptionsRef.current[sessionId] = failedTurnOptions(pendingSelection, continueIds);
              // S9：失败丢弃未落库的半截流式正文，与工作室页面统一，只保留失败气泡重试。
              textRef.current = "";
              reasoningRef.current = "";
              refsRef.current = [];
              routeRef.current = null;
              if (visible()) {
                setFailed(content);
                setStreamText("");
                setStreamReasoning("");
                setStreamRefs([]);
                setRouteCategory(null);
              }
              return;
            }
            if (event.type === "done") {
              const messageId = event.data.message_id;
              const tokenUsage = event.data.token_usage ?? null;
              const finalText = textRef.current;
              const finalReasoning = reasoningRef.current;
              const finalRefs = refsRef.current;
              // SSE done 到达即视为流结束：先切出红色数字，再回读落库消息，避免等待回读期间仍显示加载动画。
              markSessionCompleted(sessionId);
              try {
                const list = await generalApi.messages(sessionId);
                if (streamSeqRef.current !== seq) return;
                // S6：后端可能把复用的旧附件克隆成新 ID，回读后迁移手动选片键。
                remapAttachmentSelections(storedAttachmentRemap(list, content, pendingAttachments));
                if (visible()) setMessages(list);
              } catch {
                if (streamSeqRef.current !== seq) return;
                // 回读失败时用流式内容兜底，至少不让用户丢掉已经生成的回答。
                if (finalText && visible()) {
                  setMessages((prev) => [...prev, {
                    id: messageId ?? `local-${Date.now()}`,
                    role: "assistant",
                    content: finalText,
                    reasoning_content: finalReasoning || null,
                    token_usage: tokenUsage,
                    is_compacted: false,
                    params_snapshot: null,
                    created_at: new Date().toISOString(),
                    references: finalRefs,
                  }]);
                }
              }
              if (streamSeqRef.current !== seq) return;
              textRef.current = "";
              reasoningRef.current = "";
              refsRef.current = [];
              routeRef.current = null;
              delete failedRef.current[sessionId];
              delete failedAttachmentsRef.current[sessionId];
              delete failedTurnOptionsRef.current[sessionId];
              if (visible()) {
                setStreamText("");
                setStreamReasoning("");
                setStreamRefs([]);
                setRouteCategory(null);
                setFailed(null);
                setLoadingMessages(false);
              }
              void loadSessions();
            }
          },
          onError: (message) => {
            if (streamSeqRef.current !== seq) return;
            toast(message);
            failedRef.current[sessionId] = content;
            failedAttachmentsRef.current[sessionId] = pendingAttachments;
            failedTurnOptionsRef.current[sessionId] = failedTurnOptions(pendingSelection, continueIds);
            textRef.current = "";
            reasoningRef.current = "";
            refsRef.current = [];
            routeRef.current = null;
            if (visibleSessionIdRef.current === sessionId) {
              setFailed(content);
              setStreamText("");
              setStreamReasoning("");
              setStreamRefs([]);
              setRouteCategory(null);
            }
          },
        },
      );
    } finally {
      sendingRef.current = false;
      if (activeSessionId && activeStreamSessionRef.current === activeSessionId) {
        activeStreamSessionRef.current = null;
      }
    }
  };

  /** 重试刚才失败的问题：先移除失败时留下的临时用户消息，避免界面出现两条相同提问。 */
  const retry = () => {
    if (!failed || streaming) return;
    setMessages((prev) => dropTrailingFailedUserMessages(prev, failed));
    const sessionId = visibleSessionIdRef.current;
    const retryAttachments = sessionId ? failedAttachmentsRef.current[sessionId] ?? [] : [];
    const options = sessionId ? failedTurnOptionsRef.current[sessionId] : undefined;
    void send(failed, retryAttachments, retryTurnOptions(options));
  };

  /** 打开右侧附件栏并定位到文件：消息/历史克隆按文件指纹归一到当前代表附件。 */
  const openRailAttachment = (attachment: ChatAttachment) => {
    const identity = attachmentRailIdentity(attachment);
    const representative = conversationFiles.find(
      (item) => attachmentRailIdentity(item.attachment) === identity,
    )?.attachment ?? attachment;
    setAttachmentRailCollapsed(false);
    openAttachmentDocument(representative);
  };

  /** 应用右侧栏的手动选片：有勾选则加入草稿并手动选片；清空则恢复自动按问题检索。 */
  const applyAttachmentDocumentSelection = (attachment: ChatAttachment, indices: number[]) => {
    if (indices.length > 0) {
      // P3-3：草稿满 5 个时 addExistingAttachment 会拒绝加入；先拦住，
      // 避免只写 selection 没进草稿，rail 徽标与实际发送内容不一致。
      if (
        attachments.length >= 5
        && !attachments.some((item) => item.id === attachment.id)
      ) {
        toast("输入框已有 5 个附件，请先移除一个再加入该文件");
        return;
      }
      setAttachmentSelection(attachment.id, indices);
      addExistingAttachment(attachment);
    } else {
      forgetSelection(attachment.id);
    }
  };

  /** 从已发送消息的阅读进度继续读取下一批：只提交该附件并让后端按历史已读选下一批。 */
  const continueAttachmentReading = (attachment: ChatAttachment) => {
    if (streaming) {
      toast("请等待当前回答完成");
      return;
    }
    void send("请继续读取下一批附件内容，并简要说明主要内容。", undefined, {
      attachments: [attachment], continueIds: [attachment.id],
    });
  };

  return (
    <div className="ws-app gc-app">
      <WorkspaceTopbar mode="chat" />
      <div className="gc-shell">
        {mobileSidebarOpen ? (
          <button
            type="button"
            className="gc-side-backdrop"
            aria-label="关闭对话历史"
            onClick={() => setMobileSidebarOpen(false)}
          />
        ) : null}

        <aside className={cn("gc-sidebar", mobileSidebarOpen && "open")} aria-label="对话历史">
          <div className="gc-side-inner">
            <div className="gc-side-head">
              <span className="gc-side-title">我的对话</span>
              <span className="gc-side-count" title="对话总数">{sessions.length}</span>
              <button
                type="button"
                className="gc-group-manage"
                title="管理分组"
                aria-label="管理分组"
                onClick={openGroupManager}
              >
                <Icon name="layers" />
              </button>
              <button
                type="button"
                className="gc-side-close"
                aria-label="关闭对话历史"
                title="关闭"
                onClick={() => setMobileSidebarOpen(false)}
              >
                <Icon name="x" />
              </button>
            </div>

            {batchMode ? (
              <div className="gc-batch-head">
                <span className="gc-batch-count">已选 <b>{selectedIds.size}</b> 项</span>
                <div className="gc-batch-links">
                  <button
                    type="button"
                    className="gc-batch-link"
                    disabled={visibleIds.length === 0 || batchBusy}
                    onClick={toggleSelectAll}
                  >
                    {allVisibleSelected ? "取消全选" : "全选当前列表"}
                  </button>
                  <button type="button" className="gc-batch-link" disabled={batchBusy} onClick={exitBatchMode}>
                    退出
                  </button>
                </div>
              </div>
            ) : (
              <button type="button" className="gc-new-chat" onClick={newChat}>
                <span className="gc-new-chat-left"><Icon name="plus" />新建对话</span>
              </button>
            )}

            <div className="gc-search">
              <Icon name="search" />
              <input
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="搜索对话"
                aria-label="搜索对话"
              />
              {query ? (
                <button
                  type="button"
                  className="gc-search-clear"
                  aria-label="清除搜索"
                  title="清除搜索"
                  onClick={() => setQuery("")}
                >
                  <Icon name="x" />
                </button>
              ) : null}
            </div>

            <div className="gc-history" ref={historyRef} aria-label="历史对话列表">
              {sessionsLoading ? (
                <div className="gc-history-empty" role="status">
                  <span className="gc-spinner" aria-hidden="true" />
                  <span>正在加载对话…</span>
                </div>
              ) : sessionsError && sessions.length === 0 ? (
                <div className="gc-history-empty">
                  <span className="gc-history-empty-icon"><Icon name="alert-triangle" /></span>
                  <b>历史加载失败</b>
                  <p>{sessionsError}</p>
                  <button
                    type="button"
                    className="gc-history-retry"
                    onClick={() => {
                      setSessionsLoading(true);
                      void loadSessions();
                    }}
                  >
                    <Icon name="refresh" />重新加载
                  </button>
                </div>
              ) : sections.length === 0 ? (
                <div className="gc-history-empty">
                  <span className="gc-history-empty-icon">
                    <Icon name={query.trim() ? "search" : "message"} />
                  </span>
                  <b>{query.trim() ? "未找到匹配的对话" : "还没有历史对话"}</b>
                  <p>
                    {query.trim()
                      ? "换个关键词，或清空搜索查看全部。"
                      : "点击上方「新建对话」，开始第一次提问。"}
                  </p>
                  {query.trim() ? (
                    <button type="button" className="gc-history-retry" onClick={() => setQuery("")}>
                      清空搜索
                    </button>
                  ) : null}
                </div>
              ) : (
                sections.map((section) => (
                  <section className="gc-h-section" key={section.key} aria-label={section.label}>
                    <div className="gc-h-label">
                      {section.icon ? <Icon name={section.icon} /> : null}
                      <span>{section.label}</span>
                      <span className="gc-h-count">{section.items.length}</span>
                    </div>
                    {section.items.map((session) => {
                      const title = formatSessionTitle(session);
                      const active = activeSessionId === session.id;
                      const editing = editingId === session.id;
                      const selected = selectedIds.has(session.id);
                      const menuTarget = menu?.sessionId === session.id;
                      const unreadCount = completedCounts[session.id] ?? 0;
                      // done 事件写入 completedCounts 后优先显示红色数字；加载动画只在未完成时显示。
                      const streamingSession = streaming
                        && activeStreamSessionRef.current === session.id
                        && unreadCount === 0;
                      const hasStatus = streamingSession || unreadCount > 0;
                      return (
                        <div
                          key={session.id}
                          role={batchMode ? "checkbox" : "button"}
                          tabIndex={0}
                          className={cn(
                            "gc-h-item",
                            active && "active",
                            menuTarget && "menu-target",
                            batchMode && "batch",
                            selected && "selected",
                            hasStatus && "has-status",
                          )}
                          aria-current={active ? "true" : undefined}
                          aria-checked={batchMode ? selected : undefined}
                          aria-label={title}
                          title={editing ? undefined : title}
                          onClick={() => handleHistoryItemClick(session, active)}
                          onKeyDown={(event) => {
                            // 仅处理历史项自身获得焦点时的键盘操作，输入框与更多按钮由各自处理。
                            if (event.target !== event.currentTarget) return;
                            if (event.key === "Enter" || event.key === " ") {
                              event.preventDefault();
                              handleHistoryItemClick(session, active);
                            }
                          }}
                        >
                          {batchMode ? (
                            <span className={cn("gc-h-check", selected && "on")} aria-hidden="true">
                              {selected ? <Icon name="check" /> : null}
                            </span>
                          ) : session.pinned_at && !editing ? (
                            <span className="gc-h-pin" title="已置顶"><Icon name="arrow-up" /></span>
                          ) : null}

                          {editing ? (
                            <input
                              className="gc-h-edit"
                              value={editingValue}
                              maxLength={MAX_TITLE_LENGTH}
                              autoFocus
                              aria-label="编辑对话名称"
                              placeholder="输入对话名称"
                              onChange={(event) => setEditingValue(event.target.value)}
                              onClick={(event) => event.stopPropagation()}
                              onKeyDown={(event) => handleRenameKeyDown(event, session)}
                              onBlur={cancelEditing}
                            />
                          ) : (
                            <>
                              <span className="gc-h-title">{title}</span>
                              {!batchMode && hasStatus ? (
                                <span className="gc-h-status">
                                  {streamingSession ? (
                                    <SessionActivityIndicator phase="streaming" />
                                  ) : (
                                    <SessionActivityIndicator phase="unread" count={unreadCount} />
                                  )}
                                </span>
                              ) : null}
                              {!batchMode ? (
                                <div className="gc-h-side">
                                  <span className="gc-h-time">
                                    {formatHistoryTime(session.last_active_at || session.created_at)}
                                  </span>
                                  <button
                                    type="button"
                                    className="gc-more"
                                    title="更多操作"
                                    aria-label={`更多操作：${title}`}
                                    aria-haspopup="menu"
                                    aria-expanded={menuTarget}
                                    onClick={(event) => openMenu(session, event)}
                                  >
                                    <Icon name="more" />
                                  </button>
                                </div>
                              ) : null}
                            </>
                          )}
                        </div>
                      );
                    })}
                  </section>
                ))
              )}
            </div>

            {batchMode ? (
              <div className="gc-batch-bar">
                <div className="gc-batch-row">
                  <div className="gc-batch-move-wrap" ref={batchMoveRef}>
                    <button
                      type="button"
                      className="gc-batch-btn"
                      aria-haspopup="menu"
                      aria-expanded={batchMoveOpen}
                      aria-label="批量移动到分组"
                      title="批量移动到分组"
                      disabled={selectedIds.size === 0 || batchBusy}
                      onClick={() => setBatchMoveOpen((prev) => !prev)}
                    >
                      <Icon name="layers" />移动到分组<Icon name="chevron-down" />
                    </button>
                    {batchMoveOpen ? (
                      <div className="gc-batch-menu" role="menu" aria-label="批量移动到分组">
                        <button type="button" role="menuitem" onClick={() => void handleBatchMove(null)}>
                          未分组
                        </button>
                        {groups.map((group) => (
                          <button
                            type="button"
                            role="menuitem"
                            key={group.id}
                            onClick={() => void handleBatchMove(group.id)}
                          >
                            {group.name}
                          </button>
                        ))}
                      </div>
                    ) : null}
                  </div>
                  <button
                    type="button"
                    className="gc-batch-btn danger"
                    aria-label="批量删除选中的对话"
                    title="批量删除"
                    disabled={selectedIds.size === 0 || batchBusy}
                    onClick={requestBatchDelete}
                  >
                    <Icon name="trash" />删除
                  </button>
                </div>
                <button
                  type="button"
                  className="gc-batch-btn gc-batch-cancel"
                  title="取消批量操作"
                  disabled={batchBusy}
                  onClick={exitBatchMode}
                >
                  取消
                </button>
              </div>
            ) : null}

            <div className="gc-side-bottom">
              <SidebarNotice />
              <SidebarUser />
            </div>
          </div>
        </aside>

              <main className={cn("gc-main", conversationFiles.length > 0 && "has-attachment-rail")}>
                <ChatSkyBackdrop />
                <section className="gc-chat-col">
            <div className="gc-thread-head">
              <button
                type="button"
                className="gc-side-toggle"
                aria-label="打开对话历史"
                aria-expanded={mobileSidebarOpen}
                title="对话历史"
                onClick={() => setMobileSidebarOpen(true)}
              >
                <Icon name="layers" />
              </button>
              <div className="gc-thread-heading">
                <div className="gc-thread-kicker">通用对话</div>
                <h1 className="gc-thread-title" title={threadTitle}>{threadTitle}</h1>
              </div>
              <span className="gc-thread-meta">{threadMeta}</span>
            </div>

            {hasConversation ? (
              <div className="gc-thread" ref={threadRef} onScroll={handleThreadScroll}>
                <div className="gc-messages">
                  {loadingMessages ? (
                    <div className="gc-thread-state" role="status">
                      <span className="gc-spinner" aria-hidden="true" />
                      <span>正在加载对话…</span>
                    </div>
                  ) : loadError ? (
                    <div className="gc-thread-state gc-thread-error" role="alert">
                      <span className="gc-thread-error-icon"><Icon name="alert-triangle" /></span>
                      <b>对话加载失败</b>
                      <p>{loadError}</p>
                      <Button
                        variant="soft"
                        size="sm"
                        onClick={() => {
                          if (current) void openSession(current, false);
                        }}
                      >
                        <Icon name="refresh" />重新加载
                      </Button>
                    </div>
                  ) : (
                    <>
                      {messages.map((message) => {
                        if (message.role === "user") {
                          return (
                            <div className="gc-msg gc-msg-user" key={message.id}>
                              <div className="gc-user-bubble">
                                <MessageAttachments
                                  attachments={message.attachments}
                                  attachmentContext={message.attachment_context}
                                  onOpenDocument={openRailAttachment}
                                  onContinue={continueAttachmentReading}
                                  busy={streaming}
                                />
                                {message.content}
                              </div>
                            </div>
                          );
                        }
                        // 与旧版保持一致：只有开启过深度思考且存在思考内容的消息才展示折叠块。
                        const showReasoning = Boolean(message.reasoning_content)
                          && message.params_snapshot?.enable_thinking !== false;
                        return (
                          <div className="gc-msg gc-msg-assistant" key={message.id}>
                            <span className="gc-ai-mark" aria-hidden="true"><Icon name="logo" logo /></span>
                            <div className="gc-ai-body">
                              {showReasoning && message.reasoning_content ? (
                                <ReasoningBlock text={message.reasoning_content} />
                              ) : null}
                              <div className="gc-md"><MarkdownText text={message.content} /></div>
                              {message.references && message.references.length > 0 ? (
                                <div className="gc-refs">
                                  <span className="gc-refs-label">参考来源</span>
                                  {message.references.map((ref) => {
                                    const label = `${ref.filename || "内部资料"}${ref.page_no ? ` · 第${ref.page_no}页` : ""}`;
                                    return (
                                      <span className="gc-ref-chip" key={ref.id} title={label}>
                                        <Icon name="file" />
                                        <span>{`[${ref.index ?? 1}] ${label}`}</span>
                                      </span>
                                    );
                                  })}
                                </div>
                              ) : null}
                              {message.is_compacted ? (
                                <span className="gc-compact-badge" title="该会话早期消息已压缩为摘要">已压缩</span>
                              ) : null}
                            </div>
                          </div>
                        );
                      })}

                      {hasStreamingContent ? (
                        <div className="gc-msg gc-msg-assistant">
                          <span className="gc-ai-mark" aria-hidden="true"><Icon name="logo" logo /></span>
                          <div className="gc-ai-body">
  {streamReasoning ? <ReasoningBlock text={streamReasoning} defaultOpen live /> : null}
                            {routeCategory ? (
                              <div className="gc-route-tag">
                                <Icon name="layers" />参考分类：{routeCategory}
                              </div>
                            ) : null}
                            {streamText ? (
                              <div className="gc-md"><MarkdownText text={streamText} /></div>
                            ) : null}
                            {streamRefs.length > 0 ? (
                              <div className="gc-refs">
                                <span className="gc-refs-label">参考来源</span>
                                {streamRefs.map((ref) => {
                                  const label = `${ref.filename || "内部资料"}${ref.page_no ? ` · 第${ref.page_no}页` : ""}`;
                                  return (
                                    <span className="gc-ref-chip" key={ref.id} title={label}>
                                      <Icon name="file" />
                                      <span>{`[${ref.index ?? 1}] ${label}`}</span>
                                    </span>
                                  );
                                })}
                              </div>
                            ) : null}
                          </div>
                        </div>
                      ) : null}

                      {viewStreaming && !hasStreamingContent ? (
                        <div className="gc-msg gc-msg-assistant">
                          <span className="gc-ai-mark" aria-hidden="true"><Icon name="logo" logo /></span>
                          <div className="gc-ai-body">
                            <div className="gc-typing" role="status" aria-label="正在生成回答">
                              <span /><span /><span />
                            </div>
                          </div>
                        </div>
                      ) : null}

                      {failed && !viewStreaming ? (
                        <div className="gc-msg gc-msg-assistant">
                          <span className="gc-ai-mark" aria-hidden="true"><Icon name="logo" logo /></span>
                          <div className="gc-ai-body">
                            <div className="gc-fail-box">
                              <p>刚才的问题没有回答成功。</p>
                              <Button variant="soft" size="sm" className="gc-retry-btn" onClick={retry}>
                                <Icon name="refresh" />重试刚才的问题
                              </Button>
                            </div>
                          </div>
                        </div>
                      ) : null}
                      <div ref={endRef} />
                    </>
                  )}
                </div>
              </div>
            ) : (
              <div className="gc-empty">
                <span className="gc-empty-mark"><Icon name="logo" logo /></span>
                <h2>有什么可以帮你？</h2>
                <p>直接输入问题，或粘贴内容、上传文件与图片开始。</p>
              </div>
            )}

            <div className="gc-composer-zone">
              <div className="gc-composer">
                <ChatAttachmentDraftList
                  items={attachments}
                  uploading={attachmentsUploading}
                  onRemove={(id) => { removeAttachment(id); forgetSelection(id); }}
                  selectionCounts={attachmentSelectionCounts}
                  onOpenDocument={openRailAttachment}
                />
                <textarea
                  ref={textareaRef}
                  value={draft}
                  rows={2}
                  placeholder="给翊鸣发送消息，可上传文件或图片；Shift + Enter 换行"
                  aria-label="输入消息"
                  onChange={(event) => setDraft(event.target.value)}
                  onKeyDown={handleComposerKeyDown}
                  onPaste={handleComposerPaste}
                />
                <div className="gc-composer-tools gc-tools">
                  <ChatAttachmentUploadButton
                    uploading={attachmentsUploading}
                    disabled={loadingMessages}
                    onFiles={addAttachmentFiles}
                  />
                  <Select
                    className="gc-model-select"
                    value={modelId}
                    onChange={setModelId}
                    placeholder={modelPlaceholder}
                    ariaLabel="选择对话模型"
                    disabled={selectable.length === 0}
                    options={selectable.map((model) => ({
                      value: model.id,
                      label: model.display_name || model.model_name,
                    }))}
                  />
                  <button
                    type="button"
                    className={cn("gc-tool-pill", thinking && "on")}
                    disabled={!activeModel?.supports_thinking}
                    aria-pressed={thinking}
                    title={activeModel?.supports_thinking ? "开启后模型会先输出思考过程" : "当前模型不支持深度思考"}
                    onClick={() => setThinking((prev) => !prev)}
                  >
                    <Icon name="sparkles" />深度思考
                  </button>
                  {thinkingHint ? <span className="gc-tool-hint">{thinkingHint}</span> : null}
                  <span className="gc-tool-grow" />
                  {viewStreaming ? (
                    <button
                      type="button"
                      className="gc-stop-btn"
                      aria-label="停止生成"
                      title="停止生成"
                      onClick={handleStop}
                    >
                      <Icon name="x" />停止
                    </button>
                  ) : otherStreaming ? (
                    <>
                      <span className="gc-tool-hint" title="另一会话正在生成回复">另一会话生成中…</span>
                      <button
                        type="button"
                        className="gc-stop-btn"
                        aria-label="停止后台生成"
                        title="停止后台生成"
                        onClick={handleStop}
                      >
                        <Icon name="x" />停止
                      </button>
                    </>
                  ) : (
                    <button
                      type="button"
                      className="gc-send-btn"
                      aria-label="发送"
                      title="发送"
                      disabled={(!draft.trim() && attachments.length === 0) || loadingMessages || attachmentsUploading}
                      onClick={() => void send()}
                    >
                      <Icon name="arrow-up" />
                    </button>
                  )}
                </div>
              </div>
              <div className="gc-composer-foot">
                <span>Enter 发送 · Shift + Enter 换行</span>
                <span>内容由本地模型生成，重要信息请核对。</span>
              </div>
            </div>
          </section>
          {conversationFiles.length > 0 ? (
            <ConversationAttachmentRail
              files={conversationFiles}
              activeAttachment={browserAttachment}
              selections={attachmentSelections}
              collapsed={attachmentRailCollapsed}
              onToggleCollapsed={() => setAttachmentRailCollapsed((value) => !value)}
              onOpenFile={openRailAttachment}
              onCloseFile={closeAttachmentDocument}
              onApply={applyAttachmentDocumentSelection}
            />
          ) : null}
        </main>
      </div>

      {menu && menuSession ? createPortal(
        <div ref={menuRef} className="gc-menu-layer" style={{ left: menu.left, top: menu.top }}>
          <div
            className="gc-menu"
            role="menu"
            aria-label="历史对话操作"
            style={{ maxHeight: menu.maxHeight }}
          >
            <div className="gc-menu-title" title={menuTitle}>{menuTitle}</div>
            <button
              type="button"
              role="menuitem"
              className="gc-menu-item"
              onClick={() => enterBatchMode()}
            >
              <Icon name="check" />批量操作
            </button>
            <button
              type="button"
              role="menuitem"
              className="gc-menu-item"
              onClick={() => {
                closeMenu();
                void togglePin(menuSession);
              }}
            >
              <Icon name="arrow-up" />{menuSession.pinned_at ? "取消置顶" : "置顶"}
            </button>
            <button
              type="button"
              role="menuitem"
              className="gc-menu-item"
              onClick={() => startEditing(menuSession)}
            >
              <Icon name="edit" />编辑名称
            </button>
            {/* 悬停/点击都展开子菜单；点击已展开的项不会收起，关闭交给外部点击或 Esc。 */}
            <button
              type="button"
              role="menuitem"
              className={cn("gc-menu-item has-sub", moveOpen && "open")}
              aria-haspopup="menu"
              aria-expanded={moveOpen}
              onClick={() => setMoveOpen(true)}
              onMouseEnter={() => setMoveOpen(true)}
            >
              <Icon name="layers" />移动到分组
              <span className="gc-menu-chevron"><Icon name="chevron-right" /></span>
            </button>
            <button
              type="button"
              role="menuitem"
              className="gc-menu-item"
              onClick={() => void forkSession(menuSession)}
            >
              <Icon name="message" />在新对话中继续
            </button>
            <div className="gc-menu-item disabled" role="menuitem" aria-disabled="true">
              <Icon name="share" />分享<span className="gc-soon">即将开放</span>
            </div>
            <div className="gc-menu-sep" />
            <button
              type="button"
              role="menuitem"
              className="gc-menu-item danger"
              onClick={() => requestDelete(menuSession)}
            >
              <Icon name="trash" />删除
            </button>
          </div>

          {moveOpen ? (
            <div
              className="gc-submenu"
              role="menu"
              aria-label="移动到分组"
              style={{ maxHeight: menu.maxHeight }}
            >
              <div className="gc-submenu-title">移动到分组</div>
              <button
                type="button"
                role="menuitemradio"
                aria-checked={!menuSession.group_id}
                className={cn("gc-submenu-item", !menuSession.group_id && "selected")}
                onClick={() => {
                  closeMenu();
                  void moveSessionToGroup(menuSession, null);
                }}
              >
                <Icon name="layers" /><span className="gc-submenu-name">未分组</span>
                {!menuSession.group_id ? <Icon name="check" className="gc-submenu-check" /> : null}
              </button>
              {groups.map((group) => {
                const isCurrent = menuSession.group_id === group.id;
                return (
                  <button
                    type="button"
                    role="menuitemradio"
                    aria-checked={isCurrent}
                    key={group.id}
                    className={cn("gc-submenu-item", isCurrent && "selected")}
                    onClick={() => {
                      closeMenu();
                      void moveSessionToGroup(menuSession, group.id);
                    }}
                  >
                    <Icon name="layers" /><span className="gc-submenu-name">{group.name}</span>
                    {isCurrent ? <Icon name="check" className="gc-submenu-check" /> : null}
                  </button>
                );
              })}
              <div className="gc-submenu-sep" />
              {newGroupOpen ? (
                <div className="gc-submenu-form">
                  <input
                    className="gc-submenu-input"
                    value={newGroupName}
                    maxLength={MAX_GROUP_NAME_LENGTH}
                    autoFocus
                    placeholder="新分组名称"
                    aria-label="新分组名称"
                    disabled={groupCreating}
                    onChange={(event) => setNewGroupName(event.target.value)}
                    onKeyDown={handleNewGroupKeyDown}
                  />
                  <button
                    type="button"
                    className="gc-submenu-ok"
                    disabled={groupCreating || !newGroupName.trim()}
                    onClick={() => void submitNewGroup()}
                  >
                    {groupCreating ? "…" : "确定"}
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  className="gc-submenu-item gc-submenu-new-btn"
                  onClick={() => {
                    setNewGroupOpen(true);
                    setNewGroupName("");
                  }}
                >
                  <Icon name="plus" />新建分组…
                </button>
              )}
            </div>
          ) : null}
        </div>,
        document.body,
      ) : null}

      {confirmState ? (
        <ConfirmDialog
          title={confirmTitle}
          description={confirmDescription}
          target={confirmTarget}
          confirmLabel={confirmLabel}
          busy={confirmBusy}
          onCancel={() => {
            if (!confirmBusy) setConfirmState(null);
          }}
          onConfirm={() => void confirmDelete()}
        />
      ) : null}

      {groupManagerOpen ? createPortal(
        <div
          className="gc-dialog-backdrop"
          onClick={(event) => {
            if (event.target === event.currentTarget) closeGroupManager();
          }}
        >
          <div
            className="gc-dialog gc-group-manager"
            role="dialog"
            aria-modal="true"
            aria-labelledby="gc-group-manager-title"
          >
            <div className="gc-group-manager-head">
              <h3 id="gc-group-manager-title">管理分组</h3>
              <button
                type="button"
                className="gc-group-close"
                aria-label="关闭分组管理"
                title="关闭"
                disabled={groupBusy}
                onClick={closeGroupManager}
              >
                <Icon name="x" />
              </button>
            </div>
            <p>删除分组后，组内会话会移到未分组，不会删除会话。</p>
            {groups.length === 0 ? (
              <div className="gc-group-empty">
                还没有分组。可以在会话菜单的「移动到分组」中新建。
              </div>
            ) : (
              <div className="gc-group-list">
                {groups.map((group) => {
                  const editing = groupEditingId === group.id;
                  const pendingDelete = groupDeleteTarget?.id === group.id;
                  return (
                    <div
                      className={cn("gc-group-row", pendingDelete && "confirming")}
                      key={group.id}
                    >
                      {editing ? (
                        <>
                          <input
                            className="gc-group-rename-input"
                            value={groupEditValue}
                            maxLength={MAX_GROUP_NAME_LENGTH}
                            autoFocus
                            aria-label={`重命名分组：${group.name}`}
                            disabled={groupBusy}
                            onChange={(event) => setGroupEditValue(event.target.value)}
                            onKeyDown={(event) => {
                              if (event.key === "Enter") {
                                event.preventDefault();
                                void saveGroupRename(group);
                              } else if (event.key === "Escape") {
                                setGroupEditingId(null);
                              }
                            }}
                          />
                          <button
                            type="button"
                            className="gc-btn gc-btn-ghost"
                            disabled={groupBusy}
                            onClick={() => setGroupEditingId(null)}
                          >
                            取消
                          </button>
                          <button
                            type="button"
                            className="gc-btn gc-btn-primary"
                            disabled={groupBusy || !groupEditValue.trim()}
                            onClick={() => void saveGroupRename(group)}
                          >
                            {groupBusy ? "保存中…" : "保存"}
                          </button>
                        </>
                      ) : (
                        <>
                          <span className="gc-group-name" title={group.name}>{group.name}</span>
                          <span className="gc-group-count">{group.session_count ?? 0} 个会话</span>
                          <button
                            type="button"
                            className="gc-btn gc-btn-ghost"
                            disabled={groupBusy}
                            onClick={() => startGroupRename(group)}
                          >
                            重命名
                          </button>
                          <button
                            type="button"
                            className="gc-btn gc-btn-ghost gc-group-delete-btn"
                            disabled={groupBusy}
                            onClick={() => {
                              setGroupEditingId(null);
                              setGroupDeleteTarget(group);
                            }}
                          >
                            删除
                          </button>
                        </>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
            {groupDeleteTarget ? (
              <div className="gc-group-delete-confirm" role="alertdialog" aria-label="确认删除分组">
                <p>
                  确定删除分组「{groupDeleteTarget.name}」吗？
                  <b>{groupDeleteTarget.session_count ?? 0}</b> 个会话会移到未分组。
                </p>
                <div className="gc-dialog-actions">
                  <button
                    type="button"
                    className="gc-btn gc-btn-ghost"
                    disabled={groupBusy}
                    onClick={() => setGroupDeleteTarget(null)}
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    className="gc-btn gc-btn-danger"
                    disabled={groupBusy}
                    onClick={() => void confirmGroupDelete()}
                  >
                    {groupBusy ? "删除中…" : "确认删除"}
                  </button>
                </div>
              </div>
            ) : null}
          </div>
        </div>,
        document.body,
      ) : null}
    </div>
  );
}
