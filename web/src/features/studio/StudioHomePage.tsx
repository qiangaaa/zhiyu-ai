import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { AssistantCard } from "./AssistantCard";
import { SystemNotices } from "./SystemNotices";
import { PageHeader } from "@/components/common/PageHeader";
import { StatGrid } from "@/components/common/StatGrid";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { useAuth } from "@/hooks/useAuth";
import { assistantApi, kbApi } from "@/lib/api";
import { greeting } from "@/lib/utils";
import type { Assistant, KnowledgeBase } from "@/types";

export function StudioHomePage() {
  const navigate = useNavigate();
  const toast = useToast();
  const { user } = useAuth();
  const [assistants, setAssistants] = useState<Assistant[]>([]);
  const [kbs, setKbs] = useState<KnowledgeBase[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let alive = true;
    Promise.all([assistantApi.list(), kbApi.list()])
      .then(([apps, list]) => {
        if (!alive) return;
        setAssistants(apps);
        setKbs(list);
      })
      .catch((error: unknown) => toast(error instanceof Error ? error.message : "加载失败"))
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [toast]);

  const kbNames = useMemo(
    () => Object.fromEntries(kbs.map((kb) => [kb.id, kb.name])),
    [kbs],
  );
  const recentApps = useMemo(
    () => [...assistants]
      .sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))
      .slice(0, 4),
    [assistants],
  );
  const recentKbs = useMemo(
    () => [...kbs]
      .sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))
      .slice(0, 5),
    [kbs],
  );

  const openChat = (id: string) => navigate(`/studio/app/${id}/chat`);
  const openEdit = (id: string) => navigate(`/studio/app/${id}/edit`);

  return <main className="main-scroll">
    <PageHeader title="首页" description="欢迎回来，这里是你的本地 AI 工作台总览。">
      <Button onClick={() => navigate("/studio/create")}><Icon name="plus" size="sm" />创建工作室</Button>
      <Button variant="ghost" onClick={() => navigate("/chat")}><Icon name="spark" size="sm" />开始对话</Button>
    </PageHeader>
    <div className="intro-hero"><h1>{greeting()}，{user?.display_name}</h1><p>本地模型已就绪，所有数据都留在你的内网。快速查看最近使用的应用与知识库，或继续上一次的工作。</p><div className="intro-actions"><Button onClick={() => navigate("/studio/workspace")}><Icon name="arrow" size="sm" />进入工作室</Button><Button variant="ghost" onClick={() => navigate("/studio/kb")}><Icon name="book" size="sm" />查看知识库</Button></div></div>
    <StatGrid />
    <div className="home-columns">
      <section className="panel">
        <div className="panel-head">
          <h3>最近应用</h3>
          <span className="link" onClick={() => navigate("/studio/workspace")}>查看全部 →</span>
        </div>
        {loading ? <div className="home-empty">加载中…</div>
          : recentApps.length === 0 ? <div className="home-empty">还没有应用，创建后会显示在这里。</div>
          : <div className="assistant-mini-grid">
              {recentApps.map((item) => (
                <AssistantCard item={item} key={item.id} onChat={openChat} onEdit={openEdit} kbNames={kbNames} />
              ))}
            </div>}
      </section>
      <div className="stack">
        <section className="panel">
          <div className="panel-head">
            <h3>最近知识库</h3>
            <span className="link" onClick={() => navigate("/studio/kb")}>查看全部 →</span>
          </div>
          {loading ? <div className="home-empty">加载中…</div>
            : recentKbs.length === 0 ? <div className="home-empty">还没有知识库，上传文档后会显示在这里。</div>
            : recentKbs.map((kb) => (
                <button
                  type="button"
                  className="activity-item home-kb-item"
                  key={kb.id}
                  onClick={() => navigate("/studio/kb")}
                >
                  <span className="adot" />
                  <span className="at"><strong>{kb.name}</strong> · {kb.doc_count} 篇文档</span>
                </button>
              ))}
        </section>
        <SystemNotices />
      </div>
    </div>
  </main>;
}
