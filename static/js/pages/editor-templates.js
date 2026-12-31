/* ==========================================================================
   DockPilot — templates do editor de containers (parte 1: helpers e abas)
   ========================================================================== */

import { icon, escapeHtml as esc } from "../ui.js";
import { joinArgs } from "../utils.js";

export const TABS = [
  { id: "basic", label: "Básico", icon: "box" },
  { id: "ports", label: "Portas", icon: "globe", count: "ports" },
  { id: "volumes", label: "Volumes", icon: "hard-drive", count: "volumes" },
  { id: "env", label: "Ambiente & Labels", icon: "tag" },
  { id: "network", label: "Rede", icon: "network", count: "networks" },
  { id: "resources", label: "Recursos", icon: "cpu" },
  { id: "security", label: "Segurança", icon: "shield" },
  { id: "health", label: "Saúde & Logs", icon: "activity" },
  { id: "terminal", label: "Terminal", icon: "terminal", count: "terminal" },
  { id: "advanced", label: "Avançado", icon: "wrench" },
];

export const EMPTY_PORT = () => ({ host_ip: "", host_port: "", container_port: "", protocol: "tcp" });
export const EMPTY_VOLUME = () => ({ type: "volume", source: "", target: "", read_only: false, tmpfs_options: "" });
export const EMPTY_NETWORK = () => ({ name: "", ipv4_address: "", aliases: [] });
export const EMPTY_ULIMIT = () => ({ name: "nofile", soft: 1024, hard: 4096 });

export const REPEATER_EMPTY = {
  ports: "Nenhuma porta publicada. Clique em \"Adicionar porta\" para expor serviços ao host.",
  volumes: "Nenhum volume montado. Adicione binds, volumes nomeados ou tmpfs.",
  networks: "Usando apenas a rede padrão do Docker. Adicione redes para conectar o container a redes personalizadas.",
  ulimits: "Nenhum limite de recursos por processo configurado.",
};

export const REPEATER_HEAD = {
  ports: "<span>IP do host</span><span>Porta do host</span><span>Porta do container</span><span>Protocolo</span><span></span>",
  volumes: "<span>Tipo</span><span>Origem / opções tmpfs</span><span>Destino no container</span><span style=\"text-align:center\">Som. leitura</span><span></span>",
  networks: "<span>Rede</span><span>IP fixo</span><span>Aliases (vírgula)</span><span></span>",
  ulimits: "<span>Limite</span><span>Soft</span><span>Hard</span><span></span>",
};

export function emptySpec() {
  return {
    name: "", image: "", command: [], entrypoint: [], clear_entrypoint: false,
    restart_policy: "no", restart_max_retries: 0, auto_remove: false,
    interactive: true, tty: true, start: true,
    user: "", working_dir: "", hostname: "", domainname: "",
    privileged: false, read_only: false, init: false, platform: "", pull_policy: "",
    env: {}, labels: {}, ports: [], publish_all: false, volumes: [],
    network_mode: "", networks: [], dns: [], dns_search: [], dns_opts: [], extra_hosts: [],
    cap_add: [], cap_drop: [], security_opt: [], devices: [], group_add: [],
    sysctls: {}, ulimits: [],
    memory_mb: null, memory_swap_mb: null, memory_reservation_mb: null,
    cpus: null, cpu_shares: null, cpuset_cpus: "", pids_limit: null, shm_size_mb: null,
    oom_kill_disable: false, oom_score_adj: null, stop_timeout: null, stop_signal: "",
    ipc_mode: "", pid_mode: "", uts_mode: "", userns_mode: "", runtime: "", gpus: "", cgroup_parent: "",
    healthcheck: {
      enabled: false, command: "", interval: "30s", timeout: "30s",
      retries: 3, start_period: "", start_interval: "",
    },
    no_healthcheck: false, log_driver: "", log_opts: {}, extra_args: [],
  };
}

export function getPath(root, path) {
  return path.split(".").reduce((acc, key) => (acc == null ? undefined : acc[key]), root);
}

export function setPath(root, path, value) {
  const keys = path.split(".");
  let obj = root;
  for (let i = 0; i < keys.length - 1; i += 1) {
    if (obj[keys[i]] == null || typeof obj[keys[i]] !== "object") obj[keys[i]] = {};
    obj = obj[keys[i]];
  }
  obj[keys[keys.length - 1]] = value;
}

/* --------------------------------------------------------------------------
   Builders de campos
   -------------------------------------------------------------------------- */
export function inputHtml(state, path, opts = {}) {
  const {
    placeholder = "", mono = false, type = "text", min, max, step, list = "",
    numberMode = "", empty = undefined, inputmode = "", id = "",
  } = opts;
  const value = getPath(state, path);
  const attrs = [
    `class="input${mono ? " mono" : ""}"`,
    `type="${type}"`,
    `data-bind="${path}"`,
    id ? `id="${esc(id)}"` : "",
    numberMode ? `data-number="${numberMode}"` : "",
    empty !== undefined ? `data-empty="${esc(empty)}"` : "",
    placeholder ? `placeholder="${esc(placeholder)}"` : "",
    min !== undefined ? `min="${min}"` : "",
    max !== undefined ? `max="${max}"` : "",
    step !== undefined ? `step="${step}"` : "",
    list ? `list="${list}"` : "",
    inputmode ? `inputmode="${inputmode}"` : "",
    `value="${value === null || value === undefined ? "" : esc(value)}"`,
    `autocomplete="off" spellcheck="false"`,
  ].filter(Boolean);
  return `<input ${attrs.join(" ")}>`;
}

export function selectHtml(state, path, options) {
  const current = String(getPath(state, path) ?? "");
  return options
    .map(([value, label]) => `<option value="${esc(value)}"${current === value ? " selected" : ""}>${esc(label)}</option>`)
    .join("");
}

export function switchHtml(state, path, title, desc) {
  const checked = Boolean(getPath(state, path));
  return `
    <label class="switch">
      <input type="checkbox" data-bind="${path}"${checked ? " checked" : ""}>
      <span class="switch-track"></span>
      <span class="switch-text"><strong>${esc(title)}</strong><span>${desc}</span></span>
    </label>`;
}

export function fieldHtml(label, control, { hint = "", optional = false, full = false } = {}) {
  return `
    <div class="field${full ? " full" : ""}">
      <label>${esc(label)}${optional ? ' <span class="optional">opcional</span>' : ""}</label>
      ${control}
      ${hint ? `<div class="hint">${hint}</div>` : ""}
    </div>`;
}

