from __future__ import annotations

import copy
import re
import unicodedata
from typing import Any

from .models import (
    ContainerSpec,
    ENV_KEY_RE,
    NAME_RE,
    VOLUME_NAME_RE,
    validate_image_ref,
)

CATALOG_VERSION = "2026.12"

CATEGORY_IDS: tuple[str, ...] = (
    "linguagens",
    "bancos",
    "web",
    "devops",
    "monitoramento",
    "midia",
    "produtividade",
    "seguranca",
)

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
_TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,255}$")
_PLACEHOLDER_RE = re.compile(r"\{\{([A-Za-z_][A-Za-z0-9_.-]*)\}\}")

_TONES = frozenset({"amber", "blue", "cyan", "green", "purple", "rose", "slate"})

# Apenas ícones existentes em static/js/ui.js.
ALLOWED_ICONS = frozenset(
    {
        "activity",
        "box",
        "braces",
        "clock",
        "command",
        "cpu",
        "database",
        "folder",
        "globe",
        "hard-drive",
        "history",
        "image",
        "layers",
        "list",
        "monitor",
        "network",
        "rocket",
        "shield",
        "shield-check",
        "sliders",
        "sparkles",
        "terminal",
        "wifi",
        "wrench",
        "zap",
    }
)

CATEGORY_DEFS: tuple[dict[str, str], ...] = (
    {
        "id": "linguagens",
        "label": "Linguagens",
        "description": "Ambientes de desenvolvimento e runtimes para programar sem instalar ferramentas no host.",
        "icon": "braces",
        "tone": "blue",
    },
    {
        "id": "bancos",
        "label": "Bancos de dados",
        "description": "Bancos SQL e NoSQL, caches e ferramentas de administração prontos para subir em segundos.",
        "icon": "database",
        "tone": "cyan",
    },
    {
        "id": "web",
        "label": "Web e proxy",
        "description": "Servidores web, proxies reversos, CMS e servidores de arquivos.",
        "icon": "globe",
        "tone": "green",
    },
    {
        "id": "devops",
        "label": "DevOps",
        "description": "Interfaces de administração do Docker, Git, CI/CD, editor remoto e registro de imagens.",
        "icon": "rocket",
        "tone": "amber",
    },
    {
        "id": "monitoramento",
        "label": "Monitoramento",
        "description": "Métricas, dashboards, logs, disponibilidade e observabilidade.",
        "icon": "activity",
        "tone": "purple",
    },
    {
        "id": "midia",
        "label": "Mídia",
        "description": "Streaming, bibliotecas de música e filmes, sincronização de arquivos e podcasts.",
        "icon": "image",
        "tone": "rose",
    },
    {
        "id": "produtividade",
        "label": "Produtividade",
        "description": "Notas, marcadores, finanças pessoais e organização do dia a dia.",
        "icon": "list",
        "tone": "slate",
    },
    {
        "id": "seguranca",
        "label": "Segurança",
        "description": "Senhas, autenticação em dois fatores, VPN, DNS seguro e acesso remoto.",
        "icon": "shield",
        "tone": "rose",
    },
)

CATEGORY_MAP: dict[str, dict[str, str]] = {c["id"]: dict(c) for c in CATEGORY_DEFS}


class CatalogError(ValueError):
    pass


def _version(tag: str, label: str, size: str, recommended: bool = False) -> dict[str, Any]:
    return {"tag": tag, "label": label, "size": size, "recommended": recommended}


def _env(
    key: str,
    label: str = "",
    value: str = "",
    *,
    required: bool = False,
    secret: bool = False,
    generate: bool = False,
    hint: str = "",
) -> dict[str, Any]:
    return {
        "key": key,
        "label": label or key,
        "value": value,
        "required": bool(required),
        "secret": bool(secret),
        "generate": bool(generate),
        "hint": hint,
    }


def _port(
    container_port: str,
    host_port: str,
    *,
    protocol: str = "tcp",
    label: str = "",
) -> dict[str, Any]:
    return {
        "container_port": str(container_port),
        "host_port": str(host_port),
        "protocol": protocol,
        "label": label or f"Porta {container_port}",
        "host_ip": "",
    }


def _volume(
    target: str,
    source: str,
    *,
    type: str = "volume",
    read_only: bool = False,
    description: str = "",
) -> dict[str, Any]:
    return {
        "type": type,
        "source": source,
        "target": target,
        "read_only": bool(read_only),
        "description": description,
    }


def _app(
    *,
    id: str,
    name: str,
    category: str,
    repository: str,
    description: str,
    publisher: str,
    icon: str,
    tone: str,
    tags: list[str],
    versions: list[dict[str, Any]],
    official: bool = True,
    verified: bool = True,
    env: list[dict[str, Any]] | None = None,
    ports: list[dict[str, Any]] | None = None,
    volumes: list[dict[str, Any]] | None = None,
    command: list[str] | None = None,
    entrypoint: list[str] | None = None,
    restart_policy: str = "unless-stopped",
    cap_add: list[str] | None = None,
    sysctls: dict[str, str] | None = None,
    healthcheck: dict[str, Any] | None = None,
    notes: list[str] | None = None,
    interactive: bool = False,
    tty: bool = False,
) -> dict[str, Any]:
    return {
        "id": id,
        "name": name,
        "category": category,
        "repository": repository,
        "description": description,
        "publisher": publisher,
        "icon": icon,
        "tone": tone,
        "tags": tags,
        "versions": versions,
        "official": official,
        "verified": verified,
        "defaults": {
            "env": env or [],
            "ports": ports or [],
            "volumes": volumes or [],
            "command": command or [],
            "entrypoint": entrypoint or [],
            "restart_policy": restart_policy,
            "cap_add": cap_add or [],
            "sysctls": sysctls or {},
            "healthcheck": healthcheck or {},
            "interactive": interactive,
            "tty": tty,
        },
        "notes": notes or [],
    }


