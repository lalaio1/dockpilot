from __future__ import annotations

import ipaddress
import re
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")
ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
SYSCTL_KEY_RE = re.compile(r"^[a-zA-Z0-9_./-]+$")
DURATION_RE = re.compile(r"^(?:\d+(?:ns|us|µs|μs|ms|s|m|h))+$")
VOLUME_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")
TMPFS_OPTION_RE = re.compile(r"^[A-Za-z0-9_.%+-]+(?:=[A-Za-z0-9_.%+-]+)?$")
IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
PLATFORM_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}(?:/[A-Za-z0-9][A-Za-z0-9_.-]{0,63}){1,2}$"
)

MAX_TEXT = 2048
MAX_PATH = 4096
MAX_LIST_ITEMS = 256
MAX_LIST_TEXT = 4096
MAX_COMMAND_ARGS = 512
MAX_COMMAND_ARG = 20000
MAX_ENV_ITEMS = 512
MAX_ENV_KEY = 128
MAX_ENV_VALUE = 32768
MAX_LABEL_ITEMS = 128
MAX_LABEL_KEY = 256
MAX_LABEL_VALUE = 4096
MAX_EXTRA_ARGS = 64
MAX_CONTEXT_ID = 256
MAX_DOCKERFILE_CONTENT_BYTES = 256 * 1024


def _has_control(text: str, *, allow_newline: bool = False, allow_tab: bool = False) -> bool:
    for ch in text:
        code = ord(ch)
        if code == 127 or (code < 32 and ch != "\n" and ch != "\t"):
            return True
        if ch == "\n" and not allow_newline:
            return True
        if ch == "\t" and not allow_tab:
            return True
    return False


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def validate_platform(value: Any) -> str:
    text = _clean_text(value)
    if not text:
        return ""
    if len(text) > 128 or _has_control(text) or not PLATFORM_RE.match(text):
        raise ValueError(
            "Plataforma inválida. Use o formato os/arch ou os/arch/variant (ex.: linux/amd64, linux/arm/v7)."
        )
    return text


def validate_build_context_git_url(value: Any) -> str:
    text = _clean_text(value)
    if not text:
        raise ValueError("Informe a URL do repositório Git.")
    if (
        len(text) > 2048
        or _has_control(text)
        or any(ch.isspace() for ch in text)
        or "\\" in text
    ):
        raise ValueError("URL do repositório Git inválida.")
    try:
        parsed = urlsplit(text)
        port = parsed.port  # força validação de porta inválida
    except ValueError as exc:
        raise ValueError("URL do repositório Git inválida.") from exc
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError("A URL do repositório deve usar http:// ou https://.")
    if not parsed.hostname:
        raise ValueError("URL do repositório Git inválida.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("A URL do repositório não pode conter credenciais.")
    if parsed.query or parsed.fragment or text.endswith(("?", "#")):
        raise ValueError("A URL do repositório não pode conter query string ou fragmento.")
    if not parsed.path or parsed.path == "/":
        raise ValueError("URL do repositório Git inválida.")
    _ = port
    return text


def validate_build_context_git_ref(value: Any) -> str:
    text = _clean_text(value)
    if not text:
        return ""
    if len(text) > 256 or _has_control(text):
        raise ValueError("Referência Git inválida.")
    if (
        any(ch.isspace() for ch in text)
        or text.startswith("-")
        or text.startswith("/")
        or text.endswith("/")
        or text.startswith(".")
        or text.endswith(".")
        or text in (".", "..", "@")
        or ".." in text
        or "@{" in text
        or "//" in text
        or text.endswith(".lock")
        or any(ch in text for ch in "~^:?*[\\")
    ):
        raise ValueError("Referência Git inválida (não use '-', espaços, '..', '@{' ou caracteres especiais).")
    for part in text.split("/"):
        if not part or part.startswith(".") or part.endswith(".lock"):
            raise ValueError("Referência Git inválida.")
    return text


def clean_str_list(
    values: Any,
    *,
    max_items: int = MAX_LIST_ITEMS,
    max_len: int = MAX_LIST_TEXT,
    label: str = "Lista",
) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, (list, tuple, set)):
        raise ValueError(f"{label} inválida.")
    if len(values) > max_items:
        raise ValueError(f"{label} excede o limite de {max_items} itens.")
    result: list[str] = []
    for item in values:
        if isinstance(item, (dict, list, tuple, set)):
            raise ValueError(f"Item inválido em {label.lower()}.")
        text = _clean_text(item)
        if not text:
            continue
        if len(text) > max_len or _has_control(text):
            raise ValueError(f"Item inválido em {label.lower()} (tamanho ou caracteres de controle).")
        if text not in result:
            result.append(text)
    return result


def clean_commands(v: Any, *, label: str = "Comandos") -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, (list, tuple)):
        raise ValueError(f"{label} inválidos.")
    if len(v) > 256:
        raise ValueError(f"{label}: limite de 256 itens excedido.")
    commands: list[str] = []
    for item in v:
        if isinstance(item, (dict, list, tuple)):
            raise ValueError(f"Comando inválido em {label.lower()}.")
        for line in str(item).splitlines():
            if "\x00" in line:
                raise ValueError("Comando inválido (NUL).")
            line = line.strip()
            if len(line) > 20000:
                raise ValueError(f"Comando muito longo em {label.lower()}.")
            if line and not line.startswith("#"):
                commands.append(line)
    if len(commands) > 512:
        raise ValueError(f"{label}: limite de 512 linhas excedido.")
    return commands


