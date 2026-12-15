import { useNavigate } from "react-router-dom";
import { AvatarMenu } from "@/components/layout/AvatarMenu";
import { Brand } from "@/components/layout/Brand";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { useAuth } from "@/hooks/useAuth";
import { greeting } from "@/lib/utils";

export function PortalPage() {
  const navigate = useNavigate();
  const toast = useToast();
  const { user } = useAuth();
  return <div className="portal-page">
    <header className="portal-top"><Brand /><div className="top-right"><span className="offline-badge">本地离线运行</span><button className="icon-btn" title="通知" onClick={() => toast("暂无新通知")}><Icon name="bell" /></button><AvatarMenu /></div></header>
    <main className="portal-main">
      <div className="portal-greeting"><div className="hi">{greeting()}，{user?.display_name}</div><h1>今天想从哪里开始？</h1><p>选择一个系统进入，所有模型均在本地服务器运行。</p></div>
      <div className="system-chooser">
        <button className="system-tile" aria-label="进入助手工坊" onClick={() => navigate("/studio")}><span className="ring" /><Icon name="bot" size="xl" /><span className="tip">助手工坊 · 创建专属助手</span></button>
        <button className="system-tile teal" aria-label="进入通用对话" onClick={() => navigate("/chat")}><span className="ring" /><Icon name="spark" size="xl" /><span className="tip">通用对话 · 直接开始问答</span></button>
      </div>
      <div className="chooser-hint">将鼠标移到图标上查看名称，点击进入</div>
    </main>
  </div>;
}
