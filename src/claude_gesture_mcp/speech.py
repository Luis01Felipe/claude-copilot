"""Voz do Claude: síntese de fala offline pelas vozes instaladas no Windows (SAPI)."""

from __future__ import annotations

import queue
import sys
import threading
import time
from typing import Callable

SVSF_ASYNC = 1
SVSF_PURGE = 2
ONECORE_VOICES = r"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech_OneCore\Voices"


class SpeechError(RuntimeError):
    pass


class Speaker:
    """Fila de fala numa thread dedicada (os objetos COM do SAPI vivem nela)."""

    def __init__(self, voice: str = "", rate: int = 0, volume: int = 100) -> None:
        self.default_voice = voice
        self.default_rate = rate
        self.default_volume = volume
        self._queue: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._hold = threading.Event()  # pausa pedida: a voz para onde está e continua depois
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._waiting = 0  # falas na fila
        self.speaking = False
        # Chamado na thread da voz quando uma fala começa a sair (para medir o tempo até a voz).
        self.on_start: Callable[[], None] | None = None

    @property
    def busy(self) -> bool:
        """Falando agora ou com falas na fila."""
        return self.speaking or self._waiting > 0

    @property
    def paused(self) -> bool:
        return self._hold.is_set()

    def _ensure(self) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="tts", daemon=True)
                self._thread.start()

    # -- API ---------------------------------------------------------------
    def speak(
        self,
        text: str,
        wait: bool = False,
        interrupt: bool = False,
        voice: str | None = None,
        rate: int | None = None,
        volume: int | None = None,
        timeout: float = 120.0,
    ) -> str:
        """Enfileira a fala. Retorna o nome da voz usada (quando ``wait``) ou ""."""
        text = text.strip()
        if not text:
            raise SpeechError("Texto vazio.")
        self._ensure()
        if interrupt:
            self.stop()
        done = threading.Event()
        result: dict = {}
        with self._lock:
            self._waiting += 1
        self._queue.put(("speak", text, voice, rate, volume, done, result))
        if wait:
            if not done.wait(timeout):
                raise SpeechError("A fala não terminou dentro do tempo limite.")
            if "error" in result:
                raise SpeechError(result["error"])
            return result.get("voice", "")
        return ""

    def stop(self) -> None:
        """Interrompe a fala atual e descarta a fila."""
        keep = []
        try:
            while True:
                item = self._queue.get_nowait()
                if item[0] == "speak":
                    item[5].set()  # libera quem estava esperando esta fala
                    self._left()
                else:
                    keep.append(item)
        except queue.Empty:
            pass
        for item in keep:
            self._queue.put(item)
        self._hold.clear()
        self._stop.set()

    def pause(self) -> None:
        """Cala a voz na hora, sem perder o resto. ``resume`` continua da palavra em que ela parou.

        A pausa do próprio SAPI só faz efeito no fim do trecho em curso, quase um segundo depois. Aqui a
        fala é cortada e, na retomada, dita de novo a partir da palavra interrompida.
        """
        if self.busy:
            self._hold.set()

    def resume(self) -> None:
        self._hold.clear()

    def _left(self) -> None:
        with self._lock:
            self._waiting = max(0, self._waiting - 1)

    def voices(self, timeout: float = 10.0) -> list[dict]:
        self._ensure()
        done = threading.Event()
        result: dict = {}
        self._queue.put(("voices", done, result))
        if not done.wait(timeout):
            raise SpeechError("O mecanismo de voz não respondeu.")
        if "error" in result:
            raise SpeechError(result["error"])
        return result["voices"]

    # -- thread ------------------------------------------------------------
    @staticmethod
    def _tokens(win32com_client) -> list:
        tokens = []
        seen = set()
        try:
            voice = win32com_client.Dispatch("SAPI.SpVoice")
            for tok in voice.GetVoices():
                desc = tok.GetDescription()
                if desc not in seen:
                    seen.add(desc)
                    tokens.append(tok)
        except Exception:
            pass
        try:  # vozes mais novas do Windows 10/11
            cat = win32com_client.Dispatch("SAPI.SpObjectTokenCategory")
            cat.SetId(ONECORE_VOICES, False)
            for tok in cat.EnumerateTokens():
                desc = tok.GetDescription()
                if desc not in seen:
                    seen.add(desc)
                    tokens.append(tok)
        except Exception:
            pass
        return tokens

    @staticmethod
    def _lang(tok) -> str:
        try:
            return tok.GetAttribute("Language").split(";")[0].lower()
        except Exception:
            return ""

    def _pick(self, tokens: list, wanted: str):
        wanted = (wanted or "").strip().lower()
        if wanted:
            for tok in tokens:
                if wanted in tok.GetDescription().lower():
                    return tok
        for tok in tokens:
            if self._lang(tok) == "416":  # pt-BR
                return tok
        return None

    def _run(self) -> None:
        try:
            import pythoncom
            import win32com.client as win32com_client

            pythoncom.CoInitialize()
            voice = win32com_client.Dispatch("SAPI.SpVoice")
            tokens = self._tokens(win32com_client)
        except Exception as exc:
            print(f"[claude-gesture] voz indisponível: {exc}", file=sys.stderr)
            while True:
                item = self._queue.get()
                done, result = (item[5], item[6]) if item[0] == "speak" else (item[1], item[2])
                result["error"] = f"Síntese de voz indisponível neste Windows: {exc}"
                done.set()
                if item[0] == "speak":
                    self._left()

        while True:
            item = self._queue.get()
            if item[0] == "voices":
                _, done, result = item
                try:
                    result["voices"] = [
                        {"name": t.GetDescription(), "lang": self._lang(t)} for t in tokens
                    ]
                except Exception as exc:
                    result["error"] = str(exc)
                done.set()
                continue

            _, text, wanted, rate, volume, done, result = item
            if done.is_set():  # descartado por stop()
                continue
            self._stop.clear()
            self.speaking = True
            self._left()
            try:
                while self._hold.is_set() and not self._stop.is_set():
                    time.sleep(0.02)  # pausada entre uma fala e outra: esta só começa na retomada
                if self._stop.is_set():
                    continue
                tok = self._pick(tokens, wanted if wanted is not None else self.default_voice)
                if tok is not None:
                    try:
                        voice.Voice = tok
                    except Exception:
                        pass
                voice.Rate = max(-10, min(10, self.default_rate if rate is None else rate))
                voice.Volume = max(0, min(100, self.default_volume if volume is None else volume))
                result["voice"] = voice.Voice.GetDescription()
                if self.on_start is not None:
                    try:
                        self.on_start()
                    except Exception:
                        pass
                voice.Speak(text, SVSF_ASYNC)
                while not voice.WaitUntilDone(30):
                    if self._stop.is_set():
                        voice.Speak("", SVSF_ASYNC | SVSF_PURGE)
                        break
                    if self._hold.is_set():
                        try:
                            at = max(0, int(voice.Status.InputWordPosition))
                        except Exception:
                            at = 0
                        voice.Speak("", SVSF_ASYNC | SVSF_PURGE)
                        while self._hold.is_set() and not self._stop.is_set():
                            time.sleep(0.02)
                        text = text[at:]  # a palavra cortada é dita de novo
                        if self._stop.is_set() or not text.strip():
                            break
                        voice.Speak(text, SVSF_ASYNC)
                        continue
                    pythoncom.PumpWaitingMessages()
            except Exception as exc:
                result["error"] = f"Falha na síntese de voz: {exc}"
            finally:
                self.speaking = False
                done.set()
