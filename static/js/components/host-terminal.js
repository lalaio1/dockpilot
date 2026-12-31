/* ==========================================================================
   DockPilot — abrir container no terminal do PC (comando + abertura direta)
   ========================================================================== */

import { api } from "../api.js";
import {
  icon,
  escapeHtml,
  toast,
  openModal,
  setButtonLoading,
  copyWithToast,
  showInlineAlert,
} from "../ui.js";
import { quoteArg, quoteArgPowerShell, joinArgsFor, hasPythonWhitespace } from "../utils.js";

const SHELL_OPTIONS = ["/bin/bash", "/bin/sh", "/bin/ash", "/bin/zsh"];

function buildInvocation(tokens, platform) {
  const joined = joinArgsFor(tokens, platform);
  if (platform === "windows" && quoteArgPowerShell(tokens[0]).startsWith("'")) {
    return `& ${joined}`;
  }
  return joined;
}

function buildHostCommand(name, terminal, shell, state, platform = "posix") {
  const status = String(state || "").toLowerCase();
  const execTokens = ["docker", "exec", "-it"];
  for (const [key, value] of Object.entries(terminal.env || {})) {
    execTokens.push("-e", `${key}=${value}`);
  }
  if (terminal.working_dir) execTokens.push("-w", terminal.working_dir);
  execTokens.push(name, shell || "/bin/bash");
  const execCommand = buildInvocation(execTokens, platform);
  if (platform === "windows") {
    if (status === "paused") {
      const start = buildInvocation(["docker", "unpause", name], platform);
      return `${start}; if ($LASTEXITCODE -eq 0) { ${execCommand} }`;
    }
    if (status !== "running") {
      const start = buildInvocation(["docker", "start", name], platform);
      return `${start}; if ($LASTEXITCODE -eq 0) { ${execCommand} }`;
    }
    return execCommand;
  }
  if (status === "paused") {
    return `docker unpause ${quoteArg(name)} && ${execCommand}`;
  }
  if (status !== "running") {
    return `docker start ${quoteArg(name)} && ${execCommand}`;
  }
  return execCommand;
}

function validateShell(value) {
  const text = String(value || "").trim();
  if (!text) return "Informe o shell (ex.: /bin/bash).";
  if (!text.startsWith("/")) return "Use um caminho absoluto (ex.: /bin/bash).";
  if (hasPythonWhitespace(text)) return "O shell não pode conter espaços.";
  return "";
}

function footLabel(state) {
  if (state === "paused") return "docker unpause + docker exec -it";
  if (state !== "running") return "docker start + docker exec -it";
  return "docker exec -it";
}

/**
 * Abre o modal "Abrir no terminal do PC".
 * @param {{ name: string, image?: string } | string} container
 */
