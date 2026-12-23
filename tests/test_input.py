"""Mouse e teclado de verdade: sequências, volta ao campo certo e proteção contra clique no lugar errado.

ATENÇÃO: move o mouse e digita por cerca de um minuto, em janelas de teste próprias. Não use o computador
durante o teste. No GitHub, roda a cada pull request.

Rodar:  .venv\\Scripts\\python.exe tests\\test_input.py
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

from piu import finder, hands, screen, system, win32_input  # noqa: E402

win32_input.MAGIC = 0  # neste processo, a entrada simulada faz o papel do usuário: vai sem a marca do Piu
results: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: object = "") -> bool:
    results.append((name, ok))
    detail = " / ".join(str(detail).splitlines())
    print(f"{'ok   ' if ok else 'FALHA'} {name}{f' - {detail}' if detail else ''}", flush=True)
    return ok


class Chat:
    """Uma janela de teste em outro processo (``janela_teste.py``)."""

    def __init__(self, title: str, x: int, y: int) -> None:
        self.title = title
        self.state: dict = {}
        self.proc = subprocess.Popen([sys.executable, str(ROOT / "tests" / "janela_teste.py"), title, str(x), str(y)],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        threading.Thread(target=self._listen, daemon=True).start()
        self.until(lambda s: s.get("ready"), 30)

    def _listen(self) -> None:
        for line in self.proc.stdout:
            try:
                self.state = json.loads(line)
            except ValueError:
                pass

    def calm(self, quiet: float = 0.7, seconds: float = 8.0) -> None:
        """Espera a janela parar de mudar."""
        end, last, since = time.monotonic() + seconds, None, time.monotonic()
        while time.monotonic() < end and time.monotonic() - since < quiet:
            now = (self.state["message"], self.state["name"], self.state["city"])
            if now != last:
                last, since = now, time.monotonic()
            time.sleep(0.05)

    def until(self, test, seconds: float = 3.0) -> bool:
        limit = time.monotonic() + seconds
        while time.monotonic() < limit:
            if self.state and test(self.state):
                return True
            time.sleep(0.03)
        return False

    def tell(self, **command) -> None:
        self.proc.stdin.write(json.dumps(command) + "\n")
        self.proc.stdin.flush()
        time.sleep(0.25)

    @property
    def hwnd(self) -> int:
        return self.state["hwnd"]

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()


def user_click(point) -> None:
    win32_input.move_to(*point)
    time.sleep(0.05)
    win32_input.click()
    time.sleep(0.2)


def user_types(text: str) -> None:
    win32_input.type_text(text)
    time.sleep(0.2)


def said(res) -> str:
    return "\n".join(c.text for c in res.content if c.type == "text")


def failed(res) -> bool:
    return bool(getattr(res, "is_error", False))


async def main_async() -> None:
    win32_input.enable_dpi_awareness()
    config = os.path.join(tempfile.mkdtemp(prefix="piu-input-"), "config.json")
    Path(config).write_text(json.dumps({"mascot_enabled": False}), encoding="utf-8")
    params = StdioServerParameters(command=sys.executable, args=["-m", "piu"], cwd=str(ROOT),
                                   env={**os.environ, "PIU_CONFIG": config, "PYTHONPATH": str(ROOT / "src")})
    alfa = Chat("Conversa Alfa", 40, 60)
    beta = Chat("Conversa Beta", 520, 60)
    start = win32_input.get_cursor_pos()
    try:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                async def call(name: str, **args):
                    if name == "run_steps":
                        args.setdefault("where", "frente")  # aqui o que se testa é o mouse e o teclado de verdade
                    res = await session.call_tool(name, args)
                    if name == "run_steps" and args["where"] == "frente" and "Não fiz nada ainda" in said(res):
                        res = await session.call_tool(name, args)  # o primeiro pedido de tomar o mouse é devolvido
                    return res

                async def capture():
                    """Uma captura, e a função que leva um ponto da tela para as coordenadas dela."""
                    meta = said(await call("screenshot"))
                    found = re.search(r"Monitor (\d+).*imagem (\d+)x(\d+) \| tela real (\d+)x(\d+)", meta)
                    mon = screen.monitor_rect(int(found.group(1)))
                    sx, sy = int(found.group(4)) / int(found.group(2)), int(found.group(5)) / int(found.group(3))
                    return lambda p: {"x": (p[0] - mon["left"]) / sx, "y": (p[1] - mon["top"]) / sy}

                for part in (sequences(call, capture, alfa), right_place(call, capture, alfa, beta), behind(call, beta),
                             covered_page(call), programs(call)):
                    name = part.__name__
                    try:  # um bloco que quebra não esconde o resultado dos outros
                        await part
                    except Exception:
                        check(f"{name} vai até o fim", False, traceback.format_exc())
    finally:
        alfa.close()
        beta.close()
        win32_input.move_to(*start)


async def sequences(call, capture, alfa: Chat) -> None:
    began = time.monotonic()
    res = await call("run_steps", steps=[
        {"do": "focus", "window": "Conversa Alfa"},
        {"do": "type", "into": "Nome", "text": "Ana Conceição"},
        {"do": "type", "into": "campo Cidade", "text": "São João del-Rei"},
        {"do": "click", "on": "botão Salvar"},
        {"do": "wait_for", "text": "Salvo com sucesso"},
    ])
    spent = time.monotonic() - began
    check("sequência preenche, salva e espera o aviso",
          alfa.until(lambda s: s["saved"] == [["Ana Conceição", "São João del-Rei"]]), said(res))
    check("a sequência inteira leva poucos segundos", spent < 8, f"{spent:.1f} s para 5 passos")
    check("a sequência termina com uma captura", any(c.type == "image" for c in res.content))

    alfa.tell(clear=True)
    res = await call("run_steps", screenshot_after=False, steps=[
        {"do": "type", "into": "Nome", "text": "primeiro"},
        {"do": "click", "on": "botão Inexistente", "timeout": 0.5},
        {"do": "type", "into": "Cidade", "text": "não pode"},
    ])
    report = said(res)
    check("para no primeiro problema", alfa.until(lambda s: s["name"] == "primeiro") and alfa.state["city"] == "", report)
    check("o relatório diz o que faltou", "FALHOU" in report and "Não executados: 3" in report)

    res = await call("run_steps", screenshot_after=False, steps=[
        {"do": "click", "on": "botão Inexistente", "timeout": 0.3, "optional": True},
        {"do": "type", "into": "Cidade", "text": "agora sim", "clear": True},
    ])
    check("passo opcional que falha não interrompe", alfa.until(lambda s: s["city"] == "agora sim"), said(res))

    alfa.tell(clear=True)
    res = await call("run_steps", screenshot_after=False, steps=[
        {"do": "type", "into": "Nome", "text": "Bia"}, {"do": "click", "on": "botão Salvar"},
        {"do": "type", "into": "Nome", "text": "Caio", "clear": True}, {"do": "click", "on": "botão Salvar"},
        {"do": "wait_for", "text": "Salvo com sucesso"},
    ])
    check("entre dois passos, espera o “Salvando” do programa terminar",
          alfa.until(lambda s: s["saved"] == [["Bia", ""], ["Caio", ""]]) and "Esperei “Salvando”" in said(res), said(res))

    to_img = await capture()
    alfa.tell(clear=True)
    await call("run_steps", screenshot_after=False, steps=[
        {"do": "click", **to_img(alfa.state["at"]["message"])},
        {"do": "type", "text": "linha um\nlinha dois", "enter": True},
    ])
    check("mensagem de duas linhas vai num envio só", alfa.until(lambda s: s["sent"] == ["linha um\nlinha dois"]),
          alfa.state["sent"])

    long = "Texto comprido com acentuação: ção, ã, é, ü. " * 12
    began = time.monotonic()
    res = await call("type_text", into="Mensagem", text=long)
    check("digita texto longo sem perder letras", alfa.until(lambda s: s["message"] == long),
          f"{len(long)} caracteres em {time.monotonic() - began:.1f} s")

    found = said(await call("screen_find", query="botão Enviar", window="Conversa Alfa"))
    ref = re.search(r"\b(e\d+) botão “Enviar”", found)
    check("screen_find devolve a referência do botão", bool(ref), found)
    if ref:
        await call("mouse_click", ref=ref.group(1))  # "ref" no lugar de "on": o nome errado também vale
        check("clique pela referência", alfa.until(lambda s: s["sent"][-1:] == [long]))
    text = said(await call("screen_read", window="Conversa Alfa"))
    check("screen_read lê a janela como texto", "Salvar" in text and "Enviar" in text, text[:120])


async def right_place(call, capture, alfa: Chat, beta: Chat) -> None:
    alfa.tell(clear=True)
    beta.tell(clear=True)

    # A IA clica no campo, demora, e nesse meio-tempo o usuário vai responder em outra conversa.
    to_img = await capture()
    await call("mouse_click", **to_img(alfa.state["at"]["message"]))
    time.sleep(0.5)
    user_click(beta.state["at"]["message"])
    user_types("oi, já vou")
    res = await call("type_text", text="resposta da IA", press_enter=True)
    check("volta ao campo certo e envia lá", alfa.until(lambda s: s["sent"] == ["resposta da IA"]), said(res))
    check("a conversa do usuário fica intacta", beta.state["message"] == "oi, já vou" and beta.state["sent"] == [],
          beta.state["message"])
    time.sleep(0.2)
    check("devolve ao usuário a janela dele", system.foreground_window() == beta.hwnd)
    user_types(" agora")
    check("o usuário continua de onde parou", beta.until(lambda s: s["message"] == "oi, já vou agora"),
          beta.state["message"])

    # Continua valendo na ação seguinte, sem novo clique.
    await call("type_text", text="segunda", press_enter=True)
    check("a próxima mensagem também vai para o lugar certo",
          alfa.until(lambda s: s["sent"][-1:] == ["segunda"]) and beta.state["message"] == "oi, já vou agora")

    # Outro campo da mesma janela.
    alfa.tell(clear=True)
    await call("mouse_click", on="campo Cidade", window="Conversa Alfa")
    time.sleep(0.5)
    user_click(alfa.state["at"]["name"])
    res = await call("type_text", text="Olinda")
    check("volta ao campo quando o usuário clica em outro da mesma janela",
          alfa.until(lambda s: s["city"] == "Olinda") and alfa.state["name"] == "", said(res))

    # O usuário interrompe no meio da digitação.
    alfa.tell(clear=True)
    beta.tell(clear=True)
    await call("mouse_click", on="campo Mensagem", window="Conversa Alfa")
    typing = asyncio.create_task(call("type_text", text="palavra " * 400, press_enter=True))
    await asyncio.sleep(0.9)
    await asyncio.to_thread(user_click, beta.state["at"]["message"])
    res = await typing
    check("para se o usuário muda de janela no meio do texto", failed(res) and alfa.state["sent"] == [], said(res)[:140])
    check("quase nada escapa para a outra janela", len(beta.state["message"]) <= 32 and beta.state["sent"] == [],
          repr(beta.state["message"]))

    # Outra janela cobriu o ponto escolhido na captura.
    alfa.calm()  # as teclas do teste anterior ainda podem estar chegando
    alfa.tell(clear=True)
    beta.tell(clear=True)
    system.focus_window(alfa.hwnd)
    time.sleep(0.3)
    to_img = await capture()
    target = to_img(alfa.state["at"]["message"])
    beta.tell(move=[60, 80])
    user_click(beta.state["at"]["name"])
    res = await call("run_steps", screenshot_after=False,
                     steps=[{"do": "click", **target}, {"do": "type", "text": "por baixo", "enter": True}])
    check("clique acha a janela que estava ali na captura",
          alfa.until(lambda s: s["sent"] == ["por baixo"]) and beta.state["message"] == "",
          f"{said(res)} | {alfa.state['sent']} {alfa.state['message']!r} {beta.state['name']!r}")

    # A janela mudou de lugar: o ponto da captura não vale mais.
    beta.tell(move=[520, 60])
    system.focus_window(alfa.hwnd)
    time.sleep(0.3)
    to_img = await capture()
    target = to_img(alfa.state["at"]["message"])
    alfa.tell(move=[40, 200])
    user_click(beta.state["at"]["name"])
    res = await call("mouse_click", **target)
    check("recusa o clique se a janela mudou de lugar", failed(res) and "Não cliquei" in said(res), said(res)[:120])

    # A janela foi fechada.
    await call("mouse_click", on="campo Mensagem", window="Conversa Alfa")
    time.sleep(0.4)
    alfa.close()
    time.sleep(0.6)
    user_click(beta.state["at"]["message"])
    res = await call("type_text", text="perdida", press_enter=True)
    check("não digita em lugar nenhum se a janela fechou",
          failed(res) and beta.state["message"] == "" and beta.state["sent"] == [], said(res)[:140])

    res = await call("type_text", text="onde o usuário pôs o cursor", here=True)
    check("here digita onde o usuário deixou o cursor",
          beta.until(lambda s: s["message"] == "onde o usuário pôs o cursor"), said(res))


class Watch:
    """Vigia, sem parar, a janela da frente e o mouse do usuário enquanto a IA trabalha por trás."""

    def __enter__(self):
        self.fronts, self.spots, self._on = set(), set(), True
        self._thread = threading.Thread(target=self._look, daemon=True)
        self._thread.start()
        return self

    def _look(self) -> None:
        while self._on:
            self.fronts.add(system.foreground_window())
            self.spots.add(win32_input.get_cursor_pos())
            time.sleep(0.005)

    def __exit__(self, *_exc):
        self._on = False
        self._thread.join()
        return False


async def behind(call, beta: Chat) -> None:
    """O usuário escreve numa conversa e a IA, ao mesmo tempo, preenche outra que está escondida atrás dela."""
    alfa = Chat("Conversa Alfa", 40, 60)  # a primeira foi fechada em right_place
    try:
        await _behind(call, alfa, beta)
    finally:
        alfa.close()


async def _behind(call, alfa: Chat, beta: Chat) -> None:
    beta.tell(clear=True, move=[520, 60])
    user_click(beta.state["at"]["message"])  # vem para cima antes de a outra ir para trás dela
    alfa.tell(move=[520, 60])
    user_click(beta.state["at"]["message"])
    check("a janela do usuário está na frente, cobrindo a outra", system.foreground_window() == beta.hwnd)
    phrase = "enquanto isso eu sigo escrevendo por aqui sem parar "

    def keep_typing() -> None:
        for letter in phrase:
            win32_input.type_text(letter)
            time.sleep(0.03)

    typing = threading.Thread(target=keep_typing)
    with Watch() as seen:
        typing.start()
        res = await call("run_steps", where="", steps=[
            {"do": "focus", "window": "Conversa Alfa"},
            {"do": "type", "into": "Nome", "text": "Íris Conceição"}, {"do": "type", "into": "Cidade", "text": "Natal"},
            {"do": "click", "on": "botão Salvar"}, {"do": "wait_for", "text": "Salvo com sucesso"},
            {"do": "type", "into": "Mensagem", "text": "um\ndois", "enter": True},
        ])
        typing.join()
    check("a IA preenche, salva e envia na janela escondida",
          alfa.until(lambda s: s["saved"] == [["Íris Conceição", "Natal"]] and s["sent"] == ["um\ndois"]), said(res))
    check("o usuário continua escrevendo sem perder uma letra", beta.until(lambda s: s["message"] == phrase),
          beta.state["message"])
    check("a janela da frente não muda nem por um instante", seen.fronts == {beta.hwnd}, seen.fronts)
    check("o mouse do usuário não se mexe", len(seen.spots) == 1, seen.spots)

    res = await call("run_steps", where="", steps=[{"do": "click", "on": "campo Nome", "window": "Conversa Alfa"}])
    size = re.search(r"imagem (\d+)x(\d+)", said(res))
    check("a imagem do fim é a da janela escondida", bool(size) and "Conversa Alfa" in said(res), said(res))
    if size:  # um clique avulso, com o mouse de verdade, num ponto dessa imagem: a janela vem para a frente e volta
        left, top, width, height = hands.rect_of(alfa.hwnd)
        x, y = alfa.state["at"]["save"]
        res = await call("mouse_click", x=(x - left) * int(size.group(1)) / width,
                         y=(y - top) * int(size.group(2)) / height)
        check("um clique com o mouse na imagem dela acerta o botão dela, não a janela que está por cima",
              alfa.until(lambda s: len(s["saved"]) == 2) and beta.state["message"] == phrase, said(res))
        check("e devolve ao usuário a janela dele", system.foreground_window() == beta.hwnd, said(res))

    user_click(beta.state["at"]["message"])
    res = await call("run_steps", where="fundo", steps=[{"do": "type", "text": "x", "here": True}])
    check("em “fundo”, o que exige o teclado do usuário é recusado",
          failed(res) or "FALHOU" in said(res), said(res)[:200])


async def covered_page(call) -> None:
    """O navegador do usuário, coberto por outra janela: ele para de desenhar, mas a IA ainda age e lê."""
    path = next(filter(None, map(finder._app_path, ("msedge", "chrome"))), None)
    if not check("há um navegador para testar", bool(path)):
        return
    folder = tempfile.mkdtemp(prefix="piu-navegador-")
    browser = subprocess.Popen([path, f"--user-data-dir={folder}", "--no-first-run", "--no-default-browser-check",
                                # Sem isto, o Edge entra na conta do Windows de quem roda o teste e baixa os dados dela.
                                "--disable-sync", "--disable-features=msImplicitSignin",
                                "--window-position=60,60", "--window-size=900,640", "--new-window",
                                (ROOT / "tests" / "pagina_teste.html").as_uri()])
    cover = None
    try:
        await call("wait_for", window="Cadastro de teste", timeout_seconds=40)
        time.sleep(2)
        cover = Chat("Cobertura", 0, 0)
        cover.tell(size=[1020, 740])
        user_click(cover.state["at"]["message"])
        time.sleep(1.5)
        with Watch() as seen:
            res = await call("run_steps", where="fundo", steps=[
                {"do": "focus", "window": "Cadastro de teste"},
                {"do": "type", "into": "Nome", "text": "João"},
                {"do": "type", "into": "Cidade", "text": "Olinda", "clear": True},
                {"do": "click", "on": "botão Salvar"}, {"do": "wait_for", "text": "Salvo", "timeout": 10},
                {"do": "read", "max_chars": 500}])
        check("age numa página do navegador do usuário, coberta por outra janela", "Salvo: João de Olinda" in said(res),
              said(res))
        check("a janela que o usuário usa continua na frente", seen.fronts == {cover.hwnd} and len(seen.spots) == 1,
              f"{seen.fronts} {seen.spots}")
    finally:
        if cover:
            cover.close()
        for w in system.list_windows():
            if "Cadastro de teste" in w["title"]:
                system.window_action(w["hwnd"], "close")
        browser.terminate()
        for _ in range(20):  # o Windows prende os arquivos por alguns segundos
            shutil.rmtree(folder, ignore_errors=True)
            if not os.path.exists(folder):
                break
            await asyncio.sleep(0.5)


async def programs(call) -> None:
    res = await call("app_launch", target="bloco de notas")
    opened = said(res)
    check("app_launch abre pelo nome em português e espera a janela", not failed(res) and "primeiro plano" in opened,
          opened)
    windows = [w for w in system.list_windows() if "notepad" in w["process"].lower()]
    if check("a janela do programa existe", bool(windows)):
        res = await call("app_launch", target="bloco de notas")
        after = [w for w in system.list_windows() if "notepad" in w["process"].lower()]
        check("aberto de novo, traz a mesma janela", "já estava aberto" in said(res) and len(after) == len(windows),
              said(res))
        for w in after:
            system.window_action(w["hwnd"], "close")
    res = await call("app_launch", target="programa que ninguém tem")
    check("programa que não existe vira uma explicação", failed(res) and "Não achei" in said(res), said(res)[:120])


if __name__ == "__main__":
    asyncio.run(main_async())
    bad = [name for name, ok in results if not ok]
    print(f"\n{len(results) - len(bad)}/{len(results)} verificações passaram")
    sys.exit(1 if bad else 0)
