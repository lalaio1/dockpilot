from __future__ import annotations

import pytest
from pydantic import ValidationError

from docker_admin import models
from docker_admin.models import (
    ActionResult,
    AppSettings,
    BulkContainerActionPayload,
    CleanupPayload,
    CommandResult,
    ContainerConfigPayload,
    ContainerCreatePayload,
    ContainerSpec,
    DeleteResult,
    ExecPayload,
    HealthcheckConfig,
    HostTerminalPayload,
    ImageBuildPayload,
    ImagePullPayload,
    ImageRemovePayload,
    ImageRunPayload,
    ImageTagPayload,
    NetworkAttachment,
    NetworkCreatePayload,
    PortMapping,
    RestorePayload,
    TerminalConfig,
    TerminalPayload,
    Ulimit,
    VolumeCreatePayload,
    VolumeMount,
    clean_str_list,
    validate_platform,
)


def _invalid(model, **kwargs):
    with pytest.raises(ValidationError):
        model(**kwargs)


def test_env_validation_limits_and_controls():
    spec = ContainerSpec(
        image="alpine",
        env={"A": "1", "B_2-x.y": "x=y", "EMPTY": None, "MAX": "x" * models.MAX_ENV_VALUE},
    )
    assert spec.env["EMPTY"] == ""
    assert len(spec.env["MAX"]) == models.MAX_ENV_VALUE

    for bad_env in (
        [],
        {"1BAD": "x"},
        {"A B": "x"},
        {"A=B": "x"},
        {"A\x00": "x"},
        {"A" * (models.MAX_ENV_KEY + 1): "x"},
        {"A": "x\x00y"},
        {"A": "x\ny"},
        {"A": "x\ry"},
        {"A": "x" * (models.MAX_ENV_VALUE + 1)},
        {"A": {"nested": "1"}},
        {"A": ["x"]},
        {f"K{i}": "v" for i in range(models.MAX_ENV_ITEMS + 1)},
    ):
        _invalid(ContainerSpec, image="alpine", env=bad_env)


def test_labels_validation_limits_and_controls():
    spec = ContainerSpec(image="alpine", labels={"app": "web", "v": "x" * models.MAX_LABEL_VALUE})
    assert spec.labels["app"] == "web"
    for bad in (
        [],
        {"": "x"},
        {"=": "x"},
        {"A=B": "x"},
        {"K" * (models.MAX_LABEL_KEY + 1): "x"},
        {"k": "x" * (models.MAX_LABEL_VALUE + 1)},
        {"k": "x\ny"},
        {"k": "x\ty"},
        {"k": "x\x00y"},
        {"k": {"nested": "1"}},
        {f"k{i}": "v" for i in range(models.MAX_LABEL_ITEMS + 1)},
    ):
        _invalid(ContainerSpec, image="alpine", labels=bad)


def test_command_and_entrypoint_token_limits():
    spec = ContainerSpec(image="alpine", command=["sh", "-c", "echo ok"], entrypoint=["/bin/sh"])
    assert spec.command == ["sh", "-c", "echo ok"]

    for field in ("command", "entrypoint"):
        for bad in (
            "echo ok",
            ["a\x00b"],
            ["a\nb"],
            ["a\tb"],
            ["x" * (models.MAX_COMMAND_ARG + 1)],
            ["x"] * (models.MAX_COMMAND_ARGS + 1),
            {"a": "b"},
        ):
            _invalid(ContainerSpec, image="alpine", **{field: bad})


def test_extra_args_only_allows_add_host():
    spec = ContainerSpec(image="alpine", extra_args=["--add-host", "api.local:10.0.0.5"])
    assert spec.extra_args == ["--add-host", "api.local:10.0.0.5"]

    spec = ContainerSpec(image="alpine", extra_args=["--add-host=api.local:10.0.0.5"])
    assert spec.extra_args == ["--add-host", "api.local:10.0.0.5"]

    spec = ContainerSpec(image="alpine", extra_args="--add-host a:1.2.3.4 --add-host=b:5.6.7.8")
    assert spec.extra_args == [
        "--add-host",
        "a:1.2.3.4",
        "--add-host",
        "b:5.6.7.8",
    ]
    assert ContainerSpec(image="alpine", extra_args=None).extra_args == []

    for bad in (
        ["--privileged"],
        ["-v", "/:/host"],
        ["--cap-add=ALL"],
        ["--add-host"],
        ["--add-host="],
        ["--add-host", "semip"],
        ["--add-host", "com espaco:1.2.3.4"],
        ["--add-host", "a:1.2.3.4", "--privileged"],
        ["--add-host", "a:1.2.3.4", "--add-host"],
        ["--add-host", "a\x00:1.2.3.4"],
        ["--add-host", "a:1.2.3.4\n"],
        ["x" * 513],
        ["a"] * (models.MAX_EXTRA_ARGS + 1),
        "--add-host 'aspas-sem-fechar",
        123,
    ):
        _invalid(ContainerSpec, image="alpine", extra_args=bad)


