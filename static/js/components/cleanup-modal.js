/* ==========================================================================
   DockPilot — modal de limpeza segura com pré-visualização (docker prune)
   ========================================================================== */

import { api } from "../api.js";
import {
  icon,
  escapeHtml,
  openModal,
  setButtonLoading,
  showInlineAlert,
  toast,
  toastApiError,
} from "../ui.js";
import { formatBytes, safeInt } from "../utils.js";

const TARGETS = [
  { id: "containers", label: "Containers parados", icon: "box", hint: "Remove containers com status criado, parado ou morto." },
  { id: "images", label: "Imagens sem uso", icon: "layers", hint: "Por padrão remove apenas imagens sem tag (dangling)." },
  { id: "volumes", label: "Volumes sem uso", icon: "hard-drive", hint: "Remove volumes que não estão montados em nenhum container.", danger: true },
  { id: "networks", label: "Redes sem uso", icon: "network", hint: "Remove redes do usuário sem containers conectados." },
  { id: "builder", label: "Cache de build", icon: "zap", hint: "Limpa camadas em cache do docker build." },
];

function previewCountHtml(preview, target) {
  if (!preview) return "";
  if (target === "containers") return `${safeInt(preview.containers?.count)} parado(s)`;
  if (target === "images") {
    const dangling = safeInt(preview.images?.dangling_count);
    const unused = safeInt(preview.images?.unused_count);
    return `${dangling} sem tag · ${unused} sem containers`;
  }
  if (target === "volumes") return `${safeInt(preview.volumes?.count)} sem uso`;
  if (target === "networks") return `${safeInt(preview.networks?.count)} sem uso`;
  if (target === "builder") return `${safeInt(preview.builder?.count)} objeto(s) · ${preview.builder?.reclaimable || "0B"}`;
  return "";
}

function previewNamesHtml(preview, target) {
  if (!preview) return "";
  let names = [];
  if (target === "containers") names = preview.containers?.names || [];
  else if (target === "images") names = [...(preview.images?.dangling || []), ...(preview.images?.unused || [])];
  else if (target === "volumes") names = preview.volumes?.names || [];
  else if (target === "networks") names = preview.networks?.names || [];
  if (!names.length) return "";
  const unique = [...new Set(names)].slice(0, 8);
  return `<div class="cleanup-names">${unique.map((n) => `<span class="tag-chip mono">${escapeHtml(n)}</span>`).join("")}${names.length > unique.length ? `<span class="hint">+${names.length - unique.length}</span>` : ""}</div>`;
}

