/* ==========================================================================
   DockPilot — página Containers
   ========================================================================== */

import { api } from "../api.js";
import { appState, shouldConfirmDestructive } from "../state.js";
import { openTerminal } from "../terminal.js";
import {
  openMenu,
  icon,
  escapeHtml,
  rawHtml,
  iconBadge,
  toast,
  toastApiError,
  setButtonLoading,
  emptyState,
  errorPanel,
  showInlineAlert,
  confirmDialog,
  hasOpenOverlay,
} from "../ui.js";
import { parsePortChips, pluralize } from "../utils.js";
import {
  openExecModal,
  openDeleteContainerModal,
  openContainerDrawer,
} from "../components/container-dialogs.js";
import { openHostTerminalModal } from "../components/host-terminal.js";
import { openContainerFilesModal } from "../components/container-files.js";

const FILTERS = [
  { id: "all", label: "Todos" },
  { id: "running", label: "Em execução" },
  { id: "exited", label: "Parados" },
  { id: "paused", label: "Pausados" },
];

function matchesFilter(container, filter) {
  if (filter === "all") return true;
  if (filter === "running") return container.state === "running";
  if (filter === "exited") return container.state === "exited" || container.state === "created" || container.state === "dead";
  if (filter === "paused") return container.state === "paused";
  return true;
}

function stateAvatarClass(state) {
  if (state === "running") return "avatar-running";
  if (state === "paused") return "avatar-paused";
  return "";
}

