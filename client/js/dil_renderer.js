import { escapeHtml } from "./state.js";

const UNSAFE_EXPR_RE =
  /\b(window|document|globalThis|self|top|parent|frames|Function|eval|fetch|XMLHttpRequest|WebSocket|localStorage|sessionStorage|cookie|constructor|__proto__|prototype|import|require|process|Reflect|Proxy|getPrototypeOf|defineProperty|setPrototypeOf|this)\b/;

/**
 * Prevents computed bracket property-access sandbox escapes such as
 * `""["con"+"structor"]` or `obj[keyExpr]` while allowing normal array literals
 * (`[["a","b"]]`) and simple numeric/index lookups (`t[0]`, `mixdone[i]`).
 */
export function isSafeDilExpr(expr) {
  const clean = String(expr || "").trim();
  if (!clean || clean.length > 4000 || UNSAFE_EXPR_RE.test(clean)) return false;
  // Block any bracket property access after an expression/identifier/closing token
  // unless the index inside `[...]` is strictly a plain integer or single short identifier.
  const bracketAccessRe = /([\w$)\]"'`])\s*\[([^\[\]]*)\]/g;
  let m;
  while ((m = bracketAccessRe.exec(clean)) !== null) {
    const inner = m[2].trim();
    if (!/^(?:\d+|[a-zA-Z_$][\w$]{0,18})$/.test(inner)) {
      return false;
    }
  }
  return true;
}

export function evalSafeDilExpr(expr, scope = {}) {
  const clean = String(expr || "").trim();
  if (!isSafeDilExpr(clean)) return undefined;
  try {
    const safeScope = {
      ...scope,
      DIL: {
        useState: (initial) => [typeof initial === "function" ? initial() : initial, () => {}],
      },
      Math,
      Number,
      String,
      Boolean,
      Array,
      Object,
      JSON,
      parseInt,
      parseFloat,
      isNaN,
      isFinite,
    };
    const keys = Object.keys(safeScope);
    const vals = keys.map((k) => safeScope[k]);
    const fn = new Function(...keys, `"use strict"; return (${clean});`);
    return fn(...vals);
  } catch {
    return undefined;
  }
}

/**
 * Extracts balanced `{@body ...}` statements (even with nested braces/arrows)
 * and populates `scope` with declared variables (`const x = ...`, `const [a,b] = DIL.useState(...)`).
 */
export function extractDilBodyDeclarations(text, scope = {}) {
  let out = "";
  let i = 0;
  const n = text.length;

  while (i < n) {
    const start = text.indexOf("{@body", i);
    if (start === -1) {
      out += text.slice(i);
      break;
    }
    out += text.slice(i, start);

    // Find matching closing '}' respecting strings and nested braces
    let depth = 0;
    let inStr = null;
    let escaped = false;
    let j = start;
    let end = -1;
    while (j < n) {
      const ch = text[j];
      if (inStr) {
        if (escaped) {
          escaped = false;
        } else if (ch === "\\") {
          escaped = true;
        } else if (ch === inStr) {
          inStr = null;
        }
      } else {
        if (ch === '"' || ch === "'" || ch === "`") {
          inStr = ch;
        } else if (ch === "{") {
          depth++;
        } else if (ch === "}") {
          depth--;
          if (depth === 0) {
            end = j;
            break;
          }
        }
      }
      j++;
    }

    if (end === -1) {
      out += text.slice(start);
      break;
    }

    const stmt = text.slice(start + 6, end).trim();
    _execSafeDilDecl(stmt, scope);
    i = end + 1;
    if (text[i] === "\n") i++;
  }
  return out;
}

function _execSafeDilDecl(stmt, scope) {
  if (!stmt || UNSAFE_EXPR_RE.test(stmt)) return;
  // Array destructuring: const [a, setA] = DIL.useState(...)
  const arrDestr = stmt.match(/^(?:const|let|var)\s+\[([^\]]+)\]\s*=\s*([\s\S]+?);?$/);
  if (arrDestr) {
    const names = arrDestr[1].split(",").map((s) => s.trim()).filter(Boolean);
    const val = evalSafeDilExpr(arrDestr[2], scope);
    if (Array.isArray(val)) {
      names.forEach((name, idx) => {
        if (/^[a-zA-Z_$][\w$]*$/.test(name)) scope[name] = val[idx];
      });
    }
    return;
  }
  // Simple binding: const foo = ...
  const simple = stmt.match(/^(?:const|let|var)\s+([a-zA-Z_$][\w$]*)\s*=\s*([\s\S]+?);?$/);
  if (simple) {
    const val = evalSafeDilExpr(simple[2], scope);
    if (val !== undefined) scope[simple[1]] = val;
    return;
  }
  // Multiple semicolon-separated declarations inside one {@body ...}
  if (stmt.includes(";")) {
    for (const part of stmt.split(";")) {
      const p = part.trim();
      if (p) _execSafeDilDecl(p, scope);
    }
  }
}

