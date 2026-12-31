import pytest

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


def test_build_create_args_tmpfs_options_and_cpu_precision():
    spec = ContainerSpec(
        image="alpine",
        cpus=1 / 3,
        volumes=[
            {
                "type": "tmpfs",
                "target": "/tmp",
                "read_only": True,
                "tmpfs_options": "size=64m,nosuid",
            },
            {"type": "tmpfs", "target": "/run", "tmpfs_options": "mode=1777"},
            {"type": "tmpfs", "target": "/cache", "read_only": True},
            {"type": "tmpfs", "target": "/scratch"},
        ],
    )
    args = build_create_args(spec)
    tmpfs_values = [args[i + 1] for i in range(len(args) - 1) if args[i] == "--tmpfs"]
    assert tmpfs_values == [
        "/tmp:ro,size=64m,nosuid",
        "/run:mode=1777",
        "/cache:ro",
        "/scratch",
    ]
    assert args[args.index("--cpus") + 1] == "0.333333333333333"


@pytest.mark.parametrize("mode", ["", "default", "bridge"])
def test_spec_from_inspect_default_and_bridge_keep_custom_networks(mode):
    inspect = {
        "Id": "abcdef1234567890",
        "Config": {"Image": "alpine", "Cmd": ["sh"]},
        "HostConfig": {"NetworkMode": mode},
        "NetworkSettings": {
            "Networks": {
                "bridge": {"Aliases": ["ignored"]},
                "host": {"Aliases": ["ignored"]},
                "none": {},
                "container:abc": {},
                "minha-rede": {
                    "IPAMConfig": {"IPv4Address": "172.30.0.9"},
                    "Aliases": ["app", "abcdef1234567890", "abcdef123456", "web", "web"],
                },
            }
        },
    }
    spec = spec_from_inspect(inspect)
    assert spec.network_mode == ""
    assert [network.name for network in spec.networks] == ["minha-rede"]
    assert spec.networks[0].ipv4_address == "172.30.0.9"
    assert spec.networks[0].aliases == ["app", "web"]


@pytest.mark.parametrize(
    ("mode", "expected"),
    [("host", "host"), ("none", "none"), ("container:abc", "container:abc")],
)
def test_spec_from_inspect_special_modes_do_not_attach_networks(mode, expected):
    inspect = {
        "Id": "abcdef1234567890",
        "Config": {"Image": "alpine"},
        "HostConfig": {"NetworkMode": mode},
        "NetworkSettings": {
            "Networks": {
                "minha-rede": {
                    "IPAMConfig": {"IPv4Address": "172.30.0.9"},
                    "Aliases": ["app"],
                }
            }
        },
    }
    spec = spec_from_inspect(inspect)
    assert spec.network_mode == expected
    assert spec.networks == []


def test_spec_from_inspect_preserves_tmpfs_readonly_and_options():
    inspect = {
        "Id": "abcdef1234567890",
        "Config": {"Image": "alpine"},
        "HostConfig": {
            "NetworkMode": "",
            "Tmpfs": {"/cache": "size=32m", "/run": "mode=1777", "/empty": ""},
        },
        "Mounts": [
            {"Type": "tmpfs", "Destination": "/cache", "RW": False},
            {"Type": "tmpfs", "Destination": "/data", "RW": True},
        ],
    }
    spec = spec_from_inspect(inspect)
    by_target = {volume.target: volume for volume in spec.volumes}
    assert set(by_target) == {"/cache", "/data", "/run", "/empty"}
    assert by_target["/cache"].source == ""
    assert by_target["/cache"].read_only is True
    assert by_target["/cache"].tmpfs_options == "size=32m"
    assert by_target["/data"].read_only is False
    assert by_target["/data"].tmpfs_options == ""
    assert by_target["/run"].read_only is False
    assert by_target["/run"].tmpfs_options == "mode=1777"
    assert by_target["/empty"].tmpfs_options == ""

    args = build_create_args(spec)
    tmpfs_values = [args[i + 1] for i in range(len(args) - 1) if args[i] == "--tmpfs"]
    assert "/cache:ro,size=32m" in tmpfs_values
    assert "/run:mode=1777" in tmpfs_values
    assert "/data" in tmpfs_values
    assert "/empty" in tmpfs_values


