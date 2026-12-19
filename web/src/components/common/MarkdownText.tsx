import type { ReactNode } from "react";
import katex from "katex";
import "katex/dist/katex.min.css";
import "./markdown.css";

/**
 * 轻量 Markdown 渲染：标题、粗体、行内代码、链接、图片、列表、表格、代码块。
 *
 * 除 KaTeX 渲染出的公式 HTML 外刻意不使用 dangerouslySetInnerHTML——其余输出
 * 全部是 React 节点，天然防 XSS；公式渲染关闭 trust 且不允许 raw HTML。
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

/**
 * 用 KaTeX 把 LaTeX 数学公式转成安全 HTML。
 *
 * 模型输出可能包含中文 \text{} 或未闭合公式；strict ignore + throwOnError=false
 * 让公式尽量显示，异常时退化为原文代码，不能让整条消息渲染失败。
 */
function renderMath(tex: string, displayMode: boolean, key: string): ReactNode {
  const source = tex.trim();
  if (!source) return null;
  try {
    const html = katex.renderToString(source, {
      displayMode,
      throwOnError: false,
      strict: "ignore",
      trust: false,
    });
    if (displayMode) {
      return <div key={key} className="md-math-block" dangerouslySetInnerHTML={{ __html: html }} />;
    }
    return <span key={key} className="md-math-inline" dangerouslySetInnerHTML={{ __html: html }} />;
  } catch {
    return displayMode
      ? <pre key={key} className="md-code-block"><code>{source}</code></pre>
      : <code key={key} className="md-inline-code">{source}</code>;
  }
}

/** 解析行内标记：图片、链接、**粗体**、`代码`、模型表格里常见的 <br> 换行。 */
function isEscapedDollar(text: string, index: number): boolean {
  /** Y15：连续反斜杠为奇数才真正转义 $，偶数应允许公式。 */
  let slashes = 0;
  for (let i = index - 1; i >= 0 && text[i] === "\\"; i -= 1) slashes += 1;
  return slashes % 2 === 1;
}

/** Y15：候选 math token 的 Pandoc 边界校验；不使用 lookbehind，兼容旧 WebView。 */
function isValidMathToken(text: string, index: number, token: string): boolean {
  if (isEscapedDollar(text, index)) return false;
  if (token.startsWith("$$")) {
    return token.length > 4 && token.slice(2, -2).trim().length > 0;
  }
  const inner = token.slice(1, -1);
  if (!inner || /^\s|\s$/.test(inner) || inner.endsWith("\\")) return false;
  const after = text[index + token.length];
  return !(after && /\d/.test(after));
}

