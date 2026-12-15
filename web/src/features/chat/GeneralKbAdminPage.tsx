import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { generalAdminApi } from "@/lib/api";
import type { GeneralKbCategory } from "@/types";

const statusLabel: Record<string, string> = {
  uploading: "上传中", parsing: "解析中", chunking: "切片中", embedding: "向量化",
  ready: "就绪", failed: "失败", pending: "等待中", running: "处理中", success: "完成",
};

/** 通用对话内的单位知识管理页：仅 admin 可达，普通用户没有任何入口。 */
export function GeneralKbAdminPage() {
  const toast = useToast();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const fileRef = useRef<HTMLInputElement>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [rules, setRules] = useState("");
  const [priority, setPriority] = useState(0);
  const [editing, setEditing] = useState<string | null>(null);
  const [active, setActive] = useState<GeneralKbCategory | null>(null);
  const [kbName, setKbName] = useState("");

  const { data: categories = [], isLoading } = useQuery({
    queryKey: ["general-kb-categories"], queryFn: generalAdminApi.categories,
  });
  const { data: docs = [] } = useQuery({
    queryKey: ["general-kb-docs", active?.id],
    queryFn: () => generalAdminApi.documents(active!.id),
    enabled: !!active?.kb_id,
    // 审查 P1-2：上传后状态会自动推进，无需手动切分类或刷新页面。
    refetchInterval: (query) => {
      const rows = (query.state.data ?? []) as { status?: string }[];
      return rows.some((doc) => ["uploading", "parsing", "chunking", "embedding", "pending", "running"]
        .includes(doc.status ?? "")) ? 2000 : false;
    },
  });

  const refresh = () => void qc.invalidateQueries({ queryKey: ["general-kb-categories"] });

  const saveCategory = useMutation({
    mutationFn: () => {
      // 达梦按字节计长，前端先拦一道，避免后端 422 后才提示。
      if (new TextEncoder().encode(name.trim()).length > 60 ||
          new TextEncoder().encode(description.trim()).length > 500) {
        throw new Error("名称最多 60 字节（约 20 汉字），描述最多 500 字节（约 166 汉字）");
      }
      const body = {
        name: name.trim(), description: description.trim(),
        route_rules: rules.split("\n").map((r) => r.trim()).filter(Boolean),
        priority: Number(priority) || 0,
      };
      return editing
        ? generalAdminApi.updateCategory(editing, body)
        : generalAdminApi.createCategory(body);
    },
    onSuccess: () => {
      toast("分类已保存，下一次提问立即生效");
      resetForm(); refresh();
    },
    onError: (error: Error) => toast(error.message),
  });

  const createKb = useMutation({
    mutationFn: () => generalAdminApi.createKb(active!.id, { name: kbName.trim() }),
    onSuccess: (kb) => {
      toast("内部知识库已创建");
      setKbName("");
      if (active) setActive({ ...active, kb_id: kb.id });
      refresh();
    },
    onError: (error: Error) => toast(error.message),
  });

  const upload = useMutation({
    mutationFn: (files: FileList) => generalAdminApi.upload(active!.kb_id!, files),
    onSuccess: (result) => {
      toast(`已提交 ${result.length} 个文档的处理任务`);
      void qc.invalidateQueries({ queryKey: ["general-kb-docs", active?.id] });
      refresh();
    },
    onError: (error: Error) => toast(error.message),
  });

  const reindexDoc = useMutation({
    mutationFn: (docId: string) => generalAdminApi.reindexDocument(docId),
    onSuccess: () => {
      toast("已按当前配置重建索引");
      void qc.invalidateQueries({ queryKey: ["general-kb-docs", active?.id] });
    },
    onError: (error: Error) => toast(error.message),
  });

  const removeDoc = useMutation({
    mutationFn: (docId: string) => generalAdminApi.deleteDocument(docId),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["general-kb-docs", active?.id] }),
    onError: (error: Error) => toast(error.message),
  });

  const removeCategory = useMutation({
    mutationFn: (id: string) => generalAdminApi.deleteCategory(id),
    onSuccess: () => { toast("分类已删除，知识库与文档保留"); setActive(null); resetForm(); refresh(); },
    onError: (error: Error) => toast(error.message),
  });

  function resetForm() {
    setName(""); setDescription(""); setRules(""); setPriority(0); setEditing(null);
  }

  function edit(category: GeneralKbCategory) {
    setEditing(category.id); setName(category.name); setDescription(category.description);
    setRules(category.route_rules.join("\n")); setPriority(category.priority);
    setActive(category);
  }

  return <main className="chat-main">
    <div className="gk-admin">
      <div className="gk-head">
        <div><h1>单位知识管理</h1><p>分类、路由规则与内部资料仅管理员可见；保存后下一次提问立即生效。</p></div>
        <Button variant="ghost" onClick={() => navigate("/chat")}><Icon name="book" size="sm" />返回对话</Button>
      </div>

      <div className="gk-grid">
        <section className="gk-panel">
          <h2>{editing ? "编辑分类" : "新建分类"}</h2>
          <label>分类名称（≤60 字节，约 20 汉字）<input value={name} onChange={(e) => setName(e.target.value)} placeholder="如：单位制度" /></label>
          <label>语义描述（≤500 字节，向量兜底用）<textarea value={description} onChange={(e) => setDescription(e.target.value)} placeholder="这个分类覆盖哪些问题" /></label>
          <label>路由关键词（每行一条，支持 * 和 ?）<textarea value={rules} onChange={(e) => setRules(e.target.value)} placeholder={"报销*\n考勤"} /></label>
          <label>优先级<input type="number" value={priority} onChange={(e) => setPriority(Number(e.target.value))} /></label>
          <div className="gk-actions">
            <Button variant="soft" onClick={() => saveCategory.mutate()}>保存分类</Button>
            {editing && <Button variant="ghost" onClick={resetForm}>取消编辑</Button>}
          </div>
        </section>

        <section className="gk-panel">
          <h2>分类列表</h2>
          {isLoading && <p>加载中…</p>}
          {categories.length === 0 && !isLoading && <p>还没有分类，先在左侧创建一个。</p>}
          {categories.map((category) => <div className={`gk-cat ${active?.id === category.id ? "active" : ""}`} key={category.id}>
            <button className="gk-cat-main" onClick={() => setActive(category)}>
              <strong>{category.name}</strong>
              <span>{category.enabled ? "启用" : "停用"} · 优先级 {category.priority}</span>
              <span>{category.route_rules.length ? category.route_rules.join("、") : "无关键词规则"}</span>
            </button>
            <div className="gk-cat-tools">
              <Button variant="ghost" size="sm" onClick={() => edit(category)}>编辑</Button>
              <Button variant="ghost" size="sm" onClick={() => {
                generalAdminApi.updateCategory(category.id, { enabled: !category.enabled })
                  .then(refresh).catch((error: Error) => toast(error.message));
              }}>{category.enabled ? "停用" : "启用"}</Button>
              <Button variant="ghost" size="sm" onClick={() => {
                if (window.confirm(`确定删除分类「${category.name}」？知识库与文档会保留。`)) {
                  removeCategory.mutate(category.id);
                }
              }}>删除</Button>
            </div>
          </div>)}
        </section>

        <section className="gk-panel gk-wide">
          <h2>内部资料{active ? ` · ${active.name}` : ""}</h2>
          {!active && <p>先选择一个分类。</p>}
          {active && !active.kb_id && <div className="gk-actions">
            <input value={kbName} onChange={(e) => setKbName(e.target.value)} placeholder="知识库名称，如：单位制度库" />
            <Button variant="soft" onClick={() => createKb.mutate()}>创建知识库</Button>
          </div>}
          {active?.kb_id && <>
            <div className="gk-actions">
              <input ref={fileRef} type="file" multiple accept=".pdf,.docx,.md,.txt,.xlsx,.xls,.csv,.pptx,.html,.htm,.wps,.et,.dps" />
              <Button variant="soft" onClick={() => {
                if (fileRef.current?.files?.length) upload.mutate(fileRef.current.files);
                else toast("请先选择文件");
              }}><Icon name="plus" size="sm" />上传文档</Button>
            </div>
            <table className="gk-table">
              <thead><tr><th>文档</th><th>状态</th><th>切片</th><th>操作</th></tr></thead>
              <tbody>{docs.map((doc) => <tr key={doc.id}>
                <td>{doc.filename}</td>
                <td>{statusLabel[doc.status] ?? doc.status}{doc.error_msg ? `：${doc.error_msg}` : ""}</td>
                <td>{doc.chunk_count}</td>
                <td>
                  <Button variant="ghost" size="sm" onClick={() => reindexDoc.mutate(doc.id)}>重建</Button>
                  <Button variant="ghost" size="sm" onClick={() => {
                    if (window.confirm(`确定删除《${doc.filename}》？索引与原文都会被移除。`)) {
                      removeDoc.mutate(doc.id);
                    }
                  }}>删除</Button>
                </td>
              </tr>)}</tbody>
            </table>
            {docs.length === 0 && <p>还没有文档。</p>}
          </>}
        </section>
      </div>
    </div>
  </main>;
}