def test_platform_validation():
    assert validate_platform("") == ""
    assert validate_platform("linux/amd64") == "linux/amd64"
    assert validate_platform("linux/arm/v7") == "linux/arm/v7"
    assert validate_platform("  linux/amd64\n") == "linux/amd64"
    for good in ("windows/amd64", "linux/386"):
        assert validate_platform(good) == good
    for bad in (
        "linux",
        "linux/",
        "/amd64",
        "linux/amd64/v1/extra",
        "linux/amd 64",
        "linux/am\nd64",
        "linux/amd64\x00",
        "--platform",
        "a" * 129,
    ):
        with pytest.raises(ValueError):
            validate_platform(bad)
        _invalid(ContainerSpec, image="alpine", platform=bad)
        _invalid(ImagePullPayload, reference="alpine", platform=bad)
        _invalid(
            ImageBuildPayload, tag="app:1", context="/tmp", platform=bad
        )


def test_volume_mount_bind_volume_and_tmpfs_rules():
    ok = VolumeMount(type="bind", source="/srv/data", target="/data", read_only=True)
    assert ok.source == "/srv/data" and ok.read_only is True
    vol = VolumeMount(type="volume", source="my_volume.v1", target="/data")
    assert vol.source == "my_volume.v1"
    assert VolumeMount(type="volume", source="x" * 128, target="/data").source == "x" * 128

    trimmed = VolumeMount(type="bind", source=" /srv/data ", target=" /data ")
    assert trimmed.source == "/srv/data" and trimmed.target == "/data"
    for kwargs in (
        {"type": "bind", "source": "relative/path", "target": "/data"},
        {"type": "bind", "source": "/host:/container", "target": "/data"},
        {"type": "bind", "source": "/ho\nst", "target": "/data"},
        {"type": "bind", "source": "/host\x00", "target": "/data"},
        {"type": "bind", "target": "/data"},
        {"type": "bind", "source": "", "target": "/data"},
        {"type": "volume", "target": "relative"},
        {"type": "volume", "source": "bad name", "target": "/data"},
        {"type": "volume", "source": "-flag", "target": "/data"},
        {"type": "volume", "source": "x" * 129, "target": "/data"},
        {"type": "volume", "target": "/data:ro"},
        {"type": "volume", "target": "/data\x00"},
        {"type": "volume", "target": "/" + "x" * (models.MAX_PATH + 1)},
        {"type": "invalid", "target": "/data"},
    ):
        _invalid(VolumeMount, **kwargs)


def test_terminal_config_and_settings_controls():
    terminal = TerminalConfig(shell="/bin/sh", working_dir="/app", init_commands=["echo a\n", " # c\n echo b"])
    assert terminal.init_commands == ["echo a", "echo b"]

    for bad in ("bash", "relative/sh", "/bin/ba\nsh", "/bin/bash\x00", "/" + "x" * 5000):
        _invalid(TerminalConfig, shell=bad)
    assert TerminalConfig(shell=" /bin/bash\n").shell == "/bin/bash"
    for bad_wd in ("app", "/ap\np", "/app\x00"):
        _invalid(TerminalConfig, working_dir=bad_wd)
    _invalid(TerminalConfig, init_commands=["echo \x00 oi"])
    _invalid(TerminalConfig, init_commands=["x" * 20001])
    _invalid(TerminalConfig, init_commands=["echo ok"] * 257)

    assert AppSettings(default_shell="/bin/zsh").default_shell == "/bin/zsh"
    assert AppSettings(default_shell=" /bin/sh\n").default_shell == "/bin/sh"
    for bad in ("bash", "relative", "/bin/ba\nsh", "/bin/bash\x00", "/" + "x" * 5000):
        _invalid(AppSettings, default_shell=bad)
    _invalid(AppSettings, default_terminal_commands=["echo \x00"])

    for bad in ("bash", "/bin/bash -i", "/bin/ba\nsh", "/bin/bash\x00", "/bin/bash\t-i"):
        _invalid(HostTerminalPayload, shell=bad)
    assert HostTerminalPayload(shell="  /bin/sh  ").shell == "/bin/sh"
    assert HostTerminalPayload(shell="/bin/bash\n").shell == "/bin/bash"


