import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
  type ReactNode,
} from "react";
import { useNavigate } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { assistantApi, kbApi, modelApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { AiModel, Assistant, KnowledgeBase } from "@/types";
import "./studio-pages.css";

/** 状态筛选值。 */
type StatusFilter = "all" | "published" | "draft";
/** 列表排序方式。 */
type SortBy = "updated" | "name";
/** 卡片图标色调。 */
type AppTone = "blue" | "green" | "violet" | "amber";

/** 状态筛选项定义。 */
const STATUS_FILTERS: { value: StatusFilter; label: string }[] = [
  { value: "all", label: "全部" },
  { value: "published", label: "已发布" },
  { value: "draft", label: "草稿" },
];

/** 排序方式定义（默认最近更新，其次按名称）。 */
const SORT_OPTIONS: { value: SortBy; label: string; icon: string }[] = [
  { value: "updated", label: "最近更新", icon: "clock" },
  { value: "name", label: "名称排序", icon: "layers" },
];

/** 卡片图标可选色调，按应用 ID 稳定分配。 */
const APP_TONES: AppTone[] = ["blue", "green", "violet", "amber"];

/** 把未知异常转成可展示的中文提示。 */
function errorMessage(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback;
}

/** 安全解析时间戳；非法时间按 0 处理，避免排序比较出现 NaN。 */
function timeValue(value: string): number {
  const time = Date.parse(value);
  return Number.isNaN(time) ? 0 : time;
}

/**
 * 把更新时间格式化成设计稿风格的中文相对时间：
 * 今天 HH:mm / 昨天 HH:mm / 本周周X HH:mm / 同年 M月D日 HH:mm / 跨年 YYYY年M月D日。
 */
function formatUpdatedAt(value: string, now: Date = new Date()): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "未知时间";
  const pad = (input: number) => String(input).padStart(2, "0");
  const clock = `${pad(date.getHours())}:${pad(date.getMinutes())}`;
  const startOfDay = (input: Date) =>
    new Date(input.getFullYear(), input.getMonth(), input.getDate()).getTime();
  const dayDiff = Math.round((startOfDay(now) - startOfDay(date)) / 86_400_000);
  if (dayDiff === 0) return `今天 ${clock}`;
  if (dayDiff === 1) return `昨天 ${clock}`;
  if (dayDiff > 1 && dayDiff < 7) {
    const weekdays = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
    return `${weekdays[date.getDay()]} ${clock}`;
  }
  if (date.getFullYear() === now.getFullYear()) {
    return `${date.getMonth() + 1}月${date.getDate()}日 ${clock}`;
  }
  return `${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日`;
}

/** 模型显示名解析：优先映射模型显示名，缺失时显示“默认模型”，映射失败时退化显示 model_id。 */
function resolveModelLabel(modelId: string | null | undefined, modelNameById: Map<string, string>): string {
  if (!modelId) return "默认模型";
  return modelNameById.get(modelId) ?? modelId;
}

/** 知识库标签解析：最多展示 2 个，超出部分返回 +N；找不到名称时退化显示知识库 ID。 */
function resolveKbTags(kbIds: string[], kbNameById: Map<string, string>): { names: string[]; extra: number } {
  const names = kbIds.map((kbId) => kbNameById.get(kbId) ?? kbId);
  return { names: names.slice(0, 2), extra: Math.max(0, names.length - 2) };
}

/** 按应用 ID 做稳定哈希，分配图标色调；避免刷新或筛选后卡片颜色随机变化。 */
function resolveAppTone(id: string): AppTone {
  let hash = 0;
  for (let index = 0; index < id.length; index += 1) {
    hash = (hash * 31 + id.charCodeAt(index)) >>> 0;
  }
  return APP_TONES[hash % APP_TONES.length];
}

interface ConfirmDialogProps {
  open: boolean;
  title: string;
  description: string;
  confirmText: string;
  cancelText?: string;
  tone?: "danger" | "primary";
  icon?: "trash" | "alert-triangle";
  busy?: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}

