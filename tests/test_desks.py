"""Segundo plano e telas invisíveis, com programas de verdade e sem mouse nem teclado de verdade.

Cada tela é uma área de trabalho do Windows separada: nada aparece para quem usa o computador. Os testes abrem um
navegador (Chrome, Edge, Brave ou Vivaldi) numa página local e uma janela Qt, e conferem que tudo fecha.

    .venv\\Scripts\\python.exe tests\\test_desks.py
"""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
TMP = Path(tempfile.mkdtemp(prefix="piu-telas-"))
os.environ["PIU_CONFIG"] = str(TMP / "config.json")  # nunca o config.json real
(TMP / "config.json").write_text(json.dumps({"log_dir": str(TMP / "logs"), "hotkey_pause_claude": "",
                                             "hotkey_toggle_gestures": ""}), encoding="utf-8")

import psutil  # noqa: E402

from piu import desk_worker, desks, quiet, server, system, takeover, win32_input  # noqa: E402
from piu import steps as steps_mod  # noqa: E402
from piu.providers import base  # noqa: E402

PAGE = str(ROOT / "tests" / "pagina_teste.html")
WINDOW = str(ROOT / "tests" / "janela_teste.py")
results: list[tuple[str, bool]] = []
first: list[float] = []  # quanto a primeira página levou: diz se o navegador abriu frio


def check(name: str, ok: bool, detail: object = "") -> bool:
    results.append((name, bool(ok)))
    text = " / ".join(str(detail).splitlines())
    print(f"{'ok   ' if ok else 'FALHA'} {name}{f' - {text}' if detail and not ok else ''}", flush=True)
    return bool(ok)


def until(test, seconds: float = 5.0) -> bool:
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        if test():
            return True
        time.sleep(0.05)
    return bool(test())


def programs(pids: list[int]) -> list[psutil.Process]:
    """Os processos destes números, para saber depois se são os mesmos: o Windows reaproveita os números."""
    found = []
    for pid in pids:
        try:
            found.append(psutil.Process(pid))
        except psutil.Error:
            pass
    return found


def run(where: str, *steps: dict, **more) -> tuple[str, int]:
    """Chama a ferramenta como a IA chama. Devolve o texto e quantas imagens vieram."""
    try:
        out = server.run_steps([steps_mod.Step.model_validate(s) for s in steps], where=where, **more)
    except Exception as exc:
        return f"ERRO {type(exc).__name__}: {exc}", 0
    return "\n".join(p.text for p in out if p.type == "text"), sum(p.type == "image" for p in out)


def desk(name: str) -> desks.Desk:
    return next(d for d in server.rt().desks.open_now() if d.name == name)


OPEN = {"do": "open", "target": PAGE}


