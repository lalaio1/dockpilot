from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import sys
import threading
import time

import pytest

from docker_admin import tunnel


@pytest.fixture
def clean_tunnel_env(monkeypatch):
    monkeypatch.delenv("DOCKPILOT_CLOUDFLARED_BIN", raising=False)
    return monkeypatch


def test_parse_tunnel_url_extracts_public_url_only():
    lines = [
        "2026-12-28T02:00:00Z INF Thank you for trying Cloudflare Tunnel.",
        "2026-12-28T02:00:00Z INF Requesting new quick Tunnel on trycloudflare.com...",
        "2026-12-28T02:00:01Z INF |  https://api.trycloudflare.com/tunnel  |",
        "2026-12-28T02:00:01Z INF |  https://www.trycloudflare.com  |",
        "\x1b[32m2026-12-28T02:00:02Z INF\x1b[0m |  https://sala-teste-abc.trycloudflare.com  |",
    ]
    for line in lines[:4]:
        assert tunnel.parse_tunnel_url(line) is None
    assert tunnel.parse_tunnel_url(lines[4]) == "https://sala-teste-abc.trycloudflare.com"
    assert tunnel.parse_tunnel_url("") is None
    assert tunnel.parse_tunnel_url(None) is None
    assert tunnel.parse_tunnel_url("https://exemplo.com") is None
    assert tunnel.parse_tunnel_url("http://sala.trycloudflare.com") is None


def test_tunnel_hostname_parses_urls_and_hosts():
    assert (
        tunnel.tunnel_hostname("https://Sala-Teste-ABC.trycloudflare.com/")
        == "sala-teste-abc.trycloudflare.com"
    )
    assert (
        tunnel.tunnel_hostname("sala-teste-abc.trycloudflare.com")
        == "sala-teste-abc.trycloudflare.com"
    )
    assert (
        tunnel.tunnel_hostname("https://sala-teste-abc.trycloudflare.com:443/x?y=1")
        == "sala-teste-abc.trycloudflare.com"
    )
    assert tunnel.tunnel_hostname("https://sala-teste-abc.trycloudflare.com./") == (
        "sala-teste-abc.trycloudflare.com"
    )
    assert tunnel.tunnel_hostname("") is None
    assert tunnel.tunnel_hostname(None) is None
    assert tunnel.tunnel_hostname("https://") is None
    assert tunnel.tunnel_hostname("https://[") is None
    assert tunnel.tunnel_hostname("https://host com espaco/") is None


def _doh_json(*answers, status=0):
    return json.dumps({"Status": status, "Answer": list(answers)}).encode("utf-8")


class _ReadFailResponse:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, limit=-1):
        raise OSError("leitura falhou")


def _doh_opener(responses, calls=None):
    def fake(request, timeout=None):
        if calls is not None:
            calls.append(
                {
                    "url": request.full_url,
                    "accept": request.get_header("Accept"),
                    "timeout": timeout,
                }
            )
        for marker, response in responses:
            if marker in request.full_url:
                if isinstance(response, Exception):
                    raise response
                if isinstance(response, (bytes, bytearray)):
                    return io.BytesIO(response)
                return response
        raise AssertionError(f"URL DoH inesperada: {request.full_url}")

    return fake


def test_check_tunnel_dns_queries_doh_and_waits_nxdomain_then_success(clean_tunnel_env):
    calls = []
    responses = [
        ("cloudflare-dns.com", _doh_json(status=3)),
        (
            "dns.google",
            _doh_json(
                {
                    "name": "sala-teste.trycloudflare.com",
                    "type": 1,
                    "TTL": 60,
                    "data": "104.16.230.132",
                }
            ),
        ),
    ]

    def fail_system(*args, **kwargs):
        raise AssertionError("não deve usar o resolvedor do sistema se o DoH confirmou")

    clean_tunnel_env.setattr(tunnel.socket, "getaddrinfo", fail_system)
    opener = _doh_opener(responses, calls)
    assert tunnel.check_tunnel_dns(
        "https://Sala-Teste.trycloudflare.com/", timeout=2.5, opener=opener
    )
    assert [call["url"] for call in calls] == [
        "https://cloudflare-dns.com/dns-query?name=sala-teste.trycloudflare.com&type=A",
        "https://dns.google/resolve?name=sala-teste.trycloudflare.com&type=A",
    ]
    assert all(call["accept"] == "application/dns-json" for call in calls)
    assert all(call["timeout"] == 2.5 for call in calls)


