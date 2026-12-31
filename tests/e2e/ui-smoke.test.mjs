import test, { after, before } from "node:test";
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const AUTH_USER = "operador";
const AUTH_PASSWORD = "senha-e2e-forte-123";

let pythonBin = "";
let chromium = null;
let server = null;
let serverLogs = "";
let browser = null;
let tempDir = "";
let baseUrl = "";

const overviewMock = {
  connected: true,
  version: { server_version: "27.3.1", api_version: "1.47" },
  info: {
    name: "docker-lab-01",
    server_version: "27.3.1",
    operating_system: "Debian GNU/Linux 12 (bookworm)",
    os_type: "linux",
    architecture: "x86_64",
    kernel_version: "6.1.0-28-amd64",
    cpus: 4,
    memory_total: 8589934592,
    driver: "overlay2",
    docker_root_dir: "/var/lib/docker",
    cgroup_version: "2",
    cgroup_driver: "systemd",
    default_runtime: "runc",
    live_restore_enabled: false,
    security_options: ["name=seccomp,profile=builtin"],
    warnings: [],
    containers: 2,
    containers_running: 2,
    containers_paused: 0,
    containers_stopped: 0,
    images: 2,
  },
  disk_usage: [
    { type: "Images", total_count: 2, active: 2, size: "322.2MB", reclaimable: "0B" },
    { type: "Containers", total_count: 2, active: 2, size: "0B", reclaimable: "0B" },
    { type: "Local Volumes", total_count: 2, active: 1, size: "12MB", reclaimable: "0B" },
    { type: "Build Cache", total_count: 0, active: 0, size: "0B", reclaimable: "0B" },
  ],
  app: { name: "DockPilot", version: "1.4.1" },
};

