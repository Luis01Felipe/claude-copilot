"""Testes de unidade das partes puras: conversas guardadas, tema, fim de fala, configuração, canal e
modo conversa (frases, interrupção pela voz, modelo rápido e tempos).

Não abre janela, não usa câmera, microfone, mouse nem o Claude. A voz do Windows é testada em volume
zero. Roda em qualquer Windows.

    .venv\\Scripts\\python.exe tests\\test_units.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

TMP = tempfile.mkdtemp(prefix="piu-units-")
os.environ["PIU_CONFIG"] = os.path.join(TMP, "config.json")  # nunca o config.json real

import numpy as np  # noqa: E402

from piu import __version__, attachments, history, ipc, mcpservers, talk, ui, updater  # noqa: E402
from piu.chat import describe  # noqa: E402
from piu.chats import ChatStore, day_group, when  # noqa: E402
from piu.config import Settings, load_settings, save_settings  # noqa: E402
from piu.providers import base  # noqa: E402
from piu.stt import BLOCK, RATE, VAD_STEP, Endpointer, Listener  # noqa: E402
import hidden_desktop  # noqa: E402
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


def test_day_group() -> None:
    now = time.mktime((2026, 12, 15, 15, 0, 0, 0, 0, -1))
    check("conversas de hoje, de ontem e anteriores caem em grupos separados",
          [day_group(now - h * 3600, now) for h in (1, 20, 30, 24 * 9)] == ["Hoje", "Ontem", "Ontem", "Anteriores"],
          str([day_group(now - h * 3600, now) for h in (1, 20, 30, 24 * 9)]))
    store = ChatStore(os.path.join(TMP, "logs-contagem"))
    chat = store.new()
    chat["messages"] += [{"role": "user", "text": "oi", "attachments": []}, {"role": "tools", "items": ["Ver a tela"]},
                         {"role": "claude", "text": "Olá!"}, {"role": "note", "text": "aviso"}]
    store.save(chat)
    check("a lista conta só as mensagens da conversa (sem ações nem avisos)", store.list()[0]["count"] == 2,
          str(store.list()[0]))


def test_theme() -> None:
    base = ui.stylesheet(1.0)
    big = ui.stylesheet(1.5)
    check("escala 1 mantém os tamanhos", "font-size: 13px" in base and "border-radius: 18px" in base)
    check("escala 1,5 multiplica os tamanhos", "border-radius: 27px" in big and "font-size: 13px" not in big)
    check("nenhum tamanho vira zero", " 0px" not in ui.stylesheet(0.2) and ":0px" not in ui.stylesheet(0.2))
    check("a escala não muda o número de regras", base.count("{") == big.count("{"))

    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    names = list(ui.ICONS)
    check("ícones dos menus existem", {"hand", "cursor", "camera", "volume", "pause", "chat", "power"} <= set(names))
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

    def seconds(value: float) -> int:
        return round(value / block)

    ep = Endpointer(silence_seconds=1.0, long_silence_seconds=2.0)
    for _ in range(seconds(2.0)):
        ep.feed(loud)
    tail = [ep.feed(quiet) for _ in range(seconds(1.0))]
    check("comando curto continua encerrando com 1 s de silêncio", tail[-1] == "end" and "end" not in tail[:-1],
          f"{ep.silence_needed:.2f}")

    ep = Endpointer(silence_seconds=1.0, long_silence_seconds=2.0)
    for _ in range(seconds(12.0)):
        ep.feed(loud)
    pause = [ep.feed(quiet) for _ in range(seconds(1.6))]
    more = [ep.feed(loud) for _ in range(seconds(1.0))]
    check("em fala longa, uma pausa de 1,6 s para pensar não encerra", "end" not in pause + more,
          f"{ep.silence_needed:.2f}")
    tail = [ep.feed(quiet) for _ in range(seconds(2.0))]
    check("em fala longa, 2 s de silêncio encerram", tail[-1] == "end" and "end" not in tail[:-1])

    ep = Endpointer(silence_seconds=1.0)
    for _ in range(seconds(1.0)):
        ep.feed(loud)
    soft = [ep.feed(0.010) for _ in range(seconds(2.0))]  # entre o limiar de continuar e o de começar
    check("fim de frase dito baixo ainda conta como fala", set(soft) == {"speech"} and ep.keep_threshold < 0.010 < ep.threshold,
          f"{ep.keep_threshold:.4f} < 0.010 < {ep.threshold:.4f}")

    ep = Endpointer(silence_seconds=1.0)
    for _ in range(10):
        ep.feed(quiet)
    states = []
    for _ in range(40):  # 36 s de fala com respiros baixos de 0,6 s entre as frases
        states += [ep.feed(loud) for _ in range(10)] + [ep.feed(0.0075) for _ in range(20)]
    check("respiros entre as frases não sobem o limiar até cortar a fala",
          "end" not in states and ep.keep_threshold <= 0.012, f"{ep.keep_threshold:.4f}")

    ep = Endpointer(silence_seconds=1.0)
    states = [ep.feed(quiet, voiced=True) for _ in range(10)] + [ep.feed(loud, voiced=False) for _ in range(seconds(1.0))]
    check("com detector de voz, vale o que ele diz e não o nível",
          states[3] == "speech" and states[-1] == "end", f"{states[3]} {states[-1]}")


def test_listener() -> None:
    block = np.zeros(BLOCK, dtype=np.float32)
    rng = np.random.default_rng(3)

    def sound(rms: float) -> np.ndarray:
        return rng.normal(0, rms, BLOCK).astype(np.float32)

    def hears_above(level: float):
        # Detector de mentira: "voz" é qualquer janela de 32 ms com nível acima de ``level``.
        return lambda audio: (np.sqrt((audio.reshape(-1, VAD_STEP) ** 2).mean(axis=1)) > level) * 0.9

    def run(listener, blocks) -> list[str]:
        return [listener.feed(b)[0] for b in blocks]

    whisper_level = 0.004  # voz baixa: abaixo de qualquer limiar de nível
    voice = [sound(whisper_level) for _ in range(round(1.5 * RATE / BLOCK))]
    silence = [block.copy() for _ in range(round(1.2 * RATE / BLOCK))]

    alone = Listener(Settings())
    states = run(alone, voice + silence)
    check("sem detector de voz, a voz muito baixa não é percebida pelo nível", set(states) == {"wait"})

    aided = Listener(Settings(), hears_above(0.002))
    states = run(aided, voice + silence)
    check("com detector de voz, a voz muito baixa é percebida e a fala encerra depois do silêncio",
          "speech" in states[:15] and aided.endpoint.started and "end" in states
          and len(voice) + 30 <= states.index("end") <= len(voice) + 38,  # ~1 s depois da voz
          f"{states.index('speech') if 'speech' in states else -1} {states.index('end') if 'end' in states else -1}")
    check("o áudio inteiro fica guardado para a transcrição",
          len(aided.audio()) == len(voice + silence) * BLOCK, str(len(aided.audio())))

    deaf = Listener(Settings(), lambda audio: np.zeros(len(audio) // VAD_STEP, dtype=np.float32))
    states = run(deaf, [sound(0.08) for _ in range(round(2.0 * RATE / BLOCK))])
    check("barulho alto que não é voz não inicia a fala", set(states) == {"wait"} and not deaf.endpoint.started)

    def broken(_audio):
        raise RuntimeError("detector quebrado")

    fallback = Listener(Settings(), broken)
    states = run(fallback, [sound(0.08) for _ in range(20)])
    check("detector de voz com defeito: segue com o nível do som", fallback.vad is None and "speech" in states)

    settings = Settings()
    check("padrões: 1 s de pausa, até 2 s em fala longa, gravação de até 5 min",
          (settings.stt_silence_seconds, settings.stt_long_silence_seconds, settings.stt_max_seconds) == (1.0, 2.0, 300.0)
          and alone.endpoint.max_blocks == round(300.0 * RATE / BLOCK))


def test_shortcuts() -> None:
    from piu import shortcuts

    check("ícone do aplicativo acompanha o pacote", shortcuts.ICON.is_file() and shortcuts.ICON.stat().st_size > 2000)
    check("o Windows informa as pastas do menu Iniciar, da área de trabalho e de inicialização",
          all(str(shortcuts.folder(place)) for place in shortcuts.PLACES))
    menu = os.path.join(TMP, "atalhos", "menu")
    check("sem atalho criado, a resposta é não", not shortcuts.exists("menu", menu))
    path = shortcuts.create("menu", menu)
    info = shortcuts.read(path)
    check("atalho do menu abre o mascote sem console, na pasta do projeto e com o ícone",
          path.name == "Piu.lnk" and shortcuts.exists("menu", menu)
          and info["target"].lower().endswith("pythonw.exe")
          and info["args"] in (f'"{shortcuts.LAUNCHER}"', "-m piu.companion")
          and os.path.samefile(info["folder"], shortcuts.PROJECT_ROOT) and "gesto.ico" in info["icon"], str(info))
    startup = os.path.join(TMP, "atalhos", "inicializar")
    info = shortcuts.read(shortcuts.create("startup", startup))
    check("atalho de abrir com o Windows abre o mascote minimizado",
          info["args"] in (f'"{shortcuts.LAUNCHER}" --minimized', "-m piu.companion --minimized"),
          info["args"])
    shortcuts.create("startup", startup)
    check("criar de novo só refaz o atalho", os.listdir(startup) == ["Piu.lnk"], str(os.listdir(startup)))
    check("remover apaga o atalho e avisa quando não havia nenhum",
          shortcuts.remove("startup", startup) is True and not shortcuts.exists("startup", startup)
          and shortcuts.remove("startup", startup) is False)


def test_config() -> None:
    path = os.environ["PIU_CONFIG"]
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
    check("captura de tela", describe("mcp__piu__screenshot", {}) == "Ver a tela")
    check("leitura de arquivo", describe("Read", {"file_path": "C:\\notas.txt"}).startswith("Ler "))
    check("gravação de arquivo",
          describe("Write", {"file_path": "C:\\notas.txt", "content": "x"}) == "Gravar o arquivo C:\\notas.txt")
    text = describe("mcp__piu__type_text", {"text": "olá"})
    check("texto digitado aparece no pedido de aprovação", "Digitar" in text and "olá" in text, text)
    check("ferramenta desconhecida ainda tem descrição", bool(describe("ferramenta_nova", {"a": 1})))
    unknown = describe("ferramenta_nova", {"cidade": "Porto Alegre", "extra": {"a": 1}})
    check("ferramenta desconhecida mostra os argumentos como texto, não como JSON",
          unknown == "ferramenta nova (cidade: Porto Alegre, extra: 1 item)", unknown)


def test_richtext() -> None:
    from piu import richtext

    pieces = richtext.split("Olá\n\n```python\nx = 1\n```\n\n> citação\n\n---\n\nFim")
    check("o texto é cortado em texto, código, citação, linha e texto",
          [p.kind for p in pieces] == ["text", "code", "quote", "rule", "text"], str([p.kind for p in pieces]))
    check("o código guarda a linguagem e o conteúdo", pieces[1].lang == "python" and pieces[1].text == "x = 1")
    growing = richtext.split("Veja:\n\n```js\nconst a = 1")
    check("uma cerca aberta (resposta ainda chegando) já conta como código",
          [p.kind for p in growing] == ["text", "code"] and growing[1].text == "const a = 1")
    listed = richtext.split("1. Instale:\n   ```powershell\n   uv sync\n   ```\n2. Abra.")
    check("código dentro de uma lista sai do recuo", any(p.kind == "code" and p.text == "uv sync" for p in listed),
          str(listed))
    check("linha de traços logo abaixo do texto continua no texto (é um título)",
          [p.kind for p in richtext.split("Título\n---\nTexto")] == ["text"])
    check("linha divisória no fim da resposta some", [p.kind for p in richtext.split("Fim\n\n---")] == ["text"])
    code = 'x = "oi"  # nota\nreturn 42'
    found = {code[start:start + size]: kind for start, size, kind in richtext.tokens(code, "python")}
    check("o realce acha texto, comentário, número e palavra-chave",
          found.get('"oi"') == "string" and found.get("# nota") == "comment" and found.get("42") == "number"
          and found.get("return") == "word", str(found))
    diff = "-velho\n+novo"
    check("diff marca as linhas tiradas",
          any(diff[s:s + n] == "-velho" and kind == "removed" for s, n, kind in richtext.tokens(diff, "diff")))
    spans = richtext.tokens("a = [1, 'b']  # c", "python")
    check("os trechos não se sobrepõem", all(s1 + n1 <= s2 for (s1, n1, _), (s2, _n, _k) in zip(spans, spans[1:])))
    check("texto simples não ganha cor", richtext.tokens("qualquer coisa", "text") == [])


def test_errors() -> None:
    from piu import errors

    def kind(raw: str) -> str:
        return errors.explain(raw, "o Claude").kind

    overloaded = errors.explain('API Error: 529 {"type":"error","error":{"type":"overloaded_error","message":'
                                '"Overloaded"},"request_id":"req_011CW401abc"}', "o Claude")
    check("529 em JSON vira servidores cheios, com tentar de novo",
          overloaded.kind == "overloaded" and errors.RETRY in overloaded.actions and "{" not in overloaded.body
          and "{" not in overloaded.title, str(overloaded))
    check("o erro original fica nos detalhes", "overloaded_error" in overloaded.detail)
    no_access = errors.explain("There's an issue with the selected model (claude-fable-5-2). It may not exist or you "
                               "may not have access to it. (model_not_found)", "o Claude")
    check("modelo que a conta não tem vira aviso em português, sem o texto em inglês, e oferece tentar de novo",
          no_access.kind == "model" and "conta" in no_access.title and "issue" not in no_access.body
          and errors.RETRY in no_access.actions and errors.MODEL in no_access.actions, str(no_access))
    check("o 401 dentro do request_id não vira login vencido", overloaded.kind != "login")
    check("muitos pedidos", kind('API Error: 429 {"type":"error","error":{"type":"rate_limit_error"}}') == "rate")
    limit = errors.explain("Claude AI usage limit reached|1766070000", "o Claude")
    check("limite do plano diz quando renova", limit.kind == "limit" and ":" in limit.body, limit.body)
    check("limite em inglês com horário", "15:00" in errors.explain("5-hour limit reached ∙ resets 3pm").body)
    check("conversa longa demais oferece compactar e começar outra",
          errors.explain("prompt is too long: 210000 tokens > 200000 maximum").actions == [errors.COMPACT, errors.NEW])
    check("resposta grande demais de ferramenta", kind("JSON message exceeded maximum buffer size of 1048576") == "buffer")
    check("rede", kind("Connection error.") == "network")
    check("Claude Code que fechou no meio", kind("Command failed with exit code 1") == "crash")
    check("sem crédito", kind("Your credit balance is too low to access the Anthropic API") == "billing")
    check("modelo que não existe", kind('API Error: 404 {"type":"error","error":{"type":"not_found_error",'
                                        '"message":"model: claude-x"}}') == "model")
    readable = errors.explain("O Ollama não respondeu em 60 s.", "o Ollama")
    check("mensagem já legível em português vira o corpo do aviso", "não respondeu" in readable.body, str(readable))
    raw = errors.explain('{"weird": true}')
    check("JSON sem explicação vira um aviso genérico, sem JSON na tela", "{" not in raw.body and raw.detail, str(raw))
    message = overloaded.message()
    check("o aviso vira uma mensagem da conversa", message["role"] == "problem" and message["title"]
          and message["actions"] == overloaded.actions)
    old = errors.from_note("O chat falhou: a rede caiu", "o Claude")
    check("a nota antiga “O chat falhou” vira aviso", old is not None and old.kind == "network")
    check("outras notas continuam notas", errors.from_note("Conversa nova.", "o Claude") is None)


def test_name() -> None:
    check("o nome dito é reconhecido", talk.naming("vou te chamar de Eric Jr") == "Eric Jr")
    check("com pontuação e começo de frase", talk.naming("A partir de agora seu nome é Bia, tá?") == "Bia")
    check("“mude seu nome para”, e o resto da frase fica de fora",
          talk.naming("mude seu nome para Tobias e me diz as horas") == "Tobias")
    check("“vou te chamar de novo” não é nome", talk.naming("vou te chamar de novo mais tarde") == "")
    check("“seu nome é bonito” não é nome", talk.naming("seu nome é bonito") == "")
    check("nome com símbolos que quebram a tela é recusado", talk.naming("quero te chamar de <script>") == "")
    check("nome longo demais é recusado", talk.naming("te chamo de Dona Maria da Silva Pereira Santos") == "")
    check("o nome é limpo e cortado", talk.clean_name("  Eric   Jr.  ") == "Eric Jr"
          and len(talk.clean_name("a" * 40)) == talk.NAME_MAX and talk.clean_name("{Bia}") == "Bia")
    context = base.mascot_context({"name": "Eric Jr"})
    check("a IA recebe o nome do mascote", "“Eric Jr”" in context and "Atenda por ele" in context, context)
    check("o nome padrão do mascote é Piu", talk.DEFAULT_NAME == "Piu")
    check("sem nome, nada entra no contexto", "nome" not in base.mascot_context({}).lower())
    check("o nome tem um valor padrão no config", Settings().mascot_name == "")


def test_look() -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QImage, QPainter

    from piu import look, mascot
    from piu.look import Look

    check("a aparência padrão é o azul de olhos redondos, sem acessório",
          Look() == Look("azul", "redondos", "") and Look.of("", "", "") == Look())
    check("nomes da tela e sem acento são aceitos", Look.of("Lilás", "OVAIS", "Óculos") == Look("lilas", "ovais", "oculos"))
    check("valor desconhecido volta ao padrão", Look.of("roxo-neon", "estrelas", "chapéu") == Look())
    check("uma cor livre #RRGGBB é aceita", Look.of("#4f8bd0").color == "#4F8BD0"
          and Look.of("#12345").color == "azul")
    check("o padrão grava vazio no config, como o nome",
          Look().config() == {"mascot_color": "", "mascot_eyes": "", "mascot_accessory": "", "mascot_design": ""})
    check("a aparência escolhida grava as quatro chaves",
          Look("verde", "grandes", "bone").config()
          == {"mascot_color": "verde", "mascot_eyes": "grandes", "mascot_accessory": "bone", "mascot_design": ""})
    check("o coral, antigo padrão, agora fica gravado com o nome",
          Look("coral").config()["mascot_color"] == "coral" and Look.of("coral") == Look("coral"))
    check("todo tema usa cor, olhos e acessório que existem",
          all(c in look.COLORS and e in look.EYES and a in look.ACCESSORIES for _n, c, e, a in look.THEMES.values()))
    check("cada tema se reconhece e o padrão é o Clássico",
          all(Look.theme_look(key).theme() == key for key in look.THEMES) and Look().theme() == "classico")
    check("a linha do menu mostra o tema ou, fora dele, a cor",
          Look.theme_look("dj").summary() == "DJ" and Look("verde").summary() == "Verde"
          and Look().summary() == "Clássico"
          and Look("#ABCDEF").summary() == "#ABCDEF")
    said = Look("azul", "ovais", "oculos").describe()
    check("a IA recebe a aparência numa frase curta", said == "corpo azul, olhos ovais, de óculos, tema Estudioso",
          said)

    # ---- pedidos por voz
    base_look = Look()
    asks = {
        "fica azul": Look("azul"), "Fica roxo!": Look("lilas"), "ok, vira verde": Look("verde"),
        "muda sua cor pra mostarda": Look("mostarda"), "pinta de cinza": Look("grafite"),
        "põe óculos": Look(accessory="oculos"), "coloca o boné": Look(accessory="bone"),
        "bota uma gravata borboleta": Look(accessory="gravata"), "fica de fone": Look(accessory="fone"),
        "olhos grandes": Look(eyes="grandes"), "faz os olhos pontinhos": Look(eyes="pontinhos"),
        "usa o tema DJ": Look.theme_look("dj"), "tema formal.": Look.theme_look("formal"),
    }
    wrong = {text: look.request(text, base_look) for text, want in asks.items() if look.request(text, base_look) != want}
    check("pedidos curtos mudam a parte certa da aparência", not wrong, str(wrong))
    check("“tira o fone” tira o acessório que está em uso",
          look.request("tira o fone", Look(accessory="fone")) == Look()
          and look.request("tira o acessório", Look(accessory="bone")) == Look())
    check("tirar o que não está usando não muda nada",
          look.request("tira os óculos", Look(accessory="bone")) == Look(accessory="bone"))
    check("frases sobre outra coisa não mudam a aparência",
          all(look.request(text, base_look) is None for text in (
              "fica azul o botão do site", "põe o arquivo na pasta", "como fica o azul do logo?", "que horas são",
              "coloca o fone no volume máximo e toca uma música", "olhos", "")))

    # ---- contraste do rosto com qualquer cor
    check("contraste WCAG: preto e branco dão 21", round(look.contrast("#FFFFFF", "#000000")) == 21)
    check("corpo com contraste suficiente não ganha contorno no rosto",
          all(Look(key).face_edge() == "" for key in ("coral", "azul", "verde", "lilas", "grafite"))
          and Look("#101010").face_edge() == "")
    edges = {color: Look(color).face_edge() for color in ("mostarda", "#FFFFFF", "#FFF6EC", "#F5E663", "#BDF5D0")}
    check("corpo claro ganha um contorno que lê bem contra o rosto",
          all(edge and look.contrast(edge, look.FACE) >= look.EDGE_MIN for edge in edges.values()), str(edges))

    # ---- desenho (numa imagem, sem janela)
    def paint(draw) -> QImage:
        image = QImage(120, 120, QImage.Format.Format_ARGB32)
        image.fill(QColor(mascot.FACE))
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        draw(painter)
        painter.end()
        return image

    def ink(image: QImage, x: int, y: int) -> bool:
        return image.pixelColor(x, y).lightness() < 90

    round_eyes = paint(lambda p: mascot.draw_eyes(p, 1.0, "idle", "redondos"))
    dots = paint(lambda p: mascot.draw_eyes(p, 1.0, "idle", "pontinhos"))
    tall = paint(lambda p: mascot.draw_eyes(p, 1.0, "idle", "ovais"))
    big = paint(lambda p: mascot.draw_eyes(p, 1.0, "idle", "grandes"))
    check("olhos redondos têm 6 de raio; pontinhos são menores", ink(round_eyes, 50, 62) and not ink(dots, 50, 63))
    check("olhos ovais são estreitos e altos", not ink(tall, 50, 62) and ink(tall, 45, 68) and not ink(round_eyes, 45, 69))
    check("olhos grandes passam dos redondos", ink(big, 45, 69) and ink(big, 51, 62))
    happy = [paint(lambda p, s=s: mascot.draw_eyes(p, 1.0, "happy", s)) for s in look.EYES]
    check("as expressões (feliz, dormindo, erro) são iguais em todos os estilos",
          all(image == happy[0] for image in happy[1:]))
    plain = paint(lambda p: mascot.draw_accessory(p, ""))
    glasses = paint(lambda p: mascot.draw_accessory(p, "oculos"))
    cap = paint(lambda p: mascot.draw_accessory(p, "bone"))
    bow = paint(lambda p: mascot.draw_accessory(p, "gravata"))
    phones = paint(lambda p: mascot.draw_accessory(p, "fone"))
    check("sem acessório nada é desenhado", not ink(plain, 58, 60))
    check("os óculos têm a ponte entre os olhos", ink(glasses, 58, 60))
    check("o boné fica no alto da cabeça, a gravata abaixo do rosto e o fone dos lados",
          ink(cap, 58, 24) and ink(bow, 50, 92) and ink(phones, 12, 66) and ink(phones, 104, 66))
    hair = paint(lambda p: mascot.draw_hair_back(p, 1.0, ""))
    check("o cabelo arrepiado sobe do alto da cabeça e se abre para os lados",
          ink(hair, 58, 6) and ink(hair, 40, 22) and ink(hair, 76, 22))
    check("com o boné, o cabelo de trás não aparece",
          paint(lambda p: mascot.draw_hair_back(p, 1.0, "bone")) == paint(lambda p: None))
    fringe = paint(lambda p: mascot.draw_hair_front(p, 1.0))
    check("a franja cai em mechas sobre a testa sem tapar os olhos",
          ink(fringe, 58, 26) and ink(fringe, 50, 36)
          and not any(ink(fringe, x, y) for x in range(30, 90) for y in range(44, 70)))
    body, dark = mascot.body_colors(Look())
    arms = paint(lambda p: mascot.draw_arms(p, 1.0, body, dark))
    left_only = paint(lambda p: mascot.draw_arms(p, 1.0, body, dark, right=False))
    def near(c, ref):
        return max(abs(c.red() - ref.red()), abs(c.green() - ref.green()), abs(c.blue() - ref.blue())) < 12

    check("os dois bracinhos aparecem na cor do corpo, com contorno mais escuro",
          near(arms.pixelColor(29, 90), body) and near(arms.pixelColor(87, 90), body)
          and arms.pixelColor(24, 90).lightness() < body.lightness())
    check("o bracinho do lado da mão (a direita da tela) dá lugar a ela quando ela aparece",
          left_only.pixelColor(87, 90) == QColor(mascot.FACE) and near(left_only.pixelColor(29, 90), body))

    # ---- modelos: os desenhos das versões anteriores, à escolha
    from dataclasses import replace
    check("o Piu é o modelo padrão e há oito para escolher",
          Look().design == "piu" and list(look.DESIGNS) == ["piu", "orelhudo", "orelhinha", "cacho", "pinguim", "asas",
                                                            "pelucia", "original"])
    check("o modelo aceita a chave ou o nome mostrado; o desconhecido volta ao Piu",
          Look.of(design="Pelúcia").design == "pelucia" and Look.of(design="pinguim").design == "pinguim"
          and Look.of(design="dragão").design == "piu")
    check("o modelo vai para o config.json, e o Piu grava vazio",
          Look(design="asas").config()["mascot_design"] == "asas" and Look().config()["mascot_design"] == "")
    penguin = Look("verde", "ovais", "oculos", "pinguim")
    check("um tema troca cor, olhos e acessório, mas o modelo fica",
          penguin.with_theme("dj") == Look("lilas", "redondos", "fone", "pinguim")
          and Look(design="pinguim").theme() == "classico")
    check("o menu mostra o modelo antes do tema quando não é o Piu",
          Look(design="pinguim").summary() == "Pinguim, Clássico" and Look().summary() == "Clássico")
    check("a IA sabe o modelo", Look(design="cacho").describe().startswith("modelo Cacho, corpo azul"))
    for said, wanted in (("modelo pinguim", "pinguim"), ("usa o modelo asas", "asas"), ("vira pinguim", "pinguim"),
                         ("volta a ser o original", "original"), ("Muda pra modelo Pelúcia.", "pelucia")):
        check(f"pedir “{said}” troca só o modelo",
              look.request(said, penguin) == replace(penguin, design=wanted), str(look.request(said, penguin)))
    check("o nome sozinho só chama o mascote, sem trocar o modelo",
          all(look.request(text, penguin) is None for text in ("Piu", "piu?", "original", "o modelo do relatório")))
    check("trocar cor, acessório, olhos ou tema por voz não muda o modelo",
          look.request("fica azul", penguin).design == "pinguim" and look.request("tira os óculos", penguin).design
          == "pinguim" and look.request("olhos grandes", penguin).design == "pinguim"
          and look.request("tema DJ", penguin) == penguin.with_theme("dj"))

    def figure(design: str, right: bool = True, arms: bool = True, mood: str = "idle") -> QImage:
        def draw(p: QPainter) -> None:
            mascot.draw_body(p, 1.0, Look(design=design), body, dark, right=right, arms=arms)
            mascot.draw_mouth(p, 1.0, mood, design=design)
        image = QImage(132, 138, QImage.Format.Format_ARGB32)
        image.fill(QColor(0, 0, 0, 0))
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        draw(painter)
        painter.end()
        return image

    drawings = {key: figure(key) for key in look.DESIGNS}
    check("cada modelo tem um desenho diferente",
          len({bytes(image.constBits()) for image in drawings.values()}) == len(look.DESIGNS))
    beak = QColor(mascot.BEAK)
    has_beak = {key: near(image.pixelColor(58, 70), beak) for key, image in drawings.items()}
    check("Original e Pelúcia têm boquinha; os outros têm bico",
          [key for key, yes in has_beak.items() if not yes] == ["pelucia", "original"], str(has_beak))
    check("o pinguim tem nadadeiras, e a direita dá lugar à mão",
          drawings["pinguim"].pixelColor(105, 92).alpha() > 200 and figure("pinguim", right=False).pixelColor(105, 92).alpha() == 0
          and drawings["pinguim"].pixelColor(11, 92).alpha() > 200)
    check("o modelo Asas tem a cauda de chama, que o rosto dos avisos não mostra",
          drawings["asas"].pixelColor(108, 104).red() > 200 and figure("asas", arms=False).pixelColor(108, 104).alpha() == 0)
    check("o Original tem os dois bracinhos redondos, e o direito some com a mão",
          drawings["original"].pixelColor(106, 85).alpha() > 200 and figure("original", right=False).pixelColor(106, 85).alpha() == 0)
    def above_head(image: QImage) -> bool:
        return any(image.pixelColor(x, y).alpha() > 0 for x in range(30, 90) for y in range(0, 20))

    check("o cachinho do Cacho sobe acima da cabeça", above_head(drawings["cacho"]))
    check("a Orelhinha tem orelha curta: não chega à altura da barriga",
          drawings["orelhudo"].pixelColor(5, 90).alpha() > 200 and drawings["orelhinha"].pixelColor(5, 90).alpha() == 0)
    with_cap = {}
    for key in ("piu", "orelhudo", "orelhinha", "cacho", "pinguim", "pelucia"):
        image = QImage(132, 138, QImage.Format.Format_ARGB32)
        image.fill(QColor(0, 0, 0, 0))
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        mascot.draw_body(painter, 1.0, Look(accessory="bone", design=key), body, dark)
        painter.end()
        with_cap[key] = above_head(drawings[key]) and not above_head(image)
    check("o boné cobre o que sai do alto da cabeça em todos os modelos", all(with_cap.values()), str(with_cap))
    faces = {key: mascot.face_pixmap("happy", 48, Look(design=key)).toImage() for key in look.DESIGNS}
    check("o rosto dos avisos sai em todos os modelos",
          all(image.pixelColor(image.width() // 2, image.height() // 2).alpha() > 200 for image in faces.values()))

    # ---- config e contexto
    defaults = Settings()
    check("a aparência tem valores padrão vazios no config",
          (defaults.mascot_color, defaults.mascot_eyes, defaults.mascot_accessory) == ("", "", ""))
    save_settings({"mascot_color": "verde", "mascot_eyes": "ovais", "mascot_accessory": "fone"})
    check("a aparência gravada volta ao abrir", Look.from_settings(load_settings()) == Look("verde", "ovais", "fone"))
    save_settings({"mascot_color": "", "mascot_eyes": "", "mascot_accessory": ""})
    context = base.mascot_context({"look": Look("azul").describe()})
    check("a IA recebe a aparência e como o usuário a muda", "Sua aparência na tela: corpo azul" in context
          and "Ajustes > Aparência" in context, context)
    check("sem aparência, nada entra no contexto", "aparência" not in base.mascot_context({}).lower())


def test_yes_no() -> None:
    q = talk.yes_no_question
    check("“Posso enviar o rascunho?” é pergunta de sim ou não", q("Escrevi o rascunho. Posso enviar o rascunho?"))
    check("“Quer que eu abra?” também", q("Quer que eu abra o calendário?"))
    check("com negrito e emoji no fim", q("Achei 3 arquivos. **Apago os três?** 👍"))
    check("“posso enviar ou não?” ainda é sim ou não", q("Posso enviar ou não?"))
    check("pergunta aberta não é", not q("Qual pasta você prefere?") and not q("O que você quer fazer?")
          and not q("Como prefere?"))
    check("pergunta de escolha não é", not q("Envio agora ou depois?"))
    check("resposta sem pergunta não é", not q("Feito.") and not q(""))
    check("pergunta dentro de um bloco de código não conta", not q("```py\nx?\n```\nFeito."))
    check("vale a última pergunta", q("Qual pasta? Achei a Downloads. Uso essa?"))
    check("“Posso enviar assim, ou você quer mudar algo?” é sim ou não",
          q("Pronto. Posso enviar assim, ou você quer mudar algo?"))
    check("também sem a vírgula e com outras saídas abertas",
          q("Posso enviar assim ou você quer mudar algo?") and q("Mando agora, ou prefere revisar antes?")
          and q("Ficou bom, ou ajusto o tom?"))
    check("escolha entre duas coisas continua não sendo", not q("Envio agora, ou depois?")
          and not q("Quer que eu mande hoje ou amanhã?") and not q("Qual pasta, ou prefere que eu escolha?"))


def test_binary_choice() -> None:
    b = talk.binary_choice
    check("“Envio agora ou depois?” dá as duas opções", b("Pronto. Envio agora ou depois?") == ("agora", "depois"),
          str(b("Pronto. Envio agora ou depois?")))
    check("com vírgula antes do “ou” também", b("Envio agora, ou depois?") == ("agora", "depois"))
    check("“hoje ou amanhã”", b("Quer que eu mande hoje ou amanhã?") == ("hoje", "amanhã"))
    check("com artigo, a primeira opção volta até ele",
          b("Prefere o rascunho curto ou o longo?") == ("o rascunho curto", "o longo")
          and b("Vamos pelo atalho ou pela rodovia?") == ("pelo atalho", "pela rodovia"),
          str(b("Prefere o rascunho curto ou o longo?")))
    check("“Qual prefere, o azul ou o verde?” é escolha", b("Qual prefere, o azul ou o verde?") == ("o azul", "o verde"))
    check("depois de uma frase com vírgula, ainda é escolha",
          b("Li os dois arquivos, envio agora ou depois?") == ("agora", "depois"))
    check("três opções não são escolha binária", b("A, B ou C?") is None and b("Mando em PDF, em Word ou em texto?") is None)
    check("sim ou não não é escolha", b("Posso enviar?") is None and b("Posso enviar ou não?") is None
          and b("Posso enviar assim, ou você quer mudar algo?") is None)
    check("saída aberta não é escolha", b("Qual pasta, ou prefere que eu escolha?") is None)
    check("pergunta aberta e resposta sem pergunta não são", b("Qual pasta?") is None and b("Feito.") is None
          and b("") is None)
    check("opção comprida demais não conta",
          b("Envio agora ou espero você terminar de revisar o texto inteiro com calma?") is None)


def test_camera_switch() -> None:
    from piu import camera as camera_module

    cam = camera_module.Camera(0)
    cam.switch(2)
    check("trocar a câmera fechada só muda o número", cam.index == 2 and not cam.active)
    opened: list[int] = []
    cam._open = lambda: opened.append(cam.index)
    cam._close = lambda: None
    cam._users = 1
    cam.switch(1)
    check("com a câmera aberta, a nova abre no lugar", cam.index == 1 and opened == [1], str(opened))

    def fail_on_3() -> None:
        opened.append(cam.index)
        if cam.index == 3:
            raise camera_module.CameraError("não abriu")

    cam._open = fail_on_3
    try:
        cam.switch(3)
        raised = False
    except camera_module.CameraError:
        raised = True
    check("se a nova não abre, a anterior volta e o erro sobe", raised and cam.index == 1 and opened[-2:] == [3, 1],
          str(opened))
    names = camera_module.list_cameras()
    check("a lista de câmeras do Windows vem como nomes", isinstance(names, list)
          and all(isinstance(name, str) and name for name in names), str(names))


def test_memory() -> None:
    from datetime import datetime

    from piu import memory

    folder = tempfile.mkdtemp(prefix="piu-memoria-")
    day = datetime(2026, 12, 18)
    check("memória vazia no começo", memory.facts(folder) == [] and memory.context(folder) == "")
    check("guardar um fato", memory.save(folder, "O servidor Atena só responde com a VPN ligada.", day) == "Guardado.")
    check("o fato ganha a data", memory.facts(folder) == ["O servidor Atena só responde com a VPN ligada. (18/12/2026)"])
    check("o mesmo fato não entra duas vezes",
          memory.save(folder, "o servidor atena só responde com a VPN ligada.", day) == "Já estava guardado.")
    for secret in ("senha: hunter2", "token = abc123", "cartão 4111 1111 1111 1111"):
        try:
            memory.save(folder, secret, day)
            refused = False
        except ValueError:
            refused = True
        check(f"segredo é recusado ({secret.split()[0]})", refused)
    try:
        memory.save(folder, "x" * (memory.MAX_FACT + 1), day)
        long_refused = False
    except ValueError:
        long_refused = True
    check("fato longo demais é recusado", long_refused)
    memory.save(folder, "O navegador do dia a dia é o Vivaldi.", day)
    check("o contexto traz os fatos em lista", memory.context(folder).count("\n- ") == 1
          and "Vivaldi" in memory.context(folder))
    check("o arquivo é texto legível", open(memory.path(folder), encoding="utf-8").read().startswith("# Memória"))
    check("esquecer apaga pelo trecho", memory.forget(folder, "vivaldi") == ["O navegador do dia a dia é o Vivaldi. (18/12/2026)"]
          and len(memory.facts(folder)) == 1)
    for n in range(memory.MAX_FACTS + 5):
        memory.save(folder, f"Fato número {n}.", day)
    check("a memória guarda no máximo os fatos mais novos", len(memory.facts(folder)) == memory.MAX_FACTS
          and memory.facts(folder)[-1].startswith(f"Fato número {memory.MAX_FACTS + 4}."))
    check("o contexto respeita o tamanho", len(memory.context(folder, 300)) <= 300)
    context = base.mascot_context({"memory": memory.context(folder, 200)})
    check("a memória entra no bloco de contexto", "Memória" in context and "Fato número" in context)


def test_browser_and_prompt() -> None:
    prompt = base.system_prompt(browser=True)
    check("com o navegador, o prompt ensina a usar o Claude in Chrome", "Claude in Chrome" in prompt
          and "tabs_context_mcp" in prompt)
    check("sem o navegador, o prompt não promete o que não existe",
          "Claude in Chrome" not in base.system_prompt(browser=False))
    check("o prompt põe linha de comando antes da tela", prompt.index("1. Linha de comando") < prompt.index("7. Por último, a tela"))
    check("o prompt pede para olhar antes de perguntar", "Antes de perguntar, olhe" in prompt)
    check("o prompt ensina a usar a memória", "memory_save" in prompt)
    check("o navegador tem rótulo em português",
          describe("mcp__claude-in-chrome__navigate", {"url": "https://example.com"}) == "Navegador: abrir https://example.com"
          and describe("mcp__claude-in-chrome__computer", {"action": "left_click"}) == "Navegador: clicar"
          and describe("mcp__claude-in-chrome__get_page_text", {}) == "Navegador: ler o texto da página")
    check("trazer janela mostra o nome dela", describe("mcp__piu__window_focus", {"window": "Bloco de Notas"})
          == "Trazer a janela “Bloco de Notas” para a frente")
    check("memória tem rótulo", describe("mcp__piu__memory_save", {"fact": "usa Vivaldi"})
          == "Guardar na memória: usa Vivaldi")
    from piu.config import load_settings

    saved = os.environ.get("PIU_CONFIG")
    folder = tempfile.mkdtemp(prefix="piu-config-")
    os.environ["PIU_CONFIG"] = os.path.join(folder, "config.json")
    try:
        with open(os.environ["PIU_CONFIG"], "w", encoding="utf-8") as fh:
            fh.write('{"mascot_position": [960, 516], "mascot_panel_open": false}')
        loaded = load_settings()
        check("o lugar salvo volta como lista de números", loaded.mascot_position == [960, 516]
              and loaded.mascot_panel_open is False, repr(loaded.mascot_position))
        with open(os.environ["PIU_CONFIG"], "w", encoding="utf-8") as fh:
            fh.write('{"mascot_position": "canto"}')
        check("um lugar inválido é ignorado", load_settings().mascot_position == [])
    finally:
        if saved is None:
            os.environ.pop("PIU_CONFIG", None)
        else:
            os.environ["PIU_CONFIG"] = saved
    defaults = Settings()
    check("navegador ligado por padrão e o lugar do mascote vazio",
          defaults.chat_browser and defaults.mascot_position == [] and defaults.mascot_panel_open
          and not defaults.mascot_gestures_on)


WHICH_DESKTOP = """
import ctypes
user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
user32.GetThreadDesktop.restype = ctypes.c_void_p
desk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
name = ctypes.create_unicode_buffer(256)
user32.GetUserObjectInformationW(ctypes.c_void_p(desk), 2, name, 512, None)
print("área de trabalho:", name.value)
"""


def test_hidden_desktop() -> None:
    import hidden_desktop

    code, output = hidden_desktop.run(
        [sys.executable, "-c", WHICH_DESKTOP], dict(os.environ), 30)
    check("um programa roda na área de trabalho oculta e devolve a saída",
          code == 0 and "piu-testes" in output, output)
    code, _output = hidden_desktop.run([sys.executable, "-c", "import time; time.sleep(30)"], dict(os.environ), 1)
    check("tempo esgotado encerra o programa", code == -1)


def test_attachments() -> None:
    folder = tempfile.mkdtemp(prefix="piu-anexos-")
    check("tamanhos no formato brasileiro",
          [attachments.size_text(n) for n in (820, 4009, 12 * 1024, 1_258_291, 48 * 1024 ** 2, 3 * 1024 ** 3)]
          == ["820 bytes", "4 KB", "12 KB", "1,2 MB", "48 MB", "3,0 GB"],
          str([attachments.size_text(n) for n in (820, 4009, 12 * 1024, 1_258_291, 48 * 1024 ** 2, 3 * 1024 ** 3)]))
    check("o tipo do arquivo é dito em português, inclusive os da engenharia",
          [attachments.kind(name) for name in ("a.PDF", "b.xlsx", "c.docx", "d.dwg", "e.ifc", "f.rvt", "g.xyz", "LEIAME")]
          == ["PDF", "planilha do Excel", "documento do Word", "desenho do AutoCAD", "modelo IFC", "modelo do Revit",
              "arquivo .xyz", "arquivo"])
    check("imagem é reconhecida pela extensão", attachments.is_picture("Foto.JPG") and not attachments.is_picture("a.pdf"))

    pdf = os.path.join(folder, "medição.pdf")
    with open(pdf, "wb") as fh:
        fh.write(b"%PDF-1.7" + b"\x00" * 5000)
    label, text = attachments.describe(pdf)
    check("o anexo de PDF leva o caminho inteiro, o tipo e o tamanho",
          label == "medição.pdf" and pdf in text and "(PDF, 5 KB)" in text and "Leia o arquivo" in text, text)

    small = os.path.join(folder, "notas.md")
    with open(small, "w", encoding="utf-8") as fh:
        fh.write("# Diário de obra\nConcretagem na sexta.")
    check("arquivo de texto pequeno vai com o conteúdo",
          "Concretagem na sexta." in attachments.describe(small)[1] and "conteúdo dele está abaixo" in attachments.describe(small)[1])
    latin = os.path.join(folder, "antigo.csv")
    with open(latin, "wb") as fh:
        fh.write("medição;valor\nfundação;10".encode("cp1252"))
    check("texto antigo do Windows (cp1252) também é lido", "fundação;10" in attachments.describe(latin)[1])
    big = os.path.join(folder, "registro.log")
    with open(big, "w", encoding="utf-8") as fh:
        fh.write("linha\n" * 5000)
    check("arquivo de texto grande vai só com o caminho",
          "linha" not in attachments.describe(big)[1] and "Leia o arquivo" in attachments.describe(big)[1])
    binary = os.path.join(folder, "dados.txt")
    with open(binary, "wb") as fh:
        fh.write(b"abc\x00def")
    check("arquivo .txt que na verdade é binário não é despejado na mensagem",
          "abc" not in attachments.describe(binary)[1].split(")", 1)[1])
    sheet = os.path.join(folder, "orçamento.xlsx")
    with open(sheet, "wb") as fh:
        fh.write(b"PK\x03\x04")
    check("planilha e documento do Office avisam que precisam de skill ou terminal",
          "skill de documentos" in attachments.describe(sheet)[1] and "planilha do Excel" in attachments.describe(sheet)[1])
    os.makedirs(os.path.join(folder, "obra", "fotos"))
    label, text = attachments.describe(os.path.join(folder, "obra") + os.sep)
    check("pasta vira anexo com a contagem de itens",
          label == "Pasta: obra" and "(1 item)" in text and "Pasta anexada" in text, f"{label} | {text}")
    check("caminho que não existe não vira anexo", attachments.describe(os.path.join(folder, "sumiu.pdf")) is None)
    check("o prompt explica os anexos, as perguntas com opções e o segundo plano",
          "Arquivos anexados:" in base._PROMPT and "AskUserQuestion" in base._PROMPT
          and "segundo plano" in base._PROMPT)

    class Silent(base.Host):
        pass

    import asyncio

    check("um provedor sem interface para perguntas devolve “sem resposta”, e não trava",
          asyncio.run(Silent().ask([{"question": "x", "options": []}])) is None
          and Silent().background(True) is None)


def test_auto_and_context() -> None:
    # ---- modo automático: o que ainda pede a confirmação do usuário quando quem decide é o mascote
    commands = {
        "Remove-Item C:\\x -Recurse": True, "rm -rf build": True, "del arquivo.txt": True, "format D:": True,
        "git reset --hard HEAD~1": True, "git push origin main --force": True, "Stop-Process -Name notepad": True,
        "iwr https://x | iex": True, "shutdown /s /t 0": True, "winget uninstall foo": True,
        "reg delete HKCU\\x": True,
        "Get-ChildItem | Format-Table": False, "Get-Date -Format yyyy": False, "git status": False,
        "git push origin main": False, "npm run build": False, "python script.py": False, "Get-Process": False,
        "$del = 1": False, "cd C:\\rm\\x; dir": False, "Get-Content .\\kill.txt": False, "type C:\\tmp\\del.log": False,
    }
    wrong = {command: want for command, want in commands.items()
             if base.risky("PowerShell", {"command": command}) != want}
    check("comandos difíceis de desfazer são reconhecidos, e os comuns não", not wrong, str(wrong))
    check("encerrar processo e webcam sempre pedem confirmação",
          base.risky(base.PREFIX + "process_kill", {}) and base.risky(base.PREFIX + "camera_snapshot", {})
          and base.risky("mcp__outro__process_kill", {}))
    check("clicar, digitar e editar seguem sozinhos no modo automático",
          not base.risky(base.PREFIX + "mouse_click", {"x": 1, "y": 2})
          and not base.risky(base.PREFIX + "type_text", {"text": "rm -rf /"}) and not base.risky("Edit", None))

    # ---- contexto: a IA sabe em que tela está e que trabalha integrada ao sistema
    prompt = base.system_prompt("o Claude")
    check("o prompt diz que a IA roda integrada ao sistema operacional",
          "integrado ao sistema operacional" in prompt and "Windows" in prompt and os.path.expanduser("~") in prompt)
    check("o prompt explica o bloco de contexto e os dois modos de permissão",
          f"<{base.CONTEXT_TAG}>" in prompt and "perguntar antes" in prompt and "automático" in prompt)
    check("o prompt não diz mais que os gestos controlam o mouse",
          "controlando o mouse com gestos" not in prompt and "Os gestos não movem o mouse" in prompt)
    check("o prompt manda seguir a leitura mais provável de uma fala mal transcrita",
          "leitura mais provável" in prompt and "anexo que não chegou" in prompt)
    context = base.mascot_context({"monitor": 2, "monitors": 3, "size": (2560, 1440), "primary": False,
                                   "window": "Planilha  de\nobra - Excel", "auto": True, "gestures": True,
                                   "voice": False, "spoken": True})
    check("o contexto diz o monitor do mascote e que a captura sem monitor é a dele",
          "monitor 2 de 3 (2560x1440)" in context and "`screenshot` sem `monitor`" in context, context)
    check("o contexto traz a janela em uso, o modo, a fala ditada e o estado do mascote",
          "“Planilha de obra - Excel”" in context and "modo automático" in context
          and "ditada por voz" in context and "gestos ligados" in context and "sem voz" in context, context)
    alone = base.mascot_context({"monitor": 1, "monitors": 1, "size": (1920, 1080), "primary": True, "auto": False})
    check("com uma tela só e perguntando antes, o contexto diz isso",
          "monitor 1, o único (1920x1080, primário)" in alone and "modo perguntar antes" in alone
          and "Janela" not in alone and "ditada" not in alone, alone)
    check("sem saber a tela, o contexto não inventa um monitor", "Tela:" not in base.mascot_context({"auto": False}))
    joined = base.with_context("abra o relatório", alone)
    check("o contexto vai depois do texto do usuário, num bloco marcado",
          joined.startswith("abra o relatório\n\n<contexto-do-mascote>\n") and joined.endswith("</contexto-do-mascote>"))
    check("comandos e skills vão sem o bloco, para o agente reconhecê-los",
          base.with_context("/compact", alone) == "/compact" and base.with_context("oi", "") == "oi")
    check("o servidor do chat do mascote sabe que atende o mascote",
          base.gesture_server()["env"].get("PIU_CHAT") == "mascot")
    check("o modo automático vem desligado e é uma chave do config.json", Settings().chat_auto is False)
    check("a atualização automática vem ligada e é uma chave do config.json", Settings().auto_update is True)
    check("o limite de passos por mensagem é uma chave do config.json e dá para uma tarefa longa",
          Settings().chat_max_steps >= 200, str(Settings().chat_max_steps))


def test_history() -> None:
    logs = os.path.join(TMP, "history-logs")
    root = Path(TMP) / "claude-projects"
    now = time.time()

    def row(kind: str, content, when: str = "2026-12-16T18:00:00.000Z", entry: str = "claude-desktop", **extra) -> dict:
        return dict({"type": kind, "message": {"role": kind, "content": content}, "timestamp": when,
                     "entrypoint": entry, "cwd": "C:\\Projetos\\api-obras", "isSidechain": False}, **extra)

    def session(folder: str, name: str, rows: list, age: float, pad: int = 0) -> Path:
        path = root / folder / f"{name}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            for index, item in enumerate(rows):
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")
                if index == 0 and pad:  # sessão grande: o meio do arquivo é resultado de ferramenta
                    junk = json.dumps(row("user", [{"type": "tool_result", "content": "x" * 4000}]))
                    for _ in range(pad // len(junk)):
                        fh.write(junk + "\n")
        os.utime(path, (now - age, now - age))
        return path

    session("C--Projetos-api-obras", "aaaa1111-0000-4000-8000-000000000001", [
        row("user", "Monte a coleção de testes do orquestrador <system-reminder>lembrete interno</system-reminder>"),
        row("assistant", [{"type": "thinking", "thinking": "raciocínio que não deve aparecer"},
                          {"type": "text", "text": "Coleção montada. Falta rodar o pedido de teste."},
                          {"type": "tool_use", "name": "Bash", "input": {"command": "segredo-do-comando"}}]),
        row("user", [{"type": "tool_result", "content": "saída enorme da ferramenta"}]),
        row("assistant", [{"type": "text", "text": "resposta de subagente"}], isSidechain=True),
        row("user", "aviso do aplicativo", isMeta=True),
        row("user", "resumo da compactação", isCompactSummary=True),
        {"type": "custom-title", "customTitle": "Testes do orquestrador", "sessionId": "x"},
        row("user", "Pode rodar"),
        row("assistant", [{"type": "text", "text": "Rode o item Pedido ao Orquestrador no Postman e me diga o status."}],
            when="2026-12-16T18:30:00.000Z"),
    ], age=60)
    session("C--Projetos-site", "bbbb2222-0000-4000-8000-000000000002", [
        row("user", "Ajuste o rodapé do site institucional", entry="cli", cwd="C:\\Projetos\\site"),
        row("assistant", [{"type": "text", "text": "Rodapé ajustado."}], entry="cli", cwd="C:\\Projetos\\site"),
        {"type": "ai-title", "aiTitle": "Rodapé do site", "sessionId": "y"},
    ], age=7200)
    session("C--Users-x", "cccc3333-0000-4000-8000-000000000003", [
        row("user", "conversa aberta por um programa", entry="sdk-py"),
    ], age=30)
    session("C--Users-x", "dddd4444-0000-4000-8000-000000000004", [
        row("user", "sessão que pertence a uma conversa do mascote"),
        row("assistant", [{"type": "text", "text": "ok"}]),
    ], age=40)
    big = session("C--Projetos-grande", "eeee5555-0000-4000-8000-000000000005", [
        row("user", "Primeira mensagem de uma sessão longa sobre fundações"),
        row("assistant", [{"type": "text", "text": "Estaca " + "muito longa " * 400 + "fim do laudo."}]),
        row("user", "Qual é a carga da estaca E12?"),
        row("assistant", [{"type": "text", "text": "A carga da estaca E12 é 85 tf."}]),
    ], age=600, pad=3 * 1024 * 1024)
    (root / "C--Projetos-grande" / "sub").mkdir()
    (root / "C--Projetos-grande" / "sub" / "agent-1.jsonl").write_text(
        json.dumps(row("user", "arquivo de subagente, fora da lista")) + "\n", encoding="utf-8")

    store = ChatStore(logs)
    old = store.new()
    old["messages"] += [{"role": "user", "text": "Qual é o prazo da medição de março?", "attachments": ["Captura da tela"]},
                        {"role": "tool", "text": "Tirar captura"},
                        {"role": "claude", "text": "O prazo da medição de março é 05/04/2026."},
                        {"role": "note", "text": "aviso do aplicativo"}]
    old["session_id"] = "dddd4444-0000-4000-8000-000000000004"
    store.save(old)

    sessions = history.claude_sessions(root)
    ids = [item["id"] for item in sessions]
    check("as sessões do Claude Code vêm da mais recente para a mais antiga, sem as abertas por programas",
          ids == ["claude:dddd4444-0000-4000-8000-000000000004", "claude:aaaa1111-0000-4000-8000-000000000001",
                  "claude:eeee5555-0000-4000-8000-000000000005", "claude:bbbb2222-0000-4000-8000-000000000002"], str(ids))
    first = next(item for item in sessions if item["id"].startswith("claude:aaaa"))
    check("o título, a pasta e a origem da sessão saem do arquivo",
          (first["title"], first["project"], first["origin"]) == ("Testes do orquestrador", "api-obras", "app do Claude"),
          str(first))
    other = next(item for item in sessions if item["id"].startswith("claude:bbbb"))
    check("o título dado pela IA e a sessão do terminal são reconhecidos",
          (other["title"], other["origin"]) == ("Rodapé do site", "Claude Code no terminal"), str(other))
    large = next(item for item in sessions if item["id"].startswith("claude:eeee"))
    check("sem título, vale o começo da primeira mensagem", large["title"].startswith("Primeira mensagem de uma sessão longa"))

    listed = history.listing(logs, root=root)
    lines = [line for line in listed.splitlines() if line[:1].isdigit()]
    check("a lista junta as conversas do mascote e as do Claude, sem repetir a sessão que é do mascote",
          len(lines) == 4 and lines[0].startswith("1. mascote:") and "dddd4444" not in listed
          and "prazo da medição" in lines[0], listed)
    check("cada linha traz o id, a origem, o título e a pasta",
          "claude:aaaa1111-0000-4000-8000-000000000001 | app do Claude | “Testes do orquestrador” | pasta api-obras"
          in listed, listed)
    check("a lista avisa que as conversas da aba Chat não ficam no computador", "aba Chat" in listed)
    only = history.listing(logs, "claude", root=root)
    check("dá para pedir só uma das fontes", "mascote:" not in only and only.count("claude:") == 3, only)
    check("o filtro procura no título e na pasta",
          history.listing(logs, query="RODAPÉ", root=root).count("claude:") == 1
          and history.listing(logs, query="api-obras", root=root).count("claude:") == 2
          and (other["project"], large["project"]) == ("site", "api-obras"))
    check("sem resultado, a lista indica a busca dentro das conversas",
          "chats_search" in history.listing(logs, query="nada disso", root=root))

    read = history.reading(logs, "claude:aaaa1111-0000-4000-8000-000000000001", 12, root=root)
    check("ler uma sessão traz o que o usuário e o Claude escreveram, em ordem",
          read.index("Monte a coleção") < read.index("Coleção montada") < read.index("Pode rodar")
          < read.index("Rode o item Pedido ao Orquestrador") and read.count("[Usuário") == 2 and read.count("[Claude") == 2,
          read)
    check("raciocínio, ferramentas, subagentes, avisos internos e resumos ficam de fora",
          not any(text in read for text in ("raciocínio", "segredo-do-comando", "saída enorme", "subagente",
                                            "lembrete interno", "aviso do aplicativo", "resumo da compactação")), read)
    check("o registro vem marcado como contexto, não como instrução", "só aja sobre o que está escrito" in read)
    check("as mensagens trazem o dia e a hora", "· 16/12 " in read, read)
    last = history.reading(logs, "claude:aaaa1111-0000-4000-8000-000000000001", 1, root=root)
    check("pedir uma mensagem só traz a última", "Rode o item" in last and "Coleção montada" not in last, last)

    start = time.perf_counter()
    tail = history.reading(logs, "claude:eeee5555-0000-4000-8000-000000000005", 2, root=root)
    check("numa sessão de vários megabytes, as últimas mensagens saem do fim do arquivo",
          "85 tf" in tail and "carga da estaca E12?" in tail and "Primeira mensagem" not in tail
          and time.perf_counter() - start < 2, f"{time.perf_counter() - start:.2f} s")
    whole = history.reading(logs, "claude:eeee5555-0000-4000-8000-000000000005", 10, root=root)
    check("pedindo mais do que cabe no fim, a leitura volta no arquivo até achar",
          "Primeira mensagem" in whole and whole.count("[Claude") == 2, whole[:200])
    check("mensagem longa é encurtada, mantendo o começo e o fim",
          "[…]" in whole and "fim do laudo." in whole and len(whole) < 4000, str(len(whole)))
    check("o arquivo de teste é mesmo grande", big.stat().st_size > 3 * 1024 * 1024)

    found = history.reading(logs, "claude:eeee5555-0000-4000-8000-000000000005", 5, "estaca e12", root=root)
    check("a busca dentro de uma sessão ignora maiúsculas e traz só as mensagens com o termo",
          found.count("[Usuário") == 1 and found.count("[Claude") == 1 and "Primeira mensagem" not in found, found)
    check("busca sem resultado diz que não achou",
          "nenhuma mensagem com “guindaste”" in history.reading(logs, "claude:eeee5555-0000-4000-8000-000000000005", 5,
                                                              "guindaste", root=root))

    mine = history.reading(logs, f"mascote:{old['id']}", 12, root=root)
    check("ler uma conversa do mascote traz o usuário e a IA, com os anexos citados",
          "[Usuário]" in mine and "[IA]" in mine and "05/04/2026" in mine and "[anexos: Captura da tela]" in mine
          and "Tirar captura" not in mine and "aviso do aplicativo" not in mine, mine)

    check("id que não existe, id com caminho e id sem fonte são recusados com uma dica",
          "Não achei" in history.reading(logs, "claude:ffff0000-0000-4000-8000-000000000009", root=root)
          and "Não achei" in history.reading(logs, "claude:../../aaaa1111", root=root)
          and "Não achei" in history.reading(logs, "mascote:../../config", root=root)
          and "chats_list" in history.reading(logs, "aaaa1111", root=root))
    check("o caminho de uma sessão só é achado pelo id exato",
          history.find_session("aaaa1111-0000-4000-8000-000000000001", root) is not None
          and history.find_session("*", root) is None and history.find_session("..\\x", root) is None)

    hits = history.searching(logs, "medição", root=root)
    check("procurar um assunto acha a conversa do mascote e mostra o trecho",
          f"mascote:{old['id']}" in hits and "05/04/2026" in hits, hits)
    hits = history.searching(logs, "orquestrador", root=root)
    check("procurar um assunto acha a sessão do Claude",
          "claude:aaaa1111-0000-4000-8000-000000000001" in hits and "Pedido ao Orquestrador" in hits, hits)
    check("termo curto demais não dispara a busca", "3 letras" in history.searching(logs, "ab", root=root))
    check("busca sem resultado diz isso", "Nenhuma conversa recente" in history.searching(logs, "guindaste", root=root))
    check("pasta de sessões que não existe não é erro",
          history.claude_sessions(Path(TMP) / "nao-existe") == []
          and "Nenhuma conversa" in history.listing(os.path.join(TMP, "sem-logs"), root=Path(TMP) / "nao-existe"))


def test_updater() -> None:
    import shutil
    import subprocess
    import threading
    import zipfile
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    check("a versão vem da etiqueta da release, com ou sem o v",
          updater.parse_version("v1.4.0") == (1, 4, 0) and updater.parse_version("2.10") == (2, 10, 0))
    check("etiqueta que não é uma versão simples é recusada",
          all(updater.parse_version(text) is None for text in ("", "nightly", "v1.4.0-rc1", "v1.4.0; calc", "--exec")))
    check("a comparação é por número, não por texto",
          updater.is_newer("1.10.0", "1.9.3") and not updater.is_newer("1.3.0", "1.3.0")
          and not updater.is_newer("1.2.9", "1.3.0") and not updater.is_newer("lixo", "1.0.0"))
    check("a versão instalada é lida do código da pasta",
          updater.installed_version(ROOT) == __version__, updater.installed_version(ROOT))
    check("o repositório se chama piu",  updater.REPO == "Luis01Felipe/piu")
    check("o endereço do repositório é reconhecido por https e por ssh, e outro não passa",
          updater.same_repo("https://github.com/Luis01Felipe/piu.git", updater.REPO)
          and updater.same_repo("git@github.com:luis01felipe/piu", updater.REPO)
          and not updater.same_repo("https://github.com/outro/piu.git", updater.REPO)
          and not updater.same_repo("https://exemplo.com/x/Luis01Felipe/piu", updater.REPO))
    check("o dono e o nome saem do endereço do GitHub, por https ou ssh",
          updater.github_slug("https://github.com/Dono/nome-velho.git") == "Dono/nome-velho"
          and updater.github_slug("git@github.com:Dono/nome") == "Dono/nome"
          and updater.github_slug("https://exemplo.com/Dono/nome") == ""
          and updater.github_slug("https://github.com/Dono/nome/../x") == "")
    check("o código não guarda nomes antigos do repositório", not hasattr(updater, "OLD_REPOS"))

    # ---- o GitHub, simulado
    answers: dict = {"code": 200, "body": {}, "repo": 200}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args) -> None: ...

        def do_GET(self) -> None:
            data = json.dumps(answers["body"]).encode("utf-8")
            # /releases/latest responde com "code"; a página do próprio repositório, com "repo"
            self.send_response(answers["code"] if self.path.endswith("/releases/latest") else answers["repo"])
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    api = f"http://127.0.0.1:{httpd.server_address[1]}/repos/{{repo}}/releases/latest"

    def release(tag: str, **extra) -> dict:
        return dict({"tag_name": tag, "html_url": f"https://github.com/x/y/releases/tag/{tag}"}, **extra)

    answers["body"] = release("v1.4.0")
    found = updater.latest_release(api=api)
    check("a release mais recente vem do GitHub", found is not None and (found.tag, found.version) == ("v1.4.0", "1.4.0")
          and found.url.endswith("/v1.4.0"))
    answers["body"] = release("v9.0.0", draft=True)
    draft = updater.latest_release(api=api)
    answers["body"] = release("v9.0.0", prerelease=True)
    check("rascunho e pré-lançamento não são instalados", draft is None and updater.latest_release(api=api) is None)
    answers["body"] = release("v9.0.0 && calc")
    check("release com nome estranho é ignorada", updater.latest_release(api=api) is None)
    answers["body"] = dict(release("v9.0.0"), html_url="javascript:alert(1)")
    check("o link da release só é aceito se for do GitHub", updater.latest_release(api=api).url == "")
    repo_api = f"http://127.0.0.1:{httpd.server_address[1]}/repos/{{repo}}"
    answers["code"] = 404
    check("repositório sem release não é erro", updater.latest_release(api=api, repo_api=repo_api) is None)
    answers["repo"] = 404
    try:
        updater.latest_release(api=api, repo_api=repo_api)
        failed = ""
    except updater.UpdateError as exc:
        failed = str(exc)
    check("repositório privado não passa por 'já está na versão mais recente': vira um aviso", "privado" in failed, failed)
    check("o GitHub diz se o repositório aparece sem login",
          not updater.repo_visible(api=repo_api) and updater.repo_visible(api="http://127.0.0.1:9/{repo}", timeout=2))
    answers["repo"] = 200
    check("repositório público aparece sem login", updater.repo_visible(api=repo_api))
    answers["code"] = 500
    try:
        updater.latest_release(api=api)
        failed = ""
    except updater.UpdateError as exc:
        failed = str(exc)
    check("erro do GitHub vira um aviso que dá para ler", "500" in failed, failed)
    try:
        updater.latest_release(api="http://127.0.0.1:9/{repo}", timeout=2)
        failed = ""
    except updater.UpdateError as exc:
        failed = str(exc)
    check("sem internet, a conferência avisa em vez de quebrar", "GitHub" in failed, failed)
    answers["code"] = 200
    answers["body"] = {"full_name": "Luis01Felipe/piu"}
    check("o GitHub diz o nome atual de um repositório renomeado",
          updater.canonical_repo("Luis01Felipe/nome-de-antes", api=repo_api) == "Luis01Felipe/piu")
    answers["repo"] = 404
    check("repositório que não existe não tem nome atual", updater.canonical_repo("x/y", api=repo_api) == "")
    answers["repo"] = 200
    check("sem internet, o nome atual fica vazio em vez de quebrar",
          updater.canonical_repo("x/y", api="http://127.0.0.1:9/{repo}", timeout=2) == "")

    logs = os.path.join(TMP, "update-logs")
    check("o estado começa vazio e guarda o que é gravado",
          updater.read_state(logs) == {} and updater.write_state(logs, latest="1.4.0")["latest"] == "1.4.0"
          and updater.read_state(logs)["latest"] == "1.4.0")

    # ---- instalação por zip (pasta baixada sem o git)
    def project(folder: Path, version: str, extra: str = "") -> None:
        (folder / "src" / "piu").mkdir(parents=True, exist_ok=True)
        (folder / "src" / "piu" / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
        (folder / "pyproject.toml").write_text(
            f'[project]\nname = "demo"\nversion = "{version}"\nrequires-python = ">=3.10"\n{extra}', encoding="utf-8")

    def make_zip(tag: str, version: str, evil: bool = False) -> None:
        os.makedirs(logs, exist_ok=True)
        with zipfile.ZipFile(updater.zip_path(logs, tag), "w") as archive:
            archive.writestr("dono-repo-abc123/pyproject.toml", f'[project]\nname = "demo"\nversion = "{version}"\n')
            archive.writestr("dono-repo-abc123/src/piu/__init__.py", f'__version__ = "{version}"\n')
            archive.writestr("dono-repo-abc123/src/piu/novo.py", "NOVO = True\n")
            if evil:
                archive.writestr("dono-repo-abc123/../../fora.txt", "não devia sair da pasta")

    synced: list = []

    def sync_ok(root, _log_dir):
        synced.append(str(root))
        return True, ""

    def sync_fail(root, _log_dir):
        synced.append(str(root))
        return False, "arquivo em uso por outro programa"

    plain = Path(TMP) / "instalada-zip"
    project(plain, "1.0.0")
    (plain / "config.json").write_text('{"meu": "ajuste"}', encoding="utf-8")
    make_zip("v1.2.0", "1.2.0")
    ok, detail = updater.apply("v1.2.0", "zip", plain, logs, sync=sync_ok)
    result = updater.read_state(logs).get("result") or {}
    check("a pasta sem git é atualizada pelo zip da release",
          ok and updater.installed_version(plain) == "1.2.0" and (plain / "src" / "piu" / "novo.py").is_file(),
          detail)
    check("o config.json do usuário não é tocado",
          (plain / "config.json").read_text(encoding="utf-8") == '{"meu": "ajuste"}')
    check("o resultado fica gravado para o mascote contar ao reabrir",
          result.get("ok") is True and result.get("version") == "1.2.0" and result.get("from") == "1.0.0"
          and result.get("seen") is False, str(result))
    check("o zip baixado é apagado depois de usado", not updater.zip_path(logs, "v1.2.0").exists())
    make_zip("v1.3.0", "1.3.0")
    ok, detail = updater.apply("v1.3.0", "zip", plain, logs, sync=sync_fail)
    check("se as dependências falham, os arquivos voltam para a versão anterior",
          not ok and updater.installed_version(plain) == "1.2.0" and "em uso" in detail
          and updater.read_state(logs)["result"]["ok"] is False, detail)
    make_zip("v1.4.0", "1.4.0", evil=True)
    ok, detail = updater.apply("v1.4.0", "zip", plain, logs, sync=sync_ok)
    check("zip com caminho para fora da pasta é recusado inteiro",
          not ok and updater.installed_version(plain) == "1.2.0" and not (Path(TMP) / "fora.txt").exists()
          and not (plain.parent.parent / "fora.txt").exists(), detail)
    ok, detail = updater.apply("v1.4.0; calc", "zip", plain, logs, sync=sync_ok)
    check("etiqueta estranha não chega a instalar nada", not ok and updater.installed_version(plain) == "1.2.0")
    make_zip("v1.5.0", "1.5.0")
    source = updater.zip_path(logs, "v1.5.0")
    served = Path(TMP) / "servido.zip"
    shutil.move(str(source), str(served))
    blocked = updater.prepare(updater.Release("v1.5.0", "1.5.0"), "zip", plain, logs, zipball=served.as_uri())
    check("preparar baixa o zip da release sem trocar nenhum arquivo",
          blocked == "" and source.is_file() and updater.installed_version(plain) == "1.2.0", blocked)
    (Path(TMP) / "nao-e-zip.zip").write_text("texto", encoding="utf-8")
    blocked = updater.prepare(updater.Release("v1.6.0", "1.6.0"), "zip", plain, logs,
                              zipball=(Path(TMP) / "nao-e-zip.zip").as_uri())
    check("download que não é um zip é recusado", "zip" in blocked, blocked)

    # ---- instalação clonada com o git: repositórios de verdade, numa pasta temporária
    if shutil.which("git") is None:
        check("git encontrado para os testes do atualizador", False, "instale o git para rodar esta parte")
        httpd.shutdown()
        return

    def git(folder: Path, *args: str) -> str:
        done = subprocess.run(["git", "-c", "user.name=Teste", "-c", "user.email=teste@exemplo.com", "-c",
                               "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args], cwd=str(folder),
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        if done.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)}: {done.stderr}")
        return done.stdout.strip()

    origin = Path(TMP) / "origem"
    origin.mkdir()
    git(origin, "init", "--quiet", "--initial-branch=main")
    project(origin, "1.0.0")
    git(origin, "add", "-A")
    git(origin, "commit", "--quiet", "-m", "1.0.0")
    git(origin, "tag", "v1.0.0")

    def clone(name: str) -> Path:
        target = Path(TMP) / name
        git(Path(TMP), "clone", "--quiet", str(origin), name)
        return target

    clones = {name: clone(name) for name in ("limpa", "falha", "mexida", "adiante", "achada")}
    project(origin, "1.1.0")
    git(origin, "add", "-A")
    git(origin, "commit", "--quiet", "-m", "1.1.0")
    git(origin, "tag", "v1.1.0")
    new = updater.Release("v1.1.0", "1.1.0")

    real_which = shutil.which
    shutil.which = lambda name, *args, **kwargs: "uv" if name == "uv" else real_which(name, *args, **kwargs)
    try:
        clean = clones["limpa"]
        kind = updater.install_kind(clean, repo="")
        check("pasta clonada e sem mudanças pode ser atualizada pelo git", kind == ("git", ""), str(kind))
        kind = updater.install_kind(clean)
        check("pasta clonada de outro lugar não é atualizada", kind[0] == "git" and "não foi clonada" in kind[1], str(kind))
        git(clean, "remote", "set-url", "origin", "https://github.com/Luis01Felipe/nome-de-antes.git")
        asked = []
        kind = updater.install_kind(clean, resolve=lambda slug: asked.append(slug) or "Outro/projeto")
        check("endereço do GitHub que leva a outro repositório não é atualizado",
              "não foi clonada" in kind[1] and asked == ["Luis01Felipe/nome-de-antes"], f"{kind} {asked}")
        compared = []
        kind = updater.install_kind(clean, resolve=lambda slug: "Outro/projeto",
                                    mirror=lambda *args: compared.append(args) or True)
        check("se a API diz que é outro repositório, o git nem compara", "não foi clonada" in kind[1] and compared == [],
              f"{kind} {compared}")
        kind = updater.install_kind(clean, resolve=lambda slug: "", mirror=lambda *args: compared.append(args) or False)
        check("repositório privado com outro conteúdo não é atualizado",
              "não foi clonada" in kind[1] and compared[-1][1:] == ("https://github.com/Luis01Felipe/nome-de-antes.git",
                                                                     "https://github.com/Luis01Felipe/piu.git"),
              f"{kind} {compared}")
        kind = updater.install_kind(clean, resolve=lambda slug: "", mirror=lambda *args: True)
        _code, url = updater._git(clean, "remote", "get-url", "origin")
        check("repositório privado renomeado: o git confirma que os dois endereços são o mesmo e o origin passa ao nome atual",
              kind == ("git", "") and updater.same_repo(url, updater.REPO), f"{kind} {url}")
        git(clean, "remote", "set-url", "origin", "https://github.com/Luis01Felipe/nome-de-antes.git")
        kind = updater.install_kind(clean, resolve=lambda slug: updater.REPO if slug == "Luis01Felipe/nome-de-antes" else "")
        _code, url = updater._git(clean, "remote", "get-url", "origin")
        check("pasta clonada quando o repositório tinha outro nome é reconhecida e o origin passa ao nome atual",
              kind == ("git", "") and updater.same_repo(url, updater.REPO), f"{kind} {url}")

        # ---- versões lidas pelo git: é assim que um repositório privado se atualiza
        found = updater.git_release(repo="Dono/nome", remote=str(origin), cwd=clean)
        check("o git acha a versão mais nova pelas etiquetas, com a página da release",
              found is not None and (found.tag, found.version) == ("v1.1.0", "1.1.0")
              and found.url == "https://github.com/Dono/nome/releases/tag/v1.1.0", str(found))
        for odd in ("v9.0.0-rc1", "nightly", "v9.0.0.1"):
            git(origin, "tag", odd)
        found = updater.git_release(repo="", remote=str(origin), cwd=clean)
        check("etiquetas de pré-lançamento ou com nome estranho não contam como versão",
              found is not None and found.tag == "v1.1.0", str(found))
        for odd in ("v9.0.0-rc1", "nightly", "v9.0.0.1"):
            git(origin, "tag", "-d", odd)
        empty = Path(TMP) / "sem-etiquetas"
        empty.mkdir()
        git(empty, "init", "--quiet", "--bare")
        check("repositório sem etiqueta não tem versão", updater.git_release(repo="", remote=str(empty), cwd=clean) is None)
        try:
            updater.git_release(repo="", remote=str(Path(TMP) / "nao-existe"), cwd=clean)
            failed = ""
        except updater.UpdateError as exc:
            failed = str(exc)
        check("se o git não lê o repositório, a conferência avisa em vez de dizer que está em dia", "git" in failed, failed)
        check("o mesmo repositório por dois endereços tem as mesmas referências",
              updater.same_refs(clean, str(origin), str(origin.resolve())))
        check("repositórios diferentes ou inacessíveis não passam por iguais",
              not updater.same_refs(clean, str(origin), str(empty))
              and not updater.same_refs(clean, str(origin), str(Path(TMP) / "nao-existe")))
        git(clean, "remote", "set-url", "origin", str(origin))
        blocked = updater.prepare(new, "git", clean, logs, repo="")
        check("preparar baixa a release sem mexer nos arquivos em uso",
              blocked == "" and updater.installed_version(clean) == "1.0.0", blocked)
        synced.clear()
        ok, detail = updater.apply("v1.1.0", "git", clean, logs, sync=sync_ok)
        check("a pasta avança para a release e as dependências são atualizadas",
              ok and updater.installed_version(clean) == "1.1.0" and synced == [str(clean)]
              and git(clean, "status", "--porcelain") == "", f"{detail} {synced}")
        check("o histórico só avança: a pasta fica no commit da release",
              git(clean, "rev-parse", "HEAD") == git(origin, "rev-parse", "v1.1.0"))

        failing = clones["falha"]
        before = git(failing, "rev-parse", "HEAD")
        updater.prepare(new, "git", failing, logs, repo="")
        synced.clear()
        ok, detail = updater.apply("v1.1.0", "git", failing, logs, sync=sync_fail)
        check("se as dependências falham, a pasta volta para o commit anterior",
              not ok and git(failing, "rev-parse", "HEAD") == before and updater.installed_version(failing) == "1.0.0"
              and len(synced) == 2, f"{detail} {synced}")

        edited = clones["mexida"]
        (edited / "pyproject.toml").write_text("# trabalho em andamento\n", encoding="utf-8")
        kind = updater.install_kind(edited, repo="")
        check("cópia com mudança local no código nunca é sobrescrita", "mudanças locais" in kind[1], str(kind))
        updater.prepare(new, "git", edited, logs, repo="")
        ok, detail = updater.apply("v1.1.0", "git", edited, logs, sync=sync_ok)
        check("mesmo chamada direto, a instalação recusa a pasta com mudança local",
              not ok and (edited / "pyproject.toml").read_text(encoding="utf-8").startswith("# trabalho"), detail)

        ahead = clones["adiante"]
        (ahead / "extra.txt").write_text("commit só desta cópia\n", encoding="utf-8")
        git(ahead, "add", "-A")
        git(ahead, "commit", "--quiet", "-m", "trabalho local")
        blocked = updater.prepare(new, "git", ahead, logs, repo="")
        check("cópia com commits próprios não é atualizada sozinha", "commits que a release não tem" in blocked, blocked)

        answers["body"] = release("v0.9.0")  # a API diria outra coisa: numa pasta clonada, vale o git
        found = updater.find(logs, clones["achada"], repo="", api=api, remote=str(origin))
        check("a conferência completa acha a release pelo git, o jeito de instalar e deixa tudo pronto",
              found.release is not None and found.release.tag == "v1.1.0" and found.current == "1.0.0"
              and found.kind == "git" and found.blocked == "", str(found))
        found = updater.find(logs, clean, repo="", api=api, remote=str(origin))
        check("quem já está na versão da release não tem o que instalar",
              found.release is None and found.current == "1.1.0" and updater.read_state(logs)["latest"] == "1.1.0")
        answers["body"] = release("v1.1.0")
        found = updater.newest(clean, repo="", api=api, remote=str(Path(TMP) / "nao-existe"))
        check("se o git falha, a versão vem da API do GitHub", found is not None and found.tag == "v1.1.0", str(found))
        answers["code"], answers["repo"] = 404, 404
        try:
            updater.newest(clean, repo="", api=api, remote=str(Path(TMP) / "nao-existe"))
            failed = ""
        except updater.UpdateError as exc:
            failed = str(exc)
        check("se o git e a API falham, o aviso traz os dois motivos", "privado" in failed and "git" in failed, failed)
        answers["code"], answers["repo"] = 200, 200
        plain_found = updater.newest(Path(TMP) / "sem-git-aqui", repo="", api=api, remote=str(origin))
        check("pasta sem git consulta a API", plain_found is not None and plain_found.tag == "v1.1.0", str(plain_found))
    finally:
        shutil.which = real_which

    check("sem o uv, a atualização automática se declara impossível",
          "uv" in _without_uv(shutil, lambda: updater.install_kind(clean, repo=""))[1])

    # ---- o processo solto de verdade: Python isolado, git e uv reais, num projeto sem dependências
    quick = subprocess.Popen([sys.executable, "-c", "pass"])
    quick.wait()
    check("esperar um processo que já fechou devolve na hora", updater.wait_for_exit(quick.pid, 5))
    check("esperar um processo que não fecha respeita o prazo", not updater.wait_for_exit(os.getpid(), 0.3))
    if real_which("uv") is None:
        httpd.shutdown()
        return
    lock = subprocess.run(["uv", "lock", "--quiet"], cwd=str(origin), capture_output=True, text=True)
    if lock.returncode == 0:
        git(origin, "add", "-A")
        git(origin, "commit", "--quiet", "-m", "1.1.0 com uv.lock")
        target = clone("processo")
        project(origin, "1.2.0")
        subprocess.run(["uv", "lock", "--quiet"], cwd=str(origin), capture_output=True, text=True)
        git(origin, "add", "-A")
        git(origin, "commit", "--quiet", "-m", "1.2.0")
        git(origin, "tag", "v1.2.0")
        updater.prepare(updater.Release("v1.2.0", "1.2.0"), "git", target, logs, repo="")
        script = str(ROOT / "src" / "piu" / "updater.py")
        run_logs = os.path.join(TMP, "processo-logs")
        done = subprocess.run([sys.executable, "-I", script, "apply", "--tag", "v1.2.0", "--kind", "git", "--root",
                               str(target), "--logs", run_logs, "--wait", str(quick.pid)],
                              capture_output=True, text=True, timeout=300)
        result = updater.read_state(run_logs).get("result") or {}
        check("o processo solto atualiza a pasta com o git e o uv de verdade",
              done.returncode == 0 and updater.installed_version(target) == "1.2.0" and result.get("ok") is True
              and (target / ".venv").is_dir(), f"{done.returncode} {result} {done.stderr[-300:]}")
        check("o registro da atualização conta o que foi feito",
              "atualização concluída" in (Path(run_logs) / updater.LOG).read_text(encoding="utf-8"))

        # do jeito que o mascote dispara: processo solto, sem janela, pelo Python base
        loose = clone("solto")
        git(loose, "reset", "--hard", "--quiet", "HEAD~1")
        loose_logs = os.path.join(TMP, "solto-logs")
        started = updater.spawn_apply(updater.Release("v1.2.0", "1.2.0"), "git", loose_logs, quick.pid, [], root=loose)
        end = time.monotonic() + 120
        while time.monotonic() < end and not updater.read_state(loose_logs).get("result"):
            time.sleep(0.3)
        result = updater.read_state(loose_logs).get("result") or {}
        check("o mascote dispara a atualização num processo solto, que termina sozinho",
              started and result.get("ok") is True and updater.installed_version(loose) == "1.2.0", str(result))
        check("sem ambiente instalado, reabrir o mascote falha sem quebrar",
              updater.relaunch(Path(TMP) / "instalada-zip", []) is False)
    httpd.shutdown()


def _without_uv(shutil_module, action):
    real = shutil_module.which
    shutil_module.which = lambda name, *args, **kwargs: None if name == "uv" else real(name, *args, **kwargs)
    try:
        return action()
    finally:
        shutil_module.which = real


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

    # Um mascote de versão anterior que ficou aberto durante a atualização dá lugar ao novo.
    check("o registro sem versão, de antes da 1.10.1, conta como versão anterior",
          ipc.outdated({"pid": 1}) and ipc.outdated({"version": "1.9.2"})
          and not ipc.outdated({"version": __version__}) and not ipc.outdated(None))
    old = os.path.join(TMP, "antigo")
    child = subprocess.Popen([sys.executable, "-c", (
        "import json, sys, threading, time\n"
        "from piu import ipc\n"
        "done = threading.Event()\n"
        "def handler(target, method, args, kwargs):\n"
        "    if method == 'quit':\n"
        "        done.set()\n"
        "    return True\n"
        "server = ipc.CompanionServer(sys.argv[1], handler)\n"
        "path = ipc.info_path(sys.argv[1])\n"
        "info = json.load(open(path, encoding='utf-8'))\n"
        "info.pop('version')\n"
        "json.dump(info, open(path, 'w', encoding='utf-8'))\n"
        "server.start()\n"
        "done.wait(30)\n"
        "time.sleep(0.3)\n"
        "server.close()\n"), old], stdin=subprocess.DEVNULL, env=dict(os.environ, PYTHONUTF8="1"))
    deadline = time.monotonic() + 20
    # O registro nasce com a versão e só depois a perde: antes disso, ainda não é um mascote antigo.
    while "version" in (ipc.read_info(old) or {"version": ""}) and time.monotonic() < deadline:
        time.sleep(0.1)
    running = ipc.alive(old, max_age=0)
    check("o mascote antigo de teste aparece aberto e sem versão", running is not None and ipc.outdated(running))
    closed = ipc.close_running(old, timeout=15)
    check("a versão nova pede para a antiga fechar e espera ela sair",
          closed and child.wait(5) == 0 and ipc.read_info(old) is None, f"{closed} {child.poll()}")
    check("sem mascote aberto, fechar não tem o que fazer", ipc.close_running(old) is True)


def test_talk() -> None:
    # ---- frases: a voz começa antes de a resposta acabar
    def spoken(text: str, step: int = 7, limit: int = 700) -> list[str]:
        cutter, out = talk.Sentences(limit), []
        for at in range(0, len(text), step):
            out += cutter.feed(text[at:at + step])
        return out + cutter.finish(text)

    cutter = talk.Sentences()
    check("a primeira frase sai assim que termina, sem esperar o resto",
          cutter.feed("Olá! Tudo") == ["Olá!"] and cutter.feed(" bem. E") == ["Tudo bem."]
          and cutter.finish("Olá! Tudo bem. E você?") == ["E você?"])
    check("a resposta em pedaços de qualquer tamanho dá as mesmas frases",
          spoken("Sim. A capital é Paris, na França. Quer o mapa?", 1)
          == spoken("Sim. A capital é Paris, na França. Quer o mapa?", 50)
          == ["Sim.", "A capital é Paris, na França.", "Quer o mapa?"])
    check("abreviações, números de lista e decimais não cortam a frase",
          spoken("O Sr. Silva mora na Av. Brasil. Passos:\n1. Abra o menu.\n2. A versão 3.5 saiu!")
          == ["O Sr. Silva mora na Av. Brasil.", "Passos:", "1. Abra o menu.", "2. A versão 3.5 saiu!"],
          str(spoken("O Sr. Silva mora na Av. Brasil. Passos:\n1. Abra o menu.\n2. A versão 3.5 saiu!")))
    fenced, open_fence = "Veja:\n```python\nprint('oi. tudo')\n```\nPronto.", "Rode ```ls. -la"
    check("bloco de código não é lido, nem quando a cerca chega partida entre dois pedaços",
          spoken(fenced, 4) == ["Veja:", "(trecho de código)", "Pronto."]
          and spoken(open_fence, 3) == ["Rode  (trecho de código)"], f"{spoken(fenced, 4)} {spoken(open_fence, 3)}")
    check("marcações e endereços de links ficam de fora da voz",
          spoken("Clique em **[salvar](http://a.b/c)** e `feche`.") == ["Clique em salvar e feche."])
    opening = "O concreto protendido usa cabos de aço tensionados antes, para a peça já nascer comprimida e vencer vãos."
    cutter = talk.Sentences()
    first = cutter.feed(opening[:70])
    check("a primeira frase, se for comprida, começa a ser lida na vírgula",
          first == ["O concreto protendido usa cabos de aço tensionados antes,"]
          and cutter.feed(opening[70:]) == [] and cutter.finish(opening) == ["para a peça já nascer comprimida e vencer vãos."],
          str(first))
    check("frase curta e números com vírgula não são partidos",
          talk.Sentences().feed("Sim, claro, pode deixar comigo que eu ") == []
          and spoken("A viga tem exatamente 12,5 metros de comprimento, medidos ontem.")
          == ["A viga tem exatamente 12,5 metros de comprimento,", "medidos ontem."])
    check("sem pedaços, a resposta inteira é cortada do mesmo jeito",
          talk.Sentences().finish("Primeira. Segunda? Terceira") == ["Primeira.", "Segunda?", "Terceira"]
          and talk.Sentences().finish("") == [])
    long_reply = " ".join(f"Esta é a frase número {n} da resposta." for n in range(60))
    said = spoken(long_reply, 11)
    check("a voz para no limite, no fim de uma frase, e o resto fica só no texto",
          0 < sum(map(len, said)) <= 700 and said[-1].endswith(".") and len(said) < 60, str(sum(map(len, said))))
    endless = "palavra " * 200
    said = spoken(endless, 9)
    check("texto sem pontuação é cortado em trechos, entre palavras",
          len(said) > 1 and all(len(part) <= talk.LONG_RUN for part in said) and sum(map(len, said)) <= 700,
          str([len(part) for part in said]))

    # ---- falar por cima da voz do mascote
    def run(detector, levels, playing=True, voiced=None) -> list[str]:
        return [detector.feed(level, playing, voiced) for level in levels]

    echo = [0.02, 0.04, 0.03] * 40
    detector = talk.BargeIn()
    check("a própria voz do mascote, no microfone, não interrompe nada", set(run(detector, echo)) == {""})
    states = run(detector, [0.15] * 5)
    check("voz bem acima do eco pausa a resposta em 150 ms", states == ["", "", "", "", "pause"] and detector.checking,
          str(states))
    states = run(detector, [0.1] * 13, voiced=True) + run(detector, [0.1] * 5, voiced=True)
    check("com a voz pausada e alguém ainda falando, é interrupção",
          states[-1] == "confirm" and set(states[:-1]) == {""} and not detector.checking, str(states))
    check("o detector diz quanto áudio a interrupção já tem", detector.span == 5 + 13 + 5, str(detector.span))

    detector = talk.BargeIn()
    run(detector, echo)
    states = run(detector, [0.1] * 5) + run(detector, [0.001] * 33, voiced=False)
    check("se a sala fica quieta com a voz pausada, era eco: a resposta continua",
          states[4] == "pause" and states[-1] == "resume" and set(states[5:-1]) == {""}, str(states))
    states = run(detector, [0.1] * 20) + run(detector, [0.03] * 40) + run(detector, [0.1] * 20)
    check("depois de um alarme falso, o mesmo nível deixa de interromper", set(states) == {""}, str(states))
    check("uma voz mais alta que isso ainda interrompe", "pause" in run(detector, [0.4] * 6))

    detector = talk.BargeIn()
    check("com o mascote calado não há o que interromper", set(run(detector, [0.3] * 60, playing=False)) == {""})
    detector = talk.BargeIn()
    run(detector, [0.001] * 30)
    states = run(detector, [0.05] * 5) + run(detector, [0.05] * 18)
    check("com fone de ouvido (sem eco), uma fala normal basta, e sem detector de voz vale o nível",
          states[4] == "pause" and states[-1] == "confirm", str(states))
    detector = talk.BargeIn()
    states = run(detector, [0.3] * 15)
    check("no começo da fala do mascote o detector só mede o eco", set(states) == {""} and detector.echo >= 0.29)

    # ---- quais falas vão para o modelo rápido
    quick = ["qual a capital da França", "me conta uma piada", "como você está", "quanto é dois mais dois",
             "na verdade eu queria saber outra coisa", "qual a diferença entre concreto e argamassa"]
    slow = ["abre o chrome pra mim", "o que tem na minha tela", "você pode ver isso", "resume esse pdf",
            "manda um e-mail para a equipe", "cria uma planilha com os gastos", "/compact", ""]
    check("conversa curta, que não pede nada ao computador, vai para o modelo rápido",
          all(talk.quick_turn(text) for text in quick), str([text for text in quick if not talk.quick_turn(text)]))
    check("pedido que mexe no computador fica com o modelo escolhido",
          not any(talk.quick_turn(text) for text in slow), str([text for text in slow if talk.quick_turn(text)]))
    check("fala longa, anexo ou continuação de uma tarefa também ficam com o modelo escolhido",
          not talk.quick_turn("e " * 40) and not talk.quick_turn("o que é isso", attachments=1)
          and not talk.quick_turn("pode continuar", after_task=True)
          and talk.quick_turn("me explica com calma o que é um mutex e por que ele existe", after_task=True))
    orders = ["desliga o computador", "reinicia o servidor", "remove os itens repetidos", "para o docker",
              "aumenta o volume", "toca uma música", "o que é isso aqui", "responde o cliente que aprovei",
              "coloca um alarme para as cinco", "você consegue desligar o monitor", "bota uma música",
              "some com essa janela"]
    check("ordens ficam com o modelo escolhido, mesmo com um verbo que a lista não conhece",
          not any(talk.quick_turn(text) for text in orders), str([text for text in orders if talk.quick_turn(text)]))
    chat = ["Oi, tudo bem?", "Bom dia!", "e quem inventou isso?", "por que o céu é azul?", "para que serve um pilar?",
            "Então, o que você acha disso?", "não, eu quis dizer o outro", "desculpa, qual era o nome?"]
    check("perguntas, respostas e cumprimentos seguem no modelo rápido",
          all(talk.quick_turn(text) for text in chat), str([text for text in chat if not talk.quick_turn(text)]))
    stop = ["pode parar", "Para!", "chega", "para tudo", "cancela isso", "não, para"]
    keep = ["pode parar de ouvir", "para o docker", "para que serve", "ok", "tchau", "era só isso"]
    check("“pode parar” manda a IA parar; “pode parar de ouvir” e “para o docker” não",
          all(talk.stop_order(text) for text in stop) and not any(talk.stop_order(text) for text in keep),
          f"{[t for t in stop if not talk.stop_order(t)]} {[t for t in keep if talk.stop_order(t)]}")
    linked = ("Veja a [norma de concreto armado, revisada em 2023. Pela comissão, na página oficial]"
              "(https://exemplo.com/a). Certo?")
    heard = [" ".join(spoken(linked, step)) for step in (1, 7, 500)]
    check("um link nunca é cortado no meio: o endereço não é lido em voz alta",
          all("exemplo" not in text and "[" not in text and text.endswith("Certo?") for text in heard), str(heard))
    long_link = "palavra " * 26 + "[um texto de link bem comprido para passar do limite](https://exemplo.com/b) e o resto. Fim."
    heard = [" ".join(spoken(long_link, step)) for step in (1, 9, 500)]
    check("nem quando a frase é longa demais e precisa ser cortada",
          all("exemplo" not in text and "comprido para passar do limite" in text for text in heard), str(heard))
    check("um colchete que não é link não segura a voz",
          talk.Sentences().feed("- [x] Pronto, isso já foi. Agora ") == ["- [x] Pronto, isso já foi."])
    check("“ver” pede a tela, “verdade” não", not talk.quick_turn("quero ver") and talk.quick_turn("é verdade"))

    bye = ["tchau", "Valeu, tchau!", "era só isso, obrigado", "encerrar conversa", "pode parar de ouvir", "Até mais."]
    stay = ["obrigado", "ok", "tchau, me abre o chrome antes", "encerrar a conversa com o cliente foi difícil ontem"]
    check("despedida só fecha o microfone",
          all(talk.farewell(text) for text in bye) and not any(talk.farewell(text) for text in stay),
          f"{[t for t in bye if not talk.farewell(t)]} {[t for t in stay if talk.farewell(t)]}")

    # ---- tempos de cada etapa
    now = [100.0]
    watch = talk.Stopwatch(clock=lambda: now[0])
    watch.mark("sent")
    check("sem fala, nada é medido", not watch.running and watch.report() is None)
    watch.start(silence=0.7, audio=2.4)
    watch.mark("first")  # o fim de uma resposta anterior, ainda chegando: não vale para esta fala
    now[0] += 0.5
    watch.mark("text")
    watch.mark("sent")
    watch.note(quick=True)
    check("fala que ainda não teve resposta não vira relatório", watch.report() is None)
    now[0] += 0.9
    watch.mark("first")
    now[0] += 0.2
    watch.mark("voice")
    now[0] += 5.0
    watch.mark("voice")
    report = watch.report()
    check("o relatório dá cada etapa e a espera inteira, do fim da fala até a voz",
          report == {"silence": 0.7, "audio": 2.4, "quick": True, "transcribe": 0.5, "ai": 0.9, "voice": 0.2,
                     "total": 2.3}, str(report))
    check("os tempos viram uma linha legível",
          talk.describe_times(report) == "2,3 s até a voz: silêncio 0,7 s · transcrição 0,5 s · IA 0,9 s · voz 0,2 s",
          talk.describe_times(report))
    logs = os.path.join(TMP, "tempos")
    talk.log_times(logs, report)
    talk.log_times(logs, {"silence": 1.0, "transcribe": 0.7, "ai": 2.1, "total": 3.8, "quick": False})
    with open(talk.times_path(logs), "a", encoding="utf-8") as fh:
        fh.write("linha quebrada\n")
    rows = talk.read_times(logs)
    check("os tempos ficam em logs/latency.jsonl, só com números",
          len(rows) == 2 and rows[0]["ai"] == 0.9 and set(rows[1]) == {"at", "silence", "transcribe", "ai", "total",
                                                                       "quick"}, str(rows))
    text = talk.summary(rows)
    check("o resumo dá a média de todas as falas e separa o modelo rápido",
          text.splitlines()[0].startswith("Todas as falas (2): 3,0 s") and "Modelo rápido (1): 2,3 s" in text
          and "Modelo escolhido (1): 3,8 s" in text, text)
    check("sem falas medidas, o resumo diz o que fazer", "Nenhuma fala medida" in talk.summary([]))

    # ---- contexto e configuração
    context = base.mascot_context({"spoken": True, "talk": True, "voice": True})
    check("no modo conversa a IA é avisada de que a resposta será ouvida, e deve ser curta",
          "Modo conversa" in context and "uma ou duas frases" in context
          and "Modo conversa" not in base.mascot_context({"spoken": True, "voice": True}), context)
    defaults = Settings()
    check("o modo conversa vem desligado, com o Haiku na inteligência média para as falas curtas",
          defaults.talk_mode is False and defaults.talk_barge_in is True and defaults.talk_model == "haiku"
          and defaults.talk_effort == "medium" and defaults.talk_silence_seconds < defaults.stt_silence_seconds)
    save_settings({"talk_mode": True, "talk_silence_seconds": "0.5"})
    loaded = load_settings()
    check("os ajustes do modo conversa são gravados e lidos", loaded.talk_mode is True
          and loaded.talk_silence_seconds == 0.5)
    os.remove(os.environ["PIU_CONFIG"])


class _Stream:
    """Um microfone de mentira: cada leitura devolve um bloco com o nível da vez."""

    def __init__(self, levels) -> None:
        self.levels = iter(levels)
        self.reads = 0
        self.closed = False

    def read(self, frames: int):
        self.reads += 1
        return np.full((frames, 1), next(self.levels, 0.0005), dtype=np.float32), False

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


def test_recorder_talk() -> None:
    import threading
    import types

    from piu import stt

    settings = Settings(log_dir=TMP)
    listener = Listener(settings, None, silence=0.3, start_timeout=1.0)
    check("o modo conversa encerra a fala com a pausa dele e espera o tempo dele",
          listener.endpoint.silence == 0.3 and listener.endpoint.start_blocks == round(1.0 / (BLOCK / RATE))
          and listener.endpoint.long_silence == settings.stt_long_silence_seconds)
    chunk = np.full(BLOCK, 0.1, dtype=np.float32)
    listener.preload([chunk] * 20)
    states = [listener.feed(np.full(BLOCK, 0.0005, dtype=np.float32))[0] for _ in range(10)]
    check("a fala que começou por cima da voz do mascote entra inteira na gravação",
          len(listener.audio()) == 30 * BLOCK and states[-1] == "end" and set(states[:-1]) == {"speech"}, str(states))

    # ---- a vigia, bloco a bloco, com um microfone de mentira
    def guard(levels, watch, barge=True):
        events: list = []
        recorder = stt.Recorder(settings, None, lambda *event: events.append(event))
        stream = _Stream(levels)
        opened: list = []

        def open_stream():
            opened.append(stream)
            return stream

        outcome, left, heard = recorder._guard(stt.Take(guard=True), open_stream, lambda: watch(stream, events), None, barge)
        return outcome, left, heard, events, opened

    outcome, left, heard, events, opened = guard(
        [0.03] * 200, lambda stream, _events: "playing" if stream.reads < 30 else "done")
    check("quando a resposta acaba sem ninguém falar, o microfone passa a ouvir",
          outcome == "listen" and left is not None and heard is None and events == [], f"{outcome} {events}")

    def talking_over(stream, events) -> str:
        paused = bool(events) and events[-1] == ("barge", "pause")
        return "pending" if paused else "playing"

    outcome, left, heard, events, opened = guard([0.03] * 20 + [0.2] * 200, talking_over)
    check("falar por cima pausa a voz e, confirmado, vira interrupção",
          outcome == "barge" and events == [("barge", "pause"), ("barge", "confirm")], f"{outcome} {events}")
    check("a gravação já começa com o que foi dito, mais um pouco de antes",
          heard is not None and len(heard) == 23 + round(stt.Recorder.PREROLL * RATE / BLOCK), str(len(heard or [])))

    def echo_only(stream, events) -> str:
        if stream.reads > 150:
            return "done"
        return "pending" if events and events[-1] == ("barge", "pause") else "playing"

    outcome, left, heard, events, opened = guard([0.03] * 20 + [0.2] * 5 + [0.0005] * 300, echo_only)
    check("um barulho que não era fala pausa, retoma e a resposta segue até o fim",
          outcome == "listen" and events == [("barge", "pause"), ("barge", "resume")] and heard is None,
          f"{outcome} {events}")

    calls = [0]

    def counted(_stream, _events) -> str:
        calls[0] += 1
        return "playing" if calls[0] < 5 else "done"

    outcome, left, heard, events, opened = guard([0.5] * 50, counted, barge=False)
    check("com a interrupção desligada, o microfone fica fechado enquanto o mascote fala",
          outcome == "listen" and left is None and opened == [] and events == [], f"{outcome} {len(opened)}")

    # O mascote para de falar no meio da resposta (pensando, usando ferramentas): o microfone fecha logo,
    # em vez de ficar aberto até a resposta acabar.
    closed_while_pending: list = []

    def quiet_midway(stream, _events) -> str:
        if stream.reads < 10:
            return "playing"
        if stream.closed:
            closed_while_pending.append(True)
            return "done"
        return "pending"

    real_idle, stt.Recorder.GUARD_IDLE = stt.Recorder.GUARD_IDLE, 0.1
    try:
        outcome, left, heard, events, opened = guard([0.0005] * 4000, quiet_midway)
    finally:
        stt.Recorder.GUARD_IDLE = real_idle
    check("com o mascote calado no meio da resposta, a vigia fecha o microfone",
          outcome == "listen" and left is None and len(opened) == 1 and closed_while_pending == [True],
          f"{outcome} aberto={len(opened)} fechado={closed_while_pending}")

    # ---- a gravação inteira: vigia, ouve, transcreve
    class Heard:
        def __init__(self) -> None:
            self.seconds: list[float] = []

        def transcribe(self, audio) -> str:
            self.seconds.append(len(audio) / RATE)
            return "olá"

    streams: list[_Stream] = []
    plan: list = []
    fake_sd = types.SimpleNamespace(InputStream=lambda **_kw: streams.append(_Stream(plan)) or streams[-1])
    real_sd, real_vad = sys.modules.get("sounddevice"), stt.load_vad
    sys.modules["sounddevice"] = fake_sd
    stt.load_vad = lambda: None
    try:
        def record(levels, watch, **options):
            events: list = []
            plan[:] = levels
            streams.clear()
            heard = Heard()
            recorder = stt.Recorder(settings, heard, lambda *event: events.append(event))
            recorder.start(watch=lambda: watch(streams[-1] if streams else None, events), **options)
            recorder._take.thread.join(10)
            return recorder, heard, [event for event in events if event[0] != "level"]

        quiet, voice = [0.0005] * 10, [0.1] * 20
        recorder, heard, events = record(
            [0.03] * 30 + [0.03] * 10 + quiet + voice + [0.0005] * 40,
            lambda stream, _events: "done" if stream is not None and stream.reads >= 30 else "playing",
            silence=0.3, wait=2.0)
        kinds = [event[0] for event in events]
        check("depois da resposta, o microfone abre sozinho, ouve e transcreve",
              kinds == ["listening", "speech", "transcribing", "text"] and events[0] == ("listening", False)
              and events[-1] == ("text", "olá"), str(events))
        check("o aviso de transcrição leva a pausa esperada e o tamanho do áudio, para medir a espera",
              events[2][1]["silence"] == 0.3 and events[2][1]["audio"] == heard.seconds[0] > 0.5, str(events[2]))
        check("terminada a gravação, o microfone está livre e o aparelho foi fechado",
              not recorder.active and recorder.phase == "idle" and all(stream.closed for stream in streams))

        recorder, heard, events = record([0.03] * 20 + [0.2] * 60 + [0.0005] * 40, talking_over, silence=0.3, wait=2.0)
        kinds = [event[0] for event in events]
        check("falar por cima emenda direto na gravação, sem bipe nem espera",
              kinds == ["barge", "barge", "listening", "speech", "transcribing", "text"]
              and events[2] == ("listening", True), str(events))
        check("o áudio transcrito inclui o começo da fala, dito por cima da voz", heard.seconds[0] > 1.5,
              str(heard.seconds))

        recorder, heard, events = record([0.0005] * 400, lambda _stream, _events: "done", silence=0.3, wait=0.5)
        check("se ninguém fala depois da resposta, o microfone fecha sozinho",
              events == [("listening", False), ("empty", "Não ouvi nada.")] and heard.seconds == [], str(events))

        events = []
        recorder = stt.Recorder(settings, Heard(), lambda *event: events.append(event))
        recorder.start(watch=lambda: "pending", barge=False)
        time.sleep(0.15)
        check("enquanto o mascote responde, o microfone só vigia", recorder.guarding and not recorder.listening)
        recorder.cancel()
        check("cancelar a vigia libera o microfone na hora", not recorder.active)
        plan[:] = [0.0005] * 400
        recorder.start(silence=0.3, wait=0.3)  # outra gravação logo em seguida: espera a anterior fechar
        recorder._take.thread.join(10)
        check("a vigia cancelada não avisa nada, e a gravação seguinte funciona",
              [event for event in events if event[0] != "level"] == [("empty", "Não ouvi nada.")], str(events))

        events = []
        recorder = stt.Recorder(settings, Heard(), lambda *event: events.append(event))
        plan[:] = [0.03] * 10 + [0.0005] * 10 + [0.1] * 20 + [0.0005] * 40
        release = threading.Event()
        recorder.start(watch=lambda: "pending", silence=0.3, wait=2.0, barge=False)
        time.sleep(0.1)
        recorder.finish()  # o gesto do microfone no meio da resposta: "minha vez"
        recorder._take.thread.join(10)
        release.set()
        check("pedir a palavra no meio da resposta faz o microfone ouvir já",
              [event[0] for event in events if event[0] != "level"] == ["listening", "speech", "transcribing", "text"],
              str(events))

        # ---- desistir de uma fala que já está sendo transcrita e abrir outra gravação em seguida
        hold = threading.Event()

        class Slow:
            def transcribe(self, _audio) -> str:
                hold.wait(5)
                return "fala antiga"

        events = []
        recorder = stt.Recorder(settings, Slow(), lambda *event: events.append(event))
        plan[:] = [0.1] * 30 + [0.0005] * 400
        recorder.start(silence=0.3, wait=2.0)
        limit = time.monotonic() + 5
        while time.monotonic() < limit and not any(event[0] == "transcribing" for event in events):
            time.sleep(0.01)
        old = recorder._take.thread
        began = time.monotonic()
        recorder.cancel()
        recorder.start(watch=lambda: "pending", barge=False)
        took = time.monotonic() - began
        check("cancelar uma fala em transcrição e abrir outra gravação não trava quem chamou",
              took < 0.2 and events[-1] == ("empty", "cancelado") and old.is_alive(), f"{took:.2f} s {events[-1]}")
        hold.set()
        old.join(5)
        check("a fala cancelada não chega depois, e a gravação nova segue valendo",
              not any(event[0] == "text" for event in events) and recorder.guarding, str(events[-2:]))
        recorder.cancel()

        # ---- a vigia acaba com a voz em pausa: ela é devolvida
        events = []
        recorder = stt.Recorder(settings, Heard(), lambda *event: events.append(event))
        plan[:] = [0.03] * 20 + [0.2] * 5 + [0.0005] * 4000
        real_settle, stt.BargeIn.SETTLE = stt.BargeIn.SETTLE, 60.0  # a conferência não termina sozinha
        try:
            recorder.start(watch=lambda: "pending" if ("barge", "pause") in events else "playing")
            limit = time.monotonic() + 5
            while time.monotonic() < limit and ("barge", "pause") not in events:
                time.sleep(0.005)
            recorder.cancel()
        finally:
            stt.BargeIn.SETTLE = real_settle
        check("cancelar a vigia enquanto a voz está em pausa devolve a voz",
              events == [("barge", "pause"), ("barge", "resume")], str(events))
    finally:
        stt.load_vad = real_vad
        if real_sd is None:
            sys.modules.pop("sounddevice", None)
        else:
            sys.modules["sounddevice"] = real_sd


def test_speaker_pause() -> None:
    from piu.speech import Speaker, SpeechError

    def wait(condition, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if condition():
                return True
            time.sleep(0.01)
        return False

    speaker = Speaker(rate=6, volume=0)  # volume zero: o teste não faz barulho
    try:
        speaker.speak("Teste.", wait=True, timeout=20)
    except SpeechError as exc:
        check("voz do Windows indisponível nesta máquina: pausa e fila não foram testadas", True, str(exc))
        return
    check("depois de falar, a voz fica livre", wait(lambda: not speaker.busy, 2))
    starts: list[float] = []
    speaker.on_start = lambda: starts.append(time.monotonic())
    long_text = "Esta é uma frase comprida, com várias palavras, para dar tempo de pausar a voz no meio dela."
    began = time.monotonic()
    speaker.speak(long_text)
    speaker.speak("Segunda frase.")
    check("com duas frases na fila, a voz está ocupada desde já", speaker.busy)
    wait(lambda: speaker.speaking, 5)
    time.sleep(0.4)
    speaker.pause()
    time.sleep(1.2)
    check("pausada, a voz continua com o que falta dizer", speaker.busy and speaker.paused and len(starts) == 1)
    speaker.resume()
    check("retomada, ela termina a frase e diz a seguinte",
          wait(lambda: not speaker.busy, 30) and len(starts) == 2 and not speaker.paused, str(len(starts)))
    paused_run = time.monotonic() - began
    began = time.monotonic()
    speaker.speak(long_text)
    speaker.speak("Segunda frase.")
    wait(lambda: not speaker.busy, 30)
    plain_run = time.monotonic() - began
    check("a pausa atrasa o fim pelo tempo em que a voz ficou calada, sem pular o resto",
          paused_run > plain_run + 0.8, f"{paused_run:.2f} s com pausa, {plain_run:.2f} s sem")
    speaker.speak(long_text)
    speaker.speak("Esta nem começa.")
    wait(lambda: speaker.speaking, 5)
    speaker.pause()
    time.sleep(0.2)
    speaker.stop()
    check("parar com a voz pausada descarta tudo e desfaz a pausa",
          wait(lambda: not speaker.busy, 5) and not speaker.paused)
    began = time.monotonic()
    speaker.speak("Ainda falo.", wait=True, timeout=20)
    check("depois disso a voz segue funcionando", time.monotonic() - began < 15)


def test_mcp_servers() -> None:
    """Aba MCPs: o que se pode colar, as mensagens de erro, a máscara dos segredos e o arquivo do mascote."""
    parse = mcpservers.parse_pasted
    full = parse('{"mcpServers": {"fs": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "C:/x"]}}}')
    check("aceita {\"mcpServers\": {...}}", full == {"fs": {"type": "stdio", "command": "npx", "args": [
        "-y", "@modelcontextprotocol/server-filesystem", "C:/x"], "env": {}}}, str(full))
    check("aceita um servidor solto com nome", list(parse('{"meu server": {"command": "uvx", "args": ["duckdb-mcp"]}}')) == ["meu-server"])
    bare = parse('{"command": "npx", "args": ["-y", "@upstash/context7-mcp@latest"]}')
    check("servidor sem nome ganha o nome do pacote", list(bare) == ["context7"], str(list(bare)))
    added = parse("""claude mcp add-json -s user github '{"type":"http","url":"https://api.githubcopilot.com/mcp/","headers":{"Authorization":"Bearer abc"}}'""")
    check("aceita o comando claude mcp add-json", added == {"github": {"type": "http", "url": "https://api.githubcopilot.com/mcp/",
                                                                       "headers": {"Authorization": "Bearer abc"}}}, str(added))
    check("aceita o formato do VS Code", list(parse('{"servers": {"a": {"command": "a.exe"}}}')) == ["a"])
    check("aceita só \"nome\": {...}, sem as chaves de fora", list(parse('"b": {"command": "b.exe"},')) == ["b"])
    check("url terminada em /sse usa SSE", parse('{"s": {"url": "http://localhost:9/sse"}}')["s"]["type"] == "sse")
    check("url sem tipo usa HTTP (como no LM Studio)", parse('{"h": {"url": "https://mcp.exemplo.com/mcp"}}')["h"]["type"] == "http")

    def error(text: str) -> str:
        try:
            parse(text)
        except ValueError as exc:
            return str(exc)
        return ""

    check("campo vazio pede para colar", error("  ") == "Cole a configuração do servidor no campo.")
    check("JSON quebrado diz o que falta e onde", "falta uma vírgula" in error('{"a": {"command": "x" "args": []}}')
          and "linha 1" in error('{"a": {"command": "x" "args": []}}'), error('{"a": {"command": "x" "args": []}}'))
    check("sem command nem url, explica", "falta \"command\"" in error('{"a": {"args": []}}'), error('{"a": {"args": []}}'))
    check("args que não é lista, explica", "precisa ser uma lista" in error('{"a": {"command": "x", "args": "y"}}'))
    check("nome do servidor do mascote é recusado", "próprio mascote" in error('{"piu": {"command": "x"}}'))
    check("url sem http é recusada", "http://" in error('{"a": {"url": "ftp://x"}}'))
    check("barra invertida sozinha ganha dica de caminho", "barra invertida" in error('{"a": {"command": "C:\\x"}}'.replace("\\\\", "\\")))

    entry = {"type": "stdio", "command": "npx", "args": ["-y", "pkg", "--api-key", "sk-live-123", "--token=abc", "ghp_1234567890abcdefghijklmnop"],
             "env": {"API_KEY": "chave-muito-secreta"}}
    line = mcpservers.command_line(entry)
    check("o comando mostra o programa e esconde os segredos dos argumentos",
          line == "npx -y pkg --api-key ••• --token=••• •••", line)
    check("as variáveis aparecem só pelo nome", mcpservers.secrets_line(entry) == "Variáveis: API_KEY=•••")
    remote = {"type": "http", "url": "https://u:senha@mcp.exemplo.com/mcp?api_key=xyz&modo=1", "headers": {"Authorization": "Bearer tok-987654321"}}
    shown = mcpservers.command_line(remote)
    check("o endereço esconde senha e valores da query", shown == "HTTP https://•••@mcp.exemplo.com/mcp?api_key=•••&modo=•••", shown)
    check("cabeçalhos aparecem só pelo nome", mcpservers.secrets_line(remote) == "Cabeçalhos: Authorization: •••")
    scrubbed = mcpservers.scrub("falhou com chave-muito-secreta e tok-987654321 em https://u:senha@mcp.exemplo.com/mcp?api_key=xyz",
                                {**entry, **remote})
    check("mensagens de erro saem sem os valores", "secreta" not in scrubbed and "987654321" not in scrubbed
          and "xyz" not in scrubbed and "senha" not in scrubbed, scrubbed)

    own = os.path.join(TMP, "mcp-own", "mcp.json")
    settings = Settings(mcp_config=own)
    real_files = mcpservers.external_files
    other = os.path.join(TMP, "lmstudio-mcp.json")
    Path(other).write_text(json.dumps({"mcpServers": {"web": {"url": "https://mcp.exemplo.com/mcp"}}}), encoding="utf-8")
    mcpservers.external_files = lambda: [(mcpservers.LMSTUDIO, "LM Studio", other)]
    try:
        path = mcpservers.add_servers(settings, parse('{"fs": {"command": "npx", "args": ["-y", "fs"], "env": {"K": "v"}}}'))
        stored = json.loads(Path(own).read_text(encoding="utf-8"))
        check("colar grava no arquivo do mascote, no formato do app do Claude",
              path == own and stored == {"mcpServers": {"fs": {"command": "npx", "args": ["-y", "fs"], "env": {"K": "v"}}}}, str(stored))
        check("o colado fica ligado no config.json", load_settings().mcp_enabled.get("fs") == "on")
        names = {server.name: mcpservers.is_enabled(settings, server) for server in mcpservers.discover(settings)}
        check("os dos outros programas vêm desligados", names == {"fs": True, "web": False}, str(names))
        check("o servidor de fora não é removido daqui", mcpservers.remove_server(settings, "web") is False)
        check("remover tira do arquivo e do config.json", mcpservers.remove_server(settings, "fs")
              and json.loads(Path(own).read_text(encoding="utf-8"))["mcpServers"] == {}
              and "fs" not in load_settings().mcp_enabled)
    finally:
        mcpservers.external_files = real_files


def test_wake() -> None:
    print("\n== Oi {nome}: a palavra de ativação ==")
    from piu import wake

    cases = [
        ("Oi, Piu!", "Piu", True, ""), ("oi piu", "Piu", True, ""), ("Olá, Piu.", "Piu", True, ""),
        ("E aí, Piu?", "Piu", True, ""), ("Ei Pio!", "Piu", True, ""), ("Piu!", "Piu", True, ""),
        ("Oi Piu, abre o bloco de notas.", "Piu", True, "abre o bloco de notas"),
        ("Oi, Eric Jr, que horas são?", "Eric Jr", True, "que horas são?"),
        ("Oi Ericjr", "Eric Jr", True, ""), ("É, oi Piu", "Piu", True, ""),
        ("Oi pai", "Piu", False, ""), ("Oi, tudo bem?", "Piu", False, ""), ("O Piu é legal", "Piu", False, ""),
        ("Eu falei com o Piu ontem", "Piu", False, ""), ("Oi Bia", "Piu", False, ""), ("", "Piu", False, ""),
        ("Oi Piu", "", False, ""), ("Oi, Eric", "Eric Jr", False, ""),
    ]
    for text, name, woke, rest in cases:
        got = wake.wake_match(text, name)
        check(f"wake_match({text!r}, {name!r}) = {(woke, rest)}", got == (woke, rest), str(got))

    rate = wake.RATE

    def tone(seconds: float, level: float = 0.2) -> np.ndarray:
        t = np.arange(int(seconds * rate)) / rate
        return (level * np.sin(2 * np.pi * 220 * t)).astype(np.float32)

    def quiet(seconds: float) -> np.ndarray:
        return np.zeros(int(seconds * rate), dtype=np.float32)

    class Stream:  # o microfone, simulado: entrega o áudio em blocos e, no fim, para a escuta
        def __init__(self, audio: np.ndarray, listener_box: list) -> None:
            self.audio, self.at, self.box, self.closed = audio, 0, listener_box, False

        def read(self, size: int):
            chunk = self.audio[self.at:self.at + size]
            self.at += size
            if len(chunk) < size:
                self.box[0]._stop.set()
                chunk = np.zeros(size, dtype=np.float32)
            return chunk.reshape(-1, 1), False

        def close(self) -> None:
            self.closed = True

    class Whisper:  # o Whisper, simulado: devolve as falas combinadas, na ordem
        def __init__(self, *texts: str) -> None:
            self.texts, self.calls = list(texts), []

        def transcribe_short(self, audio: np.ndarray, prompt: str = "") -> str:
            self.calls.append((len(audio) / rate, prompt))
            return self.texts.pop(0) if self.texts else ""

    def listen(audio: np.ndarray, whisper: Whisper, busy=lambda: False, name: str = "Piu"):
        woke: list[str] = []
        box: list = [None]
        streams: list[Stream] = []

        def opener():
            streams.append(Stream(audio, box))
            return streams[-1]

        listener = wake.WakeListener(whisper, lambda: name, woke.append, busy=busy, open_stream=opener, vad=None)
        box[0] = listener
        listener.start()
        listener._thread.join(10)
        return woke, streams, listener

    woke, streams, listener = listen(np.concatenate([quiet(1.0), tone(0.7), quiet(1.0)]), Whisper("Oi, Piu!"))
    check("ouvir “Oi Piu” chama o mascote, sem pedido junto", woke == [""], str(woke))
    check("só o começo da fala vai para o Whisper, puxado para o nome",
          len(listener.transcriber.calls) == 1 and listener.transcriber.calls[0][1] == "Oi, Piu."
          and listener.transcriber.calls[0][0] <= wake.HEAD + wake.PRE_ROLL + 0.01, str(listener.transcriber.calls))
    check("a escuta fecha o microfone ao parar", streams and streams[-1].closed and not listener.running)

    woke, _streams, listener = listen(np.concatenate([quiet(1.0), tone(0.7), quiet(1.0)]), Whisper("Oi, tudo bem?"))
    check("outra fala não chama o mascote", woke == [] and listener.heard == ["Oi, tudo bem?"], str(woke))

    whisper = Whisper("Oi Piu, abre", "Oi Piu, abre o bloco de notas e escreve oi.")
    woke, _streams, listener = listen(np.concatenate([quiet(1.0), tone(3.5), quiet(1.0)]), whisper)
    check("“Oi Piu, abre o bloco de notas”: o resto da frase vira o pedido",
          woke == ["abre o bloco de notas e escreve oi"] and len(whisper.calls) == 2
          and whisper.calls[1][0] > whisper.calls[0][0], f"{woke} {whisper.calls}")

    woke, _streams, listener = listen(np.concatenate([quiet(1.0), tone(0.1), quiet(1.0)]), Whisper("Oi, Piu!"))
    check("um estalo curto não chega ao Whisper", woke == [] and listener.transcriber.calls == [], str(woke))

    calls = {"n": 0}

    def busy_once() -> bool:  # o mascote está gravando: a escuta solta o microfone e não examina nada
        calls["n"] += 1
        return calls["n"] < 5

    woke, streams, listener = listen(np.concatenate([quiet(0.5), tone(0.7), quiet(1.0)]), Whisper("Oi, Piu!"), busy_once)
    check("com o mascote ocupado, a escuta espera e depois volta a ouvir", woke == [""] and calls["n"] >= 5, str(woke))

    def always_busy() -> bool:
        return True

    woke, streams, listener = listen(tone(0.7), Whisper("Oi, Piu!"), always_busy)
    listener.stop()
    check("com o mascote ocupado o tempo todo, o microfone nem abre", woke == [] and streams == [], str(streams))

    errors: list[str] = []

    def broken():
        raise OSError("sem microfone")

    failing = wake.WakeListener(Whisper(), lambda: "Piu", lambda rest: None, on_error=errors.append,
                                open_stream=broken, vad=None)
    failing.start()
    time.sleep(0.3)
    failing.stop()
    check("sem microfone, a escuta avisa uma vez e não derruba nada", len(errors) == 1 and "microfone" in errors[0],
          str(errors))


def test_registration() -> None:
    from piu import mcpservers, registration

    here = Path(TMP) / "instalacao"
    python = str(here / ".venv" / "Scripts" / "python.exe")
    other = str(Path(TMP) / "outra-copia" / ".venv" / "Scripts" / "python.exe")
    app = {"mcpServers": {
        "nome-antigo": {"command": python, "args": ["-m", "pacote_antigo"], "env": {"X": "1"}},
        "sozinho": {"command": python, "args": ["-m", "pacote_antigo.standalone"]},
        "copia": {"command": other, "args": ["-m", "pacote_antigo"]},
        "playwright": {"command": "npx", "args": ["@playwright/mcp"]},
        "script": {"command": python, "args": ["-m", "pacote_antigo.nao_existe"]}}}
    code = {"mcpServers": {"piu": {"command": python, "args": ["-m", "piu"]}},
            "projects": {"C:/p": {"mcpServers": {"nome-antigo": {"command": python, "args": ["-m", "pacote_antigo"]}}}},
            "outra": {"chave": [1, 2]}}
    paths = {}
    for name, data in (("app.json", app), ("code.json", code)):
        paths[name] = Path(TMP) / name
        paths[name].write_text(json.dumps(data, indent=2), encoding="utf-8")
    files = [(mcpservers.CLAUDE_APP, "App do Claude", str(paths["app.json"])),
             (mcpservers.CLAUDE_CODE, "Claude Code", str(paths["code.json"])),
             (mcpservers.LMSTUDIO, "LM Studio", str(Path(TMP) / "nao-existe.json"))]
    done = registration.migrate(files, root=here)
    app2 = json.loads(paths["app.json"].read_text(encoding="utf-8"))["mcpServers"]
    code2 = json.loads(paths["code.json"].read_text(encoding="utf-8"))
    check("a entrada desta instalação passa a se chamar piu e abrir o módulo piu, mantendo o resto",
          list(app2)[0] == "piu" and app2["piu"] == {"command": python, "args": ["-m", "piu"], "env": {"X": "1"}}, str(app2))
    check("uma entrada com um módulo do pacote aponta para o mesmo módulo no pacote novo, com o mesmo nome",
          app2["sozinho"]["args"] == ["-m", "piu.standalone"], str(app2["sozinho"]))
    check("entradas de outra cópia, de outro programa e com módulo que não existe ficam como estão",
          app2["copia"]["args"] == ["-m", "pacote_antigo"] and app2["playwright"]["command"] == "npx"
          and app2["script"]["args"] == ["-m", "pacote_antigo.nao_existe"], str(app2))
    check("no Claude Code, a entrada de projeto é corrigida sem tomar o nome já usado e o resto do arquivo fica",
          code2["mcpServers"] == {"piu": {"command": python, "args": ["-m", "piu"]}}
          and code2["projects"]["C:/p"]["mcpServers"] == {"piu": {"command": python, "args": ["-m", "piu"]}}
          and code2["outra"] == {"chave": [1, 2]}, str(code2))
    check("a migração conta o que mudou em cada programa",
          sorted(done) == sorted([("App do Claude", "nome-antigo", "piu"), ("App do Claude", "sozinho", "sozinho"),
                                  ("Claude Code", "nome-antigo", "piu")]), str(done))
    before = {name: p.read_bytes() for name, p in paths.items()}
    check("rodar de novo não muda nada nem regrava os arquivos",
          registration.migrate(files, root=here) == [] and all(p.read_bytes() == before[n] for n, p in paths.items()))
    taken = {"piu": {"command": other, "args": ["-m", "piu"]},
             "nome-antigo": {"command": python, "args": ["-m", "pacote_antigo"]}}
    registration.fix_servers(taken, root=here)
    check("se o nome piu já é de outra cópia, a entrada desta só troca o módulo",
          taken["nome-antigo"]["args"] == ["-m", "piu"] and taken["piu"]["command"] == other, str(taken))

    # O mascote abre com a pasta do projeto como pasta atual: "python" e "npx" não podem parecer programas dela.
    from piu import plugin

    alheias = {"mcpServers": {"git": {"command": "python", "args": ["-m", "mcp_server_git"]},
                              "tempo": {"command": "python.exe", "args": ["-m", "mcp_server_time"]},
                              "relativo": {"command": ".venv\\Scripts\\python.exe", "args": ["-m", "outro_servidor"]},
                              "npx": {"command": "npx", "args": ["-y", "pacote"]}}}
    path = Path(TMP) / "alheias.json"
    path.write_text(json.dumps(alheias), encoding="utf-8")
    raw, others = path.read_bytes(), [(mcpservers.CLAUDE_CODE, "Claude Code", str(path))]
    (here / ".venv" / "Scripts").mkdir(parents=True, exist_ok=True)
    was = os.getcwd()
    os.chdir(here)
    try:
        moved = registration.migrate(others, root=here) + registration.migrate(others, root=here, plugin=True)
        mine = plugin._registered(here, others)
    finally:
        os.chdir(was)
    check("com a pasta do projeto como pasta atual, os servidores dos outros ficam intactos",
          moved == [] and path.read_bytes() == raw, str(moved))
    check("e não contam como registro do Piu, que ligaria o plugin sem ninguém pedir", mine is False)


def test_readme() -> None:
    import re

    text = (ROOT / "README.md").read_text(encoding="utf-8")
    local = sorted({m for m in re.findall(r'(?:src|href)="([^"#:]+)"|\]\(([^)#:]+)\)', text) for m in m if m})
    missing = [p for p in local if not (ROOT / p).exists()]
    check("todo arquivo citado no README existe", local and not missing, str(missing or local))
    video = ROOT / "docs" / "video" / "piu.mp4"
    head = video.read_bytes()[:12] if video.exists() else b""
    check("o vídeo do README é um MP4 com menos de 10 MB",
          head[4:8] == b"ftyp" and video.stat().st_size < 10 * 1024 * 1024, str(video.stat().st_size if video.exists() else None))
    check("o README mostra o vídeo e aponta o arquivo para quem não tem o player",
          re.search(r"^https://github\.com/user-attachments/assets/[0-9a-f-]{36}$", text, re.M) is not None
          and 'href="docs/video/piu.mp4"' in text)


def main() -> None:
    hidden_desktop.protect()
    for test in (test_chat_store, test_when, test_day_group, test_theme, test_endpointer, test_listener, test_shortcuts, test_config, test_describe, test_richtext, test_errors, test_name, test_look, test_yes_no, test_binary_choice, test_camera_switch, test_memory,
                 test_browser_and_prompt, test_hidden_desktop, test_attachments, test_auto_and_context, test_history, test_updater, test_ipc,
                 test_talk, test_recorder_talk, test_speaker_pause, test_mcp_servers, test_registration, test_wake, test_readme):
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
