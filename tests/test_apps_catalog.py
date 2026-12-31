from __future__ import annotations

import copy
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from docker_admin import apps_catalog
from docker_admin.apps_catalog import (
    ALLOWED_ICONS,
    APP_BY_ID,
    APP_CATALOG,
    CATEGORY_DEFS,
    CATEGORY_IDS,
    CATEGORY_MAP,
    CatalogError,
    catalog_payload,
    category_defs,
    filter_apps,
    get_app,
    resolve_app_spec,
)
from docker_admin.audit import describe_action
from docker_admin.main import create_app
from docker_admin.models import ContainerSpec, ENV_KEY_RE, NAME_RE, VOLUME_NAME_RE

PROJECT_ROOT = Path(__file__).resolve().parents[1]
AUTH_ENV_KEYS = ("DOCKPILOT_AUTH", "DOCKPILOT_AUTH_USER", "DOCKPILOT_AUTH_PASSWORD")

ALLOWED_TONES = {"amber", "blue", "cyan", "green", "purple", "rose", "slate"}
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
SAFE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,255}$")
EXPECTED_COUNTS = {
    "linguagens": 8,
    "bancos": 9,
    "web": 6,
    "devops": 6,
    "monitoramento": 6,
    "midia": 6,
    "produtividade": 5,
    "seguranca": 6,
}


@pytest.fixture(autouse=True)
def clean_auth_env(monkeypatch):
    for key in AUTH_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


def _read(relative: str) -> str:
    return (PROJECT_ROOT / relative).read_text(encoding="utf-8")


def _ui_icon_keys() -> set[str]:
    ui = _read("static/js/ui.js")
    start = ui.index("const ICONS = {")
    end = ui.index("\n};", start)
    block = ui[start:end]
    return {
        match.group(1) or match.group(2) or match.group(3)
        for match in re.finditer(
            r"^\s*(?:'([^']+)'|\"([^\"]+)\"|([A-Za-z0-9_-]+))\s*:", block, re.M
        )
    }


def test_catalog_categories_and_counts():
    assert CATEGORY_IDS == (
        "linguagens",
        "bancos",
        "web",
        "devops",
        "monitoramento",
        "midia",
        "produtividade",
        "seguranca",
    )
    assert len(APP_CATALOG) == 52
    assert len(APP_BY_ID) == 52
    assert isinstance(apps_catalog.CATALOG_VERSION, str) and apps_catalog.CATALOG_VERSION

    defs = category_defs()
    assert [entry["id"] for entry in defs] == list(CATEGORY_IDS)
    counts = {entry["id"]: entry["count"] for entry in defs}
    assert counts == EXPECTED_COUNTS
    assert sum(counts.values()) == 52

    for definition in defs:
        assert set(definition) == {"id", "label", "description", "icon", "tone", "count"}
        assert definition["label"].strip()
        assert definition["description"].strip()
        assert definition["icon"] in ALLOWED_ICONS
        assert definition["tone"] in ALLOWED_TONES
        assert definition["count"] > 0

    assert set(CATEGORY_MAP) == set(CATEGORY_IDS)
    for definition in CATEGORY_DEFS:
        assert definition["id"] in CATEGORY_IDS

    payload = catalog_payload()
    assert payload["version"] == apps_catalog.CATALOG_VERSION
    assert payload["total"] == 52
    assert payload["filtered"] == 52
    assert len(payload["items"]) == 52
    assert payload["category"] == ""
    assert payload["query"] == ""
    assert payload["category_counts"] == {"all": 52, **EXPECTED_COUNTS}
    assert [entry["id"] for entry in payload["categories"]] == list(CATEGORY_IDS)