export function argsTextarea(state, path, rows = 2, placeholder = "", disabled = false) {
  const value = joinArgs(getPath(state, path) || []);
  return `<textarea class="textarea mono" rows="${rows}" data-args="${path}" placeholder="${esc(placeholder)}" spellcheck="false" autocomplete="off"${disabled ? " disabled" : ""}>${esc(value)}</textarea>`;
}

export function listTextarea(state, path, rows = 2, placeholder = "") {
  const value = (getPath(state, path) || []).join("\n");
  return `<textarea class="textarea mono" rows="${rows}" data-list="${path}" placeholder="${esc(placeholder)}" spellcheck="false" autocomplete="off">${esc(value)}</textarea>`;
}

function sectionHead(iconName, title, desc) {
  return `
    <div class="form-section-head">
      <div class="form-section-title">${icon(iconName, 16)} ${title}</div>
      ${desc ? `<p class="form-section-desc">${desc}</p>` : ""}
    </div>`;
}

function repeaterBlock(name, addLabel) {
  return `
    <div class="repeater" data-rep-container="${name}"></div>
    <div class="repeater-actions">
      <button type="button" class="btn btn-secondary btn-sm" data-rep-add="${name}">${icon("plus", 14)} ${addLabel}</button>
    </div>`;
}

function kvBlock(name, addLabel) {
  return `
    <div class="repeater" data-kv-container="${name}"></div>
    <div class="repeater-actions">
      <button type="button" class="btn btn-secondary btn-sm" data-kv-add="${name}">${icon("plus", 14)} ${addLabel}</button>
    </div>`;
}

/* --------------------------------------------------------------------------
   Aba: Básico
   -------------------------------------------------------------------------- */
export function paneBasic(state, { isEdit }) {
  const clear = state.spec.clear_entrypoint;
  return `
  <section class="form-section">
    ${sectionHead("box", "Imagem e identificação", "Escolha uma imagem local ou informe qualquer referência (ex.: <code>nginx:alpine</code>). O Docker tenta baixá-la automaticamente conforme a política de pull.")}
    <div class="form-grid">
      <div class="field full">
        <label for="field-image">Imagem <span class="req">*</span></label>
        ${inputHtml(state, "spec.image", { placeholder: "ex.: debian:bookworm-slim", mono: true, list: "image-datalist", id: "field-image" })}
        <div class="hint">Imagens locais disponíveis aparecem nas sugestões e nos atalhos abaixo.</div>
        <div class="image-picks" id="image-picks"></div>
      </div>
      ${fieldHtml("Nome do container", inputHtml(state, "spec.name", { placeholder: "ex.: meu-app", mono: true, id: "field-name" }), {
        optional: true,
        hint: "Letras, números, <code>_</code>, <code>.</code> e <code>-</code>. Se vazio, o Docker gera um nome aleatório.",
      })}
      ${fieldHtml("Plataforma", inputHtml(state, "spec.platform", { placeholder: "ex.: linux/amd64", mono: true }), {
        optional: true,
        hint: "Equivale a <code>--platform</code> (útil para imagens de outra arquitetura).",
      })}
    </div>
    ${isEdit ? `<div class="alert alert-info mt-16">${icon("info", 17)}<div class="alert-body"><div>O nome do container não pode ser alterado ao editar. Para renomear, crie um novo container ou use <code>docker rename</code>.</div></div></div>` : ""}
  </section>

  <section class="form-section">
    ${sectionHead("command", "Processo", "Defina o comando e o entrypoint do container. Se deixar em branco, o Docker usa o padrão da imagem.")}
    <div class="form-grid">
      <div class="field full">
        <label>Comando (CMD) <span class="optional">opcional</span></label>
        ${argsTextarea(state, "spec.command", 2, "ex.: sleep infinity")}
        <div class="field-error"></div>
        <div class="hint">Argumentos separados por espaço. Use aspas para preservar espaços, ex.: <code>sh -c "echo olá &amp;&amp; sleep infinity"</code>.</div>
      </div>
      <div class="field full">
        <label>Entrypoint <span class="optional">opcional</span></label>
        ${argsTextarea(state, "spec.entrypoint", 2, "ex.: /docker-entrypoint.sh", clear)}
        <div class="field-error"></div>
        <div class="hint">Substitui o ENTRYPOINT da imagem. Os argumentos extras do entrypoint são anexados ao comando acima.</div>
        <label class="check-inline" style="margin-top:8px">
          <input type="checkbox" data-bind="spec.clear_entrypoint" data-force-clear="spec.entrypoint"${clear ? " checked" : ""}>
          Limpar o entrypoint da imagem (<code>--entrypoint ""</code>)
        </label>
      </div>
      ${fieldHtml("Diretório de trabalho", inputHtml(state, "spec.working_dir", { placeholder: "/app", mono: true }), {
        optional: true,
        hint: "Equivale a <code>-w</code> / WORKDIR da imagem.",
      })}
      ${fieldHtml("Usuário", inputHtml(state, "spec.user", { placeholder: "1000:1000 ou app", mono: true }), {
        optional: true,
        hint: "Usuário do container (<code>-u</code>). Vazio usa o padrão da imagem.",
      })}
      ${fieldHtml("Hostname", inputHtml(state, "spec.hostname", { placeholder: "meu-container", mono: true }), { optional: true })}
      ${fieldHtml("Domínio", inputHtml(state, "spec.domainname", { placeholder: "ex.: local", mono: true }), { optional: true })}
    </div>
  </section>

  <section class="form-section">
    ${sectionHead("rotate-cw", "Inicialização e ciclo de vida", "Controle como o container se comporta ao criar, parar e reiniciar.")}
    <div class="form-grid cols-3">
      ${fieldHtml("Política de reinício", `<select class="select" data-bind="spec.restart_policy">${selectHtml(state, "spec.restart_policy", [
        ["no", "Não reiniciar (no)"],
        ["on-failure", "Em caso de falha (on-failure)"],
        ["always", "Sempre (always)"],
        ["unless-stopped", "Sempre, exceto se parado manualmente (unless-stopped)"],
      ])}</select>`, { hint: "Equivale a <code>--restart</code>." })}
      ${fieldHtml("Tentativas máximas", inputHtml(state, "spec.restart_max_retries", { type: "number", min: 0, max: 10000, numberMode: "int", empty: "0", placeholder: "0" }), {
        hint: "Usado apenas com <code>on-failure</code>. 0 = ilimitado.",
      })}
      ${fieldHtml("Política de pull", `<select class="select" data-bind="spec.pull_policy">${selectHtml(state, "spec.pull_policy", [
        ["", "Padrão do daemon"],
        ["missing", "Baixar se não existir localmente (missing)"],
        ["always", "Sempre baixar (always)"],
        ["never", "Nunca baixar (never)"],
      ])}</select>`, { hint: "Equivale a <code>--pull</code>." })}
    </div>
    <div class="switch-grid" style="margin-top:14px">
      ${switchHtml(state, "spec.interactive", "Modo interativo (-i)", "Mantém o STDIN aberto — necessário para o terminal interativo.")}
      ${switchHtml(state, "spec.tty", "Alocar TTY (-t)", "Cria um pseudo-terminal — recomendado para sessões interativas.")}
      ${switchHtml(state, "spec.auto_remove", "Remover ao parar (--rm)", "Remove o container automaticamente ao encerrar. Não combine com política de reinício.")}
      ${isEdit ? "" : switchHtml(state, "spec.start", "Iniciar após criar", "Executa <code>docker start</code> logo após a criação do container.")}
    </div>
  </section>`;
}