@pytest.mark.parametrize(
    "answer",
    [
        {"type": 1, "data": "104.16.230.132"},
        {"type": 5, "data": "destino.trycloudflare.com"},
        {"type": 28, "data": "2606:4700::1"},
    ],
)
def test_check_tunnel_dns_accepts_a_cname_and_aaaa_answers(clean_tunnel_env, answer):
    def fail_system(*args, **kwargs):
        raise AssertionError("não deve usar o resolvedor do sistema")

    clean_tunnel_env.setattr(tunnel.socket, "getaddrinfo", fail_system)
    opener = _doh_opener([("cloudflare-dns.com", _doh_json(answer))])
    assert tunnel.check_tunnel_dns("abc.trycloudflare.com", opener=opener) is True


@pytest.mark.parametrize(
    "response",
    [
        b"isto nao e json",
        b"[]",
        _doh_json(status=3),
        _doh_json(status=2),
        json.dumps({"Status": 0}).encode("utf-8"),
        json.dumps({"Status": 0, "Answer": "x"}).encode("utf-8"),
        json.dumps({"Status": 0, "Answer": [{"type": 2, "data": "ns"}]}).encode("utf-8"),
        json.dumps({"Status": 0, "Answer": [{"type": 1, "data": "   "}]}).encode(
            "utf-8"
        ),
        json.dumps(
            {"Status": 0, "Answer": ["x", None, {"type": True, "data": "1.2.3.4"}]}
        ).encode("utf-8"),
        json.dumps(
            {
                "Status": 0,
                "Answer": [
                    {"type": 1, "data": "1.2.3.4"},
                    {"type": 5, "data": "destino.trycloudflare.com"},
                ],
            }
        ).encode("utf-8")
        + b" "
        * (tunnel.MAX_DOH_RESPONSE + 1),
    ],
)
def test_check_tunnel_dns_rejects_invalid_or_empty_doh_answers(
    clean_tunnel_env, response
):
    calls = []
    clean_tunnel_env.setattr(tunnel.socket, "getaddrinfo", lambda *a, **k: [])
    opener = _doh_opener(
        [("cloudflare-dns.com", response), ("dns.google", response)], calls
    )
    assert (
        tunnel.check_tunnel_dns("abc.trycloudflare.com", timeout=0.01, opener=opener)
        is False
    )
    assert len(calls) == 2


def test_check_tunnel_dns_ignores_network_errors_and_falls_back_to_system(
    clean_tunnel_env,
):
    calls = []
    system_calls = []

    def fake_getaddrinfo(host, port, **kwargs):
        system_calls.append((host, port, kwargs))
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("104.16.230.132", 443))]

    clean_tunnel_env.setattr(tunnel.socket, "getaddrinfo", fake_getaddrinfo)
    opener = _doh_opener(
        [
            ("cloudflare-dns.com", OSError("DoH indisponível")),
            ("dns.google", _ReadFailResponse()),
        ],
        calls,
    )
    assert tunnel.check_tunnel_dns(
        "https://abc.trycloudflare.com/", timeout=1.5, opener=opener
    )
    assert len(calls) == 2
    assert system_calls == [
        ("abc.trycloudflare.com", 443, {"type": socket.SOCK_STREAM})
    ]

    def fail_system(*args, **kwargs):
        raise OSError("NXDOMAIN")

    clean_tunnel_env.setattr(tunnel.socket, "getaddrinfo", fail_system)
    assert tunnel.check_tunnel_dns("abc.trycloudflare.com", opener=opener) is False