const settingsMock = {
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

const containersMock = [
  {
    id: "a".repeat(64),
    short_id: "aaaaaaaaaaaa",
    name: "nginx-proxy",
    image: "nginx:1.27-alpine",
    command: "nginx -g daemon off;",
    created_at: "2026-12-28 10:12:00 +0000 UTC",
    running_for: "3 days ago",
    ports: "0.0.0.0:80->80/tcp",
    state: "running",
    status: "Up 3 days",
    size: "0B",
    networks: "app-net",
    mounts: "nginx-certs",
    managed: true,
    terminal_commands: 0,
    has_pending_changes: false,
  },
  {
    id: "b".repeat(64),
    short_id: "bbbbbbbbbbbb",
    name: "postgres-main",
    image: "postgres:16-alpine",
    command: "docker-entrypoint.sh postgres",
    created_at: "2026-12-27 09:00:00 +0000 UTC",
    running_for: "4 days ago",
    ports: "127.0.0.1:5432->5432/tcp",
    state: "running",
    status: "Up 4 days",
    size: "0B",
    networks: "app-net",
    mounts: "pgdata",
    managed: true,
    terminal_commands: 0,
    has_pending_changes: false,
  },
  {
    id: "c".repeat(64),
    short_id: "cccccccccccc",
    name: "api-gateway",
    image: "ghcr.io/acme/gateway:1.8.2",
    command: "./gateway --config /etc/gateway.yml",
    created_at: "2026-12-31 01:10:00 +0000 UTC",
    running_for: "6 minutes ago",
    ports: "8080/tcp",
    state: "running",
    status: "Up 6 minutes (unhealthy)",
    size: "0B",
    networks: "app-net",
    mounts: "",
    managed: false,
    terminal_commands: 0,
    has_pending_changes: false,
  },
];

const imagesMock = [
  {
    id: `sha256:${"1".repeat(64)}`,
    short_id: "111111111111",
    repository: "nginx",
    tag: "1.27-alpine",
    reference: "nginx:1.27-alpine",
    display_name: "nginx:1.27-alpine",
    dangling: false,
    size: "48.2MB",
    created_since: "5 days ago",
    created_at: "2026-12-26 10:00:00 +0000 UTC",
    containers: "1",
    digest: "sha256:abc",
    unique_size: "48.2MB",
    labels: {},
  },
  {
    id: `sha256:${"2".repeat(64)}`,
    short_id: "222222222222",
    repository: "postgres",
    tag: "16-alpine",
    reference: "postgres:16-alpine",
    display_name: "postgres:16-alpine",
    dangling: false,
    size: "274MB",
    created_since: "2 weeks ago",
    created_at: "2026-12-17 10:00:00 +0000 UTC",
    containers: "1",
    digest: "sha256:def",
    unique_size: "274MB",
    labels: {},
  },
];

const statsMock = {
  timestamp: new Date().toISOString(),
  host: {
    cpus: 4,
    memory_total: 8589934592,
    server_version: "27.3.1",
    operating_system: "Debian GNU/Linux 12 (bookworm)",
    containers_running: 2,
    containers_paused: 0,
    containers_stopped: 0,
  },
  containers: [
    {
      name: "nginx-proxy",
      id: "aaaaaaaaaaaa",
      state: "running",
      status: "Up 3 days",
      cpu_percent: 1.8,
      mem_used: 48234496,
      mem_limit: 536870912,
      mem_percent: 8.98,
      net_rx: 84213760,
      net_tx: 321912832,
      block_read: 1048576,
      block_write: 2097152,
      pids: 9,
    },
    {
      name: "api-gateway",
      id: "cccccccccccc",
      state: "running",
      status: "Up 6 minutes (unhealthy)",
      health: "unhealthy",
      alerts: ["unhealthy"],
      cpu_percent: 38.6,
      mem_used: 268435456,
      mem_limit: 1073741824,
      mem_percent: 25,
      net_rx: 62914560,
      net_tx: 125829120,
      block_read: 5242880,
      block_write: 1048576,
      pids: 22,
    },
  ],
};

const volumesMock = [
  {
    name: "pgdata",
    driver: "local",
    mountpoint: "/var/lib/docker/volumes/pgdata/_data",
    created_at: "2026-12-27T09:00:00Z",
    labels: { app: "acme" },
    scope: "local",
  },
  {
    name: "nginx-certs",
    driver: "local",
    mountpoint: "/var/lib/docker/volumes/nginx-certs/_data",
    created_at: "2026-12-28T10:12:00Z",
    labels: {},
    scope: "local",
  },
];

const networksMock = [
  {
    name: "bridge",
    id: "b".repeat(64),
    driver: "bridge",
    scope: "local",
    builtin: true,
    internal: false,
    ipv6: false,
    created_at: "2026-12-01T00:00:00Z",
    labels: {},
  },
  {
    name: "app-net",
    id: "a".repeat(64),
    driver: "bridge",
    scope: "local",
    builtin: false,
    internal: false,
    ipv6: false,
    created_at: "2026-12-27T08:30:00Z",
    labels: { app: "acme" },
  },
];

const routes = [
  {
    name: "dashboard",
    hash: "#/",
    crumb: "Visão geral",
    title: "Visão geral · DockPilot",
    pageTitle: "Visão geral",
    markers: ["nginx-proxy", "postgres-main"],
  },
  {
    name: "containers",
    hash: "#/containers",
    crumb: "Containers",
    title: "Containers · DockPilot",
    pageTitle: "Containers",
    markers: ["nginx-proxy", "postgres-main"],
  },
  {
    name: "monitor",
    hash: "#/monitor",
    crumb: "Monitoramento",
    title: "Monitoramento · DockPilot",
    pageTitle: "Monitoramento",
    markers: ["api-gateway"],
  },
  {
    name: "images",
    hash: "#/images",
    crumb: "Imagens",
    title: "Imagens · DockPilot",
    pageTitle: "Imagens",
    markers: ["nginx:1.27-alpine", "postgres:16-alpine"],
  },
  {
    name: "apps",
    hash: "#/apps",
    crumb: "Aplicações",
    title: "Aplicações · DockPilot",
    pageTitle: "Aplicações",
    markers: ["Catálogo vazio", "Nenhum aplicativo foi retornado pelo catálogo."],
  },
  {
    name: "volumes",
    hash: "#/volumes",
    crumb: "Volumes",
    title: "Volumes · DockPilot",
    pageTitle: "Volumes",
    markers: ["pgdata", "nginx-certs"],
  },
  {
    name: "networks",
    hash: "#/networks",
    crumb: "Redes",
    title: "Redes · DockPilot",
    pageTitle: "Redes",
    markers: ["app-net", "bridge"],
  },
  {
    name: "settings",
    hash: "#/settings",
    crumb: "Configurações",
    title: "Configurações · DockPilot",
    pageTitle: "Configurações",
    markers: ["Nenhuma ação administrativa registrada ainda.", "Auditoria"],
  },
  {
    name: "help",
    hash: "#/help",
    crumb: "Ajuda",
    title: "Ajuda e guia rápido · DockPilot",
    pageTitle: "Ajuda e guia rápido",
    markers: ["O que o DockPilot faz por você?"],
  },
];

function findPython() {
  const candidates = [];
  if (process.env.DOCKPILOT_E2E_PYTHON) candidates.push(process.env.DOCKPILOT_E2E_PYTHON);
  candidates.push("/tmp/opencode/dp-venv/bin/python");
  candidates.push(path.join(ROOT, ".venv", "bin", "python"));
  candidates.push("python3");
  candidates.push("python");
  const tried = [];
  for (const candidate of candidates) {
    if (!candidate) continue;
    const hasPath = candidate.includes("/") || candidate.includes("\\");
    if (hasPath && !fs.existsSync(candidate)) {
      tried.push(`${candidate} (ausente)`);
      continue;
    }
    const probe = spawnSync(candidate, ["-c", "import fastapi, uvicorn"], {
      cwd: ROOT,
      encoding: "utf8",
      timeout: 15000,
    });
    if (!probe.error && probe.status === 0) return candidate;
    tried.push(`${candidate} (${probe.error?.message || probe.stderr?.trim() || `saída ${probe.status}`})`);
  }
  throw new Error(
    `Nenhum Python com FastAPI e Uvicorn encontrado para o E2E. Defina DOCKPILOT_E2E_PYTHON. Tentativas: ${tried.join("; ")}`
  );
}

async function loadPlaywright() {
  try {
    return await import("playwright");
  } catch (error) {
    const fallback = "/tmp/opencode/ui-browser/node_modules/playwright/index.mjs";
    if (fs.existsSync(fallback)) {
      return await import(pathToFileURL(fallback).href);
    }
    throw new Error(
      `Playwright não encontrado. Rode "npm ci" e "npx playwright install chromium". Detalhe: ${error.message}`
    );
  }
}

function freePort() {
  return new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.unref();
    probe.on("error", reject);
    probe.listen(0, "127.0.0.1", () => {
      const address = probe.address();
      const port = typeof address === "object" && address ? address.port : 0;
      probe.close((error) => (error ? reject(error) : resolve(port)));
    });
  });
}

