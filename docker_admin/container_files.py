from __future__ import annotations

import logging
import os
import queue
import secrets
import signal
import subprocess
import threading
import time
import zlib
from dataclasses import dataclass, field
from typing import Any, Iterator

from . import config
from . import platform_compat as plat
from .docker_client import DockerError, _ensure_name
from .runtime import docker

logger = logging.getLogger("dockpilot.files")

MAX_PATH_LENGTH = 4096
MAX_PREVIEW_BYTES = 2 * 1024 * 1024
MAX_WRITE_BYTES = 2 * 1024 * 1024
MAX_LIST_ENTRIES = 5000
MAX_LIST_OUTPUT = 16 * 1024 * 1024
MAX_UPLOAD_BYTES = 64 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024
MAX_ARCHIVE_SELECTION = 100
MAX_ARCHIVE_ENTRIES = 5000
MAX_ARCHIVE_FILES = 2000
MAX_ARCHIVE_DEPTH = 64
MAX_ARCHIVE_FILE_BYTES = 128 * 1024 * 1024
MAX_ARCHIVE_TOTAL_BYTES = 256 * 1024 * 1024
MAX_WALK_OUTPUT = 16 * 1024 * 1024
MAX_UPLOAD_FILENAME_BYTES = 255
MAX_MUTATION_SELECTION = 100

_TIMEOUT_LIST = 30.0
_TIMEOUT_PREVIEW = 30.0
_TIMEOUT_STAT = 20.0
_TIMEOUT_WALK = 60.0
_TIMEOUT_TRANSFER = 300.0
_TIMEOUT_UPLOAD = 300.0
_TIMEOUT_WRITE = 60.0
_TIMEOUT_ARCHIVE_FILE = 120.0
_TIMEOUT_MUTATION = 30.0
_TIMEOUT_DELETE = 120.0

_FORBIDDEN_ARCHIVE_ROOTS = ("/proc", "/sys", "/dev")


_PATH_GUARD_SCRIPT = r'''
_guard_parent() {
  _g_path=$1
  case "$_g_path" in
    /|''|.|..) return 29 ;;
    /*) ;;
    *) return 32 ;;
  esac
  case "$_g_path" in
    *//*|*/../*|*/..|*/./*|*/. ) return 32 ;;
  esac
  _g_dir=${_g_path%/*}
  [ -n "$_g_dir" ] || _g_dir=/
  _g_rest=${_g_dir#/}
  _g_cur=
  while [ -n "$_g_rest" ]; do
    _g_comp=${_g_rest%%/*}
    if [ "$_g_rest" = "$_g_comp" ]; then _g_rest=; else _g_rest=${_g_rest#*/}; fi
    if [ -z "$_g_comp" ] || [ "$_g_comp" = "." ] || [ "$_g_comp" = ".." ]; then return 32; fi
    if [ -z "$_g_cur" ]; then _g_cur=/$_g_comp; else _g_cur=$_g_cur/$_g_comp; fi
    if [ -L "$_g_cur" ]; then return 19; fi
  done
  return 0
}
'''

_LIST_SCRIPT = _PATH_GUARD_SCRIPT + r'''
d=$1
limit=$2
if [ "$d" != "/" ]; then
  _guard_parent "$d" || exit $?
fi
if [ -L "$d" ]; then exit 19; fi
if [ ! -e "$d" ]; then exit 17; fi
if [ ! -d "$d" ]; then exit 23; fi
if [ ! -r "$d" ] || [ ! -x "$d" ]; then exit 18; fi
base=${d%/}
count=0
for p in "$base"/* "$base"/.[!.]* "$base"/..?*; do
  if [ ! -e "$p" ] && [ ! -L "$p" ]; then continue; fi
  count=$((count + 1))
  if [ "$count" -gt "$limit" ]; then
    printf '!\000'
    exit 0
  fi
  if [ -L "$p" ]; then
    t=symlink
    lt=$(readlink "$p" 2>/dev/null || true)
    if [ -d "$p" ]; then tt=dir; elif [ -f "$p" ]; then tt=file; else tt=other; fi
  elif [ -d "$p" ]; then
    t=dir; tt=dir; lt=
  elif [ -f "$p" ]; then
    t=file; tt=file; lt=
  else
    t=other; tt=other; lt=
  fi
  size=0
  if [ "$t" = file ]; then
    size=$(stat -c %s "$p" 2>/dev/null || true)
    case "$size" in ''|*[!0-9]*) size=$(wc -c < "$p" 2>/dev/null || true);; esac
    case "$size" in ''|*[!0-9]*) size=0;; esac
  fi
  mtime=$(stat -c %Y "$p" 2>/dev/null || true)
  case "$mtime" in ''|*[!0-9]*) mtime=0;; esac
  printf '%s\000%s\000%s\000%s\000%s\000%s\000' "$t" "$tt" "$size" "$mtime" "${p##*/}" "$lt"
done
'''

_STAT_SCRIPT = _PATH_GUARD_SCRIPT + r'''
p=$1
if [ "$p" != "/" ]; then
  _guard_parent "$p" || exit $?
fi
if [ -L "$p" ]; then exit 19; fi
if [ ! -e "$p" ]; then exit 17; fi
if [ -d "$p" ]; then
  t=dir
  if [ ! -r "$p" ] || [ ! -x "$p" ]; then exit 18; fi
  size=0
elif [ -f "$p" ]; then
  t=file
  if [ ! -r "$p" ]; then exit 18; fi
  size=$(stat -c %s "$p" 2>/dev/null || true)
  case "$size" in ''|*[!0-9]*) size=$(wc -c < "$p" 2>/dev/null || true);; esac
  case "$size" in ''|*[!0-9]*) exit 22;; esac
else
  exit 21
fi
mtime=$(stat -c %Y "$p" 2>/dev/null || true)
case "$mtime" in ''|*[!0-9]*) mtime=0;; esac
printf '%s\000%s\000%s\000' "$t" "$size" "$mtime"
'''

_PREVIEW_SCRIPT = _PATH_GUARD_SCRIPT + r'''
p=$1
limit=$2
if [ "$p" != "/" ]; then
  _guard_parent "$p" || exit $?
fi
if [ -L "$p" ]; then exit 19; fi
if [ ! -e "$p" ]; then exit 17; fi
if [ -d "$p" ]; then exit 20; fi
if [ ! -f "$p" ]; then exit 21; fi
if [ ! -r "$p" ]; then exit 18; fi
size=$(stat -c %s "$p" 2>/dev/null || true)
case "$size" in ''|*[!0-9]*) size=$(wc -c < "$p" 2>/dev/null || true);; esac
case "$size" in ''|*[!0-9]*) exit 22;; esac
mtime=$(stat -c %Y "$p" 2>/dev/null || true)
case "$mtime" in ''|*[!0-9]*) mtime=0;; esac
printf 'OK\000%s\000%s\000' "$size" "$mtime"
head -c "$((limit + 1))" "$p" 2>/dev/null || exit 22
'''

_CAT_SCRIPT = _PATH_GUARD_SCRIPT + r'''
p=$1
if [ "$p" != "/" ]; then
  _guard_parent "$p" || exit $?
fi
if [ -L "$p" ]; then exit 19; fi
if [ ! -e "$p" ]; then exit 17; fi
if [ ! -f "$p" ]; then exit 21; fi
if [ ! -r "$p" ]; then exit 18; fi
exec cat "$p"
'''

_WALK_SCRIPT = _PATH_GUARD_SCRIPT + r'''
root=$1
maxdepth=$2
maxentries=$3
if [ "$root" != "/" ]; then
  _guard_parent "$root" || exit $?
fi
count=0
list_dir() {
  local d rel depth base p name r lt mtime size
  d=$1
  rel=$2
  depth=$3
  base=${d%/}
  for p in "$base"/* "$base"/.[!.]* "$base"/..?*; do
    if [ ! -e "$p" ] && [ ! -L "$p" ]; then continue; fi
    count=$((count + 1))
    if [ "$count" -gt "$maxentries" ]; then
      printf '!\000'
      exit 0
    fi
    name=${p##*/}
    if [ -n "$rel" ]; then r="$rel/$name"; else r="$name"; fi
    if [ -L "$p" ]; then
      lt=$(readlink "$p" 2>/dev/null || true)
      printf 'symlink\000%s\000%s\000%s\000%s\000%s\000' "$r" "$p" "0" "0" "$lt"
    elif [ -d "$p" ]; then
      mtime=$(stat -c %Y "$p" 2>/dev/null || true)
      case "$mtime" in ''|*[!0-9]*) mtime=0;; esac
      printf 'dir\000%s\000%s\000%s\000%s\000\000' "$r" "$p" "0" "$mtime"
      if [ "$depth" -ge "$maxdepth" ]; then
        printf 'D\000'
      elif [ ! -r "$p" ] || [ ! -x "$p" ]; then
        printf 'P\000'
      else
        list_dir "$p" "$r" $((depth + 1))
      fi
    elif [ -f "$p" ]; then
      size=$(stat -c %s "$p" 2>/dev/null || true)
      case "$size" in ''|*[!0-9]*) size=$(wc -c < "$p" 2>/dev/null || true);; esac
      case "$size" in ''|*[!0-9]*) size=0;; esac
      mtime=$(stat -c %Y "$p" 2>/dev/null || true)
      case "$mtime" in ''|*[!0-9]*) mtime=0;; esac
      printf 'file\000%s\000%s\000%s\000%s\000\000' "$r" "$p" "$size" "$mtime"
    else
      printf 'other\000%s\000%s\000%s\000%s\000\000' "$r" "$p" "0" "0"
    fi
  done
}
if [ -L "$root" ]; then exit 19; fi
if [ ! -e "$root" ]; then exit 17; fi
if [ ! -d "$root" ]; then exit 23; fi
if [ ! -r "$root" ] || [ ! -x "$root" ]; then exit 18; fi
list_dir "$root" "" 1
exit 0
'''

