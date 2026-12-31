from __future__ import annotations

import csv
import io
import ipaddress
import re
import shlex
from typing import Any

from .models import ContainerSpec, PortMapping, VolumeMount


def build_create_args(spec: ContainerSpec, *, name_override: str | None = None) -> list[str]:
    args: list[str] = ["create"]
    name = name_override or spec.name
    if name:
        args += ["--name", name]

    if spec.auto_remove:
        args.append("--rm")
    if spec.restart_policy != "no":
        policy = spec.restart_policy
        if policy == "on-failure" and spec.restart_max_retries > 0:
            policy = f"on-failure:{spec.restart_max_retries}"
        args += ["--restart", policy]

    if spec.interactive:
        args.append("-i")
    if spec.tty:
        args.append("-t")
    if spec.user:
        args += ["-u", spec.user]
    if spec.working_dir:
        args += ["-w", spec.working_dir]
    if spec.hostname:
        args += ["-h", spec.hostname]
    if spec.domainname:
        args += ["--domainname", spec.domainname]
    if spec.platform:
        args += ["--platform", spec.platform]
    if spec.pull_policy:
        args += ["--pull", spec.pull_policy]

    if spec.privileged:
        args.append("--privileged")
    if spec.read_only:
        args.append("--read-only")
    if spec.init:
        args.append("--init")

    for key, value in spec.env.items():
        args += ["-e", f"{key}={value}"]
    for key, value in spec.labels.items():
        args += ["--label", f"{key}={value}"]

    if spec.publish_all:
        args.append("-P")
    for port in spec.ports:
        host_part = ""
        if port.host_port:
            host_part = f"{port.host_ip + ':' if port.host_ip else ''}{port.host_port}:"
        elif port.host_ip:
            host_part = f"{port.host_ip}::"
        args += ["-p", f"{host_part}{port.container_port}/{port.protocol}"]

    for volume in spec.volumes:
        if volume.type == "tmpfs":
            options = [volume.tmpfs_options] if volume.tmpfs_options else []
            if volume.read_only:
                options.insert(0, "ro")
            tmpfs_value = (
                f"{volume.target}:{','.join(options)}" if options else volume.target
            )
            args += ["--tmpfs", tmpfs_value]
            continue
        source = f"{volume.source}:" if volume.source else ""
        suffix = ":ro" if volume.read_only else ""
        args += ["-v", f"{source}{volume.target}{suffix}"]

    if spec.networks:
        primary = spec.networks[0]
        args += ["--network", primary.name]
        if primary.ipv4_address:
            args += ["--ip", primary.ipv4_address]
        for alias in primary.aliases:
            args += ["--network-alias", alias]
    elif spec.network_mode and spec.network_mode != "default":
        args += ["--network", spec.network_mode]

    for value in spec.dns:
        args += ["--dns", value]
    for value in spec.dns_search:
        args += ["--dns-search", value]
    for value in spec.dns_opts:
        args += ["--dns-opt", value]
    for value in spec.extra_hosts:
        args += ["--add-host", value]
    for value in spec.cap_add:
        args += ["--cap-add", value]
    for value in spec.cap_drop:
        args += ["--cap-drop", value]
    for value in spec.security_opt:
        args += ["--security-opt", value]
    for value in spec.devices:
        args += ["--device", value]
    for value in spec.group_add:
        args += ["--group-add", value]
    for key, value in spec.sysctls.items():
        args += ["--sysctl", f"{key}={value}"]
    for ulimit in spec.ulimits:
        args += ["--ulimit", f"{ulimit.name}={ulimit.soft}:{ulimit.hard}"]

    if spec.memory_mb is not None:
        args += ["--memory", f"{spec.memory_mb}m"]
    if spec.memory_swap_mb is not None:
        swap = "-1" if spec.memory_swap_mb == -1 else f"{spec.memory_swap_mb}m"
        args += ["--memory-swap", swap]
    if spec.memory_reservation_mb is not None:
        args += ["--memory-reservation", f"{spec.memory_reservation_mb}m"]
    if spec.cpus is not None:
        args += ["--cpus", f"{spec.cpus:.15g}"]
    if spec.cpu_shares is not None:
        args += ["--cpu-shares", str(spec.cpu_shares)]
    if spec.cpuset_cpus:
        args += ["--cpuset-cpus", spec.cpuset_cpus]
    if spec.pids_limit is not None:
        args += ["--pids-limit", str(spec.pids_limit)]
    if spec.shm_size_mb is not None:
        args += ["--shm-size", f"{spec.shm_size_mb}m"]
    if spec.oom_kill_disable:
        args.append("--oom-kill-disable")
    if spec.oom_score_adj is not None:
        args += ["--oom-score-adj", str(spec.oom_score_adj)]
    if spec.stop_timeout is not None:
        args += ["--stop-timeout", str(spec.stop_timeout)]
    if spec.stop_signal:
        args += ["--stop-signal", spec.stop_signal]
    if spec.ipc_mode:
        args += ["--ipc", spec.ipc_mode]
    if spec.pid_mode:
        args += ["--pid", spec.pid_mode]
    if spec.uts_mode:
        args += ["--uts", spec.uts_mode]
    if spec.userns_mode:
        args += ["--userns", spec.userns_mode]
    if spec.runtime:
        args += ["--runtime", spec.runtime]
    if spec.gpus:
        args += ["--gpus", spec.gpus]
    if spec.cgroup_parent:
        args += ["--cgroup-parent", spec.cgroup_parent]

    if spec.no_healthcheck:
        args.append("--no-healthcheck")
    elif spec.healthcheck.enabled:
        hc = spec.healthcheck
        args += ["--health-cmd", hc.command]
        if hc.interval:
            args += ["--health-interval", hc.interval]
        if hc.timeout:
            args += ["--health-timeout", hc.timeout]
        args += ["--health-retries", str(hc.retries)]
        if hc.start_period:
            args += ["--health-start-period", hc.start_period]
        if hc.start_interval:
            args += ["--health-start-interval", hc.start_interval]

    if spec.log_driver:
        args += ["--log-driver", spec.log_driver]
    for key, value in spec.log_opts.items():
        args += ["--log-opt", f"{key}={value}"]

    if spec.extra_args:
        args += list(spec.extra_args)

    if spec.entrypoint:
        args += ["--entrypoint", spec.entrypoint[0]]
        effective_command = [*spec.entrypoint[1:], *spec.command]
    elif spec.clear_entrypoint:
        args += ["--entrypoint", ""]
        effective_command = list(spec.command)
    else:
        effective_command = list(spec.command)

    args.append(spec.image)
    args += effective_command
    return args


