import { useLocation, useNavigate } from "react-router-dom";
import { AvatarMenu } from "./AvatarMenu";
import { Brand } from "./Brand";
import { Icon } from "@/components/ui/Icon";
import { cn } from "@/lib/utils";

interface NavItem {
  label: string;
  icon: string;
  path: string;
}

/** 管理/设置页的简化顶栏：保留通用对话与个人工坊入口，移除旧模块导航和切换系统。 */
export function TopNav() {
  const location = useLocation();
  const navigate = useNavigate();
  const path = location.pathname;

  const current: NavItem[] = path.startsWith("/admin")
    ? [{ label: "管理后台", icon: "shield", path }]
    : path === "/account"
      ? [{ label: "用户中心", icon: "user", path: "/account" }]
      : [{ label: "设置", icon: "settings", path: "/settings" }];

  const links: NavItem[] = [
    { label: "通用对话", icon: "message", path: "/chat" },
    { label: "个人工坊", icon: "home", path: "/studio" },
    ...current,
  ];

  return <header className="top-nav">
    <Brand /><span className="nav-divider" />
    {links.map((item) => (
      <button
        key={`${item.label}-${item.path}`}
        className={cn("top-nav-item", item.path === path && "active")}
        onClick={() => navigate(item.path)}
      >
        <Icon name={item.icon} size="sm" /><span>{item.label}</span>
      </button>
    ))}
    <div className="nav-right">
      <span className="offline-badge">本地模型</span>
      <button
        className="icon-btn"
        title="查看通知"
        aria-label="查看通知"
        onClick={() => navigate("/settings#set-notify")}
      >
        <Icon name="bell" />
      </button>
      <AvatarMenu />
    </div>
  </header>;
}
