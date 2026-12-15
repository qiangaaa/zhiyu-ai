import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { Select } from "@/components/ui/Select";
import { useToast } from "@/components/ui/Toast";
import { adminApi } from "@/lib/api";
import { useAuth } from "@/hooks/useAuth";
import type { AdminUser } from "@/types";
import { InviteSettings } from "./InviteSettings";

export function UserAdminPage() {
  const navigate = useNavigate();
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [loading, setLoading] = useState(true);
  const [resetTarget, setResetTarget] = useState<AdminUser | null>(null);
  const [newPassword, setNewPassword] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<AdminUser | null>(null);
  const [editTarget, setEditTarget] = useState<AdminUser | null>(null);
  const [profileForm, setProfileForm] = useState({ display_name: "", department: "", employee_no: "", phone_ext: "" });
  const [showInvites, setShowInvites] = useState(false);
  const [creating, setCreating] = useState(false);
  const [createForm, setCreateForm] = useState({ username: "", display_name: "", department: "", employee_no: "", phone_ext: "", role: "member" as "admin" | "member", password: "" });
  const [createdResult, setCreatedResult] = useState<{ username: string; password: string } | null>(null);
  const { user: current } = useAuth();
  const toast = useToast();

  const load = useCallback(async () => {
    setLoading(true);
    try { setUsers(await adminApi.users()); }
    catch (cause) { toast(cause instanceof Error ? `加载失败：${cause.message}` : "加载失败"); }
    finally { setLoading(false); }
  }, [toast]);

  useEffect(() => { void load(); }, [load]);

  const patch = async (id: string, data: Parameters<typeof adminApi.updateUser>[1]) => {
    try { await adminApi.updateUser(id, data); toast("已更新"); await load(); }
    catch (cause) { toast(cause instanceof Error ? cause.message : "操作失败"); }
  };

  const openEdit = (u: AdminUser) => {
    setProfileForm({
      display_name: u.display_name,
      department: u.department ?? "",
      employee_no: u.employee_no ?? "",
      phone_ext: u.phone_ext ?? "",
    });
    setEditTarget(u);
  };

  const doEdit = async () => {
    if (!editTarget) return;
    try {
      await adminApi.updateUser(editTarget.id, {
        display_name: profileForm.display_name.trim(),
        department: profileForm.department.trim() || undefined,
        employee_no: profileForm.employee_no.trim() || undefined,
        phone_ext: profileForm.phone_ext.trim() || undefined,
      });
      toast("资料已更新");
      setEditTarget(null);
      await load();
    } catch (cause) { toast(cause instanceof Error ? cause.message : "更新失败"); }
  };

  const doReset = async () => {
    if (!resetTarget || newPassword.length < 8) { toast("密码至少 8 位"); return; }
    try {
      await adminApi.resetPassword(resetTarget.id, newPassword);
      toast(`已重置 ${resetTarget.username} 的密码`);
      setResetTarget(null); setNewPassword("");
    } catch (cause) { toast(cause instanceof Error ? cause.message : "重置失败"); }
  };

  const doDelete = async () => {
    if (!deleteTarget) return;
    try {
      await adminApi.deleteUser(deleteTarget.id);
      toast(`已删除 ${deleteTarget.username}`);
      setDeleteTarget(null); await load();
    } catch (cause) { toast(cause instanceof Error ? cause.message : "删除失败"); }
  };

  const doCreate = async () => {
    if (!createForm.username.trim() || !createForm.display_name.trim()) { toast("用户名和显示名必填"); return; }
    try {
      const r = await adminApi.createUser({
        username: createForm.username.trim(),
        display_name: createForm.display_name.trim(),
        password: createForm.password.trim() || undefined,
        role: createForm.role,
        department: createForm.department.trim() || undefined,
        employee_no: createForm.employee_no.trim() || undefined,
        phone_ext: createForm.phone_ext.trim() || undefined,
      });
      setCreating(false);
      setCreatedResult({ username: r.user.username, password: r.initial_password ?? createForm.password });
      setCreateForm({ username: "", display_name: "", department: "", employee_no: "", phone_ext: "", role: "member", password: "" });
      await load();
    } catch (cause) { toast(cause instanceof Error ? cause.message : "创建失败"); }
  };

  const copyText = async (text: string) => {
    try { await navigator.clipboard.writeText(text); toast("已复制"); }
    catch { toast("复制失败，请手动选择复制"); }
  };

  return <main className="main-scroll">
    <div className="page-head">
      <div><h2 style={{ margin: 0 }}>用户管理</h2><p className="sec-desc" style={{ marginTop: 6 }}>管理系统内所有本地账号、角色与状态。共 {users.length} 个用户。</p></div>
      <div className="head-actions" style={{ display: "flex", gap: 8 }}>
        <Button variant="ghost" size="sm" onClick={() => setShowInvites(true)}><Icon name="shield" size="sm" />注册设置</Button>
        <Button variant="ghost" size="sm" onClick={() => navigate("/admin/notices")}><Icon name="bell" size="sm" />系统公告</Button>
        <Button variant="soft" size="sm" onClick={() => setCreating(true)}><Icon name="plus" size="sm" />新建用户</Button>
        <Button variant="ghost" size="sm" onClick={() => void load()}><Icon name="settings" size="sm" />刷新</Button>
      </div>
    </div>

    <div className="admin-table-wrap">
      {loading ? <div className="admin-empty">加载中…</div> : users.length === 0 ? <div className="admin-empty">暂无用户</div> :
        <table className="admin-table">
          <thead><tr><th>用户名</th><th>显示名称</th><th>部门 / 工号</th><th>角色</th><th>状态</th><th>注册时间</th><th style={{ textAlign: "right" }}>操作</th></tr></thead>
          <tbody>
            {users.map((u) => <tr key={u.id}>
              <td><b>{u.username}</b>{u.id === current?.id && <span className="badge" style={{ marginLeft: 6 }}>我</span>}</td>
              <td>{u.display_name}</td>
              <td>{[u.department, u.employee_no].filter(Boolean).join(" / ") || "—"}</td>
              <td>
                <Select
                  className="admin-role-select"
                  value={u.role}
                  disabled={u.id === current?.id}
                  ariaLabel={`${u.username} 的角色`}
                  options={[{ value: "admin", label: "管理员" }, { value: "member", label: "成员" }]}
                  onChange={(value) => void patch(u.id, { role: value as "admin" | "member" })}
                />
              </td>
              <td>
                <span className={`status-dot ${u.status === "active" ? "on" : "off"}`} />
                <button className="link" style={{ background: "none", border: 0, cursor: "pointer", padding: 0 }}
                  disabled={u.id === current?.id}
                  onClick={() => void patch(u.id, { status: u.status === "active" ? "disabled" : "active" })}>
                  {u.status === "active" ? "已启用" : "已停用"}
                </button>
              </td>
              <td>{new Date(u.created_at).toLocaleDateString("zh-CN")}</td>
              <td>
                <div className="admin-actions">
                  <button className="link" onClick={() => openEdit(u)}>编辑资料</button>
                  <button className="link" onClick={() => { setResetTarget(u); setNewPassword(""); }}>重置密码</button>
                  <button className="link danger" disabled={u.id === current?.id} onClick={() => setDeleteTarget(u)}>删除</button>
                </div>
              </td>
            </tr>)}
          </tbody>
        </table>}
    </div>

    {editTarget && <div className="modal-backdrop" onClick={() => setEditTarget(null)}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <h3 style={{ marginTop: 0 }}>编辑资料</h3>
        <p className="sec-desc">维护 <b>{editTarget.username}</b> 的内网身份信息。</p>
        <div className="field"><label>显示名称</label><input className="input" value={profileForm.display_name} onChange={(e) => setProfileForm({ ...profileForm, display_name: e.target.value })} /></div>
        <div className="field"><label>部门</label><input className="input" value={profileForm.department} onChange={(e) => setProfileForm({ ...profileForm, department: e.target.value })} placeholder="例如：技术部" /></div>
        <div className="field"><label>工号</label><input className="input" value={profileForm.employee_no} onChange={(e) => setProfileForm({ ...profileForm, employee_no: e.target.value })} placeholder="不可重复" /></div>
        <div className="field"><label>内线分机</label><input className="input" value={profileForm.phone_ext} onChange={(e) => setProfileForm({ ...profileForm, phone_ext: e.target.value })} placeholder="例如：8021" /></div>
        <div className="modal-actions"><Button variant="ghost" onClick={() => setEditTarget(null)}>取消</Button><Button onClick={() => void doEdit()}>保存</Button></div>
      </div>
    </div>}

    {resetTarget && <div className="modal-backdrop" onClick={() => setResetTarget(null)}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <h3 style={{ marginTop: 0 }}>重置密码</h3>
        <p className="sec-desc">为 <b>{resetTarget.username}</b> 设置新密码（至少 8 位）。重置后该用户的旧密码立即失效。</p>
        <input className="input" type="password" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} placeholder="输入新密码" autoFocus />
        <div className="modal-actions"><Button variant="ghost" onClick={() => setResetTarget(null)}>取消</Button><Button onClick={() => void doReset()}>确认重置</Button></div>
      </div>
    </div>}

    {deleteTarget && <div className="modal-backdrop" onClick={() => setDeleteTarget(null)}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <h3 style={{ marginTop: 0 }}>删除用户</h3>
        <p className="sec-desc">确定删除 <b>{deleteTarget.username}</b> 吗？该用户的设置和工作区记录会一并删除，此操作不可撤销。</p>
        <div className="modal-actions"><Button variant="ghost" onClick={() => setDeleteTarget(null)}>取消</Button><Button className="danger-btn" onClick={() => void doDelete()}>确认删除</Button></div>
      </div>
    </div>}

    {showInvites && <InviteSettings onClose={() => setShowInvites(false)} />}

    {creating && <div className="modal-backdrop" onClick={() => setCreating(false)}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <h3 style={{ marginTop: 0 }}>新建用户</h3>
        <p className="sec-desc">直接创建账号，无需邀请码；初始密码留空则自动生成。</p>
        <div className="form-grid">
          <div className="field"><label>用户名</label><input className="input" value={createForm.username} onChange={(e) => setCreateForm({ ...createForm, username: e.target.value })} placeholder="字母数字，3 位以上" autoFocus /></div>
          <div className="field"><label>显示名称</label><input className="input" value={createForm.display_name} onChange={(e) => setCreateForm({ ...createForm, display_name: e.target.value })} placeholder="例如：张伟" /></div>
          <div className="field"><label>部门</label><input className="input" value={createForm.department} onChange={(e) => setCreateForm({ ...createForm, department: e.target.value })} /></div>
          <div className="field"><label>工号</label><input className="input" value={createForm.employee_no} onChange={(e) => setCreateForm({ ...createForm, employee_no: e.target.value })} placeholder="不可重复" /></div>
          <div className="field"><label>内线分机</label><input className="input" value={createForm.phone_ext} onChange={(e) => setCreateForm({ ...createForm, phone_ext: e.target.value })} /></div>
          <div className="field"><label>角色</label><Select
            value={createForm.role}
            ariaLabel="新用户角色"
            options={[{ value: "member", label: "成员" }, { value: "admin", label: "管理员" }]}
            onChange={(value) => setCreateForm({ ...createForm, role: value as "admin" | "member" })}
          /></div>
        </div>
        <div className="field"><label>初始密码（留空自动生成）</label><input className="input" type="password" value={createForm.password} onChange={(e) => setCreateForm({ ...createForm, password: e.target.value })} placeholder="留空则由系统生成" /></div>
        <div className="modal-actions"><Button variant="ghost" onClick={() => setCreating(false)}>取消</Button><Button onClick={() => void doCreate()}>创建</Button></div>
      </div>
    </div>}

    {createdResult && <div className="modal-backdrop" onClick={() => setCreatedResult(null)}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <h3 style={{ marginTop: 0 }}>已创建 {createdResult.username}</h3>
        <p className="sec-desc">初始密码仅显示一次，请当面告知用户；建议其首次登录后修改密码。</p>
        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          <input className="input" readOnly value={createdResult.password} style={{ fontFamily: "monospace", fontSize: 16 }} onFocus={(e) => e.target.select()} />
          <Button size="sm" onClick={() => void copyText(createdResult.password)}>复制</Button>
        </div>
        <div className="modal-actions"><Button onClick={() => setCreatedResult(null)}>完成</Button></div>
      </div>
    </div>}
  </main>;
}