def extra_network_connections(spec: ContainerSpec) -> list[dict[str, Any]]:
    if len(spec.networks) <= 1:
        return []
    return [
        {"name": net.name, "ipv4_address": net.ipv4_address, "aliases": list(net.aliases)}
        for net in spec.networks[1:]
    ]


def _ns_to_duration(value: Any) -> str:
    try:
        ns = int(value or 0)
    except (TypeError, ValueError):
        return ""
    if ns <= 0:
        return ""
    if ns % 1_000_000_000 == 0:
        return f"{ns // 1_000_000_000}s"
    if ns % 1_000_000 == 0:
        return f"{ns // 1_000_000}ms"
    return f"{ns // 1_000}us"


def _env_list_to_dict(values: Any) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in values or []:
        text = str(item)
        if "=" in text:
            key, value = text.split("=", 1)
            if key:
                result[key] = value
    return result


def _bytes_to_mb(value: Any) -> int | None:
    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    return max(1, round(number / (1024 * 1024)))


def _int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _normalize_inspect_host_ip(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return ""
    if ":" not in text and "[" not in text:
        return text
    inner = text[1:-1] if text.startswith("[") and text.endswith("]") else text
    if "%" in inner:
        return None
    try:
        addr = ipaddress.ip_address(inner)
    except ValueError:
        return None
    if addr.version != 6:
        return None
    return f"[{addr.compressed}]"


_GPU_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.+-]+$")
_GPU_ID_RE = re.compile(r"^[A-Za-z0-9_.:+-]+$")


