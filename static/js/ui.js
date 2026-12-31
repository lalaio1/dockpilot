/* ==========================================================================
   DockPilot — componentes de interface reutilizáveis (ícones, toasts, modais…)
   ========================================================================== */

const ICONS = {
  dashboard: '<rect width="7" height="9" x="3" y="3" rx="1"/><rect width="7" height="5" x="14" y="3" rx="1"/><rect width="7" height="9" x="14" y="12" rx="1"/><rect width="7" height="5" x="3" y="16" rx="1"/>',
  box: '<path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/>',
  layers: '<path d="M12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83Z"/><path d="m22 17.65-9.17 4.16a2 2 0 0 1-1.66 0L2 17.65"/><path d="m22 12.65-9.17 4.16a2 2 0 0 1-1.66 0L2 12.65"/>',
  'hard-drive': '<line x1="22" x2="2" y1="12" y2="12"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/><line x1="6" x2="6.01" y1="16" y2="16"/><line x1="10" x2="10.01" y1="16" y2="16"/>',
  network: '<rect x="16" y="16" width="6" height="6" rx="1"/><rect x="2" y="16" width="6" height="6" rx="1"/><rect x="9" y="2" width="6" height="6" rx="1"/><path d="M5 16v-3a1 1 0 0 1 1-1h12a1 1 0 0 1 1 1v3"/><path d="M12 12V8"/>',
  settings: '<path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"/><circle cx="12" cy="12" r="3"/>',
  terminal: '<polyline points="4 17 10 11 4 5"/><line x1="12" x2="20" y1="19" y2="19"/>',
  play: '<polygon points="6 3 20 12 6 21 6 3" fill="currentColor" stroke="none"/>',
  stop: '<rect width="13" height="13" x="5.5" y="5.5" rx="2" fill="currentColor" stroke="none"/>',
  'rotate-cw': '<path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/>',
  'rotate-ccw': '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/>',
  pause: '<rect x="14" y="4" width="4" height="16" rx="1" fill="currentColor" stroke="none"/><rect x="6" y="4" width="4" height="16" rx="1" fill="currentColor" stroke="none"/>',
  trash: '<path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/><line x1="10" x2="10" y1="11" y2="17"/><line x1="14" x2="14" y1="11" y2="17"/>',
  ellipsis: '<circle cx="12" cy="12" r="1.4" fill="currentColor" stroke="none"/><circle cx="19" cy="12" r="1.4" fill="currentColor" stroke="none"/><circle cx="5" cy="12" r="1.4" fill="currentColor" stroke="none"/>',
  x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  search: '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
  plus: '<path d="M5 12h14"/><path d="M12 5v14"/>',
  minus: '<path d="M5 12h14"/>',
  'refresh-cw': '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>',
  download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" x2="12" y1="15" y2="3"/>',
  upload: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" x2="12" y1="3" y2="15"/>',
  wrench: '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>',
  tag: '<path d="M12.586 2.586A2 2 0 0 0 11.172 2H4a2 2 0 0 0-2 2v7.172a2 2 0 0 0 .586 1.414l8.704 8.704a2.426 2.426 0 0 0 3.42 0l6.58-6.58a2.426 2.426 0 0 0 0-3.42z"/><circle cx="7.5" cy="7.5" r=".8" fill="currentColor"/>',
  info: '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/>',
  copy: '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>',
  check: '<path d="M20 6 9 17l-5-5"/>',
  'check-circle': '<circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/>',
  'x-circle': '<circle cx="12" cy="12" r="10"/><path d="m15 9-6 6"/><path d="m9 9 6 6"/>',
  'alert-triangle': '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
  'arrow-left': '<path d="m12 19-7-7 7-7"/><path d="M19 12H5"/>',
  'arrow-right': '<path d="M5 12h14"/><path d="m12 5 7 7-7 7"/>',
  save: '<path d="M15.2 3a2 2 0 0 1 1.4.6l3.8 3.8a2 2 0 0 1 .6 1.4V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z"/><path d="M17 21v-7a1 1 0 0 0-1-1H8a1 1 0 0 0-1 1v7"/><path d="M7 3v4a1 1 0 0 0 1 1h7"/>',
  'file-text': '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>',
  braces: '<path d="M8 3H7a2 2 0 0 0-2 2v5a2 2 0 0 1-2 2 2 2 0 0 1 2 2v5c0 1.1.9 2 2 2h1"/><path d="M16 21h1a2 2 0 0 0 2-2v-5c0-1.1.9-2 2-2a2 2 0 0 1-2-2V5a2 2 0 0 0-2-2h-1"/>',
  eye: '<path d="M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0"/><circle cx="12" cy="12" r="3"/>',
  'eye-off': '<path d="M10.733 5.076a10.744 10.744 0 0 1 11.205 6.575 1 1 0 0 1 0 .696 10.747 10.747 0 0 1-1.444 2.49"/><path d="M14.084 14.158a3 3 0 0 1-4.242-4.242"/><path d="M17.479 17.499a10.75 10.75 0 0 1-15.417-5.151 1 1 0 0 1 0-.696 10.75 10.75 0 0 1 4.446-5.143"/><path d="m2 2 20 20"/>',
  'chevron-right': '<path d="m9 18 6-6-6-6"/>',
  'chevron-down': '<path d="m6 9 6 6 6-6"/>',
  cpu: '<rect width="16" height="16" x="4" y="4" rx="2"/><rect width="6" height="6" x="9" y="9" rx="1"/><path d="M15 2v2"/><path d="M15 20v2"/><path d="M2 15h2"/><path d="M2 9h2"/><path d="M20 15h2"/><path d="M20 9h2"/><path d="M9 2v2"/><path d="M9 20v2"/>',
  activity: '<path d="M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2"/>',
  globe: '<circle cx="12" cy="12" r="10"/><path d="M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20"/><path d="M2 12h20"/>',
  shield: '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/>',
  folder: '<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>',
  clock: '<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>',
  pencil: '<path d="M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z"/><path d="m15 5 4 4"/>',
  ship: '<path d="M2 21c.6.5 1.2 1 2.5 1 2.5 0 2.5-2 5-2 1.3 0 1.9.5 2.5 1 .6.5 1.2 1 2.5 1 2.5 0 2.5-2 5-2 1.3 0 1.9.5 2.5 1"/><path d="M19.38 20A11.6 11.6 0 0 0 21 14l-9-4-9 4c0 2.9.94 5.34 2.81 7.76"/><path d="M19 13V7a2 2 0 0 0-2-2H7a2 2 0 0 0-2 2v6"/><path d="M19 10h3a2 2 0 0 1 2 2v3"/>',
  menu: '<line x1="4" x2="20" y1="6" y2="6"/><line x1="4" x2="20" y1="12" y2="12"/><line x1="4" x2="20" y1="18" y2="18"/>',
  rocket: '<path d="M4.5 16.5c-1.5 1.26-2 5-2 5s3.74-.5 5-2c.71-.84.7-2.13-.09-2.91a2.18 2.18 0 0 0-2.91-.09z"/><path d="m12 15-3-3a22 22 0 0 1 2-3.95A12.88 12.88 0 0 1 22 2c0 2.72-.78 7.5-6 11a22.35 22.35 0 0 1-4 2z"/><path d="M9 12H4s.55-3.03 2-4c1.62-1.08 5 0 5 0"/><path d="M12 15v5s3.03-.55 4-2c1.08-1.62 0-5 0-5"/>',
  zap: '<path d="M4 14a1 1 0 0 1-.78-1.63l9.9-10.2a.5.5 0 0 1 .86.46l-1.92 6.02A1 1 0 0 0 13 10h7a1 1 0 0 1 .78 1.63l-9.9 10.2a.5.5 0 0 1-.86-.46l1.92-6.02A1 1 0 0 0 11 14z"/>',
  eraser: '<path d="m7 21-4.3-4.3c-1-1-1-2.5 0-3.4l9.6-9.6c1-1 2.5-1 3.4 0l5.6 5.6c1 1 1 2.5 0 3.4L13 21"/><path d="M22 21H7"/><path d="m5 11 9 9"/>',
  'list-filter': '<path d="M3 6h18"/><path d="M7 12h10"/><path d="M10 18h4"/>',
  command: '<path d="M15 6v12a3 3 0 1 0 3-3H6a3 3 0 1 0 3 3V6a3 3 0 1 0-3 3h12a3 3 0 1 0-3-3"/>',
  'hard-link': '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>',
  monitor: '<rect width="20" height="14" x="2" y="3" rx="2"/><line x1="8" x2="16" y1="21" y2="21"/><line x1="12" x2="12" y1="17" y2="21"/>',
  'help-circle': '<circle cx="12" cy="12" r="10"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><path d="M12 17h.01"/>',
  'book-open': '<path d="M12 7v14"/><path d="M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z"/>',
  keyboard: '<path d="M10 8h.01"/><path d="M12 12h.01"/><path d="M14 8h.01"/><path d="M16 12h.01"/><path d="M18 8h.01"/><path d="M6 8h.01"/><path d="M7 16h10"/><path d="M8 12h.01"/><rect width="20" height="16" x="2" y="4" rx="2"/>',
  gauge: '<path d="m12 14 4-4"/><path d="M3.34 19a10 10 0 1 1 17.32 0"/>',
  'pie-chart': '<path d="M21 12c.552 0 1.005-.449.95-.998a10 10 0 0 0-8.953-8.951c-.55-.055-.998.398-.998.95v8a1 1 0 0 0 1 1z"/><path d="M21.21 15.89A10 10 0 1 1 8 2.83"/>',
  filter: '<polygon points="22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3"/>',
  'arrow-up': '<path d="m5 12 7-7 7 7"/><path d="M12 19V5"/>',
  'arrow-down': '<path d="M12 5v14"/><path d="m19 12-7 7-7-7"/>',
  'chevron-up': '<path d="m18 15-6-6-6 6"/>',
  'corner-down-left': '<polyline points="9 10 4 15 9 20"/><path d="M20 4v7a4 4 0 0 1-4 4H4"/>',
  sparkles: '<path d="M9.937 15.5A2 2 0 0 0 8.5 14.063l-6.135-1.582a.5.5 0 0 1 0-.962L8.5 9.936A2 2 0 0 0 9.937 8.5l1.582-6.135a.5.5 0 0 1 .963 0L14.063 8.5A2 2 0 0 0 15.5 9.937l6.135 1.581a.5.5 0 0 1 0 .964L15.5 14.063a2 2 0 0 0-1.437 1.437l-1.582 6.135a.5.5 0 0 1-.963 0z"/>',
  'shield-check': '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/><path d="m9 12 2 2 4-4"/>',
  database: '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5V19A9 3 0 0 0 21 19V5"/><path d="M3 12A9 3 0 0 0 21 12"/>',
  history: '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l4 2"/>',
  list: '<path d="M3 12h.01"/><path d="M3 18h.01"/><path d="M3 6h.01"/><path d="M8 12h13"/><path d="M8 18h13"/><path d="M8 6h13"/>',
  sliders: '<line x1="4" x2="4" y1="21" y2="14"/><line x1="4" x2="4" y1="10" y2="3"/><line x1="12" x2="12" y1="21" y2="12"/><line x1="12" x2="12" y1="8" y2="3"/><line x1="20" x2="20" y1="21" y2="16"/><line x1="20" x2="20" y1="12" y2="3"/><line x1="2" x2="6" y1="14" y2="14"/><line x1="10" x2="14" y1="8" y2="8"/><line x1="18" x2="22" y1="16" y2="16"/>',
  'external-link': '<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
  wifi: '<path d="M12 20h.01"/><path d="M2 8.82a15 15 0 0 1 20 0"/><path d="M5 12.859a10 10 0 0 1 14 0"/><path d="M8.5 16.429a5 5 0 0 1 7 0"/>',
  image: '<rect width="18" height="18" x="3" y="3" rx="2" ry="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21"/>',
};

