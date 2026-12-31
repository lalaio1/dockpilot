/* ==========================================================================
   DockPilot — utilitários gerais (sem dependências)
   ========================================================================== */

/** Divide uma string em argumentos, respeitando aspas simples/duplas e escapes. */
// Conjunto de str.isspace() do Python (inclui U+0085 e U+001C–U+001F; não inclui U+FEFF).
const PY_WHITESPACE_RE =
  /[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]/;

/** Indica se o texto contém algum caractere considerado espaço pelo Python. */
export function hasPythonWhitespace(value) {
  return PY_WHITESPACE_RE.test(String(value ?? ""));
}

export function parseArgs(input) {
  const text = String(input ?? "");
  const tokens = [];
  let current = "";
  let quote = null;
  let hasContent = false;

  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (quote) {
      if (ch === quote) {
        quote = null;
      } else if (ch === "\\" && quote === '"') {
        const next = text[i + 1];
        if (next === '"' || next === "\\") {
          current += next;
          i += 1;
        } else if (next === "\n") {
          i += 1;
        } else {
          current += ch;
        }
      } else {
        current += ch;
      }
      continue;
    }
    if (/\s/.test(ch)) {
      if (hasContent) {
        tokens.push(current);
        current = "";
        hasContent = false;
      }
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      hasContent = true;
      continue;
    }
    if (ch === "\\") {
      const next = text[i + 1];
      if (next !== undefined) {
        current += next;
        i += 1;
        hasContent = true;
      } else {
        current += "\\";
        hasContent = true;
      }
      continue;
    }
    current += ch;
    hasContent = true;
  }

  if (quote) {
    throw new Error(`Aspas ${quote === '"' ? "duplas" : "simples"} não fechadas.`);
  }
  if (hasContent) tokens.push(current);
  return tokens;
}

/** Cita um argumento para exibição em shell (estilo POSIX). */
export function quoteArg(arg) {
  const text = String(arg);
  if (text === "") return '""';
  if (/^[A-Za-z0-9_@%+=:,./-]+$/.test(text)) return text;
  return `'${text.replaceAll("'", "'\\''")}'`;
}

export function joinArgs(tokens) {
  return (tokens || []).map(quoteArg).join(" ");
}

/** Cita um argumento como literal do PowerShell (aspas simples, '' interno). */
export function quoteArgPowerShell(arg) {
  const text = String(arg ?? "");
  if (text === "") return "''";
  if (/^[A-Za-z0-9_+=:./\\-]+$/.test(text)) return text;
  return `'${text.replaceAll("'", "''")}'`;
}

export function joinArgsFor(tokens, platform = "posix") {
  const quote = platform === "windows" ? quoteArgPowerShell : quoteArg;
  return (tokens || []).map(quote).join(" ");
}

/** Comandos de terminal: um por linha, ignorando vazias e comentários. */
export function parseCommandsInput(text) {
  return String(text ?? "")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line && !line.startsWith("#"));
}

export function splitLines(text) {
  return String(text ?? "")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

export function splitList(text) {
  return String(text ?? "")
    .split(/[\n,]+/)
    .map((part) => part.trim())
    .filter(Boolean);
}

export function formatDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  try {
    return new Intl.DateTimeFormat("pt-BR", {
      day: "2-digit",
      month: "short",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    }).format(date);
  } catch {
    return date.toLocaleString();
  }
}

export function parseDockerSize(value) {
  if (typeof value === "number") return value;
  const match = String(value ?? "").trim().match(/^([\d.,]+)\s*([a-zA-Z]*)$/);
  if (!match) return 0;
  const number = Number.parseFloat(match[1].replace(",", "."));
  if (!Number.isFinite(number)) return 0;
  const unit = (match[2] || "b").toLowerCase();
  const factors = {
    b: 1,
    kb: 1024,
    kib: 1024,
    k: 1024,
    mb: 1024 ** 2,
    mib: 1024 ** 2,
    m: 1024 ** 2,
    gb: 1024 ** 3,
    gib: 1024 ** 3,
    g: 1024 ** 3,
    tb: 1024 ** 4,
    tib: 1024 ** 4,
    pb: 1024 ** 5,
  };
  return number * (factors[unit] ?? 1);
}