/* --------------------------------------------------------------------------
   Aba: Portas
   -------------------------------------------------------------------------- */
export function panePorts(state) {
  return `
  <section class="form-section">
    ${sectionHead("globe", "Publicação de portas", "Publique portas do container no host com <code>-p</code>. Deixe a porta do host vazia para o Docker escolher uma porta livre; informe um IP de origem para restringir a interface (ex.: <code>127.0.0.1</code>).")}
    <div style="margin-bottom:16px">
      ${switchHtml(state, "spec.publish_all", "Publicar todas as portas expostas (-P)", "Publica automaticamente todas as portas declaradas com EXPOSE na imagem em portas aleatórias do host.")}
    </div>
    ${repeaterBlock("ports", "Adicionar porta")}
    <div class="hint mt-12">Formato equivalente: <code>-p [ip:]porta_host:porta_container[/protocolo]</code>. Sem porta do host, o Docker escolhe uma porta aleatória.</div>
  </section>`;
}

/* --------------------------------------------------------------------------
   Aba: Volumes
   -------------------------------------------------------------------------- */
export function paneVolumes(state) {
  return `
  <section class="form-section">
    ${sectionHead("hard-drive", "Volumes e montagens", "Persista dados entre recriações usando volumes nomeados, binds do host ou montagens <code>tmpfs</code> em memória.")}
    ${repeaterBlock("volumes", "Adicionar volume")}
    <div class="hint mt-12">Volume nomeado com origem vazia é criado automaticamente pelo Docker como volume anônimo. Bind mounts exigem um caminho absoluto no host (ex.: <code>/home/user/dados</code>). Em <code>tmpfs</code>, informe opções separadas por vírgula na coluna de origem (ex.: <code>size=64m,noexec</code>).</div>
  </section>`;
}

/* --------------------------------------------------------------------------
   Aba: Ambiente & Labels
   -------------------------------------------------------------------------- */
export function paneEnv() {
  return `
  <section class="form-section">
    ${sectionHead("command", "Variáveis de ambiente", "Defina variáveis com <code>-e</code>. Elas ficam disponíveis no processo principal e em qualquer <code>docker exec</code>.")}
    ${kvBlock("env", "Adicionar variável")}
  </section>
  <section class="form-section">
    ${sectionHead("tag", "Labels", "Metadados em pares chave/valor (<code>--label</code>), úteis para organização, filtros e ferramentas externas.")}
    ${kvBlock("labels", "Adicionar label")}
  </section>`;
}

/* --------------------------------------------------------------------------
   Aba: Rede
   -------------------------------------------------------------------------- */
export function paneNetwork(state, networkOptions = []) {
  const modeOptions = ["bridge", "host", "none", "default", ...networkOptions];
  return `
  <section class="form-section">
    ${sectionHead("network", "Modo de rede", "Deixe vazio para a rede bridge padrão. Use <code>host</code>, <code>none</code>, <code>container:&lt;nome&gt;</code> ou uma rede fixa.")}
    <div class="form-grid">
      ${fieldHtml("Modo de rede", inputHtml(state, "spec.network_mode", { placeholder: "bridge (padrão)", mono: true, list: "network-mode-datalist" }), {
        hint: "Não combine um modo de rede fixo com redes adicionais abaixo. Valores comuns: <code>bridge</code>, <code>host</code>, <code>none</code>.",
      })}
    </div>
    <datalist id="network-mode-datalist">${modeOptions.map((v) => `<option value="${esc(v)}"></option>`).join("")}</datalist>
  </section>
  <section class="form-section">
    ${sectionHead("network", "Redes adicionais", "Conecte o container a uma ou mais redes do usuário, com IP fixo opcional e aliases DNS. A primeira rede da lista é usada na criação; as demais são conectadas em seguida.")}
    ${repeaterBlock("networks", "Adicionar rede")}
    <div class="hint mt-12">IPs fixos exigem que a rede tenha sub-rede configurada (ex.: criada com <code>--subnet</code>). Aliases permitem que outros containers encontrem este pelo nome.</div>
  </section>
  <section class="form-section">
    ${sectionHead("globe", "DNS e hosts", "Ajuste a resolução de nomes dentro do container.")}
    <div class="form-grid">
      ${fieldHtml("Servidores DNS", listTextarea(state, "spec.dns", 2, "8.8.8.8\n1.1.1.1"), { full: true, hint: "Um IP por linha (<code>--dns</code>)." })}
      ${fieldHtml("Domínios de busca DNS", listTextarea(state, "spec.dns_search", 2, "ex.: corporativo.local"), { hint: "Um domínio por linha (<code>--dns-search</code>)." })}
      ${fieldHtml("Opções de DNS", listTextarea(state, "spec.dns_opts", 2, "ex.: ndots:2"), { hint: "Uma opção por linha (<code>--dns-opt</code>)." })}
      ${fieldHtml("Hosts extras", listTextarea(state, "spec.extra_hosts", 2, "api.local:10.0.0.5\nbanco.local:10.0.0.6"), { full: true, hint: "Formato <code>host:ip</code>, um por linha (<code>--add-host</code>)." })}
    </div>
  </section>`;
}

/* --------------------------------------------------------------------------
   Aba: Recursos
   -------------------------------------------------------------------------- */
