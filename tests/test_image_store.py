from __future__ import annotations

import importlib
import re
import socket
import urllib.request
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from docker_admin import image_catalog
from docker_admin.api import images as images_api
from docker_admin.docker_client import DockerError, _ensure_ref
from docker_admin.main import create_app
from docker_admin.models import ImagePullPayload, validate_image_ref

PROJECT_ROOT = Path(__file__).resolve().parents[1]
AUTH_ENV_KEYS = ("DOCKPILOT_AUTH", "DOCKPILOT_AUTH_USER", "DOCKPILOT_AUTH_PASSWORD")

ALLOWED_TONES = {"amber", "blue", "cyan", "green", "purple", "rose", "slate"}
ALLOWED_ICONS = {
    "box",
    "braces",
    "clock",
    "cpu",
    "database",
    "folder",
    "globe",
    "layers",
    "monitor",
    "network",
    "rocket",
    "shield",
    "sparkles",
    "terminal",
    "wrench",
    "zap",
}
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
SAFE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,255}$")


@pytest.fixture(autouse=True)
def clean_auth_env(monkeypatch):
    for key in AUTH_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


def _read(relative: str) -> str:
    return (PROJECT_ROOT / relative).read_text(encoding="utf-8")


def _all_versions():
    for item in image_catalog.CATALOG:
        for version in item["versions"]:
            yield item, version


def test_catalog_categories_and_counts():
    assert image_catalog.CATEGORY_IDS == ("windows", "linux", "outros")

    defs = image_catalog.category_defs()
    assert [c["id"] for c in defs] == list(image_catalog.CATEGORY_IDS)
    counts = {c["id"]: c["count"] for c in defs}
    assert counts == {"windows": 7, "linux": 16, "outros": 5}
    assert sum(counts.values()) == len(image_catalog.CATALOG) == 28
    assert isinstance(image_catalog.CATALOG_VERSION, str) and image_catalog.CATALOG_VERSION

    for definition in defs:
        assert definition["label"] in {"Windows", "Linux", "Outros"}
        assert definition["description"].strip()
        assert definition["icon"] in ALLOWED_ICONS
        assert definition["tone"] in ALLOWED_TONES

    payload = image_catalog.catalog_payload()
    assert payload["category_counts"] == {
        "all": 28,
        "windows": 7,
        "linux": 16,
        "outros": 5,
    }
    assert payload["total"] == 28
    assert payload["filtered"] == 28
    assert len(payload["items"]) == 28


def test_catalog_items_are_well_formed_and_references_validated():
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    seen_refs: set[str] = set()

    for item in image_catalog.CATALOG:
        item_id = item["id"]
        assert ID_RE.match(item_id), item_id
        assert item_id not in seen_ids, item_id
        seen_ids.add(item_id)

        assert item["name"].strip() == item["name"]
        assert item["name"] not in seen_names, item["name"]
        seen_names.add(item["name"])

        assert item["category"] in image_catalog.CATEGORY_IDS
        category_def = image_catalog.CATEGORY_MAP[item["category"]]
        assert item["category_label"] == category_def["label"]
        assert item["category_tone"] == category_def["tone"]

        assert item["os"] in image_catalog.OS_IDS
        assert item["os_label"] == image_catalog.OS_LABELS[item["os"]]
        assert item["tone"] in ALLOWED_TONES
        assert item["icon"] in ALLOWED_ICONS
        assert isinstance(item["official"], bool)
        assert isinstance(item["verified"], bool)

        for field in (
            "name",
            "repository",
            "reference",
            "category_label",
            "description",
            "publisher",
            "size",
        ):
            value = item[field]
            assert isinstance(value, str) and value.strip(), (item_id, field)
            assert not any(ord(ch) < 32 for ch in value), (item_id, field)
        assert len(item["description"]) <= 640
        assert len(item["publisher"]) <= 120
        assert isinstance(item["platform_note"], str) and len(item["platform_note"]) <= 400
        assert isinstance(item["example_command"], str) and len(item["example_command"]) <= 400
        assert "\n" not in item["example_command"] and "\r" not in item["example_command"]

        assert isinstance(item["architectures"], list) and item["architectures"]
        assert all(isinstance(a, str) and a.strip() for a in item["architectures"])

        assert isinstance(item["tags"], list)
        assert len(item["tags"]) == len(set(item["tags"]))
        for tag in item["tags"]:
            assert tag == tag.lower() and tag.strip() and len(tag) <= 80

        versions = item["versions"]
        assert isinstance(versions, list) and versions
        recommended = [v for v in versions if v["recommended"]]
        assert len(recommended) == 1, item_id
        assert versions[0]["recommended"] is True, item_id
        assert item["reference"] == versions[0]["reference"]
        assert item["size"] == versions[0]["size"]

        seen_tags: set[str] = set()
        for version in versions:
            assert set(version) == {"tag", "reference", "label", "size", "recommended"}
            tag = version["tag"]
            assert TAG_RE.match(tag), (item_id, tag)
            assert tag not in seen_tags, (item_id, tag)
            seen_tags.add(tag)
            assert version["label"].strip() and version["size"].strip()
            assert isinstance(version["recommended"], bool)

            ref = version["reference"]
            assert ref == f"{item['repository']}:{tag}"
            assert ref not in seen_refs, ref
            seen_refs.add(ref)
            assert ref == ref.lower()
            assert SAFE_REF_RE.match(ref), ref
            assert "//" not in ref and not ref.endswith(("/", ":"))
            assert not any(ch in ref for ch in " ;|&$`'\"<>\\")
            assert validate_image_ref(ref) == ref
            assert _ensure_ref(ref) == ref
            assert ImagePullPayload(reference=ref).reference == ref


