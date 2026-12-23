"""Captura de tela e conversão de coordenadas.

O Claude recebe a tela reduzida (maior lado <= ``screenshot_max_edge``). As
ferramentas de mouse recebem coordenadas *dessa imagem*; ``to_physical`` converte
para pixels físicos usando o quadro (``Frame``) da última captura.
"""

from __future__ import annotations

import io
import os
import threading
import time
from dataclasses import dataclass

import mss
from PIL import Image, ImageDraw

from . import win32_input


class ScreenError(RuntimeError):
    pass


@dataclass(frozen=True)
class Frame:
    monitor: int  # 0 = todos os monitores
    left: int
    top: int
    phys_w: int
    phys_h: int
    img_w: int
    img_h: int

    @property
    def sx(self) -> float:
        return self.phys_w / self.img_w

    @property
    def sy(self) -> float:
        return self.phys_h / self.img_h


_lock = threading.Lock()
_frame: Frame | None = None


def list_monitors() -> list[dict]:
    """Monitores na numeração usada pelas ferramentas (1..N). O índice 0 é o desktop inteiro."""
    with mss.MSS() as sct:
        mons = sct.monitors
    out = []
    for i, m in enumerate(mons):
        out.append(
            {
                "index": i,
                "left": m["left"],
                "top": m["top"],
                "width": m["width"],
                "height": m["height"],
                "primary": bool(m.get("is_primary", False)),
                "all": i == 0,
            }
        )
    return out


def primary_index() -> int:
    mons = list_monitors()
    for m in mons[1:]:
        if m["primary"]:
            return m["index"]
    for m in mons[1:]:
        if m["left"] == 0 and m["top"] == 0:
            return m["index"]
    return 1 if len(mons) > 1 else 0


def monitor_rect(index: int | None) -> dict:
    mons = list_monitors()
    if index is None:
        index = primary_index()
    if index < 0 or index >= len(mons):
        raise ScreenError(f"Monitor {index} não existe. Disponíveis: 0 (todos) a {len(mons) - 1}.")
    return mons[index]


