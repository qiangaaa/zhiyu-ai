import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { statsApi, userApi } from "@/lib/api";
import { firstChar } from "@/lib/utils";

const PROFILE_FIELDS = [
  ["display_name", "姓名"], ["department", "部门"], ["employee_no", "工号"], ["phone_ext", "内线分机"],
] as const;

type ProfileForm = Record<(typeof PROFILE_FIELDS)[number][0], string>;

/** 用户中心：真实资料、7 日使用趋势与使用概览（P3 W1）。 */
export function AccountPage() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const { data: profile } = useQuery({ queryKey: ["profile"], queryFn: userApi.profile });
  const { data: stats } = useQuery({ queryKey: ["stats", "overview"], queryFn: statsApi.overview });
  const { data: trend } = useQuery({ queryKey: ["stats", "trend", 7], queryFn: () => statsApi.trend(7) });
  const user = profile?.user;

  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState<ProfileForm>({
    display_name: "", department: "", employee_no: "", phone_ext: "",
  });

  useEffect(() => {
    if (!user) return;
    setForm({
      display_name: user.display_name ?? "",
      department: user.department ?? "",
      employee_no: user.employee_no ?? "",
      phone_ext: user.phone_ext ?? "",
    });
  }, [user]);

  const saveProfile = useMutation({
    mutationFn: () => userApi.patchProfile({
      display_name: form.display_name.trim(),
      department: form.department.trim() || null,
      employee_no: form.employee_no.trim() || null,
      phone_ext: form.phone_ext.trim() || null,
    }),
    onSuccess: () => {
      toast("资料已保存");
      setEditing(false);
      void queryClient.invalidateQueries({ queryKey: ["profile"] });
    },
    onError: (error: unknown) => toast(error instanceof Error ? error.message : "保存失败"),
  });

  const points = trend ?? [];
  const maxMessages = Math.max(1, ...points.map((p) => p.messages));
  const totalWeek = points.reduce((sum, p) => sum + p.messages, 0);

  return <main className="main-scroll account-main"><div className="inner">
    <div className="profile-hero">
      <div className="avatar lg">{firstChar(user?.display_name)}</div>
      <div className="ph-info">
        <h1>{user?.display_name ?? "加载中…"}</h1>
        <p>{user?.username} · 加入于 {user ? new Date(user.created_at).toLocaleDateString("zh-CN") : "—"}</p>
        <span className="badge green">本地账号</span>
      </div>
      <div className="ph-action">
        <Button variant="ghost" onClick={() => setEditing((prev) => !prev)}>
          <Icon name="edit" size="sm" />{editing ? "取消编辑" : "编辑资料"}
        </Button>
      </div>
    </div>

    {editing && <section className="section-card">
      <h4>编辑资料</h4>
      <div className="form-grid">
        {PROFILE_FIELDS.map(([key, label]) => <div className="field" key={key}>
          <label>{label}</label>
          <input className="input" value={form[key]} maxLength={80}
            onChange={(e) => setForm((prev) => ({ ...prev, [key]: e.target.value }))} />
        </div>)}
      </div>
      <div style={{ marginTop: 12, display: "flex", gap: 8 }}>
        <Button disabled={saveProfile.isPending || !form.display_name.trim()}
          onClick={() => saveProfile.mutate()}>保存资料</Button>
        <Button variant="ghost" onClick={() => setEditing(false)}>取消</Button>
      </div>
    </section>}

    <div className="info-grid">
      <section className="info-card"><h4>账户信息</h4>
        {[["用户名", user?.username ?? "—"], ["姓名", user?.display_name ?? "—"], ["部门", user?.department || "未填写"], ["工号", user?.employee_no || "未填写"], ["内线分机", user?.phone_ext || "未填写"], ["所属组织", profile?.workspace_name ?? "本地工作区"]].map(([key, value]) => <div className="info-item" key={key}><span className="k">{key}</span><span className="v">{value}</span></div>)}
        <div className="info-item"><span className="k">账号状态</span><span className="v" style={{ color: "var(--success)" }}>{user?.status === "active" ? "正常" : "停用"}</span></div>
      </section>
      <section className="info-card"><h4>使用概览</h4>
        {[["专属助手", `${stats?.assistants ?? 0} 个`], ["知识库", `${stats?.knowledge_bases ?? 0} 个`], ["可用文档（已建索引）", `${stats?.documents ?? 0} 篇`], ["本月会话", `${stats?.monthly_conversations ?? 0} 次`], ["本地模型调用", `${stats?.local_model_calls ?? 0} 次`], ["近 7 天消息", `${totalWeek} 条`]].map(([key, value]) => <div className="info-item" key={key}><span className="k">{key}</span><span className="v">{value}</span></div>)}
      </section>
    </div>

    <section className="section-card">
      <h4>近 7 天使用趋势</h4>
      <p className="sec-desc">按天统计消息条数（含通用对话与工作室对话），无消息的天显示为 0。</p>
      <div className="trend-chart" role="img" aria-label="近 7 天消息数柱状图">
        {points.map((point) => {
          const height = point.messages === 0 ? 2 : Math.round((point.messages / maxMessages) * 100);
          return <div className="trend-col" key={point.date}>
            <span className="trend-val">{point.messages}</span>
            <div className="trend-bar-wrap"><div className="trend-bar" style={{ height: `${height}%` }} /></div>
            <span className="trend-label">{point.date.slice(5)}</span>
          </div>;
        })}
      </div>
    </section>
  </div></main>;
}