export function openHostTerminalModal(container) {
  const name = typeof container === "string" ? container : container?.name;
  if (!name) return;
  const subtitle = typeof container === "object" && container?.image
    ? `${container.name} · ${container.image}`
    : name;

  const modal = openModal({
    title: "Abrir no terminal do PC",
    subtitle,
    iconName: "command",
    size: "modal-lg",
    body: `
      <div class="modal-stack">
        <div class="js-host-alert"></div>
        <div class="loading-block" data-host-loading><span class="spinner"></span> Carregando dados do container…</div>
        <div class="modal-stack hidden" data-host-content>
          <div data-host-state-alert></div>
          <div class="field">
            <label for="host-shell">Shell</label>
            <input type="text" class="input mono" id="host-shell" list="host-shell-options" spellcheck="false" autocomplete="off" placeholder="/bin/bash">
            <datalist id="host-shell-options">
              ${SHELL_OPTIONS.map((item) => `<option value="${escapeHtml(item)}"></option>`).join("")}
            </datalist>
            <div class="hint">O comando usa este shell dentro do container. Se ele não existir na imagem, troque por <code>/bin/sh</code> ou <code>/bin/ash</code>.</div>
            <div class="field-error" id="host-shell-error" hidden></div>
          </div>
          <div class="console">
            <div class="console-head">
              <div class="console-head-left"><span class="console-dots"><i></i><i></i><i></i></span><span>Comando para colar no terminal</span></div>
              <button type="button" class="btn-icon btn-icon-sm" id="host-copy-top" title="Copiar comando">${icon("copy", 14)}</button>
            </div>
            <pre class="console-body command" id="host-command"></pre>
            <div class="console-foot"><span id="host-foot-left">docker exec -it</span><span>execute na máquina que roda o Docker</span></div>
          </div>
          <div class="modal-stack" data-host-notes></div>
          <p class="hint" id="host-open-hint">O navegador não abre o terminal do seu computador diretamente. Copie o comando e cole no terminal — ou use <strong>Abrir no terminal do PC</strong>, que funciona quando o DockPilot está rodando na mesma máquina, com ambiente gráfico e um emulador como gnome-terminal, konsole ou xterm.</p>
        </div>
      </div>
    `,
    footer: `
      <button type="button" class="btn btn-ghost" data-modal-close>Fechar</button>
      <button type="button" class="btn btn-secondary" id="host-open" disabled>${icon("command", 14)} Abrir no terminal do PC</button>
      <button type="button" class="btn btn-primary" id="host-copy" disabled>${icon("copy", 14)} Copiar comando</button>
    `,
  });

  const alertEl = modal.body.querySelector(".js-host-alert");
  const loadingEl = modal.body.querySelector("[data-host-loading]");
  const contentEl = modal.body.querySelector("[data-host-content]");
  const stateAlertEl = modal.body.querySelector("[data-host-state-alert]");
  const shellInput = modal.body.querySelector("#host-shell");
  const shellErrorEl = modal.body.querySelector("#host-shell-error");
  const commandEl = modal.body.querySelector("#host-command");
  const footLeftEl = modal.body.querySelector("#host-foot-left");
  const notesEl = modal.body.querySelector("[data-host-notes]");
  const openHintEl = modal.body.querySelector("#host-open-hint");
  const copyTopBtn = modal.body.querySelector("#host-copy-top");
  const copyBtn = modal.foot.querySelector("#host-copy");
  const openBtn = modal.foot.querySelector("#host-open");

  let details = null;
  let state = "unknown";
  let hostPlatform = "posix";
  let lastCommand = "";

  function renderStateAlert() {
    if (state === "paused") {
      stateAlertEl.innerHTML = `<div class="alert alert-warning">${icon("alert-triangle", 17)}<div class="alert-body"><strong>Container pausado.</strong> O comando abaixo retoma o container antes de abrir o terminal.</div></div>`;
    } else if (state !== "running") {
      stateAlertEl.innerHTML = `<div class="alert alert-warning">${icon("alert-triangle", 17)}<div class="alert-body"><strong>Container parado.</strong> O comando abaixo inicia o container antes de abrir o terminal. Se preferir, inicie-o na lista primeiro.</div></div>`;
    } else {
      stateAlertEl.innerHTML = "";
    }
  }

  function updateCommand() {
    if (!details) return;
    const shell = shellInput.value.trim();
    const error = validateShell(shell);
    shellErrorEl.hidden = !error;
    shellErrorEl.textContent = error;
    shellInput.classList.toggle("invalid", Boolean(error));
    const valid = !error;
    copyBtn.disabled = !valid;
    copyTopBtn.disabled = !valid;
    openBtn.disabled = !valid;
    if (!valid) {
      lastCommand = "";
      commandEl.textContent = "";
      footLeftEl.textContent = "—";
      return;
    }
    lastCommand = buildHostCommand(name, details.terminal || {}, shell, state, hostPlatform);
    commandEl.textContent = lastCommand;
    footLeftEl.textContent = footLabel(state);
  }

  async function copyCommand() {
    if (!lastCommand) return;
    await copyWithToast(lastCommand, "Comando copiado. Cole no terminal do seu PC.");
  }

  shellInput.addEventListener("input", updateCommand);
  shellInput.addEventListener("change", updateCommand);
  shellInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && lastCommand) {
      event.preventDefault();
      copyCommand();
    }
  });
  copyBtn.addEventListener("click", copyCommand);
  copyTopBtn.addEventListener("click", copyCommand);

  openBtn.addEventListener("click", async () => {
    if (!details || !lastCommand) return;
    showInlineAlert(alertEl, "");
    setButtonLoading(openBtn, true, "Abrindo…");
    try {
      const response = await api.containers.openHostTerminal(name, { shell: shellInput.value.trim() });
      toast(response.message || "Terminal aberto no PC.", "success");
      showInlineAlert(alertEl, "Terminal aberto. Confira a janela que abriu no seu computador.", "success");
    } catch (error) {
      showInlineAlert(
        alertEl,
        error?.message || "Não foi possível abrir o terminal do PC.",
        "error",
        error?.hint || "Copie o comando e cole no seu terminal."
      );
    } finally {
      setButtonLoading(openBtn, false);
      openBtn.disabled = Boolean(validateShell(shellInput.value));
    }
  });

  async function load() {
    try {
      const data = await api.containers.get(name);
      if (modal.closed) return;
      details = data;
      hostPlatform = data?.host_platform === "windows" ? "windows" : "posix";
      if (openHintEl) {
        openHintEl.innerHTML = hostPlatform === "windows"
          ? "O navegador não abre o terminal do seu computador diretamente. Copie o comando e cole no PowerShell — ou use <strong>Abrir no terminal do PC</strong>, que abre uma janela do PowerShell quando o DockPilot está rodando no próprio Windows."
          : "O navegador não abre o terminal do seu computador diretamente. Copie o comando e cole no terminal — ou use <strong>Abrir no terminal do PC</strong>, que funciona quando o DockPilot está rodando na mesma máquina, com ambiente gráfico e um emulador como gnome-terminal, konsole ou xterm.";
      }
      const inspectState = data?.inspect?.State || {};
      state = String(inspectState.Status || "unknown").toLowerCase();
      const terminal = data.terminal || {};
      shellInput.value = terminal.shell || "/bin/bash";
      renderStateAlert();

      const notes = [];
      const initCommands = terminal.init_commands || [];
      if (initCommands.length) {
        notes.push(
          `<div class="alert alert-info">${icon("zap", 17)}<div class="alert-body"><strong>Comandos de inicialização não são incluídos.</strong> ${initCommands.length} comando(s) configurado(s) rodam apenas no terminal web do DockPilot.</div></div>`
        );
      }
      const envCount = Object.keys(terminal.env || {}).length;
      if (terminal.working_dir || envCount) {
        const bits = [];
        if (terminal.working_dir) bits.push(`o diretório <code>${escapeHtml(terminal.working_dir)}</code>`);
        if (envCount) bits.push(`${envCount} variável(is) de ambiente`);
        notes.push(
          `<div class="alert alert-info">${icon("info", 17)}<div class="alert-body"><strong>Configuração do terminal incluída.</strong> O comando já inclui ${bits.join(" e ")}.</div></div>`
        );
      }
      notesEl.innerHTML = notes.join("");

      loadingEl.classList.add("hidden");
      contentEl.classList.remove("hidden");
      updateCommand();
      setTimeout(() => {
        if (modal.closed) return;
        try {
          shellInput.focus({ preventScroll: true });
          shellInput.select();
        } catch { /* ignore */ }
      }, 80);
    } catch (error) {
      if (modal.closed) return;
      loadingEl.classList.add("hidden");
      showInlineAlert(
        alertEl,
        error?.message || "Não foi possível carregar os dados do container.",
        "error",
        error?.hint || ""
      );
    }
  }

  load();
}