export function paneResources(state) {
  return `
  <section class="form-section">
    ${sectionHead("cpu", "Memória, CPU e processos", "Limites aplicados pelo kernel. Deixe em branco para herdar o comportamento padrão do Docker (sem limite).")}
    <div class="form-grid cols-3">
      ${fieldHtml("Memória (MiB)", inputHtml(state, "spec.memory_mb", { type: "number", min: 1, max: 10000000, numberMode: "int", placeholder: "Ilimitada", inputmode: "numeric" }), { hint: "<code>--memory</code>" })}
      ${fieldHtml("Memória + swap (MiB)", inputHtml(state, "spec.memory_swap_mb", { type: "number", min: -1, max: 10000000, numberMode: "int", placeholder: "Padrão", inputmode: "numeric" }), { hint: "<code>--memory-swap</code> · -1 = ilimitado" })}
      ${fieldHtml("Reserva de memória (MiB)", inputHtml(state, "spec.memory_reservation_mb", { type: "number", min: 1, max: 10000000, numberMode: "int", placeholder: "Nenhuma", inputmode: "numeric" }), { hint: "<code>--memory-reservation</code>" })}
      ${fieldHtml("CPUs", inputHtml(state, "spec.cpus", { type: "number", min: 0.01, max: 4096, step: "0.01", numberMode: "float", placeholder: "Sem limite" }), { hint: "<code>--cpus</code> (ex.: 1.5)" })}
      ${fieldHtml("CPU shares", inputHtml(state, "spec.cpu_shares", { type: "number", min: 0, max: 262144, numberMode: "int", placeholder: "1024 (padrão)", inputmode: "numeric" }), { hint: "<code>--cpu-shares</code> (peso relativo)" })}
      ${fieldHtml("CPUs permitidas", inputHtml(state, "spec.cpuset_cpus", { placeholder: "ex.: 0-1,4", mono: true }), { hint: "<code>--cpuset-cpus</code>" })}
      ${fieldHtml("Limite de PIDs", inputHtml(state, "spec.pids_limit", { type: "number", min: -1, max: 10000000, numberMode: "int", placeholder: "Ilimitado", inputmode: "numeric" }), { hint: "<code>--pids-limit</code>" })}
      ${fieldHtml("Tamanho do /dev/shm (MiB)", inputHtml(state, "spec.shm_size_mb", { type: "number", min: 1, max: 10000000, numberMode: "int", placeholder: "64 (padrão)", inputmode: "numeric" }), { hint: "<code>--shm-size</code>" })}
      ${fieldHtml("OOM score adj", inputHtml(state, "spec.oom_score_adj", { type: "number", min: -1000, max: 1000, numberMode: "int", placeholder: "0", inputmode: "numeric" }), { hint: "<code>--oom-score-adj</code> (-1000 a 1000)" })}
    </div>
    <div style="margin-top:12px">
      ${switchHtml(state, "spec.oom_kill_disable", "Desativar OOM killer", "Impede que o kernel encerre o processo por falta de memória (<code>--oom-kill-disable</code>). Requer limite de memória.")}
    </div>
  </section>

  <section class="form-section">
    ${sectionHead("wrench", "Namespaces, runtime e encerramento", "Opções avançadas de isolamento e comportamento ao parar o container.")}
    <div class="form-grid cols-3">
      ${fieldHtml("Tempo de parada (s)", inputHtml(state, "spec.stop_timeout", { type: "number", min: 0, max: 3600, numberMode: "int", placeholder: "10 (padrão)", inputmode: "numeric" }), { hint: "<code>--stop-timeout</code>" })}
      ${fieldHtml("Sinal de parada", inputHtml(state, "spec.stop_signal", { placeholder: "SIGTERM", mono: true }), { hint: "<code>--stop-signal</code>" })}
      ${fieldHtml("Runtime", inputHtml(state, "spec.runtime", { placeholder: "runc (padrão)", mono: true }), { hint: "<code>--runtime</code>" })}
      ${fieldHtml("Modo IPC", inputHtml(state, "spec.ipc_mode", { placeholder: "private / host / shareable", mono: true }), { hint: "<code>--ipc</code>" })}
      ${fieldHtml("Modo PID", inputHtml(state, "spec.pid_mode", { placeholder: "host ou container:<nome>", mono: true }), { hint: "<code>--pid</code>" })}
      ${fieldHtml("Modo UTS", inputHtml(state, "spec.uts_mode", { placeholder: "host", mono: true }), { hint: "<code>--uts</code>" })}
      ${fieldHtml("Modo userns", inputHtml(state, "spec.userns_mode", { placeholder: "host", mono: true }), { hint: "<code>--userns</code>" })}
      ${fieldHtml("GPUs", inputHtml(state, "spec.gpus", { placeholder: "all ou device=0,1", mono: true }), { hint: "<code>--gpus</code> (requer NVIDIA Container Toolkit)" })}
      ${fieldHtml("Cgroup pai", inputHtml(state, "spec.cgroup_parent", { placeholder: "ex.: system.slice/app.scope", mono: true }), { hint: "<code>--cgroup-parent</code>" })}
    </div>
  </section>

  <section class="form-section">
    ${sectionHead("activity", "Ulimits", "Limites de recursos por processo aplicados dentro do container (<code>--ulimit nome=soft:hard</code>). Use -1 para ilimitado.")}
    <div class="repeater" data-rep-container="ulimits"></div>
    <div class="repeater-actions">
      <button type="button" class="btn btn-secondary btn-sm" data-rep-add="ulimits">${icon("plus", 14)} Adicionar ulimit</button>
    </div>
  </section>`;
}

/* --------------------------------------------------------------------------
   Aba: Segurança
   -------------------------------------------------------------------------- */
