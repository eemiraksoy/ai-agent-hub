import { escapeHtml } from "./state.js";

const UNSAFE_IDENT_SET = new Set([
  "window",
  "document",
  "globalThis",
  "self",
  "top",
  "parent",
  "frames",
  "Function",
  "eval",
  "fetch",
  "XMLHttpRequest",
  "WebSocket",
  "localStorage",
  "sessionStorage",
  "cookie",
  "constructor",
  "__proto__",
  "prototype",
  "caller",
  "callee",
  "arguments",
  "import",
  "require",
  "process",
  "Reflect",
  "Proxy",
  "getPrototypeOf",
  "defineProperty",
  "setPrototypeOf",
  "this",
]);

const UNSAFE_EXPR_RE =
  /\b(window|document|globalThis|self|top|parent|frames|Function|eval|fetch|XMLHttpRequest|WebSocket|localStorage|sessionStorage|cookie|constructor|__proto__|prototype|import|require|process|Reflect|Proxy|getPrototypeOf|defineProperty|setPrototypeOf|this)\b/;

const SAFE_ARRAY_METHODS = new Set([
  "map",
  "filter",
  "reduce",
  "slice",
  "join",
  "includes",
  "find",
  "some",
  "every",
  "indexOf",
  "concat",
  "flat",
]);

const SAFE_STRING_METHODS = new Set([
  "trim",
  "toLowerCase",
  "toUpperCase",
  "slice",
  "substring",
  "split",
  "includes",
  "replace",
  "startsWith",
  "endsWith",
  "indexOf",
  "padStart",
  "padEnd",
]);

const SAFE_NUMBER_METHODS = new Set(["toFixed", "toPrecision", "toString"]);

export function isSafeDilExpr(expr) {
  const clean = String(expr || "").trim();
  if (!clean || clean.length > 4000 || UNSAFE_EXPR_RE.test(clean)) return false;
  return true;
}

function _tokenizeDilExpr(src) {
  const tokens = [];
  let i = 0;
  const n = src.length;
  while (i < n) {
    const ch = src[i];
    if (/\s/.test(ch)) {
      i++;
      continue;
    }
    // Numbers
    if (/\d/.test(ch) || (ch === "." && /\d/.test(src[i + 1] || ""))) {
      let j = i;
      while (j < n && /[\d.]/.test(src[j])) j++;
      if ((src[j] === "e" || src[j] === "E") && /[+-]?\d/.test(src.slice(j + 1, j + 3))) {
        j++;
        if (src[j] === "+" || src[j] === "-") j++;
        while (j < n && /\d/.test(src[j])) j++;
      }
      tokens.push({ type: "num", value: Number(src.slice(i, j)) });
      i = j;
      continue;
    }
    // Strings ('...' or "...")
    if (ch === "'" || ch === '"') {
      const q = ch;
      let j = i + 1;
      let val = "";
      while (j < n && src[j] !== q) {
        if (src[j] === "\\" && j + 1 < n) {
          const nxt = src[j + 1];
          val += nxt === "n" ? "\n" : nxt === "t" ? "\t" : nxt === "r" ? "\r" : nxt;
          j += 2;
        } else {
          val += src[j++];
        }
      }
      if (j >= n) throw new Error("Unterminated string");
      tokens.push({ type: "str", value: val });
      i = j + 1;
      continue;
    }
    // Simple template literal (`...${expr}...`)
    if (ch === "`") {
      let j = i + 1;
      const parts = [];
      let buf = "";
      while (j < n && src[j] !== "`") {
        if (src[j] === "\\" && j + 1 < n) {
          buf += src[j + 1];
          j += 2;
        } else if (src[j] === "$" && src[j + 1] === "{") {
          if (buf) {
            parts.push({ kind: "str", value: buf });
            buf = "";
          }
          j += 2;
          let depth = 1;
          const exprStart = j;
          while (j < n && depth > 0) {
            if (src[j] === "{") depth++;
            else if (src[j] === "}") depth--;
            if (depth > 0) j++;
          }
          if (depth !== 0) throw new Error("Unterminated template expr");
          parts.push({ kind: "expr", value: src.slice(exprStart, j) });
          j++;
        } else {
          buf += src[j++];
        }
      }
      if (j >= n) throw new Error("Unterminated template");
      if (buf) parts.push({ kind: "str", value: buf });
      tokens.push({ type: "tpl", value: parts });
      i = j + 1;
      continue;
    }
    // Identifiers / keywords
    if (/[A-Za-z_$]/.test(ch)) {
      let j = i + 1;
      while (j < n && /[A-Za-z0-9_$]/.test(src[j])) j++;
      tokens.push({ type: "id", value: src.slice(i, j) });
      i = j;
      continue;
    }
    // Multi-char operators
    const three = src.slice(i, i + 3);
    if (three === "===" || three === "!==" || three === "...") {
      tokens.push({ type: "op", value: three });
      i += 3;
      continue;
    }
    const two = src.slice(i, i + 2);
    if (
      two === "=>" ||
      two === "&&" ||
      two === "||" ||
      two === "??" ||
      two === "==" ||
      two === "!=" ||
      two === "<=" ||
      two === ">=" ||
      two === "?."
    ) {
      tokens.push({ type: "op", value: two });
      i += 2;
      continue;
    }
    // Single-char operators & punctuation
    if ("+-*/%!<>=?:.,()[]{}".includes(ch)) {
      tokens.push({ type: "op", value: ch });
      i++;
      continue;
    }
    throw new Error(`Unexpected char: ${ch}`);
  }
  tokens.push({ type: "eof", value: "" });
  return tokens;
}

