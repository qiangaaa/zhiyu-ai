import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { firstChar } from "@/lib/utils";
import { useAuth } from "@/hooks/useAuth";

export function AvatarMenu() {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const navigate = useNavigate();
  const toast = useToast();
  const { user, logout } = useAuth();
  useEffect(() => {
    const close = (event: MouseEvent) => { if (!root.current?.contains(event.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);
  const go = (path: string) => { setOpen(false); navigate(path); };
  const signOut = async () => {
    try { await logout(); navigate("/login", { replace: true }); }
    catch { toast("退出失败，请稍后重试"); }
  };
  return <div className="avatar-menu-wrap" ref={root}>
    <button className="avatar" aria-label="打开用户菜单" onClick={() => setOpen(!open)}>{firstChar(user?.display_name)}</button>
    {open && <div className="avatar-menu">
      <div className="am-head"><b>{user?.display_name}</b><span>{user?.username}</span></div>
      {user?.role === "admin" && <button onClick={() => go("/admin/users")}><Icon name="shield" size="sm" />用户管理</button>}
      {user?.role === "admin" && <button onClick={() => go("/admin/notices")}><Icon name="bell" size="sm" />系统公告</button>}
      <button onClick={() => go("/account")}><Icon name="user" size="sm" />用户中心</button>
      <button onClick={() => go("/settings")}><Icon name="settings" size="sm" />设置</button>
      <button onClick={signOut}><Icon name="logout" size="sm" />退出登录</button>
    </div>}
  </div>;
}
