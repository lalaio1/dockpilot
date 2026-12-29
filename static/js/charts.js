/* ==========================================================================
   DockPilot — gráficos SVG leves (sem bibliotecas e sem estilos inline não
   autorizados). Todas as funções retornam strings HTML confiáveis; dados
   dinâmicos são convertidos para números e textos são escapados.
   ========================================================================== */

import { escapeHtml } from "./ui.js";
import { formatBytes } from "./utils.js";

export const CHART_COLORS = {
  accent: "var(--accent)",
  green: "var(--green)",
  blue: "#5b9dff",
  purple: "#b18cff",
  amber: "var(--amber)",
  red: "var(--red)",
  cyan: "#43c6db",
  pink: "#f27d9d",
  slate: "#8b93a1",
};

function clampPercent(value, max = 100) {
  const n = Number(value);
  if (!Number.isFinite(n)) return 0;
  if (max <= 0) return 0;
  return Math.max(0, Math.min(100, (n / max) * 100));
}

function safeNumber(value, fallback = 0) {
  const n = Number(value);
  return Number.isFinite(n) ? n : fallback;
}

function fmtCompact(value) {
  const n = safeNumber(value);
  const abs = Math.abs(n);
  if (abs >= 1e9) return `${(n / 1e9).toFixed(1).replace(".", ",")}G`;
  if (abs >= 1e6) return `${(n / 1e6).toFixed(1).replace(".", ",")}M`;
  if (abs >= 1e3) return `${(n / 1e3).toFixed(abs >= 1e4 ? 0 : 1).replace(".", ",")}k`;
  return String(Math.round(n));
}

/**
 * Gráfico de linhas com área preenchida.
 * series: [{ name, color, values: number[] }]
 */
