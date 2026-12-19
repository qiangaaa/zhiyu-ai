import {
  type ChangeEvent,
  type ClipboardEvent as ReactClipboardEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useNavigate, useParams } from "react-router-dom";
import { MarkdownText } from "@/components/common/MarkdownText";
import { AttachmentDocumentDialog } from "@/components/chat/AttachmentReader";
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
import { SessionActivityIndicator } from "@/components/layout/SessionActivityIndicator";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { useSSE } from "@/hooks/useSSE";
import { assistantApi, kbApi, modelApi, sessionApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import type {
  AiModel,
  Assistant,
  ChatAttachment,
  ChatMessage,
  ChatSession,
  KnowledgeBase,
  MessageReferenceItem,
  SseEvent,
} from "@/types";
import "./app-chat.css";

const DAY_MS = 24 * 60 * 60 * 1000;
/** 悬浮菜单尺寸（与 app-chat.css 中 .ac-menu 一致），用于计算展开坐标，避免被视口裁切。 */
const MENU_WIDTH = 136;
const MENU_HEIGHT = 84;

type SessionGroupKey = "today" | "yesterday" | "earlier";

interface SessionGroup {
  key: SessionGroupKey;
  label: string;
  items: ChatSession[];
}

interface MenuState {
  session: ChatSession;
  top: number;
  left: number;
}

/** 取某个时间所在自然日的零点，用于按“今天/昨天/更早”判断。 */
function startOfDay(date: Date): Date {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate());
}

/** 会话活跃时间；个别历史数据缺 last_active_at 时回退到创建时间。 */
function sessionTime(session: ChatSession): string {
  return session.last_active_at || session.created_at;
}

/** 会话时间戳（毫秒）；无法解析时返回 0，保证排序与分组不产生 NaN。 */
function sessionTimestamp(session: ChatSession): number {
  const value = Date.parse(sessionTime(session));
  return Number.isNaN(value) ? 0 : value;
}

/** 按最近活跃时间倒序复制会话列表，不直接改动接口返回数组。 */
function sortSessions(sessions: ChatSession[]): ChatSession[] {
  return [...sessions].sort((a, b) => sessionTimestamp(b) - sessionTimestamp(a));
}

/** 会话距离“今天”的自然日差：今天为 0、昨天为 1，更早为正数；未来时间按今天处理。 */
function dayDiff(date: Date, now: Date): number {
  return Math.max(0, Math.round((startOfDay(now).getTime() - startOfDay(date).getTime()) / DAY_MS));
}

/** 历史列表里的短时间：今天/昨天显示时刻，更早显示日期；非法时间返回空串。 */
function formatSessionTime(value: string, now: Date = new Date()): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const diff = dayDiff(date, now);
  const hours = String(date.getHours()).padStart(2, "0");
  const minutes = String(date.getMinutes()).padStart(2, "0");
  if (diff === 0) return `今天 ${hours}:${minutes}`;
  if (diff === 1) return `昨天 ${hours}:${minutes}`;
  if (date.getFullYear() === now.getFullYear()) return `${date.getMonth() + 1}月${date.getDate()}日`;
  return `${date.getFullYear()}/${date.getMonth() + 1}/${date.getDate()}`;
}

/** 把已排序的会话按最近活跃分为今天/昨天/更早三组；只返回非空分组，顺序固定。 */
function groupSessions(sessions: ChatSession[], now: Date = new Date()): SessionGroup[] {
  const groups: SessionGroup[] = [
    { key: "today", label: "今天", items: [] },
    { key: "yesterday", label: "昨天", items: [] },
    { key: "earlier", label: "更早", items: [] },
  ];
  for (const session of sessions) {
    const time = Date.parse(sessionTime(session));
    if (Number.isNaN(time)) {
      groups[2].items.push(session);
      continue;
    }
    const diff = dayDiff(new Date(time), now);
    if (diff === 0) groups[0].items.push(session);
    else if (diff === 1) groups[1].items.push(session);
    else groups[2].items.push(session);
  }
  return groups.filter((group) => group.items.length > 0);
}

/** 模型摘要：优先用模型展示名，找不到时退化模型 ID；未绑定模型时显示“默认模型”。 */
function modelLabel(assistant: Assistant | null, modelNames: Record<string, string>): string {
  const modelId = assistant?.model_id?.trim();
  if (!modelId) return "默认模型";
  return modelNames[modelId] ?? modelId;
}

/** 把应用绑定的知识库 ID 映射为名称；已不存在的知识库用占位文案代替。 */
function resolveKbNames(assistant: Assistant | null, kbNames: Record<string, string>): string[] {
  return (assistant?.kb_ids ?? []).map((kbId) => kbNames[kbId] ?? "已删除知识库");
}

/** 引用来源标签：流式与落库消息共用，按 [序号] 文件名 · 第 N 页 展示；缺省/空数组时不渲染。 */
function SourceChips({ references }: { references?: MessageReferenceItem[] | null }) {
  if (!references || references.length === 0) return null;
  return (
    <div className="ac-refs">
      <span className="ac-refs-label">参考来源</span>
      {references.map((ref, index) => (
        <span
          className="ac-ref"
          key={`${ref.id || "ref"}-${index}`}
          title={`${ref.filename || "内部资料"}${ref.page_no ? ` · 第 ${ref.page_no} 页` : ""}${ref.snippet ? `\n${ref.snippet}` : ""}`}
        >
          <span className="ac-ref-no">[{ref.index ?? index + 1}]</span>
          <Icon name="file" size="sm" />
          <span className="ac-ref-name">{ref.filename || "内部资料"}</span>
          {ref.page_no ? <span className="ac-ref-page">· 第 {ref.page_no} 页</span> : null}
        </span>
      ))}
    </div>
  );
}

/** 思考过程折叠块：默认收起；流式生成时默认展开并跟随最新内容更新。 */
function ReasoningBlock({ text, defaultOpen = false, live = false }: { text: string; defaultOpen?: boolean; live?: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  const bodyRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!live || !open) return;
    const body = bodyRef.current;
    if (body) body.scrollTop = body.scrollHeight;
  }, [live, open, text]);
  return (
    <div className={cn("ac-reasoning", open && "open")}>
      <button
        type="button"
        className="ac-reasoning-toggle"
        aria-expanded={open}
        onClick={() => setOpen((previous) => !previous)}
      >
        <Icon name="sparkles" size="sm" />
        <span>{live ? "正在思考…" : "思考过程"}</span>
        <Icon name="chevron-right" className="ac-rev-chev" />
      </button>
      {open ? <div className="ac-reasoning-body" ref={bodyRef}>{text}</div> : null}
    </div>
  );
}

/**
 * 应用对话页：在 WorkshopShell 主区内渲染「应用历史列（深色玻璃）+ 对话面板（浅色）」。
 * 仅使用已有的 assistantApi / sessionApi / kbApi：支持新建/打开/改名/删除会话、流式、引用、停止与失败重试；
 * 不提供置顶/分组/批量/fork 等通用对话专属能力。
 */
