from __future__ import annotations

import asyncio
import base64
import ctypes
import importlib.util
import io
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app as cli
from docker_admin import config, tunnel
from docker_admin import platform_compat as plat
from docker_admin.api import containers as containers_api
from docker_admin.api import terminal_ws
from docker_admin.docker_client import (
    DockerClient,
    DockerError,
    RunResult,
    _BoundedBuffer,
    _kill_process_group,
    _pump_windows_process,
    _translate_error,
)
from docker_admin.main import create_app
from docker_admin.models import AppSettings, TerminalConfig

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RUN_PY = PROJECT_ROOT / "run.py"
RUN_PS1 = PROJECT_ROOT / "run.ps1"
RUN_BAT = PROJECT_ROOT / "run.bat"
RUN_SH = PROJECT_ROOT / "run.sh"

AUTH_ENV_KEYS = (
    "DOCKPILOT_AUTH",
    "DOCKPILOT_AUTH_USER",
    "DOCKPILOT_AUTH_PASSWORD",
    "DOCKPILOT_ALLOWED_HOSTS",
    "DOCKPILOT_HOST",
    "DOCKPILOT_PORT",
    "DOCKPILOT_CLOUDFLARED_BIN",
    "DOCKPILOT_DOCKER_BIN",
)


@pytest.fixture(autouse=True)
def isolated_windows_state(monkeypatch):
    for key in AUTH_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    deadline = time.monotonic() + 3
    while terminal_ws.terminal_sessions.active and time.monotonic() < deadline:
        time.sleep(0.05)
    assert terminal_ws.terminal_sessions.active == 0
    yield
    deadline = time.monotonic() + 3
    while terminal_ws.terminal_sessions.active and time.monotonic() < deadline:
        time.sleep(0.05)
    assert terminal_ws.terminal_sessions.active == 0


class _FakeKernel32:

    def __init__(self) -> None:
        self.pids: dict[int, dict] = {}
        self.handles: dict[int, int] = {}
        self._next_handle = 0x100
        self.open_calls: list[tuple[int, bool, int]] = []
        self.closed: list[int] = []
        self.wait_calls: list[tuple[int, int]] = []
        self.terminated: list[tuple[int, int]] = []
        self.terminate_ok = True
        self.job_handle = 0x5000
        self.create_job_calls = 0
        self.set_job_calls: list[tuple[int, int, int]] = []
        self.job_flags: int | None = None
        self.job_info_class: int | None = None
        self.job_info_size: int | None = None
        self.set_job_ok = True
        self.assign_calls: list[tuple[int, int]] = []
        self.assign_ok = True
        self.fail_open = False
        self.raise_on: set[str] = set()

    def register(
        self,
        pid: int,
        *,
        alive: bool = True,
        start: tuple[int, int] | None = (10, 2),
        image: str | None = "",
        open_fail: bool = False,
        times_fail: bool = False,
        image_fail: bool = False,
    ) -> None:
        self.pids[pid] = {
            "alive": alive,
            "start": start,
            "image": image,
            "open_fail": open_fail,
            "times_fail": times_fail,
            "image_fail": image_fail,
        }

    def _check(self, name: str) -> None:
        if name in self.raise_on:
            raise OSError(f"falha simulada em {name}")

    def _pid(self, handle) -> int:
        return self.handles[int(handle)]

    def OpenProcess(self, access, inherit, pid):
        self._check("OpenProcess")
        self.open_calls.append((int(access), bool(inherit), int(pid)))
        info = self.pids.get(int(pid))
        if self.fail_open or info is None or info.get("open_fail"):
            return 0
        handle = self._next_handle
        self._next_handle += 1
        self.handles[handle] = int(pid)
        return handle

    def CloseHandle(self, handle):
        self._check("CloseHandle")
        self.closed.append(int(handle))
        return 1

    def WaitForSingleObject(self, handle, milliseconds):
        self._check("WaitForSingleObject")
        self.wait_calls.append((int(handle), int(milliseconds)))
        info = self.pids.get(self._pid(handle), {})
        return plat.WAIT_TIMEOUT if info.get("alive") else 0

    def GetProcessTimes(self, handle, creation, exit_time, kernel_time, user_time):
        self._check("GetProcessTimes")
        info = self.pids.get(self._pid(handle), {})
        if info.get("times_fail") or info.get("start") is None:
            return 0
        low, high = info["start"]
        target = ctypes.cast(creation, ctypes.POINTER(plat._FILETIME)).contents
        target.dwLowDateTime = low
        target.dwHighDateTime = high
        return 1

    def QueryFullProcessImageNameW(self, handle, flags, buf_ptr, size_ptr):
        self._check("QueryFullProcessImageNameW")
        info = self.pids.get(self._pid(handle), {})
        if info.get("image_fail") or info.get("image") is None:
            return 0
        text = str(info["image"])
        addr = buf_ptr.value if hasattr(buf_ptr, "value") else int(buf_ptr)
        target = ctypes.cast(addr, ctypes.POINTER(ctypes.c_wchar))
        for index, char in enumerate(text):
            target[index] = char
        target[len(text)] = "\0"
        ctypes.cast(size_ptr, ctypes.POINTER(plat.DWORD)).contents.value = len(text)
        return 1

    def TerminateProcess(self, handle, code):
        self._check("TerminateProcess")
        self.terminated.append((int(handle), int(code)))
        return 1 if self.terminate_ok else 0

    def CreateJobObjectW(self, attributes, name):
        self._check("CreateJobObjectW")
        self.create_job_calls += 1
        return self.job_handle

    def SetInformationJobObject(self, job, info_class, info_ptr, size):
        self._check("SetInformationJobObject")
        info = ctypes.cast(
            info_ptr, ctypes.POINTER(plat._JOBOBJECT_EXTENDED_LIMIT_INFORMATION)
        ).contents
        self.job_flags = int(info.BasicLimitInformation.LimitFlags)
        self.job_info_class = int(info_class)
        self.job_info_size = int(size)
        self.set_job_calls.append((int(job), int(info_class), int(size)))
        return 1 if self.set_job_ok else 0

    def AssignProcessToJobObject(self, job, handle):
        self._check("AssignProcessToJobObject")
        self.assign_calls.append((int(job), int(handle)))
        return 1 if self.assign_ok else 0


class _FakeNtdll:

    def __init__(self, kernel32: _FakeKernel32) -> None:
        self.k32 = kernel32
        self.cmdlines: dict[int, str] = {}
        self.empty_pids: set[int] = set()
        self.too_large_pids: set[int] = set()
        self.error_pids: set[int] = set()
        self.tiny_pids: set[int] = set()
        self.raise_on_query = False
        self.calls: list[tuple[int, int, int]] = []
        self._required_by_handle: dict[int, int] = {}

    def NtQueryInformationProcess(self, handle, info_class, buf, length, required_ptr):
        if self.raise_on_query:
            raise OSError("falha simulada em NtQueryInformationProcess")
        self.calls.append((int(handle), int(info_class), int(length)))
        pid = self.k32._pid(handle)
        required = ctypes.cast(required_ptr, ctypes.POINTER(ctypes.c_uint)).contents
        status_mismatch = -1073741820
        if pid in self.error_pids:
            required.value = 0
            return status_mismatch
        if pid in self.empty_pids:
            required.value = 0
            return 0
        if pid in self.too_large_pids:
            required.value = 65537
            return status_mismatch
        if pid in self.tiny_pids:
            if buf is None:
                required.value = max(1, ctypes.sizeof(plat._UNICODE_STRING) - 4)
                return status_mismatch
            return 0
        text = self.cmdlines.get(pid)
        if text is None:
            required.value = 0
            return status_mismatch
        encoded = text.encode("utf-16-le")
        needed = ctypes.sizeof(plat._UNICODE_STRING) + len(encoded) + 2
        if buf is None:
            required.value = needed
            return status_mismatch
        if int(length) < needed:
            required.value = needed
            return status_mismatch
        addr = buf.value if hasattr(buf, "value") else int(buf)
        offset = ctypes.sizeof(plat._UNICODE_STRING)
        us = plat._UNICODE_STRING()
        us.Length = len(encoded)
        us.MaximumLength = len(encoded) + 2
        us.Buffer = addr + offset
        ctypes.memmove(addr, ctypes.addressof(us), ctypes.sizeof(us))
        ctypes.memmove(addr + offset, encoded + b"\x00\x00", len(encoded) + 2)
        required.value = needed
        return 0


def _install_win32(monkeypatch, k32: _FakeKernel32, ntdll: _FakeNtdll | None = None):
    monkeypatch.setattr(plat, "is_windows", lambda: True)
    monkeypatch.setattr(plat, "_win_kernel32", lambda: k32)
    if ntdll is not None:
        monkeypatch.setattr(plat, "_win_ntdll", lambda: ntdll)


def test_platform_detection_hints_and_flags(monkeypatch):
    monkeypatch.setattr(plat, "is_windows", lambda: False)
    assert plat.host_platform() == "posix"
    assert plat.run_command() == "./run.sh"
    assert "sudo systemctl" in plat.docker_daemon_hint()
    assert "grupo 'docker'" in plat.docker_permission_hint()
    assert "DOCKPILOT_DOCKER_BIN" in plat.docker_not_found_hint()
    assert plat.creation_flags_no_window() == 0
    assert plat.creation_flags_new_console() == 0

    monkeypatch.setattr(plat, "is_windows", lambda: True)
    assert plat.host_platform() == "windows"
    assert plat.run_command() == "run.ps1"
    assert "Docker Desktop" in plat.docker_daemon_hint()
    assert "Docker Desktop" in plat.docker_permission_hint()
    assert "docker.exe" in plat.docker_not_found_hint()
    assert plat.creation_flags_no_window() == (0 if os.name != "nt" else plat.CREATE_NO_WINDOW)
    assert plat.creation_flags_new_console() == (0 if os.name != "nt" else plat.CREATE_NEW_CONSOLE)
    assert plat._real_windows_flags(123) == (123 if os.name == "nt" else 0)


def test_powershell_quoting_handles_safe_empty_spaces_and_quotes():
    assert plat.quote_arg_powershell("docker") == "docker"
    assert plat.quote_arg_powershell("C:\\Program Files\\x") == "'C:\\Program Files\\x'"
    assert plat.quote_arg_powershell("") == "''"
    assert plat.quote_arg_powershell(None) == "''"
    assert plat.quote_arg_powershell("a'b") == "'a''b'"
    assert plat.quote_arg_powershell("a; rm -rf /") == "'a; rm -rf /'"
    assert plat.quote_arg_powershell("$HOME") == "'$HOME'"
    assert plat.quote_arg_powershell("--no-autoupdate") == "--no-autoupdate"
    assert (
        plat.join_args_powershell(["docker", "exec", "-e", "A=B C", "web", "/bin/sh"])
        == "docker exec -e 'A=B C' web /bin/sh"
    )
    assert plat.join_args_powershell([]) == ""


def test_pid_alive_windows_uses_win32_and_never_os_kill(monkeypatch):
    k32 = _FakeKernel32()
    _install_win32(monkeypatch, k32)
    k32.register(42, alive=True)
    k32.register(43, alive=False)
    k32.register(44, open_fail=True)
    monkeypatch.setattr(
        plat.os,
        "kill",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("os.kill no Windows")),
    )

    assert plat.pid_alive(42) is True
    assert plat.pid_alive(43) is False
    assert plat.pid_alive(44) is False
    assert plat.pid_alive(0) is False
    assert plat.pid_alive(-1) is False
    assert plat.pid_alive("abc") is False
    handle42 = next(iter(k32.handles))
    assert k32.open_calls[0] == (
        plat.PROCESS_QUERY_LIMITED_INFORMATION | plat.SYNCHRONIZE,
        False,
        42,
    )
    assert k32.closed, "handles abertos devem ser fechados"
    assert k32.wait_calls[0][1] == 0
    assert len(k32.open_calls) == 3

    k32.raise_on.add("OpenProcess")
    assert plat.pid_alive(42) is False


def test_pid_alive_posix_branches(monkeypatch):
    monkeypatch.setattr(plat, "is_windows", lambda: False)
    assert plat.pid_alive(os.getpid()) is True
    calls = []

    def fake_kill(pid, sig):
        calls.append((pid, sig))
        raise PermissionError

    monkeypatch.setattr(plat.os, "kill", fake_kill)
    assert plat.pid_alive(1234) is True
    assert calls == [(1234, 0)]

    def missing(pid, sig):
        raise ProcessLookupError

    monkeypatch.setattr(plat.os, "kill", missing)
    assert plat.pid_alive(1234) is False

    def other(pid, sig):
        raise OSError("erro")

    monkeypatch.setattr(plat.os, "kill", other)
    assert plat.pid_alive(1234) is False


def test_process_start_time_windows_and_posix(monkeypatch):
    k32 = _FakeKernel32()
    _install_win32(monkeypatch, k32)
    k32.register(100, start=(0x12345678, 7))
    k32.register(101, open_fail=True)
    k32.register(102, times_fail=True)

    assert plat.process_start_time(100) == (7 << 32) | 0x12345678
    assert k32.open_calls[-1] == (plat.PROCESS_QUERY_LIMITED_INFORMATION, False, 100)
    assert k32.closed
    assert plat.process_start_time(101) is None
    assert plat.process_start_time(102) is None
    assert plat.process_start_time(0) is None
    assert plat.process_start_time(-5) is None
    assert plat.process_start_time("x") is None

    k32.raise_on.add("GetProcessTimes")
    assert plat.process_start_time(100) is None

    monkeypatch.setattr(plat, "is_windows", lambda: False)
    if os.name != "nt":
        value = plat.process_start_time(os.getpid())
        assert isinstance(value, int) and value > 0
    assert plat.process_start_time(0) is None


def test_process_cmdline_windows_ntdll_and_edge_cases(monkeypatch):
    k32 = _FakeKernel32()
    ntdll = _FakeNtdll(k32)
    _install_win32(monkeypatch, k32, ntdll)

    text = "C:\\Python311\\python.exe app.py --nome Ação"
    k32.register(200)
    ntdll.cmdlines[200] = text
    assert plat.process_cmdline(200) == text
    assert ntdll.calls[0][1] == plat.PROCESS_COMMAND_LINE_INFORMATION_CLASS
    assert ntdll.calls[0][2] == 0
    assert ntdll.calls[1][2] > ctypes.sizeof(plat._UNICODE_STRING)

    k32.register(201)
    ntdll.empty_pids.add(201)
    assert plat.process_cmdline(201) == ""

    k32.register(202)
    ntdll.too_large_pids.add(202)
    assert plat.process_cmdline(202) is None

    k32.register(203)
    ntdll.error_pids.add(203)
    assert plat.process_cmdline(203) is None

    k32.register(204)
    ntdll.tiny_pids.add(204)
    assert plat.process_cmdline(204) is None

    k32.register(205, open_fail=True)
    assert plat.process_cmdline(205) is None

    k32.register(206)
    ntdll.raise_on_query = True
    assert plat.process_cmdline(206) is None
    ntdll.raise_on_query = False

    assert plat.process_cmdline(0) is None
    assert plat.process_cmdline("abc") is None
    assert k32.closed


def test_process_cmdline_posix_reads_proc(monkeypatch):
    monkeypatch.setattr(plat, "is_windows", lambda: False)
    if os.name == "nt":
        pytest.skip("sem /proc no Windows real")
    value = plat.process_cmdline(os.getpid())
    assert value is not None and value.strip()
    assert plat.process_cmdline(0) is None


def test_process_image_name_and_image_helpers_windows(monkeypatch):
    k32 = _FakeKernel32()
    _install_win32(monkeypatch, k32)
    k32.register(300, image="C:\\Python311\\python.exe")
    k32.register(301, image="C:\\Program Files\\cloudflared\\cloudflared.exe")
    k32.register(302, image="C:\\Windows\\System32\\notepad.exe")
    k32.register(303, open_fail=True)
    k32.register(304, image_fail=True)

    assert plat.process_image_name(300) == "C:\\Python311\\python.exe"
    assert plat.process_image_name(301) == "C:\\Program Files\\cloudflared\\cloudflared.exe"
    assert plat.process_image_name(303) == ""
    assert plat.process_image_name(304) == ""
    assert plat.process_image_name(0) == ""
    assert plat.process_image_name("x") == ""

    assert plat._image_basename(300) == "python.exe"
    assert plat.image_is_python(300) is True
    assert plat.image_is_python(301) is False
    assert plat.image_is_cloudflared(301) is True
    assert plat.image_is_cloudflared(300) is False
    assert plat.image_is_python(302) is False
    assert plat.image_is_cloudflared(302) is False

    k32.raise_on.add("QueryFullProcessImageNameW")
    assert plat.process_image_name(300) == ""

    monkeypatch.setattr(plat, "process_image_name", lambda pid: "/usr/bin/python3.11")
    assert plat._image_basename(1) == "python3.11"
    assert plat.image_is_python(1) is True

    monkeypatch.setattr(plat, "process_image_name", lambda pid: "")
    assert plat._image_basename(1) == ""
    assert plat.image_is_python(1) is False


def test_process_image_name_posix(monkeypatch):
    monkeypatch.setattr(plat, "is_windows", lambda: False)
    if os.name == "nt":
        pytest.skip("sem /proc no Windows real")
    assert plat.process_image_name(os.getpid()) != ""
    monkeypatch.setattr(plat.os, "readlink", lambda path: (_ for _ in ()).throw(OSError("no")))
    monkeypatch.setattr(plat, "process_cmdline", lambda pid: "/usr/bin/foo --bar")
    assert plat.process_image_name(os.getpid()) == "/usr/bin/foo"
    monkeypatch.setattr(plat, "process_cmdline", lambda pid: None)
    assert plat.process_image_name(os.getpid()) == ""


