from __future__ import annotations

import json
import re
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from docker_admin import config
from docker_admin.api import images as images_api
from docker_admin.docker_client import (
    DockerClient,
    DockerError,
    RunResult,
    _build_args,
)
from docker_admin.main import create_app
from docker_admin.models import (
    ImageBuildPayload,
    MAX_ENV_VALUE,
    MAX_LABEL_ITEMS,
    MAX_LABEL_KEY,
    MAX_LABEL_VALUE,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
AUTH_ENV_KEYS = ("DOCKPILOT_AUTH", "DOCKPILOT_AUTH_USER", "DOCKPILOT_AUTH_PASSWORD")


@pytest.fixture(autouse=True)
def clean_auth_env(monkeypatch):
    for key in AUTH_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


def _read(relative: str) -> str:
    return (PROJECT_ROOT / relative).read_text(encoding="utf-8")


def _script(tmp_path, name, body):
    path = tmp_path / name
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _events(body: bytes):
    items = []
    event = None
    data_lines = []
    for raw in body.decode("utf-8").splitlines():
        if not raw:
            if event is not None:
                items.append((event, json.loads("\n".join(data_lines))))
            event = None
            data_lines = []
            continue
        if raw.startswith(":"):
            continue
        if raw.startswith("event:"):
            event = raw.split(":", 1)[1].strip()
        elif raw.startswith("data:"):
            data_lines.append(raw.split(":", 1)[1].strip())
    if event is not None:
        items.append((event, json.loads("\n".join(data_lines))))
    return items


class _FakeBuildDocker:
    def __init__(self):
        self.calls = []

    def build_image(self, tag, context, **kwargs):
        self.calls.append((tag, context, kwargs))
        return {
            "ok": True,
            "message": f"Imagem '{tag}' construída com sucesso.",
            "output": "",
            "truncated": False,
        }


def test_image_build_payload_defaults_and_legacy_shape():
    payload = ImageBuildPayload(tag=" app:1 ", context=" /tmp ")
    assert payload.tag == "app:1"
    assert payload.context == "/tmp"
    assert payload.dockerfile == ""
    assert payload.build_args == {}
    assert payload.no_cache is False
    assert payload.platform == ""
    assert payload.target == ""
    assert payload.labels == {}
    assert payload.pull is False
    assert payload.network == ""
    assert payload.extra_hosts == []
    assert payload.cache_from == []
    assert payload.cache_to == ""
    assert payload.no_cache_filter == ""

    full = ImageBuildPayload(
        tag="app:1",
        context="/tmp",
        dockerfile=" Dockerfile ",
        build_args={" A ": " 1 "},
        no_cache=True,
        platform="linux/amd64",
        target=" runtime ",
        labels={" org.example.a ": "1"},
        pull=True,
        network=" host ",
        extra_hosts="api.local:10.0.0.5\n\napi.local:10.0.0.5\ndb:10.0.0.2",
        cache_from="app/cache:1\napp/cache:1\napp/cache:2",
        cache_to=" type=inline ",
        no_cache_filter=" builder ",
    )
    assert full.dockerfile == "Dockerfile"
    assert full.build_args == {"A": " 1 "}
    assert full.labels == {"org.example.a": "1"}
    assert full.target == "runtime"
    assert full.network == "host"
    assert full.extra_hosts == ["api.local:10.0.0.5", "db:10.0.0.2"]
    assert full.cache_from == ["app/cache:1", "app/cache:2"]
    assert full.cache_to == "type=inline"
    assert full.no_cache_filter == "builder"

    # Campos ausentes no JSON legado continuam aceitos com os defaults.
    legacy = ImageBuildPayload.model_validate(
        {"tag": "app:1", "context": "/tmp", "build_args": {"A": "1"}, "no_cache": True}
    )
    assert legacy.target == "" and legacy.labels == {} and legacy.pull is False
    assert legacy.extra_hosts == [] and legacy.cache_from == []
    assert legacy.cache_to == "" and legacy.no_cache_filter == ""


def test_image_build_payload_rejects_invalid_new_fields():
    def invalid(**kwargs):
        with pytest.raises(ValidationError):
            ImageBuildPayload(tag="app:1", context="/tmp", **kwargs)

    # --target / --no-cache-filter
    for bad in ("-bad", "a b", "a/b", "a\nb", "x" * 129, "ação"):
        invalid(target=bad)
        invalid(no_cache_filter=bad)

    # --network
    for bad in ("-bad", "a b", "a/b", "x" * 129, "a\nb"):
        invalid(network=bad)

    # --cache-to
    for bad in ("-bad", "a b", "type=inline;rm", "x" * 513, "a\nb"):
        invalid(cache_to=bad)

    # --label
    for bad_labels in (
        {"": "x"},
        {"a=b": "x"},
        {"k" * (MAX_LABEL_KEY + 1): "x"},
        {"a": "x" * (MAX_LABEL_VALUE + 1)},
        {"a": "x\ny"},
        {"a\nb": "x"},
        {f"k{i}": "v" for i in range(MAX_LABEL_ITEMS + 1)},
        ["a=b"],
    ):
        invalid(labels=bad_labels)

    # --build-arg
    for bad_args in (
        {"": "x"},
        {"A=B": "x"},
        {"k" * 257: "x"},
        {"A": "x" * (MAX_ENV_VALUE + 1)},
        {"A": "x\ny"},
        ["A=1"],
        {f"K{i}": "v" for i in range(129)},
    ):
        invalid(build_args=bad_args)

    # --add-host
    for bad_hosts in (
        ["sem-ip"],
        ["-host:1.2.3.4"],
        ["host:1.2.3.4 extra:2.3.4.5"],
        ["host:1.2.3.4\noutra"],
        ["h:" + "x" * 513],
        [{"host": "a", "ip": "1.2.3.4"}],
        [f"h{i}:10.0.0.{i}" for i in range(65)],
    ):
        invalid(extra_hosts=bad_hosts)

    # --cache-from
    for bad_cache in (
        [" "],
        ["-bad"],
        ["a b"],
        ["x" * 513],
        [{"ref": "app:1"}],
        [f"app:{i}" for i in range(33)],
    ):
        invalid(cache_from=bad_cache)


def test_build_args_legacy_is_byte_identical(tmp_path):
    context = tmp_path / "ctx"
    context.mkdir()
    legacy = _build_args("app:1", str(context))
    assert legacy == [
        "build",
        "-t",
        "app:1",
        "--progress",
        "plain",
        str(context.resolve()),
    ]
    # Opções opcionais vazias/falsas não emitem nenhum argumento novo.
    same = _build_args(
        "app:1",
        str(context),
        target="",
        labels={},
        pull=False,
        network="",
        extra_hosts=[],
        cache_from=[],
        cache_to="",
        no_cache_filter="",
    )
    assert same == legacy
    fallback = _build_args(
        "app:1",
        str(context),
        extra_hosts="",
        cache_from="",
    )
    assert fallback == legacy


def test_build_args_full_option_order_and_dedupe(tmp_path):
    context = tmp_path / "ctx"
    context.mkdir()
    dockerfile = context / "Dockerfile"
    dockerfile.write_text("FROM alpine\n", encoding="utf-8")

    args = _build_args(
        "app:1",
        str(context),
        dockerfile="Dockerfile",
        build_args={"A": "1"},
        no_cache=True,
        platform="linux/amd64",
        target="runtime",
        labels={"org.example.a": "1", "org.example.b": ""},
        pull=True,
        network="host",
        extra_hosts=["api.local:10.0.0.5", "api.local:10.0.0.5", "db:10.0.0.2"],
        cache_from=["app/cache:1", "app/cache:1", "app/cache:2"],
        cache_to="type=inline",
        no_cache_filter="builder",
    )
    assert args == [
        "build",
        "-t",
        "app:1",
        "--progress",
        "plain",
        "-f",
        str(dockerfile.resolve()),
        "--no-cache",
        "--platform",
        "linux/amd64",
        "--build-arg",
        "A=1",
        "--target",
        "runtime",
        "--label",
        "org.example.a=1",
        "--label",
        "org.example.b=",
        "--pull",
        "--network",
        "host",
        "--add-host",
        "api.local:10.0.0.5",
        "--add-host",
        "db:10.0.0.2",
        "--cache-from",
        "app/cache:1",
        "--cache-from",
        "app/cache:2",
        "--cache-to",
        "type=inline",
        "--no-cache-filter",
        "builder",
        str(context.resolve()),
    ]

    string_hosts = _build_args(
        "app:1",
        str(context),
        extra_hosts="api.local:10.0.0.5\n\napi.local:10.0.0.5\ndb:10.0.0.2",
        cache_from="app/cache:1\napp/cache:1\napp/cache:2",
    )
    assert [a for a in string_hosts if a.startswith(("api.", "db:"))] == [
        "api.local:10.0.0.5",
        "db:10.0.0.2",
    ]
    assert string_hosts.count("--cache-from") == 2


def test_build_args_rejects_invalid_new_options_with_400(tmp_path):
    context = tmp_path / "ctx"
    context.mkdir()

    cases = [
        {"target": "-bad"},
        {"target": "a/b"},
        {"target": "a b"},
        {"target": "x" * 129},
        {"labels": {"": "x"}},
        {"labels": {"a=b": "x"}},
        {"labels": {"k" * 257: "x"}},
        {"labels": {"a": "x" * 4097}},
        {"labels": {"a": "x\ny"}},
        {"network": "-bad"},
        {"network": "a b"},
        {"network": "x" * 129},
        {"extra_hosts": ["sem-ip"]},
        {"extra_hosts": ["-a:1"]},
        {"extra_hosts": ["a:1 b:2"]},
        {"extra_hosts": ["h:" + "x" * 513]},
        {"extra_hosts": [f"h{i}:10.0.0.{i}" for i in range(65)]},
        {"cache_from": ["-bad"]},
        {"cache_from": [f"app:{i}" for i in range(33)]},
        {"cache_to": "-bad"},
        {"cache_to": "a b"},
        {"cache_to": "x" * 513},
        {"no_cache_filter": "-bad"},
        {"no_cache_filter": "a/b"},
        {"build_args": {"A": "x\ny"}},
    ]
    for kwargs in cases:
        with pytest.raises(DockerError) as excinfo:
            _build_args("app:1", str(context), **kwargs)
        assert excinfo.value.status_code == 400, kwargs


def test_build_image_propagates_new_options(tmp_path, monkeypatch):
    context = tmp_path / "ctx"
    context.mkdir()
    (context / "Dockerfile").write_text("FROM alpine\n", encoding="utf-8")
    client = DockerClient(binary="docker")
    calls = []

    def fake_run(args, **kwargs):
        calls.append((list(args), kwargs))
        return RunResult(0, "ok\n", "")

    monkeypatch.setattr(client, "_run", fake_run)
    result = client.build_image(
        "app:1",
        str(context),
        dockerfile="Dockerfile",
        build_args={"A": "1"},
        no_cache=True,
        platform="linux/amd64",
        target="runtime",
        labels={"org.example": "1"},
        pull=True,
        network="host",
        extra_hosts=["api.local:10.0.0.5"],
        cache_from=["app/cache:1"],
        cache_to="type=inline",
        no_cache_filter="builder",
    )
    assert result["ok"] is True
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args == _build_args(
        "app:1",
        str(context),
        dockerfile="Dockerfile",
        build_args={"A": "1"},
        no_cache=True,
        platform="linux/amd64",
        target="runtime",
        labels={"org.example": "1"},
        pull=True,
        network="host",
        extra_hosts=["api.local:10.0.0.5"],
        cache_from=["app/cache:1"],
        cache_to="type=inline",
        no_cache_filter="builder",
    )
    assert kwargs == {
        "timeout": 600,
        "merge_stderr": True,
        "max_output": 256_000,
        "keep": "both",
    }


def test_blocking_build_route_forwards_new_options_and_validates(monkeypatch):
    fake = _FakeBuildDocker()
    monkeypatch.setattr(images_api, "docker", fake)
    payload = {
        "tag": "app:1",
        "context": "/tmp",
        "dockerfile": "Dockerfile",
        "build_args": {"A": "1"},
        "no_cache": True,
        "platform": "linux/amd64",
        "target": "runtime",
        "labels": {"org.example": "1"},
        "pull": True,
        "network": "host",
        "extra_hosts": "api.local:10.0.0.5\napi.local:10.0.0.5\ndb:10.0.0.2",
        "cache_from": "app/cache:1\napp/cache:2",
        "cache_to": "type=inline",
        "no_cache_filter": "builder",
    }
    with TestClient(create_app()) as client:
        resp = client.post("/api/images/build", json=payload)
        assert resp.status_code == 200
        assert resp.json()["ok"] is True

        legacy = client.post(
            "/api/images/build",
            json={"tag": "app:2", "context": "/tmp"},
        )
        assert legacy.status_code == 200

        invalid = client.post(
            "/api/images/build",
            json={"tag": "app:1", "context": "/tmp", "target": "-bad"},
        )
        assert invalid.status_code == 422

    assert len(fake.calls) == 2
    tag, context, kwargs = fake.calls[0]
    assert tag == "app:1" and context == "/tmp"
    assert kwargs == {
        "dockerfile": "Dockerfile",
        "build_args": {"A": "1"},
        "no_cache": True,
        "platform": "linux/amd64",
        "target": "runtime",
        "labels": {"org.example": "1"},
        "pull": True,
        "network": "host",
        "extra_hosts": ["api.local:10.0.0.5", "db:10.0.0.2"],
        "cache_from": ["app/cache:1", "app/cache:2"],
        "cache_to": "type=inline",
        "no_cache_filter": "builder",
    }
    tag2, context2, kwargs2 = fake.calls[1]
    assert tag2 == "app:2" and context2 == "/tmp"
    assert kwargs2["target"] == "" and kwargs2["labels"] == {}
    assert kwargs2["pull"] is False and kwargs2["extra_hosts"] == []
    assert kwargs2["cache_from"] == [] and kwargs2["cache_to"] == ""
    assert kwargs2["no_cache_filter"] == ""


def test_build_stream_forwards_all_arguments_to_docker(tmp_path, monkeypatch):
    context = tmp_path / "ctx"
    context.mkdir()
    (context / "Dockerfile").write_text("FROM alpine\n", encoding="utf-8")
    args_file = tmp_path / "build-args.txt"
    script = _script(
        tmp_path,
        "docker-build.sh",
        f"printf '%s\\n' \"$@\" > '{args_file}'\n"
        "printf '#1 [1/2] FROM alpine\\n'\n"
        "printf '#1 DONE 0.1s\\n'\n"
        "exit 0\n",
    )
    monkeypatch.setattr(config, "DOCKER_BIN", str(script))

    payload = {
        "tag": "app:test",
        "context": str(context),
        "dockerfile": "Dockerfile",
        "build_args": {"NODE_ENV": "production"},
        "no_cache": True,
        "platform": "linux/amd64",
        "target": "runtime",
        "labels": {"org.example": "1"},
        "pull": True,
        "network": "host",
        "extra_hosts": ["api.local:10.0.0.5"],
        "cache_from": ["app/cache:1"],
        "cache_to": "type=inline",
        "no_cache_filter": "builder",
    }
    with TestClient(create_app()) as client:
        with client.stream(
            "POST", "/api/images/build/stream", json=payload
        ) as resp:
            assert resp.status_code == 200
            assert resp.headers["content-type"].startswith("text/event-stream")
            body = resp.read()

    events = _events(body)
    assert events[-1][0] == "done"
    assert events[-1][1]["ok"] is True
    assert args_file.read_text(encoding="utf-8").splitlines() == _build_args(
        "app:test",
        str(context),
        dockerfile="Dockerfile",
        build_args={"NODE_ENV": "production"},
        no_cache=True,
        platform="linux/amd64",
        target="runtime",
        labels={"org.example": "1"},
        pull=True,
        network="host",
        extra_hosts=["api.local:10.0.0.5"],
        cache_from=["app/cache:1"],
        cache_to="type=inline",
        no_cache_filter="builder",
    )


def test_build_stream_validation_happens_before_streaming(tmp_path):
    context = tmp_path / "ctx"
    context.mkdir()
    with TestClient(create_app()) as client:
        for patch in (
            {"target": "-bad"},
            {"network": "a b"},
            {"cache_to": "-bad"},
            {"labels": {"a": "x\ny"}},
            {"extra_hosts": ["sem-ip"]},
            {"cache_from": ["-bad"]},
        ):
            resp = client.post(
                "/api/images/build/stream",
                json={"tag": "app:1", "context": str(context), **patch},
            )
            assert resp.status_code == 422, patch
            assert resp.headers["content-type"].startswith("application/json")


def test_build_frontend_whitespace_contract():
    images_js = _read("static/js/pages/images.js")

    assert "hasPythonWhitespace," in images_js
    assert "hasPythonWhitespace(form.tag)" in images_js
    assert "hasPythonWhitespace(host)" in images_js
    assert "hasPythonWhitespace(ref)" in images_js
    assert "/\\s/.test(form.tag)" not in images_js
    assert "/\\s/.test(host)" not in images_js
    assert "/\\s/.test(ref)" not in images_js
    assert "/[\\x00-\\x1f\\x7f]/.test(form.tag)" in images_js
    assert "/[\\x00-\\x1f\\x7f]/.test(host)" in images_js
    assert "/[\\x00-\\x1f\\x7f]/.test(ref)" in images_js


def test_build_frontend_contracts():
    images_js = _read("static/js/pages/images.js")
    api_js = _read("static/js/api.js")
    css = _read("static/css/image-store.css")

    # Helpers de histórico local e sanitização de segredos.
    for marker in (
        'const BUILD_HISTORY_KEY = "dockpilot:build-history:v1";',
        "const BUILD_HISTORY_LIMIT = 8;",
        "const BUILD_TEMPLATES = {",
        "node: {",
        "python: {",
        "go: {",
        "multistage: {",
        "function sanitizeBuildKv(raw, maxValueLen = 32768) {",
        "function sanitizeBuildHistoryEntry(raw) {",
        "function loadBuildHistory() {",
        "function saveBuildHistory(list) {",
        "function recordBuildHistory(entry) {",
        "function buildPreviewValue(key, value) {",
        "if (text && isSecretName(key)) return SECRET_MASK;",
        "function buildKvRowHtml(key = \"\", value = \"\", maxValueLen = 4096) {",
        "maxlength=\"${esc(String(maxValueLen))}\"",
    ):
        assert marker in images_js, marker

    # Modal amplo com formulário, modelos, KV, avançadas, histórico e prévia.
    for marker in (
        'size: "modal-xl",',
        'className: "build-modal",',
        '<details class="build-advanced">',
        'id="build-no-cache"',
        'id="build-pull"',
        'id="build-args" class="build-kv-list" data-build-kv="args"',
        'id="build-labels" class="build-kv-list" data-build-kv="labels"',
        'data-build-kv-field="key"',
        'data-build-kv-field="value"',
        'id="build-target"',
        'id="build-network"',
        'id="build-no-cache-filter"',
        'id="build-cache-to"',
        'id="build-extra-hosts"',
        'id="build-cache-from"',
        'id="build-preview"',
        'data-build-template="node"',
        'data-build-template="python"',
        'data-build-template="go"',
        'data-build-template="multistage"',
        'data-build-action="add-arg"',
        'data-build-action="add-label"',
        'data-build-action="remove-kv"',
        'data-build-action="clear-history"',
        'data-build-action="copy-preview"',
        'data-build-history="${idx}"',
    ):
        assert marker in images_js, marker

    # Prévia usa a mesma ordem do backend (_build_args) e mascara segredos.
    start = images_js.index("function buildPreviewTokens(form) {")
    end = images_js.index("function updatePreview() {", start)
    block = images_js[start:end]
    ordered = [
        '["docker", "build", "-t"',
        '"--progress", "plain"',
        '"-f", form.dockerfile',
        '"--no-cache"',
        '"--platform", form.platform',
        '"--build-arg"',
        '"--target", form.target',
        '"--label"',
        '"--pull"',
        '"--network", form.network',
        '"--add-host", host',
        '"--cache-from", ref',
        '"--cache-to", form.cacheTo',
        '"--no-cache-filter", form.noCacheFilter',
        "form.context",
    ]
    positions = [block.index(token) for token in ordered]
    assert positions == sorted(positions), positions
    assert "joinArgs(buildPreviewTokens(currentBuildForm()))" in images_js
    assert "buildPreviewValue(key, row.value)" in block

    # Payload legado preservado; novas chaves só quando usadas.
    start = images_js.index("function buildPayload(validated) {")
    end = images_js.index("async function run() {", start)
    payload_block = images_js[start:end]
    for marker in (
        "tag: form.tag,",
        "context: form.context,",
        "dockerfile: form.dockerfile,",
        "build_args: validated.buildArgs,",
        "no_cache: form.noCache,",
        "platform: form.platform,",
        "if (form.target) payload.target = form.target;",
        "if (Object.keys(validated.labels).length) payload.labels = validated.labels;",
        "if (form.pull) payload.pull = true;",
        "if (form.network) payload.network = form.network;",
        "if (form.extraHosts.length) payload.extra_hosts = form.extraHosts;",
        "if (form.cacheFrom.length) payload.cache_from = form.cacheFrom;",
        "if (form.cacheTo) payload.cache_to = form.cacheTo;",
        "if (form.noCacheFilter) payload.no_cache_filter = form.noCacheFilter;",
    ):
        assert marker in payload_block, marker

    # Histórico: valores mascarados voltam vazios com aviso inline.
    assert "if (value === SECRET_MASK) {" in images_js
    assert "maskedCount += 1;" in images_js
    assert "result.push({ key, value: \"\" });" in images_js
    assert "Valores sensíveis não são restaurados do histórico. Informe-os novamente antes de construir." in images_js
    assert "recordBuildHistory({ ...payload, createdAt: new Date().toISOString() });" in images_js

    # Progresso SSE com contagem/cronômetro e sucesso no modal.
    for marker in (
        'class="image-stream-meta"',
        'class="image-stream-count"',
        'class="image-stream-timer"',
        "Cancelar",
        'class="build-success"',
        'data-build-action="create-container"',
        "ctx.navigate(`/containers/new?image=${encodeURIComponent(tag)}`)",
        'toast(message, "success");',
        "await afterMutation();",
    ):
        assert marker in images_js, marker

    # API de build bloqueante e SSE preservadas.
    assert 'build: (payload) => request("/api/images/build", { method: "POST", body: payload })' in api_js
    assert 'buildStream: (payload, options = {}) =>' in api_js
    assert 'streamImageOperation("/api/images/build/stream", payload, options)' in api_js
    assert "function withAbortSignal(" in api_js
    assert "async function streamSse" in api_js

    # CSS do novo modal, painel SSE e responsividade.
    assert css.count("{") == css.count("}")
    assert "@import" not in css
    assert "http://" not in css and "https://" not in css
    assert "url(" not in css
    for selector in (
        ".image-stream-meta",
        ".image-stream-count",
        ".image-stream-timer",
        ".modal.build-modal",
        ".build-modal-stack",
        ".build-layout",
        ".build-form",
        ".build-section",
        ".build-section-head",
        ".build-templates",
        ".build-template-btn",
        ".build-kv-list",
        ".build-kv-row",
        ".build-switches",
        ".build-advanced",
        ".build-advanced-grid",
        ".build-history",
        ".build-history-item",
        ".build-preview-card",
        ".build-preview-code",
        ".build-success",
        ".build-success-actions",
    ):
        assert selector in css, selector
    assert "@media (max-width: 1080px)" in css
    assert "@media (max-width: 820px)" in css
    assert "@media (max-width: 640px)" in css


def test_build_frontend_static_assets_served():
    with TestClient(create_app()) as client:
        js = client.get("/static/js/pages/images.js")
        assert js.status_code == 200
        assert "buildPreviewTokens" in js.text
        assert "recordBuildHistory" in js.text

        css = client.get("/static/css/image-store.css")
        assert css.status_code == 200
        assert ".build-advanced" in css.text
        assert ".image-stream-timer" in css.text
