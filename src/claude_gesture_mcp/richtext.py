"""As respostas da IA na tela: Markdown com títulos, listas, tabelas, citações e código com botão de copiar.

A resposta é cortada em pedaços (``split``): texto corrido, código, citação e linha divisória. Cada pedaço
tem o seu widget. Enquanto a resposta chega, só o pedaço que mudou é refeito, e nada acima dele anda.
"""

from __future__ import annotations

import re
import textwrap
from typing import NamedTuple

from PySide6.QtCore import QMimeData, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QBrush, QColor, QDesktopServices, QGuiApplication, QTextBlockFormat, QTextCharFormat, QTextCursor, QTextDocument,
    QTextFormat, QTextFrameFormat, QTextLength, QTextOption, QTextTable,
)
from PySide6.QtWidgets import QFrame, QLabel, QTextBrowser, QToolButton, QWidget

from . import ui

_FENCE = re.compile(r"^(\s*)(`{3,}|~{3,})\s*([^\s`{]*)[^`]*$")
_RULE = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_QUOTE = re.compile(r"^ {0,3}>[ \t]?")
_KEYWORDS = frozenset("""
    and as assert async await break case catch class const continue def default defer del do done echo elif else end
    enum esac except exec export extends extern false fi final finally fn for foreach from func function global go if
    impl implements import in include instanceof interface is lambda let local loop match mod module mut namespace new
    nil none nonlocal not null or package param pass private protected pub public raise readonly ref return self
    static struct super switch template then this throw throws trait true try type typedef typeof undefined union
    unless until use using var void where while with yield select insert update delete into values create table alter
    drop join left right inner outer on group by order having limit set begin commit int float double bool boolean
    string str list dict
""".split())
_NO_CASE = {"sql", "powershell", "ps1", "pwsh", "ps", "vb", "vba", "bat", "cmd"}
_HASH = {"", "python", "py", "bash", "sh", "shell", "zsh", "powershell", "ps1", "pwsh", "ps", "ruby", "rb", "yaml",
         "yml", "toml", "ini", "dockerfile", "make", "makefile", "r", "perl", "conf", "env"}
_PLAIN = {"text", "txt", "plain", "plaintext", "log", "output", "console", "csv", "markdown", "md"}
NAMES = {"py": "Python", "python": "Python", "js": "JavaScript", "javascript": "JavaScript", "ts": "TypeScript",
         "typescript": "TypeScript", "ps1": "PowerShell", "pwsh": "PowerShell", "powershell": "PowerShell",
         "sh": "Shell", "bash": "Bash", "shell": "Shell", "json": "JSON", "html": "HTML", "css": "CSS", "sql": "SQL",
         "yaml": "YAML", "yml": "YAML", "toml": "TOML", "xml": "XML", "cs": "C#", "csharp": "C#", "cpp": "C++",
         "c": "C", "java": "Java", "go": "Go", "rust": "Rust", "rs": "Rust", "php": "PHP", "md": "Markdown",
         "markdown": "Markdown", "bat": "Prompt", "cmd": "Prompt", "csv": "CSV", "text": "Texto", "txt": "Texto",
         "diff": "Diff", "jsx": "JSX", "tsx": "TSX", "ini": "INI", "": "Código"}


class Piece(NamedTuple):
    kind: str  # "text", "code", "quote" ou "rule"
    text: str = ""
    lang: str = ""


def split(source: str) -> list[Piece]:
    """Corta o Markdown nos pedaços que têm aparência própria. Uma cerca de código ainda sem o fim (a
    resposta está chegando) já vale como código."""
    pieces: list[Piece] = []
    prose: list[str] = []

    def flush() -> None:
        text = "\n".join(prose).strip("\n")
        prose.clear()
        if text.strip():
            pieces.append(Piece("text", textwrap.dedent(text).rstrip()))

    lines = source.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        fence = _FENCE.match(line)
        if fence:
            flush()
            indent, mark = len(fence[1].expandtabs(4)), fence[2]
            body = []
            i += 1
            closing = re.compile(rf"^\s*{re.escape(mark[0])}{{{len(mark)},}}\s*$")
            while i < len(lines) and not closing.match(lines[i]):
                row = lines[i].expandtabs(4)
                body.append(row[min(indent, len(row) - len(row.lstrip())):])
                i += 1
            i += 1
            pieces.append(Piece("code", "\n".join(body).strip("\n"), fence[3].lower()))
        elif _QUOTE.match(line):
            flush()
            body = []
            while i < len(lines) and _QUOTE.match(lines[i]):
                body.append(_QUOTE.sub("", lines[i], count=1))
                i += 1
            pieces.append(Piece("quote", "\n".join(body).strip("\n")))
        elif _RULE.match(line) and not (prose and prose[-1].strip() and "-" in line):
            flush()  # logo abaixo de um texto, os traços fariam dele um título: esses ficam no texto
            pieces.append(Piece("rule"))
            i += 1
        else:
            prose.append(line)
            i += 1
    flush()
    while pieces and pieces[-1].kind == "rule":  # uma linha no fim não divide nada
        pieces.pop()
    return pieces


