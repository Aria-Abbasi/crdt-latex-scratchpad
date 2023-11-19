import katex from "katex";

const MATH_TOKEN = /\u0000M(\d+)\u0000/g;

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function renderMath(expression: string, displayMode: boolean): string {
  try {
    return katex.renderToString(expression, {
      displayMode,
      throwOnError: false,
      strict: "ignore",
      output: "html",
    });
  } catch {
    return `<code class="math-error">${escapeHtml(expression)}</code>`;
  }
}

export interface MathExpression {
  value: string;
  display: boolean;
}

export interface ProtectedMath {
  text: string;
  expressions: MathExpression[];
}

/** Replace $...$ and $$...$$ with stable tokens so block parsing cannot eat them. */
export function protectMath(source: string): ProtectedMath {
  const expressions: MathExpression[] = [];
  const text = source.replace(/\$\$([\s\S]+?)\$\$|\$([^$\n]+?)\$/g, (_match, block, inline) => {
    const isDisplay = typeof block === "string";
    const expression = isDisplay ? block : inline;
    const index = expressions.length;
    expressions.push({ value: expression.trim(), display: isDisplay });
    return `\u0000M${index}\u0000`;
  });
  return { text, expressions };
}

function restoreMath(html: string, expressions: MathExpression[]): string {
  return html.replace(MATH_TOKEN, (_match, rawIndex: string) => {
    const entry = expressions[Number(rawIndex)] ?? { value: "", display: false };
    return renderMath(entry.value, entry.display);
  });
}

function renderInline(value: string): string {
  let text = escapeHtml(value);
  text = text.replace(/`([^`]+)`/g, (_m, code: string) => `<code>${code}</code>`);
  text = text.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  text = text.replace(/__([^_]+)__/g, "<strong>$1</strong>");
  text = text.replace(/(^|[^*])\*([^*]+)\*/g, "$1<em>$2</em>");
  text = text.replace(/(^|[^_])_([^_]+)_/g, "$1<em>$2</em>");
  text = text.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g,
    '<a href="$2" rel="noreferrer noopener" target="_blank">$1</a>');
  return text;
}

function isBlockStart(line: string): boolean {
  return /^(#{1,6}\s|>|\s*[-*+]\s|\s*\d+\.\s|```|---+\s*$)/.test(line);
}

/** Small, dependency-light Markdown renderer with KaTeX math support. */
export function renderMarkdown(source: string): string {
  const { text, expressions } = protectMath(source.replace(/\r\n/g, "\n"));
  const lines = text.split("\n");
  const html: string[] = [];
  let index = 0;

  while (index < lines.length) {
    const line = lines[index];
    if (line.trim() === "") {
      index += 1;
      continue;
    }

    const fence = /^```([\w+-]*)\s*$/.exec(line);
    if (fence) {
      const language = fence[1];
      const body: string[] = [];
      index += 1;
      while (index < lines.length && !/^```\s*$/.test(lines[index])) {
        body.push(lines[index]);
        index += 1;
      }
      index += 1;
      const cls = language ? ` class="language-${escapeHtml(language)}"` : "";
      html.push(`<pre><code${cls}>${escapeHtml(body.join("\n"))}</code></pre>`);
      continue;
    }

    const heading = /^(#{1,6})\s+(.*)$/.exec(line);
    if (heading) {
      const level = heading[1].length;
      html.push(`<h${level}>${renderInline(heading[2])}</h${level}>`);
      index += 1;
      continue;
    }

    if (/^---+\s*$/.test(line)) {
      html.push("<hr />");
      index += 1;
      continue;
    }

    if (/^>/.test(line)) {
      const body: string[] = [];
      while (index < lines.length && /^>/.test(lines[index])) {
        body.push(lines[index].replace(/^>\s?/, ""));
        index += 1;
      }
      const first = body[0] ?? "";
      const callout = /^\[!(NOTE|TIP|WARNING|IMPORTANT|THEOREM|LEMMA)\]\s*(.*)$/i.exec(first);
      if (callout) {
        const kind = callout[1].toLowerCase();
        const rest = [callout[2], ...body.slice(1)].filter((part) => part.trim() !== "").join("\n");
        html.push(
          `<aside class="callout callout-${kind}"><span class="callout-label">${escapeHtml(callout[1])}</span>` +
            `<div>${renderInline(rest)}</div></aside>`,
        );
      } else {
        html.push(`<blockquote>${renderInline(body.join("\n"))}</blockquote>`);
      }
      continue;
    }

    if (/^\s*[-*+]\s+/.test(line)) {
      const items: string[] = [];
      while (index < lines.length && /^\s*[-*+]\s+/.test(lines[index])) {
        items.push(lines[index].replace(/^\s*[-*+]\s+/, ""));
        index += 1;
      }
      html.push(`<ul>${items.map((item) => `<li>${renderInline(item)}</li>`).join("")}</ul>`);
      continue;
    }

    if (/^\s*\d+\.\s+/.test(line)) {
      const items: string[] = [];
      while (index < lines.length && /^\s*\d+\.\s+/.test(lines[index])) {
        items.push(lines[index].replace(/^\s*\d+\.\s+/, ""));
        index += 1;
      }
      html.push(`<ol>${items.map((item) => `<li>${renderInline(item)}</li>`).join("")}</ol>`);
      continue;
    }

    const paragraph: string[] = [line];
    index += 1;
    while (index < lines.length && lines[index].trim() !== "" && !isBlockStart(lines[index])) {
      paragraph.push(lines[index]);
      index += 1;
    }
    html.push(`<p>${renderInline(paragraph.join(" "))}</p>`);
  }

  return restoreMath(html.join("\n"), expressions);
}

