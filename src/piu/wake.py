"""Palavra de ativação: dizer "Oi {nome}" abre o mascote e o microfone, como "Ok Google" e "E aí, Siri".

Com o ajuste ligado, o microfone fica aberto o tempo todo, mas o áudio não sai do computador e não é
guardado. O detector de voz (Silero) separa as falas. Só o começo de cada fala, menos de 2 segundos, passa
pelo Whisper, aqui mesmo. Se ele for "Oi {nome}", o mascote abre e ouve o pedido. Se a frase continuar
("Oi Piu, abre o bloco de notas"), o resto vira o pedido. Todo o resto do áudio é descartado.

Enquanto o mascote grava ou fala, a escuta solta o microfone e não examina nada.
"""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from typing import Callable

import numpy as np

from .stt import BLOCK, RATE, load_vad, voice_probability
from .talk import plain

GREETINGS = ("oi", "oie", "ola", "ei", "hey", "eai", "alo", "hei")  # sem acento, como sai de ``plain``
START = 0.5  # probabilidade de voz para a fala começar
KEEP = 0.3  # para continuar, basta menos
SILENCE = 0.45  # segundos de silêncio que encerram uma fala
HEAD = 1.8  # segundos do começo da fala que vão para o Whisper
LONGEST = 8.0  # uma fala mais longa que isso é cortada aqui
PRE_ROLL = 0.3  # segundos antes do começo da fala que entram junto (o "oi" começa baixinho)
SHORTEST = 0.25  # menos que isso de voz é estalo, tosse ou porta


def _words(text: str) -> list[tuple[str, int]]:
    """As palavras do texto, sem acento e em minúsculas, com a posição em que cada uma termina."""
    return [(plain(match.group(0)), match.end()) for match in re.finditer(r"[^\W_]+", text or "")]


def _distance(first: str, second: str) -> int:
    """Quantas letras é preciso trocar, tirar ou pôr para ir de uma palavra à outra (Levenshtein)."""
    previous = list(range(len(second) + 1))
    for row, a in enumerate(first, 1):
        current = [row]
        for column, b in enumerate(second, 1):
            current.append(min(previous[column] + 1, current[column - 1] + 1, previous[column - 1] + (a != b)))
        previous = current
    return previous[-1]


def _alike(heard: str, name: str) -> bool:
    """O que o Whisper ouviu parece o nome? Uma letra diferente passa ("Pio" por "Piu"); em nomes longos,
    duas. O começo tem de bater: "Pai" não é "Piu", e "Eric" sozinho não é "Eric Jr"."""
    if not heard or not name:
        return False
    if heard == name:
        return True
    if len(name) <= 2 or heard[:2] != name[:2]:
        return False
    return _distance(heard, name) <= (1 if len(name) <= 6 else 2)


def wake_match(text: str, name: str) -> tuple[bool, str]:
    """(True, resto) quando a fala começa com um cumprimento e o nome do mascote: "Oi Piu", "Olá, Piu",
    "E aí, Piu", "Ei Piu". O resto é o que veio depois, se veio ("abre o bloco de notas"). Só o nome,
    sozinho na fala, também vale."""
    target = [word for word, _end in _words(name)]
    words = _words(text)
    if not target or not words:
        return False, ""
    joined_name = "".join(target)

    def name_at(index: int) -> int | None:
        """Onde termina o nome, se ele começa em ``index`` (dito junto ou separado: "Eric Jr", "ericjr")."""
        for size in (len(target), 1, 2):
            if index + size > len(words):
                continue
            heard = "".join(word for word, _end in words[index:index + size])
            if _alike(heard, joined_name):
                return index + size
        return None

    for start in (0, 1):  # uma palavra solta antes do cumprimento ("é, oi Piu") ainda vale
        if start >= len(words):
            break
        first = words[start][0]
        after = None
        if first in GREETINGS:
            after = start + 1
        elif first == "e" and start + 1 < len(words) and words[start + 1][0] == "ai":
            after = start + 2
        if after is None:
            continue
        end = name_at(after)
        if end is not None:
            rest = text[words[end - 1][1]:].lstrip(" \t\n.,!?;:-–—").rstrip(" \t\n.")
            return True, rest
    end = name_at(0)
    if end is not None and end == len(words):
        return True, ""
    return False, ""