def test_taskkill_helpers_and_terminate_process(monkeypatch):
    calls = []

    def fake_run(args, **kwargs):
        calls.append((list(args), kwargs))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(plat, "is_windows", lambda: True)
    monkeypatch.setattr(plat.subprocess, "run", fake_run)

    assert plat._run_taskkill(77, force=True) is True
    assert calls[-1][0] == ["taskkill", "/PID", "77", "/T", "/F"]
    assert calls[-1][1]["stdin"] == subprocess.DEVNULL
    assert calls[-1][1]["stdout"] == subprocess.DEVNULL
    assert calls[-1][1]["stderr"] == subprocess.DEVNULL
    assert calls[-1][1]["timeout"] == 10
    assert calls[-1][1]["check"] is False
    assert calls[-1][1]["creationflags"] == (plat.CREATE_NO_WINDOW if os.name == "nt" else 0)

    assert plat._run_taskkill(78, force=False) is True
    assert calls[-1][0] == ["taskkill", "/PID", "78", "/T"]

    monkeypatch.setattr(
        plat.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1)
    )
    assert plat._run_taskkill(78, force=True) is False

    def boom(*args, **kwargs):
        raise OSError("taskkill ausente")

    monkeypatch.setattr(plat.subprocess, "run", boom)
    assert plat._run_taskkill(78, force=True) is False

    calls.clear()
    monkeypatch.setattr(plat.subprocess, "run", fake_run)
    assert plat.kill_process_tree(79) is True
    assert calls[-1][0][-1] == "/F"
    monkeypatch.setattr(plat, "is_windows", lambda: False)
    assert plat.kill_process_tree(79) is False

    k32 = _FakeKernel32()
    k32.register(80)
    _install_win32(monkeypatch, k32)
    calls.clear()
    assert plat.terminate_process(80, force=False) is True
    assert calls[-1][0] == ["taskkill", "/PID", "80", "/T"]
    assert k32.open_calls == []

    monkeypatch.setattr(
        plat.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1)
    )
    assert plat.terminate_process(80, force=True) is True
    assert k32.open_calls[-1] == (plat.PROCESS_TERMINATE, False, 80)
    assert len(k32.terminated) == 1
    assert k32.closed

    k32.open_calls.clear()
    k32.register(81, open_fail=True)
    assert plat.terminate_process(81) is False
    k32.register(82)
    k32.terminate_ok = False
    assert plat.terminate_process(82) is False
    assert plat.terminate_process(0) is False
    assert plat.terminate_process(-1) is False
    assert plat.terminate_process("abc") is False

    k32.raise_on.add("OpenProcess")
    assert plat.terminate_process(82) is False


def test_terminate_process_posix_signals(monkeypatch):
    monkeypatch.setattr(plat, "is_windows", lambda: False)
    sent = []

    def fake_kill(pid, sig):
        sent.append((pid, sig))

    monkeypatch.setattr(plat.os, "kill", fake_kill)
    assert plat.terminate_process(50, force=False) is True
    assert sent[-1] == (50, plat.signal.SIGTERM)
    assert plat.terminate_process(51, force=True) is True
    assert sent[-1] == (51, plat.signal.SIGKILL)

    def missing(pid, sig):
        raise ProcessLookupError

    monkeypatch.setattr(plat.os, "kill", missing)
    assert plat.terminate_process(52) is True

    def denied(pid, sig):
        raise PermissionError

    monkeypatch.setattr(plat.os, "kill", denied)
    assert plat.terminate_process(53) is False
    assert plat.terminate_process(0) is False


def test_job_objects_create_assign_and_close(monkeypatch):
    monkeypatch.setattr(plat, "is_windows", lambda: False)
    assert plat.create_kill_on_job_close() is None
    assert plat.assign_process_to_job(123, 456) is False

    k32 = _FakeKernel32()
    k32.register(1)
    _install_win32(monkeypatch, k32)
    assert plat.assign_process_to_job(None, 456) is False
    assert plat.assign_process_to_job(0, 456) is False

    job = plat.create_kill_on_job_close()
    assert job == k32.job_handle
    assert k32.job_flags == plat.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    assert k32.job_info_class == plat.JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS
    assert k32.job_info_size == ctypes.sizeof(plat._JOBOBJECT_EXTENDED_LIMIT_INFORMATION)

    assert plat.assign_process_to_job(job, 0x777) is True
    assert k32.assign_calls[-1] == (job, 0x777)
    fake_proc = SimpleNamespace(_handle=0x888)
    assert plat.assign_process_to_job(job, fake_proc) is True
    assert k32.assign_calls[-1] == (job, 0x888)
    assert plat.assign_process_to_job(job, SimpleNamespace(_handle=None)) is False
    assert plat.assign_process_to_job(job, SimpleNamespace(_handle=0)) is False
    assert plat.assign_process_to_job(job, SimpleNamespace(_handle="abc")) is False

    k32.assign_ok = False
    assert plat.assign_process_to_job(job, 0x777) is False
    k32.assign_ok = True

    k32.set_job_ok = False
    k32.closed.clear()
    assert plat.create_kill_on_job_close() is None
    assert k32.closed[-1] == k32.job_handle
    k32.set_job_ok = True

    k32.job_handle = 0
    assert plat.create_kill_on_job_close() is None
    k32.job_handle = 0x5000

    k32.raise_on.add("CreateJobObjectW")
    assert plat.create_kill_on_job_close() is None
    k32.raise_on.remove("CreateJobObjectW")

    k32.raise_on.add("SetInformationJobObject")
    k32.closed.clear()
    assert plat.create_kill_on_job_close() is None
    assert k32.closed
    k32.raise_on.remove("SetInformationJobObject")

    k32.raise_on.add("AssignProcessToJobObject")
    assert plat.assign_process_to_job(job, 0x777) is False
    k32.raise_on.remove("AssignProcessToJobObject")

    k32.closed.clear()
    plat.close_handle(None)
    plat.close_handle(0)
    assert k32.closed == []
    plat.close_handle(0x999)
    assert k32.closed[-1] == 0x999
    k32.raise_on.add("CloseHandle")
    plat.close_handle(0x999)
    k32.raise_on.remove("CloseHandle")


@pytest.fixture
def isolated_data(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "PROFILES_FILE", data_dir / "profiles.json")
    monkeypatch.setattr(config, "SETTINGS_FILE", data_dir / "settings.json")
    return data_dir


def test_load_auth_file_windows_skips_posix_mode_check(tmp_path, monkeypatch):
    path = tmp_path / "auth.txt"
    path.write_text("  ana:senha\n", encoding="utf-8")
    os.chmod(path, 0o644)
    monkeypatch.setattr(plat, "is_windows", lambda: True)
    assert cli._load_auth_file(str(path)) == "ana:senha"


def test_load_auth_file_rejects_invalid_paths_and_posix_mode(tmp_path, monkeypatch):
    missing = tmp_path / "nao-existe.txt"
    with pytest.raises(ValueError, match="Não foi possível ler"):
        cli._load_auth_file(str(missing))

    with pytest.raises(ValueError, match="não é um arquivo regular"):
        cli._load_auth_file(str(tmp_path))

    big = tmp_path / "grande.txt"
    big.write_text("a" * 4097, encoding="utf-8")
    os.chmod(big, 0o600)
    with pytest.raises(ValueError, match="grande demais"):
        cli._load_auth_file(str(big))

    empty = tmp_path / "vazio.txt"
    empty.write_text("   \n", encoding="utf-8")
    os.chmod(empty, 0o600)
    with pytest.raises(ValueError, match="está vazio"):
        cli._load_auth_file(str(empty))

    if os.name == "nt":
        pytest.skip("bits de modo POSIX indisponíveis no Windows real")
    secret = tmp_path / "secret.txt"
    secret.write_text("ana:senha\n", encoding="utf-8")
    os.chmod(secret, 0o644)
    monkeypatch.setattr(plat, "is_windows", lambda: False)
    with pytest.raises(ValueError, match="0600"):
        cli._load_auth_file(str(secret))
    os.chmod(secret, 0o600)
    assert cli._load_auth_file(str(secret)) == "ana:senha"


def test_load_auth_file_unreadable_after_stat(tmp_path, monkeypatch):
    path = tmp_path / "auth.txt"
    path.write_text("ana:senha", encoding="utf-8")
    monkeypatch.setattr(plat, "is_windows", lambda: True)

    original_read_text = Path.read_text

    def fail_read(self, *args, **kwargs):
        if self == path:
            raise OSError("sem permissão")
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fail_read)
    with pytest.raises(ValueError, match="Não foi possível ler o arquivo de credenciais"):
        cli._load_auth_file(str(path))


def test_write_pid_data_skips_chmod_on_windows_and_applies_on_posix(tmp_path, monkeypatch):
    pid_file = tmp_path / "dockpilot.pid"
    chmod_calls = []
    real_chmod = os.chmod

    def record_chmod(path, mode):
        chmod_calls.append((str(path), mode))
        real_chmod(path, mode)

    monkeypatch.setattr(cli.os, "chmod", record_chmod)

    monkeypatch.setattr(plat, "is_windows", lambda: True)
    cli._write_pid_data(pid_file, {"pid": 1, "process_start": 2})
    assert json.loads(pid_file.read_text(encoding="utf-8")) == {
        "pid": 1,
        "process_start": 2,
    }
    assert chmod_calls == []

    monkeypatch.setattr(plat, "is_windows", lambda: False)
    cli._write_pid_data(pid_file, {"pid": 3})
    assert chmod_calls and chmod_calls[-1] == (str(pid_file), 0o600)
    if os.name != "nt":
        assert (os.stat(pid_file).st_mode & 0o777) == 0o600

    monkeypatch.setattr(
        cli.os, "chmod", lambda path, mode: (_ for _ in ()).throw(OSError("negado"))
    )
    cli._write_pid_data(pid_file, {"pid": 4})
    assert json.loads(pid_file.read_text(encoding="utf-8"))["pid"] == 4


def test_update_pid_file_tracks_tunnel_start_token(tmp_path, monkeypatch):
    pid_file = tmp_path / "dockpilot.pid"
    token_calls = []

    def fake_start(pid):
        token_calls.append(pid)
        return 999 if pid == 4321 else None

    monkeypatch.setattr(plat, "is_windows", lambda: True)
    monkeypatch.setattr(plat, "process_start_time", fake_start)

    cli._write_pid_data(pid_file, {"pid": os.getpid(), "process_start": 111})
    cli._update_pid_file(pid_file, tunnel_pid=4321)
    data = json.loads(pid_file.read_text(encoding="utf-8"))
    assert data["tunnel_pid"] == 4321
    assert data["tunnel_start"] == 999
    assert token_calls == [4321]

    cli._update_pid_file(pid_file, tunnel_pid=4321, tunnel_start="777")
    data = json.loads(pid_file.read_text(encoding="utf-8"))
    assert data["tunnel_start"] == "777"

    cli._update_pid_file(pid_file, tunnel_pid=None)
    data = json.loads(pid_file.read_text(encoding="utf-8"))
    assert data["tunnel_pid"] is None
    assert data["tunnel_start"] is None
    assert token_calls == [4321]

    cli._write_pid_data(pid_file, {"pid": os.getpid() + 1, "tunnel_pid": 1})
    cli._update_pid_file(pid_file, tunnel_pid=4321)
    assert json.loads(pid_file.read_text(encoding="utf-8"))["tunnel_pid"] == 1

    cli._write_pid_data(pid_file, {"pid": os.getpid(), "tunnel_pid": 1})
    monkeypatch.setattr(
        cli, "_write_pid_data", lambda *a, **k: (_ for _ in ()).throw(OSError("disco"))
    )
    cli._update_pid_file(pid_file, tunnel_pid=4321)


def test_start_token_matches_variants(monkeypatch):
    calls = []

    def fake_start(pid):
        calls.append(pid)
        if pid == 10:
            return 1234
        if pid == 11:
            return None
        return 99

    monkeypatch.setattr(plat, "process_start_time", fake_start)
    assert cli._start_token_matches(10, None) is True
    assert calls == []
    assert cli._start_token_matches(10, 1234) is True
    assert cli._start_token_matches(10, "1234") is True
    assert cli._start_token_matches(10, 1235) is False
    assert cli._start_token_matches(11, 1234) is False
    assert cli._start_token_matches(10, "abc") is False


def test_pid_is_dockpilot_windows_branches(monkeypatch):
    monkeypatch.setattr(plat, "is_windows", lambda: True)
    monkeypatch.setattr(plat, "process_start_time", lambda pid: 555)
    monkeypatch.setattr(
        cli.os,
        "kill",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("os.kill no Windows")),
    )
    alive = {1: True, 2: True, 3: True, 4: True, 5: False, 6: True, 7: True}
    cmdlines = {
        1: "C:\\Python311\\python.exe app.py --tunnel",
        2: "python.exe -m docker_admin.main",
        3: "C:\\Windows\\notepad.exe",
        4: None,
        5: "python.exe app.py",
        6: None,
        7: None,
    }
    python_images = {4, 6}
    monkeypatch.setattr(plat, "pid_alive", lambda pid: alive.get(pid, False))
    monkeypatch.setattr(plat, "process_cmdline", lambda pid: cmdlines.get(pid))
    monkeypatch.setattr(
        plat, "image_is_python", lambda pid: pid in python_images
    )

    assert cli._pid_is_dockpilot(1, 555) is True
    assert cli._pid_is_dockpilot(2, 555) is True
    assert cli._pid_is_dockpilot(3, 555) is False
    assert cli._pid_is_dockpilot(4, 555) is True
    assert cli._pid_is_dockpilot(5, 555) is False
    assert cli._pid_is_dockpilot(6, 555) is True
    assert cli._pid_is_dockpilot(7, 555) is False
    assert cli._pid_is_dockpilot(1, 999) is False


def test_pid_is_tunnel_windows_branches(monkeypatch):
    monkeypatch.setattr(plat, "is_windows", lambda: True)
    monkeypatch.setattr(plat, "process_start_time", lambda pid: 888)
    monkeypatch.setattr(
        cli.os,
        "kill",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("os.kill no Windows")),
    )
    cmdlines = {
        1: "C:\\cloudflared\\cloudflared.exe tunnel --url http://127.0.0.1:8765 --no-autoupdate",
        2: '"C:\\Program Files\\cloudflared\\cloudflared.exe" tunnel --url http://x',
        3: "python.exe tunnel_launcher.py -- C:\\cloudflared\\cloudflared.exe tunnel --url x",
        4: "python.exe app.py --tunnel",
        5: "cloudflared.exe --version",
        6: "",
        7: "notepad.exe tunnel",
        8: None,
        9: None,
        10: None,
        11: "cloudflared.exe tunnel",
    }
    alive = {pid: True for pid in cmdlines}
    alive[11] = False
    cloudflared_images = {8}
    python_images = {9}
    monkeypatch.setattr(plat, "pid_alive", lambda pid: alive.get(pid, False))
    monkeypatch.setattr(plat, "process_cmdline", lambda pid: cmdlines.get(pid))
    monkeypatch.setattr(
        plat, "image_is_cloudflared", lambda pid: pid in cloudflared_images
    )
    monkeypatch.setattr(plat, "image_is_python", lambda pid: pid in python_images)

    assert cli._pid_is_tunnel(1, 888) is True
    assert cli._pid_is_tunnel(2, 888) is True
    assert cli._pid_is_tunnel(3, 888) is True
    assert cli._pid_is_tunnel(4, 888) is False
    assert cli._pid_is_tunnel(5, 888) is False
    assert cli._pid_is_tunnel(6, 888) is False
    assert cli._pid_is_tunnel(7, 888) is False
    assert cli._pid_is_tunnel(8, 888) is True
    assert cli._pid_is_tunnel(9, 888) is True
    assert cli._pid_is_tunnel(10, 888) is False
    assert cli._pid_is_tunnel(11, 888) is False
    assert cli._pid_is_tunnel(1, 111) is False


def test_terminate_pid_windows_graceful_forced_and_failures(monkeypatch):
    monkeypatch.setattr(plat, "is_windows", lambda: True)
    sleep_calls = []
    monkeypatch.setattr(cli.time, "sleep", lambda seconds: sleep_calls.append(seconds))

    monkeypatch.setattr(
        plat,
        "terminate_process",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("não deve encerrar")),
    )
    assert cli._terminate_pid(10, lambda pid: False) is True

    alive = {10: True}
    calls = []

    def graceful(pid, *, force=False):
        calls.append((pid, force))
        if not force:
            alive[pid] = False
        return True

    monkeypatch.setattr(plat, "terminate_process", graceful)
    assert cli._terminate_pid(10, alive.__getitem__) is True
    assert calls == [(10, False)]

    alive = {11: True}
    calls.clear()

    def only_force(pid, *, force=False):
        calls.append((pid, force))
        if force:
            alive[pid] = False
        return True

    monkeypatch.setattr(plat, "terminate_process", only_force)
    assert cli._terminate_pid(11, alive.__getitem__, timeout=0) is True
    assert calls == [(11, False), (11, True)]
    assert sleep_calls == [0.2]

    alive = {12: True}
    calls.clear()
    sleep_calls.clear()

    def loop_force(pid, *, force=False):
        calls.append((pid, force))
        if force:
            alive[pid] = False
        return True

    monkeypatch.setattr(plat, "terminate_process", loop_force)
    assert cli._terminate_pid(12, alive.__getitem__, timeout=0.02) is True
    assert calls == [(12, False), (12, True)]
    assert sleep_calls and sleep_calls[-1] == 0.2

    calls.clear()
    monkeypatch.setattr(
        plat, "terminate_process", lambda pid, *, force=False: calls.append((pid, force)) or True
    )
    assert cli._terminate_pid(13, lambda pid: True, timeout=0) is False
    assert calls == [(13, False), (13, True)]

    calls.clear()

    def raising(pid, *, force=False):
        calls.append((pid, force))
        if not force:
            raise OSError("taskkill falhou")
        return False

    monkeypatch.setattr(plat, "terminate_process", raising)
    assert cli._terminate_pid(14, lambda pid: True, timeout=0) is False

    alive = {15: True}
    calls.clear()

    def graceful_raises_force_ok(pid, *, force=False):
        calls.append((pid, force))
        if not force:
            raise OSError("taskkill falhou")
        alive[pid] = False
        return True

    monkeypatch.setattr(plat, "terminate_process", graceful_raises_force_ok)
    assert cli._terminate_pid(15, alive.__getitem__, timeout=0) is True
    assert calls == [(15, False), (15, True)]

    calls.clear()

    def force_raises(pid, *, force=False):
        calls.append((pid, force))
        if force:
            raise OSError("sem permissão")
        return False

    monkeypatch.setattr(plat, "terminate_process", force_raises)
    assert cli._terminate_pid(16, lambda pid: True, timeout=0) is False
    assert calls == [(16, False), (16, True)]


