"""Canal local entre os servidores MCP e o mascote (processo companheiro).

Quando o mascote está aberto, ele é o único dono da câmera e do motor de gestos.
Os servidores MCP (o app do Claude abre mais de um) encaminham as chamadas de gestos
para ele por um named pipe local, autenticado por uma chave aleatória gravada em
``logs/companion.json``. O pipe recusa clientes de rede.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from multiprocessing.connection import Client, Listener
from typing import Any, Callable

import psutil

from . import __version__
from . import launch as launch_mod
from .config import PROJECT_ROOT

ENGINE_METHODS = {
    "start", "stop", "toggle", "snapshot_state", "events_since", "wait_event", "ask", "cancel_ask",
    "grab_frame",
}
ENGINE_PROPS = {"running", "last_event_id"}

# Variáveis da sessão do Claude que não podem vazar para o mascote: o chat dele usa o login
# do próprio usuário, não o canal interno de outra sessão.
_ENV_BLOCK = ("CLAUDECODE", "CLAUDE_CODE_", "CLAUDE_AGENT_SDK_", "ANTHROPIC_")


class CompanionError(RuntimeError):
    pass


def address(log_dir: str) -> str:
    digest = hashlib.sha1(os.path.abspath(log_dir).lower().encode("utf-8")).hexdigest()[:12]
    return rf"\\.\pipe\claude-gesture-{digest}"


def info_path(log_dir: str) -> str:
    return os.path.join(log_dir, "companion.json")


def clean_env(env: dict | None = None) -> dict:
    source = os.environ if env is None else env
    return {k: v for k, v in source.items() if not k.upper().startswith(_ENV_BLOCK)}


def read_info(log_dir: str) -> dict | None:
    try:
        with open(info_path(log_dir), encoding="utf-8") as fh:
            info = json.load(fh)
        if psutil.pid_exists(int(info["pid"])):
            return info
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


_alive: dict[str, tuple[float, dict | None]] = {}


def alive(log_dir: str, max_age: float = 1.0) -> dict | None:
    """Dados do mascote em execução, ou None. O resultado vale por ``max_age`` segundos."""
    now = time.monotonic()
    cached = _alive.get(log_dir)
    if cached and now - cached[0] < max_age:
        return cached[1]
    info = read_info(log_dir)
    _alive[log_dir] = (now, info)
    return info


def outdated(info: dict | None, version: str = __version__) -> bool:
    """O mascote aberto é de outra versão? Acontece quando ele ficou aberto durante uma atualização:
    os atalhos já abrem a versão nova, mas o processo antigo continua com o código antigo."""
    return bool(info) and str(info.get("version") or "") != version


def close_running(log_dir: str, timeout: float = 15.0) -> bool:
    """Pede para o mascote aberto fechar e espera o processo sair. True quando não há mais mascote aberto."""
    info = read_info(log_dir)
    if not info:
        return True
    try:
        call(log_dir, "ui", "quit")
    except CompanionError:
        pass
    try:
        psutil.Process(int(info["pid"])).wait(timeout)
    except psutil.NoSuchProcess:
        pass
    except (psutil.TimeoutExpired, psutil.AccessDenied):
        return False
    _alive.pop(log_dir, None)
    return True


def call(log_dir: str, target: str, method: str, *args: Any, **kwargs: Any) -> Any:
    info = alive(log_dir)
    if not info:
        raise CompanionError("O mascote não está aberto.")
    try:
        with Client(info["address"], family="AF_PIPE", authkey=bytes.fromhex(info["key"])) as conn:
            conn.send((target, method, args, kwargs))
            reply = conn.recv()
    except (OSError, EOFError, ValueError) as exc:
        _alive.pop(log_dir, None)
        raise CompanionError(f"O mascote não respondeu ({type(exc).__name__}).") from exc
    if reply[0] == "ok":
        return reply[1]
    _, kind, message = reply
    if kind == "GestureError":
        from .gestures import GestureError

        raise GestureError(message)
    if kind == "CameraError":
        from .camera import CameraError

        raise CameraError(message)
    raise CompanionError(f"Mascote: {kind}: {message}")


class RemoteEngine:
    """Mesma interface do ``GestureEngine``, executada dentro do mascote."""

    is_remote = True

    def __init__(self, log_dir: str) -> None:
        self._log_dir = log_dir

    @property
    def running(self) -> bool:
        try:
            return bool(call(self._log_dir, "engine", "running"))
        except CompanionError:
            return False

    @property
    def last_event_id(self) -> int:
        return int(call(self._log_dir, "engine", "last_event_id"))

    def __getattr__(self, name: str):
        if name in ENGINE_METHODS:
            return lambda *args, **kwargs: call(self._log_dir, "engine", name, *args, **kwargs)
        raise AttributeError(name)


class CompanionServer:
    """Lado do mascote: atende ``handler(target, method, args, kwargs)`` numa thread por chamada."""

    def __init__(self, log_dir: str, handler: Callable[[str, str, tuple, dict], Any]) -> None:
        self.log_dir = log_dir
        self.handler = handler
        self.address = address(log_dir)
        self._key = secrets.token_bytes(32)
        # Falha com PermissionError se já existe um mascote com este pipe.
        self._listener = Listener(self.address, family="AF_PIPE", authkey=self._key)
        self._closed = False
        os.makedirs(log_dir, exist_ok=True)
        tmp = info_path(log_dir) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"pid": os.getpid(), "address": self.address, "key": self._key.hex(), "version": __version__}, fh)
        os.replace(tmp, info_path(log_dir))

    def start(self) -> None:
        threading.Thread(target=self._accept, name="companion-ipc", daemon=True).start()

    def _accept(self) -> None:
        while not self._closed:
            try:
                conn = self._listener.accept()
            except Exception:  # cliente sem a chave, ou pipe fechando
                if self._closed:
                    return
                time.sleep(0.05)
                continue
            threading.Thread(target=self._serve, args=(conn,), name="companion-call", daemon=True).start()

    def _serve(self, conn) -> None:
        try:
            target, method, args, kwargs = conn.recv()
            try:
                reply = ("ok", self.handler(target, method, args, kwargs))
            except Exception as exc:
                reply = ("err", type(exc).__name__, str(exc))
            conn.send(reply)
        except (OSError, EOFError, ValueError, TypeError):
            pass
        finally:
            conn.close()

    def close(self) -> None:
        self._closed = True
        try:
            os.remove(info_path(self.log_dir))
        except OSError:
            pass
        try:
            self._listener.close()
        except OSError:
            pass


def launch(log_dir: str, wait: float = 15.0) -> bool:
    """Abre o mascote, se ainda não estiver aberto. True quando ele responde."""
    if alive(log_dir, max_age=0):
        return True
    proc = launch_mod.start(cwd=str(PROJECT_ROOT), env=clean_env())
    if proc is None:
        return False
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if alive(log_dir, max_age=0):
            try:
                call(log_dir, "ui", "ping")
                return True
            except CompanionError:
                pass
        if proc.poll() is not None and not alive(log_dir, max_age=0):
            return False  # saiu sem publicar o pipe (ex.: PySide6 ausente)
        time.sleep(0.2)
    return False
