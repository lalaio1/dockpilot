/* ==========================================================================
   DockPilot — página Configurações
   ========================================================================== */

import { api } from "../api.js";
import { ACCENTS, ACCENT_IDS, appState, DEFAULT_SETTINGS } from "../state.js";
import {
  icon,
  escapeHtml as esc,
  rawHtml,
  trustedHtml,
  toast,
  toastApiError,
  setButtonLoading,
  showInlineAlert,
  copyWithToast,
  errorPanel,
  openModal,
  confirmDialog,
  hasOpenOverlay,
} from "../ui.js";
import { parseCommandsInput, clone, formatBytes, safeInt, formatDate } from "../utils.js";

const RESTART_OPTIONS = [
  ["no", "no — não reiniciar automaticamente"],
  ["unless-stopped", "unless-stopped — reinicia sempre, exceto se parado manualmente"],
  ["always", "always — reinicia sempre que o Docker ou o container parar"],
  ["on-failure", "on-failure — reinicia somente em caso de falha"],
];

const SHELL_OPTIONS = ["/bin/bash", "/bin/sh", "/bin/zsh", "/bin/ash", "/bin/dash"];

const NUMBER_FIELDS = {
  refresh_interval: { label: "Intervalo de atualização automática", min: 0, max: 300 },
  monitor_interval: { label: "Intervalo de monitoramento", min: 2, max: 30 },
  terminal_font_size: { label: "Tamanho da fonte do terminal", min: 10, max: 24 },
  terminal_scrollback: { label: "Linhas de histórico do terminal", min: 500, max: 100000 },
  audit_max_entries: { label: "Máximo de entradas da auditoria", min: 1, max: 10000 },
};

const MAX_BACKUP_BYTES = 5 * 1024 * 1024;
const DEFAULT_UPDATE_URL = "https://github.com/lalaio1/dockpilot/releases";

function safeUpdateUrl(url) {
  try {
    const parsed = new URL(String(url || ""), window.location.origin);
    if (parsed.protocol === "https:" && (parsed.hostname === "github.com" || parsed.hostname === "www.github.com")) {
      return parsed.href;
    }
  } catch { /* URL inválida — usa fallback */ }
  return DEFAULT_UPDATE_URL;
}

function formatCheckedAt(value) {
  const date = new Date(value || "");
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString("pt-BR", { dateStyle: "short", timeStyle: "short" });
}

function clampInt(value, fallback, min, max) {
  const num = Number(value);
  if (!Number.isFinite(num)) return fallback;
  return Math.min(max, Math.max(min, Math.round(num)));
}

function normalizeSettings(data) {
  const merged = { ...DEFAULT_SETTINGS, ...(data || {}) };
  return {
    default_shell: String(merged.default_shell || ""),
    default_terminal_commands: Array.isArray(merged.default_terminal_commands)
      ? merged.default_terminal_commands.map(String)
      : [],
    default_run_init: merged.default_run_init !== false,
    default_restart_policy: ["no", "always", "unless-stopped", "on-failure"].includes(merged.default_restart_policy)
      ? merged.default_restart_policy
      : "no",
    refresh_interval: clampInt(merged.refresh_interval, DEFAULT_SETTINGS.refresh_interval, 0, 300),
    monitor_interval: clampInt(merged.monitor_interval, DEFAULT_SETTINGS.monitor_interval, 2, 30),
    confirm_destructive: merged.confirm_destructive !== false,
    terminal_font_size: clampInt(merged.terminal_font_size, DEFAULT_SETTINGS.terminal_font_size, 10, 24),
    terminal_scrollback: clampInt(merged.terminal_scrollback, DEFAULT_SETTINGS.terminal_scrollback, 500, 100000),
    accent: ACCENT_IDS.includes(merged.accent) ? merged.accent : "amber",
    audit_enabled: merged.audit_enabled !== false,
    audit_max_entries: clampInt(merged.audit_max_entries, DEFAULT_SETTINGS.audit_max_entries, 1, 10000),
  };
}

function formFromSettings(settings) {
  return {
    ...clone(settings),
    default_terminal_commands: (settings.default_terminal_commands || []).join("\n"),
  };
}

function settingsFromForm(form) {
  return {
    default_shell: String(form.default_shell || "").trim(),
    default_terminal_commands: parseCommandsInput(form.default_terminal_commands || ""),
    default_run_init: Boolean(form.default_run_init),
    default_restart_policy: form.default_restart_policy,
    refresh_interval: Number(form.refresh_interval),
    monitor_interval: Number(form.monitor_interval),
    confirm_destructive: Boolean(form.confirm_destructive),
    terminal_font_size: Number(form.terminal_font_size),
    terminal_scrollback: Number(form.terminal_scrollback),
    accent: ACCENT_IDS.includes(form.accent) ? form.accent : "amber",
    audit_enabled: Boolean(form.audit_enabled),
    audit_max_entries: Number(form.audit_max_entries),
  };
}

function formSignature(form) {
  return JSON.stringify(settingsFromForm(form));
}