def test_catalog_items_are_well_formed_and_references_unique():
    seen_ids: set[str] = set()
    seen_refs: set[str] = set()
    for item in APP_CATALOG:
        app_id = item["id"]
        assert ID_RE.match(app_id), app_id
        assert app_id not in seen_ids, app_id
        seen_ids.add(app_id)
        assert APP_BY_ID[app_id] is item

        assert item["category"] in CATEGORY_MAP
        assert item["category_label"] == CATEGORY_MAP[item["category"]]["label"]
        assert item["category_tone"] == CATEGORY_MAP[item["category"]]["tone"]
        assert item["icon"] in ALLOWED_ICONS
        assert item["tone"] in ALLOWED_TONES
        assert isinstance(item["official"], bool)
        assert isinstance(item["verified"], bool)

        for field in ("name", "repository", "reference", "description", "publisher", "size"):
            value = item[field]
            assert isinstance(value, str) and value.strip(), (app_id, field)
            assert not any(ord(ch) < 32 for ch in value), (app_id, field)
        assert len(item["name"]) <= 80
        assert len(item["description"]) <= 640
        assert len(item["publisher"]) <= 120

        assert isinstance(item["tags"], list) and item["tags"]
        assert len(item["tags"]) == len(set(item["tags"]))
        for tag in item["tags"]:
            assert tag == tag.lower() and tag.strip() and len(tag) <= 80

        assert isinstance(item["notes"], list)
        for note in item["notes"]:
            assert isinstance(note, str) and note.strip() and len(note) <= 400

        versions = item["versions"]
        assert isinstance(versions, list) and versions
        recommended = [v for v in versions if v["recommended"]]
        assert len(recommended) == 1, app_id
        assert versions[0]["recommended"] is True, app_id
        assert item["reference"] == versions[0]["reference"]
        assert item["size"] == versions[0]["size"]
        assert item["reference"] == f"{item['repository']}:{versions[0]['tag']}"

        seen_tags: set[str] = set()
        for version in versions:
            assert set(version) == {"tag", "reference", "label", "size", "recommended"}
            tag = version["tag"]
            assert TAG_RE.match(tag), (app_id, tag)
            assert tag not in seen_tags, (app_id, tag)
            seen_tags.add(tag)
            assert version["label"].strip() and version["size"].strip()
            assert isinstance(version["recommended"], bool)
            ref = version["reference"]
            assert ref == f"{item['repository']}:{tag}"
            assert ref not in seen_refs, ref
            seen_refs.add(ref)
            assert SAFE_REF_RE.match(ref), ref
            assert ref == ref.lower()
            assert "//" not in ref and not ref.endswith(("/", ":"))

        defaults = item["defaults"]
        assert set(defaults) == {
            "env",
            "ports",
            "volumes",
            "command",
            "entrypoint",
            "restart_policy",
            "cap_add",
            "sysctls",
            "healthcheck",
            "interactive",
            "tty",
        }
        assert defaults["restart_policy"] in {"no", "always", "unless-stopped", "on-failure"}
        assert isinstance(defaults["interactive"], bool)
        assert isinstance(defaults["tty"], bool)
        assert isinstance(defaults["command"], list)
        assert isinstance(defaults["entrypoint"], list)
        assert isinstance(defaults["cap_add"], list)
        assert isinstance(defaults["sysctls"], dict)

        env_keys: set[str] = set()
        for entry in defaults["env"]:
            assert set(entry) == {"key", "label", "value", "required", "secret", "generate", "hint"}
            assert ENV_KEY_RE.match(entry["key"]), (app_id, entry["key"])
            assert entry["key"] not in env_keys, (app_id, entry["key"])
            env_keys.add(entry["key"])
            assert entry["label"].strip()
            assert isinstance(entry["value"], str)
            assert isinstance(entry["required"], bool)
            assert isinstance(entry["secret"], bool)
            assert isinstance(entry["generate"], bool)
            if entry["generate"]:
                assert entry["secret"] is True

        port_keys: set[tuple[str, str]] = set()
        for port in defaults["ports"]:
            assert set(port) == {
                "container_port",
                "host_port",
                "protocol",
                "label",
                "host_ip",
            }
            assert port["container_port"].isdigit()
            assert 1 <= int(port["container_port"]) <= 65535
            if port["host_port"]:
                assert port["host_port"].isdigit()
                assert 1 <= int(port["host_port"]) <= 65535
            assert port["protocol"] in {"tcp", "udp", "sctp"}
            assert port["label"].strip()
            key = (port["container_port"], port["protocol"])
            assert key not in port_keys, (app_id, key)
            port_keys.add(key)

        volume_targets: set[str] = set()
        for volume in defaults["volumes"]:
            assert set(volume) == {"type", "source", "target", "read_only", "description"}
            assert volume["type"] in {"bind", "volume", "tmpfs"}
            assert volume["target"].startswith("/")
            assert volume["target"] not in volume_targets, (app_id, volume["target"])
            volume_targets.add(volume["target"])
            if volume["type"] == "bind":
                assert volume["source"].startswith("/")
            if volume["type"] == "volume" and volume["source"]:
                assert VOLUME_NAME_RE.match(volume["source"].replace("{{name}}", "app")), (
                    app_id,
                    volume["source"],
                )

        healthcheck = defaults["healthcheck"]
        assert set(healthcheck) == {
            "enabled",
            "command",
            "interval",
            "timeout",
            "retries",
            "start_period",
            "start_interval",
        }
        assert isinstance(healthcheck["enabled"], bool)
        if healthcheck["enabled"]:
            assert healthcheck["command"].strip()
            assert healthcheck["retries"] >= 1

    assert set(ALLOWED_ICONS) <= _ui_icon_keys()