def test_catalog_contains_expected_real_references_and_os_rules():
    by_id = image_catalog.CATALOG_BY_ID
    expected_defaults = {
        "windows-servercore": "mcr.microsoft.com/windows/servercore:ltsc2022",
        "windows-nanoserver": "mcr.microsoft.com/windows/nanoserver:ltsc2022",
        "dotnet-framework-runtime": (
            "mcr.microsoft.com/dotnet/framework/runtime:4.8-windowsservercore-ltsc2022"
        ),
        "ubuntu": "ubuntu:24.04",
        "alpine": "alpine:3.20",
        "python": "python:3.12-slim",
        "node": "node:22-alpine",
        "nginx": "nginx:alpine",
        "postgres": "postgres:16",
        "redis": "redis:7-alpine",
        "hello-world": "hello-world:latest",
        "powershell": "mcr.microsoft.com/powershell:latest",
        "traefik": "traefik:v3",
    }
    for item_id, reference in expected_defaults.items():
        assert by_id[item_id]["reference"] == reference

    all_refs = {v["reference"] for _, v in _all_versions()}
    assert {
        "mcr.microsoft.com/windows/servercore:ltsc2022",
        "mcr.microsoft.com/windows/nanoserver:ltsc2022",
        "ubuntu:24.04",
        "alpine:3.20",
        "python:3.12-slim",
        "node:22-alpine",
        "nginx:alpine",
        "postgres:16",
        "redis:7-alpine",
        "mysql:8.4",
        "mariadb:11",
        "mongo:7",
        "golang:1.23",
        "eclipse-temurin:21-jre",
        "httpd:2.4",
        "hello-world:latest",
        "mcr.microsoft.com/powershell:latest",
        "busybox:latest",
        "curlimages/curl:latest",
        "traefik:v3",
    } <= all_refs

    windows_items = [item for item in image_catalog.CATALOG if item["category"] == "windows"]
    assert len(windows_items) == 7
    for item in windows_items:
        assert item["os"] == "windows"
        assert item["official"] is True and item["verified"] is True
        assert item["example_command"] == ""
        assert "Windows" in item["platform_note"]
        assert "Linux" in item["platform_note"]
        assert "amd64" in item["architectures"]
        assert item["reference"].startswith("mcr.microsoft.com/")

    linux_items = [item for item in image_catalog.CATALOG if item["category"] == "linux"]
    assert len(linux_items) == 16
    for item in linux_items:
        assert item["os"] == "linux"
        assert item["example_command"].strip()
        assert not item["example_command"].startswith("docker ")
        assert not item["example_command"].startswith("-")

    outros = [item for item in image_catalog.CATALOG if item["category"] == "outros"]
    assert len(outros) == 5
    assert by_id["hello-world"]["os"] == "multi"
    assert by_id["hello-world"]["example_command"] == ""
    assert by_id["powershell"]["os"] == "multi"
    assert by_id["powershell"]["example_command"] == "pwsh --version"
    assert {"busybox", "curl", "traefik"} <= {item["id"] for item in outros}
    assert by_id["curl"]["reference"] == "curlimages/curl:latest"


def test_catalog_build_and_filters_do_not_touch_network(monkeypatch):
    def explode(*args, **kwargs):
        raise AssertionError("O catálogo não pode acessar a rede")

    monkeypatch.setattr(socket, "socket", explode)
    monkeypatch.setattr(socket, "create_connection", explode)
    monkeypatch.setattr(urllib.request, "urlopen", explode)

    reloaded = importlib.reload(image_catalog)
    assert len(reloaded.CATALOG) == 28
    assert reloaded.catalog_payload(category="windows")["filtered"] == 7
    assert [i["id"] for i in reloaded.filter_catalog(query="postgres alpine")] == ["postgres"]


