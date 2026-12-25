"""Own a process tree running on a private desktop in interactive WinSta0."""

from __future__ import annotations

import ctypes
import itertools
import os
import subprocess
import time
from collections.abc import Mapping, Sequence
from ctypes import wintypes
from functools import cache

_GENERIC_ALL = 0x10000000
_CREATE_SUSPENDED = 0x00000004
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION = 1
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_DESKTOP_READOBJECTS = 0x0001
_UOI_NAME = 2
_WAIT_OBJECT_0 = 0x00000000
_WAIT_TIMEOUT = 0x00000102
_WAIT_FAILED = 0xFFFFFFFF
_INFINITE = 0xFFFFFFFF
_NAMES = itertools.count()


class _StartupInfo(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _ProcessInformation(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _BasicAccountingInformation(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", ctypes.c_longlong),
        ("TotalKernelTime", ctypes.c_longlong),
        ("ThisPeriodTotalUserTime", ctypes.c_longlong),
        ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
        ("TotalPageFaultCount", wintypes.DWORD),
        ("TotalProcesses", wintypes.DWORD),
        ("ActiveProcesses", wintypes.DWORD),
        ("TotalTerminatedProcesses", wintypes.DWORD),
    ]


class _Win32:
    def __init__(self) -> None:
        if os.name != "nt":
            raise OSError("hidden desktops require Windows")
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)

        self.create_desktop = user32.CreateDesktopW
        self.create_desktop.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
        ]
        self.create_desktop.restype = wintypes.HANDLE
        self.close_desktop = user32.CloseDesktop
        self.close_desktop.argtypes = [wintypes.HANDLE]
        self.close_desktop.restype = wintypes.BOOL
        self.open_input_desktop = user32.OpenInputDesktop
        self.open_input_desktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.open_input_desktop.restype = wintypes.HANDLE
        self.get_user_object_information = user32.GetUserObjectInformationW
        self.get_user_object_information.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        self.get_user_object_information.restype = wintypes.BOOL

        self.create_process = kernel32.CreateProcessW
        self.create_process.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPWSTR,
            wintypes.LPVOID,
            wintypes.LPVOID,
            wintypes.BOOL,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.LPCWSTR,
            ctypes.POINTER(_StartupInfo),
            ctypes.POINTER(_ProcessInformation),
        ]
        self.create_process.restype = wintypes.BOOL
        self.create_job = kernel32.CreateJobObjectW
        self.create_job.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        self.create_job.restype = wintypes.HANDLE
        self.set_job_information = kernel32.SetInformationJobObject
        self.set_job_information.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        self.set_job_information.restype = wintypes.BOOL
        self.query_job_information = kernel32.QueryInformationJobObject
        self.query_job_information.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        self.query_job_information.restype = wintypes.BOOL
        self.assign_process_to_job = kernel32.AssignProcessToJobObject
        self.assign_process_to_job.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.assign_process_to_job.restype = wintypes.BOOL
        self.resume_thread = kernel32.ResumeThread
        self.resume_thread.argtypes = [wintypes.HANDLE]
        self.resume_thread.restype = wintypes.DWORD
        self.wait = kernel32.WaitForSingleObject
        self.wait.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.wait.restype = wintypes.DWORD
        self.exit_code = kernel32.GetExitCodeProcess
        self.exit_code.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        self.exit_code.restype = wintypes.BOOL
        self.terminate_job = kernel32.TerminateJobObject
        self.terminate_job.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.terminate_job.restype = wintypes.BOOL
        self.terminate_process = kernel32.TerminateProcess
        self.terminate_process.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.terminate_process.restype = wintypes.BOOL
        self.close_handle = kernel32.CloseHandle
        self.close_handle.argtypes = [wintypes.HANDLE]
        self.close_handle.restype = wintypes.BOOL


@cache
def _win32() -> _Win32:
    return _Win32()