def test_filter_and_payload_are_accent_insensitive_and_deep_copied():
    bancos = filter_apps(category="bancos", query="postgres")
    assert [item["id"] for item in bancos] == ["postgres", "adminer"]

    auth = filter_apps(query="autenticacao")
    auth_ids = [item["id"] for item in auth]
    assert "2fauth" in auth_ids
    assert "neo4j" in auth_ids

    security = filter_apps(query="seguranca")
    assert len(security) == EXPECTED_COUNTS["seguranca"]
    assert {item["id"] for item in security} == {
        "vaultwarden",
        "adguardhome",
        "openssh-server",
        "wireguard",
        "vault-dev",
        "2fauth",
    }
    midia = filter_apps(query="midia")
    assert len(midia) == EXPECTED_COUNTS["midia"]

    multi = filter_apps(query="  postgres   senha ")
    assert [item["id"] for item in multi] == ["postgres"]

    payload = catalog_payload(category="bancos")
    assert payload["category"] == "bancos"
    assert payload["filtered"] == 9
    assert payload["total"] == 52
    assert all(item["category"] == "bancos" for item in payload["items"])
    assert payload["category_counts"] == {"all": 52, **EXPECTED_COUNTS}

    normalized = catalog_payload(query="  postgres    senha ")
    assert normalized["query"] == "postgres senha"
    assert normalized["filtered"] == 1
    assert normalized["items"][0]["id"] == "postgres"

    truncated = catalog_payload(query="a" * 150)
    assert len(truncated["query"]) == 120
    assert truncated["filtered"] == 0

    # Filtros por categoria também são case-insensitive.
    assert len(filter_apps(category=" SEGURANCA ")) == EXPECTED_COUNTS["seguranca"]

    # Resultados são cópias profundas: alterar não afeta o catálogo global.
    original = copy.deepcopy(APP_BY_ID["postgres"])
    fetched = get_app("POSTGRES")
    fetched["name"] = "Alterado"
    fetched["versions"][0]["tag"] = "hack"
    fetched["defaults"]["env"].clear()
    fetched["defaults"]["volumes"][0]["source"] = "hack"
    assert APP_BY_ID["postgres"] == original

    filtered = filter_apps(category="bancos")
    filtered[0]["defaults"]["ports"][0]["host_port"] = "1"
    assert APP_BY_ID["postgres"] == original

    payload_copy = catalog_payload(category="bancos")
    payload_copy["items"][0]["name"] = "Outro"
    assert APP_BY_ID["postgres"] == original

    # get_app normaliza espaços e caixa.
    assert get_app("  POSTGRES  ")["id"] == "postgres"


def test_catalog_errors_for_invalid_category_and_unknown_app():
    for invalid in ("macos", " todos ", "seguranca;drop"):
        with pytest.raises(CatalogError):
            filter_apps(category=invalid)
        with pytest.raises(CatalogError):
            catalog_payload(category=invalid)

    for missing in ("nao-existe", "", "   ", "postgres;drop"):
        with pytest.raises(CatalogError):
            get_app(missing)


