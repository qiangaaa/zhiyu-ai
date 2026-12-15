import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { PageHeader } from "@/components/common/PageHeader";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { Select } from "@/components/ui/Select";
import { useToast } from "@/components/ui/Toast";
import { systemNoticeApi } from "@/lib/api";
import type { SystemNotice, SystemNoticeCategory, SystemNoticeInput } from "@/types";
import { cn } from "@/lib/utils";
import { NOTICE_CATEGORIES, NOTICE_CATEGORY_LABEL } from "@/features/studio/notices";
import "./system-notice-admin.css";

type NoticeForm = {
  title: string;
  category: SystemNoticeCategory;
  summary: string;
  content: string;
  pinned: boolean;
};

const EMPTY_FORM: NoticeForm = {
  title: "",
  category: "update",
  summary: "",
  content: "",
  pinned: false,
};

/** 管理员：编辑并发布系统公告。 */
export function SystemNoticeAdminPage() {
  const navigate = useNavigate();
  const toast = useToast();
  const [notices, setNotices] = useState<SystemNotice[]>([]);
  const [loading, setLoading] = useState(true);
  const [editorOpen, setEditorOpen] = useState(false);
  const [editing, setEditing] = useState<SystemNotice | null>(null);
  const [form, setForm] = useState<NoticeForm>(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<SystemNotice | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setNotices(await systemNoticeApi.adminList());
    } catch (error) {
      toast(error instanceof Error ? error.message : "加载系统公告失败");
    } finally {
      setLoading(false);
    }
  }, [toast]);

  useEffect(() => { void load(); }, [load]);

  const openCreate = () => {
    setEditing(null);
    setForm(EMPTY_FORM);
    setEditorOpen(true);
  };

  const openEdit = (notice: SystemNotice) => {
    setEditing(notice);
    setForm({
      title: notice.title,
      category: notice.category,
      summary: notice.summary,
      content: notice.content,
      pinned: notice.pinned,
    });
    setEditorOpen(true);
  };

  const save = async (published: boolean) => {
    if (!form.title.trim() || !form.content.trim()) {
      toast("公告标题和内容必填");
      return;
    }
    setSaving(true);
    try {
      const body: SystemNoticeInput = {
        title: form.title.trim(),
        category: form.category,
        summary: form.summary.trim(),
        content: form.content.trim(),
        pinned: form.pinned,
        published,
      };
      if (editing) {
        await systemNoticeApi.update(editing.id, body);
        toast(published ? "公告已保存并发布" : "公告已保存为草稿");
      } else {
        await systemNoticeApi.create(body);
        toast(published ? "公告已发布" : "公告已保存为草稿");
      }
      setEditorOpen(false);
      setEditing(null);
      await load();
    } catch (error) {
      toast(error instanceof Error ? error.message : "保存失败");
    } finally {
      setSaving(false);
    }
  };

  const togglePublish = async (notice: SystemNotice) => {
    try {
      await systemNoticeApi.update(notice.id, { published: !notice.published });
      toast(notice.published ? "公告已下线" : "公告已发布");
      await load();
    } catch (error) {
      toast(error instanceof Error ? error.message : "操作失败");
    }
  };

  const remove = async () => {
    if (!deleteTarget) return;
    try {
      await systemNoticeApi.remove(deleteTarget.id);
      toast("公告已删除");
      setDeleteTarget(null);
      await load();
    } catch (error) {
      toast(error instanceof Error ? error.message : "删除失败");
    }
  };

  return <main className="main-scroll">
    <PageHeader title="系统公告" description="编辑并发布系统更新、停机维护等通知；发布后所有登录用户在助手工坊首页看到。">
      <Button variant="ghost" onClick={() => navigate("/admin/users")}><Icon name="shield" size="sm" />用户管理</Button>
      <Button onClick={openCreate}><Icon name="plus" size="sm" />新建公告</Button>
      <Button variant="ghost" onClick={() => void load()}><Icon name="refresh" size="sm" />刷新</Button>
    </PageHeader>

    <div className="admin-table-wrap">
      {loading ? <div className="admin-empty">加载中…</div>
        : notices.length === 0 ? <div className="admin-empty">暂无系统公告，点击「新建公告」开始</div>
        : <table className="admin-table">
            <thead>
              <tr><th>公告</th><th>类型</th><th>状态</th><th>发布时间</th><th>更新时间</th><th style={{ textAlign: "right" }}>操作</th></tr>
            </thead>
            <tbody>
              {notices.map((notice) => (
                <tr key={notice.id}>
                  <td>
                    <b>{notice.title}</b>
                    {notice.pinned && <span className="badge" style={{ marginLeft: 6 }}>置顶</span>}
                    <div className="notice-admin-summary">{notice.summary}</div>
                  </td>
                  <td>{NOTICE_CATEGORY_LABEL[notice.category]}</td>
                  <td><span className={cn("badge", notice.published && "green")}>{notice.published ? "已发布" : "草稿"}</span></td>
                  <td>{notice.published_at ? new Date(notice.published_at).toLocaleString("zh-CN") : "—"}</td>
                  <td>{new Date(notice.updated_at).toLocaleString("zh-CN")}</td>
                  <td>
                    <div className="admin-actions">
                      <button className="link" onClick={() => openEdit(notice)}>编辑</button>
                      <button className="link" onClick={() => void togglePublish(notice)}>{notice.published ? "下线" : "发布"}</button>
                      <button className="link danger" onClick={() => setDeleteTarget(notice)}>删除</button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>}
    </div>

    {editorOpen && <div className="modal-backdrop" onClick={() => setEditorOpen(false)}>
      <div className="modal notice-admin-modal" onClick={(event) => event.stopPropagation()}>
        <h3 style={{ marginTop: 0 }}>{editing ? "编辑系统公告" : "新建系统公告"}</h3>
        <p className="sec-desc">{editing ? "保存并发布会立即更新所有用户的系统通告。" : "可以先保存为草稿，确认后发布。"}</p>
        <div className="field"><label>标题</label><input className="input" value={form.title} onChange={(event) => setForm({ ...form, title: event.target.value })} placeholder="例如：计划停机维护通知" autoFocus /></div>
        <div className="notice-admin-row">
          <div className="field"><label>类型</label><Select
            value={form.category}
            ariaLabel="公告类型"
            options={NOTICE_CATEGORIES.map((item) => ({ value: item.value, label: item.label }))}
            onChange={(value) => setForm({ ...form, category: value as SystemNoticeCategory })}
          /></div>
          <label className="notice-admin-check"><input type="checkbox" checked={form.pinned} onChange={(event) => setForm({ ...form, pinned: event.target.checked })} />置顶显示</label>
        </div>
        <div className="field"><label>摘要（可留空，自动取正文前 160 字）</label><input className="input" value={form.summary} onChange={(event) => setForm({ ...form, summary: event.target.value })} maxLength={500} /></div>
        <div className="field"><label>正文</label><textarea className="input notice-admin-content" value={form.content} onChange={(event) => setForm({ ...form, content: event.target.value })} rows={10} placeholder="支持多行文本；显示时会保留段落" /></div>
        <div className="modal-actions">
          <Button variant="ghost" onClick={() => setEditorOpen(false)}>取消</Button>
          <Button variant="soft" disabled={saving} onClick={() => void save(false)}>保存为草稿</Button>
          <Button disabled={saving} onClick={() => void save(true)}>保存并发布</Button>
        </div>
      </div>
    </div>}

    {deleteTarget && <div className="modal-backdrop" onClick={() => setDeleteTarget(null)}>
      <div className="modal" onClick={(event) => event.stopPropagation()}>
        <h3 style={{ marginTop: 0 }}>删除系统公告</h3>
        <p className="sec-desc">确定删除 <b>{deleteTarget.title}</b> 吗？删除后用户将不再看到这条公告，操作不可撤销。</p>
        <div className="modal-actions">
          <Button variant="ghost" onClick={() => setDeleteTarget(null)}>取消</Button>
          <Button className="danger-btn" onClick={() => void remove()}>确认删除</Button>
        </div>
      </div>
    </div>}
  </main>;
}
