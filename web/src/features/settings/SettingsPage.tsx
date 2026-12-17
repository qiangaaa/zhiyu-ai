import { useEffect, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/Button";
import { Select } from "@/components/ui/Select";
import { useToast } from "@/components/ui/Toast";
import { useAuth } from "@/hooks/useAuth";
import { notificationApi, userApi } from "@/lib/api";
import type { LandingPage, Theme } from "@/types";
import { ModelSettings } from "./ModelSettings";

/** 通知类型与展示文案；与后端 notification_service.NOTIFICATION_TYPES 一一对应。 */
const NOTIFY_TYPES = [
  ["kb_ready", "知识库索引完成", "文档解析并建好索引后在站内提醒"],
  ["kb_failed", "知识库处理失败", "文档解析失败时在站内提醒"],
  ["system", "系统通知", "管理员发布的系统消息"],
] as const;

type NotifyKey = (typeof NOTIFY_TYPES)[number][0];

export function SettingsPage() {
  const { settings, saveSettings, user, logout } = useAuth();
  const toast = useToast();
  const navigate = useNavigate();
  const location = useLocation();
  const queryClient = useQueryClient();
  const [saving, setSaving] = useState(false);
  const [oldPassword, setOldPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [changing, setChanging] = useState(false);

  /** 顶栏通知铃铛通过 #set-notify 跳转时，等设置区块渲染后滚动到站内通知。 */
  useEffect(() => {
    if (!location.hash) return;
    const timer = window.setTimeout(() => {
      document.getElementById(location.hash.slice(1))?.scrollIntoView({ behavior: "smooth", block: "start" });
    }, 120);
    return () => window.clearTimeout(timer);
  }, [location.hash]);

  const { data: notifications } = useQuery({
    queryKey: ["notifications"],
    queryFn: () => notificationApi.list(false, 1, 20),
  });

  const save = async (patch: {
    theme?: Theme; language?: "zh-CN" | "en-US"; default_landing_page?: LandingPage;
    notification_config?: Record<string, boolean>;
  }) => {
    setSaving(true);
    try { await saveSettings(patch); toast("设置已保存"); }
    catch (cause) { toast(cause instanceof Error ? `保存失败：${cause.message}` : "保存失败，已恢复原设置"); }
    finally { setSaving(false); }
  };

  const notifyConfig = settings?.notification_config ?? {};
  const isOn = (key: NotifyKey) => notifyConfig[key] !== false;
  const toggleNotify = (key: NotifyKey) => {
    // 只提交已知类型，避免把未知 key 写回服务端。
    const next: Record<string, boolean> = {};
    NOTIFY_TYPES.forEach(([name]) => { next[name] = name === key ? !isOn(name) : isOn(name); });
    void save({ notification_config: next });
  };

  const changePassword = async () => {
    if (!oldPassword || !newPassword) { toast("请填写当前密码与新密码"); return; }
    if (newPassword !== confirmPassword) { toast("两次输入的新密码不一致"); return; }
    setChanging(true);
    try {
      await userApi.changePassword(oldPassword, newPassword);
      toast("密码已修改，请重新登录");
      // 改密会吊销全部令牌，必须回到登录页重新登录。
      await logout();
      navigate("/login", { replace: true });
    } catch (cause) {
      toast(cause instanceof Error ? cause.message : "修改失败");
    } finally {
      setChanging(false);
    }
  };

  const markRead = async (id: string) => {
    try { await notificationApi.read(id); void queryClient.invalidateQueries({ queryKey: ["notifications"] }); }
    catch (cause) { toast(cause instanceof Error ? cause.message : "操作失败"); }
  };
  const markAllRead = async () => {
    try { await notificationApi.readAll(); void queryClient.invalidateQueries({ queryKey: ["notifications"] }); }
    catch (cause) { toast(cause instanceof Error ? cause.message : "操作失败"); }
  };

  const scrollTo = (id: string) => document.getElementById(id)?.scrollIntoView({ behavior: "smooth" });
  const theme = settings?.theme ?? "system";
  const unread = notifications?.unread_count ?? 0;

  return <main className="main-scroll"><div className="settings-tabs"><button className="settings-tab active" onClick={() => scrollTo("set-appearance")}>外观与语言</button><button className="settings-tab" onClick={() => scrollTo("set-models")}>模型列表</button><button className="settings-tab" onClick={() => scrollTo("set-password")}>更改密码</button><button className="settings-tab" onClick={() => scrollTo("set-notify")}>通知设置{unread > 0 ? `（${unread}）` : ""}</button><button className="settings-tab disabled" disabled>好友系统 · 即将支持</button></div>
    <section className="settings-section" id="set-appearance"><h4>外观与语言</h4><p className="sec-desc">调整界面显示方式，设置保存在本地账号中。</p><div className="theme-cards">{([["light", "浅色"], ["dark", "深色"], ["system", "跟随系统"]] as const).map(([value, label]) => <button className={`theme-card ${theme === value ? "active" : ""}`} disabled={saving} key={value} onClick={() => void save({ theme: value })}><div className={`theme-preview ${value === "dark" ? "dark" : value === "system" ? "auto" : ""}`} /><div className="tc-t">{label}</div></button>)}</div><div className="setting-row"><div><div className="sr-t">界面语言</div><div className="sr-d">界面文案切换仍在后续阶段开放，当前仅保存偏好</div></div><Select className="setting-select" value={settings?.language ?? "zh-CN"} disabled={saving} ariaLabel="界面语言" options={[{ value: "zh-CN", label: "简体中文" }, { value: "en-US", label: "English" }]} onChange={(value) => void save({ language: value as "zh-CN" | "en-US" })} /></div><div className="setting-row"><div><div className="sr-t">登录后默认进入</div><div className="sr-d">每次登录优先打开的页面</div></div><Select className="setting-select" value={settings?.default_landing_page ?? "chat"} disabled={saving} ariaLabel="登录后默认进入" options={[{ value: "chat", label: "通用对话" }, { value: "studio", label: "个人工坊" }, ...(user?.role === "admin" ? [{ value: "admin", label: "用户管理（管理员）" }] : [])]} onChange={(value) => void save({ default_landing_page: value as LandingPage })} /></div></section>
    <section className="settings-section" id="set-models"><h4>模型列表</h4><ModelSettings /></section>
    <section className="settings-section" id="set-password"><h4>更改密码</h4><p className="sec-desc">修改成功后当前所有设备的登录状态都会失效，需要重新登录。</p><div className="form-grid"><div className="field"><label>当前密码</label><input className="input" type="password" autoComplete="current-password" placeholder="请输入当前密码" value={oldPassword} onChange={(e) => setOldPassword(e.target.value)} /></div><div className="field"><label>新密码</label><input className="input" type="password" autoComplete="new-password" placeholder="至少 8 位，且不能全为同一字符" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} /></div><div className="field"><label>确认新密码</label><input className="input" type="password" autoComplete="new-password" placeholder="再输入一次新密码" value={confirmPassword} onChange={(e) => setConfirmPassword(e.target.value)} /></div></div><Button disabled={changing} onClick={() => void changePassword()}>{changing ? "正在修改…" : "保存密码"}</Button></section>
    <section className="settings-section" id="set-notify"><h4>通知设置</h4><p className="sec-desc">关闭某类通知后，系统不会再为该类事件写入站内消息。</p>{NOTIFY_TYPES.map(([key, label, desc]) => <div className="setting-row" key={key}><div><div className="sr-t">{label}</div><div className="sr-d">{desc}</div></div><span className={`toggle ${isOn(key) ? "on" : ""}`} role="switch" aria-checked={isOn(key)} aria-label={label} onClick={() => toggleNotify(key)} /></div>)}
      <div className="setting-row"><div><div className="sr-t">站内通知</div><div className="sr-d">共 {notifications?.total ?? 0} 条，未读 {unread} 条</div></div><Button variant="ghost" size="sm" disabled={unread === 0} onClick={() => void markAllRead()}>全部已读</Button></div>
      {notifications?.items.length ? notifications.items.map((item) => <div className="setting-row" key={item.id}><div><div className="sr-t">{item.read ? item.content : <b>{item.content}</b>}</div><div className="sr-d">{new Date(item.created_at).toLocaleString("zh-CN")} · {item.read ? "已读" : "未读"}</div></div>{item.read ? null : <button className="link" onClick={() => void markRead(item.id)}>标记已读</button>}</div>) : <p className="sec-desc">暂无站内通知。文档解析完成或失败时会在这里提醒你。</p>}
    </section>
  </main>;
}