export function icon(name, size = 18, className = "") {
  const body = ICONS[name] || ICONS.info;
  const cls = className ? ` class="${escapeHtml(className)}"` : "";
  return `<svg${cls} xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;
}

export function escapeHtml(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

const RAW_HTML = Symbol("rawHtml");

/** Marca explicitamente um trecho de HTML confiável montado pelo próprio app. */
export function rawHtml(value) {
  return { [RAW_HTML]: true, value: String(value ?? "") };
}

/** Escapa por padrão; só renderiza HTML cru quando envolvido em rawHtml(). */
export function trustedHtml(value) {
  if (value && typeof value === "object" && value[RAW_HTML]) return value.value;
  return escapeHtml(value);
}

/** Define conteúdo de um elemento aceitando Node, rawHtml() ou texto simples. */
export function setSafeHtml(element, value) {
  if (!element) return;
  if (value instanceof Node) {
    element.replaceChildren(value);
    return;
  }
  if (value && typeof value === "object" && value[RAW_HTML]) {
    element.innerHTML = value.value;
    return;
  }
  element.textContent = value === null || value === undefined ? "" : String(value);
}

export function iconBadge(state) {
  const map = {
    running: ["badge-running", "Em execução"],
    exited: ["badge-exited", "Parado"],
    paused: ["badge-paused", "Pausado"],
    created: ["badge-created", "Criado"],
    restarting: ["badge-restarting", "Reiniciando"],
    removing: ["badge-dead", "Removendo"],
    dead: ["badge-dead", "Morto"],
  };
  const [cls, label] = map[state] || ["badge-slate", state || "Desconhecido"];
  return `<span class="badge ${cls}"><span class="dot"></span>${escapeHtml(label)}</span>`;
}

/* --------------------------------------------------------------------------
   Scroll lock
   -------------------------------------------------------------------------- */
let scrollLocks = 0;

export function lockScroll() {
  scrollLocks += 1;
  document.body.style.overflow = "hidden";
}

export function unlockScroll() {
  scrollLocks = Math.max(0, scrollLocks - 1);
  if (scrollLocks === 0) document.body.style.overflow = "";
}

/* --------------------------------------------------------------------------
   Toasts
   -------------------------------------------------------------------------- */
const TOAST_ICONS = {
  success: "check-circle",
  error: "x-circle",
  warning: "alert-triangle",
  info: "info",
};

export function toast(message, type = "info", options = {}) {
  const root = document.getElementById("toast-root");
  if (!root) return;
  const { hint = "", duration = type === "error" ? 7000 : 4200 } = options;
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.setAttribute("role", type === "error" ? "alert" : "status");
  el.innerHTML = `
    <div class="toast-icon">${icon(TOAST_ICONS[type] || "info", 15)}</div>
    <div class="toast-content">
      <div class="toast-msg">${escapeHtml(message)}</div>
      ${hint ? `<div class="toast-hint">${escapeHtml(hint)}</div>` : ""}
    </div>
    <button class="toast-close" type="button" aria-label="Fechar notificação">${icon("x", 14)}</button>
  `;
  let timer = null;
  const remove = () => {
    if (!el.isConnected) return;
    clearTimeout(timer);
    el.classList.add("leaving");
    setTimeout(() => el.remove(), 230);
  };
  el.querySelector(".toast-close").addEventListener("click", remove);
  root.appendChild(el);
  while (root.children.length > 5) root.firstElementChild.remove();
  if (duration > 0) timer = setTimeout(remove, duration);
  return remove;
}

export function toastApiError(error, fallback = "Ocorreu um erro.") {
  const message = error?.message || fallback;
  toast(message, "error", { hint: error?.hint || "", duration: 7500 });
}

/* --------------------------------------------------------------------------
   Botões com estado de carregamento
   -------------------------------------------------------------------------- */
export function setButtonLoading(button, loading, loadingLabel = "") {
  if (!button) return;
  if (loading) {
    if (!button.dataset.originalHtml) button.dataset.originalHtml = button.innerHTML;
    button.disabled = true;
    button.classList.add("is-loading");
    const label = loadingLabel || button.dataset.loadingLabel || "Aguarde…";
    button.innerHTML = `<span class="btn-spinner spinner spinner-sm"></span><span>${escapeHtml(label)}</span>`;
  } else {
    button.disabled = false;
    button.classList.remove("is-loading");
    if (button.dataset.originalHtml) {
      button.innerHTML = button.dataset.originalHtml;
      delete button.dataset.originalHtml;
    }
  }
}

/* --------------------------------------------------------------------------
   Modais
   -------------------------------------------------------------------------- */
const modalStack = [];

export function openModal(options = {}) {
  const {
    title = "",
    subtitle = "",
    iconName = "info",
    iconTone = "",
    size = "",
    body = "",
    footer = "",
    dismissible = true,
    onClose = null,
    className = "",
  } = options;

  const previouslyFocused = document.activeElement;
  const overlay = document.createElement("div");
  overlay.className = "modal-overlay";
  overlay.innerHTML = `
    <div class="modal ${escapeHtml(size)} ${escapeHtml(className)}" role="dialog" aria-modal="true" tabindex="-1">
      <div class="modal-head">
        <div class="modal-icon ${escapeHtml(iconTone)}">${icon(iconName, 18)}</div>
        <div class="modal-head-main">
          <div class="modal-title">${escapeHtml(title)}</div>
          ${subtitle ? `<div class="modal-sub">${escapeHtml(subtitle)}</div>` : ""}
        </div>
        <button type="button" class="btn-icon modal-close" data-modal-close aria-label="Fechar">${icon("x", 18)}</button>
      </div>
      <div class="modal-body"></div>
      ${footer ? `<div class="modal-foot"></div>` : ""}
    </div>
  `;
  // Strings em body/footer são templates internos confiáveis e devem escapar
  // dados dinâmicos; para conteúdo vindo de dados, prefira passar um Node DOM.
  const modalBody = overlay.querySelector(".modal-body");
  if (body instanceof Node) modalBody.appendChild(body);
  else if (typeof body === "string") modalBody.innerHTML = body;
  else if (body !== null && body !== undefined) modalBody.textContent = String(body);
  if (footer) {
    const modalFoot = overlay.querySelector(".modal-foot");
    if (footer instanceof Node) modalFoot.appendChild(footer);
    else if (typeof footer === "string") modalFoot.innerHTML = footer;
    else modalFoot.textContent = String(footer);
  }

  const modal = {
    overlay,
    el: overlay.querySelector(".modal"),
    body: overlay.querySelector(".modal-body"),
    foot: overlay.querySelector(".modal-foot"),
    dismissible,
    closed: false,
    close(result) {
      if (modal.closed) return;
      modal.closed = true;
      document.removeEventListener("keydown", onKeydown, true);
      overlay.remove();
      unlockScroll();
      const index = modalStack.indexOf(modal);
      if (index >= 0) modalStack.splice(index, 1);
      if (typeof onClose === "function") onClose(result);
      if (previouslyFocused && typeof previouslyFocused.focus === "function" && document.contains(previouslyFocused)) {
        try { previouslyFocused.focus({ preventScroll: true }); } catch { /* ignore */ }
      }
    },
    setDismissible(value) {
      modal.dismissible = Boolean(value);
    },
  };

  function onKeydown(event) {
    if (modalStack[modalStack.length - 1] !== modal) return;
    if (event.key === "Escape") {
      const localTarget = event.target instanceof Element
        ? event.target.closest("[data-modal-escape-local]")
        : null;
      if (localTarget && modal.el.contains(localTarget)) return;
      if (modal.dismissible) {
        event.preventDefault();
        event.stopPropagation();
        modal.close();
      }
      return;
    }
    if (event.key === "Tab") {
      // Mantém o foco dentro do modal (acessibilidade por teclado).
      const focusables = Array.from(
        modal.el.querySelectorAll(
          'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
        )
      ).filter((el) => !el.hidden && el.getClientRects().length > 0);
      if (!focusables.length) {
        event.preventDefault();
        modal.el.focus({ preventScroll: true });
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const active = document.activeElement;
      if (event.shiftKey) {
        if (active === first || !modal.el.contains(active)) {
          event.preventDefault();
          last.focus({ preventScroll: true });
        }
      } else if (active === last || !modal.el.contains(active)) {
        event.preventDefault();
        first.focus({ preventScroll: true });
      }
    }
  }

  overlay.addEventListener("mousedown", (event) => {
    if (event.target === overlay && modal.dismissible) modal.close();
  });
  overlay.querySelectorAll("[data-modal-close]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (modal.dismissible) modal.close();
    });
  });
  document.addEventListener("keydown", onKeydown, true);

  document.getElementById("modal-root").appendChild(overlay);
  modalStack.push(modal);
  lockScroll();
  requestAnimationFrame(() => {
    const focusTarget = modal.el.querySelector("[autofocus]") || modal.el;
    try { focusTarget.focus({ preventScroll: true }); } catch { /* ignore */ }
  });
  return modal;
}

export function confirmDialog(options = {}) {
  const {
    title = "Confirmar ação",
    subtitle = "",
    message = "",
    messageHtml = "",
    confirmText = "Confirmar",
    cancelText = "Cancelar",
    tone = "primary",
    iconName = "alert-triangle",
    iconTone = "",
  } = options;
  return new Promise((resolve) => {
    let result = false;
    // `message` é sempre texto/Node; HTML só entra via `messageHtml` explícito.
    const bodyEl = document.createElement("div");
    bodyEl.className = "confirm-text";
    if (message instanceof Node) bodyEl.appendChild(message);
    else if (messageHtml) bodyEl.innerHTML = String(messageHtml);
    else bodyEl.textContent = String(message ?? "");
    const modal = openModal({
      title,
      subtitle,
      iconName,
      iconTone: iconTone || (tone === "danger" ? "danger" : ""),
      body: bodyEl,
      footer: `
        <button type="button" class="btn btn-ghost" data-modal-close>${escapeHtml(cancelText)}</button>
        <button type="button" class="btn ${tone === "danger" ? "btn-danger" : "btn-primary"}" data-confirm>${escapeHtml(confirmText)}</button>
      `,
      onClose: () => resolve(result),
    });
    modal.overlay.querySelector("[data-confirm]").addEventListener("click", () => {
      result = true;
      modal.close();
    });
  });
}

/* --------------------------------------------------------------------------
   Menu contextual (kebab)
   -------------------------------------------------------------------------- */
let activeMenu = null;

function restoreMenuFocus() {
  const anchor = activeMenu?._anchor;
  if (anchor && typeof anchor.focus === "function" && document.contains(anchor)) {
    try { anchor.focus({ preventScroll: true }); } catch { /* ignore */ }
  }
}

export function closeMenu({ restoreFocus = false } = {}) {
  if (activeMenu) {
    if (restoreFocus) restoreMenuFocus();
    activeMenu.remove();
    activeMenu = null;
    document.removeEventListener("mousedown", onMenuOutside, true);
    window.removeEventListener("resize", closeMenu);
    window.removeEventListener("scroll", closeMenu, true);
  }
}

function onMenuOutside(event) {
  if (activeMenu && !activeMenu.contains(event.target)) closeMenu();
}

/** Evita re-renderizar a página por baixo de menus, modais, drawers ou terminais. */
export function hasOpenOverlay() {
  return Boolean(document.querySelector(".menu, .modal-overlay, .terminal-overlay, .drawer-overlay"));
}

export function openMenu(anchor, items = []) {
  closeMenu();
  const menu = document.createElement("div");
  menu.className = "menu";
  menu.setAttribute("role", "menu");
  menu._anchor = anchor;
  const enabledButtons = [];
  items.forEach((item) => {
    if (item.separator) {
      const sep = document.createElement("div");
      sep.className = "menu-sep";
      sep.setAttribute("role", "separator");
      menu.appendChild(sep);
      return;
    }
    const button = document.createElement("button");
    button.type = "button";
    button.className = `menu-item${item.danger ? " danger" : ""}`;
    button.disabled = Boolean(item.disabled);
    button.tabIndex = -1;
    button.setAttribute("role", "menuitem");
    button.innerHTML = `${icon(item.icon || "chevron-right", 15)}<span>${escapeHtml(item.label)}</span>${item.hint ? `<small>${escapeHtml(item.hint)}</small>` : ""}`;
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      closeMenu();
      if (!item.disabled && typeof item.onClick === "function") item.onClick();
    });
    if (!button.disabled) enabledButtons.push(button);
    menu.appendChild(button);
  });
  menu.addEventListener("keydown", (event) => {
    const currentIndex = enabledButtons.indexOf(document.activeElement);
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!enabledButtons.length) return;
      const delta = event.key === "ArrowDown" ? 1 : -1;
      const nextIndex = currentIndex < 0
        ? (delta > 0 ? 0 : enabledButtons.length - 1)
        : (currentIndex + delta + enabledButtons.length) % enabledButtons.length;
      enabledButtons[nextIndex].focus();
    } else if (event.key === "Home" || event.key === "End") {
      event.preventDefault();
      if (enabledButtons.length) enabledButtons[event.key === "Home" ? 0 : enabledButtons.length - 1].focus();
    } else if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      closeMenu({ restoreFocus: true });
    } else if (event.key === "Tab") {
      closeMenu({ restoreFocus: true });
    }
  });
  document.body.appendChild(menu);
  activeMenu = menu;

  const rect = anchor.getBoundingClientRect();
  const menuRect = menu.getBoundingClientRect();
  const margin = 8;
  let left = Math.min(rect.right - menuRect.width, window.innerWidth - menuRect.width - margin);
  left = Math.max(margin, left);
  let top = rect.bottom + 6;
  if (top + menuRect.height > window.innerHeight - margin) {
    top = Math.max(margin, rect.top - menuRect.height - 6);
  }
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;

  setTimeout(() => {
    if (activeMenu !== menu) return;
    document.addEventListener("mousedown", onMenuOutside, true);
    window.addEventListener("resize", closeMenu);
    window.addEventListener("scroll", closeMenu, true);
  }, 0);
  requestAnimationFrame(() => {
    if (activeMenu === menu && enabledButtons.length && !menu.contains(document.activeElement)) {
      enabledButtons[0].focus({ preventScroll: true });
    }
  });
  return menu;
}

/* --------------------------------------------------------------------------
   Utilidades de UI
   -------------------------------------------------------------------------- */
export function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(text);
  }
  return new Promise((resolve, reject) => {
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
      resolve();
    } catch (err) {
      reject(err);
    }
  });
}

export async function copyWithToast(text, message = "Copiado para a área de transferência.") {
  try {
    await copyText(text);
    toast(message, "success", { duration: 2200 });
  } catch {
    toast("Não foi possível copiar o texto.", "error");
  }
}

export function emptyState({ iconName = "box", title = "Nada por aqui", text = "", textHtml = "", actionHtml = "" }) {
  return `
    <div class="empty">
      <div class="empty-icon">${icon(iconName, 28)}</div>
      <h3>${escapeHtml(title)}</h3>
      <p>${textHtml ? trustedHtml(textHtml) : escapeHtml(text)}</p>
      ${actionHtml ? trustedHtml(actionHtml) : ""}
    </div>
  `;
}

export function errorPanel(message, hint = "") {
  return `
    <div class="card card-pad">
      <div class="alert alert-error">
        ${icon("x-circle", 17)}
        <div class="alert-body">
          <strong>Não foi possível carregar os dados</strong>
          <div style="margin-top:4px">${escapeHtml(message)}</div>
          ${hint ? `<div class="hint" style="margin-top:5px">${escapeHtml(hint)}</div>` : ""}
        </div>
      </div>
    </div>
  `;
}

export function showInlineAlert(container, message, type = "error", hint = "") {
  if (!container) return;
  const old = container.querySelector(".js-inline-alert");
  if (old) old.remove();
  if (!message) return;
  const el = document.createElement("div");
  el.className = `alert alert-${type} js-inline-alert`;
  el.innerHTML = `${icon(type === "error" ? "x-circle" : type === "warning" ? "alert-triangle" : "info", 17)}<div class="alert-body"><div>${escapeHtml(message)}</div>${hint ? `<div class="hint" style="margin-top:4px">${escapeHtml(hint)}</div>` : ""}</div>`;
  container.prepend(el);
}
