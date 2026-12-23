"""Janelas, processos, aplicativos e área de transferência."""

from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes

import psutil

from . import win32_input

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")

user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.IsWindowVisible.argtypes = (wintypes.HWND,)
user32.IsWindow.argtypes = (wintypes.HWND,)
user32.IsIconic.argtypes = (wintypes.HWND,)
user32.IsZoomed.argtypes = (wintypes.HWND,)
user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
user32.GetWindowLongW.restype = wintypes.LONG
user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
user32.BringWindowToTop.argtypes = (wintypes.HWND,)
user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
shell32.ShellExecuteW.argtypes = (
    wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int,
)
shell32.ShellExecuteW.restype = wintypes.HINSTANCE

_EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = (_EnumWindowsProc, wintypes.LPARAM)

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
DWMWA_CLOAKED = 14
SW_MAXIMIZE, SW_MINIMIZE, SW_RESTORE = 3, 6, 9
WM_CLOSE = 0x0010


class SystemError_(RuntimeError):
    pass


# ---------------------------------------------------------------- janelas ----


def _title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _proc_name(pid: int) -> str:
    try:
        return psutil.Process(pid).name()
    except (psutil.Error, OSError):
        return "?"


def foreground_window() -> int:
    return user32.GetForegroundWindow() or 0


def list_windows() -> list[dict]:
    """Janelas visíveis de nível superior, da frente para trás."""
    found: list[int] = []

    @_EnumWindowsProc
    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
            return True
        cloaked = wintypes.DWORD()
        dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd), DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
        )
        if cloaked.value:
            return True
        if not _title(hwnd):
            return True
        found.append(hwnd)
        return True

    user32.EnumWindows(callback, 0)
    fg = foreground_window()
    out = []
    for hwnd in found:
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        pid = _pid(hwnd)
        out.append(
            {
                "hwnd": hwnd,
                "title": _title(hwnd),
                "pid": pid,
                "process": _proc_name(pid),
                "rect": (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top),
                "minimized": bool(user32.IsIconic(hwnd)),
                "maximized": bool(user32.IsZoomed(hwnd)),
                "foreground": hwnd == fg,
            }
        )
    return out


def find_window(query: str | int) -> dict:
    """Localiza uma janela pelo hwnd ou por trecho do título / nome do processo."""
    windows = list_windows()
    if isinstance(query, int) or str(query).strip().isdigit():
        hwnd = int(query)
        for w in windows:
            if w["hwnd"] == hwnd:
                return w
        raise SystemError_(f"Nenhuma janela com hwnd {hwnd}.")
    needle = str(query).strip().lower()
    if not needle:
        raise SystemError_("Informe o título, o processo ou o hwnd da janela.")
    matches = [w for w in windows if needle in w["title"].lower()]
    if not matches:
        matches = [w for w in windows if needle in w["process"].lower()]
    if not matches:
        raise SystemError_(f"Nenhuma janela encontrada para {query!r}.")
    return matches[0]


def focus_window(hwnd: int) -> bool:
    if not user32.IsWindow(hwnd):
        raise SystemError_(f"A janela {hwnd} não existe mais.")
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    if not user32.SetForegroundWindow(hwnd) or foreground_window() != hwnd:
        # O Windows só deixa trocar o foco logo após uma entrada do usuário:
        # um toque em Alt libera a troca.
        try:
            win32_input.press_combo([win32_input.VK["alt"]], hold=0.0)
        except win32_input.InputError:
            pass
        user32.SetForegroundWindow(hwnd)
    user32.BringWindowToTop(hwnd)
    for _ in range(10):
        if foreground_window() == hwnd:
            return True
        time.sleep(0.03)
    return False


def window_action(hwnd: int, action: str) -> None:
    if not user32.IsWindow(hwnd):
        raise SystemError_(f"A janela {hwnd} não existe mais.")
    if action == "minimize":
        user32.ShowWindow(hwnd, SW_MINIMIZE)
    elif action == "maximize":
        user32.ShowWindow(hwnd, SW_MAXIMIZE)
    elif action == "restore":
        user32.ShowWindow(hwnd, SW_RESTORE)
    elif action == "close":
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    else:
        raise SystemError_(f"Ação desconhecida: {action}")


# -------------------------------------------------------------- processos ----

_CRITICAL = {
    "system", "system idle process", "registry", "smss.exe", "csrss.exe", "wininit.exe",
    "winlogon.exe", "services.exe", "lsass.exe", "svchost.exe", "dwm.exe", "fontdrvhost.exe",
    "memory compression", "secure system",
}