def test_filter_catalog_returns_deep_copies_and_supports_category():
    original_names = [item["name"] for item in image_catalog.CATALOG]
    original_first = image_catalog.CATALOG[0]

    result = image_catalog.filter_catalog()
    assert len(result) == len(image_catalog.CATALOG)
    assert result[0] == original_first

    result[0]["name"] = "ALTERADO"
    result[0]["versions"].append({"tag": "fake", "reference": "fake:fake"})
    result[0]["tags"].append("injetado")
    assert image_catalog.CATALOG[0] == original_first
    assert [item["name"] for item in image_catalog.CATALOG] == original_names

    for category, expected in (("windows", 7), ("linux", 16), ("outros", 5)):
        items = image_catalog.filter_catalog(category=category)
        assert len(items) == expected
        assert all(item["category"] == category for item in items)

    assert len(image_catalog.filter_catalog(category="  WINDOWS  ")) == 7
    assert len(image_catalog.filter_catalog(category="")) == 28

    for invalid in ("macos", "todos", "windows,linux", "windows;drop"):
        with pytest.raises(image_catalog.CatalogError):
            image_catalog.filter_catalog(category=invalid)


def test_filter_catalog_search_is_accent_insensitive_and_multi_term():
    assert image_catalog._fold("Distribuições e Aplicações") == "distribuicoes e aplicacoes"

    debian = [i["id"] for i in image_catalog.filter_catalog(query="distribuicoes")]
    assert debian == ["debian"]
    assert [i["id"] for i in image_catalog.filter_catalog(query="DISTRIBUICOES")] == debian
    assert [i["id"] for i in image_catalog.filter_catalog(query="distribuições")] == debian

    for query in ("postgres alpine", "alpine postgres", "  postgres   alpine  "):
        assert [i["id"] for i in image_catalog.filter_catalog(query=query)] == ["postgres"]

    nginx_ids = {i["id"] for i in image_catalog.filter_catalog(query="NGINX")}
    assert "nginx" in nginx_ids

    server_ids = {i["id"] for i in image_catalog.filter_catalog(query="servidor")}
    assert "windows-servercore" in server_ids and "nginx" in server_ids

    assert image_catalog.filter_catalog(query="nao-existe-xyz") == []
    assert image_catalog.filter_catalog(query="<script>alert(1)</script>") == []

    combined = image_catalog.filter_catalog(category="windows", query="servercore")
    assert combined
    assert all(item["category"] == "windows" for item in combined)

    assert image_catalog.filter_catalog(category="windows", query="nginx") == []

    assert [i["id"] for i in image_catalog.filter_catalog(query="mcr.microsoft.com/powershell:latest")] == [
        "powershell"
    ]
    assert [i["id"] for i in image_catalog.filter_catalog(query="curlimages/curl")] == ["curl"]


def test_catalog_payload_shape_and_filters():
    payload = image_catalog.catalog_payload()
    assert set(payload) == {
        "version",
        "categories",
        "category_counts",
        "items",
        "total",
        "filtered",
        "category",
        "query",
    }
    assert payload["version"] == image_catalog.CATALOG_VERSION
    assert payload["category"] == ""
    assert payload["query"] == ""
    assert payload["total"] == 28
    assert payload["filtered"] == 28
    assert payload["items"] == list(image_catalog.CATALOG)
    assert [c["id"] for c in payload["categories"]] == ["windows", "linux", "outros"]
    assert all("count" in c and isinstance(c["count"], int) for c in payload["categories"])

    windows = image_catalog.catalog_payload(category="Windows")
    assert windows["category"] == "windows"
    assert windows["filtered"] == 7
    assert windows["total"] == 28
    assert windows["category_counts"] == {"all": 28, "windows": 7, "linux": 16, "outros": 5}
    assert all(item["category"] == "windows" for item in windows["items"])

    postgres = image_catalog.catalog_payload(query="  postgres   16 ")
    assert postgres["query"] == "postgres 16"
    assert postgres["filtered"] == 1
    assert postgres["items"][0]["id"] == "postgres"

    long_query = "a" * 150
    truncated = image_catalog.catalog_payload(query=long_query)
    assert len(truncated["query"]) == 120
    assert truncated["filtered"] == 0

    before = image_catalog.CATALOG_BY_ID["alpine"]["name"]
    windows["items"][0]["name"] = "OUTRO"
    assert image_catalog.CATALOG_BY_ID["windows-servercore"]["name"] != "OUTRO"
    assert image_catalog.CATALOG_BY_ID["alpine"]["name"] == before

    for invalid in ("macos", " todos "):
        with pytest.raises(image_catalog.CatalogError):
            image_catalog.catalog_payload(category=invalid)


