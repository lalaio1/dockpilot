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
            <button type="button" class="btn btn-ghost btn-sm" data-files-tool="clear-selection" disabled>Limpar seleção</button>
          </div>
          <div class="files-status" data-files-status role="status" aria-live="polite"></div>
        </div>
        <div class="js-files-alert"></div>
        <div class="files-tree-wrap">
          <div class="files-tree" data-files-tree role="tree" aria-label="Arquivos do container ${escapeHtml(containerName)}"></div>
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
    },
  });

  const $ = (selector) => modal.body.querySelector(selector);
  const treeEl = $("[data-files-tree]");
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
  const destEl = $("[data-files-dest]");
  const selectionEl = $("[data-files-selection]");
  const statusEl = $("[data-files-status]");

  function rootNode() {
    let root = nodes.get("/");
    if (!root) {
      root = createRootNode();
      nodes.set("/", root);
    }
    return root;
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
    actions.push(`<button type="button" class="files-act" data-files-action="copy" data-path="${pathAttr}" title="Copiar caminho" aria-label="Copiar caminho de ${nameAttr}">${icon("copy", 14)}</button>`);

    const childrenHtml = isDir && node.expanded ? renderChildren(node, visibleSet) : "";

    return `
      <div class="files-node files-node-${escapeHtml(node.type)}${isSelected ? " is-selected" : ""}" role="treeitem" aria-selected="${isSelected}"${isDir ? ` aria-expanded="${node.expanded ? "true" : "false"}"` : ""} data-node-path="${pathAttr}">
        <div class="files-row${isActive ? " is-active" : ""}">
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
    if (selectionEl) {
      selectionEl.innerHTML = selected.size
        ? `${icon("check", 12)} ${escapeHtml(pluralize(selected.size, "item selecionado", "itens selecionados"))}`
        : `${icon("check", 12)} Nenhum item selecionado`;
    }
    if (statusEl) statusEl.textContent = state.status || "";
    if (clearSelectionBtn) clearSelectionBtn.disabled = selected.size === 0 || state.archiveBusy || state.uploadBusy;
    if (downloadBtn) downloadBtn.disabled = selected.size === 0 || state.archiveBusy || state.uploadBusy || state.refreshing;
    if (uploadBtn) uploadBtn.disabled = state.uploadBusy || state.refreshing || state.archiveBusy;
    if (refreshBtn) refreshBtn.disabled = state.refreshing || state.uploadBusy || state.archiveBusy;
    if (rootBtn) rootBtn.disabled = state.refreshing || state.uploadBusy || state.archiveBusy;
    if (workdirBtn) workdirBtn.disabled = state.refreshing || state.uploadBusy || state.archiveBusy;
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
    if (state.refreshing || state.uploadBusy || state.archiveBusy) return;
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
    if (!paths.length || state.archiveBusy || state.uploadBusy) return;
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
    if (!node || state.archiveBusy || state.uploadBusy) return;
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
    let draft = "";
    let editDirty = false;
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
          <div data-preview-body>
            <div class="loading-block"><span class="spinner"></span> Carregando pré-visualização…</div>
          </div>
        </div>
      `,
      footer: `
        <button type="button" class="btn btn-ghost" data-modal-close>Fechar</button>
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
    const copyBtn = previewModal.foot.querySelector("[data-preview-copy]");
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

    function syncPreviewButtons() {
      editBtn.classList.toggle("hidden", editing);
      copyBtn.classList.toggle("hidden", editing);
      downloadBtn.classList.toggle("hidden", editing);
      cancelEditBtn.classList.toggle("hidden", !editing);
      saveBtn.classList.toggle("hidden", !editing);
      editBtn.disabled = saving || !preview || !preview.editable || Number(preview.size) > MAX_EDIT_BYTES;
      editBtn.title = editBtn.disabled && preview ? editableReason(preview) : "Editar arquivo";
      copyBtn.disabled = saving || editing || !preview || preview.binary;
      downloadBtn.disabled = saving;
      cancelEditBtn.disabled = saving;
      saveBtn.disabled = saving || !editDirty;
    }

    function renderPreviewMeta(data, { isEditing = false } = {}) {
      const chips = [
        `<span class="tag-chip mono">${escapeHtml(data.path || node.path)}</span>`,
        `<span class="tag-chip">${escapeHtml(formatBytes(data.size))}</span>`,
        `<span class="tag-chip">${escapeHtml(formatMtime(data.mtime))}</span>`,
      ];
      if (data.binary) chips.push(`<span class="badge badge-amber">binário</span>`);
      if (data.truncated) chips.push(`<span class="badge badge-blue">prévia limitada</span>`);
      if (isEditing) chips.push(`<span class="badge badge-amber">editando</span>`);
      previewMeta.innerHTML = chips.join("");
    }

    function renderTextView(data) {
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
      const pre = document.createElement("pre");
      pre.className = "files-preview-pre";
      pre.tabIndex = 0;
      pre.setAttribute("aria-label", `Conteúdo de ${node.name}`);
      if (data.content) {
        pre.textContent = data.content;
      } else {
        pre.textContent = "(arquivo vazio)";
        pre.classList.add("files-preview-empty");
      }
      wrap.appendChild(pre);
      previewBody.replaceChildren(wrap);
    }

    function renderPreviewView(data) {
      preview = data;
      previewAlert.replaceChildren();
      renderPreviewMeta(data);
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
      syncPreviewButtons();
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
      const textarea = document.createElement("textarea");
      textarea.className = "textarea mono files-edit-area";
      textarea.setAttribute("data-preview-editor", "");
      textarea.setAttribute("aria-label", `Editar conteúdo de ${node.name || node.path}`);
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
      updateInfo();
      textarea.addEventListener("input", () => {
        draft = textarea.value;
        editDirty = draft !== (preview?.content || "");
        updateInfo();
        syncPreviewButtons();
      });
      textarea.addEventListener("keydown", (event) => {
        if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
          event.preventDefault();
          if (!saving && editDirty) saveFile();
        }
      });
      foot.appendChild(info);
      wrap.append(infoAlert, textarea, foot);
      previewBody.replaceChildren(wrap);
      syncPreviewButtons();
      setTimeout(() => {
        if (!previewModal.closed) textarea.focus();
      }, 0);
    }

    function startEditing() {
      if (saving || !preview?.editable || Number(preview.size) > MAX_EDIT_BYTES) return;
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
      if (saving) return;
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
      if (saving || !editing || !preview) return;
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
    loadPreview();
  }

  function triggerUploadPicker() {
    if (state.uploadBusy) return;
    fileInput.value = "";
    fileInput.click();
  }

  async function handleFilesPicked(files) {
    if (!files.length || state.uploadBusy) return;
    const dest = state.activeDir;
    state.uploadBusy = true;
    state.status = `Enviando ${pluralize(files.length, "arquivo", "arquivos")} para ${dest}…`;
    showInlineAlert(alertHost, "");
    setButtonLoading(uploadBtn, true, "Enviando…");
    updateToolbar();
    let sent = 0;
    const failures = [];
    try {
      for (let i = 0; i < files.length; i += 1) {
        if (closed) break;
        const file = files[i];
        state.status = `Enviando ${i + 1} de ${files.length}: ${file.name}`;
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
            result = await api.containers.uploadFile(containerName, dest, file.name, file, { overwrite: false });
          } catch (error) {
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
              if (!confirmed) {
                failures.push({
                  name: file.name,
                  message: "Envio cancelado: o arquivo já existe.",
                  hint: "",
                  canceled: true,
                });
                continue;
              }
              result = await api.containers.uploadFile(containerName, dest, file.name, file, { overwrite: true });
            } else {
              throw error;
            }
          }
          sent += 1;
          if (result?.overwritten) {
            toast(`Arquivo "${file.name}" substituído em ${dest}.`, "success", { duration: 3200 });
          }
        } catch (error) {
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
        if (sent > 0 && !failures.length) {
          toast(`${pluralize(sent, "arquivo enviado", "arquivos enviados")} para ${dest}.`, "success");
        } else if (sent > 0) {
          toast(`${pluralize(sent, "arquivo enviado", "arquivos enviados")}; ${pluralize(failures.length, "falha", "falhas")}.`, "warning");
        }
        if (failures.length) {
          const first = failures[0];
          const extra = failures.length > 1 ? ` (+${failures.length - 1} outro(s))` : "";
          showInlineAlert(alertHost, `${first.name}: ${first.message}${extra}`, "error", first.hint || "");
          if (!first.canceled) toastApiError({ message: first.message, hint: first.hint || "" });
        }
      }
    } finally {
      state.uploadBusy = false;
      state.status = "";
      if (!closed) {
        setButtonLoading(uploadBtn, false);
        updateToolbar();
        render();
      }
    }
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
    const toolBtn = event.target.closest("[data-files-tool]");
    if (toolBtn && modal.body.contains(toolBtn)) {
      await handleTool(toolBtn.dataset.filesTool, toolBtn);
      return;
    }
    const actionBtn = event.target.closest("[data-files-action]");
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
        showInlineAlert(alertHost, `Selecione no máximo ${MAX_SELECTION} itens por download.`, "warning");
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
