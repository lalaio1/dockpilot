import pytest
from pydantic import ValidationError

from docker_admin.models import (
    AppSettings,
    ContainerSpec,
    ExecPayload,
    HealthcheckConfig,
    HostTerminalPayload,
    ImageRunPayload,
    NetworkCreatePayload,
    PortMapping,
    TerminalConfig,
    VolumeMount,
)


def test_container_spec_normalizes_defaults():
    spec = ContainerSpec(image="  debian:bookworm-slim  ", name=" app ")
    assert spec.image == "debian:bookworm-slim"
    assert spec.name == "app"
    assert spec.interactive is True and spec.tty is True
    assert spec.network_mode == ""


def test_container_spec_rejects_invalid_image_and_name():
    with pytest.raises(ValidationError):
        ContainerSpec(image="")
    with pytest.raises(ValidationError):
        ContainerSpec(image="--rm")
    with pytest.raises(ValidationError):
        ContainerSpec(image="debian ok")
    with pytest.raises(ValidationError):
        ContainerSpec(image="debian", name="-bad")
    with pytest.raises(ValidationError):
        ContainerSpec(image="debian", name="nome com espaço")


def test_port_mapping_validation():
    port = PortMapping(host_ip="127.0.0.1", host_port="8080", container_port="80")
    assert port.host_port == "8080"
    with pytest.raises(ValidationError):
        PortMapping(container_port="70000")
    with pytest.raises(ValidationError):
        PortMapping(host_ip="127.0.0.1", container_port="80")
    with pytest.raises(ValidationError):
        PortMapping(host_ip="999.1.1.1", host_port="80", container_port="80")


def test_volume_mount_validation():
    tmpfs = VolumeMount(type="tmpfs", source="/ignored", target="/tmp", read_only=True)
    assert tmpfs.source == "" and tmpfs.read_only is False
    with pytest.raises(ValidationError):
        VolumeMount(type="bind", target="/data")
    with pytest.raises(ValidationError):
        VolumeMount(type="volume", source="bad name", target="/data")
    with pytest.raises(ValidationError):
        VolumeMount(type="volume", target="relative")


def test_container_spec_cross_checks():
    with pytest.raises(ValidationError):
        ContainerSpec(image="debian", auto_remove=True, restart_policy="always")
    with pytest.raises(ValidationError):
        ContainerSpec(image="debian", entrypoint=["/bin/sh"], clear_entrypoint=True)
    with pytest.raises(ValidationError):
        ContainerSpec(
            image="debian",
            network_mode="host",
            networks=[{"name": "minha-rede"}],
        )
    with pytest.raises(ValidationError):
        ContainerSpec(image="debian", network_mode="container:bad name")
    with pytest.raises(ValidationError):
        ContainerSpec(image="debian", memory_mb=512, memory_swap_mb=256)
    ok = ContainerSpec(image="debian", memory_mb=512, memory_swap_mb=-1)
    assert ok.memory_swap_mb == -1


def test_terminal_config_cleans_init_commands():
    terminal = TerminalConfig(
        shell="/bin/bash",
        init_commands="  apt update  \n\n# comentário\n echo ok \necho ok\n",
    )
    assert terminal.init_commands == ["apt update", "echo ok", "echo ok"]
    with pytest.raises(ValidationError):
        TerminalConfig(shell="bash")
    with pytest.raises(ValidationError):
        TerminalConfig(init_commands=["echo ok"], env={"1BAD": "x"})


def test_network_payload_validates_gateway_as_ip_in_subnet():
    network = NetworkCreatePayload(
        name="app-net", subnet="172.28.0.0/16", gateway="172.28.0.1"
    )
    assert network.subnet == "172.28.0.0/16"
    assert network.gateway == "172.28.0.1"

    with pytest.raises(ValidationError):
        NetworkCreatePayload(name="app-net", subnet="172.28.0.0/16", gateway="172.28.0.1/24")
    with pytest.raises(ValidationError):
        NetworkCreatePayload(name="app-net", subnet="172.28.0.0/16", gateway="10.0.0.1")
    with pytest.raises(ValidationError):
        NetworkCreatePayload(name="app-net", subnet="172.28.0.0/16", gateway="172.28.0.0")
    with pytest.raises(ValidationError):
        NetworkCreatePayload(name="app-net", subnet="172.28.0.0/16", gateway="172.28.255.255")
    with pytest.raises(ValidationError):
        NetworkCreatePayload(name="app-net", subnet="172.28.0.0/16", gateway="fd00::1")
    with pytest.raises(ValidationError):
        NetworkCreatePayload(name="app-net", gateway="172.28.0.1")
    with pytest.raises(ValidationError):
        NetworkCreatePayload(name="app-net", subnet="172.28.0.0/16", gateway="not-an-ip")


def test_command_payloads_reject_none_and_whitespace():
    for payload_cls in (ExecPayload, ImageRunPayload):
        with pytest.raises(ValidationError):
            payload_cls(command=None)
        with pytest.raises(ValidationError):
            payload_cls(command="   ")
        kwargs = {"command": "  echo ok  "}
        if payload_cls is ImageRunPayload:
            kwargs["image"] = "alpine:latest"
        assert payload_cls(**kwargs).command == "echo ok"


def test_host_terminal_payload_validates_shell():
    assert HostTerminalPayload().shell == ""
    assert HostTerminalPayload(shell="  /bin/bash  ").shell == "/bin/bash"
    for invalid in ("bash", "/bin/bash -i", "/bin/bash\t-i", "/bin/sh\nrm -rf /", "relative/sh"):
        with pytest.raises(ValidationError):
            HostTerminalPayload(shell=invalid)


def test_healthcheck_and_settings_bounds():
    with pytest.raises(ValidationError):
        HealthcheckConfig(enabled=True, command="")
    with pytest.raises(ValidationError):
        HealthcheckConfig(enabled=True, command="true", interval="30 segundos")
    assert AppSettings().terminal_font_size == 14
    with pytest.raises(ValidationError):
        AppSettings(terminal_font_size=99)
    with pytest.raises(ValidationError):
        AppSettings(refresh_interval=-1)