def test_store_endpoint_returns_full_catalog_without_docker(monkeypatch):
    monkeypatch.setattr(images_api, "docker", None)
    with TestClient(create_app()) as client:
        resp = client.get("/api/images/store")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.json() == image_catalog.catalog_payload()


def test_store_endpoint_category_and_query_filters(monkeypatch):
    monkeypatch.setattr(images_api, "docker", None)
    with TestClient(create_app()) as client:
        for category, expected in (("windows", 7), ("linux", 16), ("outros", 5)):
            resp = client.get("/api/images/store", params={"category": category})
            assert resp.status_code == 200
            body = resp.json()
            assert body["category"] == category
            assert body["filtered"] == expected
            assert body["total"] == 28
            assert len(body["items"]) == expected
            assert all(item["category"] == category for item in body["items"])

        upper = client.get("/api/images/store", params={"category": " WINDOWS "})
        assert upper.status_code == 200
        assert upper.json()["category"] == "windows"
        assert upper.json()["filtered"] == 7

        multi = client.get("/api/images/store", params={"q": "postgres alpine"})
        assert multi.status_code == 200
        assert multi.json()["filtered"] == 1
        assert multi.json()["items"][0]["id"] == "postgres"
        assert multi.json()["query"] == "postgres alpine"

        accent = client.get("/api/images/store", params={"q": "distribuicoes"})
        assert accent.status_code == 200
        assert [item["id"] for item in accent.json()["items"]] == ["debian"]

        combined = client.get(
            "/api/images/store", params={"category": "windows", "q": "servercore"}
        )
        assert combined.status_code == 200
        assert combined.json()["category"] == "windows"
        assert combined.json()["filtered"] >= 1
        assert all(item["category"] == "windows" for item in combined.json()["items"])

        empty = client.get("/api/images/store", params={"category": "windows", "q": "nginx"})
        assert empty.status_code == 200
        assert empty.json()["filtered"] == 0
        assert empty.json()["items"] == []
        assert empty.json()["total"] == 28

        xss = client.get("/api/images/store", params={"q": "<script>alert(1)</script>"})
        assert xss.status_code == 200
        assert xss.json()["filtered"] == 0
        assert xss.json()["items"] == []


def test_store_endpoint_rejects_invalid_category_and_oversized_params(monkeypatch):
    monkeypatch.setattr(images_api, "docker", None)
    with TestClient(create_app()) as client:
        invalid = client.get("/api/images/store", params={"category": "macos"})
        assert invalid.status_code == 422
        assert invalid.json() == {
            "detail": "Categoria inválida. Use 'windows', 'linux' ou 'outros'."
        }

        for category in ("windows,linux", "windows;drop", " todos ", "x" * 32):
            resp = client.get("/api/images/store", params={"category": category})
            assert resp.status_code == 422, category

        too_long_category = client.get("/api/images/store", params={"category": "x" * 33})
        assert too_long_category.status_code == 422
        assert "category" in too_long_category.json()["detail"]
        assert "errors" in too_long_category.json()

        too_long_q = client.get("/api/images/store", params={"q": "a" * 121})
        assert too_long_q.status_code == 422
        assert "q" in too_long_q.json()["detail"]
        assert "errors" in too_long_q.json()

        max_q = client.get("/api/images/store", params={"q": "a" * 120})
        assert max_q.status_code == 200
        assert max_q.json()["query"] == "a" * 120
        assert max_q.json()["filtered"] == 0


def test_store_endpoint_requires_authentication(clean_auth_env):
    clean_auth_env.setenv("DOCKPILOT_AUTH", "ana:senha")
    app = create_app()
    assert app.state.auth is not None
    with TestClient(app, base_url="http://localhost") as client:
        for path in ("/api/images/store", "/api/images/store?category=linux"):
            resp = client.get(path, follow_redirects=False)
            assert resp.status_code == 401, path
            assert resp.json() == {
                "detail": "Faça login para continuar.",
                "auth_required": True,
            }
            assert resp.headers["cache-control"] == "no-store"

        pull = client.post(
            "/api/images/pull",
            json={"reference": "alpine:3.20", "platform": ""},
            follow_redirects=False,
        )
        assert pull.status_code == 401

        css_unauth = client.get("/static/css/image-store.css", follow_redirects=False)
        assert css_unauth.status_code == 303
        assert css_unauth.headers["location"] == "/login"

        login = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "senha"},
            follow_redirects=False,
        )
        assert login.status_code == 303
        assert login.headers["location"] == "/"
        assert login.headers["set-cookie"].startswith("dockpilot_session=")

        resp = client.get("/api/images/store")
        assert resp.status_code == 200
        assert resp.json()["total"] == 28
        assert resp.json()["filtered"] == 28

        filtered = client.get("/api/images/store", params={"category": "windows"})
        assert filtered.status_code == 200
        assert filtered.json()["filtered"] == 7

        css = client.get("/static/css/image-store.css")
        assert css.status_code == 200
        assert css.headers["content-type"].startswith("text/css")
        assert ".store-hero" in css.text

        js = client.get("/static/js/pages/images.js")
        assert js.status_code == 200
        assert "api.images.store()" in js.text


