import { useQuery } from "@tanstack/react-query";
import { Icon } from "@/components/ui/Icon";
import { statsApi } from "@/lib/api";

/** 统计卡：四个数字全部来自 /stats/overview 真实聚合（P3 W1）。 */
export function StatGrid() {
  const { data } = useQuery({ queryKey: ["stats", "overview"], queryFn: statsApi.overview });
  const stats = [
    { label: "我的应用", icon: "bot", value: data?.assistants ?? 0, desc: "已创建的应用" },
    { label: "知识库", icon: "book", value: data?.knowledge_bases ?? 0, desc: `含 ${data?.documents ?? 0} 篇可用文档` },
    { label: "本月会话", icon: "message", value: data?.monthly_conversations ?? 0, desc: "本月开启的会话数" },
    { label: "本地调用", icon: "lightning", value: data?.local_model_calls ?? 0, desc: "本月模型回答次数" },
  ];
  return <div className="stat-grid">{stats.map((stat) => <div className="stat-card" key={stat.label}><div className="st"><Icon name={stat.icon} size="sm" />{stat.label}</div><div className="sv">{stat.value.toLocaleString()}</div><div className="sd">{stat.desc}</div></div>)}</div>;
}