/**
 * 自定义确认弹窗：替代 window.confirm。
 * 支持点击遮罩、按 Esc 取消；busy 时禁止关闭，避免请求进行中误操作。
 */
function ConfirmDialog({
  open,
  title,
  description,
  confirmText,
  cancelText = "取消",
  tone = "danger",
  icon = "alert-triangle",
  busy = false,
  onCancel,
  onConfirm,
}: ConfirmDialogProps) {
  const cancelRef = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const descriptionId = useId();

  // 打开时把焦点移到“取消”按钮（更安全的默认项），关闭时还回原焦点。
  useEffect(() => {
    if (!open) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    cancelRef.current?.focus();
    /** Esc 取消；请求进行中忽略，避免误关弹窗。 */
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) {
        event.preventDefault();
        onCancel();
      }
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      previous?.focus();
    };
  }, [open, busy, onCancel]);

  if (!open) return null;

  return (
    <div
      className="sp-modal-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !busy) onCancel();
      }}
    >
      <div
        className="sp-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={descriptionId}
      >
        <div className="sp-modal-head">
          <span className={cn("sp-modal-ico", tone === "primary" && "sp-is-primary")}>
            <Icon name={icon} />
          </span>
          <div className="sp-modal-copy">
            <h2 className="sp-modal-title" id={titleId}>{title}</h2>
            <p className="sp-modal-desc" id={descriptionId}>{description}</p>
          </div>
        </div>
        <div className="sp-modal-actions">
          <button
            ref={cancelRef}
            type="button"
            className="sp-btn sp-btn-light"
            disabled={busy}
            onClick={onCancel}
          >
            {cancelText}
          </button>
          <button
            type="button"
            className={cn("sp-btn", tone === "danger" ? "sp-btn-danger" : "sp-btn-primary")}
            disabled={busy}
            onClick={onConfirm}
          >
            {busy ? "处理中…" : confirmText}
          </button>
        </div>
      </div>
    </div>
  );
}

interface StatePanelProps {
  icon: string;
  tone?: "default" | "error";
  title: string;
  description: string;
  children?: ReactNode;
}

/** 空态 / 无匹配 / 加载失败共用的浅色面板。 */
function StatePanel({ icon, tone = "default", title, description, children }: StatePanelProps) {
  return (
    <div className="sp-state" role={tone === "error" ? "alert" : undefined}>
      <span className={cn("sp-state-ico", tone === "error" && "sp-is-error")}>
        <Icon name={icon} />
      </span>
      <h2>{title}</h2>
      <p>{description}</p>
      {children ? <div className="sp-state-actions">{children}</div> : null}
    </div>
  );
}

/** 列表加载态：与真实卡片同尺寸的骨架屏，避免数据返回时布局跳动。 */
function AppGridSkeleton() {
  return (
    <>
      <span className="sp-sr-only" role="status">正在加载应用列表…</span>
      <div className="sp-skel-grid" aria-hidden="true">
        {Array.from({ length: 6 }, (_, index) => (
          <div className="sp-skel-card" key={index}>
            <div className="sp-skel-top">
              <span className="sp-skel-ico" />
              <div className="sp-skel-copy">
                <span className="sp-skel-line" style={{ width: "52%" }} />
                <span className="sp-skel-line" style={{ width: "94%" }} />
                <span className="sp-skel-line" style={{ width: "68%" }} />
              </div>
            </div>
            <span className="sp-skel-line" style={{ width: "58%" }} />
            <span className="sp-skel-line" style={{ width: "44%" }} />
            <div className="sp-skel-foot">
              <span className="sp-skel-line" style={{ width: "32%" }} />
              <span className="sp-skel-line" style={{ width: "36%" }} />
            </div>
          </div>
        ))}
      </div>
    </>
  );
}

