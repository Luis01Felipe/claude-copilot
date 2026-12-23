"""Roda um teste numa área de trabalho do Windows separada e invisível (``piu.desktops``).

As janelas que os testes abrem (painel, menus, marcação em tela cheia) nascem nessa área de trabalho: não aparecem
na tela de quem está usando o computador, não roubam o foco e não recebem os cliques dele.

Entrada simulada (SendInput) só funciona na área de trabalho ativa: as suítes que movem o mouse de verdade
continuam rodando na tela.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def available() -> bool:
    return os.name == "nt"


def run(args: list[str], env: dict[str, str], timeout: float) -> tuple[int, str]:
    """Roda ``args`` numa área de trabalho oculta. Devolve (código de saída, saída de texto).

    Código -1 quando o tempo esgota: o processo e os filhos dele são encerrados."""
    from piu.desktops import HiddenDesktop

    with tempfile.TemporaryFile() as out:
        desktop = HiddenDesktop(args, env, "piu-testes", None, out.fileno(), out.fileno())
        try:
            code = desktop.wait(timeout)
        finally:
            desktop.close()
        out.seek(0)
        return -1 if code is None else code, out.read().decode("utf-8", "replace")


def on_user_desktop() -> bool:
    """Este processo está na área de trabalho em que o usuário trabalha?"""
    import ctypes

    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.GetThreadDesktop.restype = ctypes.c_void_p
    name = ctypes.create_unicode_buffer(256)
    desk = ctypes.c_void_p(user32.GetThreadDesktop(kernel32.GetCurrentThreadId()))
    user32.GetUserObjectInformationW(desk, 2, name, ctypes.sizeof(name), None)  # 2 = UOI_NAME
    return name.value.lower() == "default"


def protect() -> None:
    """Rodada direto, na área de trabalho do usuário, uma suíte de mentira não manda clique nem tecla a ninguém.

    As janelas de lá são dele: um Enter perdido envia o rascunho de alguém. Toda tentativa vira erro do teste."""
    if not on_user_desktop():
        return
    from piu import hands, win32_input

    def refuse(*_args, **_more):
        raise AssertionError("este teste tentou agir numa janela de verdade do usuário")

    hands._post = win32_input._send = refuse
