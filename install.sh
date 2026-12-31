#!/usr/bin/env bash
# Instalador Linux do DockPilot — user-local, sem root/sudo automático.
# Uso: ./install.sh [--yes] [--no-path|--with-path]
#                 [--no-auto-update|--auto-update] [--dir DIR] [--branch BRANCH]
# Também pode ser executado via: curl -fsSL <url>/install.sh | bash -s -- --yes
set -euo pipefail

REPO_URL_DEFAULT="https://github.com/lalaio1/dockpilot.git"
BRANCH_DEFAULT="main"
DEFAULT_INSTALL_SUBDIR=".local/share/dockpilot"
DEFAULT_BIN_SUBDIR=".local/bin"
AUTO_UPDATE_FILE_NAME=".auto-update"

banner() {
  cat <<'EOF'
             )_)  )_)  )_)
            )___))___))___)\
           )____)____)_____)\\
         _____|____|____|____\\\__
---------\                   /---------
  ^^^^^ ^^^^^^^^^^^^^^^^^^^^^
    ^^^^      ^^^^     ^^^    ^^
         ^^^^      ^^^

  DockPilot — Docker sob controle
  Repositório: https://github.com/lalaio1/dockpilot
  Contato:     https://t.me/lalaio1

EOF
}

usage() {
  banner
  cat <<'EOF'
Instalador do DockPilot para Linux (instalação user-local, sem root).

Uso:
  ./install.sh [opções]
  curl -fsSL https://raw.githubusercontent.com/lalaio1/dockpilot/main/install.sh | bash -s -- [opções]

Opções:
  -y, --yes              Modo não interativo; aceita os padrões (PATH sim, auto-update sim)
  --no-path              Não instala o comando "dockpilot" em ~/.local/bin nem altera o PATH
  --with-path            Instala o comando "dockpilot" e adiciona ~/.local/bin ao PATH se preciso
  --no-auto-update       Desativa o auto-update persistido (.auto-update = off)
  --auto-update          Ativa o auto-update persistido (.auto-update = on)
  --dir DIR              Diretório de instalação (padrão: DOCKPILOT_HOME ou ~/.local/share/dockpilot).
                         Se executado dentro de um checkout local e --dir não for informado,
                         o próprio checkout é usado.
  --branch BRANCH        Branch para git clone (padrão: DOCKPILOT_BRANCH ou main)
  -h, --help             Mostra esta ajuda

Variáveis de ambiente:
  DOCKPILOT_HOME         Diretório de instalação quando não executado dentro do repo
                         (padrão: ~/.local/share/dockpilot)
  DOCKPILOT_REPO_URL     URL git para clone (padrão: https://github.com/lalaio1/dockpilot.git)
  DOCKPILOT_BRANCH       Branch para clone (padrão: main)
  DOCKPILOT_AUTO_UPDATE  1/0 para definir o auto-update inicial sem perguntar
  DOCKPILOT_BIN_DIR      Diretório do comando "dockpilot" (padrão: ~/.local/bin)
  PYTHON                 Intérprete Python >= 3.11 a usar

O instalador cria/valida .venv e instala requirements.txt com --require-hashes.
Nunca executa sudo automaticamente. Requer Linux, Python >= 3.11 com venv/pip;
git é necessário apenas para clonar/atualizar.
EOF
}

die() {
  printf 'dockpilot install: erro: %s\n' "$*" >&2
  exit 1
}

warn() {
  printf 'dockpilot install: aviso: %s\n' "$*" >&2
}

info() {
  printf '%s\n' "$*"
}

expand_tilde() {
  local value="$1"
  case "$value" in
    "~") printf '%s' "$HOME" ;;
    "~/"*) printf '%s/%s' "$HOME" "${value#~/}" ;;
    *) printf '%s' "$value" ;;
  esac
}

