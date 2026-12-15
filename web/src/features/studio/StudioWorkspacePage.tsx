import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { AssistantCard } from "./AssistantCard";
import { SystemNotices } from "./SystemNotices";
import { PageHeader } from "@/components/common/PageHeader";
import { StatGrid } from "@/components/common/StatGrid";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { assistantApi, kbApi } from "@/lib/api";
import type { Assistant, KnowledgeBase } from "@/types";

/** 工作室列表：接真实应用数据，支持进入编辑与对话。 */
export function StudioWorkspacePage() {
  const navigate = useNavigate();
  const toast = useToast();
  const [assistants, setAssistants] = useState<Assistant[]>([]);
  const [kbNames, setKbNames] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let alive = true;
    Promise.all([assistantApi.list(), kbApi.list()])
      .then(([list, kbs]) => {
        if (!alive) return;
        setAssistants(list);
        setKbNames(Object.fromEntries((kbs as KnowledgeBase[]).map((kb) => [kb.id, kb.name])));
      })
      .catch((error: unknown) => toast(error instanceof Error ? error.message : "加载失败"))
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [toast]);

  const openChat = (id: string) => navigate(`/studio/app/${id}/chat`);
  const openEdit = (id: string) => navigate(`/studio/app/${id}/edit`);

  return <main className="main-scroll">
    <PageHeader title="工作室" description="创建和管理你的全部应用，进入后即可编辑提示词与调试对话。">
      <Button variant="ghost" onClick={() => navigate("/studio/kb")}><Icon name="upload" size="sm" />前往知识库</Button>
      <Button onClick={() => navigate("/studio/create")}><Icon name="plus" size="sm" />创建工作室</Button>
    </PageHeader>
    <StatGrid />
    <div className="home-columns">
      <section className="panel">
        <div className="panel-head"><h3>全部应用</h3><span className="text-sm faint">共 {assistants.length} 个</span></div>
        {loading ? <div className="admin-empty">加载中…</div>
          : assistants.length === 0 ? <div className="admin-empty">暂无应用，点击「创建工作室」开始</div>
          : <div className="assistant-mini-grid">
              {assistants.map((item) => (
                <AssistantCard item={item} key={item.id} onChat={openChat} onEdit={openEdit} kbNames={kbNames} />
              ))}
            </div>}
      </section>
      <div className="stack">
        <SystemNotices />
      </div>
    </div>
  </main>;
}
