"""As telas invisíveis abertas pela IA, vistas do servidor MCP: criar, usar, mostrar ao usuário e fechar.

Uma tela nunca fica para trás. Ela fecha, com todos os programas dela, quando:

* a IA pede, no fim da tarefa;
* o prazo sem uso acaba (a tarefa falhou, ou a IA esqueceu);
* o usuário manda, pelo mascote;
* este servidor sai ou morre: o Windows encerra o grupo de processos (``desktops``).

Cada tela deixa em ``logs/telas/`` um arquivo com o que está fazendo e a última imagem: é o que o mascote mostra.
"""

from __future__ import annotations

import base64
import contextlib
import glob
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import psutil

from . import system
from .config import PROJECT_ROOT
from .desktops import HiddenDesktop
from .uia import fold, shorten

FOLDER = "telas"
_PROFILE = "piu-tela-"


class DeskError(RuntimeError):
    """A tela invisível não pôde ser usada."""


@dataclass(frozen=True)
class Seen:
    """Uma tela invisível, como o mascote a vê."""

    key: str
    name: str
    doing: str
    since: float
    image: str  # caminho da última imagem, ou vazio

    def close(self, log_dir: str) -> None:
        """Pede ao servidor dono da tela que a feche."""
        with contextlib.suppress(OSError):
            Path(log_dir, FOLDER, self.key + ".fechar").touch()


def turn_over(log_dir: str) -> None:
    """A IA do mascote terminou de responder: as telas dela fecham logo, a menos que um ajudante ainda as use."""
    for path in glob.glob(os.path.join(glob.escape(os.path.join(log_dir, FOLDER)), "*.json")):
        with contextlib.suppress(OSError, ValueError):
            with open(path, encoding="utf-8") as fh:
                if json.load(fh).get("chat"):
                    Path(path[:-5] + ".fim").touch()


