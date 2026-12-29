from __future__ import annotations

import io
import os
import re
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from docker_admin import config, tunnel
from docker_admin import platform_compat as plat

LAUNCHER = tunnel.LAUNCHER_PATH

OFFICIAL_HASHES = {
    "cloudflared-linux-amd64": "758796d8fdea3c095a6899865e50a7a80b99d12d63a6e0e881ac14dcb1da51c2",
    "cloudflared-linux-arm64": "4dcab96c353485a9b7f3919c2762f2875560553469460c821a696b6f16e2d947",
    "cloudflared-linux-arm": "e175a36a85d351d0eb2078bd1f7b7b1ce65330644ab85ce30849244f4eb60010",
    "cloudflared-linux-386": "ebd67ce26bd6853563b4c1d54ab08f9a48dae125a5de07fd3274c9e1dccc85a2",
    "cloudflared-linux-armhf": "b27d4805874a1731e11ef0830a586e3bc522fd17530c3feecc897897fcb6d7ab",
    "cloudflared-windows-amd64.exe": "6957105acaf646bd45a85f651057bde93738a7124dc41d6324f8abfe530a7264",
    "cloudflared-windows-386.exe": "017709a6d7e6bebb1e6691a0e856002a78ba1431531a31495ce85a04c69305b1",
}


@pytest.fixture
def clean_tunnel_env(monkeypatch):
    monkeypatch.delenv("DOCKPILOT_CLOUDFLARED_BIN", raising=False)
    return monkeypatch


