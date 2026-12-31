/* ==========================================================================
   DockPilot — página Ajuda e guia rápido para iniciantes
   ========================================================================== */

import { icon, escapeHtml, rawHtml } from "../ui.js";

const GLOSSARY = [
  {
    icon: "box",
    color: "green",
    title: "Container",
    text: "É a sua aplicação em execução: um processo isolado, com suas próprias portas, variáveis e arquivos. Você pode iniciar, parar, reiniciar, pausar e abrir o terminal de cada um.",
    link: "#/containers",
    linkLabel: "Ver containers",
  },
  {
    icon: "layers",
    color: "blue",
    title: "Imagem",
    text: "É o molde a partir do qual um container é criado — como um instalador pronto (por exemplo, nginx:alpine ou postgres:16). Você pode baixar imagens prontas ou construir a sua.",
    link: "#/images",
    linkLabel: "Ver imagens",
  },
  {
    icon: "hard-drive",
    color: "purple",
    title: "Volume",
    text: "É um espaço de armazenamento persistente. Os dados de um volume continuam existindo mesmo depois que o container é removido ou recriado.",
    link: "#/volumes",
    linkLabel: "Ver volumes",
  },
  {
    icon: "network",
    color: "amber",
    title: "Rede",
    text: "Conecta containers entre si. Na mesma rede do Docker, um container encontra o outro pelo nome (por exemplo, api-server consegue acessar postgres-db).",
    link: "#/networks",
    linkLabel: "Ver redes",
  },
];

const STEPS = [
  {
    icon: "search",
    title: "1. Escolha ou baixe uma imagem",
    text: "Abra Imagens para ver o que já está no computador. Use “Puxar imagem” para baixar algo como nginx:alpine, “Construir imagem” para montar a sua a partir de um Dockerfile ou abra Aplicações para implantar um app pronto com portas, volumes e segredos configurados.",
    href: "#/images",
    cta: "Abrir imagens",
  },
  {
    icon: "plus",
    title: "2. Crie seu container",
    text: "Clique em “Novo container”, dê um nome, escolha a imagem e ajuste portas e volumes se precisar. O DockPilot monta o comando Docker para você.",
    href: "#/containers/new",
    cta: "Criar container",
  },
  {
    icon: "terminal",
    title: "3. Use, acompanhe e resolva problemas",
    text: "Abra o terminal web ou os logs para ver o que está acontecendo. Na página Monitoramento, acompanhe CPU, memória, rede e disco em gráficos.",
    href: "#/monitor",
    cta: "Ver monitoramento",
  },
  {
    icon: "shield-check",
    title: "4. Faça manutenção com segurança",
    text: "Use “Limpar recursos” para ver e remover o que está sem uso, e exporte um backup das suas configurações antes de mudanças importantes.",
    href: "#/settings",
    cta: "Configurações e backup",
  },
];

const SHORTCUTS = [
  ["Ctrl + K", "Abrir a busca rápida (páginas, ações e containers)"],
  ["Ctrl + S", "Salvar no editor de container ou nas configurações"],
  ["Esc", "Fechar modal, menu, drawer ou terminal"],
  ["↑ / ↓ + Enter", "Navegar e abrir itens na busca rápida e nos menus"],
  ["Tab", "Percorrer botões e campos; o foco fica preso em modais abertos"],
  ["Ctrl + Enter", "Executar comando no diálogo “Executar comando”"],
];