export function exportMarkdown(source: string): string {
  return source.replace(/\r\n/g, "\n").replace(/\s+$/, "") + "\n";
}

function escapeLatex(value: string): string {
  return value
    .replace(/\\/g, "\\textbackslash{}")
    .replace(/([#$%&_{}])/g, "\\$1")
    .replace(/~/g, "\\textasciitilde{}")
    .replace(/\^/g, "\\textasciicircum{}");
}

function inlineLatex(value: string): string {
  let text = escapeLatex(value);
  text = text.replace(/`([^`]+)`/g, (_m, code: string) => `\\texttt{${escapeLatex(code)}}`);
  text = text.replace(/\*\*([^*]+)\*\*/g, "\\textbf{$1}");
  text = text.replace(/(^|[^*])\*([^*]+)\*/g, "$1\\emph{$2}");
  text = text.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, "$1 (\\url{$2})");
  return text;
}

/** Convert the Markdown document into a standalone compilable LaTeX article. */
export function exportLatex(source: string): string {
  const { text, expressions } = protectMath(source.replace(/\r\n/g, "\n"));
  const body: string[] = [];
  const lines = text.split("\n");
  let index = 0;

  while (index < lines.length) {
    const line = lines[index];
    if (line.trim() === "") {
      index += 1;
      continue;
    }
    const fence = /^```([\w+-]*)\s*$/.exec(line);
    if (fence) {
      const bodyLines: string[] = [];
      index += 1;
      while (index < lines.length && !/^```\s*$/.test(lines[index])) {
        bodyLines.push(lines[index]);
        index += 1;
      }
      index += 1;
      body.push(`\\begin{verbatim}\n${bodyLines.join("\n")}\n\\end{verbatim}`);
      continue;
    }
    const heading = /^(#{1,6})\s+(.*)$/.exec(line);
    if (heading) {
      const commands = ["section", "subsection", "subsubsection", "paragraph", "subparagraph", "subparagraph"];
      const command = commands[heading[1].length - 1];
      body.push(`\\${command}*{${inlineLatex(heading[2])}}`);
      index += 1;
      continue;
    }
    if (/^>/.test(line)) {
      const quote: string[] = [];
      while (index < lines.length && /^>/.test(lines[index])) {
        quote.push(lines[index].replace(/^>\s?/, ""));
        index += 1;
      }
      body.push(`\\begin{quote}\n${inlineLatex(quote.join(" "))}\n\\end{quote}`);
      continue;
    }
    if (/^\s*[-*+]\s+/.test(line)) {
      const items: string[] = [];
      while (index < lines.length && /^\s*[-*+]\s+/.test(lines[index])) {
        items.push(lines[index].replace(/^\s*[-*+]\s+/, ""));
        index += 1;
      }
      body.push(`\\begin{itemize}\n${items.map((item) => `  \\item ${inlineLatex(item)}`).join("\n")}\n\\end{itemize}`);
      continue;
    }
    if (/^\s*\d+\.\s+/.test(line)) {
      const items: string[] = [];
      while (index < lines.length && /^\s*\d+\.\s+/.test(lines[index])) {
        items.push(lines[index].replace(/^\s*\d+\.\s+/, ""));
        index += 1;
      }
      body.push(`\\begin{enumerate}\n${items.map((item) => `  \\item ${inlineLatex(item)}`).join("\n")}\n\\end{enumerate}`);
      continue;
    }
    const paragraph: string[] = [line];
    index += 1;
    while (index < lines.length && lines[index].trim() !== "" && !isBlockStart(lines[index])) {
      paragraph.push(lines[index]);
      index += 1;
    }
    body.push(inlineLatex(paragraph.join(" ")) + "\n");
  }

  const restored = body
    .join("\n\n")
    .replace(MATH_TOKEN, (_match, rawIndex: string) => {
      const entry = expressions[Number(rawIndex)] ?? { value: "", display: false };
      return entry.display
        ? `\\[\n${entry.value}\n\\]`
        : `$${entry.value}$`;
    });

  return [
    "\\documentclass[11pt]{article}",
    "\\usepackage{amsmath}",
    "\\usepackage{amssymb}",
    "\\usepackage[utf8]{inputenc}",
    "\\usepackage{hyperref}",
    "\\title{Collaborative Scratchpad}",
    "\\begin{document}",
    "\\maketitle",
    restored,
    "\\end{document}",
    "",
  ].join("\n");
}
