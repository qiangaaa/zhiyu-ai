import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Outlet, useLocation, useNavigate } from "react-router-dom";
import { Icon } from "@/components/ui/Icon";
import { SidebarNotice } from "./SidebarNotice";
import { SidebarUser } from "./SidebarUser";
import { WorkspaceTopbar } from "./WorkspaceTopbar";
import { assistantApi, collabApi, kbApi } from "@/lib/api";
import { cn } from "@/lib/utils";

interface ModuleNav {
  key: "home" | "studio" | "kb" | "collab" | "agent";
  label: string;
  icon: string;
  path: string;
}

interface RecentEntry {
  key: string;
  label: string;
  meta: string;
  icon: string;
  tone: "app" | "kb";
  path: string;
}

const MODULE_NAV: ModuleNav[] = [
  { key: "home", label: "工作台", icon: "home", path: "/studio" },
  { key: "studio", label: "工作室", icon: "bot", path: "/studio/workspace" },
  { key: "kb", label: "知识库", icon: "book", path: "/studio/kb" },
  { key: "collab", label: "协作", icon: "users", path: "/collab/contacts" },
  { key: "agent", label: "Agent 工作台", icon: "spark", path: "/agent" },
];

/** 个人工坊侧栏折叠状态在浏览器本地保存，页面之间与刷新后保持用户选择。 */
const WORKSHOP_SIDEBAR_STORAGE_KEY = "zhiyu.workshop.sidebar-collapsed";

/** 读取侧栏初始状态：应用对话始终自动收起，其余页面沿用上次手动选择（默认展开）。 */
function readWorkshopSidebarCollapsed(isAppChat: boolean): boolean {
  if (isAppChat) return true;
  try {
    const stored = window.localStorage.getItem(WORKSHOP_SIDEBAR_STORAGE_KEY);
    if (stored === "1") return true;
    if (stored === "0") return false;
  } catch {
    // 浏览器禁用本地存储时退回默认展开，不影响手动按钮使用。
  }
  return false;
}

/** 根据路由判断当前所在模块，用于侧栏高亮。 */
function resolveSection(pathname: string): ModuleNav["key"] {
  if (pathname === "/studio") return "home";
  if (pathname.startsWith("/studio/kb")) return "kb";
  if (pathname.startsWith("/collab")) return "collab";
  if (pathname.startsWith("/agent")) return "agent";
  return "studio";
}