function _buildSafeBuiltins() {
  return {
    DIL: {
      useState: (initial) => [typeof initial === "function" ? initial() : initial, () => {}],
    },
    Math,
    Number,
    String,
    Boolean,
    Array: {
      isArray: Array.isArray,
      from: (arg, mapFn) => {
        if (arg && typeof arg === "object" && "length" in arg && Number(arg.length) > 5000) {
          throw new Error("Array.from length cap exceeded");
        }
        return Array.from(arg, mapFn);
      },
    },
    Object: { keys: Object.keys, values: Object.values, entries: Object.entries },
    JSON: { parse: JSON.parse, stringify: JSON.stringify },
    parseInt,
    parseFloat,
    isNaN,
    isFinite,
  };
}

function _safeGetProp(obj, prop) {
  if (obj === null || obj === undefined) return undefined;
  const key = String(prop);
  if (UNSAFE_IDENT_SET.has(key)) return undefined;
  if (Array.isArray(obj)) {
    if (key === "length") return obj.length;
    if (/^\d+$/.test(key)) return obj[Number(key)];
    if (SAFE_ARRAY_METHODS.has(key)) return obj[key].bind(obj);
    return undefined;
  }
  if (typeof obj === "string") {
    if (key === "length") return obj.length;
    if (/^\d+$/.test(key)) return obj[Number(key)];
    if (SAFE_STRING_METHODS.has(key)) return obj[key].bind(obj);
    return undefined;
  }
  if (typeof obj === "number") {
    if (SAFE_NUMBER_METHODS.has(key)) return obj[key].bind(obj);
    return undefined;
  }
  if (obj === Math) {
    return Object.prototype.hasOwnProperty.call(Math, key) ? Math[key] : undefined;
  }
  if (typeof obj === "object" && Object.prototype.hasOwnProperty.call(obj, key)) {
    const val = obj[key];
    return typeof val === "function" ? val.bind(obj) : val;
  }
  return undefined;
}

/**
 * Safe recursive-descent expression evaluator (ZERO `eval`, ZERO `new Function`).
 * Enforces strict identifier/property allowlists and a step budget.
 */
