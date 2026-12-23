"""Testes do controle do Windows sem tocar no mouse nem no teclado: janelas, campos e usuário são simulados.

Cobre a âncora (onde a IA estava trabalhando), as sequências, a busca de janelas, programas e arquivos, os
argumentos perdoados, as skills e o plugin do Claude Code. O mesmo com mouse e teclado de verdade está em
``test_input.py``.

    .venv\\Scripts\\python.exe tests\\test_control.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
TMP = Path(tempfile.mkdtemp(prefix="piu-control-"))
os.environ["PIU_CONFIG"] = str(TMP / "config.json")  # nunca o config.json real

from piu import __version__, control, finder, focus, guides, mcpservers, plugin, registration, steps, uia  # noqa: E402
from piu.forgive import forgive  # noqa: E402
from piu.providers import base  # noqa: E402
import hidden_desktop  # noqa: E402
from smoke_mcp import check, results  # noqa: E402


def element(kind="edit", name="", x=100, y=100, w=200, h=30, rid=None, auto="", value="", **more) -> uia.Element:
    label = {"edit": "campo", "button": "botão", "tab": "aba", "text": "texto", "link": "link"}.get(kind, kind)
    return uia.Element(kind, label, name, value, (x, y, w, h), automation_id=auto,
                       runtime_id=(rid,) if rid else (), focusable=True, **more)


class World:
    """Um Windows de mentira: janelas, foco e o usuário mexendo. Troca as funções do Windows em ``focus``."""

    def __init__(self) -> None:
        self.windows: dict[int, dict] = {}
        self.front = 0
        self.focused: uia.Element | None = None
        self.gone: set[int] = set()  # elementos que sumiram da página
        self.clicks: list[tuple[int, int]] = []
        self.touched = 0.0
        self.mascot = 0
        self.tabs: list[uia.Element] = []
        self.saved: list[tuple[object, str, object]] = []

    def add(self, hwnd: int, title: str, pid: int, owner: int = 0) -> int:
        self.windows[hwnd] = {"title": title, "pid": pid, "owner": owner, "min": False}
        return hwnd

    def user(self, hwnd: int, field: uia.Element | None = None) -> None:
        """O usuário clicou noutro lugar."""
        self.front, self.focused, self.touched = hwnd, field, time.monotonic()

    def _put(self, where, name, value) -> None:
        self.saved.append((where, name, getattr(where, name)))
        setattr(where, name, value)

    def __enter__(self) -> "World":
        def bring(hwnd):
            if hwnd not in self.windows:
                return False
            self.front = hwnd
            return True

        def class_name(_hwnd, buffer, _size):
            buffer.value = "Janela"

        self._put(focus, "user32", SimpleNamespace(
            IsWindow=lambda h: h in self.windows, IsWindowVisible=lambda h: h in self.windows,
            IsIconic=lambda h: self.windows.get(h, {}).get("min", False), GetAncestor=lambda h, _f: h,
            GetWindow=lambda h, _f: self.windows.get(h, {}).get("owner", 0), GetClassNameW=class_name,
            GetWindowRect=lambda _h, _r: 1, WindowFromPoint=lambda _p: self.front))
        self._put(focus.system, "foreground_window", lambda: self.front)
        self._put(focus.system, "focus_window", bring)
        self._put(focus.system, "_title", lambda h: self.windows.get(h, {}).get("title", ""))
        self._put(focus.system, "_pid", lambda h: self.windows.get(h, {}).get("pid", 0))
        self._put(focus.uia, "focused", lambda timeout=1.5: self.focused)
        self._put(focus.uia, "refresh", lambda e, timeout=1.5: None if e.runtime_id in self.gone else e)
        self._put(focus.uia, "at_point", lambda x, y, timeout=1.5: self.focused)
        self._put(focus.uia, "elements", lambda hwnd, kinds=None, **_k: self.tabs)
        self._put(focus.uia, "set_focus", lambda e, timeout=2.0: setattr(self, "focused", e) or True)
        self._put(focus.uia, "activate", lambda e, timeout=3.0: self._open_tab(e))
        self._put(focus.win32_input, "get_cursor_pos", lambda: (5, 5))
        self._put(focus.win32_input, "move_to", lambda x, y: None)
        self._put(focus.win32_input, "click", lambda *a, at=None, **k: self.clicks.append(at))
        self._put(focus, "_hosts", {900})
        return self

    def _open_tab(self, tab) -> bool:
        self.windows[self.front]["title"] = tab.name + " - Navegador"
        return True

    def __exit__(self, *_exc) -> None:
        for where, name, value in reversed(self.saved):
            setattr(where, name, value)

    def focus(self) -> focus.Focus:
        made = focus.Focus(lambda: self.mascot)
        made.watch = SimpleNamespace(start=lambda: None, last_key=0.0, idle=lambda: 99.0,
                                     touched_since=lambda when: self.touched > when)
        return made


def anchored(world: World, hwnd: int, field: uia.Element | None) -> focus.Focus:
    """A IA acabou de clicar num campo desta janela."""
    world.front, world.focused = hwnd, field
    made = world.focus()
    made.settle((10, 10), hwnd)
    for _ in range(40):  # a âncora encontra o campo numa thread, logo depois do clique
        if field is None or (made.anchor and made.anchor.element is field):
            break
        time.sleep(0.02)
    return made


def refused(call) -> str:
    try:
        call()
    except (focus.FocusError, control.ControlError, finder.FinderError, plugin.PluginError) as exc:
        return str(exc)
    return ""


def test_focus() -> None:
    with World() as w:
        chat, other = w.add(1, "Conversa Alfa", 10), w.add(2, "Conversa Beta", 20)
        mine, theirs = element(name="Mensagem", rid=7), element(name="Mensagem", x=700, rid=8)
        f = anchored(w, chat, mine)
        check("nada mudou: digita direto, sem aviso", f.claim() == "" and w.front == chat)
        w.user(other, theirs)
        said = f.claim()
        check("o usuário foi para outra janela: volta ao campo antes de digitar",
              w.front == chat and w.focused is mine and "voltei para o campo “Mensagem”" in said, said)
        f.settle(hwnd=chat)
        check("depois devolve ao usuário a janela em que ele estava", bool(f.give_back()) and w.front == other)
        check("e continua sabendo onde estava trabalhando", f.claim() != "" and w.front == chat and w.focused is mine)

    with World() as w:
        page = w.add(1, "Cadastro", 10)
        name = element(name="Nome", y=100, rid=1, auto="Janela.QLineEdit")
        city = element(name="Cidade", y=140, rid=2, auto="Janela.QLineEdit")
        f = anchored(w, page, city)
        w.user(page, name)
        f.claim()
        check("clique do usuário em outro campo da mesma janela: volta ao campo certo", w.focused is city)
        check("mesmo identificador com outro nome não é o mesmo campo", not focus._alike(name, city))
        again = element(name="Cidade", y=142, rid=3, auto="Janela.QLineEdit")
        check("o campo redesenhado pela página, no mesmo lugar, é o mesmo", focus._alike(city, again))
        repeated = element(name="Comentar", y=100, rid=4), element(name="Comentar", y=600, rid=5)
        check("campos iguais em lugares diferentes não se confundem", not focus._alike(*repeated))
        grown = element(name="Mensagem", y=500, h=40), element(name="Mensagem", y=420, h=120)
        check("um campo que cresceu com o texto ainda é o mesmo", focus._alike(*grown))

    with World() as w:
        chat, other = w.add(1, "Conversa Alfa", 10), w.add(2, "Conversa Beta", 20)
        f = anchored(w, chat, element(name="Mensagem", rid=7))
        del w.windows[chat]
        w.front, w.focused = other, element(name="Nome", rid=9)  # o Windows passa o foco para a próxima janela
        time.sleep(0.7)
        check("janela fechada: a âncora não passa para a que ficou na frente", f.anchor.hwnd == chat, str(f.anchor))
        said = refused(f.claim)
        check("e a digitação é recusada, com o motivo", "foi fechada" in said, said)

    with World() as w:
        login, main_window = w.add(1, "Entrar", 10), w.add(3, "Programa", 10)
        f = anchored(w, login, None)
        del w.windows[login]
        w.front, w.focused = main_window, element(name="Busca", rid=4)
        time.sleep(0.7)
        check("a tela de entrada fecha e o mesmo programa abre a principal: segue para ela",
              f.anchor.hwnd == main_window and f.claim() == "")

    with World() as w:
        page, popup = w.add(1, "Editor", 10), w.add(2, "Aviso de outro programa", 30)
        f = anchored(w, page, element(name="Texto", rid=5))
        f._round += 1  # sem a thread que acompanha: só interessa a decisão na hora de digitar
        w.front, w.focused = popup, None
        f.acted -= focus.Focus.OPENING + 1
        said = f.claim()
        check("aviso de outro programa que toma a frente sozinho não recebe o texto",
              w.front == page and "Outra janela tinha tomado a frente" in said, said)
        f = anchored(w, page, None)
        f._round += 1
        w.front = w.add(4, "Programa recém-aberto", 40)
        check("a janela que a ação acabou de abrir recebe o texto", f.claim() == "" and w.front == 4)
        dialog = w.add(5, "Salvar como", 40, owner=4)
        w.front = dialog
        check("a caixa de diálogo do programa também", f.claim() == "" and w.front == dialog)

    with World() as w:
        browser = w.add(1, "Conversa - Navegador", 10)
        field = element(name="Mensagem", rid=5)
        f = anchored(w, browser, field)
        w.windows[browser]["title"] = "Outra página - Navegador"
        w.tabs = [element("tab", "Conversa", rid=20), element("tab", "Outra página", rid=21)]
        w.user(browser, element(name="Busca", x=600, rid=6))
        f.claim()
        check("o usuário trocou de aba: volta à aba e ao campo",
              w.windows[browser]["title"] == "Conversa - Navegador" and w.focused is field)
        w.windows[browser]["title"] = "Outra página - Navegador"
        w.tabs, w.gone = [], {field.runtime_id}
        w.user(browser, element(name="Mensagem", x=600, rid=6))
        said = refused(f.claim)
        check("sem achar a página de antes, recusa em vez de digitar num campo parecido", "Não digitei" in said, said)

    with World() as w:
        w.mascot = 50
        w.add(1, "Piu", 50)
        w.add(2, "App desta conversa", 900)
        f = w.focus()
        w.front = 1
        said = refused(f.claim)
        check("nunca digita no painel do mascote", "janela do mascote" in said, said)
        w.front = 2
        said = refused(f.claim)
        check("nem na janela em que a conversa acontece", "próprio chat" in said, said)
        check("a não ser que o usuário tenha posto o cursor ali e pedido", f.claim(here=True) == "")
        check("título com contador novo é a mesma página", focus.same_title("(3) Conversas", "(12) Conversas")
              and focus.same_title("*nota.txt - Editor", "nota.txt - Editor")
              and not focus.same_title("Conversa A", "Conversa B"))


def test_steps() -> None:
    made = steps.parse([{"do": "focus", "window": "Chat"}, {"action": "left_click", "coordinate": [10, 20]},
                        {"do": "type", "text": "Olá", "into": "Mensagem", "press_enter": True},
                        {"do": "press", "key": "ctrl+s"}, {"do": "click", "ref": "e12"}, {"do": "focus", "hwnd": 77}])
    check("passos com nomes de outras ferramentas são entendidos",
          [s.do for s in made] == ["focus", "click", "type", "keys", "click", "focus"] and made[1].x == 10
          and made[2].enter and made[3].keys == "ctrl+s" and made[4].on == "e12" and made[5].window == "77", str(made))
    for bad, why in (({"do": "click"}, "on, ou x e y"), ({"do": "type"}, "text"), ({"do": "drag", "x": 1, "y": 2}, "to_x"),
                     ({"do": "click", "x": 5}, "x e y juntos"), ({"do": "voar"}, "focus")):
        try:
            steps.Step.model_validate(bad)
            said = ""
        except ValueError as exc:
            said = str(exc)
        check(f"passo incompleto explica o que falta: {bad}", why in said, said[:160])
    raw = [{"do": "focus", "window": "WhatsApp"}, {"do": "type", "into": "mensagem", "text": "Oi, Bia!", "enter": True}]
    told = base.describe(base.PREFIX + "run_steps", {"steps": raw})
    check("a aprovação mostra o destino e o texto que será enviado",
          "WhatsApp" in told and "Oi, Bia!" in told and "Enter" in told, told)
    told = steps.describe_all(raw + [{"do": "voar"}])
    check("um passo ilegível não some da aprovação", "1 passo(s) que não consegui ler" in told, told)
    told = steps.describe_all([{"do": "type", "text": "x" * 150}] * 20)
    check("sequência longa diz quantos passos ficaram de fora", len(told) < 1200 and "mais" in told, told[-60:])


def test_ready() -> None:
    """Entre um clique e o próximo passo, a sequência espera o programa terminar o que está fazendo."""
    from contextlib import nullcontext

    with World() as w:
        w.front = w.add(1, "Cadastro", 10)
        made = control.Control(lambda *a, **k: nullcontext(), lambda: 1568, lambda: None, lambda: 0)
        status = element("text", "Salvando…")
        w.tabs = [element("text", "Carregando dados de clientes antigos do sistema anterior"), status]

        def finish() -> None:
            time.sleep(0.5)
            status.name = "Salvo"

        import threading

        threading.Thread(target=finish, daemon=True).start()
        began = time.monotonic()
        said = made.ready()
        check("espera o “Salvando…” terminar", "Salvando…" in said and 0.4 < time.monotonic() - began < 2, said)
        began = time.monotonic()
        check("sem aviso de espera, segue na hora", made.ready() == "" and time.monotonic() - began < 0.2)
        status.name = "Aguarde o contato"
        check("um texto que não some não prende a sequência", made.ready(timeout=0.4) == "")
        began = time.monotonic()
        check("e não faz esperar de novo", made.ready(timeout=5) == "" and time.monotonic() - began < 0.2)


def test_permissions() -> None:
    def run(*made):
        return base.PREFIX + "run_steps", {"steps": list(made)}

    look = run({"do": "focus", "window": "x"}, {"do": "read"}, {"do": "wait_for", "text": "y"})
    check("sequência que só olha roda sem perguntar", base.free(*look))
    check("sequência que clica, digita ou abre pergunta",
          not base.free(*run({"do": "read"}, {"do": "click", "on": "x"})) and not base.free(*run({"do": "open", "target": "x"}))
          and not base.free(*run()) and not base.free(*run({"do": "read"}, {"do": "voar"})))
    check("ler a tela e procurar arquivos roda sem perguntar", all(
        base.free(base.PREFIX + n, {}) for n in ("screen_find", "screen_read", "wait_for", "file_search", "guide")))
    check("a ferramenta de mesmo nome de outro servidor pergunta", not base.free("mcp__outro__screen_read", {}))
    danger = {"do": "open", "target": "powershell.exe", "arguments": '-Command "Remove-Item C:\\x -Recurse"'}
    check("abrir um terminal com comando que apaga pede confirmação no modo automático",
          base.risky(*run({"do": "read"}, danger))
          and base.risky(base.PREFIX + "app_launch", {"target": danger["target"], "arguments": danger["arguments"]})
          and base.risky(base.PREFIX + "app_launch", {"target": "shutdown", "arguments": "/s"})
          and base.risky(base.PREFIX + "app_launch", {"target": "C:\\Windows\\System32\\cmd.exe /c del a.txt"})
          and base.risky(base.PREFIX + "app_launch", {"target": "C:\\Windows\\System32\\shutdown.exe /s"}))
    check("abrir um programa ou um arquivo não",
          not base.risky(base.PREFIX + "app_launch", {"target": "C:\\docs\\format final.docx"})
          and not base.risky(base.PREFIX + "app_launch", {"target": "powershell"})
          and not base.risky(*run({"do": "open", "target": "bloco de notas"})))


def test_forgive() -> None:
    schema = {"properties": {"window": {"type": "string"}, "amount": {"type": "integer", "minimum": 1, "maximum": 50},
                             "direction": {}, "x": {}, "y": {}, "on": {}}}
    check("hwnd vira window", forgive("window_focus", {"hwnd": 123}, schema) == {"window": "123"})
    check("quantidade fora do limite vai para o limite", forgive("mouse_scroll", {"amount": 80}, schema)["amount"] == 50
          and forgive("mouse_scroll", {"amount": -5}, schema)["amount"] == 5)
    check("coordinate vira x e y", forgive("mouse_click", {"coordinate": [3, 4]}, schema) == {"x": 3, "y": 4})
    right = {"window": "Chat", "on": "botão Enviar"}
    check("o que já está certo não muda", forgive("mouse_click", right, schema) == right)


def test_landed() -> None:
    check("o texto apareceu no campo", control.landed("Olá, tudo bem?", "", "Olá, tudo bem?") is True)
    check("o corretor mudou um detalhe", control.landed("voce vai hoje", "", "você vai hoje") is True)
    check("o campo ficou como estava: o Enter não sai", control.landed("Olá", "rascunho", "rascunho") is False)
    check("campo que não conta o que tem: não dá para saber", control.landed("Olá", "", "") is None
          and control.landed("Olá", None, None) is None)


def test_elements() -> None:
    found = [element("text", "Enviar"), element("button", "Enviar"), element("button", "Enviar depois"),
             element("edit", "Mensagem"), element("button", "Menu principal")]
    check("entre o texto e o botão, o botão", uia.rank(found, "Enviar")[0] is found[1])
    check("o tipo dito escolhe", uia.rank(found, "campo de mensagem")[0] is found[3])
    check("acentos e maiúsculas não atrapalham",
          uia.rank([element("button", "CONFIGURAÇÕES")], "configuracoes") != [])
    check("tipo que faz parte do nome", uia.rank(found, "Menu principal")[0] is found[4])
    check("nada parecido devolve vazio", uia.rank(found, "Excluir conta") == [])


def test_windows_and_apps() -> None:
    def window(title, process, x=0, minimized=False):
        return {"hwnd": abs(hash(title)) % 9999, "title": title, "process": process, "rect": (x, 0, 800, 600),
                "minimized": minimized, "pid": 1}

    listed = [window("Relatório - Bloco de notas", "notepad.exe"), window("Pesquisa sobre WhatsApp - Navegador", "chrome.exe"),
              window("WhatsApp", "WhatsApp.exe"), window("Caixa de entrada - Navegador", "chrome.exe", 2000)]
    best = finder.rank_windows(listed, "whatsapp")[0][1]
    check("o programa vence a página que só cita o nome dele", best["title"] == "WhatsApp", best["title"])
    here = {"left": 1900, "top": 0, "width": 1920, "height": 1080}
    best = finder.rank_windows(listed, "chrome", here)[0][1]
    check("com duas iguais, a do monitor em que o usuário está", best["title"].startswith("Caixa"), best["title"])
    check("nome que não existe não escolhe nenhuma", finder.rank_windows(listed, "planilha de custos") == [])

    apps = [finder.App("Uninstall Postman", "u"), finder.App("Postman", "p"), finder.App("Visual Studio Code", "c"),
            finder.App("Visual Studio 2022", "v")]
    check("o programa vem antes do desinstalador", finder.rank_apps("postman", apps)[0][1].target == "p")
    check("palavras soltas do nome bastam", finder.rank_apps("studio code", apps)[0][1].target == "c")
    check("endereço, caminho e URI abrem direto", all(map(finder.is_direct, (
        "https://exemplo.com", "C:\\pasta\\a.txt", "ms-settings:display", "mailto:a@exemplo.com", "www.exemplo.com")))
        and not finder.is_direct("bloco de notas"))


def test_files() -> None:
    folder = TMP / "Área de projetos"
    for name in ("Orçamento da reforma.xlsx", "orcamento antigo.pdf", "sub/Fotos/obra.jpg", "node_modules/orcamento.js"):
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")

    def names(query, extensions=()):
        return sorted(Path(item.path).name for item in finder._walk(query, str(folder), extensions, 20, 5)[0])

    check("acha com ou sem acento, e pula as pastas de programas",
          names("orçamento") == ["Orçamento da reforma.xlsx", "orcamento antigo.pdf"], str(names("orçamento")))
    check("filtra pelo tipo", names("orcamento", finder._extensions("planilha")) == ["Orçamento da reforma.xlsx"])
    check("tipos no plural e nomes comuns", finder._extensions("imagens") == finder._extensions("fotos")
          == finder.KINDS["imagem"] and finder._extensions("apresentações") == finder.KINDS["apresentacao"]
          and finder._extensions("PDF, xlsx") == ("pdf", "xlsx"))
    check("pasta pelo nome comum", finder.resolve_folder("área de trabalho") == finder.known_folders()["desktop"])
    sql = finder.index_sql("d'água 100%", "C:\\Users\\x", ("pdf",), "", 5)
    check("aspas e curingas do nome não quebram a consulta", "d''água" in sql and "100[%]" in sql, sql)
    check("endereço do índice vira caminho", finder.url_path("file:C:/Users/x/a b.pdf") == "C:\\Users\\x\\a b.pdf"
          and finder.url_path("mapi://x") == "")
    check("busca vazia explica o que falta", "parte do nome" in refused(lambda: finder.search_files()))


SKILLS = ROOT / "plugin" / "skills"


def test_skills() -> None:
    from piu.server import mcp

    listed = guides.guides()
    names = [g.name for g in listed]
    check("as onze skills vêm no pacote", names == [
        "abrir-programas", "achar-arquivos", "controlar-o-windows", "documentos-e-planilhas", "entender-a-tela",
        "entrar-nas-contas", "instalar-o-piu", "mensagens-e-chats", "navegar-em-sites", "tarefas-agendadas",
        "trabalhar-em-segundo-plano"], str(names))
    check("toda skill diz como conferir o trabalho", all("\n## Conferir\n" in g.body for g in listed),
          str([g.name for g in listed if "\n## Conferir\n" not in g.body]))
    check("os guias que a ferramenta anuncia existem", all(
        "Não há guia" not in guides.read(topic) for topic in (
            "controlar o Windows", "navegar em sites", "entrar nas contas", "tarefas agendadas", "documentos e planilhas")))
    check("cada skill tem o nome da pasta e diz quando usar", all(
        g.path.parent.name == g.name and re.search(r"\bUse\b", g.description) and 80 < len(g.description) < 1024
        for g in listed), str([(g.name, len(g.description)) for g in listed]))
    tools = {tool.name: tool for tool in mcp._tool_manager.list_tools()}
    params = {name: set((tool.parameters.get("properties") or {})) for name, tool in tools.items()}
    fields = set(steps.Step.model_fields)
    wrong = []
    for g in listed:
        text = g.path.read_text(encoding="utf-8")
        for call in re.finditer(r"`(\w+)\(([^`]*)\)`", text):
            name, args = call.group(1), re.findall(r"(?:^|,\s*)(\w+)=", re.sub(r'"(?:\\.|[^"\\])*"', '""', call.group(2)))
            if name in params:
                wrong += [f"{g.name}: {name}({a})" for a in args if a not in params[name]]
            elif "_" in name:
                wrong.append(f"{g.name}: {name}")
        for block in re.findall(r"```json\n(.*?)```", text, re.S):
            sent = json.loads(block)
            if isinstance(sent, dict):  # a chamada inteira de run_steps, não só os passos
                wrong += [f"{g.name}: run_steps({key})" for key in sent if key not in params["run_steps"]]
                sent = sent["steps"]
            for item in sent:
                try:
                    steps.Step.model_validate(item)
                except ValueError as exc:
                    wrong.append(f"{g.name}: {item} {exc}")
                wrong += [f"{g.name}: campo {key}" for key in item if key not in fields]
    check("todo exemplo das skills usa ferramentas e parâmetros que existem", not wrong, str(wrong))
    others = [f"{g.name} -> {name}" for g in listed for name in re.findall(r"skill `([\w-]+)`", g.body) if name not in names]
    check("as skills citam umas às outras pelo nome certo", not others, str(others))
    check("guide lista e entrega os guias", "achar-arquivos" in guides.read() and "file_search" in guides.read("achar arquivos")
          and "Não há guia" in guides.read("cozinhar"))


def test_helper() -> None:
    from piu.server import mcp

    head, body = guides._split((ROOT / "plugin" / "agents" / "ajudante.md").read_text(encoding="utf-8"))
    tools = {tool.name for tool in mcp._tool_manager.list_tools()}
    given = [name.strip() for name in head["tools"].split(",")]
    ours = [name for name in given if name.startswith("mcp__")]
    check("o ajudante usa um modelo mais barato e tem um limite de voltas",
          head["model"] == "haiku" and 5 <= int(head["maxTurns"]) <= 40, str(head))
    check("as ferramentas do ajudante existem, no plugin e no chat do mascote",
          {name.rsplit("__", 1)[-1] for name in ours} == {"run_steps", "hidden_screens", "guide"} <= tools
          and {name.rsplit("__", 1)[0] for name in ours} == {"mcp__plugin_piu_piu", "mcp__piu"}, str(given))
    check("ele não recebe terminal, arquivos nem as ferramentas do mouse do usuário",
          not {"Bash", "PowerShell", "Write", "Edit"} & set(given) and len(given) == 7, str(given))
    check("ele não entra nas contas do usuário", 'Nunca use `where="contas"`' in body)
    check("ele sabe fechar a tela e responder curto", "close=true" in body and "RESULTADO:" in body and "FATOS:" in body)


def test_quiet() -> None:
    """O segundo plano recorre ao mouse do usuário só quando pode, e diz por quê."""
    from piu import quiet

    acts: list[str] = []

    class Acting:
        def __init__(self, name, _text, **_args) -> None:
            acts.append(name)

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    made = (lambda: 1280, lambda: None, lambda: 0)
    front = control.Control(Acting, *made)
    back = quiet.Quiet(Acting, *made, front=front)
    front.keys = lambda *a, **k: "Pressionado: win+d."  # type: ignore[method-assign]
    step = [steps.Step(do="keys", keys="win+d")]
    ok, report = back.run(step, lambda: None)
    check("um atalho do Windows vai pelo teclado do usuário, e o relatório avisa",
          ok and back.used_front and "Pressionado: win+d." in report and "usuário" in report, report)
    back.strict = True
    ok, report = back.run(step, lambda: None)
    check("em “fundo”, ele é recusado em vez de interromper o usuário",
          not ok and not back.used_front and "FALHOU" in report, report)
    alone = quiet.Quiet(Acting, *made, hidden=True)
    alone.windows = lambda: []  # type: ignore[method-assign]  # a área de trabalho em que a suíte roda pode não ser vazia
    ok, report = alone.run([steps.Step(do="keys", keys="enter")], lambda: None)
    check("numa tela invisível vazia, a IA é mandada começar por abrir algo", not ok and "open" in report, report)
    check("um texto que chegou sem a primeira letra é reconhecido",
          quiet.beheaded("ação", "", "ção") and not quiet.beheaded("ação", "", "ação"))


def test_tabs() -> None:
    """Serviços que são uma aba do navegador: achar a certa, trocar de verdade e não tirar a página do usuário."""
    from piu import quiet, server

    check("serviço sem programa instalado vira o site dele", finder.site_of("zap")[0] == "WhatsApp"
          and finder.site_of("whatsapp web")[1].startswith("https://") and finder.site_of("planilha de custos") is None)
    shows = control.Control.shows
    check("o título diz qual aba está aberta, com contador e nome do navegador", all((
        shows("(3) WhatsApp - Vivaldi", "WhatsApp"), shows("WhatsApp - Google Chrome", "(2) WhatsApp"),
        shows("Caixa de entrada - Edge", "Caixa de entrada"), not shows("Pagina um - Vivaldi", "Pagina dois"),
        not shows("", "WhatsApp"))))

    one, two = element("tab", "Pagina um", rid=1), element("tab", "Pagina dois", rid=2)
    check("“Pagina um” não é “Pagina dois”", uia.score(one, "pagina um", "tab") > uia.score(two, "pagina um", "tab"))
    two_word = finder.score_window({"title": "Pagina dois - Navegador", "process": "chrome.exe"}, "pagina um")
    check("nem quando “Pagina dois” é o título da janela", two_word < control.Control.FIRM, str(two_word))

    class Acting:
        def __init__(self, *_a, **_k) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    made = (lambda: 1280, lambda: None, lambda: 0)
    with World() as w:
        w.add(1, "Pagina dois - Navegador", 10)
        back = quiet.Quiet(Acting, *made, front=control.Control(Acting, *made))
        window = {"hwnd": 1, "title": "Pagina dois - Navegador", "process": "chrome.exe", "rect": (0, 0, 800, 600), "pid": 10,
                  "minimized": False}
        back.windows = lambda: [window]  # type: ignore[method-assign]
        back.tabs = lambda: [(window, two), (window, one)]  # type: ignore[method-assign]
        back.bring = lambda _w: None  # type: ignore[method-assign]
        pressed, tapped = [], []
        real = quiet.uia.press, quiet.seconds_idle
        try:
            quiet.uia.press = lambda e, timeout=2.5: pressed.append(e.name) or True  # responde que sim, mas não troca

            def tap(_root, tab) -> None:
                tapped.append(tab.name)
                w.windows[1]["title"] = tab.name + " - Navegador"

            back._tap = tap  # type: ignore[method-assign]
            quiet.seconds_idle = lambda: 999.0
            said = back.go("Pagina um")
            check("aba que diz ter aberto e não abriu: clica nela e confere",
                  pressed == ["Pagina um"] and tapped == ["Pagina um"] and "Pagina um" in said, str((said, pressed, tapped)))
            back.go("Pagina um")
            check("aba que já está aberta não é trocada de novo", len(tapped) == 1, str(tapped))
            w.front, quiet.seconds_idle = 1, lambda: 2.0
            window["title"] = "Pagina um - Navegador"
            said = refused(lambda: back.go("Pagina dois"))
            check("com o usuário nesta janela, a página dele não é trocada", "está usando agora" in said and len(tapped) == 1
                  and 'where="contas"' in said, said)
            quiet.seconds_idle = lambda: 999.0
            back.go("Pagina dois")
            check("com o usuário longe do computador, pode", tapped[-1] == "Pagina dois")
        finally:
            quiet.uia.press, quiet.seconds_idle = real

        chat = element("tab", "(4) WhatsApp", rid=3)
        back.tabs = lambda: [(window, one), (window, chat)]  # type: ignore[method-assign]
        went: list[str] = []
        back.go = lambda name: went.append(name) or "foi"  # type: ignore[method-assign]
        back._app = lambda _name: finder.App("WhatsApp", "https://web.whatsapp.com/")  # type: ignore[method-assign]
        check("abrir um serviço que já está numa aba vai para ela, sem outra janela",
              back.open("WhatsApp") == "foi" and went == ["WhatsApp"], str(went))

    runtime = SimpleNamespace(front_until=0.0, FRONT_FOR=server.Runtime.FRONT_FOR)
    act, look = [steps.Step(do="type", text="oi", into="Mensagem")], [steps.Step(do="focus", window="x"), steps.Step(do="read")]
    keep = server.load_settings
    try:
        server.load_settings = lambda: SimpleNamespace(quiet_first=True)
        asks = [server.Runtime.front_refusal(runtime, todo) for todo in (look, act, act)]
        check("tomar o mouse do usuário: a primeira vez volta com a alternativa, a segunda vai",
              asks[0] == "" and "Não fiz nada ainda" in asks[1] and asks[2] == "", str(asks))
        server.load_settings = lambda: SimpleNamespace(quiet_first=False)
        runtime.front_until = 0.0
        check("com “Trabalhar sem o meu mouse” desligado, vai direto", server.Runtime.front_refusal(runtime, act) == "")
    finally:
        server.load_settings = keep


def test_prompt() -> None:
    from piu.server import INSTRUCTIONS, mcp

    names = {tool.name for tool in mcp._tool_manager.list_tools()}
    for label, text in (("do servidor", INSTRUCTIONS), ("do mascote", base.system_prompt())):
        cited = {w for w in re.findall(r"`(\w+)(?:\(|`)", text) if "_" in w} - {"get_page_text", "form_input", "tabs_context_mcp"}
        check(f"as instruções {label} só citam ferramentas que existem", cited <= names, str(cited - names))
        check(f"as instruções {label} mandam trabalhar em sequência", "run_steps" in text and "into" in text)
        check(f"as instruções {label} explicam a tela invisível e mandam fechá-la",
              "tela invisível" in text and "close=true" in text and "hidden_screens" in text and "ajudante" in text)
        check(f"as instruções {label} põem o mouse do usuário por último e falam das contas",
              'where="frente"' in text and "recus" in text and 'where="contas"' in text)
    sample = re.search(r"\[\{\"do\".*?\}\]", base.system_prompt().replace("\n", ""), re.S)
    check("o exemplo do mascote é uma sequência válida", sample is not None
          and len(steps.parse(json.loads(sample.group(0)))) == 4, sample.group(0) if sample else "")


def test_plugin() -> None:
    manifest = json.loads((ROOT / "plugin" / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    catalog = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    check("o plugin tem a versão do pacote", manifest["version"] == __version__, f"{manifest['version']} {__version__}")
    check("o catálogo aponta para o plugin", catalog["name"] == plugin.CATALOG
          and (ROOT / catalog["plugins"][0]["source"] / plugin.MANIFEST).is_file())
    here = TMP / "copia do projeto"
    python = here / ".venv" / "Scripts" / "python.exe"
    (here / "plugin" / ".claude-plugin").mkdir(parents=True)
    (here / "plugin" / ".claude-plugin" / "plugin.json").write_text("{}", encoding="utf-8")
    written = manifest["mcpServers"]["piu"]["command"].replace("${CLAUDE_PLUGIN_ROOT}", (here / "plugin").as_posix())
    check("o registro à mão e o plugin escrevem o mesmo comando", registration.plugin_command(str(python), here) == written,
          f"{registration.plugin_command(str(python), here)} {written}")
    check("um Python de outro lugar fica como está", registration.plugin_command("C:\\Python\\python.exe", here)
          == "C:\\Python\\python.exe")

    state = {"list": [], "calls": []}

    def claude(*args):
        state["calls"].append(args)
        if args[:2] == ("plugin", "list"):
            return json.dumps(state["list"])
        if args[:2] == ("plugin", "install"):
            state["list"] = [{"id": "piu@piu", "enabled": True, "folderVersion": "1.0.0", "readFromFolder": str(here / "plugin")}]
        if args[:2] == ("plugin", "uninstall"):
            state["list"] = []
        return "{}"

    config = TMP / "claude.json"
    config.write_text(json.dumps({"mcpServers": {"piu": {"command": str(python), "args": ["-m", "piu"]}}}), encoding="utf-8")
    studio = TMP / "studio.json"
    studio.write_text(config.read_text(encoding="utf-8"), encoding="utf-8")
    files = [(mcpservers.CLAUDE_CODE, "Claude Code", str(config)), (mcpservers.LMSTUDIO, "LM Studio", str(studio))]
    logs = TMP / "logs-plugin"
    said = plugin.ensure(logs, here, "2.0.0", claude, files)
    entry = json.loads(config.read_text(encoding="utf-8"))["mcpServers"]["piu"]
    check("quem já usa o Piu no Claude recebe as skills ao atualizar", "skills" in said and state["list"] != [], said)
    check("o registro antigo passa a ser igual ao do plugin, e o de outros programas não muda",
          entry["command"] == written and json.loads(studio.read_text(encoding="utf-8"))["mcpServers"]["piu"]["command"]
          == str(python), str(entry))
    state["calls"].clear()
    check("na mesma versão, nem chama o Claude Code", plugin.ensure(logs, here, "2.0.0", claude, files) == ""
          and state["calls"] == [])
    check("numa versão nova, atualiza sem avisar", plugin.ensure(logs, here, "2.1.0", claude, files) == ""
          and ("plugin", "update", "piu@piu") in state["calls"])
    plugin.uninstall(claude)
    check("quem tirou o plugin não o recebe de volta", plugin.ensure(logs, here, "2.2.0", claude, files) == ""
          and state["list"] == [])
    check("quem nunca usou o Piu no Claude não recebe nada",
          plugin.ensure(TMP / "logs-2", here, "2.0.0", claude, []) == "" and state["list"] == [])
    elsewhere = TMP / "outra copia" / "plugin"
    (elsewhere / ".claude-plugin").mkdir(parents=True)
    (elsewhere / ".claude-plugin" / "plugin.json").write_text("{}", encoding="utf-8")
    state["list"] = [{"id": "piu@piu", "enabled": True, "readFromFolder": str(elsewhere)}]
    state["calls"].clear()
    plugin.ensure(TMP / "logs-3", here, "2.0.0", claude, files)
    check("o plugin que vem de outra cópia do projeto fica como está", state["calls"] == [("plugin", "list", "--json")],
          str(state["calls"]))
    check("pasta sem o plugin explica o que falta", "Falta o arquivo" in refused(
        lambda: plugin.install(TMP / "vazia", claude, files)))


def main() -> None:
    hidden_desktop.protect()
    for test in (test_focus, test_steps, test_ready, test_permissions, test_forgive, test_landed, test_elements,
                 test_windows_and_apps, test_files, test_skills, test_helper, test_quiet, test_tabs, test_prompt, test_plugin):
        print(f"\n== {test.__name__[5:]}", flush=True)
        try:
            test()
        except Exception as exc:  # um grupo que quebra não esconde os outros
            import traceback

            traceback.print_exc()
            check(f"{test.__name__} terminou sem exceção", False, f"{type(exc).__name__}: {exc}")
    failed = [name for name, ok, _detail in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} verificações passaram")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
