#!/bin/sh
# Wrapper POSIX fino: toda a inicializacao (venv, dependencias e app.py)
# fica centralizada em run.py (compartilhado com run.ps1 e run.bat).
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$SCRIPT_DIR" || exit 1

check_python() {
  "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1
}

PY=""
if [ -n "${PYTHON:-}" ]; then
  if check_python "$PYTHON"; then
    PY="$PYTHON"
  fi
else
  for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 && check_python "$candidate"; then
      PY="$candidate"
      break
    fi
  done
fi

if [ -z "$PY" ]; then
  echo "DockPilot requer Python 3.11 ou superior, mas nenhuma versao compativel foi encontrada." >&2
  echo "Instale uma versao atual em https://www.python.org/downloads/ e tente novamente." >&2
  exit 1
fi

exec "$PY" "$SCRIPT_DIR/run.py" "$@"