def test_resolve_postgres_placeholders_labels_and_healthcheck():
    spec = resolve_app_spec(
        "postgres",
        name="pg-principal",
        version="16",
        env={"POSTGRES_PASSWORD": "s3cr3t"},
    )
    assert isinstance(spec, ContainerSpec)
    assert spec.name == "pg-principal"
    assert spec.image == "postgres:16"
    assert spec.command == [] and spec.entrypoint == []
    assert spec.env == {
        "POSTGRES_PASSWORD": "s3cr3t",
        "POSTGRES_USER": "postgres",
        "POSTGRES_DB": "postgres",
    }
    assert spec.labels == {"dockpilot.app": "postgres", "dockpilot.app.version": "16"}
    assert spec.restart_policy == "unless-stopped"
    assert spec.start is True
    assert [(p.container_port, p.host_port, p.protocol) for p in spec.ports] == [
        ("5432", "5432", "tcp")
    ]
    assert len(spec.volumes) == 1
    volume = spec.volumes[0]
    assert volume.type == "volume"
    assert volume.source == "pg-principal-data"
    assert volume.target == "/var/lib/postgresql/data"
    assert volume.read_only is False
    assert spec.healthcheck.enabled is True
    assert spec.healthcheck.command == "pg_isready -U postgres -d postgres"
    assert spec.healthcheck.interval == "10s"
    assert spec.healthcheck.timeout == "5s"
    assert spec.healthcheck.retries == 5
    assert spec.healthcheck.start_period == "15s"

    custom = resolve_app_spec(
        "postgres",
        name="pg-custom",
        version="postgres:16-alpine",
        env={
            "POSTGRES_PASSWORD": "outra",
            "POSTGRES_USER": "appuser",
            "POSTGRES_DB": "meubanco",
        },
    )
    assert custom.image == "postgres:16-alpine"
    assert custom.labels["dockpilot.app.version"] == "16-alpine"
    assert custom.healthcheck.command == "pg_isready -U appuser -d meubanco"
    assert custom.volumes[0].source == "pg-custom-data"


def test_resolve_rejects_missing_required_invalid_name_env_and_version():
    with pytest.raises(CatalogError) as excinfo:
        resolve_app_spec("postgres")
    assert "POSTGRES_PASSWORD" in str(excinfo.value)

    with pytest.raises(CatalogError):
        resolve_app_spec("postgres", env={"POSTGRES_PASSWORD": "   "})

    for bad_name in ("-inicio", "com espaco", "x" * 129, "nome:invalido"):
        assert not NAME_RE.match(bad_name) or bad_name.startswith("-")
        with pytest.raises(CatalogError):
            resolve_app_spec("postgres", name=bad_name, env={"POSTGRES_PASSWORD": "x"})

    with pytest.raises(CatalogError):
        resolve_app_spec(
            "postgres",
            env={"POSTGRES_PASSWORD": "x", "BAD KEY": "1"},
        )
    with pytest.raises(CatalogError):
        resolve_app_spec(
            "postgres",
            env={"POSTGRES_PASSWORD": "x", "EXTRA": "linha\nquebrada"},
        )
    with pytest.raises(CatalogError):
        resolve_app_spec("postgres", version="99", env={"POSTGRES_PASSWORD": "x"})
    with pytest.raises(CatalogError):
        resolve_app_spec("nao-existe", env={"X": "1"})


def test_resolve_mysql_healthcheck_expansion():
    spec = resolve_app_spec(
        "mysql",
        name="mysql-app",
        env={
            "MYSQL_ROOT_PASSWORD": "rootpass",
            "MYSQL_DATABASE": "loja",
            "MYSQL_USER": "loja",
            "MYSQL_PASSWORD": "userpass",
        },
    )
    assert spec.image == "mysql:8.4"
    assert spec.env["MYSQL_ROOT_PASSWORD"] == "rootpass"
    assert spec.env["MYSQL_PASSWORD"] == "userpass"
    assert spec.healthcheck.enabled is True
    assert (
        spec.healthcheck.command
        == "mysqladmin ping -h 127.0.0.1 -u root -prootpass --silent"
    )
    assert spec.volumes[0].source == "mysql-app-data"
    assert spec.volumes[0].target == "/var/lib/mysql"


def test_resolve_2fauth_requires_app_key_with_exactly_32_chars():
    with pytest.raises(CatalogError) as excinfo:
        resolve_app_spec("2fauth")
    assert "APP_KEY" in str(excinfo.value)

    for bad in ("a" * 31, "a" * 33):
        with pytest.raises(CatalogError) as excinfo:
            resolve_app_spec("2fauth", env={"APP_KEY": bad})
        assert "32" in str(excinfo.value)

    key = "abcdefghijklmnopqrstuvwxyz012345"
    assert len(key) == 32
    spec = resolve_app_spec("2fauth", name="meu-2fa", env={"APP_KEY": key})
    assert spec.image == "2fauth/2fauth:5.5.0"
    assert spec.env["APP_KEY"] == key
    assert spec.env["APP_URL"] == "http://localhost:8000"
    assert spec.env["APP_ENV"] == "production"
    assert spec.volumes[0].source == "meu-2fa-data"
    assert spec.volumes[0].target == "/2fauth"
    assert [(p.container_port, p.host_port) for p in spec.ports] == [("8000", "8000")]
    assert spec.labels == {"dockpilot.app": "2fauth", "dockpilot.app.version": "5.5.0"}


