/* ==========================================================================
   DockPilot — modal de inspeção JSON (volumes, redes, imagens)
   Valores sensíveis ficam mascarados por padrão, com revelação explícita.
   ========================================================================== */

import { icon, escapeHtml, openModal, copyWithToast } from "../ui.js";
import { maskInspectData } from "../utils.js";

export function openInspectModal({ title, subtitle = "", data, iconName = "braces", note = "" }) {
  const rawJson = JSON.stringify(data ?? {}, null, 2);
  const maskedJson = JSON.stringify(maskInspectData(data ?? {}), null, 2);
  const hasSecrets = rawJson !== maskedJson;

  const modal = openModal({
    title,
    subtitle,
    iconName,
    size: "modal-lg",
    body: `
      <div class="modal-stack">
        <div class="inspect-toolbar">
          <span class="hint">${note ? escapeHtml(note) : "Resposta completa do Docker inspect."}${hasSecrets ? " Valores sensíveis estão mascarados." : ""}</span>
          <span class="toolbar-spacer"></span>
          ${hasSecrets ? `<button type="button" class="btn btn-secondary btn-sm" id="inspect-reveal" aria-pressed="false">${icon("eye", 14)} Revelar valores</button>` : ""}
          <button type="button" class="btn btn-secondary btn-sm" id="inspect-copy">${icon("copy", 14)} Copiar JSON</button>
        </div>
        <pre class="code-block inspect-json" id="inspect-json" tabindex="0">${escapeHtml(maskedJson)}</pre>
      </div>`,
    footer: `<button type="button" class="btn btn-secondary" data-modal-close>Fechar</button>`,
  });

  const outputEl = modal.body.querySelector("#inspect-json");
  const revealBtn = modal.body.querySelector("#inspect-reveal");
  revealBtn?.addEventListener("click", () => {
    const showing = revealBtn.getAttribute("aria-pressed") === "true";
    const next = !showing;
    revealBtn.setAttribute("aria-pressed", String(next));
    revealBtn.innerHTML = `${icon(next ? "eye-off" : "eye", 14)} ${next ? "Ocultar valores" : "Revelar valores"}`;
    if (outputEl) outputEl.textContent = next ? rawJson : maskedJson;
  });
  const copyBtn = modal.body.querySelector("#inspect-copy");
  if (copyBtn) copyBtn.title = "Copia o JSON exibido (valores mascarados salvo se revelados)";
  copyBtn?.addEventListener("click", () => {
    copyWithToast(outputEl?.textContent || maskedJson, "JSON copiado.");
  });
  return modal;
}
