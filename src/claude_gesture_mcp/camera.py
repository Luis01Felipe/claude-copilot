"""Webcam compartilhada entre o motor de gestos e as fotos pedidas pelo Claude.

A câmera só fica aberta enquanto alguém a está usando (``acquire``/``release``).
"""

from __future__ import annotations

import threading
import time


class CameraError(RuntimeError):
    pass


class Camera:
    def __init__(self, index: int = 0, width: int = 640, height: int = 480) -> None:
        self.index = index
        self.width = width
        self.height = height
        self._users = 0
        self._lock = threading.Lock()
        self._cond = threading.Condition()
        self._frame = None
        self._frame_id = 0
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._error: str | None = None
        self._cap = None

    @property
    def active(self) -> bool:
        return self._users > 0

    def acquire(self) -> None:
        with self._lock:
            self._users += 1
            if self._users > 1:
                return
            try:
                self._open()
            except Exception:
                self._users = 0
                raise

    def release(self) -> None:
        with self._lock:
            if self._users == 0:
                return
            self._users -= 1
            if self._users == 0:
                self._close()

    def _open(self) -> None:
        import cv2

        cap = None
        for backend in (cv2.CAP_DSHOW, cv2.CAP_MSMF, cv2.CAP_ANY):
            cap = cv2.VideoCapture(self.index, backend)
            if cap.isOpened():
                break
            cap.release()
            cap = None
        if cap is None:
            raise CameraError(
                f"Não foi possível abrir a câmera {self.index}. Verifique se ela está conectada, "
                "se outro programa a está usando e se o Windows permite o acesso de apps de "
                "desktop (Configurações > Privacidade e segurança > Câmera)."
            )
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        self._cap = cap
        self._error = None
        self._frame = None
        self._stop.clear()
        self._thread = threading.Thread(target=self._reader, name="camera", daemon=True)
        self._thread.start()

    def _close(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=2)
        self._thread = None
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
            self._cap = None
        with self._cond:
            self._frame = None
            self._cond.notify_all()

    def _reader(self) -> None:
        failures = 0
        cap = self._cap
        while not self._stop.is_set():
            ok, frame = cap.read()
            if not ok or frame is None:
                failures += 1
                if failures > 60:
                    self._error = "A câmera parou de enviar imagens."
                    with self._cond:
                        self._cond.notify_all()
                    return
                time.sleep(0.02)
                continue
            failures = 0
            with self._cond:
                self._frame = frame
                self._frame_id += 1
                self._cond.notify_all()

    def read(self, newer_than: int = 0, timeout: float = 2.0):
        """Devolve (quadro BGR, id) mais novo que ``newer_than``; (None, id) se o tempo esgotar."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._frame is None or self._frame_id <= newer_than:
                if self._error:
                    raise CameraError(self._error)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None, self._frame_id
                self._cond.wait(remaining)
            return self._frame, self._frame_id

    def snapshot(self, warmup_frames: int = 12, timeout: float = 6.0):
        """Abre a câmera se preciso, espera a exposição estabilizar e devolve um quadro BGR."""
        was_active = self.active
        self.acquire()
        try:
            start = self._frame_id
            target = start + (1 if was_active else warmup_frames)
            deadline = time.monotonic() + timeout
            frame = None
            current = start
            while current < target:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                got, current = self.read(newer_than=current, timeout=remaining)
                if got is not None:
                    frame = got
            if frame is None:
                raise CameraError("A câmera abriu, mas não enviou nenhuma imagem.")
            return frame.copy()
        finally:
            self.release()
