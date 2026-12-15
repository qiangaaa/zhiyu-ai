/**
 * Agent 前端 mock 数据。
 * 后端 Agent 运行时（任务、步骤、工具调用、审批、产物）接入后替换这一层。
 */
export type AgentTone = "blue" | "green" | "amber" | "purple" | "rose";

export interface AgentProfile {
  id: string;
  name: string;
  role: string;
  tone: AgentTone;
  initials: string;
}

export interface AgentDevice {
  id: string;
  name: string;
  meta: string;
  online: boolean;
}

export const agentDevices: AgentDevice[] = [
  { id: "win-office", name: "办公室 Windows 11", meta: "Windows · 普通用户运行", online: true },
  { id: "kylin-site", name: "现场麒麟", meta: "麒麟/定制 Linux · 普通用户运行", online: false },
];

export interface AgentTool {
  id: string;
  name: string;
  desc: string;
  icon: string;
  chips: { label: string; tone?: "blue" | "green" | "amber" }[];
  enabled: boolean;
}

export interface AgentArtifact {
  id: string;
  name: string;
  meta: string;
  icon: "sheet" | "file";
  status: "pending" | "done" | "cancelled";
}

export interface AgentAuditItem {
  tool: string;
  text: string;
  time: string;
  tone?: "warn";
}

export interface AgentTimelineItem {
  kind: "user" | "assistant" | "tool";
  id: string;
  time: string;
  text?: string;
  toolName?: string;
  toolDesc?: string;
  toolResult?: string;
  status?: "ok" | "warn";
}

export const agents: AgentProfile[] = [
  { id: "reimburse", name: "差旅报销助手", role: "财务 · 3 个工具", tone: "blue", initials: "报" },
  { id: "policy", name: "制度问答", role: "知识库 · 只读", tone: "green", initials: "制" },
  { id: "meeting", name: "会议纪要", role: "文档生成 · 1 个工具", tone: "amber", initials: "会" },
  { id: "contract", name: "合同审阅", role: "测试中", tone: "purple", initials: "合" },
];

export const task = {
  id: "A-1024",
  deviceId: "win-office",
  title: "核对 10 月差旅报销单并生成汇总表",
  agentId: "reimburse",
  agentName: "差旅报销助手",
  started: "20:08",
  steps: ["读取报销表", "检索差旅制度", "逐项核对", "生成汇总表"],
  timeline: [
    { kind: "user", id: "u1", time: "20:08", text: "帮我把 10 月差旅报销单核对一遍，按公司差旅制度找出超标项，最后生成一张汇总表。" },
    { kind: "assistant", id: "a1", time: "20:08", text: "我先读取报销明细，再用《差旅与报销制度》核对住宿、交通和餐补标准，结果会先给你确认再写入文件。" },
    {
      kind: "tool", id: "t1", time: "20:08:12", toolName: "sheet.read", toolDesc: "10月差旅报销.xlsx",
      toolResult: "读取 42 行明细，识别 12 位员工、3 个费用类型；未修改原文件。", status: "ok",
    },
    {
      kind: "tool", id: "t2", time: "20:08:14", toolName: "kb.search", toolDesc: "差旅与报销制度 · top 3",
      toolResult: "命中：住宿标准、交通标准、餐补标准。", status: "ok",
    },
    {
      kind: "tool", id: "t3", time: "20:08:16", toolName: "sheet.compare", toolDesc: "按制度逐项核对",
      toolResult: "2 条住宿超标、1 条餐补重复；其余 39 行符合标准。", status: "warn",
    },
  ] as AgentTimelineItem[],
  artifacts: [
    { id: "f1", name: "10月差旅汇总.xlsx", meta: "写入前等待确认", icon: "sheet", status: "pending" },
    { id: "f2", name: "异常清单.md", meta: "3 条异常 · 1.2 KB", icon: "file", status: "done" },
    { id: "f3", name: "核对明细.csv", meta: "42 行 · 3.4 KB", icon: "file", status: "done" },
  ] as AgentArtifact[],
  audit: [
    { tool: "sheet.read", text: "读取报销表", time: "20:08:12" },
    { tool: "kb.search", text: "3 条引用", time: "20:08:14" },
    { tool: "sheet.compare", text: "发现 3 条异常", time: "20:08:16" },
  ] as AgentAuditItem[],
};

export const agentTools: AgentTool[] = [
  { id: "kb", name: "知识库检索", desc: "按问题检索绑定的知识库，返回片段与引用编号。", icon: "book", chips: [{ label: "只读" }, { label: "已绑定 2", tone: "blue" }], enabled: true },
  { id: "file", name: "文件读取", desc: "读取工作目录内的文本、表格与文档内容。", icon: "file", chips: [{ label: "只读" }, { label: "范围 /workspace" }], enabled: true },
  { id: "sheet", name: "表格处理", desc: "读写 xlsx / csv，生成汇总表和明细。", icon: "sheet", chips: [{ label: "写入", tone: "amber" }, { label: "需确认", tone: "amber" }], enabled: true },
  { id: "doc", name: "文档生成", desc: "生成 Markdown / Word 产物并保存到工作目录。", icon: "file", chips: [{ label: "写入", tone: "amber" }, { label: "需确认", tone: "amber" }], enabled: true },
  { id: "ocr", name: "OCR 解析", desc: "扫描件 PDF/图片转文字，用于后续检索与核对。", icon: "search", chips: [{ label: "只读" }, { label: "二期组件", tone: "blue" }], enabled: true },
  { id: "notify", name: "通知发送", desc: "向同事发送站内通知；默认关闭，需单独授权。", icon: "message", chips: [{ label: "写入", tone: "amber" }, { label: "未启用" }], enabled: false },
];

export const agentKbs = [
  { id: "kb-aftersale", name: "售后制度库", meta: "24 文档 · 87 切片", enabled: true, tone: "blue" },
  { id: "kb-travel", name: "差旅与报销制度", meta: "18 文档 · 54 切片", enabled: true, tone: "blue" },
  { id: "kb-product", name: "产品手册 v3", meta: "56 文档 · 210 切片", enabled: false, tone: "amber" },
];