_WRITE_SCRIPT = _PATH_GUARD_SCRIPT + r'''
p=$1
expected=$2
tmpname=$3
if [ "$p" != "/" ]; then
  _guard_parent "$p" || exit $?
fi
case "$p" in
  */*) d=${p%/*}; [ -n "$d" ] || d=/ ;;
  *) exit 26 ;;
esac
if [ -L "$p" ]; then exit 19; fi
if [ ! -e "$p" ]; then exit 17; fi
if [ -d "$p" ]; then exit 20; fi
if [ ! -f "$p" ]; then exit 21; fi
if [ ! -w "$p" ]; then exit 25; fi
if [ ! -d "$d" ] || [ ! -w "$d" ] || [ ! -x "$d" ]; then exit 25; fi
if [ "$d" = "/" ]; then tmp=/$tmpname; else tmp=$d/$tmpname; fi
if [ -e "$tmp" ] || [ -L "$tmp" ]; then exit 25; fi
mode=$(stat -c %a "$p" 2>/dev/null || true)
owner=$(stat -c '%u:%g' "$p" 2>/dev/null || true)
cleanup() { rm -f "$tmp" 2>/dev/null || true; }
trap cleanup EXIT HUP INT TERM
cat > "$tmp" || exit 25
actual=$(wc -c < "$tmp" 2>/dev/null || true)
case "$actual" in ''|*[!0-9]*) exit 28;; esac
if [ "$actual" != "$expected" ]; then exit 27; fi
if [ -n "$mode" ]; then chmod "$mode" "$tmp" 2>/dev/null || true; fi
if [ -n "$owner" ]; then chown "$owner" "$tmp" 2>/dev/null || true; fi
if [ -L "$p" ]; then exit 19; fi
if [ -d "$p" ]; then exit 20; fi
mv -f "$tmp" "$p" || exit 25
trap - 0 1 2 15 2>/dev/null || true
mtime=$(stat -c %Y "$p" 2>/dev/null || true)
case "$mtime" in ''|*[!0-9]*) mtime=0;; esac
printf 'OK\000%s\000%s\000' "$actual" "$mtime"
'''

_UPLOAD_SCRIPT = _PATH_GUARD_SCRIPT + r'''
d=$1
f=$2
expected=$3
overwrite=$4
tmpname=$5
if [ "$d" != "/" ]; then
  _guard_parent "$d" || exit $?
fi
if [ -L "$d" ]; then exit 19; fi
if [ ! -e "$d" ]; then exit 17; fi
if [ ! -d "$d" ]; then exit 23; fi
if [ ! -w "$d" ] || [ ! -x "$d" ]; then exit 25; fi
case "$f" in ''|.|..|*/*) exit 26;; esac
case "$d" in
  /) target=/$f; tmp=/$tmpname ;;
  *) target=$d/$f; tmp=$d/$tmpname ;;
esac
if [ -L "$target" ]; then exit 19; fi
if [ -d "$target" ]; then exit 20; fi
if [ -e "$target" ] && [ "$overwrite" != "1" ]; then exit 24; fi
if [ -e "$tmp" ] || [ -L "$tmp" ]; then exit 25; fi
cleanup() { rm -f "$tmp" 2>/dev/null || true; }
trap cleanup EXIT HUP INT TERM
cat > "$tmp" || exit 25
actual=$(wc -c < "$tmp" 2>/dev/null || true)
case "$actual" in ''|*[!0-9]*) exit 22;; esac
if [ "$actual" != "$expected" ]; then exit 26; fi
if [ -L "$target" ]; then exit 19; fi
if [ -d "$target" ]; then exit 20; fi
if [ "$overwrite" = "1" ]; then
  mv -f "$tmp" "$target" || exit 25
else
  if [ -e "$target" ]; then exit 24; fi
  ln "$tmp" "$target" 2>/dev/null || exit 24
  rm -f "$tmp"
fi
trap - 0 1 2 15 2>/dev/null || true
printf 'OK\000'
'''


_CREATE_SCRIPT = _PATH_GUARD_SCRIPT + r'''
p=$1
kind=$2
expected=$3
tmpname=$4
_guard_parent "$p" || exit $?
case "$p" in
  /*/*) name=${p##*/}; d=${p%/*}; [ -n "$d" ] || d=/ ;;
  /*) name=${p#/}; d=/ ;;
  *) exit 32 ;;
esac
if [ -z "$name" ] || [ "$name" = "." ] || [ "$name" = ".." ]; then exit 32; fi
if [ -L "$p" ]; then exit 19; fi
if [ -e "$p" ]; then exit 30; fi
if [ ! -e "$d" ] && [ ! -L "$d" ]; then exit 31; fi
if [ -L "$d" ]; then exit 19; fi
if [ ! -d "$d" ]; then exit 32; fi
if [ ! -w "$d" ] || [ ! -x "$d" ]; then exit 34; fi
if [ "$kind" = "dir" ]; then
  if [ "$expected" != "0" ]; then exit 36; fi
  if [ -L "$p" ]; then exit 19; fi
  if [ -e "$p" ]; then exit 30; fi
  mkdir "$p" 2>/dev/null || {
    if [ -L "$p" ]; then exit 19; fi
    if [ -e "$p" ]; then exit 30; fi
    exit 35
  }
  mtime=$(stat -c %Y "$p" 2>/dev/null || true)
  case "$mtime" in ''|*[!0-9]*) mtime=0;; esac
  printf 'OK\000%s\000%s\000' "0" "$mtime"
  exit 0
fi
if [ "$kind" != "file" ]; then exit 36; fi
if [ "$d" = "/" ]; then tmp=/$tmpname; else tmp=$d/$tmpname; fi
if [ -e "$tmp" ] || [ -L "$tmp" ]; then exit 35; fi
cleanup() { rm -f "$tmp" 2>/dev/null || true; }
trap cleanup EXIT HUP INT TERM
case "$expected" in ''|*[!0-9]*) exit 36;; esac
if [ "$expected" -gt 0 ] 2>/dev/null; then
  cat > "$tmp" || exit 35
else
  : > "$tmp" || exit 35
fi
actual=$(wc -c < "$tmp" 2>/dev/null || true)
case "$actual" in ''|*[!0-9]*) exit 35;; esac
if [ "$actual" != "$expected" ]; then exit 35; fi
if [ -L "$p" ]; then exit 19; fi
if [ -e "$p" ]; then exit 30; fi
if ln "$tmp" "$p" 2>/dev/null; then
  rm -f "$tmp" 2>/dev/null || true
else
  if [ -L "$p" ]; then exit 19; fi
  if [ -e "$p" ]; then exit 30; fi
  # Fallback para filesystems sem suporte a hardlinks: mv -n evita sobrescrever.
  if ! mv -n "$tmp" "$p" 2>/dev/null; then
    if [ -L "$p" ]; then exit 19; fi
    if [ -e "$p" ]; then exit 30; fi
    exit 35
  fi
  if [ -e "$tmp" ] || [ ! -e "$p" ]; then exit 35; fi
fi
trap - 0 1 2 15 2>/dev/null || true
mtime=$(stat -c %Y "$p" 2>/dev/null || true)
case "$mtime" in ''|*[!0-9]*) mtime=0;; esac
printf 'OK\000%s\000%s\000' "$actual" "$mtime"
'''

_RENAME_SCRIPT = _PATH_GUARD_SCRIPT + r'''
src=$1
dst=$2
_guard_parent "$src" || exit $?
_guard_parent "$dst" || exit $?
case "$src" in
  /*/*) sname=${src##*/}; sd=${src%/*}; [ -n "$sd" ] || sd=/ ;;
  /*) sname=${src#/}; sd=/ ;;
  *) exit 32 ;;
esac
case "$dst" in
  /*/*) dname=${dst##*/}; dd=${dst%/*}; [ -n "$dd" ] || dd=/ ;;
  /*) dname=${dst#/}; dd=/ ;;
  *) exit 32 ;;
esac
if [ -z "$sname" ] || [ "$sname" = "." ] || [ "$sname" = ".." ]; then exit 32; fi
if [ -z "$dname" ] || [ "$dname" = "." ] || [ "$dname" = ".." ]; then exit 32; fi
if [ -L "$src" ]; then exit 19; fi
if [ ! -e "$src" ]; then exit 31; fi
if [ ! -f "$src" ] && [ ! -d "$src" ]; then exit 21; fi
if [ -L "$dst" ]; then exit 19; fi
if [ -e "$dst" ]; then exit 30; fi
if [ "$src" = "$dst" ]; then exit 30; fi
if [ ! -d "$sd" ]; then exit 32; fi
if [ ! -d "$dd" ]; then
  if [ -L "$dd" ]; then exit 19; fi
  if [ ! -e "$dd" ]; then exit 31; fi
  exit 32
fi
if [ ! -w "$sd" ] || [ ! -x "$sd" ]; then exit 34; fi
if [ ! -w "$dd" ] || [ ! -x "$dd" ]; then exit 34; fi
if [ -L "$src" ]; then exit 19; fi
if [ ! -e "$src" ]; then exit 31; fi
if [ -L "$dst" ]; then exit 19; fi
if [ -e "$dst" ]; then exit 30; fi
if ! mv -n "$src" "$dst" 2>/dev/null; then
  if [ -L "$dst" ]; then exit 19; fi
  if [ -e "$dst" ]; then exit 30; fi
  if [ ! -e "$src" ] && [ ! -L "$src" ]; then exit 31; fi
  exit 35
fi
if [ -e "$src" ] || [ -L "$src" ]; then
  if [ -L "$dst" ]; then exit 19; fi
  if [ -e "$dst" ]; then exit 30; fi
  exit 35
fi
printf 'OK\000'
'''