def test_check_tunnel_dns_falls_back_to_system_after_doh_nxdomain(clean_tunnel_env):
    clean_tunnel_env.setattr(
        tunnel.socket,
        "getaddrinfo",
        lambda host, port, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM)],
    )
    opener = _doh_opener(
        [
            ("cloudflare-dns.com", _doh_json(status=3)),
            ("dns.google", _doh_json(status=3)),
        ]
    )
    assert tunnel.check_tunnel_dns("abc.trycloudflare.com", opener=opener) is True


def test_check_tunnel_dns_rejects_invalid_host_without_network(clean_tunnel_env):
    def fail(*args, **kwargs):
        raise AssertionError("host inválido não deve consultar a rede")

    clean_tunnel_env.setattr(tunnel.socket, "getaddrinfo", fail)
    assert tunnel.check_tunnel_dns("", opener=fail) is False
    assert tunnel.check_tunnel_dns("https://", opener=fail) is False
    assert tunnel.check_tunnel_dns("https://host com espaco/", opener=fail) is False


def test_asset_for_platforms():
    assert tunnel._asset_for("Linux", "x86_64") == "cloudflared-linux-amd64"
    assert tunnel._asset_for("linux", "aarch64") == "cloudflared-linux-arm64"
    assert tunnel._asset_for("linux", "armv7l") == "cloudflared-linux-arm"
    assert tunnel._asset_for("linux", "i686") == "cloudflared-linux-386"
    assert tunnel._asset_for("darwin", "arm64") is None
    assert tunnel._asset_for("linux", "mips") is None
    assert tunnel._asset_for("Windows", "AMD64") == "cloudflared-windows-amd64.exe"
    assert tunnel._asset_for("windows", "x86_64") == "cloudflared-windows-amd64.exe"
    assert tunnel._asset_for("windows", "arm64") == "cloudflared-windows-amd64.exe"
    assert tunnel._asset_for("windows", "x86") == "cloudflared-windows-386.exe"
    assert tunnel._asset_for("windows", "i686") == "cloudflared-windows-386.exe"


def test_ensure_cloudflared_override(tmp_path, clean_tunnel_env):
    binary = tmp_path / "cloudflared"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    clean_tunnel_env.setenv("DOCKPILOT_CLOUDFLARED_BIN", str(binary))
    assert tunnel.ensure_cloudflared() == binary

    clean_tunnel_env.setenv("DOCKPILOT_CLOUDFLARED_BIN", str(tmp_path / "nao-existe"))
    with pytest.raises(RuntimeError, match="não encontrado"):
        tunnel.ensure_cloudflared()

    if os.name != "nt":
        no_exec = tmp_path / "sem-exec"
        no_exec.write_text("x")
        no_exec.chmod(0o644)
        clean_tunnel_env.setenv("DOCKPILOT_CLOUDFLARED_BIN", str(no_exec))
        with pytest.raises(RuntimeError, match="não é executável"):
            tunnel.ensure_cloudflared()