def tokens(code: str, lang: str) -> list[tuple[int, int, str]]:
    """Trechos do código que ganham cor: (início, tamanho, "comment" | "string" | "word" | "number")."""
    lang = lang.lower()
    if lang in _PLAIN or len(code) > 40_000:
        return []
    if lang == "diff":
        found, at = [], 0
        for line in code.split("\n"):
            if line[:1] in "+-" and line:
                found.append((at, len(line), "string" if line[0] == "+" else "removed"))
            at += len(line) + 1
        return found
    comments = [r"/\*.*?(?:\*/|\Z)", r"(?<![:\w])//[^\n]*"] if lang not in _HASH or not lang else []
    if lang in _HASH:
        comments.append(r"(?<![\w$&])#(?![0-9a-fA-F]{3,8}\b)[^\n]*")
    if lang in ("sql", "lua", "haskell"):
        comments.append(r"--[^\n]*")
    if lang in ("html", "xml", "svg"):
        comments = [r"<!--.*?(?:-->|\Z)"]
    if lang == "json":
        comments = []
    strings = r"\"\"\".*?(?:\"\"\"|\Z)|'''.*?(?:'''|\Z)|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`"
    pattern = re.compile(
        (f"(?P<comment>{'|'.join(comments)})|" if comments else "")
        + rf"(?P<string>{strings})|(?P<number>\b\d[\d_.]*\b)|(?P<word>[A-Za-z_][\w]*)", re.DOTALL)
    found = []
    for match in pattern.finditer(code):
        kind = match.lastgroup or ""
        if kind == "word":
            word = match[0].lower() if lang in _NO_CASE else match[0]
            if word not in _KEYWORDS and match[0] not in ("True", "False", "None"):
                continue
        found.append((match.start(), match.end() - match.start(), kind))
    return found


def _walk(doc: QTextDocument):
    block = doc.begin()
    while block.isValid():
        yield block
        block = block.next()


