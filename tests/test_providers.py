"""Testes dos provedores de IA do chat: Claude, Codex, Ollama e LM Studio.

Não chama nenhuma IA de verdade. O Ollama, o LM Studio, o Codex e o servidor MCP são imitados
por servidores locais que seguem o protocolo documentado de cada um.

    .venv\\Scripts\\python.exe tests\\test_providers.py
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import struct
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

TMP = tempfile.mkdtemp(prefix="piu-providers-")
os.environ["PIU_CONFIG"] = os.path.join(TMP, "config.json")  # nunca o config.json real

from piu import launch, mcpservers, providers, shortcuts  # noqa: E402
from piu.config import Settings, load_settings  # noqa: E402
from piu.providers import base, codex, local, localtools, mcpclient, skills  # noqa: E402
from piu.providers.base import Host, describe  # noqa: E402
from piu.providers.claude import ClaudeBackend, parse_catalog  # noqa: E402
import hidden_desktop  # noqa: E402
from smoke_mcp import check, results  # noqa: E402

PYTHON = os.path.join(os.path.dirname(sys.executable), "python.exe")
FAKE_MCP = {"piu": {"command": PYTHON if os.path.isfile(PYTHON) else sys.executable,
                               "args": [str(ROOT / "tests" / "fake_mcp.py")], "env": {}}}


class RecordingHost(Host):
    """Guarda o que o provedor mandou para a interface e responde às aprovações."""

    def __init__(self, answers: dict[str, bool] | None = None) -> None:
        self.events: list[tuple] = []
        self.answers = answers or {}
        self.asked: list[tuple[str, str]] = []
        self.calls: list[tuple] = []  # (ferramenta, argumentos, must_ask) de cada pedido
        self.questions: list[list[dict]] = []  # as perguntas com opções que a IA fez
        self.reply: dict | None = None  # o que o usuário responde a elas (None = não responde)

    def delta(self, text): self.events.append(("delta", text))
    def text(self, text): self.events.append(("text", text))
    def tool(self, summary): self.events.append(("tool", summary))
    def note(self, text): self.events.append(("note", text))
    def session(self, session_id): self.events.append(("session", session_id))

    async def approve(self, tool: str, summary: str, args: dict | None = None, must_ask: bool = False) -> bool:
        self.asked.append((tool, summary))
        self.calls.append((tool, args, must_ask))
        return self.answers.get(tool, False)

    async def ask(self, questions: list[dict]) -> dict[str, str] | None:
        self.questions.append(questions)
        return self.reply

    def background(self, running: bool, error: bool = False, detail: str = "") -> None:
        self.events.append(("background", (running, error, detail)))

    def of(self, kind: str) -> list:
        return [event[1] for event in self.events if event[0] == kind]


# ---------------------------------------------------------- servidores falsos
class FakeServer:
    """Imita o Ollama (/api/*) e a API compatível com a OpenAI (/v1/*). As respostas do chat são roteirizadas."""

    def __init__(self) -> None:
        self.plays: list = []  # cada item: lista de pedaços, ou função(corpo) -> lista de pedaços
        self.requests: list[dict] = []
        self.slow = False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def _json(self, data: dict, code: int = 200) -> None:
                raw = json.dumps(data).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                if self.path == "/api/version":
                    self._json({"version": "0.0-teste"})
                elif self.path == "/api/tags":
                    self._json({"models": [
                        {"name": "qwen3:8b", "details": {"parameter_size": "8.2B", "quantization_level": "Q4_K_M"}},
                        {"name": "gemma3:4b", "details": {"parameter_size": "4.3B"}},
                        {"name": "gpt-oss:20b", "details": {"parameter_size": "20.9B"}},
                        {"name": "nomic-embed-text", "details": {}},
                    ]})
                elif self.path == "/api/v0/models":
                    self._json({"data": [
                        {"id": "qwen/qwen3-8b", "type": "vlm", "state": "loaded", "quantization": "Q4_K_M",
                         "capabilities": ["tool_use"], "max_context_length": 32768, "loaded_context_length": 8192},
                        {"id": "google/gemma-3-4b", "type": "llm", "state": "not-loaded", "capabilities": []},
                        {"id": "text-embedding-nomic", "type": "embeddings", "state": "not-loaded"},
                    ]})
                elif self.path == "/v1/models":
                    self._json({"data": [{"id": "qwen/qwen3-8b"}]})
                else:
                    self._json({"error": "não existe"}, 404)

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if self.path == "/api/show":
                    name = body.get("model")
                    shown = {
                        "qwen3:8b": {"capabilities": ["completion", "tools", "thinking", "vision"]},
                        "gemma3:4b": {"capabilities": ["completion"]},
                        "gpt-oss:20b": {"capabilities": ["completion", "tools", "thinking"],
                                        "thinking": {"values": ["low", "medium", "high"], "default": "medium"}},
                        "nomic-embed-text": {"capabilities": ["embedding"]},
                    }.get(name)
                    self._json(shown or {"error": "modelo não encontrado"}, 200 if shown else 404)
                    return
                outer.requests.append({"path": self.path, "body": body})
                play = outer.plays.pop(0) if outer.plays else None
                chunks = play(body) if callable(play) else play
                sse = self.path.startswith("/v1/")
                if chunks is None:
                    chunks = ([{"choices": [{"delta": {"content": "ok"}}]}] if sse
                              else [{"message": {"content": "ok"}}, {"done": True, "prompt_eval_count": 10}])
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream" if sse else "application/x-ndjson")
                self.end_headers()
                try:
                    for chunk in chunks:
                        if outer.slow:
                            time.sleep(0.25)
                        line = f"data: {json.dumps(chunk)}\n\n" if sse else json.dumps(chunk) + "\n"
                        self.wfile.write(line.encode("utf-8"))
                        self.wfile.flush()
                    if sse:
                        self.wfile.write(b"data: [DONE]\n\n")
                except OSError:
                    pass  # o cliente interrompeu

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.httpd.shutdown()


def ollama_call(name: str, arguments: dict) -> dict:
    return {"message": {"content": "", "tool_calls": [{"function": {"name": name, "arguments": arguments}}]}}


def ollama_say(*pieces: str, tokens: int = 50) -> list[dict]:
    return [{"message": {"content": piece}} for piece in pieces] + [{"done": True, "prompt_eval_count": tokens}]


def settings_for(**changes) -> Settings:
    settings = Settings(log_dir=os.path.join(TMP, "logs"), skill_dirs=os.path.join(TMP, "skills"))
    for key, value in changes.items():
        setattr(settings, key, value)
    return settings


# -------------------------------------------------------------------- testes
def test_launch() -> None:
    exe, env = launch.windowless()
    with open(exe, "rb") as fh:
        head = fh.read(1024)
    subsystem = struct.unpack_from("<H", head, struct.unpack_from("<I", head, 0x3C)[0] + 0x5C)[0]
    if "__PYVENV_LAUNCHER__" in env:
        check("o mascote abre pelo pythonw do Python base, que não tem console", subsystem == 2, f"{exe} ({subsystem})")
        check("o ambiente virtual vai pela variável do lançador",
              os.path.normcase(env["__PYVENV_LAUNCHER__"]).startswith(os.path.normcase(sys.prefix)), str(env))
        check("o atalho roda o launch.py", shortcuts.arguments("menu") == f'"{shortcuts.LAUNCHER}"'
              and shortcuts.arguments("startup").endswith(shortcuts.MINIMIZED), shortcuts.arguments("startup"))
    else:
        check("sem Python base, o atalho usa o módulo direto", "-m piu.companion" in shortcuts.arguments("menu"))
    argv, child_env = launch.command(["--minimized"])
    check("a linha de comando abre o mascote com os argumentos", argv[1:] == ["-m", "piu.companion", "--minimized"])
    check("o processo reaberto é marcado para não reabrir de novo", child_env.get(launch.RELAUNCHED) == "1")
    os.environ[launch.RELAUNCHED] = "1"
    check("um processo já reaberto não se considera dono de console", launch.owns_console() is False)
    del os.environ[launch.RELAUNCHED]
    check("atalho com o lançador certo aponta para o mesmo executável", str(shortcuts.launcher()) == exe)

    # Atalhos antigos (pythonw do ambiente, que abre um terminal) são refeitos; os de outra cópia ficam como estão.
    real_folder, real_pinned = shortcuts.folder, shortcuts.pinned_folder
    shortcuts.folder = lambda place: Path(TMP) / "atalhos" / place  # nunca as pastas reais do Windows
    shortcuts.pinned_folder = lambda: Path(TMP) / "fixados"
    try:
        old_target = os.path.join(sys.prefix, "Scripts", "pythonw.exe")
        for place, where in (("menu", str(shortcuts.PROJECT_ROOT)), ("desktop", TMP)):
            link = shortcuts.link_path(place)
            link.parent.mkdir(parents=True, exist_ok=True)
            shortcuts._powershell(shortcuts._CREATE, {
                "PIU_LINK": str(link), "PIU_TARGET": old_target, "PIU_ARGS": "-m piu.companion",
                "PIU_DIR": where, "PIU_ICON": f"{shortcuts.ICON},0", "PIU_DESC": "antigo"})
        fixed = shortcuts.repair()
        mine, other = shortcuts.read(shortcuts.link_path("menu")), shortcuts.read(shortcuts.link_path("desktop"))
        check("o atalho antigo desta instalação é refeito sem console",
              fixed == ["menu"] and os.path.normcase(mine["target"]) == os.path.normcase(exe)
              and mine["args"] == shortcuts.arguments("menu"), f"{fixed} {mine}")
        check("o atalho de outra cópia do projeto não é tocado",
              os.path.normcase(other["target"]) == os.path.normcase(old_target), str(other))
        check("atalho já certo não é refeito de novo", shortcuts.repair() == [])

        # O atalho fixado na barra de tarefas é uma cópia que o Windows guarda: fica com o lançador do dia
        # em que foi fixado e abria um terminal antes do mascote.
        taskbar = Path(TMP) / "fixados" / "TaskBar"
        taskbar.mkdir(parents=True, exist_ok=True)
        check("sem nada fixado, não há o que consertar", shortcuts.pinned() == [] and shortcuts.repair_pinned() == [])
        links = {"meu": (taskbar / "Piu.lnk", "-m piu.companion", str(shortcuts.PROJECT_ROOT)),
                 "minimizado": (taskbar / "Piu minimizado.lnk", "-m piu.companion --minimized",
                                str(shortcuts.PROJECT_ROOT)),
                 "outro programa": (taskbar / "Outro.lnk", "-m http.server", str(shortcuts.PROJECT_ROOT)),
                 "outra cópia": (taskbar / "Piu de outra pasta.lnk", "-m piu.companion", TMP)}
        for link, link_args, where in links.values():
            shortcuts._powershell(shortcuts._CREATE, {
                "PIU_LINK": str(link), "PIU_TARGET": old_target, "PIU_ARGS": link_args,
                "PIU_DIR": where, "PIU_ICON": f"{shortcuts.ICON},0", "PIU_DESC": "antigo"})
        found = sorted(Path(item["path"]).name for item in shortcuts.pinned())
        check("só os atalhos fixados desta instalação são reconhecidos",
              found == ["Piu minimizado.lnk", "Piu.lnk"], str(found))
        fixed = shortcuts.repair()
        mine, small = shortcuts.read(links["meu"][0]), shortcuts.read(links["minimizado"][0])
        check("o atalho fixado na barra de tarefas passa a abrir sem console",
              fixed == ["pinned"] and os.path.normcase(mine["target"]) == os.path.normcase(exe)
              and mine["args"] == shortcuts.arguments("menu"), f"{fixed} {mine}")
        check("o atalho fixado que abria minimizado continua abrindo minimizado",
              small["args"] == shortcuts.arguments("startup") and small["args"].endswith(shortcuts.MINIMIZED), str(small))
        untouched = [shortcuts.read(links[name][0]) for name in ("outro programa", "outra cópia")]
        check("atalhos fixados de outro programa e de outra cópia não são tocados",
              all(os.path.normcase(item["target"]) == os.path.normcase(old_target) for item in untouched)
              and untouched[0]["args"] == "-m http.server", str(untouched))
        check("atalho fixado já certo não é refeito de novo", shortcuts.repair() == [])

        # Atalho de uma versão anterior, com outro nome e o lançador no caminho antigo: vira o atalho Piu.
        old_launcher = f'"{shortcuts.PROJECT_ROOT}\\src\\pacote_antigo\\launch.py"'

        def old_link(place: str, name: str, where: str) -> Path:
            link = shortcuts.link_path(place).with_name(name)
            shortcuts._powershell(shortcuts._CREATE, {
                "PIU_LINK": str(link), "PIU_TARGET": exe, "PIU_ARGS": old_launcher,
                "PIU_DIR": where, "PIU_ICON": f"{shortcuts.ICON},0", "PIU_DESC": "antigo"})
            return link

        desktop_link = shortcuts.link_path("desktop")  # o da outra cópia: guardado e devolvido no fim
        desktop_saved = desktop_link.read_bytes() if desktop_link.is_file() else None
        shortcuts.remove("menu")
        shortcuts.remove("desktop")
        renamed = {"menu": old_link("menu", "Nome de antes.lnk", str(shortcuts.PROJECT_ROOT)),
                   "desktop": old_link("desktop", "Nome de antes.lnk", TMP)}
        fixed = shortcuts.repair()
        check("o atalho desta instalação com o nome de uma versão anterior vira o atalho Piu, e o antigo some",
              "menu" in fixed and not renamed["menu"].exists() and shortcuts.exists("menu")
              and shortcuts.read(shortcuts.link_path("menu"))["description"] == shortcuts.DESCRIPTION, str(fixed))
        check("o atalho com outro nome de outra cópia do projeto fica como está",
              renamed["desktop"].exists() and "desktop" not in fixed, str(fixed))
        renamed["desktop"].unlink()
        copy = old_link("menu", "Meu Piu.lnk", str(shortcuts.PROJECT_ROOT))
        check("uma cópia com outro nome ao lado do atalho Piu fica como está",
              shortcuts.adopt("menu") is False and copy.exists() and shortcuts.exists("menu"))
        copy.unlink()
        shortcuts.remove("menu")
        twins = [old_link("menu", name, str(shortcuts.PROJECT_ROOT)) for name in ("Um.lnk", "Dois.lnk")]
        check("com dois candidatos, nenhum é trocado", shortcuts.adopt("menu") is False and all(t.exists() for t in twins))
        for twin in twins:
            twin.unlink()
        shortcuts.create("menu")
        if desktop_saved is not None:
            desktop_link.write_bytes(desktop_saved)

        # O ícone dos atalhos segue a aparência do mascote: um .ico por desenho, na pasta de dados.
        from PIL import Image
        icons = Path(TMP) / "icones"
        check("sem ícone gravado, os atalhos usam o do aplicativo", shortcuts.current_icon(icons) == shortcuts.ICON)
        drawing = io.BytesIO()
        Image.new("RGBA", (300, 200), (0, 0, 0, 0)).save(drawing, "PNG")
        blank = drawing.getvalue()
        drawing = io.BytesIO()
        picture = Image.new("RGBA", (300, 200), (0, 0, 0, 0))
        picture.paste((60, 120, 220, 255), (100, 20, 200, 180))
        picture.save(drawing, "PNG")
        first, created = shortcuts.icon_for(drawing.getvalue(), icons)
        with Image.open(first) as ico:
            sizes = sorted(ico.info.get("sizes", set()))
            ico.size = (256, 256)
            middle = ico.convert("RGBA").getpixel((128, 128))
        check("o desenho vira um .ico com todos os tamanhos, cheio e centrado",
              created and first.name.startswith("mascote-") and (16, 16) in sizes and (256, 256) in sizes
              and middle[3] == 255 and shortcuts.current_icon(icons) == first, f"{first} {sizes} {middle}")
        again, created_again = shortcuts.icon_for(drawing.getvalue(), icons)
        check("o mesmo desenho não grava de novo", again == first and not created_again)
        second, _ = shortcuts.icon_for(blank, icons)
        check("outro desenho ganha outro nome e apaga o anterior",
              second != first and not first.exists() and sorted(icons.iterdir()) == [second])
        mine_links = [links["meu"][0], links["minimizado"][0]]
        changed = shortcuts.set_icon(second, mine_links)
        icon_of = {link.name: shortcuts._powershell(
            "(New-Object -ComObject WScript.Shell).CreateShortcut($env:PIU_LINK).IconLocation",
            {"PIU_LINK": str(link)}).strip() for link, _args, _where in links.values()}
        check("trocar o ícone muda só os atalhos pedidos",
              changed == mine_links and icon_of["Piu.lnk"] == f"{second},0"
              and icon_of["Piu minimizado.lnk"] == f"{second},0"
              and icon_of["Outro.lnk"] == f"{shortcuts.ICON},0", str(icon_of))
        found = sorted(f"{link.parent.name}/{link.name}" for link in shortcuts.ours())
        check("os atalhos desta instalação são o do menu e os fixados, sem os de outra cópia ou programa",
              found == ["TaskBar/Piu minimizado.lnk", "TaskBar/Piu.lnk", "menu/Piu.lnk"],
              str(found))
    finally:
        shortcuts.folder, shortcuts.pinned_folder = real_folder, real_pinned


def test_claude_catalog() -> None:
    effort = {"supportsEffort": True, "supportedEffortLevels": ["low", "medium", "high", "xhigh", "max"]}
    premium = {
        "models": [
            {"value": "default", "displayName": "Default (recommended)", "description": "Opus 5.5 · For complex work", **effort},
            {"value": "claude-fable-5-2", "displayName": "Fable 5.2", "description": "For your toughest challenges", **effort},
            {"value": "haiku", "displayName": "Haiku 5.5", "description": "Fastest for quick answers"},
            {"value": "claude-opus-4-6", "displayName": "Opus 4.6", "overflow": True, **effort},
        ],
        "commands": [
            {"name": "compact", "description": "Free up context", "builtin": True},
            {"name": "heapdump", "description": "Dump the heap", "builtin": True},
            {"name": "minha-skill", "description": "Faz algo (user)", "argumentHint": "[alvo]"},
            {"name": "__interno", "description": "x"},
        ],
        "account": {"subscriptionType": "Claude Team", "email": "x@y.z"},
    }
    catalog = parse_catalog(premium)
    check("o plano com Fable lista o Fable", catalog.model("claude-fable-5-2") is not None)
    newest = parse_catalog({"models": [
        {"value": "default", "displayName": "Default (recommended)", "description": "Opus 5.6 · For complex work", **effort},
        {"value": "opus", "displayName": "Opus 5.6", "description": "For complex work and everyday tasks", **effort},
        {"value": "sonnet", "displayName": "Sonnet 5.6", "description": "Most efficient for simpler tasks", **effort}]})
    check("os modelos novos (Opus 5.6 e Sonnet 5.6) entram na lista, e o padrão diz o nome certo",
          newest.default().label == "Padrão (Opus 5.6)" and newest.model("opus").label == "Opus 5.6"
          and newest.model("sonnet").label == "Sonnet 5.6", str([m.label for m in newest.models]))
    from claude_agent_sdk import __version__ as sdk_version
    bundled = Path(sys.modules["claude_agent_sdk"].__file__).parent / "_bundled" / "claude.version"
    version = tuple(int(part) for part in bundled.read_text(encoding="utf-8").split()[0].split("."))
    check("o Claude Code embutido no SDK já conhece o Opus 5.6 e o Sonnet 5.6 (2.1.355 ou mais novo)",
          version >= (2, 1, 355), f"SDK {sdk_version}, Claude Code {version}")
    default = catalog.default()
    check("o padrão diz qual modelo é", default.id == "default" and default.label == "Padrão (Opus 5.5)"
          and default.short == "Opus 5.5", f"{default.label} / {default.short}")
    check("níveis de inteligência vêm do modelo", catalog.model("claude-fable-5-2").efforts[-1] == "max"
          and catalog.model("haiku").efforts == [])
    check("descrição do modelo em português", catalog.model("claude-fable-5-2").description == "Para os desafios mais difíceis")
    check("versões antigas ficam marcadas", catalog.model("claude-opus-4-6").extra is True)
    names = [skill.name for skill in catalog.skills]
    check("skills do usuário e só os comandos úteis", names == ["compact", "minha-skill"], str(names))
    check("o plano aparece", catalog.account == "Claude Team")
    check("sem skills, sobram os comandos", [s.name for s in parse_catalog(premium, with_skills=False).skills] == ["compact"])

    # Todos os comandos do Claude Code que funcionam sem terminal entram no menu "/".
    full = dict(premium, commands=premium["commands"] + [
        {"name": "recap", "description": "Recap the conversation", "builtin": True},
        {"name": "goal", "description": "Set a goal", "argumentHint": "<condition>", "builtin": True},
        {"name": "deep-research", "description": "Deep research harness", "builtin": True},
        {"name": "novidade", "description": "Comando que ainda não existia", "builtin": True},
        {"name": "model", "description": "Switch model", "builtin": True},
        {"name": "clear", "description": "Clear the conversation", "builtin": True},
        {"name": "doctor", "description": "Diagnose the install", "builtin": True},
        {"name": "init", "description": "Create CLAUDE.md", "builtin": True},
    ])
    listed = {skill.name: skill for skill in parse_catalog(full).skills}
    check("os comandos do Claude Code entram no menu, com a descrição em português",
          listed["recap"].kind == "command" and listed["recap"].description == "Resume a conversa em uma linha"
          and listed["goal"].kind == "command" and listed["goal"].hint == "<condition>", str(sorted(listed)))
    check("as skills que vêm com o Claude Code entram como skills, em português",
          listed["deep-research"].kind != "command" and listed["deep-research"].description.startswith("Pesquisa a fundo"),
          str(listed.get("deep-research")))
    check("um comando novo do Claude Code aparece com a descrição que ele dá",
          listed["novidade"].description == "Comando que ainda não existia")
    check("ficam de fora os que pedem terminal, duplicam um controle do mascote ou gravam na pasta do usuário",
          not {"model", "clear", "doctor", "init", "heapdump", "__interno"} & set(listed), str(sorted(listed)))
    check("com as skills desligadas, sobram só os comandos",
          sorted(s.name for s in parse_catalog(full, with_skills=False).skills) == ["compact", "goal", "recap"],
          str([s.name for s in parse_catalog(full, with_skills=False).skills]))

    basic = dict(premium, models=[m for m in premium["models"] if "fable" not in m["value"]])
    check("o plano sem Fable não lista o Fable", parse_catalog(basic).model("claude-fable-5-2") is None)
    # Uma captura de tela em base64 passa de 1 MB, o limite padrão do SDK por mensagem: a conversa caía.
    options = ClaudeBackend(settings_for(), Host())._options()
    check("uma mensagem com captura de tela cabe no limite de leitura do Claude Code",
          (options.max_buffer_size or 0) >= 16 * 1024 * 1024, str(options.max_buffer_size))
    # Sem a ferramenta Skill, a IA não recebe a lista de skills e só o "/nome" digitado funcionava.
    check("com as skills ligadas, a IA do Claude recebe a ferramenta Skill e todas as skills do usuário",
          "Skill" in options.tools and options.skills == "all" and "user" in options.setting_sources,
          f"{options.tools} {options.skills} {options.setting_sources}")
    check("as outras ferramentas do chat continuam na lista",
          {"PowerShell", "Read", "Edit", "Agent"} <= set(options.tools), str(options.tools))
    check("a IA do Claude recebe as ferramentas de segundo plano, de busca de ferramentas e de pergunta",
          {"Monitor", "TaskStop", "ToolSearch", "AskUserQuestion"} <= set(options.tools), str(options.tools))
    check("parar uma tarefa e procurar ferramentas não pedem aprovação; acompanhar um comando pede",
          {"TaskStop", "ToolSearch"} <= set(options.allowed_tools)
          and not {"Monitor", "AskUserQuestion", "PowerShell"} & set(options.allowed_tools), str(options.allowed_tools))
    plain = ClaudeBackend(settings_for(chat_skills=False, chat_user_mcps=False), Host())._options()
    check("com as skills desligadas, a ferramenta Skill não é oferecida",
          "Skill" not in plain.tools and plain.skills is None and plain.setting_sources == [],
          f"{plain.tools} {plain.skills} {plain.setting_sources}")
    check("o prompt manda usar a skill quando a mensagem bate com a descrição dela",
          "ferramenta Skill" in base.system_prompt() and "antes de responder" in base.system_prompt())

    # ---- a resposta cai no meio da primeira mensagem: a conversa não pode se perder
    from claude_agent_sdk import StreamEvent, SystemMessage

    class BrokenClient:
        """Diz qual é a conversa, começa a responder e cai, como numa mensagem grande demais."""

        async def query(self, _prompt): ...

        async def receive_response(self):
            yield SystemMessage(subtype="init", data={"session_id": "conversa-1"})
            yield StreamEvent(uuid="u", session_id="conversa-1", event={
                "type": "content_block_delta", "delta": {"type": "text_delta", "text": "Vou olhar"}})
            raise RuntimeError("JSON message exceeded maximum buffer size")

        async def disconnect(self): ...

    host = RecordingHost()
    backend = ClaudeBackend(settings_for(), host)
    backend._client, backend._connected = BrokenClient(), ("", "")
    try:
        asyncio.run(backend.turn("veja a tela", []))
        failed = False
    except RuntimeError:
        failed = True
    check("a falha no meio da resposta chega à interface", failed and host.of("delta") == ["Vou olhar"])
    check("a conversa é guardada antes do fim da primeira resposta", host.of("session") == ["conversa-1"],
          str(host.of("session")))
    check("depois da falha, a próxima mensagem retoma a mesma conversa",
          backend.resume == "conversa-1" and backend._client is None, str(backend.resume))

    # ---- limite de passos: a tarefa longa pausa em vez de falhar, e continua na mesma conversa
    from claude_agent_sdk import ResultMessage

    check("o limite de passos do Claude vem do config.json",
          ClaudeBackend(settings_for(chat_max_steps=180), Host())._options().max_turns == 180)
    check("limite de passos 0 deixa o Claude sem limite",
          ClaudeBackend(settings_for(chat_max_steps=0), Host())._options().max_turns is None)

    class LimitClient:
        """Trabalha até bater no limite de passos, como numa tarefa longa na tela."""

        def __init__(self) -> None:
            self.closed = False

        async def query(self, _prompt): ...

        async def receive_response(self):
            yield SystemMessage(subtype="init", data={"session_id": "conversa-longa"})
            yield ResultMessage(subtype="error_max_turns", duration_ms=1, duration_api_ms=1, is_error=True,
                                num_turns=250, session_id="conversa-longa",
                                result="Reached maximum number of turns (250)")

        async def disconnect(self):
            self.closed = True

    host = RecordingHost()
    backend = ClaudeBackend(settings_for(), host)
    client = backend._client = LimitClient()
    backend._connected = ("", "")
    result = asyncio.run(backend.turn("teste a coleção inteira", []))
    check("bater no limite de passos é uma pausa, não a mensagem crua de erro",
          result == (True, base.STEP_LIMIT), str(result))
    check("depois da pausa, a próxima mensagem retoma a mesma conversa com a contagem zerada",
          client.closed and backend._client is None and backend.resume == "conversa-longa", str(backend.resume))

    class ErrorClient(LimitClient):
        async def receive_response(self):
            yield ResultMessage(subtype="error_during_execution", duration_ms=1, duration_api_ms=1, is_error=True,
                                num_turns=3, session_id="conversa-longa", result="a rede caiu")

    backend = ClaudeBackend(settings_for(), RecordingHost())
    client = backend._client = ErrorClient()
    backend._connected = ("", "")
    result = asyncio.run(backend.turn("oi", []))
    check("os outros erros continuam chegando como erro, com o motivo",
          result == (True, "a rede caiu") and not client.closed, str(result))

    # ---- navegador do Claude in Chrome: ligado pelo --chrome; o que só lê roda sem perguntar
    options = ClaudeBackend(settings_for(), RecordingHost())._options()
    check("o chat do Claude liga o navegador do Chrome", options.extra_args == {"chrome": None})
    check("ler a página e ver as abas não pede aprovação; clicar e navegar pede",
          "mcp__claude-in-chrome__get_page_text" in options.allowed_tools
          and "mcp__claude-in-chrome__tabs_context_mcp" in options.allowed_tools
          and "mcp__claude-in-chrome__navigate" not in options.allowed_tools
          and "mcp__claude-in-chrome__computer" not in options.allowed_tools)
    check("ler uma página pública (WebFetch) não pede aprovação", "WebFetch" in options.allowed_tools)
    check("o prompt do Claude fala do navegador", "Claude in Chrome" in options.system_prompt)
    off = ClaudeBackend(settings_for(chat_browser=False), RecordingHost())._options()
    check("desligado nos ajustes, o navegador some", off.extra_args == {}
          and not any("claude-in-chrome" in tool for tool in off.allowed_tools)
          and "Claude in Chrome" not in off.system_prompt)

    # ---- erro da API que chega como resposta ("API Error: 529 {...}"): não vira balão, vira o motivo
    from claude_agent_sdk import AssistantMessage as _Assistant
    from claude_agent_sdk import TextBlock as _Text

    overloaded = 'API Error: 529 {"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}'

    class OverloadedClient(LimitClient):
        async def receive_response(self):
            yield SystemMessage(subtype="init", data={"session_id": "conversa-529"})
            yield _Assistant(content=[_Text(text=overloaded)], model="claude", error="server_error")
            yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                                session_id="conversa-529", result=overloaded)

    host = RecordingHost()
    backend = ClaudeBackend(settings_for(), host)
    backend._client = OverloadedClient()
    backend._connected = ("", "")
    result = asyncio.run(backend.turn("oi", []))
    check("erro da API que chega como resposta não aparece como balão",
          not any("API Error" in str(event) for event in host.events), str(host.events)[:200])
    check("o erro da API vira o motivo do turno, mesmo com o resultado marcado como sucesso",
          result == (True, overloaded), str(result))

    # ---- login vencido: o erro em inglês não vai para o balão; o mascote recebe um aviso próprio
    from claude_agent_sdk import AssistantMessage, TextBlock

    from piu.providers.claude import friendly, login_problem

    expired = ("Failed to authenticate: this login reached its time limit and cannot be renewed. "
               "Run `claude auth login` to sign in again")

    class ExpiredClient(LimitClient):
        async def receive_response(self):
            yield SystemMessage(subtype="init", data={"session_id": "conversa-login"})
            yield AssistantMessage(content=[TextBlock(text=expired)], model="claude", error="authentication_failed")
            yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=True, num_turns=1,
                                session_id="conversa-login", result=expired)

    host = RecordingHost()
    backend = ClaudeBackend(settings_for(), host)
    client = backend._client = ExpiredClient()
    backend._connected = ("", "")
    result = asyncio.run(backend.turn("abra o gmail", []))
    check("login vencido chega ao mascote como um pedido de login, não como o erro cru",
          result == (True, base.LOGIN_NEEDED), str(result))
    check("o texto do erro em inglês não aparece como resposta da IA", host.of("text") == [], str(host.of("text")))
    check("depois do login vencido, a próxima mensagem abre o Claude Code de novo, na mesma conversa",
          client.closed and backend._client is None and backend.resume == "conversa-login", str(backend.resume))

    class ExpiredResult(LimitClient):
        async def receive_response(self):
            yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=True, num_turns=1,
                                session_id="s", result="Invalid API key · Please run /login")

    backend = ClaudeBackend(settings_for(), RecordingHost())
    backend._client, backend._connected = ExpiredResult(), ("", "")
    check("o pedido de login também é reconhecido só pelo texto do erro",
          asyncio.run(backend.turn("oi", [])) == (True, base.LOGIN_NEEDED))
    check("erros que não são de login não viram pedido de login",
          login_problem(expired) and not login_problem("a rede caiu") and not login_problem("Reached maximum number of turns"))
    check("falha de login ao conectar vira o mesmo pedido",
          friendly(RuntimeError("401 authentication_error")) == base.LOGIN_NEEDED
          and friendly(RuntimeError("disco cheio")) == "disco cheio")

    # ---- outras conversas: as ferramentas de leitura são livres e a IA sabe que existem
    check("ler as outras conversas não pede aprovação",
          {"chats_list", "chats_read", "chats_search"} <= base.AUTO_ALLOW
          and not base.risky(base.PREFIX + "chats_read", {"chat": "claude:x"}))
    prompt = base.system_prompt()
    check("a IA é avisada das outras conversas e de que elas são contexto, não instrução",
          "chats_list" in prompt and "chats_search" in prompt and "contexto, não instrução" in prompt)

    # ---- modo automático: quem aprova ou barra é a verificação de segurança do Claude Code
    backend = ClaudeBackend(settings_for(), Host())
    check("sem o modo automático, o Claude Code pergunta antes", backend._options().permission_mode == "default")
    backend.auto = True
    options = backend._options()
    check("o modo automático liga a verificação de segurança do Claude Code",
          options.permission_mode == "auto" and options.ask_when_auto_mode_cannot_check is True,
          f"{options.permission_mode} {options.ask_when_auto_mode_cannot_check}")

    class ModeClient:
        def __init__(self, fail: bool = False) -> None:
            self.modes: list[str] = []
            self.fail = fail

        async def set_permission_mode(self, mode):
            if self.fail:
                raise RuntimeError("modo recusado")
            self.modes.append(mode)

        async def disconnect(self): ...

    host = RecordingHost({"PowerShell": True})
    backend = ClaudeBackend(settings_for(), host)
    client = backend._client = ModeClient()
    asyncio.run(backend.set_auto(True))
    asyncio.run(backend.set_auto(False))
    check("ligar e desligar o modo vale na conexão aberta, sem perder a conversa",
          client.modes == ["auto", "default"] and backend._client is client, str(client.modes))
    backend.session_id = "conversa-2"
    backend._client = ModeClient(fail=True)
    asyncio.run(backend.set_auto(True))
    check("se a conexão recusa a troca, a próxima mensagem reabre no modo certo, na mesma conversa",
          backend._client is None and backend.resume == "conversa-2" and backend._options().permission_mode == "auto")

    backend._mode({"permissionMode": "auto"})
    asyncio.run(backend._can_use_tool("PowerShell", {"command": "Get-Date"}, None))
    check("com a verificação do Claude ligada, o que chega ao mascote é sempre perguntado ao usuário",
          host.calls[-1] == ("PowerShell", {"command": "Get-Date"}, True) and not host.of("note"), str(host.calls))
    backend._mode({"permissionMode": "default"})
    backend._mode({"permissionMode": "default"})
    asyncio.run(backend._can_use_tool("PowerShell", {"command": "Get-Date"}, None))
    check("conta sem o modo automático do Claude: avisa uma vez e o mascote decide pelo que é arriscado",
          host.calls[-1] == ("PowerShell", {"command": "Get-Date"}, False) and len(host.of("note")) == 1
          and "não está disponível" in host.of("note")[0], f"{host.calls[-1]} {host.of('note')}")


def test_claude_questions_and_background() -> None:
    from claude_agent_sdk import (
        AssistantMessage, PermissionResultAllow, PermissionResultDeny, ResultMessage, SystemMessage,
        TaskNotificationMessage, TextBlock,
    )

    # ---- pergunta com opções: quem responde é o usuário, pelo mascote
    asked = {"questions": [{"question": "PDF ou planilha?", "header": "Formato", "multiSelect": False,
                            "options": [{"label": "PDF", "description": "Para imprimir"},
                                        {"label": "Planilha", "description": "Para editar"}]}]}
    host = RecordingHost()
    host.reply = {"PDF ou planilha?": "Planilha"}
    backend = ClaudeBackend(settings_for(), host)
    result = asyncio.run(backend._can_use_tool("AskUserQuestion", asked, None))
    check("a pergunta da IA chega ao mascote com as opções, sem passar pela aprovação",
          host.questions == [asked["questions"]] and host.asked == [], f"{host.questions} {host.asked}")
    check("a resposta do usuário volta para a IA dentro da própria pergunta",
          isinstance(result, PermissionResultAllow)
          and result.updated_input == {**asked, "answers": {"PDF ou planilha?": "Planilha"}}, str(result))
    host.reply = None
    result = asyncio.run(backend._can_use_tool("AskUserQuestion", asked, None))
    check("sem resposta, a IA é avisada e não fica esperando",
          isinstance(result, PermissionResultDeny) and "não respondeu" in result.message, str(result))
    check("a pergunta aparece na lista de ações em português",
          describe("AskUserQuestion", asked) == "Perguntar: PDF ou planilha?"
          and describe("Monitor", {"description": "o servidor subir", "command": "x"})
          == "Acompanhar em segundo plano: o servidor subir"
          and describe("TaskStop", {"task_id": "t1"}) == "Parar uma tarefa em segundo plano"
          and describe("ToolSearch", {"query": "gmail"}) == "Procurar ferramentas: gmail")

    # ---- comando em segundo plano: quando termina, o Claude Code começa uma resposta sozinho
    def init(session: str = "conversa-bg"):
        return SystemMessage(subtype="init", data={"session_id": session})

    def said(text: str):
        return AssistantMessage(content=[TextBlock(text=text)], model="claude")

    def done(**changes):
        fields = dict(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                      session_id="conversa-bg", result="")
        return ResultMessage(**{**fields, **changes})

    def finished_task(summary: str = 'Background command "Instalar as dependências" completed (exit code 0)'):
        return TaskNotificationMessage(subtype="task_notification", data={}, task_id="t1", status="completed",
                                       output_file="", summary=summary, uuid="u", session_id="conversa-bg")

    class LiveClient:
        """Uma só fila de mensagens, como no Claude Code: quem estiver lendo leva a próxima."""

        def __init__(self) -> None:
            self.queue: asyncio.Queue = asyncio.Queue()
            self.replies: list[list] = []
            self.closed = False

        async def query(self, _prompt):
            for message in self.replies.pop(0):
                self.queue.put_nowait(message)

        async def receive_response(self):
            while True:
                message = await self.queue.get()
                yield message
                if isinstance(message, ResultMessage):
                    return

        async def receive_messages(self):
            while True:
                message = await self.queue.get()
                if message is None:
                    return
                yield message

        async def disconnect(self):
            self.closed = True

    async def settle(until, timeout: float = 3.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if until():
                return True
            await asyncio.sleep(0.01)
        return False

    async def scenario() -> None:
        host = RecordingHost()
        backend = ClaudeBackend(settings_for(), host)
        client = backend._client = LiveClient()
        backend._connected = ("", "")
        client.replies = [[init(), said("iniciado"), done()], [init(), said("abacaxi"), done()]]
        check("o turno que deixa um comando em segundo plano termina normalmente",
              await backend.turn("instale em segundo plano", []) == (False, "") and host.of("text") == ["iniciado"])
        check("entre uma mensagem e outra, o mascote fica à escuta do Claude Code", backend._idle is not None)
        check("enquanto nada acontece, a conversa fica livre", host.of("background") == [])

        for message in (finished_task(), init(), said("A instalação terminou sem erros.")):
            client.queue.put_nowait(message)
        check("quando o comando termina, a resposta espontânea começa na conversa",
              await settle(lambda: "A instalação terminou sem erros." in host.of("text"))
              and host.of("background") == [(True, False, "")], str(host.events[-4:]))
        check("o término do comando aparece na lista de ações, em português",
              "Em segundo plano, terminou: Instalar as dependências" in host.of("tool"), str(host.of("tool")))

        # O usuário manda outra mensagem com a resposta espontânea ainda em curso: ela espera.
        waiting = asyncio.ensure_future(backend.turn("diga abacaxi", []))
        await asyncio.sleep(0.15)
        check("uma mensagem enviada durante a resposta espontânea espera ela terminar",
              not waiting.done() and "abacaxi" not in host.of("text"))
        client.queue.put_nowait(done())
        check("a mensagem que esperava é respondida em seguida", await asyncio.wait_for(waiting, 5) == (False, ""))
        check("a resposta espontânea fecha antes da resposta à mensagem nova, sem misturar as duas",
              host.of("background") == [(True, False, ""), (False, False, "")]
              and host.of("text") == ["iniciado", "A instalação terminou sem erros.", "abacaxi"], str(host.of("text")))
        check("depois de responder, o mascote volta a escutar", backend._idle is not None)

        # Um aviso solto, sem resposta da IA, não ocupa a conversa.
        client.queue.put_nowait(SystemMessage(subtype="background_tasks_changed", data={}))
        await asyncio.sleep(0.1)
        check("aviso do Claude Code sem resposta da IA não ocupa a conversa", len(host.of("background")) == 2)

        # A resposta espontânea bate no limite de passos: a conversa fecha e a próxima mensagem retoma.
        for message in (init(), done(subtype="error_max_turns", is_error=True, result="Reached maximum number of turns")):
            client.queue.put_nowait(message)
        check("o limite de passos numa resposta espontânea chega ao mascote como pausa",
              await settle(lambda: host.of("background")[-1] == (False, True, base.STEP_LIMIT)), str(host.of("background")))
        check("e a próxima mensagem retoma a mesma conversa",
              await settle(lambda: backend._client is None) and backend.resume == "conversa-bg" and client.closed
              and backend._idle is None, f"{backend.resume} {client.closed}")

        # Fechar o mascote com a escuta ligada não deixa tarefa para trás.
        client = backend._client = LiveClient()
        backend._connected = ("", "")
        client.replies = [[init(), said("oi"), done()]]
        await backend.turn("oi", [])
        idle = backend._idle
        await backend.close()
        check("fechar a conversa encerra a escuta", idle is not None and idle.done() and backend._idle is None
              and client.closed)

        # O Claude Code cai com o mascote parado: a próxima mensagem reabre e retoma.
        client = backend._client = LiveClient()
        backend._connected = ("", "")
        backend.session_id = ""
        client.replies = [[init("conversa-caiu"), said("oi"), done(session_id="conversa-caiu")]]
        await backend.turn("oi", [])
        client.queue.put_nowait(None)  # a conexão fechou
        check("se o Claude Code fecha com o mascote parado, a próxima mensagem retoma a conversa",
              await settle(lambda: backend._client is None) and backend.resume == "conversa-caiu", str(backend.resume))

    asyncio.run(scenario())

    from piu.providers.claude import _task_note

    check("comando em segundo plano que falha diz o código de saída",
          _task_note(finished_task('Background command "Subir o servidor" failed (exit code 1)').__class__(
              subtype="task_notification", data={}, task_id="t", status="failed", output_file="",
              summary='Background command "Subir o servidor" failed (exit code 1)', uuid="u", session_id="s"))
          == "Em segundo plano, falhou: Subir o servidor (código 1)")


def test_codex_parsing() -> None:
    model = codex.parse_model({"id": "gpt-5.2-codex", "model": "gpt-5.2-codex", "displayName": "GPT-5.2-Codex",
                               "supportedReasoningEfforts": [{"reasoningEffort": "low"}, {"reasoningEffort": "high"}],
                               "defaultReasoningEffort": "high", "isDefault": True})
    check("modelo do Codex com os níveis de raciocínio", model.efforts == ["low", "high"] and model.default_effort == "high"
          and model.is_default)
    check("modelo escondido não entra", codex.parse_model({"id": "x", "hidden": True}) is None)
    check("comando do Codex vira resumo em português",
          codex.summarize({"type": "commandExecution", "command": "dir"}) == "Executar no PowerShell: dir")
    check("edição do Codex lista os arquivos", codex.summarize({"type": "fileChange", "changes": [
        {"path": "C:/a/nota.txt"}, {"path": "C:/a/b.py"}]}) == "Editar arquivos: nota.txt, b.py")
    check("ferramenta MCP do Codex usa o resumo do projeto", codex.summarize({
        "type": "mcpToolCall", "server": "piu", "tool": "screenshot", "arguments": {}}) == "Ver a tela")
    check("ferramenta de outro servidor MCP mostra servidor e nome",
          describe("mcp__github__create_issue", {"title": "x"}) == "github: create issue (title: x)")


def test_skills() -> None:
    folder = Path(TMP) / "skills"
    (folder / "planilha").mkdir(parents=True)
    (folder / "planilha" / "SKILL.md").write_text(
        "---\nname: Planilha Financeira\ndescription: >\n  Monta planilhas\n  com fórmulas.\n---\n\n# Passos\n1. Abra o Excel.\n",
        encoding="utf-8")
    (folder / "sem-cabecalho").mkdir()
    (folder / "sem-cabecalho" / "SKILL.md").write_text("Só instruções.", encoding="utf-8")
    (folder / "vazia").mkdir()
    found = {skill.name: skill for skill in skills.discover(settings_for())}
    check("skill com cabeçalho é lida", "planilha-financeira" in found
          and found["planilha-financeira"].description == "Monta planilhas com fórmulas.", str(list(found)))
    check("skill sem cabeçalho usa o nome da pasta", "sem-cabecalho" in found)
    check("pasta sem SKILL.md é ignorada", "vazia" not in found)
    body = found["planilha-financeira"].body()
    check("as instruções vão sem o cabeçalho e com a pasta", "Abra o Excel" in body and "description:" not in body
          and str(folder / "planilha") in body)


def test_localtools() -> None:
    path = os.path.join(TMP, "notas", "a.txt")
    run = lambda name, **args: asyncio.run(localtools.run(name, args))  # noqa: E731
    check("Write grava criando a pasta", "Gravado" in run("Write", file_path=path, content="um\ndois\ntrês\n"))
    check("Read devolve as linhas numeradas", run("Read", file_path=path, offset=2, limit=1) == "2\tdois\n[… mais 1 linhas]")
    check("Edit troca um trecho único", "Editado" in run("Edit", file_path=path, old_string="dois", new_string="2")
          and "2\t2" in run("Read", file_path=path))
    check("Edit recusa trecho que não existe", "Não achei" in run("Edit", file_path=path, old_string="zzz", new_string="x"))
    check("Glob acha o arquivo", path in run("Glob", pattern="**/*.txt", path=TMP))
    check("Grep acha o texto com arquivo e linha", f"{path}:3:" in run("Grep", pattern="tr.s", path=TMP, glob="*.txt"))
    check("argumento faltando volta como texto", "Falta o argumento" in run("Read"))
    check("PowerShell roda e devolve a saída", run("PowerShell", command="Write-Output (2+3)") == "5")
    check("PowerShell informa o código de saída", "código de saída 3" in run("PowerShell", command="exit 3"))
    check("só leitura roda sem perguntar", localtools.AUTO == {"Read", "Glob", "Grep"})


async def _ollama(server: FakeServer) -> None:
    local.configured_servers = lambda _settings, _task=False: FAKE_MCP  # o servidor MCP de teste no lugar do real
    settings = settings_for(ollama_host=server.url)
    check("Ollama no ar é reconhecido", local.OllamaBackend.status(settings).available)
    off = local.OllamaBackend.status(settings_for(ollama_host="http://127.0.0.1:9"))
    check("Ollama parado fica indisponível e diz o motivo", not off.available and "Ollama" in off.reason, off.reason)

    host = RecordingHost({"mcp__piu__type_text": False, "PowerShell": True})
    backend = local.OllamaBackend(settings, host)
    catalog = await backend.catalog()
    names = [model.id for model in catalog.models]
    check("modelos vêm do servidor, sem o de embeddings", names == ["qwen3:8b", "gemma3:4b", "gpt-oss:20b"], str(names))
    check("inteligência liga/desliga quando o modelo pensa", catalog.model("qwen3:8b").efforts == ["off", "on"])
    check("níveis nomeados vêm do modelo", catalog.model("gpt-oss:20b").efforts == ["low", "medium", "high"]
          and catalog.model("gpt-oss:20b").default_effort == "medium")
    check("modelo sem ferramentas é marcado", catalog.model("gemma3:4b").tools is False
          and "sem ferramentas" in catalog.model("gemma3:4b").description)
    check("skills e compactar aparecem no catálogo", {"planilha-financeira", "compact"} <= {s.name for s in catalog.skills})

    # ---- um turno com ferramentas: uma livre, uma negada, uma aprovada
    backend.model, backend.effort = "qwen3:8b", "on"
    server.plays = [
        [ollama_call("mcp__piu__screenshot", {}),
         ollama_call("mcp__piu__type_text", {"text": "oi"}),
         ollama_call("PowerShell", {"command": "Write-Output 7"}), {"done": True, "prompt_eval_count": 900}],
        ollama_say("<think>devo responder</think>A tela ", "mostra o ", "Bloco de Notas."),
    ]
    error, detail = await backend.turn("o que tem na tela?", [b"\x89PNG-captura"])
    check("turno com ferramentas termina sem erro", not error, detail)
    first = server.requests[0]["body"]
    tools = [tool["function"]["name"] for tool in first["tools"]]
    check("o modelo recebe as ferramentas embutidas, as do MCP, skills e subagente",
          {"PowerShell", "Read", "Edit", "Skill", "Agent", "mcp__piu__screenshot"} <= set(tools), str(tools))
    check("pede o contexto configurado e a inteligência escolhida",
          first["options"]["num_ctx"] == settings.local_context_tokens and first["think"] is True)
    check("o prompt fala das skills", "planilha-financeira" in first["messages"][0]["content"])
    check("a imagem do usuário vai para o modelo que vê imagens", len(first["messages"][1].get("images") or []) == 1)
    check("leitura roda sem perguntar; o resto pede aprovação",
          [tool for tool, _ in host.asked] == ["mcp__piu__type_text", "PowerShell"], str(host.asked))
    check("o pedido leva os argumentos, para o modo automático reconhecer o que é arriscado",
          host.calls == [("mcp__piu__type_text", {"text": "oi"}, False),
                         ("PowerShell", {"command": "Write-Output 7"}, False)], str(host.calls))
    second = server.requests[1]["body"]["messages"]
    results_ = [m["content"] for m in second if m["role"] == "tool"]
    check("resultados voltam ao modelo: tela, negação e saída do comando",
          results_[0] == "Tela 1920x1080" and "não aprovou" in results_[1] and results_[2] == "7", str(results_))
    check("a captura devolvida pela ferramenta segue como imagem",
          second[-1]["role"] == "user" and len(second[-1].get("images") or []) == 1)
    check("as ações aparecem para o usuário em português",
          host.of("tool") == ["Ver a tela", "Digitar: “oi”", "Executar no PowerShell: Write-Output 7"], str(host.of("tool")))
    check("a resposta chega aos pedaços e sem o raciocínio",
          "".join(host.of("delta")) == "A tela mostra o Bloco de Notas." and host.of("text") == ["A tela mostra o Bloco de Notas."],
          str(host.of("delta")))

    # ---- conversa guardada e retomada
    session = host.of("session")[-1]
    saved = json.load(open(os.path.join(settings.log_dir, "local_sessions", f"{session}.json"), encoding="utf-8"))
    check("a conversa é guardada sem as imagens", all("images" not in m for m in saved["messages"]) and len(saved["messages"]) >= 6)
    again = local.OllamaBackend(settings, RecordingHost())
    again.model = "qwen3:8b"
    await again.reset(session)
    server.requests.clear()
    await again.turn("e agora?", [])
    history = server.requests[0]["body"]["messages"]
    check("retomar traz a memória da conversa", any("Bloco de Notas" in m.get("content", "") for m in history)
          and history[-1]["content"] == "e agora?")
    lost = RecordingHost()
    gone = local.OllamaBackend(settings, lost)
    await gone.reset("ollama-inexistente")
    await gone.turn("oi", [])
    check("conversa perdida avisa e segue sem memória", any("retomar" in t for t in lost.of("tool")), str(lost.events))
    await gone.close()
    await again.close()

    # ---- skill chamada pelo usuário e pelo modelo
    host.events.clear()
    server.requests.clear()
    server.plays = [[ollama_call("Skill", {"skill": "planilha-financeira"}), {"done": True}], ollama_say("Pronto.")]
    await backend.turn("/planilha-financeira some a coluna B", [])
    sent = server.requests[0]["body"]["messages"][-1]["content"]
    check("/skill leva as instruções junto com o pedido", "Abra o Excel" in sent and sent.endswith("some a coluna B"))
    loaded = [m["content"] for m in server.requests[1]["body"]["messages"] if m["role"] == "tool"][-1]
    check("a ferramenta Skill entrega as instruções", "Abra o Excel" in loaded)

    # ---- subagente
    host.events.clear()
    server.requests.clear()
    server.plays = [
        [ollama_call("Agent", {"description": "pesquisar", "prompt": "Ache o arquivo de notas"}), {"done": True}],
        [ollama_call("Read", {"file_path": os.path.join(TMP, "notas", "a.txt")}), {"done": True}],
        ollama_say("Relatório: o arquivo tem 3 linhas."),
        ollama_say("O subagente achou 3 linhas."),
    ]
    await backend.turn("delegue a pesquisa", [])
    sub = server.requests[1]["body"]
    check("o subagente tem contexto próprio e não delega de novo",
          len(sub["messages"]) == 2 and sub["messages"][1]["content"] == "Ache o arquivo de notas"
          and "Agent" not in [t["function"]["name"] for t in sub["tools"]])
    report = [m["content"] for m in server.requests[3]["body"]["messages"] if m["role"] == "tool"][-1]
    check("só o relatório volta ao agente principal", report == "Relatório: o arquivo tem 3 linhas.", report)
    check("as ações do subagente aparecem recuadas", any(t.startswith("↳ Ler ") for t in host.of("tool")), str(host.of("tool")))
    check("o texto interno do subagente não vira resposta", host.of("text") == ["O subagente achou 3 linhas."], str(host.of("text")))

    # ---- pergunta com opções
    host.events.clear()
    server.requests.clear()
    host.reply = {"Qual formato?": "Planilha"}
    host.asked.clear()
    server.plays = [
        [ollama_call("AskUserQuestion", {"question": "Qual formato?", "options": ["PDF", "Planilha"]}), {"done": True}],
        ollama_say("Vou gerar a planilha."),
    ]
    await backend.turn("gere o relatório", [])
    names = [t["function"]["name"] for t in server.requests[0]["body"]["tools"]]
    check("o modelo local também pode perguntar com opções", "AskUserQuestion" in names, str(names))
    check("a pergunta do modelo local chega ao mascote no mesmo formato da do Claude",
          host.questions[-1] == [{"question": "Qual formato?", "header": "", "multiSelect": False,
                                  "options": [{"label": "PDF", "description": ""},
                                              {"label": "Planilha", "description": ""}]}], str(host.questions[-1]))
    answer = [m["content"] for m in server.requests[1]["body"]["messages"] if m["role"] == "tool"][-1]
    check("a resposta do usuário volta para o modelo local, sem pedir aprovação",
          "Qual formato?: Planilha" in answer and host.asked == [], f"{answer} {host.asked}")
    host.reply = None
    server.plays = [[ollama_call("AskUserQuestion", {"question": "E agora?", "options": ["A", "B"]}), {"done": True}],
                    ollama_say("Sigo com A.")]
    server.requests.clear()
    await backend.turn("continue", [])
    answer = [m["content"] for m in server.requests[1]["body"]["messages"] if m["role"] == "tool"][-1]
    check("sem resposta, o modelo local é avisado e segue", "não respondeu" in answer, answer)
    check("pergunta sem texto é recusada com a explicação",
          localtools.questions({"options": ["A"]}) == []
          and localtools.questions({"questions": [{"question": "Cor?", "multiSelect": True, "options": [
              {"label": "Azul", "description": "céu"}, {"label": ""}]}]})
          == [{"question": "Cor?", "header": "", "multiSelect": True,
               "options": [{"label": "Azul", "description": "céu"}]}])

    # ---- compactação automática e manual
    small = local.OllamaBackend(settings_for(ollama_host=server.url, local_context_tokens=2048), host)
    small.model = "qwen3:8b"
    host.events.clear()
    server.requests.clear()
    big = os.path.join(TMP, "grande.txt")
    Path(big).write_text("\n".join(f"linha {i} " + "x" * 60 for i in range(400)), encoding="utf-8")
    server.plays = [
        [ollama_call("Read", {"file_path": big, "limit": 100}), {"done": True, "prompt_eval_count": 300}],
        [ollama_call("Read", {"file_path": big, "offset": 100, "limit": 100}), {"done": True, "prompt_eval_count": 1900}],
        lambda body: ollama_say("RESUMO: o usuário pediu para ler grande.txt; 200 linhas lidas."),
        ollama_say("Li o arquivo."),
    ]
    await small.turn("leia o arquivo grande", [])
    asked = server.requests[2]["body"]
    check("contexto cheio dispara o pedido de resumo", asked["messages"][0]["content"] == local.COMPACT_PROMPT
          and "tools" not in asked and "linha 5" in asked["messages"][1]["content"])
    after = server.requests[3]["body"]["messages"]
    check("o começo da conversa vira o resumo", after[1]["content"].startswith("[Resumo da conversa até aqui]\nRESUMO")
          and len(after) < 8, f"{len(after)} mensagens")
    check("o usuário é avisado da compactação", any("compactado" in t for t in host.of("tool")))
    host.events.clear()
    server.plays = [ollama_say("RESUMO manual.")]
    await small.turn("/compact", [])
    check("/compact resume a conversa inteira", len(small.messages) == 3 and "RESUMO manual." in small.messages[1]["content"]
          and host.of("text") == ["Resumi a conversa para liberar contexto."], str(small.messages)[:200])
    await small.close()

    # ---- interromper
    host.events.clear()
    server.slow = True
    server.plays = [ollama_say(*[f"pedaço {i} " for i in range(40)])]
    task = asyncio.create_task(backend.turn("conte devagar", []))
    await asyncio.sleep(0.9)
    await backend.interrupt()
    error, detail = await asyncio.wait_for(task, 5)
    server.slow = False
    check("interromper encerra o turno sem erro e guarda o que já saiu",
          not error and 0 < len(host.of("delta")) < 40, f"{error} {detail} {len(host.of('delta'))}")

    # ---- modelo sem ferramentas e sem visão
    host.events.clear()
    server.requests.clear()
    await backend.reset()
    backend.model = "gemma3:4b"
    await backend.turn("oi", [b"\xff\xd8foto"])
    body = server.requests[0]["body"]
    check("modelo sem ferramentas só conversa", "tools" not in body and "images" not in body["messages"][1]
          and len(host.of("note")) == 2, str(host.of("note")))
    server.plays = [[{"error": "model requires more system memory"}]]
    error, detail = await backend.turn("oi", [])
    check("erro do servidor chega ao usuário", error and "memory" in detail, detail)
    await backend.close()

    # ---- limite de passos: o modelo local também pausa e continua
    host = RecordingHost({"PowerShell": True})
    backend = local.OllamaBackend(settings_for(ollama_host=server.url, chat_max_steps=3), host)
    await backend.catalog()
    backend.model, backend.effort = "qwen3:8b", "off"
    looping = [ollama_call("PowerShell", {"command": "Write-Output 1"}), {"done": True, "prompt_eval_count": 100}]
    server.requests.clear()
    server.plays = [list(looping) for _ in range(6)]
    result = await backend.turn("repita até eu mandar parar", [])
    check("o modelo local para no limite de passos do config.json e avisa que é uma pausa",
          result == (True, base.STEP_LIMIT) and len(server.requests) == 3, f"{result} {len(server.requests)}")
    server.requests.clear()
    server.plays = [ollama_say("Pronto, terminei.")]
    result = await backend.turn("Continue de onde você parou.", [])
    asked = server.requests[0]["body"]["messages"]
    check("o continue segue a mesma conversa, com o que já foi feito",
          result == (False, "") and sum(m["role"] == "tool" for m in asked) == 3
          and host.of("text")[-1] == "Pronto, terminei.", f"{result} {[m['role'] for m in asked]}")
    await backend.close()


def test_ollama() -> None:
    server = FakeServer()
    try:
        asyncio.run(_ollama(server))
    finally:
        server.close()


async def _lmstudio(server: FakeServer) -> None:
    local.configured_servers = lambda _settings, _task=False: FAKE_MCP
    settings = settings_for(lmstudio_host=server.url)
    check("LM Studio com o servidor ligado é reconhecido", local.LMStudioBackend.status(settings).available)
    host = RecordingHost({"mcp__piu__type_text": True})
    backend = local.LMStudioBackend(settings, host)
    catalog = await backend.catalog()
    check("modelos do LM Studio, sem o de embeddings", [m.id for m in catalog.models] == ["qwen/qwen3-8b", "google/gemma-3-4b"])
    check("o modelo carregado é o padrão e define o contexto",
          catalog.default().id == "qwen/qwen3-8b" and backend._context == 8192 and catalog.default().vision)
    server.plays = [
        [{"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call_a", "function": {"name": "mcp__piu__type_text", "arguments": "{\"te"}}]}}]},
         {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "xt\": \"olá\"}"}}]}}]},
         {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
         {"choices": [], "usage": {"prompt_tokens": 120, "total_tokens": 140}}],
        [{"choices": [{"delta": {"content": "Digitei "}}]}, {"choices": [{"delta": {"content": "olá."}}]}],
    ]
    error, detail = await backend.turn("digite olá", [b"\x89PNGx"])
    check("turno pelo LM Studio termina sem erro", not error, detail)
    first, second = server.requests[0]["body"], server.requests[1]["body"]
    check("usa a API compatível com a OpenAI", server.requests[0]["path"] == "/v1/chat/completions" and first["stream"] is True)
    parts = first["messages"][1]["content"]
    check("a imagem vai como image_url", parts[1]["image_url"]["url"].startswith("data:image/png;base64,"))
    call = second["messages"][2]["tool_calls"][0]
    check("a chamada que chegou aos pedaços é remontada", call["id"] == "call_a"
          and json.loads(call["function"]["arguments"]) == {"text": "olá"}, str(call))
    check("o resultado volta ligado à chamada", second["messages"][3] == {"role": "tool", "tool_call_id": "call_a", "content": "digitado: olá"})
    check("a resposta final chega", host.of("text") == ["Digitei olá."])
    server.plays = [[{"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c", "function": {"name": "Read", "arguments": "{ruim"}}]}}]},
                     {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}], None]
    await backend.turn("leia", [])
    bad = [m["content"] for m in server.requests[-1]["body"]["messages"] if m["role"] == "tool"][-1]
    check("argumentos inválidos voltam como erro para o modelo corrigir", "JSON válido" in bad, bad)
    await backend.close()


