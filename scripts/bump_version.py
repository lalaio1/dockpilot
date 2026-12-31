#!/usr/bin/env python3
"""Calcula a próxima versão semver do DockPilot a partir de commits.

Regras (Conventional Commits):
- breaking change (`tipo!:` ou `BREAKING CHANGE:` no corpo) => major
- `feat` => minor
- `fix`, `perf`, `refactor`, `docs`, `chore` e demais commits => patch
- commits `chore(release): ...` são ignorados
- sem commits relevantes desde a última tag => não há bump (`changed=false`)

Somente biblioteca padrão do Python 3.11+. Não faz push nem cria tags; o
workflow de release usa a versão/tag/notas geradas por este script.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HISTORY_LIMIT = 200
TAG_PREFIX = "v"

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_TAG_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_HEADER_RE = re.compile(
    r"^(?P<type>[A-Za-z][A-Za-z0-9_-]*)"
    r"(?:\((?P<scope>[^)\r\n]*)\))?"
    r"(?P<bang>!)?:\s*(?P<description>.+?)\s*$"
)
_RELEASE_COMMIT_RE = re.compile(r"^chore\(release\):", re.IGNORECASE)
_BREAKING_RE = re.compile(
    r"(?im)^\s*BREAKING[ -]CHANGE:\s*(?P<text>.+?)\s*$"
)

# tipo convencional -> (título da seção, ordem)
_TYPE_GROUPS: dict[str, tuple[str, int]] = {
    "feat": ("Features", 10),
    "fix": ("Bug Fixes", 20),
    "perf": ("Performance", 30),
    "refactor": ("Refactoring", 40),
    "docs": ("Documentation", 50),
    "test": ("Tests", 60),
    "build": ("Build", 70),
    "ci": ("CI", 80),
    "chore": ("Chores", 90),
}
_OTHER_GROUP = ("Other", 100)


class BumpError(RuntimeError):
    """Erro de entrada/repositório que deve ser mostrado ao usuário."""


@dataclass(frozen=True)
class Commit:
    subject: str
    body: str = ""
    sha: str = ""

    @property
    def header(self):
        return _HEADER_RE.match(self.subject.strip())

    @property
    def type(self) -> str:
        match = self.header
        return match.group("type").lower() if match else "other"

    @property
    def scope(self) -> str:
        match = self.header
        return (match.group("scope") or "").strip() if match else ""

    @property
    def description(self) -> str:
        match = self.header
        if match:
            return match.group("description").strip()
        return self.subject.strip()

    @property
    def is_release_commit(self) -> bool:
        return bool(_RELEASE_COMMIT_RE.match(self.subject.strip()))

    @property
    def breaking_note(self) -> str:
        match = _BREAKING_RE.search(self.body or "")
        return match.group("text").strip() if match else ""

    @property
    def breaking(self) -> bool:
        header = self.header
        if header and header.group("bang"):
            return True
        return bool(self.breaking_note)

    def to_dict(self) -> dict[str, object]:
        return {
            "sha": self.sha,
            "subject": self.subject,
            "type": self.type,
            "scope": self.scope,
            "description": self.description,
            "breaking": self.breaking,
            "release_commit": self.is_release_commit,
        }


def parse_version(value: str) -> tuple[int, int, int]:
    """Converte 'X.Y.Z' em tupla; rejeita formatos inválidos."""
    raw = str(value).strip()
    match = _VERSION_RE.match(raw)
    if not match:
        raise BumpError(f"versão inválida em VERSION: {value!r} (esperado X.Y.Z)")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def format_version(version: tuple[int, int, int]) -> str:
    return f"{version[0]}.{version[1]}.{version[2]}"


def bump_semver(version: tuple[int, int, int], bump: str) -> tuple[int, int, int]:
    major, minor, patch = version
    if bump == "major":
        return major + 1, 0, 0
    if bump == "minor":
        return major, minor + 1, 0
    if bump == "patch":
        return major, minor, patch + 1
    if bump in ("none", "initial", ""):
        return version
    raise BumpError(f"tipo de bump desconhecido: {bump!r}")


def relevant_commits(commits: Iterable[Commit]) -> list[Commit]:
    return [c for c in commits if not c.is_release_commit]


def determine_bump(commits: Iterable[Commit]) -> str:
    """Retorna 'major', 'minor', 'patch' ou 'none'."""
    selected = relevant_commits(commits)
    if not selected:
        return "none"
    bump = "patch"
    for commit in selected:
        if commit.breaking:
            return "major"
        if commit.type == "feat":
            bump = "minor"
    return bump


def _group_for(commit: Commit) -> tuple[str, int]:
    return _TYPE_GROUPS.get(commit.type, _OTHER_GROUP)


def _bullet(commit: Commit) -> str:
    description = commit.description.replace("\n", " ").strip()
    scope = commit.scope
    if scope:
        line = f"- **{scope}:** {description}"
    else:
        line = f"- {description}"
    if commit.sha:
        line += f" ({commit.sha[:7]})"
    return line


def generate_notes(commits: Sequence[Commit]) -> str:
    """Gera notas Markdown agrupadas por tipo (Features, Bug Fixes, etc.)."""
    selected = relevant_commits(commits)
    if not selected:
        return ""

    sections: list[str] = []
    breaking = [c for c in selected if c.breaking]
    if breaking:
        lines = ["### Breaking Changes"]
        for commit in breaking:
            line = _bullet(commit)
            if commit.breaking_note and commit.breaking_note not in commit.description:
                line += f": {commit.breaking_note.replace(chr(10), ' ').strip()}"
            lines.append(line)
        sections.append("\n".join(lines))

    grouped: dict[tuple[str, int], list[Commit]] = {}
    for commit in selected:
        grouped.setdefault(_group_for(commit), []).append(commit)
    for (title, _order), items in sorted(grouped.items(), key=lambda item: item[0][1]):
        lines = [f"### {title}"]
        lines.extend(_bullet(item) for item in items)
        sections.append("\n".join(lines))
    return "\n\n".join(sections)


def parse_commits_text(text: str) -> list[Commit]:
    """Interpreta mensagens de commit em texto (uma por linha ou blocos).

    Um cabeçalho convencional (ou `chore(release):`) inicia um novo commit;
    linhas seguintes (inclusive `BREAKING CHANGE:`) viram corpo do commit
    atual. Suporta também commits separados por NUL (`\\0`).
    """
    if not text or not text.strip():
        return []
    if "\x00" in text or "\x1e" in text:
        separator = "\x00" if "\x00" in text else "\x1e"
        chunks = [chunk.strip() for chunk in text.split(separator) if chunk.strip()]
        commits: list[Commit] = []
        for chunk in chunks:
            lines = chunk.splitlines()
            subject = lines[0].strip()
            body = "\n".join(lines[1:]).strip()
            if subject:
                commits.append(Commit(subject=subject, body=body))
        return commits

    commits = []
    current_subject: str | None = None
    current_body: list[str] = []

    def flush() -> None:
        nonlocal current_subject, current_body
        if current_subject is not None:
            commits.append(
                Commit(subject=current_subject, body="\n".join(current_body).strip())
            )
        current_subject = None
        current_body = []

    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if stripped and (_HEADER_RE.match(stripped) or _RELEASE_COMMIT_RE.match(stripped)):
            flush()
            current_subject = stripped
        elif current_subject is None:
            if stripped:
                current_subject = stripped
        else:
            current_body.append(line)
    flush()
    return commits


def _git(repo: Path, args: Sequence[str], *, allow_fail: bool = False) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as exc:
        raise BumpError(f"não foi possível executar git: {exc}") from exc
    if result.returncode != 0 and not allow_fail:
        detail = result.stderr.strip() or result.stdout.strip() or f"código {result.returncode}"
        raise BumpError(f"git {' '.join(args)} falhou: {detail}")
    return result


def find_git_root(start: Path) -> Path:
    result = _git(start, ["rev-parse", "--show-toplevel"], allow_fail=True)
    if result.returncode != 0 or not result.stdout.strip():
        raise BumpError(
            "diretório atual não é um repositório git; use --commits para testar sem git"
        )
    return Path(result.stdout.strip())


def find_last_tag(repo: Path) -> str | None:
    result = _git(
        repo,
        ["tag", "--merged", "HEAD", "--list", f"{TAG_PREFIX}*", "--sort=-v:refname"],
        allow_fail=True,
    )
    if result.returncode != 0:
        return None
    best: tuple[tuple[int, int, int], str] | None = None
    for line in result.stdout.splitlines():
        tag = line.strip()
        match = _TAG_VERSION_RE.match(tag)
        if not match:
            continue
        parsed = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
        if best is None or parsed > best[0]:
            best = (parsed, tag)
    return best[1] if best else None


def tag_exists(repo: Path, tag: str) -> bool:
    result = _git(repo, ["rev-parse", "--verify", "--quiet", f"refs/tags/{tag}"], allow_fail=True)
    return result.returncode == 0


def validate_base_ref(repo: Path, base_ref: str) -> str:
    """Valida uma referência base para evitar injeção de opções no git."""
    ref = str(base_ref or "").strip()
    if not ref or ref.startswith("-"):
        raise BumpError(f"referência base inválida: {base_ref!r}")
    if ".." in ref or any(ch.isspace() or ord(ch) < 32 for ch in ref):
        raise BumpError(f"referência base inválida: {base_ref!r}")
    check = _git(
        repo,
        ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        allow_fail=True,
    )
    if check.returncode != 0:
        raise BumpError(f"referência base não encontrada: {base_ref!r}")
    return ref


def collect_git_commits(
    repo: Path,
    base_ref: str | None = None,
    *,
    history_limit: int = DEFAULT_HISTORY_LIMIT,
) -> tuple[list[Commit], str | None, str | None]:
    """Retorna (commits, última_tag, intervalo_usado)."""
    last_tag = find_last_tag(repo)
    args = ["log", "--no-merges", "--format=%H%x1f%B%x1e"]
    if base_ref:
        base_ref = validate_base_ref(repo, base_ref)
        range_spec = f"{base_ref}..HEAD"
        args.extend([range_spec])
        used_range: str | None = range_spec
    elif last_tag:
        range_spec = f"{last_tag}..HEAD"
        args.extend([range_spec])
        used_range = range_spec
    else:
        args.extend([f"--max-count={history_limit}", "HEAD"])
        used_range = None

    result = _git(repo, args, allow_fail=True)
    if result.returncode != 0:
        stderr = result.stderr.strip()
        if base_ref:
            raise BumpError(f"não foi possível analisar {base_ref}..HEAD: {stderr}")
        # Repositório sem commits (HEAD ainda não existe): trata como vazio.
        if "does not have any commits yet" in stderr or "unknown revision" in stderr:
            return [], last_tag, used_range
        raise BumpError(f"git log falhou: {stderr}")

    commits: list[Commit] = []
    for record in result.stdout.split("\x1e"):
        record = record.strip("\r\n")
        if not record:
            continue
        if "\x1f" in record:
            sha, message = record.split("\x1f", 1)
        else:
            sha, message = "", record
        lines = message.splitlines()
        subject = lines[0].strip() if lines else ""
        if not subject:
            continue
        body = "\n".join(lines[1:]).strip()
        commits.append(Commit(subject=subject, body=body, sha=sha.strip()))
    return commits, last_tag, used_range


def _read_version_file(path: Path) -> str:
    if not path.is_file():
        raise BumpError(f"arquivo VERSION não encontrado: {path}")
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise BumpError(f"não foi possível ler {path}: {exc}") from exc
    return raw.strip()


def _write_version_file(path: Path, version: str) -> None:
    try:
        path.write_text(version + "\n", encoding="utf-8")
    except OSError as exc:
        raise BumpError(f"não foi possível gravar {path}: {exc}") from exc


def _write_notes_file(path: Path, notes: str) -> None:
    try:
        if path.parent and not path.parent.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text((notes.rstrip() + "\n") if notes.strip() else "", encoding="utf-8")
    except OSError as exc:
        raise BumpError(f"não foi possível gravar notas em {path}: {exc}") from exc


def default_version_file() -> Path:
    cwd_version = Path.cwd() / "VERSION"
    if cwd_version.is_file():
        return cwd_version
    return REPO_ROOT / "VERSION"


def _load_commits_arg(value: str) -> list[Commit]:
    if value == "-":
        return parse_commits_text(sys.stdin.read())
    candidate = Path(value)
    if candidate.is_file():
        return parse_commits_text(candidate.read_text(encoding="utf-8"))
    return parse_commits_text(value)


def _read_stdin_commits_if_available() -> str | None:
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return None
        text = sys.stdin.read()
    except (OSError, ValueError):
        return None
    return text if text.strip() else None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Calcula a próxima versão do DockPilot (Conventional Commits) e "
            "gera notas de release. Não faz push nem cria tags git."
        )
    )
    parser.add_argument(
        "--version-file",
        default=None,
        help="arquivo VERSION (padrão: ./VERSION ou VERSION na raiz do projeto)",
    )
    parser.add_argument(
        "--base-ref",
        default=None,
        help="analisa commits em <ref>..HEAD em vez de desde a última tag v*",
    )
    parser.add_argument(
        "--commits",
        nargs="?",
        const="-",
        default=None,
        metavar="TEXTO",
        help=(
            "usa mensagens de commit fornecidas (texto, arquivo existente ou '-' "
            "para stdin) em vez de consultar o git"
        ),
    )
    parser.add_argument(
        "--initial-release",
        action="store_true",
        help=(
            "trata como primeiro release: mantém a versão atual do VERSION, "
            "gera notas do histórico e não incrementa a versão"
        ),
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="grava a próxima versão no arquivo VERSION (exceto em --dry-run)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="calcula e mostra o resultado sem gravar VERSION nem notas",
    )
    parser.add_argument(
        "--notes-file",
        default=None,
        metavar="ARQUIVO",
        help="grava as notas de release em Markdown neste arquivo",
    )
    parser.add_argument(
        "--print-notes",
        action="store_true",
        help="imprime apenas as notas de release em Markdown no stdout",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="imprime o resultado em JSON",
    )
    parser.add_argument(
        "--history-limit",
        type=int,
        default=DEFAULT_HISTORY_LIMIT,
        help=f"limite de commits quando não há tags (padrão: {DEFAULT_HISTORY_LIMIT})",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.history_limit <= 0:
        parser.error("--history-limit deve ser positivo")

    version_path = Path(args.version_file) if args.version_file else default_version_file()
    current_raw = _read_version_file(version_path)
    current = parse_version(current_raw)
    current_version = format_version(current)

    base_ref = args.base_ref
    last_tag: str | None = None
    used_range: str | None = None
    initial = False
    commits: list[Commit]

    repo_for_tags: Path | None = None
    if args.commits is not None:
        commits = _load_commits_arg(args.commits)
        initial = bool(args.initial_release)
    else:
        stdin_text = _read_stdin_commits_if_available()
        if stdin_text is not None:
            commits = parse_commits_text(stdin_text)
            initial = bool(args.initial_release)
        else:
            repo = find_git_root(Path.cwd())
            repo_for_tags = repo
            commits, last_tag, used_range = collect_git_commits(
                repo, base_ref, history_limit=args.history_limit
            )
            initial = bool(args.initial_release and last_tag is None and not base_ref)

    selected = relevant_commits(commits)
    changed = bool(selected)
    bump = "none"
    next_version: str | None = None
    tag: str | None = None
    existing_tag: str | None = None
    reason = ""

    if not selected:
        changed = False
        reason = "nenhuma mudança relevante desde a última tag"
    elif initial:
        bump = "initial"
        next_version = current_version
        candidate_tag = f"{TAG_PREFIX}{current_version}"
        if repo_for_tags is not None and tag_exists(repo_for_tags, candidate_tag):
            changed = False
            existing_tag = candidate_tag
            next_version = None
            bump = "none"
            reason = f"tag {candidate_tag} já existe"
        else:
            tag = candidate_tag
    else:
        bump = determine_bump(selected)
        next_version = format_version(bump_semver(current, bump))
        candidate_tag = f"{TAG_PREFIX}{next_version}"
        if repo_for_tags is not None and tag_exists(repo_for_tags, candidate_tag):
            changed = False
            existing_tag = candidate_tag
            next_version = None
            tag = None
            bump = "none"
            reason = f"tag {candidate_tag} já existe"
        else:
            tag = candidate_tag

    notes = generate_notes(selected) if changed else ""
    written = False
    notes_written = False

    if changed and args.write and not args.dry_run:
        _write_version_file(version_path, str(next_version))
        written = True
    if changed and args.notes_file and not args.dry_run:
        _write_notes_file(Path(args.notes_file), notes)
        notes_written = True

    result = {
        "changed": changed,
        "initial": bool(initial and changed),
        "dry_run": bool(args.dry_run),
        "written": written,
        "notes_written": notes_written,
        "current_version": current_version,
        "next_version": next_version,
        "tag": tag,
        "existing_tag": existing_tag,
        "bump": bump,
        "previous_tag": last_tag,
        "range": used_range,
        "skipped_reason": reason or None,
        "commits": [c.to_dict() for c in selected],
        "notes": notes,
    }

    if args.print_notes:
        if notes:
            print(notes)
    elif args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"current_version={current_version}")
        print(f"next_version={next_version or ''}")
        print(f"tag={tag or ''}")
        print(f"existing_tag={existing_tag or ''}")
        print(f"bump={bump}")
        print(f"changed={'true' if changed else 'false'}")
        print(f"initial={'true' if initial and changed else 'false'}")
        print(f"dry_run={'true' if args.dry_run else 'false'}")
        print(f"written={'true' if written else 'false'}")
        if reason:
            print(f"reason={reason}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BumpError as exc:
        print(f"bump_version.py: erro: {exc}", file=sys.stderr)
        raise SystemExit(2)
