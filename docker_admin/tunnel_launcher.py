#!/usr/bin/env python3
from __future__ import annotations

import ctypes
import os
import signal
import sys

PR_SET_PDEATHSIG = 1


def _set_pdeathsig() -> None:
    if not sys.platform.startswith("linux"):
        return
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl(PR_SET_PDEATHSIG, signal.SIGTERM, 0, 0, 0)
    except Exception:
        pass


def main() -> int:
    args = sys.argv[1:]
    if "--" not in args:
        print("Uso: tunnel_launcher.py -- BINÁRIO [argumentos...]", file=sys.stderr)
        return 2
    index = args.index("--")
    command = args[index + 1 :]
    if not command:
        print("Binário do cloudflared não informado.", file=sys.stderr)
        return 2

    parent = os.getppid()
    _set_pdeathsig()
    if os.getppid() != parent:
        return 1

    try:
        os.execv(command[0], command)
    except OSError as exc:
        print(f"Não foi possível executar o cloudflared: {exc}", file=sys.stderr)
        return 127


if __name__ == "__main__":
    raise SystemExit(main())
