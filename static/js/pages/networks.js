/* ==========================================================================
   DockPilot — página Redes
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

export async function networksPage(ctx) {
  const pageEl = document.createElement("div");
  pageEl.className = "page";
  ctx.view.replaceChildren(pageEl);

  let destroyed = false;
  let loading = false;
  let requestSeq = 0;
  let query = "";
  let networks = [];
  let loadFailed = false;
  let loadError = null;

  pageEl.innerHTML = `
    <div class="page-head">
      <div class="page-head-main">
        <div class="eyebrow">Infraestrutura</div>
        <h1 class="page-title">Redes</h1>
        <p class="page-sub">Crie redes isoladas para conectar containers por nome, controlar sub-redes e restringir o acesso externo.</p>
      </div>
      <div class="page-actions">
        <button type="button" class="btn btn-secondary" data-action="refresh">${icon("refresh-cw", 16)} <span>Atualizar</span></button>
        <button type="button" class="btn btn-secondary" data-action="prune" title="Remover redes do usuário sem containers conectados">${icon("eraser", 16)} <span>Limpar sem uso</span></button>
        <button type="button" class="btn btn-primary" data-action="create">${icon("plus", 16)} Nova rede</button>
      </div>
    </div>
    <div class="toolbar">
      <label class="search-box">
        ${icon("search", 16)}
        <input type="search" id="networks-search" placeholder="Buscar por nome, driver ou label…" autocomplete="off" spellcheck="false" aria-label="Buscar redes">
        <button type="button" class="search-clear hidden" id="networks-search-clear" aria-label="Limpar busca">${icon("x", 14)}</button>
      </label>
      <span class="toolbar-spacer"></span>
    </div>
    <div class="js-networks-alert"></div>
    <div id="networks-stats"></div>
    <div id="networks-content">
      <div class="loading-block"><span class="spinner"></span> Carregando redes…</div>
    </div>
  `;

  const $ = (sel) => pageEl.querySelector(sel);
  const searchInput = $("#networks-search");
  const clearBtn = $("#networks-search-clear");
  const statsEl = $("#networks-stats");
  const contentEl = $("#networks-content");
  const alertEl = pageEl.querySelector(".js-networks-alert");

  function visibleNetworks() {
    const q = query.trim().toLowerCase();
    if (!q) return networks;
    return networks.filter((n) => {
      const labels = Object.entries(n.labels || {}).map(([k, v]) => `${k}=${v}`).join(" ");
      return [n.name, n.driver, n.scope, n.id, labels].filter(Boolean).join(" ").toLowerCase().includes(q);
    });
  }

  function renderStats() {
    const custom = networks.filter((n) => !n.builtin).length;
    const drivers = [...new Set(networks.map((n) => n.driver).filter(Boolean))];
    statsEl.innerHTML = `
      <div class="stat-strip">
        <div class="mini-stat">
          <div class="stat-icon blue">${icon("network", 17)}</div>
          <div><strong>${networks.length}</strong><span>rede(s) no total</span></div>
        </div>
        <div class="mini-stat">
          <div class="stat-icon green">${icon("globe", 17)}</div>
          <div><strong>${custom}</strong><span>rede(s) do usuário</span></div>
        </div>
        <div class="mini-stat">
          <div class="stat-icon purple">${icon("layers", 17)}</div>
          <div><strong>${esc(drivers.join(", ") || "—")}</strong><span>driver(s) em uso</span></div>
        </div>
      </div>`;
  }

  function renderTable() {
    if (loadFailed) {
      contentEl.innerHTML = errorPanel(loadError?.message || "Falha ao listar as redes.", loadError?.hint || "Verifique se o Docker está em execução.");
      return;
    }
    if (!networks.length) {
      contentEl.innerHTML = `
        <div class="card table-card">
          ${emptyState({
            iconName: "network",
            title: "Nenhuma rede encontrada",
            text: "Crie uma rede do usuário para isolar serviços e permitir que containers se encontrem pelo nome.",
            actionHtml: rawHtml(`<button type="button" class="btn btn-primary" data-action="create">${icon("plus", 16)} Criar rede</button>`),
          })}
        </div>`;
      return;
    }
    const rows = visibleNetworks();
    const body = rows.length
      ? `<div class="table-scroll-hint">${icon("arrow-right", 14)} <span>Deslize para o lado para ver mais colunas e ações</span></div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>Rede</th>
                <th>Driver</th>
                <th>Escopo</th>
                <th>Detalhes</th>
                <th>Criada em</th>
                <th class="th-actions">Ações</th>
              </tr>
            </thead>
            <tbody>${rows.map(networkRowHtml).join("")}</tbody>
          </table>
        </div>`
      : emptyState({
          iconName: "search",
          title: "Nada corresponde à sua busca",
          text: "Tente outro termo, como o nome da rede ou o driver.",
          actionHtml: rawHtml(`<button type="button" class="btn btn-secondary" data-action="clear-search">${icon("x", 14)} Limpar busca</button>`),
        });
    contentEl.innerHTML = `
      <div class="card table-card">
        ${body}
        <div class="table-footer">
          <span>${rows.length === networks.length ? pluralize(networks.length, "rede", "redes") : `${rows.length} de ${networks.length} redes`}</span>
          <span>Redes padrão (bridge, host, none) não podem ser removidas</span>
        </div>
      </div>`;
  }

  function networkRowHtml(net) {
    const name = esc(net.name);
    const labels = Object.entries(net.labels || {});
    const details = [];
    if (net.builtin) details.push(`<span class="badge badge-slate">padrão do Docker</span>`);
    if (net.internal) details.push(`<span class="badge badge-amber" title="Rede sem acesso externo">interna</span>`);
    if (net.ipv6) details.push(`<span class="badge badge-blue">IPv6</span>`);
    if (labels.length) details.push(`<span class="hint" title="${esc(labels.map(([k, v]) => `${k}=${v}`).join(", "))}">${labels.length} label(s)</span>`);
    return `
      <tr data-name="${name}">
        <td>
          <div class="cell-main">
            <div class="avatar ${net.builtin ? "" : "avatar-image"}">${icon("network", 17)}</div>
            <div style="min-width:0">
              <div class="cell-title ${net.builtin ? "" : "mono"}" style="font-size:12.8px">${name}</div>
              <div class="cell-sub"><span class="mono">${esc(net.id ? net.id.slice(0, 12) : "")}</span></div>
            </div>
          </div>
        </td>
        <td><span class="badge badge-slate">${esc(net.driver || "—")}</span></td>
        <td><span class="dim">${esc(net.scope || "—")}</span></td>
        <td>${details.length ? details.join(" ") : `<span class="dim">—</span>`}</td>
        <td class="nowrap"><span class="dim">${esc(net.created_at ? formatDate(net.created_at) : "—")}</span></td>
        <td class="col-actions">
          <div class="actions-inline">
            <button type="button" class="btn-icon btn-icon-sm" data-action="inspect" data-name="${name}" title="Inspecionar rede (JSON)">${icon("braces", 15)}</button>
            ${net.builtin
              ? `<span class="hint" title="Redes padrão do Docker não podem ser removidas">protegida</span>`
              : `<button type="button" class="btn-icon btn-icon-sm danger" data-action="remove" data-name="${name}" title="Remover rede">${icon("trash", 15)}</button>`}
          </div>
        </td>
      </tr>`;
  }

  async function loadData(silent = false, { deferIfOverlay = false } = {}) {
    const seq = ++requestSeq;
    if (!silent) {
      loadFailed = false;
      contentEl.innerHTML = `<div class="loading-block"><span class="spinner"></span> Carregando redes…</div>`;
    }
    try {
      const data = await api.networks.list();
      if (destroyed || seq !== requestSeq || !ctx.isCurrent()) return;
      if (deferIfOverlay && hasOpenOverlay()) return false;
      networks = Array.isArray(data) ? data : [];
      loadFailed = false;
      renderStats();
      renderTable();
      return true;
    } catch (error) {
      if (destroyed || seq !== requestSeq || !ctx.isCurrent()) return;
      if (deferIfOverlay && hasOpenOverlay()) return false;
      if (silent && networks.length) {
        showInlineAlert(alertEl, error?.message || "Falha ao atualizar as redes.", "warning", error?.hint || "");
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

  async function inspectNetwork(net) {
    try {
      const data = await api.networks.inspect(net.name);
      openInspectModal({
        title: `Rede ${net.name}`,
        subtitle: `${net.driver || "bridge"} · ${net.scope || "local"}`,
        data,
        iconName: "network",
        note: "Resposta de docker network inspect, incluindo sub-redes e containers conectados.",
      });
    } catch (error) {
      toastApiError(error);
      showInlineAlert(alertEl, error?.message || "Não foi possível inspecionar a rede.", "error", error?.hint || "");
    }
  }

  async function pruneNetworks(button) {
    if (shouldConfirmDestructive()) {
      const ok = await confirmDialog({
        title: "Limpar redes sem uso",
        subtitle: "docker network prune",
        iconName: "eraser",
        tone: "danger",
        confirmText: "Remover redes sem uso",
        messageHtml: "Remove todas as redes criadas por você que <strong>não possuem containers conectados</strong>.<br><br>As redes padrão do Docker (<code>bridge</code>, <code>host</code>, <code>none</code>) são preservadas. Containers que usam essas redes continuam intactos.",
      });
      if (!ok) return;
    }
    setButtonLoading(button, true);
    try {
      const res = await api.networks.prune();
      toast(res.message || "Redes sem uso removidas.", "success");
      await afterMutation();
    } catch (error) {
      toastApiError(error);
      showInlineAlert(alertEl, error?.message || "Não foi possível limpar as redes.", "error", error?.hint || "");
    } finally {
      if (button?.isConnected) setButtonLoading(button, false);
    }
  }

  function openCreateModal() {
    const modal = openModal({
      title: "Nova rede",
      subtitle: "docker network create",
      iconName: "network",
      size: "modal-lg",
      body: `
        <div class="modal-stack">
          <div class="js-net-alert"></div>
          <div class="form-grid">
            <div class="field">
              <label for="net-name">Nome da rede <span class="req">*</span></label>
              <input id="net-name" class="input mono" placeholder="ex.: rede-app" autocomplete="off" spellcheck="false">
              <div class="hint">Letras, números, <code>_</code>, <code>.</code> e <code>-</code>.</div>
            </div>
            <div class="field">
              <label for="net-driver">Driver</label>
              <select id="net-driver" class="select">
                <option value="bridge" selected>bridge — padrão em um único host</option>
                <option value="overlay">overlay — múltiplos hosts (Swarm)</option>
                <option value="macvlan">macvlan — IP próprio na rede física</option>
                <option value="ipvlan">ipvlan — como macvlan, sem MAC próprio</option>
                <option value="none">none — sem conectividade</option>
              </select>
            </div>
            <div class="field">
              <label for="net-subnet">Sub-rede <span class="optional">opcional (CIDR)</span></label>
              <input id="net-subnet" class="input mono" placeholder="ex.: 172.28.0.0/16" autocomplete="off" spellcheck="false">
              <div class="hint">Necessária para IPs fixos nos containers.</div>
            </div>
            <div class="field">
              <label for="net-gateway">Gateway <span class="optional">opcional</span></label>
              <input id="net-gateway" class="input mono" placeholder="ex.: 172.28.0.1" autocomplete="off" spellcheck="false">
              <div class="hint">Requer uma sub-rede. Se vazio, o Docker escolhe.</div>
            </div>
            <div class="field full">
              <label for="net-labels">Labels <span class="optional">CHAVE=VALOR por linha</span></label>
              <textarea id="net-labels" class="textarea mono" rows="2" placeholder="projeto=meu-app" spellcheck="false" autocomplete="off"></textarea>
            </div>
          </div>
          <div class="switch-grid">
            <label class="switch">
              <input type="checkbox" id="net-internal">
              <span class="switch-track"></span>
              <span class="switch-text"><strong>Rede interna</strong><span>Cria uma rede isolada sem rota para a internet (<code>--internal</code>).</span></span>
            </label>
            <label class="switch">
              <input type="checkbox" id="net-attachable">
              <span class="switch-track"></span>
              <span class="switch-text"><strong>Conectável manualmente</strong><span>Permite anexar containers fora do Swarm (<code>--attachable</code>). Válido apenas para o driver <code>overlay</code>.</span></span>
            </label>
          </div>
        </div>`,
      footer: `<button type="button" class="btn btn-ghost" data-modal-close>Cancelar</button>
        <button type="button" class="btn btn-primary" id="net-submit">${icon("plus", 15)} Criar rede</button>`,
    });
    const $m = (sel) => modal.body.querySelector(sel);
    const alertBox = $m(".js-net-alert");
    const submit = modal.foot.querySelector("#net-submit");
    setTimeout(() => $m("#net-name").focus(), 100);
    let running = false;

    async function run() {
      if (running) return;
      const name = $m("#net-name").value.trim();
      if (!name) {
        showInlineAlert(alertBox, "Informe o nome da rede.", "error");
        $m("#net-name").focus();
        return;
      }
      const labels = {};
      for (const line of $m("#net-labels").value.split(/\r?\n/)) {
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
        const res = await api.networks.create({
          name,
          driver: $m("#net-driver").value,
          subnet: $m("#net-subnet").value.trim(),
          gateway: $m("#net-gateway").value.trim(),
          internal: $m("#net-internal").checked,
          attachable: $m("#net-attachable").checked,
          labels,
        });
        modal.close();
        toast(res.message || "Rede criada.", "success");
        await afterMutation();
      } catch (error) {
        modal.setDismissible(true);
        setButtonLoading(submit, false);
        showInlineAlert(alertBox, error?.message || "Falha ao criar a rede.", "error", error?.hint || "");
      } finally {
        running = false;
      }
    }
    submit.addEventListener("click", run);
    $m("#net-name").addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        if (!event.repeat) run();
      }
    });
  }

  async function confirmRemove(net) {
    if (shouldConfirmDestructive()) {
      const ok = await confirmDialog({
        title: "Remover rede",
        subtitle: net.name,
        iconName: "trash",
        iconTone: "danger",
        tone: "danger",
        confirmText: "Remover rede",
        messageHtml: `Remover a rede <strong>${esc(net.name)}</strong>?<br><br>Somente redes sem containers conectados podem ser removidas. Containers conectados a ela perderão esse vínculo.`,
      });
      if (!ok) return;
    }
    try {
      const res = await api.networks.remove(net.name);
      toast(res.message || "Rede removida.", "success");
      await afterMutation();
    } catch (error) {
      toastApiError(error);
      showInlineAlert(alertEl, error?.message || "Falha ao remover a rede.", "error", error?.hint || "");
    }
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
    if (action === "prune") { await pruneNetworks(target); return; }
    if (action === "clear-search") {
      searchInput.value = "";
      query = "";
      clearBtn.classList.add("hidden");
      renderTable();
      return;
    }
    if (action === "inspect") {
      const net = networks.find((n) => n.name === name);
      if (net) await inspectNetwork(net);
      return;
    }
    if (action === "remove") {
      const net = networks.find((n) => n.name === name);
      if (net && !net.builtin) confirmRemove(net);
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