export function openCleanupModal({ onDone = null, initialTargets = ["containers", "images", "volumes", "networks", "builder"] } = {}) {
  const selected = new Set(initialTargets.filter((id) => TARGETS.some((t) => t.id === id)));
  let preview = null;
  let loading = true;
  let loadError = null;
  let running = false;

  const modal = openModal({
    title: "Limpar recursos",
    subtitle: "Pré-visualização antes de remover",
    iconName: "eraser",
    size: "modal-lg",
    body: `<div class="modal-stack" id="cleanup-body"><div class="loading-block"><span class="spinner"></span> Analisando recursos sem uso…</div></div>`,
    footer: `
      <button type="button" class="btn btn-ghost" data-modal-close>Cancelar</button>
      <button type="button" class="btn btn-danger" id="cleanup-run" disabled>${icon("eraser", 15)} Limpar selecionados</button>
    `,
  });

  const bodyEl = modal.body.querySelector("#cleanup-body");
  const runBtn = modal.foot.querySelector("#cleanup-run");

  function render() {
    if (loading) {
      bodyEl.innerHTML = `<div class="loading-block"><span class="spinner"></span> Analisando recursos sem uso…</div>`;
      runBtn.disabled = true;
      return;
    }
    if (loadError) {
      bodyEl.innerHTML = `
        <div class="alert alert-error">${icon("x-circle", 17)}<div class="alert-body"><strong>Não foi possível analisar os recursos.</strong><div class="mt-8">${escapeHtml(loadError?.message || "Falha ao consultar o Docker.")}</div>${loadError?.hint ? `<div class="hint mt-8">${escapeHtml(loadError.hint)}</div>` : ""}</div></div>
        <button type="button" class="btn btn-secondary" id="cleanup-retry">${icon("refresh-cw", 15)} Tentar novamente</button>
      `;
      runBtn.disabled = true;
      bodyEl.querySelector("#cleanup-retry")?.addEventListener("click", loadPreview);
      return;
    }

    const total = safeInt(preview?.total_reclaimable_bytes, 0);
    const items = TARGETS.map((target) => {
      const checked = selected.has(target.id);
      const countText = previewCountHtml(preview, target.id);
      return `
        <div class="cleanup-option${checked ? " selected" : ""}${target.danger ? " danger" : ""}">
          <label class="cleanup-option-head">
            <input type="checkbox" data-cleanup-target="${target.id}" ${checked ? "checked" : ""}>
            <span class="cleanup-option-icon">${icon(target.icon, 17)}</span>
            <span class="cleanup-option-text">
              <strong>${escapeHtml(target.label)}</strong>
              <span>${escapeHtml(target.hint)}</span>
            </span>
            <span class="badge ${countText && !countText.startsWith("0 ") && !countText.startsWith("0 objeto") ? "badge-amber" : "badge-slate"}">${escapeHtml(countText)}</span>
          </label>
          ${target.id === "images" ? `
            <label class="check-inline cleanup-suboption">
              <input type="checkbox" id="cleanup-all-images" ${preview?.images?.unused_count > 0 ? "" : "disabled"}>
              Incluir também imagens com tag que não estão em uso (mais agressivo)
            </label>` : ""}
          ${previewNamesHtml(preview, target.id)}
        </div>`;
    }).join("");

    bodyEl.innerHTML = `
      <div class="cleanup-summary">
        <div>
          <span class="eyebrow">Espaço potencialmente recuperável</span>
          <strong>${escapeHtml(formatBytes(total))}</strong>
        </div>
        <div class="cleanup-summary-note">${icon("shield-check", 15)} Nada é removido até você confirmar.</div>
      </div>
      <div class="cleanup-list">${items}</div>
      <div class="alert alert-warning">
        ${icon("alert-triangle", 17)}
        <div class="alert-body"><strong>Atenção:</strong> a remoção é permanente. Containers parados perdem alterações fora de volumes; volumes sem uso podem conter dados antigos. Revise a seleção com cuidado.</div>
      </div>
      <div class="js-cleanup-alert"></div>
    `;
    bodyEl.querySelectorAll("[data-cleanup-target]").forEach((input) => {
      input.addEventListener("change", () => {
        const targetId = input.dataset.cleanupTarget;
        if (input.checked) selected.add(targetId);
        else selected.delete(targetId);
        render();
        const nextInput = Array.from(bodyEl.querySelectorAll("[data-cleanup-target]"))
          .find((el) => el.dataset.cleanupTarget === targetId);
        nextInput?.focus({ preventScroll: true });
      });
    });
    const allImages = bodyEl.querySelector("#cleanup-all-images");
    if (allImages) {
      allImages.checked = Boolean(modal._allImages);
      allImages.addEventListener("change", () => { modal._allImages = allImages.checked; });
    }
    updateRunButton();
  }

  function updateRunButton() {
    const count = selected.size;
    runBtn.disabled = running || loading || Boolean(loadError) || count === 0;
    runBtn.innerHTML = running
      ? `<span class="btn-spinner spinner spinner-sm"></span><span>Limpando…</span>`
      : `${icon("eraser", 15)} ${count ? `Limpar ${count} tipo(s) selecionado(s)` : "Selecione o que limpar"}`;
  }

  async function loadPreview() {
    loading = true;
    loadError = null;
    render();
    try {
      preview = await api.system.cleanupPreview();
      if (modal.closed) return;
    } catch (error) {
      if (modal.closed) return;
      loadError = error;
    } finally {
      loading = false;
      if (!modal.closed) render();
    }
  }

  async function runCleanup() {
    if (running || !selected.size) return;
    const allImages = Boolean(modal._allImages) && selected.has("images");
    running = true;
    modal.setDismissible(false);
    bodyEl.querySelectorAll("input").forEach((el) => { el.disabled = true; });
    const alertBox = bodyEl.querySelector(".js-cleanup-alert");
    showInlineAlert(alertBox, "");
    updateRunButton();
    try {
      const payload = { targets: [...selected], all_images: allImages };
      const response = await api.system.cleanup(payload);
      if (modal.closed) return;
      if (response && response.ok === false) {
        running = false;
        modal.setDismissible(true);
        render();
        const box = bodyEl.querySelector(".js-cleanup-alert");
        const failures = (Array.isArray(response.results) ? response.results : [])
          .filter((item) => item && item.ok === false);
        const details = failures
          .map((item) => {
            const label = TARGETS.find((target) => target.id === item.target)?.label || item.target || "Recurso";
            return `${label}: ${item.error || "falha ao limpar"}`;
          })
          .join(" · ");
        const hints = failures
          .map((item) => item.hint)
          .filter(Boolean)
          .join(" ");
        showInlineAlert(
          box,
          response.message || "Não foi possível concluir toda a limpeza.",
          "error",
          [details, hints].filter(Boolean).join(" ")
        );
        toast(response.message || "Não foi possível concluir toda a limpeza.", "error", { hint: details });
        updateRunButton();
        onDone?.(response);
        return;
      }
      modal.close();
      toast(response.message || "Limpeza concluída.", "success");
      onDone?.(response);
    } catch (error) {
      if (modal.closed) return;
      running = false;
      modal.setDismissible(true);
      // Reabilita os controles sem perder a seleção atual.
      render();
      const box = bodyEl.querySelector(".js-cleanup-alert");
      showInlineAlert(box, error?.message || "Não foi possível concluir a limpeza.", "error", error?.hint || "");
      toastApiError(error);
      updateRunButton();
    }
  }

  runBtn.addEventListener("click", runCleanup);
  loadPreview();

  return modal;
}