def validate_image_ref(value: str) -> str:
    ref = _clean_text(value)
    if not ref:
        raise ValueError("Informe uma imagem.")
    if ref.startswith("-"):
        raise ValueError("Referência de imagem inválida.")
    if len(ref) > 512 or any(ch.isspace() for ch in ref) or "\x00" in ref:
        raise ValueError("Referência de imagem inválida (sem espaços).")
    return ref


def _validate_ip(value: str, label: str = "Endereço IP") -> str:
    try:
        return str(ipaddress.ip_address(value))
    except ValueError as exc:
        raise ValueError(f"{label} inválido: {value}") from exc


def _validate_port(value: str, label: str, *, optional: bool = False) -> str:
    if not value:
        if optional:
            return ""
        raise ValueError(f"{label} é obrigatória.")
    if not value.isdigit():
        raise ValueError(f"{label} deve ser um número entre 1 e 65535.")
    number = int(value)
    if not 1 <= number <= 65535:
        raise ValueError(f"{label} deve ser um número entre 1 e 65535.")
    return str(number)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TerminalConfig(StrictModel):

    shell: str = ""
    init_commands: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    working_dir: str = ""
    run_init: bool = True

    @field_validator("shell", "working_dir", mode="before")
    @classmethod
    def _strip(cls, v: Any) -> str:
        text = _clean_text(v)
        if len(text) > MAX_PATH or _has_control(text):
            raise ValueError("Valor inválido.")
        if text and not text.startswith("/"):
            raise ValueError("Use um caminho absoluto (ex.: /bin/bash).")
        return text

    @field_validator("init_commands", mode="before")
    @classmethod
    def _commands(cls, v: Any) -> list[str]:
        return clean_commands(v, label="Comandos de inicialização")

    @field_validator("env", mode="before")
    @classmethod
    def _env(cls, v: Any) -> dict[str, str]:
        return _validate_env(v)


class AppSettings(StrictModel):
    default_shell: str = ""
    default_terminal_commands: list[str] = Field(default_factory=list)
    default_run_init: bool = True
    default_restart_policy: Literal["no", "always", "unless-stopped", "on-failure"] = "no"
    refresh_interval: int = Field(default=10, ge=0, le=300)
    confirm_destructive: bool = True
    terminal_font_size: int = Field(default=14, ge=10, le=24)
    terminal_scrollback: int = Field(default=5000, ge=500, le=100000)
    accent: Literal["amber", "blue", "emerald", "violet", "rose", "cyan"] = "amber"
    monitor_interval: int = Field(default=5, ge=2, le=30)
    audit_enabled: bool = True
    audit_max_entries: int = Field(default=1000, ge=1, le=10000)

    @field_validator("default_shell", mode="before")
    @classmethod
    def _shell(cls, v: Any) -> str:
        text = _clean_text(v)
        if len(text) > MAX_PATH or _has_control(text):
            raise ValueError("Valor inválido para o shell padrão.")
        if text and not text.startswith("/"):
            raise ValueError("Use um caminho absoluto (ex.: /bin/bash) ou deixe vazio para detectar.")
        return text

    @field_validator("default_terminal_commands", mode="before")
    @classmethod
    def _default_commands(cls, v: Any) -> list[str]:
        return clean_commands(v, label="Comandos padrão")


def _validate_env(v: Any) -> dict[str, str]:
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise ValueError("Variáveis de ambiente devem ser um objeto chave/valor.")
    if len(v) > MAX_ENV_ITEMS:
        raise ValueError(f"Limite de {MAX_ENV_ITEMS} variáveis de ambiente excedido.")
    result: dict[str, str] = {}
    for key, value in v.items():
        k = str(key).strip()
        if len(k) > MAX_ENV_KEY or not ENV_KEY_RE.match(k) or _has_control(k):
            raise ValueError(f"Nome de variável inválido: {str(key)[:80]!r}")
        if value is None:
            value = ""
        if isinstance(value, (dict, list)):
            raise ValueError(f"Valor inválido para a variável {k}.")
        text = str(value)
        if len(text) > MAX_ENV_VALUE or any(ch in text for ch in "\x00\n\r"):
            raise ValueError(f"Valor inválido para a variável {k} (controles ou tamanho excessivo).")
        result[k] = text
    return result


def _validate_labels(v: Any) -> dict[str, str]:
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise ValueError("Labels devem ser um objeto chave/valor.")
    if len(v) > MAX_LABEL_ITEMS:
        raise ValueError(f"Limite de {MAX_LABEL_ITEMS} labels excedido.")
    result: dict[str, str] = {}
    for key, value in v.items():
        k = str(key).strip()
        if (
            not k
            or len(k) > MAX_LABEL_KEY
            or "=" in k
            or _has_control(k)
        ):
            raise ValueError(f"Label inválida: {str(key)[:80]!r}")
        if value is None:
            value = ""
        if isinstance(value, (dict, list)):
            raise ValueError(f"Valor inválido para a label {k}.")
        text = str(value)
        if len(text) > MAX_LABEL_VALUE or _has_control(text):
            raise ValueError(f"Valor inválido para a label {k} (controles ou tamanho excessivo).")
        result[k] = text
    return result


