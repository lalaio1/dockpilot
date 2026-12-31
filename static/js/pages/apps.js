/* ==========================================================================
   DockPilot — página Aplicações (catálogo de apps prontos)
   ========================================================================== */

import { api } from "../api.js";
import {
  icon,
  escapeHtml as esc,
  toast,
  toastApiError,
  setButtonLoading,
  openModal,
  emptyState,
  errorPanel,
  showInlineAlert,
  copyWithToast,
  hasOpenOverlay,
} from "../ui.js";
import { SECRET_MASK, isSecretName, clone } from "../utils.js";
import { previewCommandText } from "./editor-templates.js";

/* --------------------------------------------------------------------------
   Constantes e helpers de sanitização
   -------------------------------------------------------------------------- */
const APPS_CSS_HREF = "/static/css/app-catalog.css";
const DEPLOYMENTS_STORAGE_KEY = "dockpilot:apps:deployments:v1";

const APP_TONES = new Set(["amber", "blue", "cyan", "green", "purple", "rose", "slate"]);
const APP_ICONS = new Set([
  "activity", "box", "braces", "clock", "command", "cpu", "database", "folder",
  "globe", "hard-drive", "history", "image", "layers", "list", "monitor", "network",
  "rocket", "shield", "shield-check", "sliders", "sparkles", "terminal", "wifi",
  "wrench", "zap",
]);
const APP_CATEGORY_FALLBACK = [
  { id: "linguagens", label: "Linguagens", description: "Ambientes de desenvolvimento e runtimes.", icon: "braces", tone: "blue" },
  { id: "bancos", label: "Bancos de dados", description: "Bancos SQL e NoSQL, caches e administração.", icon: "database", tone: "cyan" },
  { id: "web", label: "Web e proxy", description: "Servidores web, proxies reversos e CMS.", icon: "globe", tone: "green" },
  { id: "devops", label: "DevOps", description: "Docker, Git, CI/CD e registro de imagens.", icon: "rocket", tone: "amber" },
  { id: "monitoramento", label: "Monitoramento", description: "Métricas, dashboards, logs e disponibilidade.", icon: "activity", tone: "purple" },
  { id: "midia", label: "Mídia", description: "Streaming, música, filmes e sincronização.", icon: "image", tone: "rose" },
  { id: "produtividade", label: "Produtividade", description: "Notas, marcadores, finanças e organização.", icon: "list", tone: "slate" },
  { id: "seguranca", label: "Segurança", description: "Senhas, 2FA, VPN, DNS seguro e acesso remoto.", icon: "shield", tone: "rose" },
];
const RESTART_POLICIES = [
  ["unless-stopped", "A menos que seja parado (recomendado)"],
  ["no", "Não reiniciar automaticamente"],
  ["always", "Sempre reiniciar"],
  ["on-failure", "Reiniciar em caso de falha"],
];

const NAME_RE = /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$/;
const ENV_KEY_RE = /^[A-Za-z_][A-Za-z0-9_.-]*$/;
const VOLUME_NAME_RE = /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$/;
const IPV4_RE = /^\d{1,3}(?:\.\d{1,3}){3}$/;
const TMPFS_OPTION_RE = /^[A-Za-z0-9_.%+-]+(?:=[A-Za-z0-9_.%+-]+)?$/;
const PLACEHOLDER_RE = /\{\{([A-Za-z_][A-Za-z0-9_.-]*)\}\}/g;
const PLACEHOLDER_TEST_RE = /\{\{([A-Za-z_][A-Za-z0-9_.-]*)\}\}/;

function ensureAppCatalogStyles() {
  if (typeof document === "undefined" || !document.head) return;
  if (document.querySelector("link[data-app-catalog-css]")) return;
  const already = Array.from(document.querySelectorAll('link[rel="stylesheet"]'))
    .some((link) => link.getAttribute("href") === APPS_CSS_HREF);
  if (already) return;
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.setAttribute("href", APPS_CSS_HREF);
  link.dataset.appCatalogCss = "true";
  document.head.appendChild(link);
}

function appText(value, maxLen = 600) {
  return String(value ?? "")
    .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, "")
    .trim()
    .slice(0, maxLen);
}

function appValue(value, maxLen = 32768) {
  return String(value ?? "")
    .replace(/[\u0000-\u001f\u007f]/g, "")
    .slice(0, maxLen);
}

function appBool(value) {
  return value === true || value === 1 || value === "1" || value === "true";
}

