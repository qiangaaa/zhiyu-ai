import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { useAuth } from "@/hooks/useAuth";
import { assistantApi, collabApi, kbApi, sessionApi } from "@/lib/api";
import { cn, greeting } from "@/lib/utils";
import type {
  Assistant,
  CollabFriendRelation,
  CollabFriendRequestItem,
  KbDocument,
  KnowledgeBase,
} from "@/types";
import "./workshop-home.css";

/** 一天的毫秒数，用于「最近 7 天」窗口与自然日差计算。 */
const DAY_MS = 24 * 60 * 60 * 1000;
/** 「最近动态」默认展示最近 7 天；7 天内无真实动态时回退展示更早记录，避免面板只剩 Agent 示例。 */
const ACTIVITY_WINDOW_DAYS = 7;
/** 最近动态最多展示的真实记录条数；Agent 示例固定追加在末尾。 */
const MAX_REAL_ACTIVITIES = 5;
/** 中文星期表，索引与 Date#getDay 对齐（0 为周日）。 */
const WEEKDAYS = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"] as const;

/**
 * Agent 工作台前端示例数据（集中维护，仅本页展示用）。
 * TODO: 后端 Agent Runner 接入后，用真实任务/设备/待办/动态数据替换本常量，并移除对应的示例文案；
 * 当前不写入后端、不新增虚假的 Agent 聚合接口，界面也不标注“演示”。
 * 任务名称与进度对齐 Agent 工作台现有示例任务（差旅报销核对）。
 */
const AGENT_SAMPLE = {
  devicesOnline: 1,
  tasksRunning: 1,
  recent: { name: "10 月差旅报销核对", progress: "3 / 4 步", time: "20:08" },
  todo: { title: "Agent 待确认", detail: "差旅报销写入文件前等待确认" },
} as const;

/** 工作模块卡片的色调，同时对应卡片图标、光晕与最近记录圆点。 */
type ModuleTone = "studio" | "kb" | "collab" | "agent";
/** 标签色调，与设计稿的绿/蓝/琥珀/紫/灰五种状态对应。 */
type TagTone = "green" | "blue" | "amber" | "violet" | "muted";
/** 动态条目色调，用于时间线圆点与对应模块配色。 */
type ActivityTone = "app" | "kb" | "collab" | "agent";

/** 最近动态条目：文案拆成前缀/加粗主体/后缀，避免使用 dangerouslySetInnerHTML。 */
interface ActivityItem {
  key: string;
  tone: ActivityTone;
  prefix: string;
  strong: string;
  suffix: string;
  timeLabel: string;
  path: string;
  /** 排序与 7 天过滤用的毫秒时间戳；Agent 示例为 0 且固定追加在末尾。 */
  timestamp: number;
}

/** 派生最近动态所需的真实数据集合。 */
interface ActivitySource {
  assistants: Assistant[];
  kbs: KnowledgeBase[];
  docsByKb: Record<string, KbDocument[]>;
  friends: CollabFriendRelation[];
  pendingRequests: CollabFriendRequestItem[];
}

/** 主数据加载失败标记：按模块记录，避免某一接口失败时把其他模块误判为空。 */
interface LoadFailure {
  apps: boolean;
  kbs: boolean;
  collab: boolean;
}

/** 模块卡片统计项。 */
interface ModuleStat {
  value: string;
  label: string;
}

/** 模块卡片最近一条记录。 */
interface ModuleRecent {
  text: string;
  tag: string;
  tone: TagTone;
}

/** 工作模块卡片入参：摘要、最近记录、状态与进入/快捷操作。 */
interface ModuleCardProps {
  tone: ModuleTone;
  icon: string;
  title: string;
  desc: string;
  /** 右上角箭头按钮的文案与无障碍名称。 */
  openLabel: string;
  stats: ModuleStat[];
  /** 最近一条真实记录；为空时展示空态或加载/失败文案。 */
  recent: ModuleRecent | null;
  loading: boolean;
  failed: boolean;
  emptyText: string;
  primaryLabel: string;
  onOpen: () => void;
  /** 底部快捷操作；badge 用于好友请求数量角标。 */
  secondary: { label: string; onClick: () => void; badge?: number };
}

/** 解析后端时间字符串为毫秒时间戳；无法解析时返回 null，避免 Invalid Date 参与排序。 */
function parseTime(value: string | null | undefined): number | null {
  if (!value) return null;
  const time = Date.parse(value);
  return Number.isNaN(time) ? null : time;
}

/** 取本地时区当天 00:00 的时间戳，用于按自然日计算「今天/昨天」。 */
function startOfDayTime(date: Date): number {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
}

/** 计算目标时间距今天相差的自然日数：今天为 0，昨天为 1，未来为负数。 */
function dayOffset(timestamp: number, now: Date): number {
  return Math.round((startOfDayTime(now) - startOfDayTime(new Date(timestamp))) / DAY_MS);
}