_RAW_ITEMS: tuple[dict[str, Any], ...] = (
    # ------------------------------------------------------------------
    # Linguagens
    # ------------------------------------------------------------------
    _app(
        id="python",
        name="Python",
        category="linguagens",
        repository="python",
        description="Ambiente Python oficial com interpretador, pip e shell para desenvolver, testar scripts e rodar projetos.",
        publisher="Docker Official Image",
        icon="braces",
        tone="blue",
        tags=["python", "linguagem", "dev", "pip", "runtime"],
        versions=[
            _version("3.12", "Python 3.12 (bookworm)", "~1,0 GB", True),
            _version("3.13", "Python 3.13 (bookworm)", "~1,05 GB"),
            _version("3.12-slim", "Python 3.12 slim", "~130 MB"),
            _version("3.11", "Python 3.11 (bookworm)", "~1,0 GB"),
        ],
        command=["sleep", "infinity"],
        notes=[
            "Container de desenvolvimento: use o terminal do DockPilot para rodar comandos Python.",
            "Monte a pasta do seu projeto em um volume adicional ou clone o repositório dentro do container.",
        ],
    ),
    _app(
        id="node",
        name="Node.js",
        category="linguagens",
        repository="node",
        description="Runtime Node.js oficial com npm e npx para aplicações JavaScript, TypeScript e ferramentas de front-end.",
        publisher="Docker Official Image",
        icon="braces",
        tone="green",
        tags=["node", "nodejs", "javascript", "npm", "dev", "runtime"],
        versions=[
            _version("22", "Node.js 22 (bookworm)", "~1,1 GB", True),
            _version("22-bookworm-slim", "Node.js 22 slim", "~220 MB"),
            _version("22-alpine", "Node.js 22 Alpine", "~145 MB"),
            _version("20-alpine", "Node.js 20 Alpine", "~135 MB"),
        ],
        command=["sleep", "infinity"],
        notes=[
            "Use o terminal integrado para executar npm, npx e testes.",
            "A imagem slim/Alpine é menor; a completa já traz compiladores para módulos nativos.",
        ],
    ),
    _app(
        id="golang",
        name="Go",
        category="linguagens",
        repository="golang",
        description="Toolchain Go oficial com compilador, módulos e ferramentas para compilar e testar serviços em Go.",
        publisher="Docker Official Image",
        icon="zap",
        tone="cyan",
        tags=["go", "golang", "linguagem", "dev", "compilador"],
        versions=[
            _version("1.24", "Go 1.24 (bookworm)", "~850 MB", True),
            _version("1.25", "Go 1.25 (bookworm)", "~880 MB"),
            _version("1.23", "Go 1.23 (bookworm)", "~820 MB"),
            _version("1.23-alpine", "Go 1.23 Alpine", "~270 MB"),
        ],
        command=["sleep", "infinity"],
        notes=["Ambiente de desenvolvimento para compilar e testar projetos Go sem instalar o toolchain no host."],
    ),
    _app(
        id="java",
        name="Java (Temurin)",
        category="linguagens",
        repository="eclipse-temurin",
        description="JDK Eclipse Temurin para compilar, testar e executar aplicações Java, Kotlin, Scala e ferramentas JVM.",
        publisher="Adoptium / Eclipse Foundation",
        icon="cpu",
        tone="amber",
        tags=["java", "jdk", "jvm", "temurin", "linguagem", "dev"],
        versions=[
            _version("21-jdk", "Temurin 21 (JDK completo)", "~480 MB", True),
            _version("17-jdk", "Temurin 17 (JDK completo)", "~470 MB"),
            _version("21-jre", "Temurin 21 (apenas runtime)", "~270 MB"),
        ],
        command=["sleep", "infinity"],
        notes=[
            "A variante JDK inclui javac e ferramentas de build; a JRE é indicada apenas para executar aplicações.",
        ],
    ),
    _app(
        id="rust",
        name="Rust",
        category="linguagens",
        repository="rust",
        description="Ambiente Rust oficial com rustc, cargo e demais ferramentas para desenvolvimento de sistemas.",
        publisher="Docker Official Image",
        icon="wrench",
        tone="rose",
        tags=["rust", "cargo", "linguagem", "dev", "compilador"],
        versions=[
            _version("1", "Rust 1 (bookworm)", "~1,4 GB", True),
            _version("1-slim", "Rust 1 slim", "~850 MB"),
            _version("1-bookworm", "Rust 1 (bookworm explícito)", "~1,4 GB"),
            _version("1.83", "Rust 1.83", "~1,3 GB"),
        ],
        command=["sleep", "infinity"],
        notes=["Use volumes para persistir o cache do Cargo e o código-fonte entre reinícios."],
    ),
    _app(
        id="php",
        name="PHP CLI",
        category="linguagens",
        repository="php",
        description="Interpretador PHP oficial em modo CLI com Composer disponível para instalação, scripts e testes.",
        publisher="Docker Official Image",
        icon="terminal",
        tone="purple",
        tags=["php", "cli", "composer", "linguagem", "dev"],
        versions=[
            _version("8.4-cli", "PHP 8.4 CLI", "~500 MB", True),
            _version("8.3-cli", "PHP 8.3 CLI", "~480 MB"),
            _version("8.2-cli", "PHP 8.2 CLI", "~470 MB"),
        ],
        command=["sleep", "infinity"],
        notes=["Esta imagem é somente CLI; para servir aplicações web combine com Nginx ou PHP-FPM."],
    ),
    _app(
        id="ruby",
        name="Ruby",
        category="linguagens",
        repository="ruby",
        description="Runtime Ruby oficial com gem e bundler para desenvolver e executar aplicações e scripts Ruby.",
        publisher="Docker Official Image",
        icon="braces",
        tone="rose",
        tags=["ruby", "rails", "gem", "linguagem", "dev"],
        versions=[
            _version("3.4", "Ruby 3.4 (bookworm)", "~900 MB", True),
            _version("3.3", "Ruby 3.3 (bookworm)", "~900 MB"),
            _version("3.4-slim", "Ruby 3.4 slim", "~180 MB"),
            _version("3.2", "Ruby 3.2 (bookworm)", "~850 MB"),
        ],
        command=["sleep", "infinity"],
        notes=["Ambiente de desenvolvimento para projetos Ruby e Rails; use o terminal para instalar gems."],
    ),
    _app(
        id="dotnet-sdk",
        name=".NET SDK",
        category="linguagens",
        repository="mcr.microsoft.com/dotnet/sdk",
        description="SDK oficial .NET para criar, compilar e testar aplicações C#, F#, ASP.NET e serviços multiplataforma.",
        publisher="Microsoft",
        icon="terminal",
        tone="purple",
        tags=["dotnet", ".net", "csharp", "sdk", "linguagem", "dev"],
        versions=[
            _version("9.0", ".NET SDK 9.0", "~850 MB", True),
            _version("8.0", ".NET SDK 8.0 (LTS)", "~800 MB"),
            _version("10.0", ".NET SDK 10.0", "~900 MB"),
        ],
        command=["sleep", "infinity"],
        notes=["Imagem oficial da Microsoft Registry (mcr.microsoft.com), sem rate limit do Docker Hub."],
    ),
    # ------------------------------------------------------------------
    # Bancos de dados
    # ------------------------------------------------------------------
    _app(
        id="postgres",
        name="PostgreSQL",
        category="bancos",
        repository="postgres",
        description="Banco de dados relacional PostgreSQL com volume persistente e credenciais geradas automaticamente.",
        publisher="Docker Official Image",
        icon="database",
        tone="blue",
        tags=["postgres", "postgresql", "sql", "banco", "database"],
        versions=[
            _version("17", "PostgreSQL 17", "~430 MB", True),
            _version("16", "PostgreSQL 16", "~420 MB"),
            _version("16-alpine", "PostgreSQL 16 Alpine", "~270 MB"),
            _version("15-alpine", "PostgreSQL 15 Alpine", "~250 MB"),
        ],
        env=[
            _env("POSTGRES_PASSWORD", "Senha do usuário", required=True, secret=True, generate=True),
            _env("POSTGRES_USER", "Usuário", "postgres"),
            _env("POSTGRES_DB", "Banco inicial", "postgres"),
        ],
        ports=[_port("5432", "5432", label="PostgreSQL")],
        volumes=[_volume("/var/lib/postgresql/data", "{{name}}-data", description="Dados do PostgreSQL")],
        healthcheck={
            "enabled": True,
            "command": "pg_isready -U {{POSTGRES_USER}} -d {{POSTGRES_DB}}",
            "interval": "10s",
            "timeout": "5s",
            "retries": 5,
            "start_period": "15s",
        },
        notes=[
            "Guardar a senha gerada: ela não é exibida novamente após a criação do container.",
            "Use o nome do container como host do banco em outros containers na mesma rede Docker.",
        ],
    ),
    _app(
        id="mysql",
        name="MySQL",
        category="bancos",
        repository="mysql",
        description="Banco de dados MySQL oficial com banco, usuário e senhas iniciais configuráveis.",
        publisher="Docker Official Image",
        icon="database",
        tone="amber",
        tags=["mysql", "sql", "banco", "database", "mariadb"],
        versions=[
            _version("8.4", "MySQL 8.4 LTS", "~600 MB", True),
            _version("8.0", "MySQL 8.0", "~600 MB"),
        ],
        env=[
            _env("MYSQL_ROOT_PASSWORD", "Senha do root", required=True, secret=True, generate=True),
            _env("MYSQL_DATABASE", "Banco inicial", "app"),
            _env("MYSQL_USER", "Usuário da aplicação", "app"),
            _env("MYSQL_PASSWORD", "Senha da aplicação", required=True, secret=True, generate=True),
        ],
        ports=[_port("3306", "3306", label="MySQL")],
        volumes=[_volume("/var/lib/mysql", "{{name}}-data", description="Dados do MySQL")],
        healthcheck={
            "enabled": True,
            "command": "mysqladmin ping -h 127.0.0.1 -u root -p{{MYSQL_ROOT_PASSWORD}} --silent",
            "interval": "10s",
            "timeout": "5s",
            "retries": 10,
            "start_period": "25s",
        },
        notes=["A senha do root e a senha do usuário da aplicação são geradas separadamente."],
    ),
    _app(
        id="mariadb",
        name="MariaDB",
        category="bancos",
        repository="mariadb",
        description="Banco de dados MariaDB compatível com MySQL, leve e com volume persistente.",
        publisher="Docker Official Image",
        icon="database",
        tone="cyan",
        tags=["mariadb", "mysql", "sql", "banco", "database"],
        versions=[
            _version("11", "MariaDB 11", "~400 MB", True),
            _version("lts", "MariaDB LTS", "~420 MB"),
            _version("10.11", "MariaDB 10.11", "~390 MB"),
        ],
        env=[
            _env("MARIADB_ROOT_PASSWORD", "Senha do root", required=True, secret=True, generate=True),
            _env("MARIADB_DATABASE", "Banco inicial", "app"),
            _env("MARIADB_USER", "Usuário da aplicação", "app"),
            _env("MARIADB_PASSWORD", "Senha da aplicação", required=True, secret=True, generate=True),
        ],
        ports=[_port("3306", "3306", label="MariaDB")],
        volumes=[_volume("/var/lib/mysql", "{{name}}-data", description="Dados do MariaDB")],
        notes=["Compatível com clientes e drivers MySQL."],
    ),
    _app(
        id="mongodb",
        name="MongoDB",
        category="bancos",
        repository="mongo",
        description="Banco de dados orientado a documentos MongoDB com usuário administrador e volume persistente.",
        publisher="Docker Official Image",
        icon="database",
        tone="green",
        tags=["mongo", "mongodb", "nosql", "banco", "database"],
        versions=[
            _version("8", "MongoDB 8", "~850 MB", True),
            _version("7", "MongoDB 7", "~800 MB"),
            _version("7.0", "MongoDB 7.0", "~800 MB"),
        ],
        env=[
            _env("MONGO_INITDB_ROOT_USERNAME", "Usuário root", "admin"),
            _env("MONGO_INITDB_ROOT_PASSWORD", "Senha do root", required=True, secret=True, generate=True),
        ],
        ports=[_port("27017", "27017", label="MongoDB")],
        volumes=[_volume("/data/db", "{{name}}-data", description="Dados do MongoDB")],
        notes=["As credenciais só são aplicadas na primeira inicialização de um volume vazio."],
    ),
    _app(
        id="redis",
        name="Redis",
        category="bancos",
        repository="redis",
        description="Cache e banco de dados em memória Redis com persistência AOF habilitada.",
        publisher="Docker Official Image",
        icon="zap",
        tone="rose",
        tags=["redis", "cache", "memoria", "banco", "queue"],
        versions=[
            _version("7-alpine", "Redis 7 Alpine", "~40 MB", True),
            _version("7", "Redis 7 (bookworm)", "~120 MB"),
            _version("6-alpine", "Redis 6 Alpine", "~35 MB"),
        ],
        ports=[_port("6379", "6379", label="Redis")],
        volumes=[_volume("/data", "{{name}}-data", description="Persistência do Redis")],
        command=["redis-server", "--appendonly", "yes"],
        notes=[
            "Sem senha por padrão. Exponha apenas em redes confiáveis ou configure autenticação.",
            "A persistência AOF grava os dados no volume nomeado.",
        ],
    ),
    _app(
        id="influxdb",
        name="InfluxDB",
        category="bancos",
        repository="influxdb",
        description="Banco de séries temporais InfluxDB 2 com configuração inicial automática de usuário, organização e bucket.",
        publisher="Docker Official Image",
        icon="activity",
        tone="purple",
        tags=["influxdb", "series temporais", "metricas", "banco", "iot"],
        versions=[
            _version("2.7", "InfluxDB 2.7", "~350 MB", True),
            _version("2", "InfluxDB 2 (linha 2.x)", "~350 MB"),
            _version("1.8", "InfluxDB 1.8 (legado)", "~250 MB"),
        ],
        env=[
            _env("DOCKER_INFLUXDB_INIT_MODE", "Modo de inicialização", "setup"),
            _env("DOCKER_INFLUXDB_INIT_USERNAME", "Usuário inicial", "admin"),
            _env("DOCKER_INFLUXDB_INIT_PASSWORD", "Senha inicial", required=True, secret=True, generate=True),
            _env("DOCKER_INFLUXDB_INIT_ORG", "Organização", "dockpilot"),
            _env("DOCKER_INFLUXDB_INIT_BUCKET", "Bucket inicial", "metrics"),
            _env("DOCKER_INFLUXDB_INIT_ADMIN_TOKEN", "Token administrativo", required=True, secret=True, generate=True),
        ],
        ports=[_port("8086", "8086", label="API HTTP / UI")],
        volumes=[_volume("/var/lib/influxdb2", "{{name}}-data", description="Dados do InfluxDB")],
        notes=["A imagem 1.8 ignora as variáveis DOCKER_INFLUXDB_INIT_*; use apenas se precisar de compatibilidade legada."],
    ),
    _app(
        id="clickhouse",
        name="ClickHouse",
        category="bancos",
        repository="clickhouse/clickhouse-server",
        description="Banco analítico colunar ClickHouse para consultas rápidas em grandes volumes de dados.",
        publisher="ClickHouse, Inc.",
        icon="activity",
        tone="amber",
        tags=["clickhouse", "olap", "analitico", "banco", "database"],
        versions=[
            _version("25.3", "ClickHouse 25.3 LTS", "~950 MB", True),
            _version("24.8", "ClickHouse 24.8 LTS", "~900 MB"),
            _version("latest", "ClickHouse (última)", "~950 MB"),
        ],
        env=[
            _env("CLICKHOUSE_DB", "Banco inicial", "default"),
            _env("CLICKHOUSE_USER", "Usuário", "default"),
            _env("CLICKHOUSE_PASSWORD", "Senha", required=True, secret=True, generate=True),
        ],
        ports=[
            _port("8123", "8123", label="HTTP"),
            _port("9000", "9000", label="TCP nativo"),
        ],
        volumes=[_volume("/var/lib/clickhouse", "{{name}}-data", description="Dados do ClickHouse")],
        notes=["Use a porta 8123 para consultas HTTP/interface e 9000 para clientes nativos."],
    ),
    _app(
        id="neo4j",
        name="Neo4j",
        category="bancos",
        repository="neo4j",
        description="Banco de dados em grafo Neo4j com interface web e protocolo Bolt.",
        publisher="Neo4j, Inc.",
        icon="network",
        tone="cyan",
        tags=["neo4j", "grafo", "graph", "banco", "database"],
        versions=[
            _version("5", "Neo4j 5", "~600 MB", True),
            _version("latest", "Neo4j (última)", "~600 MB"),
        ],
        env=[
            _env(
                "NEO4J_AUTH",
                "Autenticação (usuário/senha)",
                "neo4j/dockpilot",
                required=True,
                secret=True,
                hint="Formato usuário/senha. Troque a senha antes de expor o serviço.",
            ),
        ],
        ports=[
            _port("7474", "7474", label="Interface web"),
            _port("7687", "7687", label="Bolt"),
        ],
        volumes=[
            _volume("/data", "{{name}}-data", description="Dados do Neo4j"),
            _volume("/logs", "{{name}}-logs", description="Logs do Neo4j"),
        ],
        notes=["A senha padrão é apenas para uso local; altere-a em produção."],
    ),
    _app(
        id="adminer",
        name="Adminer",
        category="bancos",
        repository="adminer",
        description="Interface web leve para administrar PostgreSQL, MySQL, MariaDB, SQLite e outros bancos.",
        publisher="Adminer",
        icon="database",
        tone="slate",
        tags=["adminer", "banco", "gestao", "web", "mysql", "postgres"],
        versions=[
            _version("latest", "Adminer (última)", "~90 MB", True),
            _version("5", "Adminer 5", "~90 MB"),
        ],
        ports=[_port("8080", "8088", label="Interface web")],
        notes=[
            "O Adminer escuta na porta 8080 dentro do container.",
            "Informe o nome do container do banco (ex.: postgres) como servidor na tela de login.",
        ],
    ),
    # ------------------------------------------------------------------
    # Web e proxy
    # ------------------------------------------------------------------
    _app(
        id="nginx",
        name="Nginx",
        category="web",
        repository="nginx",
        description="Servidor web e proxy reverso Nginx com pasta de conteúdo estático montada do host.",
        publisher="Docker Official Image",
        icon="globe",
        tone="green",
        tags=["nginx", "web", "proxy", "http", "estatico"],
        versions=[
            _version("alpine", "Nginx Alpine", "~45 MB", True),
            _version("stable-alpine", "Nginx stable Alpine", "~45 MB"),
            _version("latest", "Nginx (bookworm)", "~190 MB"),
        ],
        ports=[_port("80", "8080", label="HTTP")],
        volumes=[
            _volume(
                "/usr/share/nginx/html",
                "/srv/nginx/html",
                type="bind",
                read_only=True,
                description="Conteúdo estático servido pelo Nginx",
            ),
        ],
        notes=["Coloque seus arquivos em /srv/nginx/html no host antes de iniciar."],
    ),
    _app(
        id="apache",
        name="Apache HTTP Server",
        category="web",
        repository="httpd",
        description="Servidor web Apache httpd oficial com diretório de documentos montado do host.",
        publisher="Docker Official Image",
        icon="globe",
        tone="rose",
        tags=["apache", "httpd", "web", "http", "estatico"],
        versions=[
            _version("2.4", "Apache HTTP Server 2.4", "~180 MB", True),
            _version("alpine", "Apache HTTP Server Alpine", "~65 MB"),
        ],
        ports=[_port("80", "8081", label="HTTP")],
        volumes=[
            _volume(
                "/usr/local/apache2/htdocs",
                "/srv/apache/htdocs",
                type="bind",
                read_only=True,
                description="Documentos servidos pelo Apache",
            ),
        ],
        notes=["Coloque seus arquivos em /srv/apache/htdocs no host."],
    ),
    _app(
        id="caddy",
        name="Caddy",
        category="web",
        repository="caddy",
        description="Servidor web moderno com HTTPS automático via Let's Encrypt e configuração simples.",
        publisher="Docker Official Image",
        icon="shield-check",
        tone="green",
        tags=["caddy", "web", "proxy", "https", "tls"],
        versions=[
            _version("2-alpine", "Caddy 2 Alpine", "~50 MB", True),
            _version("2", "Caddy 2 (bookworm)", "~110 MB"),
            _version("latest", "Caddy (última)", "~50 MB"),
        ],
        ports=[
            _port("80", "8082", label="HTTP"),
            _port("443", "8443", label="HTTPS"),
        ],
        volumes=[
            _volume("/data", "{{name}}-data", description="Certificados e dados do Caddy"),
            _volume("/config", "{{name}}-config", description="Configuração persistida do Caddy"),
        ],
        notes=["Por padrão serve a página de boas-vindas; monte um Caddyfile para configurar seus sites."],
    ),
    _app(
        id="traefik",
        name="Traefik",
        category="web",
        repository="traefik",
        description="Proxy reverso e balanceador moderno com descoberta automática de containers e dashboard web.",
        publisher="Docker Official Image",
        icon="network",
        tone="cyan",
        tags=["traefik", "proxy", "reverso", "docker", "dashboard"],
        versions=[
            _version("v3", "Traefik v3", "~160 MB", True),
            _version("latest", "Traefik (última)", "~160 MB"),
        ],
        ports=[
            _port("8080", "8083", label="Dashboard"),
            _port("80", "8084", label="HTTP"),
            _port("443", "8443", label="HTTPS"),
        ],
        volumes=[
            _volume(
                "/var/run/docker.sock",
                "/var/run/docker.sock",
                type="bind",
                read_only=True,
                description="Socket do Docker para descoberta de serviços",
            ),
        ],
        command=[
            "--api.dashboard=true",
            "--api.insecure=true",
            "--providers.docker=true",
            "--providers.docker.exposedbydefault=false",
            "--entrypoints.web.address=:80",
        ],
        notes=[
            "O dashboard fica em http://localhost:8083 sem autenticação; use apenas localmente ou proteja com proxy.",
            "Adicione labels traefik.enable=true nos containers que devem ser expostos.",
        ],
    ),
    _app(
        id="ghost",
        name="Ghost",
        category="web",
        repository="ghost",
        description="Plataforma de publicação e blog moderna com banco SQLite embutido e volume persistente.",
        publisher="Ghost Foundation",
        icon="globe",
        tone="purple",
        tags=["ghost", "blog", "cms", "publicacao", "web"],
        versions=[
            _version("5-alpine", "Ghost 5 Alpine", "~220 MB", True),
            _version("5", "Ghost 5 (bookworm)", "~350 MB"),
            _version("latest", "Ghost (última)", "~220 MB"),
        ],
        env=[
            _env("NODE_ENV", "Ambiente", "production"),
            _env("url", "URL pública", "http://localhost:2368"),
            _env("database__client", "Cliente do banco", "sqlite3"),
            _env("database__connection__filename", "Arquivo SQLite", "/var/lib/ghost/content/data/ghost.db"),
        ],
        ports=[_port("2368", "2368", label="Site e painel")],
        volumes=[_volume("/var/lib/ghost/content", "{{name}}-content", description="Conteúdo, temas e banco do Ghost")],
        notes=["Acesse /ghost para criar o administrador. Ajuste a URL pública conforme seu domínio."],
    ),
    _app(
        id="filebrowser",
        name="File Browser",
        category="web",
        repository="filebrowser/filebrowser",
        description="Gerenciador de arquivos web para navegar, enviar e baixar arquivos de pastas do servidor.",
        publisher="File Browser",
        icon="folder",
        tone="amber",
        tags=["filebrowser", "arquivos", "files", "web", "gestor"],
        versions=[
            _version("v2", "File Browser v2", "~40 MB", True),
            _version("latest", "File Browser (última)", "~40 MB"),
        ],
        ports=[_port("80", "8085", label="Interface web")],
        volumes=[
            _volume("/srv", "/srv/files", type="bind", description="Arquivos gerenciados pelo File Browser"),
            _volume("/database", "{{name}}-database", description="Banco de dados do File Browser"),
        ],
        notes=["As credenciais iniciais são admin / admin (ou admin / adminadmin em versões antigas)."],
    ),
    # ------------------------------------------------------------------
    # DevOps
    # ------------------------------------------------------------------
    _app(
        id="portainer",
        name="Portainer CE",
        category="devops",
        repository="portainer/portainer-ce",
        description="Interface gráfica completa para administrar containers, imagens, volumes, redes e stacks do Docker.",
        publisher="Portainer.io",
        icon="sliders",
        tone="blue",
        tags=["portainer", "docker", "gestao", "ui", "devops"],
        versions=[
            _version("lts", "Portainer CE LTS", "~280 MB", True),
            _version("latest", "Portainer CE (última)", "~280 MB"),
            _version("2.33.2", "Portainer CE 2.33.2", "~280 MB"),
        ],
        ports=[
            _port("9443", "9443", label="HTTPS"),
            _port("9000", "9000", label="HTTP legado"),
        ],
        volumes=[
            _volume(
                "/var/run/docker.sock",
                "/var/run/docker.sock",
                type="bind",
                description="Socket do Docker gerenciado pelo Portainer",
            ),
            _volume("/data", "{{name}}-data", description="Dados e usuários do Portainer"),
        ],
        notes=["No primeiro acesso crie o usuário administrador. Em produção prefira a porta HTTPS 9443."],
    ),
    _app(
        id="gitea",
        name="Gitea",
        category="devops",
        repository="gitea/gitea",
        description="Servidor Git leve com interface web, issues, pull requests e registro de pacotes.",
        publisher="Gitea",
        icon="layers",
        tone="green",
        tags=["gitea", "git", "repositorio", "devops", "scm"],
        versions=[
            _version("1", "Gitea 1.x", "~180 MB", True),
            _version("1.23", "Gitea 1.23", "~180 MB"),
            _version("latest", "Gitea (última)", "~180 MB"),
        ],
        env=[
            _env("GITEA__server__DOMAIN", "Domínio", "localhost"),
            _env("GITEA__server__ROOT_URL", "URL raiz", "http://localhost:3000/"),
            _env("GITEA__server__SSH_PORT", "Porta SSH externa", "2222"),
        ],
        ports=[
            _port("3000", "3000", label="Interface web"),
            _port("22", "2222", label="SSH Git"),
        ],
        volumes=[
            _volume("/data", "{{name}}-data", description="Repositórios e dados do Gitea"),
            _volume("/etc/gitea", "{{name}}-config", description="Configuração do Gitea"),
        ],
        notes=["Conclua a instalação inicial em /install e ajuste a URL raiz se usar outro domínio."],
    ),
    _app(
        id="jenkins",
        name="Jenkins",
        category="devops",
        repository="jenkins/jenkins",
        description="Servidor de automação CI/CD Jenkins com agente e volume persistente para jobs e plugins.",
        publisher="Jenkins Project",
        icon="wrench",
        tone="amber",
        tags=["jenkins", "ci", "cd", "build", "devops"],
        versions=[
            _version("lts", "Jenkins LTS", "~650 MB", True),
            _version("lts-jdk21", "Jenkins LTS (JDK 21)", "~650 MB"),
            _version("lts-jdk17", "Jenkins LTS (JDK 17)", "~640 MB"),
        ],
        ports=[
            _port("8080", "8080", label="Interface web"),
            _port("50000", "50000", label="Agentes JNLP"),
        ],
        volumes=[_volume("/var/jenkins_home", "{{name}}-home", description="Jobs, plugins e configuração do Jenkins")],
        notes=["A senha inicial do administrador aparece nos logs do container em /var/jenkins_home/secrets/initialAdminPassword."],
    ),
    _app(
        id="code-server",
        name="code-server",
        category="devops",
        repository="codercom/code-server",
        description="VS Code executado no navegador com terminal e extensões, protegido por senha.",
        publisher="Coder",
        icon="terminal",
        tone="purple",
        tags=["code-server", "vscode", "ide", "editor", "devops"],
        versions=[
            _version("latest", "code-server (última)", "~400 MB", True),
            _version("4.151.0-39", "code-server 4.151.0", "~400 MB"),
        ],
        env=[
            _env("PASSWORD", "Senha de acesso", required=True, secret=True, generate=True),
        ],
        ports=[_port("8080", "8443", label="Interface web")],
        volumes=[_volume("/home/coder", "{{name}}-home", description="Projetos, configurações e extensões")],
        notes=["Acesse a interface e informe a senha gerada. A senha fica visível no ambiente do container."],
    ),
    _app(
        id="registry",
        name="Docker Registry",
        category="devops",
        repository="registry",
        description="Registro privado de imagens Docker com remoção por tag habilitada e volume persistente.",
        publisher="Docker Official Image",
        icon="layers",
        tone="cyan",
        tags=["registry", "docker", "imagens", "registro", "devops"],
        versions=[
            _version("2", "Registry 2", "~25 MB", True),
            _version("2.8", "Registry 2.8", "~25 MB"),
            _version("latest", "Registry (última)", "~25 MB"),
        ],
        env=[_env("REGISTRY_STORAGE_DELETE_ENABLED", "Permitir exclusão", "true")],
        ports=[_port("5000", "5000", label="API do registro")],
        volumes=[_volume("/var/lib/registry", "{{name}}-data", description="Camadas e manifests do registro")],
        notes=[
            "Para enviar imagens por HTTP local adicione o endereço às insecure-registries do daemon Docker.",
            "Configure autenticação e TLS antes de expor o registro fora do host.",
        ],
    ),
    _app(
        id="dockge",
        name="Dockge",
        category="devops",
        repository="louislam/dockge",
        description="Gerenciador moderno de stacks Docker Compose com editor visual e terminal integrado.",
        publisher="Louis Lam",
        icon="sliders",
        tone="amber",
        tags=["dockge", "compose", "docker", "stacks", "devops"],
        versions=[
            _version("1", "Dockge 1.x", "~180 MB", True),
            _version("latest", "Dockge (última)", "~180 MB"),
        ],
        env=[_env("DOCKGE_STACKS_DIR", "Diretório de stacks", "/opt/stacks")],
        ports=[_port("5001", "5001", label="Interface web")],
        volumes=[
            _volume(
                "/var/run/docker.sock",
                "/var/run/docker.sock",
                type="bind",
                description="Socket do Docker gerenciado pelo Dockge",
            ),
            _volume("/opt/stacks", "/opt/stacks", type="bind", description="Arquivos compose.yaml das stacks"),
            _volume("/app/data", "{{name}}-data", description="Dados do Dockge"),
        ],
        notes=["As stacks criadas pelo Dockge ficam em /opt/stacks no host em formato compose.yaml."],
    ),
    # ------------------------------------------------------------------
    # Monitoramento
    # ------------------------------------------------------------------
    _app(
        id="uptime-kuma",
        name="Uptime Kuma",
        category="monitoramento",
        repository="louislam/uptime-kuma",
        description="Monitor de disponibilidade elegante com verificações HTTP, TCP, DNS, ping e notificações.",
        publisher="Louis Lam",
        icon="activity",
        tone="green",
        tags=["uptime", "kuma", "monitor", "disponibilidade", "status"],
        versions=[
            _version("1", "Uptime Kuma 1.x", "~260 MB", True),
            _version("2", "Uptime Kuma 2.x", "~300 MB"),
            _version("latest", "Uptime Kuma (última)", "~300 MB"),
        ],
        ports=[_port("3001", "3001", label="Interface web")],
        volumes=[_volume("/app/data", "{{name}}-data", description="Monitores, histórico e configurações")],
        notes=["Crie o usuário administrador no primeiro acesso."],
    ),
    _app(
        id="grafana",
        name="Grafana",
        category="monitoramento",
        repository="grafana/grafana",
        description="Plataforma de dashboards e visualização de métricas, logs e alertas.",
        publisher="Grafana Labs",
        icon="activity",
        tone="amber",
        tags=["grafana", "dashboard", "metricas", "observabilidade", "monitor"],
        versions=[_version("latest", "Grafana (última)", "~400 MB", True)],
        env=[
            _env("GF_SECURITY_ADMIN_USER", "Usuário administrador", "admin"),
            _env("GF_SECURITY_ADMIN_PASSWORD", "Senha do administrador", required=True, secret=True, generate=True),
        ],
        ports=[_port("3000", "3000", label="Interface web")],
        volumes=[_volume("/var/lib/grafana", "{{name}}-data", description="Dashboards, usuários e banco do Grafana")],
        notes=["Adicione o Prometheus como fonte de dados usando http://prometheus:9090 na mesma rede Docker."],
    ),
    _app(
        id="prometheus",
        name="Prometheus",
        category="monitoramento",
        repository="prom/prometheus",
        description="Sistema de monitoramento e séries temporais com coleta de métricas e linguagem PromQL.",
        publisher="Prometheus",
        icon="activity",
        tone="rose",
        tags=["prometheus", "metricas", "promql", "monitor", "series temporais"],
        versions=[
            _version("v3", "Prometheus v3", "~280 MB", True),
            _version("latest", "Prometheus (última)", "~280 MB"),
            _version("2.55.1", "Prometheus 2.55.1", "~270 MB"),
        ],
        ports=[_port("9090", "9090", label="Interface web e API")],
        volumes=[_volume("/prometheus", "{{name}}-data", description="Séries temporais do Prometheus")],
        command=[
            "--config.file=/etc/prometheus/prometheus.yml",
            "--storage.tsdb.path=/prometheus",
        ],
        notes=["A configuração padrão já coleta as métricas do próprio Prometheus. Monte um arquivo YAML para adicionar alvos."],
    ),
    _app(
        id="loki",
        name="Loki",
        category="monitoramento",
        repository="grafana/loki",
        description="Agregador de logs leve e escalável do ecossistema Grafana, inspirado no Prometheus.",
        publisher="Grafana Labs",
        icon="list",
        tone="purple",
        tags=["loki", "logs", "monitoramento", "grafana", "observabilidade"],
        versions=[
            _version("3", "Loki 3", "~120 MB", True),
            _version("latest", "Loki (última)", "~120 MB"),
            _version("3.1.0", "Loki 3.1.0", "~120 MB"),
        ],
        ports=[_port("3100", "3100", label="API HTTP")],
        volumes=[_volume("/loki", "{{name}}-data", description="Índices e chunks de logs do Loki")],
        command=["-config.file=/etc/loki/local-config.yaml"],
        notes=["Configure o Grafana com a fonte de dados Loki em http://loki:3100."],
    ),
    _app(
        id="netdata",
        name="Netdata",
        category="monitoramento",
        repository="netdata/netdata",
        description="Monitoramento em tempo real de CPU, memória, disco, rede e containers com dashboards detalhados.",
        publisher="Netdata",
        icon="monitor",
        tone="green",
        tags=["netdata", "monitor", "metricas", "desempenho", "real-time"],
        versions=[
            _version("stable", "Netdata stable", "~350 MB", True),
            _version("latest", "Netdata (última)", "~350 MB"),
        ],
        ports=[_port("19999", "19999", label="Dashboard web")],
        volumes=[
            _volume(
                "/var/run/docker.sock",
                "/var/run/docker.sock",
                type="bind",
                read_only=True,
                description="Socket do Docker para monitorar containers",
            ),
            _volume("/var/lib/netdata", "{{name}}-lib", description="Estado do agente Netdata"),
            _volume("/var/cache/netdata", "{{name}}-cache", description="Cache do agente Netdata"),
        ],
        cap_add=["SYS_PTRACE"],
        notes=["Algumas métricas avançadas de processos podem exigir permissões extras no host."],
    ),
    _app(
        id="dozzle",
        name="Dozzle",
        category="monitoramento",
        repository="amir20/dozzle",
        description="Visualizador de logs de containers em tempo real, leve e sem banco de dados.",
        publisher="Amir Raminfar",
        icon="terminal",
        tone="slate",
        tags=["dozzle", "logs", "containers", "monitor", "tempo real"],
        versions=[
            _version("v9", "Dozzle v9", "~25 MB", True),
            _version("latest", "Dozzle (última)", "~25 MB"),
            _version("v8", "Dozzle v8", "~25 MB"),
        ],
        env=[
            _env("DOZZLE_LEVEL", "Nível de log", "info"),
        ],
        ports=[_port("8080", "8086", label="Interface web")],
        volumes=[
            _volume(
                "/var/run/docker.sock",
                "/var/run/docker.sock",
                type="bind",
                read_only=True,
                description="Socket do Docker para leitura dos logs",
            ),
        ],
        notes=["O Dozzle acessa os logs diretamente pelo socket do Docker, sem gravar arquivos."],
    ),
    # ------------------------------------------------------------------
    # Mídia
    # ------------------------------------------------------------------
    _app(
        id="jellyfin",
        name="Jellyfin",
        category="midia",
        repository="jellyfin/jellyfin",
        description="Servidor de mídia open source para organizar e transmitir filmes, séries e músicas.",
        publisher="Jellyfin",
        icon="monitor",
        tone="purple",
        tags=["jellyfin", "midia", "filmes", "series", "streaming"],
        versions=[
            _version("10.10", "Jellyfin 10.10", "~550 MB", True),
            _version("latest", "Jellyfin (última)", "~550 MB"),
        ],
        ports=[_port("8096", "8096", label="Interface web")],
        volumes=[
            _volume("/config", "{{name}}-config", description="Configuração e banco do Jellyfin"),
            _volume("/cache", "{{name}}-cache", description="Cache de imagens e transcodificação"),
            _volume("/media", "/srv/media", type="bind", read_only=True, description="Biblioteca de mídia do host"),
        ],
        notes=["Coloque filmes, séries e músicas em /srv/media e adicione as bibliotecas no assistente inicial."],
    ),
    _app(
        id="navidrome",
        name="Navidrome",
        category="midia",
        repository="deluan/navidrome",
        description="Servidor de streaming de música pessoal compatível com Subsonic e de baixo consumo.",
        publisher="Navidrome",
        icon="activity",
        tone="cyan",
        tags=["navidrome", "musica", "streaming", "subsonic", "midia"],
        versions=[_version("latest", "Navidrome (última)", "~180 MB", True)],
        env=[
            _env("ND_LOGLEVEL", "Nível de log", "info"),
            _env("ND_SCANSCHEDULE", "Intervalo de varredura", "1h"),
        ],
        ports=[_port("4533", "4533", label="Interface web")],
        volumes=[
            _volume(
                "/music",
                "/srv/music",
                type="bind",
                read_only=True,
                description="Biblioteca de músicas do host",
            ),
            _volume("/data", "{{name}}-data", description="Banco de dados e cache do Navidrome"),
        ],
        notes=["Coloque seus arquivos de música em /srv/music no host."],
    ),
    _app(
        id="plex",
        name="Plex Media Server",
        category="midia",
        repository="linuxserver/plex",
        description="Servidor de mídia Plex com transcodificação e organização automática de filmes e séries.",
        publisher="LinuxServer.io",
        icon="monitor",
        tone="amber",
        tags=["plex", "midia", "filmes", "series", "streaming"],
        versions=[_version("latest", "Plex Media Server (última)", "~500 MB", True)],
        env=[
            _env("PUID", "UID do host", "1000"),
            _env("PGID", "GID do host", "1000"),
            _env("TZ", "Fuso horário", "UTC"),
            _env("VERSION", "Canal de atualização", "docker"),
        ],
        ports=[_port("32400", "32400", label="Interface web")],
        volumes=[
            _volume("/config", "{{name}}-config", description="Configuração e metadados do Plex"),
            _volume("/media", "/srv/media", type="bind", read_only=True, description="Biblioteca de mídia do host"),
        ],
        notes=["Acesse http://localhost:32400/web para associar o servidor à sua conta Plex."],
    ),
    _app(
        id="syncthing",
        name="Syncthing",
        category="midia",
        repository="syncthing/syncthing",
        description="Sincronização contínua e descentralizada de arquivos entre dispositivos, com interface web.",
        publisher="Syncthing",
        icon="wifi",
        tone="blue",
        tags=["syncthing", "sincronizacao", "arquivos", "p2p", "backup"],
        versions=[_version("latest", "Syncthing (última)", "~110 MB", True)],
        ports=[
            _port("8384", "8384", label="Interface web"),
            _port("22000", "22000", protocol="tcp", label="Sincronização TCP"),
            _port("22000", "22000", protocol="udp", label="Sincronização UDP"),
            _port("21027", "21027", protocol="udp", label="Descoberta local"),
        ],
        volumes=[
            _volume("/var/syncthing/config", "{{name}}-config", description="Configuração e certificados do Syncthing"),
        ],
        notes=["Adicione pastas compartilhadas pela interface e monte volumes extras para os dados sincronizados."],
    ),
    _app(
        id="audiobookshelf",
        name="Audiobookshelf",
        category="midia",
        repository="advplyr/audiobookshelf",
        description="Servidor de audiolivros e podcasts com streaming, aplicativos móveis e biblioteca organizada.",
        publisher="Audiobookshelf",
        icon="layers",
        tone="rose",
        tags=["audiobookshelf", "audiolivros", "podcast", "midia", "streaming"],
        versions=[_version("latest", "Audiobookshelf (última)", "~350 MB", True)],
        ports=[_port("80", "13378", label="Interface web")],
        volumes=[
            _volume("/config", "{{name}}-config", description="Configuração e banco do Audiobookshelf"),
            _volume("/metadata", "{{name}}-metadata", description="Capas e metadados"),
            _volume(
                "/audiobooks",
                "/srv/audiobooks",
                type="bind",
                read_only=True,
                description="Audiolivros e podcasts do host",
            ),
        ],
        notes=["Coloque seus audiolivros em /srv/audiobooks e configure as bibliotecas no painel."],
    ),
    _app(
        id="owncast",
        name="Owncast",
        category="midia",
        repository="owncast/owncast",
        description="Servidor de transmissão ao vivo com chat integrado, alternativa aberta ao streaming proprietário.",
        publisher="Owncast",
        icon="rocket",
        tone="purple",
        tags=["owncast", "streaming", "live", "rtmp", "midia"],
        versions=[_version("latest", "Owncast (última)", "~120 MB", True)],
        ports=[
            _port("8080", "8087", label="Site e chat"),
            _port("1935", "1935", label="RTMP ingest"),
        ],
        volumes=[_volume("/app/data", "{{name}}-data", description="Configuração, banco e gravações do Owncast")],
        notes=["Configure a transmissão OBS para rtmp://localhost:1935/live e a chave definida no painel admin."],
    ),
    # ------------------------------------------------------------------
    # Produtividade
    # ------------------------------------------------------------------
    _app(
        id="memos",
        name="Memos",
        category="produtividade",
        repository="neosmemo/memos",
        description="Bloco de notas leve e rápido com markdown, tags e API, focado em privacidade.",
        publisher="usememos",
        icon="list",
        tone="amber",
        tags=["memos", "notas", "markdown", "produtividade", "diario"],
        versions=[
            _version("stable", "Memos stable", "~50 MB", True),
            _version("0.25", "Memos 0.25", "~50 MB"),
            _version("0.24", "Memos 0.24", "~50 MB"),
        ],
        ports=[_port("5230", "5230", label="Interface web")],
        volumes=[_volume("/var/opt/memos", "{{name}}-data", description="Notas, anexos e banco do Memos")],
        notes=["A imagem usa a tag stable (não existe tag latest no Docker Hub)."],
    ),
    _app(
        id="triliumnext",
        name="TriliumNext Notes",
        category="produtividade",
        repository="triliumnext/trilium",
        description="Aplicativo de notas hierárquicas com editor rico, busca avançada e sincronização.",
        publisher="TriliumNext",
        icon="layers",
        tone="blue",
        tags=["trilium", "notas", "wiki", "produtividade", "conhecimento"],
        versions=[_version("latest", "TriliumNext (última)", "~180 MB", True)],
        env=[_env("TZ", "Fuso horário", "UTC")],
        ports=[_port("8080", "8089", label="Interface web")],
        volumes=[
            _volume("/home/node/trilium-data", "{{name}}-notes", description="Notas e banco do TriliumNext"),
        ],
        notes=["Configure a senha do administrador no primeiro acesso."],
    ),
    _app(
        id="linkding",
        name="Linkding",
        category="produtividade",
        repository="sissbruecker/linkding",
        description="Gerenciador de favoritos e links com tags, busca, arquivamento e integração com navegadores.",
        publisher="Sascha Ißbrücker",
        icon="folder",
        tone="green",
        tags=["linkding", "favoritos", "bookmarks", "links", "produtividade"],
        versions=[_version("latest", "Linkding (última)", "~90 MB", True)],
        env=[
            _env("LD_SUPERUSER_NAME", "Usuário administrador", "admin"),
            _env("LD_SUPERUSER_PASSWORD", "Senha do administrador", required=True, secret=True, generate=True),
        ],
        ports=[_port("9090", "9091", label="Interface web")],
        volumes=[_volume("/etc/linkding/data", "{{name}}-data", description="Favoritos, tags e banco do Linkding")],
        notes=["Faça login com o usuário e a senha definidos acima."],
    ),
    _app(
        id="actual-budget",
        name="Actual Budget",
        category="produtividade",
        repository="actualbudget/actual-server",
        description="Aplicativo de controle financeiro pessoal com orçamento por categorias e sincronização local.",
        publisher="Actual Budget",
        icon="sliders",
        tone="cyan",
        tags=["actual", "financas", "orcamento", "dinheiro", "produtividade"],
        versions=[
            _version("25.12.0", "Actual Server 25.12.0", "~140 MB", True),
            _version("latest", "Actual Server (última)", "~140 MB"),
            _version("25.11.0", "Actual Server 25.11.0", "~140 MB"),
        ],
        ports=[_port("5006", "5006", label="Interface web")],
        volumes=[_volume("/data", "{{name}}-data", description="Orçamentos, arquivos e configurações")],
        notes=["Crie o arquivo de orçamento no primeiro acesso. Os dados ficam no volume nomeado."],
    ),
    _app(
        id="grocy",
        name="Grocy",
        category="produtividade",
        repository="linuxserver/grocy",
        description="Gerenciador doméstico de estoque, compras, tarefas, receitas e consumo de produtos.",
        publisher="LinuxServer.io",
        icon="list",
        tone="green",
        tags=["grocy", "estoque", "compras", "casa", "produtividade"],
        versions=[_version("latest", "Grocy (última)", "~220 MB", True)],
        env=[
            _env("PUID", "UID do host", "1000"),
            _env("PGID", "GID do host", "1000"),
            _env("TZ", "Fuso horário", "UTC"),
        ],
        ports=[_port("80", "9283", label="Interface web")],
        volumes=[_volume("/config", "{{name}}-config", description="Configuração e banco do Grocy")],
        notes=["O login inicial padrão é admin / admin; altere a senha em seguida."],
    ),
    # ------------------------------------------------------------------
    # Segurança
    # ------------------------------------------------------------------
    _app(
        id="vaultwarden",
        name="Vaultwarden",
        category="seguranca",
        repository="vaultwarden/server",
        description="Servidor compatível com Bitwarden, leve e escrito em Rust, para senhas e segredos pessoais.",
        publisher="Vaultwarden",
        icon="shield-check",
        tone="blue",
        tags=["vaultwarden", "bitwarden", "senhas", "seguranca", "cofre"],
        versions=[
            _version("1.35.4", "Vaultwarden 1.35.4", "~90 MB", True),
            _version("latest", "Vaultwarden (última)", "~90 MB"),
            _version("1.35.3", "Vaultwarden 1.35.3", "~90 MB"),
        ],
        env=[
            _env("ADMIN_TOKEN", "Token do painel admin", secret=True, generate=True, hint="Opcional; deixe em branco para desativar o painel administrativo."),
            _env("SIGNUPS_ALLOWED", "Permitir cadastros", "true", hint="Desative após criar sua conta."),
        ],
        ports=[_port("80", "8222", label="Interface web")],
        volumes=[_volume("/data", "{{name}}-data", description="Cofre, anexos e banco do Vaultwarden")],
        notes=["Crie sua conta no primeiro acesso e depois defina SIGNUPS_ALLOWED=false."],
    ),
    _app(
        id="adguardhome",
        name="AdGuard Home",
        category="seguranca",
        repository="adguard/adguardhome",
        description="Servidor DNS com bloqueio de anúncios e rastreadores para toda a rede doméstica.",
        publisher="AdGuard",
        icon="shield",
        tone="green",
        tags=["adguard", "dns", "bloqueio", "anuncios", "seguranca"],
        versions=[_version("latest", "AdGuard Home (última)", "~80 MB", True)],
        ports=[
            _port("3000", "3080", label="Painel web inicial"),
            _port("53", "53", protocol="tcp", label="DNS TCP"),
            _port("53", "53", protocol="udp", label="DNS UDP"),
        ],
        volumes=[
            _volume("/opt/adguardhome/work", "{{name}}-work", description="Dados e estatísticas do AdGuard Home"),
            _volume("/opt/adguardhome/conf", "{{name}}-conf", description="Configuração do AdGuard Home"),
        ],
        notes=[
            "A porta 53 UDP/TCP precisa estar livre no host. O assistente inicial usa a porta 3000 do container (3080 no host).",
            "Aponte o DNS dos dispositivos para o IP do host para filtrar toda a rede.",
        ],
    ),
    _app(
        id="openssh-server",
        name="OpenSSH Server",
        category="seguranca",
        repository="linuxserver/openssh-server",
        description="Servidor OpenSSH isolado em container para acesso seguro e encaminhamento de portas.",
        publisher="LinuxServer.io",
        icon="terminal",
        tone="slate",
        tags=["ssh", "openssh", "acesso remoto", "seguranca", "terminal"],
        versions=[_version("latest", "OpenSSH Server (última)", "~75 MB", True)],
        env=[
            _env("PUID", "UID do host", "1000"),
            _env("PGID", "GID do host", "1000"),
            _env("TZ", "Fuso horário", "UTC"),
            _env("USER_NAME", "Usuário SSH", "docker"),
            _env("USER_PASSWORD", "Senha SSH", required=True, secret=True, generate=True),
            _env("PASSWORD_ACCESS", "Aceitar senha", "true"),
            _env("SUDO_ACCESS", "Permitir sudo", "false"),
        ],
        ports=[_port("2222", "2222", label="SSH")],
        volumes=[_volume("/config", "{{name}}-config", description="Chaves e configuração do OpenSSH")],
        notes=["Conecte com: ssh -p 2222 docker@localhost. A porta interna do LinuxServer é 2222 (não 22)."],
    ),
    _app(
        id="wireguard",
        name="WireGuard",
        category="seguranca",
        repository="linuxserver/wireguard",
        description="Servidor VPN WireGuard rápido e moderno com geração de configurações e QR codes no painel.",
        publisher="LinuxServer.io",
        icon="wifi",
        tone="purple",
        tags=["wireguard", "vpn", "seguranca", "tunel", "remoto"],
        versions=[_version("latest", "WireGuard (última)", "~110 MB", True)],
        env=[
            _env("PUID", "UID do host", "1000"),
            _env("PGID", "GID do host", "1000"),
            _env("TZ", "Fuso horário", "UTC"),
            _env("SERVERURL", "URL/IP público do servidor", "auto"),
            _env("SERVERPORT", "Porta pública", "51820"),
            _env("INTERNAL_SUBNET", "Sub-rede interna", "10.13.13.0"),
            _env("PEERS", "Quantidade de clientes", "1"),
            _env("PEERDNS", "DNS dos clientes", "auto"),
        ],
        ports=[_port("51820", "51820", protocol="udp", label="WireGuard UDP")],
        volumes=[
            _volume("/config", "{{name}}-config", description="Chaves e configurações dos clientes"),
            _volume(
                "/lib/modules",
                "/lib/modules",
                type="bind",
                read_only=True,
                description="Módulos do kernel do host",
            ),
        ],
        cap_add=["NET_ADMIN", "SYS_MODULE"],
        sysctls={
            "net.ipv4.conf.all.src_valid_mark": "1",
            "net.ipv4.ip_forward": "1",
        },
        notes=[
            "Requer privilégios de rede (NET_ADMIN/SYS_MODULE) e acesso aos módulos do kernel do host.",
            "Ajuste SERVERURL para o IP ou domínio público antes de usar os clientes.",
        ],
    ),
    _app(
        id="vault-dev",
        name="HashiCorp Vault (dev)",
        category="seguranca",
        repository="hashicorp/vault",
        description="Servidor de segredos HashiCorp Vault em modo de desenvolvimento para testes locais e integração.",
        publisher="HashiCorp",
        icon="shield",
        tone="amber",
        tags=["vault", "segredos", "secrets", "hashicorp", "seguranca"],
        versions=[
            _version("1.19", "Vault 1.19", "~150 MB", True),
            _version("latest", "Vault (última)", "~150 MB"),
            _version("1.18", "Vault 1.18", "~150 MB"),
        ],
        env=[
            _env("VAULT_DEV_ROOT_TOKEN_ID", "Token root de desenvolvimento", required=True, secret=True, generate=True),
            _env("VAULT_DEV_LISTEN_ADDRESS", "Endereço de escuta", "0.0.0.0:8200"),
        ],
        ports=[_port("8200", "8200", label="API e interface web")],
        command=[
            "server",
            "-dev",
            "-dev-root-token-id={{VAULT_DEV_ROOT_TOKEN_ID}}",
            "-dev-listen-address=0.0.0.0:8200",
        ],
        cap_add=["IPC_LOCK"],
        notes=[
            "O modo dev mantém os segredos em memória e usa o token root informado; não use para dados importantes.",
            "A interface web fica em http://localhost:8200/ui e aceita o token gerado.",
        ],
    ),
    _app(
        id="2fauth",
        name="2FAuth",
        category="seguranca",
        repository="2fauth/2fauth",
        description="Gerenciador de autenticação em dois fatores (TOTP/HOTP) auto-hospedado com interface web e API.",
        publisher="Bubka",
        icon="shield-check",
        tone="rose",
        tags=["2fauth", "2fa", "totp", "otp", "seguranca"],
        versions=[
            _version("5.5.0", "2FAuth 5.5.0", "~140 MB", True),
            _version("latest", "2FAuth (última)", "~140 MB"),
            _version("5.4.0", "2FAuth 5.4.0", "~140 MB"),
        ],
        env=[
            _env(
                "APP_KEY",
                "Chave da aplicação",
                required=True,
                secret=True,
                generate=True,
                hint="String aleatória de exatamente 32 caracteres. Guarde-a para não perder o acesso aos dados criptografados.",
            ),
            _env("APP_URL", "URL pública", "http://localhost:8000"),
            _env("APP_ENV", "Ambiente", "production"),
        ],
        ports=[_port("8000", "8000", label="Interface web")],
        volumes=[_volume("/2fauth", "{{name}}-data", description="Banco SQLite, anexos e logs do 2FAuth")],
        notes=[
            "A imagem roda como usuário 1000:1000; o volume nomeado já é criado com as permissões corretas.",
            "Crie o usuário administrador no primeiro acesso e guarde a APP_KEY.",
        ],
    ),
)


