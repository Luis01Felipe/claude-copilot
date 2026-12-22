"""Skills para os modelos locais: pastas com um ``SKILL.md`` (nome, descrição e instruções).

É o mesmo formato do Claude Code e do Codex, então as skills que o usuário já tem servem aqui.
O Claude Code e o Codex leem as próprias skills; este módulo só atende o agente local.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from ..config import PROJECT_ROOT, Settings

MAX_BODY = 24000  # caracteres das instruções entregues ao modelo


@dataclass
class Skill:
    name: str
    description: str
    path: Path  # o SKILL.md

    def body(self) -> str:
        text = self.path.read_text(encoding="utf-8", errors="replace")
        text = re.sub(r"\A---\r?\n.*?\r?\n---\r?\n", "", text, count=1, flags=re.S).strip()
        if len(text) > MAX_BODY:
            text = text[:MAX_BODY] + "\n[…instruções cortadas]"
        return f"<skill name=\"{self.name}\" pasta=\"{self.path.parent}\">\n{text}\n</skill>"


def roots(settings: Settings) -> list[Path]:
    """Pastas onde procurar skills, na ordem de prioridade."""
    home = Path(os.path.expanduser("~"))
    found = [PROJECT_ROOT / "plugin" / "skills", PROJECT_ROOT / "skills", home / ".claude" / "skills", home / ".codex" / "skills",
             home / ".agents" / "skills"]
    extra = [Path(os.path.expandvars(os.path.expanduser(part.strip())))
             for part in settings.skill_dirs.split(";") if part.strip()]
    return extra + found


def _front_matter(text: str) -> dict[str, str]:
    match = re.match(r"\A---\r?\n(.*?)\r?\n---", text, flags=re.S)
    if not match:
        return {}
    data: dict[str, str] = {}
    key = None
    for line in match.group(1).splitlines():
        entry = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if entry:
            key = entry.group(1).lower()
            value = entry.group(2).strip()
            data[key] = "" if value in (">", "|", ">-", "|-") else value.strip("\"'")
        elif key and line.startswith((" ", "\t")):  # continuação de um valor em várias linhas
            data[key] = (data[key] + " " + line.strip()).strip()
    return data


def discover(settings: Settings, limit: int = 60) -> list[Skill]:
    """As skills encontradas. Com nomes repetidos, vale a primeira pasta."""
    skills: dict[str, Skill] = {}
    for root in roots(settings):
        try:
            folders = sorted(p for p in root.iterdir() if p.is_dir())
        except OSError:
            continue
        for folder in folders:
            path = folder / "SKILL.md"
            try:
                head = path.read_text(encoding="utf-8", errors="replace")[:4000]
            except OSError:
                continue
            meta = _front_matter(head)
            name = re.sub(r"[^\w.:-]", "-", meta.get("name") or folder.name).strip("-").lower()
            if name and name not in skills:
                description = " ".join((meta.get("description") or "").split())
                skills[name] = Skill(name, description[:300], path)
            if len(skills) >= limit:
                return list(skills.values())
    return list(skills.values())