def _environment_block(env: Mapping[str, str]) -> ctypes.Array[ctypes.c_wchar]:
    normalized: dict[str, tuple[str, str]] = {}
    for key, value in env.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise TypeError("environment names and values must be strings")
        if not key or "=" in key or "\0" in key or "\0" in value:
            raise ValueError(f"invalid environment entry: {key!r}")
        normalized[key.casefold()] = (key, value)
    entries = sorted(normalized.values(), key=lambda item: item[0].casefold())
    block = "".join(f"{key}={value}\0" for key, value in entries) + "\0"
    return ctypes.create_unicode_buffer(block)


def input_desktop_name() -> str:
    """Return the current interactive input desktop name."""
    win32 = _win32()
    desktop = win32.open_input_desktop(0, False, _DESKTOP_READOBJECTS)
    if not desktop:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        needed = wintypes.DWORD()
        win32.get_user_object_information(desktop, _UOI_NAME, None, 0, ctypes.byref(needed))
        if needed.value == 0:
            raise ctypes.WinError(ctypes.get_last_error())
        buffer = ctypes.create_unicode_buffer(
            max(1, int(needed.value) // ctypes.sizeof(ctypes.c_wchar))
        )
        if not win32.get_user_object_information(
            desktop,
            _UOI_NAME,
            ctypes.cast(buffer, wintypes.LPVOID),
            needed.value,
            ctypes.byref(needed),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return buffer.value
    finally:
        win32.close_desktop(desktop)


class HiddenDesktopProcess:
    """Popen-like owned process tree on an inactive Windows desktop."""

    def __init__(
        self,
        *,
        args: Sequence[str],
        process: int,
        job: int,
        desktop: int,
        desktop_name: str,
        pid: int,
    ) -> None:
        self.args = list(args)
        self.pid = pid
        self.desktop_name = desktop_name
        self.returncode: int | None = None
        self._process = process
        self._job = job
        self._desktop = desktop
        self._closed = False

    def poll(self) -> int | None:
        self._ensure_open()
        if self.returncode is None:
            status = _win32().wait(self._process, 0)
            if status == _WAIT_OBJECT_0:
                self._read_exit_code()
            elif status == _WAIT_FAILED:
                raise ctypes.WinError(ctypes.get_last_error())
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        self._ensure_open()
        if self.returncode is None:
            milliseconds = _INFINITE if timeout is None else max(0, int(timeout * 1000))
            status = _win32().wait(self._process, milliseconds)
            if status == _WAIT_TIMEOUT:
                raise subprocess.TimeoutExpired(self.args, timeout or 0.0)
            if status == _WAIT_FAILED:
                raise ctypes.WinError(ctypes.get_last_error())
            self._read_exit_code()
        return self.returncode if self.returncode is not None else 0

    def terminate(self, exit_code: int = 1) -> None:
        self._ensure_open()
        root_is_running = self.poll() is None
        if self.job_accounting()["active_processes"] == 0:
            return
        if not _win32().terminate_job(self._job, exit_code):
            error = ctypes.get_last_error()
            if not root_is_running or not _win32().terminate_process(self._process, exit_code):
                raise ctypes.WinError(error or ctypes.get_last_error())
        if root_is_running:
            try:
                self.wait(15)
            except subprocess.TimeoutExpired:
                if not _win32().terminate_process(self._process, exit_code):
                    raise ctypes.WinError(ctypes.get_last_error())
                self.wait(15)
        deadline = time.monotonic() + 15
        while self.job_accounting()["active_processes"] > 0:
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(self.args, 15)
            time.sleep(0.05)

    kill = terminate

    def job_accounting(self) -> dict[str, int]:
        """Return process-tree accounting while the owned Job Object is open."""
        self._ensure_open()
        accounting = _BasicAccountingInformation()
        returned = wintypes.DWORD()
        if not _win32().query_job_information(
            self._job,
            _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION,
            ctypes.byref(accounting),
            ctypes.sizeof(accounting),
            ctypes.byref(returned),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return {
            "total_processes": int(accounting.TotalProcesses),
            "active_processes": int(accounting.ActiveProcesses),
            "terminated_processes": int(accounting.TotalTerminatedProcesses),
        }

    def close(self) -> None:
        if self._closed:
            return
        try:
            if self.poll() is None:
                self.terminate()
        finally:
            errors: list[str] = []
            if not _win32().close_handle(self._process):
                errors.append("CloseHandle(process) failed")
            if not _win32().close_handle(self._job):
                errors.append("CloseHandle(job) failed")
            if not _win32().close_desktop(self._desktop):
                errors.append("CloseDesktop failed")
            self._closed = True
            if errors:
                raise OSError("; ".join(errors))

    def __enter__(self) -> "HiddenDesktopProcess":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _read_exit_code(self) -> None:
        code = wintypes.DWORD()
        if not _win32().exit_code(self._process, ctypes.byref(code)):
            raise ctypes.WinError(ctypes.get_last_error())
        self.returncode = int(code.value)

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("hidden desktop process is closed")


def _terminate_failed_launch(win32: _Win32, process: int) -> str:
    errors: list[str] = []
    if not win32.terminate_process(process, 1):
        errors.append(f"TerminateProcess failed with {ctypes.get_last_error()}")
    status = win32.wait(process, 15000)
    if status == _WAIT_TIMEOUT:
        errors.append("process did not exit within 15 seconds")
    elif status == _WAIT_FAILED:
        errors.append(f"WaitForSingleObject failed with {ctypes.get_last_error()}")
    return "; ".join(errors)


def launch_on_hidden_desktop(
    command: Sequence[str],
    env: Mapping[str, str],
    *,
    current_directory: str | None = None,
    desktop_prefix: str = "AgentMonkeyHostTest",
) -> HiddenDesktopProcess:
    if os.name != "nt":
        raise OSError("hidden desktops require Windows")
    if not command or any(not isinstance(arg, str) or "\0" in arg for arg in command):
        raise ValueError("command must contain valid string arguments")

    win32 = _win32()
    name = f"{desktop_prefix}{os.getpid()}_{next(_NAMES)}"
    desktop = win32.create_desktop(name, None, None, 0, _GENERIC_ALL, None)
    if not desktop:
        raise ctypes.WinError(ctypes.get_last_error())

    job = win32.create_job(None, None)
    if not job:
        error = ctypes.get_last_error()
        win32.close_desktop(desktop)
        raise ctypes.WinError(error)

    limits = _ExtendedLimitInformation()
    limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not win32.set_job_information(
        job,
        _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
        ctypes.byref(limits),
        ctypes.sizeof(limits),
    ):
        error = ctypes.get_last_error()
        win32.close_handle(job)
        win32.close_desktop(desktop)
        raise ctypes.WinError(error)

    startup = _StartupInfo()
    startup.cb = ctypes.sizeof(startup)
    startup.lpDesktop = f"WinSta0\\{name}"
    information = _ProcessInformation()
    command_line = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
    environment = _environment_block(env)
    flags = _CREATE_SUSPENDED | _CREATE_NEW_PROCESS_GROUP | _CREATE_UNICODE_ENVIRONMENT
    created = win32.create_process(
        None,
        command_line,
        None,
        None,
        False,
        flags,
        ctypes.cast(environment, wintypes.LPVOID),
        current_directory,
        ctypes.byref(startup),
        ctypes.byref(information),
    )
    if not created:
        error = ctypes.get_last_error()
        win32.close_handle(job)
        win32.close_desktop(desktop)
        raise ctypes.WinError(error)

    try:
        if not win32.assign_process_to_job(job, information.hProcess):
            raise ctypes.WinError(ctypes.get_last_error())
        if win32.resume_thread(information.hThread) == 0xFFFFFFFF:
            raise ctypes.WinError(ctypes.get_last_error())
    except BaseException as launch_error:
        cleanup_error = _terminate_failed_launch(win32, information.hProcess)
        win32.close_handle(information.hThread)
        win32.close_handle(information.hProcess)
        win32.close_handle(job)
        win32.close_desktop(desktop)
        if cleanup_error:
            raise RuntimeError(
                f"hidden process launch failed and cleanup was incomplete: {cleanup_error}"
            ) from launch_error
        raise

    win32.close_handle(information.hThread)
    return HiddenDesktopProcess(
        args=command,
        process=information.hProcess,
        job=job,
        desktop=desktop,
        desktop_name=name,
        pid=int(information.dwProcessId),
    )
