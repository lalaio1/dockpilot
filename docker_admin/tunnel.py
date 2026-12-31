from __future__ import annotations

import hashlib
import hmac
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path
from urllib.parse import quote, urlsplit

from . import config
from . import platform_compat as plat

CLOUDFLARED_VERSION = "2026.12.2"
RELEASE_BASE = (
    f"https://github.com/cloudflare/cloudflared/releases/download/{CLOUDFLARED_VERSION}"
)
MIN_BINARY_SIZE = 1_000_000
MAX_BINARY_SIZE = 120_000_000
TOOLS_DIR = config.BASE_DIR / ".tools"
LAUNCHER_PATH = Path(__file__).resolve().with_name("tunnel_launcher.py")
TUNNEL_URL_RE = re.compile(
    r"https://[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.trycloudflare\.com(?![A-Za-z0-9.-])"
)
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_RESERVED_HOSTS = {"api.trycloudflare.com", "www.trycloudflare.com", "trycloudflare.com"}
DOH_ENDPOINTS = (
    "https://cloudflare-dns.com/dns-query",
    "https://dns.google/resolve",
)
MAX_DOH_RESPONSE = 64 * 1024
_DNS_ADDRESS_TYPES = frozenset({1, 5, 28})
READINESS_POLL_INTERVAL = 3.0
READINESS_TIMEOUT = 900.0

_ASSETS = {
    ("linux", "x86_64"): "cloudflared-linux-amd64",
    ("linux", "amd64"): "cloudflared-linux-amd64",
    ("linux", "aarch64"): "cloudflared-linux-arm64",
    ("linux", "arm64"): "cloudflared-linux-arm64",
    ("linux", "armv7l"): "cloudflared-linux-arm",
    ("linux", "armv6l"): "cloudflared-linux-arm",
    ("linux", "armhf"): "cloudflared-linux-armhf",
    ("linux", "i386"): "cloudflared-linux-386",
    ("linux", "i686"): "cloudflared-linux-386",
    ("linux", "x86"): "cloudflared-linux-386",
    ("windows", "amd64"): "cloudflared-windows-amd64.exe",
    ("windows", "x86_64"): "cloudflared-windows-amd64.exe",
    ("windows", "arm64"): "cloudflared-windows-amd64.exe",
    ("windows", "i386"): "cloudflared-windows-386.exe",
    ("windows", "i686"): "cloudflared-windows-386.exe",
    ("windows", "x86"): "cloudflared-windows-386.exe",
}

SHA256_BY_ASSET = {
    "cloudflared-linux-amd64": "758796d8fdea3c095a6899865e50a7a80b99d12d63a6e0e881ac14dcb1da51c2",
    "cloudflared-linux-arm64": "4dcab96c353485a9b7f3919c2762f2875560553469460c821a696b6f16e2d947",
    "cloudflared-linux-arm": "e175a36a85d351d0eb2078bd1f7b7b1ce65330644ab85ce30849244f4eb60010",
    "cloudflared-linux-386": "ebd67ce26bd6853563b4c1d54ab08f9a48dae125a5de07fd3274c9e1dccc85a2",
    "cloudflared-linux-armhf": "b27d4805874a1731e11ef0830a586e3bc522fd17530c3feecc897897fcb6d7ab",
    "cloudflared-windows-amd64.exe": "6957105acaf646bd45a85f651057bde93738a7124dc41d6324f8abfe530a7264",
    "cloudflared-windows-386.exe": "017709a6d7e6bebb1e6691a0e856002a78ba1431531a31495ce85a04c69305b1",
}

_MANUAL_HINT = (
    "Instale manualmente em "
    "https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/ "
    "ou defina DOCKPILOT_CLOUDFLARED_BIN com o caminho de um binário confiável."
)


def parse_tunnel_url(text: str) -> str | None:
    for match in TUNNEL_URL_RE.finditer(_ANSI_RE.sub("", text or "")):
        candidate = match.group(0).rstrip(".")
        host = candidate.split("://", 1)[1].lower()
        if host not in _RESERVED_HOSTS:
            return candidate
    return None


