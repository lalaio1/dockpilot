/* ==========================================================================
   DockPilot — paleta de comandos (Ctrl+K): navegação rápida para páginas,
   ações frequentes e containers.
   ========================================================================== */

import { api } from "../api.js";
import { icon, escapeHtml, openModal, toast, toastApiError } from "../ui.js";

let current = null;

export function isCommandPaletteOpen() {
  return Boolean(current && !current.modal.closed);
}

export function closeCommandPalette() {
  if (current && !current.modal.closed) current.modal.close();
}

const PAGE_COMMANDS = [
  { id: "page:dashboard", icon: "dashboard", label: "Visão geral", hint: "Página inicial", keywords: "inicio dashboard home painel", path: "/" },
  { id: "page:containers", icon: "box", label: "Containers", hint: "Gerenciar containers", keywords: "containers docker caixas", path: "/containers" },
  { id: "page:monitor", icon: "monitor", label: "Monitoramento", hint: "Gráficos de CPU, memória e rede", keywords: "monitor graficos cpu memoria rede desempenho", path: "/monitor" },
  { id: "page:images", icon: "layers", label: "Imagens", hint: "Imagens locais", keywords: "imagens docker pull build", path: "/images" },
  { id: "page:apps", icon: "sparkles", label: "Aplicações", hint: "Catálogo de aplicativos prontos", keywords: "apps aplicacoes catalogo implantar pronto postgres nginx", path: "/apps" },
  { id: "page:volumes", icon: "hard-drive", label: "Volumes", hint: "Armazenamento persistente", keywords: "volumes dados disco", path: "/volumes" },
  { id: "page:networks", icon: "network", label: "Redes", hint: "Redes do Docker", keywords: "redes network", path: "/networks" },
  { id: "page:settings", icon: "settings", label: "Configurações", hint: "Preferências, aparência e backup", keywords: "configuracoes ajustes tema cor backup", path: "/settings" },
  { id: "page:help", icon: "help-circle", label: "Ajuda e atalhos", hint: "Guia rápido para iniciantes", keywords: "ajuda help guia atalhos tutorial", path: "/help" },
];