def _write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


def test_cleanup_orphan_tunnel_variants(tmp_path, monkeypatch, capsys):
    pid_file = tmp_path / "dockpilot.pid"
    monkeypatch.setattr(plat, "is_windows", lambda: True)
    monkeypatch.setattr(plat, "process_start_time", lambda pid: 1)

    assert cli.cleanup_orphan_tunnel(pid_file) is None
    pid_file.write_text("não é json", encoding="utf-8")
    assert cli.cleanup_orphan_tunnel(pid_file) is None

    tunnel_checks = []

    def fake_is_tunnel(pid, start):
        tunnel_checks.append((pid, start))
        return pid == 200 and start == "t2"

    monkeypatch.setattr(cli, "_pid_is_tunnel", fake_is_tunnel)
    monkeypatch.setattr(cli, "_pid_is_dockpilot", lambda pid, start: pid == 100 and start == "s1")

    _write_json(
        pid_file,
        {"pid": 100, "process_start": "s1", "tunnel_pid": 200, "tunnel_start": "t2"},
    )
    assert cli.cleanup_orphan_tunnel(pid_file) is None
    assert tunnel_checks == []
    assert json.loads(pid_file.read_text(encoding="utf-8"))["tunnel_pid"] == 200

    _write_json(
        pid_file,
        {"pid": 100, "process_start": "outro", "tunnel_pid": 200, "tunnel_start": "t3"},
    )
    monkeypatch.setattr(cli, "_terminate_pid", lambda *a, **k: pytest.fail("não deve encerrar"))
    assert cli.cleanup_orphan_tunnel(pid_file) is None
    assert tunnel_checks[-1] == (200, "t3")
    assert json.loads(pid_file.read_text(encoding="utf-8"))["tunnel_pid"] == 200

    _write_json(
        pid_file,
        {"pid": 100, "process_start": "outro", "tunnel_pid": 200, "tunnel_start": "t2"},
    )
    monkeypatch.setattr(cli, "_terminate_pid", lambda *a, **k: False)
    assert cli.cleanup_orphan_tunnel(pid_file) == 200
    assert json.loads(pid_file.read_text(encoding="utf-8"))["tunnel_pid"] == 200
    err = capsys.readouterr().err
    assert "túnel órfão" in err and "200" in err

    calls = []

    def terminate_ok(pid, is_alive, timeout=8.0):
        calls.append((pid, is_alive(pid), timeout))
        return True

    monkeypatch.setattr(cli, "_terminate_pid", terminate_ok)
    _write_json(
        pid_file,
        {"pid": 100, "process_start": "outro", "tunnel_pid": 200, "tunnel_start": "t2"},
    )
    assert cli.cleanup_orphan_tunnel(pid_file) is None
    data = json.loads(pid_file.read_text(encoding="utf-8"))
    assert data["tunnel_pid"] is None and data["tunnel_start"] is None
    assert calls == [(200, True, 8.0)]
    assert "túnel órfão" in capsys.readouterr().err

    monkeypatch.setattr(
        cli, "_pid_is_dockpilot", lambda *a: pytest.fail("não deve consultar servidor atual")
    )
    _write_json(
        pid_file,
        {
            "pid": os.getpid(),
            "process_start": None,
            "tunnel_pid": 200,
            "tunnel_start": "t2",
        },
    )
    assert cli.cleanup_orphan_tunnel(pid_file) is None
    data = json.loads(pid_file.read_text(encoding="utf-8"))
    assert data["tunnel_pid"] is None

    _write_json(pid_file, {"tunnel_pid": 200, "tunnel_start": "t2"})
    assert cli.cleanup_orphan_tunnel(pid_file) is None
    data = json.loads(pid_file.read_text(encoding="utf-8"))
    assert data["tunnel_pid"] is None


def test_acquire_pid_file_windows_tokens_and_conflict(isolated_data, monkeypatch):
    pid_file = isolated_data / "dockpilot.pid"
    monkeypatch.setattr(plat, "is_windows", lambda: True)
    token_calls = []

    def fake_start(pid):
        token_calls.append(pid)
        if pid == os.getpid():
            return 4242
        if pid == 4321:
            return 555
        return None

    monkeypatch.setattr(plat, "process_start_time", fake_start)

    path = cli.acquire_pid_file("127.0.0.1", 8765, True, tunnel_pid=4321)
    assert path == pid_file
    data = json.loads(pid_file.read_text(encoding="utf-8"))
    assert data["pid"] == os.getpid()
    assert data["process_start"] == 4242
    assert data["host"] == "127.0.0.1"
    assert data["port"] == 8765
    assert data["tunnel"] is True
    assert data["tunnel_pid"] == 4321
    assert data["tunnel_start"] == 555
    assert isinstance(data["started_at"], str)
    assert token_calls == [os.getpid(), 4321]

    _write_json(
        pid_file,
        {"pid": 99999, "process_start": "old", "host": "127.0.0.1", "port": 1234},
    )
    checked = []
    monkeypatch.setattr(
        cli,
        "_pid_is_dockpilot",
        lambda pid, start: checked.append((pid, start)) or True,
    )
    with pytest.raises(RuntimeError) as excinfo:
        cli.acquire_pid_file("127.0.0.1", 8765, False)
    message = str(excinfo.value)
    assert "já está em execução" in message
    assert "PID 99999" in message
    assert "http://127.0.0.1:1234" in message
    assert "run.ps1 --stop" in message
    assert checked == [(99999, "old")]

    monkeypatch.setattr(plat, "is_windows", lambda: False)
    with pytest.raises(RuntimeError, match=r"\./run\.sh --stop"):
        cli.acquire_pid_file("127.0.0.1", 8765, False)

    monkeypatch.setattr(plat, "is_windows", lambda: True)
    monkeypatch.setattr(cli, "_pid_is_dockpilot", lambda pid, start: False)
    path = cli.acquire_pid_file("0.0.0.0", 9000, False, tunnel_pid=None)
    data = json.loads(pid_file.read_text(encoding="utf-8"))
    assert data["pid"] == os.getpid()
    assert data["host"] == "0.0.0.0" and data["port"] == 9000
    assert data["tunnel_pid"] is None and data["tunnel_start"] is None
    assert path == pid_file

    monkeypatch.setattr(
        cli, "_pid_is_dockpilot", lambda *a: pytest.fail("não deve consultar")
    )
    _write_json(pid_file, {"pid": os.getpid(), "process_start": 1})
    cli.acquire_pid_file("127.0.0.1", 8766, False)
    assert json.loads(pid_file.read_text(encoding="utf-8"))["port"] == 8766

    pid_file.write_text("{quebrado", encoding="utf-8")
    cli.acquire_pid_file("127.0.0.1", 8767, False)
    assert json.loads(pid_file.read_text(encoding="utf-8"))["port"] == 8767

    _write_json(pid_file, {"pid": 88888, "process_start": "x"})
    monkeypatch.setattr(cli, "_pid_is_dockpilot", lambda pid, start: True)
    with pytest.raises(RuntimeError) as excinfo:
        cli.acquire_pid_file("0.0.0.0", 9100, False)
    assert "http://0.0.0.0:9100" in str(excinfo.value)