function foldText(value) {
  return String(value ?? "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();
}

function normalizeRef(value) {
  let ref = String(value ?? "").trim().toLowerCase();
  if (!ref) return "";
  ref = ref.replace(/^(docker\.io|index\.docker\.io)\//, "");
  if (ref.startsWith("library/")) ref = ref.slice("library/".length);
  return ref;
}

function sanitizeEnvEntry(raw) {
  if (!raw || typeof raw !== "object") return null;
  const key = appText(raw.key, 128);
  if (!ENV_KEY_RE.test(key)) return null;
  return {
    key,
    label: appText(raw.label, 120) || key,
    value: appValue(raw.value, 32768),
    required: appBool(raw.required),
    secret: appBool(raw.secret),
    generate: appBool(raw.generate),
    hint: appText(raw.hint, 240),
  };
}

function sanitizePortEntry(raw) {
  if (!raw || typeof raw !== "object") return null;
  const containerPort = appText(raw.container_port, 8);
  const hostPort = appText(raw.host_port, 8);
  if (!/^\d+$/.test(containerPort)) return null;
  if (hostPort && !/^\d+$/.test(hostPort)) return null;
  const protocol = appText(raw.protocol, 8).toLowerCase();
  return {
    container_port: containerPort,
    host_port: hostPort,
    protocol: ["tcp", "udp", "sctp"].includes(protocol) ? protocol : "tcp",
    label: appText(raw.label, 80) || `Porta ${containerPort}`,
    host_ip: appText(raw.host_ip, 64),
  };
}

function sanitizeVolumeEntry(raw) {
  if (!raw || typeof raw !== "object") return null;
  const type = appText(raw.type, 12).toLowerCase();
  const volumeType = ["bind", "volume", "tmpfs"].includes(type) ? type : "volume";
  const target = appText(raw.target, 4096);
  if (!target) return null;
  return {
    type: volumeType,
    source: appText(raw.source, 4096),
    target,
    read_only: appBool(raw.read_only),
    description: appText(raw.description, 240),
    tmpfs_options: appText(raw.tmpfs_options, 1024),
  };
}

function sanitizeHealthcheck(raw) {
  const base = {
    enabled: false,
    command: "",
    interval: "30s",
    timeout: "30s",
    retries: 3,
    start_period: "",
    start_interval: "",
  };
  if (!raw || typeof raw !== "object") return base;
  return {
    enabled: appBool(raw.enabled),
    command: appText(raw.command, 4096),
    interval: appText(raw.interval, 64) || "30s",
    timeout: appText(raw.timeout, 64) || "30s",
    retries: Math.max(1, Math.min(1000, Number.parseInt(raw.retries, 10) || 3)),
    start_period: appText(raw.start_period, 64),
    start_interval: appText(raw.start_interval, 64),
  };
}

function sanitizeAppItem(raw) {
  if (!raw || typeof raw !== "object") return null;
  const id = appText(raw.id, 64).toLowerCase();
  if (!/^[a-z0-9][a-z0-9-]{1,63}$/.test(id)) return null;
  const rawVersions = Array.isArray(raw.versions) ? raw.versions : [];
  const versions = [];
  const seenVersions = new Set();
  for (const entry of rawVersions.slice(0, 24)) {
    if (!entry || typeof entry !== "object") continue;
    const tag = appText(entry.tag, 128);
    const reference = appText(entry.reference, 512);
    if (!tag || !reference) continue;
    const key = reference.toLowerCase();
    if (seenVersions.has(key)) continue;
    seenVersions.add(key);
    versions.push({
      tag,
      reference,
      label: appText(entry.label, 160) || reference,
      size: appText(entry.size, 80) || "Tamanho variável",
      recommended: appBool(entry.recommended),
    });
  }
  if (!versions.length) return null;
  if (!versions.some((v) => v.recommended)) versions[0].recommended = true;

  const rawDefaults = raw.defaults && typeof raw.defaults === "object" ? raw.defaults : {};
  const env = (Array.isArray(rawDefaults.env) ? rawDefaults.env : [])
    .slice(0, 64)
    .map(sanitizeEnvEntry)
    .filter(Boolean);
  const ports = (Array.isArray(rawDefaults.ports) ? rawDefaults.ports : [])
    .slice(0, 32)
    .map(sanitizePortEntry)
    .filter(Boolean);
  const volumes = (Array.isArray(rawDefaults.volumes) ? rawDefaults.volumes : [])
    .slice(0, 32)
    .map(sanitizeVolumeEntry)
    .filter(Boolean);
  const command = (Array.isArray(rawDefaults.command) ? rawDefaults.command : [])
    .slice(0, 128)
    .map((token) => appValue(token, 4096))
    .filter(Boolean);
  const entrypoint = (Array.isArray(rawDefaults.entrypoint) ? rawDefaults.entrypoint : [])
    .slice(0, 64)
    .map((token) => appValue(token, 4096))
    .filter(Boolean);
  const capAdd = (Array.isArray(rawDefaults.cap_add) ? rawDefaults.cap_add : [])
    .slice(0, 32)
    .map((item) => appText(item, 64))
    .filter(Boolean);
  const sysctls = {};
  if (rawDefaults.sysctls && typeof rawDefaults.sysctls === "object" && !Array.isArray(rawDefaults.sysctls)) {
    for (const [key, value] of Object.entries(rawDefaults.sysctls).slice(0, 64)) {
      const cleanKey = appText(key, 256);
      if (!cleanKey) continue;
      sysctls[cleanKey] = appValue(value, 1024);
    }
  }
  const restartPolicy = appText(rawDefaults.restart_policy, 32);
  const rawTone = appText(raw.tone, 16).toLowerCase();
  const rawIcon = appText(raw.icon, 32).toLowerCase();
  const rawCategoryTone = appText(raw.category_tone, 16).toLowerCase();
  const category = appText(raw.category, 32).toLowerCase();
  const tags = (Array.isArray(raw.tags) ? raw.tags : [])
    .slice(0, 30)
    .map((tag) => appText(tag, 80))
    .filter(Boolean);
  const notes = (Array.isArray(raw.notes) ? raw.notes : [])
    .slice(0, 20)
    .map((note) => appText(note, 400))
    .filter(Boolean);
  const recommended = versions.find((v) => v.recommended) || versions[0];

  return {
    id,
    name: appText(raw.name, 80) || id,
    repository: appText(raw.repository, 256),
    reference: appText(raw.reference, 512) || recommended.reference,
    category,
    category_label: appText(raw.category_label, 60) || category,
    category_tone: APP_TONES.has(rawCategoryTone) ? rawCategoryTone : "slate",
    description: appText(raw.description, 640),
    publisher: appText(raw.publisher, 120) || "Comunidade",
    icon: APP_ICONS.has(rawIcon) ? rawIcon : "box",
    tone: APP_TONES.has(rawTone) ? rawTone : "slate",
    tags,
    official: appBool(raw.official),
    verified: appBool(raw.verified),
    versions,
    size: appText(raw.size, 80) || recommended.size,
    defaults: {
      env,
      ports,
      volumes,
      command,
      entrypoint,
      restart_policy: ["no", "always", "unless-stopped", "on-failure"].includes(restartPolicy)
        ? restartPolicy
        : "unless-stopped",
      cap_add: capAdd,
      sysctls,
      healthcheck: sanitizeHealthcheck(rawDefaults.healthcheck),
      interactive: appBool(rawDefaults.interactive),
      tty: appBool(rawDefaults.tty),
    },
    notes,
  };
}

function sanitizeCatalogPayload(data) {
  const root = data && typeof data === "object" ? data : {};
  const items = [];
  const seen = new Set();
  for (const raw of (Array.isArray(root.items) ? root.items : []).slice(0, 200)) {
    const item = sanitizeAppItem(raw);
    if (!item || seen.has(item.id)) continue;
    seen.add(item.id);
    items.push(item);
  }
  const rawCategories = Array.isArray(root.categories) ? root.categories : [];
  const categories = APP_CATEGORY_FALLBACK.map((fallback) => {
    const found = rawCategories.find((entry) => entry && entry.id === fallback.id) || {};
    const rawIcon = appText(found.icon, 32).toLowerCase();
    const rawTone = appText(found.tone, 16).toLowerCase();
    return {
      id: fallback.id,
      label: appText(found.label, 60) || fallback.label,
      description: appText(found.description, 240) || fallback.description,
      icon: APP_ICONS.has(rawIcon) ? rawIcon : fallback.icon,
      tone: APP_TONES.has(rawTone) ? rawTone : fallback.tone,
      count: items.filter((item) => item.category === fallback.id).length,
    };
  });
  return {
    items,
    categories,
    total: items.length,
    version: appText(root.version, 32),
  };
}

function sanitizeContainers(data) {
  const list = Array.isArray(data) ? data : [];
  const result = [];
  for (const raw of list.slice(0, 500)) {
    if (!raw || typeof raw !== "object") continue;
    const name = appText(raw.name, 128);
    if (!name) continue;
    result.push({
      name,
      image: appText(raw.image, 512),
      state: appText(raw.state, 32).toLowerCase(),
      status: appText(raw.status, 160),
    });
  }
  return result;
}

/* --------------------------------------------------------------------------
   Persistência local de implantações (apenas metadados, nunca segredos)
   -------------------------------------------------------------------------- */
function loadDeployments() {
  try {
    if (typeof window === "undefined" || !window.localStorage) return [];
    const parsed = JSON.parse(window.localStorage.getItem(DEPLOYMENTS_STORAGE_KEY) || "[]");
    if (!Array.isArray(parsed)) return [];
    const result = [];
    for (const raw of parsed.slice(0, 200)) {
      if (!raw || typeof raw !== "object") continue;
      const appId = appText(raw.appId, 64).toLowerCase();
      const containerName = appText(raw.containerName, 128);
      if (!appId || !containerName) continue;
      result.push({
        appId,
        containerName,
        reference: appText(raw.reference, 512),
        version: appText(raw.version, 128),
        deployedAt: appText(raw.deployedAt, 64),
      });
    }
    return result;
  } catch {
    return [];
  }
}

function saveDeployments(list) {
  try {
    if (typeof window === "undefined" || !window.localStorage) return;
    window.localStorage.setItem(DEPLOYMENTS_STORAGE_KEY, JSON.stringify(list.slice(0, 200)));
  } catch { /* localStorage indisponível ou cheio */ }
}

function recordDeployment(entry) {
  const list = loadDeployments().filter((item) => item.containerName !== entry.containerName);
  list.unshift({
    appId: appText(entry.appId, 64).toLowerCase(),
    containerName: appText(entry.containerName, 128),
    reference: appText(entry.reference, 512),
    version: appText(entry.version, 128),
    deployedAt: appText(entry.deployedAt, 64),
  });
  saveDeployments(list);
}

/* --------------------------------------------------------------------------
   Detecção de containers implantados
   -------------------------------------------------------------------------- */
function appMatchesImage(app, image) {
  const ref = normalizeRef(image);
  if (!ref) return false;
  const repo = normalizeRef(app.repository);
  if (repo && (ref === repo || ref.startsWith(`${repo}:`))) return true;
  return app.versions.some((version) => normalizeRef(version.reference) === ref);
}

function computeInstalledMap(apps, containers, deployments) {
  const byName = new Map();
  for (const container of containers) byName.set(container.name, container);
  const map = new Map();
  for (const app of apps) {
    const matched = new Map();
    for (const deployment of deployments) {
      if (deployment.appId !== app.id) continue;
      const container = byName.get(deployment.containerName);
      if (!container) continue;
      const imageOk = !container.image
        || appMatchesImage(app, container.image)
        || normalizeRef(container.image) === normalizeRef(deployment.reference);
      if (imageOk) matched.set(container.name, container);
    }
    for (const container of containers) {
      if (appMatchesImage(app, container.image)) matched.set(container.name, container);
    }
    const installed = [...matched.values()].sort((a, b) => {
      const rank = (c) => (c.state === "running" ? 0 : 1);
      return rank(a) - rank(b) || a.name.localeCompare(b.name);
    });
    if (installed.length) map.set(app.id, installed);
  }
  return map;
}

function uniqueContainerName(base, existingNames) {
  const cleanBase = (String(base || "app").toLowerCase().replace(/[^a-z0-9_.-]/g, "-").replace(/^-+/, "") || "app").slice(0, 120);
  if (!existingNames.has(cleanBase)) return cleanBase;
  for (let i = 2; i < 1000; i += 1) {
    const suffix = `-${i}`;
    const candidate = `${cleanBase.slice(0, 128 - suffix.length)}${suffix}`;
    if (!existingNames.has(candidate)) return candidate;
  }
  return cleanBase;
}

/* --------------------------------------------------------------------------
   Geração de segredos e expansão de placeholders
   -------------------------------------------------------------------------- */
function randomString(length) {
  const alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789";
  const size = Math.max(1, Number(length) || 32);
  const out = [];
  const cryptoObj = typeof globalThis !== "undefined" ? globalThis.crypto : null;
  if (cryptoObj && typeof cryptoObj.getRandomValues === "function") {
    const limit = Math.floor(256 / alphabet.length) * alphabet.length;
    const buffer = new Uint8Array(Math.max(16, size * 2));
    while (out.length < size) {
      cryptoObj.getRandomValues(buffer);
      for (const byte of buffer) {
        if (byte >= limit) continue;
        out.push(alphabet[byte % alphabet.length]);
        if (out.length >= size) break;
      }
    }
    return out.join("");
  }
  for (let i = 0; i < size; i += 1) out.push(alphabet[Math.floor(Math.random() * alphabet.length)]);
  return out.join("");
}

function generateSecretValue(key) {
  return randomString(key === "APP_KEY" ? 32 : 40);
}

function renderTemplate(value, context) {
  return String(value ?? "").replace(PLACEHOLDER_RE, (match, key) => (
    Object.prototype.hasOwnProperty.call(context, key) ? String(context[key] ?? "") : match
  ));
}

function unresolvedPlaceholder(value) {
  const match = String(value ?? "").match(PLACEHOLDER_TEST_RE);
  return match ? match[1] : "";
}

function isValidIPv4(value) {
  if (!IPV4_RE.test(value)) return false;
  return value.split(".").every((part) => {
    if (part.length > 1 && part.startsWith("0")) return false;
    const number = Number(part);
    return number >= 0 && number <= 255;
  });
}

/* --------------------------------------------------------------------------
   Validação e construção do ContainerSpec do deploy
   -------------------------------------------------------------------------- */
function findVersion(app, reference) {
  return app.versions.find((v) => v.reference === reference)
    || app.versions.find((v) => v.recommended)
    || app.versions[0];
}

function rowHasContent(row) {
  return Boolean(appText(row.key, 128) || appValue(row.value, 32768));
}

function buildEnvRenderContext(state, name) {
  const rawEnv = {};
  for (const row of state.env) {
    const key = appText(row.key, 128);
    if (!key) continue;
    const value = appValue(row.value, 32768);
    const hasValue = value !== "" || row.required || row.custom;
    if (!hasValue) continue;
    rawEnv[key] = value;
  }
  let context = { name, ...rawEnv };
  let renderedEnv = {};
  for (const [key, value] of Object.entries(rawEnv)) {
    renderedEnv[key] = renderTemplate(value, context);
  }
  context = { ...context, ...renderedEnv };
  renderedEnv = Object.fromEntries(
    Object.entries(renderedEnv).map(([key, value]) => [key, renderTemplate(value, context)])
  );
  context = { ...context, ...renderedEnv };
  return { rawEnv, renderedEnv, context };
}

function validateDeployState(app, state) {
  const name = appText(state.name, 128);
  if (!name) return { message: "Informe o nome do container.", field: "name" };
  if (!NAME_RE.test(name)) {
    return {
      message: "Nome inválido. Use letras, números, '_', '.' ou '-', começando por letra ou número.",
      field: "name",
    };
  }
  const version = findVersion(app, state.versionRef);
  if (!version) return { message: "Selecione uma versão válida do aplicativo.", field: "versionRef" };
  if (!["no", "always", "unless-stopped", "on-failure"].includes(state.restartPolicy)) {
    return { message: "Política de reinício inválida.", field: "restartPolicy" };
  }

  const seenEnv = new Set();
  for (let i = 0; i < state.env.length; i += 1) {
    const row = state.env[i];
    const key = appText(row.key, 128);
    const value = appValue(row.value, 32768);
    if (!row.custom && !key) continue;
    if (!key) {
      if (rowHasContent(row)) return { message: `Informe o nome da variável de ambiente na linha ${i + 1}.`, field: `env:${i}:key` };
      continue;
    }
    if (!ENV_KEY_RE.test(key)) {
      return { message: `Nome de variável inválido na linha ${i + 1}: "${key.slice(0, 80)}".`, field: `env:${i}:key` };
    }
    if (seenEnv.has(key)) {
      return { message: `Variável de ambiente duplicada: ${key}.`, field: `env:${i}:key` };
    }
    seenEnv.add(key);
    if (value.length > 32768 || /[\x00\r\n]/.test(String(row.value ?? ""))) {
      return { message: `Valor inválido para a variável ${key}.`, field: `env:${i}:value` };
    }
    if (row.required && !value.trim()) {
      return { message: `Informe a variável obrigatória ${key} (${row.label || key}).`, field: `env:${i}:value` };
    }
    if (app.id === "2fauth" && key === "APP_KEY" && value.length !== 32) {
      return { message: "APP_KEY do 2FAuth deve ter exatamente 32 caracteres.", field: `env:${i}:value` };
    }
  }

  for (let i = 0; i < state.ports.length; i += 1) {
    const port = state.ports[i];
    const containerPort = appText(port.container_port, 8);
    const hostPort = appText(port.host_port, 8);
    const hostIp = appText(port.host_ip, 64);
    const protocol = appText(port.protocol, 8).toLowerCase() || "tcp";
    if (!/^\d+$/.test(containerPort) || Number(containerPort) < 1 || Number(containerPort) > 65535) {
      return { message: `Porta do container inválida na linha ${i + 1} (use 1–65535).`, field: `ports:${i}:container_port` };
    }
    if (hostPort && (!/^\d+$/.test(hostPort) || Number(hostPort) < 1 || Number(hostPort) > 65535)) {
      return { message: `Porta do host inválida na linha ${i + 1} (use 1–65535 ou deixe vazio).`, field: `ports:${i}:host_port` };
    }
    if (hostIp && !isValidIPv4(hostIp)) {
      return { message: `IP de origem inválido na linha ${i + 1} (use IPv4, ex.: 127.0.0.1).`, field: `ports:${i}:host_ip` };
    }
    if (hostIp && !hostPort) {
      return { message: `Informe a porta do host ao definir um IP de origem na linha ${i + 1}.`, field: `ports:${i}:host_port` };
    }
    if (!["tcp", "udp", "sctp"].includes(protocol)) {
      return { message: `Protocolo inválido na linha ${i + 1} de portas.`, field: `ports:${i}:protocol` };
    }
  }

  const { context } = buildEnvRenderContext(state, name);
  for (let i = 0; i < state.volumes.length; i += 1) {
    const volume = state.volumes[i];
    const type = ["bind", "volume", "tmpfs"].includes(volume.type) ? volume.type : "volume";
    const rawTarget = appText(volume.target, 4096);
    const rawSource = appText(volume.source, 4096);
    if (!rawTarget) return { message: `Informe o destino do volume na linha ${i + 1}.`, field: `volumes:${i}:target` };
    const target = renderTemplate(rawTarget, context);
    const missingTarget = unresolvedPlaceholder(target);
    if (missingTarget) {
      return { message: `Variável não definida para volume: ${missingTarget}`, field: `volumes:${i}:target` };
    }
    if (!target.startsWith("/") || target.includes(":") || /[\x00\r\n]/.test(target)) {
      return { message: `Destino de volume inválido na linha ${i + 1}: use um caminho absoluto.`, field: `volumes:${i}:target` };
    }
    const source = rawSource ? renderTemplate(rawSource, context) : "";
    if (rawSource) {
      const missingSource = unresolvedPlaceholder(source);
      if (missingSource) {
        return { message: `Variável não definida para volume: ${missingSource}`, field: `volumes:${i}:source` };
      }
    }
    if (type === "bind") {
      if (!source) return { message: `O volume bind na linha ${i + 1} precisa de um caminho de origem no host.`, field: `volumes:${i}:source` };
      if (!source.startsWith("/") || source.includes(":") || /[\x00\r\n]/.test(source)) {
        return { message: `Origem de bind inválida na linha ${i + 1}: use um caminho absoluto.`, field: `volumes:${i}:source` };
      }
    } else if (type === "volume") {
      if (source && !VOLUME_NAME_RE.test(source)) {
        return { message: `Nome de volume inválido na linha ${i + 1}: use letras, números, '_', '.' ou '-' (até 128).`, field: `volumes:${i}:source` };
      }
    } else if (type === "tmpfs") {
      const rawOptions = appText(volume.tmpfs_options, 1024);
      if (rawOptions) {
        const tokens = rawOptions.split(",").map((token) => token.trim()).filter(Boolean);
        if (tokens.length > 64) {
          return { message: `Há opções de tmpfs demais na linha ${i + 1}.`, field: `volumes:${i}:tmpfs_options` };
        }
        for (const token of tokens) {
          if (token.length > 128 || token.startsWith("-") || !TMPFS_OPTION_RE.test(token)) {
            return { message: `Opção de tmpfs inválida na linha ${i + 1}: "${token.slice(0, 80)}".`, field: `volumes:${i}:tmpfs_options` };
          }
        }
      }
    }
  }

  const built = buildDeploySpec(app, state, { strict: true });
  if (built.error) return { message: built.error, field: built.field || "preview" };
  return null;
}

function buildDeploySpec(app, state, { strict = false } = {}) {
  const defaults = app.defaults;
  const version = findVersion(app, state.versionRef);
  const name = appText(state.name, 128) || app.id;
  const { rawEnv, renderedEnv, context } = buildEnvRenderContext(state, name);
  const envMeta = new Map();
  for (const row of state.env) {
    const key = appText(row.key, 128);
    if (key && Object.prototype.hasOwnProperty.call(rawEnv, key)) envMeta.set(key, row);
  }

  const renderToken = (token, label) => {
    const rendered = renderTemplate(token, context);
    if (strict) {
      const missing = unresolvedPlaceholder(rendered);
      if (missing) return { error: `Variável não definida para ${label}: ${missing}`, field: "preview" };
    }
    return { value: rendered };
  };

  const command = [];
  for (const token of defaults.command) {
    const res = renderToken(token, "comando");
    if (res.error) return res;
    command.push(res.value);
  }
  const entrypoint = [];
  for (const token of defaults.entrypoint) {
    const res = renderToken(token, "entrypoint");
    if (res.error) return res;
    entrypoint.push(res.value);
  }

  const ports = state.ports.map((port) => ({
    host_ip: appText(port.host_ip, 64),
    host_port: appText(port.host_port, 8),
    container_port: appText(port.container_port, 8),
    protocol: appText(port.protocol, 8).toLowerCase() || "tcp",
  }));

  const volumes = [];
  for (const volume of state.volumes) {
    const type = ["bind", "volume", "tmpfs"].includes(volume.type) ? volume.type : "volume";
    const targetRes = renderToken(volume.target, "volume");
    if (targetRes.error) return targetRes;
    const item = {
      type,
      source: "",
      target: targetRes.value,
      read_only: Boolean(volume.read_only),
    };
    if (type === "tmpfs") {
      item.tmpfs_options = appText(volume.tmpfs_options, 1024);
    } else if (appText(volume.source, 4096)) {
      const sourceRes = renderToken(volume.source, "volume");
      if (sourceRes.error) return sourceRes;
      item.source = sourceRes.value;
    }
    volumes.push(item);
  }

  const healthcheck = clone(defaults.healthcheck);
  if (healthcheck.enabled) {
    const res = renderToken(healthcheck.command, "healthcheck");
    if (res.error) return res;
    healthcheck.command = res.value;
  }

  const spec = {
    name,
    image: version.reference,
    command,
    entrypoint,
    restart_policy: ["no", "always", "unless-stopped", "on-failure"].includes(state.restartPolicy)
      ? state.restartPolicy
      : "unless-stopped",
    interactive: defaults.interactive,
    tty: defaults.tty,
    start: Boolean(state.start),
    platform: "",
    pull_policy: "",
    env: renderedEnv,
    labels: {
      "dockpilot.app": app.id,
      "dockpilot.app.version": version.tag,
    },
    ports,
    volumes,
    cap_add: clone(defaults.cap_add),
    sysctls: clone(defaults.sysctls),
    healthcheck,
  };
  return { spec, version, renderedEnv, envMeta };
}

function maskSpecForPreview(spec, state) {
  const secretValues = new Set();
  const secretKeys = new Set();
  for (const row of state.env) {
    const key = appText(row.key, 128);
    if (!key) continue;
    if (row.secret || isSecretName(key)) {
      secretKeys.add(key);
      const raw = appValue(row.value, 32768);
      if (raw) secretValues.add(raw);
      const rendered = spec.env && Object.prototype.hasOwnProperty.call(spec.env, key) ? String(spec.env[key] ?? "") : "";
      if (rendered) secretValues.add(rendered);
    }
  }
  for (const [key, value] of Object.entries(spec.env || {})) {
    if (isSecretName(key)) {
      secretKeys.add(key);
      if (value) secretValues.add(String(value));
    }
  }
  const orderedSecrets = [...secretValues].filter(Boolean).sort((a, b) => b.length - a.length);
  const maskString = (value) => {
    let text = String(value ?? "");
    for (const secret of orderedSecrets) {
      if (secret && text.includes(secret)) text = text.split(secret).join(SECRET_MASK);
    }
    return text;
  };
  const masked = clone(spec);
  masked.env = {};
  for (const [key, value] of Object.entries(spec.env || {})) {
    masked.env[key] = secretKeys.has(key) || isSecretName(key) ? SECRET_MASK : maskString(value);
  }
  masked.labels = {};
  for (const [key, value] of Object.entries(spec.labels || {})) {
    masked.labels[key] = isSecretName(key) ? SECRET_MASK : maskString(value);
  }
  masked.command = (spec.command || []).map(maskString);
  masked.entrypoint = (spec.entrypoint || []).map(maskString);
  if (masked.healthcheck && masked.healthcheck.enabled) {
    masked.healthcheck.command = maskString(masked.healthcheck.command);
  }
  masked.volumes = (masked.volumes || []).map((volume) => ({
    ...volume,
    source: maskString(volume.source),
    target: maskString(volume.target),
  }));
  return masked;
}

/* --------------------------------------------------------------------------
   Modal de detalhes
   -------------------------------------------------------------------------- */
function installedBadgeHtml(installed) {
  if (!installed || !installed.length) return "";
  const running = installed.some((container) => container.state === "running");
  if (running) {
    return `<span class="badge badge-running apps-installed-badge"><span class="dot"></span> Em execução</span>`;
  }
  return `<span class="badge badge-blue apps-installed-badge">${icon("box", 12)} Implantado</span>`;
}

function detailEnvValueHtml(entry) {
  if (entry.secret) {
    if (entry.value) return `<code class="app-detail-mask">${esc(SECRET_MASK)}</code>`;
    if (entry.generate && entry.required) return `<span class="app-detail-auto">${icon("sparkles", 12)} Gerado automaticamente no deploy</span>`;
    if (entry.generate) return `<span class="hint">Opcional — pode ser gerado no deploy</span>`;
    return `<span class="hint">Definido no deploy</span>`;
  }
  if (!entry.value) return `<span class="hint">—</span>`;
  return `<code>${esc(entry.value)}</code>`;
}

function openAppDetailsModal(app, options = {}) {
  const { installed = [], onDeploy = null, onOpenContainer = null } = options;
  let current = app;
  let selectedRef = (app.versions.find((v) => v.recommended) || app.versions[0]).reference;
  let loading = false;
  let requestSeq = 0;

  const modal = openModal({
    title: app.name,
    subtitle: `${app.category_label} · ${app.publisher}`,
    iconName: app.icon,
    size: "modal-xl",
    className: "app-details-modal",
    body: `<div class="loading-block"><span class="spinner"></span> Carregando detalhes…</div>`,
    footer: `<button type="button" class="btn btn-ghost" data-modal-close>Fechar</button>
      <button type="button" class="btn btn-secondary" data-details-action="copy-ref">${icon("copy", 14)} Copiar referência</button>
      <button type="button" class="btn btn-primary" data-details-action="deploy">${icon("rocket", 14)} Implantar</button>`,
  });

  const footer = modal.foot;
  const copyBtn = footer.querySelector('[data-details-action="copy-ref"]');
  const deployBtn = footer.querySelector('[data-details-action="deploy"]');

  function selectedVersion() {
    return current.versions.find((v) => v.reference === selectedRef)
      || current.versions.find((v) => v.recommended)
      || current.versions[0];
  }

  function renderError(error) {
    modal.body.innerHTML = `
      ${errorPanel(error?.message || "Falha ao carregar detalhes do aplicativo.", error?.hint || "")}
      <div class="apps-detail-retry">
        <button type="button" class="btn btn-secondary" data-details-action="retry">${icon("refresh-cw", 15)} Tentar novamente</button>
      </div>`;
  }

  function renderDetails() {
    const item = current;
    const version = selectedVersion();
    const versionsHtml = item.versions.map((entry, idx) => {
      const selected = entry.reference === version.reference;
      return `<button type="button" class="app-detail-version${selected ? " is-selected" : ""}" data-detail-version="${idx}" aria-pressed="${selected ? "true" : "false"}">
        <span class="app-detail-version-main">
          <strong>${esc(entry.label || entry.tag)}</strong>
          <code>${esc(entry.reference)}</code>
        </span>
        <span class="app-detail-version-meta">
          ${entry.recommended ? '<span class="badge badge-accent">Recomendada</span>' : ""}
          <span>${esc(entry.size || "—")}</span>
        </span>
      </button>`;
    }).join("");

    const envHtml = item.defaults.env.length
      ? item.defaults.env.map((entry) => `
        <div class="app-detail-env">
          <div class="app-detail-env-head">
            <code>${esc(entry.key)}</code>
            <span>${esc(entry.label)}</span>
            ${entry.required ? '<span class="badge badge-amber">Obrigatória</span>' : ""}
            ${entry.secret ? '<span class="badge badge-neutral">Segredo</span>' : ""}
          </div>
          <div class="app-detail-env-value">${detailEnvValueHtml(entry)}</div>
          ${entry.hint ? `<div class="hint">${esc(entry.hint)}</div>` : ""}
        </div>`).join("")
      : `<p class="hint">Este aplicativo não exige variáveis de ambiente.</p>`;

    const portsHtml = item.defaults.ports.length
      ? item.defaults.ports.map((port) => `
        <div class="app-detail-row">
          <span>${esc(port.label)}</span>
          <code>${esc(port.host_port || "aleatória")}:${esc(port.container_port)}/${esc(port.protocol)}</code>
        </div>`).join("")
      : `<p class="hint">Nenhuma porta publicada por padrão.</p>`;

    const volumesHtml = item.defaults.volumes.length
      ? item.defaults.volumes.map((volume) => `
        <div class="app-detail-row">
          <span>${esc(volume.description || volume.target)}</span>
          <code>${esc(volume.source || "(anônimo)")}:${esc(volume.target)}${volume.read_only ? ":ro" : ""}</code>
        </div>`).join("")
      : `<p class="hint">Nenhum volume configurado por padrão.</p>`;

    const installedHtml = installed.length
      ? installed.map((container) => `
        <button type="button" class="app-installed-row" data-details-container="${esc(container.name)}">
          <span class="app-installed-name">${esc(container.name)}</span>
          <span class="badge ${container.state === "running" ? "badge-running" : "badge-slate"}">${esc(container.state || "—")}</span>
          ${icon("arrow-right", 13)}
        </button>`).join("")
      : `<p class="hint">Nenhum container deste aplicativo foi encontrado.</p>`;

    const notesHtml = item.notes.length
      ? `<ul class="app-detail-notes">${item.notes.map((note) => `<li>${icon("info", 13)} <span>${esc(note)}</span></li>`).join("")}</ul>`
      : "";

    modal.body.innerHTML = `
      <div class="modal-stack app-details">
        <div class="app-details-hero app-tone-${esc(item.tone)}">
          <div class="app-details-icon">${icon(item.icon, 24)}</div>
          <div class="app-details-main">
            <div class="app-details-title-row">
              <h2>${esc(item.name)}</h2>
              ${item.official ? `<span class="badge badge-accent">${icon("shield-check", 12)} Oficial</span>` : ""}
              ${item.verified ? `<span class="badge badge-blue">${icon("check", 12)} Verificado</span>` : ""}
              ${installedBadgeHtml(installed)}
            </div>
            <p>${esc(item.description)}</p>
            <div class="app-details-meta">
              <span>${icon("layers", 13)} ${esc(item.repository)}</span>
              <span>${icon("tag", 13)} ${esc(version.reference)}</span>
              <span>${icon("hard-drive", 13)} ${esc(version.size || item.size)}</span>
              <span>${icon("box", 13)} ${esc(item.publisher)}</span>
            </div>
          </div>
        </div>
        ${item.tags.length ? `<div class="app-detail-tags">${item.tags.slice(0, 12).map((tag) => `<span class="chip">${esc(tag)}</span>`).join("")}</div>` : ""}
        <div class="app-detail-grid">
          <section class="app-detail-section">
            <h3>Versões disponíveis</h3>
            <div class="app-detail-versions">${versionsHtml}</div>
          </section>
          <section class="app-detail-section">
            <h3>Containers implantados</h3>
            <div class="app-detail-installed">${installedHtml}</div>
          </section>
          <section class="app-detail-section">
            <h3>Variáveis de ambiente</h3>
            <div class="app-detail-envs">${envHtml}</div>
          </section>
          <section class="app-detail-section">
            <h3>Portas</h3>
            <div class="app-detail-rows">${portsHtml}</div>
            <h3 class="app-detail-subtitle">Volumes</h3>
            <div class="app-detail-rows">${volumesHtml}</div>
          </section>
        </div>
        ${notesHtml}
        <div class="preview-note">
          ${icon("shield-check", 14)}
          Segredos são gerados no navegador e nunca são salvos no histórico local. A pré-visualização do deploy mascara valores sensíveis.
        </div>
      </div>`;

    modal.body.querySelectorAll("[data-detail-version]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.dataset.detailVersion);
        const entry = current.versions[idx];
        if (!entry) return;
        selectedRef = entry.reference;
        renderDetails();
        modal.body.querySelector(`[data-detail-version="${idx}"]`)?.focus({ preventScroll: true });
      });
    });
  }

  async function load() {
    if (loading) return;
    loading = true;
    const seq = ++requestSeq;
    modal.body.innerHTML = `<div class="loading-block"><span class="spinner"></span> Carregando detalhes…</div>`;
    try {
      const data = await api.apps.get(app.id);
      if (modal.closed || seq !== requestSeq) return;
      const full = sanitizeAppItem(data);
      if (!full) throw new Error("Resposta inválida do catálogo de aplicativos.");
      current = full;
      if (!full.versions.some((v) => v.reference === selectedRef)) {
        selectedRef = (full.versions.find((v) => v.recommended) || full.versions[0]).reference;
      }
      renderDetails();
    } catch (error) {
      if (modal.closed || seq !== requestSeq) return;
      renderError(error);
    } finally {
      loading = false;
    }
  }

  modal.body.addEventListener("click", (event) => {
    const retry = event.target.closest('[data-details-action="retry"]');
    if (retry) {
      load();
      return;
    }
    const containerBtn = event.target.closest("[data-details-container]");
    if (containerBtn && modal.body.contains(containerBtn)) {
      const name = containerBtn.dataset.detailsContainer || "";
      if (name && typeof onOpenContainer === "function") {
        modal.close();
        onOpenContainer(name);
      }
    }
  });

  copyBtn?.addEventListener("click", () => {
    const version = selectedVersion();
    if (version?.reference) copyWithToast(version.reference, "Referência copiada.");
  });
  deployBtn?.addEventListener("click", () => {
    const version = selectedVersion();
    if (typeof onDeploy === "function") {
      const item = current;
      const ref = version.reference;
      modal.close();
      onDeploy(item, ref);
    }
  });

  load();
  return modal;
}