class PortMapping(StrictModel):
    host_ip: str = ""
    host_port: str = ""
    container_port: str
    protocol: Literal["tcp", "udp", "sctp"] = "tcp"

    @field_validator("host_ip", mode="before")
    @classmethod
    def _host_ip(cls, v: Any) -> str:
        text = _clean_text(v)
        if not text:
            return ""
        if text.startswith("[") and text.endswith("]"):
            inner = text[1:-1]
            if "%" in inner:
                raise ValueError("IP de origem inválido (use IPv4 ou IPv6 entre colchetes, ex.: [::1]).")
            try:
                addr = ipaddress.ip_address(inner)
            except ValueError as exc:
                raise ValueError("IP de origem inválido (use IPv4 ou IPv6 entre colchetes, ex.: [::1]).") from exc
            if addr.version != 6:
                raise ValueError("IP de origem inválido (use IPv4 ou IPv6 entre colchetes, ex.: [::1]).")
            return f"[{addr.compressed}]"
        if not IPV4_RE.match(text):
            raise ValueError("IP de origem inválido (use IPv4 ou IPv6 entre colchetes, ex.: [::1]).")
        return _validate_ip(text, "IP de origem")

    @field_validator("host_port", mode="before")
    @classmethod
    def _host_port(cls, v: Any) -> str:
        return _validate_port(_clean_text(v), "Porta do host", optional=True)

    @field_validator("container_port", mode="before")
    @classmethod
    def _container_port(cls, v: Any) -> str:
        return _validate_port(_clean_text(v), "Porta do container")

    @model_validator(mode="after")
    def _ip_requires_port(self) -> "PortMapping":
        if self.host_ip and not self.host_port:
            raise ValueError("Ao informar um IP de origem, informe também a porta do host.")
        return self


class VolumeMount(StrictModel):
    type: Literal["bind", "volume", "tmpfs"] = "volume"
    source: str = ""
    target: str
    read_only: bool = False
    tmpfs_options: str = ""

    @field_validator("source", "target", mode="before")
    @classmethod
    def _strip_path(cls, v: Any) -> str:
        text = _clean_text(v)
        if len(text) > MAX_PATH or _has_control(text):
            raise ValueError("Caminho inválido.")
        return text

    @field_validator("tmpfs_options", mode="before")
    @classmethod
    def _tmpfs_options(cls, v: Any) -> str:
        text = _clean_text(v)
        if not text:
            return ""
        if len(text) > 1024 or _has_control(text):
            raise ValueError("Opções de tmpfs inválidas.")
        tokens: list[str] = []
        for part in text.split(","):
            token = part.strip()
            if not token:
                continue
            if (
                len(token) > 128
                or token.startswith("-")
                or not TMPFS_OPTION_RE.match(token)
            ):
                raise ValueError(f"Opção de tmpfs inválida: {token[:80]!r}")
            tokens.append(token)
        if len(tokens) > 64:
            raise ValueError("Limite de opções de tmpfs excedido.")
        return ",".join(tokens)

    @model_validator(mode="after")
    def _check(self) -> "VolumeMount":
        if not self.target:
            raise ValueError("Informe o caminho de destino no container.")
        if not self.target.startswith("/"):
            raise ValueError(f"O destino do volume deve ser absoluto: {self.target!r}")
        if ":" in self.target:
            raise ValueError(f"Destino de volume inválido: {self.target!r}")
        if self.type == "bind":
            if not self.source:
                raise ValueError("Volumes do tipo bind precisam de um caminho de origem no host.")
            if self.source.startswith("/"):
                if ":" in self.source:
                    raise ValueError(f"Origem de bind inválida: {self.source!r}")
            elif WIN_DRIVE_RE.match(self.source):
                rest = self.source[3:]
                if ":" in rest or any(
                    part == ".." for part in re.split(r"[\\/]+", rest)
                ):
                    raise ValueError(f"Origem de bind inválida: {self.source!r}")
            else:
                raise ValueError(f"O caminho de origem do bind deve ser absoluto: {self.source!r}")
        if self.type == "volume" and self.source and not VOLUME_NAME_RE.match(self.source):
            raise ValueError(
                f"Nome de volume inválido: {self.source!r}. Use letras, números, '_', '.' ou '-' (até 128)."
            )
        if self.type == "tmpfs":
            self.source = ""
            options: list[str] = []
            for token in (self.tmpfs_options.split(",") if self.tmpfs_options else []):
                if token == "ro":
                    self.read_only = True
                elif token == "rw":
                    self.read_only = False
                elif token:
                    options.append(token)
            self.tmpfs_options = ",".join(options)
        elif self.tmpfs_options:
            raise ValueError("Opções de tmpfs só podem ser usadas com montagens tmpfs.")
        return self


class NetworkAttachment(StrictModel):
    name: str
    ipv4_address: str = ""
    aliases: list[str] = Field(default_factory=list)

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, v: Any) -> str:
        text = _clean_text(v)
        if not NAME_RE.match(text):
            raise ValueError(f"Nome de rede inválido: {text!r}")
        return text

    @field_validator("ipv4_address", mode="before")
    @classmethod
    def _ip(cls, v: Any) -> str:
        text = _clean_text(v)
        if not text:
            return ""
        if not IPV4_RE.match(text):
            raise ValueError("IP fixo inválido (use IPv4).")
        return _validate_ip(text, "IP fixo")

    @field_validator("aliases", mode="before")
    @classmethod
    def _aliases(cls, v: Any) -> list[str]:
        if isinstance(v, str):
            v = re.split(r"[,\s]+", v)
        aliases = clean_str_list(v)
        for alias in aliases:
            if not re.match(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$", alias):
                raise ValueError(f"Alias de rede inválido: {alias!r}")
        return aliases


class Ulimit(StrictModel):
    name: str
    soft: int = Field(ge=-1, le=2**31 - 1)
    hard: int = Field(ge=-1, le=2**31 - 1)

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, v: Any) -> str:
        text = _clean_text(v).lower()
        if not re.match(r"^[a-z][a-z0-9_]*$", text):
            raise ValueError(f"Nome de ulimit inválido: {text!r}")
        return text

    @model_validator(mode="after")
    def _check(self) -> "Ulimit":
        if self.hard == -1:
            return self
        if self.soft == -1:
            raise ValueError("Limite soft ilimitado (-1) exige limite hard também ilimitado (-1).")
        if self.soft > self.hard:
            raise ValueError("O limite soft deve ser menor ou igual ao limite hard.")
        return self