export async function helpPage(ctx) {
  const pageEl = document.createElement("div");
  pageEl.className = "page help-page";
  ctx.view.replaceChildren(pageEl);

  const stepsHtml = STEPS.map((step) => `
    <article class="help-step card">
      <div class="help-step-icon">${icon(step.icon, 19)}</div>
      <div class="help-step-main">
        <h3>${escapeHtml(step.title)}</h3>
        <p>${escapeHtml(step.text)}</p>
        <a class="link" href="${escapeHtml(step.href)}">${escapeHtml(step.cta)} ${icon("arrow-right", 13)}</a>
      </div>
    </article>`).join("");

  const glossaryHtml = GLOSSARY.map((item) => `
    <article class="help-term card card-pad">
      <div class="settings-info-head">
        <div class="stat-icon ${escapeHtml(item.color)}">${icon(item.icon, 18)}</div>
        <div>
          <div class="card-title">${escapeHtml(item.title)}</div>
          <div class="card-sub">Conceito essencial</div>
        </div>
      </div>
      <p class="help-term-text">${escapeHtml(item.text)}</p>
      <a class="link" href="${escapeHtml(item.link)}">${escapeHtml(item.linkLabel)} ${icon("arrow-right", 13)}</a>
    </article>`).join("");

  const shortcutsHtml = SHORTCUTS.map(([keys, desc]) => `
    <div class="shortcut-row">
      <span class="shortcut-keys">${keys.split(" + ").map((k) => `<kbd>${escapeHtml(k)}</kbd>`).join('<span class="shortcut-plus">+</span>')}</span>
      <span class="shortcut-desc">${escapeHtml(desc)}</span>
    </div>`).join("");

  pageEl.innerHTML = `
    <div class="page-head">
      <div class="page-head-main">
        <div class="eyebrow">Aprender</div>
        <h1 class="page-title">Ajuda e guia rápido</h1>
        <p class="page-sub">Tudo o que você precisa para usar o DockPilot com segurança — mesmo sem experiência com Docker.</p>
      </div>
      <div class="page-actions">
        <a href="#/" class="btn btn-secondary">${icon("dashboard", 16)} Ir para a visão geral</a>
        <a href="#/containers/new" class="btn btn-primary">${icon("plus", 16)} Criar container</a>
      </div>
    </div>

    <section class="card card-pad help-intro">
      <div class="help-intro-icon">${icon("ship", 30)}</div>
      <div>
        <h2>O que o DockPilot faz por você?</h2>
        <p>Ele transforma os comandos do Docker em botões e formulários claros. Em vez de decorar comandos, você escolhe a imagem, preenche os campos e acompanha tudo pela interface. Tudo o que aparece na tela corresponde a uma operação real no Docker do seu computador.</p>
      </div>
      <div class="help-intro-actions">
        <button type="button" class="btn btn-secondary" data-help-palette>${icon("command", 15)} Abrir busca rápida <kbd>Ctrl K</kbd></button>
      </div>
    </section>

    <section class="help-section">
      <div class="section-head" style="padding-left:0;padding-right:0">
        <div><h2>Primeiros passos</h2><p>Um caminho curto do zero até sua aplicação rodando.</p></div>
      </div>
      <div class="help-steps">${stepsHtml}</div>
    </section>

    <section class="help-section">
      <div class="section-head" style="padding-left:0;padding-right:0">
        <div><h2>Conceitos em palavras simples</h2><p>Os quatro blocos com que você vai lidar o tempo todo.</p></div>
      </div>
      <div class="help-glossary">${glossaryHtml}</div>
    </section>

    <div class="help-two-col">
      <section class="card card-pad">
        <div class="settings-info-head">
          <div class="stat-icon amber">${icon("keyboard", 17)}</div>
          <div>
            <div class="card-title">Atalhos de teclado</div>
            <div class="card-sub">Para ganhar velocidade no dia a dia</div>
          </div>
        </div>
        <div class="shortcut-list">${shortcutsHtml}</div>
      </section>
      <section class="card card-pad">
        <div class="settings-info-head">
          <div class="stat-icon green">${icon("shield-check", 17)}</div>
          <div>
            <div class="card-title">Boas práticas de segurança</div>
            <div class="card-sub">O DockPilot controla o Docker — proteja o acesso</div>
          </div>
        </div>
        <ul class="help-checklist">
          <li>${icon("check", 14)} <span>Use autenticação sempre que expor o DockPilot fora de <code>127.0.0.1</code>; com <code>--tunnel</code> ela é obrigatória.</span></li>
          <li>${icon("check", 14)} <span>Prefira o túnel HTTPS do Cloudflare a abrir portas no roteador.</span></li>
          <li>${icon("check", 14)} <span>Trate variáveis e labels com nomes como <code>PASSWORD</code>, <code>TOKEN</code> ou <code>SECRET</code> como confidenciais: elas aparecem mascaradas por padrão.</span></li>
          <li>${icon("check", 14)} <span>Antes de limpar volumes, confirme que não há dados importantes apenas dentro deles.</span></li>
          <li>${icon("check", 14)} <span>Exporte um backup em Configurações antes de grandes mudanças.</span></li>
        </ul>
      </section>
    </div>

    <section class="card card-pad help-faq">
      <div class="settings-info-head">
        <div class="stat-icon blue">${icon("help-circle", 17)}</div>
        <div>
          <div class="card-title">Perguntas frequentes</div>
          <div class="card-sub">Respostas curtas para as dúvidas mais comuns</div>
        </div>
      </div>
      <details>
        <summary>O que é o catálogo de Aplicações?</summary>
        <p>É uma coleção de aplicativos prontos (bancos de dados, servidores web, monitoramento, mídia, segurança e mais) com versões, portas, volumes e variáveis já sugeridos. Ao implantar, o DockPilot mostra uma pré-visualização mascarada do comando Docker, gera segredos no próprio navegador e nunca salva valores sensíveis no histórico local. O container é criado pelo mesmo fluxo de Containers, então você pode editá-lo depois.</p>
      </details>
      <details>
        <summary>Como usar as opções avançadas de “Construir imagem”?</summary>
        <p>Além de tag, contexto, Dockerfile, build args e plataforma, o modal oferece modelos prontos (Node, Python, Go e multi-stage), labels, estágio alvo (<code>--target</code>), rede de build, hosts extras, cache de build (<code>--cache-from</code>/<code>--cache-to</code>), filtros de cache e as opções “não usar cache” e “sempre puxar a imagem base”. A pré-visualização mostra o comando <code>docker build</code> completo e o histórico local mascara argumentos e labels com nomes sensíveis.</p>
      </details>
      <details>
        <summary>Qual é a diferença entre parar e remover um container?</summary>
        <p>Parar mantém o container e seus dados no lugar, apenas encerra o processo — você pode iniciá-lo de novo depois. Remover apaga o container definitivamente; dados em volumes nomeados continuam, mas alterações feitas fora de volumes são perdidas.</p>
      </details>
      <details>
        <summary>Para que serve o terminal integrado e os “comandos de inicialização”?</summary>
        <p>O terminal abre um shell dentro do container direto no navegador. Os comandos de inicialização são executados automaticamente a cada sessão aberta — úteis para reinstalar ferramentas em containers efêmeros, definir aliases ou entrar em um diretório.</p>
      </details>
      <details>
        <summary>O que a limpeza de recursos remove?</summary>
        <p>Somente recursos sem uso: containers parados, imagens sem containers (por padrão apenas as sem tag), volumes não montados, redes do usuário sem containers e cache de build. O DockPilot sempre mostra uma pré-visualização antes de você confirmar.</p>
      </details>
      <details>
        <summary>Como funciona o backup?</summary>
        <p>Em Configurações você baixa um arquivo JSON com suas preferências e perfis de containers. Ao importar, pode mesclar com os perfis atuais ou substituir todos. O backup não inclui imagens, volumes nem containers — apenas a configuração do DockPilot.</p>
      </details>
      <details>
        <summary>O que é o túnel do Cloudflare?</summary>
        <p>É uma forma gratuita e temporária de acessar o DockPilot pela internet com HTTPS, sem configurar roteador ou domínio. O endereço muda a cada execução e o login é obrigatório. Use apenas enquanto precisar e encerre com <code>./run.sh --stop</code>.</p>
        <p><strong>Por que a URL demora para abrir?</strong> O Cloudflare Quick Tunnel cria a URL antes de publicar o DNS público. O DockPilot mostra <em>aguardando DNS</em> e só exibe <strong>URL pronta para acesso</strong> quando a resolução é confirmada. Espere essa mensagem antes de abrir ou compartilhar: tentar antes pode deixar um erro de DNS em cache por até cerca de 30 minutos. Se aparecer o aviso de timeout, o túnel continua ativo, mas pode ser necessário encerrar e iniciar de novo para gerar outra URL. Para uso mais estável, prefira um túnel nomeado da Cloudflare com domínio próprio.</p>
      </details>
    </section>

    <section class="card card-pad help-links">
      <div>
        <strong>Precisa de detalhes técnicos?</strong>
        <span class="hint">A documentação interativa da API fica disponível em <a class="link" href="/api/docs" target="_blank" rel="noopener">/api/docs</a>.</span>
      </div>
      <a href="#/monitor" class="btn btn-secondary btn-sm">${icon("monitor", 15)} Abrir monitoramento</a>
    </section>
  `;

  pageEl.querySelector("[data-help-palette]")?.addEventListener("click", () => {
    window.DockPilot?.openPalette?.();
  });

  return {
    destroy: () => {},
  };
}