def test_spec_from_inspect_normalizes_device_permissions():
    inspect = {
        "Id": "abcdef1234567890",
        "Config": {"Image": "alpine"},
        "HostConfig": {
            "NetworkMode": "",
            "Devices": [
                {
                    "PathOnHost": "/dev/sda",
                    "PathInContainer": "/dev/sda",
                    "CgroupPermissions": "rwm",
                },
                {
                    "PathOnHost": "/dev/sdb",
                    "PathInContainer": "",
                    "CgroupPermissions": "r",
                },
                {
                    "PathOnHost": "/dev/sdc",
                    "PathInContainer": "/dev/x",
                    "CgroupPermissions": "rw",
                },
                {
                    "PathOnHost": "/dev/sdd",
                    "PathInContainer": "/dev/y",
                    "CgroupPermissions": "",
                },
                {
                    "PathOnHost": "/dev/sde",
                    "PathInContainer": "/dev/sde",
                    "CgroupPermissions": "",
                },
            ],
        },
    }
    spec = spec_from_inspect(inspect)
    assert spec.devices == [
        "/dev/sda:/dev/sda:rwm",
        "/dev/sdb:/dev/sdb:r",
        "/dev/sdc:/dev/x:rw",
        "/dev/sdd:/dev/y",
        "/dev/sde",
    ]
    args = build_create_args(spec)
    device_values = [args[i + 1] for i in range(len(args) - 1) if args[i] == "--device"]
    assert device_values == spec.devices


def test_spec_from_inspect_preserves_windows_bind_and_other_mounts():
    inspect = {
        "Id": "abcdef1234567890",
        "Config": {"Image": "alpine"},
        "HostConfig": {"NetworkMode": ""},
        "Mounts": [
            {"Type": "bind", "Source": "C:\\data", "Destination": "/data", "RW": True},
            {"Type": "bind", "Source": "C:/dados", "Destination": "/dados", "RW": False},
            {"Type": "volume", "Name": "dados", "Destination": "/d", "RW": True},
        ],
    }
    spec = spec_from_inspect(inspect)
    assert [(v.type, v.source, v.target) for v in spec.volumes] == [
        ("bind", "C:\\data", "/data"),
        ("bind", "C:/dados", "/dados"),
        ("volume", "dados", "/d"),
    ]
    args = build_create_args(spec)
    assert "-v" in args
    pairs = [(args[i], args[i + 1]) for i in range(len(args) - 1) if args[i] == "-v"]
    assert ("-v", "C:\\data:/data") in pairs
    assert ("-v", "C:/dados:/dados:ro") in pairs
    assert ("-v", "dados:/d") in pairs


def test_spec_from_inspect_discards_only_invalid_mount():
    inspect = {
        "Id": "abcdef1234567890",
        "Config": {"Image": "alpine"},
        "HostConfig": {"NetworkMode": ""},
        "Mounts": [
            {"Type": "bind", "Source": "relative/path", "Destination": "/ruim", "RW": True},
            {"Type": "bind", "Source": "/host", "Destination": "/bom", "RW": True},
        ],
    }
    spec = spec_from_inspect(inspect)
    assert [(v.type, v.source, v.target) for v in spec.volumes] == [
        ("bind", "/host", "/bom"),
    ]


@pytest.mark.parametrize(
    ("host_ip", "expected"),
    [
        ("::", "[::]"),
        ("::1", "[::1]"),
        ("fd00::0001", "[fd00::1]"),
    ],
)
def test_spec_from_inspect_preserves_ipv6_port_bindings(host_ip, expected):
    inspect = {
        "Id": "abcdef1234567890",
        "Config": {"Image": "alpine"},
        "HostConfig": {
            "PortBindings": {
                "80/tcp": [{"HostIp": host_ip, "HostPort": "8080"}],
            }
        },
    }
    spec = spec_from_inspect(inspect)
    assert len(spec.ports) == 1
    assert spec.ports[0].host_ip == expected
    args = build_create_args(spec)
    assert f"-p {expected}:8080:80/tcp" in " ".join(args)


def test_spec_from_inspect_mixed_ports_discards_only_invalid_binding():
    inspect = {
        "Id": "abcdef1234567890",
        "Config": {"Image": "alpine"},
        "HostConfig": {
            "PortBindings": {
                "80/tcp": [
                    {"HostIp": "127.0.0.1", "HostPort": "8080"},
                    {"HostIp": "::1", "HostPort": "8443"},
                    {"HostIp": "nao-e-ip", "HostPort": "9000"},
                    {"HostIp": "127.0.0.1", "HostPort": "99999"},
                ],
            }
        },
    }
    spec = spec_from_inspect(inspect)
    assert [(p.host_ip, p.host_port) for p in spec.ports] == [
        ("127.0.0.1", "8080"),
        ("[::1]", "8443"),
    ]


def test_spec_from_inspect_fallback_preserves_ipv6_and_scalar_fields():
    inspect = {
        "Id": "abcdef1234567890",
        "Config": {"Image": "alpine"},
        "HostConfig": {
            "PortBindings": {
                "80/tcp": [{"HostIp": "::1", "HostPort": "8080"}],
            },
            "Memory": 512 * 1024 * 1024,
            "MemorySwap": 2 * 1024 * 1024 * 1024,
            "CpuShares": 512,
            "OomScoreAdj": 5000,
            "OomKillDisable": True,
            "IpcMode": "host",
            "PidMode": "host",
            "Runtime": "runsc",
            "CgroupParent": "docker.slice",
            "DnsSearch": ["example.com"],
            "DnsOptions": ["ndots:2"],
            "RestartPolicy": {"Name": "on-failure", "MaximumRetryCount": 3},
        },
    }
    spec = spec_from_inspect(inspect)
    assert spec.ports[0].host_ip == "[::1]"
    assert spec.memory_mb == 512
    assert spec.memory_swap_mb == 2048
    assert spec.cpu_shares == 512
    assert spec.oom_score_adj is None
    assert spec.oom_kill_disable is True
    assert spec.ipc_mode == "host"
    assert spec.pid_mode == "host"
    assert spec.runtime == "runsc"
    assert spec.cgroup_parent == "docker.slice"
    assert spec.dns_search == ["example.com"]
    assert spec.dns_opts == ["ndots:2"]
    assert spec.restart_policy == "on-failure"
    assert spec.restart_max_retries == 3


