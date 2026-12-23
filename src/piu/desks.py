"""As telas invisíveis abertas pela IA, vistas do servidor MCP: criar, usar, mostrar ao usuário e fechar.

Uma tela nunca fica para trás. Ela fecha, com todos os programas dela, quando:

* a IA pede, no fim da tarefa;
* o prazo sem uso acaba (a tarefa falhou, ou a IA esqueceu);
* o usuário manda, pelo mascote;
* este servidor sai ou morre: o Windows encerra o grupo de processos (``desktops``).

Cada tela deixa em ``logs/telas/`` um arquivo com o que está fazendo e a última imagem: é o que o mascote mostra.
Enquanto o usuário assiste (``Seen.watch``), a própria tela renova a imagem. Nada disso passa pela IA.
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

from . import accounts, system
from .config import PROJECT_ROOT, load_settings
from .desktops import HiddenDesktop
from .steps import ACCOUNTS
from .takeover import CHANNEL, MINE
from .uia import fold, shorten

FOLDER = "telas"
WAITING = "esperando o próximo passo"
WATCHED = 3.0  # segundos que um pedido para assistir vale: se o mascote cair, a tela para de se filmar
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
    working: bool = False  # a IA está no meio de uma sequência nela
    chat: bool = False  # é da IA do mascote: fecha junto com ele
    yours: bool = False  # o usuário está mexendo nela

    def watch(self, log_dir: str) -> None:
        """O usuário está olhando: a tela renova a imagem dela pelos próximos segundos."""
        with contextlib.suppress(OSError):
            Path(log_dir, FOLDER, self.key + ".ver").touch()

    def close(self, log_dir: str) -> None:
        """Pede ao servidor dono da tela que a feche. Se ela já fechou, não deixa um pedido perdido na pasta."""
        base = os.path.join(log_dir, FOLDER, self.key)
        if os.path.exists(base + ".json"):
            with contextlib.suppress(OSError):
                Path(base + ".fechar").touch()


def watched(base: str) -> bool:
    """Alguém está assistindo a esta tela agora?"""
    try:
        return abs(time.time() - os.path.getmtime(base + ".ver")) < WATCHED
    except OSError:
        return False


def _patient(action):
    """Repete por um instante. O Windows recusa trocar um arquivo que alguém lê, e ler um que alguém troca."""
    for _ in range(10):
        try:
            return action()
        except PermissionError:
            time.sleep(0.005)
    return action()


def replace(path: str, data: bytes) -> bool:
    """Troca um arquivo de uma vez. False se não deu."""
    fresh = f"{path}.{os.getpid()}.novo"  # o servidor e a tela gravam a mesma imagem: um rascunho para cada
    with contextlib.suppress(OSError):
        with open(fresh, "wb") as fh:
            fh.write(data)
        _patient(lambda: os.replace(fresh, path))
        return True
    return False


def turn_over(log_dir: str) -> None:
    """A IA do mascote terminou de responder: as telas dela fecham logo, a menos que um ajudante ainda as use."""
    for path in glob.glob(os.path.join(glob.escape(os.path.join(log_dir, FOLDER)), "*.json")):
        with contextlib.suppress(OSError, ValueError):
            with open(path, encoding="utf-8") as fh:
                if json.load(fh).get("chat") not in (None, "", False, "tarefa"):  # a tarefa agendada segue trabalhando
                    Path(path[:-5] + ".fim").touch()


def seen(log_dir: str) -> list[Seen]:
    """As telas invisíveis abertas agora, de todos os servidores. Apaga os rastros dos que já saíram."""
    found = []
    for path in sorted(glob.glob(os.path.join(glob.escape(os.path.join(log_dir, FOLDER)), "*.json"))):
        key = os.path.basename(path)[:-5]
        try:
            data = json.loads(_patient(Path(path).read_bytes))
            alive = psutil.pid_exists(int(data["pid"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if not alive:
            _erase(log_dir, key)
            continue
        base = os.path.join(log_dir, FOLDER, key)
        doing, working = str(data.get("doing", "")), bool(data.get("busy"))
        if working:
            with contextlib.suppress(OSError, ValueError):  # o passo de agora, no meio de uma sequência
                doing = _patient(Path(base + ".passo").read_bytes).decode("utf-8") or doing
        found.append(Seen(key, str(data.get("name", "")), doing, float(data.get("since", 0)),
                          base + ".jpg" if os.path.exists(base + ".jpg") else "", working, bool(data.get("chat")),
                          os.path.exists(base + MINE)))
    return found


def _erase(log_dir: str, key: str) -> None:
    base = os.path.join(log_dir, FOLDER, key)
    for path in (*(base + ending for ending in (".json", ".jpg", ".fechar", ".fim", ".ver", ".passo", CHANNEL, MINE)),
                 *glob.glob(glob.escape(base) + ".*.novo")):
        with contextlib.suppress(OSError):
            os.remove(path)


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

    def __init__(self, name: str, log_dir: str, profile: str = "") -> None:
        """``profile``: a pasta das contas do Piu. Ela fica guardada; a das outras telas é nova e some no fim."""
        self.name, self.log_dir = name, log_dir
        self.lasting = bool(profile)
        self.key = f"{os.getpid()}-{re.sub(r'[^a-z0-9]+', '-', fold(name)).strip('-') or 'x'}"
        self.base = os.path.join(log_dir, FOLDER, self.key)
        self.since = time.time()
        self.used = time.monotonic()
        self.busy = threading.Lock()
        self.closed = False
        self.doing = "abrindo"
        _sweep()
        self.profile = profile or tempfile.mkdtemp(prefix=f"{_PROFILE}{os.getpid()}-")
        os.makedirs(os.path.join(log_dir, FOLDER), exist_ok=True)
        ask_out, self._ask = os.pipe()
        self._reply, reply_in = os.pipe()
        env = dict(os.environ, PYTHONPATH=str(PROJECT_ROOT / "src"), PYTHONUTF8="1", PYTHONIOENCODING="utf-8",
                   OPENBLAS_NUM_THREADS="1")  # sem isto, o numpy reserva meio gigabyte por tela, à toa
        try:
            with open(os.path.join(log_dir, "telas.log"), "ab") as errors:
                self.desktop = HiddenDesktop(
                    [sys.executable, "-m", "piu.desk_worker", name, self.profile, self.base], env, "piu", ask_out, reply_in,
                    errors.fileno(), str(PROJECT_ROOT))
        except BaseException:
            os.close(self._ask)
            os.close(self._reply)
            self._drop_profile()
            raise
        finally:
            os.close(ask_out)
            os.close(reply_in)
        self._asking = os.fdopen(self._ask, "wb")
        self._replies = os.fdopen(self._reply, "rb")
        self.note()

    def note(self, image: str = "") -> None:
        """Atualiza o que o mascote mostra desta tela."""
        with contextlib.suppress(OSError):
            os.remove(self.base + ".passo")
        replace(self.base + ".json", json.dumps({
            "name": self.name, "doing": self.doing, "since": self.since, "pid": os.getpid(),
            "busy": self.doing != WAITING, "chat": os.environ.get("PIU_CHAT", "")}, ensure_ascii=False).encode("utf-8"))
        if image:
            replace(self.base + ".jpg", base64.b64decode(image))

    def ask(self, request: dict, doing: str) -> dict:
        with self.busy:
            if self.closed:
                raise DeskError(f"A tela invisível “{self.name}” já foi fechada.")
            self.used = time.monotonic()
            self.doing = doing
            with contextlib.suppress(OSError):  # a conversa continuou: o aviso de fim não vale mais
                os.remove(self.base + ".fim")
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
            self.doing = WAITING
            self.note(answer.get("image", ""))
            return answer

    def _drop_profile(self) -> None:
        if self.lasting:
            accounts.release(self.profile)
        else:
            threading.Thread(target=_discard, args=(self.profile,), name="limpeza", daemon=True).start()

    def _farewell(self) -> None:
        """Deixa o navegador das contas fechar sozinho, para ele gravar as sessões. Preso numa ação, não espera."""
        if not self.busy.acquire(blocking=False):
            return
        try:
            def talk() -> None:
                with contextlib.suppress(OSError, ValueError):
                    self._asking.write(b'{"leave": true}\n')
                    self._asking.flush()
                    self._replies.readline()

            thread = threading.Thread(target=talk, name="despedida", daemon=True)
            thread.start()
            thread.join(7.0)
        finally:
            self.busy.release()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self.lasting:
            self._farewell()
        self.desktop.close()  # encerra todos os processos: os canos fecham e quem os lê acorda
        for pipe in (self._asking, self._replies):
            with contextlib.suppress(OSError, ValueError):
                pipe.close()
        self._drop_profile()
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
                    desk = self._desks[key] = Desk(name.strip()[:40], self.log_dir,
                                                   self._accounts() if key == ACCOUNTS else "")
                except OSError as exc:
                    raise DeskError(f"O Windows não deixou criar a tela invisível: {exc}") from exc
                if self._guard is None or not self._guard.is_alive():
                    self._guard = threading.Thread(target=self._watch, name="telas", daemon=True)
                    self._guard.start()
            return desk

    @staticmethod
    def _accounts() -> str:
        """A pasta das contas do Piu, reservada para este servidor. Só uma tela a usa de cada vez."""
        where = accounts.folder(load_settings())
        if not accounts.ready(where):
            raise DeskError("O usuário ainda não entrou em nenhuma conta no navegador do Piu. Peça a ele: no mascote, Ajustes, "
                            "Contas do Piu, “Abrir e entrar nas contas”. Depois é só fechar aquele navegador.")
        if not accounts.claim(where):
            raise DeskError("O navegador das contas do Piu está em uso: aberto na tela do usuário, ou por outra conversa sua. "
                            "Espere essa conversa terminar, ou peça ao usuário que feche o navegador do Piu.")
        return where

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
                limit = min(self.idle, self.AFTER) if os.path.exists(desk.base + ".fim") else self.idle
                theirs = desk.busy.locked() or os.path.exists(desk.base + MINE)  # a IA ou o usuário está usando
                if theirs:
                    desk.used = time.monotonic()
                idle = 0.0 if theirs else time.monotonic() - desk.used
                if idle > limit or os.path.exists(desk.base + ".fechar"):
                    desk.close()