_MOVE_SCRIPT = _PATH_GUARD_SCRIPT + r'''
dest=$1
shift
if [ "$#" -lt 1 ]; then exit 32; fi
if [ "$dest" != "/" ]; then
  _guard_parent "$dest" || exit $?
  if [ -L "$dest" ]; then exit 19; fi
fi
if [ ! -e "$dest" ]; then exit 31; fi
if [ ! -d "$dest" ]; then exit 32; fi
if [ ! -w "$dest" ] || [ ! -x "$dest" ]; then exit 34; fi
seen="
"
for src in "$@"; do
  _guard_parent "$src" || exit $?
  case "$src" in
    /*/*) sname=${src##*/} ;;
    /*) sname=${src#/} ;;
    *) exit 32 ;;
  esac
  if [ -z "$sname" ] || [ "$sname" = "." ] || [ "$sname" = ".." ]; then exit 32; fi
  if [ -L "$src" ]; then exit 19; fi
  if [ ! -e "$src" ]; then exit 31; fi
  if [ ! -f "$src" ] && [ ! -d "$src" ]; then exit 21; fi
  if [ "$dest" = "$src" ]; then exit 33; fi
  case "$dest" in "$src"/*) exit 33 ;; esac
  if [ "$dest" = "/" ]; then target=/$sname; else target=$dest/$sname; fi
  if [ "$target" = "$src" ]; then exit 30; fi
  case "$seen" in
    *"
$target
"*) exit 30 ;;
  esac
  seen="$seen$target
"
  if [ -L "$target" ]; then exit 19; fi
  if [ -e "$target" ]; then exit 30; fi
done
for src in "$@"; do
  sname=${src##*/}
  if [ "$dest" = "/" ]; then target=/$sname; else target=$dest/$sname; fi
  if [ -L "$src" ]; then exit 19; fi
  if [ ! -e "$src" ]; then exit 31; fi
  if [ -L "$target" ]; then exit 19; fi
  if [ -e "$target" ]; then exit 30; fi
  if ! mv -n "$src" "$target" 2>/dev/null; then
    if [ -L "$target" ]; then exit 19; fi
    if [ -e "$target" ]; then exit 30; fi
    if [ ! -e "$src" ] && [ ! -L "$src" ]; then exit 31; fi
    exit 35
  fi
  if [ -e "$src" ] || [ -L "$src" ]; then
    if [ -L "$target" ]; then exit 19; fi
    if [ -e "$target" ]; then exit 30; fi
    exit 35
  fi
done
printf 'OK\000'
'''

_DELETE_SCRIPT = _PATH_GUARD_SCRIPT + r'''
if [ "$#" -lt 1 ]; then exit 32; fi
for p in "$@"; do
  case "$p" in /|''|.|..) exit 29 ;; esac
  _guard_parent "$p" || exit $?
  case "$p" in
    /*/*) name=${p##*/}; d=${p%/*}; [ -n "$d" ] || d=/ ;;
    /*) name=${p#/}; d=/ ;;
    *) exit 32 ;;
  esac
  if [ -z "$name" ] || [ "$name" = "." ] || [ "$name" = ".." ]; then exit 32; fi
  if [ -L "$p" ]; then exit 19; fi
  if [ ! -e "$p" ]; then exit 31; fi
  if [ ! -f "$p" ] && [ ! -d "$p" ]; then exit 21; fi
  if [ ! -w "$d" ] || [ ! -x "$d" ]; then exit 34; fi
done
for p in "$@"; do
  if [ -L "$p" ]; then exit 19; fi
  if [ ! -e "$p" ]; then exit 31; fi
  rm -rf "$p" 2>/dev/null || exit 35
  if [ -e "$p" ] || [ -L "$p" ]; then exit 35; fi
done
printf 'OK\000'
'''


def validate_container_name(name: str) -> str:
    try:
        return _ensure_name(name, "Nome do container")
    except DockerError as exc:
        raise DockerError("Nome de container inválido.", status_code=400) from exc


def normalize_container_path(
    value: str, *, allow_root: bool = True, label: str = "Caminho"
) -> str:
    if not isinstance(value, str):
        raise DockerError(f"{label} inválido.", status_code=400)
    if not value or len(value) > MAX_PATH_LENGTH:
        raise DockerError(f"{label} inválido.", status_code=400)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise DockerError(f"{label} contém caracteres inválidos.", status_code=400)
    if not value.startswith("/"):
        raise DockerError(
            f"{label} deve ser um caminho absoluto iniciando com '/'.",
            status_code=400,
        )
    parts: list[str] = []
    for part in value.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                raise DockerError(
                    f"{label} não pode sair da raiz do container.",
                    status_code=400,
                )
            parts.pop()
        else:
            parts.append(part)
    normalized = "/" + "/".join(parts)
    if normalized == "/" and not allow_root:
        raise DockerError(f"{label} não pode ser a raiz '/'.", status_code=400)
    return normalized


def validate_filename(filename: str) -> str:
    if not isinstance(filename, str) or not filename:
        raise DockerError("Nome de arquivo inválido.", status_code=400)
    if len(filename.encode("utf-8")) > MAX_UPLOAD_FILENAME_BYTES:
        raise DockerError(
            f"Nome de arquivo muito longo (limite de {MAX_UPLOAD_FILENAME_BYTES} bytes).",
            status_code=400,
        )
    if "/" in filename or "\\" in filename:
        raise DockerError(
            "Nome de arquivo inválido (não pode conter barras).", status_code=400
        )
    if filename in (".", "..") or not filename.strip():
        raise DockerError("Nome de arquivo inválido.", status_code=400)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in filename):
        raise DockerError(
            "Nome de arquivo contém caracteres inválidos.", status_code=400
        )
    return filename


def ensure_archive_path_allowed(path: str) -> None:
    if path == "/":
        raise DockerError(
            "Não é permitido baixar a raiz '/' do container como archive.",
            status_code=400,
            hint="Selecione uma pasta ou arquivo específico.",
        )
    for root in _FORBIDDEN_ARCHIVE_ROOTS:
        if path == root or path.startswith(root + "/"):
            raise DockerError(
                f"Não é permitido baixar '{root}' como archive.",
                status_code=400,
                hint="Escolha uma pasta ou arquivo do sistema de arquivos do container.",
            )


def basename(path: str) -> str:
    if path == "/":
        return "/"
    return path.rstrip("/").rsplit("/", 1)[-1]


def join_container_path(dir_path: str, name: str) -> str:
    if dir_path == "/":
        return f"/{name}"
    return f"{dir_path.rstrip('/')}/{name}"


def parent_container_path(path: str) -> str | None:
    if path == "/":
        return None
    parent = path.rsplit("/", 1)[0]
    return parent or "/"


def _normalize_mutation_path(
    value: str, *, allow_root: bool = False, label: str = "Caminho"
) -> str:
    if isinstance(value, str):
        if ".." in value.split("/"):
            raise DockerError(
                f"{label} não pode conter segmentos '..'.", status_code=400
            )
    return normalize_container_path(value, allow_root=allow_root, label=label)


def _prune_nested_paths(paths: list[str]) -> list[str]:
    return [
        path
        for path in paths
        if not any(
            other != path
            and (path == other or path.startswith(other.rstrip("/") + "/"))
            for other in paths
        )
    ]


@dataclass
class ExecResult:
    returncode: int
    stdout: bytes = b""
    stderr: bytes = b""
    truncated: bool = False


def _exec_argv(
    name: str,
    script: str,
    args: list[str],
    *,
    interactive: bool = False,
) -> list[str]:
    argv = [config.DOCKER_BIN, "exec"]
    if interactive:
        argv.append("-i")
    argv += [name, "sh", "-c", script, "sh", *args]
    return argv


def _spawn_process(
    argv: list[str], *, stdin: int | Any = subprocess.DEVNULL
) -> subprocess.Popen[bytes]:
    kwargs: dict[str, Any] = {}
    if plat.is_windows():
        kwargs["creationflags"] = plat.creation_flags_no_window()
    else:
        kwargs["start_new_session"] = True
    try:
        return subprocess.Popen(
            argv,
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=config.sanitized_env(),
            **kwargs,
        )
    except FileNotFoundError as exc:
        raise DockerError(
            "Docker CLI não encontrado.",
            status_code=503,
            hint=plat.docker_not_found_hint(),
        ) from exc
    except PermissionError as exc:
        raise DockerError(
            "Sem permissão para executar o Docker CLI.", status_code=403
        ) from exc
    except ValueError as exc:
        raise DockerError(
            "Argumentos inválidos para o Docker.", status_code=400
        ) from exc
    except OSError as exc:
        logger.warning("Falha ao iniciar Docker CLI para arquivos: %s", exc)
        raise DockerError(
            "Não foi possível executar o Docker CLI.",
            status_code=503,
            hint=(
                "Verifique a instalação do Docker Desktop e a variável DOCKER_BIN."
                if plat.is_windows()
                else "Verifique a instalação do Docker e a variável DOCKER_BIN."
            ),
        ) from exc


def _spawn_exec(
    name: str,
    script: str,
    args: list[str],
    *,
    interactive: bool = False,
    stdin: int | Any = subprocess.DEVNULL,
) -> subprocess.Popen[bytes]:
    return _spawn_process(
        _exec_argv(name, script, args, interactive=interactive), stdin=stdin
    )