export function lineChart({
  series = [],
  labels = [],
  height = 190,
  width = 640,
  yMax = null,
  unit = "",
  yTicks = 4,
  format = "number",
  emptyText = "Coletando dados…",
}) {
  const safeSeries = series.map((item, index) => ({
    name: String(item.name || `Série ${index + 1}`),
    color: CHART_COLORS[item.color] || item.color || "var(--accent)",
    values: (Array.isArray(item.values) ? item.values : []).map((v) => Math.max(0, safeNumber(v))),
  }));
  const pointCount = Math.max(0, ...safeSeries.map((s) => s.values.length));
  if (!pointCount) {
    return `<div class="chart-empty"><span class="spinner spinner-sm"></span> ${escapeHtml(emptyText)}</div>`;
  }
  const pad = { top: 16, right: 16, bottom: 28, left: 48 };
  const innerW = Math.max(40, width - pad.left - pad.right);
  const innerH = Math.max(40, height - pad.top - pad.bottom);
  const dataMax = Math.max(1, ...safeSeries.flatMap((s) => s.values));
  const maxValue = yMax !== null && yMax !== undefined && Number(yMax) > 0
    ? Math.max(Number(yMax), dataMax * 0.0001)
    : niceCeil(dataMax);
  const tickCount = Math.max(2, Math.min(6, safeNumber(yTicks, 4)));
  const xAt = (index) => {
    if (pointCount <= 1) return pad.left + innerW;
    return pad.left + (innerW * index) / (pointCount - 1);
  };
  const yAt = (value) => pad.top + innerH - clampPercent(value, maxValue) / 100 * innerH;

  const gridLines = [];
  for (let i = 0; i <= tickCount; i += 1) {
    const ratio = i / tickCount;
    const y = pad.top + innerH - innerH * ratio;
    const tickValue = maxValue * ratio;
    let label;
    if (format === "bytes") label = formatBytes(tickValue);
    else if (unit === "%") label = `${Math.round(tickValue)}%`;
    else label = `${fmtCompact(tickValue)}${unit ? ` ${unit}` : ""}`;
    gridLines.push(`
      <line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${width - pad.right}" y2="${y.toFixed(1)}" class="chart-grid-line"/>
      <text x="${pad.left - 8}" y="${(y + 3.5).toFixed(1)}" text-anchor="end" class="chart-axis-text">${escapeHtml(label)}</text>
    `);
  }

  const xLabels = [];
  if (labels.length) {
    const step = Math.max(1, Math.ceil(pointCount / 6));
    const seen = new Set();
    const indices = [0];
    for (let i = step; i < pointCount - 1; i += step) indices.push(i);
    if (pointCount > 1) indices.push(pointCount - 1);
    for (const index of indices) {
      if (seen.has(index)) continue;
      seen.add(index);
      const x = xAt(index);
      const text = String(labels[index] ?? "");
      const anchor = pointCount === 1 || index === pointCount - 1 ? "end" : index === 0 ? "start" : "middle";
      xLabels.push(`<text x="${x.toFixed(1)}" y="${height - 8}" text-anchor="${anchor}" class="chart-axis-text">${escapeHtml(text)}</text>`);
    }
  }

  const paths = safeSeries.map((s, seriesIndex) => {
    const values = s.values;
    if (!values.length) return "";
    // Quando a série é menor que o total de pontos, alinha à direita (mais recente).
    const offset = pointCount - values.length;
    const pts = values.map((value, i) => [xAt(offset + i), yAt(value)]);
    let linePath = pts.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
    const baseY = pad.top + innerH;
    let areaPath;
    if (pts.length === 1) {
      // Um único ponto ainda não forma linha: desenha uma referência horizontal
      // até o ponto mais recente para o gráfico não parecer vazio.
      const [onlyX, onlyY] = pts[0];
      const startX = pad.left;
      linePath = `M${startX.toFixed(1)},${onlyY.toFixed(1)} L${onlyX.toFixed(1)},${onlyY.toFixed(1)}`;
      areaPath = `${linePath} L${onlyX.toFixed(1)},${baseY.toFixed(1)} L${startX.toFixed(1)},${baseY.toFixed(1)} Z`;
    } else {
      areaPath = `${linePath} L${pts[pts.length - 1][0].toFixed(1)},${baseY.toFixed(1)} L${pts[0][0].toFixed(1)},${baseY.toFixed(1)} Z`;
    }
    const [lastX, lastY] = pts[pts.length - 1];
    const gradId = `chart-grad-${seriesIndex}-${Math.random().toString(36).slice(2, 8)}`;
    return `
      <defs>
        <linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${escapeHtml(s.color)}" stop-opacity="0.28"/>
          <stop offset="100%" stop-color="${escapeHtml(s.color)}" stop-opacity="0"/>
        </linearGradient>
      </defs>
      <path d="${areaPath}" fill="url(#${gradId})" stroke="none"/>
      <path d="${linePath}" fill="none" stroke="${escapeHtml(s.color)}" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/>
      <circle cx="${lastX.toFixed(1)}" cy="${lastY.toFixed(1)}" r="3.6" fill="${escapeHtml(s.color)}" stroke="var(--panel-solid)" stroke-width="2"/>
    `;
  });

  const legend = safeSeries.length
    ? `<div class="chart-legend">${safeSeries.map((s) => {
        const last = s.values.length ? s.values[s.values.length - 1] : 0;
        const display = format === "bytes" ? formatBytes(last) : formatChartValue(last, unit);
        return `<span class="chart-legend-item"><i style="background:${escapeHtml(s.color)}"></i>${escapeHtml(s.name)} <strong>${escapeHtml(display)}</strong></span>`;
      }).join("")}</div>`
    : "";

  return `
    <div class="chart-block">
      <svg class="chart-svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="${escapeHtml(safeSeries.map((s) => s.name).join(", ") || "Gráfico")}" preserveAspectRatio="xMidYMid meet">
        ${gridLines.join("")}
        ${xLabels.join("")}
        ${paths.join("")}
      </svg>
      ${legend}
    </div>
  `;
}

function niceCeil(value) {
  const n = Math.max(1, safeNumber(value, 1));
  const exponent = Math.floor(Math.log10(n));
  const base = 10 ** exponent;
  const fraction = n / base;
  let niceFraction;
  if (fraction <= 1) niceFraction = 1;
  else if (fraction <= 2) niceFraction = 2;
  else if (fraction <= 5) niceFraction = 5;
  else niceFraction = 10;
  return niceFraction * base;
}

