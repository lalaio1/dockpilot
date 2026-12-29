/* ==========================================================================
   DockPilot — cliente da API REST
   ========================================================================== */

export class ApiError extends Error {
  constructor(message, { status = 0, hint = "", details = "", data = null } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.hint = hint;
    this.details = details;
    this.data = data;
  }
}

let redirectingToLogin = false;

async function request(path, { method = "GET", body, signal } = {}) {
  const headers = { Accept: "application/json" };
  const init = { method, headers, signal };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }

  let response;
  try {
    response = await fetch(path, init);
  } catch (error) {
    if (error?.name === "AbortError") throw error;
    throw new ApiError("Não foi possível conectar ao servidor do DockPilot.", {
      status: 0,
      hint: "Verifique se o aplicativo ainda está em execução e tente novamente.",
    });
  }

  let data = null;
  const text = await response.text();
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = null;
    }
  }

  if (!response.ok) {
    if (response.status === 401 && data?.auth_required && !redirectingToLogin) {
      redirectingToLogin = true;
      window.location.assign("/login");
    }
    let message = data?.detail;
    if (!message) {
      if (response.status === 404) message = "Recurso não encontrado.";
      else if (response.status === 500) message = "Erro interno no servidor DockPilot.";
      else message = `A requisição falhou (HTTP ${response.status}).`;
    }
    if (typeof message !== "string") message = JSON.stringify(message);
    throw new ApiError(message, {
      status: response.status,
      hint: data?.hint || "",
      details: data?.docker_error || "",
      data,
    });
  }
  return data;
}

async function rawRequest(path, { method = "GET", body, headers = {}, signal } = {}) {
  const init = { method, headers: { Accept: "application/json", ...headers }, signal };
  if (body !== undefined) init.body = body;
  let response;
  try {
    response = await fetch(path, init);
  } catch (error) {
    if (error?.name === "AbortError") throw error;
    throw new ApiError("Não foi possível conectar ao servidor do DockPilot.", {
      status: 0,
      hint: "Verifique se o aplicativo ainda está em execução e tente novamente.",
    });
  }
  if (!response.ok) {
    let data = null;
    try {
      const text = await response.text();
      if (text) {
        try { data = JSON.parse(text); } catch { data = null; }
      }
    } catch { data = null; }
    if (response.status === 401 && data?.auth_required && !redirectingToLogin) {
      redirectingToLogin = true;
      window.location.assign("/login");
    }
    let message = data?.detail;
    if (!message) {
      if (response.status === 404) message = "Recurso não encontrado.";
      else if (response.status === 500) message = "Erro interno no servidor DockPilot.";
      else message = `A requisição falhou (HTTP ${response.status}).`;
    }
    if (typeof message !== "string") message = JSON.stringify(message);
    throw new ApiError(message, {
      status: response.status,
      hint: data?.hint || "",
      details: data?.docker_error || "",
      data,
    });
  }
  return response;
}

function dispositionFilename(disposition, fallback = "download") {
  const header = String(disposition || "");
  let raw = "";
  const star = header.match(/filename\*\s*=\s*UTF-8''([^;]+)/i);
  if (star) {
    try { raw = decodeURIComponent(star[1].trim().replace(/^"|"$/g, "")); } catch { raw = ""; }
  }
  if (!raw) {
    const plain = header.match(/filename\s*=\s*"?([^";]+)"?/i);
    if (plain) raw = plain[1].trim();
  }
  return (raw || fallback || "download").replace(/[\\/:*?"<>|\r\n]/g, "_") || "download";
}

async function downloadBlob(path, fallbackName, { method = "GET", body, headers = {}, signal } = {}) {
  const response = await rawRequest(path, { method, body, headers, signal });
  const filename = dispositionFilename(response.headers.get("Content-Disposition"), fallbackName);
  const meta = {
    filename,
    entries: Number(response.headers.get("X-DockPilot-Archive-Entries") || 0),
    files: Number(response.headers.get("X-DockPilot-Archive-Files") || 0),
    bytes: Number(response.headers.get("X-DockPilot-Archive-Bytes") || 0),
    skippedSymlinks: Number(response.headers.get("X-DockPilot-Skipped-Symlinks") || 0),
    skippedOther: Number(response.headers.get("X-DockPilot-Skipped-Other") || 0),
    skippedUnreadable: Number(response.headers.get("X-DockPilot-Skipped-Unreadable") || 0),
  };
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  try {
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = filename;
    anchor.rel = "noopener";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 4000);
  }
  return meta;
}

const enc = encodeURIComponent;

function qs(params = {}) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

