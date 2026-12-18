"""Roda um programa numa área de trabalho do Windows separada e invisível.

As janelas que os testes abrem (painel, menus, marcação em tela cheia) nascem nessa área de trabalho:
não aparecem na tela de quem está usando o computador, não roubam o foco e não recebem os cliques dele.
O processo e tudo o que ele abrir ficam num Job do Windows, encerrado no fim (ou no tempo esgotado).

Entrada simulada (SendInput) só funciona na área de trabalho ativa: as suítes que movem o mouse de
verdade continuam rodando na tela.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import tempfile
import uuid
from ctypes import wintypes

GENERIC_ALL = 0x10000000
CREATE_NO_WINDOW = 0x08000000
CREATE_SUSPENDED = 0x00000004
CREATE_UNICODE_ENVIRONMENT = 0x00000400
STARTF_USESTDHANDLES = 0x00000100
WAIT_TIMEOUT = 0x00000102
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JobObjectExtendedLimitInformation = 9


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
    ]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION), ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


def available() -> bool:
    return os.name == "nt"


def _environment_block(env: dict[str, str]) -> ctypes.Array:
    text = "".join(f"{key}={value}\0" for key, value in sorted(env.items(), key=lambda item: item[0].upper()))
    return ctypes.create_unicode_buffer(text + "\0")


def run(args: list[str], env: dict[str, str], timeout: float) -> tuple[int, str]:
    """Roda ``args`` numa área de trabalho oculta. Devolve (código de saída, saída de texto).

    Código -1 quando o tempo esgota: o processo e os filhos dele são encerrados."""
    k32, u32 = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("user32", use_last_error=True)
    u32.CreateDesktopW.restype = wintypes.HANDLE
    u32.CreateDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p, wintypes.DWORD,
                                   wintypes.DWORD, ctypes.c_void_p]
    u32.CloseDesktop.argtypes = [wintypes.HANDLE]
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
                                   wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
                                   ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION)]
    k32.ResumeThread.argtypes = [wintypes.HANDLE]
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.WaitForSingleObject.restype = wintypes.DWORD
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]

    name = f"claude-gesture-testes-{uuid.uuid4().hex[:8]}"
    desktop = u32.CreateDesktopW(name, None, None, 0, GENERIC_ALL, None)
    if not desktop:
        raise OSError(ctypes.get_last_error(), "CreateDesktopW falhou")
    job = k32.CreateJobObjectW(None, None)
    limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    k32.SetInformationJobObject(job, JobObjectExtendedLimitInformation, ctypes.byref(limits), ctypes.sizeof(limits))

    out = tempfile.TemporaryFile()
    handle = __import__("msvcrt").get_osfhandle(out.fileno())
    os.set_handle_inheritable(handle, True)
    info = STARTUPINFOW()
    info.cb = ctypes.sizeof(info)
    info.lpDesktop = name
    info.dwFlags = STARTF_USESTDHANDLES
    info.hStdInput = None
    info.hStdOutput = info.hStdError = handle
    process = PROCESS_INFORMATION()
    command = ctypes.create_unicode_buffer(subprocess.list2cmdline(args))
    try:
        if not k32.CreateProcessW(None, command, None, None, True,
                                  CREATE_NO_WINDOW | CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT,
                                  ctypes.cast(_environment_block(env), ctypes.c_void_p), None,
                                  ctypes.byref(info), ctypes.byref(process)):
            raise OSError(ctypes.get_last_error(), "CreateProcessW falhou")
        k32.AssignProcessToJobObject(job, process.hProcess)  # antes de rodar: os filhos entram no Job também
        k32.ResumeThread(process.hThread)
        if k32.WaitForSingleObject(process.hProcess, int(timeout * 1000)) == WAIT_TIMEOUT:
            k32.TerminateJobObject(job, 1)
            k32.WaitForSingleObject(process.hProcess, 5000)
            code = -1
        else:
            exit_code = wintypes.DWORD()
            k32.GetExitCodeProcess(process.hProcess, ctypes.byref(exit_code))
            code = ctypes.c_int32(exit_code.value).value
        out.seek(0)
        return code, out.read().decode("utf-8", "replace")
    finally:
        for h in (process.hThread, process.hProcess):
            if h:
                k32.CloseHandle(h)
        k32.CloseHandle(job)  # encerra o que sobrou de pé (KILL_ON_JOB_CLOSE)
        u32.CloseDesktop(desktop)
        out.close()
