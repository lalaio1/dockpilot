from docker_admin.models import ContainerSpec
from docker_admin.specs import (
    build_create_args,
    canonical_spec,
    extra_network_connections,
    spec_from_inspect,
)


def _pairs(args):
    return [(args[i], args[i + 1]) for i in range(len(args) - 1) if args[i].startswith("-")]


def test_build_create_args_full_flags():
    spec = ContainerSpec(
        name="app",
        image="debian:bookworm-slim",
        command=["sleep", "infinity"],
        restart_policy="on-failure",
        restart_max_retries=5,
        env={"APP_ENV": "prod"},
        labels={"team": "infra"},
        ports=[{"host_ip": "127.0.0.1", "host_port": "8080", "container_port": "80"}],
        volumes=[
            {"type": "volume", "source": "dados", "target": "/data"},
            {"type": "tmpfs", "target": "/tmp"},
        ],
        memory_mb=256,
        cpus=0.5,
        security_opt=["no-new-privileges:true"],
        healthcheck={"enabled": True, "command": "curl -f http://localhost"},
        extra_args=["--add-host", "api.local:10.0.0.5"],
    )
    args = build_create_args(spec)
    assert args[0] == "create"
    assert args[-3:] == ["debian:bookworm-slim", "sleep", "infinity"]
    joined = " ".join(args)
    assert "--name app" in joined
    assert "--restart on-failure:5" in joined
    assert "-e APP_ENV=prod" in joined
    assert "--label team=infra" in joined
    assert "-p 127.0.0.1:8080:80/tcp" in joined
    assert "-v dados:/data" in joined
    assert "--tmpfs /tmp" in joined
    assert "--memory 256m" in joined
    assert "--cpus 0.5" in joined
    assert "--security-opt no-new-privileges:true" in joined
    assert "--health-cmd curl -f http://localhost" in joined
    assert "--add-host api.local:10.0.0.5" in joined


def test_build_create_args_entrypoint_variants():
    base = ContainerSpec(image="alpine", command=["-c", "echo oi"])
    args = build_create_args(base)
    assert args[-3:] == ["alpine", "-c", "echo oi"]

    custom = ContainerSpec(image="alpine", entrypoint=["/bin/sh"], command=["-c", "echo oi"])
    args = build_create_args(custom)
    assert args[-5:] == ["--entrypoint", "/bin/sh", "alpine", "-c", "echo oi"]

    cleared = ContainerSpec(image="alpine", clear_entrypoint=True, command=["echo", "oi"])
    args = build_create_args(cleared)
    idx = args.index("--entrypoint")
    assert args[idx + 1] == ""


def test_networks_primary_and_secondary_connections():
    spec = ContainerSpec(
        image="alpine",
        networks=[
            {"name": "frontend", "ipv4_address": "172.20.0.5", "aliases": ["web"]},
            {"name": "backend"},
        ],
    )
    args = build_create_args(spec)
    joined = " ".join(args)
    assert "--network frontend" in joined
    assert "--ip 172.20.0.5" in joined
    assert "--network-alias web" in joined
    assert extra_network_connections(spec) == [
        {"name": "backend", "ipv4_address": "", "aliases": []}
    ]


def test_canonical_spec_ignores_start_but_detects_changes():
    spec = ContainerSpec(image="alpine", start=True, env={"A": "1"})
    other = spec.model_copy(update={"start": False})
    assert canonical_spec(spec) == canonical_spec(other)
    changed = spec.model_copy(update={"env": {"A": "2"}})
    assert canonical_spec(spec) != canonical_spec(changed)


def test_spec_from_inspect_roundtrip():
    inspect = {
        "Id": "abcdef1234567890",
        "Name": "/app",
        "Config": {
            "Image": "debian:bookworm-slim",
            "Cmd": ["sleep", "infinity"],
            "Entrypoint": ["/bin/sh"],
            "Env": ["APP_ENV=prod", "PATH=/usr/bin"],
            "Labels": {"team": "infra"},
            "OpenStdin": True,
            "Tty": True,
            "User": "1000",
            "WorkingDir": "/srv",
            "Hostname": "abcdef123456",
            "Healthcheck": {
                "Test": ["CMD-SHELL", "curl -f http://localhost"],
                "Interval": 30_000_000_000,
                "Timeout": 5_000_000_000,
                "Retries": 3,
            },
        },
        "HostConfig": {
            "NetworkMode": "minha-rede",
            "PortBindings": {"80/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8080"}]},
            "RestartPolicy": {"Name": "on-failure", "MaximumRetryCount": 2},
            "Memory": 512 * 1024 * 1024,
            "NanoCpus": 1_000_000_000,
            "CapDrop": ["ALL"],
            "ReadonlyRootfs": False,
            "Privileged": False,
            "AutoRemove": False,
            "LogConfig": {"Type": "json-file", "Config": {}},
        },
        "NetworkSettings": {
            "Networks": {
                "minha-rede": {
                    "IPAMConfig": {"IPv4Address": "172.30.0.9"},
                    "Aliases": ["app"],
                }
            }
        },
        "Mounts": [
            {"Type": "volume", "Name": "dados", "Destination": "/data", "RW": True},
            {"Type": "bind", "Source": "/host", "Destination": "/container", "RW": False},
        ],
    }
    spec = spec_from_inspect(inspect)
    assert spec.name == "app"
    assert spec.env == {"APP_ENV": "prod", "PATH": "/usr/bin"}
    assert spec.hostname == ""
    assert spec.ports[0].host_port == "8080"
    assert spec.restart_policy == "on-failure" and spec.restart_max_retries == 2
    assert spec.memory_mb == 512 and spec.cpus == 1.0
    assert spec.healthcheck.enabled and spec.healthcheck.command == "curl -f http://localhost"
    assert spec.healthcheck.timeout == "5s"
    assert spec.networks[0].name == "minha-rede"
    assert spec.networks[0].ipv4_address == "172.30.0.9"
    assert spec.networks[0].aliases == []
    assert {v.type for v in spec.volumes} == {"volume", "bind"}
    assert spec.network_mode == ""
    assert "--network minha-rede" in " ".join(build_create_args(spec))


def test_spec_from_inspect_custom_network_fallback():
    inspect = {
        "Id": "abcdef1234567890",
        "Config": {"Image": "alpine", "Cmd": ["sh"]},
        "HostConfig": {"NetworkMode": "rede-sem-detalhes"},
        "NetworkSettings": {},
    }
    spec = spec_from_inspect(inspect)
    assert spec.network_mode == "rede-sem-detalhes"
    assert spec.networks == []


def test_spec_from_inspect_host_network_clears_hostname():
    inspect = {
        "Id": "abc",
        "Config": {"Image": "alpine", "Hostname": "meu-host"},
        "HostConfig": {"NetworkMode": "host"},
    }
    spec = spec_from_inspect(inspect)
    assert spec.network_mode == "host"
    assert spec.hostname == ""
