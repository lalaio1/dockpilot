/* ==========================================================================
   DockPilot — página Volumes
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
  confirmDialog,
  emptyState,
  errorPanel,
  showInlineAlert,
  hasOpenOverlay,
} from "../ui.js";
import { shouldConfirmDestructive } from "../state.js";
import { formatDate, pluralize } from "../utils.js";
import { openInspectModal } from "../components/inspect-modal.js";

export async function volumesPage(ctx) {
  const pageEl = document.createElement("div");
  pageEl.className = "page";
  ctx.view.replaceChildren(pageEl);

  let destroyed = false;
  let loading = false;
  let requestSeq = 0;
  let query = "";
  let volumes = [];
  let loadFailed = false;
  let loadError = null;

  pageEl.innerHTML = `
    <div class="page-head">
      <div class="page-head-main">
        <div class="eyebrow">Infraestrutura</div>
        <h1 class="page-title">Volumes</h1>
        <p class="page-sub">Volumes nomeados persistem dados independentemente do ciclo de vida dos containers. Crie, organize e remova volumes com segurança.</p>
      </div>
      <div class="page-actions">
        <button type="button" class="btn btn-secondary" data-action="refresh">${icon("refresh-cw", 16)} <span>Atualizar</span></button>
        <button type="button" class="btn btn-secondary" data-action="prune" title="Remover volumes que não estão em uso por nenhum container">${icon("eraser", 16)} <span>Limpar sem uso</span></button>
        <button type="button" class="btn btn-primary" data-action="create">${icon("plus", 16)} Novo volume</button>
      </div>
    </div>
    <div class="toolbar">
      <label class="search-box">
        ${icon("search", 16)}
        <input type="search" id="volumes-search" placeholder="Buscar por nome, driver ou label…" autocomplete="off" spellcheck="false" aria-label="Buscar volumes">
        <button type="button" class="search-clear hidden" id="volumes-search-clear" aria-label="Limpar busca">${icon("x", 14)}</button>
      </label>
      <span class="toolbar-spacer"></span>
    </div>
    <div class="js-volumes-alert"></div>
    <div id="volumes-stats"></div>
    <div id="volumes-content">
      <div class="loading-block"><span class="spinner"></span> Carregando volumes…</div>
    </div>
  `;

  const $ = (sel) => pageEl.querySelector(sel);
  const searchInput = $("#volumes-search");
  const clearBtn = $("#volumes-search-clear");
  const statsEl = $("#volumes-stats");
  const contentEl = $("#volumes-content");
  const alertEl = pageEl.querySelector(".js-volumes-alert");

  function labelsCount(vol) {
    return Object.keys(vol.labels || {}).length;
  }

  function visibleVolumes() {
    const q = query.trim().toLowerCase();
    if (!q) return volumes;
    return volumes.filter((v) => {
      const labels = Object.entries(v.labels || {}).map(([k, val]) => `${k}=${val}`).join(" ");
      return [v.name, v.driver, v.scope, v.mountpoint, labels].filter(Boolean).join(" ").toLowerCase().includes(q);
    });
  }

  function renderStats() {
    const drivers = [...new Set(volumes.map((v) => v.driver || "local"))];
    const withLabels = volumes.filter((v) => labelsCount(v) > 0).length;
    statsEl.innerHTML = `
      <div class="stat-strip">
        <div class="mini-stat">
          <div class="stat-icon blue">${icon("hard-drive", 17)}</div>
          <div><strong>${volumes.length}</strong><span>volume(s) no total</span></div>
        </div>
        <div class="mini-stat">
          <div class="stat-icon purple">${icon("layers", 17)}</div>
          <div><strong>${esc(drivers.join(", ") || "—")}</strong><span>driver(s) em uso</span></div>
        </div>
        <div class="mini-stat">
          <div class="stat-icon amber">${icon("tag", 17)}</div>
          <div><strong>${withLabels}</strong><span>com labels</span></div>
        </div>
      </div>`;
  }

  function renderTable() {
    if (loadFailed) {
      contentEl.innerHTML = errorPanel(loadError?.message || "Falha ao listar os volumes.", loadError?.hint || "Verifique se o Docker está em execução.");
      return;
    }
    if (!volumes.length) {
      contentEl.innerHTML = `
        <div class="card table-card">
          ${emptyState({
            iconName: "hard-drive",
            title: "Nenhum volume encontrado",
            text: "Crie um volume nomeado para persistir dados de bancos, configurações e uploads entre recriações de container.",
            actionHtml: rawHtml(`<button type="button" class="btn btn-primary" data-action="create">${icon("plus", 16)} Criar volume</button>`),
          })}
        </div>`;
      return;
    }
    const rows = visibleVolumes();
    const body = rows.length
      ? `<div class="table-scroll-hint">${icon("arrow-right", 14)} <span>Deslize para o lado para ver mais colunas e ações</span></div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>Volume</th>
                <th>Driver</th>
                <th>Escopo</th>
                <th>Criado em</th>
                <th>Labels</th>
                <th class="th-actions">Ações</th>
              </tr>
            </thead>
            <tbody>${rows.map(volumeRowHtml).join("")}</tbody>
          </table>
        </div>`
      : emptyState({
          iconName: "search",
          title: "Nada corresponde à sua busca",
          text: "Tente outro termo, como o nome do volume ou uma label.",
          actionHtml: rawHtml(`<button type="button" class="btn btn-secondary" data-action="clear-search">${icon("x", 14)} Limpar busca</button>`),
        });
    contentEl.innerHTML = `
      <div class="card table-card">
        ${body}
        <div class="table-footer">
          <span>${rows.length === volumes.length ? pluralize(volumes.length, "volume", "volumes") : `${rows.length} de ${volumes.length} volumes`}</span>
          <span>Volumes persistem dados mesmo após remover o container</span>
        </div>
      </div>`;
  }

  function volumeRowHtml(vol) {
    const name = esc(vol.name);
    const labels = Object.entries(vol.labels || {});
    return `
      <tr data-name="${name}">
        <td>
          <div class="cell-main">
            <div class="avatar avatar-image">${icon("hard-drive", 17)}</div>
            <div style="min-width:0">
              <div class="cell-title mono" style="font-size:12.8px">${name}</div>
              <div class="cell-sub"><span class="mono truncate" style="max-width:280px" title="${esc(vol.mountpoint)}">${esc(vol.mountpoint || "—")}</span></div>
            </div>
          </div>
        </td>
        <td><span class="badge badge-slate">${esc(vol.driver || "local")}</span></td>
        <td><span class="dim">${esc(vol.scope || "local")}</span></td>
        <td class="nowrap"><span class="dim">${esc(vol.created_at ? formatDate(vol.created_at) : "—")}</span></td>
        <td>
          ${labels.length
            ? `<div class="cell-stack">${labels.slice(0, 2).map(([k, v]) => `<span class="tag-chip" title="${esc(k)}=${esc(v)}">${esc(k)}=${esc(v)}</span>`).join("")}${labels.length > 2 ? `<span class="hint">+${labels.length - 2} label(s)</span>` : ""}</div>`
            : `<span class="dim">—</span>`}
        </td>
        <td class="col-actions">
          <div class="actions-inline">
            <button type="button" class="btn-icon btn-icon-sm" data-action="inspect" data-name="${name}" title="Inspecionar volume (JSON)">${icon("braces", 15)}</button>
            <button type="button" class="btn-icon btn-icon-sm danger" data-action="remove" data-name="${name}" title="Remover volume">${icon("trash", 15)}</button>
          </div>
        </td>
      </tr>`;
  }

  async function loadData(silent = false, { deferIfOverlay = false } = {}) {
    const seq = ++requestSeq;
    if (!silent) {
      loadFailed = false;
      contentEl.innerHTML = `<div class="loading-block"><span class="spinner"></span> Carregando volumes…</div>`;
    }
    try {
      const data = await api.volumes.list();
      if (destroyed || seq !== requestSeq || !ctx.isCurrent()) return;
      if (deferIfOverlay && hasOpenOverlay()) return false;
      volumes = Array.isArray(data) ? data : [];
      loadFailed = false;
      renderStats();
      renderTable();
      return true;
    } catch (error) {
      if (destroyed || seq !== requestSeq || !ctx.isCurrent()) return;
      if (deferIfOverlay && hasOpenOverlay()) return false;
      if (silent && volumes.length) {
        showInlineAlert(alertEl, error?.message || "Falha ao atualizar os volumes.", "warning", error?.hint || "");
        return;
      }
      loadFailed = true;
      loadError = error;
      statsEl.innerHTML = "";
      renderTable();
    }
  }

  async function afterMutation() {
    showInlineAlert(alertEl, "");
    await ctx.refreshChrome();
    await loadData(true);
  }

  async function inspectVolume(vol) {
    try {
      const data = await api.volumes.inspect(vol.name);
      openInspectModal({
        title: `Volume ${vol.name}`,
        subtitle: `${vol.driver || "local"} · ${vol.scope || "local"}`,
        data,
        iconName: "hard-drive",
        note: "Resposta de docker volume inspect. Labels com nomes sensíveis são mascaradas.",
      });
    } catch (error) {
      toastApiError(error);
      showInlineAlert(alertEl, error?.message || "Não foi possível inspecionar o volume.", "error", error?.hint || "");
    }
  }

  async function pruneVolumes(button) {
    if (shouldConfirmDestructive()) {
      const ok = await confirmDialog({
        title: "Limpar volumes sem uso",
        subtitle: "docker volume prune",
        iconName: "eraser",
        tone: "danger",
        confirmText: "Remover volumes sem uso",
        messageHtml: "Remove <strong>permanentemente</strong> todos os volumes que não estão montados em nenhum container.<br><br>Volumes podem conter bancos de dados, uploads e configurações antigas. <strong>Esses dados não podem ser recuperados depois.</strong> Se tiver dúvida, verifique os volumes na lista antes.",
      });
      if (!ok) return;
    }
    setButtonLoading(button, true);
    try {
      const res = await api.volumes.prune();
      toast(res.message || "Volumes sem uso removidos.", "success");
      await afterMutation();
    } catch (error) {
      toastApiError(error);
      showInlineAlert(alertEl, error?.message || "Não foi possível limpar os volumes.", "error", error?.hint || "");
    } finally {
      if (button?.isConnected) setButtonLoading(button, false);
    }
  }

  function openCreateModal() {
    const modal = openModal({
      title: "Novo volume",
      subtitle: "docker volume create",
      iconName: "hard-drive",
      body: `
        <div class="modal-stack">
          <div class="js-vol-alert"></div>
          <div class="form-grid">
            <div class="field">
              <label for="vol-name">Nome do volume <span class="optional">opcional</span></label>
              <input id="vol-name" class="input mono" placeholder="ex.: dados-postgres" autocomplete="off" spellcheck="false">
              <div class="hint">Letras, números, <code>_</code>, <code>.</code> e <code>-</code>. Se vazio, o Docker gera um nome aleatório.</div>
            </div>
            <div class="field">
              <label for="vol-driver">Driver</label>
              <input id="vol-driver" class="input mono" value="local" list="vol-driver-list" autocomplete="off" spellcheck="false">
              <datalist id="vol-driver-list"><option value="local"></option></datalist>
              <div class="hint">Normalmente <code>local</code>; use plugins instalados quando necessário.</div>
            </div>
            <div class="field full">
              <label for="vol-labels">Labels <span class="optional">CHAVE=VALOR por linha</span></label>
              <textarea id="vol-labels" class="textarea mono" rows="3" placeholder="projeto=meu-app&#10;ambiente=produção" spellcheck="false" autocomplete="off"></textarea>
            </div>
          </div>
        </div>`,
      footer: `<button type="button" class="btn btn-ghost" data-modal-close>Cancelar</button>
        <button type="button" class="btn btn-primary" id="vol-submit">${icon("plus", 15)} Criar volume</button>`,
    });
    const $m = (sel) => modal.body.querySelector(sel);
    const alertBox = $m(".js-vol-alert");
    const submit = modal.foot.querySelector("#vol-submit");
    setTimeout(() => $m("#vol-name").focus(), 100);
    let running = false;

    async function run() {
      if (running) return;
      const labels = {};
      for (const line of $m("#vol-labels").value.split(/\r?\n/)) {
        const text = line.trim();
        if (!text) continue;
        const idx = text.indexOf("=");
        if (idx <= 0) {
          showInlineAlert(alertBox, `Label inválida: '${text}'. Use CHAVE=VALOR, uma por linha.`, "error");
          return;
        }
        labels[text.slice(0, idx).trim()] = text.slice(idx + 1);
      }
      showInlineAlert(alertBox, "");
      running = true;
      modal.setDismissible(false);
      setButtonLoading(submit, true, "Criando…");
      try {
        const res = await api.volumes.create({
          name: $m("#vol-name").value.trim(),
          driver: $m("#vol-driver").value.trim() || "local",
          labels,
        });
        modal.close();
        toast(res.message || "Volume criado.", "success");
        await afterMutation();
      } catch (error) {
        modal.setDismissible(true);
        setButtonLoading(submit, false);
        showInlineAlert(alertBox, error?.message || "Falha ao criar o volume.", "error", error?.hint || "");
      } finally {
        running = false;
      }
    }
    submit.addEventListener("click", run);
    $m("#vol-name").addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        if (!event.repeat) run();
      }
    });
  }

  function openRemoveModal(vol) {
    const modal = openModal({
      title: "Remover volume",
      subtitle: vol.name,
      iconName: "trash",
      iconTone: "danger",
      body: `
        <div class="modal-stack">
          <div class="alert alert-warning">
            ${icon("alert-triangle", 17)}
            <div class="alert-body"><strong>Todos os dados deste volume serão perdidos.</strong> A remoção é permanente e não pode ser desfeita. Volumes em uso por containers precisam ser liberados antes.</div>
          </div>
          <div class="js-volrm-alert"></div>
          <div class="confirm-text">Remover o volume <strong class="mono">${esc(vol.name)}</strong>${vol.mountpoint ? ` <span class="dim">(${esc(vol.mountpoint)})</span>` : ""}?</div>
          <div class="check-list">
            <label class="check-option">
              <input type="checkbox" id="volrm-force">
              <div><strong>Forçar remoção (-f)</strong><span>Remove o volume mesmo que o Docker considere que ele está em uso.</span></div>
            </label>
          </div>
        </div>`,
      footer: `<button type="button" class="btn btn-ghost" data-modal-close>Cancelar</button>
        <button type="button" class="btn btn-danger" id="volrm-submit">${icon("trash", 15)} Remover volume</button>`,
    });
    const submit = modal.foot.querySelector("#volrm-submit");
    submit.addEventListener("click", async () => {
      const force = modal.body.querySelector("#volrm-force").checked;
      modal.setDismissible(false);
      setButtonLoading(submit, true, "Removendo…");
      try {
        const res = await api.volumes.remove(vol.name, force);
        modal.close();
        toast(res.message || "Volume removido.", "success");
        await afterMutation();
      } catch (error) {
        modal.setDismissible(true);
        setButtonLoading(submit, false);
        showInlineAlert(modal.body.querySelector(".js-volrm-alert"), error?.message || "Falha ao remover o volume.", "error", error?.hint || "");
      }
    });
  }

  /* Eventos */
  let searchTimer = null;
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

  pageEl.addEventListener("click", async (event) => {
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
    if (action === "create") { openCreateModal(); return; }
    if (action === "prune") { await pruneVolumes(target); return; }
    if (action === "clear-search") {
      searchInput.value = "";
      query = "";
      clearBtn.classList.add("hidden");
      renderTable();
      return;
    }
    if (action === "inspect") {
      const vol = volumes.find((v) => v.name === name);
      if (vol) await inspectVolume(vol);
      return;
    }
    if (action === "remove") {
      const vol = volumes.find((v) => v.name === name);
      if (vol) openRemoveModal(vol);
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