function renderInline(text: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  // O14/O15/Y15：先用不含 lookbehind 的候选模式匹配，再在循环里校验边界；
  // 这样 Safari<16.4 不会因正则 lookbehind 语法失败，也能正确判断偶数反斜杠。
  const pattern = /(!\[[^\]]*\]\([^)\n]+\)|\[[^\]]+\]\([^)\n]+\)|\*\*[^*]+\*\*|`[^`]+`|\$\$[^$\n]+?\$\$|\$(?!\s)[^$\n]+?\$|<br\s*\/?>)/gi;
  let last = 0;
  let match: RegExpExecArray | null;
  let key = 0;
  while ((match = pattern.exec(text)) !== null) {
    const token = match[0];
    if (token.startsWith("$") && !isValidMathToken(text, match.index, token)) {
      // 非法 $$...$$ 的结尾 $$ 不能再次当起点被重配；跳过整个候选。
      // 单 $ 候选仍只前进一个字符，避免把可能作为有效公式开头的 $ 跳过。
      pattern.lastIndex = token.startsWith("$$") ? match.index + token.length : match.index + 1;
      continue;
    }
    if (match.index > last) nodes.push(text.slice(last, match.index).replace(/\\\$/g, "$"));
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
    } else if (/^<br\s*\/?>$/i.test(token)) {
      nodes.push(<br key={key++} />);
    } else if (token.startsWith("$")) {
      const delimiter = token.startsWith("$$") && token.endsWith("$$") ? 2 : 1;
      nodes.push(renderMath(token.slice(delimiter, -delimiter), false, `math-${key++}`));
    } else if (token.startsWith("**")) {
      nodes.push(<strong key={key++}>{renderInline(token.slice(2, -2))}</strong>);
    } else {
      nodes.push(<code key={key++} className="md-inline-code">{token.slice(1, -1)}</code>);
    }
    last = match.index + token.length;
  }
  if (last < text.length) nodes.push(text.slice(last).replace(/\\\$/g, "$"));
  return nodes;
}

/** N2：判断表格 row 的 index 处 $ 是否能开启合法数学片段；货币孤立 $ 返回 null。 */
function tableMathStart(row: string, index: number): "$" | "$$" | null {
  if (row[index] !== "$") return null;
  const doubleDollar = row[index + 1] === "$";
  if (doubleDollar) {
    for (let j = index + 2; j + 1 < row.length; j += 1) {
      if (row[j] === "$" && row[j + 1] === "$" && row.slice(index + 2, j).trim()) return "$$";
    }
    return null;
  }
  const next = row[index + 1];
  if (!next || /\s/.test(next)) return null;
  for (let j = index + 1; j < row.length; j += 1) {
    if (row[j] !== "$") continue;
    let slashes = 0;
    for (let k = j - 1; k >= 0 && row[k] === "\\"; k -= 1) slashes += 1;
    if (slashes % 2 === 1) continue;
    if (/\s/.test(row[j - 1])) continue;
    if (j + 1 < row.length && /\d/.test(row[j + 1])) continue;
    return j > index + 1 ? "$" : null;
  }
  return null;
}

function splitTableRow(line: string): string[] {
  let row = line.trim();
  if (row.startsWith("|")) row = row.slice(1);
  if (row.endsWith("|")) row = row.slice(0, -1);
  // S10/Y15：按字符扫描单元格，跳过反引号代码与 $...$/$$...$$ 数学片段里的 |，
  // 同时保留转义 \| 的处理，避免行列式/绝对值公式被拆成多列。
  const cells: string[] = [];
  let buffer = "";
  let inCode = false;
  let mathDelimiter: "$" | "$$" | null = null;
  let escaped = false;
  for (let index = 0; index < row.length; index += 1) {
    const char = row[index];
    if (escaped) {
      buffer += char;
      escaped = false;
      continue;
    }
    if (char === "\\") {
      if (!inCode && !mathDelimiter && row[index + 1] === "|") {
        // N2：仅在数学/代码外把转义 \| 还原为字面竖线；数学里的 \| 保留给 KaTeX。
        buffer += "|";
        index += 1;
      } else {
        buffer += char;
        escaped = true;
      }
      continue;
    }
    if (char === "`" && !mathDelimiter) {
      inCode = !inCode;
      buffer += char;
      continue;
    }
    if (!inCode && char === "$") {
      const doubleDollar = row[index + 1] === "$";
      if (!mathDelimiter) {
        const opening = tableMathStart(row, index);
        if (!opening) {
          buffer += char;
          continue;
        }
        mathDelimiter = opening;
        buffer += doubleDollar ? "$$" : "$";
        if (doubleDollar) index += 1;
        continue;
      }
      if (mathDelimiter === "$" || (mathDelimiter === "$$" && doubleDollar)) {
        const closingDelimiter = mathDelimiter;
        mathDelimiter = null;
        if (closingDelimiter === "$$") {
          buffer += "$$";
          index += 1;
        } else {
          buffer += "$";
        }
        continue;
      }
    }
    if (char === "|" && !inCode && !mathDelimiter) {
      cells.push(buffer.trim());
      buffer = "";
      continue;
    }
    buffer += char;
  }
  cells.push(buffer.trim());
  // 容忍模型在行尾多写一个 |（|a|b||）或行首多写 |。
  while (cells.length > 0 && cells[0] === "") cells.shift();
  while (cells.length > 0 && cells[cells.length - 1] === "") cells.pop();
  return cells;
}

/** 兼容标准 GFM 分隔行，以及模型常见的 :--: / 空格 / 全角横线写法。 */
function isSeparatorCell(cell: string): boolean {
  return /^:?\s*[-–—−]{2,}\s*:?$/.test(cell.trim());
}

function isTableSeparator(line: string): boolean {
  const cells = splitTableRow(line);
  return cells.length > 0 && cells.every(isSeparatorCell);
}

function tableAlign(cell: string): "left" | "center" | "right" | undefined {
  const left = cell.startsWith(":");
  const right = cell.endsWith(":");
  if (left && right) return "center";
  if (right) return "right";
  if (left) return "left";
  return undefined;
}