function httpStatus(url, timeout = 1000) {
  return new Promise((resolve) => {
    const request = http.get(url, { timeout }, (response) => {
      response.resume();
      resolve(response.statusCode || 0);
    });
    request.on("timeout", () => {
      request.destroy();
      resolve(0);
    });
    request.on("error", () => resolve(0));
  });
}

async function waitForServer(url, child, timeoutMs = 25000) {
  const deadline = Date.now() + timeoutMs;
  let exited = false;
  let exitDetail = "";
  child.once("exit", (code, signal) => {
    exited = true;
    exitDetail = `código ${code}, sinal ${signal}`;
  });
  while (Date.now() < deadline) {
    if (exited) {
      throw new Error(`Servidor E2E encerrou antes de ficar pronto (${exitDetail}).\n${serverLogs}`);
    }
    const status = await httpStatus(url);
    if (status >= 200 && status < 500) return;
    await new Promise((resolve) => setTimeout(resolve, 150));
  }
  throw new Error(`Servidor E2E não respondeu em ${timeoutMs} ms em ${url}.\n${serverLogs}`);
}

async function stopServer(child) {
  if (!child || child.exitCode !== null || child.signalCode !== null) return;
  const exited = new Promise((resolve) => child.once("exit", resolve));
  try {
    child.kill("SIGTERM");
  } catch {
    return;
  }
  const timer = setTimeout(() => {
    try {
      child.kill("SIGKILL");
    } catch {
      /* processo já encerrado */
    }
  }, 5000);
  timer.unref?.();
  await Promise.race([exited, new Promise((resolve) => setTimeout(resolve, 6500))]);
  clearTimeout(timer);
}

