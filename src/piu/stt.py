"""Microfone do mascote: grava, detecta o fim da fala e transcreve com Whisper, tudo local.

O áudio não sai do computador. O modelo fica em ``models/whisper-<tamanho>`` e é carregado
uma vez, em segundo plano, quando o mascote abre.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from typing import Callable

import numpy as np

from .config import PROJECT_ROOT, Settings
from .talk import BargeIn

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
        self._busy = threading.Lock()  # uma transcrição por vez: o ditado e a escuta do "Oi {nome}" dividem o modelo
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
                load_vad()
                # Uma passada em silêncio deixa a primeira transcrição de verdade rápida.
                self.transcribe(np.zeros(RATE // 2, dtype=np.float32))
            except SttError:
                pass

        threading.Thread(target=work, name="whisper-load", daemon=True).start()

    def transcribe(self, audio: np.ndarray) -> str:
        self.load()
        language = self.settings.stt_language or None
        with self._busy:
            segments, _info = self._model.transcribe(
                audio, language=language, beam_size=3, condition_on_previous_text=False,
                # Filtro de voz mais tolerante que o padrão: não descarta trechos ditos baixo.
                vad_filter=True, vad_parameters={"threshold": 0.35, "speech_pad_ms": 500},
                initial_prompt="Conversa com o assistente Claude sobre o computador, em português do Brasil."
                if language == "pt" else None,
            )
            return " ".join(segment.text.strip() for segment in segments).strip()

    def transcribe_short(self, audio: np.ndarray, prompt: str = "") -> str:
        """Transcrição rápida de um trecho curto, já separado pelo detector de voz (a escuta do "Oi {nome}").
        ``prompt`` puxa o Whisper para as palavras esperadas, como o nome do mascote."""
        self.load()
        with self._busy:
            segments, _info = self._model.transcribe(
                audio, language=self.settings.stt_language or None, beam_size=1, condition_on_previous_text=False,
                without_timestamps=True, initial_prompt=prompt or None,
            )
            return " ".join(segment.text.strip() for segment in segments).strip()


class Endpointer:
    """Decide, bloco a bloco, quando a fala começou e quando acabou (silêncio depois da fala).

    Puro: recebe o nível RMS de cada bloco de 30 ms. O limiar acompanha o ruído do ambiente.
    Para começar, a voz precisa passar de um limiar alto; para continuar, basta um mais baixo
    (assim o fim de frase dito baixinho ainda conta como fala). Quem chama pode informar em
    ``feed`` se há voz no bloco (detector de voz); sem isso, vale o nível.

    Em falas longas, a pausa que encerra cresce de ``silence_seconds`` até ``long_silence_seconds``:
    quem dita um texto comprido para para pensar, quem dá um comando curto quer resposta rápida.
    """

    def __init__(self, silence_seconds: float = 1.0, block_seconds: float = BLOCK / RATE,
                 start_timeout: float = 7.0, max_seconds: float = 300.0,
                 long_silence_seconds: float | None = None, long_from_seconds: float = 3.0,
                 long_after_seconds: float = 10.0) -> None:
        self.block = block_seconds
        self.silence = max(block_seconds, silence_seconds)
        self.long_silence = max(self.silence, long_silence_seconds or 0.0)
        self.long_from = long_from_seconds
        self.long_after = max(long_from_seconds + block_seconds, long_after_seconds)
        self.start_blocks = round(start_timeout / block_seconds)
        self.max_blocks = round(max_seconds / block_seconds)
        self.noise = 0.004
        self.noise_cap = 0.0
        self.blocks = 0
        self.voiced_run = 0
        self.silent_run = 0
        self.started = False
        self.voiced_total = 0

    @property
    def threshold(self) -> float:
        """Nível que a voz precisa passar para a fala começar."""
        return max(0.012, self.noise * 3.2)

    @property
    def keep_threshold(self) -> float:
        """Nível que basta para a fala continuar, depois de começada."""
        return max(0.008, self.noise * 2.0)

    @property
    def silence_needed(self) -> float:
        """Segundos de silêncio que encerram a gravação agora (cresce com o tempo de fala)."""
        spoken = self.voiced_total * self.block  # até long_from vale a pausa curta; em long_after, a longa
        grow = max(0.0, min(1.0, (spoken - self.long_from) / (self.long_after - self.long_from)))
        return self.silence + (self.long_silence - self.silence) * grow

    def feed(self, rms: float, voiced: bool | None = None) -> str:
        """Devolve "wait" (ainda sem fala), "speech", "end" (acabou de falar), "timeout" ou "max"."""
        self.blocks += 1
        if voiced is None:
            voiced = rms > (self.keep_threshold if self.started else self.threshold)
        if voiced:
            self.voiced_run += 1
            self.silent_run = 0
            self.voiced_total += 1
            if self.voiced_run >= 4 and not self.started:  # ~120 ms seguidos: é fala, não um estalo
                self.started = True
                self.noise_cap = max(0.004, self.noise * 1.25)
        else:
            self.voiced_run = 0
            self.silent_run += 1
            if not self.started:
                self.noise = 0.95 * self.noise + 0.05 * rms  # ruído de fundo, medido fora da fala
            elif self.silent_run > 10:
                # No meio da fala o ruído é reavaliado devagar e com teto: os trechos baixos entre as
                # palavras não podem subir o limiar até a própria voz deixar de contar como fala.
                self.noise = min(self.noise_cap, 0.98 * self.noise + 0.02 * rms)
        if not self.started:
            return "timeout" if self.blocks >= self.start_blocks else "wait"
        if self.silent_run >= round(self.silence_needed / self.block):
            return "end"
        if self.blocks >= self.max_blocks:
            return "max"
        return "speech"


VAD_STEP = 512  # amostras por janela do detector de voz (32 ms)


def load_vad() -> Callable[[np.ndarray], np.ndarray] | None:
    """Detector de voz (Silero) que acompanha o Whisper. Sem ele, vale só o nível do som."""
    try:
        from faster_whisper.vad import get_vad_model

        return get_vad_model()
    except Exception:
        return None


def voice_probability(vad: Callable[[np.ndarray], np.ndarray], chunks, seconds: float) -> float:
    """Probabilidade de haver voz no fim de ``chunks`` (os últimos ``seconds`` de áudio)."""
    wanted = int(seconds * RATE)
    parts, have = [], 0
    for chunk in reversed(chunks):
        parts.append(chunk)
        have += len(chunk)
        if have >= wanted:
            break
    if not parts:
        return 0.0
    tail = np.concatenate(parts[::-1])[-wanted:]
    tail = tail[len(tail) % VAD_STEP:]
    if len(tail) < 4 * VAD_STEP:
        return 0.0  # áudio de menos para o detector opinar: ainda não é fala
    probs = np.asarray(vad(tail), dtype=np.float32).reshape(-1)
    return float(probs[-2:].max())


class Listener:
    """Junta os blocos do microfone e decide quando a fala acabou.

    Com o detector de voz, é ele quem diz se cada bloco tem voz: ouve fala baixa que o nível do
    som não alcança e ignora barulho que não é voz. Sem ele, vale o nível (``Endpointer``).
    """

    START = 0.5  # probabilidade de voz para a fala começar
    KEEP = 0.3  # para continuar, basta menos
    CONTEXT = 1.5  # segundos de áudio que o detector examina a cada bloco

    def __init__(self, settings: Settings, vad: Callable[[np.ndarray], np.ndarray] | None = None,
                 silence: float | None = None, start_timeout: float | None = None) -> None:
        """``silence`` e ``start_timeout`` trocam, para esta gravação, a pausa que encerra a fala e o
        tempo de espera pelo começo dela (o modo conversa usa valores próprios)."""
        silence = settings.stt_silence_seconds if silence is None else silence
        self.endpoint = Endpointer(
            silence, max_seconds=settings.stt_max_seconds,
            long_silence_seconds=max(silence, settings.stt_long_silence_seconds),
            **({} if start_timeout is None else {"start_timeout": start_timeout}),
        )
        self.vad = vad
        self.chunks: list[np.ndarray] = []

    def audio(self) -> np.ndarray:
        return np.concatenate(self.chunks) if self.chunks else np.zeros(0, dtype=np.float32)

    def preload(self, chunks: list[np.ndarray]) -> None:
        """Começa com um trecho já gravado em que a fala já tinha começado (o usuário falou por cima
        da voz do mascote): nada do que ele disse se perde."""
        self.chunks = list(chunks)
        endpoint = self.endpoint
        endpoint.started = True
        endpoint.voiced_total = max(endpoint.voiced_total, 6)
        endpoint.noise_cap = max(0.004, endpoint.noise * 1.25)

    def voice_probability(self) -> float | None:
        """Probabilidade de haver voz no fim do áudio recebido até agora, ou None sem detector."""
        if self.vad is None:
            return None
        try:
            return voice_probability(self.vad, self.chunks, self.CONTEXT)
        except Exception:
            self.vad = None  # detector com defeito: segue só com o nível do som
            return None

    def feed(self, mono: np.ndarray) -> tuple[str, float]:
        """Recebe um bloco de áudio. Devolve (veredito do ``Endpointer``, nível RMS do bloco)."""
        self.chunks.append(mono)
        rms = float(np.sqrt(np.mean(mono * mono)))
        probability = self.voice_probability()
        voiced = None if probability is None else probability >= (self.KEEP if self.endpoint.started else self.START)
        return self.endpoint.feed(rms, voiced), rms


class Take:
    """O estado de uma gravação. Cada uma tem o seu: cancelar ou começar outra não mexe nas demais."""

    def __init__(self, guard: bool = False, plan: tuple = (None, None, None, None)) -> None:
        self.phase = "guard" if guard else "listen"
        self.plan = plan
        self.stop = threading.Event()
        self.skip = threading.Event()  # para de vigiar e ouve já
        self.released = threading.Event()  # o microfone já foi fechado
        self.over = False  # o resultado já foi avisado, ou desistiram dela: nada mais é avisado
        self.paused = False  # esta gravação pausou a voz do mascote e ainda não a devolveu
        self.lock = threading.RLock()
        self.thread: threading.Thread | None = None


class Recorder:
    """Uma gravação por vez: ``start`` abre o microfone; os avisos chegam por ``on_event``.

    Eventos: ("level", 0..1), ("speech",), ("transcribing", tempos), ("text", str),
    ("empty", motivo), ("error", mensagem). Chamados de threads de trabalho, menos o
    ("empty", "cancelado"), que sai de dentro de ``cancel``.

    No modo conversa, ``start(watch=...)`` começa antes: enquanto o mascote responde, o microfone
    vigia se o usuário fala por cima da voz dele (``phase`` "guard") e, quando a resposta acaba ou é
    interrompida, passa a ouvir (``phase`` "listen"). Eventos a mais: ("barge", "pause" | "resume" |
    "confirm") e ("listening", veio de uma interrupção?).
    """

    GUARD_IDLE = 2.0  # com o mascote calado por este tempo no meio da resposta, o microfone fecha
    PREROLL = 0.3  # áudio guardado de antes do começo da interrupção
    SKIP = 0.3  # ao passar a ouvir, descarta este tanto: o fim da voz do mascote e o bipe

    def __init__(self, settings: Settings, transcriber: Transcriber, on_event: Callable[..., None]) -> None:
        self.settings = settings
        self.transcriber = transcriber
        self.on_event = on_event
        self._take: Take | None = None
        self.serial = 0  # muda a cada cancelamento: um aviso já a caminho da interface fica velho

    @property
    def active(self) -> bool:
        take = self._take
        return take is not None and not take.over and take.thread is not None and take.thread.is_alive()

    @property
    def phase(self) -> str:
        """"guard": o mascote está respondendo; "listen": ouvindo o usuário; "idle": livre."""
        return self._take.phase if self.active else "idle"

    @property
    def guarding(self) -> bool:
        """O microfone só vigia a voz do mascote: ainda não é a vez do usuário."""
        return self.phase == "guard"

    @property
    def listening(self) -> bool:
        """O microfone está gravando, ou transcrevendo, o que o usuário disse."""
        return self.phase == "listen"

    def start(self, watch: Callable[[], str] | None = None, silence: float | None = None,
              wait: float | None = None, barge: bool | None = None) -> None:
        """Abre o microfone e ouve uma fala.

        ``watch`` (modo conversa) diz como está a resposta do mascote: "playing" (a voz está saindo),
        "pending" (ainda não acabou) ou "done". Com ele, a gravação só começa quando a resposta acaba
        ou quando o usuário fala por cima dela. ``silence`` é a pausa que encerra a fala e ``wait`` o
        tempo de espera pelo começo dela; sem eles, valem os do ditado comum. ``barge`` liga ou
        desliga, nesta vez, a interrupção pela voz (sem ele, vale ``talk_barge_in``).
        """
        if self.active:
            return
        previous, take = self._take, Take(watch is not None, (watch, silence, wait, barge))
        take.thread = threading.Thread(target=self._run, args=(take, previous), name="mic", daemon=True)
        self._take = take
        take.thread.start()

    def finish(self) -> None:
        """Para de ouvir agora e transcreve o que já foi dito. Com o mascote ainda respondendo, é a
        vez do usuário: passa a ouvir já."""
        take = self._take
        if take is not None:
            (take.skip if self.guarding else take.stop).set()

    def cancel(self) -> None:
        """Desiste da gravação, mesmo que ela já esteja sendo transcrita. O microfone fica livre já:
        quem chamou pode abrir outra em seguida. Se ele só vigiava a voz do mascote, não avisa nada."""
        take = self._take
        if take is None:
            return
        with take.lock:
            if take.over or not self.active:
                take.stop.set()
                return
            take.over = True
            self.serial += 1
            guarding, paused = take.phase == "guard", take.paused
            take.paused = False
            take.stop.set()
        if paused and guarding:
            self.on_event("barge", "resume")  # a voz estava em pausa à espera desta gravação
        if not guarding:
            self.on_event("empty", "cancelado")

    def _tell(self, take: Take, *event) -> None:
        """Avisa um evento da gravação, a menos que já tenham desistido dela."""
        with take.lock:
            if not take.over:
                if event[0] == "barge":
                    take.paused = event[1] != "resume"
                self.on_event(*event)

    def _end(self, take: Take, *event) -> None:
        with take.lock:
            if not take.over:
                take.over = True
                self.on_event(*event)

    @staticmethod
    def _close(stream) -> None:
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    def _guard(self, take: Take, open_stream, watch: Callable[[], str], vad, barge: bool):
        """Enquanto o mascote responde, vigia se o usuário fala por cima da voz dele.

        Devolve (resultado, microfone aberto ou None, áudio já gravado da interrupção ou None). O
        resultado é "listen" (a resposta acabou), "barge" (o usuário interrompeu) ou "stop".
        """
        detector = BargeIn(BLOCK / RATE)
        recent: deque = deque(maxlen=round(5.0 * RATE / BLOCK))
        stream = None
        played = time.monotonic()
        while True:
            if take.stop.is_set():
                return "stop", stream, None
            if take.skip.is_set():
                return "listen", stream, None
            state = watch()
            playing = state == "playing"
            if playing:
                played = time.monotonic()
            if not detector.checking:
                if state == "done":
                    return "listen", stream, None
                if not barge or (not playing and (stream is None or time.monotonic() - played > self.GUARD_IDLE)):
                    # Sem voz saindo não há o que interromper: o microfone fica fechado até ela voltar.
                    self._close(stream)
                    stream = None
                    time.sleep(0.03)
                    continue
            if stream is None:
                stream = open_stream()
                recent.clear()
            data, _overflow = stream.read(BLOCK)
            mono = data[:, 0].copy()
            recent.append(mono)
            rms = float(np.sqrt(np.mean(mono * mono)))
            voiced = None
            if detector.checking and vad is not None:
                try:
                    voiced = voice_probability(vad, recent, Listener.CONTEXT) >= Listener.START
                except Exception:
                    vad = None
            verdict = detector.feed(rms, playing, voiced)
            if verdict in ("pause", "resume"):
                self._tell(take, "barge", verdict)
            elif verdict == "confirm":
                self._tell(take, "barge", "confirm")
                keep = min(len(recent), detector.span + round(self.PREROLL * RATE / BLOCK))
                return "barge", stream, list(recent)[-keep:]

    def _run(self, take: Take, previous: Take | None = None) -> None:
        if previous is not None and previous.thread is not None and previous.thread.is_alive():
            previous.released.wait(1.5)  # a gravação anterior ainda está fechando o microfone
        try:
            self._record(take)
        finally:
            take.released.set()
            take.over = True

    def _record(self, take: Take) -> None:
        try:
            import sounddevice as sd
        except Exception as exc:
            self._end(take, "error", f"Áudio indisponível: {exc}")
            return
        watch, silence, wait, barge = take.plan
        if barge is None:
            barge = bool(self.settings.talk_barge_in)
        vad = load_vad()

        def open_stream():
            stream = sd.InputStream(samplerate=RATE, channels=1, dtype="float32", blocksize=BLOCK)
            stream.start()
            return stream

        stream = None
        reason = "end"
        try:
            listener = Listener(self.settings, vad, silence, wait)
            endpoint = listener.endpoint
            if watch is not None:
                outcome, stream, heard = self._guard(take, open_stream, watch, vad, barge)
                if outcome == "stop":  # ninguém estava esperando uma fala: fecha calado
                    self._close(stream)
                    return
                with take.lock:
                    take.phase = "listen"
                    self._tell(take, "listening", bool(heard))
                if stream is None:
                    stream = open_stream()
                if heard:
                    listener.preload(heard)
                else:
                    for _ in range(round(self.SKIP * RATE / BLOCK)):
                        stream.read(BLOCK)
            else:
                stream = open_stream()
            last_level = 0.0
            announced = False
            while not take.stop.is_set():
                data, _overflow = stream.read(BLOCK)
                verdict, rms = listener.feed(data[:, 0].copy())
                now = time.monotonic()
                if now - last_level > 0.06:
                    last_level = now
                    self._tell(take, "level", min(1.0, rms / 0.12))
                if endpoint.started and not announced:
                    announced = True
                    self._tell(take, "speech")
                if verdict in ("end", "timeout", "max"):
                    reason = verdict
                    break
        except Exception as exc:
            self._close(stream)
            take.released.set()
            self._end(take, "error", _mic_error(exc))
            return
        self._close(stream)
        take.released.set()
        if take.over:
            return
        if not endpoint.started or endpoint.voiced_total < 6:
            self._end(take, "empty", "Não ouvi nada." if reason == "timeout" else "Não ouvi fala.")
            return
        audio = listener.audio()
        # Os tempos servem para medir a espera: quanto silêncio encerrou a fala e quanto áudio há.
        self._tell(take, "transcribing", {"silence": endpoint.silence_needed if reason == "end" else 0.0,
                                          "audio": len(audio) / RATE})
        try:
            text = self.transcriber.transcribe(audio)
        except Exception as exc:
            self._end(take, "error", str(exc) if isinstance(exc, SttError) else f"Falha ao transcrever: {exc}")
            return
        if text:
            self._end(take, "text", text)
        else:
            self._end(take, "empty", "Não entendi o que foi dito.")


def _mic_error(exc: Exception) -> str:
    text = str(exc)
    if mic_name() is None:
        return "Nenhum microfone encontrado. Conecte um e escolha-o como padrão no Windows."
    return (
        "O Windows não deixou abrir o microfone. Confira em Configurações > Privacidade > Microfone se "
        f"aplicativos da área de trabalho têm acesso. ({text[:120]})"
    )