export function AppChatPage() {
  const { id } = useParams<{ id: string }>();
  const appId = id ?? "";
  const navigate = useNavigate();
  const toast = useToast();
  const { start, abort, streaming } = useSSE();
  const {
    items: attachments,
    uploading: attachmentsUploading,
    addFiles: addAttachmentFiles,
    addExisting: addExistingAttachment,
    remove: removeAttachment,
    clear: clearAttachments,
    discard: discardAttachments,
  } = useChatAttachmentDraft();
  const {
    selections: attachmentSelections,
    setSelection: setAttachmentSelection,
  forgetSelection,
    remapSelections: remapAttachmentSelections,
    clearSelections: clearAttachmentSelections,
    browserAttachment,
    openDocument: openAttachmentDocument,
    closeDocument: closeAttachmentDocument,
  } = useAttachmentReader();
  const attachmentSelectionCounts = useMemo(
    () => Object.fromEntries(Object.entries(attachmentSelections).map(([id, indices]) => [id, indices.length])),
    [attachmentSelections],
  );

  const threadRef = useRef<HTMLDivElement>(null);
  const renameInputRef = useRef<HTMLInputElement>(null);
  // B3：只在用户已接近底部时自动贴底，向上查看历史时不被新消息拉回。
  const stickRef = useRef(true);
  // 流式内容/引用累积放 ref，避免 onEvent 闭包拿到旧 state 导致内容丢失。
  const textRef = useRef("");
  // 流式思考过程同样放 ref，避免闭包读到旧值。
  const reasoningRef = useRef("");
  const refsRef = useRef<MessageReferenceItem[]>([]);
  // 当前流归属的会话；停止/删除会话后据此丢弃迟到事件，切换会话时保留后台流。
  const streamSessionRef = useRef<string | null>(null);
  /** 当前正在查看的会话；后台流事件只在该会话可见时更新界面状态。 */
  const visibleSessionIdRef = useRef<string | null>(null);
  /** 按会话保存失败状态，切回后台流所属会话时恢复重试入口。 */
  const failedRef = useRef<Record<string, string>>({});
  /** 按会话保存失败时的附件，重试同一问题时继续使用这些附件。 */
  const failedAttachmentsRef = useRef<Record<string, ChatAttachment[]>>({});
  /** 按会话保存失败时的手动选片/继续读取选项，切回会话后重试不丢范围。 */
  const failedTurnOptionsRef = useRef<Record<string, AttachmentTurnOptions>>({});
  // 消息请求序号；快速切换会话时只接受最后一次响应。
  const messagesReqRef = useRef(0);
  // 初始加载序号；路由切换或重复加载时丢弃过期响应。
  const loadTokenRef = useRef(0);
  // 防止“新对话”被连续点击时重复创建。
  const creatingRef = useRef(false);

  const [assistant, setAssistant] = useState<Assistant | null>(null);
  const [kbNames, setKbNames] = useState<Record<string, string>>({});
  /** 模型 ID 到展示名的映射；模型接口失败时退回显示模型 ID。 */
  const [modelNames, setModelNames] = useState<Record<string, string>>({});
  /** 模型列表：用于判断当前应用绑定的模型是否支持深度思考。 */
  const [models, setModels] = useState<AiModel[]>([]);
  /** 深度思考开关：默认沿用应用配置/模型默认，用户本次对话可覆盖。 */
  const [thinking, setThinking] = useState(false);
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [current, setCurrent] = useState<ChatSession | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [draft, setDraft] = useState("");
  const [search, setSearch] = useState("");
  const [streamText, setStreamText] = useState("");
  const [streamReasoning, setStreamReasoning] = useState("");
  const [streamRefs, setStreamRefs] = useState<MessageReferenceItem[]>([]);
  // 失败后保留刚才的问题，供「重试刚才的问题」重发（docs/12 §D8、C4）。
  const [failed, setFailed] = useState<string | null>(null);
  /** 每个应用会话已生成完成、但尚未查看的回复数量；用于历史列红色数字。 */
  const [completedCounts, setCompletedCounts] = useState<Record<string, number>>({});
  const [loading, setLoading] = useState(true);
  // 切换/打开会话时单独标记消息加载中，避免先闪一下空态再出现消息。
  const [loadingMessages, setLoadingMessages] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [publishing, setPublishing] = useState(false);
  // 窄屏下历史列收为抽屉时的开关。
  const [historyOpen, setHistoryOpen] = useState(false);
  const [menu, setMenu] = useState<MenuState | null>(null);
  const [renameTarget, setRenameTarget] = useState<ChatSession | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [renameError, setRenameError] = useState("");
  const [renaming, setRenaming] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<ChatSession | null>(null);
  const [deleting, setDeleting] = useState(false);

  const isPublished = assistant?.status === "published";
  const isDraft = assistant !== null && !isPublished;
  const appName = assistant?.name || "应用对话";
  const modelName = modelLabel(assistant, modelNames);
  const kbList = resolveKbNames(assistant, kbNames);
  const kbSummary = kbList.length > 0 ? kbList.join("、") : "未绑定";
  const headerMeta = !assistant
    ? loadError
      ? "应用信息加载失败"
      : "正在加载应用信息…"
    : `模型：${modelName} · 知识库：${kbSummary}`;
  const sideMeta = !assistant
    ? loadError
      ? "应用信息不可用"
      : "正在加载应用…"
    : `${modelName} · ${kbList.length > 0 ? kbSummary : "未绑定知识库"}`;
  let composerPlaceholder = "给应用发送消息，可上传文件或图片…";
  let composerHint = "由应用配置驱动 · 模型与知识库由应用决定";
  if (loadError) {
    composerPlaceholder = "应用信息加载失败，暂时无法发送消息";
    composerHint = "请重试加载或返回工作室";
  } else if (isDraft) {
    composerPlaceholder = "应用发布后才能发送消息";
    composerHint = "应用发布后才能发送消息";
  } else if (!assistant) {
    composerPlaceholder = "正在加载应用…";
    composerHint = "正在加载应用配置…";
  }

  /** 应用绑定的模型；用于展示名与深度思考能力判断。 */
  const activeModel = useMemo(
    () => models.find((model) => model.id === assistant?.model_id) ?? null,
    [models, assistant?.model_id],
  );
  const thinkingSupported = Boolean(activeModel?.supports_thinking);
  // 深度思考不可用时给出明确原因；可用时不额外占位，沿用原有配置说明。
  const thinkingHint = !assistant
    ? ""
    : !assistant.model_id
      ? "应用未绑定模型"
      : !activeModel
        ? "模型信息不可用"
        : !thinkingSupported
          ? "当前模型不支持深度思考"
          : "";
  const composerStatusHint = loadError || isDraft || !assistant ? composerHint : (thinkingHint || composerHint);
  const activeSessionId = current?.id ?? null;
  // 切换会话时后台流归属不变；只有当前可见会话恰好是流所属会话才展示流式内容。
  const viewStreaming = streaming && streamSessionRef.current === activeSessionId;
  const otherStreaming = streaming
    && streamSessionRef.current !== null
    && streamSessionRef.current !== activeSessionId;

  // 模型切换/加载后若当前模型不支持思考，自动关闭开关，避免发送必失败请求。
  useEffect(() => {
    if (thinking && !thinkingSupported) setThinking(false);
  }, [thinking, thinkingSupported]);

  /** 历史会话先按标题搜索（前端过滤），再按最近活跃时间分组。 */
  const groupedSessions = useMemo(() => {
    const keyword = search.trim().toLowerCase();
    const visible = keyword
      ? sessions.filter((session) => (session.title || "新对话").toLowerCase().includes(keyword))
      : sessions;
    return groupSessions(visible);
  }, [sessions, search]);

  /** 清空流式临时态并断开请求；默认全清（切应用），删除会话时可只清指定会话记录。 */
  const resetStream = useCallback((clearFailedRecords = true, clearVisibleFailure = clearFailedRecords) => {
    streamSessionRef.current = null;
    abort();
    textRef.current = "";
    reasoningRef.current = "";
    refsRef.current = [];
    if (clearFailedRecords) {
      failedRef.current = {};
      failedAttachmentsRef.current = {};
      failedTurnOptionsRef.current = {};
    }
    setStreamText("");
    setStreamReasoning("");
    setStreamRefs([]);
    if (clearVisibleFailure) setFailed(null);
    setLoadingMessages(false);
  }, [abort]);

  /** 切换会话时只恢复/清空可见的流式状态，后台流的 ref 缓冲保持不动。 */
  const restoreVisibleStream = useCallback((sessionId: string | null) => {
    // 失败记录与流归属解耦：即使错误后的 finally 已清空 streamSessionRef，
    // 切回失败会话也应恢复重试气泡，而不是走 else 分支清成 null。
    setFailed(sessionId ? failedRef.current[sessionId] ?? null : null);
    if (sessionId && streamSessionRef.current === sessionId) {
      setStreamText(textRef.current);
      setStreamReasoning(reasoningRef.current);
      setStreamRefs(refsRef.current);
      return;
    }
    setStreamText("");
    setStreamReasoning("");
    setStreamRefs([]);
    if (!sessionId) setFailed(null);
  }, []);

  /** 应用对话流结束时累加该会话未查看完成数，立即替换历史列加载动画。 */
  const markSessionCompleted = useCallback((sessionId: string) => {
    setCompletedCounts((previous) => ({
      ...previous,
      [sessionId]: (previous[sessionId] ?? 0) + 1,
    }));
  }, []);

  /** 用户打开该应用会话时清除红色完成数字。 */
  const clearSessionCompleted = useCallback((sessionId: string) => {
    setCompletedCounts((previous) => {
      if (!previous[sessionId]) return previous;
      const next = { ...previous };
      delete next[sessionId];
      return next;
    });
  }, []);

  /** 拉取并刷新会话列表：同步当前会话的标题/活跃时间，若已不存在则清空选中。 */
  const refreshSessions = useCallback(async (requestId?: number): Promise<ChatSession[] | null> => {
    if (!appId) return null;
    const appLoadToken = loadTokenRef.current;
    try {
      const list = sortSessions(await sessionApi.list(appId));
      // X7：先校验所属应用加载 token / 本轮创建请求序号，再写 state；
      // 避免旧应用/旧创建请求迟到的列表覆盖当前会话。
      if (loadTokenRef.current !== appLoadToken) return null;
      if (requestId !== undefined && messagesReqRef.current !== requestId) return null;
      setSessions(list);
      setCurrent((prev) => (prev ? list.find((item) => item.id === prev.id) ?? null : prev));
      return list;
    } catch (error) {
      toast(error instanceof Error ? error.message : "刷新历史会话失败");
      return null;
    }
  }, [appId, toast]);

  /** 加载指定会话的消息；只接受最后一次请求的响应，避免快速切换时旧响应覆盖新会话。 */
  const loadMessages = useCallback(async (sessionId: string) => {
    const seq = ++messagesReqRef.current;
    setLoadingMessages(true);
    try {
      const list = await sessionApi.messages(sessionId);
      if (seq === messagesReqRef.current) setMessages(list);
    } catch (error) {
      if (seq === messagesReqRef.current) {
        toast(error instanceof Error ? error.message : "加载消息失败");
      }
    } finally {
      if (seq === messagesReqRef.current) setLoadingMessages(false);
    }
  }, [toast]);

  /** 首次进入/重试时加载应用、知识库映射、会话列表，并默认打开最近活跃的会话。 */
  const loadInitial = useCallback(async () => {
    if (!appId) {
      setLoading(false);
      setLoadError("缺少应用 ID，无法加载对话");
      return;
    }
    const token = ++loadTokenRef.current;
    messagesReqRef.current += 1;
    resetStream();
    setLoading(true);
    setLoadError(null);
    setAssistant(null);
    setKbNames({});
    setModelNames({});
    setModels([]);
    setThinking(false);
    setSessions([]);
    setCurrent(null);
    setMessages([]);
    setDraft("");
    discardAttachments();
    // Y12：切应用时重置旧应用的手动选片状态，避免附件 ID 跨应用串用。
    clearAttachmentSelections();
    // v1.3 建议：切应用同时关闭旧应用的文件详情/阅读范围弹窗，避免残留旧附件状态。
    closeAttachmentDocument();
    setSearch("");
    setMenu(null);
    setRenameTarget(null);
    setDeleteTarget(null);
    setHistoryOpen(false);
    stickRef.current = true;
    try {
      const [app, kbs, list, models] = await Promise.all([
        assistantApi.get(appId),
        kbApi.list().catch(() => [] as KnowledgeBase[]),
        sessionApi.list(appId).catch((error: unknown) => {
          if (token === loadTokenRef.current) {
            toast(error instanceof Error ? error.message : "加载历史会话失败");
          }
          return [] as ChatSession[];
        }),
        modelApi.models("LLM").catch(() => [] as AiModel[]),
      ]);
      if (token !== loadTokenRef.current) return;
      const sorted = sortSessions(list);
      // 默认打开最近活跃会话；没有历史会话时保留空态。
      let firstMessages: ChatMessage[] = [];
      if (sorted.length > 0) {
        try {
          firstMessages = await sessionApi.messages(sorted[0].id);
        } catch (error) {
          if (token !== loadTokenRef.current) return;
          toast(error instanceof Error ? error.message : "加载消息失败");
        }
      }
      if (token !== loadTokenRef.current) return;
      const selectedModel = models.find((model) => model.id === app.model_id) ?? null;
      const configThinking = app.config?.model_params?.enable_thinking;
      const modelThinking = selectedModel?.params?.enable_thinking;
      // 默认沿用应用配置；应用未显式配置时，沿用模型默认层是否开启思考；都没有则关闭。
      const initialThinking = typeof configThinking === "boolean"
        ? configThinking
        : typeof modelThinking === "boolean"
          ? modelThinking
          : false;
      setAssistant(app);
      setKbNames(Object.fromEntries(kbs.map((kb) => [kb.id, kb.name])));
      setModelNames(Object.fromEntries(models.map((model) => [model.id, model.display_name || model.model_name])));
      setModels(models);
      setThinking(initialThinking);
      setSessions(sorted);
      visibleSessionIdRef.current = sorted[0]?.id ?? null;
      setCurrent(sorted[0] ?? null);
      setMessages(firstMessages);
    } catch (error) {
      if (token !== loadTokenRef.current) return;
      setLoadError(error instanceof Error ? error.message : "加载应用失败");
    } finally {
      if (token === loadTokenRef.current) setLoading(false);
    }
  }, [appId, clearAttachmentSelections, closeAttachmentDocument, discardAttachments, resetStream, toast]);

  /** 打开历史会话：保留后台流，只切换可见流式状态并加载该会话消息。 */
  const openSession = async (session: ChatSession) => {
    messagesReqRef.current += 1;
    visibleSessionIdRef.current = session.id;
    clearSessionCompleted(session.id);
    restoreVisibleStream(session.id);
    // 打开会话时收起最左侧工作空间侧栏，让当前应用会话铺满可用宽度。
    window.dispatchEvent(new Event("zhiyu:collapse-workshop-sidebar"));
    setCurrent(session);
    setMessages([]);
    setHistoryOpen(false);
    setMenu(null);
    stickRef.current = true;
    await loadMessages(session.id);
    // 复审建议：loadMessages 会再次递增序号；只有仍是本次会话且未被后续打开操作取代时刷新。
    if (visibleSessionIdRef.current === session.id) void refreshSessions(messagesReqRef.current);
  };

  /** 新建应用会话（仅已发布可用）：创建成功后清空消息、选中新会话并刷新历史列。 */
  const newSession = async (): Promise<ChatSession | null> => {
    if (!appId) return null;
    if (!isPublished) {
      toast("应用尚未发布，发布后才能新建对话");
      return null;
    }
    if (creatingRef.current) return null;
    creatingRef.current = true;
    setCreating(true);
    try {
      // S12：创建与刷新列表两个 await 期间可能被 openSession/切应用/删除抢先，
      // 用同一个消息请求序号做归属校验，过期创建结果不得覆盖当前会话。
      const requestId = ++messagesReqRef.current;
      const session = await sessionApi.create(appId);
      if (messagesReqRef.current !== requestId) {
        // 用户已切走：尽力回收刚创建的空会话，避免服务端孤儿。
        void sessionApi.remove(session.id).catch(() => undefined);
        return null;
      }
      visibleSessionIdRef.current = session.id;
      clearSessionCompleted(session.id);
      restoreVisibleStream(session.id);
      // 新建/进入会话同样收拢最左侧栏。
      window.dispatchEvent(new Event("zhiyu:collapse-workshop-sidebar"));
      setMessages([]);
      setCurrent(session);
      setHistoryOpen(false);
      setMenu(null);
      stickRef.current = true;
      // 刷新列表让新会话立刻出现在历史列；接口失败时退化为本地插入，保证当前会话可见。
      const list = await refreshSessions(requestId);
      if (messagesReqRef.current !== requestId) {
        void sessionApi.remove(session.id).catch(() => undefined);
        return null;
      }
      const fresh = list?.find((item) => item.id === session.id) ?? session;
      setCurrent(fresh);
      if (!list || !list.some((item) => item.id === fresh.id)) {
        setSessions((prev) => sortSessions([fresh, ...prev.filter((item) => item.id !== fresh.id)]));
      }
      return fresh;
    } catch (error) {
      toast(error instanceof Error ? error.message : "创建会话失败");
      return null;
    } finally {
      creatingRef.current = false;
      setCreating(false);
    }
  };

  /** 发送消息：无会话时先建会话再发送（B1）；流式累积引用/增量，失败保留问题供重试（C4）。 */
  const send = async (
    raw?: string,
    retryAttachments?: ChatAttachment[],
    turnOptions?: SendTurnOptions,
  ) => {
    const { usingRetryAttachments, pendingAttachments, continueIds, pendingSelection } =
      resolvePendingTurn(attachments, retryAttachments, turnOptions, attachmentSelections);
    const usingDraft = raw === undefined;
    const draftSnapshot = draft;
    const trimmed = (raw ?? draft).trim();
    // 允许只上传附件发送；用固定提示占位，后端仍要求非空 content。
    const content = trimmed || (pendingAttachments.length > 0 ? "请查看我上传的附件。" : "");
    // 消息加载中或正在创建会话时先不发送，避免与服务端回读/新建结果互相覆盖。
    if (!content || loadingMessages || creatingRef.current) return;
    if (attachmentsUploading) {
      toast("附件正在上传，请稍候");
      return;
    }
    if (streaming) {
      if (streamSessionRef.current && streamSessionRef.current !== current?.id) {
        toast("另一会话正在生成回复，请稍候或先停止");
      }
      return;
    }
    if (!appId || !isPublished) {
      toast("应用尚未发布，暂时无法发送消息");
      return;
    }
    let target = current;
    const createdNew = !target;
    if (!target) {
      target = await newSession();
      if (!target) return;
    }
    const sessionId = target.id;
    // 记录本轮流归属，停止或删除会话后丢弃迟到的 SSE 事件。
    streamSessionRef.current = sessionId;
    visibleSessionIdRef.current = sessionId;
    clearSessionCompleted(sessionId);
    delete failedRef.current[sessionId];
    delete failedAttachmentsRef.current[sessionId];
    delete failedTurnOptionsRef.current[sessionId];
    if (usingDraft) {
      // Y14：newSession await 期间用户可能已修改输入框，只清空仍等于发送时快照的草稿。
      setDraft((previous) => (previous === draftSnapshot ? "" : previous));
    }
    setFailed(null);
    textRef.current = "";
    reasoningRef.current = "";
    refsRef.current = [];
    setStreamText("");
    setStreamReasoning("");
    setStreamRefs([]);
    stickRef.current = true;
    const userMessage: ChatMessage = {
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
    };
    // 新建会话时消息区已被清空，直接放入本条用户消息；否则追加到当前消息末尾。
    setMessages((prev) => (createdNew ? [userMessage] : [...prev, userMessage]));
    if (!usingRetryAttachments) clearAttachments();
    await start(
      (signal) => sessionApi.chat(sessionId, {
        content, enable_thinking: thinking,
        attachment_ids: pendingAttachments.map((item) => item.id),
        attachment_selection: pendingSelection,
        attachment_continue: continueIds,
      }, signal),
      {
        onEvent: async (event: SseEvent) => {
          // 停止或删除会话时丢弃旧流事件；正常切换会话时保留后台流。
          if (streamSessionRef.current !== sessionId) return;
          const visible = () => visibleSessionIdRef.current === sessionId;
          if (event.type === "attachment_usage") {
            // O13：后台事件只更新当前可见会话；切到其他会话后丢弃。
            if (!visible()) return;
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
          if (event.type === "delta") {
            textRef.current += event.data.content;
            if (visible()) setStreamText(textRef.current);
          } else if (event.type === "reasoning") {
            reasoningRef.current += event.data.content;
            if (visible()) setStreamReasoning(reasoningRef.current);
          } else if (event.type === "reference") {
            refsRef.current = [...refsRef.current, event.data];
            if (visible()) setStreamRefs(refsRef.current);
          } else if (event.type === "error") {
            toast(event.data.message);
            failedRef.current[sessionId] = content;
            failedAttachmentsRef.current[sessionId] = pendingAttachments;
            failedTurnOptionsRef.current[sessionId] = failedTurnOptions(pendingSelection, continueIds);
            // 失败时清掉半截流式内容，改由失败气泡提供重试，避免误以为回答已完成。
            textRef.current = "";
            reasoningRef.current = "";
            refsRef.current = [];
            if (visible()) {
              setFailed(content);
              setStreamText("");
              setStreamReasoning("");
              setStreamRefs([]);
            }
          } else if (event.type === "done") {
            // done 到达即流结束：先切出红色数字，再回读落库消息。
            markSessionCompleted(sessionId);
            // 以服务端落库结果为准回读，避免本地闭包丢内容/引用。
            try {
              const list = await sessionApi.messages(sessionId);
              if (streamSessionRef.current === sessionId) {
                // S6：复用旧附件被克隆新 ID 后，按本轮 pending 与已落库附件顺序迁移选片键。
                remapAttachmentSelections(storedAttachmentRemap(list, content, pendingAttachments));
                if (visible()) setMessages(list);
              }
            } catch {
              // 回读失败时退化为本地追加，保住已显示内容。
              if (streamSessionRef.current === sessionId && visible() && textRef.current) {
                setMessages((prev) => [...prev, {
                  id: event.data.message_id ?? `local-${Date.now()}`,
                  role: "assistant",
                  content: textRef.current,
                  reasoning_content: reasoningRef.current || null,
                  token_usage: event.data.token_usage ?? null,
                  is_compacted: false,
                  params_snapshot: null,
                  created_at: new Date().toISOString(),
                  references: refsRef.current,
                }]);
              }
            }
            if (streamSessionRef.current === sessionId) {
              textRef.current = "";
              reasoningRef.current = "";
              refsRef.current = [];
              delete failedRef.current[sessionId];
              delete failedAttachmentsRef.current[sessionId];
              delete failedTurnOptionsRef.current[sessionId];
              if (visible()) {
                setFailed(null);
                setStreamText("");
                setStreamReasoning("");
                setStreamRefs([]);
              }
            }
            // 首轮问答后标题/活跃时间可能更新；后台会话也需要刷新历史列。
            void refreshSessions();
          }
        },
        onError: (message) => {
          if (streamSessionRef.current !== sessionId) return;
          toast(message);
          failedRef.current[sessionId] = content;
          failedAttachmentsRef.current[sessionId] = pendingAttachments;
          failedTurnOptionsRef.current[sessionId] = failedTurnOptions(pendingSelection, continueIds);
          textRef.current = "";
          reasoningRef.current = "";
          refsRef.current = [];
          if (visibleSessionIdRef.current === sessionId) {
            setFailed(content);
            setStreamText("");
            setStreamReasoning("");
            setStreamRefs([]);
          }
        },
      },
    );
    if (streamSessionRef.current === sessionId) streamSessionRef.current = null;
  };

  /** 重试刚才失败的问题：先移除失败时留下的临时用户消息，避免出现两条相同问题（C4）。 */
  const retry = () => {
    if (!failed || streaming) return;
    setMessages((prev) => dropTrailingFailedUserMessages(prev, failed));
    const sessionId = visibleSessionIdRef.current;
    const retryAttachments = sessionId ? failedAttachmentsRef.current[sessionId] ?? [] : [];
    const options = sessionId ? failedTurnOptionsRef.current[sessionId] : undefined;
    void send(failed, retryAttachments, retryTurnOptions(options));
  };

  /** 应用目录中的选择：有勾选则加入草稿并手动选片；清空则恢复自动按问题检索。 */
  const applyAttachmentDocumentSelection = (indices: number[]) => {
    if (!browserAttachment) return;
    if (indices.length > 0) {
      // 复审建议：工作室旧选片弹窗与通用 rail 一样，草稿满 5 个时不得只写 selection。
      if (
        attachments.length >= 5
        && !attachments.some((item) => item.id === browserAttachment.id)
      ) {
        toast("输入框已有 5 个附件，请先移除一个再加入该文件");
        return;
      }
      setAttachmentSelection(browserAttachment.id, indices);
      addExistingAttachment(browserAttachment);
    } else {
      forgetSelection(browserAttachment.id);
    }
    closeAttachmentDocument();
  };

  /** 从已发送消息的阅读进度继续读取下一批，后端按历史已读片段决定下一批。 */
  const continueAttachmentReading = (attachment: ChatAttachment) => {
    if (streaming) {
      toast("请等待当前回答完成");
      return;
    }
    void send("请继续读取下一批附件内容，并简要说明主要内容。", undefined, {
      attachments: [attachment], continueIds: [attachment.id],
    });
  };

  /** 停止当前生成：先让旧流回调失效再 abort；已生成的片段保留在界面上，直到下一次发送或切换会话。 */
  const handleStop = () => {
    streamSessionRef.current = null;
    abort();
  };

  /** 草稿应用直接发布：沿用 assistantApi.publish，成功后解除输入与新建对话限制。 */
  const publishApp = async () => {
    if (!appId || publishing) return;
    setPublishing(true);
    try {
      const updated = await assistantApi.publish(appId);
      setAssistant(updated);
      toast(updated.status === "published" ? "应用已发布，可以开始对话" : "应用状态已更新");
      void refreshSessions();
    } catch (error) {
      toast(error instanceof Error ? error.message : "发布应用失败");
    } finally {
      setPublishing(false);
    }
  };

  /** 打开/收起会话的 ⋯ 悬浮菜单；按视口位置计算坐标，靠近底部时向上展开。 */
  const handleMenuToggle = (event: ReactMouseEvent<HTMLButtonElement>, session: ChatSession) => {
    event.stopPropagation();
    if (menu?.session.id === session.id) {
      setMenu(null);
      return;
    }
    const rect = event.currentTarget.getBoundingClientRect();
    const openUp = rect.bottom + MENU_HEIGHT + 10 > window.innerHeight;
    const top = openUp ? Math.max(8, rect.top - MENU_HEIGHT - 6) : rect.bottom + 6;
    const left = Math.max(8, Math.min(rect.right - MENU_WIDTH, window.innerWidth - MENU_WIDTH - 8));
    setMenu({ session, top, left });
  };

  /** 关闭会话操作菜单。 */
  const closeMenu = () => setMenu(null);

  /** 打开改名弹窗并预填当前标题。 */
  const openRename = (session: ChatSession) => {
    setMenu(null);
    setRenameTarget(session);
    setRenameValue(session.title || "新对话");
    setRenameError("");
  };

  /** 关闭改名弹窗；提交中禁止关闭。 */
  const closeRename = () => {
    if (renaming) return;
    setRenameTarget(null);
    setRenameError("");
  };

  /** 输入新会话名称时同步清除上一次的校验错误。 */
  const handleRenameChange = (event: ChangeEvent<HTMLInputElement>) => {
    setRenameValue(event.target.value);
    if (renameError) setRenameError("");
  };

  /** 校验并提交重命名（1–100 字）：成功后同步列表与当前会话标题。 */
  const submitRename = async () => {
    if (!renameTarget || renaming) return;
    const title = renameValue.trim();
    if (title.length === 0) {
      setRenameError("会话名称不能为空");
      return;
    }
    if (title.length > 100) {
      setRenameError("会话名称最多 100 个字");
      return;
    }
    setRenaming(true);
    setRenameError("");
    try {
      const updated = await sessionApi.patch(renameTarget.id, title);
      setSessions((prev) => prev.map((item) => (item.id === updated.id ? updated : item)));
      setCurrent((prev) => (prev?.id === updated.id ? updated : prev));
      setRenameTarget(null);
      toast("会话名称已更新");
      // 改名后刷新列表，保证排序与标题与服务端一致。
      await refreshSessions();
    } catch (error) {
      setRenameError(error instanceof Error ? error.message : "重命名失败");
    } finally {
      setRenaming(false);
    }
  };

  /** 改名输入框键盘：Enter 提交；输入法组合态的 Enter 放行给输入法。 */
  const handleRenameKeyDown = (event: ReactKeyboardEvent<HTMLInputElement>) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === "Enter") {
      event.preventDefault();
      void submitRename();
    }
  };

  /** 打开删除确认弹窗。 */
  const openDelete = (session: ChatSession) => {
    setMenu(null);
    setDeleteTarget(session);
  };

  /** 关闭删除确认弹窗；删除中禁止关闭。 */
  const closeDelete = () => {
    if (deleting) return;
    setDeleteTarget(null);
  };

  /** 确认删除会话：当前会话被删时优先选中原位置的下一条，没有则回到空态。 */
  const submitDelete = async () => {
    if (!deleteTarget || deleting) return;
    const target = deleteTarget;
    const wasCurrent = current?.id === target.id;
    const streamDeleted = streamSessionRef.current === target.id;
    const oldIndex = sessions.findIndex((item) => item.id === target.id);
    setDeleting(true);
    try {
      await sessionApi.remove(target.id);
      setDeleteTarget(null);
      clearSessionCompleted(target.id);
      clearFailedSession(
        target.id, failedRef.current, failedAttachmentsRef.current, failedTurnOptionsRef.current,
      );
      // 先在本地移除，刷新失败时也不会继续展示已删除会话。
      setSessions((prev) => prev.filter((item) => item.id !== target.id));
      if (wasCurrent || streamDeleted) {
        // 删除当前会话或后台流所属会话时，先中断流并清空流式内容。
        resetStream(false, wasCurrent);
      }
      if (wasCurrent) {
        messagesReqRef.current += 1;
        setMessages([]);
        setLoadingMessages(true);
      }
      const list = await refreshSessions();
      if (wasCurrent) {
        // 刷新失败时退回本地列表，仍尽量选中下一条而不是直接回空态。
        const remaining = list ?? sessions.filter((item) => item.id !== target.id);
        const next = remaining.length > 0
          ? remaining[Math.min(Math.max(oldIndex, 0), remaining.length - 1)]
          : null;
        if (next) {
          visibleSessionIdRef.current = next.id;
          restoreVisibleStream(next.id);
          setCurrent(next);
          stickRef.current = true;
          await loadMessages(next.id);
        } else {
          visibleSessionIdRef.current = null;
          restoreVisibleStream(null);
          setCurrent(null);
          setLoadingMessages(false);
        }
      }
      toast("会话已删除");
    } catch (error) {
      toast(error instanceof Error ? error.message : "删除会话失败");
    } finally {
      setDeleting(false);
    }
  };

  /** 仅点击弹窗遮罩空白处才关闭，避免在弹窗内拖选文字时误关。 */
  const handleRenameMaskMouseDown = (event: ReactMouseEvent<HTMLDivElement>) => {
    if (event.target === event.currentTarget) closeRename();
  };

  /** 仅点击删除确认遮罩空白处才关闭。 */
  const handleDeleteMaskMouseDown = (event: ReactMouseEvent<HTMLDivElement>) => {
    if (event.target === event.currentTarget) closeDelete();
  };

  /** 输入框键盘约定：Enter 发送、Shift+Enter 换行；输入法组合态（isComposing 或 keyCode 229）放行给输入法。 */
  const handleComposerKeyDown = (event: ReactKeyboardEvent<HTMLTextAreaElement>) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void send();
    }
  };

  /** 输入框粘贴图片/文件时转为附件上传，避免二进制内容被当作纯文本。 */
  const handleComposerPaste = (event: ReactClipboardEvent<HTMLTextAreaElement>) => {
    const files = Array.from(event.clipboardData.files);
    if (files.length === 0) return;
    event.preventDefault();
    void addAttachmentFiles(files);
  };

  /** 用户滚动消息区时更新“是否贴底”：距底 80px 内视为贴底，上翻查看历史时不再自动拉回（B3）。 */
  const onThreadScroll = () => {
    const el = threadRef.current;
    if (!el) return;
    stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  };

  useEffect(() => {
    void loadInitial();
    // 离开页面或切换应用时作废在途请求并中断流，避免旧数据回填。
    return () => {
      loadTokenRef.current += 1;
      messagesReqRef.current += 1;
      streamSessionRef.current = null;
      abort();
    };
  }, [loadInitial, abort]);

  // 贴底滚动：加载消息、收到增量、出现/消失流式态时，若用户原本在底部则跟随到底。
  // 直接赋值而非平滑滚动，避免动画期间 onScroll 把贴底标记误判为 false；按动画帧合并高频增量。
  useEffect(() => {
    if (!stickRef.current) return;
    const el = threadRef.current;
    if (!el) return;
    const frame = requestAnimationFrame(() => {
      if (stickRef.current) el.scrollTop = el.scrollHeight;
    });
    return () => cancelAnimationFrame(frame);
  }, [messages, streamReasoning, streamRefs, streamText, viewStreaming]);

  useEffect(() => {
    // 打开改名弹窗时聚焦并全选输入框，方便直接输入新名称。
    if (!renameTarget) return;
    const input = renameInputRef.current;
    if (!input) return;
    input.focus();
    input.select();
  }, [renameTarget]);

  useEffect(() => {
    // 全局 Esc：优先关闭改名/删除弹窗，其次收起菜单与窄屏历史抽屉；输入法组合态不拦截。
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.isComposing) return;
      if (renameTarget) {
        if (!renaming) {
          setRenameTarget(null);
          setRenameError("");
        }
        return;
      }
      if (deleteTarget) {
        if (!deleting) setDeleteTarget(null);
        return;
      }
      if (menu) {
        setMenu(null);
        return;
      }
      if (historyOpen) setHistoryOpen(false);
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [menu, renameTarget, deleteTarget, historyOpen, renaming, deleting]);

  useEffect(() => {
    // 菜单打开期间监听窗口尺寸与任意滚动；位置变化后直接收起，避免菜单与按钮错位。
    if (!menu) return;
    const close = () => setMenu(null);
    window.addEventListener("resize", close);
    window.addEventListener("scroll", close, true);
    return () => {
      window.removeEventListener("resize", close);
      window.removeEventListener("scroll", close, true);
    };
  }, [menu]);

  return (
    <main className="ac-page">
      <aside className={cn("ac-history", historyOpen && "ac-history-open")} aria-label="应用会话历史">
        <div className="ac-app">
          <span className="ac-app-ico" aria-hidden="true"><Icon name="bot" size="sm" /></span>
          <div className="ac-app-copy">
            <div className="ac-app-name">
              <span className="ac-app-title" title={appName}>{appName}</span>
              {assistant ? (
                <span className={cn("ac-tag", isPublished ? "ac-tag-green" : "ac-tag-amber")}>
                  {isPublished ? "已发布" : "草稿"}
                </span>
              ) : null}
            </div>
            <div className="ac-app-meta" title={sideMeta}>{sideMeta}</div>
          </div>
        </div>

        <button
          type="button"
          className="ac-new"
          onClick={() => void newSession()}
          disabled={!isPublished || creating}
          title={isDraft ? "应用发布后才能新建对话" : undefined}
        >
          <Icon name="plus" size="sm" />
          {creating ? "正在创建…" : "新对话"}
        </button>

        <div className="ac-search" role="search">
          <Icon name="search" size="sm" />
          <input
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="搜索应用会话"
            aria-label="搜索应用会话"
          />
          {search ? (
            <button type="button" className="ac-search-clear" onClick={() => setSearch("")} aria-label="清空搜索">
              <Icon name="x" size="sm" />
            </button>
          ) : null}
        </div>

        <div className="ac-label">历史会话</div>
        <div className="ac-list" onScroll={() => { if (menu) setMenu(null); }}>
          {loading ? (
            <div className="ac-list-note">正在加载历史会话…</div>
          ) : loadError ? (
            <div className="ac-list-note">历史会话暂不可用</div>
          ) : sessions.length === 0 ? (
            <div className="ac-list-note">
              {isDraft ? "应用发布后才能新建对话" : <>还没有历史会话<br />发送第一条消息后会自动保存</>}
            </div>
          ) : groupedSessions.length === 0 ? (
            <div className="ac-list-note">没有找到匹配的会话</div>
          ) : (
            groupedSessions.map((group) => (
              <div className="ac-group" key={group.key}>
                <div className="ac-group-label">{group.label}</div>
                {group.items.map((session) => {
                  const active = current?.id === session.id;
                  const menuOpen = menu?.session.id === session.id;
                  const unreadCount = completedCounts[session.id] ?? 0;
                  const streamingSession = streaming
                    && streamSessionRef.current === session.id
                    && unreadCount === 0;
                  const hasStatus = streamingSession || unreadCount > 0;
                  return (
                    <div
                      className={cn(
                        "ac-item",
                        active && "ac-item-active",
                        menuOpen && "ac-item-menu-open",
                        hasStatus && "has-status",
                      )}
                      key={session.id}
                    >
                      <button
                        type="button"
                        className="ac-item-main"
                        onClick={() => void openSession(session)}
                        title={session.title || "新对话"}
                        aria-current={active ? "true" : undefined}
                      >
                        <span className="ac-item-title">{session.title || "新对话"}</span>
                        <span className="ac-item-meta">{formatSessionTime(sessionTime(session)) || "刚刚"}</span>
                      </button>
                      {hasStatus ? (
                        <span className="ac-h-status">
                          {streamingSession ? (
                            <SessionActivityIndicator phase="streaming" />
                          ) : (
                            <SessionActivityIndicator phase="unread" count={unreadCount} />
                          )}
                        </span>
                      ) : null}
                      <button
                        type="button"
                        className="ac-item-more"
                        onClick={(event) => handleMenuToggle(event, session)}
                        aria-label={`管理会话：${session.title || "新对话"}`}
                        aria-haspopup="menu"
                        aria-expanded={menuOpen}
                      >
                        <Icon name="more" size="sm" />
                      </button>
                    </div>
                  );
                })}
              </div>
            ))
          )}
        </div>
        <div className="ac-history-foot">应用会话与通用对话相互独立</div>
      </aside>

      {historyOpen ? (
        <div className="ac-history-mask" onClick={() => setHistoryOpen(false)} aria-hidden="true" />
      ) : null}

      <section className="ac-sheet" aria-label="应用对话">
        <header className="ac-sheet-head">
          <button
            type="button"
            className="ac-history-toggle"
            onClick={() => setHistoryOpen(true)}
            aria-label="打开历史会话"
            aria-expanded={historyOpen}
          >
            <Icon name="message" size="sm" />
            <span>历史</span>
          </button>
          <button type="button" className="ac-back" onClick={() => navigate("/studio/workspace")}>
            <Icon name="arrow-left" size="sm" />
            <span className="ac-back-text">工作室</span>
          </button>
          <span className="ac-sep" aria-hidden="true" />
          <span className="ac-app-ico ac-sheet-ico" aria-hidden="true"><Icon name="bot" size="sm" /></span>
          <div className="ac-sheet-copy">
            <div className="ac-sheet-name">
              <span className="ac-sheet-title" title={appName}>{appName}</span>
              {assistant ? (
                <span className={cn("ac-tag", isPublished ? "ac-tag-green" : "ac-tag-amber")}>
                  {isPublished ? "已发布" : "草稿"}
                </span>
              ) : null}
            </div>
            <div className="ac-sheet-meta" title={headerMeta}>{headerMeta}</div>
          </div>
          <div className="ac-head-actions">
            <button
              type="button"
              className="ac-btn ac-btn-ghost"
              onClick={() => navigate(`/studio/app/${appId}/edit`)}
              disabled={!appId}
              aria-label="编辑应用"
            >
              <Icon name="edit" size="sm" />
              <span className="ac-head-edit-label">编辑应用</span>
            </button>
          </div>
        </header>

        {isDraft ? (
          <div className="ac-draft-banner" role="status">
            <span className="ac-draft-icon" aria-hidden="true"><Icon name="lock" size="sm" /></span>
            <div className="ac-draft-copy">
              <strong>应用尚未发布</strong>
              <p>发布后才能与它对话。可先检查配置，或直接发布应用。</p>
            </div>
            <div className="ac-draft-actions">
              <button
                type="button"
                className="ac-btn ac-btn-ghost"
                onClick={() => navigate(`/studio/app/${appId}/edit`)}
              >
                <Icon name="edit" size="sm" />去编辑
              </button>
              <button
                type="button"
                className="ac-btn ac-btn-primary"
                onClick={() => void publishApp()}
                disabled={publishing || !appId}
              >
                <Icon name="upload" size="sm" />{publishing ? "发布中…" : "发布应用"}
              </button>
            </div>
          </div>
        ) : null}

        <div className="ac-thread" ref={threadRef} onScroll={onThreadScroll}>
          {loadError ? (
            <div className="ac-state">
              <span className="ac-state-ico" aria-hidden="true"><Icon name="alert-triangle" size="lg" /></span>
              <h2>应用加载失败</h2>
              <p>{loadError}</p>
              <div className="ac-state-actions">
                <button type="button" className="ac-btn ac-btn-primary" onClick={() => void loadInitial()}>
                  <Icon name="refresh" size="sm" />重试
                </button>
                <button type="button" className="ac-btn ac-btn-ghost" onClick={() => navigate("/studio/workspace")}>
                  返回工作室
                </button>
              </div>
            </div>
          ) : loading || loadingMessages ? (
            <div className="ac-loading" role="status">
              <span className="ac-spinner" aria-hidden="true" />
              {loading ? "正在加载应用…" : "正在加载消息…"}
            </div>
          ) : messages.length === 0 && !viewStreaming && !failed ? (
            <div className="ac-empty">
              <span className="ac-empty-ico" aria-hidden="true"><Icon name="bot" size="lg" /></span>
              <h2>{appName}</h2>
              <p>{isDraft ? "应用发布后，就可以在这里开始对话。" : "在下方输入问题，开始对话。"}</p>
              {isDraft ? null : (
                <span className="ac-empty-hint">
                  <Icon name="sparkles" size="sm" />由应用配置驱动 · 回答会引用绑定的知识库
                </span>
              )}
            </div>
          ) : (
            <div className="ac-messages">
              {messages.map((m) => (
                m.role === "user" ? (
                  <div className="ac-msg ac-msg-user" key={m.id}>
                    <div className="ac-user-col">
                      <div className="ac-user-bubble">
                        <MessageAttachments
                          attachments={m.attachments}
                          attachmentContext={m.attachment_context}
                          onOpenDocument={openAttachmentDocument}
                          onContinue={continueAttachmentReading}
                          busy={streaming}
                        />
                        {m.content}
                      </div>
                      {m.is_compacted ? <span className="ac-compacted">已压缩</span> : null}
                    </div>
                  </div>
                ) : (
                  <div className="ac-msg ac-msg-ai" key={m.id}>
                    <span className="ac-ai-mark" aria-hidden="true"><Icon name="logo" size="sm" logo /></span>
                    <div className="ac-ai-body">
                      {m.reasoning_content ? <ReasoningBlock text={m.reasoning_content} /> : null}
                      <div className="ac-md"><MarkdownText text={m.content} /></div>
                      <SourceChips references={m.references} />
                      {m.is_compacted ? (
                        <div className="ac-msg-flags">
                          <span className="ac-compacted">已压缩</span>
                        </div>
                      ) : null}
                    </div>
                  </div>
                )
              ))}
              {(streamText || streamReasoning || streamRefs.length > 0) ? (
                <div className="ac-msg ac-msg-ai">
                  <span className="ac-ai-mark" aria-hidden="true"><Icon name="logo" size="sm" logo /></span>
                  <div className="ac-ai-body">
                    {streamReasoning ? <ReasoningBlock text={streamReasoning} defaultOpen live={viewStreaming} /> : null}
                    {streamText ? <div className="ac-md"><MarkdownText text={streamText} /></div> : null}
                    <SourceChips references={streamRefs} />
                  </div>
                </div>
              ) : null}
              {viewStreaming && !streamText && !streamReasoning && streamRefs.length === 0 ? (
                <div className="ac-msg ac-msg-ai">
                  <span className="ac-ai-mark" aria-hidden="true"><Icon name="logo" size="sm" logo /></span>
                  <div className="ac-ai-body">
                    <span className="ac-typing" role="status" aria-label="正在生成回答"><span /><span /><span /></span>
                  </div>
                </div>
              ) : null}
              {failed && !viewStreaming ? (
                <div className="ac-msg ac-msg-ai">
                  <span className="ac-ai-mark" aria-hidden="true"><Icon name="logo" size="sm" logo /></span>
                  <div className="ac-ai-body">
                    <div className="ac-fail-box">
                      <p>刚才的问题没有回答成功。</p>
                      <button type="button" className="ac-retry" onClick={retry} disabled={!isPublished || streaming}>
                        <Icon name="refresh" size="sm" />重试刚才的问题
                      </button>
                    </div>
                  </div>
                </div>
              ) : null}
            </div>
          )}
        </div>

        <div className="ac-composer-wrap">
          <div className={cn("ac-composer", !isPublished && "ac-composer-disabled")}>
                <ChatAttachmentDraftList
                  items={attachments}
                  uploading={attachmentsUploading}
                  onRemove={(id) => { removeAttachment(id); forgetSelection(id); }}
                  selectionCounts={attachmentSelectionCounts}
                  onOpenDocument={openAttachmentDocument}
                  disabled={!isPublished}
                />
            <textarea
              className="ac-input"
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={handleComposerKeyDown}
              onPaste={handleComposerPaste}
              placeholder={composerPlaceholder}
              disabled={!isPublished}
              rows={2}
              aria-label="给应用发送消息"
            />
            <div className="ac-composer-tools">
              <div className="ac-composer-left">
                <ChatAttachmentUploadButton
                  uploading={attachmentsUploading}
                  disabled={!isPublished || loadingMessages}
                  onFiles={addAttachmentFiles}
                />
                <button
                  type="button"
                  className={cn("ac-tool-pill", thinking && "on")}
                  disabled={!isPublished || !thinkingSupported}
                  aria-pressed={thinking}
                  title={thinkingSupported
                    ? (thinking ? "关闭深度思考" : "开启后模型会先输出思考过程")
                    : (thinkingHint || "当前模型不支持深度思考")}
                  onClick={() => setThinking((previous) => !previous)}
                >
                  <Icon name="sparkles" size="sm" />深度思考
                </button>
                <span className="ac-composer-hint">{composerStatusHint}</span>
              </div>
              {viewStreaming ? (
                <button type="button" className="ac-stop" onClick={handleStop} title="停止生成">
                  <span className="ac-stop-square" aria-hidden="true" />停止
                </button>
              ) : otherStreaming ? (
                <>
                  <span className="ac-composer-hint" title="另一会话正在生成回复">另一会话生成中…</span>
                  <button type="button" className="ac-stop" onClick={handleStop} title="停止后台生成">
                    <span className="ac-stop-square" aria-hidden="true" />停止
                  </button>
                </>
              ) : (
                <button
                  type="button"
                  className="ac-send"
                  onClick={() => void send()}
                  disabled={!isPublished || (!draft.trim() && attachments.length === 0) || loadingMessages || attachmentsUploading}
                  aria-label="发送消息"
                  title="发送（Enter）"
                >
                  <Icon name="arrow-up" size="sm" />
                </button>
              )}
            </div>
          </div>
          <div className="ac-foot">
            <span>Enter 发送 · Shift + Enter 换行</span>
            <span>内容由本地模型生成，重要信息请核对。</span>
          </div>
        </div>
      </section>

      {menu ? (
        <>
          <div className="ac-menu-mask" onClick={closeMenu} aria-hidden="true" />
          <div className="ac-menu" role="menu" aria-label="会话操作" style={{ top: menu.top, left: menu.left }}>
            <button type="button" role="menuitem" className="ac-menu-item" onClick={() => openRename(menu.session)}>
              <Icon name="edit" size="sm" />编辑名称
            </button>
            <button
              type="button"
              role="menuitem"
              className="ac-menu-item ac-menu-item-danger"
              onClick={() => openDelete(menu.session)}
            >
              <Icon name="trash" size="sm" />删除会话
            </button>
          </div>
        </>
      ) : null}

      {renameTarget ? (
        <div className="ac-modal-mask" onMouseDown={handleRenameMaskMouseDown}>
          <div className="ac-modal" role="dialog" aria-modal="true" aria-labelledby="ac-rename-title">
            <div className="ac-modal-head">
              <div>
                <h3 id="ac-rename-title">编辑会话名称</h3>
                <p>名称会显示在历史会话列表中，支持 1–100 个字。</p>
              </div>
              <button
                type="button"
                className="ac-modal-close"
                onClick={closeRename}
                disabled={renaming}
                aria-label="关闭"
              >
                <Icon name="x" size="sm" />
              </button>
            </div>
            <input
              ref={renameInputRef}
              className="ac-modal-input"
              value={renameValue}
              onChange={handleRenameChange}
              onKeyDown={handleRenameKeyDown}
              placeholder="输入会话名称"
              maxLength={100}
              disabled={renaming}
              aria-label="会话名称"
              aria-invalid={renameError ? true : undefined}
            />
            <div className="ac-modal-meta">
              {renameError ? <span className="ac-modal-error" role="alert">{renameError}</span> : <span />}
              <span className="ac-modal-count">{renameValue.length}/100</span>
            </div>
            <div className="ac-modal-actions">
              <button type="button" className="ac-btn ac-btn-ghost" onClick={closeRename} disabled={renaming}>
                取消
              </button>
              <button
                type="button"
                className="ac-btn ac-btn-primary"
                onClick={() => void submitRename()}
                disabled={renaming || !renameValue.trim()}
              >
                {renaming ? "保存中…" : "保存"}
              </button>
            </div>
          </div>
        </div>
      ) : null}

      {deleteTarget ? (
        <div className="ac-modal-mask" onMouseDown={handleDeleteMaskMouseDown}>
          <div
            className="ac-modal ac-modal-danger"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="ac-delete-title"
            aria-describedby="ac-delete-desc"
          >
            <div className="ac-modal-head">
              <span className="ac-modal-warn" aria-hidden="true"><Icon name="alert-triangle" size="sm" /></span>
              <div>
                <h3 id="ac-delete-title">删除会话</h3>
                <p id="ac-delete-desc">
                  删除「{deleteTarget.title || "新对话"}」后，该会话中的消息将无法恢复；应用本身不受影响。
                </p>
              </div>
            </div>
            <div className="ac-modal-actions">
              <button type="button" className="ac-btn ac-btn-ghost" onClick={closeDelete} disabled={deleting}>
                取消
              </button>
              <button
                type="button"
                className="ac-btn ac-btn-danger"
                onClick={() => void submitDelete()}
                disabled={deleting}
              >
                {deleting ? "删除中…" : "删除会话"}
              </button>
            </div>
          </div>
        </div>
      ) : null}
      {browserAttachment ? (
        <AttachmentDocumentDialog
          attachment={browserAttachment}
          selection={attachmentSelections[browserAttachment.id]}
          onApply={applyAttachmentDocumentSelection}
          onClose={closeAttachmentDocument}
        />
      ) : null}
    </main>
  );
}