export function paneSecurity(state) {
  return `
  <section class="form-section">
    ${sectionHead("shield", "Privilégios do container", "Reduza a superfície de ataque sempre que possível. Containers privilegiados têm acesso praticamente total ao host.")}
    <div class="switch-grid">
      ${switchHtml(state, "spec.privileged", "Modo privilegiado", "Concede todas as capabilities e acesso a dispositivos do host (<code>--privileged</code>). Use com cautela.")}
      ${switchHtml(state, "spec.read_only", "Sistema de arquivos somente leitura", "Monta o rootfs como somente leitura (<code>--read-only</code>). Combine com volumes tmpfs para diretórios temporários.")}
      ${switchHtml(state, "spec.init", "Processo init mínimo", "Executa um init como PID 1 para colher processos zumbis e encaminhar sinais (<code>--init</code>).")}
    </div>
  </section>

  <section class="form-section">
    ${sectionHead("shield", "Capabilities e perfis de segurança", "Ajuste as capabilities do Linux e opções de segurança adicionais.")}
    <div class="form-grid">
      ${fieldHtml("Capabilities a adicionar", listTextarea(state, "spec.cap_add", 2, "NET_ADMIN\nSYS_TIME"), { hint: "Uma por linha (<code>--cap-add</code>)." })}
      ${fieldHtml("Capabilities a remover", listTextarea(state, "spec.cap_drop", 2, "ALL\nNET_RAW"), { hint: "Uma por linha (<code>--cap-drop</code>). Ex.: <code>ALL</code>." })}
      ${fieldHtml("Opções de segurança", listTextarea(state, "spec.security_opt", 2, "no-new-privileges:true\nseccomp=unconfined"), { full: true, hint: "Uma por linha (<code>--security-opt</code>). Ex.: <code>no-new-privileges:true</code>, <code>apparmor=docker-default</code>, <code>seccomp=perfil.json</code>." })}
      ${fieldHtml("Dispositivos do host", listTextarea(state, "spec.devices", 2, "/dev/snd\n/dev/ttyUSB0:/dev/ttyUSB0:rwm"), { full: true, hint: "Formato <code>/caminho/no/host[:caminho/container[:permissoes]]</code>, um por linha (<code>--device</code>)." })}
      ${fieldHtml("Grupos adicionais", listTextarea(state, "spec.group_add", 2, "audio\nvideo\n999"), { hint: "Nome ou GID, um por linha (<code>--group-add</code>)." })}
      ${fieldHtml("Sysctls", `<div class="repeater" data-kv-container="sysctls"></div><div class="repeater-actions"><button type="button" class="btn btn-secondary btn-sm" data-kv-add="sysctls">${icon("plus", 14)} Adicionar sysctl</button></div>`, { hint: "Pares chave/valor (<code>--sysctl</code>). Ex.: <code>net.ipv4.ip_forward=1</code>." })}
    </div>
  </section>`;
}

/* --------------------------------------------------------------------------
   Aba: Saúde & Logs
   -------------------------------------------------------------------------- */
export function paneHealth(state) {
  return `
  <section class="form-section">
    ${sectionHead("activity", "Healthcheck", "Define um comando periódico para verificar se o container está saudável (<code>--health-cmd</code>, <code>--health-interval</code> etc.).")}
    <div class="switch-grid">
      ${switchHtml(state, "spec.healthcheck.enabled", "Ativar healthcheck personalizado", "Executa o comando abaixo dentro do container nos intervalos definidos.")}
      ${switchHtml(state, "spec.no_healthcheck", "Desativar healthcheck da imagem", "Ignora o HEALTHCHECK declarado na imagem (<code>--no-healthcheck</code>).")}
    </div>
    <div class="field full" style="margin-top:14px">
      <label>Comando de verificação <span class="optional">obrigatório ao ativar</span></label>
      <textarea class="textarea mono" rows="2" data-bind="spec.healthcheck.command" placeholder="ex.: curl -fsS http://localhost:8080/health || exit 1" spellcheck="false" autocomplete="off">${esc(state.spec.healthcheck.command || "")}</textarea>
      <div class="hint">Executado via shell (<code>CMD-SHELL</code>): um código de saída diferente de 0 marca o container como unhealthy.</div>
    </div>
    <div class="form-grid cols-3" style="margin-top:14px">
      ${fieldHtml("Intervalo", inputHtml(state, "spec.healthcheck.interval", { placeholder: "30s", mono: true }), { hint: "Duração do Docker, ex.: <code>30s</code>, <code>1m30s</code>." })}
      ${fieldHtml("Timeout", inputHtml(state, "spec.healthcheck.timeout", { placeholder: "30s", mono: true }), { hint: "Tempo máximo de cada verificação." })}
      ${fieldHtml("Tentativas", inputHtml(state, "spec.healthcheck.retries", { type: "number", min: 1, max: 1000, numberMode: "int", empty: "3", inputmode: "numeric" }), { hint: "Falhas consecutivas até considerar unhealthy." })}
      ${fieldHtml("Período inicial", inputHtml(state, "spec.healthcheck.start_period", { placeholder: "ex.: 10s", mono: true }), { hint: "Carência inicial antes de contar falhas." })}
      ${fieldHtml("Intervalo inicial", inputHtml(state, "spec.healthcheck.start_interval", { placeholder: "ex.: 2s", mono: true }), { hint: "Intervalo mais curto durante a inicialização." })}
    </div>
  </section>

  <section class="form-section">
    ${sectionHead("file-text", "Driver e opções de log", "Configure para onde e como os logs do processo principal são enviados.")}
    <div class="form-grid">
      ${fieldHtml("Driver de log", `<select class="select" data-bind="spec.log_driver">${selectHtml(state, "spec.log_driver", [
        ["", "Padrão do daemon (json-file)"],
        ["json-file", "json-file"],
        ["local", "local"],
        ["journald", "journald"],
        ["syslog", "syslog"],
        ["none", "none"],
        ["fluentd", "fluentd"],
        ["gelf", "gelf"],
        ["awslogs", "awslogs"],
        ["splunk", "splunk"],
      ])}</select>`, { hint: "Equivale a <code>--log-driver</code>." })}
      ${fieldHtml("Opções de log", `<div class="repeater" data-kv-container="log_opts"></div><div class="repeater-actions"><button type="button" class="btn btn-secondary btn-sm" data-kv-add="log_opts">${icon("plus", 14)} Adicionar opção</button></div>`, { hint: "Pares chave/valor (<code>--log-opt</code>). Ex.: <code>max-size=10m</code>, <code>max-file=3</code>." })}
    </div>
  </section>`;
}

/* --------------------------------------------------------------------------
   Aba: Terminal
   -------------------------------------------------------------------------- */
