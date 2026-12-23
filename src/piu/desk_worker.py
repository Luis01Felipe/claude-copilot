"""O processo que trabalha dentro de uma tela invisível.

O servidor MCP o abre com ``desks``, já preso à área de trabalho invisível, e conversa por linhas de JSON: um
pedido pela entrada, uma resposta pela saída. As janelas, a interface e as imagens que ele vê são só as desta
tela. Quando a entrada fecha (o servidor saiu), ele sai também.
"""

from __future__ import annotations

import base64
import ctypes
import faulthandler
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

from PIL import Image, ImageDraw

from . import accounts, desks, finder, hands, quiet, signin, steps as steps_mod, system, takeover, uia, win32_input
from .config import load_settings
from .control import KNOWN, ControlError
from .hands import HandsError
from .safety import ControlPaused, ControlState

BROWSERS = accounts.BROWSERS
BROWSER_FLAGS = (
    "--no-first-run", "--no-default-browser-check", "--disable-sync", "--mute-audio", "--hide-crash-restore-bubble",
    "--disable-background-mode", "--force-renderer-accessibility",
    # Sem isto, o navegador acha que está coberto e para de desenhar a página.
    "--disable-features=CalculateNativeWinOcclusion,msImplicitSignin", "--disable-backgrounding-occluded-windows",
    "--window-position=0,0", "--window-size=1280,900",
)
_WEB = re.compile(r"^(https?:|www\.|file:|about:|data:)", re.I)
_PAGES = (".html", ".htm", ".mhtml", ".svg", ".pdf")
_ONLY_THEIRS = "Este programa só abre na tela do usuário. Trabalhe na janela dele com where=\"fundo\"."


class InUserHands(ControlError):
    """O usuário assumiu esta tela: a IA para e espera."""


