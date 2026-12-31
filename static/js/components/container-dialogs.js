/* ==========================================================================
   DockPilot — diálogos de container: executar comando, remover e drawer
   ========================================================================== */

import { api } from "../api.js";
import { openTerminal } from "../terminal.js";
import { openHostTerminalModal } from "./host-terminal.js";
import { openContainerFilesModal } from "./container-files.js";
import {
  icon,
  escapeHtml,
  iconBadge,
  toast,
  toastApiError,
  openModal,
  lockScroll,
  unlockScroll,
  setButtonLoading,
  copyWithToast,
  showInlineAlert,
} from "../ui.js";
import {
  formatDate,
  joinArgs,
  safeInt,
  isSecretName,
  SECRET_MASK,
  maskInspectData,
  maskSecretsInText,
} from "../utils.js";

const MAX_LOG_CHARS = 500_000;

function secretChipHtml(name, value) {
  return `<span class="env-chip" data-secret-chip><b>${escapeHtml(name)}</b><span class="env-secret-value" data-secret-value hidden>=${escapeHtml(value)}</span><span class="env-secret-mask" data-secret-mask>=${SECRET_MASK}</span><button type="button" class="btn-icon btn-icon-sm env-reveal" data-reveal-env title="Revelar valor" aria-label="Revelar valor de ${escapeHtml(name)}" aria-pressed="false">${icon("eye", 13)}</button></span>`;
}

/* --------------------------------------------------------------------------
   Executar comando (não interativo)
   -------------------------------------------------------------------------- */
export function openExecModal(container) {
  const running = container.state === "running";
  const modal = openModal({
    title: "Executar comando",
    subtitle: `${container.name} · ${container.image}`,
    iconName: "terminal",
    size: "modal-lg",
    body: `
      <div class="modal-stack">
        <div class="js-exec-alert"></div>
        ${running ? "" : `<div class="alert alert-warning">${icon("alert-triangle", 17)}<div class="alert-body"><strong>Container parado.</strong> Inicie o container para executar comandos.</div></div>`}
        <div class="field">
          <label for="exec-command">Comando</label>
          <textarea id="exec-command" class="textarea mono" rows="3" placeholder="ex.: ls -la /app" spellcheck="false" autocomplete="off"></textarea>
          <div class="hint">O comando é executado via <code>docker exec</code>, sem abrir um terminal interativo. Use <code>Ctrl+Enter</code> para executar.</div>
        </div>
        <div class="form-grid">
          <label class="switch">
            <input type="checkbox" id="exec-shell" checked>
            <span class="switch-track"></span>
            <span class="switch-text"><strong>Executar via shell</strong><span>Roda <code>sh -c "comando"</code> — permite pipes, <code>&amp;&amp;</code> e redirecionamentos.</span></span>
          </label>
          <div class="field">
            <label for="exec-timeout">Tempo limite <span class="optional">segundos</span></label>
            <div class="input-group">
              <input type="number" class="input" id="exec-timeout" min="1" max="300" value="30">
              <span class="input-suffix">1–300</span>
            </div>
          </div>
        </div>
        <div class="console" id="exec-console" hidden>
          <div class="console-head">
            <div class="console-head-left"><span class="console-dots"><i></i><i></i><i></i></span><span>Saída do comando</span></div>
            <button type="button" class="btn-icon btn-icon-sm" id="exec-copy" title="Copiar saída">${icon("copy", 14)}</button>
          </div>
          <pre class="console-body tall" id="exec-output"></pre>
          <div class="console-foot"><span id="exec-status">—</span><span>docker exec</span></div>
        </div>
      </div>
    `,
    footer: `
      <button type="button" class="btn btn-ghost" data-modal-close>Fechar</button>
      <button type="button" class="btn btn-primary" id="exec-run" ${running ? "" : "disabled"}>${icon("play", 14)} Executar</button>
    `,
  });

  const commandEl = modal.body.querySelector("#exec-command");
  const shellEl = modal.body.querySelector("#exec-shell");
  const timeoutEl = modal.body.querySelector("#exec-timeout");
  const consoleEl = modal.body.querySelector("#exec-console");
  const outputEl = modal.body.querySelector("#exec-output");
  const statusEl = modal.body.querySelector("#exec-status");
  const runBtn = modal.foot.querySelector("#exec-run");
  const alertEl = modal.body.querySelector(".js-exec-alert");

  let lastOutput = "";
  let executing = false;

  async function execute() {
    if (executing) return;
    const command = commandEl.value.trim();
    if (!command) {
      showInlineAlert(alertEl, "Digite um comando para executar.", "error");
      commandEl.focus();
      return;
    }
    executing = true;
    const timeout = Math.min(300, Math.max(1, Number(timeoutEl.value) || 30));
    showInlineAlert(alertEl, "");
    runBtn.disabled = true;
    setButtonLoading(runBtn, true, "Executando…");
    consoleEl.hidden = false;
    outputEl.textContent = "Executando comando…";
    statusEl.textContent = "Em execução…";
    try {
      const result = await api.containers.exec(container.name, {
        command,
        shell: shellEl.checked,
        timeout,
      });
      lastOutput = result.output || "";
      outputEl.textContent = result.output || "(sem saída)";
      const exitCode = safeInt(result.exit_code, null);
      if (exitCode === 0) {
        statusEl.innerHTML = `<span class="badge badge-green">${icon("check", 12)} código 0 · sucesso</span>`;
      } else {
        const codeLabel = exitCode === null ? "—" : escapeHtml(exitCode);
        statusEl.innerHTML = `<span class="badge badge-red">código ${codeLabel}${exitCode === 127 ? " · comando não encontrado" : ""}</span>`;
      }
      if (result.truncated) {
        statusEl.innerHTML += ` <span class="badge badge-amber">saída truncada</span>`;
      }
      outputEl.scrollTop = outputEl.scrollHeight;
    } catch (error) {
      outputEl.textContent = "";
      consoleEl.hidden = true;
      statusEl.textContent = "—";
      showInlineAlert(alertEl, error?.message || "Falha ao executar o comando.", "error", error?.hint || "");
    } finally {
      executing = false;
      setButtonLoading(runBtn, false);
      runBtn.disabled = !running;
    }
  }

  runBtn.addEventListener("click", execute);
  commandEl.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
      event.preventDefault();
      if (event.repeat) return;
      execute();
    }
  });
  modal.body.querySelector("#exec-copy")?.addEventListener("click", () => {
    if (lastOutput) copyWithToast(lastOutput, "Saída copiada.");
  });
  setTimeout(() => commandEl.focus(), 120);
}