def test_image_and_exec_timeouts_are_bounded_to_300():
    assert ImageRunPayload(image="alpine", command="echo ok", timeout=300).timeout == 300
    assert ExecPayload(command="echo ok", timeout=300).timeout == 300
    for value in (0, -1, 301, 100000):
        _invalid(ImageRunPayload, image="alpine", command="echo ok", timeout=value)
        _invalid(ExecPayload, command="echo ok", timeout=value)

    _invalid(ImageRunPayload, image="-flag", command="echo ok")
    _invalid(ImageRunPayload, image="alpine ok", command="echo ok")
    _invalid(ImageRunPayload, image="alpine", command="echo \x00")
    _invalid(ExecPayload, command="echo \x00")
    _invalid(ImagePullPayload, reference="-flag")
    _invalid(ImageTagPayload, source="alpine", target="-flag")


def test_build_payload_limits_and_controls():
    payload = ImageBuildPayload(
        tag="app:1",
        context="/tmp/ctx",
        dockerfile="Dockerfile",
        build_args={"A": "1", "B": "x" * 100},
        no_cache=True,
        platform="linux/amd64",
    )
    assert payload.build_args["A"] == "1"
    assert ImageBuildPayload(tag="app:1", context="/tmp").build_args == {}

    _invalid(ImageBuildPayload, tag="app:1", context="")
    _invalid(ImageBuildPayload, tag="app:1", context="   ")
    _invalid(ImageBuildPayload, tag="app:1", context="/tmp\x00")
    _invalid(ImageBuildPayload, tag="app:1", context="/tmp", dockerfile="Docker\nfile")
    _invalid(ImageBuildPayload, tag="app:1", context="/tmp", dockerfile="Dockerfile\x00")
    _invalid(ImageBuildPayload, tag="-bad", context="/tmp")
    for bad_args in (
        [],
        {"": "x"},
        {"=": "x"},
        {"A=B": "x"},
        {"A\nB": "x"},
        {"A": "x\ny"},
        {"A": "x\ry"},
        {"A": "x\x00"},
        {"A": "x" * (models.MAX_ENV_VALUE + 1)},
        {f"K{i}": "v" for i in range(129)},
    ):
        _invalid(ImageBuildPayload, tag="app:1", context="/tmp", build_args=bad_args)


def test_network_and_volume_payloads_reject_flags_and_invalid_values():
    net = NetworkCreatePayload(
        name="app-net",
        driver="overlay",
        subnet="172.28.0.0/16",
        gateway="172.28.0.1",
        internal=True,
        attachable=True,
        labels={"env": "lab"},
    )
    assert net.name == "app-net" and net.labels == {"env": "lab"}

    for kwargs in (
        {"name": "-net"},
        {"name": "nome com espaco"},
        {"name": ""},
        {"name": "ok", "driver": "host"},
        {"name": "ok", "driver": "custom"},
        {"name": "ok", "subnet": "nao-e-cidr"},
        {"name": "ok", "gateway": "nao-e-ip", "subnet": "172.28.0.0/16"},
        {"name": "ok", "gateway": "10.0.0.1", "subnet": "172.28.0.0/16"},
        {"name": "ok", "gateway": "172.28.0.1"},
        {"name": "ok", "subnet": "172.28.0.0/16", "labels": {"": "x"}},
    ):
        _invalid(NetworkCreatePayload, **kwargs)

    assert VolumeCreatePayload().driver == "local"
    assert VolumeCreatePayload(driver="").driver == "local"
    vol = VolumeCreatePayload(name="a" * 128, labels={"app": "db"})
    assert vol.name == "a" * 128 and vol.labels == {"app": "db"}
    assert VolumeCreatePayload().name == ""
    for kwargs in (
        {"name": "-flag"},
        {"name": "nome com espaco"},
        {"name": "x" * 129},
        {"name": "../fora"},
        {"name": "/abs"},
        {"driver": "nfs"},
        {"driver": "local-pool"},
        {"labels": {"a=b": "x"}},
        {"labels": {"a": "x\ny"}},
    ):
        _invalid(VolumeCreatePayload, **kwargs)