def tunnel_hostname(value: str) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = urlsplit(text if "://" in text else f"//{text}")
        host = parsed.hostname
    except ValueError:
        return None
    if not host:
        return None
    host = host.rstrip(".").lower()
    if not host or any(ch.isspace() for ch in host) or any(ch in host for ch in "/\\@"):
        return None
    return host


def _doh_resolves(
    host: str, endpoint: str, *, timeout: float, opener=None
) -> bool:
    query = f"{endpoint}?name={quote(host, safe='')}&type=A"
    request = urllib.request.Request(
        query,
        headers={"Accept": "application/dns-json", "User-Agent": "DockPilot"},
    )
    fetch = opener if opener is not None else urllib.request.urlopen
    try:
        with fetch(request, timeout=timeout) as response:
            raw = response.read(MAX_DOH_RESPONSE + 1)
        if len(raw) > MAX_DOH_RESPONSE:
            return False
        if isinstance(raw, (bytes, bytearray)):
            text = bytes(raw).decode("utf-8")
        else:
            text = str(raw)
        payload = json.loads(text)
    except Exception:
        return False
    if not isinstance(payload, dict):
        return False
    status = payload.get("Status")
    if isinstance(status, bool) or not isinstance(status, int) or status != 0:
        return False
    answers = payload.get("Answer")
    if not isinstance(answers, list):
        return False
    for answer in answers:
        if not isinstance(answer, dict):
            continue
        record_type = answer.get("type")
        data = answer.get("data")
        if (
            isinstance(record_type, int)
            and not isinstance(record_type, bool)
            and record_type in _DNS_ADDRESS_TYPES
            and isinstance(data, str)
            and data.strip()
        ):
            return True
    return False


def _system_resolves(host: str) -> bool:
    try:
        results = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except Exception:
        return False
    return bool(results)


def check_tunnel_dns(host_or_url: str, *, timeout: float = 4.0, opener=None) -> bool:
    host = tunnel_hostname(host_or_url)
    if not host:
        return False
    for endpoint in DOH_ENDPOINTS:
        if _doh_resolves(host, endpoint, timeout=timeout, opener=opener):
            return True
    return _system_resolves(host)


def _asset_for(system: str, machine: str) -> str | None:
    return _ASSETS.get((system.lower(), machine.lower()))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_binary(path: Path, expected: str) -> None:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise RuntimeError(f"Não foi possível ler o cloudflared em {path}: {exc}") from exc
    if size < MIN_BINARY_SIZE or size > MAX_BINARY_SIZE:
        raise RuntimeError(
            f"O cloudflared em {path} tem tamanho inesperado ({size} bytes) e foi rejeitado."
        )
    actual = _sha256_file(path)
    if not hmac_compare(actual, expected):
        raise RuntimeError(
            f"O cloudflared em {path} falhou na verificação SHA-256 "
            f"(esperado {expected[:12]}…, obtido {actual[:12]}…). "
            "Remova o arquivo e tente novamente."
        )


def hmac_compare(a: str, b: str) -> bool:
    return hmac.compare_digest(str(a).lower(), str(b).lower())


