import { useNavigate } from "react-router-dom";
import { Icon } from "@/components/ui/Icon";
import { useAuth } from "@/hooks/useAuth";
import { firstChar } from "@/lib/utils";

/** 新工作空间侧栏底部的用户信息与设置入口。 */
export function SidebarUser() {
  const navigate = useNavigate();
  const { user } = useAuth();

  return (
    <div className="ws-user">
      <span className="ws-user-avatar">{firstChar(user?.display_name)}</span>
      <div className="ws-user-copy">
        <div className="ws-user-name">{user?.display_name ?? "未登录"}</div>
        <div className="ws-user-sub">个人空间 · 本地运行</div>
      </div>
      <button type="button" className="ws-user-settings" title="设置" aria-label="打开设置" onClick={() => navigate("/settings")}>
        <Icon name="settings" size="sm" />
      </button>
    </div>
  );
}
