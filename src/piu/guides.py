"""As skills do Piu, servidas pelo próprio servidor MCP.

A pasta ``plugin/skills/`` do projeto é a fonte única. O Claude Code e o app do Claude carregam as skills pelo
plugin; os outros clientes e os modelos locais chegam às mesmas páginas pela ferramenta ``guide`` e pelos
recursos ``skill://piu/<nome>/SKILL.md``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .config import PROJECT_ROOT
from .uia import fold

FOLDER = PROJECT_ROOT / "plugin" / "skills"


@dataclass(frozen=True)
class Guide:
    name: str
    description: str
    path: Path

    @property
    def body(self) -> str:
        return _split(self.path.read_text(encoding="utf-8"))[1]

    @property
    def references(self) -> list[Path]:
        return sorted((self.path.parent / "references").glob("*.md"))


def _split(text: str) -> tuple[dict[str, str], str]:
    """O cabeçalho (nome e descrição) e o corpo de um SKILL.md."""
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.S)
    if not match:
        return {}, text
    head: dict[str, str] = {}
    key = ""
    for line in match.group(1).splitlines():
        found = re.match(r"^([\w-]+):\s*(.*)$", line)
        if found:
            key = found.group(1)
            head[key] = found.group(2).strip().strip(">|").strip().strip('"')
        elif key and line.strip():
            head[key] = f"{head[key]} {line.strip()}".strip()
    return head, match.group(2).strip()


def guides(folder: Path | None = None) -> list[Guide]:
    found = []
    for path in sorted((folder or FOLDER).glob("*/SKILL.md")):
        try:
            head, _body = _split(path.read_text(encoding="utf-8"))
        except OSError:
            continue
        found.append(Guide(head.get("name") or path.parent.name, head.get("description", ""), path))
    return found


def read(topic: str = "", folder: Path | None = None) -> str:
    """O guia pedido, ou a lista deles. ``topic`` pode ser "guia" ou "guia/página"."""
    listed = guides(folder)
    if not listed:
        return "Este Piu foi instalado sem a pasta de guias."
    wanted = fold(topic).replace(" ", "-").strip("/")
    name, _slash, page = wanted.partition("/")
    for guide in listed:
        if name and (guide.name == name or name in guide.name):
            if page:
                for path in guide.references:
                    if page.removesuffix(".md") == path.stem:
                        return path.read_text(encoding="utf-8")
                pages = ", ".join(p.stem for p in guide.references) or "nenhuma"
                return f"O guia {guide.name} não tem a página {page!r}. Páginas: {pages}."
            more = "".join(f"\n- {guide.name}/{p.stem}" for p in guide.references)
            return guide.body + (f"\n\nPáginas deste guia, por `guide(topic=…)`:{more}" if more else "")
    lines = [f"- {g.name}: {g.description}" for g in listed]
    head = f"Não há guia {topic!r}. " if wanted else ""
    return head + "Guias disponíveis:\n" + "\n".join(lines)