function renderTable(
  headers: string[],
  aligns: ("left" | "center" | "right" | undefined)[],
  rows: string[][],
  key: string,
): ReactNode {
  return (
    <div className="md-table-wrap" key={key}>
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
    </div>
  );
}

/** 无分隔行时，用连续的 | 行推断一个表格（至少 2 列、2 行）。 */
function looksLikePipeRow(line: string): boolean {
  const trimmed = line.trim();
  return trimmed.startsWith("|") && trimmed.endsWith("|") && splitTableRow(line).length >= 2;
}

export function MarkdownText({ text }: { text: string }) {
  if (!text) return null;
  // 模型有时会返回 \r\n 或单独的 \r；统一换行，避免整张表拼成一行。
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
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

    // 块级公式：支持单行 $$...$$，也支持跨行 $$ 包裹；流式未闭合时也先尝试渲染。
    const inlineBlockMath = /^\$\$(.*?)\$\$\s*$/.exec(trimmed);
    if (inlineBlockMath && inlineBlockMath[1].trim()) {
      flushParagraph(); flushList();
      blocks.push(renderMath(inlineBlockMath[1], true, `math-${blocks.length}`));
      continue;
    }
    if (trimmed === "$$") {
      // O15：只有整行 $$ 才能进入跨行块模式；找不到闭合 $$ 就按普通原文处理，
      // 不吞掉后续回答。行内 $...$ 或 $$...$$ 不会再把这里当块级公式。
      let closingLine = -1;
      for (let j = i + 1; j < lines.length; j += 1) {
        if (lines[j].trim() === "$$") { closingLine = j; break; }
      }
      if (closingLine >= 0) {
        const mathSource = lines.slice(i + 1, closingLine).join("\n");
        // Y15：$$$$ / $$ $$ / 空跨行块不吞掉原文，只有非空公式才渲染。
        if (mathSource.trim()) {
          flushParagraph(); flushList();
          blocks.push(renderMath(mathSource, true, `math-${blocks.length}`));
          i = closingLine;
          continue;
        }
      }
    }

    // 独立分隔线：Markdown 的 --- / *** / ___ 不应按普通段落露出原文。
    if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      flushParagraph(); flushList();
      blocks.push(<hr key={`hr-${blocks.length}`} className="md-hr" />);
      continue;
    }

    // GFM 表格：表头行 + 分隔行 + 数据行。
    // 分隔行前允许有模型偶尔插入的空行；也兼容分隔行单元格格式不标准。
    if (line.includes("|")) {
      let separatorIndex = i + 1;
      while (separatorIndex < lines.length && lines[separatorIndex].trim() === "") {
        separatorIndex++;
      }
      if (separatorIndex < lines.length && isTableSeparator(lines[separatorIndex])) {
        flushParagraph(); flushList();
        const headers = splitTableRow(line);
        const aligns = splitTableRow(lines[separatorIndex]).map(tableAlign);
        const rows: string[][] = [];
        let j = separatorIndex + 1;
        while (j < lines.length) {
          const rowLine = lines[j];
          const rowTrimmed = rowLine.trim();
          if (!rowTrimmed) break;
          if (!rowLine.includes("|")) break;
          if (/^#{1,4}\s+/.test(rowTrimmed) || /^```/.test(rowTrimmed)) break;
          rows.push(splitTableRow(rowLine));
          j++;
        }
        blocks.push(renderTable(headers, aligns, rows, `table-${blocks.length}`));
        i = j - 1;
        continue;
      }

      // 模型漏掉分隔行时的兜底：连续的 | 行且列数一致，也按表头+数据行渲染。
      if (looksLikePipeRow(line)) {
        const headers = splitTableRow(line);
        const rows: string[][] = [];
        let j = i + 1;
        while (j < lines.length) {
          const rowTrimmed = lines[j].trim();
          if (!rowTrimmed) break;
          if (!looksLikePipeRow(lines[j])) break;
          if (isTableSeparator(lines[j])) { j++; continue; }
          const cells = splitTableRow(lines[j]);
          if (cells.length !== headers.length) break;
          rows.push(cells);
          j++;
        }
        if (rows.length > 0) {
          flushParagraph(); flushList();
          const aligns = headers.map(() => undefined);
          blocks.push(renderTable(headers, aligns, rows, `table-${blocks.length}`));
          i = j - 1;
          continue;
        }
      }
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
