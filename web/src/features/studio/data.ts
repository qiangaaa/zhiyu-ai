import type { AssistantItem } from "./AssistantCard";

export const demoAssistants: AssistantItem[] = [
  { name: "售后咨询助手", desc: "基于售后规范与话术库", icon: "bot", tags: ["产品手册库", "客服话术库"] },
  { name: "产品知识问答", desc: "面向销售的产品专家", icon: "book", tone: "green", tags: ["产品手册库"] },
  { name: "合同审查助手", desc: "条款风险初筛与提示", icon: "file", tone: "amber", tags: ["法务资料库"] },
  { name: "周报生成助手", desc: "把零散记录整理成周报", icon: "spark", tone: "blue", tags: ["未绑定知识库"] },
];