export async function settingsPage(ctx) {
  const pageEl = document.createElement("div");
  pageEl.className = "page";
  ctx.view.replaceChildren(pageEl);

  let destroyed = false;
  let loading = true;
  let saving = false;
  let requestSeq = 0;
  let saved = normalizeSettings(appState.settings);
  let baseline = formSignature(formFromSettings(saved));
  let overview = appState.overview || null;
  let loadError = null;
  let audit = { entries: [], total: 0, enabled: true, max_entries: 1000 };
  let auditLoading = false;
  let auditError = null;
  let auditRequestSeq = 0;
  let updateInfo = appState.updateInfo || null;
  let updateLoading = false;
  let updateError = null;
  let updateChecked = Boolean(updateInfo);
  let updateRequestSeq = 0;

  function securityNoteHtml() {
    if (appState.authEnabled) {
      return `${icon("shield", 15)}
        <div><strong>Autenticação ativa.</strong> O acesso à interface exige login, as sessões expiram e são revogadas ao sair. Com <code>--tunnel</code> a autenticação é obrigatória.</div>`;
    }
    return `${icon("alert-triangle", 15)}
      <div><strong>Sem autenticação embutida.</strong> A interface dá controle administrativo sobre o Docker. Mantenha a escuta em <code>127.0.0.1</code> e exponha apenas em redes confiáveis.</div>`;
  }

  pageEl.innerHTML = `
    <div class="page-head">
      <div class="page-head-main">
        <div class="eyebrow">Sistema</div>
        <h1 class="page-title">Configurações</h1>
        <p class="page-sub">Defina padrões para novos containers, personalize o terminal e consulte os detalhes do Docker Engine em execução.</p>
      </div>
      <div class="page-actions">
        <button type="button" class="btn btn-secondary" data-action="refresh">${icon("refresh-cw", 16)} <span>Atualizar</span></button>
      </div>
    </div>
    <div class="js-settings-alert"></div>
    <div class="settings-layout">
      <div class="settings-main" id="settings-main">
        <div class="card card-pad"><div class="loading-block"><span class="spinner"></span> Carregando configurações…</div></div>
      </div>
      <aside class="settings-side">
        <div id="engine-card"></div>
        <div class="card card-pad settings-info-card">
          <div class="settings-info-head">
            <div class="stat-icon blue">${icon("shield", 17)}</div>
            <div>
              <div class="card-title">Segurança e dados</div>
              <div class="card-sub">Como o DockPilot protege e guarda informações</div>
            </div>
          </div>
          <div class="settings-note-list">
            <div class="settings-note" id="security-note">
              ${securityNoteHtml()}
            </div>
            <div class="settings-note">
              ${icon("folder", 15)}
              <div><strong>Dados locais.</strong> Perfis de containers e preferências ficam em <code>data/profiles.json</code> e <code>data/settings.json</code> (ou no diretório definido por <code>DOCKPILOT_DATA_DIR</code>).</div>
            </div>
            <div class="settings-note">
              ${icon("activity", 15)}
              <div><strong>Comandos de terminal.</strong> São executados dentro do container a cada nova sessão de terminal. Use apenas comandos confiáveis e evite imprimir segredos na tela.</div>
            </div>
          </div>
        </div>
        <div class="card card-pad settings-info-card" id="about-card"></div>
      </aside>
    </div>`;

  const mainEl = pageEl.querySelector("#settings-main");
  const alertEl = pageEl.querySelector(".js-settings-alert");
  const engineEl = pageEl.querySelector("#engine-card");
  const aboutEl = pageEl.querySelector("#about-card");

  /* ---------------------------------------------------------------------- */
  /* Cartões laterais                                                       */
  /* ---------------------------------------------------------------------- */
  function infoRows(rows) {
    return rows
      .filter((row) => row && row[1] !== undefined && row[1] !== null && row[1] !== "")
      // Valores são escapados por padrão; HTML confiável só via rawHtml().
      .map(([label, value]) => `<div class="info-row"><span class="label">${esc(label)}</span><span class="value">${trustedHtml(value)}</span></div>`)
      .join("");
  }

  function renderEngine() {
    const connected = Boolean(overview?.connected);
    const info = overview?.info || {};
    const version = overview?.version || {};
    if (!connected) {
      engineEl.innerHTML = `
        <div class="card card-pad">
          <div class="settings-info-head">
            <div class="stat-icon red">${icon("box", 17)}</div>
            <div>
              <div class="card-title">Docker Engine</div>
              <div class="card-sub">Daemon local</div>
            </div>
            <span class="badge badge-red"><span class="dot"></span>offline</span>
          </div>
          <div class="alert alert-error mt-12">
            ${icon("x-circle", 17)}
            <div class="alert-body">
              <strong>Docker indisponível</strong>
              <div class="mt-8">${esc(overview?.error || "Não foi possível consultar o daemon do Docker.")}</div>
              ${overview?.hint ? `<div class="hint mt-8">${esc(overview.hint)}</div>` : ""}
            </div>
          </div>
        </div>`;
      return;
    }

    const memory = Number(info.memory_total || 0);
    const cpus = safeInt(info.cpus, null);
    const cgroup = [info.cgroup_version ? `v${info.cgroup_version}` : "", info.cgroup_driver || ""].filter(Boolean).join(" · ");
    const mainRows = [
      ["Host", info.name || "—"],
      ["Engine", rawHtml(`<span class="mono">${esc(version.server_version || info.server_version || "—")}</span>`)],
      ["API", rawHtml(`<span class="mono">${esc(version.api_version || "—")}</span>`)],
      ["Sistema operacional", info.operating_system || info.os_type || "—"],
      ["Arquitetura", info.architecture || "—"],
      ["Kernel", rawHtml(`<span class="mono" style="font-size:11.5px">${esc(info.kernel_version || "—")}</span>`)],
      ["Recursos", rawHtml(`${esc(cpus !== null && cpus > 0 ? cpus : "?")} CPUs · ${esc(Number.isFinite(memory) && memory > 0 ? formatBytes(memory) : "?")} RAM`)],
      ["Driver de armazenamento", info.driver || "—"],
      ["Runtime padrão", info.default_runtime || "—"],
      ["Cgroups", cgroup || "—"],
      ["Root dir", rawHtml(`<span class="mono" style="font-size:11px">${esc(info.docker_root_dir || "—")}</span>`)],
    ];
    const warnings = Array.isArray(info.warnings) ? info.warnings.filter(Boolean) : [];
    const disk = Array.isArray(overview.disk_usage) ? overview.disk_usage : [];
    const diskRows = disk.map((item) => `
      <div class="usage-row">
        <div class="usage-head">
          <span class="usage-name">${esc(item.type || "—")}</span>
          <span class="usage-size mono">${esc(item.size || "0B")}</span>
        </div>
        <div class="usage-sub">${esc(safeInt(item.total_count, 0))} total · ${esc(safeInt(item.active, 0))} ativo(s) · recuperável ${esc(item.reclaimable || "0B")}</div>
      </div>`).join("");

    engineEl.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div class="settings-info-head" style="padding:0">
            <div class="stat-icon blue">${icon("box", 17)}</div>
            <div>
              <div class="card-title">Docker Engine</div>
              <div class="card-sub">${esc(info.name ? `Daemon em ${info.name}` : "Daemon local")}</div>
            </div>
          </div>
          <span class="badge badge-green"><span class="dot"></span>conectado</span>
        </div>
        <div class="info-list">${infoRows(mainRows)}</div>
        ${diskRows ? `<div class="usage-section"><div class="usage-title">Uso de disco</div>${diskRows}</div>` : ""}
        ${warnings.length ? `<div class="usage-section"><div class="alert alert-warning">${icon("alert-triangle", 17)}<div class="alert-body">${warnings.map((w) => `<div>${esc(w)}</div>`).join("")}</div></div></div>` : ""}
      </div>`;
  }

  function updateStatusHtml() {
    const status = updateInfo;
    if (updateLoading) {
      return `<div class="update-status-line"><span class="spinner"></span><span>Verificando atualizações…</span></div>`;
    }
    if (status?.enabled === false) {
      return `<div class="update-status-line"><span class="update-status-dot"></span><span>Verificação automática desativada.</span></div>`;
    }
    if (status?.update_available && status.latest_version) {
      const latest = String(status.latest_version).trim().replace(/^v/i, "");
      const url = safeUpdateUrl(status.release_url);
      const repo = typeof status.repo === "string" && /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(status.repo) ? status.repo : "";
      return `
        <div class="update-status-line">
          <span class="update-status-dot available"></span>
          <span>Nova versão disponível:</span>
          <span class="update-version-pill">v${esc(latest)}</span>
        </div>
        ${status.release_name ? `<div class="update-hint">${esc(status.release_name)}</div>` : ""}
        <div class="update-links">
          <a class="link" href="${esc(url)}" target="_blank" rel="noopener noreferrer">Ver release no GitHub ${icon("external-link", 12)}</a>
        </div>
        ${status.notes ? `<details class="update-notes"><summary>Notas da versão</summary><div class="update-notes-body">${esc(status.notes)}</div></details>` : ""}
        <div class="update-hint">Atualize com <code class="code-inline">dockpilot update</code>${repo ? ` ou acompanhe <a class="link" href="https://github.com/${esc(repo)}" target="_blank" rel="noopener noreferrer">${esc(repo)}</a>` : ""}.</div>`;
    }
    if (updateError) {
      const message = updateError?.message || "Não foi possível verificar atualizações.";
      return `<div class="update-status-line"><span class="update-status-dot error"></span><span>${esc(message)}</span></div>`;
    }
    if (status?.error && !status.checked) {
      return `<div class="update-status-line"><span class="update-status-dot error"></span><span>${esc(status.error)}</span></div>`;
    }
    if (status?.checked) {
      return `<div class="update-status-line"><span class="update-status-dot"></span><span>Você está usando a versão mais recente.</span></div>`;
    }
    return `<div class="update-status-line"><span class="update-status-dot"></span><span>Ainda não verificado.</span></div>`;
  }

  function renderAbout() {
    const appInfo = overview?.app || {};
    const origin = window.location.origin;
    const version = appInfo.version || updateInfo?.current_version || "—";
    const checkedLabel = updateInfo?.checked_at ? formatCheckedAt(updateInfo.checked_at) : "";
    aboutEl.innerHTML = `
      <div class="settings-info-head">
        <div class="stat-icon purple">${icon("ship", 17)}</div>
        <div>
          <div class="card-title">${esc(appInfo.name || "DockPilot")}</div>
          <div class="card-sub">Administração Docker com terminal integrado</div>
        </div>
      </div>
      <div class="info-list" style="padding:10px 0 0">
        ${infoRows([
          ["Versão", rawHtml(`<span class="mono">${esc(version)}</span>`)],
          ["Endereço local", rawHtml(`<span class="mono" style="font-size:11px">${esc(origin)}</span>`)],
          ["Documentação da API", rawHtml(`<a class="link" href="/api/docs" target="_blank" rel="noopener">/api/docs</a>`)],
          ["Status da API", rawHtml(`<a class="link" href="/api/system/health" target="_blank" rel="noopener">/api/system/health</a>`)],
        ])}
      </div>
      <div class="update-card">
        <div class="update-card-head">
          <div>
            <div class="update-card-title">${icon("download", 14)} Atualizações</div>
            <div class="update-card-sub">${checkedLabel ? `Última verificação: ${esc(checkedLabel)}` : "Consulta à API de releases do GitHub"}</div>
          </div>
          <button type="button" class="btn btn-secondary btn-sm" data-action="check-update"${updateLoading ? " disabled" : ""}>${icon("refresh-cw", 13)} <span>${updateLoading ? "Verificando…" : "Verificar"}</span></button>
        </div>
        <div class="update-card-body">${updateStatusHtml()}</div>
      </div>`;
  }

  async function refreshUpdateInfo({ force = false } = {}) {
    if (destroyed) return null;
    const seq = ++updateRequestSeq;
    updateLoading = true;
    updateError = null;
    updateChecked = true;
    renderAbout();
    try {
      const status = await api.system.update(force);
      if (destroyed || seq !== updateRequestSeq || !ctx.isCurrent()) return null;
      updateInfo = status;
      updateLoading = false;
      renderAbout();
      window.dispatchEvent(new CustomEvent("dockpilot:update", { detail: status }));
      return status;
    } catch (error) {
      if (destroyed || seq !== updateRequestSeq || !ctx.isCurrent()) return null;
      updateLoading = false;
      updateError = error;
      renderAbout();
      return null;
    }
  }

  /* ---------------------------------------------------------------------- */
  /* Formulário                                                             */
  /* ---------------------------------------------------------------------- */
  function fieldHtml({ id, label, hint = "", full = false, control }) {
    return `
      <div class="field${full ? " full" : ""}">
        <label for="${esc(id)}">${trustedHtml(label)}</label>
        ${control}
        ${hint ? `<div class="hint">${trustedHtml(hint)}</div>` : ""}
      </div>`;
  }

  function switchHtml(field, title, desc) {
    const checked = Boolean(saved[field]);
    return `
      <label class="switch">
        <input type="checkbox" data-setting="${field}"${checked ? " checked" : ""}>
        <span class="switch-track"></span>
        <span class="switch-text"><strong>${title}</strong><span>${desc}</span></span>
      </label>`;
  }

  function numberHtml(field, suffix, step = "1") {
    const meta = NUMBER_FIELDS[field];
    const value = saved[field];
    return `
      <div class="input-group">
        <input type="number" class="input" id="set-${field}" data-setting="${field}" min="${meta.min}" max="${meta.max}" step="${step}" value="${esc(value)}" inputmode="numeric">
        <span class="input-suffix">${esc(suffix)}</span>
      </div>`;
  }

  function accentSwatchesHtml(selected) {
    return ACCENTS.map((item) => {
      const active = item.id === selected;
      return `
        <button type="button" class="accent-swatch${active ? " active" : ""}" data-pick-accent="${esc(item.id)}" aria-pressed="${active ? "true" : "false"}" title="${esc(item.label)} — ${esc(item.description)}">
          <span class="accent-dot" data-swatch="${esc(item.id)}" aria-hidden="true"></span>
          <span class="accent-info"><strong>${esc(item.label)}</strong><small>${esc(item.description)}</small></span>
          <span class="accent-check" aria-hidden="true">${icon("check", 13)}</span>
        </button>`;
    }).join("");
  }

  function accentPreviewHtml(accent) {
    const info = ACCENTS.find((item) => item.id === accent) || ACCENTS[0];
    return `
      <div class="accent-preview" data-accent="${esc(info.id)}">
        <div class="accent-preview-head">
          <div class="accent-preview-title">${icon("sparkles", 15)} Pré-visualização</div>
          <span class="badge badge-accent" data-preview-accent-label>${esc(info.label)}</span>
        </div>
        <div class="accent-preview-body">
          <button type="button" class="btn btn-primary btn-sm" tabindex="-1" aria-hidden="true">Botão principal</button>
          <button type="button" class="btn btn-secondary btn-sm" tabindex="-1" aria-hidden="true">Secundário</button>
          <span class="accent-preview-meter" aria-hidden="true"><i></i></span>
          <span class="accent-preview-pill"><span class="dot"></span> Em execução</span>
        </div>
      </div>`;
  }

  function renderForm() {
    const shellValue = esc(saved.default_shell);
    const commandsValue = esc((saved.default_terminal_commands || []).join("\n"));
    const restartOptions = RESTART_OPTIONS
      .map(([value, label]) => `<option value="${value}"${saved.default_restart_policy === value ? " selected" : ""}>${esc(label)}</option>`)
      .join("");

    mainEl.innerHTML = `
      <form class="card form-card" id="settings-form" novalidate autocomplete="off">
        <div class="form-tab-body">
          <section class="form-section">
            <div class="form-section-head">
              <div class="form-section-title">${icon("terminal", 16)} Terminal padrão</div>
              <div class="form-section-desc">Usado como ponto de partida para novos containers e para containers sem configuração própria de terminal.</div>
            </div>
            <div class="form-grid">
              ${fieldHtml({
                id: "set-default_shell",
                label: rawHtml(`Shell padrão <span class="optional">opcional</span>`),
                hint: rawHtml(`Deixe vazio para detectar automaticamente (<code>bash → sh → ash → zsh</code>).`),
                control: `<input type="text" class="input mono" id="set-default_shell" data-setting="default_shell" list="shell-options" value="${shellValue}" placeholder="/bin/bash" spellcheck="false" autocomplete="off">`,
              })}
              <div class="field">
                <label>Shells comuns</label>
                <div class="shell-chips">
                  ${SHELL_OPTIONS.map((s) => `<button type="button" class="image-pick mono" data-pick-shell="${esc(s)}">${esc(s)}</button>`).join("")}
                </div>
                <datalist id="shell-options">${SHELL_OPTIONS.map((s) => `<option value="${esc(s)}"></option>`).join("")}</datalist>
              </div>
              ${fieldHtml({
                id: "set-default_terminal_commands",
                label: rawHtml(`Comandos de inicialização padrão <span class="optional">um por linha</span>`),
                full: true,
                hint: rawHtml(`Executados automaticamente a cada nova sessão de terminal de containers sem comandos próprios. Linhas iniciadas por <code>#</code> são ignoradas.`),
                control: `<textarea class="textarea mono" id="set-default_terminal_commands" data-setting="default_terminal_commands" rows="5" placeholder="export PS1='\\u@\\h:\\w\\$ '&#10;cd /app&#10;alias ll='ls -la'" spellcheck="false" autocomplete="off">${commandsValue}</textarea>`,
              })}
            </div>
            <div class="settings-switches mt-12">
              ${switchHtml("default_run_init", "Executar comandos de init por padrão", "Novos containers começam com a opção de rodar os comandos de terminal a cada sessão ativada.")}
            </div>
          </section>

          <section class="form-section">
            <div class="form-section-head">
              <div class="form-section-title">${icon("box", 16)} Containers</div>
              <div class="form-section-desc">Valores iniciais sugeridos ao criar um novo container no editor.</div>
            </div>
            <div class="form-grid">
              ${fieldHtml({
                id: "set-default_restart_policy",
                label: "Política de reinício padrão",
                hint: "Pode ser alterada individualmente em cada container.",
                control: `<select class="select" id="set-default_restart_policy" data-setting="default_restart_policy">${restartOptions}</select>`,
              })}
            </div>
            <div class="settings-switches mt-12">
              ${switchHtml("confirm_destructive", "Confirmar ações destrutivas", "Exibe diálogos de confirmação para ações destrutivas rápidas (parar/reiniciar em lote, limpar recursos, encerrar processos e remover redes). Remoções com opções próprias continuam exibindo seu modal.")}
            </div>
          </section>

          <section class="form-section">
            <div class="form-section-head">
              <div class="form-section-title">${icon("sparkles", 16)} Aparência</div>
              <div class="form-section-desc">Escolha a cor de destaque da interface. O tema usa preto profundo para máximo contraste e harmonia.</div>
            </div>
            <input type="hidden" data-setting="accent" id="set-accent" value="${esc(saved.accent)}">
            <div class="accent-picker" role="group" aria-label="Cor de destaque">
              ${accentSwatchesHtml(saved.accent)}
            </div>
            ${accentPreviewHtml(saved.accent)}
          </section>

          <section class="form-section">
            <div class="form-section-head">
              <div class="form-section-title">${icon("activity", 16)} Interface e terminal</div>
              <div class="form-section-desc">Ajuste a atualização automática, o monitoramento e a experiência do terminal integrado.</div>
            </div>
            <div class="form-grid">
              ${fieldHtml({
                id: "set-refresh_interval",
                label: "Atualização automática",
                hint: rawHtml("Intervalo em segundos para atualizar as listas. Use <code>0</code> para desativar."),
                control: numberHtml("refresh_interval", "segundos"),
              })}
              ${fieldHtml({
                id: "set-monitor_interval",
                label: "Intervalo do monitoramento",
                hint: rawHtml("Entre <code>2</code> e <code>30</code> segundos entre cada amostra de CPU, memória e rede."),
                control: numberHtml("monitor_interval", "segundos"),
              })}
              ${fieldHtml({
                id: "set-terminal_font_size",
                label: "Fonte do terminal",
                hint: rawHtml("Entre <code>10</code> e <code>24</code> pixels."),
                control: numberHtml("terminal_font_size", "px"),
              })}
              ${fieldHtml({
                id: "set-terminal_scrollback",
                label: "Histórico do terminal",
                hint: rawHtml("Entre <code>500</code> e <code>100000</code> linhas mantidas na rolagem."),
                control: numberHtml("terminal_scrollback", "linhas", "100"),
              })}
            </div>
          </section>

          <section class="form-section">
            <div class="form-section-head">
              <div class="form-section-title">${icon("history", 16)} Auditoria</div>
              <div class="form-section-desc">Registre localmente as ações administrativas em <code>data/audit.jsonl</code>. Senhas, corpos de requisição e parâmetros de consulta não são gravados.</div>
            </div>
            <div class="form-grid">
              ${fieldHtml({
                id: "set-audit_max_entries",
                label: "Retenção máxima",
                hint: rawHtml("Entre <code>1</code> e <code>10000</code> entradas; as mais antigas são descartadas automaticamente."),
                control: numberHtml("audit_max_entries", "entradas", "100"),
              })}
            </div>
            <div class="settings-switches mt-12">
              ${switchHtml("audit_enabled", "Ativar registro de auditoria", "Registra ações administrativas bem-sucedidas ou com erro, sem interromper a operação caso a gravação falhe.")}
            </div>
          </section>
        </div>

        <div class="settings-footer">
          <div class="editor-footer-info">${icon("info", 15)}<span data-settings-dirty></span></div>
          <div class="editor-footer-actions">
            <button type="button" class="btn btn-ghost" id="settings-reset">${icon("rotate-ccw", 15)} Restaurar padrões</button>
            <button type="button" class="btn btn-primary" id="settings-save" disabled>${icon("save", 15)} Salvar configurações</button>
          </div>
        </div>
      </form>
      <section class="card card-pad backup-card" id="backup-card" aria-label="Backup e restauração">
        <div class="section-head section-head-flush">
          <div>
            <h2>${icon("database", 16)} Backup e restauração</h2>
            <p>Exporte suas preferências e perfis de terminal em um único arquivo JSON, ou importe um backup feito anteriormente.</p>
          </div>
          <div class="backup-actions">
            <button type="button" class="btn btn-secondary" data-action="backup-export">${icon("download", 15)} Exportar backup</button>
            <button type="button" class="btn btn-secondary" data-action="backup-import">${icon("upload", 15)} Importar backup</button>
            <input type="file" id="backup-file" accept=".json,application/json" hidden>
          </div>
        </div>
        <div class="backup-meta">
          <div class="backup-meta-item">
            <span class="backup-meta-icon accent">${icon("sliders", 16)}</span>
            <div><strong>Preferências</strong><span>Cor de destaque, intervalos, terminal padrão e confirmações.</span></div>
          </div>
          <div class="backup-meta-item">
            <span class="backup-meta-icon blue">${icon("terminal", 16)}</span>
            <div><strong>Perfis de terminal</strong><span>Shell, comandos de inicialização e variáveis salvos por container.</span></div>
          </div>
          <div class="backup-meta-item">
            <span class="backup-meta-icon green">${icon("shield-check", 16)}</span>
            <div><strong>Sem segredos do Docker</strong><span>O arquivo não inclui containers, imagens nem credenciais do daemon.</span></div>
          </div>
        </div>
      </section>
      <section class="card card-pad audit-card" id="audit-card" aria-label="Registro de auditoria">
        <div class="section-head section-head-flush">
          <div>
            <h2>${icon("history", 16)} Registro de auditoria</h2>
            <p>Últimas ações administrativas registradas localmente. O histórico é limitado pela retenção configurada acima.</p>
          </div>
          <div class="backup-actions">
            <button type="button" class="btn btn-secondary" data-action="audit-refresh">${icon("refresh-cw", 15)} Atualizar</button>
            <button type="button" class="btn btn-danger" data-action="audit-clear">${icon("trash", 15)} Limpar registro</button>
          </div>
        </div>
        <div class="js-audit-alert"></div>
        <div id="audit-list"></div>
      </section>`;
    renderAudit();
  }

  function formatAuditTime(value) {
    if (!value) return "—";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    try {
      return new Intl.DateTimeFormat("pt-BR", {
        dateStyle: "short",
        timeStyle: "medium",
      }).format(date);
    } catch {
      return date.toLocaleString();
    }
  }

  function renderAudit() {
    const listEl = pageEl.querySelector("#audit-list");
    if (!listEl) return;
    const entries = Array.isArray(audit.entries) ? audit.entries : [];
    const summary = `
      <div class="audit-summary">
        <span class="badge ${audit.enabled ? "badge-green" : "badge-neutral"}"><span class="dot"></span>${audit.enabled ? "ativa" : "desativada"}</span>
        <span>${esc(entries.length)} de ${esc(safeInt(audit.total, entries.length))} entradas exibidas</span>
        <span>· retenção de ${esc(safeInt(audit.max_entries, 1000))} entradas</span>
      </div>`;

    if (auditLoading && !entries.length) {
      listEl.innerHTML = `${summary}<div class="audit-empty"><span class="spinner"></span> Carregando registro de auditoria…</div>`;
      return;
    }
    if (auditError) {
      listEl.innerHTML = `${summary}<div class="audit-empty">${esc(auditError?.message || "Não foi possível carregar o registro de auditoria.")}</div>`;
      return;
    }
    if (!entries.length) {
      listEl.innerHTML = `${summary}<div class="audit-empty">Nenhuma ação administrativa registrada ainda.</div>`;
      return;
    }
    const rows = entries.map((entry) => {
      const ok = entry?.outcome === "success";
      const status = safeInt(entry?.status, 0);
      const actor = entry?.actor ? esc(entry.actor) : "—";
      const target = entry?.target ? esc(entry.target) : "—";
      const action = esc(entry?.action || entry?.method || "—");
      const when = esc(formatAuditTime(entry?.timestamp));
      const title = [entry?.method, entry?.path, entry?.remote ? `de ${entry.remote}` : ""].filter(Boolean).join(" ");
      return `<tr title="${esc(title)}">
        <td class="audit-when">${when}</td>
        <td class="audit-actor">${actor}</td>
        <td class="audit-action">${action}</td>
        <td class="audit-target">${target}</td>
        <td><span class="badge ${ok ? "badge-green" : "badge-red"}">${esc(status || (ok ? "ok" : "erro"))}</span></td>
      </tr>`;
    }).join("");
    listEl.innerHTML = `${summary}
      <div class="audit-table-wrap">
        <table class="audit-table">
          <thead><tr><th>Quando</th><th>Ator</th><th>Ação</th><th>Alvo</th><th>Status</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`;
  }

  async function loadAudit({ silent = false } = {}) {
    if (auditLoading && silent) return false;
    const seq = ++auditRequestSeq;
    auditLoading = true;
    auditError = null;
    if (!silent) renderAudit();
    try {
      const response = await api.system.audit(200);
      if (destroyed || seq !== auditRequestSeq || !ctx.isCurrent()) return false;
      audit = {
        entries: Array.isArray(response?.entries) ? response.entries : [],
        total: safeInt(response?.total, 0),
        enabled: response?.enabled !== false,
        max_entries: safeInt(response?.max_entries, 1000),
      };
      auditLoading = false;
      renderAudit();
      return true;
    } catch (error) {
      if (destroyed || seq !== auditRequestSeq || !ctx.isCurrent()) return false;
      auditLoading = false;
      auditError = error;
      renderAudit();
      return false;
    }
  }

  function syncAccentUi(accent) {
    const valid = ACCENT_IDS.includes(accent) ? accent : "amber";
    const formEl = mainEl.querySelector("#settings-form");
    if (!formEl) return;
    const hidden = formEl.querySelector('[data-setting="accent"]');
    if (hidden) hidden.value = valid;
    formEl.querySelectorAll("[data-pick-accent]").forEach((btn) => {
      const on = btn.dataset.pickAccent === valid;
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-pressed", String(on));
    });
    const preview = formEl.querySelector(".accent-preview");
    if (preview) {
      preview.dataset.accent = valid;
      const info = ACCENTS.find((item) => item.id === valid) || ACCENTS[0];
      const label = preview.querySelector("[data-preview-accent-label]");
      if (label) label.textContent = info.label;
    }
  }

  function readForm() {
    const formEl = mainEl.querySelector("#settings-form");
    if (!formEl) return formFromSettings(saved);
    const result = {};
    for (const el of formEl.querySelectorAll("[data-setting]")) {
      const key = el.dataset.setting;
      if (el.type === "checkbox") result[key] = el.checked;
      else if (NUMBER_FIELDS[key]) {
        const raw = el.value.trim();
        result[key] = raw === "" ? NaN : Number(raw);
      } else result[key] = el.value;
    }
    return result;
  }

  function writeForm(settings) {
    const formEl = mainEl.querySelector("#settings-form");
    if (!formEl) return;
    const form = formFromSettings(settings);
    for (const el of formEl.querySelectorAll("[data-setting]")) {
      const key = el.dataset.setting;
      if (el.type === "checkbox") el.checked = Boolean(form[key]);
      else el.value = form[key] ?? "";
      el.classList.remove("input-invalid");
    }
    syncAccentUi(form.accent);
  }

  function updateDirty() {
    if (loading) return;
    const formEl = mainEl.querySelector("#settings-form");
    if (!formEl) return;
    for (const el of formEl.querySelectorAll("input, textarea, select")) el.classList.remove("input-invalid");
    const dirty = formSignature(readForm()) !== baseline;
    const indicator = mainEl.querySelector("[data-settings-dirty]");
    const saveBtn = mainEl.querySelector("#settings-save");
    if (indicator) indicator.textContent = dirty ? "Você tem alterações não salvas." : "Tudo sincronizado com as configurações salvas.";
    if (saveBtn) saveBtn.disabled = saving || !dirty;
    return dirty;
  }

  function validate(form) {
    const shell = String(form.default_shell || "").trim();
    if (shell && !shell.startsWith("/")) {
      return { message: "O shell padrão deve ser um caminho absoluto (ex.: /bin/bash) ou ficar vazio para detecção automática.", field: "default_shell" };
    }
    if (/\s/.test(shell)) {
      return { message: "O shell padrão não pode conter espaços.", field: "default_shell" };
    }
    for (const [key, meta] of Object.entries(NUMBER_FIELDS)) {
      const value = form[key];
      if (!Number.isFinite(value) || !Number.isInteger(value) || value < meta.min || value > meta.max) {
        return { message: `${meta.label}: informe um número inteiro entre ${meta.min} e ${meta.max}.`, field: key };
      }
    }
    return null;
  }

  function markInvalid(field) {
    const el = mainEl.querySelector(`[data-setting="${field}"]`);
    if (!el) return;
    el.classList.add("input-invalid");
    el.focus({ preventScroll: false });
    el.scrollIntoView({ block: "center", behavior: "smooth" });
  }

  /* ---------------------------------------------------------------------- */
  /* Carregamento e persistência                                            */
  /* ---------------------------------------------------------------------- */
  function skeletonForm() {
    mainEl.innerHTML = `<div class="card card-pad"><div class="loading-block"><span class="spinner"></span> Carregando configurações…</div></div>`;
  }

  function loadErrorView(error) {
    mainEl.innerHTML = `
      ${errorPanel(error?.message || "Não foi possível carregar as configurações.", error?.hint || "")}
      <div class="inline-flex mt-16">
        <button type="button" class="btn btn-primary" data-action="refresh">${icon("refresh-cw", 15)} Tentar novamente</button>
      </div>`;
  }

  async function load({ silent = false, deferIfOverlay = false } = {}) {
    const seq = ++requestSeq;
    loading = true;
    if (!silent) skeletonForm();
    try {
      const [settingsRes, overviewRes] = await Promise.allSettled([
        api.system.settings(),
        api.system.overview(),
      ]);
      if (destroyed || seq !== requestSeq || !ctx.isCurrent()) return;
      if (deferIfOverlay && hasOpenOverlay()) {
        loading = false;
        return false;
      }

      if (overviewRes.status === "fulfilled") {
        overview = overviewRes.value;
        appState.overview = overview;
      }
      const noteEl = pageEl.querySelector("#security-note");
      if (noteEl) noteEl.innerHTML = securityNoteHtml();
      renderEngine();
      renderAbout();
      if (!updateChecked && !updateLoading) void refreshUpdateInfo();

      if (settingsRes.status === "rejected") {
        loading = false;
        if (!silent) loadErrorView(settingsRes.reason);
        else showInlineAlert(alertEl, settingsRes.reason?.message || "Falha ao atualizar as configurações.", "warning", settingsRes.reason?.hint || "");
        return;
      }

      const wasDirty = !silent || (mainEl.querySelector("#settings-form") && formSignature(readForm()) !== baseline);
      if (silent && wasDirty) {
        loading = false;
        updateDirty();
        return;
      }

      saved = normalizeSettings(settingsRes.value);
      appState.settings = { ...appState.settings, ...saved };
      ctx.applySettings?.(saved);
      baseline = formSignature(formFromSettings(saved));
      loadError = null;
      loading = false;
      if (mainEl.querySelector("#settings-form") && silent) {
        writeForm(saved);
      } else {
        renderForm();
      }
      updateDirty();
      void loadAudit({ silent });
      return true;
    } catch (error) {
      if (destroyed || seq !== requestSeq || !ctx.isCurrent()) return;
      loading = false;
      if (!silent) loadErrorView(error);
      else showInlineAlert(alertEl, error?.message || "Falha ao atualizar as configurações.", "warning", error?.hint || "");
    }
  }

  async function save(button) {
    if (saving || loading) return;
    showInlineAlert(alertEl, "");
    const form = readForm();
    const problem = validate(form);
    if (problem) {
      showInlineAlert(alertEl, problem.message, "error");
      markInvalid(problem.field);
      return;
    }
    const payload = settingsFromForm(form);
    const previous = { ...appState.settings };
    saving = true;
    updateDirty();
    setButtonLoading(button, true, "Salvando…");
    try {
      const response = await api.system.saveSettings(payload);
      if (destroyed) return;
      saved = normalizeSettings(response);
      appState.settings = { ...appState.settings, ...saved };
      ctx.applySettings?.(saved);
      baseline = formSignature(formFromSettings(saved));
      writeForm(saved);
      saving = false;
      updateDirty();
      showInlineAlert(alertEl, "");
      toast("Configurações salvas com sucesso.", "success", { duration: 2600 });
      await loadAudit({ silent: true });
    } catch (error) {
      if (destroyed) return;
      appState.settings = previous;
      saving = false;
      updateDirty();
      showInlineAlert(alertEl, error?.message || "Não foi possível salvar as configurações.", "error", error?.hint || "");
      toastApiError(error);
    } finally {
      saving = false;
      if (button?.isConnected) setButtonLoading(button, false);
      if (!destroyed) updateDirty();
    }
  }

  /* ---------------------------------------------------------------------- */
  /* Backup e restauração                                                   */
  /* ---------------------------------------------------------------------- */
  function openRestoreModal(parsed, filename) {
    const profiles = parsed.profiles && typeof parsed.profiles === "object" && !Array.isArray(parsed.profiles)
      ? parsed.profiles
      : {};
    const settingsObj = parsed.settings && typeof parsed.settings === "object" && !Array.isArray(parsed.settings)
      ? parsed.settings
      : null;
    const profileNames = Object.keys(profiles);
    if (!settingsObj && !profileNames.length) {
      showInlineAlert(alertEl, "Este backup não contém configurações nem perfis para importar.", "warning");
      return;
    }
    const accentInfo = ACCENTS.find((item) => item.id === settingsObj?.accent);
    const settingsBits = settingsObj
      ? [
          accentInfo ? `cor ${accentInfo.label}` : "",
          Number.isFinite(Number(settingsObj.refresh_interval)) ? `atualização ${Number(settingsObj.refresh_interval)}s` : "",
          Number.isFinite(Number(settingsObj.monitor_interval)) ? `monitoramento ${Number(settingsObj.monitor_interval)}s` : "",
        ].filter(Boolean)
      : [];
    const exportedAt = parsed.exported_at ? formatDate(parsed.exported_at) : "data desconhecida";
    const appLabel = typeof parsed.app === "string" && parsed.app ? parsed.app : "DockPilot";
    const versionLabel = typeof parsed.version === "string" && parsed.version ? ` v${parsed.version}` : "";

    const bodyEl = document.createElement("div");
    bodyEl.className = "restore-summary";
    bodyEl.innerHTML = `
      <div class="restore-file">
        <div class="stat-icon accent">${icon("file-text", 18)}</div>
        <div>
          <strong>${esc(filename)}</strong>
          <span>${esc(appLabel)}${esc(versionLabel)} · exportado em ${esc(exportedAt)}</span>
        </div>
      </div>
      <div class="restore-grid">
        <div class="restore-box">
          <div class="restore-box-title">${icon("terminal", 14)} Perfis de terminal</div>
          <div class="restore-box-value">${profileNames.length}</div>
          ${profileNames.length
            ? `<div class="restore-chips">${profileNames.slice(0, 8).map((n) => `<span class="badge badge-neutral mono">${esc(n)}</span>`).join("")}${profileNames.length > 8 ? `<span class="hint">+${profileNames.length - 8}</span>` : ""}</div>`
            : `<div class="hint">Nenhum perfil neste backup.</div>`}
        </div>
        <div class="restore-box">
          <div class="restore-box-title">${icon("sliders", 14)} Preferências</div>
          <div class="restore-box-value">${settingsObj ? "Incluídas" : "Ausentes"}</div>
          <div class="hint">${settingsObj ? esc(settingsBits.join(" · ") || "Configurações padrão do DockPilot.") : "As preferências atuais serão mantidas."}</div>
        </div>
      </div>
      <fieldset class="restore-mode">
        <legend>Como importar os perfis</legend>
        <label class="restore-mode-option">
          <input type="radio" name="restore-mode" value="merge" checked>
          <span><strong>Mesclar (recomendado)</strong><small>Adiciona e atualiza os perfis do backup, mantendo os que já existem com outros nomes.</small></span>
        </label>
        <label class="restore-mode-option danger">
          <input type="radio" name="restore-mode" value="replace">
          <span><strong>Substituir tudo</strong><small>Apaga todos os perfis atuais antes de importar. Não pode ser desfeito.</small></span>
        </label>
      </fieldset>
      <div id="backup-modal-alert"></div>`;

    const modal = openModal({
      title: "Importar backup",
      subtitle: "Revise o conteúdo antes de aplicar",
      iconName: "upload",
      body: bodyEl,
      footer: `
        <button type="button" class="btn btn-ghost" data-modal-close>Cancelar</button>
        <button type="button" class="btn btn-primary" id="backup-confirm">${icon("upload", 15)} Importar backup</button>
      `,
    });
    const confirmBtn = modal.el.querySelector("#backup-confirm");
    const modalAlert = modal.el.querySelector("#backup-modal-alert");
    confirmBtn.addEventListener("click", async () => {
      const mode = modal.el.querySelector('input[name="restore-mode"]:checked')?.value === "replace" ? "replace" : "merge";
      setButtonLoading(confirmBtn, true, "Importando…");
      modal.el.querySelectorAll("[data-modal-close]").forEach((btn) => { btn.disabled = true; });
      modal.setDismissible(false);
      try {
        const res = await api.system.restore({ settings: settingsObj, profiles, mode });
        modal.close();
        if (destroyed) return;
        toast(res.message || "Backup importado com sucesso.", "success", { duration: 3200 });
        await ctx.refreshChrome();
        if (res.settings_restored) {
          showInlineAlert(alertEl, "Configurações restauradas do backup e aplicadas.", "success");
          await load();
        } else {
          showInlineAlert(alertEl, "Perfis importados do backup.", "success");
        }
      } catch (error) {
        modal.setDismissible(true);
        modal.el.querySelectorAll("[data-modal-close]").forEach((btn) => { btn.disabled = false; });
        if (confirmBtn.isConnected) setButtonLoading(confirmBtn, false);
        if (modalAlert) showInlineAlert(modalAlert, error?.message || "Não foi possível importar o backup.", "error", error?.hint || "");
      }
    });
  }

  async function handleBackupFile(file) {
    if (!file) return;
    showInlineAlert(alertEl, "");
    if (file.size > MAX_BACKUP_BYTES) {
      showInlineAlert(alertEl, "O arquivo de backup é muito grande (máximo 5 MB).", "error");
      return;
    }
    let parsed;
    try {
      const text = await file.text();
      parsed = JSON.parse(text);
    } catch {
      showInlineAlert(alertEl, "Não foi possível ler o backup. Verifique se o arquivo é um JSON válido exportado pelo DockPilot.", "error");
      return;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      showInlineAlert(alertEl, "Arquivo de backup inválido: estrutura inesperada.", "error");
      return;
    }
    openRestoreModal(parsed, file.name || "backup.json");
  }

  /* ---------------------------------------------------------------------- */
  /* Eventos                                                                */
  /* ---------------------------------------------------------------------- */
  pageEl.addEventListener("input", (event) => {
    const el = event.target;
    if (!(el instanceof HTMLElement) || !el.matches("[data-setting]")) return;
    el.classList.remove("input-invalid");
    updateDirty();
  });

  pageEl.addEventListener("change", async (event) => {
    const el = event.target;
    if (el instanceof HTMLInputElement && el.id === "backup-file") {
      const file = el.files?.[0] || null;
      el.value = "";
      if (file) await handleBackupFile(file);
      return;
    }
    if (!(el instanceof HTMLElement) || !el.matches("[data-setting]")) return;
    el.classList.remove("input-invalid");
    updateDirty();
  });

  pageEl.addEventListener("click", async (event) => {
    const accentBtn = event.target.closest("[data-pick-accent]");
    if (accentBtn && pageEl.contains(accentBtn)) {
      const accent = accentBtn.dataset.pickAccent;
      if (ACCENT_IDS.includes(accent)) {
        syncAccentUi(accent);
        updateDirty();
      }
      return;
    }

    const pick = event.target.closest("[data-pick-shell]");
    if (pick && pageEl.contains(pick)) {
      const input = mainEl.querySelector('[data-setting="default_shell"]');
      if (input) {
        input.value = pick.dataset.pickShell;
        input.classList.remove("input-invalid");
        updateDirty();
        input.focus();
      }
      return;
    }

    const actionEl = event.target.closest("[data-action]");
    if (actionEl && pageEl.contains(actionEl)) {
      if (actionEl.dataset.action === "refresh") {
        if (actionEl.classList.contains("btn-primary")) {
          await load();
        } else {
          setButtonLoading(actionEl, true, "Atualizando…");
          try {
            showInlineAlert(alertEl, "");
            await ctx.refreshChrome();
            await load();
          } finally {
            setButtonLoading(actionEl, false);
          }
        }
      } else if (actionEl.dataset.action === "check-update") {
        setButtonLoading(actionEl, true, "Verificando…");
        try {
          const status = await refreshUpdateInfo({ force: true });
          if (status?.enabled === false) {
            toast("Verificação de atualizações desativada.", "info");
          } else if (status?.update_available && status.latest_version) {
            toast(`Nova versão v${String(status.latest_version).replace(/^v/i, "")} disponível.`, "success");
          } else if (status?.error && !status.checked) {
            toast(status.error, "warning");
          } else if (status?.checked) {
            toast("DockPilot está na versão mais recente.", "success");
          }
        } finally {
          if (actionEl.isConnected) setButtonLoading(actionEl, false);
        }
      } else if (actionEl.dataset.action === "backup-export") {
        setButtonLoading(actionEl, true, "Exportando…");
        try {
          const filename = await api.system.downloadBackup();
          toast(`Backup exportado: ${filename}`, "success");
        } catch (error) {
          toastApiError(error);
          showInlineAlert(alertEl, error?.message || "Não foi possível exportar o backup.", "error", error?.hint || "");
        } finally {
          if (actionEl.isConnected) setButtonLoading(actionEl, false);
        }
      } else if (actionEl.dataset.action === "backup-import") {
        const fileInput = mainEl.querySelector("#backup-file");
        if (fileInput) {
          fileInput.value = "";
          fileInput.click();
        }
      } else if (actionEl.dataset.action === "audit-refresh") {
        setButtonLoading(actionEl, true, "Atualizando…");
        try {
          await loadAudit();
        } finally {
          if (actionEl.isConnected) setButtonLoading(actionEl, false);
        }
      } else if (actionEl.dataset.action === "audit-clear") {
        if (saved.confirm_destructive !== false) {
          const confirmed = await confirmDialog({
            title: "Limpar registro de auditoria",
            message: "Todas as entradas do registro de auditoria local serão apagadas. Esta ação não pode ser desfeita.",
            confirmText: "Limpar registro",
            tone: "danger",
            iconName: "trash",
          });
          if (!confirmed) return;
        }
        setButtonLoading(actionEl, true, "Limpando…");
        try {
          const res = await api.system.clearAudit();
          toast(res?.message || "Registro de auditoria limpo.", "success");
          showInlineAlert(alertEl, "");
          await loadAudit();
        } catch (error) {
          toastApiError(error);
          showInlineAlert(alertEl, error?.message || "Não foi possível limpar o registro de auditoria.", "error", error?.hint || "");
        } finally {
          if (actionEl.isConnected) setButtonLoading(actionEl, false);
        }
      }
      return;
    }

    const saveBtn = event.target.closest("#settings-save");
    if (saveBtn && mainEl.contains(saveBtn)) {
      save(saveBtn);
      return;
    }

    const resetBtn = event.target.closest("#settings-reset");
    if (resetBtn && mainEl.contains(resetBtn)) {
      writeForm(normalizeSettings(DEFAULT_SETTINGS));
      updateDirty();
      showInlineAlert(alertEl, "Padrões restaurados no formulário. Clique em \"Salvar configurações\" para aplicá-los.", "info");
      return;
    }

    const copyEl = event.target.closest("[data-copy]");
    if (copyEl && pageEl.contains(copyEl)) {
      copyWithToast(copyEl.dataset.copy, "Copiado.");
    }
  });

  pageEl.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
      event.preventDefault();
      const saveBtn = mainEl.querySelector("#settings-save");
      if (saveBtn && !saveBtn.disabled) save(saveBtn);
    }
  });

  await load();

  return {
    silentRefresh: async () => {
      if (loading || saving || destroyed) return;
      if (hasOpenOverlay()) return false;
      return await load({ silent: true, deferIfOverlay: true });
    },
    refresh: async () => {
      if (saving) return;
      await load({ silent: true });
    },
    destroy: () => {
      destroyed = true;
      requestSeq += 1;
      auditRequestSeq += 1;
      updateRequestSeq += 1;
    },
  };
}