def test_resolve_vault_dev_command_placeholder_and_caps():
    spec = resolve_app_spec(
        "vault-dev",
        env={"VAULT_DEV_ROOT_TOKEN_ID": "root-token-123"},
    )
    assert spec.image == "hashicorp/vault:1.19"
    assert spec.command == [
        "server",
        "-dev",
        "-dev-root-token-id=root-token-123",
        "-dev-listen-address=0.0.0.0:8200",
    ]
    assert spec.cap_add == ["IPC_LOCK"]
    assert spec.env["VAULT_DEV_ROOT_TOKEN_ID"] == "root-token-123"
    assert spec.env["VAULT_DEV_LISTEN_ADDRESS"] == "0.0.0.0:8200"
    assert spec.ports[0].container_port == "8200"


def test_resolve_wireguard_caps_sysctls_and_bind_volume():
    spec = resolve_app_spec("wireguard", name="wg-vpn")
    assert spec.image == "linuxserver/wireguard:latest"
    assert spec.cap_add == ["NET_ADMIN", "SYS_MODULE"]
    assert spec.sysctls == {
        "net.ipv4.conf.all.src_valid_mark": "1",
        "net.ipv4.ip_forward": "1",
    }
    assert [(v.type, v.source, v.target, v.read_only) for v in spec.volumes] == [
        ("volume", "wg-vpn-config", "/config", False),
        ("bind", "/lib/modules", "/lib/modules", True),
    ]
    assert spec.ports[0].protocol == "udp"
    assert spec.ports[0].host_port == "51820"
    assert spec.env["SERVERPORT"] == "51820"
    assert spec.env["INTERNAL_SUBNET"] == "10.13.13.0"


def test_resolve_openssh_adminer_neo4j_and_vaultwarden_defaults():
    with pytest.raises(CatalogError):
        resolve_app_spec("openssh-server")
    openssh = resolve_app_spec(
        "openssh-server",
        env={"USER_PASSWORD": "senha-ssh"},
    )
    assert openssh.image == "linuxserver/openssh-server:latest"
    assert openssh.ports[0].container_port == "2222"
    assert openssh.ports[0].host_port == "2222"
    assert openssh.env["USER_PASSWORD"] == "senha-ssh"
    assert openssh.env["USER_NAME"] == "docker"
    assert openssh.volumes[0].source == "openssh-server-config"

    adminer = resolve_app_spec("adminer")
    assert adminer.image == "adminer:latest"
    assert adminer.ports[0].container_port == "8080"
    assert adminer.ports[0].host_port == "8088"
    assert adminer.volumes == [] and adminer.env == {}
    assert adminer.labels == {"dockpilot.app": "adminer", "dockpilot.app.version": "latest"}

    neo4j = resolve_app_spec("neo4j")
    assert neo4j.image == "neo4j:5"
    assert neo4j.env == {"NEO4J_AUTH": "neo4j/dockpilot"}
    assert [(v.source, v.target) for v in neo4j.volumes] == [
        ("neo4j-data", "/data"),
        ("neo4j-logs", "/logs"),
    ]
    assert [(p.container_port, p.host_port) for p in neo4j.ports] == [
        ("7474", "7474"),
        ("7687", "7687"),
    ]

    vaultwarden = resolve_app_spec("vaultwarden")
    assert vaultwarden.image == "vaultwarden/server:1.35.4"
    assert "ADMIN_TOKEN" not in vaultwarden.env
    assert vaultwarden.env["SIGNUPS_ALLOWED"] == "true"
    assert vaultwarden.ports[0].host_port == "8222"
    assert vaultwarden.ports[0].container_port == "80"
    with_token = resolve_app_spec("vaultwarden", env={"ADMIN_TOKEN": "token-admin"})
    assert with_token.env["ADMIN_TOKEN"] == "token-admin"