# ------------------------------------------------------------- sem abrir nada ----
def words() -> None:
    edge, asked = desk_worker.Desk.__new__(desk_worker.Desk), []
    edge.profile, find = "pasta", desk_worker.finder._app_path
    desk_worker.finder._app_path = lambda name: asked.append(name) or ("msedge.exe" if name == "msedge" else "")
    try:
        line = edge._browser("https://exemplo.com")
    finally:
        desk_worker.finder._app_path = find
    check("no Edge, a tela abre como visitante: ele não entra na conta do Windows",
          asked == ["chrome", "msedge"] and "--guest" in line and "--disable-sync" in line, line)

    class Program:
        def __init__(self, alive: bool) -> None:
            self.alive = alive

        def poll(self) -> int | None:
            return None if self.alive else 0

    def arrival(alive: bool, after: float) -> tuple[bool, float]:
        """Um programa que mostra a janela depois de ``after`` segundos, com prazo de 0,2 s e paciência de 1 s."""
        began, edge.PATIENCE = time.monotonic(), 1.0
        edge.windows = lambda: [{"hwnd": 7, "title": "Janela"}] if time.monotonic() - began > after else []
        return edge._arrival({}, 0.2, Program(alive)) is not None, time.monotonic() - began

    slow, dead, stuck = arrival(True, 0.5), arrival(False, 0.5), arrival(True, 99)
    check("espera o programa que demora a abrir, mas não o que já saiu nem para sempre",
          slow[0] and not dead[0] and dead[1] < 0.45 and not stuck[0] and 0.9 < stuck[1] < 1.6, (slow, dead, stuck))

    def loaded(*seen: object) -> tuple[int, float]:
        """Quantas vezes olha a página e quanto espera, se ela responde assim. A última resposta se repete."""
        looks, began, real = list(seen), time.monotonic(), desk_worker.uia.page
        count = [0]

        def page_now(_hwnd: int) -> tuple[str, bool]:
            count[0] += 1
            now = looks.pop(0) if len(looks) > 1 else looks[0]
            if isinstance(now, Exception):
                raise now
            return now

        desk_worker.uia.page = page_now
        try:
            edge._loaded(1, began + 1.0)
        finally:
            desk_worker.uia.page = real
        return count[0], time.monotonic() - began

    busy = desk_worker.uia.UiaTimeout("ocupado")
    ready = loaded(("", False), busy, ("about:blank", True), ("https://a.b/", False), ("https://a.b/", True))
    drawing, blank = loaded(("https://a.b/", False)), loaded(("about:blank", False))
    check("espera a página carregar, e não só a janela aparecer",
          ready[0] == 5 and ready[1] < 0.8 and drawing[1] < 0.6 and 0.9 < blank[1] < 1.4, (ready, drawing, blank))
    asked: list[tuple] = []
    real, enabled = (server.ipc.launch, server.ipc.call), server.rt().settings.mascot_enabled
    server.ipc.launch, server.ipc.call = lambda _logs: True, lambda _logs, *what: asked.append(what)
    try:
        server.rt().settings.mascot_enabled = True
        said = server.hidden_screens(show=True)
        server.ipc.launch = lambda _logs: False
        try:
            server.hidden_screens(show=True)
            refused = ""
        except Exception as exc:  # o servidor MCP embrulha o erro
            refused = str(exc)
    finally:
        (server.ipc.launch, server.ipc.call), server.rt().settings.mascot_enabled = real, enabled
    check("se o usuário pedir para ver, a IA abre a janela no mascote", asked == [("ui", "watch")] and "ao vivo" in said, said)
    check("sem o mascote, ela sabe que precisa mostrar de outro jeito", "imagem" in refused, refused)
    check("os nomes do lugar valem em português e em inglês",
          [steps_mod.place(w) for w in ("", None, "Frente", "background", "em segundo plano", " Preços  da loja ")]
          == ["", "", "frente", "fundo", "fundo", "Preços da loja"])
    todo = [{"do": "click", "on": "Salvar"}]
    check("o pedido de aprovação diz onde a IA vai agir",
          "“preços”" in base.describe("mcp__piu__run_steps", {"steps": todo, "where": "preços"})
          and "com o seu mouse" in base.describe("mcp__piu__run_steps", {"steps": todo, "where": "frente"})
          and "segundo plano" in base.describe("mcp__piu__run_steps", {"steps": todo, "where": "fundo"}))

    def free(where: str, *steps: dict) -> bool:
        return base.free("mcp__piu__run_steps", {"steps": list(steps), "where": where})

    site, read = {"do": "open", "target": "https://exemplo.com"}, {"do": "read"}
    check("abrir um site só para ler numa tela invisível não pede aprovação", free("preços", site, read))
    check("o mesmo na tela do usuário pede", not free("", site, read) and not free("fundo", site, read))
    check("clicar, abrir arquivo ou passar argumentos numa tela invisível pede",
          not free("x", site, {"do": "click", "on": "Comprar"}) and not free("x", {"do": "open", "target": PAGE})
          and not free("x", {**site, "arguments": "--algo"}) and not free("x", {"do": "open", "target": "notepad"}))


