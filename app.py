#!/usr/bin/env python3
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import secrets
import signal
import stat
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path


def _port_type(value: str) -> int:
    message = "porta inválida; use um número inteiro entre 1 e 65535."
    text = str(value).strip()
    if not text or not text.isascii() or not text.isdigit():
        raise argparse.ArgumentTypeError(message)
    digits = text.lstrip("0")
    if not digits:
        number = 0
    elif len(digits) > 5:
        raise argparse.ArgumentTypeError(message)
    else:
        number = int(digits)
    if not 1 <= number <= 65535:
        raise argparse.ArgumentTypeError(message)
    return number


def _pid_path() -> Path:
    from docker_admin import config

    config.ensure_data_dir()
    return config.DATA_DIR / "dockpilot.pid"


def _read_pid_data(pid_file: Path) -> dict | None:
    try:
        data = json.loads(pid_file.read_text(encoding="utf-8").strip())
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _as_pid(value) -> int | None:
    try:
        pid = int(value)
    except (TypeError, ValueError):
        return None
    return pid if pid > 0 else None


def _read_pid(pid_file: Path) -> int | None:
    data = _read_pid_data(pid_file)
    if data is None:
        return None
    return _as_pid(data.get("pid"))


def _read_tunnel_pid(pid_file: Path) -> int | None:
    data = _read_pid_data(pid_file)
    if data is None:
        return None
    return _as_pid(data.get("tunnel_pid"))