class FakeImagesDocker:

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.pull_error: DockerError | None = None
        self.images = [
            {
                "id": "sha256:" + "1" * 64,
                "short_id": "1" * 12,
                "repository": "alpine",
                "tag": "3.20",
                "reference": "alpine:3.20",
                "display_name": "alpine:3.20",
                "dangling": False,
                "size": "8MB",
                "created_since": "2 days ago",
                "created_at": "2024-05-02 10:20:30 +0000 UTC",
                "containers": "0",
                "digest": "",
            },
            {
                "id": "sha256:" + "2" * 64,
                "short_id": "2" * 12,
                "repository": "nginx",
                "tag": "alpine",
                "reference": "nginx:alpine",
                "display_name": "nginx:alpine",
                "dangling": False,
                "size": "40MB",
                "created_since": "1 week ago",
                "created_at": "2024-04-20 08:00:00 +0000 UTC",
                "containers": "1",
                "digest": "",
            },
        ]

    def list_images(self):
        self.calls.append(("list",))
        return [dict(item) for item in self.images]

    def pull_image(self, reference: str, *, platform: str = ""):
        self.calls.append(("pull", reference, platform))
        if self.pull_error is not None:
            raise self.pull_error
        return {
            "ok": True,
            "message": f"Imagem '{reference}' baixada com sucesso.",
            "output": f"Pulled {reference}",
            "truncated": False,
        }


@pytest.fixture
def images_env(monkeypatch):
    fake = FakeImagesDocker()
    monkeypatch.setattr(images_api, "docker", fake)
    return fake


def test_list_images_endpoint_uses_existing_flow(images_env):
    with TestClient(create_app()) as client:
        resp = client.get("/api/images")
    assert resp.status_code == 200
    assert resp.json() == images_env.images
    assert images_env.calls == [("list",)]


def test_pull_endpoint_accepts_every_catalog_reference(images_env):
    references = [version["reference"] for _, version in _all_versions()]
    assert len(references) == 87
    assert len(set(references)) == len(references)

    with TestClient(create_app()) as client:
        for reference in references:
            resp = client.post(
                "/api/images/pull",
                json={"reference": reference, "platform": ""},
            )
            assert resp.status_code == 200, reference
            body = resp.json()
            assert body["ok"] is True
            assert reference in body["message"]
            assert body["output"] == f"Pulled {reference}"

        platform_resp = client.post(
            "/api/images/pull",
            json={"reference": "alpine:3.20", "platform": "linux/amd64"},
        )
        assert platform_resp.status_code == 200

    assert len(images_env.calls) == len(references) + 1
    assert images_env.calls[: len(references)] == [
        ("pull", reference, "") for reference in references
    ]
    assert images_env.calls[-1] == ("pull", "alpine:3.20", "linux/amd64")


def test_pull_endpoint_rejects_invalid_reference_and_platform(images_env):
    with TestClient(create_app()) as client:
        for payload in (
            {"reference": ""},
            {"reference": "   "},
            {"reference": "-alpine"},
            {"reference": "nginx alpine"},
            {"reference": "a" * 513},
            {"reference": "x\x00y"},
        ):
            resp = client.post("/api/images/pull", json={**payload, "platform": ""})
            assert resp.status_code == 422, payload

        bad_platform = client.post(
            "/api/images/pull",
            json={"reference": "alpine:3.20", "platform": "linux amd64"},
        )
        assert bad_platform.status_code == 422

    assert images_env.calls == []


def test_pull_endpoint_propagates_docker_error(images_env):
    error = DockerError(
        "Falha ao baixar a imagem.",
        status_code=503,
        hint="O daemon Docker não respondeu.",
        details="detalhe interno do daemon",
    )
    images_env.pull_error = error
    with TestClient(create_app()) as client:
        resp = client.post(
            "/api/images/pull",
            json={"reference": "alpine:3.20", "platform": ""},
        )
    assert resp.status_code == 503
    assert resp.json() == error.to_dict()
    assert resp.json() == {
        "detail": "Falha ao baixar a imagem.",
        "hint": "O daemon Docker não respondeu.",
    }
    assert images_env.calls == [("pull", "alpine:3.20", "")]