/* --------------------------------------------------------------------------
   Remover container
   -------------------------------------------------------------------------- */
export function openDeleteContainerModal(container, { onDone } = {}) {
  const running = container.state === "running";
  const modal = openModal({
    title: "Remover container",
    subtitle: container.name,
    iconName: "trash",
    iconTone: "danger",
    body: `
      <div class="modal-stack">
        <div class="alert alert-warning">
          ${icon("alert-triangle", 17)}
          <div class="alert-body"><strong>Esta ação não pode ser desfeita.</strong> O container será removido permanentemente. Dados fora de volumes montados serão perdidos.</div>
        </div>
        <div class="js-delete-alert"></div>
        <div class="confirm-text">Tem certeza que deseja remover o container <strong>${escapeHtml(container.name)}</strong>?</div>
        <div class="check-list">
          <label class="check-option">
            <input type="checkbox" id="del-force" ${running ? "checked" : ""}>
            <div><strong>Forçar remoção</strong><span>Encerra à força (SIGKILL) se o container estiver em execução.</span></div>
          </label>
          <label class="check-option">
            <input type="checkbox" id="del-volumes">
            <div><strong>Remover volumes anônimos</strong><span>Volumes nomeados e bind mounts nunca são removidos por esta opção.</span></div>
          </label>
          <label class="check-option">
            <input type="checkbox" id="del-profile" checked>
            <div><strong>Remover perfil salvo do container</strong><span>Apaga a configuração e os comandos de inicialização do terminal.</span></div>
          </label>
        </div>
      </div>
    `,
    footer: `
      <button type="button" class="btn btn-ghost" data-modal-close>Cancelar</button>
      <button type="button" class="btn btn-danger" id="del-submit">${icon("trash", 15)} Remover container</button>
    `,
  });

  const submit = modal.foot.querySelector("#del-submit");
  submit.addEventListener("click", async () => {
    const force = modal.body.querySelector("#del-force").checked;
    const volumes = modal.body.querySelector("#del-volumes").checked;
    const removeProfile = modal.body.querySelector("#del-profile").checked;
    const alertEl = modal.body.querySelector(".js-delete-alert");
    showInlineAlert(alertEl, "");
    modal.setDismissible(false);
    const closeBtn = modal.foot.querySelector("[data-modal-close]");
    if (closeBtn) closeBtn.disabled = true;
    setButtonLoading(submit, true, "Removendo…");
    try {
      const response = await api.containers.remove(container.name, {
        force,
        volumes,
        keep_profile: !removeProfile,
      });
      modal.close();
      toast(response.message || "Container removido.", "success");
      if (response.profile_kept) {
        toast("O perfil salvo foi mantido.", "info", { duration: 3000 });
      }
      onDone?.(response);
    } catch (error) {
      modal.setDismissible(true);
      if (closeBtn) closeBtn.disabled = false;
      setButtonLoading(submit, false);
      showInlineAlert(alertEl, error?.message || "Não foi possível remover o container.", "error", error?.hint || "");
    }
  });
}

/* --------------------------------------------------------------------------
   Drawer de detalhes
   -------------------------------------------------------------------------- */