def test_spec_from_inspect_gpu_all():
    inspect = {
        "Id": "abcdef1234567890",
        "Config": {"Image": "alpine"},
        "HostConfig": {
            "DeviceRequests": [
                {
                    "Driver": "",
                    "Count": -1,
                    "DeviceIDs": None,
                    "Capabilities": [["gpu"]],
                    "Options": {},
                }
            ]
        },
    }
    spec = spec_from_inspect(inspect)
    assert spec.gpus == "all"
    args = build_create_args(spec)
    assert args[args.index("--gpus") + 1] == "all"


def test_spec_from_inspect_gpu_device_ids_quotes_multiple():
    inspect = {
        "Id": "abcdef1234567890",
        "Config": {"Image": "alpine"},
        "HostConfig": {
            "DeviceRequests": [
                {"Count": 0, "DeviceIDs": ["0", "1"], "Capabilities": [["gpu"]]}
            ]
        },
    }
    spec = spec_from_inspect(inspect)
    assert spec.gpus == '"device=0,1"'
    args = build_create_args(spec)
    assert args[args.index("--gpus") + 1] == '"device=0,1"'

    inspect["HostConfig"]["DeviceRequests"] = [
        {"Count": 0, "DeviceIDs": ["2"], "Capabilities": [["gpu"]]}
    ]
    spec = spec_from_inspect(inspect)
    assert spec.gpus == "device=2"


def test_spec_from_inspect_gpu_driver_count_and_capabilities():
    inspect = {
        "Id": "abcdef1234567890",
        "Config": {"Image": "alpine"},
        "HostConfig": {
            "DeviceRequests": [
                {"Driver": "nvidia", "Count": 2, "Capabilities": [["gpu"]]}
            ]
        },
    }
    spec = spec_from_inspect(inspect)
    assert spec.gpus == "driver=nvidia,count=2"

    inspect["HostConfig"]["DeviceRequests"] = [
        {"Count": 0, "Capabilities": [["gpu", "utility"]]}
    ]
    spec = spec_from_inspect(inspect)
    assert spec.gpus == '"capabilities=gpu,utility"'


def test_spec_from_inspect_gpu_unsupported_shapes_are_not_invented():
    base = {"Id": "abcdef1234567890", "Config": {"Image": "alpine"}}
    cases = [
        [
            {"Count": -1, "Capabilities": [["gpu"]]},
            {"Count": -1, "Capabilities": [["gpu"]]},
        ],
        [{"Count": -1, "Capabilities": [["gpu"]], "Options": {"virtualization": "1"}}],
        [{"Count": -1, "Capabilities": [["compute"]]}],
        [{"Count": -1, "Capabilities": [["gpu"], ["utility"]]}],
        [{"Count": -1, "Capabilities": [["gpu"]], "Driver": "nvidia,bad"}],
    ]
    for requests in cases:
        spec = spec_from_inspect(
            {**base, "HostConfig": {"DeviceRequests": requests}}
        )
        assert spec.gpus == ""
        assert "--gpus" not in build_create_args(spec)


def test_spec_from_inspect_gpu_preserved_when_other_field_fails():
    inspect = {
        "Id": "abcdef1234567890",
        "Config": {"Image": "alpine"},
        "HostConfig": {
            "DeviceRequests": [{"Count": -1, "Capabilities": [["gpu"]]}],
            "OomScoreAdj": 5000,
        },
    }
    spec = spec_from_inspect(inspect)
    assert spec.oom_score_adj is None
    assert spec.gpus == "all"


def test_spec_from_inspect_cpu_precision_and_builder_format():
    inspect = {
        "Id": "abcdef1234567890",
        "Config": {"Image": "alpine"},
        "HostConfig": {"NetworkMode": "", "NanoCpus": 333_333_333},
    }
    spec = spec_from_inspect(inspect)
    assert spec.cpus == 0.333333333
    args = build_create_args(spec)
    assert args[args.index("--cpus") + 1] == "0.333333333"

    inspect["HostConfig"]["NanoCpus"] = 1_500_000_000
    spec = spec_from_inspect(inspect)
    assert spec.cpus == 1.5
    args = build_create_args(spec)
    assert args[args.index("--cpus") + 1] == "1.5"