/**
 * Finds balanced `{...}` expression starting at `openIdx` (pointing at `{`).
 * Returns index of matching `}` or -1.
 */
function _findMatchingBrace(str, openIdx) {
  let depth = 0;
  let inStr = null;
  let escaped = false;
  for (let i = openIdx; i < str.length; i++) {
    const ch = str[i];
    if (inStr) {
      if (escaped) escaped = false;
      else if (ch === "\\") escaped = true;
      else if (ch === inStr) inStr = null;
    } else {
      if (ch === '"' || ch === "'" || ch === "`") inStr = ch;
      else if (ch === "{") depth++;
      else if (ch === "}") {
        depth--;
        if (depth === 0) return i;
      }
    }
  }
  return -1;
}

/**
 * Expands Svelte/DIL `{#each arr as item, idx}...{/each}` and `{#if cond}...{/if}`
 * blocks safely using `scope`.
 */
export function expandDilControlFlow(markup, scope = {}) {
  let out = String(markup || "");
  // First extract any nested {@body ...} inside the block
  out = extractDilBodyDeclarations(out, scope);

  // Expand {#each ...}
  let guard = 0;
  while (out.includes("{#each ") && guard++ < 20) {
    const start = out.indexOf("{#each ");
    const headerEnd = _findMatchingBrace(out, start);
    if (headerEnd === -1) break;
    const header = out.slice(start + 7, headerEnd).trim();
    const m = header.match(/^([\s\S]+?)\s+as\s+([a-zA-Z_$][\w$]*)(?:\s*,\s*([a-zA-Z_$][\w$]*))?$/);
    if (!m) break;

    // Find matching {/each} respecting nested {#each}
    let depth = 1;
    let scan = headerEnd + 1;
    let closeStart = -1;
    while (depth > 0 && scan < out.length) {
      const nextOpen = out.indexOf("{#each ", scan);
      const nextClose = out.indexOf("{/each}", scan);
      if (nextClose === -1) break;
      if (nextOpen !== -1 && nextOpen < nextClose) {
        depth++;
        scan = nextOpen + 7;
      } else {
        depth--;
        if (depth === 0) closeStart = nextClose;
        scan = nextClose + 7;
      }
    }
    if (closeStart === -1) break;

    const body = out.slice(headerEnd + 1, closeStart);
    const arr = evalSafeDilExpr(m[1], scope);
    const itemVar = m[2];
    const idxVar = m[3];

    let rendered = "";
    if (Array.isArray(arr) && arr.length <= 200) {
      rendered = arr
        .map((item, idx) => {
          const childScope = { ...scope, [itemVar]: item };
          if (idxVar) childScope[idxVar] = idx;
          const expanded = expandDilControlFlow(body, childScope);
          return evaluateDilBraces(expanded, childScope);
        })
        .join("\n");
    }
    out = out.slice(0, start) + rendered + out.slice(closeStart + 7);
  }

  // Expand {#if cond}...{:else}...{/if}
  guard = 0;
  while (out.includes("{#if ") && guard++ < 20) {
    const start = out.indexOf("{#if ");
    const headerEnd = _findMatchingBrace(out, start);
    if (headerEnd === -1) break;
    const condExpr = out.slice(start + 5, headerEnd).trim();
    const closeStart = out.indexOf("{/if}", headerEnd + 1);
    if (closeStart === -1) break;
    const inner = out.slice(headerEnd + 1, closeStart);
    const elseIdx = inner.indexOf("{:else}");
    const truthy = Boolean(evalSafeDilExpr(condExpr, scope));
    const chosen = elseIdx >= 0 ? (truthy ? inner.slice(0, elseIdx) : inner.slice(elseIdx + 7)) : truthy ? inner : "";
    out = out.slice(0, start) + chosen + out.slice(closeStart + 5);
  }

  return out;
}

