import type { ReactNode } from "react";
import "./markdown.css";

/**
 * 轻量 Markdown 渲染：标题、粗体、行内代码、链接、图片、列表、表格、代码块。
 *
 * 刻意不使用 dangerouslySetInnerHTML——输出全部是 React 节点，天然防 XSS。
 * 流式过程中未闭合的 ** / ` / 图片语法会按原文显示；表格只有在表头+分隔行
 * 都到达后才渲染，随后逐行补齐单元格，不会报错。
 */

/** 只允许安全 URL；图片额外允许 data:image。 */
function safeUrl(input: string): string | null {
  const url = input.trim();
  if (!url) return null;
  if (/^(https?:|mailto:)/i.test(url)) return url;
  if (/^data:image\//i.test(url)) return url;
  if (url.startsWith("/") && !url.startsWith("//")) return url;
  if (url.startsWith("./") || url.startsWith("../") || url.startsWith("#")) return url;
  return null;
}

function parseImage(token: string): { alt: string; url: string } | null {
  const match = /^!\[([^\]]*)\]\(([^)\s]+)(?:\s+"[^"]*")?\)$/.exec(token);
  return match ? { alt: match[1], url: match[2] } : null;
}

function parseLink(token: string): { label: string; url: string } | null {
  const match = /^\[([^\]]+)\]\(([^)\s]+)(?:\s+"[^"]*")?\)$/.exec(token);
  return match ? { label: match[1], url: match[2] } : null;
}

/** 解析行内标记：图片、链接、**粗体**、`代码`；不处理嵌套（长文场景够用）。 */
function renderInline(text: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  const pattern = /(!\[[^\]]*\]\([^)\n]+\)|\[[^\]]+\]\([^)\n]+\)|\*\*[^*]+\*\*|`[^`]+`)/g;
  let last = 0;
  let match: RegExpExecArray | null;
  let key = 0;
  while ((match = pattern.exec(text)) !== null) {
    if (match.index > last) nodes.push(text.slice(last, match.index));
    const token = match[0];
    if (token.startsWith("![")) {
      const image = parseImage(token);
      const src = image ? safeUrl(image.url) : null;
      if (image && src) {
        nodes.push(
          <img
            key={key++}
            className="md-image"
            src={src}
            alt={image.alt}
            loading="lazy"
            referrerPolicy="no-referrer"
          />,
        );
      } else {
        nodes.push(token);
      }
    } else if (token.startsWith("[")) {
      const link = parseLink(token);
      const href = link ? safeUrl(link.url) : null;
      if (link && href) {
        nodes.push(
          <a key={key++} className="md-link" href={href} target="_blank" rel="noreferrer noopener">
            {renderInline(link.label)}
          </a>,
        );
      } else {
        nodes.push(link ? link.label : token);
      }
    } else if (token.startsWith("**")) {
      nodes.push(<strong key={key++}>{token.slice(2, -2)}</strong>);
    } else {
      nodes.push(<code key={key++} className="md-inline-code">{token.slice(1, -1)}</code>);
    }
    last = match.index + token.length;
  }
  if (last < text.length) nodes.push(text.slice(last));
  return nodes;
}

function splitTableRow(line: string): string[] {
  let row = line.trim();
  if (row.startsWith("|")) row = row.slice(1);
  if (row.endsWith("|")) row = row.slice(0, -1);
  return row.split("|").map((cell) => cell.trim());
}

function isTableSeparator(line: string): boolean {
  const cells = splitTableRow(line);
  return cells.length > 0 && cells.every((cell) => /^:?-{3,}:?$/.test(cell));
}

function tableAlign(cell: string): "left" | "center" | "right" | undefined {
  const left = cell.startsWith(":");
  const right = cell.endsWith(":");
  if (left && right) return "center";
  if (right) return "right";
  if (left) return "left";
  return undefined;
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

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const trimmed = line.trim();

    // 代码块：流式尚未闭合时也按代码块显示，避免裸露 ``` 和缩进丢失。
    const fence = /^```(.*)$/.exec(trimmed);
    if (fence) {
      flushParagraph(); flushList();
      const codeLines: string[] = [];
      i++;
      while (i < lines.length && !/^```/.test(lines[i].trim())) {
        codeLines.push(lines[i]);
        i++;
      }
      blocks.push(
        <pre className="md-code-block" key={`code-${blocks.length}`}>
          <code>{codeLines.join("\n")}</code>
        </pre>,
      );
      continue;
    }

    // GFM 表格：表头行 + 分隔行 + 数据行；流式中途只有部分行也能先渲染已有部分。
    if (line.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      flushParagraph(); flushList();
      const headers = splitTableRow(line);
      const aligns = splitTableRow(lines[i + 1]).map(tableAlign);
      const rows: string[][] = [];
      let j = i + 2;
      while (j < lines.length) {
        const rowLine = lines[j];
        const rowTrimmed = rowLine.trim();
        if (!rowTrimmed) break;
        if (!rowLine.includes("|")) break;
        if (/^#{1,4}\s+/.test(rowTrimmed) || /^```/.test(rowTrimmed)) break;
        rows.push(splitTableRow(rowLine));
        j++;
      }
      blocks.push(
        <div className="md-table-wrap" key={`table-${blocks.length}`}>
          <table className="md-table">
            <thead>
              <tr>
                {headers.map((cell, index) => (
                  <th key={index} style={{ textAlign: aligns[index] }}>{renderInline(cell)}</th>
                ))}
              </tr>
            </thead>
            {rows.length > 0 && (
              <tbody>
                {rows.map((row, rowIndex) => (
                  <tr key={rowIndex}>
                    {headers.map((_, cellIndex) => (
                      <td key={cellIndex} style={{ textAlign: aligns[cellIndex] }}>
                        {renderInline(row[cellIndex] ?? "")}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            )}
          </table>
        </div>,
      );
      i = j - 1;
      continue;
    }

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
    } else if (trimmed === "") {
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