/** 个人工坊及模块页的统一外壳：顶栏 + 深色模块侧栏 + 内容区。 */
export function WorkshopShell() {
  const location = useLocation();
  const navigate = useNavigate();
  const section = resolveSection(location.pathname);
  /** 应用对话页自动收起最左侧工作空间侧栏；其余个人工坊页面沿用用户手动选择。 */
  const isAppChat = /^\/studio\/app\/[^/]+\/chat\/?$/.test(location.pathname);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => readWorkshopSidebarCollapsed(isAppChat));

  // 进入应用对话自动收起；离开时保留当前状态，由用户通过“>”/“<”手动展开或收起。
  useEffect(() => {
    if (isAppChat) setSidebarCollapsed(true);
  }, [isAppChat, location.pathname]);

  // 手动选择在页面间与刷新后保持；localStorage 不可用时静默退化。
  useEffect(() => {
    try {
      window.localStorage.setItem(WORKSHOP_SIDEBAR_STORAGE_KEY, sidebarCollapsed ? "1" : "0");
    } catch {
      // 忽略隐私模式/存储配额导致的异常。
    }
  }, [sidebarCollapsed]);

  // 应用对话中打开/新建会话时，AppChatPage 通知外壳重新收拢最左侧栏。
  useEffect(() => {
    const collapse = () => setSidebarCollapsed(true);
    window.addEventListener("zhiyu:collapse-workshop-sidebar", collapse);
    return () => window.removeEventListener("zhiyu:collapse-workshop-sidebar", collapse);
  }, []);
  // 与工作台/知识库页共用 React Query 缓存：应用新增、改名、发布、删除或知识库变化后会同步刷新侧栏。
  const assistantsQuery = useQuery({ queryKey: ["assistants"], queryFn: () => assistantApi.list() });
  const kbsQuery = useQuery({ queryKey: ["kbs"], queryFn: kbApi.list });
  const incomingRequestsQuery = useQuery({
    queryKey: ["collab-incoming-requests"],
    queryFn: () => collabApi.listFriendRequests("incoming"),
  });
  const pendingRequests = incomingRequestsQuery.data?.length ?? 0;

  /** 由真实应用/知识库列表派生最近使用：最近更新的两个应用 + 最近创建的两个知识库。 */
  const recentItems = useMemo(() => {
    const appEntries: RecentEntry[] = [...(assistantsQuery.data ?? [])]
      .sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))
      .slice(0, 2)
      .map((app) => ({
        key: `app-${app.id}`,
        label: app.name,
        meta: `应用 · ${new Date(app.updated_at).toLocaleDateString("zh-CN")}`,
        icon: "bot",
        tone: "app",
        path: `/studio/app/${app.id}/edit`,
      }));
    const kbEntries: RecentEntry[] = [...(kbsQuery.data ?? [])]
      .sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))
      .slice(0, 2)
      .map((kb) => ({
        key: `kb-${kb.id}`,
        label: kb.name,
        meta: `知识库 · ${kb.doc_count} 篇文档`,
        icon: "book",
        tone: "kb",
        path: `/studio/kb?kb=${kb.id}`,
      }));
    return [...appEntries, ...kbEntries].slice(0, 4);
  }, [assistantsQuery.data, kbsQuery.data]);

  return (
    <div className="ws-app">
      <WorkspaceTopbar mode="workshop" />
      <div className={cn("ws-shell", sidebarCollapsed && "ws-shell-sidebar-collapsed")}>
        <aside className="ws-sidebar">
          <div className="ws-side-inner">
            <div className="ws-side-head">
              <span className="ws-side-title">工作空间</span>
              <div className="ws-side-head-right">
                <span className="ws-side-local"><span className="dot" />本地运行</span>
                <button
                  type="button"
                  className="ws-sidebar-collapse"
                  aria-label="收起工作空间侧栏"
                  title="收起侧栏"
                  onClick={() => setSidebarCollapsed(true)}
                >
                  <Icon name="chevron-right" />
                </button>
              </div>
            </div>
            <nav className="ws-module-nav" aria-label="个人工坊模块">
              {MODULE_NAV.map((item) => (
                <button
                  type="button"
                  key={item.key}
                  className={cn("ws-module-item", section === item.key && "active")}
                  aria-current={section === item.key ? "page" : undefined}
                  onClick={() => navigate(item.path)}
                >
                  <span className="ws-module-ico"><Icon name={item.icon} size="sm" /></span>
                  <span className="ws-module-name">{item.label}</span>
                  {item.key === "collab" && pendingRequests > 0 ? <span className="ws-module-badge">{pendingRequests}</span> : null}
                </button>
              ))}
            </nav>

            <div className="ws-side-sep" />

            <div className="ws-recent-head">最近使用</div>
            <div className="ws-recent-list">
              {recentItems.length === 0 ? (
                <div className="ws-recent-empty">还没有最近使用的应用或知识库</div>
              ) : recentItems.map((item) => (
                <button type="button" key={item.key} className={cn("ws-recent-item", item.tone)} onClick={() => navigate(item.path)}>
                  <span className="ws-recent-ico"><Icon name={item.icon} size="sm" /></span>
                  <span className="ws-recent-copy">
                    <span className="ws-recent-title">{item.label}</span>
                    <span className="ws-recent-meta">{item.meta}</span>
                  </span>
                  <span className="ws-recent-more"><Icon name="chevron-right" size="sm" /></span>
                </button>
              ))}
            </div>

            <div className="ws-side-bottom">
              <SidebarNotice />
              <SidebarUser />
            </div>
          </div>
        </aside>
        <div className={cn("ws-content", (section === "collab" || section === "agent") && "ws-content-legacy")}>
          {sidebarCollapsed ? (
            <button
              type="button"
              className="ws-sidebar-expand"
              aria-label="展开工作空间侧栏"
              title="展开侧栏"
              onClick={() => setSidebarCollapsed(false)}
            >
              <Icon name="chevron-right" />
            </button>
          ) : null}
          {/* 页面内容在个人工坊内容区内统一承载；侧栏收起后由外层限制最大宽度并居中，避免页面被横向拉长。 */}
          <div className="ws-content-frame">
            <Outlet />
          </div>
        </div>
      </div>
    </div>
  );
}