function installApiMocks(page) {
  return page.route("**/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const pathname = url.pathname;

    // Login, logout e status de sessão usam o servidor real (login de verdade).
    if (pathname.startsWith("/api/auth/")) {
      return route.continue();
    }

    const json = (data, status = 200) =>
      route.fulfill({
        status,
        contentType: "application/json; charset=utf-8",
        body: JSON.stringify(data),
      });

    if (pathname === "/api/system/settings") return json(settingsMock);
    if (pathname === "/api/system/overview") return json(overviewMock);
    if (pathname === "/api/system/update") {
      return json({
        current_version: "1.4.1",
        latest_version: "1.4.1",
        update_available: false,
        release_url: "https://github.com/lalaio1/dockpilot/releases",
        enabled: true,
        checked: true,
        checked_at: "2026-12-31T12:00:00Z",
      });
    }
    if (pathname === "/api/system/stats") return json(statsMock);
    if (pathname === "/api/system/audit") {
      return json({ entries: [], total: 0, enabled: true, max_entries: 1000 });
    }
    if (pathname === "/api/system/events/stream") {
      return route.fulfill({
        status: 200,
        contentType: "text/event-stream; charset=utf-8",
        body: 'event: ready\ndata: {"ok":true}\n\n',
      });
    }
    if (pathname === "/api/containers") return json(containersMock);
    if (pathname === "/api/images") return json(imagesMock);
    if (pathname === "/api/images/store") {
      return json({ version: "e2e", categories: [], items: [] });
    }
    if (pathname === "/api/apps") {
      return json({ items: [], categories: [], total: 0, version: "e2e" });
    }
    if (pathname === "/api/volumes") return json(volumesMock);
    if (pathname === "/api/networks") return json(networksMock);
    if (request.method() !== "GET") {
      return json({ ok: true, message: "Operação simulada." });
    }
    return json({ detail: "Não encontrado" }, 404);
  });
}

async function loginReal(page, { user = AUTH_USER, password = AUTH_PASSWORD } = {}) {
  await page.goto(`${baseUrl}/login`, { waitUntil: "domcontentloaded" });
  await page.locator("#usuario").waitFor({ state: "visible" });
  await page.fill("#usuario", user);
  await page.fill("#senha", password);
  await Promise.all([
    page.waitForURL((url) => url.pathname === "/" && url.search === ""),
    page.click('button[type="submit"]'),
  ]);
  await page.waitForFunction(
    () =>
      document.querySelector("#topbar-crumb")?.textContent?.trim() === "Visão geral" &&
      Boolean(document.querySelector(".page-title"))
  );
}