class HealthcheckConfig(StrictModel):
    enabled: bool = False
    command: str = ""
    interval: str = "30s"
    timeout: str = "30s"
    retries: int = Field(default=3, ge=1, le=1000)
    start_period: str = ""
    start_interval: str = ""

    @field_validator("command", mode="before")
    @classmethod
    def _command(cls, v: Any) -> str:
        return _clean_text(v)

    @field_validator("interval", "timeout", "start_period", "start_interval", mode="before")
    @classmethod
    def _duration(cls, v: Any) -> str:
        text = _clean_text(v)
        if text and not DURATION_RE.match(text):
            raise ValueError(
                f"Duração inválida: {text!r}. Use o formato do Docker (ex.: 30s, 1m30s, 500ms)."
            )
        return text

    @model_validator(mode="after")
    def _check(self) -> "HealthcheckConfig":
        if self.enabled and not self.command:
            raise ValueError("Informe o comando do healthcheck ou desative-o.")
        return self


class ContainerSpec(StrictModel):
    name: str = ""
    image: str
    command: list[str] = Field(default_factory=list)
    entrypoint: list[str] = Field(default_factory=list)
    clear_entrypoint: bool = False

    restart_policy: Literal["no", "always", "unless-stopped", "on-failure"] = "no"
    restart_max_retries: int = Field(default=0, ge=0, le=10000)
    auto_remove: bool = False
    interactive: bool = True
    tty: bool = True
    start: bool = True

    user: str = ""
    working_dir: str = ""
    hostname: str = ""
    domainname: str = ""
    privileged: bool = False
    read_only: bool = False
    init: bool = False
    platform: str = ""
    pull_policy: Literal["", "always", "missing", "never"] = ""

    env: dict[str, str] = Field(default_factory=dict)
    labels: dict[str, str] = Field(default_factory=dict)
    ports: list[PortMapping] = Field(default_factory=list)
    publish_all: bool = False
    volumes: list[VolumeMount] = Field(default_factory=list)

    network_mode: str = ""
    networks: list[NetworkAttachment] = Field(default_factory=list)
    dns: list[str] = Field(default_factory=list)
    dns_search: list[str] = Field(default_factory=list)
    dns_opts: list[str] = Field(default_factory=list)
    extra_hosts: list[str] = Field(default_factory=list)

    cap_add: list[str] = Field(default_factory=list)
    cap_drop: list[str] = Field(default_factory=list)
    security_opt: list[str] = Field(default_factory=list)
    devices: list[str] = Field(default_factory=list)
    group_add: list[str] = Field(default_factory=list)
    sysctls: dict[str, str] = Field(default_factory=dict)
    ulimits: list[Ulimit] = Field(default_factory=list)

    memory_mb: int | None = Field(default=None, ge=1, le=10_000_000)
    memory_swap_mb: int | None = Field(default=None, ge=-1, le=10_000_000)
    memory_reservation_mb: int | None = Field(default=None, ge=1, le=10_000_000)
    cpus: float | None = Field(default=None, gt=0, le=4096)
    cpu_shares: int | None = Field(default=None, ge=0, le=262144)
    cpuset_cpus: str = ""
    pids_limit: int | None = Field(default=None, ge=-1, le=10_000_000)
    shm_size_mb: int | None = Field(default=None, ge=1, le=10_000_000)
    oom_kill_disable: bool = False
    oom_score_adj: int | None = Field(default=None, ge=-1000, le=1000)
    stop_timeout: int | None = Field(default=None, ge=0, le=3600)
    stop_signal: str = ""
    ipc_mode: str = ""
    pid_mode: str = ""
    uts_mode: str = ""
    userns_mode: str = ""
    runtime: str = ""
    gpus: str = ""
    cgroup_parent: str = ""

    healthcheck: HealthcheckConfig = Field(default_factory=HealthcheckConfig)
    no_healthcheck: bool = False
    log_driver: str = ""
    log_opts: dict[str, str] = Field(default_factory=dict)
    extra_args: list[str] = Field(default_factory=list)

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, v: Any) -> str:
        text = _clean_text(v)
        if text and not NAME_RE.match(text):
            raise ValueError(
                "Nome inválido. Use letras, números, '_', '.' ou '-', começando por letra/número."
            )
        return text

    @field_validator("image", mode="before")
    @classmethod
    def _image(cls, v: Any) -> str:
        return validate_image_ref(str(v) if v is not None else "")

    @field_validator("command", "entrypoint", mode="before")
    @classmethod
    def _tokens(cls, v: Any) -> list[str]:
        if v is None:
            return []
        if isinstance(v, str):
            raise ValueError("Use uma lista de argumentos.")
        if not isinstance(v, list):
            raise ValueError("Use uma lista de argumentos.")
        if len(v) > MAX_COMMAND_ARGS:
            raise ValueError(f"Limite de {MAX_COMMAND_ARGS} argumentos excedido.")
        tokens: list[str] = []
        for item in v:
            text = str(item)
            if len(text) > MAX_COMMAND_ARG or _has_control(text):
                raise ValueError("Argumento inválido.")
            tokens.append(text)
        return tokens

    @field_validator("extra_args", mode="before")
    @classmethod
    def _extra_args(cls, v: Any) -> list[str]:
        if v is None:
            return []
        if isinstance(v, str):
            import shlex

            try:
                v = shlex.split(v)
            except ValueError as exc:
                raise ValueError(f"Argumentos extras inválidos: {exc}") from exc
        if not isinstance(v, list):
            raise ValueError("extra_args deve ser uma lista.")
        if len(v) > MAX_EXTRA_ARGS:
            raise ValueError("Quantidade de argumentos extras excedida.")
        tokens: list[str] = []
        for item in v:
            text = str(item)
            if len(text) > 512 or _has_control(text):
                raise ValueError("Argumento extra inválido.")
            tokens.append(text)
        result: list[str] = []
        index = 0
        while index < len(tokens):
            token = tokens[index]
            value: str | None = None
            if token.startswith("--add-host="):
                value = token.split("=", 1)[1]
                index += 1
            elif token == "--add-host":
                if index + 1 >= len(tokens):
                    raise ValueError("--add-host exige um valor host:ip.")
                value = tokens[index + 1]
                index += 2
            else:
                name = token.split("=", 1)[0]
                raise ValueError(
                    f"Argumento extra não permitido: {name!r}. Apenas --add-host é aceito."
                )
            if not value or len(value) > 512 or any(ch.isspace() for ch in value) or ":" not in value:
                raise ValueError(f"Valor inválido para --add-host: {value!r} (use host:ip).")
            result.extend(["--add-host", value])
        return result

    @field_validator("user", "working_dir", "hostname", "domainname", "stop_signal",
                     "ipc_mode", "pid_mode", "uts_mode", "userns_mode", "runtime", "gpus",
                     "cgroup_parent", "cpuset_cpus", mode="before")
    @classmethod
    def _simple_text(cls, v: Any) -> str:
        text = _clean_text(v)
        if len(text) > MAX_TEXT or _has_control(text):
            raise ValueError("Valor inválido.")
        return text

    @field_validator("platform", mode="before")
    @classmethod
    def _platform(cls, v: Any) -> str:
        return validate_platform(v)

    @field_validator("env", mode="before")
    @classmethod
    def _env(cls, v: Any) -> dict[str, str]:
        return _validate_env(v)

    @field_validator("labels", mode="before")
    @classmethod
    def _labels(cls, v: Any) -> dict[str, str]:
        return _validate_labels(v)

    @field_validator("sysctls", mode="before")
    @classmethod
    def _sysctls(cls, v: Any) -> dict[str, str]:
        if v is None:
            return {}
        if not isinstance(v, dict):
            raise ValueError("Sysctls devem ser um objeto chave/valor.")
        if len(v) > 256:
            raise ValueError("Limite de sysctls excedido.")
        result: dict[str, str] = {}
        for key, value in v.items():
            k = str(key).strip()
            if not SYSCTL_KEY_RE.match(k) or _has_control(k):
                raise ValueError(f"Sysctl inválido: {str(key)[:80]!r}")
            val = str(value).strip()
            if len(k) > 256 or len(val) > 1024 or _has_control(val):
                raise ValueError(f"Valor de sysctl inválido para {k}.")
            result[k] = val
        return result

    @field_validator("log_opts", mode="before")
    @classmethod
    def _log_opts(cls, v: Any) -> dict[str, str]:
        if v is None:
            return {}
        if not isinstance(v, dict):
            raise ValueError("Opções de log devem ser um objeto chave/valor.")
        if len(v) > 128:
            raise ValueError("Limite de opções de log excedido.")
        result: dict[str, str] = {}
        for key, value in v.items():
            k = str(key).strip()
            if not k or len(k) > 256 or "=" in k or _has_control(k):
                raise ValueError(f"Opção de log inválida: {str(key)[:80]!r}")
            val = str(value)
            if len(val) > 4096 or _has_control(val):
                raise ValueError(f"Valor inválido para a opção de log {k}.")
            result[k] = val
        return result

    @field_validator("dns", mode="before")
    @classmethod
    def _dns(cls, v: Any) -> list[str]:
        return [_validate_ip(item, "DNS") for item in clean_str_list(v)]

    @field_validator("dns_search", "dns_opts", "cap_add", "cap_drop", "security_opt", "devices",
                     "group_add", mode="before")
    @classmethod
    def _clean_lists(cls, v: Any) -> list[str]:
        if isinstance(v, str):
            v = v.splitlines()
        return clean_str_list(v, label="Lista de opções")

    @field_validator("extra_hosts", mode="before")
    @classmethod
    def _extra_hosts(cls, v: Any) -> list[str]:
        if isinstance(v, str):
            v = v.splitlines()
        result = clean_str_list(v, label="Hosts extras")
        for entry in result:
            if ":" not in entry or len(entry) > 512 or any(ch.isspace() for ch in entry):
                raise ValueError(
                    f"Host extra inválido: {entry!r}. Use o formato host:ip (ex.: api.local:10.0.0.5)."
                )
        return result

    @model_validator(mode="after")
    def _cross_checks(self) -> "ContainerSpec":
        if self.auto_remove and self.restart_policy != "no":
            raise ValueError(
                "Não é possível combinar 'remover automaticamente' (--rm) com política de reinício."
            )
        if self.clear_entrypoint and self.entrypoint:
            raise ValueError("Escolha entre informar um entrypoint ou limpar o entrypoint da imagem.")
        if self.networks and self.network_mode and self.network_mode not in ("", "default"):
            raise ValueError(
                "Redes adicionais não podem ser combinadas com um modo de rede fixo (host, none, container ou bridge)."
            )
        if self.network_mode not in ("", "default", "bridge", "host", "none"):
            if self.network_mode.startswith("container:"):
                target = self.network_mode.split(":", 1)[1]
                if not NAME_RE.match(target):
                    raise ValueError("Modo 'container:<nome>' inválido.")
            elif not NAME_RE.match(self.network_mode):
                raise ValueError("Modo de rede inválido.")
        if self.no_healthcheck and self.healthcheck.enabled:
            raise ValueError("Não é possível desativar o healthcheck e configurá-lo ao mesmo tempo.")
        if self.cpuset_cpus and any(ch.isspace() for ch in self.cpuset_cpus):
            raise ValueError("CPUs permitidas inválidas (ex.: 0-1,4).")
        if self.memory_swap_mb is not None and self.memory_swap_mb != -1:
            if self.memory_mb is not None and self.memory_swap_mb != 0 and self.memory_swap_mb < self.memory_mb:
                raise ValueError(
                    "O limite de memória + swap deve ser maior ou igual à memória (ou -1 para ilimitado)."
                )
        return self


