/* ==========================================================================
   DockPilot — editor de containers (criar / editar)
   ========================================================================== */

import { api } from "../api.js";
import { appState } from "../state.js";
import {
  icon,
  escapeHtml as esc,
  iconBadge,
  toast,
  toastApiError,
  setButtonLoading,
  openModal,
  confirmDialog,
  copyWithToast,
  showInlineAlert,
  errorPanel,
  emptyState,
} from "../ui.js";
import {
  parseArgs,
  splitLines,
  parseCommandsInput,
  clone,
  safeInt,
  hasPythonWhitespace,
} from "../utils.js";
import {
  TABS,
  KV_META,
  emptySpec,
  getPath,
  setPath,
  renderPane,
  repeaterRowHtml,
  kvRowHtml,
  kvHeadHtml,
  REPEATER_EMPTY,
  REPEATER_HEAD,
  EMPTY_PORT,
  EMPTY_VOLUME,
  EMPTY_NETWORK,
  EMPTY_ULIMIT,
  previewTokens,
  previewCommandText,
  previewSummaryHtml,
} from "./editor-templates.js";

const NAME_RE = /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$/;
const MAX_EXTRA_ARGS = 64;
const MAX_EXTRA_ARG_LENGTH = 512;
const EXTRA_ARG_CONTROL_RE = /[\u0000-\u001f\u007f]/;
const charLength = (text) => [...String(text ?? "")].length;

// Espelha ContainerSpec._extra_args (docker_admin/models.py): apenas --add-host.
function extraArgsProblem(tokens) {
  if (!Array.isArray(tokens)) return "Argumentos extras inválidos.";
  if (tokens.length > MAX_EXTRA_ARGS) return "Quantidade de argumentos extras excedida (máximo 64).";
  for (const raw of tokens) {
    const token = String(raw);
    if (charLength(token) > MAX_EXTRA_ARG_LENGTH || EXTRA_ARG_CONTROL_RE.test(token)) {
      return "Argumento extra inválido.";
    }
  }
  let index = 0;
  while (index < tokens.length) {
    const token = String(tokens[index]);
    let value;
    if (token.startsWith("--add-host=")) {
      value = token.slice("--add-host=".length);
      index += 1;
    } else if (token === "--add-host") {
      if (index + 1 >= tokens.length) return "--add-host exige um valor host:ip.";
      value = String(tokens[index + 1]);
      index += 2;
    } else {
      const name = token.split("=")[0];
      return `Argumento extra não permitido: ${name}. Apenas --add-host é aceito (use --add-host host:ip).`;
    }
    if (
      !value
      || charLength(value) > MAX_EXTRA_ARG_LENGTH
      || EXTRA_ARG_CONTROL_RE.test(value)
      || hasPythonWhitespace(value)
      || !value.includes(":")
    ) {
      return `Valor inválido para --add-host: ${value} (use host:ip).`;
    }
  }
  return "";
}

function setArgsFieldError(el, message = "") {
  if (!el) return;
  el.classList.toggle("input-invalid", Boolean(message));
  const feedback = el.parentElement?.querySelector(".field-error");
  if (feedback) feedback.textContent = message;
}

function specSignature(spec) {
  if (!spec || typeof spec !== "object") return JSON.stringify(spec);
  const { start: _start, ...rest } = spec;
  return JSON.stringify(rest);
}