def test_pull_payload_and_ensure_ref_validation():
    for _, version in _all_versions():
        reference = version["reference"]
        assert validate_image_ref(reference) == reference
        assert _ensure_ref(reference) == reference
        assert ImagePullPayload(reference=reference).reference == reference
        assert ImagePullPayload(reference=reference, platform="linux/arm64/v8").platform == (
            "linux/arm64/v8"
        )

    assert validate_image_ref("  alpine:3.20  ") == "alpine:3.20"

    for invalid in ("", "   ", "-alpine", "nginx alpine", "x" * 513, "x\x00y"):
        with pytest.raises(ValidationError):
            ImagePullPayload(reference=invalid)
        with pytest.raises(DockerError) as excinfo:
            _ensure_ref(invalid)
        assert excinfo.value.status_code == 400


def test_api_js_exposes_store_helper_and_preserves_existing_helpers():
    api_js = _read("static/js/api.js")
    assert re.search(r"export const api = \{", api_js)
    assert (
        'store: (category = "", q = "") => request(`/api/images/store${qs({ category, q })}`)'
        in api_js
    )
    for helper in (
        'list: () => request("/api/images")',
        "inspect: (reference) => request(`/api/images/inspect${qs({ reference })}`)",
        "pull: (payload) => request(\"/api/images/pull\", { method: \"POST\", body: payload })",
        "run: (payload) => request(\"/api/images/run\", { method: \"POST\", body: payload })",
        "prune: (all = false) => request(\"/api/images/prune\", { method: \"POST\", body: { all } })",
        "build: (payload) => request(\"/api/images/build\", { method: \"POST\", body: payload })",
    ):
        assert helper in api_js, helper
    assert "if (value !== undefined && value !== null && value !== \"\") search.set(key, String(value));" in api_js


def test_images_js_integrates_store_tabs_and_dynamic_css():
    js = _read("static/js/pages/images.js")

    assert 'import { api } from "../api.js";' in js
    assert "escapeHtml as esc" in js
    assert "ensureImageStoreStyles();" in js
    assert 'const STORE_CSS_HREF = "/static/css/image-store.css";' in js
    assert 'link.dataset.imageStoreCss = "true";' in js
    assert "document.head.appendChild(link);" in js
    assert 'pageEl.className = "page images-page";' in js

    assert "await api.images.store()" in js
    assert 'api.images.store(category' not in js

    for marker in (
        'role="tablist"',
        'role="tab"',
        'role="tabpanel"',
        'aria-selected="true"',
        'aria-controls="panel-local"',
        'aria-controls="panel-store"',
        'data-tab="local"',
        'data-tab="store"',
        "Minhas imagens",
        "Loja de imagens",
        'ctx.query?.tab === "loja" || ctx.query?.tab === "store"',
        'localPanel.hidden = isStore',
        'storePanel.hidden = !isStore',
    ):
        assert marker in js, marker

    assert 'await api.images.pull({ reference: ref, platform: "" })' in js
    assert "await api.images.pull({ reference, platform: platform.value.trim() })" in js

    for marker in (
        'id="images-sort"',
        'value="name"',
        'value="size_desc"',
        'value="size_asc"',
        'value="created_desc"',
        'value="containers_desc"',
        'data-action="filter-status"',
        'data-status="all"',
        'data-status="used"',
        'data-status="unused"',
        'data-status="dangling"',
        "Todas",
        "Em uso",
        "Ociosas",
        "Dangling",
        'data-action="open-store"',
        "mini-stat mini-stat-link",
        "parseDockerDate",
        "normalizeRef",
        'data-action="copy-ref"',
        'data-action="clear-filters"',
        "Copiar referência",
        "Copiar comando docker pull",
        "docker pull ${ref}",
        "open-store",
    ):
        assert marker in js, marker

    for marker in (
        'class="store-hero"',
        'id="store-search"',
        'id="store-category-chips"',
        'data-store-action="filter-category"',
        'data-store-action="toggle-local"',
        'id="store-local-only"',
        "Já baixadas",
        'data-store-action="pull"',
        'data-store-action="use"',
        'data-store-action="run"',
        'data-store-action="copy-ref"',
        'data-store-action="copy-pull"',
        'data-store-action="details"',
        'data-store-action="clear-store-filters"',
        'data-store-action="retry-store"',
        "data-store-version",
        "store-os-badge",
        "store-card",
        "store-card-actions",
        "openStoreDetailsModal",
        "Versões disponíveis",
        "Comando de download",
        "store-detail-grid",
        'data-detail-action="pull"',
        'data-detail-action="copy-pull"',
        'data-detail-action="use"',
        "data-detail-version",
        'data-detail-version="${idx}"',
        'aria-pressed="${isSelected ? "true" : "false"}"',
        "function renderModal()",
        "if (!destroyed && !storeLoaded && !storeLoading) loadStore();",
        "localCatalogCount",
        "imageOsInfo",
        "mcr.microsoft.com/windows/",
        "dotnet/framework",
        "mcr.microsoft.com/powershell",
        "pullingRefs = new Set()",
        "function pullKey(",
        "selectedStoreVersion",
        "sanitizeStorePayload",
        "STORE_ICONS",
    ):
        assert marker in js, marker

    assert js.count("pullingRefs.has(key)") >= 2
    assert js.count("pullingRefs.add(key)") >= 2
    assert js.count("pullingRefs.delete(key)") >= 2

    assert '<div class="store-version-row' not in js
    assert '<button type="button" class="store-version-row' in js
    assert 'storeVersionChoice.set(item.id, version.reference);' in js
    assert "refreshStoreCard(item.id);" in js
    assert 'renderModal();' in js
    assert js.count("renderModal();") >= 2
    assert 'modal.body.querySelector(`[data-detail-version="${idx}"]`)?.focus' in js

    for marker in (
        "function openPullModal()",
        "function openBuildModal()",
        "function openPruneModal()",
        "function openRunModal(image, options = {})",
        "async function openInspectModal(image)",
        "function openTagModal(image)",
        "function openDeleteModal(image)",
        "function openKebab(anchor, image)",
        "Construir imagem",
        "Limpar imagens não utilizadas",
        "Executar comando com a imagem",
        "Inspecionar imagem",
        "Marcar imagem com nova tag",
        "Remover imagem",
        "Puxar imagem",
        "maskInspectData",
        "Revelar valores",
        "modal.setDismissible(false)",
        "prefillCommand",
        "ctx.navigate(`/containers/new?image=${encodeURIComponent(ref)}`)",
        "silentRefresh",
        "destroy",
    ):
        assert marker in js, marker


