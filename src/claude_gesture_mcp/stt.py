"""Microfone do mascote: grava, detecta o fim da fala e transcreve com Whisper, tudo local.

O áudio não sai do computador. O modelo fica em ``models/whisper-<tamanho>`` e é carregado
uma vez, em segundo plano, quando o mascote abre.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Callable

import numpy as np

from .config import PROJECT_ROOT, Settings

RATE = 16000
BLOCK = 480  # 30 ms


class SttError(RuntimeError):
    pass


def model_dir(size: str) -> str:
    return str(PROJECT_ROOT / "models" / f"whisper-{size}")


def model_ready(size: str) -> bool:
    return os.path.isfile(os.path.join(model_dir(size), "model.bin"))


def mic_name() -> str | None:
    """Nome do microfone padrão do Windows, ou None se não houver nenhum."""
    try:
        import sounddevice as sd

        return str(sd.query_devices(kind="input")["name"])
    except Exception:
        return None


class Transcriber:
    """Whisper (faster-whisper). ``load`` pode demorar alguns segundos; ``transcribe`` espera por ele."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._model = None
        self._lock = threading.Lock()
        self.error: str | None = None

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def load(self) -> None:
        with self._lock:
            if self._model is not None:
                return
            size = self.settings.stt_model
            try:
                from faster_whisper import WhisperModel

                source = model_dir(size) if model_ready(size) else size  # sem a pasta, baixa na primeira vez
                device = self.settings.stt_device or "cpu"
                self._model = WhisperModel(
                    source, device=device, compute_type="int8" if device == "cpu" else "float16",
                    cpu_threads=max(2, min(8, (os.cpu_count() or 4) // 2)),
                )
                self.error = None
            except Exception as exc:
                self.error = f"{type(exc).__name__}: {exc}"
                raise SttError(f"Não consegui carregar o Whisper ({self.error}).") from exc

    def preload(self) -> None:
        def work() -> None:
            try:
                self.load()
                # Uma passada em silêncio deixa a primeira transcrição de verdade rápida.
                self.transcribe(np.zeros(RATE // 2, dtype=np.float32))
            except SttError:
                pass

        threading.Thread(target=work, name="whisper-load", daemon=True).start()

    def transcribe(self, audio: np.ndarray) -> str:
        self.load()
        language = self.settings.stt_language or None
        segments, _info = self._model.transcribe(
            audio, language=language, beam_size=3, vad_filter=True, condition_on_previous_text=False,
            initial_prompt="Conversa com o assistente Claude sobre o computador, em português do Brasil."
            if language == "pt" else None,
        )
        return " ".join(segment.text.strip() for segment in segments).strip()


class Endpointer:
    """Decide, bloco a bloco, quando a fala começou e quando acabou (silêncio depois da fala).

    Puro: recebe o nível RMS de cada bloco de 30 ms. O limiar acompanha o ruído do ambiente.
    """

    def __init__(self, silence_seconds: float = 1.0, block_seconds: float = BLOCK / RATE,
                 start_timeout: float = 7.0, max_seconds: float = 60.0) -> None:
        self.block = block_seconds
        self.silence_blocks = max(1, round(silence_seconds / block_seconds))
        self.start_blocks = round(start_timeout / block_seconds)
        self.max_blocks = round(max_seconds / block_seconds)
        self.noise = 0.004
        self.blocks = 0
        self.voiced_run = 0
        self.silent_run = 0
        self.started = False
        self.voiced_total = 0

    @property
    def threshold(self) -> float:
        return max(0.012, self.noise * 3.2)

    def feed(self, rms: float) -> str:
        """Devolve "wait" (ainda sem fala), "speech", "end" (acabou de falar), "timeout" ou "max"."""
        self.blocks += 1
        voiced = rms > self.threshold
        if voiced:
            self.voiced_run += 1
            self.silent_run = 0
            self.voiced_total += 1
            if self.voiced_run >= 4:  # ~120 ms seguidos: é fala, não um estalo
                self.started = True
        else:
            self.voiced_run = 0
            self.silent_run += 1
            if not self.started or self.silent_run > 3:
                self.noise = 0.95 * self.noise + 0.05 * rms  # ruído de fundo, medido fora da fala
        if not self.started:
            return "timeout" if self.blocks >= self.start_blocks else "wait"
        if self.silent_run >= self.silence_blocks:
            return "end"
        if self.blocks >= self.max_blocks:
            return "max"
        return "speech"


class Recorder:
    """Uma gravação por vez: ``start`` abre o microfone; os avisos chegam por ``on_event``.

    Eventos: ("level", 0..1), ("speech",), ("transcribing",), ("text", str),
    ("empty", motivo), ("error", mensagem). Chamados de threads de trabalho.
    """

    def __init__(self, settings: Settings, transcriber: Transcriber, on_event: Callable[..., None]) -> None:
        self.settings = settings
        self.transcriber = transcriber
        self.on_event = on_event
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._cancel = False

    @property
    def active(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.active:
            return
        self._stop.clear()
        self._cancel = False
        self._thread = threading.Thread(target=self._run, name="mic", daemon=True)
        self._thread.start()

    def finish(self) -> None:
        """Para de ouvir agora e transcreve o que já foi dito."""
        self._stop.set()

    def cancel(self) -> None:
        self._cancel = True
        self._stop.set()

    def _run(self) -> None:
        try:
            import sounddevice as sd
        except Exception as exc:
            self.on_event("error", f"Áudio indisponível: {exc}")
            return
        endpoint = Endpointer(self.settings.stt_silence_seconds)
        chunks: list[np.ndarray] = []
        reason = "end"
        try:
            with sd.InputStream(samplerate=RATE, channels=1, dtype="float32", blocksize=BLOCK) as stream:
                last_level = 0.0
                announced = False
                while not self._stop.is_set():
                    data, _overflow = stream.read(BLOCK)
                    mono = data[:, 0].copy()
                    chunks.append(mono)
                    rms = float(np.sqrt(np.mean(mono * mono)))
                    verdict = endpoint.feed(rms)
                    now = time.monotonic()
                    if now - last_level > 0.06:
                        last_level = now
                        self.on_event("level", min(1.0, rms / 0.12))
                    if endpoint.started and not announced:
                        announced = True
                        self.on_event("speech")
                    if verdict in ("end", "timeout", "max"):
                        reason = verdict
                        break
        except Exception as exc:
            self.on_event("error", _mic_error(exc))
            return
        if self._cancel:
            self.on_event("empty", "cancelado")
            return
        if not endpoint.started or endpoint.voiced_total < 6:
            self.on_event("empty", "Não ouvi nada." if reason == "timeout" else "Não ouvi fala.")
            return
        self.on_event("transcribing")
        try:
            text = self.transcriber.transcribe(np.concatenate(chunks))
        except Exception as exc:
            self.on_event("error", str(exc) if isinstance(exc, SttError) else f"Falha ao transcrever: {exc}")
            return
        if text:
            self.on_event("text", text)
        else:
            self.on_event("empty", "Não entendi o que foi dito.")


def _mic_error(exc: Exception) -> str:
    text = str(exc)
    if mic_name() is None:
        return "Nenhum microfone encontrado. Conecte um e escolha-o como padrão no Windows."
    return (
        "O Windows não deixou abrir o microfone. Confira em Configurações > Privacidade > Microfone se "
        f"aplicativos da área de trabalho têm acesso. ({text[:120]})"
    )
