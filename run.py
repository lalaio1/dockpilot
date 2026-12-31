#!/usr/bin/env python3
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
MIN_PYTHON = (3, 11)


def _venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _check_python_version() -> None:
    if sys.version_info < MIN_PYTHON:
        sys.stderr.write(
            "DockPilot requer Python 3.11 ou superior "
            f"(encontrado {sys.version_info.major}.{sys.version_info.minor}). "
            "Instale uma versao atual em https://www.python.org/downloads/ e tente novamente.\n"
        )
        raise SystemExit(1)


def _create_venv(system_python: str, venv_dir: Path):
    """Cria/recria a venv, removendo symlink quebrado e usando --clear se preciso."""
    if venv_dir.is_symlink() and not venv_dir.exists():
        try:
            venv_dir.unlink()
        except OSError:
            pass
    command = [system_python, "-m", "venv"]
    if venv_dir.exists() and venv_dir.is_dir():
        command.append("--clear")
    command.append(str(venv_dir))
    try:
        return subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        return None


def _have_deps(python_bin: str) -> bool:
    try:
        result = subprocess.run(
            [python_bin, "-c", "import fastapi, uvicorn, pydantic"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def main(argv: list[str]) -> int:
    _check_python_version()
    try:
        os.chdir(PROJECT_DIR)
    except OSError:
        pass

    venv_value = os.environ.get("DOCKPILOT_VENV", "").strip() or ".venv"
    venv_dir = Path(venv_value).expanduser()
    if not venv_dir.is_absolute():
        venv_dir = PROJECT_DIR / venv_dir
    venv_python = _venv_python(venv_dir)
    system_python = os.environ.get("PYTHON", "").strip() or sys.executable

    using_venv = venv_python.is_file()
    python_bin = str(venv_python) if using_venv else system_python

    skip_install = any(arg in ("--stop", "-h", "--help") for arg in argv)

    if not skip_install and not _have_deps(python_bin):
        print(
            f"Preparando o ambiente Python (instalação automática em {venv_dir})…",
            flush=True,
        )
        if not using_venv:
            created = _create_venv(system_python, venv_dir)
            if created is not None and created.returncode == 0 and venv_python.is_file():
                using_venv = True
                python_bin = str(venv_python)
            elif _have_deps(system_python):
                python_bin = system_python
                using_venv = False
            else:
                sys.stderr.write(
                    "Não foi possível criar a venv. Instale o Python 3.11+ com o módulo venv "
                    "(no Windows, reinstale o Python marcando 'pip' e 'venv').\n"
                )
                return 1
        if using_venv:
            installed = None
            try:
                installed = subprocess.run(
                    [
                        python_bin,
                        "-m",
                        "pip",
                        "install",
                        "--quiet",
                        "--require-hashes",
                        "-r",
                        "requirements.txt",
                    ],
                    cwd=str(PROJECT_DIR),
                    check=False,
                )
            except OSError:
                installed = None
            if installed is None or installed.returncode != 0:
                sys.stderr.write(
                    "Falha ao instalar as dependências Python. "
                    "Verifique sua conexão com a internet e tente novamente.\n"
                )
                return 1

    if not skip_install and not _have_deps(python_bin):
        sys.stderr.write("Dependências Python ausentes. Execute manualmente:\n")
        sys.stderr.write(
            f'  "{system_python}" -m venv "{venv_dir}" && '
            f'"{venv_python}" -m pip install --require-hashes -r requirements.txt\n'
        )
        return 1

    command = [python_bin, str(PROJECT_DIR / "app.py"), *argv]
    try:
        proc = subprocess.Popen(command, cwd=str(PROJECT_DIR))
    except OSError as exc:
        sys.stderr.write(f"Não foi possível iniciar o DockPilot: {exc}\n")
        return 1
    try:
        return int(proc.wait() or 0)
    except KeyboardInterrupt:
        try:
            return int(proc.wait(timeout=10) or 0)
        except subprocess.TimeoutExpired:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        except KeyboardInterrupt:
            try:
                proc.terminate()
            except Exception:
                pass
        return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