async function waitForRoute(page, route) {
  try {
    await page.waitForFunction(
      ({ crumb, title, pageTitle, markers }) => {
        const crumbEl = document.getElementById("topbar-crumb");
        const titleEl = document.querySelector(".page-title");
        const text = document.body?.innerText || "";
        return (
          crumbEl?.textContent?.trim() === crumb &&
          document.title === title &&
          titleEl?.textContent?.trim() === pageTitle &&
          markers.every((marker) => text.includes(marker))
        );
      },
      {
        crumb: route.crumb,
        title: route.title,
        pageTitle: route.pageTitle,
        markers: route.markers,
      },
      { timeout: 15000 }
    );
  } catch (error) {
    const state = await page.evaluate(() => ({
      url: window.location.href,
      crumb: document.getElementById("topbar-crumb")?.textContent?.trim() || "",
      title: document.title,
      pageTitle: document.querySelector(".page-title")?.textContent?.trim() || "",
      text: (document.body?.innerText || "").slice(0, 400),
    }));
    throw new Error(
      `Rota "${route.name}" não carregou como esperado: ${JSON.stringify(state)}`,
      { cause: error }
    );
  }
}

before(async () => {
  pythonBin = findPython();
  const playwright = await loadPlaywright();
  chromium = playwright.chromium;

  const port = await freePort();
  tempDir = fs.mkdtempSync(path.join(os.tmpdir(), "dockpilot-e2e-"));
  const dataDir = path.join(tempDir, "data");
  const contextsDir = path.join(tempDir, "build-contexts");
  baseUrl = `http://127.0.0.1:${port}`;

  const env = {
    ...process.env,
    DOCKPILOT_AUTH: `${AUTH_USER}:${AUTH_PASSWORD}`,
    DOCKPILOT_DATA_DIR: dataDir,
    DOCKPILOT_BUILD_CONTEXTS_DIR: contextsDir,
    DOCKPILOT_UPDATE_CHECK: "0",
    PYTHONUNBUFFERED: "1",
  };
  for (const key of ["DOCKPILOT_AUTH_USER", "DOCKPILOT_AUTH_PASSWORD", "DOCKPILOT_BUILD_ROOT"]) {
    delete env[key];
  }

  server = spawn(
    pythonBin,
    [
      "-m",
      "uvicorn",
      "docker_admin.main:app",
      "--host",
      "127.0.0.1",
      "--port",
      String(port),
      "--log-level",
      "warning",
    ],
    {
      cwd: ROOT,
      env,
      stdio: ["ignore", "pipe", "pipe"],
    }
  );
  const appendLogs = (chunk) => {
    serverLogs = `${serverLogs}${chunk.toString()}`.slice(-12000);
  };
  server.stdout?.on("data", appendLogs);
  server.stderr?.on("data", appendLogs);
  await waitForServer(`${baseUrl}/login`, server);

  const launchOptions = { headless: true, args: ["--no-sandbox"] };
  if (process.env.DOCKPILOT_E2E_CHROMIUM) {
    launchOptions.executablePath = process.env.DOCKPILOT_E2E_CHROMIUM;
  } else {
    const localChrome = "/root/.cache/ms-playwright/chromium-1187/chrome-linux/chrome";
    if (fs.existsSync(localChrome)) launchOptions.executablePath = localChrome;
  }
  browser = await chromium.launch(launchOptions);
});

after(async () => {
  if (browser) {
    try {
      await browser.close();
    } catch {
      /* navegador já encerrado */
    }
  }
  await stopServer(server);
  if (tempDir) {
    fs.rmSync(tempDir, { recursive: true, force: true });
  }
});

