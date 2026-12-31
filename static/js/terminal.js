/* ==========================================================================
   DockPilot — terminal interativo (xterm.js + WebSocket + PTY)
   ========================================================================== */

import { api } from "./api.js";
import { appState } from "./state.js";
import {
  icon,
  escapeHtml,
  toast,
  toastApiError,
  lockScroll,
  unlockScroll,
  setButtonLoading,
  copyText,
  showInlineAlert,
  rawHtml,
  setSafeHtml,
} from "./ui.js";
import { parseCommandsInput, debounce, clampNumber } from "./utils.js";
import { openHostTerminalModal } from "./components/host-terminal.js";

const THEME = {
  background: "#090705",
  foreground: "#f0e6d8",
  cursor: "#e0a458",
  cursorAccent: "#090705",
  selectionBackground: "rgba(224, 164, 88, 0.32)",
  black: "#120e0a",
  red: "#e66a5c",
  green: "#4ecb8c",
  yellow: "#e9b84f",
  blue: "#e8b877",
  magenta: "#e2b183",
  cyan: "#f1c27d",
  white: "#ede4d8",
  brightBlack: "#827465",
  brightRed: "#f3a398",
  brightGreen: "#8be0b2",
  brightYellow: "#f7dda0",
  brightBlue: "#f2c98f",
  brightMagenta: "#e8c69a",
  brightCyan: "#f5d59c",
  brightWhite: "#fdf7ef",
};

/**
 * Abre o terminal interativo de um container.
 * @param {string} name
 * @param {{ onChanged?: () => void }} options
 */