def ensure_cloudflared(download: bool = True) -> Path:
    is_windows = plat.is_windows()
    override = os.environ.get("DOCKPILOT_CLOUDFLARED_BIN", "").strip()
    if override:
        path = Path(override).expanduser()
        if not path.is_file():
            raise RuntimeError(
                f"Binário definido em DOCKPILOT_CLOUDFLARED_BIN não encontrado: {path}"
            )
        if not is_windows and not os.access(path, os.X_OK):
            raise RuntimeError(
                f"O arquivo definido em DOCKPILOT_CLOUDFLARED_BIN não é executável: {path}"
            )
        return path

    target = TOOLS_DIR / ("cloudflared.exe" if is_windows else "cloudflared")
    asset = _asset_for(platform.system(), platform.machine())
    expected = SHA256_BY_ASSET.get(asset or "")

    if target.exists():
        if not target.is_file():
            raise RuntimeError(f"O caminho {target} existe, mas não é um arquivo.")
        if not expected:
            raise RuntimeError(
                "Não há SHA-256 oficial cadastrado para esta plataforma; "
                f"o cloudflared em {target} não pode ser verificado. {_MANUAL_HINT}"
            )
        _verify_binary(target, expected)
        if not is_windows and not os.access(target, os.X_OK):
            raise RuntimeError(f"O cloudflared em {target} não é executável.")
        return target

    if not download:
        return target

    if not asset or not expected:
        raise RuntimeError(
            "Instalação automática do cloudflared não é suportada neste sistema "
            f"({platform.system()} {platform.machine()}). {_MANUAL_HINT}"
        )

    url = f"{RELEASE_BASE}/{asset}"
    print(f"Baixando cloudflared {CLOUDFLARED_VERSION} automaticamente ({asset})…", flush=True)
    TOOLS_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not is_windows:
        try:
            os.chmod(TOOLS_DIR, 0o700)
        except OSError:
            pass
    fd, tmp_name = tempfile.mkstemp(
        prefix=".cloudflared-", suffix=".download", dir=str(TOOLS_DIR)
    )
    tmp = Path(tmp_name)
    try:
        if not is_windows:
            os.fchmod(fd, 0o600)
        digest = hashlib.sha256()
        total = 0
        request = urllib.request.Request(url, headers={"User-Agent": "DockPilot"})
        with urllib.request.urlopen(request, timeout=120) as response, os.fdopen(fd, "wb") as fh:
            fd = -1
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_BINARY_SIZE:
                    raise RuntimeError("arquivo baixado inválido (grande demais)")
                digest.update(chunk)
                fh.write(chunk)
            fh.flush()
            os.fsync(fh.fileno())
        if total < MIN_BINARY_SIZE:
            raise RuntimeError("arquivo baixado inválido")
        if not hmac_compare(digest.hexdigest(), expected):
            raise RuntimeError(
                "arquivo baixado inválido (SHA-256 não corresponde ao oficial "
                f"da versão {CLOUDFLARED_VERSION})"
            )
        if not is_windows:
            os.chmod(tmp, 0o755)
        os.replace(tmp, target)
    except Exception as exc:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        hint = (
            "Verifique a conexão com a internet ou instale o cloudflared manualmente em "
            "https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/ "
            "e defina DOCKPILOT_CLOUDFLARED_BIN."
        )
        raise RuntimeError(f"Falha ao baixar o cloudflared: {exc}. {hint}") from exc
    print(f"cloudflared instalado em {target}", flush=True)
    return target