def test_stop_instance_windows_integrated(isolated_data, monkeypatch, capsys):
    pid_file = isolated_data / "dockpilot.pid"
    monkeypatch.setattr(cli, "_pid_path", lambda: pid_file)
    monkeypatch.setattr(plat, "is_windows", lambda: True)
    monkeypatch.setattr(
        cli.os,
        "kill",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("os.kill no Windows")),
    )
    monkeypatch.setattr(cli.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(
        plat,
        "process_start_time",
        lambda pid: {300: 111, 400: 222}.get(pid),
    )
    alive = {300: True, 400: True}
    cmdlines = {
        300: "C:\\Python311\\python.exe app.py --tunnel",
        400: "C:\\cloudflared\\cloudflared.exe tunnel --url http://127.0.0.1:8765",
    }
    monkeypatch.setattr(plat, "pid_alive", lambda pid: alive.get(pid, False))
    monkeypatch.setattr(plat, "process_cmdline", lambda pid: cmdlines.get(pid))
    terminated = []

    def fake_terminate(pid, *, force=False):
        terminated.append((pid, force))
        alive[pid] = False
        return True

    monkeypatch.setattr(plat, "terminate_process", fake_terminate)
    _write_json(
        pid_file,
        {
            "pid": 300,
            "process_start": 111,
            "tunnel_pid": 400,
            "tunnel_start": 222,
        },
    )
    assert cli.stop_instance() == 0
    assert terminated == [(300, False), (400, False)]
    assert not pid_file.exists()
    out = capsys.readouterr().out
    assert "Túnel do Cloudflare (PID 400) encerrado." in out
    assert "DockPilot (PID 300) encerrado." in out


def test_stop_instance_edge_cases(tmp_path, monkeypatch, capsys):
    pid_file = tmp_path / "dockpilot.pid"
    monkeypatch.setattr(cli, "_pid_path", lambda: pid_file)

    assert cli.stop_instance() == 0
    assert "Nenhuma instância" in capsys.readouterr().out

    pid_file.write_text("{invalido", encoding="utf-8")
    assert cli.stop_instance() == 1
    assert not pid_file.exists()
    assert "Arquivo de PID inválido" in capsys.readouterr().err

    _write_json(pid_file, {"tunnel_pid": 500, "tunnel_start": "t"})
    monkeypatch.setattr(cli, "_pid_is_tunnel", lambda pid, start: True)
    terminated = []

    def terminate_tunnel(pid, is_alive, timeout=8.0):
        terminated.append((pid, is_alive(pid), timeout))
        return True

    monkeypatch.setattr(cli, "_terminate_pid", terminate_tunnel)
    assert cli.stop_instance() == 1
    assert terminated == [(500, True, 5.0)]
    assert not pid_file.exists()
    captured = capsys.readouterr()
    assert "Túnel do Cloudflare (PID 500) encerrado." in captured.out
    assert "Arquivo de PID inválido" in captured.err

    _write_json(pid_file, {"pid": os.getpid()})
    assert cli.stop_instance() == 1
    assert not pid_file.exists()
    assert "próprio processo" in capsys.readouterr().err

    monkeypatch.setattr(cli, "_pid_is_dockpilot", lambda pid, start: False)
    monkeypatch.setattr(cli, "_pid_is_tunnel", lambda pid, start: False)
    _write_json(pid_file, {"pid": 123, "process_start": "s"})
    assert cli.stop_instance() == 0
    assert not pid_file.exists()
    assert "não corresponde a uma instância" in capsys.readouterr().out

    _write_json(pid_file, {"pid": 123, "process_start": "s", "tunnel_pid": 456})
    monkeypatch.setattr(cli, "_pid_is_dockpilot", lambda pid, start: True)
    monkeypatch.setattr(cli, "_terminate_pid", lambda pid, is_alive, timeout=8.0: False)
    assert cli.stop_instance() == 1
    assert pid_file.exists()
    assert "Não foi possível encerrar" in capsys.readouterr().err

    calls = []

    def stop_server(pid, is_alive, timeout=8.0):
        calls.append((pid, timeout))
        return True

    monkeypatch.setattr(cli, "_terminate_pid", stop_server)
    monkeypatch.setattr(cli, "_pid_is_tunnel", lambda pid, start: False)
    _write_json(pid_file, {"pid": 123, "process_start": "s", "tunnel_pid": 456})
    assert cli.stop_instance() == 0
    assert calls == [(123, 8.0)]
    assert not pid_file.exists()
    out = capsys.readouterr().out
    assert "DockPilot (PID 123) encerrado." in out
    assert "Túnel do Cloudflare" not in out


def test_run_windows_real_threads_stdout_stderr_and_check(monkeypatch):
    from docker_admin import docker_client

    monkeypatch.setattr(docker_client.plat, "is_windows", lambda: True)
    client = DockerClient(binary=sys.executable)

    result = client._run(
        ["-c", "import sys; sys.stdout.write('OUT'); sys.stderr.write('ERR')"],
        timeout=10,
    )
    assert result == RunResult(0, "OUT", "ERR", False, False)

    result = client._run(
        [
            "-c",
            "import sys; sys.stderr.write('Error response from daemon: "
            "No such container: x\\n'); sys.exit(3)",
        ],
        timeout=10,
        check=False,
    )
    assert result.returncode == 3
    assert result.stdout == ""
    assert "No such container" in result.stderr
    assert result.stderr_truncated is False

    with pytest.raises(DockerError) as excinfo:
        client._run(
            [
                "-c",
                "import sys; sys.stderr.write('Error response from daemon: "
                "No such container: x\\n'); sys.exit(1)",
            ],
            timeout=10,
        )
    assert excinfo.value.status_code == 404
    assert excinfo.value.message == "Container não encontrado."


def test_run_windows_real_threads_merge_and_windows_hint(monkeypatch):
    from docker_admin import docker_client

    monkeypatch.setattr(docker_client.plat, "is_windows", lambda: True)
    client = DockerClient(binary=sys.executable)

    result = client._run(
        [
            "-c",
            "import sys; sys.stdout.write('OUT'); sys.stderr.write('ERR')",
        ],
        timeout=10,
        merge_stderr=True,
    )
    assert result.returncode == 0
    assert "OUT" in result.stdout and "ERR" in result.stdout
    assert result.stderr == ""
    assert result.stderr_truncated is False

    with pytest.raises(DockerError) as excinfo:
        client._run(
            [
                "-c",
                "import sys; sys.stdout.write('Cannot connect to the Docker daemon at "
                "npipe:////./pipe/docker_engine\\n'); sys.exit(1)",
            ],
            timeout=10,
            merge_stderr=True,
        )
    assert excinfo.value.status_code == 503
    assert "daemon do Docker" in excinfo.value.message
    assert "Docker Desktop" in excinfo.value.hint


def test_run_windows_real_threads_truncation_keep_modes(monkeypatch):
    from docker_admin import docker_client

    monkeypatch.setattr(docker_client.plat, "is_windows", lambda: True)
    client = DockerClient(binary=sys.executable)
    command = ["-c", "import sys; sys.stdout.write('0123456789')"]

    head = client._run(command, timeout=10, max_output=5, keep="head")
    assert head.stdout == "01234"
    assert head.stdout_truncated is True
    assert head.stderr == "" and head.stderr_truncated is False

    tail = client._run(command, timeout=10, max_output=4, keep="tail")
    assert tail.stdout == "6789"
    assert tail.stdout_truncated is True

    both = client._run(command, timeout=10, max_output=6, keep="both")
    assert "truncad" in both.stdout.lower() or "…" in both.stdout or "..." in both.stdout
    assert both.stdout_truncated is True


def test_run_windows_timeout_kills_real_process(monkeypatch):
    from docker_admin import docker_client

    monkeypatch.setattr(docker_client.plat, "is_windows", lambda: True)
    killed = []
    monkeypatch.setattr(
        docker_client.plat,
        "kill_process_tree",
        lambda pid: killed.append(pid) or False,
    )
    original_popen = subprocess.Popen
    procs = []

    def tracking_popen(*args, **kwargs):
        proc = original_popen(*args, **kwargs)
        procs.append(proc)
        return proc

    monkeypatch.setattr(docker_client.subprocess, "Popen", tracking_popen)
    client = DockerClient(binary=sys.executable)
    start = time.monotonic()
    with pytest.raises(DockerError) as excinfo:
        client._run(
            ["-c", "import time; print('inicio', flush=True); time.sleep(15)"],
            timeout=0.4,
        )
    elapsed = time.monotonic() - start
    assert excinfo.value.status_code == 504
    assert "Tempo limite excedido" in excinfo.value.message
    assert "segundo plano" in excinfo.value.hint
    assert elapsed < 5
    assert len(procs) == 1
    assert procs[0].poll() is not None
    assert killed == [procs[0].pid]


def test_run_popen_kwargs_and_errors_windows_vs_posix(monkeypatch):
    from docker_admin import docker_client

    captured = []
    error_to_raise: list[BaseException] = []

    def fake_popen(command, **kwargs):
        captured.append((list(command), kwargs))
        raise error_to_raise[0]

    monkeypatch.setattr(docker_client.subprocess, "Popen", fake_popen)
    client = DockerClient(binary="docker-fake")

    monkeypatch.setattr(docker_client.plat, "is_windows", lambda: True)
    error_to_raise[:] = [FileNotFoundError(2, "não encontrado")]
    with pytest.raises(DockerError) as excinfo:
        client._run(["version"])
    assert excinfo.value.status_code == 503
    assert excinfo.value.message == "Docker CLI não encontrado."
    assert "Docker Desktop" in excinfo.value.hint
    assert "docker.exe" in excinfo.value.hint
    command, kwargs = captured[-1]
    assert command == ["docker-fake", "version"]
    assert "creationflags" in kwargs and "start_new_session" not in kwargs
    assert kwargs["creationflags"] == (docker_client.plat.CREATE_NO_WINDOW if os.name == "nt" else 0)
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"] is subprocess.PIPE
    assert kwargs["stderr"] is subprocess.PIPE
    assert kwargs["cwd"] is None
    assert isinstance(kwargs["env"], dict)
    assert not any(key.startswith("DOCKPILOT_AUTH") for key in kwargs["env"])

    monkeypatch.setattr(docker_client.plat, "is_windows", lambda: False)
    error_to_raise[:] = [FileNotFoundError(2, "não encontrado")]
    with pytest.raises(DockerError) as excinfo:
        client._run(["version"], merge_stderr=True)
    assert excinfo.value.status_code == 503
    assert "Docker Desktop" not in excinfo.value.hint
    assert "DOCKPILOT_DOCKER_BIN" in excinfo.value.hint
    _, kwargs = captured[-1]
    assert kwargs["start_new_session"] is True
    assert "creationflags" not in kwargs
    assert kwargs["stderr"] is subprocess.STDOUT

    monkeypatch.setattr(docker_client.plat, "is_windows", lambda: True)
    error_to_raise[:] = [PermissionError(13, "negado")]
    with pytest.raises(DockerError) as excinfo:
        client._run(["version"])
    assert excinfo.value.status_code == 403
    assert "Sem permissão" in excinfo.value.message

    error_to_raise[:] = [ValueError("arg inválido")]
    with pytest.raises(DockerError) as excinfo:
        client._run(["version"])
    assert excinfo.value.status_code == 400
    assert "Argumentos inválidos" in excinfo.value.message

    error_to_raise[:] = [OSError("falha geral")]
    with pytest.raises(DockerError) as excinfo:
        client._run(["version"])
    assert excinfo.value.status_code == 503
    assert "não foi possível executar o docker cli" in excinfo.value.message.lower()
    assert "Docker Desktop" in excinfo.value.hint

    monkeypatch.setattr(docker_client.plat, "is_windows", lambda: False)
    with pytest.raises(DockerError) as excinfo:
        client._run(["version"])
    assert excinfo.value.status_code == 503
    assert "Docker Desktop" not in excinfo.value.hint
    assert "Verifique a instalação do Docker" in excinfo.value.hint


def test_run_rejects_invalid_arguments_before_popen(monkeypatch):
    from docker_admin import docker_client

    def fail_popen(*args, **kwargs):
        raise AssertionError("Popen não deveria ser chamado")

    monkeypatch.setattr(docker_client.subprocess, "Popen", fail_popen)
    client = DockerClient(binary="docker")
    for args, kwargs in (
        ("version", {}),
        ([1, 2], {}),
        (["version\x00x"], {}),
        (["version"], {"timeout": "lixo"}),
    ):
        with pytest.raises(DockerError) as excinfo:
            client._run(args, **kwargs)
        assert excinfo.value.status_code == 400


def test_kill_process_group_windows_and_posix_branches(monkeypatch):
    from docker_admin import docker_client

    class FakeProc:
        def __init__(self, poll_value=None, kill_error=False, wait_error=False):
            self.pid = 4321
            self.poll_value = poll_value
            self.kill_error = kill_error
            self.wait_error = wait_error
            self.killed = 0
            self.waits = []

        def poll(self):
            return self.poll_value

        def kill(self):
            self.killed += 1
            if self.kill_error:
                raise OSError("não foi possível matar")
            self.poll_value = -9

        def wait(self, timeout=None):
            self.waits.append(timeout)
            if self.wait_error:
                raise subprocess.TimeoutExpired(["x"], timeout)
            return 0

    tree_calls = []
    monkeypatch.setattr(docker_client.plat, "is_windows", lambda: True)
    monkeypatch.setattr(
        docker_client.plat,
        "kill_process_tree",
        lambda pid: tree_calls.append(pid) or True,
    )

    alive_proc = FakeProc(poll_value=None)
    _kill_process_group(alive_proc)
    assert tree_calls == [4321]
    assert alive_proc.killed == 1
    assert alive_proc.waits == [5]

    exited_proc = FakeProc(poll_value=0)
    _kill_process_group(exited_proc)
    assert exited_proc.killed == 0
    assert exited_proc.waits == [5]

    kill_error_proc = FakeProc(poll_value=None, kill_error=True, wait_error=True)
    _kill_process_group(kill_error_proc)
    assert kill_error_proc.killed == 1

    def tree_raises(pid):
        raise OSError("taskkill falhou")

    monkeypatch.setattr(docker_client.plat, "kill_process_tree", tree_raises)
    proc = FakeProc(poll_value=None)
    _kill_process_group(proc)
    assert proc.killed == 1

    monkeypatch.setattr(docker_client.plat, "is_windows", lambda: False)
    killpg_calls = []

    def fake_killpg(pgid, sig):
        killpg_calls.append((pgid, sig))

    monkeypatch.setattr(docker_client.os, "killpg", fake_killpg)
    posix_proc = FakeProc(poll_value=None)
    _kill_process_group(posix_proc)
    assert killpg_calls == [(4321, docker_client.signal.SIGKILL)]
    assert posix_proc.killed == 0
    assert posix_proc.waits == [5]

    killpg_calls.clear()

    def killpg_denied(pgid, sig):
        raise PermissionError("negado")

    monkeypatch.setattr(docker_client.os, "killpg", killpg_denied)
    fallback_proc = FakeProc(poll_value=None)
    _kill_process_group(fallback_proc)
    assert fallback_proc.killed == 1

    def killpg_missing(pgid, sig):
        raise ProcessLookupError

    monkeypatch.setattr(docker_client.os, "killpg", killpg_missing)
    missing_proc = FakeProc(poll_value=None, wait_error=True)
    _kill_process_group(missing_proc)
    assert missing_proc.killed == 0
    assert missing_proc.waits == [5]


def test_translate_error_windows_and_posix_hints(monkeypatch):
    from docker_admin import docker_client

    monkeypatch.setattr(docker_client.plat, "is_windows", lambda: True)
    err = _translate_error("Cannot connect to the Docker daemon at npipe:////./pipe/docker_engine", 1)
    assert err.status_code == 503
    assert "Docker Desktop" in err.hint

    err = _translate_error("open //./pipe/docker_engine: The system cannot find the file", 1)
    assert err.status_code == 503
    assert "Docker Desktop" in err.hint

    err = _translate_error("permission denied while trying to connect to the Docker daemon socket", 1)
    assert err.status_code == 403
    assert "Docker Desktop" in err.hint

    err = _translate_error("'docker' is not recognized as an internal or external command", 1)
    assert err.status_code == 503
    assert err.message == "Docker CLI não encontrado no PATH."
    assert "docker.exe" in err.hint

    monkeypatch.setattr(docker_client.plat, "is_windows", lambda: False)
    err = _translate_error("Cannot connect to the Docker daemon", 1)
    assert err.status_code == 503
    assert "sudo systemctl" in err.hint

    err = _translate_error("permission denied while trying to connect", 1)
    assert err.status_code == 403
    assert "grupo 'docker'" in err.hint

    err = _translate_error("docker: command not found: executable file not found in $PATH", 1)
    assert err.status_code == 503
    assert err.message == "Docker CLI não encontrado no PATH."
    assert err.hint == ""

    err = _translate_error("Error response from daemon: No such container: abc", 1)
    assert err.status_code == 404 and err.message == "Container não encontrado."

    err = _translate_error("driver failed programming external connectivity: port is already allocated", 1)
    assert err.status_code == 409 and "Conflito de porta" in err.message

    err = _translate_error("unknown flag: --xyz", 1)
    assert err.status_code == 400 and "Opção inválida" in err.message

    err = _translate_error("erro desconhecido\nlinha final", 1)
    assert err.status_code == 400
    assert err.message == "Falha na operação do Docker: linha final"

    long_line = "x" * 500
    err = _translate_error(long_line, 1)
    assert err.message.endswith("...") and len(err.message) <= 450


def test_pump_windows_process_fake_streams_and_stuck_grandchild(monkeypatch):
    from docker_admin import docker_client

    class FakeStream:
        def __init__(self, chunks):
            self.chunks = list(chunks)
            self.read1_calls = []
            self.read_calls = []

        def read1(self, size):
            self.read1_calls.append(size)
            return self.chunks.pop(0) if self.chunks else b""

        def read(self, size):
            self.read_calls.append(size)
            return self.chunks.pop(0) if self.chunks else b""

    class FakeProc:
        def __init__(self, stdout, stderr=None, wait_effect=None):
            self.stdout = stdout
            self.stderr = stderr
            self.wait_effect = wait_effect
            self.wait_calls = []

        def wait(self, timeout=None):
            self.wait_calls.append(timeout)
            if self.wait_effect == "timeout":
                raise subprocess.TimeoutExpired(["x"], timeout)
            return 0

    out_buf = _BoundedBuffer()
    err_buf = _BoundedBuffer()
    stdout = FakeStream([b"out-1", b"out-2"])
    stderr = FakeStream([b"err-1"])
    proc = FakeProc(stdout, stderr)
    timed_out = _pump_windows_process(proc, out_buf, err_buf, False, 2.0)
    assert timed_out is False
    assert out_buf.text() == "out-1out-2"
    assert err_buf.text() == "err-1"
    assert stdout.read1_calls and stderr.read1_calls
    assert proc.wait_calls == [2.0]

    out_buf = _BoundedBuffer()
    err_buf = _BoundedBuffer()
    stderr = FakeStream([b"nao-ler"])
    proc = FakeProc(FakeStream([b"merged"]), stderr)
    assert _pump_windows_process(proc, out_buf, err_buf, True, 2.0) is False
    assert out_buf.text() == "merged"
    assert err_buf.text() == ""
    assert stderr.read1_calls == []

    class StreamOnlyRead:
        def __init__(self):
            self.chunks = [b"abc"]
            self.calls = []

        def read(self, size):
            self.calls.append(size)
            return self.chunks.pop(0) if self.chunks else b""

    out_buf = _BoundedBuffer()
    stream = StreamOnlyRead()
    proc = FakeProc(stream)
    assert _pump_windows_process(proc, out_buf, _BoundedBuffer(), False, 1.0) is False
    assert out_buf.text() == "abc" and stream.calls

    killed = []
    monkeypatch.setattr(
        docker_client, "_kill_process_group", lambda p: killed.append(p)
    )
    proc = FakeProc(FakeStream([b"parcial"]), wait_effect="timeout")
    out_buf = _BoundedBuffer()
    assert _pump_windows_process(proc, out_buf, _BoundedBuffer(), False, 0.1) is True
    assert killed == [proc]
    assert out_buf.text() == "parcial"

    release = threading.Event()

    class BlockingStream:
        def __init__(self):
            self.first = True

        def read1(self, size):
            if self.first:
                self.first = False
                return b"inicio"
            release.wait(2)
            return b""

    killed.clear()
    proc = FakeProc(BlockingStream())
    out_buf = _BoundedBuffer()
    started = time.monotonic()
    assert _pump_windows_process(proc, out_buf, _BoundedBuffer(), False, 5.0) is False
    elapsed = time.monotonic() - started
    release.set()
    assert killed == [proc]
    assert elapsed < 2.5
    assert "inicio" in out_buf.text()


_EOF = object()


class _FakeWinPtyProcess:

    spawn_calls: list = []
    instances: list = []
    spawn_error: Exception | None = None
    echo: bool = True
    next_pid: int = 12345

    @classmethod
    def reset(cls) -> None:
        cls.spawn_calls = []
        cls.instances = []
        cls.spawn_error = None
        cls.echo = True
        cls.next_pid = 12345

    @classmethod
    def spawn(cls, argv, **kwargs):
        if cls.spawn_error is not None:
            raise cls.spawn_error
        instance = cls(argv, kwargs)
        cls.instances.append(instance)
        cls.spawn_calls.append((list(argv), dict(kwargs)))
        return instance

    def __init__(self, argv, kwargs) -> None:
        self.argv = list(argv)
        self.kwargs = dict(kwargs)
        self._queue: queue.Queue = queue.Queue()
        self.alive = True
        self._read_stopped = False
        self.writes: list[str] = []
        self.resizes: list[tuple[int, int]] = []
        self.terminate_calls: list[bool] = []
        self.close_calls: list[bool] = []
        self.write_error: Exception | None = None
        self._pid = type(self).next_pid
        type(self).next_pid += 1

    @property
    def pid(self) -> int:
        return self._pid

    def enqueue(self, item) -> None:
        self._queue.put(item)

    def read(self, size=1024):
        while True:
            if self._read_stopped:
                raise EOFError
            try:
                item = self._queue.get(timeout=0.02)
            except queue.Empty:
                if not self.alive:
                    raise EOFError
                continue
            if item is _EOF:
                raise EOFError
            return item

    def write(self, text):
        if self.write_error is not None:
            raise self.write_error
        self.writes.append(text)
        if type(self).echo:
            self._queue.put("ECHO[" + text + "]")

    def setwinsize(self, rows, cols):
        self.resizes.append((int(rows), int(cols)))

    def isalive(self):
        return self.alive

    def terminate(self, force=False):
        self.terminate_calls.append(bool(force))
        self.alive = False
        self._read_stopped = True

    def close(self, force=False):
        self.close_calls.append(bool(force))
        self.alive = False
        self._read_stopped = True


def _patch_terminal_platform(monkeypatch):
    killed: list[int] = []

    def kill_tree(pid):
        killed.append(pid)
        return False

    fake_plat = SimpleNamespace(
        is_windows=lambda: True,
        creation_flags_no_window=lambda: 0x08000000,
        creation_flags_new_console=lambda: 0x00000010,
        kill_process_tree=kill_tree,
        killed=killed,
    )
    monkeypatch.setattr(terminal_ws, "plat", fake_plat)
    return fake_plat


class _TerminalFakeDocker:
    def __init__(self, *, running: bool = True, error: DockerError | None = None):
        self.running = running
        self.error = error
        self.inspected: list[str] = []

    def inspect_container(self, name: str):
        self.inspected.append(name)
        if self.error is not None:
            raise self.error
        status = "running" if self.running else "exited"
        return {
            "Name": "/" + name,
            "Id": "cid-123",
            "State": {"Running": self.running, "Status": status, "Paused": False},
        }


def _prepare_windows_terminal_app(
    monkeypatch,
    *,
    running: bool = True,
    docker_error: DockerError | None = None,
    terminal: TerminalConfig | None = None,
):
    fake_docker = _TerminalFakeDocker(running=running, error=docker_error)
    terminal = terminal or TerminalConfig(
        shell="/bin/bash", env={"FOO": "bar"}, working_dir="/app", init_commands=[]
    )
    monkeypatch.setattr(terminal_ws, "docker", fake_docker)
    monkeypatch.setattr(terminal_ws.profiles, "get", lambda name: None)
    monkeypatch.setattr(terminal_ws.settings_store, "load", lambda: AppSettings())
    monkeypatch.setattr(
        terminal_ws.profiles,
        "resolved_terminal",
        lambda name, settings, profile=None: (terminal, False),
    )

    async def fake_choose_shell(name, preferred):
        return (preferred or "/bin/bash"), ""

    monkeypatch.setattr(terminal_ws, "_choose_shell", fake_choose_shell)
    fake_plat = _patch_terminal_platform(monkeypatch)
    _FakeWinPtyProcess.reset()
    monkeypatch.setattr(terminal_ws, "_load_winpty", lambda: _FakeWinPtyProcess)
    return create_app(), fake_docker, fake_plat


def _ws_headers(host="localhost", origin=None, cookie=None):
    headers = {"host": host}
    headers["origin"] = origin if origin is not None else f"http://{host}"
    if cookie:
        headers["cookie"] = cookie
    return headers


def _receive_until_close(ws, limit: int = 300):
    chunks: list[bytes] = []
    for _ in range(limit):
        message = ws.receive()
        if message.get("type") == "websocket.close":
            return b"".join(chunks), message.get("code")
        if message.get("type") == "websocket.send":
            if message.get("bytes"):
                chunks.append(message["bytes"])
            if message.get("text"):
                chunks.append(message["text"].encode("utf-8"))
        else:
            return b"".join(chunks), None
    raise AssertionError("WebSocket não fechou dentro do limite de mensagens")


def _receive_until(ws, marker: bytes, limit: int = 400) -> bytes:
    data = bytearray()
    for _ in range(limit):
        message = ws.receive()
        assert message.get("type") != "websocket.close", (
            f"WebSocket fechou antes de receber {marker!r}: {message} / {bytes(data)!r}"
        )
        if message.get("bytes"):
            data.extend(message["bytes"])
        elif message.get("text"):
            data.extend(message["text"].encode("utf-8"))
        if marker in data:
            return bytes(data)
    raise AssertionError(f"marcador {marker!r} não chegou; recebido: {bytes(data)!r}")


def _login_cookie(client: TestClient, user: str = "ana", password: str = "senha"):
    response = client.post(
        "/api/auth/login",
        data={"usuario": user, "senha": password},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    cookie_pair = response.headers["set-cookie"].split(";", 1)[0]
    assert cookie_pair.startswith("dockpilot_session=")
    return cookie_pair, cookie_pair.split("=", 1)[1]


def test_load_winpty_success_and_missing(monkeypatch):
    import types

    class FakePtyProcess:
        pass

    module = types.ModuleType("winpty")
    module.PtyProcess = FakePtyProcess
    monkeypatch.setitem(sys.modules, "winpty", module)
    assert terminal_ws._load_winpty() is FakePtyProcess

    monkeypatch.setitem(sys.modules, "winpty", None)
    with pytest.raises(RuntimeError, match="pywinpty não está instalado"):
        terminal_ws._load_winpty()


def test_probe_windows_uses_creationflags_and_handles_errors(monkeypatch):
    fake_plat = SimpleNamespace(
        is_windows=lambda: True,
        creation_flags_no_window=lambda: 0x08000000,
    )
    monkeypatch.setattr(terminal_ws, "plat", fake_plat)
    captured: dict = {}
    outcome: dict = {"mode": "success", "proc": None}

    class FakeProc:
        def __init__(self, *, out=b"ok", err=b"erro", rc=0, hang=False,
                     kill_error=None, wait_error=None):
            self.out = out
            self.err = err
            self.rc = rc
            self.hang = hang
            self.kill_error = kill_error
            self.wait_error = wait_error
            self.returncode = None
            self.kill_calls = 0
            self.wait_calls = 0

        async def communicate(self):
            if self.hang:
                await asyncio.Event().wait()
            self.returncode = self.rc
            return self.out, self.err

        def kill(self):
            self.kill_calls += 1
            if self.kill_error is not None:
                raise self.kill_error

        async def wait(self):
            self.wait_calls += 1
            if self.wait_error is not None:
                raise self.wait_error
            return 0

    async def fake_create(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        if outcome["mode"] == "file_not_found":
            raise FileNotFoundError
        if outcome["mode"] == "os_error":
            raise OSError("falhou")
        return outcome["proc"]

    monkeypatch.setattr(terminal_ws.asyncio, "create_subprocess_exec", fake_create)

    outcome["proc"] = FakeProc()
    assert asyncio.run(terminal_ws._probe(["version"], timeout=1)) == (0, "ok", "erro")
    assert captured["args"] == (config.DOCKER_BIN, "version")
    kwargs = captured["kwargs"]
    assert kwargs["creationflags"] == 0x08000000
    assert "start_new_session" not in kwargs
    assert kwargs["stdin"] is asyncio.subprocess.DEVNULL
    assert kwargs["stdout"] is asyncio.subprocess.PIPE
    assert kwargs["stderr"] is asyncio.subprocess.PIPE
    assert isinstance(kwargs["env"], dict)

    outcome["proc"] = FakeProc(out=b"ok\xff", err=b"", rc=2)
    code, out, err = asyncio.run(terminal_ws._probe(["exec", "web", "true"]))
    assert (code, out, err) == (2, "ok\ufffd", "")
    assert captured["args"] == (config.DOCKER_BIN, "exec", "web", "true")

    outcome["mode"] = "file_not_found"
    assert asyncio.run(terminal_ws._probe(["version"])) == (
        127,
        "",
        "Docker CLI não encontrado.",
    )

    outcome["mode"] = "os_error"
    assert asyncio.run(terminal_ws._probe(["version"])) == (
        126,
        "",
        "Falha ao executar o Docker CLI.",
    )

    outcome["mode"] = "success"
    proc = FakeProc(hang=True)
    outcome["proc"] = proc
    assert asyncio.run(terminal_ws._probe(["sleep"], timeout=0.05)) == (
        124,
        "",
        "Tempo esgotado.",
    )
    assert proc.kill_calls == 1 and proc.wait_calls == 1

    proc = FakeProc(hang=True, kill_error=ProcessLookupError(), wait_error=RuntimeError("x"))
    outcome["proc"] = proc
    assert asyncio.run(terminal_ws._probe(["sleep"], timeout=0.05)) == (
        124,
        "",
        "Tempo esgotado.",
    )
    assert proc.kill_calls == 1 and proc.wait_calls == 1

    proc = FakeProc(hang=True, kill_error=OSError("negado"))
    outcome["proc"] = proc
    assert asyncio.run(terminal_ws._probe(["sleep"], timeout=0.05))[0] == 124
    assert proc.kill_calls == 1


def test_cleanup_windows_session_force_fallback_and_exceptions(monkeypatch):
    fake_plat = _patch_terminal_platform(monkeypatch)

    class Proc:
        def __init__(self, *, alive=True, terminate_error=None, close_error=None,
                     isalive_error=None, pid_error=None):
            self.alive = alive
            self.terminate_error = terminate_error
            self.close_error = close_error
            self.isalive_error = isalive_error
            self.pid_error = pid_error
            self.terminate_calls = []
            self.close_calls = []

        def isalive(self):
            if self.isalive_error is not None:
                raise self.isalive_error
            return self.alive

        def terminate(self, force=False):
            self.terminate_calls.append(force)
            if self.terminate_error is not None:
                raise self.terminate_error
            self.alive = False

        def close(self, force=False):
            self.close_calls.append(force)
            if self.close_error is not None:
                raise self.close_error

        @property
        def pid(self):
            if self.pid_error is not None:
                raise self.pid_error
            return 4321

    proc = Proc(alive=True)
    terminal_ws._cleanup_windows_session(proc)
    assert proc.terminate_calls == [True]
    assert proc.close_calls == [True]
    assert fake_plat.killed == []

    stuck = Proc(alive=True)
    stuck.close = lambda force=False: stuck.close_calls.append(force)
    stuck.terminate = lambda force=False: stuck.terminate_calls.append(force)
    terminal_ws._cleanup_windows_session(stuck)
    assert fake_plat.killed == [4321]

    fake_plat.killed.clear()
    errors = Proc(terminate_error=OSError("t"), close_error=OSError("c"), alive=True)
    errors.terminate = lambda force=False: (errors.terminate_calls.append(force), (_ for _ in ()).throw(OSError("t")))
    errors.close = lambda force=False: (errors.close_calls.append(force), (_ for _ in ()).throw(OSError("c")))
    terminal_ws._cleanup_windows_session(errors)
    assert errors.terminate_calls == [True]
    assert errors.close_calls == [True]
    assert fake_plat.killed == [4321]

    fake_plat.killed.clear()
    raising = Proc(isalive_error=RuntimeError("isalive"), close_error=OSError("c"))
    terminal_ws._cleanup_windows_session(raising)
    assert raising.terminate_calls == []
    assert raising.close_calls == [True]

    pid_raising = Proc(alive=True, pid_error=RuntimeError("pid"))
    pid_raising.terminate = lambda force=False: pid_raising.terminate_calls.append(force)
    pid_raising.close = lambda force=False: pid_raising.close_calls.append(force)
    monkeypatch.setattr(
        terminal_ws.plat,
        "kill_process_tree",
        lambda pid: (_ for _ in ()).throw(OSError("kill falhou")),
    )
    terminal_ws._cleanup_windows_session(pid_raising)


def test_windows_terminal_ws_echo_resize_ping_utf8_and_cleanup(monkeypatch):
    app, fake_docker, fake_plat = _prepare_windows_terminal_app(monkeypatch)
    with TestClient(app, base_url="http://localhost") as client:
        headers = _ws_headers()
        with client.websocket_connect(
            "/api/containers/web/terminal/ws?cols=120&rows=40", headers=headers
        ) as ws:
            banner = ws.receive()
            assert banner["type"] == "websocket.send"
            assert b"DockPilot" in banner["bytes"]
            assert b"(/bin/bash)" in banner["bytes"]
            assert terminal_ws.terminal_sessions.active == 1
            assert fake_docker.inspected == ["web"]

            assert len(_FakeWinPtyProcess.instances) == 1
            proc = _FakeWinPtyProcess.instances[0]
            assert proc.argv == [
                config.DOCKER_BIN,
                "exec",
                "-it",
                "-e",
                "TERM=xterm-256color",
                "-e",
                "COLORTERM=truecolor",
                "-e",
                "FOO=bar",
                "-w",
                "/app",
                "web",
                "/bin/bash",
            ]
            assert proc.kwargs["cwd"] == str(config.BASE_DIR)
            assert proc.kwargs["dimensions"] == (40, 120)
            spawn_env = proc.kwargs["env"]
            assert spawn_env["TERM"] == "xterm-256color"
            assert spawn_env["COLORTERM"] == "truecolor"
            assert not any(key.startswith("DOCKPILOT_AUTH") for key in spawn_env)

            ws.send_bytes(b"echo MARK-123\n")
            assert b"ECHO[echo MARK-123\n]" in _receive_until(ws, b"MARK-123")
            assert "echo MARK-123\n" in proc.writes

            ws.send_text(json.dumps({"type": "input", "data": "echo JSON-789\n"}))
            assert b"JSON-789" in _receive_until(ws, b"JSON-789")
            assert "echo JSON-789\n" in proc.writes

            ws.send_text("echo TEXTO-555\n")
            assert b"TEXTO-555" in _receive_until(ws, b"TEXTO-555")
            assert "echo TEXTO-555\n" in proc.writes

            proc.writes.clear()
            ws.send_bytes(b"caf\xc3")
            ws.send_bytes(b"\xa9\n")
            assert b"ECHO[caf]" in _receive_until(ws, b"ECHO[caf]")
            assert b"ECHO[\xc3\xa9\n]" in _receive_until(ws, b"ECHO[\xc3\xa9\n]")
            assert proc.writes == ["caf", "é\n"]

            ws.send_text("[]")
            ws.send_text(json.dumps({"type": "desconhecido"}))
            ws.send_text(json.dumps({"type": "input", "data": ""}))
            ws.send_text(json.dumps({"type": "resize", "rows": 50, "cols": 140}))

            def wait_for(predicate, timeout=3.0):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    if predicate():
                        return True
                    time.sleep(0.01)
                return predicate()

            assert wait_for(lambda: (50, 140) in proc.resizes)
            ws.send_text(json.dumps({"type": "resize", "rows": "abc", "cols": None}))
            ws.send_text(json.dumps({"type": "resize", "rows": 9999, "cols": 1}))
            assert wait_for(lambda: (500, 2) in proc.resizes)

            ws.send_text(json.dumps({"type": "ping"}))
            got_ping = False
            for _ in range(80):
                message = ws.receive()
                assert message.get("type") != "websocket.close"
                if message.get("type") == "websocket.send" and message.get("bytes") == b"":
                    got_ping = True
                    break
            assert got_ping
            assert terminal_ws.terminal_sessions.active == 1

        deadline = time.monotonic() + 3
        while terminal_ws.terminal_sessions.active and time.monotonic() < deadline:
            time.sleep(0.02)
        assert terminal_ws.terminal_sessions.active == 0
        assert wait_for(lambda: bool(proc.close_calls), timeout=2.0)
        assert proc.terminate_calls == [True]
        assert proc.close_calls == [True]
        assert fake_plat.killed == []


def test_windows_terminal_ws_cleanup_survives_testclient_cancel(monkeypatch):
    app, fake_docker, fake_plat = _prepare_windows_terminal_app(monkeypatch)
    cleanup_started = threading.Event()
    release_cleanup = threading.Event()
    real_cleanup = terminal_ws._cleanup_windows_session

    def slow_cleanup(proc):
        cleanup_started.set()
        assert release_cleanup.wait(3.0)
        real_cleanup(proc)

    monkeypatch.setattr(terminal_ws, "_cleanup_windows_session", slow_cleanup)

    def release_later():
        assert cleanup_started.wait(3.0)
        time.sleep(0.1)
        release_cleanup.set()

    releaser = threading.Thread(target=release_later, daemon=True)
    releaser.start()
    with TestClient(app, base_url="http://localhost") as client:
        headers = _ws_headers()
        with client.websocket_connect(
            "/api/containers/web/terminal/ws?cols=120&rows=40", headers=headers
        ) as ws:
            banner = ws.receive()
            assert banner["type"] == "websocket.send"
            assert b"DockPilot" in banner["bytes"]
        assert cleanup_started.is_set()
        proc = _FakeWinPtyProcess.instances[0]
        assert proc.terminate_calls == [True]
        assert proc.close_calls == [True]
        assert terminal_ws.terminal_sessions.active == 0
    releaser.join(3.0)
    assert not releaser.is_alive()


def test_windows_terminal_ws_init_commands_are_sent(monkeypatch):
    terminal = TerminalConfig(
        shell="/bin/sh",
        env={},
        working_dir=None,
        init_commands=["export A=1", "cd /tmp"],
        run_init=True,
    )
    app, _, _ = _prepare_windows_terminal_app(monkeypatch, terminal=terminal)
    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            banner = ws.receive()
            assert b"(/bin/sh)" in banner["bytes"]
            proc = _FakeWinPtyProcess.instances[0]
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and "export A=1\ncd /tmp\n" not in proc.writes:
                time.sleep(0.02)
            assert "export A=1\ncd /tmp\n" in proc.writes
            assert proc.kwargs["dimensions"] == (30, 100)
        deadline = time.monotonic() + 3
        while terminal_ws.terminal_sessions.active and time.monotonic() < deadline:
            time.sleep(0.02)
        assert terminal_ws.terminal_sessions.active == 0


def test_windows_terminal_ws_auth_revocation_and_invalid_cookie(monkeypatch):
    monkeypatch.setenv("DOCKPILOT_AUTH", "ana:senha")
    app, _, fake_plat = _prepare_windows_terminal_app(monkeypatch)
    with TestClient(app, base_url="http://localhost") as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            data, close_code = _receive_until_close(ws)
        assert close_code == 4401
        assert _FakeWinPtyProcess.instances == []
        assert terminal_ws.terminal_sessions.active == 0

        cookie_pair, token = _login_cookie(client)
        assert app.state.auth.verify_token(token) is True
        sid = app.state.auth.session_id_from_token(token)
        assert sid

        headers = _ws_headers(cookie=cookie_pair)
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=headers
        ) as ws:
            banner = ws.receive()
            assert banner["type"] == "websocket.send"
            assert terminal_ws.terminal_sessions.active == 1
            proc = _FakeWinPtyProcess.instances[0]

            start = time.monotonic()
            assert app.state.auth.revoke_session(sid) is True
            _, close_code = _receive_until_close(ws)
            assert close_code == 4401
            assert time.monotonic() - start < 3

        deadline = time.monotonic() + 3
        while terminal_ws.terminal_sessions.active and time.monotonic() < deadline:
            time.sleep(0.02)
        assert terminal_ws.terminal_sessions.active == 0
        assert app.state.auth.listeners == []
        assert proc.terminate_calls == [True]
        assert proc.close_calls == [True]
        assert fake_plat.killed == []


def test_windows_terminal_ws_errors_before_spawn(monkeypatch):
    app, _, _ = _prepare_windows_terminal_app(monkeypatch)
    monkeypatch.setattr(
        terminal_ws,
        "_load_winpty",
        lambda: (_ for _ in ()).throw(RuntimeError("pywinpty não está instalado.")),
    )
    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            data, close_code = _receive_until_close(ws)
        assert close_code == 4500
        assert b"pywinpty" in data
        assert terminal_ws.terminal_sessions.active == 0

    app, _, _ = _prepare_windows_terminal_app(monkeypatch)
    _FakeWinPtyProcess.spawn_error = OSError("spawn falhou")
    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            data, close_code = _receive_until_close(ws)
        assert close_code == 4500
        assert b"N\xc3\xa3o foi poss\xc3\xadvel iniciar o terminal" in data
        assert _FakeWinPtyProcess.instances == []
        assert terminal_ws.terminal_sessions.active == 0

    app, _, _ = _prepare_windows_terminal_app(monkeypatch, running=False)
    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            data, close_code = _receive_until_close(ws)
        assert close_code == 4409
        assert b"n\xc3\xa3o est\xc3\xa1 em execu\xc3\xa7\xc3\xa3o" in data
        assert _FakeWinPtyProcess.instances == []

    app, _, _ = _prepare_windows_terminal_app(
        monkeypatch, docker_error=DockerError("Container não encontrado.", status_code=404)
    )
    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            data, close_code = _receive_until_close(ws)
        assert close_code == 4404
        assert "Container não encontrado".encode() in data

    app, _, _ = _prepare_windows_terminal_app(
        monkeypatch,
        docker_error=DockerError("Docker indisponível.", status_code=503, details="segredo"),
    )
    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            data, close_code = _receive_until_close(ws)
        assert close_code == 4500
        assert b"Docker indispon" in data and b"segredo" not in data


def test_windows_terminal_ws_eof_closes_1000(monkeypatch):
    app, _, fake_plat = _prepare_windows_terminal_app(monkeypatch)
    _FakeWinPtyProcess.echo = False
    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            banner = ws.receive()
            assert banner["type"] == "websocket.send"
            proc = _FakeWinPtyProcess.instances[0]
            proc.enqueue("SAIDA-FINAL")
            proc.enqueue(_EOF)
            data, close_code = _receive_until_close(ws)
            assert close_code == 1000
            assert b"SAIDA-FINAL" in data
        deadline = time.monotonic() + 3
        while terminal_ws.terminal_sessions.active and time.monotonic() < deadline:
            time.sleep(0.02)
        assert terminal_ws.terminal_sessions.active == 0
        assert proc.terminate_calls == [True]
        assert proc.close_calls == [True]
        assert fake_plat.killed == []


@pytest.mark.parametrize("kind", ["bytes", "text"])
def test_windows_terminal_oversized_frame_closes_1009(monkeypatch, kind):
    app, _, _ = _prepare_windows_terminal_app(monkeypatch)
    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            banner = ws.receive()
            assert banner["type"] == "websocket.send"
            proc = _FakeWinPtyProcess.instances[0]
            oversized = "x" * (terminal_ws.MAX_FRAME_BYTES + 1)
            if kind == "bytes":
                ws.send_bytes(oversized.encode("utf-8"))
            else:
                ws.send_text(oversized)
            _, close_code = _receive_until_close(ws)
            assert close_code == 1009
        deadline = time.monotonic() + 3
        while terminal_ws.terminal_sessions.active and time.monotonic() < deadline:
            time.sleep(0.02)
        assert terminal_ws.terminal_sessions.active == 0
        assert proc.close_calls == [True]


def test_windows_terminal_idle_timeout_returns_4408(monkeypatch):
    monkeypatch.setattr(terminal_ws, "IDLE_TIMEOUT", 0.25)
    monkeypatch.setattr(terminal_ws, "AUTH_RECHECK_INTERVAL", 0.03)
    app, _, _ = _prepare_windows_terminal_app(monkeypatch)
    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            banner = ws.receive()
            assert banner["type"] == "websocket.send"
            proc = _FakeWinPtyProcess.instances[0]
            start = time.monotonic()
            _, close_code = _receive_until_close(ws)
            elapsed = time.monotonic() - start
            assert close_code == 4408
            assert 0.15 <= elapsed < 5
        deadline = time.monotonic() + 3
        while terminal_ws.terminal_sessions.active and time.monotonic() < deadline:
            time.sleep(0.02)
        assert terminal_ws.terminal_sessions.active == 0
        assert proc.close_calls == [True]


def test_windows_terminal_banner_failure_cleans_up(monkeypatch):
    fake_plat = _patch_terminal_platform(monkeypatch)
    _FakeWinPtyProcess.reset()
    monkeypatch.setattr(terminal_ws, "_load_winpty", lambda: _FakeWinPtyProcess)

    class SendFailWebSocket:
        def __init__(self):
            from starlette.websockets import WebSocketState

            self.client_state = WebSocketState.CONNECTED

        async def send_bytes(self, data):
            raise RuntimeError("conexão caiu")

        async def close(self, code=1000):
            pass

    async def run():
        await terminal_ws._handle_windows_session(
            SendFailWebSocket(),
            name="web",
            exec_args=["docker", "exec", "web", "/bin/sh"],
            shell_env={"TERM": "xterm-256color"},
            banner=b"banner",
            terminal=TerminalConfig(shell="/bin/sh", init_commands=[]),
            rows=24,
            cols=80,
            auth_cfg=None,
            auth_sid=None,
            auth_token=None,
            revoked=asyncio.Event(),
            loop=asyncio.get_running_loop(),
        )

    asyncio.run(run())
    assert len(_FakeWinPtyProcess.instances) == 1
    proc = _FakeWinPtyProcess.instances[0]
    assert proc.terminate_calls == [True]
    assert proc.close_calls == [True]
    assert fake_plat.killed == []


def test_windows_terminal_write_failure_is_ignored(monkeypatch):
    app, _, _ = _prepare_windows_terminal_app(monkeypatch)
    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            banner = ws.receive()
            assert banner["type"] == "websocket.send"
            proc = _FakeWinPtyProcess.instances[0]
            proc.write_error = OSError("pipe quebrado")
            ws.send_bytes(b"comando\n")
            ws.send_text(json.dumps({"type": "input", "data": "outro\n"}))
            ws.send_text(json.dumps({"type": "ping"}))
            got_ping = False
            for _ in range(50):
                message = ws.receive()
                assert message.get("type") != "websocket.close"
                if message.get("type") == "websocket.send" and message.get("bytes") == b"":
                    got_ping = True
                    break
            assert got_ping
        deadline = time.monotonic() + 3
        while terminal_ws.terminal_sessions.active and time.monotonic() < deadline:
            time.sleep(0.02)
        assert terminal_ws.terminal_sessions.active == 0
        assert proc.close_calls == [True]


class _FakeTunnelProc:
    def __init__(self, pid=4321, lines=(), poll_result=None):
        self.pid = pid
        self.stdout = iter(lines)
        self.poll_result = poll_result
        self.returncode = poll_result
        self.terminate_calls = 0
        self.kill_calls = 0
        self.wait_timeouts = []
        self.wait_effects = []
        self.terminate_error = None
        self.kill_error = None

    def poll(self):
        return self.poll_result

    def wait(self, timeout=None):
        self.wait_timeouts.append(timeout)
        if self.wait_effects:
            effect = self.wait_effects.pop(0)
            if effect == "timeout":
                raise subprocess.TimeoutExpired(["cloudflared"], timeout)
            if isinstance(effect, Exception):
                raise effect
        if self.poll_result is None:
            self.poll_result = 0
        return self.poll_result

    def terminate(self):
        self.terminate_calls += 1
        if self.terminate_error is not None:
            raise self.terminate_error
        self.poll_result = 0

    def kill(self):
        self.kill_calls += 1
        if self.kill_error is not None:
            raise self.kill_error
        self.poll_result = -9


def _patch_tunnel_windows(
    monkeypatch,
    *,
    job=0xABC,
    create_error=None,
    assign_ok=True,
    popen_error=None,
    popen_proc=None,
):
    state = {
        "created": 0,
        "assigned": [],
        "closed": [],
        "popen": [],
        "job": job,
    }
    monkeypatch.setattr(tunnel.plat, "is_windows", lambda: True)
    monkeypatch.setattr(
        tunnel.plat, "creation_flags_no_window", lambda: tunnel.plat.CREATE_NO_WINDOW
    )

    def create_job():
        state["created"] += 1
        if create_error is not None:
            raise create_error
        return job

    def assign(job_handle, proc):
        state["assigned"].append((job_handle, proc))
        return assign_ok

    def close(handle):
        state["closed"].append(handle)

    monkeypatch.setattr(tunnel.plat, "create_kill_on_job_close", create_job)
    monkeypatch.setattr(tunnel.plat, "assign_process_to_job", assign)
    monkeypatch.setattr(tunnel.plat, "close_handle", close)

    def fake_popen(command, **kwargs):
        state["popen"].append((list(command), kwargs))
        if popen_error is not None:
            raise popen_error
        return popen_proc if popen_proc is not None else _FakeTunnelProc(poll_result=0)

    monkeypatch.setattr(tunnel.subprocess, "Popen", fake_popen)
    return state


def test_cloudflared_asset_mapping_windows_and_official_hashes():
    assert tunnel._asset_for("Windows", "AMD64") == "cloudflared-windows-amd64.exe"
    assert tunnel._asset_for("windows", "x86_64") == "cloudflared-windows-amd64.exe"
    assert tunnel._asset_for("Windows", "ARM64") == "cloudflared-windows-amd64.exe"
    for machine in ("x86", "i386", "i686"):
        assert tunnel._asset_for("Windows", machine) == "cloudflared-windows-386.exe"
    assert tunnel._asset_for("Windows", "mips") is None
    assert (
        tunnel.SHA256_BY_ASSET["cloudflared-windows-amd64.exe"]
        == "6957105acaf646bd45a85f651057bde93738a7124dc41d6324f8abfe530a7264"
    )
    assert (
        tunnel.SHA256_BY_ASSET["cloudflared-windows-386.exe"]
        == "017709a6d7e6bebb1e6691a0e856002a78ba1431531a31495ce85a04c69305b1"
    )


def test_ensure_cloudflared_windows_override_skips_exec_check(tmp_path, monkeypatch):
    monkeypatch.setattr(tunnel.plat, "is_windows", lambda: True)
    binary = tmp_path / "cloudflared.exe"
    binary.write_bytes(b"binario proprio")
    os.chmod(binary, 0o644)

    monkeypatch.setenv("DOCKPILOT_CLOUDFLARED_BIN", str(binary))
    monkeypatch.setattr(
        tunnel.os,
        "access",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("os.access no Windows")),
    )
    assert tunnel.ensure_cloudflared() == binary

    monkeypatch.setenv("DOCKPILOT_CLOUDFLARED_BIN", str(tmp_path / "sumiu.exe"))
    with pytest.raises(RuntimeError, match="não encontrado"):
        tunnel.ensure_cloudflared()


def test_ensure_cloudflared_windows_existing_exe_valid_and_invalid(tmp_path, monkeypatch):
    import hashlib

    payload = b"MZ" + b"\0" * (tunnel.MIN_BINARY_SIZE + 16)
    digest = hashlib.sha256(payload).hexdigest()
    tools = tmp_path / "tools"
    tools.mkdir()
    target = tools / "cloudflared.exe"
    target.write_bytes(payload)
    os.chmod(target, 0o644)

    monkeypatch.setattr(tunnel.plat, "is_windows", lambda: True)
    monkeypatch.setattr(tunnel, "TOOLS_DIR", tools)
    monkeypatch.setattr(tunnel.platform, "system", lambda: "Windows")
    monkeypatch.setattr(tunnel.platform, "machine", lambda: "AMD64")
    monkeypatch.setattr(
        tunnel,
        "SHA256_BY_ASSET",
        {"cloudflared-windows-amd64.exe": digest},
    )
    monkeypatch.setattr(
        tunnel.os,
        "chmod",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("chmod no Windows")),
    )
    monkeypatch.setattr(
        tunnel.os,
        "fchmod",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("fchmod no Windows")),
    )
    monkeypatch.setattr(
        tunnel.os,
        "access",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("access no Windows")),
    )
    assert tunnel.ensure_cloudflared() == target

    monkeypatch.setattr(
        tunnel,
        "SHA256_BY_ASSET",
        {"cloudflared-windows-amd64.exe": "0" * 64},
    )
    with pytest.raises(RuntimeError, match="falhou na verificação SHA-256"):
        tunnel.ensure_cloudflared()

    monkeypatch.setattr(
        tunnel,
        "SHA256_BY_ASSET",
        {"cloudflared-windows-amd64.exe": digest},
    )
    monkeypatch.setattr(tunnel.platform, "machine", lambda: "mips")
    with pytest.raises(RuntimeError, match="SHA-256 oficial cadastrado"):
        tunnel.ensure_cloudflared()

    target.unlink()
    target.mkdir()
    monkeypatch.setattr(tunnel.platform, "machine", lambda: "AMD64")
    with pytest.raises(RuntimeError, match="não é um arquivo"):
        tunnel.ensure_cloudflared()
    target.rmdir()