export async function editorPage(ctx) {
  const isEdit = ctx.params.mode === "edit" && Boolean(ctx.params.name);
  const editName = isEdit ? ctx.params.name : "";

  function queryValue(key) {
    if (ctx.query && Object.prototype.hasOwnProperty.call(ctx.query, key)) {
      return String(ctx.query[key] ?? "");
    }
    const qIndex = window.location.hash.indexOf("?");
    if (qIndex < 0) return "";
    try {
      return new URLSearchParams(window.location.hash.slice(qIndex + 1)).get(key) || "";
    } catch {
      return "";
    }
  }

  const cloneSource = isEdit ? "" : queryValue("clone").trim();
  const cloneLabel = cloneSource ? cloneSource.slice(0, 80) : "";

  const pageEl = document.createElement("div");
  pageEl.className = "page";
  ctx.view.replaceChildren(pageEl);

  let destroyed = false;
  let loading = true;
  let saving = false;
  let requestSeq = 0;
  let state = null;
  let editInfo = null;
  let cloneFromProfile = false;
  let images = [];
  let networks = [];
  let volumes = [];
  let activeTab = "basic";
  let kvRows = {};
  let initialSnapshot = "";
  let initialSpecSignature = "";
  let previewTimer = null;
  let bypassLeaveGuard = false;

  /* ---------------------------------------------------------------------- */
  /* Estruturas HTML                                                        */
  /* ---------------------------------------------------------------------- */
  function headerHtml() {
    const creatingFromClone = Boolean(cloneSource);
    return `
      <div class="editor-head">
        <button type="button" class="btn-icon btn-icon-bordered back-btn" id="editor-back" title="Voltar para containers" aria-label="Voltar">${icon("arrow-left", 17)}</button>
        <div class="editor-head-main">
          <div class="eyebrow">${isEdit ? "Editar container" : creatingFromClone ? (cloneFromProfile ? "Usar modelo salvo" : "Duplicar container") : "Criar container"}</div>
          <h1 class="page-title">${isEdit ? `Editar <span class="mono">${esc(editName)}</span>` : creatingFromClone ? `Novo container <span class="badge badge-purple">cópia de ${esc(cloneLabel)}</span>` : "Novo container"}</h1>
          <p class="page-sub">${isEdit
            ? "Ajuste qualquer aspecto do container. Salve sem recriar para guardar a configuração, ou salve e aplique para recriá-lo com rollback automático."
            : creatingFromClone
              ? (cloneFromProfile
                ? "Configuração copiada do perfil salvo. Ajuste o que precisar — especialmente o nome — e crie um novo container independente."
                : "Configuração copiada do container original. Ajuste o que precisar — especialmente o nome — e crie um novo container independente.")
              : "Configure imagem, portas, volumes, redes, recursos, segurança e os comandos de inicialização do terminal em um só lugar."}</p>
          <div class="editor-badges" id="editor-badges"></div>
        </div>
        ${!isEdit ? `<div class="editor-head-actions">
          <button type="button" class="btn btn-secondary" data-action="use-template" id="editor-use-template" title="Começar a partir de um perfil salvo (modelo)">${icon("copy", 15)} <span>Usar modelo salvo</span></button>
        </div>` : ""}
      </div>`;
  }

  function loadingHtml() {
    return `
      ${headerHtml()}
      <div class="card card-pad">
        <div class="editor-loading">
          <div class="loading-block" style="padding:18px 0"><span class="spinner"></span> ${isEdit ? "Carregando configuração do container…" : "Preparando editor…"}</div>
          <div class="skeleton skeleton-line" style="width:52%"></div>
          <div class="skeleton skeleton-line" style="width:100%"></div>
          <div class="skeleton skeleton-line" style="width:88%"></div>
          <div class="skeleton skeleton-line" style="width:70%"></div>
        </div>
      </div>`;
  }

  function tabCount(key) {
    if (key === "ports") return (state.spec.ports || []).length;
    if (key === "volumes") return (state.spec.volumes || []).length;
    if (key === "networks") return (state.spec.networks || []).length;
    if (key === "terminal") return (state.terminal.init_commands || []).length;
    return 0;
  }

  function renderEditor() {
    const networkOptions = [];
    for (const net of networks) {
      if (!net.builtin && net.name && !networkOptions.includes(net.name)) networkOptions.push(net.name);
    }

    const tabsHtml = TABS.map((tab) => {
      const count = tab.count ? tabCount(tab.count) : 0;
      const active = tab.id === activeTab;
      return `<button type="button" class="editor-tab${active ? " active" : ""}" data-tab="${tab.id}" role="tab" aria-selected="${active}">
        ${icon(tab.icon, 14)} <span>${esc(tab.label)}</span>
        ${tab.count ? `<span class="editor-tab-count" data-tab-count="${tab.count}"${count ? "" : " hidden"}>${count}</span>` : ""}
      </button>`;
    }).join("");

    const panesHtml = TABS.map((tab) => `
      <div class="form-tab-body${tab.id === activeTab ? "" : " hidden"}" data-pane="${tab.id}" role="tabpanel">
        ${renderPane(tab.id, state, { isEdit, networkOptions })}
      </div>`).join("");

    const datalists = `
      <datalist id="image-datalist">${images.filter((i) => !i.dangling).map((i) => `<option value="${esc(i.reference)}">${esc(i.size || "")}</option>`).join("")}</datalist>
      <datalist id="networks-datalist">${networks.filter((n) => !n.builtin).map((n) => `<option value="${esc(n.name)}"></option>`).join("")}</datalist>
      <datalist id="volumes-datalist">${volumes.slice(0, 80).map((v) => `<option value="${esc(v.name)}"></option>`).join("")}</datalist>`;

    pageEl.innerHTML = `
      ${headerHtml()}
      <div class="js-editor-alert"></div>
      <div class="editor-layout">
        <div class="editor-main">
          <div class="editor-tabs" role="tablist" aria-label="Seções da configuração">${tabsHtml}</div>
          <form class="card form-card" id="container-form" novalidate autocomplete="off">${panesHtml}</form>
          <div class="editor-footer">
            <div class="editor-footer-info">${icon("info", 15)}<span data-dirty-indicator></span></div>
            <div class="editor-footer-actions">
              <button type="button" class="btn btn-ghost" id="editor-back-inline">Cancelar</button>
              ${isEdit
                ? `<button type="button" class="btn btn-secondary" data-save="save">${icon("save", 15)} Salvar sem recriar</button>
                   <button type="button" class="btn btn-primary" data-save="apply">${icon("rotate-cw", 15)} Salvar e aplicar</button>`
                : `<button type="button" class="btn btn-primary" data-save="create">${icon("plus", 15)} Criar container</button>`}
            </div>
          </div>
        </div>
        <aside class="preview-card card" aria-label="Pré-visualização do comando">
          <div class="preview-head">
            <div class="eyebrow">Pré-visualização</div>
            <button type="button" class="btn btn-ghost btn-sm" data-preview-copy title="Copiar comando docker create">${icon("copy", 14)} Copiar</button>
          </div>
          <pre class="code-preview" id="cmd-preview"></pre>
          <div class="preview-summary" id="preview-summary"></div>
          <div class="preview-note" id="preview-note"></div>
        </aside>
      </div>
      ${datalists}`;

    for (const name of ["ports", "volumes", "networks", "ulimits"]) renderRepeater(name);
    for (const name of Object.keys(KV_META)) renderKv(name);
    renderImagePicks();
    updateTabCounts();
    renderBadges();
    updateDirty();
    renderPreview();
  }

  /* ---------------------------------------------------------------------- */
  /* Repeaters                                                              */
  /* ---------------------------------------------------------------------- */
  function renderRepeater(name) {
    const el = pageEl.querySelector(`[data-rep-container="${name}"]`);
    if (!el) return;
    const items = state.spec[name] || [];
    if (!items.length) {
      el.innerHTML = `<div class="repeater-empty">${esc(REPEATER_EMPTY[name] || "Nenhum item.")}</div>`;
      return;
    }
    el.innerHTML = `<div class="repeater-head cols-${name}">${REPEATER_HEAD[name] || ""}</div>`
      + items.map((item, i) => repeaterRowHtml(name, item, i)).join("");
  }

  function renderKv(name) {
    const meta = KV_META[name];
    if (!meta) return;
    const el = pageEl.querySelector(`[data-kv-container="${name}"]`);
    if (!el) return;
    const rows = kvRows[name] || [];
    if (!rows.length) el.innerHTML = `<div class="repeater-empty">${esc(meta.empty)}</div>`;
    else el.innerHTML = kvHeadHtml(name) + rows.map((row, i) => kvRowHtml(name, row, i)).join("");
    syncKv(name);
  }

  function syncKv(name) {
    const meta = KV_META[name];
    if (!meta) return;
    const out = {};
    for (const row of kvRows[name] || []) {
      const key = String(row.k || "").trim();
      if (!key) continue;
      out[key] = String(row.v ?? "");
    }
    setPath(state, meta.target, out);
  }

  function renderImagePicks() {
    const el = pageEl.querySelector("#image-picks");
    if (!el) return;
    const seen = new Set();
    const refs = [];
    for (const img of images) {
      if (img.dangling || !img.reference || seen.has(img.reference)) continue;
      seen.add(img.reference);
      refs.push(img.reference);
      if (refs.length >= 10) break;
    }
    if (!refs.length) {
      el.innerHTML = `<span class="hint">Nenhuma imagem local encontrada. Informe uma referência para que o Docker tente baixá-la.</span>`;
      return;
    }
    el.innerHTML = `<span class="hint" style="width:100%">Imagens locais:</span>`
      + refs.map((ref) => `<button type="button" class="image-pick" data-pick-image="${esc(ref)}" title="Usar ${esc(ref)}">${icon("layers", 12)} ${esc(ref)}</button>`).join("");
  }

  function renderBadges() {
    const el = pageEl.querySelector("#editor-badges");
    if (!el) return;
    const initCount = (state.terminal.init_commands || []).length;
    if (!isEdit) {
      el.innerHTML = `<span class="badge badge-blue">${icon("plus", 11)} Novo container</span>
        ${cloneFromProfile ? `<span class="badge badge-slate">${icon("copy", 11)} modelo salvo</span>` : ""}
        <span class="badge badge-purple">${icon("zap", 11)} ${initCount} init</span>`;
      return;
    }
    const parts = [iconBadge(editInfo?.state || "unknown")];
    if (editInfo?.has_pending_changes) parts.push(`<span class="badge badge-amber">${icon("alert-triangle", 11)} alterações pendentes</span>`);
    if (editInfo?.managed) parts.push(`<span class="badge badge-blue">gerenciado pelo DockPilot</span>`);
    if (editInfo && !editInfo.stored_spec_used) parts.push(`<span class="badge badge-slate" title="A configuração foi lida diretamente do container inspecionado.">configuração lida do container</span>`);
    parts.push(`<span class="badge badge-purple">${icon("zap", 11)} ${initCount} init</span>`);
    el.innerHTML = parts.join("");
  }

  function updateTabCounts() {
    pageEl.querySelectorAll("[data-tab-count]").forEach((el) => {
      const count = tabCount(el.dataset.tabCount);
      el.textContent = String(count);
      el.classList.toggle("hidden", count === 0);
    });
  }

  /* ---------------------------------------------------------------------- */
  /* Estado / preview                                                       */
  /* ---------------------------------------------------------------------- */
  function isDirty() {
    return Boolean(state) && JSON.stringify(state) !== initialSnapshot;
  }

  function specChanged() {
    return specSignature(state.spec) !== initialSpecSignature;
  }

  function updateDirty() {
    const el = pageEl.querySelector("[data-dirty-indicator]");
    if (!el) return;
    if (isDirty()) el.textContent = "Você tem alterações não salvas.";
    else if (isEdit && editInfo?.has_pending_changes) el.textContent = "Configuração salva, mas com alterações estruturais pendentes de aplicação.";
    else if (isEdit) el.textContent = "Nenhuma alteração não salva — tudo sincronizado.";
    else el.textContent = "Preencha os campos e clique em Criar container.";
  }

  function renderPreview() {
    const pre = pageEl.querySelector("#cmd-preview");
    if (!pre) return;
    const toks = previewTokens(state);
    pre.innerHTML = toks.map((t) => `<span class="tok-${t.cls}">${esc(t.show ?? t.text)}</span>`).join(" ");
    const summary = pageEl.querySelector("#preview-summary");
    if (summary) summary.innerHTML = previewSummaryHtml(state);
    const note = pageEl.querySelector("#preview-note");
    if (note) {
      if (!isEdit) {
        note.innerHTML = `${icon("info", 13)} ${state.spec.start
          ? "O container será criado e <strong>iniciado em seguida</strong> (docker start)."
          : "O container será criado <strong>parado</strong> — inicie quando quiser na página Containers."}`;
      } else {
        note.innerHTML = `${icon("info", 13)} Ao <strong>salvar e aplicar</strong>, o container é recriado com rollback automático em caso de falha, mantendo o estado atual (em execução ou parado).`;
      }
    }
  }

  function schedulePreview() {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(() => {
      if (!destroyed && state) renderPreview();
    }, 60);
  }

  function afterChange() {
    updateDirty();
    updateTabCounts();
    renderBadges();
    schedulePreview();
  }

  function switchTab(tabId) {
    if (!TABS.some((t) => t.id === tabId)) return;
    activeTab = tabId;
    pageEl.querySelectorAll("[data-tab]").forEach((btn) => {
      const active = btn.dataset.tab === tabId;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", String(active));
    });
    pageEl.querySelectorAll("[data-pane]").forEach((pane) => {
      pane.classList.toggle("hidden", pane.dataset.pane !== tabId);
    });
  }

  /* ---------------------------------------------------------------------- */
  /* Manipulação de campos                                                  */
  /* ---------------------------------------------------------------------- */
  function handleField(el) {
    if (el.matches("[data-rep-field]")) {
      const row = el.closest("[data-rep]");
      if (!row) return;
      const rep = row.dataset.rep;
      const idx = Number(row.dataset.index);
      const field = el.dataset.repField;
      const item = state.spec[rep]?.[idx];
      if (!item) return;
      let value;
      if (el.type === "checkbox") value = el.checked;
      else if (field === "soft" || field === "hard") {
        const n = Number.parseInt(el.value, 10);
        value = Number.isFinite(n) ? n : 0;
      } else value = el.value;

      if (rep === "networks" && field === "aliases") {
        item.aliases = value.split(/[,\s]+/).map((s) => s.trim()).filter(Boolean);
      } else {
        item[field] = value;
      }
      if (rep === "volumes" && field === "type") {
        if (value === "tmpfs") {
          item.source = "";
          if (typeof item.tmpfs_options !== "string") item.tmpfs_options = "";
        } else {
          item.tmpfs_options = "";
        }
        renderRepeater("volumes");
      }
      afterChange();
      return;
    }

    if (el.matches("[data-kv-field]")) {
      const row = el.closest("[data-kv-row]");
      if (!row) return;
      const name = row.dataset.kvRow;
      const idx = Number(row.dataset.index);
      if (!kvRows[name]?.[idx]) return;
      kvRows[name][idx][el.dataset.kvField] = el.value;
      syncKv(name);
      afterChange();
      return;
    }

    if (el.matches("[data-bind]")) {
      const path = el.dataset.bind;
      let value;
      if (el.type === "checkbox") {
        value = el.checked;
      } else if (el.dataset.number) {
        const raw = el.value.trim();
        const fallback = el.dataset.empty !== undefined ? Number(el.dataset.empty) : null;
        if (raw === "") value = fallback;
        else {
          let n = Number(raw);
          if (!Number.isFinite(n)) n = fallback;
          else if (el.dataset.number === "int") n = Math.trunc(n);
          value = n;
        }
        if (value === null && el.dataset.empty !== undefined) value = Number(el.dataset.empty);
      } else {
        value = el.value;
      }
      setPath(state, path, value);

      if (el.matches("[data-force-clear]")) {
        const targetPath = el.dataset.forceClear;
        const ta = pageEl.querySelector(`[data-args="${targetPath}"]`);
        if (el.checked) {
          setPath(state, targetPath, []);
          if (ta) {
            ta.value = "";
            ta.disabled = true;
            ta.classList.remove("input-invalid");
            const err = ta.parentElement.querySelector(".field-error");
            if (err) err.textContent = "";
          }
        } else if (ta) {
          ta.disabled = false;
        }
      }
      afterChange();
      return;
    }

    if (el.matches("[data-args]")) {
      const path = el.dataset.args;
      try {
        const tokens = parseArgs(el.value);
        if (path === "spec.entrypoint" && tokens.length && state.spec.clear_entrypoint) {
          state.spec.clear_entrypoint = false;
          const cb = pageEl.querySelector('[data-bind="spec.clear_entrypoint"]');
          if (cb) cb.checked = false;
        }
        const semantic = path === "spec.extra_args" ? extraArgsProblem(tokens) : "";
        setArgsFieldError(el, semantic);
        setPath(state, path, tokens);
      } catch (error) {
        setArgsFieldError(el, error.message);
      }
      afterChange();
      return;
    }

    if (el.matches("[data-list]")) {
      setPath(state, el.dataset.list, splitLines(el.value));
      afterChange();
      return;
    }

    if (el.matches("[data-commands]")) {
      setPath(state, el.dataset.commands, parseCommandsInput(el.value));
      afterChange();
    }
  }

  function addRepeaterRow(name) {
    const arr = state.spec[name];
    if (!Array.isArray(arr)) return;
    if (name === "ports") arr.push(EMPTY_PORT());
    else if (name === "volumes") arr.push(EMPTY_VOLUME());
    else if (name === "networks") arr.push(EMPTY_NETWORK());
    else if (name === "ulimits") arr.push(EMPTY_ULIMIT());
    renderRepeater(name);
    afterChange();
    const rows = pageEl.querySelectorAll(`[data-rep="${name}"]`);
    rows[rows.length - 1]?.querySelector("input, select")?.focus();
  }

  function removeRepeaterRow(name, idx) {
    const arr = state.spec[name];
    if (!Array.isArray(arr) || idx < 0 || idx >= arr.length) return;
    arr.splice(idx, 1);
    renderRepeater(name);
    afterChange();
  }

  function addKvRow(name) {
    if (!kvRows[name]) kvRows[name] = [];
    kvRows[name].push({ k: "", v: "" });
    renderKv(name);
    afterChange();
    const rows = pageEl.querySelectorAll(`[data-kv-row="${name}"]`);
    rows[rows.length - 1]?.querySelector("input")?.focus();
  }

  function removeKvRow(name, idx) {
    if (!kvRows[name] || idx < 0 || idx >= kvRows[name].length) return;
    kvRows[name].splice(idx, 1);
    renderKv(name);
    afterChange();
  }

  /* ---------------------------------------------------------------------- */
  /* Validação e payload                                                    */
  /* ---------------------------------------------------------------------- */
  function syncDomToState() {
    for (const el of pageEl.querySelectorAll("[data-args]")) {
      if (el.disabled) continue;
      let tokens;
      try {
        tokens = parseArgs(el.value);
      } catch (error) {
        el.classList.add("input-invalid");
        el.focus();
        const feedback = el.parentElement.querySelector(".field-error");
        if (feedback) feedback.textContent = error.message;
        throw Object.assign(new Error(`Argumentos inválidos: ${error.message}`), { isValidation: true });
      }
      setPath(state, el.dataset.args, tokens);
    }
    for (const el of pageEl.querySelectorAll("[data-list]")) setPath(state, el.dataset.list, splitLines(el.value));
    for (const el of pageEl.querySelectorAll("[data-commands]")) setPath(state, el.dataset.commands, parseCommandsInput(el.value));
    for (const name of Object.keys(KV_META)) syncKv(name);
  }

  function validateState() {
    const s = state.spec;
    const fail = (message, tab, focus = "") => ({ message, tab, focus });

    if (!s.image || !String(s.image).trim()) return fail("Informe a imagem do container.", "basic", "spec.image");
    if (hasPythonWhitespace(s.image)) return fail("A referência da imagem não pode conter espaços.", "basic", "spec.image");
    if (s.name && !NAME_RE.test(s.name)) {
      return fail("Nome do container inválido. Use letras, números, '_', '.' ou '-', começando por letra ou número.", "basic", "spec.name");
    }
    if (s.auto_remove && s.restart_policy !== "no") {
      return fail("Não é possível combinar 'Remover ao parar (--rm)' com política de reinício.", "basic");
    }
    if (s.clear_entrypoint && (s.entrypoint || []).length) {
      return fail("Escolha entre informar um entrypoint ou limpar o entrypoint da imagem.", "basic", "spec.entrypoint");
    }

    for (let i = 0; i < (s.ports || []).length; i += 1) {
      const p = s.ports[i];
      const cp = String(p.container_port ?? "").trim();
      if (!/^\d+$/.test(cp) || Number(cp) < 1 || Number(cp) > 65535) {
        return fail(`Porta do container inválida na linha ${i + 1} de Portas. Use um número entre 1 e 65535.`, "ports");
      }
      const hp = String(p.host_port ?? "").trim();
      if (hp && (!/^\d+$/.test(hp) || Number(hp) < 1 || Number(hp) > 65535)) {
        return fail(`Porta do host inválida na linha ${i + 1} de Portas. Use um número entre 1 e 65535 ou deixe vazio para uma porta aleatória.`, "ports");
      }
      if (p.host_ip && !hp) {
        return fail(`Na linha ${i + 1} de Portas, informe a porta do host ao definir um IP de origem.`, "ports");
      }
    }

    for (let i = 0; i < (s.volumes || []).length; i += 1) {
      const v = s.volumes[i];
      if (!v.target || !String(v.target).startsWith("/")) {
        return fail(`Destino do volume inválido na linha ${i + 1}. Use um caminho absoluto (ex.: /dados).`, "volumes");
      }
      if (v.type === "bind" && !String(v.source || "").trim()) {
        return fail(`O volume bind na linha ${i + 1} precisa de um caminho de origem no host.`, "volumes");
      }
      if (v.type === "tmpfs") {
        const rawOptions = String(v.tmpfs_options || "").trim();
        if (rawOptions) {
          const tokens = rawOptions.split(",").map((token) => token.trim()).filter(Boolean);
          if (tokens.length > 64) {
            return fail(`Há opções de tmpfs demais na linha ${i + 1} de Volumes.`, "volumes");
          }
          for (const token of tokens) {
            if (token.length > 128 || token.startsWith("-") || !/^[A-Za-z0-9_.%+-]+(?:=[A-Za-z0-9_.%+-]+)?$/.test(token)) {
              return fail(`Opção de tmpfs inválida na linha ${i + 1} de Volumes: "${token.slice(0, 80)}". Use opções separadas por vírgula (ex.: size=64m,noexec).`, "volumes");
            }
          }
        }
      }
    }

    if ((s.networks || []).length && s.network_mode && !["", "default"].includes(s.network_mode)) {
      return fail("Redes adicionais não podem ser combinadas com um modo de rede fixo (host, none, container ou bridge). Deixe o modo de rede vazio ou remova as redes adicionais.", "network");
    }

    if (s.no_healthcheck && s.healthcheck?.enabled) {
      return fail("Não é possível desativar o healthcheck da imagem e configurar um healthcheck personalizado ao mesmo tempo.", "health");
    }
    if (s.healthcheck?.enabled && !String(s.healthcheck.command || "").trim()) {
      return fail("Informe o comando do healthcheck ou desative-o.", "health", "spec.healthcheck.command");
    }

    if (state.terminal.shell && !state.terminal.shell.startsWith("/")) {
      return fail("O shell do terminal deve ser um caminho absoluto (ex.: /bin/bash) ou ficar vazio para detecção automática.", "terminal", "terminal.shell");
    }
    if (state.terminal.working_dir && !state.terminal.working_dir.startsWith("/")) {
      return fail("O diretório inicial do terminal deve ser um caminho absoluto (ex.: /app).", "terminal", "terminal.working_dir");
    }
    const extraProblem = extraArgsProblem(s.extra_args || []);
    if (extraProblem) return fail(extraProblem, "advanced", "spec.extra_args");
    return null;
  }

  function buildPayload() {
    syncDomToState();
    const problem = validateState();
    if (problem) {
      switchTab(problem.tab || "basic");
      throw Object.assign(new Error(problem.message), { isValidation: true, focusPath: problem.focus || "" });
    }
    return { spec: clone(state.spec), terminal: clone(state.terminal) };
  }

  function focusField(path) {
    if (!path) return;
    const el = pageEl.querySelector(`[data-bind="${path}"], [data-args="${path}"]`);
    if (el && !el.disabled) {
      el.focus({ preventScroll: true });
      el.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }

  function focusFieldForError(message) {
    const text = String(message || "").toLowerCase();
    if (text.includes("argumento extra") || text.includes("extra_args") || text.includes("add-host")) switchTab("advanced");
    else if (text.includes("imagem") || text.includes("image")) switchTab("basic");
    else if (text.includes("porta") || text.includes("port")) switchTab("ports");
    else if (text.includes("volume") || text.includes("mount")) switchTab("volumes");
    else if (text.includes("health")) switchTab("health");
    else if (text.includes("terminal") || text.includes("shell") || text.includes("init")) switchTab("terminal");
    else if (text.includes("rede") || text.includes("network") || text.includes("dns")) switchTab("network");
    else if (text.includes("sysctl") || text.includes("cap") || text.includes("security")) switchTab("security");
    else if (text.includes("ulimit") || text.includes("mem") || text.includes("cpu") || text.includes("pids")) switchTab("resources");
    else if (text.includes("label") || text.includes("env")) switchTab("env");
  }

  /* ---------------------------------------------------------------------- */
  /* Ações                                                                  */
  /* ---------------------------------------------------------------------- */
  function confirmRecreate() {
    const wasRunning = Boolean(editInfo?.running);
    return new Promise((resolve) => {
      let confirmed = false;
      const modal = openModal({
        title: "Recriar container",
        subtitle: editName,
        iconName: "alert-triangle",
        iconTone: "danger",
        body: `
          <div class="modal-stack">
            <div class="alert alert-warning">
              ${icon("alert-triangle", 17)}
              <div class="alert-body">
                <strong>O container será recriado com a nova configuração.</strong>
                <div class="mt-8">${wasRunning ? "Ele está em execução e será iniciado novamente após a recriação." : "Ele está parado e permanecerá parado após a recriação."}</div>
              </div>
            </div>
            <div class="confirm-text">Recriação transacional:</div>
            <ul class="confirm-list">
              <li>O container atual é renomeado para backup e o novo é criado com o nome original.</li>
              <li>Se o antigo estava em execução, ele é parado e o novo é iniciado.</li>
              <li>Só depois do sucesso o backup é removido. Em caso de falha, o container original é restaurado automaticamente.</li>
              <li>Dados fora de volumes montados são perdidos. Os comandos de inicialização do terminal são preservados.</li>
            </ul>
          </div>`,
        footer: `
          <button type="button" class="btn btn-ghost" data-modal-close>Cancelar</button>
          <button type="button" class="btn btn-primary" id="recreate-confirm">${icon("rotate-cw", 15)} Recriar e aplicar</button>`,
        onClose: () => resolve(confirmed),
      });
      modal.overlay.querySelector("#recreate-confirm").addEventListener("click", () => {
        confirmed = true;
        modal.close();
      });
    });
  }

  async function save(mode, button) {
    if (saving || loading) return;
    showInlineAlert(pageEl.querySelector(".js-editor-alert"), "");
    saving = true;
    setButtonLoading(button, true, isEdit ? "Salvando…" : "Criando…");
    let restoreButton = true;
    try {
      const payload = buildPayload();

      if (!isEdit) {
        const res = await api.containers.create(payload);
        toast(res.message || "Container criado com sucesso.", "success");
        restoreButton = false;
        bypassLeaveGuard = true;
        await ctx.refreshChrome();
        ctx.navigate("/containers");
        return;
      }

      let apply = false;
      if (mode === "apply") {
        const needsRecreate = Boolean(editInfo?.has_pending_changes) || specChanged();
        if (needsRecreate) {
          setButtonLoading(button, false);
          saving = false;
          const ok = await confirmRecreate();
          if (!ok) return;
          saving = true;
        }
        apply = needsRecreate;
      }

      setButtonLoading(button, true, apply ? "Recriando…" : "Salvando…");
      const res = await api.containers.updateConfig(editName, { ...payload, apply });

      restoreButton = false;
      await ctx.refreshChrome();
      if (apply) {
        toast(res.message || "Configuração aplicada e container recriado.", "success");
        await load();
      } else {
        const pending = Boolean(res.has_pending_changes);
        toast(pending ? "Configuração salva — alterações estruturais pendentes." : "Configuração salva.", "success");
        await load({
          notice: {
            type: pending ? "warning" : "success",
            message: res.message || "Configuração salva.",
          },
        });
      }
    } catch (error) {
      saving = false;
      if (error?.isValidation) {
        if (error.focusPath) focusField(error.focusPath);
        if (error.focusPath === "spec.extra_args") {
          setArgsFieldError(pageEl.querySelector('[data-args="spec.extra_args"]'), error.message);
        }
        showInlineAlert(pageEl.querySelector(".js-editor-alert"), error.message, "warning");
        toast(error.message, "warning");
      } else {
        focusFieldForError(error?.message);
        showInlineAlert(pageEl.querySelector(".js-editor-alert"), error?.message || "Não foi possível salvar.", "error", error?.hint || "");
        toastApiError(error);
      }
      window.scrollTo({ top: 0, behavior: "smooth" });
    } finally {
      saving = false;
      if (restoreButton && button?.isConnected) setButtonLoading(button, false);
    }
  }

  async function confirmDiscard() {
    if (!isDirty()) return true;
    return confirmDialog({
      title: "Descartar alterações?",
      message: "Há alterações não salvas neste formulário. Se sair agora, elas serão perdidas.",
      confirmText: "Sair sem salvar",
      cancelText: "Continuar editando",
      tone: "danger",
      iconName: "alert-triangle",
    });
  }

  async function goBack() {
    if (!(await confirmDiscard())) return;
    bypassLeaveGuard = true;
    ctx.navigate("/containers");
  }

  /* ---------------------------------------------------------------------- */
  /* Carregamento                                                           */
  /* ---------------------------------------------------------------------- */
  function headerErrorHtml(error) {
    const title = isEdit ? `Editar <span class="mono">${esc(editName)}</span>` : "Novo container";
    return `
      <div class="editor-head">
        <a href="#/containers" class="btn-icon btn-icon-bordered back-btn" title="Voltar para containers" aria-label="Voltar">${icon("arrow-left", 17)}</a>
        <div class="editor-head-main">
          <div class="eyebrow">${isEdit ? "Editar container" : "Criar container"}</div>
          <h1 class="page-title">${title}</h1>
        </div>
      </div>
      ${errorPanel(error?.message || "Não foi possível carregar o editor.", error?.hint || "")}
      <div class="inline-flex mt-16">
        <a href="#/containers" class="btn btn-secondary">${icon("arrow-left", 15)} Voltar para containers</a>
        <button type="button" class="btn btn-primary" data-retry-load>${icon("refresh-cw", 15)} Tentar novamente</button>
      </div>`;
  }

  function stateFromEditInfo(info, { cloneAsNew = false, sourceName = "" } = {}) {
    const base = emptySpec();
    const src = info?.spec || {};
    const spec = { ...base, ...src, start: true };
    spec.healthcheck = { ...base.healthcheck, ...(src.healthcheck || {}) };
    for (const key of ["command", "entrypoint", "ports", "volumes", "networks", "dns", "dns_search", "dns_opts", "extra_hosts", "cap_add", "cap_drop", "security_opt", "devices", "group_add", "ulimits", "extra_args"]) {
      spec[key] = Array.isArray(src[key]) ? clone(src[key]) : (Array.isArray(base[key]) ? clone(base[key]) : []);
    }
    for (const key of ["env", "labels", "sysctls", "log_opts"]) {
      spec[key] = src[key] && typeof src[key] === "object" ? { ...src[key] } : {};
    }
    spec.ports = spec.ports.map((p) => ({ host_ip: "", host_port: "", container_port: "", protocol: "tcp", ...p }));
    spec.volumes = spec.volumes.map((v) => ({ type: "volume", source: "", target: "", read_only: false, tmpfs_options: "", ...v }));
    spec.networks = spec.networks.map((n) => ({ name: "", ipv4_address: "", aliases: [], ...n, aliases: Array.isArray(n.aliases) ? [...n.aliases] : [] }));
    spec.ulimits = spec.ulimits.map((u) => ({ name: "nofile", soft: 0, hard: 0, ...u }));
    if (cloneAsNew) {
      const baseName = String(src.name || sourceName || "container").trim() || "container";
      let suggested = `${baseName}-copia`.slice(0, 63);
      suggested = suggested.replace(/[^a-zA-Z0-9_.-]+$/g, "");
      if (!NAME_RE.test(suggested)) suggested = "container-copia";
      spec.name = suggested;
      spec.start = true;
    }
    const term = info?.terminal || {};
    return {
      spec,
      terminal: {
        shell: term.shell || "",
        init_commands: Array.isArray(term.init_commands) ? [...term.init_commands] : [],
        env: term.env && typeof term.env === "object" ? { ...term.env } : {},
        working_dir: term.working_dir || "",
        run_init: term.run_init !== false,
      },
    };
  }

  async function openTemplatePicker() {
    const bodyEl = document.createElement("div");
    bodyEl.className = "template-picker";
    bodyEl.innerHTML = `<div class="loading-block"><span class="spinner"></span> Carregando modelos salvos…</div>`;
    const modal = openModal({
      title: "Usar modelo salvo",
      subtitle: "Comece a partir de um perfil já configurado",
      iconName: "copy",
      size: "modal-lg",
      body: bodyEl,
      footer: `<button type="button" class="btn btn-ghost" data-modal-close>Fechar</button>`,
    });
    let items = [];
    try {
      items = await api.profiles.list();
    } catch (error) {
      if (!modal.closed) {
        bodyEl.innerHTML = `<div class="alert alert-error">${icon("x-circle", 17)}<div class="alert-body"><strong>Não foi possível carregar os modelos salvos.</strong><div>${esc(error?.message || "Tente novamente.")}</div>${error?.hint ? `<div class="hint">${esc(error.hint)}</div>` : ""}</div></div>`;
      }
      return;
    }
    if (modal.closed) return;
    const usable = (Array.isArray(items) ? items : []).filter((item) => item && item.has_spec && item.name);
    if (!usable.length) {
      bodyEl.innerHTML = emptyState({
        iconName: "copy",
        title: "Nenhum modelo salvo ainda",
        text: "Os perfis dos containers são guardados automaticamente pelo DockPilot. Importe um backup ou remova um container mantendo o perfil para reutilizá-lo aqui como modelo.",
      });
      return;
    }
    bodyEl.innerHTML = `
      <p class="hint template-picker-hint">${icon("info", 14)} Escolha um perfil para abrir o editor com a configuração copiada. Nenhum container existente será alterado.</p>
      <div class="template-list">
        ${usable.map((item) => {
          const meta = [item.image || "sem imagem definida"];
          const commands = safeInt(item.terminal_commands, 0);
          if (commands > 0) meta.push(`${commands} comando(s) de terminal`);
          if (item.has_pending_changes) meta.push("alterações pendentes");
          if (item.managed) meta.push("gerenciado pelo DockPilot");
          return `<button type="button" class="template-item" data-use-profile="${esc(item.name)}">
            <span class="stat-icon accent">${icon("box", 17)}</span>
            <span class="template-main">
              <strong class="mono">${esc(item.name)}</strong>
              <small>${esc(meta.join(" · "))}</small>
            </span>
            <span class="btn btn-secondary btn-sm">${icon("copy", 14)} Usar</span>
          </button>`;
        }).join("")}
      </div>`;
    bodyEl.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-use-profile]");
      if (!btn) return;
      const name = btn.dataset.useProfile || "";
      if (!name) return;
      modal.close();
      ctx.navigate(`/containers/new?clone=${encodeURIComponent(name)}`);
    });
  }

  async function load({ notice = null } = {}) {
    const seq = ++requestSeq;
    loading = true;
    clearTimeout(previewTimer);
    pageEl.innerHTML = loadingHtml();

    const cloneWanted = !isEdit && Boolean(cloneSource);
    // O backend usa o container existente; se não houver, aceita um perfil salvo
    // (modelo importado de backup ou mantido após remover o container).
    const [imgRes, netRes, volRes, editRes, cloneRes] = await Promise.allSettled([
      api.images.list(),
      api.networks.list(),
      api.volumes.list(),
      isEdit ? api.containers.editData(editName) : Promise.resolve(null),
      cloneWanted ? api.containers.cloneData(cloneSource) : Promise.resolve(null),
    ]);
    if (destroyed || seq !== requestSeq || !ctx.isCurrent()) return;

    images = imgRes.status === "fulfilled" && Array.isArray(imgRes.value) ? imgRes.value : [];
    networks = netRes.status === "fulfilled" && Array.isArray(netRes.value) ? netRes.value : [];
    volumes = volRes.status === "fulfilled" && Array.isArray(volRes.value) ? volRes.value : [];

    if (isEdit && editRes.status === "rejected") {
      loading = false;
      pageEl.innerHTML = headerErrorHtml(editRes.reason);
      return;
    }

    editInfo = isEdit ? editRes.value : null;
    let loadNotice = notice;

    if (isEdit) {
      state = stateFromEditInfo(editInfo);
    } else {
      const prefillImage = queryValue("image").trim();
      const spec = emptySpec();
      spec.image = prefillImage;
      const s = appState.settings || {};
      if (["no", "always", "unless-stopped", "on-failure"].includes(s.default_restart_policy)) {
        spec.restart_policy = s.default_restart_policy;
      }
      state = {
        spec,
        terminal: {
          shell: s.default_shell || "",
          init_commands: Array.isArray(s.default_terminal_commands) ? [...s.default_terminal_commands] : [],
          env: {},
          working_dir: "",
          run_init: s.default_run_init !== false,
        },
      };
      if (cloneWanted) {
        if (cloneRes.status === "fulfilled" && cloneRes.value) {
          const fromProfile = Boolean(cloneRes.value?.from_profile);
          cloneFromProfile = fromProfile;
          state = stateFromEditInfo(cloneRes.value, { cloneAsNew: true, sourceName: cloneSource });
          loadNotice = {
            type: "info",
            message: fromProfile
              ? `Configuração copiada do perfil salvo "${cloneLabel}". Revise os campos e ajuste o nome antes de criar — nenhum container existente será alterado.`
              : `Configuração copiada de "${cloneLabel}". Revise os campos e ajuste o nome antes de criar — o container original não será alterado.`,
            hint: "Imagem, portas, volumes, redes, variáveis, recursos, segurança e comandos de terminal foram trazidos como ponto de partida.",
          };
        } else {
          loadNotice = {
            type: "warning",
            message: `Não foi possível carregar a configuração de "${cloneLabel}" para duplicar.`,
            hint: cloneRes.reason?.message || "O editor foi aberto com os valores padrão.",
          };
        }
      }
    }

    kvRows = {};
    for (const [name, meta] of Object.entries(KV_META)) {
      const obj = getPath(state, meta.target) || {};
      kvRows[name] = Object.entries(obj).map(([k, v]) => ({ k, v: String(v ?? "") }));
    }

    initialSnapshot = JSON.stringify(state);
    initialSpecSignature = specSignature(state.spec);
    if (!TABS.some((t) => t.id === activeTab)) activeTab = "basic";
    renderEditor();
    loading = false;

    const alertBox = pageEl.querySelector(".js-editor-alert");
    if (loadNotice) {
      showInlineAlert(alertBox, loadNotice.message, loadNotice.type || "info", loadNotice.hint || "");
    } else if (isEdit && editInfo?.has_pending_changes) {
      showInlineAlert(
        alertBox,
        "Este container tem alterações estruturais salvas que ainda não foram aplicadas.",
        "warning",
        "Use \"Salvar e aplicar\" para recriá-lo com a nova configuração. Até lá, ele continua com a configuração anterior."
      );
    }
  }

  /* ---------------------------------------------------------------------- */
  /* Eventos delegados                                                      */
  /* ---------------------------------------------------------------------- */
  pageEl.addEventListener("click", (event) => {
    const tabBtn = event.target.closest("[data-tab]");
    if (tabBtn && pageEl.contains(tabBtn)) {
      switchTab(tabBtn.dataset.tab);
      return;
    }

    const repAdd = event.target.closest("[data-rep-add]");
    if (repAdd && pageEl.contains(repAdd)) {
      addRepeaterRow(repAdd.dataset.repAdd);
      return;
    }
    const repRemove = event.target.closest("[data-rep-remove]");
    if (repRemove && pageEl.contains(repRemove)) {
      removeRepeaterRow(repRemove.dataset.repRemove, Number(repRemove.dataset.index));
      return;
    }
    const kvAdd = event.target.closest("[data-kv-add]");
    if (kvAdd && pageEl.contains(kvAdd)) {
      addKvRow(kvAdd.dataset.kvAdd);
      return;
    }
    const kvRemove = event.target.closest("[data-kv-remove]");
    if (kvRemove && pageEl.contains(kvRemove)) {
      removeKvRow(kvRemove.dataset.kvRemove, Number(kvRemove.dataset.index));
      return;
    }
    const pick = event.target.closest("[data-pick-image]");
    if (pick && pageEl.contains(pick)) {
      const ref = pick.dataset.pickImage;
      state.spec.image = ref;
      const input = pageEl.querySelector('[data-bind="spec.image"]');
      if (input) input.value = ref;
      afterChange();
      return;
    }
    const copyBtn = event.target.closest("[data-preview-copy]");
    if (copyBtn && pageEl.contains(copyBtn)) {
      copyWithToast(previewCommandText(state), "Comando docker create copiado.");
      return;
    }
    const retry = event.target.closest("[data-retry-load]");
    if (retry && pageEl.contains(retry)) {
      load();
      return;
    }
    const templateBtn = event.target.closest('[data-action="use-template"]');
    if (templateBtn && pageEl.contains(templateBtn)) {
      openTemplatePicker();
      return;
    }
    const back = event.target.closest("#editor-back, #editor-back-inline");
    if (back && pageEl.contains(back)) {
      goBack();
      return;
    }
    const saveBtn = event.target.closest("[data-save]");
    if (saveBtn && pageEl.contains(saveBtn)) {
      save(saveBtn.dataset.save, saveBtn);
    }
  });

  pageEl.addEventListener("input", (event) => {
    const el = event.target;
    if (!(el instanceof HTMLElement) || !state) return;
    if (el.matches("select")) return;
    if (el.matches("[data-rep-field], [data-kv-field], [data-bind], [data-args], [data-list], [data-commands]")) {
      handleField(el);
    }
  });

  pageEl.addEventListener("change", (event) => {
    const el = event.target;
    if (!(el instanceof HTMLElement) || !state) return;
    if (el.matches("select[data-rep-field], select[data-bind]")) handleField(el);
  });

  pageEl.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
      event.preventDefault();
      if (!state || saving || loading) return;
      const btn = pageEl.querySelector("[data-save]");
      if (btn) save(btn.dataset.save, btn);
    }
  });

  await load();

  return {
    refresh: async () => {
      if (destroyed || saving || loading || isDirty()) return false;
      await load();
      return true;
    },
    silentRefresh: async () => {
      if (destroyed || saving || loading || isDirty()) return false;
      await load();
      return true;
    },
    beforeLeave: async () => {
      if (destroyed || bypassLeaveGuard) return true;
      if (saving) {
        toast("Aguarde o salvamento terminar antes de sair.", "warning");
        return false;
      }
      return confirmDiscard();
    },
    destroy: () => {
      destroyed = true;
      requestSeq += 1;
      clearTimeout(previewTimer);
    },
  };
}
