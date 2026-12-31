from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
INSTALL_SH = ROOT / "install.sh"
WRAPPER = ROOT / "scripts" / "dockpilot"
BUMP = ROOT / "scripts" / "bump_version.py"
CI_YML = ROOT / ".github" / "workflows" / "ci.yml"
RELEASE_YML = ROOT / ".github" / "workflows" / "auto-release.yml"
INSTALL_DOC = ROOT / "docs" / "INSTALL.md"
VERSION_FILE = ROOT / "VERSION"
GITIGNORE = ROOT / ".gitignore"

try:
    import yaml  # type: ignore
except Exception:  # pragma: no cover - fallback se PyYAML ausente
    yaml = None


def _clean_env(**extra: str) -> dict[str, str]:
    env = os.environ.copy()
    for key in list(env):
        if key.startswith("DOCKPILOT_"):
            env.pop(key, None)
    env.pop("PYTHON", None)
    env.update(extra)
    return env


def _run(cmd: list[str], *, cwd: Path = ROOT, env: dict[str, str] | None = None,
         input_text: str | None = None, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    kwargs = {
        "cwd": str(cwd),
        "env": env,
        "capture_output": True,
        "text": True,
        "timeout": timeout,
    }
    if input_text is not None:
        kwargs["input"] = input_text
    else:
        kwargs["stdin"] = subprocess.DEVNULL
    return subprocess.run(cmd, **kwargs)


def _run_bump(args: list[str], *, cwd: Path = ROOT, input_text: str | None = None,
              env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return _run(
        [sys.executable, str(BUMP), *args],
        cwd=cwd,
        env=env,
        input_text=input_text,
    )


def _write_version(tmp_path: Path, value: str = "1.2.0") -> Path:
    path = tmp_path / "VERSION"
    path.write_text(value + "\n", encoding="utf-8")
    return path


def _git(repo: Path, *args: str) -> str:
    result = _run(["git", *args], cwd=repo)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")


def _commit(repo: Path, message: str, files: dict[str, str] | None = None) -> None:
    for name, content in (files or {}).items():
        (repo / name).write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


# ---------------------------------------------------------------------------
# Estáticos: shell, permissões, flags, segredos
# ---------------------------------------------------------------------------
def test_owned_files_exist():
    for path in (INSTALL_SH, WRAPPER, BUMP, CI_YML, RELEASE_YML, INSTALL_DOC, GITIGNORE):
        assert path.is_file(), f"arquivo ausente: {path}"
        assert path.stat().st_size > 0


def test_shell_scripts_syntax():
    for script in (INSTALL_SH, WRAPPER):
        result = _run(["bash", "-n", str(script)])
        assert result.returncode == 0, f"bash -n falhou em {script}: {result.stderr}"
    if shutil.which("sh"):
        result = _run(["sh", "-n", str(WRAPPER)])
        assert result.returncode == 0, f"sh -n falhou no wrapper: {result.stderr}"
    result = _run([sys.executable, "-m", "py_compile", str(BUMP)])
    assert result.returncode == 0, result.stderr


def test_scripts_are_executable_with_shebang():
    for script in (INSTALL_SH, WRAPPER, BUMP):
        assert os.access(script, os.X_OK), f"{script} não é executável"
        first_line = script.read_text(encoding="utf-8").splitlines()[0]
        assert first_line.startswith("#!"), f"{script} sem shebang"


def test_install_script_flags_and_features():
    text = INSTALL_SH.read_text(encoding="utf-8")
    for flag in (
        "--yes", "-y", "--no-path", "--with-path", "--no-auto-update",
        "--auto-update", "--dir", "--help",
    ):
        assert flag in text, f"flag {flag} ausente do install.sh"
    assert "uname" in text and "Linux" in text
    assert "outros sistemas" in text or "apenas Linux" in text
    assert "python3-venv" in text and "apt" in text and "dnf" in text and "pacman" in text
    assert "3, 11" in text or "3.11" in text
    assert "-m venv" in text
    assert "--require-hashes" in text
    assert "requirements.txt" in text
    assert "https://github.com/lalaio1/dockpilot.git" in text
    assert "https://github.com/lalaio1/dockpilot" in text
    assert "https://t.me/lalaio1" in text
    assert ")_)  )_)  )_)" in text
    assert "DOCKPILOT_REPO_URL" in text
    assert "DOCKPILOT_HOME" in text
    assert "DOCKPILOT_BRANCH" in text
    assert ".local/share/dockpilot" in text
    assert ".local/bin" in text
    assert "@INSTALL_DIR@" in text
    assert "dockpilot-wrapper" in text
    assert ".auto-update" in text
    assert "DOCKPILOT_AUTO_UPDATE" in text
    assert "hashlib.sha256" in text
    assert ".requirements.sha256" in text
    assert "pip check" in text
    assert "# >>> dockpilot PATH >>>" in text
    assert "# <<< dockpilot PATH <<<" in text
    # Não deve executar sudo automaticamente (instruções em texto são ok).
    assert not re.search(r"^\s*(?:exec\s+)?sudo\b", text, re.MULTILINE)
    assert "--trusted-host" not in text
    assert "--index-url" not in text


def test_wrapper_static_features():
    text = WRAPPER.read_text(encoding="utf-8")
    assert text.startswith("#!/bin/sh")
    assert "@INSTALL_DIR@" in text
    assert "DOCKPILOT_DIR" in text and "DOCKPILOT_HOME" in text
    assert "DOCKPILOT_AUTO_UPDATE" in text
    assert "DOCKPILOT_UPDATE_CHECK" in text
    assert "DOCKPILOT_UPDATE_CHECK=0" in text or "DOCKPILOT_UPDATE_CHECK" in text
    assert "api.github.com/repos" in text
    assert "releases/latest" in text
    assert ".update-check" in text
    assert "21600" in text  # TTL padrão do cache (6h)
    assert "timeout" in text
    assert "fetch" in text and "pull --ff-only" in text and "merge --ff-only" in text
    assert "merge --ff-only --quiet --" in text
    assert "GIT_ASKPASS=true" in text
    assert "GIT_TERMINAL_PROMPT=0" in text
    assert 'DOCKPILOT_UPDATE_TIMEOUT:-15' in text
    assert 'DOCKPILOT_UPDATE_TIMEOUT:-20' in text
    assert "setsid" in text
    assert "mktemp" in text
    assert "--require-hashes" in text
    assert "requirements.txt" in text
    for subcommand in ("start", "stop", "update", "status", "auto-update", "--version", "--help"):
        assert subcommand in text, f"subcomando/flag {subcommand} ausente no wrapper"
    assert "--trusted-host" not in text
    assert "--index-url" not in text
    assert "webhook" not in text.lower()


def test_no_secrets_in_owned_files():
    files = [INSTALL_SH, WRAPPER, BUMP, CI_YML, RELEASE_YML, INSTALL_DOC]
    patterns = [
        r"gh[pousr]_[A-Za-z0-9]{20,}",
        r"github_pat_[A-Za-z0-9_]{20,}",
        r"AKIA[0-9A-Z]{16}",
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
        r"xox[baprs]-[A-Za-z0-9-]{10,}",
    ]
    for path in files:
        text = path.read_text(encoding="utf-8")
        for pattern in patterns:
            assert not re.search(pattern, text), f"possível segredo em {path}"


def test_gitignore_runtime_entries():
    text = GITIGNORE.read_text(encoding="utf-8")
    for entry in ("__pycache__/", "data/", ".pytest_cache/", ".venv/", "*.pyc", ".tools/"):
        assert entry in text
    assert ".auto-update" in text and ".update-check" in text


def test_install_help_and_os_detection(tmp_path):
    result = _run(["bash", str(INSTALL_SH), "--help"])
    assert result.returncode == 0
    for flag in ("--yes", "--no-path", "--with-path", "--no-auto-update",
                 "--auto-update", "--dir", "--help"):
        assert flag in result.stdout

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    fake_uname = fake_bin / "uname"
    fake_uname.write_text("#!/bin/sh\nprintf 'Darwin\\n'\n", encoding="utf-8")
    fake_uname.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    target = tmp_path / "target"
    env = _clean_env()
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
    env["HOME"] = str(home)
    result = _run(
        ["bash", str(INSTALL_SH), "--yes", "--no-path", "--no-auto-update",
         "--dir", str(target)],
        env=env,
    )
    assert result.returncode != 0
    assert "Linux" in result.stderr
    assert not target.exists()


# ---------------------------------------------------------------------------
# Wrapper em tempo de execução (sem rede)
# ---------------------------------------------------------------------------
def test_install_banner_ascii_links_in_help_and_success(tmp_path):
    expected = (
        ")_)  )_)  )_)",
        "DockPilot — Docker sob controle",
        "https://github.com/lalaio1/dockpilot",
        "https://t.me/lalaio1",
    )
    result = _run(["bash", str(INSTALL_SH), "--help"])
    assert result.returncode == 0, result.stderr
    for needle in expected:
        assert needle in result.stdout, f"banner ausente no --help: {needle!r}"

    install_dir = _make_fake_install(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    env = _clean_env(HOME=str(home), PYTHON=sys.executable)
    result = _run(
        [
            "bash", str(INSTALL_SH), "--yes", "--no-path", "--no-auto-update",
            "--dir", str(install_dir),
        ],
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert "DockPilot instalado com sucesso!" in result.stdout
    for needle in expected:
        assert needle in result.stdout, f"banner ausente na instalação: {needle!r}"


def test_wrapper_help_version_status_without_network(tmp_path):
    env = _clean_env(
        DOCKPILOT_UPDATE_CHECK="0",
        DOCKPILOT_AUTO_UPDATE="0",
        DOCKPILOT_DATA_DIR=str(tmp_path / "data"),
    )
    expected_version = VERSION_FILE.read_text(encoding="utf-8").strip()

    result = _run(["bash", str(WRAPPER), "--help"], env=env)
    assert result.returncode == 0
    for word in ("start", "stop", "update", "status", "--version", "auto-update"):
        assert word in result.stdout

    for shell in ("bash", "sh"):
        result = _run([shell, str(WRAPPER), "--version"], env=env)
        assert result.returncode == 0, result.stderr
        assert expected_version in result.stdout

    result = _run(["bash", str(WRAPPER), "status"], env=env)
    assert result.returncode == 0, result.stderr
    assert "DockPilot v" in result.stdout
    assert expected_version in result.stdout
    assert "Diretório:" in result.stdout
    assert "Auto-update:" in result.stdout
    assert "Instância:" in result.stdout


def test_wrapper_installed_copy_with_embedded_dir(tmp_path):
    expected_version = VERSION_FILE.read_text(encoding="utf-8").strip()
    installed = tmp_path / "dockpilot"
    text = WRAPPER.read_text(encoding="utf-8").replace("@INSTALL_DIR@", str(ROOT))
    installed.write_text(text, encoding="utf-8")
    installed.chmod(0o755)
    env = _clean_env(DOCKPILOT_UPDATE_CHECK="0", DOCKPILOT_AUTO_UPDATE="0")
    result = _run([str(installed), "--version"], cwd=tmp_path, env=env)
    assert result.returncode == 0, result.stderr
    assert expected_version in result.stdout


# ---------------------------------------------------------------------------
# bump_version.py
# ---------------------------------------------------------------------------
@pytest.fixture()
def bump_module():
    spec = importlib.util.spec_from_file_location("dockpilot_bump_version", BUMP)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop(spec.name, None)


def test_bump_module_primitives(bump_module):
    assert bump_module.parse_version("1.2.3") == (1, 2, 3)
    with pytest.raises(bump_module.BumpError):
        bump_module.parse_version("1.2")
    assert bump_module.bump_semver((1, 2, 3), "major") == (2, 0, 0)
    assert bump_module.bump_semver((1, 2, 3), "minor") == (1, 3, 0)
    assert bump_module.bump_semver((1, 2, 3), "patch") == (1, 2, 4)
    commits = bump_module.parse_commits_text(
        "feat(api): rota\nfix: bug\n\nBREAKING CHANGE: quebrou\nchore: limpeza\n"
    )
    assert len(commits) == 3
    assert commits[0].type == "feat" and commits[0].scope == "api"
    assert commits[1].breaking is True
    assert bump_module.determine_bump(commits) == "major"
    assert bump_module.determine_bump(commits[:1]) == "minor"
    assert bump_module.determine_bump([commits[2]]) == "patch"
    assert bump_module.determine_bump([]) == "none"


@pytest.mark.parametrize(
    ("message", "expected_bump", "expected_version"),
    [
        ("fix: corrige falha", "patch", "1.2.1"),
        ("perf: mais rápido", "patch", "1.2.1"),
        ("refactor: reorganiza", "patch", "1.2.1"),
        ("docs: atualiza guia", "patch", "1.2.1"),
        ("chore: limpeza", "patch", "1.2.1"),
        ("Atualização diversa", "patch", "1.2.1"),
        ("feat: nova função", "minor", "1.3.0"),
        ("feat(ui): botão novo", "minor", "1.3.0"),
        ("feat!: remove API antiga", "major", "2.0.0"),
        ("fix(core)!: muda contrato", "major", "2.0.0"),
        ("feat: algo\n\nBREAKING CHANGE: removeu campo", "major", "2.0.0"),
        ("feat: a\nfix: b", "minor", "1.3.0"),
        ("fix: a\nfeat!: b", "major", "2.0.0"),
    ],
)
def test_bump_commits_classification(tmp_path, message, expected_bump, expected_version):
    version_file = _write_version(tmp_path, "1.2.0")
    result = _run_bump(
        ["--version-file", str(version_file), "--commits", message, "--dry-run", "--json"]
    )
    assert result.returncode == 0, result.stderr
    info = json.loads(result.stdout)
    assert info["changed"] is True
    assert info["bump"] == expected_bump
    assert info["next_version"] == expected_version
    assert info["tag"] == f"v{expected_version}"
    assert version_file.read_text(encoding="utf-8").strip() == "1.2.0"


@pytest.mark.parametrize(
    "message",
    ["", "   \n", "chore(release): v1.2.1 [skip ci]"],
)
def test_bump_no_relevant_changes(tmp_path, message):
    version_file = _write_version(tmp_path, "1.2.0")
    result = _run_bump(
        ["--version-file", str(version_file), "--commits", message,
         "--write", "--notes-file", str(tmp_path / "notes.md"), "--json"]
    )
    assert result.returncode == 0, result.stderr
    info = json.loads(result.stdout)
    assert info["changed"] is False
    assert info["bump"] == "none"
    assert info["next_version"] is None
    assert info["tag"] is None
    assert version_file.read_text(encoding="utf-8").strip() == "1.2.0"
    assert not (tmp_path / "notes.md").exists()


def test_bump_dry_run_write_notes_and_grouping(tmp_path):
    version_file = _write_version(tmp_path, "1.2.0")
    commits = (
        "feat(api): adiciona rota\n"
        "fix: corrige erro\n"
        "feat!: remove v1\n\n"
        "BREAKING CHANGE: endpoint /v1 removido\n"
        "perf: otimiza consulta\n"
        "docs: atualiza guia\n"
    )
    notes_path = tmp_path / "notes.md"

    result = _run_bump(
        ["--version-file", str(version_file), "--commits", commits,
         "--dry-run", "--write", "--notes-file", str(notes_path), "--json"]
    )
    assert result.returncode == 0, result.stderr
    info = json.loads(result.stdout)
    assert info["changed"] is True
    assert info["dry_run"] is True
    assert info["written"] is False
    assert info["next_version"] == "2.0.0"
    assert version_file.read_text(encoding="utf-8").strip() == "1.2.0"
    assert not notes_path.exists()

    result = _run_bump(
        ["--version-file", str(version_file), "--commits", commits,
         "--write", "--notes-file", str(notes_path), "--json"]
    )
    assert result.returncode == 0, result.stderr
    info = json.loads(result.stdout)
    assert info["changed"] is True and info["written"] is True
    assert version_file.read_text(encoding="utf-8").strip() == "2.0.0"
    notes = notes_path.read_text(encoding="utf-8")
    assert "### Features" in notes
    assert "### Bug Fixes" in notes
    assert "### Breaking Changes" in notes
    assert "### Performance" in notes
    assert "### Documentation" in notes
    assert "**api:** adiciona rota" in notes
    assert "endpoint /v1 removido" in notes

    result = _run_bump(
        ["--version-file", str(version_file), "--commits", commits, "--print-notes"]
    )
    assert result.returncode == 0, result.stderr
    assert "### Features" in result.stdout
    assert "adiciona rota" in result.stdout


def test_bump_stdin_modes(tmp_path):
    version_file = _write_version(tmp_path, "1.0.0")
    result = _run_bump(
        ["--version-file", str(version_file), "--commits", "-", "--dry-run", "--json"],
        input_text="feat: via flag stdin\n",
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["next_version"] == "1.1.0"

    result = _run_bump(
        ["--version-file", str(version_file), "--dry-run", "--json"],
        input_text="fix: via stdin direto\n",
    )
    assert result.returncode == 0, result.stderr
    info = json.loads(result.stdout)
    assert info["next_version"] == "1.0.1"
    assert info["bump"] == "patch"


def test_bump_invalid_version_fails(tmp_path):
    version_file = _write_version(tmp_path, "1.2")
    result = _run_bump(["--version-file", str(version_file), "--commits", "feat: x"])
    assert result.returncode != 0
    assert "versão inválida" in result.stderr


@pytest.mark.skipif(shutil.which("git") is None, reason="git não disponível")
def test_bump_git_tags_and_base_ref(tmp_path):
    version_file = _write_version(tmp_path, "1.2.0")
    _init_git_repo(tmp_path)
    _commit(tmp_path, "chore: versão inicial", {"VERSION": "1.2.0\n"})
    _git(tmp_path, "tag", "v1.2.0")
    _commit(tmp_path, "feat: recurso novo", {"feature.txt": "x\n"})

    result = _run_bump(["--write", "--json"], cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    info = json.loads(result.stdout)
    assert info["changed"] is True
    assert info["bump"] == "minor"
    assert info["next_version"] == "1.3.0"
    assert info["tag"] == "v1.3.0"
    assert info["previous_tag"] == "v1.2.0"
    assert version_file.read_text(encoding="utf-8").strip() == "1.3.0"
    notes_path = info["notes"]
    assert "### Features" in notes_path

    result = _run_bump(["--base-ref", "v1.2.0", "--dry-run", "--json"], cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    info = json.loads(result.stdout)
    assert info["next_version"] == "1.4.0"
    assert info["range"] == "v1.2.0..HEAD"

    _git(tmp_path, "tag", "v1.3.0")
    _commit(tmp_path, "chore(release): v1.3.0 [skip ci]", {"VERSION": "1.3.0\n"})
    result = _run_bump(["--dry-run", "--json"], cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    info = json.loads(result.stdout)
    assert info["changed"] is False
    assert info["bump"] == "none"


@pytest.mark.skipif(shutil.which("git") is None, reason="git não disponível")
def test_bump_git_initial_release_and_no_tags_history(tmp_path):
    _init_git_repo(tmp_path)
    _commit(tmp_path, "feat: versão inicial", {"VERSION": "1.2.0\n", "app.txt": "x\n"})
    notes_file = tmp_path / "notes.md"

    result = _run_bump(
        ["--write", "--initial-release", "--notes-file", str(notes_file), "--json"],
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    info = json.loads(result.stdout)
    assert info["changed"] is True
    assert info["initial"] is True
    assert info["bump"] == "initial"
    assert info["next_version"] == "1.2.0"
    assert info["tag"] == "v1.2.0"
    assert info["written"] is True
    assert (tmp_path / "VERSION").read_text(encoding="utf-8").strip() == "1.2.0"
    assert notes_file.is_file() and "### Features" in notes_file.read_text(encoding="utf-8")

    # Sem --initial-release e sem tags: analisa histórico e aplica bump normal.
    result = _run_bump(["--dry-run", "--json"], cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    info = json.loads(result.stdout)
    assert info["changed"] is True
    assert info["bump"] == "minor"
    assert info["next_version"] == "1.3.0"


# ---------------------------------------------------------------------------
# GitHub Actions (YAML + conteúdo)
# ---------------------------------------------------------------------------
def _load_yaml(path: Path, text: str):
    if yaml is not None:
        return yaml.safe_load(text)
    # Fallback mínimo: valida indicadores básicos sem parser YAML.
    assert path.suffix in (".yml", ".yaml")
    assert "jobs:" in text
    return None


def test_ci_workflow():
    text = CI_YML.read_text(encoding="utf-8")
    data = _load_yaml(CI_YML, text)
    assert "pull_request" in text and "push" in text
    assert "--require-hashes" in text and "requirements.txt" in text
    assert "pytest -q --disable-warnings" in text
    assert "pytest==9.2.0" in text and "httpx==0.29.0" in text
    assert "sh -n scripts/dockpilot" in text
    assert "3.11" in text
    assert "npm ci" in text and "npm test" in text
    assert "npm run test:e2e" in text
    assert "npx playwright install --with-deps chromium" in text
    assert "package-lock.json" in text
    if data is not None:
        triggers = data.get("on", data.get(True))
        assert isinstance(triggers, dict)
        assert "push" in triggers and "pull_request" in triggers
        assert data.get("permissions", {}).get("contents") == "read"
        jobs = data["jobs"]
        assert "test" in jobs
        matrix = jobs["test"]["strategy"]["matrix"]["python-version"]
        assert "3.11" in [str(v) for v in matrix]
        runs = "\n".join(
            str(step.get("run", ""))
            for step in jobs["test"]["steps"]
            if isinstance(step, dict)
        )
        assert "--require-hashes" in runs
        assert "pytest -q --disable-warnings" in runs
        assert "bash -n install.sh" in runs
        assert "bash -n scripts/dockpilot" in runs

        assert "frontend" in jobs
        frontend_steps = [step for step in jobs["frontend"]["steps"] if isinstance(step, dict)]
        frontend_uses = "\n".join(str(step.get("uses", "")) for step in frontend_steps)
        frontend_runs = "\n".join(str(step.get("run", "")) for step in frontend_steps)
        assert "actions/setup-node@" in frontend_uses
        assert "npm ci" in frontend_runs
        assert "npm test" in frontend_runs

        assert "e2e" in jobs
        assert jobs["e2e"].get("runs-on") == "ubuntu-24.04"
        e2e_steps = [step for step in jobs["e2e"]["steps"] if isinstance(step, dict)]
        e2e_uses = "\n".join(str(step.get("uses", "")) for step in e2e_steps)
        e2e_runs = "\n".join(str(step.get("run", "")) for step in e2e_steps)
        assert "actions/setup-python@" in e2e_uses
        assert "actions/setup-node@" in e2e_uses
        assert "--require-hashes" in e2e_runs
        assert "npm ci" in e2e_runs
        assert "npx playwright install --with-deps chromium" in e2e_runs
        assert "npm run test:e2e" in e2e_runs
        e2e_envs = [step.get("env", {}) for step in e2e_steps]
        assert any("DOCKPILOT_E2E_PYTHON" in env for env in e2e_envs)
        assert "DOCKPILOT_E2E_PYTHON" in text
    assert not re.search(r"gh[pousr]_[A-Za-z0-9]{20,}", text)


def test_auto_release_workflow():
    text = RELEASE_YML.read_text(encoding="utf-8")
    data = _load_yaml(RELEASE_YML, text)
    for needle in (
        "contents: write",
        "fetch-depth: 0",
        "fetch-tags: true",
        "scripts/bump_version.py",
        "--initial-release",
        "--notes-file release-notes.md",
        "VERSION",
        "chore(release):",
        "[skip ci]",
        "git tag -a",
        "git push --atomic",
        "gh release create",
        "--verify-tag",
        "--generate-notes",
        "gh release view",
        "existing_tag",
        "secrets.GITHUB_TOKEN",
        "GH_TOKEN",
        "workflow_dispatch",
        "branches:",
        "main",
        "http.https://github.com/.extraheader",
        "git config --unset-all",
    ):
        assert needle in text, f"conteúdo ausente no auto-release.yml: {needle}"
    if data is not None:
        triggers = data.get("on", data.get(True))
        assert isinstance(triggers, dict)
        assert "workflow_dispatch" in triggers
        assert "main" in triggers["push"]["branches"]
        assert data.get("permissions", {}).get("contents") == "write"
        job = data["jobs"]["release"]
        steps = job["steps"]
        checkout = next(s for s in steps if s.get("uses", "").startswith("actions/checkout"))
        assert checkout["with"]["fetch-depth"] == 0
        assert checkout["with"]["fetch-tags"] is True
        assert "token" in checkout["with"]
        runs = "\n".join(str(step.get("run", "")) for step in steps if isinstance(step, dict))
        assert "python scripts/bump_version.py" in runs
        assert "git tag -a" in runs
        assert "git push --atomic" in runs
        assert "gh release create" in runs
        assert "release-notes.md" in runs
        release_step = next(
            s for s in steps if isinstance(s, dict) and s.get("name") == "Create GitHub Release"
        )
        assert "EXISTING_TAG" in release_step["env"]
        assert "--generate-notes" in release_step["run"]
        cleanup_step = next(
            s for s in steps
            if isinstance(s, dict) and s.get("name") == "Clean up persisted credentials"
        )
        assert cleanup_step.get("if") == "always()"
        assert "http.https://github.com/.extraheader" in cleanup_step["run"]
        envs = [step.get("env", {}) for step in steps if isinstance(step, dict)]
        assert any("GH_TOKEN" in env for env in envs)


# ---------------------------------------------------------------------------
# Documentação
# ---------------------------------------------------------------------------
def test_install_docs_content():
    text = INSTALL_DOC.read_text(encoding="utf-8")
    for needle in (
        "curl", "git clone", "Python", "3.11", "--yes", "--no-path",
        "--with-path", "--no-auto-update", "--auto-update", "--dir", "--help",
        "dockpilot update", "dockpilot stop", "dockpilot status", "--version",
        "PATH", "Auto-update", "Desinstalação", "Solução de problemas",
        "Segurança", "HTTPS", "DOCKPILOT_UPDATE_CHECK=0", "--require-hashes",
        "DOCKPILOT_HOME", "DOCKPILOT_REPO_URL", "DOCKPILOT_AUTO_UPDATE",
    ):
        assert needle in text, f"docs/INSTALL.md não menciona: {needle}"


# ---------------------------------------------------------------------------
# Correções pós-revisão: separadores, base-ref segura, instalador e wrapper
# ---------------------------------------------------------------------------
def test_bump_parse_commits_text_nul_and_record_separators(bump_module):
    nul = bump_module.parse_commits_text(
        "feat(api): primeiro\x00"
        "fix: segundo\n\ncorpo do segundo\n\nBREAKING CHANGE: quebrou\x00"
        "chore(release): v1.0.0 [skip ci]\x00"
    )
    assert [c.subject for c in nul] == [
        "feat(api): primeiro",
        "fix: segundo",
        "chore(release): v1.0.0 [skip ci]",
    ]
    assert nul[0].type == "feat" and nul[0].scope == "api"
    assert "corpo do segundo" in nul[1].body
    assert nul[1].breaking is True
    assert nul[2].is_release_commit is True
    assert bump_module.determine_bump(nul) == "major"

    record = bump_module.parse_commits_text(
        "fix: um\n\nBREAKING CHANGE: quebrou\x1efeat(ui): dois\x1e"
    )
    assert [c.subject for c in record] == ["fix: um", "feat(ui): dois"]
    assert record[0].breaking is True
    assert record[1].type == "feat" and record[1].scope == "ui"


def test_bump_validate_base_ref_rejects_unsafe_format(tmp_path, bump_module):
    for bad in (
        "",
        "   ",
        "-o",
        "--all",
        "-c",
        "v1.2.0..HEAD",
        "..",
        "v1.0.0 HEAD",
        "v1.0.0\nHEAD",
        "v1.0.0\tfim",
    ):
        with pytest.raises(bump_module.BumpError):
            bump_module.validate_base_ref(tmp_path, bad)


@pytest.mark.skipif(shutil.which("git") is None, reason="git não disponível")
def test_bump_validate_base_ref_git_and_cli_injection(tmp_path, bump_module):
    _write_version(tmp_path, "1.2.0")
    _init_git_repo(tmp_path)
    _commit(tmp_path, "chore: inicial", {"VERSION": "1.2.0\n"})
    _git(tmp_path, "tag", "v1.2.0")
    _commit(tmp_path, "feat: novo", {"feature.txt": "x\n"})

    assert bump_module.validate_base_ref(tmp_path, "v1.2.0") == "v1.2.0"
    with pytest.raises(bump_module.BumpError):
        bump_module.validate_base_ref(tmp_path, "nao-existe")

    result = _run_bump(["--base-ref=-o", "--dry-run", "--json"], cwd=tmp_path)
    assert result.returncode != 0
    assert "referência base" in result.stderr
    result = _run_bump(["--base-ref", "v1.2.0..HEAD", "--dry-run", "--json"], cwd=tmp_path)
    assert result.returncode != 0
    assert "referência base inválida" in result.stderr


def _make_fake_install(
    tmp_path: Path,
    *,
    fake_venv_python: str | None = None,
    fingerprint: bool = True,
) -> Path:
    install_dir = tmp_path / "install"
    install_dir.mkdir()
    for name in ("app.py", "run.py", "requirements.txt", "VERSION"):
        shutil.copy2(ROOT / name, install_dir / name)
    scripts_dir = install_dir / "scripts"
    scripts_dir.mkdir()
    shutil.copy2(WRAPPER, scripts_dir / "dockpilot")
    venv_bin = install_dir / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    venv_py = venv_bin / "python"
    venv_py.write_text(
        fake_venv_python if fake_venv_python is not None else "#!/bin/sh\nexit 0\n",
        encoding="utf-8",
    )
    venv_py.chmod(0o755)
    if fingerprint:
        digest = hashlib.sha256(
            (install_dir / "requirements.txt").read_bytes()
        ).hexdigest()
        (install_dir / ".venv" / ".requirements.sha256").write_text(
            digest + "\n", encoding="utf-8"
        )
    return install_dir


def test_install_rerun_preserves_auto_update_and_updates_path_block(tmp_path):
    install_dir = _make_fake_install(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    env = _clean_env(HOME=str(home), PYTHON=sys.executable)

    result = _run(
        [
            "bash", str(INSTALL_SH), "--yes", "--no-path", "--no-auto-update",
            "--dir", str(install_dir),
        ],
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    auto_file = install_dir / ".auto-update"
    assert auto_file.read_text(encoding="utf-8").strip() == "off"

    result = _run(
        ["bash", str(INSTALL_SH), "--yes", "--no-path", "--dir", str(install_dir)],
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert auto_file.read_text(encoding="utf-8").strip() == "off"

    result = _run(
        ["bash", str(INSTALL_SH), "--yes", "--no-path", "--auto-update",
         "--dir", str(install_dir)],
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert auto_file.read_text(encoding="utf-8").strip() == "on"

    result = _run(
        ["bash", str(INSTALL_SH), "--yes", "--no-path", "--dir", str(install_dir)],
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert auto_file.read_text(encoding="utf-8").strip() == "on"

    home_path = tmp_path / "home_path"
    home_path.mkdir()
    env_path = _clean_env(
        HOME=str(home_path),
        PYTHON=sys.executable,
        PATH="/usr/bin:/bin",
    )
    # Bash pode preencher SHELL; vazio exercita o ramo sem SHELL definido.
    env_path["SHELL"] = ""
    bin1 = tmp_path / "bin1"
    env_path["DOCKPILOT_BIN_DIR"] = str(bin1)
    result = _run(
        [
            "bash", str(INSTALL_SH), "--yes", "--with-path", "--no-auto-update",
            "--dir", str(install_dir),
        ],
        cwd=tmp_path,
        env=env_path,
    )
    assert result.returncode == 0, result.stderr
    wrapper1 = bin1 / "dockpilot"
    assert wrapper1.is_file()
    wrapper_text = wrapper1.read_text(encoding="utf-8")
    assert str(install_dir) in wrapper_text
    assert "@INSTALL_DIR@" not in wrapper_text

    rc_file = home_path / ".profile"
    assert rc_file.is_file()
    rc_text = rc_file.read_text(encoding="utf-8")
    assert rc_text.count("# >>> dockpilot PATH >>>") == 1
    assert f"export PATH='{bin1}:$PATH'" in rc_text

    bin2 = tmp_path / "bin2"
    env_path["DOCKPILOT_BIN_DIR"] = str(bin2)
    result = _run(
        [
            "bash", str(INSTALL_SH), "--yes", "--with-path", "--no-auto-update",
            "--dir", str(install_dir),
        ],
        cwd=tmp_path,
        env=env_path,
    )
    assert result.returncode == 0, result.stderr
    rc_text = rc_file.read_text(encoding="utf-8")
    assert rc_text.count("# >>> dockpilot PATH >>>") == 1
    assert rc_text.count("# <<< dockpilot PATH <<<") == 1
    assert f"export PATH='{bin2}:$PATH'" in rc_text
    assert f"export PATH='{bin1}:$PATH'" not in rc_text
    assert (bin2 / "dockpilot").is_file()


def test_install_fingerprint_sha256_and_skip_reinstall(tmp_path):
    log = tmp_path / "venv.log"
    fake_python = (
        "#!/bin/sh\n"
        'printf \'%s\\n\' "$*" >> "$FAKE_VENV_LOG"\n'
        "exit 0\n"
    )
    install_dir = _make_fake_install(
        tmp_path, fake_venv_python=fake_python, fingerprint=False
    )
    home = tmp_path / "home"
    home.mkdir()
    env = _clean_env(
        HOME=str(home),
        PYTHON=sys.executable,
        PATH="/usr/bin:/bin",
        FAKE_VENV_LOG=str(log),
    )
    cmd = [
        "bash", str(INSTALL_SH), "--yes", "--no-path", "--no-auto-update",
        "--dir", str(install_dir),
    ]
    result = _run(cmd, cwd=tmp_path, env=env)
    assert result.returncode == 0, result.stderr
    calls = log.read_text(encoding="utf-8")
    assert "-m pip install" in calls
    assert "--require-hashes" in calls
    assert "requirements.txt" in calls
    fingerprint_file = install_dir / ".venv" / ".requirements.sha256"
    expected = hashlib.sha256(
        (install_dir / "requirements.txt").read_bytes()
    ).hexdigest()
    assert fingerprint_file.read_text(encoding="utf-8").strip() == expected

    log.write_text("", encoding="utf-8")
    result = _run(cmd, cwd=tmp_path, env=env)
    assert result.returncode == 0, result.stderr
    calls = log.read_text(encoding="utf-8")
    assert "pip install" not in calls
    assert "-m pip check" in calls

    log.write_text("", encoding="utf-8")
    with open(install_dir / "requirements.txt", "a", encoding="utf-8") as fh:
        fh.write("\n# alteração de teste\n")
    result = _run(cmd, cwd=tmp_path, env=env)
    assert result.returncode == 0, result.stderr
    assert "-m pip install" in log.read_text(encoding="utf-8")
    expected = hashlib.sha256(
        (install_dir / "requirements.txt").read_bytes()
    ).hexdigest()
    assert fingerprint_file.read_text(encoding="utf-8").strip() == expected


def _make_remote_and_work(
    tmp_path: Path, *, fake_python: str, remote_name: str = "origin"
) -> tuple[Path, Path]:
    origin = tmp_path / "origin.git"
    result = _run(["git", "init", "--bare", "-q", str(origin)], cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    work = tmp_path / "work"
    _init_git_repo(work)
    _git(work, "checkout", "-q", "-b", "main")
    (work / "scripts").mkdir()
    _commit(
        work,
        "chore: versão inicial",
        {
            "app.py": "print('app')\n",
            "run.py": "print('run')\n",
            "requirements.txt": "fastapi==0.1\n",
            "VERSION": "1.2.0\n",
            ".gitignore": ".venv/\n.auto-update\n.update-check\n.update-check.*\n",
            "scripts/dockpilot": WRAPPER.read_text(encoding="utf-8"),
        },
    )
    _git(work, "remote", "add", remote_name, str(origin))
    _git(work, "push", "-q", "-u", remote_name, "main")
    venv_bin = work / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    venv_py = venv_bin / "python"
    venv_py.write_text(fake_python, encoding="utf-8")
    venv_py.chmod(0o755)
    return origin, work


def _clone_other(tmp_path: Path, origin: Path) -> Path:
    other = tmp_path / "other"
    result = _run(
        ["git", "clone", "-q", "-b", "main", str(origin), str(other)], cwd=tmp_path
    )
    assert result.returncode == 0, result.stderr
    _git(other, "config", "user.name", "Test User")
    _git(other, "config", "user.email", "test@example.com")
    return other


@pytest.mark.skipif(shutil.which("git") is None, reason="git não disponível")
def test_wrapper_update_auto_update_dirty_and_timeouts(tmp_path):
    fake_python = (
        "#!/bin/sh\n"
        'if [ "$1" = "-c" ]; then exit 0; fi\n'
        'if [ "$1" = "-m" ]; then exit 0; fi\n'
        'printf \'RUN:%s\\n\' "$*"\n'
    )
    origin, work = _make_remote_and_work(tmp_path, fake_python=fake_python)
    other = _clone_other(tmp_path, origin)
    _commit(other, "feat: versão 1.3.0", {"VERSION": "1.3.0\n"})
    _git(other, "push", "-q", "origin", "main")

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    timeout_log = tmp_path / "timeouts.log"
    fake_timeout = fake_bin / "timeout"
    fake_timeout.write_text(
        "#!/bin/sh\n"
        'printf \'%s\\n\' "$1" >> "$FAKE_TIMEOUT_LOG"\n'
        "shift\n"
        'exec "$@"\n',
        encoding="utf-8",
    )
    fake_timeout.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    env = _clean_env(
        DOCKPILOT_DIR=str(work),
        DOCKPILOT_UPDATE_CHECK="0",
        DOCKPILOT_AUTO_UPDATE="0",
        HOME=str(home),
        PATH=f"{fake_bin}:{os.environ.get('PATH', '')}",
        FAKE_TIMEOUT_LOG=str(timeout_log),
    )

    result = _run(["bash", str(WRAPPER), "update"], cwd=tmp_path, env=env)
    assert result.returncode == 0, result.stderr
    assert "atualizado para" in result.stdout
    assert "1.3.0" in result.stdout
    assert (work / "VERSION").read_text(encoding="utf-8").strip() == "1.3.0"
    assert timeout_log.read_text(encoding="utf-8").splitlines() == ["20"]

    (work / "app.py").write_text("print('local')\n", encoding="utf-8")
    _commit(other, "feat: versão 1.4.0", {"VERSION": "1.4.0\n"})
    _git(other, "push", "-q", "origin", "main")
    result = _run(["bash", str(WRAPPER), "update"], cwd=tmp_path, env=env)
    assert result.returncode != 0
    assert "alterações locais" in result.stderr
    assert (work / "VERSION").read_text(encoding="utf-8").strip() == "1.3.0"
    assert timeout_log.read_text(encoding="utf-8").splitlines() == ["20"]
    _git(work, "checkout", "--", "app.py")

    env_auto = dict(env)
    env_auto["DOCKPILOT_AUTO_UPDATE"] = "1"
    result = _run(["bash", str(WRAPPER), "start"], cwd=tmp_path, env=env_auto)
    assert result.returncode == 0, result.stderr
    assert "atualizado automaticamente" in result.stdout
    assert "RUN:" in result.stdout
    assert (work / "VERSION").read_text(encoding="utf-8").strip() == "1.4.0"
    timeouts = timeout_log.read_text(encoding="utf-8").splitlines()
    assert timeouts[-1] == "15"

    (work / "app.py").write_text("print('local de novo')\n", encoding="utf-8")
    _commit(other, "feat: versão 1.5.0", {"VERSION": "1.5.0\n"})
    _git(other, "push", "-q", "origin", "main")
    before_dirty = timeout_log.read_text(encoding="utf-8")
    result = _run(["bash", str(WRAPPER), "start"], cwd=tmp_path, env=env_auto)
    assert result.returncode == 0, result.stderr
    assert "alterações locais detectadas; auto-update ignorado" in result.stderr
    assert (work / "VERSION").read_text(encoding="utf-8").strip() == "1.4.0"
    assert timeout_log.read_text(encoding="utf-8") == before_dirty
    _git(work, "checkout", "--", "app.py")

    env_override = dict(env)
    env_override["DOCKPILOT_UPDATE_TIMEOUT"] = "7"
    result = _run(["bash", str(WRAPPER), "update"], cwd=tmp_path, env=env_override)
    assert result.returncode == 0, result.stderr
    assert "atualizado para" in result.stdout
    assert (work / "VERSION").read_text(encoding="utf-8").strip() == "1.5.0"
    timeouts = timeout_log.read_text(encoding="utf-8").splitlines()
    assert timeouts[-1] == "7"


def test_wrapper_update_notification_cache_and_fetch(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "app.py").write_text("print('app')\n", encoding="utf-8")
    (work / "run.py").write_text("print('run')\n", encoding="utf-8")
    (work / "VERSION").write_text("1.2.0\n", encoding="utf-8")
    venv_bin = work / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    os.symlink(sys.executable, venv_bin / "python")

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    curl_log = tmp_path / "curl.log"
    fake_curl = fake_bin / "curl"
    fake_curl.write_text(
        "#!/bin/sh\n"
        'printf \'%s\\n\' "$*" >> "$FAKE_CURL_LOG"\n'
        "printf '{\"tag_name\":\"v1.3.0\"}\\n'\n",
        encoding="utf-8",
    )
    fake_curl.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    env = _clean_env(
        DOCKPILOT_DIR=str(work),
        DOCKPILOT_UPDATE_CHECK="1",
        DOCKPILOT_UPDATE_CHECK_TTL="21600",
        DOCKPILOT_UPDATE_CHECK_TIMEOUT="5",
        DOCKPILOT_UPDATE_REPO="owner/repo",
        DOCKPILOT_AUTO_UPDATE="0",
        HOME=str(home),
        PATH=f"{fake_bin}:{os.environ.get('PATH', '')}",
        FAKE_CURL_LOG=str(curl_log),
    )

    result = _run(["bash", str(WRAPPER), "status"], cwd=tmp_path, env=env)
    assert result.returncode == 0, result.stderr
    assert "nova versão disponível: v1.3.0" in result.stderr
    cache_file = work / ".update-check"
    lines = cache_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert int(lines[0]) > 0 and int(lines[0]) <= int(time.time()) + 5
    assert lines[1] == "1.3.0"
    curl_calls = curl_log.read_text(encoding="utf-8").splitlines()
    assert len(curl_calls) == 1
    assert "api.github.com/repos/owner/repo/releases/latest" in curl_calls[0]

    result = _run(["bash", str(WRAPPER), "status"], cwd=tmp_path, env=env)
    assert result.returncode == 0, result.stderr
    assert "nova versão disponível: v1.3.0" in result.stderr
    assert len(curl_log.read_text(encoding="utf-8").splitlines()) == 1

    cache_file.unlink()
    env_off = dict(env)
    env_off["DOCKPILOT_UPDATE_CHECK"] = "0"
    result = _run(["bash", str(WRAPPER), "status"], cwd=tmp_path, env=env_off)
    assert result.returncode == 0, result.stderr
    assert "nova versão disponível" not in result.stderr
    assert len(curl_log.read_text(encoding="utf-8").splitlines()) == 1
    assert not cache_file.exists()

    cache_file.write_text("1\n1.2.5\n", encoding="utf-8")
    result = _run(["bash", str(WRAPPER), "status"], cwd=tmp_path, env=env)
    assert result.returncode == 0, result.stderr
    assert "nova versão disponível: v1.3.0" in result.stderr
    assert len(curl_log.read_text(encoding="utf-8").splitlines()) == 2
    assert cache_file.read_text(encoding="utf-8").splitlines()[1] == "1.3.0"

    cache_file.unlink()
    env_bad_repo = dict(env)
    env_bad_repo["DOCKPILOT_UPDATE_REPO"] = "evil/../../x"
    result = _run(["bash", str(WRAPPER), "status"], cwd=tmp_path, env=env_bad_repo)
    assert result.returncode == 0, result.stderr
    calls = curl_log.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 3
    assert "api.github.com/repos/lalaio1/dockpilot/releases/latest" in calls[-1]
    assert "evil" not in calls[-1]


# ---------------------------------------------------------------------------
# Regressões: existing_tag, HOME/venv no instalador e reparo no wrapper
# ---------------------------------------------------------------------------
@pytest.mark.skipif(shutil.which("git") is None, reason="git não disponível")
def test_bump_reports_existing_tag_in_json_and_text(tmp_path):
    _init_git_repo(tmp_path)
    _commit(tmp_path, "feat: inicial", {"VERSION": "1.2.0\n", "app.txt": "x\n"})
    _git(tmp_path, "tag", "v1.2.0")
    _commit(tmp_path, "feat: próximo", {"app.txt": "y\n"})
    branch = _git(tmp_path, "branch", "--show-current")
    _git(tmp_path, "checkout", "-q", "-b", "outra")
    _commit(tmp_path, "feat: tag inalcançável", {"outra.txt": "z\n"})
    _git(tmp_path, "tag", "v1.3.0")
    _git(tmp_path, "checkout", "-q", branch)

    result = _run_bump(["--dry-run", "--json"], cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    info = json.loads(result.stdout)
    assert info["changed"] is False
    assert info["bump"] == "none"
    assert info["next_version"] is None
    assert info["tag"] is None
    assert info["existing_tag"] == "v1.3.0"
    assert "tag v1.3.0 já existe" in info["skipped_reason"]

    result = _run_bump(["--dry-run"], cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert "existing_tag=v1.3.0" in lines
    assert "changed=false" in lines


@pytest.mark.skipif(shutil.which("git") is None, reason="git não disponível")
def test_bump_initial_release_existing_tag_field_and_collision(tmp_path):
    _init_git_repo(tmp_path)
    _commit(tmp_path, "feat: inicial", {"VERSION": "1.2.0\n", "app.txt": "x\n"})

    result = _run_bump(["--initial-release", "--dry-run", "--json"], cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    info = json.loads(result.stdout)
    assert info["changed"] is True
    assert info["initial"] is True
    assert info["tag"] == "v1.2.0"
    assert info["existing_tag"] is None

    result = _run_bump(["--initial-release", "--dry-run"], cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "existing_tag=" in result.stdout.splitlines()

    branch = _git(tmp_path, "branch", "--show-current")
    _git(tmp_path, "checkout", "-q", "-b", "outra")
    _commit(tmp_path, "chore: tag fora do branch", {"outra.txt": "y\n"})
    _git(tmp_path, "tag", "v1.2.0")
    _git(tmp_path, "checkout", "-q", branch)

    result = _run_bump(["--initial-release", "--dry-run", "--json"], cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    info = json.loads(result.stdout)
    assert info["changed"] is False
    assert info["initial"] is False
    assert info["next_version"] is None
    assert info["tag"] is None
    assert info["existing_tag"] == "v1.2.0"
    assert info["bump"] == "none"
    assert "tag v1.2.0 já existe" in info["skipped_reason"]

    result = _run_bump(["--initial-release", "--dry-run"], cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert "existing_tag=v1.2.0" in lines
    assert "changed=false" in lines


def test_auto_release_workflow_uses_existing_tag_and_rerun_fallback():
    text = RELEASE_YML.read_text(encoding="utf-8")
    for needle in (
        'existing_tag="$(python -c \'import json; print(json.load(open("release-info.json")).get("existing_tag") or "")\')"',
        'existing_tag="${existing_tag:-$tag}"',
        '_head_tag="$(git describe --tags --exact-match HEAD 2>/dev/null || true)"',
        'case "$_head_tag" in',
        "steps.version.outputs.existing_tag != ''",
        'if [ -n "$EXISTING_TAG" ]; then',
        'tag="$EXISTING_TAG"',
        'echo "existing_tag=$existing_tag"',
        '} >> "$GITHUB_OUTPUT"',
    ):
        assert needle in text, f"conteúdo ausente no auto-release.yml: {needle}"


def _make_venv_bootstrapping_python(tmp_path: Path, *, log: Path | None = None) -> Path:
    wrapper = tmp_path / "python-venv-bootstrap"
    log_line = f"printf '%s\\n' \"$*\" >> {shlex.quote(str(log))}\n" if log else ""
    wrapper.write_text(
        "#!/bin/sh\n"
        f"REAL_PY={shlex.quote(sys.executable)}\n"
        'if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then\n'
        f"{log_line}"
        '  for _arg in "$@"; do _target="$_arg"; done\n'
        '  rm -rf "$_target"\n'
        '  mkdir -p "$_target/bin"\n'
        '  cat > "$_target/bin/python" <<\'PY\'\n'
        "#!/bin/sh\n"
        "exit 0\n"
        "PY\n"
        '  chmod 755 "$_target/bin/python"\n'
        '  "$REAL_PY" - "$_target/../requirements.txt" "$_target/.requirements.sha256" <<\'PY\'\n'
        "import hashlib, sys\n"
        "from pathlib import Path\n"
        "digest = hashlib.sha256(Path(sys.argv[1]).read_bytes()).hexdigest()\n"
        'Path(sys.argv[2]).write_text(digest + "\\n", encoding="utf-8")\n'
        "PY\n"
        "  exit 0\n"
        "fi\n"
        'exec "$REAL_PY" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return wrapper


def _make_fake_python_for_wrapper(tmp_path: Path, venv_log: Path, pip_log: Path) -> Path:
    wrapper = tmp_path / "wrapper-python"
    wrapper.write_text(
        "#!/bin/sh\n"
        f"REAL_PY={shlex.quote(sys.executable)}\n"
        'if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then\n'
        f"  printf '%s\\n' \"$*\" >> {shlex.quote(str(venv_log))}\n"
        '  for _arg in "$@"; do _target="$_arg"; done\n'
        '  rm -rf "$_target"\n'
        '  mkdir -p "$_target/bin"\n'
        '  cat > "$_target/bin/python" <<\'PY\'\n'
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >> {shlex.quote(str(pip_log))}\n"
        "exit 0\n"
        "PY\n"
        '  chmod 755 "$_target/bin/python"\n'
        "  exit 0\n"
        "fi\n"
        'exec "$REAL_PY" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return wrapper


def test_install_without_home_absolute_dir_no_path_and_clear_error(tmp_path):
    install_dir = _make_fake_install(tmp_path)
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    fake_getent = fake_bin / "getent"
    fake_getent.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    fake_getent.chmod(0o755)
    env = _clean_env(
        PYTHON=sys.executable,
        PATH=f"{fake_bin}:{os.environ.get('PATH', '')}",
    )
    env.pop("HOME", None)

    result = _run(
        [
            "bash", str(INSTALL_SH), "--yes", "--no-path", "--no-auto-update",
            "--dir", str(install_dir),
        ],
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert "DockPilot instalado com sucesso!" in result.stdout

    standalone = tmp_path / "install-standalone.sh"
    shutil.copy2(INSTALL_SH, standalone)
    result = _run(
        ["bash", str(standalone), "--yes", "--no-path", "--no-auto-update"],
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode != 0
    assert "HOME não está definido" in result.stderr
    assert "--dir" in result.stderr


@pytest.mark.parametrize("kind", ["broken-symlink", "regular-file", "incomplete-dir"])
def test_install_repairs_invalid_venv(tmp_path, kind):
    install_dir = _make_fake_install(tmp_path)
    venv_dir = install_dir / ".venv"
    if kind == "broken-symlink":
        shutil.rmtree(venv_dir)
        os.symlink(tmp_path / "venv-inexistente", venv_dir)
    elif kind == "regular-file":
        shutil.rmtree(venv_dir)
        venv_dir.write_text("não é diretório", encoding="utf-8")
    else:
        shutil.rmtree(venv_dir)
        venv_dir.mkdir()
        (venv_dir / "parcial.txt").write_text("x\n", encoding="utf-8")

    venv_log = tmp_path / "venv.log"
    wrapper = _make_venv_bootstrapping_python(tmp_path, log=venv_log)
    home = tmp_path / "home"
    home.mkdir()
    env = _clean_env(
        HOME=str(home),
        PYTHON=str(wrapper),
        PATH="/usr/bin:/bin",
    )
    result = _run(
        [
            "bash", str(INSTALL_SH), "--yes", "--no-path", "--no-auto-update",
            "--dir", str(install_dir),
        ],
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert (venv_dir / "bin" / "python").is_file()
    assert (venv_dir / ".requirements.sha256").is_file()
    calls = venv_log.read_text(encoding="utf-8")
    if kind == "broken-symlink":
        assert "--clear" not in calls
        assert "Removendo symlink quebrado" in result.stdout
    elif kind == "regular-file":
        assert "--clear" not in calls
        assert "Removendo arquivo inválido" in result.stdout
    else:
        assert "--clear" in calls
        assert "Recriando ambiente virtual incompleto" in result.stdout


@pytest.mark.skipif(shutil.which("git") is None, reason="git não disponível")
@pytest.mark.parametrize("kind", ["broken-symlink", "regular-file", "incomplete-dir"])
def test_wrapper_sync_deps_repairs_invalid_venv_after_update(tmp_path, kind):
    origin, work = _make_remote_and_work(tmp_path, fake_python="#!/bin/sh\nexit 0\n")
    other = _clone_other(tmp_path, origin)
    _commit(
        other,
        "fix: atualiza dependências",
        {"requirements.txt": "fastapi==0.2\n", "VERSION": "1.3.0\n"},
    )
    _git(other, "push", "-q", "origin", "main")

    venv_dir = work / ".venv"
    if kind == "broken-symlink":
        shutil.rmtree(venv_dir)
        os.symlink(tmp_path / "venv-inexistente", venv_dir)
    elif kind == "regular-file":
        shutil.rmtree(venv_dir)
        venv_dir.write_text("não é diretório", encoding="utf-8")
    else:
        shutil.rmtree(venv_dir)
        venv_dir.mkdir()

    venv_log = tmp_path / "venv.log"
    pip_log = tmp_path / "pip.log"
    python_wrapper = _make_fake_python_for_wrapper(tmp_path, venv_log, pip_log)
    home = tmp_path / "home"
    home.mkdir()
    env = _clean_env(
        DOCKPILOT_DIR=str(work),
        DOCKPILOT_PYTHON=str(python_wrapper),
        DOCKPILOT_UPDATE_CHECK="0",
        DOCKPILOT_AUTO_UPDATE="0",
        HOME=str(home),
    )
    result = _run(["bash", str(WRAPPER), "update"], cwd=tmp_path, env=env)
    assert result.returncode == 0, result.stderr
    assert (work / "VERSION").read_text(encoding="utf-8").strip() == "1.3.0"
    assert "requirements.txt mudou; atualizando dependências" in result.stdout
    assert (venv_dir / "bin" / "python").is_file()
    venv_calls = venv_log.read_text(encoding="utf-8").splitlines()
    assert len(venv_calls) == 1
    if kind == "broken-symlink":
        assert "--clear" not in venv_calls[0]
        assert "removendo symlink quebrado" in result.stderr
    elif kind == "regular-file":
        assert "--clear" not in venv_calls[0]
        assert "removendo arquivo inválido" in result.stderr
    else:
        assert "--clear" in venv_calls[0]
        assert "recriando ambiente .venv incompleto" in result.stderr
    pip_calls = pip_log.read_text(encoding="utf-8").splitlines()
    assert len(pip_calls) == 1
    assert "-m pip install" in pip_calls[0]
    assert "--require-hashes" in pip_calls[0]


@pytest.mark.skipif(shutil.which("git") is None, reason="git não disponível")
@pytest.mark.parametrize("args", [["start", "--stop"], ["--stop"]])
def test_wrapper_start_stop_skips_auto_update_and_release_check(tmp_path, args):
    fake_python = "#!/bin/sh\nprintf 'RUN:%s\\n' \"$*\"\n"
    origin, work = _make_remote_and_work(tmp_path, fake_python=fake_python)
    other = _clone_other(tmp_path, origin)
    _commit(other, "feat: versão 1.3.0", {"VERSION": "1.3.0\n"})
    _git(other, "push", "-q", "origin", "main")

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    curl_log = tmp_path / "curl.log"
    fake_curl = fake_bin / "curl"
    fake_curl.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >> {shlex.quote(str(curl_log))}\n"
        "printf '{\"tag_name\":\"v9.9.9\"}\\n'\n",
        encoding="utf-8",
    )
    fake_curl.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    env = _clean_env(
        DOCKPILOT_DIR=str(work),
        DOCKPILOT_AUTO_UPDATE="1",
        DOCKPILOT_UPDATE_CHECK="1",
        DOCKPILOT_UPDATE_REPO="owner/repo",
        HOME=str(home),
        PATH=f"{fake_bin}:{os.environ.get('PATH', '')}",
    )
    result = _run(["bash", str(WRAPPER), *args], cwd=tmp_path, env=env)
    assert result.returncode == 0, result.stderr
    assert "RUN:" in result.stdout and "--stop" in result.stdout
    assert (work / "VERSION").read_text(encoding="utf-8").strip() == "1.2.0"
    assert "atualizado automaticamente" not in result.stdout
    assert not curl_log.exists()


def test_wrapper_valid_version_requires_exact_semver():
    text = WRAPPER.read_text(encoding="utf-8")
    start = text.index("_valid_version() {")
    end = text.index("\n}\n", start) + len("\n}\n")
    snippet = text[start:end] + '\n_valid_version "$1"\n'
    for version in ("0.0.0", "1.2.3", "10.20.30"):
        result = _run(["sh", "-c", snippet, "sh", version])
        assert result.returncode == 0, f"versão válida rejeitada: {version!r}"
    for version in (
        "", "1", "1.2", "1.2.3.4", "1.2.", ".1.2", "1..2",
        "v1.2.3", "1.2.3-rc1", " 1.2.3", "1.2.3 ", "1.2.x",
    ):
        result = _run(["sh", "-c", snippet, "sh", version])
        assert result.returncode != 0, f"versão inválida aceita: {version!r}"


@pytest.mark.skipif(shutil.which("git") is None, reason="git não disponível")
def test_wrapper_auto_update_uses_tracking_upstream_remote(tmp_path):
    fake_python = "#!/bin/sh\nprintf 'RUN:%s\\n' \"$*\"\n"
    origin, work = _make_remote_and_work(
        tmp_path, fake_python=fake_python, remote_name="upstream"
    )
    other = _clone_other(tmp_path, origin)
    _commit(other, "feat: versão 1.3.0", {"VERSION": "1.3.0\n"})
    _git(other, "push", "-q", "origin", "main")
    home = tmp_path / "home"
    home.mkdir()
    env = _clean_env(
        DOCKPILOT_DIR=str(work),
        DOCKPILOT_AUTO_UPDATE="1",
        DOCKPILOT_UPDATE_CHECK="0",
        HOME=str(home),
    )
    result = _run(["bash", str(WRAPPER), "start"], cwd=tmp_path, env=env)
    assert result.returncode == 0, result.stderr
    assert "atualizado automaticamente" in result.stdout
    assert (work / "VERSION").read_text(encoding="utf-8").strip() == "1.3.0"
    assert "RUN:" in result.stdout


@pytest.mark.parametrize("shell", ["sh", "bash"])
def test_wrapper_without_command_defaults_to_start(tmp_path, shell):
    work = tmp_path / "work"
    work.mkdir()
    (work / "app.py").write_text("print('app')\n", encoding="utf-8")
    (work / "run.py").write_text("print('run')\n", encoding="utf-8")
    (work / "requirements.txt").write_text("fastapi==0.1\n", encoding="utf-8")
    (work / "VERSION").write_text("1.2.3\n", encoding="utf-8")
    venv_bin = work / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    fake_python = venv_bin / "python"
    fake_python.write_text(
        "#!/bin/sh\nprintf 'ARGS:%s\\n' \"$*\"\n", encoding="utf-8"
    )
    fake_python.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    env = _clean_env(
        DOCKPILOT_DIR=str(work),
        DOCKPILOT_AUTO_UPDATE="0",
        DOCKPILOT_UPDATE_CHECK="0",
        HOME=str(home),
    )

    result = _run([shell, str(WRAPPER)], cwd=tmp_path, env=env)
    assert result.returncode == 0, result.stderr
    assert "can't shift" not in result.stderr
    assert "ARGS:" in result.stdout
    assert "run.py" in result.stdout