# ------------------------------------------------------------------ navegador ----
def page() -> None:
    began = time.monotonic()
    text, images = run("página", OPEN, {"do": "type", "into": "Nome", "text": "Conceição Ávila"},
                       {"do": "type", "into": "Cidade", "text": "Niterói", "clear": True},
                       {"do": "click", "on": "botão Salvar"}, {"do": "wait_for", "text": "Salvo"},
                       {"do": "read", "max_chars": 400})
    first.append(time.monotonic() - began)
    check("abre a página, preenche com acentos, salva e lê o resultado",
          "Salvo: Conceição Ávila de Niterói" in text, text)
    check("diz o título da página, não o da janela ainda em branco", "Janela “Cadastro de teste" in text, text[:200])
    check("com o resultado no texto, não gasta uma imagem", images == 0)
    check("a resposta lembra que a tela está aberta", "“página” segue aberta" in text, text[-160:])
    text, _ = run("página", {"do": "type", "into": "Mensagem", "text": "linha a\nlinha b", "enter": True},
                  {"do": "wait_for", "text": "enviado[linha a"}, {"do": "read"})
    check("a tela continua de onde parou, e o Enter envia a mensagem de duas linhas", "enviado[" in text, text)
    text, images = run("página", {"do": "click", "on": "Abrir aviso"}, {"do": "wait_for", "text": "Aviso da página"},
                       {"do": "click", "on": "botão OK"})
    check("fecha o aviso da página, e a sequência que termina num clique traz a imagem", images == 1, text)
    text, _ = run("página", {"do": "type", "into": "Senha", "text": "abc"})
    check("não digita em campo de senha", "FALHOU" in text and "enha" in text, text)
    text, _ = run("página", {"do": "keys", "keys": "ctrl+c"})
    check("não usa a área de transferência, que é a do usuário", "FALHOU" in text, text)
    text, images = run("página", {"do": "click", "on": "Não existe", "timeout": 0.5}, {"do": "read"}, close=True)
    check("na falha, traz a imagem, diz o que não rodou e deixa a tela aberta para corrigir",
          "FALHOU" in text and images == 1 and "segue aberta" in text and "hidden_screens" in text, text)

    listed = desks.seen(str(TMP / "logs"))
    mine = next((s for s in listed if s.name == "página"), None)
    check("o mascote vê o nome, a imagem e o que a tela faz", bool(mine and mine.image and mine.doing), str(listed))
    watching(mine)
    pids, profile = desk("página").desktop.pids(), desk("página").profile
    check("o navegador roda com uma pasta própria, sem as contas do usuário",
          len(pids) > 2 and Path(profile).name.startswith("piu-tela-") and os.listdir(profile))
    alive = programs(pids)
    text, _ = run("página", {"do": "read", "max_chars": 200}, close=True)
    check("close=true fecha a tela", "“página” fechada" in text, text)
    check("nenhum processo da tela sobra", until(lambda: not any(p.is_running() for p in alive), 15),
          [p for p in alive if p.is_running()])
    check("a pasta do navegador é apagada", until(lambda: not os.path.exists(profile), 30), profile)
    check("o mascote deixa de mostrá-la", all(s.name != "página" for s in desks.seen(str(TMP / "logs"))))


def watching(mine: desks.Seen) -> None:
    """O usuário assiste: a imagem anda no meio da sequência, sem nada disso chegar à IA."""
    import io

    from PIL import Image

    logs = str(TMP / "logs")
    steps = [{"do": "type", "into": "Nome", "text": "Marta", "clear": True}, {"do": "wait", "seconds": 1.6},
             {"do": "click", "on": "botão Salvar"}, {"do": "wait", "seconds": 1.6}, {"do": "read", "max_chars": 400}]

    def film(look: bool) -> tuple[set[float], list[str], bool, tuple[str, int]]:
        """As imagens que saíram durante a sequência, os passos anunciados e se o anel apareceu."""
        stamps, told, ring, box = set(), [], False, {}
        thread = threading.Thread(target=lambda: box.update(answer=run("página", *steps)))
        thread.start()
        while thread.is_alive():
            if look:
                mine.watch(logs)
            now = next((s for s in desks.seen(logs) if s.key == mine.key), None)
            if now and now.working and now.doing not in told[-1:]:
                told.append(now.doing)
            if now and now.working:
                try:
                    stamps.add(os.path.getmtime(now.image))
                    small = Image.open(io.BytesIO(Path(now.image).read_bytes())).convert("RGB").crop((0, 90, 900, 788))
                    ring |= sum(n for n, (r, g, b) in small.getcolors(2**20) or [] if r < 130 and g > 170 and b > 185) > 60
                except OSError:  # a tela está trocando o arquivo
                    pass
            time.sleep(0.15)
        return stamps, told, ring, box["answer"]

    until(lambda: not desks.watched(str(Path(logs, desks.FOLDER, mine.key))), 5)
    stamps, told, _ring, _answer = film(False)
    check("sem ninguém olhando, a tela não se filma", len(stamps) == 1, len(stamps))
    check("o mascote conta o passo de agora, e não só o começo da sequência",
          any("Marta" in t for t in told) and any("Salvar" in t and "clicar" in t for t in told), told)
    stamps, _told, ring, (text, images) = film(True)
    check("com o usuário olhando, a imagem anda no meio da sequência", len(stamps) >= 3, len(stamps))
    check("um anel mostra onde a IA acabou de agir", ring)
    check("assistir não manda nenhuma imagem para a IA", images == 0 and "Salvo: Marta" in text, (images, text))
    last = next(s for s in desks.seen(logs) if s.key == mine.key)
    check("terminada a sequência, a tela aparece como à espera", not last.working and last.doing == desks.WAITING, last)


