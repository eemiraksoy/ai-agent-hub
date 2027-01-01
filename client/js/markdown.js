import {
  evalSafeDilExpr,
  extractDilBodyDeclarations,
  isSafeDilExpr,
  renderDilWidgetBlock,
} from "./dil_renderer.js";
import { escapeHtml, state } from "./state.js";

export function renderLatexExpr(expr, displayMode) {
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

export function _buildLocalFileChipHtml(label, rawPath, isDir = false) {
  const cleanPath = String(rawPath || "")
    .replace(/^&lt;|&gt;$/g, "")
    .replace(/^<|>$/g, "")
    .trim();
  const icon = isDir ? "📁" : "📄";
  const revealTitle = isDir
    ? `Klasörü Windows Gezgini'nde aç: ${cleanPath}`
    : `Tıklayınca Windows Gezgini'nde dosya konumu açılır: ${cleanPath}`;
  const openTitle = isDir ? "Klasörü aç" : "Dosyayı doğrudan aç";
  return (
    `<span class="local-file-wrap">` +
    `<a href="#" class="local-file-link" data-revealpath="${cleanPath}" title="${revealTitle}">${icon} ${label}</a>` +
    `<button class="local-file-open-btn" data-openpath="${cleanPath}" title="${openTitle}">↗ Aç</button>` +
    `</span>`
  );
}

const _INLINE_DOC_EXT_RE =
  /^[^\s\\/:*?"<>|][^\r\n\\/:*?"<>|]{0,180}\.(pdf|docx?|xlsx?|pptx?|csv|rtf|odt|ods|odp|png|jpe?g|gif|webp|svg|bmp|tiff?|zip|rar|7z|tar|gz|tex|bib|gds|oas|sp|cir|sch|s[1-4]p|mp3|wav|ogg|flac|m4a|aac|mp4|mov|mkv|avi|webm|srt|vtt|ass)$/i;

const _INLINE_CODE_EXT_RE =
  /^[^\s\\/:*?"<>|][^\r\n\\/:*?"<>|]{0,180}\.(txt|md|py|m|js|ts|jsx|tsx|html?|css|json|xml|ya?ml|toml|sql|sh|bat|ps1|c|cpp|h|hpp|java|rs|go)$/i;

const _WIN_ABS_PATH_RE = /^[A-Za-z]:[\\/][^\r\n<>|"*?]+$/;
const _REL_FILE_PATH_RE = /^(?:\.{1,2}[\\/]|[A-Za-z0-9_.\-]+[\\/])[^\r\n<>|"*?]+\.[A-Za-z0-9]{1,8}(?:(?:#L\d+(?:-L?\d+)?)|(?::\d+(?::\d+)?))?$/;
const _REL_DIR_PATH_RE = /^(?:\.{1,2}[\\/]|[A-Za-z0-9_.\-]+[\\/])[A-Za-z0-9_.\-\\/]+$/;

function _looksLikeWinDirPath(p) {
  if (/[\\/]$/.test(p)) return true;
  const stripped = String(p || "")
    .replace(/#L\d+(?:-L?\d+)?$/i, "")
    .replace(/(?<=[^\\/:]):\d+(?::\d+)?$/, "");
  const parts = stripped.split(/[\\/]/).filter(Boolean);
  if (parts.length < 2) return false;
  const last = parts[parts.length - 1];
  return !/\.[A-Za-z0-9]{1,8}$/.test(last);
}

function _tryBuildInlineCodeFileChip(rawCode, ctx) {
  const clean = String(rawCode || "").trim();
  if (!clean || clean.length > 420) return null;
  // Reject shell commands / flags / URLs
  if (/^(?:https?|mailto|tel|data|javascript):/i.test(clean)) return null;
  if (/(?:^|\s)--?[A-Za-z]|&&|\|\||[;`$]/.test(clean)) return null;

  // Case A: Absolute Windows path (folder or file)
  if (_WIN_ABS_PATH_RE.test(clean)) {
    const isDir = _looksLikeWinDirPath(clean);
    if (isDir) {
      ctx.lastFolderPath = clean.replace(/[\\/]+$/, "") + "\\";
      return _buildLocalFileChipHtml(escapeHtml(clean), escapeHtml(clean), true);
    }
    const lastSep = Math.max(clean.lastIndexOf("\\"), clean.lastIndexOf("/"));
    if (lastSep > 2) {
      ctx.lastFolderPath = clean.slice(0, lastSep + 1);
    }
    const baseName = lastSep >= 0 ? clean.slice(lastSep + 1) : clean;
    return _buildLocalFileChipHtml(escapeHtml(baseName), escapeHtml(clean), false);
  }

  // Case B: Relative path with directory separator and file extension
  if (_REL_FILE_PATH_RE.test(clean)) {
    const useWinSep = /^[A-Za-z]:\\/.test(ctx.lastFolderPath || "");
    const relNorm = useWinSep ? clean.replace(/\//g, "\\") : clean.replace(/\\/g, "/");
    const resolved =
      ctx.lastFolderPath && !/^\.{1,2}[\\/]/.test(clean)
        ? ctx.lastFolderPath + relNorm
        : clean;
    return _buildLocalFileChipHtml(escapeHtml(clean), escapeHtml(resolved), false);
  }

  // Case B2: Relative folder path (e.g. `data/chat_sandbox/fetih_1453` or `./output/`)
  if (_REL_DIR_PATH_RE.test(clean) && _looksLikeWinDirPath(clean)) {
    ctx.lastFolderPath = clean.replace(/[\\/]+$/, "") + "/";
    return _buildLocalFileChipHtml(escapeHtml(clean), escapeHtml(clean), true);
  }

  // Case C: Bare filename (always for document/media/EDA extensions; for code/text only when preceded by a folder)
  if (_INLINE_DOC_EXT_RE.test(clean) || (ctx.lastFolderPath && _INLINE_CODE_EXT_RE.test(clean))) {
    const resolved = ctx.lastFolderPath ? ctx.lastFolderPath + clean : clean;
    return _buildLocalFileChipHtml(escapeHtml(clean), escapeHtml(resolved), false);
  }

  return null;
}

const _PLAIN_TEXT_FILE_RE =
  /(^|[\s([{"':])((?:(?:\.{1,2}[\\/]|[A-Za-z0-9_.\-]+[\\/])?[A-Za-z0-9_.\-][^\s\\/:*?"<>|(),;]{0,160}\.(?:pdf|docx?|xlsx?|pptx?|csv|rtf|odt|ods|odp|png|jpe?g|gif|webp|svg|bmp|tiff?|zip|rar|7z|tar|gz|tex|bib|gds|oas|sp|cir|sch|s[1-4]p|mp3|wav|ogg|flac|m4a|aac|mp4|mov|mkv|avi|webm|srt|vtt|ass|txt|md|py|m|js|ts|jsx|tsx|html?|css|json|xml|ya?ml|toml|sql|sh|bat|ps1|c|cpp|h|hpp|java|rs|go)))(?=$|[\s)\]}"',;!?])/gi;

function _linkifyPlainFilePaths(html, ctx) {
  const parts = html.split(/(<[^>]+>|@@HOLD_\d+@@)/g);
  let inAnchor = false;
  for (let idx = 0; idx < parts.length; idx++) {
    const seg = parts[idx];
    if (!seg) continue;
    if (seg.startsWith("<")) {
      if (/^<a\b/i.test(seg)) inAnchor = true;
      else if (/^<\/a>/i.test(seg)) inAnchor = false;
      continue;
    }
    if (inAnchor || /^@@HOLD_\d+@@$/.test(seg)) continue;
    parts[idx] = seg.replace(_PLAIN_TEXT_FILE_RE, (full, prefix, token) => {
      const hasSlash = /[\\/]/.test(token);
      const isDocExt = _INLINE_DOC_EXT_RE.test(token.split(/[\\/]/).pop() || token);
      // Avoid turning casual code extensions (e.g. "foo.js" or "a.m") into chips unless preceded by a folder or containing a slash
      if (!hasSlash && !isDocExt && !(ctx && ctx.lastFolderPath)) {
        return full;
      }
      const useWinSep = /^[A-Za-z]:\\/.test(ctx?.lastFolderPath || "");
      const normTok = useWinSep ? token.replace(/\//g, "\\") : token.replace(/\\/g, "/");
      const resolved =
        ctx && ctx.lastFolderPath && !/^\.{1,2}[\\/]/.test(token)
          ? ctx.lastFolderPath + normTok
          : token;
      return `${prefix}${_buildLocalFileChipHtml(token, resolved, false)}`;
    });
  }
  return parts.join("");
}

export function renderInlineFormatting(escapedText, ctx = null) {
  let s = escapedText;
  // 0) Codex native file citation directives:
  //    :codex-file-citation{path="C:/.../file.pdf" purpose="output"}
  s = s.replace(/:{1,2}codex-file-citation\{([^}\n]+)\}/gi, (full, attrs) => {
    const _extractAttr = (name) => {
      const re = new RegExp(
        `${name}=(?:&quot;((?:(?!&quot;).)+)&quot;|&#39;((?:(?!&#39;).)+)&#39;|"([^"]+)"|'([^']+)'|([^\\s}]+))`,
        "i"
      );
      const m = attrs.match(re);
      return m ? (m[1] || m[2] || m[3] || m[4] || m[5] || "").trim() : "";
    };
    const rawP = _extractAttr("path");
    if (!rawP) return full;
    const isDir = _looksLikeWinDirPath(rawP);
    const lastSep = Math.max(rawP.lastIndexOf("\\"), rawP.lastIndexOf("/"));
    const baseName = lastSep >= 0 ? rawP.slice(lastSep + 1) : rawP;
    if (ctx && lastSep > 2 && !isDir) {
      ctx.lastFolderPath = rawP.slice(0, lastSep + 1);
    } else if (ctx && isDir) {
      ctx.lastFolderPath = rawP.replace(/[\\/]+$/, "") + "/";
    }
    const label = _extractAttr("label") || baseName || rawP;
    return _buildLocalFileChipHtml(label, rawP, isDir);
  });
  // 1) Local file links with optional angle brackets (<...>):
  //    [label](file:///C:/...), [label](<C:/Users/...>), [label](C:/Users/...),
  //    [label](./folder/file.pdf), [label](../file.py), [label](folder/file.pdf)
  s = s.replace(
    /\[([^\]]+)\]\((?:&lt;)?((?:file:\/\/\/|[A-Za-z]:[\\/]|\.{1,2}[\\/])[^)\n<>]+?)(?:&gt;)?\)/gi,
    (_m, label, filePath) => _buildLocalFileChipHtml(label, filePath)
  );
  // Also catch bare relative file paths with a common file extension (e.g. [PDF](notes/lec10.pdf))
  s = s.replace(
    /\[([^\]]+)\]\((?:&lt;)?((?!https?:\/\/|mailto:|tel:|#|data:|javascript:)[^\s)<>]+?\.[A-Za-z0-9]{1,8}(?:#L\d+(?:-L\d+)?)?)(?:&gt;)?\)/gi,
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
  // 3) Plain-text relative file paths and filenames (e.g. Claude bullet lists without backticks)
  s = _linkifyPlainFilePaths(s, ctx);
  return s;
}

export function isTableSeparatorRow(line) {
  const t = line.trim();
  if (!t.includes("|")) return false;
  const cells = t.replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
  return cells.length >= 2 && cells.every((c) => /^:?-{2,}:?$/.test(c));
}

export function splitTableRow(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
}

export const SVG_ATTR_MAP = {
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

export function _evalSafeSvgExpr(expr, scope) {
  const out = evalSafeDilExpr(expr, scope || {});
  return out === undefined || out === null ? "" : out;
}

export function _expandSvgSvelteEach(svgMarkup) {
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

const _ALLOWED_SVG_TAGS = new Set([
  "svg",
  "g",
  "path",
  "circle",
  "ellipse",
  "rect",
  "line",
  "polyline",
  "polygon",
  "text",
  "tspan",
  "defs",
  "lineargradient",
  "radialgradient",
  "stop",
  "clippath",
  "mask",
  "pattern",
  "marker",
  "title",
  "desc",
  "symbol",
]);

const _ALLOWED_SVG_ATTRS = new Set([
  "xmlns",
  "viewbox",
  "width",
  "height",
  "x",
  "y",
  "x1",
  "y1",
  "x2",
  "y2",
  "cx",
  "cy",
  "r",
  "rx",
  "ry",
  "d",
  "points",
  "fill",
  "fill-opacity",
  "fill-rule",
  "stroke",
  "stroke-width",
  "stroke-linecap",
  "stroke-linejoin",
  "stroke-dasharray",
  "stroke-dashoffset",
  "stroke-opacity",
  "stroke-miterlimit",
  "opacity",
  "transform",
  "font-size",
  "font-weight",
  "font-family",
  "font-style",
  "text-anchor",
  "dominant-baseline",
  "alignment-baseline",
  "letter-spacing",
  "dx",
  "dy",
  "id",
  "class",
  "clip-path",
  "clip-rule",
  "mask",
  "marker-end",
  "marker-start",
  "marker-mid",
  "markerwidth",
  "markerheight",
  "refx",
  "refy",
  "orient",
  "markerunits",
  "offset",
  "stop-color",
  "stop-opacity",
  "gradientunits",
  "gradienttransform",
  "spreadmethod",
  "preserveaspectratio",
  "patternunits",
  "patterncontentunits",
  "role",
  "aria-label",
  "style",
]);

function _sanitizeSvgStyleValue(val) {
  const s = String(val || "");
  if (/(?:javascript|vbscript|expression|@import|behavior\s*:|url\s*\(\s*['"]?(?!#))/i.test(s)) {
    return "";
  }
  return s;
}

export function sanitizeAndNormalizeSvg(rawSvg) {
  let svg = _expandSvgSvelteEach(String(rawSvg || ""));
  // Convert JSX camelCase SVG attributes to standard kebab-case before DOM parsing
  for (const [jsxKey, svgKey] of Object.entries(SVG_ATTR_MAP)) {
    svg = svg.replace(new RegExp(`\\b${jsxKey}=`, "g"), `${svgKey}=`);
  }
  // Convert simple numeric/string JSX braces attr={12} or attr={"x"} -> attr="12"
  svg = svg.replace(/([a-zA-Z_:][\w:.-]*)=\{\s*("([^"]*)"|'([^']*)'|([+-]?\d+(?:\.\d+)?))\s*\}/g, (_m, a, _all, dq, sq, num) => {
    const v = dq ?? sq ?? num ?? "";
    return `${a}="${escapeHtml(String(v))}"`;
  });

  // Strict DOMParser allowlist sanitization (immune to regex bypasses like <img src="x"/onerror=...>)
  if (typeof DOMParser !== "undefined") {
    try {
      const parser = new DOMParser();
      const doc = parser.parseFromString(svg, "text/html");
      const srcSvg = doc.querySelector("svg");
      if (!srcSvg) return "";

      const SVG_NS = "http://www.w3.org/2000/svg";
      const cleanDoc = document.implementation.createDocument(SVG_NS, "svg", null);

      const copyNode = (srcEl, targetDoc) => {
        const tag = (srcEl.tagName || "").toLowerCase();
        if (!_ALLOWED_SVG_TAGS.has(tag)) return null;
        // Preserve canonical SVG camelCase tag names where SVG DOM requires them
        const canonicalTag =
          tag === "lineargradient"
            ? "linearGradient"
            : tag === "radialgradient"
            ? "radialGradient"
            : tag === "clippath"
            ? "clipPath"
            : tag;
        const dst = targetDoc.createElementNS(SVG_NS, canonicalTag);
        for (const attr of Array.from(srcEl.attributes || [])) {
          const name = attr.name.toLowerCase();
          if (name.startsWith("on") || name.includes("href")) continue;
          if (!_ALLOWED_SVG_ATTRS.has(name)) continue;
          let val = attr.value || "";
          if (name === "style") {
            val = _sanitizeSvgStyleValue(val);
            if (!val) continue;
          } else if (/(?:javascript|vbscript|data\s*:)/i.test(val)) {
            continue;
          }
          // Restore camelCase attribute names for SVG DOM
          const outName =
            name === "viewbox"
              ? "viewBox"
              : name === "preserveaspectratio"
              ? "preserveAspectRatio"
              : name === "markerwidth"
              ? "markerWidth"
              : name === "markerheight"
              ? "markerHeight"
              : name === "refx"
              ? "refX"
              : name === "refy"
              ? "refY"
              : name === "markerunits"
              ? "markerUnits"
              : name === "gradientunits"
              ? "gradientUnits"
              : name === "gradienttransform"
              ? "gradientTransform"
              : name === "spreadmethod"
              ? "spreadMethod"
              : name === "patternunits"
              ? "patternUnits"
              : name === "patterncontentunits"
              ? "patternContentUnits"
              : attr.name;
          dst.setAttribute(outName, val);
        }
        for (const child of Array.from(srcEl.childNodes || [])) {
          if (child.nodeType === 3) {
            dst.appendChild(targetDoc.createTextNode(child.textContent || ""));
          } else if (child.nodeType === 1) {
            const cleanChild = copyNode(child, targetDoc);
            if (cleanChild) dst.appendChild(cleanChild);
          }
        }
        return dst;
      };

      const cleanRoot = copyNode(srcSvg, cleanDoc);
      if (!cleanRoot) return "";
      if (!cleanRoot.getAttribute("xmlns")) {
        cleanRoot.setAttribute("xmlns", SVG_NS);
      }
      return new XMLSerializer().serializeToString(cleanRoot).trim();
    } catch {
      return "";
    }
  }
  return "";
}

export function renderInlineSvgWidget(rawBlock) {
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

export function replaceOuterTagBlocks(input, tagName, replacer) {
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

export function replaceDisplayMathBlocks(input, holdFn) {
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

export function renderMarkdown(raw) {
  if (!raw) return "";
  const placeholders = [];
  const hold = (html) => {
    const idx = placeholders.length;
    placeholders.push(html);
    return `@@HOLD_${idx}@@`;
  };

  let text = String(raw).replace(/\r\n?|[\u2028\u2029]/g, "\n");
  // Clean ChatGPT raw web-citation markers (e.g. citeturn0search0 and <Cite refs={[...]}/>)
  text = text
    .replace(/\ue200[^\ue201]*\ue201/g, "")
    .replace(/[\ue200-\ue20f]/g, "")
    .replace(/<Cite\b[^>]*\/?>/gi, "");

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
    const canPreview = lowLang === "html" || lowLang === "htm" || lowLang === "svg";
    const previewBtn = canPreview
      ? `<button class="btn btn-sm preview-artifact-btn" data-artifact-code="${encodeURIComponent(code)}" data-artifact-lang="${cleanLang}" title="Güvenli izole alanda canlı önizle">▶ Önizle</button>`
      : "";
    return hold(
      `<div class="code-block-wrap">` +
        `<div class="code-block-header"><span>${cleanLang}</span>` +
        `<div style="display:flex;gap:6px;align-items:center;">${previewBtn}` +
        `<button class="btn btn-sm copy-code-btn" data-code="${encodeURIComponent(code)}">Kopyala</button></div></div>` +
        `<pre><code>${escapedCode}</code></pre></div>`
    );
  });

  // 1.5. Render ChatGPT DIL interactive widgets (<box>, <card>, {@body}, checkboxes, bars, DIL tables) & inline <svg>
  const dilScope = {};
  if (text.includes("{@body")) {
    text = extractDilBodyDeclarations(text, dilScope);
  }
  const dilHelpers = { renderInlineFormatting, sanitizeAndNormalizeSvg };
  if (/<card\b/i.test(text)) {
    text = replaceOuterTagBlocks(text, "card", (block) => {
      const rendered = renderDilWidgetBlock(block, dilScope, dilHelpers);
      return rendered ? `\n${hold(rendered)}\n` : null;
    });
  }
  if (/<box\b/i.test(text)) {
    text = replaceOuterTagBlocks(text, "box", (block) => {
      const rendered = renderDilWidgetBlock(block, dilScope, dilHelpers);
      return rendered ? `\n${hold(rendered)}\n` : null;
    });
  }
  if (/<row\b/i.test(text)) {
    text = replaceOuterTagBlocks(text, "row", (block) => {
      const rendered = renderDilWidgetBlock(block, dilScope, dilHelpers);
      return rendered ? `\n${hold(rendered)}\n` : null;
    });
  }
  if (/<table-row\b/i.test(text) && /<table\b/i.test(text)) {
    text = replaceOuterTagBlocks(text, "table", (block) => {
      if (!/<table-row\b/i.test(block)) return null;
      const rendered = renderDilWidgetBlock(block, dilScope, dilHelpers);
      return rendered ? `\n${hold(rendered)}\n` : null;
    });
  }
  if (/<svg\b/i.test(text)) {
    text = text.replace(/<svg\b[\s\S]*?<\/svg>/gi, (m) => {
      const rendered = renderInlineSvgWidget(m);
      return rendered ? `\n${hold(rendered)}\n` : m;
    });
  }

  // 2. Protect inline code spans (and turn local file/folder paths into clickable chips)
  const inlineFileCtx = { lastFolderPath: "" };
  text = text.replace(/`([^`\n]+)`/g, (match, code, offset, fullStr) => {
    const before = offset > 0 ? fullStr[offset - 1] : "";
    const after = fullStr.slice(offset + match.length, offset + match.length + 2);
    const insideMdLinkLabel = before === "[" && after === "](";
    if (!insideMdLinkLabel) {
      const chip = _tryBuildInlineCodeFileChip(code, inlineFileCtx);
      if (chip) return hold(chip);
    }
    return hold(`<code class="inline-code">${escapeHtml(code)}</code>`);
  });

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
      out.push(`<h${level}>${renderInlineFormatting(hMatch[2], inlineFileCtx)}</h${level}>`);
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
      const thead = `<thead><tr>${headers.map((h) => `<th>${renderInlineFormatting(h, inlineFileCtx)}</th>`).join("")}</tr></thead>`;
      const tbody = `<tbody>${bodyRows
        .map(
          (row) =>
            `<tr>${headers
              .map((_, idx) => `<td>${renderInlineFormatting(row[idx] || "", inlineFileCtx)}</td>`)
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
          return bm ? `<p>• ${renderInlineFormatting(bm[1], inlineFileCtx)}</p>` : `<p>${renderInlineFormatting(ql, inlineFileCtx)}</p>`;
        })
        .join("");
      out.push(`<blockquote class="md-quote">${quoteHtml}</blockquote>`);
      continue;
    }

    // Unordered or Ordered list (supports start="N" and nested indented sub-items!)
    if (/^[-*•]\s+/.test(trimmed) || /^\d+[.)]\s+/.test(trimmed)) {
      const renderListBlock = (baseIndent) => {
        const isOrdered = /^\s*\d+[.)]\s+/.test(lines[i]);
        let startAttr = "";
        if (isOrdered) {
          const mStart = lines[i].match(/^\s*(\d+)[.)]\s+/);
          const startNum = mStart ? parseInt(mStart[1], 10) : 1;
          if (startNum !== 1 && Number.isFinite(startNum)) {
            startAttr = ` start="${startNum}"`;
          }
        }
        const items = [];
        while (i < lines.length) {
          const ln = lines[i];
          const mItem = ln.match(/^(\s*)(?:([-*•])|(\d+)[.)])\s+(.*)$/);
          if (!mItem) break;
          const indent = mItem[1].replace(/\t/g, "  ").length;
          if (indent < baseIndent) break;
          if (indent > baseIndent) {
            // Nested sub-list belongs inside the previous <li>
            const nestedHtml = renderListBlock(indent);
            if (items.length) {
              items[items.length - 1] = items[items.length - 1].replace(/<\/li>$/, () => `${nestedHtml}</li>`);
            } else {
              items.push(`<li>${nestedHtml}</li>`);
            }
            continue;
          }
          const itemOrdered = Boolean(mItem[3]);
          if (itemOrdered !== isOrdered) break;
          items.push(`<li>${renderInlineFormatting(mItem[4], inlineFileCtx)}</li>`);
          i++;
        }
        return isOrdered ? `<ol${startAttr}>${items.join("")}</ol>` : `<ul>${items.join("")}</ul>`;
      };
      const firstIndent = (lines[i].match(/^(\s*)/)?.[1] || "").replace(/\t/g, "  ").length;
      out.push(renderListBlock(firstIndent));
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
      paraLines.push(renderInlineFormatting(lines[i].trim(), inlineFileCtx));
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

export function renderMermaidDiagrams() {
  if (typeof window === "undefined" || !window.mermaid) return;
  const nodes = document.querySelectorAll("#messagesInner .mermaid:not([data-processed='true'])");
  if (!nodes.length) return;
  try {
    const isLight = state.theme === "light";
    window.mermaid.initialize({
      startOnLoad: false,
      theme: isLight ? "default" : "dark",
      securityLevel: "strict",
    });
    window.mermaid.run({ nodes: Array.from(nodes) }).catch(() => {});
  } catch {
    // ignore mermaid syntax errors
  }
}