def test_ensure_cloudflared_windows_downloads_exe_without_chmod(tmp_path, monkeypatch):
    import hashlib

    payload = b"MZ" + b"\0" * (tunnel.MIN_BINARY_SIZE + 32)
    digest = hashlib.sha256(payload).hexdigest()
    tools = tmp_path / "tools"
    monkeypatch.setattr(tunnel.plat, "is_windows", lambda: True)
    monkeypatch.setattr(tunnel, "TOOLS_DIR", tools)
    monkeypatch.setattr(tunnel.platform, "system", lambda: "Windows")
    monkeypatch.setattr(tunnel.platform, "machine", lambda: "ARM64")
    monkeypatch.setattr(
        tunnel,
        "SHA256_BY_ASSET",
        {"cloudflared-windows-amd64.exe": digest},
    )
    chmod_calls = []
    monkeypatch.setattr(
        tunnel.os, "chmod", lambda *a, **k: chmod_calls.append(("chmod", a))
    )
    monkeypatch.setattr(
        tunnel.os, "fchmod", lambda *a, **k: chmod_calls.append(("fchmod", a))
    )
    access_calls = []
    monkeypatch.setattr(
        tunnel.os, "access", lambda *a, **k: access_calls.append(a) or True
    )
    requested = {}

    def fake_urlopen(req, timeout=None):
        requested["url"] = req.full_url
        requested["timeout"] = timeout
        requested["ua"] = req.get_header("User-agent")
        return io.BytesIO(payload)

    monkeypatch.setattr(tunnel.urllib.request, "urlopen", fake_urlopen)

    target = tunnel.ensure_cloudflared()
    assert target == tools / "cloudflared.exe"
    assert target.read_bytes() == payload
    assert chmod_calls == []
    assert access_calls == []
    assert [p.name for p in tools.iterdir()] == ["cloudflared.exe"]
    assert requested == {
        "url": f"{tunnel.RELEASE_BASE}/cloudflared-windows-amd64.exe",
        "timeout": 120,
        "ua": "DockPilot",
    }

    target.unlink()
    monkeypatch.setattr(
        tunnel,
        "SHA256_BY_ASSET",
        {"cloudflared-windows-amd64.exe": "f" * 64},
    )
    with pytest.raises(RuntimeError, match="Falha ao baixar o cloudflared") as excinfo:
        tunnel.ensure_cloudflared()
    assert "SHA-256 não corresponde" in str(excinfo.value)
    assert not target.exists()
    assert list(tools.iterdir()) == []

    small = b"MZ" + b"x" * 100
    small_digest = hashlib.sha256(small).hexdigest()
    monkeypatch.setattr(
        tunnel,
        "SHA256_BY_ASSET",
        {"cloudflared-windows-amd64.exe": small_digest},
    )
    monkeypatch.setattr(
        tunnel.urllib.request, "urlopen", lambda req, timeout=None: io.BytesIO(small)
    )
    with pytest.raises(RuntimeError, match="arquivo baixado inválido"):
        tunnel.ensure_cloudflared()
    assert not target.exists()
    assert list(tools.iterdir()) == []
    assert chmod_calls == []