def seen(log_dir: str) -> list[Seen]:
    """As telas invisíveis abertas agora, de todos os servidores. Apaga os rastros dos que já saíram."""
    found = []
    for path in sorted(glob.glob(os.path.join(glob.escape(os.path.join(log_dir, FOLDER)), "*.json"))):
        key = os.path.basename(path)[:-5]
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            alive = psutil.pid_exists(int(data["pid"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if not alive:
            _erase(log_dir, key)
            continue
        image = os.path.join(log_dir, FOLDER, key + ".jpg")
        found.append(Seen(key, str(data.get("name", "")), str(data.get("doing", "")), float(data.get("since", 0)),
                          image if os.path.exists(image) else ""))
    return found


def _erase(log_dir: str, key: str) -> None:
    for ending in (".json", ".jpg", ".fechar", ".fim", ".json.novo", ".jpg.novo"):
        with contextlib.suppress(OSError):
            os.remove(os.path.join(log_dir, FOLDER, key + ending))


def _discard(folder: str) -> None:
    """Apaga a pasta do navegador de uma tela. O Windows prende os arquivos por alguns segundos depois do fim dele."""
    for _ in range(60):
        shutil.rmtree(folder, ignore_errors=True)
        if not os.path.exists(folder):
            return
        time.sleep(0.5)


def _sweep() -> None:
    """Apaga as pastas de navegador deixadas por um servidor que morreu sem fechar as telas."""
    for path in glob.glob(os.path.join(glob.escape(tempfile.gettempdir()), _PROFILE + "*")):
        owner = os.path.basename(path).removeprefix(_PROFILE).split("-")[0]
        if owner.isdigit() and not psutil.pid_exists(int(owner)):
            shutil.rmtree(path, ignore_errors=True)


class Desk:
    """Uma tela invisível e o processo que trabalha nela."""

    BUDGET = 215.0  # um pouco mais que o teto de uma sequência (180 s) e da espera pela imagem

    def __init__(self, name: str, log_dir: str) -> None:
        self.name, self.log_dir = name, log_dir
        self.key = f"{os.getpid()}-{re.sub(r'[^a-z0-9]+', '-', fold(name)).strip('-') or 'x'}"
        self.since = time.time()
        self.used = time.monotonic()
        self.busy = threading.Lock()
        self.closed = False
        self.doing = "abrindo"
        _sweep()
        self.profile = tempfile.mkdtemp(prefix=f"{_PROFILE}{os.getpid()}-")
        os.makedirs(os.path.join(log_dir, FOLDER), exist_ok=True)
        ask_out, self._ask = os.pipe()
        self._reply, reply_in = os.pipe()
        env = dict(os.environ, PYTHONPATH=str(PROJECT_ROOT / "src"), PYTHONUTF8="1", PYTHONIOENCODING="utf-8",
                   OPENBLAS_NUM_THREADS="1")  # sem isto, o numpy reserva meio gigabyte por tela, à toa
        try:
            with open(os.path.join(log_dir, "telas.log"), "ab") as errors:
                self.desktop = HiddenDesktop(
                    [sys.executable, "-m", "piu.desk_worker", name, self.profile], env, "piu", ask_out, reply_in,
                    errors.fileno(), str(PROJECT_ROOT))
        except BaseException:
            os.close(self._ask)
            os.close(self._reply)
            shutil.rmtree(self.profile, ignore_errors=True)
            raise
        finally:
            os.close(ask_out)
            os.close(reply_in)
        self._asking = os.fdopen(self._ask, "wb")
        self._replies = os.fdopen(self._reply, "rb")
        self.note()

    def note(self, image: str = "") -> None:
        """Atualiza o que o mascote mostra desta tela."""
        base = os.path.join(self.log_dir, FOLDER, self.key)
        files = [(".json", json.dumps({"name": self.name, "doing": self.doing, "since": self.since, "pid": os.getpid(),
                                       "chat": os.environ.get("PIU_CHAT", "")}, ensure_ascii=False).encode("utf-8"))]
        if image:
            files.append((".jpg", base64.b64decode(image)))
        for ending, data in files:
            with contextlib.suppress(OSError):  # o mascote pode estar lendo: a próxima vez atualiza
                with open(base + ending + ".novo", "wb") as fh:
                    fh.write(data)
                os.replace(base + ending + ".novo", base + ending)

    def ask(self, request: dict, doing: str) -> dict:
        with self.busy:
            if self.closed:
                raise DeskError(f"A tela invisível “{self.name}” já foi fechada.")
            self.used = time.monotonic()
            self.doing = doing
            with contextlib.suppress(OSError):  # a conversa continuou: o aviso de fim não vale mais
                os.remove(os.path.join(self.log_dir, FOLDER, self.key + ".fim"))
            self.note()
            box: dict = {}

            def talk() -> None:
                try:
                    self._asking.write(json.dumps(request, ensure_ascii=False).encode("utf-8") + b"\n")
                    self._asking.flush()
                    box["line"] = self._replies.readline()
                except (OSError, ValueError):
                    pass

            thread = threading.Thread(target=talk, name="tela", daemon=True)
            thread.start()
            thread.join(self.BUDGET)
            self.used = time.monotonic()
            try:
                answer = json.loads(box.get("line") or b"")
            except ValueError:
                why = "parou de responder" if thread.is_alive() else "foi encerrada no meio da sequência"
                print(f"[piu] tela {self.name!r} {why}: código {self.desktop.wait(0.2)}, {box}", file=sys.stderr)
                self.close()
                raise DeskError(f"A tela invisível “{self.name}” {why}. Fechei-a com tudo o que havia nela. O último passo "
                                "pode ter acontecido: confira antes de repetir.") from None
            self.doing = "esperando o próximo passo"
            self.note(answer.get("image", ""))
            return answer

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.desktop.close()  # encerra todos os processos: os canos fecham e quem os lê acorda
        for pipe in (self._asking, self._replies):
            with contextlib.suppress(OSError, ValueError):
                pipe.close()
        threading.Thread(target=_discard, args=(self.profile,), name="limpeza", daemon=True).start()
        _erase(self.log_dir, self.key)


class Desks:
    """Todas as telas invisíveis deste servidor."""

    MAX = 4  # cada tela pode ter um navegador inteiro dentro
    ROOM = 0.8 * 2**30  # memória livre para abrir mais uma: um navegador usa cerca de 0,5 GB
    AFTER = 20.0  # segundos sem uso, depois de a IA do mascote terminar de responder

    def __init__(self, log_dir: str, idle_minutes: float = 5.0) -> None:
        self.log_dir = log_dir
        self.idle = max(0.5, float(idle_minutes)) * 60
        self._desks: dict[str, Desk] = {}
        self._lock = threading.Lock()
        self._guard: threading.Thread | None = None

    def _get(self, name: str) -> Desk:
        key = fold(name)
        with self._lock:
            self._drop_closed()
            desk = self._desks.get(key)
            if desk is None:
                if len(self._desks) >= self.MAX:
                    raise DeskError(f"Já há {self.MAX} telas invisíveis abertas: {self._names()}. Continue numa delas ou "
                                    "feche uma com `hidden_screens`.")
                left = system.memory_left()
                if left < self.ROOM:
                    raise DeskError(f"O computador está quase sem memória ({left / 2**30:.1f} GB livres) e um navegador a mais "
                                    "poderia travá-lo. " + (f"Use uma tela já aberta ({self._names()}) ou feche uma com "
                                                            "`hidden_screens`." if self._desks else
                                                            "Trabalhe sem tela invisível, ou peça ao usuário para fechar "
                                                            "algum programa."))
                try:
                    desk = self._desks[key] = Desk(name.strip()[:40], self.log_dir)
                except OSError as exc:
                    raise DeskError(f"O Windows não deixou criar a tela invisível: {exc}") from exc
                if self._guard is None or not self._guard.is_alive():
                    self._guard = threading.Thread(target=self._watch, name="telas", daemon=True)
                    self._guard.start()
            return desk

    def _drop_closed(self) -> None:
        self._desks = {key: desk for key, desk in self._desks.items() if not desk.closed}

    def _names(self) -> str:
        return ", ".join(f"“{desk.name}”" for desk in self._desks.values())

    def run(self, name: str, steps: list[dict], shot: bool | None, doing: str) -> dict:
        taken = sorted({w["process"].lower() for w in system.list_windows()})
        return self._get(name).ask({"steps": steps, "shot": shot, "taken": taken}, shorten(doing, 90))

    def close(self, name: str = "") -> list[str]:
        """Fecha uma tela, ou todas. Devolve os nomes das que fechou."""
        with self._lock:
            self._drop_closed()
            wanted = [desk for key, desk in self._desks.items() if not name or key == fold(name)]
        for desk in wanted:
            desk.close()
        with self._lock:
            self._drop_closed()
        return [desk.name for desk in wanted]

    def open_now(self) -> list[Desk]:
        with self._lock:
            self._drop_closed()
            return list(self._desks.values())

    def _watch(self) -> None:
        """Fecha as telas esquecidas e as que o usuário mandou fechar. Só roda enquanto houver tela aberta."""
        while True:
            time.sleep(0.5)
            with self._lock:
                self._drop_closed()
                desks = list(self._desks.values())
                if not desks:
                    self._guard = None
                    return
            for desk in desks:
                base = os.path.join(self.log_dir, FOLDER, desk.key)
                limit = min(self.idle, self.AFTER) if os.path.exists(base + ".fim") else self.idle
                idle = 0.0 if desk.busy.locked() else time.monotonic() - desk.used
                if idle > limit or os.path.exists(base + ".fechar"):
                    desk.close()
