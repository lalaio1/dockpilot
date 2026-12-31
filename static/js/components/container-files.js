/* ==========================================================================
   DockPilot — navegador de arquivos de containers em execução
   ========================================================================== */

import { api } from "../api.js";
import {
  icon,
  escapeHtml,
  toast,
  toastApiError,
  openModal,
  confirmDialog,
  setButtonLoading,
  copyWithToast,
  showInlineAlert,
} from "../ui.js";
import { formatBytes, formatDate, pluralize } from "../utils.js";

const MAX_UPLOAD_BYTES = 64 * 1024 * 1024;
const MAX_SELECTION = 100;
const MAX_LIST_ENTRIES = 5000;
const MAX_EDIT_BYTES = 2 * 1024 * 1024;
const MAX_NAME_BYTES = 255;
const MAX_DIFF_LINES = 400;
const MAX_DIFF_CELLS = 2000000;
const MAX_RENDERED_SEARCH_MATCHES = 5000;
const FIND_DEBOUNCE_MS = 120;
const VALID_TYPES = new Set(["dir", "file", "symlink", "other"]);

function parentPath(path) {
  if (!path || path === "/") return null;
  const index = path.lastIndexOf("/");
  return index <= 0 ? "/" : path.slice(0, index);
}

function normalizeClientPath(value) {
  if (typeof value !== "string" || !value.startsWith("/")) return null;
  const parts = [];
  for (const part of value.split("/")) {
    if (!part || part === ".") continue;
    if (part === "..") {
      if (!parts.length) return null;
      parts.pop();
      continue;
    }
    parts.push(part);
  }
  return `/${parts.join("/")}`;
}

function pathSegments(path) {
  return path.split("/").filter((part) => part && part !== ".");
}

function formatMtime(seconds) {
  const value = Number(seconds);
  if (!Number.isFinite(value) || value <= 0) return "—";
  try {
    return formatDate(new Date(value * 1000).toISOString());
  } catch {
    return "—";
  }
}

function kindLabel(node) {
  if (node.type === "symlink") {
    if (node.target_type === "dir") return "link para pasta";
    if (node.target_type === "file") return "link para arquivo";
    return "link simbólico";
  }
  if (node.type === "other") return "arquivo especial";
  return "";
}

function validateEntryName(name) {
  if (typeof name !== "string" || !name.trim()) return "Informe um nome.";
  if (name === "." || name === "..") return "O nome não pode ser '.' ou '..'.";
  if (name.includes("/") || name.includes("\\")) return "O nome não pode conter barras.";
  if (/[\u0000-\u001f\u007f]/.test(name)) return "O nome contém caracteres inválidos.";
  let bytes = name.length;
  try { bytes = new TextEncoder().encode(name).length; } catch { /* ignore */ }
  if (bytes > MAX_NAME_BYTES) {
    return `O nome é muito longo (limite de ${MAX_NAME_BYTES} bytes).`;
  }
  return "";
}

function parseAbsolutePathInput(value) {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (!trimmed || !trimmed.startsWith("/")) return null;
  if (/[\u0000-\u001f\u007f]/.test(trimmed)) return null;
  return normalizeClientPath(trimmed);
}

function validateMoveTarget(paths, destination) {
  if (!Array.isArray(paths) || !paths.length) return "Selecione ao menos um item para mover.";
  if (paths.length > MAX_SELECTION) return `Selecione no máximo ${MAX_SELECTION} itens por operação.`;
  const dest = parseAbsolutePathInput(destination);
  if (!dest) return "Informe um caminho absoluto de destino válido (começando com /).";
  for (const source of paths) {
    if (!source || source === "/") return "A raiz '/' do container não pode ser movida.";
    if (dest === source || dest.startsWith(`${source}/`)) {
      return "Não é possível mover um item para dentro dele mesmo.";
    }
    if (dest === (parentPath(source) || "/")) {
      return "O item já está nessa pasta. Escolha outro destino.";
    }
  }
  return "";
}

function createRootNode() {
  return {
    path: "/",
    name: "/",
    type: "dir",
    target_type: "dir",
    size: 0,
    mtime: 0,
    link_target: "",
    parent: null,
    children: [],
    loaded: false,
    loading: false,
    expanded: true,
    truncated: false,
    truncatedLimit: MAX_LIST_ENTRIES,
    error: "",
    errorHint: "",
  };
}

function createEntryNode(entry, parent) {
  const path = typeof entry.path === "string" && entry.path ? entry.path : parent === "/" ? `/${entry.name}` : `${parent}/${entry.name}`;
  const rawType = typeof entry.type === "string" && VALID_TYPES.has(entry.type) ? entry.type : "other";
  return {
    path,
    name: typeof entry.name === "string" && entry.name ? entry.name : path.split("/").pop() || path,
    type: rawType,
    target_type: typeof entry.target_type === "string" ? entry.target_type : "",
    size: Math.max(0, Number(entry.size) || 0),
    mtime: Math.max(0, Number(entry.mtime) || 0),
    link_target: typeof entry.link_target === "string" ? entry.link_target : "",
    parent,
    children: [],
    loaded: false,
    loading: false,
    expanded: false,
    truncated: false,
    truncatedLimit: MAX_LIST_ENTRIES,
    error: "",
    errorHint: "",
  };
}

/* --------------------------------------------------------------------------
   Realce de sintaxe seguro (somente DOM/textContent), busca e diff
   -------------------------------------------------------------------------- */

const JS_KEYWORDS = new Set([
  "async", "await", "break", "case", "catch", "class", "const", "continue",
  "debugger", "default", "delete", "do", "else", "export", "extends", "finally",
  "for", "from", "function", "if", "import", "in", "instanceof", "let", "new",
  "of", "return", "static", "super", "switch", "this", "throw", "try", "typeof",
  "var", "void", "while", "with", "yield", "true", "false", "null", "undefined",
]);

const TS_KEYWORDS = new Set([
  ...JS_KEYWORDS, "abstract", "any", "as", "asserts", "boolean", "declare", "enum",
  "implements", "interface", "is", "keyof", "namespace", "never", "number",
  "private", "protected", "public", "readonly", "satisfies", "string", "symbol",
  "type", "unknown",
]);

const PY_KEYWORDS = new Set([
  "and", "as", "assert", "async", "await", "break", "class", "continue", "def",
  "del", "elif", "else", "except", "False", "finally", "for", "from", "global",
  "if", "import", "in", "is", "lambda", "None", "nonlocal", "not", "or", "pass",
  "raise", "return", "True", "try", "while", "with", "yield",
]);

const SH_KEYWORDS = new Set([
  "case", "do", "done", "elif", "else", "esac", "export", "fi", "for", "function",
  "if", "in", "local", "return", "then", "until", "while", "readonly", "declare",
]);

const SQL_KEYWORDS = new Set([
  "ALTER", "AND", "AS", "ASC", "BEGIN", "BETWEEN", "BY", "CASE", "COMMIT",
  "CREATE", "DELETE", "DESC", "DISTINCT", "DROP", "ELSE", "END", "EXISTS",
  "FROM", "GROUP", "HAVING", "IN", "INDEX", "INSERT", "INTO", "IS", "JOIN",
  "LEFT", "LIKE", "LIMIT", "NOT", "NULL", "ON", "OR", "ORDER", "OUTER",
  "PRIMARY", "REFERENCES", "RIGHT", "ROLLBACK", "SELECT", "SET", "TABLE",
  "THEN", "UNION", "UPDATE", "VALUES", "VIEW", "WHEN", "WHERE", "WITH",
]);

const DOCKER_KEYWORDS = new Set([
  "ADD", "ARG", "CMD", "COPY", "ENTRYPOINT", "ENV", "EXPOSE", "FROM", "HEALTHCHECK",
  "LABEL", "MAINTAINER", "ONBUILD", "RUN", "SHELL", "STOPSIGNAL", "USER", "VOLUME",
  "WORKDIR",
]);

const CSS_KEYWORDS = new Set([
  "@charset", "@container", "@font-face", "@import", "@keyframes", "@layer",
  "@media", "@supports", "!important", "inherit", "initial", "revert", "unset",
]);

const SYNTAX_CONFIG = {
  text: { strings: [], lineComments: [], blockComments: [], keywords: new Set() },
  json: {
    strings: ['"'],
    lineComments: [],
    blockComments: [],
    keywords: new Set(["true", "false", "null"]),
    jsonKeys: true,
  },
  js: {
    strings: ['"', "'", "`"],
    lineComments: ["//"],
    blockComments: [["/*", "*/"]],
    keywords: JS_KEYWORDS,
  },
  ts: {
    strings: ['"', "'", "`"],
    lineComments: ["//"],
    blockComments: [["/*", "*/"]],
    keywords: TS_KEYWORDS,
  },
  css: {
    strings: ['"', "'"],
    lineComments: [],
    blockComments: [["/*", "*/"]],
    keywords: CSS_KEYWORDS,
    propertyKeys: true,
  },
  html: {
    strings: ['"', "'"],
    lineComments: [],
    blockComments: [["<!--", "-->"]],
    keywords: new Set(),
    markup: true,
  },
  xml: {
    strings: ['"', "'"],
    lineComments: [],
    blockComments: [["<!--", "-->"]],
    keywords: new Set(),
    markup: true,
  },
  svg: {
    strings: ['"', "'"],
    lineComments: [],
    blockComments: [["<!--", "-->"]],
    keywords: new Set(),
    markup: true,
  },
  md: {
    strings: ["`"],
    lineComments: [],
    blockComments: [],
    keywords: new Set(),
    markdown: true,
  },
  py: {
    strings: ['"', "'"],
    lineComments: ["#"],
    blockComments: [],
    keywords: PY_KEYWORDS,
  },
  sh: {
    strings: ['"', "'"],
    lineComments: ["#"],
    blockComments: [],
    keywords: SH_KEYWORDS,
  },
  yaml: {
    strings: ['"', "'"],
    lineComments: ["#"],
    blockComments: [],
    keywords: new Set(["true", "false", "null", "yes", "no", "on", "off"]),
    keyValue: true,
  },
  ini: {
    strings: ['"', "'"],
    lineComments: ["#", ";"],
    blockComments: [],
    keywords: new Set(["true", "false", "yes", "no", "on", "off"]),
    keyValue: true,
  },
  toml: {
    strings: ['"', "'"],
    lineComments: ["#"],
    blockComments: [],
    keywords: new Set(["true", "false"]),
    keyValue: true,
  },
  env: {
    strings: ['"', "'"],
    lineComments: ["#"],
    blockComments: [],
    keywords: new Set(["true", "false"]),
    keyValue: true,
  },
  dockerfile: {
    strings: ['"', "'"],
    lineComments: ["#"],
    blockComments: [],
    keywords: DOCKER_KEYWORDS,
    caseInsensitive: true,
  },
  sql: {
    strings: ["'", '"'],
    lineComments: ["--"],
    blockComments: [["/*", "*/"]],
    keywords: SQL_KEYWORDS,
    caseInsensitive: true,
  },
};

function detectSyntaxLanguage(filename = "") {
  const base = String(filename || "").split("/").pop() || "";
  const lower = base.toLowerCase();
  if (!lower) return "text";
  if (lower === "dockerfile" || lower.startsWith("dockerfile.") || lower === "containerfile") {
    return "dockerfile";
  }
  if (lower === ".env" || lower.startsWith(".env.") || lower.endsWith(".env")) return "env";
  const ext = lower.includes(".") ? lower.slice(lower.lastIndexOf(".") + 1) : "";
  const map = {
    json: "json", jsonc: "json",
    js: "js", mjs: "js", cjs: "js", jsx: "js",
    ts: "ts", tsx: "ts", mts: "ts", cts: "ts",
    css: "css", scss: "css", less: "css",
    html: "html", htm: "html",
    xml: "xml", svg: "svg",
    md: "md", markdown: "md", mdx: "md",
    py: "py", pyw: "py",
    sh: "sh", bash: "sh", zsh: "sh", ksh: "sh",
    yaml: "yaml", yml: "yaml",
    ini: "ini", conf: "ini", cfg: "ini", toml: "toml", env: "env",
    sql: "sql",
  };
  return map[ext] || "text";
}

