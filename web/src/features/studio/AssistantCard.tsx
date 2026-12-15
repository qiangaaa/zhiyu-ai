import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import type { Assistant } from "@/types";

/** 首页演示卡片的数据形状（P3 统计接真实数据前保留）。 */
export interface AssistantItem {
  name: string;
  desc: string;
  icon: string;
  tone?: string;
  tags: string[];
}

interface Props {
  item: Assistant | AssistantItem;
  onChat?: (id: string) => void;
  onEdit?: (id: string) => void;
  kbNames?: Record<string, string>;
}

/** 判断是否为真实应用（含 id 字段）。 */
function isAssistant(item: Assistant | AssistantItem): item is Assistant {
  return "id" in item;
}

/** 应用卡片：真实应用可对话/编辑，演示卡片给出阶段提示。 */
export function AssistantCard({ item, onChat, onEdit, kbNames = {} }: Props) {
  const toast = useToast();
  if (!isAssistant(item)) {
    return <div className="assistant-mini">
      <div className="am-top"><div className={`am-icon ${item.tone ?? ""}`}><Icon name={item.icon} /></div>
        <div><div className="am-name">{item.name}</div><div className="am-desc">{item.desc}</div></div></div>
      <div className="am-tags">{item.tags.map((tag) => <span className="tag" key={tag}>{tag}</span>)}</div>
      <div className="am-actions">
        <Button variant="soft" size="sm" onClick={() => toast("应用对话将在后续阶段开放")}><Icon name="play" size="sm" />对话</Button>
        <Button variant="ghost" size="sm" onClick={() => toast("应用编辑将在后续阶段开放")}><Icon name="edit" size="sm" />编辑</Button>
      </div>
    </div>;
  }

  const tags = item.kb_ids.map((id) => kbNames[id] ?? id);
  return <div className="assistant-mini">
    <div className="am-top">
      <div className="am-icon"><Icon name="bot" /></div>
      <div>
        <div className="am-name">{item.name}
          <span className={`badge ${item.status === "published" ? "green" : ""}`} style={{ marginLeft: 6 }}>
            {item.status === "published" ? "已发布" : "草稿"}
          </span>
        </div>
        <div className="am-desc">{item.description || "暂无描述"}</div>
      </div>
    </div>
    <div className="am-tags">
      {tags.length ? tags.map((tag) => <span className="tag" key={tag}>{tag}</span>) : <span className="tag">未绑定知识库</span>}
    </div>
    <div className="am-actions">
      <Button variant="soft" size="sm" disabled={item.status !== "published"} onClick={() => onChat?.(item.id)}>
        <Icon name="play" size="sm" />对话
      </Button>
      <Button variant="ghost" size="sm" onClick={() => onEdit?.(item.id)}><Icon name="edit" size="sm" />编辑</Button>
    </div>
  </div>;
}