interface StudioAppCardProps {
  app: Assistant;
  kbNameById: Map<string, string>;
  modelNameById: Map<string, string>;
  menuOpen: boolean;
  busy: boolean;
  /** 任一卡片有操作进行中时锁定操作，避免并发请求互相覆盖列表状态。 */
  locked: boolean;
  onToggleMenu: (app: Assistant) => void;
  onCloseMenu: () => void;
  onOpenCard: (event: ReactMouseEvent<HTMLElement>, appId: string) => void;
  onChat: (app: Assistant) => void;
  onEdit: (app: Assistant) => void;
  onPublish: (app: Assistant) => void;
  onUnpublish: (app: Assistant) => void;
  onAskDelete: (app: Assistant) => void;
}

/**
 * 应用卡片：展示图标、名称、状态、描述、模型、知识库标签、更新时间与操作。
 * 点击卡片空白区进入编辑；交互按钮与菜单会阻止冒泡，避免误跳转。
 */
function StudioAppCard({
  app,
  kbNameById,
  modelNameById,
  menuOpen,
  busy,
  locked,
  onToggleMenu,
  onCloseMenu,
  onOpenCard,
  onChat,
  onEdit,
  onPublish,
  onUnpublish,
  onAskDelete,
}: StudioAppCardProps) {
  const published = app.status === "published";
  const description = app.description?.trim() ?? "";
  const modelLabel = resolveModelLabel(app.model_id, modelNameById);
  const kbTags = resolveKbTags(app.kb_ids, kbNameById);
  const updatedText = formatUpdatedAt(app.updated_at);
  const tone = resolveAppTone(app.id);
  const disabled = busy || locked;

  return (
    <article
      className={cn("sp-app-card", busy && "sp-is-busy", menuOpen && "sp-is-menu-open")}
      aria-busy={busy}
      onClick={(event) => onOpenCard(event, app.id)}
    >
      <div className="sp-app-top">
        <span className={cn("sp-app-ico", `sp-tone-${tone}`)}>
          <Icon name="bot" />
        </span>
        <div className="sp-app-copy">
          <div className="sp-app-name-row">
            <span className="sp-app-name" title={app.name}>{app.name || "未命名应用"}</span>
            <span className={cn("sp-tag", published ? "sp-tag-green" : "sp-tag-amber")}>
              {published ? "已发布" : "草稿"}
            </span>
          </div>
          <p className={cn("sp-app-desc", !description && "sp-is-empty")} title={description || undefined}>
            {description || "暂无描述"}
          </p>
        </div>
        <div
          className="sp-card-menu-wrap"
          data-sp-menu
          onClick={(event) => event.stopPropagation()}
        >
          <button
            type="button"
            className="sp-card-more"
            aria-label={`更多操作：${app.name || "未命名应用"}`}
            aria-haspopup="menu"
            aria-expanded={menuOpen}
            disabled={disabled}
            onClick={() => onToggleMenu(app)}
          >
            <Icon name="more" />
          </button>
          {menuOpen ? (
            <div className="sp-menu sp-card-menu" role="menu" aria-label="应用操作">
              {published ? (
                <button
                  type="button"
                  role="menuitem"
                  className="sp-menu-item"
                  disabled={disabled}
                  onClick={() => {
                    onCloseMenu();
                    onUnpublish(app);
                  }}
                >
                  <Icon name="refresh" />
                  <span>撤回发布</span>
                </button>
              ) : (
                <button
                  type="button"
                  role="menuitem"
                  className="sp-menu-item"
                  disabled={disabled}
                  onClick={() => {
                    onCloseMenu();
                    onPublish(app);
                  }}
                >
                  <Icon name="arrow-up" />
                  <span>发布</span>
                </button>
              )}
              <div className="sp-menu-sep" />
              <button
                type="button"
                role="menuitem"
                className="sp-menu-item sp-is-danger"
                disabled={disabled}
                onClick={() => {
                  onCloseMenu();
                  onAskDelete(app);
                }}
              >
                <Icon name="trash" />
                <span>删除</span>
              </button>
            </div>
          ) : null}
        </div>
      </div>

      <div className="sp-app-meta">
        <div className="sp-meta-row">
          <span className="sp-meta-label">模型</span>
          <span className="sp-meta-value" title={modelLabel}>{modelLabel}</span>
        </div>
        <div className="sp-meta-row">
          <span className="sp-meta-label">知识库</span>
          <span className="sp-kb-tags">
            {kbTags.names.length === 0 ? (
              <span className="sp-tag sp-tag-muted">未绑定知识库</span>
            ) : (
              <>
                {kbTags.names.map((name, index) => (
                  <span className="sp-tag sp-tag-blue" key={`${name}-${index}`} title={name}>{name}</span>
                ))}
                {kbTags.extra > 0 ? <span className="sp-kb-more">+{kbTags.extra}</span> : null}
              </>
            )}
          </span>
        </div>
      </div>

      <div className="sp-app-foot">
        <span className="sp-updated" title={`更新于 ${updatedText}`}>更新于 {updatedText}</span>
        <div className="sp-app-actions">
          {/* 草稿禁用“对话”；外层 span 承载 title，保证禁用按钮也能看到提示。 */}
          <span className="sp-tip-wrap" title={published ? undefined : "发布后可用于对话"}>
            <button
              type="button"
              className="sp-soft sp-soft-primary"
              disabled={!published || disabled}
              title={published ? "与应用对话" : undefined}
              onClick={(event) => {
                event.stopPropagation();
                onChat(app);
              }}
            >
              <Icon name="play" />
              <span>对话</span>
            </button>
          </span>
          <button
            type="button"
            className="sp-soft"
            disabled={disabled}
            title="编辑应用"
            onClick={(event) => {
              event.stopPropagation();
              onEdit(app);
            }}
          >
            <Icon name="edit" />
            <span>编辑</span>
          </button>
        </div>
      </div>
    </article>
  );
}