function tokenizeCodeLine(line, language, state) {
  const config = SYNTAX_CONFIG[language] || SYNTAX_CONFIG.text;
  const tokens = [];
  if (!line) return tokens;
  const push = (text, cls = "") => {
    if (text) tokens.push({ text, cls });
  };
  if (config.markdown) {
    const heading = line.match(/^(\s*)(#{1,6})(\s.*)?$/);
    if (heading) {
      push(heading[1]);
      push(heading[2], "tok-keyword");
      if (heading[3]) push(heading[3], "tok-keyword");
      return tokens;
    }
  }
  let i = 0;
  let onlyWhitespace = true;
  while (i < line.length) {
    if (state.blockComment) {
      const endIdx = line.indexOf(state.blockComment, i);
      if (endIdx === -1) {
        push(line.slice(i), "tok-comment");
        i = line.length;
        break;
      }
      const endPos = endIdx + state.blockComment.length;
      push(line.slice(i, endPos), "tok-comment");
      i = endPos;
      state.blockComment = "";
      onlyWhitespace = false;
      continue;
    }
    if (config.blockComments?.length) {
      let opened = false;
      for (const [open, close] of config.blockComments) {
        if (!line.startsWith(open, i)) continue;
        const endIdx = line.indexOf(close, i + open.length);
        if (endIdx === -1) {
          push(line.slice(i), "tok-comment");
          state.blockComment = close;
          i = line.length;
        } else {
          const endPos = endIdx + close.length;
          push(line.slice(i, endPos), "tok-comment");
          i = endPos;
        }
        opened = true;
        onlyWhitespace = false;
        break;
      }
      if (opened) continue;
    }
    if (config.lineComments?.length) {
      let isComment = false;
      for (const marker of config.lineComments) {
        if (line.startsWith(marker, i)) {
          isComment = true;
          break;
        }
      }
      if (isComment) {
        push(line.slice(i), "tok-comment");
        i = line.length;
        break;
      }
    }
    const ch = line[i];
    if (config.markup && ch === "<") {
      const rest = line.slice(i);
      const tagMatch = rest.match(/^(<\/?)([A-Za-z][\w:-]*)/);
      if (tagMatch) {
        push(tagMatch[1]);
        push(tagMatch[2], "tok-tag");
        i += tagMatch[0].length;
        onlyWhitespace = false;
        continue;
      }
      const closeMatch = rest.match(/^\/?>/);
      if (closeMatch) {
        push(closeMatch[0]);
        i += closeMatch[0].length;
        onlyWhitespace = false;
        continue;
      }
    }
    if (config.markup) {
      const attrMatch = line.slice(i).match(/^([A-Za-z_:][\w:.-]*)(?=\s*=)/);
      if (attrMatch) {
        push(attrMatch[1], "tok-key");
        i += attrMatch[1].length;
        onlyWhitespace = false;
        continue;
      }
    }
    if (config.strings?.includes(ch)) {
      const quote = ch;
      let j = i + 1;
      let closed = false;
      while (j < line.length) {
        if (line[j] === "\\") {
          j += 2;
          continue;
        }
        if (line[j] === quote) {
          j += 1;
          closed = true;
          break;
        }
        j += 1;
      }
      const text = line.slice(i, closed ? j : line.length);
      i = closed ? j : line.length;
      let cls = "tok-string";
      if (config.jsonKeys) {
        let k = i;
        while (k < line.length && /\s/.test(line[k])) k += 1;
        if (line[k] === ":") cls = "tok-key";
      }
      push(text, cls);
      onlyWhitespace = false;
      continue;
    }
    if (ch >= "0" && ch <= "9" || (ch === "-" && line[i + 1] >= "0" && line[i + 1] <= "9")) {
      const numMatch = line.slice(i).match(/^-?(?:0[xX][0-9a-fA-F]+|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\b/);
      if (numMatch && (i === 0 || !/[\w$]/.test(line[i - 1]))) {
        push(numMatch[0], "tok-number");
        i += numMatch[0].length;
        onlyWhitespace = false;
        continue;
      }
    }
    if (onlyWhitespace && (config.keyValue || config.propertyKeys)) {
      const keyMatch = line.slice(i).match(/^([A-Za-z0-9_.@-]+)(\s*[:=])/);
      if (keyMatch) {
        push(keyMatch[1], "tok-key");
        push(keyMatch[2]);
        i += keyMatch[0].length;
        onlyWhitespace = false;
        continue;
      }
    }
    if (ch === "@") {
      const atMatch = line.slice(i).match(/^@[\w-]+/);
      if (atMatch) {
        const isKeyword = config.keywords?.has(atMatch[0]);
        push(atMatch[0], isKeyword ? "tok-keyword" : "");
        i += atMatch[0].length;
        onlyWhitespace = false;
        continue;
      }
    }
    const wordMatch = line.slice(i).match(/^[A-Za-z_$][\w$-]*/);
    if (wordMatch) {
      const word = wordMatch[0];
      const check = config.caseInsensitive ? word.toUpperCase() : word;
      let cls = "";
      if (config.keywords && (
        config.keywords.has(check) ||
        config.keywords.has(word) ||
        config.keywords.has(word.toLowerCase())
      )) {
        cls = "tok-keyword";
      }
      push(word, cls);
      i += word.length;
      if (!/^\s/.test(word)) onlyWhitespace = false;
      continue;
    }
    push(ch);
    i += 1;
    if (!/\s/.test(ch)) onlyWhitespace = false;
  }
  return tokens;
}

function findTextMatches(text, query, { caseSensitive = false } = {}) {
  const source = String(text ?? "");
  const needle = String(query ?? "");
  if (!needle) return [];
  const escaped = needle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  let regex;
  try {
    regex = new RegExp(escaped, caseSensitive ? "g" : "gi");
  } catch {
    return [];
  }
  const matches = [];
  let match;
  while ((match = regex.exec(source)) !== null) {
    if (match[0].length === 0) {
      regex.lastIndex += 1;
      continue;
    }
    matches.push({ start: match.index, end: match.index + match[0].length });
  }
  return matches;
}

function buildLineNumbersText(text) {
  const count = Math.max(1, String(text ?? "").split("\n").length);
  const numbers = [];
  for (let i = 1; i <= count; i += 1) numbers.push(String(i));
  return numbers.join("\n");
}

function renderHighlightedElement(container, text, language, {
  query = "",
  caseSensitive = false,
  activeMatch = -1,
} = {}) {
  const source = String(text ?? "");
  container.replaceChildren();
  const lines = source.split("\n");
  const matches = query ? findTextMatches(source, query, { caseSensitive }) : [];
  // Limita a quantidade de <mark> renderizados em arquivos grandes, mas
  // preserva a correspondência ativa mesmo quando ela está além do limite.
  let renderMatches = matches;
  let matchesCapped = false;
  if (matches.length > MAX_RENDERED_SEARCH_MATCHES) {
    matchesCapped = true;
    renderMatches = matches
      .slice(0, MAX_RENDERED_SEARCH_MATCHES)
      .map((match, index) => ({ start: match.start, end: match.end, index }));
    if (activeMatch >= MAX_RENDERED_SEARCH_MATCHES && activeMatch < matches.length) {
      const active = matches[activeMatch];
      renderMatches.push({ start: active.start, end: active.end, index: activeMatch });
      renderMatches.sort((a, b) => a.start - b.start);
    }
  }
  const lineStarts = [];
  let globalOffset = 0;
  for (const line of lines) {
    lineStarts.push(globalOffset);
    globalOffset += line.length + 1;
  }
  const state = { blockComment: "" };
  const frag = document.createDocumentFragment();
  const appendPlain = (parent, piece, cls) => {
    if (!piece) return;
    if (cls) {
      const span = document.createElement("span");
      span.className = cls;
      span.textContent = piece;
      parent.appendChild(span);
    } else {
      parent.appendChild(document.createTextNode(piece));
    }
  };
  const appendWithMatches = (parent, piece, cls, pieceStart) => {
    if (!piece) return;
    if (!renderMatches.length) {
      appendPlain(parent, piece, cls);
      return;
    }
    const pieceEnd = pieceStart + piece.length;
    let cursor = 0;
    // Busca binária pela primeira correspondência que termina após o token.
    let low = 0;
    let high = renderMatches.length;
    while (low < high) {
      const mid = (low + high) >> 1;
      if (renderMatches[mid].end <= pieceStart) low = mid + 1;
      else high = mid;
    }
    for (let m = low; m < renderMatches.length; m += 1) {
      const match = renderMatches[m];
      if (match.start >= pieceEnd) break;
      if (match.end <= pieceStart) continue;
      const matchIndex = matchesCapped ? match.index : m;
      const localStart = Math.max(0, match.start - pieceStart);
      const localEnd = Math.min(piece.length, match.end - pieceStart);
      if (localStart > cursor) appendPlain(parent, piece.slice(cursor, localStart), cls);
      if (localEnd > localStart) {
        const mark = document.createElement("mark");
        mark.className = `files-search-hit${cls ? ` ${cls}` : ""}${matchIndex === activeMatch ? " is-active" : ""}`;
        mark.dataset.matchIndex = String(matchIndex);
        mark.textContent = piece.slice(localStart, localEnd);
        parent.appendChild(mark);
      }
      cursor = Math.max(cursor, localEnd);
    }
    if (cursor < piece.length) appendPlain(parent, piece.slice(cursor), cls);
  };
  lines.forEach((line, lineIndex) => {
    const lineEl = document.createElement("div");
    lineEl.className = "files-code-line";
    lineEl.dataset.line = String(lineIndex + 1);
    const tokens = tokenizeCodeLine(line, language, state);
    let tokenOffset = 0;
    for (const token of tokens) {
      appendWithMatches(lineEl, token.text, token.cls, lineStarts[lineIndex] + tokenOffset);
      tokenOffset += token.text.length;
    }
    frag.appendChild(lineEl);
  });
  container.appendChild(frag);
}

function buildLineDiff(original, next, { maxLines = MAX_DIFF_LINES, context = 3 } = {}) {
  const oldLines = String(original ?? "").split("\n");
  const newLines = String(next ?? "").split("\n");
  let prefix = 0;
  while (prefix < oldLines.length && prefix < newLines.length && oldLines[prefix] === newLines[prefix]) {
    prefix += 1;
  }
  let suffix = 0;
  while (
    suffix < oldLines.length - prefix &&
    suffix < newLines.length - prefix &&
    oldLines[oldLines.length - 1 - suffix] === newLines[newLines.length - 1 - suffix]
  ) {
    suffix += 1;
  }
  const oldMid = oldLines.slice(prefix, oldLines.length - suffix);
  const newMid = newLines.slice(prefix, newLines.length - suffix);
  const ops = [];
  const pushSame = (text, oldNumber, newNumber) =>
    ops.push({ type: "same", text, oldNumber, newNumber });
  const pushRemove = (text, oldNumber) =>
    ops.push({ type: "remove", text, oldNumber, newNumber: null });
  const pushAdd = (text, newNumber) =>
    ops.push({ type: "add", text, oldNumber: null, newNumber });
  for (let i = 0; i < prefix; i += 1) pushSame(oldLines[i], i + 1, i + 1);
  let approximate = false;
  const cells = (oldMid.length + 1) * (newMid.length + 1);
  if (!oldMid.length) {
    for (let j = 0; j < newMid.length; j += 1) pushAdd(newMid[j], prefix + j + 1);
  } else if (!newMid.length) {
    for (let i = 0; i < oldMid.length; i += 1) pushRemove(oldMid[i], prefix + i + 1);
  } else if (cells <= MAX_DIFF_CELLS) {
    const cols = newMid.length + 1;
    const rows = oldMid.length + 1;
    const dp = new Uint32Array(rows * cols);
    for (let i = oldMid.length - 1; i >= 0; i -= 1) {
      for (let j = newMid.length - 1; j >= 0; j -= 1) {
        if (oldMid[i] === newMid[j]) {
          dp[i * cols + j] = dp[(i + 1) * cols + j + 1] + 1;
        } else {
          dp[i * cols + j] = Math.max(dp[(i + 1) * cols + j], dp[i * cols + j + 1]);
        }
      }
    }
    let i = 0;
    let j = 0;
    while (i < oldMid.length && j < newMid.length) {
      if (oldMid[i] === newMid[j]) {
        pushSame(oldMid[i], prefix + i + 1, prefix + j + 1);
        i += 1;
        j += 1;
      } else if (dp[(i + 1) * cols + j] >= dp[i * cols + j + 1]) {
        pushRemove(oldMid[i], prefix + i + 1);
        i += 1;
      } else {
        pushAdd(newMid[j], prefix + j + 1);
        j += 1;
      }
    }
    while (i < oldMid.length) {
      pushRemove(oldMid[i], prefix + i + 1);
      i += 1;
    }
    while (j < newMid.length) {
      pushAdd(newMid[j], prefix + j + 1);
      j += 1;
    }
  } else {
    approximate = true;
    for (let i = 0; i < oldMid.length; i += 1) pushRemove(oldMid[i], prefix + i + 1);
    for (let j = 0; j < newMid.length; j += 1) pushAdd(newMid[j], prefix + j + 1);
  }
  for (let k = 0; k < suffix; k += 1) {
    const oldIndex = oldLines.length - suffix + k;
    const newIndex = newLines.length - suffix + k;
    pushSame(oldLines[oldIndex], oldIndex + 1, newIndex + 1);
  }
  let added = 0;
  let removed = 0;
  for (const op of ops) {
    if (op.type === "add") added += 1;
    else if (op.type === "remove") removed += 1;
  }
  let display = ops;
  let truncated = approximate;
  if (ops.length > maxLines) {
    const keep = new Set();
    ops.forEach((op, index) => {
      if (op.type === "same") return;
      const start = Math.max(0, index - context);
      const end = Math.min(ops.length - 1, index + context);
      for (let x = start; x <= end; x += 1) keep.add(x);
    });
    display = [...keep].sort((a, b) => a - b).map((index) => ops[index]);
    if (display.length > maxLines) display = display.slice(0, maxLines);
    truncated = true;
  }
  return {
    lines: display,
    added,
    removed,
    truncated,
    approximate,
    totalLines: ops.length,
    oldLineCount: oldLines.length,
    newLineCount: newLines.length,
  };
}

export function openContainerFilesModal(container) {
  if (!container?.name) return;

  const containerName = String(container.name);
  const containerImage = container.image ? String(container.image) : "";
  const initialState = String(container.state || "running").toLowerCase();
  if (container.state && initialState !== "running") {
    toast(
      initialState === "paused"
        ? "Retome o container antes de acessar os arquivos."
        : "Inicie o container antes de acessar os arquivos.",
      "warning"
    );
    return;
  }

  let closed = false;
  let searchTimer = null;
  let generation = 0;
  let uploadController = null;
  let dragPaths = [];
  let dragSourcePath = "";
  let formSeq = 0;
  const nodes = new Map();
  const selected = new Set();
  const state = {
    workdir: "/",
    activeDir: "/",
    query: "",
    status: "",
    archiveBusy: false,
    uploadBusy: false,
    refreshing: false,
    mutationBusy: false,
  };
  nodes.set("/", createRootNode());

  const modal = openModal({
    title: "Arquivos do container",
    subtitle: containerImage ? `${containerName} · ${containerImage}` : containerName,
    iconName: "folder",
    size: "modal-xl",
    body: `
      <div class="files-modal">
        <div class="files-toolbar">
          <div class="files-toolbar-row">
            <button type="button" class="btn btn-secondary btn-sm" data-files-tool="root" title="Ir para a raiz do container">${icon("hard-drive", 14)} Raiz</button>
            <button type="button" class="btn btn-secondary btn-sm" data-files-tool="workdir" title="Abrir diretório de trabalho do container">${icon("folder", 14)} Workdir</button>
            <button type="button" class="btn btn-secondary btn-sm" data-files-tool="refresh" title="Recarregar as pastas já abertas">${icon("refresh-cw", 14)} Atualizar</button>
            <span class="toolbar-spacer"></span>
            <button type="button" class="btn btn-primary btn-sm" data-files-tool="upload" title="Enviar arquivos para a pasta de destino">${icon("upload", 14)} Enviar arquivo</button>
            <button type="button" class="btn btn-secondary btn-sm" data-files-tool="download-selected" title="Baixar os itens selecionados em um archive .tar.gz" disabled>${icon("download", 14)} Baixar selecionados</button>
          </div>
          <div class="files-toolbar-row">
            <button type="button" class="btn btn-secondary btn-sm" data-files-tool="create-file" title="Criar novo arquivo na pasta de destino">${icon("plus", 14)} Novo arquivo</button>
            <button type="button" class="btn btn-secondary btn-sm" data-files-tool="create-dir" title="Criar nova pasta na pasta de destino">${icon("folder", 14)} Nova pasta</button>
            <button type="button" class="btn btn-secondary btn-sm" data-files-tool="rename-selected" title="Renomear o item selecionado" disabled>${icon("pencil", 14)} Renomear</button>
            <button type="button" class="btn btn-secondary btn-sm" data-files-tool="move-selected" title="Mover os itens selecionados para outra pasta" disabled>${icon("arrow-right", 14)} Mover</button>
            <button type="button" class="btn btn-danger-soft btn-sm" data-files-tool="delete-selected" title="Excluir os itens selecionados" disabled>${icon("trash", 14)} Excluir</button>
            <span class="toolbar-spacer"></span>
            <button type="button" class="btn btn-ghost btn-sm" data-files-tool="clear-selection" disabled>Limpar seleção</button>
          </div>
          <div class="files-toolbar-row">
            <label class="search-box search-box-sm files-search">
              ${icon("search", 14)}
              <input type="search" id="files-search-input" placeholder="Filtrar arquivos e pastas carregados…" autocomplete="off" spellcheck="false" aria-label="Filtrar arquivos e pastas" autofocus>
              <button type="button" class="search-clear hidden" data-files-search-clear aria-label="Limpar filtro de arquivos">${icon("x", 12)}</button>
            </label>
            <span class="files-dest" title="Pasta de destino do upload">
              ${icon("upload", 13)} <span>Destino:</span> <code data-files-dest>/</code>
            </span>
            <span class="toolbar-spacer"></span>
            <span class="hint files-selection" data-files-selection>${icon("check", 12)} Nenhum item selecionado</span>
          </div>
          <div class="files-status" data-files-status role="status" aria-live="polite"></div>
        </div>
        <div class="js-files-alert"></div>
        <div class="files-upload-panel hidden" data-files-upload-panel>
          <div class="files-upload-head">
            <span class="files-upload-label">${icon("upload", 13)} <span data-files-upload-name>Enviando…</span></span>
            <span class="files-upload-bytes" data-files-upload-bytes></span>
            <span class="files-upload-percent" data-files-upload-percent>0%</span>
            <button type="button" class="btn btn-secondary btn-sm" data-files-upload-cancel>Cancelar envio</button>
          </div>
          <div class="files-progress" data-files-upload-progress role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0" aria-label="Progresso do envio">
            <span class="files-progress-bar" data-files-upload-bar></span>
          </div>
        </div>
        <div class="files-tree-wrap files-dropzone" data-files-dropzone>
          <div class="files-tree" data-files-tree role="tree" aria-label="Arquivos do container ${escapeHtml(containerName)}"></div>
          <div class="files-drop-hint" data-files-drop-hint>${icon("arrow-right", 13)} Solte em uma pasta para mover</div>
          <div class="files-drop-hint files-drop-hint-upload" data-files-drop-upload-hint>${icon("upload", 13)} Solte para enviar para <span data-files-drop-dest>/</span></div>
        </div>
        <input type="file" class="files-upload-input" data-files-upload-input multiple hidden aria-hidden="true" tabindex="-1">
      </div>
    `,
    footer: `
      <span class="foot-left">Operações feitas dentro do container · links simbólicos não são seguidos · pastas em .tar.gz · upload até 64 MiB por arquivo · edição de texto até 2 MiB</span>
      <button type="button" class="btn btn-ghost" data-modal-close>Fechar</button>
    `,
    onClose: () => {
      closed = true;
      clearTimeout(searchTimer);
      if (uploadController) {
        try { uploadController.abort(); } catch { /* ignore */ }
      }
    },
  });

  const $ = (selector) => modal.body.querySelector(selector);
  const treeEl = $("[data-files-tree]");
  const treeWrap = $("[data-files-dropzone]");
  const alertHost = $(".js-files-alert");
  const searchInput = $("#files-search-input");
  const clearSearchBtn = $("[data-files-search-clear]");
  const fileInput = $("[data-files-upload-input]");
  const uploadBtn = $('[data-files-tool="upload"]');
  const refreshBtn = $('[data-files-tool="refresh"]');
  const rootBtn = $('[data-files-tool="root"]');
  const workdirBtn = $('[data-files-tool="workdir"]');
  const downloadBtn = $('[data-files-tool="download-selected"]');
  const clearSelectionBtn = $('[data-files-tool="clear-selection"]');
  const createFileBtn = $('[data-files-tool="create-file"]');
  const createDirBtn = $('[data-files-tool="create-dir"]');
  const renameSelectedBtn = $('[data-files-tool="rename-selected"]');
  const moveSelectedBtn = $('[data-files-tool="move-selected"]');
  const deleteSelectedBtn = $('[data-files-tool="delete-selected"]');
  const destEl = $("[data-files-dest]");
  const selectionEl = $("[data-files-selection]");
  const statusEl = $("[data-files-status]");
  const uploadPanel = $("[data-files-upload-panel]");
  const uploadNameEl = $("[data-files-upload-name]");
  const uploadBytesEl = $("[data-files-upload-bytes]");
  const uploadPercentEl = $("[data-files-upload-percent]");
  const uploadProgressEl = $("[data-files-upload-progress]");
  const uploadBarEl = $("[data-files-upload-bar]");
  const uploadCancelBtn = $("[data-files-upload-cancel]");
  const dropDestEl = $("[data-files-drop-dest]");

  function rootNode() {
    let root = nodes.get("/");
    if (!root) {
      root = createRootNode();
      nodes.set("/", root);
    }
    return root;
  }

  function isBusy() {
    return state.archiveBusy || state.uploadBusy || state.refreshing || state.mutationBusy;
  }

  function removeSubtree(path) {
    const node = nodes.get(path);
    if (!node) return;
    for (const childPath of [...node.children]) removeSubtree(childPath);
    nodes.delete(path);
    selected.delete(path);
  }

  function mergeEntries(node, entries) {
    const oldPaths = [...node.children];
    const nextPaths = [];
    const seen = new Set();
    for (const entry of entries) {
      if (!entry || typeof entry !== "object") continue;
      const path = typeof entry.path === "string" && entry.path
        ? entry.path
        : node.path === "/"
          ? `/${entry.name}`
          : `${node.path}/${entry.name}`;
      if (!path || seen.has(path) || path === node.path) continue;
      seen.add(path);
      let existing = nodes.get(path);
      const meta = createEntryNode({ ...entry, path }, node.path);
      if (existing) {
        const wasDir = existing.type === "dir";
        existing.name = meta.name;
        existing.type = meta.type;
        existing.target_type = meta.target_type;
        existing.size = meta.size;
        existing.mtime = meta.mtime;
        existing.link_target = meta.link_target;
        existing.parent = node.path;
        if (!wasDir || meta.type !== "dir") {
          for (const childPath of [...existing.children]) removeSubtree(childPath);
          existing.children = [];
          existing.loaded = false;
          existing.loading = false;
          existing.expanded = false;
          existing.error = "";
          existing.errorHint = "";
        }
      } else {
        existing = meta;
        nodes.set(path, existing);
      }
      nextPaths.push(path);
    }
    for (const oldPath of oldPaths) {
      if (!nextPaths.includes(oldPath)) removeSubtree(oldPath);
    }
    node.children = nextPaths;
  }

  function isVisible(node, visibleSet) {
    return visibleSet === null || visibleSet.has(node.path);
  }

  function computeVisible() {
    const query = state.query.trim().toLowerCase();
    if (!query) return null;
    const visible = new Set();
    const visit = (node, ancestorMatched) => {
      const isRoot = node.path === "/";
      const selfMatch = !isRoot && (
        node.name.toLowerCase().includes(query) ||
        node.path.toLowerCase().includes(query) ||
        (node.type === "symlink" && node.link_target.toLowerCase().includes(query))
      );
      const includeAll = Boolean(ancestorMatched) || selfMatch;
      let hasVisibleDescendant = false;
      if (node.type === "dir" && node.expanded && node.loaded) {
        for (const childPath of node.children) {
          const child = nodes.get(childPath);
          if (!child) continue;
          if (visit(child, includeAll)) hasVisibleDescendant = true;
        }
      }
      if (includeAll || hasVisibleDescendant) {
        visible.add(node.path);
        return true;
      }
      return false;
    };
    visit(rootNode(), false);
    return visible;
  }

  function renderChildren(node, visibleSet) {
    if (node.loading) {
      return `<div class="files-row-status"><span class="spinner spinner-sm"></span> Carregando pasta…</div>`;
    }
    if (node.error) {
      return `<div class="files-row-status error" role="alert">${icon("alert-triangle", 14)}<span>${escapeHtml(node.error)}${node.errorHint ? ` <span class="files-error-hint">${escapeHtml(node.errorHint)}</span>` : ""}</span><button type="button" class="btn btn-ghost btn-sm" data-files-action="retry" data-path="${escapeHtml(node.path)}">Tentar novamente</button></div>`;
    }
    if (!node.loaded) {
      return `<div class="files-row-status"><span class="spinner spinner-sm"></span> Carregando pasta…</div>`;
    }
    const children = node.children
      .map((childPath) => nodes.get(childPath))
      .filter((child) => child && isVisible(child, visibleSet));
    let rows = "";
    if (!children.length) {
      rows = `<div class="files-row-status">${state.query.trim() ? "Nenhum item corresponde ao filtro." : "Pasta vazia."}</div>`;
    } else {
      rows = children.map((child) => renderNode(child, visibleSet)).join("");
    }
    if (node.truncated) {
      rows += `<div class="files-row-status warn">${icon("alert-triangle", 13)}<span>Exibindo apenas os primeiros ${escapeHtml(node.truncatedLimit || MAX_LIST_ENTRIES)} itens desta pasta.</span></div>`;
    }
    return `<div class="files-children" role="group">${rows}</div>`;
  }

  function renderNode(node, visibleSet) {
    const isDir = node.type === "dir";
    const isFile = node.type === "file";
    const isRoot = node.path === "/";
    const selectable = !isRoot && (isDir || isFile);
    const isSelected = selected.has(node.path);
    const pathAttr = escapeHtml(node.path);
    const nameAttr = escapeHtml(isRoot ? "/" : node.name);
    const isActive = isDir && state.activeDir === node.path;

    let iconName = "file-text";
    if (isDir) iconName = isRoot ? "hard-drive" : "folder";
    else if (node.type === "symlink") iconName = "hard-link";
    else if (node.type === "other") iconName = "file-text";

    const checkboxHtml = selectable
      ? `<input type="checkbox" class="files-check" data-files-check data-path="${pathAttr}" ${isSelected ? "checked" : ""} aria-label="Selecionar ${nameAttr}">`
      : `<span class="files-check-spacer" aria-hidden="true"></span>`;

    const chevronHtml = isDir
      ? `<button type="button" class="files-chevron" data-files-action="toggle" data-path="${pathAttr}" aria-expanded="${node.expanded ? "true" : "false"}" aria-label="${node.expanded ? "Recolher" : "Expandir"} pasta ${nameAttr}" title="${node.expanded ? "Recolher" : "Expandir"}">${icon(node.expanded ? "chevron-down" : "chevron-right", 14)}</button>`
      : `<span class="files-chevron-spacer" aria-hidden="true"></span>`;

    const labelHtml = `<span class="files-name-text">${escapeHtml(isRoot ? "/ (raiz do container)" : node.name)}</span>${isActive ? `<span class="badge badge-blue files-active-badge">destino</span>` : ""}`;

    let nameHtml = "";
    if (isDir) {
      nameHtml = `<button type="button" class="files-name" data-files-action="toggle" data-path="${pathAttr}" title="${node.expanded ? "Recolher" : "Abrir"} pasta ${nameAttr}">${icon(iconName, 15)}${labelHtml}</button>`;
    } else if (isFile) {
      nameHtml = `<button type="button" class="files-name" data-files-action="preview" data-path="${pathAttr}" title="Pré-visualizar ${nameAttr}">${icon(iconName, 15)}${labelHtml}</button>`;
    } else {
      nameHtml = `<span class="files-name files-name-static" title="${escapeHtml(kindLabel(node))}">${icon(iconName, 15)}${labelHtml}</span>`;
    }

    let metaHtml = "";
    if (isDir) {
      const count = node.loaded ? pluralize(node.children.length, "item", "itens") : "";
      metaHtml = `<span class="files-meta"><span>${escapeHtml(count)}</span></span>`;
    } else if (isFile) {
      metaHtml = `<span class="files-meta"><span title="Tamanho">${escapeHtml(formatBytes(node.size))}</span><span class="files-mtime" title="Modificado em ${escapeHtml(formatMtime(node.mtime))}">${escapeHtml(formatMtime(node.mtime))}</span></span>`;
    } else if (node.type === "symlink") {
      const target = node.link_target || "?";
      metaHtml = `<span class="files-meta"><span class="files-link-target" title="${escapeHtml(kindLabel(node))}: ${escapeHtml(target)}">→ ${escapeHtml(target)}</span><span class="badge badge-amber">${escapeHtml(kindLabel(node))}</span></span>`;
    } else {
      metaHtml = `<span class="files-meta"><span class="badge badge-slate">${escapeHtml(kindLabel(node))}</span></span>`;
    }

    const actions = [];
    if (isDir) {
      actions.push(`<button type="button" class="files-act accent" data-files-action="upload-here" data-path="${pathAttr}" title="Enviar arquivo para esta pasta" aria-label="Enviar arquivo para ${nameAttr}">${icon("upload", 14)}</button>`);
      if (!isRoot) {
        actions.push(`<button type="button" class="files-act" data-files-action="download-dir" data-path="${pathAttr}" title="Baixar pasta como .tar.gz" aria-label="Baixar pasta ${nameAttr} como .tar.gz">${icon("download", 14)}</button>`);
      }
    } else if (isFile) {
      actions.push(`<button type="button" class="files-act" data-files-action="preview" data-path="${pathAttr}" title="Pré-visualizar arquivo" aria-label="Pré-visualizar ${nameAttr}">${icon("eye", 14)}</button>`);
      actions.push(`<button type="button" class="files-act" data-files-action="download-file" data-path="${pathAttr}" title="Baixar arquivo" aria-label="Baixar ${nameAttr}">${icon("download", 14)}</button>`);
    }
    if (!isRoot) {
      actions.push(`<button type="button" class="files-act" data-files-action="rename" data-path="${pathAttr}" title="Renomear" aria-label="Renomear ${nameAttr}">${icon("pencil", 14)}</button>`);
      actions.push(`<button type="button" class="files-act danger" data-files-action="delete" data-path="${pathAttr}" title="Excluir" aria-label="Excluir ${nameAttr}">${icon("trash", 14)}</button>`);
    }
    actions.push(`<button type="button" class="files-act" data-files-action="copy" data-path="${pathAttr}" title="Copiar caminho" aria-label="Copiar caminho de ${nameAttr}">${icon("copy", 14)}</button>`);

    const childrenHtml = isDir && node.expanded ? renderChildren(node, visibleSet) : "";
    const draggable = selectable ? ' draggable="true"' : "";

    return `
      <div class="files-node files-node-${escapeHtml(node.type)}${isSelected ? " is-selected" : ""}" role="treeitem" aria-selected="${isSelected}"${isDir ? ` aria-expanded="${node.expanded ? "true" : "false"}"` : ""} data-node-path="${pathAttr}">
        <div class="files-row${isActive ? " is-active" : ""}"${draggable}>
          ${checkboxHtml}
          ${chevronHtml}
          ${nameHtml}
          ${metaHtml}
          <span class="files-actions">${actions.join("")}</span>
        </div>
        ${childrenHtml}
      </div>
    `;
  }

  function captureTreeFocus() {
    const active = document.activeElement;
    if (!active || !treeEl.contains(active)) return null;
    if (active.matches("[data-files-check]")) {
      return { kind: "check", path: active.dataset.path || "" };
    }
    if (active.dataset.filesAction) {
      return {
        kind: "action",
        action: active.dataset.filesAction,
        path: active.dataset.path || "",
      };
    }
    return null;
  }

  function restoreTreeFocus(focus) {
    if (!focus) return;
    let selector = "[data-files-check]";
    if (focus.kind === "action") {
      if (!/^[a-z-]+$/.test(focus.action || "")) return;
      selector = `[data-files-action="${focus.action}"]`;
    }
    for (const el of treeEl.querySelectorAll(selector)) {
      if ((el.dataset.path || "") === focus.path) {
        try {
          el.focus({ preventScroll: true });
        } catch {
          /* ignore */
        }
        return;
      }
    }
  }

  function renderTree() {
    const focus = captureTreeFocus();
    const scrollTop = treeEl.scrollTop;
    const visibleSet = computeVisible();
    treeEl.innerHTML = renderNode(rootNode(), visibleSet);
    treeEl.scrollTop = scrollTop;
    restoreTreeFocus(focus);
  }

  function updateDest() {
    if (destEl) destEl.textContent = state.activeDir;
    if (workdirBtn) {
      workdirBtn.title = state.workdir === "/"
        ? "Diretório de trabalho do container: /"
        : `Abrir diretório de trabalho: ${state.workdir}`;
    }
  }

  function updateToolbar() {
    updateDest();
    const busy = isBusy();
    if (selectionEl) {
      selectionEl.innerHTML = selected.size
        ? `${icon("check", 12)} ${escapeHtml(pluralize(selected.size, "item selecionado", "itens selecionados"))}`
        : `${icon("check", 12)} Nenhum item selecionado`;
    }
    if (statusEl) statusEl.textContent = state.status || "";
    if (clearSelectionBtn) clearSelectionBtn.disabled = selected.size === 0 || busy;
    if (downloadBtn) downloadBtn.disabled = selected.size === 0 || busy;
    if (uploadBtn) uploadBtn.disabled = busy;
    if (refreshBtn) refreshBtn.disabled = busy;
    if (rootBtn) rootBtn.disabled = busy;
    if (workdirBtn) workdirBtn.disabled = busy;
    if (createFileBtn) createFileBtn.disabled = busy;
    if (createDirBtn) createDirBtn.disabled = busy;
    if (renameSelectedBtn) renameSelectedBtn.disabled = busy || selected.size !== 1;
    if (moveSelectedBtn) moveSelectedBtn.disabled = busy || selected.size === 0;
    if (deleteSelectedBtn) deleteSelectedBtn.disabled = busy || selected.size === 0;
  }

  function render() {
    if (closed) return;
    renderTree();
    updateToolbar();
  }

  async function loadDir(path, { force = false, silent = false } = {}) {
    let node = nodes.get(path);
    if (!node || node.type !== "dir") return false;
    if (node.loading) return false;
    if (node.loaded && !force) return true;
    node.loading = true;
    node.error = "";
    node.errorHint = "";
    const requestGeneration = generation;
    if (!silent) render();
    try {
      const data = await api.containers.files(containerName, path);
      if (closed || requestGeneration !== generation) return false;
      if (typeof data?.workdir === "string" && data.workdir.startsWith("/")) {
        state.workdir = normalizeClientPath(data.workdir) || "/";
      }
      node = nodes.get(path);
      if (!node || node.type !== "dir") return false;
      const entries = Array.isArray(data?.entries) ? data.entries : [];
      mergeEntries(node, entries);
      node.loaded = true;
      node.loading = false;
      node.truncated = Boolean(data?.truncated);
      node.truncatedLimit = Number(data?.limit) || MAX_LIST_ENTRIES;
      if (path === "/") node.expanded = true;
      return true;
    } catch (error) {
      if (requestGeneration !== generation) return false;
      node = nodes.get(path);
      if (node) {
        node.loading = false;
        node.loaded = false;
        node.error = error?.message || "Não foi possível listar a pasta.";
        node.errorHint = error?.hint || "";
      }
      return false;
    } finally {
      if (!closed && requestGeneration === generation) render();
    }
  }

  async function revealPath(target) {
    const normalized = normalizeClientPath(target) || "/";
    const segments = pathSegments(normalized);
    const dirs = ["/"];
    for (let i = 0; i < segments.length; i += 1) {
      dirs.push(`/${segments.slice(0, i + 1).join("/")}`);
    }
    let lastOk = null;
    for (const dir of dirs) {
      if (closed) return null;
      if (dir === "/") {
        const root = rootNode();
        root.expanded = true;
        const ok = await loadDir("/");
        if (!ok) return null;
        lastOk = "/";
        continue;
      }
      const parent = nodes.get(parentPath(dir));
      if (!parent || parent.type !== "dir") break;
      if (!parent.loaded) {
        const ok = await loadDir(parent.path);
        if (!ok) break;
      }
      const node = nodes.get(dir);
      if (!node || node.type !== "dir") break;
      node.expanded = true;
      const ok = await loadDir(dir);
      if (!ok) break;
      lastOk = dir;
    }
    if (!closed && lastOk) render();
    return lastOk;
  }

  async function toggleDir(path, { setActive = false } = {}) {
    const node = nodes.get(path);
    if (!node || node.type !== "dir") return;
    if (setActive) state.activeDir = path;
    if (node.expanded) {
      node.expanded = false;
      render();
      return;
    }
    node.expanded = true;
    render();
    if (!node.loaded) await loadDir(path);
  }

  async function refreshLoaded() {
    if (isBusy()) return;
    state.refreshing = true;
    state.status = "Atualizando pastas carregadas…";
    showInlineAlert(alertHost, "");
    const prevLoaded = [];
    const prevExpanded = new Map();
    const collect = (path) => {
      const node = nodes.get(path);
      if (!node || node.type !== "dir") return;
      if (path !== "/" && node.loaded) {
        prevLoaded.push(path);
        prevExpanded.set(path, node.expanded);
      }
      for (const childPath of node.children) collect(childPath);
    };
    collect("/");
    const prevSelected = new Set(selected);
    const prevActive = state.activeDir;
    const prevWorkdir = state.workdir;
    generation += 1;
    nodes.clear();
    selected.clear();
    nodes.set("/", createRootNode());
    state.workdir = prevWorkdir;
    state.activeDir = "/";
    render();
    try {
      const ok = await loadDir("/", { force: true, silent: true });
      if (closed) return;
      if (ok) {
        for (const path of prevLoaded) {
          const node = nodes.get(path);
          if (!node || node.type !== "dir") continue;
          node.expanded = Boolean(prevExpanded.get(path));
          await loadDir(path, { force: true, silent: true });
          if (closed) return;
        }
        for (const path of prevSelected) {
          if (nodes.has(path)) selected.add(path);
        }
        const activeNode = nodes.get(prevActive);
        if (activeNode && activeNode.type === "dir") state.activeDir = prevActive;
        state.status = "Lista atualizada.";
      } else {
        state.status = "";
      }
    } finally {
      state.refreshing = false;
      if (!closed) render();
    }
  }

  function setIconBusy(button, busy) {
    if (!button) return;
    if (busy) {
      if (!button.dataset.busyHtml) button.dataset.busyHtml = button.innerHTML;
      button.disabled = true;
      button.classList.add("is-busy");
      button.innerHTML = `<span class="spinner spinner-sm"></span>`;
    } else {
      button.disabled = false;
      button.classList.remove("is-busy");
      if (button.dataset.busyHtml) {
        button.innerHTML = button.dataset.busyHtml;
        delete button.dataset.busyHtml;
      }
    }
  }

  function setActionLoading(button, busy, label = "") {
    if (!button) return;
    if (button.dataset.filesTool) setButtonLoading(button, busy, label);
    else setIconBusy(button, busy);
  }

  async function runArchiveDownload(paths, button) {
    if (!paths.length || isBusy()) return;
    if (paths.length > MAX_SELECTION) {
      showInlineAlert(alertHost, `Selecione no máximo ${MAX_SELECTION} itens por download.`, "warning");
      return;
    }
    state.archiveBusy = true;
    state.status = "Preparando archive…";
    showInlineAlert(alertHost, "");
    setActionLoading(button, true, "Compactando…");
    updateToolbar();
    try {
      const meta = await api.containers.downloadArchive(containerName, paths);
      if (closed) return;
      const summary = `${pluralize(meta.files, "arquivo", "arquivos")} em ${pluralize(meta.entries, "entrada", "entradas")}`;
      toast(`Download de "${meta.filename}" iniciado (${summary}).`, "success");
      const skipped = [];
      if (meta.skippedSymlinks > 0) skipped.push(`${meta.skippedSymlinks} link(s) simbólico(s)`);
      if (meta.skippedOther > 0) skipped.push(`${meta.skippedOther} item(ns) especial(is)`);
      if (meta.skippedUnreadable > 0) skipped.push(`${meta.skippedUnreadable} item(ns) ilegível(is)`);
      if (skipped.length) {
        showInlineAlert(
          alertHost,
          `Alguns itens não foram incluídos no archive: ${skipped.join(", ")}.`,
          "warning",
          "Links simbólicos, arquivos especiais e pastas sem permissão não são incluídos."
        );
      }
    } catch (error) {
      if (error?.name === "AbortError") return;
      showInlineAlert(
        alertHost,
        error?.message || "Não foi possível gerar o archive.",
        "error",
        error?.hint || ""
      );
      toastApiError(error);
    } finally {
      state.archiveBusy = false;
      state.status = "";
      setActionLoading(button, false);
      if (!closed) {
        updateToolbar();
        renderTree();
      }
    }
  }

  async function downloadFileNode(node, button) {
    if (!node || isBusy()) return;
    showInlineAlert(alertHost, "");
    setIconBusy(button, true);
    updateToolbar();
    try {
      await api.containers.downloadFile(containerName, node.path, node.name || "arquivo");
      toast(`Download de "${node.name}" iniciado.`, "success", { duration: 2600 });
    } catch (error) {
      if (error?.name !== "AbortError") {
        showInlineAlert(
          alertHost,
          error?.message || "Não foi possível baixar o arquivo.",
          "error",
          error?.hint || ""
        );
        toastApiError(error);
      }
    } finally {
      setIconBusy(button, false);
      if (!closed) updateToolbar();
    }
  }

  function openPreview(node) {
    let preview = null;
    let editing = false;
    let saving = false;
    let confirmingSave = false;
    let draft = "";
    let editDirty = false;
    const findState = {
      open: false,
      query: "",
      caseSensitive: false,
      index: 0,
      matches: [],
    };
    let findTimer = null;
    let findPending = false;
    const previewModal = openModal({
      title: node.name || "Pré-visualização",
      subtitle: `${containerName} · ${node.path}`,
      iconName: "file-text",
      size: "modal-lg",
      body: `
        <div class="files-preview">
          <div class="files-preview-meta" data-preview-meta>
            <span class="tag-chip mono">${escapeHtml(node.path)}</span>
            <span class="tag-chip">${escapeHtml(formatBytes(node.size))}</span>
          </div>
          <div class="js-preview-alert"></div>
          <div class="files-find hidden" data-preview-find>
            <label class="files-find-input">
              ${icon("search", 13)}
              <input type="search" data-preview-find-input data-modal-escape-local placeholder="Buscar no arquivo…" autocomplete="off" spellcheck="false" aria-label="Buscar no arquivo">
            </label>
            <button type="button" class="files-find-case" data-preview-find-case aria-pressed="false" title="Diferenciar maiúsculas e minúsculas" aria-label="Diferenciar maiúsculas e minúsculas">Aa</button>
            <span class="files-find-count" data-preview-find-count aria-live="polite">0/0</span>
            <button type="button" class="files-find-btn" data-preview-find-prev title="Correspondência anterior" aria-label="Correspondência anterior">${icon("chevron-up", 14)}</button>
            <button type="button" class="files-find-btn" data-preview-find-next title="Próxima correspondência" aria-label="Próxima correspondência">${icon("chevron-down", 14)}</button>
            <button type="button" class="files-find-btn" data-preview-find-close title="Fechar busca" aria-label="Fechar busca">${icon("x", 14)}</button>
          </div>
          <div data-preview-body>
            <div class="loading-block"><span class="spinner"></span> Carregando pré-visualização…</div>
          </div>
        </div>
      `,
      footer: `
        <button type="button" class="btn btn-ghost" data-modal-close>Fechar</button>
        <button type="button" class="btn btn-secondary" data-preview-find-toggle disabled>${icon("search", 14)} Buscar (Ctrl+F)</button>
        <button type="button" class="btn btn-secondary" data-preview-copy disabled>${icon("copy", 14)} Copiar conteúdo</button>
        <button type="button" class="btn btn-secondary" data-preview-edit disabled>${icon("pencil", 14)} Editar</button>
        <button type="button" class="btn btn-secondary hidden" data-preview-cancel-edit>Cancelar edição</button>
        <button type="button" class="btn btn-primary hidden" data-preview-save disabled>${icon("save", 14)} Salvar</button>
        <button type="button" class="btn btn-primary" data-preview-download>${icon("download", 14)} Baixar arquivo</button>
      `,
    });
    const previewBody = previewModal.body.querySelector("[data-preview-body]");
    const previewMeta = previewModal.body.querySelector("[data-preview-meta]");
    const previewAlert = previewModal.body.querySelector(".js-preview-alert");
    const findBar = previewModal.body.querySelector("[data-preview-find]");
    const findInput = previewModal.body.querySelector("[data-preview-find-input]");
    const findCaseBtn = previewModal.body.querySelector("[data-preview-find-case]");
    const findCount = previewModal.body.querySelector("[data-preview-find-count]");
    const findPrevBtn = previewModal.body.querySelector("[data-preview-find-prev]");
    const findNextBtn = previewModal.body.querySelector("[data-preview-find-next]");
    const findCloseBtn = previewModal.body.querySelector("[data-preview-find-close]");
    const copyBtn = previewModal.foot.querySelector("[data-preview-copy]");
    const findToggleBtn = previewModal.foot.querySelector("[data-preview-find-toggle]");
    const editBtn = previewModal.foot.querySelector("[data-preview-edit]");
    const cancelEditBtn = previewModal.foot.querySelector("[data-preview-cancel-edit]");
    const saveBtn = previewModal.foot.querySelector("[data-preview-save]");
    const downloadBtn = previewModal.foot.querySelector("[data-preview-download]");

    function editableReason(data) {
      if (data?.binary) return "Arquivos binários não podem ser editados.";
      if (data?.truncated) return `Arquivo maior que o limite de edição (${formatBytes(MAX_EDIT_BYTES)}).`;
      if (!data?.editable) return "Este arquivo não pode ser editado como texto UTF-8.";
      if (Number(data?.size) > MAX_EDIT_BYTES) return `Arquivo maior que o limite de edição (${formatBytes(MAX_EDIT_BYTES)}).`;
      return "";
    }

    function canSearch() {
      return Boolean(preview && !preview.binary);
    }

    function currentSearchText() {
      if (editing) return draft;
      return preview && !preview.binary ? String(preview.content || "") : "";
    }

    function syncPreviewButtons() {
      editBtn.classList.toggle("hidden", editing);
      copyBtn.classList.toggle("hidden", editing);
      downloadBtn.classList.toggle("hidden", editing);
      cancelEditBtn.classList.toggle("hidden", !editing);
      saveBtn.classList.toggle("hidden", !editing);
      findToggleBtn.disabled = !canSearch();
      editBtn.disabled = saving || confirmingSave || !preview || !preview.editable || Number(preview.size) > MAX_EDIT_BYTES;
      editBtn.title = editBtn.disabled && preview ? editableReason(preview) : "Editar arquivo";
      copyBtn.disabled = saving || editing || confirmingSave || !preview || preview.binary;
      downloadBtn.disabled = saving || confirmingSave;
      cancelEditBtn.disabled = saving || confirmingSave;
      saveBtn.disabled = saving || confirmingSave || !editDirty;
      const dismissLocked = (editing && editDirty) || saving || confirmingSave;
      previewModal.setDismissible(!dismissLocked);
      previewModal.overlay.querySelectorAll("[data-modal-close]").forEach((closeButton) => {
        closeButton.disabled = dismissLocked;
        closeButton.title = editing && editDirty ? "Salve ou cancele a edição para fechar" : "";
      });
    }

    function renderPreviewMeta(data, { isEditing = false } = {}) {
      const chips = [
        `<span class="tag-chip mono">${escapeHtml(data.path || node.path)}</span>`,
        `<span class="tag-chip">${escapeHtml(formatBytes(data.size))}</span>`,
        `<span class="tag-chip">${escapeHtml(formatMtime(data.mtime))}</span>`,
      ];
      const language = detectSyntaxLanguage(data.path || node.name || node.path);
      if (language !== "text" && !data.binary) {
        chips.push(`<span class="badge badge-slate files-lang-badge">${escapeHtml(language)}</span>`);
      }
      if (data.binary) chips.push(`<span class="badge badge-amber">binário</span>`);
      if (data.truncated) chips.push(`<span class="badge badge-blue">prévia limitada</span>`);
      if (isEditing) chips.push(`<span class="badge badge-amber">editando</span>`);
      previewMeta.innerHTML = chips.join("");
    }

    function updateFindUi() {
      findCount.textContent = findState.matches.length
        ? `${findState.index + 1}/${findState.matches.length}`
        : (findState.query ? "0/0" : "0/0");
      findPrevBtn.disabled = !findState.matches.length;
      findNextBtn.disabled = !findState.matches.length;
      findCaseBtn.setAttribute("aria-pressed", findState.caseSensitive ? "true" : "false");
      findCaseBtn.classList.toggle("is-active", findState.caseSensitive);
      findBar.classList.toggle("hidden", !findState.open);
      findToggleBtn.classList.toggle("is-active", findState.open);
    }

    function recomputeFind({ keepIndex = false } = {}) {
      findState.matches = findState.query
        ? findTextMatches(currentSearchText(), findState.query, { caseSensitive: findState.caseSensitive })
        : [];
      if (!keepIndex) findState.index = 0;
      if (findState.matches.length && findState.index >= findState.matches.length) findState.index = 0;
      if (!findState.matches.length) findState.index = 0;
      updateFindUi();
    }

    function cancelFindTimer() {
      if (findTimer !== null) {
        clearTimeout(findTimer);
        findTimer = null;
      }
      findPending = false;
    }

    function scheduleFind() {
      if (findTimer !== null) clearTimeout(findTimer);
      findPending = true;
      findTimer = setTimeout(() => {
        findTimer = null;
        findPending = false;
        if (previewModal.closed) return;
        recomputeFind();
        applyFindView();
      }, FIND_DEBOUNCE_MS);
    }

    function flushPendingFind() {
      if (!findPending) return false;
      if (findTimer !== null) {
        clearTimeout(findTimer);
        findTimer = null;
      }
      findPending = false;
      findState.query = findInput.value;
      recomputeFind();
      return true;
    }

    function scrollMatchIntoView(container, mark) {
      if (!container || !mark) return;
      const cRect = container.getBoundingClientRect();
      const mRect = mark.getBoundingClientRect();
      container.scrollTop += (mRect.top - cRect.top) - container.clientHeight / 2 + mRect.height / 2;
      container.scrollLeft += (mRect.left - cRect.left) - container.clientWidth / 2 + mRect.width / 2;
    }

    function applyFindInEditor({ select = true } = {}) {
      if (!editing) return;
      const textarea = previewBody.querySelector("[data-preview-editor]");
      const highlight = previewBody.querySelector(".files-edit-highlight");
      if (textarea && highlight) {
        renderHighlightedElement(highlight, draft, detectSyntaxLanguage(node.name || node.path), {
          query: findState.query,
          caseSensitive: findState.caseSensitive,
          activeMatch: findState.index,
        });
        highlight.scrollTop = textarea.scrollTop;
        highlight.scrollLeft = textarea.scrollLeft;
      }
      const active = findState.matches[findState.index];
      if (textarea && active) {
        textarea.setSelectionRange(active.start, active.end);
        if (select) {
          const lineHeight = parseFloat(getComputedStyle(textarea).lineHeight) || 18;
          const before = draft.slice(0, active.start);
          const lineIndex = before.split("\n").length - 1;
          const targetTop = Math.max(0, lineIndex * lineHeight - textarea.clientHeight / 2 + lineHeight);
          textarea.scrollTop = targetTop;
        }
        const gutter = previewBody.querySelector(".files-edit-gutter");
        if (gutter) gutter.scrollTop = textarea.scrollTop;
        if (highlight) {
          const mark = highlight.querySelector(".files-search-hit.is-active");
          scrollMatchIntoView(textarea, mark);
          highlight.scrollTop = textarea.scrollTop;
          highlight.scrollLeft = textarea.scrollLeft;
        }
      }
    }

    function applyFindInPreview() {
      if (!preview || editing || preview.binary) return;
      renderPreviewView(preview);
      const active = previewBody.querySelector(".files-search-hit.is-active");
      const scrollHost = previewBody.querySelector(".files-preview-pre");
      if (active && scrollHost) requestAnimationFrame(() => scrollMatchIntoView(scrollHost, active));
    }

    function applyFindView(options = {}) {
      if (editing) applyFindInEditor(options);
      else applyFindInPreview();
    }

    function openFind() {
      if (!canSearch()) return;
      findState.open = true;
      updateFindUi();
      if (findState.query) recomputeFind({ keepIndex: true });
      setTimeout(() => {
        if (previewModal.closed) return;
        findInput.focus();
        findInput.select();
      }, 0);
    }

    function closeFind() {
      cancelFindTimer();
      findState.open = false;
      findState.query = "";
      findState.matches = [];
      findState.index = 0;
      findInput.value = "";
      updateFindUi();
      applyFindView({ select: false });
    }

    function stepFind(delta) {
      const flushed = flushPendingFind();
      if (flushed && !findState.matches.length) {
        applyFindView({ select: false });
        return;
      }
      if (!findState.matches.length) return;
      const total = findState.matches.length;
      if (flushed) findState.index = delta > 0 ? 0 : total - 1;
      else findState.index = (findState.index + delta + total) % total;
      updateFindUi();
      applyFindView();
    }

    function renderTextView(data) {
      const content = typeof data.content === "string" ? data.content : "";
      const language = detectSyntaxLanguage(data.path || node.name || node.path);
      const wrap = document.createElement("div");
      wrap.className = "files-preview-content";
      if (data.message) {
        const alertEl = document.createElement("div");
        alertEl.className = "alert alert-info";
        alertEl.innerHTML = `${icon("info", 17)}<div class="alert-body"><div></div></div>`;
        const textEl = alertEl.querySelector(".alert-body > div");
        if (textEl) textEl.textContent = data.message;
        wrap.appendChild(alertEl);
      }
      const hasSearchMarks = Boolean(findState.query);
      if (language === "text" && !hasSearchMarks) {
        const shell = document.createElement("div");
        shell.className = "files-code-shell";
        const gutter = document.createElement("pre");
        gutter.className = "files-line-numbers files-code-gutter";
        gutter.setAttribute("aria-hidden", "true");
        gutter.textContent = buildLineNumbersText(content);
        const pre = document.createElement("pre");
        pre.className = "files-preview-pre files-preview-plain";
        pre.tabIndex = 0;
        pre.setAttribute("aria-label", `Conteúdo de ${node.name}`);
        if (data.content) {
          pre.textContent = data.content;
        } else {
          pre.textContent = "(arquivo vazio)";
          pre.classList.add("files-preview-empty");
        }
        pre.addEventListener("scroll", () => {
          gutter.scrollTop = pre.scrollTop;
          gutter.scrollLeft = pre.scrollLeft;
        });
        shell.append(gutter, pre);
        wrap.appendChild(shell);
        previewBody.replaceChildren(wrap);
        return;
      }
      const shell = document.createElement("div");
      shell.className = "files-code-shell";
      const gutter = document.createElement("pre");
      gutter.className = "files-line-numbers files-code-gutter";
      gutter.setAttribute("aria-hidden", "true");
      gutter.textContent = buildLineNumbersText(content || "");
      const pre = document.createElement("pre");
      pre.className = "files-preview-pre files-code-highlight";
      pre.tabIndex = 0;
      pre.setAttribute("aria-label", `Conteúdo de ${node.name}`);
      renderHighlightedElement(pre, content, language, {
        query: findState.query,
        caseSensitive: findState.caseSensitive,
        activeMatch: findState.index,
      });
      pre.addEventListener("scroll", () => {
        gutter.scrollTop = pre.scrollTop;
        gutter.scrollLeft = pre.scrollLeft;
      });
      shell.append(gutter, pre);
      wrap.appendChild(shell);
      previewBody.replaceChildren(wrap);
    }

    function renderPreviewView(data) {
      preview = data;
      previewAlert.replaceChildren();
      renderPreviewMeta(data);
      findToggleBtn.disabled = !canSearch();
      if (data.binary) {
        previewBody.innerHTML = `
          <div class="alert alert-warning">
            ${icon("alert-triangle", 17)}
            <div class="alert-body">
              <strong>Arquivo binário</strong>
              <div>${escapeHtml(data.message || "O arquivo parece ser binário e não pode ser exibido como texto.")}</div>
              <div class="hint mt-8">Use o botão "Baixar arquivo" para obter o conteúdo completo.</div>
            </div>
          </div>
        `;
      } else {
        renderTextView(data);
      }
      if (findState.open) recomputeFind({ keepIndex: true });
      syncPreviewButtons();
    }

    function makeDiffNode(original, next) {
      const diff = buildLineDiff(original, next);
      const wrap = document.createElement("div");
      wrap.className = "files-diff";
      const summary = document.createElement("div");
      summary.className = "files-diff-summary";
      summary.textContent = `${pluralize(diff.added, "linha adicionada", "linhas adicionadas")} · ${pluralize(diff.removed, "linha removida", "linhas removidas")}`;
      const list = document.createElement("div");
      list.className = "files-diff-list";
      list.setAttribute("role", "list");
      for (const entry of diff.lines) {
        const row = document.createElement("div");
        row.className = `files-diff-line ${entry.type === "add" ? "is-add" : entry.type === "remove" ? "is-remove" : "is-same"}`;
        row.setAttribute("role", "listitem");
        const oldNum = document.createElement("span");
        oldNum.className = "files-diff-num";
        oldNum.textContent = entry.oldNumber ? String(entry.oldNumber) : "";
        const newNum = document.createElement("span");
        newNum.className = "files-diff-num";
        newNum.textContent = entry.newNumber ? String(entry.newNumber) : "";
        const sign = document.createElement("span");
        sign.className = "files-diff-sign";
        sign.textContent = entry.type === "add" ? "+" : entry.type === "remove" ? "-" : " ";
        const text = document.createElement("span");
        text.className = "files-diff-text";
        text.textContent = entry.text || " ";
        row.append(oldNum, newNum, sign, text);
        list.appendChild(row);
      }
      wrap.append(summary, list);
      if (diff.truncated) {
        const warning = document.createElement("div");
        warning.className = "files-diff-warning";
        warning.textContent = diff.approximate
          ? `Diff aproximado e limitado a ${diff.lines.length} de ${diff.totalLines} linhas. Salvar aplicará todas as alterações.`
          : `Exibindo ${diff.lines.length} de ${diff.totalLines} linhas do diff (trecho limitado). Salvar aplicará todas as alterações.`;
        wrap.appendChild(warning);
      }
      return { node: wrap, diff };
    }

    function renderEditor() {
      previewAlert.replaceChildren();
      renderPreviewMeta(preview || { path: node.path, size: node.size, mtime: node.mtime }, { isEditing: true });
      const wrap = document.createElement("div");
      wrap.className = "files-editor";
      const infoAlert = document.createElement("div");
      infoAlert.className = "alert alert-info";
      infoAlert.innerHTML = `${icon("info", 17)}<div class="alert-body"><div></div></div>`;
      const infoText = infoAlert.querySelector(".alert-body > div");
      if (infoText) {
        infoText.textContent = `As alterações são gravadas diretamente no container (limite de ${formatBytes(MAX_EDIT_BYTES)}). Use Ctrl+S para salvar.`;
      }
      const language = detectSyntaxLanguage(node.name || node.path);
      const hasHighlight = language !== "text";
      const shell = document.createElement("div");
      shell.className = "files-edit-shell";
      const gutter = document.createElement("pre");
      gutter.className = "files-line-numbers files-edit-gutter";
      gutter.setAttribute("aria-hidden", "true");
      gutter.textContent = buildLineNumbersText(draft);
      const stage = document.createElement("div");
      stage.className = "files-edit-stage";
      const highlight = hasHighlight ? document.createElement("pre") : null;
      if (highlight) {
        highlight.className = "files-edit-highlight files-code-highlight";
        highlight.setAttribute("aria-hidden", "true");
      }
      if (findState.open) recomputeFind({ keepIndex: true });
      if (highlight) {
        renderHighlightedElement(highlight, draft, language, {
          query: findState.query,
          caseSensitive: findState.caseSensitive,
          activeMatch: findState.index,
        });
      }
      const textarea = document.createElement("textarea");
      textarea.className = `textarea mono files-edit-area${hasHighlight ? " has-highlight" : ""}`;
      textarea.setAttribute("data-preview-editor", "");
      textarea.setAttribute("aria-label", `Editar conteúdo de ${node.name || node.path}`);
      textarea.setAttribute("wrap", "off");
      textarea.spellcheck = false;
      textarea.value = draft;
      const foot = document.createElement("div");
      foot.className = "files-edit-foot";
      const info = document.createElement("span");
      info.className = "hint";
      const updateInfo = () => {
        const bytes = new TextEncoder().encode(draft).length;
        info.textContent = `${pluralize(draft.split("\n").length, "linha", "linhas")} · ${formatBytes(bytes)} de ${formatBytes(MAX_EDIT_BYTES)}`;
        if (bytes > MAX_EDIT_BYTES) info.textContent += " · limite excedido";
      };
      const syncEditorScroll = () => {
        gutter.scrollTop = textarea.scrollTop;
        if (highlight) {
          highlight.scrollTop = textarea.scrollTop;
          highlight.scrollLeft = textarea.scrollLeft;
        }
      };
      updateInfo();
      textarea.addEventListener("input", () => {
        draft = textarea.value;
        editDirty = draft !== (preview?.content || "");
        gutter.textContent = buildLineNumbersText(draft);
        if (findState.open || findState.query) recomputeFind({ keepIndex: true });
        if (highlight) {
          renderHighlightedElement(highlight, draft, language, {
            query: findState.query,
            caseSensitive: findState.caseSensitive,
            activeMatch: findState.index,
          });
        }
        updateInfo();
        syncPreviewButtons();
        syncEditorScroll();
      });
      textarea.addEventListener("scroll", syncEditorScroll);
      textarea.addEventListener("keydown", (event) => {
        if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === "s") {
          event.preventDefault();
          if (event.repeat) return;
          if (!saving && !confirmingSave && editDirty) saveFile();
        }
      });
      foot.appendChild(info);
      if (hasHighlight) stage.append(highlight, textarea);
      else stage.appendChild(textarea);
      shell.append(gutter, stage);
      wrap.append(infoAlert, shell, foot);
      previewBody.replaceChildren(wrap);
      if (findState.query) applyFindInEditor({ select: false });
      syncPreviewButtons();
      setTimeout(() => {
        if (!previewModal.closed) textarea.focus();
      }, 0);
    }

    function startEditing() {
      if (saving || confirmingSave || !preview?.editable || Number(preview.size) > MAX_EDIT_BYTES) return;
      editing = true;
      draft = preview.content || "";
      editDirty = false;
      renderEditor();
    }

    function stopEditing() {
      editing = false;
      editDirty = false;
      draft = "";
      if (preview) renderPreviewView(preview);
    }

    async function cancelEditing() {
      if (saving || confirmingSave) return;
      if (editDirty) {
        const discard = await confirmDialog({
          title: "Descartar alterações?",
          subtitle: node.path,
          messageHtml: "As alterações não salvas serão perdidas.",
          confirmText: "Descartar",
          tone: "danger",
          iconName: "alert-triangle",
        });
        if (!discard || previewModal.closed) return;
      }
      stopEditing();
    }

    async function saveFile() {
      if (saving || confirmingSave || !editing || !preview) return;
      const original = preview.content || "";
      if (!editDirty || draft === original) {
        editDirty = false;
        syncPreviewButtons();
        return;
      }
      const bytes = new TextEncoder().encode(draft).length;
      if (draft.includes("\u0000")) {
        showInlineAlert(previewAlert, "O conteúdo contém caractere nulo e não pode ser salvo.", "error");
        return;
      }
      if (bytes > MAX_EDIT_BYTES) {
        showInlineAlert(
          previewAlert,
          `Arquivo grande demais para salvar (limite de ${formatBytes(MAX_EDIT_BYTES)}).`,
          "error",
          "Reduza o conteúdo ou use o terminal do container."
        );
        return;
      }
      const diffInfo = makeDiffNode(original, draft);
      if (!diffInfo.diff.added && !diffInfo.diff.removed) {
        editDirty = false;
        syncPreviewButtons();
        return;
      }
      confirmingSave = true;
      syncPreviewButtons();
      let confirmed = false;
      try {
        confirmed = await confirmDialog({
          title: "Salvar alterações?",
          subtitle: node.path,
          message: diffInfo.node,
          confirmText: "Salvar alterações",
          tone: "primary",
          iconName: "save",
        });
      } finally {
        confirmingSave = false;
      }
      if (previewModal.closed) return;
      if (!confirmed) {
        syncPreviewButtons();
        return;
      }
      if (saving) return;
      saving = true;
      showInlineAlert(previewAlert, "");
      setButtonLoading(saveBtn, true, "Salvando…");
      const textarea = previewBody.querySelector("[data-preview-editor]");
      if (textarea) textarea.disabled = true;
      syncPreviewButtons();
      try {
        const result = await api.containers.saveFile(containerName, node.path, draft);
        if (previewModal.closed) return;
        const savedSize = Number(result?.size ?? bytes);
        const savedMtime = Number(result?.mtime ?? preview.mtime ?? 0);
        preview = {
          ...preview,
          content: draft,
          size: savedSize,
          mtime: savedMtime,
          truncated: false,
          binary: false,
          editable: savedSize <= MAX_EDIT_BYTES,
          message: "",
        };
        node.size = savedSize;
        node.mtime = savedMtime;
        editing = false;
        editDirty = false;
        draft = "";
        renderPreviewView(preview);
        if (!closed) render();
        toast(result?.message || `Arquivo "${node.name}" salvo.`, "success");
      } catch (error) {
        if (previewModal.closed) return;
        showInlineAlert(
          previewAlert,
          error?.message || "Não foi possível salvar o arquivo.",
          "error",
          error?.hint || ""
        );
        toastApiError(error);
        const freshTextarea = previewBody.querySelector("[data-preview-editor]");
        if (freshTextarea) freshTextarea.disabled = false;
      } finally {
        saving = false;
        if (!previewModal.closed) {
          setButtonLoading(saveBtn, false);
          syncPreviewButtons();
        }
      }
    }

    async function loadPreview() {
      previewBody.innerHTML = `<div class="loading-block"><span class="spinner"></span> Carregando pré-visualização…</div>`;
      previewAlert.replaceChildren();
      preview = null;
      editBtn.disabled = true;
      copyBtn.disabled = true;
      findToggleBtn.disabled = true;
      syncPreviewButtons();
      try {
        const data = await api.containers.previewFile(containerName, node.path);
        if (previewModal.closed) return;
        renderPreviewView(data);
      } catch (error) {
        if (previewModal.closed) return;
        renderPreviewMeta({
          path: node.path,
          size: node.size,
          mtime: node.mtime,
          binary: false,
          truncated: false,
        });
        copyBtn.disabled = true;
        editBtn.disabled = true;
        findToggleBtn.disabled = true;
        previewBody.innerHTML = `
          <div class="alert alert-error">
            ${icon("x-circle", 17)}
            <div class="alert-body">
              <strong>Não foi possível pré-visualizar o arquivo</strong>
              <div class="mt-8">${escapeHtml(error?.message || "Falha desconhecida.")}</div>
              ${error?.hint ? `<div class="hint mt-8">${escapeHtml(error.hint)}</div>` : ""}
            </div>
          </div>
        `;
      }
    }

    findInput.addEventListener("input", () => {
      findState.query = findInput.value;
      if (!findState.query) {
        cancelFindTimer();
        recomputeFind();
        applyFindView();
        return;
      }
      scheduleFind();
    });
    findInput.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        stepFind(event.shiftKey ? -1 : 1);
      } else if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        closeFind();
      }
    });
    findCaseBtn.addEventListener("click", () => {
      cancelFindTimer();
      findState.caseSensitive = !findState.caseSensitive;
      findState.query = findInput.value;
      recomputeFind();
      updateFindUi();
      applyFindView();
    });
    findPrevBtn.addEventListener("click", () => stepFind(-1));
    findNextBtn.addEventListener("click", () => stepFind(1));
    findCloseBtn.addEventListener("click", () => closeFind());
    findToggleBtn.addEventListener("click", () => {
      if (findState.open) closeFind();
      else openFind();
    });

    previewModal.overlay.addEventListener("keydown", (event) => {
      if (previewModal.closed) return;
      const key = String(event.key || "").toLowerCase();
      if ((event.ctrlKey || event.metaKey) && !event.altKey && key === "f") {
        event.preventDefault();
        openFind();
        return;
      }
      if ((event.ctrlKey || event.metaKey) && !event.altKey && key === "s") {
        if (!editing) return;
        event.preventDefault();
        if (event.repeat) return;
        if (!saving && !confirmingSave && editDirty) saveFile();
        return;
      }
      if (event.key === "F3") {
        event.preventDefault();
        stepFind(event.shiftKey ? -1 : 1);
      }
    });

    copyBtn.addEventListener("click", () => {
      if (preview && !preview.binary) copyWithToast(preview.content || "", "Conteúdo copiado.");
    });
    editBtn.addEventListener("click", () => startEditing());
    cancelEditBtn.addEventListener("click", () => { cancelEditing(); });
    saveBtn.addEventListener("click", () => { saveFile(); });
    downloadBtn.addEventListener("click", async () => {
      setButtonLoading(downloadBtn, true, "Baixando…");
      try {
        await api.containers.downloadFile(containerName, node.path, node.name || "arquivo");
        toast(`Download de "${node.name}" iniciado.`, "success", { duration: 2600 });
      } catch (error) {
        if (error?.name !== "AbortError") toastApiError(error);
      } finally {
        if (!previewModal.closed) setButtonLoading(downloadBtn, false);
      }
    });
    updateFindUi();
    loadPreview();
  }

  function updateUploadPanel({ name = "", loaded = 0, total = 0, percent = 0 } = {}) {
    if (uploadNameEl) uploadNameEl.textContent = name || "Enviando…";
    if (uploadPercentEl) uploadPercentEl.textContent = `${percent}%`;
    if (uploadBytesEl) {
      uploadBytesEl.textContent = total > 0
        ? `${formatBytes(loaded)} de ${formatBytes(total)}`
        : `${formatBytes(loaded)}`;
    }
    if (uploadProgressEl) uploadProgressEl.setAttribute("aria-valuenow", String(percent));
    if (uploadBarEl) uploadBarEl.style.width = `${Math.min(100, Math.max(0, percent))}%`;
  }

  function resetUploadPanel(name = "") {
    updateUploadPanel({ name, loaded: 0, total: 0, percent: 0 });
    if (uploadCancelBtn) uploadCancelBtn.disabled = false;
  }

  function hideUploadPanel() {
    if (uploadPanel) uploadPanel.classList.add("hidden");
    resetUploadPanel();
  }

  async function uploadFileCompat(dest, file, { overwrite, signal, onProgress }) {
    if (typeof api.containers.uploadFileWithProgress === "function") {
      return api.containers.uploadFileWithProgress(containerName, dest, file.name, file, {
        overwrite,
        signal,
        onProgress,
      });
    }
    return api.containers.uploadFile(containerName, dest, file.name, file, { overwrite });
  }

  function describeMutationError(error, fallback) {
    if (error?.status === 409) {
      return {
        message: error?.message || "Já existe um item com esse nome no destino.",
        hint: error?.hint || "Escolha outro destino ou renomeie o item antes de tentar novamente.",
      };
    }
    return {
      message: error?.message || fallback,
      hint: error?.hint || "",
    };
  }

  async function handleFilesPicked(files) {
    if (!files.length || state.uploadBusy) return;
    if (files.length > MAX_SELECTION) {
      showInlineAlert(alertHost, `Selecione no máximo ${MAX_SELECTION} arquivos por envio.`, "warning");
      return;
    }
    const dest = state.activeDir;
    const controller = new AbortController();
    uploadController = controller;
    state.uploadBusy = true;
    state.status = `Enviando ${pluralize(files.length, "arquivo", "arquivos")} para ${dest}…`;
    showInlineAlert(alertHost, "");
    if (uploadPanel) uploadPanel.classList.remove("hidden");
    resetUploadPanel(files[0]?.name || "");
    setButtonLoading(uploadBtn, true, "Enviando…");
    updateToolbar();
    let sent = 0;
    let canceled = false;
    const failures = [];
    const onProgress = (file) => ({ loaded, total, percent }) => {
      if (closed) return;
      updateUploadPanel({
        name: file.name,
        loaded,
        total: total || file.size || 0,
        percent,
      });
    };
    try {
      for (let i = 0; i < files.length; i += 1) {
        if (closed) break;
        if (controller.signal.aborted) {
          canceled = true;
          break;
        }
        const file = files[i];
        state.status = `Enviando ${i + 1} de ${files.length}: ${file.name}`;
        updateUploadPanel({ name: file.name, loaded: 0, total: file.size, percent: 0 });
        updateToolbar();
        if (file.size > MAX_UPLOAD_BYTES) {
          failures.push({
            name: file.name,
            message: `Arquivo grande demais (limite de ${formatBytes(MAX_UPLOAD_BYTES)}).`,
            hint: "Escolha um arquivo menor.",
          });
          continue;
        }
        try {
          let result = null;
          try {
            result = await uploadFileCompat(dest, file, {
              overwrite: false,
              signal: controller.signal,
              onProgress: onProgress(file),
            });
          } catch (error) {
            if (error?.name === "AbortError" || controller.signal.aborted) throw error;
            if (error?.status === 409 && /Já existe um arquivo/i.test(error?.message || "")) {
              const confirmed = await confirmDialog({
                title: "Substituir arquivo?",
                subtitle: `${containerName} · ${dest}`,
                messageHtml: `Já existe um arquivo chamado <strong>${escapeHtml(file.name)}</strong> em <code>${escapeHtml(dest)}</code>. Deseja substituí-lo?`,
                confirmText: "Substituir",
                tone: "danger",
                iconName: "upload",
              });
              if (closed) break;
              if (controller.signal.aborted) {
                canceled = true;
                break;
              }
              if (!confirmed) {
                failures.push({
                  name: file.name,
                  message: "Envio cancelado: o arquivo já existe.",
                  hint: "",
                  canceled: true,
                });
                continue;
              }
              result = await uploadFileCompat(dest, file, {
                overwrite: true,
                signal: controller.signal,
                onProgress: onProgress(file),
              });
            } else {
              throw error;
            }
          }
          sent += 1;
          updateUploadPanel({
            name: file.name,
            loaded: file.size,
            total: file.size,
            percent: 100,
          });
          if (result?.overwritten) {
            toast(`Arquivo "${file.name}" substituído em ${dest}.`, "success", { duration: 3200 });
          }
        } catch (error) {
          if (error?.name === "AbortError" || controller.signal.aborted) {
            canceled = true;
            break;
          }
          failures.push({
            name: file.name,
            message: error?.message || "Falha ao enviar o arquivo.",
            hint: error?.hint || "",
          });
        }
      }
      if (!closed && sent > 0) {
        const node = nodes.get(dest);
        if (node && node.type === "dir") {
          node.expanded = true;
          await loadDir(dest, { force: true, silent: true });
        }
      }
      if (!closed) {
        if (canceled && sent === 0 && !failures.length) {
          state.status = "Envio cancelado.";
          toast("Envio cancelado.", "info", { duration: 2600 });
        } else if (sent > 0 && !failures.length) {
          toast(`${pluralize(sent, "arquivo enviado", "arquivos enviados")} para ${dest}.`, "success");
        } else if (sent > 0) {
          toast(`${pluralize(sent, "arquivo enviado", "arquivos enviados")}; ${pluralize(failures.length, "falha", "falhas")}.`, "warning");
        }
        if (failures.length) {
          const first = failures[0];
          const extra = failures.length > 1 ? ` (+${failures.length - 1} outro(s))` : "";
          showInlineAlert(alertHost, `${first.name}: ${first.message}${extra}`, first.canceled ? "warning" : "error", first.hint || "");
          if (!first.canceled) toastApiError({ message: first.message, hint: first.hint || "" });
        }
      }
    } finally {
      state.uploadBusy = false;
      uploadController = null;
      state.status = "";
      if (!closed) {
        hideUploadPanel();
        setButtonLoading(uploadBtn, false);
        updateToolbar();
        render();
      }
    }
  }

  function openMutationForm({
    title,
    subtitle,
    iconName = "pencil",
    intro = "",
    fieldsHtml,
    submitLabel,
    submitIcon = "check",
    conflictHint = "Escolha outro nome ou destino e tente novamente.",
    fallbackError = "A operação falhou.",
    focusSelector = "input, textarea",
    validateAndBuild,
    request,
    onSuccess,
  }) {
    const formId = `files-form-${++formSeq}`;
    const formModal = openModal({
      title,
      subtitle,
      iconName,
      body: `
        <form class="files-form" id="${formId}" novalidate>
          ${intro ? `<p class="files-form-intro">${escapeHtml(intro)}</p>` : ""}
          ${fieldsHtml}
          <div class="js-form-alert"></div>
        </form>
      `,
      footer: `
        <button type="button" class="btn btn-ghost" data-modal-close>Cancelar</button>
        <button type="submit" form="${formId}" class="btn btn-primary" data-files-form-submit>${icon(submitIcon, 14)} ${escapeHtml(submitLabel)}</button>
      `,
    });
    const form = formModal.body.querySelector("form");
    const alertBox = formModal.body.querySelector(".js-form-alert");
    const submitBtn = formModal.foot.querySelector("[data-files-form-submit]");
    const closeButtons = Array.from(formModal.overlay.querySelectorAll("[data-modal-close]"));
    let busy = false;
    setTimeout(() => {
      if (formModal.closed) return;
      const field = form.querySelector(focusSelector);
      if (field) {
        try {
          field.focus();
          if (typeof field.select === "function") field.select();
        } catch { /* ignore */ }
      }
    }, 0);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (busy || formModal.closed) return;
      showInlineAlert(alertBox, "");
      const built = validateAndBuild(form);
      if (built?.error) {
        showInlineAlert(alertBox, built.error, "error", built.hint || "");
        if (built.focus) {
          const field = form.querySelector(built.focus);
          if (field) field.focus();
        }
        return;
      }
      busy = true;
      formModal.setDismissible(false);
      closeButtons.forEach((closeButton) => { closeButton.disabled = true; });
      setButtonLoading(submitBtn, true, "Salvando…");
      try {
        const result = await request(built.payload, built);
        if (formModal.closed) return;
        formModal.close();
        await onSuccess(result, built);
      } catch (error) {
        if (formModal.closed) return;
        if (error?.name === "AbortError") return;
        const conflict = error?.status === 409;
        const message = conflict
          ? (error?.message || "Já existe um item com esse nome no destino.")
          : (error?.message || fallbackError);
        const hint = conflict ? (error?.hint || conflictHint) : (error?.hint || "");
        showInlineAlert(alertBox, message, "error", hint);
        if (!conflict) toastApiError(error);
      } finally {
        busy = false;
        if (!formModal.closed) {
          formModal.setDismissible(true);
          closeButtons.forEach((closeButton) => { closeButton.disabled = false; });
          setButtonLoading(submitBtn, false);
        }
      }
    });
    return formModal;
  }

  async function revealAndSelect(targetPath, { select = true } = {}) {
    const normalized = normalizeClientPath(targetPath);
    if (!normalized) return;
    if (normalized === "/") {
      rootNode().expanded = true;
      await loadDir("/", { force: true, silent: true });
      if (!closed) render();
      return;
    }
    const parent = parentPath(normalized) || "/";
    const reached = await revealPath(parent);
    if (reached === null) {
      if (!closed) render();
      return;
    }
    await loadDir(parent, { force: true, silent: true });
    if (closed) return;
    if (select && nodes.has(normalized)) {
      selected.clear();
      selected.add(normalized);
    }
    render();
  }

  function openCreateModal(type) {
    if (isBusy()) return;
    const isDir = type === "dir";
    const destination = state.activeDir || "/";
    const fieldId = `files-create-${++formSeq}`;
    const fieldsHtml = `
      <label class="files-form-field" for="${fieldId}-name">
        <span class="files-form-label">Nome ${isDir ? "da pasta" : "do arquivo"}</span>
        <input class="files-form-input" id="${fieldId}-name" name="name" type="text" autocomplete="off" spellcheck="false" autofocus placeholder="${isDir ? "ex.: logs" : "ex.: config.json"}">
        <span class="files-form-hint">Não use barras (/), "." ou "..". Limite de ${MAX_NAME_BYTES} bytes.</span>
      </label>
      ${isDir ? "" : `
        <label class="files-form-field" for="${fieldId}-content">
          <span class="files-form-label">Conteúdo inicial (opcional)</span>
          <textarea class="textarea mono files-form-textarea" id="${fieldId}-content" name="content" rows="8" spellcheck="false" wrap="off" placeholder="Conteúdo inicial do arquivo…"></textarea>
          <span class="files-form-hint">Limite de ${formatBytes(MAX_EDIT_BYTES)} para criação de texto UTF-8.</span>
        </label>
      `}
      <div class="files-form-destination"><span>Destino:</span> <code>${escapeHtml(destination)}</code></div>
    `;
    openMutationForm({
      title: isDir ? "Nova pasta" : "Novo arquivo",
      subtitle: `${containerName} · ${destination}`,
      iconName: isDir ? "folder" : "file-text",
      fieldsHtml,
      submitLabel: isDir ? "Criar pasta" : "Criar arquivo",
      submitIcon: isDir ? "folder" : "plus",
      conflictHint: "Escolha outro nome ou outra pasta de destino.",
      fallbackError: "Não foi possível criar o item.",
      focusSelector: '[name="name"]',
      validateAndBuild: (form) => {
        const name = String(form.elements.name?.value || "");
        const nameError = validateEntryName(name);
        if (nameError) return { error: nameError, focus: '[name="name"]' };
        const content = isDir ? "" : String(form.elements.content?.value || "");
        if (!isDir) {
          if (content.includes("\u0000")) {
            return { error: "O conteúdo contém caractere nulo e não pode ser salvo.", focus: '[name="content"]' };
          }
          const bytes = new TextEncoder().encode(content).length;
          if (bytes > MAX_EDIT_BYTES) {
            return {
              error: `Conteúdo inicial grande demais (limite de ${formatBytes(MAX_EDIT_BYTES)}).`,
              focus: '[name="content"]',
            };
          }
        }
        const entryPath = destination === "/" ? `/${name}` : `${destination}/${name}`;
        return {
          payload: isDir
            ? { path: entryPath, type: "dir", content: "" }
            : { path: entryPath, type: "file", content },
        };
      },
      request: (payload) => api.containers.createEntry(containerName, payload),
      onSuccess: async (result, built) => {
        const entryPath = result?.path || built.payload.path;
        toast(result?.message || `${isDir ? "Pasta" : "Arquivo"} criado.`, "success");
        await revealAndSelect(entryPath, { select: true });
      },
    });
  }

  function openRenameModal(targetPath) {
    if (isBusy()) return;
    const node = nodes.get(targetPath);
    if (!node || !targetPath || targetPath === "/") {
      showInlineAlert(alertHost, "A raiz '/' do container não pode ser renomeada.", "warning");
      return;
    }
    const currentName = node.name || targetPath.split("/").pop() || "";
    const fieldId = `files-rename-${++formSeq}`;
    const fieldsHtml = `
      <label class="files-form-field" for="${fieldId}-name">
        <span class="files-form-label">Novo nome</span>
        <input class="files-form-input" id="${fieldId}-name" name="name" type="text" autocomplete="off" spellcheck="false" autofocus value="${escapeHtml(currentName)}">
        <span class="files-form-hint">Não use barras (/), "." ou "..". Limite de ${MAX_NAME_BYTES} bytes.</span>
      </label>
      <div class="files-form-destination"><span>Caminho atual:</span> <code>${escapeHtml(targetPath)}</code></div>
    `;
    openMutationForm({
      title: "Renomear item",
      subtitle: `${containerName} · ${targetPath}`,
      iconName: "pencil",
      fieldsHtml,
      submitLabel: "Renomear",
      submitIcon: "pencil",
      conflictHint: "Já existe um item com esse nome na pasta. Escolha outro nome.",
      fallbackError: "Não foi possível renomear o item.",
      focusSelector: '[name="name"]',
      validateAndBuild: (form) => {
        const newName = String(form.elements.name?.value || "");
        const nameError = validateEntryName(newName);
        if (nameError) return { error: nameError, focus: '[name="name"]' };
        if (newName === currentName) {
          return { error: "O novo nome deve ser diferente do nome atual.", focus: '[name="name"]' };
        }
        return { payload: { path: targetPath, new_name: newName } };
      },
      request: (payload) => api.containers.renameEntry(containerName, payload),
      onSuccess: async (result) => {
        const parent = parentPath(targetPath) || "/";
        const newPath = result?.new_path || result?.path || (parent === "/" ? `/${result?.name || ""}` : `${parent}/${result?.name || ""}`);
        if (state.activeDir === targetPath || state.activeDir.startsWith(`${targetPath}/`)) {
          state.activeDir = state.activeDir === targetPath
            ? newPath
            : `${newPath}${state.activeDir.slice(targetPath.length)}`;
        }
        toast(result?.message || `Item renomeado para "${newPath.split("/").pop()}".`, "success");
        await revealAndSelect(newPath, { select: true });
      },
    });
  }

  async function finishMoveSuccess(paths, destination, result) {
    selected.clear();
    const parents = new Set(paths.map((itemPath) => parentPath(itemPath)).filter(Boolean));
    state.activeDir = destination;
    for (const parent of parents) {
      if (nodes.get(parent)?.type === "dir") {
        await loadDir(parent, { force: true, silent: true });
        if (closed) return;
      }
    }
    const reached = await revealPath(destination);
    if (closed) return;
    if (!reached) state.activeDir = "/";
    const destNode = nodes.get(destination);
    if (destNode && destNode.type === "dir") {
      destNode.expanded = true;
      await loadDir(destination, { force: true, silent: true });
    }
    if (closed) return;
    if (!nodes.has(state.activeDir) || nodes.get(state.activeDir)?.type !== "dir") {
      state.activeDir = "/";
    }
    render();
    toast(
      result?.message || `${pluralize(paths.length, "item movido", "itens movidos")} para ${destination}.`,
      "success"
    );
  }

  function openMoveModal(paths) {
    if (isBusy()) return;
    const uniquePaths = [...new Set(paths)].filter((itemPath) => itemPath && itemPath !== "/");
    if (!uniquePaths.length) {
      showInlineAlert(alertHost, "Selecione ao menos um item para mover.", "warning");
      return;
    }
    if (uniquePaths.length > MAX_SELECTION) {
      showInlineAlert(alertHost, `Selecione no máximo ${MAX_SELECTION} itens por operação.`, "warning");
      return;
    }
    const only = uniquePaths.length === 1 ? uniquePaths[0] : null;
    const defaultDest = only ? (parentPath(only) || "/") : (state.activeDir || "/");
    const fieldId = `files-move-${++formSeq}`;
    const list = uniquePaths.slice(0, 12)
      .map((itemPath) => `<li>${escapeHtml(itemPath)}</li>`)
      .join("");
    const extra = uniquePaths.length > 12
      ? `<li>… e mais ${uniquePaths.length - 12} item(ns).</li>`
      : "";
    const fieldsHtml = `
      <label class="files-form-field" for="${fieldId}-destination">
        <span class="files-form-label">Destino (caminho absoluto)</span>
        <input class="files-form-input mono" id="${fieldId}-destination" name="destination" type="text" autocomplete="off" spellcheck="false" autofocus value="${escapeHtml(defaultDest)}">
        <span class="files-form-hint">Informe uma pasta existente no container, começando com /. Não é possível mover para dentro do próprio item.</span>
      </label>
      <div class="files-form-field">
        <span class="files-form-label">Itens selecionados</span>
        <ul class="confirm-list files-form-list">${list}${extra}</ul>
      </div>
    `;
    openMutationForm({
      title: uniquePaths.length === 1 ? "Mover item" : "Mover itens",
      subtitle: `${containerName} · ${pluralize(uniquePaths.length, "item", "itens")}`,
      iconName: "arrow-right",
      fieldsHtml,
      submitLabel: "Mover",
      submitIcon: "arrow-right",
      conflictHint: "Conflito no destino: já existe um item com esse nome ou o destino é inválido. Escolha outra pasta ou renomeie antes de mover.",
      fallbackError: "Não foi possível mover os itens.",
      focusSelector: '[name="destination"]',
      validateAndBuild: (form) => {
        const raw = String(form.elements.destination?.value || "");
        const destination = parseAbsolutePathInput(raw);
        if (!destination) {
          return {
            error: "Informe um caminho absoluto válido de destino (começando com /).",
            focus: '[name="destination"]',
          };
        }
        const moveError = validateMoveTarget(uniquePaths, destination);
        if (moveError) return { error: moveError, focus: '[name="destination"]' };
        return { payload: { paths: uniquePaths, destination } };
      },
      request: (payload) => api.containers.moveEntries(containerName, payload),
      onSuccess: async (result, built) => {
        const destination = parseAbsolutePathInput(result?.destination || built.payload.destination) || built.payload.destination;
        await finishMoveSuccess(uniquePaths, destination, result);
      },
    });
  }

  async function deletePaths(paths, { button = null } = {}) {
    if (isBusy()) return;
    const uniquePaths = [...new Set(paths)].filter((itemPath) => itemPath && itemPath !== "/");
    if (!uniquePaths.length) {
      showInlineAlert(alertHost, "A raiz '/' do container não pode ser excluída.", "warning");
      return;
    }
    if (uniquePaths.length > MAX_SELECTION) {
      showInlineAlert(alertHost, `Selecione no máximo ${MAX_SELECTION} itens por exclusão.`, "warning");
      return;
    }
    const message = document.createElement("div");
    const lead = document.createElement("p");
    lead.textContent = uniquePaths.length === 1
      ? "O item abaixo será excluído permanentemente:"
      : `${uniquePaths.length} itens serão excluídos permanentemente:`;
    const list = document.createElement("ul");
    list.className = "confirm-list files-confirm-list";
    for (const itemPath of uniquePaths.slice(0, 20)) {
      const li = document.createElement("li");
      li.textContent = itemPath;
      list.appendChild(li);
    }
    if (uniquePaths.length > 20) {
      const li = document.createElement("li");
      li.textContent = `… e mais ${uniquePaths.length - 20} item(ns).`;
      list.appendChild(li);
    }
    message.append(lead, list);
    const confirmed = await confirmDialog({
      title: uniquePaths.length === 1 ? "Excluir item?" : "Excluir itens?",
      subtitle: `${containerName} · ${uniquePaths.length === 1 ? (parentPath(uniquePaths[0]) || "/") : state.activeDir}`,
      message,
      confirmText: "Excluir",
      tone: "danger",
      iconName: "trash",
    });
    if (!confirmed || closed) return;
    state.mutationBusy = true;
    state.status = "Excluindo…";
    showInlineAlert(alertHost, "");
    setActionLoading(button, true, "Excluindo…");
    updateToolbar();
    try {
      const result = await api.containers.deleteEntries(containerName, { paths: uniquePaths });
      if (closed) return;
      const removed = Array.isArray(result?.paths)
        ? result.paths
        : Array.isArray(result?.deleted)
          ? result.deleted
          : uniquePaths;
      selected.clear();
      const parents = new Set();
      for (const itemPath of uniquePaths) removeSubtree(itemPath);
      for (const itemPath of removed) {
        const parent = parentPath(itemPath) || "/";
        parents.add(parent);
        if (state.activeDir === itemPath || state.activeDir.startsWith(`${itemPath}/`)) {
          state.activeDir = parent;
        }
      }
      for (const parent of parents) {
        if (nodes.get(parent)?.type === "dir") {
          await loadDir(parent, { force: true, silent: true });
          if (closed) return;
        }
      }
      if (!nodes.has(state.activeDir) || nodes.get(state.activeDir)?.type !== "dir") {
        state.activeDir = "/";
        rootNode().expanded = true;
        await loadDir("/", { force: true, silent: true });
      }
      toast(result?.message || `${pluralize(uniquePaths.length, "item excluído", "itens excluídos")}.`, "success");
      if (!closed) render();
    } catch (error) {
      if (!closed) {
        const info = describeMutationError(error, "Não foi possível excluir os itens selecionados.");
        showInlineAlert(alertHost, info.message, "error", info.hint);
        toastApiError(error);
      }
    } finally {
      state.mutationBusy = false;
      state.status = "";
      if (!closed) {
        setActionLoading(button, false);
        updateToolbar();
        render();
      }
    }
  }

  function closestElement(target, selector) {
    if (!target || typeof target.closest !== "function") return null;
    return target.closest(selector);
  }

  function clearDropIndicators() {
    treeEl.querySelectorAll(".is-drag-over").forEach((el) => el.classList.remove("is-drag-over"));
    treeWrap?.classList.remove("is-drag-over");
  }

  function clearDragState() {
    dragPaths = [];
    dragSourcePath = "";
    treeEl.querySelectorAll(".is-dragging").forEach((el) => el.classList.remove("is-dragging"));
    treeWrap?.classList.remove("is-dragging");
    clearDropIndicators();
  }

  function dropNodePathFromEvent(event) {
    const nodeEl = closestElement(event.target, ".files-node");
    if (!nodeEl || !treeEl.contains(nodeEl)) return null;
    const path = nodeEl.dataset.nodePath || "";
    const node = nodes.get(path);
    if (!node || node.type !== "dir") return null;
    return path;
  }

  function canDropAt(destination) {
    if (!dragPaths.length || isBusy()) return false;
    return !validateMoveTarget(dragPaths, destination);
  }

  function findTreeNodeRow(path) {
    for (const row of treeEl.querySelectorAll(".files-row")) {
      const nodeEl = row.closest(".files-node");
      if (nodeEl && nodeEl.dataset.nodePath === path) return row;
    }
    return null;
  }

  treeEl.addEventListener("dragstart", (event) => {
    const row = closestElement(event.target, ".files-row");
    if (!row || row.getAttribute("draggable") !== "true") return;
    const nodeEl = row.closest(".files-node");
    const path = nodeEl?.dataset.nodePath || "";
    const node = nodes.get(path);
    if (!node || path === "/") return;
    dragSourcePath = path;
    dragPaths = selected.has(path) && selected.size > 0 ? [...selected] : [path];
    dragPaths = dragPaths.filter((itemPath) => itemPath && itemPath !== "/").slice(0, MAX_SELECTION);
    if (!dragPaths.length) {
      event.preventDefault();
      return;
    }
    if (event.dataTransfer) {
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", dragPaths.join("\n"));
      try {
        event.dataTransfer.setData("application/x-dockpilot-files", JSON.stringify(dragPaths));
      } catch { /* ignore */ }
    }
    row.classList.add("is-dragging");
    treeWrap?.classList.add("is-dragging");
  });

  treeEl.addEventListener("dragend", () => {
    clearDragState();
  });

  treeEl.addEventListener("dragenter", (event) => {
    if (!dragPaths.length) return;
    const dest = dropNodePathFromEvent(event);
    if (dest && canDropAt(dest)) event.preventDefault();
  });

  treeEl.addEventListener("dragover", (event) => {
    if (!dragPaths.length) return;
    const dest = dropNodePathFromEvent(event);
    if (!dest) return;
    if (!canDropAt(dest)) {
      if (event.dataTransfer) event.dataTransfer.dropEffect = "none";
      return;
    }
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
    treeWrap?.classList.add("is-drag-over");
    treeEl.querySelectorAll(".files-row.is-drag-over").forEach((row) => {
      const nodePath = row.closest(".files-node")?.dataset.nodePath;
      if (nodePath !== dest) row.classList.remove("is-drag-over");
    });
    const targetRow = findTreeNodeRow(dest);
    if (targetRow) targetRow.classList.add("is-drag-over");
  });

  treeEl.addEventListener("dragleave", (event) => {
    if (!dragPaths.length) return;
    if (event.relatedTarget && treeEl.contains(event.relatedTarget)) return;
    clearDropIndicators();
  });

  treeEl.addEventListener("drop", async (event) => {
    if (!dragPaths.length) return;
    const dest = dropNodePathFromEvent(event);
    if (!dest) return;
    event.preventDefault();
    const paths = [...dragPaths];
    clearDragState();
    const validation = validateMoveTarget(paths, dest);
    if (validation) {
      showInlineAlert(alertHost, validation, "warning");
      return;
    }
    if (isBusy()) {
      showInlineAlert(alertHost, "Aguarde a operação atual terminar antes de mover itens.", "warning");
      return;
    }
    state.mutationBusy = true;
    state.status = "Movendo…";
    showInlineAlert(alertHost, "");
    updateToolbar();
    try {
      const result = await api.containers.moveEntries(containerName, { paths, destination: dest });
      if (closed) return;
      await finishMoveSuccess(paths, dest, result);
    } catch (error) {
      if (!closed) {
        const info = describeMutationError(error, "Não foi possível mover os itens.");
        showInlineAlert(alertHost, info.message, "error", info.hint);
        toastApiError(error);
      }
    } finally {
      state.mutationBusy = false;
      state.status = "";
      if (!closed) render();
    }
  });

  function eventHasFiles(event) {
    const types = event.dataTransfer?.types;
    if (!types) return false;
    return Array.from(types).includes("Files");
  }

  function clearFileDropIndicator() {
    treeWrap?.classList.remove("is-file-drag-over");
  }

  function showFileDropIndicator() {
    if (dropDestEl) dropDestEl.textContent = state.activeDir || "/";
    treeWrap?.classList.add("is-file-drag-over");
  }

  treeWrap?.addEventListener("dragenter", (event) => {
    if (!eventHasFiles(event)) return;
    event.preventDefault();
    showFileDropIndicator();
  });

  treeWrap?.addEventListener("dragover", (event) => {
    if (!eventHasFiles(event)) return;
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = state.uploadBusy ? "none" : "copy";
    showFileDropIndicator();
  });

  treeWrap?.addEventListener("dragleave", (event) => {
    if (!eventHasFiles(event)) return;
    if (event.relatedTarget && treeWrap?.contains(event.relatedTarget)) return;
    clearFileDropIndicator();
  });

  treeWrap?.addEventListener("drop", (event) => {
    if (!eventHasFiles(event)) return;
    event.preventDefault();
    event.stopPropagation();
    clearFileDropIndicator();
    const files = Array.from(event.dataTransfer?.files || []);
    if (!files.length) return;
    if (isBusy()) {
      showInlineAlert(alertHost, "Aguarde a operação atual terminar antes de enviar arquivos.", "warning");
      return;
    }
    handleFilesPicked(files);
  });

  if (uploadCancelBtn) {
    uploadCancelBtn.addEventListener("click", () => {
      if (!uploadController || !state.uploadBusy) return;
      uploadCancelBtn.disabled = true;
      state.status = "Cancelando envio…";
      updateToolbar();
      try { uploadController.abort(); } catch { /* ignore */ }
    });
  }

  function triggerUploadPicker() {
    if (isBusy()) return;
    fileInput.value = "";
    fileInput.click();
  }

  async function handleTool(action, button) {
    if (action === "root") {
      showInlineAlert(alertHost, "");
      state.activeDir = "/";
      const root = rootNode();
      root.expanded = true;
      if (!root.loaded) await loadDir("/");
      else render();
      treeEl.scrollTop = 0;
      return;
    }
    if (action === "workdir") {
      showInlineAlert(alertHost, "");
      const workdir = normalizeClientPath(state.workdir) || "/";
      const reached = await revealPath(workdir);
      if (closed) return;
      state.activeDir = reached || "/";
      if (reached !== workdir) {
        showInlineAlert(
          alertHost,
          `Não foi possível abrir o diretório de trabalho "${workdir}".`,
          "warning",
          "Ele pode não existir ou não ter permissão de leitura."
        );
      }
      render();
      return;
    }
    if (action === "refresh") {
      await refreshLoaded();
      return;
    }
    if (action === "upload") {
      triggerUploadPicker();
      return;
    }
    if (action === "create-file") {
      openCreateModal("file");
      return;
    }
    if (action === "create-dir") {
      openCreateModal("dir");
      return;
    }
    if (action === "rename-selected") {
      if (selected.size !== 1) {
        showInlineAlert(alertHost, "Selecione exatamente um item para renomear.", "warning");
        return;
      }
      openRenameModal([...selected][0]);
      return;
    }
    if (action === "move-selected") {
      if (!selected.size) {
        showInlineAlert(alertHost, "Selecione ao menos um item para mover.", "warning");
        return;
      }
      openMoveModal([...selected]);
      return;
    }
    if (action === "delete-selected") {
      if (!selected.size) {
        showInlineAlert(alertHost, "Selecione ao menos um item para excluir.", "warning");
        return;
      }
      await deletePaths([...selected], { button });
      return;
    }
    if (action === "download-selected") {
      await runArchiveDownload([...selected], button);
      return;
    }
    if (action === "clear-selection") {
      selected.clear();
      showInlineAlert(alertHost, "");
      render();
      return;
    }
  }

  modal.body.addEventListener("click", async (event) => {
    if (closestElement(event.target, "[data-files-upload-cancel]")) return;
    const toolBtn = closestElement(event.target, "[data-files-tool]");
    if (toolBtn && modal.body.contains(toolBtn)) {
      await handleTool(toolBtn.dataset.filesTool, toolBtn);
      return;
    }
    const actionBtn = closestElement(event.target, "[data-files-action]");
    if (!actionBtn || !modal.body.contains(actionBtn)) return;
    const action = actionBtn.dataset.filesAction;
    const path = actionBtn.dataset.path || "";
    const node = nodes.get(path);
    if (!node) return;
    if (action === "toggle") {
      await toggleDir(path, { setActive: actionBtn.classList.contains("files-name") });
    } else if (action === "preview") {
      openPreview(node);
    } else if (action === "download-file") {
      await downloadFileNode(node, actionBtn);
    } else if (action === "download-dir") {
      await runArchiveDownload([path], actionBtn);
    } else if (action === "upload-here") {
      state.activeDir = path;
      showInlineAlert(alertHost, "");
      render();
      triggerUploadPicker();
    } else if (action === "copy") {
      copyWithToast(path, "Caminho copiado.");
    } else if (action === "retry") {
      node.expanded = true;
      await loadDir(path, { force: true });
    } else if (action === "rename") {
      openRenameModal(path);
    } else if (action === "delete") {
      await deletePaths([path], { button: actionBtn });
    }
  });

  modal.body.addEventListener("change", (event) => {
    const input = event.target.closest("[data-files-check]");
    if (!input || !modal.body.contains(input)) return;
    const path = input.dataset.path || "";
    if (!path) return;
    if (input.checked) {
      if (selected.size >= MAX_SELECTION) {
        input.checked = false;
        showInlineAlert(alertHost, `Selecione no máximo ${MAX_SELECTION} itens por operação.`, "warning");
        return;
      }
      selected.add(path);
      showInlineAlert(alertHost, "");
    } else {
      selected.delete(path);
    }
    render();
  });

  searchInput.addEventListener("input", () => {
    state.query = searchInput.value;
    clearSearchBtn.classList.toggle("hidden", !state.query);
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      if (!closed) renderTree();
    }, 90);
  });

  clearSearchBtn.addEventListener("click", () => {
    clearTimeout(searchTimer);
    state.query = "";
    searchInput.value = "";
    clearSearchBtn.classList.add("hidden");
    renderTree();
    searchInput.focus();
  });

  fileInput.addEventListener("change", async () => {
    const files = Array.from(fileInput.files || []);
    fileInput.value = "";
    if (files.length) await handleFilesPicked(files);
  });

  async function boot() {
    state.status = "Carregando arquivos…";
    updateToolbar();
    const ok = await loadDir("/");
    if (closed) return;
    if (!ok) {
      state.status = "";
      render();
      return;
    }
    const workdir = normalizeClientPath(state.workdir) || "/";
    if (workdir !== "/") {
      const reached = await revealPath(workdir);
      if (closed) return;
      state.activeDir = reached === workdir ? workdir : "/";
    } else {
      state.activeDir = "/";
    }
    state.status = "";
    render();
  }

  boot();

  return modal;
}
