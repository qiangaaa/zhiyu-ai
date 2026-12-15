import { useEffect, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import { PageHeader } from "@/components/common/PageHeader";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { Select } from "@/components/ui/Select";
import { useToast } from "@/components/ui/Toast";
import { cn } from "@/lib/utils";
import {
  agentDevices,
  agentKbs,
  agentTools,
  agents,
  task,
  type AgentArtifact,
  type AgentTimelineItem,
  type AgentTone,
} from "./data";
import "./agent.css";

function toneClass(tone: AgentTone) {
  return `ag-tone-${tone}`;
}

function nowTime() {
  const now = new Date();
  return `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;
}

/**
 * 办公 Agent 工作台（前端先行版，mock 数据）。
 * 展示执行计划、工具调用、人工确认、产物和审计；不连接后端 Agent 运行时。
 */
export function AgentWorkbenchPage() {
  const toast = useToast();
  const [selectedAgent, setSelectedAgent] = useState("reimburse");
  const [approval, setApproval] = useState<"pending" | "allowed" | "denied">("pending");
  const [taskStatus, setTaskStatus] = useState<"running" | "stopped">("running");
  const [artifacts, setArtifacts] = useState<AgentArtifact[]>(task.artifacts);
  const [extra, setExtra] = useState<AgentTimelineItem[]>([]);
  const [draft, setDraft] = useState("");
  const [composing, setComposing] = useState(false);
  const [boundKbs, setBoundKbs] = useState<string[]>(agentKbs.filter((kb) => kb.enabled).map((kb) => kb.id));
  const [kbOpen, setKbOpen] = useState(false);
  const [deviceId, setDeviceId] = useState(agentDevices[0]?.id ?? "");
  const [setupOpen, setSetupOpen] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);
  const device = agentDevices.find((item) => item.id === deviceId);
  const hasSession = device?.id === task.deviceId;
  const detectedOs = typeof navigator !== "undefined" && /Windows/i.test(navigator.userAgent) ? "Windows" : "麒麟/Linux";

  // 实际接入后：服务端没有当前设备/当前 OS 的在线 Runner 时自动弹出安装引导。
  // mock 已有 Windows 设备，这里通过顶部「安装 Runner」按钮预览。
  useEffect(() => {
    if (!agentDevices.some((item) => item.online)) setSetupOpen(true);
  }, []);

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end" });
  }, [extra.length, approval, taskStatus]);

  const resetTask = () => {
    setApproval("pending");
    setTaskStatus("running");
    setArtifacts(task.artifacts);
    setExtra([]);
    setDraft("");
    setSelectedAgent("reimburse");
    toast("已新建任务（演示数据）");
  };

  const allowWrite = (always: boolean) => {
    if (taskStatus === "stopped") return;
    setApproval("allowed");
    setTaskStatus("running");
    setArtifacts((prev) => prev.map((item) => (
      item.id === "f1" ? { ...item, status: "done", meta: "已生成 · 等待下载" } : item
    )));
    toast(always ? "已允许本任务内的写入操作（演示数据）" : "已允许写入，汇总表已生成（演示数据）");
  };

  const denyWrite = () => {
    setApproval("denied");
    setArtifacts((prev) => prev.map((item) => (
      item.id === "f1" ? { ...item, status: "cancelled", meta: "未写入" } : item
    )));
    toast("已拒绝写入，Agent 保留核对结果（演示数据）");
  };

  const stopTask = () => {
    setTaskStatus("stopped");
    toast("已停止当前任务（演示数据）");
  };

  const sendMessage = () => {
    const text = draft.trim();
    if (!text || taskStatus === "stopped") return;
    const time = nowTime();
    setExtra((prev) => [
      ...prev,
      { kind: "user", id: `local-u-${Date.now()}`, time, text },
      { kind: "assistant", id: `local-a-${Date.now() + 1}`, time, text: "收到补充说明，我会按这个要求继续核对并更新汇总表（演示数据）。" },
    ]);
    setDraft("");
  };

  const onComposerKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !composing && !event.nativeEvent.isComposing) {
      event.preventDefault();
      sendMessage();
    }
  };

  const toggleKb = (id: string) => {
    setBoundKbs((prev) => (prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]));
  };

  const downloadRunner = (target: string) => {
    toast(`已从当前服务器开始下载 ${target} Runner 安装包（演示数据）`);
  };

  const completedSteps = approval === "allowed" ? 4 : 2;
  const statusLabel = approval === "allowed" ? "已完成" : taskStatus === "stopped" ? "已停止" : "执行中 · 第 3/4 步";
  const statusTone = approval === "allowed" ? "green" : taskStatus === "stopped" ? "" : "amber";
  const currentStep = approval === "allowed" ? "4 / 4" : "3 / 4";
  const timeline: AgentTimelineItem[] = [...task.timeline, ...extra];

  return (
    <main className="ag-page">
      <PageHeader
        title="办公 Agent 工作台"
        description="把目标交给 Agent：内置工具自动拆解执行；写入与系统操作由你确认。不同设备的会话彼此独立。"
      >
        <label className="ag-device-wrap">
          <span>执行设备</span>
          <Select
            className="ag-device-select"
            value={deviceId}
            onChange={setDeviceId}
            ariaLabel="执行设备"
            options={agentDevices.map((item) => ({ value: item.id, label: item.name }))}
          />
          <span className={cn("ag-device-status", device?.online && "on")}>{device?.online ? "在线" : "离线"}</span>
        </label>
        <Button variant="ghost" onClick={() => toast("任务历史将在后端接入后开放（演示）")}>
          <Icon name="clock" size="sm" />任务历史
        </Button>
        <button type="button" className="ag-install-btn" onClick={() => setSetupOpen(true)}>
          <Icon name="upload" size="sm" />安装 Runner
        </button>
        <Button onClick={resetTask} disabled={!device?.online}><Icon name="plus" size="sm" />新建任务</Button>
      </PageHeader>

      <div className={cn("ag-layout", !hasSession && "no-session")}>
        <aside className="ag-card ag-side">
          <p className="ag-label">内置 AGENT</p>
          {agents.map((agent) => (
            <button
              type="button"
              className={cn("ag-agent-item", agent.id === selectedAgent && "active")}
              key={agent.id}
              onClick={() => {
                if (agent.id !== "reimburse") {
                  toast("演示数据：仅差旅报销助手有进行中任务");
                  return;
                }
                setSelectedAgent(agent.id);
              }}
            >
              <span className={cn("ag-avatar", toneClass(agent.tone))}>{agent.initials}</span>
              <span className="ag-agent-main">
                <strong>{agent.name}</strong>
                <span>{agent.role}</span>
              </span>
              <span className="ag-agent-state" />
            </button>
          ))}

          <p className="ag-label" style={{ marginTop: 18 }}>最近任务</p>
          {hasSession ? (
            <>
              <button type="button" className="ag-recent active" onClick={() => toast("当前任务：10 月差旅报销核对")}>
                <span className="ag-dot" />10 月差旅报销核对<span>进行中</span>
              </button>
              <button type="button" className="ag-recent" onClick={() => toast("任务历史将在后端接入后开放（演示）")}>
                <span className="ag-dot green" />Q3 发票汇总<span>已完成</span>
              </button>
              <button type="button" className="ag-recent" onClick={() => toast("任务历史将在后端接入后开放（演示）")}>
                <span className="ag-dot green" />员工手册问答<span>已完成</span>
              </button>
            </>
          ) : (
            <div className="ag-recent-none">当前设备暂无会话；会话不会从其他设备继承。</div>
          )}

          <div className="ag-side-note">
            <b><Icon name="shield" size="sm" /> 权限边界</b><br />
            工具由系统内置，用户不需要选择。执行前自动识别运行环境（麒麟 / Windows）与沙箱能力，检测不通过不会执行。
            <br />上下文自动压缩，可连续对话和调用工具，直到任务完成或你手动停止。
            <br />会话和本地文件仅属于当前设备；切换设备不会继承会话，也不能访问另一台电脑的文件。
            <div className="ag-tools-inline">
              {agentTools.map((tool) => <span key={tool.id}>{tool.name}</span>)}
            </div>
          </div>
        </aside>

        {!hasSession && (
          <section className="ag-card ag-device-empty">
            <span className="ag-device-empty-ico"><Icon name="grid" /></span>
            <h3>{device?.name ?? "当前设备"}暂无会话</h3>
            <p>
              会话和本地文件只属于当前设备。切换到其他设备不会继承会话历史，也不能操作另一台电脑中的文件。
              当前设备的作业能力：{device?.online ? "在线" : "离线"}。
            </p>
            <div className="ag-device-empty-hint">回到「办公室 Windows 11」可查看该设备的演示会话</div>
          </section>
        )}

        <section className="ag-card ag-task">
          <div className="ag-task-head">
            <div>
              <span className="ag-chip blue">任务 #{task.id}</span>
              <h2>{task.title}</h2>
              <div className="ag-meta">{task.agentName} · 发起于 {task.started} · 共 {task.steps.length} 步</div>
            </div>
            <div className="ag-task-status">
              <span className={cn("ag-chip", statusTone)}>
                {taskStatus !== "stopped" && approval !== "allowed" && <span className="ag-dot amber" />}
                {statusLabel}
              </span>
              <Button size="sm" variant="ghost" disabled={taskStatus === "stopped" || approval === "allowed"} onClick={stopTask}>
                停止任务
              </Button>
            </div>
          </div>

          <div className="ag-plan">
            {task.steps.map((step, index) => {
              const done = index < completedSteps;
              const current = index === completedSteps && approval !== "allowed" && taskStatus !== "stopped";
              return (
                <span className={cn("ag-pstep", done && "done", current && "current")} key={step}>
                  <span className="ag-pdot">
                    {done ? <Icon name="check" size="sm" /> : index + 1}
                  </span>
                  {step}
                  {index < task.steps.length - 1 && <span className="ag-parrow">›</span>}
                </span>
              );
            })}
            <span className="ag-plan-limit">持续执行 · 已用 {Math.max(completedSteps, 2)} 步</span>
          </div>

          <div className="ag-conv">
            <div className="ag-day">今天 · 20:08</div>
            {timeline.map((item) => (
              <div key={item.id}>
                {item.kind === "tool" ? (
                  <div className={cn("ag-tool", item.status === "warn" && "warn")}>
                    <div className="ag-tool-head">
                      <span className="ag-tool-ico"><Icon name={item.status === "warn" ? "shield" : "sheet"} size="sm" /></span>
                      <span className="ag-tool-name">{item.toolName}</span>
                      <span className="ag-tool-desc">{item.toolDesc}</span>
                      <span className={cn("ag-tool-status", item.status === "warn" ? "warn" : "ok")}>
                        {item.status === "warn" ? "发现 3 处异常" : "完成"}
                      </span>
                    </div>
                    <div className="ag-tool-result">{item.toolResult}</div>
                  </div>
                ) : (
                  <div className={cn("ag-msg", item.kind === "user" && "user")}>
                    <span className={cn("ag-msg-avatar", item.kind === "user" ? "ag-tone-self" : toneClass("blue"))}>
                      {item.kind === "user" ? "我" : "报"}
                    </span>
                    <div className="ag-msg-wrap">
                      <div className="ag-msg-meta">{item.kind === "user" ? `你 · ${item.time}` : `差旅报销助手 · ${item.time}`}</div>
                      <div className={cn("ag-bubble", item.kind === "user" && "user")}>{item.text}</div>
                    </div>
                  </div>
                )}
              </div>
            ))}

            {taskStatus === "running" && approval === "pending" && (
              <div className="ag-approval">
                <h4><Icon name="lock" size="sm" /> 等待你确认：写入文件</h4>
                <p>Agent 将生成并写入 <b>财务/10月差旅汇总.xlsx</b>，包含 12 人汇总与 3 条异常说明；不会覆盖原报销表。</p>
                <div className="ag-approval-actions">
                  <Button size="sm" onClick={() => allowWrite(false)}>允许这一次</Button>
                  <Button size="sm" variant="soft" onClick={() => allowWrite(true)}>本任务始终允许</Button>
                  <Button size="sm" variant="ghost" onClick={denyWrite}>拒绝</Button>
                </div>
                <div className="ag-approval-hint">写入类工具 · 操作会记录审计 · 也可以直接在输入框回复“允许执行”</div>
              </div>
            )}
            {approval === "allowed" && (
              <div className="ag-result-note ok">
                <Icon name="check" size="sm" /> 已允许写入：<b>财务/10月差旅汇总.xlsx</b> 已生成（演示数据）。
              </div>
            )}
            {approval === "denied" && (
              <div className="ag-result-note">
                <Icon name="shield" size="sm" /> 已拒绝写入；Agent 保留核对结果，未修改任何文件（演示数据）。
              </div>
            )}
            {taskStatus === "stopped" && (
              <div className="ag-result-note">
                <Icon name="clock" size="sm" /> 任务已停止；未执行的步骤不会继续（演示数据）。
              </div>
            )}
            <div ref={endRef} />
          </div>

          <div className="ag-composer">
            <div className="ag-composer-box">
              <textarea
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={onComposerKeyDown}
                onCompositionStart={() => setComposing(true)}
                onCompositionEnd={() => setComposing(false)}
                placeholder={taskStatus === "stopped" ? "任务已停止，新建任务后可继续…" : "继续给 Agent 补充要求…"}
                disabled={taskStatus === "stopped"}
                rows={2}
              />
              <div className="ag-composer-tools">
                <span className="ag-chip"><Icon name="sliders" size="sm" />内置工具 6</span>
                <span className="ag-chip"><Icon name="clock" size="sm" />上下文 8.4k</span>
                <span className="ag-spacer" />
                <span className="ag-chip">Qwen3-32B</span>
                <button type="button" className="ag-send-btn" disabled={!draft.trim() || taskStatus === "stopped"} onClick={sendMessage} title="发送">
                  <Icon name="send" size="sm" />
                </button>
              </div>
            </div>
            <div className="ag-kb-bar">
              <span className="ag-kb-label"><Icon name="book" size="sm" />知识库</span>
              <div className="ag-kb-chips">
                {boundKbs.map((id) => {
                  const kb = agentKbs.find((item) => item.id === id);
                  if (!kb) return null;
                  return (
                    <span className="ag-kb-chip" key={id}>
                      {kb.name}
                      <button type="button" aria-label={`移除 ${kb.name}`} onClick={() => toggleKb(id)}>×</button>
                    </span>
                  );
                })}
                {boundKbs.length === 0 && <span className="ag-kb-empty">未绑定知识库</span>}
              </div>
              <button type="button" className="ag-kb-add" onClick={() => setKbOpen(true)}>
                <Icon name="plus" size="sm" />添加知识库
              </button>
            </div>
            <div className="ag-hint">当前为前端演示数据；Agent 运行时、工具执行和文件写入将在后端接入后生效。</div>
          </div>
        </section>

        <aside className="ag-right">
          <div className="ag-card ag-stage">
            <h3>任务产物</h3>
            {artifacts.map((item) => (
              <div className="ag-file-row" key={item.id}>
                <span className="ag-file-ico"><Icon name={item.icon} size="sm" /></span>
                <div className="ag-file-main">
                  <strong>{item.name}</strong>
                  <span>{item.meta}</span>
                </div>
                <span className={cn("ag-chip", item.status === "done" && "green", item.status === "pending" && "amber")}>
                  {item.status === "done" ? "已生成" : item.status === "cancelled" ? "未写入" : "待确认"}
                </span>
              </div>
            ))}
            <button type="button" className="ag-link" onClick={() => toast("打开工作目录将在后端接入后开放（演示）")}>打开工作目录 →</button>
          </div>

          <div className="ag-card ag-stage">
            <h3>运行信息</h3>
            <div className="ag-kv"><span>当前步骤</span><b>{currentStep}</b></div>
            <div className="ag-meter"><i style={{ width: `${approval === "allowed" ? 100 : 68}%` }} /></div>
            <div className="ag-kv"><span>工具调用</span><b>5 次</b></div>
            <div className="ag-kv"><span>已用时间</span><b>01:12</b></div>
            <div className="ag-kv"><span>上下文</span><b>8.4k · 自动压缩</b></div>
            <div className="ag-kv"><span>执行位置</span><b>/workspace/finance</b></div>
            <div className="ag-kv"><span>内置工具</span><b>6 项 · 固定</b></div>
            <div className="ag-kv"><span>运行环境</span><b>运行时自动识别</b></div>
            <div className="ag-kv"><span>沙箱</span><b>工作目录隔离</b></div>
          </div>

          <div className="ag-card ag-stage">
            <h3>审计与确认</h3>
            {task.audit.map((item) => (
              <div className="ag-audit-row" key={item.tool}>
                <b>{item.tool}</b><span>{item.text}</span><time>{item.time}</time>
              </div>
            ))}
            <div className="ag-audit-row">
              <b className={cn(approval === "pending" && "amber", approval === "denied" && "red")}>sheet.write</b>
              <span>{approval === "allowed" ? "已允许写入" : approval === "denied" ? "用户拒绝" : taskStatus === "stopped" ? "任务已停止" : "等待确认"}</span>
              <time>{approval === "pending" ? "—" : "20:09"}</time>
            </div>
            <button type="button" className="ag-link" onClick={() => toast("完整审计记录将在后端接入后开放（演示）")}>查看完整审计记录 →</button>
          </div>
        </aside>
      </div>

      {kbOpen && (
        <div className="ag-kb-mask" onClick={() => setKbOpen(false)}>
          <div className="ag-kb-modal" role="dialog" aria-modal="true" aria-label="添加知识库" onClick={(event) => event.stopPropagation()}>
            <div className="ag-kb-modal-head">
              <div>
                <h3>添加知识库</h3>
                <p>选择本次任务可以检索的知识库；只列出你有权限访问的库。</p>
              </div>
              <button type="button" className="ag-kb-close" aria-label="关闭" onClick={() => setKbOpen(false)}>×</button>
            </div>
            <div className="ag-kb-modal-list">
              {agentKbs.map((kb) => {
                const bound = boundKbs.includes(kb.id);
                return (
                  <button type="button" className={cn("ag-kb-pick", bound && "on")} key={kb.id} onClick={() => toggleKb(kb.id)}>
                    <span className="ag-kb-check">{bound && <Icon name="check" size="sm" />}</span>
                    <span className="ag-kb-pick-main"><strong>{kb.name}</strong><span>{kb.meta}</span></span>
                    <span className={cn("ag-chip", bound && "blue")}>{bound ? "已绑定" : "未绑定"}</span>
                  </button>
                );
              })}
            </div>
            <div className="ag-kb-modal-foot">
              <span>已绑定 {boundKbs.length} 个知识库</span>
              <Button size="sm" onClick={() => setKbOpen(false)}>完成</Button>
            </div>
          </div>
        </div>
      )}

      {setupOpen && (
        <div className="ag-setup-mask" onClick={() => setSetupOpen(false)}>
          <div className="ag-setup-modal" role="dialog" aria-modal="true" aria-label="安装本地 Runner" onClick={(event) => event.stopPropagation()}>
            <div className="ag-setup-head">
              <div>
                <h3>在本机安装 Agent Runner</h3>
                <p>下载包由当前服务器提供，不需要联网；每台电脑安装一次，之后自动出现在执行设备列表。</p>
              </div>
              <button type="button" className="ag-kb-close" aria-label="关闭" onClick={() => setSetupOpen(false)}>×</button>
            </div>
            <div className="ag-setup-detect">
              <Icon name="shield" size="sm" />
              检测到本机：{detectedOs}（仅用于推荐下载包，系统能力以 Runner 上报为准）
            </div>
            <div className="ag-setup-options">
              <button type="button" className="ag-setup-option on" onClick={() => downloadRunner("Windows")}>
                <span className="ag-setup-ico"><Icon name="grid" /></span>
                <span className="ag-setup-option-main"><strong>Windows Runner</strong><span>Windows 10/11 x64 · 普通用户运行</span></span>
                <span className="ag-chip blue">推荐</span>
              </button>
              <button type="button" className="ag-setup-option" onClick={() => downloadRunner("麒麟 x86_64")}>
                <span className="ag-setup-ico"><Icon name="bot" /></span>
                <span className="ag-setup-option-main"><strong>麒麟 / Linux Runner</strong><span>x86_64 · 适配未知版本/定制版（能力探测）</span></span>
                <span className="ag-chip">下载</span>
              </button>
              <button type="button" className="ag-setup-option" onClick={() => downloadRunner("麒麟 ARM64")}>
                <span className="ag-setup-ico"><Icon name="bot" /></span>
                <span className="ag-setup-option-main"><strong>麒麟 ARM64 Runner</strong><span>ARM64 · 静态可执行包</span></span>
                <span className="ag-chip">下载</span>
              </button>
            </div>
            <div className="ag-setup-pair">
              <span>本次配对码</span><code>ZY-7K2P</code>
              <span>10 分钟内有效，仅用于绑定本设备</span>
              <button type="button" className="ag-link" onClick={() => toast("已刷新配对码（演示数据）")}>刷新</button>
            </div>
            <div className="ag-setup-steps">
              <div><b>1</b>点击对应系统下载安装包</div>
              <div><b>2</b>双击/运行安装程序（Windows 或麒麟普通用户，无需管理员）</div>
              <div><b>3</b>安装后回到本页，Runner 会自动注册并出现在「执行设备」</div>
            </div>
            <div className="ag-setup-foot">
              <span>浏览器不会自动执行安装包，下载后需要运行一次；安装包与配对码来自当前服务器。</span>
              <Button size="sm" variant="ghost" onClick={() => setSetupOpen(false)}>关闭</Button>
            </div>
          </div>
        </div>
      )}
    </main>
  );
}
