/* ==========================================================================
   DockPilot — página Monitoramento (CPU, memória, rede e disco em tempo real)
   ========================================================================== */

import { api } from "../api.js";
import { appState } from "../state.js";
import {
  icon,
  escapeHtml,
  rawHtml,
  emptyState,
  errorPanel,
  showInlineAlert,
  toast,
  toastApiError,
  hasOpenOverlay,
} from "../ui.js";
import { formatBytes, safeInt } from "../utils.js";
import { gauge, lineChart, sparkline } from "../charts.js";

const MAX_HISTORY = 40;

const ALERT_META = {
  unhealthy: {
    label: "Unhealthy",
    iconName: "alert-triangle",
    title: "Container não saudável (healthcheck falhando)",
    badgeClass: "monitor-badge monitor-badge-unhealthy",
    chipClass: "monitor-chip monitor-chip-unhealthy",
  },
  restarting: {
    label: "Reiniciando",
    iconName: "rotate-cw",
    title: "Container em processo de reinício",
    badgeClass: "monitor-badge monitor-badge-restarting",
    chipClass: "monitor-chip monitor-chip-restarting",
  },
};

const STATE_LABELS = {
  running: "Em execução",
  restarting: "Reiniciando",
  paused: "Pausado",
  exited: "Parado",
  created: "Criado",
  dead: "Morto",
  removing: "Removendo",
};