def _sha256(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


@pytest.mark.skipif(os.name == "nt", reason="valida permissões/bits X_OK POSIX; alvo Windows coberto em test_windows_support.py")
def test_ensure_cloudflared_never_uses_path_and_validates_tools_dir(tmp_path, clean_tunnel_env):
    def fail_which(name):
        raise AssertionError("ensure_cloudflared não deve consultar o PATH")

    clean_tunnel_env.setattr(tunnel.shutil, "which", fail_which)
    clean_tunnel_env.setattr(tunnel, "TOOLS_DIR", tmp_path / "tools")
    clean_tunnel_env.setattr(tunnel.platform, "system", lambda: "Linux")
    clean_tunnel_env.setattr(tunnel.platform, "machine", lambda: "x86_64")

    target = tmp_path / "tools" / "cloudflared"
    assert tunnel.ensure_cloudflared(download=False) == target
    assert not target.exists()

    tmp_path.joinpath("tools").mkdir()
    target.write_bytes(b"#!/bin/sh\n")
    target.chmod(0o755)
    with pytest.raises(RuntimeError, match="tamanho inesperado"):
        tunnel.ensure_cloudflared(download=False)

    payload = b"\x7fELF" + b"x" * tunnel.MIN_BINARY_SIZE
    target.write_bytes(payload)
    target.chmod(0o755)
    with pytest.raises(RuntimeError, match="SHA-256"):
        tunnel.ensure_cloudflared(download=False)

    clean_tunnel_env.setitem(tunnel.SHA256_BY_ASSET, "cloudflared-linux-amd64", _sha256(payload))
    assert tunnel.ensure_cloudflared(download=False) == target
    assert tunnel.CLOUDFLARED_VERSION == "2026.12.2"

    target.chmod(0o644)
    with pytest.raises(RuntimeError, match="não é executável"):
        tunnel.ensure_cloudflared(download=False)


@pytest.mark.skipif(os.name == "nt", reason="baixa/alvo POSIX (cloudflared e modo 0700); alvo Windows coberto em test_windows_support.py")
def test_ensure_cloudflared_downloads_linux_binary(tmp_path, clean_tunnel_env, capsys):
    clean_tunnel_env.setattr(tunnel, "TOOLS_DIR", tmp_path / "tools")
    clean_tunnel_env.setattr(tunnel.platform, "system", lambda: "Linux")
    clean_tunnel_env.setattr(tunnel.platform, "machine", lambda: "x86_64")

    payload = b"\x7fELF" + b"x" * tunnel.MIN_BINARY_SIZE
    clean_tunnel_env.setitem(tunnel.SHA256_BY_ASSET, "cloudflared-linux-amd64", _sha256(payload))
    requested = {}

    def fake_urlopen(req, timeout=None):
        requested["url"] = req.full_url
        requested["timeout"] = timeout
        requested["ua"] = req.get_header("User-agent")
        return io.BytesIO(payload)

    clean_tunnel_env.setattr(tunnel.urllib.request, "urlopen", fake_urlopen)

    target = tunnel.ensure_cloudflared()
    tools_dir = tmp_path / "tools"
    assert target == tools_dir / "cloudflared"
    assert target.read_bytes() == payload
    assert os.access(target, os.X_OK)
    assert (os.stat(tools_dir).st_mode & 0o777) == 0o700
    assert not [p for p in tools_dir.iterdir() if p != target]
    assert requested == {
        "url": f"{tunnel.RELEASE_BASE}/cloudflared-linux-amd64",
        "timeout": 120,
        "ua": "DockPilot",
    }
    output = capsys.readouterr().out
    assert "Baixando cloudflared" in output
    assert "instalado" in output


def test_ensure_cloudflared_download_failures(tmp_path, clean_tunnel_env):
    tools_dir = tmp_path / "tools"
    clean_tunnel_env.setattr(tunnel, "TOOLS_DIR", tools_dir)
    clean_tunnel_env.setattr(tunnel.platform, "system", lambda: "Linux")
    clean_tunnel_env.setattr(tunnel.platform, "machine", lambda: "x86_64")

    def boom(req, timeout=None):
        raise OSError("sem rede")

    target = tools_dir / ("cloudflared.exe" if os.name == "nt" else "cloudflared")
    clean_tunnel_env.setattr(tunnel.urllib.request, "urlopen", boom)
    with pytest.raises(RuntimeError, match="Falha ao baixar o cloudflared.*sem rede"):
        tunnel.ensure_cloudflared()
    assert not target.exists()
    assert not list(tools_dir.glob(".cloudflared-*.download"))

    clean_tunnel_env.setattr(
        tunnel.urllib.request, "urlopen", lambda req, timeout=None: io.BytesIO(b"pequeno")
    )
    with pytest.raises(RuntimeError, match="arquivo baixado inválido"):
        tunnel.ensure_cloudflared()
    assert not target.exists()
    assert not list(tools_dir.glob(".cloudflared-*.download"))

    payload = b"\x7fELF" + b"x" * tunnel.MIN_BINARY_SIZE
    clean_tunnel_env.setitem(
        tunnel.SHA256_BY_ASSET, "cloudflared-linux-amd64", "0" * 64
    )
    clean_tunnel_env.setattr(
        tunnel.urllib.request, "urlopen", lambda req, timeout=None: io.BytesIO(payload)
    )
    with pytest.raises(RuntimeError, match="SHA-256 não corresponde"):
        tunnel.ensure_cloudflared()
    assert not target.exists()
    assert not list(tools_dir.glob(".cloudflared-*.download"))

    clean_tunnel_env.setattr(tunnel, "MAX_BINARY_SIZE", tunnel.MIN_BINARY_SIZE + 2)
    clean_tunnel_env.setitem(
        tunnel.SHA256_BY_ASSET, "cloudflared-linux-amd64", _sha256(payload)
    )
    with pytest.raises(RuntimeError, match="grande demais"):
        tunnel.ensure_cloudflared()

    clean_tunnel_env.setattr(tunnel.platform, "system", lambda: "plan9")
    with pytest.raises(RuntimeError, match="não é suportada"):
        tunnel.ensure_cloudflared()


class _FakeProc:
    def __init__(self, lines, *, exit_code=None, terminate_exits=True, pid=43210):
        self.stdout = iter(lines)
        self._exit_code = exit_code
        self._terminate_exits = terminate_exits
        self.returncode = exit_code
        self.pid = pid
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        if self._terminate_exits:
            self.returncode = 0

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


def test_tunnel_process_parses_url_and_stops(clean_tunnel_env):
    clean_tunnel_env.setattr(tunnel.plat, "is_windows", lambda: False)
    proc = _FakeProc(
        [
            "INF Requesting new quick Tunnel on trycloudflare.com...\n",
            "INF |  https://api.trycloudflare.com/tunnel  |\n",
            "\x1b[36mINF\x1b[0m |  https://sala-teste-abc.trycloudflare.com  |\n",
            "INF Registered tunnel connection\n",
        ]
    )
    captured = {}
    urls, errors = [], []
    url_event = threading.Event()
    clean_tunnel_env.setenv("DOCKPILOT_AUTH", "ana:senha-secreta")
    clean_tunnel_env.setenv("DOCKPILOT_AUTH_PASSWORD", "senha-secreta")

    def fake_popen(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return proc

    clean_tunnel_env.setattr(tunnel.subprocess, "Popen", fake_popen)

    tp = tunnel.TunnelProcess(
        "/fake/cloudflared",
        8765,
        on_url=lambda url: (urls.append(url), url_event.set()),
        on_error=errors.append,
    )
    tp.start()
    assert url_event.wait(3)
    tp.thread.join(3)

    assert captured["command"] == [
        sys.executable,
        str(tunnel.LAUNCHER_PATH),
        "--",
        "/fake/cloudflared",
        "tunnel",
        "--url",
        "http://127.0.0.1:8765",
        "--no-autoupdate",
    ]
    assert captured["kwargs"]["text"] is True
    assert captured["kwargs"]["encoding"] == "utf-8"
    assert captured["kwargs"]["errors"] == "replace"
    assert captured["kwargs"]["stdin"] is subprocess.DEVNULL
    assert captured["kwargs"]["stdout"] is subprocess.PIPE
    assert captured["kwargs"]["stderr"] is subprocess.STDOUT
    assert "start_new_session" not in captured["kwargs"]
    env = captured["kwargs"]["env"]
    assert "DOCKPILOT_AUTH" not in env
    assert "DOCKPILOT_AUTH_PASSWORD" not in env
    assert urls == ["https://sala-teste-abc.trycloudflare.com"]
    assert tp.url == "https://sala-teste-abc.trycloudflare.com"
    assert tp.pid == proc.pid
    assert errors == []
    assert tp._ready_thread is None

    tp.stop()
    assert proc.terminated is True
    assert tp.proc is None
    assert tp.pid is None
    tp.stop()


def test_tunnel_process_reports_error_without_url(clean_tunnel_env):
    clean_tunnel_env.setattr(tunnel.plat, "is_windows", lambda: False)
    proc = _FakeProc(
        ["ERR failed to request quick Tunnel\n", "ERR context deadline exceeded\n"],
        exit_code=1,
    )
    errors = []
    error_event = threading.Event()
    clean_tunnel_env.setattr(tunnel.subprocess, "Popen", lambda command, **kwargs: proc)

    tp = tunnel.TunnelProcess(
        "/fake/cloudflared",
        8765,
        on_error=lambda detail: (errors.append(detail), error_event.set()),
    )
    tp.start()
    assert error_event.wait(3)
    tp.thread.join(3)
    assert tp.url is None
    assert len(errors) == 1
    assert "failed to request quick Tunnel" in errors[0]
    assert "context deadline exceeded" in errors[0]
    tp.stop()
    assert proc.terminated is False


def test_tunnel_process_accepts_custom_target_and_reports_missing_binary(clean_tunnel_env):
    clean_tunnel_env.setattr(tunnel.plat, "is_windows", lambda: False)
    assert tunnel.TunnelProcess("/x", 9000, target_host="::1")._target_url() == "http://[::1]:9000"
    assert tunnel.TunnelProcess("/x", 9000)._target_url() == "http://127.0.0.1:9000"

    errors = []
    error_event = threading.Event()
    tp = tunnel.TunnelProcess(
        "/caminho/inexistente/cloudflared",
        8765,
        on_error=lambda detail: (errors.append(detail), error_event.set()),
    )
    tp.start()
    try:
        assert error_event.wait(5), "erro do binário inexistente não foi reportado"
        assert tp.url is None
        assert len(errors) == 1
        assert "Não foi possível executar o cloudflared" in errors[0]
        assert tp.thread is not None
        tp.thread.join(3)
        assert not tp.thread.is_alive()
    finally:
        tp.stop()


@pytest.mark.skipif(os.name == "nt", reason="script shebang + os.kill(pid, 0) são POSIX; caminho Windows coberto em test_windows_support.py")
def test_tunnel_process_with_real_fake_script(tmp_path):
    script = tmp_path / "fake-cloudflared"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import sys, time\n"
        "print('INF |  https://api.trycloudflare.com/tunnel  |', flush=True)\n"
        "print('INF |  https://script-real-123.trycloudflare.com  |', flush=True)\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    got = threading.Event()
    tp = tunnel.TunnelProcess(script, 8765, on_url=lambda url: got.set())
    tp.start()
    try:
        assert got.wait(5)
        assert tp.url == "https://script-real-123.trycloudflare.com"
        pid = tp.proc.pid
        tp.stop()
        assert tp.proc is None
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            pytest.fail("processo cloudflared fake continuou ativo após stop()")
    finally:
        tp.stop()


def _start_readiness_tunnel(clean_tunnel_env, url, *, lines=None, **kwargs):
    clean_tunnel_env.setattr(tunnel.plat, "is_windows", lambda: False)
    proc = _FakeProc(
        lines
        or [
            "INF Requesting new quick Tunnel on trycloudflare.com...\n",
            "INF |  https://api.trycloudflare.com/tunnel  |\n",
            f"INF |  {url}  |\n",
        ]
    )
    clean_tunnel_env.setattr(tunnel.subprocess, "Popen", lambda command, **kw: proc)
    tp = tunnel.TunnelProcess("/fake/cloudflared", 8765, **kwargs)
    tp.start()
    return tp, proc


def test_tunnel_process_readiness_reports_ready_when_dns_resolves(clean_tunnel_env):
    url = "https://pronto-teste.trycloudflare.com"
    events = []
    ready_event = threading.Event()
    checks = []

    def checker(value):
        checks.append(value)
        return len(checks) >= 3

    def on_url(value):
        events.append(("url", value))

    def on_ready(value, elapsed):
        events.append(("ready", value, elapsed))
        ready_event.set()

    def on_timeout(value, elapsed):
        events.append(("timeout", value, elapsed))

    tp, _proc = _start_readiness_tunnel(
        clean_tunnel_env,
        url,
        on_url=on_url,
        on_ready=on_ready,
        on_ready_timeout=on_timeout,
        dns_checker=checker,
        readiness_interval=0.01,
        readiness_timeout=2.0,
    )
    try:
        assert ready_event.wait(2), "callback on_ready não foi chamado"
        assert tp._ready_thread is not None
        tp._ready_thread.join(2)
        assert not tp._ready_thread.is_alive()
        assert checks == [url, url, url]
        assert events[0] == ("url", url)
        assert len(events) == 2
        kind, ready_url, elapsed = events[1]
        assert kind == "ready" and ready_url == url
        assert isinstance(elapsed, float) and elapsed >= 0
    finally:
        tp.stop()


def test_tunnel_process_readiness_reports_timeout_and_swallows_checker_errors(
    clean_tunnel_env,
):
    url = "https://timeout-teste.trycloudflare.com"
    timeout_event = threading.Event()
    ready_events = []
    timeout_events = []
    checks = []

    def broken_checker(value):
        checks.append(value)
        raise RuntimeError("DoH fora do ar")

    def on_ready(value, elapsed):
        ready_events.append((value, elapsed))

    def on_timeout(value, elapsed):
        timeout_events.append((value, elapsed))
        timeout_event.set()

    tp, _proc = _start_readiness_tunnel(
        clean_tunnel_env,
        url,
        on_ready=on_ready,
        on_ready_timeout=on_timeout,
        dns_checker=broken_checker,
        readiness_interval=0.01,
        readiness_timeout=0.05,
    )
    try:
        assert timeout_event.wait(2), "callback on_ready_timeout não foi chamado"
        assert tp._ready_thread is not None
        tp._ready_thread.join(2)
        assert not tp._ready_thread.is_alive()
        assert ready_events == []
        assert len(timeout_events) == 1
        timeout_url, elapsed = timeout_events[0]
        assert timeout_url == url
        assert elapsed >= 0.04
        assert checks and checks[0] == url
    finally:
        tp.stop()


def test_tunnel_process_readiness_uses_default_dns_checker(clean_tunnel_env):
    url = "https://padrao-teste.trycloudflare.com"
    ready_event = threading.Event()
    ready = []

    def fake_check(value, **kwargs):
        ready.append(value)
        ready_event.set()
        return True

    clean_tunnel_env.setattr(tunnel, "check_tunnel_dns", fake_check)
    tp, _proc = _start_readiness_tunnel(
        clean_tunnel_env,
        url,
        on_ready=lambda value, elapsed: None,
        readiness_interval=0.01,
        readiness_timeout=2.0,
    )
    try:
        assert ready_event.wait(2)
        assert ready == [url]
    finally:
        tp.stop()


def test_tunnel_process_readiness_stops_without_callbacks_after_abort(clean_tunnel_env):
    url = "https://parado-teste.trycloudflare.com"
    checked = threading.Event()
    checks = []
    timeout_events = []
    ready_events = []

    def checker(value):
        checks.append(value)
        checked.set()
        return False

    tp, _proc = _start_readiness_tunnel(
        clean_tunnel_env,
        url,
        on_ready=lambda value, elapsed: ready_events.append((value, elapsed)),
        on_ready_timeout=lambda value, elapsed: timeout_events.append((value, elapsed)),
        dns_checker=checker,
        readiness_interval=0.01,
        readiness_timeout=5.0,
    )
    try:
        assert checked.wait(2)
        tp.stop()
        assert tp._ready_thread is not None
        tp._ready_thread.join(1.5)
        assert not tp._ready_thread.is_alive()
        assert checks and checks[0] == url
        assert ready_events == []
        assert timeout_events == []
    finally:
        tp.stop()


def test_tunnel_process_readiness_callback_errors_do_not_break_thread(clean_tunnel_env):
    url = "https://callback-erro.trycloudflare.com"
    ready_event = threading.Event()

    def bad_ready(value, elapsed):
        ready_event.set()
        raise RuntimeError("erro no callback")

    tp, _proc = _start_readiness_tunnel(
        clean_tunnel_env,
        url,
        on_ready=bad_ready,
        dns_checker=lambda value: True,
        readiness_interval=0.01,
        readiness_timeout=2.0,
    )
    try:
        assert ready_event.wait(2)
        assert tp._ready_thread is not None
        tp._ready_thread.join(2)
        assert not tp._ready_thread.is_alive()
    finally:
        tp.stop()


class _GatedStdout:
    def __init__(self, lines, entered, release):
        self._lines = list(lines)
        self._entered = entered
        self._release = release
        self._index = 0

    def __iter__(self):
        return self

    def __next__(self):
        if self._index >= len(self._lines):
            self._entered.set()
            self._release.wait(2)
            raise StopIteration
        line = self._lines[self._index]
        self._index += 1
        self._entered.set()
        self._release.wait(2)
        return line


@pytest.mark.parametrize(
    "lines",
    [
        ["INF |  https://parado-teste.trycloudflare.com  |\n"],
        ["ERR failed to request quick Tunnel\n"],
        [],
    ],
)
def test_tunnel_process_suppresses_callbacks_after_stop(clean_tunnel_env, lines):
    clean_tunnel_env.setattr(tunnel.plat, "is_windows", lambda: False)
    entered = threading.Event()
    release = threading.Event()
    proc = _FakeProc([])
    proc.stdout = _GatedStdout(lines, entered, release)
    clean_tunnel_env.setattr(
        tunnel.subprocess, "Popen", lambda command, **kwargs: proc
    )
    urls, errors, ready_events = [], [], []
    tp = tunnel.TunnelProcess(
        "/fake/cloudflared",
        8765,
        on_url=urls.append,
        on_error=errors.append,
        on_ready=lambda *args: ready_events.append(args),
    )
    tp.start()
    try:
        assert entered.wait(2), "thread não chegou ao stdout"
        tp.stop()
        release.set()
        assert tp.thread is not None
        tp.thread.join(2)
        assert not tp.thread.is_alive()
        assert urls == []
        assert errors == []
        assert ready_events == []
        assert tp.url is None
        assert tp._ready_thread is None
    finally:
        release.set()
        tp.stop()


def test_tunnel_process_on_url_stop_skips_readiness_and_errors(clean_tunnel_env):
    clean_tunnel_env.setattr(tunnel.plat, "is_windows", lambda: False)
    proc = _FakeProc(
        [
            "INF |  https://callback-stop.trycloudflare.com  |\n",
            "ERR mensagem posterior\n",
        ]
    )
    clean_tunnel_env.setattr(
        tunnel.subprocess, "Popen", lambda command, **kwargs: proc
    )
    urls, errors, ready_events = [], [], []
    holder = {}

    def on_url(url):
        urls.append(url)
        holder["tp"].stop()

    tp = tunnel.TunnelProcess(
        "/fake/cloudflared",
        8765,
        on_url=on_url,
        on_error=errors.append,
        on_ready=lambda *args: ready_events.append(args),
        on_ready_timeout=lambda *args: ready_events.append(args),
        dns_checker=lambda url: True,
        readiness_interval=0.01,
        readiness_timeout=1.0,
    )
    holder["tp"] = tp
    tp.start()
    try:
        assert tp.thread is not None
        tp.thread.join(2)
        assert not tp.thread.is_alive()
        assert urls == ["https://callback-stop.trycloudflare.com"]
        assert tp.url == "https://callback-stop.trycloudflare.com"
        assert errors == []
        assert ready_events == []
        assert tp._ready_thread is None
    finally:
        tp.stop()


def test_tunnel_readiness_helpers_noop_after_stop(clean_tunnel_env):
    ready_events, timeout_events = [], []
    tp = tunnel.TunnelProcess(
        "/fake/cloudflared",
        8765,
        on_ready=lambda *args: ready_events.append(args),
        on_ready_timeout=lambda *args: timeout_events.append(args),
    )
    tp.stop()
    tp._start_readiness("https://parado.trycloudflare.com")
    assert tp._ready_thread is None
    tp._notify_ready_callback(tp.on_ready, "https://parado.trycloudflare.com", 0.1)
    tp._notify_ready_callback(
        tp.on_ready_timeout, "https://parado.trycloudflare.com", 0.1
    )
    assert ready_events == []
    assert timeout_events == []
