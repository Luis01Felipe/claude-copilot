"""Memória do mascote: fatos curtos sobre o usuário e o computador dele, que valem para as próximas conversas.

Exemplos: "o navegador do dia a dia é o Vivaldi", "o servidor Atena só responde com a VPN ligada",
"no WinSCP, o site salvo se chama producao". A IA grava com `memory_save` quando descobre algo estável
ou quando o usuário a corrige; o mascote põe a lista no contexto de cada mensagem.

O arquivo é texto simples (``memoria.md`` na pasta de logs): o usuário pode ler e editar à mão.
Lógica pura, sem Qt.
"""

from __future__ import annotations

import os
import re
import threading
from datetime import datetime

FILE = "memoria.md"
MAX_FACT = 240  # um fato é uma frase
MAX_FACTS = 60
CONTEXT_CHARS = 2400  # o que entra no contexto de cada mensagem
HEADER = ("# Memória do mascote\n\nUma linha por fato. A IA lê esta lista a cada mensagem. "
          "Pode editar à mão.\n\n")
_lock = threading.Lock()
# O que não pode ficar guardado em texto simples: senhas, tokens, chaves, números de cartão.
_SECRET = re.compile(r"(?i)\b(senha|password|passwd|token|api[\s_-]?key|secret|segredo)\b\s*[:=]|"
                     r"\b(?:\d[ -]?){13,19}\b|\b(sk|ghp|gho|xox[bp])[-_][A-Za-z0-9_-]{10,}")


def path(log_dir: str) -> str:
    return os.path.join(log_dir, FILE)


def facts(log_dir: str) -> list[str]:
    try:
        with open(path(log_dir), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    return [line[2:].strip() for line in lines if line.startswith("- ") and line[2:].strip()]


def _write(log_dir: str, items: list[str]) -> None:
    os.makedirs(log_dir, exist_ok=True)
    temp = path(log_dir) + ".tmp"
    with open(temp, "w", encoding="utf-8") as fh:
        fh.write(HEADER + "".join(f"- {item}\n" for item in items))
    os.replace(temp, path(log_dir))


def _clean(text: str) -> str:
    return " ".join(str(text or "").split()).strip(" -•")


def _key(text: str) -> str:
    return re.sub(r"\s*\(\d{2}/\d{2}/\d{4}\)$", "", text).lower()


def save(log_dir: str, fact: str, today: datetime | None = None) -> str:
    """Guarda um fato. Devolve a mensagem para a IA. Recusa segredo e texto longo demais."""
    fact = _clean(fact)
    if not fact:
        raise ValueError("Escreva o fato em uma frase.")
    if len(fact) > MAX_FACT:
        raise ValueError(f"Fato longo demais ({len(fact)} caracteres). Resuma em uma frase de até {MAX_FACT}.")
    if _SECRET.search(fact):
        raise ValueError("Isto parece uma senha, um token ou um número de cartão. Não guardo segredos na memória.")
    stamp = (today or datetime.now()).strftime("%d/%m/%Y")
    with _lock:
        items = facts(log_dir)
        if any(_key(item) == fact.lower() for item in items):
            return "Já estava guardado."
        items.append(f"{fact} ({stamp})")
        dropped = items[:-MAX_FACTS]
        _write(log_dir, items[-MAX_FACTS:])
    return "Guardado." + (f" Saiu o fato mais antigo: “{dropped[0]}”." if dropped else "")


def forget(log_dir: str, query: str) -> list[str]:
    """Apaga os fatos que contêm ``query`` (sem diferença de maiúsculas). Devolve os apagados."""
    query = _clean(query).lower()
    if not query:
        return []
    with _lock:
        items = facts(log_dir)
        gone = [item for item in items if query in item.lower()]
        if gone:
            _write(log_dir, [item for item in items if item not in gone])
    return gone


def context(log_dir: str, limit: int = CONTEXT_CHARS) -> str:
    """Os fatos para o bloco de contexto, dos mais novos para os mais antigos, até ``limit`` caracteres."""
    chosen, size = [], 0
    for item in reversed(facts(log_dir)):
        if size + len(item) + 3 > limit:
            break
        chosen.append(item)
        size += len(item) + 3
    return "\n".join(f"- {item}" for item in reversed(chosen))