export function paneTerminal(state) {
  return `
  <section class="form-section">
    ${sectionHead("zap", "Comandos de inicialização do terminal", "Estes comandos são executados <strong>dentro do shell</strong> sempre que você abrir o terminal deste container — perfeito para containers efêmeros que perdem pacotes e configurações ao serem recriados.")}
    <div class="field">
      <label>Comandos <span class="optional">um por linha</span></label>
      <textarea class="textarea mono" rows="9" data-commands="terminal.init_commands" placeholder="apt-get update && apt-get install -y curl vim&#10;alias ll='ls -la'&#10;cd /app" spellcheck="false" autocomplete="off">${esc((state.terminal.init_commands || []).join("\n"))}</textarea>
      <div class="hint">Linhas em branco e iniciadas por <code>#</code> são ignoradas. Ao reconectar ou reabrir o terminal, os comandos rodam novamente. Ex.: <code>apt-get update &amp;&amp; apt-get install -y nano</code></div>
    </div>
    <label class="switch" style="margin-top:14px">
      <input type="checkbox" data-bind="terminal.run_init"${state.terminal.run_init !== false ? " checked" : ""}>
      <span class="switch-track"></span>
      <span class="switch-text">
        <strong>Executar automaticamente ao abrir o terminal</strong>
        <span>Se desativado, os comandos ficam salvos mas não são executados.</span>
      </span>
    </label>
    <div class="form-grid" style="margin-top:16px">
      ${fieldHtml("Shell do terminal", inputHtml(state, "terminal.shell", { placeholder: "Detectar automaticamente (bash → sh → ash → zsh)", mono: true }), {
        optional: true,
        hint: "Caminho absoluto dentro do container (ex.: <code>/bin/bash</code>). Vazio detecta automaticamente.",
      })}
      ${fieldHtml("Diretório inicial do terminal", inputHtml(state, "terminal.working_dir", { placeholder: "ex.: /app", mono: true }), {
        optional: true,
        hint: "Caminho absoluto usado como diretório inicial da sessão.",
      })}
    </div>
  </section>

  <section class="form-section">
    ${sectionHead("command", "Variáveis de ambiente do terminal", "Variáveis extras aplicadas apenas à sessão do terminal (não alteram o container).")}
    <div class="repeater" data-kv-container="term_env"></div>
    <div class="repeater-actions">
      <button type="button" class="btn btn-secondary btn-sm" data-kv-add="term_env">${icon("plus", 14)} Adicionar variável</button>
    </div>
  </section>`;
}

/* --------------------------------------------------------------------------
   Aba: Avançado
   -------------------------------------------------------------------------- */
export function paneAdvanced(state) {
  return `
  <section class="form-section">
    ${sectionHead("wrench", "Argumentos extras", "Opções adicionais repassadas ao <code>docker create</code>. Nesta versão, apenas <code>--add-host host:ip</code> é aceito (ex.: <code>--add-host api.local:10.0.0.5</code>). Separe múltiplos pares por espaço.")}
    <div class="field full">
      <label>Argumentos extras <span class="optional">opcional</span></label>
      ${argsTextarea(state, "spec.extra_args", 3, "ex.: --add-host api.local:10.0.0.5")}
      <div class="field-error"></div>
      <div class="hint">Use <code>--add-host host:ip</code> ou <code>--add-host=host:ip</code>; repita a opção para vários hosts. Para adicionar hosts, você também pode usar o campo <strong>Hosts extras</strong> na aba Rede. Valores não podem conter espaços.</div>
    </div>
  </section>
  <section class="form-section">
    ${sectionHead("info", "Como as alterações são aplicadas", "Entenda o fluxo de salvamento ao editar um container existente.")}
    <div class="detail-grid">
      <div class="detail-box full"><span>Salvar sem recriar</span><div class="val" style="font-weight:500">Salva a configuração e os comandos de terminal no perfil do DockPilot. O container em execução continua intacto; alterações estruturais ficam marcadas como <em>pendentes</em>.</div></div>
      <div class="detail-box full"><span>Salvar e aplicar</span><div class="val" style="font-weight:500">Recria o container com a nova configuração de forma transacional: o antigo é renomeado para backup, o novo é criado e iniciado (se o antigo estava em execução) e só então o backup é removido. Em caso de falha, o container original é restaurado automaticamente.</div></div>
      <div class="detail-box full"><span>Comandos de inicialização</span><div class="val" style="font-weight:500">Pertencem ao perfil do DockPilot (não ao container). São executados a cada nova sessão de terminal, mesmo depois de o container ser recriado ou reiniciado.</div></div>
    </div>
  </section>`;
}

export function renderPane(tabId, state, ctx = {}) {
  switch (tabId) {
    case "basic": return paneBasic(state, ctx);
    case "ports": return panePorts(state);
    case "volumes": return paneVolumes(state);
    case "env": return paneEnv(state);
    case "network": return paneNetwork(state, ctx.networkOptions || []);
    case "resources": return paneResources(state);
    case "security": return paneSecurity(state);
    case "health": return paneHealth(state);
    case "terminal": return paneTerminal(state);
    case "advanced": return paneAdvanced(state);
    default: return "";
  }
}

/* --------------------------------------------------------------------------
   Linhas de repeaters e pares chave/valor
   -------------------------------------------------------------------------- */