export const api = {
  request,

  auth: {
    status: () => request("/api/auth/status"),
  },

  system: {
    overview: () => request("/api/system/overview"),
    settings: () => request("/api/system/settings"),
    saveSettings: (payload) => request("/api/system/settings", { method: "PUT", body: payload }),
    health: () => request("/api/system/health"),
    stats: () => request("/api/system/stats"),
    cleanupPreview: () => request("/api/system/cleanup-preview"),
    cleanup: (payload) => request("/api/system/cleanup", { method: "POST", body: payload }),
    backup: () => request("/api/system/backup"),
    downloadBackup: () => downloadFile("/api/system/backup", "dockpilot-backup.json"),
    restore: (payload) => request("/api/system/restore", { method: "POST", body: payload }),
  },

  containers: {
    list: () => request("/api/containers"),
    get: (name) => request(`/api/containers/${enc(name)}`),
    bulk: (names, action) => request("/api/containers/bulk", { method: "POST", body: { names, action } }),
    create: (payload) => request("/api/containers", { method: "POST", body: payload }),
    editData: (name) => request(`/api/containers/${enc(name)}/edit-data`),
    cloneData: (name) => request(`/api/containers/${enc(name)}/edit-data${qs({ allow_profile: true })}`),
    updateConfig: (name, payload) => request(`/api/containers/${enc(name)}/config`, { method: "PUT", body: payload }),
    remove: (name, { force = false, volumes = false, keep_profile = false } = {}) =>
      request(`/api/containers/${enc(name)}${qs({ force, volumes, keep_profile })}`, { method: "DELETE" }),
    action: (name, action) => request(`/api/containers/${enc(name)}/action/${enc(action)}`, { method: "POST" }),
    logs: (name, { tail = 200, timestamps = false } = {}) =>
      request(`/api/containers/${enc(name)}/logs${qs({ tail, timestamps })}`),
    exec: (name, payload) => request(`/api/containers/${enc(name)}/exec`, { method: "POST", body: payload }),
    openHostTerminal: (name, payload = {}) =>
      request(`/api/containers/${enc(name)}/open-terminal`, { method: "POST", body: payload }),
    terminalConfig: (name) => request(`/api/containers/${enc(name)}/terminal-config`),
    saveTerminalConfig: (name, terminal) =>
      request(`/api/containers/${enc(name)}/terminal-config`, { method: "PUT", body: { terminal } }),
    terminalWsUrl: (name, cols, rows) => {
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      return `${proto}//${window.location.host}/api/containers/${enc(name)}/terminal/ws${qs({ cols, rows })}`;
    },
    files: (name, path = "/") => request(`/api/containers/${enc(name)}/files${qs({ path })}`),
    previewFile: (name, path) =>
      request(`/api/containers/${enc(name)}/files/preview${qs({ path })}`),
    downloadFile: (name, path, fallbackName = "arquivo") =>
      downloadBlob(`/api/containers/${enc(name)}/files/download${qs({ path })}`, fallbackName),
    downloadArchive: (name, paths) =>
      downloadBlob(`/api/containers/${enc(name)}/files/archive`, "arquivos.tar.gz", {
        method: "POST",
        body: JSON.stringify({ paths }),
        headers: { "Content-Type": "application/json" },
      }),
    uploadFile: async (name, path, filename, file, { overwrite = false } = {}) => {
      const response = await rawRequest(
        `/api/containers/${enc(name)}/files/upload${qs({ path, filename, overwrite })}`,
        {
          method: "POST",
          body: file,
          headers: { "Content-Type": "application/octet-stream" },
        }
      );
      return response.json();
    },
  },

  images: {
    list: () => request("/api/images"),
    store: (category = "", q = "") => request(`/api/images/store${qs({ category, q })}`),
    inspect: (reference) => request(`/api/images/inspect${qs({ reference })}`),
    pull: (payload) => request("/api/images/pull", { method: "POST", body: payload }),
    run: (payload) => request("/api/images/run", { method: "POST", body: payload }),
    remove: (reference, force = false) =>
      request(`/api/images/remove${qs({ reference })}`, { method: "POST", body: { force } }),
    prune: (all = false) => request("/api/images/prune", { method: "POST", body: { all } }),
    tag: (source, target) => request("/api/images/tag", { method: "POST", body: { source, target } }),
    build: (payload) => request("/api/images/build", { method: "POST", body: payload }),
  },

  profiles: {
    list: () => request("/api/profiles"),
    get: (name) => request(`/api/profiles/${enc(name)}`),
  },

  volumes: {
    list: () => request("/api/volumes"),
    inspect: (name) => request(`/api/volumes/${enc(name)}`),
    create: (payload) => request("/api/volumes", { method: "POST", body: payload }),
    prune: () => request("/api/volumes/prune", { method: "POST", body: {} }),
    remove: (name, force = false) => request(`/api/volumes/${enc(name)}${qs({ force })}`, { method: "DELETE" }),
  },

  networks: {
    list: () => request("/api/networks"),
    inspect: (name) => request(`/api/networks/${enc(name)}`),
    create: (payload) => request("/api/networks", { method: "POST", body: payload }),
    prune: () => request("/api/networks/prune", { method: "POST", body: {} }),
    remove: (name) => request(`/api/networks/${enc(name)}`, { method: "DELETE" }),
  },
};

/* --------------------------------------------------------------------------
   Download autenticado (backup)
   -------------------------------------------------------------------------- */
async function downloadFile(path, fallbackName) {
  let response;
  try {
    response = await fetch(path, { headers: { Accept: "application/json" } });
  } catch {
    throw new ApiError("Não foi possível conectar ao servidor do DockPilot.", {
      status: 0,
      hint: "Verifique se o aplicativo ainda está em execução e tente novamente.",
    });
  }
  if (!response.ok) {
    let data = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }
    if (response.status === 401 && data?.auth_required && !redirectingToLogin) {
      redirectingToLogin = true;
      window.location.assign("/login");
    }
    const message =
      (typeof data?.detail === "string" && data.detail) ||
      (response.status === 404 ? "Recurso não encontrado." : `A requisição falhou (HTTP ${response.status}).`);
    throw new ApiError(message, { status: response.status, hint: data?.hint || "", data });
  }
  const disposition = response.headers.get("Content-Disposition") || "";
  const match = disposition.match(/filename="?([^";]+)"?/i);
  const filename = (match && match[1] ? match[1] : fallbackName).replace(/[\\/:*?"<>|]/g, "_");
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  try {
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = filename;
    anchor.rel = "noopener";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 4000);
  }
  return filename;
}