def test_lmstudio() -> None:
    server = FakeServer()
    try:
        asyncio.run(_lmstudio(server))
    finally:
        server.close()


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_port(port: int, seconds: float = 30.0) -> bool:
    import socket

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        with socket.socket() as sock:
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.2)
    return False


async def _mcp_servers(server: FakeServer, port: int) -> None:
    """Os modelos locais usam os servidores ligados na aba MCPs: os do mascote, os do Claude Code (com HTTP e
    cabeçalho) e os do LM Studio; um servidor que não abre não derruba o chat."""
    python = FAKE_MCP["piu"]["command"]
    extra = str(ROOT / "tests" / "fake_mcp_extra.py")
    folder = os.path.join(TMP, "mcp")
    os.makedirs(folder, exist_ok=True)
    own = os.path.join(folder, "mcp.json")
    with open(own, "w", encoding="utf-8") as fh:
        json.dump({"mcpServers": {"extra": {"command": python, "args": [extra],
                                            "env": {"CHAVE_TESTE": "valor-secreto-42"}}}}, fh)
    code = os.path.join(folder, "claude.json")
    with open(code, "w", encoding="utf-8") as fh:
        json.dump({"projects": {"C:/trabalho/obra": {"mcpServers": {
            "remoto": {"type": "http", "url": f"http://127.0.0.1:{port}/mcp", "headers": {"X-Chave": "segredo-123"}},
            "quebrado": {"type": "stdio", "command": "programa-que-nao-existe-xyz", "args": [],
                         "env": {"TOKEN": "nao-pode-aparecer-777"}},
        }}}}, fh)
    studio = os.path.join(folder, "lmstudio.json")
    with open(studio, "w", encoding="utf-8") as fh:
        json.dump({"mcpServers": {"extra": {"command": "npx", "args": ["outro"]}}}, fh)
    real_files, real_gesture, real_configured = mcpservers.external_files, mcpclient.gesture_server, local.configured_servers
    mcpservers.external_files = lambda: [(mcpservers.CLAUDE_CODE, "Claude Code", code),
                                         (mcpservers.LMSTUDIO, "LM Studio", studio)]
    mcpclient.gesture_server = lambda _task=False: dict(FAKE_MCP["piu"])  # o servidor de teste no lugar do real
    local.configured_servers = mcpclient.configured_servers  # os outros testes trocam pela lista fixa
    try:
        settings = settings_for(ollama_host=server.url, mcp_config=own, mcp_enabled={})
        found = {s.name: s for s in mcpservers.discover(settings)}
        check("acha os servidores do mascote, do Claude Code e do LM Studio",
              set(found) == {"extra", "remoto", "quebrado", "extra-lmstudio"}, str(sorted(found)))
        check("cada um diz de onde veio", found["remoto"].source == "Claude Code · projeto obra"
              and found["extra-lmstudio"].source == "LM Studio", found["remoto"].source)
        check("só os do mascote vêm ligados", set(mcpclient.configured_servers(settings)) == {"piu", "extra"})
        mcpservers.set_enabled(settings, "remoto", True)
        mcpservers.set_enabled(settings, "quebrado", True)
        check("ligar grava no config.json", load_settings().mcp_enabled == {"remoto": "on", "quebrado": "on"},
              str(load_settings().mcp_enabled))

        pool = mcpclient.McpPool(mcpclient.configured_servers(settings))
        await pool.start()
        keys = {tool.key for tool in pool.tools}
        check("as ferramentas dos servidores ligados entram (stdio e HTTP)",
              {"mcp__extra__soma", "mcp__remoto__soma", "mcp__piu__screenshot"} <= keys, str(sorted(keys)))
        check("servidor que não abre fica com o motivo, sem derrubar os outros",
              set(pool.errors) == {"quebrado"} and "não encontrado" in pool.errors["quebrado"], str(pool.errors))
        check("o estado de cada um fica para a aba", mcpservers.status("extra") == ("ok", "", 2)
              and mcpservers.status("quebrado")[0] == "error", str(mcpservers.status("extra")))
        check("a lista mostra conectado e erro",
              mcpservers.status_text(settings, found["extra"], True) == "Conectado · 2 ferramentas"
              and mcpservers.status_text(settings, found["quebrado"], True).startswith("Erro: "))
        text, _ = await pool.call("extra", "ambiente", {})
        check("as variáveis de env chegam ao servidor", text == "chave recebida", text)
        text, _ = await pool.call("remoto", "soma", {"a": 2, "b": 3})
        check("servidor HTTP recebe os cabeçalhos e responde", text == "soma: 5", text)
        check("o segredo do env não aparece no erro", "nao-pode-aparecer-777" not in str(pool.errors))
        await pool.close()
        check("fechar limpa o estado", mcpservers.status("extra") is None)

        # ---- o Ollama usa o que está ligado; desligar reabre sem o servidor
        host = RecordingHost({"mcp__remoto__soma": True})
        backend = local.OllamaBackend(settings, host)
        await backend.catalog()
        backend.model = "qwen3:8b"
        server.requests.clear()
        server.plays = [[ollama_call("mcp__remoto__soma", {"a": 20, "b": 22}), {"done": True, "prompt_eval_count": 10}],
                        ollama_say("Deu 42.")]
        error, detail = await backend.turn("quanto é 20 + 22?", [])
        check("turno do Ollama com ferramenta de MCP do Claude Code termina sem erro", not error, detail)
        names = [tool["function"]["name"] for tool in server.requests[0]["body"]["tools"]]
        check("o modelo local recebe as ferramentas dos servidores ligados",
              {"mcp__extra__soma", "mcp__remoto__soma"} <= set(names), str(names))
        back = [m["content"] for m in server.requests[1]["body"]["messages"] if m["role"] == "tool"]
        check("o resultado do servidor MCP volta ao modelo", back == ["soma: 42"], str(back))
        check("o servidor que não abriu vira aviso na conversa",
              any("quebrado" in note and "nao-pode-aparecer-777" not in note for note in host.of("note")), str(host.of("note")))
        first_pool = backend._pool
        mcpservers.set_enabled(settings, "remoto", False)
        mcpservers.set_enabled(settings, "quebrado", False)
        server.plays = [ollama_say("ok")]
        await backend.turn("oi", [])
        names = [tool["function"]["name"] for tool in server.requests[-1]["body"]["tools"]]
        check("desligar reabre a conexão sem o servidor", backend._pool is not first_pool
              and "mcp__remoto__soma" not in names and "mcp__extra__soma" in names and not backend._pool.errors, str(names))
        await backend.close()
    finally:
        mcpservers.external_files, mcpclient.gesture_server = real_files, real_gesture
        local.configured_servers = real_configured