class _Acting:
    """Uma ação nesta tela: checa a pausa e registra. Não afasta os gestos, porque não toca no mouse."""

    def __init__(self, state: ControlState, desk: str) -> None:
        self.state, self.desk = state, desk

    def __call__(self, name: str, text: str, **args):
        self.state.check()
        self.state.audit(name, {"tela": self.desk, **{k: v for k, v in args.items() if v not in (None, "")}})
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Desk(quiet.Quiet):
    """O controle de dentro da tela invisível: o mesmo do segundo plano, com outro jeito de abrir programas."""

    FRAME = 0.35  # segundos entre duas imagens, enquanto o usuário assiste
    HANDS_ON = 0.1  # e enquanto ele mexe
    WAIT_USER = 90.0  # quanto uma chamada da IA espera o usuário devolver a tela
    FILM_EDGE = 1280
    MARK = 1.5  # segundos que o lugar da última ação fica marcado
    accounts = False  # esta é a tela das contas do Piu
    PATIENCE = 30.0  # a primeira abertura do navegador, com o computador frio ou ocupado, passa dos 12 s

    def __init__(self, acting, max_edge, profile: str, base: str = "", own: bool = False) -> None:
        super().__init__(acting, max_edge, lambda: None, lambda: 0, (ControlPaused, InUserHands), hidden=True)
        self.profile = profile  # a pasta do navegador desta tela, apagada quando ela fecha
        self.accounts = own  # a pasta é a das contas do Piu: fica guardada
        self.taken: set[str] = set()  # programas com janela aberta na tela do usuário
        self.base = base  # o começo do nome dos arquivos que o mascote lê; vazio = ninguém para ver
        self.framed: tuple[int, tuple[int, int, int, int]] = (0, (0, 0, 1, 1))  # a janela da última imagem e o lugar dela
        self.fresh = threading.Event()  # algo mudou: vale tirar a imagem já
        self.reins = takeover.Reins(self, base) if base else None

    def do(self, step, frame, check) -> str:
        if self.reins and self.reins.held:
            raise InUserHands("O usuário assumiu esta tela no meio da sequência. Espere ele devolver: a próxima chamada espera "
                              "por ele e mostra como a tela ficou.")
        if self.base and step.do != "wait":  # na espera, vale mais saber o que ela acabou de fazer
            desks.replace(self.base + ".passo", steps_mod.summary(step).encode("utf-8"))
        return super().do(step, frame, check)

    def film(self) -> None:
        """Enquanto o usuário assiste, renova a imagem desta tela. Não passa pela IA e não gasta tokens."""
        last = b""
        while True:
            hands_on = self.reins is not None and self.reins.held
            if self.fresh.wait(self.HANDS_ON if hands_on else self.FRAME):
                self.fresh.clear()
                time.sleep(0.03)  # a página ainda está desenhando o que mudou
            if not desks.watched(self.base):
                last = b""
                continue
            try:
                image = self.look()
            except Exception:  # a janela fechou ou mudou no meio da foto: a próxima sai
                continue
            # Página parada não regrava o arquivo. Se a troca falhou, o próximo giro tenta de novo.
            if image and image != last and desks.replace(self.base + ".jpg", image):
                last = image

    def look(self) -> bytes:
        """A janela em que a IA está, como ela está agora, com um anel onde a última ação aconteceu."""
        windows = self.windows()
        anchor = self.focus.anchor  # outra thread o troca: uma leitura só
        hwnd = next((w["hwnd"] for w in windows if anchor and w["hwnd"] == anchor.hwnd),
                    windows[0]["hwnd"] if windows else 0)
        if not hwnd:
            return b""
        image, (left, top, width, height) = hands.picture(hwnd)
        self.framed = hwnd, (left, top, width, height)
        scale = min(1.0, self.FILM_EDGE / max(width, height))
        if scale < 1:
            image = image.resize((round(width * scale), round(height * scale)), Image.BILINEAR)
        spot = self.touched
        if spot and time.monotonic() - spot[2] < self.MARK:
            x, y = (spot[0] - left) * scale, (spot[1] - top) * scale
            draw = ImageDraw.Draw(image)
            for radius, color, line in ((17, "#1E2329", 7), (16, "#57CFDC", 4)):  # o contorno escuro vale em página clara
                draw.ellipse((x - radius, y - radius, x + radius, y + radius), outline=color, width=line)
        out = io.BytesIO()
        image.save(out, format="JPEG", quality=78)
        return out.getvalue()

    def open(self, target: str, arguments: str = "", working_dir: str = "", new: bool = False,
             wait: float = 12.0) -> str:
        target = target.strip().strip('"')
        with self.acting("app_launch", f"abrir {target[:40]}", target=target, arguments=arguments):
            command = self._command(target, arguments)
            before = {w["hwnd"]: w["title"] for w in system.list_windows()}
            try:
                started = subprocess.Popen(command, cwd=working_dir or None, stdin=subprocess.DEVNULL,
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError as exc:
                raise ControlError(f"Não consegui abrir {target!r}: {exc.strerror or exc}.") from exc
            began = time.monotonic()
            page = isinstance(command, list) and bool(_WEB.match(command[-1]))
            window = self._arrival(before, wait, started, page)
            if window is None:
                gone = started.poll() is not None
                raise ControlError(f"{target} não abriu nenhuma janela nesta tela em {time.monotonic() - began:.0f} s." + (
                    " O programa saiu logo: ele pode aceitar uma cópia só, que já está aberta na tela do usuário. "
                    "Nesse caso use where=\"fundo\"." if gone else ""))
            if page:
                self._loaded(window["hwnd"], max(began + self.PATIENCE, time.monotonic() + self.PATIENCE / 3))
            self._hand = 0
            self._known = {w["hwnd"] for w in system.list_windows()}
            self.focus.settle(hwnd=window["hwnd"])
            return f"Aberto: {target}. Janela “{uia.shorten(system._title(window['hwnd']) or window['title'], 80)}”."

    def _arrival(self, before: dict[int, str], wait: float, started: subprocess.Popen, page: bool = False) -> dict | None:
        """A janela que o programa abriu. Passado o prazo, segue esperando só se ele ainda estiver carregando."""
        began, handed = time.monotonic(), 0.0
        while (spent := time.monotonic() - began) < wait or (spent < self.PATIENCE and started.poll() is None):
            windows = self.windows()
            fresh = [w for w in windows if w["hwnd"] not in before]
            if fresh:
                time.sleep(0.3)  # a tela de abertura dá lugar à janela de verdade
                return next((w for w in self.windows() if w["hwnd"] not in before), fresh[0])
            changed = [w for w in windows if before.get(w["hwnd"]) != w["title"]]
            if changed:  # o endereço abriu numa aba do navegador que já estava aqui
                return changed[0]
            if page and windows and started.poll() == 0:  # entregou o endereço ao navegador que já estava aqui
                handed = handed or time.monotonic()
                if time.monotonic() - handed > 1.0:  # a aba nova tem o mesmo título da outra
                    return windows[0]
            time.sleep(0.1)
        return None

    def _loaded(self, hwnd: int, until: float) -> None:
        """Espera a página ter algo dentro. Num computador lento, a janela aparece segundos antes dela."""
        bare = 0.0  # desde quando a página está no endereço, mas vazia: pode ser só um desenho
        while time.monotonic() < until:
            try:
                address, full = uia.page(hwnd)
            except uia.UiaError:  # ocupado demais para responder
                address, full = "", False
            if address and address != "about:blank":
                bare = bare or time.monotonic()
                if full or time.monotonic() - bare > self.PATIENCE / 6:
                    return
            time.sleep(0.1)

    def _browser(self, address: str) -> list[str]:
        try:
            name, path = accounts.browser()
        except accounts.AccountsError as exc:
            raise ControlError(str(exc)) from exc
        # O Edge entra sozinho na conta do Windows, até num perfil novo. Como visitante, não: mas ali nada fica guardado.
        guest = ["--guest"] if name == "msedge" and not self.accounts else []
        return [path, f"--user-data-dir={self.profile}", *BROWSER_FLAGS, *guest, *([address] if address else [])]

    def sign_in(self) -> str:
        return signin.sign_in(self) if self.accounts else super().sign_in()

    def leave(self, seconds: float = 5.0) -> bool:
        """Fecha o navegador das contas como o usuário fecharia, para ele guardar o que mudou."""
        until = time.monotonic() + seconds
        for window in self.windows():
            system.window_action(window["hwnd"], "close")
        while (self.windows() or accounts.in_use(self.profile)) and time.monotonic() < until:
            time.sleep(0.05)
        return not accounts.in_use(self.profile)

    def _command(self, target: str, arguments: str) -> list[str] | str:
        """A linha de comando que abre o alvo nesta tela. Recusa o que o Windows abriria na do usuário."""
        if _WEB.match(target):
            return self._browser("https://" + target if target.lower().startswith("www.") else target)
        path = os.path.expandvars(os.path.expanduser(target))
        if finder.is_direct(target) and not os.path.isabs(path):
            raise ControlError(_ONLY_THEIRS)  # ms-settings:, mailto:, shell: e outros endereços do Windows
        if not os.path.isabs(path):
            wanted = uia.fold(re.sub(r"\.exe$", "", target, flags=re.I))
            if wanted in ("navegador", "browser", *BROWSERS, "google chrome", "microsoft edge", "edge"):
                return self._browser(arguments if _WEB.match(arguments) else "")
            path = finder.exe_of(finder.resolve_app(target))
            if not path:
                raise ControlError(f"{target}: programa da Microsoft Store. {_ONLY_THEIRS}")
        if os.path.isdir(path):
            raise ControlError("Pastas só abrem na tela do usuário. Procure arquivos com `file_search`.")
        if not os.path.exists(path):
            raise ControlError(f"Não existe: {path}")
        if path.lower().endswith(_PAGES) and not arguments:
            return self._browser(Path(path).as_uri())
        document = ""
        if not path.lower().endswith((".exe", ".com")):
            document, path = path, finder.exe_for(path)
            if not path:
                raise ControlError(f"O programa que abre {os.path.basename(document)!r} não abre em telas invisíveis. "
                                   "Leia ou edite o arquivo direto, ou use where=\"fundo\".")
        name = os.path.basename(path).lower()
        if re.sub(r"\.exe$", "", name) in BROWSERS:
            return self._browser(Path(document).as_uri() if document else arguments if _WEB.match(arguments) else "")
        if finder.is_console(path):
            raise ControlError(f"{name} é um programa de linha de comando: rode-o no seu terminal, sem tela.")
        if name in self.taken:
            raise ControlError(f"{name} está aberto na tela do usuário, e abrir outra cópia poderia aparecer lá. Trabalhe "
                               "na janela dele com where=\"fundo\".")
        line = subprocess.list2cmdline([path, *([document] if document else [])])
        return f"{line} {arguments}".strip()


def _answer(desk: Desk, state: ControlState, request: dict) -> dict:
    if request.get("leave"):
        return {"ok": desk.leave()}
    desk.taken = {str(name).lower() for name in request.get("taken") or ()}
    ok, report = True, ""
    steps = [steps_mod.Step.model_validate(item) for item in request.get("steps") or ()]
    reins, note, budget = desk.reins, "", 180.0
    if reins:
        began = time.monotonic()
        while not reins.free.wait(0.25):
            state.check()
            if time.monotonic() - began > desk.WAIT_USER:
                return {"ok": False, "windows": [w["title"] for w in desk.windows()], "report": (
                    "O usuário está mexendo nesta tela agora. Não fiz nada. Espere ele devolver, ou fale com ele.")}
        budget -= time.monotonic() - began
        if reins.touched:
            reins.touched = False
            note = "O usuário mexeu nesta tela desde a sua última ação."
    if note and steps and any(step.do not in steps_mod.HARMLESS for step in steps):
        ok, report = False, f"{note} Não fiz nada ainda: veja como ela está e continue daqui."
    elif steps:
        ok, report = desk.run(steps, state.check, budget)
        report = f"{note}\n{report}" if note else report
    out: dict = {"ok": ok, "report": report, "windows": [w["title"] for w in desk.windows()]}
    wants = request.get("shot")
    if wants or (wants is None and (not ok or not steps or steps[-1].do not in steps_mod.TELLS)):
        out["shot"] = True
    if desk.windows():
        try:
            if out.get("shot"):
                desk._still(None)
            data, frame, place = desk.picture()
            out.update(image=base64.b64encode(data).decode("ascii"), title=place["title"],
                       size=[frame.img_w, frame.img_h])
        except (*KNOWN, HandsError) as exc:
            out["blind"] = str(exc)
    return out


def main() -> None:
    faulthandler.enable()  # uma queda dentro do Windows deixa o rastro em logs/telas.log
    win32_input.enable_dpi_awareness()
    name, profile, base = sys.argv[1:4]
    settings = load_settings()
    state = ControlState(settings.claude_priority_seconds, settings.log_dir)
    desk = Desk(_Acting(state, name), lambda: settings.screenshot_max_edge, profile, base, name == steps_mod.ACCOUNTS)
    threading.Thread(target=desk.film, name="filme", daemon=True).start()
    ctypes.windll.kernel32.SetErrorMode(0x1 | 0x2)  # um programa que falha não fica preso numa caixa de erro
    replies = sys.stdout.buffer
    sys.stdout = sys.stderr  # um print perdido não pode virar resposta
    for line in sys.stdin.buffer:
        try:
            answer = _answer(desk, state, json.loads(line))
        except ControlPaused as exc:
            answer = {"ok": False, "report": str(exc), "paused": True}
        except (*KNOWN, HandsError, ValueError) as exc:
            answer = {"ok": False, "report": str(exc)}
        except Exception as exc:
            traceback.print_exc()
            answer = {"ok": False, "report": f"Erro interno ({type(exc).__name__}): {exc}"}
        replies.write(json.dumps(answer, ensure_ascii=False).encode("utf-8") + b"\n")
        replies.flush()


if __name__ == "__main__":
    main()