/** 两位补零，用于 HH:mm 时间显示。 */
function pad2(value: number): string {
  return String(value).padStart(2, "0");
}

/**
 * 把后端时间格式化为「今天 19:20 / 昨天 19:20 / 12 月 14 日 19:20 / 2025 年 12 月 14 日」。
 * 无法解析时返回「时间未知」，避免页面出现 NaN 或 Invalid Date。
 */
function formatDateTime(value: string | null | undefined, now = new Date()): string {
  const timestamp = parseTime(value);
  if (timestamp === null) return "时间未知";
  const date = new Date(timestamp);
  const clock = `${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
  const offset = dayOffset(timestamp, now);
  if (offset === 0) return `今天 ${clock}`;
  if (offset === 1) return `昨天 ${clock}`;
  if (offset > 1 && offset < ACTIVITY_WINDOW_DAYS) {
    return `${date.getMonth() + 1} 月 ${date.getDate()} 日 ${clock}`;
  }
  if (date.getFullYear() === now.getFullYear()) {
    return `${date.getMonth() + 1} 月 ${date.getDate()} 日`;
  }
  return `${date.getFullYear()} 年 ${date.getMonth() + 1} 月 ${date.getDate()} 日`;
}

/** 动态列表用的紧凑时间：当天显示 HH:mm，昨天显示「昨天」，更早显示月日或年月日。 */
function formatActivityTime(value: string | null | undefined, now = new Date()): string {
  const timestamp = parseTime(value);
  if (timestamp === null) return "";
  const date = new Date(timestamp);
  const offset = dayOffset(timestamp, now);
  if (offset === 0) return `${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
  if (offset === 1) return "昨天";
  if (date.getFullYear() === now.getFullYear()) {
    return `${date.getMonth() + 1} 月 ${date.getDate()} 日`;
  }
  return `${date.getFullYear()}/${date.getMonth() + 1}/${date.getDate()}`;
}

/** 页头日期文案：如「12 月 15 日 · 周二」。 */
function formatTodayLabel(now = new Date()): string {
  return `${now.getMonth() + 1} 月 ${now.getDate()} 日 · ${WEEKDAYS[now.getDay()]}`;
}

/** 统计数字占位：加载中显示「…」，加载失败显示「—」，避免把失败误报成 0。 */
function statText(loading: boolean, failed: boolean, value: number): string {
  if (loading) return "…";
  if (failed) return "—";
  return String(value);
}

/** 按指定时间字段倒序返回新数组；时间缺失的条目排在最后，不修改原数组。 */
function sortByTimeDesc<T>(items: T[], pick: (item: T) => string | null | undefined): T[] {
  return [...items].sort((a, b) => (parseTime(pick(b)) ?? 0) - (parseTime(pick(a)) ?? 0));
}

/** 按 assistant.updated_at 倒序选出最近更新的应用；无应用时返回 null。 */
function pickLatestApp(apps: Assistant[]): Assistant | null {
  let latest: Assistant | null = null;
  let latestTime = -Infinity;
  for (const app of apps) {
    const time = parseTime(app.updated_at) ?? 0;
    if (time > latestTime) {
      latest = app;
      latestTime = time;
    }
  }
  return latest;
}

/**
 * 从真实数据派生最近动态，并追加 Agent 前端示例动态。
 * - 应用：按 updated_at 派生「已发布 / 更新了草稿」；
 * - 知识库：有文档时按最新文档 created_at 派生「新增 N 篇文档」，否则按创建时间派生「创建了知识库」；
 * - 协作：好友关系与待处理好友申请按 created_at 派生；
 * - Agent：Runner 尚未接入，使用文件顶部集中示例（TODO 后续替换）。
 * 真实动态优先取最近 7 天、按时间倒序最多 5 条；若 7 天内没有任何真实动态，
 * 则退回展示最近更新的真实记录（usedFallback=true），避免面板只剩 Agent 示例。
 * Agent 示例固定排在末尾，保证入口可达。
 */
function buildActivities(source: ActivitySource, now = new Date()): { items: ActivityItem[]; usedFallback: boolean } {
  const cutoff = now.getTime() - ACTIVITY_WINDOW_DAYS * DAY_MS;
  const items: ActivityItem[] = [];

  // 应用更新：published 状态展示「已发布」，draft 展示「更新了草稿」；Assistant 无 published_at，以 updated_at 近似。
  for (const app of source.assistants) {
    const time = parseTime(app.updated_at);
    if (time === null) continue;
    items.push({
      key: `app-${app.id}`,
      tone: "app",
      prefix: "",
      strong: app.name,
      suffix: app.status === "published" ? " 已发布" : " 更新了草稿",
      timeLabel: formatActivityTime(app.updated_at, now),
      path: `/studio/app/${app.id}/edit`,
      timestamp: time,
    });
  }

  // 知识库：优先用已拉取的真实文档时间，拉取失败或没有文档时退回知识库创建时间。
  for (const kb of source.kbs) {
    const docs = source.docsByKb[kb.id] ?? [];
    let latestDoc: KbDocument | null = null;
    let latestDocTime = -Infinity;
    for (const doc of docs) {
      const time = parseTime(doc.created_at);
      if (time === null) continue;
      if (time > latestDocTime) {
        latestDoc = doc;
        latestDocTime = time;
      }
    }
    if (latestDoc && latestDocTime !== -Infinity) {
      // 统计「新增 N 篇文档」：优先最近 7 天；若最新文档早于 7 天，则统计它之前 7 天内的文档，
      // 避免回退展示更早记录时出现「新增 0 篇」。
      const countWindowStart = Math.max(cutoff, latestDocTime - ACTIVITY_WINDOW_DAYS * DAY_MS);
      let recentDocCount = 0;
      for (const doc of docs) {
        const time = parseTime(doc.created_at);
        if (time !== null && time >= countWindowStart) recentDocCount += 1;
      }
      items.push({
        key: `kb-docs-${kb.id}`,
        tone: "kb",
        prefix: "",
        strong: kb.name,
        suffix: ` 新增 ${Math.max(1, recentDocCount)} 篇文档`,
        timeLabel: formatActivityTime(latestDoc.created_at, now),
        path: "/studio/kb",
        timestamp: latestDocTime,
      });
      continue;
    }
    const createdTime = parseTime(kb.created_at);
    if (createdTime === null) continue;
    items.push({
      key: `kb-${kb.id}`,
      tone: "kb",
      prefix: "",
      strong: kb.name,
      suffix: " 创建了知识库",
      timeLabel: formatActivityTime(kb.created_at, now),
      path: "/studio/kb",
      timestamp: createdTime,
    });
  }

  // 协作：成为好友与收到好友申请都算真实动态。
  for (const friend of source.friends) {
    const time = parseTime(friend.created_at);
    if (time === null) continue;
    items.push({
      key: `friend-${friend.friendship_id}`,
      tone: "collab",
      prefix: "与 ",
      strong: friend.user.display_name,
      suffix: " 成为好友",
      timeLabel: formatActivityTime(friend.created_at, now),
      path: "/collab/contacts",
      timestamp: time,
    });
  }
  for (const request of source.pendingRequests) {
    const time = parseTime(request.created_at);
    if (time === null) continue;
    items.push({
      key: `request-${request.id}`,
      tone: "collab",
      prefix: "",
      strong: request.from_user.display_name,
      suffix: " 请求添加你为好友",
      timeLabel: formatActivityTime(request.created_at, now),
      path: "/collab/contacts",
      timestamp: time,
    });
  }

  const sortedReal = items.sort((a, b) => b.timestamp - a.timestamp);
  const recentReal = sortedReal.filter((item) => item.timestamp >= cutoff).slice(0, MAX_REAL_ACTIVITIES);
  // 7 天内没有真实动态时回退展示更早的真实记录，避免「最近动态」只剩 Agent 示例。
  const usedFallback = recentReal.length === 0 && sortedReal.length > 0;
  const realForDisplay = usedFallback ? sortedReal.slice(0, MAX_REAL_ACTIVITIES) : recentReal;

  // TODO: Agent Runner 接入后，用真实任务动态替换此示例条目。
  const agentSample: ActivityItem = {
    key: "agent-sample",
    tone: "agent",
    prefix: "",
    strong: AGENT_SAMPLE.recent.name,
    suffix: ` 执行中 ${AGENT_SAMPLE.recent.progress}`,
    timeLabel: AGENT_SAMPLE.recent.time,
    path: "/agent",
    timestamp: 0,
  };

  return { items: [...realForDisplay, agentSample], usedFallback };
}

/**
 * 工作模块卡片：展示模块摘要、最近记录与进入/快捷操作。
 * 加载中与加载失败均展示占位/失败文案，不显示 0 条或假数据；无数据时展示空态。
 */
function ModuleCard({
  tone,
  icon,
  title,
  desc,
  openLabel,
  stats,
  recent,
  loading,
  failed,
  emptyText,
  primaryLabel,
  onOpen,
  secondary,
}: ModuleCardProps) {
  // 最近记录区优先级：加载中 > 加载失败 > 真实最近记录 > 空态。
  const recentText = loading ? "加载中…" : failed ? "数据加载失败" : recent ? recent.text : emptyText;
  const showRecentTag = Boolean(recent) && !loading && !failed;
  return (
    <article className={cn("wh-module-card", tone)}>
      <div className="wh-module-head">
        <span className="wh-module-ico"><Icon name={icon} /></span>
        <div className="wh-module-title-wrap">
          <div className="wh-module-title-row"><h3 className="wh-module-title">{title}</h3></div>
          <p className="wh-module-desc">{desc}</p>
        </div>
        <button
          type="button"
          className="wh-module-arrow"
          onClick={onOpen}
          title={openLabel}
          aria-label={openLabel}
        >
          {/* 复用右箭头并旋转 45°，与设计稿的「↗」进入图标一致（图标库无 arrow-up-right）。 */}
          <Icon name="arrow" size="sm" />
        </button>
      </div>

      <div className="wh-module-stats">
        {stats.map((item) => (
          <span className="wh-stat" key={item.label}><b>{item.value}</b>{item.label}</span>
        ))}
      </div>

      <div className={cn("wh-module-recent", !showRecentTag && "is-empty")}>
        <span className="wh-recent-dot" aria-hidden="true" />
        <span className="wh-recent-text" title={showRecentTag ? recent?.text : undefined}>{recentText}</span>
        {showRecentTag && recent ? <span className={cn("wh-tag", recent.tone)}>{recent.tag}</span> : null}
      </div>

      <div className="wh-module-foot">
        <button type="button" className="wh-link-btn" onClick={onOpen}>
          {primaryLabel}<Icon name="arrow" size="sm" />
        </button>
        <span className="wh-spacer" />
        <button type="button" className="wh-link-btn muted" onClick={secondary.onClick}>
          {secondary.label}
          {secondary.badge && secondary.badge > 0 ? (
            <span className="wh-mini-badge">{secondary.badge > 99 ? "99+" : secondary.badge}</span>
          ) : null}
        </button>
      </div>
    </article>
  );
}

/**
 * 个人工坊工作台（/studio）：星夜主题下的工作台主区。
 * - 顶部问候、日期与「打开工作室 / 新建应用」；
 * - 「继续上次」仅展示最近更新的一个应用（按 assistant.updated_at 取最新）；
 * - 四个工作模块卡片：真实摘要 + 最近记录 + 进入/快捷操作；
 * - 待办事项：真实好友申请 + Agent 示例待确认；
 * - 最近动态：由真实应用/知识库/文档/协作数据派生，Agent 示例集中在文件顶部。
 * 顶栏、模块侧栏、最近使用、系统公告与用户信息由 WorkshopShell 提供，本页不重复渲染。
 */
export function StudioHomePage() {
  const navigate = useNavigate();
  const toast = useToast();
  const { user } = useAuth();

  const [loading, setLoading] = useState(true);
  const [reloadKey, setReloadKey] = useState(0);
  const [failed, setFailed] = useState<LoadFailure>({ apps: false, kbs: false, collab: false });
  const [assistants, setAssistants] = useState<Assistant[]>([]);
  const [kbs, setKbs] = useState<KnowledgeBase[]>([]);
  const [docsByKb, setDocsByKb] = useState<Record<string, KbDocument[]>>({});
  const [friends, setFriends] = useState<CollabFriendRelation[]>([]);
  const [pendingRequests, setPendingRequests] = useState<CollabFriendRequestItem[]>([]);
  /** 最近应用的会话摘要：对话数与最近使用时间；会话接口失败时为 null（界面退回 updated_at）。 */
  const [recentSessions, setRecentSessions] = useState<{ count: number; lastUsedAt: string | null } | null>(null);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setFailed({ apps: false, kbs: false, collab: false });

    /**
     * 并行加载应用、知识库、协作数据；主数据完成后补拉最近应用的会话数与知识库文档，
     * 分别用于「继续上次」的对话数展示和「最近动态」派生。单个模块失败不阻塞其余模块。
     */
    const load = async () => {
      const [appsResult, kbsResult, collabResult] = await Promise.allSettled([
        assistantApi.list(),
        kbApi.list(),
        Promise.all([collabApi.friends(), collabApi.listFriendRequests("incoming")]),
      ]);
      if (!alive) return;

      const apps = appsResult.status === "fulfilled" ? appsResult.value : [];
      const kbList = kbsResult.status === "fulfilled" ? kbsResult.value : [];
      const collab = collabResult.status === "fulfilled" ? collabResult.value : null;
      const nextFailed: LoadFailure = {
        apps: appsResult.status === "rejected",
        kbs: kbsResult.status === "rejected",
        collab: collabResult.status === "rejected",
      };

      // 最近应用按 updated_at 取最新；会话数与最近使用时间只补拉这一个应用，失败则隐藏对话数。
      const latest = pickLatestApp(apps);
      const [docResults, sessions] = await Promise.all([
        // 文档列表用于派生知识库/文档类动态；0 篇文档的知识库不发请求，单个请求失败时退回创建时间。
        Promise.allSettled(
          kbList.map((kb) => (kb.doc_count > 0 ? kbApi.documents(kb.id) : Promise.resolve<KbDocument[]>([]))),
        ),
        latest ? sessionApi.list(latest.id).catch(() => null) : Promise.resolve(null),
      ]);
      if (!alive) return;

      // 按知识库 id 归集文档列表；单个知识库请求失败时不记录，动态派生时退回创建时间。
      const nextDocs: Record<string, KbDocument[]> = {};
      docResults.forEach((result, index) => {
        const kb = kbList[index];
        if (result.status === "fulfilled" && kb) nextDocs[kb.id] = result.value;
      });

      setAssistants(apps);
      setKbs(kbList);
      setDocsByKb(nextDocs);
      // 协作列表按创建时间倒序，卡片/待办/动态都直接取最新一条。
      setFriends(collab ? sortByTimeDesc(collab[0], (item) => item.created_at) : []);
      setPendingRequests(collab ? sortByTimeDesc(collab[1], (item) => item.created_at) : []);
      // 会话按最近活跃倒序，取最近使用时间；接口失败时保持 null，界面退回 updated_at。
      const sortedSessions = sessions ? sortByTimeDesc(sessions, (item) => item.last_active_at) : [];
      setRecentSessions(
        sessions
          ? { count: sortedSessions.length, lastUsedAt: sortedSessions[0]?.last_active_at ?? null }
          : null,
      );
      setFailed(nextFailed);
      setLoading(false);

      const failedLabels: string[] = [];
      if (nextFailed.apps) failedLabels.push("应用");
      if (nextFailed.kbs) failedLabels.push("知识库");
      if (nextFailed.collab) failedLabels.push("协作");
      if (failedLabels.length > 0) {
        toast(`${failedLabels.join("、")}数据加载失败，请稍后重试`);
      }
    };

    void load().catch(() => {
      // allSettled 理论上不会抛错；兜底避免异常时页面永远停在加载态。
      if (!alive) return;
      setFailed({ apps: true, kbs: true, collab: true });
      setLoading(false);
      toast("工作台数据加载失败，请稍后重试");
    });

    return () => { alive = false; };
  }, [reloadKey, toast]);

  /** 触发重新加载（失败态与顶部「重新加载」共用）。 */
  const retryLoad = () => setReloadKey((key) => key + 1);
  /** 打开工作室应用列表。 */
  const openWorkspace = () => navigate("/studio/workspace");
  /** 进入新建应用页面。 */
  const openCreateApp = () => navigate("/studio/create");
  /** 打开知识库模块；「上传文档」也先进入该页再选择知识库上传。 */
  const openKnowledgeBase = () => navigate("/studio/kb");
  /** 打开协作联系人页；好友申请与联系人都在该页处理（现有页面不支持页签深链）。 */
  const openContacts = () => navigate("/collab/contacts");
  /** 打开 Agent 工作台。 */
  const openAgent = () => navigate("/agent");

  /** 最近更新的应用（仅用于「继续上次」与工作室卡片最近记录）。 */
  const latestApp = useMemo(() => pickLatestApp(assistants), [assistants]);
  /** 已发布应用数量，用于工作室卡片摘要。 */
  const publishedCount = useMemo(
    () => assistants.filter((app) => app.status === "published").length,
    [assistants],
  );
  /** 知识库 id → 名称映射，用于应用知识库绑定标签展示。 */
  const kbNames = useMemo<Record<string, string>>(
    () => Object.fromEntries(kbs.map((kb) => [kb.id, kb.name] as const)),
    [kbs],
  );
  /** 知识库总数与文档总数，用于知识库卡片摘要。 */
  const kbSummary = useMemo(
    () => ({
      count: kbs.length,
      docs: kbs.reduce((sum, kb) => sum + (Number.isFinite(kb.doc_count) ? kb.doc_count : 0), 0),
    }),
    [kbs],
  );
  /** 最近创建的知识库，用于知识库卡片最近记录。 */
  const latestKb = useMemo(
    () => sortByTimeDesc(kbs, (kb) => kb.created_at)[0] ?? null,
    [kbs],
  );
  /** 最近应用绑定的知识库（按 kb_ids 顺序映射，未知 id 忽略，用于名称展示与去重 key）。 */
  const latestKbBindings = useMemo(() => {
    if (!latestApp) return [];
    return latestApp.kb_ids.flatMap((id) => {
      const name = kbNames[id];
      return name ? [{ id, name }] : [];
    });
  }, [latestApp, kbNames]);
  /** 最近应用关联的知识库数量：知识库列表加载成功时以映射结果为准，失败时退回 kb_ids 数量。 */
  const boundKbCount = failed.kbs ? (latestApp?.kb_ids.length ?? 0) : latestKbBindings.length;
  /** 最近一条待处理好友申请（列表已按创建时间倒序）。 */
  const latestRequest = pendingRequests[0] ?? null;
  /** 最近成为好友的联系人（列表已按创建时间倒序）。 */
  const latestFriend = friends[0] ?? null;
  /** 最近动态：优先最近 7 天的真实记录，7 天内为空时回退更早记录，并追加 Agent 示例。 */
  const activityData = useMemo(
    () => buildActivities({ assistants, kbs, docsByKb, friends, pendingRequests }),
    [assistants, kbs, docsByKb, friends, pendingRequests],
  );
  /** 最近动态列表（真实记录 + Agent 示例）。 */
  const activities = activityData.items;
  /** 动态面板说明：正常为最近 7 天；回退展示更早记录时明确告知，避免文案与数据不符。 */
  const activityNote = activityData.usedFallback ? "最近 7 天无更新，展示更早记录" : "仅展示最近 7 天";

  /** 各模块卡片的最近一条记录；加载/失败时由卡片内部优先展示占位文案。 */
  const studioRecent: ModuleRecent | null = latestApp
    ? {
        text: latestApp.name,
        tag: latestApp.status === "published" ? "已发布" : "草稿",
        tone: latestApp.status === "published" ? "green" : "muted",
      }
    : null;
  const kbRecent: ModuleRecent | null = latestKb
    ? { text: latestKb.name, tag: `${latestKb.doc_count} 篇文档`, tone: "blue" }
    : null;
  const collabRecent: ModuleRecent | null = latestRequest
    ? { text: `${latestRequest.from_user.display_name} 请求添加你为好友`, tag: "待处理", tone: "amber" }
    : latestFriend
      ? { text: `与 ${latestFriend.user.display_name} 成为好友`, tag: "好友", tone: "violet" }
      : null;

  /** 待办数量：真实待处理好友申请 + 1 条 Agent 示例待办。 */
  const todoCount = pendingRequests.length + 1;
  /** 任一模块加载失败时，在工作模块标题右侧提供统一重试入口。 */
  const hasFailure = failed.apps || failed.kbs || failed.collab;
  /** 页头问候语中的用户显示名；用户信息未就绪时使用中性称呼。 */
  const displayName = user?.display_name?.trim() || "朋友";
  /** 页头日期与星期，例如「12 月 15 日 · 周二」。 */
  const todayLabel = formatTodayLabel();

  /** 继续最近应用的对话；草稿应用不可对话，按钮同时处于禁用态。 */
  const openContinueChat = () => {
    if (!latestApp || latestApp.status !== "published") return;
    navigate(`/studio/app/${latestApp.id}/chat`);
  };
  /** 进入最近应用的编辑页。 */
  const openEditLatestApp = () => {
    if (!latestApp) return;
    navigate(`/studio/app/${latestApp.id}/edit`);
  };

  return (
    <main className="workshop-home" aria-label="个人工坊工作台">
      <div className="wh-inner">
        {/* 页头：问候 + 日期 + 主操作 */}
        <header className="wh-head">
          <div className="wh-head-copy">
            <div className="wh-kicker">PERSONAL WORKSPACE</div>
            <h1>{greeting()}，{displayName}</h1>
            <p>{todayLabel} · 继续上次的工作，或从下面的模块开始。</p>
          </div>
          <div className="wh-head-actions">
            <button type="button" className="wh-btn ghost" onClick={openWorkspace}>
              <Icon name="bot" size="sm" />打开工作室
            </button>
            <button type="button" className="wh-btn primary" onClick={openCreateApp}>
              <Icon name="plus" size="sm" />新建应用
            </button>
          </div>
        </header>

        {/* 继续上次：仅展示最近更新（assistant.updated_at）的一个应用 */}
        {loading ? (
          <section className="wh-continue wh-continue-loading" aria-label="正在加载最近应用" aria-busy="true">
            <span className="wh-continue-ico"><Icon name="bot" /></span>
            <div className="wh-continue-copy">
              <div className="wh-continue-kicker"><Icon name="clock" size="sm" />继续上次</div>
              <div className="wh-skeleton wh-skeleton-title" aria-hidden="true" />
              <div className="wh-skeleton wh-skeleton-line" aria-hidden="true" />
            </div>
          </section>
        ) : failed.apps ? (
          <section className="wh-continue wh-continue-error" aria-label="最近应用加载失败">
            <span className="wh-continue-ico"><Icon name="alert-triangle" /></span>
            <div className="wh-continue-copy">
              <div className="wh-continue-kicker"><Icon name="clock" size="sm" />继续上次</div>
              <h2 className="wh-continue-title">最近应用加载失败</h2>
              <p className="wh-continue-desc">请确认后端服务可用后重新加载；其他模块的数据可能仍可正常使用。</p>
            </div>
            <div className="wh-continue-actions">
              <button type="button" className="wh-btn ghost" onClick={retryLoad}>
                <Icon name="refresh" size="sm" />重新加载
              </button>
            </div>
          </section>
        ) : latestApp ? (
          <section className="wh-continue" aria-label="继续上次">
            <span className="wh-continue-ico"><Icon name="bot" /></span>
            <div className="wh-continue-copy">
              <div className="wh-continue-kicker"><Icon name="clock" size="sm" />继续上次</div>
              <div className="wh-continue-title-row">
                <h2 className="wh-continue-title" title={latestApp.name}>{latestApp.name}</h2>
                <span className={cn("wh-tag", latestApp.status === "published" ? "green" : "muted")}>
                  {latestApp.status === "published" ? "已发布" : "草稿"}
                </span>
                {latestKbBindings.slice(0, 2).map((binding) => (
                  <span className="wh-tag blue" key={binding.id} title={binding.name}>
                    关联 {binding.name}
                  </span>
                ))}
                {latestKbBindings.length > 2 ? (
                  <span
                    className="wh-tag muted"
                    title={latestKbBindings.slice(2).map((binding) => binding.name).join("、")}
                  >
                    +{latestKbBindings.length - 2}
                  </span>
                ) : null}
              </div>
              <div className="wh-continue-meta">
                {/* 有会话时展示真实最近使用时间；会话接口失败或无会话时退回应用更新时间。 */}
                <span>
                  {recentSessions?.lastUsedAt
                    ? `上次使用 ${formatDateTime(recentSessions.lastUsedAt)}`
                    : `上次更新 ${formatDateTime(latestApp.updated_at)}`}
                </span>
                {recentSessions !== null ? (
                  <>
                    <span className="wh-sep" aria-hidden="true">·</span>
                    <span>{recentSessions.count} 段对话</span>
                  </>
                ) : null}
                <span className="wh-sep" aria-hidden="true">·</span>
                <span>{boundKbCount > 0 ? `${boundKbCount} 个知识库` : "未绑定知识库"}</span>
              </div>
              {latestApp.status !== "published" ? (
                <div className="wh-continue-hint">
                  <Icon name="alert-triangle" size="sm" />草稿应用暂不可对话，请先编辑并发布后再继续对话。
                </div>
              ) : null}
            </div>
            <div className="wh-continue-actions">
              <button type="button" className="wh-btn ghost" onClick={openEditLatestApp}>
                <Icon name="edit" size="sm" />编辑应用
              </button>
              <button
                type="button"
                className="wh-btn primary"
                onClick={openContinueChat}
                disabled={latestApp.status !== "published"}
                title={latestApp.status !== "published" ? "草稿应用发布后才能对话" : undefined}
              >
                <Icon name="message" size="sm" />继续对话
              </button>
            </div>
          </section>
        ) : (
          <section className="wh-continue wh-continue-empty" aria-label="创建第一个应用">
            <span className="wh-continue-ico"><Icon name="plus" /></span>
            <div className="wh-continue-copy">
              <div className="wh-continue-kicker"><Icon name="clock" size="sm" />开始使用</div>
              <h2 className="wh-continue-title">创建第一个应用</h2>
              <p className="wh-continue-desc">写一段提示词、选择模型并绑定知识库，就能拥有一个专属的 AI 应用。</p>
            </div>
            <div className="wh-continue-actions">
              <button type="button" className="wh-btn ghost" onClick={openWorkspace}>
                <Icon name="bot" size="sm" />打开工作室
              </button>
              <button type="button" className="wh-btn primary" onClick={openCreateApp}>
                <Icon name="plus" size="sm" />新建应用
              </button>
            </div>
          </section>
        )}

        {/* 工作模块：真实摘要 + 最近记录 + 进入/快捷操作 */}
        <div className="wh-section-head">
          <h2>工作模块<span className="wh-section-sub">工作室、知识库、协作与 Agent 都在个人工坊里</span></h2>
          {!loading && hasFailure ? (
            <button type="button" className="wh-retry" onClick={retryLoad}>
              <Icon name="refresh" size="sm" />重新加载
            </button>
          ) : null}
        </div>

        <div className="wh-module-grid">
          {/* 工作室：应用数、已发布数、最近更新应用 */}
          <ModuleCard
            tone="studio"
            icon="bot"
            title="工作室"
            desc="应用、助手与对话"
            openLabel="进入工作室"
            stats={[
              { value: statText(loading, failed.apps, assistants.length), label: "个应用" },
              { value: statText(loading, failed.apps, publishedCount), label: "个已发布" },
            ]}
            recent={studioRecent}
            loading={loading}
            failed={failed.apps}
            emptyText="还没有应用，创建后会显示在这里"
            primaryLabel="进入工作室"
            onOpen={openWorkspace}
            secondary={{ label: "新建应用", onClick: openCreateApp }}
          />

          {/* 知识库：知识库数、文档数、最近创建的知识库 */}
          <ModuleCard
            tone="kb"
            icon="book"
            title="知识库"
            desc="文档、检索与共享"
            openLabel="进入知识库"
            stats={[
              { value: statText(loading, failed.kbs, kbSummary.count), label: "个知识库" },
              { value: statText(loading, failed.kbs, kbSummary.docs), label: "篇文档" },
            ]}
            recent={kbRecent}
            loading={loading}
            failed={failed.kbs}
            emptyText="还没有知识库，上传文档后会显示在这里"
            primaryLabel="进入知识库"
            onOpen={openKnowledgeBase}
            secondary={{ label: "上传文档", onClick: openKnowledgeBase }}
          />

          {/* 协作：好友数、待处理申请、最近申请/好友 */}
          <ModuleCard
            tone="collab"
            icon="users"
            title="协作"
            desc="好友、消息与联系人"
            openLabel="进入协作"
            stats={[
              { value: statText(loading, failed.collab, friends.length), label: "位好友" },
              { value: statText(loading, failed.collab, pendingRequests.length), label: "条待处理" },
            ]}
            recent={collabRecent}
            loading={loading}
            failed={failed.collab}
            emptyText="还没有好友，去协作搜索同事"
            primaryLabel="联系人"
            onOpen={openContacts}
            secondary={{
              label: "好友请求",
              onClick: openContacts,
              badge: pendingRequests.length > 0 ? pendingRequests.length : undefined,
            }}
          />

          {/* Agent 工作台：Runner 未接入，使用文件顶部 AGENT_SAMPLE 示例数据 */}
          <ModuleCard
            tone="agent"
            icon="layers"
            title="Agent 工作台"
            desc="任务、设备与执行"
            openLabel="打开 Agent 工作台"
            stats={[
              { value: String(AGENT_SAMPLE.devicesOnline), label: "台设备在线" },
              { value: String(AGENT_SAMPLE.tasksRunning), label: "个任务执行中" },
            ]}
            recent={{
              text: AGENT_SAMPLE.recent.name,
              tag: AGENT_SAMPLE.recent.progress,
              tone: "amber",
            }}
            loading={false}
            failed={false}
            emptyText=""
            primaryLabel="打开工作台"
            onOpen={openAgent}
            secondary={{ label: "新建任务", onClick: openAgent }}
          />
        </div>

        {/* 待办事项 + 最近动态 */}
        <div className="wh-bottom-grid">
          <section className="wh-panel" aria-labelledby="wh-todo-heading">
            <div className="wh-panel-head">
              <h3 id="wh-todo-heading">待办事项</h3>
              <span className="wh-count" title={`${todoCount} 项待处理`}>{todoCount}</span>
              {pendingRequests.length > 0 ? (
                <button type="button" className="wh-panel-more" onClick={openContacts}>
                  查看好友申请<Icon name="arrow" size="sm" />
                </button>
              ) : loading ? (
                <span className="wh-panel-note">加载中…</span>
              ) : failed.collab ? (
                <span className="wh-panel-note">好友申请加载失败</span>
              ) : (
                <span className="wh-panel-note">暂无好友申请</span>
              )}
            </div>

            <div className="wh-todo-list">
              {/* 真实待处理好友申请，逐条展示并可点击进入协作页处理 */}
              {pendingRequests.map((request) => (
                <button
                  type="button"
                  className="wh-todo-row"
                  key={request.id}
                  onClick={openContacts}
                  title={`查看 ${request.from_user.display_name} 的好友申请`}
                >
                  <span className="wh-todo-ico collab"><Icon name="users" size="sm" /></span>
                  <span className="wh-todo-copy">
                    <span className="wh-todo-title">好友申请<span className="wh-tag amber">待处理</span></span>
                    <span className="wh-todo-sub">{request.from_user.display_name} 请求添加你为好友</span>
                  </span>
                  <span className="wh-todo-arrow"><Icon name="chevron-right" size="sm" /></span>
                </button>
              ))}
              {failed.collab && !loading && pendingRequests.length === 0 ? (
                <div className="wh-panel-empty">好友申请加载失败，可点击「重新加载」重试。</div>
              ) : null}
              {/* Agent 待确认：前端示例，TODO 待 Runner 接入后替换 */}
              <button
                type="button"
                className="wh-todo-row"
                onClick={openAgent}
                title="打开 Agent 工作台"
              >
                <span className="wh-todo-ico agent"><Icon name="sparkles" size="sm" /></span>
                <span className="wh-todo-copy">
                  <span className="wh-todo-title">{AGENT_SAMPLE.todo.title}</span>
                  <span className="wh-todo-sub">{AGENT_SAMPLE.todo.detail}</span>
                </span>
                <span className="wh-todo-arrow"><Icon name="chevron-right" size="sm" /></span>
              </button>
            </div>
          </section>

          <section className="wh-panel" aria-labelledby="wh-activity-heading">
            <div className="wh-panel-head">
              <h3 id="wh-activity-heading">最近动态</h3>
              <span className="wh-panel-note">{activityNote}</span>
            </div>
            {activities.length === 0 ? (
              <div className="wh-panel-empty">还没有可展示的动态</div>
            ) : (
              <div className="wh-activity-list">
                {activities.map((item) => (
                  <button
                    type="button"
                    key={item.key}
                    className={cn("wh-activity-row", item.tone)}
                    onClick={() => navigate(item.path)}
                  >
                    <span className="wh-activity-dot" aria-hidden="true" />
                    <span className="wh-activity-copy">{item.prefix}<b>{item.strong}</b>{item.suffix}</span>
                    <span className="wh-activity-time">{item.timeLabel}</span>
                  </button>
                ))}
              </div>
            )}
          </section>
        </div>
      </div>
    </main>
  );
}
