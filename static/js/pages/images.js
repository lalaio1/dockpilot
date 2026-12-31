/* ==========================================================================
   DockPilot — página Imagens
   ========================================================================== */

import { api } from "../api.js";
import {
  icon,
  escapeHtml as esc,
  rawHtml,
  toast,
  toastApiError,
  setButtonLoading,
  openModal,
  openMenu,
  emptyState,
  errorPanel,
  showInlineAlert,
  copyWithToast,
  hasOpenOverlay,
} from "../ui.js";
import {
  formatBytes,
  parseDockerSize,
  truncateId,
  pluralize,
  safeInt,
  maskInspectData,
  joinArgs,
  isSecretName,
  SECRET_MASK,
  splitLines,
  formatDate,
  hasPythonWhitespace,
} from "../utils.js";

/* --------------------------------------------------------------------------
   Helpers da loja / classificação
   -------------------------------------------------------------------------- */
const STORE_CSS_HREF = "/static/css/image-store.css";
const STORE_CATEGORY_IDS = ["all", "windows", "linux", "outros"];
const STORE_TONES = new Set(["amber", "blue", "cyan", "green", "purple", "rose", "slate"]);
const STORE_OS_IDS = new Set(["windows", "linux", "multi"]);
const STORE_ICONS = new Set([
  "box", "layers", "terminal", "monitor", "globe", "zap", "wrench", "braces",
  "database", "rocket", "shield", "network", "sparkles", "clock", "cpu", "folder",
]);
const STORE_CATEGORY_FALLBACK = [
  { id: "windows", label: "Windows" },
  { id: "linux", label: "Linux" },
  { id: "outros", label: "Outros" },
];

/* --------------------------------------------------------------------------
   Build: histórico local, templates e sanitização
   -------------------------------------------------------------------------- */
const BUILD_HISTORY_KEY = "dockpilot:build-history:v1";
const BUILD_HISTORY_LIMIT = 8;
const BUILD_STAGE_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/;
const BUILD_NETWORK_RE = /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$/;
const BUILD_CACHE_TO_RE = /^[A-Za-z0-9_][A-Za-z0-9_./:=,@+-]{0,511}$/;
const BUILD_PLATFORM_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}(?:\/[A-Za-z0-9][A-Za-z0-9_.-]{0,63}){1,2}$/;
const BUILD_TEMPLATES = {
  node: {
    label: "Node",
    dockerfile: "Dockerfile",
    args: [["NODE_ENV", "production"]],
  },
  python: {
    label: "Python",
    dockerfile: "Dockerfile",
    args: [["PYTHONUNBUFFERED", "1"], ["PIP_NO_CACHE_DIR", "1"]],
  },
  go: {
    label: "Go",
    dockerfile: "Dockerfile",
    args: [["CGO_ENABLED", "0"], ["GOOS", "linux"]],
  },
  multistage: {
    label: "Multi-stage",
    dockerfile: "Dockerfile",
    target: "runtime",
    args: [["BUILDKIT_INLINE_CACHE", "1"]],
  },
};

const BUILD_CONTEXT_MAX_UPLOAD_BYTES = 64 * 1024 * 1024;
const BUILD_DOCKERFILE_MAX_BYTES = 256 * 1024;

function buildUtf8Bytes(value) {
  const text = String(value ?? "");
  if (typeof TextEncoder !== "undefined") return new TextEncoder().encode(text).length;
  return unescape(encodeURIComponent(text)).length;
}

function hasInvalidDockerfileControl(value) {
  for (const ch of String(value ?? "")) {
    if (ch === "\n" || ch === "\r" || ch === "\t") continue;
    const code = ch.codePointAt(0) ?? 0;
    if (code < 32 || code === 127) return true;
  }
  return false;
}

function buildLine(value, maxLen = 512) {
  return String(value ?? "").replace(/[\u0000-\u001f\u007f]/g, "").slice(0, maxLen);
}

function buildClean(value, maxLen = 512) {
  return buildLine(value, maxLen).trim();
}

function sanitizeBuildKv(raw, maxValueLen = 32768) {
  const out = {};
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return out;
  for (const [rawKey, rawValue] of Object.entries(raw).slice(0, 128)) {
    const key = buildClean(rawKey, 256);
    if (!key || key.includes("=")) continue;
    const value = buildLine(rawValue, maxValueLen);
    out[key] = isSecretName(key) && value !== "" ? SECRET_MASK : value;
  }
  return out;
}

function sanitizeBuildHistoryEntry(raw) {
  if (!raw || typeof raw !== "object") return null;
  const tag = buildClean(raw.tag, 512);
  const context = buildClean(raw.context, 4096);
  if (!tag || !context) return null;
  const extraHosts = Array.isArray(raw.extra_hosts)
    ? raw.extra_hosts.slice(0, 64).map((item) => buildClean(item, 512)).filter(Boolean)
    : [];
  const cacheFrom = Array.isArray(raw.cache_from)
    ? raw.cache_from.slice(0, 32).map((item) => buildClean(item, 512)).filter(Boolean)
    : [];
  return {
    tag,
    context,
    dockerfile: buildClean(raw.dockerfile, 4096),
    platform: buildClean(raw.platform, 128),
    no_cache: Boolean(raw.no_cache),
    pull: Boolean(raw.pull),
    target: buildClean(raw.target, 256),
    network: buildClean(raw.network, 128),
    extra_hosts: extraHosts,
    cache_from: cacheFrom,
    cache_to: buildClean(raw.cache_to, 512),
    no_cache_filter: buildClean(raw.no_cache_filter, 256),
    build_args: sanitizeBuildKv(raw.build_args, 32768),
    labels: sanitizeBuildKv(raw.labels, 4096),
    createdAt: buildClean(raw.createdAt, 64),
  };
}

function loadBuildHistory() {
  try {
    if (typeof window === "undefined" || !window.localStorage) return [];
    const parsed = JSON.parse(window.localStorage.getItem(BUILD_HISTORY_KEY) || "[]");
    if (!Array.isArray(parsed)) return [];
    return parsed
      .slice(0, BUILD_HISTORY_LIMIT)
      .map(sanitizeBuildHistoryEntry)
      .filter(Boolean);
  } catch {
    return [];
  }
}

function saveBuildHistory(list) {
  try {
    if (typeof window === "undefined" || !window.localStorage) return;
    window.localStorage.setItem(BUILD_HISTORY_KEY, JSON.stringify(list.slice(0, BUILD_HISTORY_LIMIT)));
  } catch { /* localStorage indisponível ou cheio */ }
}

function recordBuildHistory(entry) {
  const clean = sanitizeBuildHistoryEntry(entry);
  if (!clean) return [];
  const list = loadBuildHistory().filter((item) => !(item.tag === clean.tag && item.context === clean.context));
  list.unshift(clean);
  const next = list.slice(0, BUILD_HISTORY_LIMIT);
  saveBuildHistory(next);
  return next;
}

function buildPreviewValue(key, value) {
  const text = String(value ?? "");
  if (text && isSecretName(key)) return SECRET_MASK;
  return text;
}

function buildKvRowHtml(key = "", value = "", maxValueLen = 4096) {
  return `<div class="build-kv-row" data-build-kv-row>
    <input class="input mono" data-build-kv-field="key" placeholder="NOME" value="${esc(key)}" maxlength="256" autocomplete="off" spellcheck="false" aria-label="Nome">
    <input class="input mono" data-build-kv-field="value" placeholder="valor" value="${esc(value)}" maxlength="${esc(String(maxValueLen))}" autocomplete="off" spellcheck="false" aria-label="Valor">
    <button type="button" class="btn-icon btn-icon-sm danger" data-build-action="remove-kv" title="Remover linha" aria-label="Remover linha">${icon("trash", 14)}</button>
  </div>`;
}

/** Carrega o CSS próprio da tela de imagens/loja (same-origin, compatível com a CSP). */
function ensureImageStoreStyles() {
  if (typeof document === "undefined" || !document.head) return;
  if (document.querySelector("link[data-image-store-css]")) return;
  const already = Array.from(document.querySelectorAll('link[rel="stylesheet"]'))
    .some((link) => link.getAttribute("href") === STORE_CSS_HREF);
  if (already) return;
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.setAttribute("href", STORE_CSS_HREF);
  link.dataset.imageStoreCss = "true";
  document.head.appendChild(link);
}

/** Normaliza referências Docker para comparação (minúsculas, sem registry padrão nem prefixo library/). */
function normalizeRef(value) {
  let ref = String(value ?? "").trim().toLowerCase();
  if (!ref) return "";
  ref = ref.replace(/^(docker\.io|index\.docker\.io)\//, "");
  if (ref.startsWith("library/")) ref = ref.slice("library/".length);
  return ref;
}

/** Busca sem acento e sem diferenciar maiúsculas/minúsculas. */
function foldText(value) {
  return String(value ?? "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();
}

/** Converte datas do Docker (ex.: "2024-05-02 10:20:30 +0000 UTC") em timestamp. */
function parseDockerDate(value) {
  const text = String(value ?? "").trim();
  if (!text) return 0;
  const match = text.match(/^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})(?:\.\d+)?\s*(?:([+-]\d{2})(\d{2}))?/);
  if (match) {
    const iso = `${match[1]}T${match[2]}${match[3] ? `${match[3]}:${match[4]}` : "Z"}`;
    const parsed = Date.parse(iso);
    if (Number.isFinite(parsed)) return parsed;
  }
  const fallback = Date.parse(text);
  return Number.isFinite(fallback) ? fallback : 0;
}

function storeText(value, maxLen = 600) {
  return String(value ?? "")
    .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g, "")
    .trim()
    .slice(0, maxLen);
}

function storeBool(value) {
  return value === true || value === 1 || value === "1" || value === "true";
}

function storeCategoryLabel(category) {
  if (category === "windows") return "Windows";
  if (category === "linux") return "Linux";
  if (category === "outros") return "Outros";
  return "Imagens";
}

function storeOsLabel(osId) {
  if (osId === "windows") return "Windows";
  if (osId === "multi") return "Multi-plataforma";
  return "Linux";
}

function sanitizeStoreItem(raw) {
  if (!raw || typeof raw !== "object") return null;
  const id = storeText(raw.id, 64).toLowerCase().replace(/[^a-z0-9_-]/g, "-").replace(/^-+|-+$/g, "");
  if (!id) return null;

  const category = storeText(raw.category, 24).toLowerCase();
  if (!["windows", "linux", "outros"].includes(category)) return null;

  const rawOs = storeText(raw.os, 16).toLowerCase();
  const osId = STORE_OS_IDS.has(rawOs) ? rawOs : (category === "windows" ? "windows" : "linux");

  const rawVersions = Array.isArray(raw.versions) ? raw.versions : [];
  const versions = [];
  const seenVersions = new Set();
  for (const entry of rawVersions) {
    if (versions.length >= 24) break;
    if (!entry || typeof entry !== "object") continue;
    const tag = storeText(entry.tag, 128);
    const reference = storeText(entry.reference, 512);
    if (!tag || !reference) continue;
    const key = reference.toLowerCase();
    if (seenVersions.has(key)) continue;
    seenVersions.add(key);
    versions.push({
      tag,
      reference,
      label: storeText(entry.label, 160) || reference,
      size: storeText(entry.size, 80) || "Tamanho variável",
      recommended: storeBool(entry.recommended),
    });
  }
  if (!versions.length) return null;
  if (!versions.some((v) => v.recommended)) versions[0].recommended = true;

  const tags = (Array.isArray(raw.tags) ? raw.tags : [])
    .slice(0, 30)
    .map((tag) => storeText(tag, 80))
    .filter(Boolean);
  const architectures = (Array.isArray(raw.architectures) ? raw.architectures : [])
    .slice(0, 16)
    .map((arch) => storeText(arch, 32))
    .filter(Boolean);
  const rawTone = storeText(raw.tone, 16).toLowerCase();
  const tone = STORE_TONES.has(rawTone) ? rawTone : "slate";
  const rawIcon = storeText(raw.icon, 32).toLowerCase().replace(/[^a-z0-9-]/g, "");
  const iconName = STORE_ICONS.has(rawIcon) ? rawIcon : "box";
  const rawCategoryTone = storeText(raw.category_tone, 16).toLowerCase();
  const categoryTone = STORE_TONES.has(rawCategoryTone) ? rawCategoryTone : "slate";
  const recommended = versions.find((v) => v.recommended) || versions[0];

  return {
    id,
    name: storeText(raw.name, 80) || id,
    repository: storeText(raw.repository, 256),
    reference: storeText(raw.reference, 512) || recommended.reference,
    category,
    category_label: storeText(raw.category_label, 40) || storeCategoryLabel(category),
    category_tone: categoryTone,
    os: osId,
    os_label: storeText(raw.os_label, 40) || storeOsLabel(osId),
    description: storeText(raw.description, 640),
    tags,
    versions,
    size: storeText(raw.size, 80) || recommended.size,
    official: storeBool(raw.official),
    verified: storeBool(raw.verified),
    publisher: storeText(raw.publisher, 120) || "Comunidade",
    icon: iconName,
    tone,
    architectures,
    platform_note: storeText(raw.platform_note, 400),
    example_command: storeText(raw.example_command, 400),
  };
}

function sanitizeStorePayload(data) {
  const root = data && typeof data === "object" ? data : {};
  const items = [];
  const seenIds = new Set();
  const rawItems = Array.isArray(root.items) ? root.items : [];
  for (const raw of rawItems) {
    if (items.length >= 200) break;
    const item = sanitizeStoreItem(raw);
    if (!item || seenIds.has(item.id)) continue;
    seenIds.add(item.id);
    items.push(item);
  }
  const rawCategories = Array.isArray(root.categories) ? root.categories : [];
  const categories = STORE_CATEGORY_FALLBACK.map((fallback) => {
    const raw = rawCategories.find((c) => c && c.id === fallback.id) || {};
    return {
      id: fallback.id,
      label: storeText(raw.label, 40) || fallback.label,
      count: items.filter((item) => item.category === fallback.id).length,
    };
  });
  return {
    items,
    categories,
    meta: {
      version: storeText(root.version, 32),
    },
  };
}

