import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/Button";
import { Select } from "@/components/ui/Select";
import { useToast } from "@/components/ui/Toast";
import { adminApi } from "@/lib/api";
import type { RegistrationInvite, RegistrationSettings } from "@/types";

interface Props { onClose: () => void }

export function InviteSettings({ onClose }: Props) {
  const toast = useToast();
  const [settings, setSettings] = useState<RegistrationSettings | null>(null);
  const [invites, setInvites] = useState<RegistrationInvite[]>([]);
  const [creating, setCreating] = useState(false);
  const [note, setNote] = useState("");
  const [maxUses, setMaxUses] = useState(1);
  const [expiresDays, setExpiresDays] = useState<number | "">("");
  const [newCode, setNewCode] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [s, list] = await Promise.all([adminApi.registrationSettings(), adminApi.invites()]);
      setSettings(s); setInvites(list);
    } catch (e) { toast(e instanceof Error ? e.message : "加载失败"); }
  }, [toast]);

  useEffect(() => { void load(); }, [load]);

  const toggle = async (patch: { allow_self_registration?: boolean; require_invite?: boolean }) => {
    try { setSettings(await adminApi.patchRegistrationSettings(patch)); toast("设置已更新"); }
    catch (e) { toast(e instanceof Error ? e.message : "更新失败"); }
  };

  const generate = async () => {
    try {
      const r = await adminApi.createInvite({
        note: note.trim() || undefined,
        max_uses: maxUses,
        expires_in_days: expiresDays === "" ? undefined : Number(expiresDays),
      });
      setNewCode(r.code);
      setCreating(false); setNote(""); setMaxUses(1); setExpiresDays("");
      await load();
    } catch (e) { toast(e instanceof Error ? e.message : "生成失败"); }
  };

  const disable = async (inv: RegistrationInvite) => {
    try { await adminApi.patchInvite(inv.id, !inv.disabled); toast("已更新"); await load(); }
    catch (e) { toast(e instanceof Error ? e.message : "操作失败"); }
  };

  const copy = async (text: string) => {
    try { await navigator.clipboard.writeText(text); toast("已复制"); }
    catch { toast("复制失败，请手动选择复制"); }
  };

  // 三种状态：.env 主码可用 / 数据库邀请码可用 /
  // 确实无码可用。把主码计入 active_invite_count
  // 会导致列表空白却提示「1 个可用」，同样误导。
  const hasMaster = !!settings?.master_code_configured;
  const hasDbInvites = (settings?.active_invite_count ?? 0) > 0;
  const warnNoInvite = !!settings?.require_invite && !hasMaster && !hasDbInvites;

  return <div className="modal-backdrop" onClick={onClose}>
    <div className="modal" style={{ maxWidth: 760 }} onClick={(e) => e.stopPropagation()}>
      <h3 style={{ marginTop: 0 }}>注册设置</h3>

      {hasMaster && settings?.require_invite && <div className="info-banner" style={{ marginBottom: 14 }}>
        ✅ .env 中配置了应急主码，注册可用（该码不显示在下方列表、不计数）。
      </div>}

      {warnNoInvite && <div className="info-banner" style={{ marginBottom: 14 }}>
        ⚠ 当前注册需要邀请码，但没有可用邀请码，用户将无法注册。
        <Button size="sm" onClick={() => setCreating(true)}>生成邀请码</Button>
      </div>}

      {!warnNoInvite && hasDbInvites && <p className="sec-desc" style={{ marginBottom: 14 }}>当前有 {settings?.active_invite_count} 个可用邀请码。</p>}

      <div className="setting-row">
        <div><div className="sr-t">允许自助注册</div><div className="sr-d">关闭后仅管理员可建号（.env 的 ALLOW_SELF_REGISTRATION=false 会强制关闭）</div></div>
        <span className={`toggle ${settings?.allow_self_registration ? "on" : ""}`}
          onClick={() => settings && void toggle({ allow_self_registration: !settings.allow_self_registration })} />
      </div>
      <div className="setting-row">
        <div><div className="sr-t">注册需要邀请码</div><div className="sr-d">开启后需持有效邀请码才能注册</div></div>
        <span className={`toggle ${settings?.require_invite ? "on" : ""}`}
          onClick={() => settings && void toggle({ require_invite: !settings.require_invite })} />
      </div>

      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 18 }}>
        <h4 style={{ margin: 0 }}>邀请码</h4>
        <Button size="sm" variant="soft" onClick={() => setCreating(true)}>生成邀请码</Button>
      </div>

      <div style={{ marginTop: 10, maxHeight: 260, overflowY: "auto" }}>
        {invites.length === 0 ? <p className="sec-desc">暂无邀请码。</p> : invites.map((inv) => {
          const expired = inv.expires_at && new Date(inv.expires_at) < new Date();
          const exhausted = inv.used_count >= inv.max_uses;
          const state = inv.disabled ? "已停用" : expired ? "已过期" : exhausted ? "已用完" : "可用";
          const stateClass = inv.disabled || expired || exhausted ? "" : "green";
          return <div className="info-item" key={inv.id}>
            <span className="k"><b>{inv.code_hint}…</b> <span className={`badge ${stateClass}`}>{state}</span><br />
              <span className="text-sm faint">{inv.used_count}/{inv.max_uses} 次 · {inv.expires_at ? `有效期至 ${new Date(inv.expires_at).toLocaleDateString("zh-CN")}` : "永久有效"}{inv.note ? ` · ${inv.note}` : ""}</span></span>
            <span className="v"><button className="link" onClick={() => void disable(inv)}>{inv.disabled ? "启用" : "停用"}</button></span>
          </div>;
        })}
      </div>

      {creating && <div className="modal-backdrop" onClick={() => setCreating(false)}>
        <div className="modal" onClick={(e) => e.stopPropagation()}>
          <h3 style={{ marginTop: 0 }}>生成邀请码</h3>
          <div className="field"><label>备注（选填）</label><input className="input" value={note} onChange={(e) => setNote(e.target.value)} placeholder="例如：研发部 12 月批次" autoFocus /></div>
          <div className="field"><label>可用次数</label><Select
            value={String(maxUses)}
            ariaLabel="邀请码可用次数"
            options={[{ value: "1", label: "1 次（一次性）" }, { value: "5", label: "5 次" }, { value: "20", label: "20 次" }, { value: "1000", label: "不限" }]}
            onChange={(value) => setMaxUses(Number(value))}
          /></div>
          <div className="field"><label>有效期</label><Select
            value={String(expiresDays)}
            ariaLabel="邀请码有效期"
            options={[{ value: "1", label: "1 天" }, { value: "7", label: "7 天" }, { value: "30", label: "30 天" }, { value: "", label: "永久有效" }]}
            onChange={(value) => setExpiresDays(value === "" ? "" : Number(value))}
          /></div>
          <div className="modal-actions"><Button variant="ghost" onClick={() => setCreating(false)}>取消</Button><Button onClick={() => void generate()}>生成</Button></div>
        </div>
      </div>}

      {newCode && <div className="modal-backdrop" onClick={() => setNewCode(null)}>
        <div className="modal" onClick={(e) => e.stopPropagation()}>
          <h3 style={{ marginTop: 0 }}>邀请码已生成</h3>
          <p className="sec-desc">仅显示这一次，请立即复制发给需要注册的同事。</p>
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <input className="input" readOnly value={newCode} style={{ fontFamily: "monospace", fontSize: 16 }} onFocus={(e) => e.target.select()} />
            <Button size="sm" onClick={() => void copy(newCode)}>复制</Button>
          </div>
          <div className="modal-actions"><Button onClick={() => setNewCode(null)}>完成</Button></div>
        </div>
      </div>}

      <div className="modal-actions"><Button onClick={onClose}>关闭</Button></div>
    </div>
  </div>;
}
