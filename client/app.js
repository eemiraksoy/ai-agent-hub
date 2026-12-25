const PROVIDER_META_CHAT = {
  gemini: { label: "Gemini", short: "G", icon: "✦" },
  claude: { label: "Claude", short: "C", icon: "◈" },
  codex: { label: "ChatGPT", short: "GPT", icon: "◉" },
};

const PROVIDER_META_AGENT = {
  gemini: { label: "Gemini Agent", short: "G", icon: "⚡" },
  claude: { label: "Claude Agent", short: "C", icon: "⚡" },
  codex: { label: "Codex Agent", short: "Codex", icon: "⚡" },
};

const EFFORT_LABELS = {
  low: "🧠 Düşük (Hızlı)",
  medium: "🧠 Orta (Dengeli)",
  high: "🧠 Yüksek (Derin)",
  xhigh: "🧠 Çok Yüksek (XHigh)",
  max: "🧠 Maksimum (Max)",
  ultra: "🧠 Ultra",
  persistent: "🧠 Kesintisiz",
};

const STRATEGY_LABELS = {
  full: "Tam Geçmiş Aktarımı",
  smart: "Akıllı Bağlam Devri (Özet + Son 3 + Dosyalar)",
  delta_full: "Delta Aktarımı (Sadece Aradaki Fark Mesajları)",
  delta_smart: "Akıllı Delta Aktarımı (Sıkıştırılmış Fark + Son Mesajlar)",
  compacted: "Sıkıştırılmış Bağlam (/compact • Temiz Oturum)",
  native_resume: "Yerel Oturum (--resume • 0 Ek Geçmiş Tokenı)",
};

function getProviderMeta(provider, mode = "chat") {
  const table = mode === "agent" ? PROVIDER_META_AGENT : PROVIDER_META_CHAT;
  return table[provider] || { label: provider || "AI", short: provider || "AI", icon: "✦" };
}

const state = {
  sidebarView: "chats", // "chats" | "projects"
  threads: [],
  projects: [],
  expandedProjects: new Set(), // Projects start collapsed on app load!
  pendingApprovals: [], // Live interactive approval requests from Codex app-server
  projectsSectionCollapsed: false,
  templates: [],
  editingProjectId: null,
  movingThreadId: null,
  voiceRecognition: null,
  voiceRecorder: null,
  voiceStream: null,
  voiceChunks: [],
  voiceActive: false,
  whisperAvailable: false,
  compactThreshold: Number(localStorage.getItem("aihub_compact_threshold") || 80000),
  notifyEnabled: localStorage.getItem("relay_notify_enabled") !== "0",
  theme: localStorage.getItem("aihub_theme") || "charcoal",
  fontSize: localStorage.getItem("aihub_fontsize") || "md",
  activeThread: null,
  messages: [],
  activeThreadIds: new Set(),
  unreadThreadIds: new Set(JSON.parse(localStorage.getItem("relay_unread_threads") || "[]")),
  selectedProvider: "gemini",
  selectedModel: null,
  selectedEffort: null,
  providerPrefs: {}, // provider -> { model, effort }
  catalogs: {}, // provider -> { default_model, default_effort, models: [...] }
  selectedMode: "chat", // "chat" when in Sohbetler, "agent" when in Projeler
  selectedStrategy: "auto",
  approvalPolicy: localStorage.getItem("relay_approval_policy") || "auto", // "ask" | "auto" | "full"
  selectedProjectPath: null,
  selectedProjectName: null,
  folderPickerIntent: "bind", // "bind" | "new_project"
  providersHealth: [],
  quotas: null,
  activePlugin: "raw", // "raw" | "markitdown" | "docling"
  pendingAttachments: [],
  draftsByThread: {}, // threadKey ("__new__" | threadId) -> { text: string, attachments: [] }
  collapsedMsgIds: new Set(),
  expandedMsgIds: new Set(),
  visibleMessageCount: 15,
  sidebarVisibleRecent: 40,
  _loadingOlderMessages: false,
  _suppressScrollLoadUntil: 0,
  _lastMsgScrollTop: 0,
  _streamRenderTimer: null,
  _streamPendingMsg: null,
  diffOpen: false,
  overviewOpen: localStorage.getItem("relay_overview_open") === "1",
  overviewShowAllUploads: false,
  overviewShowAllSteps: false,
  folderBrowserCurrent: "",
  autopilotMode: false,
  autopilotOrder: JSON.parse(localStorage.getItem("relay_autopilot_order") || '["codex","gemini","claude"]'),
  autopilotQuotaThreshold: Number(localStorage.getItem("relay_autopilot_quota_pct") || 10),
  autopilotQuotaPolicy: localStorage.getItem("relay_autopilot_quota_policy") || "handoff",
  autopilotCrossReview: localStorage.getItem("relay_autopilot_cross_review") !== "0",
  autopilotPlannerProvider: localStorage.getItem("relay_ap_planner_prov") || "auto",
  autopilotPlannerModel: localStorage.getItem("relay_ap_planner_model") || "",
  autopilotPlannerEffort: localStorage.getItem("relay_ap_planner_effort") || "",
  autopilotPlan: null,
  autopilotModalOpen: false,
  autopilotLiveActivity: "",
  autopilotPhaseStartedAt: null,
  _autopilotTickTimer: null,
  autopilotCollapsed: false,
  autopilotPlanning: false,
  multiSendMode: false,
  multiSendProviders: ["gemini", "claude", "codex"],
  scheduleMode: false,
  scheduledTasks: [],
  ws: null,
};

// ------------------------------------------------------------------
// Helpers & Safe Markdown Renderer
// ------------------------------------------------------------------
function persistUnreadThreads() {
  try {
    localStorage.setItem("relay_unread_threads", JSON.stringify([...state.unreadThreadIds]));
  } catch (_e) {}
}

function markThreadUnread(threadId) {
  if (!threadId) return;
  if (!state.unreadThreadIds.has(threadId)) {
    state.unreadThreadIds.add(threadId);
    persistUnreadThreads();
  }
}

function markThreadRead(threadId) {
  if (!threadId) return;
  if (state.unreadThreadIds.delete(threadId)) {
    persistUnreadThreads();
  }
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatTime(ms) {
  if (!ms) return "";
  const d = new Date(ms);
  const now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  return sameDay
    ? d.toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit" })
    : d.toLocaleDateString("tr-TR", { day: "2-digit", month: "short" });
}

function renderLatexExpr(expr, displayMode) {
  const clean = String(expr || "").trim();
  if (!clean) return "";
  if (typeof window !== "undefined" && window.katex && typeof window.katex.renderToString === "function") {
    try {
      const html = window.katex.renderToString(clean, {
        displayMode: Boolean(displayMode),
        throwOnError: false,
        strict: false,
        trust: false,
      });
      return displayMode ? `<div class="math-display-wrap">${html}</div>` : html;
    } catch {
      // Fallback below
    }
  }
  const safe = escapeHtml(clean);
  return displayMode
    ? `<div class="math-display-wrap"><code>${safe}</code></div>`
    : `<code class="inline-code">${safe}</code>`;
}

function _buildLocalFileChipHtml(label, rawPath) {
  const cleanPath = String(rawPath || "")
    .replace(/^&lt;|&gt;$/g, "")
    .replace(/^<|>$/g, "")
    .trim();
  return (
    `<span class="local-file-wrap">` +
    `<a href="#" class="local-file-link" data-revealpath="${cleanPath}" title="Tıklayınca Windows Gezgini'nde dosya konumu açılır">📄 ${label}</a>` +
    `<button class="local-file-open-btn" data-openpath="${cleanPath}" title="Dosyayı doğrudan aç">↗ Aç</button>` +
    `</span>`
  );
}

function renderInlineFormatting(escapedText) {
  let s = escapedText;
  // 1) Local file links with optional angle brackets (<...>):
  //    [label](file:///C:/...), [label](<C:/Users/...>), [label](C:/Users/...), [label](C:\Users\...)
  s = s.replace(
    /\[([^\]]+)\]\((?:&lt;)?((?:file:\/\/\/|[A-Za-z]:[\\/])[^)\n<>]+?)(?:&gt;)?\)/gi,
    (_m, label, filePath) => _buildLocalFileChipHtml(label, filePath)
  );
  // 2) Standard web links (with optional angle brackets)
  s = s.replace(
    /\[([^\]]+)\]\((?:&lt;)?(https?:\/\/[^\s)<>]+?)(?:&gt;)?\)/g,
    '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>'
  );
  s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/~~([^~\n]+)~~/g, "<del>$1</del>");
  s = s.replace(/(^|[^\w\\])\*([^*\n]+)\*(?!\w)/g, "$1<em>$2</em>");
  return s;
}

function isTableSeparatorRow(line) {
  const t = line.trim();
  if (!t.includes("|")) return false;
  const cells = t.replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
  return cells.length >= 2 && cells.every((c) => /^:?-{2,}:?$/.test(c));
}

function splitTableRow(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
}

const SVG_ATTR_MAP = {
  strokeWidth: "stroke-width",
  strokeLinecap: "stroke-linecap",
  strokeLinejoin: "stroke-linejoin",
  strokeDasharray: "stroke-dasharray",
  strokeDashoffset: "stroke-dashoffset",
  strokeOpacity: "stroke-opacity",
  strokeMiterlimit: "stroke-miterlimit",
  fillOpacity: "fill-opacity",
  fillRule: "fill-rule",
  clipRule: "clip-rule",
  clipPath: "clip-path",
  fontSize: "font-size",
  fontWeight: "font-weight",
  fontFamily: "font-family",
  fontStyle: "font-style",
  textAnchor: "text-anchor",
  dominantBaseline: "dominant-baseline",
  alignmentBaseline: "alignment-baseline",
  letterSpacing: "letter-spacing",
  markerEnd: "marker-end",
  markerStart: "marker-start",
  markerMid: "marker-mid",
  stopColor: "stop-color",
  stopOpacity: "stop-opacity",
  className: "class",
};

function _evalSafeSvgExpr(expr, scope) {
  const clean = String(expr || "").trim();
  if (!clean || /\b(window|document|globalThis|Function|eval|fetch|XMLHttpRequest|constructor|__proto__|prototype|import)\b/.test(clean)) {
    return "";
  }
  try {
    const keys = Object.keys(scope);
    const vals = keys.map((k) => scope[k]);
    const fn = new Function(...keys, `"use strict"; return (${clean});`);
    const out = fn(...vals);
    return out === undefined || out === null ? "" : out;
  } catch {
    return "";
  }
}

