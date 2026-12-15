import { useNavigate } from "react-router-dom";
import { AvatarMenu } from "./AvatarMenu";
import { Icon } from "@/components/ui/Icon";
import { cn } from "@/lib/utils";

interface WorkspaceTopbarProps {
  /** chat：通用对话顶栏；workshop：个人工坊及模块顶栏。 */
  mode: "chat" | "workshop";
}

/** 新工作空间的统一顶栏：通用对话只露出个人工坊入口，工坊露出通用对话返回入口。 */
export function WorkspaceTopbar({ mode }: WorkspaceTopbarProps) {
  const navigate = useNavigate();

  /** 打开系统公告弹窗；公告卡片组件监听该事件。 */
  const openNotices = () => {
    window.dispatchEvent(new Event("zhiyu:open-notices"));
  };

  return (
    <header className={cn("ws-topbar", mode === "chat" && "ws-topbar-chat")}>
      <div className="ws-brand">
        <span className="ws-brand-mark"><Icon name="spark" size="sm" /></span>
        <span>翊鸣</span>
      </div>
      <span className="ws-nav-divider" />
      <nav className="ws-nav" aria-label="个人工作空间">
        {mode === "workshop" ? (
          <button type="button" className="ws-nav-item ws-back" onClick={() => navigate("/chat")}>
            <Icon name="arrow-left" size="sm" />通用对话
          </button>
        ) : null}
        <button
          type="button"
          className={cn("ws-nav-item", mode === "workshop" && "active")}
          onClick={() => navigate("/studio")}
        >
          <Icon name="home" size="sm" />个人工坊
        </button>
      </nav>
      <div className="ws-nav-right">
        <span className="ws-status-pill"><span className="ws-status-dot" />本地模型</span>
        <button type="button" className="ws-icon-btn has-dot" title="通知" aria-label="查看系统公告" onClick={openNotices}>
          <Icon name="bell" size="sm" />
        </button>
        <AvatarMenu />
      </div>
    </header>
  );
}