def list_processes(filter_text: str = "", sort_by: str = "memory", limit: int = 40) -> list[dict]:
    procs = list(psutil.process_iter(["pid", "name", "username", "memory_info", "create_time", "status"]))
    for p in procs:
        try:
            p.cpu_percent(None)
        except (psutil.Error, OSError):
            pass
    time.sleep(0.25)
    ncpu = psutil.cpu_count() or 1
    needle = filter_text.strip().lower()
    rows = []
    for p in procs:
        info = p.info
        name = info.get("name") or "?"
        if needle and needle not in name.lower() and needle != str(info["pid"]):
            continue
        try:
            cpu = p.cpu_percent(None) / ncpu
        except (psutil.Error, OSError):
            cpu = 0.0
        mem = info.get("memory_info")
        rows.append(
            {
                "pid": info["pid"],
                "name": name,
                "cpu": round(cpu, 1),
                "mem_mb": round(mem.rss / 1048576, 1) if mem else 0.0,
                "user": (info.get("username") or "").split("\\")[-1],
                "started": info.get("create_time") or 0,
            }
        )
    key = {"memory": "mem_mb", "cpu": "cpu", "name": "name", "pid": "pid"}.get(sort_by, "mem_mb")
    rows.sort(key=lambda r: r[key].lower() if key == "name" else r[key], reverse=key in ("mem_mb", "cpu"))
    return rows[: max(1, limit)]


def kill_process(pid: int, force: bool = False) -> str:
    if pid in (0, 4) or pid == os.getpid():
        raise SystemError_("Este processo é protegido e não será encerrado.")
    try:
        proc = psutil.Process(pid)
        name = proc.name()
    except psutil.NoSuchProcess:
        raise SystemError_(f"Não existe processo com PID {pid}.") from None
    if name.lower() in _CRITICAL:
        raise SystemError_(f"{name} é um processo crítico do Windows e não será encerrado.")
    ancestors = {p.pid for p in psutil.Process().parents()}
    if pid in ancestors:
        raise SystemError_(f"{name} (PID {pid}) é o aplicativo que hospeda este servidor.")
    try:
        proc.terminate()  # no Windows equivale a TerminateProcess
        proc.wait(timeout=3)
    except psutil.TimeoutExpired:
        if not force:
            raise SystemError_(f"{name} (PID {pid}) não encerrou em 3 s. Repita com force=true.") from None
        proc.kill()
        proc.wait(timeout=3)
    except psutil.AccessDenied:
        raise SystemError_(f"Acesso negado ao encerrar {name} (PID {pid}). O processo é elevado.") from None
    return name


def launch(target: str, arguments: str = "", working_dir: str = "", show: int = 1) -> None:
    """Abre um programa, arquivo, pasta ou URL como o Explorer faria. ``show``: 1 = na frente, 4 = sem o foco."""
    result = shell32.ShellExecuteW(None, "open", target, arguments or None, working_dir or None, show)
    code = ctypes.cast(result, ctypes.c_void_p).value or 0
    if code <= 32:
        reasons = {2: "arquivo não encontrado", 3: "caminho não encontrado", 5: "acesso negado",
                   31: "nenhum programa associado a esse tipo de arquivo"}
        raise SystemError_(f"Não foi possível abrir {target!r}: {reasons.get(code, f'erro {code}')}.")


def system_info() -> dict:
    vm = psutil.virtual_memory()
    info = {
        "cpu_percent": psutil.cpu_percent(interval=0.3),
        "cpu_cores": psutil.cpu_count(),
        "mem_total_gb": round(vm.total / 2**30, 1),
        "mem_used_percent": vm.percent,
        "uptime_h": round((time.time() - psutil.boot_time()) / 3600, 1),
        "disks": [],
        "battery": None,
    }
    for part in psutil.disk_partitions(all=False):
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except OSError:
            continue
        info["disks"].append(
            {"drive": part.device, "total_gb": round(usage.total / 2**30, 1), "used_percent": usage.percent}
        )
    battery = psutil.sensors_battery() if hasattr(psutil, "sensors_battery") else None
    if battery:
        info["battery"] = {"percent": battery.percent, "plugged": battery.power_plugged}
    return info


# ------------------------------------------------- área de transferência ----


def clipboard_get() -> str:
    import win32clipboard

    for _ in range(5):
        try:
            win32clipboard.OpenClipboard()
            break
        except Exception:
            time.sleep(0.05)
    else:
        raise SystemError_("A área de transferência está em uso por outro programa.")
    try:
        if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
            return win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT)
        return ""
    finally:
        win32clipboard.CloseClipboard()


def clipboard_set(text: str) -> None:
    import win32clipboard

    for _ in range(5):
        try:
            win32clipboard.OpenClipboard()
            break
        except Exception:
            time.sleep(0.05)
    else:
        raise SystemError_("A área de transferência está em uso por outro programa.")
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32clipboard.CF_UNICODETEXT, text)
    finally:
        win32clipboard.CloseClipboard()


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD)] + [
        (name, ctypes.c_ulonglong) for name in ("ram", "ram_free", "commit", "commit_free", "virtual", "virtual_free",
                                                "extended")]


def keep_awake(on: bool) -> None:
    """Impede (ou volta a permitir) que o Windows suspenda o computador sozinho. Vale para a thread que chama, até ela
    acabar. A tela pode apagar."""
    es_continuous, es_system_required = 0x80000000, 0x00000001
    ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(es_continuous | (es_system_required if on else 0)))


def memory_left() -> int:
    """Quanto os programas ainda podem reservar, em bytes: a memória mais o arquivo de paginação."""
    status = _MEMORYSTATUSEX()
    status.length = ctypes.sizeof(status)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return int(status.commit_free)