def hands_on() -> None:
    """O usuário assume a tela: clica e digita nela, a IA espera, e depois é avisada de que algo mudou."""
    logs = str(TMP / "logs")
    run("minha vez", OPEN, {"do": "type", "into": "Nome", "text": "Marta"})
    mine = next(s for s in desks.seen(logs) if s.name == "minha vez")
    own = desk("minha vez")
    base = str(Path(logs, desks.FOLDER, mine.key))
    said, lost = [], []

    # Onde ficam os campos, como fração da imagem que o usuário vê.
    text, _ = run("minha vez", {"do": "find", "on": "campo Cidade"})
    from PIL import Image
    width, height = Image.open(mine.image).size
    small = min(1.0, quiet.Quiet.IMAGE_EDGE / max(width, height))  # a imagem que a IA recebe é menor que a do usuário
    spots = [(int(x) / width / small, int(y) / height / small) for x, y in re.findall(r"\((\d+), ?(\d+)\)", text)]
    if not check("acha onde clicar na imagem", bool(spots), text):
        return

    grip = takeover.Grip(base, said.append, lambda: lost.append(True))
    check("a tela passa para o usuário, e o mascote sabe", until(lambda: any(
        s.yours for s in desks.seen(logs) if s.key == mine.key)))
    box: dict = {}
    waiting = threading.Thread(target=lambda: box.update(answer=run("minha vez", {"do": "click", "on": "botão Salvar"})))
    waiting.start()
    before = Path(mine.image).read_bytes()
    grip.do("clique", *spots[0], "left", False)
    for letter in "São":
        grip.do("texto", letter)
    grip.do("teclas", "backspace")
    grip.do("texto", "o Luís")
    mine.watch(logs)
    check("o que ele faz aparece logo na imagem", until(lambda: Path(mine.image).read_bytes() != before, 3))
    grip.do("teclas", "ctrl+alt+inventada")
    check("uma tecla que não existe vira um aviso, sem derrubar nada", until(lambda: bool(said), 3) and not lost, said)
    check("enquanto isso, a IA espera", waiting.is_alive())
    grip.release()
    waiting.join(20)
    answer = box.get("answer", ("", 0))
    check("devolvida, a IA é avisada e não age às cegas", "O usuário mexeu nesta tela" in answer[0]
          and "Não fiz nada ainda" in answer[0], answer)
    check("e recebe a imagem de como a tela ficou", answer[1] == 1, answer[1])
    text, _ = run("minha vez", {"do": "click", "on": "botão Salvar"}, {"do": "wait_for", "text": "Salvo"},
                  {"do": "read", "max_chars": 400})
    check("o que o usuário digitou está na página, com acentos", "São Luís" in text.partition("Salvo: Marta de")[2][:24], text)
    logged = "".join(p.read_text(encoding="utf-8", errors="replace") for p in Path(logs).rglob("*")
                     if p.is_file() and p.suffix not in (".jpg",))
    check("nada do que ele digitou fica em registro", "o Luís" not in logged.replace("São Luís", ""))

    # A IA que chega e não consegue esperar não faz nada, e diz por quê.
    grip = takeover.Grip(base, said.append, lambda: lost.append(True))
    text, _ = run("minha vez", {"do": "read"}, close=True)
    check("fechar a tela pela IA avisa quem estava com ela" if lost else "com o usuário mexendo, a IA diz que não fez nada",
          "O usuário está mexendo" in text or until(lambda: bool(lost), 5), text)
    grip.release()
    own.close()
    try:
        takeover.Grip(base, said.append, lambda: None)
        ok = False
    except takeover.TakeoverError as exc:
        ok = "não deixou você mexer" in str(exc)
    check("tela que já fechou não prende o usuário", ok)