class TunnelProcess:

    def __init__(
        self,
        binary: Path | str,
        port: int,
        *,
        target_host: str = "127.0.0.1",
        on_url=None,
        on_error=None,
        on_ready=None,
        on_ready_timeout=None,
        dns_checker=None,
        readiness_interval: float = READINESS_POLL_INTERVAL,
        readiness_timeout: float = READINESS_TIMEOUT,
    ):
        self.binary = str(binary)
        self.port = int(port)
        self.target_host = str(target_host or "127.0.0.1")
        self.on_url = on_url
        self.on_error = on_error
        self.on_ready = on_ready
        self.on_ready_timeout = on_ready_timeout
        self._dns_checker = dns_checker
        self.readiness_interval = max(0.01, float(readiness_interval))
        self.readiness_timeout = max(0.0, float(readiness_timeout))
        self.proc: subprocess.Popen[str] | None = None
        self.thread: threading.Thread | None = None
        self._ready_thread: threading.Thread | None = None
        self._stopped = threading.Event()
        self.url: str | None = None
        self._error_reported = False
        self._tail: deque[str] = deque(maxlen=30)
        self._job: int | None = None

    def _target_url(self) -> str:
        host = self.target_host
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"http://{host}:{self.port}"

    def start(self) -> "TunnelProcess":
        if plat.is_windows():
            command = [
                self.binary,
                "tunnel",
                "--url",
                self._target_url(),
                "--no-autoupdate",
            ]
            job = None
            try:
                job = plat.create_kill_on_job_close()
            except Exception:
                job = None
            try:
                self.proc = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=plat.creation_flags_no_window(),
                    env=config.sanitized_env(),
                )
            except OSError as exc:
                if job:
                    plat.close_handle(job)
                raise RuntimeError(
                    f"Não foi possível executar o cloudflared ({self.binary}): {exc}. {_MANUAL_HINT}"
                ) from exc
            if job and not plat.assign_process_to_job(job, self.proc):
                plat.close_handle(job)
                job = None
            self._job = job
        else:
            command = [
                sys.executable,
                str(LAUNCHER_PATH),
                "--",
                self.binary,
                "tunnel",
                "--url",
                self._target_url(),
                "--no-autoupdate",
            ]
            try:
                self.proc = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    env=config.sanitized_env(),
                )
            except OSError as exc:
                raise RuntimeError(
                    f"Não foi possível executar o cloudflared ({self.binary}): {exc}. {_MANUAL_HINT}"
                ) from exc
        self.thread = threading.Thread(
            target=self._read_output, name="dockpilot-tunnel", daemon=True
        )
        self.thread.start()
        return self

    @property
    def pid(self) -> int | None:
        proc = self.proc
        return proc.pid if proc is not None else None

    def _read_output(self) -> None:
        proc = self.proc
        if proc is None or proc.stdout is None:
            return
        try:
            for raw in proc.stdout:
                if self._stopped.is_set():
                    return
                line = _ANSI_RE.sub("", raw).strip()
                if line:
                    self._tail.append(line)
                url = parse_tunnel_url(line)
                if url and self.url is None:
                    if self._stopped.is_set():
                        return
                    self.url = url
                    if self.on_url is not None:
                        try:
                            self.on_url(url)
                        except Exception:
                            pass
                    if self._stopped.is_set():
                        return
                    if self.on_ready is not None or self.on_ready_timeout is not None:
                        self._start_readiness(url)
        except (OSError, ValueError):
            pass
        if self._stopped.is_set():
            return
        code = proc.poll()
        if self.url is None and not self._error_reported:
            self._error_reported = True
            if self.on_error is not None:
                detail = "\n".join(self._tail)
                try:
                    self.on_error(detail or f"cloudflared finalizou com código {code}.")
                except Exception:
                    pass

    def _start_readiness(self, url: str) -> None:
        if self._stopped.is_set() or self._ready_thread is not None:
            return
        thread = threading.Thread(
            target=self._wait_ready,
            args=(url,),
            name="dockpilot-tunnel-ready",
            daemon=True,
        )
        self._ready_thread = thread
        try:
            thread.start()
        except Exception:
            self._ready_thread = None

    def _notify_ready_callback(self, callback, url: str, elapsed: float) -> None:
        if callback is None or self._stopped.is_set():
            return
        try:
            callback(url, elapsed)
        except Exception:
            pass

    def _wait_ready(self, url: str) -> None:
        started = time.monotonic()
        deadline = started + self.readiness_timeout
        checker = self._dns_checker
        if checker is None:
            checker = check_tunnel_dns
        while not self._stopped.is_set():
            try:
                resolved = bool(checker(url))
            except Exception:
                resolved = False
            if self._stopped.is_set():
                return
            elapsed = max(0.0, time.monotonic() - started)
            if resolved:
                self._notify_ready_callback(self.on_ready, url, elapsed)
                return
            now = time.monotonic()
            if now >= deadline:
                self._notify_ready_callback(
                    self.on_ready_timeout, url, max(0.0, now - started)
                )
                return
            delay = min(self.readiness_interval, max(0.0, deadline - now))
            if self._stopped.wait(delay):
                return
            if time.monotonic() >= deadline:
                if self._stopped.is_set():
                    return
                self._notify_ready_callback(
                    self.on_ready_timeout, url, max(0.0, time.monotonic() - started)
                )
                return

    def stop(self) -> None:
        self._stopped.set()
        proc = self.proc
        if proc is not None:
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                        proc.wait(timeout=3)
                    except Exception:
                        pass
                except Exception:
                    pass
            self.proc = None
        job = self._job
        self._job = None
        if job:
            plat.close_handle(job)