def test_ensure_cloudflared_windows_unsupported_and_no_download(tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    monkeypatch.setattr(tunnel.plat, "is_windows", lambda: True)
    monkeypatch.setattr(tunnel, "TOOLS_DIR", tools)
    monkeypatch.setattr(tunnel.platform, "system", lambda: "Windows")
    monkeypatch.setattr(tunnel.platform, "machine", lambda: "mips")
    monkeypatch.setattr(
        tunnel.urllib.request,
        "urlopen",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("não deve baixar")),
    )
    target = tunnel.ensure_cloudflared(download=False)
    assert target == tools / "cloudflared.exe"
    assert not target.exists()
    with pytest.raises(RuntimeError, match="não é suportada") as excinfo:
        tunnel.ensure_cloudflared()
    assert "Windows mips" in str(excinfo.value)


def test_tunnel_process_start_windows_direct_command_and_job(monkeypatch):
    url_seen = threading.Event()
    urls = []
    proc = _FakeTunnelProc(
        pid=4321,
        lines=["INF | https://win-tunel.trycloudflare.com | ok\n"],
        poll_result=None,
    )
    state = _patch_tunnel_windows(monkeypatch, job=0xABC, popen_proc=proc)
    tp = tunnel.TunnelProcess(
        "C:\\tools\\cloudflared.exe",
        8765,
        target_host="127.0.0.1",
        on_url=lambda url: (urls.append(url), url_seen.set()),
    )
    assert tp.start() is tp
    assert state["created"] == 1
    assert state["popen"] and len(state["popen"]) == 1
    command, kwargs = state["popen"][0]
    assert command == [
        "C:\\tools\\cloudflared.exe",
        "tunnel",
        "--url",
        "http://127.0.0.1:8765",
        "--no-autoupdate",
    ]
    assert str(tunnel.LAUNCHER_PATH) not in command
    assert sys.executable not in command
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"] is subprocess.PIPE
    assert kwargs["stderr"] is subprocess.STDOUT
    assert kwargs["text"] is True
    assert kwargs["encoding"] == "utf-8"
    assert kwargs["errors"] == "replace"
    assert kwargs["bufsize"] == 1
    assert kwargs["creationflags"] == tunnel.plat.CREATE_NO_WINDOW
    assert "start_new_session" not in kwargs
    assert isinstance(kwargs["env"], dict)
    assert state["assigned"] == [(0xABC, proc)]
    assert tp._job == 0xABC
    assert tp.pid == 4321
    assert url_seen.wait(2.0)
    assert urls == ["https://win-tunel.trycloudflare.com"]
    assert tp.url == "https://win-tunel.trycloudflare.com"

    tp.stop()
    assert proc.terminate_calls == 1
    assert proc.wait_timeouts == [5]
    assert state["closed"] == [0xABC]
    assert tp.proc is None and tp._job is None

    tp.stop()
    assert proc.terminate_calls == 1
    assert state["closed"] == [0xABC]


def test_tunnel_process_start_windows_on_error_and_ipv6(monkeypatch):
    errors = []
    done = threading.Event()
    proc = _FakeTunnelProc(
        pid=99, lines=["falha ao conectar\n"], poll_result=1
    )
    state = _patch_tunnel_windows(monkeypatch, popen_proc=proc)
    tp = tunnel.TunnelProcess(
        "cloudflared.exe",
        9000,
        target_host="::1",
        on_error=lambda detail: (errors.append(detail), done.set()),
    )
    tp.start()
    assert state["popen"][0][0][3] == "http://[::1]:9000"
    assert done.wait(2.0)
    assert errors and "falha ao conectar" in errors[0]
    tp.stop()
    assert state["closed"] == [0xABC]


def test_tunnel_process_start_windows_job_failures_and_popen_error(monkeypatch):
    proc = _FakeTunnelProc(poll_result=0)
    state = _patch_tunnel_windows(monkeypatch, create_error=OSError("sem job"), popen_proc=proc)
    tp = tunnel.TunnelProcess("cloudflared.exe", 8765)
    assert tp.start() is tp
    assert tp._job is None
    assert state["created"] == 1
    assert state["assigned"] == []
    tp.stop()

    proc = _FakeTunnelProc(poll_result=0)
    state = _patch_tunnel_windows(monkeypatch, job=None, popen_proc=proc)
    tp = tunnel.TunnelProcess("cloudflared.exe", 8765)
    tp.start()
    assert tp._job is None and state["assigned"] == []
    tp.stop()

    proc = _FakeTunnelProc(poll_result=0)
    state = _patch_tunnel_windows(monkeypatch, job=0x555, assign_ok=False, popen_proc=proc)
    tp = tunnel.TunnelProcess("cloudflared.exe", 8765)
    tp.start()
    assert state["assigned"] == [(0x555, proc)]
    assert state["closed"] == [0x555]
    assert tp._job is None
    tp.stop()
    assert state["closed"] == [0x555]

    state = _patch_tunnel_windows(
        monkeypatch, job=0x777, popen_error=OSError("executável inválido")
    )
    tp = tunnel.TunnelProcess("C:\\ruim\\cloudflared.exe", 8765)
    with pytest.raises(RuntimeError) as excinfo:
        tp.start()
    message = str(excinfo.value)
    assert "Não foi possível executar o cloudflared" in message
    assert "C:\\ruim\\cloudflared.exe" in message
    assert "DOCKPILOT_CLOUDFLARED_BIN" in message
    assert state["closed"] == [0x777]
    assert tp.proc is None and tp._job is None and tp.thread is None

    state = _patch_tunnel_windows(
        monkeypatch, job=None, popen_error=OSError("falhou")
    )
    tp = tunnel.TunnelProcess("cloudflared.exe", 8765)
    with pytest.raises(RuntimeError):
        tp.start()
    assert state["closed"] == []


def test_tunnel_process_stop_windows_timeout_and_errors(monkeypatch):
    state = _patch_tunnel_windows(monkeypatch, job=0xABC)
    tp = tunnel.TunnelProcess("cloudflared.exe", 8765)

    finished = _FakeTunnelProc(poll_result=0)
    tp.proc = finished
    tp._job = 0x111
    tp.stop()
    assert finished.terminate_calls == 0
    assert finished.wait_timeouts == []
    assert state["closed"] == [0x111]
    assert tp.proc is None and tp._job is None

    running = _FakeTunnelProc(poll_result=None)
    tp.proc = running
    tp._job = 0x222
    tp.stop()
    assert running.terminate_calls == 1
    assert running.wait_timeouts == [5]
    assert state["closed"][-1] == 0x222

    slow = _FakeTunnelProc(poll_result=None)
    slow.wait_effects = ["timeout"]
    tp.proc = slow
    tp._job = 0x333
    tp.stop()
    assert slow.terminate_calls == 1
    assert slow.kill_calls == 1
    assert slow.wait_timeouts == [5, 3]
    assert state["closed"][-1] == 0x333

    stuck = _FakeTunnelProc(poll_result=None)
    stuck.wait_effects = ["timeout"]
    stuck.kill_error = RuntimeError("kill falhou")
    tp.proc = stuck
    tp._job = None
    clause = len(state["closed"])
    tp.stop()
    assert stuck.kill_calls == 1
    assert len(state["closed"]) == clause
    assert tp.proc is None

    broken = _FakeTunnelProc(poll_result=None)
    broken.terminate_error = RuntimeError("terminate falhou")
    tp.proc = broken
    tp._job = 0x444
    tp.stop()
    assert broken.kill_calls == 0
    assert broken.wait_timeouts == []
    assert state["closed"][-1] == 0x444