def test_images_js_escapes_dynamic_data_and_has_no_inline_handlers():
    js = _read("static/js/pages/images.js")

    for escaped in (
        "${esc(item.name)}",
        "${esc(item.description)}",
        "${esc(item.publisher)}",
        "${esc(ref)}",
        "${esc(item.platform_note)}",
        "${esc(item.id)}",
        "${esc(item.category_label)}",
        "${esc(item.os_label)}",
        "${esc(localTitle)}",
        "${esc(v.label || v.tag)}",
        "${esc(v.reference)}",
        "${esc(v.size || \"—\")}",
        "${esc(prefillCommand)}",
        "${esc(masked)}",
        "${esc(source)}",
    ):
        assert escaped in js, escaped

    assert "const ref = esc(img.reference);" in js
    assert "const source = image.reference;" in js
    assert 'title="${esc(ref)}">${esc(ref)}</code>' in js
    assert '>${esc(prefillCommand)}</textarea>' in js
    assert "${esc(masked)}</pre>" in js

    assert '<option value="${idx}"' in js
    assert ">${esc(label)}</option>" in js

    for field in (
        "description",
        "publisher",
        "platform_note",
        "category_label",
        "os_label",
        "repository",
        "reference",
    ):
        assert not re.search(rf"\$\{{item\.{field}\}}", js), field
        assert not re.search(rf"\$\{{img\.{field}\}}", js), field

    assert len(re.findall(r"\$\{item\.name\}", js)) == 1
    assert 'display_name: `${item.name} · ${version.label || version.tag}`' in js
    assert "esc(prefillCommand)" in js

    assert "${esc(img.repository" in js
    assert "esc(error?.message" in js
    assert "esc(error.hint)" in js

    assert not re.search(r"\son(?:click|error|load|mouseover|focus)\s*=", js)

    for match in re.finditer(r"rawHtml\(`([^`]*)`\)", js):
        fragment = match.group(1)
        assert "item." not in fragment
        assert "img." not in fragment
        assert "${ref}" not in fragment

    assert js.count("esc(") >= 40

    for marker in (
        "function sanitizeStoreItem(raw)",
        "function sanitizeStorePayload(data)",
        "STORE_TONES.has(",
        "STORE_ICONS.has(",
        "STORE_OS_IDS.has(",
        "seenIds.has(item.id)",
        "function storeText(value, maxLen = 600)",
        "function storeBool(value)",
    ):
        assert marker in js, marker