/**
 * 工作室应用列表：按真实数据渲染全部应用，提供搜索、状态筛选、排序、
 * 发布/撤回/删除与进入编辑/对话入口；不重复渲染顶栏、侧栏与系统公告。
 */
export function StudioWorkspacePage() {
  const navigate = useNavigate();
  const toast = useToast();
  const qc = useQueryClient();

  const [assistants, setAssistants] = useState<Assistant[]>([]);
  const [kbs, setKbs] = useState<KnowledgeBase[]>([]);
  const [models, setModels] = useState<AiModel[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [sortBy, setSortBy] = useState<SortBy>("updated");
  const [sortOpen, setSortOpen] = useState(false);
  const [menuFor, setMenuFor] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<Assistant | null>(null);
  const [deleting, setDeleting] = useState(false);

  /**
   * 加载应用列表、知识库与模型列表。
   * 应用列表失败进入错误态可重试；知识库/模型只用于名称映射，失败时静默降级（显示 ID / 默认模型）。
   */
  const loadData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [list, kbList, modelList] = await Promise.all([
        assistantApi.list(),
        kbApi.list().catch(() => [] as KnowledgeBase[]),
        modelApi.models("LLM").catch(() => [] as AiModel[]),
      ]);
      setAssistants(list);
      setKbs(kbList);
      setModels(modelList);
    } catch (loadError: unknown) {
      setError(errorMessage(loadError, "加载应用列表失败"));
      setAssistants([]);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  // 点击卡片菜单/排序菜单之外区域或按 Esc 时收起，避免菜单悬空。
  useEffect(() => {
    if (!menuFor && !sortOpen) return;
    /** 点击菜单区域之外时关闭所有浮层菜单。 */
    const handlePointerDown = (event: MouseEvent) => {
      const target = event.target;
      if (target instanceof Element && target.closest("[data-sp-menu]")) return;
      setMenuFor(null);
      setSortOpen(false);
    };
    /** Esc 关闭所有浮层菜单。 */
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setMenuFor(null);
        setSortOpen(false);
      }
    };
    document.addEventListener("mousedown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [menuFor, sortOpen]);

  const kbNameById = useMemo(() => new Map(kbs.map((kb) => [kb.id, kb.name])), [kbs]);
  const modelNameById = useMemo(
    () => new Map(models.map((model) => [model.id, model.display_name || model.model_name])),
    [models],
  );

  // 分段上的数量始终基于全部应用（未受搜索/状态筛选影响），便于用户判断筛选范围。
  const counts = useMemo(
    () => ({
      all: assistants.length,
      published: assistants.filter((item) => item.status === "published").length,
      draft: assistants.filter((item) => item.status === "draft").length,
    }),
    [assistants],
  );

  const keyword = query.trim().toLowerCase();

  /** 前端完成搜索、状态筛选与排序；不发起新的后端请求。 */
  const filtered = useMemo(() => {
    const matched = assistants.filter((app) => {
      if (statusFilter !== "all" && app.status !== statusFilter) return false;
      if (!keyword) return true;
      return (
        app.name.toLowerCase().includes(keyword) ||
        (app.description ?? "").toLowerCase().includes(keyword)
      );
    });
    matched.sort((left, right) => {
      if (sortBy === "name") return left.name.localeCompare(right.name, "zh-CN");
      return timeValue(right.updated_at) - timeValue(left.updated_at);
    });
    return matched;
  }, [assistants, keyword, sortBy, statusFilter]);

  const hasActiveFilter = keyword.length > 0 || statusFilter !== "all";
  // 任一发布/撤回/删除请求进行中时锁定卡片操作，防止并发请求互相覆盖列表状态。
  const actionLocked = busyId !== null || deleting;

  /** 操作成功后重新拉取列表；刷新失败时保留本地已更新数据，不回滚成功结果。 */
  const refreshList = async () => {
    // 同步刷新侧栏「最近使用」共享缓存，避免新建/改名/发布/删除后仍显示旧列表。
    void qc.invalidateQueries({ queryKey: ["assistants"] });
    try {
      setAssistants(await assistantApi.list());
    } catch {
      // 静默保留本地状态；下一次手动刷新或重新进入页面会再次校准。
    }
  };

  /** 关闭删除确认弹窗；供 ConfirmDialog 作为稳定回调使用。 */
  const closeConfirm = useCallback(() => setConfirmDelete(null), []);
  /** 关闭卡片菜单。 */
  const closeMenu = useCallback(() => setMenuFor(null), []);

  /** 进入编辑页；有操作进行中时暂不跳转。 */
  const openEdit = (app: Assistant) => {
    if (actionLocked) return;
    navigate(`/studio/app/${app.id}/edit`);
  };

  /** 进入应用对话；草稿在按钮层已禁用，这里再做一次防御。 */
  const openChat = (app: Assistant) => {
    if (actionLocked) return;
    if (app.status !== "published") {
      toast("发布后可用于对话");
      return;
    }
    navigate(`/studio/app/${app.id}/chat`);
  };

  /** 点击卡片空白区进入编辑；按钮、菜单或文本选择时不触发。 */
  const handleOpenCard = (event: ReactMouseEvent<HTMLElement>, appId: string) => {
    const target = event.target;
    if (target instanceof Element && target.closest("button, a, [role='menu'], [data-sp-menu]")) return;
    if (window.getSelection()?.toString()) return;
    if (actionLocked) return;
    navigate(`/studio/app/${appId}/edit`);
  };

  /** 切换某个卡片的「更多」菜单；同时关闭排序菜单。 */
  const handleToggleMenu = (app: Assistant) => {
    setSortOpen(false);
    setMenuFor((previous) => (previous === app.id ? null : app.id));
  };

  /** 发布应用：调用 publish 后同步本地徽标并刷新列表。 */
  const handlePublish = async (target: Assistant) => {
    if (actionLocked) return;
    setBusyId(target.id);
    try {
      const updated = await assistantApi.publish(target.id);
      setAssistants((previous) => previous.map((item) => (item.id === updated.id ? updated : item)));
      await refreshList();
      toast("已发布，可以开始对话");
    } catch (publishError: unknown) {
      toast(errorMessage(publishError, "发布失败"));
    } finally {
      setBusyId(null);
    }
  };

  /** 撤回发布：调用 unpublish 后同步本地徽标并刷新列表。 */
  const handleUnpublish = async (target: Assistant) => {
    if (actionLocked) return;
    setBusyId(target.id);
    try {
      const updated = await assistantApi.unpublish(target.id);
      setAssistants((previous) => previous.map((item) => (item.id === updated.id ? updated : item)));
      await refreshList();
      toast("已撤回为草稿");
    } catch (unpublishError: unknown) {
      toast(errorMessage(unpublishError, "撤回失败"));
    } finally {
      setBusyId(null);
    }
  };

  /** 确认删除应用：成功后关闭弹窗、移除卡片并刷新列表；失败保留弹窗便于重试。 */
  const handleDelete = async () => {
    if (!confirmDelete || actionLocked) return;
    const target = confirmDelete;
    setDeleting(true);
    try {
      await assistantApi.remove(target.id);
      setAssistants((previous) => previous.filter((item) => item.id !== target.id));
      await refreshList();
      setConfirmDelete(null);
      toast("已删除应用");
    } catch (deleteError: unknown) {
      toast(errorMessage(deleteError, "删除失败"));
    } finally {
      setDeleting(false);
    }
  };

  /** 清空搜索与状态筛选，回到全部应用。 */
  const clearFilters = () => {
    setQuery("");
    setStatusFilter("all");
  };

  return (
    <main className="main-scroll sp-workspace">
      <div className="sp-page">
        <header className="sp-head">
          <div className="sp-head-copy">
            <div className="sp-kicker">STUDIO</div>
            <h1>工作室</h1>
            <p>管理你的应用、提示词与知识库绑定；已发布的应用可以直接进入对话。</p>
          </div>
          <div className="sp-head-actions">
            <button type="button" className="sp-btn sp-btn-ghost" onClick={() => navigate("/studio/kb")}>
              <Icon name="book" />
              <span>前往知识库</span>
            </button>
            <button type="button" className="sp-btn sp-btn-primary" onClick={() => navigate("/studio/create")}>
              <Icon name="plus" />
              <span>新建应用</span>
            </button>
          </div>
        </header>

        <section className="sp-toolbar" aria-label="应用搜索、筛选与排序">
          <div className="sp-search">
            <Icon name="search" />
            <input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="搜索应用名称或描述"
              aria-label="搜索应用名称或描述"
              disabled={loading || Boolean(error)}
            />
            {query ? (
              <button
                type="button"
                className="sp-search-clear"
                aria-label="清空搜索"
                onClick={() => setQuery("")}
              >
                <Icon name="x" />
              </button>
            ) : null}
          </div>

          <div className="sp-seg" role="group" aria-label="按发布状态筛选">
            {STATUS_FILTERS.map((option) => (
              <button
                type="button"
                key={option.value}
                className={cn("sp-seg-btn", statusFilter === option.value && "sp-is-active")}
                aria-pressed={statusFilter === option.value}
                onClick={() => setStatusFilter(option.value)}
              >
                {option.label}
                <em>{counts[option.value]}</em>
              </button>
            ))}
          </div>

          <div className="sp-toolbar-spacer" />
          <span className="sp-count">共 {loading ? "…" : error ? "—" : filtered.length} 个</span>

          <div className="sp-sort-wrap" data-sp-menu>
            <button
              type="button"
              className="sp-sort"
              aria-haspopup="menu"
              aria-expanded={sortOpen}
              onClick={() => {
                setSortOpen((previous) => !previous);
                setMenuFor(null);
              }}
            >
              <Icon name={sortBy === "updated" ? "clock" : "layers"} />
              <span>{sortBy === "updated" ? "最近更新" : "名称排序"}</span>
              <Icon name="chevron-down" />
            </button>
            {sortOpen ? (
              <div className="sp-menu sp-sort-menu" role="menu" aria-label="排序方式">
                {SORT_OPTIONS.map((option) => (
                  <button
                    type="button"
                    key={option.value}
                    role="menuitemradio"
                    aria-checked={sortBy === option.value}
                    className="sp-menu-item"
                    onClick={() => {
                      setSortBy(option.value);
                      setSortOpen(false);
                    }}
                  >
                    <Icon name={option.icon} />
                    <span>{option.label}</span>
                    {sortBy === option.value ? <Icon name="check" className="sp-menu-check" /> : null}
                  </button>
                ))}
              </div>
            ) : null}
          </div>
        </section>

        {loading ? (
          <AppGridSkeleton />
        ) : error ? (
          <StatePanel
            icon="alert-triangle"
            tone="error"
            title="应用列表加载失败"
            description={`${error} 请确认后端服务可用后重试。`}
          >
            <button type="button" className="sp-btn sp-btn-primary" onClick={() => void loadData()}>
              <Icon name="refresh" />
              <span>重新加载</span>
            </button>
          </StatePanel>
        ) : assistants.length === 0 ? (
          <StatePanel
            icon="bot"
            title="创建第一个应用"
            description="应用可以绑定知识库、配置提示词与模型参数；发布后即可在工作室中对话。"
          >
            <button type="button" className="sp-btn sp-btn-primary" onClick={() => navigate("/studio/create")}>
              <Icon name="plus" />
              <span>新建应用</span>
            </button>
            <button type="button" className="sp-btn sp-btn-light" onClick={() => navigate("/studio/kb")}>
              <Icon name="book" />
              <span>前往知识库</span>
            </button>
          </StatePanel>
        ) : filtered.length === 0 ? (
          <StatePanel
            icon="search"
            title="没有找到匹配的应用"
            description={
              hasActiveFilter
                ? "当前搜索或筛选条件下没有应用，可以调整关键词与状态筛选，或清空条件查看全部应用。"
                : "暂无可展示的应用，请稍后重试或新建一个应用。"
            }
          >
            {hasActiveFilter ? (
              <button type="button" className="sp-btn sp-btn-light" onClick={clearFilters}>
                <Icon name="refresh" />
                <span>清空筛选</span>
              </button>
            ) : null}
            <button type="button" className="sp-btn sp-btn-primary" onClick={() => navigate("/studio/create")}>
              <Icon name="plus" />
              <span>新建应用</span>
            </button>
          </StatePanel>
        ) : (
          <>
            <div className="sp-app-grid">
              {filtered.map((app) => (
                <StudioAppCard
                  key={app.id}
                  app={app}
                  kbNameById={kbNameById}
                  modelNameById={modelNameById}
                  menuOpen={menuFor === app.id}
                  busy={busyId === app.id}
                  locked={actionLocked}
                  onToggleMenu={handleToggleMenu}
                  onCloseMenu={closeMenu}
                  onOpenCard={handleOpenCard}
                  onChat={openChat}
                  onEdit={openEdit}
                  onPublish={(target) => void handlePublish(target)}
                  onUnpublish={(target) => void handleUnpublish(target)}
                  onAskDelete={(target) => setConfirmDelete(target)}
                />
              ))}
            </div>
            <div className="sp-foot">
              <span className="sp-dot" />
              本地模型已就绪
              <span className="sp-sep">·</span>
              所有应用与知识库数据均保存在内网
            </div>
          </>
        )}
      </div>

      <ConfirmDialog
        open={confirmDelete !== null}
        title={confirmDelete ? `删除应用「${confirmDelete.name || "未命名应用"}」？` : "删除应用？"}
        description="删除后应用无法恢复；已有的应用对话记录会保留，但会与该应用解除关联，无法继续在该应用下对话。"
        confirmText="删除应用"
        cancelText="取消"
        tone="danger"
        icon="trash"
        busy={deleting}
        onCancel={closeConfirm}
        onConfirm={() => void handleDelete()}
      />
    </main>
  );
}
