#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

VENV_DIR="${DOCKPILOT_VENV:-.venv}"
PYTHON_BIN="${PYTHON:-python3}"

have_deps() {
  "$1" -c "import fastapi, uvicorn, pydantic" >/dev/null 2>&1
}

if [ -x "$VENV_DIR/bin/python" ]; then
  PY="$VENV_DIR/bin/python"
else
  PY="$PYTHON_BIN"
fi

skip_install=0
for arg in "$@"; do
  case "$arg" in
    --stop|-h|--help) skip_install=1 ;;
  esac
done

if [ "$skip_install" -eq 0 ] && ! have_deps "$PY"; then
  echo "Preparando o ambiente Python (instalação automática em $VENV_DIR)…"
  if [ ! -x "$VENV_DIR/bin/python" ]; then
    if "$PYTHON_BIN" -m venv "$VENV_DIR" 2>/dev/null; then
      PY="$VENV_DIR/bin/python"
    elif have_deps "$PYTHON_BIN"; then
      PY="$PYTHON_BIN"
    else
      echo "Não foi possível criar a venv. No Debian/Ubuntu instale: sudo apt install python3-venv" >&2
      exit 1
    fi
  fi
  if [ "$PY" = "$VENV_DIR/bin/python" ]; then
    if ! "$PY" -m pip install --quiet --require-hashes -r requirements.txt; then
      echo "Falha ao instalar as dependências Python. Verifique sua conexão com a internet e tente novamente." >&2
      exit 1
    fi
  fi
fi

if [ "$skip_install" -eq 0 ] && ! have_deps "$PY"; then
  echo "Dependências Python ausentes. Execute manualmente:" >&2
  echo "  $PYTHON_BIN -m venv .venv && .venv/bin/pip install --require-hashes -r requirements.txt" >&2
  exit 1
fi

exec "$PY" app.py "$@"
