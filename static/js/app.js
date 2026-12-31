/* ==========================================================================
   DockPilot — bootstrap, roteador SPA e atualizações globais
   ========================================================================== */

import { api } from "./api.js";
import { ACCENT_IDS, appState, DEFAULT_SETTINGS } from "./state.js";
import { escapeHtml, errorPanel, closeMenu, hasOpenOverlay, toast } from "./ui.js";
import { formatBytes, safeInt } from "./utils.js";

import { dashboardPage } from "./pages/dashboard.js";
import { containersPage } from "./pages/containers.js";
import { imagesPage } from "./pages/images.js";
import { appsPage } from "./pages/apps.js";
import { editorPage } from "./pages/editor.js";
import { volumesPage } from "./pages/volumes.js";
import { networksPage } from "./pages/networks.js";
import { settingsPage } from "./pages/settings.js";
import { monitorPage } from "./pages/monitor.js";
import { helpPage } from "./pages/help.js";
import { toggleCommandPalette, isCommandPaletteOpen, closeCommandPalette } from "./components/command-palette.js";
import { openCleanupModal } from "./components/cleanup-modal.js";

const view = document.getElementById("view");
const sidebar = document.getElementById("sidebar");
const scrim = document.getElementById("sidebar-scrim");
const crumbEl = document.getElementById("topbar-crumb");
const refreshBtn = document.getElementById("topbar-refresh");
const newBtn = document.getElementById("topbar-new");
const searchBtn = document.getElementById("topbar-search");
const topbarUpdateEl = document.getElementById("topbar-update");
const topbarUpdateLabel = document.getElementById("topbar-update-label");
const sidebarVersionEl = document.getElementById("sidebar-version-text");
const DEFAULT_UPDATE_URL = "https://github.com/lalaio1/dockpilot/releases";

const routes = [
  { re: /^\/?$/, nav: "dashboard", crumb: "Visão geral", title: "Visão geral", page: dashboardPage },
  { re: /^\/containers\/?$/, nav: "containers", crumb: "Containers", title: "Containers", page: containersPage },
  { re: /^\/containers\/new\/?$/, nav: "containers", crumb: "Novo container", title: "Novo container", page: editorPage, editor: true, params: () => ({ mode: "create" }) },
  {
    re: /^\/containers\/([^/]+)\/edit\/?$/,
    nav: "containers",
    crumb: "Editar container",
    title: "Editar container",
    page: editorPage,
    editor: true,
    params: (match) => ({ mode: "edit", name: decodeURIComponent(match[1]) }),
  },
  { re: /^\/monitor\/?$/, nav: "monitor", crumb: "Monitoramento", title: "Monitoramento", page: monitorPage },
  { re: /^\/images\/?$/, nav: "images", crumb: "Imagens", title: "Imagens", page: imagesPage },
  { re: /^\/apps\/?$/, nav: "apps", crumb: "Aplicações", title: "Aplicações", page: appsPage },
  { re: /^\/volumes\/?$/, nav: "volumes", crumb: "Volumes", title: "Volumes", page: volumesPage },
  { re: /^\/networks\/?$/, nav: "networks", crumb: "Redes", title: "Redes", page: networksPage },
  { re: /^\/settings\/?$/, nav: "settings", crumb: "Configurações", title: "Configurações", page: settingsPage },
  { re: /^\/help\/?$/, nav: "help", crumb: "Ajuda", title: "Ajuda e guia rápido", page: helpPage },
];

let routeToken = 0;
let currentHandle = null;
let lastAutoRefresh = Date.now();
let lastCommittedHash = null;
let routeQueue = Promise.resolve();

