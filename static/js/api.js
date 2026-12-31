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
let activeAbortSignal = null;

function abortError(message = "Operação cancelada.") {
  if (typeof DOMException === "function") {
    return new DOMException(message, "AbortError");
  }
  const error = new Error(message);
  error.name = "AbortError";
  return error;
}

/* Executa uma chamada síncrona de helper que delega a request() usando um
   AbortSignal temporário, sem alterar as assinaturas públicas dos helpers. */
function withAbortSignal(signal, fn) {
  if (!signal) return fn();
  if (signal.aborted) return Promise.reject(abortError());
  const previous = activeAbortSignal;
  activeAbortSignal = signal;
  try {
    return fn();
  } finally {
    activeAbortSignal = previous;
  }
}

async function request(path, { method = "GET", body, signal } = {}) {
  const headers = { Accept: "application/json" };
  const effectiveSignal = signal ?? activeAbortSignal;
  const init = { method, headers, signal: effectiveSignal };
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

async function streamSse(path, {
  method = "GET",
  body,
  signal,
  onEvent,
  onProgress,
  onError,
  onDone,
  headers = {},
} = {}) {
  const requestHeaders = { Accept: "text/event-stream", ...headers };
  const init = {
    method,
    headers: requestHeaders,
    cache: "no-store",
    signal,
  };
  if (body !== undefined) {
    requestHeaders["Content-Type"] = "application/json";
    init.body = typeof body === "string" ? body : JSON.stringify(body);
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
  if (!response.body) {
    throw new ApiError("Streaming não suportado pelo navegador.", { status: response.status });
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let eventName = "message";
  let dataLines = [];

  const dispatch = () => {
    if (!dataLines.length) {
      eventName = "message";
      return;
    }
    const raw = dataLines.join("\n");
    let data = raw;
    try { data = JSON.parse(raw); } catch { data = raw; }
    const currentEvent = eventName;
    eventName = "message";
    dataLines = [];
    try {
      onEvent?.({ event: currentEvent, data });
      if (currentEvent === "progress") onProgress?.(data);
      else if (currentEvent === "error") onError?.(data);
      else if (currentEvent === "done") onDone?.(data);
    } catch (error) {
      console.error("Erro ao processar evento do stream:", error);
    }
  };

  const handleLine = (line) => {
    if (line === "") {
      dispatch();
      return;
    }
    if (line.startsWith(":")) return;
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "event") eventName = value || "message";
    else if (field === "data") dataLines.push(value);
  };

  try {
    while (true) {
      let chunk;
      try {
        chunk = await reader.read();
      } catch (error) {
        if (error?.name === "AbortError") throw error;
        throw new ApiError("Conexão com o stream interrompida.", { status: 0 });
      }
      if (chunk.done) break;
      buffer += decoder.decode(chunk.value, { stream: true });
      let index;
      while ((index = buffer.indexOf("\n")) >= 0) {
        let line = buffer.slice(0, index);
        buffer = buffer.slice(index + 1);
        if (line.endsWith("\r")) line = line.slice(0, -1);
        handleLine(line);
      }
    }
    buffer += decoder.decode();
    if (buffer) {
      const line = buffer.endsWith("\r") ? buffer.slice(0, -1) : buffer;
      handleLine(line);
    }
    dispatch();
  } finally {
    try { reader.releaseLock(); } catch { /* ignore */ }
  }
  return { status: response.status };
}

async function streamImageOperation(path, payload, { signal, onProgress, onEvent } = {}) {
  let result = null;
  let failure = null;
  let progressSeen = false;
  await streamSse(path, {
    method: "POST",
    body: payload,
    signal,
    onEvent: ({ event, data }) => {
      if (event === "progress") {
        const line = typeof data === "string"
          ? data
          : String(data?.line ?? data?.text ?? "");
        const streamName = (data && typeof data === "object")
          ? String(data.stream || "stdout")
          : "stdout";
        if (line.trim()) progressSeen = true;
        if (line) onProgress?.({ line, stream: streamName, raw: data });
      } else if (event === "done") {
        result = data;
      } else if (event === "error") {
        failure = data;
      }
      onEvent?.({ event, data });
    },
  });
  if (failure) {
    const message = typeof failure === "string"
      ? failure
      : String(failure?.message || failure?.detail || "A operação não foi concluída.");
    const error = new ApiError(message, {
      status: 0,
      hint: (failure && typeof failure === "object") ? (failure.hint || "") : "",
      details: (failure && typeof failure === "object") ? (failure.details || "") : "",
      data: failure,
    });
    error.progressSeen = progressSeen;
    error.streamError = failure;
    throw error;
  }
  if (!result) {
    throw new ApiError("O stream terminou sem confirmação da operação.", { status: 0 });
  }
  return result;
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
  streamSse,
  withAbortSignal,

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
    audit: (limit = 200) => request(`/api/system/audit${qs({ limit })}`),
    clearAudit: () => request("/api/system/audit", { method: "DELETE" }),
    eventsStreamUrl: () => "/api/system/events/stream",
    update: (force = false) => request(`/api/system/update${qs({ force })}`),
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
    logsStreamUrl: (name, { tail = 200, timestamps = false } = {}) =>
      `/api/containers/${enc(name)}/logs/stream${qs({ tail, timestamps })}`,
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
    saveFile: (name, path, content) =>
      request(`/api/containers/${enc(name)}/files/content`, {
        method: "PUT",
        body: { path, content },
      }),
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
    uploadFileWithProgress: (
      name,
      path,
      filename,
      file,
      { overwrite = false, onProgress, signal } = {}
    ) =>
      new Promise((resolve, reject) => {
        const abortError = () => {
          if (typeof DOMException === "function") {
            return new DOMException("Envio cancelado.", "AbortError");
          }
          const error = new Error("Envio cancelado.");
          error.name = "AbortError";
          return error;
        };
        if (signal?.aborted) {
          reject(abortError());
          return;
        }
        const xhr = new XMLHttpRequest();
        let settled = false;
        const cleanup = () => {
          try { signal?.removeEventListener?.("abort", onAbortSignal); } catch { /* ignore */ }
        };
        const finishAbort = () => {
          if (settled) return;
          settled = true;
          cleanup();
          reject(abortError());
        };
        const onAbortSignal = () => {
          try { xhr.abort(); } catch { /* ignore */ }
          finishAbort();
        };
        xhr.open(
          "POST",
          `/api/containers/${enc(name)}/files/upload${qs({ path, filename, overwrite })}`
        );
        xhr.setRequestHeader("Accept", "application/json");
        xhr.setRequestHeader("Content-Type", "application/octet-stream");
        xhr.responseType = "text";
        xhr.upload.onprogress = (event) => {
          const loaded = Math.max(0, Number(event?.loaded) || 0);
          const total = Math.max(
            0,
            Number(event?.total) || (Number.isFinite(file?.size) ? Number(file.size) : 0)
          );
          const percent = total > 0
            ? Math.min(100, Math.max(0, Math.round((loaded / total) * 100)))
            : 0;
          onProgress?.({ loaded, total, percent });
        };
        xhr.onload = () => {
          if (settled) return;
          settled = true;
          cleanup();
          let data = null;
          const text = xhr.responseText || "";
          if (text) {
            try { data = JSON.parse(text); } catch { data = null; }
          }
          if (xhr.status >= 200 && xhr.status < 300) {
            resolve(data);
            return;
          }
          if (xhr.status === 401 && data?.auth_required && !redirectingToLogin) {
            redirectingToLogin = true;
            window.location.assign("/login");
          }
          let message = data?.detail;
          if (!message) {
            if (xhr.status === 404) message = "Recurso não encontrado.";
            else if (xhr.status === 500) message = "Erro interno no servidor DockPilot.";
            else message = `A requisição falhou (HTTP ${xhr.status}).`;
          }
          if (typeof message !== "string") message = JSON.stringify(message);
          reject(new ApiError(message, {
            status: xhr.status,
            hint: data?.hint || "",
            details: data?.docker_error || "",
            data,
          }));
        };
        xhr.onerror = () => {
          if (settled) return;
          settled = true;
          cleanup();
          reject(new ApiError("Não foi possível conectar ao servidor do DockPilot.", {
            status: 0,
            hint: "Verifique se o aplicativo ainda está em execução e tente novamente.",
          }));
        };
        xhr.onabort = () => {
          finishAbort();
        };
        if (signal) signal.addEventListener("abort", onAbortSignal, { once: true });
        try {
          xhr.send(file);
        } catch (error) {
          if (settled) return;
          settled = true;
          cleanup();
          reject(new ApiError(error?.message || "Não foi possível enviar o arquivo.", { status: 0 }));
        }
      }),
    createEntry: (name, payload) =>
      request(`/api/containers/${enc(name)}/files/create`, { method: "POST", body: payload }),
    renameEntry: (name, payload) =>
      request(`/api/containers/${enc(name)}/files/rename`, { method: "POST", body: payload }),
    moveEntries: (name, payload) =>
      request(`/api/containers/${enc(name)}/files/move`, { method: "POST", body: payload }),
    deleteEntries: (name, payload) =>
      request(`/api/containers/${enc(name)}/files/delete`, { method: "POST", body: payload }),
  },

  images: {
    list: () => request("/api/images"),
    store: (category = "", q = "") => request(`/api/images/store${qs({ category, q })}`),
    inspect: (reference) => request(`/api/images/inspect${qs({ reference })}`),
    pull: (payload) => request("/api/images/pull", { method: "POST", body: payload }),
    pullStream: (payload, options = {}) =>
      streamImageOperation("/api/images/pull/stream", payload, options),
    run: (payload) => request("/api/images/run", { method: "POST", body: payload }),
    remove: (reference, force = false) =>
      request(`/api/images/remove${qs({ reference })}`, { method: "POST", body: { force } }),
    prune: (all = false) => request("/api/images/prune", { method: "POST", body: { all } }),
    tag: (source, target) => request("/api/images/tag", { method: "POST", body: { source, target } }),
    build: (payload) => request("/api/images/build", { method: "POST", body: payload }),
    buildStream: (payload, options = {}) =>
      streamImageOperation("/api/images/build/stream", payload, options),
    uploadBuildContext: (file, { filename = "", onProgress, signal } = {}) =>
      new Promise((resolve, reject) => {
        const abortUploadError = () => {
          if (typeof DOMException === "function") {
            return new DOMException("Envio cancelado.", "AbortError");
          }
          const error = new Error("Envio cancelado.");
          error.name = "AbortError";
          return error;
        };
        if (signal?.aborted) {
          reject(abortUploadError());
          return;
        }
        const xhr = new XMLHttpRequest();
        let settled = false;
        const cleanup = () => {
          try { signal?.removeEventListener?.("abort", onAbortSignal); } catch { /* ignore */ }
        };
        const finishAbort = () => {
          if (settled) return;
          settled = true;
          cleanup();
          reject(abortUploadError());
        };
        const onAbortSignal = () => {
          try { xhr.abort(); } catch { /* ignore */ }
          finishAbort();
        };
        const uploadName = filename || file?.name || "";
        xhr.open(
          "POST",
          `/api/images/contexts/upload${qs({ filename: uploadName })}`
        );
        xhr.setRequestHeader("Accept", "application/json");
        xhr.setRequestHeader("Content-Type", "application/octet-stream");
        xhr.responseType = "text";
        xhr.upload.onprogress = (event) => {
          const loaded = Math.max(0, Number(event?.loaded) || 0);
          const total = Math.max(
            0,
            Number(event?.total) || (Number.isFinite(file?.size) ? Number(file.size) : 0)
          );
          const percent = total > 0
            ? Math.min(100, Math.max(0, Math.round((loaded / total) * 100)))
            : 0;
          onProgress?.({ loaded, total, percent });
        };
        xhr.onload = () => {
          if (settled) return;
          settled = true;
          cleanup();
          let data = null;
          const text = xhr.responseText || "";
          if (text) {
            try { data = JSON.parse(text); } catch { data = null; }
          }
          if (xhr.status >= 200 && xhr.status < 300) {
            resolve(data);
            return;
          }
          if (xhr.status === 401 && data?.auth_required && !redirectingToLogin) {
            redirectingToLogin = true;
            window.location.assign("/login");
          }
          let message = data?.detail;
          if (!message) {
            if (xhr.status === 404) message = "Recurso não encontrado.";
            else if (xhr.status === 500) message = "Erro interno no servidor DockPilot.";
            else message = `A requisição falhou (HTTP ${xhr.status}).`;
          }
          if (typeof message !== "string") message = JSON.stringify(message);
          reject(new ApiError(message, {
            status: xhr.status,
            hint: data?.hint || "",
            details: data?.docker_error || "",
            data,
          }));
        };
        xhr.onerror = () => {
          if (settled) return;
          settled = true;
          cleanup();
          reject(new ApiError("Não foi possível conectar ao servidor do DockPilot.", {
            status: 0,
            hint: "Verifique se o aplicativo ainda está em execução e tente novamente.",
          }));
        };
        xhr.onabort = () => {
          finishAbort();
        };
        if (signal) signal.addEventListener("abort", onAbortSignal, { once: true });
        try {
          xhr.send(file);
        } catch (error) {
          if (settled) return;
          settled = true;
          cleanup();
          reject(new ApiError(error?.message || "Não foi possível enviar o contexto.", { status: 0 }));
        }
      }),
    createGitContext: (payload) =>
      request("/api/images/contexts/git", { method: "POST", body: payload }),
    deleteContext: (contextId) =>
      request(`/api/images/contexts/${enc(contextId)}`, { method: "DELETE" }),
  },

  apps: {
    list: (category = "", q = "") => request(`/api/apps${qs({ category, q })}`),
    get: (id) => request(`/api/apps/${enc(id)}`),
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
