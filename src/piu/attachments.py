"""Arquivos e pastas anexados ao chat: o que vai escrito na mensagem para a IA achar e ler cada um.

A IA roda nesta máquina e tem ferramenta de leitura, então o anexo é o caminho do arquivo, e não o
conteúdo dele. Arquivos de texto pequenos vão junto, para poupar um passo.
"""

from __future__ import annotations

import os

PICTURES = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp")
MAX_FILES = 10  # anexos por vez: mais que isso é uma pasta
INLINE_BYTES = 12_000  # arquivo de texto até este tamanho vai inteiro na mensagem
TEXT = (
    ".txt", ".md", ".csv", ".tsv", ".json", ".log", ".xml", ".yaml", ".yml", ".ini", ".toml", ".sql", ".html",
    ".css", ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".cs", ".c", ".cpp", ".h", ".go", ".rs", ".php", ".rb",
    ".ps1", ".bat", ".cmd", ".sh", ".env", ".cfg",
)
KINDS = {
    ".pdf": "PDF", ".docx": "documento do Word", ".doc": "documento do Word", ".xlsx": "planilha do Excel",
    ".xls": "planilha do Excel", ".xlsm": "planilha do Excel", ".pptx": "apresentação do PowerPoint",
    ".ppt": "apresentação do PowerPoint", ".csv": "planilha em CSV", ".txt": "texto", ".md": "texto em Markdown",
    ".json": "JSON", ".xml": "XML", ".zip": "arquivo compactado", ".rar": "arquivo compactado",
    ".7z": "arquivo compactado", ".dwg": "desenho do AutoCAD", ".dxf": "desenho DXF", ".ifc": "modelo IFC",
    ".rvt": "modelo do Revit", ".nwd": "modelo do Navisworks", ".mpp": "cronograma do Project",
    ".ipynb": "caderno Jupyter", ".mp4": "vídeo", ".mp3": "áudio", ".wav": "áudio", ".msg": "e-mail do Outlook",
    ".eml": "e-mail",
}
# Formatos que a leitura direta não abre: a IA precisa de uma skill ou do terminal para extrair o conteúdo.
PACKED = (".docx", ".doc", ".xlsx", ".xls", ".xlsm", ".pptx", ".ppt", ".zip", ".rar", ".7z", ".msg", ".mpp")


def is_picture(path: str) -> bool:
    return str(path).lower().endswith(PICTURES)


def size_text(size: int) -> str:
    """Tamanho no formato brasileiro: 820 bytes, 12 KB, 1,2 MB."""
    if size < 1024:
        return f"{size} bytes"
    for unit, scale in (("KB", 1024), ("MB", 1024 ** 2), ("GB", 1024 ** 3)):
        if size < scale * 1024 or unit == "GB":
            value = size / scale
            text = f"{value:.0f}" if value >= 10 or unit == "KB" else f"{value:.1f}".replace(".", ",")
            return f"{text} {unit}"
    return f"{size} bytes"


def kind(path: str) -> str:
    extension = os.path.splitext(path)[1].lower()
    if extension in KINDS:
        return KINDS[extension]
    if extension in PICTURES:
        return "imagem"
    return f"arquivo {extension}" if extension else "arquivo"


def _inline(path: str, size: int) -> str | None:
    """O conteúdo de um arquivo de texto pequeno, ou None se ele não for texto ou for grande."""
    if size > INLINE_BYTES or not path.lower().endswith(TEXT):
        return None
    try:
        with open(path, "rb") as handle:
            data = handle.read(INLINE_BYTES + 1)
    except OSError:
        return None
    if b"\x00" in data:
        return None
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def describe(path: str) -> tuple[str, str] | None:
    """O rótulo do anexo e o texto que acompanha a mensagem. None se o caminho não existe."""
    path = os.path.abspath(str(path))
    name = os.path.basename(path.rstrip("\\/")) or path
    if os.path.isdir(path):
        try:
            count = len(os.listdir(path))
        except OSError:
            count = 0
        items = "1 item" if count == 1 else f"{count} itens"
        return f"Pasta: {name}", (f"Pasta anexada por mim: {path} ({items}). Use este caminho para listar e ler "
                                  "o que precisar dela.")
    if not os.path.isfile(path):
        return None
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    text = f"Arquivo anexado por mim: {path} ({kind(path)}, {size_text(size)})."
    content = _inline(path, size)
    if content is not None:
        return name, f"{text} O conteúdo dele está abaixo.\n<<<\n{content}\n>>>"
    if path.lower().endswith(PACKED):
        return name, (f"{text} A leitura direta não abre este formato: use uma skill de documentos ou o terminal "
                      "para extrair o conteúdo antes de responder.")
    return name, f"{text} Leia o arquivo por este caminho antes de responder."