def fill(doc: QTextDocument, source: str, pixels: int, color: str = ui.TEXT) -> None:
    """Põe o Markdown no documento com a tipografia do painel."""
    doc.setMarkdown(source, QTextDocument.MarkdownFeature.MarkdownDialectGitHub
                    | QTextDocument.MarkdownFeature.MarkdownNoHTML)
    doc.setDocumentMargin(0)
    doc.setIndentWidth(round(pixels * 1.45))
    cursor = QTextCursor(doc)
    cursor.beginEditBlock()
    tasks = []
    blocks = list(_walk(doc))
    for at, block in enumerate(blocks):
        here = QTextCursor(block)
        form = block.blockFormat()
        level = form.headingLevel()
        in_table = here.currentTable() is not None
        listed = block.textList() is not None
        last = at == len(blocks) - 1
        fresh = QTextBlockFormat(form)
        fresh.setLineHeight(128 if not level else 116, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
        if in_table:
            fresh.setTopMargin(0)
            fresh.setBottomMargin(0)
        elif level:
            fresh.setTopMargin(0 if at == 0 else round(pixels * (1.0 if level <= 2 else 0.75)))
            fresh.setBottomMargin(round(pixels * 0.38))
        elif listed:
            more = not last and blocks[at + 1].textList() is not None
            fresh.setTopMargin(0)
            fresh.setBottomMargin(0 if last else round(pixels * (0.18 if more else 0.7)))
        else:
            fresh.setTopMargin(0)
            fresh.setBottomMargin(0 if last else round(pixels * 0.7))
        if form.marker() != QTextBlockFormat.MarkerType.NoMarker:
            tasks.append((block.position(), form.marker() == QTextBlockFormat.MarkerType.Checked))
            fresh.setMarker(QTextBlockFormat.MarkerType.NoMarker)
        here.setBlockFormat(fresh)
        fragments = []
        walk = block.begin()
        while not walk.atEnd():
            piece = walk.fragment()
            if piece.isValid():
                fragments.append((piece.position(), piece.length(), QTextCharFormat(piece.charFormat())))
            walk += 1
        for position, length, style in fragments:
            style.setForeground(QColor(color))
            size = pixels
            if level:
                size = round(pixels * {1: 1.5, 2: 1.32, 3: 1.14}.get(level, 1.0))
                if level <= 2:  # os títulos têm a voz do mascote; os menores, a do texto
                    style.setFontFamilies(ui.DISPLAY)
                style.setFontWeight(600)
            elif style.fontWeight() > 500:
                style.setFontWeight(600)
            if style.fontFixedPitch():
                style.setFontFamilies(ui.MONO)
                style.setFontFixedPitch(False)  # senão o Qt troca a família pela dele
                style.setBackground(QColor(ui.CODE_INLINE))
                size = max(9, round(size * 0.92))
            if style.isAnchor():
                style.setForeground(QColor(ui.LINK))
                style.setFontUnderline(True)
                style.setUnderlineColor(QColor(ui.LINK_LINE))
            style.clearProperty(QTextFormat.Property.FontSizeAdjustment.value)
            style.setProperty(QTextFormat.Property.FontPixelSize.value, size)
            here.setPosition(position)
            here.setPosition(position + length, QTextCursor.MoveMode.KeepAnchor)
            here.setCharFormat(style)
    for frame in doc.rootFrame().childFrames():
        if isinstance(frame, QTextTable):
            _table(frame, pixels)
    for position, done in reversed(tasks):  # de trás para a frente: cada marca empurra o que vem depois
        here = QTextCursor(doc.findBlock(position))
        items = here.currentList()
        indent = items.format().indent() if items is not None else 1
        if items is not None:
            items.remove(here.block())
        form = here.blockFormat()
        form.setIndent(0)
        form.setLeftMargin(round(pixels * 1.5) * indent)
        form.setTextIndent(-round(pixels * 1.5))
        here.setBlockFormat(form)
        mark = QTextCharFormat()
        mark.setFontFamilies(["Segoe UI Symbol"])
        mark.setProperty(QTextFormat.Property.FontPixelSize.value, pixels)
        mark.setForeground(QColor(ui.OK if done else ui.FAINT))
        here.insertText("\u2611" if done else "\u2610", mark)
        mark.setFontFamilies(ui.SANS)
        here.insertText("\u2002", mark)
    cursor.endEditBlock()


def _table(table: QTextTable, pixels: int) -> None:
    """Tabela sem grade: só uma linha fina entre as linhas, e o cabeçalho mais discreto que os dados."""
    form = table.format()
    form.setBorder(0)
    form.setBorderStyle(QTextFrameFormat.BorderStyle.BorderStyle_None)
    form.setBorderCollapse(True)
    form.setCellSpacing(0)
    form.setCellPadding(0)
    form.setTopMargin(round(pixels * 0.2))
    form.setBottomMargin(round(pixels * 0.8))
    form.setWidth(QTextLength(QTextLength.Type.PercentageLength, 100))
    table.setFormat(form)
    solid = QTextFrameFormat.BorderStyle.BorderStyle_Solid
    for row in range(table.rows()):
        for column in range(table.columns()):
            cell = table.cellAt(row, column)
            style = cell.format().toTableCellFormat()
            style.setTopPadding(round(pixels * 0.42))
            style.setBottomPadding(round(pixels * 0.42))
            style.setLeftPadding(0 if column == 0 else round(pixels * 0.5))
            style.setRightPadding(0 if column == table.columns() - 1 else round(pixels * 0.5))
            if row < table.rows() - 1:
                style.setBottomBorder(1)
                style.setBottomBorderStyle(solid)
                style.setBottomBorderBrush(QBrush(QColor(ui.LINE_STRONG if row == 0 else ui.BORDER)))
            cell.setFormat(style)
            if row == 0:
                head = cell.firstCursorPosition()
                head.setPosition(cell.lastCursorPosition().position(), QTextCursor.MoveMode.KeepAnchor)
                tone = QTextCharFormat()
                tone.setForeground(QColor(ui.MUTED))
                tone.setFontWeight(600)
                head.mergeCharFormat(tone)


class Sheet(QTextBrowser):
    """Um documento sem moldura nem rolagem própria: a altura é sempre a do texto."""

    def __init__(self, name: str) -> None:
        super().__init__()
        self.setObjectName(name)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                     | Qt.TextInteractionFlag.LinksAccessibleByMouse)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)  # para o Ctrl+C
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.setOpenLinks(False)
        self.anchorClicked.connect(self._open)
        self.viewport().setAutoFillBackground(False)
        self.document().setDocumentMargin(0)

    @staticmethod
    def _open(url: QUrl) -> None:
        """Só endereços da web e de e-mail: um link escrito pela IA não abre programa nem arquivo."""
        if url.scheme().lower() in ("http", "https", "mailto"):
            QDesktopServices.openUrl(url)

    def wheelEvent(self, event) -> None:
        event.ignore()  # quem rola é a conversa

    def loadResource(self, kind, url):  # noqa: N802 - nome do Qt
        return None  # imagens citadas na resposta não são buscadas

    def height_for(self, width: int) -> int:
        self.document().setTextWidth(width)
        return max(14, round(self.document().size().height() + 0.49))