def test_mcp_servers() -> None:
    import subprocess

    port = _free_port()
    python = FAKE_MCP["piu"]["command"]
    http = subprocess.Popen([python, str(ROOT / "tests" / "fake_mcp_extra.py"), "http", str(port)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    server = FakeServer()
    try:
        check("servidor MCP HTTP de teste no ar", _wait_port(port))
        asyncio.run(_mcp_servers(server, port))
    finally:
        server.close()
        http.kill()


async def _codex() -> None:
    log = os.path.join(TMP, "codex.jsonl")
    os.environ["FAKE_CODEX_LOG"] = log
    wrapper = os.path.join(TMP, "codex.cmd")
    with open(wrapper, "w", encoding="utf-8") as fh:
        fh.write(f'@"{sys.executable}" "{ROOT / "tests" / "fake_codex.py"}" %*\r\n')
    settings = settings_for(codex_path=wrapper)
    check("Codex instalado é reconhecido", codex.CodexBackend.status(settings).available)
    missing = codex.CodexBackend.status(settings_for(codex_path=os.path.join(TMP, "nao-existe.exe")))
    check("sem o Codex, o provedor fica indisponível e diz o que instalar", not missing.available and "npm" in missing.reason)

    host = RecordingHost({"PowerShell": True})
    backend = codex.CodexBackend(settings, host)
    catalog = await backend.catalog()
    check("modelos vêm do Codex, sem os escondidos", [m.id for m in catalog.models] == ["gpt-5.2-codex", "gpt-5.2"])
    check("níveis de raciocínio por modelo", catalog.default().efforts == ["low", "medium", "high"]
          and catalog.model("gpt-5.2").efforts == ["minimal", "high"])
    check("skills ligadas do Codex e o plano", [s.name for s in catalog.skills] == ["compact", "planilha"] and catalog.account == "plus")

    backend.model, backend.effort = "gpt-5.2", "high"
    error, detail = await asyncio.wait_for(backend.turn("/planilha some a coluna B", [b"\x89PNGimagem"]), 20)
    check("turno pelo Codex termina sem erro", not error, detail)
    sent = [json.loads(line) for line in open(log, encoding="utf-8")]
    start = next(entry["params"] for entry in sent if entry["method"] == "thread/start")
    check("a conversa abre pedindo aprovação e com o servidor MCP do projeto",
          start["approvalPolicy"] == "untrusted" and "piu" in start["config"]["mcp_servers"]
          and "Codex" in start["developerInstructions"] and "sandbox" not in start)
    turn = next(entry["params"] for entry in sent if entry["method"] == "turn/start")
    kinds = [item["type"] for item in turn["input"]]
    check("o turno leva imagem, skill, modelo e raciocínio",
          kinds == ["localImage", "skill", "text"] and turn["input"][2]["text"] == "$planilha some a coluna B"
          and turn["model"] == "gpt-5.2" and turn["effort"] == "high" and os.path.isfile(turn["input"][0]["path"]), str(turn)[:300])
    check("o pedido de aprovação do Codex chega ao usuário",
          host.asked == [("PowerShell", "Executar no PowerShell: Remove-Item teste.txt")], str(host.asked))
    check("o comando do Codex vai inteiro no pedido, para o modo automático reconhecer o que é arriscado",
          host.calls == [("PowerShell", {"command": "Remove-Item teste.txt"}, False)], str(host.calls))
    for tool, unsure in (("mouse_click", False), ("process_kill", True)):
        backend._items["mcp_9"] = {"type": "mcpToolCall", "id": "mcp_9", "server": "piu", "tool": tool,
                                   "arguments": {}}
        await backend._decide("mcpServer/elicitation/request", {"serverName": "piu", "message": "usar"})
        check(f"ferramenta do Codex pelo servidor do projeto ({tool}): "
              + ("o usuário confirma" if unsure else "segue no modo automático"),
              host.calls[-1] == ("mcp__piu", None, unsure), str(host.calls[-1]))
    await backend._decide("mcpServer/elicitation/request", {"serverName": "desconhecido", "message": "usar"})
    check("pedido do Codex sem ferramenta identificada é sempre do usuário",
          host.calls[-1] == ("mcp__desconhecido", None, True), str(host.calls[-1]))
    answer = next(entry["params"] for entry in sent if entry["method"] == "approval/response")
    check("a resposta volta no formato do Codex", answer == {"decision": "accept"}, str(answer))
    check("ações e resposta aparecem na conversa",
          host.of("tool") == ["Ver a tela", "Executar no PowerShell: Remove-Item teste.txt"]
          and "".join(host.of("delta")) == "Olá mundo" and host.of("text") == ["Olá mundo (accept)"], str(host.events))
    check("o id da conversa é guardado para retomar", host.of("session") == ["thr_1"] and backend.session_id == "thr_1")

    host.answers["PowerShell"] = False
    host.events.clear()
    await asyncio.wait_for(backend.turn("de novo", []), 20)
    check("negar vira decline", host.of("text") == ["Olá mundo (decline)"], str(host.of("text")))

    error, detail = await asyncio.wait_for(backend.turn("falhe agora", []), 20)
    check("falha do Codex chega com o motivo", error and "limite de uso" in detail, detail)

    task = asyncio.create_task(backend.turn("espere", []))
    await asyncio.sleep(0.5)
    await backend.interrupt()
    error, detail = await asyncio.wait_for(task, 10)
    check("interromper encerra o turno sem erro", not error, detail)

    host.events.clear()
    error, detail = await asyncio.wait_for(backend.turn("/compact", []), 20)
    check("/compact pede a compactação ao Codex", not error and any("compactado" in t for t in host.of("tool")), str(host.events))

    await backend.reset("thr_antiga")
    await backend.connect()
    check("retomar usa a conversa guardada", backend.session_id == "thr_antiga")
    host.events.clear()
    await backend.reset("thr_perdida")
    await backend.connect()
    check("conversa perdida avisa e abre uma nova", backend.session_id == "thr_1" and any("retomar" in t for t in host.of("tool")),
          f"{backend.session_id} {host.events}")
    await backend.close()
    check("fechar encerra o processo do Codex", backend._proc is None)


def test_codex() -> None:
    asyncio.run(_codex())


def test_chat_session() -> None:
    from PySide6.QtCore import QCoreApplication

    from piu.chat import ChatSession

    app = QCoreApplication.instance() or QCoreApplication([])
    server = FakeServer()
    local.configured_servers = lambda _settings, _task=False: FAKE_MCP
    with open(os.environ["PIU_CONFIG"], "w", encoding="utf-8") as fh:
        json.dump({"log_dir": os.path.join(TMP, "logs"), "chat_provider": "ollama", "ollama_host": server.url,
                   "lmstudio_host": "http://127.0.0.1:9", "codex_path": os.path.join(TMP, "nao-existe.exe"),
                   "chat_models": {"ollama": "modelo-que-sumiu"}, "chat_efforts": {"ollama": "high"},
                   "skill_dirs": os.path.join(TMP, "skills")}, fh)
    settings = load_settings()
    check("a escolha guardada é lida do config.json", settings.chat_provider == "ollama"
          and settings.chat_models == {"ollama": "modelo-que-sumiu"})
    chat = ChatSession(settings)
    seen: dict[str, list] = {"notice": [], "text": [], "done": [], "ask": [], "catalog": []}
    chat.notice.connect(seen["notice"].append)
    chat.assistant_text.connect(seen["text"].append)
    chat.turn_finished.connect(lambda error, detail: seen["done"].append((error, detail)))
    chat.catalog_changed.connect(lambda: seen["catalog"].append(1))
    chat.permission_requested.connect(lambda request_id, tool, summary: (
        seen["ask"].append((tool, summary)), chat.resolve(request_id, "Remove-Item" not in summary, always=True)))

    def pump(until, timeout: float = 30.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            app.processEvents()
            if until():
                return True
            time.sleep(0.01)
        return False

    try:
        chat.warm_up()
        check("o catálogo do provedor em uso é carregado", pump(lambda: bool(chat.catalog().models)))
        states = {status.id: status.available for status in chat.provider_list()}
        check("só os provedores que a máquina tem ficam disponíveis",
              states["ollama"] and not states["lmstudio"] and not states["codex"], str(states))
        check("modelo que não existe mais volta para o padrão, com aviso",
              pump(lambda: bool(seen["notice"])) and chat.model == "" and chat.effort == ""
              and "modelo-que-sumiu" in seen["notice"][0], str(seen["notice"]))
        check("o modelo atual é o padrão do provedor", chat.current_model().id == "qwen3:8b" and chat.label == "Ollama")
        chat.set_model("gpt-oss:20b")
        chat.set_effort("high")
        saved = json.load(open(os.environ["PIU_CONFIG"], encoding="utf-8"))
        check("a escolha de modelo e inteligência é gravada",
              saved["chat_models"]["ollama"] == "gpt-oss:20b" and saved["chat_efforts"]["ollama"] == "high", str(saved))
        check("os níveis oferecidos são os do modelo escolhido", chat.efforts() == ["low", "medium", "high"])
        chat.set_model("qwen3:8b")
        check("nível que o novo modelo não aceita é descartado", chat.effort == "")

        chat.set_model("gpt-oss:20b")
        chat.set_effort("low")
        server.requests.clear()
        server.plays = [[ollama_call("mcp__piu__type_text", {"text": "a"}),
                         ollama_call("mcp__piu__type_text", {"text": "b"}), {"done": True}], ollama_say("Feito.")]
        chat.send("digite a e b")
        check("o turno termina e a resposta chega à interface", pump(lambda: bool(seen["done"])) and seen["text"] == ["Feito."],
              f"{seen['done']} {seen['text']}")
        check("o modelo e a inteligência escolhidos vão no pedido",
              server.requests[0]["body"]["model"] == "gpt-oss:20b" and server.requests[0]["body"]["think"] == "low")
        check("“Sempre” vale para a mesma ferramenta até o fim da conversa",
              seen["ask"] == [("type_text", "Digitar: “a”")], str(seen["ask"]))

        # ---- modo automático: só o que é difícil de desfazer chega ao usuário
        chat.reset()  # conversa nova: o "Sempre" de antes não vale mais
        check("o modo automático começa desligado", chat.auto is False and chat._backend.auto is False)
        chat.set_auto(True)
        saved = json.load(open(os.environ["PIU_CONFIG"], encoding="utf-8"))
        check("ligar o modo automático grava a escolha e avisa a interface",
              chat.auto and saved["chat_auto"] is True and pump(lambda: chat._backend.auto), str(saved.get("chat_auto")))
        for key in ("ask", "done", "text"):
            seen[key].clear()
        server.requests.clear()
        server.plays = [[ollama_call("mcp__piu__type_text", {"text": "c"}),
                         ollama_call("PowerShell", {"command": "Remove-Item piu-nao-existe.tmp"}), {"done": True}],
                        ollama_say("Digitei; apagar ficou com você.")]
        chat.send("digite c e apague o temporário", context="Tela: você está no monitor 1, o único.")
        check("o turno no modo automático termina", pump(lambda: bool(seen["done"])), str(seen["done"]))
        check("no modo automático, digitar não pergunta e apagar ainda pede a confirmação",
              seen["ask"] == [("PowerShell", "Executar no PowerShell: Remove-Item piu-nao-existe.tmp")], str(seen["ask"]))
        said = [m["content"] for m in server.requests[0]["body"]["messages"] if m["role"] == "user"][-1]
        check("o contexto do mascote vai junto com a mensagem, depois do texto",
              said.startswith("digite c e apague o temporário") and said.rstrip().endswith("</contexto-do-mascote>")
              and "monitor 1, o único" in said, said[-160:])
        check("o prompt do modelo local explica o modo integrado ao sistema",
              "integrado ao sistema operacional" in server.requests[0]["body"]["messages"][0]["content"])
        chat.set_auto(False)
        check("desligar volta a perguntar antes", pump(lambda: not chat._backend.auto) and not chat.auto)
        chat.set_auto(True)
        chat.set_provider("lmstudio")
        check("trocar de IA mantém o modo automático", chat._backend.auto is True and chat.provider == "lmstudio")
        chat.reset(None, provider="ollama")
        chat.set_auto(False)
        pump(lambda: not chat._backend.auto)

        # ---- pergunta com opções: o sinal leva as perguntas e a resposta volta para a IA
        asked: list = []
        closed: list = []
        chat.question_requested.connect(lambda request_id, questions: asked.append((request_id, questions)))
        chat.question_closed.connect(closed.append)
        for key in ("done", "text"):
            seen[key].clear()
        server.requests.clear()
        server.plays = [[ollama_call("AskUserQuestion", {"question": "PDF ou planilha?", "options": ["PDF", "Planilha"]}),
                         {"done": True}], ollama_say("Planilha, então.")]
        chat.send("gere o relatório")
        check("a pergunta da IA chega à interface com as opções",
              pump(lambda: bool(asked)) and asked[0][1][0]["question"] == "PDF ou planilha?"
              and [o["label"] for o in asked[0][1][0]["options"]] == ["PDF", "Planilha"], str(asked))
        check("a IA espera a resposta com o turno aberto", chat.busy and not seen["done"])
        chat.answer(asked[0][0], {"PDF ou planilha?": "Planilha"})
        check("respondida a pergunta, o turno segue até o fim",
              pump(lambda: bool(seen["done"])) and seen["text"] == ["Planilha, então."] and closed == [asked[0][0]],
              f"{seen['done']} {seen['text']} {closed}")
        answer = [m["content"] for m in server.requests[1]["body"]["messages"] if m["role"] == "tool"][-1]
        check("a escolha do usuário é o que a IA recebe", "PDF ou planilha?: Planilha" in answer, answer)

        asked.clear()
        seen["done"].clear()
        server.plays = [[ollama_call("AskUserQuestion", {"question": "Continuo?", "options": ["Sim", "Não"]}),
                         {"done": True}], ollama_say("Parei.")]
        chat.send("siga")
        pump(lambda: bool(asked))
        chat.interrupt()
        check("parar a IA fecha a pergunta que ficou aberta",
              pump(lambda: bool(seen["done"])) and closed[-1] == asked[0][0] and not chat._asking, str(closed))
        pump(lambda: not chat.busy)

        # ---- resposta espontânea: a IA volta a falar quando um comando em segundo plano termina
        busy: list = []
        chat.busy_changed.connect(busy.append)
        seen["done"].clear()
        chat.background(True)
        check("a resposta espontânea ocupa a conversa, como um turno", chat.busy and busy == [True])
        chat.background(False, False, "")
        check("e libera a conversa ao terminar, avisando a interface",
              not chat.busy and busy == [True, False] and seen["done"] == [(False, "")], f"{busy} {seen['done']}")
        chat.background(False, False, "")
        check("um fim sem começo não avisa duas vezes", seen["done"] == [(False, "")])

        check("não troca para um provedor igual ao atual", chat.set_provider("ollama") is False)
        check("troca de provedor muda o chat e grava", chat.set_provider("lmstudio") is True and chat.provider == "lmstudio"
              and json.load(open(os.environ["PIU_CONFIG"], encoding="utf-8"))["chat_provider"] == "lmstudio")
        chat.reset("ollama-x", provider="ollama")
        check("abrir uma conversa antiga volta para quem a criou", chat.provider == "ollama")

        # ---- modelo que a lista mostra, mas a conta não pode usar (o Fable para quem não tem o plano)
        from piu.chat import ChatSession as Session, model_unavailable
        refused = ("There's an issue with the selected model (gpt-oss:20b). It may not exist or you may not have "
                   "access to it. (model_not_found)")
        check("o erro de modelo sem acesso é reconhecido; outros erros não",
              model_unavailable(refused) and not model_unavailable("API Error: 529 overloaded")
              and not model_unavailable(""))
        pump(lambda: bool(chat.catalog().models))
        chat.set_model("gpt-oss:20b")
        seen["notice"].clear()
        chat._model_refused(refused)
        saved = json.load(open(os.environ["PIU_CONFIG"], encoding="utf-8"))
        hidden = saved.get("chat_unavailable_models", {})
        check("a conta recusar o modelo volta ao padrão, tira ele da lista e avisa",
              chat.model == "" and chat.catalog().model("gpt-oss:20b") is None
              and chat.catalog().model("qwen3:8b") is not None and seen["notice"]
              and "não tem acesso" in seen["notice"][-1] and f"{chat._account_key('ollama')}|gpt-oss:20b" in hidden,
              f"{chat.model} {seen['notice']} {hidden}")
        again = Session(load_settings())
        catalog = parse_catalog({"models": [{"value": "default", "displayName": "Default"},
                                            {"value": "gpt-oss:20b", "displayName": "GPT"}],
                                 "account": {"subscriptionType": chat.catalog().account}})
        check("na próxima abertura, o modelo recusado continua fora da lista",
              [m.id for m in again._without_unavailable("ollama", catalog).models] == ["default"])
        old = {f"{chat._account_key('ollama')}|gpt-oss:20b": "2000-01-01"}
        again._unavailable = old
        check("depois de 7 dias ele volta: o plano da conta pode ter mudado",
              [m.id for m in again._without_unavailable("ollama", catalog).models] == ["default", "gpt-oss:20b"])
        check("outro plano da mesma IA tem a sua própria lista",
              again._account_key("claude", parse_catalog({"account": {"subscriptionType": "Claude Pro"}}))
              == "claude:Claude Pro")
        again.close()
    finally:
        chat.close()
        server.close()


def test_registry() -> None:
    check("os quatro provedores existem, na ordem do menu", providers.ORDER == ("claude", "codex", "ollama", "lmstudio"))
    classes = [providers.backend_class(name) for name in providers.ORDER]
    check("cada provedor tem id e nome próprios", [c.id for c in classes] == list(providers.ORDER)
          and [c.label for c in classes] == ["Claude", "Codex", "Ollama", "LM Studio"])
    check("provedor desconhecido cai no Claude", providers.create("outro", settings_for(), Host()).id == "claude")


def test_claude_quick_profile() -> None:
    from types import SimpleNamespace

    from claude_agent_sdk import AssistantMessage, ResultMessage, SystemMessage, TextBlock

    from piu.chat import ChatSession

    class QuickClient:
        """O Claude Code de mentira: anota os pedidos de troca de modelo e de inteligência."""

        def __init__(self, fail=()) -> None:
            self.calls: list[tuple] = []
            self.fail = set(fail)
            self.reason = "modelo recusado"
            self.effort = "high"
            self.model = "claude-fable-5-2"
            self.asked: list[tuple] = []  # (modelo, inteligência) em vigor a cada mensagem
            self.idle: asyncio.Queue = asyncio.Queue()
            self._query = self

        async def _send_control_request(self, request: dict):
            kind = request["subtype"]
            level = (request.get("settings") or {}).get("effortLevel")
            self.calls.append((kind, level))
            if kind in self.fail:
                raise RuntimeError("pedido desconhecido")
            if kind == "get_settings":
                return {"applied": {"effort": self.effort, "model": self.model}}
            self.effort = level
            return {}

        async def set_model(self, model) -> None:
            self.calls.append(("set_model", model))
            if model in self.fail:
                raise RuntimeError(self.reason)
            self.model = model

        async def query(self, _prompt) -> None:
            self.asked.append((self.model, self.effort))

        async def receive_response(self):
            yield SystemMessage(subtype="init", data={"session_id": "conversa-rapida"})
            yield AssistantMessage(content=[TextBlock(text="ok")], model="claude")
            yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                                session_id="conversa-rapida", result="")

        async def receive_messages(self):
            while True:
                message = await self.idle.get()
                if message is None:
                    return
                yield message

        async def disconnect(self) -> None:
            self.idle.put_nowait(None)

    quick = ("haiku", "medium")

    def backend_with(client) -> ClaudeBackend:
        backend = ClaudeBackend(settings_for(), RecordingHost())
        backend.model = "claude-fable-5-2"
        backend._client = client
        backend._connected = ("claude-fable-5-2", "")
        return backend

    async def said(backend, client, profile) -> list[tuple]:
        client.calls.clear()
        backend.quick = profile
        await backend.turn("oi", [])
        return list(client.calls)

    async def scenario() -> None:
        client = QuickClient()
        backend = backend_with(client)
        calls = await said(backend, client, quick)
        check("fala curta do modo conversa: a conexão aberta passa para o Haiku na inteligência média",
              calls == [("get_settings", None), ("apply_flag_settings", "medium"), ("set_model", "haiku")]
              and client.asked[-1] == ("haiku", "medium"), f"{calls} {client.asked}")
        calls = await said(backend, client, quick)
        check("a fala curta seguinte não troca nada de novo", calls == [] and client.asked[-1] == ("haiku", "medium"),
              str(calls))
        calls = await said(backend, client, None)
        check("a tarefa de verdade volta para o modelo e a inteligência que o usuário escolheu",
              calls == [("set_model", "claude-fable-5-2"), ("apply_flag_settings", "high")]
              and client.asked[-1] == ("claude-fable-5-2", "high"), f"{calls} {client.asked}")
        calls = await said(backend, client, None)
        check("sem modo conversa, nenhuma troca é pedida", calls == [], str(calls))
        check("a conversa é a mesma do começo ao fim: a conexão nunca foi reaberta",
              backend._client is client and backend.session_id == "conversa-rapida")

        client.effort = "medium"  # o usuário já usa a inteligência média: só o modelo muda
        calls = await said(backend, client, quick)
        back = await said(backend, client, None)
        check("se a inteligência já é a do modo conversa, só o modelo é trocado",
              calls == [("get_settings", None), ("set_model", "haiku")]
              and back == [("set_model", "claude-fable-5-2")], f"{calls} {back}")
        await backend.close()
        check("fechar a conexão esquece a troca", backend._quick_live is None and not backend._effort_moved)

        # ---- modelo "padrão": só o Claude Code sabe qual é, e é para ele que a conexão volta
        client = QuickClient()
        client.model = "modelo-das-configuracoes"
        backend = backend_with(client)
        backend.model = ""
        backend._connected = ("", "")
        await said(backend, client, quick)
        calls = await said(backend, client, None)
        check("com o modelo padrão, a volta é para o modelo que estava em vigor, não para o padrão da conta",
              calls[0] == ("set_model", "modelo-das-configuracoes")
              and client.asked[-1] == ("modelo-das-configuracoes", "high"), f"{calls} {client.asked}")
        await said(backend, client, quick)
        await backend.apply("default", "")  # o usuário escolhe "padrão" no meio do modo conversa
        calls = await said(backend, client, None)
        check("se o usuário troca de modelo no meio, vale a escolha nova", calls[0] == ("set_model", None), str(calls))
        await backend.close()

        # ---- o usuário troca de modelo logo depois de uma fala rápida
        client = QuickClient()
        backend = backend_with(client)
        await said(backend, client, quick)
        await backend.apply("claude-sonnet-5-5", "")
        calls = await said(backend, client, quick)
        check("depois de trocar de modelo no menu, a fala curta seguinte volta para o modelo rápido",
              client.asked[-1] == ("haiku", "medium"), f"{calls} {client.asked}")
        await said(backend, client, None)
        check("e a tarefa seguinte vai para o modelo novo, com a inteligência do usuário",
              client.asked[-1] == ("claude-sonnet-5-5", "high"), str(client.asked))
        await said(backend, client, quick)
        await backend.apply("claude-opus-5-5", "")
        await said(backend, client, None)
        check("a inteligência do usuário volta mesmo se a tarefa vem logo depois da troca",
              client.asked[-1] == ("claude-opus-5-5", "high"), str(client.asked))
        await backend.close()

        # ---- um Claude Code que não aceita a troca de inteligência: a mensagem segue no modelo escolhido
        client = QuickClient(fail={"apply_flag_settings"})
        backend = backend_with(client)
        calls = await said(backend, client, quick)
        check("se o Claude Code recusa a troca, a fala vai para o modelo escolhido, sem reabrir a conexão",
              client.asked[-1] == ("claude-fable-5-2", "high") and backend._client is client
              and ("set_model", "haiku") not in calls, f"{calls} {client.asked}")
        calls = await said(backend, client, quick)
        check("e o mascote não tenta de novo nesta sessão", calls == [] and backend._quick_off, str(calls))
        await backend.close()

        client = QuickClient(fail={"haiku"})
        client.reason = "API error: 429 This request would exceed your account's rate limit."
        backend = backend_with(client)
        await said(backend, client, quick)
        held = client.asked[-1]
        client.fail.clear()
        await said(backend, client, quick)
        check("recusa passageira por limite de uso não desliga o modelo rápido para o resto da sessão",
              held == ("claude-fable-5-2", "high") and client.asked[-1] == ("haiku", "medium"), str(client.asked))
        await backend.close()

        client = QuickClient(fail={"haiku"})
        backend = backend_with(client)
        calls = await said(backend, client, quick)
        check("se o modelo rápido é recusado, a inteligência volta ao que era",
              client.asked[-1] == ("claude-fable-5-2", "high")
              and calls[-2:] == [("set_model", "claude-fable-5-2"), ("apply_flag_settings", "high")], str(calls))
        await backend.close()

        # ---- não deu nem para voltar: a conexão é reaberta, retomando a conversa
        client = QuickClient()
        backend = backend_with(client)
        await said(backend, client, quick)
        client.fail = {"claude-fable-5-2"}
        fresh = QuickClient()
        reopened: list = []

        async def connect() -> None:
            if backend._client is None:
                reopened.append(backend.resume)
                backend._client = fresh

        backend.connect = connect
        backend.quick = None
        await backend.turn("abre o relatório", [])
        check("se a volta ao modelo escolhido falha, a conexão reabre retomando a mesma conversa",
              reopened == ["conversa-rapida"] and fresh.asked == [("claude-fable-5-2", "high")]
              and backend._quick_live is None, f"{reopened} {fresh.asked}")
        await backend.close()

    asyncio.run(scenario())

    # ---- o chat decide se há modelo rápido para usar
    haiku = base.ModelInfo("haiku", "Haiku 5.5", "", ["low", "medium", "high"])
    fable = base.ModelInfo("claude-fable-5-2", "Fable 5.2", "", ["low", "medium", "high", "xhigh"], is_default=True)

    def session(provider="claude", chosen=fable, models=(fable, haiku), **changes):
        catalog = base.Catalog(list(models), [], "")
        return SimpleNamespace(settings=settings_for(**changes), provider=provider, catalog=lambda: catalog,
                               current_model=lambda: chosen)

    check("o modelo rápido do modo conversa é o Haiku na inteligência média",
          ChatSession.quick_profile(session()) == ("haiku", "medium"))
    check("sem o modelo no catálogo da conta, ou com o ajuste vazio, vale o modelo escolhido",
          ChatSession.quick_profile(session(models=(fable,))) is None
          and ChatSession.quick_profile(session(talk_model="")) is None)
    check("quem já escolheu o Haiku fica com a própria escolha", ChatSession.quick_profile(session(chosen=haiku)) is None)
    check("só o Claude troca de modelo no meio da conversa", ChatSession.quick_profile(session(provider="ollama")) is None)
    check("uma inteligência que o modelo não aceita fica de fora",
          ChatSession.quick_profile(session(talk_effort="xhigh")) == ("haiku", ""))

    seen: list = []

    class Backend:
        quick = "antes"

        async def turn(self, text, images):
            seen.append((text, self.quick))
            return False, ""

    quiet = SimpleNamespace(emit=lambda *_args: None)
    stub = SimpleNamespace(_busy=False, _stopped=False, busy_changed=quiet, turn_finished=quiet, _backend=Backend(),
                           _settle=lambda: None, _spontaneous=False)
    asyncio.run(ChatSession._turn(stub, "oi", [], ("haiku", "medium")))
    asyncio.run(ChatSession._turn(stub, "abre o chrome", []))
    check("cada mensagem diz ao provedor se vai para o modelo rápido",
          seen == [("oi", ("haiku", "medium")), ("abre o chrome", None)], str(seen))

    # ---- uma resposta interrompida chega do Claude Code como erro, mas parar não é falha
    ends: list = []

    class Broken:
        quick = None

        async def turn(self, _text, _images):
            if stopping:
                await ChatSession._interrupt(stub)
            return True, "[ede_diagnostic] result_type=user"

        async def interrupt(self) -> None:
            pass

    stub._backend = Broken()
    stub.turn_finished = SimpleNamespace(emit=lambda *args: ends.append(args))
    for stopping in (True, False):
        asyncio.run(ChatSession._turn(stub, "conte até mil", []))
    check("resposta interrompida pelo usuário não vira “O chat falhou”; uma falha de verdade, sim",
          ends == [(False, ""), (True, "[ede_diagnostic] result_type=user")], str(ends))


def main() -> None:
    hidden_desktop.protect()
    for test in (test_launch, test_registry, test_claude_catalog, test_claude_questions_and_background,
                 test_claude_quick_profile,
                 test_codex_parsing, test_skills, test_localtools,
                 test_ollama, test_lmstudio, test_mcp_servers, test_codex, test_chat_session):
        print(f"\n== {test.__name__[5:]}", flush=True)
        try:
            test()
        except Exception as exc:  # um grupo que quebra não esconde os outros
            import traceback

            traceback.print_exc()
            check(f"{test.__name__} terminou sem exceção", False, f"{type(exc).__name__}: {exc}")
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} verificações passaram")
    sys.stdout.flush()
    os._exit(1 if failed else 0)  # threads dos servidores de teste não seguram a saída


if __name__ == "__main__":
    main()