def _load_run_module():
    spec = importlib.util.spec_from_file_location("dockpilot_run_module", RUN_PY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeOS:
    def __init__(self, name="nt", env=None, chdir_error=None):
        self.name = name
        self.environ = dict(env or {})
        self.chdir_calls = []
        self.chdir_error = chdir_error

    def chdir(self, path):
        self.chdir_calls.append(str(path))
        if self.chdir_error is not None:
            raise self.chdir_error


class _FakeVersion(tuple):
    @property
    def major(self):
        return self[0]

    @property
    def minor(self):
        return self[1]

    @property
    def micro(self):
        return self[2]


class _FakeSys:
    def __init__(self, executable="/usr/bin/python3", version=(3, 11, 2)):
        self.executable = executable
        self.version_info = _FakeVersion(version)
        self.stderr = io.StringIO()
        self.stdout = io.StringIO()


class _FakeRunProc:
    def __init__(self, waits=None):
        self.waits = list(waits or [0])
        self.wait_calls = []
        self.terminate_calls = 0
        self.kill_calls = 0
        self.terminate_error = None
        self.kill_error = None

    def wait(self, timeout=None):
        self.wait_calls.append(timeout)
        if self.waits:
            item = self.waits.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return 0

    def terminate(self):
        self.terminate_calls += 1
        if self.terminate_error is not None:
            raise self.terminate_error

    def kill(self):
        self.kill_calls += 1
        if self.kill_error is not None:
            raise self.kill_error


class _FakeSubprocessModule:
    def __init__(self, run_handler=None, popen_handler=None):
        self.run_calls = []
        self.popen_calls = []
        self.run_handler = run_handler
        self.popen_handler = popen_handler
        self.DEVNULL = subprocess.DEVNULL
        self.SubprocessError = subprocess.SubprocessError
        self.TimeoutExpired = subprocess.TimeoutExpired

    def run(self, args, **kwargs):
        args = list(args)
        self.run_calls.append((args, kwargs))
        if self.run_handler is not None:
            return self.run_handler(args, kwargs)
        return SimpleNamespace(returncode=0)

    def Popen(self, args, **kwargs):
        args = list(args)
        self.popen_calls.append((args, kwargs))
        if self.popen_handler is not None:
            return self.popen_handler(args, kwargs)
        return _FakeRunProc([0])


def _prepare_run(
    monkeypatch,
    tmp_path,
    *,
    name="nt",
    env=None,
    sys_executable="/usr/bin/python3",
    version=(3, 11, 2),
    run_handler=None,
    popen_handler=None,
    chdir_error=None,
):
    module = _load_run_module()
    project = tmp_path / "proj"
    project.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(module, "PROJECT_DIR", project)
    fake_os = _FakeOS(name=name, env=env or {}, chdir_error=chdir_error)
    fake_sys = _FakeSys(executable=sys_executable, version=version)
    fake_subprocess = _FakeSubprocessModule(run_handler, popen_handler)
    monkeypatch.setattr(module, "os", fake_os)
    monkeypatch.setattr(module, "sys", fake_sys)
    monkeypatch.setattr(module, "subprocess", fake_subprocess)
    return module, project, fake_os, fake_sys, fake_subprocess


def test_run_venv_python_layouts_and_python_version_check(monkeypatch, tmp_path):
    module = _load_run_module()
    monkeypatch.setattr(module, "os", _FakeOS(name="nt"))
    assert module._venv_python(Path("v")) == Path("v") / "Scripts" / "python.exe"
    monkeypatch.setattr(module, "os", _FakeOS(name="posix"))
    assert module._venv_python(Path("v")) == Path("v") / "bin" / "python"

    fake_sys = _FakeSys(version=(3, 10, 9))
    monkeypatch.setattr(module, "sys", fake_sys)
    with pytest.raises(SystemExit) as excinfo:
        module._check_python_version()
    assert excinfo.value.code == 1
    stderr = fake_sys.stderr.getvalue()
    assert "Python 3.11 ou superior" in stderr
    assert "3.10" in stderr
    assert "python.org/downloads" in stderr

    fake_sys = _FakeSys(version=(3, 11, 0))
    monkeypatch.setattr(module, "sys", fake_sys)
    module._check_python_version()
    assert fake_sys.stderr.getvalue() == ""


def test_run_main_existing_venv_runs_app_and_propagates_code(monkeypatch, tmp_path):
    venv_python_ref = {}

    def run_handler(args, kwargs):
        return SimpleNamespace(returncode=0)

    def popen_handler(args, kwargs):
        return _FakeRunProc([7])

    module, project, fake_os, fake_sys, fake_sub = _prepare_run(
        monkeypatch, tmp_path, run_handler=run_handler, popen_handler=popen_handler
    )
    venv_python = project / ".venv" / "Scripts" / "python.exe"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("", encoding="utf-8")
    venv_python_ref["path"] = venv_python

    assert module.main(["--port", "9000"]) == 7
    assert fake_os.chdir_calls == [str(project)]
    assert len(fake_sub.run_calls) == 2
    for args, kwargs in fake_sub.run_calls:
        assert args == [str(venv_python), "-c", "import fastapi, uvicorn, pydantic"]
        assert kwargs["stdin"] is subprocess.DEVNULL
        assert kwargs["stdout"] is subprocess.DEVNULL
        assert kwargs["stderr"] is subprocess.DEVNULL
        assert kwargs["timeout"] == 30
        assert kwargs["check"] is False
    assert len(fake_sub.popen_calls) == 1
    pargs, pkwargs = fake_sub.popen_calls[0]
    assert pargs == [str(venv_python), str(project / "app.py"), "--port", "9000"]
    assert pkwargs == {"cwd": str(project)}


def test_run_main_posix_venv_relative_and_absolute_venv_dirs(monkeypatch, tmp_path):
    def run_handler(args, kwargs):
        return SimpleNamespace(returncode=0)

    module, project, _, _, fake_sub = _prepare_run(
        monkeypatch,
        tmp_path / "a",
        name="posix",
        env={"DOCKPILOT_VENV": "minha-venv"},
        run_handler=run_handler,
    )
    custom_python = project / "minha-venv" / "bin" / "python"
    custom_python.parent.mkdir(parents=True)
    custom_python.write_text("", encoding="utf-8")
    assert module.main([]) == 0
    assert fake_sub.popen_calls[0][0][0] == str(custom_python)

    abs_venv = tmp_path / "b" / "venv-abs"
    module, project, _, _, fake_sub = _prepare_run(
        monkeypatch,
        tmp_path / "b",
        name="nt",
        env={"DOCKPILOT_VENV": str(abs_venv)},
        run_handler=run_handler,
    )
    abs_python = abs_venv / "Scripts" / "python.exe"
    abs_python.parent.mkdir(parents=True, exist_ok=True)
    abs_python.write_text("", encoding="utf-8")
    assert module.main([]) == 0
    assert fake_sub.popen_calls[0][0][0] == str(abs_python)


def test_run_main_creates_venv_installs_hashed_deps_and_falls_back(monkeypatch, tmp_path):
    calls = []

    def run_handler(args, kwargs):
        calls.append(args)
        if args[1:] == ["-m", "venv", str(project / ".venv")]:
            venv_python = project / ".venv" / "Scripts" / "python.exe"
            venv_python.parent.mkdir(parents=True, exist_ok=True)
            venv_python.write_text("", encoding="utf-8")
            return SimpleNamespace(returncode=0)
        if len(args) > 1 and args[1] == "-c":
            return SimpleNamespace(returncode=0)
        if "-m" in args and "pip" in args:
            return SimpleNamespace(returncode=0)
        raise AssertionError(args)

    module, project, _, _, fake_sub = _prepare_run(
        monkeypatch,
        tmp_path / "a",
        env={"PYTHON": "C:\\Py311\\python.exe"},
        run_handler=run_handler,
    )
    first_check = {"done": False}

    def stateful_run(args, kwargs):
        if args[1:] == ["-c", "import fastapi, uvicorn, pydantic"]:
            if not first_check["done"]:
                first_check["done"] = True
                return SimpleNamespace(returncode=1)
            return SimpleNamespace(returncode=0)
        return run_handler(args, kwargs)

    fake_sub.run_handler = stateful_run
    assert module.main([]) == 0
    venv_python = project / ".venv" / "Scripts" / "python.exe"
    assert len(fake_sub.run_calls) == 4
    args_list = [args for args, _ in fake_sub.run_calls]
    assert args_list[0] == ["C:\\Py311\\python.exe", "-c", "import fastapi, uvicorn, pydantic"]
    assert args_list[1] == ["C:\\Py311\\python.exe", "-m", "venv", str(project / ".venv")]
    assert args_list[2] == [
        str(venv_python),
        "-m",
        "pip",
        "install",
        "--quiet",
        "--require-hashes",
        "-r",
        "requirements.txt",
    ]
    assert fake_sub.run_calls[2][1]["cwd"] == str(project)
    assert fake_sub.run_calls[2][1]["check"] is False
    assert args_list[3] == [str(venv_python), "-c", "import fastapi, uvicorn, pydantic"]
    assert fake_sub.popen_calls[0][0] == [str(venv_python), str(project / "app.py")]

    def fallback_run(args, kwargs):
        if args[0] == "C:\\Py311\\python.exe" and args[1] == "-c":
            return SimpleNamespace(returncode=0 if fallback_run.deps_ready else 1)
        if args[1:] == ["-m", "venv", str(project / ".venv")]:
            fallback_run.deps_ready = True
            return SimpleNamespace(returncode=1)
        raise AssertionError(args)

    fallback_run.deps_ready = False
    module, project, _, fake_sys, fake_sub = _prepare_run(
        monkeypatch,
        tmp_path / "b",
        env={"PYTHON": "C:\\Py311\\python.exe"},
        run_handler=fallback_run,
    )
    assert module.main([]) == 0
    assert not any("pip" in args for args, _ in fake_sub.run_calls)
    assert fake_sub.popen_calls[0][0][0] == "C:\\Py311\\python.exe"

    def fail_venv_run(args, kwargs):
        if args[1:] == ["-m", "venv", str(project / ".venv")]:
            raise OSError("venv indisponível")
        if args[1] == "-c":
            return SimpleNamespace(returncode=1)
        raise AssertionError(args)

    module, project, _, fake_sys, fake_sub = _prepare_run(
        monkeypatch,
        tmp_path / "c",
        run_handler=fail_venv_run,
    )
    assert module.main([]) == 1
    assert "Não foi possível criar a venv" in fake_sys.stderr.getvalue()
    assert "módulo venv" in fake_sys.stderr.getvalue()
    assert fake_sub.popen_calls == []


def test_run_main_pip_and_final_deps_failures(monkeypatch, tmp_path):
    def fail_pip(args, kwargs):
        if "-m" in args and "pip" in args:
            return SimpleNamespace(returncode=2)
        if args[1] == "-c":
            return SimpleNamespace(returncode=0 if fail_pip.after else 1)
        raise AssertionError(args)

    fail_pip.after = False
    module, project, _, fake_sys, fake_sub = _prepare_run(
        monkeypatch, tmp_path / "a", run_handler=fail_pip
    )
    venv_python = project / ".venv" / "Scripts" / "python.exe"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("", encoding="utf-8")
    assert module.main([]) == 1
    assert "Falha ao instalar as dependências Python" in fake_sys.stderr.getvalue()
    assert fake_sub.popen_calls == []

    def pip_os_error(args, kwargs):
        if "-m" in args and "pip" in args:
            raise OSError("pip quebrado")
        if args[1] == "-c":
            return SimpleNamespace(returncode=1)
        raise AssertionError(args)

    module, project, _, fake_sys, fake_sub = _prepare_run(
        monkeypatch, tmp_path / "b", run_handler=pip_os_error
    )
    venv_python = project / ".venv" / "Scripts" / "python.exe"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("", encoding="utf-8")
    assert module.main([]) == 1
    assert "Falha ao instalar as dependências Python" in fake_sys.stderr.getvalue()

    def still_missing(args, kwargs):
        if "-m" in args and "pip" in args:
            return SimpleNamespace(returncode=0)
        if args[1] == "-c":
            return SimpleNamespace(returncode=1)
        raise AssertionError(args)

    module, project, _, fake_sys, fake_sub = _prepare_run(
        monkeypatch,
        tmp_path / "c",
        env={"PYTHON": "C:\\Py311\\python.exe"},
        run_handler=still_missing,
    )
    venv_python = project / ".venv" / "Scripts" / "python.exe"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("", encoding="utf-8")
    assert module.main([]) == 1
    stderr = fake_sys.stderr.getvalue()
    assert "Dependências Python ausentes" in stderr
    assert "pip install --require-hashes -r requirements.txt" in stderr
    assert fake_sub.popen_calls == []


def test_run_main_skips_install_for_stop_and_help(monkeypatch, tmp_path):
    for index, arg in enumerate(("--stop", "-h", "--help")):
        def fail_run(args, kwargs):
            raise AssertionError("não deve chamar subprocess.run")

        module, project, fake_os, _, fake_sub = _prepare_run(
            monkeypatch,
            tmp_path / f"case-{index}",
            env={"PYTHON": "C:\\Py311\\python.exe"},
            run_handler=fail_run,
        )
        assert module.main([arg]) == 0
        assert fake_sub.run_calls == []
        assert fake_sub.popen_calls[0][0] == [
            "C:\\Py311\\python.exe",
            str(project / "app.py"),
            arg,
        ]
        assert fake_os.chdir_calls == [str(project)]


def test_run_main_chdir_error_popen_error_and_keyboard_interrupt(monkeypatch, tmp_path):
    def deps_ok(args, kwargs):
        return SimpleNamespace(returncode=0)

    module, project, fake_os, _, fake_sub = _prepare_run(
        monkeypatch,
        tmp_path / "a",
        run_handler=deps_ok,
        chdir_error=OSError("sem acesso"),
    )
    venv_python = project / ".venv" / "Scripts" / "python.exe"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("", encoding="utf-8")
    assert module.main([]) == 0
    assert fake_os.chdir_calls == [str(project)]

    def popen_error(args, kwargs):
        raise OSError("boom")

    module, project, _, fake_sys, fake_sub = _prepare_run(
        monkeypatch,
        tmp_path / "b",
        run_handler=deps_ok,
        popen_handler=popen_error,
    )
    venv_python = project / ".venv" / "Scripts" / "python.exe"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("", encoding="utf-8")
    assert module.main([]) == 1
    assert "Não foi possível iniciar o DockPilot: boom" in fake_sys.stderr.getvalue()

    procs = {}

    def popen_factory(waits):
        def handler(args, kwargs):
            proc = _FakeRunProc(waits)
            procs["last"] = proc
            return proc

        return handler

    for waits, expected in (
        ([KeyboardInterrupt(), 0], 0),
        ([KeyboardInterrupt(), 4], 4),
        ([KeyboardInterrupt(), None], 0),
    ):
        module, project, _, _, fake_sub = _prepare_run(
            monkeypatch,
            tmp_path / f"int-{len(procs)}-{expected}",
            run_handler=deps_ok,
            popen_handler=popen_factory(waits),
        )
        venv_python = project / ".venv" / "Scripts" / "python.exe"
        venv_python.parent.mkdir(parents=True)
        venv_python.write_text("", encoding="utf-8")
        assert module.main([]) == expected
        assert procs["last"].wait_calls == [None, 10]
        assert procs["last"].terminate_calls == 0

    module, project, _, _, fake_sub = _prepare_run(
        monkeypatch,
        tmp_path / "timeout",
        run_handler=deps_ok,
        popen_handler=popen_factory(
            [KeyboardInterrupt(), subprocess.TimeoutExpired(["x"], 10), 0]
        ),
    )
    venv_python = project / ".venv" / "Scripts" / "python.exe"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("", encoding="utf-8")
    assert module.main([]) == 0
    proc = procs["last"]
    assert proc.wait_calls == [None, 10, 5]
    assert proc.terminate_calls == 1 and proc.kill_calls == 0

    module, project, _, _, fake_sub = _prepare_run(
        monkeypatch,
        tmp_path / "timeout-kill",
        run_handler=deps_ok,
        popen_handler=popen_factory(
            [
                KeyboardInterrupt(),
                subprocess.TimeoutExpired(["x"], 10),
                subprocess.TimeoutExpired(["x"], 5),
            ]
        ),
    )
    venv_python = project / ".venv" / "Scripts" / "python.exe"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("", encoding="utf-8")
    assert module.main([]) == 0
    proc = procs["last"]
    assert proc.wait_calls == [None, 10, 5]
    assert proc.terminate_calls == 1

    module, project, _, _, fake_sub = _prepare_run(
        monkeypatch,
        tmp_path / "second-int",
        run_handler=deps_ok,
        popen_handler=popen_factory([KeyboardInterrupt(), KeyboardInterrupt()]),
    )
    venv_python = project / ".venv" / "Scripts" / "python.exe"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("", encoding="utf-8")
    assert module.main([]) == 0
    proc = procs["last"]
    assert proc.wait_calls == [None, 10]
    assert proc.terminate_calls == 1


def test_run_main_python_env_override_and_blank_fallback(monkeypatch, tmp_path):
    def deps_ok(args, kwargs):
        return SimpleNamespace(returncode=0)

    module, project, _, _, fake_sub = _prepare_run(
        monkeypatch,
        tmp_path / "a",
        env={"PYTHON": "C:\\Custom\\python.exe"},
        sys_executable="/usr/bin/python3",
        run_handler=deps_ok,
    )
    assert module.main([]) == 0
    assert fake_sub.popen_calls[0][0][0] == "C:\\Custom\\python.exe"
    assert fake_sub.run_calls[0][0][0] == "C:\\Custom\\python.exe"

    module, project, _, _, fake_sub = _prepare_run(
        monkeypatch,
        tmp_path / "b",
        env={"PYTHON": "   "},
        sys_executable="/usr/bin/python3",
        run_handler=deps_ok,
    )
    assert module.main([]) == 0
    assert fake_sub.popen_calls[0][0][0] == "/usr/bin/python3"


def test_windows_launcher_scripts_are_ascii_and_well_formed(tmp_path):
    import py_compile

    ps1 = RUN_PS1.read_bytes()
    ps1.decode("ascii")
    assert not ps1.startswith(b"\xef\xbb\xbf")
    ps1_text = ps1.decode("ascii")
    for token in (
        '$ErrorActionPreference = "Stop"',
        "Split-Path -Parent $MyInvocation.MyCommand.Path",
        "Get-Command py",
        '& py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"',
        '& python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"',
        "$LASTEXITCODE",
        "Get-Command python",
        'Join-Path $scriptDir "run.py"',
        "foreach ($arg in $args)",
        "& $pyExe @invokeArgs",
        "exit $LASTEXITCODE",
        "Python 3.11+ nao encontrado",
    ):
        assert token in ps1_text, token
    assert "run.sh" not in ps1_text

    bat = RUN_BAT.read_bytes()
    bat.decode("ascii")
    assert b"\r\n" in bat
    stripped = bat.replace(b"\r\n", b"")
    assert b"\n" not in stripped and b"\r" not in stripped, "run.bat deve usar apenas CRLF"
    bat_text = bat.decode("ascii")
    for token in (
        "@echo off",
        "setlocal",
        'cd /d "%~dp0"',
        "where py >nul 2>nul",
        'py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul',
        "if errorlevel 1 goto try_python",
        "py -3 run.py %*",
        "exit /b %errorlevel%",
        ":try_python",
        "where python >nul 2>nul",
        'python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul',
        "python run.py %*",
        ":no_python",
        "Python 3.11+ nao encontrado",
        "exit /b 1",
    ):
        assert token in bat_text, token
    assert "run.sh" not in bat_text

    assert RUN_SH.exists()
    if os.name != "nt":
        assert os.access(RUN_SH, os.X_OK)
        assert (os.stat(RUN_SH).st_mode & 0o111) != 0

    py_compile.compile(str(RUN_PY), cfile=str(tmp_path / "run.pyc"), doraise=True)
    py_compile.compile(str(PROJECT_ROOT / "app.py"), cfile=str(tmp_path / "app.pyc"), doraise=True)
    for relative in (
        "docker_admin/platform_compat.py",
        "docker_admin/docker_client.py",
        "docker_admin/tunnel.py",
        "docker_admin/api/terminal_ws.py",
        "docker_admin/api/containers.py",
    ):
        path = PROJECT_ROOT / relative
        compile(path.read_text(encoding="utf-8"), str(path), "exec")


def _prepare_host_terminal(monkeypatch, *, status="running", terminal=None, host_platform="windows"):
    running = status == "running"
    paused = status == "paused"
    inspect = {
        "Name": "/web",
        "Id": "cid-web",
        "State": {"Status": status, "Running": running, "Paused": paused},
    }
    terminal = terminal or TerminalConfig(shell="/bin/bash")
    monkeypatch.setattr(containers_api.docker, "inspect_container", lambda name: inspect)
    monkeypatch.setattr(containers_api.profiles, "get", lambda name: None)
    monkeypatch.setattr(containers_api.settings_store, "load", lambda: AppSettings())
    monkeypatch.setattr(
        containers_api.profiles,
        "resolved_terminal",
        lambda name, settings, profile=None: (terminal, False),
    )
    monkeypatch.setattr(containers_api.plat, "host_platform", lambda: host_platform)
    return inspect


def test_powershell_command_quotes_arguments_and_prefixes_quoted_program():
    assert containers_api._powershell_command(
        ["docker", "exec", "-it", "-e", "FOO=A B", "web", "/bin/bash"]
    ) == "docker exec -it -e 'FOO=A B' web /bin/bash"
    assert containers_api._powershell_command(
        ["docker", "exec", "web", "/bin/bash;evil"]
    ) == "docker exec web '/bin/bash;evil'"
    assert containers_api._powershell_command(
        ["docker", "exec", "-e", "NAME=O'Brien", "web", "/bin/sh"]
    ) == "docker exec -e 'NAME=O''Brien' web /bin/sh"
    assert containers_api._powershell_command(
        ["C:\\Program Files\\Docker\\Docker\\resources\\bin\\docker.exe", "exec", "web", "/bin/sh"]
    ) == "& 'C:\\Program Files\\Docker\\Docker\\resources\\bin\\docker.exe' exec web /bin/sh"
    assert containers_api._powershell_command(
        ["C:\\Docker\\docker.exe", "ps"]
    ) == "C:\\Docker\\docker.exe ps"


def test_host_exec_command_windows_uses_powershell_quoting_and_ampersand(monkeypatch):
    monkeypatch.setattr(
        containers_api.config, "DOCKER_BIN", "C:\\Program Files\\Docker\\docker.exe"
    )
    terminal = TerminalConfig(
        shell="/bin/sh", env={"FOO": "A B", "PESSOA": "O'Brien"}, working_dir="/meu app"
    )
    running = containers_api._host_exec_command(
        "web",
        terminal,
        "/bin/sh",
        running=True,
        paused=False,
        host_platform="windows",
    )
    assert running == (
        "& 'C:\\Program Files\\Docker\\docker.exe' exec -it "
        "-e 'FOO=A B' -e 'PESSOA=O''Brien' -w '/meu app' web /bin/sh"
    )

    paused = containers_api._host_exec_command(
        "web",
        terminal,
        "/bin/sh",
        running=True,
        paused=True,
        host_platform="windows",
    )
    assert paused == (
        "& 'C:\\Program Files\\Docker\\docker.exe' unpause web; "
        "if ($LASTEXITCODE -eq 0) { "
        "& 'C:\\Program Files\\Docker\\docker.exe' exec -it "
        "-e 'FOO=A B' -e 'PESSOA=O''Brien' -w '/meu app' web /bin/sh }"
    )

    stopped = containers_api._host_exec_command(
        "web",
        terminal,
        "/bin/sh",
        running=False,
        paused=False,
        host_platform="windows",
    )
    assert stopped.startswith(
        "& 'C:\\Program Files\\Docker\\docker.exe' start web; "
        "if ($LASTEXITCODE -eq 0) { "
    )
    assert stopped.endswith("-w '/meu app' web /bin/sh }")


def test_find_powershell_precedence_and_systemroot_windir_fallbacks(tmp_path, monkeypatch):
    monkeypatch.delenv("SystemRoot", raising=False)
    monkeypatch.delenv("WINDIR", raising=False)

    calls: list[str] = []

    def install_which(mapping):
        def which(binary):
            calls.append(binary)
            return mapping.get(binary)

        monkeypatch.setattr(containers_api.shutil, "which", which)

    install_which(
        {
            "powershell.exe": "C:\\PS\\powershell.exe",
            "powershell": "/usr/bin/powershell",
            "pwsh": "/usr/bin/pwsh",
        }
    )
    assert containers_api._find_powershell() == "C:\\PS\\powershell.exe"
    assert calls == ["powershell.exe"]

    calls.clear()
    install_which({"powershell": "/usr/bin/powershell", "pwsh": "/usr/bin/pwsh"})
    assert containers_api._find_powershell() == "/usr/bin/powershell"
    assert calls == ["powershell.exe", "powershell"]

    calls.clear()
    install_which({"pwsh": "/usr/bin/pwsh"})
    assert containers_api._find_powershell() == "/usr/bin/pwsh"
    assert calls == ["powershell.exe", "powershell", "pwsh"]

    calls.clear()
    install_which({})
    assert containers_api._find_powershell() is None
    assert calls == ["powershell.exe", "powershell", "pwsh"]

    root = tmp_path / "Windows"
    exe = root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("", encoding="utf-8")
    monkeypatch.setenv("SystemRoot", str(root))
    assert containers_api._find_powershell() == str(exe)

    monkeypatch.setenv("SystemRoot", str(tmp_path / "SemPowerShell"))
    other_root = tmp_path / "WinDir"
    other_exe = other_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    other_exe.parent.mkdir(parents=True)
    other_exe.write_text("", encoding="utf-8")
    monkeypatch.setenv("WINDIR", str(other_root))
    assert containers_api._find_powershell() == str(other_exe)

    monkeypatch.delenv("SystemRoot", raising=False)
    monkeypatch.setenv("WINDIR", str(tmp_path / "Vazio"))
    assert containers_api._find_powershell() is None

    class BrokenCandidate:
        def __truediv__(self, other):
            return self

        def exists(self):
            raise OSError("sem acesso")

    monkeypatch.setattr(containers_api, "Path", lambda root: BrokenCandidate())
    monkeypatch.setenv("SystemRoot", "C:\\Windows")
    monkeypatch.setenv("WINDIR", "C:\\Windows")
    assert containers_api._find_powershell() is None


def test_get_container_exposes_host_platform_windows_and_posix(monkeypatch):
    _prepare_host_terminal(monkeypatch, host_platform="windows")
    with TestClient(create_app()) as client:
        resp = client.get("/api/containers/web")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["host_platform"] == "windows"
        assert body["terminal"]["shell"] == "/bin/bash"

    monkeypatch.setattr(containers_api.plat, "host_platform", lambda: "posix")
    with TestClient(create_app()) as client:
        resp = client.get("/api/containers/web")
        assert resp.status_code == 200, resp.text
        assert resp.json()["host_platform"] == "posix"


def test_open_host_terminal_windows_launches_powershell_encoded_command(monkeypatch):
    _prepare_host_terminal(
        monkeypatch,
        status="running",
        terminal=TerminalConfig(shell="/bin/sh", env={"FOO": "A B"}, working_dir="/app"),
        host_platform="windows",
    )
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(containers_api.plat, "creation_flags_new_console", lambda: 0x10)
    monkeypatch.setattr(
        containers_api.shutil,
        "which",
        lambda binary: "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
    )
    launched: dict = {}

    class FakeProc:
        pass

    def fake_popen(args, **kwargs):
        launched["args"] = list(args)
        launched["kwargs"] = kwargs
        return FakeProc()

    monkeypatch.setattr(containers_api.subprocess, "Popen", fake_popen)
    app = create_app()
    with TestClient(app) as client:
        monkeypatch.setenv("DOCKPILOT_AUTH", "ana:segredo-super-secreto")
        monkeypatch.setenv("SAFE_HOST_VAR", "mantido")
        resp = client.post("/api/containers/web/open-terminal", json={"shell": "/bin/bash"})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    expected_command = "docker exec -it -e 'FOO=A B' -w /app web /bin/bash"
    assert body["ok"] is True
    assert body["command"] == expected_command
    assert body["shell"] == "/bin/bash"
    assert body["message"] == "Terminal aberto para o container 'web'."
    assert body["hint"] == containers_api._HOST_TERMINAL_HINT

    args = launched["args"]
    assert args[:4] == [
        "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
        "-NoLogo",
        "-NoExit",
        "-EncodedCommand",
    ]
    assert len(args) == 5
    assert base64.b64decode(args[4]).decode("utf-16-le") == expected_command
    assert "start_new_session" not in launched["kwargs"]
    kwargs = launched["kwargs"]
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.DEVNULL
    assert kwargs["creationflags"] == 0x10
    assert kwargs["close_fds"] is True
    env = kwargs["env"]
    assert not any(key.upper().startswith("DOCKPILOT_AUTH") for key in env)
    assert "segredo-super-secreto" not in repr(env)
    assert env.get("SAFE_HOST_VAR") == "mantido"


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("running", "docker exec -it -e 'FOO=A B' -w /app web /bin/sh"),
        (
            "paused",
            "docker unpause web; if ($LASTEXITCODE -eq 0) { "
            "docker exec -it -e 'FOO=A B' -w /app web /bin/sh }",
        ),
        (
            "exited",
            "docker start web; if ($LASTEXITCODE -eq 0) { "
            "docker exec -it -e 'FOO=A B' -w /app web /bin/sh }",
        ),
    ],
)
def test_open_host_terminal_windows_states_send_encoded_command(monkeypatch, status, expected):
    _prepare_host_terminal(
        monkeypatch,
        status=status,
        terminal=TerminalConfig(shell="/bin/sh", env={"FOO": "A B"}, working_dir="/app"),
        host_platform="windows",
    )
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(containers_api, "_find_powershell", lambda: "powershell.exe")
    launched: dict = {}

    def fake_popen(args, **kwargs):
        launched["args"] = list(args)
        launched["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(containers_api.subprocess, "Popen", fake_popen)
    with TestClient(create_app()) as client:
        resp = client.post("/api/containers/web/open-terminal", json={})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["command"] == expected
    assert body["shell"] == "/bin/sh"
    encoded = launched["args"][-1]
    assert base64.b64decode(encoded).decode("utf-16-le") == expected


def test_open_host_terminal_windows_missing_powershell_returns_503(monkeypatch):
    _prepare_host_terminal(monkeypatch, host_platform="windows")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(containers_api, "_find_powershell", lambda: None)
    monkeypatch.setattr(
        containers_api.subprocess,
        "Popen",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("não deve abrir processo")),
    )
    with TestClient(create_app()) as client:
        resp = client.post("/api/containers/web/open-terminal", json={})

    assert resp.status_code == 503
    body = resp.json()
    assert body["detail"] == "Não foi possível abrir o terminal do PC."
    assert "PowerShell não foi encontrado no Windows" in body["hint"]
    assert "Copie o comando" in body["hint"]


