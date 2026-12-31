"""Testes estáticos de contratos UI x backend nas páginas do frontend."""

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_editor_extra_args_ui_matches_backend_contract():
    templates = _read("static/js/pages/editor-templates.js")
    editor = _read("static/js/pages/editor.js")

    assert "--hostname app --label ambiente=dev" not in templates
    assert "podem sobrescrever opções configuradas acima" not in templates
    assert "ex.: --add-host api.local:10.0.0.5" in templates
    assert "--add-host host:ip" in templates
    assert "--add-host=host:ip" in templates

    assert "const MAX_EXTRA_ARGS = 64;" in editor
    assert "const MAX_EXTRA_ARG_LENGTH = 512;" in editor
    assert "function extraArgsProblem(tokens)" in editor
    assert "function setArgsFieldError(el, message = \"\")" in editor
    assert 'token.startsWith("--add-host=")' in editor
    assert 'token === "--add-host"' in editor
    assert 'const name = token.split("=")[0];' in editor
    assert '|| hasPythonWhitespace(value)' in editor
    assert 'value.includes(":")' in editor
    assert 'extraArgsProblem(s.extra_args || [])' in editor
    assert 'fail(extraProblem, "advanced", "spec.extra_args")' in editor
    assert 'setArgsFieldError(el, semantic)' in editor
    assert 'setArgsFieldError(el, error.message)' in editor
    assert 'error.focusPath === "spec.extra_args"' in editor
    assert 'text.includes("argumento extra")' in editor


def test_frontend_python_whitespace_contract():
    utils = _read("static/js/utils.js")
    editor = _read("static/js/pages/editor.js")
    images = _read("static/js/pages/images.js")
    host_terminal = _read("static/js/components/host-terminal.js")

    match = re.search(r"const PY_WHITESPACE_RE =\s*(/[^;]+/);", utils)
    assert match, "constante PY_WHITESPACE_RE não encontrada"
    pattern = match.group(1)
    assert r"\u0085" in pattern
    assert r"\u001c-\u0020" in pattern
    assert r"\s" not in pattern
    assert r"\ufeff" not in pattern
    assert "export function hasPythonWhitespace(value)" in utils

    assert "hasPythonWhitespace," in editor
    assert "|| hasPythonWhitespace(value)" in editor
    assert "if (hasPythonWhitespace(s.image))" in editor
    assert "/\\s/.test(value)" not in editor
    assert "/\\s/.test(s.image)" not in editor

    assert "hasPythonWhitespace," in images
    assert "hasPythonWhitespace(form.tag)" in images
    assert "hasPythonWhitespace(host)" in images
    assert "hasPythonWhitespace(ref)" in images
    assert "/\\s/.test(form.tag)" not in images
    assert "/\\s/.test(host)" not in images
    assert "/\\s/.test(ref)" not in images

    assert "hasPythonWhitespace" in host_terminal
    assert "hasPythonWhitespace(text)" in host_terminal
    assert "/\\s/.test(text)" not in host_terminal


def test_containers_bulk_chunks_at_64_and_aggregates_results():
    containers = _read("static/js/pages/containers.js")
    api_js = _read("static/js/api.js")

    assert "const BULK_CHUNK_SIZE = 64;" in containers
    assert "for (let offset = 0; offset < names.length; offset += BULK_CHUNK_SIZE)" in containers
    assert "const batch = names.slice(offset, offset + BULK_CHUNK_SIZE);" in containers
    assert "await api.containers.bulk(batch, action)" in containers
    assert "api.containers.bulk(names, action)" not in containers
    assert "selected.delete(item.name)" in containers
    assert "requestError = error;" in containers
    assert "let requestError = null;" in containers
    assert "const failed = results.filter((r) => !r.ok);" in containers
    assert "const succeeded = results.length - failed.length;" in containers
    assert "requestError && !results.length" in containers
    assert "sem confirmação" in containers
    assert "container(s) processado(s) com sucesso." in containers
    assert "bulk: (names, action) => request(\"/api/containers/bulk\", { method: \"POST\", body: { names, action } })," in api_js


def test_volumes_create_modal_restricts_driver_to_local():
    volumes = _read("static/js/pages/volumes.js")

    assert '<select id="vol-driver" class="select mono" disabled' in volumes
    assert '<option value="local" selected>local</option>' in volumes
    assert "vol-driver-list" not in volumes
    assert "<datalist" not in volumes
    assert "plugins instalados" not in volumes
    assert "apenas com o driver <code>local</code>" in volumes
    assert 'driver: $m("#vol-driver").value.trim() || "local",' in volumes