def test_misc_models_validation():
    assert Ulimit(name="nofile", soft=1024, hard=2048).name == "nofile"
    _invalid(Ulimit, name="bad-name", soft=1, hard=1)
    _invalid(Ulimit, name="nofile", soft=-2, hard=1)
    _invalid(Ulimit, name="nofile", soft=1, hard=2**31)

    assert HealthcheckConfig(enabled=True, command="true", interval="1m30s").enabled is True
    _invalid(HealthcheckConfig, enabled=True, command="")
    _invalid(HealthcheckConfig, enabled=True, command="true", interval="30")
    _invalid(HealthcheckConfig, enabled=True, command="true", retries=0)
    _invalid(HealthcheckConfig, enabled=True, command="true", retries=1001)

    assert NetworkAttachment(name="net1", ipv4_address="172.28.0.5", aliases="a,b").aliases == ["a", "b"]
    _invalid(NetworkAttachment, name="-net")
    _invalid(NetworkAttachment, name="net1", ipv4_address="not-ip")
    _invalid(NetworkAttachment, name="net1", aliases=["bad alias"])
    _invalid(NetworkAttachment, name="net1", aliases=["a", "a\nb"])

    assert PortMapping(host_ip="127.0.0.1", host_port="8080", container_port="80").protocol == "tcp"
    for kwargs in (
        {"container_port": "0"},
        {"container_port": "65536"},
        {"container_port": "abc"},
        {"container_port": "80", "host_port": "70000"},
        {"container_port": "80", "host_ip": "::1", "host_port": "8080"},
        {"container_port": "80", "protocol": "icmp"},
    ):
        _invalid(PortMapping, **kwargs)

    assert clean_str_list([" a ", "a", "", "b"]) == ["a", "b"]
    assert clean_str_list(None) == []
    assert clean_str_list("texto") == ["texto"]
    assert clean_str_list(("a", "b", "a")) == ["a", "b"]
    with pytest.raises(ValueError):
        clean_str_list(["a"] * (models.MAX_LIST_ITEMS + 1))
    with pytest.raises(ValueError):
        clean_str_list(["a", "b"], max_items=1)
    with pytest.raises(ValueError):
        clean_str_list(["bad\nvalue"])
    with pytest.raises(ValueError):
        clean_str_list(["x" * (models.MAX_LIST_TEXT + 1)])
    with pytest.raises(ValueError):
        clean_str_list([{"a": "b"}])
    with pytest.raises(ValueError):
        clean_str_list(123)
    with pytest.raises(ValueError):
        clean_str_list({"a": "b"})


@pytest.mark.parametrize(
    ("model", "payload"),
    [
        (TerminalConfig, {}),
        (AppSettings, {}),
        (PortMapping, {"container_port": "80"}),
        (VolumeMount, {"target": "/data"}),
        (NetworkAttachment, {"name": "net1"}),
        (Ulimit, {"name": "nofile", "soft": 1, "hard": 1}),
        (HealthcheckConfig, {}),
        (ContainerSpec, {"image": "alpine"}),
        (ContainerCreatePayload, {"spec": {"image": "alpine"}}),
        (ContainerConfigPayload, {"spec": {"image": "alpine"}}),
        (TerminalPayload, {"terminal": {}}),
        (HostTerminalPayload, {}),
        (ExecPayload, {"command": "echo ok"}),
        (ImageRunPayload, {"image": "alpine", "command": "echo ok"}),
        (ImagePullPayload, {"reference": "alpine"}),
        (ImageRemovePayload, {}),
        (ImageTagPayload, {"source": "alpine", "target": "app:1"}),
        (ImageBuildPayload, {"tag": "app:1", "context": "/tmp"}),
        (NetworkCreatePayload, {"name": "net1"}),
        (VolumeCreatePayload, {}),
        (BulkContainerActionPayload, {"names": ["app"], "action": "start"}),
        (CleanupPayload, {"targets": ["images"]}),
        (RestorePayload, {}),
        (ActionResult, {}),
        (CommandResult, {"exit_code": 0, "output": ""}),
        (DeleteResult, {}),
    ],
)
def test_strict_models_forbid_unknown_fields(model, payload):
    assert model(**payload) is not None
    with pytest.raises(ValidationError):
        model(**payload, unexpected_field=True)


