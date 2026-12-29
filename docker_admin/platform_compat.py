from __future__ import annotations

import ctypes
import os
import re
import signal
import subprocess
import time
from pathlib import Path

PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000
WAIT_TIMEOUT = 0x00000102
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_CONSOLE = 0x00000010
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
PROCESS_COMMAND_LINE_INFORMATION_CLASS = 60

DWORD = ctypes.c_uint32
WORD = ctypes.c_uint16
BOOL = ctypes.c_int
HANDLE = ctypes.c_void_p


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", DWORD), ("dwHighDateTime", DWORD)]


class _UNICODE_STRING(ctypes.Structure):
    _fields_ = [("Length", WORD), ("MaximumLength", WORD), ("Buffer", ctypes.c_void_p)]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", DWORD),
        ("SchedulingClass", DWORD),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def is_windows() -> bool:
    return os.name == "nt"


def host_platform() -> str:
    return "windows" if is_windows() else "posix"


def _win_kernel32():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [DWORD, BOOL, DWORD]
    k32.OpenProcess.restype = HANDLE
    k32.CloseHandle.argtypes = [HANDLE]
    k32.CloseHandle.restype = BOOL
    k32.WaitForSingleObject.argtypes = [HANDLE, DWORD]
    k32.WaitForSingleObject.restype = DWORD
    k32.GetProcessTimes.argtypes = [
        HANDLE,
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
    ]
    k32.GetProcessTimes.restype = BOOL
    k32.TerminateProcess.argtypes = [HANDLE, ctypes.c_uint]
    k32.TerminateProcess.restype = BOOL
    k32.QueryFullProcessImageNameW.argtypes = [
        HANDLE,
        DWORD,
        ctypes.c_void_p,
        ctypes.POINTER(DWORD),
    ]
    k32.QueryFullProcessImageNameW.restype = BOOL
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k32.CreateJobObjectW.restype = HANDLE
    k32.SetInformationJobObject.argtypes = [HANDLE, ctypes.c_int, ctypes.c_void_p, DWORD]
    k32.SetInformationJobObject.restype = BOOL
    k32.AssignProcessToJobObject.argtypes = [HANDLE, HANDLE]
    k32.AssignProcessToJobObject.restype = BOOL
    return k32


def _win_ntdll():
    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtQueryInformationProcess.argtypes = [
        HANDLE,
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.POINTER(ctypes.c_uint),
    ]
    ntdll.NtQueryInformationProcess.restype = ctypes.c_int32
    return ntdll


def pid_alive(pid: int) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if is_windows():
        k32 = None
        handle = None
        try:
            k32 = _win_kernel32()
            handle = k32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid
            )
            if not handle:
                return False
            wait_result = k32.WaitForSingleObject(handle, 0)
            return wait_result == WAIT_TIMEOUT
        except Exception:
            return False
        finally:
            if handle and k32 is not None:
                try:
                    k32.CloseHandle(handle)
                except Exception:
                    pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def process_start_time(pid: int) -> int | None:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    if is_windows():
        k32 = None
        handle = None
        try:
            k32 = _win_kernel32()
            handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return None
            creation = _FILETIME()
            exit_time = _FILETIME()
            kernel_time = _FILETIME()
            user_time = _FILETIME()
            ok = k32.GetProcessTimes(
                handle,
                ctypes.byref(creation),
                ctypes.byref(exit_time),
                ctypes.byref(kernel_time),
                ctypes.byref(user_time),
            )
            if not ok:
                return None
            return (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
        except Exception:
            return None
        finally:
            if handle and k32 is not None:
                try:
                    k32.CloseHandle(handle)
                except Exception:
                    pass
    try:
        stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        fields = stat_text.rsplit(")", 1)[1].strip().split()
        return int(fields[19])
    except Exception:
        return None


def process_cmdline(pid: int) -> str | None:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    if is_windows():
        k32 = None
        handle = None
        try:
            k32 = _win_kernel32()
            handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return None
            ntdll = _win_ntdll()
            required = ctypes.c_uint(0)
            status = ntdll.NtQueryInformationProcess(
                handle,
                PROCESS_COMMAND_LINE_INFORMATION_CLASS,
                None,
                0,
                ctypes.byref(required),
            )
            if status >= 0 and required.value == 0:
                return ""
            if not required.value or required.value > 65536:
                return None
            buf = ctypes.create_string_buffer(int(required.value))
            status = ntdll.NtQueryInformationProcess(
                handle,
                PROCESS_COMMAND_LINE_INFORMATION_CLASS,
                ctypes.cast(buf, ctypes.c_void_p),
                int(required.value),
                ctypes.byref(required),
            )
            if status < 0:
                return None
            if ctypes.sizeof(_UNICODE_STRING) > len(buf):
                return None
            unicode_string = _UNICODE_STRING.from_buffer(buf)
            if not unicode_string.Buffer or not unicode_string.Length:
                return ""
            raw = ctypes.string_at(
                unicode_string.Buffer, int(unicode_string.Length) & ~1
            )
            return raw.decode("utf-16-le", errors="replace")
        except Exception:
            return None
        finally:
            if handle and k32 is not None:
                try:
                    k32.CloseHandle(handle)
                except Exception:
                    pass
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    return raw.replace(b"\x00", b" ").decode("utf-8", "replace").strip()


def process_image_name(pid: int) -> str:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return ""
    if pid <= 0:
        return ""
    if is_windows():
        k32 = None
        handle = None
        try:
            k32 = _win_kernel32()
            handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return ""
            buf = ctypes.create_unicode_buffer(32768)
            size = DWORD(len(buf))
            ok = k32.QueryFullProcessImageNameW(
                handle, 0, ctypes.cast(buf, ctypes.c_void_p), ctypes.byref(size)
            )
            return buf.value if ok else ""
        except Exception:
            return ""
        finally:
            if handle and k32 is not None:
                try:
                    k32.CloseHandle(handle)
                except Exception:
                    pass
    try:
        return os.readlink(f"/proc/{pid}/exe")
    except OSError:
        cmdline = process_cmdline(pid) or ""
        return cmdline.split(" ", 1)[0] if cmdline else ""


def _image_basename(pid: int) -> str:
    name = process_image_name(pid) or ""
    if not name:
        return ""
    return Path(name.replace("\\", "/")).name.lower()


def image_is_python(pid: int) -> bool:
    return _image_basename(pid).startswith("python")


def image_is_cloudflared(pid: int) -> bool:
    return "cloudflared" in _image_basename(pid)


def _real_windows_flags(flags: int) -> int:
    return flags if os.name == "nt" else 0


def _run_taskkill(pid: int, *, force: bool) -> bool:
    args = ["taskkill", "/PID", str(int(pid)), "/T"]
    if force:
        args.append("/F")
    try:
        result = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            creationflags=_real_windows_flags(CREATE_NO_WINDOW),
            check=False,
        )
        return result.returncode == 0
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def _terminate_process_win32(pid: int) -> bool:
    k32 = None
    handle = None
    try:
        k32 = _win_kernel32()
        handle = k32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
        if not handle:
            return False
        ok = bool(k32.TerminateProcess(handle, 1))
        return ok
    except Exception:
        return False
    finally:
        if handle and k32 is not None:
            try:
                k32.CloseHandle(handle)
            except Exception:
                pass