/**
 * Evaluates inline `{expr}` and `attr={expr}` inside a DIL widget while ignoring
 * handler props (`onChange={...}`, `onClick={...}`) and LaTeX braces.
 */
export function evaluateDilBraces(markup, scope = {}) {
  let out = "";
  let i = 0;
  const n = markup.length;

  while (i < n) {
    const open = markup.indexOf("{", i);
    if (open === -1) {
      out += markup.slice(i);
      break;
    }
    const close = _findMatchingBrace(markup, open);
    if (close === -1) {
      out += markup.slice(i);
      break;
    }

    const before = markup.slice(i, open);
    const expr = markup.slice(open + 1, close).trim();

    // Skip control tags if any remain
    if (/^[#/:@]/.test(expr)) {
      out += before;
      i = close + 1;
      continue;
    }

    // Check if preceded by attr=
    const attrMatch = before.match(/([a-zA-Z_:][\w:.-]*)=$/);
    if (attrMatch) {
      const attrName = attrMatch[1];
      if (/^on[A-Z]/.test(attrName)) {
        // Strip interactive JS event handlers safely
        out += before.slice(0, before.length - attrMatch[0].length);
        i = close + 1;
        continue;
      }
      const val = evalSafeDilExpr(expr, scope);
      if (val !== undefined && val !== null && typeof val !== "function") {
        const strVal = typeof val === "object" ? JSON.stringify(val) : String(val);
        out += before + `"${strVal.replace(/"/g, "&quot;")}"`;
      } else {
        out += before + `""`;
      }
      i = close + 1;
      continue;
    }

    // Plain text expression {expr}
    const val = evalSafeDilExpr(expr, scope);
    if (val !== undefined && val !== null && typeof val !== "function" && typeof val !== "object") {
      out += before + String(val);
    } else {
      // Unresolvable expression inside DIL block: hide raw JS noise if it looks like code
      const looksLikeCode = /=>|\.\w+\(|\[[^\]]+\]/.test(expr);
      out += before + (looksLikeCode ? "" : `{${expr}}`);
    }
    i = close + 1;
  }
  return out;
}

function _parseAttrs(attrStr) {
  const attrs = {};
  const re = /([a-zA-Z_:][\w:.-]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g;
  let m;
  while ((m = re.exec(attrStr || "")) !== null) {
    attrs[m[1].toLowerCase()] = m[2] ?? m[3] ?? m[4] ?? "true";
  }
  return attrs;
}

function _safeCssColor(val) {
  const s = String(val || "").trim();
  if (!s) return "";
  if (/^#[0-9a-fA-F]{3,8}$/.test(s)) return s;
  if (/^(?:rgb|hsl)a?\([\d.,\s%]+\)$/.test(s)) return s;
  if (/^[a-zA-Z]{3,20}$/.test(s)) return s;
  return "";
}

function _safeCssLen(val) {
  const s = String(val || "").trim();
  if (/^\d+(?:\.\d+)?$/.test(s)) return `${s}px`;
  if (/^\d+(?:\.\d+)?(?:px|%|em|rem)$/.test(s)) return s;
  return "";
}

function _formatInlineRich(text, renderInlineFn) {
  // Preserve already-rendered HTML tags inside DIL while applying bold/italic to text segments
  return String(text || "")
    .split(/(<[^>]+>)/g)
    .map((part) => {
      if (part.startsWith("<") && part.endsWith(">")) return part;
      return renderInlineFn ? renderInlineFn(escapeHtml(part)) : escapeHtml(part);
    })
    .join("");
}

/**
 * Converts a ChatGPT DIL block (`<box>...</box>` or `<card>...</card>`) into clean,
 * readable, XSS-safe Relay HTML (interactive checklists, progress bars, tables, SVG diagrams, cards).
 */
export function renderDilWidgetBlock(rawBlock, scope, helpers) {
  const { renderInlineFormatting, sanitizeAndNormalizeSvg } = helpers;
  const localScope = { ...(scope || {}) };

  let s = expandDilControlFlow(rawBlock, localScope);
  s = evaluateDilBraces(s, localScope);

  // Clean stray ChatGPT citation tags inside widget
  s = s.replace(/<Cite\b[^>]*\/?>/gi, "");

  // Protect any <svg>...</svg> inside this DIL block first
  const svgHold = [];
  s = s.replace(/<svg\b[\s\S]*?<\/svg>/gi, (svgRaw) => {
    const idx = svgHold.length;
    svgHold.push(`<div class="svg-diagram-wrap">${sanitizeAndNormalizeSvg(svgRaw)}</div>`);
    return `@@DIL_SVG_${idx}@@`;
  });

  // 1) Horizontal bar / progress bar pattern:
  //    <box ... background="surface-tertiary" ...><box ... background="#color" width="55%" .../></box>
  s = s.replace(
    /<box\b([^>]*background="surface-tertiary"[^>]*)>\s*<box\b([^>]*)\/>\s*<\/box>/gi,
    (_m, outerA, innerA) => {
      const oa = _parseAttrs(outerA);
      const ia = _parseAttrs(innerA);
      const h = _safeCssLen(oa.height || ia.height) || "8px";
      const w = _safeCssLen(ia.width) || "0%";
      const col = _safeCssColor(ia.background) || "var(--accent, #3b82f6)";
      return `<div class="dil-bar-track" style="height:${h};"><div class="dil-bar-fill" style="width:${w};background:${col};height:100%;"></div></div>`;
    }
  );

  // 2) Self-closing UI controls
  s = s.replace(/<spacer\b[^>]*\/?>/gi, '<span class="dil-spacer"></span>');
  s = s.replace(/<divider\b[^>]*\/?>/gi, '<hr class="dil-divider" />');
  s = s.replace(/<AsyncImage\b[^>]*\/?>/gi, "");
  s = s.replace(/<Entity\b([^>]*)\/?>/gi, (_m, aStr) => {
    const a = _parseAttrs(aStr);
    const name = a.name || a.title || a.label || "";
    return name ? `<span class="dil-text dil-text-bold">${escapeHtml(name)}</span>` : "";
  });
  s = s.replace(/<Link\b([^>]*)>([\s\S]*?)<\/Link>/gi, (_m, aStr, inner) => {
    const a = _parseAttrs(aStr);
    const url = (a.url || a.href || "").trim();
    if (/^https?:\/\//i.test(url)) {
      return `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${inner}</a>`;
    }
    return `<span class="dil-badge">${inner}</span>`;
  });
  s = s.replace(/<slider\b([^>]*)\/?>/gi, (_m, aStr) => {
    const a = _parseAttrs(aStr);
    const val = escapeHtml(a.value ?? "");
    return val ? `<span class="dil-control-pill">Ayar: ${val}</span>` : "";
  });
  s = s.replace(/<segmented-control\b([^>]*)\/?>/gi, (_m, aStr) => {
    const a = _parseAttrs(aStr);
    try {
      const opts = JSON.parse((a.options || "[]").replace(/&quot;/g, '"'));
      if (Array.isArray(opts) && opts.length) {
        const cur = String(a.value ?? "");
        const pills = opts
          .map((o) => {
            const lbl = escapeHtml(o.label ?? o.value ?? "");
            const act = String(o.value ?? "") === cur ? " active" : "";
            return `<span class="dil-seg-opt${act}">${lbl}</span>`;
          })
          .join("");
        return `<span class="dil-seg-group">${pills}</span>`;
      }
    } catch {}
    return "";
  });

  // 3) DIL Tables: <table><table-row><table-cell>
  s = s.replace(/<table\b[^>]*>/gi, '<div class="md-table-wrap"><table class="md-table dil-table">');
  s = s.replace(/<\/table>/gi, "</table></div>");
  s = s.replace(/<table-row\b[^>]*>/gi, "<tr>");
  s = s.replace(/<\/table-row>/gi, "</tr>");
  s = s.replace(/<table-cell\b[^>]*>/gi, "<td>");
  s = s.replace(/<\/table-cell>/gi, "</td>");

  // 4) Interactive Checkboxes (<checkbox ...>...</checkbox>)
  s = s.replace(/<checkbox\b([^>]*)>/gi, (_m, aStr) => {
    const a = _parseAttrs(aStr);
    const chk = a.checked === "true" ? " checked" : "";
    return `<label class="dil-checkbox"><input type="checkbox"${chk} /><span class="dil-checkbox-body">`;
  });
  s = s.replace(/<\/checkbox>/gi, "</span></label>");

  // 5) Layout & typography tags (<card>, <box>, <row>, <col>, <text>, <caption>, <badge>, <tag>, <pill>)
  s = s.replace(/<card\b[^>]*>/gi, '<div class="dil-card">');
  s = s.replace(/<\/card>/gi, "</div>");

  s = s.replace(/<box\b([^>]*)\/>/gi, "");
  s = s.replace(/<box\b([^>]*)>/gi, (_m, aStr) => {
    const a = _parseAttrs(aStr);
    const cls = a.border === "true" ? "dil-card" : "dil-box";
    return `<div class="${cls}">`;
  });
  s = s.replace(/<\/box>/gi, "</div>");

  s = s.replace(/<row\b[^>]*>/gi, '<div class="dil-row">');
  s = s.replace(/<\/row>/gi, "</div>");
  s = s.replace(/<col\b[^>]*>/gi, '<div class="dil-col">');
  s = s.replace(/<\/col>/gi, "</div>");

  s = s.replace(/<caption\b[^>]*>/gi, '<span class="dil-caption">');
  s = s.replace(/<\/caption>/gi, "</span>");

  s = s.replace(/<title\b[^>]*>/gi, '<span class="dil-text dil-text-bold">');
  s = s.replace(/<\/title>/gi, "</span>");

  s = s.replace(/<text\b([^>]*)>/gi, (_m, aStr) => {
    const a = _parseAttrs(aStr);
    const cls = ["dil-text"];
    if (a.size === "sm" || a.size === "xs") cls.push("dil-text-sm");
    if (a.weight === "medium" || a.weight === "bold" || a.weight === "semibold") cls.push("dil-text-bold");
    return `<span class="${cls.join(" ")}">`;
  });
  s = s.replace(/<\/text>/gi, "</span>");

  s = s.replace(/<(?:badge|tag|pill)\b[^>]*>/gi, '<span class="dil-badge">');
  s = s.replace(/<\/(?:badge|tag|pill)>/gi, "</span>");

  // Strictly sanitize ALL remaining HTML tags & attributes (never pass raw untrusted attributes!)
  const ALLOWED_TAGS = new Set(["div", "span", "label", "input", "hr", "table", "tr", "td", "th", "strong", "em", "code", "br", "a"]);
  const VOID_TAGS = new Set(["input", "hr", "br"]);
  s = s.replace(/<(\/?)([a-zA-Z][\w-]*)\b([^>]*)>/g, (_full, slash, rawTag, attrStr) => {
    const tag = rawTag.toLowerCase();
    if (!ALLOWED_TAGS.has(tag)) return "";
    if (slash === "/") return VOID_TAGS.has(tag) ? "" : `</${tag}>`;

    const attrs = _parseAttrs(attrStr);
    const outAttrs = [];
    if (attrs.class) {
      const safeCls = String(attrs.class).replace(/[^a-zA-Z0-9_\- ]/g, "").trim();
      if (safeCls) outAttrs.push(`class="${safeCls}"`);
    }
    if (tag === "div" && attrs.style) {
      // Only allow safe width/height/background CSS properties generated for bar charts
      const safeParts = String(attrs.style)
        .split(";")
        .map((p) => p.trim())
        .filter((p) => /^(?:width|height|background)\s*:\s*[#a-zA-Z0-9.,()% \-_]+$/i.test(p) && !/url\s*\(|expression\s*\(|javascript:/i.test(p));
      if (safeParts.length) outAttrs.push(`style="${safeParts.join(";")}"`);
    }
    if (tag === "input") {
      if (attrs.type !== "checkbox") return "";
      outAttrs.push('type="checkbox"');
      if ("checked" in attrs && attrs.checked !== "false") outAttrs.push("checked");
    }
    if (tag === "a") {
      const href = String(attrs.href || "").trim();
      if (/^https?:\/\//i.test(href)) {
        outAttrs.push(`href="${escapeHtml(href)}"`);
        outAttrs.push('target="_blank"');
        outAttrs.push('rel="noopener noreferrer"');
      }
    }
    const attrOut = outAttrs.length ? " " + outAttrs.join(" ") : "";
    return VOID_TAGS.has(tag) ? `<${tag}${attrOut} />` : `<${tag}${attrOut}>`;
  });

  // Format inline markdown (**bold**, *italic*) safely on text nodes only
  s = _formatInlineRich(s, renderInlineFormatting);

  // Restore protected SVG diagrams
  s = s.replace(/@@DIL_SVG_(\d+)@@/g, (_m, idx) => svgHold[Number(idx)] || "");

  return `<div class="dil-widget-root">${s}</div>`;
}