def _clean(value: Any, label: str, *, max_len: int = 600) -> str:
    text = str(value if value is not None else "").strip()
    if not text:
        raise CatalogError(f"{label} não pode ser vazio.")
    if len(text) > max_len or any(ord(ch) < 32 for ch in text):
        raise CatalogError(f"{label} inválido no catálogo.")
    return text


def _validate_reference(reference: str) -> str:
    ref = validate_image_ref(reference)
    if ref != reference or not _REF_RE.match(ref):
        raise CatalogError(f"Referência de imagem inválida no catálogo: {reference!r}")
    if "//" in ref or ref.endswith(("/", ":")):
        raise CatalogError(f"Referência de imagem inválida no catálogo: {reference!r}")
    return ref


def _build_versions(repository: str, raw_versions: Any, app_id: str) -> list[dict[str, Any]]:
    if not isinstance(raw_versions, (list, tuple)) or not raw_versions:
        raise CatalogError(f"Aplicativo {app_id!r} sem versões.")
    versions: list[dict[str, Any]] = []
    seen_tags: set[str] = set()
    seen_refs: set[str] = set()
    for raw in raw_versions:
        if not isinstance(raw, dict):
            raise CatalogError(f"Versão inválida em {app_id!r}.")
        tag = str(raw.get("tag") or "").strip()
        label = str(raw.get("label") or tag).strip()
        size = str(raw.get("size") or "Tamanho variável").strip()
        recommended = bool(raw.get("recommended"))
        if not _TAG_RE.match(tag):
            raise CatalogError(f"Tag inválida em {app_id!r}: {tag!r}")
        reference = _validate_reference(f"{repository}:{tag}")
        if tag in seen_tags or reference in seen_refs:
            raise CatalogError(f"Versão duplicada em {app_id!r}: {tag!r}")
        seen_tags.add(tag)
        seen_refs.add(reference)
        versions.append(
            {
                "tag": tag,
                "reference": reference,
                "label": _clean(label, f"Rótulo da versão de {app_id}", max_len=160),
                "size": _clean(size, f"Tamanho da versão de {app_id}", max_len=80),
                "recommended": recommended,
            }
        )
    if not any(v["recommended"] for v in versions):
        versions[0]["recommended"] = True
    if sum(1 for v in versions if v["recommended"]) > 1:
        raise CatalogError(f"Aplicativo {app_id!r} tem mais de uma versão recomendada.")
    versions.sort(key=lambda v: (not v["recommended"],))
    return versions


