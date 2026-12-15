/** 系统通告数据（前端先行；后续接入管理员发布接口后替换数据源）。 */
export type NoticeCategory = "update" | "maintenance" | "info";

export interface SystemNotice {
  id: string;
  title: string;
  category: NoticeCategory;
  published_at: string;
  summary: string;
  content: string;
  pinned?: boolean;
}

export const systemNotices: SystemNotice[] = [
  {
    id: "notice-thinking-fix",
    title: "通用对话深度思考问题修复已发布",
    category: "update",
    published_at: "2026-12-15",
    summary: "修复 qwen4 深度思考识别、关闭开关仍输出思考内容、思考后空白等问题。",
    content:
      "本次更新修复了通用对话的以下问题：\n\n1. qwen4 系列模型现在可以正确识别深度思考能力，开启后模型会先输出思考过程再回答。\n2. 关闭深度思考时，系统会显式要求模型不进入思考模式，也不会展示或保存思考内容。\n3. 思考过程较长时会提高输出预算；如果仍然耗尽预算、只产生思考没有最终回答，会给出明确提示，不再显示空白。\n\n如模型名称不是 qwen4 系列，可在「设置 → 模型管理」中手动开启该模型的深度思考能力。",
    pinned: true,
  },
  {
    id: "notice-maintenance",
    title: "计划停机维护通知",
    category: "maintenance",
    published_at: "2026-12-15",
    summary: "本周五 22:00–23:00 进行数据库备份与索引维护。",
    content:
      "维护时间：2026-12-18（周五）22:00–23:00。\n维护内容：数据库备份、知识库索引核对与服务重启。\n影响范围：维护期间系统暂时无法访问，正在进行的对话/任务可能被中断。\n\n请提前保存重要内容，避开维护时段发起长任务。维护完成后服务会自动恢复，无需手动操作。",
  },
  {
    id: "notice-hybrid",
    title: "知识库默认启用混合检索",
    category: "info",
    published_at: "2026-12-14",
    summary: "向量检索与关键词检索同时生效，精确词条召回效果更好。",
    content:
      "知识库检索已默认启用混合检索（向量 + 关键词）。\n\n如果发现旧知识库对原文词条召回不足，建议在知识库页面执行一次「重建索引」，并确认嵌入模型为 bge-m3（1024 维）。\n\n如只想使用纯向量检索，可由管理员在服务器环境变量中将 HYBRID_ENABLED 设为 false 后重启服务。",
  },
];