export function openContainerDrawer(initialContainer, options = {}) {
  const { onChanged = null, onDelete = null, initialTab = "overview" } = options;
  const name = initialContainer.name;
  let closed = false;
  let loadingLogs = false;
  let details = null;
  let activeTab = initialTab;
  const previouslyFocused = document.activeElement;

  const overlay = document.createElement("div");
  overlay.className = "drawer-overlay";
  overlay.innerHTML = `
    <aside class="drawer" role="dialog" aria-modal="true" aria-label="Detalhes do container ${escapeHtml(name)}" tabindex="-1">
      <div class="drawer-head">
        <div class="avatar avatar-running" data-drawer-avatar>${icon("box", 18)}</div>
        <div class="drawer-title">
          <h2>${escapeHtml(name)}</h2>
          <p data-drawer-sub>${escapeHtml(initialContainer.image)}</p>
        </div>
        <button type="button" class="btn-icon btn-icon-bordered" data-drawer="close" title="Fechar (Esc)">${icon("x", 17)}</button>
      </div>
      <div class="drawer-actions">
        <button type="button" class="btn btn-primary btn-sm" data-drawer="terminal">${icon("terminal", 14)} Terminal</button>
        <button type="button" class="btn btn-secondary btn-sm" data-drawer="files" ${initialContainer.state === "running" ? "" : "disabled"} title="${initialContainer.state === "running" ? "Navegar pelos arquivos do container" : initialContainer.state === "paused" ? "Retome o container para acessar os arquivos" : "Inicie o container para acessar os arquivos"}">${icon("folder", 14)} Arquivos</button>
        <button type="button" class="btn btn-secondary btn-sm" data-drawer="host-terminal" title="Abrir no terminal do PC">${icon("command", 14)} Terminal do PC</button>
        <button type="button" class="btn btn-secondary btn-sm" data-drawer="toggle">${icon(initialContainer.state === "running" ? "stop" : "play", 14)} <span data-toggle-label>${initialContainer.state === "running" ? "Parar" : "Iniciar"}</span></button>
        <a class="btn btn-secondary btn-sm" href="#/containers/${encodeURIComponent(name)}/edit" data-drawer="edit">${icon("pencil", 14)} Editar configuração</a>
        <button type="button" class="btn btn-danger-soft btn-sm" data-drawer="delete">${icon("trash", 14)} Remover</button>
      </div>
      <div class="drawer-tabs" role="tablist">
        <button type="button" class="drawer-tab active" data-drawer-tab="overview" role="tab">${icon("info", 14)} Visão geral</button>
        <button type="button" class="drawer-tab" data-drawer-tab="logs" role="tab">${icon("file-text", 14)} Logs</button>
        <button type="button" class="drawer-tab" data-drawer-tab="json" role="tab">${icon("braces", 14)} JSON</button>
      </div>
      <div class="drawer-body" data-drawer-body>
        <div class="loading-block"><span class="spinner"></span> Carregando detalhes…</div>
      </div>
    </aside>
  `;
  document.getElementById("modal-root").appendChild(overlay);
  lockScroll();
  requestAnimationFrame(() => {
    if (closed) return;
    const target = overlay.querySelector('[data-drawer="close"]') || overlay.querySelector(".drawer");
    try { target?.focus({ preventScroll: true }); } catch { /* ignore */ }
  });

  const $ = (selector) => overlay.querySelector(selector);
  const bodyEl = $("[data-drawer-body]");
  const avatarEl = $("[data-drawer-avatar]");
  const subEl = $("[data-drawer-sub]");
  const toggleBtn = $('[data-drawer="toggle"]');
  const terminalBtn = $('[data-drawer="terminal"]');
  const filesBtn = $('[data-drawer="files"]');
  const logsState = {
    tail: 200,
    timestamps: false,
    text: "",
    loaded: false,
    reveal: false,
    query: "",
    follow: false,
    wrap: false,
    streamAbort: null,
    streamTimer: null,
    lastError: null,
  };

  function stopLogsFollow() {
    if (logsState.streamTimer) {
      clearTimeout(logsState.streamTimer);
      logsState.streamTimer = null;
    }
    if (logsState.streamAbort) {
      try { logsState.streamAbort.abort(); } catch { /* ignore */ }
      logsState.streamAbort = null;
    }
  }

  function scheduleLogsReconnect() {
    if (logsState.streamTimer || closed || !logsState.follow || activeTab !== "logs") return;
    logsState.streamTimer = setTimeout(() => {
      logsState.streamTimer = null;
      if (closed || !logsState.follow || activeTab !== "logs") return;
      if (document.hidden) return;
      startLogsFollow({ reset: true });
    }, 2000);
  }

  function appendLogsChunk(chunk) {
    if (typeof chunk !== "string" || !chunk) return;
    let text = `${logsState.text || ""}${chunk}`;
    if (text.length > MAX_LOG_CHARS) text = text.slice(text.length - MAX_LOG_CHARS);
    logsState.text = text;
    logsState.loaded = true;
    logsState.lastError = null;
    updateLogsOutput({ scroll: true });
  }

  function onLogsVisibilityChange() {
    if (closed || document.hidden || !logsState.follow || activeTab !== "logs") return;
    if (!logsState.streamAbort) startLogsFollow({ reset: true });
  }

  async function startLogsFollow({ reset = false } = {}) {
    stopLogsFollow();
    if (closed || !logsState.follow || activeTab !== "logs") return;
    const controller = new AbortController();
    logsState.streamAbort = controller;
    if (reset) {
      logsState.text = "";
      logsState.loaded = false;
      logsState.lastError = null;
      const out = bodyEl.querySelector("#logs-output");
      if (out) {
        out.textContent = "Carregando logs…";
        out.dataset.placeholder = "Carregando logs…";
      }
      const countEl = bodyEl.querySelector("#logs-filter-count");
      if (countEl) countEl.textContent = "";
    }
    const url = api.containers.logsStreamUrl(name, {
      tail: logsState.tail,
      timestamps: logsState.timestamps,
    });
    try {
      await api.streamSse(url, {
        signal: controller.signal,
        onEvent: ({ event, data }) => {
          if (closed || controller.signal.aborted) return;
          if (event === "log") {
            appendLogsChunk(data?.text || "");
          } else if (event === "error") {
            logsState.lastError = `Erro no acompanhamento: ${data?.message || "falha desconhecida"}${data?.hint ? `\n${data.hint}` : ""}`;
            updateLogsOutput();
          } else if (event === "end") {
            if (data?.reason === "auth") {
              logsState.follow = false;
              logsState.lastError = "Sessão expirada. Faça login novamente.";
              stopLogsFollow();
              updateLogsOutput();
              return;
            }
            if (data?.reason === "exit" && data?.code && data?.message) {
              logsState.lastError = `Erro ao acompanhar logs: ${data.message}`;
              updateLogsOutput();
            }
            scheduleLogsReconnect();
          }
        },
      });
      if (closed || controller.signal.aborted) return;
      if (!logsState.loaded) {
        logsState.loaded = true;
        updateLogsOutput({ scroll: true });
      }
      scheduleLogsReconnect();
    } catch (error) {
      if (error?.name === "AbortError" || closed || controller.signal.aborted) return;
      logsState.lastError = `Erro ao acompanhar logs: ${error?.message || "falha desconhecida"}${error?.hint ? `\n${error.hint}` : ""}`;
      if (logsState.loaded) {
        updateLogsOutput();
      } else {
        const out = bodyEl.querySelector("#logs-output");
        if (out) out.textContent = logsState.lastError;
        const countEl = bodyEl.querySelector("#logs-filter-count");
        if (countEl) countEl.textContent = "Falha ao atualizar";
      }
      if (error?.status === 401 || error?.status === 403 || error?.status === 404) return;
      scheduleLogsReconnect();
    } finally {
      if (logsState.streamAbort === controller) logsState.streamAbort = null;
    }
  }

  function close() {
    if (closed) return;
    closed = true;
    stopLogsFollow();
    document.removeEventListener("keydown", onKeydown);
    document.removeEventListener("visibilitychange", onLogsVisibilityChange);
    overlay.remove();
    unlockScroll();
    if (previouslyFocused && typeof previouslyFocused.focus === "function" && document.contains(previouslyFocused)) {
      try { previouslyFocused.focus({ preventScroll: true }); } catch { /* ignore */ }
    }
  }

  function onKeydown(event) {
    if (event.defaultPrevented) return;
    if (document.querySelector(".modal-overlay, .terminal-overlay")) return;
    if (event.key === "Escape") {
      close();
      return;
    }
    if (event.key !== "Tab") return;
    const focusables = Array.from(
      overlay.querySelectorAll(
        'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
      )
    ).filter((el) => !el.hidden && el.getClientRects().length > 0);
    if (!focusables.length) {
      event.preventDefault();
      overlay.querySelector(".drawer")?.focus({ preventScroll: true });
      return;
    }
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    const active = document.activeElement;
    if (event.shiftKey) {
      if (active === first || !overlay.contains(active)) {
        event.preventDefault();
        last.focus({ preventScroll: true });
      }
    } else if (active === last || !overlay.contains(active)) {
      event.preventDefault();
      first.focus({ preventScroll: true });
    }
  }
  document.addEventListener("keydown", onKeydown);
  document.addEventListener("visibilitychange", onLogsVisibilityChange);

  overlay.addEventListener("mousedown", (event) => {
    if (event.target === overlay) close();
  });

  function currentState() {
    const state = details?.inspect?.State || {};
    const fallback = details ? "unknown" : initialContainer.state || "unknown";
    return String(state.Status || fallback).toLowerCase();
  }

  function syncHeader() {
    setButtonLoading(toggleBtn, false);
    const state = currentState();
    const running = state === "running";
    const paused = state === "paused";
    avatarEl.className = `avatar ${running ? "avatar-running" : paused ? "avatar-paused" : ""}`;
    subEl.innerHTML = `${escapeHtml(initialContainer.image)} &nbsp; ${iconBadge(state)}`;
    toggleBtn.innerHTML = `${icon(running ? "stop" : "play", 14)} <span data-toggle-label>${running ? "Parar" : paused ? "Retomar" : "Iniciar"}</span>`;
    terminalBtn.disabled = !running;
    terminalBtn.title = running ? "Abrir terminal interativo" : "Inicie o container para abrir o terminal";
    if (filesBtn) {
      filesBtn.disabled = !running;
      filesBtn.title = running
        ? "Navegar pelos arquivos do container"
        : state === "paused"
          ? "Retome o container para acessar os arquivos"
          : "Inicie o container para acessar os arquivos";
    }
  }

  async function loadDetails(showLoading = false) {
    if (showLoading) bodyEl.innerHTML = `<div class="loading-block"><span class="spinner"></span> Carregando detalhes…</div>`;
    try {
      const data = await api.containers.get(name);
      if (closed) return;
      details = data;
      syncHeader();
      renderActiveTab();
    } catch (error) {
      if (closed) return;
      bodyEl.innerHTML = `<div class="alert alert-error">${icon("x-circle", 17)}<div class="alert-body"><strong>Erro ao carregar detalhes</strong><div class="mt-8">${escapeHtml(error?.message || "Falha desconhecida.")}</div>${error?.hint ? `<div class="hint mt-8">${escapeHtml(error.hint)}</div>` : ""}</div></div>`;
    }
  }

  function renderActiveTab() {
    if (!details) return;
    if (activeTab !== "logs") stopLogsFollow();
    overlay.querySelectorAll("[data-drawer-tab]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.drawerTab === activeTab);
    });
    if (activeTab === "overview") renderOverview();
    else if (activeTab === "logs") renderLogs();
    else renderJson();
  }

  function renderOverview() {
    const inspect = details.inspect || {};
    const config = inspect.Config || {};
    const host = inspect.HostConfig || {};
    const state = inspect.State || {};
    const net = inspect.NetworkSettings || {};
    const mounts = inspect.Mounts || [];
    const terminal = details.terminal || {};

    const env = (config.Env || []).map((item) => {
      const text = String(item);
      const idx = text.indexOf("=");
      if (idx < 0) return `<span class="env-chip"><b>${escapeHtml(text)}</b></span>`;
      const envName = text.slice(0, idx);
      const envValue = text.slice(idx + 1);
      if (isSecretName(envName)) return secretChipHtml(envName, envValue);
      return `<span class="env-chip"><b>${escapeHtml(envName)}</b><span>=${escapeHtml(envValue)}</span></span>`;
    });
    const labels = Object.entries(config.Labels || {}).map(([k, v]) => {
      if (isSecretName(k)) return secretChipHtml(k, v);
      return `<span class="env-chip"><b>${escapeHtml(k)}</b><span>=${escapeHtml(v)}</span></span>`;
    });

    const portEntries = [];
    for (const [containerPort, bindings] of Object.entries(host.PortBindings || {})) {
      if (!bindings || !bindings.length) {
        portEntries.push(`<span class="tag-chip">${escapeHtml(containerPort)} (aleatória)</span>`);
        continue;
      }
      for (const binding of bindings) {
        const hostPart = `${binding.HostIp || "0.0.0.0"}:${binding.HostPort || "?"}`;
        portEntries.push(`<span class="tag-chip">${escapeHtml(hostPart)} → ${escapeHtml(containerPort)}</span>`);
      }
    }

    const networks = Object.entries(net.Networks || {}).map(([netName, netData]) => {
      const ip = netData?.IPAddress ? ` · ${netData.IPAddress}` : "";
      return `<span class="tag-chip">${escapeHtml(netName)}${escapeHtml(ip)}</span>`;
    });

    const mountRows = mounts.map((mount) => {
      const type = String(mount.Type || "");
      const source = mount.Name || mount.Source || "";
      const dest = mount.Destination || "";
      const ro = mount.RW === false ? " · somente leitura" : "";
      return `<div class="detail-box full"><span>${escapeHtml(type)}${escapeHtml(ro)}</span><div class="val mono">${escapeHtml(source)} → ${escapeHtml(dest)}</div></div>`;
    });

    const initCommands = terminal.init_commands || [];
    const restart = host.RestartPolicy || {};
    const health = state.Health?.Status;
    const exitCode = safeInt(state.ExitCode, null);
    const restartCount = safeInt(inspect.RestartCount, 0);
    const maxRetries = safeInt(restart.MaximumRetryCount, 0);

    bodyEl.innerHTML = `
      <div class="detail-section">
        <h3>Estado</h3>
        <div class="detail-grid">
          <div class="detail-box"><span>Status</span><div class="val">${iconBadge(currentState())} ${health ? `<span class="badge badge-${health === "healthy" ? "green" : health === "unhealthy" ? "red" : "amber"}">health: ${escapeHtml(health)}</span>` : ""}</div></div>
          <div class="detail-box"><span>ID</span><div class="val mono">${escapeHtml((inspect.Id || "").slice(0, 18))}…</div></div>
          <div class="detail-box"><span>Iniciado em</span><div class="val">${escapeHtml(formatDate(state.StartedAt && !String(state.StartedAt).startsWith("0001") ? state.StartedAt : ""))}</div></div>
          <div class="detail-box"><span>Finalizado em</span><div class="val">${escapeHtml(formatDate(state.FinishedAt && !String(state.FinishedAt).startsWith("0001") ? state.FinishedAt : ""))}</div></div>
          <div class="detail-box"><span>Código de saída</span><div class="val">${escapeHtml(exitCode === null ? "—" : exitCode)} · reinícios: ${escapeHtml(restartCount)}</div></div>
          <div class="detail-box"><span>Política de reinício</span><div class="val">${escapeHtml(restart.Name || "no")}${maxRetries > 0 ? ` (${escapeHtml(maxRetries)})` : ""}</div></div>
        </div>
      </div>

      <div class="detail-section">
        <h3>Imagem e processo</h3>
        <div class="detail-grid">
          <div class="detail-box full"><span>Imagem</span><div class="val mono">${escapeHtml(config.Image || "—")}</div></div>
          <div class="detail-box full"><span>Comando (CMD)</span><div class="val mono">${escapeHtml(joinArgs(config.Cmd || []) || "— (padrão da imagem)")}</div></div>
          <div class="detail-box full"><span>Entrypoint</span><div class="val mono">${escapeHtml(joinArgs(config.Entrypoint || []) || "— (padrão da imagem)")}</div></div>
          <div class="detail-box"><span>Diretório de trabalho</span><div class="val mono">${escapeHtml(config.WorkingDir || "—")}</div></div>
          <div class="detail-box"><span>Usuário</span><div class="val mono">${escapeHtml(config.User || "root (padrão)")}</div></div>
          <div class="detail-box"><span>Hostname</span><div class="val mono">${escapeHtml(config.Hostname || "—")}</div></div>
          <div class="detail-box"><span>Modo de rede</span><div class="val mono">${escapeHtml(host.NetworkMode || "—")}</div></div>
        </div>
      </div>

      <div class="detail-section">
        <h3>Portas</h3>
        ${portEntries.length ? `<div class="chips-list">${portEntries.join("")}</div>` : `<p class="hint">Nenhuma porta publicada no host.</p>`}
      </div>

      <div class="detail-section">
        <h3>Redes</h3>
        ${networks.length ? `<div class="chips-list">${networks.join("")}</div>` : `<p class="hint">Sem informações de rede.</p>`}
      </div>

      <div class="detail-section">
        <h3>Volumes e mounts</h3>
        ${mountRows.length ? `<div class="detail-grid">${mountRows.join("")}</div>` : `<p class="hint">Nenhum volume ou bind mount configurado.</p>`}
      </div>

      <div class="detail-section">
        <h3>Terminal e comandos de inicialização</h3>
        <div class="detail-grid">
          <div class="detail-box"><span>Shell</span><div class="val mono">${escapeHtml(terminal.shell || "detecção automática")}</div></div>
          <div class="detail-box"><span>Execução automática</span><div class="val">${terminal.run_init === false ? "Desativada" : "Ativada"}</div></div>
          <div class="detail-box full"><span>Comandos (${escapeHtml(initCommands.length)})</span>
            ${
              initCommands.length
                ? `<div class="chips-list" style="margin-top:6px">${initCommands.map((cmd, i) => `<span class="tag-chip" title="${escapeHtml(cmd)}">${i + 1}. ${escapeHtml(cmd)}</span>`).join("")}</div>`
                : `<div class="val dim" style="font-weight:500">Nenhum comando configurado. Abra o terminal e use "Comandos de init" para adicionar.</div>`
            }
          </div>
        </div>
      </div>

      <div class="detail-section">
        <h3>Variáveis de ambiente (${escapeHtml(env.length)})</h3>
        ${env.length ? `<div class="chips-list">${env.join("")}</div>` : `<p class="hint">Nenhuma variável de ambiente.</p>`}
      </div>

      <div class="detail-section">
        <h3>Labels (${escapeHtml(labels.length)})</h3>
        ${labels.length ? `<div class="chips-list">${labels.join("")}</div>` : `<p class="hint">Nenhuma label.</p>`}
      </div>
    `;
  }

  function logsDisplay() {
    const raw = logsState.text || "";
    const masked = maskSecretsInText(raw);
    return { raw, masked, hasSecrets: masked !== raw };
  }

  function filterLogLines(text) {
    const normalized = String(text || "").replace(/\r?\n$/, "");
    const allLines = normalized ? normalized.split(/\r?\n/) : [];
    const q = logsState.query.trim().toLowerCase();
    if (!q) return { text, matched: allLines.length, total: allLines.length, filtered: false };
    const lines = allLines.filter((line) => line.toLowerCase().includes(q));
    return { text: lines.join("\n"), matched: lines.length, total: allLines.length, filtered: true };
  }

  function currentLogsDisplay() {
    const { raw, masked } = logsDisplay();
    const base = logsState.reveal ? raw : masked;
    return filterLogLines(base);
  }

  function updateLogsOutput({ scroll = false } = {}) {
    const out = bodyEl.querySelector("#logs-output");
    const revealBtn = bodyEl.querySelector("#logs-reveal");
    const countEl = bodyEl.querySelector("#logs-filter-count");
    const { raw, masked, hasSecrets } = logsDisplay();
    const filtered = filterLogLines(logsState.reveal ? raw : masked);
    if (out) {
      out.classList.toggle("wrap", logsState.wrap);
      if (logsState.loaded) {
        if (filtered.text) out.textContent = filtered.text;
        else out.textContent = filtered.filtered ? "(nenhuma linha corresponde ao filtro)" : "(sem saída)";
        if (scroll) requestAnimationFrame(() => { out.scrollTop = out.scrollHeight; });
      } else if (logsState.lastError) {
        out.textContent = logsState.lastError;
      } else {
        out.textContent = "Carregando logs…";
      }
    }
    if (countEl) {
      if (logsState.lastError) countEl.textContent = "Falha ao atualizar";
      else if (!logsState.loaded) countEl.textContent = "";
      else if (filtered.filtered) countEl.textContent = `${filtered.matched} de ${filtered.total} linha(s)`;
      else countEl.textContent = `${filtered.total} linha(s)`;
    }
    if (revealBtn) {
      revealBtn.classList.toggle("hidden", !hasSecrets);
      revealBtn.setAttribute("aria-pressed", String(logsState.reveal));
      revealBtn.innerHTML = `${icon(logsState.reveal ? "eye-off" : "eye", 14)} ${logsState.reveal ? "Ocultar valores" : "Revelar valores"}`;
    }
  }

  function downloadLogs() {
    if (!logsState.loaded) return;
    const filtered = currentLogsDisplay();
    const content = filtered.text || "(sem saída)";
    const blob = new Blob([content.endsWith("\n") ? content : `${content}\n`], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    try {
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `${String(name).replace(/[^a-zA-Z0-9_.-]/g, "_")}-logs.log`;
      anchor.rel = "noopener";
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      toast("Logs baixados.", "success", { duration: 2000 });
    } finally {
      setTimeout(() => URL.revokeObjectURL(url), 4000);
    }
  }

  function logsHeadText() {
    return `docker logs --tail ${logsState.tail}${logsState.timestamps ? " --timestamps" : ""} ${name}${logsState.follow ? " · acompanhando" : ""}`;
  }

  function updateLogsHead() {
    const headSpan = bodyEl.querySelector("#logs-head-text");
    if (headSpan) headSpan.textContent = logsHeadText();
  }

  function renderLogs() {
    const { raw, masked, hasSecrets } = logsDisplay();
    const display = filterLogLines(logsState.reveal ? raw : masked);
    bodyEl.innerHTML = `
      <div class="drawer-logs-toolbar logs-toolbar">
        <div class="logs-toolbar-row">
          <select class="select sm" id="logs-tail" title="Quantidade de linhas" aria-label="Quantidade de linhas">
            ${[100, 200, 500, 1000, 2000].map((n) => `<option value="${n}" ${n === logsState.tail ? "selected" : ""}>${n} linhas</option>`).join("")}
          </select>
          <label class="check-inline" title="Incluir data e hora em cada linha"><input type="checkbox" id="logs-ts" ${logsState.timestamps ? "checked" : ""}> Timestamps</label>
          <label class="check-inline" title="Quebrar linhas longas para caber na largura"><input type="checkbox" id="logs-wrap" ${logsState.wrap ? "checked" : ""}> Quebrar linhas</label>
          <label class="check-inline" title="Acompanhar novos logs em tempo real"><input type="checkbox" id="logs-follow" ${logsState.follow ? "checked" : ""}> Acompanhar</label>
          <span class="toolbar-spacer"></span>
          <button type="button" class="btn btn-secondary btn-sm${hasSecrets ? "" : " hidden"}" id="logs-reveal" aria-pressed="${logsState.reveal}">${icon(logsState.reveal ? "eye-off" : "eye", 14)} ${logsState.reveal ? "Ocultar valores" : "Revelar valores"}</button>
          <button type="button" class="btn btn-secondary btn-sm" id="logs-refresh" title="Recarregar logs">${icon("refresh-cw", 14)} Atualizar</button>
          <button type="button" class="btn btn-secondary btn-sm" id="logs-copy" title="Copiar logs exibidos" ${logsState.loaded ? "" : "disabled"}>${icon("copy", 14)} Copiar</button>
          <button type="button" class="btn btn-secondary btn-sm" id="logs-download" title="Baixar log como arquivo .log" ${logsState.loaded ? "" : "disabled"}>${icon("download", 14)} Baixar</button>
        </div>
        <div class="logs-filter-row">
          <label class="search-box search-box-sm logs-search">
            ${icon("search", 14)}
            <input type="search" id="logs-search" placeholder="Filtrar linhas por texto…" value="${escapeHtml(logsState.query)}" autocomplete="off" spellcheck="false" aria-label="Filtrar linhas dos logs">
            <button type="button" class="search-clear${logsState.query ? "" : " hidden"}" id="logs-search-clear" aria-label="Limpar filtro de logs">${icon("x", 12)}</button>
          </label>
          <span class="hint" id="logs-filter-count"></span>
        </div>
      </div>
      <div class="console">
        <div class="console-head">
          <div class="console-head-left"><span class="console-dots"><i></i><i></i><i></i></span><span id="logs-head-text">docker logs --tail ${logsState.tail}${logsState.timestamps ? " --timestamps" : ""} ${escapeHtml(name)}${logsState.follow ? " · acompanhando" : ""}</span></div>
        </div>
        <pre class="console-body tall${logsState.wrap ? " wrap" : ""}" id="logs-output" data-placeholder="Carregando logs…">${logsState.loaded ? escapeHtml(display.text || (display.filtered ? "(nenhuma linha corresponde ao filtro)" : "(sem saída)")) : logsState.lastError ? "" : ""}</pre>
      </div>
    `;
    const out = bodyEl.querySelector("#logs-output");
    if (logsState.lastError && !logsState.loaded && out) {
      out.textContent = logsState.lastError;
    }
    bodyEl.querySelector("#logs-tail").addEventListener("change", (event) => {
      logsState.tail = Number(event.target.value) || 200;
      updateLogsHead();
      if (logsState.follow) startLogsFollow({ reset: true });
      else fetchLogs();
    });
    bodyEl.querySelector("#logs-ts").addEventListener("change", (event) => {
      logsState.timestamps = event.target.checked;
      updateLogsHead();
      if (logsState.follow) startLogsFollow({ reset: true });
      else fetchLogs();
    });
    bodyEl.querySelector("#logs-wrap").addEventListener("change", (event) => {
      logsState.wrap = event.target.checked;
      out?.classList.toggle("wrap", logsState.wrap);
    });
    bodyEl.querySelector("#logs-follow").addEventListener("change", (event) => {
      logsState.follow = event.target.checked;
      if (logsState.follow) {
        startLogsFollow({ reset: true });
        toast("Acompanhamento em tempo real ativado.", "info", { duration: 2000 });
      } else {
        stopLogsFollow();
        toast("Acompanhamento em tempo real desativado.", "info", { duration: 1800 });
      }
      updateLogsHead();
    });
    bodyEl.querySelector("#logs-search").addEventListener("input", (event) => {
      logsState.query = event.target.value;
      bodyEl.querySelector("#logs-search-clear")?.classList.toggle("hidden", !logsState.query);
      updateLogsOutput();
    });
    bodyEl.querySelector("#logs-search-clear").addEventListener("click", () => {
      logsState.query = "";
      const input = bodyEl.querySelector("#logs-search");
      if (input) { input.value = ""; input.focus(); }
      bodyEl.querySelector("#logs-search-clear")?.classList.add("hidden");
      updateLogsOutput();
    });
    bodyEl.querySelector("#logs-reveal")?.addEventListener("click", () => {
      logsState.reveal = !logsState.reveal;
      updateLogsOutput();
    });
    bodyEl.querySelector("#logs-refresh").addEventListener("click", () => {
      if (logsState.follow) startLogsFollow({ reset: true });
      else fetchLogs();
    });
    bodyEl.querySelector("#logs-copy").addEventListener("click", () => {
      if (!logsState.loaded) return;
      const filtered = currentLogsDisplay();
      copyWithToast(filtered.text || "(sem saída)", "Logs copiados.");
    });
    bodyEl.querySelector("#logs-download").addEventListener("click", () => downloadLogs());
    if (logsState.follow) startLogsFollow({ reset: true });
    else if (!logsState.loaded) fetchLogs();
    else {
      updateLogsOutput({ scroll: true });
    }
  }

  async function fetchLogs({ silent = false } = {}) {
    if (loadingLogs || closed) return;
    loadingLogs = true;
    const out = bodyEl.querySelector("#logs-output");
    const copyBtn = bodyEl.querySelector("#logs-copy");
    const downloadBtn = bodyEl.querySelector("#logs-download");
    const refreshBtn = bodyEl.querySelector("#logs-refresh");
    if (out && !silent) {
      out.textContent = "Carregando logs…";
      out.dataset.placeholder = "Carregando logs…";
    }
    if (copyBtn) copyBtn.disabled = true;
    if (downloadBtn) downloadBtn.disabled = true;
    if (refreshBtn) refreshBtn.disabled = true;
    try {
      const response = await api.containers.logs(name, { tail: logsState.tail, timestamps: logsState.timestamps });
      if (closed) return;
      logsState.text = response.logs || "";
      logsState.loaded = true;
      logsState.lastError = null;
      updateLogsOutput({ scroll: true });
      const freshCopy = bodyEl.querySelector("#logs-copy");
      const freshDownload = bodyEl.querySelector("#logs-download");
      if (freshCopy) freshCopy.disabled = false;
      if (freshDownload) freshDownload.disabled = false;
    } catch (error) {
      if (closed) return;
      logsState.lastError = `Erro ao carregar logs: ${error?.message || "falha desconhecida"}${error?.hint ? `\n${error.hint}` : ""}`;
      if (silent && logsState.loaded) {
        // Mantém os últimos logs visíveis e informa a falha no contador.
        updateLogsOutput();
      } else {
        logsState.loaded = false;
        const freshOut = bodyEl.querySelector("#logs-output");
        if (freshOut) freshOut.textContent = logsState.lastError;
        const revealBtn = bodyEl.querySelector("#logs-reveal");
        if (revealBtn) revealBtn.classList.add("hidden");
        const countEl = bodyEl.querySelector("#logs-filter-count");
        if (countEl) countEl.textContent = "Falha ao atualizar";
      }
    } finally {
      loadingLogs = false;
      const freshRefresh = bodyEl.querySelector("#logs-refresh");
      const freshCopy = bodyEl.querySelector("#logs-copy");
      const freshDownload = bodyEl.querySelector("#logs-download");
      if (freshRefresh) freshRefresh.disabled = false;
      if (freshCopy && logsState.loaded) freshCopy.disabled = false;
      if (freshDownload && logsState.loaded) freshDownload.disabled = false;
    }
  }

  function renderJson() {
    const full = JSON.stringify(details.inspect || {}, null, 2);
    const masked = JSON.stringify(maskInspectData(details.inspect || {}), null, 2);
    const hasSecrets = full !== masked;
    bodyEl.innerHTML = `
      <div class="drawer-logs-toolbar">
        <span class="hint" style="flex:1">Resposta completa de <code>docker inspect ${escapeHtml(name)}</code>.</span>
        ${hasSecrets ? `<button type="button" class="btn btn-secondary btn-sm" id="json-reveal" aria-pressed="false">${icon("eye", 14)} Revelar valores</button>` : ""}
        <button type="button" class="btn btn-secondary btn-sm" id="json-copy">${icon("copy", 14)} Copiar JSON</button>
      </div>
      <pre class="code-block" id="json-output">${escapeHtml(masked)}</pre>
    `;
    const outputEl = bodyEl.querySelector("#json-output");
    const revealBtn = bodyEl.querySelector("#json-reveal");
    revealBtn?.addEventListener("click", () => {
      const showing = revealBtn.getAttribute("aria-pressed") === "true";
      const next = !showing;
      revealBtn.setAttribute("aria-pressed", String(next));
      revealBtn.innerHTML = `${icon(next ? "eye-off" : "eye", 14)} ${next ? "Ocultar valores" : "Revelar valores"}`;
      if (outputEl) outputEl.textContent = next ? full : masked;
    });
    const copyBtn = bodyEl.querySelector("#json-copy");
    copyBtn.title = "Copia o JSON exibido (valores mascarados salvo se revelados)";
    copyBtn.addEventListener("click", () => copyWithToast(outputEl?.textContent || masked, "JSON copiado."));
  }

  /* Eventos */
  overlay.addEventListener("click", async (event) => {
    const revealEnvBtn = event.target.closest("[data-reveal-env]");
    if (revealEnvBtn && overlay.contains(revealEnvBtn)) {
      const chip = revealEnvBtn.closest("[data-secret-chip]");
      const valueEl = chip?.querySelector("[data-secret-value]");
      const maskEl = chip?.querySelector("[data-secret-mask]");
      if (valueEl && maskEl) {
        const nowHidden = valueEl.hidden;
        valueEl.hidden = !nowHidden;
        maskEl.hidden = nowHidden;
        revealEnvBtn.innerHTML = icon(nowHidden ? "eye-off" : "eye", 13);
        revealEnvBtn.title = nowHidden ? "Ocultar valor" : "Revelar valor";
        revealEnvBtn.setAttribute("aria-pressed", String(nowHidden));
      }
      return;
    }
    const tabBtn = event.target.closest("[data-drawer-tab]");
    if (tabBtn) {
      activeTab = tabBtn.dataset.drawerTab;
      renderActiveTab();
      return;
    }
    const actionEl = event.target.closest("[data-drawer]");
    if (!actionEl) return;
    const action = actionEl.dataset.drawer;

    if (action === "close") {
      close();
    } else if (action === "edit") {
      close();
    } else if (action === "delete") {
      const ref = { ...initialContainer, state: currentState() };
      close();
      onDelete?.(ref);
    } else if (action === "terminal") {
      if (currentState() !== "running") {
        toast("Inicie o container antes de abrir o terminal.", "warning");
        return;
      }
      openTerminal(name, {
        onChanged: async () => {
          if (closed) return;
          await loadDetails(false);
          onChanged?.();
        },
      });
    } else if (action === "files") {
      const state = details ? currentState() : String(initialContainer.state || "").toLowerCase();
      if (state !== "running") {
        toast(
          state === "paused"
            ? "Retome o container antes de acessar os arquivos."
            : "Inicie o container antes de acessar os arquivos.",
          "warning"
        );
        return;
      }
      openContainerFilesModal({
        name,
        image: details?.inspect?.Config?.Image || initialContainer.image,
        state,
      });
    } else if (action === "host-terminal") {
      openHostTerminalModal({ name, image: initialContainer.image });
    } else if (action === "toggle") {
      const state = currentState();
      const running = state === "running";
      const paused = state === "paused";
      const nextAction = running ? "stop" : paused ? "unpause" : "start";
      setButtonLoading(actionEl, true, running ? "Parando…" : paused ? "Retomando…" : "Iniciando…");
      try {
        const response = await api.containers.action(name, nextAction);
        toast(response.message || "Ação concluída.", "success");
        await loadDetails(false);
        if (activeTab === "logs") logsState.loaded = false;
        onChanged?.();
      } catch (error) {
        toastApiError(error);
      } finally {
        setButtonLoading(toggleBtn, false);
      }
    }
  });

  loadDetails(true);

  return { close };
}