/* --------------------------------------------------------------------------
   Modal de implantação
   -------------------------------------------------------------------------- */
function openDeployModal(app, options = {}) {
  const {
    containers = [],
    initialVersionRef = "",
    onDeployed = null,
  } = options;
  const existingNames = new Set(containers.map((container) => container.name));
  const recommended = app.versions.find((v) => v.recommended) || app.versions[0];
  const chosenVersion = app.versions.find((v) => v.reference === initialVersionRef) || recommended;

  const state = {
    name: uniqueContainerName(app.id, existingNames),
    versionRef: chosenVersion.reference,
    restartPolicy: app.defaults.restart_policy || "unless-stopped",
    start: true,
    env: app.defaults.env.map((entry) => {
      const auto = Boolean(entry.generate && entry.required);
      return {
        ...entry,
        value: auto ? generateSecretValue(entry.key) : entry.value,
        revealed: false,
        custom: false,
      };
    }),
    ports: app.defaults.ports.map((port) => ({ ...port })),
    volumes: app.defaults.volumes.map((volume) => ({ ...volume, tmpfs_options: volume.tmpfs_options || "" })),
  };
  let previewTab = "command";
  let deploying = false;

  const modal = openModal({
    title: `Implantar ${app.name}`,
    subtitle: `${chosenVersion.reference} · configure e revise antes de criar`,
    iconName: app.icon,
    size: "modal-xl",
    className: "app-deploy-modal",
    body: `
      <div class="modal-stack app-deploy">
        <div class="js-deploy-alert"></div>
        <div class="app-deploy-layout">
          <div class="app-deploy-form">
            <section class="app-deploy-section">
              <div class="app-deploy-section-head">
                <h3>${icon("sliders", 15)} Básico</h3>
                <span class="hint">Nome, versão e política de reinício</span>
              </div>
              <div class="form-grid">
                <div class="field">
                  <label for="deploy-name">Nome do container <span class="req">*</span></label>
                  <input id="deploy-name" class="input mono" data-deploy-field="name" value="${esc(state.name)}" maxlength="128" autocomplete="off" spellcheck="false">
                  <div class="hint">Nome único no Docker. Sugerimos um nome livre automaticamente.</div>
                </div>
                <div class="field">
                  <label for="deploy-version">Versão</label>
                  <select id="deploy-version" class="select" data-deploy-field="versionRef">
                    ${app.versions.map((v) => `<option value="${esc(v.reference)}"${v.reference === state.versionRef ? " selected" : ""}>${esc(v.label || v.tag)} · ${esc(v.reference)}</option>`).join("")}
                  </select>
                </div>
                <div class="field">
                  <label for="deploy-restart">Política de reinício</label>
                  <select id="deploy-restart" class="select" data-deploy-field="restartPolicy">
                    ${RESTART_POLICIES.map(([value, label]) => `<option value="${esc(value)}"${value === state.restartPolicy ? " selected" : ""}>${esc(label)}</option>`).join("")}
                  </select>
                </div>
                <label class="switch app-deploy-start">
                  <input type="checkbox" id="deploy-start" data-deploy-field="start"${state.start ? " checked" : ""}>
                  <span class="switch-track"></span>
                  <span class="switch-text"><strong>Iniciar após criar</strong><span>Executa <code>docker start</code> logo após a criação.</span></span>
                </label>
              </div>
            </section>

            <section class="app-deploy-section">
              <div class="app-deploy-section-head">
                <h3>${icon("tag", 15)} Variáveis de ambiente</h3>
                <button type="button" class="btn btn-secondary btn-sm" data-deploy-action="add-env">${icon("plus", 13)} Adicionar variável</button>
              </div>
              <div class="app-deploy-env-list" id="deploy-env"></div>
            </section>

            <section class="app-deploy-section">
              <div class="app-deploy-section-head">
                <h3>${icon("globe", 15)} Portas</h3>
                <button type="button" class="btn btn-secondary btn-sm" data-deploy-action="add-port">${icon("plus", 13)} Adicionar porta</button>
              </div>
              <div class="app-deploy-ports" id="deploy-ports"></div>
            </section>

            <section class="app-deploy-section">
              <div class="app-deploy-section-head">
                <h3>${icon("hard-drive", 15)} Volumes</h3>
                <button type="button" class="btn btn-secondary btn-sm" data-deploy-action="add-volume">${icon("plus", 13)} Adicionar volume</button>
              </div>
              <div class="app-deploy-volumes" id="deploy-volumes"></div>
            </section>

            ${app.notes.length ? `
              <section class="app-deploy-section">
                <div class="app-deploy-section-head"><h3>${icon("info", 15)} Notas do aplicativo</h3></div>
                <ul class="app-deploy-notes">${app.notes.map((note) => `<li>${esc(note)}</li>`).join("")}</ul>
              </section>` : ""}
          </div>

          <aside class="app-deploy-preview">
            <div class="preview-card app-deploy-preview-card">
              <div class="preview-head">
                <div>
                  <div class="eyebrow">Pré-visualização</div>
                  <strong class="app-deploy-preview-title">Configuração do container</strong>
                </div>
                <div class="app-deploy-preview-tools">
                  <div class="app-preview-tabs" role="tablist" aria-label="Formato da pré-visualização">
                    <button type="button" class="app-preview-tab active" data-deploy-action="preview-tab" data-preview-tab="command" role="tab" aria-selected="true">Comando</button>
                    <button type="button" class="app-preview-tab" data-deploy-action="preview-tab" data-preview-tab="json" role="tab" aria-selected="false">JSON</button>
                  </div>
                  <button type="button" class="btn-icon btn-icon-sm" data-deploy-action="copy-preview" title="Copiar pré-visualização" aria-label="Copiar pré-visualização">${icon("copy", 14)}</button>
                </div>
              </div>
              <pre class="code-preview app-deploy-code" id="deploy-preview-code" aria-live="polite"></pre>
              <div class="preview-note app-deploy-preview-note">
                ${icon("shield-check", 13)}
                <span class="js-deploy-preview-note"></span>
              </div>
            </div>
          </aside>
        </div>
      </div>`,
    footer: `<button type="button" class="btn btn-ghost" data-modal-close>Cancelar</button>
      <button type="button" class="btn btn-primary" id="deploy-submit">${icon("rocket", 15)} Implantar agora</button>`,
  });

  const alertBox = modal.body.querySelector(".js-deploy-alert");
  const envList = modal.body.querySelector("#deploy-env");
  const portsList = modal.body.querySelector("#deploy-ports");
  const volumesList = modal.body.querySelector("#deploy-volumes");
  const previewCode = modal.body.querySelector("#deploy-preview-code");
  const previewNote = modal.body.querySelector(".js-deploy-preview-note");
  const submit = modal.foot.querySelector("#deploy-submit");

  function renderEnvList() {
    envList.innerHTML = state.env.map((row, i) => {
      const secret = row.secret || isSecretName(row.key);
      const inputType = secret && !row.revealed ? "password" : "text";
      const keyField = row.custom
        ? `<input class="input mono" data-deploy-env-field="key" data-env-index="${i}" data-deploy-field="env:${i}:key" value="${esc(row.key)}" placeholder="NOME_DA_VARIAVEL" autocomplete="off" spellcheck="false" aria-label="Nome da variável ${i + 1}">`
        : `<code class="app-deploy-env-key">${esc(row.key)}</code>`;
      const generateBtn = row.generate
        ? `<button type="button" class="btn-icon btn-icon-sm" data-deploy-action="generate-secret" data-env-index="${i}" title="Gerar novo valor" aria-label="Gerar novo valor para ${esc(row.key)}">${icon("sparkles", 14)}</button>`
        : "";
      const revealBtn = secret
        ? `<button type="button" class="btn-icon btn-icon-sm" data-deploy-action="toggle-secret" data-env-index="${i}" title="${row.revealed ? "Ocultar valor" : "Revelar valor"}" aria-label="${row.revealed ? "Ocultar valor" : "Revelar valor"} de ${esc(row.key)}" aria-pressed="${row.revealed ? "true" : "false"}">${icon(row.revealed ? "eye-off" : "eye", 14)}</button>`
        : "";
      const removeBtn = row.custom
        ? `<button type="button" class="btn-icon btn-icon-sm danger" data-deploy-action="remove-env" data-env-index="${i}" title="Remover variável" aria-label="Remover variável ${i + 1}">${icon("trash", 14)}</button>`
        : "";
      return `<div class="app-deploy-env-row${row.custom ? " is-custom" : ""}" data-env-row="${i}">
        <div class="app-deploy-env-main">
          <div class="app-deploy-env-label">
            ${keyField}
            ${row.custom ? "" : `<span>${esc(row.label)}</span>`}
            ${row.required ? '<span class="badge badge-amber">Obrigatória</span>' : ""}
            ${secret ? '<span class="badge badge-neutral">Segredo</span>' : ""}
          </div>
          <div class="app-deploy-env-input">
            <input class="input mono" type="${inputType}" data-deploy-env-field="value" data-env-index="${i}" data-deploy-field="env:${i}:value" value="${esc(row.value)}" placeholder="${row.custom ? "valor" : (row.generate ? "gerado automaticamente" : "valor")}" autocomplete="off" spellcheck="false" aria-label="Valor de ${esc(row.key || `variável ${i + 1}`)}">
            ${generateBtn}
            ${revealBtn}
            ${removeBtn}
          </div>
          ${row.hint ? `<div class="hint">${esc(row.hint)}</div>` : ""}
        </div>
      </div>`;
    }).join("") || `<div class="repeater-empty">Nenhuma variável configurada. Use “Adicionar variável” para incluir uma.</div>`;
  }

  function renderPortsList() {
    portsList.innerHTML = state.ports.map((port, i) => `
      <div class="app-deploy-port-row" data-port-row="${i}">
        <input class="input mono" data-deploy-port-field="host_ip" data-port-index="${i}" data-deploy-field="ports:${i}:host_ip" value="${esc(port.host_ip)}" placeholder="IP (opcional)" autocomplete="off" spellcheck="false" aria-label="IP do host da porta ${i + 1}">
        <input class="input mono" data-deploy-port-field="host_port" data-port-index="${i}" data-deploy-field="ports:${i}:host_port" value="${esc(port.host_port)}" placeholder="Porta host" inputmode="numeric" autocomplete="off" spellcheck="false" aria-label="Porta do host ${i + 1}">
        <input class="input mono" data-deploy-port-field="container_port" data-port-index="${i}" data-deploy-field="ports:${i}:container_port" value="${esc(port.container_port)}" placeholder="Porta container" inputmode="numeric" autocomplete="off" spellcheck="false" aria-label="Porta do container ${i + 1}">
        <select class="select" data-deploy-port-field="protocol" data-port-index="${i}" data-deploy-field="ports:${i}:protocol" aria-label="Protocolo da porta ${i + 1}">
          ${["tcp", "udp", "sctp"].map((proto) => `<option value="${proto}"${port.protocol === proto ? " selected" : ""}>${proto.toUpperCase()}</option>`).join("")}
        </select>
        <button type="button" class="btn-icon btn-icon-sm danger" data-deploy-action="remove-port" data-port-index="${i}" title="Remover porta" aria-label="Remover porta ${i + 1}">${icon("trash", 14)}</button>
      </div>`).join("") || `<div class="repeater-empty">Nenhuma porta publicada. Use “Adicionar porta” para expor um serviço.</div>`;
  }

  function renderVolumesList() {
    volumesList.innerHTML = state.volumes.map((volume, i) => {
      const isTmpfs = volume.type === "tmpfs";
      const isBind = volume.type === "bind";
      const sourcePlaceholder = isBind ? "/caminho/no/host" : (isTmpfs ? "opções tmpfs abaixo" : "volume-nomeado (opcional)");
      return `<div class="app-deploy-volume-row" data-volume-row="${i}">
        <select class="select" data-deploy-volume-field="type" data-volume-index="${i}" data-deploy-field="volumes:${i}:type" aria-label="Tipo do volume ${i + 1}">
          ${[["volume", "Volume"], ["bind", "Bind"], ["tmpfs", "Tmpfs"]].map(([value, label]) => `<option value="${value}"${volume.type === value ? " selected" : ""}>${label}</option>`).join("")}
        </select>
        <input class="input mono" data-deploy-volume-field="source" data-volume-index="${i}" data-deploy-field="volumes:${i}:source" value="${esc(isTmpfs ? "" : volume.source)}" placeholder="${esc(sourcePlaceholder)}" autocomplete="off" spellcheck="false" aria-label="Origem do volume ${i + 1}"${isTmpfs ? " disabled" : ""}>
        <input class="input mono" data-deploy-volume-field="target" data-volume-index="${i}" data-deploy-field="volumes:${i}:target" value="${esc(volume.target)}" placeholder="/destino" autocomplete="off" spellcheck="false" aria-label="Destino do volume ${i + 1}">
        <label class="check-inline app-deploy-ro" title="Montar somente leitura">
          <input type="checkbox" data-deploy-volume-field="read_only" data-volume-index="${i}"${volume.read_only ? " checked" : ""}>
          <span>RO</span>
        </label>
        <button type="button" class="btn-icon btn-icon-sm danger" data-deploy-action="remove-volume" data-volume-index="${i}" title="Remover volume" aria-label="Remover volume ${i + 1}">${icon("trash", 14)}</button>
        ${isTmpfs ? `<input class="input mono app-deploy-tmpfs" data-deploy-volume-field="tmpfs_options" data-volume-index="${i}" data-deploy-field="volumes:${i}:tmpfs_options" value="${esc(volume.tmpfs_options || "")}" placeholder="Opções tmpfs (ex.: size=64m,noexec)" autocomplete="off" spellcheck="false" aria-label="Opções tmpfs do volume ${i + 1}">` : ""}
      </div>`;
    }).join("") || `<div class="repeater-empty">Nenhum volume configurado. Use “Adicionar volume” para persistir dados.</div>`;
  }

  function renderPreview() {
    const built = buildDeploySpec(app, state, { strict: false });
    const spec = built.spec || {};
    const masked = maskSpecForPreview(spec, state);
    const text = previewTab === "json"
      ? JSON.stringify(masked, null, 2)
      : previewCommandText({ spec: masked });
    previewCode.textContent = text;
    if (previewNote) {
      previewNote.textContent = state.start
        ? "Valores sensíveis são mascarados aqui e não são salvos no histórico local. O container será criado e iniciado."
        : "Valores sensíveis são mascarados aqui e não são salvos no histórico local. O container será criado parado.";
    }
    modal.body.querySelectorAll("[data-preview-tab]").forEach((btn) => {
      const active = btn.dataset.previewTab === previewTab;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", String(active));
    });
  }

  function refreshAll() {
    renderEnvList();
    renderPortsList();
    renderVolumesList();
    renderPreview();
  }

  function focusField(field) {
    if (!field) return;
    const target = Array.from(modal.body.querySelectorAll("[data-deploy-field]"))
      .find((el) => el.dataset.deployField === field);
    if (target) {
      target.focus({ preventScroll: true });
      target.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }

  function applyFieldUpdate(target) {
    if (target.matches("[data-deploy-env-field]")) {
      const idx = Number(target.dataset.envIndex);
      const row = state.env[idx];
      if (!row) return;
      const field = target.dataset.deployEnvField;
      if (field === "key") row.key = target.value;
      else if (field === "value") {
        row.value = target.value;
        if (row.masked) row.masked = false;
      }
      renderPreview();
      return;
    }
    if (target.matches("[data-deploy-port-field]")) {
      const idx = Number(target.dataset.portIndex);
      const port = state.ports[idx];
      if (!port) return;
      port[target.dataset.deployPortField] = target.value;
      renderPreview();
      return;
    }
    if (target.matches("[data-deploy-volume-field]")) {
      const idx = Number(target.dataset.volumeIndex);
      const volume = state.volumes[idx];
      if (!volume) return;
      const field = target.dataset.deployVolumeField;
      if (field === "type") {
        volume.type = target.value;
        if (volume.type === "tmpfs") volume.source = "";
        else volume.tmpfs_options = "";
        renderVolumesList();
      } else if (field === "read_only") {
        volume.read_only = target.checked;
      } else {
        volume[field] = target.value;
      }
      renderPreview();
      return;
    }
    if (target.matches("[data-deploy-field]")) {
      const field = target.dataset.deployField;
      if (field === "name") state.name = target.value;
      else if (field === "versionRef") state.versionRef = target.value;
      else if (field === "restartPolicy") state.restartPolicy = target.value;
      else if (field === "start") state.start = target.checked;
      renderPreview();
    }
  }

  modal.body.addEventListener("input", (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    applyFieldUpdate(target);
  });

  modal.body.addEventListener("change", (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    applyFieldUpdate(target);
  });

  modal.body.addEventListener("click", (event) => {
    const btn = event.target.closest("[data-deploy-action]");
    if (!btn || !modal.body.contains(btn)) return;
    const action = btn.dataset.deployAction;
    if (action === "add-env") {
      state.env.push({
        key: "",
        label: "Variável adicional",
        value: "",
        required: false,
        secret: false,
        generate: false,
        hint: "",
        revealed: false,
        custom: true,
      });
      renderEnvList();
      renderPreview();
      const rows = envList.querySelectorAll("[data-env-row]");
      rows[rows.length - 1]?.querySelector('[data-deploy-env-field="key"]')?.focus();
      return;
    }
    if (action === "remove-env") {
      const idx = Number(btn.dataset.envIndex);
      if (Number.isInteger(idx) && idx >= 0 && idx < state.env.length) {
        state.env.splice(idx, 1);
        renderEnvList();
        renderPreview();
      }
      return;
    }
    if (action === "toggle-secret") {
      const idx = Number(btn.dataset.envIndex);
      const row = state.env[idx];
      if (!row) return;
      row.revealed = !row.revealed;
      renderEnvList();
      renderPreview();
      return;
    }
    if (action === "generate-secret") {
      const idx = Number(btn.dataset.envIndex);
      const row = state.env[idx];
      if (!row) return;
      row.value = generateSecretValue(row.key);
      row.revealed = true;
      renderEnvList();
      renderPreview();
      return;
    }
    if (action === "add-port") {
      state.ports.push({ host_ip: "", host_port: "", container_port: "", protocol: "tcp", label: "Personalizada" });
      renderPortsList();
      renderPreview();
      const rows = portsList.querySelectorAll("[data-port-row]");
      rows[rows.length - 1]?.querySelector('[data-deploy-port-field="container_port"]')?.focus();
      return;
    }
    if (action === "remove-port") {
      const idx = Number(btn.dataset.portIndex);
      if (Number.isInteger(idx) && idx >= 0 && idx < state.ports.length) {
        state.ports.splice(idx, 1);
        renderPortsList();
        renderPreview();
      }
      return;
    }
    if (action === "add-volume") {
      state.volumes.push({
        type: "volume",
        source: "",
        target: "",
        read_only: false,
        description: "Personalizado",
        tmpfs_options: "",
      });
      renderVolumesList();
      renderPreview();
      const rows = volumesList.querySelectorAll("[data-volume-row]");
      rows[rows.length - 1]?.querySelector('[data-deploy-volume-field="target"]')?.focus();
      return;
    }
    if (action === "remove-volume") {
      const idx = Number(btn.dataset.volumeIndex);
      if (Number.isInteger(idx) && idx >= 0 && idx < state.volumes.length) {
        state.volumes.splice(idx, 1);
        renderVolumesList();
        renderPreview();
      }
      return;
    }
    if (action === "preview-tab") {
      const tab = btn.dataset.previewTab === "json" ? "json" : "command";
      previewTab = tab;
      renderPreview();
      return;
    }
    if (action === "copy-preview") {
      const text = previewCode.textContent || "";
      if (text) copyWithToast(text, "Pré-visualização copiada.");
    }
  });

  async function deploy() {
    if (deploying) return;
    showInlineAlert(alertBox, "");
    const problem = validateDeployState(app, state);
    if (problem) {
      showInlineAlert(alertBox, problem.message, "error");
      focusField(problem.field);
      return;
    }
    const built = buildDeploySpec(app, state, { strict: true });
    if (built.error) {
      showInlineAlert(alertBox, built.error, "error");
      return;
    }
    const spec = built.spec;
    const version = built.version;
    deploying = true;
    modal.setDismissible(false);
    setButtonLoading(submit, true, "Implantando…");
    try {
      const payload = {
        spec,
        terminal: { shell: "", init_commands: [], env: {}, working_dir: "", run_init: true },
      };
      const res = await api.containers.create(payload);
      const containerName = appText(res?.name, 128) || spec.name;
      recordDeployment({
        appId: app.id,
        containerName,
        reference: version.reference,
        version: version.tag,
        deployedAt: new Date().toISOString(),
      });
      modal.close();
      toast(res?.message || `Aplicativo '${app.name}' implantado com sucesso.`, "success");
      if (typeof onDeployed === "function") await onDeployed({ app, version, containerName, result: res });
    } catch (error) {
      deploying = false;
      modal.setDismissible(true);
      setButtonLoading(submit, false);
      showInlineAlert(alertBox, error?.message || "Falha ao implantar o aplicativo.", "error", error?.hint || "");
    }
  }

  submit.addEventListener("click", deploy);
  refreshAll();
  setTimeout(() => modal.body.querySelector("#deploy-name")?.focus(), 100);
  return modal;
}

/* --------------------------------------------------------------------------
   Página do catálogo
   -------------------------------------------------------------------------- */
export async function appsPage(ctx) {
  ensureAppCatalogStyles();

  const pageEl = document.createElement("div");
  pageEl.className = "page apps-page";
  ctx.view.replaceChildren(pageEl);

  let destroyed = false;
  let loading = false;
  let requestSeq = 0;
  let query = typeof ctx.query?.q === "string" ? ctx.query.q.slice(0, 120) : "";
  let category = typeof ctx.query?.category === "string" ? ctx.query.category.toLowerCase() : "all";
  let apps = [];
  let categories = APP_CATEGORY_FALLBACK.map((entry) => ({ ...entry, count: 0 }));
  let containers = [];
  let deployments = loadDeployments();
  let installedMap = new Map();
  let loadFailed = false;
  let loadError = null;
  let lastUpdated = "";

  pageEl.innerHTML = `
    <div class="page-head">
      <div class="page-head-main">
        <div class="eyebrow">Catálogo</div>
        <h1 class="page-title">Aplicações</h1>
        <p class="page-sub">Implante aplicativos prontos com portas, volumes e variáveis configurados — os segredos são gerados no seu navegador.</p>
      </div>
      <div class="page-actions">
        <button type="button" class="btn btn-secondary" data-apps-action="refresh">${icon("refresh-cw", 16)} <span>Atualizar</span></button>
        <a href="#/containers" class="btn btn-primary">${icon("box", 16)} Ver containers</a>
      </div>
    </div>

    <section class="apps-hero card">
      <div class="apps-hero-main">
        <div class="apps-hero-icon">${icon("sparkles", 22)}</div>
        <div>
          <strong>52 aplicativos prontos em 8 categorias</strong>
          <p>Escolha um app, ajuste nome, versão, portas e volumes, e veja o comando Docker antes de implantar.</p>
        </div>
      </div>
      <div class="apps-hero-stats" id="apps-stats"></div>
    </section>

    <div class="toolbar apps-toolbar">
      <label class="search-box">
        ${icon("search", 16)}
        <input type="search" id="apps-search" placeholder="Buscar por nome, categoria, imagem ou variável…" autocomplete="off" spellcheck="false" aria-label="Buscar aplicativos" value="${esc(query)}">
        <button type="button" class="search-clear${query ? "" : " hidden"}" id="apps-search-clear" aria-label="Limpar busca">${icon("x", 14)}</button>
      </label>
      <div class="chips apps-category-chips" id="apps-categories" role="group" aria-label="Filtrar por categoria"></div>
      <span class="toolbar-spacer"></span>
      <span class="hint" id="apps-updated"></span>
    </div>

    <div class="js-apps-alert"></div>
    <div id="apps-content">
      <div class="loading-block"><span class="spinner"></span> Carregando catálogo de aplicações…</div>
    </div>
  `;

  const $ = (selector) => pageEl.querySelector(selector);
  const searchInput = $("#apps-search");
  const clearBtn = $("#apps-search-clear");
  const categoriesEl = $("#apps-categories");
  const contentEl = $("#apps-content");
  const alertEl = pageEl.querySelector(".js-apps-alert");
  const updatedEl = $("#apps-updated");
  const statsEl = $("#apps-stats");

  if (!APP_CATEGORY_FALLBACK.some((entry) => entry.id === category)) category = "all";

  function foldHaystack(item) {
    return foldText([
      item.id,
      item.name,
      item.repository,
      item.reference,
      item.category_label,
      item.description,
      item.publisher,
      ...item.tags,
      ...item.notes,
      ...item.versions.map((v) => `${v.tag} ${v.reference} ${v.label}`),
      ...item.defaults.env.map((e) => `${e.key} ${e.label}`),
    ].join(" "));
  }

  function filteredApps() {
    const terms = foldText(query).split(/\s+/).filter(Boolean);
    return apps.filter((item) => {
      if (category !== "all" && item.category !== category) return false;
      if (!terms.length) return true;
      const haystack = foldHaystack(item);
      return terms.every((term) => haystack.includes(term));
    });
  }

  function categoryById(id) {
    return categories.find((entry) => entry.id === id) || APP_CATEGORY_FALLBACK.find((entry) => entry.id === id) || null;
  }

  function renderStats() {
    const installedApps = apps.filter((item) => (installedMap.get(item.id) || []).length > 0).length;
    const running = apps.reduce((count, item) => count + (installedMap.get(item.id) || []).filter((c) => c.state === "running").length, 0);
    const installedContainers = apps.reduce((count, item) => count + (installedMap.get(item.id) || []).length, 0);
    statsEl.innerHTML = `
      <div class="apps-hero-stat"><strong>${esc(String(apps.length))}</strong><span>aplicativos</span></div>
      <div class="apps-hero-stat"><strong>${esc(String(categories.length))}</strong><span>categorias</span></div>
      <div class="apps-hero-stat"><strong>${esc(String(installedApps))}</strong><span>implantados</span></div>
      <div class="apps-hero-stat"><strong>${esc(String(running))}</strong><span>em execução</span></div>`;
    statsEl.title = `${installedContainers} container(s) associado(s) ao catálogo`;
  }

  function renderCategories() {
    const total = apps.length;
    const counts = new Map(categories.map((entry) => [entry.id, apps.filter((item) => item.category === entry.id).length]));
    const all = [{ id: "all", label: "Todas", icon: "layers", tone: "amber", count: total }, ...categories.map((entry) => ({ ...entry, count: counts.get(entry.id) || 0 }))];
    categoriesEl.innerHTML = all.map((entry) => {
      const active = category === entry.id;
      return `<button type="button" class="chip apps-category-chip${active ? " active" : ""}" data-apps-category="${esc(entry.id)}" aria-pressed="${active ? "true" : "false"}">
        ${icon(entry.icon, 14)} <span>${esc(entry.label)}</span>
        <span class="chip-count">${esc(String(entry.count))}</span>
      </button>`;
    }).join("");
  }

  function appCardHtml(item) {
    const installed = installedMap.get(item.id) || [];
    const recommended = item.versions.find((v) => v.recommended) || item.versions[0];
    const tagsHtml = item.tags.slice(0, 3).map((tag) => `<span class="app-card-tag">${esc(tag)}</span>`).join("");
    const versionCount = item.versions.length;
    return `<article class="app-card app-tone-${esc(item.tone)}" data-app-card="${esc(item.id)}">
      <div class="app-card-head">
        <div class="app-card-icon">${icon(item.icon, 20)}</div>
        <div class="app-card-heading">
          <div class="app-card-title-row">
            <h3>${esc(item.name)}</h3>
            ${installedBadgeHtml(installed)}
          </div>
          <div class="app-card-publisher">${esc(item.publisher)}${item.official ? " · Oficial" : ""}${item.verified ? " · Verificado" : ""}</div>
        </div>
      </div>
      <p class="app-card-desc">${esc(item.description)}</p>
      <div class="app-card-ref-row">
        <code class="app-card-ref" title="${esc(recommended.reference)}">${esc(recommended.reference)}</code>
        <span class="app-card-size">${esc(item.size || recommended.size || "—")}</span>
      </div>
      <div class="app-card-meta">
        <span class="app-card-category app-tone-${esc(item.category_tone)}">${esc(item.category_label)}</span>
        <span>${esc(String(versionCount))} ${versionCount === 1 ? "versão" : "versões"}</span>
        ${installed.length ? `<span class="app-card-installed-count">${esc(String(installed.length))} container${installed.length === 1 ? "" : "s"}</span>` : ""}
      </div>
      ${tagsHtml ? `<div class="app-card-tags">${tagsHtml}</div>` : ""}
      <div class="app-card-actions">
        <button type="button" class="btn btn-secondary btn-sm" data-apps-action="details" data-app-id="${esc(item.id)}">${icon("info", 14)} Detalhes</button>
        <button type="button" class="btn-icon btn-icon-sm" data-apps-action="copy-ref" data-app-id="${esc(item.id)}" title="Copiar referência" aria-label="Copiar referência de ${esc(item.name)}">${icon("copy", 14)}</button>
        <button type="button" class="btn btn-primary btn-sm" data-apps-action="deploy" data-app-id="${esc(item.id)}">${icon("rocket", 14)} Implantar</button>
      </div>
    </article>`;
  }

  function renderContent() {
    if (loading && !apps.length) {
      contentEl.innerHTML = `<div class="loading-block"><span class="spinner"></span> Carregando catálogo de aplicações…</div>`;
      return;
    }
    if (loadFailed && !apps.length) {
      contentEl.innerHTML = `
        ${errorPanel(loadError?.message || "Falha ao carregar o catálogo de aplicações.", loadError?.hint || "Verifique a conexão com o servidor do DockPilot.")}
        <div class="apps-retry"><button type="button" class="btn btn-secondary" data-apps-action="retry">${icon("refresh-cw", 15)} Tentar novamente</button></div>`;
      return;
    }
    if (!apps.length) {
      contentEl.innerHTML = emptyState({
        iconName: "sparkles",
        title: "Catálogo vazio",
        text: "Nenhum aplicativo foi retornado pelo catálogo.",
      });
      return;
    }
    const filtered = filteredApps();
    if (!filtered.length) {
      contentEl.innerHTML = `
        ${emptyState({
          iconName: "search",
          title: "Nenhum aplicativo encontrado",
          text: "Tente outro termo de busca ou selecione outra categoria.",
        })}
        <div class="apps-retry"><button type="button" class="btn btn-secondary" data-apps-action="clear-filters">${icon("x", 15)} Limpar filtros</button></div>`;
      return;
    }
    const order = categories.map((entry) => entry.id);
    const groups = [];
    for (const id of order) {
      if (category !== "all" && id !== category) continue;
      const items = filtered.filter((item) => item.category === id);
      if (items.length) groups.push({ category: categoryById(id) || { id, label: id, description: "", icon: "box", tone: "slate" }, items });
    }
    contentEl.innerHTML = groups.map((group) => `
      <section class="apps-section" data-apps-section="${esc(group.category.id)}">
        <div class="apps-section-head">
          <div class="apps-section-title">
            <span class="apps-section-icon app-tone-${esc(group.category.tone)}">${icon(group.category.icon, 17)}</span>
            <div>
              <h2>${esc(group.category.label)} <span class="apps-section-count">${esc(String(group.items.length))}</span></h2>
              <p>${esc(group.category.description || "")}</p>
            </div>
          </div>
        </div>
        <div class="apps-grid">${group.items.map(appCardHtml).join("")}</div>
      </section>`).join("");
  }

  function renderAll() {
    renderStats();
    renderCategories();
    renderContent();
    updatedEl.textContent = lastUpdated ? `Atualizado às ${lastUpdated}` : "";
  }

  function setUpdated() {
    try {
      lastUpdated = new Intl.DateTimeFormat("pt-BR", { hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(new Date());
    } catch {
      lastUpdated = "";
    }
  }

  function findApp(id) {
    return apps.find((item) => item.id === id) || null;
  }

  async function refreshAfterDeploy() {
    try {
      await ctx.refreshChrome();
    } catch { /* ignore */ }
    await loadData(true);
  }

  async function loadData(silent = false, { deferIfOverlay = false } = {}) {
    const seq = ++requestSeq;
    if (!silent) {
      loading = true;
      loadFailed = false;
      renderContent();
    }
    try {
      const [catalogData, containersData] = await Promise.all([
        api.apps.list(),
        api.containers.list().catch(() => null),
      ]);
      if (destroyed || seq !== requestSeq || !ctx.isCurrent()) return;
      if (deferIfOverlay && hasOpenOverlay()) return false;
      const payload = sanitizeCatalogPayload(catalogData);
      apps = payload.items;
      categories = payload.categories;
      if (containersData !== null) containers = sanitizeContainers(containersData);
      deployments = loadDeployments();
      installedMap = computeInstalledMap(apps, containers, deployments);
      loadFailed = false;
      loadError = null;
      loading = false;
      setUpdated();
      renderAll();
      return true;
    } catch (error) {
      if (destroyed || seq !== requestSeq || !ctx.isCurrent()) return;
      if (deferIfOverlay && hasOpenOverlay()) return false;
      loading = false;
      if (silent && apps.length) {
        showInlineAlert(alertEl, error?.message || "Falha ao atualizar o catálogo.", "warning", error?.hint || "");
        return;
      }
      loadFailed = true;
      loadError = error;
      renderAll();
    }
  }

  function openDetails(app) {
    const installed = installedMap.get(app.id) || [];
    openAppDetailsModal(app, {
      installed,
      onDeploy: (fullApp, selectedRef) => openDeployModal(fullApp, {
        containers,
        initialVersionRef: selectedRef,
        onDeployed: refreshAfterDeploy,
      }),
      onOpenContainer: (name) => ctx.navigate(`/containers?open=${encodeURIComponent(name)}`),
    });
  }

  function openDeploy(app, initialVersionRef = "") {
    openDeployModal(app, {
      containers,
      initialVersionRef,
      onDeployed: refreshAfterDeploy,
    });
  }

  searchInput.addEventListener("input", () => {
    query = searchInput.value.slice(0, 120);
    clearBtn.classList.toggle("hidden", !query);
    renderContent();
  });

  clearBtn.addEventListener("click", () => {
    query = "";
    searchInput.value = "";
    clearBtn.classList.add("hidden");
    renderContent();
    searchInput.focus();
  });

  pageEl.addEventListener("click", async (event) => {
    const categoryBtn = event.target.closest("[data-apps-category]");
    if (categoryBtn && pageEl.contains(categoryBtn)) {
      const next = categoryBtn.dataset.appsCategory || "all";
      category = next === "all" || APP_CATEGORY_FALLBACK.some((entry) => entry.id === next) ? next : "all";
      renderCategories();
      renderContent();
      categoriesEl.querySelector(`[data-apps-category="${category}"]`)?.focus({ preventScroll: true });
      return;
    }
    const target = event.target.closest("[data-apps-action]");
    if (!target || !pageEl.contains(target)) return;
    const action = target.dataset.appsAction;
    if (action === "refresh") {
      setButtonLoading(target, true, "Atualizando…");
      try {
        showInlineAlert(alertEl, "");
        await ctx.refreshChrome();
        await loadData(false);
      } finally {
        setButtonLoading(target, false);
      }
      return;
    }
    if (action === "retry") {
      loadData(false);
      return;
    }
    if (action === "clear-filters") {
      query = "";
      category = "all";
      searchInput.value = "";
      clearBtn.classList.add("hidden");
      renderAll();
      searchInput.focus();
      return;
    }
    const app = findApp(target.dataset.appId || "");
    if (!app) return;
    if (action === "details") {
      openDetails(app);
      return;
    }
    if (action === "copy-ref") {
      const recommended = app.versions.find((v) => v.recommended) || app.versions[0];
      if (recommended?.reference) copyWithToast(recommended.reference, "Referência copiada.");
      return;
    }
    if (action === "deploy") {
      openDeploy(app);
    }
  });

  await loadData(false);

  return {
    silentRefresh: async () => {
      if (loading || destroyed) return;
      if (hasOpenOverlay()) return false;
      loading = true;
      try {
        return await loadData(true, { deferIfOverlay: true });
      } finally {
        loading = false;
      }
    },
    refresh: async () => {
      await loadData(true);
    },
    destroy: () => {
      requestSeq += 1;
      destroyed = true;
    },
  };
}