export function formatBytes(bytes) {
  const value = Number(bytes) || 0;
  if (value <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const exp = Math.min(Math.floor(Math.log(value) / Math.log(1024)), units.length - 1);
  const result = value / 1024 ** exp;
  return `${result >= 100 || exp === 0 ? result.toFixed(0) : result.toFixed(1)} ${units[exp]}`;
}

/** Converte a coluna Ports do `docker ps` em chips legíveis e sem duplicatas. */
export function parsePortChips(portsString) {
  const raw = String(portsString ?? "").trim();
  if (!raw) return [];
  const seen = new Set();
  const chips = [];
  for (const part of raw.split(",")) {
    const entry = part.trim();
    if (!entry) continue;
    let display = entry;
    if (entry.includes("->")) {
      const [left, right] = entry.split("->");
      const idx = left.lastIndexOf(":");
      const hostPort = idx >= 0 ? left.slice(idx + 1) : left;
      display = `${hostPort} → ${right}`;
    }
    if (!seen.has(display)) {
      seen.add(display);
      chips.push(display);
    }
  }
  return chips;
}

export function truncateId(id) {
  return String(id ?? "").replace(/^sha256:/, "").slice(0, 12);
}

export function debounce(fn, wait = 120) {
  let timer = null;
  const wrapped = (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), wait);
  };
  wrapped.cancel = () => clearTimeout(timer);
  return wrapped;
}

export function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

export function pluralize(count, singular, plural) {
  return `${count} ${count === 1 ? singular : plural}`;
}

export function clampNumber(value, min, max, fallback = min) {
  const number = Number(value);
  if (!Number.isFinite(number)) return fallback;
  return Math.min(max, Math.max(min, number));
}

export function parseJsonSafe(text) {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

/** Coage um valor numérico para inteiro finito; usa o fallback caso inválido. */
export function safeInt(value, fallback = 0) {
  if (value === null || value === undefined) return fallback;
  if (typeof value === "string" && value.trim() === "") return fallback;
  const number = Number(value);
  return Number.isFinite(number) ? Math.trunc(number) : fallback;
}

export const SECRET_MASK = "••••••••";
const SECRET_NAME_RE = /(PASSWORD|SECRET|TOKEN|KEY|CREDENTIAL)/i;

/** Indica se um nome de variável/label deve ser tratado como segredo. */
export function isSecretName(name) {
  return SECRET_NAME_RE.test(String(name ?? ""));
}

/** Mascara valores atribuídos a chaves sensíveis em textos de log (KEY=valor). */
export function maskSecretsInText(text) {
  const source = String(text ?? "");
  return source.replace(
    /([A-Za-z_][A-Za-z0-9_.-]*)(\s*[:=]\s*)("[^"\n]*"|'[^'\n]*'|[^\s,;]+)/g,
    (match, name, sep) => (isSecretName(name) ? `${name}${sep}${SECRET_MASK}` : match)
  );
}

function maskLabels(labels) {
  if (!labels || typeof labels !== "object" || Array.isArray(labels)) return;
  for (const key of Object.keys(labels)) {
    if (isSecretName(key)) labels[key] = SECRET_MASK;
  }
}

/** Retorna uma cópia do JSON de inspect com variáveis/labels sensíveis mascaradas. */
export function maskInspectData(data) {
  const copy = clone(data || {});
  if (!copy || typeof copy !== "object") return copy;
  // Volumes e redes trazem Labels no nível raiz; imagens/containers em Config.
  maskLabels(copy.Labels);
  const config = copy.Config;
  if (!config || typeof config !== "object") return copy;
  if (Array.isArray(config.Env)) {
    config.Env = config.Env.map((entry) => {
      const text = String(entry ?? "");
      const idx = text.indexOf("=");
      if (idx < 0) return text;
      const name = text.slice(0, idx);
      return isSecretName(name) ? `${name}=${SECRET_MASK}` : text;
    });
  }
  maskLabels(config.Labels);
  return copy;
}