class ContainerCreatePayload(StrictModel):
    spec: ContainerSpec
    terminal: TerminalConfig = Field(default_factory=TerminalConfig)


class ContainerConfigPayload(StrictModel):
    spec: ContainerSpec
    terminal: TerminalConfig = Field(default_factory=TerminalConfig)
    apply: bool = False


class TerminalPayload(StrictModel):
    terminal: TerminalConfig


class HostTerminalPayload(StrictModel):

    shell: str = ""

    @field_validator("shell", mode="before")
    @classmethod
    def _shell(cls, v: Any) -> str:
        text = _clean_text(v)
        if any(ch in text for ch in "\n\r\x00") or any(ch.isspace() for ch in text):
            raise ValueError("O shell deve ser um caminho absoluto, sem espaços (ex.: /bin/bash).")
        if text and not text.startswith("/"):
            raise ValueError("Use um caminho absoluto para o shell (ex.: /bin/bash).")
        return text


class ExecPayload(StrictModel):
    command: str = Field(min_length=1, max_length=20000)
    shell: bool = True
    timeout: int = Field(default=30, ge=1, le=300)

    @field_validator("command", mode="before")
    @classmethod
    def _cmd(cls, v: Any) -> str:
        text = _clean_text(v)
        if not text:
            raise ValueError("Informe um comando.")
        if "\x00" in text:
            raise ValueError("Comando inválido.")
        return text


