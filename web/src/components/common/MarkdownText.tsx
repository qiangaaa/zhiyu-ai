import type { ReactNode } from "react";

/**
 * 极简 Markdown 渲染：标题、**粗体**、`行内代码`、无序/有序列表、段落。
 *
 * 刻意不使用 dangerouslySetInnerHTML——输出全部是 React 文本节点，
 * 天然防 XSS，也不需要 react-markdown / DOMPurify 等离线依赖。
 * 流式过程中未闭合的 ** 或 ` 会原样显示，不会报错。
 */

/** 解析行内标记：**粗体** 与 `代码`；不处理嵌套（长文场景够用）。 */
function renderInline(text: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  const pattern = /(\*\*[^*]+\*\*|`[^`]+`)/g;
  let last = 0;
  let match: RegExpExecArray | null;
  let key = 0;
  while ((match = pattern.exec(text)) !== null) {
    if (match.index > last) nodes.push(text.slice(last, match.index));
    const token = match[0];
    if (token.startsWith("**")) {
      nodes.push(<strong key={key++}>{token.slice(2, -2)}</strong>);
    } else {
      nodes.push(<code key={key++} className="md-inline-code">{token.slice(1, -1)}</code>);
    }
    last = match.index + token.length;
  }
  if (last < text.length) nodes.push(text.slice(last));
  return nodes;
}

export function MarkdownText({ text }: { text: string }) {
  if (!text) return null;
  const lines = text.split("\n");
  const blocks: ReactNode[] = [];
  let paragraph: string[] = [];
  let list: { ordered: boolean; items: string[] } | null = null;

  const flushParagraph = () => {
    if (paragraph.length) {
      blocks.push(<p key={`p-${blocks.length}`}>{renderInline(paragraph.join("\n"))}</p>);
      paragraph = [];
    }
  };
  const flushList = () => {
    if (list) {
      const items = list.items.map((item, i) => <li key={i}>{renderInline(item)}</li>);
      blocks.push(list.ordered
        ? <ol key={`l-${blocks.length}`}>{items}</ol>
        : <ul key={`l-${blocks.length}`}>{items}</ul>);
      list = null;
    }
  };

  for (const line of lines) {
    const heading = /^(#{1,4})\s+(.*)$/.exec(line);
    const unordered = /^\s*[-*]\s+(.*)$/.exec(line);
    const ordered = /^\s*\d+\.\s+(.*)$/.exec(line);

    if (heading) {
      flushParagraph(); flushList();
      const level = heading[1].length;
      const content = renderInline(heading[2]);
      const Tag = `h${level + 1}` as "h2" | "h3" | "h4" | "h5";
      blocks.push(<Tag key={`h-${blocks.length}`} className="md-heading">{content}</Tag>);
    } else if (unordered || ordered) {
      flushParagraph();
      const isOrdered = Boolean(ordered);
      const item = (unordered ?? ordered)![1];
      if (!list || list.ordered !== isOrdered) {
        flushList();
        list = { ordered: isOrdered, items: [item] };
      } else {
        list.items.push(item);
      }
    } else if (line.trim() === "") {
      flushParagraph(); flushList();
    } else {
      flushList();
      paragraph.push(line);
    }
  }
  flushParagraph();
  flushList();
  return <>{blocks}</>;
}
