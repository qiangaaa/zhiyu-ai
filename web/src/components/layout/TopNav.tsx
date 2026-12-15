import { useLocation, useNavigate } from "react-router-dom";
import { AvatarMenu } from "./AvatarMenu";
import { Brand } from "./Brand";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { FEATURES } from "@/config/features";
import { cn } from "@/lib/utils";
import { useUiStore } from "@/stores/uiStore";

interface NavItem { label: string; icon: string; path?: string; match?: (p: string) => boolean; action?: () => void; badge?: number }

export function TopNav() {
  const location = useLocation();
  const navigate = useNavigate();
  const toast = useToast();
  const setGeneralHistoryOpen = useUiStore((s) => s.setGeneralHistoryOpen);
  const path = location.pathname;
  const studio = path.startsWith("/studio");
  // B4：设置/用户中心也保留主导航三件套，避免进去后没有任何回工作室的入口。
  const mainNav: NavItem[] = [
    { label: "首页", icon: "home", path: "/studio", match: (p) => p === "/studio" },
    { label: "工作室", icon: "bot", path: "/studio/workspace", match: (p) => p.startsWith("/studio/workspace") || p === "/studio/create" },
    { label: "知识库", icon: "book", path: "/studio/kb", match: (p) => p.startsWith("/studio/kb") },
    ...(FEATURES.collab ? [{ label: "协作", icon: "users", path: "/collab", match: (p: string) => p.startsWith("/collab"), badge: 2 }] : []),
    ...(FEATURES.agent ? [{ label: "Agent 工作台", icon: "spark", path: "/agent", match: (p: string) => p.startsWith("/agent") }] : []),
  ];
  const items: NavItem[] = studio ? mainNav : path === "/chat" ? [
    { label: "通用对话", icon: "spark", path: "/chat" },
    // F2：顶部「历史」与页内「查看历史记录」都打开同一个历史弹窗。
    { label: "历史", icon: "clock", action: () => setGeneralHistoryOpen(true) },
  ] : path === "/account" ? [
    ...mainNav,
    { label: "用户中心", icon: "user", path: "/account" },
  ] : [
    ...mainNav,
    { label: "设置", icon: "settings", path: "/settings" },
  ];
  const badge = studio ? "本地模型" : path === "/settings" ? "本地配置" : path === "/account" ? "本地离线运行" : "本地模型";
  return <header className="top-nav">
    <Brand /><span className="nav-divider" />
    {items.map((item) => <button key={item.label} className={cn("top-nav-item", (item.match ? item.match(path) : item.path === path) && "active")} onClick={() => item.path ? navigate(item.path) : item.action?.()}><Icon name={item.icon} size="sm" /><span>{item.label}</span>{item.badge ? <span className="nav-count">{item.badge}</span> : null}</button>)}
    <div className="nav-right">
      <span className="offline-badge">{badge}</span>
      {studio && <div className="nav-search"><Icon name="search" size="sm" /><input placeholder="搜索助手、知识库或文档" onKeyDown={(e) => { if (e.key === "Enter") toast("全局搜索将在后续阶段开放"); }} /></div>}
      {studio && <button className="icon-btn" title="通知" onClick={() => toast("暂无新通知")}><Icon name="bell" /></button>}
      <button className="icon-btn" title="切换系统" onClick={() => navigate("/portal")}><Icon name="grid" /></button>
      <AvatarMenu />
    </div>
  </header>;
}