def _kill_process(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        try:
            proc.wait(timeout=1)
        except Exception:
            pass
        return
    if plat.is_windows():
        try:
            plat.kill_process_tree(proc.pid)
        except Exception:
            pass
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass


class _ProcessStream:

    _EOF = object()

    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        self.proc = proc
        self._queue: queue.Queue[Any] = queue.Queue(maxsize=8)
        self._stderr = bytearray()
        self._stderr_lock = threading.Lock()
        self._stop = threading.Event()
        self._closed = False
        self.returncode: int | None = None
        self._out_thread = threading.Thread(
            target=self._pump_stdout, daemon=True, name="dockpilot-files-out"
        )
        self._err_thread = threading.Thread(
            target=self._pump_stderr, daemon=True, name="dockpilot-files-err"
        )
        self._out_thread.start()
        self._err_thread.start()

    def _pump_stdout(self) -> None:
        try:
            stream = self.proc.stdout
            while not self._stop.is_set() and stream is not None:
                chunk = stream.read(65536)
                if not chunk:
                    break
                while not self._stop.is_set():
                    try:
                        self._queue.put(chunk, timeout=0.2)
                        break
                    except queue.Full:
                        continue
        except (OSError, ValueError):
            pass
        finally:
            try:
                self._queue.put(self._EOF, timeout=1)
            except queue.Full:
                pass

    def _pump_stderr(self) -> None:
        try:
            stream = self.proc.stderr
            while stream is not None:
                chunk = stream.read(8192)
                if not chunk:
                    break
                with self._stderr_lock:
                    room = 16384 - len(self._stderr)
                    if room > 0:
                        self._stderr.extend(chunk[:room])
        except (OSError, ValueError):
            pass

    def stderr_bytes(self) -> bytes:
        with self._stderr_lock:
            return bytes(self._stderr)

    def stderr_text(self) -> str:
        return self.stderr_bytes().decode("utf-8", errors="replace").strip()

    def terminate(self) -> None:
        self._stop.set()
        _kill_process(self.proc)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        stdin = self.proc.stdin
        if stdin is not None:
            try:
                stdin.close()
            except Exception:
                pass
        if self.proc.poll() is None:
            _kill_process(self.proc)
        else:
            try:
                self.proc.wait(timeout=1)
            except Exception:
                pass
        for stream in (self.proc.stdout, self.proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
        self._out_thread.join(timeout=1)
        self._err_thread.join(timeout=1)

    def _timeout_error(self) -> DockerError:
        return DockerError(
            "Tempo limite excedido ao acessar arquivos do container.",
            status_code=504,
            hint="Tente novamente ou use o terminal para arquivos muito grandes.",
        )

    def iter_chunks(self, timeout: float = _TIMEOUT_TRANSFER) -> Iterator[bytes]:
        deadline = time.monotonic() + max(0.1, float(timeout))
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.terminate()
                    raise self._timeout_error()
                try:
                    item = self._queue.get(timeout=min(0.2, remaining))
                except queue.Empty:
                    continue
                if item is self._EOF:
                    break
                yield item
            remaining = deadline - time.monotonic()
            try:
                self.returncode = self.proc.wait(timeout=max(0.05, remaining))
            except subprocess.TimeoutExpired as exc:
                self.terminate()
                raise self._timeout_error() from exc
        finally:
            self.close()

    def read_bounded(
        self, timeout: float, max_bytes: int
    ) -> ExecResult:
        deadline = time.monotonic() + max(0.1, float(timeout))
        buf = bytearray()
        truncated = False
        rc = 0
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.terminate()
                    raise self._timeout_error()
                try:
                    item = self._queue.get(timeout=min(0.2, remaining))
                except queue.Empty:
                    continue
                if item is self._EOF:
                    break
                room = max(0, max_bytes - len(buf))
                if room > 0:
                    buf.extend(item[:room])
                if len(item) > room:
                    truncated = True
                    break
            if truncated:
                self.terminate()
                rc = self.proc.returncode if self.proc.returncode is not None else -1
            else:
                remaining = deadline - time.monotonic()
                try:
                    rc = self.proc.wait(timeout=max(0.05, remaining))
                except subprocess.TimeoutExpired as exc:
                    self.terminate()
                    raise self._timeout_error() from exc
        finally:
            self.close()
        return ExecResult(rc, bytes(buf), self.stderr_bytes(), truncated)

    def finish(self, timeout: float = _TIMEOUT_UPLOAD, max_bytes: int = 4096) -> ExecResult:
        return self.read_bounded(timeout, max_bytes)


def _run_exec(
    name: str,
    script: str,
    args: list[str],
    *,
    timeout: float = _TIMEOUT_STAT,
    max_output: int = 1 * 1024 * 1024,
    interactive: bool = False,
) -> ExecResult:
    proc = _spawn_exec(name, script, args, interactive=interactive)
    stream = _ProcessStream(proc)
    return stream.read_bounded(timeout, max_output)


def _raise_exec_error(result: ExecResult) -> None:
    code = int(result.returncode or 0)
    stderr = result.stderr.decode("utf-8", errors="replace")
    low = stderr.lower()
    details = stderr.strip()[:2000]
    if "no such container" in low or "no such object" in low:
        raise DockerError("Container não encontrado.", status_code=404)
    if "is paused" in low:
        raise DockerError(
            "O container está pausado. Retome o container para acessar os arquivos.",
            status_code=409,
            hint="Use a ação Retomar e tente novamente.",
        )
    if "is not running" in low:
        raise DockerError(
            "O container não está em execução.",
            status_code=409,
            hint="Inicie o container para acessar os arquivos.",
        )
    if "cannot connect to the docker daemon" in low or "failed to connect to the docker daemon" in low:
        raise DockerError(
            "Não foi possível conectar ao Docker.",
            status_code=503,
            hint=plat.docker_daemon_hint(),
            details=details,
        )
    if "permission denied while trying to connect" in low:
        raise DockerError(
            "Sem permissão para acessar o Docker.",
            status_code=403,
            hint=plat.docker_permission_hint(),
            details=details,
        )
    if code in (126, 127) or "executable file not found" in low:
        raise DockerError(
            "Não foi possível executar comandos dentro do container.",
            status_code=502,
            hint="O container pode não ter um shell POSIX (/bin/sh) disponível.",
            details=details,
        )
    messages: dict[int, tuple[str, int, str]] = {
        17: ("Caminho não encontrado no container.", 404, ""),
        18: (
            "Sem permissão para acessar o caminho no container.",
            403,
            "Verifique as permissões do arquivo ou pasta dentro do container.",
        ),
        19: (
            "O caminho informado é um link simbólico e não pode ser acessado diretamente.",
            400,
            "Navegue até o destino do link ou use o terminal do container.",
        ),
        20: ("O caminho informado é um diretório.", 400, ""),
        21: (
            "O caminho informado não é um arquivo ou diretório regular.",
            400,
            "",
        ),
        22: ("Não foi possível ler o arquivo no container.", 502, ""),
        23: ("O caminho informado não é um diretório.", 400, ""),
        24: (
            "Já existe um arquivo com esse nome no destino.",
            409,
            "Confirme a substituição para sobrescrever o arquivo existente.",
        ),
        25: (
            "Não foi possível gravar o arquivo no container.",
            403,
            "Verifique as permissões da pasta de destino.",
        ),
        26: (
            "O upload foi interrompido ou ficou incompleto.",
            400,
            "Tente enviar o arquivo novamente.",
        ),
        27: (
            "O conteúdo enviado ficou incompleto. Tente novamente.",
            400,
            "",
        ),
        28: (
            "Não foi possível salvar o arquivo no container.",
            502,
            "Verifique as permissões e o espaço disponível no container.",
        ),
        29: (
            "A raiz do container não pode ser usada nesta operação.",
            400,
            "Selecione um arquivo ou diretório específico.",
        ),
        30: (
            "Já existe um item com esse nome no destino.",
            409,
            "Escolha outro nome ou remova o item existente.",
        ),
        31: (
            "O caminho informado não existe no container.",
            404,
            "",
        ),
        32: (
            "Destino ou entrada inválida para a operação.",
            400,
            "Verifique o caminho e o tipo do item.",
        ),
        33: (
            "Não é possível mover um item para dentro dele mesmo.",
            400,
            "",
        ),
        34: (
            "Sem permissão para realizar a operação no container.",
            403,
            "Verifique as permissões da pasta de origem ou destino.",
        ),
        35: (
            "Não foi possível concluir a operação no sistema de arquivos do container.",
            500,
            "Verifique permissões, espaço disponível e tente novamente.",
        ),
        36: (
            "Tipo de entrada ou conteúdo inválido para a operação.",
            400,
            "",
        ),
    }
    if code in messages:
        message, status, hint = messages[code]
        raise DockerError(message, status_code=status, hint=hint, details=details)
    raise DockerError(
        "Não foi possível acessar os arquivos do container.",
        status_code=502,
        hint="Verifique se o container está saudável e tente novamente.",
        details=details,
    )


def _exec_checked(
    name: str,
    script: str,
    args: list[str],
    *,
    timeout: float = _TIMEOUT_STAT,
    max_output: int = 1 * 1024 * 1024,
    interactive: bool = False,
) -> ExecResult:
    result = _run_exec(
        name,
        script,
        args,
        timeout=timeout,
        max_output=max_output,
        interactive=interactive,
    )
    if result.returncode != 0 and not result.truncated:
        _raise_exec_error(result)
    return result


def require_running_container(name: str) -> dict[str, Any]:
    name = validate_container_name(name)
    info = docker.inspect_container(name)
    if not isinstance(info, dict):
        raise DockerError(
            "Resposta inválida do Docker ao inspecionar o container.",
            status_code=502,
        )
    state = info.get("State") or {}
    status = str(state.get("Status") or "").strip().lower()
    if bool(state.get("Paused")) or status == "paused":
        raise DockerError(
            "O container está pausado. Retome o container para acessar os arquivos.",
            status_code=409,
            hint="Use a ação Retomar e tente novamente.",
        )
    if state.get("Running") is not True or (status and status != "running"):
        raise DockerError(
            "O container não está em execução.",
            status_code=409,
            hint="Inicie o container para acessar os arquivos.",
        )
    return info


def workdir_from_inspect(info: dict[str, Any]) -> str:
    raw = (info.get("Config") or {}).get("WorkingDir") or "/"
    try:
        return normalize_container_path(str(raw), allow_root=True)
    except DockerError:
        return "/"


def _decode_text(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def _parse_nonneg_int(data: bytes | str) -> int:
    text = data.decode("ascii", "ignore") if isinstance(data, bytes) else str(data)
    text = text.strip()
    if not text.isdigit():
        return -1
    try:
        return int(text)
    except ValueError:
        return -1


def is_binary(data: bytes) -> bool:
    if not data:
        return False
    if b"\x00" in data:
        return True
    sample = data[:8192]
    controls = sum(
        1
        for b in sample
        if (b < 32 and b not in (8, 9, 10, 12, 13)) or b == 127
    )
    if controls / len(sample) > 0.10:
        return True
    try:
        sample.decode("utf-8")
    except UnicodeDecodeError:
        decoded = sample.decode("utf-8", errors="replace")
        if decoded.count("\ufffd") / max(1, len(decoded)) > 0.10:
            return True
    return False


def _parse_list_output(data: bytes) -> tuple[list[dict[str, Any]], bool]:
    fields = data.split(b"\0")
    if fields and fields[-1] == b"":
        fields.pop()
    entries: list[dict[str, Any]] = []
    truncated = False
    i = 0
    while i < len(fields):
        if fields[i] == b"!":
            truncated = True
            break
        if i + 5 >= len(fields):
            truncated = True
            break
        type_raw = _decode_text(fields[i])
        target_raw = _decode_text(fields[i + 1])
        size = _parse_nonneg_int(fields[i + 2])
        mtime = _parse_nonneg_int(fields[i + 3])
        name = _decode_text(fields[i + 4])
        link_target = _decode_text(fields[i + 5])
        i += 6
        kind = type_raw if type_raw in ("file", "dir", "symlink", "other") else "other"
        target_kind = target_raw if target_raw in ("file", "dir", "other") else kind
        if not name or name in (".", "..") or "/" in name or "\x00" in name:
            continue
        if size < 0:
            size = 0
        if mtime < 0:
            mtime = 0
        entries.append(
            {
                "name": name,
                "type": kind,
                "target_type": target_kind,
                "size": size,
                "mtime": mtime,
                "link_target": link_target if kind == "symlink" else "",
            }
        )
    return entries, truncated


def list_directory(name: str, path: str = "/") -> dict[str, Any]:
    name = validate_container_name(name)
    info = require_running_container(name)
    normalized = normalize_container_path(path, allow_root=True)
    result = _exec_checked(
        name,
        _LIST_SCRIPT,
        [normalized, str(MAX_LIST_ENTRIES)],
        timeout=_TIMEOUT_LIST,
        max_output=MAX_LIST_OUTPUT,
    )
    entries, truncated = _parse_list_output(result.stdout)
    if result.truncated:
        truncated = True
    for entry in entries:
        entry["path"] = join_container_path(normalized, entry["name"])
    entries.sort(
        key=lambda item: (
            0 if item["type"] == "dir" else 1,
            item["name"].casefold(),
            item["name"],
        )
    )
    return {
        "container": name,
        "path": normalized,
        "parent": parent_container_path(normalized),
        "workdir": workdir_from_inspect(info),
        "entries": entries,
        "truncated": truncated,
        "limit": MAX_LIST_ENTRIES,
        "count": len(entries),
    }


def _stat_path(name: str, path: str) -> dict[str, Any]:
    result = _exec_checked(
        name, _STAT_SCRIPT, [path], timeout=_TIMEOUT_STAT, max_output=16384
    )
    fields = result.stdout.split(b"\0")
    if len(fields) < 3 or fields[0] not in (b"dir", b"file"):
        raise DockerError(
            "Resposta inválida ao inspecionar o caminho no container.",
            status_code=502,
        )
    size = _parse_nonneg_int(fields[1])
    mtime = _parse_nonneg_int(fields[2])
    if size < 0:
        size = 0
    if mtime < 0:
        mtime = 0
    return {
        "path": path,
        "type": fields[0].decode("ascii"),
        "size": size,
        "mtime": mtime,
    }


def preview_file(name: str, path: str) -> dict[str, Any]:
    name = validate_container_name(name)
    require_running_container(name)
    normalized = normalize_container_path(path, allow_root=False)
    result = _exec_checked(
        name,
        _PREVIEW_SCRIPT,
        [normalized, str(MAX_PREVIEW_BYTES)],
        timeout=_TIMEOUT_PREVIEW,
        max_output=MAX_PREVIEW_BYTES + 4096,
    )
    data = result.stdout
    first = data.find(b"\0")
    second = data.find(b"\0", first + 1) if first >= 0 else -1
    third = data.find(b"\0", second + 1) if second >= 0 else -1
    if first < 0 or second < 0 or third < 0 or data[:first] != b"OK":
        raise DockerError(
            "Resposta inválida ao pré-visualizar o arquivo.", status_code=502
        )
    size = _parse_nonneg_int(data[first + 1 : second])
    mtime = _parse_nonneg_int(data[second + 1 : third])
    if size < 0:
        raise DockerError(
            "Resposta inválida ao pré-visualizar o arquivo.", status_code=502
        )
    if mtime < 0:
        mtime = 0
    body = data[third + 1 :]
    truncated = len(body) > MAX_PREVIEW_BYTES or result.truncated
    chunk = body[:MAX_PREVIEW_BYTES]
    binary = is_binary(chunk)
    message = ""
    utf8_valid = True
    if binary:
        content = ""
        message = "O arquivo parece ser binário e não pode ser exibido como texto."
    else:
        try:
            content = chunk.decode("utf-8")
        except UnicodeDecodeError:
            utf8_valid = False
            content = chunk.decode("utf-8", errors="replace")
        if truncated:
            message = (
                f"Pré-visualização limitada aos primeiros {_limit_label(MAX_PREVIEW_BYTES)} "
                "do arquivo."
            )
        elif not utf8_valid:
            message = (
                "O arquivo contém bytes inválidos em UTF-8; a edição está desabilitada."
            )
    editable = (
        not binary
        and not truncated
        and utf8_valid
        and "\x00" not in content
        and size <= MAX_WRITE_BYTES
        and len(chunk) == size
    )
    return {
        "container": name,
        "path": normalized,
        "name": basename(normalized),
        "size": size,
        "mtime": mtime,
        "truncated": truncated,
        "binary": binary,
        "editable": editable,
        "content": content,
        "limit": MAX_PREVIEW_BYTES,
        "message": message,
    }


def write_text_file(name: str, path: str, content: str) -> dict[str, Any]:
    name = validate_container_name(name)
    require_running_container(name)
    normalized = normalize_container_path(path, allow_root=False)
    if not isinstance(content, str):
        raise DockerError("Conteúdo inválido.", status_code=400)
    if "\x00" in content:
        raise DockerError(
            "O conteúdo contém caracteres inválidos (byte nulo).",
            status_code=400,
        )
    try:
        data = content.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise DockerError("O conteúdo enviado não é um texto UTF-8 válido.", status_code=400) from exc
    if len(data) > MAX_WRITE_BYTES:
        raise DockerError(
            f"Arquivo grande demais para edição (limite de {_limit_label(MAX_WRITE_BYTES)}).",
            status_code=413,
            hint="Edite arquivos maiores usando o terminal do container.",
        )
    tmp_name = f".dockpilot-edit-{secrets.token_hex(12)}.tmp"
    proc = _spawn_exec(
        name,
        _WRITE_SCRIPT,
        [normalized, str(len(data)), tmp_name],
        interactive=True,
        stdin=subprocess.PIPE,
    )
    stream = _ProcessStream(proc)
    try:
        stdin = proc.stdin
        if stdin is None:
            raise DockerError(
                "Não foi possível gravar o arquivo no container.",
                status_code=502,
            )
        try:
            stdin.write(data)
            stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            pass
        try:
            stdin.close()
        except Exception:
            pass
        result = stream.finish(_TIMEOUT_WRITE, 4096)
    finally:
        stream.close()
    if result.returncode != 0:
        _raise_exec_error(result)
    if not result.stdout.startswith(b"OK\0"):
        raise DockerError(
            "Resposta inválida ao salvar o arquivo no container.",
            status_code=502,
        )
    fields = result.stdout.split(b"\0")
    size = _parse_nonneg_int(fields[1]) if len(fields) > 1 else -1
    mtime = _parse_nonneg_int(fields[2]) if len(fields) > 2 else -1
    if size < 0:
        size = len(data)
    if mtime < 0:
        mtime = 0
    filename = basename(normalized)
    return {
        "ok": True,
        "container": name,
        "path": normalized,
        "name": filename,
        "size": size,
        "mtime": mtime,
        "message": f"Arquivo '{filename}' salvo com sucesso.",
    }


def _limit_label(value: int) -> str:
    for unit, size in (("GB", 1024**3), ("MB", 1024**2), ("KB", 1024)):
        if value >= size and value % size == 0:
            return f"{value // size} {unit}"
    return f"{value} bytes"


def create_entry(
    name: str,
    path: str,
    entry_type: str = "file",
    content: str = "",
) -> dict[str, Any]:
    name = validate_container_name(name)
    require_running_container(name)
    if entry_type not in ("file", "dir"):
        raise DockerError(
            "Tipo de entrada inválido. Use 'file' ou 'dir'.", status_code=400
        )
    if not isinstance(content, str):
        raise DockerError("Conteúdo inválido.", status_code=400)
    normalized = _normalize_mutation_path(path, allow_root=False, label="Caminho")
    entry_name = validate_filename(basename(normalized))
    parent = parent_container_path(normalized)
    if parent is None:
        raise DockerError(
            "Não é possível criar a raiz '/' do container.",
            status_code=400,
            hint="Informe um nome de arquivo ou diretório dentro da raiz.",
        )
    if entry_type == "dir":
        if content:
            raise DockerError(
                "Um diretório não pode ser criado com conteúdo.",
                status_code=400,
            )
        result = _exec_checked(
            name,
            _CREATE_SCRIPT,
            [normalized, "dir", "0", ""],
            timeout=_TIMEOUT_MUTATION,
            max_output=4096,
        )
        if not result.stdout.startswith(b"OK\0"):
            raise DockerError(
                "Resposta inválida ao criar o diretório no container.",
                status_code=502,
            )
        fields = result.stdout.split(b"\0")
        mtime = _parse_nonneg_int(fields[2]) if len(fields) > 2 else -1
        return {
            "ok": True,
            "container": name,
            "path": normalized,
            "parent": parent,
            "name": entry_name,
            "type": "dir",
            "size": 0,
            "mtime": max(0, mtime),
            "message": f"Diretório '{entry_name}' criado com sucesso.",
        }
    if "\x00" in content:
        raise DockerError(
            "O conteúdo contém caracteres inválidos (byte nulo).",
            status_code=400,
        )
    try:
        data = content.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise DockerError(
            "O conteúdo enviado não é um texto UTF-8 válido.", status_code=400
        ) from exc
    if len(data) > MAX_WRITE_BYTES:
        raise DockerError(
            f"Arquivo grande demais para criação (limite de {_limit_label(MAX_WRITE_BYTES)}).",
            status_code=413,
            hint="Crie o arquivo vazio e edite-o ou use o terminal do container.",
        )
    tmp_name = f".dockpilot-create-{secrets.token_hex(12)}.tmp"
    proc = _spawn_exec(
        name,
        _CREATE_SCRIPT,
        [normalized, "file", str(len(data)), tmp_name],
        interactive=True,
        stdin=subprocess.PIPE,
    )
    stream = _ProcessStream(proc)
    try:
        stdin = proc.stdin
        if stdin is None:
            raise DockerError(
                "Não foi possível criar o arquivo no container.",
                status_code=502,
            )
        try:
            if data:
                stdin.write(data)
                stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            pass
        try:
            stdin.close()
        except Exception:
            pass
        result = stream.finish(_TIMEOUT_MUTATION, 4096)
    finally:
        stream.close()
    if result.returncode != 0:
        _raise_exec_error(result)
    if not result.stdout.startswith(b"OK\0"):
        raise DockerError(
            "Resposta inválida ao criar o arquivo no container.",
            status_code=502,
        )
    fields = result.stdout.split(b"\0")
    size = _parse_nonneg_int(fields[1]) if len(fields) > 1 else -1
    mtime = _parse_nonneg_int(fields[2]) if len(fields) > 2 else -1
    if size < 0:
        size = len(data)
    if mtime < 0:
        mtime = 0
    return {
        "ok": True,
        "container": name,
        "path": normalized,
        "parent": parent,
        "name": entry_name,
        "type": "file",
        "size": size,
        "mtime": mtime,
        "message": f"Arquivo '{entry_name}' criado com sucesso.",
    }


def rename_entry(name: str, path: str, new_name: str) -> dict[str, Any]:
    name = validate_container_name(name)
    require_running_container(name)
    source = _normalize_mutation_path(path, allow_root=False, label="Caminho")
    if not isinstance(new_name, str):
        raise DockerError("Nome de arquivo inválido.", status_code=400)
    new_name = validate_filename(new_name)
    parent = parent_container_path(source)
    if parent is None:
        raise DockerError(
            "A raiz '/' do container não pode ser renomeada.", status_code=400
        )
    destination = join_container_path(parent, new_name)
    if destination == source:
        raise DockerError(
            "O novo nome deve ser diferente do nome atual.", status_code=400
        )
    result = _exec_checked(
        name,
        _RENAME_SCRIPT,
        [source, destination],
        timeout=_TIMEOUT_MUTATION,
        max_output=4096,
    )
    if not result.stdout.startswith(b"OK\0"):
        raise DockerError(
            "Resposta inválida ao renomear o item no container.",
            status_code=502,
        )
    stat_info = _stat_path(name, destination)
    return {
        "ok": True,
        "container": name,
        "path": destination,
        "old_path": source,
        "new_path": destination,
        "name": new_name,
        "type": stat_info["type"],
        "size": stat_info["size"],
        "mtime": stat_info["mtime"],
        "message": f"'{basename(source)}' renomeado para '{new_name}' com sucesso.",
    }


def move_entries(
    name: str,
    source_paths: list[str],
    destination: str,
) -> dict[str, Any]:
    name = validate_container_name(name)
    require_running_container(name)
    if not isinstance(source_paths, list) or not source_paths:
        raise DockerError(
            "Selecione ao menos um item para mover.", status_code=400
        )
    if len(source_paths) > MAX_MUTATION_SELECTION:
        raise DockerError(
            f"Selecione no máximo {MAX_MUTATION_SELECTION} itens por operação.",
            status_code=400,
        )
    dest = _normalize_mutation_path(
        destination, allow_root=True, label="Destino"
    )
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in source_paths:
        source = _normalize_mutation_path(
            raw, allow_root=False, label="Caminho de origem"
        )
        validate_filename(basename(source))
        if source not in seen:
            seen.add(source)
            normalized.append(source)
    normalized = _prune_nested_paths(normalized)
    for source in normalized:
        if dest == source or dest.startswith(source.rstrip("/") + "/"):
            raise DockerError(
                "Não é possível mover um item para dentro dele mesmo.",
                status_code=400,
            )
    result = _exec_checked(
        name,
        _MOVE_SCRIPT,
        [dest, *normalized],
        timeout=_TIMEOUT_MUTATION,
        max_output=4096,
    )
    if not result.stdout.startswith(b"OK\0"):
        raise DockerError(
            "Resposta inválida ao mover itens no container.",
            status_code=502,
        )
    moved = [
        {
            "from": source,
            "to": join_container_path(dest, basename(source)),
            "name": basename(source),
        }
        for source in normalized
    ]
    if len(moved) == 1:
        message = (
            f"Item '{moved[0]['name']}' movido para '{dest}' com sucesso."
        )
    else:
        message = f"{len(moved)} itens movidos para '{dest}' com sucesso."
    return {
        "ok": True,
        "container": name,
        "destination": dest,
        "sources": normalized,
        "moved": moved,
        "count": len(moved),
        "message": message,
    }


def delete_entry(
    name: str, paths: str | list[str]
) -> dict[str, Any]:
    name = validate_container_name(name)
    require_running_container(name)
    if isinstance(paths, str):
        raw_paths = [paths]
    elif isinstance(paths, list):
        raw_paths = paths
    else:
        raise DockerError("Lista de caminhos inválida.", status_code=400)
    if not raw_paths:
        raise DockerError(
            "Selecione ao menos um item para excluir.", status_code=400
        )
    if len(raw_paths) > MAX_MUTATION_SELECTION:
        raise DockerError(
            f"Selecione no máximo {MAX_MUTATION_SELECTION} itens por operação.",
            status_code=400,
        )
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in raw_paths:
        normalized_path = _normalize_mutation_path(
            raw, allow_root=False, label="Caminho"
        )
        if normalized_path == "/":
            raise DockerError(
                "A raiz '/' do container não pode ser excluída.",
                status_code=400,
                hint="Selecione um arquivo ou diretório específico.",
            )
        if normalized_path not in seen:
            seen.add(normalized_path)
            normalized.append(normalized_path)
    pruned = _prune_nested_paths(normalized)
    result = _exec_checked(
        name,
        _DELETE_SCRIPT,
        pruned,
        timeout=_TIMEOUT_DELETE,
        max_output=4096,
    )
    if not result.stdout.startswith(b"OK\0"):
        raise DockerError(
            "Resposta inválida ao excluir itens no container.",
            status_code=502,
        )
    if len(pruned) == 1:
        message = f"'{basename(pruned[0])}' excluído com sucesso."
    else:
        message = f"{len(pruned)} itens excluídos com sucesso."
    return {
        "ok": True,
        "container": name,
        "paths": pruned,
        "deleted": pruned,
        "count": len(pruned),
        "message": message,
    }


def _real_file_stat(name: str, path: str) -> dict[str, Any]:
    stat = _stat_path(name, path)
    if stat["type"] == "dir":
        raise DockerError("O caminho informado é um diretório.", status_code=400)
    return stat


def download_info(name: str, path: str) -> dict[str, Any]:
    name = validate_container_name(name)
    require_running_container(name)
    normalized = normalize_container_path(path, allow_root=False)
    stat = _real_file_stat(name, normalized)
    if stat["size"] > MAX_DOWNLOAD_BYTES:
        raise DockerError(
            f"Arquivo grande demais para download (limite de {_limit_label(MAX_DOWNLOAD_BYTES)}).",
            status_code=413,
            hint="Use o terminal do container ou selecione um arquivo menor.",
        )
    return {
        "container": name,
        "path": normalized,
        "filename": basename(normalized),
        "size": stat["size"],
        "mtime": stat["mtime"],
    }


def open_download_stream(name: str, path: str) -> _ProcessStream:
    proc = _spawn_exec(name, _CAT_SCRIPT, [path])
    return _ProcessStream(proc)


def iter_download_chunks(
    stream: _ProcessStream,
    *,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    name: str = "",
) -> Iterator[bytes]:
    total = 0
    inner = stream.iter_chunks(timeout=_TIMEOUT_TRANSFER)
    try:
        for chunk in inner:
            remaining = max_bytes - total
            if remaining <= 0:
                break
            if len(chunk) > remaining:
                chunk = chunk[:remaining]
            if chunk:
                total += len(chunk)
                yield chunk
            if total >= max_bytes:
                break
        if stream.returncode not in (0, None):
            logger.warning(
                "Download de arquivo terminou com código %s no container '%s'.",
                stream.returncode,
                name or "?",
            )
    finally:
        try:
            inner.close()
        except Exception:
            pass
        stream.close()


class UploadSession:
    def __init__(
        self,
        stream: _ProcessStream,
        *,
        name: str,
        dir_path: str,
        filename: str,
        dest_path: str,
        size: int,
        overwritten: bool,
    ) -> None:
        self.stream = stream
        self.proc = stream.proc
        self.name = name
        self.dir_path = dir_path
        self.filename = filename
        self.dest_path = dest_path
        self.size = size
        self.overwritten = overwritten

    def write(self, chunk: bytes) -> None:
        if not chunk:
            return
        stdin = self.proc.stdin
        if stdin is None:
            raise BrokenPipeError("stdin indisponível")
        try:
            stdin.write(chunk)
            stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            raise BrokenPipeError(str(exc)) from exc

    def close_stdin(self) -> None:
        stdin = self.proc.stdin
        if stdin is None:
            return
        try:
            stdin.close()
        except Exception:
            pass

    def abort(self) -> None:
        self.close_stdin()
        try:
            self.proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            pass
        except Exception:
            pass
        self.stream.close()

    def finish(self, timeout: float = _TIMEOUT_UPLOAD) -> ExecResult:
        self.close_stdin()
        return self.stream.finish(timeout, 4096)


def start_upload(
    name: str,
    path: str,
    filename: str,
    overwrite: bool,
    size: int,
) -> UploadSession:
    name = validate_container_name(name)
    require_running_container(name)
    dir_path = normalize_container_path(path, allow_root=True)
    filename = validate_filename(filename)
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise DockerError("Tamanho de arquivo inválido.", status_code=400)
    if size > MAX_UPLOAD_BYTES:
        raise DockerError(
            f"Arquivo grande demais para upload (limite de {_limit_label(MAX_UPLOAD_BYTES)}).",
            status_code=413,
            hint="Envie um arquivo menor.",
        )
    dir_stat = _stat_path(name, dir_path)
    if dir_stat["type"] != "dir":
        raise DockerError(
            "O destino do upload não é um diretório.", status_code=400
        )
    dest_path = join_container_path(dir_path, filename)
    existed = False
    dest_result = _run_exec(
        name, _STAT_SCRIPT, [dest_path], timeout=_TIMEOUT_STAT, max_output=16384
    )
    if dest_result.returncode == 0:
        fields = dest_result.stdout.split(b"\0")
        kind = fields[0] if fields else b""
        if kind == b"dir":
            raise DockerError(
                f"Já existe um diretório chamado '{filename}' em '{dir_path}'.",
                status_code=409,
                hint="Escolha outro nome de arquivo.",
            )
        if kind != b"file":
            raise DockerError(
                "O destino do upload não é um arquivo regular.", status_code=400
            )
        if not overwrite:
            raise DockerError(
                f"Já existe um arquivo chamado '{filename}' em '{dir_path}'.",
                status_code=409,
                hint="Confirme a substituição para sobrescrever o arquivo existente.",
            )
        existed = True
    elif dest_result.returncode == 17:
        existed = False
    else:
        _raise_exec_error(dest_result)
    tmp_name = f".dockpilot-upload-{secrets.token_hex(12)}.tmp"
    overwrite_flag = "1" if overwrite else "0"
    proc = _spawn_exec(
        name,
        _UPLOAD_SCRIPT,
        [dir_path, filename, str(size), overwrite_flag, tmp_name],
        interactive=True,
        stdin=subprocess.PIPE,
    )
    stream = _ProcessStream(proc)
    return UploadSession(
        stream,
        name=name,
        dir_path=dir_path,
        filename=filename,
        dest_path=dest_path,
        size=size,
        overwritten=existed,
    )


def complete_upload(session: UploadSession, timeout: float = _TIMEOUT_UPLOAD) -> dict[str, Any]:
    result = session.finish(timeout)
    if result.returncode != 0:
        _raise_exec_error(result)
    if not result.stdout.startswith(b"OK\0"):
        raise DockerError(
            "Resposta inválida ao finalizar o upload.", status_code=502
        )
    return {
        "ok": True,
        "container": session.name,
        "path": session.dest_path,
        "directory": session.dir_path,
        "filename": session.filename,
        "size": session.size,
        "overwritten": session.overwritten,
        "message": f"Arquivo '{session.filename}' enviado com sucesso.",
    }


@dataclass
class ArchiveEntry:
    kind: str
    arcname: str
    path: str
    size: int = 0
    mtime: int = 0


@dataclass
class ArchivePlan:
    container: str
    filename: str
    entries: list[ArchiveEntry] = field(default_factory=list)
    files: int = 0
    total_bytes: int = 0
    skipped_symlinks: int = 0
    skipped_other: int = 0
    skipped_unreadable: int = 0
    used_arcnames: set[str] = field(default_factory=set)


def _sanitize_arc_component(value: str) -> str:
    cleaned = "".join(
        "_" if (ch in "/\\" or ord(ch) < 32 or ord(ch) == 127) else ch
        for ch in str(value)
    )
    if not cleaned:
        cleaned = "_"
    if cleaned in (".", ".."):
        cleaned = "_" * len(cleaned)
    if len(cleaned) > 255:
        cleaned = cleaned[:255]
    return cleaned or "_"


def _safe_rel_arcname(rel: str) -> str | None:
    parts: list[str] = []
    for component in str(rel).split("/"):
        if component == "":
            continue
        if component in (".", ".."):
            return None
        parts.append(_sanitize_arc_component(component))
    if not parts:
        return None
    return "/".join(parts)


def _unique_arcname(arcname: str, used: set[str]) -> str:
    is_dir = arcname.endswith("/")
    base = arcname[:-1] if is_dir else arcname
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = f"{base}-{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate + ("/" if is_dir else "")


def _parse_walk_output(
    data: bytes,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    fields = data.split(b"\0")
    if fields and fields[-1] == b"":
        fields.pop()
    records: list[dict[str, Any]] = []
    flags = {
        "entries_limit": False,
        "depth_limit": False,
        "unreadable": 0,
        "malformed": False,
    }
    i = 0
    while i < len(fields):
        token = fields[i]
        if token == b"!":
            flags["entries_limit"] = True
            break
        if token == b"D":
            flags["depth_limit"] = True
            i += 1
            continue
        if token == b"P":
            flags["unreadable"] += 1
            i += 1
            continue
        if i + 5 >= len(fields):
            flags["malformed"] = True
            break
        kind = _decode_text(fields[i])
        rel = _decode_text(fields[i + 1])
        full = _decode_text(fields[i + 2])
        size = _parse_nonneg_int(fields[i + 3])
        mtime = _parse_nonneg_int(fields[i + 4])
        i += 6
        records.append(
            {
                "kind": kind,
                "rel": rel,
                "path": full,
                "size": max(0, size),
                "mtime": max(0, mtime),
            }
        )
    return records, flags


def build_archive_plan(name: str, paths: list[str]) -> ArchivePlan:
    name = validate_container_name(name)
    require_running_container(name)
    if not isinstance(paths, list) or not paths:
        raise DockerError(
            "Selecione ao menos um arquivo ou diretório para baixar.",
            status_code=400,
        )
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        norm = normalize_container_path(raw, allow_root=True)
        ensure_archive_path_allowed(norm)
        if norm not in seen:
            seen.add(norm)
            normalized.append(norm)
    if len(normalized) > MAX_ARCHIVE_SELECTION:
        raise DockerError(
            f"Selecione no máximo {MAX_ARCHIVE_SELECTION} itens por archive.",
            status_code=400,
        )
    pruned = [
        p
        for p in normalized
        if not any(
            other != p
            and (p == other or p.startswith(other.rstrip("/") + "/"))
            for other in normalized
        )
    ]
    plan = ArchivePlan(container=name, filename="")
    top_used: set[str] = set()
    for selected in pruned:
        raw_top = basename(selected)
        top = _sanitize_arc_component(raw_top or "arquivo")
        top = _unique_arcname(top, top_used)
        stat = _stat_path(name, selected)
        if stat["type"] == "dir":
            root_arc = _unique_arcname(top + "/", plan.used_arcnames)
            plan.entries.append(
                ArchiveEntry(
                    kind="dir",
                    arcname=root_arc,
                    path=selected,
                    size=0,
                    mtime=stat["mtime"],
                )
            )
            remaining = MAX_ARCHIVE_ENTRIES - len(plan.entries)
            if remaining <= 0:
                raise DockerError(
                    f"O archive excede o limite de {MAX_ARCHIVE_ENTRIES} entradas.",
                    status_code=413,
                    hint="Selecione uma pasta menor ou divida o download.",
                )
            walk_result = _exec_checked(
                name,
                _WALK_SCRIPT,
                [selected, str(MAX_ARCHIVE_DEPTH), str(remaining)],
                timeout=_TIMEOUT_WALK,
                max_output=MAX_WALK_OUTPUT,
            )
            records, flags = _parse_walk_output(walk_result.stdout)
            if walk_result.truncated:
                raise DockerError(
                    f"A listagem da pasta excede o limite de {MAX_ARCHIVE_ENTRIES} entradas.",
                    status_code=413,
                    hint="Selecione uma pasta menor ou divida o download.",
                )
            if flags["entries_limit"]:
                raise DockerError(
                    f"O archive excede o limite de {MAX_ARCHIVE_ENTRIES} entradas.",
                    status_code=413,
                    hint="Selecione uma pasta menor ou divida o download.",
                )
            if flags["depth_limit"]:
                raise DockerError(
                    f"A pasta excede a profundidade máxima de {MAX_ARCHIVE_DEPTH} níveis.",
                    status_code=413,
                    hint="Selecione uma subpasta mais específica.",
                )
            if flags["malformed"]:
                raise DockerError(
                    "Resposta inválida ao percorrer a pasta no container.",
                    status_code=502,
                )
            plan.skipped_unreadable += flags["unreadable"]
            for rec in records:
                kind = rec["kind"]
                if kind == "symlink":
                    plan.skipped_symlinks += 1
                    continue
                if kind not in ("file", "dir"):
                    plan.skipped_other += 1
                    continue
                rel_clean = _safe_rel_arcname(rec["rel"])
                if rel_clean is None:
                    plan.skipped_other += 1
                    continue
                if kind == "dir":
                    arc = _unique_arcname(
                        root_arc.rstrip("/") + "/" + rel_clean + "/",
                        plan.used_arcnames,
                    )
                    plan.entries.append(
                        ArchiveEntry(
                            kind="dir",
                            arcname=arc,
                            path=rec["path"],
                            size=0,
                            mtime=rec["mtime"],
                        )
                    )
                    continue
                if plan.files + 1 > MAX_ARCHIVE_FILES:
                    raise DockerError(
                        f"O archive excede o limite de {MAX_ARCHIVE_FILES} arquivos.",
                        status_code=413,
                        hint="Selecione uma pasta menor ou divida o download.",
                    )
                if rec["size"] > MAX_ARCHIVE_FILE_BYTES:
                    raise DockerError(
                        f"O arquivo '{rec['rel']}' excede o limite de "
                        f"{_limit_label(MAX_ARCHIVE_FILE_BYTES)} para archives.",
                        status_code=413,
                        hint="Selecione um subconjunto menor de arquivos.",
                    )
                if plan.total_bytes + rec["size"] > MAX_ARCHIVE_TOTAL_BYTES:
                    raise DockerError(
                        f"O archive excede o limite total de "
                        f"{_limit_label(MAX_ARCHIVE_TOTAL_BYTES)}.",
                        status_code=413,
                        hint="Selecione uma pasta menor ou divida o download.",
                    )
                arc = _unique_arcname(
                    root_arc.rstrip("/") + "/" + rel_clean,
                    plan.used_arcnames,
                )
                plan.entries.append(
                    ArchiveEntry(
                        kind="file",
                        arcname=arc,
                        path=rec["path"],
                        size=rec["size"],
                        mtime=rec["mtime"],
                    )
                )
                plan.files += 1
                plan.total_bytes += rec["size"]
        elif stat["type"] == "file":
            if plan.files + 1 > MAX_ARCHIVE_FILES:
                raise DockerError(
                    f"O archive excede o limite de {MAX_ARCHIVE_FILES} arquivos.",
                    status_code=413,
                    hint="Selecione menos arquivos.",
                )
            if stat["size"] > MAX_ARCHIVE_FILE_BYTES:
                raise DockerError(
                    f"O arquivo '{raw_top}' excede o limite de "
                    f"{_limit_label(MAX_ARCHIVE_FILE_BYTES)} para archives.",
                    status_code=413,
                    hint="Selecione um arquivo menor.",
                )
            if plan.total_bytes + stat["size"] > MAX_ARCHIVE_TOTAL_BYTES:
                raise DockerError(
                    f"O archive excede o limite total de "
                    f"{_limit_label(MAX_ARCHIVE_TOTAL_BYTES)}.",
                    status_code=413,
                    hint="Selecione menos arquivos.",
                )
            arc = _unique_arcname(top, plan.used_arcnames)
            plan.entries.append(
                ArchiveEntry(
                    kind="file",
                    arcname=arc,
                    path=selected,
                    size=stat["size"],
                    mtime=stat["mtime"],
                )
            )
            plan.files += 1
            plan.total_bytes += stat["size"]
        else:
            raise DockerError(
                "O caminho informado não é um arquivo ou diretório regular.",
                status_code=400,
            )
    if not plan.entries:
        raise DockerError(
            "Nenhum arquivo ou diretório pôde ser incluído no archive.",
            status_code=400,
        )
    if len(pruned) == 1:
        single_top = _sanitize_arc_component(basename(pruned[0]) or "arquivos")
        plan.filename = f"{single_top}.tar.gz"
    else:
        plan.filename = f"{name}-arquivos.tar.gz"
    plan.used_arcnames.clear()
    return plan


def _octal(value: int, length: int) -> bytes:
    value = max(0, int(value))
    digits = format(value, "o")
    if len(digits) > length - 1:
        digits = digits[-(length - 1) :]
    return digits.rjust(length - 1, "0").encode("ascii") + b"\0"


def _tar_header(
    name: str,
    size: int,
    mtime: int,
    typeflag: bytes,
    mode: int,
) -> bytes:
    raw_name = name.encode("ascii", errors="ignore")[:100]
    header = bytearray(512)
    header[0:100] = raw_name.ljust(100, b"\0")
    header[100:108] = _octal(mode, 8)
    header[108:116] = _octal(0, 8)
    header[116:124] = _octal(0, 8)
    header[124:136] = _octal(size, 12)
    header[136:148] = _octal(mtime, 12)
    header[148:156] = b" " * 8
    header[156:157] = typeflag
    header[257:263] = b"ustar\0"
    header[263:265] = b"00"
    checksum = sum(header)
    header[148:156] = format(checksum, "06o").encode("ascii") + b"\0 "
    return bytes(header)


def _pax_record(key: str, value: str) -> bytes:
    body = f" {key}={value}\n".encode("utf-8")
    total = len(body) + 1
    while len(str(total)) + len(body) != total:
        total = len(str(total)) + len(body)
    return str(total).encode("ascii") + body


def _ascii_fallback(name: str) -> str:
    fallback = "".join(
        ch if 32 <= ord(ch) < 127 and ch != "\\" else "_" for ch in name
    )
    raw = fallback.encode("ascii", errors="ignore")[:100]
    text = raw.decode("ascii", errors="ignore")
    return text or "arquivo"


def _tar_entry_headers(
    name: str,
    size: int,
    mtime: int,
    typeflag: bytes,
    mode: int,
) -> Iterator[bytes]:
    encoded = name.encode("utf-8")
    needs_pax = len(encoded) > 100 or any(ord(ch) > 127 for ch in name)
    if needs_pax:
        payload = _pax_record("path", name)
        pax_name = _ascii_fallback(f"PaxHeaders/{basename(name.rstrip('/'))}")
        yield _tar_header(pax_name[:100], len(payload), 0, b"x", 0o644)
        yield payload
        pad = (-len(payload)) % 512
        if pad:
            yield b"\0" * pad
        fallback = _ascii_fallback(name)[:100]
        yield _tar_header(fallback, size, mtime, typeflag, mode)
    else:
        yield _tar_header(name, size, mtime, typeflag, mode)


def iter_archive_gz(plan: ArchivePlan) -> Iterator[bytes]:
    compressor = zlib.compressobj(6, zlib.DEFLATED, 31)

    def feed(data: bytes) -> Iterator[bytes]:
        if not data:
            return
        out = compressor.compress(data)
        if out:
            yield out

    try:
        for entry in plan.entries:
            if entry.kind == "dir":
                name = entry.arcname if entry.arcname.endswith("/") else entry.arcname + "/"
                for part in _tar_entry_headers(
                    name, 0, entry.mtime, b"5", 0o755
                ):
                    yield from feed(part)
                continue
            for part in _tar_entry_headers(
                entry.arcname, entry.size, entry.mtime, b"0", 0o644
            ):
                yield from feed(part)
            remaining = entry.size
            if remaining > 0:
                stream: _ProcessStream | None = None
                inner = None
                try:
                    proc = _spawn_exec(plan.container, _CAT_SCRIPT, [entry.path])
                    stream = _ProcessStream(proc)
                    inner = stream.iter_chunks(timeout=_TIMEOUT_ARCHIVE_FILE)
                    for chunk in inner:
                        if remaining <= 0:
                            break
                        piece = chunk[:remaining]
                        remaining -= len(piece)
                        yield from feed(piece)
                        if remaining <= 0:
                            break
                    if stream.returncode not in (0, None):
                        logger.warning(
                            "Leitura de '%s' no container '%s' terminou com código %s.",
                            entry.path,
                            plan.container,
                            stream.returncode,
                        )
                except DockerError as exc:
                    logger.warning(
                        "Falha ao ler '%s' no container '%s': %s",
                        entry.path,
                        plan.container,
                        exc.message,
                    )
                finally:
                    if inner is not None:
                        try:
                            inner.close()
                        except Exception:
                            pass
                    if stream is not None:
                        stream.close()
                while remaining > 0:
                    pad_len = min(65536, remaining)
                    remaining -= pad_len
                    yield from feed(b"\0" * pad_len)
            padding = (-entry.size) % 512
            if padding:
                yield from feed(b"\0" * padding)
        yield from feed(b"\0" * 1024)
        tail = compressor.flush()
        if tail:
            yield tail
    finally:
        try:
            compressor.flush()
        except Exception:
            pass