def test_images_js_imports_resolve_to_real_exports_and_icons():
    js = _read("static/js/pages/images.js")
    ui = _read("static/js/ui.js")
    utils = _read("static/js/utils.js")

    for name in (
        "icon",
        "escapeHtml",
        "rawHtml",
        "toast",
        "toastApiError",
        "setButtonLoading",
        "openModal",
        "openMenu",
        "emptyState",
        "errorPanel",
        "showInlineAlert",
        "copyWithToast",
        "hasOpenOverlay",
    ):
        assert re.search(rf"export (?:async )?function {name}\b", ui), name

    for name in (
        "formatBytes",
        "parseDockerSize",
        "truncateId",
        "pluralize",
        "safeInt",
        "maskInspectData",
    ):
        assert re.search(rf"export (?:async )?function {name}\b", utils), name

    start = ui.index("const ICONS = {")
    end = ui.index("\n};", start)
    block = ui[start:end]
    icon_keys = set()
    for match in re.finditer(
        r"^\s*(?:'([^']+)'|\"([^\"]+)\"|([A-Za-z0-9_-]+))\s*:", block, re.M
    ):
        icon_keys.add(match.group(1) or match.group(2) or match.group(3))

    literal_icons = set(re.findall(r'\bicon\("([a-z0-9-]+)"', js))
    assert literal_icons, "esperava chamadas literais a icon()"
    assert literal_icons <= icon_keys, literal_icons - icon_keys

    whitelist_match = re.search(r"const STORE_ICONS = new Set\(\[(.*?)\]\);", js, re.S)
    assert whitelist_match
    store_icons = set(re.findall(r'"([a-z0-9-]+)"', whitelist_match.group(1)))
    assert store_icons <= icon_keys, store_icons - icon_keys
    catalog_icons = {item["icon"] for item in image_catalog.CATALOG}
    assert catalog_icons <= store_icons, catalog_icons - store_icons

    for label in ("Windows", "Linux", "Outros"):
        assert f'label: "{label}"' in js
    assert 'ctx.view.replaceChildren(pageEl)' in js


def test_store_css_is_scoped_responsive_and_offline():
    css = _read("static/css/image-store.css")
    assert len(css) > 5000
    assert css.count("{") == css.count("}")
    assert "@import" not in css
    assert "http://" not in css and "https://" not in css
    assert "url(" not in css
    assert "<script" not in css.lower()

    for selector in (
        ".images-tabs",
        ".images-tab",
        ".images-panel[hidden]",
        ".images-local-toolbar",
        ".images-filter-chips",
        ".images-sort-select",
        ".images-page .images-stat-strip",
        ".mini-stat.mini-stat-link",
        ".store-os-badge",
        ".store-os-badge.os-windows",
        ".store-os-badge.os-linux",
        ".store-os-badge.os-multi",
        ".store-hero",
        ".store-toolbar",
        ".store-card",
        ".store-card-actions",
        ".store-card-actions-main",
        ".store-card-actions-icons",
        ".store-tone-blue",
        ".store-tone-amber",
        ".store-tone-cyan",
        ".store-tone-green",
        ".store-tone-purple",
        ".store-tone-rose",
        ".store-tone-slate",
        ".store-ref",
        ".store-version-row",
        ".store-version-row:hover",
        ".store-version-row:focus-visible",
        ".store-command",
        ".store-detail-grid",
        ".store-detail-list",
    ):
        assert selector in css, selector

    assert "grid-template-columns: repeat(4, minmax(0, 1fr));" in css
    assert "@media (max-width: 1080px)" in css
    assert "@media (max-width: 820px)" in css
    assert "@media (max-width: 640px)" in css
    assert "display: none !important;" in css

    template = _read("templates/index.html")
    assert "image-store.css" not in template
    assert "images.js" not in template
    assert 'import { imagesPage } from "./pages/images.js";' in _read("static/js/app.js")


def test_static_assets_for_image_store_are_served():
    with TestClient(create_app()) as client:
        css = client.get("/static/css/image-store.css")
        assert css.status_code == 200
        assert css.headers["content-type"].startswith("text/css")
        assert ".store-hero" in css.text
        assert ".images-tabs" in css.text

        js = client.get("/static/js/pages/images.js")
        assert js.status_code == 200
        assert "api.images.store()" in js.text
        assert "data-image-store-css" in js.text

        api_js = client.get("/static/js/api.js")
        assert api_js.status_code == 200
        assert "/api/images/store" in api_js.text

        policy = css.headers.get("content-security-policy", "")
        if policy:
            assert "style-src 'self'" in policy
