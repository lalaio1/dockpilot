from __future__ import annotations

import copy
import re
import unicodedata
from typing import Any

from .models import validate_image_ref

CATALOG_VERSION = "2026.12"

CATEGORY_IDS: tuple[str, ...] = ("windows", "linux", "outros")
OS_IDS: tuple[str, ...] = ("windows", "linux", "multi")

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
_TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,255}$")

CATEGORY_DEFS: tuple[dict[str, str], ...] = (
    {
        "id": "windows",
        "label": "Windows",
        "description": "Imagens de containers Windows: Server Core, Nano Server, .NET Framework e runtime .NET.",
        "icon": "monitor",
        "tone": "blue",
    },
    {
        "id": "linux",
        "label": "Linux",
        "description": "Distribuições e serviços essenciais para containers Linux, de bases mínimas a bancos de dados.",
        "icon": "terminal",
        "tone": "amber",
    },
    {
        "id": "outros",
        "label": "Outros",
        "description": "Utilitários de diagnóstico, imagens multi-plataforma (Linux/Windows) e alternativas diversas.",
        "icon": "box",
        "tone": "purple",
    },
)

CATEGORY_MAP: dict[str, dict[str, str]] = {c["id"]: dict(c) for c in CATEGORY_DEFS}

OS_LABELS: dict[str, str] = {
    "windows": "Windows",
    "linux": "Linux",
    "multi": "Multi-plataforma",
}

_TONES = frozenset({"amber", "blue", "cyan", "green", "purple", "rose", "slate"})

WINDOWS_NOTE = (
    "Requer host Windows com containers Windows (Docker Desktop em modo Windows containers "
    "ou Windows Server). Não executa em hosts Linux."
)
WINDOWS_ARCH = ["amd64"]


class CatalogError(ValueError):
    pass


def _version(tag: str, label: str, size: str, recommended: bool = False) -> dict[str, Any]:
    return {"tag": tag, "label": label, "size": size, "recommended": recommended}