function formatChartValue(value, unit = "") {
  const n = safeNumber(value);
  const text = n >= 100 ? n.toFixed(0) : n >= 10 ? n.toFixed(1) : n.toFixed(2);
  return `${text.replace(".", ",")}${unit === "%" ? "%" : unit ? ` ${unit}` : ""}`;
}

/** Medidor circular (gauge) de 0 a 100%. */
export function gauge({
  value = 0,
  label = "",
  sub = "",
  color = "var(--accent)",
  size = 122,
  thickness = 11,
  display = null,
}) {
  const percent = Math.max(0, Math.min(100, safeNumber(value)));
  const radius = (size - thickness) / 2;
  const circumference = 2 * Math.PI * radius;
  const dash = (percent / 100) * circumference;
  const center = size / 2;
  const text = display !== null && display !== undefined ? display : `${Math.round(percent)}%`;
  return `
    <div class="gauge" role="img" aria-label="${escapeHtml(label)}: ${escapeHtml(text)}">
      <svg viewBox="0 0 ${size} ${size}" width="${size}" height="${size}" aria-hidden="true">
        <circle cx="${center}" cy="${center}" r="${radius}" fill="none" stroke="var(--border)" stroke-width="${thickness}"/>
        <circle cx="${center}" cy="${center}" r="${radius}" fill="none" stroke="${escapeHtml(color)}" stroke-width="${thickness}"
          stroke-linecap="round" stroke-dasharray="${dash.toFixed(2)} ${(circumference - dash).toFixed(2)}"
          transform="rotate(-90 ${center} ${center})" class="gauge-progress"/>
        <text x="${center}" y="${center + 4}" text-anchor="middle" class="gauge-value">${escapeHtml(text)}</text>
      </svg>
      <div class="gauge-label">${escapeHtml(label)}</div>
      ${sub ? `<div class="gauge-sub">${escapeHtml(sub)}</div>` : ""}
    </div>
  `;
}

/** Minigráfico de linha (sparkline) compacto. */
export function sparkline(values = [], { color = "var(--accent)", width = 120, height = 34, max = null } = {}) {
  const nums = (Array.isArray(values) ? values : []).map((v) => Math.max(0, safeNumber(v)));
  if (nums.length < 2) return `<svg class="sparkline" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" aria-hidden="true"></svg>`;
  const top = max !== null && max !== undefined && Number(max) > 0 ? Math.max(Number(max), ...nums) : Math.max(1, ...nums);
  const pad = 3;
  const stepX = (width - pad * 2) / (nums.length - 1);
  const pts = nums.map((v, i) => {
    const x = pad + stepX * i;
    const y = height - pad - (Math.min(v, top) / top) * (height - pad * 2);
    return [x, y];
  });
  const d = pts.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
  const last = pts[pts.length - 1];
  return `
    <svg class="sparkline" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" role="img" aria-label="Tendência recente">
      <path d="${d}" fill="none" stroke="${escapeHtml(color)}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
      <circle cx="${last[0].toFixed(1)}" cy="${last[1].toFixed(1)}" r="2.4" fill="${escapeHtml(color)}"/>
    </svg>`;
}

/** Barras horizontais em HTML (uso em distribuição de disco). */
export function barList(items = [], { max = null } = {}) {
  const list = Array.isArray(items) ? items : [];
  if (!list.length) return "";
  const top = max !== null && max !== undefined ? max : Math.max(1, ...list.map((i) => safeNumber(i.value)));
  return `<div class="bar-list">${list.map((item) => {
    const width = Math.max(2, clampPercent(safeNumber(item.value), top));
    const color = CHART_COLORS[item.color] || item.color || "var(--accent)";
    return `
      <div class="bar-row">
        <div class="bar-head"><span>${escapeHtml(item.label)}</span><strong>${escapeHtml(item.display ?? formatChartValue(item.value))}</strong></div>
        <div class="bar-track"><div class="bar-fill" style="width:${width.toFixed(1)}%;background:${escapeHtml(color)}"></div></div>
        ${item.sub ? `<div class="bar-sub">${escapeHtml(item.sub)}</div>` : ""}
      </div>`;
  }).join("")}</div>`;
}
