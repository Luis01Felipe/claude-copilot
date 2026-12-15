"""Controles de segurança: pausa do Claude, prioridade sobre os gestos, registro e atalhos globais."""

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import sys
import threading
import time
from ctypes import wintypes
from typing import Callable

from . import win32_input

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012


class ControlPaused(RuntimeError):
    pass


class ControlState:
    """Estado compartilhado entre as ferramentas do Claude e o motor de gestos.

    O app do Claude pode abrir mais de uma instância do servidor (chat e aba Code).
    Só uma delas consegue registrar os atalhos globais, então a pausa e a prioridade
    do Claude ficam em arquivos na pasta de logs, visíveis para todas as instâncias:

    * ``PAUSED``: existe enquanto o controle está pausado.
    * ``claude-active``: a data de modificação é o instante até o qual o Claude tem prioridade.
    """

    BUSY_LIMIT = 60.0  # teto da prioridade se um processo morrer no meio de uma ação

    def __init__(self, priority_seconds: float, log_dir: str) -> None:
        self.priority_seconds = priority_seconds
        self._paused_local = False
        self._paused_cache = (0.0, False)
        self._busy = 0
        self._last_action = 0.0
        self._last_text = ""
        self._lock = threading.Lock()
        self._log_path = os.path.join(log_dir, "actions.jsonl")
        self._pause_flag = os.path.join(log_dir, "PAUSED")
        self._active_file = os.path.join(log_dir, "claude-active")
        try:
            os.makedirs(log_dir, exist_ok=True)
        except OSError:
            self._log_path = self._pause_flag = self._active_file = ""

    # -- pausa -----------------------------------------------------------
    @property
    def paused(self) -> bool:
        if not self._pause_flag:
            return self._paused_local
        now = time.monotonic()
        if now - self._paused_cache[0] > 0.1:
            self._paused_cache = (now, os.path.exists(self._pause_flag))
        return self._paused_cache[1]

    def set_paused(self, paused: bool) -> None:
        self._paused_local = paused
        if self._pause_flag:
            try:
                if paused:
                    with open(self._pause_flag, "w", encoding="utf-8") as fh:
                        fh.write(time.strftime("%Y-%m-%dT%H:%M:%S"))
                else:
                    try:
                        os.remove(self._pause_flag)
                    except FileNotFoundError:
                        pass
            except OSError:
                self._pause_flag = ""  # sem disco: a pausa vale só para este processo
        self._paused_cache = (time.monotonic(), paused)
        if paused:
            win32_input.release_all()
        self.audit("control", {"paused": paused})

    def toggle_paused(self) -> bool:
        self.set_paused(not self.paused)
        return self.paused

    def clear_stale_pause(self) -> None:
        """Remove uma pausa deixada por uma execução anterior. Chamado por quem detém o atalho."""
        if self._pause_flag and os.path.exists(self._pause_flag):
            self.set_paused(False)

    def check(self) -> None:
        if self.paused:
            raise ControlPaused(
                "O usuário pausou o controle do computador pelo atalho global. "
                "Não tente de novo: avise o usuário e aguarde ele liberar."
            )

    # -- prioridade do Claude sobre os gestos ------------------------------
    def _share_active(self, seconds: float) -> None:
        if not self._active_file:
            return
        until = time.time() + seconds
        try:
            if not os.path.exists(self._active_file):
                open(self._active_file, "w").close()
            os.utime(self._active_file, (until, until))
        except OSError:
            pass

    def mark_action(self, text: str) -> None:
        with self._lock:
            self._last_action = time.monotonic()
            self._last_text = text
        self._share_active(self.priority_seconds)

    @contextlib.contextmanager
    def acting(self, text: str):
        """Marca que o Claude está agindo durante todo o bloco (digitação longa, arrasto)."""
        with self._lock:
            self._busy += 1
            self._last_action = time.monotonic()
            self._last_text = text
        self._share_active(self.BUSY_LIMIT)
        try:
            yield
        finally:
            with self._lock:
                self._busy -= 1
                self._last_action = time.monotonic()
            self._share_active(self.priority_seconds)

    def claude_active(self) -> bool:
        if self._busy > 0 or time.monotonic() - self._last_action < self.priority_seconds:
            return True
        if self._active_file:  # ação feita por outra instância do servidor
            try:
                return time.time() < os.path.getmtime(self._active_file)
            except OSError:
                return False
        return False

    def last_action_text(self, max_age: float = 2.5) -> str:
        with self._lock:
            if time.monotonic() - self._last_action < max_age:
                return self._last_text
        return ""

    # -- registro ----------------------------------------------------------
    def audit(self, tool: str, args: dict) -> None:
        if not self._log_path:
            return
        entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "tool": tool, "args": args}
        try:
            with open(self._log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        except OSError:
            pass


def _parse_hotkey(combo: str) -> tuple[int, int]:
    mods = MOD_NOREPEAT
    vk = 0
    for part in combo.lower().split("+"):
        part = part.strip()
        if part in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif part == "alt":
            mods |= MOD_ALT
        elif part == "shift":
            mods |= MOD_SHIFT
        elif part in ("win", "windows"):
            mods |= MOD_WIN
        else:
            vk = win32_input.key_to_vk(part)
    if not vk:
        raise ValueError(f"Atalho sem tecla principal: {combo!r}")
    return mods, vk


class HotkeyListener:
    """Registra atalhos globais e chama os callbacks numa thread própria."""

    def __init__(self) -> None:
        self._bindings: list[tuple[str, Callable[[], None]]] = []
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self.registered: list[str] = []
        self.failed: list[str] = []
        self._ready = threading.Event()

    def add(self, combo: str, callback: Callable[[], None]) -> None:
        if combo:
            self._bindings.append((combo, callback))

    def start(self) -> None:
        if self._thread or not self._bindings:
            return
        self._thread = threading.Thread(target=self._run, name="hotkeys", daemon=True)
        self._thread.start()
        self._ready.wait(2)

    def stop(self) -> None:
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)

    def _run(self) -> None:
        self._thread_id = kernel32.GetCurrentThreadId()
        callbacks: dict[int, Callable[[], None]] = {}
        for i, (combo, callback) in enumerate(self._bindings, start=1):
            try:
                mods, vk = _parse_hotkey(combo)
            except (ValueError, win32_input.InputError) as exc:
                print(f"[claude-gesture] atalho inválido {combo!r}: {exc}", file=sys.stderr)
                self.failed.append(combo)
                continue
            if user32.RegisterHotKey(None, i, mods, vk):
                callbacks[i] = callback
                self.registered.append(combo)
            else:
                # Já em uso por outro programa (ou por outra instância deste servidor).
                self.failed.append(combo)
        self._ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY and msg.wParam in callbacks:
                try:
                    callbacks[msg.wParam]()
                except Exception as exc:  # o atalho nunca pode derrubar a thread
                    print(f"[claude-gesture] erro no atalho: {exc}", file=sys.stderr)
        for i in callbacks:
            user32.UnregisterHotKey(None, i)


def beep(kind: str = "ok") -> None:
    try:
        import winsound

        winsound.MessageBeep({"ok": 0x40, "warn": 0x30, "stop": 0x10}.get(kind, 0x40))
    except Exception:
        pass
