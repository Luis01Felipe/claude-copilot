"""Teste do mascote: janela, chat simulado, aprovações e o canal com os servidores MCP.

Não usa a câmera real, não mexe no mouse e não chama o Claude: a câmera, o detector de
mãos e o chat são simulados. Grava capturas da janela na pasta dada em --shots.

    .venv\\Scripts\\python.exe tests\\test_mascot.py [--shots PASTA]
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import tempfile
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

TMP = tempfile.mkdtemp(prefix="piu-mascot-")
os.environ["PIU_CONFIG"] = os.path.join(TMP, "config.json")  # o teste não toca no config.json real
with open(os.environ["PIU_CONFIG"], "w", encoding="utf-8") as _fh:
    json.dump({"log_dir": TMP}, _fh)

import mediapipe as mp  # noqa: E402
import shiboken6  # noqa: E402
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt, Signal  # noqa: E402
from PySide6.QtGui import QColor, QEnterEvent, QImage, QKeyEvent, QPainter, QTextCursor  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QWidget  # noqa: E402

from piu import companion as companion_module  # noqa: E402
from piu import desks, ipc, mcpservers, shortcuts, stt, ui  # noqa: E402
from piu.chat import describe  # noqa: E402
from piu.companion import ReplyText, ClickFrame, Companion  # noqa: E402
from piu.config import Settings  # noqa: E402
from piu.gesture_logic import analyze_hand  # noqa: E402
from piu.providers import Catalog, ModelInfo, ProviderStatus, SkillInfo  # noqa: E402
import hidden_desktop  # noqa: E402
from smoke_mcp import check, results  # noqa: E402
from test_engine import FakeCamera, Script  # noqa: E402
from test_logic import FIST, OPEN, POINTING, VICTORY, frame_hands, hand, thumbs  # noqa: E402

ROCK = {k: v for k, v in FIST.items() if k not in (8, 7, 6, 20, 19, 18)}


class NoRealInput(QObject):
    """Engole o mouse e o teclado de verdade numa janela do teste. A marcação cobre a tela inteira por
    vários segundos: sem isto, um clique do usuário durante o teste vira uma marcação a mais."""

    KINDS = (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick,
             QEvent.Type.MouseMove, QEvent.Type.KeyPress, QEvent.Type.KeyRelease, QEvent.Type.Wheel)

    def eventFilter(self, _watched, event) -> bool:
        return event.type() in self.KINDS and event.spontaneous()

    def shield(self, window) -> None:
        for widget in [window, *window.findChildren(QWidget)]:
            widget.installEventFilter(self)


class FakeChat(QObject):
    assistant_delta = Signal(str)
    assistant_text = Signal(str)
    tool_used = Signal(str)
    permission_requested = Signal(int, str, str)
    permission_closed = Signal(int)
    question_requested = Signal(int, object)
    question_closed = Signal(int)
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
        self.contexts: list[str] = []  # o bloco de contexto que acompanhou cada mensagem
        self.auto = False
        self.images: list[list[bytes]] = []
        self.resets = 0
        self.resolved: list[tuple] = []
        self.answered: list[tuple] = []  # (id, respostas) de cada pergunta respondida
        self.interrupted = 0
        self.quick: list[bool] = []  # cada mensagem foi pedida ao modelo rápido do modo conversa?
        self.profile: tuple | None = ("haiku", "medium")

    def quick_profile(self):
        return self.profile

    def set_auto(self, auto: bool) -> None:
        self.auto = bool(auto)
        self.catalog_changed.emit()

    def send(self, text: str, images=None, context: str = "", quick: bool = False) -> None:
        self.sent.append(text)
        self.quick.append(quick)
        self.contexts.append(context)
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

    def answer(self, request_id: int, answers) -> None:
        self.answered.append((request_id, answers))
        self.question_closed.emit(request_id)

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
    hidden_desktop.protect()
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
    shortcuts.pinned_folder = lambda: Path(TMP) / "fixados"  # nem os atalhos fixados na barra de tarefas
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

    check("o mascote não chama o teclado virtual nem a barrinha de digitação por voz do Windows",
          QApplication.testAttribute(Qt.ApplicationAttribute.AA_DisableNativeVirtualKeyboard))

    # ---- o quadro de passagem ao abrir o painel: o mascote sobre fundo transparente, nunca num quadrado
    snap = companion_module._snapshot(window.mascot)
    last = (snap.width() - 1, snap.height() - 1)
    check("o retrato do mascote tem os cantos transparentes",
          all(snap.pixelColor(x, y).alpha() == 0 for x, y in ((0, 0), (last[0], 0), (0, last[1]), last))
          and any(snap.pixelColor(x, snap.height() // 2).alpha() == 255 for x in range(snap.width())),
          str(snap.pixelColor(0, 0).name(QColor.NameFormat.HexArgb)))
    frames: list = []
    real_present = companion_module._present

    def keep_frame(hwnd, image, x, y):
        frames.append(image.copy())
        return real_present(hwnd, image, x, y)

    companion_module._present = keep_frame
    try:
        window.mascot.clicked.emit()
        pump(0.2)
        window.mascot.clicked.emit()
        pump(0.2)
    finally:
        companion_module._present = real_present
    spot, ratio = window._mascot_spot, window.devicePixelRatioF()
    opening = frames[-1] if frames else None
    if opening is not None and spot is not None:
        left = opening.width() - round(spot.x() * ratio)
        top = opening.height() - round(spot.y() * ratio)
        check("ao abrir o painel, o quadro de passagem não pinta fundo em volta do mascote",
              opening.pixelColor(left + 1, top + 1).alpha() == 0 and opening.pixelColor(0, 0).alpha() == 0,
              opening.pixelColor(left + 1, top + 1).name(QColor.NameFormat.HexArgb))
    else:
        check("ao abrir o painel, a troca de quadro passa pelo retrato transparente", False, f"{len(frames)} quadros")

    # ---- cabeçalho: título e linha de estado, em várias escalas
    real_state, real_snapshot = window.state, window.engine.snapshot_state

    def gestures_on():
        state = dict(real_snapshot())
        state.update(running=True, show_preview=False, pose="open", status="Gestos ligados", error=None,
                     fingers=None, color="green")
        return state

    old_title, old_name = window.chat_data.get("title") or "", window.settings.mascot_name
    long_title = "Ação: índice da planilha de medições do bloco C, com fórmulas e gráficos"
    for scale in (min(companion_module.SCALES), 1.0, max(companion_module.SCALES)):
        window.set_scale(scale)
        pump(0.2)
        window.settings.mascot_name = "Ícaro Gesto da Silva Júnior"[:24]
        window._refresh()
        pump(0.05)
        alone = (window.header.height(), window.title.geometry())
        heights = {"só o título": alone[0]}
        for name, change in (("gestos ligados", lambda: setattr(window.engine, "snapshot_state", gestures_on)),
                             ("IA pausada", lambda: setattr(window, "state", types.SimpleNamespace(paused=True)))):
            change()
            window._refresh()
            pump(0.05)
            heights[name] = window.header.height()
            title, status = window.title.geometry(), window.status.geometry()
            check(f"{scale}: com {name}, título e estado não se sobrepõem e cabem no cabeçalho",
                  window.status.isVisible() and status.top() >= title.bottom() + 1
                  and window.titles.height() <= window.header.height()
                  and title.height() + status.height() <= window.titles.height(), f"{title} {status}")
            window.engine.snapshot_state, window.state = real_snapshot, real_state
        window._refresh()
        pump(0.05)
        check(f"{scale}: a linha de estado aparecer ou sumir não muda a altura do cabeçalho",
              len(set(heights.values())) == 1 and window.header.height() == alone[0], str(heights))
        metrics = window.title.fontMetrics()
        top, bottom = companion_module.ink_margins(metrics)
        margins = window.title.contentsMargins()
        check(f"{scale}: acentos e pernas das letras do título não são cortados",
              (margins.top(), margins.bottom()) == (top, bottom)
              and window.title.height() >= metrics.height() + top + bottom
              and window.title.height() >= metrics.tightBoundingRect(companion_module.INK_SAMPLE).height(),
              f"altura {window.title.height()}, tinta {metrics.tightBoundingRect(companion_module.INK_SAMPLE)}")
        check(f"{scale}: o nome de 24 letras cabe inteiro", window.title.text() == window.title.full(),
              window.title.text())
        window.chat_data["title"] = long_title
        window._refresh()
        pump(0.05)
        check(f"{scale}: o título longo termina em reticências e a dica mostra ele inteiro",
              window.title.text().endswith("…") and window.title.toolTip() == long_title
              and metrics.horizontalAdvance(window.title.text()) <= window.title.contentsRect().width(),
              window.title.text())
        window.chat_data["title"] = old_title
    window.settings.mascot_name = old_name  # antes de voltar a escala: a montagem nova já sai com o nome certo
    window.set_scale(1.0)
    pump(0.2)
    window._refresh()
    shot("0a-cabecalho")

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
    check("botão + do compositor oferece marcar a tela, anexar arquivo, a seleção e skills",
          len(labels) == 4 and "Marcar a tela" in labels[0] and labels[1] == "Anexar arquivo"
          and "Usar a seleção" in labels[2] and labels[3] == "Skills", str(labels))
    menu.open_at(window.btn_attach, above=True)
    pump(0.15)
    shot("0c-anexar", menu)
    menu.close()
    pump(0.05)

    # ---------------------------------------- IA, modelo, inteligência e skills
    check("o botão do compositor mostra o modelo em uso", window.btn_model.text() == "Opus 5.5", window.btn_model.text())
    check("o campo convida a falar com o Piu, qualquer que seja a IA", window.input.placeholderText() == "Fale com o Piu…",
          window.input.placeholderText())
    menu = window._model_menu()
    labels = menu.labels()
    rows = {row.text: row for row in menu.rows}
    check("o menu do modelo é curto: os modelos atuais e, no fim, a inteligência e a IA",
          labels == ["Padrão (Opus 5.5)", "Fable 5.2", "Haiku 5.5", "Mais modelos", "Inteligência", "Permissões",
                     "IA"], str(labels))
    # ---- modo automático: a IA para de perguntar a cada passo
    check("as permissões começam perguntando antes", rows["Permissões"].value == "Perguntar" and not chat.auto)
    page = window._model_menu("permission")
    options = {row.text: row for row in page.rows}
    check("a lista de permissões tem os dois modos, com o atual marcado",
          page.labels() == ["Perguntar antes", "Automático"] and options["Perguntar antes"].selected is True
          and options["Automático"].selected is False and "claude" in options["Automático"].search, str(page.labels()))
    page.open_at(window.btn_model, above=True, align_right=True)
    pump(0.15)
    shot("0e-permissoes", page)
    page.trigger("Automático")
    pump(0.15)
    check("escolher Automático liga o modo no chat e avisa como pausar",
          chat.auto is True and "Ctrl+Alt+F12" in window.mic_hint.full(), window.mic_hint.full())
    window._clear_hint(window.mic_hint.full())
    pump(0.1)
    check("o botão do modelo mostra que a IA está no modo automático",
          window.btn_model.text().endswith("Auto") and window.btn_model.property("auto") == "true"
          and "modo automático" in window.btn_model.property("tip"), window.btn_model.text())
    check("o menu passa a mostrar Automático", {r.text: r for r in window._model_menu().rows}["Permissões"].value
          == "Automático")
    window._model_menu("permission").trigger("Perguntar antes")
    pump(0.15)
    check("voltar a perguntar antes desliga o modo e tira a marca do botão",
          chat.auto is False and "Auto" not in window.btn_model.text() and window.btn_model.property("auto") == "false",
          window.btn_model.text())
    window._clear_hint(window.mic_hint.full())
    pump(0.1)
    check("o modelo em uso fica marcado e as escolhas em vigor aparecem ao lado",
          rows["Padrão (Opus 5.5)"].selected is True and rows["Fable 5.2"].selected is False
          and rows["Inteligência"].value == "Automática" and rows["IA"].value == "Claude",
          f"{rows['Inteligência'].value} | {rows['IA'].value}")
    check("as versões antigas ficam em Mais modelos", window._model_menu("more").labels() == ["Opus 4.6"],
          str(window._model_menu("more").labels()))
    menu.open_at(window.btn_model, above=True, align_right=True)
    pump(0.15)
    shot("0e-modelo", menu)
    edge = window.btn_model.mapToGlobal(QPoint(window.btn_model.width(), 0))
    check("o menu abre acima do botão do modelo, alinhado à direita dele",
          abs(menu.frameGeometry().right() - edge.x()) <= 2 and menu.frameGeometry().bottom() < edge.y(),
          f"{menu.frameGeometry()} x {edge}")
    menu.trigger("Inteligência")
    pump(0.15)
    popup = QApplication.activePopupWidget()
    check("a linha Inteligência troca o menu pela lista de níveis",
          getattr(popup, "page", "") == "effort"
          and popup.labels() == ["Automática", "Baixa", "Média", "Alta", "Extra", "Máxima"],
          str(popup.labels() if popup else None))
    shot("0e-inteligencia", popup)
    popup.back.clicked.emit()
    pump(0.15)
    popup = QApplication.activePopupWidget()
    check("o topo da lista volta para os modelos", getattr(popup, "page", "") == "models")
    popup.trigger("IA")
    pump(0.15)
    popup = QApplication.activePopupWidget()
    labels = popup.labels()
    rows = {row.text: row for row in popup.rows}
    check("a linha IA lista as IAs e o Procurar de novo",
          labels == ["Claude", "Codex", "Ollama", "LM Studio", "Procurar de novo"], str(labels))
    check("IA que a máquina não tem fica desligada e diz o motivo",
          rows["Codex"].property("off") == "true" and "npm" in rows["Codex"].search
          and rows["Ollama"].property("off") == "false")
    check("a IA em uso fica marcada", rows["Claude"].selected is True and rows["Ollama"].selected is False)
    shot("0e-ia", popup)
    popup.close()
    pump(0.05)
    window._model_menu().trigger("Fable 5.2")
    check("escolher o modelo muda o chat e o botão",
          chat.model == "claude-fable-5-2" and window.btn_model.text() == "Fable 5.2", window.btn_model.text())
    window._model_menu("effort").trigger("Alta")
    check("escolher a inteligência muda o chat e o botão",
          chat.effort == "high" and window.btn_model.text() == "Fable 5.2 · Alta", window.btn_model.text())
    check("o nível em uso fica marcado na lista e aparece no menu",
          [row.text for row in window._model_menu("effort").rows if row.selected] == ["Alta"]
          and next(row for row in window._model_menu().rows if row.text == "Inteligência").value == "Alta")
    window._model_menu().trigger("Haiku 5.5")
    check("os níveis acompanham o modelo escolhido",
          window._model_menu("effort").labels() == ["Automática", "Baixa", "Média", "Alta"])
    window._model_menu("more").trigger("Opus 4.6")
    check("um modelo antigo em uso aparece ao lado de Mais modelos",
          chat.model == "claude-opus-4-6"
          and next(row for row in window._model_menu().rows if row.text == "Mais modelos").value == "Opus 4.6")
    window._model_menu("provider").trigger("Procurar de novo")
    check("Procurar de novo recarrega as IAs e os modelos", chat.refreshed == 1)
    window._model_menu("provider").trigger("Codex")
    check("IA indisponível não é escolhida", chat.provider == "claude")
    window._model_menu("provider").trigger("Ollama")
    pump(0.05)
    check("trocar de IA muda o chat e o botão, e o convite continua com o Piu",
          chat.provider == "ollama" and window.btn_model.text().startswith("Ollama · qwen3")
          and window.input.placeholderText() == "Fale com o Piu…",
          f"{window.btn_model.text()} | {window.input.placeholderText()}")
    labels = window._model_menu().labels()
    check("cada IA mostra só os modelos e os níveis dela",
          labels == ["qwen3:8b", "gemma3:4b", "Inteligência", "Permissões", "IA"]
          and "difícil de desfazer" in window._model_menu("permission").rows[1].search
          and window._model_menu("effort").labels() == ["Desligada", "Ligada"], str(labels))
    check("os MCPs da conta só aparecem com o Claude",
          "MCPs da conta do Claude" not in window._settings_menu().labels())
    menu = window._skills_menu()
    check("poucas skills aparecem sem campo de busca", menu.labels() == ["/compact"] and menu.field is None)
    window._model_menu("provider").trigger("Claude")
    chat.set_model("")
    chat.set_effort("")
    menu = window._skills_menu()
    labels = menu.labels()
    check("o seletor lista os comandos e as skills da IA em uso",
          len(labels) == 13 and labels[0] == "/compact" and "/skill-7" in labels and menu.field is not None, str(labels))
    window._attach_menu().trigger("Skills")
    pump(0.15)
    menu = QApplication.activePopupWidget()
    check("a linha Skills do + abre a lista de skills, com a busca e a volta para o +",
          menu is not None and menu.field is not None and menu.back is not None and len(menu.rows) == 13)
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
    check("o compositor não tem mais um botão só para as skills", not hasattr(window, "btn_skills"))

    # --------------------------------------------------- skills pelo "/"
    window.input.focus_changed.emit(True)
    window.input.setPlainText("/")
    pump(0.1)
    check('digitar "/" abre a lista de skills e comandos, os comandos primeiro',
          window.slash.isVisible() and len(window.slash.names) == 13 and window.slash.names[0] == "compact",
          str(window.slash.names))
    top = window.composer.mapTo(window.panel, QPoint(0, 0))
    check("a lista fica logo acima do campo, da largura dele",
          window.slash.geometry().bottom() < top.y() and window.slash.width() == window.composer.width()
          and window.slash.geometry().top() > window.header.geometry().bottom(), str(window.slash.geometry()))
    window.input.setPlainText("/skill-1")
    pump(0.1)
    check("o que vem depois da barra filtra a lista",
          window.slash.names == ["skill-1", "skill-10", "skill-11"], str(window.slash.names))
    QTest.keyClick(window.input, Qt.Key.Key_Down)
    check("as setas andam pela lista sem tirar o cursor do campo",
          window.slash.current() == "skill-10" and window.slash.rows[1].property("current") == "true")
    shot("0g-barra")
    sent = len(chat.sent)
    QTest.keyClick(window.input, Qt.Key.Key_Return)
    pump(0.05)
    check("Enter escolhe a skill em vez de enviar a mensagem",
          window.input.toPlainText() == "/skill-10 " and len(chat.sent) == sent and not window.slash.isVisible(),
          window.input.toPlainText())
    window.input.setPlainText("/sk")
    pump(0.05)
    window.slash.rows[2].clicked.emit()
    check("clicar numa linha da lista também escolhe",
          window.input.toPlainText() == f"/{window.slash.names[2]} " and not window.slash.isVisible(),
          window.input.toPlainText())
    window.input.setPlainText("/sk")
    QTest.keyClick(window.input, Qt.Key.Key_Escape)
    window.input.setPlainText("/ski")
    pump(0.05)
    check("Esc fecha a lista sem minimizar o painel, e ela não volta nesse comando",
          not window.slash.isVisible() and window.panel.isVisible())
    window.input.setPlainText("texto com / no meio")
    check("uma barra no meio do texto não abre a lista", not window.slash.isVisible())
    window.input.clear()
    menu = window._settings_menu()
    check("os ajustes do chat têm skills e MCPs da conta",
          "Usar skills" in menu.labels() and "MCPs da conta do Claude" in menu.labels())
    menu.trigger("Usar skills")
    with open(os.environ["PIU_CONFIG"], encoding="utf-8") as fh:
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
    window.tips.show_for(window.mascot)  # uma dica larga antes de uma curta
    pump(0.05)
    wide = window.tips.window.width()
    window.tips.show_for(window.btn_mic)
    pump(0.05)
    tip = window.tips.window.frameGeometry()
    middle = window.btn_mic.mapToGlobal(QPoint(window.btn_mic.width() // 2, 0))
    check("a dica fica centrada em cima do botão, mesmo depois de uma dica mais larga",
          tip.width() < wide and abs(tip.center().x() - middle.x()) <= 2 and tip.bottom() < middle.y(),
          f"{tip} x {middle}, antes {wide}")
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
    check("comandos listam os gestos",
          "Moldura com as duas mãos" in info and "Passar a mão aberta" in info and "Indicador + mínimo" in info
          and "Joinha" in info and "Clique esquerdo" not in info)
    shot("2-comandos")
    window._show_page(0)
    pump(0.1)
    check("voltar retorna ao chat", window.pages.currentIndex() == 0)

    # ------------------------------------------------------------------ chat
    window.input.setPlainText("que horas são?")
    window._send()
    pump(0.2)
    check("Enviar manda o texto ao chat", chat.sent == ["que horas são?"] and window.input.toPlainText() == "")
    # ---- contexto: a IA sabe em que tela está, o que o usuário usava e o modo de permissões
    where = window.where()
    monitors = [m for m in companion_module.screen_mod.list_monitors() if not m["all"]]
    check("o mascote sabe em que monitor está, na numeração das capturas",
          where.get("monitor") in [m["index"] for m in monitors] and where.get("monitors") == len(monitors)
          and tuple(where.get("size") or ()) in [(m["width"], m["height"]) for m in monitors], str(where))
    check("a mensagem leva o contexto: a tela do mascote e o modo de permissões",
          f"monitor {where.get('monitor')}" in chat.contexts[-1] and "modo perguntar antes" in chat.contexts[-1]
          and "ditada" not in chat.contexts[-1], chat.contexts[-1])
    check("o contexto não aparece na conversa", "monitor" not in window.transcript_text().lower())
    pair = [{"index": 0, "left": -1920, "top": 0, "width": 3840, "height": 1080, "all": True, "primary": False},
            {"index": 1, "left": 0, "top": 0, "width": 1920, "height": 1080, "all": False, "primary": True},
            {"index": 2, "left": -1920, "top": 0, "width": 1920, "height": 1080, "all": False, "primary": False}]
    check("o monitor do mascote é o que contém o mascote, mesmo à esquerda do primário",
          companion_module._monitor_at(-300, 900, pair)["index"] == 2
          and companion_module._monitor_at(1800, 1000, pair)["index"] == 1
          and companion_module._monitor_at(5000, 10, pair) is None)
    check("o servidor pergunta ao mascote em que tela ele está",
          ipc.call(TMP, "ui", "where") == where, str(ipc.call(TMP, "ui", "where")))
    from piu import server as server_module

    check("o servidor sabe o monitor do mascote", server_module._mascot_monitor() == where.get("monitor"))
    check("`screen_info` marca o monitor em que o mascote está",
          server_module.screen_info().count("[o mascote está aqui]") == 1, server_module.screen_info())
    os.environ["PIU_CHAT"] = "mascot"
    try:
        said = server_module._capture(None)[0].text
    finally:
        del os.environ["PIU_CHAT"]
    check("no chat do mascote, a captura sem monitor é a da tela em que ele está",
          said.startswith(f"Monitor {where.get('monitor')} (onde o mascote está)"), said)
    plain = server_module._capture(None)[0].text
    check("fora do chat do mascote, a captura sem monitor continua sendo a do primário",
          plain.startswith(f"Monitor {companion_module.screen_mod.primary_index()} |"), plain)
    check_stop = window.btn_send.property("mode") == "stop" and window.btn_send.isEnabled()
    check("botão vira Parar durante a resposta", check_stop)
    check("boas-vindas somem com a primeira mensagem", window._empty is None)
    check("mascote pensa enquanto o Claude responde", window.mascot.mood == "thinking", window.mascot.mood)
    window._send_or_stop()
    check("Parar interrompe", chat.interrupted == 1)
    chat.tool_used.emit(describe("mcp__piu__screenshot", {}))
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
    stream, tall = window._stream, window._stream.height()
    for _ in range(6):
        stream.set_text(stream.raw)
    check("reescrever a resposta sem linha nova não muda a altura (o texto subia e descia ao ser escrito)",
          stream.height() == tall, f"{tall} -> {stream.height()}")
    check("o cursor vira a barra de texto sobre a resposta, que é selecionável",
          stream.cursor().shape() == Qt.CursorShape.IBeamCursor)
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

    # ------------------------------------------------- respostas bem desenhadas
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QGuiApplication

    from piu import richtext
    from piu.config import load_settings

    chat.send("explique")
    chat.finish("## Passos\n\n1. Instale:\n\n```powershell\nuv sync\n```\n\n| Nome | Valor |\n|---|---|\n| a | 1 |\n\n"
                "- [x] feito\n- [ ] falta\n\n> Lembre de salvar.")
    pump(0.3)
    answer = window._answer
    kinds = [type(piece).__name__ for piece in answer.pieces()] if answer is not None else []
    check("a resposta vira texto, bloco de código, texto e citação",
          kinds == ["TextPiece", "CodePiece", "TextPiece", "QuotePiece"], str(kinds))
    code = answer.pieces()[1]
    check("o bloco de código mostra a linguagem e começa na primeira linha",
          code.label.text() == "PowerShell" and code.sheet.verticalScrollBar().value() == 0
          and code.sheet.horizontalScrollBar().value() == 0, code.label.text())
    users_clipboard = QGuiApplication.clipboard().text()  # a área de transferência é a do usuário: volta no fim

    def copied(button, expected: str) -> str:
        """Clica e lê o que foi copiado. Tenta três vezes: o usuário pode estar copiando algo agora."""
        for _ in range(3):
            button.click()
            pump(0.05)
            if QGuiApplication.clipboard().text() == expected:
                break
        return QGuiApplication.clipboard().text()

    copied(code.copy, "uv sync")
    check("Copiar do bloco copia só o código e avisa que copiou",
          QGuiApplication.clipboard().text() == "uv sync" and code.copy.text() == "Copiado",
          QGuiApplication.clipboard().text())
    table = answer.pieces()[2].document().toPlainText()
    check("a tabela e as tarefas aparecem sem marcação crua", "Nome" in table and "☑" in table and "☐" in table
          and "|" not in table and "[x]" not in table, table)
    check("terminada a resposta, ela ganha o botão de copiar tudo", answer._copy is not None
          and not answer._copy.isHidden())
    check("Copiar a resposta inteira copia o texto original", copied(answer._copy, answer.raw) == answer.raw)
    QGuiApplication.clipboard().setText(users_clipboard)
    check("links abrem só http, https e e-mail", richtext.Sheet("prose").loadResource(0, QUrl("file:///c:/x")) is None)

    # ------------------------------------------------------------------ nome
    check("sem nome escolhido, o mascote é o Piu: no campo, nos pedidos e para a IA",
          window.mascot_name() == "Piu" and window.input.placeholderText().startswith("Fale com o Piu")
          and window._speaker_name() == "Piu" and "“Piu”" in window._context(), window.input.placeholderText())
    window._show_name_menu()
    pump(0.1)
    field = getattr(window._name_menu, "field", None)
    check("Ajustes > Nome abre um campo com o nome atual", field is not None and field.text() == "", str(field))
    if field is not None:
        field.setText("Eric Jr")
        field.returnPressed.emit()
    pump(0.1)
    check("Enter no campo dá o nome e grava no config", window.settings.mascot_name == "Eric Jr"
          and load_settings().mascot_name == "Eric Jr")
    check("o nome aparece no título da janela, no painel e no campo",
          window.windowTitle() == "Eric Jr" and window.input.placeholderText() == "Fale com Eric Jr…"
          and window.title.full() == (window.chat_data.get("title") or "Eric Jr"),
          f"{window.windowTitle()} | {window.input.placeholderText()}")
    check("a IA recebe o nome no contexto", "“Eric Jr”" in window._context())
    window.input.setPlainText("vou te chamar de Bia, tudo bem?")
    window._send()
    pump(0.1)
    check("dizer “vou te chamar de Bia” muda o nome e a frase segue para a IA",
          window.settings.mascot_name == "Bia" and chat.sent[-1] == "vou te chamar de Bia, tudo bem?", str(chat.sent[-1:]))
    chat.finish("Gostei, Bia é um ótimo nome.")
    opened_mic: list = []
    real_start = window.recorder.start
    window.recorder.start = lambda *args, **kwargs: opened_mic.append(1)  # nada de microfone de verdade no teste
    window.start_name_dictation()
    window.recorder.start = real_start
    check("o ditado do nome liga o microfone", window._name_dictation and opened_mic == [1])
    window._on_mic_event(("text", "Tobias"))
    pump(0.1)
    check("o nome ditado vira o nome do mascote, sem ir para a IA",
          window.settings.mascot_name == "Tobias" and not window._name_dictation and chat.sent[-1] != "Tobias")
    window.set_name("")
    check("nome vazio volta ao padrão", window.mascot_name() == "Piu" and window.settings.mascot_name == "")

    # ------------------------------------------------------------- aparência
    from piu import errors, mascot as mascot_module
    from piu.appearance import LookPicker
    from piu.look import DESIGNS, Look

    def pixel_of(widget, x: float, y: float) -> QColor:
        """A cor do mascote num ponto do desenho (coordenadas sem escala)."""
        widget._timer.stop()
        image = widget.grab().toImage()
        ratio = image.devicePixelRatio()
        return image.pixelColor(round(x * widget.scale * ratio), round(y * widget.scale * ratio))

    check("sem escolha, o mascote é o azul clássico", window.look == Look() and window.mascot.look == Look()
          and Look().color == "azul")
    row = next(r for r in window._settings_menu().rows if r.text == "Aparência")
    check("Ajustes tem a linha Aparência, com o tema atual", row.value == "Clássico", row.value)
    window._show_look_menu()
    pump(0.15)
    picker = window._look_menu.findChild(LookPicker)
    check("Ajustes > Aparência abre a prévia do mascote e as escolhas",
          picker is not None and picker.preview.look == Look() and len(picker.swatches) == 6
          and picker.buttons["theme"]["classico"].property("current") == "true")
    picker.buttons["theme"]["dj"].click()
    pump(0.1)
    check("escolher um tema troca a prévia e o mascote na hora, e o menu continua aberto",
          picker.preview.look == Look.theme_look("dj") and window.mascot.look == Look.theme_look("dj")
          and window._look_menu.isVisible() and picker.buttons["theme"]["dj"].property("current") == "true")
    check("a aparência fica gravada no config.json", Look.from_settings(load_settings()) == Look.theme_look("dj"))
    picker.swatches["azul"].click()
    picker.buttons["eyes"]["grandes"].click()
    picker.buttons["accessory"]["oculos"].click()
    pump(0.1)
    chosen = Look("azul", "grandes", "oculos")
    check("cor, olhos e acessório mudam só a sua parte; fora de um tema, nenhum tema fica marcado",
          window.look == chosen and not any(b.property("current") == "true" for b in picker.buttons["theme"].values())
          and picker.swatches["azul"].current, str(window.look))
    check("Ajustes > Aparência mostra os oito modelos, cada um com a aparência de agora, e marca o Piu",
          list(picker.tiles) == list(DESIGNS) and picker.tiles["piu"].current
          and not picker.tiles["pinguim"].current and not picker.tiles["pinguim"].picture.isNull())
    picker.tiles["pinguim"].click()
    pump(0.1)
    check("clicar num modelo troca só o modelo, na prévia e no mascote, e marca o novo",
          window.look == Look("azul", "grandes", "oculos", "pinguim") and picker.preview.look == window.look
          and picker.tiles["pinguim"].current and not picker.tiles["piu"].current
          and load_settings().mascot_design == "pinguim", str(window.look))
    picker.buttons["theme"]["dj"].click()
    pump(0.1)
    check("um tema escolhido depois mantém o modelo", window.look == Look(design="pinguim").with_theme("dj"))
    shot("10-aparencia", window._look_menu)
    picker.tiles["piu"].click()
    picker.swatches["azul"].click()
    picker.buttons["eyes"]["grandes"].click()
    picker.buttons["accessory"]["oculos"].click()
    pump(0.1)
    check("voltar ao Piu grava o modelo vazio", window.look == chosen and load_settings().mascot_design == "")
    window._look_menu.close()

    # O ícone dos atalhos (menu Iniciar, área de trabalho e barra de tarefas) segue a aparência.
    pinned_link = Path(TMP) / "fixados" / "TaskBar" / "Piu.lnk"
    pinned_link.parent.mkdir(parents=True, exist_ok=True)
    shortcuts._write(pinned_link, "menu")
    check("trocar a aparência arma a troca do ícone dos atalhos, para um instante depois",
          window._icon_timer.isActive() and window._icon_timer.interval() >= 1000)
    window._icon_timer.stop()
    window.set_look(Look(design="asas"))
    window._icon_timer.stop()
    window.sync_shortcut_icon().join(30)
    icons = sorted((Path(TMP) / "icones").glob("mascote-*.ico"))
    location = shortcuts.read(pinned_link).get("icon")
    check("escolher um modelo grava o ícone dele e troca o do atalho fixado na barra de tarefas",
          len(icons) == 1 and location == f"{icons[0]},0", f"{icons} {location}")
    window.set_look(chosen)
    window._icon_timer.stop()
    window.sync_shortcut_icon().join(30)
    newer = sorted((Path(TMP) / "icones").glob("mascote-*.ico"))
    check("outra aparência troca o ícone de novo e apaga o anterior",
          len(newer) == 1 and newer != icons and shortcuts.current_icon(Path(TMP) / "icones") == newer[0], str(newer))
    pinned_link.unlink()
    body = pixel_of(window.mascot, 10, 80)  # na orelha esquerda, que tem a cor do corpo, só mais escura
    check("o corpo do mascote fica azul", body.blue() > body.red() + 40, body.name())
    check("o rosto dos avisos e o ícone usam a aparência escolhida", mascot_module.current_look() == chosen
          and not QApplication.windowIcon().isNull())
    window._problem(errors.Problem("network", "Sem internet", "A rede caiu.", [], "oops"))
    pump(0.1)
    card = window.view.findChildren(companion_module.ProblemCard)[-1]
    face = card.face.pixmap().toImage()
    edge = face.pixelColor(round(face.width() * 0.1), round(face.height() * 0.6))  # na orelha esquerda
    check("o cartão de problema mostra o mascote azul", edge.blue() > edge.red() + 40, edge.name())
    check("a IA sabe a aparência atual", "Sua aparência na tela: corpo azul, olhos grandes, de óculos"
          in window._context(), window._context())
    window.input.setPlainText("fica verde")
    window._send()
    pump(0.1)
    check("dizer “fica verde” muda a cor já, e a frase segue para a IA responder",
          window.look == Look("verde", "grandes", "oculos") and chat.sent[-1] == "fica verde", str(window.look))
    chat.finish("Pronto, fiquei verde.")
    window.input.setPlainText("tira os óculos")
    window._send()
    chat.finish("Tirei.")
    window.input.setPlainText("coloca o fone e me diz as horas")
    window._send()
    chat.finish("São 10h.")
    pump(0.1)
    check("“tira os óculos” tira; frase longa sobre outra coisa não muda nada",
          window.look == Look("verde", "grandes", ""), str(window.look))
    window.set_look(Look("#FFFFFF"))
    border = min(pixel_of(window.mascot, 25.5 + step * 0.25, 63).lightness() for step in range(13))
    check("com um corpo branco, o rosto ganha contorno para não sumir", border < 200, str(border))
    window.set_look(Look())
    check("o Clássico volta ao padrão e grava vazio", window.look == Look()
          and (load_settings().mascot_color, load_settings().mascot_accessory) == ("", ""))

    # ------------------------------------------------- abre como estava ao fechar
    window._set_panel(False)
    check("minimizar o painel fica gravado", load_settings().mascot_panel_open is False)
    window._set_panel(True)
    check("abrir o painel fica gravado", load_settings().mascot_panel_open is True)
    window._set_preview(False)
    check("esconder a câmera fica gravado", load_settings().gesture_show_preview is False
          and window.engine.show_preview is False)
    window._set_preview(True)
    corner = window._anchor
    area = QGuiApplication.primaryScreen().availableGeometry()
    spot = [area.left() + area.width() // 2, area.top() + area.height() // 2]
    window._anchor = QPoint(*spot)
    window._save_position()
    check("o lugar do mascote fica gravado", load_settings().mascot_position == spot,
          f"{load_settings().mascot_position} x {spot}")
    window.settings.mascot_position = spot
    window._anchor = None
    window.place_initial()
    check("ao abrir, o mascote volta para onde estava", window._anchor == QPoint(*spot), str(window._anchor))
    window.settings.mascot_position = [-99999, -99999]  # um monitor que não existe mais
    window.place_initial()
    check("se aquele monitor sumiu, ele vai para o canto do monitor principal",
          window._anchor == QPoint(area.right() - 2, area.bottom() - 4), str(window._anchor))
    window._anchor = corner
    window._sync_geometry()
    window.session_changed.emit({"mascot_gestures_on": True})
    pump(0.05)
    check("gestos ligados ficam gravados para a próxima vez", load_settings().mascot_gestures_on is True)
    window.session_changed.emit({"mascot_gestures_on": False})
    pump(0.05)

    # ------------------------------------------------------------ microfone
    window._on_mic_event(("speech",))
    check("botão do microfone mostra que está gravando",
          window.btn_mic.property("recording") == "true" and not window.level.isHidden())
    window._on_mic_event(("text", "abra o bloco de notas"))
    pump(0.2)
    check("fala transcrita é enviada sozinha", chat.sent[-1] == "abra o bloco de notas" and window.btn_mic.property("recording") == "false",
          str(chat.sent))
    check("a IA é avisada de que a mensagem foi ditada e pode ter erro de transcrição",
          "ditada por voz" in chat.contexts[-1], chat.contexts[-1])
    chat.finish("Pronto.")
    window._on_mic_event(("error", "O Windows não deixou abrir o microfone."))
    pump(0.1)
    last = window.chat_data["messages"][-1]
    check("erro do microfone vira um aviso que explica e oferece as configurações",
          last["role"] == "problem" and last["actions"] == ["mic"] and "microfone" in last["title"], str(last))

    # ---------------------------------------------------------- marcar a tela
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QGuiApplication

    from piu.annotate import AnnotationOverlay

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
    asked: list = []
    overlay.dictate.connect(asked.append)
    overlay.show()
    pump(0.2)
    check("marcação pelo mouse explica que dá para ditar", "dite" in overlay.hint.text() and not overlay.hands,
          overlay.hint.text())
    check("sem marcação não há o que ditar nem o que enviar",
          not overlay.btn_mic.isEnabled() and not overlay.btn_send.isEnabled())
    overlay.accept()
    check("pelo mouse, enviar sem marcação não faz nada", len(results_seen) == 1)
    overlay.add_mark(QRect(100, 100, 200, 80))
    overlay._edit(0)
    overlay.editor.setText("digitado")
    overlay.btn_mic.click()
    check("o botão Ditar comentário pede o ditado da marcação em edição", asked == [0], str(asked))
    overlay.set_mic("listening", 0)
    check("começar a ditar guarda o que já foi digitado",
          overlay.marks[0]["comment"] == "digitado" and overlay.editor.isHidden())
    check("enquanto ouve, o botão vira Parar de ouvir e enviar espera",
          overlay.btn_mic.text() == "Parar de ouvir" and not overlay.btn_send.isEnabled()
          and "Ouvindo o comentário da marcação 1" in overlay.hint.text(), overlay.hint.text())
    overlay.accept()
    check("enviar no meio do ditado não fecha a marcação", len(results_seen) == 1)
    overlay.set_mic("idle")
    check("o texto ditado entra depois do digitado",
          overlay.add_comment("e falado") and overlay.marks[0]["comment"] == "digitado e falado")
    overlay.marks[0]["comment"] = ""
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

    # ---- colar um print no campo de texto: antes a imagem era descartada sem aviso
    from PySide6.QtCore import QMimeData

    picture = QImage(640, 360, QImage.Format.Format_RGB32)
    picture.fill(0x2B6CB0)
    pasted = QMimeData()
    pasted.setImageData(picture)
    check("o campo de texto aceita uma imagem colada", window.input.canInsertFromMimeData(pasted))
    window.input.setPlainText("você não está conseguindo interagir no meu windows:")
    window.input.insertFromMimeData(pasted)
    pump(0.2)
    check("o print colado vira anexo, com miniatura, e o texto digitado fica",
          len(window._attachments) == 1 and window._attachments[0]["label"] == "Imagem colada"
          and len(window._attachments[0]["images"]) == 1 and window._attachments[0]["preview"] is not None
          and not window.attach_row.isHidden() and window.input.toPlainText().endswith("windows:"),
          str([item["label"] for item in window._attachments]))
    words = QMimeData()
    words.setText(" veja")
    window.input.moveCursor(QTextCursor.MoveOperation.End)
    window.input.insertFromMimeData(words)
    check("colar texto continua colando texto", window.input.toPlainText().endswith(" veja") and len(window._attachments) == 1)
    path = os.path.join(TMP, "erro.png")
    picture.save(path, "PNG")
    from PySide6.QtCore import QUrl

    dropped = QMimeData()
    dropped.setUrls([QUrl.fromLocalFile(path), QUrl.fromLocalFile(os.path.join(TMP, "config.json"))])
    window.input.insertFromMimeData(dropped)
    pump(0.2)
    check("arquivo de imagem solto no campo vira anexo de imagem, e o outro arquivo vira anexo pelo caminho",
          [item["label"] for item in window._attachments] == ["Imagem colada", "Imagem colada", "config.json"]
          and not window._attachments[2]["images"]
          and os.path.join(TMP, "config.json") in window._attachments[2]["text"],
          str([item["label"] for item in window._attachments]))
    window._remove_attachment(2)
    window._remove_attachment(1)

    # ---- arquivos anexados: a IA recebe o caminho e lê por ele
    docs = os.path.join(TMP, "anexos")
    os.makedirs(os.path.join(docs, "obra"), exist_ok=True)
    report = os.path.join(docs, "medição.pdf")
    with open(report, "wb") as fh:
        fh.write(b"%PDF-1.7\n" + b"0" * 4000)
    notes = os.path.join(docs, "notas.txt")
    with open(notes, "w", encoding="utf-8") as fh:
        fh.write("Concretagem da laje 3 na sexta.")
    sheet = os.path.join(docs, "orçamento.xlsx")
    with open(sheet, "wb") as fh:
        fh.write(b"PK" + b"\x00" * 100)
    kept = len(window._attachments)
    window.attach_files([report, notes, sheet, os.path.join(docs, "obra"), os.path.join(docs, "sumiu.pdf")])
    pump(0.2)
    added = window._attachments[kept:]
    check("PDF, texto, planilha e pasta viram anexos; o caminho que não existe é ignorado",
          [item["label"] for item in added] == ["medição.pdf", "notas.txt", "orçamento.xlsx", "Pasta: obra"],
          str([item["label"] for item in added]))
    check("o anexo de PDF leva o caminho, o tipo e o tamanho, e manda ler antes de responder",
          report in added[0]["text"] and "PDF" in added[0]["text"] and "4 KB" in added[0]["text"]
          and "Leia o arquivo" in added[0]["text"], added[0]["text"])
    check("arquivo de texto pequeno já vai com o conteúdo", "Concretagem da laje 3 na sexta." in added[1]["text"])
    check("planilha do Excel avisa que precisa de skill ou terminal para abrir",
          "planilha do Excel" in added[2]["text"] and "skill de documentos" in added[2]["text"], added[2]["text"])
    check("os anexos de arquivo aparecem acima do campo", not window.attach_row.isHidden())
    chips = [window.attach_box.itemAt(i).widget() for i in range(window.attach_box.count())]
    check("com muitos anexos, os nomes continuam legíveis e passam para a linha de baixo",
          len(chips) == len(window._attachments) and all(chip.width() >= chip.sizeHint().width() for chip in chips)
          and len({chip.y() for chip in chips}) > 1 and "orçamento.xlsx" in chips[-2].text()
          and max(chip.geometry().right() for chip in chips) <= window.attach_row.width(),
          str([(chip.text(), chip.width(), chip.sizeHint().width(), chip.y()) for chip in chips]))
    check("nome comprido de anexo é encurtado sem perder a extensão",
          companion_module.short_name("medição-de-outubro-da-torre-norte-revisão-3.pdf") == "medição-de-outubro-da….pdf"
          and companion_module.short_name("notas.txt") == "notas.txt")
    shot("2c-anexos-arquivo")
    for _ in added:
        window._remove_attachment(kept)
    class PickedFiles:  # o seletor de arquivos do Windows, já com a escolha feita
        @staticmethod
        def getOpenFileNames(*_args, **_kwargs):
            return [report, path], ""

    real_dialog, companion_module.QFileDialog = companion_module.QFileDialog, PickedFiles
    try:
        window.pick_files()
    finally:
        companion_module.QFileDialog = real_dialog
    pump(0.2)
    added = window._attachments[kept:]
    check("“Anexar arquivo” do botão + anexa o que foi escolhido; imagem vai como imagem",
          [item["label"] for item in added] == ["medição.pdf", "erro.png"] and len(added[1]["images"]) == 1
          and path in added[1]["text"], str([item["label"] for item in added]))
    for _ in added:
        window._remove_attachment(kept)
    many = []
    for index in range(12):
        many.append(os.path.join(docs, f"folha-{index}.dwg"))
        with open(many[-1], "wb") as fh:
            fh.write(b"AC1032")
    window.attach_files(many)
    pump(0.2)
    check("mais de dez arquivos de uma vez: anexa os dez primeiros e sugere a pasta",
          len(window._attachments) - kept == 10 and "pasta" in window.mic_hint.full().lower(), window.mic_hint.full())
    for _ in range(10):
        window._remove_attachment(kept)
    # A seleção do Explorador de Arquivos: o atalho e o gesto anexam os arquivos selecionados.
    saved = (companion_module.system.clipboard_get, companion_module.system.clipboard_set, companion_module.win32_input.press_combo,
             companion_module._modifiers_down, window._clipboard_files)
    companion_module.system.clipboard_get = lambda: ""
    companion_module.system.clipboard_set = lambda _text: None
    companion_module.win32_input.press_combo = lambda _combo: None
    companion_module._modifiers_down = lambda: False
    window._clipboard_files = lambda: [sheet]
    try:
        window.use_selection()
        pump(0.6)
    finally:
        (companion_module.system.clipboard_get, companion_module.system.clipboard_set, companion_module.win32_input.press_combo,
         companion_module._modifiers_down, window._clipboard_files) = saved
    check("“Usar a seleção” com arquivos selecionados no Explorador anexa os arquivos",
          [item["label"] for item in window._attachments[kept:]] == ["orçamento.xlsx"],
          str([item["label"] for item in window._attachments]))
    window._remove_attachment(kept)
    window._send()
    pump(0.2)
    check("a imagem colada vai para a IA junto com a mensagem",
          len(chat.images[-1]) == 1 and chat.images[-1][0][:2] == b"\xff\xd8" and "Imagem colada" in chat.sent[-1]
          and chat.sent[-1].endswith("windows: veja") and not window._attachments, chat.sent[-1][-80:])
    chat.finish("Agora vi o print.")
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
          len(rows) == 2 and "Hoje" in texts and texts.count("aberta agora") == 1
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
    with open(os.environ["PIU_CONFIG"], encoding="utf-8") as fh:
        check("tamanho fica gravado na configuração", json.load(fh).get("mascot_scale") == 1.3)
    shot("9-grande")
    window.set_scale(1.0)
    window.input.clear()
    pump(0.3)
    width, height = window.panel.width(), window.panel.height()
    spot = window.mascot.mapToGlobal(window.mascot.rect().bottomRight())
    corner = window.panel.mapToGlobal(window.panel.rect().bottomRight())
    view, answers = window.view, window.view.findChildren(ReplyText)
    window._on_grip(-5, -5)
    pump(0.05)
    frozen, seen, steady, fitted = window.geometry(), set(), True, set()
    for step in range(1, 17):
        window._on_grip(-5 * step, -40 * step // 16)
        pump(0.02)
        seen.add(window.panel.width())
        fitted.add(answers[0].width())
        steady = steady and answers[0].width() == window.view.content_width
        steady = steady and window.geometry() == frozen \
            and window.mascot.mapToGlobal(window.mascot.rect().bottomRight()) == spot \
            and window.panel.mapToGlobal(window.panel.rect().bottomRight()) == corner
    check("durante o arrasto do canto a janela não muda e o mascote não sai do lugar", steady and len(seen) > 8,
          f"{len(seen)} larguras, janela {window.geometry()} x {frozen}")
    check("durante o arrasto os textos acompanham a largura do painel", len(fitted) > 8, str(sorted(fitted)))
    window._on_grip_done()
    pump(0.3)
    check("soltar o canto não remonta a interface", window.view is view and answers[0].isVisible())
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

    # ------------------- mudar de tamanho sem a janela sumir nem sair do lugar
    # A janela translúcida vai para a geometria nova já com a imagem certa, numa chamada só ao Windows.
    # Antes ela era escondida e mostrada de novo, e piscava ao soltar o canto e ao abrir e fechar o painel.
    hidden, swaps = [], []
    real_cloak, real_present = companion_module._cloak, companion_module._present

    def spy_cloak(hwnd, hide):
        hidden.append(bool(hide))
        real_cloak(hwnd, hide)

    def spy_present(hwnd, image, x, y):
        done = real_present(hwnd, image, x, y)
        swaps.append((done, image.width(), image.height(), x, y))
        return done

    def agreed() -> bool:
        """O Windows e o Qt dizem a mesma coisa sobre onde a janela está?"""
        ratio, g = window.devicePixelRatioF(), window.geometry()
        left, top, right, bottom = companion_module._window_rect(int(window.winId()))
        asked = swaps[-1]
        # Na posição vale 1 pixel de folga: com a tela em 125%, o canto da janela pode cair em meio pixel,
        # e o Qt e a troca arredondam cada um para um lado.
        return (abs((right - left) - g.width() * ratio) <= 1 and abs((bottom - top) - g.height() * ratio) <= 1
                and (right - left, bottom - top) == asked[1:3]
                and abs(left - asked[3]) <= 1 and abs(top - asked[4]) <= 1)

    companion_module._cloak, companion_module._present = spy_cloak, spy_present
    try:
        spot = window.mascot.mapToGlobal(window.mascot.rect().bottomRight())
        steps = {}
        window._on_grip(-5, -5)
        pump(0.1)
        steps["começar a arrastar o canto"] = (len(swaps), agreed())
        window._on_grip(-60, -40)
        pump(0.1)
        window._on_grip_done()
        pump(0.2)
        steps["soltar o canto"] = (len(swaps), agreed())
        window._set_panel(False)
        pump(0.2)
        steps["fechar o painel"] = (len(swaps), agreed())
        window._say("Um recado no balão.")
        pump(0.2)
        steps["mostrar o balão"] = (len(swaps), agreed())
        window._set_panel(True)
        pump(0.2)
        steps["abrir o painel"] = (len(swaps), agreed())
        check("cada mudança de tamanho é uma troca só de posição, tamanho e imagem",
              [count for count, _ok in steps.values()] == [1, 2, 3, 4, 5] and all(done for done, *_rest in swaps),
              f"{steps} {swaps}")
        check("depois de cada troca o Windows e o Qt concordam sobre a janela",
              all(ok for _count, ok in steps.values()), str(steps))
        check("a janela não é escondida para mudar de tamanho (não pisca)", hidden == [], str(hidden))
        check("o mascote não sai do lugar em nenhuma das trocas",
              window.mascot.mapToGlobal(window.mascot.rect().bottomRight()) == spot)
        check("janela do tamanho do conteúdo depois das trocas", window.size() == window.layout().sizeHint(),
              f"{window.size()} {window.layout().sizeHint()}")
        check("imagem vazia não é aceita na troca", real_present(int(window.winId()), QImage(), 0, 0) is False)
    finally:
        companion_module._cloak, companion_module._present = real_cloak, real_present
    window._on_grip(60, 40)
    window._on_grip_done()
    pump(0.3)

    # ------------------------------------------------------------ aprovações
    chat.permission_requested.emit(7, "type_text", describe("mcp__piu__type_text", {"text": "olá"}))
    pump(0.2)
    check("pedido de aprovação aparece", window.approval.isVisible() and "Digitar" in window.approval_text.text())
    check("mascote pergunta", window.mascot.mood == "asking", window.mascot.mood)
    shot("3-aprovacao")
    check("perguntando antes, o pedido não fala em modo automático", "Modo automático" not in window.approval_text.text())
    window._decide(False)
    pump(0.2)
    check("Negar responde ao chat", chat.resolved == [(7, False, False)], str(chat.resolved))
    small = window.approval_area.height()
    many = [{"do": "focus", "window": "Conversas"}, {"do": "click", "on": "Bia"},
            {"do": "type", "into": "Mensagem", "text": "Chego às 15h. Levo os documentos que faltavam.", "enter": True}]
    chat.permission_requested.emit(8, "run_steps", describe("mcp__piu__run_steps", {"steps": many * 4}))
    pump(0.2)
    bar = window.approval_area.verticalScrollBar()
    check("uma sequência longa aparece inteira no pedido, com um passo por linha e rolagem",
          window.approval_text.text().count("Chego às 15h") == 4 and "<br>12. " in window.approval_text.text()
          and bar.maximum() > 0 and small < window.approval_area.height() <= window.S(230),
          f"{small} {window.approval_area.height()} {bar.maximum()}")
    shot("3b-aprovacao-sequencia")
    window._decide(False)
    pump(0.2)
    chat.resolved.clear()
    check("pedido some depois da resposta", not window.approval.isVisible())
    chat.auto = True
    chat.permission_requested.emit(70, "process_kill", "Encerrar o processo 4")
    pump(0.2)
    check("no modo automático, o pedido que ainda chega explica por que precisa de confirmação",
          window.approval.isVisible() and "Modo automático" in window.approval_text.text()
          and "difícil de desfazer" in window.approval_text.text(), window.approval_text.text())
    window._decide(False)
    pump(0.2)
    chat.auto = False
    chat.resolved.clear()

    # ------------------------------------------------------------ perguntas da IA
    def option_buttons() -> list:
        box = window.question_options
        return [box.itemAt(i).widget() for i in range(box.count())]

    def option_texts() -> list[str]:
        return [button.text() for button in option_buttons()]

    def press(text: str) -> None:
        next(button for button in option_buttons() if button.text() == text).click()
        pump(0.2)

    formato = {"question": "Qual formato do relatório?", "header": "Formato", "multiSelect": False,
               "options": [{"label": "PDF", "description": "Para imprimir"},
                           {"label": "Planilha", "description": "Para editar"}]}
    chat.busy = True
    chat.question_requested.emit(21, [formato])
    pump(0.2)
    check("a pergunta da IA aparece no painel, com uma opção por botão",
          window.question.isVisible() and "Qual formato do relatório?" in window.question_text.text()
          and option_texts() == ["1.  PDF", "2.  Planilha", "Não responder"], str(option_texts()))
    shot("3b-pergunta")
    press("2.  Planilha")
    check("o clique numa opção responde à IA",
          chat.answered == [(21, {"Qual formato do relatório?": "Planilha"})], str(chat.answered))
    check("respondida, a pergunta some e a escolha fica na conversa",
          not window.question.isVisible() and window._question() is None
          and window.chat_data["messages"][-1]["items"][-1] == "Você respondeu: Planilha",
          str(window.chat_data["messages"][-1]))

    sent = len(chat.sent)
    chat.question_requested.emit(22, [formato])
    pump(0.2)
    window.input.setPlainText("Em Word, por favor")
    window._send()
    pump(0.2)
    check("escrever ou ditar no campo vale como outra resposta, mesmo com a IA ocupada",
          chat.answered[-1] == (22, {"Qual formato do relatório?": "Em Word, por favor"})
          and len(chat.sent) == sent and window.input.toPlainText() == "", str(chat.answered[-1]))

    etapas = {"question": "Quais etapas entram?", "multiSelect": True,
              "options": [{"label": "Fundação"}, {"label": "Estrutura"}, {"label": "Acabamento"}]}
    chat.question_requested.emit(23, [etapas, formato])
    pump(0.2)
    check("pergunta de múltipla escolha tem caixas de marcar e o botão Confirmar; várias perguntas são numeradas",
          option_texts() == ["☐  Fundação", "☐  Estrutura", "☐  Acabamento", "Confirmar", "Não responder"]
          and "(1 de 2)" in window.question_text.text(), f"{option_texts()} {window.question_text.text()}")
    press("Confirmar")
    check("confirmar sem marcar nada pede ao menos uma opção",
          window._question() is etapas and "Marque ao menos uma" in window.mic_hint.full(), window.mic_hint.full())
    press("☐  Fundação")
    press("☐  Acabamento")
    press("☐  Estrutura")
    press("☑  Estrutura")
    check("clicar marca e desmarca as opções",
          option_texts()[:3] == ["☑  Fundação", "☐  Estrutura", "☑  Acabamento"], str(option_texts()))
    shot("3c-pergunta-multipla")
    press("Confirmar")
    check("depois da primeira resposta vem a segunda pergunta, e a IA ainda espera",
          "(2 de 2)" in window.question_text.text() and option_texts()[0] == "1.  PDF" and chat.answered[-1][0] == 22,
          window.question_text.text())
    press("1.  PDF")
    check("as respostas de todas as perguntas vão juntas para a IA",
          chat.answered[-1] == (23, {"Quais etapas entram?": "Fundação, Acabamento", "Qual formato do relatório?": "PDF"}),
          str(chat.answered[-1]))

    chat.question_requested.emit(24, [formato])
    pump(0.2)
    press("Não responder")
    check("“Não responder” avisa a IA de que não houve resposta",
          chat.answered[-1] == (24, None) and not window.question.isVisible(), str(chat.answered[-1]))

    chat.question_requested.emit(25, [formato])
    chat.question_requested.emit(26, [etapas])
    pump(0.2)
    check("duas perguntas ao mesmo tempo: a primeira fica na tela e a segunda espera",
          "Qual formato" in window.question_text.text() and len(window._questions) == 2)
    chat.question_closed.emit(25)  # a IA foi parada, ou o prazo da pergunta acabou
    pump(0.6)
    check("pergunta fechada pela IA some, e a próxima aparece",
          window.question.isVisible() and "Quais etapas" in window.question_text.text()
          and len(window._questions) == 1, window.question_text.text())
    chat.question_closed.emit(26)
    pump(0.2)
    check("sem pergunta aberta, o que é digitado volta a ser mensagem",
          not window.question.isVisible() and window._question() is None)
    chat.question_requested.emit(27, [])
    pump(0.2)
    check("pergunta vazia é devolvida sem resposta, sem abrir o cartão",
          chat.answered[-1] == (27, None) and not window.question.isVisible())
    chat.busy = False
    chat.answered.clear()

    # ------------------------------------------- gestos (câmera e mão simuladas)
    script.hands = [hand(OPEN)]
    window.engine.start(show_preview=True)
    pump(1.2)
    st = window.engine.snapshot_state()
    check("motor roda dentro do mascote", st["running"] and st["pose"] == "open_palm", str(st))
    check("câmera aparece no painel", window.camera_view.isVisible() and not window.camera_view.pixmap().isNull())
    check("mascote copia a mão aberta", window.mascot._targets == [1.0] * 5, str(window.mascot._targets))
    check("estado dos gestos no painel", "mão aberta" in window.status.toolTip(), window.status.toolTip())
    shot("1-painel")
    pump(0.8)  # a mão aberta precisa ficar parada 1,2 s para chamar o menu
    check("mão aberta parada abre o menu de gestos",
          window._gmenu is not None and window._gmenu.isVisible() and window._hand_timer.isActive()
          and window._gmenu.heading.text() == "Menu de gestos")
    pump(1.2)
    check("a mão aberta que chamou o menu, ainda levantada, não escolhe a opção 4",
          window._gmenu is not None and window._gmenu.part.text() == "1 de 3"
          and window._gmenu.labels()[0] == "Pausar a IA")
    window.close_gesture_menu()
    check("fechado o menu, o mascote para de acompanhar a mão",
          window._gmenu is None and not window._hand_timer.isActive())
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
    window.recorder._take = stt.Take()  # microfone gravando
    window.recorder._take.thread = talking
    window._command_t = 0.0
    script.hands = []
    pump(0.3)
    script.hands = [hand(ROCK)]
    pump(1.1)
    check("o gesto do microfone de novo, com ele aberto, encerra a fala e envia (sem abrir outro)",
          len(dictations) == 1 and window.recorder._take.stop.is_set(), str(len(dictations)))
    talking.join()
    script.hands = []
    pump(0.2)

    # ------------------------------ joinha e polegar respondem à pergunta de sim ou não
    window._questions.clear()
    window._approvals.clear()
    chat.send("rascunho")
    chat.finish("Escrevi o rascunho. Posso enviar o rascunho?")
    pump(0.2)
    sent = len(chat.sent)
    window._command_t = 0.0
    script.hands = []
    pump(0.3)
    script.hands = [thumbs(True)]
    pump(1.2)
    script.hands = []
    pump(0.2)
    check("joinha depois de “Posso enviar?” manda “Sim” no chat",
          len(chat.sent) == sent + 1 and chat.sent[-1] == "Sim", str(chat.sent[-2:]))
    chat.finish("Enviado. Quer que eu arquive a conversa?")
    pump(0.2)
    sent = len(chat.sent)
    script.hands = [thumbs(False)]
    pump(1.2)
    script.hands = []
    pump(0.2)
    check("polegar para baixo manda “Não”", len(chat.sent) == sent + 1 and chat.sent[-1] == "Não",
          str(chat.sent[-2:]))
    chat.finish("Certo. Qual pasta você prefere para o arquivo?")
    pump(0.2)
    sent = len(chat.sent)
    script.hands = [thumbs(True)]
    pump(1.2)
    script.hands = []
    pump(0.2)
    check("joinha numa pergunta aberta (“Qual pasta?”) não manda nada", len(chat.sent) == sent, str(chat.sent[-2:]))

    def reply_with(shape) -> list[str]:
        """Segura a mão por um instante e devolve o que foi para o chat."""
        before = len(chat.sent)
        script.hands = []
        pump(0.3)
        script.hands = [shape]
        pump(1.2)
        script.hands = []
        pump(0.2)
        return chat.sent[before:]

    chat.finish("Pronto, o e-mail está escrito. Envio agora ou depois?")
    pump(0.2)
    check("joinha na escolha “agora ou depois” manda a primeira opção", reply_with(thumbs(True)) == ["Agora"],
          str(chat.sent[-2:]))
    chat.finish("Ok. Quer que eu mande hoje ou amanhã?")
    pump(0.2)
    window._offer_yes_no()
    check("a dica ensina qual gesto manda cada opção",
          "1 dedo: “Hoje”" in window.mic_hint.full() and "2 dedos: “Amanhã”" in window.mic_hint.full(),
          window.mic_hint.full())
    check("polegar para baixo manda a segunda opção", reply_with(thumbs(False)) == ["Amanhã"], str(chat.sent[-2:]))
    chat.finish("Prefere o rascunho curto ou o longo?")
    pump(0.2)
    check("1 dedo manda a primeira opção", reply_with(hand(POINTING)) == ["O rascunho curto"], str(chat.sent[-2:]))
    chat.finish("Vamos pelo atalho ou pela rodovia?")
    pump(0.2)
    check("2 dedos manda a segunda opção", reply_with(hand(VICTORY)) == ["Pela rodovia"], str(chat.sent[-2:]))
    chat.finish("Apago os três arquivos?")
    pump(0.2)
    check("na pergunta de sim ou não, 1 dedo é “Sim”", reply_with(hand(POINTING)) == ["Sim"], str(chat.sent[-2:]))
    chat.finish("Arquivo a conversa?")
    pump(0.2)
    check("e 2 dedos é “Não”", reply_with(hand(VICTORY)) == ["Não"], str(chat.sent[-2:]))
    chat.finish("Mando em PDF, em Word ou em texto?")
    pump(0.2)
    check("com três opções, os dedos não respondem", reply_with(hand(VICTORY)) == [], str(chat.sent[-2:]))
    chat.finish("Feito.")
    pump(0.2)
    check("sem pergunta no fim, 1 dedo não manda nada", reply_with(hand(POINTING)) == [], str(chat.sent[-2:]))

    # ------------------------------ gestos do copiloto: moldura e passar a mão
    menu = window._settings_menu()
    labels = [label.text() for label in menu.findChildren(QLabel)]
    menu.close()
    check("ajustes não oferecem mais mover o mouse com a mão",
          [text for text in labels if "mouse" in text.lower()] == ["Trabalhar sem o meu mouse"], str(labels))
    info = window._info_html()
    check("comandos explicam os gestos do copiloto",
          "Moldura com as duas mãos" in info and "Passar a mão aberta" in info and "Gestos do mouse" not in info
          and "Clique esquerdo" not in info)
    window._set_panel(False)
    pump(0.2)
    check("comandos explicam o menu de gestos", "Mão aberta parada" in info and "1, 2, 3 ou 4 dedos" in info)
    check("comandos explicam a marcação pelas mãos",
          "segure parada" in info and "Dita o comentário" in info and "Captura a tela" not in info)
    script.hands = frame_hands()
    pump(0.45)
    check("moldura ainda não segurada o bastante não abre a marcação", window._overlay is None)
    pump(1.2)
    script.hands = []
    pump(0.3)
    marking = window._overlay
    guard = NoRealInput()
    if marking is not None:
        guard.shield(marking)
    check("moldura com as duas mãos abre a marcação da tela, comandada pelas mãos",
          marking is not None and marking.hands and marking.isVisible() and not window._attachments)
    check("a marcação abre na tela do mascote, com o mascote fora da captura",
          marking.screen_geometry == window.screen().geometry() and not window.isVisible())
    check("a marcação acompanha as mãos pela câmera",
          window._hand_timer.isActive() and window._marker is not None)
    check("a dica ensina a marcar com a moldura", "moldura" in marking.hint.text() and "Joinha" in marking.hint.text(),
          marking.hint.text())
    window._hand_timer.stop()  # daqui em diante o teste entrega os quadros das mãos
    window._marker.reset()  # um quadro da câmera simulada pode ter chegado antes: a conta começa limpa
    clock = [time.monotonic() + 5.0]
    started: list = []
    window.recorder.start = lambda: started.append(True)

    def hands_for(seconds: float, box=None, pose=None) -> None:
        for _ in range(round(seconds * 30)):
            clock[0] += 1 / 30
            window._hand_step(box, 0.2 if box else 0.0, pose, clock[0])
        pump(0.05)

    middle, corner = (0.40, 0.30, 0.60, 0.74), (0.14, 0.12, 0.44, 0.62)
    hands_for(0.5, middle)
    live = marking._hand_rect
    check("a moldura vira um retângulo na tela, com o tempo para fixar",
          live is not None and 0 < marking._hand_progress < 1 and not marking.marks
          and abs(live.width() - 0.09 * marking.width()) < 4 and "Segure parada" in marking.hint.text(),
          f"{live} {marking._hand_progress}")
    if shots:
        marking.grab().save(str(shots / "7a-moldura-na-tela.png"))
    hands_for(0.8, middle)
    check("moldura parada fixa a marcação", len(marking.marks) == 1 and marking._hand_rect is None
          and marking.marks[0]["rect"].center().x() == live.center().x(), str(marking.marks))
    check("a dica passa a ensinar o ditado e o envio",
          "Marcação 1 feita" in marking.hint.text() and "Indicador + mínimo dita" in marking.hint.text(),
          marking.hint.text())
    hands_for(1.5, middle)
    check("a mesma moldura não marca de novo", len(marking.marks) == 1)

    window.engine._emit("pose", pose="rock", fingers_up=2)
    window.engine._emit("swipe", direction="left")
    spot = QPoint(window._anchor)
    pump(0.5)
    check("com a marcação aberta, as poses e o passar a mão não comandam o chat",
          len(dictations) == 1 and window._anchor == spot and not window.isVisible())

    hands_for(1.6, None, "rock")
    check("o gesto do microfone dita o comentário da marcação",
          started == [True] and window._mark_dictation and marking._mic_state == "listening"
          and "Ouvindo o comentário da marcação 1" in marking.hint.text(), marking.hint.text())
    window._on_mic_event(("level", 0.4))
    window._on_mic_event(("speech",))
    hands_for(1.6, None, "thumbs_up")
    check("joinha no meio do ditado não envia", window._overlay is marking and not chat.busy)
    window._on_mic_event(("transcribing",))
    check("a marcação mostra que está transcrevendo", "Transcrevendo" in marking.hint.text()
          and "Transcrevendo" in marking._shown_comment(marking.marks[0]))
    typed = window.input.toPlainText()
    window._on_mic_event(("text", "troque este título"))
    check("o texto ditado vira o comentário da marcação, e não uma mensagem do chat",
          marking.marks[0]["comment"] == "troque este título" and not window._mark_dictation
          and marking._mic_state == "idle" and window.input.toPlainText() == typed, str(marking.marks))

    hands_for(0.5, None, None)
    hands_for(1.4, corner)
    check("outra moldura marca outra região, maior e noutro ponto",
          len(marking.marks) == 2 and marking.marks[1]["rect"].width() > 2 * marking.marks[0]["rect"].width()
          and marking.marks[1]["rect"].center().x() > marking.marks[0]["rect"].center().x(), str(marking.marks))
    hands_for(1.6, None, "thumbs_down")
    check("polegar para baixo desfaz a última marcação", len(marking.marks) == 1 and window._overlay is marking)
    hands_for(0.5, None, None)
    hands_for(1.4, corner)
    marking.btn_mic.click()
    pump(0.1)
    check("o botão Ditar comentário dita o da última marcação",
          len(started) == 2 and marking._mic_number() == 2, f"{started} {marking._mic_number()}")
    window._on_mic_event(("empty", "Não ouvi nada. Tente de novo."))
    check("ditado vazio avisa na barra e deixa tentar de novo",
          "Não ouvi nada" in marking.hint.text() and marking._mic_state == "idle" and not window._mark_dictation)
    hands_for(0.4, None, None)
    hands_for(1.6, None, "rock")
    window._on_mic_event(("text", "o que é este botão?"))
    check("o gesto do microfone dita de novo, para a última marcação",
          len(started) == 3 and marking.marks[1]["comment"] == "o que é este botão?", str(marking.marks))
    check("depois do ditado que deu certo, o aviso antigo some", "Não ouvi nada" not in marking.hint.text()
          and "Marcação 2 feita" in marking.hint.text(), marking.hint.text())
    window._show_frame(QImage(320, 240, QImage.Format.Format_RGB888))
    check("a câmera aparece no canto da marcação, para ver as mãos",
          marking.camera.isVisible() and marking.camera.geometry().bottom() < marking.height())
    if shots:
        marking.grab().save(str(shots / "7b-marcacoes-pelas-maos.png"))

    before = len(chat.sent)
    hands_for(0.4, None, None)
    hands_for(1.6, None, "thumbs_up")
    pump(0.3)
    sent = chat.sent[-1] if len(chat.sent) > before else ""
    check("joinha envia as marcações comentadas ao chat",
          "Marquei 2 região" in sent and "1. troque este título" in sent and "2. o que é este botão?" in sent,
          sent[:200])
    check("a marcação fecha e o mascote volta, sem acompanhar mais as mãos",
          window._overlay is None and window.isVisible() and window._marker is None
          and not window._hand_timer.isActive())
    chat.finish("Feito.")
    pump(0.2)

    window.start_annotation(hands=True)
    window.start_annotation(hands=True)
    pump(0.5)
    marking = window._overlay
    guard.shield(marking)
    window._hand_timer.stop()
    check("pedir a marcação duas vezes abre uma só", marking is not None and marking.hands)
    hands_for(1.6, None, "rock")
    check("sem marcação, o gesto do microfone não liga o microfone e avisa",
          len(started) == 3 and "Marque uma região" in marking.hint.text(), marking.hint.text())
    hands_for(0.4, None, None)
    hands_for(1.6, None, "thumbs_up")
    pump(0.3)
    check("joinha sem marcação envia a tela inteira para o chat",
          window._overlay is None and len(window._attachments) == 1
          and window._attachments[0]["label"] == "Captura da tela" and len(window._attachments[0]["images"]) == 1,
          str([a["label"] for a in window._attachments]))
    check("o mascote volta depois da captura, com o chat aberto",
          window.isVisible() and window.panel.isVisible() and not window.attach_row.isHidden())
    shot("7-captura-por-gesto")
    window._remove_attachment(0)

    window.start_annotation(hands=True)
    pump(0.5)
    marking = window._overlay
    guard.shield(marking)
    window._hand_timer.stop()
    hands_for(1.4, middle)
    hands_for(0.4, None, None)
    hands_for(1.6, None, "rock")
    hands_for(0.4, None, None)
    hands_for(1.6, None, "thumbs_down")
    check("polegar para baixo no meio do ditado desiste do comentário, não da marcação",
          len(marking.marks) == 1 and window._overlay is marking)
    window._on_mic_event(("empty", "cancelado"))
    hands_for(0.4, None, None)
    hands_for(1.6, None, "thumbs_down")
    hands_for(0.4, None, None)
    hands_for(1.6, None, "thumbs_down")
    pump(0.3)
    check("polegar para baixo sem marcação fecha sem anexar nada",
          window._overlay is None and not window._attachments and window.isVisible())
    del window.recorder.start

    # ------------------------------------------------------- menu de gestos
    def fingers_for(seconds: float, pose=None) -> None:
        for _ in range(round(seconds * 30)):
            clock[0] += 1 / 30
            window._menu_step(pose, clock[0])
        pump(0.05)

    def choose(pose: str) -> None:  # larga a pose anterior e segura a nova
        fingers_for(0.4, None)
        fingers_for(1.0, pose)

    def labels() -> list[str]:
        return window._gmenu.labels() if window._gmenu is not None else []

    def gesture_labels() -> list[str]:
        return [item["label"] for item in window._menu_items("root")[1]]

    def reopen(*path: str) -> None:
        window.open_gesture_menu()
        window._hand_timer.stop()  # o teste entrega as poses
        for pose in path:
            choose(pose)

    window._set_panel(True)
    window.engine._emit("palm")
    pump(0.5)
    menu = window._gmenu
    check("o evento da mão aberta parada abre o menu de gestos",
          menu is not None and menu.isVisible() and window._hand_timer.isActive())
    window._hand_timer.stop()
    check("o menu começa com parar ou pausar a IA, nova conversa e modelo",
          labels() == ["Pausar a IA", "Nova conversa", "Modelo e permissões", "Mais opções"]
          and menu.part.text() == "1 de 3", f"{labels()} {menu.part.text()}")
    check("o menu não tira o foco de quem o usuário está usando", not menu.isActiveWindow())
    area = window.screen().availableGeometry()
    right_side = window.frameGeometry().center().x() >= area.center().x()
    corner_x = (menu.frameGeometry().right() >= area.right() - menu.S(40) if right_side
                else menu.frameGeometry().left() <= area.left() + menu.S(40))
    check("o menu fica sempre no alto da tela, no canto do lado do mascote",
          area.contains(menu.frameGeometry()) and corner_x and menu.y() <= area.top() + menu.S(40),
          f"{menu.frameGeometry()} em {area}")
    spot = menu.pos()
    window._set_panel(False)
    window._show_menu_page()
    check("o lugar do menu não muda com o painel fechado", window._gmenu.pos() == spot,
          f"{window._gmenu.pos()} x {spot}")
    window._set_panel(True)
    window._show_menu_page()
    check("o menu mostra o tempo até fechar sozinho", menu.timer.isVisible() and menu.timer.left == 1.0)
    window._finger.reset(blocked=4)  # como ao abrir: a mão aberta ainda está levantada
    window._menu_seen = None  # o relógio do teste anda à frente do relógio de verdade
    fingers_for(1.5, "open_palm")
    check("enquanto não é largada, a mão aberta não escolhe a opção 4",
          window._gmenu is menu and menu.part.text() == "1 de 3")
    fingers_for(0.35, "victory")
    progress = menu.rows[2]._progress
    check("a opção pedida pelos dedos enche enquanto o gesto é segurado",
          progress is not None and 0.3 < progress < 0.7 and menu.rows[1]._progress is None, str(progress))
    if shots:
        menu.grab().save(str(shots / "8-menu-de-gestos.png"))
    resets = chat.resets
    fingers_for(0.6, "victory")
    check("dois dedos escolhem Nova conversa e o menu fecha",
          chat.resets == resets + 1 and window._gmenu is None and window.panel.isVisible()
          and not window.chat_data["messages"], str(chat.resets))

    reopen("three")
    check("três dedos abrem Modelo e permissões, com o valor de cada um",
          labels() == ["Modelo", "Inteligência", "Permissões", "IA"] and window._gmenu.part.text() == ""
          and window._gmenu.rows[3].value.text() == "Perguntar" and window._gmenu.rows[4].value.text() == "Claude"
          and "Polegar para baixo volta" in window._gmenu.foot.text(), str(labels()))
    choose("pointing")
    check("um dedo abre a lista de modelos, com os antigos por último",
          labels() == ["Padrão (Opus 5.5)", "Fable 5.2", "Haiku 5.5", "Opus 4.6"]
          and window._gmenu.rows[1].value.text() == "Atual", str(labels()))
    if shots:
        window._gmenu.grab().save(str(shots / "8b-menu-modelos.png"))
    choose("three")
    check("escolher o modelo pelos dedos troca o modelo e fecha o menu",
          chat.models["claude"] == "haiku" and window._gmenu is None, str(chat.models))
    chat.set_model("")

    reopen("three", "three")
    modes = ["Perguntar antes", "Automático", "Trabalhar sem o meu mouse"]
    check("a página de permissões tem os dois modos e o ajuste do mouse", labels() == modes, str(labels()))
    choose("four")
    check("número sem opção não faz nada", labels() == modes)
    choose("victory")
    check("dois dedos ligam o modo automático", chat.auto and window._gmenu is None)
    window._pick_auto(False)

    # ---- sem resposta, o menu fecha sozinho em 3 s
    reopen()
    fingers_for(1.5, None)
    left = window._gmenu.timer.left if window._gmenu is not None else -1
    check("o tempo do menu vai acabando sem resposta", 0.35 < left < 0.65, str(left))
    fingers_for(0.4, "victory")
    check("a mão respondendo recomeça o tempo", window._gmenu is not None and window._gmenu.timer.left > 0.9)
    fingers_for(0.2, None)
    fingers_for(3.2, None)
    check("sem resposta por 3 s, o menu fecha sozinho", window._gmenu is None)

    reopen("three", "thumbs_down")
    check("polegar para baixo volta para a página anterior", labels()[:2] == ["Pausar a IA", "Nova conversa"]
          and "Polegar para baixo fecha" in window._gmenu.foot.text(), str(labels()))
    choose("thumbs_down")
    check("polegar para baixo na primeira página fecha o menu", window._gmenu is None)

    # ---- pergunta da IA respondida só com a mão
    hands_before, script.hands = script.hands, []
    pump(0.3)
    check("os gestos estão ligados para a pergunta por dedos", window.engine.running)
    chat.busy = True

    def take_over() -> None:
        # O menu que a IA abriu já contou quadros no relógio de verdade: o teste recomeça no relógio dele.
        window._hand_timer.stop()
        window._finger.reset()
        window._menu_seen = None

    chat.question_requested.emit(31, [formato])
    pump(0.3)
    take_over()
    check("com os gestos ligados, a pergunta da IA abre o menu de gestos com as opções",
          window._gmenu is not None and window._gmenu.heading.text() == "Qual formato do relatório?"
          and labels() == ["PDF", "Planilha", "Não responder"], f"{labels()}")
    if shots:
        window._gmenu.grab().save(str(shots / "8c-menu-pergunta.png"))
    choose("thumbs_down")
    check("polegar para baixo fecha o menu, e a pergunta continua no painel",
          window._gmenu is None and window.question.isVisible() and not chat.answered)
    reopen()
    check("a mão aberta, com uma pergunta esperando, abre as opções dela e não o menu geral",
          labels() == ["PDF", "Planilha", "Não responder"], str(labels()))
    choose("victory")
    check("dois dedos escolhem a segunda opção e respondem à IA",
          chat.answered == [(31, {"Qual formato do relatório?": "Planilha"})] and window._gmenu is None,
          str(chat.answered))
    chat.question_requested.emit(32, [etapas, formato])
    pump(0.3)
    take_over()
    check("na múltipla escolha, o quarto número confirma",
          labels() == ["Fundação", "Estrutura", "Acabamento", "Confirmar"], str(labels()))
    choose("pointing")
    choose("three")
    check("os dedos marcam as opções e o menu continua aberto",
          window._gmenu is not None and window._gmenu.rows[1].value.text() == "Marcada"
          and window._gmenu.rows[2].value.text() == "" and window._gmenu.rows[3].value.text() == "Marcada",
          f"{labels()} {window._questions[0]['picked'] if window._questions else None} {chat.answered}")
    choose("four")
    pump(0.3)
    take_over()
    check("confirmar pelos dedos passa para a pergunta seguinte, ainda no menu de gestos",
          window._gmenu is not None and labels() == ["PDF", "Planilha", "Não responder"], str(labels()))
    choose("three")
    check("“Não responder” pelos dedos encerra o pedido sem resposta",
          chat.answered[-1] == (32, None) and window._gmenu is None, str(chat.answered[-1]))
    chat.busy = False
    chat.answered.clear()
    script.hands = hands_before

    reopen("four")
    check("quatro dedos passam para as próximas opções",
          labels() == ["Conversas e tarefas", "Skills", "Minimizar o painel", "Mais opções"]
          and window._gmenu.part.text() == "2 de 3", f"{labels()} {window._gmenu.part.text()}")
    choose("open_palm")
    check("a mão aberta vale como quatro dedos",
          labels() == ["Ajustes", "Anexar a seleção", "Modo conversa", "Mais opções"]
          and window._gmenu.part.text() == "3 de 3",
          str(labels()))
    choose("four")
    check("depois da última parte, o menu volta para a primeira", window._gmenu.part.text() == "1 de 3")
    window.close_gesture_menu()

    saved_chats = window.store.list(9)
    reopen("four", "pointing")
    check("Conversas lista as conversas guardadas, da mais recente para a mais antiga",
          bool(saved_chats) and labels()[:2] == ["Tarefas", saved_chats[0]["title"][:34]]
          and window._gmenu.heading.text() == "Conversas e tarefas", f"{labels()} {[c['title'] for c in saved_chats]}")
    choose("victory")
    check("dois dedos abrem a conversa escolhida",
          window.chat_data["id"] == saved_chats[0]["id"] and window._gmenu is None and window.panel.isVisible())

    reopen("four", "victory")
    check("Skills oferece os comandos primeiro, em partes de três",
          labels() == ["/compact", "/skill-0", "/skill-1", "Mais opções"]
          and window._gmenu.part.text() == "1 de 3", f"{labels()} {window._gmenu.part.text()}")
    choose("victory")
    check("escolher a skill a põe no começo da mensagem",
          window.input.toPlainText().startswith("/skill-0 ") and window._gmenu is None, window.input.toPlainText())
    window.input.clear()

    reopen("four", "four", "pointing")
    check("Ajustes começa pela voz e pela câmera",
          labels() == ["Ler as respostas em voz alta", "Câmera", "Mostrar a câmera", "Mais opções"],
          str(labels()))
    voice = window.voice_on
    choose("pointing")
    check("ligar ou desligar pelo menu muda o ajuste e deixa o menu aberto, com o valor novo",
          window.voice_on is (not voice) and window._gmenu is not None
          and window._gmenu.rows[1].value.text() == ("Ligado" if not voice else "Desligado"),
          window._gmenu.rows[1].value.text() if window._gmenu else "fechado")
    choose("pointing")
    check("escolher de novo desfaz", window.voice_on is voice)
    # ---- câmera dos gestos escolhida pelos dedos
    from piu.config import load_settings as saved_settings

    companion_module.list_cameras = lambda: ["Câmera da mesa", "Câmera do notebook"]
    window._cameras = None
    switched: list[int] = []
    real_switch = window.camera.switch if hasattr(window.camera, "switch") else None
    window.camera.switch = lambda index: switched.append(index)
    window.settings.camera_index = 0
    choose("victory")
    check("Câmera pelos dedos lista as câmeras pelo nome e marca a atual",
          labels() == ["Câmera da mesa", "Câmera do notebook"] and window._gmenu.rows[1].value.text() == "Atual",
          str(labels()))
    choose("victory")
    pump(0.3)
    check("dois dedos trocam a câmera na hora, gravam a escolha e o menu fica aberto",
          switched == [1] and window.settings.camera_index == 1 and saved_settings().camera_index == 1
          and window._gmenu is not None and window._gmenu.rows[2].value.text() == "Atual", str(switched))
    choose("thumbs_down")
    check("voltando, a linha Câmera mostra a câmera nova",
          window._gmenu.rows[2].value.text().startswith("Câmera do"), window._gmenu.rows[2].value.text())
    panel_menu = window._settings_menu()
    check("Ajustes do painel tem a linha Câmera com a câmera em uso",
          any(row.text == "Câmera" and row.value.startswith("Câmera do") for row in panel_menu.rows))
    panel_menu.close()
    camera_menu = window._show_camera_menu()
    pump(0.1)
    check("a lista de câmeras do painel marca a câmera em uso",
          [row.text for row in camera_menu.rows] == ["Câmera da mesa", "Câmera do notebook"]
          and [row.selected for row in camera_menu.rows] == [False, True])
    camera_menu.rows[0].clicked.emit()
    pump(0.3)
    check("clicar numa câmera da lista do painel troca a câmera e grava a escolha",
          switched == [1, 0] and window.settings.camera_index == 0 and saved_settings().camera_index == 0
          and not shiboken6.isValid(camera_menu), str(switched))
    told = window.mic_hint.full() + " " + window.balloon.text()
    check("o mascote avisa a câmera nova", "Câmera dos gestos: Câmera da mesa" in told, told)
    if real_switch is not None:
        window.camera.switch = real_switch
    choose("four")
    choose("four")
    check("abrir com o Windows, a atualização e os comandos vêm depois",
          labels()[:3] == ["Abrir com o Windows", "Atualização", "Comandos e atalhos"], str(labels()))
    choose("four")
    check("desligar os gestos, navegador e nome vêm em seguida",
          labels()[:3] == ["Desligar os gestos", "Navegador do Chrome", "Nome"], str(labels()))
    choose("four")
    check("o “Oi”, a aparência e as contas vêm depois",
          labels() == ["Ouvir “Oi Piu”", "Aparência", "Contas do Piu", "Mais opções"], str(labels()))
    choose("victory")  # dois dedos: a segunda linha, Aparência
    check("Aparência pelos dedos mostra modelo, tema e cor primeiro, com o valor atual",
          labels() == ["Modelo", "Tema", "Cor do corpo", "Mais opções"] and window._gmenu.rows[1].value.text() == "Piu",
          str(labels()))
    choose("pointing")
    check("a lista de modelos começa pelo Piu, marcado como atual",
          labels() == ["Piu", "Orelhudo", "Orelhinha", "Mais opções"] and window._gmenu.rows[1].value.text() == "Atual",
          str(labels()))
    choose("four")
    check("a segunda parte dos modelos traz Cacho, Pinguim e Asas", labels()[:3] == ["Cacho", "Pinguim", "Asas"],
          str(labels()))
    choose("victory")
    check("dois dedos vestem o modelo Pinguim e o menu fica aberto, já marcando o novo",
          window.look == Look(design="pinguim") and window._gmenu is not None
          and window._gmenu.rows[2].value.text() == "Atual", str(window.look))
    choose("thumbs_down")
    check("voltando, a Aparência mostra o modelo novo", window._gmenu.rows[1].value.text() == "Pinguim")
    choose("victory")
    check("a lista de temas marca o atual", labels() == ["Clássico", "Estudioso", "Esportivo", "Mais opções"]
          and window._gmenu.rows[1].value.text() == "Atual", str(labels()))
    choose("three")
    check("três dedos vestem o tema Esportivo sem trocar o modelo, e o menu fica aberto",
          window.look == Look(design="pinguim").with_theme("esportivo")
          and window._gmenu is not None and window._gmenu.rows[3].value.text() == "Atual", str(window.look))
    choose("thumbs_down")
    check("voltando, a Aparência mostra o tema novo", window._gmenu.rows[2].value.text() == "Esportivo")
    choose("three")
    check("a lista de cores vem em partes de três", labels() == ["Coral", "Azul", "Verde", "Mais opções"], str(labels()))
    choose("four")
    choose("pointing")
    check("um dedo na segunda parte pinta de lilás, sem trocar modelo, olhos nem acessório",
          window.look == Look("lilas", "grandes", "bone", "pinguim"), str(window.look))
    if shots:
        window._gmenu.grab().save(str(shots / "8c-menu-aparencia.png"))
    choose("thumbs_down")
    choose("four")
    check("olhos e acessório ficam na segunda parte da Aparência", labels() == ["Olhos", "Acessório", "Mais opções"],
          str(labels()))
    choose("victory")
    check("Acessório lista Nenhum primeiro", labels()[:3] == ["Nenhum", "Óculos", "Boné"], str(labels()))
    choose("pointing")
    check("Nenhum tira o boné", window.look == Look("lilas", "grandes", "", "pinguim"), str(window.look))
    window.set_look(Look())
    window.close_gesture_menu()
    reopen("four", "four", "pointing", "four", "four", "four")
    choose("four")
    choose("four")
    check("fechar o mascote fica na última parte dos ajustes", labels()[-2:] == ["Fechar o mascote", "Mais opções"],
          str(labels()))
    choose("four")
    choose("four")
    choose("four")
    choose("three")
    check("Comandos e atalhos abre a página de comandos",
          window._gmenu is None and window.pages.currentIndex() == companion_module.PAGE_INFO)
    window._show_page(companion_module.PAGE_CHAT)

    chat.busy = True
    reopen()
    check("com a IA respondendo, a primeira opção é parar a resposta", labels()[0] == "Parar a resposta", str(labels()))
    stops = chat.interrupted
    choose("pointing")
    check("um dedo para a resposta", chat.interrupted == stops + 1 and window._gmenu is None)
    chat.busy = False

    reopen("pointing")
    check("um dedo pausa a IA", window.state.paused and window._gmenu is None)
    reopen()
    check("pausada, a primeira opção passa a liberar", labels()[0] == "Liberar a IA", str(labels()))
    choose("pointing")
    check("um dedo libera a IA", not window.state.paused)

    window._set_panel(False)
    pump(0.2)
    reopen("four")
    check("com o painel minimizado, o menu oferece abrir", labels()[2] == "Abrir o painel", str(labels()))
    choose("three")
    check("três dedos abrem o painel", window.panel.isVisible() and window._gmenu is None)

    reopen()
    script.hands = [hand(ROCK)]
    window.engine._emit("pose", pose="rock", fingers_up=2)
    window.engine._emit("swipe", direction="left")
    spot = QPoint(window._anchor)
    pump(0.5)
    script.hands = []
    check("com o menu aberto, o gesto do microfone e o passar a mão não valem",
          len(dictations) == 1 and window._anchor == spot and window._gmenu is not None)
    fingers_for(13.0, None)
    check("sem nenhuma escolha, o menu fecha sozinho", window._gmenu is None)

    # ---- limite de passos: a IA pausa a tarefa longa e continua por um clique, pela voz ou pela mão
    window._set_panel(True)
    chat.send("teste a coleção inteira")
    chat.busy = False
    chat.busy_changed.emit(False)
    chat.turn_finished.emit(True, companion_module.STEP_LIMIT)
    pump(0.3)
    last = window.chat_data["messages"][-1]
    check("no limite de passos, o painel avisa a pausa em vez de dizer que o chat falhou",
          last["role"] == "problem" and last["kind"] == "steps" and last["actions"] == ["continue"]
          and "falhou" not in last["title"] and str(window.settings.chat_max_steps) in last["text"], str(last))
    reopen()
    check("pausada no limite, a primeira opção do menu de gestos é continuar a tarefa",
          labels()[0] == "Continuar a tarefa", str(labels()))
    sent = len(chat.sent)
    choose("pointing")
    check("um dedo manda a IA continuar de onde parou",
          len(chat.sent) == sent + 1 and chat.sent[-1] == companion_module.CONTINUE_TEXT and window._gmenu is None,
          str(chat.sent[-1:]))
    chat.finish("Terminei o teste da coleção.")
    pump(0.2)
    reopen()
    check("depois de continuar, o menu volta a oferecer pausar a IA", labels()[0] == "Pausar a IA", str(labels()))
    window.close_gesture_menu()
    chat.turn_finished.emit(True, companion_module.STEP_LIMIT)
    pump(0.2)
    sent = len(chat.sent)
    window._open_link(companion_module.CONTINUE_LINK)
    check("o link Continuar do aviso também manda a IA seguir",
          len(chat.sent) == sent + 1 and chat.sent[-1] == companion_module.CONTINUE_TEXT, str(chat.sent[-1:]))
    window._open_link(companion_module.CONTINUE_LINK)
    check("com a IA trabalhando, o link Continuar não manda outra mensagem", len(chat.sent) == sent + 1)
    chat.finish("Pronto.")
    chat.turn_finished.emit(True, "a rede caiu")
    pump(0.2)
    last = window.chat_data["messages"][-1]
    check("uma falha de verdade vira um aviso legível, com o motivo guardado nos detalhes",
          last["role"] == "problem" and last["kind"] == "network" and last["detail"] == "a rede caiu"
          and "retry" in last["actions"], str(last))
    card = window.view.findChildren(companion_module.ProblemCard)[-1]
    check("o aviso mostra o rosto do mascote, o título e o botão de tentar de novo",
          card.face.pixmap() is not None and not card.face.pixmap().isNull() and card.title.text() == last["title"]
          and card.buttons["retry"].text() == "Tentar de novo" and card.text.isHidden())
    card.more.click()
    check("Ver detalhes mostra o erro original", not card.text.isHidden() and card.text.text() == "a rede caiu")
    check("depois de um problema o mascote fica sem graça por um instante", window.mascot.mood == "oops"
          or window._oops_until > 0)
    reopen()
    check("depois de uma falha, a primeira opção do menu de gestos é tentar de novo",
          labels()[0] == "Tentar de novo", str(labels()))
    window.close_gesture_menu()
    sent = len(chat.sent)
    bubbles = sum(m["role"] == "user" for m in window.chat_data["messages"])
    card.buttons["retry"].click()
    check("Tentar de novo manda a última mensagem outra vez, sem repetir o balão",
          len(chat.sent) == sent + 1 and sum(m["role"] == "user" for m in window.chat_data["messages"]) == bubbles,
          str(chat.sent[-1:]))
    chat.finish("Pronto.")

    # ---- login vencido: aviso em português, link para entrar e a mensagem de volta no campo
    opened: list = []
    real_popen, real_cli = companion_module.subprocess.Popen, companion_module.claude_cli
    found_cli = real_cli()
    check("o Claude Code que o chat usa é achado neste computador",
          found_cli is not None and os.path.isfile(found_cli), str(found_cli))
    companion_module.subprocess.Popen = lambda argv, **kwargs: opened.append((argv, kwargs))
    companion_module.claude_cli = lambda: r"C:\Programas\Claude Code\claude.exe"
    window.input.setPlainText("abra o gmail e o github nesta janela")
    window._send()
    chat.busy = False
    chat.busy_changed.emit(False)
    chat.turn_finished.emit(True, companion_module.LOGIN_NEEDED)
    pump(0.3)
    last = window.chat_data["messages"][-1]
    check("com o login vencido, o painel explica em português e oferece entrar de novo",
          last["role"] == "problem" and "login do Claude Code venceu" in last["title"] and last["actions"] == ["login"]
          and "falhou" not in last["text"], str(last))
    check("a mensagem que a IA não recebeu volta para o campo",
          window.input.toPlainText() == "abra o gmail e o github nesta janela", window.input.toPlainText())
    reopen()
    check("com o login vencido, a primeira opção do menu de gestos é entrar no Claude",
          labels()[0] == "Entrar no Claude", str(labels()))
    choose("pointing")
    check("um dedo abre o login num terminal",
          len(opened) == 1 and opened[0][0] == ["cmd.exe", "/k", r"C:\Programas\Claude Code\claude.exe", "auth", "login"]
          and opened[0][1].get("creationflags") == companion_module.subprocess.CREATE_NEW_CONSOLE and window._gmenu is None,
          str(opened))
    window._open_link(companion_module.LOGIN_LINK)
    check("o link Entrar de novo abre o mesmo login", len(opened) == 2)
    sent = len(chat.sent)
    window._send()
    check("depois de entrar, reenviar a mensagem limpa o aviso de login",
          len(chat.sent) == sent + 1 and chat.sent[-1].startswith("abra o gmail") and not window._login_needed)
    chat.finish("Pronto, abri os dois.")
    pump(0.2)
    reopen()
    check("com o login em dia, o menu volta a oferecer pausar a IA", labels()[0] == "Pausar a IA", str(labels()))
    window.close_gesture_menu()
    companion_module.claude_cli = lambda: None
    window._open_login()
    check("sem o Claude Code no computador, o mascote diz o comando em vez de abrir um terminal vazio",
          len(opened) == 2 and companion_module.LOGIN_COMMAND in window.chat_data["messages"][-1]["text"])
    window.attach("Captura da tela", "[anexo]")
    window._send()
    chat.busy = False
    chat.busy_changed.emit(False)
    chat.turn_finished.emit(True, companion_module.LOGIN_NEEDED)
    pump(0.2)
    check("quando a mensagem era só um anexo, o aviso não promete o texto de volta no campo",
          "voltou para o campo" not in window.chat_data["messages"][-1]["text"] and not window.input.toPlainText())
    window._login_needed = False
    companion_module.subprocess.Popen, companion_module.claude_cli = real_popen, real_cli

    # ---- atualização automática: conferir, avisar, instalar e contar o resultado
    updater = companion_module.updater
    Found, Release = updater.Found, updater.Release
    finds: list = []
    spawned: list = []
    quits: list = []
    answer: dict = {"found": Found("1.3.0"), "error": ""}

    def fake_find(log_dir, *_args, **_kwargs):
        finds.append(log_dir)
        if answer["error"]:
            raise updater.UpdateError(answer["error"])
        return answer["found"]

    updater.find = fake_find
    updater.spawn_apply = lambda release, kind, log_dir, pid, arguments, root=None: (
        spawned.append((release.tag, kind, pid)) or True)
    window.quit = lambda: quits.append(1)  # o teste não fecha o mascote de verdade

    def notes() -> list[str]:
        return [m.get("title", "") + " " + m["text"] if m["role"] == "problem" else m["text"]
                for m in window.chat_data["messages"] if m["role"] in ("note", "problem")]

    def checked(origin: str) -> None:
        window.check_update(origin)
        pump(0.5)

    window._set_panel(True)
    checked("manual")
    check("procurar atualização sem nada novo avisa que a versão é a mais recente",
          finds == [TMP] and "mais recente (1.3.0)" in window.mic_hint.full() and not spawned, window.mic_hint.full())
    checked("timer")
    check("a conferência de rotina sem nada novo não incomoda", not any("Saiu a versão" in text for text in notes()))

    answer["found"] = Found("1.3.0", Release("v9.0.0", "9.0.0"), "git", "")
    checked("timer")
    check("com o mascote em uso, a versão nova vira um aviso com o link Atualizar agora",
          "Saiu a versão 9.0.0" in notes()[-1] and companion_module.UPDATE_LINK in notes()[-1] and not spawned,
          notes()[-1])
    count = len(notes())
    checked("timer")
    check("a mesma versão não é avisada duas vezes", len(notes()) == count)
    reopen("four", "four", "pointing")
    for _ in range(4):  # as opções vêm em partes de três
        if "Atualização" in labels():
            break
        choose("four")
    slot = labels().index("Atualização") + 1 if "Atualização" in labels() else 1
    check("Ajustes oferece a atualização e mostra que há versão nova",
          "Atualização" in labels() and window._gmenu.rows[slot].value.text() == "Versão nova", str(labels()))
    choose({1: "pointing", 2: "victory", 3: "three"}[slot])
    check("a página de atualização mostra a chave e a versão pronta para instalar",
          labels() == ["Atualizar sozinho", "Atualizar para a 9.0.0"] and window._gmenu.heading.text() == "Atualização",
          str(labels()))
    choose("victory")
    pump(1.8)
    check("dois dedos instalam: o processo de atualização sobe e o mascote fecha",
          spawned == [("v9.0.0", "git", os.getpid())] and quits == [1] and window._gmenu is None,
          f"{spawned} {quits}")

    spawned.clear()
    quits.clear()
    window._update_told = ""
    checked("startup")
    pump(1.8)
    check("ao abrir, a versão nova é instalada sem ninguém pedir", spawned == [("v9.0.0", "git", os.getpid())] and quits == [1])
    spawned.clear()
    quits.clear()
    updater.write_state(TMP, result={"tag": "v9.0.0", "version": "9.0.0", "ok": False, "detail": "arquivo em uso",
                                     "seen": False})
    window._report_update()
    check("depois de uma atualização que falhou, o mascote conta o motivo e oferece tentar de novo",
          window.chat_data["messages"][-1].get("detail") == "arquivo em uso"
          and window.chat_data["messages"][-1].get("actions") == ["update"] and "9.0.0" in notes()[-1], notes()[-1])
    count = len(notes())
    window._report_update()
    check("o resultado da atualização é contado uma vez só", len(notes()) == count)
    window._update_told = ""
    checked("startup")
    pump(1.8)
    check("a versão que já falhou não é tentada sozinha de novo: fica o aviso",
          not spawned and not quits and "Atualizar agora" in notes()[-1], f"{spawned} {notes()[-1]}")
    window._open_link(companion_module.UPDATE_LINK)
    pump(1.8)
    check("o link do aviso instala a versão", spawned == [("v9.0.0", "git", os.getpid())] and quits == [1])
    spawned.clear()
    quits.clear()
    updater.write_state(TMP, result={"tag": "v9.0.0", "version": "9.0.0", "ok": True, "detail": "", "seen": False})
    window._report_update()
    check("depois de atualizar, o mascote avisa a versão e lembra de reiniciar o app do Claude",
          "Atualizei para a versão 9.0.0" in notes()[-1] and "app do Claude" in notes()[-1], notes()[-1])

    window._update_told = ""
    chat.busy = True
    checked("startup")
    pump(0.3)
    check("com a IA respondendo, a atualização espera: só o aviso aparece",
          not spawned and "Saiu a versão 9.0.0" in notes()[-1])
    window.apply_update()
    check("pedir a atualização no meio da resposta não fecha o mascote",
          not spawned and "Espere a resposta" in window.mic_hint.full(), window.mic_hint.full())
    chat.busy = False

    window._update_told = ""
    answer["found"] = Found("1.3.0", Release("v9.0.0", "9.0.0"), "git", "esta pasta tem mudanças locais no código")
    checked("startup")
    check("cópia de desenvolvimento não é atualizada: o aviso diz o motivo",
          not spawned and "não posso instalar sozinho: esta pasta tem mudanças locais" in notes()[-1], notes()[-1])
    check("sem versão pronta, Ajustes volta a oferecer procurar", window._update_label() == "Procurar atualização")

    answer["error"] = "não consegui falar com o GitHub (sem rede)"
    count = len(notes())
    checked("timer")
    check("sem internet, a conferência de rotina fica em silêncio", len(notes()) == count)
    checked("manual")
    check("sem internet, quem pediu a conferência recebe o motivo",
          "Não consegui conferir" in notes()[-1] and "sem rede" in notes()[-1], notes()[-1])
    answer["error"] = ""

    window._set_auto_update(False)
    with open(os.environ["PIU_CONFIG"], encoding="utf-8") as fh:
        stored = json.load(fh)
    check("desligar a atualização automática grava o ajuste e para a conferência de rotina",
          stored.get("auto_update") is False and not window._update_timer.isActive())
    answer["found"] = Found("1.3.0", Release("v9.0.0", "9.0.0"), "zip", "")
    window._update_told = ""
    checked("startup")
    pump(0.5)
    check("com a atualização automática desligada, nada é instalado sem pedir", not spawned)
    window._set_auto_update(True)
    check("religar volta a conferir de tempos em tempos", window._update_timer.isActive())
    window._update_timer.stop()
    window._update = None
    del window.quit

    reopen()
    chat.permission_requested.emit(81, "mouse_click", "Clicar (left) em (10, 20)")
    pump(0.6)
    check("um pedido de aprovação fecha o menu e fica com a mão", window._gmenu is None
          and (window.engine.snapshot_state()["ask_prompt"] or "").startswith("Permitir?"))
    window.engine._emit("palm")
    pump(0.4)
    check("durante o pedido, a mão aberta não abre o menu", window._gmenu is None)
    window._decide(False)
    pump(0.5)

    window.settings.mascot_gesture_menu = False
    window.engine._emit("palm")
    pump(0.4)
    check("com o menu desligado nos ajustes, a mão aberta não faz nada", window._gmenu is None)
    window.settings.mascot_gesture_menu = True
    reopen()
    window.start_annotation(hands=True)
    pump(0.5)
    check("a moldura fecha o menu e abre a marcação", window._gmenu is None and window._overlay is not None)
    window._overlay.cancel()
    pump(0.3)
    window._command_t = 0.0

    home = QPoint(window._anchor)
    window.engine._emit("swipe", direction="left")
    pump(0.4)
    moved = QPoint(window._anchor)
    inside = any(s.availableGeometry().adjusted(-4, -4, 4, 4).contains(window.geometry())
                 for s in QGuiApplication.screens())
    check("passar a mão para a esquerda leva o mascote para a esquerda (ou para a outra tela)",
          moved != home and inside, f"de {home} para {moved}, janela {window.geometry()}")
    window.engine._emit("swipe", direction="right")
    pump(0.4)
    check("passar a mão de volta devolve o mascote ao lugar", window._anchor == home, f"{window._anchor} x {home}")

    # abrir de novo pelo atalho com o mascote já aberto: ele vem para a tela do usuário
    window._set_panel(False)
    pump(0.2)
    start = window.screen()
    other = next((s for s in QGuiApplication.screens() if s != start), None)
    check("o atalho chama o mascote aberto pelo canal", ipc.call(TMP, "ui", "summon") is True)
    pump(0.4)
    check("abrir de novo pelo atalho abre o painel", window.panel.isVisible())
    window._set_panel(False)
    pump(0.2)
    window.summon((other or start).availableGeometry().center())
    pump(0.4)
    area = (other or start).availableGeometry()
    fits = window.width() <= area.width() and window.height() <= area.height()  # o CI tem tela de 1024x768
    check("abrir de novo pelo atalho traz o mascote para a tela do cursor, inteiro nela",
          window.screen() == (other or start) and window.panel.isVisible()
          and (not fits or area.adjusted(-4, -4, 4, 4).contains(window.geometry())),
          f"{window.geometry()} em {window.screen().name()}, área {area}")
    window.summon(start.availableGeometry().center())
    pump(0.4)
    check("e volta ao mesmo canto quando chamado na tela de antes", window._anchor == home, f"{window._anchor} x {home}")

    # o Windows deixa a janela em outro monitor sem o Qt saber (monitores com escalas diferentes)
    check("com a janela no lugar, a conferência do monitor não mexe em nada",
          window._native_screen_ok() and not window._fix_native_place())
    if other is not None:
        far = other.geometry()
        native = companion_module._window_rect(int(window.winId()))
        window._hold = True  # o Qt não registra o desvio como um arrasto do usuário
        ctypes.windll.user32.SetWindowPos(ctypes.c_void_p(int(window.winId())), None, far.x() + 40, far.y() + 40,
                                          0, 0, 0x0001 | 0x0004 | 0x0010)  # SWP_NOSIZE | NOZORDER | NOACTIVATE
        pump(0.3)
        window._hold = False
        moved_away = not window._native_screen_ok()
        fixed = window._fix_native_place()
        pump(0.4)
        check("janela deixada em outro monitor volta para o monitor do canto guardado",
              moved_away and fixed and window._native_screen_ok() and window._anchor == home,
              f"antes {native}, depois {companion_module._window_rect(int(window.winId()))}, canto {window._anchor}")

    # ----------------------------------------------------- canal com o servidor
    import piu.server as server

    done: dict = {}

    def remote() -> None:  # numa thread, como as ferramentas do servidor
        try:
            r = server.rt()
            done["remote"] = getattr(r.engine, "is_remote", False)
            done["status"] = server.gestures_status()
            done["frame"] = r.engine.grab_frame().shape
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
    check("servidor explica que os gestos não movem o mouse", "não movem o mouse" in done.get("status", ""),
          done.get("status", "")[:120])
    check("recado do Claude aparece no balão",
          window.balloon.isVisible() and "planilha" in window.balloon.text(), window.balloon.text())
    check("o balão não tira o mascote do lugar",
          window.mascot.mapToGlobal(window.mascot.rect().bottomRight()) == spot)
    shot("4-minimizado")
    check("gestures_stop desliga o motor do mascote", not window.engine.running)
    pump(0.3)
    check("câmera some do painel com os gestos desligados", window.camera_view.isHidden())

    # ------------------------------------------------------- modo conversa
    from piu import talk
    from piu.config import load_settings

    class FakeSpeaker:
        """A voz de mentira: anota o que seria dito, as pausas e as paradas."""

        def __init__(self, on_start) -> None:
            self.said: list[str] = []
            self.stops = 0
            self.paused = False
            self.speaking = False
            self.on_start = on_start

        @property
        def busy(self) -> bool:
            return self.speaking

        def speak(self, text: str, wait: bool = False, **_options) -> str:
            self.said.append(text)
            return ""

        def stop(self) -> None:
            self.stops += 1
            self.paused = self.speaking = False

        def pause(self) -> None:
            self.paused = True

        def resume(self) -> None:
            self.paused = False

    def end_turn() -> None:  # a resposta em curso parou (foi interrompida), sem texto novo
        chat.busy = False
        chat.busy_changed.emit(False)
        chat.turn_finished.emit(False, "")

    window._set_panel(True)
    if chat.busy:
        chat.finish("ok")
    window.input.clear()
    window._attachments = []
    window._refresh_attachments()
    pump(0.1)
    real_speaker = window.speaker
    voz = window.speaker = FakeSpeaker(real_speaker.on_start)
    opened: list[dict] = []
    window.recorder.start = lambda **options: opened.append(options)
    voice_before = window.voice_on
    window._set_voice(True)

    window.input.setPlainText("me explica o que é fck")
    window._send()
    chat.assistant_delta.emit("É a resistência")
    check("a voz não começa no meio de uma frase", voz.said == [], str(voz.said))
    chat.assistant_delta.emit(" do concreto. Medida")
    check("a primeira frase é lida enquanto a resposta ainda está chegando",
          voz.said == ["É a resistência do concreto."], str(voz.said))
    chat.assistant_delta.emit(" em megapascal.")
    chat.finish("É a resistência do concreto. Medida em megapascal.")
    pump(0.1)
    check("o fim da resposta é lido uma vez só, sem repetir o começo",
          voz.said == ["É a resistência do concreto.", "Medida em megapascal."], str(voz.said))
    check("fora do modo conversa, o microfone não abre sozinho e a mensagem vai para o modelo escolhido",
          opened == [] and chat.quick[-1] is False and "Modo conversa" not in chat.contexts[-1])
    voz.said.clear()
    window.input.setPlainText("oi")
    window._send()
    chat.finish("Olá! Tudo bem?")
    pump(0.1)
    check("resposta que chega inteira também é lida frase a frase", voz.said == ["Olá!", "Tudo bem?"], str(voz.said))
    window._set_voice(False)
    voz.said.clear()
    window.input.setPlainText("oi de novo")
    window._send()
    chat.assistant_delta.emit("Olá de novo. ")
    chat.finish("Olá de novo.")
    pump(0.1)
    check("com a voz desligada, nada é lido", voz.said == [])

    # "Oi {nome}": a escuta de verdade abriria o microfone; aqui ela é trocada por uma que só anota
    real_wake = window.wake

    class FakeWake:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def start(self) -> None:
            self.calls.append("start")

        def stop(self) -> None:
            self.calls.append("stop")

    fake_wake = window.wake = FakeWake()
    name = window.mascot_name()
    check("o ajuste do “Oi” usa o nome do mascote", window._wake_label() == f"Ouvir “Oi {name}”", window._wake_label())
    check("a escuta do “Oi” vem desligada", load_settings().wake_word is False
          and next(r for r in window._settings_menu().rows if r.text == window._wake_label()).switch.on is False)
    window._set_wake(True)
    pump(0.1)
    check("ligar o “Oi” guarda o ajuste, começa a ouvir e explica que o áudio fica no computador",
          load_settings().wake_word is True and fake_wake.calls == ["start"]
          and f"Oi {name}" in window.mic_hint.full() and "não sai do computador" in window.mic_hint.full(),
          f"{fake_wake.calls} {window.mic_hint.full()}")
    window._clear_hint(window.mic_hint.full())
    _title, wake_items = window._menu_items("settings")
    wake_item = next((item for item in wake_items if item["label"] == window._wake_label()), None)
    check("o menu de gestos liga e desliga o “Oi” sem mouse nem teclado",
          wake_item is not None and wake_item["value"] == "Ligado" and wake_item.get("stay"), str(wake_item))
    voz.speaking = True
    check("com o mascote falando, a escuta solta o microfone", window._mic_taken())
    voz.speaking = False
    check("parado, o microfone fica com a escuta", not window._mic_taken())
    window._set_panel(False)
    asked = len(dictations)
    window._on_wake("")
    pump(0.1)
    check("ouvir “Oi” abre o painel e o microfone", window.panel.isVisible() and len(dictations) == asked + 1,
          f"{window.panel.isVisible()} {len(dictations) - asked}")
    window._on_wake("abre o bloco de notas")
    pump(0.1)
    check("“Oi, abre o bloco de notas”: o pedido vai direto, sem abrir o microfone de novo",
          chat.sent[-1] == "abre o bloco de notas" and len(dictations) == asked + 1, f"{chat.sent[-1]!r}")
    chat.finish("Abri.")
    pump(0.1)
    window._set_wake(False)
    window._on_wake("")
    check("desligado, um “Oi” atrasado não faz nada e a escuta para",
          load_settings().wake_word is False and fake_wake.calls[-1] == "stop" and len(dictations) == asked + 1)
    window._clear_hint(window.mic_hint.full())
    window.wake = real_wake
    window.input.clear()

    asked = len(dictations)
    window._set_talk(True)
    pump(0.1)
    check("ligar o modo conversa liga a voz, guarda o ajuste e já abre o microfone",
          window.talk_on and window.voice_on and load_settings().talk_mode is True and len(dictations) == asked + 1,
          f"{window.talk_on} {window.voice_on} {len(dictations) - asked}")
    check("o mascote explica como falar e como parar",
          "depois do bipe" in window.mic_hint.full() and "tchau" in window.mic_hint.full(), window.mic_hint.full())
    window._clear_hint(window.mic_hint.full())
    menu = window._settings_menu()
    row = next(r for r in menu.rows if r.text == "Modo conversa")
    check("os Ajustes mostram o modo conversa ligado", row.switch.on is True and "Modo conversa" in menu.labels())
    menu.close()
    _title, items = window._menu_items("root")
    check("o menu de gestos liga e desliga o modo conversa sem mouse nem teclado",
          items[-1]["label"] == "Modo conversa" and items[-1]["value"] == "Ligado", str(items[-1]))

    window._on_mic_event(("transcribing", {"silence": 0.7, "audio": 1.8}))
    window._on_mic_event(("text", "qual a capital da França"))
    pump(0.1)
    check("no modo conversa, fala curta vai para o modelo rápido",
          chat.sent[-1] == "qual a capital da França" and chat.quick[-1] is True, f"{chat.sent[-1]} {chat.quick[-1]}")
    check("a IA é avisada de que a resposta será ouvida", "Modo conversa" in chat.contexts[-1], chat.contexts[-1])
    check("enquanto o mascote responde, o microfone fica de vigia, com a pausa e a espera do modo conversa",
          len(opened) == 1 and opened[0]["silence"] == settings.talk_silence_seconds
          and opened[0]["wait"] == settings.talk_wait_seconds and callable(opened[0]["watch"]), str(opened))
    state = opened[0]["watch"]
    check("antes de a resposta chegar, ainda não é a vez do usuário", state() == "pending")
    chat.assistant_delta.emit("Paris. ")
    voz.speaking = True
    voz.on_start()
    check("com a voz saindo, o microfone sabe que o som é do mascote", state() == "playing" and voz.said == ["Paris."])
    voz.paused = True
    check("com a voz pausada, o som que chega já não é dele", state() == "pending")
    voz.paused = False
    chat.finish("Paris.")
    pump(0.1)
    check("a resposta só acaba quando a voz termina de ler", state() == "playing")
    voz.speaking = False
    check("terminada a voz, é a vez do usuário", state() == "done")
    pump(0.9)
    times = window._last_times or {}
    check("o tempo de cada etapa da fala é medido",
          times.get("silence") == 0.7 and times.get("quick") is True and {"transcribe", "ai", "voice", "total"} <= set(times)
          and times["total"] >= 0.7, str(times))
    rows = talk.read_times(TMP)
    check("os tempos ficam guardados em logs, só com números",
          len(rows) == 1 and all(isinstance(value, (int, float, bool)) for key, value in rows[0].items() if key != "at"),
          str(rows))
    check("os Ajustes mostram quanto a última fala esperou", window._talk_sub().startswith("Última fala: ")
          and "até a voz" in window._talk_sub(), window._talk_sub())

    window._on_mic_event(("text", "abre o chrome pra mim"))
    pump(0.1)
    check("pedido que mexe no computador vai para o modelo escolhido", chat.quick[-1] is False and len(opened) == 2)
    chat.tool_used.emit("Abrir o Chrome")
    chat.finish("Abri o Chrome.")
    pump(0.1)
    window._on_mic_event(("text", "pode continuar"))
    pump(0.1)
    check("uma fala curta logo depois de uma tarefa continua com o modelo que a fazia", chat.quick[-1] is False)
    chat.finish("Certo.")
    pump(0.1)
    window._on_mic_event(("text", "e como você está"))
    pump(0.1)
    check("depois de uma resposta sem ferramentas, a conversa volta ao modelo rápido", chat.quick[-1] is True)
    chat.finish("Bem.")
    pump(0.1)
    chat.profile = None
    window._on_mic_event(("text", "me conta uma piada"))
    pump(0.1)
    check("sem modelo rápido nesta conta, tudo vai para o modelo escolhido", chat.quick[-1] is False)
    chat.finish("Piada.")
    chat.profile = ("haiku", "medium")
    pump(0.1)
    window.input.setPlainText("mensagem escrita")
    window._send()
    pump(0.1)
    check("mensagem escrita no modo conversa vai para o modelo escolhido, sem o aviso de resposta falada",
          chat.quick[-1] is False and "Modo conversa" not in chat.contexts[-1])
    chat.finish("Recebi.")
    pump(0.1)

    # falar por cima da voz
    window._on_mic_event(("text", "me fala do concreto protendido"))
    pump(0.1)
    chat.assistant_delta.emit("O concreto protendido usa cabos de aço. ")
    window._mic_callback("barge", "pause")
    check("falar por cima cala a voz na hora, antes de a interface saber", voz.paused)
    window._mic_callback("barge", "resume")
    pump(0.05)
    check("se era só o eco da própria voz, ela continua", not voz.paused)
    window._mic_callback("barge", "pause")
    window._mic_callback("barge", "confirm")
    window._on_mic_event(("listening", True))
    pump(0.05)
    check("confirmada a interrupção, a voz espera calada e o microfone mostra que está ouvindo",
          voz.paused and window.btn_mic.property("recording") == "true")
    stops, interrupted, sent, said = voz.stops, chat.interrupted, len(chat.sent), len(voz.said)
    window._on_mic_event(("transcribing", {"silence": 0.7, "audio": 1.0}))
    window._on_mic_event(("text", "na verdade quero saber de alvenaria"))
    pump(0.05)
    check("a fala que interrompeu para a voz e a resposta em curso",
          voz.stops == stops + 1 and chat.interrupted == interrupted + 1 and len(chat.sent) == sent,
          f"{voz.stops - stops} {chat.interrupted - interrupted} {len(chat.sent) - sent}")
    chat.assistant_delta.emit("Eles são tensionados antes da carga. ")
    check("o resto da resposta interrompida não é lido", len(voz.said) == said, str(voz.said[said:]))
    end_turn()
    pump(0.2)
    check("assim que a resposta para, a fala nova é enviada sozinha",
          chat.sent[-1] == "na verdade quero saber de alvenaria" and len(chat.sent) == sent + 1, chat.sent[-1])

    chat.assistant_delta.emit("A alvenaria é feita de blocos. ")
    vigils, stops = len(opened), voz.stops
    window._mic_callback("barge", "pause")
    window._mic_callback("barge", "confirm")
    pump(0.05)
    window._on_mic_event(("empty", "Não ouvi fala."))
    pump(0.05)
    check("se o que interrompeu não era fala, a voz continua de onde parou e o microfone volta a vigiar",
          not voz.paused and voz.stops == stops and chat.interrupted == interrupted + 1
          and len(opened) == vigils + 1 and opened[-1]["barge"] is None, f"{voz.paused} {opened[-1]}")
    window._mic_callback("barge", "pause")
    window._mic_callback("barge", "confirm")
    pump(0.05)
    window._on_mic_event(("empty", "Não ouvi fala."))
    pump(0.05)
    check("no segundo alarme falso da mesma resposta, a interrupção fica desligada até ela acabar",
          opened[-1]["barge"] is False and not voz.paused, str(opened[-1]))
    chat.finish("A alvenaria é feita de blocos.")
    pump(0.1)

    # a IA pergunta no meio da resposta: no modo conversa, a fala seguinte é a resposta
    window._on_mic_event(("text", "me ajuda a escolher o formato do relatório"))
    pump(0.1)
    state = opened[-1]["watch"]
    check("com a IA trabalhando, ainda não é a vez do usuário", state() == "pending")
    chat.question_requested.emit(31, [formato])
    pump(0.2)
    voz.speaking = True
    check("a pergunta da IA é lida, e o microfone espera a voz acabar", state() == "playing")
    voz.speaking = False
    check("lida a pergunta, o microfone abre para a resposta, mesmo com a IA à espera",
          state() == "done" and chat.busy)
    sent, vigils = len(chat.sent), len(opened)
    window._on_mic_event(("text", "em planilha"))
    pump(0.2)
    check("a fala responde à pergunta da IA, sem virar uma mensagem nova",
          chat.answered[-1] == (31, {"Qual formato do relatório?": "em planilha"}) and len(chat.sent) == sent
          and window.input.toPlainText() == "", str(chat.answered[-1]))
    check("respondida a pergunta, o microfone volta a vigiar o resto da resposta", len(opened) == vigils + 1)
    window.close_gesture_menu()
    chat.finish("Vou montar em planilha.")
    pump(0.1)

    sent = len(chat.sent)
    window._clear_hint(window.mic_hint.full())
    window._on_mic_event(("text", "Valeu, tchau!"))
    pump(0.1)
    check("a despedida não vai para a IA: o mascote só para de ouvir",
          len(chat.sent) == sent and "Parei de ouvir" in window.mic_hint.full() and not window.input.toPlainText(),
          window.mic_hint.full())
    window._clear_hint(window.mic_hint.full())
    window._on_mic_event(("empty", "Não ouvi nada."))
    pump(0.05)
    check("o silêncio depois da resposta fecha o microfone sem aviso",
          window.mic_hint.full() == "" and window.btn_mic.property("recording") == "false", window.mic_hint.full())

    guard = _threading.Thread(target=time.sleep, args=(1.0,))
    guard.start()
    take = window.recorder._take = stt.Take(guard=True)
    take.thread = guard
    stops = voz.stops
    check("de vigia, o microfone não conta como gravando", window.recorder.guarding and not window.recorder.listening)
    Companion.start_dictation(window)
    check("o gesto do microfone no meio da resposta pede a palavra: a voz para e o microfone ouve já",
          take.skip.is_set() and voz.stops == stops + 1 and window._voice_muted)
    guard.join()
    window.recorder._take = None

    # ---- "pode parar" com a IA trabalhando para a IA, não só o microfone
    window._on_mic_event(("text", "me explica o que é um pilar"))
    pump(0.1)
    chat.assistant_delta.emit("Um pilar é um elemento vertical. ")
    window._mic_callback("barge", "pause")
    window._mic_callback("barge", "confirm")
    pump(0.05)
    interrupted, sent, vigils = chat.interrupted, len(chat.sent), len(opened)
    window._on_mic_event(("text", "Pode parar."))
    check("“pode parar” interrompe a IA, não vira mensagem e o microfone segue aberto",
          chat.interrupted == interrupted + 1 and len(chat.sent) == sent and len(opened) == vigils + 1
          and not window.input.toPlainText() and "Parei a resposta" in window.mic_hint.full(), window.mic_hint.full())
    end_turn()
    pump(0.1)
    window._clear_hint(window.mic_hint.full())
    window._on_mic_event(("text", "me explica o que é uma viga"))
    pump(0.1)
    interrupted = chat.interrupted
    window._on_mic_event(("text", "tchau"))
    check("“tchau” com a IA trabalhando só fecha o microfone, e o aviso diz que a tarefa continua",
          chat.interrupted == interrupted and "A tarefa continua" in window.mic_hint.full(), window.mic_hint.full())
    window._clear_hint(window.mic_hint.full())

    # ---- a pergunta da IA é lida antes de o microfone abrir
    state = opened[-1]["watch"]
    seen: list[str] = []
    real_fill = window._fill_question
    window._fill_question = lambda: (seen.append(state()), real_fill())
    chat.question_requested.emit(41, [etapas, formato])
    del window._fill_question
    check("enquanto a pergunta não foi entregue à voz, ainda não é a vez do usuário",
          seen == ["pending"] and voz.said[-1] == etapas["question"] and state() == "done", f"{seen} {state()}")
    vigils = len(opened)
    window._on_mic_event(("text", "só isso"))
    pump(0.1)
    check("com uma pergunta na tela, “só isso” é a resposta, não uma despedida",
          window._question() is not None and window._question()["question"] == formato["question"]
          and "Parei de ouvir" not in window.mic_hint.full(), window.mic_hint.full())
    check("e a pergunta seguinte também é lida", voz.said[-1] == formato["question"] and len(opened) == vigils + 1)

    # ---- resposta por clique ou pelos dedos: a conversa segue igual
    talking = _threading.Thread(target=time.sleep, args=(1.5,))
    talking.start()
    take = window.recorder._take = stt.Take()
    take.thread = talking
    vigils = len(opened)
    window._pick_option("PDF")
    check("responder por clique ou pelos dedos fecha a escuta e volta a vigiar o resto da resposta",
          take.over and len(opened) == vigils + 1 and state() == "pending", f"{take.over} {len(opened) - vigils} {state()}")
    pump(0.1)
    said = len(voz.said)
    chat.assistant_delta.emit("Certo, em PDF. ")
    check("o que a IA diz depois da resposta é lido", voz.said[said:] == ["Certo, em PDF."], str(voz.said[said:]))
    window.close_gesture_menu()
    chat.finish("Certo, em PDF.")
    pump(0.1)

    # ---- o microfone falha depois de uma interrupção: a voz não fica presa
    window._on_mic_event(("text", "me explica o que é uma laje"))
    pump(0.1)
    window._mic_callback("barge", "pause")
    window._mic_callback("barge", "confirm")
    pump(0.05)
    window._on_mic_event(("error", "Falha ao transcrever."))
    check("se o microfone falha depois da interrupção, a voz continua e nada fica pendente",
          not voz.paused and not window._barged, f"{voz.paused} {window._barged}")

    # ---- tomar a palavra vale só para a resposta em curso
    window._take_the_floor()
    chat.finish("Uma laje é um elemento plano.")
    pump(0.1)
    said = len(voz.said)
    chat.assistant_delta.emit("O comando em segundo plano terminou. ")
    chat.assistant_text.emit("O comando em segundo plano terminou.")
    check("o aviso que a IA dá depois, por conta própria, é lido",
          voz.said[said:] == ["O comando em segundo plano terminou."], str(voz.said[said:]))

    # ---- a marcação da tela tira o microfone da conversa e devolve ao fechar
    talking = _threading.Thread(target=time.sleep, args=(3.0,))
    talking.start()
    take = window.recorder._take = stt.Take(guard=True)
    take.thread = talking
    real_open = window._open_overlay
    window._open_overlay = lambda *_args: setattr(window, "_capturing", False)
    window.start_annotation()
    pump(0.4)
    check("abrir a marcação da tela libera o microfone para ditar os comentários",
          take.over and not window.recorder.active)
    vigils = len(opened)
    window._on_annotation(None)
    pump(0.2)
    check("fechada a marcação, o microfone volta para a conversa", len(opened) == vigils + 1, str(len(opened) - vigils))
    window._open_overlay = real_open
    window.recorder._take = None

    # ---- um aviso que já estava na fila quando a gravação foi cancelada
    sent = len(chat.sent)
    window.mic_event.emit((window.recorder.serial - 1, ("text", "fala cancelada")))
    pump(0.1)
    check("aviso atrasado de uma gravação cancelada é ignorado",
          len(chat.sent) == sent and not window.input.toPlainText(), window.input.toPlainText())

    window._on_hotkey("talk")
    pump(0.1)
    check("o comando talk desliga o modo conversa e guarda o ajuste",
          not window.talk_on and load_settings().talk_mode is False and "desligado" in window.mic_hint.full())
    window._clear_hint(window.mic_hint.full())
    vigils = len(opened)
    window._on_mic_event(("text", "qual a capital da Itália"))
    pump(0.1)
    check("desligado, o ditado volta ao normal: modelo escolhido e microfone fechado depois da resposta",
          chat.quick[-1] is False and len(opened) == vigils and "Modo conversa" not in chat.contexts[-1])
    chat.finish("Roma.")
    pump(0.1)
    del window.recorder.start
    window.speaker = real_speaker
    window._set_voice(voice_before)

    # ---- aba MCPs: os servidores dos modelos locais, colar JSON, ligar e desligar, e o caminho pelos dedos
    own_mcp = os.path.join(TMP, "mcp-mascote.json")
    with open(own_mcp, "w", encoding="utf-8") as fh:
        json.dump({"mcpServers": {"planilhas": {"command": "uvx", "args": ["planilhas-mcp"],
                                                "env": {"PLANILHA_TOKEN": "segredo-da-planilha-9"}}}}, fh)
    studio_mcp = os.path.join(TMP, "lmstudio-mcp.json")
    with open(studio_mcp, "w", encoding="utf-8") as fh:
        json.dump({"mcpServers": {"busca": {"url": "https://mcp.busca.exemplo/mcp?key=chave-da-busca-1"}}}, fh)
    real_files = mcpservers.external_files
    mcpservers.external_files = lambda: [(mcpservers.LMSTUDIO, "LM Studio", studio_mcp)]
    settings.mcp_config, settings.mcp_enabled = own_mcp, {}
    chat.provider = "ollama"
    page = window.mcp_page
    window.show_mcps()
    pump(0.1)
    check("a aba MCPs abre no painel e lista os servidores encontrados",
          window.pages.currentIndex() == companion_module.PAGE_MCP and list(page.rows) == ["planilhas", "busca"],
          str(list(page.rows)))
    meta = {name: row[1].text() for name, row in page.rows.items()}
    check("cada servidor diz de onde veio e se está ligado",
          meta["planilhas"] == "Mascote  ·  Ligado" and meta["busca"] == "LM Studio  ·  Desligado", str(meta))
    shown_text = " ".join(label.text() for label in page.findChildren(QLabel))
    check("o endereço aparece com a chave mascarada", "chave-da-busca-1" not in shown_text
          and "https://mcp.busca.exemplo/mcp?key=•••" in shown_text)
    check("Ajustes leva à aba MCPs com o Ollama", "MCPs dos modelos locais" in window._settings_menu().labels())
    reloads = chat.reloaded
    busca_row = next(w for w in page.findChildren(ClickFrame) if w.property("server") == "busca")
    busca_row.clicked.emit()
    pump(0.05)
    check("clicar no servidor liga, grava no config.json e reabre o modelo local",
          load_settings().mcp_enabled.get("busca") == "on" and chat.reloaded == reloads + 1
          and page.rows["busca"][1].text() == "LM Studio  ·  Ligado", page.rows["busca"][1].text())

    page.field.setPlainText('{"novo": {"command": "npx" "args": []}}')
    check("JSON com erro não grava nada e explica em português",
          page.check() is False and page.error.isVisible() and "falta uma vírgula" in page.error.text()
          and not page.review.isVisible(), page.error.text())
    page.field.setPlainText("""claude mcp add-json arquivos '{"type":"stdio","command":"npx","args":["-y","@mcp/arquivos","--api-key","sk-abcdef123456"],"env":{"ARQ_TOKEN":"token-que-nao-aparece"}}'""")
    check("JSON certo abre a conferência sem ativar ainda", page.check() is True and page.review.isVisible()
          and "arquivos" not in json.load(open(own_mcp, encoding="utf-8"))["mcpServers"])
    review = " ".join(label.text() for label in page.review.findChildren(QLabel))
    check("a conferência mostra o comando, mascara os segredos e avisa que o servidor roda programas",
          "Roda: npx -y @mcp/arquivos --api-key •••" in review and "ARQ_TOKEN=•••" in review
          and "token-que-nao-aparece" not in review and "sk-abcdef123456" not in review
          and "roda no seu computador" in review, review)
    pump(0.1)
    shot("mcp_conferir")
    reloads = chat.reloaded
    check("Ativar grava no arquivo do mascote e liga", page.activate() is True
          and json.load(open(own_mcp, encoding="utf-8"))["mcpServers"]["arquivos"]["env"] == {"ARQ_TOKEN": "token-que-nao-aparece"}
          and load_settings().mcp_enabled.get("arquivos") == "on" and "arquivos" in page.rows
          and chat.reloaded == reloads + 1 and not page.review.isVisible() and page.field.toPlainText() == "")
    check("o aviso de ativado diz em que arquivo gravou", "mcp-mascote.json" in page.info.text(), page.info.text())

    mcpservers.set_status("planilhas", "ok", tools=3)
    mcpservers.set_status("busca", "error", "não respondeu em 40 s")
    page.update_status()
    check("a lista mostra conectado, com as ferramentas, e o erro com o motivo",
          page.rows["planilhas"][1].text().endswith("Conectado · 3 ferramentas")
          and page.rows["busca"][1].text().endswith("Erro: não respondeu em 40 s")
          and page.rows["planilhas"][0].color == ui.LIGHT and page.rows["busca"][0].color == ui.DANGER)
    pump(0.1)
    shot("mcp_lista")
    remove = next(b for b in page.findChildren(companion_module.QToolButton) if b.objectName() == "delete"
                  and b.parent() is not None and b.parent().property("server") == "arquivos")
    remove.click()
    check("o primeiro clique em remover só arma", "arquivos" in page.rows and remove.text() == "Remover?")
    remove.click()
    pump(0.05)
    check("o segundo clique remove do arquivo do mascote",
          "arquivos" not in page.rows and "arquivos" not in json.load(open(own_mcp, encoding="utf-8"))["mcpServers"])
    check("os servidores de outros programas não têm botão de remover",
          not any(b.objectName() == "delete" and b.parent().property("server") == "busca"
                  for b in page.findChildren(companion_module.QToolButton) if b.parent() is not None))

    window._show_page(companion_module.PAGE_CHAT)
    window._set_panel(False)
    script.hands = []  # gestos ligados (sem gestos, o menu fecha), sem mão à vista: o teste entrega as poses
    window.engine.start(show_preview=False)
    pump(0.5)
    _title, root_items = window._menu_items("root")
    check("o menu de gestos leva a Ajustes", any(item.get("go") == "settings" for item in root_items))
    window.open_gesture_menu("settings")
    window._hand_timer.stop()  # o teste entrega as poses
    check("Ajustes, com um modelo local, tem os MCPs na segunda parte",
          window._gmenu is not None and window._gmenu.heading.text() == "Ajustes")
    choose("four")
    check("os MCPs aparecem com quantos estão ligados", labels()[2] == "MCPs dos modelos locais"
          and window._gmenu.rows[3].value.text() == "2 de 2", f"{labels()} {window._gmenu.rows[3].value.text()}")
    choose("three")
    check("dois dedos abrem a lista dos servidores, com o estado de cada um",
          labels() == ["planilhas", "busca", "Abrir a aba MCPs"]
          and window._gmenu.rows[1].value.text() == "Conectado · 3", f"{labels()}")
    choose("pointing")
    check("um dedo desliga o servidor e o menu continua aberto",
          load_settings().mcp_enabled.get("planilhas") == "off" and window._gmenu is not None
          and window._gmenu.rows[1].value.text() == "Desligado", window._gmenu.rows[1].value.text() if window._gmenu else "")
    choose("pointing")
    check("um dedo de novo liga", load_settings().mcp_enabled.get("planilhas") == "on")
    choose("three")
    check("Abrir a aba MCPs mostra a aba no painel", window._gmenu is None and window.panel.isVisible()
          and window.pages.currentIndex() == companion_module.PAGE_MCP)
    window._show_page(companion_module.PAGE_CHAT)
    window.engine.stop()
    pump(0.3)
    mcpservers.clear_status(["planilhas", "busca"])
    mcpservers.external_files = real_files
    settings.mcp_config, settings.mcp_enabled = "", {}
    chat.provider = "claude"

    # As telas invisíveis em que a IA trabalha aparecem acima do campo de texto. O clique abre a janela de assistir.
    window._set_panel(True)
    folder = Path(TMP) / desks.FOLDER
    folder.mkdir(exist_ok=True)

    def fake_desk(key: str, name: str, in_chat: bool = True, pid: int = 0, busy: bool = True) -> None:
        (folder / f"{key}.json").write_text(json.dumps({
            "pid": pid or os.getpid(), "name": name, "doing": f"Lendo a página de {name}" if busy else desks.WAITING,
            "since": time.time(), "chat": in_chat, "busy": busy}), encoding="utf-8")

    def fake_page(key: str, color: str, title: str) -> None:
        picture = QImage(1280, 900, QImage.Format.Format_RGB32)
        picture.fill(QColor("#FFFFFF"))
        painter = QPainter(picture)
        painter.fillRect(0, 0, 1280, 74, QColor(color))
        painter.setFont(ui.font(34, True))
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(36, 48, title)
        for row in range(4):
            painter.fillRect(36, 120 + row * 190, 240, 160, QColor("#E6EAED"))
            painter.fillRect(306, 130 + row * 190, 620 - row * 60, 26, QColor("#C9D1D7"))
            painter.fillRect(306, 176 + row * 190, 420, 18, QColor("#E6EAED"))
        painter.end()
        picture.save(str(folder / f"{key}.jpg"))

    def answer(text: str) -> None:
        window._asking.trigger(text)
        pump(0.1)

    window._look_for_desks()
    check("sem tela invisível, não há linha nem página de gestos",
          not window.deskbar.isVisible() and "Telas invisíveis" not in gesture_labels())
    fake_desk("a", "preços")
    fake_page("a", "#336699", "Loja de teste")
    (folder / "a.passo").write_text("digitar “teclado” em “Busca”", encoding="utf-8")
    window._desks_t = 0.0
    window._refresh()
    pump(0.1)
    check("a tela invisível aberta aparece no painel, com o passo que a IA está dando",
          window.deskbar.isVisible() and "preços" in window.desk_text.full() and "digitar “teclado”" in window.desk_text.full())
    shot("telas-invisiveis")
    window.deskbar.clicked.emit()
    pump(0.4)
    viewer = window.viewer
    tile = viewer.tiles["a"]
    check("o clique na linha abre a janela de assistir, e não fecha nada",
          viewer.isVisible() and not tile.picture.image.isNull() and not (folder / "a.fechar").exists())
    check("a janela avisa a tela de que alguém está olhando", desks.watched(str(folder / "a")))
    check("ela diz o que a IA faz, e a borda acende", tile.doing.full().startswith("Digitar “teclado”") and tile.picture.live)
    shot("assistir-uma", viewer)
    before = tile.picture.image.copy()
    fake_page("a", "#996633", "Loja de teste, página 2")
    os.utime(folder / "a.jpg", (time.time() + 5, time.time() + 5))
    pump(0.5)
    check("a imagem se renova enquanto o usuário olha", tile.picture.image != before)

    fake_desk("b", "e-mail", in_chat=False, busy=False)
    fake_page("b", "#7A4E9C", "Formulário de teste")
    fake_desk("morta", "antiga", pid=2 ** 31 - 7)
    window._look_for_desks()
    pump(0.3)
    check("duas telas ficam lado a lado, e a de um programa que já saiu é esquecida",
          [d.name for d in window._desks] == ["preços", "e-mail"] and not (folder / "morta.json").exists()
          and [t.desk.name for t in viewer.shown()] == ["preços", "e-mail"])
    check("a tela parada não fica acesa e diz que espera", not viewer.tiles["b"].picture.live
          and viewer.tiles["b"].doing.full() == "Esperando o próximo passo")
    shot("assistir-duas", viewer)
    size = viewer.size()
    viewer.resize(560, 900)
    pump(0.1)
    tall = viewer.tiles["a"].y() != viewer.tiles["b"].y() and viewer.tiles["a"].x() == viewer.tiles["b"].x()
    viewer.resize(1300, 460)
    pump(0.1)
    check("numa janela alta elas se empilham; numa larga, ficam lado a lado",
          tall and viewer.tiles["a"].y() == viewer.tiles["b"].y())
    viewer.resize(size)
    viewer.tiles["b"].picture.clicked.emit()
    pump(0.1)
    check("o clique numa imagem amplia só aquela tela", [t.desk.name for t in viewer.shown()] == ["e-mail"]
          and viewer.btn_every.isVisible() and not viewer.tiles["a"].isVisible())
    QTest.keyClick(viewer, Qt.Key.Key_Escape)
    pump(0.1)
    check("Esc volta para todas, sem fechar a janela", len(viewer.shown()) == 2 and viewer.isVisible())

    # Mexer numa tela: o canal é o de verdade; do outro lado, em vez de uma tela, um caderno de anotações.
    import threading

    from piu import takeover, viewer as viewer_module

    class Pad:
        framed, fresh, _hand = (1, (0, 0, 1280, 900)), threading.Event(), 0

    class Notes(takeover.Reins):
        def act(self, what: str, *more) -> None:
            if more == ("recuse",):
                raise ValueError("A janela fechou.")
            told.append((what, *more))

    told: list[tuple] = []
    viewer.tiles["b"].hands.click()
    pump(0.1)
    check("uma tela que não deixa mexer explica por quê", not viewer.mine and "não deixou você mexer" in viewer.note.full())
    reins = Notes(Pad(), str(folder / "a"))
    tile = viewer.tiles["a"]
    tile.hands.click()
    pump(0.4)
    check("“Mexer” entrega a tela ao usuário: ela fica grande, e a IA espera",
          viewer.mine == "a" and [t.desk.name for t in viewer.shown()] == ["preços"] and reins.held
          and not reins.free.is_set() and "A IA espera" in viewer.note.full())
    check("a janela mostra com quem ela está", tile.hands.text() == "Devolver" and tile.picture.mine
          and tile.doing.full() == "Esta tela está com você", tile.doing.full())
    shot("mexer", viewer)
    wide, high = tile.picture.width(), tile.picture.height()
    QTest.mouseClick(tile.picture, Qt.MouseButton.LeftButton, pos=QPoint(wide // 2, high // 4))
    for letter in "Olá ç":  # o keyClicks do Qt só conhece letras sem acento
        key = Qt.Key.Key_Space if letter == " " else Qt.Key(ord(letter.upper()))
        QApplication.sendEvent(tile.picture, QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, letter))
    for key, held in ((Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier), (Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier),
                      (Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier), (Qt.Key.Key_Shift, Qt.KeyboardModifier.NoModifier)):
        QTest.keyClick(tile.picture, key, held)
    until_told = time.monotonic() + 3
    while len(told) < 9 and time.monotonic() < until_told:
        pump(0.02)
    check("o clique chega como fração da imagem", told[0][0] == "clique" and abs(told[0][1] - 0.5) < 0.01
          and abs(told[0][2] - 0.25) < 0.01 and told[0][3:] == ("left", False), str(told[:1]))
    check("as teclas chegam na ordem, com acentos, atalhos, Tab e Esc, e o Shift sozinho não conta",
          told[1:] == [("texto", "O"), ("texto", "l"), ("texto", "á"), ("teclas", "space"), ("texto", "ç"), ("teclas", "tab"),
                       ("teclas", "ctrl+a"), ("teclas", "esc")], str(told[1:]))
    check("o Esc foi para a tela, e a janela segue aberta", viewer.isVisible() and viewer.mine == "a")
    tile.picture.acted.emit(("texto", "recuse"))
    pump(0.3)
    check("o que a tela recusa aparece na janela", viewer.note.full() == "A janela fechou.", viewer.note.full())
    QTest.keyClick(tile.picture, Qt.Key.Key_F11)
    pump(0.2)
    check("F11 deixa em tela cheia, sem perder a tela", viewer.isFullScreen() and viewer.mine == "a"
          and viewer.btn_full.text() == "Sair da tela cheia")
    viewer.btn_full.click()
    pump(0.2)
    tile.hands.click()
    pump(0.4)
    check("“Devolver” solta a tela, e a IA continua", not viewer.mine and reins.free.is_set() and not (folder / "a.meu").exists()
          and tile.hands.text() == "Mexer" and not viewer.isFullScreen() and viewer._timer.interval() == viewer_module.DeskViewer.BEAT)
    viewer.tiles["a"].hands.click()
    pump(0.3)
    viewer.close()
    pump(0.3)
    check("fechar a janela também devolve a tela", reins.free.is_set() and not viewer.mine)
    window.watch_desks()
    viewer.enlarge("")
    pump(0.3)

    # Fechar uma tela sempre pede uma segunda resposta.
    viewer.tiles["a"].button.click()
    pump(0.1)
    ask = window._asking
    check("“Fechar tela” pergunta antes, e diz o que se perde",
          ask.isVisible() and not (folder / "a.fechar").exists() and ask.labels() == ["Fechar a tela", "Manter aberta"]
          and any("no meio de uma tarefa" in label.text() for label in ask.findChildren(QLabel)), str(ask.labels()))
    spot = viewer.tiles["a"].button.mapToGlobal(viewer.tiles["a"].button.rect().center())
    check("a pergunta não nasce debaixo do mouse: o clique repetido não acerta “Fechar”",
          not ask.rows[0].rect().contains(ask.rows[0].mapFromGlobal(spot)))
    shot("assistir-pergunta", ask)
    answer("Manter aberta")
    check("“Manter aberta” não fecha nada", not list(folder.glob("*.fechar")))
    viewer.tiles["a"].button.click()
    pump(0.1)
    QTest.keyClick(window._asking, Qt.Key.Key_Escape)
    pump(0.1)
    check("Esc na pergunta também deixa aberta", not list(folder.glob("*.fechar")))
    viewer.tiles["a"].button.click()
    pump(0.1)
    answer("Fechar a tela")
    check("confirmado, pede ao servidor para fechar só aquela tela",
          (folder / "a.fechar").exists() and not (folder / "b.fechar").exists())
    (folder / "a.fechar").unlink()
    viewer.btn_close_all.click()
    pump(0.1)
    check("“Fechar todas” também pergunta", window._asking.labels()[0] == "Fechar todas" and not list(folder.glob("*.fechar")))
    answer("Manter abertas")
    viewer.close()
    pump(0.1)
    check("fechar a janela de assistir não fecha tela nenhuma", not viewer.isVisible() and not list(folder.glob("*.fechar"))
          and len(desks.seen(TMP)) == 2)
    pump(0.1)
    (folder / "a.ver").unlink(missing_ok=True)
    pump(1.2)
    check("sem ninguém olhando, a tela não é filmada", not desks.watched(str(folder / "a")))

    # Fechar o mascote derruba as telas da IA dele: também pergunta.
    quits: list[bool] = []
    real_quit, window.quit = window.quit, lambda: quits.append(True)
    window.btn_close.click()
    pump(0.1)
    check("com a IA trabalhando numa tela, fechar o mascote pergunta antes", not quits
          and window._asking.labels() == ["Manter aberto", "Fechar mesmo assim"], str(window._asking.labels()))
    shot("fechar-mascote", window._asking)
    answer("Manter aberto")
    check("“Manter aberto” mantém", not quits)
    window.close()
    pump(0.1)
    check("Alt+F4 passa pela mesma pergunta", not quits and window._asking.isVisible())
    answer("Fechar mesmo assim")
    check("confirmado, o mascote fecha", quits == [True])
    fake_desk("a", "preços", in_chat=False)
    window.btn_close.click()
    pump(0.1)
    check("telas de outro programa não prendem o mascote, porque não fecham com ele", quits == [True, True])
    fake_desk("a", "preços")

    # O mesmo só com a mão.
    check("com tela aberta, o menu de gestos também a mostra", gesture_labels()[1] == "Telas invisíveis")
    window.engine.start(show_preview=False)
    pump(0.2)
    reopen("victory", "pointing")
    pump(0.2)
    check("com dois gestos, a janela de assistir abre", window._gmenu is None and viewer.isVisible())
    ipc_result = window.handle_ipc("ui", "watch", (), {})
    pump(0.1)
    check("a IA também pode abri-la, se o usuário pedir", ipc_result is True and viewer.isVisible())
    reopen("victory", "victory")
    check("fechar com a mão leva a uma pergunta, com a opção segura primeiro",
          labels() == ["Manter aberta", "Fechar a tela"] and not list(folder.glob("*.fechar")), str(labels()))
    choose("pointing")
    check("um dedo mantém a tela aberta", window._gmenu is None and not list(folder.glob("*.fechar")))
    reopen("victory", "victory", "victory")
    check("dois dedos confirmam e fecham só aquela", [p.name for p in folder.glob("*.fechar")] == ["a.fechar"])
    window.engine.stop()
    pump(0.2)
    _title, items = window._menu_items("desk:")
    items[1]["run"]()
    check("dá para fechar todas só com a mão", (folder / "b.fechar").exists())
    check("fechar o mascote com a mão também pergunta",
          any(item["label"] == "Fechar o mascote" and item.get("go") == "quit" for item in window._menu_items("settings")[1])
          and [item["label"] for item in window._menu_items("quit")[1]] == ["Manter aberto", "Fechar mesmo assim"])
    window.quit = real_quit
    for name in ("c", "d"):
        fake_desk(name, {"c": "voos", "d": "hotéis"}[name])
        fake_page(name, {"c": "#2F7D5B", "d": "#B4502E"}[name], {"c": "Agência de teste", "d": "Hotéis de teste"}[name])
    window._look_for_desks()
    pump(0.4)
    check("quatro telas cabem na mesma janela", len(viewer.shown()) == 4
          and all(t.isVisible() and t.picture.width() > 250 for t in viewer.shown()))
    check("as imagens aparecem inteiras, sem distorcer",
          all(abs(t.picture.width() / t.picture.height() - 1280 / 900) < 0.02 for t in viewer.shown()))
    shot("assistir-quatro", viewer)
    scale = window.settings.mascot_scale
    window.set_scale(1.3)
    pump(0.2)
    check("a janela de assistir acompanha o tamanho da interface", viewer.k == window.k and len(viewer.shown()) == 4
          and viewer.btn_close_all.isVisible())
    window.set_scale(scale)
    pump(0.2)
    for name in ("c", "d"):
        for path in folder.glob(f"{name}.*"):
            path.unlink()
    window._look_for_desks()
    late = desks.Seen("sumida", "sumida", "", 0, "")
    late.close(TMP)
    check("fechar uma tela que já fechou não deixa um pedido perdido", not (folder / "sumida.fechar").exists())
    chat.busy = True
    chat.finish("Pronto.")
    pump(0.1)
    check("quando a resposta termina, só as telas do mascote são liberadas",
          (folder / "a.fim").exists() and not (folder / "b.fim").exists())
    (folder / "a.fim").unlink()
    chat.turn_finished.emit(True, companion_module.STEP_LIMIT)
    pump(0.1)
    check("no limite de passos, a tela espera o “continue”", not (folder / "a.fim").exists())
    for path in folder.iterdir():
        path.unlink()
    window._look_for_desks()
    check("a linha some quando a última tela fecha", not window.deskbar.isVisible() and window.desk_text.full() == "")
    check("para quem assistia, fica a última imagem, com o aviso de que a tela fechou",
          viewer.isVisible() and all(t.picture.over and not t.button.isVisible() for t in viewer.shown())
          and "já fechou" in viewer.shown()[0].doing.full())
    shot("assistir-fechada", viewer)
    viewer.close()
    window.watch_desks()
    pump(0.1)
    check("sem tela nenhuma, a janela diz quando elas aparecem", viewer.empty.isVisible() and not viewer.tiles)
    viewer.close()

    # Contas do Piu.
    from piu import accounts

    window.settings.accounts_folder = str(Path(TMP) / "contas")
    told_page: list[str] = []
    real_open, real_erase = accounts.open_for_user, accounts.erase
    accounts.open_for_user = lambda settings, page="": told_page.append(page) or "Navegador de teste"
    menu = window._settings_menu()
    check("os Ajustes mostram as telas e as contas, mesmo sem nenhuma",
          [next(r for r in menu.rows if r.text == name).value for name in ("Telas invisíveis", "Contas do Piu")]
          == ["Nenhuma aberta", "Nenhuma ainda"])
    shot("ajustes-com-contas", menu)
    pump(0.3)  # a janela das telas acabou de fechar: um menu aberto junto fecharia com ela
    menu = window._show_accounts_menu()
    check("entrar sozinho e preencher códigos vêm desligados",
          [next(r for r in menu.rows if r.text == name).switch.on for name in ("Entrar sozinho", "Preencher códigos")]
          == [False, False])
    check("sem contas, não há o que apagar", "Apagar estas contas" not in menu.labels())
    shot("contas", menu)
    menu.trigger("Entrar sozinho")
    check("ligar “Entrar sozinho” fica gravado", window.settings.accounts_login
          and json.loads(Path(os.environ["PIU_CONFIG"]).read_text(encoding="utf-8"))["accounts_login"] is True)
    menu.trigger("Abrir e entrar nas contas")
    pump(0.2)  # entre um clique e outro de verdade, o menu anterior já terminou de fechar
    window._show_accounts_menu().trigger("Trazer as senhas do meu navegador")
    pump(0.2)
    check("abre o navegador do Piu, e a página de trazer senhas", told_page == ["", "import"], str(told_page))
    _title, items = window._menu_items("accounts")
    items[2]["run"]()
    check("com a mão também", window.settings.accounts_codes and window._menu_items("accounts")[1][1]["value"] == "Ligado")
    (Path(TMP) / "contas" / "Default").mkdir(parents=True)
    erased: list[bool] = []
    accounts.erase = lambda settings: erased.append(True)
    window._settings_menu().trigger("Contas do Piu")  # o caminho inteiro: Ajustes, Contas do Piu, Apagar
    pump(0.3)
    opened = next(m for m in window.findChildren(companion_module.Popover) if "Apagar estas contas" in m.labels())
    opened.trigger("Apagar estas contas")
    pump(0.3)
    check("apagar as contas pergunta antes", not erased and window._asking.labels() == ["Manter", "Apagar"],
          str(window._asking.labels()))
    answer("Apagar")
    check("confirmado, apaga", erased == [True])
    accounts.open_for_user, accounts.erase = real_open, real_erase
    window._set_accounts("accounts_login", False)
    window._set_accounts("accounts_codes", False)

    menu = window._settings_menu()
    check("trabalhar sem o mouse do usuário já vem ligado",
          next(r for r in menu.rows if r.text == "Trabalhar sem o meu mouse").switch.on is True)
    menu.trigger("Trabalhar sem o meu mouse")
    saved = json.loads(Path(os.environ["PIU_CONFIG"]).read_text(encoding="utf-8"))
    check("desligar vale na hora e fica gravado para o servidor", settings.quiet_first is False
          and saved.get("quiet_first") is False)
    title, items = window._menu_items("permission")
    row = next(item for item in items if item["label"] == "Trabalhar sem o meu mouse")
    was = row["value"]
    row["run"]()
    now = next(item for item in window._menu_items("permission")[1] if item["label"] == row["label"])["value"]
    check("com a mão, o mesmo ajuste fica em Permissões", title == "Permissões" and (was, now) == ("Desligado", "Ligado")
          and settings.quiet_first is True, f"{was} {now}")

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