class WakeListener:
    """Escuta o microfone em segundo plano e chama ``on_wake(resto)`` quando ouve "Oi {nome}".

    ``busy()`` diz quando o mascote está usando o microfone ou falando: aí a escuta solta o microfone.
    ``open_stream`` e ``vad`` existem para os testes; por padrão, o microfone padrão do Windows e o Silero.
    """

    def __init__(self, transcriber, name: Callable[[], str], on_wake: Callable[[str], None],
                 busy: Callable[[], bool] = lambda: False, on_error: Callable[[str], None] | None = None,
                 open_stream: Callable[[], object] | None = None, vad="auto") -> None:
        self.transcriber = transcriber
        self.name = name
        self.on_wake = on_wake
        self.busy = busy
        self.on_error = on_error
        self._open_stream = open_stream or _default_stream
        self._vad = vad
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.heard: list[str] = []  # o que o Whisper ouviu nos últimos começos de fala (para os testes)

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="wake-word", daemon=True)
        self._thread.start()

    def stop(self, wait: float = 2.0) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(wait)

    # ----------------------------------------------------------------- escuta
    def _run(self) -> None:
        vad = load_vad() if self._vad == "auto" else self._vad
        stream = None
        warned = False
        try:
            while not self._stop.is_set():
                if self.busy():
                    stream = _close(stream)  # o mascote está gravando ou falando: o microfone é dele
                    time.sleep(0.2)
                    continue
                if stream is None:
                    try:
                        stream = self._open_stream()
                    except Exception as exc:
                        if not warned and self.on_error is not None:
                            self.on_error(f"não consegui abrir o microfone ({str(exc)[:120]})")
                        warned = True
                        self._stop.wait(5.0)
                        continue
                    warned = False
                speech = self._next_speech(stream, vad)
                if speech is not None:
                    self._examine(speech)
        finally:
            _close(stream)

    def _next_speech(self, stream, vad) -> np.ndarray | None:
        """Lê o microfone até uma fala terminar. None se a escuta parou ou o mascote ficou ocupado."""
        before: deque = deque(maxlen=max(1, round(PRE_ROLL * RATE / BLOCK)))
        recent: deque = deque(maxlen=round(1.0 * RATE / BLOCK))
        speech: list[np.ndarray] = []
        noise, voiced_run, silent_run, voiced_total = 0.004, 0, 0, 0
        while not self._stop.is_set():
            if self.busy():
                return None
            data, _overflow = stream.read(BLOCK)
            block = np.asarray(data, dtype=np.float32).reshape(-1)
            recent.append(block)
            if vad is not None:
                try:
                    probability = voice_probability(vad, list(recent), 0.6)
                    voiced = probability >= (KEEP if speech else START)
                except Exception:
                    vad = None
                    continue
            else:
                rms = float(np.sqrt(np.mean(block * block)))
                voiced = rms > (max(0.008, noise * 2.0) if speech else max(0.012, noise * 3.2))
                if not voiced and not speech:
                    noise = 0.95 * noise + 0.05 * rms
            if not speech:
                before.append(block)
                voiced_run = voiced_run + 1 if voiced else 0
                if voiced_run >= 3:  # ~90 ms seguidos: começou uma fala, com um pouco do que veio antes
                    speech = list(before)
                    voiced_total = voiced_run
                    silent_run = 0
                continue
            speech.append(block)
            if voiced:
                voiced_total += 1
                silent_run = 0
            else:
                silent_run += 1
            seconds = len(speech) * BLOCK / RATE
            if silent_run * BLOCK / RATE >= SILENCE or seconds >= LONGEST:
                if voiced_total * BLOCK / RATE < SHORTEST:
                    speech, voiced_run, voiced_total = [], 0, 0
                    continue
                return np.concatenate(speech)
        return None

    def _examine(self, audio: np.ndarray) -> None:
        name = self.name()
        if not name.strip():
            return
        head = audio[:int((HEAD + PRE_ROLL) * RATE)]
        try:
            text = self.transcriber.transcribe_short(head, prompt=f"Oi, {name}.")
        except Exception:
            return
        self.heard = (self.heard + [text])[-10:]
        woke, rest = wake_match(text, name)
        if not woke:
            return
        if len(audio) > len(head) + RATE // 2:  # a frase continuou depois do nome: o resto é o pedido
            try:
                full = self.transcriber.transcribe_short(audio, prompt=f"Oi, {name}.")
                matched, after = wake_match(full, name)
                rest = after if matched else rest
            except Exception:
                pass
        if not self._stop.is_set():
            self.on_wake(rest)


def _default_stream():
    import sounddevice as sd

    stream = sd.InputStream(samplerate=RATE, channels=1, dtype="float32", blocksize=BLOCK)
    stream.start()
    return stream


def _close(stream) -> None:
    if stream is None:
        return None
    for method in ("stop", "close"):
        try:
            getattr(stream, method)()
        except Exception:
            pass
    return None