def _gpus_from_device_requests(requests: Any) -> str:
    if not isinstance(requests, list) or len(requests) != 1:
        return ""
    req = requests[0]
    if not isinstance(req, dict):
        return ""
    options = req.get("Options")
    if options is not None and not isinstance(options, dict):
        return ""
    if options:
        return ""
    capabilities = req.get("Capabilities")
    if not isinstance(capabilities, list) or len(capabilities) != 1:
        return ""
    caps_raw = capabilities[0]
    if not isinstance(caps_raw, list) or not caps_raw:
        return ""
    caps: list[str] = []
    for item in caps_raw:
        if not isinstance(item, str) or not item or not _GPU_TOKEN_RE.match(item):
            return ""
        caps.append(item)
    caps_lower = [item.lower() for item in caps]
    if "gpu" not in caps_lower:
        return ""
    driver_raw = req.get("Driver")
    if driver_raw is None:
        driver = ""
    elif isinstance(driver_raw, str):
        driver = driver_raw
    else:
        return ""
    if driver and not _GPU_TOKEN_RE.match(driver):
        return ""
    ids_raw = req.get("DeviceIDs")
    if ids_raw is None:
        device_ids: list[str] = []
    elif isinstance(ids_raw, list):
        device_ids = []
        for item in ids_raw:
            if not isinstance(item, str) or not item or not _GPU_ID_RE.match(item):
                return ""
            device_ids.append(item)
    else:
        return ""
    count = _int_or_none(req.get("Count"))
    if count is None:
        count = 0
    if count < -1:
        return ""
    if count == -1 and not device_ids and not driver and caps_lower == ["gpu"]:
        return "all"
    fields: list[str] = []
    if driver:
        fields.append(f"driver={driver}")
    if count > 0:
        fields.append(f"count={count}")
    elif count == -1 and not device_ids:
        fields.append("count=all")
    if device_ids:
        fields.append("device=" + ",".join(device_ids))
    if caps_lower != ["gpu"]:
        fields.append("capabilities=" + ",".join(caps))
    if not fields:
        return ""
    out = io.StringIO()
    csv.writer(out, lineterminator="").writerow(fields)
    result = out.getvalue()
    if not result or len(result) > 2048:
        return ""
    return result


_SAFE_INSPECT_KEYS = (
    "name", "image", "command", "entrypoint", "restart_policy",
    "restart_max_retries", "auto_remove", "interactive", "tty", "start",
    "user", "working_dir", "hostname", "domainname", "privileged",
    "read_only", "init", "env", "labels", "ports", "publish_all",
    "volumes", "network_mode", "networks", "dns", "dns_search",
    "dns_opts", "extra_hosts", "cap_add", "cap_drop", "security_opt",
    "devices", "group_add", "sysctls", "ulimits", "memory_mb",
    "memory_swap_mb", "memory_reservation_mb", "cpus", "cpu_shares",
    "cpuset_cpus", "pids_limit", "shm_size_mb", "oom_kill_disable",
    "oom_score_adj", "stop_timeout", "stop_signal", "ipc_mode",
    "pid_mode", "uts_mode", "userns_mode", "runtime", "gpus",
    "cgroup_parent", "healthcheck", "no_healthcheck", "log_driver",
    "log_opts",
)