def _sha256(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def _pid_dead(pid: int) -> bool:
    if os.name == "nt":
        return not plat.pid_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    try:
        stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return True
    state = stat_text.rsplit(")", 1)[1].strip().split()[0]
    return state in ("Z", "X", "x")


def _wait_dead(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _pid_dead(pid):
            return True
        time.sleep(0.05)
    return _pid_dead(pid)


def test_official_version_and_hashes_are_pinned():
    assert tunnel.CLOUDFLARED_VERSION == "2026.12.2"
    assert tunnel.RELEASE_BASE == (
        "https://github.com/cloudflare/cloudflared/releases/download/2026.12.2"
    )
    assert tunnel.SHA256_BY_ASSET == OFFICIAL_HASHES
    assert len(set(tunnel.SHA256_BY_ASSET.values())) == len(OFFICIAL_HASHES)
    for asset, digest in tunnel.SHA256_BY_ASSET.items():
        assert re.fullmatch(r"[0-9a-f]{64}", digest), asset
    mapped = {tunnel._asset_for(*platform) for platform in tunnel._ASSETS}
    assert mapped == set(OFFICIAL_HASHES)


def test_parse_tunnel_url_rejects_suffix_spoofing_and_reserved_hosts():
    bad_lines = [
        "https://x.trycloudflare.com.evil.com",
        "https://x.trycloudflare.com-evil.com",
        "https://evil-trycloudflare.com",
        "https://trycloudflare.com",
        "https://api.trycloudflare.com/tunnel",
        "https://www.trycloudflare.com",
        "https://api.trycloudflare.com",
        "https://sub.trycloudflare.com.evil",
        "https://x.trycloudflare.com.",
        "http://x.trycloudflare.com",
        "https://evil.com/?url=https://x.trycloudflare.com.evil.com",
    ]
    for line in bad_lines:
        assert tunnel.parse_tunnel_url(line) is None, line

    mixed = (
        "\x1b[32mINF\x1b[0m | https://api.trycloudflare.com/tunnel | "
        "https://sala-ok.trycloudflare.com | https://x.trycloudflare.com.evil.com"
    )
    assert tunnel.parse_tunnel_url(mixed) == "https://sala-ok.trycloudflare.com"
    assert (
        tunnel.parse_tunnel_url("INF | https://a.b-c.trycloudflare.com |")
        == "https://a.b-c.trycloudflare.com"
    )


def test_override_skips_hash_verification_and_requires_executable_file(
    tmp_path, clean_tunnel_env, monkeypatch
):
    binary = tmp_path / "cloudflared-proprio"
    binary.write_text("conteudo arbitrario, nao e ELF\n", encoding="utf-8")
    binary.chmod(0o755)
    monkeypatch.setattr(
        tunnel,
        "_verify_binary",
        lambda *a, **k: pytest.fail("override explícito não deve verificar hash"),
    )
    monkeypatch.setattr(
        tunnel.urllib.request,
        "urlopen",
        lambda *a, **k: pytest.fail("override não deve baixar nada"),
    )
    clean_tunnel_env.setenv("DOCKPILOT_CLOUDFLARED_BIN", str(binary))
    assert tunnel.ensure_cloudflared() == binary

    clean_tunnel_env.setenv("DOCKPILOT_CLOUDFLARED_BIN", str(tmp_path))
    with pytest.raises(RuntimeError, match="não encontrado"):
        tunnel.ensure_cloudflared()


@pytest.mark.skipif(os.name == "nt", reason="permissões POSIX (0600/0700/0755) não existem no Windows")
def test_tools_dir_permissions_and_temp_file_mode_during_download(
    tmp_path, clean_tunnel_env, monkeypatch
):
    tools_dir = tmp_path / "tools"
    tools_dir.mkdir()
    tools_dir.chmod(0o755)
    clean_tunnel_env.setattr(tunnel, "TOOLS_DIR", tools_dir)
    clean_tunnel_env.setattr(tunnel.platform, "system", lambda: "Linux")
    clean_tunnel_env.setattr(tunnel.platform, "machine", lambda: "x86_64")
    payload = b"\x7fELF" + b"x" * tunnel.MIN_BINARY_SIZE
    clean_tunnel_env.setitem(
        tunnel.SHA256_BY_ASSET, "cloudflared-linux-amd64", _sha256(payload)
    )
    observed = {}

    def fake_urlopen(req, timeout=None):
        entries = list(tools_dir.iterdir())
        assert len(entries) == 1, entries
        temp = entries[0]
        assert temp.name.startswith(".cloudflared-") and temp.name.endswith(".download")
        observed["temp_mode"] = stat.S_IMODE(temp.stat().st_mode)
        observed["tools_mode"] = stat.S_IMODE(tools_dir.stat().st_mode)
        observed["url"] = req.full_url
        return io.BytesIO(payload)

    clean_tunnel_env.setattr(tunnel.urllib.request, "urlopen", fake_urlopen)
    target = tunnel.ensure_cloudflared()
    assert observed == {
        "temp_mode": 0o600,
        "tools_mode": 0o700,
        "url": f"{tunnel.RELEASE_BASE}/cloudflared-linux-amd64",
    }
    assert stat.S_IMODE(tools_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(target.stat().st_mode) == 0o755
    assert target.read_bytes() == payload
    assert [p.name for p in tools_dir.iterdir()] == ["cloudflared"]


def test_target_directory_and_unsupported_platform_existing_file_are_rejected(
    tmp_path, clean_tunnel_env, monkeypatch
):
    tools_dir = tmp_path / "tools"
    tools_dir.mkdir()
    clean_tunnel_env.setattr(tunnel.plat, "is_windows", lambda: False)
    clean_tunnel_env.setattr(tunnel, "TOOLS_DIR", tools_dir)
    clean_tunnel_env.setattr(tunnel.platform, "system", lambda: "Linux")
    clean_tunnel_env.setattr(tunnel.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(
        tunnel.urllib.request,
        "urlopen",
        lambda *a, **k: pytest.fail("não deveria baixar com alvo inválido"),
    )

    target = tools_dir / "cloudflared"
    target.mkdir()
    with pytest.raises(RuntimeError, match="não é um arquivo"):
        tunnel.ensure_cloudflared()
    target.rmdir()

    target.write_bytes(b"\x7fELF" + b"x" * tunnel.MIN_BINARY_SIZE)
    target.chmod(0o755)
    clean_tunnel_env.setattr(tunnel.platform, "system", lambda: "plan9")
    clean_tunnel_env.setattr(tunnel.platform, "machine", lambda: "mips")
    with pytest.raises(RuntimeError, match="Não há SHA-256 oficial cadastrado"):
        tunnel.ensure_cloudflared()
    with pytest.raises(RuntimeError, match="Não há SHA-256 oficial cadastrado"):
        tunnel.ensure_cloudflared(download=False)


def _run_launcher(*args: str):
    return subprocess.run(
        [sys.executable, str(LAUNCHER), *args],
        capture_output=True,
        text=True,
        timeout=10,
    )


@pytest.mark.skipif(os.name == "nt", reason="tunnel_launcher é POSIX; no Windows o cloudflared roda direto com Job Object")
def test_launcher_usage_errors():
    no_separator = _run_launcher("/bin/echo", "oi")
    assert no_separator.returncode == 2
    assert "Uso:" in no_separator.stderr

    empty = _run_launcher("--")
    assert empty.returncode == 2
    assert "não informado" in empty.stderr

    missing = _run_launcher("--", "/caminho/inexistente/cloudflared")
    assert missing.returncode == 127
    assert "Não foi possível executar o cloudflared" in missing.stderr


@pytest.mark.skipif(sys.platform != "linux", reason="PR_SET_PDEATHSIG/prctl é específico do Linux")
def test_launcher_sets_pdeathsig_and_execs_target_in_same_pid():
    script = (
        "import ctypes, os\n"
        "libc = ctypes.CDLL(None, use_errno=True)\n"
        "sig = ctypes.c_int()\n"
        "libc.prctl(2, ctypes.byref(sig), 0, 0, 0)\n"
        "print(os.getpid(), sig.value)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, str(LAUNCHER), "--", sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    out, err = proc.communicate(timeout=10)
    assert proc.returncode == 0, err
    child_pid, sig = map(int, out.split())
    assert child_pid == proc.pid
    assert sig == signal.SIGTERM == 15


@pytest.mark.skipif(sys.platform != "linux", reason="PR_SET_PDEATHSIG/prctl é específico do Linux")
def test_pdeathsig_kills_child_when_parent_is_sigkilled(tmp_path):
    child_script = tmp_path / "child.py"
    child_script.write_text(
        "import os, pathlib, sys, time\n"
        "pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))\n"
        "time.sleep(120)\n",
        encoding="utf-8",
    )
    wrapper_script = tmp_path / "wrapper.py"
    wrapper_script.write_text(
        "import os, pathlib, subprocess, sys, time\n"
        "launcher, child_script, ready, pids = sys.argv[1:5]\n"
        "child = subprocess.Popen([sys.executable, launcher, '--', sys.executable, child_script, ready])\n"
        "pathlib.Path(pids).write_text(f'{os.getpid()} {child.pid}')\n"
        "time.sleep(120)\n",
        encoding="utf-8",
    )
    ready = tmp_path / "ready"
    pids_file = tmp_path / "pids"
    wrapper = subprocess.Popen(
        [
            sys.executable,
            str(wrapper_script),
            str(LAUNCHER),
            str(child_script),
            str(ready),
            str(pids_file),
        ]
    )
    child_pid: int | None = None
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and not (ready.exists() and pids_file.exists()):
            time.sleep(0.05)
        assert ready.exists() and pids_file.exists(), "filho do launcher não iniciou"
        wrapper_pid, child_pid = map(int, pids_file.read_text().split())
        assert wrapper_pid == wrapper.pid
        assert int(ready.read_text()) == child_pid
        assert not _pid_dead(child_pid)

        wrapper.kill()
        wrapper.wait(timeout=5)
        assert _wait_dead(child_pid, timeout=5), (
            f"filho {child_pid} continuou ativo após SIGKILL no pai"
        )
    finally:
        if wrapper.poll() is None:
            wrapper.kill()
            wrapper.wait(timeout=5)
        if child_pid is not None and not _pid_dead(child_pid):
            try:
                os.kill(child_pid, signal.SIGKILL)
            except OSError:
                pass


def test_sanitized_env_removes_all_dockpilot_auth_variants(monkeypatch):
    secret_keys = {
        "DOCKPILOT_AUTH": "ana:segredo",
        "DOCKPILOT_AUTH_USER": "ana",
        "DOCKPILOT_AUTH_PASSWORD": "segredo",
        "dockpilot_auth_token": "segredo",
        "DOCKPILOT_AUTHFILE": "caminho",
        "DOCKPILOT_AUTH_EXTRA": "x",
    }
    for key, value in secret_keys.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("DOCKPILOT_DATA_DIR", "/tmp/dados")
    monkeypatch.setenv("VAR_PRESERVADA", "ok")
    before = os.environ.copy()
    env = config.sanitized_env({"EXTRA": "1"})
    assert not any(key.upper().startswith("DOCKPILOT_AUTH") for key in env)
    assert "ana:segredo" not in repr(env)
    assert "segredo" not in repr(env)
    assert env["DOCKPILOT_DATA_DIR"] == "/tmp/dados"
    assert env["VAR_PRESERVADA"] == "ok"
    assert env["EXTRA"] == "1"
    assert os.environ == before