function _expandSvgSvelteEach(svgMarkup) {
  let out = svgMarkup;
  let guard = 0;
  while (/\{#each\s+/.test(out) && guard++ < 12) {
    out = out.replace(
      /\{#each\s+([\s\S]*?)\s+as\s+([a-zA-Z_$][\w$]*)(?:\s*,\s*([a-zA-Z_$][\w$]*))?\s*\}([\s\S]*?)\{\/each\}/g,
      (_m, arrExpr, itemVar, idxVar, body) => {
        const arr = _evalSafeSvgExpr(arrExpr, {});
        if (!Array.isArray(arr) || arr.length > 200) return "";
        return arr
          .map((item, idx) => {
            const scope = { [itemVar]: item };
            if (idxVar) scope[idxVar] = idx;
            let chunk = body;
            // Attribute expressions: attr={expr}
            chunk = chunk.replace(
              /([a-zA-Z_:][\w:.-]*)=\{([^{}]+)\}/g,
              (_am, attr, ex) => {
                const val = _evalSafeSvgExpr(ex, scope);
                return `${attr}="${escapeHtml(String(val))}"`;
              }
            );
            // Text node expressions: {expr}
            chunk = chunk.replace(/\{([^{}]+)\}/g, (_tm, ex) => {
              const val = _evalSafeSvgExpr(ex, scope);
              return escapeHtml(String(val));
            });
            return chunk;
          })
          .join("\n");
      }
    );
  }
  return out;
}

function sanitizeAndNormalizeSvg(rawSvg) {
  let svg = _expandSvgSvelteEach(String(rawSvg || ""));
  // Strip any unsafe tags or handlers
  svg = svg
    .replace(/<script[\s\S]*?<\/script>/gi, "")
    .replace(/<foreignObject[\s\S]*?<\/foreignObject>/gi, "")
    .replace(/<iframe[\s\S]*?<\/iframe>/gi, "")
    .replace(/\son[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)/gi, "")
    .replace(/javascript\s*:/gi, "");
  // Convert JSX camelCase SVG attributes to standard kebab-case
  for (const [jsxKey, svgKey] of Object.entries(SVG_ATTR_MAP)) {
    svg = svg.replace(new RegExp(`\\b${jsxKey}=`, "g"), `${svgKey}=`);
  }
  // Convert simple numeric/string JSX braces attr={12} or attr={"x"} -> attr="12"
  svg = svg.replace(/([a-zA-Z_:][\w:.-]*)=\{\s*("([^"]*)"|'([^']*)'|([+-]?\d+(?:\.\d+)?))\s*\}/g, (_m, a, _all, dq, sq, num) => {
    const v = dq ?? sq ?? num ?? "";
    return `${a}="${escapeHtml(String(v))}"`;
  });
  return svg.trim();
}

function renderInlineSvgWidget(rawBlock) {
  const svgs = [];
  const withoutSvgs = String(rawBlock || "").replace(/<svg\b[\s\S]*?<\/svg>/gi, (m) => {
    svgs.push(sanitizeAndNormalizeSvg(m));
    return "";
  });
  if (!svgs.length) return null;

  // Extract optional <text ...>...</text> captions that lived outside <svg> inside <box>
  const captions = [];
  withoutSvgs.replace(/<text\b[^>]*>([\s\S]*?)<\/text>/gi, (_m, inner) => {
    const clean = inner.replace(/<[^>]+>/g, "").trim();
    if (clean) captions.push(clean);
    return "";
  });

  const capHtml = captions.length
    ? `<div class="svg-diagram-caption">${captions.map((c) => escapeHtml(c)).join(" • ")}</div>`
    : "";
  return `<div class="svg-diagram-wrap">${capHtml}${svgs.join("")}</div>`;
}

function replaceOuterTagBlocks(input, tagName, replacer) {
  const openRe = new RegExp(`<${tagName}\\b[^>]*>`, "gi");
  const closeTag = `</${tagName}>`;
  const closeLen = closeTag.length;
  let result = "";
  let cursor = 0;

  while (cursor < input.length) {
    openRe.lastIndex = cursor;
    const m = openRe.exec(input);
    if (!m) {
      result += input.slice(cursor);
      break;
    }
    const start = m.index;
    result += input.slice(cursor, start);

    // Find matching closing tag accounting for nesting
    let depth = 1;
    let scan = start + m[0].length;
    const tagRe = new RegExp(`<(\/?)${tagName}\\b[^>]*>`, "gi");
    tagRe.lastIndex = scan;
    let endIdx = -1;
    while (depth > 0) {
      const tm = tagRe.exec(input);
      if (!tm) break;
      if (tm[1] === "/") {
        depth--;
        if (depth === 0) {
          endIdx = tm.index + tm[0].length;
        }
      } else if (!tm[0].endsWith("/>")) {
        depth++;
      }
    }
    if (endIdx === -1) {
      // Unclosed tag: leave untouched
      result += input.slice(start, start + m[0].length);
      cursor = start + m[0].length;
    } else {
      const fullBlock = input.slice(start, endIdx);
      const replaced = replacer(fullBlock);
      result += replaced !== null ? replaced : fullBlock;
      cursor = endIdx;
    }
  }
  return result;
}

function replaceDisplayMathBlocks(input, holdFn) {
  // Self-healing $$...$$ scanner: if a single stray/unclosed $$ appears anywhere
  // (e.g., from a model typo or mid-stream retry), skip ONLY that opening $$
  // without consuming the next real opening $$, preventing inverted math across
  // the rest of the entire message.
  let result = "";
  let cursor = 0;
  const len = input.length;

  while (cursor < len) {
    const start = input.indexOf("$$", cursor);
    if (start === -1) {
      result += input.slice(cursor);
      break;
    }
    const end = input.indexOf("$$", start + 2);
    if (end === -1) {
      result += input.slice(cursor);
      break;
    }

    const expr = input.slice(start + 2, end);
    const trimmed = expr.trim();
    const hasMarkdownBoundary =
      /\n[ \t]*#{1,4}\s/.test(expr) ||
      /\n[ \t]*---+[ \t]*(\n|$)/.test(expr) ||
      /\n[ \t]*\|[-:| ]+\|/.test(expr) ||
      /\n[ \t]*\n/.test(trimmed);
    const looksLikePlainProseOnly =
      trimmed.length > 0 &&
      !/[\\=^_{}<>/*|[\]()0-9+\-]/.test(trimmed) &&
      /[a-zA-ZçğıöşüÇĞİÖŞÜ]{3,}/.test(trimmed);

    if (!trimmed || hasMarkdownBoundary || looksLikePlainProseOnly) {
      // Stray/unmatched opening $$: keep it literal and advance ONLY past start+2
      // so the closing delimiter at `end` can properly open the real math block!
      result += input.slice(cursor, start + 2);
      cursor = start + 2;
      continue;
    }

    result += input.slice(cursor, start) + holdFn(renderLatexExpr(expr, true));
    cursor = end + 2;
  }
  return result;
}

function renderMarkdown(raw) {
  if (!raw) return "";
  const placeholders = [];
  const hold = (html) => {
    const idx = placeholders.length;
    placeholders.push(html);
    return `@@HOLD_${idx}@@`;
  };

  let text = String(raw).replace(/\r\n/g, "\n");
  // Clean ChatGPT raw web-citation tags like <Cite refs={[...]}/>
  text = text.replace(/<Cite\b[^>]*\/>/g, "");

  // 1. Protect fenced code blocks first (and Mermaid / SVG diagrams)
  text = text.replace(/```([a-zA-Z0-9_+-]*)\n?([\s\S]*?)```/g, (_m, lang, code) => {
    const lowLang = String(lang || "").trim().toLowerCase();
    if (lowLang === "mermaid") {
      return hold(`<div class="mermaid-wrap"><div class="mermaid">${escapeHtml(code.trim())}</div></div>`);
    }
    if (lowLang === "svg" && /<svg\b/i.test(code)) {
      const rendered = renderInlineSvgWidget(code);
      if (rendered) return hold(rendered);
    }
    const cleanLang = escapeHtml(lang || "kod");
    const escapedCode = escapeHtml(code.replace(/\n$/, ""));
    return hold(
      `<div class="code-block-wrap">` +
        `<div class="code-block-header"><span>${cleanLang}</span>` +
        `<button class="btn btn-sm copy-code-btn" data-code="${encodeURIComponent(code)}">Kopyala</button></div>` +
        `<pre><code>${escapedCode}</code></pre></div>`
    );
  });

  // 1.5. Render ChatGPT inline <box>...<svg>...</svg></box> and standalone <svg>...</svg> diagrams
  if (/<svg\b/i.test(text)) {
    if (/<box\b/i.test(text)) {
      text = replaceOuterTagBlocks(text, "box", (block) => {
        const rendered = renderInlineSvgWidget(block);
        return rendered ? `\n${hold(rendered)}\n` : null;
      });
    }
    text = text.replace(/<svg\b[\s\S]*?<\/svg>/gi, (m) => {
      const rendered = renderInlineSvgWidget(m);
      return rendered ? `\n${hold(rendered)}\n` : m;
    });
  }

  // 2. Protect inline code spans
  text = text.replace(/`([^`\n]+)`/g, (_m, code) =>
    hold(`<code class="inline-code">${escapeHtml(code)}</code>`)
  );

  // 3. Protect Display LaTeX: $$...$$ and \[...\]
  // Use self-healing scanner so a single unmatched $$ never inverts the rest of the message!
  text = replaceDisplayMathBlocks(text, hold);
  text = text.replace(/\\\[([\s\S]+?)\\\]/g, (_m, expr) => hold(renderLatexExpr(expr, true)));

  // 4. Protect Inline LaTeX: \(...\) and $...$
  text = text.replace(/\\\((.+?)\\\)/g, (_m, expr) => hold(renderLatexExpr(expr, false)));
  text = text.replace(/(^|[^\\])\$(?!\s)([^\n$]+?)(?<!\s)\$/g, (_m, prefix, expr) => {
    // Avoid matching pure currency like "$100" when followed by another currency later unless math-like
    if (/^\d+(?:[.,]\d+)?$/.test(expr.trim())) {
      return `${prefix}$${expr}$`;
    }
    return `${prefix}${hold(renderLatexExpr(expr, false))}`;
  });

  // 5. Escape remaining HTML safely
  text = escapeHtml(text);

  // 6. Block-level parsing (headings, tables, blockquotes, lists, hr, paragraphs)
  const lines = text.split("\n");
  const out = [];
  let i = 0;

  while (i < lines.length) {
    const rawLine = lines[i];
    const trimmed = rawLine.trim();

    if (!trimmed) {
      i++;
      continue;
    }

    // Standalone placeholder block (code block or display math)
    if (/^@@HOLD_\d+@@$/.test(trimmed)) {
      out.push(trimmed);
      i++;
      continue;
    }

    // Horizontal rule
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      out.push('<hr class="md-hr" />');
      i++;
      continue;
    }

    // Headings
    const hMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (hMatch) {
      const level = hMatch[1].length;
      out.push(`<h${level}>${renderInlineFormatting(hMatch[2])}</h${level}>`);
      i++;
      continue;
    }

    // GFM Table
    if (trimmed.includes("|") && i + 1 < lines.length && isTableSeparatorRow(lines[i + 1])) {
      const headers = splitTableRow(trimmed);
      i += 2;
      const bodyRows = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        bodyRows.push(splitTableRow(lines[i]));
        i++;
      }
      const thead = `<thead><tr>${headers.map((h) => `<th>${renderInlineFormatting(h)}</th>`).join("")}</tr></thead>`;
      const tbody = `<tbody>${bodyRows
        .map(
          (row) =>
            `<tr>${headers
              .map((_, idx) => `<td>${renderInlineFormatting(row[idx] || "")}</td>`)
              .join("")}</tr>`
        )
        .join("")}</tbody>`;
      out.push(`<div class="md-table-wrap"><table class="md-table">${thead}${tbody}</table></div>`);
      continue;
    }

    // Blockquote (> ...) — Note: '>' was escaped to '&gt;'
    if (trimmed.startsWith("&gt;")) {
      const quoteLines = [];
      while (i < lines.length && lines[i].trim().startsWith("&gt;")) {
        quoteLines.push(lines[i].trim().replace(/^&gt;\s?/, ""));
        i++;
      }
      const quoteHtml = quoteLines
        .map((ql) => {
          const bm = ql.match(/^[-*]\s+(.+)$/);
          return bm ? `<p>• ${renderInlineFormatting(bm[1])}</p>` : `<p>${renderInlineFormatting(ql)}</p>`;
        })
        .join("");
      out.push(`<blockquote class="md-quote">${quoteHtml}</blockquote>`);
      continue;
    }

    // Unordered list
    if (/^[-*•]\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^\s*[-*•]\s+/.test(lines[i])) {
        const itemText = lines[i].replace(/^\s*[-*•]\s+/, "");
        items.push(`<li>${renderInlineFormatting(itemText)}</li>`);
        i++;
      }
      out.push(`<ul>${items.join("")}</ul>`);
      continue;
    }

    // Ordered list
    if (/^\d+[.)]\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
        const itemText = lines[i].replace(/^\s*\d+[.)]\s+/, "");
        items.push(`<li>${renderInlineFormatting(itemText)}</li>`);
        i++;
      }
      out.push(`<ol>${items.join("")}</ol>`);
      continue;
    }

    // Normal paragraph (merge consecutive plain lines)
    const paraLines = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^@@HOLD_\d+@@$/.test(lines[i].trim()) &&
      !/^(#{1,4})\s+/.test(lines[i].trim()) &&
      !/^(-{3,}|\*{3,}|_{3,})$/.test(lines[i].trim()) &&
      !lines[i].trim().startsWith("&gt;") &&
      !/^\s*[-*•]\s+/.test(lines[i]) &&
      !/^\s*\d+[.)]\s+/.test(lines[i]) &&
      !(lines[i].includes("|") && i + 1 < lines.length && isTableSeparatorRow(lines[i + 1]))
    ) {
      paraLines.push(renderInlineFormatting(lines[i].trim()));
      i++;
    }
    if (paraLines.length) {
      out.push(`<p>${paraLines.join("<br />")}</p>`);
    }
  }

  let html = out.join("\n");
  // Restore placeholders (handle nested/multiple passes safely)
  for (let pass = 0; pass < 2; pass++) {
    html = html.replace(/@@HOLD_(\d+)@@/g, (_m, idx) => placeholders[Number(idx)] ?? "");
  }
  return html;
}

async function apiFetch(url, options = {}) {
  const opts = { ...options };
  if (opts.body && typeof opts.body === "object") {
    opts.headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
    opts.body = JSON.stringify(opts.body);
  }
  const res = await fetch(url, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `HTTP ${res.status}`);
  }
  return data;
}

// ------------------------------------------------------------------
// Model & Effort Catalog State Helpers
// ------------------------------------------------------------------
function syncModelAndEffortForProvider(provider, preferredModel = null, preferredEffort = null) {
  const cat = state.catalogs[provider];
  if (!cat || !cat.models || !cat.models.length) {
    state.selectedModel = preferredModel || null;
    state.selectedEffort = preferredEffort || null;
    return;
  }

  const saved = state.providerPrefs[provider] || {};
  const candidateModel = preferredModel || saved.model || cat.default_model || cat.models[0].id;
  const modelObj = cat.models.find((m) => m.id === candidateModel) || cat.models[0];
  state.selectedModel = modelObj.id;

  const efforts = modelObj.efforts || [];
  if (!efforts.length) {
    state.selectedEffort = null;
  } else {
    const candidateEffort = preferredEffort || saved.effort || modelObj.default_effort || cat.default_effort;
    state.selectedEffort = efforts.includes(candidateEffort) ? candidateEffort : efforts[0];
  }
  state.providerPrefs[provider] = {
    model: state.selectedModel,
    effort: state.selectedEffort,
  };
}

function getModelDisplayLabel(provider, modelId) {
  if (!modelId) return "";
  const cat = state.catalogs[provider];
  const found = cat?.models?.find((m) => m.id === modelId);
  return found ? found.label : modelId;
}

// ------------------------------------------------------------------
// WebSocket Real-time Connection
// ------------------------------------------------------------------
function connectWebSocket() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/ws`);
  state.ws = ws;

  ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      handleWsEvent(msg);
    } catch (_e) {
      // ignore malformed
    }
  };

  ws.onclose = () => {
    setTimeout(connectWebSocket, 2000);
  };
}

function handleWsEvent(ev) {
  if (ev.type === "connected") {
    state.activeThreadIds = new Set(ev.active_thread_ids || []);
    updateRunningUi();
    return;
  }

  if (ev.type === "multi_turn_started") {
    state.activeThreadIds.add(ev.thread.id);
    upsertThreadInList(ev.thread);
    if (state.activeThread && state.activeThread.id === ev.thread.id) {
      state.activeThread = ev.thread;
      // Remove any optimistic placeholder messages before inserting real DB messages
      state.messages = state.messages.filter((m) => !m._optimistic);
      if (ev.user_message && !state.messages.find((m) => m.id === ev.user_message.id)) {
        state.messages.push(ev.user_message);
      }
      for (const am of ev.assistant_messages || []) {
        if (am && !state.messages.find((m) => m.id === am.id)) {
          state.messages.push(am);
        }
      }
      renderMessages(true);
      renderTopbar();
    }
    renderSidebarList();
    updateRunningUi();
    return;
  }

  if (ev.type === "multi_turn_finished") {
    state.activeThreadIds.delete(ev.thread_id);
    if (ev.thread) upsertThreadInList(ev.thread);
    const isViewingNow =
      state.activeThread &&
      state.activeThread.id === ev.thread_id &&
      !document.hidden &&
      document.hasFocus();
    if (!isViewingNow && ev.thread_id) {
      markThreadUnread(ev.thread_id);
    }
    if (state.activeThread && state.activeThread.id === ev.thread_id) {
      if (ev.thread) state.activeThread = ev.thread;
      renderMessages(false);
      renderTopbar();
      loadQuotas(true);
    }
    renderSidebarList();
    updateRunningUi();
    return;
  }

  if (ev.type === "scheduled_task_updated") {
    if (ev.task) {
      const idx = state.scheduledTasks.findIndex((t) => t.id === ev.task.id);
      if (ev.task.status === "pending" || ev.task.status === "running") {
        if (idx >= 0) state.scheduledTasks[idx] = ev.task;
        else state.scheduledTasks.push(ev.task);
      } else if (idx >= 0) {
        state.scheduledTasks.splice(idx, 1);
      }
      renderScheduledTasksHost();
    }
    return;
  }

  if (ev.type === "scheduled_task_deleted") {
    state.scheduledTasks = state.scheduledTasks.filter((t) => t.id !== ev.schedule_id);
    renderScheduledTasksHost();
    return;
  }

  if (ev.type === "turn_started") {
    state.activeThreadIds.add(ev.thread.id);
    upsertThreadInList(ev.thread);
    if (state.activeThread && state.activeThread.id === ev.thread.id) {
      state.activeThread = ev.thread;
      // Replace optimistic placeholders cleanly with real persisted messages
      state.messages = state.messages.filter((m) => !m._optimistic);
      if (!state.messages.find((m) => m.id === ev.user_message.id)) {
        state.messages.push(ev.user_message);
      }
      if (!state.messages.find((m) => m.id === ev.assistant_message.id)) {
        state.messages.push(ev.assistant_message);
      }
      if (state.autopilotPlan && state.autopilotPlan.status === "running") {
        const provLbl = getProviderMeta(ev.assistant_message?.provider || state.selectedProvider, state.selectedMode).label;
        state.autopilotPhaseStartedAt = Date.now();
        updateAutopilotLiveActivity(`🧠 ${provLbl} düşünüyor ve adımı hazırlıyor...`);
      }
      renderMessages(true);
      renderTopbar();
    }
    renderSidebarList();
    updateRunningUi();
    return;
  }

  if (ev.type === "message_delta") {
    if (state.activeThread && state.activeThread.id === ev.thread_id) {
      const target = state.messages.find((m) => m.id === ev.message_id);
      if (target) {
        const curLen = (target.content || "").length;
        if (typeof ev.offset === "number") {
          if (curLen === ev.offset) {
            target.content = (target.content || "") + ev.delta;
          } else if (curLen < ev.offset) {
            // Missed earlier chunks (e.g. reconnect/refresh mid-stream) -> hydrate full text from server!
            if (!state._hydratingStreamId) {
              state._hydratingStreamId = ev.message_id;
              apiFetch(`/api/threads/${ev.thread_id}`)
                .then((d) => {
                  const fresh = (d.messages || []).find((m) => m.id === ev.message_id);
                  if (fresh && fresh.content && state.activeThread?.id === ev.thread_id) {
                    const t2 = state.messages.find((m) => m.id === ev.message_id);
                    if (t2) {
                      t2.content = fresh.content;
                      scheduleStreamingMessageDom(t2);
                    }
                  }
                })
                .catch(() => {})
                .finally(() => {
                  state._hydratingStreamId = null;
                });
            }
            return;
          } else {
            // Already hydrated past this offset -> skip duplicate delta
            return;
          }
        } else {
          target.content = (target.content || "") + ev.delta;
        }
        scheduleStreamingMessageDom(target);
        if (state.autopilotPlan && state.autopilotPlan.status === "running") {
          const provLbl = getProviderMeta(ev.provider || target.provider || "codex", state.selectedMode).label;
          updateAutopilotLiveActivity(`✍️ ${provLbl} yanıt yazıyor (${target.content.length} karakter)...`);
        }
      }
    }
    return;
  }

  if (ev.type === "message_reset") {
    if (state.activeThread && state.activeThread.id === ev.thread_id) {
      const target = state.messages.find((m) => m.id === ev.message_id);
      if (target) {
        target.content = "";
        scheduleStreamingMessageDom(target);
      }
    }
    return;
  }

  if (ev.type === "approval_request") {
    const req = ev.approval;
    if (req && !state.pendingApprovals.find((a) => a.id === req.id)) {
      state.pendingApprovals.push({
        ...req,
        thread_id: ev.thread_id,
        thread_title: ev.thread_title || "Relay",
        provider: ev.provider || "codex",
      });
      renderPendingApprovals();
      showApprovalNotification(ev);
    }
    return;
  }

  if (ev.type === "approval_resolved") {
    state.pendingApprovals = state.pendingApprovals.filter((a) => a.id !== ev.approval_id);
    closeTrackedNotification(`approval-${ev.approval_id}`);
    renderPendingApprovals();
    return;
  }

  if (ev.type === "tool_event") {
    if (state.activeThread && state.activeThread.id === ev.thread_id) {
      const target = state.messages.find((m) => m.id === ev.message_id);
      if (target) {
        target.tool_events = target.tool_events || [];
        target.tool_events.push(ev.tool);
        updateStreamingToolsDom(target);
        if (state.autopilotPlan && state.autopilotPlan.status === "running") {
          const provLbl = getProviderMeta(ev.provider || target.provider || "codex", state.selectedMode).label;
          const tName = ev.tool?.name || "araç";
          const tSum = ev.tool?.summary ? ` — ${String(ev.tool.summary).slice(0, 75)}` : "";
          updateAutopilotLiveActivity(`⚡ ${provLbl} araç çalıştırıyor: ${tName}${tSum}`);
        }
      }
    }
    return;
  }

  if (ev.type === "thread_compacted") {
    if (ev.thread) {
      upsertThreadInList(ev.thread);
    }
    if (state.activeThread && ev.thread && state.activeThread.id === ev.thread.id) {
      state.activeThread = ev.thread;
      if (ev.system_message && !state.messages.find((m) => m.id === ev.system_message.id)) {
        state.messages.push(ev.system_message);
      }
      renderMessages(true);
      renderTopbar();
      updateSwitchNotice();
    }
    renderSidebarList();
    return;
  }

  if (ev.type === "turn_completed") {
    if (state._streamRenderTimer) {
      clearTimeout(state._streamRenderTimer);
      state._streamRenderTimer = null;
      state._streamPendingMsg = null;
    }
    if (!ev.multi_still_running) {
      state.activeThreadIds.delete(ev.thread_id);
    }
    if (ev.thread) {
      upsertThreadInList(ev.thread);
    }
    const isViewingCompleted =
      state.activeThread &&
      state.activeThread.id === ev.thread_id &&
      !document.hidden &&
      document.hasFocus();
    if (!isViewingCompleted && ev.thread_id && !ev.cancelled) {
      markThreadUnread(ev.thread_id);
    }
    if (state.activeThread && state.activeThread.id === ev.thread_id) {
      const sc = document.getElementById("messagesScroll");
      const wasNearBottom =
        !sc || sc.scrollHeight - sc.scrollTop - sc.clientHeight < 280;
      const prevScrollTop = sc ? sc.scrollTop : 0;

      if (ev.thread) state.activeThread = ev.thread;
      if (ev.message) {
        const idx = state.messages.findIndex((m) => m.id === ev.message.id);
        if (idx >= 0) state.messages[idx] = ev.message;
        else state.messages.push(ev.message);
      }
      renderMessages(wasNearBottom);
      if (!wasNearBottom && sc) {
        sc.scrollTop = prevScrollTop;
        state._lastMsgScrollTop = prevScrollTop;
      }
      renderTopbar();
      updateSwitchNotice();
      loadQuotas(true);
      if (state.activeThread.mode === "agent") {
        refreshDiff();
      }
    }
    showReplyNotification(ev);
    renderSidebarList();
    updateRunningUi();
    return;
  }

  if (ev.type === "autopilot_plan_updated") {
    if (ev.plan && state.activeThread && ev.plan.thread_id === state.activeThread.id) {
      state.autopilotPlan = ev.plan;
      if (ev.plan.status === "running") {
        if (!state.autopilotPhaseStartedAt) state.autopilotPhaseStartedAt = Date.now();
        if (ev.plan.status_note) state.autopilotLiveActivity = ev.plan.status_note;
      } else {
        state.autopilotPhaseStartedAt = null;
      }
      renderAutopilotPlanCard();
      loadQuotas(false);
    }
    return;
  }

  if (ev.type === "autopilot_waiting_quota") {
    if (ev.plan && state.activeThread && ev.plan.thread_id === state.activeThread.id) {
      state.autopilotPlan = ev.plan;
      renderAutopilotPlanCard();
      loadQuotas(true);
    }
    showAutopilotNotification(
      "⏳ Relay Otopilot • Kota Bekleniyor",
      ev.plan?.status_note || "5 saatlik kota eşiğine ulaşıldı, yenilenmesi bekleniyor.",
      ev.plan?.thread_id
    );
    return;
  }

  if (ev.type === "autopilot_completed") {
    const apTid = ev.plan?.thread_id;
    const isViewingAp =
      state.activeThread &&
      state.activeThread.id === apTid &&
      !document.hidden &&
      document.hasFocus();
    if (!isViewingAp && apTid) {
      markThreadUnread(apTid);
      renderSidebarList();
    }
    if (ev.plan && state.activeThread && ev.plan.thread_id === state.activeThread.id) {
      state.autopilotPlan = ev.plan;
      if (ev.system_message && !state.messages.find((m) => m.id === ev.system_message.id)) {
        state.messages.push(ev.system_message);
        renderMessages(true);
      }
      renderAutopilotPlanCard();
      loadQuotas(true);
    }
    showAutopilotNotification(
      "✅ Relay Otopilot • Plan Tamamlandı",
      ev.plan?.goal ? String(ev.plan.goal).slice(0, 110) : "Tüm fazlar başarıyla tamamlandı.",
      ev.plan?.thread_id
    );
  }
}

function playSoftNotificationChime() {
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const now = ctx.currentTime;
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(660, now);
    osc.frequency.exponentialRampToValueAtTime(880, now + 0.11);
    gain.gain.setValueAtTime(0.0001, now);
    gain.gain.exponentialRampToValueAtTime(0.055, now + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.22);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(now);
    osc.stop(now + 0.23);
    setTimeout(() => ctx.close().catch(() => {}), 400);
  } catch (_e) {
    // ignore audio autoplay restrictions
  }
}

function updateNotificationStatusUi() {
  const chk = document.getElementById("chkNotifyReplies");
  const st = document.getElementById("notifyPermStatus");
  if (chk) chk.checked = Boolean(state.notifyEnabled);
  if (!st) return;
  if (!("Notification" in window)) {
    st.textContent = "Tarayıcı desteklemiyor";
    return;
  }
  const p = Notification.permission;
  if (p === "granted") st.textContent = "✓ İzin verildi";
  else if (p === "denied") st.textContent = "⚠ Tarayıcıda engelli (adres çubuğundan izin verin)";
  else st.textContent = "İlk mesajda izin istenecek";
}

async function ensureNotificationPermission() {
  if (!state.notifyEnabled || !("Notification" in window)) return false;
  if (Notification.permission === "granted") return true;
  if (Notification.permission === "denied") {
    updateNotificationStatusUi();
    return false;
  }
  try {
    const perm = await Notification.requestPermission();
    updateNotificationStatusUi();
    return perm === "granted";
  } catch {
    return false;
  }
}

const _activeOsNotifications = new Map();

function closeTrackedNotification(key) {
  const n = _activeOsNotifications.get(key);
  if (n) {
    try {
      n.close();
    } catch (_e) {}
    _activeOsNotifications.delete(key);
  }
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.getRegistration().then((reg) => {
      if (!reg || !reg.getNotifications) return;
      reg.getNotifications({ tag: `relay-${key}` }).then((list) => {
        list.forEach((item) => {
          try {
            item.close();
          } catch (_e) {}
        });
      });
    }).catch(() => {});
  }
}

async function dispatchOsNotification({ title, body, tag, trackKey, threadId, autoCloseMs = 3500 }) {
  if (!state.notifyEnabled || !("Notification" in window)) return;
  if (Notification.permission !== "granted") return;

  const cleanTag = tag || `relay-${trackKey || Date.now()}`;
  const opts = {
    body: String(body || ""),
    icon: "/icon-192.png",
    badge: "/icon-192.png",
    tag: cleanTag,
    renotify: true,
    data: { thread_id: threadId || null },
  };

  // Prefer ServiceWorker showNotification so clicking focuses the EXISTING Relay window
  // instead of spawning a second duplicate window!
  try {
    if ("serviceWorker" in navigator) {
      const reg = await navigator.serviceWorker.getRegistration();
      if (reg && reg.active && typeof reg.showNotification === "function") {
        await reg.showNotification(title, opts);
        if (autoCloseMs > 0) {
          setTimeout(() => {
            reg.getNotifications({ tag: cleanTag }).then((list) => {
              list.forEach((item) => {
                try {
                  item.close();
                } catch (_e) {}
              });
            }).catch(() => {});
          }, autoCloseMs);
        }
        playSoftNotificationChime();
        return;
      }
    }
  } catch (_e) {
    // fallback to window Notification API below
  }

  try {
    const n = new Notification(title, opts);
    if (trackKey) _activeOsNotifications.set(trackKey, n);
    n.onclick = () => {
      try {
        window.focus();
      } catch (_e) {}
      if (threadId && (!state.activeThread || state.activeThread.id !== threadId)) {
        selectThread(threadId);
      }
      n.close();
    };
    if (autoCloseMs > 0) {
      setTimeout(() => {
        try {
          n.close();
        } catch (_e) {}
        if (trackKey) _activeOsNotifications.delete(trackKey);
      }, autoCloseMs);
    }
    playSoftNotificationChime();
  } catch (_e) {}
}

function showApprovalNotification(ev) {
  if (!state.notifyEnabled || !("Notification" in window)) return;
  if (Notification.permission !== "granted") return;
  // Only show Windows toast when Relay is NOT focused (user is in another window/app)
  if (!document.hidden && document.hasFocus()) return;

  const provLabel = getProviderMeta(ev.provider || "codex", "chat").label;
  const title = ev.approval?.title || "İşlem Onayı";
  const detail = String(ev.approval?.detail || "Devam etmek için onayınız gerekiyor.").slice(0, 120);
  const key = `approval-${ev.approval?.id || Date.now()}`;
  dispatchOsNotification({
    title: `⚠️ Relay • ${provLabel} onay istiyor`,
    body: `${title}\n${detail}`,
    tag: `relay-${key}`,
    trackKey: key,
    threadId: ev.thread_id || null,
    autoCloseMs: 3000,
  });
}

function renderPendingApprovals() {
  const bar = document.getElementById("approvalRequestsBar");
  if (!bar) return;
  if (!state.pendingApprovals.length) {
    bar.classList.add("hidden");
    bar.innerHTML = "";
    return;
  }
  bar.classList.remove("hidden");
  bar.innerHTML = state.pendingApprovals
    .map((a) => {
      const provLabel = getProviderMeta(a.provider || "codex", "chat").label;
      return `
        <div class="approval-req-card" data-aid="${escapeHtml(a.id)}">
          <div class="approval-req-info">
            <div class="approval-req-title">⚠️ ${escapeHtml(provLabel)} izin istiyor: <b>${escapeHtml(a.title || "İşlem")}</b></div>
            <div class="approval-req-detail">${escapeHtml(a.detail || "")}</div>
          </div>
          <div class="approval-req-actions">
            <button type="button" class="btn btn-sm btn-primary" data-approve-id="${escapeHtml(a.id)}" data-approve-dec="accept">✓ İzin Ver</button>
            <button type="button" class="btn btn-sm btn-danger" data-approve-id="${escapeHtml(a.id)}" data-approve-dec="decline">✕ Reddet</button>
          </div>
        </div>
      `;
    })
    .join("");
}

function showReplyNotification(ev, force = false) {
  if (!state.notifyEnabled || !("Notification" in window)) return;
  if (Notification.permission !== "granted") return;

  const isBackground = document.hidden || !document.hasFocus();
  const isOtherThread =
    !state.activeThread || (ev.thread_id && state.activeThread.id !== ev.thread_id);
  if (!force && !isBackground && !isOtherThread) return;

  const provId = ev.message?.provider || ev.thread?.active_provider || "gemini";
  const provLabel = getProviderMeta(provId, ev.thread?.mode || "chat").label;
  const threadTitle = ev.thread?.title || "Relay Sohbeti";
  const rawBody = String(ev.message?.content || "Yanıt hazır.")
    .replace(/```[\s\S]*?```/g, "[kod]")
    .replace(/[#*_`>$]/g, "")
    .replace(/\s+/g, " ")
    .trim();
  const preview = rawBody.length > 115 ? rawBody.slice(0, 115) + "…" : rawBody;

  dispatchOsNotification({
    title: `Relay • ${provLabel} yanıtladı`,
    body: `${threadTitle}\n${preview}`,
    tag: ev.thread_id ? `relay-reply-${ev.thread_id}` : "relay-reply",
    threadId: ev.thread_id || null,
    autoCloseMs: 3500,
  });
}

function upsertThreadInList(thread) {
  const idx = state.threads.findIndex((t) => t.id === thread.id);
  if (idx >= 0) state.threads.splice(idx, 1);
  state.threads.unshift(thread);
}

// ------------------------------------------------------------------
// Data Loading
// ------------------------------------------------------------------
async function loadHealth() {
  const data = await apiFetch("/api/providers/health");
  state.providersHealth = data.providers || [];
  if (data.catalogs) {
    state.catalogs = data.catalogs;
  } else {
    for (const p of state.providersHealth) {
      if (p.catalog) state.catalogs[p.provider] = p.catalog;
    }
  }
  syncModelAndEffortForProvider(
    state.selectedProvider,
    state.selectedModel,
    state.selectedEffort
  );
  renderHealthStrip();
  renderAutopilotConfigBar();
}

function formatResetTime(isoStr, isWeekly = false) {
  if (!isoStr) return "—";
  const target = new Date(isoStr);
  if (Number.isNaN(target.getTime())) return "—";
  const diffMs = target.getTime() - Date.now();
  if (diffMs <= 0) return "Yenilendi";

  const totalMins = Math.floor(diffMs / 60000);
  const days = Math.floor(totalMins / 1440);
  const hours = Math.floor((totalMins % 1440) / 60);
  const mins = totalMins % 60;

  const hhmm = target.toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit" });
  if (isWeekly || days >= 1) {
    const ddmm = target.toLocaleDateString("tr-TR", { day: "2-digit", month: "short" });
    return `${ddmm} ${hhmm}`;
  }
  const rel = hours > 0 ? `${hours}s ${mins}dk` : `${mins}dk`;
  return `${hhmm} (${rel})`;
}

function pctLevelClass(pct) {
  if (pct == null) return "good";
  if (pct <= 20) return "low";
  if (pct <= 50) return "mid";
  return "good";
}

async function loadQuotas(force = false) {
  try {
    const url = force ? "/api/quotas?force=1" : "/api/quotas";
    state.quotas = await apiFetch(url);
    renderQuotas();
  } catch (_e) {
    // keep previous quota state on transient error
  }
}

function renderQuotas() {
  const container = document.getElementById("quotaRows");
  if (!container) return;
  const provMap = state.quotas?.providers;
  if (!provMap) return;

  const order = [
    { id: "gemini", label: "✦ Gemini", short: "✦" },
    { id: "claude", label: "◈ Claude", short: "◈" },
    { id: "codex", label: "◉ ChatGPT", short: "◉" },
  ];

  // Populate single-line compact quota summary for half-screen / narrow windows
  const compactSumEl = document.getElementById("quotaCompactSummary");
  if (compactSumEl) {
    compactSumEl.innerHTML = order
      .map(({ id, short }) => {
        const q = provMap[id];
        const h = q?.hourly;
        const w = q?.weekly;
        const hStr = h?.disabled ? "Kapalı" : h?.remaining_percent != null ? `%${h.remaining_percent}` : "—";
        const wStr = w?.remaining_percent != null ? `%${w.remaining_percent}` : "—";
        const hLvl = h?.disabled ? "low" : pctLevelClass(h?.remaining_percent);
        const wLvl = pctLevelClass(w?.remaining_percent);
        return `<span style="display:inline-flex;align-items:center;gap:3px;"><span>${short}</span><span class="quota-pct ${hLvl}">${hStr}</span><span style="opacity:0.45">/</span><span class="quota-pct ${wLvl}">${wStr}</span></span>`;
      })
      .join('<span style="opacity:0.35">•</span>');
  }

  container.innerHTML = order
    .map(({ id, label }) => {
      const q = provMap[id];
      const isAct = state.selectedProvider === id;
      const h = q?.hourly;
      const w = q?.weekly;

      const renderCell = (bucket, fallbackTitle, isWeekly) => {
        if (!bucket || bucket.remaining_percent == null) {
          return `<div class="quota-metric"><div class="quota-metric-top"><span style="color:var(--text-muted)">${fallbackTitle}</span><span>—</span></div><div class="quota-bar-track"></div><div class="quota-reset">Veri yok</div></div>`;
        }
        const isDisabled = Boolean(bucket.disabled);
        const pct = isDisabled ? 0 : Math.max(0, Math.min(100, bucket.remaining_percent));
        const lvl = isDisabled ? "low" : pctLevelClass(pct);
        const resetTxt = isDisabled ? "Haftalık dolu" : formatResetTime(bucket.reset_at, isWeekly);
        return `
          <div class="quota-metric" title="${fallbackTitle} Kalan: %${pct} • ${escapeHtml(resetTxt)}">
            <div class="quota-metric-top">
              <span style="color:var(--text-secondary)">${escapeHtml(bucket.window_label || fallbackTitle)}</span>
              <span class="quota-pct ${lvl}">${isDisabled ? "Kapalı" : `%${pct}`}</span>
            </div>
            <div class="quota-bar-track">
              <div class="quota-bar-fill ${lvl}" style="width:${pct}%"></div>
            </div>
            <div class="quota-reset">${isDisabled ? "⛔" : "↻"} ${escapeHtml(resetTxt)}</div>
          </div>
        `;
      };

      return `
        <div class="quota-row ${isAct ? "active" : ""}">
          <span class="ai-pill ${id}" style="justify-content:center;padding:2px 6px;">${label}</span>
          ${renderCell(h, "5s", false)}
          ${renderCell(w, "Haftalık", true)}
        </div>
      `;
    })
    .join("");
}

async function loadThreads(query = "") {
  const url = query ? `/api/threads?q=${encodeURIComponent(query)}` : "/api/threads";
  const data = await apiFetch(url);
  state.threads = data.threads || [];
  state.projects = data.projects || [];
  state.activeThreadIds = new Set(data.active_thread_ids || []);
  renderSidebarList();
}

async function syncLocalHistory(showToast = false) {
  const btn = document.getElementById("btnSyncLocal");
  if (btn) btn.textContent = "⏳ Taranıyor...";
  try {
    const data = await apiFetch("/api/sync-local", { method: "POST" });
    state.threads = data.threads || [];
    state.projects = data.projects || [];
    renderSidebarList();
    if (showToast && data.stats) {
      const s = data.stats;
      btn.textContent = `✓ +${s.threads_imported} yeni`;
      setTimeout(() => (btn.textContent = "🔄 Yerel Senkronize"), 2200);
      return;
    }
  } catch (_e) {
    // ignore background sync errors
  }
  if (btn) btn.textContent = "🔄 Yerel Senkronize";
}

function getCurrentDraftKey() {
  return state.activeThread?.id || "__new__";
}

function saveCurrentThreadDraft() {
  const key = getCurrentDraftKey();
  const inp = document.getElementById("promptInput");
  state.draftsByThread[key] = {
    text: inp ? inp.value : "",
    attachments: Array.isArray(state.pendingAttachments) ? state.pendingAttachments : [],
  };
}

function restoreThreadDraft(threadKey) {
  const key = threadKey || "__new__";
  const draft = state.draftsByThread[key] || { text: "", attachments: [] };
  state.pendingAttachments = Array.isArray(draft.attachments) ? draft.attachments : [];
  const inp = document.getElementById("promptInput");
  if (inp) {
    inp.value = draft.text || "";
    inp.style.height = "auto";
    const nextH = Math.min(inp.scrollHeight, 200);
    inp.style.height = nextH + "px";
    inp.style.overflowY = inp.scrollHeight > 200 ? "auto" : "hidden";
  }
  renderPendingAttachments();
}

function getThreadAttachmentsRef(ownerKey) {
  if (getCurrentDraftKey() === ownerKey) {
    return state.pendingAttachments;
  }
  if (!state.draftsByThread[ownerKey]) {
    state.draftsByThread[ownerKey] = { text: "", attachments: [] };
  }
  return state.draftsByThread[ownerKey].attachments;
}

function setThreadAttachments(ownerKey, list) {
  if (getCurrentDraftKey() === ownerKey) {
    state.pendingAttachments = list;
    renderPendingAttachments();
  } else {
    if (!state.draftsByThread[ownerKey]) {
      state.draftsByThread[ownerKey] = { text: "", attachments: [] };
    }
    state.draftsByThread[ownerKey].attachments = list;
  }
}

async function selectThread(threadId) {
  saveCurrentThreadDraft();
  markThreadRead(threadId);
  const data = await apiFetch(`/api/threads/${threadId}`);
  state.activeThread = data.thread;
  state.messages = data.messages || [];
  state.visibleMessageCount = 15;
  if (data.is_running) state.activeThreadIds.add(threadId);

  const hasDiskFolder = Boolean(state.activeThread.project_path);
  const desiredMode =
    state.activeThread.mode === "agent" || state.activeThread.mode === "chat"
      ? state.activeThread.mode
      : hasDiskFolder
      ? "agent"
      : "chat";

  state.selectedProvider = state.activeThread.active_provider;
  state.selectedMode = desiredMode;
  state.selectedStrategy = state.activeThread.handoff_strategy || "auto";
  state.selectedProjectPath = state.activeThread.project_path;
  state.selectedProjectName = state.activeThread.project_name || null;

  syncModelAndEffortForProvider(
    state.selectedProvider,
    state.activeThread.active_model,
    state.activeThread.reasoning_effort
  );

  document.getElementById("composerWrap").classList.remove("hidden");
  restoreThreadDraft(threadId);
  renderSidebarList();
  renderTopbar();
  renderComposerState();
  renderMessages(true);
  updateRunningUi();

  if (desiredMode === "agent" && state.selectedProjectPath) {
    refreshDiff();
  } else {
    closeDiffDrawer();
  }
  loadThreadAutopilotPlan(threadId);
  loadScheduledTasks(threadId);
}

// ------------------------------------------------------------------
// Rendering
// ------------------------------------------------------------------
function renderHealthStrip() {
  const dotsEl = document.getElementById("healthDots");
  dotsEl.innerHTML = state.providersHealth
    .map((p) => {
      const cls = p.installed ? "ok" : "warn";
      const shortName = p.provider === "codex" ? "GPT" : p.label;
      return `<span class="dot-item"><span class="status-dot ${cls}"></span>${escapeHtml(shortName)}</span>`;
    })
    .join("");
}

function renderChatRowHtml(t) {
  const isActive = state.activeThread && state.activeThread.id === t.id;
  const isRunning = state.activeThreadIds.has(t.id);
  const isUnread = !isRunning && state.unreadThreadIds.has(t.id);
  const pinIcon = t.pinned ? "📌" : "📍";
  const pinTitle = t.pinned ? "Sabitlemeyi Kaldır" : "Üste Sabitle";
  const statusDot = isRunning
    ? '<span class="streaming-pulse" title="Yanıt hazırlanıyor..."></span> '
    : isUnread
    ? '<span class="unread-dot" title="Yeni okunmamış yanıt"></span> '
    : "";

  return `
    <div class="chat-row-item ${isActive ? "active" : ""} ${isUnread ? "unread" : ""}" data-tid="${escapeHtml(t.id)}" title="${escapeHtml(t.title)}">
      <div class="chat-row-title">${statusDot}${escapeHtml(t.title)}</div>
      <div class="chat-row-actions">
        <button class="row-icon-btn" data-pin-tid="${escapeHtml(t.id)}" title="${pinTitle}">${pinIcon}</button>
        <button class="row-icon-btn" data-move-tid="${escapeHtml(t.id)}" title="Projeye Ekle / Taşı">📁</button>
        <button class="row-icon-btn" data-del-tid="${escapeHtml(t.id)}" title="Sil">✕</button>
      </div>
    </div>
  `;
}

function renderSidebarList() {
  const listEl = document.getElementById("threadList");

  const pinnedThreads = state.threads.filter((t) => t.pinned);
  const recentThreads = state.threads.filter((t) => !t.project_name && !t.project_path && !t.pinned);

  const groups = new Map();
  for (const p of state.projects) {
    groups.set(p.name.toLowerCase(), {
      id: p.id,
      name: p.name,
      path: p.path || null,
      custom_instructions: p.custom_instructions || null,
      threads: [],
    });
  }

  for (const t of state.threads) {
    if (t.project_name || t.project_path) {
      const pName = t.project_name || t.project_path.replace(/\\/g, "/").split("/").pop();
      const key = pName.toLowerCase();
      if (!groups.has(key)) {
        groups.set(key, {
          id: null,
          name: pName,
          path: t.project_path || null,
          custom_instructions: null,
          threads: [],
        });
      }
      const g = groups.get(key);
      if (!g.path && t.project_path) g.path = t.project_path;
      g.threads.push(t);
    }
  }

  const sortedGroups = [...groups.values()].sort((a, b) => {
    const aLatest = a.threads[0]?.updated_at || 0;
    const bLatest = b.threads[0]?.updated_at || 0;
    return bLatest - aLatest || a.name.localeCompare(b.name, "tr");
  });

  let html = "";

  if (pinnedThreads.length) {
    html += `<div class="sidebar-section-head" style="cursor:default;"><span>📌 Sabitlenenler</span></div>`;
    html += pinnedThreads.map((t) => renderChatRowHtml(t)).join("");
  }

  const projSecArrow = state.projectsSectionCollapsed ? "▸" : "∨";
  html += `
    <div class="sidebar-section-head" id="btnToggleProjectsSection">
      <span>Projeler ${projSecArrow}</span>
      <span style="font-size:11px;opacity:0.75;">${sortedGroups.length}</span>
    </div>
  `;

  if (!state.projectsSectionCollapsed) {
    if (!sortedGroups.length) {
      html += `<div style="padding:4px 10px 8px;font-size:12px;color:var(--text-muted);">+ Proje ile ders veya kodlama klasörü ekleyin</div>`;
    } else {
      for (const g of sortedGroups) {
        const key = g.name.toLowerCase();
        const searchActive = Boolean((document.getElementById("searchInput")?.value || "").trim());
        const collapsed = !searchActive && !state.expandedProjects.has(key);
        const folderIcon = collapsed ? "📁" : "📂";
        const instrBadge = g.custom_instructions ? ' <span title="Kalıcı talimat aktif" style="font-size:10px;opacity:0.8;">⭐</span>' : "";
        const hasRunningChild = g.threads.some((t) => state.activeThreadIds.has(t.id));
        const unreadChildCount = g.threads.filter((t) => !state.activeThreadIds.has(t.id) && state.unreadThreadIds.has(t.id)).length;
        const folderStatusDot = collapsed
          ? hasRunningChild
            ? '<span class="streaming-pulse" title="Bu klasörde yanıt hazırlanıyor"></span> '
            : unreadChildCount > 0
            ? `<span class="unread-dot" title="Bu klasörde ${unreadChildCount} okunmamış yanıt var"></span> `
            : ""
          : "";
        const childrenHtml = collapsed
          ? ""
          : g.threads.length
          ? `<div class="proj-folder-children">${g.threads.map((t) => renderChatRowHtml(t)).join("")}</div>`
          : `<div class="proj-folder-children"><div style="font-size:11.5px;color:var(--text-muted);padding:3px 8px;">Sohbet yok (＋ ile başlatın)</div></div>`;

        html += `
          <div class="project-group">
            <div class="proj-folder-row" data-proj-toggle="${escapeHtml(key)}">
              <div class="proj-folder-title">${folderStatusDot}${folderIcon} <span>${escapeHtml(g.name)}</span>${instrBadge}</div>
              <div class="proj-folder-actions">
                <button
                  class="row-icon-btn"
                  data-edit-proj-name="${escapeHtml(g.name)}"
                  data-edit-proj-id="${escapeHtml(g.id || "")}"
                  title="Proje Ayarları & Kalıcı Talimatlar"
                >📝</button>
                <button
                  class="row-icon-btn"
                  data-new-proj-name="${escapeHtml(g.name)}"
                  data-new-proj-path="${escapeHtml(g.path || "")}"
                  title="${escapeHtml(g.name)} içinde yeni sohbet başlat"
                >＋</button>
              </div>
            </div>
            ${childrenHtml}
          </div>
        `;
      }
    }
  }

  html += `<div class="sidebar-section-head" style="cursor:default;margin-top:10px;"><span>Yakın zamanlılar</span></div>`;
  if (!recentThreads.length) {
    html += `<div style="padding:6px 10px;font-size:12px;color:var(--text-muted);">Henüz genel sohbet yok.</div>`;
  } else {
    const searchVal = (document.getElementById("searchInput")?.value || "").trim();
    const visibleRecent = searchVal
      ? recentThreads
      : recentThreads.slice(0, state.sidebarVisibleRecent || 40);
    html += visibleRecent.map((t) => renderChatRowHtml(t)).join("");
    if (!searchVal && recentThreads.length > visibleRecent.length) {
      html += `<div class="sidebar-more-hint" style="padding:6px 10px;font-size:11px;color:var(--text-muted);text-align:center;">Aşağı kaydırın (${visibleRecent.length}/${recentThreads.length})</div>`;
    }
  }

  listEl.innerHTML = html;
}

function renderTopbar() {
  const titleEl = document.getElementById("activeThreadTitle");
  const modeBadge = document.getElementById("modeStatusBadge");
  const folderBtn = document.getElementById("btnPickFolder");
  const diffBtn = document.getElementById("btnToggleDiff");

  const isAgent = state.selectedMode === "agent";
  const projPrefix = state.selectedProjectName ? `[${state.selectedProjectName}] ` : "";
  titleEl.textContent = state.activeThread
    ? `${projPrefix}${state.activeThread.title}`
    : isAgent
    ? `${projPrefix}Yeni Proje Agent Oturumu`
    : "Yeni Sohbet";

  if (isAgent) {
    modeBadge.textContent = "⚡ Agent Modu ⇄";
    modeBadge.title = "Agent Modu aktif (Codex/Agent: dosya, kod, terminal, mail). Sohbet Modu'na geçmek için tıklayın.";
    modeBadge.style.background = "rgba(16, 185, 129, 0.16)";
    modeBadge.style.borderColor = "rgba(52, 211, 153, 0.5)";
    modeBadge.style.color = "#6ee7b7";

    folderBtn.classList.remove("hidden");
    diffBtn.classList.toggle("hidden", !state.selectedProjectPath);
    if (state.selectedProjectPath) {
      const parts = state.selectedProjectPath.replace(/\\/g, "/").split("/").filter(Boolean);
      const shortFolder = parts.slice(-2).join("/");
      folderBtn.textContent = `📁 ${shortFolder}`;
      folderBtn.title = state.selectedProjectPath;
      folderBtn.classList.remove("empty");
    } else {
      folderBtn.textContent = "📁 Klasör Bağla (Opsiyonel)";
      folderBtn.classList.add("empty");
    }
  } else {
    modeBadge.textContent = "💬 Sohbet Modu ⇄";
    modeBadge.title = "Sohbet & Ders Modu aktif (ChatGPT/Gemini/Claude geniş anlatım, araçsız). Agent Modu'na geçmek için tıklayın.";
    modeBadge.style.background = "rgba(59, 130, 246, 0.14)";
    modeBadge.style.borderColor = "rgba(96, 165, 250, 0.45)";
    modeBadge.style.color = "#bfdbfe";

    folderBtn.classList.add("hidden");
    diffBtn.classList.add("hidden");
  }
}

function renderComposerState() {
  const mode = state.selectedMode;
  const gMeta = getProviderMeta("gemini", mode);
  const cMeta = getProviderMeta("claude", mode);
  const xMeta = getProviderMeta("codex", mode);

  document.getElementById("provBtnGemini").textContent = `${gMeta.icon} ${gMeta.label}`;
  document.getElementById("provBtnClaude").textContent = `${cMeta.icon} ${cMeta.label}`;
  document.getElementById("provBtnCodex").textContent = `${xMeta.icon} ${xMeta.label}`;

  document.querySelectorAll(".provider-btn").forEach((btn) => {
    const p = btn.getAttribute("data-provider");
    btn.classList.toggle("active", p === state.selectedProvider);
  });

  // Populate Model Select
  const modelSel = document.getElementById("modelSelect");
  const effortSel = document.getElementById("effortSelect");
  const cat = state.catalogs[state.selectedProvider];

  if (cat && cat.models && cat.models.length) {
    if (!cat.models.some((m) => m.id === state.selectedModel)) {
      syncModelAndEffortForProvider(state.selectedProvider);
    }
    modelSel.innerHTML = cat.models
      .map(
        (m) =>
          `<option value="${escapeHtml(m.id)}" ${
            m.id === state.selectedModel ? "selected" : ""
          }>${escapeHtml(m.label)}</option>`
      )
      .join("");
    modelSel.classList.remove("hidden");

    const activeModelObj =
      cat.models.find((m) => m.id === state.selectedModel) || cat.models[0];
    const efforts = activeModelObj.efforts || [];
    if (efforts.length) {
      if (!efforts.includes(state.selectedEffort)) {
        state.selectedEffort = activeModelObj.default_effort || efforts[0];
      }
      effortSel.innerHTML = efforts
        .map(
          (ef) =>
            `<option value="${escapeHtml(ef)}" ${
              ef === state.selectedEffort ? "selected" : ""
            }>${escapeHtml(EFFORT_LABELS[ef] || ef)}</option>`
        )
        .join("");
      effortSel.classList.remove("hidden");
    } else {
      effortSel.innerHTML = "";
      effortSel.classList.add("hidden");
    }
  } else {
    modelSel.classList.add("hidden");
    effortSel.classList.add("hidden");
  }

  document.getElementById("handoffSelect").value = state.selectedStrategy;
  const approvalWrap = document.querySelector(".approval-menu-wrap");
  if (approvalWrap) {
    approvalWrap.classList.remove("hidden");
  }
  document.getElementById("promptInput").placeholder =
    mode === "agent"
      ? `${getProviderMeta(state.selectedProvider, "agent").label}'a görev verin (dosya, kod, terminal, mail/otomasyon)...`
      : `${getProviderMeta(state.selectedProvider, "chat").label} ile sohbet edin veya ders/konu sorun (geniş anlatım modu)...`;

  updateSwitchNotice();
}

function updateSwitchNotice() {
  const noticeEl = document.getElementById("switchNotice");
  const lastAssistant = [...state.messages]
    .reverse()
    .find((m) => m.role === "assistant" && m.provider);
  if (!lastAssistant) {
    noticeEl.classList.add("hidden");
    return;
  }
  const prev = lastAssistant.provider;
  const curr = state.selectedProvider;
  const prevLabel = getProviderMeta(prev, state.selectedMode).label;
  const currLabel = getProviderMeta(curr, state.selectedMode).label;
  const modelLabel = getModelDisplayLabel(curr, state.selectedModel);
  const effortLabel = state.selectedEffort
    ? (EFFORT_LABELS[state.selectedEffort] || state.selectedEffort).replace("🧠 ", "")
    : "";

  if (prev !== curr) {
    noticeEl.textContent = `🔄 Model Geçişi: Önceki yanıt ${prevLabel} ile alındı. Gönderdiğinizde bağlam ${currLabel} (${modelLabel}${effortLabel ? " • " + effortLabel : ""}) modeline devredilecek.`;
    noticeEl.classList.remove("hidden");
  } else {
    noticeEl.textContent = `✓ Aktif: ${currLabel} • ${modelLabel}${effortLabel ? " • Düşünme: " + effortLabel : ""}`;
    noticeEl.classList.remove("hidden");
  }
}

function updateRunningUi() {
  const isRunning =
    state.activeThread && state.activeThreadIds.has(state.activeThread.id);
  document.getElementById("btnSend").classList.toggle("hidden", Boolean(isRunning));
  document.getElementById("btnStop").classList.toggle("hidden", !isRunning);
}

function renderMessages(scrollToBottom = false) {
  const inner = document.getElementById("messagesInner");
  if (!state.messages.length) {
    const isAgent = state.selectedMode === "agent";
    inner.innerHTML = `
      <div class="welcome-box">
        <h2 class="welcome-title">${
          isAgent
            ? `⚡ Proje Agent Modu: ${escapeHtml(state.selectedProjectName || "Proje Seçin")}`
            : "💬 Birleşik Sohbet: Gemini • Claude • ChatGPT"
        }</h2>
        <p class="welcome-sub">${
          isAgent
            ? "Bu proje klasöründe Gemini Agent, Claude Agent ve Codex Agent ile dosya düzenleyebilir, kod yazdırabilir ve sağ panelden canlı Diff inceleyebilirsiniz."
            : "Sohbet modundasınız: AI'lar kodlama ajanı (Codex) kimliğiyle değil, doğrudan doğal sohbet, araştırma ve ders çalışma asistanı (ChatGPT, Gemini, Claude) olarak yanıt verir."
        }</p>
        <div class="welcome-grid">
          <div class="welcome-card" id="cardQuickChat">
            <h4>💬 Sohbet Moduna Geç</h4>
            <p>Klasörden bağımsız ChatGPT, Gemini ve Claude sohbet / ders çalışma alanı.</p>
          </div>
          <div class="welcome-card" id="cardQuickAgent">
            <h4>📂 Proje (Agent) Aç</h4>
            <p>Proje klasörü seçerek dosya okuma/yazma ve terminal yetkili Agent modunda çalışın.</p>
          </div>
        </div>
        <div style="font-size:12px;color:var(--text-muted);">
          Alt çubuktan istediğiniz <b>Modeli</b> (ör. GPT-6.3-Astra, Gemini 4 Neon, Claude Opus 5.5) ve <b>Düşünme Seviyesini</b> (Düşük / Orta / Yüksek / XHigh / Max) her mesajda değiştirebilirsiniz.
        </div>
      </div>
    `;
    const cChat = document.getElementById("cardQuickChat");
    const cAgent = document.getElementById("cardQuickAgent");
    if (cChat) cChat.onclick = () => startNewChatFlow();
    if (cAgent) cAgent.onclick = () => startNewProjectFlow();
    renderChatMinimap();
    return;
  }

  state._suppressScrollLoadUntil = Date.now() + 450;

  const isThreadRunning =
    state.activeThread && state.activeThreadIds.has(state.activeThread.id);
  const lastId = state.messages[state.messages.length - 1]?.id;

  const limit = Math.max(15, state.visibleMessageCount || 15);
  const startIdx = Math.max(0, state.messages.length - limit);
  const visibleMsgs = state.messages.slice(startIdx);

  inner.innerHTML = visibleMsgs
    .map((msg) =>
      renderSingleMessageHtml(
        msg,
        isThreadRunning && msg.id === lastId && msg.role === "assistant"
      )
    )
    .join("");

  updateContextTokenCounter();
  renderOverviewPanel();
  renderMermaidDiagrams();
  renderChatMinimap();

  if (scrollToBottom) {
    const sc = document.getElementById("messagesScroll");
    if (sc) {
      sc.scrollTop = sc.scrollHeight;
      state._lastMsgScrollTop = sc.scrollTop;
      requestAnimationFrame(() => {
        sc.scrollTop = sc.scrollHeight;
        state._lastMsgScrollTop = sc.scrollTop;
      });
    }
  }
}

function loadOlderMessagesOnScroll() {
  if (state._loadingOlderMessages) return;
  const total = state.messages.length;
  const currentVisible = Math.max(15, state.visibleMessageCount || 15);
  if (currentVisible >= total) return;

  const sc = document.getElementById("messagesScroll");
  const inner = document.getElementById("messagesInner");
  if (!sc || !inner) return;

  state._loadingOlderMessages = true;
  const oldEnd = total - currentVisible;
  const batchSize = 20;
  const newStart = Math.max(0, oldEnd - batchSize);
  const olderChunk = state.messages.slice(newStart, oldEnd);

  if (olderChunk.length) {
    const prevHeight = sc.scrollHeight;
    const prevTop = sc.scrollTop;
    const chunkHtml = olderChunk.map((m) => renderSingleMessageHtml(m, false)).join("");
    inner.insertAdjacentHTML("afterbegin", chunkHtml);
    state.visibleMessageCount = total - newStart;
    // Preserve exact viewport position with zero visual jump
    sc.scrollTop = sc.scrollHeight - prevHeight + prevTop;
    renderMermaidDiagrams();
  }
  state._loadingOlderMessages = false;
}

function renderOverviewPanel() {
  const drawer = document.getElementById("overviewDrawer");
  const body = document.getElementById("overviewBody");
  const toggleBtn = document.getElementById("btnToggleOverview");
  if (!drawer || !body) return;

  drawer.classList.toggle("hidden", !state.overviewOpen);
  if (toggleBtn) {
    toggleBtn.classList.toggle("btn-primary", state.overviewOpen);
  }
  if (!state.overviewOpen) return;

  const msgs = state.messages || [];

  // 1. Collect Uploads (newest first)
  const uploads = [];
  const seenUploadIds = new Set();
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i];
    for (const a of m.attachments || []) {
      const key = a.id || a.path || a.name;
      if (key && !seenUploadIds.has(key)) {
        seenUploadIds.add(key);
        uploads.push({ ...a, _msgId: m.id });
      }
    }
  }

  // 2. Collect Generated Files / Artifacts (file:/// links in assistant messages + modified_files)
  const artifacts = [];
  const seenArt = new Set();
  const fileLinkRe = /\[([^\]]+)\]\(file:\/\/\/([^)\s]+)\)/g;
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i];
    if (m.role === "assistant" && m.content) {
      let match;
      while ((match = fileLinkRe.exec(m.content)) !== null) {
        const label = match[1].trim();
        let fpath = decodeURIComponent(match[2].trim()).replace(/\//g, "\\");
        if (!seenArt.has(fpath.toLowerCase())) {
          seenArt.add(fpath.toLowerCase());
          artifacts.push({ label, path: fpath, icon: label.toLowerCase().endsWith(".pdf") ? "📕" : "📄" });
        }
      }
    }
    for (const mf of m.modified_files || []) {
      const key = String(mf).toLowerCase();
      if (!seenArt.has(key)) {
        seenArt.add(key);
        artifacts.push({ label: String(mf).split(/[\\/]/).pop(), path: String(mf), icon: "📝" });
      }
    }
  }

  // 3. Collect Agent Steps / Background Tasks
  const steps = [];
  for (const m of msgs) {
    for (const t of m.tool_events || []) {
      steps.push({ name: t.name || "işlem", summary: t.summary || "", msgId: m.id });
    }
  }

  const pluginNames = { raw: "Ham Dosya", markitdown: "MarkItDown", docling: "Docling" };
  const activePluginLabel = pluginNames[state.activePlugin] || "Ham Dosya";
  const tokText = document.getElementById("contextTokenBadge")?.textContent || "~0 token";

  const visibleSteps = state.overviewShowAllSteps ? steps.slice().reverse() : steps.slice(-4).reverse();
  const stepsHtml = visibleSteps.length
    ? visibleSteps
        .map(
          (s) =>
            `<button type="button" class="overview-row" data-ov-jump="${escapeHtml(s.msgId)}" title="${escapeHtml(s.summary || s.name)}">` +
            `<span class="overview-row-icon">⚙</span>` +
            `<span class="overview-row-text">${escapeHtml(s.name)}${s.summary ? " — " + escapeHtml(s.summary) : ""}</span>` +
            `</button>`
        )
        .join("") +
      (steps.length > 4
        ? `<button type="button" class="overview-see-all" data-ov-toggle="steps">${
            state.overviewShowAllSteps ? "Daha az göster" : `Tümünü gör (${steps.length})`
          }</button>`
        : "")
    : `<div class="overview-empty">Bu sohbette henüz agent işlemi yok.</div>`;

  const artifactsHtml = artifacts.length
    ? artifacts
        .slice(0, 12)
        .map(
          (a) =>
            `<button type="button" class="overview-row" data-ov-reveal="${escapeHtml(a.path)}" title="Klasörde göster: ${escapeHtml(a.path)}">` +
            `<span class="overview-row-icon">${a.icon}</span>` +
            `<span class="overview-row-text">${escapeHtml(a.label)}</span>` +
            `<span class="overview-row-meta">📂</span>` +
            `</button>`
        )
        .join("")
    : `<div class="overview-empty">Oluşturulan dosya veya not yok.</div>`;

  const visibleUploads = state.overviewShowAllUploads ? uploads : uploads.slice(0, 5);
  const uploadsHtml = visibleUploads.length
    ? visibleUploads
        .map((u) => {
          const icon = u.kind === "image" ? "🖼️" : u.converted ? "⚡" : "📎";
          const actionAttr =
            u.converted && u.id
              ? `data-ov-preview="${escapeHtml(u.id)}"`
              : u.path
              ? `data-ov-reveal="${escapeHtml(u.path)}"`
              : "";
          return (
            `<button type="button" class="overview-row" ${actionAttr} title="${escapeHtml(u.name || "dosya")}">` +
            `<span class="overview-row-icon">${icon}</span>` +
            `<span class="overview-row-text">${escapeHtml(u.name || "dosya")}</span>` +
            `</button>`
          );
        })
        .join("") +
      (uploads.length > 5
        ? `<button type="button" class="overview-see-all" data-ov-toggle="uploads">${
            state.overviewShowAllUploads ? "Daha az göster" : `Tümünü gör (${uploads.length})`
          }</button>`
        : "")
    : `<div class="overview-empty">Bu sohbete dosya yüklenmedi.</div>`;

  body.innerHTML = `
    <div class="overview-section first">
      <button type="button" class="overview-row" data-ov-action="files">
        <span class="overview-row-icon">📄</span>
        <span class="overview-row-text">Dosyalar</span>
        <span class="overview-row-meta">${artifacts.length || ""}</span>
      </button>
      <button type="button" class="overview-row" data-ov-action="plugins">
        <span class="overview-row-icon">🧩</span>
        <span class="overview-row-text">Eklentiler</span>
        <span class="overview-row-meta">${escapeHtml(activePluginLabel)} ›</span>
      </button>
      <button type="button" class="overview-row" data-ov-action="summary">
        <span class="overview-row-icon">🧠</span>
        <span class="overview-row-text">Bağlam &amp; Özet</span>
        <span class="overview-row-meta">${escapeHtml(tokText)}</span>
      </button>
    </div>

    <div class="overview-section">
      <div class="overview-section-title">
        <span>Agent İşlemleri</span>
        <span class="overview-count-pill">${steps.length}</span>
      </div>
      ${stepsHtml}
    </div>

    <div class="overview-section">
      <div class="overview-section-title">
        <span>Oluşturulan Dosyalar</span>
        <span class="overview-count-pill">${artifacts.length}</span>
      </div>
      ${artifactsHtml}
    </div>

    <div class="overview-section">
      <div class="overview-section-title">
        <span>Yüklenenler</span>
        <span class="overview-count-pill">${uploads.length}</span>
      </div>
      ${uploadsHtml}
    </div>
  `;
}

function updateContextTokenCounter() {
  const badge = document.getElementById("contextTokenBadge");
  const suggestBar = document.getElementById("compactSuggestBar");
  const suggestText = document.getElementById("compactSuggestText");
  if (!badge) return;

  const anchor = Number(state.activeThread?.compacted_after_seq || 0);
  const activeMsgs = (state.messages || []).filter(
    (m) => (m.role === "user" || m.role === "assistant") && Number(m.seq || 0) > anchor
  );
  let chars = activeMsgs.reduce((acc, m) => acc + (m.content ? m.content.length : 0), 0);
  if (anchor > 0 && state.activeThread?.rolling_summary) {
    chars += state.activeThread.rolling_summary.length;
  }
  const estTokens = chars ? Math.max(1, Math.round(chars / 3.8)) : 0;
  const label = estTokens >= 1000 ? `~${(estTokens / 1000).toFixed(1)}K token` : `~${estTokens} token`;
  badge.textContent = label;
  const threshold = Number(state.compactThreshold || 0);
  const isHeavy = threshold > 0 && estTokens >= threshold;
  badge.classList.toggle("warn", isHeavy);

  if (suggestBar) {
    if (isHeavy && state.activeThread) {
      if (suggestText) {
        suggestText.textContent = `💡 Bağlam büyüdü (${label} / ${Math.round(threshold / 1000)}K eşik) — token tasarrufu için sıkıştırabilirsiniz.`;
      }
      suggestBar.classList.remove("hidden");
    } else {
      suggestBar.classList.add("hidden");
    }
  }
}

function renderMermaidDiagrams() {
  if (typeof window === "undefined" || !window.mermaid) return;
  const nodes = document.querySelectorAll("#messagesInner .mermaid:not([data-processed='true'])");
  if (!nodes.length) return;
  try {
    const isLight = state.theme === "light";
    window.mermaid.initialize({
      startOnLoad: false,
      theme: isLight ? "default" : "dark",
      securityLevel: "loose",
    });
    window.mermaid.run({ nodes: Array.from(nodes) }).catch(() => {});
  } catch {
    // ignore mermaid syntax errors
  }
}

function formatDurationTr(ms) {
  if (typeof ms !== "number" || !Number.isFinite(ms) || ms < 0) return "";
  const totalSec = Math.max(1, Math.round(ms / 1000));
  if (totalSec < 60) return `${totalSec} sn çalıştı`;
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return secs > 0 ? `${mins} dk ${secs} sn çalıştı` : `${mins} dk çalıştı`;
}

function renderSingleMessageHtml(msg, isStreaming) {
  if (msg.role === "system") {
    const meta = msg.handoff_meta || {};
    if (meta.type === "compact") {
      const savedPill =
        typeof meta.saved_pct === "number"
          ? `<span class="compact-save-pill">-%${meta.saved_pct} token</span>`
          : "";
      const tokText =
        meta.before_tokens && meta.after_tokens
          ? `~${meta.before_tokens} → ~${meta.after_tokens} token`
          : "";
      const focusTag = meta.focus_note
        ? `<div style="font-size:11.5px;color:#cbd5e1;margin-top:4px;">🎯 Odak: ${escapeHtml(meta.focus_note)}</div>`
        : "";
      return `
        <div class="compact-divider-card" data-msgid="${escapeHtml(msg.id || "")}">
          <div class="compact-divider-head">
            <span>🗜️ <b>Bağlam Sıkıştırıldı (/compact)</b> • ${escapeHtml(meta.engine || "Özet")}</span>
            <span class="compact-divider-stats">
              <span>${meta.compacted_messages || 0} mesaj özetlendi</span>
              ${tokText ? `<span>${tokText}</span>` : ""}
              ${savedPill}
              <button class="btn btn-sm" data-uncompact="1" title="Sıkıştırmayı geri al (tüm eski mesajlar korunur)" style="padding:2px 8px;font-size:11px;">↩️ Geri Al</button>
            </span>
          </div>
          ${focusTag}
          <details class="compact-divider-details">
            <summary>Sıkıştırılan bağlam özetini göster (sonraki mesajlarda AI'a sadece bu gider)</summary>
            <div class="compact-divider-body">${renderMarkdown(msg.content || "")}</div>
          </details>
        </div>
      `;
    }
    if (meta.type === "autopilot_summary") {
      return `
        <div class="compact-divider-card autopilot-summary-card" data-msgid="${escapeHtml(msg.id || "")}">
          <div class="compact-divider-body">${renderMarkdown(msg.content || "")}</div>
        </div>
      `;
    }
    return `
      <div class="compact-divider-card" data-msgid="${escapeHtml(msg.id || "")}">
        <div class="compact-divider-body">${renderMarkdown(msg.content || "")}</div>
      </div>
    `;
  }

  const isUser = msg.role === "user";
  const prov = msg.provider || "gemini";
  const meta = getProviderMeta(prov, state.selectedMode);

  let handoffBanner = "";
  if (!isUser && msg.handoff_meta && msg.handoff_meta.handoff_applied) {
    const hm = msg.handoff_meta;
    const fromL = getProviderMeta(hm.from_provider, state.selectedMode).label;
    const toL = getProviderMeta(hm.to_provider, state.selectedMode).label;
    const stratL = STRATEGY_LABELS[hm.strategy_used] || hm.strategy_used;
    handoffBanner = `
      <div class="handoff-banner">
        <span>🔄 <b>Bağlam Devredildi:</b> ${escapeHtml(fromL)} → ${escapeHtml(toL)} • ${escapeHtml(stratL)}</span>
        <span>${hm.delta_message_count} mesaj (~${hm.estimated_handoff_tokens} token)</span>
      </div>
    `;
  }

  const modelChip =
    !isUser && msg.model
      ? `<span class="mode-tag">${escapeHtml(getModelDisplayLabel(prov, msg.model))}${
          msg.reasoning_effort ? " • " + escapeHtml(msg.reasoning_effort) : ""
        }</span>`
      : "";

  const durationMs = !isUser ? msg.handoff_meta?.duration_ms : null;
  const durationLabel = durationMs != null ? formatDurationTr(durationMs) : "";
  const durationChip =
    !isUser && !isStreaming && durationLabel
      ? `<span class="mode-tag" style="color:var(--text-muted);font-weight:500;" title="Yanıt üretme süresi">⏱️ ${escapeHtml(durationLabel)}</span>`
      : "";

  const authorHtml = isUser
    ? `<span>Siz</span>`
    : `<span class="ai-pill ${escapeHtml(prov)}">${meta.icon} ${escapeHtml(meta.label)}</span>
       ${modelChip}
       ${durationChip}
       ${isStreaming ? '<span class="streaming-pulse" title="Yanıt üretiliyor..."></span>' : ""}`;

  const bodyHtml = msg.content
    ? renderMarkdown(msg.content)
    : isStreaming
    ? `<span style="color:var(--text-muted);font-style:italic;">${escapeHtml(meta.label)} düşünüyor...</span>`
    : "";

  const toolsHtml = buildAgentStepsHtml(msg, isStreaming);

  let filesHtml = "";
  if (msg.modified_files && msg.modified_files.length) {
    filesHtml = `<div class="files-strip">${msg.modified_files
      .map((f) => `<span class="file-tag">± ${escapeHtml(f)}</span>`)
      .join("")}</div>`;
  }

  let attHtml = "";
  if (msg.attachments && msg.attachments.length) {
    attHtml = `<div class="msg-attachments">${msg.attachments
      .map((a) => {
        if (a.converted && a.md_name) {
          const tok = a.estimated_tokens ? ` • ~${a.estimated_tokens} tok` : "";
          return `<span class="att-chip converted">⚡ <b>${escapeHtml(a.md_name)}</b> <span class="att-badge">${escapeHtml(a.converter || "md")}${tok}</span> <button class="att-action-btn preview-md-btn" data-uid="${escapeHtml(a.id)}" title="Markdown Önizle">👁</button></span>`;
        }
        if (a.kind === "image") {
          return `<span class="att-chip"><img class="att-thumb" src="/api/uploads/${escapeHtml(a.id)}/file" alt="" /><span>${escapeHtml(a.name)}</span></span>`;
        }
        return `<span class="att-chip">📎 <span>${escapeHtml(a.name)}</span></span>`;
      })
      .join("")}</div>`;
  }

  let actionsHtml = "";
  if (!isStreaming && msg.id) {
    if (isUser) {
      actionsHtml = `
        <div class="msg-actions-bar">
          <button class="msg-act-btn" data-copy-mid="${escapeHtml(msg.id)}" title="Mesajı Kopyala">📋 Kopyala</button>
          <button class="msg-act-btn" data-del-mid="${escapeHtml(msg.id)}" title="Mesajı Sil">🗑 Sil</button>
        </div>
      `;
    } else {
      const altProv = prov === "codex" ? "gemini" : "codex";
      const altLabel = altProv === "codex" ? "ChatGPT" : "Gemini";
      actionsHtml = `
        <div class="msg-actions-bar">
          <button class="msg-act-btn" data-copy-mid="${escapeHtml(msg.id)}" title="Markdown Olarak Kopyala">📋 Kopyala</button>
          <button class="msg-act-btn" data-regen-mid="${escapeHtml(msg.id)}" title="Aynı modelle yeniden üret">↻ Yeniden Üret</button>
          <button class="msg-act-btn cross-check-btn" data-verify-mid="${escapeHtml(msg.id)}" data-verify-prov="${altProv}" title="Bu cevabı ${altLabel} ile teknik ve matematiksel olarak doğrulat">🔍 ${altLabel} ile Doğrula</button>
          <button class="msg-act-btn" data-del-mid="${escapeHtml(msg.id)}" title="Mesajı Sil">🗑 Sil</button>
        </div>
      `;
    }
  }

  const rawText = String(msg.content || "");
  const lineCount = rawText ? rawText.split("\n").length : 0;
  const isCollapsible =
    !isStreaming &&
    Boolean(msg.id) &&
    (isUser ? rawText.length > 260 || lineCount > 5 : rawText.length > 360 || lineCount > 6);
  const defaultCollapsed = isUser && (rawText.length > 420 || lineCount > 7);
  const isCollapsed =
    isCollapsible &&
    (state.collapsedMsgIds.has(msg.id) ||
      (defaultCollapsed && !state.expandedMsgIds.has(msg.id)));

  const headerCollapseBtn = isCollapsible
    ? `<button class="msg-collapse-chip" data-toggle-collapse-mid="${escapeHtml(msg.id)}" title="${
        isCollapsed ? "Mesajı aşağıya doğru aç" : "Mesajı daralt"
      }">${isCollapsed ? "▾ Aç" : "▴ Daralt"}</button>`
    : "";

  const footerExpandBtn = isCollapsed
    ? `<button class="msg-expand-bar" data-toggle-collapse-mid="${escapeHtml(msg.id)}">▾ Tamamını Göster (${lineCount} satır)</button>`
    : "";

  return `
    ${handoffBanner}
    <article class="msg-card ${isUser ? "user" : `assistant ${escapeHtml(prov)}`}" data-msgid="${escapeHtml(msg.id || "")}">
      <div class="msg-header">
        <div class="msg-author">${authorHtml}</div>
        <div class="msg-header-right">
          ${headerCollapseBtn}
          <span>${formatTime(msg.created_at)}</span>
        </div>
      </div>
      ${attHtml}
      <div class="msg-content ${isCollapsed ? "is-collapsed" : ""}">${bodyHtml}</div>
      ${footerExpandBtn}
      ${toolsHtml}
      ${filesHtml}
      ${actionsHtml}
    </article>
  `;
}

function buildAgentStepsHtml(msg, isStreaming) {
  if (!msg.tool_events || !msg.tool_events.length) return "";
  const toolLabelMap = {
    read_file: "Dosya okunuyor",
    write_file: "Dosya yazılıyor",
    edit_file: "Dosya düzenleniyor",
    replace_file_content: "Dosya güncelleniyor",
    multi_replace_file_content: "Dosya güncelleniyor",
    run_command: "Komut çalıştırılıyor",
    command_execution: "Komut çalıştırılıyor",
    file_change: "Dosya değiştirildi",
    grep_search: "Kodda arama yapılıyor",
    find_by_name: "Dosya aranıyor",
    list_dir: "Klasör inceleniyor",
    search_web: "Web araması yapılıyor",
    web_search: "Web araması yapılıyor",
    agent_thought: "Planlanıyor",
    thinking: "Düşünülüyor",
    tool_call: "Araç çalıştırılıyor",
  };
  const rows = msg.tool_events
    .map((t, idx) => {
      const rawName = String(t.name || "işlem");
      const niceLabel = toolLabelMap[rawName.toLowerCase()] || rawName;
      const isLastActive = isStreaming && idx === msg.tool_events.length - 1;
      const badge = isLastActive ? "⏳" : `${idx + 1}.`;
      const summary = t.summary ? `<span class="agent-step-summary">${escapeHtml(t.summary)}</span>` : "";
      return `<div class="agent-step-item ${isLastActive ? "active" : ""}"><span class="agent-step-num">${badge}</span><span class="agent-step-label">${escapeHtml(niceLabel)}</span>${summary}</div>`;
    })
    .join("");
  const shouldOpen = isStreaming || msg.tool_events.length <= 6;
  const headText = isStreaming
    ? `⚡ Çalışıyor — ${msg.tool_events.length}. adım işleniyor...`
    : `⚡ ${msg.tool_events.length} adım sırayla tamamlandı`;
  return `
    <details class="agent-steps-box" ${shouldOpen ? "open" : ""}>
      <summary>${headText}</summary>
      <div class="agent-steps-list">${rows}</div>
    </details>
  `;
}

function scheduleStreamingMessageDom(msg) {
  state._streamPendingMsg = msg;
  if (state._streamRenderTimer) return;
  state._streamRenderTimer = setTimeout(() => {
    state._streamRenderTimer = null;
    const target = state._streamPendingMsg;
    state._streamPendingMsg = null;
    if (target) updateStreamingMessageDom(target);
  }, 75);
}

function updateStreamingMessageDom(msg) {
  const card = document.querySelector(`.msg-card[data-msgid="${CSS.escape(msg.id)}"] .msg-content`);
  if (card) {
    card.innerHTML = renderMarkdown(msg.content);
    const sc = document.getElementById("messagesScroll");
    const nearBottom = sc.scrollHeight - sc.scrollTop - sc.clientHeight < 180;
    if (nearBottom) sc.scrollTop = sc.scrollHeight;
  } else {
    renderMessages(true);
  }
}

function updateStreamingToolsDom(msg) {
  const article = document.querySelector(`.msg-card[data-msgid="${CSS.escape(msg.id)}"]`);
  if (!article) return;
  const html = buildAgentStepsHtml(msg, true);
  const existing = article.querySelector(".agent-steps-box");
  if (existing) {
    existing.outerHTML = html;
  } else {
    const contentEl = article.querySelector(".msg-content");
    if (contentEl) contentEl.insertAdjacentHTML("afterend", html);
  }
  const sc = document.getElementById("messagesScroll");
  if (sc && sc.scrollHeight - sc.scrollTop - sc.clientHeight < 200) {
    sc.scrollTop = sc.scrollHeight;
  }
}

// ------------------------------------------------------------------
// Flows: Start New Chat vs Start New Project (Agent)
// ------------------------------------------------------------------
function startNewChatFlow() {
  saveCurrentThreadDraft();
  state.activeThread = null;
  state.messages = [];
  state.selectedMode = "chat";
  state.selectedProjectName = null;
  state.selectedProjectPath = null;
  closeDiffDrawer();
  document.getElementById("composerWrap").classList.remove("hidden");
  restoreThreadDraft("__new__");
  renderSidebarList();
  renderTopbar();
  renderComposerState();
  renderMessages();
  updateContextTokenCounter();
  document.getElementById("promptInput").focus();
}

function startNewProjectFlow() {
  openProjectModal(null);
}

async function ensureActiveThread() {
  if (state.activeThread) return state.activeThread;
  const data = await apiFetch("/api/threads", {
    method: "POST",
    body: {
      title: "Yeni Sohbet",
      mode: state.selectedMode,
      project_path: state.selectedProjectPath,
      project_name: state.selectedProjectName,
      active_provider: state.selectedProvider,
      active_model: state.selectedModel,
      reasoning_effort: state.selectedEffort,
      handoff_strategy: state.selectedStrategy,
    },
  });
  state.activeThread = data.thread;
  upsertThreadInList(data.thread);
  renderSidebarList();
  renderTopbar();
  return data.thread;
}

// ------------------------------------------------------------------
// Attachments + MarkItDown / Docling Plugin Helpers
// ------------------------------------------------------------------
function formatBytes(bytes) {
  if (!bytes) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function renderPluginToolbar() {
  document.querySelectorAll(".plugin-pill").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.plugin === state.activePlugin);
  });
  const hint = document.getElementById("pluginStatusHint");
  if (!hint) return;
  if (state.activePlugin === "markitdown") {
    hint.textContent = "PDF/PPTX/DOCX/Excel/ZIP → hızlı .md dönüştürme aktif";
  } else if (state.activePlugin === "docling") {
    hint.textContent = "Akademik PDF/tablo/formül → Docling .md dönüştürme aktif";
  } else {
    hint.textContent = "";
  }
}

function renderPendingAttachments() {
  const strip = document.getElementById("attachmentStrip");
  if (!strip) return;
  if (!state.pendingAttachments.length) {
    strip.classList.add("hidden");
    strip.innerHTML = "";
    return;
  }
  strip.classList.remove("hidden");
  strip.innerHTML = state.pendingAttachments
    .map((a) => {
      if (a._converting) {
        return `<div class="att-chip converting">⏳ <span>${escapeHtml(a.name)}</span> <span style="color:#93c5fd;font-size:11px;">${escapeHtml(a._converting)} dönüştürüyor...</span></div>`;
      }
      if (a.converted && a.md_name) {
        const tok = a.estimated_tokens ? `~${a.estimated_tokens} tok` : "";
        return `
          <div class="att-chip converted" title="Orijinal: ${escapeHtml(a.name)} (${formatBytes(a.size_bytes)}) → Markdown: ${formatBytes(a.md_size_bytes)}">
            <span>⚡</span>
            <span><b>${escapeHtml(a.md_name)}</b></span>
            <span class="att-badge">${escapeHtml(a.converter)} ✓ ${tok}</span>
            <button class="att-action-btn preview-md-btn" data-uid="${escapeHtml(a.id)}" title="Markdown İçeriğini Gör">👁</button>
            <button class="att-action-btn remove-att-btn" data-uid="${escapeHtml(a.id)}" title="Kaldır">✕</button>
          </div>
        `;
      }
      const thumb =
        a.kind === "image"
          ? `<img class="att-thumb" src="/api/uploads/${escapeHtml(a.id)}/file" alt="" />`
          : `<span>📄</span>`;
      const errNote = a.error
        ? `<span style="color:#fca5a5;font-size:10.5px;" title="${escapeHtml(a.error)}">⚠</span>`
        : "";
      return `
        <div class="att-chip">
          ${thumb}
          <span>${escapeHtml(a.name)}</span>
          <span style="color:var(--text-muted);font-size:10.5px;">(${formatBytes(a.size_bytes)})</span>
          ${errNote}
          <button class="att-action-btn remove-att-btn" data-uid="${escapeHtml(a.id)}" title="Kaldır">✕</button>
        </div>
      `;
    })
    .join("");
}

async function uploadSelectedFiles(fileList) {
  const files = Array.from(fileList || []);
  if (!files.length) return;

  const ownerKey = getCurrentDraftKey();
  const activePluginAtStart = state.activePlugin;

  // Show temporary uploading placeholders for all files immediately
  const currentList = [...getThreadAttachmentsRef(ownerKey)];
  const entries = files.map((f, idx) => {
    const tid = `tmp-${Date.now()}-${idx}`;
    currentList.push({
      id: tid,
      name: f.name,
      _converting: activePluginAtStart === "raw" ? "Yükleniyor" : activePluginAtStart,
    });
    return { file: f, tempId: tid };
  });
  setThreadAttachments(ownerKey, currentList);

  // Upload & convert progressively file-by-file so each chip turns green as soon as THAT file finishes!
  for (const { file, tempId } of entries) {
    try {
      const fd = new FormData();
      fd.append("converter", activePluginAtStart);
      fd.append("file", file, file.name);
      const res = await fetch(`/api/uploads?converter=${encodeURIComponent(activePluginAtStart)}`, {
        method: "POST",
        body: fd,
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Dosya yüklenemedi");

      const list = [...getThreadAttachmentsRef(ownerKey)];
      const idx = list.findIndex((x) => x.id === tempId);
      const uploaded = (data.attachments || [])[0];
      if (uploaded) {
        if (idx >= 0) list[idx] = uploaded;
        else list.push(uploaded);
      } else if (idx >= 0) {
        list.splice(idx, 1);
      }
      setThreadAttachments(ownerKey, list);
    } catch (err) {
      const cleaned = getThreadAttachmentsRef(ownerKey).filter((x) => x.id !== tempId);
      setThreadAttachments(ownerKey, cleaned);
      alert(`Dosya yükleme hatası (${file.name}): ${err.message}`);
    }
  }
}

async function applyPluginToPendingAttachments(pluginEngine) {
  state.activePlugin = pluginEngine;
  renderPluginToolbar();

  const ownerKey = getCurrentDraftKey();
  const targets = getThreadAttachmentsRef(ownerKey).filter((a) => !a._converting && a.convertible);
  if (!targets.length) return;

  for (const item of targets) {
    if (pluginEngine === "raw" && !item.converted) continue;
    if (item.converted && item.converter === pluginEngine) continue;
    item._converting = pluginEngine === "raw" ? "Ham" : pluginEngine;
  }
  if (getCurrentDraftKey() === ownerKey) renderPendingAttachments();

  for (const item of targets) {
    try {
      const data = await apiFetch(`/api/uploads/${item.id}/convert`, {
        method: "POST",
        body: { engine: pluginEngine },
      });
      const list = [...getThreadAttachmentsRef(ownerKey)];
      const idx = list.findIndex((x) => x.id === item.id);
      if (idx >= 0) list[idx] = data.attachment;
      setThreadAttachments(ownerKey, list);
    } catch (err) {
      item._converting = null;
      item.error = err.message;
      if (getCurrentDraftKey() === ownerKey) renderPendingAttachments();
    }
  }
}

async function openMarkdownPreview(uploadId) {
  try {
    const data = await apiFetch(`/api/uploads/${uploadId}/markdown`);
    document.getElementById("mdPreviewBody").textContent = data.markdown || "";
    document.getElementById("mdPreviewModal").classList.remove("hidden");
  } catch (err) {
    alert(`Önizleme açılamadı: ${err.message}`);
  }
}

async function runCompact(focusNote = "", useAi = true) {
  if (!state.activeThread || !state.messages.length) {
    alert("Sıkıştırılacak bir sohbet mesajı bulunmuyor.");
    return;
  }
  const btn = document.getElementById("btnCompactThread");
  const prevText = btn ? btn.textContent : "";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "🗜️ Sıkıştırılıyor...";
  }
  try {
    const data = await apiFetch(`/api/threads/${state.activeThread.id}/compact`, {
      method: "POST",
      body: {
        use_ai: useAi,
        provider: state.selectedProvider === "gemini" ? "gemini" : "gemini",
        focus_note: focusNote || null,
      },
    });
    if (data.thread) {
      state.activeThread = data.thread;
      upsertThreadInList(data.thread);
    }
    if (data.system_message && !state.messages.find((m) => m.id === data.system_message.id)) {
      state.messages.push(data.system_message);
    }
    renderMessages(true);
    renderTopbar();
    renderSidebarList();
  } catch (err) {
    alert(`/compact hatası: ${err.message}`);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevText || "🗜️ /compact";
    }
  }
}

async function sendMessage(overrideText = null, overrideProvider = null) {
  const hasOverride = typeof overrideText === "string";
  const input = document.getElementById("promptInput");
  let text = hasOverride ? overrideText.trim() : input.value.trim();
  const readyAtts = hasOverride ? [] : state.pendingAttachments.filter((a) => !a._converting);
  if (!text && !readyAtts.length) return;
  ensureNotificationPermission();

  // Hide slash menu if open
  const slashMenu = document.getElementById("slashMenu");
  if (slashMenu) slashMenu.classList.add("hidden");

  // Slash command: /compact [optional focus note] or /compact local
  if (/^\/compact(\s|$)/i.test(text) && !readyAtts.length) {
    const arg = text.replace(/^\/compact\s*/i, "").trim();
    const isLocal = /^local$/i.test(arg);
    if (!hasOverride) {
      input.value = "";
      input.style.height = "auto";
    }
    await runCompact(isLocal ? "" : arg, !isLocal);
    return;
  }

  // Personal /slash prompt templates expansion
  if (text.startsWith("/") && state.templates.length) {
    const firstWord = text.split(/\s+/)[0].toLowerCase();
    const matched = state.templates.find((t) => t.cmd.toLowerCase() === firstWord);
    if (matched) {
      const rest = text.slice(firstWord.length).trim();
      text = rest ? `${matched.prompt}\n\n${rest}` : matched.prompt;
    }
  }

  if (state.pendingAttachments.some((a) => a._converting) && !hasOverride) {
    alert("Dosya dönüştürme işlemi henüz devam ediyor, lütfen 1-2 saniye bekleyin.");
    return;
  }

  // Schedule Mode: save message/agent task to fire automatically at chosen time
  if (state.scheduleMode && !hasOverride) {
    const dtInput = document.getElementById("scheduleDateTimeInput");
    const rawDt = dtInput ? dtInput.value : "";
    const targetMs = rawDt ? new Date(rawDt).getTime() : 0;
    if (!targetMs || Number.isNaN(targetMs) || targetMs <= Date.now() + 5000) {
      alert("Lütfen şu andan ileri bir tarih ve saat seçin.");
      return;
    }
    const attIds = readyAtts.map((a) => a.id);
    const draftKeyBeforeSend = getCurrentDraftKey();
    input.value = "";
    input.style.height = "auto";
    state.pendingAttachments = [];
    delete state.draftsByThread[draftKeyBeforeSend];
    renderPendingAttachments();
    try {
      const thread = await ensureActiveThread();
      const useMulti = state.multiSendMode && state.multiSendProviders.length >= 2;
      const multiModels = {};
      const multiEfforts = {};
      if (useMulti) {
        for (const p of state.multiSendProviders) {
          const pref = state.providerPrefs[p] || {};
          const cat = state.catalogs[p] || {};
          multiModels[p] = pref.model || cat.default_model || null;
          multiEfforts[p] = pref.effort || cat.default_effort || null;
        }
      }
      await apiFetch(`/api/threads/${thread.id}/schedules`, {
        method: "POST",
        body: {
          content: text,
          provider: state.selectedProvider,
          model: state.selectedModel,
          reasoning_effort: state.selectedEffort,
          mode: state.selectedMode,
          project_path: state.selectedProjectPath,
          handoff_strategy: state.selectedStrategy,
          attachment_ids: attIds,
          approval_policy: state.approvalPolicy || "auto",
          scheduled_for: targetMs,
          multi_providers: useMulti ? state.multiSendProviders : [],
          multi_models: multiModels,
          multi_efforts: multiEfforts,
        },
      });
      state.scheduleMode = false;
      renderFeatureBars();
      await loadScheduledTasks(thread.id);
    } catch (err) {
      alert(`Zamanlama hatası: ${err.message}`);
      input.value = text;
      state.pendingAttachments = readyAtts;
      renderPendingAttachments();
    }
    return;
  }

  // Multi-Send Mode: send same message to 2-3 selected AIs in parallel!
  if (state.multiSendMode && !hasOverride && state.multiSendProviders.length >= 2) {
    const attIds = readyAtts.map((a) => a.id);
    const draftKeyBeforeSend = getCurrentDraftKey();
    input.value = "";
    input.style.height = "auto";
    state.pendingAttachments = [];
    delete state.draftsByThread[draftKeyBeforeSend];
    renderPendingAttachments();

    // Optimistic UI for Multi-Send too
    const optMultiBase = `optm-${Date.now()}`;
    state.messages.push({
      id: `${optMultiBase}-u`,
      role: "user",
      content: text || "Ekli dosyaları incele ve değerlendir.",
      attachments: readyAtts,
      created_at: Date.now(),
      _optimistic: true,
    });
    for (const p of state.multiSendProviders) {
      state.messages.push({
        id: `${optMultiBase}-${p}`,
        role: "assistant",
        content: "",
        provider: p,
        created_at: Date.now(),
        _optimistic: true,
      });
    }
    const prevMultiTid = state.activeThread?.id || "__optimistic__";
    state.activeThreadIds.add(prevMultiTid);
    renderMessages(true);
    updateRunningUi();

    try {
      const thread = await ensureActiveThread();
      state.activeThreadIds.delete("__optimistic__");
      state.activeThreadIds.add(thread.id);
      const modelsMap = {};
      const effortsMap = {};
      for (const p of state.multiSendProviders) {
        const pref = state.providerPrefs[p] || {};
        const cat = state.catalogs[p] || {};
        modelsMap[p] = pref.model || cat.default_model || null;
        effortsMap[p] = pref.effort || cat.default_effort || null;
      }
      await apiFetch(`/api/threads/${thread.id}/messages/multi`, {
        method: "POST",
        body: {
          content: text,
          providers: state.multiSendProviders,
          models: modelsMap,
          efforts: effortsMap,
          mode: state.selectedMode,
          project_path: state.selectedProjectPath,
          handoff_strategy: state.selectedStrategy,
          attachment_ids: attIds,
          approval_policy: state.approvalPolicy || "auto",
        },
      });
    } catch (err) {
      state.messages = state.messages.filter((m) => !m._optimistic);
      state.activeThreadIds.delete(prevMultiTid);
      state.activeThreadIds.delete("__optimistic__");
      renderMessages(false);
      updateRunningUi();
      alert(`Çoklu gönderim hatası: ${err.message}`);
      input.value = text;
      state.pendingAttachments = readyAtts;
      renderPendingAttachments();
    }
    return;
  }

  // Autopilot Mode: generate 3-5 phase plan first (never executes until user approves!)
  if (state.autopilotMode && !hasOverride) {
    const draftKeyBeforePlan = getCurrentDraftKey();
    input.value = "";
    input.style.height = "auto";
    state.pendingAttachments = [];
    delete state.draftsByThread[draftKeyBeforePlan];
    renderPendingAttachments();
    const ok = await generateAutopilotPlanFromComposer(text, readyAtts);
    if (!ok) {
      input.value = text;
      state.pendingAttachments = readyAtts;
      renderPendingAttachments();
    }
    return;
  }

  const targetProv = overrideProvider || state.selectedProvider;
  if (overrideProvider && overrideProvider !== state.selectedProvider) {
    state.selectedProvider = overrideProvider;
    syncModelAndEffortForProvider(overrideProvider);
    renderComposerState();
    renderQuotas();
  }

  const attIds = readyAtts.map((a) => a.id);
  const draftKeyBeforeSend = getCurrentDraftKey();
  if (!hasOverride) {
    input.value = "";
    input.style.height = "auto";
    state.pendingAttachments = [];
    delete state.draftsByThread[draftKeyBeforeSend];
    renderPendingAttachments();
  }

  // Optimistic UI: render user message + AI thinking bubble IMMEDIATELY (0ms latency)
  // so the prompt never "disappears into thin air" while the request starts!
  const optIdBase = `opt-${Date.now()}`;
  const optUserMsg = {
    id: `${optIdBase}-u`,
    role: "user",
    content: text || "Ekli dosyaları incele ve değerlendir.",
    attachments: readyAtts,
    created_at: Date.now(),
    _optimistic: true,
  };
  const optAsstMsg = {
    id: `${optIdBase}-a`,
    role: "assistant",
    content: "",
    provider: targetProv,
    model: state.selectedModel,
    reasoning_effort: state.selectedEffort,
    created_at: Date.now(),
    _optimistic: true,
  };
  state.messages.push(optUserMsg, optAsstMsg);
  const prevActiveTid = state.activeThread?.id || "__optimistic__";
  state.activeThreadIds.add(prevActiveTid);
  renderMessages(true);
  updateRunningUi();

  try {
    const thread = await ensureActiveThread();
    state.activeThreadIds.delete("__optimistic__");
    state.activeThreadIds.add(thread.id);
    const resp = await apiFetch(`/api/threads/${thread.id}/messages`, {
      method: "POST",
      body: {
        content: text,
        provider: targetProv,
        model: state.selectedModel,
        reasoning_effort: state.selectedEffort,
        mode: state.selectedMode,
        project_path: state.selectedProjectPath,
        handoff_strategy: state.selectedStrategy,
        attachment_ids: attIds,
        approval_policy: state.approvalPolicy || "auto",
      },
    });
    // Also reconcile from HTTP response in case WebSocket turn_started was delayed/missed
    if (resp && resp.user_message && resp.assistant_message && state.activeThread?.id === thread.id) {
      state.messages = state.messages.filter((m) => !m._optimistic);
      if (!state.messages.find((m) => m.id === resp.user_message.id)) {
        state.messages.push(resp.user_message);
      }
      if (!state.messages.find((m) => m.id === resp.assistant_message.id)) {
        state.messages.push(resp.assistant_message);
      }
      renderMessages(true);
      updateRunningUi();
    }
  } catch (err) {
    state.messages = state.messages.filter((m) => !m._optimistic);
    state.activeThreadIds.delete(prevActiveTid);
    state.activeThreadIds.delete("__optimistic__");
    renderMessages(false);
    updateRunningUi();
    alert(`Mesaj gönderilemedi: ${err.message}`);
    if (!hasOverride) {
      input.value = text;
      state.pendingAttachments = readyAtts;
      renderPendingAttachments();
    }
  }
}

// ------------------------------------------------------------------
// Live Diff Drawer
// ------------------------------------------------------------------
async function refreshDiff() {
  if (!state.activeThread || state.selectedMode !== "agent") return;
  try {
    const data = await apiFetch(`/api/threads/${state.activeThread.id}/diff`);
    const files = data.files || [];
    document.getElementById("diffCountBadge").textContent = String(files.length);
    document.getElementById("diffEngineLabel").textContent =
      data.engine === "git"
        ? `Git (${data.branch || "HEAD"})`
        : "Yerel Snapshot Karşılaştırması";

    const filesEl = document.getElementById("diffFilesList");
    if (!files.length) {
      filesEl.innerHTML = `<div style="font-size:12px;color:var(--text-muted);padding:6px;">Henüz dosya değişikliği yok.</div>`;
    } else {
      filesEl.innerHTML = files
        .map((f) => {
          const sym = f.status === "added" ? "+" : f.status === "deleted" ? "-" : "~";
          const stats =
            f.additions || f.deletions
              ? `<span style="color:#86efac">+${f.additions}</span> <span style="color:#fca5a5">-${f.deletions}</span>`
              : `<span>${escapeHtml(f.status)}</span>`;
          return `<div class="diff-file-row"><span>${sym} ${escapeHtml(f.path)}</span><span>${stats}</span></div>`;
        })
        .join("");
    }

    const diffEl = document.getElementById("diffContent");
    if (!data.unified_diff) {
      diffEl.innerHTML = `<div style="color:var(--text-muted);padding:12px;">Satır farkı bulunmuyor.</div>`;
    } else {
      diffEl.innerHTML = data.unified_diff
        .split("\n")
        .map((ln) => {
          let cls = "";
          if (ln.startsWith("+++") || ln.startsWith("---")) cls = "hdr";
          else if (ln.startsWith("@@")) cls = "hunk";
          else if (ln.startsWith("+")) cls = "add";
          else if (ln.startsWith("-")) cls = "del";
          return `<div class="diff-line ${cls}">${escapeHtml(ln)}</div>`;
        })
        .join("");
    }
  } catch (_e) {
    // ignore diff errors silently
  }
}

function closeDiffDrawer() {
  state.diffOpen = false;
  document.getElementById("diffDrawer").classList.add("hidden");
}

// ------------------------------------------------------------------
// Modals: Health, Folder Picker, Summary
// ------------------------------------------------------------------
async function loadUpdateStatus(checkRemote = false) {
  try {
    const st = await apiFetch("/api/update/status");
    const badge = document.getElementById("updateVersionBadge");
    if (badge) badge.textContent = `v${st.version || "1.0.0"}`;
    const repoInp = document.getElementById("updateRepoInput");
    if (repoInp && !repoInp.value) repoInp.value = st.repo || "";
    const tokInp = document.getElementById("updateTokenInput");
    if (tokInp) {
      tokInp.placeholder = st.has_token
        ? "Token kayıtlı (değiştirmek için yenisini girin)"
        : "GitHub Token (sadece gizli repo için)";
    }
  } catch {
    // ignore
  }
  if (checkRemote) {
    await checkForAppUpdate(true);
  }
}

async function checkForAppUpdate(silent = false) {
  const statusEl = document.getElementById("updateStatusText");
  const applyBtn = document.getElementById("btnApplyUpdate");
  const bannerBtn = document.getElementById("btnUpdateBanner");
  if (!silent && statusEl) {
    statusEl.textContent = "GitHub üzerinden son sürüm kontrol ediliyor...";
  }
  try {
    const res = await apiFetch("/api/update/check");
    if (!res.ok) {
      if (!silent && statusEl) {
        statusEl.textContent = res.error || "Güncelleme kontrol edilemedi.";
      }
      if (applyBtn) applyBtn.classList.add("hidden");
      if (bannerBtn) bannerBtn.classList.add("hidden");
      return res;
    }
    if (res.update_available) {
      const notes = res.notes ? ` — ${res.notes}` : "";
      if (statusEl) {
        statusEl.innerHTML = `<span style="color:#86efac;font-weight:600;">✨ Yeni sürüm hazır: v${escapeHtml(res.latest_version)}</span>${escapeHtml(notes)}`;
      }
      if (applyBtn) {
        applyBtn.textContent = `⬆ v${res.latest_version} Sürümüne Güncelle`;
        applyBtn.classList.remove("hidden");
      }
      if (bannerBtn) {
        bannerBtn.textContent = `⬆ Güncelle (v${res.latest_version})`;
        bannerBtn.title = `Yeni sürüm v${res.latest_version}${notes}`;
        bannerBtn.classList.remove("hidden");
      }
    } else {
      if (!silent && statusEl) {
        statusEl.innerHTML = `<span style="color:#93c5fd;">✓ Uygulama güncel (v${escapeHtml(res.current_version)}).</span>`;
      }
      if (applyBtn) applyBtn.classList.add("hidden");
      if (bannerBtn) bannerBtn.classList.add("hidden");
    }
    return res;
  } catch (err) {
    if (!silent && statusEl) {
      statusEl.textContent = `Kontrol hatası: ${err.message}`;
    }
    return null;
  }
}

async function applyAppUpdate() {
  if (!confirm("Uygulama GitHub'daki son sürüme güncellenip otomatik yeniden başlatılacak.\nSohbet geçmişiniz (data/) korunur. Devam edilsin mi?")) {
    return;
  }
  const applyBtn = document.getElementById("btnApplyUpdate");
  const bannerBtn = document.getElementById("btnUpdateBanner");
  const statusEl = document.getElementById("updateStatusText");
  if (applyBtn) {
    applyBtn.disabled = true;
    applyBtn.textContent = "⏳ Güncelleniyor...";
  }
  if (bannerBtn) {
    bannerBtn.disabled = true;
    bannerBtn.textContent = "⏳ Güncelleniyor...";
  }
  if (statusEl) statusEl.textContent = "Güncel dosyalar indiriliyor ve uygulanıyor...";
  try {
    const res = await apiFetch("/api/update/apply", { method: "POST" });
    if (statusEl) {
      statusEl.innerHTML = `<span style="color:#86efac;">✓ v${escapeHtml(res.new_version)} yüklendi (${res.updated_files_count} dosya). Sunucu yeniden başlatılıyor...</span>`;
    }
    setTimeout(() => {
      window.location.reload();
    }, 3200);
  } catch (err) {
    alert(`Güncelleme hatası: ${err.message}`);
    if (applyBtn) {
      applyBtn.disabled = false;
      applyBtn.textContent = "⬆ Şimdi Güncelle";
    }
    if (bannerBtn) {
      bannerBtn.disabled = false;
      bannerBtn.textContent = "⬆ Güncelle";
    }
  }
}

async function openHealthModal() {
  await loadHealth();
  const container = document.getElementById("healthCardsContainer");
  container.innerHTML = state.providersHealth
    .map((p) => {
      const badge = p.installed
        ? `<span style="color:#4ade80;font-weight:700;">● Hazır</span>`
        : `<span style="color:#fbbf24;font-weight:700;">● Kurulum Gerekli</span>`;
      return `
        <div class="provider-health-card">
          <div style="display:flex;justify-content:space-between;align-items:center;">
            <span class="ai-pill ${escapeHtml(p.provider)}" style="font-size:12.5px;padding:3px 10px;">
              ${escapeHtml(p.label)}
            </span>
            ${badge}
          </div>
          <div style="font-size:12.5px;color:var(--text-secondary);">${escapeHtml(p.note || "")}</div>
          ${
            p.executable
              ? `<div style="font-size:11.5px;font-family:Consolas,monospace;color:var(--text-muted);">Yol: ${escapeHtml(p.executable)}</div>`
              : ""
          }
          ${
            !p.installed && p.install_command
              ? `<div style="background:var(--bg-root);padding:8px 10px;border-radius:7px;border:1px solid var(--border);display:flex;justify-content:space-between;align-items:center;gap:8px;">
                  <code style="font-family:Consolas,monospace;font-size:12px;color:#93c5fd;">${escapeHtml(p.install_command)}</code>
                  <button class="btn btn-sm copy-cmd-btn" data-cmd="${escapeHtml(p.install_command)}">Kopyala</button>
                 </div>`
              : ""
          }
          <div style="display:flex;gap:6px;align-items:center;margin-top:2px;">
            <input
              type="text"
              class="search-input custom-bin-input"
              data-prov="${escapeHtml(p.provider)}"
              value="${escapeHtml(p.custom_path || "")}"
              placeholder="Özel çalıştırılabilir dosya yolu (isteğe bağlı)"
              style="font-size:12px;padding:5px 8px;"
            />
            <button class="btn btn-sm save-bin-btn" data-prov="${escapeHtml(p.provider)}">Kaydet</button>
          </div>
        </div>
      `;
    })
    .join("");
  document.getElementById("healthModal").classList.remove("hidden");
  loadUpdateStatus(false);
}

async function openFolderModal(initialPath) {
  const startPath =
    initialPath !== undefined ? initialPath : state.selectedProjectPath || "";
  await navigateFolderBrowser(startPath);
  document.getElementById("folderModal").classList.remove("hidden");
}

async function navigateFolderBrowser(targetPath = "") {
  const data = await apiFetch(`/api/fs/list?path=${encodeURIComponent(targetPath)}`);
  state.folderBrowserCurrent = data.current;
  document.getElementById("folderCurrentInput").value = data.current;
  document.getElementById("btnUpFolder").dataset.parent = data.parent || "";

  document.getElementById("folderShortcuts").innerHTML = (data.shortcuts || [])
    .map(
      (s) =>
        `<button class="btn btn-sm folder-shortcut-btn" data-path="${escapeHtml(s.path)}">📁 ${escapeHtml(s.label)}</button>`
    )
    .join("");

  const dirList = document.getElementById("folderDirList");
  if (!data.directories.length) {
    dirList.innerHTML = `<div style="padding:14px;color:var(--text-muted);font-size:12.5px;">Alt klasör bulunmuyor.</div>`;
  } else {
    dirList.innerHTML = data.directories
      .map(
        (d) =>
          `<div class="dir-row" data-path="${escapeHtml(d.path)}">📁 <span>${escapeHtml(d.name)}</span></div>`
      )
      .join("");
  }
}

function updateSidebarTabUi() {
  // Unified ChatGPT-style sidebar (no tabs)
}

// ------------------------------------------------------------------
// Themes, Font Size, Templates, Projects, Export, Voice, Cmd Palette
// ------------------------------------------------------------------
function applyAppearance(theme = state.theme, fontSize = state.fontSize) {
  state.theme = theme || "charcoal";
  state.fontSize = fontSize || "md";
  localStorage.setItem("aihub_theme", state.theme);
  localStorage.setItem("aihub_fontsize", state.fontSize);
  document.documentElement.setAttribute("data-theme", state.theme);
  document.documentElement.setAttribute("data-fontsize", state.fontSize);

  document.querySelectorAll(".theme-chip").forEach((el) => {
    el.classList.toggle("active", el.dataset.theme === state.theme);
  });
  document.querySelectorAll(".font-size-btn").forEach((el) => {
    el.classList.toggle("active", el.dataset.fontsize === state.fontSize);
  });
}

async function loadTemplates() {
  try {
    const data = await apiFetch("/api/templates");
    state.templates = data.templates || [];
    renderTemplatesList();
  } catch {
    state.templates = [];
  }
}

function renderTemplatesList() {
  const el = document.getElementById("templatesList");
  if (!el) return;
  if (!state.templates.length) {
    el.innerHTML = `<div style="font-size:12px;color:var(--text-muted);">Henüz kısayol şablonu yok.</div>`;
    return;
  }
  el.innerHTML = state.templates
    .map(
      (t, idx) => `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:5px 8px;border-radius:7px;background:var(--bg-root);border:1px solid var(--border);font-size:12px;">
        <div style="min-width:0;flex:1;">
          <span class="slash-cmd">${escapeHtml(t.cmd)}</span>
          <span style="color:var(--text-secondary);margin-left:6px;">${escapeHtml(t.prompt.slice(0, 75))}${t.prompt.length > 75 ? "…" : ""}</span>
        </div>
        <button class="row-icon-btn del-tpl-btn" data-tpl-idx="${idx}" title="Sil">✕</button>
      </div>
    `
    )
    .join("");
}

function renderSlashMenu(rawInput) {
  const menu = document.getElementById("slashMenu");
  if (!menu) return;
  if (!rawInput.startsWith("/") || rawInput.includes(" ")) {
    menu.classList.add("hidden");
    return;
  }
  const q = rawInput.toLowerCase();
  const builtIn = [
    { cmd: "/compact", prompt: "Sohbeti özetleyip bağlam penceresini sıkıştır (token tasarrufu)" },
    { cmd: "/compact local", prompt: "0 token ile hızlı yerel bağlam sıkıştırma" },
  ];
  const all = [...builtIn, ...state.templates].filter((x) =>
    x.cmd.toLowerCase().startsWith(q)
  );
  if (!all.length) {
    menu.classList.add("hidden");
    return;
  }
  menu.innerHTML = all
    .map(
      (x) => `
      <div class="slash-item" data-slash-cmd="${escapeHtml(x.cmd)}">
        <span class="slash-cmd">${escapeHtml(x.cmd)}</span>
        <span style="color:var(--text-secondary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(x.prompt)}</span>
      </div>
    `
    )
    .join("");
  menu.classList.remove("hidden");
}

function openProjectModal(projectObj = null) {
  state.editingProjectId = projectObj ? projectObj.id : null;
  document.getElementById("projectModalTitle").textContent = projectObj
    ? `📝 Proje Ayarları — ${projectObj.name}`
    : "📂 Yeni Proje / Ders Klasörü";
  document.getElementById("projNameInput").value = projectObj ? projectObj.name || "" : "";
  document.getElementById("projPathInput").value = projectObj ? projectObj.path || "" : "";
  document.getElementById("projInstructionsInput").value = projectObj
    ? projectObj.custom_instructions || ""
    : "";
  const delBtn = document.getElementById("btnDeleteProject");
  if (delBtn) delBtn.classList.toggle("hidden", !projectObj || !projectObj.id);
  document.getElementById("projectModal").classList.remove("hidden");
  document.getElementById("projNameInput").focus();
}

function openMoveProjectModal(threadId) {
  state.movingThreadId = threadId;
  const listEl = document.getElementById("moveProjectList");
  const t = state.threads.find((x) => x.id === threadId);
  const currentProj = (t?.project_name || "").toLowerCase();

  let html = `
    <button class="btn" style="justify-content:flex-start;" data-assign-proj="" data-assign-path="">
      💬 Projeden Çıkar (Yakın zamanlılara taşı)
    </button>
  `;
  for (const p of state.projects) {
    const isCurrent = p.name.toLowerCase() === currentProj;
    html += `
      <button class="btn ${isCurrent ? "btn-primary" : ""}" style="justify-content:flex-start;" data-assign-proj="${escapeHtml(p.name)}" data-assign-path="${escapeHtml(p.path || "")}">
        📂 ${escapeHtml(p.name)} ${isCurrent ? " (Mevcut)" : ""}
      </button>
    `;
  }
  listEl.innerHTML = html;
  document.getElementById("moveProjectModal").classList.remove("hidden");
}

function exportThreadMarkdown() {
  if (!state.activeThread || !state.messages.length) {
    alert("Dışa aktarılacak mesaj bulunmuyor.");
    return;
  }
  const title = state.activeThread.title || "Ders-Notu";
  const lines = [`# ${title}`, ""];
  for (const m of state.messages) {
    if (m.role === "system") continue;
    const who = m.role === "user" ? "## Kullanıcı" : `## ${getProviderMeta(m.provider, state.selectedMode).label}`;
    lines.push(who, "", m.content || "", "", "---", "");
  }
  const blob = new Blob([lines.join("\n")], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  const safeName = title.replace(/[\\/:*?"<>|]+/g, "_").slice(0, 60) || "sohbet";
  a.href = url;
  a.download = `${safeName}.md`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  document.getElementById("exportModal").classList.add("hidden");
}

function exportThreadPdf() {
  if (!state.activeThread || !state.messages.length) {
    alert("Yazdırılacak mesaj bulunmuyor.");
    return;
  }
  document.getElementById("exportModal").classList.add("hidden");
  setTimeout(() => window.print(), 150);
}

async function loadVoiceStatus() {
  try {
    const st = await apiFetch("/api/voice/status");
    state.whisperAvailable = Boolean(st.whisper_available);
    const btn = document.getElementById("btnVoiceInput");
    if (btn) {
      btn.title = state.whisperAvailable
        ? "Sesli dikte (Yerel Whisper — TR+EN karışık, siz kapatana kadar açık kalır)"
        : "Sesli dikte (Tarayıcı mikrofonu — siz kapatana kadar açık kalır)";
    }
  } catch {
    state.whisperAvailable = false;
  }
}

function fixVoiceTechTerms(text) {
  return String(text || "")
    .replace(/\b[Cc]emil\b/g, "Gemini")
    .replace(/\b[Cc]emini\b/g, "Gemini")
    .replace(/\b[Gg]eminay\b/g, "Gemini")
    .replace(/\b[Kk]lot\b/g, "Claude")
    .replace(/\b[Kk]lod\b/g, "Claude")
    .replace(/\b[Kk]odeks\b/g, "Codex")
    .replace(/\b[Dd]okling\b/g, "Docling")
    .replace(/\b[Mm]arkitdavn\b/g, "MarkItDown")
    .replace(/\b[Pp]ayton\b/g, "Python")
    .replace(/\b[Ll]ateks\b/g, "LaTeX");
}

function appendDictatedText(text) {
  const clean = fixVoiceTechTerms(text).trim();
  if (!clean) return;
  const inp = document.getElementById("promptInput");
  inp.value = inp.value ? `${inp.value.trimEnd()} ${clean}` : clean;
  inp.dispatchEvent(new Event("input"));
  inp.focus();
}

async function toggleVoiceInput() {
  const btn = document.getElementById("btnVoiceInput");

  // Mode 1: Local faster-whisper (MediaRecorder -> stays open until user clicks again!)
  if (state.whisperAvailable && navigator.mediaDevices && window.MediaRecorder) {
    if (state.voiceActive && state.voiceRecorder) {
      state.voiceActive = false;
      if (btn) {
        btn.classList.remove("voice-recording");
        btn.textContent = "⏳";
      }
      try {
        state.voiceRecorder.stop();
      } catch {
        // ignore
      }
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      state.voiceStream = stream;
      state.voiceChunks = [];
      const mime = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
        ? "audio/webm;codecs=opus"
        : MediaRecorder.isTypeSupported("audio/webm")
        ? "audio/webm"
        : "";
      const recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
      state.voiceRecorder = recorder;
      state.voiceActive = true;
      if (btn) {
        btn.classList.add("voice-recording");
        btn.textContent = "⏹";
      }

      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) state.voiceChunks.push(ev.data);
      };
      recorder.onstop = async () => {
        try {
          if (state.voiceStream) {
            state.voiceStream.getTracks().forEach((t) => t.stop());
            state.voiceStream = null;
          }
          const blob = new Blob(state.voiceChunks, { type: recorder.mimeType || "audio/webm" });
          state.voiceChunks = [];
          if (blob.size > 0) {
            const fd = new FormData();
            fd.append("audio", blob, "dictation.webm");
            fd.append("language", "tr");
            const res = await fetch("/api/voice/transcribe", { method: "POST", body: fd });
            const data = await res.json();
            if (!res.ok) throw new Error(data.error || "Ses çözümlenemedi");
            appendDictatedText(data.text || "");
          }
        } catch (err) {
          alert(`Dikte hatası: ${err.message}`);
        } finally {
          state.voiceActive = false;
          state.voiceRecorder = null;
          if (btn) {
            btn.classList.remove("voice-recording");
            btn.textContent = "🎙️";
          }
        }
      };
      recorder.start(500);
      return;
    } catch (err) {
      state.voiceActive = false;
      if (btn) {
        btn.classList.remove("voice-recording");
        btn.textContent = "🎙️";
      }
      alert(`Mikrofon erişimi açılamadı: ${err.message}`);
      return;
    }
  }

  // Mode 2 (Fallback): Continuous Web Speech API (auto-restarts on silence until user clicks stop)
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRec) {
    alert("Tarayıcınız mikrofon dikte desteklemiyor. Chrome veya Edge ile kullanabilirsiniz.");
    return;
  }
  if (state.voiceActive && state.voiceRecognition) {
    state.voiceActive = false;
    try {
      state.voiceRecognition.stop();
    } catch {
      // ignore
    }
    if (btn) {
      btn.classList.remove("voice-recording");
      btn.textContent = "🎙️";
    }
    return;
  }

  const rec = new SpeechRec();
  rec.lang = "tr-TR";
  rec.interimResults = false;
  rec.continuous = true;
  state.voiceRecognition = rec;
  state.voiceActive = true;
  if (btn) {
    btn.classList.add("voice-recording");
    btn.textContent = "⏹";
  }

  rec.onresult = (ev) => {
    for (let i = ev.resultIndex; i < ev.results.length; i++) {
      if (ev.results[i].isFinal) {
        appendDictatedText(ev.results[i][0]?.transcript || "");
      }
    }
  };
  rec.onerror = (ev) => {
    if (ev.error === "not-allowed" || ev.error === "service-not-allowed") {
      state.voiceActive = false;
      if (btn) {
        btn.classList.remove("voice-recording");
        btn.textContent = "🎙️";
      }
    }
  };
  rec.onend = () => {
    // Keep open until the user explicitly clicks stop!
    if (state.voiceActive) {
      try {
        rec.start();
      } catch {
        state.voiceActive = false;
        if (btn) {
          btn.classList.remove("voice-recording");
          btn.textContent = "🎙️";
        }
      }
    } else if (btn) {
      btn.classList.remove("voice-recording");
      btn.textContent = "🎙️";
    }
  };
  rec.start();
}

function openCmdPalette() {
  const modal = document.getElementById("cmdPaletteModal");
  const inp = document.getElementById("cmdPaletteInput");
  inp.value = "";
  renderCmdPalette("");
  modal.classList.remove("hidden");
  inp.focus();
}

function renderCmdPalette(query) {
  const resEl = document.getElementById("cmdPaletteResults");
  const q = String(query || "").trim().toLowerCase();
  const cmds = [
    { id: "cmd:new_chat", label: "➕ Yeni Sohbet Başlat (Ctrl+N)" },
    { id: "cmd:new_proj", label: "📂 Yeni Proje / Ders Klasörü Oluştur" },
    { id: "cmd:compact", label: "🗜️ Sohbeti Sıkıştır (/compact)" },
    { id: "cmd:export", label: "⬇ PDF / Markdown Olarak Dışa Aktar" },
    { id: "cmd:settings", label: "⚙ Ayarlar, Temalar & Kısayol Şablonları" },
  ].filter((c) => !q || c.label.toLowerCase().includes(q));

  const matchedThreads = state.threads
    .filter((t) => !q || (t.title || "").toLowerCase().includes(q) || (t.project_name || "").toLowerCase().includes(q))
    .slice(0, 12);

  let html = cmds
    .map((c) => `<div class="slash-item" data-pal-action="${c.id}"><span>${escapeHtml(c.label)}</span></div>`)
    .join("");
  if (matchedThreads.length) {
    html += `<div style="font-size:11px;color:var(--text-muted);padding:6px 8px 2px;">Sohbetler</div>`;
    html += matchedThreads
      .map(
        (t) =>
          `<div class="slash-item" data-pal-tid="${escapeHtml(t.id)}"><span>💬 ${escapeHtml(t.title)}</span><span style="font-size:11px;color:var(--text-muted);">${escapeHtml(t.project_name || "")}</span></div>`
      )
      .join("");
  }
  resEl.innerHTML = html || `<div style="padding:10px;font-size:12px;color:var(--text-muted);">Sonuç bulunamadı.</div>`;
}

// ------------------------------------------------------------------
// Event Listeners Initialization
// ------------------------------------------------------------------
function bindEvents() {
  document.getElementById("btnToggleSidebar").onclick = () => {
    document.getElementById("sidebar").classList.toggle("collapsed");
  };

  document.getElementById("btnNewChat").onclick = () => startNewChatFlow();
  const btnNewAgent = document.getElementById("btnNewAgent");
  if (btnNewAgent) {
    btnNewAgent.onclick = () => {
      saveCurrentThreadDraft();
      state.activeThread = null;
      state.messages = [];
      state.autopilotPlan = null;
      state.selectedMode = "agent";
      state.selectedProjectPath = null;
      state.selectedProjectName = null;
      restoreThreadDraft("__new__");
      renderSidebarList();
      renderTopbar();
      renderComposerState();
      renderAutopilotPlanCard();
      renderMessages();
      updateContextTokenCounter();
      document.getElementById("promptInput").focus();
    };
  }
  document.getElementById("btnNewProject").onclick = () => startNewProjectFlow();

  // Clickable Topbar Mode Switcher (💬 Sohbet Modu ↔ ⚡ Agent Modu)
  const modeBadgeEl = document.getElementById("modeStatusBadge");
  if (modeBadgeEl) {
    modeBadgeEl.onclick = async () => {
      const nextMode = state.selectedMode === "agent" ? "chat" : "agent";
      state.selectedMode = nextMode;
      if (state.activeThread) {
        try {
          const patched = await apiFetch(`/api/threads/${state.activeThread.id}`, {
            method: "PATCH",
            body: { mode: nextMode },
          });
          state.activeThread = patched.thread;
          upsertThreadInList(patched.thread);
        } catch (_e) {}
      }
      renderTopbar();
      renderComposerState();
      renderSidebarList();
      if (nextMode === "agent" && state.selectedProjectPath) {
        refreshDiff();
      } else {
        closeDiffDrawer();
      }
    };
  }

  document.getElementById("btnSyncLocal").onclick = () => syncLocalHistory(true);

  document.getElementById("btnOpenWebImport").onclick = () => {
    document.getElementById("webImportStatus").textContent = "";
    document.getElementById("webImportModal").classList.remove("hidden");
  };
  document.getElementById("btnCloseWebImport").onclick = () =>
    document.getElementById("webImportModal").classList.add("hidden");
  document.getElementById("btnUploadArchive").onclick = async () => {
    const fileInp = document.getElementById("archiveFileInput");
    const statusEl = document.getElementById("webImportStatus");
    if (!fileInp.files || !fileInp.files.length) {
      statusEl.textContent = "Lütfen bir veya birden fazla .zip / .json dosyası seçin.";
      return;
    }
    const fd = new FormData();
    for (const f of fileInp.files) {
      fd.append("files", f);
    }
    statusEl.textContent = `${fileInp.files.length} dosya ayrıştırılıyor ve projeler gruplanıyor...`;
    try {
      const res = await fetch("/api/import-archive", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Yükleme başarısız");
      const st = data.stats || {};
      const parts = [`✓ ${st.imported || 0} yeni sohbet eklendi`];
      if (st.projects_imported) parts.push(`${st.projects_imported} proje klasörü oluşturuldu`);
      if (st.updated_projects) parts.push(`${st.updated_projects} mevcut sohbet projesine taşındı`);
      if (st.skipped) parts.push(`${st.skipped} zaten mevcuttu`);
      statusEl.textContent = parts.join(" • ") + ".";
      await loadThreads();
      setTimeout(() => {
        document.getElementById("webImportModal").classList.add("hidden");
      }, 1800);
    } catch (err) {
      statusEl.textContent = `Hata: ${err.message}`;
    }
  };

  document.getElementById("searchInput").oninput = (e) => {
    loadThreads(e.target.value);
  };

  document.getElementById("threadList").onclick = async (e) => {
    if (e.target.closest("#btnToggleProjectsSection")) {
      state.projectsSectionCollapsed = !state.projectsSectionCollapsed;
      renderSidebarList();
      return;
    }

    const editProjBtn = e.target.closest("[data-edit-proj-name]");
    if (editProjBtn) {
      e.stopPropagation();
      const pId = editProjBtn.getAttribute("data-edit-proj-id");
      const pName = editProjBtn.getAttribute("data-edit-proj-name");
      let projObj = state.projects.find((p) => (pId && p.id === pId) || p.name.toLowerCase() === pName.toLowerCase());
      if (!projObj) {
        const created = await apiFetch("/api/projects", { method: "POST", body: { name: pName } });
        projObj = created.project;
        await loadThreads();
      }
      openProjectModal(projObj);
      return;
    }

    const addProjChatBtn = e.target.closest("[data-new-proj-name]");
    if (addProjChatBtn) {
      e.stopPropagation();
      const pName = addProjChatBtn.getAttribute("data-new-proj-name");
      const pPath = addProjChatBtn.getAttribute("data-new-proj-path") || null;
      state.activeThread = null;
      state.messages = [];
      state.selectedProjectName = pName;
      state.selectedProjectPath = pPath;
      state.selectedMode = pPath ? "agent" : "chat";
      renderSidebarList();
      renderTopbar();
      renderComposerState();
      renderMessages();
      updateContextTokenCounter();
      document.getElementById("promptInput").focus();
      return;
    }

    const toggleHeader = e.target.closest("[data-proj-toggle]");
    if (toggleHeader) {
      const key = toggleHeader.getAttribute("data-proj-toggle");
      if (state.expandedProjects.has(key)) state.expandedProjects.delete(key);
      else state.expandedProjects.add(key);
      renderSidebarList();
      return;
    }

    const pinBtn = e.target.closest("[data-pin-tid]");
    if (pinBtn) {
      e.stopPropagation();
      const tid = pinBtn.getAttribute("data-pin-tid");
      const t = state.threads.find((x) => x.id === tid);
      if (t) {
        const res = await apiFetch(`/api/threads/${tid}`, {
          method: "PATCH",
          body: { pinned: !t.pinned },
        });
        if (state.activeThread && state.activeThread.id === tid) state.activeThread = res.thread;
        await loadThreads();
      }
      return;
    }

    const moveBtn = e.target.closest("[data-move-tid]");
    if (moveBtn) {
      e.stopPropagation();
      openMoveProjectModal(moveBtn.getAttribute("data-move-tid"));
      return;
    }

    const delBtn = e.target.closest("[data-del-tid]");
    if (delBtn) {
      e.stopPropagation();
      const tid = delBtn.getAttribute("data-del-tid");
      if (confirm("Bu oturumu silmek istediğinize emin misiniz?")) {
        await apiFetch(`/api/threads/${tid}`, { method: "DELETE" });
        if (state.activeThread && state.activeThread.id === tid) {
          state.activeThread = null;
          state.messages = [];
          renderMessages();
          renderTopbar();
        }
        await loadThreads();
      }
      return;
    }

    const hubItem = e.target.closest("[data-tid]");
    if (hubItem) {
      await selectThread(hubItem.getAttribute("data-tid"));
    }
  };

  // Rename Thread Title
  document.getElementById("activeThreadTitle").onclick = async () => {
    if (!state.activeThread) return;
    const next = prompt("Başlığı düzenle:", state.activeThread.title);
    if (next && next.trim()) {
      const data = await apiFetch(`/api/threads/${state.activeThread.id}`, {
        method: "PATCH",
        body: { title: next.trim() },
      });
      state.activeThread = data.thread;
      upsertThreadInList(data.thread);
      renderTopbar();
      renderSidebarList();
    }
  };

  document.getElementById("btnRefreshQuotas").onclick = () => loadQuotas(true);

  // MarkItDown / Docling Plugin Pills
  document.querySelectorAll(".plugin-pill").forEach((btn) => {
    btn.onclick = () => applyPluginToPendingAttachments(btn.dataset.plugin);
  });

  // File Attachment Button, Input, Chips & Paste
  const fileInp = document.getElementById("fileUploadInput");
  document.getElementById("btnAttachFile").onclick = () => fileInp.click();
  fileInp.onchange = () => {
    if (fileInp.files && fileInp.files.length) {
      uploadSelectedFiles(fileInp.files);
      fileInp.value = "";
    }
  };

  document.getElementById("attachmentStrip").onclick = (e) => {
    const rem = e.target.closest(".remove-att-btn");
    if (rem) {
      const uid = rem.dataset.uid;
      state.pendingAttachments = state.pendingAttachments.filter((x) => x.id !== uid);
      renderPendingAttachments();
      return;
    }
    const prev = e.target.closest(".preview-md-btn");
    if (prev) openMarkdownPreview(prev.dataset.uid);
  };

  document.getElementById("btnCloseMdPreview").onclick = () =>
    document.getElementById("mdPreviewModal").classList.add("hidden");

  // Drag & Drop anywhere in window
  let dragDepth = 0;
  const dropOverlay = document.getElementById("dropOverlay");
  window.addEventListener("dragenter", (e) => {
    if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) {
      e.preventDefault();
      dragDepth += 1;
      dropOverlay.classList.remove("hidden");
    }
  });
  window.addEventListener("dragover", (e) => {
    if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) {
      e.preventDefault();
    }
  });
  window.addEventListener("dragleave", () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) dropOverlay.classList.add("hidden");
  });
  window.addEventListener("drop", (e) => {
    dragDepth = 0;
    dropOverlay.classList.add("hidden");
    if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
      e.preventDefault();
      uploadSelectedFiles(e.dataTransfer.files);
    }
  });

  // Clipboard Ctrl+V image / file paste into prompt
  document.getElementById("promptInput").addEventListener("paste", (e) => {
    const items = e.clipboardData?.files;
    if (items && items.length) {
      e.preventDefault();
      uploadSelectedFiles(items);
    }
  });

  // Provider selector pills
  document.querySelectorAll(".provider-btn").forEach((btn) => {
    btn.onclick = async () => {
      state.selectedProvider = btn.getAttribute("data-provider");
      syncModelAndEffortForProvider(state.selectedProvider);
      renderComposerState();
      renderQuotas();
      if (state.activeThread) {
        const data = await apiFetch(`/api/threads/${state.activeThread.id}`, {
          method: "PATCH",
          body: {
            active_provider: state.selectedProvider,
            active_model: state.selectedModel,
            reasoning_effort: state.selectedEffort,
          },
        });
        state.activeThread = data.thread;
      }
    };
  });

  // Model & Thinking Effort selectors
  document.getElementById("modelSelect").onchange = async (e) => {
    const newModel = e.target.value;
    syncModelAndEffortForProvider(state.selectedProvider, newModel, null);
    renderComposerState();
    if (state.activeThread) {
      const data = await apiFetch(`/api/threads/${state.activeThread.id}`, {
        method: "PATCH",
        body: {
          active_model: state.selectedModel,
          reasoning_effort: state.selectedEffort,
        },
      });
      state.activeThread = data.thread;
    }
  };

  document.getElementById("effortSelect").onchange = async (e) => {
    state.selectedEffort = e.target.value;
    state.providerPrefs[state.selectedProvider] = {
      model: state.selectedModel,
      effort: state.selectedEffort,
    };
    updateSwitchNotice();
    if (state.activeThread) {
      const data = await apiFetch(`/api/threads/${state.activeThread.id}`, {
        method: "PATCH",
        body: { reasoning_effort: state.selectedEffort },
      });
      state.activeThread = data.thread;
    }
  };

  // Handoff strategy
  document.getElementById("handoffSelect").onchange = async (e) => {
    state.selectedStrategy = e.target.value;
    if (state.activeThread) {
      const data = await apiFetch(`/api/threads/${state.activeThread.id}`, {
        method: "PATCH",
        body: { handoff_strategy: state.selectedStrategy },
      });
      state.activeThread = data.thread;
    }
  };

  // Approval Policy 3-option Popover (Onay iste / Benim için onayla / Tam erişim)
  const approvalBtn = document.getElementById("btnApprovalPolicy");
  const approvalPopover = document.getElementById("approvalPopover");
  const approvalLabel = document.getElementById("approvalPolicyLabel");
  const APPROVAL_LABELS = {
    ask: "Onay iste",
    auto: "Benim için onayla",
    full: "Tam erişim",
  };
  function syncApprovalPolicyUi() {
    const pol = APPROVAL_LABELS[state.approvalPolicy] ? state.approvalPolicy : "auto";
    state.approvalPolicy = pol;
    if (approvalLabel) approvalLabel.textContent = APPROVAL_LABELS[pol];
    if (approvalBtn) {
      approvalBtn.classList.toggle("policy-full", pol === "full");
      approvalBtn.classList.toggle("policy-ask", pol === "ask");
    }
    if (approvalPopover) {
      approvalPopover.querySelectorAll(".approval-option").forEach((opt) => {
        opt.classList.toggle("active", opt.dataset.policy === pol);
      });
    }
  }
  syncApprovalPolicyUi();
  if (approvalBtn && approvalPopover) {
    approvalBtn.onclick = (e) => {
      e.stopPropagation();
      approvalPopover.classList.toggle("hidden");
    };
    approvalPopover.onclick = (e) => {
      const opt = e.target.closest(".approval-option");
      if (!opt) return;
      state.approvalPolicy = opt.dataset.policy || "auto";
      localStorage.setItem("relay_approval_policy", state.approvalPolicy);
      syncApprovalPolicyUi();
      approvalPopover.classList.add("hidden");
    };
    document.addEventListener("click", (e) => {
      if (!approvalPopover.classList.contains("hidden") && !e.target.closest(".approval-menu-wrap")) {
        approvalPopover.classList.add("hidden");
      }
    });
  }

  // Textarea Enter & Auto-resize
  const promptInput = document.getElementById("promptInput");
  promptInput.addEventListener("input", () => {
    promptInput.style.height = "auto";
    const nextH = Math.min(promptInput.scrollHeight, 200);
    promptInput.style.height = nextH + "px";
    promptInput.style.overflowY = promptInput.scrollHeight > 200 ? "auto" : "hidden";
  });
  promptInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.altKey) {
      e.preventDefault();
      const start = promptInput.selectionStart ?? promptInput.value.length;
      const end = promptInput.selectionEnd ?? promptInput.value.length;
      promptInput.value =
        promptInput.value.slice(0, start) + "\n" + promptInput.value.slice(end);
      promptInput.selectionStart = promptInput.selectionEnd = start + 1;
      promptInput.dispatchEvent(new Event("input"));
      return;
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      if (!state.activeThread || !state.activeThreadIds.has(state.activeThread.id)) {
        sendMessage();
      }
    }
  });

  document.getElementById("btnSend").onclick = () => sendMessage();
  document.getElementById("btnStop").onclick = async () => {
    if (state.activeThread) {
      await apiFetch(`/api/threads/${state.activeThread.id}/cancel`, { method: "POST" });
    }
  };

  // Copy code, local file links, Markdown preview & message actions inside messagesInner
  document.getElementById("messagesInner").onclick = async (e) => {
    const collapseBtn = e.target.closest("[data-toggle-collapse-mid]");
    if (collapseBtn) {
      e.preventDefault();
      const mid = collapseBtn.dataset.toggleCollapseMid;
      const msgObj = state.messages.find((m) => m.id === mid);
      if (msgObj) {
        const rawText = String(msgObj.content || "");
        const lineCount = rawText ? rawText.split("\n").length : 0;
        const defaultCollapsed =
          msgObj.role === "user" && (rawText.length > 420 || lineCount > 7);
        const currentlyCollapsed =
          state.collapsedMsgIds.has(mid) ||
          (defaultCollapsed && !state.expandedMsgIds.has(mid));
        if (currentlyCollapsed) {
          state.collapsedMsgIds.delete(mid);
          state.expandedMsgIds.add(mid);
        } else {
          state.expandedMsgIds.delete(mid);
          state.collapsedMsgIds.add(mid);
        }
        const sc = document.getElementById("messagesScroll");
        const prevScroll = sc ? sc.scrollTop : 0;
        renderMessages(false);
        if (sc) sc.scrollTop = prevScroll;
      }
      return;
    }
    const uncompactBtn = e.target.closest("[data-uncompact]");
    if (uncompactBtn && state.activeThread) {
      e.preventDefault();
      try {
        await apiFetch(`/api/threads/${state.activeThread.id}/uncompact`, { method: "POST" });
        await selectThread(state.activeThread.id);
      } catch (err) {
        alert(`Sıkıştırma geri alınamadı: ${err.message}`);
      }
      return;
    }
    const revealLink = e.target.closest("[data-revealpath]");
    if (revealLink) {
      e.preventDefault();
      try {
        await apiFetch("/api/fs/open", {
          method: "POST",
          body: { path: revealLink.getAttribute("data-revealpath"), action: "reveal" },
        });
      } catch (err) {
        alert(`Dosya konumu açılamadı: ${err.message}`);
      }
      return;
    }
    const openLink = e.target.closest("[data-openpath]");
    if (openLink) {
      e.preventDefault();
      try {
        await apiFetch("/api/fs/open", {
          method: "POST",
          body: { path: openLink.getAttribute("data-openpath"), action: "open" },
        });
      } catch (err) {
        alert(`Dosya açılamadı: ${err.message}`);
      }
      return;
    }
    const copyBtn = e.target.closest(".copy-code-btn");
    if (copyBtn) {
      const code = decodeURIComponent(copyBtn.getAttribute("data-code") || "");
      navigator.clipboard.writeText(code);
      copyBtn.textContent = "Kopyalandı ✓";
      setTimeout(() => (copyBtn.textContent = "Kopyala"), 1500);
      return;
    }
    const prevBtn = e.target.closest(".preview-md-btn");
    if (prevBtn) {
      openMarkdownPreview(prevBtn.dataset.uid);
      return;
    }
    const copyMsgBtn = e.target.closest("[data-copy-mid]");
    if (copyMsgBtn) {
      const mid = copyMsgBtn.getAttribute("data-copy-mid");
      const m = state.messages.find((x) => x.id === mid);
      if (m) {
        navigator.clipboard.writeText(m.content || "");
        copyMsgBtn.textContent = "✓ Kopyalandı";
        setTimeout(() => (copyMsgBtn.textContent = "📋 Kopyala"), 1400);
      }
      return;
    }
    const delMsgBtn = e.target.closest("[data-del-mid]");
    if (delMsgBtn && state.activeThread) {
      const mid = delMsgBtn.getAttribute("data-del-mid");
      if (confirm("Bu mesajı silmek istiyor musunuz?")) {
        await apiFetch(`/api/threads/${state.activeThread.id}/messages/${mid}`, { method: "DELETE" });
        state.messages = state.messages.filter((x) => x.id !== mid);
        renderMessages(false);
      }
      return;
    }
    const regenBtn = e.target.closest("[data-regen-mid]");
    if (regenBtn && state.activeThread) {
      const mid = regenBtn.getAttribute("data-regen-mid");
      const idx = state.messages.findIndex((x) => x.id === mid);
      const prevUser = [...state.messages.slice(0, idx)].reverse().find((x) => x.role === "user");
      if (prevUser) {
        await sendMessage(prevUser.content, state.messages[idx]?.provider || state.selectedProvider);
      }
      return;
    }
    const verifyBtn = e.target.closest("[data-verify-mid]");
    if (verifyBtn && state.activeThread) {
      const targetProv = verifyBtn.getAttribute("data-verify-prov");
      const promptVerify =
        "Yukarıdaki son yanıtı bağımsız olarak kontrol et: matematiksel işlemler, formüller, mantık ve teknik doğruluk açısından bir hata veya eksik var mı? Varsa net şekilde düzelt, doğruysa kısaca onayla.";
      await sendMessage(promptVerify, targetProv);
      return;
    }
  };

  // Automatic infinite upward scroll for older messages (ONLY when user actively scrolls UP!)
  const msgScrollEl = document.getElementById("messagesScroll");
  if (msgScrollEl) {
    msgScrollEl.addEventListener(
      "scroll",
      () => {
        const currTop = msgScrollEl.scrollTop;
        const scrollingUp = currTop < state._lastMsgScrollTop;
        state._lastMsgScrollTop = currTop;
        if (Date.now() < state._suppressScrollLoadUntil) return;
        if (scrollingUp && currTop < 140 && state.visibleMessageCount < state.messages.length) {
          loadOlderMessagesOnScroll();
        }
        updateActiveMinimapDot();
      },
      { passive: true }
    );
  }

  // Automatic infinite downward scroll for sidebar recent chats (initial 40 -> +40 on scroll)
  const sidebarListEl = document.getElementById("threadList");
  if (sidebarListEl) {
    sidebarListEl.addEventListener(
      "scroll",
      () => {
        const searchVal = (document.getElementById("searchInput")?.value || "").trim();
        if (searchVal) return;
        const nearBottom =
          sidebarListEl.scrollHeight - sidebarListEl.scrollTop - sidebarListEl.clientHeight < 140;
        if (nearBottom && state.sidebarVisibleRecent < state.threads.length) {
          const prevScroll = sidebarListEl.scrollTop;
          state.sidebarVisibleRecent += 40;
          renderSidebarList();
          sidebarListEl.scrollTop = prevScroll;
        }
      },
      { passive: true }
    );
  }

  // Diff Drawer
  document.getElementById("btnToggleDiff").onclick = () => {
    state.diffOpen = !state.diffOpen;
    document.getElementById("diffDrawer").classList.toggle("hidden", !state.diffOpen);
    if (state.diffOpen) refreshDiff();
  };
  document.getElementById("btnCloseDiff").onclick = closeDiffDrawer;
  document.getElementById("btnRefreshDiff").onclick = refreshDiff;
  document.getElementById("btnResetBaseline").onclick = async () => {
    if (!state.activeThread) return;
    await apiFetch(`/api/threads/${state.activeThread.id}/diff/reset`, { method: "POST" });
    await refreshDiff();
  };

  // Live Interactive Approval Request buttons (✓ İzin Ver / ✕ Reddet)
  const approvalReqBar = document.getElementById("approvalRequestsBar");
  if (approvalReqBar) {
    approvalReqBar.onclick = async (e) => {
      const btn = e.target.closest("[data-approve-id]");
      if (!btn) return;
      const aid = btn.dataset.approveId;
      const dec = btn.dataset.approveDec || "decline";
      btn.disabled = true;
      try {
        await apiFetch(`/api/approvals/${encodeURIComponent(aid)}`, {
          method: "POST",
          body: { decision: dec },
        });
      } catch (_e) {}
      state.pendingApprovals = state.pendingApprovals.filter((a) => a.id !== aid);
      closeTrackedNotification(`approval-${aid}`);
      renderPendingApprovals();
    };
  }

  // Right Collapsible Overview Panel
  const btnToggleOverview = document.getElementById("btnToggleOverview");
  const btnCloseOverview = document.getElementById("btnCloseOverview");
  const overviewBody = document.getElementById("overviewBody");
  function setOverviewOpen(open) {
    state.overviewOpen = Boolean(open);
    localStorage.setItem("relay_overview_open", state.overviewOpen ? "1" : "0");
    renderOverviewPanel();
  }
  if (btnToggleOverview) btnToggleOverview.onclick = () => setOverviewOpen(!state.overviewOpen);
  if (btnCloseOverview) btnCloseOverview.onclick = () => setOverviewOpen(false);
  if (overviewBody) {
    overviewBody.onclick = async (e) => {
      const toggleEl = e.target.closest("[data-ov-toggle]");
      if (toggleEl) {
        if (toggleEl.dataset.ovToggle === "uploads") {
          state.overviewShowAllUploads = !state.overviewShowAllUploads;
        } else if (toggleEl.dataset.ovToggle === "steps") {
          state.overviewShowAllSteps = !state.overviewShowAllSteps;
        }
        renderOverviewPanel();
        return;
      }
      const previewEl = e.target.closest("[data-ov-preview]");
      if (previewEl) {
        openMarkdownPreview(previewEl.dataset.ovPreview);
        return;
      }
      const revealEl = e.target.closest("[data-ov-reveal]");
      if (revealEl) {
        try {
          await apiFetch("/api/fs/open", {
            method: "POST",
            body: { path: revealEl.dataset.ovReveal, action: "reveal" },
          });
        } catch (err) {
          alert(`Dosya konumu açılamadı: ${err.message}`);
        }
        return;
      }
      const jumpEl = e.target.closest("[data-ov-jump]");
      if (jumpEl) {
        const card = document.querySelector(`[data-msgid="${CSS.escape(jumpEl.dataset.ovJump)}"]`);
        if (card) scrollMessageCardIntoView(card, "center");
        return;
      }
      const actEl = e.target.closest("[data-ov-action]");
      if (actEl) {
        const act = actEl.dataset.ovAction;
        if (act === "files") {
          if (state.selectedMode === "agent") {
            state.diffOpen = !state.diffOpen;
            document.getElementById("diffDrawer").classList.toggle("hidden", !state.diffOpen);
            if (state.diffOpen) refreshDiff();
          } else {
            document.getElementById("btnExportModal")?.click();
          }
        } else if (act === "plugins") {
          openHealthModal();
        } else if (act === "summary") {
          document.getElementById("btnSummaryModal")?.click();
        }
      }
    };
  }
  renderOverviewPanel();

  // Auto-Update Controls
  const updateBannerBtn = document.getElementById("btnUpdateBanner");
  if (updateBannerBtn) updateBannerBtn.onclick = applyAppUpdate;
  const checkUpdateBtn = document.getElementById("btnCheckUpdate");
  if (checkUpdateBtn) checkUpdateBtn.onclick = () => checkForAppUpdate(false);
  const applyUpdateBtn = document.getElementById("btnApplyUpdate");
  if (applyUpdateBtn) applyUpdateBtn.onclick = applyAppUpdate;
  const saveUpdateCfgBtn = document.getElementById("btnSaveUpdateConfig");
  if (saveUpdateCfgBtn) {
    saveUpdateCfgBtn.onclick = async () => {
      const repo = document.getElementById("updateRepoInput").value.trim();
      const tokenVal = document.getElementById("updateTokenInput").value.trim();
      const body = { repo };
      if (tokenVal) body.token = tokenVal;
      await apiFetch("/api/update/config", { method: "POST", body });
      document.getElementById("updateTokenInput").value = "";
      await loadUpdateStatus(false);
      await checkForAppUpdate(false);
    };
  }

  // Health Modal
  document.getElementById("healthStrip").onclick = openHealthModal;
  document.getElementById("btnCloseHealth").onclick = () =>
    document.getElementById("healthModal").classList.add("hidden");
  document.getElementById("btnRescanHealth").onclick = openHealthModal;
  document.getElementById("healthCardsContainer").onclick = async (e) => {
    const copyCmd = e.target.closest(".copy-cmd-btn");
    if (copyCmd) {
      navigator.clipboard.writeText(copyCmd.dataset.cmd || "");
      copyCmd.textContent = "Kopyalandı ✓";
      setTimeout(() => (copyCmd.textContent = "Kopyala"), 1500);
      return;
    }
    const saveBin = e.target.closest(".save-bin-btn");
    if (saveBin) {
      const prov = saveBin.dataset.prov;
      const inp = document.querySelector(`.custom-bin-input[data-prov="${prov}"]`);
      await apiFetch("/api/providers/settings", {
        method: "POST",
        body: { provider: prov, custom_path: inp ? inp.value : "" },
      });
      await openHealthModal();
    }
  };

  // Folder Picker Modal
  document.getElementById("btnPickFolder").onclick = () => {
    state.folderPickerIntent = "bind";
    openFolderModal();
  };
  document.getElementById("btnCloseFolder").onclick = () =>
    document.getElementById("folderModal").classList.add("hidden");
  document.getElementById("btnCancelFolder").onclick = () =>
    document.getElementById("folderModal").classList.add("hidden");
  document.getElementById("btnGoFolderInput").onclick = () =>
    navigateFolderBrowser(document.getElementById("folderCurrentInput").value);
  document.getElementById("btnUpFolder").onclick = (e) => {
    if (e.currentTarget.dataset.parent) {
      navigateFolderBrowser(e.currentTarget.dataset.parent);
    }
  };
  document.getElementById("folderShortcuts").onclick = (e) => {
    const b = e.target.closest(".folder-shortcut-btn");
    if (b) navigateFolderBrowser(b.dataset.path);
  };
  document.getElementById("folderDirList").onclick = (e) => {
    const r = e.target.closest(".dir-row");
    if (r) navigateFolderBrowser(r.dataset.path);
  };
  document.getElementById("btnCreateSubfolder").onclick = async () => {
    const nameInp = document.getElementById("newFolderNameInput");
    const name = nameInp.value.trim();
    if (!name) return;
    const res = await apiFetch("/api/fs/mkdir", {
      method: "POST",
      body: { parent: state.folderBrowserCurrent, name },
    });
    nameInp.value = "";
    await navigateFolderBrowser(res.path);
  };
  document.getElementById("btnConfirmFolder").onclick = async () => {
    const chosenPath = state.folderBrowserCurrent;
    const folderName =
      chosenPath.replace(/\\/g, "/").split("/").filter(Boolean).pop() || "Proje";
    document.getElementById("folderModal").classList.add("hidden");

    if (state.folderPickerIntent === "project_modal_path") {
      document.getElementById("projPathInput").value = chosenPath;
      return;
    }

    if (state.folderPickerIntent === "new_project") {
      const data = await apiFetch("/api/projects", {
        method: "POST",
        body: { name: folderName, path: chosenPath },
      });
      await loadThreads();
      state.activeThread = null;
      state.messages = [];
      state.selectedMode = "agent";
      state.selectedProjectName = data.project.name;
      state.selectedProjectPath = data.project.path;
      state.sidebarView = "projects";
      updateSidebarTabUi();
      renderSidebarList();
      renderTopbar();
      renderComposerState();
      renderMessages();
      document.getElementById("promptInput").focus();
      return;
    }

    state.selectedProjectPath = chosenPath;
    if (!state.selectedProjectName) {
      state.selectedProjectName = folderName;
    }
    state.selectedMode = "agent";
    if (state.activeThread) {
      const data = await apiFetch(`/api/threads/${state.activeThread.id}`, {
        method: "PATCH",
        body: {
          mode: "agent",
          project_path: state.selectedProjectPath,
          project_name: state.selectedProjectName,
        },
      });
      state.activeThread = data.thread;
      upsertThreadInList(data.thread);
      renderSidebarList();
      refreshDiff();
    }
    renderTopbar();
    renderComposerState();
  };

  // Quick Compact Suggestion & Voice & Slash Menu
  const quickCompactBtn = document.getElementById("btnQuickCompact");
  if (quickCompactBtn) quickCompactBtn.onclick = () => runCompact("", true);

  const voiceBtn = document.getElementById("btnVoiceInput");
  if (voiceBtn) voiceBtn.onclick = toggleVoiceInput;

  const promptEl = document.getElementById("promptInput");
  promptEl.addEventListener("input", () => renderSlashMenu(promptEl.value));
  document.getElementById("slashMenu").onclick = (e) => {
    const item = e.target.closest("[data-slash-cmd]");
    if (!item) return;
    const cmd = item.getAttribute("data-slash-cmd");
    promptEl.value = cmd + " ";
    document.getElementById("slashMenu").classList.add("hidden");
    promptEl.focus();
  };

  // Export Modal
  document.getElementById("btnExportModal").onclick = () =>
    document.getElementById("exportModal").classList.remove("hidden");
  document.getElementById("btnCloseExportModal").onclick = () =>
    document.getElementById("exportModal").classList.add("hidden");
  document.getElementById("btnExportMarkdown").onclick = exportThreadMarkdown;
  document.getElementById("btnExportPdf").onclick = exportThreadPdf;

  // Project Create / Custom Instructions Modal
  document.getElementById("btnCloseProjectModal").onclick = () =>
    document.getElementById("projectModal").classList.add("hidden");
  document.getElementById("btnCancelProjectModal").onclick = () =>
    document.getElementById("projectModal").classList.add("hidden");
  document.getElementById("btnBrowseProjPath").onclick = () => {
    state.folderPickerIntent = "project_modal_path";
    openFolderModal(document.getElementById("projPathInput").value || "");
  };
  document.getElementById("btnSaveProjectModal").onclick = async () => {
    const name = document.getElementById("projNameInput").value.trim();
    const pathVal = document.getElementById("projPathInput").value.trim() || null;
    const instrVal = document.getElementById("projInstructionsInput").value.trim() || null;
    if (!name) {
      alert("Lütfen bir proje veya ders adı girin.");
      return;
    }
    if (state.editingProjectId) {
      await apiFetch(`/api/projects/${state.editingProjectId}`, {
        method: "PATCH",
        body: { name, path: pathVal, custom_instructions: instrVal },
      });
    } else {
      const created = await apiFetch("/api/projects", {
        method: "POST",
        body: { name, path: pathVal },
      });
      if (instrVal && created.project?.id) {
        await apiFetch(`/api/projects/${created.project.id}`, {
          method: "PATCH",
          body: { custom_instructions: instrVal },
        });
      }
    }
    document.getElementById("projectModal").classList.add("hidden");
    await loadThreads();
  };
  document.getElementById("btnDeleteProject").onclick = async () => {
    if (!state.editingProjectId) return;
    if (!confirm("Bu projeyi silmek istiyor musunuz? (İçindeki sohbetler silinmez, Yakın zamanlılara taşınır.)")) return;
    await apiFetch(`/api/projects/${state.editingProjectId}`, { method: "DELETE" });
    document.getElementById("projectModal").classList.add("hidden");
    await loadThreads();
  };

  // Move Chat to Project Modal
  document.getElementById("btnCloseMoveModal").onclick = () =>
    document.getElementById("moveProjectModal").classList.add("hidden");
  document.getElementById("moveProjectList").onclick = async (e) => {
    const btn = e.target.closest("[data-assign-proj]");
    if (!btn || !state.movingThreadId) return;
    const pName = btn.getAttribute("data-assign-proj") || null;
    const pPath = btn.getAttribute("data-assign-path") || null;
    const res = await apiFetch(`/api/threads/${state.movingThreadId}`, {
      method: "PATCH",
      body: {
        project_name: pName,
        project_path: pPath,
        mode: pPath ? "agent" : "chat",
      },
    });
    if (state.activeThread && state.activeThread.id === state.movingThreadId) {
      state.activeThread = res.thread;
      state.selectedProjectName = res.thread.project_name;
      state.selectedProjectPath = res.thread.project_path;
      state.selectedMode = res.thread.mode;
      renderTopbar();
      renderComposerState();
    }
    document.getElementById("moveProjectModal").classList.add("hidden");
    await loadThreads();
  };

  // Appearance (5 Themes + 3 Font Sizes) & Templates
  document.getElementById("themePickerGrid").onclick = (e) => {
    const chip = e.target.closest(".theme-chip");
    if (chip) applyAppearance(chip.dataset.theme, state.fontSize);
  };
  document.querySelectorAll(".font-size-btn").forEach((b) => {
    b.onclick = () => applyAppearance(state.theme, b.dataset.fontsize);
  });
  const compactSel = document.getElementById("compactThresholdSelect");
  if (compactSel) {
    compactSel.value = String(state.compactThreshold);
    compactSel.onchange = () => {
      state.compactThreshold = Number(compactSel.value || 0);
      localStorage.setItem("aihub_compact_threshold", String(state.compactThreshold));
      updateContextTokenCounter();
    };
  }
  const chkNotify = document.getElementById("chkNotifyReplies");
  const btnTestNotify = document.getElementById("btnTestNotification");
  updateNotificationStatusUi();
  if (chkNotify) {
    chkNotify.onchange = async () => {
      state.notifyEnabled = chkNotify.checked;
      localStorage.setItem("relay_notify_enabled", state.notifyEnabled ? "1" : "0");
      if (state.notifyEnabled) await ensureNotificationPermission();
      updateNotificationStatusUi();
    };
  }
  if (btnTestNotify) {
    btnTestNotify.onclick = async () => {
      state.notifyEnabled = true;
      localStorage.setItem("relay_notify_enabled", "1");
      const ok = await ensureNotificationPermission();
      updateNotificationStatusUi();
      if (ok) {
        showReplyNotification(
          {
            thread_id: state.activeThread?.id,
            thread: { title: state.activeThread?.title || "Relay Bildirim Testi", active_provider: state.selectedProvider },
            message: { provider: state.selectedProvider, content: "Windows bildirimleri başarıyla çalışıyor!" },
          },
          true
        );
      } else {
        alert("Tarayıcı bildirim izni verilmedi. Adres çubuğundaki kilit/ayar simgesinden Bildirimler'i 'İzin Ver' yapın.");
      }
    };
  }
  document.getElementById("btnAddTemplate").onclick = async () => {
    let cmd = document.getElementById("tplCmdInput").value.trim().toLowerCase();
    const promptTxt = document.getElementById("tplPromptInput").value.trim();
    if (!cmd || !promptTxt) return;
    if (!cmd.startsWith("/")) cmd = "/" + cmd;
    const next = [...state.templates.filter((t) => t.cmd !== cmd), { cmd, title: cmd, prompt: promptTxt }];
    const data = await apiFetch("/api/templates", { method: "POST", body: { templates: next } });
    state.templates = data.templates || [];
    document.getElementById("tplCmdInput").value = "";
    document.getElementById("tplPromptInput").value = "";
    renderTemplatesList();
  };
  document.getElementById("templatesList").onclick = async (e) => {
    const del = e.target.closest(".del-tpl-btn");
    if (!del) return;
    const idx = Number(del.dataset.tplIdx);
    const next = state.templates.filter((_, i) => i !== idx);
    const data = await apiFetch("/api/templates", { method: "POST", body: { templates: next } });
    state.templates = data.templates || [];
    renderTemplatesList();
  };

  // Command Palette (Ctrl+K) & Global Keyboard Shortcuts
  document.getElementById("btnCloseCmdPalette").onclick = () =>
    document.getElementById("cmdPaletteModal").classList.add("hidden");
  document.getElementById("cmdPaletteInput").oninput = (e) => renderCmdPalette(e.target.value);
  document.getElementById("cmdPaletteResults").onclick = async (e) => {
    const act = e.target.closest("[data-pal-action]");
    const tidEl = e.target.closest("[data-pal-tid]");
    document.getElementById("cmdPaletteModal").classList.add("hidden");
    if (tidEl) {
      await selectThread(tidEl.getAttribute("data-pal-tid"));
      return;
    }
    if (act) {
      const a = act.getAttribute("data-pal-action");
      if (a === "cmd:new_chat") startNewChatFlow();
      else if (a === "cmd:new_proj") startNewProjectFlow();
      else if (a === "cmd:compact") runCompact("", true);
      else if (a === "cmd:export") document.getElementById("exportModal").classList.remove("hidden");
      else if (a === "cmd:settings") openHealthModal();
    }
  };

  window.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      openCmdPalette();
    } else if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === "n") {
      e.preventDefault();
      startNewChatFlow();
    } else if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === "c") {
      e.preventDefault();
      runCompact("", true);
    } else if (e.altKey && ["1", "2", "3"].includes(e.key)) {
      e.preventDefault();
      const map = { "1": "gemini", "2": "claude", "3": "codex" };
      const pBtn = document.querySelector(`.provider-btn[data-provider="${map[e.key]}"]`);
      if (pBtn) pBtn.click();
    } else if (e.key === "Escape") {
      ["cmdPaletteModal", "exportModal", "moveProjectModal", "projectModal", "mdPreviewModal", "autopilotPlanModal"].forEach((id) => {
        const m = document.getElementById(id);
        if (m) m.classList.add("hidden");
      });
      state.autopilotModalOpen = false;
      const sm = document.getElementById("slashMenu");
      if (sm) sm.classList.add("hidden");
    }
  });

  // Compact Button
  const compactBtn = document.getElementById("btnCompactThread");
  if (compactBtn) {
    compactBtn.onclick = () => runCompact("", true);
  }

  // Summary Modal
  document.getElementById("btnSummaryModal").onclick = async () => {
    const thread = await ensureActiveThread();
    document.getElementById("summaryTextarea").value = thread.rolling_summary || "";
    document.getElementById("summaryModal").classList.remove("hidden");
  };
  document.getElementById("btnCloseSummary").onclick = () =>
    document.getElementById("summaryModal").classList.add("hidden");
  document.getElementById("btnGenerateLocalSummary").onclick = async () => {
    if (!state.activeThread) return;
    const data = await apiFetch(`/api/threads/${state.activeThread.id}/summarize`, {
      method: "POST",
      body: { use_ai: false },
    });
    state.activeThread = data.thread;
    document.getElementById("summaryTextarea").value = data.summary || "";
  };
  document.getElementById("btnGenerateAiSummary").onclick = async (e) => {
    if (!state.activeThread) return;
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "Özetleniyor...";
    try {
      const data = await apiFetch(`/api/threads/${state.activeThread.id}/summarize`, {
        method: "POST",
        body: { use_ai: true, provider: state.selectedProvider },
      });
      state.activeThread = data.thread;
      document.getElementById("summaryTextarea").value = data.summary || "";
    } finally {
      btn.disabled = false;
      btn.textContent = "✨ Seçili AI ile Özetle";
    }
  };
  document.getElementById("btnSaveSummary").onclick = async () => {
    if (!state.activeThread) return;
    const val = document.getElementById("summaryTextarea").value.trim() || null;
    const data = await apiFetch(`/api/threads/${state.activeThread.id}`, {
      method: "PATCH",
      body: { rolling_summary: val },
    });
    state.activeThread = data.thread;
    document.getElementById("summaryModal").classList.add("hidden");
  };

  bindAutopilotEvents();
  bindChatMinimapEvents();
}