class ImageRunPayload(StrictModel):
    image: str
    command: str = Field(min_length=1, max_length=20000)
    shell: bool = True
    timeout: int = Field(default=60, ge=1, le=300)

    @field_validator("image", mode="before")
    @classmethod
    def _image(cls, v: Any) -> str:
        return validate_image_ref(str(v) if v is not None else "")

    @field_validator("command", mode="before")
    @classmethod
    def _cmd(cls, v: Any) -> str:
        text = _clean_text(v)
        if not text:
            raise ValueError("Informe um comando.")
        if "\x00" in text:
            raise ValueError("Comando inválido.")
        return text


class ImagePullPayload(StrictModel):
    reference: str
    platform: str = ""

    @field_validator("reference", mode="before")
    @classmethod
    def _ref(cls, v: Any) -> str:
        return validate_image_ref(str(v) if v is not None else "")

    @field_validator("platform", mode="before")
    @classmethod
    def _platform(cls, v: Any) -> str:
        return validate_platform(v)


class ImageRemovePayload(StrictModel):
    force: bool = False


class ImageTagPayload(StrictModel):
    source: str
    target: str

    @field_validator("source", "target", mode="before")
    @classmethod
    def _ref(cls, v: Any) -> str:
        return validate_image_ref(str(v) if v is not None else "")


class BuildContextGitPayload(StrictModel):
    url: str
    ref: str = ""

    @field_validator("url", mode="before")
    @classmethod
    def _url(cls, v: Any) -> str:
        return validate_build_context_git_url(v)

    @field_validator("ref", mode="before")
    @classmethod
    def _ref(cls, v: Any) -> str:
        return validate_build_context_git_ref(v)