export function repeaterRowHtml(name, item, i) {
  const remove = `<button type="button" class="btn-icon btn-icon-sm danger" data-rep-remove="${name}" data-index="${i}" title="Remover">${icon("trash", 14)}</button>`;
  if (name === "ports") {
    return `
      <div class="repeater-row cols-port" data-rep="ports" data-index="${i}">
        <input class="input mono" data-rep-field="host_ip" value="${esc(item.host_ip)}" placeholder="IP (opcional)" autocomplete="off" spellcheck="false">
        <input class="input mono" data-rep-field="host_port" value="${esc(item.host_port)}" placeholder="Porta do host" inputmode="numeric" autocomplete="off">
        <input class="input mono" data-rep-field="container_port" value="${esc(item.container_port)}" placeholder="Porta do container *" inputmode="numeric" autocomplete="off">
        <select class="select" data-rep-field="protocol">
          ${["tcp", "udp", "sctp"].map((p) => `<option value="${p}"${item.protocol === p ? " selected" : ""}>${p.toUpperCase()}</option>`).join("")}
        </select>
        ${remove}
      </div>`;
  }
  if (name === "volumes") {
    const type = item.type || "volume";
    const isTmpfs = type === "tmpfs";
    const sourceField = isTmpfs ? "tmpfs_options" : "source";
    const sourceValue = isTmpfs ? (item.tmpfs_options || "") : (item.source || "");
    const sourcePlaceholder = isTmpfs ? "opções (ex.: size=64m,noexec)" : "origem (host ou volume)";
    return `
      <div class="repeater-row cols-volume" data-rep="volumes" data-index="${i}">
        <select class="select" data-rep-field="type">
          ${[["volume", "Volume nomeado"], ["bind", "Bind (host)"], ["tmpfs", "tmpfs"]].map(([v, label]) => `<option value="${v}"${type === v ? " selected" : ""}>${label}</option>`).join("")}
        </select>
        <input class="input mono" data-rep-field="${sourceField}" value="${esc(sourceValue)}" placeholder="${sourcePlaceholder}"${isTmpfs ? "" : ' list="volumes-datalist"'} autocomplete="off" spellcheck="false">
        <input class="input mono" data-rep-field="target" value="${esc(item.target)}" placeholder="/caminho/no/container" autocomplete="off" spellcheck="false">
        <label class="check-inline ro-cell" title="Montar somente leitura"><input type="checkbox" data-rep-field="read_only"${item.read_only ? " checked" : ""}> RO</label>
        ${remove}
      </div>`;
  }
  if (name === "networks") {
    const aliases = Array.isArray(item.aliases) ? item.aliases.join(", ") : "";
    return `
      <div class="repeater-row cols-network" data-rep="networks" data-index="${i}">
        <input class="input mono" data-rep-field="name" value="${esc(item.name)}" placeholder="nome-da-rede" list="networks-datalist" autocomplete="off" spellcheck="false">
        <input class="input mono" data-rep-field="ipv4_address" value="${esc(item.ipv4_address)}" placeholder="IP fixo (opcional)" autocomplete="off" spellcheck="false">
        <input class="input mono" data-rep-field="aliases" value="${esc(aliases)}" placeholder="alias1, alias2" autocomplete="off" spellcheck="false">
        ${remove}
      </div>`;
  }
  if (name === "ulimits") {
    return `
      <div class="repeater-row cols-ulimit" data-rep="ulimits" data-index="${i}">
        <input class="input mono" data-rep-field="name" value="${esc(item.name)}" placeholder="nofile" autocomplete="off" spellcheck="false">
        <input class="input mono" type="number" data-rep-field="soft" value="${esc(item.soft)}" placeholder="soft" inputmode="numeric">
        <input class="input mono" type="number" data-rep-field="hard" value="${esc(item.hard)}" placeholder="hard" inputmode="numeric">
        ${remove}
      </div>`;
  }
  return "";
}

export const KV_META = {
  env: { target: "spec.env", head: ["Variável", "Valor"], keyPlaceholder: "NOME_DA_VARIAVEL", valuePlaceholder: "valor", empty: "Nenhuma variável de ambiente definida.", addLabel: "Adicionar variável" },
  labels: { target: "spec.labels", head: ["Label", "Valor"], keyPlaceholder: "com.exemplo.ambiente", valuePlaceholder: "produção", empty: "Nenhuma label definida.", addLabel: "Adicionar label" },
  sysctls: { target: "spec.sysctls", head: ["Sysctl", "Valor"], keyPlaceholder: "net.ipv4.ip_forward", valuePlaceholder: "1", empty: "Nenhum sysctl configurado.", addLabel: "Adicionar sysctl" },
  log_opts: { target: "spec.log_opts", head: ["Opção", "Valor"], keyPlaceholder: "max-size", valuePlaceholder: "10m", empty: "Nenhuma opção de log configurada.", addLabel: "Adicionar opção" },
  term_env: { target: "terminal.env", head: ["Variável", "Valor"], keyPlaceholder: "NOME_DA_VARIAVEL", valuePlaceholder: "valor", empty: "Nenhuma variável de ambiente para o terminal.", addLabel: "Adicionar variável" },
};

export function kvRowHtml(name, row, i) {
  const meta = KV_META[name];
  return `
    <div class="repeater-row cols-kv" data-kv-row="${name}" data-index="${i}">
      <input class="input mono" data-kv-field="k" value="${esc(row.k)}" placeholder="${esc(meta.keyPlaceholder)}" autocomplete="off" spellcheck="false">
      <input class="input mono" data-kv-field="v" value="${esc(row.v)}" placeholder="${esc(meta.valuePlaceholder)}" autocomplete="off" spellcheck="false">
      <button type="button" class="btn-icon btn-icon-sm danger" data-kv-remove="${name}" data-index="${i}" title="Remover">${icon("trash", 14)}</button>
    </div>`;
}

export function kvHeadHtml(name) {
  const meta = KV_META[name];
  return `<div class="repeater-head cols-kv"><span>${esc(meta.head[0])}</span><span>${esc(meta.head[1])}</span><span></span></div>`;
}

/* --------------------------------------------------------------------------
   Pré-visualização do comando docker create
   -------------------------------------------------------------------------- */
function hasNum(value) {
  return value !== null && value !== undefined && value !== "" && Number.isFinite(Number(value));
}

