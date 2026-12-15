export function QuickStart() {
  const steps = [
    ["创建知识库", "上传文档，让助手有资料可依"],
    ["搭建专属助手", "设置提示词并选择合适的知识库"],
    ["调试并发布", "先用示例问题验证回答效果"],
  ];
  return <section className="panel"><div className="panel-head"><h3>快速开始</h3></div><ul className="step-list">{steps.map(([title, desc], index) => <li key={title}><span className="step-num">{index + 1}</span><div><div className="sl-t">{title}</div><div className="sl-d">{desc}</div></div></li>)}</ul></section>;
}
