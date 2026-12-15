import { useCallback, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { kbApi } from "@/lib/api";
import type { KnowledgeBase, RetrievalHit } from "@/types";

function formatSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

const statusLabel: Record<string, string> = {
  uploading: "上传中", parsing: "解析中", chunking: "切片中", embedding: "向量化",
  ready: "就绪", failed: "失败", pending: "等待中", running: "处理中", success: "完成",
};

export function KnowledgeBasePage() {
  const toast = useToast();
  const qc = useQueryClient();
  const fileRef = useRef<HTMLInputElement>(null);
  const [creating, setCreating] = useState(false);
  const [newName, setNewName] = useState("");
  const [newDesc, setNewDesc] = useState("");
  const [activeKb, setActiveKb] = useState<KnowledgeBase | null>(null);
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<RetrievalHit[] | null>(null);

  const { data: kbs = [], isLoading } = useQuery({ queryKey: ["kbs"], queryFn: kbApi.list });
  const { data: docs = [] } = useQuery({
    queryKey: ["kb-docs", activeKb?.id],
    queryFn: () => kbApi.documents(activeKb!.id),
    enabled: !!activeKb,
  });

  const create = useMutation({
    mutationFn: () => kbApi.create({ name: newName.trim(), description: newDesc.trim() || undefined }),
    onSuccess: (kb) => {
      toast(`已创建「${kb.name}」`);
      setCreating(false); setNewName(""); setNewDesc("");
      void qc.invalidateQueries({ queryKey: ["kbs"] });
      setActiveKb(kb);
    },
    onError: (e) => toast(e instanceof Error ? e.message : "创建失败"),
  });

  const upload = useMutation({
    mutationFn: (files: File[]) => kbApi.upload(activeKb!.id, files),
    onSuccess: (result) => {
      toast(`已上传 ${result.length} 个文档`);
      void qc.invalidateQueries({ queryKey: ["kb-docs", activeKb?.id] });
      void qc.invalidateQueries({ queryKey: ["kbs"] });
    },
    onError: (e) => toast(e instanceof Error ? e.message : "上传失败"),
  });

  const remove = useMutation({
    mutationFn: (id: string) => kbApi.remove(id),
    onSuccess: () => {
      toast("知识库已删除"); setActiveKb(null);
      void qc.invalidateQueries({ queryKey: ["kbs"] });
    },
    onError: (e) => toast(e instanceof Error ? e.message : "删除失败"),
  });

  const delDoc = useMutation({
    mutationFn: (id: string) => kbApi.deleteDocument(id),
    onSuccess: () => {
      toast("文档已删除");
      void qc.invalidateQueries({ queryKey: ["kb-docs", activeKb?.id] });
      void qc.invalidateQueries({ queryKey: ["kbs"] });
    },
    onError: (e) => toast(e instanceof Error ? e.message : "删除失败"),
  });

  const doSearch = useCallback(async () => {
    if (!activeKb || !query.trim()) return;
    try {
      setHits(await kbApi.search(activeKb.id, query.trim()));
    } catch (e) { toast(e instanceof Error ? e.message : "检索失败"); }
  }, [activeKb, query, toast]);

  // R4：横幅按 KB 快照的嵌入模型显示，不再固定写「离线演示向量」——
  // 真实嵌入联调时该文案与管理弹窗里显示的模型自相矛盾。
  return <main className="main-scroll">
    <div className="page-head">
      <div><h2 style={{ margin: 0 }}>知识库</h2><p className="sec-desc" style={{ marginTop: 6 }}>创建知识库并上传文档，供工作室中的应用选用。共 {kbs.length} 个知识库。</p></div>
      <Button onClick={() => setCreating(true)}><Icon name="plus" size="sm" />创建知识库</Button>
    </div>
    <div className="info-banner"><Icon name="help" /><span>文档会切块并建立向量索引，检索采用精确余弦匹配。{kbs.length === 0
      ? '创建知识库时会快照当前嵌入模型配置。'
      : `当前知识库使用嵌入模型：${kbs[0].embedding_model} · ${kbs[0].embedding_dim} 维（以各库快照为准，详见管理弹窗）。`}</span></div>

    {isLoading ? <div className="admin-empty">加载中…</div> : kbs.length === 0 ? <div className="admin-empty">还没有知识库，点「创建知识库」开始。</div> :
      <div className="kb-grid">
        {kbs.map((kb) => <div className="kb-card" key={kb.id}>
          <div className="kb-top"><div className="kb-ico"><Icon name="book" /></div>
            <div><div className="kb-name">{kb.name}</div><div className="kb-meta">{kb.doc_count} 篇文档 · {formatSize(kb.size_bytes)}</div></div></div>
          <div className="kb-desc">{kb.description || "暂无描述"}</div>
          <div className="kb-foot"><div className="kb-doc"><Icon name="clock" size="sm" />切块 {kb.chunk_size} / 重叠 {kb.chunk_overlap}</div>
            <Button variant="ghost" size="sm" onClick={() => setActiveKb(kb)}>管理</Button></div>
        </div>)}
        <button className="kb-card new" onClick={() => setCreating(true)}>
          <div className="plus"><Icon name="plus" size="lg" /></div>
          <div style={{ fontSize: 13, fontWeight: 600 }}>新建知识库</div>
          <div className="text-sm faint">上传 PDF / Word / Markdown / TXT / Excel / CSV / PPT / HTML / WPS</div>
        </button>
      </div>}

    {creating && <div className="modal-backdrop" onClick={() => setCreating(false)}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <h3 style={{ marginTop: 0 }}>创建知识库</h3>
        <p className="sec-desc">创建后可上传文档，系统会记录当前嵌入模型快照。</p>
        <div className="field"><label>名称</label><input className="input" value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="例如：产品手册库" autoFocus /></div>
        <div className="field"><label>描述（选填）</label><input className="input" value={newDesc} onChange={(e) => setNewDesc(e.target.value)} placeholder="这个库放什么内容" /></div>
        <div className="modal-actions"><Button variant="ghost" onClick={() => setCreating(false)}>取消</Button>
          <Button disabled={!newName.trim() || create.isPending} onClick={() => create.mutate()}>{create.isPending ? "创建中…" : "创建"}</Button></div>
      </div>
    </div>}

    {activeKb && <div className="modal-backdrop" onClick={() => setActiveKb(null)}>
      <div className="modal" style={{ maxWidth: 720 }} onClick={(e) => e.stopPropagation()}>
        <h3 style={{ marginTop: 0 }}>管理「{activeKb.name}」</h3>
        <p className="sec-desc">嵌入模型：{activeKb.embedding_model} · {activeKb.embedding_dim} 维</p>
        <input ref={fileRef} type="file" multiple accept=".pdf,.docx,.md,.txt,.xlsx,.xls,.csv,.pptx,.html,.htm,.wps,.et,.dps" style={{ display: "none" }}
          onChange={(e) => { const fs = Array.from(e.target.files ?? []); if (fs.length) upload.mutate(fs); e.target.value = ""; }} />
        <div className="modal-actions" style={{ justifyContent: "flex-start" }}>
          <Button variant="soft" size="sm" onClick={() => fileRef.current?.click()}><Icon name="plus" size="sm" />上传文档</Button>
        </div>
        <div style={{ marginTop: 14, maxHeight: 240, overflowY: "auto" }}>
          {docs.length === 0 ? <p className="sec-desc">暂无文档。</p> : docs.map((d) => <div className="info-item" key={d.id}>
            <span className="k">{d.filename}<br /><span className="text-sm faint">{formatSize(d.size)} · {d.chunk_count} 块</span></span>
            <span className="v"><span className={`badge ${d.status === "ready" ? "green" : d.status === "failed" ? "red" : ""}`}>{statusLabel[d.status] ?? d.status}</span>
              {" "}<button className="link" onClick={() => delDoc.mutate(d.id)}>删除</button></span>
          </div>)}
        </div>
        <div className="field" style={{ marginTop: 16 }}><label>检索测试</label>
          <div style={{ display: "flex", gap: 8 }}><input className="input" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="输入问题测试召回" onKeyDown={(e) => { if (e.key === "Enter") void doSearch(); }} />
            <Button size="sm" onClick={() => void doSearch()}>检索</Button></div></div>
        {hits !== null && <div style={{ marginTop: 10, maxHeight: 180, overflowY: "auto" }}>
          {hits.length === 0 ? <p className="sec-desc">无命中。</p> : hits.map((h) => <div className="info-item" key={h.chunk_id}>
            <span className="k">{h.content.slice(0, 120)}{h.content.length > 120 ? "…" : ""}<br /><span className="text-sm faint">得分 {h.score}{h.score_kind && h.score_kind !== "cosine" ? `（${h.score_kind}）` : ""}{h.page_no ? ` · 第 ${h.page_no} 页` : ""}</span></span>
          </div>)}
        </div>}
        <div className="modal-actions"><Button variant="ghost" className="danger-btn" onClick={() => { if (confirm("确定删除该知识库及全部文档？")) remove.mutate(activeKb.id); }}>删除知识库</Button>
          <Button onClick={() => setActiveKb(null)}>关闭</Button></div>
      </div>
    </div>}
  </main>;
}
