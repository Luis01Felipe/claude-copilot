"""Testes de unidade das partes puras: conversas guardadas, tema, fim de fala, configuração e canal.

Não abre janela, não usa câmera, microfone, mouse nem o Claude. Roda em qualquer Windows.

    .venv\\Scripts\\python.exe tests\\test_units.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

TMP = tempfile.mkdtemp(prefix="cgm-units-")
os.environ["CLAUDE_GESTURE_CONFIG"] = os.path.join(TMP, "config.json")  # nunca o config.json real

from claude_gesture_mcp import ipc, ui  # noqa: E402
from claude_gesture_mcp.chat import describe  # noqa: E402
from claude_gesture_mcp.chats import ChatStore, when  # noqa: E402
from claude_gesture_mcp.config import Settings, load_settings, save_settings  # noqa: E402
from claude_gesture_mcp.stt import BLOCK, RATE, Endpointer  # noqa: E402
from smoke_mcp import check, results  # noqa: E402


def test_chat_store() -> None:
    store = ChatStore(os.path.join(TMP, "logs"))
    check("sem conversas, a lista vem vazia", store.list() == [])

    empty = store.new()
    empty["messages"].append({"role": "note", "text": "aviso"})
    check("conversa sem mensagem do usuário não é gravada", store.save(empty) is False and store.list() == [])

    first = store.new()
    first["messages"] += [{"role": "user", "text": "  que horas\n são?  ", "attachments": []},
                          {"role": "tools", "items": ["Ver a tela"]},
                          {"role": "claude", "text": "São **15h**."}]
    first["session_id"] = "sessao-1"
    check("conversa com mensagem é gravada", store.save(first) is True)
    check("título vem da primeira mensagem, sem espaços sobrando", first["title"] == "que horas são?", first["title"])
    loaded = store.load(first["id"])
    check("carregar devolve mensagens e sessão",
          loaded is not None and loaded["messages"] == first["messages"] and loaded["session_id"] == "sessao-1")

    time.sleep(0.02)
    second = store.new()
    second["messages"].append({"role": "user", "text": "x" * 200, "attachments": []})
    store.save(second)
    check("ids são únicos", second["id"] != first["id"])
    check("título longo é cortado em 60 caracteres",
          len(second["title"]) == 60 and second["title"].endswith("…"), str(len(second["title"])))
    check("lista vem da mais recente para a mais antiga",
          [c["id"] for c in store.list()] == [second["id"], first["id"]])
    time.sleep(0.02)
    store.save(first)
    check("gravar de novo leva a conversa para o topo", store.list()[0]["id"] == first["id"])
    check("limite da lista é respeitado", len(store.list(limit=1)) == 1)

    only_attachment = store.new()
    only_attachment["messages"].append({"role": "user", "text": "", "attachments": ["2 marcações"]})
    store.save(only_attachment)
    check("sem texto, o título vem do anexo", only_attachment["title"] == "2 marcações", only_attachment["title"])

    image = store.image_path(first["id"], 3)
    Path(image).write_bytes(b"jpg")
    store.delete(first["id"])
    check("apagar remove a conversa e as imagens dela",
          store.load(first["id"]) is None and not os.path.exists(image)
          and first["id"] not in [c["id"] for c in store.list()])
    check("apagar não toca nas outras conversas", store.load(second["id"]) is not None)

    Path(store.folder, "quebrada.json").write_text("{isto não é json", encoding="utf-8")
    Path(store.folder, "sem-mensagens.json").write_text('{"id": "x"}', encoding="utf-8")
    check("arquivo corrompido é ignorado",
          store.load("quebrada") is None and store.load("sem-mensagens") is None
          and all(c["id"] not in ("quebrada", "x") for c in store.list()))

    outside = Path(TMP, "fora.json")
    outside.write_text(json.dumps({"id": "fora", "messages": []}), encoding="utf-8")
    check("id com caminho não sai da pasta das conversas", store.load("../../fora") is None)
    store.delete("../../fora")
    check("apagar com caminho não apaga fora da pasta", outside.exists())


def test_when() -> None:
    now = time.mktime((2026, 12, 15, 16, 30, 0, 0, 0, -1))
    check("data de hoje", when(now - 3600, now) == "hoje 15:30", when(now - 3600, now))
    check("data de ontem", when(now - 86400, now) == "ontem 16:30", when(now - 86400, now))
    check("data antiga no formato DD/MM/AAAA", when(now - 10 * 86400, now) == "05/12/2026", when(now - 10 * 86400, now))


def test_theme() -> None:
    base = ui.stylesheet(1.0)
    big = ui.stylesheet(1.5)
    check("escala 1 mantém os tamanhos", "font-size: 13px" in base and "border-radius: 18px" in base)
    check("escala 1,5 multiplica os tamanhos", "border-radius: 27px" in big and "font-size: 13px" not in big)
    check("nenhum tamanho vira zero", " 0px" not in ui.stylesheet(0.2) and ":0px" not in ui.stylesheet(0.2))
    check("a escala não muda o número de regras", base.count("{") == big.count("{"))

    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    names = ["menu", "plus", "minimize", "close", "sliders", "newchat", "mic", "send", "stop", "mark", "text",
             "trash", "help", "back", "grip"]
    blank = []
    for name in names:
        image = ui.icon(name, "#FFFFFF", 18).pixmap(18, 18).toImage()
        painted = any(image.pixelColor(x, y).alpha() > 0 for x in range(image.width()) for y in range(image.height()))
        if not painted:
            blank.append(name)
    check("todos os ícones têm desenho", not blank, str(blank))
    del app


def test_endpointer() -> None:
    block = BLOCK / RATE
    quiet, loud = 0.002, 0.08

    ep = Endpointer(silence_seconds=1.0, start_timeout=2.0)
    states = [ep.feed(quiet) for _ in range(round(2.0 / block))]
    check("só silêncio: espera e desiste no tempo limite",
          set(states[:-1]) == {"wait"} and states[-1] == "timeout", f"{states[0]}..{states[-1]}")

    ep = Endpointer(silence_seconds=1.0)
    states = [ep.feed(quiet) for _ in range(10)] + [ep.feed(loud) for _ in range(3)] + [ep.feed(quiet) for _ in range(40)]
    check("estalo curto não conta como fala", "speech" not in states and "end" not in states)

    ep = Endpointer(silence_seconds=1.0)
    for _ in range(10):
        ep.feed(quiet)
    states = [ep.feed(loud) for _ in range(30)]
    check("fala é reconhecida depois de ~120 ms", states[2] == "wait" and states[3] == "speech", str(states[:5]))
    tail = [ep.feed(quiet) for _ in range(round(1.0 / block))]
    check("1 s de silêncio depois da fala encerra", tail[-1] == "end" and set(tail[:-1]) == {"speech"},
          f"{tail.count('speech')} blocos, último {tail[-1]}")

    ep = Endpointer(silence_seconds=1.0)
    for _ in range(30):
        ep.feed(loud)
    pause = [ep.feed(quiet) for _ in range(round(0.5 / block))]
    again = [ep.feed(loud) for _ in range(10)]
    check("pausa curta no meio da fala não encerra", "end" not in pause + again)

    ep = Endpointer(silence_seconds=1.0, max_seconds=3.0)
    states = [ep.feed(loud) for _ in range(round(3.0 / block))]
    check("fala sem fim para no tempo máximo", states[-1] == "max" and "end" not in states)

    ep = Endpointer()
    start = ep.threshold
    for _ in range(200):
        ep.feed(0.011)  # ambiente barulhento, abaixo do limiar inicial
    check("limiar sobe com o ruído do ambiente", ep.threshold > start and not ep.started,
          f"{start:.4f} -> {ep.threshold:.4f}")


def test_config() -> None:
    path = os.environ["CLAUDE_GESTURE_CONFIG"]
    if os.path.exists(path):
        os.remove(path)
    defaults = Settings()
    check("sem arquivo, valem os padrões", load_settings().mascot_scale == defaults.mascot_scale)

    save_settings({"mascot_scale": 1.3, "stt_language": "en"})
    save_settings({"mascot_panel_width": 480})
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    check("gravar preserva as outras chaves",
          data == {"mascot_scale": 1.3, "stt_language": "en", "mascot_panel_width": 480}, str(data))
    loaded = load_settings()
    check("carregar aplica o que foi gravado",
          loaded.mascot_scale == 1.3 and loaded.stt_language == "en" and loaded.mascot_panel_width == 480)

    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"mascot_scale": "1.15", "camera_index": "2", "mascot_enabled": 0, "chave_inventada": 1,
                   "mascot_gesture_commands": {"rock": "chat"}}, fh)
    loaded = load_settings()
    check("tipos são convertidos",
          loaded.mascot_scale == 1.15 and loaded.camera_index == 2 and loaded.mascot_enabled is False)
    check("chave desconhecida é ignorada", not hasattr(loaded, "chave_inventada"))
    check("mapa de gestos de comando é aceito", loaded.mascot_gesture_commands == {"rock": "chat"})

    with open(path, "w", encoding="utf-8") as fh:
        fh.write("{quebrado")
    check("arquivo inválido cai nos padrões", load_settings().mascot_scale == defaults.mascot_scale)
    os.remove(path)

    with open(ROOT / "config.example.json", encoding="utf-8") as fh:
        example = json.load(fh)
    known = set(Settings.__dataclass_fields__)
    unknown = sorted(set(example) - known)
    check("config.example.json só tem chaves que existem", not unknown, str(unknown))
    different = sorted(key for key, value in example.items() if getattr(defaults, key) != value)
    check("config.example.json mostra os valores padrão", not different, str(different))


def test_describe() -> None:
    check("comando do terminal", describe("PowerShell", {"command": "Get-Process"}) == "Executar no PowerShell: Get-Process")
    check("captura de tela", describe("mcp__claude-gesture__screenshot", {}) == "Ver a tela")
    check("leitura de arquivo", describe("Read", {"file_path": "C:\\notas.txt"}).startswith("Ler "))
    check("gravação de arquivo",
          describe("Write", {"file_path": "C:\\notas.txt", "content": "x"}) == "Gravar o arquivo C:\\notas.txt")
    text = describe("mcp__claude-gesture__type_text", {"text": "olá"})
    check("texto digitado aparece no pedido de aprovação", "Digitar" in text and "olá" in text, text)
    check("ferramenta desconhecida ainda tem descrição", bool(describe("ferramenta_nova", {"a": 1})))


def test_ipc() -> None:
    a, b = os.path.join(TMP, "a"), os.path.join(TMP, "b")
    check("endereço do canal é estável por pasta", ipc.address(a) == ipc.address(a))
    check("pastas diferentes têm canais diferentes", ipc.address(a) != ipc.address(b))
    check("canal é um named pipe local", ipc.address(a).startswith("\\\\.\\pipe\\"), ipc.address(a))
    check("sem mascote aberto, não há registro", ipc.read_info(a) is None and ipc.alive(a, max_age=0) is None)

    env = ipc.clean_env({"PATH": "x", "CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "cli", "ANTHROPIC_API_KEY": "k",
                         "claude_agent_sdk_version": "1", "USERPROFILE": "u"})
    check("ambiente do mascote não herda as variáveis da sessão", env == {"PATH": "x", "USERPROFILE": "u"}, str(env))

    try:
        ipc.call(a, "ui", "ping")
        failed = False
    except ipc.CompanionError:
        failed = True
    check("chamar sem mascote aberto falha com erro claro", failed)


def main() -> None:
    for test in (test_chat_store, test_when, test_theme, test_endpointer, test_config, test_describe, test_ipc):
        print(f"\n== {test.__name__[5:]}", flush=True)
        try:
            test()
        except Exception as exc:  # um grupo que quebra não esconde os outros
            check(f"{test.__name__} terminou sem exceção", False, f"{type(exc).__name__}: {exc}")
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} verificações passaram")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