def test_resolve_language_runtime_custom_volumes_and_options():
    spec = resolve_app_spec(
        "python",
        name="dev-py",
        version="3.12-slim",
        start=False,
        restart_policy="no",
        platform="linux/amd64",
        pull_policy="always",
        env={"CUSTOM_FLAG": "yes", "EMPTY": ""},
    )
    assert spec.image == "python:3.12-slim"
    assert spec.command == ["sleep", "infinity"]
    assert spec.start is False
    assert spec.restart_policy == "no"
    assert spec.platform == "linux/amd64"
    assert spec.pull_policy == "always"
    assert spec.env == {"CUSTOM_FLAG": "yes"}
    assert spec.labels == {"dockpilot.app": "python", "dockpilot.app.version": "3.12-slim"}
    assert spec.volumes == []

    custom = resolve_app_spec(
        "python",
        name="dev-py",
        volumes=[
            {
                "type": "volume",
                "source": "{{name}}-custom",
                "target": "/custom",
                "read_only": True,
                "description": "ignorada",
                "extra": "descartado",
            },
            {
                "type": "bind",
                "source": "/host/{{name}}",
                "target": "/workspace",
                "read_only": False,
            },
            {
                "type": "tmpfs",
                "source": "",
                "target": "/tmp",
                "tmpfs_options": "size=64m",
            },
        ],
    )
    assert [(v.type, v.source, v.target, v.read_only) for v in custom.volumes] == [
        ("volume", "dev-py-custom", "/custom", True),
        ("bind", "/host/dev-py", "/workspace", False),
        ("tmpfs", "", "/tmp", False),
    ]
    assert "description" not in custom.volumes[0].model_dump()
    assert "extra" not in custom.volumes[0].model_dump()
    assert custom.volumes[2].tmpfs_options == "size=64m"


def test_apps_api_endpoints_and_validation():
    app = create_app()
    with TestClient(app) as client:
        resp = client.get("/api/apps")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("application/json")
        assert resp.headers.get("cache-control") == "no-store"
        assert resp.headers.get("x-content-type-options") == "nosniff"
        body = resp.json()
        assert body["total"] == 52
        assert body["filtered"] == 52
        assert len(body["items"]) == 52
        assert len(body["categories"]) == 8
        assert body["category_counts"] == {"all": 52, **EXPECTED_COUNTS}
        assert body == catalog_payload()

        bancos = client.get("/api/apps", params={"category": "bancos"})
        assert bancos.status_code == 200
        assert bancos.json()["filtered"] == 9
        assert all(item["category"] == "bancos" for item in bancos.json()["items"])

        upper = client.get("/api/apps", params={"category": " SEGURANCA "})
        assert upper.status_code == 200
        assert upper.json()["category"] == "seguranca"
        assert upper.json()["filtered"] == 6

        search = client.get(
            "/api/apps",
            params={"category": "bancos", "q": "postgres"},
        )
        assert search.status_code == 200
        assert [item["id"] for item in search.json()["items"]] == ["postgres", "adminer"]

        accent = client.get("/api/apps", params={"q": "autenticacao"})
        assert accent.status_code == 200
        assert "2fauth" in [item["id"] for item in accent.json()["items"]]

        combined = client.get(
            "/api/apps",
            params={"category": "seguranca", "q": "2fauth"},
        )
        assert combined.status_code == 200
        assert [item["id"] for item in combined.json()["items"]] == ["2fauth"]

        empty = client.get(
            "/api/apps",
            params={"category": "web", "q": "postgres"},
        )
        assert empty.status_code == 200
        assert empty.json()["filtered"] == 0
        assert empty.json()["items"] == []

        xss = client.get("/api/apps", params={"q": "<script>alert(1)</script>"})
        assert xss.status_code == 200
        assert xss.json()["filtered"] == 0
        assert xss.json()["items"] == []

        detail = client.get("/api/apps/postgres")
        assert detail.status_code == 200
        assert detail.headers.get("cache-control") == "no-store"
        assert detail.json()["id"] == "postgres"
        assert detail.json()["reference"] == "postgres:17"
        assert detail.json() == get_app("postgres")

        assert client.get("/api/apps/POSTGRES").status_code == 200

        missing = client.get("/api/apps/nao-existe")
        assert missing.status_code == 404
        assert missing.json() == {"detail": "Aplicativo não encontrado no catálogo."}

        invalid = client.get("/api/apps", params={"category": "macos"})
        assert invalid.status_code == 422
        assert "Categoria inválida" in invalid.json()["detail"]

        too_long_category = client.get("/api/apps", params={"category": "x" * 33})
        assert too_long_category.status_code == 422
        assert "category" in too_long_category.json()["detail"]

        too_long_q = client.get("/api/apps", params={"q": "a" * 121})
        assert too_long_q.status_code == 422
        assert "q" in too_long_q.json()["detail"]

        max_q = client.get("/api/apps", params={"q": "a" * 120})
        assert max_q.status_code == 200
        assert max_q.json()["query"] == "a" * 120

        too_long_id = client.get(f"/api/apps/{'a' * 65}")
        assert too_long_id.status_code == 422