class ImageBuildPayload(StrictModel):
    tag: str
    context: str = ""
    context_id: str = ""
    dockerfile: str = ""
    dockerfile_content: str | None = None
    build_args: dict[str, str] = Field(default_factory=dict)
    no_cache: bool = False
    platform: str = ""
    target: str = ""
    labels: dict[str, str] = Field(default_factory=dict)
    pull: bool = False
    network: str = ""
    extra_hosts: list[str] = Field(default_factory=list)
    cache_from: list[str] = Field(default_factory=list)
    cache_to: str = ""
    no_cache_filter: str = ""

    @field_validator("tag", mode="before")
    @classmethod
    def _tag(cls, v: Any) -> str:
        return validate_image_ref(str(v) if v is not None else "")

    @field_validator("context", "dockerfile", mode="before")
    @classmethod
    def _path(cls, v: Any) -> str:
        text = _clean_text(v)
        if len(text) > MAX_PATH or _has_control(text):
            raise ValueError("Caminho inválido.")
        return text

    @field_validator("context_id", mode="before")
    @classmethod
    def _context_id(cls, v: Any) -> str:
        text = _clean_text(v)
        if len(text) > MAX_CONTEXT_ID or _has_control(text):
            raise ValueError("Identificador de contexto inválido.")
        return text

    @field_validator("dockerfile_content", mode="before")
    @classmethod
    def _dockerfile_content(cls, v: Any) -> str | None:
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("O conteúdo do Dockerfile deve ser um texto.")
        try:
            raw = v.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError("O conteúdo do Dockerfile contém caracteres inválidos.") from exc
        if len(raw) > MAX_DOCKERFILE_CONTENT_BYTES:
            raise ValueError("O conteúdo do Dockerfile excede o limite de 256 KiB.")
        for ch in v:
            code = ord(ch)
            if ch in ("\n", "\r", "\t"):
                continue
            if code < 32 or code == 127:
                raise ValueError("O conteúdo do Dockerfile contém caracteres de controle inválidos.")
        if not v.strip():
            raise ValueError("O conteúdo do Dockerfile não pode ficar vazio.")
        return v

    @field_validator("platform", mode="before")
    @classmethod
    def _platform(cls, v: Any) -> str:
        return validate_platform(v)

    @field_validator("build_args", mode="before")
    @classmethod
    def _build_args(cls, v: Any) -> dict[str, str]:
        if v is None:
            return {}
        if not isinstance(v, dict):
            raise ValueError("build_args deve ser um objeto chave/valor.")
        if len(v) > 128:
            raise ValueError("Limite de argumentos de build excedido.")
        result: dict[str, str] = {}
        for key, value in v.items():
            k = str(key).strip()
            if not k or len(k) > 256 or "=" in k or _has_control(k):
                raise ValueError(f"Argumento de build inválido: {str(key)[:80]!r}")
            val = str(value) if value is not None else ""
            if len(val) > MAX_ENV_VALUE or any(ch in val for ch in "\x00\r\n"):
                raise ValueError(f"Valor inválido para o argumento de build {k}.")
            result[k] = val
        return result

    @field_validator("target", "no_cache_filter", mode="before")
    @classmethod
    def _stage_name(cls, v: Any) -> str:
        text = _clean_text(v)
        if not text:
            return ""
        if (
            len(text) > 256
            or _has_control(text)
            or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$", text)
        ):
            raise ValueError("Nome de estágio inválido (use letras, números, '_', '.' ou '-').")
        return text

    @field_validator("network", mode="before")
    @classmethod
    def _network(cls, v: Any) -> str:
        text = _clean_text(v)
        if not text:
            return ""
        if len(text) > 128 or _has_control(text) or not NAME_RE.match(text):
            raise ValueError(
                "Rede de build inválida. Use default, host, none, bridge ou o nome de uma rede Docker."
            )
        return text

    @field_validator("labels", mode="before")
    @classmethod
    def _build_labels(cls, v: Any) -> dict[str, str]:
        if v is None:
            return {}
        if not isinstance(v, dict):
            raise ValueError("Labels devem ser um objeto chave/valor.")
        for key, value in v.items():
            raw_key = str(key)
            raw_value = "" if value is None else str(value)
            if any(ch in raw_key for ch in "\x00\r\n") or any(
                ch in raw_value for ch in "\x00\r\n"
            ):
                raise ValueError(f"Label de build inválida: {raw_key[:80]!r}")
        return _validate_labels(v)

    @field_validator("extra_hosts", mode="before")
    @classmethod
    def _build_extra_hosts(cls, v: Any) -> list[str]:
        if isinstance(v, str):
            v = v.splitlines()
        result = clean_str_list(v, label="Hosts extras")
        if len(result) > 64:
            raise ValueError("Limite de hosts extras excedido.")
        for entry in result:
            if (
                ":" not in entry
                or entry.startswith("-")
                or len(entry) > 512
                or any(ch.isspace() for ch in entry)
            ):
                raise ValueError(
                    f"Host extra inválido: {entry!r}. Use o formato host:ip (ex.: api.local:10.0.0.5)."
                )
        return result

    @field_validator("cache_from", mode="before")
    @classmethod
    def _cache_from(cls, v: Any) -> list[str]:
        if v is None:
            return []
        if isinstance(v, str):
            v = [line.strip() for line in v.splitlines() if line.strip()]
        if not isinstance(v, (list, tuple)):
            raise ValueError("cache_from deve ser uma lista de imagens.")
        if len(v) > 32:
            raise ValueError("Limite de imagens de cache excedido.")
        result: list[str] = []
        for item in v:
            ref = validate_image_ref(str(item) if item is not None else "")
            if ref not in result:
                result.append(ref)
        return result

    @field_validator("cache_to", mode="before")
    @classmethod
    def _cache_to(cls, v: Any) -> str:
        text = _clean_text(v)
        if not text:
            return ""
        if (
            len(text) > 512
            or _has_control(text)
            or not re.match(r"^[A-Za-z0-9_][A-Za-z0-9_./:=,@+-]{0,511}$", text)
        ):
            raise ValueError(
                "Destino de cache inválido (ex.: type=inline ou type=local,dest=/tmp/cache)."
            )
        return text

    @model_validator(mode="after")
    def _context_required(self) -> "ImageBuildPayload":
        if self.context and self.context_id:
            raise ValueError("Informe apenas o contexto no servidor ou o contexto gerenciado, não ambos.")
        if not self.context and not self.context_id:
            raise ValueError("Informe o diretório de contexto do build.")
        if self.dockerfile_content is not None and not self.context_id:
            raise ValueError("O conteúdo do Dockerfile só pode ser usado com um contexto gerenciado.")
        return self


