import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/Button";
import { authApi } from "@/lib/api";

interface Props {
  initialUsername: string;
  onClose: () => void;
  onDone: (message: string) => void;
}

export function ForgotPasswordDialog({ initialUsername, onClose, onDone }: Props) {
  const [username, setUsername] = useState(initialUsername);
  const [step, setStep] = useState<"ask" | "answer" | "password">("ask");
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState("");
  const [token, setToken] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const next = async (event: FormEvent) => {
    event.preventDefault();
    setError(""); setBusy(true);
    try {
      if (step === "ask") {
        const data = await authApi.securityQuestion(username.trim());
        if (!data.question) throw new Error("该账号未设置密保问题，请联系管理员");
        setQuestion(data.question); setStep("answer");
      } else if (step === "answer") {
        const data = await authApi.resetPassword(username.trim(), answer.trim());
        setToken(data.reset_token); setStep("password");
      } else {
        await authApi.confirmReset(token, newPassword);
        onDone("密码已重置，请用新密码登录");
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "操作失败，请稍后重试");
    } finally {
      setBusy(false);
    }
  };

  return <div className="modal-backdrop" onClick={onClose}>
    <form className="modal" onClick={(e) => e.stopPropagation()} onSubmit={next}>
      <h3 style={{ marginTop: 0 }}>找回密码</h3>
      <p className="sec-desc">{step === "ask" ? "输入用户名，先获取你的密保问题。" : step === "answer" ? "回答密保问题以验证身份。" : "设置新密码（至少 8 位）。"}</p>
      {error && <div className="form-error" role="alert">{error}</div>}
      {step === "ask" && <input className="input" value={username} onChange={(e) => setUsername(e.target.value)} placeholder="用户名" required autoFocus />}
      {step === "answer" && <><div className="sr-t" style={{ marginBottom: 8 }}>{question}</div><input className="input" type="password" value={answer} onChange={(e) => setAnswer(e.target.value)} placeholder="密保答案" required autoFocus /></>}
      {step === "password" && <input className="input" type="password" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} placeholder="新密码（至少 8 位）" minLength={8} required autoFocus />}
      <div className="modal-actions"><Button type="button" variant="ghost" onClick={onClose}>取消</Button><Button type="submit" disabled={busy}>{busy ? "请稍候…" : step === "password" ? "确认重置" : "下一步"}</Button></div>
    </form>
  </div>;
}