def together() -> None:
    names = ("loja a", "loja b")
    began = time.monotonic()
    with ThreadPoolExecutor(2) as pool:
        said = list(pool.map(lambda n: run(n, OPEN, {"do": "type", "into": "Nome", "text": n * 3},
                                           {"do": "click", "on": "botão Salvar"}, {"do": "wait_for", "text": "Salvo"},
                                           {"do": "read"}, {"do": "wait", "seconds": 1.5}, close=True)[0], names))
    spent = time.monotonic() - began
    check("duas telas trabalham ao mesmo tempo, cada uma com o seu texto",
          all(f"Salvo: {n * 3} de" in text for n, text in zip(names, said)), said)
    took = [float(text.split("Feito em ")[1].split(" s")[0]) for text in said if "Feito em " in text]
    check("elas não esperam uma pela outra", len(took) == 2 and spent < sum(took) + 2.5, f"{spent:.1f} s de {took}")


# ------------------------------------------------------------------- programas ----
def program() -> None:
    state = TMP / "qt.json"
    gui = Path(sys.base_prefix) / "pythonw.exe"  # o pythonw da .venv é um programa de terminal
    site = [p for p in sys.path if p.endswith("site-packages")]
    code = f"import sys,runpy;sys.path[:0]={site!r};sys.argv=['j','Ficha',40,40,{str(state)!r}];" \
           f"runpy.run_path({WINDOW!r},run_name='__main__')"
    text, _ = run("ficha", {"do": "open", "target": str(gui), "arguments": subprocess.list2cmdline(["-c", code]),
                            "timeout": 30},
                  {"do": "type", "into": "Nome", "text": "José"}, {"do": "type", "into": "Cidade", "text": "Belém"},
                  {"do": "click", "on": "botão Salvar"}, {"do": "wait_for", "text": "Salvo com sucesso"},
                  {"do": "type", "into": "Mensagem", "text": "um\ndois", "enter": True})
    saved: dict = {}

    def sent() -> bool:  # o programa atende o último Enter um instante depois de a tecla chegar
        try:
            saved.update(json.loads(state.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
        return bool(saved.get("sent"))

    until(sent, 3)
    check("usa um programa comum do Windows, não só o navegador",
          saved.get("saved") == [["José", "Belém"]] and saved.get("sent") == ["um\ndois"], f"{text} {saved}")
    check("o terminal é recusado com o motivo", "linha de comando" in run("ficha", {"do": "open", "target": "cmd.exe"})[0])
    check("uma pasta é recusada com o caminho certo",
          "file_search" in run("ficha", {"do": "open", "target": str(ROOT)})[0])
    check("os endereços do Windows são recusados",
          "fundo" in run("ficha", {"do": "open", "target": "ms-settings:display"})[0])
    d = desk("ficha")
    answer = d.ask({"steps": [{"do": "open", "target": str(gui)}], "taken": ["pythonw.exe"]}, "teste")
    check("não abre outra cópia do que o usuário já usa", not answer["ok"] and "na tela do usuário" in answer["report"],
          answer["report"])
    check("fecha pelo nome, com acento ou sem", "ficha" in server.hidden_screens(close="FICHA"))


# ------------------------------------------------------------- nada fica aberto ----
def collisions() -> None:
    """O mascote lê o estado de uma tela no instante em que ela o grava: nenhum dos dois perde a vez."""
    logs = str(TMP / "logs4")
    os.makedirs(Path(logs, desks.FOLDER))
    path = str(Path(logs, desks.FOLDER, "x.json"))

    def write(busy: bool) -> bool:
        return desks.replace(path, json.dumps({"name": "x", "doing": "y", "since": 1, "pid": os.getpid(), "busy": busy,
                                               "chat": ""}).encode())

    write(False)
    reader = open(path, encoding="utf-8")  # quem lê segura o arquivo por um instante
    threading.Timer(0.02, reader.close).start()
    check("uma leitura no mesmo instante não faz a tela perder o estado novo", write(True) and desks.seen(logs)[0].working)
    stop, missed, looks = threading.Event(), [], []

    def look() -> None:
        while not stop.is_set():
            looks.append(1)
            if not desks.seen(logs):
                missed.append(len(looks))

    thread = threading.Thread(target=look)
    thread.start()
    lost = sum(not write(bool(turn % 2)) for turn in range(400))
    stop.set()
    thread.join()
    check("lendo sem parar, a tela nunca some do mascote nem deixa de gravar", not lost and not missed and len(looks) > 50,
          (lost, len(missed), len(looks)))


def scarce() -> None:
    """Com a memória no fim, o Piu recusa mais um navegador em vez de travar o computador."""
    real, system.memory_left = system.memory_left, lambda: 300 * 2**20
    try:
        text, _ = run("sem memória", {"do": "open", "target": PAGE})
    finally:
        system.memory_left = real
    check("sem memória livre, não abre outra tela e diz o que fazer", "quase sem memória" in text and "0.3 GB" in text
          and not desks.seen(server.rt().settings.log_dir), text)
    check("a memória livre é lida do Windows", 0 < system.memory_left() < 2**44, system.memory_left())


def leftovers() -> None:
    logs = str(TMP / "logs2")
    team = desks.Desks(logs, 5)
    wait = [{"do": "wait", "seconds": 0.1}]
    for name in ("um", "dois", "três", "quatro"):
        team.run(name, wait, None, "teste")
    try:
        team.run("cinco", wait, None, "teste")
        refused = ""
    except desks.DeskError as exc:
        refused = str(exc)
    check("há um limite de telas, e a recusa diz quais estão abertas", "“três”" in refused, refused)

    one, two, three, four = team.open_now()
    desks.Seen(one.key, "um", "", 0, "").close(logs)
    check("o mascote fecha uma tela", until(lambda: one.closed, 4) and not two.closed)
    two.used -= 10_000
    check("uma tela esquecida fecha sozinha", until(lambda: two.closed, 4) and not three.closed)

    Path(logs, desks.FOLDER, three.key + ".fim").touch()
    time.sleep(1.2)
    check("terminada a resposta no mascote, a tela ainda espera um pouco", not three.closed)
    team.run("três", wait, None, "teste")
    check("se a conversa continua, o aviso de fim perde o valor",
          not Path(logs, desks.FOLDER, three.key + ".fim").exists())
    Path(logs, desks.FOLDER, three.key + ".fim").touch()
    three.used -= desks.Desks.AFTER + 1
    check("sem uso depois da resposta, ela fecha logo", until(lambda: three.closed, 4) and not four.closed)

    done = threading.Event()
    problems: list[str] = []

    def slow() -> None:
        try:
            team.run("quatro", [{"do": "wait", "seconds": 20}], None, "teste")
        except desks.DeskError as exc:
            problems.append(str(exc))
        done.set()

    threading.Thread(target=slow, daemon=True).start()
    time.sleep(0.6)
    four.used -= 10_000
    time.sleep(1.2)
    check("uma tela trabalhando não é fechada pelo prazo", not four.closed)
    began = time.monotonic()
    team.close()
    check("fechar no meio de uma sequência não espera ela acabar",
          done.wait(5) and time.monotonic() - began < 5 and "encerrada" in "".join(problems), problems)
    check("fechadas todas, não sobra nenhum rastro para o mascote", until(lambda: not desks.seen(logs), 3)
          and not os.listdir(Path(logs, desks.FOLDER)), os.listdir(Path(logs, desks.FOLDER)))


def sudden_death() -> None:
    """O servidor morre sem avisar (travou, o usuário encerrou o processo): nada dele pode ficar aberto."""
    logs = str(TMP / "logs3")
    code = ("import sys,json,time\n"
            "from piu import desks\n"
            "t = desks.Desks(sys.argv[1]); r = t.run('x', [{'do':'open','target':sys.argv[2]}], None, 'teste')\n"
            "d = t.open_now()[0]; print(json.dumps([d.desktop.pids(), d.profile, r['ok']]), flush=True); time.sleep(60)\n")
    child = subprocess.Popen([sys.executable, "-c", code, logs, PAGE], stdout=subprocess.PIPE, text=True,
                             env=dict(os.environ, PYTHONPATH=str(ROOT / "src")))
    pids, profile, ok = json.loads(child.stdout.readline())
    shown, alive = len(desks.seen(logs)), programs(pids)
    for victim in [*psutil.Process(child.pid).children(recursive=True), psutil.Process(child.pid)]:
        if victim.pid not in pids:  # o python da .venv é um lançador: o servidor de verdade é o filho dele
            victim.kill()
    check("se o servidor morre, o Windows encerra tudo o que estava nas telas dele",
          ok and shown == 1 and len(pids) > 2 and until(lambda: not any(p.is_running() for p in alive), 15),
          [p for p in alive if p.is_running()])
    check("o mascote para de mostrar a tela do servidor que morreu", until(lambda: not desks.seen(logs), 3))

    def swept() -> bool:
        desks._sweep()
        return not os.path.exists(profile)

    check("a pasta que ele deixou é apagada na próxima vez", until(swept, 30), profile)


# ------------------------------------------------- janelas do usuário, por trás ----
def behind() -> None:
    """Duas janelas empilhadas: a IA age na de trás e a da frente não percebe."""
    files = [TMP / "tras.json", TMP / "frente.json"]
    procs = []
    for title, path in (("Janela de trás", files[0]), ("Janela da frente", files[1])):
        procs.append(subprocess.Popen([sys.executable, WINDOW, title, "60", "60", str(path)], stdin=subprocess.DEVNULL))
        until(path.exists, 30)
    time.sleep(0.5)

    def state(i: int) -> dict:
        try:
            return json.loads(files[i].read_text(encoding="utf-8"))
        except ValueError:
            return {}

    try:
        order = [w["title"] for w in system.list_windows() if w["title"].startswith("Janela d")]
        where = win32_input.get_cursor_pos()
        text, _ = run("fundo", {"do": "focus", "window": "Janela de trás"},
                      {"do": "type", "into": "Nome", "text": "Íris"}, {"do": "type", "into": "Cidade", "text": "Natal"},
                      {"do": "click", "on": "botão Salvar"}, {"do": "wait_for", "text": "Salvo com sucesso"},
                      {"do": "type", "into": "Mensagem", "text": "oi", "enter": True})
        until(lambda: state(0).get("sent"), 3)
        check("em segundo plano, preenche e envia numa janela coberta por outra",
              state(0).get("saved") == [["Íris", "Natal"]] and state(0).get("sent") == ["oi"], f"{text} {state(0)}")
        check("a janela da frente não recebe nada",
              not any(state(1).get(k) for k in ("name", "city", "message", "sent", "saved")), state(1))
        check("a ordem das janelas e o mouse ficam como estavam",
              [w["title"] for w in system.list_windows() if w["title"].startswith("Janela d")] == order
              and win32_input.get_cursor_pos() == where)
        text, images = run("fundo", {"do": "focus", "window": "Janela de trás"}, {"do": "click", "on": "campo Nome"})
        check("a imagem do fim é da janela de trás, mesmo coberta", images == 1 and "Janela de trás" in text, text)
    finally:
        for proc in procs:
            for child in psutil.Process(proc.pid).children(recursive=True):
                child.kill()
            proc.kill()


def main() -> None:
    server.start_runtime()
    words()
    behind()
    collisions()
    scarce()
    parts = (page, together, hands_on, program, leftovers, sudden_death)

    def safe(part) -> None:
        try:
            part()
        except Exception as exc:
            check(f"{part.__name__}: termina sem erro", False, f"{type(exc).__name__}: {exc}")

    with ThreadPoolExecutor(3) as pool:  # cada parte tem as suas telas: correm juntas
        list(pool.map(safe, parts))
    check("no fim, nenhuma tela aberta", server.hidden_screens() == "Nenhuma tela invisível aberta.",
          server.hidden_screens())
    server._shutdown()
    until(lambda: not glob.glob(os.path.join(tempfile.gettempdir(), f"piu-tela-{os.getpid()}-*")), 20)
    shutil.rmtree(TMP, ignore_errors=True)
    passed = sum(ok for _name, ok in results)
    print(f"\n{passed}/{len(results)} verificações passaram; primeira página em {sum(first):.1f} s", flush=True)  # o os._exit não esvazia a saída
    os._exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
