import { useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { useAuth } from "@/hooks/useAuth";
import { landingPath } from "@/lib/landing";
import { ForgotPasswordDialog } from "./ForgotPasswordDialog";

export function LoginPage() {
  const location = useLocation();
  const registered = (location.state as { registered?: string } | null)?.registered;
  const [username, setUsername] = useState(registered ?? "");
  const [password, setPassword] = useState("");
  const [remember, setRemember] = useState(true);
  const [error, setError] = useState(registered ? `账号 ${registered} 已注册，请登录` : "");
  const [forgotOpen, setForgotOpen] = useState(false);
  const { login, loading } = useAuth();
  const navigate = useNavigate();
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError("");
    try {
      const settings = await login(username.trim(), password, remember);
      navigate(landingPath(settings.default_landing_page), { replace: true });
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "登录失败，请稍后重试");
    }
  };
  return <div className="auth-page">
    <div className="auth-visual">
      <div className="auth-brand"><img className="auth-brand-logo" src="/assets/brand-logo.png" alt="云翼天衡 · 翊鸣" /></div>
      <div className="auth-hero">
        <h1>让每个想法，<br />都有<em>专属的智能助手</em></h1>
        <p>本地部署、离线可用。用你的文档搭建懂业务的专业助手，或直接开始一场高质量对话。</p>
        <div className="auth-features">
          <div className="auth-feature"><span className="fi"><Icon name="shield" size="sm" /></span><span>全离线运行，数据不出内网</span></div>
          <div className="auth-feature"><span className="fi"><Icon name="book" size="sm" /></span><span>上传文档即建知识库，回答有据可依</span></div>
          <div className="auth-feature"><span className="fi"><Icon name="bot" size="sm" /></span><span>自由接入本地模型与多供应商服务</span></div>
        </div>
        <div className="mock-window"><div className="mw-top"><i className="dot" /><i className="dot" /><i className="dot" /><span className="text-sm faint" style={{ marginLeft: 8 }}>售后咨询助手 · 本地模型推理中</span></div><div className="mw-body"><div className="mw-bubble">我查到《售后服务规范》中，7 天内无理由退货需要满足商品完好条件，我帮你整理一下流程。</div></div><div className="mw-body"><div className="mw-bubble user">退货流程是怎样的？</div></div></div>
      </div>
      <div className="auth-foot">© 2026 翊鸣 · 本地部署版本</div>
    </div>
    <div className="auth-form-wrap"><form className="auth-card" onSubmit={submit}>
      <h2>欢迎回来</h2><p className="sub">使用你的本地账号登录</p>
      {error && <div className="form-error" role="alert">{error}</div>}
      <div className="field"><label htmlFor="username">用户名</label><div className="input-wrap"><Icon name="user" /><input id="username" autoComplete="username" className="input with-icon" value={username} onChange={(e) => setUsername(e.target.value)} placeholder="请输入用户名" required /></div></div>
      <div className="field"><label htmlFor="password">密码</label><div className="input-wrap"><Icon name="lock" /><input id="password" autoComplete="current-password" className="input with-icon" type="password" value={password} onChange={(e) => setPassword(e.target.value)} placeholder="请输入密码" required /></div></div>
      <div className="auth-row"><label className="checkline"><input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} hidden /><span className={`checkbox ${remember ? "on" : ""}`}>{remember && <Icon name="check" />}</span>记住我</label><span className="link" onClick={() => setForgotOpen(true)}>忘记密码？</span></div>
      <Button type="submit" className="auth-submit" disabled={loading}>{loading ? "登录中…" : <>登录 <Icon name="arrow" size="sm" /></>}</Button>
      <div className="auth-row"><span className="sub" style={{ margin: 0 }}>还没有账号？</span><Link className="link" to="/register">立即注册</Link></div>
      <div className="offline-note"><Icon name="shield" size="sm" /><span>当前为离线部署环境，仅支持本地账号登录，无需验证码或第三方登录。</span></div>
    </form></div>
    {forgotOpen && <ForgotPasswordDialog initialUsername={username} onClose={() => setForgotOpen(false)} onDone={(msg) => { setForgotOpen(false); setError(msg); }} />}
  </div>;
}