def kill_process_tree(pid: int) -> bool:
    if not is_windows():
        return False
    return _run_taskkill(pid, force=True)


def terminate_process(pid: int, *, force: bool = False) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if is_windows():
        if _run_taskkill(pid, force=force):
            return True
        return _terminate_process_win32(pid)
    try:
        os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
        return True
    except ProcessLookupError:
        return True
    except OSError:
        return False


def create_kill_on_job_close() -> int | None:
    if not is_windows():
        return None
    job = None
    try:
        k32 = _win_kernel32()
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = k32.SetInformationJobObject(
            job,
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            k32.CloseHandle(job)
            return None
        return int(job)
    except Exception:
        if job:
            try:
                _win_kernel32().CloseHandle(job)
            except Exception:
                pass
        return None


def assign_process_to_job(job: int | None, process) -> bool:
    if not job or not is_windows():
        return False
    if isinstance(process, int):
        handle = process
    else:
        raw_handle = getattr(process, "_handle", None)
        if raw_handle is None:
            return False
        try:
            handle = int(raw_handle)
        except (TypeError, ValueError):
            handle = raw_handle
    if not handle:
        return False
    try:
        k32 = _win_kernel32()
        return bool(k32.AssignProcessToJobObject(job, handle))
    except Exception:
        return False


def close_handle(handle) -> None:
    if not handle:
        return
    try:
        k32 = _win_kernel32()
        k32.CloseHandle(handle)
    except Exception:
        pass


_PS_SAFE_RE = re.compile(r"^[A-Za-z0-9_+=:./\\-]+$")


def quote_arg_powershell(arg) -> str:
    text = "" if arg is None else str(arg)
    if text == "":
        return "''"
    if _PS_SAFE_RE.fullmatch(text):
        return text
    return "'" + text.replace("'", "''") + "'"


def join_args_powershell(args) -> str:
    return " ".join(quote_arg_powershell(arg) for arg in args)


def creation_flags_no_window() -> int:
    return _real_windows_flags(CREATE_NO_WINDOW) if is_windows() else 0


def creation_flags_new_console() -> int:
    return _real_windows_flags(CREATE_NEW_CONSOLE) if is_windows() else 0


def run_command() -> str:
    return "run.ps1" if is_windows() else "./run.sh"


def docker_daemon_hint() -> str:
    if is_windows():
        return (
            "Verifique se o Docker Desktop está em execução e aguarde o mecanismo do "
            "Docker ficar pronto (ícone da baleia na barra de tarefas)."
        )
    return (
        "Verifique se o serviço Docker está em execução (ex.: sudo systemctl start docker) "
        "e se o usuário atual tem permissão."
    )


def docker_permission_hint() -> str:
    if is_windows():
        return (
            "Verifique se o seu usuário tem permissão para acessar o Docker Desktop "
            "(ou execute o DockPilot com privilégios adequados)."
        )
    return (
        "Adicione seu usuário ao grupo 'docker' e faça login novamente, ou execute "
        "o DockPilot com privilégios adequados."
    )


def docker_not_found_hint() -> str:
    if is_windows():
        return (
            "Instale o Docker Desktop e verifique se o comando 'docker' está no PATH, "
            "ou defina DOCKPILOT_DOCKER_BIN com o caminho de docker.exe."
        )
    return (
        "Instale o Docker ou defina a variável DOCKPILOT_DOCKER_BIN com o caminho do binário."
    )