def test_apps_endpoint_requires_authentication(clean_auth_env):
    clean_auth_env.setenv("DOCKPILOT_AUTH", "ana:senha")
    app = create_app()
    assert app.state.auth is not None
    with TestClient(app, base_url="http://localhost") as client:
        for path in ("/api/apps", "/api/apps/postgres"):
            resp = client.get(path, follow_redirects=False)
            assert resp.status_code == 401, path
            assert resp.json() == {
                "detail": "Faça login para continuar.",
                "auth_required": True,
            }


def test_apps_audit_describe_action():
    assert describe_action("GET", "/api/apps") == ("app.list", "apps")
    assert describe_action("GET", "/api/apps/postgres") == ("app.view", "postgres")
    assert describe_action("GET", "/api/apps/nome%20com%20espaco") == (
        "app.view",
        "nome com espaco",
    )


def test_apps_frontend_contracts_and_static_assets():
    apps_js = _read("static/js/pages/apps.js")
    api_js = _read("static/js/api.js")
    app_js = _read("static/js/app.js")
    template = _read("templates/index.html")
    palette = _read("static/js/components/command-palette.js")
    help = _read("static/js/pages/help.js")

    # Estilos próprios carregados dinamicamente, sem tocar no template global.
    assert 'const APPS_CSS_HREF = "/static/css/app-catalog.css";' in apps_js
    assert "function ensureAppCatalogStyles()" in apps_js
    assert 'link.dataset.appCatalogCss = "true";' in apps_js
    assert "ensureAppCatalogStyles();" in apps_js
    assert "app-catalog.css" not in template
    assert "pages/apps.js" not in template

    # Rota, navegação, paleta de comandos e ajuda.
    assert 'import { appsPage } from "./pages/apps.js";' in app_js
    assert 're: /^\\/apps\\/?$/, nav: "apps", crumb: "Aplicações", title: "Aplicações", page: appsPage' in app_js
    assert 'href="#/apps" data-nav="apps"' in template
    assert "<span>Aplicações</span>" in template
    assert 'id: "page:apps"' in palette
    assert 'path: "/apps"' in palette
    assert "O que é o catálogo de Aplicações?" in help
    assert "catálogo de aplicações" in help.lower()

    # API helper e página.
    assert "apps: {" in api_js
    assert 'list: (category = "", q = "") => request(`/api/apps${qs({ category, q })}`)' in api_js
    assert 'get: (id) => request(`/api/apps/${enc(id)}`)' in api_js
    assert "export async function appsPage(ctx)" in apps_js
    assert 'pageEl.className = "page apps-page";' in apps_js
    assert "api.apps.list()" in apps_js
    assert "api.containers.list().catch(() => null)" in apps_js
    assert "ctx.view.replaceChildren(pageEl)" in apps_js

    # Catálogo: filtros, busca sem acento, categorias e estados.
    for marker in (
        "function foldText(value)",
        "function sanitizeCatalogPayload(data)",
        "function sanitizeAppItem(raw)",
        "function filteredApps()",
        "function renderCategories()",
        "function renderContent()",
        "function appCardHtml(item)",
        "data-apps-category=",
        "data-apps-action=\"refresh\"",
        "data-apps-action=\"details\"",
        "data-apps-action=\"copy-ref\"",
        "data-apps-action=\"deploy\"",
        "data-apps-action=\"retry\"",
        "data-apps-action=\"clear-filters\"",
        "52 aplicativos prontos em 8 categorias",
        "hasOpenOverlay()",
        "ctx.refreshChrome()",
        "silentRefresh: async () =>",
        "destroy: () =>",
    ):
        assert marker in apps_js, marker

    # Geração de segredos no navegador e persistência apenas de metadados.
    assert 'const DEPLOYMENTS_STORAGE_KEY = "dockpilot:apps:deployments:v1";' in apps_js
    assert "cryptoObj.getRandomValues(buffer)" in apps_js
    assert 'key === "APP_KEY" ? 32 : 40' in apps_js
    assert "function loadDeployments()" in apps_js
    assert "function saveDeployments(list)" in apps_js
    assert "function recordDeployment(entry)" in apps_js
    assert "deployedAt: appText(entry.deployedAt, 64)" in apps_js
    assert "localStorage" in apps_js

    # Deploy usa o fluxo existente de containers com preview mascarada.
    for marker in (
        "function renderTemplate(value, context)",
        "function unresolvedPlaceholder(value)",
        "function validateDeployState(app, state)",
        "function buildDeploySpec(app, state, { strict = false } = {})",
        "function maskSpecForPreview(spec, state)",
        "previewCommandText({ spec: masked })",
        "isSecretName(key)",
        "SECRET_MASK",
        "dockpilot.app.version",
        "function openDeployModal(app, options = {})",
        "function openAppDetailsModal(app, options = {})",
        "api.containers.create(payload)",
        "terminal: { shell: \"\", init_commands: [], env: {}, working_dir: \"\", run_init: true }",
        "modal.close();",
        "toast(res?.message || `Aplicativo '${app.name}' implantado com sucesso.`, \"success\")",
        "if (typeof onDeployed === \"function\") await onDeployed(",
        "data-deploy-action=\"add-env\"",
        "data-deploy-action=\"add-port\"",
        "data-deploy-action=\"add-volume\"",
        "data-deploy-action=\"toggle-secret\"",
        "data-deploy-action=\"generate-secret\"",
        "data-deploy-action=\"preview-tab\"",
        "data-deploy-action=\"copy-preview\"",
        "APP_KEY do 2FAuth deve ter exatamente 32 caracteres.",
        "data-deploy-field=\"name\"",
        "data-deploy-env-field=\"value\"",
        "data-deploy-port-field=\"container_port\"",
        "data-deploy-volume-field=\"target\"",
    ):
        assert marker in apps_js, marker

    # Escapes, ausência de handlers inline e ícones reais.
    assert not re.search(r"\son(?:click|error|load|mouseover|focus)\s*=", apps_js)
    assert apps_js.count("esc(") >= 60
    for match in re.finditer(r"rawHtml\(`([^`]*)`\)", apps_js):
        fragment = match.group(1)
        assert "item." not in fragment
        assert "img." not in fragment
        assert "${ref}" not in fragment

    ui_icons = _ui_icon_keys()
    literal_icons = set(re.findall(r'\bicon\("([a-z0-9-]+)"', apps_js))
    assert literal_icons
    assert literal_icons <= ui_icons, literal_icons - ui_icons

    # Catálogo do backend só usa ícones suportados pela UI.
    catalog_icons = {item["icon"] for item in APP_CATALOG}
    assert catalog_icons <= ui_icons, catalog_icons - ui_icons

    with TestClient(create_app()) as client:
        css = client.get("/static/css/app-catalog.css")
        assert css.status_code == 200
        assert css.headers["content-type"].startswith("text/css")
        assert ".apps-grid" in css.text
        assert ".app-card" in css.text
        assert ".app-deploy-modal" in css.text

        js = client.get("/static/js/pages/apps.js")
        assert js.status_code == 200
        assert "api.apps.list()" in js.text
        assert "data-app-catalog-css" in js.text

        api_resp = client.get("/static/js/api.js")
        assert api_resp.status_code == 200
        assert "/api/apps" in api_resp.text