make_absolute() {
  local value
  value="$(expand_tilde "$1")"
  case "$value" in
    /*) ;;
    *) value="$PWD/$value" ;;
  esac
  # Remove barras finais (exceto na raiz)
  while [ "$value" != "/" ] && [ "${value%/}" != "$value" ]; do
    value="${value%/}"
  done
  printf '%s' "$value"
}

normalize_bool() {
  local lc
  lc="$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')"
  case "$lc" in
    1|true|yes|on|enable|enabled|s|sim) return 0 ;;
    0|false|no|off|disable|disabled|n|nao|não) return 1 ;;
    *) return 2 ;;
  esac
}

ask_yes_no() {
  local prompt="$1" default="$2" suffix answer
  if [ "$default" = "yes" ]; then
    suffix="[S/n]"
  else
    suffix="[s/N]"
  fi
  if [ -t 0 ]; then
    printf '%s %s ' "$prompt" "$suffix"
    IFS= read -r answer || answer=""
  else
    printf '%s %s ' "$prompt" "$suffix" > /dev/tty
    IFS= read -r answer < /dev/tty || answer=""
  fi
  case "$answer" in
    "") [ "$default" = "yes" ] ;;
    s|S|sim|SIM|Sim|y|Y|yes|YES|Yes) return 0 ;;
    *) return 1 ;;
  esac
}

# ---------------------------------------------------------------------------
# Argumentos
# ---------------------------------------------------------------------------
YES=0
PATH_MODE="auto"          # auto | yes | no
AUTO_UPDATE_MODE="auto"   # auto | yes | no
INSTALL_DIR_ARG=""
BRANCH_ARG=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    -y|--yes)
      YES=1
      ;;
    --no-path)
      PATH_MODE="no"
      ;;
    --with-path)
      PATH_MODE="yes"
      ;;
    --no-auto-update)
      AUTO_UPDATE_MODE="no"
      ;;
    --auto-update)
      AUTO_UPDATE_MODE="yes"
      ;;
    --dir)
      [ "$#" -ge 2 ] || die "--dir exige um diretório"
      INSTALL_DIR_ARG="$2"
      shift
      ;;
    --dir=*)
      INSTALL_DIR_ARG="${1#--dir=}"
      ;;
    --branch)
      [ "$#" -ge 2 ] || die "--branch exige um nome de branch"
      BRANCH_ARG="$2"
      shift
      ;;
    --branch=*)
      BRANCH_ARG="${1#--branch=}"
      ;;
    -*)
      die "opção desconhecida: $1 (use --help)"
      ;;
    *)
      die "argumento inesperado: $1 (use --help)"
      ;;
  esac
  shift
done

# ---------------------------------------------------------------------------
# Sistema operacional
# ---------------------------------------------------------------------------
UNAME_S="$(uname -s 2>/dev/null || printf 'desconhecido')"
if [ "$UNAME_S" != "Linux" ]; then
  cat >&2 <<EOF
Erro: o instalador do DockPilot suporta apenas Linux (sistema detectado: $UNAME_S).
Este instalador é exclusivo para Linux; em outros sistemas use o método de
execução correspondente ou um ambiente Linux/WSL. Nenhuma alteração foi feita.
EOF
  exit 1
fi

banner

# ---------------------------------------------------------------------------
# HOME / diretório de instalação
# ---------------------------------------------------------------------------
if [ -z "${HOME:-}" ]; then
  HOME="$(getent passwd "$(id -u)" 2>/dev/null | cut -d: -f6 || true)"
fi
if [ -n "${HOME:-}" ]; then
  export HOME
fi

SCRIPT_PATH="${BASH_SOURCE[0]:-}"
SCRIPT_DIR=""
if [ -n "$SCRIPT_PATH" ] && [ -f "$SCRIPT_PATH" ]; then
  SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$SCRIPT_PATH")" 2>/dev/null && pwd || true)"
fi
LOCAL_REPO=""
if [ -n "$SCRIPT_DIR" ] \
    && [ -f "$SCRIPT_DIR/app.py" ] \
    && [ -f "$SCRIPT_DIR/requirements.txt" ] \
    && [ -f "$SCRIPT_DIR/scripts/dockpilot" ]; then
  LOCAL_REPO="$SCRIPT_DIR"
elif [ -f "$PWD/app.py" ] \
    && [ -f "$PWD/requirements.txt" ] \
    && [ -f "$PWD/scripts/dockpilot" ]; then
  LOCAL_REPO="$PWD"
fi

if [ -n "$INSTALL_DIR_ARG" ]; then
  case "$INSTALL_DIR_ARG" in
    "~"|"~/"*)
      [ -n "${HOME:-}" ] || die "HOME não está definido para expandir ~; informe um caminho absoluto em --dir."
      ;;
  esac
  INSTALL_DIR="$(make_absolute "$INSTALL_DIR_ARG")"
elif [ -n "$LOCAL_REPO" ]; then
  INSTALL_DIR="$LOCAL_REPO"
elif [ -n "${DOCKPILOT_HOME:-}" ]; then
  case "$DOCKPILOT_HOME" in
    "~"|"~/"*)
      [ -n "${HOME:-}" ] || die "HOME não está definido para expandir DOCKPILOT_HOME."
      ;;
  esac
  INSTALL_DIR="$(make_absolute "$DOCKPILOT_HOME")"
else
  [ -n "${HOME:-}" ] || die "HOME não está definido; defina HOME ou use --dir com um caminho absoluto."
  INSTALL_DIR="$(make_absolute "$HOME/$DEFAULT_INSTALL_SUBDIR")"
fi

NEED_CLONE=0
COPY_FROM_LOCAL=0
if [ -f "$INSTALL_DIR/app.py" ] \
    && [ -f "$INSTALL_DIR/requirements.txt" ] \
    && [ -f "$INSTALL_DIR/scripts/dockpilot" ]; then
  info "Usando instalação existente em: $INSTALL_DIR"
else
  if [ -e "$INSTALL_DIR" ] && [ -n "$(ls -A "$INSTALL_DIR" 2>/dev/null || true)" ]; then
    die "o diretório $INSTALL_DIR existe, não está vazio e não parece ser uma instalação do DockPilot. Escolha outro com --dir ou remova-o manualmente."
  fi
  if [ -n "$LOCAL_REPO" ]; then
    if [ "$INSTALL_DIR" = "$LOCAL_REPO" ]; then
      die "checkout local em $LOCAL_REPO está incompleto (faltam app.py, requirements.txt ou scripts/dockpilot)."
    fi
    COPY_FROM_LOCAL=1
  else
    NEED_CLONE=1
  fi
fi

if [ "$COPY_FROM_LOCAL" -eq 1 ]; then
  info "Copiando checkout local $LOCAL_REPO para $INSTALL_DIR..."
  mkdir -p "$INSTALL_DIR"
  if command -v tar >/dev/null 2>&1; then
    tar -C "$LOCAL_REPO" \
      --exclude='.venv' --exclude='.venv*' --exclude='data' --exclude='__pycache__' \
      --exclude='*.pyc' --exclude='.pytest_cache' --exclude='.auto-update' \
      --exclude='.update-check' --exclude='.update-check.*' \
      -cf - . | tar -C "$INSTALL_DIR" -xf -
  else
    cp -a "$LOCAL_REPO/." "$INSTALL_DIR/"
    rm -rf "$INSTALL_DIR/.venv" "$INSTALL_DIR"/.venv* "$INSTALL_DIR/data" \
      "$INSTALL_DIR/.pytest_cache" "$INSTALL_DIR/.auto-update" \
      "$INSTALL_DIR/.update-check" "$INSTALL_DIR"/.update-check.* 2>/dev/null || true
    find "$INSTALL_DIR" -type d -name __pycache__ -prune -exec rm -rf {} \; 2>/dev/null || true
    find "$INSTALL_DIR" -type f -name '*.pyc' -delete 2>/dev/null || true
  fi
elif [ "$NEED_CLONE" -eq 1 ]; then
  command -v git >/dev/null 2>&1 || die "git não encontrado. Instale git (ex.: apt install git / dnf install git / pacman -S git) ou execute o install.sh dentro de um checkout local."
  REPO_URL="${DOCKPILOT_REPO_URL:-$REPO_URL_DEFAULT}"
  BRANCH="${BRANCH_ARG:-${DOCKPILOT_BRANCH:-$BRANCH_DEFAULT}}"
  [ -n "$BRANCH" ] || BRANCH="$BRANCH_DEFAULT"
  info "Clonando $REPO_URL (branch $BRANCH) em $INSTALL_DIR..."
  mkdir -p "$(dirname "$INSTALL_DIR")"
  if [ -d "$INSTALL_DIR" ]; then
    rmdir "$INSTALL_DIR" 2>/dev/null || true
  fi
  if ! git clone --branch "$BRANCH" -- "$REPO_URL" "$INSTALL_DIR"; then
    die "falha ao clonar o repositório. Verifique conexão, DOCKPILOT_REPO_URL e branch (DOCKPILOT_BRANCH/--branch)."
  fi
fi

[ -f "$INSTALL_DIR/app.py" ] || die "instalação incompleta: app.py ausente em $INSTALL_DIR"
[ -f "$INSTALL_DIR/requirements.txt" ] || die "instalação incompleta: requirements.txt ausente em $INSTALL_DIR"
[ -f "$INSTALL_DIR/run.py" ] || die "instalação incompleta: run.py ausente em $INSTALL_DIR"
[ -f "$INSTALL_DIR/scripts/dockpilot" ] || die "instalação incompleta: scripts/dockpilot ausente em $INSTALL_DIR"
[ -f "$INSTALL_DIR/VERSION" ] || warn "VERSION ausente em $INSTALL_DIR; o comando dockpilot mostrará versão desconhecida."

# ---------------------------------------------------------------------------
# Interatividade e opções persistidas
# ---------------------------------------------------------------------------
INTERACTIVE=0
if [ "$YES" -eq 0 ]; then
  if [ -t 0 ]; then
    INTERACTIVE=1
  elif [ -r /dev/tty ] && [ -w /dev/tty ] && ( : < /dev/tty ) 2>/dev/null; then
    INTERACTIVE=1
  fi
fi

DO_PATH=0
case "$PATH_MODE" in
  yes) DO_PATH=1 ;;
  no) DO_PATH=0 ;;
  auto)
    if [ "$INTERACTIVE" -eq 1 ]; then
      if ask_yes_no "Instalar o comando 'dockpilot' em ~/.local/bin e adicionar ao PATH?" yes; then
        DO_PATH=1
      else
        DO_PATH=0
      fi
    else
      DO_PATH=1
    fi
    ;;
esac

DO_AUTO_UPDATE=1
_EXISTING_AUTO_UPDATE=""
if [ -r "$INSTALL_DIR/$AUTO_UPDATE_FILE_NAME" ]; then
  _EXISTING_AUTO_UPDATE=$(head -n 1 "$INSTALL_DIR/$AUTO_UPDATE_FILE_NAME" 2>/dev/null \
    | tr -d '\r\n' | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' || true)
fi
case "$AUTO_UPDATE_MODE" in
  yes) DO_AUTO_UPDATE=1 ;;
  no) DO_AUTO_UPDATE=0 ;;
  auto)
    if [ -n "${DOCKPILOT_AUTO_UPDATE:-}" ]; then
      set +e
      normalize_bool "$DOCKPILOT_AUTO_UPDATE"
      _au_rc=$?
      set -e
      if [ "$_au_rc" -eq 0 ]; then
        DO_AUTO_UPDATE=1
      elif [ "$_au_rc" -eq 1 ]; then
        DO_AUTO_UPDATE=0
      fi
    else
      _au_existing_rc=2
      if [ -n "$_EXISTING_AUTO_UPDATE" ]; then
        set +e
        normalize_bool "$_EXISTING_AUTO_UPDATE"
        _au_existing_rc=$?
        set -e
      fi
      if [ "$_au_existing_rc" -eq 0 ]; then
        DO_AUTO_UPDATE=1
      elif [ "$_au_existing_rc" -eq 1 ]; then
        DO_AUTO_UPDATE=0
      elif [ "$INTERACTIVE" -eq 1 ]; then
        if ask_yes_no "Ativar auto-update (git pull --ff-only ao iniciar)?" yes; then
          DO_AUTO_UPDATE=1
        else
          DO_AUTO_UPDATE=0
        fi
      else
        DO_AUTO_UPDATE=1
      fi
    fi
    ;;
esac

# ---------------------------------------------------------------------------
# Python >= 3.11 (com venv/ensurepip)
# ---------------------------------------------------------------------------
print_python_help() {
  cat >&2 <<'EOF'
O DockPilot requer Python 3.11 ou superior com venv e pip.

Como instalar (exemplos; o instalador não executa sudo por você):
  Debian/Ubuntu:  sudo apt update && sudo apt install python3 python3-venv python3-pip
  Fedora/RHEL:    sudo dnf install python3 python3-pip
  Arch Linux:     sudo pacman -S --needed python python-pip
  openSUSE:       sudo zypper install python3 python3-pip
  Alpine:         sudo apk add python3 py3-pip py3-virtualenv

Se o Python já existe mas falta o módulo venv (ensurepip), instale o pacote
python3-venv da sua distribuição (ex.: python3.12-venv no Ubuntu/Debian).
EOF
}

check_python_version() {
  "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1
}

check_python_venv() {
  "$1" -c 'import venv, ensurepip' >/dev/null 2>&1
}

PY_BIN=""
FOUND_PROBLEM=""
if [ -n "${PYTHON:-}" ]; then
  if command -v "$PYTHON" >/dev/null 2>&1 || [ -x "$PYTHON" ]; then
    if check_python_version "$PYTHON"; then
      if check_python_venv "$PYTHON"; then
        PY_BIN="$PYTHON"
      else
        FOUND_PROBLEM="PYTHON=$PYTHON sem venv/ensurepip"
      fi
    else
      FOUND_PROBLEM="PYTHON=$PYTHON é anterior ao 3.11"
    fi
  else
    FOUND_PROBLEM="PYTHON=$PYTHON não encontrado"
  fi
else
  for candidate in python3.13 python3.12 python3.11 python3 python; do
    if ! command -v "$candidate" >/dev/null 2>&1; then
      continue
    fi
    if check_python_version "$candidate"; then
      if check_python_venv "$candidate"; then
        PY_BIN="$(command -v "$candidate")"
        break
      fi
      [ -n "$FOUND_PROBLEM" ] || FOUND_PROBLEM="$candidate sem venv/ensurepip"
    else
      [ -n "$FOUND_PROBLEM" ] || FOUND_PROBLEM="$candidate anterior ao 3.11"
    fi
  done
fi

if [ -z "$PY_BIN" ]; then
  print_python_help
  die "Python 3.11+ com venv/ensurepip não encontrado${FOUND_PROBLEM:+ ($FOUND_PROBLEM)}."
fi
PY_BIN="$(command -v "$PY_BIN" 2>/dev/null || printf '%s' "$PY_BIN")"
info "Python selecionado: $("$PY_BIN" --version 2>&1) ($PY_BIN)"

# ---------------------------------------------------------------------------
# Ambiente virtual e dependências
# ---------------------------------------------------------------------------
VENV_DIR="$INSTALL_DIR/.venv"
VENV_PYTHON="$VENV_DIR/bin/python"
REQUIREMENTS_FINGERPRINT_FILE="$VENV_DIR/.requirements.sha256"

requirements_fingerprint() {
  "$PY_BIN" - "$INSTALL_DIR/requirements.txt" <<'PY'
import hashlib
import sys

try:
    data = open(sys.argv[1], "rb").read()
except OSError:
    raise SystemExit(1)
print(hashlib.sha256(data).hexdigest())
PY
}

venv_has_deps() {
  [ -r "$REQUIREMENTS_FINGERPRINT_FILE" ] || return 1
  _expected_fp="$(requirements_fingerprint 2>/dev/null)" || return 1
  [ -n "$_expected_fp" ] || return 1
  _installed_fp="$(cat "$REQUIREMENTS_FINGERPRINT_FILE" 2>/dev/null || true)"
  [ "$_installed_fp" = "$_expected_fp" ] || return 1
  "$VENV_PYTHON" -c 'import fastapi, uvicorn, pydantic' >/dev/null 2>&1 || return 1
  "$VENV_PYTHON" -m pip check >/dev/null 2>&1 || return 1
  return 0
}

if [ ! -x "$VENV_PYTHON" ]; then
  if [ -L "$VENV_DIR" ] && [ ! -e "$VENV_DIR" ]; then
    info "Removendo symlink quebrado em $VENV_DIR e recriando .venv..."
    rm -f "$VENV_DIR" || die "não foi possível remover o symlink quebrado em $VENV_DIR."
  elif [ -e "$VENV_DIR" ] && [ ! -d "$VENV_DIR" ]; then
    info "Removendo arquivo inválido em $VENV_DIR e recriando .venv..."
    rm -f "$VENV_DIR" || die "não foi possível remover o arquivo inválido em $VENV_DIR."
  fi
  if [ -d "$VENV_DIR" ]; then
    info "Recriando ambiente virtual incompleto em $VENV_DIR (venv --clear)..."
    if ! "$PY_BIN" -m venv --clear "$VENV_DIR"; then
      print_python_help
      die "falha ao recriar .venv em $VENV_DIR."
    fi
  else
    info "Criando ambiente virtual em $VENV_DIR..."
    if ! "$PY_BIN" -m venv "$VENV_DIR"; then
      print_python_help
      die "falha ao criar .venv em $VENV_DIR."
    fi
  fi
fi

if [ ! -x "$VENV_PYTHON" ]; then
  die "Python da .venv não encontrado em $VENV_PYTHON após criar o ambiente."
fi

if venv_has_deps; then
  info "Dependências Python já estão funcionais em .venv; instalação ignorada."
else
  REQ_FINGERPRINT="$(requirements_fingerprint 2>/dev/null || true)"
  [ -n "$REQ_FINGERPRINT" ] || die "não foi possível calcular o hash de requirements.txt."
  info "Instalando dependências de requirements.txt (--require-hashes)..."
  if ! "$VENV_PYTHON" -m pip install --quiet --disable-pip-version-check \
      --require-hashes -r "$INSTALL_DIR/requirements.txt"; then
    die "falha ao instalar dependências. Verifique conexão/HTTPS e permissões; depois execute novamente $0."
  fi
  printf '%s\n' "$REQ_FINGERPRINT" > "$REQUIREMENTS_FINGERPRINT_FILE" 2>/dev/null || true
  if ! venv_has_deps; then
    die "dependências instaladas, mas a importação de fastapi/uvicorn/pydantic falhou."
  fi
fi

# ---------------------------------------------------------------------------
# Auto-update persistido
# ---------------------------------------------------------------------------
AUTO_UPDATE_FILE="$INSTALL_DIR/$AUTO_UPDATE_FILE_NAME"
if [ "$DO_AUTO_UPDATE" -eq 1 ]; then
  printf 'on\n' > "$AUTO_UPDATE_FILE"
else
  printf 'off\n' > "$AUTO_UPDATE_FILE"
fi

# ---------------------------------------------------------------------------
# Comando dockpilot no PATH (wrapper copiado com caminho embutido)
# ---------------------------------------------------------------------------
PATH_CHANGED=0
RC_FILE=""
INSTALLED_COMMAND="$INSTALL_DIR/scripts/dockpilot"
BIN_DIR=""

if [ "$DO_PATH" -eq 1 ]; then
  if [ -n "${DOCKPILOT_BIN_DIR:-}" ]; then
    case "$DOCKPILOT_BIN_DIR" in
      "~"|"~/"*)
        [ -n "${HOME:-}" ] || die "HOME não está definido para expandir DOCKPILOT_BIN_DIR."
        ;;
    esac
    BIN_DIR="$(make_absolute "$DOCKPILOT_BIN_DIR")"
  else
    [ -n "${HOME:-}" ] || die "HOME não está definido para instalar o comando em ~/.local/bin; use --no-path ou defina DOCKPILOT_BIN_DIR."
    BIN_DIR="$(make_absolute "$HOME/$DEFAULT_BIN_SUBDIR")"
  fi
  mkdir -p "$BIN_DIR"
  WRAPPER_TMP="$BIN_DIR/.dockpilot.tmp.$$"
  "$PY_BIN" - "$INSTALL_DIR/scripts/dockpilot" "$WRAPPER_TMP" "$INSTALL_DIR" <<'PY'
import sys
from pathlib import Path

src, dst, install_dir = sys.argv[1:4]
text = Path(src).read_text(encoding="utf-8")
if "@INSTALL_DIR@" not in text:
    raise SystemExit("placeholder @INSTALL_DIR@ ausente em scripts/dockpilot")
escaped = (
    install_dir.replace("\\", "\\\\")
    .replace('"', '\\"')
    .replace("$", "\\$")
    .replace("`", "\\`")
)
Path(dst).write_text(text.replace("@INSTALL_DIR@", escaped), encoding="utf-8")
PY
  chmod 755 "$WRAPPER_TMP"
  if [ -e "$BIN_DIR/dockpilot" ] && ! grep -q "dockpilot-wrapper" "$BIN_DIR/dockpilot" 2>/dev/null; then
    BACKUP="$BIN_DIR/dockpilot.bak.$(date +%s)"
    if cp -p "$BIN_DIR/dockpilot" "$BACKUP" 2>/dev/null; then
      warn "arquivo existente em $BIN_DIR/dockpilot salvo como $BACKUP"
    fi
  fi
  mv -f "$WRAPPER_TMP" "$BIN_DIR/dockpilot"
  chmod 755 "$BIN_DIR/dockpilot"
  INSTALLED_COMMAND="$BIN_DIR/dockpilot"

  case ":$PATH:" in
    *":$BIN_DIR:"*)
      ;;
    *)
      if [ -z "${HOME:-}" ]; then
        warn "HOME não está definido; adicione $BIN_DIR ao PATH manualmente."
      else
        if [ -n "${SHELL:-}" ] && [ "${SHELL##*/}" = "zsh" ]; then
          RC_FILE="$HOME/.zshrc"
        elif [ -f "$HOME/.bashrc" ] || { [ -n "${SHELL:-}" ] && [ "${SHELL##*/}" = "bash" ]; }; then
          RC_FILE="$HOME/.bashrc"
        else
          RC_FILE="$HOME/.profile"
        fi
        if _rc_update=$("$PY_BIN" - "$RC_FILE" "$BIN_DIR" "$HOME/.local/bin" <<'PY' 2>/dev/null
import re
import sys
from pathlib import Path

rc_path = Path(sys.argv[1])
bin_dir = sys.argv[2]
default_bin = sys.argv[3]
start = "# >>> dockpilot PATH >>>"
end = "# <<< dockpilot PATH <<<"
if bin_dir == default_bin:
    path_line = 'export PATH="$HOME/.local/bin:$PATH"'
else:
    escaped = bin_dir.replace("'", "'\"'\"'")
    path_line = f"export PATH='{escaped}:$PATH'"
block = f"{start}\n{path_line}\n{end}\n"
try:
    text = rc_path.read_text(encoding="utf-8") if rc_path.exists() else ""
except OSError:
    raise SystemExit(1)
pattern = re.compile(re.escape(start) + r".*?" + re.escape(end) + r"\n?", re.S)
match = pattern.search(text)
if match:
    if match.group(0).strip() == block.strip():
        print("unchanged")
        raise SystemExit(0)
    updated = text[: match.start()] + block + text[match.end() :]
else:
    prefix = text
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    if prefix:
        prefix += "\n"
    updated = prefix + block
try:
    rc_path.parent.mkdir(parents=True, exist_ok=True)
    rc_path.write_text(updated, encoding="utf-8")
except OSError:
    raise SystemExit(1)
print("updated")
PY
        ); then
          case "$_rc_update" in
            updated|unchanged) PATH_CHANGED=1 ;;
          esac
        else
          warn "não foi possível atualizar $RC_FILE; adicione $BIN_DIR ao PATH manualmente."
        fi
      fi
      ;;
  esac