def spec_from_inspect(data: dict[str, Any], *, name: str | None = None) -> ContainerSpec:
    config = data.get("Config") or {}
    host = data.get("HostConfig") or {}
    net_settings = data.get("NetworkSettings") or {}

    container_id = str(data.get("Id") or "")
    container_name = name or str(data.get("Name") or "").lstrip("/")
    short_id = container_id[:12]

    network_mode_raw = str(host.get("NetworkMode") or "")
    networks: list[dict[str, Any]] = []
    if network_mode_raw.startswith("container:"):
        network_mode = network_mode_raw
    elif network_mode_raw in ("", "default", "bridge", "host", "none"):
        network_mode = "" if network_mode_raw in ("", "default") else network_mode_raw
    else:
        network_mode = ""

    if network_mode not in ("host", "none") and not network_mode.startswith("container:"):
        for net_name, net_data in (net_settings.get("Networks") or {}).items():
            if net_name in ("bridge", "host", "none") or net_name.startswith("container:"):
                continue
            aliases = []
            for alias in (net_data or {}).get("Aliases") or []:
                alias = str(alias)
                if not alias or alias == container_name or alias == container_id:
                    continue
                if short_id and container_id.startswith(alias) and len(alias) >= 8:
                    continue
                if alias not in aliases:
                    aliases.append(alias)
            ipam = (net_data or {}).get("IPAMConfig") or {}
            networks.append(
                {
                    "name": net_name,
                    "ipv4_address": str(ipam.get("IPv4Address") or ""),
                    "aliases": aliases,
                }
            )

    if (
        network_mode_raw
        and network_mode_raw not in ("", "default", "bridge", "host", "none")
        and not network_mode_raw.startswith("container:")
        and not networks
    ):
        network_mode = network_mode_raw

    ports: list[dict[str, Any]] = []
    for container_port, bindings in (host.get("PortBindings") or {}).items():
        if "/" in str(container_port):
            port_number, proto = str(container_port).split("/", 1)
        else:
            port_number, proto = str(container_port), "tcp"
        if proto not in ("tcp", "udp", "sctp"):
            proto = "tcp"
        for binding in bindings or []:
            if not isinstance(binding, dict):
                continue
            host_ip = _normalize_inspect_host_ip(binding.get("HostIp"))
            if host_ip is None:
                continue
            candidate = {
                "host_ip": host_ip,
                "host_port": str(binding.get("HostPort") or ""),
                "container_port": port_number,
                "protocol": proto,
            }
            try:
                ports.append(PortMapping.model_validate(candidate).model_dump(mode="json"))
            except Exception:
                continue

    tmpfs_options_by_dest: dict[str, str] = {}
    for destination, options in (host.get("Tmpfs") or {}).items():
        dest = str(destination or "")
        if not dest:
            continue
        tmpfs_options_by_dest[dest] = (
            options if isinstance(options, str) else str(options or "")
        )

    volumes: list[dict[str, Any]] = []
    for mount in data.get("Mounts") or []:
        if not isinstance(mount, dict):
            continue
        mtype = str(mount.get("Type") or "")
        destination = str(mount.get("Destination") or "")
        candidate: dict[str, Any] | None = None
        if mtype == "bind":
            candidate = {
                "type": "bind",
                "source": str(mount.get("Source") or ""),
                "target": destination,
                "read_only": not bool(mount.get("RW", True)),
            }
        elif mtype == "volume":
            candidate = {
                "type": "volume",
                "source": str(mount.get("Name") or ""),
                "target": destination,
                "read_only": not bool(mount.get("RW", True)),
            }
        elif mtype == "tmpfs":
            candidate = {
                "type": "tmpfs",
                "source": "",
                "target": destination,
                "read_only": not bool(mount.get("RW", True)),
                "tmpfs_options": tmpfs_options_by_dest.get(destination, ""),
            }
        if candidate is None:
            continue
        try:
            volumes.append(VolumeMount.model_validate(candidate).model_dump(mode="json"))
        except Exception:
            continue

    for destination, options in tmpfs_options_by_dest.items():
        if not any(v["type"] == "tmpfs" and v["target"] == destination for v in volumes):
            candidate = {
                "type": "tmpfs",
                "source": "",
                "target": destination,
                "read_only": False,
                "tmpfs_options": options,
            }
            try:
                volumes.append(VolumeMount.model_validate(candidate).model_dump(mode="json"))
            except Exception:
                continue

    env = _env_list_to_dict(config.get("Env"))
    labels = {str(k): str(v) for k, v in (config.get("Labels") or {}).items()}

    hostname = str(config.get("Hostname") or "")
    if hostname == short_id or network_mode == "host":
        hostname = ""

    restart = host.get("RestartPolicy") or {}
    restart_name = str(restart.get("Name") or "no")
    if restart_name not in ("no", "always", "unless-stopped", "on-failure"):
        restart_name = "no"
    restart_max = _int_or_none(restart.get("MaximumRetryCount")) or 0

    hc_raw = config.get("Healthcheck") or {}
    hc_test = hc_raw.get("Test") or []
    healthcheck = {"enabled": False}
    no_healthcheck = False
    if hc_test:
        if hc_test[0] == "NONE":
            no_healthcheck = True
        elif hc_test[0] == "CMD-SHELL" and len(hc_test) > 1:
            healthcheck = {
                "enabled": True,
                "command": str(hc_test[1]),
                "interval": _ns_to_duration(hc_raw.get("Interval")) or "30s",
                "timeout": _ns_to_duration(hc_raw.get("Timeout")) or "30s",
                "retries": _int_or_none(hc_raw.get("Retries")) or 3,
                "start_period": _ns_to_duration(hc_raw.get("StartPeriod")),
                "start_interval": _ns_to_duration(hc_raw.get("StartInterval")),
            }
        elif hc_test[0] == "CMD" and len(hc_test) > 1:
            healthcheck = {
                "enabled": True,
                "command": shlex.join([str(x) for x in hc_test[1:]]),
                "interval": _ns_to_duration(hc_raw.get("Interval")) or "30s",
                "timeout": _ns_to_duration(hc_raw.get("Timeout")) or "30s",
                "retries": _int_or_none(hc_raw.get("Retries")) or 3,
                "start_period": _ns_to_duration(hc_raw.get("StartPeriod")),
                "start_interval": _ns_to_duration(hc_raw.get("StartInterval")),
            }

    log_cfg = host.get("LogConfig") or {}
    log_driver = str(log_cfg.get("Type") or "")
    log_opts = {str(k): str(v) for k, v in (log_cfg.get("Config") or {}).items()}
    if log_driver == "json-file" and not log_opts:
        log_driver = ""

    memory = _bytes_to_mb(host.get("Memory"))
    memory_swap = _int_or_none(host.get("MemorySwap"))
    if memory_swap in (None, 0):
        memory_swap_spec = None
    elif memory_swap == -1:
        memory_swap_spec = -1
    else:
        memory_swap_spec = _bytes_to_mb(memory_swap)
    memory_reservation = _bytes_to_mb(host.get("MemoryReservation"))

    cpus: float | None = None
    nano_cpus = _int_or_none(host.get("NanoCpus"))
    if nano_cpus:
        cpus = nano_cpus / 1_000_000_000

    cpu_shares = _int_or_none(host.get("CpuShares")) or None
    pids_limit = host.get("PidsLimit")
    pids_limit = int(pids_limit) if pids_limit is not None else None
    shm = _bytes_to_mb(host.get("ShmSize"))

    oom_score = _int_or_none(host.get("OomScoreAdj"))
    if oom_score == 0:
        oom_score = None

    runtime = str(host.get("Runtime") or "")
    if runtime in ("", "runc"):
        runtime = ""

    ipc_mode = str(host.get("IpcMode") or "")
    if ipc_mode in ("", "private"):
        ipc_mode = ""

    ulimits: list[dict[str, Any]] = []
    for item in host.get("Ulimits") or []:
        if not isinstance(item, dict):
            continue
        ulimits.append(
            {
                "name": str(item.get("Name") or ""),
                "soft": int(item.get("Soft", 0)),
                "hard": int(item.get("Hard", 0)),
            }
        )

    stop_signal = str(config.get("StopSignal") or "")
    if stop_signal == "SIGTERM":
        stop_signal = ""

    stop_timeout = _int_or_none(config.get("StopTimeout"))

    devices: list[str] = []
    for dev in host.get("Devices") or []:
        if not isinstance(dev, dict):
            continue
        path = str(dev.get("PathOnHost") or "")
        target = str(dev.get("PathInContainer") or "")
        perms = str(dev.get("CgroupPermissions") or "")
        if not path:
            continue
        if target and target != path:
            entry = f"{path}:{target}:{perms}" if perms else f"{path}:{target}"
        elif perms:
            entry = f"{path}:{path}:{perms}"
        else:
            entry = path
        devices.append(entry)

    raw: dict[str, Any] = {
        "name": container_name,
        "image": str(config.get("Image") or ""),
        "command": [str(x) for x in (config.get("Cmd") or [])],
        "entrypoint": [str(x) for x in (config.get("Entrypoint") or [])],
        "restart_policy": restart_name,
        "restart_max_retries": restart_max if restart_name == "on-failure" else 0,
        "auto_remove": bool(host.get("AutoRemove")),
        "interactive": bool(config.get("OpenStdin")),
        "tty": bool(config.get("Tty")),
        "start": True,
        "user": str(config.get("User") or ""),
        "working_dir": str(config.get("WorkingDir") or ""),
        "hostname": hostname,
        "domainname": str(config.get("Domainname") or ""),
        "privileged": bool(host.get("Privileged")),
        "read_only": bool(host.get("ReadonlyRootfs")),
        "init": bool(host.get("Init")),
        "env": env,
        "labels": labels,
        "ports": ports,
        "publish_all": bool(host.get("PublishAllPorts")),
        "volumes": volumes,
        "network_mode": "" if networks else network_mode,
        "networks": networks,
        "dns": [str(x) for x in (host.get("Dns") or [])],
        "dns_search": [str(x) for x in (host.get("DnsSearch") or [])],
        "dns_opts": [str(x) for x in (host.get("DnsOptions") or [])],
        "extra_hosts": [str(x) for x in (host.get("ExtraHosts") or [])],
        "cap_add": [str(x) for x in (host.get("CapAdd") or [])],
        "cap_drop": [str(x) for x in (host.get("CapDrop") or [])],
        "security_opt": [str(x) for x in (host.get("SecurityOpt") or [])],
        "devices": devices,
        "group_add": [str(x) for x in (host.get("GroupAdd") or [])],
        "sysctls": {str(k): str(v) for k, v in (host.get("Sysctls") or {}).items()},
        "ulimits": ulimits,
        "memory_mb": memory,
        "memory_swap_mb": memory_swap_spec,
        "memory_reservation_mb": memory_reservation,
        "cpus": cpus,
        "cpu_shares": cpu_shares,
        "cpuset_cpus": str(host.get("CpusetCpus") or ""),
        "pids_limit": pids_limit,
        "shm_size_mb": shm,
        "oom_kill_disable": bool(host.get("OomKillDisable")),
        "oom_score_adj": oom_score,
        "stop_timeout": stop_timeout,
        "stop_signal": stop_signal,
        "ipc_mode": ipc_mode,
        "pid_mode": str(host.get("PidMode") or ""),
        "uts_mode": str(host.get("UTSMode") or ""),
        "userns_mode": str(host.get("UsernsMode") or ""),
        "runtime": runtime,
        "gpus": _gpus_from_device_requests(host.get("DeviceRequests") or []),
        "cgroup_parent": str(host.get("CgroupParent") or ""),
        "healthcheck": healthcheck,
        "no_healthcheck": no_healthcheck,
        "log_driver": log_driver,
        "log_opts": log_opts,
    }

    try:
        return ContainerSpec.model_validate(raw)
    except Exception:
        base: dict[str, Any] = {"image": raw.get("image") or "scratch"}
        try:
            ContainerSpec.model_validate(base)
        except Exception:
            base = {"image": "scratch"}
        cleaned: dict[str, Any] = {}
        for key in _SAFE_INSPECT_KEYS:
            if key == "image" or key not in raw:
                continue
            try:
                ContainerSpec.model_validate({**base, **cleaned, key: raw[key]})
            except Exception:
                continue
            cleaned[key] = raw[key]
        return ContainerSpec.model_validate({**base, **cleaned})


def canonical_spec(spec: ContainerSpec) -> dict[str, Any]:
    return spec.model_dump(mode="json", exclude={"start"})
