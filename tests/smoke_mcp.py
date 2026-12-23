"""Teste de ponta a ponta: sobe o servidor por stdio e exercita as ferramentas de verdade.

ATENÇÃO: move o mouse e digita numa janela de teste própria por ~2 s e, com --camera,
liga a webcam por alguns segundos. Não toque no mouse durante o teste.

Rodar:  .venv\\Scripts\\python.exe tests\\smoke_mcp.py [--camera] [--no-input]
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import base64
import io
import re
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402
from PIL import Image  # noqa: E402

from piu import screen, system, win32_input  # noqa: E402

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, ok, detail))
    print(f"{'ok   ' if ok else 'FALHA'} {name}{' - ' + detail if detail else ''}", flush=True)
    return ok


def text_of(res) -> str:
    return "\n".join(c.text for c in res.content if c.type == "text")


def image_of(res) -> Image.Image | None:
    for c in res.content:
        if c.type == "image":
            return Image.open(io.BytesIO(base64.b64decode(c.data)))
    return None


def is_error(res) -> bool:
    return bool(getattr(res, "is_error", getattr(res, "isError", False)))


class TestWindow:
    """Janela Tk própria: alvo seguro para clique, rolagem e digitação."""

    def __init__(self) -> None:
        self.clicked = 0
        self.wheel = 0
        self.text = ""
        self.ready = threading.Event()
        self.geom: dict = {}
        self._cmd: list = []
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        if not self.ready.wait(10):
            raise RuntimeError("janela de teste não abriu")

    def _run(self) -> None:
        import tkinter as tk

        root = tk.Tk()
        root.title("piu: teste")
        root.geometry("460x240+220+220")
        root.attributes("-topmost", True)
        btn = tk.Button(root, text="CLIQUE AQUI", command=lambda: setattr(self, "clicked", self.clicked + 1),
                        width=24, height=3)
        btn.pack(pady=18)
        var = tk.StringVar()
        entry = tk.Entry(root, textvariable=var, width=44, font=("Segoe UI", 12))
        entry.pack(pady=10)
        root.bind_all("<MouseWheel>", lambda e: setattr(self, "wheel", self.wheel + e.delta))

        def poll() -> None:
            self.text = var.get()
            self.geom = {
                "btn": (btn.winfo_rootx() + btn.winfo_width() // 2, btn.winfo_rooty() + btn.winfo_height() // 2),
                "entry": (entry.winfo_rootx() + entry.winfo_width() // 2,
                          entry.winfo_rooty() + entry.winfo_height() // 2),
                "hwnd": int(root.wm_frame(), 16),
            }
            if btn.winfo_width() > 10:
                self.ready.set()
            if self._cmd:
                root.destroy()
                return
            root.after(30, poll)

        root.after(100, poll)
        root.mainloop()
        # O Tk só aceita ser desfeito na thread que o criou: sem isto, o programa cai ao terminar.
        root = btn = var = entry = poll = None
        gc.collect()

    async def typed(self, text: str, seconds: float = 4.0) -> bool:
        """Espera o texto chegar ao campo: numa máquina ocupada, o Tk recebe as teclas aos poucos."""
        for _ in range(int(seconds / 0.05)):
            if self.text == text:
                return True
            await asyncio.sleep(0.05)
        return False

    def close(self) -> None:
        self._cmd.append("close")
        self.thread.join(3)


async def run(args) -> None:
    win32_input.enable_dpi_awareness()
    # Config própria do teste: sem mascote, para o preview ser a janelinha simples e nada ficar aberto.
    import json
    import os
    import tempfile

    cfg = os.path.join(tempfile.mkdtemp(prefix="piu-smoke-"), "config.json")
    with open(cfg, "w", encoding="utf-8") as fh:
        json.dump({"mascot_enabled": False}, fh)
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "piu"], cwd=str(ROOT),
        env={**os.environ, "PIU_CONFIG": cfg},
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            check("initialize", True, f"servidor {init.server_info.name} {init.server_info.version}")
            tools = (await session.list_tools()).tools
            check("list_tools", len(tools) == 48, f"{len(tools)} ferramentas")

            res = await session.call_tool("screen_info", {})
            info = text_of(res)
            check("screen_info", "Monitores" in info and not is_error(res), f"{info.count(chr(10))} linhas")

            res = await session.call_tool("screenshot", {})
            img = image_of(res)
            meta = text_of(res)
            ok = img is not None and max(img.size) <= 1568 and "imagem" in meta
            check("screenshot", ok, f"{img.size if img else None}, {len(res.content[1].data) * 3 // 4 // 1024} KB")
            m = re.search(r"Monitor (\d+) \| imagem (\d+)x(\d+) \| tela real (\d+)x(\d+)", meta)
            mon = screen.monitor_rect(int(m.group(1)))
            sx, sy = int(m.group(4)) / int(m.group(2)), int(m.group(5)) / int(m.group(3))

            def to_img(px: int, py: int) -> tuple[float, float]:
                return (px - mon["left"]) / sx, (py - mon["top"]) / sy

            res = await session.call_tool("screenshot", {"format": "png", "max_size": 800, "show_cursor": False})
            img = image_of(res)
            check("screenshot png/max_size", img is not None and max(img.size) == 800 and img.format == "PNG",
                  str(img.size if img else None))
            await session.call_tool("screenshot", {})  # volta o quadro para o padrão

            res = await session.call_tool("screen_zoom", {"x1": 100, "y1": 100, "x2": 400, "y2": 300})
            img = image_of(res)
            check("screen_zoom", img is not None and not is_error(res), str(img.size if img else text_of(res)))

            res = await session.call_tool("mouse_click", {"x": 99999, "y": 5})
            check("erro legível para coordenada inválida", is_error(res) and "fora da última captura" in text_of(res),
                  text_of(res)[:70])

            res = await session.call_tool("press_keys", {"keys": "ctrl+teclaquenaoexiste"})
            check("erro legível para tecla inválida", is_error(res) and "Tecla desconhecida" in text_of(res))

            if not args.no_input:
                start = win32_input.get_cursor_pos()
                win = TestWindow()
                try:
                    await asyncio.sleep(0.4)
                    # Outra captura, já com a janela aberta: o Piu recusa o clique se o que ele viu mudou.
                    await session.call_tool("screenshot", {})
                    bx, by = to_img(*win.geom["btn"])
                    res = await session.call_tool("mouse_click", {"x": bx, "y": by})
                    await asyncio.sleep(0.3)
                    check("mouse_click acerta o botão", win.clicked == 1, f"cliques recebidos: {win.clicked}")

                    res = await session.call_tool("mouse_click", {"x": bx, "y": by, "clicks": 2})
                    await asyncio.sleep(0.3)
                    check("duplo clique", win.clicked == 3, f"cliques recebidos: {win.clicked}")

                    res = await session.call_tool("mouse_scroll", {"direction": "down", "amount": 3, "x": bx, "y": by})
                    await asyncio.sleep(0.3)
                    check("mouse_scroll", win.wheel == -360, f"delta recebido: {win.wheel}")

                    res = await session.call_tool("cursor_position", {})
                    pos = re.search(r"Cursor em \((\d+), (\d+)\)", text_of(res))
                    ok = bool(pos) and abs(int(pos.group(1)) - bx) <= 2 and abs(int(pos.group(2)) - by) <= 2
                    check("cursor_position", ok, text_of(res)[:60])

                    ex, ey = to_img(*win.geom["entry"])
                    await session.call_tool("mouse_click", {"x": ex, "y": ey})
                    await asyncio.sleep(0.3)
                    if check("janela de teste em foco", system.foreground_window() == win.geom["hwnd"]):
                        sample = "Olá, ação! çãõé 100% ✓"
                        res = await session.call_tool("type_text", {"text": sample})
                        check("type_text com acentos", await win.typed(sample), f"{win.text!r} {text_of(res)}")

                        await session.call_tool("press_keys", {"keys": "ctrl+a"})
                        await session.call_tool("type_text", {"text": "x"})
                        check("press_keys ctrl+a substitui tudo", await win.typed("x"), repr(win.text))

                        before = system.clipboard_get()
                        res = await session.call_tool("type_text", {"text": "colado ção", "paste": True})
                        check("type_text por colagem", await win.typed("xcolado ção"), repr(win.text))
                        check("área de transferência restaurada", system.clipboard_get() == before)

                        res = await session.call_tool("press_keys", {"keys": "backspace", "repeat": 4,
                                                                     "screenshot_after": True})
                        check("press_keys repeat + screenshot_after",
                              await win.typed("xcolado") and image_of(res) is not None, repr(win.text))

                        res = await session.call_tool("window_focus", {"window": "piu: teste"})
                        check("window_focus por título", "primeiro plano" in text_of(res), text_of(res)[:50])
                finally:
                    win.close()
                    win32_input.move_to(*start)

            res = await session.call_tool("process_list", {"limit": 5, "sort_by": "memory"})
            lines = text_of(res).splitlines()
            check("process_list", len(lines) == 6 and "PID" in lines[0], f"{len(lines) - 1} processos listados")
            res = await session.call_tool("process_list", {"filter": "python", "sort_by": "cpu"})
            check("process_list com filtro", "python" in text_of(res).lower())
            res = await session.call_tool("process_kill", {"pid": 4})
            check("process_kill recusa processo protegido", is_error(res), text_of(res)[:60])

            res = await session.call_tool("window_list", {})
            # Na área de trabalho oculta dos testes não há janela com título: a resposta certa é dizer isso.
            hidden = os.environ.get("PIU_FAKE_SCREEN") == "1"
            check("window_list", "hwnd" in text_of(res) or (hidden and "Nenhuma janela" in text_of(res)),
                  f"{len(text_of(res).splitlines())} janelas")
            res = await session.call_tool("system_info", {})
            check("system_info", "CPU" in text_of(res) and "Memória" in text_of(res))
            res = await session.call_tool("speech_voices", {})
            check("speech_voices", not is_error(res), text_of(res).replace("\n", "; ")[:120])
            res = await session.call_tool("chats_list", {"limit": 3})
            listed = "\n".join(c.text for c in res.content if getattr(c, "text", None))
            check("chats_list responde pelo servidor", not res.is_error and "onversa" in listed, listed[:120])
            res = await session.call_tool("chats_read", {"chat": "claude:nao-existe-00000000"})
            missing = "\n".join(c.text for c in res.content if getattr(c, "text", None))
            check("chats_read com id desconhecido avisa em vez de falhar", not res.is_error and "Não achei" in missing,
                  missing[:120])
            res = await session.call_tool("control_status", {})
            status = text_of(res)
            check("control_status", "liberado" in status,
                  "atalhos registrados" if "NÃO registrado" not in status else "ATALHO NÃO REGISTRADO")
            res = await session.call_tool("wait", {"seconds": 0.2})
            check("wait", "Esperei" in text_of(res))
            res = await session.call_tool("gestures_wait", {"timeout_seconds": 1})
            check("gestures_wait exige gestos ligados", is_error(res))

            if args.camera:
                res = await session.call_tool("gestures_start", {"show_preview": True},
                                              read_timeout_seconds=60)
                started = not is_error(res)
                check("gestures_start", started, text_of(res).replace("\n", " | ")[:140])
                if started:
                    await asyncio.sleep(3)
                    res = await session.call_tool("gestures_status", {})
                    st = text_of(res)
                    fps = re.search(r"\(([\d.]+) fps\)", st)
                    check("motor de gestos processando quadros", bool(fps) and float(fps.group(1)) > 5,
                          st.replace("\n", " | ")[:160])
                    preview = bool(system.user32.FindWindowW(None, "Piu"))
                    check("janela de preview aberta", preview)
                    res = await session.call_tool("camera_snapshot", {"max_size": 320})
                    img = image_of(res)
                    check("camera_snapshot com gestos ligados", img is not None and max(img.size) <= 320,
                          str(img.size if img else text_of(res)))
                    res = await session.call_tool("gestures_stop", {})
                    check("gestures_stop", "desligados" in text_of(res))
                    await asyncio.sleep(0.5)
                    res = await session.call_tool("camera_snapshot", {"max_size": 320}, read_timeout_seconds=30)
                    img = image_of(res)
                    check("camera_snapshot com gestos desligados", img is not None,
                          str(img.size if img else text_of(res)))

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} verificações passaram")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--camera", action="store_true", help="testa também a webcam e o motor de gestos")
    parser.add_argument("--no-input", action="store_true", help="não move o mouse nem digita")
    asyncio.run(run(parser.parse_args()))