test("login real: credenciais inválidas exibem erro e credenciais válidas abrem o painel", async () => {
  const context = await browser.newContext({
    viewport: { width: 1280, height: 900 },
    locale: "pt-BR",
  });
  const page = await context.newPage();
  const pageErrors = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));

  try {
    await installApiMocks(page);

    await page.goto(`${baseUrl}/`, { waitUntil: "domcontentloaded" });
    await page.waitForURL((url) => url.pathname === "/login");
    assert.equal(await page.locator("h1").innerText(), "Entrar");

    await page.fill("#usuario", AUTH_USER);
    await page.fill("#senha", "senha-incorreta");
    await Promise.all([
      page.waitForURL((url) => url.pathname === "/login" && url.searchParams.get("erro") === "1"),
      page.click('button[type="submit"]'),
    ]);
    const alertText = (await page.locator('[role="alert"]').innerText()).trim();
    assert.equal(alertText, "Usuário ou senha incorretos. Tente novamente.");

    await page.fill("#usuario", AUTH_USER);
    await page.fill("#senha", AUTH_PASSWORD);
    await Promise.all([
      page.waitForURL((url) => url.pathname === "/" && url.search === ""),
      page.click('button[type="submit"]'),
    ]);

    await page.waitForFunction(
      () =>
        document.querySelector("#topbar-crumb")?.textContent?.trim() === "Visão geral" &&
        Boolean(document.querySelector(".page-title"))
    );
    await page.locator("#logout-form").waitFor({ state: "visible" });
    assert.equal(await page.title(), "Visão geral · DockPilot");
    assert.equal(await page.locator(".page-title").innerText(), "Visão geral");
    assert.deepEqual(pageErrors, []);
  } finally {
    await context.close();
  }
});

test("páginas SPA carregam com API mockada e o modal de build oferece as três origens", async () => {
  const context = await browser.newContext({
    viewport: { width: 1280, height: 900 },
    locale: "pt-BR",
  });
  const page = await context.newPage();
  const pageErrors = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));

  try {
    await installApiMocks(page);
    await loginReal(page);

    for (const route of routes) {
      await page.goto(`${baseUrl}/${route.hash}`, { waitUntil: "domcontentloaded" });
      await waitForRoute(page, route);
    }

    await page.goto(`${baseUrl}/#/images`, { waitUntil: "domcontentloaded" });
    await waitForRoute(page, routes.find((route) => route.name === "images"));

    await page.locator('button[data-action="build"]').click();
    const modal = page.locator(".modal.build-modal");
    await modal.waitFor({ state: "visible" });

    const sourceValues = await page.$$eval(
      'input[name="build-context-source"]',
      (inputs) => inputs.map((input) => input.value)
    );
    assert.deepEqual(sourceValues, ["server", "upload", "git"]);

    const paneValues = await page.$$eval(".build-modal [data-build-pane]", (panes) =>
      panes.map((pane) => pane.dataset.buildPane)
    );
    assert.deepEqual(paneValues, ["server", "upload", "git"]);

    const serverPane = page.locator('.build-modal [data-build-pane="server"]');
    const uploadPane = page.locator('.build-modal [data-build-pane="upload"]');
    const gitPane = page.locator('.build-modal [data-build-pane="git"]');
    assert.equal(await serverPane.isVisible(), true);
    assert.equal(await uploadPane.isVisible(), false);
    assert.equal(await gitPane.isVisible(), false);

    await page.locator('label.build-source-option:has(input[value="upload"])').click();
    assert.equal(
      await page.locator('input[name="build-context-source"][value="upload"]').isChecked(),
      true
    );
    await uploadPane.waitFor({ state: "visible" });
    assert.equal(await serverPane.isVisible(), false);
    assert.equal(await gitPane.isVisible(), false);
    assert.equal(await page.locator("#build-context-file").isVisible(), true);
    assert.equal(await page.locator("#build-dockerfile-editor").isVisible(), true);
    assert.match(await page.locator(".build-managed-head").innerText(), /Contexto gerenciado/);

    await page.locator('label.build-source-option:has(input[value="git"])').click();
    assert.equal(
      await page.locator('input[name="build-context-source"][value="git"]').isChecked(),
      true
    );
    await gitPane.waitFor({ state: "visible" });
    assert.equal(await uploadPane.isVisible(), false);
    assert.equal(await serverPane.isVisible(), false);
    assert.equal(await page.locator("#build-context-git-url").isVisible(), true);
    assert.equal(await page.locator("#build-context-git-ref").isVisible(), true);

    assert.deepEqual(pageErrors, []);
  } finally {
    await context.close();
  }
});