function fmtTime(date) {
  try {
    return new Intl.DateTimeFormat("pt-BR", { hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(date);
  } catch {
    return "";
  }
}

function clampPercent(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return 0;
  return Math.max(0, Math.min(100, n));
}

function sumBy(items, key) {
  return items.reduce((sum, item) => sum + (Number(item[key]) || 0), 0);
}

function intervalSeconds() {
  const raw = Number(appState.settings?.monitor_interval);
  if (!Number.isFinite(raw)) return 5;
  return Math.max(2, Math.min(30, Math.round(raw)));
}

export async function monitorPage(ctx) {
  const pageEl = document.createElement("div");
  pageEl.className = "page";
  ctx.view.replaceChildren(pageEl);

  let destroyed = false;
  let loading = false;
  let requestSeq = 0;
  let timer = null;
  let paused = false;
  let sortBy = "cpu";
  let tableQuery = "";
  let hasData = false;
  let lastError = null;
  const history = {
    labels: [],
    cpu: [],
    mem: [],
    netRx: [],
    netTx: [],
  };
  const containerHistory = new Map();
  let lastStats = null;

  pageEl.innerHTML = `
    <div class="page-head">
      <div class="page-head-main">
        <div class="eyebrow">Observar</div>
        <h1 class="page-title">Monitoramento</h1>
        <p class="page-sub">Acompanhe o consumo de CPU, memória, rede e disco dos containers em tempo real, com histórico visual.</p>
      </div>
      <div class="page-actions">
        <a href="#/settings" class="btn btn-ghost" title="Alterar intervalo de coleta nas configurações">${icon("sliders", 16)} <span>Ajustar intervalo</span></a>
        <button type="button" class="btn btn-secondary" data-action="toggle-live" id="monitor-live-btn">${icon("pause", 15)} <span>Pausar</span></button>
        <button type="button" class="btn btn-primary" data-action="refresh">${icon("refresh-cw", 16)} <span>Atualizar</span></button>
      </div>
    </div>
    <div class="js-monitor-alert"></div>
    <div class="monitor-live-bar card card-pad">
      <div class="monitor-live-status">
        <span class="event-dot green" id="monitor-dot"></span>
        <span id="monitor-live-text">Coletando métricas…</span>
      </div>
      <div class="monitor-host-chips" id="monitor-host-chips"></div>
    </div>
    <div id="monitor-alerts" class="monitor-alerts" role="alert" aria-live="polite" hidden></div>
    <div id="monitor-dashboard">
      <div class="loading-block"><span class="spinner"></span> Consultando métricas dos containers…</div>
    </div>
  `;

  const dashEl = pageEl.querySelector("#monitor-dashboard");
  const alertEl = pageEl.querySelector(".js-monitor-alert");
  const liveBtn = pageEl.querySelector("#monitor-live-btn");
  const liveText = pageEl.querySelector("#monitor-live-text");
  const liveDot = pageEl.querySelector("#monitor-dot");
  const hostChipsEl = pageEl.querySelector("#monitor-host-chips");
  const alertsEl = pageEl.querySelector("#monitor-alerts");

  function sampleFrom(stats, now) {
    const containers = Array.isArray(stats?.containers) ? stats.containers : [];
    const host = stats?.host || {};
    const cpus = Math.max(1, safeInt(host.cpus, 1));
    const memoryTotal = Math.max(1, safeInt(host.memory_total, 1));
    const cpuSum = sumBy(containers, "cpu_percent");
    const memUsed = sumBy(containers, "mem_used");
    const cpuPct = clampPercent(cpuSum / cpus);
    const memPct = clampPercent((memUsed / memoryTotal) * 100);
    const netRx = sumBy(containers, "net_rx");
    const netTx = sumBy(containers, "net_tx");
    return {
      label: fmtTime(now),
      cpuSum,
      cpuPct,
      memUsed,
      memPct,
      memoryTotal,
      netRx,
      netTx,
      blockRead: sumBy(containers, "block_read"),
      blockWrite: sumBy(containers, "block_write"),
      pids: sumBy(containers, "pids"),
    };
  }

  function pushHistory(sample) {
    history.labels.push(sample.label);
    history.cpu.push(sample.cpuSum);
    history.mem.push(sample.memPct);
    history.netRx.push(sample.netRx);
    history.netTx.push(sample.netTx);
    for (const key of ["labels", "cpu", "mem", "netRx", "netTx"]) {
      if (history[key].length > MAX_HISTORY) history[key].splice(0, history[key].length - MAX_HISTORY);
    }
  }

  function finiteNumber(value, fallback = 0) {
    const n = Number(value);
    return Number.isFinite(n) ? n : fallback;
  }

  function containerKey(c) {
    const name = String(c?.name || "").trim().replace(/^\/+/, "");
    if (name) return name.toLowerCase();
    return String(c?.id || "").trim().toLowerCase();
  }

  function containerAlerts(c) {
    const flags = new Set();
    if (Array.isArray(c?.alerts)) {
      for (const raw of c.alerts) {
        const code = String(raw || "").trim().toLowerCase();
        if (ALERT_META[code]) flags.add(code);
      }
    }
    const text = `${c?.state || ""} ${c?.status || ""} ${c?.health || ""}`.toLowerCase();
    if (text.includes("unhealthy")) flags.add("unhealthy");
    if (text.includes("restarting")) flags.add("restarting");
    return ["unhealthy", "restarting"].filter((code) => flags.has(code));
  }

  function recordContainerHistory(containers) {
    const list = Array.isArray(containers) ? containers : [];
    const activeKeys = new Set();
    for (const c of list) {
      if (!c || typeof c !== "object") continue;
      const key = containerKey(c);
      if (!key) continue;
      activeKeys.add(key);
      let entry = containerHistory.get(key);
      if (!entry) {
        entry = { cpu: [], mem: [], netRx: [], netTx: [] };
        containerHistory.set(key, entry);
      }
      entry.cpu.push(Math.max(0, finiteNumber(c.cpu_percent)));
      entry.mem.push(clampPercent(c.mem_percent));
      entry.netRx.push(Math.max(0, finiteNumber(c.net_rx)));
      entry.netTx.push(Math.max(0, finiteNumber(c.net_tx)));
      for (const series of [entry.cpu, entry.mem, entry.netRx, entry.netTx]) {
        if (series.length > MAX_HISTORY) series.splice(0, series.length - MAX_HISTORY);
      }
    }
    for (const key of containerHistory.keys()) {
      if (!activeKeys.has(key)) containerHistory.delete(key);
    }
  }

  function containerHistoryEntry(c) {
    return containerHistory.get(containerKey(c)) || { cpu: [], mem: [], netRx: [], netTx: [] };
  }

  function stateLabel(state) {
    const key = String(state || "").trim().toLowerCase();
    return STATE_LABELS[key] || key || "Desconhecido";
  }

  function alertBadgesHtml(alerts) {
    return alerts.map((code) => {
      const meta = ALERT_META[code];
      if (!meta) return "";
      return `<span class="badge ${meta.badgeClass}" title="${escapeHtml(meta.title)}">${icon(meta.iconName, 11)} ${escapeHtml(meta.label)}</span>`;
    }).join("");
  }

  function renderAlerts(containers) {
    if (!alertsEl) return;
    const flagged = (Array.isArray(containers) ? containers : [])
      .map((c) => ({ name: String(c?.name || c?.id || "?"), alerts: containerAlerts(c) }))
      .filter((item) => item.alerts.length);
    if (!flagged.length) {
      alertsEl.hidden = true;
      alertsEl.innerHTML = "";
      return;
    }
    const unhealthy = flagged.filter((item) => item.alerts.includes("unhealthy")).length;
    const restarting = flagged.filter((item) => item.alerts.includes("restarting")).length;
    const summary = [];
    if (unhealthy) summary.push(`${unhealthy} unhealthy`);
    if (restarting) summary.push(`${restarting} reiniciando`);
    const visible = flagged.slice(0, 12);
    const extra = flagged.length - visible.length;
    const chips = visible.map((item) => {
      const flags = item.alerts.map((code) => {
        const meta = ALERT_META[code];
        return `<span class="monitor-alert-chip-flag ${meta.chipClass}">${escapeHtml(meta.label)}</span>`;
      }).join(" ");
      return `<span class="monitor-alert-chip">${escapeHtml(item.name)} ${flags}</span>`;
    }).join("");
    const extraChip = extra > 0
      ? `<span class="monitor-alert-chip monitor-alert-chip-extra">+${escapeHtml(extra)} outro(s)</span>`
      : "";
    alertsEl.hidden = false;
    alertsEl.innerHTML = `
      <div class="monitor-alert-banner">
        <div class="monitor-alert-icon">${icon("alert-triangle", 18)}</div>
        <div class="monitor-alert-body">
          <strong>Atenção: ${escapeHtml(summary.join(" · "))}</strong>
          <p>Containers unhealthy ou em reinício contínuo precisam de verificação.</p>
          <div class="monitor-alert-names">${chips}${extraChip}</div>
        </div>
      </div>`;
  }

  function renderHostChips(host, ts) {
    const items = [];
    if (host?.cpus) items.push(`<span class="tag-chip">${icon("cpu", 12)} ${escapeHtml(safeInt(host.cpus))} CPUs</span>`);
    if (host?.memory_total) items.push(`<span class="tag-chip">${icon("hard-drive", 12)} ${escapeHtml(formatBytes(host.memory_total))} RAM</span>`);
    if (host?.server_version) items.push(`<span class="tag-chip">Docker ${escapeHtml(host.server_version)}</span>`);
    if (host?.operating_system) items.push(`<span class="tag-chip truncate" title="${escapeHtml(host.operating_system)}">${escapeHtml(host.operating_system)}</span>`);
    if (ts) items.push(`<span class="hint">Última coleta às ${escapeHtml(fmtTime(new Date(ts)))}</span>`);
    hostChipsEl.innerHTML = items.join("");
  }

  function sortedContainers() {
    const list = [...(lastStats?.containers || [])];
    const q = tableQuery.trim().toLowerCase();
    const filtered = q ? list.filter((c) => `${c.name || ""} ${c.id || ""}`.toLowerCase().includes(q)) : list;
    const num = (key) => (a, b) => (Number(b[key]) || 0) - (Number(a[key]) || 0);
    if (sortBy === "cpu") filtered.sort(num("cpu_percent"));
    else if (sortBy === "mem") filtered.sort(num("mem_used"));
    else if (sortBy === "net") filtered.sort((a, b) => ((b.net_rx || 0) + (b.net_tx || 0)) - ((a.net_rx || 0) + (a.net_tx || 0)));
    else if (sortBy === "name") filtered.sort((a, b) => String(a.name || "").localeCompare(String(b.name || ""), "pt-BR"));
    return filtered;
  }

  function containerRowHtml(c) {
    const alerts = containerAlerts(c);
    const name = escapeHtml(c.name || "?");
    const cpu = Math.max(0, finiteNumber(c.cpu_percent));
    const memPct = clampPercent(c.mem_percent);
    const memUsed = Math.max(0, finiteNumber(c.mem_used));
    const memLimit = Math.max(0, finiteNumber(c.mem_limit));
    const netRx = Math.max(0, finiteNumber(c.net_rx));
    const netTx = Math.max(0, finiteNumber(c.net_tx));
    const blockRead = Math.max(0, finiteNumber(c.block_read));
    const blockWrite = Math.max(0, finiteNumber(c.block_write));
    const pids = safeInt(c.pids, 0);
    const state = String(c.state || "").trim().toLowerCase();
    const hist = containerHistoryEntry(c);
    const rowClass = [
      "monitor-row",
      alerts.length ? "monitor-row-alert" : "",
      alerts.includes("unhealthy") ? "monitor-row-unhealthy" : "",
      alerts.includes("restarting") ? "monitor-row-restarting" : "",
    ].filter(Boolean).join(" ");
    const badges = [];
    if (alerts.length) badges.push(alertBadgesHtml(alerts));
    if (state && state !== "running" && !alerts.includes("restarting")) {
      badges.push(`<span class="badge badge-slate monitor-state-badge">${escapeHtml(stateLabel(state))}</span>`);
    }
    const alertDescription = alerts.length
      ? `<span class="sr-only"> Alerta: ${escapeHtml(alerts.map((code) => ALERT_META[code]?.label || code).join(", "))}.</span>`
      : "";
    const avatarClass = alerts.length ? "avatar avatar-alert" : "avatar avatar-running";
    const avatarIcon = alerts.includes("unhealthy")
      ? "alert-triangle"
      : alerts.includes("restarting")
        ? "rotate-cw"
        : "box";
    return `
      <tr class="${rowClass}" data-name="${name}" data-testid="monitor-row" data-alerts="${escapeHtml(alerts.join(" "))}">
        <td>
          <div class="cell-main">
            <div class="${avatarClass}">${icon(avatarIcon, 16)}</div>
            <div style="min-width:0">
              <div class="cell-title" style="font-size:12.8px">${name}${alertDescription}</div>
              <div class="cell-sub"><span class="mono">${escapeHtml(String(c.id || "").slice(0, 12))}</span></div>
              ${badges.length ? `<div class="monitor-row-badges">${badges.join("")}</div>` : ""}
            </div>
          </div>
        </td>
        <td class="nowrap">
          <div class="meter-cell">
            <span class="meter-value">${cpu.toFixed(1).replace(".", ",")}%</span>
            <div class="meter-track"><div class="meter-fill" style="width:${clampPercent(cpu).toFixed(1)}%"></div></div>
            <div class="monitor-spark-wrap" title="Histórico recente de CPU">${sparkline(hist.cpu, { color: "var(--accent)", width: 112, height: 26, max: 100 })}</div>
          </div>
        </td>
        <td>
          <div class="meter-cell wide">
            <span class="meter-value">${escapeHtml(formatBytes(memUsed))} <span class="dim">/ ${escapeHtml(formatBytes(memLimit))}</span></span>
            <div class="meter-track"><div class="meter-fill purple" style="width:${memPct.toFixed(1)}%"></div></div>
            <span class="hint">${memPct.toFixed(1).replace(".", ",")}% do limite</span>
            <div class="monitor-spark-wrap" title="Histórico recente de memória">${sparkline(hist.mem, { color: "var(--purple)", width: 112, height: 26, max: 100 })}</div>
          </div>
        </td>
        <td class="nowrap">
          <div class="cell-stack" style="gap:2px">
            <span class="mono" style="font-size:11.5px;color:#7fd4e8">↓ ${escapeHtml(formatBytes(netRx))}</span>
            <span class="mono" style="font-size:11.5px;color:#8be0b2">↑ ${escapeHtml(formatBytes(netTx))}</span>
            <div class="monitor-net-sparks">
              <span class="monitor-spark-wrap" title="Tendência de rede recebida">${sparkline(hist.netRx, { color: "var(--cyan)", width: 72, height: 20 })}</span>
              <span class="monitor-spark-wrap" title="Tendência de rede enviada">${sparkline(hist.netTx, { color: "var(--green)", width: 72, height: 20 })}</span>
            </div>
          </div>
        </td>
        <td class="nowrap">
          <div class="cell-stack" style="gap:2px">
            <span class="mono" style="font-size:11.5px">L ${escapeHtml(formatBytes(blockRead))}</span>
            <span class="mono" style="font-size:11.5px">E ${escapeHtml(formatBytes(blockWrite))}</span>
          </div>
        </td>
        <td class="nowrap"><span class="badge badge-slate">${escapeHtml(pids)} PID(s)</span></td>
      </tr>`;
  }

  function renderTable() {
    const tableEl = pageEl.querySelector("#monitor-table-wrap");
    if (!tableEl) return;
    if (lastError && !hasData) return;
    const containers = lastStats?.containers || [];
    if (!containers.length) {
      tableEl.innerHTML = emptyState({
        iconName: "box",
        title: "Nenhum container em execução",
        text: "Inicie um container para acompanhar CPU, memória, rede e disco aqui. Containers parados não geram métricas.",
        actionHtml: rawHtml(`<a href="#/containers" class="btn btn-primary">${icon("box", 15)} Ir para containers</a>`),
      });
      return;
    }
    const rows = sortedContainers();
    if (!rows.length) {
      tableEl.innerHTML = emptyState({
        iconName: "search",
        title: "Nada corresponde à busca",
        text: "Tente outro nome de container.",
      });
      return;
    }
    tableEl.innerHTML = `
      <div class="table-scroll-hint">${icon("arrow-right", 14)} <span>Deslize para o lado para ver todas as colunas</span></div>
      <div class="table-wrap">
        <table class="data-table monitor-table">
          <thead>
            <tr>
              <th>Container</th>
              <th>CPU</th>
              <th>Memória</th>
              <th>Rede (recebida / enviada)</th>
              <th>Disco (leitura / escrita)</th>
              <th>Processos</th>
            </tr>
          </thead>
          <tbody>${rows.map(containerRowHtml).join("")}</tbody>
        </table>
      </div>`;
  }

  function renderDashboard(stats, sample) {
    const host = stats?.host || {};
    const containers = Array.isArray(stats?.containers) ? stats.containers : [];
    const cpus = Math.max(1, safeInt(host.cpus, 1));
    const running = containers.length;
    const stateRunning = containers.filter((c) => {
      const state = String(c?.state || "").trim().toLowerCase();
      return !state || state === "running";
    }).length;
    const infoRunning = safeInt(host.containers_running, stateRunning);
    const infoPaused = safeInt(host.containers_paused, 0);
    const infoStopped = safeInt(host.containers_stopped, 0);
    const totalKnown = Math.max(running, infoRunning + infoPaused + infoStopped);
    renderAlerts(containers);
    const activePct = totalKnown > 0 ? clampPercent((infoRunning / totalKnown) * 100) : 0;

    const topHtml = `
      <div class="monitor-top">
        <section class="card card-pad monitor-gauges" aria-label="Resumo de recursos">
          ${gauge({
            value: sample.cpuPct,
            label: "CPU do host",
            sub: `${sample.cpuSum.toFixed(1).replace(".", ",")}% somado em ${cpus} CPU(s)`,
            color: "var(--accent)",
            display: `${Math.round(sample.cpuPct)}%`,
          })}
          ${gauge({
            value: sample.memPct,
            label: "Memória dos containers",
            sub: `${formatBytes(sample.memUsed)} de ${formatBytes(sample.memoryTotal)}`,
            color: "var(--purple)",
            display: `${Math.round(sample.memPct)}%`,
          })}
          ${gauge({
            value: activePct,
            label: "Containers em execução",
            sub: totalKnown ? `${infoRunning} ativo(s) · ${infoPaused} pausado(s) · ${infoStopped} parado(s)` : "Sem containers",
            color: "var(--green)",
            display: `${infoRunning}/${totalKnown || 0}`,
          })}
        </section>
        <section class="card card-pad monitor-kpis" aria-label="Indicadores de rede e disco">
          <div class="kpi-tile">
            <div class="stat-icon blue">${icon("arrow-down", 17)}</div>
            <div><span>Rede recebida</span><strong>${escapeHtml(formatBytes(sample.netRx))}</strong><small>acumulado dos containers</small></div>
          </div>
          <div class="kpi-tile">
            <div class="stat-icon green">${icon("arrow-up", 17)}</div>
            <div><span>Rede enviada</span><strong>${escapeHtml(formatBytes(sample.netTx))}</strong><small>acumulado dos containers</small></div>
          </div>
          <div class="kpi-tile">
            <div class="stat-icon amber">${icon("database", 17)}</div>
            <div><span>Disco lido / escrito</span><strong>${escapeHtml(formatBytes(sample.blockRead))} <span class="dim">/ ${escapeHtml(formatBytes(sample.blockWrite))}</span></strong><small>I/O de bloco</small></div>
          </div>
          <div class="kpi-tile">
            <div class="stat-icon purple">${icon("activity", 17)}</div>
            <div><span>Processos (PIDs)</span><strong>${escapeHtml(sample.pids)}</strong><small>${escapeHtml(running)} container(s) monitorado(s)</small></div>
          </div>
        </section>
      </div>`;

    const cpuChart = lineChart({
      series: [{ name: "CPU (soma dos containers)", color: "accent", values: history.cpu }],
      labels: history.labels,
      unit: "%",
      yMax: Math.max(100, ...history.cpu),
    });
    const memChart = lineChart({
      series: [{ name: "Memória (%)", color: "purple", values: history.mem }],
      labels: history.labels,
      unit: "%",
      yMax: 100,
    });
    const netChart = lineChart({
      series: [
        { name: "Recebido", color: "cyan", values: history.netRx },
        { name: "Enviado", color: "green", values: history.netTx },
      ],
      labels: history.labels,
      format: "bytes",
    });

    const focused = document.activeElement;
    const focusSnapshot = focused && dashEl.contains(focused)
      && (focused.id === "monitor-search" || focused.id === "monitor-sort")
      ? {
          id: focused.id,
          start: typeof focused.selectionStart === "number" ? focused.selectionStart : null,
          end: typeof focused.selectionEnd === "number" ? focused.selectionEnd : null,
          direction: focused.selectionDirection || "none",
        }
      : null;

    dashEl.innerHTML = `
      ${topHtml}
      <div class="charts-grid">
        <section class="card chart-card">
          <div class="section-head">
            <div>
              <h2>${icon("cpu", 15)} CPU ao longo do tempo</h2>
              <p>Soma percentual de todos os containers monitorados.</p>
            </div>
          </div>
          <div class="chart-card-body">${cpuChart}</div>
        </section>
        <section class="card chart-card">
          <div class="section-head">
            <div>
              <h2>${icon("activity", 15)} Memória dos containers</h2>
              <p>Percentual da memória total do host usada pelos containers.</p>
            </div>
          </div>
          <div class="chart-card-body">${memChart}</div>
        </section>
        <section class="card chart-card span-2">
          <div class="section-head">
            <div>
              <h2>${icon("wifi", 15)} Tráfego de rede acumulado</h2>
              <p>Total recebido e enviado pelos containers desde que foram iniciados.</p>
            </div>
          </div>
          <div class="chart-card-body">${netChart}</div>
        </section>
      </div>
      <section class="card table-card monitor-table-card">
        <div class="section-head monitor-table-head">
          <div>
            <h2>Containers em tempo real</h2>
            <p>Ordenados por ${sortBy === "cpu" ? "maior uso de CPU" : sortBy === "mem" ? "maior uso de memória" : sortBy === "net" ? "maior tráfego de rede" : "nome"}.</p>
          </div>
          <div class="monitor-table-controls">
            <label class="search-box search-box-sm">
              ${icon("search", 15)}
              <input type="search" id="monitor-search" placeholder="Filtrar containers…" value="${escapeHtml(tableQuery)}" autocomplete="off" spellcheck="false" aria-label="Filtrar containers no monitoramento">
            </label>
            <select class="select sm" id="monitor-sort" aria-label="Ordenar containers">
              <option value="cpu"${sortBy === "cpu" ? " selected" : ""}>Maior CPU</option>
              <option value="mem"${sortBy === "mem" ? " selected" : ""}>Maior memória</option>
              <option value="net"${sortBy === "net" ? " selected" : ""}>Maior rede</option>
              <option value="name"${sortBy === "name" ? " selected" : ""}>Nome (A–Z)</option>
            </select>
          </div>
        </div>
        <div id="monitor-table-wrap"></div>
      </section>
    `;

    const searchEl = pageEl.querySelector("#monitor-search");
    searchEl?.addEventListener("input", () => {
      tableQuery = searchEl.value;
      renderTable();
    });
    pageEl.querySelector("#monitor-sort")?.addEventListener("change", (event) => {
      sortBy = event.target.value;
      // Atualiza apenas o subtítulo e as linhas para não recriar o campo de busca.
      const p = pageEl.querySelector(".monitor-table-head p");
      if (p) {
        p.textContent = `Ordenados por ${sortBy === "cpu" ? "maior uso de CPU" : sortBy === "mem" ? "maior uso de memória" : sortBy === "net" ? "maior tráfego de rede" : "nome"}.`;
      }
      renderTable();
    });
    renderTable();
    if (focusSnapshot) {
      const next = pageEl.querySelector(`#${focusSnapshot.id}`);
      if (next) {
        try {
          next.focus({ preventScroll: true });
          if (
            focusSnapshot.start !== null
            && focusSnapshot.end !== null
            && typeof next.setSelectionRange === "function"
          ) {
            next.setSelectionRange(
              focusSnapshot.start,
              focusSnapshot.end,
              focusSnapshot.direction
            );
          }
        } catch { /* foco/seleção podem não ser suportados */ }
      }
    }
  }

  function renderError(box = dashEl) {
    if (!box) return;
    box.innerHTML = `${errorPanel(lastError?.message || "Não foi possível coletar as métricas.", lastError?.hint || "Verifique se o Docker está em execução e tente novamente.")}
      <div class="mt-16"><button type="button" class="btn btn-primary" data-action="refresh">${icon("refresh-cw", 15)} Tentar novamente</button></div>`;
  }

  function updateLiveUi() {
    liveDot.className = `event-dot ${paused ? "amber" : "green"}`;
    if (paused) {
      liveText.textContent = "Monitoramento pausado — os gráficos não estão sendo atualizados.";
      liveBtn.innerHTML = `${icon("play", 15)} <span>Retomar</span>`;
      liveBtn.classList.remove("active");
    } else {
      liveText.textContent = `Atualizando automaticamente a cada ${intervalSeconds()}s.`;
      liveBtn.innerHTML = `${icon("pause", 15)} <span>Pausar</span>`;
    }
  }

  function schedule() {
    clearTimeout(timer);
    if (destroyed || paused) return;
    const seconds = intervalSeconds();
    timer = setTimeout(async () => {
      if (destroyed) return;
      if (document.hidden) {
        schedule();
        return;
      }
      if (hasOpenOverlay()) {
        schedule();
        return;
      }
      await fetchStats({ silent: true, fromTimer: true });
      schedule();
    }, seconds * 1000);
  }

  async function fetchStats({ silent = false, fromTimer = false } = {}) {
    if (loading || destroyed) return;
    loading = true;
    const seq = ++requestSeq;
    if (!silent && !hasData) {
      dashEl.innerHTML = `<div class="loading-block"><span class="spinner"></span> Consultando métricas dos containers…</div>`;
    }
    try {
      const stats = await api.system.stats();
      if (destroyed || seq !== requestSeq || !ctx.isCurrent()) return;
      if (hasOpenOverlay() && (fromTimer || silent)) {
        loading = false;
        return;
      }
      lastError = null;
      showInlineAlert(alertEl, "");
      const now = stats?.timestamp ? new Date(stats.timestamp) : new Date();
      const sample = sampleFrom(stats, Number.isNaN(now.getTime()) ? new Date() : now);
      lastStats = stats;
      recordContainerHistory(Array.isArray(stats?.containers) ? stats.containers : []);
      hasData = true;
      pushHistory(sample);
      renderHostChips(stats?.host || {}, stats?.timestamp || now.toISOString());
      renderDashboard(stats, sample);
      updateLiveUi();
    } catch (error) {
      if (destroyed || seq !== requestSeq || !ctx.isCurrent()) return;
      lastError = error;
      if (hasData) {
        showInlineAlert(alertEl, error?.message || "Falha ao atualizar as métricas. Exibindo os últimos dados coletados.", "warning", error?.hint || "");
      } else {
        renderError();
        liveText.textContent = "Não foi possível coletar as métricas.";
        liveDot.className = "event-dot red";
      }
    } finally {
      loading = false;
      if (!fromTimer) schedule();
    }
  }

  pageEl.addEventListener("click", async (event) => {
    const target = event.target.closest("[data-action]");
    if (!target || !pageEl.contains(target)) return;
    const action = target.dataset.action;
    if (action === "refresh") {
      showInlineAlert(alertEl, "");
      await fetchStats({ silent: false });
      if (!hasData && lastError) toastApiError(lastError);
      schedule();
    } else if (action === "toggle-live") {
      paused = !paused;
      updateLiveUi();
      if (!paused) {
        if (!hasData) await fetchStats({});
        schedule();
        toast("Monitoramento retomado.", "info", { duration: 1800 });
      } else {
        clearTimeout(timer);
        toast("Monitoramento pausado.", "info", { duration: 1800 });
      }
    }
  });

  updateLiveUi();
  await fetchStats({});
  schedule();

  return {
    silentRefresh: async () => {
      if (!hasData && !loading) {
        await fetchStats({ silent: true });
        schedule();
      }
      return true;
    },
    refresh: async () => {
      if (paused) {
        paused = false;
        updateLiveUi();
      }
      await fetchStats({ silent: false });
      schedule();
    },
    destroy: () => {
      destroyed = true;
      requestSeq += 1;
      clearTimeout(timer);
    },
  };
}