/** Aplica preferências visuais (cor de destaque) e normaliza valores. */
function applySettings(settings = {}) {
  const merged = { ...DEFAULT_SETTINGS, ...(appState.settings || {}), ...(settings || {}) };
  const accent = ACCENT_IDS.includes(merged.accent) ? merged.accent : "amber";
  const monitor = Number(merged.monitor_interval);
  const refresh = Number(merged.refresh_interval);
  appState.settings = {
    ...merged,
    accent,
    monitor_interval: Number.isFinite(monitor) ? Math.min(30, Math.max(2, Math.round(monitor))) : DEFAULT_SETTINGS.monitor_interval,
    refresh_interval: Number.isFinite(refresh) ? Math.min(300, Math.max(0, Math.round(refresh))) : DEFAULT_SETTINGS.refresh_interval,
  };
  document.documentElement.dataset.accent = accent;
  window.dispatchEvent(new CustomEvent("dockpilot:settings", { detail: appState.settings }));
  return appState.settings;
}

document.documentElement.dataset.accent = "amber";

function getRoute() {
  const raw = window.location.hash.replace(/^#/, "") || "/";
  const qIndex = raw.indexOf("?");
  const path = qIndex >= 0 ? raw.slice(0, qIndex) : raw;
  const query = {};
  if (qIndex >= 0) {
    try {
      const params = new URLSearchParams(raw.slice(qIndex + 1));
      for (const [key, value] of params.entries()) query[key] = value;
    } catch { /* query inválida é ignorada */ }
  }
  for (const route of routes) {
    const match = path.match(route.re);
    if (match) {
      let params = {};
      try {
        params = route.params ? route.params(match) : {};
      } catch {
        params = {};
      }
      return { route, params, path, query };
    }
  }
  return { route: null, params: {}, path, query };
}

function navigate(path) {
  const target = path.startsWith("#") ? path : `#${path}`;
  if (window.location.hash === target) {
    handleRoute();
  } else {
    window.location.hash = target;
  }
}

function closeSidebar() {
  sidebar.classList.remove("open");
  scrim.classList.remove("open");
}

function openSidebar() {
  sidebar.classList.add("open");
  scrim.classList.add("open");
}

function setActiveNav(nav) {
  document.querySelectorAll("[data-nav]").forEach((el) => {
    el.classList.toggle("active", el.dataset.nav === nav);
  });
}

function setBadge(id, value) {
  const el = document.getElementById(id);
  if (!el) return;
  const count = safeInt(value, null);
  if (count === null) {
    el.classList.add("hidden");
    return;
  }
  el.textContent = String(count);
  el.classList.remove("hidden");
}

function setSidebarVersion(version) {
  const value = String(version || "").trim().replace(/^v/i, "");
  if (!sidebarVersionEl || !value) return;
  sidebarVersionEl.textContent = `DockPilot v${value}`;
}

function safeUpdateUrl(url) {
  try {
    const parsed = new URL(String(url || ""), window.location.origin);
    if (parsed.protocol === "https:" && (parsed.hostname === "github.com" || parsed.hostname === "www.github.com")) {
      return parsed.href;
    }
  } catch { /* URL inválida — usa fallback */ }
  return DEFAULT_UPDATE_URL;
}

function applyUpdateStatus(status) {
  if (!status || typeof status !== "object") return;
  if (status.current_version) setSidebarVersion(status.current_version);
  appState.updateInfo = status;
  if (!topbarUpdateEl) return;
  if (status.update_available && status.latest_version) {
    const latest = String(status.latest_version).trim().replace(/^v/i, "");
    topbarUpdateEl.href = safeUpdateUrl(status.release_url);
    topbarUpdateEl.title = `Nova versão v${latest} disponível. Clique para ver a release.`;
    if (topbarUpdateLabel) topbarUpdateLabel.textContent = `Atualização v${latest}`;
    topbarUpdateEl.dataset.version = latest;
    topbarUpdateEl.classList.remove("hidden");
    try {
      const key = `dockpilot:update-notified:${latest}`;
      if (window.sessionStorage.getItem(key) !== "1") {
        window.sessionStorage.setItem(key, "1");
        toast(`Nova versão v${latest} disponível.`, "info", {
          hint: "Abra Configurações para ver os detalhes da atualização.",
          duration: 7000,
        });
      }
    } catch { /* sessionStorage indisponível */ }
  } else {
    topbarUpdateEl.classList.add("hidden");
    topbarUpdateEl.removeAttribute("data-version");
  }
}

async function refreshUpdateStatus({ force = false } = {}) {
  try {
    const status = await api.system.update(force);
    applyUpdateStatus(status);
    return status;
  } catch {
    return null;
  }
}

function updateDockerPill(data) {
  const pill = document.getElementById("docker-pill");
  const title = document.getElementById("docker-pill-title");
  const sub = document.getElementById("docker-pill-sub");
  if (!pill || !title || !sub) return;

  if (data && data.connected) {
    pill.className = "docker-pill online";
    title.textContent = "Docker conectado";
    const info = data.info || {};
    const version = data.version || {};
    const cpus = safeInt(info.cpus, null);
    const cpusLabel = cpus !== null && cpus > 0 ? String(cpus) : "?";
    sub.textContent = `Engine ${version.server_version || info.server_version || ""} · ${cpusLabel} CPUs · ${formatBytes(info.memory_total)} RAM`;
    pill.title = `Docker ${version.server_version || ""} em ${info.name || "localhost"}. Clique para atualizar.`;
    setBadge("nav-badge-containers", info.containers ?? 0);
    setBadge("nav-badge-images", info.images ?? 0);
    const volDf = (data.disk_usage || []).find((item) => item.type === "Local Volumes");
    setBadge("nav-badge-volumes", volDf ? volDf.total_count : null);
  } else {
    pill.className = "docker-pill offline";
    title.textContent = "Docker indisponível";
    sub.textContent = data?.error || "Não foi possível conectar";
    pill.title = [data?.error, data?.hint].filter(Boolean).join(" — ") || "Clique para tentar novamente.";
    setBadge("nav-badge-containers", null);
    setBadge("nav-badge-images", null);
    setBadge("nav-badge-volumes", null);
  }
}

async function refreshChrome() {
  try {
    const data = await api.system.overview();
    appState.overview = data;
    if (data?.app?.version) setSidebarVersion(data.app.version);
    updateDockerPill(data);
    return data;
  } catch (error) {
    const data = { connected: false, error: error?.message || "Falha ao consultar o Docker", hint: error?.hint || "" };
    appState.overview = data;
    updateDockerPill(data);
    return data;
  }
}

async function showRouteError(error) {
  view.innerHTML = `
    <div class="page">
      <div class="page-head">
        <div class="page-head-main">
          <div class="eyebrow">Erro</div>
          <h1 class="page-title">Algo saiu do trilho</h1>
        </div>
      </div>
      ${errorPanel(error?.message || "Falha ao carregar a página.", error?.hint || "")}
      <div class="mt-16"><button type="button" class="btn btn-secondary" id="route-retry">Tentar novamente</button></div>
    </div>
  `;
  document.getElementById("route-retry")?.addEventListener("click", () => handleRoute());
}

async function runRouteChange() {
  const targetHash = window.location.hash || "#/";
  if (currentHandle?.beforeLeave) {
    let allowed = true;
    try {
      allowed = await currentHandle.beforeLeave();
    } catch {
      allowed = false;
    }
    if (!allowed) {
      const restore = lastCommittedHash || "#/";
      if ((window.location.hash || "#/") !== restore) {
        try {
          window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}${restore}`);
        } catch { /* ignore */ }
      }
      return;
    }
  }

  const token = ++routeToken;
  lastCommittedHash = targetHash;
  closeMenu();
  closeSidebar();
  if (currentHandle) {
    try { currentHandle.destroy?.(); } catch { /* ignore */ }
    currentHandle = null;
  }
  appState.currentPage = null;
  lastAutoRefresh = Date.now();

  const { route, params, path, query } = getRoute();

  if (!route) {
    setActiveNav("");
    crumbEl.textContent = "Página não encontrada";
    refreshBtn.classList.add("hidden");
    newBtn.classList.add("hidden");
    document.title = "Página não encontrada · DockPilot";
    view.innerHTML = `
      <div class="page">
        <div class="card card-pad">
          <div class="empty">
            <div class="empty-icon">
              <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M12 8v4"/><path d="M12 16h.01"/></svg>
            </div>
            <h3>Página não encontrada</h3>
            <p>A rota <code class="code-inline">${escapeHtml(path)}</code> não existe no DockPilot.</p>
            <a href="#/" class="btn btn-primary">Voltar para a visão geral</a>
          </div>
        </div>
      </div>
    `;
    return;
  }

  setActiveNav(route.nav);
  crumbEl.textContent = route.crumb;
  document.title = `${route.title} · DockPilot`;
  newBtn.classList.toggle("hidden", Boolean(route.editor));
  refreshBtn.classList.toggle("hidden", Boolean(route.editor));
  window.scrollTo({ top: 0, behavior: "auto" });

  const ctx = {
    view,
    params,
    query,
    navigate,
    path,
    refreshChrome,
    applySettings,
    openPalette: () => toggleCommandPalette({ navigate, onCleanup: () => ctx.openCleanup() }),
    openCleanup: ({ onDone = null, initialTargets = undefined } = {}) => openCleanupModal({
      initialTargets,
      onDone: async (result) => {
        try {
          await refreshChrome();
          if (typeof onDone === "function") await onDone(result);
          else if (currentHandle?.refresh) await currentHandle.refresh();
        } catch { /* a página será atualizada no próximo ciclo */ }
      },
    }),
    isCurrent: () => token === routeToken,
  };

  try {
    const handle = await route.page(ctx);
    if (token !== routeToken) {
      try { handle?.destroy?.(); } catch { /* ignore */ }
      return;
    }
    currentHandle = handle || null;
    appState.currentPage = handle?.silentRefresh ? handle : null;
  } catch (error) {
    if (token !== routeToken) return;
    if (error?.name === "AbortError") return;
    console.error("Erro ao carregar rota:", error);
    await showRouteError(error);
  }
}

function handleRoute() {
  const run = () => runRouteChange();
  routeQueue = routeQueue.then(run, run);
  return routeQueue;
}

async function manualRefresh() {
  refreshBtn.classList.add("is-spinning");
  try {
    const data = await refreshChrome();
    if (!data.connected) {
      toast(data.error || "Docker indisponível.", "error", { hint: data.hint || "" });
      if (currentHandle?.refresh) await currentHandle.refresh();
      else await handleRoute();
      return;
    }
    if (currentHandle?.refresh) await currentHandle.refresh();
    else await handleRoute();
  } catch (error) {
    toast(error?.message || "Não foi possível atualizar a página.", "error", { hint: error?.hint || "" });
  } finally {
    refreshBtn.classList.remove("is-spinning");
  }
}

/* --------------------------------------------------------------------------
   Eventos globais
   -------------------------------------------------------------------------- */
document.getElementById("menu-toggle")?.addEventListener("click", openSidebar);
scrim?.addEventListener("click", closeSidebar);
refreshBtn?.addEventListener("click", manualRefresh);
searchBtn?.addEventListener("click", () => {
  toggleCommandPalette({
    navigate,
    onCleanup: () => {
      const cleanup = () => openCleanupModal({
        onDone: async () => {
          try {
            await refreshChrome();
            if (currentHandle?.refresh) await currentHandle.refresh();
          } catch { /* ignore */ }
        },
      });
      if (isCommandPaletteOpen()) closeCommandPalette();
      setTimeout(cleanup, 0);
    },
  });
});
document.getElementById("docker-pill")?.addEventListener("click", async () => {
  const data = await refreshChrome();
  if (data.connected) {
    toast("Conexão com o Docker verificada.", "success", { duration: 2200 });
  } else {
    toast(data.error || "Docker indisponível.", "error", { hint: data.hint || "" });
  }
});

window.addEventListener("hashchange", handleRoute);
window.addEventListener("resize", closeMenu);
window.addEventListener("dockpilot:update", (event) => applyUpdateStatus(event.detail));

document.addEventListener("keydown", (event) => {
  if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === "k") {
    // Com paleta aberta, fecha; com outro overlay (modal/drawer/terminal), não interfere.
    if (isCommandPaletteOpen()) {
      event.preventDefault();
      closeCommandPalette();
      return;
    }
    if (hasOpenOverlay()) return;
    event.preventDefault();
    toggleCommandPalette({
      navigate,
      onCleanup: () => {
        if (isCommandPaletteOpen()) closeCommandPalette();
        setTimeout(() => openCleanupModal({
          onDone: async () => {
            try {
              await refreshChrome();
              if (currentHandle?.refresh) await currentHandle.refresh();
            } catch { /* ignore */ }
          },
        }), 0);
      },
    });
  }
});

window.DockPilot = {
  navigate,
  refreshChrome,
  refreshCurrent: manualRefresh,
  toast,
  applySettings,
  openPalette: () => toggleCommandPalette({ navigate }),
};

/* --------------------------------------------------------------------------
   Eventos do Docker em tempo real (SSE) com debounce e reconexão
   -------------------------------------------------------------------------- */
let dockerEventsAbort = null;
let dockerEventsTimer = null;
let dockerRefreshTimer = null;
let dockerEventsRetry = 1500;

function scheduleDockerRefresh() {
  if (dockerRefreshTimer) clearTimeout(dockerRefreshTimer);
  dockerRefreshTimer = setTimeout(async () => {
    dockerRefreshTimer = null;
    if (document.hidden || hasOpenOverlay()) return;
    try {
      await refreshChrome();
      lastAutoRefresh = Date.now();
      const page = appState.currentPage;
      if (page?.silentRefresh) await page.silentRefresh();
      else if (currentHandle?.refresh) await currentHandle.refresh();
    } catch { /* o auto-refresh periódico continua como fallback */ }
  }, 400);
}

function scheduleDockerEventsReconnect() {
  if (dockerEventsTimer || document.hidden) return;
  dockerEventsTimer = setTimeout(() => {
    dockerEventsTimer = null;
    connectDockerEvents();
  }, dockerEventsRetry);
  dockerEventsRetry = Math.min(10000, dockerEventsRetry + 1500);
}

async function connectDockerEvents() {
  if (dockerEventsAbort) return;
  const controller = new AbortController();
  dockerEventsAbort = controller;
  const startedAt = Date.now();
  try {
    await api.streamSse(api.system.eventsStreamUrl(), {
      signal: controller.signal,
      onEvent: ({ event }) => {
        if (event === "docker") scheduleDockerRefresh();
      },
    });
    if (Date.now() - startedAt >= 5000) dockerEventsRetry = 1500;
  } catch (error) {
    if (error?.name === "AbortError") return;
    if (error?.status === 401 || error?.status === 403) return;
  } finally {
    if (dockerEventsAbort === controller) dockerEventsAbort = null;
  }
  scheduleDockerEventsReconnect();
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden && !dockerEventsAbort && !dockerEventsTimer) {
    dockerEventsRetry = 1500;
    connectDockerEvents();
  }
});

/* Auto-refresh de páginas que oferecem silentRefresh */
setInterval(async () => {
  const interval = Number(appState.settings?.refresh_interval || 0);
  if (!interval || interval <= 0) return;
  if (document.hidden) return;
  const handle = appState.currentPage;
  if (!handle?.silentRefresh) return;
  if (Date.now() - lastAutoRefresh < interval * 1000) return;
  if (hasOpenOverlay()) return;
  lastAutoRefresh = Date.now();
  try {
    const result = await handle.silentRefresh();
    // A atualização foi adiada porque o usuário abriu um menu/modal durante a busca:
    // libera uma nova tentativa assim que a camada for fechada.
    if (result === false) lastAutoRefresh = 0;
  } catch { /* silencioso */ }
}, 1000);

/* --------------------------------------------------------------------------
   Inicialização
   -------------------------------------------------------------------------- */
async function refreshAuthUi() {
  const form = document.getElementById("logout-form");
  try {
    const status = await api.auth.status();
    appState.authEnabled = Boolean(status?.auth_enabled);
  } catch {
    appState.authEnabled = false;
  }
  form?.classList.toggle("hidden", !appState.authEnabled);
}

async function boot() {
  try {
    const settings = await api.system.settings();
    applySettings(settings);
  } catch {
    applySettings(DEFAULT_SETTINGS);
  }
  await refreshAuthUi();
  await refreshChrome();
  await handleRoute();
  void refreshUpdateStatus();
}

boot();
connectDockerEvents();