// ------------------------------------------------------------------
// Antigravity-style Vertical Turn Navigator Minimap
// ------------------------------------------------------------------
let _minimapTurnsCache = [];

function _cleanMinimapSnippet(raw, maxLen = 180) {
  return String(raw || "")
    .replace(/```[\s\S]*?```/g, "[kod]")
    .replace(/<[^>]+>/g, " ")
    .replace(/[#*_`>]/g, "")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, maxLen);
}

function renderChatMinimap() {
  const rail = document.getElementById("chatMinimapRail");
  const tip = document.getElementById("chatMinimapTooltip");
  if (!rail) return;
  if (tip) tip.classList.add("hidden");

  const msgs = state.messages || [];
  const turns = [];
  for (let i = 0; i < msgs.length; i++) {
    const m = msgs[i];
    if (m.role !== "user") continue;
    let reply = null;
    for (let j = i + 1; j < msgs.length; j++) {
      if (msgs[j].role === "user") break;
      if (msgs[j].role === "assistant" && msgs[j].content) {
        reply = msgs[j];
        break;
      }
    }
    turns.push({
      turnNum: turns.length + 1,
      msgIndex: i,
      msgId: m.id,
      userText: _cleanMinimapSnippet(m.content || "(Ek dosya)", 140),
      replyText: reply ? _cleanMinimapSnippet(reply.content, 200) : "",
      timeStr: formatTime(reply?.created_at || m.created_at),
    });
  }

  _minimapTurnsCache = turns;
  const total = turns.length;
  if (total < 2) {
    rail.classList.add("hidden");
    rail.innerHTML = "";
    return;
  }

  // Match Antigravity look: older turns as vertical pills, recent ~10 turns as crisp dots
  const recentCount = Math.min(10, total);
  const olderCount = total - recentCount;
  const displayItems = [];

  if (olderCount > 0) {
    const maxOlderBars = 12;
    if (olderCount <= maxOlderBars) {
      for (let i = 0; i < olderCount; i++) {
        displayItems.push({ turn: turns[i], isBar: true });
      }
    } else {
      for (let b = 0; b < maxOlderBars; b++) {
        const idx = Math.min(olderCount - 1, Math.floor((b * olderCount) / maxOlderBars));
        displayItems.push({ turn: turns[idx], isBar: true });
      }
    }
  }
  for (let i = total - recentCount; i < total; i++) {
    displayItems.push({ turn: turns[i], isBar: false });
  }

  rail.classList.remove("hidden");
  rail.innerHTML = displayItems
    .map(({ turn, isBar }, pos) => {
      const isLast = pos === displayItems.length - 1;
      return `<button type="button" class="minimap-node ${isBar ? "is-bar" : "is-dot"} ${isLast ? "active" : ""}" data-mm-turn="${turn.turnNum - 1}" data-mm-mid="${escapeHtml(turn.msgId)}" aria-label="Mesaj ${turn.turnNum} / ${total}"></button>`;
    })
    .join("");

  updateActiveMinimapDot();
}

function updateActiveMinimapDot() {
  const rail = document.getElementById("chatMinimapRail");
  const sc = document.getElementById("messagesScroll");
  if (!rail || rail.classList.contains("hidden") || !sc) return;

  const cards = document.querySelectorAll("#messagesInner .msg-card.user");
  if (!cards.length) return;
  const scRect = sc.getBoundingClientRect();
  const focusY = scRect.top + scRect.height * 0.35;
  let activeMid = cards[cards.length - 1].getAttribute("data-msgid");
  for (const c of cards) {
    const r = c.getBoundingClientRect();
    if (r.top <= focusY) {
      activeMid = c.getAttribute("data-msgid");
    } else {
      break;
    }
  }

  const nodes = rail.querySelectorAll(".minimap-node");
  let matched = false;
  nodes.forEach((n) => {
    const isMatch = n.getAttribute("data-mm-mid") === activeMid;
    n.classList.toggle("active", isMatch);
    if (isMatch) matched = true;
  });
  if (!matched && nodes.length) {
    // Highlight nearest node by turn index
    const activeIdx = _minimapTurnsCache.findIndex((t) => t.msgId === activeMid);
    if (activeIdx >= 0) {
      let bestNode = nodes[0];
      let bestDist = Infinity;
      nodes.forEach((n) => {
        const d = Math.abs(Number(n.dataset.mmTurn) - activeIdx);
        if (d < bestDist) {
          bestDist = d;
          bestNode = n;
        }
      });
      bestNode.classList.add("active");
    }
  }
}

function scrollMessageCardIntoView(el, align = "start") {
  const sc = document.getElementById("messagesScroll");
  if (!el || !sc) return;
  const scRect = sc.getBoundingClientRect();
  const elRect = el.getBoundingClientRect();
  let targetTop;
  if (align === "center") {
    targetTop = sc.scrollTop + (elRect.top - scRect.top) - Math.max(16, (scRect.height - elRect.height) / 2);
  } else {
    targetTop = sc.scrollTop + (elRect.top - scRect.top) - 16;
  }
  sc.scrollTo({ top: Math.max(0, targetTop), behavior: "smooth" });
  // Ensure outer shell containers never shift horizontally/vertically
  const shell = document.querySelector(".app-shell");
  if (shell) {
    shell.scrollLeft = 0;
    shell.scrollTop = 0;
  }
}

function jumpToMinimapTurn(turnIdx) {
  const turn = _minimapTurnsCache[turnIdx];
  if (!turn) return;
  const totalMsgs = state.messages.length;
  const neededVisible = totalMsgs - turn.msgIndex + 2;
  if (neededVisible > (state.visibleMessageCount || 15)) {
    state.visibleMessageCount = neededVisible;
    renderMessages(false);
  }
  requestAnimationFrame(() => {
    const el = document.querySelector(`#messagesInner .msg-card[data-msgid="${CSS.escape(turn.msgId)}"]`);
    if (el) {
      state._suppressScrollLoadUntil = Date.now() + 600;
      scrollMessageCardIntoView(el, "start");
      el.classList.add("minimap-flash");
      setTimeout(() => el.classList.remove("minimap-flash"), 950);
    }
  });
}

function bindChatMinimapEvents() {
  const rail = document.getElementById("chatMinimapRail");
  const tip = document.getElementById("chatMinimapTooltip");
  if (!rail || !tip) return;

  rail.addEventListener("mouseover", (e) => {
    const node = e.target.closest(".minimap-node");
    if (!node) return;
    const idx = Number(node.dataset.mmTurn);
    const turn = _minimapTurnsCache[idx];
    if (!turn) return;
    const total = _minimapTurnsCache.length;
    tip.innerHTML = `
      <div class="minimap-tip-title">${escapeHtml(turn.userText || "(Mesaj)")}</div>
      ${turn.replyText ? `<div class="minimap-tip-reply">${escapeHtml(turn.replyText)}</div>` : ""}
      <div class="minimap-tip-foot">
        <span>${turn.turnNum} / ${total}</span>
        <span>${escapeHtml(turn.timeStr || "")}</span>
      </div>
    `;
    tip.classList.remove("hidden");
    const colRect = rail.parentElement.getBoundingClientRect();
    const nodeRect = node.getBoundingClientRect();
    const tipH = tip.offsetHeight || 110;
    const desiredTop = nodeRect.top - colRect.top + nodeRect.height / 2 - tipH / 2;
    const clampedTop = Math.max(12, Math.min(colRect.height - tipH - 12, desiredTop));
    tip.style.top = `${clampedTop}px`;
  });

  rail.addEventListener("mouseleave", () => {
    tip.classList.add("hidden");
  });

  rail.addEventListener("click", (e) => {
    const node = e.target.closest(".minimap-node");
    if (!node) return;
    jumpToMinimapTurn(Number(node.dataset.mmTurn));
  });
}

// ------------------------------------------------------------------
// Autopilot (Planla ve Faz Faz Yürüt) UI Controller
// ------------------------------------------------------------------
const AP_LOAD_OPTIONS = [
  { id: "light", label: "Hafif" },
  { id: "medium", label: "Orta" },
  { id: "heavy", label: "Ağır" },
  { id: "critical", label: "Kritik" },
];

const AP_STATUS_LABELS = {
  awaiting_approval: "⏳ Onay Bekliyor",
  running: "⚡ Çalışıyor",
  paused: "⏸️ Duraklatıldı",
  waiting_quota: "⏳ Kota Bekleniyor",
  completed: "✅ Tamamlandı",
  failed: "❌ Hata",
  cancelled: "✕ İptal",
};

function showAutopilotNotification(title, body, threadId) {
  if (!state.notifyEnabled || !("Notification" in window)) return;
  if (Notification.permission !== "granted") return;
  if (!document.hidden && document.hasFocus()) return;
  dispatchOsNotification({
    title,
    body: String(body || "").slice(0, 140),
    tag: `relay-autopilot-${threadId || "global"}`,
    threadId: threadId || null,
    autoCloseMs: 3500,
  });
}

function pickClientModelForLoad(provider, load, isReview = false) {
  const cat = state.catalogs[provider] || { models: [], default_model: "" };
  const models = cat.models || [];
  const defModel = cat.default_model || (models[0]?.id || "");
  const findKw = (kws) => {
    for (const kw of kws) {
      const m = models.find((x) => String(x.id || "").toLowerCase().includes(kw));
      if (m) return m.id;
    }
    return null;
  };
  let chosen = defModel;
  let prefEff = ["medium", "low", "high"];
  if (provider === "gemini") {
    const lightM = findKw(["hydrogen", "flash", "lite"]) || defModel;
    const medM = findKw(["carbon", "pro"]) || defModel;
    const smartM = findKw(["neon", "ultra", "carbon"]) || defModel;
    chosen = isReview || load === "heavy" || load === "critical" ? smartM : load === "light" ? lightM : medM;
  } else if (provider === "claude") {
    const lightM = findKw(["haiku", "sonnet"]) || defModel;
    const smartM = findKw(["opus", "sonnet"]) || defModel;
    chosen = isReview || load === "heavy" || load === "critical" ? smartM : lightM;
  } else {
    const lightM = findKw(["mini", "nano", "spark"]) || defModel;
    const smartM = findKw(["astra", "codex", "5.4", "5.3"]) || defModel;
    chosen = isReview || load === "heavy" || load === "critical" ? smartM : load === "light" ? lightM : defModel;
  }
  if (isReview) prefEff = ["high", "medium", "xhigh"];
  else if (load === "light") prefEff = ["low", "medium"];
  else if (load === "heavy") prefEff = ["high", "medium", "xhigh"];
  else if (load === "critical") prefEff = ["xhigh", "high", "max", "medium"];

  const mObj = models.find((x) => x.id === chosen);
  const allowed = mObj?.efforts || [];
  let eff = null;
  if (allowed.length) {
    eff = prefEff.find((e) => allowed.includes(e)) || allowed[0];
  }
  return { model: chosen, effort: eff };
}

function renderAutopilotConfigBar() {
  const toggleBtn = document.getElementById("btnToggleAutopilot");
  const cfgBar = document.getElementById("autopilotConfigBar");
  const chipsEl = document.getElementById("autopilotOrderChips");
  const sendBtn = document.getElementById("btnSend");
  const pctInp = document.getElementById("autopilotQuotaPct");
  const polSel = document.getElementById("autopilotQuotaPolicy");
  const revChk = document.getElementById("autopilotCrossReview");

  if (toggleBtn) toggleBtn.classList.toggle("active", state.autopilotMode);
  if (cfgBar) cfgBar.classList.toggle("hidden", !state.autopilotMode);
  if (sendBtn && !sendBtn.classList.contains("hidden")) {
    sendBtn.textContent = state.autopilotPlanning
      ? "⏳ Planlanıyor..."
      : state.autopilotMode
      ? "🗺️ Plan Oluştur ↵"
      : "Gönder ↵";
  }
  if (pctInp) pctInp.value = String(state.autopilotQuotaThreshold || 10);
  if (polSel) polSel.value = state.autopilotQuotaPolicy || "handoff";
  if (revChk) revChk.checked = Boolean(state.autopilotCrossReview);

  // Sync Planner Provider / Model / Effort selectors
  const pProvSel = document.getElementById("autopilotPlannerProv");
  const pModSel = document.getElementById("autopilotPlannerModel");
  const pEffSel = document.getElementById("autopilotPlannerEffort");
  if (pProvSel) {
    pProvSel.value = state.autopilotPlannerProvider || "auto";
  }
  const effPlannerProv =
    state.autopilotPlannerProvider && state.autopilotPlannerProvider !== "auto"
      ? state.autopilotPlannerProvider
      : (state.autopilotOrder?.[0] || "codex");
  const pCat = state.catalogs[effPlannerProv] || { models: [] };
  const pModels = pCat.models || [];
  if (pModSel) {
    const rec = pickClientModelForLoad(effPlannerProv, "medium", false);
    const chosenM = pModels.some((m) => m.id === state.autopilotPlannerModel)
      ? state.autopilotPlannerModel
      : rec.model;
    state.autopilotPlannerModel = chosenM;
    pModSel.innerHTML = pModels.length
      ? pModels
          .map(
            (m) =>
              `<option value="${escapeHtml(m.id)}" ${m.id === chosenM ? "selected" : ""}>${escapeHtml(
                m.label || m.id
              )}</option>`
          )
          .join("")
      : `<option value="">Varsayılan</option>`;
    if (pEffSel) {
      const mObj = pModels.find((m) => m.id === chosenM);
      const effs = mObj?.efforts || [];
      if (effs.length) {
        const chosenE = effs.includes(state.autopilotPlannerEffort)
          ? state.autopilotPlannerEffort
          : rec.effort || effs[0];
        state.autopilotPlannerEffort = chosenE;
        pEffSel.innerHTML = effs
          .map(
            (ef) =>
              `<option value="${escapeHtml(ef)}" ${ef === chosenE ? "selected" : ""}>${escapeHtml(
                EFFORT_LABELS[ef] || ef
              )}</option>`
          )
          .join("");
        pEffSel.classList.remove("hidden");
      } else {
        state.autopilotPlannerEffort = "";
        pEffSel.innerHTML = "";
        pEffSel.classList.add("hidden");
      }
    }
  }

  if (chipsEl) {
    const order = Array.isArray(state.autopilotOrder) && state.autopilotOrder.length
      ? state.autopilotOrder
      : ["codex", "gemini", "claude"];
    chipsEl.innerHTML = order
      .map((pid, idx) => {
        const meta = getProviderMeta(pid, "chat");
        return `
          <span class="autopilot-order-chip">
            <span>${idx + 1}. ${meta.icon} ${escapeHtml(meta.label)}</span>
            ${idx > 0 ? `<button type="button" class="autopilot-order-btn" data-ap-move="${idx}" data-ap-dir="-1" title="Öne al">◀</button>` : ""}
            ${idx < order.length - 1 ? `<button type="button" class="autopilot-order-btn" data-ap-move="${idx}" data-ap-dir="1" title="Arkaya al">▶</button>` : ""}
          </span>
        `;
      })
      .join("");
  }
}

async function loadThreadAutopilotPlan(threadId) {
  if (!threadId) {
    state.autopilotPlan = null;
    renderAutopilotPlanCard();
    return;
  }
  try {
    const data = await apiFetch(`/api/threads/${threadId}/autopilot`);
    state.autopilotPlan = data.plan || null;
  } catch (_e) {
    state.autopilotPlan = null;
  }
  renderAutopilotPlanCard();
}

function updateAutopilotLiveActivity(text) {
  state.autopilotLiveActivity = text;
  const el = document.getElementById("apLiveActivityText");
  if (el) el.textContent = text;
}

function syncAutopilotTickTimer() {
  const isRunning =
    state.autopilotPlan &&
    (state.autopilotPlan.status === "running" || state.autopilotPlan.status === "waiting_quota");
  if (isRunning && !state._autopilotTickTimer) {
    if (!state.autopilotPhaseStartedAt) state.autopilotPhaseStartedAt = Date.now();
    state._autopilotTickTimer = setInterval(() => {
      const timerEl = document.getElementById("apLiveTimer");
      if (timerEl && state.autopilotPhaseStartedAt) {
        const secs = Math.max(0, Math.floor((Date.now() - state.autopilotPhaseStartedAt) / 1000));
        const m = Math.floor(secs / 60);
        const s = secs % 60;
        timerEl.textContent = m > 0 ? `⏱️ ${m}dk ${s}sn` : `⏱️ ${s} sn`;
      }
    }, 1000);
  } else if (!isRunning && state._autopilotTickTimer) {
    clearInterval(state._autopilotTickTimer);
    state._autopilotTickTimer = null;
  }
}

async function generateAutopilotPlanFromComposer(goalText, readyAtts = []) {
  if (state.autopilotPlanning) return false;
  const thread = await ensureActiveThread();
  state.autopilotPlanning = true;
  renderAutopilotConfigBar();
  const attIds = (readyAtts || []).map((a) => a.id).filter(Boolean);
  const attNote = attIds.length ? ` (${attIds.length} ekli dosya inceleniyor)` : "";
  const host = document.getElementById("autopilotPlanHost");
  if (host) {
    host.classList.remove("hidden");
    host.innerHTML = `
      <div class="autopilot-compact-pill-bar">
        <span><span class="streaming-pulse"></span> <b>🗺️ Plan Oluşturuluyor...</b> İş 3–5 kaba faza bölünüyor ve modeller atanıyor${escapeHtml(attNote)}...</span>
      </div>
    `;
  }
  try {
    const data = await apiFetch(`/api/threads/${thread.id}/autopilot/plan`, {
      method: "POST",
      body: {
        goal: goalText,
        attachment_ids: attIds,
        provider_order: state.autopilotOrder,
        quota_threshold: state.autopilotQuotaThreshold,
        quota_policy: state.autopilotQuotaPolicy,
        enable_cross_review: state.autopilotCrossReview,
        approval_policy: state.approvalPolicy,
        planner_provider:
          state.autopilotPlannerProvider && state.autopilotPlannerProvider !== "auto"
            ? state.autopilotPlannerProvider
            : null,
        planner_model: state.autopilotPlannerModel || null,
        planner_effort: state.autopilotPlannerEffort || null,
      },
    });
    state.autopilotPlan = data.plan;
    state.autopilotCollapsed = false;
    state.autopilotModalOpen = true; // Auto-open spacious Plan Window!
    renderAutopilotPlanCard();
    return true;
  } catch (err) {
    alert(`Plan oluşturma hatası: ${err.message}`);
    renderAutopilotPlanCard();
    return false;
  } finally {
    state.autopilotPlanning = false;
    renderAutopilotConfigBar();
  }
}

async function saveAutopilotDraftChanges() {
  if (!state.autopilotPlan) return;
  try {
    const data = await apiFetch(`/api/autopilot/${state.autopilotPlan.id}`, {
      method: "PATCH",
      body: { phases: state.autopilotPlan.phases },
    });
    if (data.plan) state.autopilotPlan = data.plan;
  } catch (_e) {}
}

function renderAutopilotPlanCard() {
  const bottomHost = document.getElementById("autopilotPlanHost");
  const liveHost = document.getElementById("autopilotLiveChatHost");
  const modal = document.getElementById("autopilotPlanModal");
  const modalBox = document.getElementById("autopilotPlanModalBox");
  const plan = state.autopilotPlan;

  if (!plan || (state.activeThread && plan.thread_id !== state.activeThread.id)) {
    if (bottomHost) {
      bottomHost.classList.add("hidden");
      bottomHost.innerHTML = "";
    }
    if (liveHost) {
      liveHost.classList.add("hidden");
      liveHost.innerHTML = "";
    }
    if (modal) modal.classList.add("hidden");
    state.autopilotModalOpen = false;
    syncAutopilotTickTimer();
    return;
  }

  const phases = plan.phases || [];
  const doneCount = phases.filter((p) => p.status === "completed" || p.status === "skipped").length;
  const pct = phases.length ? Math.round((doneCount / phases.length) * 100) : 0;
  const isEditable = plan.status === "awaiting_approval" || plan.status === "paused";
  const stLabel = AP_STATUS_LABELS[plan.status] || plan.status;

  // 1) Compact 1-line bar above composer ONLY for draft awaiting_approval (never cramps running view!)
  if (bottomHost) {
    if (plan.status === "awaiting_approval") {
      bottomHost.classList.remove("hidden");
      bottomHost.innerHTML = `
        <div class="autopilot-compact-pill-bar">
          <div style="display:flex;align-items:center;gap:8px;min-width:0;flex:1;">
            <span class="autopilot-status-badge awaiting_approval">🗺️ Plan Hazır (${phases.length} faz)</span>
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-secondary);">${escapeHtml(plan.goal)}</span>
          </div>
          <div style="display:flex;gap:6px;flex-shrink:0;">
            <button type="button" class="btn btn-sm" data-ap-action="open_modal">📋 Planı Gör / Düzenle</button>
            <button type="button" class="btn btn-sm btn-primary" data-ap-action="start">🚀 Projeyi Başlat</button>
            <button type="button" class="btn btn-sm btn-danger" data-ap-action="delete">✕</button>
          </div>
        </div>
      `;
    } else {
      bottomHost.classList.add("hidden");
      bottomHost.innerHTML = "";
    }
  }

  // 2) Spacious Live Autopilot Dashboard INSIDE main chat area (when running / paused / waiting / completed / cancelled)
  if (liveHost) {
    if (plan.status !== "awaiting_approval") {
      liveHost.classList.remove("hidden");
      const activePhase = phases.find((p) => p.status === "running") || phases[plan.current_phase_idx || 0];
      const liveText =
        state.autopilotLiveActivity ||
        plan.status_note ||
        (activePhase ? `Faz ${activePhase.index}: ${activePhase.title}` : "Hazırlanıyor...");
      const elapsedSec = state.autopilotPhaseStartedAt
        ? Math.max(0, Math.floor((Date.now() - state.autopilotPhaseStartedAt) / 1000))
        : 0;

      const spotlightHtml =
        plan.status === "running" || plan.status === "waiting_quota"
          ? `
            <div class="autopilot-live-spotlight">
              <div class="autopilot-live-activity">
                <span class="streaming-pulse"></span>
                <span id="apLiveActivityText">${escapeHtml(liveText)}</span>
              </div>
              <span id="apLiveTimer" class="autopilot-live-timer">⏱️ ${elapsedSec} sn</span>
            </div>
          `
          : plan.status_note
          ? `<div class="autopilot-status-note" style="font-size:13px;padding:8px 14px;">${escapeHtml(plan.status_note)}</div>`
          : "";

      const livePhasesHtml = phases
        .map((p) => {
          const prov = p.provider || "codex";
          const curModel = p.model || "";
          const phaseIcon =
            p.status === "completed"
              ? "✅"
              : p.status === "running"
              ? "⚡"
              : p.status === "skipped"
              ? "⏭️"
              : p.status === "failed"
              ? "❌"
              : "⏳";
          const roleTag = p.is_review
            ? `<span class="mode-tag" style="background:rgba(168,85,247,0.2);color:#d8b4fe;">🔍 Kontrolcü</span>`
            : p.is_rework
            ? `<span class="mode-tag" style="background:rgba(251,146,60,0.2);color:#fdba74;">🔧 Düzeltme</span>`
            : "";
          const quotaPill =
            p.quota_before_pct != null || p.quota_after_pct != null || p.duration_sec != null
              ? `<span class="autopilot-quota-pill">5s Kota: ${
                  p.quota_before_pct != null ? "%" + p.quota_before_pct : "—"
                } → ${
                  p.quota_used_pct != null ? "-%" + p.quota_used_pct : "—"
                } → ${
                  p.quota_after_pct != null ? "%" + p.quota_after_pct : "—"
                }${p.duration_sec != null ? " • " + p.duration_sec + " sn" : ""}</span>`
              : "";
          const delivPreview = (p.deliverables || []).length
            ? `<div style="font-size:12px;color:var(--text-secondary);line-height:1.45;">📦 ${(p.deliverables || [])
                .map((d) => escapeHtml(d))
                .join(" • ")}</div>`
            : "";
          return `
            <div class="autopilot-live-phase-item ${escapeHtml(p.status)} ${p.is_review ? "is-review" : ""}">
              <div class="autopilot-phase-top">
                <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                  <span>${phaseIcon} <b>Faz ${p.index} — ${escapeHtml(p.title || "")}</b></span>
                  ${roleTag}
                </div>
                <div class="autopilot-phase-meta">
                  <span class="ai-pill ${escapeHtml(prov)}" style="padding:2px 8px;font-size:11.5px;">${escapeHtml(
                    getProviderMeta(prov, "chat").label
                  )}</span>
                  <span class="mode-tag">${escapeHtml(getModelDisplayLabel(prov, curModel))}${
                    p.reasoning_effort ? " • " + escapeHtml(p.reasoning_effort) : ""
                  }</span>
                  ${quotaPill}
                </div>
              </div>
              ${delivPreview}
            </div>
          `;
        })
        .join("");

      let liveFooter = "";
      if (plan.status === "running" || plan.status === "waiting_quota") {
        liveFooter = `
          <span style="font-size:12.5px;color:var(--text-secondary);">İlerleme: <b>${doneCount}/${phases.length}</b> faz tamamlandı (%${pct})</span>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            <button type="button" class="btn btn-sm" data-ap-action="open_modal">📋 Planı Gör</button>
            <button type="button" class="btn btn-sm" data-ap-action="pause">⏸️ Duraklat</button>
            <button type="button" class="btn btn-sm" data-ap-action="skip">⏭️ Fazı Atla</button>
            <button type="button" class="btn btn-sm btn-danger" data-ap-action="cancel">■ İptal Et</button>
          </div>
        `;
      } else if (plan.status === "paused") {
        liveFooter = `
          <span style="font-size:12.5px;color:var(--text-secondary);">Plan duraklatıldı. Kalan fazları düzenleyip devam edebilirsiniz.</span>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            <button type="button" class="btn btn-sm" data-ap-action="open_modal">✏️ Planı Düzenle</button>
            <button type="button" class="btn btn-sm btn-primary" data-ap-action="start">▶ Kaldığı Yerden Devam Et</button>
            <button type="button" class="btn btn-sm" data-ap-action="skip">⏭️ Fazı Atla</button>
            <button type="button" class="btn btn-sm btn-danger" data-ap-action="cancel">✕ İptal</button>
          </div>
        `;
      } else {
        const qTotals = (plan.summary?.quota_by_provider || [])
          .map(
            (q) =>
              `${escapeHtml(q.label)}: ${q.start_pct != null ? "%" + q.start_pct : "—"} → -%${q.total_used_pct} → ${
                q.end_pct != null ? "%" + q.end_pct : "—"
              }`
          )
          .join(" | ");
        liveFooter = `
          <span style="font-size:12.5px;color:var(--text-secondary);">${qTotals || "Plan sonlandı."}</span>
          <div style="display:flex;gap:8px;">
            <button type="button" class="btn btn-sm" data-ap-action="open_modal">📋 Detaylar</button>
            <button type="button" class="btn btn-sm" data-ap-action="delete">Kapat</button>
          </div>
        `;
      }

      liveHost.innerHTML = `
        <div class="autopilot-live-card">
          <div class="autopilot-plan-header" style="padding:11px 14px;">
            <div class="autopilot-plan-title-wrap">
              <span class="autopilot-status-badge ${escapeHtml(plan.status)}">${stLabel}</span>
              <span style="font-size:14px;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escapeHtml(plan.goal)}">
                🗺️ ${escapeHtml(plan.goal)}
              </span>
            </div>
            <div style="display:flex;align-items:center;gap:8px;">
              <span style="font-size:12px;color:var(--text-muted);">${doneCount}/${phases.length} faz</span>
              <button type="button" class="btn btn-sm" data-ap-action="toggle_collapse">
                ${state.autopilotCollapsed ? "▾ Fazları Göster" : "▴ Daralt"}
              </button>
            </div>
          </div>
          <div class="autopilot-progress-track"><div class="autopilot-progress-fill" style="width:${pct}%"></div></div>
          ${spotlightHtml}
          ${state.autopilotCollapsed ? "" : `<div class="autopilot-live-phases">${livePhasesHtml}</div>`}
          <div class="autopilot-plan-footer" style="padding:10px 14px;">${liveFooter}</div>
        </div>
      `;
    } else {
      liveHost.classList.add("hidden");
      liveHost.innerHTML = "";
    }
  }

  // 3) Full-Size Spacious Plan Review & Edit Modal
  if (modal && modalBox) {
    if (state.autopilotModalOpen) {
      modal.classList.remove("hidden");
      const modalPhasesHtml = phases
        .map((p, idx) => {
          const prov = p.provider || "codex";
          const cat = state.catalogs[prov] || { models: [] };
          const models = cat.models || [];
          const curModel = p.model || (models[0]?.id || "");
          const mObj = models.find((x) => x.id === curModel);
          const efforts = mObj?.efforts || [];
          const phaseIcon =
            p.status === "completed" ? "✅" : p.status === "running" ? "⚡" : p.status === "skipped" ? "⏭️" : "⏳";
          const roleTag = p.is_review
            ? `<span class="mode-tag" style="background:rgba(168,85,247,0.22);color:#d8b4fe;font-size:12px;padding:3px 8px;">🔍 Çapraz AI Kontrolcüsü</span>`
            : p.is_rework
            ? `<span class="mode-tag" style="background:rgba(251,146,60,0.22);color:#fdba74;font-size:12px;padding:3px 8px;">🔧 Düzeltme Fazı</span>`
            : "";

          if (isEditable && p.status !== "completed" && p.status !== "skipped") {
            const provOpts = ["codex", "gemini", "claude"]
              .map(
                (pid) =>
                  `<option value="${pid}" ${pid === prov ? "selected" : ""}>${escapeHtml(
                    getProviderMeta(pid, "chat").label
                  )}</option>`
              )
              .join("");
            const loadOpts = AP_LOAD_OPTIONS.map(
              (lo) => `<option value="${lo.id}" ${lo.id === (p.load || "medium") ? "selected" : ""}>Yük: ${lo.label}</option>`
            ).join("");
            const modelOpts = models.length
              ? models
                  .map(
                    (m) =>
                      `<option value="${escapeHtml(m.id)}" ${m.id === curModel ? "selected" : ""}>${escapeHtml(
                        m.label || m.id
                      )}</option>`
                  )
                  .join("")
              : `<option value="${escapeHtml(curModel)}">${escapeHtml(curModel)}</option>`;
            const effOpts = efforts.length
              ? efforts
                  .map(
                    (ef) =>
                      `<option value="${escapeHtml(ef)}" ${ef === p.reasoning_effort ? "selected" : ""}>${escapeHtml(
                        EFFORT_LABELS[ef] || ef
                      )}</option>`
                  )
                  .join("")
              : `<option value="">Varsayılan</option>`;
            const delivText = (p.deliverables || []).join("\n");

            return `
              <div class="autopilot-modal-phase ${p.is_review ? "is-review" : ""} ${p.is_rework ? "is-rework" : ""}">
                <div class="autopilot-phase-top">
                  <div style="display:flex;align-items:center;gap:8px;flex:1;min-width:260px;">
                    <span style="font-size:15px;">${phaseIcon} <b>Faz ${p.index}</b></span>
                    <input type="text" class="autopilot-modal-title-input" data-ap-field="title" data-ap-idx="${idx}" value="${escapeHtml(p.title || "")}" />
                    ${roleTag}
                  </div>
                  <div class="autopilot-phase-controls">
                    <select class="autopilot-modal-select" data-ap-field="load" data-ap-idx="${idx}">${loadOpts}</select>
                    <select class="autopilot-modal-select" data-ap-field="provider" data-ap-idx="${idx}">${provOpts}</select>
                    <select class="autopilot-modal-select" data-ap-field="model" data-ap-idx="${idx}">${modelOpts}</select>
                    <select class="autopilot-modal-select" data-ap-field="reasoning_effort" data-ap-idx="${idx}">${effOpts}</select>
                    <button type="button" class="btn btn-sm btn-danger" data-ap-del="${idx}" title="Bu fazı sil">🗑️</button>
                  </div>
                </div>
                <div>
                  <div class="autopilot-modal-field-label">📝 Bu Fazda Yapılacaklar (İstediğiniz gibi düzenleyebilirsiniz):</div>
                  <textarea class="autopilot-modal-textarea" data-ap-field="description" data-ap-idx="${idx}" rows="3">${escapeHtml(p.description || "")}</textarea>
                </div>
                <div>
                  <div class="autopilot-modal-field-label">📦 Üretilecek / Kaydedilecek Çıktılar (her satıra bir madde):</div>
                  <textarea class="autopilot-modal-textarea" data-ap-field="deliverables" data-ap-idx="${idx}" rows="3" style="min-height:66px;">${escapeHtml(delivText)}</textarea>
                </div>
              </div>
            `;
          }

          return `
            <div class="autopilot-modal-phase ${p.is_review ? "is-review" : ""}">
              <div class="autopilot-phase-top">
                <div style="font-size:14.5px;">${phaseIcon} <b>Faz ${p.index} — ${escapeHtml(p.title || "")}</b> ${roleTag}</div>
                <div class="autopilot-phase-meta">
                  <span class="ai-pill ${escapeHtml(prov)}">${escapeHtml(getProviderMeta(prov, "chat").label)}</span>
                  <span class="mode-tag">${escapeHtml(getModelDisplayLabel(prov, curModel))}${
                    p.reasoning_effort ? " • " + escapeHtml(p.reasoning_effort) : ""
                  }</span>
                </div>
              </div>
              <div style="font-size:13.5px;line-height:1.55;color:var(--text-primary);white-space:pre-wrap;">${escapeHtml(p.description || "")}</div>
              ${
                (p.deliverables || []).length
                  ? `<ul style="margin:2px 0 0 18px;font-size:13px;color:var(--text-secondary);line-height:1.5;">${(
                      p.deliverables || []
                    )
                      .map((d) => `<li>${escapeHtml(d)}</li>`)
                      .join("")}</ul>`
                  : ""
              }
            </div>
          `;
        })
        .join("");

      const modalFooterHtml = isEditable
        ? `
          <div class="autopilot-revise-wrap">
            <input id="apReviseInput" type="text" class="autopilot-revise-input" style="padding:7px 10px;font-size:13px;" placeholder="Planı AI ile revize et (ör. 2. faza ses efektleri ve kayıt sistemi ekle)..." />
            <button type="button" class="btn btn-sm" data-ap-action="revise">↻ Planı Revize Et</button>
            <button type="button" class="btn btn-sm" data-ap-action="add_phase">+ Faz Ekle</button>
          </div>
          <div style="display:flex;gap:8px;align-items:center;">
            <button type="button" class="btn btn-sm" data-ap-action="close_modal">Kapat</button>
            <button type="button" class="btn btn-primary" data-ap-action="start" style="padding:8px 18px;font-size:13.5px;font-weight:700;">🚀 Projeyi Başlat</button>
          </div>
        `
        : `
          <span style="font-size:12.5px;color:var(--text-muted);">${doneCount}/${phases.length} faz tamamlandı (%${pct})</span>
          <button type="button" class="btn btn-sm btn-primary" data-ap-action="close_modal">Kapat</button>
        `;

      const planAtts = Array.isArray(plan.attachments) ? plan.attachments : [];
      const planAttChipsHtml = planAtts.length
        ? `<div style="display:flex;flex-wrap:wrap;gap:6px;padding:8px 18px;border-bottom:1px solid var(--border);background:var(--bg-surface-2, rgba(255,255,255,0.02));font-size:12px;align-items:center;">
            <span style="color:var(--text-muted);font-weight:600;">📎 Plana Dahil Edilen Dosyalar (${planAtts.length}):</span>
            ${planAtts.map((a) => `<span class="mode-tag" style="font-size:11.5px;">📄 ${escapeHtml(a.filename || "dosya")}</span>`).join("")}
          </div>`
        : "";

      modalBox.innerHTML = `
        <div class="autopilot-modal-header">
          <div style="display:flex;align-items:center;gap:10px;min-width:0;flex:1;">
            <span class="autopilot-status-badge ${escapeHtml(plan.status)}" style="font-size:12px;">${stLabel}</span>
            <div style="min-width:0;">
              <div style="font-size:15px;font-weight:700;color:var(--text-primary);">🗺️ Otopilot Proje Planı</div>
              <div style="font-size:12.5px;color:var(--text-secondary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(plan.goal)}</div>
            </div>
          </div>
          <button type="button" class="btn btn-sm" data-ap-action="close_modal">✕</button>
        </div>
        ${planAttChipsHtml}
        ${plan.status_note ? `<div class="autopilot-status-note" style="font-size:12.5px;padding:8px 18px;">${escapeHtml(plan.status_note)}</div>` : ""}
        <div class="autopilot-modal-body">${modalPhasesHtml}</div>
        <div class="autopilot-modal-footer">${modalFooterHtml}</div>
      `;
    } else {
      modal.classList.add("hidden");
    }
  }

  syncAutopilotTickTimer();
}

function bindAutopilotEvents() {
  const toggleBtn = document.getElementById("btnToggleAutopilot");
  if (toggleBtn) {
    toggleBtn.onclick = () => {
      state.autopilotMode = !state.autopilotMode;
      renderAutopilotConfigBar();
    };
  }

  const chipsEl = document.getElementById("autopilotOrderChips");
  if (chipsEl) {
    chipsEl.onclick = (e) => {
      const btn = e.target.closest("[data-ap-move]");
      if (!btn) return;
      const idx = Number(btn.dataset.apMove);
      const dir = Number(btn.dataset.apDir);
      const next = [...state.autopilotOrder];
      const swapIdx = idx + dir;
      if (swapIdx >= 0 && swapIdx < next.length) {
        [next[idx], next[swapIdx]] = [next[swapIdx], next[idx]];
        state.autopilotOrder = next;
        localStorage.setItem("relay_autopilot_order", JSON.stringify(next));
        renderAutopilotConfigBar();
      }
    };
  }

  const pctInp = document.getElementById("autopilotQuotaPct");
  if (pctInp) {
    pctInp.onchange = () => {
      const v = Math.max(1, Math.min(50, Number(pctInp.value || 10)));
      state.autopilotQuotaThreshold = v;
      localStorage.setItem("relay_autopilot_quota_pct", String(v));
    };
  }

  const polSel = document.getElementById("autopilotQuotaPolicy");
  if (polSel) {
    polSel.onchange = () => {
      state.autopilotQuotaPolicy = polSel.value;
      localStorage.setItem("relay_autopilot_quota_policy", polSel.value);
    };
  }

  const revChk = document.getElementById("autopilotCrossReview");
  if (revChk) {
    revChk.onchange = () => {
      state.autopilotCrossReview = revChk.checked;
      localStorage.setItem("relay_autopilot_cross_review", revChk.checked ? "1" : "0");
    };
  }

  const pProvSel = document.getElementById("autopilotPlannerProv");
  const pModSel = document.getElementById("autopilotPlannerModel");
  const pEffSel = document.getElementById("autopilotPlannerEffort");
  if (pProvSel) {
    pProvSel.onchange = () => {
      state.autopilotPlannerProvider = pProvSel.value || "auto";
      state.autopilotPlannerModel = "";
      state.autopilotPlannerEffort = "";
      localStorage.setItem("relay_ap_planner_prov", state.autopilotPlannerProvider);
      localStorage.setItem("relay_ap_planner_model", "");
      localStorage.setItem("relay_ap_planner_effort", "");
      renderAutopilotConfigBar();
    };
  }
  if (pModSel) {
    pModSel.onchange = () => {
      state.autopilotPlannerModel = pModSel.value || "";
      state.autopilotPlannerEffort = "";
      localStorage.setItem("relay_ap_planner_model", state.autopilotPlannerModel);
      renderAutopilotConfigBar();
    };
  }
  if (pEffSel) {
    pEffSel.onchange = () => {
      state.autopilotPlannerEffort = pEffSel.value || "";
      localStorage.setItem("relay_ap_planner_effort", state.autopilotPlannerEffort);
    };
  }

  const handleApChange = async (e) => {
    const el = e.target.closest("[data-ap-field]");
    if (!el || !state.autopilotPlan) return;
    const idx = Number(el.dataset.apIdx);
    const field = el.dataset.apField;
    const phase = state.autopilotPlan.phases?.[idx];
    if (!phase) return;

    if (field === "deliverables") {
      phase.deliverables = el.value
        .split("\n")
        .map((s) => s.trim())
        .filter(Boolean);
    } else if (field === "provider") {
      phase.provider = el.value;
      const rec = pickClientModelForLoad(phase.provider, phase.load || "medium", Boolean(phase.is_review));
      phase.model = rec.model;
      phase.reasoning_effort = rec.effort;
      renderAutopilotPlanCard();
    } else if (field === "load") {
      phase.load = el.value;
      const rec = pickClientModelForLoad(phase.provider, phase.load, Boolean(phase.is_review));
      phase.model = rec.model;
      phase.reasoning_effort = rec.effort;
      renderAutopilotPlanCard();
    } else if (field === "model") {
      phase.model = el.value;
      const cat = state.catalogs[phase.provider] || { models: [] };
      const mObj = (cat.models || []).find((m) => m.id === phase.model);
      const effs = mObj?.efforts || [];
      if (effs.length && !effs.includes(phase.reasoning_effort)) {
        phase.reasoning_effort = mObj.default_effort || effs[0];
      } else if (!effs.length) {
        phase.reasoning_effort = null;
      }
      renderAutopilotPlanCard();
    } else {
      phase[field] = el.value;
    }
    await saveAutopilotDraftChanges();
  };

  const handleApClick = async (e) => {
    const delBtn = e.target.closest("[data-ap-del]");
    if (delBtn && state.autopilotPlan) {
      const idx = Number(delBtn.dataset.apDel);
      state.autopilotPlan.phases.splice(idx, 1);
      state.autopilotPlan.phases.forEach((p, i) => (p.index = i + 1));
      await saveAutopilotDraftChanges();
      renderAutopilotPlanCard();
      return;
    }

    const actBtn = e.target.closest("[data-ap-action]");
    if (!actBtn || !state.autopilotPlan) return;
    const act = actBtn.dataset.apAction;
    const pid = state.autopilotPlan.id;

    if (act === "open_modal") {
      state.autopilotModalOpen = true;
      renderAutopilotPlanCard();
    } else if (act === "close_modal") {
      state.autopilotModalOpen = false;
      renderAutopilotPlanCard();
    } else if (act === "toggle_collapse") {
      state.autopilotCollapsed = !state.autopilotCollapsed;
      renderAutopilotPlanCard();
    } else if (act === "add_phase") {
      const prov = state.autopilotOrder[0] || "codex";
      const rec = pickClientModelForLoad(prov, "medium", false);
      const revIdx = state.autopilotPlan.phases.findIndex((p) => p.is_review);
      const newPhase = {
        id: `ph-${Date.now().toString(36)}`,
        index: 1,
        title: "Yeni Faz",
        load: "medium",
        description: "",
        deliverables: [],
        acceptance_criteria: "",
        provider: prov,
        model: rec.model,
        reasoning_effort: rec.effort,
        is_review: false,
        is_rework: false,
        status: "pending",
      };
      if (revIdx >= 0) state.autopilotPlan.phases.splice(revIdx, 0, newPhase);
      else state.autopilotPlan.phases.push(newPhase);
      state.autopilotPlan.phases.forEach((p, i) => (p.index = i + 1));
      await saveAutopilotDraftChanges();
      renderAutopilotPlanCard();
    } else if (act === "revise") {
      const revInp = document.getElementById("apReviseInput");
      const note = revInp?.value.trim();
      if (!note) {
        alert("Lütfen revizyon notunuzu yazın.");
        return;
      }
      actBtn.disabled = true;
      actBtn.textContent = "⏳ Revize ediliyor...";
      try {
        const data = await apiFetch(`/api/autopilot/${pid}/revise`, {
          method: "POST",
          body: {
            revision_note: note,
            planner_provider:
              state.autopilotPlannerProvider && state.autopilotPlannerProvider !== "auto"
                ? state.autopilotPlannerProvider
                : null,
            planner_model: state.autopilotPlannerModel || null,
            planner_effort: state.autopilotPlannerEffort || null,
          },
        });
        state.autopilotPlan = data.plan;
        renderAutopilotPlanCard();
      } catch (err) {
        alert(`Revizyon hatası: ${err.message}`);
      }
    } else if (act === "start") {
      await saveAutopilotDraftChanges();
      state.autopilotModalOpen = false;
      state.autopilotMode = false;
      state.autopilotCollapsed = false;
      state.autopilotPhaseStartedAt = Date.now();
      state.autopilotLiveActivity = "🚀 Otopilot başlatıldı — kota kontrol ediliyor...";
      const data = await apiFetch(`/api/autopilot/${pid}/start`, { method: "POST" });
      state.autopilotPlan = data.plan;
      renderAutopilotConfigBar();
      renderAutopilotPlanCard();
      const sc = document.getElementById("messagesScroll");
      if (sc) sc.scrollTop = 0;
    } else if (act === "pause") {
      const data = await apiFetch(`/api/autopilot/${pid}/pause`, { method: "POST" });
      state.autopilotPlan = data.plan;
      renderAutopilotPlanCard();
    } else if (act === "skip") {
      const data = await apiFetch(`/api/autopilot/${pid}/skip`, { method: "POST" });
      state.autopilotPlan = data.plan;
      renderAutopilotPlanCard();
    } else if (act === "cancel") {
      const data = await apiFetch(`/api/autopilot/${pid}/cancel`, { method: "POST" });
      state.autopilotPlan = data.plan;
      renderAutopilotPlanCard();
    } else if (act === "delete") {
      await apiFetch(`/api/autopilot/${pid}`, { method: "DELETE" });
      state.autopilotPlan = null;
      state.autopilotModalOpen = false;
      renderAutopilotPlanCard();
    }
  };

  ["autopilotPlanHost", "autopilotPlanModalBox", "autopilotLiveChatHost"].forEach((id) => {
    const node = document.getElementById(id);
    if (node) {
      node.onchange = handleApChange;
      node.onclick = handleApClick;
    }
  });
  const apModal = document.getElementById("autopilotPlanModal");
  if (apModal) {
    apModal.addEventListener("click", (e) => {
      if (e.target === apModal) {
        state.autopilotModalOpen = false;
        renderAutopilotPlanCard();
      }
    });
  }

  // Quota compact drawer toggle (for half-screen / narrow viewports)
  const btnToggleQuota = document.getElementById("btnToggleQuotaCompact");
  const quotaPanelEl = document.getElementById("quotaPanel");
  if (btnToggleQuota && quotaPanelEl) {
    btnToggleQuota.onclick = (e) => {
      e.stopPropagation();
      const exp = quotaPanelEl.classList.toggle("expanded");
      btnToggleQuota.textContent = exp ? "▴" : "▾";
    };
    const qHeader = quotaPanelEl.querySelector(".quota-panel-header");
    if (qHeader) {
      qHeader.addEventListener("click", (e) => {
        if (e.target.closest("button")) return;
        if (window.innerWidth <= 1260) {
          const exp = quotaPanelEl.classList.toggle("expanded");
          btnToggleQuota.textContent = exp ? "▴" : "▾";
        }
      });
    }
  }

  renderAutopilotConfigBar();
  bindMultiAndScheduleEvents();
}

// ------------------------------------------------------------------
// Multi-Send (Çoklu Gönder) & Scheduled Tasks (Zamanlamalı Görev)
// ------------------------------------------------------------------
function toLocalDatetimeInputValue(dateObj) {
  const pad = (n) => String(n).padStart(2, "0");
  return `${dateObj.getFullYear()}-${pad(dateObj.getMonth() + 1)}-${pad(dateObj.getDate())}T${pad(
    dateObj.getHours()
  )}:${pad(dateObj.getMinutes())}`;
}

function renderFeatureBars() {
  const btnMulti = document.getElementById("btnToggleMultiSend");
  const multiBar = document.getElementById("multiSendBar");
  const btnSched = document.getElementById("btnToggleSchedule");
  const schedBar = document.getElementById("scheduleConfigBar");
  const sendBtn = document.getElementById("btnSend");

  if (btnMulti) btnMulti.classList.toggle("active", Boolean(state.multiSendMode));
  if (multiBar) multiBar.classList.toggle("hidden", !state.multiSendMode);
  if (btnSched) btnSched.classList.toggle("active", Boolean(state.scheduleMode));
  if (schedBar) schedBar.classList.toggle("hidden", !state.scheduleMode);

  if (sendBtn && !state.autopilotMode) {
    if (state.scheduleMode) {
      const dtVal = document.getElementById("scheduleDateTimeInput")?.value || "";
      const hhmm = dtVal.includes("T") ? dtVal.split("T")[1].slice(0, 5) : "";
      sendBtn.textContent = hhmm ? `⏰ Zamanla (${hhmm})` : "⏰ Zamanla";
    } else if (state.multiSendMode && state.multiSendProviders.length >= 2) {
      sendBtn.textContent = `🔀 ${state.multiSendProviders.length} AI'a Gönder ↵`;
    } else {
      sendBtn.textContent = "Gönder ↵";
    }
  }
}

async function loadScheduledTasks(threadId = null) {
  try {
    const tid = threadId || state.activeThread?.id;
    const url = tid ? `/api/schedules?thread_id=${encodeURIComponent(tid)}` : "/api/schedules";
    const data = await apiFetch(url);
    state.scheduledTasks = (data.tasks || []).filter(
      (t) => t.status === "pending" || t.status === "running"
    );
  } catch (_e) {
    state.scheduledTasks = [];
  }
  renderScheduledTasksHost();
}

function renderScheduledTasksHost() {
  const host = document.getElementById("scheduledTasksHost");
  if (!host) return;
  const tid = state.activeThread?.id;
  const list = state.scheduledTasks.filter(
    (t) => (!tid || t.thread_id === tid) && (t.status === "pending" || t.status === "running")
  );
  if (!list.length) {
    host.classList.add("hidden");
    host.innerHTML = "";
    return;
  }
  host.classList.remove("hidden");
  host.innerHTML = list
    .map((t) => {
      const dt = new Date(t.scheduled_for);
      const timeLbl = dt.toLocaleString("tr-TR", {
        day: "2-digit",
        month: "short",
        hour: "2-digit",
        minute: "2-digit",
      });
      const diffMins = Math.max(0, Math.round((t.scheduled_for - Date.now()) / 60000));
      const relLbl =
        t.status === "running"
          ? "Çalışıyor..."
          : diffMins >= 60
          ? `${Math.floor(diffMins / 60)}s ${diffMins % 60}dk kaldı`
          : `${diffMins} dk kaldı`;
      const provs =
        t.multi_providers && t.multi_providers.length >= 2
          ? t.multi_providers.map((p) => getProviderMeta(p, t.mode || "chat").label).join(" + ")
          : getProviderMeta(t.provider, t.mode || "chat").label;
      return `
        <div class="scheduled-task-card">
          <div class="scheduled-task-meta">
            <span class="mode-tag" style="background:rgba(59,130,246,0.22);color:#93c5fd;">⏰ ${escapeHtml(timeLbl)} (${escapeHtml(relLbl)})</span>
            <span class="mode-tag">${escapeHtml(provs)}</span>
            <span class="scheduled-task-preview" title="${escapeHtml(t.content)}">${escapeHtml(t.content)}</span>
          </div>
          <button type="button" class="btn btn-sm btn-danger" data-del-sched="${escapeHtml(t.id)}" title="Zamanlanmış görevi iptal et">✕</button>
        </div>
      `;
    })
    .join("");
}

function bindMultiAndScheduleEvents() {
  const btnMulti = document.getElementById("btnToggleMultiSend");
  if (btnMulti) {
    btnMulti.onclick = () => {
      state.multiSendMode = !state.multiSendMode;
      if (state.multiSendMode && state.autopilotMode) {
        state.autopilotMode = false;
        renderAutopilotConfigBar();
      }
      renderFeatureBars();
    };
  }

  const multiBar = document.getElementById("multiSendBar");
  if (multiBar) {
    multiBar.onchange = () => {
      const checked = Array.from(multiBar.querySelectorAll('input[type="checkbox"]:checked')).map(
        (el) => el.value
      );
      state.multiSendProviders = checked;
      renderFeatureBars();
    };
  }

  const btnSched = document.getElementById("btnToggleSchedule");
  const dtInput = document.getElementById("scheduleDateTimeInput");
  if (btnSched) {
    btnSched.onclick = () => {
      state.scheduleMode = !state.scheduleMode;
      if (state.scheduleMode) {
        if (state.autopilotMode) {
          state.autopilotMode = false;
          renderAutopilotConfigBar();
        }
        if (dtInput && !dtInput.value) {
          const def = new Date(Date.now() + 60 * 60 * 1000);
          def.setSeconds(0, 0);
          dtInput.value = toLocalDatetimeInputValue(def);
        }
      }
      renderFeatureBars();
    };
  }

  if (dtInput) {
    dtInput.onchange = () => renderFeatureBars();
  }

  const schedBar = document.getElementById("scheduleConfigBar");
  if (schedBar) {
    schedBar.onclick = (e) => {
      const btn = e.target.closest(".sched-quick-btn");
      if (!btn || !dtInput) return;
      const mins = Number(btn.dataset.schedMins || 0);
      let target;
      if (btn.dataset.schedPreset === "tomorrow9") {
        target = new Date();
        target.setDate(target.getDate() + 1);
        target.setHours(9, 0, 0, 0);
      } else {
        target = new Date(Date.now() + mins * 60 * 1000);
        target.setSeconds(0, 0);
      }
      dtInput.value = toLocalDatetimeInputValue(target);
      renderFeatureBars();
    };
  }

  const schedHost = document.getElementById("scheduledTasksHost");
  if (schedHost) {
    schedHost.onclick = async (e) => {
      const delBtn = e.target.closest("[data-del-sched]");
      if (!delBtn) return;
      const sid = delBtn.dataset.delSched;
      await apiFetch(`/api/schedules/${encodeURIComponent(sid)}`, { method: "DELETE" });
      state.scheduledTasks = state.scheduledTasks.filter((t) => t.id !== sid);
      renderScheduledTasksHost();
    };
  }

  // Refresh countdown text every 30s
  setInterval(() => {
    if (state.scheduledTasks.length) renderScheduledTasksHost();
  }, 30000);
}

// ------------------------------------------------------------------
// Boot
// ------------------------------------------------------------------
async function init() {
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
    navigator.serviceWorker.addEventListener("message", (event) => {
      const d = event.data || {};
      if (d.type === "relay_focus_thread" && d.thread_id) {
        if (!state.activeThread || state.activeThread.id !== d.thread_id) {
          selectThread(d.thread_id);
        }
      }
    });
  }
  applyAppearance(state.theme, state.fontSize);
  bindEvents();
  connectWebSocket();
  await Promise.all([loadHealth(), loadThreads(), loadQuotas(false), loadUpdateStatus(true), loadTemplates(), loadVoiceStatus()]);
  await syncLocalHistory(false);
  updateSidebarTabUi();
  renderTopbar();
  renderComposerState();
  renderMessages();
  setInterval(() => {
    if (!document.hidden) loadQuotas(false);
  }, 120000);
}

// Re-render math formulas once deferred KaTeX script finishes loading
window.addEventListener("load", () => {
  if (state.messages && state.messages.length) {
    renderMessages(false);
  }
});

// Clear unread indicator ONLY for the currently open thread when user returns to Relay window
const _clearActiveUnreadOnReturn = () => {
  if (!document.hidden && state.activeThread && state.unreadThreadIds.has(state.activeThread.id)) {
    markThreadRead(state.activeThread.id);
    renderSidebarList();
  }
};
window.addEventListener("focus", _clearActiveUnreadOnReturn);
document.addEventListener("visibilitychange", _clearActiveUnreadOnReturn);

init();
