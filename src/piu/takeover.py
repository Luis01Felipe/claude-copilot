"""O usuário mexe numa tela invisível: o canal entre a janela do mascote e a tela.

Do lado da tela, ``Reins`` recebe os cliques e as teclas e os repete na janela que o usuário está vendo. Do lado do
mascote, ``Grip`` os manda, na ordem, sem prender a janela. O canal é um pipe deste computador, com uma chave nova a
cada tela. Nada do que se digita passa por arquivo nem por registro: pode ser uma senha.

Enquanto a tela está com o usuário, a IA espera. Quando ele devolve, ela é avisada de que algo mudou.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import secrets
import sys
import threading
import time
from multiprocessing.connection import Client, Listener
from pathlib import Path
from typing import Callable

from . import hands, win32_input

CHANNEL, MINE = ".canal", ".meu"  # os arquivos da tela que dizem como falar com ela e que ela está com o usuário


class TakeoverError(RuntimeError):
    """Não deu para mexer na tela."""


class Reins:
    """As rédeas da tela, do lado dela. ``desk`` é o ``desk_worker.Desk``."""

    def __init__(self, desk, base: str) -> None:
        self.desk, self.base = desk, base
        self.held = False
        self.touched = False  # o usuário fez algo desde a última ação da IA
        self.free = threading.Event()
        self.free.set()
        key = secrets.token_bytes(32)
        address = rf"\\.\pipe\piu-tela-{os.path.basename(base)}-{secrets.token_hex(4)}"
        self._listener = Listener(address, family="AF_PIPE", authkey=key)
        Path(base + CHANNEL).write_text(json.dumps({"address": address, "key": key.hex()}), encoding="utf-8")
        threading.Thread(target=self._accept, name="redeas", daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn = self._listener.accept()
            except Exception as exc:  # um cliente sem a chave: o próximo pode ser o certo
                print(f"[piu] canal da tela: {type(exc).__name__}", file=sys.stderr)
                time.sleep(0.1)
                continue
            with contextlib.suppress(OSError, EOFError, ValueError):
                self._serve(conn)
            with contextlib.suppress(OSError):
                conn.close()
            self._let_go()  # devolveu, ou o mascote fechou

    def _serve(self, conn) -> None:
        self.free.clear()
        self.held = True
        with contextlib.suppress(OSError):
            Path(self.base + MINE).touch()
        while True:
            what, *more = conn.recv()
            if what == "largar":
                return
            try:
                self.act(what, *more)
                conn.send("")
            except (hands.HandsError, win32_input.InputError, ValueError, OSError) as exc:
                conn.send(str(exc) or type(exc).__name__)

    def _let_go(self) -> None:
        self.held = False
        with contextlib.suppress(OSError):
            os.remove(self.base + MINE)
        self.free.set()

    def act(self, what: str, *more) -> None:
        """Uma ação do usuário. Os lugares vêm como fração da imagem que ele está vendo."""
        if not self.desk.framed[0]:  # ele chegou antes da primeira imagem
            self.desk.look()
        root, (left, top, width, height) = self.desk.framed
        if not root:
            raise hands.HandsError("Ainda não há janela nesta tela.")

        def spot(fx: float, fy: float) -> tuple[int, int]:
            return left + round(min(max(fx, 0.0), 0.999) * width), top + round(min(max(fy, 0.0), 0.999) * height)

        self.touched = True
        if what == "clique":
            fx, fy, button, again = more
            self.desk._hand = hands.click(root, *spot(fx, fy), button, again=again)
        elif what == "arrasto":
            self.desk._hand = hands.drag(root, spot(*more[:2]), spot(*more[2:]), duration=0.25)
        elif what == "roda":
            fx, fy, turns, sideways = more
            hands.wheel(root, *spot(fx, fy), turns, sideways)
        elif what == "texto":
            hands.write(self.desk._keyboard(root), more[0])
        elif what == "teclas":
            hands.press(self.desk._keyboard(root), win32_input.parse_combo(more[0]))
        else:
            raise ValueError(f"ação desconhecida: {what}")
        self.desk.fresh.set()  # a imagem nova sai já


class Grip:
    """A mão do usuário numa tela, do lado do mascote. ``said`` recebe os erros e ``lost`` avisa que a tela sumiu."""

    def __init__(self, base: str, said: Callable[[str], None], lost: Callable[[], None]) -> None:
        try:
            info = json.loads(Path(base + CHANNEL).read_text(encoding="utf-8"))
            self._conn = Client(info["address"], family="AF_PIPE", authkey=bytes.fromhex(info["key"]))
        except (OSError, EOFError, ValueError, KeyError) as exc:
            raise TakeoverError("Esta tela não deixou você mexer nela. Ela pode ter fechado, ou é de uma versão antiga do Piu: "
                                "reinicie o programa que a abriu.") from exc
        self._said, self._lost = said, lost
        self._todo: queue.Queue = queue.Queue()
        threading.Thread(target=self._send, name="mao", daemon=True).start()

    def do(self, *event) -> None:
        self._todo.put(event)

    def release(self) -> None:
        self._todo.put(("largar",))

    def _send(self) -> None:
        while True:
            event = self._todo.get()
            try:
                self._conn.send(event)
                if event[0] == "largar":
                    self._conn.close()
                    return
                problem = self._conn.recv()
            except (OSError, EOFError):
                self._lost()
                return
            if problem:
                self._said(problem)