export function openTerminal(name, options = {}) {
  const { onChanged = null } = options;
  if (typeof window.Terminal !== "function") {
    toast("Biblioteca do terminal (xterm.js) não carregou.", "error");
    return;
  }

  let closed = false;
  let socket = null;
  let terminal = null;
  let fitAddon = null;
  let resizeObserver = null;
  let currentConfig = null;
  let frame = null;
  let closing = false;
  const previouslyFocused = document.activeElement;
  const shellInputId = `term-shell-${Date.now()}`;

  const overlay = document.createElement("div");
  overlay.className = "terminal-overlay";
  overlay.innerHTML = `
    <div class="terminal-modal" role="dialog" aria-modal="true" aria-label="Terminal do container ${escapeHtml(name)}" tabindex="-1">
      <div class="terminal-head">
        <div class="terminal-dots" aria-hidden="true"><i></i><i></i><i></i></div>
        <div class="terminal-title">
          ${icon("terminal", 16)}
          <span class="truncate">${escapeHtml(name)}</span>
          <span class="badge badge-blue hide-sm" data-shell-badge>shell automático</span>
        </div>
        <div class="terminal-actions">
          <button type="button" class="btn btn-sm btn-secondary" data-term="toggle-panel" title="Configurar comandos de inicialização">
            ${icon("zap", 14)}<span class="btn-label">Comandos de init <span class="badge badge-blue" data-init-count>0</span></span>
          </button>
          <button type="button" class="btn-icon btn-icon-sm btn-icon-bordered" data-term="host-terminal" title="Abrir no terminal do PC">${icon("command", 15)}</button>
          <button type="button" class="btn-icon btn-icon-sm btn-icon-bordered" data-term="reconnect" title="Reconectar terminal">${icon("rotate-cw", 15)}</button>
          <button type="button" class="btn-icon btn-icon-sm btn-icon-bordered" data-term="close" title="Fechar terminal (Esc)">${icon("x", 16)}</button>
        </div>
      </div>
      <div class="terminal-body">
        <div class="terminal-stage">
          <div class="terminal-host"></div>
          <div class="terminal-ended hidden" data-ended>
            <span class="badge badge-slate" data-ended-badge>Desconectado</span>
            <p data-ended-message></p>
            <div class="inline-flex" data-ended-actions></div>
          </div>
        </div>
        <aside class="terminal-panel" aria-label="Comandos de inicialização">
          <div class="terminal-panel-head">
            <div>
              <h3>${icon("zap", 16)} Comandos de inicialização</h3>
              <p>Executados dentro do shell sempre que você abrir o terminal deste container. Perfeito para containers efêmeros que perdem alterações ao reiniciar.</p>
            </div>
            <button type="button" class="btn-icon btn-icon-sm" data-term="close-panel" title="Fechar painel">${icon("x", 16)}</button>
          </div>
          <div class="terminal-panel-body">
            <div class="js-term-alert"></div>
            <div class="field">
              <label for="${shellInputId}">Shell</label>
              <input id="${shellInputId}" class="input mono" data-term-field="shell" placeholder="Detectar automaticamente (bash → sh)" autocomplete="off" spellcheck="false">
              <div class="hint">Caminho absoluto dentro do container. Deixe vazio para detectar automaticamente.</div>
            </div>
            <label class="switch">
              <input type="checkbox" data-term-field="run_init">
              <span class="switch-track"></span>
              <span class="switch-text">
                <strong>Executar ao abrir o terminal</strong>
                <span>Se desativado, os comandos ficam salvos mas não rodam.</span>
              </span>
            </label>
            <div class="field">
              <label>Comandos <span class="optional">um por linha</span></label>
              <textarea class="textarea mono" rows="11" data-term-field="init_commands" spellcheck="false" placeholder="apt-get update &amp;&amp; apt-get install -y curl vim&#10;alias ll='ls -la'&#10;cd /app"></textarea>
              <div class="hint">Linhas em branco e iniciadas por <code>#</code> são ignoradas. Ex.: <code>apt-get update &amp;&amp; apt-get install -y nano</code></div>
            </div>
          </div>
          <div class="terminal-panel-foot">
            <button type="button" class="btn btn-primary" data-term="save-restart">${icon("rotate-cw", 15)} Salvar e reiniciar terminal</button>
            <div class="row">
              <button type="button" class="btn btn-secondary btn-sm" data-term="save-only">${icon("save", 14)} Salvar</button>
              <button type="button" class="btn btn-ghost btn-sm" data-term="discard">Descartar alterações</button>
            </div>
          </div>
        </aside>
      </div>
      <div class="terminal-statusbar">
        <span><span class="event-dot" data-status-dot></span><span data-status-text>Conectando…</span></span>
        <span class="hide-sm">${icon("zap", 12)} init: <code data-status-init>—</code></span>
        <span class="spacer"></span>
        <span>${icon("info", 12)} Ctrl+Shift+C / Ctrl+Shift+V para copiar e colar</span>
      </div>
    </div>
  `;
  document.getElementById("modal-root").appendChild(overlay);
  lockScroll();

  const $ = (selector) => overlay.querySelector(selector);
  const hostEl = $(".terminal-host");
  const endedEl = $("[data-ended]");
  const panelEl = $(".terminal-panel");
  const statusDot = $("[data-status-dot]");
  const statusText = $("[data-status-text]");
  const statusInit = $("[data-status-init]");
  const shellBadge = $("[data-shell-badge]");
  const initCount = $("[data-init-count]");
  const fields = {
    shell: $('[data-term-field="shell"]'),
    run_init: $('[data-term-field="run_init"]'),
    init_commands: $('[data-term-field="init_commands"]'),
  };
  const panelAlert = $(".js-term-alert");

  /* ------------------------------------------------------------------ */
  /* xterm                                                               */
  /* ------------------------------------------------------------------ */
  const settings = appState.settings || {};
  const fit = () => {
    if (closed || !fitAddon) return;
    try {
      fitAddon.fit();
    } catch { /* ignore */ }
  };

  try {
    terminal = new window.Terminal({
      cursorBlink: true,
      cursorStyle: "bar",
      fontFamily: '"JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
      fontSize: clampNumber(settings.terminal_font_size, 10, 24, 14),
      lineHeight: 1.2,
      letterSpacing: 0,
      scrollback: clampNumber(settings.terminal_scrollback, 500, 100000, 5000),
      theme: THEME,
      allowProposedApi: true,
      convertEol: false,
    });
    if (typeof window.FitAddon?.FitAddon === "function") {
      fitAddon = new window.FitAddon.FitAddon();
      terminal.loadAddon(fitAddon);
    }
    // O xterm.js injeta elementos <style> dinamicamente (tema/dimensões).
    // Aplica o nonce CSP da página apenas durante a criação desses estilos.
    const cspNonce = document.querySelector('meta[name="csp-nonce"]')?.content || "";
    const originalCreateElement = document.createElement;
    if (cspNonce) {
      document.createElement = function (tagName, options) {
        const el = originalCreateElement.call(document, tagName, options);
        if (String(tagName).toLowerCase() === "style") {
          el.nonce = cspNonce;
        }
        return el;
      };
    }
    try {
      terminal.open(hostEl);
    } finally {
      if (cspNonce) document.createElement = originalCreateElement;
    }

    terminal.onData((data) => {
      if (socket && socket.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify({ type: "input", data }));
      }
    });
    terminal.onResize(({ cols, rows }) => {
      if (socket && socket.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify({ type: "resize", cols, rows }));
      }
    });
    terminal.attachCustomKeyEventHandler((event) => {
      if (event.type !== "keydown") return true;
      const mod = event.ctrlKey && event.shiftKey;
      if (mod && event.code === "KeyC") {
        const selection = terminal.getSelection();
        if (selection) copyText(selection).then(() => toast("Seleção copiada.", "success", { duration: 1600 })).catch(() => {});
        return false;
      }
      return true;
    });

    resizeObserver = new ResizeObserver(debounce(() => fit(), 80));
    resizeObserver.observe(hostEl);
  } catch {
    closed = true;
    try { terminal?.dispose(); } catch { /* ignore */ }
    try { resizeObserver?.disconnect(); } catch { /* ignore */ }
    overlay.remove();
    unlockScroll();
    toast("Não foi possível iniciar o terminal.", "error");
    return;
  }

  /* ------------------------------------------------------------------ */
  /* Status / painel                                                     */
  /* ------------------------------------------------------------------ */
  function setStatus(text, tone = "slate") {
    statusText.textContent = text;
    statusDot.className = `event-dot ${tone}`;
  }

  function updateInitSummary() {
    const commands = currentConfig?.init_commands || [];
    initCount.textContent = String(commands.length);
    if (!commands.length) {
      statusInit.textContent = "nenhum comando";
    } else if (currentConfig.run_init === false) {
      statusInit.textContent = `${commands.length} (desativados)`;
    } else {
      statusInit.textContent = `${commands.length} a cada sessão`;
    }
  }

  function fillPanel() {
    if (!currentConfig) return;
    fields.shell.value = currentConfig.shell || "";
    fields.run_init.checked = currentConfig.run_init !== false;
    fields.init_commands.value = (currentConfig.init_commands || []).join("\n");
    shellBadge.textContent = currentConfig.shell || "shell automático";
    updateInitSummary();
  }

  function readPanel() {
    return {
      ...(currentConfig || {}),
      shell: fields.shell.value.trim(),
      run_init: fields.run_init.checked,
      init_commands: parseCommandsInput(fields.init_commands.value),
    };
  }

  /* ------------------------------------------------------------------ */
  /* Overlay de sessão encerrada                                         */
  /* ------------------------------------------------------------------ */
  function hideEnded() {
    endedEl.classList.add("hidden");
  }

  function showEnded({ badge = "Desconectado", badgeClass = "badge-slate", message = "", actions = "" }) {
    endedEl.classList.remove("hidden");
    const badgeEl = endedEl.querySelector("[data-ended-badge]");
    const safeBadgeClass = String(badgeClass || "").replace(/[^A-Za-z0-9_-]/g, "");
    badgeEl.className = `badge ${safeBadgeClass}`;
    badgeEl.textContent = badge;
    endedEl.querySelector("[data-ended-message]").textContent = message;
    setSafeHtml(endedEl.querySelector("[data-ended-actions]"), actions);
  }

  function defaultEndedActions(allowStart = false) {
    return rawHtml(`
      <button type="button" class="btn btn-primary btn-sm" data-ended-action="reconnect">${icon("rotate-cw", 14)} Reconectar</button>
      ${allowStart ? `<button type="button" class="btn btn-secondary btn-sm" data-ended-action="start">${icon("play", 13)} Iniciar container</button>` : ""}
    `);
  }

  endedEl.addEventListener("click", async (event) => {
    if (closed) return;
    const button = event.target.closest("[data-ended-action]");
    if (!button) return;
    const action = button.dataset.endedAction;
    if (action === "reconnect") {
      connect();
    } else if (action === "start") {
      setButtonLoading(button, true, "Iniciando…");
      try {
        await api.containers.action(name, "start");
        if (closed) return;
        if (typeof onChanged === "function") onChanged();
        await new Promise((resolve) => setTimeout(resolve, 450));
        if (closed) return;
        await connect();
      } catch (error) {
        if (closed) return;
        setButtonLoading(button, false);
        toastApiError(error);
      }
    }
  });

  /* ------------------------------------------------------------------ */
  /* Conexão WebSocket                                                   */
  /* ------------------------------------------------------------------ */
  function closeSocket() {
    if (socket) {
      const old = socket;
      socket = null;
      try { old.close(1000); } catch { /* ignore */ }
    }
  }

  async function loadConfig() {
    const data = await api.containers.terminalConfig(name);
    currentConfig = {
      env: {},
      working_dir: "",
      run_init: true,
      ...data.terminal,
    };
    fillPanel();
    return data;
  }

  async function connect({ clear = true } = {}) {
    if (closed) return;
    closeSocket();
    hideEnded();
    setStatus("Conectando…", "amber");
    if (clear) {
      try {
        terminal.reset();
      } catch { /* ignore */ }
    }
    fit();
    await new Promise((resolve) => setTimeout(resolve, 30));
    if (closed) return;
    fit();

    const cols = terminal.cols || 100;
    const rows = terminal.rows || 30;
    let ws;
    try {
      ws = new WebSocket(api.containers.terminalWsUrl(name, cols, rows));
    } catch (error) {
      if (closed) return;
      setStatus("Erro", "red");
      showEnded({
        badge: "Erro",
        badgeClass: "badge-red",
        message: `Não foi possível abrir a conexão: ${error?.message || error}`,
        actions: defaultEndedActions(false),
      });
      return;
    }
    ws.binaryType = "arraybuffer";
    socket = ws;

    ws.onopen = () => {
      if (ws !== socket) return;
      setStatus("Conectado", "green");
      terminal.focus();
      fit();
    };
    ws.onmessage = (event) => {
      if (ws !== socket) return;
      if (event.data instanceof ArrayBuffer) {
        terminal.write(new Uint8Array(event.data));
      } else if (typeof event.data === "string") {
        terminal.write(event.data);
      }
      if (!endedEl.classList.contains("hidden")) hideEnded();
    };
    ws.onerror = () => {
      if (ws !== socket) return;
      setStatus("Erro de conexão", "red");
    };
    ws.onclose = (event) => {
      if (ws !== socket) return;
      socket = null;
      setStatus("Sessão encerrada", "red");
      handleClose(event);
    };
  }

  function handleClose(event) {
    const code = event.code;
    let badge = "Sessão encerrada";
    let badgeClass = "badge-slate";
    let message = "O shell foi encerrado. Ao reconectar, uma nova sessão é criada e os comandos de inicialização são executados novamente.";
    let allowStart = false;
    if (code === 4401) {
      showEnded({
        badge: "Login necessário",
        badgeClass: "badge-red",
        message: "Sua sessão expirou ou o acesso exige login. Entre novamente para abrir o terminal.",
        actions: rawHtml(`<a class="btn btn-primary btn-sm" href="/login">${icon("check", 14)} Fazer login</a>`),
      });
      return;
    }
    if (code === 4409) {
      badge = "Container parado";
      badgeClass = "badge-amber";
      message = `O container '${name}' não está em execução. Inicie-o para abrir o terminal.`;
      allowStart = true;
    } else if (code === 4404) {
      badge = "Não encontrado";
      badgeClass = "badge-red";
      message = "O container não existe mais. Ele pode ter sido removido.";
    } else if (code === 4400) {
      badge = "Nome inválido";
      badgeClass = "badge-red";
      message = "O nome do container é inválido.";
    } else if (code === 4500 || code === 4503) {
      badge = "Falha ao conectar";
      badgeClass = "badge-red";
      message = "Não foi possível iniciar a sessão no container. Verifique se o Docker está em execução e tente reconectar.";
    }
    showEnded({ badge, badgeClass, message, actions: defaultEndedActions(allowStart) });
  }

  /* ------------------------------------------------------------------ */
  /* Ações do cabeçalho / painel                                         */
  /* ------------------------------------------------------------------ */
  overlay.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-term]");
    if (!button) return;
    const action = button.dataset.term;

    if (action === "close") {
      closeTerminal();
      return;
    }
    if (action === "toggle-panel") {
      openPanel(!panelEl.classList.contains("open"));
      return;
    }
    if (action === "host-terminal") {
      openHostTerminalModal({ name });
      return;
    }
    if (action === "close-panel") {
      openPanel(false);
      return;
    }
    if (action === "reconnect") {
      setButtonLoading(button, true);
      try {
        const data = await loadConfig();
        if (closed) return;
        if (!data.running) {
          setStatus("Container parado", "red");
          handleClose({ code: 4409 });
          return;
        }
        await connect();
      } catch (error) {
        if (closed) return;
        setStatus("Erro", "red");
        showEnded({ badge: "Erro", badgeClass: "badge-red", message: error?.message || "Falha ao carregar o terminal.", actions: defaultEndedActions(false) });
      } finally {
        if (!closed) setButtonLoading(button, false);
      }
      return;
    }
    if (action === "discard") {
      fillPanel();
      showInlineAlert(panelAlert, "", "info");
      return;
    }
    if (action === "save-only" || action === "save-restart") {
      if (!currentConfig) return;
      const payload = readPanel();
      showInlineAlert(panelAlert, "", "info");
      setButtonLoading(button, true, "Salvando…");
      try {
        const response = await api.containers.saveTerminalConfig(name, payload);
        if (closed) return;
        currentConfig = { ...currentConfig, ...response.terminal };
        fillPanel();
        if (typeof onChanged === "function") onChanged();
        toast(response.message || "Configuração de terminal salva.", "success");
        if (action === "save-restart") {
          await connect();
        }
      } catch (error) {
        if (closed) return;
        showInlineAlert(panelAlert, error?.message || "Não foi possível salvar.", "error", error?.hint || "");
        toastApiError(error);
      } finally {
        if (!closed) setButtonLoading(button, false);
      }
    }
  });

  function openPanel(open) {
    panelEl.classList.toggle("open", open);
    $('[data-term="toggle-panel"]').classList.toggle("active", open);
    setTimeout(() => {
      if (closed) return;
      fit();
      if (open) fields.init_commands.focus({ preventScroll: true });
    }, 320);
  }

  function onKeydown(event) {
    if (event.defaultPrevented || closed) return;
    if (event.key === "Escape") {
      if (closing) return;
      const topModal = document.querySelector(".modal-overlay");
      if (topModal) return;
      closing = true;
      closeTerminal();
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
      overlay.querySelector(".terminal-modal")?.focus({ preventScroll: true });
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

  function closeTerminal() {
    if (closed) return;
    closed = true;
    closing = true;
    document.removeEventListener("keydown", onKeydown);
    closeSocket();
    if (resizeObserver) resizeObserver.disconnect();
    try { terminal.dispose(); } catch { /* ignore */ }
    overlay.remove();
    unlockScroll();
    if (typeof onChanged === "function") onChanged();
    if (previouslyFocused && typeof previouslyFocused.focus === "function" && document.contains(previouslyFocused)) {
      try { previouslyFocused.focus({ preventScroll: true }); } catch { /* ignore */ }
    }
  }

  /* ------------------------------------------------------------------ */
  /* Inicialização                                                       */
  /* ------------------------------------------------------------------ */
  (async function init() {
    // Mostra um estado inicial enquanto carrega a configuração.
    showEnded({ badge: "Conectando", badgeClass: "badge-blue", message: "Preparando o terminal…", actions: "" });
    setStatus("Carregando configuração…", "amber");
    try {
      const data = await loadConfig();
      if (closed) return;
      document.fonts?.ready?.then(() => fit()).catch(() => {});
      if (!data.running) {
        setStatus("Container parado", "red");
        handleClose({ code: 4409 });
        return;
      }
      await connect();
    } catch (error) {
      if (closed) return;
      setStatus("Erro", "red");
      const message = error?.message || "Não foi possível carregar a configuração do terminal.";
      showEnded({ badge: "Erro", badgeClass: "badge-red", message, actions: defaultEndedActions(false) });
      toastApiError(error);
    }
  })();
}

export { THEME as TERMINAL_THEME };
