/* Estado global compartilhado entre páginas e componentes. */

export const ACCENTS = [
  { id: "amber", label: "Caramelo", color: "#e8a85c", description: "Quente e clássico" },
  { id: "blue", label: "Azul", color: "#5b9dff", description: "Técnico e sereno" },
  { id: "emerald", label: "Esmeralda", color: "#3fcf9a", description: "Fresco e equilibrado" },
  { id: "violet", label: "Violeta", color: "#a98bff", description: "Moderno e marcante" },
  { id: "rose", label: "Rosa", color: "#f27d9d", description: "Vibrante e suave" },
  { id: "cyan", label: "Ciano", color: "#43c6db", description: "Limpo e luminoso" },
];

export const ACCENT_IDS = ACCENTS.map((item) => item.id);

export const DEFAULT_SETTINGS = {
  default_shell: "",
  default_terminal_commands: [],
  default_run_init: true,
  default_restart_policy: "no",
  refresh_interval: 10,
  confirm_destructive: true,
  terminal_font_size: 14,
  terminal_scrollback: 5000,
  accent: "amber",
  monitor_interval: 5,
  audit_enabled: true,
  audit_max_entries: 1000,
};

export const appState = {
  settings: { ...DEFAULT_SETTINGS },
  overview: null,
  currentPage: null,
  navigating: false,
  authEnabled: false,
};

/** Indica se ações destrutivas rápidas devem pedir confirmação. */
export function shouldConfirmDestructive() {
  return appState.settings?.confirm_destructive !== false;
}
