"""Abre o mascote sem janela de terminal.

O ``pythonw.exe`` de um ambiente criado pelo uv é um lançador de console: aberto por um atalho,
ele mostra uma janela de terminal ao lado do mascote. Este módulo sobe o ``pythonw.exe`` do Python
base, que é um programa sem console, e informa o ambiente pela variável ``__PYVENV_LAUNCHER__``,
do mesmo jeito que o lançador oficial do venv faz.

Usa só a biblioteca padrão e não importa o pacote, para poder rodar pelo Python base:

    <base>\\pythonw.exe caminho\\launch.py [--minimized]     (atalhos do Windows)
    python -m claude_gesture_mcp.launch [--minimized]       (mascote.cmd)
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path

MODULE = "claude_gesture_mcp.companion"
RELAUNCHED = "CLAUDE_GESTURE_WINDOWLESS"  # marca o processo que já foi reaberto sem console


def venv_dir() -> Path | None:
    """A pasta do ambiente virtual: o que está em uso ou o que fica junto do código."""
    if sys.prefix != sys.base_prefix and (Path(sys.prefix) / "pyvenv.cfg").is_file():
        return Path(sys.prefix)
    for parent in Path(__file__).resolve().parents:
        for candidate in (parent, parent / ".venv"):
            if (candidate / "pyvenv.cfg").is_file():
                return candidate
    return None


def base_home(venv: Path) -> Path | None:
    """A pasta do Python base, lida da linha ``home`` do pyvenv.cfg."""
    try:
        for line in (venv / "pyvenv.cfg").read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip().lower() == "home" and value.strip():
                return Path(value.strip())
    except OSError:
        pass
    return None


def windowless() -> tuple[str, dict[str, str]]:
    """O executável sem console e as variáveis de ambiente que ligam o ambiente virtual a ele."""
    venv = venv_dir()
    if venv is not None:
        scripts = venv / "Scripts"
        home = base_home(venv)
        base = home / "pythonw.exe" if home is not None else None
        if base is not None and base.is_file():
            return str(base), {"__PYVENV_LAUNCHER__": str(scripts / "pythonw.exe")}
        if (scripts / "pythonw.exe").is_file():
            return str(scripts / "pythonw.exe"), {}
    beside = Path(sys.executable).with_name("pythonw.exe")
    return (str(beside) if beside.is_file() else sys.executable), {}


def command(arguments: list[str] | None = None, env: dict | None = None) -> tuple[list[str], dict[str, str]]:
    """Linha de comando e ambiente para abrir o mascote sem console. ``env`` troca o ambiente de partida."""
    exe, extra = windowless()
    source = os.environ if env is None else env
    env = {key: value for key, value in source.items() if key.upper() != "__PYVENV_LAUNCHER__"}
    env.update(extra)
    env[RELAUNCHED] = "1"
    return [exe, "-m", MODULE, *(arguments or [])], env


def start(arguments: list[str] | None = None, cwd: str | None = None,
          env: dict | None = None) -> subprocess.Popen | None:
    """Abre o mascote num processo solto, sem console. None se o Windows recusar."""
    argv, env = command(arguments, env)
    detached = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    for flags in (detached | 0x01000000, detached):  # com e sem CREATE_BREAKAWAY_FROM_JOB
        try:
            return subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                cwd=cwd, env=env, creationflags=flags, close_fds=True,
            )
        except OSError:
            continue
    return None


def owns_console() -> bool:
    """True quando este processo tem uma janela de console que o Windows abriu só para ele."""
    if sys.platform != "win32" or os.environ.get(RELAUNCHED):
        return False
    kernel32 = ctypes.windll.kernel32
    if not kernel32.GetConsoleWindow():
        return False
    pids = (ctypes.c_uint32 * 32)()
    count = kernel32.GetConsoleProcessList(pids, 32)
    if not 0 < count <= 32:
        return False
    # Só este processo e o lançador do venv (o pai): ninguém abriu um terminal para rodar o mascote.
    return set(pids[:count]) <= {os.getpid(), os.getppid()}


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    return 0 if start(arguments) is not None else 1


if __name__ == "__main__":
    sys.exit(main())