class TextPiece(Sheet):
    def __init__(self, pixels: int, color: str = ui.TEXT) -> None:
        super().__init__("prose")
        self._pixels, self._color, self._source = pixels, color, None

    def load(self, piece: Piece) -> None:
        if piece.text != self._source:
            self._source = piece.text
            fill(self.document(), piece.text, self._pixels, self._color)

    def fit(self, width: int) -> int:
        height = self.height_for(width)
        self.setFixedSize(width, height)
        return height


class QuotePiece(QFrame):
    def __init__(self, pixels: int) -> None:
        super().__init__()
        self.setObjectName("quote")
        self._text = TextPiece(pixels, ui.MUTED)
        self._text.setParent(self)
        self._pad = pixels

    def load(self, piece: Piece) -> None:
        self._text.load(Piece("text", piece.text))

    def fit(self, width: int) -> int:
        height = self._text.fit(width - self._pad)
        self._text.move(self._pad, 1)
        self.setFixedSize(width, height + 2)
        return height + 2


class RulePiece(QFrame):
    def __init__(self, _pixels: int) -> None:
        super().__init__()
        self.setObjectName("popsep")

    def load(self, piece: Piece) -> None:
        pass

    def fit(self, width: int) -> int:
        self.setFixedSize(width, 1)
        return 1


class CopyButton(QToolButton):
    """Copia e confirma no próprio botão: "Copiar" vira "Copiado" por um instante."""

    def __init__(self, pixels: int, text: str = "Copiar") -> None:
        super().__init__()
        self.setObjectName("copy")
        self._text, self._size = text, round(pixels * 1.1)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.setIconSize(QSize(self._size, self._size))
        self.payload = lambda: QMimeData()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._rest)
        self.clicked.connect(lambda _checked=False: self.copy())
        self._rest()

    def _rest(self) -> None:
        self.setText(self._text)
        self.setIcon(ui.icon("copy", ui.FAINT, self._size))

    def copy(self) -> None:
        QGuiApplication.clipboard().setMimeData(self.payload())
        self.setText("Copiado")
        self.setIcon(ui.icon("check", ui.OK, self._size))
        self._timer.start(1600)


