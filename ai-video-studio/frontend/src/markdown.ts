import { fileUrl } from "./api";

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

interface DocumentPath {
  projectId: string;
  path: string;
}

function inlineMd(text: string, document?: DocumentPath): string {
  let html = escapeHtml(text);
  html = html.replace(/`([^`]+)`/g, "<code>$1</code>");
  html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  html = html.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  html = html.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (original, label: string, target: string) => {
    if (document && /\/复核报告\.md$/.test(document.path) && /^#shot-S\d+$/.test(target)) {
      return `<a href="${target}">${label}</a>`;
    }
    if (/^https?:\/\//i.test(target)) return `<a href="${target}" target="_blank" rel="noopener noreferrer">${label}</a>`;
    if (!document || !/^[\p{L}\p{N}_./%-]+$/u.test(target)) return original;
    const parts = document.path.split("/").slice(0, -1);
    for (const segment of target.split("/")) {
      if (!segment || segment === ".") continue;
      if (segment === "..") {
        if (!parts.length) return original;
        parts.pop();
      } else parts.push(segment);
    }
    const href = escapeHtml(fileUrl(document.projectId, parts.join("/")));
    return `<a href="${href}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  });
  return html;
}

export function renderMarkdown(markdown: string, document?: DocumentPath): string {
  const inline = (line: string) => inlineMd(line, document);
  const lines = String(markdown || "").replace(/\r\n/g, "\n").split("\n");
  const out: string[] = [];
  let i = 0;
  const isTableSep = (line: string) => /^\s*\|?[\s:|-]+\|?\s*$/.test(line) && line.includes("-");
  const tableCells = (line: string) =>
    line.trim().replace(/^\||\|$/g, "").split("|").map((cell) => cell.trim());

  while (i < lines.length) {
    const line = lines[i];

    if (/^```/.test(line)) {
      const code: string[] = [];
      i++;
      while (i < lines.length && !/^```/.test(lines[i])) {
        code.push(lines[i]);
        i++;
      }
      i++;
      out.push(`<pre><code>${escapeHtml(code.join("\n"))}</code></pre>`);
      continue;
    }

    if (/^\s*$/.test(line)) {
      i++;
      continue;
    }

    const heading = line.match(/^(#{1,4})\s+(.*)$/);
    if (heading) {
      const level = heading[1].length;
      out.push(`<h${level}>${inline(heading[2])}</h${level}>`);
      i++;
      continue;
    }

    if (/^\s*([-*_])\1{2,}\s*$/.test(line)) {
      out.push("<hr>");
      i++;
      continue;
    }

    if (/^\s*>\s?/.test(line)) {
      const quote: string[] = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        quote.push(lines[i].replace(/^\s*>\s?/, ""));
        i++;
      }
      out.push(`<blockquote>${inline(quote.join(" "))}</blockquote>`);
      continue;
    }

    if (/^\s*\|/.test(line) && i + 1 < lines.length && isTableSep(lines[i + 1])) {
      const header = line;
      const rows: string[] = [];
      i += 2;
      while (i < lines.length && /^\s*\|/.test(lines[i])) {
        rows.push(lines[i]);
        i++;
      }
      let html = `<table><thead><tr>${tableCells(header)
        .map((cell) => `<th>${inline(cell)}</th>`)
        .join("")}</tr></thead><tbody>`;
      rows.forEach((row) => {
        html += `<tr>${tableCells(row)
          .map((cell) => `<td>${inline(cell)}</td>`)
          .join("")}</tr>`;
      });
      out.push(`${html}</tbody></table>`);
      continue;
    }

    if (/^\s*([-*+]|\d+\.)\s+/.test(line)) {
      const ordered = /^\s*\d+\./.test(line);
      const items: string[] = [];
      while (i < lines.length) {
        const match = lines[i].match(ordered ? /^\s*\d+\.\s+(.*)$/ : /^\s*[-*+]\s+(.*)$/);
        if (!match) break;
        items.push(`<li>${inline(match[1])}</li>`);
        i++;
      }
      out.push(`${ordered ? "<ol>" : "<ul>"}${items.join("")}${ordered ? "</ol>" : "</ul>"}`);
      continue;
    }

    const paragraph = [line];
    i++;
    while (
      i < lines.length
      && !/^\s*$/.test(lines[i])
      && !/^#{1,4}\s+/.test(lines[i])
      && !/^```/.test(lines[i])
      && !/^\s*([-*+]|\d+\.)\s+/.test(lines[i])
      && !/^\s*\|/.test(lines[i])
      && !/^\s*>\s?/.test(lines[i])
    ) {
      paragraph.push(lines[i]);
      i++;
    }
    out.push(`<p>${inline(paragraph.join(" "))}</p>`);
  }
  return out.join("");
}