_RAW_ITEMS: tuple[dict[str, Any], ...] = (
    {
        "id": "windows-servercore",
        "name": "Windows Server Core",
        "repository": "mcr.microsoft.com/windows/servercore",
        "category": "windows",
        "os": "windows",
        "description": (
            "Imagem base oficial da Microsoft com o Windows Server em modo Core (sem interface "
            "gráfica). Indicada para aplicações .NET Framework, serviços e servidores que precisam "
            "das APIs do Windows."
        ),
        "versions": (
            _version("ltsc2022", "Windows Server 2022 (LTSC 2022)", "~2,2 GB", True),
            _version("ltsc2025", "Windows Server 2025 (LTSC 2025)", "~2,4 GB"),
            _version("ltsc2019", "Windows Server 2019 (LTSC 2019)", "~2,4 GB"),
        ),
        "tags": ["windows", "servercore", "microsoft", "ltsc2022", "ltsc2025", "base", "dotnet"],
        "official": True,
        "verified": True,
        "publisher": "Microsoft",
        "icon": "monitor",
        "tone": "blue",
        "architectures": WINDOWS_ARCH,
        "platform_note": WINDOWS_NOTE,
        "example_command": "",
    },
    {
        "id": "windows-nanoserver",
        "name": "Windows Nano Server",
        "repository": "mcr.microsoft.com/windows/nanoserver",
        "category": "windows",
        "os": "windows",
        "description": (
            "Imagem Windows mínima e leve, sem interface gráfica e com superfície reduzida. "
            "Feita para aplicações .NET compiladas para Nano Server e containers que exigem "
            "poucos recursos. Não inclui shell completo."
        ),
        "versions": (
            _version("ltsc2022", "Windows Server 2022 (LTSC 2022)", "~123 MB", True),
            _version("ltsc2019", "Windows Server 2019 (LTSC 2019)", "~110 MB"),
            _version("ltsc2025", "Windows Server 2025 (LTSC 2025)", "~195 MB"),
        ),
        "tags": ["windows", "nanoserver", "microsoft", "minimalista", "leve", "dotnet", "ltsc2022"],
        "official": True,
        "verified": True,
        "publisher": "Microsoft",
        "icon": "box",
        "tone": "blue",
        "architectures": WINDOWS_ARCH,
        "platform_note": WINDOWS_NOTE + " A variante Nano Server não possui shell completo.",
        "example_command": "",
    },
    {
        "id": "windows-server",
        "name": "Windows Server (completo)",
        "repository": "mcr.microsoft.com/windows/server",
        "category": "windows",
        "os": "windows",
        "description": (
            "Imagem base completa do Windows Server, com mais componentes e APIs que o Server "
            "Core. É bem maior; use quando a aplicação exige recursos ausentes nas imagens menores."
        ),
        "versions": (
            _version("ltsc2022", "Windows Server 2022 (LTSC 2022)", "~4,5 GB", True),
            _version("ltsc2025", "Windows Server 2025 (LTSC 2025)", "~6,7 GB"),
        ),
        "tags": ["windows", "server", "completo", "full", "microsoft", "ltsc2022"],
        "official": True,
        "verified": True,
        "publisher": "Microsoft",
        "icon": "monitor",
        "tone": "blue",
        "architectures": WINDOWS_ARCH,
        "platform_note": WINDOWS_NOTE,
        "example_command": "",
    },
    {
        "id": "dotnet-framework-runtime",
        "name": ".NET Framework Runtime",
        "repository": "mcr.microsoft.com/dotnet/framework/runtime",
        "category": "windows",
        "os": "windows",
        "description": (
            "Runtime oficial do .NET Framework 4.8/4.8.1 para containers Windows. Execute "
            "aplicações .NET Framework existentes sem instalar o runtime no host."
        ),
        "versions": (
            _version("4.8-windowsservercore-ltsc2022", ".NET Framework 4.8 · Server Core 2022", "~2,4 GB", True),
            _version("4.8.1-windowsservercore-ltsc2022", ".NET Framework 4.8.1 · Server Core 2022", "~2,9 GB"),
            _version("4.8.1-windowsservercore-ltsc2025", ".NET Framework 4.8.1 · Server Core 2025", "~2,5 GB"),
        ),
        "tags": ["windows", "dotnet", ".net framework", "microsoft", "runtime", "4.8", "4.8.1"],
        "official": True,
        "verified": True,
        "publisher": "Microsoft",
        "icon": "layers",
        "tone": "cyan",
        "architectures": WINDOWS_ARCH,
        "platform_note": WINDOWS_NOTE,
        "example_command": "",
    },
    {
        "id": "dotnet-framework-aspnet",
        "name": "ASP.NET Framework (IIS)",
        "repository": "mcr.microsoft.com/dotnet/framework/aspnet",
        "category": "windows",
        "os": "windows",
        "description": (
            "Imagem oficial com IIS e ASP.NET Framework 4.8/4.8.1 para hospedar aplicações web "
            ".NET Framework em containers Windows."
        ),
        "versions": (
            _version("4.8-windowsservercore-ltsc2022", ".NET Framework 4.8 + IIS · Server Core 2022", "~2,5 GB", True),
            _version("4.8.1-windowsservercore-ltsc2022", ".NET Framework 4.8.1 + IIS · Server Core 2022", "~3,0 GB"),
        ),
        "tags": ["windows", "dotnet", "aspnet", "iis", "microsoft", "web", "4.8"],
        "official": True,
        "verified": True,
        "publisher": "Microsoft",
        "icon": "globe",
        "tone": "cyan",
        "architectures": WINDOWS_ARCH,
        "platform_note": WINDOWS_NOTE,
        "example_command": "",
    },
    {
        "id": "dotnet-runtime-windows",
        "name": ".NET Runtime (Nano Server)",
        "repository": "mcr.microsoft.com/dotnet/runtime",
        "category": "windows",
        "os": "windows",
        "description": (
            "Runtime .NET 8/9 oficial da Microsoft sobre Nano Server para executar aplicações "
            ".NET modernas em containers Windows leves."
        ),
        "versions": (
            _version("8.0-nanoserver-ltsc2022", ".NET 8 · Nano Server 2022", "~160 MB", True),
            _version("9.0-nanoserver-ltsc2022", ".NET 9 · Nano Server 2022", "~162 MB"),
        ),
        "tags": ["windows", "dotnet", ".net", "runtime", "nanoserver", "microsoft", "8.0", "9.0"],
        "official": True,
        "verified": True,
        "publisher": "Microsoft",
        "icon": "zap",
        "tone": "blue",
        "architectures": WINDOWS_ARCH,
        "platform_note": WINDOWS_NOTE,
        "example_command": "",
    },
    {
        "id": "dotnet-aspnet-windows",
        "name": "ASP.NET Core Runtime (Nano Server)",
        "repository": "mcr.microsoft.com/dotnet/aspnet",
        "category": "windows",
        "os": "windows",
        "description": (
            "Runtime ASP.NET Core 8/9 oficial da Microsoft sobre Nano Server para hospedar "
            "aplicações web .NET modernas em containers Windows enxutos."
        ),
        "versions": (
            _version("8.0-nanoserver-ltsc2022", "ASP.NET Core 8 · Nano Server 2022", "~173 MB", True),
            _version("9.0-nanoserver-ltsc2022", "ASP.NET Core 9 · Nano Server 2022", "~175 MB"),
        ),
        "tags": ["windows", "dotnet", "aspnet", "asp.net", "runtime", "nanoserver", "microsoft", "8.0"],
        "official": True,
        "verified": True,
        "publisher": "Microsoft",
        "icon": "globe",
        "tone": "blue",
        "architectures": WINDOWS_ARCH,
        "platform_note": WINDOWS_NOTE,
        "example_command": "",
    },
    {
        "id": "ubuntu",
        "name": "Ubuntu",
        "repository": "ubuntu",
        "category": "linux",
        "os": "linux",
        "description": (
            "Distribuição Linux popular baseada em Debian, com versões LTS e ampla "
            "compatibilidade de pacotes. Ótima base para desenvolvimento e servidores."
        ),
        "versions": (
            _version("24.04", "Ubuntu 24.04 LTS (Noble Numbat)", "~78 MB", True),
            _version("22.04", "Ubuntu 22.04 LTS (Jammy Jellyfish)", "~78 MB"),
            _version("20.04", "Ubuntu 20.04 LTS (Focal Fossa)", "~73 MB"),
        ),
        "tags": ["linux", "ubuntu", "debian", "lts", "canonical", "base"],
        "official": True,
        "verified": True,
        "publisher": "Docker Official Image",
        "icon": "terminal",
        "tone": "amber",
        "architectures": ["amd64", "arm64", "arm/v7", "ppc64le", "s390x"],
        "platform_note": "Imagem Linux multiarquitetura (amd64, arm64, arm/v7, ppc64le, s390x).",
        "example_command": "cat /etc/os-release",
    },
    {
        "id": "debian",
        "name": "Debian",
        "repository": "debian",
        "category": "linux",
        "os": "linux",
        "description": (
            "Uma das distribuições mais estáveis do Linux e base de inúmeras imagens oficiais. "
            "As variantes slim reduzem bastante o tamanho do download."
        ),
        "versions": (
            _version("bookworm-slim", "Debian 12 (Bookworm) slim", "~75 MB", True),
            _version("bookworm", "Debian 12 (Bookworm) completo", "~120 MB"),
            _version("trixie-slim", "Debian 13 (Trixie) slim", "~80 MB"),
            _version("bullseye-slim", "Debian 11 (Bullseye) slim", "~80 MB"),
        ),
        "tags": ["linux", "debian", "bookworm", "trixie", "bullseye", "slim", "base"],
        "official": True,
        "verified": True,
        "publisher": "Docker Official Image",
        "icon": "terminal",
        "tone": "rose",
        "architectures": ["amd64", "arm64", "arm/v7", "ppc64le", "s390x"],
        "platform_note": "Imagem Linux multiarquitetura (amd64, arm64, arm/v7, ppc64le, s390x).",
        "example_command": "cat /etc/debian_version",
    },
    {
        "id": "alpine",
        "name": "Alpine Linux",
        "repository": "alpine",
        "category": "linux",
        "os": "linux",
        "description": (
            "Distribuição Linux minúscula baseada em musl e BusyBox. Muito usada em containers "
            "pela imagem de poucos megabytes e pelo baixo consumo de recursos."
        ),
        "versions": (
            _version("3.20", "Alpine 3.20", "~8 MB", True),
            _version("3.21", "Alpine 3.21", "~8 MB"),
            _version("3.19", "Alpine 3.19", "~7 MB"),
            _version("latest", "Alpine (última versão)", "~8 MB"),
        ),
        "tags": ["linux", "alpine", "musl", "busybox", "leve", "minimalista"],
        "official": True,
        "verified": True,
        "publisher": "Docker Official Image",
        "icon": "zap",
        "tone": "cyan",
        "architectures": ["amd64", "arm64", "arm/v7", "ppc64le", "s390x", "riscv64"],
        "platform_note": "Imagem Linux multiarquitetura (amd64, arm64, arm/v7, ppc64le, s390x, riscv64).",
        "example_command": "cat /etc/alpine-release",
    },
    {
        "id": "fedora",
        "name": "Fedora",
        "repository": "fedora",
        "category": "linux",
        "os": "linux",
        "description": (
            "Distribuição Linux com pacotes atualizados e tecnologias recentes. Boa para testar "
            "software novo e montar ambientes de desenvolvimento."
        ),
        "versions": (
            _version("latest", "Fedora (última versão)", "~170 MB", True),
            _version("41", "Fedora 41", "~140 MB"),
            _version("40", "Fedora 40", "~190 MB"),
        ),
        "tags": ["linux", "fedora", "redhat", "rpm"],
        "official": True,
        "verified": True,
        "publisher": "Docker Official Image",
        "icon": "terminal",
        "tone": "blue",
        "architectures": ["amd64", "arm64", "ppc64le", "s390x"],
        "platform_note": "Imagem Linux multiarquitetura (amd64, arm64, ppc64le, s390x).",
        "example_command": "cat /etc/fedora-release",
    },
    {
        "id": "rockylinux",
        "name": "Rocky Linux",
        "repository": "rockylinux",
        "category": "linux",
        "os": "linux",
        "description": (
            "Reconstrução comunitária do Red Hat Enterprise Linux (RHEL), compatível com "
            "pacotes RPM e indicada para cargas corporativas."
        ),
        "versions": (
            _version("9", "Rocky Linux 9", "~160 MB", True),
            _version("9-minimal", "Rocky Linux 9 minimal", "~120 MB"),
            _version("8", "Rocky Linux 8", "~190 MB"),
        ),
        "tags": ["linux", "rockylinux", "rhel", "centos", "rpm", "redhat", "enterprise"],
        "official": True,
        "verified": True,
        "publisher": "Docker Official Image",
        "icon": "shield",
        "tone": "green",
        "architectures": ["amd64", "arm64", "ppc64le", "s390x"],
        "platform_note": "Imagem Linux multiarquitetura (amd64, arm64, ppc64le, s390x).",
        "example_command": "cat /etc/rocky-release",
    },
    {
        "id": "python",
        "name": "Python",
        "repository": "python",
        "category": "linux",
        "os": "linux",
        "description": (
            "Imagem oficial do Python com pip incluído. Use as variantes slim para imagens "
            "menores ou a completa para compilar dependências nativas."
        ),
        "versions": (
            _version("3.12-slim", "Python 3.12 slim", "~130 MB", True),
            _version("3.12", "Python 3.12 completo", "~1,0 GB"),
            _version("3.13-slim", "Python 3.13 slim", "~130 MB"),
            _version("3.11-slim", "Python 3.11 slim", "~130 MB"),
        ),
        "tags": ["linux", "python", "py", "pip", "desenvolvimento"],
        "official": True,
        "verified": True,
        "publisher": "Docker Official Image",
        "icon": "braces",
        "tone": "blue",
        "architectures": ["amd64", "arm64", "arm/v7", "ppc64le", "s390x"],
        "platform_note": "Imagem Linux multiarquitetura (amd64, arm64, arm/v7, ppc64le, s390x).",
        "example_command": "python --version",
    },
    {
        "id": "node",
        "name": "Node.js",
        "repository": "node",
        "category": "linux",
        "os": "linux",
        "description": (
            "Ambiente JavaScript oficial com npm e yarn. A variante alpine é leve; a completa "
            "traz ferramentas de compilação para módulos nativos."
        ),
        "versions": (
            _version("22-alpine", "Node.js 22 LTS · Alpine", "~140 MB", True),
            _version("22", "Node.js 22 LTS · Debian", "~1,1 GB"),
            _version("22-bookworm-slim", "Node.js 22 LTS · Bookworm slim", "~220 MB"),
            _version("20-alpine", "Node.js 20 LTS · Alpine", "~130 MB"),
        ),
        "tags": ["linux", "node", "nodejs", "javascript", "npm", "yarn", "alpine"],
        "official": True,
        "verified": True,
        "publisher": "Docker Official Image",
        "icon": "zap",
        "tone": "green",
        "architectures": ["amd64", "arm64", "arm/v7", "ppc64le", "s390x"],
        "platform_note": "Imagem Linux multiarquitetura (amd64, arm64, arm/v7, ppc64le, s390x).",
        "example_command": "node --version",
    },
    {
        "id": "nginx",
        "name": "Nginx",
        "repository": "nginx",
        "category": "linux",
        "os": "linux",
        "description": (
            "Servidor web e proxy reverso de alta performance. A tag alpine usa uma base "
            "mínima; stable-alpine acompanha apenas versões estáveis."
        ),
        "versions": (
            _version("alpine", "Nginx (mainline) · Alpine", "~45 MB", True),
            _version("stable-alpine", "Nginx stable · Alpine", "~45 MB"),
            _version("latest", "Nginx (mainline) · Debian", "~190 MB"),
        ),
        "tags": ["linux", "nginx", "web", "proxy", "reverso", "servidor", "http"],
        "official": True,
        "verified": True,
        "publisher": "Docker Official Image",
        "icon": "globe",
        "tone": "green",
        "architectures": ["amd64", "arm64", "arm/v7", "ppc64le", "s390x"],
        "platform_note": "Imagem Linux multiarquitetura (amd64, arm64, arm/v7, ppc64le, s390x).",
        "example_command": "nginx -v",
    },
    {
        "id": "postgres",
        "name": "PostgreSQL",
        "repository": "postgres",
        "category": "linux",
        "os": "linux",
        "description": (
            "Banco de dados relacional open source. Defina POSTGRES_PASSWORD ao criar o "
            "container; a variante alpine é bem menor que a baseada em Debian."
        ),
        "versions": (
            _version("16", "PostgreSQL 16", "~430 MB", True),
            _version("16-alpine", "PostgreSQL 16 · Alpine", "~250 MB"),
            _version("17", "PostgreSQL 17", "~440 MB"),
            _version("15-alpine", "PostgreSQL 15 · Alpine", "~250 MB"),
        ),
        "tags": ["linux", "postgres", "postgresql", "banco", "dados", "sql", "alpine"],
        "official": True,
        "verified": True,
        "publisher": "Docker Official Image",
        "icon": "database",
        "tone": "blue",
        "architectures": ["amd64", "arm64", "arm/v7", "ppc64le", "s390x"],
        "platform_note": "Imagem Linux multiarquitetura (amd64, arm64, arm/v7, ppc64le, s390x).",
        "example_command": "postgres --version",
    },
    {
        "id": "redis",
        "name": "Redis",
        "repository": "redis",
        "category": "linux",
        "os": "linux",
        "description": (
            "Armazenamento em memória para cache, filas e publicação/assinatura. A variante "
            "alpine é ideal para containers leves."
        ),
        "versions": (
            _version("7-alpine", "Redis 7 · Alpine", "~40 MB", True),
            _version("7", "Redis 7 · Debian", "~120 MB"),
            _version("6-alpine", "Redis 6 · Alpine", "~35 MB"),
            _version("latest", "Redis (última versão)", "~140 MB"),
        ),
        "tags": ["linux", "redis", "cache", "banco", "dados", "memoria", "chave-valor"],
        "official": True,
        "verified": True,
        "publisher": "Docker Official Image",
        "icon": "zap",
        "tone": "rose",
        "architectures": ["amd64", "arm64", "arm/v7", "ppc64le", "s390x"],
        "platform_note": "Imagem Linux multiarquitetura (amd64, arm64, arm/v7, ppc64le, s390x).",
        "example_command": "redis-server --version",
    },
    {
        "id": "mysql",
        "name": "MySQL",
        "repository": "mysql",
        "category": "linux",
        "os": "linux",
        "description": (
            "Banco de dados relacional popular. Informe MYSQL_ROOT_PASSWORD (e opcionalmente "
            "MYSQL_DATABASE) ao criar o container."
        ),
        "versions": (
            _version("8.4", "MySQL 8.4 LTS", "~600 MB", True),
            _version("8.0", "MySQL 8.0", "~600 MB"),
        ),
        "tags": ["linux", "mysql", "oracle", "banco", "dados", "sql"],
        "official": True,
        "verified": True,
        "publisher": "Docker Official Image",
        "icon": "database",
        "tone": "amber",
        "architectures": ["amd64", "arm64"],
        "platform_note": "Imagem Linux multiarquitetura (amd64, arm64).",
        "example_command": "mysql --version",
    },
    {
        "id": "mariadb",
        "name": "MariaDB",
        "repository": "mariadb",
        "category": "linux",
        "os": "linux",
        "description": (
            "Banco de dados relacional compatível com MySQL, mantido pela comunidade. "
            "A tag lts acompanha a versão de suporte de longo prazo."
        ),
        "versions": (
            _version("11", "MariaDB 11", "~400 MB", True),
            _version("lts", "MariaDB LTS", "~400 MB"),
            _version("10.11", "MariaDB 10.11", "~400 MB"),
        ),
        "tags": ["linux", "mariadb", "mysql", "banco", "dados", "sql"],
        "official": True,
        "verified": True,
        "publisher": "Docker Official Image",
        "icon": "database",
        "tone": "cyan",
        "architectures": ["amd64", "arm64", "ppc64le", "s390x"],
        "platform_note": "Imagem Linux multiarquitetura (amd64, arm64, ppc64le, s390x).",
        "example_command": "mariadb --version",
    },
    {
        "id": "mongo",
        "name": "MongoDB",
        "repository": "mongo",
        "category": "linux",
        "os": "linux",
        "description": (
            "Banco de dados NoSQL orientado a documentos. Monte um volume em /data/db para "
            "persistir os dados entre reinícios."
        ),
        "versions": (
            _version("7", "MongoDB 7", "~800 MB", True),
            _version("8", "MongoDB 8", "~850 MB"),
            _version("7.0", "MongoDB 7.0", "~800 MB"),
        ),
        "tags": ["linux", "mongo", "mongodb", "nosql", "banco", "dados", "documento"],
        "official": True,
        "verified": True,
        "publisher": "Docker Official Image",
        "icon": "database",
        "tone": "green",
        "architectures": ["amd64", "arm64"],
        "platform_note": "Imagem Linux multiarquitetura (amd64, arm64).",
        "example_command": "mongod --version",
    },
    {
        "id": "golang",
        "name": "Go (Golang)",
        "repository": "golang",
        "category": "linux",
        "os": "linux",
        "description": (
            "Toolchain oficial da linguagem Go para compilar e executar aplicações. "
            "A variante alpine reduz bastante o tamanho da imagem de build."
        ),
        "versions": (
            _version("1.23", "Go 1.23", "~800 MB", True),
            _version("1.23-alpine", "Go 1.23 · Alpine", "~250 MB"),
            _version("1.24", "Go 1.24", "~850 MB"),
            _version("1.22-alpine", "Go 1.22 · Alpine", "~240 MB"),
        ),
        "tags": ["linux", "golang", "go", "compilador", "build", "desenvolvimento", "alpine"],
        "official": True,
        "verified": True,
        "publisher": "Docker Official Image",
        "icon": "rocket",
        "tone": "cyan",
        "architectures": ["amd64", "arm64", "arm/v7", "ppc64le", "s390x"],
        "platform_note": "Imagem Linux multiarquitetura (amd64, arm64, arm/v7, ppc64le, s390x).",
        "example_command": "go version",
    },
    {
        "id": "eclipse-temurin",
        "name": "Java (Eclipse Temurin)",
        "repository": "eclipse-temurin",
        "category": "linux",
        "os": "linux",
        "description": (
            "Distribuição OpenJDK oficial do projeto Eclipse Adoptium (Temurin). "
            "Escolha JRE para executar ou JDK para compilar."
        ),
        "versions": (
            _version("21-jre", "Java 21 LTS · JRE", "~270 MB", True),
            _version("21-jdk", "Java 21 LTS · JDK", "~430 MB"),
            _version("17-jre", "Java 17 LTS · JRE", "~260 MB"),
            _version("21-jre-alpine", "Java 21 LTS · JRE Alpine", "~170 MB"),
        ),
        "tags": ["linux", "java", "jdk", "jre", "temurin", "adoptium", "openjdk", "eclipse"],
        "official": True,
        "verified": True,
        "publisher": "Docker Official Image",
        "icon": "layers",
        "tone": "amber",
        "architectures": ["amd64", "arm64", "ppc64le", "s390x"],
        "platform_note": "Imagem Linux multiarquitetura (amd64, arm64, ppc64le, s390x).",
        "example_command": "java -version",
    },
    {
        "id": "httpd",
        "name": "Apache HTTP Server",
        "repository": "httpd",
        "category": "linux",
        "os": "linux",
        "description": (
            "Servidor web Apache HTTP Server oficial. A variante alpine é bem menor "
            "que a baseada em Debian."
        ),
        "versions": (
            _version("2.4", "Apache HTTP Server 2.4", "~150 MB", True),
            _version("alpine", "Apache 2.4 · Alpine", "~60 MB"),
        ),
        "tags": ["linux", "apache", "httpd", "web", "servidor", "alpine"],
        "official": True,
        "verified": True,
        "publisher": "Docker Official Image",
        "icon": "globe",
        "tone": "rose",
        "architectures": ["amd64", "arm64", "arm/v7", "ppc64le", "s390x"],
        "platform_note": "Imagem Linux multiarquitetura (amd64, arm64, arm/v7, ppc64le, s390x).",
        "example_command": "httpd -v",
    },
    {
        "id": "hello-world",
        "name": "Hello World",
        "repository": "hello-world",
        "category": "outros",
        "os": "multi",
        "description": (
            "Imagem mínima de teste que imprime uma mensagem de boas-vindas. Use para "
            "confirmar que o Docker está funcionando; há variantes Linux e Windows."
        ),
        "versions": (
            _version("latest", "Hello World (multi-plataforma)", "~13 KB", True),
            _version("linux", "Hello World · Linux", "~13 KB"),
            _version("nanoserver-ltsc2022", "Hello World · Windows Nano Server 2022", "~127 MB"),
        ),
        "tags": ["linux", "windows", "teste", "hello-world", "multi-plataforma", "diagnostico"],
        "official": True,
        "verified": True,
        "publisher": "Docker Official Image",
        "icon": "sparkles",
        "tone": "purple",
        "architectures": ["amd64", "arm64", "arm/v7", "ppc64le", "s390x"],
        "platform_note": (
            "Imagem multi-plataforma: o Docker escolhe a variante Linux ou Windows conforme o "
            "host. A tag latest inclui Linux e Windows; use as tags específicas para forçar o SO."
        ),
        "example_command": "",
    },
    {
        "id": "powershell",
        "name": "PowerShell",
        "repository": "mcr.microsoft.com/powershell",
        "category": "outros",
        "os": "multi",
        "description": (
            "PowerShell oficial da Microsoft em container, disponível para Linux, Windows "
            "Server Core e Nano Server. Útil para automação e scripts multiplataforma."
        ),
        "versions": (
            _version("latest", "PowerShell (multi-plataforma)", "~130 MB (Linux) · ~2 GB (Windows)", True),
            _version("lts-ubuntu-22.04", "PowerShell LTS · Ubuntu 22.04", "~130 MB"),
            _version("lts-windowsservercore-ltsc2022", "PowerShell LTS · Windows Server Core 2022", "~2,6 GB"),
            _version("lts-nanoserver-ltsc2022", "PowerShell LTS · Windows Nano Server 2022", "~230 MB"),
        ),
        "tags": ["windows", "linux", "powershell", "microsoft", "shell", "automacao", "scripts", "multi-plataforma"],
        "official": True,
        "verified": True,
        "publisher": "Microsoft",
        "icon": "terminal",
        "tone": "blue",
        "architectures": ["amd64", "arm/v7"],
        "platform_note": (
            "Imagem multi-plataforma (Linux e Windows). Em hosts Linux o Docker baixa a variante "
            "Linux; para Windows use as tags lts-* compatíveis com o host Windows."
        ),
        "example_command": "pwsh --version",
    },
    {
        "id": "busybox",
        "name": "BusyBox",
        "repository": "busybox",
        "category": "outros",
        "os": "linux",
        "description": (
            "Utilitários Unix essenciais (sh, ls, wget, vi…) em uma única imagem de poucos "
            "megabytes. Muito usada para diagnóstico e init containers."
        ),
        "versions": (
            _version("latest", "BusyBox (última versão)", "~4 MB", True),
            _version("1.37", "BusyBox 1.37", "~4 MB"),
            _version("1.36", "BusyBox 1.36", "~4 MB"),
            _version("musl", "BusyBox · musl", "~2 MB"),
        ),
        "tags": ["linux", "busybox", "utilitarios", "shell", "diagnostico", "init", "alpine", "leve"],
        "official": True,
        "verified": True,
        "publisher": "Docker Official Image",
        "icon": "wrench",
        "tone": "amber",
        "architectures": ["amd64", "arm64", "arm/v7", "ppc64le", "s390x", "riscv64"],
        "platform_note": "Imagem Linux multiarquitetura (amd64, arm64, arm/v7, ppc64le, s390x, riscv64).",
        "example_command": "uname -a",
    },
    {
        "id": "curl",
        "name": "curl",
        "repository": "curlimages/curl",
        "category": "outros",
        "os": "linux",
        "description": (
            "Cliente HTTP curl em imagem mínima, mantido pelo projeto curl. Prático para "
            "testar APIs e endpoints a partir da rede dos containers."
        ),
        "versions": (
            _version("latest", "curl (última versão)", "~25 MB", True),
            _version("8.11.1", "curl 8.11.1", "~25 MB"),
            _version("8.10.1", "curl 8.10.1", "~25 MB"),
        ),
        "tags": ["linux", "curl", "http", "api", "rede", "diagnostico", "utilitario"],
        "official": False,
        "verified": True,
        "publisher": "curl (verified publisher)",
        "icon": "globe",
        "tone": "cyan",
        "architectures": ["amd64", "arm64", "arm/v7", "386", "ppc64le"],
        "platform_note": "Imagem Linux multiarquitetura mantida pelo projeto curl (verified publisher).",
        "example_command": "curl --version",
    },
    {
        "id": "traefik",
        "name": "Traefik",
        "repository": "traefik",
        "category": "outros",
        "os": "linux",
        "description": (
            "Proxy reverso e balanceador de carga moderno com descoberta automática de "
            "containers. Ideal para expor serviços usando rótulos do Docker."
        ),
        "versions": (
            _version("v3", "Traefik v3", "~160 MB", True),
            _version("latest", "Traefik (última versão)", "~160 MB"),
        ),
        "tags": ["linux", "traefik", "proxy", "reverso", "balanceador", "roteador", "web"],
        "official": True,
        "verified": True,
        "publisher": "Docker Official Image",
        "icon": "network",
        "tone": "green",
        "architectures": ["amd64", "arm64", "arm/v7", "ppc64le", "s390x"],
        "platform_note": "Imagem Linux multiarquitetura (amd64, arm64, arm/v7, ppc64le, s390x).",
        "example_command": "traefik version",
    },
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


def _build_versions(repository: str, raw_versions: Any, item_id: str) -> list[dict[str, Any]]:
    if not isinstance(raw_versions, (list, tuple)) or not raw_versions:
        raise CatalogError(f"Item {item_id!r} sem versões.")
    versions: list[dict[str, Any]] = []
    seen_tags: set[str] = set()
    seen_refs: set[str] = set()
    for raw in raw_versions:
        if isinstance(raw, dict):
            tag = str(raw.get("tag") or "").strip()
            label = str(raw.get("label") or tag).strip()
            size = str(raw.get("size") or "Tamanho variável").strip()
            recommended = bool(raw.get("recommended"))
        else:
            raise CatalogError(f"Versão inválida em {item_id!r}.")
        if not _TAG_RE.match(tag):
            raise CatalogError(f"Tag inválida em {item_id!r}: {tag!r}")
        reference = _validate_reference(f"{repository}:{tag}")
        if tag in seen_tags or reference in seen_refs:
            raise CatalogError(f"Versão duplicada em {item_id!r}: {tag!r}")
        seen_tags.add(tag)
        seen_refs.add(reference)
        version = {
            "tag": tag,
            "reference": reference,
            "label": _clean(label, f"Rótulo da versão de {item_id}", max_len=160),
            "size": _clean(size, f"Tamanho da versão de {item_id}", max_len=80),
            "recommended": False,
        }
        if recommended:
            version["recommended"] = True
        versions.append(version)
    if not any(v["recommended"] for v in versions):
        versions[0]["recommended"] = True
    if sum(1 for v in versions if v["recommended"]) > 1:
        raise CatalogError(f"Item {item_id!r} tem mais de uma versão recomendada.")
    versions.sort(key=lambda v: (not v["recommended"],))
    return versions


def _build_item(raw: dict[str, Any]) -> dict[str, Any]:
    item_id = str(raw.get("id") or "").strip()
    if not _ID_RE.match(item_id):
        raise CatalogError(f"ID de item inválido no catálogo: {item_id!r}")
    category = str(raw.get("category") or "").strip()
    if category not in CATEGORY_MAP:
        raise CatalogError(f"Categoria inválida em {item_id!r}: {category!r}")
    os_id = str(raw.get("os") or "").strip()
    if os_id not in OS_IDS:
        raise CatalogError(f"Sistema operacional inválido em {item_id!r}: {os_id!r}")
    repository = _clean(raw.get("repository"), f"Repositório de {item_id}", max_len=256)
    if not _REF_RE.match(repository) or ":" in repository:
        raise CatalogError(f"Repositório inválido em {item_id!r}: {repository!r}")
    versions = _build_versions(repository, raw.get("versions"), item_id)
    default_version = next(v for v in versions if v["recommended"])

    tags: list[str] = []
    raw_tags = raw.get("tags") or []
    if isinstance(raw_tags, str):
        raw_tags = [raw_tags]
    for raw_tag in raw_tags:
        tag_text = _clean(raw_tag, f"Tag de busca de {item_id}", max_len=80).lower()
        if tag_text not in tags:
            tags.append(tag_text)

    architectures: list[str] = []
    for raw_arch in raw.get("architectures") or []:
        arch = _clean(raw_arch, f"Arquitetura de {item_id}", max_len=32)
        if arch not in architectures:
            architectures.append(arch)
    if not architectures:
        raise CatalogError(f"Item {item_id!r} sem arquiteturas.")

    tone = str(raw.get("tone") or "amber").strip()
    if tone not in _TONES:
        raise CatalogError(f"Tom visual inválido em {item_id!r}: {tone!r}")

    category_def = CATEGORY_MAP[category]
    return {
        "id": item_id,
        "name": _clean(raw.get("name"), f"Nome de {item_id}", max_len=80),
        "repository": repository,
        "reference": default_version["reference"],
        "category": category,
        "category_label": category_def["label"],
        "category_tone": category_def["tone"],
        "os": os_id,
        "os_label": OS_LABELS[os_id],
        "description": _clean(raw.get("description"), f"Descrição de {item_id}", max_len=640),
        "tags": tags,
        "versions": versions,
        "size": default_version["size"],
        "official": bool(raw.get("official")),
        "verified": bool(raw.get("verified")),
        "publisher": _clean(raw.get("publisher"), f"Publicador de {item_id}", max_len=120),
        "icon": _clean(raw.get("icon") or "box", f"Ícone de {item_id}", max_len=32),
        "tone": tone,
        "architectures": architectures,
        "platform_note": _clean(raw.get("platform_note"), f"Observação de {item_id}", max_len=400),
        "example_command": str(raw.get("example_command") or "").strip()[:400],
    }


def _build_catalog() -> tuple[dict[str, Any], ...]:
    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_refs: set[str] = set()
    for raw in _RAW_ITEMS:
        item = _build_item(raw)
        if item["id"] in seen_ids:
            raise CatalogError(f"ID duplicado no catálogo: {item['id']!r}")
        for version in item["versions"]:
            if version["reference"] in seen_refs:
                raise CatalogError(f"Referência duplicada no catálogo: {version['reference']!r}")
            seen_refs.add(version["reference"])
        seen_ids.add(item["id"])
        items.append(item)
    return tuple(items)


CATALOG: tuple[dict[str, Any], ...] = _build_catalog()
CATALOG_BY_ID: dict[str, dict[str, Any]] = {item["id"]: item for item in CATALOG}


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
        item["os_label"],
        item["platform_note"],
        *item["tags"],
    ]
    for version in item["versions"]:
        parts.extend([version["tag"], version["reference"], version["label"]])
    return _fold(" ".join(parts))


