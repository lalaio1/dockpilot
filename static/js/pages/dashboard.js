/* ==========================================================================
   DockPilot — página Visão geral
   ========================================================================== */

import { api } from "../api.js";
import { appState } from "../state.js";
import { openTerminal } from "../terminal.js";
import {
  icon,
  escapeHtml,
  rawHtml,
  iconBadge,
  toast,
  toastApiError,
  setButtonLoading,
  emptyState,
  hasOpenOverlay,
} from "../ui.js";
import { formatBytes, parseDockerSize, parsePortChips, safeInt } from "../utils.js";
import { gauge, sparkline } from "../charts.js";

const DISK_META = {
  Images: { label: "Imagens", icon: "layers", color: "blue" },
  Containers: { label: "Containers", icon: "box", color: "green" },
  "Local Volumes": { label: "Volumes locais", icon: "hard-drive", color: "purple" },
  "Build Cache": { label: "Cache de build", icon: "zap", color: "amber" },
};

function reclaimableBytes(value) {
  return parseDockerSize(String(value || "").trim().split(/\s+/)[0]);
}

export async function dashboardPage(ctx) {
  const pageEl = document.createElement("div");
  pageEl.className = "page";
  ctx.view.replaceChildren(pageEl);

  let destroyed = false;
  let loading = false;
  let requestSeq = 0;
  let lastStats = null;
  const history = { cpu: [], mem: [], net: [] };

  pageEl.addEventListener("click", async (event) => {
    const target = event.target.closest("[data-action]");
    if (!target || !pageEl.contains(target)) return;
    const action = target.dataset.action;

    if (action === "refresh") {
      setButtonLoading(target, true, "Atualizando…");
      try {
        await ctx.refreshChrome();
        await loadData(false);
      } finally {
        setButtonLoading(target, false);
      }
      return;
    }

    if (action === "retry") {
      setButtonLoading(target, true, "Conectando…");
      try {
        await ctx.refreshChrome();
        await loadData(false);
      } finally {
        setButtonLoading(target, false);
      }
      return;
    }

    if (action === "terminal") {
      const name = target.dataset.name;
      openTerminal(name, {
        onChanged: async () => {
          try {
            await ctx.refreshChrome();
            await loadData(true);
          } catch { /* ignore */ }
        },
      });
      return;
    }

    if (action === "toggle") {
      const name = target.dataset.name;
      const nextAction = target.dataset.next;
      setButtonLoading(target, true);
      try {
        const response = await api.containers.action(name, nextAction);
        toast(response.message || "Ação concluída.", "success");
        await ctx.refreshChrome();
        await loadData(true);
      } catch (error) {
        setButtonLoading(target, false);
        toastApiError(error);
      }
    }

    if (action === "cleanup") {
      ctx.openCleanup({
        onDone: async () => {
          await loadData(true);
        },
      });
      return;
    }

    if (action === "backup") {
      setButtonLoading(target, true, "Exportando…");
      try {
        const filename = await api.system.downloadBackup();
        toast(`Backup exportado: ${filename}`, "success");
      } catch (error) {
        toastApiError(error);
      } finally {
        if (target.isConnected) setButtonLoading(target, false);
      }
    }
  });

  async function fetchData() {
    const [overviewResult, containersResult, imagesResult, statsResult] = await Promise.allSettled([
      api.system.overview(),
      api.containers.list(),
      api.images.list(),
      api.system.stats(),
    ]);
    const overview = overviewResult.status === "fulfilled" ? overviewResult.value : { connected: false, error: overviewResult.reason?.message || "Falha ao consultar o Docker." };
    const containers = containersResult.status === "fulfilled" ? containersResult.value : [];
    const images = imagesResult.status === "fulfilled" ? imagesResult.value : [];
    const stats = statsResult.status === "fulfilled" ? statsResult.value : null;
    return {
      overview,
      containers,
      images,
      stats,
      containersError: containersResult.status === "rejected" ? containersResult.reason : null,
    };
  }

  function updateHistory(sample) {
    history.cpu.push(sample.cpuPct);
    history.mem.push(sample.memPct);
    history.net.push(sample.netRx + sample.netTx);
    for (const key of ["cpu", "mem", "net"]) {
      if (history[key].length > 24) history[key].splice(0, history[key].length - 24);
    }
  }

  function resourceSummaryHtml(connected, info, stats) {
    if (!connected) return "";
    if (!stats) {
      return `
        <section class="dash-resources card card-pad" aria-label="Resumo de recursos">
          <div class="section-head section-head-flush">
            <div>
              <h2>${icon("activity", 16)} Resumo de recursos</h2>
              <p>Consumo atual dos containers em execução.</p>
            </div>
            <a href="#/monitor" class="btn btn-secondary btn-sm">${icon("monitor", 15)} Abrir monitoramento</a>
          </div>
          <div class="empty" style="padding:24px 16px">
            <p style="margin:0">Métricas de recursos indisponíveis no momento. Os gráficos serão atualizados quando a coleta responder.</p>
          </div>
        </section>`;
    }
    const host = stats.host || {};
    const rows = Array.isArray(stats.containers) ? stats.containers : [];
    const cpus = Math.max(1, safeInt(host.cpus, safeInt(info.cpus, 1)));
    const memoryTotal = Math.max(1, safeInt(host.memory_total, safeInt(info.memory_total, 1)));
    const cpuSum = rows.reduce((sum, c) => sum + (Number(c.cpu_percent) || 0), 0);
    const memUsed = rows.reduce((sum, c) => sum + (Number(c.mem_used) || 0), 0);
    const netRx = rows.reduce((sum, c) => sum + (Number(c.net_rx) || 0), 0);
    const netTx = rows.reduce((sum, c) => sum + (Number(c.net_tx) || 0), 0);
    const pids = rows.reduce((sum, c) => sum + safeInt(c.pids, 0), 0);
    const sample = {
      cpuPct: Math.max(0, Math.min(100, cpuSum / cpus)),
      memPct: Math.max(0, Math.min(100, (memUsed / memoryTotal) * 100)),
      netRx,
      netTx,
    };
    updateHistory(sample);
    lastStats = stats;
    const topCpu = [...rows].sort((a, b) => (Number(b.cpu_percent) || 0) - (Number(a.cpu_percent) || 0))[0];
    const topCpuText = topCpu && Number(topCpu.cpu_percent) > 0
      ? `Maior consumo: ${escapeHtml(topCpu.name)} (${Number(topCpu.cpu_percent).toFixed(1).replace(".", ",")}%)`
      : "Nenhum container consumindo CPU agora";

    return `
      <section class="dash-resources card card-pad" aria-label="Resumo de recursos">
        <div class="section-head section-head-flush">
          <div>
            <h2>${icon("activity", 16)} Resumo de recursos</h2>
            <p>Consumo atual dos containers em execução (${escapeHtml(rows.length)} monitorado(s)).</p>
          </div>
          <a href="#/monitor" class="btn btn-secondary btn-sm">${icon("monitor", 15)} Abrir monitoramento</a>
        </div>
        <div class="resource-grid">
          <div class="resource-tile">
            ${gauge({ value: sample.cpuPct, label: "CPU do host", sub: `${cpus} CPU(s) · ${cpuSum.toFixed(1).replace(".", ",")}% somado`, color: "var(--accent)", size: 92, thickness: 9 })}
            <div class="resource-spark">${sparkline(history.cpu, { color: "var(--accent)", width: 112, height: 30, max: 100 })}<span>${escapeHtml(topCpuText)}</span></div>
          </div>
          <div class="resource-tile">
            ${gauge({ value: sample.memPct, label: "Memória", sub: `${formatBytes(memUsed)} de ${formatBytes(memoryTotal)}`, color: "var(--purple)", size: 92, thickness: 9 })}
            <div class="resource-spark">${sparkline(history.mem, { color: "var(--purple)", width: 112, height: 30, max: 100 })}<span>Uso de memória pelos containers</span></div>
          </div>
          <div class="resource-tile resource-tile-wide">
            <div class="resource-tile-head">
              <div class="stat-icon blue">${icon("wifi", 17)}</div>
              <div><span>Tráfego de rede</span><strong>${escapeHtml(formatBytes(netRx + netTx))}</strong></div>
            </div>
            ${sparkline(history.net, { color: "var(--cyan)", width: 190, height: 38 })}
            <div class="resource-split"><span>${icon("arrow-down", 12)} ${escapeHtml(formatBytes(netRx))}</span><span>${icon("arrow-up", 12)} ${escapeHtml(formatBytes(netTx))}</span></div>
          </div>
          <div class="resource-tile resource-tile-wide">
            <div class="resource-tile-head">
              <div class="stat-icon amber">${icon("cpu", 17)}</div>
              <div><span>Processos (PIDs)</span><strong>${escapeHtml(pids)}</strong></div>
            </div>
            <div class="resource-bars">
              ${[...rows].sort((a, b) => (Number(b.cpu_percent) || 0) - (Number(a.cpu_percent) || 0)).slice(0, 3).map((c) => {
                const pct = Math.max(0, Math.min(100, Number(c.cpu_percent) || 0));
                return `<div class="resource-bar-row"><span class="truncate" title="${escapeHtml(c.name)}">${escapeHtml(c.name || "?")}</span><div class="meter-track"><div class="meter-fill" style="width:${pct.toFixed(1)}%"></div></div><span class="mono">${pct.toFixed(1).replace(".", ",")}%</span></div>`;
              }).join("") || `<span class="hint">Sem containers em execução para detalhar.</span>`}
            </div>
          </div>
        </div>
      </section>`;
  }

  function render(overview, containers, images, stats) {
    if (overview?.connected) appState.overview = overview;
    const connected = Boolean(overview?.connected);
    const info = overview?.info || {};
    const version = overview?.version || {};
    const disk = overview?.disk_usage || [];
    const running = safeInt(info.containers_running, containers.filter((c) => c.state === "running").length);
    const paused = safeInt(info.containers_paused, 0);
    const stopped = safeInt(info.containers_stopped, containers.filter((c) => c.state === "exited" || c.state === "created").length);
    const totalContainers = safeInt(info.containers, containers.length);
    const totalImages = safeInt(info.images, images.length);
    const dangling = images.filter((i) => i.dangling).length;
    const cpus = safeInt(info.cpus, null);
    const cpusLabel = cpus !== null && cpus > 0 ? String(cpus) : "?";
    const diskTotal = disk.reduce((sum, item) => sum + parseDockerSize(item.size), 0);
    const reclaimable = disk.reduce((sum, item) => sum + reclaimableBytes(item.reclaimable), 0);
    const maxDisk = Math.max(...disk.map((item) => parseDockerSize(item.size)), 1);
    const recent = containers.slice(0, 6);

    const hero = connected
      ? `
        <section class="hero">
          <div class="hero-content">
            <div class="hero-status"><span class="event-dot green"></span> Docker Engine operacional</div>
            <h1 class="hero-title">Seu Docker, <span class="grad">sob controle.</span></h1>
            <p class="hero-text">Gerencie containers, imagens e redes em um só lugar — com terminal integrado e comandos de inicialização que preparam o ambiente a cada nova sessão.</p>
            <div class="hero-actions">
              <a href="#/containers/new" class="btn btn-primary">${icon("plus", 16)} Criar container</a>
              <a href="#/containers" class="btn btn-secondary">${icon("terminal", 16)} Abrir containers</a>
              <a href="#/images" class="btn btn-ghost">${icon("layers", 16)} Ver imagens</a>
            </div>
          </div>
          <div class="hero-art" aria-hidden="true">
            <div class="hero-orb">${icon("ship", 72)}</div>
            <div class="hero-float f1">${icon("activity", 14)} ${escapeHtml(running)} em execução</div>
            <div class="hero-float f2">${icon("zap", 14)} init commands</div>
            <div class="hero-float f3">${icon("layers", 14)} ${escapeHtml(totalImages)} imagem(ns)</div>
          </div>
        </section>
      `
      : `
        <section class="hero">
          <div class="hero-content">
            <div class="hero-status offline"><span class="event-dot red"></span> Docker indisponível</div>
            <h1 class="hero-title">Não foi possível falar com o <span class="grad">Docker.</span></h1>
            <p class="hero-text">${escapeHtml(overview?.error || "O daemon do Docker não respondeu.")} ${overview?.hint ? `<br>${escapeHtml(overview.hint)}` : ""}</p>
            <div class="hero-actions">
              <button type="button" class="btn btn-primary" data-action="retry">${icon("refresh-cw", 16)} Tentar novamente</button>
              <a href="#/settings" class="btn btn-secondary">${icon("settings", 16)} Abrir configurações</a>
            </div>
          </div>
          <div class="hero-art" aria-hidden="true">
            <div class="hero-orb" style="opacity:.55">${icon("ship", 72)}</div>
            <div class="hero-float f1" style="color:#f3a398">${icon("alert-triangle", 14)} daemon offline</div>
          </div>
        </section>
      `;

    const statsHtml = `
      <section class="stats-grid">
        <article class="stat-card">
          <div class="stat-icon green">${icon("play", 18)}</div>
          <div class="stat-info">
            <div class="stat-label">Containers em execução</div>
            <div class="stat-value">${connected ? escapeHtml(running) : "—"}</div>
            <div class="stat-note">${paused ? `${escapeHtml(paused)} pausado(s) · ` : ""}${escapeHtml(stopped)} parado(s)</div>
          </div>
        </article>
        <article class="stat-card">
          <div class="stat-icon slate">${icon("stop", 17)}</div>
          <div class="stat-info">
            <div class="stat-label">Containers parados</div>
            <div class="stat-value">${connected ? escapeHtml(stopped) : "—"}</div>
            <div class="stat-note">${escapeHtml(totalContainers)} container(s) no total</div>
          </div>
        </article>
        <article class="stat-card">
          <div class="stat-icon blue">${icon("layers", 18)}</div>
          <div class="stat-info">
            <div class="stat-label">Imagens locais</div>
            <div class="stat-value">${connected ? escapeHtml(totalImages) : "—"}</div>
            <div class="stat-note">${dangling ? `${escapeHtml(dangling)} sem tag (dangling)` : "Todas com tag"}</div>
          </div>
        </article>
        <article class="stat-card">
          <div class="stat-icon purple">${icon("hard-drive", 18)}</div>
          <div class="stat-info">
            <div class="stat-label">Uso em disco</div>
            <div class="stat-value">${connected ? formatBytes(diskTotal) : "—"}</div>
            <div class="stat-note">${reclaimable > 0 ? `${formatBytes(reclaimable)} recuperáveis` : "Nada a recuperar"}</div>
          </div>
        </article>
      </section>
    `;

    const recentHtml = recent.length
      ? `<div class="recent-list">
          ${recent
            .map((c) => {
              const isRunning = c.state === "running";
              const isPaused = c.state === "paused";
              const toggleNext = isRunning ? "stop" : isPaused ? "unpause" : "start";
              const toggleTitle = isRunning ? "Parar container" : isPaused ? "Retomar container" : "Iniciar container";
              const toggleClass = isRunning ? "danger" : isPaused ? "accent" : "success";
              const chips = parsePortChips(c.ports).slice(0, 2);
              return `
                <div class="recent-item">
                  <div class="avatar ${isRunning ? "avatar-running" : c.state === "paused" ? "avatar-paused" : ""}">${icon("box", 18)}</div>
                  <div class="recent-main">
                    <div class="recent-name">
                      <a class="name-link" href="#/containers?open=${encodeURIComponent(c.name)}" title="Abrir detalhes de ${escapeHtml(c.name)}">${escapeHtml(c.name)}</a>
                      ${iconBadge(c.state)}
                      ${safeInt(c.terminal_commands, 0) > 0 ? `<span class="badge badge-purple" title="Comandos de inicialização do terminal">${icon("zap", 11)} ${escapeHtml(safeInt(c.terminal_commands, 0))}</span>` : ""}
                    </div>
                    <div class="recent-meta">
                      ${escapeHtml(c.image)}${chips.length ? ` · ${chips.map((p) => `<span class="mono">${escapeHtml(p)}</span>`).join(" · ")}` : ""}
                    </div>
                  </div>
                  <div class="actions-inline">
                    ${isRunning
                      ? `<button type="button" class="btn-icon btn-icon-sm accent" data-action="terminal" data-name="${escapeHtml(c.name)}" title="Abrir terminal">${icon("terminal", 15)}</button>`
                      : ""}
                    <button type="button" class="btn-icon btn-icon-sm ${toggleClass}" data-action="toggle" data-name="${escapeHtml(c.name)}" data-next="${toggleNext}" title="${toggleTitle}">${icon(isRunning ? "stop" : "play", 14)}</button>
                  </div>
                </div>
              `;
            })
            .join("")}
        </div>`
      : emptyState({
          iconName: "box",
          title: connected ? "Nenhum container ainda" : "Aguardando o Docker",
          text: connected
            ? "Crie seu primeiro container escolhendo imagem, portas, volumes e os comandos que preparam o terminal."
            : "Assim que o daemon do Docker estiver acessível, seus containers aparecerão aqui.",
          actionHtml: connected ? rawHtml(`<a href="#/containers/new" class="btn btn-primary">${icon("plus", 16)} Criar container</a>`) : "",
        });

    const diskHtml = disk.length
      ? `<div class="disk-list">
          ${disk
            .map((item) => {
              const meta = DISK_META[item.type] || { label: item.type, icon: "hard-drive", color: "blue" };
              const totalCount = safeInt(item.total_count, 0);
              const activeCount = safeInt(item.active, 0);
              const rawWidth = Math.round((parseDockerSize(item.size) / maxDisk) * 100);
              const width = Number.isFinite(rawWidth) ? Math.max(3, Math.min(100, rawWidth)) : 3;
              return `
                <div class="disk-item">
                  <div class="disk-head">
                    <div class="disk-type">${icon(meta.icon, 15)} ${escapeHtml(meta.label)} <span class="disk-count">${escapeHtml(totalCount)} item(ns) · ${escapeHtml(activeCount)} ativo(s)</span></div>
                    <div class="disk-size">${escapeHtml(item.size)}</div>
                  </div>
                  <div class="disk-bar"><div class="disk-fill ${escapeHtml(meta.color)}" style="width:${escapeHtml(width)}%"></div></div>
                  <div class="disk-sub">Recuperável: ${escapeHtml(item.reclaimable)}</div>
                </div>
              `;
            })
            .join("")}
        </div>`
      : `<div class="empty" style="padding:32px 20px"><p style="margin:0">Sem dados de uso de disco.</p></div>`;

    const serverInfo = connected
      ? `
        <div class="info-list">
          <div class="info-row"><span class="label">Host</span><span class="value">${escapeHtml(info.name || "—")}</span></div>
          <div class="info-row"><span class="label">Docker Engine</span><span class="value">${escapeHtml(version.server_version || info.server_version || "—")} ${version.api_version ? `<span class="dim">· API ${escapeHtml(version.api_version)}</span>` : ""}</span></div>
          <div class="info-row"><span class="label">Sistema operacional</span><span class="value">${escapeHtml(info.operating_system || "—")}</span></div>
          <div class="info-row"><span class="label">Kernel</span><span class="value mono" style="font-size:11.5px">${escapeHtml(info.kernel_version || "—")}</span></div>
          <div class="info-row"><span class="label">Plataforma</span><span class="value">${escapeHtml(info.architecture || "—")} · ${escapeHtml(info.os_type || "linux")}</span></div>
          <div class="info-row"><span class="label">Recursos</span><span class="value">${escapeHtml(cpusLabel)} CPUs · ${escapeHtml(formatBytes(info.memory_total))} RAM</span></div>
          <div class="info-row"><span class="label">Storage driver</span><span class="value">${escapeHtml(info.driver || "—")}</span></div>
          <div class="info-row"><span class="label">Runtime padrão</span><span class="value">${escapeHtml(info.default_runtime || "—")}</span></div>
          <div class="info-row"><span class="label">Cgroup</span><span class="value">v${escapeHtml(info.cgroup_version || "?")} · ${escapeHtml(info.cgroup_driver || "—")}</span></div>
          <div class="info-row"><span class="label">Docker Root Dir</span><span class="value mono" style="font-size:11.5px">${escapeHtml(info.docker_root_dir || "—")}</span></div>
        </div>
      `
      : `<div class="empty" style="padding:32px 20px"><p style="margin:0">Informações indisponíveis enquanto o Docker estiver offline.</p></div>`;

    pageEl.innerHTML = `
      <div class="page-head">
        <div class="page-head-main">
          <div class="eyebrow">Painel de controle</div>
          <h1 class="page-title">Visão geral</h1>
          <p class="page-sub">Acompanhe o ambiente Docker e acesse rapidamente o que importa.</p>
        </div>
        <div class="page-actions">
          <button type="button" class="btn btn-secondary" data-action="refresh">${icon("refresh-cw", 16)} Atualizar</button>
          <a href="#/containers/new" class="btn btn-primary">${icon("plus", 16)} Novo container</a>
        </div>
      </div>
      ${hero}
      ${statsHtml}
      ${resourceSummaryHtml(connected, info, stats)}
      <section class="shortcut-grid" aria-label="Atalhos rápidos">
        <a href="#/monitor" class="shortcut-card">
          <span class="shortcut-icon accent">${icon("monitor", 18)}</span>
          <span><strong>Monitoramento</strong><small>Gráficos de CPU, memória e rede</small></span>
          ${icon("arrow-right", 15)}
        </a>
        <button type="button" class="shortcut-card" data-action="cleanup" ${connected ? "" : "disabled"}>
          <span class="shortcut-icon amber">${icon("eraser", 18)}</span>
          <span><strong>Limpar recursos</strong><small>Pré-visualize e remova o que está sem uso</small></span>
          ${icon("arrow-right", 15)}
        </button>
        <button type="button" class="shortcut-card" data-action="backup">
          <span class="shortcut-icon green">${icon("download", 18)}</span>
          <span><strong>Exportar backup</strong><small>Baixe preferências e perfis em JSON</small></span>
          ${icon("arrow-right", 15)}
        </button>
        <a href="#/help" class="shortcut-card">
          <span class="shortcut-icon blue">${icon("help-circle", 18)}</span>
          <span><strong>Ajuda e guia rápido</strong><small>Primeros passos, conceitos e atalhos</small></span>
          ${icon("arrow-right", 15)}
        </a>
      </section>
      <div class="dash-grid">
        <div class="dash-col">
          <section class="card">
            <div class="section-head">
              <div>
                <h2>Containers</h2>
                <p>${recent.length ? "Os primeiros da sua lista, com ações rápidas." : "Seus containers aparecerão aqui."}</p>
              </div>
              <a href="#/containers" class="btn btn-ghost btn-sm">Ver todos ${icon("arrow-right", 14)}</a>
            </div>
            ${recentHtml}
          </section>
          <section class="card">
            <div class="section-head">
              <div>
                <h2>Informações do servidor</h2>
                <p>Detalhes do daemon conectado a este DockPilot.</p>
              </div>
            </div>
            ${serverInfo}
          </section>
        </div>
        <div class="dash-col">
          <section class="card">
            <div class="section-head">
              <div>
                <h2>Uso de disco</h2>
                <p>Distribuição por tipo de recurso (docker system df).</p>
              </div>
            </div>
            ${diskHtml}
          </section>
          <section class="card card-pad tip-card">
            <div class="tip-eyebrow">${icon("zap", 14)} Dica do DockPilot</div>
            <h2 class="tip-title">Containers efêmeros sem dor de cabeça</h2>
            <p class="tip-text">Configure <strong>comandos de inicialização</strong> no perfil do container. Toda vez que você abrir o terminal, eles são executados automaticamente — reinstalando pacotes, criando aliases ou preparando o diretório de trabalho.</p>
            <a href="#/containers" class="btn btn-secondary btn-sm tip-action">${icon("terminal", 14)} Escolher um container</a>
          </section>
        </div>
      </div>
    `;
  }

  async function loadData(silent = false, { deferIfOverlay = false } = {}) {
    const seq = ++requestSeq;
    if (!silent) {
      pageEl.innerHTML = `
        <div class="page-head">
          <div class="page-head-main">
            <div class="eyebrow">Painel de controle</div>
            <h1 class="page-title">Visão geral</h1>
            <p class="page-sub">Acompanhe o ambiente Docker e acesse rapidamente o que importa.</p>
          </div>
        </div>
        <div class="loading-block"><span class="spinner"></span> Consultando o Docker…</div>
      `;
    }
    try {
      const data = await fetchData();
      if (destroyed || seq !== requestSeq || !ctx.isCurrent()) return;
      if (deferIfOverlay && hasOpenOverlay()) return false;
      render(data.overview, data.containers, data.images, data.stats);
      if (!silent && data.containersError && !data.overview?.connected) {
        // O hero offline já explica o problema; nenhum toast necessário.
      }
      return true;
    } catch (error) {
      if (destroyed || seq !== requestSeq || !ctx.isCurrent()) return;
      if (!silent) {
        pageEl.innerHTML = `<div class="alert alert-error">${icon("x-circle", 17)}<div class="alert-body"><strong>Não foi possível carregar a visão geral.</strong><div class="mt-8">${escapeHtml(error?.message || "Erro desconhecido.")}</div></div></div>`;
      }
    }
  }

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
    },
  };
}