def _fake_screen(left: int, top: int, width: int, height: int) -> Image.Image:
    """Uma tela inventada, com degradê e faixas, para os testes rodarem onde não há tela para capturar.
    Cada ponto depende da posição na área de trabalho: recortes da mesma região batem entre si."""
    import numpy as np

    ys, xs = np.mgrid[top:top + height, left:left + width]
    pixels = np.stack([(xs // 4) % 256, (ys // 4) % 256, ((xs + ys) // 64 % 2) * 200 + 30], axis=-1)
    return Image.fromarray(pixels.astype("uint8"), "RGB")


def _scaled_size(w: int, h: int, max_edge: int) -> tuple[int, int]:
    longest = max(w, h)
    if max_edge <= 0 or longest <= max_edge:
        return w, h
    ratio = max_edge / longest
    return max(1, round(w * ratio)), max(1, round(h * ratio))


def _grab(left: int, top: int, width: int, height: int) -> Image.Image:
    if os.environ.get("PIU_FAKE_SCREEN") == "1":  # testes numa área de trabalho oculta: sem tela
        return _fake_screen(left, top, width, height)
    with mss.MSS() as sct:
        shot = sct.grab({"left": left, "top": top, "width": width, "height": height})
    return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


def _encode(img: Image.Image, fmt: str, quality: int) -> tuple[bytes, str]:
    buf = io.BytesIO()
    if fmt == "png":
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue(), "png"
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue(), "jpeg"


def _draw_cursor(img: Image.Image, x: float, y: float) -> None:
    draw = ImageDraw.Draw(img)
    r = 11
    draw.ellipse((x - r, y - r, x + r, y + r), outline=(255, 0, 200), width=3)
    draw.ellipse((x - r - 2, y - r - 2, x + r + 2, y + r + 2), outline=(255, 255, 255), width=1)
    draw.ellipse((x - 2, y - 2, x + 2, y + 2), fill=(255, 0, 200))


def current_frame(max_edge: int) -> Frame:
    """Quadro em vigor. Sem captura anterior, assume o monitor primário."""
    global _frame
    with _lock:
        if _frame is None:
            m = monitor_rect(None)
            w, h = _scaled_size(m["width"], m["height"], max_edge)
            _frame = Frame(m["index"], m["left"], m["top"], m["width"], m["height"], w, h)
        return _frame


def screenshot(
    monitor: int | None,
    max_edge: int,
    fmt: str = "jpeg",
    quality: int = 80,
    show_cursor: bool = True,
) -> tuple[bytes, str, Frame, tuple[float, float] | None]:
    """Captura um monitor e define o quadro de coordenadas das próximas ações.

    Retorna (bytes, formato, quadro, posição do cursor na imagem ou None).
    """
    global _frame
    m = monitor_rect(monitor)
    img = _grab(m["left"], m["top"], m["width"], m["height"])
    w, h = _scaled_size(m["width"], m["height"], max_edge)
    if (w, h) != img.size:
        img = img.resize((w, h), Image.LANCZOS)
    frame = Frame(m["index"], m["left"], m["top"], m["width"], m["height"], w, h)
    with _lock:
        _frame = frame
    cursor = to_image(*win32_input.get_cursor_pos(), frame=frame)
    if cursor and show_cursor:
        _draw_cursor(img, *cursor)
    data, fmt = _encode(img, fmt, quality)
    return data, fmt, frame, cursor


def zoom(
    x1: float, y1: float, x2: float, y2: float, max_edge: int, fmt: str = "png", quality: int = 90
) -> tuple[bytes, str, tuple[int, int]]:
    """Recorta a região (coordenadas da última captura) em resolução real. Não muda o quadro."""
    ax, ay = to_physical(min(x1, x2), min(y1, y2), max_edge, center=False)
    bx, by = to_physical(max(x1, x2), max(y1, y2), max_edge, center=False)
    width, height = bx - ax, by - ay
    if width < 4 or height < 4:
        raise ScreenError("Região de zoom muito pequena.")
    img = _grab(ax, ay, width, height)
    w, h = _scaled_size(width, height, max_edge)
    if (w, h) != img.size:
        img = img.resize((w, h), Image.LANCZOS)
    elif max(w, h) < 600:  # amplia recortes pequenos para facilitar a leitura
        factor = min(3, max(1, 900 // max(w, h)))
        if factor > 1:
            img = img.resize((w * factor, h * factor), Image.LANCZOS)
    data, fmt = _encode(img, fmt, quality)
    return data, fmt, img.size


def use_frame(frame: Frame) -> None:
    """As próximas coordenadas valem para esta imagem."""
    global _frame
    with _lock:
        _frame = frame


def wait_still(frame: Frame, start: float = 0.45, quiet: float = 0.2, limit: float = 2.5, grab=None) -> float:
    """Espera a tela responder e parar de mudar. Devolve quanto esperou, em segundos.

    ``start`` é o prazo para a primeira mudança: passado ele sem nada mexer, a ação não mudou a tela.
    ``limit`` corta a espera quando algo se move sem parar (vídeo, animação). ``grab``: de onde tirar a imagem,
    quando não é da tela.
    """
    import numpy as np

    def sample():
        image = grab() if grab else _grab(frame.left, frame.top, frame.phys_w, frame.phys_h)
        return np.asarray(image.reduce(max(1, min(image.size) // 135)).convert("L"), dtype=np.int16)

    begin = time.monotonic()
    before, moved, last = sample(), False, begin
    while True:
        time.sleep(0.05)
        now = sample()
        clock = time.monotonic()
        # Um cursor de texto piscando muda uns poucos pontos; uma página, um menu ou uma janela mudam muitos.
        if now.shape != before.shape or np.count_nonzero(np.abs(now - before) > 12) > now.size * 0.0012:
            moved, last = True, clock
        before = now
        if clock - begin >= limit or (clock - last >= quiet if moved else clock - begin >= start):
            return clock - begin


def to_physical(x: float, y: float, max_edge: int, center: bool = True, frame: Frame | None = None) -> tuple[int, int]:
    """Converte coordenadas da última captura (ou de ``frame``) em pixels físicos do desktop virtual."""
    frame = frame or current_frame(max_edge)
    if not (-1 <= x <= frame.img_w + 1 and -1 <= y <= frame.img_h + 1):
        raise ScreenError(
            f"Coordenada ({x}, {y}) fora da última captura ({frame.img_w}x{frame.img_h}). "
            "Use coordenadas da imagem retornada por screenshot."
        )
    off = 0.5 if center else 0.0
    px = frame.left + int((x + off) * frame.sx)
    py = frame.top + int((y + off) * frame.sy)
    px = min(max(px, frame.left), frame.left + frame.phys_w - (1 if center else 0))
    py = min(max(py, frame.top), frame.top + frame.phys_h - (1 if center else 0))
    return px, py


def to_image(px: int, py: int, frame: Frame | None = None, max_edge: int = 1568) -> tuple[float, float] | None:
    """Converte pixels físicos em coordenadas da captura. None se estiver fora do monitor capturado."""
    frame = frame or current_frame(max_edge)
    if not (frame.left <= px < frame.left + frame.phys_w and frame.top <= py < frame.top + frame.phys_h):
        return None
    return round((px - frame.left) / frame.sx), round((py - frame.top) / frame.sy)