_HAYSTACKS: dict[str, str] = {item["id"]: _haystack(item) for item in CATALOG}


def category_defs() -> list[dict[str, Any]]:
    counts = {cid: 0 for cid in CATEGORY_IDS}
    for item in CATALOG:
        counts[item["category"]] += 1
    return [
        {**CATEGORY_MAP[cid], "count": counts[cid]}
        for cid in CATEGORY_IDS
    ]


def filter_catalog(*, category: str | None = None, query: str = "") -> list[dict[str, Any]]:
    selected = (category or "").strip().lower()
    if selected and selected not in CATEGORY_MAP:
        raise CatalogError(f"Categoria inválida: {category!r}")
    terms = [t for t in _fold(query).split() if t]
    result: list[dict[str, Any]] = []
    for item in CATALOG:
        if selected and item["category"] != selected:
            continue
        haystack = _HAYSTACKS[item["id"]]
        if terms and not all(term in haystack for term in terms):
            continue
        result.append(copy.deepcopy(item))
    return result


def catalog_payload(*, category: str | None = None, query: str = "") -> dict[str, Any]:
    selected = (category or "").strip().lower()
    if selected and selected not in CATEGORY_MAP:
        raise CatalogError(f"Categoria inválida: {category!r}")
    clean_query = " ".join(str(query or "").split())[:120]
    items = filter_catalog(category=selected or None, query=clean_query)
    categories = category_defs()
    counts = {"all": len(CATALOG), **{c["id"]: c["count"] for c in categories}}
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