@contextmanager
def _pid_file_lock(pid_file: Path):
    lock_path = pid_file.with_name(f"{pid_file.name}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError as exc:
        try:
            os.close(fd)
        except OSError:
            pass
        raise RuntimeError(
            "Não foi possível obter o bloqueio do arquivo de PID do DockPilot."
        ) from exc
    try:
        yield
    finally:
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass


def _write_pid_data(pid_file: Path, data: dict) -> None:
    from docker_admin import platform_compat as plat

    payload = json.dumps(data)
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{pid_file.name}.", suffix=".tmp", dir=str(pid_file.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, pid_file)
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
    if plat.is_windows():
        return
    try:
        os.chmod(pid_file, 0o600)
    except OSError:
        pass


def _update_pid_file(pid_file: Path, **changes) -> None:
    data = _read_pid_data(pid_file)
    if data is None or _as_pid(data.get("pid")) != os.getpid():
        return
    data.update(changes)
    if "tunnel_pid" in changes and "tunnel_start" not in changes:
        from docker_admin import platform_compat as plat

        new_tunnel_pid = _as_pid(data.get("tunnel_pid"))
        data["tunnel_start"] = (
            plat.process_start_time(new_tunnel_pid) if new_tunnel_pid else None
        )
    try:
        _write_pid_data(pid_file, data)
    except OSError:
        pass


def _start_token_matches(pid: int, start_time) -> bool:
    if start_time is None:
        return True
    from docker_admin import platform_compat as plat

    current = plat.process_start_time(pid)
    try:
        return current is not None and int(current) == int(start_time)
    except (TypeError, ValueError):
        return False


def _pid_is_dockpilot(pid: int, start_time=None) -> bool:
    if not _start_token_matches(pid, start_time):
        return False
    from docker_admin import platform_compat as plat

    if plat.is_windows():
        if not plat.pid_alive(pid):
            return False
        cmdline = plat.process_cmdline(pid)
        if cmdline is not None:
            return "app.py" in cmdline or "docker_admin.main" in cmdline
        return plat.image_is_python(pid)

    cmdline = Path(f"/proc/{pid}/cmdline")
    if cmdline.exists():
        try:
            text = cmdline.read_bytes().replace(b"\x00", b" ").decode("utf-8", "replace")
            if "app.py" in text or "docker_admin.main" in text:
                return True
            stat_path = Path(f"/proc/{pid}/stat")
            try:
                state = stat_path.read_text(encoding="utf-8", errors="replace").rsplit(")", 1)[1].strip().split()[0]
            except Exception:
                state = ""
            if state == "Z":
                return False
            return False
        except OSError:
            pass
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _pid_is_tunnel(pid: int, start_time=None) -> bool:
    if not _start_token_matches(pid, start_time):
        return False
    from docker_admin import platform_compat as plat

    if plat.is_windows():
        if not plat.pid_alive(pid):
            return False
        cmdline = plat.process_cmdline(pid)
        if cmdline is None:
            return plat.image_is_cloudflared(pid) or plat.image_is_python(pid)
        text = cmdline.strip()
        if not text:
            return False
        low = text.lower()
        if "tunnel_launcher.py" in low:
            return True
        first = text.split(" ", 1)[0].strip('"').replace("\\", "/")
        image = first.rsplit("/", 1)[-1].lower()
        return ("cloudflared" in image or "cloudflared" in low) and "tunnel" in low

    cmdline = Path(f"/proc/{pid}/cmdline")
    try:
        raw = cmdline.read_bytes()
    except OSError:
        return False
    if not raw:
        return False
    text = raw.replace(b"\x00", b" ").decode("utf-8", "replace").strip()
    low = text.lower()
    if "tunnel_launcher.py" in low:
        return True
    first = text.split(" ", 1)[0]
    return ("cloudflared" in Path(first).name.lower() or "cloudflared" in low) and "tunnel" in low


def _terminate_pid(pid: int, is_alive, timeout: float = 8.0) -> bool:
    if not is_alive(pid):
        return True
    from docker_admin import platform_compat as plat

    if plat.is_windows():
        try:
            plat.terminate_process(pid, force=False)
        except Exception:
            pass
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not is_alive(pid):
                return True
            time.sleep(0.1)
        try:
            plat.terminate_process(pid, force=True)
            time.sleep(0.2)
        except Exception:
            return False
        return not is_alive(pid)
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not is_alive(pid):
            return True
        time.sleep(0.1)
    try:
        os.kill(pid, signal.SIGKILL)
        time.sleep(0.2)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return not is_alive(pid)


def cleanup_orphan_tunnel(pid_file: Path | None = None) -> int | None:
    pid_file = pid_file or _pid_path()
    data = _read_pid_data(pid_file)
    if not data:
        return None
    server_pid = _as_pid(data.get("pid"))
    server_start = data.get("process_start")
    if (
        server_pid
        and server_pid != os.getpid()
        and _pid_is_dockpilot(server_pid, server_start)
    ):
        return None
    tunnel_pid = _as_pid(data.get("tunnel_pid"))
    tunnel_start = data.get("tunnel_start")
    if not tunnel_pid or not _pid_is_tunnel(tunnel_pid, tunnel_start):
        return None
    print(
        f"Encerrando túnel órfão do Cloudflare (PID {tunnel_pid})…",
        file=sys.stderr,
    )
    if not _terminate_pid(tunnel_pid, lambda p: _pid_is_tunnel(p, tunnel_start)):
        return tunnel_pid
    data["tunnel_pid"] = None
    data["tunnel_start"] = None
    try:
        _write_pid_data(pid_file, data)
    except OSError:
        pass
    return None


def acquire_pid_file(
    host: str, port: int, tunnel: bool, tunnel_pid: int | None = None
) -> Path:
    from docker_admin import platform_compat as plat

    pid_file = _pid_path()
    with _pid_file_lock(pid_file):
        if pid_file.exists():
            existing_data = _read_pid_data(pid_file)
            existing = _as_pid(existing_data.get("pid")) if existing_data else None
            existing_start = (
                existing_data.get("process_start") if existing_data else None
            )
            if (
                existing
                and existing != os.getpid()
                and _pid_is_dockpilot(existing, existing_start)
            ):
                try:
                    old = json.loads(pid_file.read_text(encoding="utf-8"))
                    where = f"http://{old.get('host', host)}:{old.get('port', port)}"
                except Exception:
                    where = "em execução"
                run_cmd = plat.run_command()
                raise RuntimeError(
                    f"O DockPilot já está em execução (PID {existing}, {where}). "
                    f"Use {run_cmd} --stop para encerrá-lo antes de iniciar outra instância."
                )
        tunnel_pid_value = _as_pid(tunnel_pid)
        data = {
            "pid": os.getpid(),
            "process_start": plat.process_start_time(os.getpid()),
            "host": host,
            "port": int(port),
            "tunnel": bool(tunnel),
            "tunnel_pid": tunnel_pid_value,
            "tunnel_start": (
                plat.process_start_time(tunnel_pid_value)
                if tunnel_pid_value
                else None
            ),
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        _write_pid_data(pid_file, data)
    return pid_file


def write_pid_file(host: str, port: int, tunnel: bool) -> Path:
    return acquire_pid_file(host, port, tunnel)


def remove_pid_file(pid_file: Path) -> None:
    try:
        data = json.loads(pid_file.read_text(encoding="utf-8"))
        if int(data.get("pid", -1)) != os.getpid():
            return
    except Exception:
        pass
    try:
        pid_file.unlink(missing_ok=True)
    except OSError:
        pass


def stop_instance() -> int:
    pid_file = _pid_path()
    if not pid_file.exists():
        print("Nenhuma instância do DockPilot em execução (arquivo de PID não encontrado).")
        return 0
    data = _read_pid_data(pid_file)
    if data is None:
        try:
            pid_file.unlink(missing_ok=True)
        except OSError:
            pass
        print("Arquivo de PID inválido; removido.", file=sys.stderr)
        return 1
    pid = _as_pid(data.get("pid"))
    pid_start = data.get("process_start")
    tunnel_pid = _as_pid(data.get("tunnel_pid"))
    tunnel_start = data.get("tunnel_start")

    def _server_alive(value: int) -> bool:
        return _pid_is_dockpilot(value, pid_start)

    def _tunnel_alive(value: int) -> bool:
        return _pid_is_tunnel(value, tunnel_start)

    def _stop_tunnel_pid() -> None:
        if tunnel_pid and _tunnel_alive(tunnel_pid):
            if _terminate_pid(tunnel_pid, _tunnel_alive, timeout=5.0):
                print(f"Túnel do Cloudflare (PID {tunnel_pid}) encerrado.")

    if pid is None:
        _stop_tunnel_pid()
        try:
            pid_file.unlink(missing_ok=True)
        except OSError:
            pass
        print("Arquivo de PID inválido; removido.", file=sys.stderr)
        return 1

    if pid == os.getpid():
        _stop_tunnel_pid()
        pid_file.unlink(missing_ok=True)
        print("O arquivo de PID aponta para este próprio processo; registro removido.", file=sys.stderr)
        return 1
    if not _server_alive(pid):
        _stop_tunnel_pid()
        pid_file.unlink(missing_ok=True)
        print(f"O PID {pid} não corresponde a uma instância do DockPilot; registro antigo removido.")
        return 0

    if not _terminate_pid(pid, _server_alive, timeout=8.0):
        print(f"Não foi possível encerrar o DockPilot (PID {pid}).", file=sys.stderr)
        return 1

    _stop_tunnel_pid()

    try:
        pid_file.unlink(missing_ok=True)
    except OSError:
        pass
    print(f"DockPilot (PID {pid}) encerrado.")
    return 0


_TUNNEL_DNS_CHECK_FALSE = {"0", "false", "no", "off", "nao", "não", "disable", "disabled"}


def _tunnel_dns_check_enabled() -> bool:
    raw = os.environ.get("DOCKPILOT_TUNNEL_DNS_CHECK", "").strip().casefold()
    return raw not in _TUNNEL_DNS_CHECK_FALSE


def _print_tunnel_banner(
    url: str, user: str, password: str | None, *, dns_check: bool = True
) -> None:
    print()
    print("=" * 72)
    if dns_check:
        print("  DockPilot — túnel Cloudflare criado; aguardando DNS do Quick Tunnel")
    else:
        print("  DockPilot — Cloudflare Quick Tunnel (checagem de DNS desativada)")
    print(f"  URL pública : {url}")
    print(f"  Usuário     : {user}")
    if password:
        print(f"  Senha       : {password}  (gerada automaticamente para esta execução)")
    else:
        print("  Senha       : a definida em --auth / --auth-file / DOCKPILOT_AUTH")
    if dns_check:
        print("  A URL ainda NÃO está pronta para acesso: o Cloudflare pode levar de")
        print("  segundos a vários minutos para publicar o DNS do Quick Tunnel.")
        print('  NÃO abra nem compartilhe antes de aparecer "URL pronta para acesso";')
        print("  um erro de DNS pode ficar em cache no navegador/provedor (até ~30 min).")
    else:
        print("  O DNS do Quick Tunnel pode levar de segundos a vários minutos para")
        print("  começar a resolver. Se a URL não abrir, aguarde antes de tentar de novo;")
        print("  um erro de DNS pode ficar em cache no navegador/provedor (até ~30 min).")
    print("  A URL muda a cada nova execução. Ctrl+C encerra servidor e túnel.")
    print("=" * 72)
    sys.stdout.flush()


def _print_tunnel_ready(url: str, elapsed: float) -> None:
    seconds = max(0.0, float(elapsed))
    print()
    print("=" * 72)
    print(f"  URL pronta para acesso — DNS confirmado em {seconds:.1f} s")
    print(f"  URL pública : {url}")
    print("  Envie a URL e as credenciais exibidas acima para quem vai acessar.")
    print("  A URL muda a cada nova execução. Ctrl+C encerra servidor e túnel.")
    print("=" * 72)
    sys.stdout.flush()


def _print_tunnel_timeout(url: str, elapsed: float) -> None:
    minutes = max(0.0, float(elapsed)) / 60.0
    print()
    print("=" * 72)
    print(f"  Aviso: o DNS de {url} ainda não foi confirmado após {minutes:.1f} min.")
    print("  O túnel continua ativo, mas a URL pode ainda não estar acessível.")
    print("  Verifique a conexão com a internet e o DNS da sua rede. Se persistir,")
    print("  pare com Ctrl+C e inicie novamente para gerar outra URL.")
    print("=" * 72)
    sys.stdout.flush()


def _start_server(
    args, *, binary, auth_user: str, generated_password: str | None, uvicorn, pid_file: Path
) -> None:
    tunnel: dict[str, object] = {"proc": None}

    def stop_tunnel() -> None:
        proc = tunnel.get("proc")
        if proc is not None:
            try:
                proc.stop()
            except Exception:
                pass
            tunnel["proc"] = None
            _update_pid_file(pid_file, tunnel_pid=None)

    def start_tunnel() -> None:
        from docker_admin.tunnel import TunnelProcess

        def _on_tunnel_error(detail: str) -> None:
            print("\nNão foi possível iniciar o túnel do Cloudflare:", file=sys.stderr)
            print(detail, file=sys.stderr)
            print(
                "O servidor local continua ativo. Verifique a internet e tente novamente.",
                file=sys.stderr,
            )

        target_host = "127.0.0.1"
        if args.host == "::":
            target_host = "::1"
        elif args.host not in ("", "0.0.0.0", "127.0.0.1", "localhost"):
            target_host = args.host

        dns_check = _tunnel_dns_check_enabled()
        ready_callback = (
            (lambda url, elapsed: _print_tunnel_ready(url, elapsed)) if dns_check else None
        )
        timeout_callback = (
            (lambda url, elapsed: _print_tunnel_timeout(url, elapsed)) if dns_check else None
        )
        try:
            proc = TunnelProcess(
                binary,
                args.port,
                target_host=target_host,
                on_url=lambda url: _print_tunnel_banner(
                    url, auth_user, generated_password, dns_check=dns_check
                ),
                on_error=_on_tunnel_error,
                on_ready=ready_callback,
                on_ready_timeout=timeout_callback,
            ).start()
        except RuntimeError as exc:
            print(f"\nErro: {exc}", file=sys.stderr)
            print("O servidor local continua ativo, mas sem túnel público.", file=sys.stderr)
            return
        tunnel["proc"] = proc
        if getattr(proc, "pid", None):
            _update_pid_file(pid_file, tunnel_pid=proc.pid)

    config = uvicorn.Config(
        "docker_admin.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level="info",
    )

    if not args.tunnel:
        uvicorn.run(
            "docker_admin.main:app",
            host=args.host,
            port=args.port,
            reload=args.reload,
            log_level="info",
        )
        return

    class TunnelServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            try:
                start_tunnel()
            except Exception as exc:
                print(f"\nErro ao iniciar o túnel: {exc}", file=sys.stderr)

        async def shutdown(self, sockets=None):
            stop_tunnel()
            await super().shutdown(sockets=sockets)

    try:
        TunnelServer(config).run()
    finally:
        stop_tunnel()


def _is_loopback_host(host: str) -> bool:
    text = str(host or "").strip().strip("[]").lower()
    if text == "localhost":
        return True
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    # Versões recentes do CPython passaram a considerar endereços IPv4
    # mapeados em IPv6 (ex.: ::ffff:127.0.0.1) como loopback. Mantemos a
    # classificação conservadora: apenas endereços loopback literais são
    # aceitos sem autenticação, independentemente da versão do Python.
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return False
    return address.is_loopback


def _load_auth_file(raw_path: str) -> str:
    path = Path(raw_path).expanduser()
    try:
        info = path.stat()
    except OSError as exc:
        raise ValueError(f"Não foi possível ler o arquivo de credenciais {path}: {exc}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"O caminho {path} não é um arquivo regular.")
    from docker_admin import platform_compat as plat

    if not plat.is_windows() and stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError(
            f"O arquivo de credenciais {path} deve ter permissão 0600 (sem acesso para grupo/outros)."
        )
    if info.st_size > 4096:
        raise ValueError("O arquivo de credenciais é grande demais.")
    try:
        content = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ValueError(f"Não foi possível ler o arquivo de credenciais {path}: {exc}") from exc
    if not content:
        raise ValueError("O arquivo de credenciais está vazio.")
    return content


def main() -> None:
    from docker_admin import platform_compat as plat

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(errors="replace")
            except (OSError, ValueError):
                pass

    run_cmd = plat.run_command()
    auth_file_help = (
        "Lê USUARIO:SENHA de um arquivo de texto (proteja-o com ACL NTFS restrita ao seu usuário)."
        if plat.is_windows()
        else "Lê USUARIO:SENHA de um arquivo com permissão 0600 (mais seguro que --auth)."
    )
    parser = argparse.ArgumentParser(
        description="DockPilot — administração de Docker com interface web.",
        epilog=(
            f"Exemplos: {run_cmd} | {run_cmd} --tunnel | {run_cmd} --auth-file ~/.dockpilot-auth | "
            f"{run_cmd} --install | {run_cmd} --stop"
        ),
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("DOCKPILOT_HOST", "127.0.0.1"),
        help="Endereço de escuta (padrão: 127.0.0.1). Bind externo exige login ou --allow-insecure.",
    )
    parser.add_argument(
        "--port",
        type=_port_type,
        default=None,
        help="Porta HTTP (padrão: 8765 ou DOCKPILOT_PORT).",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Recarrega o servidor ao editar o código (desenvolvimento).",
    )
    parser.add_argument(
        "--tunnel",
        "--share",
        "--online",
        dest="tunnel",
        action="store_true",
        help=(
            "Inicia também um túnel público gratuito do Cloudflare "
            "(instala o cloudflared automaticamente se faltar). "
            "O acesso é protegido por login, gerado automaticamente se --auth não for informado."
        ),
    )
    parser.add_argument(
        "--auth",
        metavar="USUARIO:SENHA",
        default="",
        help=(
            "Protege o acesso com login e senha (também via DOCKPILOT_AUTH). "
            "Evite usar em produção: a senha fica visível em argv; prefira --auth-file."
        ),
    )
    parser.add_argument(
        "--auth-file",
        metavar="ARQUIVO",
        default="",
        help=auth_file_help,
    )
    parser.add_argument(
        "--allow-insecure",
        action="store_true",
        help="Permite explicitamente bind em interface externa sem autenticação (não recomendado).",
    )
    parser.add_argument(
        "--install",
        action="store_true",
        help=f"Instala/verifica o cloudflared e sai (as dependências Python são instaladas pelo {run_cmd}).",
    )
    parser.add_argument(
        "--stop",
        action="store_true",
        help="Encerra a instância do DockPilot em execução e o túnel associado.",
    )
    args = parser.parse_args()

    if args.port is None:
        raw_port = os.environ.get("DOCKPILOT_PORT", "8765")
        try:
            args.port = _port_type(raw_port)
        except argparse.ArgumentTypeError as exc:
            parser.error(f"DOCKPILOT_PORT inválida ({raw_port!r}): {exc}")

    if args.stop:
        raise SystemExit(stop_instance())

    if args.install:
        try:
            from docker_admin.tunnel import ensure_cloudflared

            binary = ensure_cloudflared()
        except RuntimeError as exc:
            print(f"Erro: {exc}", file=sys.stderr)
            raise SystemExit(1)
        print(f"cloudflared pronto em: {binary}")
        print(f"Instalação concluída. Para iniciar localmente: {run_cmd}")
        print(f"Para compartilhar na internet: {run_cmd} --tunnel")
        return

    if args.tunnel and args.reload:
        parser.error("--tunnel não pode ser combinado com --reload.")

    from docker_admin.auth import auth_from_env, parse_auth_spec

    auth_spec = ""
    if args.auth_file:
        if args.auth:
            parser.error("Use apenas uma das opções: --auth ou --auth-file.")
        try:
            auth_spec = _load_auth_file(args.auth_file)
        except ValueError as exc:
            parser.error(str(exc))
    else:
        auth_spec = (args.auth or os.environ.get("DOCKPILOT_AUTH", "")).strip()

    if auth_spec:
        try:
            auth_user, auth_pass = parse_auth_spec(auth_spec)
        except ValueError as exc:
            parser.error(str(exc))
        os.environ["DOCKPILOT_AUTH"] = f"{auth_user}:{auth_pass}"

    try:
        existing_auth = auth_from_env()
    except ValueError as exc:
        parser.error(str(exc))

    generated_password: str | None = None
    if existing_auth is not None:
        auth_user = existing_auth.user
        if args.tunnel and len(existing_auth.password) < 12:
            parser.error(
                "Em modo --tunnel, a senha manual deve ter pelo menos 12 caracteres "
                "(use uma senha longa ou deixe o DockPilot gerar uma)."
            )
    elif args.tunnel:
        auth_user = "dockpilot"
        generated_password = secrets.token_urlsafe(18)
        os.environ["DOCKPILOT_AUTH"] = f"{auth_user}:{generated_password}"
    else:
        auth_user = ""

    try:
        import uvicorn
    except ImportError:
        print(
            "Dependências ausentes. Execute: pip install -r requirements.txt",
            file=sys.stderr,
        )
        raise SystemExit(1)

    remaining_tunnel = cleanup_orphan_tunnel()
    if remaining_tunnel and not auth_user:
        print(
            f"Erro: há um túnel ativo conhecido (PID {remaining_tunnel}) e o servidor seria "
            "iniciado sem autenticação. Encerre o túnel com --stop ou inicie com --auth/--tunnel.",
            file=sys.stderr,
        )
        raise SystemExit(1)

    if not _is_loopback_host(args.host) and not auth_user:
        if not args.allow_insecure:
            print(
                "Erro: o DockPilot concede controle administrativo sobre o Docker e não pode "
                f"escutar em {args.host}:{args.port} sem autenticação.\n"
                "Use --auth/--auth-file/--tunnel (recomendado), escute em 127.0.0.1 ou, "
                "se realmente necessário, passe --allow-insecure explicitamente.",
                file=sys.stderr,
            )
            raise SystemExit(1)
        print(
            "AVISO: o DockPilot dá controle administrativo sobre o Docker e não possui autenticação.\n"
            f"        Você optou por expor a interface em {args.host}:{args.port} com --allow-insecure. "
            "Use apenas em redes confiáveis.",
            file=sys.stderr,
        )
    elif not _is_loopback_host(args.host) and auth_user:
        print(
            f"AVISO: expondo a interface em {args.host}:{args.port} com login ativado "
            f"(usuário '{auth_user}').",
            file=sys.stderr,
        )

    try:
        pid_file = acquire_pid_file(args.host, args.port, args.tunnel)
    except RuntimeError as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        raise SystemExit(1)

    try:
        binary = None
        if args.tunnel:
            from docker_admin.tunnel import ensure_cloudflared

            try:
                binary = ensure_cloudflared()
            except RuntimeError as exc:
                print(f"Erro: {exc}", file=sys.stderr)
                raise SystemExit(1)

        _start_server(
            args,
            binary=binary,
            auth_user=auth_user,
            generated_password=generated_password,
            uvicorn=uvicorn,
            pid_file=pid_file,
        )
    except RuntimeError as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        raise SystemExit(1)
    except KeyboardInterrupt:
        pass
    finally:
        remove_pid_file(pid_file)


if __name__ == "__main__":
    main()