class CodePiece(QFrame):
    """Bloco de código: o nome da linguagem, o botão de copiar e o código, que rola para o lado."""

    def __init__(self, pixels: int) -> None:
        super().__init__()
        self.setObjectName("codecard")
        self._pixels, self._piece = pixels, None
        self._pad = round(pixels * 0.85)
        self.label = QLabel(self)
        self.label.setObjectName("codelang")
        self.copy = CopyButton(pixels)
        self.copy.setParent(self)
        self.copy.payload = self._mime
        self.sheet = Sheet("codetext")
        self.sheet.setParent(self)
        self.sheet.setWordWrapMode(QTextOption.WrapMode.NoWrap)
        self.sheet.setLineWrapMode(QTextBrowser.LineWrapMode.NoWrap)
        self.sheet.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

    def _mime(self) -> QMimeData:
        data = QMimeData()
        data.setText(self._piece.text if self._piece else "")
        return data

    def load(self, piece: Piece) -> None:
        if piece == self._piece:
            return
        self._piece = piece
        self.label.setText(NAMES.get(piece.lang, piece.lang.capitalize()))
        self.label.adjustSize()
        doc = self.sheet.document()
        doc.setPlainText(piece.text)
        doc.setDocumentMargin(0)
        cursor = QTextCursor(doc)
        cursor.beginEditBlock()
        cursor.select(QTextCursor.SelectionType.Document)
        base = QTextCharFormat()
        base.setFontFamilies(ui.MONO)
        base.setProperty(QTextFormat.Property.FontPixelSize.value, max(9, round(self._pixels * 0.9)))
        base.setForeground(QColor(ui.CODE_TEXT))
        cursor.setCharFormat(base)
        spacing = QTextBlockFormat()
        spacing.setLineHeight(130, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
        cursor.setBlockFormat(spacing)
        for start, length, kind in tokens(piece.text, piece.lang):
            cursor.setPosition(start)
            cursor.setPosition(start + length, QTextCursor.MoveMode.KeepAnchor)
            style = QTextCharFormat()
            style.setForeground(QColor(ui.CODE_COLORS[kind]))
            cursor.mergeCharFormat(style)
        cursor.endEditBlock()
        self.sheet.moveCursor(QTextCursor.MoveOperation.Start)  # sem isto, a vista fica no fim do código

    def fit(self, width: int) -> int:
        pad = self._pad
        self.copy.adjustSize()
        head = self.copy.height() + round(pad * 0.5)
        room = width - 2 * pad
        self.label.ensurePolished()  # a fonte do estilo só vale depois de polido: medir antes cortava o rótulo
        self.label.adjustSize()
        self.label.move(pad, (head - self.label.height()) // 2 + 1)
        self.copy.move(width - self.copy.width() - round(pad * 0.4), (head - self.copy.height()) // 2 + 1)
        doc = self.sheet.document()
        doc.setTextWidth(-1)
        height = round(doc.size().height() + 0.49)
        if doc.idealWidth() > room:
            height += self.sheet.horizontalScrollBar().sizeHint().height() + 2
        self.sheet.setGeometry(pad, head, room, height)
        self.sheet.setFixedSize(room, height)
        self.sheet.verticalScrollBar().setValue(0)
        self.setFixedSize(width, head + height + round(pad * 0.75))
        return self.height()


_WIDGETS = {"text": TextPiece, "quote": QuotePiece, "rule": RulePiece, "code": CodePiece}


class ClaudeText(QWidget):
    """Resposta da IA: texto corrido, sem balão."""

    copied = Signal()

    def __init__(self, text: str, width: int, pixels: int) -> None:
        super().__init__()
        self._width, self._pixels = width, pixels
        self._parts: list[tuple[str, QWidget]] = []
        self._copy: CopyButton | None = None
        self.raw = ""
        self.setCursor(Qt.CursorShape.IBeamCursor)  # o texto é selecionável
        self.set_text(text)

    def pieces(self) -> list[QWidget]:
        return [widget for _kind, widget in self._parts]

    def set_text(self, text: str) -> None:
        self.raw = text
        found = split(text) or [Piece("text", "…")]
        for at, piece in enumerate(found):
            if at < len(self._parts) and self._parts[at][0] != piece.kind:
                self._drop(at)
            if at == len(self._parts):
                widget = _WIDGETS[piece.kind](self._pixels)
                widget.setParent(self)
                widget.ensurePolished()
                self._parts.append((piece.kind, widget))
                widget.show()
            self._parts[at][1].load(piece)
        self._drop(len(found))
        self._place()

    def _drop(self, start: int) -> None:
        for _kind, widget in self._parts[start:]:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        del self._parts[start:]

    def set_width(self, width: int) -> None:
        self._width = width
        self._place()

    def offer_copy(self) -> None:
        """A resposta terminou: embaixo dela entra o botão que a copia inteira."""
        if self._copy is None and self.raw.strip():
            self._copy = CopyButton(self._pixels)
            self._copy.setParent(self)
            self._copy.payload = self._mime
            self._copy.show()
            self._place()

    def _mime(self) -> QMimeData:
        data = QMimeData()
        data.setText(self.raw)
        doc = QTextDocument()  # para colar no Word ou no e-mail já formatado, sem as cores do painel
        doc.setMarkdown(self.raw, QTextDocument.MarkdownFeature.MarkdownDialectGitHub
                        | QTextDocument.MarkdownFeature.MarkdownNoHTML)
        data.setHtml(doc.toHtml())
        return data

    def _place(self) -> None:
        """Um embaixo do outro, em posições exatas. Sem layout: a altura não passa por um valor
        intermediário, e o texto não pula enquanto a resposta é escrita."""
        y, before = 0, ""
        for kind, widget in self._parts:
            if before:
                y += round(self._pixels * (1.1 if "rule" in (kind, before) else 0.8))
            height = widget.fit(self._width)
            widget.move(0, y)
            y += height
            before = kind
        if self._copy is not None:
            self._copy.adjustSize()
            y += round(self._pixels * 0.35)
            self._copy.move(-round(self._pixels * 0.35), y)
            y += self._copy.height()
        self.setFixedSize(self._width, y)
