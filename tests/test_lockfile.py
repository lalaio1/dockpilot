from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
REQUIREMENTS = PROJECT_ROOT / "requirements.txt"
RUN_SH = PROJECT_ROOT / "run.sh"

EXPECTED_PACKAGES = {
    "fastapi": "0.169.1",
    "starlette": "1.11.2",
    "pydantic": "2.14.4",
    "pydantic-core": "2.50.5",
    "annotated-types": "0.8.0",
    "annotated-doc": "0.0.7",
    "typing-extensions": "4.16.0",
    "typing-inspection": "0.4.5",
    "anyio": "4.16.0",
    "exceptiongroup": "1.3.0",
    "idna": "3.22",
    "opentelemetry-api": "1.46.2",
    "uvicorn": "0.58.0",
    "click": "8.5.1",
    "h11": "0.16.0",
    "httptools": "0.9.0",
    "python-dotenv": "1.2.5",
    "pyyaml": "6.0.5",
    "uvloop": "0.24.0",
    "watchfiles": "1.3.0",
    "websockets": "17.4",
    "pywinpty": "3.1.2",
}

PACKAGE_RE = re.compile(
    r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)==(?P<version>[A-Za-z0-9][A-Za-z0-9._-]*)$"
)
HASH_RE = re.compile(r"^--hash=sha256:[0-9a-f]{64}$")


def _logical_lines(text: str) -> list[str]:
    logical: list[str] = []
    buffer = ""
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            assert buffer == "", f"comentário/linha vazia no meio de continuação: {raw!r}"
            continue
        if raw.rstrip().endswith("\\"):
            buffer += raw.rstrip()[:-1].strip() + " "
            continue
        buffer += stripped
        logical.append(buffer.strip())
        buffer = ""
    assert buffer == "", "última linha termina com continuação sem próxima linha"
    return logical


def _parse_requirements() -> list[dict]:
    parsed = []
    for line in _logical_lines(REQUIREMENTS.read_text(encoding="utf-8")):
        head, sep, hash_part = line.partition(" --hash=")
        assert sep == " --hash=", f"linha sem hashes: {line!r}"
        spec, _, marker = head.partition(";")
        spec = spec.strip()
        marker = marker.strip()
        match = PACKAGE_RE.fullmatch(spec)
        assert match, f"pacote não fixado com == exato: {spec!r}"
        tokens = ("--hash=" + hash_part).split()
        for token in tokens:
            assert HASH_RE.fullmatch(token), f"hash inválido: {token!r}"
        parsed.append(
            {
                "name": match.group("name").lower(),
                "version": match.group("version"),
                "marker": marker,
                "hashes": tokens,
            }
        )
    return parsed


def test_requirements_are_exact_and_hash_locked():
    text = REQUIREMENTS.read_text(encoding="utf-8")
    allow_comments = "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )
    for forbidden in (
        "--index-url",
        "--extra-index-url",
        "--trusted-host",
        "--find-links",
        "--pre",
        "git+",
        "http://",
        "https://",
        " -e ",
        "-e ",
    ):
        assert forbidden not in allow_comments, forbidden
    for token in (">=", "<=", "~=", "==*", "==.*"):
        assert token not in allow_comments, token

    packages = _parse_requirements()
    by_name = {pkg["name"]: pkg for pkg in packages}
    assert len(packages) == len(by_name) == 22
    assert set(by_name) == set(EXPECTED_PACKAGES)
    for name, version in EXPECTED_PACKAGES.items():
        entry = by_name[name]
        assert entry["version"] == version, name
        assert len(entry["hashes"]) >= 2, name
        assert len(entry["hashes"]) == len(set(entry["hashes"])), name

    total_hashes = sum(len(pkg["hashes"]) for pkg in packages)
    assert total_hashes == 622

    markers = {name: pkg["marker"] for name, pkg in by_name.items() if pkg["marker"]}
    assert set(markers) == {"exceptiongroup", "uvloop", "pywinpty"}
    assert markers["exceptiongroup"] == 'python_version < "3.11"'
    assert "sys_platform != \"win32\"" in markers["uvloop"]
    assert "sys_platform != \"cygwin\"" in markers["uvloop"]
    assert "platform_python_implementation != \"PyPy\"" in markers["uvloop"]
    assert markers["pywinpty"] == 'sys_platform == "win32"'
    assert len(by_name["pywinpty"]["hashes"]) == 17


@pytest.mark.skipif(os.name == "nt", reason="run.sh/bash são do Linux/POSIX")
def test_launchers_install_with_hashes_and_run_sh_delegates_to_run_py():
    run_py = (PROJECT_ROOT / "run.py").read_text(encoding="utf-8")
    assert "--require-hashes" in run_py
    assert '"pip"' in run_py and '"install"' in run_py
    assert "--upgrade pip" not in run_py
    assert "pip install --upgrade" not in run_py
    assert "--trusted-host" not in run_py
    assert "--index-url" not in run_py
    assert "requirements.txt" in run_py

    text = RUN_SH.read_text(encoding="utf-8")
    assert os.access(RUN_SH, os.X_OK), "run.sh deve ser executável"
    assert "\r\n" not in text
    assert "run.py" in text
    assert "exec " in text
    assert "pip install" not in text
    assert "requirements.txt" not in text
    assert "--require-hashes" not in text

    check = subprocess.run(
        ["bash", "-n", str(RUN_SH)], capture_output=True, text=True, timeout=20
    )
    assert check.returncode == 0, check.stderr


@pytest.mark.skipif(os.name == "nt", reason="run.sh/POSIX")
def test_run_sh_delegates_to_run_py_and_rejects_old_python(tmp_path):
    log = tmp_path / "fake-py.log"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "python3"
    fake.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-c" ]; then exit 0; fi\n'
        'printf "%s\\n" "$@" > "$FAKE_PY_LOG"\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    env = os.environ.copy()
    env.pop("PYTHON", None)
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    env["FAKE_PY_LOG"] = str(log)
    result = subprocess.run(
        [str(RUN_SH), "--help"], cwd=PROJECT_ROOT, env=env, capture_output=True, text=True, timeout=20
    )
    assert result.returncode == 0, result.stderr
    lines = log.read_text(encoding="utf-8").splitlines()
    assert lines == [str(PROJECT_ROOT / "run.py"), "--help"]

    old = bin_dir / "python3"
    old.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    old.chmod(0o755)
    old_fallback = bin_dir / "python"
    old_fallback.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    old_fallback.chmod(0o755)
    rejected = subprocess.run(
        [str(RUN_SH), "--help"], cwd=PROJECT_ROOT, env=env, capture_output=True, text=True, timeout=20
    )
    assert rejected.returncode == 1
    assert "Python 3.11 ou superior" in rejected.stderr