class NetworkCreatePayload(StrictModel):
    name: str
    driver: str = "bridge"
    subnet: str = ""
    gateway: str = ""
    internal: bool = False
    attachable: bool = False
    labels: dict[str, str] = Field(default_factory=dict)

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, v: Any) -> str:
        text = _clean_text(v)
        if not NAME_RE.match(text):
            raise ValueError("Nome de rede inválido.")
        return text

    @field_validator("driver", mode="before")
    @classmethod
    def _driver(cls, v: Any) -> str:
        text = _clean_text(v) or "bridge"
        if text not in ("bridge", "overlay", "macvlan", "ipvlan", "none"):
            raise ValueError("Driver de rede inválido. Use bridge, overlay, macvlan, ipvlan ou none.")
        return text

    @field_validator("subnet", mode="before")
    @classmethod
    def _subnet(cls, v: Any) -> str:
        text = _clean_text(v)
        if not text:
            return ""
        try:
            ipaddress.ip_network(text, strict=False)
        except ValueError as exc:
            raise ValueError(f"Sub-rede inválida: {text!r} (ex.: 172.28.0.0/16).") from exc
        return text

    @field_validator("gateway", mode="before")
    @classmethod
    def _gateway(cls, v: Any) -> str:
        text = _clean_text(v)
        if not text:
            return ""
        try:
            return str(ipaddress.ip_address(text))
        except ValueError as exc:
            raise ValueError(
                f"Gateway inválido: {text!r} (use um endereço IP, ex.: 172.28.0.1)."
            ) from exc

    @field_validator("labels", mode="before")
    @classmethod
    def _labels(cls, v: Any) -> dict[str, str]:
        return _validate_labels(v)

    @model_validator(mode="after")
    def _check(self) -> "NetworkCreatePayload":
        if self.gateway and not self.subnet:
            raise ValueError("Informe a sub-rede ao definir um gateway.")
        if self.gateway and self.subnet:
            network = ipaddress.ip_network(self.subnet, strict=False)
            gateway = ipaddress.ip_address(self.gateway)
            if gateway.version != network.version or gateway not in network:
                raise ValueError(
                    f"O gateway {self.gateway} não pertence à sub-rede {self.subnet}."
                )
            if (
                network.version == 4
                and network.prefixlen < 31
                and gateway in (network.network_address, network.broadcast_address)
            ):
                raise ValueError(
                    f"O gateway {self.gateway} não pode ser o endereço de rede ou broadcast de {self.subnet}."
                )
        return self


class VolumeCreatePayload(StrictModel):
    name: str = ""
    driver: str = "local"
    labels: dict[str, str] = Field(default_factory=dict)

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, v: Any) -> str:
        text = _clean_text(v)
        if text and not VOLUME_NAME_RE.match(text):
            raise ValueError(
                "Nome de volume inválido. Use letras, números, '_', '.' ou '-' (até 128, sem começar por '-')."
            )
        return text

    @field_validator("driver", mode="before")
    @classmethod
    def _driver(cls, v: Any) -> str:
        text = _clean_text(v) or "local"
        if text != "local":
            raise ValueError("Driver de volume inválido. Use apenas 'local'.")
        return text

    @field_validator("labels", mode="before")
    @classmethod
    def _labels(cls, v: Any) -> dict[str, str]:
        return _validate_labels(v)


class BulkContainerActionPayload(StrictModel):

    names: list[str]
    action: Literal["start", "stop", "restart", "pause", "unpause"]

    @field_validator("names", mode="before")
    @classmethod
    def _names(cls, v: Any) -> list[str]:
        if not isinstance(v, list):
            raise ValueError("Informe a lista de containers.")
        if not v or len(v) > 64:
            raise ValueError("Selecione entre 1 e 64 containers.")
        result: list[str] = []
        seen: set[str] = set()
        for item in v:
            if not isinstance(item, str):
                raise ValueError("Nome de container inválido.")
            name = _clean_text(item)
            if not NAME_RE.match(name):
                raise ValueError(f"Nome de container inválido: {str(item)[:80]!r}")
            if name not in seen:
                seen.add(name)
                result.append(name)
        if not result:
            raise ValueError("Selecione entre 1 e 64 containers.")
        return result


class CleanupPayload(StrictModel):

    targets: list[Literal["containers", "images", "volumes", "networks", "builder"]]
    all_images: bool = False

    @field_validator("targets", mode="before")
    @classmethod
    def _targets(cls, v: Any) -> list[str]:
        if not isinstance(v, list) or not v:
            raise ValueError("Escolha pelo menos um tipo de recurso para limpar.")
        if len(v) > 5:
            raise ValueError("Tipos de limpeza inválidos.")
        allowed = ("containers", "images", "volumes", "networks", "builder")
        result: list[str] = []
        for item in v:
            if not isinstance(item, str):
                raise ValueError("Tipo de limpeza inválido.")
            text = item.strip().lower()
            if text not in allowed:
                raise ValueError("Tipo de limpeza inválido.")
            if text not in result:
                result.append(text)
        return result


class RestorePayload(StrictModel):

    settings: AppSettings | None = None
    profiles: dict[str, dict[str, Any]] = Field(default_factory=dict)
    mode: Literal["merge", "replace"] = "merge"

    @field_validator("profiles", mode="before")
    @classmethod
    def _profiles(cls, v: Any) -> dict[str, dict[str, Any]]:
        if v is None:
            return {}
        if not isinstance(v, dict):
            raise ValueError("Perfis inválidos no backup.")
        if len(v) > 200:
            raise ValueError("O backup contém perfis demais (máximo 200).")
        out: dict[str, dict[str, Any]] = {}
        for key, value in v.items():
            name = str(key).strip()
            if not NAME_RE.match(name):
                raise ValueError(f"Nome de perfil inválido no backup: {str(key)[:80]!r}")
            if not isinstance(value, dict):
                raise ValueError(f"Perfil inválido no backup: {name!r}")
            out[name] = value
        return out


class ActionResult(StrictModel):
    ok: bool = True
    message: str = ""
    output: str = ""


class CommandResult(StrictModel):
    exit_code: int
    output: str
    truncated: bool = False


class DeleteResult(ActionResult):
    profile_kept: bool = False


EnvMap = Annotated[dict[str, str], "Mapa de variáveis de ambiente"]
