"""Áreas de trabalho invisíveis do Windows, com tudo o que nasce nelas preso a um grupo que se encerra junto.

Uma área de trabalho criada aqui não aparece em nenhum monitor: as janelas abertas nela não cobrem as do usuário,
não tomam o foco e não recebem os cliques dele. O processo inicial e todos os que ele abrir ficam num Job do
Windows com ``KILL_ON_JOB_CLOSE``: quando este processo fecha o Job, ou morre por qualquer motivo, o próprio
Windows encerra todos.

A entrada simulada comum (SendInput) só chega à área de trabalho ativa. Aqui dentro se age com ``hands`` e ``uia``.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import threading
import time
import uuid
from ctypes import wintypes

GENERIC_ALL = 0x10000000
CREATE_NO_WINDOW, CREATE_SUSPENDED, CREATE_UNICODE_ENVIRONMENT = 0x08000000, 0x00000004, 0x00000400
STARTF_USESTDHANDLES = 0x00000100
WAIT_TIMEOUT = 0x00000102
KILL_ON_JOB_CLOSE = 0x00002000
_EXTENDED_LIMITS, _PROCESS_LIST = 9, 3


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


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in ("ro", "wo", "oo", "rt", "wt", "ot")]


class _BASIC_LIMITS(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class _EXTENDED(ctypes.Structure):
    _fields_ = [("Basic", _BASIC_LIMITS), ("Io", _IO_COUNTERS), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


def _libraries():
    k32, u32 = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("user32", use_last_error=True)
    handle, dword, void = wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p
    for library, name, args, result in (
            (u32, "CreateDesktopW", [wintypes.LPCWSTR, wintypes.LPCWSTR, void, dword, dword, void], handle),
            (u32, "CloseDesktop", [handle], wintypes.BOOL),
            (k32, "CreateJobObjectW", [void, wintypes.LPCWSTR], handle),
            (k32, "SetInformationJobObject", [handle, ctypes.c_int, void, dword], wintypes.BOOL),
            (k32, "QueryInformationJobObject", [handle, ctypes.c_int, void, dword, void], wintypes.BOOL),
            (k32, "AssignProcessToJobObject", [handle, handle], wintypes.BOOL),
            (k32, "TerminateJobObject", [handle, wintypes.UINT], wintypes.BOOL),
            (k32, "TerminateProcess", [handle, wintypes.UINT], wintypes.BOOL),
            (k32, "CreateProcessW", [wintypes.LPCWSTR, wintypes.LPWSTR, void, void, wintypes.BOOL, dword, void,
                                     wintypes.LPCWSTR, ctypes.POINTER(STARTUPINFOW),
                                     ctypes.POINTER(PROCESS_INFORMATION)], wintypes.BOOL),
            (k32, "ResumeThread", [handle], dword),
            (k32, "WaitForSingleObject", [handle, dword], dword),
            (k32, "GetExitCodeProcess", [handle, ctypes.POINTER(dword)], wintypes.BOOL),
            (k32, "CloseHandle", [handle], wintypes.BOOL)):
        function = getattr(library, name)
        function.argtypes, function.restype = args, result
    return k32, u32


_starting = threading.Lock()  # os canos ficam herdáveis por um instante: um nascimento de cada vez


class HiddenDesktop:
    """Uma área de trabalho invisível com um processo dentro."""

    def __init__(self, args: list[str], env: dict[str, str] | None = None, prefix: str = "piu", stdin: int | None = None,
                 stdout: int | None = None, stderr: int | None = None, cwd: str | None = None) -> None:
        import msvcrt

        self._k32, self._u32 = _libraries()
        self._lock = threading.Lock()
        self._open = True
        self.name = f"{prefix}-{uuid.uuid4().hex[:8]}"
        self._desktop = self._u32.CreateDesktopW(self.name, None, None, 0, GENERIC_ALL, None)
        if not self._desktop:
            raise OSError(ctypes.get_last_error(), "CreateDesktopW falhou")
        self._job = self._k32.CreateJobObjectW(None, None)
        self._process = PROCESS_INFORMATION()
        limits = _EXTENDED()
        limits.Basic.LimitFlags = KILL_ON_JOB_CLOSE
        info = STARTUPINFOW()
        info.cb, info.lpDesktop, info.dwFlags = ctypes.sizeof(info), self.name, STARTF_USESTDHANDLES
        handles = [msvcrt.get_osfhandle(fd) if fd is not None else None for fd in (stdin, stdout, stderr)]
        info.hStdInput, info.hStdOutput, info.hStdError = handles
        block = "".join(f"{k}={v}\0" for k, v in sorted((env or dict(os.environ)).items(), key=lambda i: i[0].upper()))
        try:
            if not self._job or not self._k32.SetInformationJobObject(self._job, _EXTENDED_LIMITS, ctypes.byref(limits),
                                                                     ctypes.sizeof(limits)):
                raise OSError(ctypes.get_last_error(), "O Job do Windows não pôde ser criado")
            with _starting:
                try:
                    for h in handles:
                        if h is not None:
                            os.set_handle_inheritable(h, True)
                    made = self._k32.CreateProcessW(
                        None, ctypes.create_unicode_buffer(subprocess.list2cmdline(args)), None, None, True,
                        CREATE_NO_WINDOW | CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT,
                        ctypes.cast(ctypes.create_unicode_buffer(block + "\0"), ctypes.c_void_p), cwd,
                        ctypes.byref(info), ctypes.byref(self._process))
                    code = ctypes.get_last_error()
                finally:
                    for h in handles:
                        if h is not None:
                            os.set_handle_inheritable(h, False)
            if not made:
                raise OSError(code, "CreateProcessW falhou")
            # Antes de rodar: assim tudo o que ele abrir entra no grupo também.
            if not self._k32.AssignProcessToJobObject(self._job, self._process.hProcess):
                code = ctypes.get_last_error()
                self._k32.TerminateProcess(self._process.hProcess, 1)
                raise OSError(code, "O processo não pôde entrar no Job")
            self._k32.ResumeThread(self._process.hThread)
        except BaseException:
            self.close()
            raise

    @property
    def pid(self) -> int:
        return int(self._process.dwProcessId)

    def wait(self, seconds: float) -> int | None:
        """O código de saída do processo inicial, ou None se ele ainda roda depois deste tempo."""
        if self._k32.WaitForSingleObject(self._process.hProcess, int(seconds * 1000)) == WAIT_TIMEOUT:
            return None
        code = wintypes.DWORD()
        self._k32.GetExitCodeProcess(self._process.hProcess, ctypes.byref(code))
        return ctypes.c_int32(code.value).value

    def pids(self) -> list[int]:
        """Os processos vivos desta área de trabalho."""
        with self._lock:
            return self._alive() if self._open else []

    def _alive(self) -> list[int]:
        class _List(ctypes.Structure):
            _fields_ = [("assigned", wintypes.DWORD), ("count", wintypes.DWORD), ("ids", ctypes.c_size_t * 512)]

        found = _List()
        self._k32.QueryInformationJobObject(self._job, _PROCESS_LIST, ctypes.byref(found), ctypes.sizeof(found), None)
        return [int(found.ids[i]) for i in range(min(found.count, 512))]

    def close(self) -> None:
        """Encerra tudo o que roda aqui e apaga a área de trabalho. Pode ser chamado mais de uma vez."""
        with self._lock:
            if not self._open:
                return
            self._open = False
        if self._job:
            self._k32.TerminateJobObject(self._job, 1)
            until = time.monotonic() + 5
            while self._alive() and time.monotonic() < until:  # só então os arquivos deles ficam livres
                time.sleep(0.02)
        for h in (self._process.hThread, self._process.hProcess, self._job):
            if h:
                self._k32.CloseHandle(h)
        self._u32.CloseDesktop(self._desktop)