def test_app_catalog_css_is_scoped_responsive_and_offline():
    css = _read("static/css/app-catalog.css")
    assert len(css) > 5000
    assert css.count("{") == css.count("}")
    assert "@import" not in css
    assert "http://" not in css and "https://" not in css
    assert "url(" not in css
    assert "<script" not in css.lower()

    for selector in (
        ".apps-hero",
        ".apps-hero-stats",
        ".apps-toolbar",
        ".apps-category-chips",
        ".apps-category-chip",
        ".apps-section",
        ".apps-grid",
        ".app-card",
        ".app-card-head",
        ".app-card-icon",
        ".app-card-desc",
        ".app-card-ref",
        ".app-card-meta",
        ".app-card-actions",
        ".app-tone-blue",
        ".app-tone-amber",
        ".app-tone-cyan",
        ".app-tone-green",
        ".app-tone-purple",
        ".app-tone-rose",
        ".app-tone-slate",
        ".app-details",
        ".app-details-hero",
        ".app-deploy",
        ".app-deploy-layout",
        ".app-deploy-env-row",
        ".app-deploy-port-row",
        ".app-deploy-volume-row",
        ".app-deploy-preview-card",
        ".app-deploy-code",
    ):
        assert selector in css, selector

    assert "@media (max-width: 1080px)" in css
    assert "@media (max-width: 820px)" in css
    assert "@media (max-width: 640px)" in css
    assert ".app-deploy-env-row.is-custom" in css
    assert ".app-preview-tab.active" in css
    assert ".apps-installed-badge" in css