fi

# ---------------------------------------------------------------------------
# Resumo
# ---------------------------------------------------------------------------
VERSION_VALUE="desconhecida"
if [ -r "$INSTALL_DIR/VERSION" ]; then
  VERSION_VALUE="$(tr -d '\r\n' < "$INSTALL_DIR/VERSION" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
  [ -n "$VERSION_VALUE" ] || VERSION_VALUE="desconhecida"
fi

info ""
info "============================================================"
info " DockPilot instalado com sucesso!"
info "============================================================"
info "  Versão:        $VERSION_VALUE"
info "  Diretório:     $INSTALL_DIR"
info "  Ambiente:      $VENV_DIR"
if [ "$DO_AUTO_UPDATE" -eq 1 ]; then
  info "  Auto-update:   ativado ($AUTO_UPDATE_FILE)"
else
  info "  Auto-update:   desativado ($AUTO_UPDATE_FILE)"
fi
if [ "$DO_PATH" -eq 1 ]; then
  info "  Comando:       $INSTALLED_COMMAND"
else
  info "  Comando:       $INSTALLED_COMMAND (não instalado no PATH; use este caminho)"
fi
info ""
if [ "$DO_PATH" -eq 1 ] && [ "$PATH_CHANGED" -eq 1 ]; then
  info "O PATH foi atualizado em $RC_FILE. Abra um novo terminal ou execute:"
  info "  source \"$RC_FILE\""
fi

if [ "$DO_PATH" -eq 1 ] && [ "$INSTALLED_COMMAND" = "$BIN_DIR/dockpilot" ]; then
  CMD_HINT="dockpilot"
else
  CMD_HINT="\"$INSTALLED_COMMAND\""
fi

info "Como usar:"
info "  Iniciar:    $CMD_HINT            (http://127.0.0.1:8765)"
info "  Parar:      $CMD_HINT stop"
info "  Atualizar:  $CMD_HINT update"
info "  Status:     $CMD_HINT status"
info ""
info "Dica: para acesso remoto use '$CMD_HINT --tunnel' ou autenticação (--auth-file)."
info "Por padrão o DockPilot escuta apenas em 127.0.0.1:8765."
info ""
info "Repositório: https://github.com/lalaio1/dockpilot"
info "Contato:     https://t.me/lalaio1"