export function previewTokens(state) {
  const s = state.spec;
  const toks = [{ text: "docker", cls: "cmd" }, { text: "create", cls: "cmd" }];
  const flag = (name, value) => {
    toks.push({ text: name, cls: "flag" });
    if (value !== undefined) toks.push({ text: String(value), cls: "val" });
  };
  const list = (flagName, values) => {
    for (const value of values || []) if (String(value).trim() !== "") flag(flagName, value);
  };

  if (s.name) flag("--name", s.name);
  if (s.auto_remove) flag("--rm");
  if (s.restart_policy && s.restart_policy !== "no") {
    const policy = s.restart_policy === "on-failure" && Number(s.restart_max_retries) > 0
      ? `on-failure:${Number(s.restart_max_retries)}` : s.restart_policy;
    flag("--restart", policy);
  }
  if (s.interactive) flag("-i");
  if (s.tty) flag("-t");
  if (s.user) flag("-u", s.user);
  if (s.working_dir) flag("-w", s.working_dir);
  if (s.hostname) flag("-h", s.hostname);
  if (s.domainname) flag("--domainname", s.domainname);
  if (s.platform) flag("--platform", s.platform);
  if (s.pull_policy) flag("--pull", s.pull_policy);
  if (s.privileged) flag("--privileged");
  if (s.read_only) flag("--read-only");
  if (s.init) flag("--init");

  for (const [key, value] of Object.entries(s.env || {})) flag("-e", `${key}=${value}`);
  for (const [key, value] of Object.entries(s.labels || {})) flag("--label", `${key}=${value}`);

  if (s.publish_all) flag("-P");
  for (const p of s.ports || []) {
    let host = "";
    if (p.host_port) host = `${p.host_ip ? `${p.host_ip}:` : ""}${p.host_port}:`;
    else if (p.host_ip) host = `${p.host_ip}::`;
    flag("-p", `${host}${p.container_port}/${p.protocol || "tcp"}`);
  }
  for (const v of s.volumes || []) {
    if (v.type === "tmpfs") {
      let readOnly = Boolean(v.read_only);
      const options = [];
      for (const rawToken of String(v.tmpfs_options || "").split(",")) {
        const token = rawToken.trim();
        if (!token) continue;
        if (token === "ro") readOnly = true;
        else if (token === "rw") readOnly = false;
        else options.push(token);
      }
      if (readOnly) options.unshift("ro");
      flag("--tmpfs", options.length ? `${v.target}:${options.join(",")}` : v.target);
      continue;
    }
    const source = v.source ? `${v.source}:` : "";
    flag("-v", `${source}${v.target}${v.read_only ? ":ro" : ""}`);
  }

  if ((s.networks || []).length) {
    const primary = s.networks[0];
    flag("--network", primary.name);
    if (primary.ipv4_address) flag("--ip", primary.ipv4_address);
    for (const alias of primary.aliases || []) if (String(alias).trim()) flag("--network-alias", alias);
  } else if (s.network_mode && s.network_mode !== "default") {
    flag("--network", s.network_mode);
  }

  list("--dns", s.dns);
  list("--dns-search", s.dns_search);
  list("--dns-opt", s.dns_opts);
  list("--add-host", s.extra_hosts);
  list("--cap-add", s.cap_add);
  list("--cap-drop", s.cap_drop);
  list("--security-opt", s.security_opt);
  list("--device", s.devices);
  list("--group-add", s.group_add);
  for (const [key, value] of Object.entries(s.sysctls || {})) flag("--sysctl", `${key}=${value}`);
  for (const u of s.ulimits || []) flag("--ulimit", `${u.name}=${Number(u.soft) || 0}:${Number(u.hard) || 0}`);

  if (hasNum(s.memory_mb)) flag("--memory", `${Number(s.memory_mb)}m`);
  if (hasNum(s.memory_swap_mb)) flag("--memory-swap", Number(s.memory_swap_mb) === -1 ? "-1" : `${Number(s.memory_swap_mb)}m`);
  if (hasNum(s.memory_reservation_mb)) flag("--memory-reservation", `${Number(s.memory_reservation_mb)}m`);
  if (hasNum(s.cpus)) flag("--cpus", String(Number(s.cpus)));
  if (hasNum(s.cpu_shares)) flag("--cpu-shares", String(Math.trunc(Number(s.cpu_shares))));
  if (s.cpuset_cpus) flag("--cpuset-cpus", s.cpuset_cpus);
  if (hasNum(s.pids_limit)) flag("--pids-limit", String(Math.trunc(Number(s.pids_limit))));
  if (hasNum(s.shm_size_mb)) flag("--shm-size", `${Number(s.shm_size_mb)}m`);
  if (s.oom_kill_disable) flag("--oom-kill-disable");
  if (hasNum(s.oom_score_adj)) flag("--oom-score-adj", String(Math.trunc(Number(s.oom_score_adj))));
  if (hasNum(s.stop_timeout)) flag("--stop-timeout", String(Math.trunc(Number(s.stop_timeout))));
  if (s.stop_signal) flag("--stop-signal", s.stop_signal);
  if (s.ipc_mode) flag("--ipc", s.ipc_mode);
  if (s.pid_mode) flag("--pid", s.pid_mode);
  if (s.uts_mode) flag("--uts", s.uts_mode);
  if (s.userns_mode) flag("--userns", s.userns_mode);
  if (s.runtime) flag("--runtime", s.runtime);
  if (s.gpus) flag("--gpus", s.gpus);
  if (s.cgroup_parent) flag("--cgroup-parent", s.cgroup_parent);

  if (s.no_healthcheck) flag("--no-healthcheck");
  else if (s.healthcheck?.enabled) {
    const hc = s.healthcheck;
    flag("--health-cmd", hc.command);
    if (hc.interval) flag("--health-interval", hc.interval);
    if (hc.timeout) flag("--health-timeout", hc.timeout);
    flag("--health-retries", String(Number(hc.retries) || 3));
    if (hc.start_period) flag("--health-start-period", hc.start_period);
    if (hc.start_interval) flag("--health-start-interval", hc.start_interval);
  }
  if (s.log_driver) flag("--log-driver", s.log_driver);
  for (const [key, value] of Object.entries(s.log_opts || {})) flag("--log-opt", `${key}=${value}`);
  for (const extra of s.extra_args || []) if (String(extra) !== "") toks.push({ text: String(extra), cls: "arg" });

  let effective = [];
  if ((s.entrypoint || []).length) {
    flag("--entrypoint", s.entrypoint[0]);
    effective = [...s.entrypoint.slice(1), ...(s.command || [])];
  } else if (s.clear_entrypoint) {
    toks.push({ text: "--entrypoint", cls: "flag" });
    toks.push({ text: "", show: '""', cls: "val" });
    effective = [...(s.command || [])];
  } else {
    effective = [...(s.command || [])];
  }

  if (s.image) toks.push({ text: s.image, cls: "image" });
  else toks.push({ text: "", show: "<imagem>", cls: "image" });
  for (const arg of effective) toks.push({ text: String(arg), cls: "arg" });
  return toks;
}

export function previewCommandText(state) {
  return joinArgs(previewTokens(state).map((t) => t.text));
}

export function previewSummaryHtml(state) {
  const s = state.spec;
  const netText = (s.networks || []).length
    ? s.networks.map((n) => n.name || "?").join(", ")
    : (s.network_mode || "bridge (padrão)");
  const ports = (s.ports || []).length;
  const volumes = (s.volumes || []).length;
  const initCount = (state.terminal.init_commands || []).length;
  const cells = [
    ["Imagem", s.image || "—"],
    ["Nome", s.name || "(automático)"],
    ["Portas", ports ? `${ports} publicada(s)` : (s.publish_all ? "-P (todas)" : "nenhuma")],
    ["Volumes", volumes ? `${volumes} montagem(ns)` : "nenhum"],
    ["Rede", netText],
    ["Init no terminal", initCount ? `${initCount} comando(s)${state.terminal.run_init === false ? " (desativados)" : ""}` : "nenhum"],
  ];
  return cells
    .map(([label, value]) => `<div class="preview-cell"><span>${esc(label)}</span><strong title="${esc(value)}">${esc(value)}</strong></div>`)
    .join("");
}
