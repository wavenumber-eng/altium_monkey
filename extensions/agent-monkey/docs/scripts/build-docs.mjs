// Builds the self-contained Monkey Kit static HTML documentation site for
// Agent Monkey from Markdown guides and the TypeSpec-generated OpenAPI / MCP
// tool contracts. Zero external npm packages required (Node.js 20+ built-ins).
//
// Usage:
//   node docs/scripts/build-docs.mjs [--out <dir>] [--check] [--serve [--port <n>]]
//     [--main-docs-url <url>] [--channel stable|prerelease]

import {
  copyFileSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import http from "node:http";
import { tmpdir } from "node:os";
import { dirname, extname, join, posix, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const scriptsDir = dirname(fileURLToPath(import.meta.url));
const docsRoot = resolve(scriptsDir, "..");
const extRoot = resolve(docsRoot, "..");

const MONKEY_ASCII_ART = [
  "          ▓▓▓▓▓▓▓▓▓▓",
  "        ▓▓▓▓▓▓▓▓▓▓▓▓▓▓",
  "      ▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓",
  "    ▓▓▓▓░░░░░░▓▓░░░░░░▓▓▓▓",
  "░░░░▓▓░░░░░░░░░░░░░░░░░░▓▓░░░░",
  "░░░░▓▓░░████░░░░░░████░░▓▓░░░░",
  "  ░░▓▓░░  ██░░░░░░  ██░░▓▓░░",
  "    ▓▓░░░░░░░░░░░░░░░░░░▓▓",
  "      ▓▓░░░░░░░░░░░░░░▓▓",
  "        ▓▓▓▓░░░░░░▓▓▓▓",
  "            ▓▓▓▓▓▓        ░░",
  "          ▓▓▓▓▓▓▓▓▓▓      ▓▓",
  "          ▓▓▓▓▓▓▓▓▓▓    ▓▓▓▓",
  "        ▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓",
  "        ▓▓▓▓░░▓▓░░▓▓▓▓",
].join("\n");

function escapeHtml(text) {
  return String(text ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function slugify(text) {
  return String(text)
    .toLowerCase()
    .replace(/<[^>]+>/g, "")
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "") || "section";
}

function buildMonkeySvg(cssClass, ariaLabel) {
  const cellW = 11;
  const cellH = 21;
  const opacityMap = { "█": "1", "▓": "0.82", "░": "0.34" };
  const lines = MONKEY_ASCII_ART.split("\n");
  const cols = Math.max(...lines.map((line) => line.length), 1);
  const rows = lines.length;
  const rects = [];
  for (let y = 0; y < rows; y++) {
    const line = lines[y];
    let x = 0;
    while (x < line.length) {
      const ch = line[x];
      const op = opacityMap[ch];
      if (!op) {
        x++;
        continue;
      }
      let end = x + 1;
      while (end < line.length && line[end] === ch) end++;
      rects.push(
        `<rect x="${x * cellW}" y="${y * cellH}" width="${(end - x) * cellW}" height="${cellH}" fill="currentColor" opacity="${op}"/>`
      );
      x = end;
    }
  }
  const a11y = ariaLabel
    ? `role="img" aria-label="${escapeHtml(ariaLabel)}"`
    : 'aria-hidden="true" focusable="false"';
  return `<svg class="${cssClass}" viewBox="0 0 ${cols * cellW} ${rows * cellH}" shape-rendering="crispEdges" ${a11y}>${rects.join("")}</svg>`;
}

const MINI_MONKEY_SVG = buildMonkeySvg("mk-brand-monkey", null);
const HERO_MONKEY_SVG = buildMonkeySvg("monkey-art-svg", "agent monkey logo");

function relativePrefix(pageRelPath) {
  const depth = pageRelPath.split("/").length - 1;
  return "../".repeat(depth);
}

function resolvePortalHref(url, pageRelPath) {
  const cleaned = String(url ?? "").trim();
  if (/^(?:https?:\/\/|\/|\/\/)/i.test(cleaned)) {
    return cleaned;
  }
  return `${relativePrefix(pageRelPath)}${cleaned}`;
}

// ---------------------------------------------------------------------------
// Minimal Markdown -> Monkey Kit HTML renderer
// ---------------------------------------------------------------------------

function rewriteMarkdownHref(href, pageRelPath) {
  const safeHref = href.trim();
  if (/^(?:https?:|mailto:|altium:)/i.test(safeHref) || safeHref.startsWith("#")) {
    return safeHref;
  }
  const hashIdx = safeHref.indexOf("#");
  const pathPart = hashIdx >= 0 ? safeHref.slice(0, hashIdx) : safeHref;
  const hashPart = hashIdx >= 0 ? safeHref.slice(hashIdx) : "";
  if (!pathPart.endsWith(".md")) {
    return safeHref;
  }
  const normalized = pathPart.replace(/^\.\//, "");
  if (pageRelPath === "mcp/index.html") {
    if (normalized === "mcp.md") return `index.html${hashPart}`;
    if (!normalized.includes("/")) return `../guides/${normalized.slice(0, -3)}.html${hashPart}`;
  } else if (typeof pageRelPath === "string" && pageRelPath.startsWith("guides/")) {
    if (normalized === "mcp.md") return `../mcp/index.html${hashPart}`;
  } else if (normalized === "guides/mcp.md") {
    return `mcp/index.html${hashPart}`;
  }
  return `${pathPart.slice(0, -3)}.html${hashPart}`;
}

const INLINE_MATH_RE = /(?<!\\)(?<!\$)\$(?!\$)(?!\s)((?:\\\$|[^$\n])+?)(?<!\s)(?<!\\)\$(?!\$)(?![0-9])/g;
const CITE_ITEM_PATTERN = "\\[(\\d+)\\]\\((#ref-\\d+)\\)";
const CITE_SEP_PATTERN = "(?:,\\s*|\\s*[\\u2013-]\\s*)";
const CITE_BRACKET_PATTERN = `\\[${CITE_ITEM_PATTERN}(?:${CITE_SEP_PATTERN}${CITE_ITEM_PATTERN})*\\]`;
const CITE_GROUP_RE = new RegExp(
  `${CITE_BRACKET_PATTERN}(?:\\s*[\\u2013-]\\s*${CITE_BRACKET_PATTERN})*`,
  "g"
);
const CITE_ITEM_RE = new RegExp(CITE_ITEM_PATTERN, "g");
const MATH_BLOCK_OPEN_RE = /^\s*\$\$\s*$/;
const MATH_BLOCK_SINGLE_RE = /^\s*\$\$(.+?)\$\$\s*$/;
const CALLOUT_GH_RE = /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$/i;

function renderInline(text, pageRelPath = "") {
  const codeTokens = [];
  const mathTokens = [];
  const citeTokens = [];
  let out = String(text).replace(/`([^`]+)`/g, (_, code) => {
    const idx = codeTokens.length;
    codeTokens.push(`<code>${escapeHtml(code)}</code>`);
    return `\u0000CODE${idx}\u0000`;
  });
  out = out.replace(INLINE_MATH_RE, (_, tex) => {
    const idx = mathTokens.length;
    mathTokens.push(`<span class="mk-math-inline">$${escapeHtml(tex)}$</span>`);
    return `\u0000MATH${idx}\u0000`;
  });
  out = out.replace(/\\\$/g, "$");
  out = out.replace(CITE_GROUP_RE, (group) => {
    const rendered = group.replace(CITE_ITEM_RE, (_, num, href) => {
      const safeHref = escapeHtml(rewriteMarkdownHref(href, pageRelPath));
      return `<a href="${safeHref}">${num}</a>`;
    });
    const idx = citeTokens.length;
    citeTokens.push(`<sup class="mk-cite">${rendered}</sup>`);
    return `\u0000CITE${idx}\u0000`;
  });
  out = escapeHtml(out);
  out = out.replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g, (_, alt, src) => {
    const safeSrc = rewriteMarkdownHref(src, pageRelPath);
    return `<img src="${safeSrc}" alt="${alt}">`;
  });
  out = out.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (_, label, href) => {
    const safeHref = rewriteMarkdownHref(href, pageRelPath);
    const isExternal = /^https?:\/\//i.test(safeHref);
    const attrs = isExternal ? ' target="_blank" rel="noopener"' : "";
    return `<a href="${safeHref}"${attrs}>${label}</a>`;
  });
  out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  out = out.replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, "$1<em>$2</em>");
  out = out.replace(/\u0000CITE(\d+)\u0000/g, (_, idx) => citeTokens[Number(idx)]);
  out = out.replace(/\u0000MATH(\d+)\u0000/g, (_, idx) => mathTokens[Number(idx)]);
  out = out.replace(/\u0000CODE(\d+)\u0000/g, (_, idx) => codeTokens[Number(idx)]);
  return out;
}

function renderCodeBlock(code, lang) {
  const label = (lang || "text").trim();
  return [
    '<div class="mk-code-block">',
    `<div class="mk-code-bar"><span>${escapeHtml(label)}</span><button type="button" class="mk-copy-btn">Copy</button></div>`,
    `<pre><code>${escapeHtml(code)}</code></pre>`,
    "</div>",
  ].join("");
}

function splitTableRow(line) {
  let trimmed = line.trim();
  if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
  if (trimmed.endsWith("|")) trimmed = trimmed.slice(0, -1);
  const cells = [];
  let buf = "";
  let escaped = false;
  for (let i = 0; i < trimmed.length; i++) {
    const ch = trimmed[i];
    if (escaped) {
      if (ch === "|") {
        buf += "|";
      } else {
        buf += "\\" + ch;
      }
      escaped = false;
    } else if (ch === "\\") {
      escaped = true;
    } else if (ch === "|") {
      cells.push(buf.trim());
      buf = "";
    } else {
      buf += ch;
    }
  }
  if (escaped) buf += "\\";
  cells.push(buf.trim());
  return cells;
}

function consumeMathBlock(lines, idx) {
  const single = lines[idx].match(MATH_BLOCK_SINGLE_RE);
  if (single) {
    return {
      html: `<div class="mk-math-block">$$${escapeHtml(single[1].trim())}$$</div>`,
      nextIdx: idx + 1,
    };
  }
  let cur = idx + 1;
  const body = [];
  while (cur < lines.length && !MATH_BLOCK_OPEN_RE.test(lines[cur])) {
    body.push(lines[cur]);
    cur++;
  }
  return {
    html: `<div class="mk-math-block">$$\n${escapeHtml(body.join("\n").trim())}\n$$</div>`,
    nextIdx: cur < lines.length ? cur + 1 : cur,
  };
}

function renderListItemBody(itemLines, pageRelPath) {
  const hasBlockMath = itemLines.some(
    (ln) => MATH_BLOCK_OPEN_RE.test(ln) || MATH_BLOCK_SINGLE_RE.test(ln)
  );
  if (!hasBlockMath) {
    return renderInline(itemLines.join(" "), pageRelPath);
  }
  const parts = [];
  let prose = [];
  let idx = 0;
  while (idx < itemLines.length) {
    const ln = itemLines[idx];
    if (MATH_BLOCK_OPEN_RE.test(ln) || MATH_BLOCK_SINGLE_RE.test(ln)) {
      if (prose.length > 0) {
        parts.push(renderInline(prose.join(" "), pageRelPath));
        prose = [];
      }
      const consumed = consumeMathBlock(itemLines, idx);
      parts.push(consumed.html);
      idx = consumed.nextIdx;
    } else {
      prose.push(ln);
      idx++;
    }
  }
  if (prose.length > 0) {
    parts.push(renderInline(prose.join(" "), pageRelPath));
  }
  return parts.join("");
}

function isTableSeparator(line) {
  const cells = splitTableRow(line);
  return cells.length > 0 && cells.every((cell) => /^:?-{3,}:?$/.test(cell));
}

function renderMarkdown(markdown, pageRelPath = "") {
  const lines = markdown.replace(/\r\n/g, "\n").split("\n");
  const blocks = [];
  const toc = [];
  const usedSlugs = new Map();

  function uniqueSlug(base) {
    const count = usedSlugs.get(base) ?? 0;
    usedSlugs.set(base, count + 1);
    return count === 0 ? base : `${base}-${count + 1}`;
  }

  let i = 0;
  let pendingAnchor = "";
  const ANCHOR_ONLY_RE = /^<a\s+id="([^"]+)"\s*>\s*<\/a>\s*$/;
  while (i < lines.length) {
    const line = lines[i];

    if (/^\s*$/.test(line)) {
      i++;
      continue;
    }

    // Standalone HTML anchor (<a id="ref-1"></a>) attaches to the next heading or paragraph
    const anchorMatch = line.trim().match(ANCHOR_ONLY_RE);
    if (anchorMatch) {
      pendingAnchor = anchorMatch[1];
      i++;
      continue;
    }

    // Standalone HTML comment block (e.g. sync markers)
    if (line.trim().startsWith("<!--")) {
      while (i < lines.length && !lines[i].includes("-->")) {
        i++;
      }
      if (i < lines.length) i++;
      continue;
    }

    // Fenced code block (supports leading indentation, e.g. inside lists)
    const fence = line.match(/^(\s*)```(.*)$/);
    if (fence) {
      const indentLen = fence[1].length;
      const lang = fence[2].trim();
      const body = [];
      i++;
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) {
        const raw = lines[i];
        const stripped = indentLen > 0
          ? raw.replace(new RegExp(`^ {0,${indentLen}}`), "")
          : raw;
        body.push(stripped);
        i++;
      }
      if (i < lines.length) i++;
      blocks.push(renderCodeBlock(body.join("\n"), lang));
      continue;
    }

    // Display math block ($$...$$)
    if (MATH_BLOCK_OPEN_RE.test(line) || MATH_BLOCK_SINGLE_RE.test(line)) {
      const consumed = consumeMathBlock(lines, i);
      blocks.push(consumed.html);
      i = consumed.nextIdx;
      continue;
    }

    // Heading
    const heading = line.match(/^(#{1,4})\s+(.+)$/);
    if (heading) {
      const level = heading[1].length;
      const rawTitle = heading[2].trim();
      const slug = pendingAnchor || uniqueSlug(slugify(rawTitle));
      pendingAnchor = "";
      if (level === 2 || level === 3) {
        toc.push({ level, slug, title: rawTitle.replace(/`([^`]+)`/g, "$1") });
      }
      blocks.push(`<h${level} id="${escapeHtml(slug)}">${renderInline(rawTitle, pageRelPath)}</h${level}>`);
      i++;
      continue;
    }

    // Horizontal rule
    if (/^\s*(?:-{3,}|\*{3,})\s*$/.test(line)) {
      blocks.push("<hr>");
      i++;
      continue;
    }

    // Table
    if (line.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      const headers = splitTableRow(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].includes("|") && !/^\s*$/.test(lines[i])) {
        rows.push(splitTableRow(lines[i]));
        i++;
      }
      const thead = `<thead><tr>${headers.map((h) => `<th>${renderInline(h, pageRelPath)}</th>`).join("")}</tr></thead>`;
      const tbody = `<tbody>${rows
        .map((r) => `<tr>${headers.map((_, col) => `<td>${renderInline(r[col] ?? "", pageRelPath)}</td>`).join("")}</tr>`)
        .join("")}</tbody>`;
      blocks.push(`<div class="mk-table-wrap"><table>${thead}${tbody}</table></div>`);
      continue;
    }

    // Blockquote / callout
    if (/^\s*>\s?/.test(line)) {
      const quoteLines = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        quoteLines.push(lines[i].replace(/^\s*>\s?/, ""));
        i++;
      }
      const firstLine = (quoteLines[0] ?? "").trim();
      const ghCallout = firstLine.match(CALLOUT_GH_RE);
      if (ghCallout) {
        const kindRaw = ghCallout[1].toLowerCase();
        const kindMap = {
          note: "info",
          tip: "tip",
          important: "decision",
          warning: "warning",
          caution: "breaking",
        };
        const rest = ghCallout[2] ? [ghCallout[2], ...quoteLines.slice(1)] : quoteLines.slice(1);
        const innerHtml = renderMarkdown(rest.join("\n"), pageRelPath).html;
        blocks.push(
          `<div class="mk-callout" data-kind="${kindMap[kindRaw] ?? "info"}"><strong>${escapeHtml(kindRaw)}</strong>${innerHtml}</div>`
        );
      } else {
        const text = quoteLines.join(" ").trim();
        const tipMatch = text.match(/^\*\*(Tip|Note|Warning|Important):\*\*\s*(.+)$/i);
        if (tipMatch) {
          const kind = tipMatch[1].toLowerCase() === "warning" ? "warning" : tipMatch[1].toLowerCase() === "tip" ? "tip" : "info";
          blocks.push(`<div class="mk-callout" data-kind="${kind}"><strong>${escapeHtml(tipMatch[1])}</strong><p>${renderInline(tipMatch[2], pageRelPath)}</p></div>`);
        } else {
          blocks.push(`<blockquote><p>${renderInline(text, pageRelPath)}</p></blockquote>`);
        }
      }
      continue;
    }

    // Unordered or ordered list (with indented continuation lines)
    if (/^\s*(?:[-*]|\d+\.)\s+/.test(line)) {
      const ordered = /^\s*\d+\.\s+/.test(line);
      const tag = ordered ? "ol" : "ul";
      const items = [];
      while (i < lines.length && /^\s*(?:[-*]|\d+\.)\s+/.test(lines[i])) {
        const itemLines = [lines[i].replace(/^\s*(?:[-*]|\d+\.)\s+/, "")];
        i++;
        while (
          i < lines.length &&
          /^\s{2,}[^\s]/.test(lines[i]) &&
          !/^\s*(?:[-*]|\d+\.)\s+/.test(lines[i]) &&
          !/^\s*```/.test(lines[i])
        ) {
          itemLines.push(lines[i].trim());
          i++;
        }
        items.push(`<li>${renderListItemBody(itemLines, pageRelPath)}</li>`);
      }
      blocks.push(`<${tag}>${items.join("")}</${tag}>`);
      continue;
    }

    // Paragraph
    const para = [];
    while (
      i < lines.length &&
      !/^\s*$/.test(lines[i]) &&
      !ANCHOR_ONLY_RE.test(lines[i].trim()) &&
      !lines[i].trim().startsWith("<!--") &&
      !/^\s*```/.test(lines[i]) &&
      !MATH_BLOCK_OPEN_RE.test(lines[i]) &&
      !MATH_BLOCK_SINGLE_RE.test(lines[i]) &&
      !/^#{1,4}\s+/.test(lines[i]) &&
      !/^\s*>\s?/.test(lines[i]) &&
      !/^\s*(?:[-*]|\d+\.)\s+/.test(lines[i]) &&
      !(lines[i].includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1]))
    ) {
      para.push(lines[i].trim());
      i++;
    }
    const idAttr = pendingAnchor ? ` id="${escapeHtml(pendingAnchor)}"` : "";
    pendingAnchor = "";
    blocks.push(`<p${idAttr}>${renderInline(para.join(" "), pageRelPath)}</p>`);
  }

  return { html: blocks.join("\n"), toc };
}

// ---------------------------------------------------------------------------
// API & MCP Reference generator from OpenAPI + tools.json
// ---------------------------------------------------------------------------

const TOOL_GROUPS = [
  {
    id: "session",
    title: "Session, Projects, Preferences & Collaboration",
    summary: "Inspect the live Altium session (license, A365 status, UI theme, instance_id/port, workspace & Free Documents), read and safely update Altium preferences & Advanced Settings, orient quickly on large projects, create/open/focus/close projects, open/create/add/remove/close/save documents non-modally, and manage A365 comments.",
    names: new Set(["get_session", "get_preferences", "update_preferences", "get_project_summary", "list_projects", "open_project", "focus_project", "close_project", "list_project_documents", "create_project", "create_document", "add_document", "remove_document", "open_document", "close_documents", "save_documents", "manage_comments"]),
  },
  {
    id: "objects",
    title: "Unified Design Objects",
    summary: "Query, create, update, delete, inspect selection, highlight objects, annotate schematics, repour polygons, and run non-modal PCB routing assist (unroute, gloss, retrace) across .SchDoc, .PcbDoc, .SchLib, .PcbLib, and Multi-Board documents.",
    names: new Set(["query_objects", "create_objects", "update_objects", "delete_objects", "get_selection", "show_objects", "annotate_schematics", "repour_polygons", "route_assist"]),
  },
  {
    id: "libraries",
    title: "Libraries, A365 Cloud & Source Lookup",
    summary: "List, manage, and search stock installed libraries, search/browse/inspect/download/place/sync/author Altium 365 managed components, folders, lifecycles, users, workspaces, managed projects (list & admin), Cloud/Git/SVN VCS inspection & writes, A365 tasks, and cloud lifecycles, tags, and metadata non-modally, and locate/open component source libraries.",
    names: new Set(["list_installed_libraries", "manage_installed_libraries", "search_library_components", "list_cloud_libraries", "search_cloud_components", "get_cloud_item", "download_cloud_item", "browse_cloud_workspace", "list_managed_projects", "manage_managed_project", "get_vcs_status", "manage_a365_tasks", "manage_cloud_lifecycle", "sync_cloud_components", "manage_vcs", "create_cloud_component", "resolve_component_source", "open_component_source"]),
  },
  {
    id: "compiled",
    title: "Verification, ECO, Stackup, Impedance, BOM, Rules & Variants",
    summary: "Compile live projects headlessly (compile_project, review_live_design, get_netlist), run non-modal Schematic↔PCB ECO diff (compare_sch_pcb), headless Schematic-to-PCB ECO (update_pcb), and component linking (link_components), inspect physical layer stack/impedance/drill pairs/xSignals, run Altium's live Simbeor 2D field solver (evaluate_impedance), edit layer stacks (including A365 cloud stackup templates), impedance profiles, via spans, exports, and cross-section diagrams (manage_layer_stack), inspect live PCB routing context, extract and manage live BOM/ActiveBOM data (get_bom, manage_activebom), inspect A365 release history & readiness (manage_a365_releases), manage PCB design rules, classes/diff pairs, and Online/Batch DRC options, run rule-scoped DRC, and edit project parameters & variants.",
    names: new Set(["compile_project", "review_live_design", "get_netlist", "compare_sch_pcb", "update_pcb", "link_components", "get_layer_stack", "evaluate_impedance", "manage_layer_stack", "get_routing_context", "get_bom", "manage_activebom", "manage_a365_releases", "manage_design_rules", "manage_pcb_classes", "manage_drc_options", "run_drc", "get_unrouted", "manage_project_parameters", "manage_project_variants"]),
  },
  {
    id: "outjobs",
    title: "OutJobs & Manufacturing Outputs",
    summary: "Generate clean non-modal .OutJob files and execute outputs synchronously into a destination folder.",
    names: new Set(["create_outjob", "run_outjob"]),
  },
  {
    id: "multiboard",
    title: "Multi-Board Systems, Harness & Net Refactoring",
    summary: "Analyze .PrjMbd/.MbsDoc system netlists and C0 shared-board hazards, safely refactor nets across boards, sync/export/measure 3D .MbaDoc assemblies, and inspect .HarDoc/.LdrDoc harnesses.",
    names: new Set(["get_multiboard_system", "refactor_net", "manage_multiboard_assembly", "get_harness"]),
  },
  {
    id: "visual",
    title: "Visual Capture, Interactive WebView Reports & Panel",
    summary: "Capture document PNGs, render interactive Monkey Kit reports/forms/drawing canvases with live cross-probing and user-response callbacks, post Messages panel notifications, and read area-organized agent guides.",
    names: new Set(["capture_view", "open_report", "open_webview", "get_webview_responses", "post_message", "get_agent_guide"]),
  },
];

const EFFECT_META = {
  read: { label: "Read only", badgeKind: "fixed" },
  session: { label: "Session view", badgeKind: "info" },
  add: { label: "Adds objects", badgeKind: "warning" },
  create: { label: "Creates document", badgeKind: "warning" },
  edit: { label: "Modifies document", badgeKind: "error" },
};

function resolveRef(schema, defs) {
  if (!schema || typeof schema !== "object") return schema;
  if (typeof schema.$ref === "string" && schema.$ref.startsWith("#/$defs/")) {
    const name = schema.$ref.slice("#/$defs/".length);
    if (defs && defs[name]) return { ...defs[name], description: schema.description ?? defs[name].description };
  }
  return schema;
}

function formatSchemaType(schema, defs) {
  const resolved = resolveRef(schema, defs);
  if (!resolved || typeof resolved !== "object") return "any";
  if (typeof schema?.$ref === "string" && schema.$ref.startsWith("#/$defs/")) {
    const refName = schema.$ref.slice("#/$defs/".length);
    if (resolved.type === "object" && resolved.properties) return refName;
  }
  if (Array.isArray(resolved.enum)) {
    return resolved.enum.map((v) => JSON.stringify(v)).join(" | ");
  }
  if ("const" in resolved) return JSON.stringify(resolved.const);
  if (Array.isArray(resolved.anyOf)) {
    return resolved.anyOf.map((s) => formatSchemaType(s, defs)).join(" | ");
  }
  if (resolved.type === "array") {
    return `${formatSchemaType(resolved.items, defs)}[]`;
  }
  return resolved.type ?? "object";
}

function formatConstraints(schema, isRequired) {
  const parts = [];
  parts.push(isRequired ? "required" : "optional");
  if ("default" in schema) parts.push(`default ${JSON.stringify(schema.default)}`);
  if (schema.minLength !== undefined) parts.push(`minLen ${schema.minLength}`);
  if (schema.maxLength !== undefined) parts.push(`maxLen ${schema.maxLength}`);
  if (schema.minimum !== undefined) parts.push(`min ${schema.minimum}`);
  if (schema.maximum !== undefined) parts.push(`max ${schema.maximum}`);
  if (schema.minItems !== undefined) parts.push(`minItems ${schema.minItems}`);
  if (schema.maxItems !== undefined) parts.push(`maxItems ${schema.maxItems}`);
  return parts.join(", ");
}

function renderSchemaFields(schema, depth = 0, rootDefs = null) {
  const defs = rootDefs ?? schema?.$defs ?? {};
  const resolved = resolveRef(schema, defs);
  const props = resolved?.properties;
  if (!props || Object.keys(props).length === 0) {
    return '<p class="muted">No fields (pass <code>{}</code>).</p>';
  }
  const required = new Set(resolved.required ?? []);
  const rows = Object.entries(props).map(([name, rawProp]) => {
    const prop = resolveRef(rawProp, defs);
    const typeText = formatSchemaType(rawProp, defs);
    const notes = formatConstraints(prop, required.has(name));
    let desc = prop.description ? escapeHtml(prop.description).replace(/\n/g, "<br>") : "";
    let nested = "";
    const arrayItem = prop.type === "array" ? resolveRef(prop.items, defs) : null;
    const childObj = prop.type === "object" && prop.properties
      ? prop
      : arrayItem?.type === "object" && arrayItem.properties
        ? arrayItem
        : null;
    if (childObj && depth < 2) {
      const count = Object.keys(childObj.properties).length;
      nested = `<details style="margin-top:0.35rem;"><summary style="cursor:pointer;color:var(--mk-text-dim);font-size:0.85em;">${count} nested field${count === 1 ? "" : "s"}</summary>${renderSchemaFields(childObj, depth + 1, defs)}</details>`;
    }
    return `<tr><td><code>${escapeHtml(name)}</code></td><td><code>${escapeHtml(typeText)}</code></td><td>${escapeHtml(notes)}</td><td>${desc}${nested}</td></tr>`;
  });
  return `<div class="mk-table-wrap"><table><thead><tr><th>Field</th><th>Type</th><th>Constraints</th><th>Description</th></tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
}

function collectOperations(openapi, toolsDoc) {
  const toolByName = new Map((toolsDoc.tools ?? []).map((tool) => [tool.name, tool]));
  const ops = [];
  for (const [routePath, item] of Object.entries(openapi.paths ?? {})) {
    for (const method of ["get", "post", "put", "delete", "patch"]) {
      const op = item[method];
      if (!op) continue;
      const tool = toolByName.get(op.operationId);
      ops.push({
        name: op.operationId,
        method: method.toUpperCase(),
        path: routePath,
        transportOnly: op["x-agent-monkey-transport-only"] === true,
        effect: op["x-agent-monkey-effect"] ?? "read",
        description: (op.description ?? op.summary ?? "").trim(),
        tool,
      });
    }
  }
  ops.sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
  return ops;
}

function groupForTool(name) {
  for (const group of TOOL_GROUPS) {
    if (group.names.has(name)) return group;
  }
  return { id: "other", title: "Other Tools", summary: "Additional Agent Monkey operations." };
}

function renderApiPage(ops, port = 8770) {
  const mcpOps = ops.filter((op) => !op.transportOnly && op.tool);
  const toc = [
    { level: 2, slug: "tool-index", title: "Tool Index" },
  ];

  const indexRows = mcpOps.map((op) => {
    const group = groupForTool(op.name);
    const meta = EFFECT_META[op.effect] ?? { label: op.effect, badgeKind: "info" };
    const argNames = Object.keys(op.tool.inputSchema?.properties ?? {});
    const reqSet = new Set(op.tool.inputSchema?.required ?? []);
    const argsDisplay = argNames.length === 0
      ? "none"
      : argNames.map((n) => (reqSet.has(n) ? n : `${n}?`)).join(", ");
    return `<tr><td>${escapeHtml(group.title)}</td><td><a href="#tool-${escapeHtml(op.name)}"><code>${escapeHtml(op.name)}</code></a></td><td><span class="mk-badge" data-kind="${meta.badgeKind}">${escapeHtml(meta.label)}</span></td><td><code>${escapeHtml(argsDisplay)}</code></td></tr>`;
  });

  const sections = [];
  for (const group of [...TOOL_GROUPS, { id: "other", title: "Other Tools", summary: "Additional operations." }]) {
    const members = mcpOps.filter((op) => groupForTool(op.name).id === group.id);
    if (members.length === 0) continue;
    toc.push({ level: 2, slug: `group-${group.id}`, title: group.title });
    const cards = members.map((op) => {
      toc.push({ level: 3, slug: `tool-${op.name}`, title: op.name });
      const meta = EFFECT_META[op.effect] ?? { label: op.effect, badgeKind: "info" };
      const propNames = Object.keys(op.tool.inputSchema?.properties ?? {}).join(" ");
      const searchBlob = `${op.name} ${group.title} ${op.effect} ${op.description} ${propNames}`.toLowerCase();
      const descHtml = op.description
        .split(/\n\n+/)
        .map((p) => `<p>${escapeHtml(p).replace(/\n/g, "<br>")}</p>`)
        .join("");
      const ann = op.tool.annotations ?? {};
      const annText = Object.entries(ann)
        .map(([k, v]) => `${k}=${v}`)
        .join(" · ");
      return [
        `<article class="mk-api-card" id="tool-${escapeHtml(op.name)}" data-kind="${escapeHtml(op.effect)}" data-group="${escapeHtml(group.id)}" data-search="${escapeHtml(searchBlob)}">`,
        `<div class="mk-aod-head"><h3><code>${escapeHtml(op.name)}</code></h3><span class="mk-badge" data-kind="${meta.badgeKind}">${escapeHtml(meta.label)}</span></div>`,
        `<div class="mk-api-sig"><code>${escapeHtml(op.method)} ${escapeHtml(op.path)}</code> &nbsp;&middot;&nbsp; <code>MCP tools/call: ${escapeHtml(op.name)}</code></div>`,
        descHtml,
        annText ? `<p style="font-size:0.85em;color:var(--mk-text-dim);">MCP annotations: <code>${escapeHtml(annText)}</code></p>` : "",
        `<h4>Arguments</h4>`,
        renderSchemaFields(op.tool.inputSchema),
        `<details style="margin-top:0.5rem;"><summary style="cursor:pointer;color:var(--mk-accent);font-weight:700;">Response schema</summary>${renderSchemaFields(op.tool.outputSchema)}</details>`,
        `</article>`,
      ].join("\n");
    });
    sections.push(
      `<section id="group-${group.id}"><h2>${escapeHtml(group.title)}</h2><p>${escapeHtml(group.summary)}</p>${cards.join("\n")}</section>`
    );
  }

  const body = [
    `<h1>API &amp; MCP Tool Reference</h1>`,
    `<p>MCP tools served by Agent Monkey inside Altium Designer, generated directly from <code>contracts/main.tsp</code> (via <code>openapi.json</code> and <code>tools.json</code>). Every tool is also callable directly as <code>POST http://127.0.0.1:${port}/api/v1/ops/&lt;name&gt;</code>.</p>`,
    `<div class="mk-filter-bar" data-filter-scope="api">`,
    `<input type="search" id="api-search" placeholder="Filter tools by name, argument, or description..." aria-label="Filter API tools">`,
    `<select id="api-kind" aria-label="Filter by effect"><option value="">All effects</option><option value="read">Read only</option><option value="session">Session view</option><option value="add">Adds objects</option><option value="create">Creates document</option><option value="edit">Modifies document</option></select>`,
    `<span class="mk-filter-count" id="api-count">${mcpOps.length} / ${mcpOps.length} shown</span>`,
    `</div>`,
    `<h2 id="tool-index">Tool Index</h2>`,
    `<div class="mk-table-wrap"><table><thead><tr><th>Area</th><th>Tool</th><th>Effect</th><th>Arguments (? optional)</th></tr></thead><tbody>${indexRows.join("")}</tbody></table></div>`,
    sections.join("\n"),
  ].join("\n");

  return { html: body, toc, mcpOps };
}

function renderMcpPage(mcpMarkdown, ops) {
  const rendered = renderMarkdown(mcpMarkdown, "mcp/index.html");
  const transportOps = ops.filter((op) => op.transportOnly);
  const rows = transportOps.map(
    (op) => `<tr><td><code>${escapeHtml(op.name)}</code></td><td><code>${escapeHtml(op.method)} ${escapeHtml(op.path)}</code></td><td>${escapeHtml(op.description.split("\n")[0])}</td></tr>`
  );
  const extra = [
    `<h2 id="transport-only-operations">Transport-Only Operations</h2>`,
    `<p>These operations exist on the HTTP loopback server (health check and hidden-desktop host-test hooks) and are intentionally excluded from MCP <code>tools/list</code>.</p>`,
    `<div class="mk-table-wrap"><table><thead><tr><th>Operation</th><th>Route</th><th>Purpose</th></tr></thead><tbody>${rows.join("")}</tbody></table></div>`,
  ].join("\n");
  return {
    html: `${rendered.html}\n${extra}`,
    toc: [...rendered.toc, { level: 2, slug: "transport-only-operations", title: "Transport-Only Operations" }],
  };
}

function renderHomePage(identity) {
  const hero = [
    '<section style="text-align:center;padding:1.25rem 0 1.5rem;">',
    HERO_MONKEY_SVG,
    '<h1 class="monkey-title">agent monkey</h1>',
    `<p class="monkey-tagline">Live Altium Designer extension serving your open, in-memory design to AI agents over MCP and JSON API &mdash; v${escapeHtml(identity.version)}.</p>`,
    "</section>",
    '<div class="mk-callout" data-kind="note">',
    '<p><strong>First Public Release:</strong> This is the initial release of Agent Monkey for Altium Designer. Expect some sharp edges across Altium versions, panel layouts, and live SDK workflows &mdash; please report bugs or rough spots on <a href="https://github.com/wavenumber-eng/altium_monkey/issues">GitHub Issues</a>.</p>',
    "</div>",
  ].join("\n");

  const cards = [
    {
      href: "guides/install.html",
      title: "Install & Client Setup",
      body: "Per-profile install for Altium Designer 24.10.1+ (.NET 6, 8, and 10) and one-command MCP client setup.",
      meta: "install.ps1 · setup-clients.ps1 · status.ps1",
    },
    {
      href: "guides/building.html",
      title: "Building from Source & Toolchains",
      body: "Prerequisites matrix (.NET 10 SDK, .NET 8 Runtime, Node 20+, MSVC NativeAOT), Release zip vs. git clone, full command reference, and troubleshooting.",
      meta: "check.ps1 · package.ps1 · package-release.ps1",
    },
    {
      href: "guides/agent-terminal.html",
      title: "Embedded Agent Terminal",
      body: "Run Antigravity (agy), Claude Code, Codex, or PowerShell right inside Altium Designer with live project context, auto-reconnect, session reattach, and per-instance port isolation.",
      meta: "ConPTY · Auto-Reattach · Multi-Instance",
    },
    {
      href: "api/index.html",
      title: "API & MCP Tool Reference",
      body: "Contract-generated reference for live MCP tools, effect annotations, strict schemas, and edit receipts.",
      meta: "Generated from contracts/main.tsp",
    },
    {
      href: "guides/object-model.html",
      title: "Unified Object Model",
      body: "Flat id/kind/parent graph across sheets, boards, libraries, and multi-board docs with exact grid units, dry_run, expect, and @ref.",
      meta: "query · create · update · delete · show",
    },
    {
      href: "guides/api-architecture.html",
      title: "Co-Design API Architecture",
      body: "Compact Object API design, shared layer/enum naming, pin hotspots, building parts directly on sheets/boards, and size budgets.",
      meta: "Naming · Direct Build · Lifecycle",
    },
    {
      href: "guides/library-authoring.html",
      title: "Library Authoring (.SchLib & .PcbLib)",
      body: "Live schematic symbol and footprint authoring with @ref batches, automatic pin-over-body ordering, footprint links, and bundled starter libraries.",
      meta: "symbol · pin · footprint · pad",
    },
    {
      href: "guides/a365.html",
      title: "Altium 365 & Cloud Workspace",
      body: "Non-modal cloud component search, deep item/where-used inspection, local .SchLib and .PcbLib download, cloud component placement, sync & creation, workspace browsing, managed projects & admin, Cloud/Git/SVN VCS inspection & writes, A365 tasks, cloud lifecycles and tags, releases, ActiveBOM health, and review comments.",
      meta: "create_cloud_component · sync_cloud_components · manage_vcs · manage_a365_releases · manage_activebom",
    },
    {
      href: "guides/schematic-editing.html",
      title: "Schematic Authoring",
      body: "Build parts directly on a sheet or place from local libraries or Altium 365 cloud, edit placed pins, IEEE symbols, locks, and text frames in place, wire nets, and annotate without modal popups.",
      meta: "component · pin · wire · text_frame",
    },
    {
      href: "guides/pcb-editing.html",
      title: "PCB Layout, Routing, Stackup & Impedance",
      body: "Place or build components on the board, edit component pads and 3D STEP bodies in place, route and gloss/retrace copper, repour polygons, run live Simbeor 2D impedance calculations (forward, reverse, sweeps, custom), and edit stackups, profiles, and cross-section diagrams.",
      meta: "In-place edits · Simbeor evaluate_impedance · manage_layer_stack",
    },
    {
      href: "guides/x3-cli.html",
      title: "x3 Companion CLI",
      body: "Standalone Windows x64 native Rust CLI (x3.exe + geometer.exe) for 2D quasi-TEM impedance solving and trace slicing, headless Multi-Board .MbaDoc inspection, 3D Z-stack timing, 15-rule DRC, 3D STEP/GLB, ODB++, Gerber/IPC-2581, and toon SVGs.",
      meta: "x3 impedance · x3 inspect mba · x3 timing · x3 drc",
    },
    {
      href: "guides/impedance-solver.html",
      title: "Impedance Field Solver Deep Dive",
      body: "Mathematical formulation, finite-volume cut-cell discretization, complementary-energy capacitance lower bound, loss/dispersion physics, validation tables, and academic bibliography behind the offline 2D quasi-TEM field solver.",
      meta: "x3 impedance · Shortley-Weller · Djordjevic-Sarkar",
    },
    {
      href: "guides/verification-and-project.html",
      title: "ECO, Rules, Classes, DRC & Variants",
      body: "Run headless Schematic-to-PCB ECO (update_pcb), link PCB components (link_components), diff SCH↔PCB sync, author PCB design rules, classes, and DRC options, run rule-scoped DRC and schematic ERC without modal popups, check unrouted airwires, and edit variants or Altium preferences.",
      meta: "update_pcb · link_components · manage_design_rules · run_drc",
    },
    {
      href: "guides/outjobs.html",
      title: "Programmatic OutJobs",
      body: "Generate clean .OutJob files from presets and run Gerbers, drill, pick-and-place, BOM, STEP, and PDFs without opening external viewers.",
      meta: "create_outjob · run_outjob",
    },
    {
      href: "guides/visual-capture.html",
      title: "Visual Capture & Reports",
      body: "Capture live document PNGs, open interactive WebView design reviews and forms inside Altium with live cross-probing, and post Messages panel cards.",
      meta: "capture_view · open_report · open_webview",
    },
    {
      href: "guides/multiboard.html",
      title: "Multi-Board Design",
      body: "Inspect .PrjMbd and .MbsDoc cross-board netlists, flag repeated-board hazards, rename nets safely across boards, and sync, export, and measure 3D .MbaDoc assemblies.",
      meta: "get_multiboard_system · refactor_net · .MbaDoc",
    },
    {
      href: "guides/recipes.html",
      title: "Co-Design Recipes",
      body: "Copy-paste JSON/MCP workflows for live netlists, ERC review, schematic markup, parameter edits, and board overlays.",
      meta: "Live unsaved memory · Ctrl+Z safe",
    },
    {
      href: "guides/agent-tips.html",
      title: "Agent Tips & Tricks",
      body: "Practical Altium Designer gotchas, coordinate rules, library workflows, and when to pair live tools with offline altium-monkey Python scripts.",
      meta: "get_agent_guide · Practical tips",
    },
    {
      href: "mcp/index.html",
      title: "MCP & HTTP Transport",
      body: "Local stdio bridge, loopback security (Host/Origin/Bearer), one-at-a-time UI queue, modal checks, protocol versions, and error codes.",
      meta: "stdio bridge · POST /mcp · /api/v1/ops/<name>",
    },
  ];

  const cardGrid = `<div class="mk-card-grid">${cards
    .map((c) => {
      const badges = c.meta
        .split("·")
        .map((item) => item.trim())
        .filter(Boolean)
        .map((item) => `<span class="mk-badge">${escapeHtml(item)}</span>`)
        .join("");
      return `<a class="mk-card" href="${c.href}"><h3>${escapeHtml(c.title)}</h3><p>${escapeHtml(c.body)}</p><div class="mk-card-meta">${badges}</div></a>`;
    })
    .join("")}</div>`;

  const port = identity.port || 8770;
  const quickStart = renderMarkdown([
    "## Quick Start",
    "",
    "Close Altium Designer, install the prebuilt package for your Altium runtime from a **GitHub Release zip** (`install.ps1`) — or build directly from a **public git clone** (`install.ps1 -FromSource`, see [Building from Source & Toolchains](guides/building.md)) — register your MCP client, and start Altium (no separate `.NET` Runtime needed for prebuilt releases; run elevated only if `%ProgramData%\\Altium` is write-restricted):",
    "",
    "```powershell",
    "# Prebuilt GitHub Release zip (includes dist\\)",
    "powershell -ExecutionPolicy Bypass -File .\\install.ps1",
    "",
    "# Public git clone (builds from source; requires .NET 10 SDK + Node.js 20+)",
    "powershell -ExecutionPolicy Bypass -File .\\install.ps1 -FromSource",
    "",
    "powershell -ExecutionPolicy Bypass -File .\\scripts\\install\\setup-clients.ps1",
    "powershell -ExecutionPolicy Bypass -File .\\status.ps1",
    "```",
    "",
    `Once Altium is open, your AI client connects through the bundled local \`stdio\` bridge (\`agent-monkey-bridge.exe\` — standalone NativeAOT, zero tokens stored in client configs), or directly over HTTP on \`http://127.0.0.1:${port}/mcp\` for scripts and SSH tunnels. Every tool reads your **live, unsaved** schematic and board state in memory and groups each edit into a single Ctrl+Z Undo step without auto-saving your files.`,
  ].join("\n"), "index.html");

  return {
    html: `${hero}\n${cardGrid}\n${quickStart.html}`,
    toc: [],
  };
}

// ---------------------------------------------------------------------------
// Monkey Kit HTML5 Page Shell & Client Script
// ---------------------------------------------------------------------------

const SIDEBAR = [
  {
    heading: "Getting Started",
    links: [
      { label: "Overview", href: "index.html" },
      { label: "Install & Client Setup", href: "guides/install.html" },
      { label: "Building from Source & Toolchains", href: "guides/building.html" },
      { label: "Agent Terminal", href: "guides/agent-terminal.html" },
      { label: "Unified Object Model", href: "guides/object-model.html" },
      { label: "Co-Design API Architecture", href: "guides/api-architecture.html" },
    ],
  },
  {
    heading: "Authoring & Verification",
    links: [
      { label: "Library Authoring", href: "guides/library-authoring.html" },
      { label: "Altium 365 & Cloud Workspace", href: "guides/a365.html" },
      { label: "Schematic Authoring", href: "guides/schematic-editing.html" },
      { label: "PCB Layout, Routing & Stackup", href: "guides/pcb-editing.html" },
      { label: "x3 Companion CLI", href: "guides/x3-cli.html" },
      { label: "Impedance Field Solver Deep Dive", href: "guides/impedance-solver.html" },
      { label: "Rules, Classes, DRC & Variants", href: "guides/verification-and-project.html" },
      { label: "Programmatic OutJobs", href: "guides/outjobs.html" },
      { label: "Visual Capture & Reports", href: "guides/visual-capture.html" },
      { label: "Multi-Board Design", href: "guides/multiboard.html" },
      { label: "Co-Design Recipes", href: "guides/recipes.html" },
      { label: "Agent Tips & Tricks", href: "guides/agent-tips.html" },
    ],
  },
  {
    heading: "Reference",
    links: [
      { label: "API & MCP Tools", href: "api/index.html" },
      { label: "MCP & HTTP Transport", href: "mcp/index.html" },
    ],
  },
];

const SITE_JS = `(function () {
  var root = document.documentElement;
  var prefix = document.body.getAttribute("data-root-prefix") || "";

  function syncButtons() {
    var theme = root.getAttribute("data-theme") || "amber";
    document.querySelectorAll("[data-set-theme]").forEach(function (btn) {
      btn.setAttribute("data-active", btn.getAttribute("data-set-theme") === theme ? "true" : "false");
    });
    var font = root.getAttribute("data-font") || "stroke";
    document.querySelectorAll("[data-set-font]").forEach(function (btn) {
      btn.setAttribute("data-active", btn.getAttribute("data-set-font") === font ? "true" : "false");
    });
  }

  function applySvgFrameMode(frame, mode) {
    frame.setAttribute("data-canvas", mode);
    frame.querySelectorAll("[data-svg-canvas]").forEach(function (btn) {
      btn.setAttribute("data-active", btn.getAttribute("data-svg-canvas") === mode ? "true" : "false");
    });
    var nextSrc = frame.getAttribute(mode === "dark" ? "data-dark-src" : "data-paper-src");
    var nextName = frame.getAttribute(mode === "dark" ? "data-dark-name" : "data-paper-name");
    if (nextSrc) {
      var img = frame.querySelector(".mk-svg-canvas img");
      if (img) {
        img.setAttribute("src", nextSrc);
        if (nextName && !img.getAttribute("alt")) img.setAttribute("alt", nextName);
      }
      var openLink = frame.querySelector(".mk-svg-bar a");
      if (openLink) openLink.setAttribute("href", nextSrc);
      var label = frame.querySelector(".mk-svg-bar > span");
      if (label && nextName) label.textContent = nextName;
    }
  }

  function syncPairedSvgFrames() {
    var theme = root.getAttribute("data-theme") || "amber";
    var mode = theme === "light" ? "paper" : "dark";
    document.querySelectorAll(".mk-svg-frame[data-paper-src][data-dark-src]").forEach(function (frame) {
      if (!frame.hasAttribute("data-canvas-pinned")) {
        applySvgFrameMode(frame, mode);
      }
    });
  }

  document.querySelectorAll("[data-set-theme]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var val = btn.getAttribute("data-set-theme");
      root.setAttribute("data-theme", val);
      try { localStorage.setItem("am-docs-theme", val); } catch (e) {}
      syncButtons();
      syncPairedSvgFrames();
    });
  });

  document.querySelectorAll("[data-set-font]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var val = btn.getAttribute("data-set-font");
      root.setAttribute("data-font", val);
      try { localStorage.setItem("am-docs-font", val); } catch (e) {}
      syncButtons();
    });
  });
  syncButtons();

  var navToggle = document.getElementById("mk-sidebar-toggle");
  var drawerClose = document.getElementById("mk-drawer-close");
  var backdrop = document.getElementById("mk-backdrop");
  var drawerMq = window.matchMedia("(max-width: 1024px)");

  function syncNav() {
    if (!navToggle) return;
    if (drawerMq.matches) {
      var open = root.getAttribute("data-drawer-open") === "true";
      navToggle.setAttribute("aria-expanded", open ? "true" : "false");
      if (backdrop) backdrop.hidden = !open;
    } else {
      root.removeAttribute("data-drawer-open");
      if (backdrop) backdrop.hidden = true;
      var collapsed = root.getAttribute("data-sidebar-collapsed") === "true";
      navToggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
    }
  }

  if (navToggle) {
    navToggle.addEventListener("click", function () {
      if (drawerMq.matches) {
        if (root.getAttribute("data-drawer-open") === "true") root.removeAttribute("data-drawer-open");
        else root.setAttribute("data-drawer-open", "true");
      } else {
        if (root.getAttribute("data-sidebar-collapsed") === "true") {
          root.removeAttribute("data-sidebar-collapsed");
          try { localStorage.setItem("am-docs-sidebar", "open"); } catch (e) {}
        } else {
          root.setAttribute("data-sidebar-collapsed", "true");
          try { localStorage.setItem("am-docs-sidebar", "collapsed"); } catch (e) {}
        }
      }
      syncNav();
    });
  }
  function closeDrawer() { root.removeAttribute("data-drawer-open"); syncNav(); }
  if (drawerClose) drawerClose.addEventListener("click", closeDrawer);
  if (backdrop) backdrop.addEventListener("click", closeDrawer);
  document.addEventListener("keydown", function (ev) { if (ev.key === "Escape") closeDrawer(); });
  syncNav();

  document.querySelectorAll(".mk-copy-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var block = btn.closest(".mk-code-block");
      var code = block ? block.querySelector("code") : null;
      if (!code || !navigator.clipboard) return;
      navigator.clipboard.writeText(code.textContent || "").then(function () {
        var old = btn.textContent;
        btn.textContent = "Copied";
        setTimeout(function () { btn.textContent = old; }, 1200);
      });
    });
  });

  document.querySelectorAll("[data-svg-canvas]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var frame = btn.closest(".mk-svg-frame");
      if (!frame) return;
      var mode = btn.getAttribute("data-svg-canvas");
      frame.setAttribute("data-canvas-pinned", "true");
      applySvgFrameMode(frame, mode);
    });
  });
  syncPairedSvgFrames();

  var searchInput = document.getElementById("mk-global-search");
  var searchBox = document.getElementById("mk-search-results");
  if (searchInput && searchBox && Array.isArray(window.AM_SEARCH_INDEX)) {
    searchInput.addEventListener("input", function () {
      var q = searchInput.value.trim().toLowerCase();
      if (!q) { searchBox.innerHTML = ""; searchBox.setAttribute("data-open", "false"); return; }
      var terms = q.split(/\\s+/);
      var matches = window.AM_SEARCH_INDEX.filter(function (item) {
        var hay = (item.title + " " + item.section + " " + item.keywords).toLowerCase();
        return terms.every(function (t) { return hay.indexOf(t) !== -1; });
      }).slice(0, 14);
      searchBox.innerHTML = matches.length
        ? matches.map(function (m) {
            return '<a href="' + prefix + m.href + '"><strong>' + m.title + '</strong> <span class="muted">(' + m.section + ')</span></a>';
          }).join("")
        : '<div class="muted" style="padding:0.35rem 0.5rem;">No matches</div>';
      searchBox.setAttribute("data-open", "true");
    });
  }

  var apiSearch = document.getElementById("api-search");
  var apiKind = document.getElementById("api-kind");
  var apiCount = document.getElementById("api-count");
  var apiCards = Array.prototype.slice.call(document.querySelectorAll(".mk-api-card"));
  if (apiCards.length) {
    function applyApiFilter() {
      var q = ((apiSearch && apiSearch.value) || "").trim().toLowerCase();
      var k = apiKind ? apiKind.value : "";
      var shown = 0;
      apiCards.forEach(function (card) {
        var ok = (!q || (card.getAttribute("data-search") || "").indexOf(q) !== -1)
          && (!k || card.getAttribute("data-kind") === k);
        card.style.display = ok ? "" : "none";
        if (ok) shown += 1;
      });
      if (apiCount) apiCount.textContent = shown + " / " + apiCards.length + " shown";
    }
    if (apiSearch) apiSearch.addEventListener("input", applyApiFilter);
    if (apiKind) apiKind.addEventListener("change", applyApiFilter);
  }
})();
`;

const STANDALONE_SVG_IMG_RE = /<p><img src="([^"]+\.svg)" alt="([^"]*)"><\/p>/g;

function upgradePairedSvgFigures(bodyHtml, pageRelPath) {
  const pageDir = posix.dirname(pageRelPath);
  return bodyHtml.replace(STANDALONE_SVG_IMG_RE, (full, srcHref, altText) => {
    if (/^(?:https?:|data:|\/\/)/i.test(srcHref)) return full;
    const resolved = posix.normalize(posix.join(pageDir, srcHref));
    if (resolved.startsWith("..") || !resolved.endsWith(".svg")) return full;
    const darkResolved = `${resolved.slice(0, -4)}_dark.svg`;
    const darkDiskPath = join(docsRoot, ...darkResolved.split("/"));
    if (!existsSync(darkDiskPath)) return full;
    const darkHref = `${srcHref.slice(0, -4)}_dark.svg`;
    const paperName = posix.basename(srcHref);
    const darkName = posix.basename(darkHref);
    return (
      `<div class="mk-svg-frame" data-canvas="dark" data-svg-ink="color"` +
      ` data-paper-src="${srcHref}" data-paper-name="${escapeHtml(paperName)}"` +
      ` data-dark-src="${darkHref}" data-dark-name="${escapeHtml(darkName)}">` +
      `<div class="mk-svg-bar">` +
      `<span>${escapeHtml(darkName)}</span>` +
      `<div>` +
      `<button type="button" data-svg-canvas="paper">Paper</button> ` +
      `<button type="button" data-svg-canvas="dark" data-active="true">Dark</button> ` +
      `<a href="${darkHref}" target="_blank">Open SVG</a>` +
      `</div></div>` +
      `<div class="mk-svg-canvas"><img src="${darkHref}" alt="${altText}"></div>` +
      `</div>`
    );
  });
}

function renderPage({ title, version, pageRelPath, activeSection, bodyHtml, toc, mainDocsUrl = "", channel = "stable" }) {
  const upgradedBodyHtml = upgradePairedSvgFigures(bodyHtml, pageRelPath);
  const prefix = relativePrefix(pageRelPath);
  const isPrerelease = channel === "prerelease";
  const topItems = [
    ["home", "Home", `${prefix}index.html`],
    ["guides", "Guides", `${prefix}guides/install.html`],
    ["api", "API & MCP", `${prefix}api/index.html`],
    ["mcp", "Transport", `${prefix}mcp/index.html`],
  ];
  let topnavHtml = topItems
    .map(([key, label, href]) => `<a href="${escapeHtml(href)}"${key === activeSection ? ' data-active="true"' : ""}>${escapeHtml(label)}</a>`)
    .join("");
  if (mainDocsUrl && mainDocsUrl.trim()) {
    const portalHref = resolvePortalHref(mainDocsUrl, pageRelPath);
    topnavHtml += `<a class="mk-portal-link" data-external-portal="true" href="${escapeHtml(portalHref)}">Altium Monkey Docs &#8599;</a>`;
  }

  const sidebarParts = [
    '<div class="mk-drawer-head"><span class="eyebrow" style="margin:0;">Navigation</span><button type="button" class="mk-drawer-close" id="mk-drawer-close" aria-label="Close navigation">&times;</button></div>',
    `<nav class="mk-drawer-topnav" aria-label="Sections">${topnavHtml}</nav>`,
    '<div class="mk-search-box"><input type="search" id="mk-global-search" placeholder="Search docs, tools, fields..." aria-label="Search documentation"><div class="mk-search-results" id="mk-search-results"></div></div>',
  ];
  for (const section of SIDEBAR) {
    sidebarParts.push(`<h3>${escapeHtml(section.heading)}</h3>`);
    sidebarParts.push(
      `<ul>${section.links
        .map((link) => {
          const active = link.href === pageRelPath ? ' data-active="true"' : "";
          return `<li><a href="${escapeHtml(prefix + link.href)}"${active}>${escapeHtml(link.label)}</a></li>`;
        })
        .join("")}</ul>`
    );
  }

  const noTocAttr = toc.length === 0 ? ' data-no-toc="true"' : "";
  const autoTocMarker = "<!-- AUTO_TOC -->";
  const hasAutoTocMarker = upgradedBodyHtml.includes(autoTocMarker);
  const h2Items = toc.filter((item) => item.level === 2);
  const numberedH2Count = h2Items.filter((item) => /^\d+\.\s+/.test(item.title)).length;
  let articleBodyHtml = upgradedBodyHtml;
  if (h2Items.length > 0 && (hasAutoTocMarker || numberedH2Count >= 4)) {
    const articleTocItems = h2Items
      .map((item) => `<li><a href="#${escapeHtml(item.slug)}">${escapeHtml(item.title)}</a></li>`)
      .join("");
    const articleTocBlock = `<nav class="mk-article-toc" aria-label="Contents"><div class="mk-article-toc-title">Contents</div><ul>${articleTocItems}</ul></nav>\n`;
    if (hasAutoTocMarker) {
      articleBodyHtml = upgradedBodyHtml.replace(autoTocMarker, articleTocBlock);
    } else {
      const h2Match = /<h2\b/.exec(upgradedBodyHtml);
      if (h2Match) {
        articleBodyHtml =
          upgradedBodyHtml.slice(0, h2Match.index) +
          articleTocBlock +
          upgradedBodyHtml.slice(h2Match.index);
      }
    }
  } else if (hasAutoTocMarker) {
    articleBodyHtml = upgradedBodyHtml.replace(autoTocMarker, "");
  }
  const tocItems = toc
    .map((item) => `<li data-level="${item.level}"><a href="#${escapeHtml(item.slug)}">${escapeHtml(item.title)}</a></li>`)
    .join("");
  const tocHtml = toc.length > 0 ? `<aside class="mk-toc"><h4>On This Page</h4><ul>${tocItems}</ul></aside>` : "";
  const inlineTocHtml = toc.length > 0
    ? `<details class="mk-inline-toc"><summary>On This Page (${toc.length})</summary><ul>${tocItems}</ul></details>`
    : "";

  const versionBadge = isPrerelease ? `v${escapeHtml(version)} &middot; pre-release` : `v${escapeHtml(version)}`;
  const versionPillAttr = ` class="mk-version-pill" data-channel="${isPrerelease ? "prerelease" : "stable"}"`;
  const robotsMeta = isPrerelease ? '<meta name="robots" content="noindex, nofollow">' : "";
  const prereleaseBanner = isPrerelease
    ? [
        '<div class="mk-prerelease-banner" role="status" aria-label="Pre-release documentation notice">',
        '  <div class="mk-prerelease-banner-inner">',
        '    <span class="mk-badge" data-kind="warning">Pre-release</span>',
        `    <span><strong>Pre-release (<code>v${escapeHtml(version)}</code>)</strong> &mdash; Work-in-progress Agent Monkey documentation built from <code>main</code>. Features documented here may change before the next stable release.</span>`,
        "  </div>",
        "</div>",
      ].join("\n")
    : "";
  const hasMath = upgradedBodyHtml.includes('class="mk-math-');
  const katexHead = hasMath
    ? '<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css">'
    : "";
  const katexScripts = hasMath
    ? [
        '<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js"></script>',
        '<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/contrib/auto-render.min.js" onload="document.querySelectorAll(\'.mk-math-inline, .mk-math-block\').forEach(function(el){renderMathInElement(el,{delimiters:[{left:\'$$\',right:\'$$\',display:true},{left:\'$\',right:\'$\',display:false}],throwOnError:false});});"></script>',
      ]
    : [];
  const footerHtml = `<footer class="mk-page-footer"><span>agent-monkey ${versionBadge}</span><span class="mk-page-footer-sep">&middot;</span><span>Contract-generated Monkey Kit documentation</span></footer>`;

  return [
    "<!DOCTYPE html>",
    '<html lang="en" data-theme="amber" data-font="stroke">',
    "<head>",
    '<meta charset="utf-8">',
    '<meta name="viewport" content="width=device-width, initial-scale=1">',
    ...(robotsMeta ? [robotsMeta] : []),
    `<title>${escapeHtml(title)} — agent-monkey</title>`,
    `<link rel="stylesheet" href="${escapeHtml(prefix)}assets/altium-monkey-docs.css">`,
    ...(katexHead ? [katexHead] : []),
    "<script>(function(){try{var t=localStorage.getItem('am-docs-theme');if(t==='light'||t==='amber')document.documentElement.setAttribute('data-theme',t);var f=localStorage.getItem('am-docs-font');if(f==='stroke'||f==='stroke-sans'||f==='stroke-serif')document.documentElement.setAttribute('data-font',f);if(localStorage.getItem('am-docs-sidebar')==='collapsed')document.documentElement.setAttribute('data-sidebar-collapsed','true');}catch(e){}})();</script>",
    "</head>",
    `<body data-root-prefix="${escapeHtml(prefix)}">`,
    '<header class="mk-topbar">',
    '  <div class="mk-topbar-left">',
    '    <button type="button" class="mk-nav-toggle" id="mk-sidebar-toggle" aria-controls="mk-sidebar" aria-expanded="false" title="Toggle navigation sidebar">&#9776; Nav</button>',
    `    <a class="mk-brand" href="${escapeHtml(prefix)}index.html">${MINI_MONKEY_SVG}<span>agent monkey</span> <small${versionPillAttr}>${versionBadge}</small></a>`,
    "  </div>",
    `  <nav class="mk-topnav" aria-label="Primary">${topnavHtml}</nav>`,
    '  <div class="mk-controls">',
    '    <div class="mk-pill-group" role="group" aria-label="Color theme">',
    '      <button type="button" data-set-theme="amber" title="Amber phosphor dark theme">Amber</button>',
    '      <button type="button" data-set-theme="light" title="Light engineering paper theme">Light</button>',
    "    </div>",
    '    <div class="mk-pill-group" role="group" aria-label="Font family">',
    '      <button type="button" data-set-font="stroke" title="Altium Stroke Default">Stroke</button>',
    '      <button type="button" data-set-font="stroke-sans" title="Altium Stroke Sans">Sans</button>',
    '      <button type="button" data-set-font="stroke-serif" title="Altium Stroke Serif">Serif</button>',
    "    </div>",
    "  </div>",
    "</header>",
    ...(prereleaseBanner ? [prereleaseBanner] : []),
    '<div class="mk-backdrop" id="mk-backdrop" hidden></div>',
    `<div class="mk-shell"${noTocAttr}>`,
    `  <aside class="mk-sidebar" id="mk-sidebar" aria-label="Documentation navigation">${sidebarParts.join("")}</aside>`,
    `  <main class="mk-document">${inlineTocHtml}${articleBodyHtml}${footerHtml}</main>`,
    `  ${tocHtml}`,
    "</div>",
    `<script src="${escapeHtml(prefix)}assets/search-index.js"></script>`,
    `<script src="${escapeHtml(prefix)}assets/docs-site.js"></script>`,
    `<script src="${escapeHtml(prefix)}assets/mk-media-viewer.js"></script>`,
    ...katexScripts,
    "</body>",
    "</html>",
    "",
  ].join("\n");
}

function copyDirectory(src, dst) {
  mkdirSync(dst, { recursive: true });
  for (const entry of readdirSync(src, { withFileTypes: true })) {
    const srcPath = join(src, entry.name);
    const dstPath = join(dst, entry.name);
    if (entry.isDirectory()) copyDirectory(srcPath, dstPath);
    else if (!entry.name.endsWith(".md")) copyFileSync(srcPath, dstPath);
  }
}

function buildLlmsTxt(version, port, mcpOps) {
  const baseUrl = `http://127.0.0.1:${port}`;
  const byGroup = new Map();
  for (const op of mcpOps) {
    const group = groupForTool(op.name);
    if (!byGroup.has(group.id)) byGroup.set(group.id, { group, tools: [] });
    byGroup.get(group.id).tools.push(op.name);
  }

  const toolLines = [];
  for (const group of TOOL_GROUPS) {
    const entry = byGroup.get(group.id);
    if (!entry || entry.tools.length === 0) continue;
    toolLines.push(`- **${group.title}:** ${entry.tools.map((t) => `\`${t}\``).join(", ")}`);
  }

  return [
    `# Agent Monkey for Altium Designer (v${version})`,
    "",
    `> Live loopback MCP and HTTP bridge running inside Altium Designer (default \`${baseUrl}/mcp\`).`,
    "",
    "## First-Principles Design Reviews & Python Offline Tools",
    "- Call live Altium MCP tools (`get_session`, `list_projects`, `get_project_summary`, `get_bom`, `get_netlist`, `query_objects`, `review_live_design`, `compare_sch_pcb`, `run_drc`, `capture_view`, `get_agent_guide`) first instead of reading raw project files or CSV exports on disk.",
    "- Look well beyond Altium ERC: pull the live compilation report (`review_live_design`), full netlist (`get_netlist`), BOM (`get_bom`), and object data (`query_objects`), then check the circuit from first principles (power rails, decoupling, pinouts, pull-ups, protection, voltage/current ratings, interfaces, and schematic-to-PCB match).",
    "- **Public `altium-monkey` Python library (PyPI):** For anything not supported by the live MCP/API tools—as well as offline batch analysis, custom BOM/cost rollups, special file operations, and custom schematic/PCB renders—use `altium-monkey` via `uv run --with altium-monkey python ...` (or `pip install altium-monkey`). Never write Altium `.pas` (DelphiScript) scripts if it can be avoided. Read saved files freely, but never overwrite a document on disk while Altium has it open.",
    "- **Optional companion CLI `x3` (check `get_session.companion_tools.x3`):** When available, run `x3 drc <board.PcbDoc> --velocity-source field-solver --rules ... --json` for fast headless batch DRC, `x3 timing <board.PcbDoc> --json` for net/diff-pair timing and skew, and `x3 impedance <board.PcbDoc> --json` (board profile audits) or `--net NET | --diff-pair PAIR | --point X,Y --layer L [--sweep-freq ...] [--svg out.svg] --json` (routed-trace Z0(s)/antipad-void slicing and routed-trace parasitic C in pF). For Multi-Board systems (`.PrjMbd`/`.MbaDoc`), prefer headless `x3 inspect projects`, `x3 compile <project.PrjMbd>`, `x3 inspect system-nets <project.PrjMbd> --json`, and `x3 inspect mba <file.MbaDoc|project.PrjMbd> --json` before opening heavy projects or assemblies in Altium. `evaluate_impedance`, `run_drc`, and `get_multiboard_system` run in-process on live Altium memory, whereas `x3` reads saved files on disk — use live tools for unsaved edits (or save first), and never run `--back-annotate-vias` onto an open `.PcbDoc`. When absent, download optionally from https://github.com/wavenumber-eng/altium_monkey/releases.",
    "",
    "## Live Editing (Unified Object API)",
    "- Use `query_objects`, `create_objects`, `update_objects`, and `delete_objects` across open `.SchDoc`, `.PcbDoc`, `.SchLib`, `.PcbLib`, and `.MbaDoc` (`.MbsDoc` is read-only). Every call validates up front, supports `dry_run: true`, requires exact `expect` checks on `update_objects`, and groups object edits into a single `Ctrl+Z` Undo step without auto-saving.",
    "- **In-place PCB component edits:** Update or delete child `pad`, `track`, `arc`, `text`, `fill`, `region`, and `body_3d` (including `location` and embedded `step_file` replacement) directly on placed board components, or add new children via `create_objects` (`parent: \"<component_id>\"`). Creating component children takes **component-relative** coordinates; `query_objects` and `update_objects` use **board** coordinates from the user origin.",
    "- **In-place schematic & library edits:** Edit placed schematic components (`locked`, `pins_moveable`, `component_kind`, `display_mode`, `part`), child `pin`s (including IEEE symbols), child body graphics, `footprint_link`s, and `text_frame`s directly, or synthesize whole parts on-sheet/in-library in one `@ref`-linked call. Locked objects can be unlocked in the same `update_objects` batch (`set: { locked: false }`).",
    "- **Controlled impedance & Simbeor 2D field solver:** Inspect full stackup/dielectric/roughness/profile data with `get_layer_stack`, run read-only live Simbeor calculations via `evaluate_impedance` (`forward`, `reverse_width`, `reverse_gap`, `stackup_overrides` for fab solder-mask/Dk corners, standalone `custom_stackup`, multi-layer/split-plane `batch_sweeps` up to 64 cross-sections for routed trace Z(x) & true delay/skew profiling, and `.sls` export), and edit stackups, profiles, via spans, or render PNG cross-section diagrams with `manage_layer_stack`.",
    "- **Headless Schematic-to-PCB ECO & component linking:** Save newly created `.PrjPcb`/`.SchDoc`/`.PcbDoc` documents with `save_documents` before calling `update_pcb` (unsaved new files return `409 unsaved_document`). Preview changes with `update_pcb(dry_run: true)` first (rooms default off via `include_rooms: false`, and `auto_link_by_designator: true` is disallowed with `dry_run: true`), then apply with `update_pcb(dry_run: false)` (Altium Designer 25+; AD 24.10 returns `501 unsupported_altium_version`). If `compare_sch_pcb` reports `unlinked_on_pcb`, run `link_components` (works across AD 24.10–26.12 in one `Ctrl+Z` Undo step) before ECO so existing board parts update in place.",
    "- **After editing:** Call `repour_polygons` after PCB copper edits before `run_drc`; note that `manage_design_rules`, `manage_drc_options`, `manage_layer_stack`, `sync_cloud_components`, `manage_vcs`, `manage_activebom`, union renames, and auto-enabling mechanical layers sit outside Altium's Undo stack.",
    "",
    "## Clickable Live Links (Agent Terminal)",
    "When writing findings in Agent Terminal, these items automatically become clickable links that jump straight into Altium Designer:",
    "- **Component designators:** `R2`, `U14`, `C5`, `U1A`, `TP5`, `FB1` (zooms to the component).",
    "- **Component + pin / pad:** `U14.12`, `U14.RESET`, `J3-4` (zooms straight to that schematic pin or PCB pad).",
    "- **Altium documents:** `Power.SchDoc`, `MainBoard.PcbDoc`, `Parts.SchLib`, `Parts.PcbLib`, `System.MbsDoc`, `Fab.OutJob`, `Board.BomDoc` (opens or focuses the tab).",
    "- **Altium projects:** `MainBoard.PrjPcb`, `System.PrjMbd` (focuses that open project).",
    `- **HTML reports:** \`${baseUrl}/views/...\` or \`.agent_monkey/reports/design-review.html\` (opens inside Altium's embedded WebView tab).`,
    "- **Explicit `altium://` links:**",
    "  - `altium://R2` — zoom to component (prefers schematic, then open PCB).",
    "  - `altium://sch/R2` / `altium://pcb/R2` — force schematic or PCB view.",
    "  - `altium://refs/U1,C1,C2,R4` — frame a whole subcircuit group in one view.",
    "  - `altium://pin/U14/12` — zoom straight to pin or pad `12` of `U14`.",
    "  - `altium://net/SPI1_SCK` — highlight all objects on a net.",
    "  - `altium://doc/Power.SchDoc` — open or focus a document.",
    "  - `altium://project/MainBoard.PrjPcb` — focus an open project.",
    "  - `altium://symbol/Parts.SchLib/STM32H7` — open a symbol in `.SchLib`.",
    "  - `altium://footprint/Parts.PcbLib/QFN-48` — open a footprint in `.PcbLib`.",
    "",
    "## Interactive HTML Reports & WebView UI",
    "- Prefer `open_report` (`design_review`, `multiboard_system`, or `custom`) or `open_webview` (any inline HTML or local `.html` file) for interactive reviews, BOM tables, diffs, and visual summaries.",
    "- Custom WebView HTML should reuse Agent Monkey's Monkey Kit doc theme and Altium Stroke fonts by linking `/docs/assets/altium-monkey-theme.css` and `/docs/assets/fonts/altium-monkey-stroke-fonts.css` and styling with `var(--mk-bg)`, `var(--mk-panel)`, `var(--mk-text)`, `var(--mk-accent)`, and `var(--mk-border)` (`data-theme=\"amber\"` or `\"light\"`) instead of hardcoding custom colors. For interactive PCB/SI SVG trace maps, include the full `board_outline`, component outlines/designators, copper plane/moat boundaries, scale bar, mouse-wheel zoom + drag pan + `Fit` controls, and toggleable impedance/plane/label overlays.",
    "- Every WebView page gets `window.agentMonkey.probe(req)` (`show_objects`, `show_designator`, `show_designators`, `show_pin`, `show_net`, `show_violation`, `show_library_item`, `focus_project`, `open_document`) and `window.agentMonkey.submit(payload, eventName)` (read back via `get_webview_responses`).",
    "- Use `post_message` for compact status cards with clickable **Open Report** or **Show in Altium** buttons in the Agent Monkey panel's **Messages** tab.",
    "",
    "## Safety & Performance",
    "- **3D multi-board assemblies (`.MbaDoc`):** Never auto-open closed `.MbaDoc` files (Agent Monkey returns `409 mba_not_open` and `open_project` runs a fast off-UI ZIP check emitting `warnings[]` for heavy/uncached `.MbaDoc` archives) — rebuilding uncached 3D STEP geometry blocks Altium's UI. Prefer headless `x3 compile <project.PrjMbd>` and `x3 inspect system-nets|mba` on saved files, or `get_multiboard_system` for live `.MbsDoc` review; only use `manage_multiboard_assembly` on an already-open `.MbaDoc` when 3D mechanical actions are explicitly needed.",
    "- **Integrated libraries (`.IntLib`):** Never open directly (Altium shows a modal prompt); use `resolve_component_source` or `open_component_source`.",
    "- **Safe edits:** Always read current values with `query_objects` first, use `dry_run: true` before big batches, and never silently save Altium documents unless asked.",
    "",
    "## MCP Tool Groups",
    ...toolLines,
    "",
    "## Docs & Guides",
    `- [Install & Client Setup](${baseUrl}/docs/guides/install.html): Prebuilt release zip install, \`-FromSource\` git clone install, compatibility matrix, and MCP client setup.`,
    `- [Building from Source & Toolchains](${baseUrl}/docs/guides/building.html): Prerequisites matrix (.NET 10 SDK, .NET 8 Runtime, Node 20+, MSVC NativeAOT), build/test/packaging/release commands, and troubleshooting.`,
    `- [Agent Tips & Tricks](${baseUrl}/docs/guides/agent-tips.html): Area-by-area Altium workflows and gotchas (also via \`get_agent_guide\`).`,
    `- [Unified Object Model](${baseUrl}/docs/guides/object-model.html): Flat \`id\`/\`kind\`/\`parent\` model, coordinates, \`expect\`, and Undo rules.`,
    `- [Schematic Authoring](${baseUrl}/docs/guides/schematic-editing.html): Direct synthesis, in-place pin/symbol/lock/\`text_frame\` edits, wiring, and annotation.`,
    `- [PCB Layout, Routing, Stackup & Impedance](${baseUrl}/docs/guides/pcb-editing.html): In-place pad/footprint/3D STEP edits, routing assist, polygons, live Simbeor impedance solving, and stackup authoring.`,
    `- [x3 Companion CLI](${baseUrl}/docs/guides/x3-cli.html): Standalone Windows x64 native Rust CLI (\`x3.exe\` + \`geometer.exe\`) for \`x3 impedance\`, headless Multi-Board \`x3 inspect mba\`, \`x3 timing\`, \`x3 drc\`, 3D STEP/GLB, ODB++, Gerber/IPC-2581, toon SVGs, and \`x3 vdoc\`.`,
    `- [Impedance Field Solver Deep Dive](${baseUrl}/docs/guides/impedance-solver.html): Mathematical formulation, cut-cell discretization, complementary-energy capacitance lower bound, loss/dispersion physics, validation tables, and academic references behind the offline \`x3 impedance\` 2D quasi-TEM solver.`,
    `- [Library Authoring](${baseUrl}/docs/guides/library-authoring.html): \`.SchLib\`, \`.PcbLib\`, STEP models, and component source lookup.`,
    `- [Altium 365 & Cloud Workspace](${baseUrl}/docs/guides/a365.html): Non-modal cloud search, item/where-used inspection, local \`.SchLib\`/\`.PcbLib\` download, cloud placement, revision sync & component creation, workspace browser, managed projects & admin, Cloud/Git/SVN VCS inspection & writes, A365 tasks, lifecycles and tags, releases, ActiveBOM health, and review comments.`,
    `- [Rules, Classes, DRC & Variants](${baseUrl}/docs/guides/verification-and-project.html): PCB rule authoring, classes, DRC options, and variants.`,
    `- [Programmatic OutJobs](${baseUrl}/docs/guides/outjobs.html): Non-modal Gerber, drill, BOM, pick-and-place, STEP, and PDF runs.`,
    `- [Agent Terminal](${baseUrl}/docs/guides/agent-terminal.html): Embedded terminal tabs, auto-reconnect/reattach, Pop Out windows, and clickable links.`,
    `- [Visual Capture & WebView Reports](${baseUrl}/docs/guides/visual-capture.html): Screenshots, Monkey Kit reports, and interactive forms.`,
    `- [Multi-Board Systems](${baseUrl}/docs/guides/multiboard.html): \`.PrjMbd\`, \`.MbsDoc\`, cross-board net refactoring, and \`.MbaDoc\` safety.`,
    `- [Co-Design Recipes](${baseUrl}/docs/guides/recipes.html): Copy-paste JSON/MCP payloads for common live workflows.`,
    `- [API & MCP Reference](${baseUrl}/docs/api/index.html): Complete MCP tool and HTTP endpoint schemas.`,
    "",
  ].join("\n");
}

function buildSite(outDir, { mainDocsUrl = "", channel = "stable" } = {}) {
  const identity = JSON.parse(readFileSync(join(extRoot, "identity.json"), "utf8"));
  const openapi = JSON.parse(readFileSync(join(extRoot, "contracts/generated/openapi/openapi.json"), "utf8"));
  const toolsDoc = JSON.parse(readFileSync(join(extRoot, "src/AgentMonkey.Core/Generated/tools.json"), "utf8"));

  const port = identity.port || 8770;
  const ops = collectOperations(openapi, toolsDoc);
  const apiRendered = renderApiPage(ops, port);
  const mcpRendered = renderMcpPage(readFileSync(join(docsRoot, "guides/mcp.md"), "utf8"), ops);
  const installRendered = renderMarkdown(readFileSync(join(docsRoot, "guides/install.md"), "utf8"), "guides/install.html");
  const buildingRendered = renderMarkdown(readFileSync(join(docsRoot, "guides/building.md"), "utf8"), "guides/building.html");
  const terminalRendered = renderMarkdown(readFileSync(join(docsRoot, "guides/agent-terminal.md"), "utf8"), "guides/agent-terminal.html");
  const modelRendered = renderMarkdown(readFileSync(join(docsRoot, "guides/object-model.md"), "utf8"), "guides/object-model.html");
  const archRendered = renderMarkdown(readFileSync(join(docsRoot, "guides/api-architecture.md"), "utf8"), "guides/api-architecture.html");
  const libRendered = renderMarkdown(readFileSync(join(docsRoot, "guides/library-authoring.md"), "utf8"), "guides/library-authoring.html");
  const a365Rendered = renderMarkdown(readFileSync(join(docsRoot, "guides/a365.md"), "utf8"), "guides/a365.html");
  const schRendered = renderMarkdown(readFileSync(join(docsRoot, "guides/schematic-editing.md"), "utf8"), "guides/schematic-editing.html");
  const pcbEditRendered = renderMarkdown(readFileSync(join(docsRoot, "guides/pcb-editing.md"), "utf8"), "guides/pcb-editing.html");
  const x3CliRendered = renderMarkdown(readFileSync(join(docsRoot, "guides/x3-cli.md"), "utf8"), "guides/x3-cli.html");
  const solverRendered = renderMarkdown(readFileSync(join(docsRoot, "guides/impedance-solver.md"), "utf8"), "guides/impedance-solver.html");
  const verifyRendered = renderMarkdown(readFileSync(join(docsRoot, "guides/verification-and-project.md"), "utf8"), "guides/verification-and-project.html");
  const outjobsRendered = renderMarkdown(readFileSync(join(docsRoot, "guides/outjobs.md"), "utf8"), "guides/outjobs.html");
  const visualRendered = renderMarkdown(readFileSync(join(docsRoot, "guides/visual-capture.md"), "utf8"), "guides/visual-capture.html");
  const mbRendered = renderMarkdown(readFileSync(join(docsRoot, "guides/multiboard.md"), "utf8"), "guides/multiboard.html");
  const recipesRendered = renderMarkdown(readFileSync(join(docsRoot, "guides/recipes.md"), "utf8"), "guides/recipes.html");
  const tipsRendered = renderMarkdown(readFileSync(join(docsRoot, "guides/agent-tips.md"), "utf8"), "guides/agent-tips.html");
  const homeRendered = renderHomePage(identity, apiRendered.mcpOps.length);

  const pages = [
    { rel: "index.html", title: "Home", section: "home", ...homeRendered },
    { rel: "guides/install.html", title: "Install & Client Setup", section: "guides", ...installRendered },
    { rel: "guides/building.html", title: "Building from Source & Toolchains", section: "guides", ...buildingRendered },
    { rel: "guides/agent-terminal.html", title: "Agent Terminal", section: "guides", ...terminalRendered },
    { rel: "guides/object-model.html", title: "Unified Object Model & Safety", section: "guides", ...modelRendered },
    { rel: "guides/api-architecture.html", title: "Co-Design API Architecture", section: "guides", ...archRendered },
    { rel: "guides/library-authoring.html", title: "Library Authoring", section: "guides", ...libRendered },
    { rel: "guides/a365.html", title: "Altium 365 & Cloud Workspace", section: "guides", ...a365Rendered },
    { rel: "guides/schematic-editing.html", title: "Schematic Authoring", section: "guides", ...schRendered },
    { rel: "guides/pcb-editing.html", title: "PCB Layout, Stackup & Impedance", section: "guides", ...pcbEditRendered },
    { rel: "guides/x3-cli.html", title: "x3 Companion CLI", section: "guides", ...x3CliRendered },
    { rel: "guides/impedance-solver.html", title: "Impedance Field Solver Deep Dive", section: "guides", ...solverRendered },
    { rel: "guides/verification-and-project.html", title: "Rules, DRC & Project Variants", section: "guides", ...verifyRendered },
    { rel: "guides/outjobs.html", title: "Programmatic OutJobs", section: "guides", ...outjobsRendered },
    { rel: "guides/visual-capture.html", title: "Visual Capture & Reports", section: "guides", ...visualRendered },
    { rel: "guides/multiboard.html", title: "Multi-Board Design", section: "guides", ...mbRendered },
    { rel: "guides/recipes.html", title: "Co-Design Recipes", section: "guides", ...recipesRendered },
    { rel: "guides/agent-tips.html", title: "Agent Tips & Tricks", section: "guides", ...tipsRendered },
    { rel: "api/index.html", title: "API & MCP Tool Reference", section: "api", html: apiRendered.html, toc: apiRendered.toc },
    { rel: "mcp/index.html", title: "MCP & HTTP Transport", section: "mcp", ...mcpRendered },
  ];

  rmSync(outDir, { recursive: true, force: true });
  mkdirSync(outDir, { recursive: true });
  copyDirectory(join(docsRoot, "assets"), join(outDir, "assets"));

  const searchRecords = [];
  for (const page of pages) {
    const full = join(outDir, ...page.rel.split("/"));
    mkdirSync(dirname(full), { recursive: true });
    writeFileSync(
      full,
      renderPage({
        title: page.title,
        version: identity.version,
        pageRelPath: page.rel,
        activeSection: page.section,
        bodyHtml: page.html,
        toc: page.toc,
        mainDocsUrl,
        channel,
      }),
      "utf8"
    );
    searchRecords.push({
      title: page.title,
      section: page.section,
      href: page.rel,
      keywords: page.toc.map((t) => t.title).join(" "),
    });
  }
  for (const op of apiRendered.mcpOps) {
    searchRecords.push({
      title: op.name,
      section: "MCP tool",
      href: `api/index.html#tool-${op.name}`,
      keywords: `${op.effect} ${op.description}`,
    });
  }

  writeFileSync(join(outDir, "assets/search-index.js"), `window.AM_SEARCH_INDEX = ${JSON.stringify(searchRecords)};\n`, "utf8");
  writeFileSync(join(outDir, "assets/docs-site.js"), SITE_JS, "utf8");
  writeFileSync(join(outDir, "llms.txt"), buildLlmsTxt(identity.version, identity.port || 8770, apiRendered.mcpOps), "utf8");

  return { pages, mcpTools: apiRendered.mcpOps.map((op) => op.name) };
}

// ---------------------------------------------------------------------------
// Verification (--check): coverage, links/anchors, assets, self-containment
// ---------------------------------------------------------------------------

function walkFiles(dir) {
  const results = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) results.push(...walkFiles(full));
    else results.push(full);
  }
  return results;
}

function checkSite(outDir, mcpTools) {
  const errors = [];

  // 1. Every MCP tool in tools.json must have a rendered tool card in api/index.html
  const apiHtml = readFileSync(join(outDir, "api/index.html"), "utf8");
  for (const name of mcpTools) {
    if (!apiHtml.includes(`id="tool-${name}"`)) {
      errors.push(`api/index.html is missing tool card for MCP tool '${name}'`);
    }
  }

  // 1b. Every MCP tool must belong to a named TOOL_GROUPS entry and appear in llms.txt
  const llmsPath = join(outDir, "llms.txt");
  if (!existsSync(llmsPath)) {
    errors.push("llms.txt was not generated in docs output");
  } else {
    const llmsText = readFileSync(llmsPath, "utf8");
    for (const name of mcpTools) {
      if (groupForTool(name).id === "other") {
        errors.push(`MCP tool '${name}' is not assigned to any TOOL_GROUPS entry in docs/scripts/build-docs.mjs`);
      }
      if (!llmsText.includes(`\`${name}\``)) {
        errors.push(`llms.txt is missing MCP tool '${name}'`);
      }
    }
  }

  // 2. Collect every generated HTML page and its anchor IDs
  const htmlFiles = walkFiles(outDir).filter((file) => file.endsWith(".html"));
  const idsByRel = new Map();
  for (const file of htmlFiles) {
    const rel = file.slice(outDir.length + 1).replace(/\\/g, "/");
    const content = readFileSync(file, "utf8");
    const ids = new Set();
    for (const match of content.matchAll(/\bid="([^"]+)"/g)) ids.add(match[1]);
    idsByRel.set(rel, ids);
  }

  // 3. Check all local href / src targets and anchors (skipping opt-in external portal links)
  for (const file of htmlFiles) {
    const rel = file.slice(outDir.length + 1).replace(/\\/g, "/");
    const content = readFileSync(file, "utf8");
    const scrubbed = content.replace(/<a\b[^>]*\bdata-external-portal="true"[^>]*>/gi, "");
    for (const match of scrubbed.matchAll(/\b(?:href|src)="([^"]+)"/g)) {
      const raw = match[1];
      if (/^(?:https?:|mailto:|data:|javascript:)/i.test(raw)) continue;
      const [pathPart, hashPart] = raw.split("#");
      const targetRel = pathPart === "" ? rel : posix.normalize(posix.join(posix.dirname(rel), pathPart));
      const targetFull = join(outDir, ...targetRel.split("/"));
      if (!existsSync(targetFull)) {
        errors.push(`${rel}: broken link '${raw}' (resolved '${targetRel}')`);
      } else if (hashPart && idsByRel.has(targetRel) && !idsByRel.get(targetRel).has(hashPart)) {
        errors.push(`${rel}: broken anchor '${raw}' (id '${hashPart}' not found in '${targetRel}')`);
      }
    }
  }

  // 4. Verify CSS @font-face urls resolve
  for (const cssFile of walkFiles(join(outDir, "assets")).filter((f) => f.endsWith(".css"))) {
    const css = readFileSync(cssFile, "utf8");
    for (const match of css.matchAll(/url\(['"]?([^'")]+)['"]?\)/g)) {
      const target = resolve(dirname(cssFile), match[1]);
      if (!existsSync(target)) {
        errors.push(`${cssFile}: missing font/asset '${match[1]}'`);
      }
    }
  }

  // 5. Self-containment hygiene lint on docs/ sources (no machine/home paths)
  const forbidden = [
    { label: "Windows user profile path", re: /[A-Za-z]:\\Users\\/i },
    { label: "macOS home path", re: /\/Users\/[A-Za-z0-9._-]+\// },
    { label: "Linux home path", re: /\/home\/[A-Za-z0-9._-]+\// },
  ];
  for (const srcFile of walkFiles(docsRoot).filter((f) => /\.(md|css|mjs)$/i.test(f))) {
    if (srcFile === fileURLToPath(import.meta.url)) continue;
    const text = readFileSync(srcFile, "utf8");
    const rel = srcFile.slice(extRoot.length + 1).replace(/\\/g, "/");
    for (const rule of forbidden) {
      if (rule.re.test(text)) {
        errors.push(`${rel}: contains forbidden ${rule.label}`);
      }
    }
  }

  // 5b. Verify scoped KaTeX math rendering and hidden sync markers
  const solverPath = join(outDir, "guides/impedance-solver.html");
  if (!existsSync(solverPath)) {
    errors.push("guides/impedance-solver.html was not generated");
  } else {
    const solverHtml = readFileSync(solverPath, "utf8");
    if (!solverHtml.includes("katex@0.16.11/dist/katex.min.css")) {
      errors.push("guides/impedance-solver.html is missing conditional KaTeX stylesheet");
    }
    if (!solverHtml.includes("querySelectorAll('.mk-math-inline, .mk-math-block')")) {
      errors.push("guides/impedance-solver.html must scope renderMathInElement to .mk-math-inline, .mk-math-block");
    }
    if (solverHtml.includes('$<span class="mk-math-inline">')) {
      errors.push("guides/impedance-solver.html has broken display math inside list items");
    }
    if (solverHtml.includes("BEGIN:SOLVER_DEEP_DIVE") || solverHtml.includes("END:SOLVER_DEEP_DIVE")) {
      errors.push("guides/impedance-solver.html leaked HTML sync comment markers");
    }
    if (solverHtml.includes("[!NOTE]") || solverHtml.includes("[!IMPORTANT]") || solverHtml.includes("[!TIP]")) {
      errors.push("guides/impedance-solver.html has unrendered GitHub callout markers");
    }
    const citeMatches = solverHtml.match(/<sup class="mk-cite">/g) ?? [];
    if (citeMatches.length === 0) {
      errors.push("guides/impedance-solver.html is missing rendered <sup class=\"mk-cite\"> citations");
    }
    if (/<a href="#ref-\d+">\[/.test(solverHtml)) {
      errors.push("guides/impedance-solver.html has broken <a href=\"#ref-...\">[ citation link pattern");
    }
  }
  const x3CliPath = join(outDir, "guides/x3-cli.html");
  if (!existsSync(x3CliPath)) {
    errors.push("guides/x3-cli.html was not generated");
  } else {
    const x3CliHtml = readFileSync(x3CliPath, "utf8");
    const svgFrameMatches = x3CliHtml.match(/class="mk-svg-frame"/g) ?? [];
    if (svgFrameMatches.length < 3) {
      errors.push(`guides/x3-cli.html expected at least 3 paired .mk-svg-frame figures, found ${svgFrameMatches.length}`);
    }
  }
  const installHtml = readFileSync(join(outDir, "guides/install.html"), "utf8");
  if (installHtml.includes("katex@")) {
    errors.push("non-math page guides/install.html must not emit KaTeX CDN tags");
  }

  if (errors.length > 0) {
    for (const err of errors) console.error(`ERROR: ${err}`);
    process.exit(1);
  }
}

function serveDir(dir, port) {
  const mime = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".woff2": "font/woff2",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".json": "application/json; charset=utf-8",
  };
  const server = http.createServer((req, res) => {
    const reqPath = (req.url || "/").split("?")[0];
    const rel = reqPath === "/" ? "index.html" : reqPath.replace(/^\/+/, "");
    let filePath = resolve(dir, rel);
    if (!filePath.startsWith(resolve(dir))) {
      res.writeHead(403);
      res.end("Forbidden");
      return;
    }
    if (existsSync(filePath) && statSync(filePath).isDirectory()) {
      filePath = join(filePath, "index.html");
    }
    if (!existsSync(filePath)) {
      res.writeHead(404);
      res.end("Not found");
      return;
    }
    res.writeHead(200, { "Content-Type": mime[extname(filePath).toLowerCase()] ?? "application/octet-stream" });
    res.end(readFileSync(filePath));
  });
  server.listen(port, "127.0.0.1", () => {
    console.log(`Serving Agent Monkey docs at http://127.0.0.1:${port}/`);
  });
}

// ---------------------------------------------------------------------------
// CLI entry point
// ---------------------------------------------------------------------------

const args = process.argv.slice(2);
let outDir = join(extRoot, "artifacts/docs");
let checkOnly = false;
let serve = false;
let port = 8779;
let mainDocsUrl = "";
let channel = "stable";

for (let i = 0; i < args.length; i++) {
  if (args[i] === "--out") outDir = resolve(args[++i]);
  else if (args[i] === "--check") checkOnly = true;
  else if (args[i] === "--serve") serve = true;
  else if (args[i] === "--port") port = Number(args[++i]);
  else if (args[i] === "--main-docs-url") {
    const next = args[++i];
    if (!next || next.startsWith("--")) {
      throw new Error("--main-docs-url requires a URL argument.");
    }
    mainDocsUrl = String(next);
  }
  else if (args[i] === "--channel") {
    channel = String(args[++i] ?? "");
    if (channel !== "stable" && channel !== "prerelease") {
      throw new Error(`Unsupported --channel '${channel}'; expected 'stable' or 'prerelease'.`);
    }
  }
  else throw new Error(`Unknown argument: ${args[i]}`);
}

const buildOptions = { mainDocsUrl, channel };

if (checkOnly) {
  const scratch = mkdtempSync(join(tmpdir(), "agent-monkey-docs-check-"));
  try {
    const result = buildSite(scratch, buildOptions);
    checkSite(scratch, result.mcpTools);
    console.log(`PASS: docs built (${result.pages.length} pages, ${result.mcpTools.length} MCP tools verified, links/assets/hygiene clean).`);
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
} else {
  const result = buildSite(outDir, buildOptions);
  checkSite(outDir, result.mcpTools);
  console.log(`Built Agent Monkey docs to ${outDir} (${result.pages.length} pages, ${result.mcpTools.length} MCP tools).`);
  if (serve) serveDir(outDir, port);
}