def _build_env(raw_env: Any, app_id: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in raw_env or []:
        if not isinstance(raw, dict):
            raise CatalogError(f"Variável inválida em {app_id!r}.")
        key = str(raw.get("key") or "").strip()
        if not ENV_KEY_RE.match(key) or len(key) > 128:
            raise CatalogError(f"Chave de ambiente inválida em {app_id!r}: {key!r}")
        if key in seen:
            raise CatalogError(f"Chave de ambiente duplicada em {app_id!r}: {key!r}")
        seen.add(key)
        value = str(raw.get("value") or "")
        if len(value) > 32768 or any(ch in value for ch in "\x00\r\n"):
            raise CatalogError(f"Valor padrão inválido para {key} em {app_id!r}.")
        result.append(
            {
                "key": key,
                "label": _clean(raw.get("label") or key, f"Rótulo da variável {key}", max_len=120),
                "value": value,
                "required": bool(raw.get("required")),
                "secret": bool(raw.get("secret")),
                "generate": bool(raw.get("generate")),
                "hint": str(raw.get("hint") or "").strip()[:240],
            }
        )
    return result


def _build_ports(raw_ports: Any, app_id: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for raw in raw_ports or []:
        if not isinstance(raw, dict):
            raise CatalogError(f"Porta inválida em {app_id!r}.")
        container_port = str(raw.get("container_port") or "").strip()
        host_port = str(raw.get("host_port") or "").strip()
        protocol = str(raw.get("protocol") or "tcp").strip()
        if not container_port.isdigit() or not 1 <= int(container_port) <= 65535:
            raise CatalogError(f"Porta do container inválida em {app_id!r}: {container_port!r}")
        if host_port and (not host_port.isdigit() or not 1 <= int(host_port) <= 65535):
            raise CatalogError(f"Porta do host inválida em {app_id!r}: {host_port!r}")
        if protocol not in ("tcp", "udp", "sctp"):
            raise CatalogError(f"Protocolo inválido em {app_id!r}: {protocol!r}")
        key = (container_port, protocol)
        if key in seen:
            raise CatalogError(f"Porta duplicada em {app_id!r}: {container_port}/{protocol}")
        seen.add(key)
        result.append(
            {
                "container_port": container_port,
                "host_port": host_port,
                "protocol": protocol,
                "label": _clean(raw.get("label") or f"Porta {container_port}", f"Rótulo da porta em {app_id}", max_len=80),
                "host_ip": "",
            }
        )
    return result


def _build_volumes(raw_volumes: Any, app_id: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen_targets: set[str] = set()
    for raw in raw_volumes or []:
        if not isinstance(raw, dict):
            raise CatalogError(f"Volume inválido em {app_id!r}.")
        volume_type = str(raw.get("type") or "volume").strip()
        if volume_type not in ("bind", "volume", "tmpfs"):
            raise CatalogError(f"Tipo de volume inválido em {app_id!r}: {volume_type!r}")
        source = str(raw.get("source") or "").strip()
        target = str(raw.get("target") or "").strip()
        if not target.startswith("/") or ":" in target or any(ord(ch) < 32 for ch in target):
            raise CatalogError(f"Destino de volume inválido em {app_id!r}: {target!r}")
        if target in seen_targets:
            raise CatalogError(f"Destino de volume duplicado em {app_id!r}: {target!r}")
        seen_targets.add(target)
        if volume_type == "bind":
            if not source.startswith("/") or ":" in source or any(ord(ch) < 32 for ch in source):
                raise CatalogError(f"Origem bind inválida em {app_id!r}: {source!r}")
        elif volume_type == "volume" and source:
            test_source = source.replace("{{name}}", "app")
            if not VOLUME_NAME_RE.match(test_source):
                raise CatalogError(f"Nome de volume inválido em {app_id!r}: {source!r}")
        result.append(
            {
                "type": volume_type,
                "source": source,
                "target": target,
                "read_only": bool(raw.get("read_only")),
                "description": str(raw.get("description") or "").strip()[:240],
            }
        )
    return result


def _build_healthcheck(raw: Any, app_id: str) -> dict[str, Any]:
    if not raw:
        return {
            "enabled": False,
            "command": "",
            "interval": "30s",
            "timeout": "30s",
            "retries": 3,
            "start_period": "",
            "start_interval": "",
        }
    if not isinstance(raw, dict):
        raise CatalogError(f"Healthcheck inválido em {app_id!r}.")
    return {
        "enabled": bool(raw.get("enabled")),
        "command": str(raw.get("command") or "").strip(),
        "interval": str(raw.get("interval") or "30s").strip(),
        "timeout": str(raw.get("timeout") or "30s").strip(),
        "retries": int(raw.get("retries") or 3),
        "start_period": str(raw.get("start_period") or "").strip(),
        "start_interval": str(raw.get("start_interval") or "").strip(),
    }


def _build_app(raw: dict[str, Any]) -> dict[str, Any]:
    app_id = str(raw.get("id") or "").strip()
    if not _ID_RE.match(app_id):
        raise CatalogError(f"ID de aplicativo inválido no catálogo: {app_id!r}")
    category = str(raw.get("category") or "").strip()
    if category not in CATEGORY_MAP:
        raise CatalogError(f"Categoria inválida em {app_id!r}: {category!r}")
    repository = _clean(raw.get("repository"), f"Repositório de {app_id}", max_len=256)
    if not _REF_RE.match(repository) or ":" in repository:
        raise CatalogError(f"Repositório inválido em {app_id!r}: {repository!r}")
    versions = _build_versions(repository, raw.get("versions"), app_id)
    default_version = next(v for v in versions if v["recommended"])

    tags: list[str] = []
    for raw_tag in raw.get("tags") or []:
        tag_text = _clean(raw_tag, f"Tag de busca de {app_id}", max_len=80).lower()
        if tag_text not in tags:
            tags.append(tag_text)

    tone = str(raw.get("tone") or "amber").strip()
    if tone not in _TONES:
        raise CatalogError(f"Tom visual inválido em {app_id!r}: {tone!r}")
    icon = str(raw.get("icon") or "box").strip()
    if icon not in ALLOWED_ICONS:
        raise CatalogError(f"Ícone inválido em {app_id!r}: {icon!r}")

    defaults_raw = raw.get("defaults") or {}
    defaults = {
        "env": _build_env(defaults_raw.get("env"), app_id),
        "ports": _build_ports(defaults_raw.get("ports"), app_id),
        "volumes": _build_volumes(defaults_raw.get("volumes"), app_id),
        "command": [str(token) for token in (defaults_raw.get("command") or [])],
        "entrypoint": [str(token) for token in (defaults_raw.get("entrypoint") or [])],
        "restart_policy": str(defaults_raw.get("restart_policy") or "unless-stopped"),
        "cap_add": [str(item) for item in (defaults_raw.get("cap_add") or [])],
        "sysctls": {str(k): str(v) for k, v in (defaults_raw.get("sysctls") or {}).items()},
        "healthcheck": _build_healthcheck(defaults_raw.get("healthcheck"), app_id),
        "interactive": bool(defaults_raw.get("interactive")),
        "tty": bool(defaults_raw.get("tty")),
    }
    if defaults["restart_policy"] not in ("no", "always", "unless-stopped", "on-failure"):
        raise CatalogError(f"Política de reinício inválida em {app_id!r}.")
    for token in [*defaults["command"], *defaults["entrypoint"]]:
        if not token or len(token) > 4096 or any(ord(ch) < 32 for ch in token):
            raise CatalogError(f"Comando inválido em {app_id!r}.")

    notes: list[str] = []
    for note in raw.get("notes") or []:
        text = _clean(note, f"Nota de {app_id}", max_len=400)
        if text not in notes:
            notes.append(text)

    category_def = CATEGORY_MAP[category]
    return {
        "id": app_id,
        "name": _clean(raw.get("name"), f"Nome de {app_id}", max_len=80),
        "repository": repository,
        "reference": default_version["reference"],
        "category": category,
        "category_label": category_def["label"],
        "category_tone": category_def["tone"],
        "description": _clean(raw.get("description"), f"Descrição de {app_id}", max_len=640),
        "publisher": _clean(raw.get("publisher"), f"Publicador de {app_id}", max_len=120),
        "icon": icon,
        "tone": tone,
        "tags": tags,
        "official": bool(raw.get("official")),
        "verified": bool(raw.get("verified")),
        "versions": versions,
        "size": default_version["size"],
        "defaults": defaults,
        "notes": notes,
    }


def _render_template(value: str, context: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        return context.get(name, match.group(0))

    return _PLACEHOLDER_RE.sub(replace, value)


def _sample_env(item: dict[str, Any]) -> dict[str, str]:
    env: dict[str, str] = {"name": "dockpilot-sample"}
    for entry in item["defaults"]["env"]:
        value = entry["value"]
        if not value and entry["required"]:
            value = "x" * 32 if entry["key"] == "APP_KEY" else "dockpilot-sample-secret"
        if value:
            env[entry["key"]] = value
    return env


def _resolve_item(
    app: dict[str, Any],
    *,
    version: str = "",
    name: str = "",
    env: dict[str, str] | None = None,
    ports: list[dict[str, Any]] | None = None,
    volumes: list[dict[str, Any]] | None = None,
    start: bool = True,
    restart_policy: str = "",
    platform: str = "",
    pull_policy: str = "",
) -> ContainerSpec:
    defaults = app["defaults"]

    selected_version = None
    requested_version = str(version or "").strip()
    if requested_version:
        for candidate in app["versions"]:
            if requested_version in (candidate["tag"], candidate["reference"]):
                selected_version = candidate
                break
        if selected_version is None:
            raise CatalogError(f"Versão não encontrada para {app['name']}: {requested_version!r}")
    else:
        selected_version = next(v for v in app["versions"] if v["recommended"])

    container_name = str(name or app["id"]).strip()
    if not NAME_RE.match(container_name):
        raise CatalogError(f"Nome de container inválido: {container_name!r}")

    overrides = dict(env or {})
    for key, value in overrides.items():
        if not ENV_KEY_RE.match(str(key)) or any(ch in str(value) for ch in "\x00\r\n"):
            raise CatalogError(f"Variável de ambiente inválida: {key!r}")

    raw_env: dict[str, str] = {}
    for entry in defaults["env"]:
        key = entry["key"]
        value = overrides.get(key, entry["value"])
        value = str(value if value is not None else "")
        if entry["required"] and not value.strip():
            raise CatalogError(f"Informe a variável obrigatória {key} ({entry['label']}).")
        if app["id"] == "2fauth" and key == "APP_KEY" and len(value) != 32:
            raise CatalogError("APP_KEY do 2FAuth deve ter exatamente 32 caracteres.")
        if value or key in overrides:
            raw_env[key] = value
    extra_keys = set(overrides) - {entry["key"] for entry in defaults["env"]}
    for key in sorted(extra_keys):
        value = str(overrides[key] if overrides[key] is not None else "")
        if any(ch in value for ch in "\x00\r\n"):
            raise CatalogError(f"Variável de ambiente inválida: {key!r}")
        if value:
            raw_env[key] = value

    context: dict[str, str] = {"name": container_name, **raw_env}
    rendered_env = {key: _render_template(value, context) for key, value in raw_env.items()}
    context.update(rendered_env)
    rendered_env = {key: _render_template(value, context) for key, value in rendered_env.items()}
    context.update(rendered_env)

    def render_token(token: str, *, label: str = "comando") -> str:
        rendered = _render_template(token, context)
        match = _PLACEHOLDER_RE.search(rendered)
        if match:
            missing = match.group(1)
            raise CatalogError(f"Variável não definida para o {label}: {missing}")
        return rendered

    command = [render_token(token) for token in defaults["command"]]
    entrypoint = [render_token(token) for token in defaults["entrypoint"]]

    if ports is None:
        resolved_ports = [
            {
                "host_ip": port.get("host_ip", ""),
                "host_port": port.get("host_port", ""),
                "container_port": port.get("container_port", ""),
                "protocol": port.get("protocol", "tcp"),
            }
            for port in defaults["ports"]
        ]
    else:
        resolved_ports = [dict(port) for port in ports]

    if volumes is None:
        source_volumes = defaults["volumes"]
    else:
        source_volumes = volumes
    resolved_volumes: list[dict[str, Any]] = []
    for volume in source_volumes:
        volume_type = str(volume.get("type") or "volume")
        item: dict[str, Any] = {
            "type": volume_type,
            "source": str(volume.get("source") or ""),
            "target": str(volume.get("target") or ""),
            "read_only": bool(volume.get("read_only")),
        }
        if volume.get("tmpfs_options"):
            item["tmpfs_options"] = str(volume["tmpfs_options"])
        if volume_type != "tmpfs" and item["source"]:
            item["source"] = render_token(item["source"], label="volume")
        if item["target"]:
            item["target"] = render_token(item["target"], label="volume")
        resolved_volumes.append(item)

    healthcheck = dict(defaults["healthcheck"])
    if healthcheck.get("enabled"):
        healthcheck["command"] = render_token(healthcheck.get("command", ""))

    labels = {
        "dockpilot.app": app["id"],
        "dockpilot.app.version": selected_version["tag"],
    }
    spec_data: dict[str, Any] = {
        "name": container_name,
        "image": selected_version["reference"],
        "command": command,
        "entrypoint": entrypoint,
        "restart_policy": restart_policy or defaults["restart_policy"],
        "interactive": defaults["interactive"],
        "tty": defaults["tty"],
        "start": bool(start),
        "platform": platform,
        "pull_policy": pull_policy,
        "env": rendered_env,
        "labels": labels,
        "ports": resolved_ports,
        "volumes": resolved_volumes,
        "cap_add": list(defaults["cap_add"]),
        "sysctls": dict(defaults["sysctls"]),
        "healthcheck": healthcheck,
    }
    try:
        return ContainerSpec.model_validate(spec_data)
    except Exception as exc:
        raise CatalogError(f"Configuração inválida para {app['name']}: {exc}") from exc


def resolve_app_spec(
    app_id: str,
    *,
    version: str = "",
    name: str = "",
    env: dict[str, str] | None = None,
    ports: list[dict[str, Any]] | None = None,
    volumes: list[dict[str, Any]] | None = None,
    start: bool = True,
    restart_policy: str = "",
    platform: str = "",
    pull_policy: str = "",
) -> ContainerSpec:
    """Resolve os padrões de um aplicativo do catálogo em um ContainerSpec válido."""
    app = APP_BY_ID.get(str(app_id or "").strip().lower())
    if app is None:
        raise CatalogError(f"Aplicativo não encontrado: {app_id!r}")
    return _resolve_item(
        app,
        version=version,
        name=name,
        env=env,
        ports=ports,
        volumes=volumes,
        start=start,
        restart_policy=restart_policy,
        platform=platform,
        pull_policy=pull_policy,
    )


def _build_catalog() -> tuple[dict[str, Any], ...]:
    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_refs: set[str] = set()
    for raw in _RAW_ITEMS:
        item = _build_app(raw)
        if item["id"] in seen_ids:
            raise CatalogError(f"ID duplicado no catálogo: {item['id']!r}")
        for version in item["versions"]:
            if version["reference"] in seen_refs:
                raise CatalogError(f"Referência duplicada no catálogo: {version['reference']!r}")
            seen_refs.add(version["reference"])
        seen_ids.add(item["id"])
        items.append(item)
    # Valida cada aplicativo com os padrões resolvidos em um ContainerSpec real.
    for item in items:
        probe_env = _sample_env(item)
        _resolve_item(item, env=probe_env)
    return tuple(items)


APP_CATALOG: tuple[dict[str, Any], ...] = _build_catalog()
APP_BY_ID: dict[str, dict[str, Any]] = {item["id"]: item for item in APP_CATALOG}


def _fold(text: Any) -> str:
    normalized = unicodedata.normalize("NFKD", str(text if text is not None else ""))
    return "".join(ch for ch in normalized if not unicodedata.combining(ch)).lower()


def _haystack(item: dict[str, Any]) -> str:
    parts: list[str] = [
        item["id"],
        item["name"],
        item["reference"],
        item["repository"],
        item["description"],
        item["publisher"],
        item["category_label"],
        *item["tags"],
        *item["notes"],
    ]
    for version in item["versions"]:
        parts.extend([version["tag"], version["reference"], version["label"]])
    for entry in item["defaults"]["env"]:
        parts.extend([entry["key"], entry["label"]])
    return _fold(" ".join(parts))


_HAYSTACKS: dict[str, str] = {item["id"]: _haystack(item) for item in APP_CATALOG}


def category_defs() -> list[dict[str, Any]]:
    counts = {cid: 0 for cid in CATEGORY_IDS}
    for item in APP_CATALOG:
        counts[item["category"]] += 1
    return [{**CATEGORY_MAP[cid], "count": counts[cid]} for cid in CATEGORY_IDS]


def filter_apps(*, category: str | None = None, query: str = "") -> list[dict[str, Any]]:
    selected = (category or "").strip().lower()
    if selected and selected not in CATEGORY_MAP:
        raise CatalogError(f"Categoria inválida: {category!r}")
    terms = [term for term in _fold(query).split() if term]
    result: list[dict[str, Any]] = []
    for item in APP_CATALOG:
        if selected and item["category"] != selected:
            continue
        haystack = _HAYSTACKS[item["id"]]
        if terms and not all(term in haystack for term in terms):
            continue
        result.append(copy.deepcopy(item))
    return result


def get_app(app_id: str) -> dict[str, Any]:
    item = APP_BY_ID.get(str(app_id or "").strip().lower())
    if item is None:
        raise CatalogError(f"Aplicativo não encontrado: {app_id!r}")
    return copy.deepcopy(item)


def catalog_payload(*, category: str | None = None, query: str = "") -> dict[str, Any]:
    selected = (category or "").strip().lower()
    if selected and selected not in CATEGORY_MAP:
        raise CatalogError(f"Categoria inválida: {category!r}")
    clean_query = " ".join(str(query or "").split())[:120]
    items = filter_apps(category=selected or None, query=clean_query)
    categories = category_defs()
    counts = {"all": len(APP_CATALOG), **{c["id"]: c["count"] for c in categories}}
    return {
        "version": CATALOG_VERSION,
        "categories": categories,
        "category_counts": counts,
        "items": items,
        "total": counts["all"],
        "filtered": len(items),
        "category": selected,
        "query": clean_query,
    }
