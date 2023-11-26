import { describe, expect, it } from "vitest";

import { exportLatex, exportMarkdown, protectMath, renderMarkdown } from "../src/lib/markdown";

describe("math protection", () => {
  it("extracts inline and display expressions", () => {
    const result = protectMath("energy $E=mc^2$ and $$a^2+b^2=c^2$$");
    expect(result.expressions.map((entry) => entry.value)).toEqual(["E=mc^2", "a^2+b^2=c^2"]);
    expect(result.expressions.map((entry) => entry.display)).toEqual([false, true]);
    expect(result.text).not.toContain("$");
  });
});

describe("renderMarkdown", () => {
  it("renders headings, emphasis, and lists", () => {
    const html = renderMarkdown("# Title\n\nSome **bold** text.\n\n- one\n- two");
    expect(html).toContain("<h1>Title</h1>");
    expect(html).toContain("<strong>bold</strong>");
    expect(html).toContain("<ul><li>one</li><li>two</li></ul>");
  });

  it("renders inline math through KaTeX", () => {
    const html = renderMarkdown("Mass-energy: $E=mc^2$");
    expect(html).toContain("katex");
    expect(html).toContain("mathnormal");
  });

  it("renders display math and theorem callouts", () => {
    const html = renderMarkdown("$$\\int_0^1 x^2 dx$$\n\n> [!THEOREM]\n> Convergence holds.");
    expect(html).toContain("katex-display");
    expect(html).toContain("callout-theorem");
    expect(html).toContain("Convergence holds.");
  });

  it("escapes raw HTML", () => {
    const html = renderMarkdown("<script>alert(1)</script>");
    expect(html).not.toContain("<script>");
    expect(html).toContain("&lt;script&gt;");
  });

  it("renders fenced code without interpreting markdown", () => {
    const html = renderMarkdown("\`\`\`python\nprint('**x**')\n\`\`\`");
    expect(html).toContain("<pre><code class=\"language-python\">");
    expect(html).toContain("print(&#39;**x**&#39;)");
  });
});

describe("exports", () => {
  it("normalises markdown output", () => {
    expect(exportMarkdown("# Title\r\n\r\nBody  ")).toBe("# Title\n\nBody\n");
  });

  it("produces a compilable LaTeX skeleton", () => {
    const tex = exportLatex("# Section\n\nMath $E=mc^2$ and **bold**.\n\n- item");
    expect(tex).toContain("\\documentclass");
    expect(tex).toContain("\\begin{document}");
    expect(tex).toContain("\\section*{Section}");
    expect(tex).toContain("$E=mc^2$");
    expect(tex).toContain("\\textbf{bold}");
    expect(tex).toContain("\\begin{itemize}");
    expect(tex.trimEnd().endsWith("\\end{document}")).toBe(true);
  });

  it("escapes LaTeX special characters outside math", () => {
    const tex = exportLatex("Cost is 50% & rising_ fast");
    expect(tex).toContain("50\\%");
    expect(tex).toContain("\\&");
    expect(tex).toContain("rising\\_");
  });
});