export function openCommandPalette({ navigate, onCleanup = null } = {}) {
  if (isCommandPaletteOpen()) return current;
  let selectedIndex = 0;
  let query = "";
  let containerCommands = [];
  let filtered = [];
  let containersLoaded = false;

  const body = document.createElement("div");
  body.className = "palette";
  body.innerHTML = `
    <div class="palette-search">
      ${icon("search", 18)}
      <input type="text" id="palette-input" class="palette-input" placeholder="Buscar páginas, ações ou containers…" autocomplete="off" spellcheck="false" aria-label="Buscar comandos" role="combobox" aria-expanded="true" aria-controls="palette-list" aria-autocomplete="list">
      <kbd>Esc</kbd>
    </div>
    <div class="palette-list" id="palette-list" role="listbox" aria-label="Resultados"></div>
    <div class="palette-foot">
      <span><kbd>↑</kbd><kbd>↓</kbd> navegar</span>
      <span><kbd>Enter</kbd> abrir</span>
      <span><kbd>Esc</kbd> fechar</span>
    </div>
  `;

  const modal = openModal({
    title: "Busca rápida",
    subtitle: "Navegue para qualquer parte do DockPilot sem tirar as mãos do teclado.",
    iconName: "command",
    size: "modal-lg",
    className: "command-palette-modal",
    body,
    onClose: () => {
      if (current && current.modal === modal) current = null;
    },
  });
  const input = body.querySelector("#palette-input");
  const listEl = body.querySelector("#palette-list");

  function buildCommands() {
    const actions = [
      {
        id: "action:new-container",
        icon: "plus",
        label: "Novo container",
        hint: "Abrir o editor de criação",
        keywords: "novo criar container",
        run: () => navigate("/containers/new"),
      },
      {
        id: "action:cleanup",
        icon: "eraser",
        label: "Limpar recursos",
        hint: "Pré-visualizar containers, imagens, volumes e redes sem uso",
        keywords: "limpar limpeza prune eraser espaco disco",
        run: () => {
          if (typeof onCleanup === "function") onCleanup();
          else navigate("/settings");
        },
      },
      {
        id: "action:backup",
        icon: "download",
        label: "Exportar backup",
        hint: "Baixar configurações e perfis em JSON",
        keywords: "backup exportar baixar salvar configuracoes",
        run: async () => {
          try {
            const filename = await api.system.downloadBackup();
            toast(`Backup exportado: ${filename}`, "success");
          } catch (error) {
            toastApiError(error);
          }
        },
      },
    ];
    const pages = PAGE_COMMANDS.map((p) => ({
      ...p,
      run: () => navigate(p.path),
    }));
    return { pages, actions };
  }

  function computeFiltered() {
    const built = buildCommands();
    const groups = [
      { title: "Ações", items: built.actions },
      { title: "Páginas", items: built.pages },
      { title: "Containers", items: containerCommands },
    ];
    const q = query.trim().toLowerCase();
    const result = [];
    for (const group of groups) {
      const matched = group.items.filter((item) => {
        if (!q) return true;
        return `${item.label} ${item.hint || ""} ${item.keywords || ""}`.toLowerCase().includes(q);
      });
      if (matched.length) result.push({ ...group, items: matched });
    }
    filtered = result;
    const flatLength = result.reduce((sum, g) => sum + g.items.length, 0);
    if (selectedIndex >= flatLength) selectedIndex = Math.max(0, flatLength - 1);
  }

  function flatItems() {
    return filtered.flatMap((group) => group.items);
  }

  function render() {
    computeFiltered();
    const flat = flatItems();
    if (!flat.length) {
      listEl.innerHTML = `
        <div class="palette-empty">
          ${icon("search", 22)}
          <strong>Nada encontrado</strong>
          <span>${query.trim() ? `Nenhuma página, ação ou container corresponde a “${escapeHtml(query.trim())}”.` : "Digite para buscar."}${!containersLoaded ? " Carregando containers…" : ""}</span>
        </div>`;
      input.setAttribute("aria-activedescendant", "");
      return;
    }
    let flatIndex = -1;
    let html = "";
    for (const group of filtered) {
      html += `<div class="palette-group-label">${escapeHtml(group.title)}</div>`;
      for (const item of group.items) {
        flatIndex += 1;
        const idx = flatIndex;
        const active = idx === selectedIndex;
        html += `
          <button type="button" class="palette-item${active ? " active" : ""}" id="palette-item-${idx}" role="option" aria-selected="${active}" data-palette-index="${idx}">
            <span class="palette-item-icon">${icon(item.icon || "chevron-right", 16)}</span>
            <span class="palette-item-text">
              <strong>${escapeHtml(item.label)}</strong>
              <span>${escapeHtml(item.hint || "")}</span>
            </span>
            ${active ? icon("corner-down-left", 15, "palette-item-enter") : ""}
          </button>`;
      }
    }
    listEl.innerHTML = html;
    input.setAttribute("aria-activedescendant", `palette-item-${selectedIndex}`);
    const activeEl = listEl.querySelector(".palette-item.active");
    activeEl?.scrollIntoView({ block: "nearest" });
  }

  function runItem(item) {
    if (!item) return;
    modal.close();
    // Fecha o modal antes de navegar/abrir outro overlay.
    setTimeout(() => {
      try {
        const result = item.run?.();
        if (result && typeof result.catch === "function") result.catch((error) => toastApiError(error));
      } catch (error) {
        toastApiError(error);
      }
    }, 0);
  }

  input.addEventListener("input", () => {
    query = input.value;
    selectedIndex = 0;
    render();
  });

  input.addEventListener("keydown", (event) => {
    const flat = flatItems();
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (!flat.length) return;
      selectedIndex = (selectedIndex + 1) % flat.length;
      render();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      if (!flat.length) return;
      selectedIndex = (selectedIndex - 1 + flat.length) % flat.length;
      render();
    } else if (event.key === "Enter") {
      event.preventDefault();
      runItem(flat[selectedIndex]);
    }
  });

  listEl.addEventListener("mousemove", (event) => {
    const btn = event.target.closest("[data-palette-index]");
    if (!btn) return;
    const idx = Number(btn.dataset.paletteIndex);
    if (Number.isInteger(idx) && idx !== selectedIndex) {
      selectedIndex = idx;
      listEl.querySelectorAll(".palette-item").forEach((el) => {
        const active = Number(el.dataset.paletteIndex) === selectedIndex;
        el.classList.toggle("active", active);
        el.setAttribute("aria-selected", String(active));
      });
      input.setAttribute("aria-activedescendant", `palette-item-${selectedIndex}`);
    }
  });

  listEl.addEventListener("click", (event) => {
    const btn = event.target.closest("[data-palette-index]");
    if (!btn) return;
    selectedIndex = Number(btn.dataset.paletteIndex);
    runItem(flatItems()[selectedIndex]);
  });

  input.addEventListener("keyup", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      modal.close();
    }
  });

  render();
  requestAnimationFrame(() => {
    if (!modal.closed) input.focus({ preventScroll: true });
  });

  // Carrega containers em segundo plano para incluir na busca.
  api.containers.list()
    .then((data) => {
      if (modal.closed) return;
      const list = Array.isArray(data) ? data : [];
      containerCommands = list.map((c) => ({
        id: `container:${c.name}`,
        icon: "box",
        label: c.name,
        hint: `container · ${c.state || "?"} · ${c.image || ""}`,
        keywords: `container ${c.name} ${c.image || ""} ${c.state || ""}`,
        run: () => navigate(`/containers?open=${encodeURIComponent(c.name)}`),
      }));
      containersLoaded = true;
      render();
    })
    .catch(() => {
      if (modal.closed) return;
      containersLoaded = true;
      containerCommands = [];
      render();
    });

  modal.overlay.classList.add("command-palette-overlay");

  current = { modal, input };
  return current;
}

export function toggleCommandPalette(options = {}) {
  if (isCommandPaletteOpen()) {
    closeCommandPalette();
  } else {
    openCommandPalette(options);
  }
}