export async function imagesPage(ctx) {
  ensureImageStoreStyles();

  const pageEl = document.createElement("div");
  pageEl.className = "page images-page";
  ctx.view.replaceChildren(pageEl);

  let destroyed = false;
  let loading = false;
  let requestSeq = 0;
  let query = "";
  let statusFilter = "all";
  let sortMode = "name";
  let images = [];
  let loadFailed = false;
  let loadError = null;

  /* Estado da loja */
  let storeItems = [];
  let storeCategories = STORE_CATEGORY_FALLBACK.map((c) => ({ ...c, count: 0 }));
  let storeMeta = { version: "" };
  let storeLoaded = false;
  let storeLoading = false;
  let storeFailed = false;
  let storeError = null;
  let storeRequestSeq = 0;
  let storeQuery = "";
  let storeCategory = "all";
  let storeLocalOnly = false;
  const storeVersionChoice = new Map();
  let localRefs = new Set();
  let catalogRefIndex = new Map();
  let catalogRepoIndex = new Map();
  let storeItemById = new Map();
  const pullingRefs = new Set();

  const initialTab = (ctx.query?.tab === "loja" || ctx.query?.tab === "store") ? "store" : "local";
  let activeTab = initialTab;

  pageEl.innerHTML = `
    <div class="page-head">
      <div class="page-head-main">
        <div class="eyebrow">Gerenciar</div>
        <h1 class="page-title">Imagens</h1>
        <p class="page-sub">Baixe, construa, inspecione e execute comandos com suas imagens locais — ou explore o catálogo curado por sistema operacional na loja de imagens.</p>
      </div>
      <div class="page-actions">
        <button type="button" class="btn btn-secondary" data-action="refresh">${icon("refresh-cw", 16)} <span>Atualizar</span></button>
        <button type="button" class="btn btn-secondary" data-action="build">${icon("wrench", 16)} Construir</button>
        <button type="button" class="btn btn-primary" data-action="pull">${icon("download", 16)} Puxar imagem</button>
      </div>
    </div>

    <div class="images-tabs" id="images-tabs" role="tablist" aria-label="Seções de imagens">
      <button type="button" class="images-tab active" id="tab-local" role="tab" data-tab="local" aria-selected="true" aria-controls="panel-local" tabindex="0">
        ${icon("hard-drive", 15)} <span>Minhas imagens</span> <span class="images-tab-count" id="tab-local-count">0</span>
      </button>
      <button type="button" class="images-tab" id="tab-store" role="tab" data-tab="store" aria-selected="false" aria-controls="panel-store" tabindex="-1">
        ${icon("sparkles", 15)} <span>Loja de imagens</span> <span class="images-tab-count" id="tab-store-count">—</span>
      </button>
    </div>

    <section class="images-panel" id="panel-local" role="tabpanel" aria-labelledby="tab-local" tabindex="0">
      <div class="toolbar images-local-toolbar">
        <label class="search-box">
          ${icon("search", 16)}
          <input type="search" id="images-search" placeholder="Buscar por nome, tag ou ID…" autocomplete="off" spellcheck="false" aria-label="Buscar imagens locais">
          <button type="button" class="search-clear hidden" id="images-search-clear" aria-label="Limpar busca">${icon("x", 14)}</button>
        </label>
        <span class="toolbar-spacer"></span>
        <select id="images-sort" class="input images-sort-select" aria-label="Ordenar imagens">
          <option value="name">Nome (A–Z)</option>
          <option value="size_desc">Maior tamanho</option>
          <option value="size_asc">Menor tamanho</option>
          <option value="created_desc">Mais recentes</option>
          <option value="containers_desc">Mais usadas</option>
        </select>
        <button type="button" class="btn btn-danger-soft btn-sm" data-action="prune">${icon("eraser", 15)} Limpar não utilizadas</button>
      </div>
      <div class="toolbar images-local-toolbar">
        <div class="images-filter-chips" role="group" aria-label="Filtrar imagens por uso">
          <button type="button" class="chip active" data-action="filter-status" data-status="all" aria-pressed="true">Todas <span class="chip-count" data-count="all">0</span></button>
          <button type="button" class="chip" data-action="filter-status" data-status="used" aria-pressed="false">Em uso <span class="chip-count" data-count="used">0</span></button>
          <button type="button" class="chip" data-action="filter-status" data-status="unused" aria-pressed="false">Ociosas <span class="chip-count" data-count="unused">0</span></button>
          <button type="button" class="chip" data-action="filter-status" data-status="dangling" aria-pressed="false">Dangling <span class="chip-count" data-count="dangling">0</span></button>
        </div>
      </div>
      <div class="js-images-alert"></div>
      <div id="images-stats"></div>
      <div id="images-content">
        <div class="loading-block"><span class="spinner"></span> Carregando imagens…</div>
      </div>
    </section>

    <section class="images-panel" id="panel-store" role="tabpanel" aria-labelledby="tab-store" tabindex="0" hidden>
      <div class="js-store-alert"></div>
      <div id="store-stream-panels" class="image-stream-stack"></div>
      <div id="store-hero"></div>
      <div class="store-toolbar">
        <label class="search-box">
          ${icon("search", 16)}
          <input type="search" id="store-search" placeholder="Buscar por nome, descrição, tag ou publicador…" autocomplete="off" spellcheck="false" aria-label="Buscar imagens na loja">
          <button type="button" class="search-clear hidden" id="store-search-clear" aria-label="Limpar busca da loja">${icon("x", 14)}</button>
        </label>
        <div class="store-chips" id="store-category-chips" role="group" aria-label="Filtrar por sistema operacional"></div>
        <span class="store-chip-sep" aria-hidden="true"></span>
        <button type="button" class="chip" id="store-local-only" data-store-action="toggle-local" aria-pressed="false">${icon("check-circle", 14)} Já baixadas</button>
      </div>
      <div id="store-content">
        <div class="loading-block"><span class="spinner"></span> Carregando catálogo da loja…</div>
      </div>
    </section>
  `;

  const $ = (sel) => pageEl.querySelector(sel);
  const searchInput = $("#images-search");
  const clearBtn = $("#images-search-clear");
  const sortSelect = $("#images-sort");
  const statsEl = $("#images-stats");
  const contentEl = $("#images-content");
  const alertEl = pageEl.querySelector(".js-images-alert");
  const tabsEl = $("#images-tabs");
  const tabLocalBtn = $("#tab-local");
  const tabStoreBtn = $("#tab-store");
  const tabLocalCount = $("#tab-local-count");
  const tabStoreCount = $("#tab-store-count");
  const localPanel = $("#panel-local");
  const storePanel = $("#panel-store");
  const storeAlertEl = pageEl.querySelector(".js-store-alert");
  const storeStreamPanelsEl = $("#store-stream-panels");
  const heroEl = $("#store-hero");
  const categoryChipsEl = $("#store-category-chips");
  const storeContentEl = $("#store-content");
  const storeSearchInput = $("#store-search");
  const storeClearBtn = $("#store-search-clear");
  const storeLocalToggle = $("#store-local-only");

  if (typeof ctx.query?.q === "string" && ctx.query.q.trim()) {
    query = ctx.query.q.trim().slice(0, 120);
    searchInput.value = query;
    clearBtn.classList.remove("hidden");
  }

  /* ---------------------------------------------------------------------- */
  /* Referências locais e índices do catálogo                               */
  /* ---------------------------------------------------------------------- */
  function isRefLocal(ref) {
    const key = normalizeRef(ref);
    return Boolean(key) && localRefs.has(key);
  }

  function rebuildLocalRefs() {
    const next = new Set();
    for (const img of images) {
      if (!img || img.dangling) continue;
      const key = normalizeRef(img.reference);
      if (key) next.add(key);
    }
    localRefs = next;
  }

  function rebuildCatalogIndexes() {
    catalogRefIndex = new Map();
    catalogRepoIndex = new Map();
    storeItemById = new Map();
    for (const item of storeItems) {
      storeItemById.set(item.id, item);
      const repoKey = normalizeRef(item.repository);
      if (repoKey) catalogRepoIndex.set(repoKey, item);
      for (const version of item.versions) {
        const key = normalizeRef(version.reference);
        if (key) catalogRefIndex.set(key, { item, version });
      }
    }
  }

  function selectedStoreVersion(item) {
    if (!item || !Array.isArray(item.versions) || !item.versions.length) {
      return { tag: "", reference: "", label: "", size: "" };
    }
    const chosen = storeVersionChoice.get(item.id);
    if (chosen) {
      const found = item.versions.find((v) => v.reference === chosen);
      if (found) return found;
    }
    return item.versions.find((v) => v.recommended) || item.versions[0];
  }

  function localVersionsOf(item) {
    return item.versions.filter((v) => isRefLocal(v.reference));
  }

  function isItemLocal(item) {
    return item.versions.some((v) => isRefLocal(v.reference));
  }

  function localCatalogCount() {
    if (!storeItems.length) return 0;
    return storeItems.reduce((count, item) => count + (isItemLocal(item) ? 1 : 0), 0);
  }

  function pullKey(reference) {
    return normalizeRef(reference) || String(reference ?? "").trim();
  }

  function isStreamUnavailableError(error) {
    const status = Number(error?.status || 0);
    return status === 404 || status === 405 || status === 415 || status === 501;
  }

  function createAbortError() {
    if (typeof DOMException === "function") {
      return new DOMException("Operação cancelada.", "AbortError");
    }
    const error = new Error("Operação cancelada.");
    error.name = "AbortError";
    return error;
  }

  function createImageStreamPanel(host, { label = "Progresso", onCancel = null } = {}) {
    if (!host) return null;
    const panel = document.createElement("div");
    panel.className = "image-stream-panel";
    panel.innerHTML = `
      <div class="image-stream-head">
        <div class="image-stream-heading">
          <span class="spinner spinner-sm image-stream-spinner"></span>
          <strong class="image-stream-label"></strong>
          <span class="image-stream-status">Iniciando…</span>
        </div>
        <div class="image-stream-meta">
          <span class="image-stream-count">0 linhas</span>
          <span class="image-stream-timer">0s</span>
          <button type="button" class="btn btn-secondary btn-sm image-stream-cancel">Cancelar</button>
        </div>
      </div>
      <pre class="image-stream-log" aria-live="polite"></pre>
    `;
    host.appendChild(panel);
    const labelEl = panel.querySelector(".image-stream-label");
    const statusEl = panel.querySelector(".image-stream-status");
    const countEl = panel.querySelector(".image-stream-count");
    const timerEl = panel.querySelector(".image-stream-timer");
    const logEl = panel.querySelector(".image-stream-log");
    const cancelBtn = panel.querySelector(".image-stream-cancel");
    if (labelEl) labelEl.textContent = label;
    let lineCount = 0;
    let finished = false;
    const startedAt = Date.now();
    const formatElapsed = (seconds) => {
      const total = Math.max(0, Math.floor(seconds));
      if (total < 60) return `${total}s`;
      return `${Math.floor(total / 60)}m ${String(total % 60).padStart(2, "0")}s`;
    };
    const updateTimer = () => {
      if (timerEl) timerEl.textContent = formatElapsed((Date.now() - startedAt) / 1000);
    };
    const timerId = setInterval(updateTimer, 1000);
    updateTimer();
    const stopTimer = () => {
      if (timerId) clearInterval(timerId);
      updateTimer();
    };
    const updateCount = () => {
      if (countEl) countEl.textContent = `${lineCount} ${lineCount === 1 ? "linha" : "linhas"}`;
    };
    cancelBtn?.addEventListener("click", () => {
      if (cancelBtn.disabled) return;
      cancelBtn.disabled = true;
      cancelBtn.textContent = "Cancelando…";
      if (statusEl) statusEl.textContent = "Cancelando…";
      onCancel?.();
    });
    return {
      panel,
      setStatus(text) {
        if (statusEl) statusEl.textContent = String(text ?? "");
      },
      append(line) {
        const text = String(line ?? "").replace(/\r/g, "");
        if (!text || !logEl) return;
        lineCount += 1;
        updateCount();
        const current = logEl.textContent || "";
        const next = current ? `${current}\n${text}` : text;
        logEl.textContent = next.length > 120000 ? next.slice(next.length - 120000) : next;
        logEl.scrollTop = logEl.scrollHeight;
      },
      finish() {
        if (finished) return;
        finished = true;
        stopTimer();
        const spinner = panel.querySelector(".image-stream-spinner");
        if (spinner) spinner.remove();
        cancelBtn?.remove();
      },
      remove() {
        finished = true;
        stopTimer();
        panel.remove();
      },
    };
  }

  function streamProgressHandler(progressUi, { statusText = "Em execução…", onProgress = null } = {}) {
    let progressEvents = 0;
    return (event) => {
      const line = event?.line ?? event?.text ?? "";
      const text = String(line || "");
      if (text.trim()) {
        progressEvents += 1;
        progressUi?.setStatus(`${statusText} · ${progressEvents} ${progressEvents === 1 ? "evento" : "eventos"}`);
      }
      progressUi?.append(text);
      onProgress?.(event);
    };
  }

  function imageOsInfo(img) {
    if (!img || img.dangling) return null;
    const refKey = normalizeRef(img.reference);
    const hit = refKey ? catalogRefIndex.get(refKey) : null;
    if (hit) return { os: hit.item.os, label: hit.item.os_label };
    const repoKey = img.repository && img.repository !== "<none>" ? normalizeRef(img.repository) : "";
    const repoHit = repoKey ? catalogRepoIndex.get(repoKey) : null;
    if (repoHit) return { os: repoHit.os, label: repoHit.os_label };

    const raw = `${img.repository || ""}:${img.tag || ""}`.toLowerCase();
    if (raw.includes("mcr.microsoft.com/windows/") || raw.includes("dotnet/framework")) {
      return { os: "windows", label: "Windows" };
    }
    if (raw.includes("mcr.microsoft.com/powershell")) {
      return { os: "multi", label: "Multi-plataforma" };
    }
    return null;
  }

  function osBadgeHtml(osInfo) {
    if (!osInfo) return "";
    const cls = osInfo.os === "windows" ? "os-windows" : osInfo.os === "multi" ? "os-multi" : "os-linux";
    const iconName = osInfo.os === "windows" ? "monitor" : osInfo.os === "multi" ? "globe" : "terminal";
    const label = osInfo.label || storeOsLabel(osInfo.os);
    return `<span class="badge store-os-badge ${cls}" title="Sistema operacional: ${esc(label)}">${icon(iconName, 11)} ${esc(label)}</span>`;
  }

  /* ---------------------------------------------------------------------- */
  /* Abas                                                                   */
  /* ---------------------------------------------------------------------- */
  function updateTabs() {
    if (tabLocalCount) {
      tabLocalCount.textContent = (loadFailed && !images.length) ? "—" : String(images.length);
    }
    if (tabStoreCount) {
      tabStoreCount.textContent = storeLoaded ? String(storeItems.length) : (storeLoading ? "…" : "—");
    }
  }

  function setActiveTab(tab, { focus = false } = {}) {
    const next = tab === "store" ? "store" : "local";
    activeTab = next;
    const isStore = next === "store";
    for (const [btn, selected] of [[tabLocalBtn, !isStore], [tabStoreBtn, isStore]]) {
      if (!btn) continue;
      btn.classList.toggle("active", selected);
      btn.setAttribute("aria-selected", String(selected));
      btn.tabIndex = selected ? 0 : -1;
    }
    if (localPanel) localPanel.hidden = isStore;
    if (storePanel) storePanel.hidden = !isStore;
    if (focus) {
      (isStore ? tabStoreBtn : tabLocalBtn)?.focus();
    }
    if (isStore) {
      renderStore();
      if (!storeLoaded && !storeLoading) loadStore();
    }
  }

  /* ---------------------------------------------------------------------- */
  /* Lista local                                                            */
  /* ---------------------------------------------------------------------- */
  function localImageCounts() {
    const counts = { all: images.length, used: 0, unused: 0, dangling: 0 };
    for (const img of images) {
      const used = (Number.parseInt(img.containers, 10) || 0) > 0;
      if (used) counts.used += 1;
      if (img.dangling) counts.dangling += 1;
      if (!used && !img.dangling) counts.unused += 1;
    }
    return counts;
  }

  function updateFilterChips() {
    const counts = localImageCounts();
    pageEl.querySelectorAll('[data-action="filter-status"]').forEach((chip) => {
      const status = chip.dataset.status || "all";
      const countEl = chip.querySelector("[data-count]");
      if (countEl) countEl.textContent = String(counts[status] ?? 0);
      const active = status === statusFilter;
      chip.classList.toggle("active", active);
      chip.setAttribute("aria-pressed", String(active));
    });
  }

  function renderStats() {
    const counts = localImageCounts();
    const totalSize = images.reduce((sum, img) => sum + parseDockerSize(img.size), 0);
    const catalogLocal = localCatalogCount();
    statsEl.innerHTML = `
      <div class="stat-strip images-stat-strip">
        <div class="mini-stat">
          <div class="stat-icon blue">${icon("layers", 17)}</div>
          <div><strong>${esc(String(images.length))}</strong><span>imagem(ns) local(is)</span></div>
        </div>
        <div class="mini-stat">
          <div class="stat-icon purple">${icon("hard-drive", 17)}</div>
          <div><strong>${esc(formatBytes(totalSize))}</strong><span>tamanho total aproximado</span></div>
        </div>
        <div class="mini-stat">
          <div class="stat-icon amber">${icon("tag", 17)}</div>
          <div><strong>${esc(String(counts.dangling))}</strong><span>sem tag (dangling)</span></div>
        </div>
        <button type="button" class="mini-stat mini-stat-link" data-action="open-store" title="Abrir a loja de imagens">
          <div class="stat-icon green">${icon("sparkles", 17)}</div>
          <div><strong>${esc(String(catalogLocal))}</strong><span>do catálogo já baixadas</span></div>
        </button>
      </div>`;
    updateFilterChips();
    updateTabs();
  }

  function matchesStatusFilter(img) {
    const used = (Number.parseInt(img.containers, 10) || 0) > 0;
    if (statusFilter === "used") return used;
    if (statusFilter === "dangling") return Boolean(img.dangling);
    if (statusFilter === "unused") return !used && !img.dangling;
    return true;
  }

  function visibleImages() {
    const terms = foldText(query).split(/\s+/).filter(Boolean);
    const filtered = images.filter((img) => {
      if (!matchesStatusFilter(img)) return false;
      if (!terms.length) return true;
      const osInfo = imageOsInfo(img);
      const haystack = foldText([
        img.reference,
        img.repository,
        img.tag,
        img.display_name,
        img.short_id,
        img.id,
        img.size,
        img.created_since,
        img.created_at,
        osInfo ? osInfo.label : "",
      ].filter(Boolean).join(" "));
      return terms.every((term) => haystack.includes(term));
    });
    const byName = (a, b) => String(a.display_name || a.reference || "")
      .localeCompare(String(b.display_name || b.reference || ""), "pt-BR", { numeric: true, sensitivity: "base" });
    const containersOf = (img) => Number.parseInt(img.containers, 10) || 0;
    return filtered.slice().sort((a, b) => {
      if (sortMode === "size_desc") return parseDockerSize(b.size) - parseDockerSize(a.size) || byName(a, b);
      if (sortMode === "size_asc") return parseDockerSize(a.size) - parseDockerSize(b.size) || byName(a, b);
      if (sortMode === "created_desc") return parseDockerDate(b.created_at) - parseDockerDate(a.created_at) || byName(a, b);
      if (sortMode === "containers_desc") return containersOf(b) - containersOf(a) || byName(a, b);
      return byName(a, b);
    });
  }

  function imageRowHtml(img) {
    const ref = esc(img.reference);
    const containers = Number.parseInt(img.containers, 10) || 0;
    const osInfo = imageOsInfo(img);
    return `
      <tr data-ref="${ref}">
        <td>
          <div class="cell-main">
            <div class="avatar avatar-image">${icon("layers", 17)}</div>
            <div style="min-width:0">
              <div class="cell-title mono" style="font-size:12.8px">${esc(img.display_name || img.reference)}</div>
              <div class="cell-sub">
                <span class="mono" title="${ref}">${esc(img.repository !== "<none>" ? img.repository : "imagem sem repositório")}${img.tag !== "<none>" ? `:${esc(img.tag)}` : ""}</span>
                ${osBadgeHtml(osInfo)}
                ${img.dangling ? `<span class="badge badge-amber">dangling</span>` : ""}
                ${containers > 0 ? `<span class="badge badge-blue" title="Containers que usam esta imagem">${containers} container(s)</span>` : ""}
              </div>
            </div>
          </div>
        </td>
        <td><span class="mono" style="font-size:11.8px" title="${esc(img.id)}">${esc(img.short_id || truncateId(img.id))}</span></td>
        <td class="nowrap">${esc(img.size || "—")}</td>
        <td class="nowrap"><span class="dim">${esc(img.created_since || img.created_at || "—")}</span></td>
        <td class="col-actions">
          <div class="actions-inline">
            <button type="button" class="btn btn-secondary btn-sm" data-action="use" data-ref="${ref}" title="Criar um container usando esta imagem">${icon("plus", 13)} Usar</button>
            <button type="button" class="btn-icon btn-icon-sm accent" data-action="run" data-ref="${ref}" title="Executar comando com esta imagem">${icon("play", 14)}</button>
            ${!img.dangling ? `<button type="button" class="btn-icon btn-icon-sm" data-action="copy-ref" data-ref="${ref}" title="Copiar referência" aria-label="Copiar referência">${icon("copy", 14)}</button>` : ""}
            <button type="button" class="btn-icon btn-icon-sm" data-action="menu" data-ref="${ref}" title="Mais ações" aria-haspopup="menu">${icon("ellipsis", 16)}</button>
          </div>
        </td>
      </tr>`;
  }

  function renderTable() {
    if (loadFailed) {
      contentEl.innerHTML = errorPanel(loadError?.message || "Falha ao listar as imagens.", loadError?.hint || "Verifique se o Docker está em execução.");
      return;
    }
    if (!images.length) {
      contentEl.innerHTML = `
        <div class="card table-card">
          ${emptyState({
            iconName: "layers",
            title: "Nenhuma imagem local",
            text: "Baixe uma imagem de um registro (ex.: nginx:alpine), construa a partir de um Dockerfile ou explore o catálogo da loja.",
            actionHtml: rawHtml(`<div class="actions-inline" style="justify-content:center;flex-wrap:wrap"><button type="button" class="btn btn-primary" data-action="pull">${icon("download", 16)} Puxar imagem</button><button type="button" class="btn btn-secondary" data-action="open-store">${icon("sparkles", 16)} Abrir loja de imagens</button></div>`),
          })}
        </div>`;
      return;
    }
    const rows = visibleImages();
    const filtered = Boolean(query.trim()) || statusFilter !== "all";
    const body = rows.length
      ? `<div class="table-scroll-hint">${icon("arrow-right", 14)} <span>Deslize para o lado para ver mais colunas e ações</span></div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>Imagem</th>
                <th>ID</th>
                <th>Tamanho</th>
                <th>Criada</th>
                <th class="th-actions">Ações</th>
              </tr>
            </thead>
            <tbody>${rows.map(imageRowHtml).join("")}</tbody>
          </table>
        </div>`
      : emptyState({
          iconName: "search",
          title: "Nada corresponde aos filtros",
          text: "Tente outro termo de busca ou ajuste o filtro de uso.",
          actionHtml: rawHtml(`<button type="button" class="btn btn-secondary" data-action="clear-filters">${icon("x", 14)} Limpar filtros</button>`),
        });
    contentEl.innerHTML = `
      <div class="card table-card">
        ${body}
        <div class="table-footer">
          <span>${rows.length === images.length ? pluralize(images.length, "imagem", "imagens") : `${rows.length} de ${images.length} imagens`}</span>
          <span>Tamanho total: ${esc(formatBytes(images.reduce((sum, img) => sum + parseDockerSize(img.size), 0)))}</span>
        </div>
      </div>`;
    if (filtered && !rows.length) updateFilterChips();
  }

  function clearLocalFilters() {
    query = "";
    statusFilter = "all";
    if (searchInput) searchInput.value = "";
    clearBtn?.classList.add("hidden");
    updateFilterChips();
    renderTable();
  }

  async function loadData(silent = false, { deferIfOverlay = false, storeSync = true } = {}) {
    const seq = ++requestSeq;
    if (!silent) {
      loadFailed = false;
      contentEl.innerHTML = `<div class="loading-block"><span class="spinner"></span> Carregando imagens…</div>`;
    }
    try {
      const data = await api.images.list();
      if (destroyed || seq !== requestSeq || !ctx.isCurrent()) return false;
      if (deferIfOverlay && hasOpenOverlay()) return false;
      images = Array.isArray(data) ? data : [];
      loadFailed = false;
      loadError = null;
      rebuildLocalRefs();
      renderStats();
      renderTable();
      if (storeSync && storeLoaded) renderStore();
      return true;
    } catch (error) {
      if (destroyed || seq !== requestSeq || !ctx.isCurrent()) return false;
      if (deferIfOverlay && hasOpenOverlay()) return false;
      if (silent && images.length) {
        showInlineAlert(alertEl, error?.message || "Falha ao atualizar as imagens.", "warning", error?.hint || "");
        return false;
      }
      loadFailed = true;
      loadError = error;
      statsEl.innerHTML = "";
      updateTabs();
      renderTable();
      return false;
    }
  }

  async function afterMutation() {
    showInlineAlert(alertEl, "");
    await ctx.refreshChrome();
    await loadData(true);
  }

  function findImage(ref) {
    return images.find((img) => img.reference === ref) || null;
  }

  /* ---------------------------------------------------------------------- */
  /* Loja de imagens                                                        */
  /* ---------------------------------------------------------------------- */
  async function loadStore(force = false) {
    if (destroyed || storeLoading) return false;
    if (storeLoaded && !force) return true;
    const seq = ++storeRequestSeq;
    storeLoading = true;
    storeFailed = false;
    storeError = null;
    showInlineAlert(storeAlertEl, "");
    updateTabs();
    if (!storeItems.length) renderStoreContent();
    let ok = false;
    try {
      const data = await api.images.store();
      if (destroyed || seq !== storeRequestSeq || !ctx.isCurrent()) return false;
      const payload = sanitizeStorePayload(data);
      storeItems = payload.items;
      storeCategories = payload.categories;
      storeMeta = payload.meta;
      storeLoaded = true;
      rebuildCatalogIndexes();
      ok = true;
    } catch (error) {
      if (destroyed || seq !== storeRequestSeq || !ctx.isCurrent()) return false;
      storeFailed = true;
      storeError = error;
      if (!storeItems.length) storeLoaded = false;
    } finally {
      if (seq === storeRequestSeq) storeLoading = false;
    }
    if (destroyed || seq !== storeRequestSeq || !ctx.isCurrent()) return false;
    if (ok) {
      if (!loadFailed && images.length) renderTable();
      if (!loadFailed) renderStats();
    }
    renderStore();
    return ok;
  }

  function storeCategoryCounts() {
    const counts = { all: storeItems.length, windows: 0, linux: 0, outros: 0 };
    for (const item of storeItems) {
      if (item.category in counts) counts[item.category] += 1;
    }
    return counts;
  }

  function renderStoreHero() {
    if (!heroEl) return;
    const total = storeLoaded ? storeItems.length : 0;
    const localCount = storeLoaded ? localCatalogCount() : 0;
    const localLabel = !storeLoaded
      ? "Catálogo local: funciona offline"
      : (localCount > 0
        ? `${localCount} ${localCount === 1 ? "imagem do catálogo já está" : "imagens do catálogo já estão"} no host`
        : "Nenhuma imagem do catálogo baixada ainda");
    heroEl.innerHTML = `
      <div class="store-hero">
        <div class="store-hero-icon">${icon("sparkles", 22)}</div>
        <div class="store-hero-text">
          <strong>Loja interna de imagens</strong>
          <p>Catálogo curado de imagens oficiais e verificadas, separado por Windows, Linux e Outros. O catálogo é local e funciona offline; o download usa o Docker deste host.</p>
          <div class="store-hero-chips">
            <span class="badge badge-neutral">${icon("layers", 11)} ${esc(String(total))} imagens no catálogo</span>
            <span class="store-hero-local${localCount ? "" : " is-empty"}">${icon(localCount ? "check-circle" : "info", 13)} ${esc(localLabel)}</span>
            ${storeMeta.version ? `<span class="badge badge-neutral">versão ${esc(storeMeta.version)}</span>` : ""}
          </div>
        </div>
      </div>`;
  }

  function renderStoreCategoryChips() {
    if (!categoryChipsEl) return;
    const counts = storeCategoryCounts();
    const defs = [
      { id: "all", label: "Todos", iconName: "layers" },
      ...storeCategories.map((cat) => ({
        id: cat.id,
        label: cat.label,
        iconName: cat.id === "windows" ? "monitor" : cat.id === "linux" ? "terminal" : "box",
      })),
    ];
    categoryChipsEl.innerHTML = defs.map((cat) => {
      const active = storeCategory === cat.id;
      return `<button type="button" class="chip${active ? " active" : ""}" data-store-action="filter-category" data-category="${esc(cat.id)}" aria-pressed="${active}">${icon(cat.iconName, 14)} ${esc(cat.label)} <span class="chip-count">${esc(String(counts[cat.id] ?? 0))}</span></button>`;
    }).join("");
  }

  function filteredStoreItems() {
    const terms = foldText(storeQuery).split(/\s+/).filter(Boolean);
    return storeItems.filter((item) => {
      if (storeCategory !== "all" && item.category !== storeCategory) return false;
      if (storeLocalOnly && !isItemLocal(item)) return false;
      if (!terms.length) return true;
      const haystack = foldText([
        item.id,
        item.name,
        item.repository,
        item.reference,
        item.description,
        item.publisher,
        item.category_label,
        item.os_label,
        item.platform_note,
        ...item.tags,
        ...item.versions.flatMap((v) => [v.tag, v.reference, v.label]),
      ].join(" "));
      return terms.every((term) => haystack.includes(term));
    });
  }

  function renderStoreContent() {
    if (!storeContentEl) return;
    if (!storeLoaded && (storeLoading || !storeFailed)) {
      storeContentEl.innerHTML = `<div class="loading-block"><span class="spinner"></span> Carregando catálogo da loja…</div>`;
      return;
    }
    if (storeFailed && !storeLoaded) {
      storeContentEl.innerHTML = `
        ${errorPanel(storeError?.message || "Falha ao carregar a loja de imagens.", storeError?.hint || "O catálogo é offline; verifique a conexão com o servidor do DockPilot.")}
        <div class="mt-16" style="display:flex;justify-content:center">
          <button type="button" class="btn btn-secondary" data-store-action="retry-store">${icon("refresh-cw", 15)} Tentar novamente</button>
        </div>`;
      return;
    }
    if (!storeLoaded) {
      storeContentEl.innerHTML = `<div class="loading-block"><span class="spinner"></span> Carregando catálogo da loja…</div>`;
      return;
    }
    if (!storeItems.length) {
      storeContentEl.innerHTML = `
        <div class="card table-card">
          ${emptyState({
            iconName: "sparkles",
            title: "Catálogo vazio",
            text: "Nenhuma imagem foi retornada pelo catálogo da loja.",
            actionHtml: rawHtml(`<button type="button" class="btn btn-secondary" data-store-action="retry-store">${icon("refresh-cw", 15)} Recarregar catálogo</button>`),
          })}
        </div>`;
      return;
    }
    const items = filteredStoreItems();
    const filtersActive = Boolean(storeQuery.trim()) || storeCategory !== "all" || storeLocalOnly;
    if (!items.length) {
      storeContentEl.innerHTML = `
        <div class="card table-card">
          ${emptyState({
            iconName: "search",
            title: "Nenhuma imagem encontrada na loja",
            text: "Tente outro termo de busca, outra categoria ou desative o filtro de imagens já baixadas.",
            actionHtml: rawHtml(`<button type="button" class="btn btn-secondary" data-store-action="clear-store-filters">${icon("x", 14)} Limpar filtros</button>`),
          })}
        </div>`;
      return;
    }
    const localCount = localCatalogCount();
    storeContentEl.innerHTML = `
      <div class="store-result-meta">
        <span>Mostrando <strong>${items.length}</strong> de ${storeItems.length} imagens${filtersActive ? " (filtros ativos)" : ""}</span>
        <span>${localCount
          ? `<strong>${localCount}</strong> do catálogo já no host`
          : "Nenhuma imagem do catálogo no host"} · download via Docker</span>
      </div>
      <div class="store-grid" id="store-grid">${items.map(storeCardHtml).join("")}</div>`;
  }

  function storePullButtonHtml({ isPulling, selectedLocal, ref, itemId }) {
    const variant = selectedLocal ? "btn-secondary" : "btn-primary";
    if (isPulling) {
      return `<button type="button" class="btn ${variant} btn-sm is-loading" data-store-action="pull" data-ref="${esc(ref)}" data-item-id="${esc(itemId)}" disabled><span class="btn-spinner spinner spinner-sm"></span><span>Baixando…</span></button>`;
    }
    if (selectedLocal) {
      return `<button type="button" class="btn btn-secondary btn-sm" data-store-action="pull" data-ref="${esc(ref)}" data-item-id="${esc(itemId)}" title="Baixar novamente esta versão">${icon("refresh-cw", 13)} Baixar novamente</button>`;
    }
    return `<button type="button" class="btn btn-primary btn-sm" data-store-action="pull" data-ref="${esc(ref)}" data-item-id="${esc(itemId)}" title="Baixar esta imagem com docker pull">${icon("download", 13)} Baixar</button>`;
  }

  function storeCardHtml(item) {
    const version = selectedStoreVersion(item);
    const ref = version.reference;
    const rawIndex = item.versions.indexOf(version);
    const versionIndex = rawIndex >= 0 ? rawIndex : 0;
    const selectedLocal = isRefLocal(ref);
    const localVersions = localVersionsOf(item);
    const anyLocal = localVersions.length > 0;
    const isPulling = pullingRefs.has(pullKey(ref));
    const tone = STORE_TONES.has(item.tone) ? item.tone : "slate";
    const osClass = item.os === "windows" ? "os-windows" : item.os === "multi" ? "os-multi" : "os-linux";
    const osIcon = item.os === "windows" ? "monitor" : item.os === "multi" ? "globe" : "terminal";

    const badges = [
      `<span class="badge store-os-badge ${osClass}" title="Sistema operacional: ${esc(item.os_label)}">${icon(osIcon, 11)} ${esc(item.os_label)}</span>`,
    ];
    if (item.official) {
      badges.push(`<span class="badge badge-blue" title="Imagem oficial">${icon("shield-check", 11)} Oficial</span>`);
    } else if (item.verified) {
      badges.push(`<span class="badge badge-green" title="Publicador verificado">${icon("shield-check", 11)} Verificado</span>`);
    }
    if (anyLocal) {
      const localTitle = `Já baixada(s) localmente: ${localVersions.map((v) => v.tag).join(", ")}`;
      badges.push(`<span class="badge badge-green store-local-badge" title="${esc(localTitle)}">${icon("check-circle", 11)} Local${localVersions.length > 1 ? ` · ${localVersions.length}` : ""}</span>`);
    }

    const options = item.versions.map((v, idx) => {
      const vLocal = isRefLocal(v.reference);
      const label = `${v.label || v.tag}${vLocal ? " · ✓ já baixada" : ""}`;
      return `<option value="${idx}"${idx === versionIndex ? " selected" : ""}>${esc(label)}</option>`;
    }).join("");

    const pullButton = storePullButtonHtml({ isPulling, selectedLocal, ref, itemId: item.id });
    const actionsMain = selectedLocal
      ? `<button type="button" class="btn btn-primary btn-sm" data-store-action="use" data-ref="${esc(ref)}" data-item-id="${esc(item.id)}" title="Criar um container com esta imagem">${icon("plus", 13)} Usar</button>
         ${item.example_command ? `<button type="button" class="btn btn-secondary btn-sm" data-store-action="run" data-ref="${esc(ref)}" data-item-id="${esc(item.id)}" title="Executar um comando de exemplo">${icon("play", 13)} Executar</button>` : ""}
         ${pullButton}`
      : pullButton;

    const noteHtml = item.platform_note && item.os !== "linux"
      ? `<div class="store-card-note${item.os === "windows" ? " warn" : ""}">${icon("info", 13)}<span>${esc(item.platform_note)}</span></div>`
      : "";

    return `
      <article class="store-card${anyLocal ? " is-local" : ""}" data-item-id="${esc(item.id)}" data-ref="${esc(ref)}">
        <div class="store-card-head">
          <div class="store-icon store-tone-${tone}">${icon(item.icon, 19)}</div>
          <div class="store-card-titlewrap">
            <h3 class="store-card-title">${esc(item.name)}</h3>
            <div class="store-card-publisher">${esc(item.publisher)}</div>
          </div>
          <div class="store-card-badges">${badges.join("")}</div>
        </div>
        <p class="store-card-desc">${esc(item.description)}</p>
        <div class="store-card-refrow">
          <code class="store-ref" title="${esc(ref)}">${esc(ref)}</code>
          <button type="button" class="btn-icon btn-icon-sm" data-store-action="copy-ref" data-ref="${esc(ref)}" title="Copiar referência" aria-label="Copiar referência">${icon("copy", 14)}</button>
        </div>
        <label class="store-card-versions">
          <span class="store-version-label">Versão</span>
          <select class="input store-version-select" data-store-version="${esc(item.id)}" data-item-id="${esc(item.id)}" aria-label="Versão de ${esc(item.name)}">${options}</select>
        </label>
        <div class="store-card-meta">
          <span class="store-meta-item">${icon("hard-drive", 13)} ${esc(version.size || item.size || "—")}</span>
          <span class="store-meta-item">${icon("layers", 13)} ${esc(item.category_label)}</span>
          ${selectedLocal ? `<span class="store-meta-item" style="color:#8be0b2">${icon("check-circle", 13)} versão local</span>` : ""}
        </div>
        ${noteHtml}
        <div class="store-card-actions">
          <div class="store-card-actions-main">${actionsMain}</div>
          <div class="store-card-actions-icons">
            <button type="button" class="btn-icon btn-icon-sm" data-store-action="copy-pull" data-ref="${esc(ref)}" title="Copiar comando docker pull" aria-label="Copiar comando docker pull">${icon("terminal", 14)}</button>
            <button type="button" class="btn-icon btn-icon-sm" data-store-action="details" data-item-id="${esc(item.id)}" title="Ver detalhes" aria-label="Ver detalhes de ${esc(item.name)}">${icon("info", 14)}</button>
          </div>
        </div>
      </article>`;
  }

  function refreshStoreCard(itemId) {
    if (!storeContentEl || !itemId) {
      renderStoreContent();
      return;
    }
    const card = storeContentEl.querySelector(`.store-card[data-item-id="${itemId}"]`);
    const item = storeItemById.get(itemId);
    if (!card || !item) {
      renderStoreContent();
      return;
    }
    const holder = document.createElement("div");
    holder.innerHTML = storeCardHtml(item);
    const next = holder.firstElementChild;
    if (next) card.replaceWith(next);
  }

  function renderStore() {
    if (!storePanel) return;
    updateTabs();
    renderStoreHero();
    renderStoreCategoryChips();
    if (storeLocalToggle) {
      storeLocalToggle.classList.toggle("active", storeLocalOnly);
      storeLocalToggle.setAttribute("aria-pressed", String(storeLocalOnly));
    }
    if (storeLoaded && storeFailed && storeError) {
      showInlineAlert(storeAlertEl, "Não foi possível atualizar o catálogo da loja. Exibindo a última versão carregada.", "warning", storeError?.message || "");
    }
    renderStoreContent();
  }

  /* ---------------------------------------------------------------------- */
  /* Pull (compartilhado entre loja, modal de detalhes e modal manual)      */
  /* ---------------------------------------------------------------------- */
  async function pullStoreImage(reference, { button = null, itemId = "", alertTarget = null, onSuccess = null, progressHost = null } = {}) {
    const ref = String(reference || "").trim();
    if (!ref) return false;
    const key = pullKey(ref);
    if (pullingRefs.has(key)) {
      toast("Esta imagem já está sendo baixada.", "info", { duration: 2200 });
      return false;
    }
    showInlineAlert(storeAlertEl, "");
    pullingRefs.add(key);
    if (button) setButtonLoading(button, true, "Baixando…");
    const controller = new AbortController();
    const progressUi = createImageStreamPanel(progressHost || storeStreamPanelsEl, {
      label: `Baixando ${ref}…`,
      onCancel: () => controller.abort(),
    });
    let sawProgress = false;
    let succeeded = false;
    let cancelled = false;
    let failure = null;
    let result = null;
    try {
      const payload = { reference: ref, platform: "" };
      if (typeof api.images.pullStream === "function") {
        try {
          result = await api.images.pullStream(payload, {
            signal: controller.signal,
            onProgress: streamProgressHandler(progressUi, {
              statusText: "Baixando…",
              onProgress: (event) => {
                if (String(event?.line || "").trim()) sawProgress = true;
              },
            }),
          });
          succeeded = true;
        } catch (error) {
          if (error?.name === "AbortError") throw error;
          if (!sawProgress && isStreamUnavailableError(error)) {
            progressUi?.setStatus("Modo compatível…");
            result = await api.withAbortSignal(controller.signal, async () => {
              return await api.images.pull({ reference: ref, platform: "" });
            });
            if (controller.signal.aborted) throw createAbortError();
            succeeded = true;
          } else {
            throw error;
          }
        }
      } else {
        result = await api.withAbortSignal(controller.signal, async () => {
          return await api.images.pull({ reference: ref, platform: "" });
        });
        if (controller.signal.aborted) throw createAbortError();
        succeeded = true;
      }
    } catch (error) {
      if (error?.name === "AbortError") {
        cancelled = true;
      } else {
        failure = error;
      }
    } finally {
      pullingRefs.delete(key);
      if (button && button.isConnected) setButtonLoading(button, false);
      progressUi?.finish();
      if (succeeded || cancelled) progressUi?.remove();
      else progressUi?.setStatus("Falhou");
    }
    if (destroyed) return succeeded;
    if (cancelled) {
      toast("Download cancelado.", "info", { duration: 2200 });
      if (itemId) refreshStoreCard(itemId);
      else if (storeLoaded) renderStore();
      return false;
    }
    if (succeeded) {
      toast(result?.message || `Imagem '${ref}' baixada.`, "success");
      try {
        await ctx.refreshChrome();
      } catch { /* o cabeçalho pode ser atualizado no próximo ciclo */ }
      if (!destroyed && ctx.isCurrent()) {
        const refreshed = await loadData(true, { storeSync: false });
        if (!refreshed) {
          const localKey = normalizeRef(ref);
          if (localKey) localRefs.add(localKey);
          if (!loadFailed) renderStats();
        }
        renderStore();
      }
      if (typeof onSuccess === "function") onSuccess(result);
      return true;
    }
    const message = failure?.message || `Falha ao baixar '${ref}'.`;
    const hint = failure?.hint || "";
    showInlineAlert(storeAlertEl, message, "error", hint);
    toastApiError(failure, "Falha ao baixar a imagem.");
    if (itemId) refreshStoreCard(itemId);
    else if (storeLoaded) renderStore();
    if (alertTarget && alertTarget !== storeAlertEl) showInlineAlert(alertTarget, message, "error", hint);
    return false;
  }

  function openStoreDetailsModal(item) {
    const modal = openModal({
      title: item.name,
      subtitle: "Loja de imagens · detalhes",
      iconName: item.icon || "box",
      size: "modal-lg",
      body: `<div class="loading-block"><span class="spinner"></span> Abrindo detalhes…</div>`,
      footer: `<button type="button" class="btn btn-ghost" data-modal-close>Fechar</button>`,
    });

    function bodyHtml() {
      const version = selectedStoreVersion(item);
      const ref = version.reference;
      const localVersions = localVersionsOf(item);
      const osClass = item.os === "windows" ? "os-windows" : item.os === "multi" ? "os-multi" : "os-linux";
      const osIcon = item.os === "windows" ? "monitor" : item.os === "multi" ? "globe" : "terminal";
      const versionRows = item.versions.map((v, idx) => {
        const vLocal = isRefLocal(v.reference);
        const isSelected = v.reference === ref;
        return `
          <button type="button" class="store-version-row${isSelected ? " is-selected" : ""}${vLocal ? " is-local" : ""}" data-detail-version="${idx}" aria-pressed="${isSelected ? "true" : "false"}" title="Selecionar versão ${esc(v.label || v.tag)}">
            <span class="store-version-main">
              <strong>${esc(v.label || v.tag)}${isSelected ? ' <span class="badge badge-neutral">selecionada</span>' : ""}</strong>
              <code>${esc(v.reference)}</code>
            </span>
            <span class="store-version-meta">
              <span>${esc(v.size || "—")}</span>
              ${vLocal
                ? `<span class="badge badge-green">${icon("check-circle", 11)} já baixada</span>`
                : `<span class="badge badge-neutral">não baixada</span>`}
            </span>
          </button>`;
      }).join("");
      const badges = [
        `<span class="badge store-os-badge ${osClass}">${icon(osIcon, 11)} ${esc(item.os_label)}</span>`,
        `<span class="badge badge-purple">${esc(item.category_label)}</span>`,
        item.official ? `<span class="badge badge-blue">${icon("shield-check", 11)} Imagem oficial</span>` : "",
        item.verified && !item.official ? `<span class="badge badge-green">${icon("shield-check", 11)} Publicador verificado</span>` : "",
        localVersions.length ? `<span class="badge badge-green">${icon("check-circle", 11)} ${localVersions.length} versão(ões) local(is)</span>` : "",
      ].filter(Boolean).join("");
      return `
        <div class="modal-stack">
          <div class="js-store-detail-alert"></div>
          <div class="js-store-detail-progress"></div>
          <div class="store-detail-badges">${badges}</div>
          <p class="store-detail-desc">${esc(item.description)}</p>
          <div class="store-detail-grid">
            <div class="detail-box"><span>Categoria</span><div class="val">${esc(item.category_label)}</div></div>
            <div class="detail-box"><span>Sistema operacional</span><div class="val">${esc(item.os_label)}</div></div>
            <div class="detail-box"><span>Publicador</span><div class="val">${esc(item.publisher)}</div></div>
            <div class="detail-box"><span>Arquiteturas</span><div class="val mono">${esc(item.architectures.join(", ") || "—")}</div></div>
            <div class="detail-box"><span>Tamanho da versão selecionada</span><div class="val">${esc(version.size || item.size || "—")}</div></div>
            <div class="detail-box"><span>Versões já baixadas</span><div class="val">${localVersions.length ? esc(localVersions.map((v) => v.tag).join(", ")) : '<span class="dim">nenhuma</span>'}</div></div>
          </div>
          ${item.platform_note ? `<div class="store-card-note${item.os === "windows" ? " warn" : ""}">${icon("info", 13)}<span>${esc(item.platform_note)}</span></div>` : ""}
          <div>
            <div class="store-detail-section-title">Comando de download</div>
            <div class="store-command" style="margin-top:8px">
              <code>docker pull ${esc(ref)}</code>
              <button type="button" class="btn-icon btn-icon-sm" data-detail-action="copy-pull" title="Copiar comando" aria-label="Copiar comando docker pull">${icon("copy", 14)}</button>
            </div>
          </div>
          <div>
            <div class="store-detail-section-title" style="margin-bottom:8px">Versões disponíveis (${item.versions.length})</div>
            <div class="store-detail-list">${versionRows}</div>
          </div>
        </div>`;
    }

    function footerHtml() {
      const version = selectedStoreVersion(item);
      const ref = version.reference;
      const isLocal = isRefLocal(ref);
      const isPulling = pullingRefs.has(pullKey(ref));
      return `
        <button type="button" class="btn btn-ghost" data-modal-close>Fechar</button>
        <button type="button" class="btn btn-secondary" data-detail-action="copy-pull">${icon("copy", 15)} Copiar comando</button>
        ${isLocal
          ? `<button type="button" class="btn btn-primary" data-detail-action="use">${icon("plus", 15)} Usar imagem</button>`
          : `<button type="button" class="btn btn-primary" data-detail-action="pull"${isPulling ? " disabled" : ""}>${isPulling ? `<span class="btn-spinner spinner spinner-sm"></span><span>Baixando…</span>` : `${icon("download", 15)} Baixar`}</button>`}`;
    }

    function renderModal() {
      modal.body.innerHTML = bodyHtml();
      modal.foot.innerHTML = footerHtml();
      bind();
    }

    function bind() {
      modal.foot.querySelectorAll("[data-modal-close]").forEach((btn) => {
        btn.addEventListener("click", () => modal.close());
      });
      modal.body.querySelectorAll("[data-detail-version]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const idx = Number.parseInt(btn.dataset.detailVersion || "", 10);
          const version = Number.isInteger(idx) ? item.versions[idx] : null;
          if (!version) return;
          storeVersionChoice.set(item.id, version.reference);
          refreshStoreCard(item.id);
          if (modal.closed) return;
          renderModal();
          modal.body.querySelector(`[data-detail-version="${idx}"]`)?.focus({ preventScroll: true });
        });
      });
      modal.el.querySelectorAll('[data-detail-action="copy-pull"]').forEach((btn) => {
        btn.addEventListener("click", () => {
          const ref = selectedStoreVersion(item).reference;
          copyWithToast(`docker pull ${ref}`, "Comando copiado.");
        });
      });
      const useBtn = modal.el.querySelector('[data-detail-action="use"]');
      if (useBtn) {
        useBtn.addEventListener("click", () => {
          const ref = selectedStoreVersion(item).reference;
          modal.close();
          ctx.navigate(`/containers/new?image=${encodeURIComponent(ref)}`);
        });
      }
      const pullBtn = modal.el.querySelector('[data-detail-action="pull"]');
      if (pullBtn) {
        pullBtn.addEventListener("click", async () => {
          const ref = selectedStoreVersion(item).reference;
          const detailAlert = modal.body.querySelector(".js-store-detail-alert");
          const ok = await pullStoreImage(ref, {
            button: pullBtn,
            itemId: item.id,
            alertTarget: detailAlert,
            progressHost: modal.body.querySelector(".js-store-detail-progress"),
            onSuccess: () => {
              if (modal.closed) return;
              renderModal();
              showInlineAlert(modal.body.querySelector(".js-store-detail-alert"), `Imagem '${ref}' baixada com sucesso.`, "success");
            },
          });
          if (!ok && !modal.closed && !modal.body.querySelector(".js-store-detail-alert .js-inline-alert")) {
            showInlineAlert(modal.body.querySelector(".js-store-detail-alert"), "Não foi possível baixar a imagem.", "error");
          }
        });
      }
    }

    renderModal();
  }

  /* ---------------------------------------------------------------------- */
  /* Modais da lista local                                                  */
  /* ---------------------------------------------------------------------- */
  function openPullModal() {
    const modal = openModal({
      title: "Puxar imagem",
      subtitle: "docker pull",
      iconName: "download",
      body: `
        <div class="modal-stack">
          <div class="js-pull-alert"></div>
          <div class="field">
            <label for="pull-ref">Referência da imagem <span class="req">*</span></label>
            <input id="pull-ref" class="input mono" placeholder="ex.: nginx:alpine, postgres:16, ghcr.io/org/app:latest" autocomplete="off" spellcheck="false">
            <div class="hint">Se nenhuma tag for informada, o Docker usa <code>latest</code>.</div>
          </div>
          <div class="field">
            <label for="pull-platform">Plataforma <span class="optional">opcional</span></label>
            <input id="pull-platform" class="input mono" placeholder="ex.: linux/amd64, linux/arm64" autocomplete="off" spellcheck="false">
          </div>
          <div class="js-pull-progress"></div>
        </div>`,
      footer: `<button type="button" class="btn btn-ghost" data-modal-close>Cancelar</button>
        <button type="button" class="btn btn-primary" id="pull-submit">${icon("download", 15)} Puxar imagem</button>`,
    });
    const input = modal.body.querySelector("#pull-ref");
    const platform = modal.body.querySelector("#pull-platform");
    const alertBox = modal.body.querySelector(".js-pull-alert");
    const submit = modal.foot.querySelector("#pull-submit");
    setTimeout(() => input.focus(), 100);
    let running = false;

    async function run() {
      if (running) return;
      const reference = input.value.trim();
      if (!reference) {
        showInlineAlert(alertBox, "Informe a referência da imagem.", "error");
        input.focus();
        return;
      }
      const key = pullKey(reference);
      if (pullingRefs.has(key)) {
        showInlineAlert(alertBox, `A imagem '${reference}' já está sendo baixada.`, "warning");
        return;
      }
      showInlineAlert(alertBox, "");
      running = true;
      pullingRefs.add(key);
      modal.setDismissible(false);
      setButtonLoading(submit, true, "Baixando…");
      const controller = new AbortController();
      const progressUi = createImageStreamPanel(modal.body.querySelector(".js-pull-progress"), {
        label: `Baixando ${reference}…`,
        onCancel: () => controller.abort(),
      });
      let sawProgress = false;
      let succeeded = false;
      let cancelled = false;
      let failure = null;
      let res = null;
      try {
        const payload = { reference, platform: platform.value.trim() };
        if (typeof api.images.pullStream === "function") {
          try {
            res = await api.images.pullStream(payload, {
              signal: controller.signal,
              onProgress: streamProgressHandler(progressUi, {
                statusText: "Baixando…",
                onProgress: (event) => {
                  if (String(event?.line || "").trim()) sawProgress = true;
                },
              }),
            });
            succeeded = true;
          } catch (error) {
            if (error?.name === "AbortError") throw error;
            if (!sawProgress && isStreamUnavailableError(error)) {
              progressUi?.setStatus("Modo compatível…");
              res = await api.withAbortSignal(controller.signal, async () => {
                return await api.images.pull({ reference, platform: platform.value.trim() });
              });
              if (controller.signal.aborted) throw createAbortError();
              succeeded = true;
            } else {
              throw error;
            }
          }
        } else {
          res = await api.withAbortSignal(controller.signal, async () => {
            return await api.images.pull({ reference, platform: platform.value.trim() });
          });
          if (controller.signal.aborted) throw createAbortError();
          succeeded = true;
        }
      } catch (error) {
        if (error?.name === "AbortError") cancelled = true;
        else failure = error;
      } finally {
        pullingRefs.delete(key);
        running = false;
      }
      if (cancelled) {
        modal.setDismissible(true);
        setButtonLoading(submit, false);
        progressUi?.finish();
        progressUi?.remove();
        showInlineAlert(alertBox, "Download cancelado.", "warning");
        return;
      }
      if (!succeeded) {
        modal.setDismissible(true);
        setButtonLoading(submit, false);
        progressUi?.finish();
        progressUi?.setStatus("Falhou");
        showInlineAlert(alertBox, failure?.message || "Falha ao puxar a imagem.", "error", failure?.hint || "");
        return;
      }
      progressUi?.finish();
      progressUi?.remove();
      modal.close();
      toast(res?.message || `Imagem '${reference}' baixada.`, "success");
      await afterMutation();
    }
    submit.addEventListener("click", run);
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        if (!event.repeat) run();
      }
    });
  }

  function openBuildModal() {
    let rows = {
      args: [{ key: "", value: "" }],
      labels: [{ key: "", value: "" }],
    };
    let history = loadBuildHistory();
    let contextSource = "server";
    let managedContext = null;
    let uploadController = null;
    let uploadInProgress = false;
    let cloning = false;

    const modal = openModal({
      title: "Construir imagem",
      subtitle: "docker build",
      iconName: "wrench",
      size: "modal-xl",
      className: "build-modal",
      onClose: () => {
        cleanupBuildContext();
      },
      body: `
        <div class="modal-stack build-modal-stack">
          <div class="js-build-alert"></div>
          <div class="build-layout">
            <div class="build-form">
              <section class="build-section">
                <div class="build-section-head">
                  <h3>${icon("sliders", 15)} Básico</h3>
                  <span class="hint">Tag, contexto e Dockerfile</span>
                </div>
                <div class="form-grid">
                  <div class="field">
                    <label for="build-tag">Tag da imagem <span class="req">*</span></label>
                    <input id="build-tag" class="input mono" placeholder="ex.: minha-app:latest" autocomplete="off" spellcheck="false">
                  </div>
                  <div class="field">
                    <label for="build-platform">Plataforma <span class="optional">opcional</span></label>
                    <input id="build-platform" class="input mono" placeholder="ex.: linux/amd64" autocomplete="off" spellcheck="false">
                  </div>
                  <div class="field full">
                    <span class="field-label">Origem do contexto <span class="req">*</span></span>
                    <div class="build-source-selector" role="radiogroup" aria-label="Origem do contexto do build">
                      <label class="build-source-option">
                        <input type="radio" name="build-context-source" value="server" checked>
                        <span>${icon("folder", 14)} Servidor</span>
                      </label>
                      <label class="build-source-option">
                        <input type="radio" name="build-context-source" value="upload">
                        <span>${icon("upload", 14)} Upload .tar.gz</span>
                      </label>
                      <label class="build-source-option">
                        <input type="radio" name="build-context-source" value="git">
                        <span>${icon("globe", 14)} Git</span>
                      </label>
                    </div>
                  </div>
                  <div class="field full build-source-pane js-build-server-context" data-build-pane="server">
                    <label for="build-context">Diretório de contexto <span class="req">*</span></label>
                    <input id="build-context" class="input mono" placeholder="ex.: /home/usuario/projeto ou ./meu-projeto" autocomplete="off" spellcheck="false">
                    <div class="hint">Caminho no servidor onde o DockPilot está rodando. Caminhos relativos partem da pasta do DockPilot.</div>
                  </div>
                  <div class="field full build-source-pane" data-build-pane="upload" hidden>
                    <label for="build-context-file">Arquivo .tar.gz do contexto <span class="req">*</span></label>
                    <div class="build-upload-row">
                      <input id="build-context-file" class="input build-file-input" type="file" accept=".tar.gz,.tgz,application/gzip,application/x-gzip">
                      <button type="button" class="btn btn-secondary btn-sm" data-build-action="upload-context">${icon("upload", 14)} Enviar contexto</button>
                      <button type="button" class="btn btn-ghost btn-sm" data-build-action="cancel-upload" hidden>Cancelar</button>
                    </div>
                    <div class="build-upload-progress" hidden>
                      <div class="build-upload-track"><div class="build-upload-bar js-build-upload-bar"></div></div>
                      <div class="hint js-build-upload-progress-text"></div>
                    </div>
                    <div class="hint">Envie um .tar.gz de até 64 MiB (sem links). O contexto é temporário, dura 6 horas e é descartado ao fechar o modal.</div>
                    <div class="js-build-upload-alert"></div>
                  </div>
                  <div class="field full build-source-pane" data-build-pane="git" hidden>
                    <div class="form-grid">
                      <div class="field full">
                        <label for="build-context-git-url">URL do repositório Git <span class="req">*</span></label>
                        <input id="build-context-git-url" class="input mono" placeholder="https://github.com/usuario/repositorio.git" autocomplete="off" spellcheck="false">
                      </div>
                      <div class="field full">
                        <label for="build-context-git-ref">Referência (branch ou tag) <span class="optional">opcional</span></label>
                        <input id="build-context-git-ref" class="input mono" placeholder="ex.: main ou feature/minha-branch" autocomplete="off" spellcheck="false">
                      </div>
                    </div>
                    <div class="build-upload-row">
                      <button type="button" class="btn btn-secondary btn-sm" data-build-action="clone-context">${icon("globe", 14)} Clonar repositório</button>
                    </div>
                    <div class="hint">Somente URLs http:// ou https://, sem credenciais, query string ou fragmento. Clone raso com limite de 120 s.</div>
                    <div class="js-build-git-alert"></div>
                  </div>
                  <div class="field full build-managed js-build-managed" hidden>
                    <div class="build-managed-head">
                      <strong>Contexto gerenciado</strong>
                      <span class="hint">Temporário · expira em até 6 horas</span>
                    </div>
                    <div class="js-build-managed-summary"></div>
                    <div class="js-build-managed-alert"></div>
                    <div class="field full js-build-dockerfile-editor">
                      <label for="build-dockerfile-editor">Dockerfile no navegador <span class="optional">opcional</span></label>
                      <textarea id="build-dockerfile-editor" class="textarea mono build-dockerfile-editor" rows="8" placeholder="FROM alpine:3.20&#10;RUN apk add --no-cache ..." spellcheck="false" autocomplete="off"></textarea>
                      <div class="hint">Se preenchido, o conteúdo é gravado no contexto antes do build. Deixe em branco para usar o Dockerfile enviado.</div>
                    </div>
                  </div>
                  <div class="field full">
                    <label for="build-dockerfile">Dockerfile <span class="optional">opcional</span></label>
                    <input id="build-dockerfile" class="input mono" placeholder="Dockerfile (padrão na raiz do contexto)" autocomplete="off" spellcheck="false">
                    <div class="hint">Relativo ao contexto ou absoluto (no contexto gerenciado, use caminho relativo).</div>
                  </div>
                </div>
              </section>

              <section class="build-section">
                <div class="build-section-head">
                  <h3>${icon("sparkles", 15)} Modelos prontos</h3>
                  <span class="hint">Preenchem argumentos e opções comuns</span>
                </div>
                <div class="build-templates" role="group" aria-label="Modelos de build">
                  <button type="button" class="btn btn-secondary btn-sm build-template-btn" data-build-template="node" aria-pressed="false">Node</button>
                  <button type="button" class="btn btn-secondary btn-sm build-template-btn" data-build-template="python" aria-pressed="false">Python</button>
                  <button type="button" class="btn btn-secondary btn-sm build-template-btn" data-build-template="go" aria-pressed="false">Go</button>
                  <button type="button" class="btn btn-secondary btn-sm build-template-btn" data-build-template="multistage" aria-pressed="false">Multi-stage</button>
                </div>
              </section>

              <section class="build-section">
                <div class="build-section-head">
                  <h3>${icon("braces", 15)} Argumentos de build</h3>
                  <button type="button" class="btn btn-ghost btn-sm" data-build-action="add-arg">${icon("plus", 13)} Adicionar</button>
                </div>
                <div id="build-args" class="build-kv-list" data-build-kv="args"></div>
                <div class="hint">Cada linha vira <code>--build-arg NOME=VALOR</code>. Valores com nomes sensíveis são mascarados na prévia e no histórico.</div>
              </section>

              <section class="build-section">
                <div class="build-section-head">
                  <h3>${icon("tag", 15)} Labels</h3>
                  <button type="button" class="btn btn-ghost btn-sm" data-build-action="add-label">${icon("plus", 13)} Adicionar</button>
                </div>
                <div id="build-labels" class="build-kv-list" data-build-kv="labels"></div>
                <div class="hint">Cada linha vira <code>--label CHAVE=VALOR</code>.</div>
              </section>

              <section class="build-section">
                <div class="build-section-head">
                  <h3>${icon("settings", 15)} Opções</h3>
                </div>
                <div class="build-switches">
                  <label class="switch">
                    <input type="checkbox" id="build-no-cache">
                    <span class="switch-track"></span>
                    <span class="switch-text"><strong>Não usar cache</strong><span>Equivale a <code>--no-cache</code>: todas as camadas são reconstruídas.</span></span>
                  </label>
                  <label class="switch">
                    <input type="checkbox" id="build-pull">
                    <span class="switch-track"></span>
                    <span class="switch-text"><strong>Sempre puxar a imagem base</strong><span>Equivale a <code>--pull</code>.</span></span>
                  </label>
                </div>
                <details class="build-advanced">
                  <summary>${icon("chevron-down", 14)} Opções avançadas</summary>
                  <div class="build-advanced-grid">
                    <div class="field">
                      <label for="build-target">Estágio alvo <span class="optional">--target</span></label>
                      <input id="build-target" class="input mono" placeholder="ex.: runtime" autocomplete="off" spellcheck="false">
                    </div>
                    <div class="field">
                      <label for="build-network">Rede do build <span class="optional">--network</span></label>
                      <input id="build-network" class="input mono" placeholder="ex.: host, none ou nome da rede" autocomplete="off" spellcheck="false">
                    </div>
                    <div class="field">
                      <label for="build-no-cache-filter">Filtrar cache por estágio <span class="optional">--no-cache-filter</span></label>
                      <input id="build-no-cache-filter" class="input mono" placeholder="ex.: builder" autocomplete="off" spellcheck="false">
                    </div>
                    <div class="field">
                      <label for="build-cache-to">Destino de cache <span class="optional">--cache-to</span></label>
                      <input id="build-cache-to" class="input mono" placeholder="ex.: type=inline" autocomplete="off" spellcheck="false">
                    </div>
                    <div class="field full">
                      <label for="build-extra-hosts">Hosts extras <span class="optional">host:ip por linha</span></label>
                      <textarea id="build-extra-hosts" class="textarea mono" rows="2" placeholder="api.local:10.0.0.5" spellcheck="false" autocomplete="off"></textarea>
                    </div>
                    <div class="field full">
                      <label for="build-cache-from">Imagens de cache <span class="optional">--cache-from, uma por linha</span></label>
                      <textarea id="build-cache-from" class="textarea mono" rows="2" placeholder="minha-app:cache" spellcheck="false" autocomplete="off"></textarea>
                    </div>
                  </div>
                </details>
              </section>

              <section class="build-section">
                <div class="build-section-head">
                  <h3>${icon("history", 15)} Histórico local</h3>
                  <button type="button" class="btn btn-ghost btn-sm" data-build-action="clear-history">Limpar</button>
                </div>
                <div class="build-history js-build-history"></div>
              </section>
            </div>

            <aside class="build-preview" aria-label="Pré-visualização do comando">
              <div class="build-preview-card">
                <div class="preview-head">
                  <div>
                    <span class="eyebrow">Pré-visualização</span>
                    <strong class="build-preview-title">Comando docker build</strong>
                  </div>
                  <button type="button" class="btn-icon btn-icon-sm" data-build-action="copy-preview" title="Copiar comando" aria-label="Copiar comando">${icon("copy", 14)}</button>
                </div>
                <pre class="code-preview build-preview-code" id="build-preview" aria-live="polite"></pre>
                <div class="preview-note">${icon("info", 13)} Valores de argumentos e labels sensíveis são mascarados.</div>
              </div>
            </aside>
          </div>
          <div class="js-build-success"></div>
          <div class="js-build-progress"></div>
        </div>`,
      footer: `<button type="button" class="btn btn-ghost" data-modal-close>Cancelar</button>
        <button type="button" class="btn btn-primary" id="build-submit">${icon("wrench", 15)} Construir imagem</button>`,
    });
    const $m = (sel) => modal.body.querySelector(sel);
    const alertBox = $m(".js-build-alert");
    const tagInput = $m("#build-tag");
    const contextInput = $m("#build-context");
    const contextFileInput = $m("#build-context-file");
    const gitUrlInput = $m("#build-context-git-url");
    const gitRefInput = $m("#build-context-git-ref");
    const uploadButton = $m('[data-build-action="upload-context"]');
    const cancelUploadButton = $m('[data-build-action="cancel-upload"]');
    const cloneButton = $m('[data-build-action="clone-context"]');
    const uploadAlert = $m(".js-build-upload-alert");
    const gitAlert = $m(".js-build-git-alert");
    const managedAlert = $m(".js-build-managed-alert");
    const managedBox = $m(".js-build-managed");
    const managedSummary = $m(".js-build-managed-summary");
    const uploadProgressBox = $m(".build-upload-progress");
    const uploadProgressBar = $m(".js-build-upload-bar");
    const uploadProgressText = $m(".js-build-upload-progress-text");
    const dockerfileEditor = $m("#build-dockerfile-editor");
    const dockerfileInput = $m("#build-dockerfile");
    const platformInput = $m("#build-platform");
    const noCacheInput = $m("#build-no-cache");
    const pullInput = $m("#build-pull");
    const targetInput = $m("#build-target");
    const networkInput = $m("#build-network");
    const noCacheFilterInput = $m("#build-no-cache-filter");
    const cacheToInput = $m("#build-cache-to");
    const extraHostsInput = $m("#build-extra-hosts");
    const cacheFromInput = $m("#build-cache-from");
    const advancedDetails = $m(".build-advanced");
    const argsHost = $m("#build-args");
    const labelsHost = $m("#build-labels");
    const previewEl = $m("#build-preview");
    const historyHost = $m(".js-build-history");
    const successHost = $m(".js-build-success");
    const progressHost = $m(".js-build-progress");
    const submit = modal.foot.querySelector("#build-submit");
    const closeBtn = modal.foot.querySelector("[data-modal-close]");
    let running = false;

    function deleteContextBestEffort(contextId) {
      if (!contextId || typeof api.images.deleteContext !== "function") return;
      Promise.resolve()
        .then(() => api.images.deleteContext(contextId))
        .catch(() => {});
    }

    function cleanupBuildContext() {
      if (uploadController) {
        const controller = uploadController;
        uploadController = null;
        uploadInProgress = false;
        try { controller.abort(); } catch { /* ignore */ }
      }
      const current = managedContext;
      managedContext = null;
      if (current?.context_id) deleteContextBestEffort(current.context_id);
    }

    function renderUploadProgress(progress, file, complete = false) {
      if (uploadProgressBox) uploadProgressBox.hidden = false;
      const percent = Math.min(100, Math.max(0, Math.round(Number(progress?.percent) || 0)));
      if (uploadProgressBar) uploadProgressBar.style.width = `${percent}%`;
      if (uploadProgressText) {
        const loaded = Math.max(0, Number(progress?.loaded) || 0);
        const total = Math.max(
          0,
          Number(progress?.total) || (Number.isFinite(file?.size) ? Number(file.size) : 0)
        );
        uploadProgressText.textContent = complete
          ? "Upload concluído."
          : `Enviando ${file?.name || "contexto"}… ${percent}% (${formatBytes(loaded)} de ${formatBytes(total)})`;
      }
    }

    function renderManagedContext() {
      const managed = contextSource !== "server";
      const serverPane = $m(".js-build-server-context");
      if (serverPane) serverPane.hidden = managed;
      modal.body.querySelectorAll("[data-build-pane]").forEach((pane) => {
        if (pane.dataset.buildPane === "server") return;
        pane.hidden = pane.dataset.buildPane !== contextSource;
      });
      if (managedBox) managedBox.hidden = !managed;
      if (!managedSummary) return;
      if (!managedContext) {
        managedSummary.innerHTML = `<div class="build-context-empty">Nenhum contexto gerenciado ativo. Envie um arquivo .tar.gz ou clone um repositório Git.</div>`;
        return;
      }
      const sourceLabel = managedContext.source === "git" ? "Git" : "Upload .tar.gz";
      const badges = [
        `<span class="badge badge-slate">${esc(String(managedContext.files ?? 0))} arquivo(s)</span>`,
        `<span class="badge badge-slate">${esc(formatBytes(Number(managedContext.bytes) || 0))}</span>`,
        managedContext.has_dockerfile
          ? `<span class="badge badge-green">Dockerfile incluído</span>`
          : `<span class="badge badge-slate">Sem Dockerfile</span>`,
      ];
      const expires = managedContext.expires_at ? formatDate(managedContext.expires_at) : "";
      managedSummary.innerHTML = `
        <div class="build-context-card" role="status">
          <div class="build-context-card-main">
            <span class="eyebrow">Contexto gerenciado · ${esc(sourceLabel)}</span>
            <strong>${esc(managedContext.label || managedContext.context_id || "contexto")}</strong>
            <div class="build-context-meta">
              <code>${esc(managedContext.context_id || "")}</code>
              ${badges.join("")}
              ${expires ? `<span class="build-context-expiry">${icon("clock", 12)} ${esc(expires)}</span>` : ""}
            </div>
          </div>
          <button type="button" class="btn btn-ghost btn-sm" data-build-action="discard-context">${icon("trash", 13)} Descartar</button>
        </div>`;
    }

    function setManagedContext(payload) {
      const previous = managedContext;
      managedContext = payload && typeof payload === "object" ? { ...payload } : null;
      if (
        previous?.context_id
        && previous.context_id !== managedContext?.context_id
      ) {
        deleteContextBestEffort(previous.context_id);
      }
      if (dockerfileEditor) {
        const content = managedContext?.dockerfile_content;
        dockerfileEditor.value = typeof content === "string" ? content : "";
        if (managedContext?.context_id) {
          dockerfileEditor.dataset.contextId = managedContext.context_id;
        } else {
          delete dockerfileEditor.dataset.contextId;
        }
      }
      showInlineAlert(managedAlert, "");
      renderManagedContext();
      updatePreview();
    }

    function setContextSource(source) {
      contextSource = ["server", "upload", "git"].includes(source) ? source : "server";
      modal.body.querySelectorAll('input[name="build-context-source"]').forEach((input) => {
        input.checked = input.value === contextSource;
      });
      renderManagedContext();
      updatePreview();
    }

    async function discardManagedContext() {
      showInlineAlert(managedAlert, "");
      if (uploadInProgress) {
        showInlineAlert(
          managedAlert,
          "Aguarde o upload terminar ou cancele antes de descartar o contexto.",
          "warning"
        );
        return;
      }
      const current = managedContext;
      if (!current?.context_id) return;
      try {
        await api.images.deleteContext(current.context_id);
      } catch (error) {
        if (error?.status !== 404) {
          showInlineAlert(
            managedAlert,
            error?.message || "Falha ao descartar o contexto.",
            "error",
            error?.hint || ""
          );
          return;
        }
      }
      if (managedContext?.context_id === current.context_id) {
        managedContext = null;
        if (dockerfileEditor) {
          dockerfileEditor.value = "";
          delete dockerfileEditor.dataset.contextId;
        }
      }
      renderManagedContext();
      updatePreview();
      showInlineAlert(managedAlert, "Contexto descartado.", "info");
    }

    async function startUpload() {
      showInlineAlert(uploadAlert, "");
      if (uploadInProgress) return;
      const file = contextFileInput?.files?.[0];
      if (!file) {
        showInlineAlert(uploadAlert, "Selecione um arquivo .tar.gz para enviar.", "error");
        contextFileInput?.focus?.();
        return;
      }
      if (Number(file.size) > BUILD_CONTEXT_MAX_UPLOAD_BYTES) {
        showInlineAlert(uploadAlert, "O arquivo excede o limite de 64 MiB.", "error");
        return;
      }
      const controller = new AbortController();
      uploadController = controller;
      uploadInProgress = true;
      if (uploadButton) setButtonLoading(uploadButton, true, "Enviando…");
      if (cancelUploadButton) cancelUploadButton.hidden = false;
      renderUploadProgress({ loaded: 0, total: file.size, percent: 0 }, file);
      try {
        const res = await api.images.uploadBuildContext(file, {
          filename: file.name,
          signal: controller.signal,
          onProgress: (progress) => {
            if (uploadController === controller) renderUploadProgress(progress, file);
          },
        });
        if (controller.signal.aborted) return;
        if (modal.closed) {
          deleteContextBestEffort(res?.context_id);
          return;
        }
        setManagedContext(res);
        renderUploadProgress({ loaded: file.size, total: file.size, percent: 100 }, file, true);
        showInlineAlert(
          uploadAlert,
          `Contexto pronto: ${res?.label || "upload"} (${res?.files ?? 0} arquivo(s), ${formatBytes(Number(res?.bytes) || 0)}).`,
          "info"
        );
        if (contextFileInput) contextFileInput.value = "";
      } catch (error) {
        if (error?.name === "AbortError") {
          if (!modal.closed) showInlineAlert(uploadAlert, "Upload cancelado.", "warning");
        } else if (!modal.closed) {
          showInlineAlert(
            uploadAlert,
            error?.message || "Falha ao enviar o contexto.",
            "error",
            error?.hint || ""
          );
        }
      } finally {
        if (uploadController === controller) {
          uploadController = null;
          uploadInProgress = false;
        }
        if (uploadButton) setButtonLoading(uploadButton, false);
        if (cancelUploadButton) cancelUploadButton.hidden = true;
      }
    }

    async function cloneContext() {
      showInlineAlert(gitAlert, "");
      if (cloning) return;
      const url = gitUrlInput?.value.trim() || "";
      const ref = gitRefInput?.value.trim() || "";
      if (!url) {
        showInlineAlert(gitAlert, "Informe a URL do repositório Git.", "error");
        gitUrlInput?.focus?.();
        return;
      }
      if (!/^https?:\/\//i.test(url)) {
        showInlineAlert(gitAlert, "A URL do repositório deve usar http:// ou https://.", "error");
        gitUrlInput?.focus?.();
        return;
      }
      cloning = true;
      if (cloneButton) setButtonLoading(cloneButton, true, "Clonando…");
      try {
        const res = await api.images.createGitContext({ url, ref });
        if (modal.closed) {
          deleteContextBestEffort(res?.context_id);
          return;
        }
        setManagedContext(res);
        showInlineAlert(gitAlert, `Repositório clonado: ${res?.label || url}.`, "info");
      } catch (error) {
        if (!modal.closed) {
          showInlineAlert(
            gitAlert,
            error?.message || "Falha ao clonar o repositório Git.",
            "error",
            error?.hint || ""
          );
        }
      } finally {
        cloning = false;
        if (cloneButton) setButtonLoading(cloneButton, false);
      }
    }

    function renderKv(kind) {
      const host = kind === "args" ? argsHost : labelsHost;
      if (!host) return;
      const maxValueLen = kind === "args" ? 32768 : 4096;
      host.innerHTML = rows[kind]
        .map((row) => buildKvRowHtml(row.key, row.value, maxValueLen))
        .join("");
    }

    function kvField(kind, index, field) {
      const host = kind === "args" ? argsHost : labelsHost;
      const row = host?.children[index];
      return row?.querySelector(`[data-build-kv-field="${field}"]`) || null;
    }

    function currentBuildForm() {
      const managed = contextSource !== "server";
      const contextId = managed ? String(managedContext?.context_id || "") : "";
      return {
        tag: tagInput.value.trim(),
        context: managed ? contextId : contextInput.value.trim(),
        contextId,
        managed,
        source: contextSource,
        dockerfile: dockerfileInput.value.trim(),
        dockerfileContent: managed ? String(dockerfileEditor?.value || "") : "",
        platform: platformInput.value.trim(),
        noCache: noCacheInput.checked,
        pull: pullInput.checked,
        target: targetInput.value.trim(),
        network: networkInput.value.trim(),
        noCacheFilter: noCacheFilterInput.value.trim(),
        cacheTo: cacheToInput.value.trim(),
        extraHosts: splitLines(extraHostsInput.value),
        cacheFrom: splitLines(cacheFromInput.value),
      };
    }

    function buildPreviewTokens(form) {
      const tokens = ["docker", "build", "-t", form.tag || "<tag>", "--progress", "plain"];
      if (form.dockerfile) tokens.push("-f", form.dockerfile);
      if (form.noCache) tokens.push("--no-cache");
      if (form.platform) tokens.push("--platform", form.platform);
      for (const row of rows.args) {
        const key = row.key.trim();
        if (!key) continue;
        tokens.push("--build-arg", `${key}=${buildPreviewValue(key, row.value)}`);
      }
      if (form.target) tokens.push("--target", form.target);
      for (const row of rows.labels) {
        const key = row.key.trim();
        if (!key) continue;
        tokens.push("--label", `${key}=${buildPreviewValue(key, row.value)}`);
      }
      if (form.pull) tokens.push("--pull");
      if (form.network) tokens.push("--network", form.network);
      for (const host of form.extraHosts) tokens.push("--add-host", host);
      for (const ref of form.cacheFrom) tokens.push("--cache-from", ref);
      if (form.cacheTo) tokens.push("--cache-to", form.cacheTo);
      if (form.noCacheFilter) tokens.push("--no-cache-filter", form.noCacheFilter);
      tokens.push(form.context || "<contexto>");
      return tokens;
    }

    function updatePreview() {
      if (!previewEl) return;
      previewEl.textContent = joinArgs(buildPreviewTokens(currentBuildForm()));
    }

    function historyBadgeHtml(entry) {
      const badges = [];
      if (entry.no_cache) badges.push(`<span class="badge badge-amber">--no-cache</span>`);
      if (entry.pull) badges.push(`<span class="badge badge-blue">--pull</span>`);
      if (entry.target) badges.push(`<span class="badge badge-purple">--target ${esc(entry.target)}</span>`);
      if (entry.network) badges.push(`<span class="badge badge-slate">--network ${esc(entry.network)}</span>`);
      if (entry.extra_hosts.length) badges.push(`<span class="badge badge-slate">${entry.extra_hosts.length} host(s)</span>`);
      if (entry.cache_from.length) badges.push(`<span class="badge badge-slate">${entry.cache_from.length} cache</span>`);
      if (entry.cache_to) badges.push(`<span class="badge badge-slate">--cache-to</span>`);
      if (entry.no_cache_filter) badges.push(`<span class="badge badge-slate">--no-cache-filter</span>`);
      return badges.join("");
    }

    function renderHistory() {
      history = loadBuildHistory();
      const clearBtn = $m('[data-build-action="clear-history"]');
      if (clearBtn) clearBtn.disabled = !history.length;
      if (!historyHost) return;
      if (!history.length) {
        historyHost.innerHTML = `<div class="build-history-empty">Nenhum build recente neste navegador.</div>`;
        return;
      }
      historyHost.innerHTML = history.map((entry, idx) => {
        const date = entry.createdAt ? formatDate(entry.createdAt) : "";
        const badges = historyBadgeHtml(entry);
        const contextLabel = entry.context || "(contexto gerenciado)";
        return `<button type="button" class="build-history-item" data-build-history="${idx}" title="Reutilizar configuração">
          <span class="build-history-main">
            <strong>${esc(entry.tag)}</strong>
            <span class="build-history-context">${esc(contextLabel)}</span>
          </span>
          <span class="build-history-meta">
            ${badges}
            ${date ? `<span class="build-history-date">${esc(date)}</span>` : ""}
          </span>
        </button>`;
      }).join("");
    }

    function loadHistoryEntry(idx) {
      const entry = history[idx];
      if (!entry) return;
      if (contextSource !== "server") setContextSource("server");
      tagInput.value = entry.tag;
      contextInput.value = entry.context;
      dockerfileInput.value = entry.dockerfile;
      platformInput.value = entry.platform;
      noCacheInput.checked = Boolean(entry.no_cache);
      pullInput.checked = Boolean(entry.pull);
      targetInput.value = entry.target;
      networkInput.value = entry.network;
      noCacheFilterInput.value = entry.no_cache_filter;
      cacheToInput.value = entry.cache_to;
      extraHostsInput.value = entry.extra_hosts.join("\n");
      cacheFromInput.value = entry.cache_from.join("\n");
      if (entry.target && advancedDetails) advancedDetails.open = true;
      let maskedCount = 0;
      const toRows = (source) => {
        const result = [];
        for (const [key, value] of Object.entries(source || {})) {
          if (value === SECRET_MASK) {
            maskedCount += 1;
            result.push({ key, value: "" });
          } else {
            result.push({ key, value });
          }
        }
        return result.length ? result : [{ key: "", value: "" }];
      };
      rows.args = toRows(entry.build_args);
      rows.labels = toRows(entry.labels);
      renderKv("args");
      renderKv("labels");
      updatePreview();
      if (maskedCount > 0) {
        showInlineAlert(
          alertBox,
          "Valores sensíveis não são restaurados do histórico. Informe-os novamente antes de construir.",
          "warning"
        );
      } else {
        showInlineAlert(alertBox, "");
      }
      tagInput.focus();
    }

    function applyTemplate(name) {
      const template = BUILD_TEMPLATES[name];
      if (!template) return;
      if (template.dockerfile && !dockerfileInput.value.trim()) {
        dockerfileInput.value = template.dockerfile;
      }
      if (template.target) {
        targetInput.value = template.target;
        if (advancedDetails) advancedDetails.open = true;
      }
      for (const [key, value] of template.args || []) {
        let row = rows.args.find((entry) => entry.key.trim() === key);
        if (!row) row = rows.args.find((entry) => !entry.key.trim() && entry.value === "");
        if (!row) {
          row = { key: "", value: "" };
          rows.args.push(row);
        }
        row.key = key;
        row.value = value;
      }
      renderKv("args");
      updatePreview();
      modal.body.querySelectorAll("[data-build-template]").forEach((btn) => {
        btn.setAttribute("aria-pressed", String(btn.dataset.buildTemplate === name));
      });
      showInlineAlert(alertBox, `Modelo ${template.label} aplicado aos argumentos de build.`, "info");
    }

    function validateBuildForm() {
      const form = currentBuildForm();
      if (!form.tag) {
        return { error: "Informe a tag da imagem (ex.: minha-app:latest).", focus: tagInput };
      }
      if (
        form.tag.length > 512
        || form.tag.startsWith("-")
        || hasPythonWhitespace(form.tag)
        || /[\x00-\x1f\x7f]/.test(form.tag)
      ) {
        return { error: "Referência de imagem inválida (sem espaços).", focus: tagInput };
      }
      if (form.managed) {
        if (!form.contextId) {
          if (form.source === "git") {
            return { error: "Clone um repositório Git para preparar o contexto do build.", focus: gitUrlInput };
          }
          return { error: "Envie um arquivo .tar.gz para preparar o contexto do build.", focus: contextFileInput };
        }
        if (form.source === "server") {
          return { error: "Selecione uma origem de contexto gerenciado válida.", focus: contextInput };
        }
      } else {
        if (!form.context) {
          return { error: "Informe o diretório de contexto do build.", focus: contextInput };
        }
        if (form.context.length > 4096 || /[\x00-\x1f\x7f]/.test(form.context)) {
          return { error: "Caminho de contexto inválido.", focus: contextInput };
        }
      }
      if (form.dockerfile.length > 4096 || /[\x00-\x1f\x7f]/.test(form.dockerfile)) {
        return { error: "Caminho do Dockerfile inválido.", focus: dockerfileInput };
      }
      if (form.managed && form.dockerfile) {
        const normalizedDockerfile = form.dockerfile.replace(/^\.\//, "");
        if (
          normalizedDockerfile.startsWith("/")
          || /^[A-Za-z]:/.test(normalizedDockerfile)
          || normalizedDockerfile.includes("\\")
          || normalizedDockerfile.split("/").some((part) => !part || part === "." || part === "..")
        ) {
          return {
            error: "No contexto gerenciado, use um Dockerfile com caminho relativo dentro do contexto.",
            focus: dockerfileInput,
          };
        }
      }
      if (form.managed && form.dockerfileContent && form.dockerfileContent.trim()) {
        if (buildUtf8Bytes(form.dockerfileContent) > BUILD_DOCKERFILE_MAX_BYTES) {
          return {
            error: "O conteúdo do Dockerfile excede o limite de 256 KiB.",
            focus: dockerfileEditor,
          };
        }
        if (hasInvalidDockerfileControl(form.dockerfileContent)) {
          return {
            error: "O conteúdo do Dockerfile contém caracteres de controle inválidos.",
            focus: dockerfileEditor,
          };
        }
      }
      if (
        form.platform
        && (form.platform.length > 128 || !BUILD_PLATFORM_RE.test(form.platform))
      ) {
        return {
          error: "Plataforma inválida. Use o formato os/arch ou os/arch/variant (ex.: linux/amd64, linux/arm/v7).",
          focus: platformInput,
        };
      }
      if (form.target && !BUILD_STAGE_RE.test(form.target)) {
        return {
          error: "Nome de estágio inválido para --target (use letras, números, '_', '.' ou '-').",
          focus: targetInput,
        };
      }
      if (form.network && !BUILD_NETWORK_RE.test(form.network)) {
        return {
          error: "Rede de build inválida. Use default, host, none, bridge ou o nome de uma rede Docker.",
          focus: networkInput,
        };
      }
      if (form.noCacheFilter && !BUILD_STAGE_RE.test(form.noCacheFilter)) {
        return {
          error: "Nome de estágio inválido para --no-cache-filter (use letras, números, '_', '.' ou '-').",
          focus: noCacheFilterInput,
        };
      }
      if (form.cacheTo && (form.cacheTo.length > 512 || !BUILD_CACHE_TO_RE.test(form.cacheTo))) {
        return {
          error: "Destino de cache inválido (ex.: type=inline ou type=local,dest=/tmp/cache).",
          focus: cacheToInput,
        };
      }
      if (form.extraHosts.length > 64) {
        return { error: "Limite de 64 hosts extras excedido.", focus: extraHostsInput };
      }
      for (const host of form.extraHosts) {
        if (
          host.length > 512
          || host.startsWith("-")
          || !host.includes(":")
          || hasPythonWhitespace(host)
          || /[\x00-\x1f\x7f]/.test(host)
        ) {
          return {
            error: `Host extra inválido: "${host.slice(0, 80)}". Use o formato host:ip (ex.: api.local:10.0.0.5).`,
            focus: extraHostsInput,
          };
        }
      }
      if (form.cacheFrom.length > 32) {
        return { error: "Limite de 32 imagens de cache excedido.", focus: cacheFromInput };
      }
      const cacheSeen = new Set();
      const cacheFrom = [];
      for (const ref of form.cacheFrom) {
        if (
          ref.length > 512
          || ref.startsWith("-")
          || hasPythonWhitespace(ref)
          || /[\x00-\x1f\x7f]/.test(ref)
        ) {
          return {
            error: `Imagem de cache inválida: "${ref.slice(0, 80)}".`,
            focus: cacheFromInput,
          };
        }
        if (!cacheSeen.has(ref)) {
          cacheSeen.add(ref);
          cacheFrom.push(ref);
        }
      }

      const buildArgs = {};
      let argCount = 0;
      for (let i = 0; i < rows.args.length; i += 1) {
        const row = rows.args[i];
        const key = row.key.trim();
        const value = row.value;
        if (!key && value === "") continue;
        if (!key) {
          return {
            error: `Informe o nome do argumento de build na linha ${i + 1}.`,
            focus: kvField("args", i, "key"),
          };
        }
        if (key.length > 256 || key.includes("=") || /[\x00-\x1f\x7f]/.test(key)) {
          return {
            error: `Argumento de build inválido: "${key.slice(0, 80)}".`,
            focus: kvField("args", i, "key"),
          };
        }
        if (Object.prototype.hasOwnProperty.call(buildArgs, key)) {
          return {
            error: `Argumento de build duplicado: ${key}.`,
            focus: kvField("args", i, "key"),
          };
        }
        if (value.length > 32768 || /[\x00\r\n]/.test(value)) {
          return {
            error: `Valor inválido para o argumento de build ${key}.`,
            focus: kvField("args", i, "value"),
          };
        }
        argCount += 1;
        if (argCount > 128) {
          return { error: "Limite de 128 argumentos de build excedido.", focus: argsHost };
        }
        buildArgs[key] = value;
      }

      const labels = {};
      let labelCount = 0;
      for (let i = 0; i < rows.labels.length; i += 1) {
        const row = rows.labels[i];
        const key = row.key.trim();
        const value = row.value;
        if (!key && value === "") continue;
        if (!key) {
          return {
            error: `Informe o nome da label na linha ${i + 1}.`,
            focus: kvField("labels", i, "key"),
          };
        }
        if (key.length > 256 || key.includes("=") || /[\x00-\x1f\x7f]/.test(key)) {
          return {
            error: `Label inválida: "${key.slice(0, 80)}".`,
            focus: kvField("labels", i, "key"),
          };
        }
        if (Object.prototype.hasOwnProperty.call(labels, key)) {
          return {
            error: `Label duplicada: ${key}.`,
            focus: kvField("labels", i, "key"),
          };
        }
        if (value.length > 4096 || /[\x00-\x1f\x7f]/.test(value)) {
          return {
            error: `Valor inválido para a label ${key}.`,
            focus: kvField("labels", i, "value"),
          };
        }
        labelCount += 1;
        if (labelCount > 128) {
          return { error: "Limite de 128 labels excedido.", focus: labelsHost };
        }
        labels[key] = value;
      }

      return {
        form: { ...form, cacheFrom },
        buildArgs,
        labels,
      };
    }

    function buildPayload(validated) {
      const form = validated.form;
      const payload = {
        tag: form.tag,
        context: form.context,
        dockerfile: form.dockerfile,
        build_args: validated.buildArgs,
        no_cache: form.noCache,
        platform: form.platform,
      };
      if (form.managed) {
        payload.context = "";
        payload.context_id = form.contextId;
        if (form.dockerfileContent && form.dockerfileContent.trim()) {
          payload.dockerfile_content = form.dockerfileContent;
        }
      }
      if (form.target) payload.target = form.target;
      if (Object.keys(validated.labels).length) payload.labels = validated.labels;
      if (form.pull) payload.pull = true;
      if (form.network) payload.network = form.network;
      if (form.extraHosts.length) payload.extra_hosts = form.extraHosts;
      if (form.cacheFrom.length) payload.cache_from = form.cacheFrom;
      if (form.cacheTo) payload.cache_to = form.cacheTo;
      if (form.noCacheFilter) payload.no_cache_filter = form.noCacheFilter;
      return payload;
    }

    async function run() {
      if (running) return;
      showInlineAlert(alertBox, "");
      if (successHost) successHost.innerHTML = "";
      if (closeBtn) closeBtn.textContent = "Cancelar";
      const validation = validateBuildForm();
      if (validation.error) {
        showInlineAlert(alertBox, validation.error, "error");
        validation.focus?.focus?.();
        return;
      }
      const payload = buildPayload(validation);
      const tag = payload.tag;
      running = true;
      modal.setDismissible(false);
      setButtonLoading(submit, true, "Construindo…");
      const controller = new AbortController();
      const progressUi = createImageStreamPanel(progressHost, {
        label: `Construindo ${tag}…`,
        onCancel: () => controller.abort(),
      });
      progressUi?.panel?.scrollIntoView?.({ block: "nearest" });
      let sawProgress = false;
      let succeeded = false;
      let cancelled = false;
      let failure = null;
      let res = null;
      try {
        if (typeof api.images.buildStream === "function") {
          try {
            res = await api.images.buildStream(payload, {
              signal: controller.signal,
              onProgress: streamProgressHandler(progressUi, {
                statusText: "Construindo…",
                onProgress: (event) => {
                  if (String(event?.line || "").trim()) sawProgress = true;
                },
              }),
            });
            succeeded = true;
          } catch (error) {
            if (error?.name === "AbortError") throw error;
            if (!sawProgress && isStreamUnavailableError(error)) {
              progressUi?.setStatus("Modo compatível…");
              res = await api.withAbortSignal(controller.signal, async () => {
                return await api.images.build(payload);
              });
              if (controller.signal.aborted) throw createAbortError();
              succeeded = true;
            } else {
              throw error;
            }
          }
        } else {
          res = await api.withAbortSignal(controller.signal, async () => {
            return await api.images.build(payload);
          });
          if (controller.signal.aborted) throw createAbortError();
          succeeded = true;
        }
      } catch (error) {
        if (error?.name === "AbortError") cancelled = true;
        else failure = error;
      } finally {
        running = false;
      }
      if (cancelled) {
        modal.setDismissible(true);
        setButtonLoading(submit, false);
        progressUi?.finish();
        progressUi?.remove();
        showInlineAlert(alertBox, "Build cancelado.", "warning");
        return;
      }
      if (!succeeded) {
        modal.setDismissible(true);
        setButtonLoading(submit, false);
        progressUi?.finish();
        progressUi?.setStatus("Falhou");
        showInlineAlert(alertBox, failure?.message || "Falha ao construir a imagem.", "error", failure?.hint || "");
        return;
      }
      modal.setDismissible(true);
      setButtonLoading(submit, false);
      if (closeBtn) closeBtn.textContent = "Fechar";
      progressUi?.finish();
      progressUi?.setStatus("Concluído");
      recordBuildHistory({ ...payload, createdAt: new Date().toISOString() });
      renderHistory();
      const message = res?.message || `Imagem '${tag}' construída.`;
      if (successHost) {
        successHost.innerHTML = `
          <div class="build-success" role="status">
            <div class="build-success-icon">${icon("check-circle", 20)}</div>
            <div class="build-success-main">
              <strong>Imagem construída com sucesso</strong>
              <p class="build-success-ref">${esc(tag)}</p>
              <p class="build-success-hint">Você já pode criar um container com esta imagem ou continuar ajustando o build.</p>
            </div>
            <div class="build-success-actions">
              <button type="button" class="btn btn-primary btn-sm" data-build-action="create-container">${icon("plus", 14)} Criar container</button>
            </div>
          </div>`;
        successHost.querySelector('[data-build-action="create-container"]')?.addEventListener("click", () => {
          modal.close();
          ctx.navigate(`/containers/new?image=${encodeURIComponent(tag)}`);
        });
      }
      toast(message, "success");
      await afterMutation();
    }

    renderKv("args");
    renderKv("labels");
    renderHistory();
    setContextSource("server");
    updatePreview();
    setTimeout(() => tagInput.focus(), 100);

    modal.body.addEventListener("input", (event) => {
      const target = event.target;
      if (!(target instanceof Element)) return;
      if (target.matches("[data-build-kv-field]")) {
        const rowEl = target.closest("[data-build-kv-row]");
        const host = target.closest("[data-build-kv]");
        if (rowEl && host) {
          const kind = host.dataset.buildKv === "labels" ? "labels" : "args";
          const index = Array.prototype.indexOf.call(host.children, rowEl);
          const row = rows[kind][index];
          if (row) {
            const field = target.dataset.buildKvField;
            if (field === "key" || field === "value") row[field] = target.value;
          }
        }
      }
      updatePreview();
    });

    modal.body.addEventListener("change", (event) => {
      const target = event.target;
      if (!(target instanceof Element)) return;
      if (target.matches('input[name="build-context-source"]')) {
        setContextSource(target.value);
        return;
      }
      if (target.matches("#build-context-file")) {
        showInlineAlert(uploadAlert, "");
        return;
      }
      if (target.matches("#build-no-cache, #build-pull")) updatePreview();
    });

    modal.body.addEventListener("click", (event) => {
      const target = event.target instanceof Element
        ? event.target.closest("[data-build-action], [data-build-template], [data-build-history]")
        : null;
      if (!target) return;
      if (target.hasAttribute("data-build-template")) {
        applyTemplate(target.dataset.buildTemplate);
        return;
      }
      if (target.hasAttribute("data-build-history")) {
        loadHistoryEntry(Number(target.dataset.buildHistory));
        return;
      }
      const action = target.dataset.buildAction;
      if (action === "add-arg" || action === "add-label") {
        const kind = action === "add-arg" ? "args" : "labels";
        rows[kind].push({ key: "", value: "" });
        renderKv(kind);
        kvField(kind, rows[kind].length - 1, "key")?.focus();
        updatePreview();
        return;
      }
      if (action === "remove-kv") {
        const rowEl = target.closest("[data-build-kv-row]");
        const host = target.closest("[data-build-kv]");
        if (rowEl && host) {
          const kind = host.dataset.buildKv === "labels" ? "labels" : "args";
          const index = Array.prototype.indexOf.call(host.children, rowEl);
          if (index >= 0) {
            rows[kind].splice(index, 1);
            if (!rows[kind].length) rows[kind].push({ key: "", value: "" });
            renderKv(kind);
            updatePreview();
          }
        }
        return;
      }
      if (action === "upload-context") {
        startUpload();
        return;
      }
      if (action === "cancel-upload") {
        try { uploadController?.abort(); } catch { /* ignore */ }
        return;
      }
      if (action === "clone-context") {
        cloneContext();
        return;
      }
      if (action === "discard-context") {
        discardManagedContext();
        return;
      }
      if (action === "clear-history") {
        saveBuildHistory([]);
        renderHistory();
        return;
      }
      if (action === "copy-preview") {
        copyWithToast(previewEl?.textContent || "", "Comando copiado.");
      }
    });

    modal.body.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return;
      const target = event.target;
      if (!(target instanceof Element)) return;
      if (target.matches("#build-context-git-url, #build-context-git-ref")) {
        event.preventDefault();
        if (!event.repeat) cloneContext();
        return;
      }
      if (
        target.matches(
          "#build-tag, #build-context, #build-dockerfile, #build-platform, #build-target, #build-network, #build-no-cache-filter, #build-cache-to"
        )
      ) {
        event.preventDefault();
        if (!event.repeat) run();
      }
    });

    submit.addEventListener("click", run);
  }
  function openPruneModal() {
    const modal = openModal({
      title: "Limpar imagens não utilizadas",
      subtitle: "docker image prune",
      iconName: "eraser",
      iconTone: "danger",
      body: `
        <div class="modal-stack">
          <div class="alert alert-warning">
            ${icon("alert-triangle", 17)}
            <div class="alert-body"><strong>Esta ação é irreversível.</strong> Imagens sem uso serão removidas do disco e precisarão ser baixadas ou construídas novamente.</div>
          </div>
          <div class="js-prune-alert"></div>
          <div class="check-list">
            <label class="check-option">
              <input type="checkbox" id="prune-all">
              <div><strong>Remover também imagens com tag não utilizadas (-a)</strong><span>Sem esta opção, apenas imagens dangling (sem tag) e sem containers associados são removidas.</span></div>
            </label>
          </div>
        </div>`,
      footer: `<button type="button" class="btn btn-ghost" data-modal-close>Cancelar</button>
        <button type="button" class="btn btn-danger" id="prune-submit">${icon("eraser", 15)} Limpar imagens</button>`,
    });
    const submit = modal.foot.querySelector("#prune-submit");
    submit.addEventListener("click", async () => {
      const all = modal.body.querySelector("#prune-all").checked;
      modal.setDismissible(false);
      setButtonLoading(submit, true, "Limpando…");
      try {
        const res = await api.images.prune(all);
        modal.close();
        toast(res.message || "Limpeza concluída.", "success");
        await afterMutation();
      } catch (error) {
        modal.setDismissible(true);
        setButtonLoading(submit, false);
        showInlineAlert(modal.body.querySelector(".js-prune-alert"), error?.message || "Falha ao limpar imagens.", "error", error?.hint || "");
      }
    });
  }

  function openRunModal(image, options = {}) {
    const ref = String(image?.reference || "");
    const displayName = String(image?.display_name || ref);
    const prefillCommand = typeof options.prefillCommand === "string" ? options.prefillCommand : "";
    const modal = openModal({
      title: "Executar comando com a imagem",
      subtitle: `${displayName} · container temporário (--rm)`,
      iconName: "terminal",
      size: "modal-lg",
      body: `
        <div class="modal-stack">
          <div class="js-run-alert"></div>
          <div class="field">
            <label for="img-run-command">Comando</label>
            <textarea id="img-run-command" class="textarea mono" rows="3" placeholder="ex.: cat /etc/os-release" spellcheck="false" autocomplete="off">${esc(prefillCommand)}</textarea>
            <div class="hint">Executado em um container temporário descartado ao final (<code>docker run --rm</code>). Use <code>Ctrl+Enter</code> para executar.</div>
          </div>
          <div class="form-grid">
            <label class="switch">
              <input type="checkbox" id="img-run-shell" checked>
              <span class="switch-track"></span>
              <span class="switch-text"><strong>Executar via shell</strong><span>Usa <code>/bin/sh -c "comando"</code> — permite pipes, <code>&amp;&amp;</code> e redirecionamentos.</span></span>
            </label>
            <div class="field">
              <label for="img-run-timeout">Tempo limite <span class="optional">segundos</span></label>
              <div class="input-group">
                <input type="number" class="input" id="img-run-timeout" min="1" max="300" value="60">
                <span class="input-suffix">1–300</span>
              </div>
            </div>
          </div>
          <div class="console" id="img-run-console" hidden>
            <div class="console-head">
              <div class="console-head-left"><span class="console-dots"><i></i><i></i><i></i></span><span>Saída do comando</span></div>
              <button type="button" class="btn-icon btn-icon-sm" id="img-run-copy" title="Copiar saída">${icon("copy", 14)}</button>
            </div>
            <pre class="console-body tall" id="img-run-output"></pre>
            <div class="console-foot"><span id="img-run-status">—</span><span>docker run --rm</span></div>
          </div>
        </div>`,
      footer: `<button type="button" class="btn btn-ghost" data-modal-close>Fechar</button>
        <button type="button" class="btn btn-primary" id="img-run-submit">${icon("play", 14)} Executar</button>`,
    });
    const $m = (sel) => modal.body.querySelector(sel);
    const commandEl = $m("#img-run-command");
    const shellEl = $m("#img-run-shell");
    const timeoutEl = $m("#img-run-timeout");
    const consoleEl = $m("#img-run-console");
    const outputEl = $m("#img-run-output");
    const statusEl = $m("#img-run-status");
    const alertBox = $m(".js-run-alert");
    const submit = modal.foot.querySelector("#img-run-submit");
    let lastOutput = "";
    let running = false;

    async function run() {
      if (running) return;
      const command = commandEl.value.trim();
      if (!command) {
        showInlineAlert(alertBox, "Digite um comando para executar.", "error");
        commandEl.focus();
        return;
      }
      const timeout = Math.min(300, Math.max(1, Number(timeoutEl.value) || 60));
      showInlineAlert(alertBox, "");
      running = true;
      setButtonLoading(submit, true, "Executando…");
      consoleEl.hidden = false;
      outputEl.textContent = "Executando comando…";
      statusEl.textContent = "Em execução…";
      try {
        const res = await api.images.run({ image: ref, command, shell: shellEl.checked, timeout });
        lastOutput = res.output || "";
        outputEl.textContent = res.output || "(sem saída)";
        const exitCode = safeInt(res.exit_code, null);
        if (exitCode === 0) {
          statusEl.innerHTML = `<span class="badge badge-green">${icon("check", 12)} código 0 · sucesso</span>`;
        } else {
          const codeLabel = exitCode === null ? "—" : esc(exitCode);
          statusEl.innerHTML = `<span class="badge badge-red">código ${codeLabel}${exitCode === 127 ? " · comando não encontrado" : ""}</span>`;
        }
        if (res.truncated) statusEl.innerHTML += ` <span class="badge badge-amber">saída truncada</span>`;
        outputEl.scrollTop = outputEl.scrollHeight;
      } catch (error) {
        consoleEl.hidden = true;
        showInlineAlert(alertBox, error?.message || "Falha ao executar o comando.", "error", error?.hint || "");
      } finally {
        running = false;
        setButtonLoading(submit, false);
      }
    }
    submit.addEventListener("click", run);
    commandEl.addEventListener("keydown", (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
        event.preventDefault();
        if (!event.repeat) run();
      }
    });
    $m("#img-run-copy").addEventListener("click", () => { if (lastOutput) copyWithToast(lastOutput, "Saída copiada."); });
    setTimeout(() => commandEl.focus(), 120);
  }

  async function openInspectModal(image) {
    const ref = image.reference;
    const modal = openModal({
      title: "Inspecionar imagem",
      subtitle: image.display_name || ref,
      iconName: "eye",
      size: "modal-xl",
      body: `<div class="loading-block"><span class="spinner"></span> Inspecionando imagem…</div>`,
      footer: `<button type="button" class="btn btn-ghost" data-modal-close>Fechar</button>
        <button type="button" class="btn btn-secondary" id="inspect-copy" disabled>${icon("copy", 14)} Copiar JSON</button>`,
    });
    const copyBtn = modal.foot.querySelector("#inspect-copy");
    try {
      const data = await api.images.inspect(ref);
      const pretty = JSON.stringify(data, null, 2);
      const masked = JSON.stringify(maskInspectData(data), null, 2);
      const hasSecrets = pretty !== masked;
      const config = data.Config || {};
      const envCount = Array.isArray(config.Env) ? config.Env.length : 0;
      const rows = [
        ["ID", `<span class="mono">${esc(data.Id || "—")}</span>`],
        ["Tags", (data.RepoTags || []).map((t) => `<span class="tag-chip mono">${esc(t)}</span>`).join(" ") || "<span class='dim'>nenhuma</span>"],
        ["Tamanho", esc(formatBytes(data.Size))],
        ["Criada", esc(data.Created || "—")],
        ["Plataforma", `${esc(data.Os || "?")} / ${esc(data.Architecture || "?")}`],
        ["Entrypoint", `<span class="mono">${esc((config.Entrypoint || []).join(" ") || "—")}</span>`],
        ["Comando padrão", `<span class="mono">${esc((config.Cmd || []).join(" ") || "—")}</span>`],
        ["Usuário", `<span class="mono">${esc(config.User || "root (padrão)")}</span>`],
        ["Portas expostas", Object.keys(config.ExposedPorts || {}).map((p) => `<span class="tag-chip mono">${esc(p)}</span>`).join(" ") || "<span class='dim'>nenhuma</span>"],
        ["Variáveis de ambiente", esc(`${envCount} variável(is)`)],
      ];
      modal.body.innerHTML = `
        <div class="modal-stack">
          <div class="detail-grid">${rows.map(([label, value]) => `<div class="detail-box"><span>${esc(label)}</span><div class="val">${value}</div></div>`).join("")}</div>
          ${hasSecrets ? `<div class="inline-flex" style="justify-content:flex-end"><button type="button" class="btn btn-secondary btn-sm" id="inspect-reveal" aria-pressed="false">${icon("eye", 14)} Revelar valores</button></div>` : ""}
          <pre class="code-block" id="inspect-json">${esc(masked)}</pre>
        </div>`;
      const jsonEl = modal.body.querySelector("#inspect-json");
      const revealBtn = modal.body.querySelector("#inspect-reveal");
      revealBtn?.addEventListener("click", () => {
        const showing = revealBtn.getAttribute("aria-pressed") === "true";
        const next = !showing;
        revealBtn.setAttribute("aria-pressed", String(next));
        revealBtn.innerHTML = `${icon(next ? "eye-off" : "eye", 14)} ${next ? "Ocultar valores" : "Revelar valores"}`;
        if (jsonEl) jsonEl.textContent = next ? pretty : masked;
      });
      copyBtn.disabled = false;
      copyBtn.title = "Copia o JSON exibido (valores mascarados salvo se revelados)";
      copyBtn.addEventListener("click", () => copyWithToast(jsonEl?.textContent || masked, "JSON copiado."));
    } catch (error) {
      modal.body.innerHTML = `<div class="alert alert-error">${icon("x-circle", 17)}<div class="alert-body"><strong>Erro ao inspecionar a imagem</strong><div class="mt-8">${esc(error?.message || "Falha desconhecida.")}</div>${error?.hint ? `<div class="hint mt-8">${esc(error.hint)}</div>` : ""}</div></div>`;
    }
  }

  function openTagModal(image) {
    const source = image.reference;
    const modal = openModal({
      title: "Marcar imagem com nova tag",
      subtitle: source,
      iconName: "tag",
      body: `
        <div class="modal-stack">
          <div class="js-tag-alert"></div>
          <div class="field">
            <label>Imagem de origem</label>
            <input class="input mono" value="${esc(source)}" disabled>
          </div>
          <div class="field">
            <label for="tag-target">Nova referência <span class="req">*</span></label>
            <input id="tag-target" class="input mono" placeholder="ex.: minha-app:v1" autocomplete="off" spellcheck="false">
            <div class="hint">Formato <code>repositorio:tag</code>. A imagem original continua existindo.</div>
          </div>
        </div>`,
      footer: `<button type="button" class="btn btn-ghost" data-modal-close>Cancelar</button>
        <button type="button" class="btn btn-primary" id="tag-submit">${icon("tag", 15)} Criar tag</button>`,
    });
    const input = modal.body.querySelector("#tag-target");
    const alertBox = modal.body.querySelector(".js-tag-alert");
    const submit = modal.foot.querySelector("#tag-submit");
    setTimeout(() => input.focus(), 100);
    let running = false;

    async function run() {
      if (running) return;
      const target = input.value.trim();
      if (!target) {
        showInlineAlert(alertBox, "Informe a nova referência (ex.: minha-app:v1).", "error");
        input.focus();
        return;
      }
      running = true;
      modal.setDismissible(false);
      setButtonLoading(submit, true, "Marcando…");
      try {
        const res = await api.images.tag(source, target);
        modal.close();
        toast(res.message || "Tag criada.", "success");
        await afterMutation();
      } catch (error) {
        modal.setDismissible(true);
        setButtonLoading(submit, false);
        showInlineAlert(alertBox, error?.message || "Falha ao criar a tag.", "error", error?.hint || "");
      } finally {
        running = false;
      }
    }
    submit.addEventListener("click", run);
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        if (!event.repeat) run();
      }
    });
  }

  function openDeleteModal(image) {
    const ref = image.reference;
    const modal = openModal({
      title: "Remover imagem",
      subtitle: image.display_name || ref,
      iconName: "trash",
      iconTone: "danger",
      body: `
        <div class="modal-stack">
          <div class="alert alert-warning">
            ${icon("alert-triangle", 17)}
            <div class="alert-body"><strong>Esta ação não pode ser desfeita.</strong> A imagem será removida do disco local. Containers existentes que usam esta imagem podem impedir a remoção.</div>
          </div>
          <div class="js-imgdel-alert"></div>
          <div class="confirm-text">Remover a imagem <strong class="mono">${esc(image.display_name || ref)}</strong>?</div>
          <div class="check-list">
            <label class="check-option">
              <input type="checkbox" id="imgdel-force">
              <div><strong>Forçar remoção (-f)</strong><span>Remove tags e referências mesmo que a imagem seja usada por containers parados ou múltiplas tags.</span></div>
            </label>
          </div>
        </div>`,
      footer: `<button type="button" class="btn btn-ghost" data-modal-close>Cancelar</button>
        <button type="button" class="btn btn-danger" id="imgdel-submit">${icon("trash", 15)} Remover imagem</button>`,
    });
    const submit = modal.foot.querySelector("#imgdel-submit");
    submit.addEventListener("click", async () => {
      const force = modal.body.querySelector("#imgdel-force").checked;
      modal.setDismissible(false);
      setButtonLoading(submit, true, "Removendo…");
      try {
        const res = await api.images.remove(ref, force);
        modal.close();
        toast(res.message || "Imagem removida.", "success");
        await afterMutation();
      } catch (error) {
        modal.setDismissible(true);
        setButtonLoading(submit, false);
        showInlineAlert(modal.body.querySelector(".js-imgdel-alert"), error?.message || "Falha ao remover a imagem.", "error", error?.hint || "");
      }
    });
  }

  function openKebab(anchor, image) {
    const ref = image.reference;
    const items = [
      { label: "Criar container com esta imagem", icon: "plus", onClick: () => ctx.navigate(`/containers/new?image=${encodeURIComponent(ref)}`) },
      { label: "Executar comando", icon: "play", onClick: () => openRunModal(image) },
      { label: "Inspecionar", icon: "eye", onClick: () => openInspectModal(image) },
      { label: "Criar tag", icon: "tag", onClick: () => openTagModal(image) },
    ];
    if (!image.dangling) {
      items.push({ separator: true });
      items.push({ label: "Copiar referência", icon: "copy", onClick: () => copyWithToast(ref, "Referência copiada.") });
      items.push({ label: "Copiar comando docker pull", icon: "terminal", onClick: () => copyWithToast(`docker pull ${ref}`, "Comando copiado.") });
    }
    items.push({ separator: true });
    items.push({ label: "Remover imagem", icon: "trash", danger: true, onClick: () => openDeleteModal(image) });
    openMenu(anchor, items);
  }

  /* ---------------------------------------------------------------------- */
  /* Eventos                                                                */
  /* ---------------------------------------------------------------------- */
  let searchTimer = null;
  let storeSearchTimer = null;

  searchInput.addEventListener("input", () => {
    query = searchInput.value;
    clearBtn.classList.toggle("hidden", !query);
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => { if (!destroyed) renderTable(); }, 110);
  });
  clearBtn.addEventListener("click", () => {
    searchInput.value = "";
    query = "";
    clearBtn.classList.add("hidden");
    renderTable();
    searchInput.focus();
  });

  if (sortSelect) {
    sortSelect.value = sortMode;
  }

  if (storeSearchInput) {
    storeSearchInput.addEventListener("input", () => {
      storeQuery = storeSearchInput.value;
      storeClearBtn?.classList.toggle("hidden", !storeQuery);
      clearTimeout(storeSearchTimer);
      storeSearchTimer = setTimeout(() => { if (!destroyed) renderStoreContent(); }, 110);
    });
  }
  storeClearBtn?.addEventListener("click", () => {
    if (storeSearchInput) storeSearchInput.value = "";
    storeQuery = "";
    storeClearBtn.classList.add("hidden");
    renderStoreContent();
    storeSearchInput?.focus();
  });

  tabsEl?.addEventListener("keydown", (event) => {
    if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return;
    if (!event.target.closest('[role="tab"]')) return;
    event.preventDefault();
    if (event.key === "Home") {
      setActiveTab("local", { focus: true });
    } else if (event.key === "End") {
      setActiveTab("store", { focus: true });
    } else {
      setActiveTab(activeTab === "store" ? "local" : "store", { focus: true });
    }
  });

  pageEl.addEventListener("change", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLElement)) return;
    if (target.matches("select[data-store-version]")) {
      const itemId = target.dataset.storeVersion || "";
      const item = storeItemById.get(itemId);
      if (!item) return;
      const idx = Number.parseInt(target.value, 10);
      const version = Number.isInteger(idx) ? item.versions[idx] : null;
      if (!version) return;
      storeVersionChoice.set(itemId, version.reference);
      refreshStoreCard(itemId);
      storeContentEl?.querySelector(`select[data-store-version="${itemId}"]`)?.focus({ preventScroll: true });
      return;
    }
    if (target === sortSelect) {
      sortMode = target.value;
      renderTable();
    }
  });

  async function handleStoreAction(btn) {
    const action = btn.dataset.storeAction || "";
    const ref = btn.dataset.ref || "";
    const itemId = btn.dataset.itemId || "";
    if (action === "pull") {
      await pullStoreImage(ref, { button: btn, itemId });
      return;
    }
    if (action === "use") {
      if (ref) ctx.navigate(`/containers/new?image=${encodeURIComponent(ref)}`);
      return;
    }
    if (action === "run") {
      const item = storeItemById.get(itemId);
      if (!item || !item.example_command) return;
      const version = selectedStoreVersion(item);
      const runRef = ref || version.reference;
      openRunModal(
        { reference: runRef, display_name: `${item.name} · ${version.label || version.tag}` },
        { prefillCommand: item.example_command },
      );
      return;
    }
    if (action === "copy-pull") {
      if (ref) copyWithToast(`docker pull ${ref}`, "Comando copiado.");
      return;
    }
    if (action === "copy-ref") {
      if (ref) copyWithToast(ref, "Referência copiada.");
      return;
    }
    if (action === "details") {
      const item = storeItemById.get(itemId);
      if (item) openStoreDetailsModal(item);
      return;
    }
    if (action === "filter-category") {
      const next = btn.dataset.category || "all";
      storeCategory = STORE_CATEGORY_IDS.includes(next) ? next : "all";
      renderStore();
      categoryChipsEl?.querySelector(`[data-store-action="filter-category"][data-category="${storeCategory}"]`)?.focus({ preventScroll: true });
      return;
    }
    if (action === "toggle-local") {
      storeLocalOnly = !storeLocalOnly;
      renderStore();
      return;
    }
    if (action === "clear-store-filters") {
      storeQuery = "";
      storeCategory = "all";
      storeLocalOnly = false;
      if (storeSearchInput) storeSearchInput.value = "";
      storeClearBtn?.classList.add("hidden");
      renderStore();
      storeSearchInput?.focus();
      return;
    }
    if (action === "retry-store") {
      loadStore(true);
    }
  }

  pageEl.addEventListener("click", async (event) => {
    const tabBtn = event.target.closest('[role="tab"][data-tab]');
    if (tabBtn && pageEl.contains(tabBtn)) {
      setActiveTab(tabBtn.dataset.tab || "local");
      return;
    }

    const storeBtn = event.target.closest("[data-store-action]");
    if (storeBtn && pageEl.contains(storeBtn)) {
      await handleStoreAction(storeBtn);
      return;
    }

    const target = event.target.closest("[data-action]");
    if (!target || !pageEl.contains(target)) return;
    const action = target.dataset.action;
    const ref = target.dataset.ref || "";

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
    if (action === "pull") { openPullModal(); return; }
    if (action === "build") { openBuildModal(); return; }
    if (action === "prune") { openPruneModal(); return; }
    if (action === "open-store") { setActiveTab("store"); return; }
    if (action === "filter-status") {
      const next = target.dataset.status || "all";
      statusFilter = ["all", "used", "unused", "dangling"].includes(next) ? next : "all";
      updateFilterChips();
      renderTable();
      return;
    }
    if (action === "clear-filters" || action === "clear-search") {
      clearLocalFilters();
      return;
    }
    if (action === "copy-ref") {
      if (ref) copyWithToast(ref, "Referência copiada.");
      return;
    }

    const image = findImage(ref);
    if (!image) return;
    if (action === "use") {
      ctx.navigate(`/containers/new?image=${encodeURIComponent(ref)}`);
    } else if (action === "run") {
      openRunModal(image);
    } else if (action === "menu") {
      openKebab(target, image);
    }
  });

  setActiveTab(activeTab);
  await loadData(false);
  // Mantém o contador "do catálogo já baixadas" correto mesmo sem abrir a
  // aba da loja: o catálogo é local/offline e o carregamento é assíncrono.
  if (!destroyed && !storeLoaded && !storeLoading) loadStore();

  return {
    silentRefresh: async () => {
      if (loading || destroyed) return false;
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
      storeRequestSeq += 1;
      destroyed = true;
      clearTimeout(searchTimer);
      clearTimeout(storeSearchTimer);
    },
  };
}