def test_strict_models_reject_nested_unknown_fields():
    for kwargs in (
        {"image": "alpine", "volumes": [{"target": "/data", "extra": 1}]},
        {
            "image": "alpine",
            "healthcheck": {"enabled": True, "command": "true", "extra": 1},
        },
        {
            "image": "alpine",
            "ulimits": [{"name": "nofile", "soft": 1, "hard": 1, "extra": 1}],
        },
        {"image": "alpine", "ports": [{"container_port": "80", "extra": 1}]},
        {"image": "alpine", "networks": [{"name": "net1", "extra": 1}]},
    ):
        _invalid(ContainerSpec, **kwargs)
    _invalid(ContainerCreatePayload, spec={"image": "alpine", "extra": 1})
    _invalid(ContainerCreatePayload, spec={"image": "alpine"}, terminal={"extra": 1})
    _invalid(RestorePayload, settings={"terminal_font_size": 16, "extra": 1})

    # Perfis no backup são dicionários livres e preservam chaves extras.
    restored = RestorePayload(
        profiles={"app": {"spec": {"image": "alpine"}, "extra": True}}
    )
    assert restored.profiles["app"]["extra"] is True


def test_volume_mount_tmpfs_options_validation_and_normalization():
    mount = VolumeMount(
        type="tmpfs",
        source="/ignored",
        target="/tmp",
        tmpfs_options=" size=64m, ro , nosuid ,, nodev ",
    )
    assert mount.source == ""
    assert mount.read_only is True
    assert mount.tmpfs_options == "size=64m,nosuid,nodev"

    rw = VolumeMount(type="tmpfs", target="/tmp", tmpfs_options="ro,rw", read_only=True)
    assert rw.read_only is False and rw.tmpfs_options == ""

    ro = VolumeMount(type="tmpfs", target="/tmp", tmpfs_options="rw,ro")
    assert ro.read_only is True and ro.tmpfs_options == ""

    assert (
        VolumeMount(
            type="tmpfs",
            target="/tmp",
            tmpfs_options="size=64m,mode=1777,uid=1000,gid=1000,noexec",
        ).tmpfs_options
        == "size=64m,mode=1777,uid=1000,gid=1000,noexec"
    )
    assert (
        VolumeMount(
            type="tmpfs", target="/tmp", tmpfs_options=",".join(["x"] * 64)
        ).tmpfs_options
        == ",".join(["x"] * 64)
    )

    for bad in (
        "-o",
        "--foo",
        "bad token",
        "a=b=c",
        "size=",
        "=64m",
        "a\nb",
        "a\x00",
        "a" * 129,
        ",".join(["x"] * 65),
        "a" * 1025,
    ):
        _invalid(VolumeMount, type="tmpfs", target="/tmp", tmpfs_options=bad)

    for typ, extra in (
        ("bind", {"source": "/srv/data"}),
        ("volume", {"source": "dados"}),
    ):
        _invalid(
            VolumeMount,
            type=typ,
            target="/data",
            tmpfs_options="size=64m",
            **extra,
        )


def test_volume_mount_accepts_windows_drive_bind_sources():
    for source in ("C:\\data", "C:/data", "D:\\Program Files\\dados"):
        mount = VolumeMount(type="bind", source=source, target="/data")
        assert mount.source == source

    for bad in (
        "C:data",
        "C:\\data:stream",
        "C:\\data:..\\etc",
        "C:\\data\\..\\etc",
        "C:\\a\nb",
        "C:\\a\x00b",
        "\\\\server\\share",
    ):
        _invalid(VolumeMount, type="bind", source=bad, target="/data")
    _invalid(VolumeMount, type="bind", source="C:\\data", target="C:\\data")


def test_port_mapping_accepts_bracketed_ipv6_and_rejects_bare():
    assert (
        PortMapping(host_ip="[::1]", host_port="8080", container_port="80").host_ip
        == "[::1]"
    )
    assert (
        PortMapping(host_ip="[FD00::0001]", host_port="8080", container_port="80").host_ip
        == "[fd00::1]"
    )
    for host_ip in ("::1", "fd00::1", "[127.0.0.1]", "[fe80::1%eth0]", "[::1"):
        _invalid(
            PortMapping,
            host_ip=host_ip,
            host_port="8080",
            container_port="80",
        )


def test_ulimit_soft_hard_relationships():
    assert Ulimit(name="nofile", soft=-1, hard=-1).soft == -1
    assert Ulimit(name="nofile", soft=0, hard=-1).hard == -1
    assert Ulimit(name="nofile", soft=1024, hard=-1).hard == -1
    assert Ulimit(name="nofile", soft=7, hard=7).hard == 7
    assert Ulimit(name="nofile", soft=0, hard=1).hard == 1

    _invalid(Ulimit, name="nofile", soft=-1, hard=1024)
    _invalid(Ulimit, name="nofile", soft=1025, hard=1024)