@pytest.mark.parametrize(
    "exception",
    [OSError("detalhe-secreto-socket"), ValueError("detalhe-secreto-valor")],
)
def test_open_host_terminal_windows_popen_failure_is_generic(monkeypatch, caplog, exception):
    import logging

    _prepare_host_terminal(monkeypatch, host_platform="windows")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(containers_api, "_find_powershell", lambda: "powershell.exe")
    monkeypatch.setattr(
        containers_api.subprocess,
        "Popen",
        lambda *a, **k: (_ for _ in ()).throw(exception),
    )
    caplog.set_level(logging.WARNING, logger="dockpilot.containers")
    with TestClient(create_app()) as client:
        resp = client.post("/api/containers/web/open-terminal", json={})

    assert resp.status_code == 503
    body = resp.json()
    assert body["detail"] == "Não foi possível abrir o terminal do PC."
    assert body["hint"] == containers_api._HOST_TERMINAL_HINT
    assert "detalhe-secreto" not in resp.text
    assert "detalhe-secreto" not in caplog.text
    assert type(exception).__name__ in caplog.text


def test_open_host_terminal_windows_rejects_invalid_shell_before_powershell(monkeypatch):
    _prepare_host_terminal(monkeypatch, host_platform="windows")
    monkeypatch.setattr(
        containers_api,
        "_find_powershell",
        lambda: (_ for _ in ()).throw(AssertionError("não deve procurar PowerShell")),
    )
    monkeypatch.setattr(
        containers_api.subprocess,
        "Popen",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("não deve abrir processo")),
    )
    with TestClient(create_app()) as client:
        resp = client.post("/api/containers/web/open-terminal", json={"shell": "relative/sh"})
    assert resp.status_code == 422

    _prepare_host_terminal(
        monkeypatch,
        terminal=TerminalConfig(shell="/bin/bash -i"),
        host_platform="windows",
    )
    with TestClient(create_app()) as client:
        resp = client.post("/api/containers/web/open-terminal", json={})
    assert resp.status_code == 400
    assert "Shell inválido" in resp.json()["detail"]


def test_windows_frontend_quoting_and_host_terminal_scripts_are_consistent():
    utils = (PROJECT_ROOT / "static/js/utils.js").read_text(encoding="utf-8")
    assert "export function quoteArgPowerShell(arg) {" in utils
    assert 'const text = String(arg ?? "");' in utils
    assert 'if (text === "") return "\'\'";' in utils
    assert 'text.replaceAll("\'", "\'\'")' in utils
    assert 'export function joinArgsFor(tokens, platform = "posix") {' in utils
    assert 'const quote = platform === "windows" ? quoteArgPowerShell : quoteArg;' in utils
    assert 'return (tokens || []).map(quote).join(" ");' in utils
    assert "export function quoteArg(arg) {" in utils
    assert 'return `\'${text.replaceAll("\'", "\'\\\\\'\'")}\'`;' in utils

    host = (PROJECT_ROOT / "static/js/components/host-terminal.js").read_text(
        encoding="utf-8"
    )
    assert (
        'import { quoteArg, quoteArgPowerShell, joinArgsFor, hasPythonWhitespace } from "../utils.js";'
        in host
    )
    assert "function buildInvocation(tokens, platform) {" in host
    assert "const joined = joinArgsFor(tokens, platform);" in host
    assert 'quoteArgPowerShell(tokens[0]).startsWith("\'")' in host
    assert "return `& ${joined}`;" in host
    assert 'if (platform === "windows") {' in host
    assert (
        "return `${start}; if ($LASTEXITCODE -eq 0) { ${execCommand} }`;" in host
    )
    assert 'hostPlatform = data?.host_platform === "windows" ? "windows" : "posix";' in host
    assert "PowerShell" in host
    assert "return `docker unpause ${quoteArg(name)} && ${execCommand}`;" in host
    assert "return `docker start ${quoteArg(name)} && ${execCommand}`;" in host


@pytest.mark.parametrize("value", ["", "   ", "\t\n"])
def test_run_main_blank_venv_env_uses_default(monkeypatch, tmp_path, value):
    def run_handler(args, kwargs):
        return SimpleNamespace(returncode=0)

    module, project, _, _, fake_sub = _prepare_run(
        monkeypatch,
        tmp_path,
        env={"DOCKPILOT_VENV": value},
        run_handler=run_handler,
    )
    venv_python = project / ".venv" / "Scripts" / "python.exe"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("", encoding="utf-8")
    assert module.main([]) == 0
    assert fake_sub.popen_calls[0][0][0] == str(venv_python)


def test_create_venv_removes_broken_symlink_and_clears_existing_dir(
    monkeypatch, tmp_path
):
    module, project, _, _, fake_sub = _prepare_run(
        monkeypatch, tmp_path, name="posix"
    )
    broken = project / ".venv-broken"
    os.symlink(project / "venv-inexistente", broken)
    result = module._create_venv("python3", broken)
    assert result.returncode == 0
    assert not broken.is_symlink() and not broken.exists()
    assert fake_sub.run_calls[0][0] == ["python3", "-m", "venv", str(broken)]

    existing = project / ".venv-existing"
    existing.mkdir()
    result = module._create_venv("python3", existing)
    assert result.returncode == 0
    assert fake_sub.run_calls[1][0] == [
        "python3", "-m", "venv", "--clear", str(existing)
    ]

    file_path = project / ".venv-file"
    file_path.write_text("não é diretório", encoding="utf-8")
    result = module._create_venv("python3", file_path)
    assert result.returncode == 0
    assert fake_sub.run_calls[2][0] == ["python3", "-m", "venv", str(file_path)]
