import test from "node:test";
import assert from "node:assert/strict";

import {
  emptyState,
  errorPanel,
  escapeHtml,
  hasOpenOverlay,
  icon,
  iconBadge,
  rawHtml,
  setButtonLoading,
  showInlineAlert,
  trustedHtml,
} from "../../static/js/ui.js";

test("escapeHtml escapa caracteres especiais e normaliza vazios", () => {
  assert.equal(
    escapeHtml(`<img src="x" onerror='alert(1)&'>`),
    "&lt;img src=&quot;x&quot; onerror=&#39;alert(1)&amp;&#39;&gt;"
  );
  assert.equal(escapeHtml(null), "");
  assert.equal(escapeHtml(undefined), "");
  assert.equal(escapeHtml(0), "0");
});

test("icon renderiza SVG conhecido, escapa classe e usa fallback info", () => {
  const svg = icon("box", 20, 'minha "classe"');
  assert.match(svg, /^<svg class="minha &quot;classe&quot;"/);
  assert.match(svg, /width="20" height="20"/);
  assert.match(svg, /viewBox="0 0 24 24"/);
  assert.match(svg, /<path d="M21 8a2 2 0/);

  const fallback = icon("ícone-inexistente");
  assert.match(fallback, /width="18" height="18"/);
  assert.match(fallback, /<circle cx="12" cy="12" r="10"\/>/);
});

test("rawHtml e trustedHtml só liberam HTML explicitamente marcado", () => {
  assert.equal(trustedHtml("<b>texto</b>"), "&lt;b&gt;texto&lt;/b&gt;");
  assert.equal(trustedHtml(rawHtml("<b>seguro</b>")), "<b>seguro</b>");
  assert.equal(trustedHtml(rawHtml(42)), "42");
  assert.equal(trustedHtml("<i>x</i>"), "&lt;i&gt;x&lt;/i&gt;");
});

test("iconBadge cobre estados conhecidos e escapa estados desconhecidos", () => {
  const running = iconBadge("running");
  assert.match(running, /class="badge badge-running"/);
  assert.match(running, /Em execução/);

  const exited = iconBadge("exited");
  assert.match(exited, /class="badge badge-exited"/);
  assert.match(exited, /Parado/);

  const desconhecido = iconBadge("<script>");
  assert.match(desconhecido, /class="badge badge-slate"/);
  assert.match(desconhecido, /&lt;script&gt;/);
  assert.doesNotMatch(desconhecido, /<script>/);

  const vazio = iconBadge("");
  assert.match(vazio, /Desconhecido/);
});

test("emptyState e errorPanel escapam conteúdo dinâmico", () => {
  const vazio = emptyState({
    title: "<b>Título</b>",
    text: "<script>x</script>",
    iconName: "box",
  });
  assert.match(vazio, /class="empty"/);
  assert.match(vazio, /&lt;b&gt;Título&lt;\/b&gt;/);
  assert.match(vazio, /&lt;script&gt;x&lt;\/script&gt;/);
  assert.doesNotMatch(vazio, /<script>/);

  const comAcao = emptyState({
    title: "Vazio",
    textHtml: rawHtml("<em>texto rico</em>"),
    actionHtml: rawHtml('<button type="button">Criar</button>'),
  });
  assert.match(comAcao, /<em>texto rico<\/em>/);
  assert.match(comAcao, /<button type="button">Criar<\/button>/);

  const erro = errorPanel("<falha>", "tente <depois>");
  assert.match(erro, /alert alert-error/);
  assert.match(erro, /&lt;falha&gt;/);
  assert.match(erro, /tente &lt;depois&gt;/);
  assert.doesNotMatch(erro, /<falha>/);
});

test("setButtonLoading salva e restaura o conteúdo original", () => {
  const classes = new Set();
  const button = {
    dataset: { loadingLabel: "Processando…" },
    innerHTML: '<span class="icon">+</span> Enviar <em>agora</em>',
    disabled: false,
    classList: {
      add: (name) => classes.add(name),
      remove: (name) => classes.delete(name),
    },
  };

  setButtonLoading(button, true, "<Aguarde>");
  assert.equal(button.disabled, true);
  assert.equal(classes.has("is-loading"), true);
  assert.match(button.innerHTML, /btn-spinner/);
  assert.match(button.innerHTML, /&lt;Aguarde&gt;/);
  assert.equal(button.dataset.originalHtml, '<span class="icon">+</span> Enviar <em>agora</em>');

  setButtonLoading(button, false);
  assert.equal(button.disabled, false);
  assert.equal(classes.has("is-loading"), false);
  assert.equal(button.innerHTML, '<span class="icon">+</span> Enviar <em>agora</em>');
  assert.equal(button.dataset.originalHtml, undefined);

  assert.doesNotThrow(() => setButtonLoading(null, true));
});

test("setButtonLoading usa o rótulo padrão quando nenhum é informado", () => {
  const button = {
    dataset: {},
    innerHTML: "Salvar",
    disabled: false,
    classList: { add() {}, remove() {} },
  };
  setButtonLoading(button, true);
  assert.match(button.innerHTML, /Aguarde…/);
});

test("showInlineAlert cria, substitui e remove alertas inline", () => {
  const previousDocument = globalThis.document;
  const container = {
    children: [],
    querySelector(selector) {
      if (selector !== ".js-inline-alert") return null;
      return this.children.find((child) => child.className.includes("js-inline-alert")) || null;
    },
    prepend(element) {
      this.children.unshift(element);
    },
  };
  globalThis.document = {
    createElement() {
      return {
        className: "",
        innerHTML: "",
        remove() {
          const idx = container.children.indexOf(this);
          if (idx >= 0) container.children.splice(idx, 1);
        },
      };
    },
  };
  try {
    showInlineAlert(container, "Falhou <agora>", "error", "tente <de novo>");
    assert.equal(container.children.length, 1);
    const alerta = container.children[0];
    assert.equal(alerta.className, "alert alert-error js-inline-alert");
    assert.match(alerta.innerHTML, /x-circle|m15 9-6 6/);
    assert.match(alerta.innerHTML, /Falhou &lt;agora&gt;/);
    assert.match(alerta.innerHTML, /tente &lt;de novo&gt;/);
    assert.doesNotMatch(alerta.innerHTML, /<agora>/);

    // Limpar remove o alerta existente.
    showInlineAlert(container, "");
    assert.equal(container.children.length, 0);

    // Mensagem vazia não cria nada.
    showInlineAlert(container, "", "info");
    assert.equal(container.children.length, 0);

    // Tipo warning aplica a classe correspondente.
    showInlineAlert(container, "Cuidado", "warning");
    assert.equal(container.children[0].className, "alert alert-warning js-inline-alert");
    assert.equal(container.children.length, 1);

    assert.doesNotThrow(() => showInlineAlert(null, "x"));
  } finally {
    if (previousDocument === undefined) delete globalThis.document;
    else globalThis.document = previousDocument;
  }
});

test("hasOpenOverlay consulta overlays conhecidos no documento", () => {
  const previousDocument = globalThis.document;
  try {
    globalThis.document = {
      querySelector(selector) {
        assert.equal(
          selector,
          ".menu, .modal-overlay, .terminal-overlay, .drawer-overlay"
        );
        return null;
      },
    };
    assert.equal(hasOpenOverlay(), false);

    globalThis.document = {
      querySelector() {
        return { className: "modal-overlay" };
      },
    };
    assert.equal(hasOpenOverlay(), true);
  } finally {
    if (previousDocument === undefined) delete globalThis.document;
    else globalThis.document = previousDocument;
  }
});