export function evalSafeDilExpr(expr, scope = {}) {
  const clean = String(expr || "").trim();
  if (!isSafeDilExpr(clean)) return undefined;
  try {
    const tokens = _tokenizeDilExpr(clean);
    const builtins = _buildSafeBuiltins();
    let pos = 0;
    let steps = 0;
    const MAX_STEPS = 4000;

    const tick = () => {
      if (++steps > MAX_STEPS) throw new Error("Step limit exceeded");
    };
    const peek = (off = 0) => tokens[pos + off] || { type: "eof", value: "" };
    const next = () => {
      tick();
      return tokens[pos++] || { type: "eof", value: "" };
    };
    const matchOp = (op) => {
      if (peek().type === "op" && peek().value === op) {
        next();
        return true;
      }
      return false;
    };

    const parseExpr = (env) => parseArrowOrTernary(env);

    // Detect arrow function: `x => ...` or `(a, b) => ...`
    const tryParseArrow = (env) => {
      const save = pos;
      let params = null;
      if (peek().type === "id" && peek(1).type === "op" && peek(1).value === "=>") {
        const p = next().value;
        if (UNSAFE_IDENT_SET.has(p)) throw new Error("Unsafe param");
        next(); // =>
        params = [p];
      } else if (peek().type === "op" && peek().value === "(") {
        next();
        const list = [];
        let ok = true;
        if (!(peek().type === "op" && peek().value === ")")) {
          while (true) {
            if (peek().type !== "id") {
              ok = false;
              break;
            }
            const p = next().value;
            if (UNSAFE_IDENT_SET.has(p)) {
              ok = false;
              break;
            }
            list.push(p);
            if (!matchOp(",")) break;
          }
        }
        if (ok && matchOp(")") && matchOp("=>")) {
          params = list;
        }
      }
      if (!params) {
        pos = save;
        return null;
      }
      // Capture body token slice up to matching comma / paren / bracket / eof
      const bodyStart = pos;
      let depthP = 0;
      let depthB = 0;
      let depthC = 0;
      while (peek().type !== "eof") {
        const t = peek();
        if (t.type === "op") {
          if (t.value === "(") depthP++;
          else if (t.value === ")") {
            if (depthP === 0) break;
            depthP--;
          } else if (t.value === "[") depthB++;
          else if (t.value === "]") {
            if (depthB === 0) break;
            depthB--;
          } else if (t.value === "{") depthC++;
          else if (t.value === "}") {
            if (depthC === 0) break;
            depthC--;
          } else if (t.value === "," && depthP === 0 && depthB === 0 && depthC === 0) {
            break;
          }
        }
        next();
      }
      const bodyEnd = pos;
      return (...args) => {
        const childEnv = { ...env };
        params.forEach((p, idx) => {
          childEnv[p] = args[idx];
        });
        const prevPos = pos;
        pos = bodyStart;
        try {
          return parseExpr(childEnv);
        } finally {
          pos = prevPos;
        }
      };
    };

    const parseArrowOrTernary = (env) => {
      const arrow = tryParseArrow(env);
      if (arrow) return arrow;
      const cond = parseNullish(env);
      if (matchOp("?")) {
        const tVal = parseExpr(env);
        if (!matchOp(":")) throw new Error("Expected :");
        const fVal = parseExpr(env);
        return cond ? tVal : fVal;
      }
      return cond;
    };

    const parseNullish = (env) => {
      let left = parseOr(env);
      while (matchOp("??")) {
        const right = parseOr(env);
        left = left !== null && left !== undefined ? left : right;
      }
      return left;
    };

    const parseOr = (env) => {
      let left = parseAnd(env);
      while (matchOp("||")) {
        const right = parseAnd(env);
        left = left || right;
      }
      return left;
    };

    const parseAnd = (env) => {
      let left = parseEq(env);
      while (matchOp("&&")) {
        const right = parseEq(env);
        left = left && right;
      }
      return left;
    };

    const parseEq = (env) => {
      let left = parseRel(env);
      while (peek().type === "op" && ["===", "!==", "==", "!="].includes(peek().value)) {
        const op = next().value;
        const right = parseRel(env);
        if (op === "===") left = left === right;
        else if (op === "!==") left = left !== right;
        else if (op === "==") left = left == right;
        else left = left != right;
      }
      return left;
    };

    const parseRel = (env) => {
      let left = parseAdd(env);
      while (peek().type === "op" && ["<", "<=", ">", ">="].includes(peek().value)) {
        const op = next().value;
        const right = parseAdd(env);
        if (op === "<") left = left < right;
        else if (op === "<=") left = left <= right;
        else if (op === ">") left = left > right;
        else left = left >= right;
      }
      return left;
    };

    const parseAdd = (env) => {
      let left = parseMul(env);
      while (peek().type === "op" && (peek().value === "+" || peek().value === "-")) {
        const op = next().value;
        const right = parseMul(env);
        left = op === "+" ? left + right : left - right;
      }
      return left;
    };

    const parseMul = (env) => {
      let left = parseUnary(env);
      while (peek().type === "op" && ["*", "/", "%"].includes(peek().value)) {
        const op = next().value;
        const right = parseUnary(env);
        if (op === "*") left = left * right;
        else if (op === "/") left = left / right;
        else left = left % right;
      }
      return left;
    };

    const parseUnary = (env) => {
      if (matchOp("!")) return !parseUnary(env);
      if (matchOp("-")) return -parseUnary(env);
      if (matchOp("+")) return +parseUnary(env);
      if (peek().type === "id" && peek().value === "typeof") {
        next();
        return typeof parseUnary(env);
      }
      return parsePostfix(env);
    };

    const parsePostfix = (env) => {
      let val = parsePrimary(env);
      while (true) {
        if (matchOp(".") || matchOp("?.")) {
          const propTok = next();
          if (propTok.type !== "id") throw new Error("Expected property name");
          val = _safeGetProp(val, propTok.value);
        } else if (matchOp("[")) {
          const idx = parseExpr(env);
          if (!matchOp("]")) throw new Error("Expected ]");
          val = _safeGetProp(val, idx);
        } else if (matchOp("(")) {
          const args = [];
          if (!matchOp(")")) {
            while (true) {
              args.push(parseExpr(env));
              if (!matchOp(",")) break;
            }
            if (!matchOp(")")) throw new Error("Expected )");
          }
          if (typeof val !== "function") return undefined;
          val = val(...args);
        } else {
          break;
        }
      }
      return val;
    };

    const parsePrimary = (env) => {
      const t = peek();
      if (t.type === "num" || t.type === "str") {
        next();
        return t.value;
      }
      if (t.type === "tpl") {
        next();
        return t.value
          .map((p) => (p.kind === "str" ? p.value : String(evalSafeDilExpr(p.value, env) ?? "")))
          .join("");
      }
      if (t.type === "id") {
        next();
        if (t.value === "true") return true;
        if (t.value === "false") return false;
        if (t.value === "null") return null;
        if (t.value === "undefined") return undefined;
        if (UNSAFE_IDENT_SET.has(t.value)) return undefined;
        if (Object.prototype.hasOwnProperty.call(env, t.value)) return env[t.value];
        if (Object.prototype.hasOwnProperty.call(builtins, t.value)) return builtins[t.value];
        return undefined;
      }
      if (matchOp("(")) {
        const inner = parseExpr(env);
        if (!matchOp(")")) throw new Error("Expected )");
        return inner;
      }
      if (matchOp("[")) {
        const arr = [];
        if (!matchOp("]")) {
          while (true) {
            if (matchOp("...")) {
              const spread = parseExpr(env);
              if (Array.isArray(spread)) arr.push(...spread);
            } else {
              arr.push(parseExpr(env));
            }
            if (!matchOp(",")) break;
            if (peek().type === "op" && peek().value === "]") break;
          }
          if (!matchOp("]")) throw new Error("Expected ]");
        }
        return arr;
      }
      if (matchOp("{")) {
        const obj = {};
        if (!matchOp("}")) {
          while (true) {
            if (matchOp("...")) {
              const spread = parseExpr(env);
              if (spread && typeof spread === "object") {
                for (const [k, v] of Object.entries(spread)) {
                  if (!UNSAFE_IDENT_SET.has(k)) obj[k] = v;
                }
              }
            } else {
              const keyTok = next();
              if (keyTok.type !== "id" && keyTok.type !== "str" && keyTok.type !== "num") {
                throw new Error("Expected object key");
              }
              const key = String(keyTok.value);
              if (matchOp(":")) {
                const v = parseExpr(env);
                if (!UNSAFE_IDENT_SET.has(key)) obj[key] = v;
              } else if (keyTok.type === "id") {
                if (!UNSAFE_IDENT_SET.has(key)) {
                  obj[key] = Object.prototype.hasOwnProperty.call(env, key) ? env[key] : undefined;
                }
              }
            }
            if (!matchOp(",")) break;
            if (peek().type === "op" && peek().value === "}") break;
          }
          if (!matchOp("}")) throw new Error("Expected }");
        }
        return obj;
      }
      throw new Error(`Unexpected token: ${t.type} ${t.value}`);
    };

    const result = parseExpr(scope || {});
    if (peek().type !== "eof") return undefined;
    return result;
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

  // Format inline markdown (**bold**, *italic*) safely on text nodes only
  s = _formatInlineRich(s, renderInlineFormatting);

  // Strictly sanitize FINAL HTML via DOMParser allowlist (immune to nested/reconstituted tag bypasses like <<b>iframe ...>)
  const ALLOWED_TAGS = new Set([
    "div",
    "span",
    "label",
    "input",
    "hr",
    "table",
    "thead",
    "tbody",
    "tr",
    "td",
    "th",
    "strong",
    "em",
    "del",
    "code",
    "br",
    "a",
  ]);
  const VOID_TAGS = new Set(["input", "hr", "br"]);

  if (typeof DOMParser !== "undefined") {
    try {
      const parser = new DOMParser();
      const doc = parser.parseFromString(`<div id="__dil_root__">${s}</div>`, "text/html");
      const srcRoot = doc.getElementById("__dil_root__");
      const serializeSafe = (node) => {
        if (node.nodeType === 3) {
          return escapeHtml(node.textContent || "");
        }
        if (node.nodeType !== 1) return "";
        const tag = (node.tagName || "").toLowerCase();
        // Drop dangerous containers AND their contents completely
        if (
          tag === "script" ||
          tag === "style" ||
          tag === "iframe" ||
          tag === "object" ||
          tag === "embed" ||
          tag === "svg" ||
          tag === "math" ||
          tag === "template"
        ) {
          return "";
        }
        const childrenHtml = Array.from(node.childNodes || []).map(serializeSafe).join("");
        if (!ALLOWED_TAGS.has(tag)) {
          return childrenHtml;
        }
        const outAttrs = [];
        const rawCls = node.getAttribute("class");
        if (rawCls) {
          const safeCls = String(rawCls).replace(/[^a-zA-Z0-9_\- ]/g, "").trim();
          if (safeCls) outAttrs.push(`class="${safeCls}"`);
        }
        if (tag === "div") {
          const rawStyle = node.getAttribute("style");
          if (rawStyle) {
            const safeParts = String(rawStyle)
              .split(";")
              .map((p) => p.trim())
              .filter(
                (p) =>
                  /^(?:width|height|background)\s*:\s*[#a-zA-Z0-9.,()% \-_]+$/i.test(p) &&
                  !/url\s*\(|expression\s*\(|javascript:/i.test(p)
              );
            if (safeParts.length) outAttrs.push(`style="${safeParts.join(";")}"`);
          }
        }
        if (tag === "input") {
          if ((node.getAttribute("type") || "").toLowerCase() !== "checkbox") return "";
          outAttrs.push('type="checkbox"');
          if (node.hasAttribute("checked") && node.getAttribute("checked") !== "false") {
            outAttrs.push("checked");
          }
        }
        if (tag === "a") {
          const href = String(node.getAttribute("href") || "").trim();
          if (/^https?:\/\//i.test(href)) {
            outAttrs.push(`href="${escapeHtml(href)}"`);
            outAttrs.push('target="_blank"');
            outAttrs.push('rel="noopener noreferrer"');
          }
        }
        const attrOut = outAttrs.length ? " " + outAttrs.join(" ") : "";
        if (VOID_TAGS.has(tag)) return `<${tag}${attrOut} />`;
        return `<${tag}${attrOut}>${childrenHtml}</${tag}>`;
      };
      s = srcRoot ? Array.from(srcRoot.childNodes || []).map(serializeSafe).join("") : "";
    } catch {
      s = escapeHtml(s);
    }
  } else {
    s = escapeHtml(s);
  }

  // Restore already-DOM-sanitized SVG diagrams
  s = s.replace(/@@DIL_SVG_(\d+)@@/g, (_m, idx) => svgHold[Number(idx)] || "");

  return `<div class="dil-widget-root">${s}</div>`;
}
