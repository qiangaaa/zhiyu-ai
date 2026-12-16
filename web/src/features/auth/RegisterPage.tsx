import { useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { authApi } from "@/lib/api";

export function RegisterPage() {
  const [form, setForm] = useState({
    username: "",
    display_name: "",
    password: "",
    confirm: "",
    employee_no: "",
    invite_code: "",
    security_question: "",
    security_answer: "",
  });
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const navigate = useNavigate();
  const { data: config } = useQuery({ queryKey: ["registration-config"], queryFn: authApi.registrationConfig });
  const set = (field: keyof typeof form) => (event: React.ChangeEvent<HTMLInputElement>) =>
    setForm((prev) => ({ ...prev, [field]: event.target.value }));

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError("");
    if (form.password !== form.confirm) {
      setError("两次输入的密码不一致");
      return;
    }
    setLoading(true);
    try {
      await authApi.register({
        username: form.username.trim(),
        display_name: form.display_name.trim(),
        password: form.password,
        employee_no: form.employee_no.trim() || undefined,
        invite_code: form.invite_code.trim() || undefined,
        security_question: form.security_question.trim(),
        security_answer: form.security_answer.trim(),
      });
      navigate("/login", { replace: true, state: { registered: form.username.trim() } });
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "注册失败，请稍后重试");
    } finally {
      setLoading(false);
    }
  };

  return <div className="auth-page">
    <div className="auth-visual">
      <div className="auth-brand"><img className="auth-brand-logo" src="/assets/brand-logo.png" alt="云翼天衡 · 翊鸣" /></div>
      <div className="auth-hero">
        <h1>加入翊鸣，<br />开启<em>本地智能办公</em></h1>
        <p>创建你的本地账号，用专属密码和密保问题保护数据。所有信息只保存在这台内网服务器上。</p>
        <div className="auth-features">
          <div className="auth-feature"><span className="fi"><Icon name="shield" size="sm" /></span><span>密码与密保答案均加盐哈希存储</span></div>
          <div className="auth-feature"><span className="fi"><Icon name="user" size="sm" /></span><span>注册后自动创建个人工作区</span></div>
          <div className="auth-feature"><span className="fi"><Icon name="book" size="sm" /></span><span>密保问题用于忘记密码时自助找回</span></div>
        </div>
      </div>
      <div className="auth-foot">© 2026 翊鸣 · 本地部署版本</div>
    </div>
    <div className="auth-form-wrap"><form className="auth-card register-card" onSubmit={submit}>
      <h2>创建本地账号</h2><p className="sub">填写资料完成注册</p>
      {error && <div className="form-error" role="alert">{error}</div>}
      <div className="field"><label htmlFor="reg-username">用户名</label><div className="input-wrap"><Icon name="user" /><input id="reg-username" autoComplete="username" className="input with-icon" value={form.username} onChange={set("username")} placeholder="至少 3 位，字母数字下划线" required /></div></div>
      <div className="field"><label htmlFor="reg-display">显示名称</label><div className="input-wrap"><Icon name="user" /><input id="reg-display" className="input with-icon" value={form.display_name} onChange={set("display_name")} placeholder="你的姓名或昵称" required /></div></div>
      <div className="field"><label htmlFor="reg-employee">工号（选填）</label><div className="input-wrap"><Icon name="user" /><input id="reg-employee" className="input with-icon" value={form.employee_no} onChange={set("employee_no")} placeholder="便于管理员识别，不可重复" maxLength={32} /></div></div>
      {config?.invite_required && <div className="field"><label htmlFor="reg-invite">邀请码</label><div className="input-wrap"><Icon name="shield" /><input id="reg-invite" className="input with-icon" value={form.invite_code} onChange={set("invite_code")} placeholder="请联系管理员获取" required /></div></div>}
      <div className="field"><label htmlFor="reg-password">密码</label><div className="input-wrap"><Icon name="lock" /><input id="reg-password" autoComplete="new-password" className="input with-icon" type="password" value={form.password} onChange={set("password")} placeholder="至少 8 位" required /></div></div>
      <div className="field"><label htmlFor="reg-confirm">确认密码</label><div className="input-wrap"><Icon name="lock" /><input id="reg-confirm" autoComplete="new-password" className="input with-icon" type="password" value={form.confirm} onChange={set("confirm")} placeholder="再输入一次密码" required /></div></div>
      <div className="field"><label htmlFor="reg-question">密保问题</label><div className="input-wrap"><Icon name="shield" /><input id="reg-question" className="input with-icon" value={form.security_question} onChange={set("security_question")} placeholder="例如：你母亲的姓名？" required /></div></div>
      <div className="field"><label htmlFor="reg-answer">密保答案</label><div className="input-wrap"><Icon name="lock" /><input id="reg-answer" className="input with-icon" value={form.security_answer} onChange={set("security_answer")} placeholder="忘记密码时用于验证身份" required /></div></div>
      <Button type="submit" className="auth-submit" disabled={loading || (config ? !config.allow_self_registration : false)}>{config && !config.allow_self_registration ? "注册已关闭" : loading ? "注册中…" : <>注册 <Icon name="arrow" size="sm" /></>}</Button>
      <div className="auth-row"><span className="sub" style={{ margin: 0 }}>已有账号？</span><Link className="link" to="/login">返回登录</Link></div>
      <div className="offline-note"><Icon name="shield" size="sm" /><span>账号仅存储在本机内网服务器，密保答案加密保存，不会外传。</span></div>
    </form></div>
  </div>;
}