export async function containersPage(ctx) {
  const pageEl = document.createElement("div");
  pageEl.className = "page";
  ctx.view.replaceChildren(pageEl);

  let destroyed = false;
  let loading = false;
  let requestSeq = 0;
  let query = "";
  let filter = "all";
  let containers = [];
  let loadFailed = false;
  let loadError = null;
  let lastUpdated = null;
  let selected = new Set();
  let pendingOpen = typeof ctx.query?.open === "string" ? ctx.query.open : "";

  if (typeof ctx.query?.filter === "string" && FILTERS.some((f) => f.id === ctx.query.filter)) {
    filter = ctx.query.filter;
  }

  pageEl.innerHTML = `
    <div class="page-head">
      <div class="page-head-main">
        <div class="eyebrow">Gerenciar</div>
        <h1 class="page-title">Containers</h1>
        <p class="page-sub">Inicie, pare, inspecione e abra o terminal dos seus containers — com comandos de inicialização automáticos.</p>
      </div>
      <div class="page-actions">
        <button type="button" class="btn btn-secondary" data-action="refresh">${icon("refresh-cw", 16)} <span>Atualizar</span></button>
        <a href="#/containers/new" class="btn btn-primary">${icon("plus", 16)} Novo container</a>
      </div>
    </div>
    <div class="toolbar">
      <label class="search-box">
        ${icon("search", 16)}
        <input type="search" id="containers-search" placeholder="Buscar por nome, imagem, porta ou status…" autocomplete="off" spellcheck="false" aria-label="Buscar containers">
        <button type="button" class="search-clear hidden" id="containers-search-clear" aria-label="Limpar busca">${icon("x", 14)}</button>
      </label>
      <div class="chips" id="containers-filters" role="group" aria-label="Filtrar por status"></div>
      <span class="toolbar-spacer"></span>
      <span class="hint" id="containers-updated"></span>
    </div>
    <div class="js-containers-alert"></div>
    <div id="containers-bulk"></div>
    <div id="containers-content">
      <div class="loading-block"><span class="spinner"></span> Carregando containers…</div>
    </div>
  `;

  const $ = (selector) => pageEl.querySelector(selector);
  const searchInput = $("#containers-search");
  const clearBtn = $("#containers-search-clear");
  const filtersEl = $("#containers-filters");
  const contentEl = $("#containers-content");
  const updatedEl = $("#containers-updated");
  const alertEl = pageEl.querySelector(".js-containers-alert");
  const bulkEl = $("#containers-bulk");

  if (typeof ctx.query?.q === "string" && ctx.query.q) {
    query = ctx.query.q;
    searchInput.value = query;
    clearBtn.classList.remove("hidden");
  }

  function counts() {
    return {
      all: containers.length,
      running: containers.filter((c) => c.state === "running").length,
      exited: containers.filter((c) => matchesFilter(c, "exited")).length,
      paused: containers.filter((c) => c.state === "paused").length,
    };
  }

  function renderFilters() {
    const active = document.activeElement;
    const focusedFilter = active instanceof HTMLElement && filtersEl.contains(active) && active.dataset.filter
      ? active.dataset.filter
      : null;
    const c = counts();
    filtersEl.innerHTML = FILTERS.map((item) => `
      <button type="button" class="chip ${filter === item.id ? "active" : ""}" data-filter="${item.id}" aria-pressed="${filter === item.id}">
        ${escapeHtml(item.label)}
        <span class="chip-count">${c[item.id] ?? 0}</span>
      </button>
    `).join("");
    if (focusedFilter) {
      Array.from(filtersEl.querySelectorAll("[data-filter]"))
        .find((el) => el.dataset.filter === focusedFilter)
        ?.focus({ preventScroll: true });
    }
  }

  function visibleContainers() {
    const q = query.trim().toLowerCase();
    return containers.filter((c) => {
      if (!matchesFilter(c, filter)) return false;
      if (!q) return true;
      const haystack = [c.name, c.image, c.state, c.status, c.ports, c.networks, c.command, c.short_id]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      return haystack.includes(q);
    });
  }

  function rowHtml(c) {
    const name = escapeHtml(c.name);
    const running = c.state === "running";
    const paused = c.state === "paused";
    const chips = parsePortChips(c.ports);
    const initCount = Number(c.terminal_commands || 0);
    const pending = Boolean(c.has_pending_changes);
    const statusText = c.status && c.status !== c.state ? c.status : "";
    const checked = selected.has(c.name);
    return `
      <tr data-name="${name}" class="${checked ? "row-selected" : ""}">
        <td class="col-check">
          <input type="checkbox" class="row-check" data-select-name="${name}" ${checked ? "checked" : ""} aria-label="Selecionar container ${name}">
        </td>
        <td>
          <div class="cell-main">
            <div class="avatar ${stateAvatarClass(c.state)}">${icon("box", 17)}</div>
            <div style="min-width:0">
              <div class="cell-title">
                <button type="button" class="cell-title link" data-action="details" data-name="${name}" title="Abrir detalhes de ${name}">${name}</button>
              </div>
              <div class="cell-sub">
                <span class="mono" title="${escapeHtml(c.id || c.short_id || "")}">${escapeHtml(c.short_id || "")}</span>
                ${c.managed ? `<span class="badge badge-blue" title="Container criado pelo DockPilot">gerenciado</span>` : ""}
              </div>
            </div>
          </div>
        </td>
        <td>
          <div class="mono truncate" style="max-width:230px; font-size:12px" title="${escapeHtml(c.image)}">${escapeHtml(c.image)}</div>
          ${statusText ? `<div class="cell-sub"><span class="truncate" style="max-width:230px" title="${escapeHtml(statusText)}">${escapeHtml(statusText)}</span></div>` : ""}
        </td>
        <td>${iconBadge(c.state)}</td>
        <td>
          ${chips.length
            ? `<div class="cell-stack">${chips.slice(0, 3).map((p) => `<span class="tag-chip mono" style="font-size:10.6px">${escapeHtml(p)}</span>`).join("")}${chips.length > 3 ? `<span class="hint">+${chips.length - 3} porta(s)</span>` : ""}</div>`
            : `<span class="dim">—</span>`}
        </td>
        <td>
          <div class="cell-stack">
            ${initCount > 0
              ? `<span class="badge badge-purple" title="${initCount} comando(s) de inicialização serão executados ao abrir o terminal">${icon("zap", 11)} ${initCount} init</span>`
              : `<span class="dim" title="Nenhum comando de inicialização configurado">—</span>`}
            ${pending ? `<span class="badge badge-amber" title="Há alterações de configuração salvas que ainda não foram aplicadas ao container">${icon("alert-triangle", 11)} pendente</span>` : ""}
          </div>
        </td>
        <td class="col-actions">
          <div class="actions-inline">
            ${running
              ? `<button type="button" class="btn-icon btn-icon-sm" data-action="files" data-name="${name}" title="Navegar pelos arquivos do container" aria-label="Arquivos de ${name}">${icon("folder", 15)}</button>`
              : ""}
            ${running
              ? `<button type="button" class="btn-icon btn-icon-sm accent" data-action="terminal" data-name="${name}" title="Abrir terminal web">${icon("terminal", 15)}</button>`
              : ""}
            <button type="button" class="btn-icon btn-icon-sm" data-action="host-terminal" data-name="${name}" title="Abrir no terminal do PC">${icon("command", 14)}</button>
            ${running
              ? `<button type="button" class="btn-icon btn-icon-sm danger" data-action="action" data-next="stop" data-name="${name}" title="Parar container">${icon("stop", 14)}</button>`
              : paused
                ? `<button type="button" class="btn-icon btn-icon-sm accent" data-action="action" data-next="unpause" data-name="${name}" title="Retomar container">${icon("play", 14)}</button>`
                : `<button type="button" class="btn-icon btn-icon-sm success" data-action="action" data-next="start" data-name="${name}" title="Iniciar container">${icon("play", 14)}</button>`}
            <span class="action-divider"></span>
            <button type="button" class="btn-icon btn-icon-sm" data-action="menu" data-name="${name}" title="Mais ações" aria-haspopup="menu">${icon("ellipsis", 16)}</button>
          </div>
        </td>
      </tr>
    `;
  }

  function renderBulkBar(rows = visibleContainers()) {
    if (!selected.size) {
      bulkEl.innerHTML = "";
      return;
    }
    const picked = containers.filter((c) => selected.has(c.name));
    const states = picked.map((c) => c.state);
    const canStart = states.some((s) => s === "created" || s === "exited" || s === "dead");
    const canStop = states.some((s) => s === "running" || s === "paused");
    const canPause = states.some((s) => s === "running");
    const canUnpause = states.some((s) => s === "paused");
    const hiddenCount = picked.length - rows.filter((c) => selected.has(c.name)).length;
    bulkEl.innerHTML = `
      <div class="bulk-bar card" role="region" aria-label="Ações em lote">
        <div class="bulk-info">
          <span class="bulk-count">${picked.length}</span>
          <span>selecionado(s)${hiddenCount > 0 ? ` <small>(${hiddenCount} fora do filtro)</small>` : ""}</span>
        </div>
        <div class="bulk-actions">
          <button type="button" class="btn btn-secondary btn-sm" data-bulk="start" ${canStart ? "" : "disabled"}>${icon("play", 13)} Iniciar</button>
          <button type="button" class="btn btn-secondary btn-sm" data-bulk="stop" ${canStop ? "" : "disabled"}>${icon("stop", 13)} Parar</button>
          <button type="button" class="btn btn-secondary btn-sm" data-bulk="restart" ${canStop ? "" : "disabled"}>${icon("rotate-cw", 13)} Reiniciar</button>
          <button type="button" class="btn btn-secondary btn-sm" data-bulk="pause" ${canPause ? "" : "disabled"}>${icon("pause", 13)} Pausar</button>
          <button type="button" class="btn btn-secondary btn-sm" data-bulk="unpause" ${canUnpause ? "" : "disabled"}>${icon("play", 13)} Retomar</button>
          <button type="button" class="btn btn-ghost btn-sm" data-bulk="clear">${icon("x", 13)} Limpar</button>
        </div>
      </div>`;
  }

  function updateSelectAll() {
    const selectAll = contentEl.querySelector("#containers-select-all");
    if (!selectAll) return;
    const rows = visibleContainers();
    const selectedVisible = rows.filter((c) => selected.has(c.name)).length;
    selectAll.checked = rows.length > 0 && selectedVisible === rows.length;
    selectAll.indeterminate = selectedVisible > 0 && selectedVisible < rows.length;
    selectAll.disabled = rows.length === 0;
  }

  function captureContentFocus() {
    const active = document.activeElement;
    if (!(active instanceof HTMLElement) || !contentEl.contains(active)) return null;
    if (active.id) return { id: active.id };
    if (active.dataset.selectName) return { selectName: active.dataset.selectName };
    if (active.dataset.action && active.dataset.name) {
      return {
        action: active.dataset.action,
        name: active.dataset.name,
        next: active.dataset.next || "",
      };
    }
    return null;
  }

  function restoreContentFocus(descriptor) {
    if (!descriptor) return;
    let target = null;
    if (descriptor.id) {
      const candidate = document.getElementById(descriptor.id);
      target = candidate && contentEl.contains(candidate) ? candidate : null;
    } else if (descriptor.selectName) {
      target = Array.from(contentEl.querySelectorAll("[data-select-name]"))
        .find((el) => el.dataset.selectName === descriptor.selectName) || null;
    } else if (descriptor.action) {
      target = Array.from(contentEl.querySelectorAll("[data-action][data-name]"))
        .find((el) => el.dataset.action === descriptor.action
          && el.dataset.name === descriptor.name
          && (el.dataset.next || "") === descriptor.next) || null;
    }
    if (target && typeof target.focus === "function") {
      try { target.focus({ preventScroll: true }); } catch { /* ignore */ }
    }
  }

  function renderTable() {
    const focusDescriptor = captureContentFocus();
    if (loadFailed) {
      contentEl.innerHTML = errorPanel(
        loadError?.message || "Falha ao listar os containers.",
        loadError?.hint || "Verifique se o Docker está em execução e tente novamente."
      );
      return;
    }
    if (!containers.length) {
      contentEl.innerHTML = `
        <div class="card table-card">
          ${emptyState({
            iconName: "box",
            title: "Nenhum container encontrado",
            text: "Crie seu primeiro container escolhendo uma imagem, portas, volumes e os comandos que preparam o terminal.",
            actionHtml: rawHtml(`<a href="#/containers/new" class="btn btn-primary">${icon("plus", 16)} Criar container</a>`),
          })}
        </div>
      `;
      return;
    }
    const rows = visibleContainers();
    const body = rows.length
      ? `<div class="table-scroll-hint">${icon("arrow-right", 14)} <span>Deslize para o lado para ver mais colunas e ações</span></div>
        <div class="table-wrap">
          <table class="data-table containers-table">
            <thead>
              <tr>
                <th class="col-check"><input type="checkbox" id="containers-select-all" aria-label="Selecionar todos os containers visíveis"></th>
                <th>Container</th>
                <th>Imagem</th>
                <th>Status</th>
                <th>Portas</th>
                <th>Terminal</th>
                <th class="th-actions">Ações</th>
              </tr>
            </thead>
            <tbody>${rows.map(rowHtml).join("")}</tbody>
          </table>
        </div>`
      : emptyState({
          iconName: "search",
          title: "Nada corresponde à sua busca",
          text: "Tente outro termo ou ajuste o filtro de status.",
          actionHtml: rawHtml(`<button type="button" class="btn btn-secondary" data-action="clear-filters">${icon("x", 14)} Limpar filtros</button>`),
        });
    contentEl.innerHTML = `
      <div class="card table-card">
        ${body}
        <div class="table-footer">
          <span>${rows.length === containers.length
            ? pluralize(containers.length, "container", "containers")
            : `${rows.length} de ${containers.length} containers`}</span>
          <span id="containers-updated-foot">${lastUpdated ? `Atualizado às ${escapeHtml(lastUpdated)}` : ""}</span>
        </div>
      </div>
    `;
    updateSelectAll();
    renderBulkBar(rows);
    restoreContentFocus(focusDescriptor);
  }

  function renderAll() {
    renderFilters();
    renderTable();
    const auto = Number(appState.settings?.refresh_interval || 0);
    if (lastUpdated) {
      updatedEl.textContent = auto > 0 ? `Atualização automática a cada ${auto}s` : "Atualização automática desativada";
    } else {
      updatedEl.textContent = "";
    }
  }

  function setUpdated() {
    try {
      lastUpdated = new Intl.DateTimeFormat("pt-BR", { hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(new Date());
    } catch {
      lastUpdated = "";
    }
  }

  async function loadData(silent = false, { deferIfOverlay = false } = {}) {
    const seq = ++requestSeq;
    if (!silent) {
      loadFailed = false;
      contentEl.innerHTML = `<div class="loading-block"><span class="spinner"></span> Carregando containers…</div>`;
    }
    try {
      const data = await api.containers.list();
      if (destroyed || seq !== requestSeq || !ctx.isCurrent()) return;
      if (deferIfOverlay && hasOpenOverlay()) return false;
      containers = Array.isArray(data) ? data : [];
      const names = new Set(containers.map((c) => c.name));
      for (const name of [...selected]) {
        if (!names.has(name)) selected.delete(name);
      }
      loadFailed = false;
      loadError = null;
      setUpdated();
      renderAll();
      if (pendingOpen) {
        const wanted = pendingOpen;
        pendingOpen = "";
        const target = findContainer(wanted);
        if (target) {
          // Deixa o hash limpo para que recarregar a página não reabra o drawer.
          try { window.history.replaceState(null, "", "#/containers"); } catch { /* ignore */ }
          openDetails(target, "overview");
        } else {
          toast(`Container "${wanted}" não foi encontrado.`, "warning");
        }
      }
      return true;
    } catch (error) {
      if (destroyed || seq !== requestSeq || !ctx.isCurrent()) return;
      if (deferIfOverlay && hasOpenOverlay()) return false;
      if (silent && containers.length) {
        showInlineAlert(alertEl, error?.message || "Falha ao atualizar a lista.", "warning", error?.hint || "");
        return;
      }
      loadFailed = true;
      loadError = error;
      renderTable();
    }
  }

  function findContainer(name) {
    return containers.find((c) => c.name === name) || null;
  }

  async function runAction(button, container, action) {
    if (!container) return;
    setButtonLoading(button, true);
    try {
      const response = await api.containers.action(container.name, action);
      toast(response.message || "Ação concluída.", "success");
      await ctx.refreshChrome();
      await loadData(true);
    } catch (error) {
      setButtonLoading(button, false);
      toastApiError(error);
    }
  }

  function openDetails(container, initialTab = "overview") {
    openContainerDrawer(container, {
      initialTab,
      onChanged: async () => {
        try {
          await ctx.refreshChrome();
          await loadData(true);
        } catch { /* ignore */ }
      },
      onDelete: (ref) => {
        openDeleteContainerModal(ref, {
          onDone: async () => {
            await ctx.refreshChrome();
            await loadData(true);
          },
        });
      },
    });
  }

  function openKebab(anchor, container) {
    const state = container.state;
    const running = state === "running";
    const paused = state === "paused";
    const name = container.name;
    const encoded = encodeURIComponent(name);
    openMenu(anchor, [
      { label: "Ver detalhes", icon: "info", onClick: () => openDetails(container, "overview") },
      { label: "Ver logs", icon: "file-text", onClick: () => openDetails(container, "logs") },
      { label: "Executar comando", icon: "terminal", disabled: !running, hint: running ? "" : "parado", onClick: () => openExecModal(container) },
      { label: "Arquivos", icon: "folder", disabled: !running, hint: running ? "" : paused ? "pausado" : "parado", onClick: () => openContainerFilesModal(container) },
      { label: "Abrir no terminal do PC", icon: "command", onClick: () => openHostTerminalModal(container) },
      { label: "Editar configuração", icon: "pencil", onClick: () => ctx.navigate(`/containers/${encoded}/edit`) },
      { label: "Duplicar como novo", icon: "copy", hint: "usar como modelo", onClick: () => ctx.navigate(`/containers/new?clone=${encoded}`) },
      { separator: true },
      ...(running
        ? [
            { label: "Reiniciar", icon: "rotate-cw", hint: "restart", onClick: () => performSimpleAction(name, "restart") },
            { label: "Pausar", icon: "pause", hint: "pause", onClick: () => performSimpleAction(name, "pause") },
            { label: "Matar processo", icon: "x-circle", hint: "SIGKILL", danger: true, onClick: () => confirmKill(container) },
          ]
        : paused
          ? [{ label: "Retomar", icon: "play", hint: "unpause", onClick: () => performSimpleAction(name, "unpause") }]
          : [{ label: "Iniciar", icon: "play", hint: "start", onClick: () => performSimpleAction(name, "start") }]),
      { separator: true },
      {
        label: "Remover container",
        icon: "trash",
        danger: true,
        onClick: () => {
          const ref = findContainer(name) || container;
          openDeleteContainerModal(ref, {
            onDone: async () => {
              await ctx.refreshChrome();
              await loadData(true);
            },
          });
        },
      },
    ]);
  }

  async function performSimpleAction(name, action) {
    try {
      const response = await api.containers.action(name, action);
      toast(response.message || "Ação concluída.", "success");
      await ctx.refreshChrome();
      await loadData(true);
    } catch (error) {
      toastApiError(error);
    }
  }

  async function confirmKill(container) {
    if (shouldConfirmDestructive()) {
      const ok = await confirmDialog({
        title: "Matar container",
        subtitle: container.name,
        messageHtml: `Enviar <strong>SIGKILL</strong> para <strong>${escapeHtml(container.name)}</strong>? O processo será encerrado imediatamente, sem tempo para finalização limpa.`,
        confirmText: "Matar agora",
        tone: "danger",
        iconName: "x-circle",
      });
      if (!ok) return;
    }
    await performSimpleAction(container.name, "kill");
  }

  const BULK_LABELS = {
    start: { verb: "iniciar", done: "iniciados", loading: "Iniciando…" },
    stop: { verb: "parar", done: "parados", loading: "Parando…" },
    restart: { verb: "reiniciar", done: "reiniciados", loading: "Reiniciando…" },
    pause: { verb: "pausar", done: "pausados", loading: "Pausando…" },
    unpause: { verb: "retomar", done: "retomados", loading: "Retomando…" },
  };
  const BULK_CHUNK_SIZE = 64;

  async function runBulk(button, action) {
    const names = [...selected];
    if (!names.length || !BULK_LABELS[action]) return;
    const label = BULK_LABELS[action];
    if ((action === "stop" || action === "restart") && shouldConfirmDestructive()) {
      const ok = await confirmDialog({
        title: action === "stop" ? "Parar containers selecionados" : "Reiniciar containers selecionados",
        subtitle: `${names.length} container(s)`,
        messageHtml: `Tem certeza que deseja <strong>${label.verb}</strong> ${names.length} container(s) selecionado(s)?${action === "stop" ? " O serviço ficará indisponível até ser iniciado novamente." : ""}`,
        confirmText: action === "stop" ? "Parar selecionados" : "Reiniciar selecionados",
        tone: action === "stop" ? "danger" : "primary",
        iconName: action === "stop" ? "stop" : "rotate-cw",
      });
      if (!ok) return;
    }
    const originalHtml = button.innerHTML;
    setButtonLoading(button, true, label.loading);
    bulkEl.querySelectorAll("button").forEach((btn) => { btn.disabled = true; });
    showInlineAlert(alertEl, "");

    const results = [];
    let requestError = null;
    try {
      for (let offset = 0; offset < names.length; offset += BULK_CHUNK_SIZE) {
        const batch = names.slice(offset, offset + BULK_CHUNK_SIZE);
        if (names.length > BULK_CHUNK_SIZE) {
          setButtonLoading(button, true, `${label.loading} ${Math.min(offset, names.length)}/${names.length}`);
        }
        const res = await api.containers.bulk(batch, action);
        const batchResults = Array.isArray(res?.results) ? res.results : [];
        for (const item of batchResults) {
          results.push(item);
          if (item?.ok) selected.delete(item.name);
        }
      }
    } catch (error) {
      requestError = error;
    }

    if (requestError && !results.length) {
      showInlineAlert(alertEl, requestError?.message || "Não foi possível executar a ação em lote.", "error", requestError?.hint || "");
      toastApiError(requestError);
      if (button.isConnected) {
        button.innerHTML = originalHtml;
        setButtonLoading(button, false);
        renderBulkBar();
      }
      return;
    }

    const failed = results.filter((r) => !r.ok);
    const succeeded = results.length - failed.length;
    const failedDetail = failed.slice(0, 4).map((f) => `${f.name}: ${f.error || "falha"}`).join(" · ");
    if (requestError) {
      const unconfirmed = Math.max(0, names.length - results.length);
      showInlineAlert(
        alertEl,
        `${succeeded} de ${names.length} container(s) confirmado(s) como processado(s); ${unconfirmed} sem confirmação. A requisição falhou após ${results.length} nome(s): ${requestError?.message || "erro desconhecido"}`,
        "error",
        `${requestError?.hint || ""}${failed.length ? ` ${failed.length} falha(s) por item: ${failedDetail}${failed.length > 4 ? " …" : ""}` : ""}`.trim(),
      );
      toast(`${results.length} de ${names.length} container(s) processado(s) antes da falha.`, "warning");
    } else {
      const message = failed.length === 0
        ? `${results.length} container(s) processado(s) com sucesso.`
        : `${succeeded} de ${results.length} container(s) processado(s); ${failed.length} falhou(ram).`;
      toast(message, failed.length ? "warning" : "success");
      if (failed.length) {
        showInlineAlert(
          alertEl,
          `${failed.length} de ${results.length} ação(ões) falharam: ${failedDetail}${failed.length > 4 ? " …" : ""}`,
          "warning",
          "Os demais containers foram processados normalmente.",
        );
      }
    }
    await ctx.refreshChrome();
    await loadData(true);
  }

  /* ---------------------------------------------------------------------- */
  /* Eventos                                                                */
  /* ---------------------------------------------------------------------- */
  let searchTimer = null;
  searchInput.addEventListener("input", () => {
    query = searchInput.value;
    clearBtn.classList.toggle("hidden", !query);
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      if (destroyed) return;
      renderFilters();
      renderTable();
    }, 110);
  });

  clearBtn.addEventListener("click", () => {
    searchInput.value = "";
    query = "";
    clearBtn.classList.add("hidden");
    renderFilters();
    renderTable();
    searchInput.focus();
  });

  pageEl.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && document.activeElement === searchInput && query) {
      searchInput.value = "";
      query = "";
      clearBtn.classList.add("hidden");
      renderFilters();
      renderTable();
    }
  });

  pageEl.addEventListener("change", (event) => {
    const el = event.target;
    if (!(el instanceof HTMLInputElement)) return;
    if (el.id === "containers-select-all") {
      const rows = visibleContainers();
      if (el.checked) rows.forEach((c) => selected.add(c.name));
      else rows.forEach((c) => selected.delete(c.name));
      renderTable();
      return;
    }
    if (el.matches("[data-select-name]")) {
      const name = el.dataset.selectName;
      if (!name) return;
      if (el.checked) selected.add(name);
      else selected.delete(name);
      const row = el.closest("tr");
      row?.classList.toggle("row-selected", el.checked);
      updateSelectAll();
      renderBulkBar();
    }
  });

  pageEl.addEventListener("click", async (event) => {
    const bulkBtn = event.target.closest("[data-bulk]");
    if (bulkBtn && pageEl.contains(bulkBtn)) {
      const action = bulkBtn.dataset.bulk;
      if (action === "clear") {
        selected.clear();
        renderTable();
      } else {
        await runBulk(bulkBtn, action);
      }
      return;
    }
    const filterBtn = event.target.closest("[data-filter]");
    if (filterBtn && pageEl.contains(filterBtn)) {
      filter = filterBtn.dataset.filter;
      renderFilters();
      renderTable();
      return;
    }
    const target = event.target.closest("[data-action]");
    if (!target || !pageEl.contains(target)) return;
    const action = target.dataset.action;
    const name = target.dataset.name || "";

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
    if (action === "clear-filters") {
      query = "";
      filter = "all";
      searchInput.value = "";
      clearBtn.classList.add("hidden");
      renderAll();
      return;
    }
    const container = findContainer(name);
    if (!container) return;

    if (action === "details") {
      openDetails(container, "overview");
    } else if (action === "terminal") {
      openTerminal(name, {
        onChanged: async () => {
          try {
            await ctx.refreshChrome();
            await loadData(true);
          } catch { /* ignore */ }
        },
      });
    } else if (action === "files") {
      if (container.state !== "running") {
        toast("Inicie o container antes de acessar os arquivos.", "warning");
        return;
      }
      openContainerFilesModal(container);
    } else if (action === "host-terminal") {
      openHostTerminalModal(container);
    } else if (action === "action") {
      await runAction(target, container, target.dataset.next || "start");
    } else if (action === "menu") {
      openKebab(target, container);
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
      clearTimeout(searchTimer);
    },
  };
}
