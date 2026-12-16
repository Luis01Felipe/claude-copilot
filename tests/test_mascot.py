"""Teste do mascote: janela, chat simulado, aprovações e o canal com os servidores MCP.

Não usa a câmera real, não mexe no mouse e não chama o Claude: a câmera, o detector de
mãos e o chat são simulados. Grava capturas da janela na pasta dada em --shots.

    .venv\\Scripts\\python.exe tests\\test_mascot.py [--shots PASTA]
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

TMP = tempfile.mkdtemp(prefix="cgm-mascot-")
os.environ["CLAUDE_GESTURE_CONFIG"] = os.path.join(TMP, "config.json")  # o teste não toca no config.json real
with open(os.environ["CLAUDE_GESTURE_CONFIG"], "w", encoding="utf-8") as _fh:
    json.dump({"log_dir": TMP}, _fh)

import mediapipe as mp  # noqa: E402
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt, Signal  # noqa: E402
from PySide6.QtGui import QEnterEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from claude_gesture_mcp import ipc, shortcuts  # noqa: E402
from claude_gesture_mcp.chat import describe  # noqa: E402
from claude_gesture_mcp.companion import ClickFrame, Companion  # noqa: E402
from claude_gesture_mcp.config import Settings  # noqa: E402
from claude_gesture_mcp.gesture_logic import analyze_hand  # noqa: E402
from claude_gesture_mcp.providers import Catalog, ModelInfo, ProviderStatus, SkillInfo  # noqa: E402
from smoke_mcp import check, results  # noqa: E402
from test_engine import FakeCamera, Script  # noqa: E402
from test_logic import FIST, OPEN, hand  # noqa: E402

ROCK = {k: v for k, v in FIST.items() if k not in (8, 7, 6, 20, 19, 18)}


class FakeChat(QObject):
    assistant_delta = Signal(str)
    assistant_text = Signal(str)
    tool_used = Signal(str)
    permission_requested = Signal(int, str, str)
    permission_closed = Signal(int)
    turn_finished = Signal(bool, str)
    busy_changed = Signal(bool)
    session_changed = Signal(str)
    catalog_changed = Signal()
    notice = Signal(str)

    CATALOGS = {
        "claude": Catalog(
            [ModelInfo("default", "Padrão (Opus 5.5)", "O modelo recomendado para o seu plano",
                       ["low", "medium", "high", "xhigh", "max"], is_default=True, short="Opus 5.5"),
             ModelInfo("claude-fable-5-2", "Fable 5.2", "Para os desafios mais difíceis",
                       ["low", "medium", "high", "xhigh", "max"]),
             ModelInfo("haiku", "Haiku 5.5", "O mais rápido para respostas curtas", ["low", "medium", "high"]),
             ModelInfo("claude-opus-4-6", "Opus 4.6", "Versão anterior", ["low", "medium", "high"], extra=True)],
            [SkillInfo("compact", "Resume a conversa até aqui", "", "command")]
            + [SkillInfo(f"skill-{i}", f"Descrição da skill número {i}") for i in range(12)],
            "Claude Team"),
        "ollama": Catalog(
            [ModelInfo("qwen3:8b", "qwen3:8b", "8.2B · Q4_K_M", ["off", "on"], default_effort="on", is_default=True),
             ModelInfo("gemma3:4b", "gemma3:4b", "4.3B · sem ferramentas", tools=False)],
            [SkillInfo("compact", "Resume a conversa até aqui", "", "command")], "nesta máquina"),
    }

    def __init__(self) -> None:
        super().__init__()
        self.busy = False
        self.provider = "claude"
        self.models = {"claude": "", "ollama": ""}
        self.effort_by = {"claude": "", "ollama": ""}
        self.refreshed = 0
        self.reloaded = 0
        self.resumed: list = []
        self.sent: list[str] = []
        self.images: list[list[bytes]] = []
        self.resets = 0
        self.resolved: list[tuple] = []
        self.interrupted = 0

    def send(self, text: str, images=None) -> None:
        self.sent.append(text)
        self.images.append(list(images or []))
        self.busy = True
        self.busy_changed.emit(True)

    def finish(self, reply: str) -> None:
        self.assistant_text.emit(reply)
        self.busy = False
        self.busy_changed.emit(False)
        self.turn_finished.emit(False, "")

    def interrupt(self) -> None:
        self.interrupted += 1

    def resolve(self, request_id: int, allow: bool, always: bool = False) -> None:
        self.resolved.append((request_id, allow, always))
        self.permission_closed.emit(request_id)

    def reset(self, resume=None, provider=None) -> None:
        self.resets += 1
        self.resumed.append(resume)
        if provider and provider != self.provider:
            self.provider = provider
            self.catalog_changed.emit()

    # ------------------------------------------- IA, modelo e inteligência
    @property
    def label(self) -> str:
        return {"claude": "Claude", "codex": "Codex", "ollama": "Ollama", "lmstudio": "LM Studio"}[self.provider]

    @property
    def model(self) -> str:
        return self.models.get(self.provider, "")

    @property
    def effort(self) -> str:
        return self.effort_by.get(self.provider, "")

    def provider_list(self) -> list:
        return [ProviderStatus("claude", "Claude", True),
                ProviderStatus("codex", "Codex", False, "Instale o Codex CLI (npm i -g @openai/codex)."),
                ProviderStatus("ollama", "Ollama", True),
                ProviderStatus("lmstudio", "LM Studio", False, "O servidor local está desligado.")]

    def catalog(self) -> Catalog:
        return self.CATALOGS.get(self.provider) or Catalog()

    def current_model(self):
        catalog = self.catalog()
        return catalog.model(self.model) or catalog.default()

    def efforts(self) -> list[str]:
        model = self.current_model()
        return list(model.efforts) if model else []

    def skills(self) -> list:
        return list(self.catalog().skills)

    def set_provider(self, provider: str) -> bool:
        if self.busy or provider == self.provider:
            return False
        self.provider = provider
        self.catalog_changed.emit()
        return True

    def set_model(self, model: str) -> None:
        self.models[self.provider] = model
        self.catalog_changed.emit()

    def set_effort(self, effort: str) -> None:
        self.effort_by[self.provider] = effort
        self.catalog_changed.emit()

    def refresh(self) -> None:
        self.refreshed += 1

    def reload(self) -> None:
        self.reloaded += 1

    def warm_up(self) -> None:
        pass

    def close(self) -> None:
        pass


def main() -> None:
    shots = None
    if "--shots" in sys.argv:
        shots = Path(sys.argv[sys.argv.index("--shots") + 1])
        shots.mkdir(parents=True, exist_ok=True)

    app = QApplication(sys.argv[:1])

    def pump(seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)

    def shot(name: str, widget=None) -> None:
        if shots:
            (widget or window).grab().save(str(shots / f"{name}.png"))

    def chat_rows() -> list:
        column = window.list_column
        widgets = [column.itemAt(i).widget() for i in range(column.count())]
        return [w for w in widgets if isinstance(w, ClickFrame)]

    class PressSpy(QObject):
        """Conta os cliques que sobem até a janela (lá eles viravam arrasto)."""

        def __init__(self) -> None:
            super().__init__()
            self.count = 0

        def eventFilter(self, watched, event) -> bool:
            if watched is window and event.type() == QEvent.Type.MouseButtonPress:
                self.count += 1
            return False

    script = Script()
    mp.tasks.vision.HandLandmarker.create_from_options = staticmethod(lambda _options: script)
    settings = Settings(log_dir=TMP, tts_volume=0)
    shortcuts.folder = lambda place: Path(TMP) / "atalhos" / place  # o teste não toca nas pastas reais do Windows
    chat = FakeChat()
    window = Companion(settings, chat=chat)
    window.camera = window.engine.camera = FakeCamera()
    dictations: list[float] = []
    window.start_dictation = lambda: dictations.append(time.monotonic())  # nada de Win+H no teste
    window.server = ipc.CompanionServer(TMP, window.handle_ipc)
    window.server.start()
    window.place_initial()
    window.show()
    pump(0.4)

    # ---------------------------------------------------------------- janela
    check("painel visível ao abrir", window.panel.isVisible())
    anchor = window.frameGeometry().bottomRight()
    window.mascot.clicked.emit()
    pump(0.2)
    check("clique no mascote minimiza", not window.panel.isVisible())
    check("canto inferior direito não se move ao minimizar", window.frameGeometry().bottomRight() == anchor,
          f"{window.frameGeometry().bottomRight()} != {anchor}")
    small = window.size()
    window.mascot.clicked.emit()
    pump(0.2)
    check("clique de novo expande", window.panel.isVisible() and window.height() > small.height())
    check("canto inferior direito não se move ao expandir", window.frameGeometry().bottomRight() == anchor)

    check("conversa vazia mostra a tela de boas-vindas", window._empty is not None and window._empty.isVisible())
    check("enviar fica desligado sem texto", not window.btn_send.isEnabled())
    shot("0-vazio")
    menu = window._settings_menu()
    labels = menu.labels()
    check("menu de ajustes reúne gestos, voz, pausa e tamanho",
          any("Gestos" in t for t in labels) and any("voz alta" in t for t in labels)
          and any("Pausar" in t for t in labels) and len(menu.segment_buttons) == 5, str(labels))
    voice = window.voice_on
    menu.trigger("Ler as respostas em voz alta")
    check("chave do menu liga e desliga a voz sem fechar o menu",
          window.voice_on is (not voice) and next(r for r in menu.rows if "voz alta" in r.text).switch.on is (not voice))
    menu.trigger("Ler as respostas em voz alta")
    menu.trigger("Abrir com o Windows")
    link = shortcuts.link_path("startup")
    check("a chave Abrir com o Windows cria o atalho de inicialização",
          link.is_file() and str(link).startswith(TMP) and shortcuts.exists("startup"), str(link))
    check("o menu de ajustes mostra a chave ligada",
          next(r for r in window._settings_menu().rows if r.text == "Abrir com o Windows").checked is True)
    menu.trigger("Abrir com o Windows")
    check("desligar a chave apaga o atalho de inicialização", not link.exists())
    menu.open_at(window.btn_menu, align_right=True)
    pump(0.15)
    shot("0b-ajustes", menu)
    menu.close()
    menu = window._attach_menu()
    labels = menu.labels()
    check("botão + do compositor oferece marcar a tela e texto selecionado",
          len(labels) == 2 and "Marcar a tela" in labels[0] and "texto selecionado" in labels[1], str(labels))
    menu.open_at(window.btn_attach, above=True)
    pump(0.15)
    shot("0c-anexar", menu)
    menu.close()
    pump(0.05)

    # ---------------------------------------- IA, modelo, inteligência e skills
    check("o botão do compositor mostra o modelo em uso", window.btn_model.text() == "Opus 5.5", window.btn_model.text())
    check("o campo convida a falar com a IA em uso", window.input.placeholderText() == "Fale com o Claude…",
          window.input.placeholderText())
    menu = window._model_menu()
    labels = menu.labels()
    rows = {row.text: row for row in menu.rows}
    check("o menu lista as IAs e os modelos que a conta tem",
          labels[:4] == ["Claude", "Codex", "Ollama", "LM Studio"] and "Fable 5.2" in labels
          and labels.index("Opus 4.6") > labels.index("Haiku 5.5"), str(labels))
    check("IA que a máquina não tem fica desligada e diz o motivo",
          rows["Codex"].property("off") == "true" and "npm" in rows["Codex"].search
          and rows["Ollama"].property("off") == "false")
    check("a IA e o modelo em uso ficam marcados",
          rows["Claude"].selected is True and rows["Ollama"].selected is False
          and rows["Padrão (Opus 5.5)"].selected is True and rows["Fable 5.2"].selected is False)
    check("a inteligência oferece os níveis do modelo",
          [b.text() for b in menu.segment_buttons] == ["Auto", "Baixa", "Média", "Alta", "Extra", "Máx."],
          str([b.text() for b in menu.segment_buttons]))
    menu.open_at(window.btn_model, above=True)
    pump(0.15)
    shot("0e-modelo", menu)
    menu.trigger("Fable 5.2")
    check("escolher o modelo muda o chat e o botão",
          chat.model == "claude-fable-5-2" and window.btn_model.text() == "Fable 5.2", window.btn_model.text())
    next(b for b in window._model_menu().segment_buttons if b.text() == "Alta").click()
    check("escolher a inteligência muda o chat e o botão",
          chat.effort == "high" and window.btn_model.text() == "Fable 5.2 · Alta", window.btn_model.text())
    menu = window._model_menu()
    check("o nível em uso fica destacado",
          [b.text() for b in menu.segment_buttons if b.property("current") == "true"] == ["Alta"])
    menu.trigger("Haiku 5.5")
    check("os níveis acompanham o modelo escolhido",
          [b.text() for b in window._model_menu().segment_buttons] == ["Auto", "Baixa", "Média", "Alta"])
    window._model_menu().trigger("Procurar de novo")
    check("Procurar de novo recarrega as IAs e os modelos", chat.refreshed == 1)
    window._model_menu().trigger("Codex")
    check("IA indisponível não é escolhida", chat.provider == "claude")
    window._model_menu().trigger("Ollama")
    pump(0.05)
    check("trocar de IA muda o chat, o botão e o convite",
          chat.provider == "ollama" and window.btn_model.text().startswith("Ollama · qwen3")
          and window.input.placeholderText() == "Fale com o Ollama…",
          f"{window.btn_model.text()} | {window.input.placeholderText()}")
    menu = window._model_menu()
    labels = menu.labels()
    check("cada IA mostra só os modelos e os níveis dela",
          "qwen3:8b" in labels and "Fable 5.2" not in labels
          and [b.text() for b in menu.segment_buttons] == ["Deslig.", "Ligada"], str(labels))
    check("os MCPs da conta só aparecem com o Claude",
          "MCPs da conta do Claude" not in window._settings_menu().labels())
    menu = window._skills_menu()
    check("poucas skills aparecem sem campo de busca", menu.labels() == ["/compact"] and menu.field is None)
    window._model_menu().trigger("Claude")
    chat.set_model("")
    chat.set_effort("")
    menu = window._skills_menu()
    labels = menu.labels()
    check("o seletor lista os comandos e as skills da IA em uso",
          len(labels) == 13 and labels[0] == "/compact" and "/skill-7" in labels and menu.field is not None, str(labels))
    menu.open_at(window.btn_skills, above=True)
    pump(0.15)
    menu.field.setText("número 7")
    check("a busca filtra pelo nome e pela descrição",
          [row.text for row in menu.rows if not row.isHidden()] == ["/skill-7"])
    shot("0f-skills", menu)
    menu.field.returnPressed.emit()
    check("Enter põe a skill no começo da mensagem", window.input.toPlainText() == "/skill-7 ", window.input.toPlainText())
    window.input.setPlainText("/skill-7 resuma este arquivo")
    window._use_skill("skill-3")
    check("escolher outra skill troca só o comando", window.input.toPlainText() == "/skill-3 resuma este arquivo")
    window.input.clear()
    menu = window._settings_menu()
    check("os ajustes do chat têm skills e MCPs da conta",
          "Usar skills" in menu.labels() and "MCPs da conta do Claude" in menu.labels())
    menu.trigger("Usar skills")
    with open(os.environ["CLAUDE_GESTURE_CONFIG"], encoding="utf-8") as fh:
        check("desligar as skills grava a escolha e reabre a conexão",
              settings.chat_skills is False and chat.reloaded == 1 and json.load(fh).get("chat_skills") is False)
    menu.trigger("Usar skills")
    check("ligar de novo volta ao padrão", settings.chat_skills is True and chat.reloaded == 2)
    menu.close()
    pump(0.05)

    # ------------------------------------------------- dicas e realce dos botões
    window.tips.show_for(window.btn_mic)
    pump(0.05)
    check("passar o mouse no microfone mostra a dica com o atalho",
          window.tips.window.isVisible() and window.tips.text.text() == "Falar"
          and window.tips.keys.isVisible() and window.tips.keys.text() == "Ctrl+Alt+F10",
          f"{window.tips.text.text()} | {window.tips.keys.text()}")
    shot("0d-dica", window.tips.window)
    window.tips.hide()
    window.tips.DELAY_MS = 30
    place = QPointF(5, 5)
    QApplication.sendEvent(window.btn_new, QEnterEvent(place, place, place))
    pump(0.15)
    check("a dica aparece sozinha depois de um instante com o mouse parado no botão",
          window.tips.window.isVisible() and window.tips.text.text() == "Nova conversa", window.tips.text.text())
    QApplication.sendEvent(window.btn_new, QEvent(QEvent.Type.Leave))
    pump(0.05)
    check("a dica some quando o mouse sai do botão", not window.tips.window.isVisible())
    normal = window.btn_attach.icon().cacheKey()
    QApplication.sendEvent(window.btn_attach, QEnterEvent(place, place, place))
    lit = window.btn_attach.icon().cacheKey()
    QApplication.sendEvent(window.btn_attach, QEvent(QEvent.Type.Leave))
    check("o ícone do botão acende com o mouse em cima e volta ao sair",
          lit != normal and window.btn_attach.icon().cacheKey() != lit)
    window.tips.hide()
    drags: list[int] = []
    window.header.drag_started.connect(lambda: drags.append(1))
    QTest.mousePress(window.header, Qt.MouseButton.LeftButton, pos=window.title.geometry().center())
    QTest.mouseRelease(window.header, Qt.MouseButton.LeftButton, pos=window.title.geometry().center())
    check("arrastar pelo cabeçalho move a janela", drags == [1], str(drags))

    window.show_commands()
    pump(0.2)
    info = window.info.toPlainText()
    check("menu abre os comandos", window.pages.currentIndex() == 1)
    check("comandos listam microfone e chat",
          "Ctrl+Alt+F10" in info and "Ctrl+Alt+F9" in info and "microfone" in info and "chat" in info)
    check("comandos listam marcar a tela e texto selecionado",
          "Ctrl+Alt+F7" in info and "Marca a tela" in info and "Ctrl+Alt+F6" in info)
    check("comandos listam os gestos", "Clique esquerdo" in info and "Joinha" in info)
    shot("2-comandos")
    window._show_page(0)
    pump(0.1)
    check("voltar retorna ao chat", window.pages.currentIndex() == 0)

    # ------------------------------------------------------------------ chat
    window.input.setPlainText("que horas são?")
    window._send()
    pump(0.2)
    check("Enviar manda o texto ao chat", chat.sent == ["que horas são?"] and window.input.toPlainText() == "")
    check_stop = window.btn_send.property("mode") == "stop" and window.btn_send.isEnabled()
    check("botão vira Parar durante a resposta", check_stop)
    check("boas-vindas somem com a primeira mensagem", window._empty is None)
    check("mascote pensa enquanto o Claude responde", window.mascot.mood == "thinking", window.mascot.mood)
    window._send_or_stop()
    check("Parar interrompe", chat.interrupted == 1)
    chat.tool_used.emit(describe("mcp__claude-gesture__screenshot", {}))
    chat.tool_used.emit(describe("PowerShell", {"command": "Get-Date"}))
    pump(0.1)
    check("ações seguidas ficam num grupo só, recolhido",
          window._tools is not None and len(window._tools.items) == 2 and not window._tools.expanded
          and "2 ações" in window._tools.head.text(), window._tools.head.text() if window._tools else "")
    group = window._tools
    group.head.click()
    pump(0.1)
    check("clique no grupo mostra todas as ações", group.expanded and "Ver a tela" in group.body.text())
    group.head.click()
    geometry = (window.frameGeometry(), window.mascot.mapToGlobal(window.mascot.rect().topLeft()))
    chat.assistant_delta.emit("São **15h**. ")
    pump(0.15)
    check("resposta aparece enquanto é escrita", window._stream is not None and "15h" in window._stream.raw)
    for piece in range(40):
        chat.assistant_delta.emit(f"Linha {piece} de uma resposta comprida que ocupa bastante espaço no painel. ")
        if piece % 8 == 0:
            pump(0.08)
    pump(0.2)
    check("janela e mascote não saem do lugar enquanto o Claude escreve",
          (window.frameGeometry(), window.mascot.mapToGlobal(window.mascot.rect().topLeft())) == geometry)
    bar = window.view.verticalScrollBar()
    check("a conversa rola sozinha até o fim", bar.maximum() > 0 and bar.value() >= bar.maximum() - 4,
          f"{bar.value()}/{bar.maximum()}")
    chat.assistant_delta.emit("Quer que eu")
    chat.finish("São **15h**. Quer que eu abra o calendário?")
    pump(0.2)
    log = window.transcript_text()
    check("conversa aparece no painel",
          "que horas são?" in log and "abra o calendário?" in log and "Ver a tela" in log
          and log.count("15h") == 1, log[-200:])
    check("mascote fala a resposta", window.mascot.mood in ("talking", "idle") and window._talk_until > 0)
    check("comando do terminal é descrito", describe("PowerShell", {"command": "Get-Process"})
          == "Executar no PowerShell: Get-Process")

    # ------------------------------------------------------------ microfone
    window._on_mic_event(("speech",))
    check("botão do microfone mostra que está gravando",
          window.btn_mic.property("recording") == "true" and not window.level.isHidden())
    window._on_mic_event(("text", "abra o bloco de notas"))
    pump(0.2)
    check("fala transcrita é enviada sozinha", chat.sent[-1] == "abra o bloco de notas" and window.btn_mic.property("recording") == "false",
          str(chat.sent))
    chat.finish("Pronto.")
    window._on_mic_event(("error", "O Windows não deixou abrir o microfone."))
    pump(0.1)
    check("erro do microfone explica e oferece as configurações",
          "Abrir as configurações do microfone" in window.transcript_text())

    # ---------------------------------------------------------- marcar a tela
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QGuiApplication

    from claude_gesture_mcp.annotate import AnnotationOverlay

    results_seen: list = []
    overlay = AnnotationOverlay(QGuiApplication.primaryScreen())
    overlay.finished.connect(results_seen.append)
    overlay.show()
    pump(0.3)
    overlay.add_mark(QRect(200, 180, 320, 140), "troque este título")
    overlay.add_mark(QRect(700, 400, 44, 44), "o que é este botão?")
    pump(0.2)
    if shots:
        overlay.grab().save(str(shots / "5-marcar.png"))
    overlay.accept()
    pump(0.2)
    check("marcações voltam com as regiões", bool(results_seen) and results_seen[0] is not None
          and len(results_seen[0]["marks"]) == 2)
    window._on_annotation(results_seen[0])
    pump(0.3)
    sent = chat.sent[-1]
    check("marcações comentadas são enviadas ao Claude",
          "Marquei 2 região" in sent and "1. troque este título" in sent and "2. o que é este botão?" in sent, sent[:200])
    check("vão a captura e um recorte por marcação", len(chat.images[-1]) == 3
          and all(img[:2] == b"\xff\xd8" for img in chat.images[-1]), str(len(chat.images[-1])))
    check("coordenadas na escala do screenshot", "screenshot(monitor=" in sent and "região (" in sent)
    chat.finish("Troquei.")

    overlay = AnnotationOverlay(QGuiApplication.primaryScreen())
    overlay.finished.connect(results_seen.append)
    overlay.show()
    pump(0.2)
    overlay.add_mark(QRect(100, 100, 200, 80))
    overlay.accept()
    pump(0.2)
    before = len(chat.sent)
    window._on_annotation(results_seen[-1])
    pump(0.2)
    check("marcação sem comentário fica anexada, esperando o pedido",
          len(chat.sent) == before and len(window._attachments) == 1 and not window.attach_row.isHidden())
    shot("6-anexo")
    window.input.setPlainText("resuma isto")
    window._send()
    pump(0.2)
    check("anexo vai junto com a mensagem seguinte",
          "Marquei 1 região" in chat.sent[-1] and chat.sent[-1].endswith("resuma isto") and len(chat.images[-1]) == 2
          and not window._attachments)
    chat.finish("Resumo pronto.")
    window.attach("Texto selecionado: abc", "Texto selecionado por mim na tela:\n<<<\nabc\n>>>")
    window._remove_attachment(0)
    check("anexo pode ser removido", not window._attachments and window.attach_row.isHidden())
    overlay = AnnotationOverlay(QGuiApplication.primaryScreen())
    overlay.finished.connect(results_seen.append)
    overlay.show()
    pump(0.1)
    overlay.cancel()
    pump(0.1)
    check("Esc cancela a marcação", results_seen[-1] is None)

    # ------------------------------------------------- conversas guardadas
    chat.session_changed.emit("sessao-1")
    first_id = window.chat_data["id"]
    window.btn_new.click()
    pump(0.1)
    check("nova conversa limpa o painel e reinicia o chat",
          chat.resets == 1 and chat.resumed == [None] and "que horas são?" not in window.transcript_text()
          and window._empty is not None)
    window.input.setPlainText("oi")
    window._send()
    chat.finish("Olá!")
    pump(0.1)
    check("botão volta a Enviar", window.btn_send.property("mode") == "send")
    window.btn_list.click()
    pump(0.2)
    saved = window.store.list()
    check("botão de conversas abre a lista", window.pages.currentIndex() == 2)
    check("lista tem as duas conversas, a atual primeiro",
          [c["title"] for c in saved] == ["oi", "que horas são?"], str(saved))
    shot("7-conversas")
    rows = chat_rows()
    texts = [label.text() for label in window.pages.currentWidget().findChildren(QLabel)]
    check("a lista agrupa por dia e marca a conversa aberta",
          len(rows) == 2 and "HOJE" in texts and texts.count("aberta agora") == 1
          and any("2 mensagens" in t for t in texts), str(texts))
    old_row = next(row for row in rows if row.property("chat_id") == first_id)
    spy = PressSpy()
    window.installEventFilter(spy)
    QTest.mouseClick(old_row, Qt.MouseButton.LeftButton, pos=QPoint(40, old_row.height() // 2))
    window.removeEventFilter(spy)
    pump(0.2)
    check("o clique numa conversa fica na linha, não sobe para a janela (onde virava arrasto)", spy.count == 0,
          str(spy.count))
    log = window.transcript_text()
    check("abrir uma conversa antiga traz as mensagens de volta",
          window.pages.currentIndex() == 0 and "que horas são?" in log and "Resumo pronto." in log
          and "Olá!" not in log, log[-120:])
    check("o Claude retoma a conversa antiga com a memória dela", chat.resumed[-1] == "sessao-1", str(chat.resumed))
    check("imagem da marcação volta com a conversa",
          any(m.get("image") and os.path.exists(m["image"]) for m in window.chat_data["messages"]))
    window.input.setPlainText("e amanhã?")
    window._send()
    chat.finish("Amanhã também.")
    pump(0.1)
    check("conversa retomada continua sendo gravada",
          "e amanhã?" in json.dumps(window.store.load(first_id), ensure_ascii=False)
          and window.store.list()[0]["id"] == first_id)
    other = next(c["id"] for c in window.store.list() if c["id"] != first_id)
    window.btn_list.click()
    pump(0.2)
    trash = next(row for row in chat_rows() if row.property("chat_id") == other).delete_button
    QTest.mouseClick(trash, Qt.MouseButton.LeftButton)
    pump(0.1)
    check("o primeiro clique na lixeira só pede confirmação",
          trash.text() == "Apagar?" and trash.property("armed") == "true" and len(window.store.list()) == 2,
          trash.text())
    shot("7b-apagar")
    QTest.mouseClick(trash, Qt.MouseButton.LeftButton)
    pump(0.1)
    check("apagar remove a conversa da lista", [c["id"] for c in window.store.list()] == [first_id])
    check("depois de apagar, a lista mostra só a que sobrou",
          [row.property("chat_id") for row in chat_rows()] == [first_id])
    window._new_chat()
    window.input.setPlainText("oi")
    window._send()
    chat.finish("Olá!")
    pump(0.1)

    # ------------------------------------------------------ tamanho da interface
    anchor = window.frameGeometry().bottomRight()
    before = (window.panel.width(), window.mascot.width(), window.input.font().pixelSize())
    window.input.setPlainText("rascunho")
    window.set_scale(1.3)
    pump(0.3)
    after = (window.panel.width(), window.mascot.width(), window.input.font().pixelSize())
    check("aumentar a interface aumenta painel, mascote e letras", all(a > b for a, b in zip(after, before)),
          f"{before} -> {after}")
    check("canto inferior direito não se move ao mudar o tamanho", window.frameGeometry().bottomRight() == anchor,
          f"{window.frameGeometry().bottomRight()} != {anchor}")
    check("conversa e rascunho continuam depois de mudar o tamanho",
          "Olá!" in window.transcript_text() and window.input.toPlainText() == "rascunho" and window._empty is None)
    with open(os.environ["CLAUDE_GESTURE_CONFIG"], encoding="utf-8") as fh:
        check("tamanho fica gravado na configuração", json.load(fh).get("mascot_scale") == 1.3)
    shot("9-grande")
    window.set_scale(1.0)
    window.input.clear()
    pump(0.3)
    width, height = window.panel.width(), window.panel.height()
    spot = window.mascot.mapToGlobal(window.mascot.rect().bottomRight())
    corner = window.panel.mapToGlobal(window.panel.rect().bottomRight())
    window._on_grip(-5, -5)
    pump(0.05)
    frozen, seen, steady = window.geometry(), set(), True
    for step in range(1, 17):
        window._on_grip(-5 * step, -40 * step // 16)
        pump(0.02)
        seen.add(window.panel.width())
        steady = steady and window.geometry() == frozen \
            and window.mascot.mapToGlobal(window.mascot.rect().bottomRight()) == spot \
            and window.panel.mapToGlobal(window.panel.rect().bottomRight()) == corner
    check("durante o arrasto do canto a janela não muda e o mascote não sai do lugar", steady and len(seen) > 8,
          f"{len(seen)} larguras, janela {window.geometry()} x {frozen}")
    window._on_grip_done()
    pump(0.3)
    check("ao soltar, a janela volta a servir no conteúdo e o mascote continua no lugar",
          window.size() == window.layout().sizeHint()
          and window.mascot.mapToGlobal(window.mascot.rect().bottomRight()) == spot,
          f"{window.size()} {window.layout().sizeHint()}")
    check("arrastar o canto muda o tamanho do painel",
          # numa tela baixa (como a do CI) a altura para no limite que cabe na tela
          (window.panel.width(), window.panel.height()) == (width + 80, min(height + 40, window._limits()[3]))
          and window.view.content_width > 380, f"{window.panel.size()} {window.view.content_width}")
    check("canto inferior direito não se move ao redimensionar", window.frameGeometry().bottomRight() == anchor)
    window._on_grip(80, 40)
    window._on_grip_done()
    pump(0.3)

    # ------------------------------------------------------------ aprovações
    chat.permission_requested.emit(7, "type_text", describe("mcp__claude-gesture__type_text", {"text": "olá"}))
    pump(0.2)
    check("pedido de aprovação aparece", window.approval.isVisible() and "Digitar" in window.approval_text.text())
    check("mascote pergunta", window.mascot.mood == "asking", window.mascot.mood)
    shot("3-aprovacao")
    window._decide(False)
    pump(0.2)
    check("Negar responde ao chat", chat.resolved == [(7, False, False)], str(chat.resolved))
    check("pedido some depois da resposta", not window.approval.isVisible())

    # ------------------------------------------- gestos (câmera e mão simuladas)
    script.hands = [hand(OPEN)]
    window.engine.start(show_preview=True, control=False)
    pump(1.2)
    st = window.engine.snapshot_state()
    check("motor roda dentro do mascote", st["running"] and st["pose"] == "open_palm", str(st))
    check("câmera aparece no painel", window.camera_view.isVisible() and not window.camera_view.pixmap().isNull())
    check("mascote copia a mão aberta", window.mascot._targets == [1.0] * 5, str(window.mascot._targets))
    check("estado dos gestos no painel", "mão aberta" in window.status.toolTip(), window.status.toolTip())
    shot("1-painel")
    script.hands = [hand(FIST)]
    pump(0.6)
    check("mascote fecha a mão com o punho", window.mascot._targets[1:] == [0.0] * 4, str(window.mascot._targets))

    chat.permission_requested.emit(8, "mouse_click", "Clicar (left) em (10, 20)")
    pump(0.6)
    check("aprovação também vira pergunta por gesto",
          (window.engine.snapshot_state()["ask_prompt"] or "").startswith("Permitir?"))
    window._decide(True, always=True)
    pump(0.5)
    check("Sempre responde ao chat", chat.resolved[-1] == (8, True, True), str(chat.resolved))
    check("pergunta por gesto encerra com o clique", window.engine.snapshot_state()["ask_prompt"] is None)

    check("pose de teste é indicador + mínimo", analyze_hand(hand(ROCK)).pose == "rock", analyze_hand(hand(ROCK)).pose)
    script.hands = [hand(ROCK)]
    pump(1.2)
    check("indicador + mínimo abre o microfone", len(dictations) == 1, str(len(dictations)))
    import threading as _threading

    talking = _threading.Thread(target=time.sleep, args=(1.6,))
    talking.start()
    window.recorder._thread = talking  # microfone gravando
    window._command_t = 0.0
    script.hands = []
    pump(0.3)
    script.hands = [hand(ROCK)]
    pump(1.1)
    check("o mesmo gesto visto de novo durante a fala não corta a gravação", len(dictations) == 1,
          str(len(dictations)))
    talking.join()
    script.hands = []
    pump(0.2)

    # ----------------------------------------------------- canal com o servidor
    import claude_gesture_mcp.server as server

    done: dict = {}

    def remote() -> None:  # numa thread, como as ferramentas do servidor
        try:
            r = server.rt()
            done["remote"] = getattr(r.engine, "is_remote", False)
            done["status"] = server.gestures_status()
            done["frame"] = r.engine.grab_frame().shape
            done["configure"] = server.gestures_configure(click_ratio=0.5, save=False)
            done["show"] = server.mascot_show(message="Terminei a planilha.")
            done["stop"] = server.gestures_stop()
        except Exception as exc:
            done["error"] = f"{type(exc).__name__}: {exc}"

    import threading

    window._set_panel(False)
    pump(0.2)
    spot = window.mascot.mapToGlobal(window.mascot.rect().bottomRight())
    worker = threading.Thread(target=remote)
    worker.start()
    while worker.is_alive():
        pump(0.05)
    pump(0.4)
    check("servidor sem erro", "error" not in done, done.get("error", ""))
    check("servidor usa o motor do mascote", done.get("remote") is True)
    check("gestures_status vem do mascote", "Gestos ligados" in done.get("status", ""), done.get("status", "")[:80])
    check("foto da câmera vem do mascote", done.get("frame") == (480, 640, 3), str(done.get("frame")))
    check("gestures_configure chega ao motor do mascote", window.engine.logic.click_ratio == 0.5)
    check("recado do Claude aparece no balão",
          window.balloon.isVisible() and "planilha" in window.balloon.text(), window.balloon.text())
    check("o balão não tira o mascote do lugar",
          window.mascot.mapToGlobal(window.mascot.rect().bottomRight()) == spot)
    shot("4-minimizado")
    check("gestures_stop desliga o motor do mascote", not window.engine.running)
    pump(0.3)
    check("câmera some do painel com os gestos desligados", window.camera_view.isHidden())

    # A memória da conversa fica na IA que a criou: trocar no meio começa outra conversa.
    window._set_panel(True)
    if not window.chat_data["messages"]:
        window.input.setPlainText("oi")
        window._send()
        chat.finish("Olá!")
        pump(0.1)
    before_id = window.chat_data["id"]
    window._pick_provider("ollama")
    pump(0.1)
    check("trocar de IA no meio de uma conversa abre uma conversa nova",
          chat.provider == "ollama" and window.chat_data["id"] != before_id and not window.chat_data["messages"],
          f"{window.chat_data['id']} / {before_id}")
    check("a conversa antiga continua guardada", any(item["id"] == before_id for item in window.store.list()))
    window._pick_provider("claude")

    try:
        ipc.CompanionServer(TMP, window.handle_ipc)
        second = True
    except OSError:
        second = False
    check("segundo mascote é recusado", not second)

    window.quit()
    check("fechar remove o registro do mascote", ipc.read_info(TMP) is None)

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} verificações passaram")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
