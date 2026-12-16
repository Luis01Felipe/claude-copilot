"""Histórico das conversas do mascote, em ``logs/chats``. Um arquivo JSON por conversa.

Guarda o que foi mostrado na tela e o id da sessão do Claude Code, para a conversa poder
ser reaberta com a memória do Claude. Fica só neste computador.
"""

from __future__ import annotations

import json
import os
import time
import uuid


class ChatStore:
    def __init__(self, log_dir: str) -> None:
        self.folder = os.path.join(log_dir, "chats")

    @staticmethod
    def new() -> dict:
        now = time.time()
        return {"id": f"{int(now)}-{uuid.uuid4().hex[:6]}", "title": "", "created": now, "updated": now,
                "session_id": None, "messages": []}

    def _path(self, chat_id: str) -> str:
        return os.path.join(self.folder, f"{os.path.basename(chat_id)}.json")

    def save(self, chat: dict) -> bool:
        """Grava a conversa. Conversas sem nenhuma mensagem do usuário não são guardadas."""
        first = next((m for m in chat["messages"] if m.get("role") == "user"), None)
        if first is None:
            return False
        if not chat.get("title"):
            base = first.get("text") or ", ".join(first.get("attachments") or []) or "Conversa"
            base = " ".join(base.split())
            chat["title"] = base if len(base) <= 60 else base[:59] + "…"
        chat["updated"] = time.time()
        os.makedirs(self.folder, exist_ok=True)
        tmp = self._path(chat["id"]) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(chat, fh, ensure_ascii=False)
        os.replace(tmp, self._path(chat["id"]))
        return True

    def load(self, chat_id: str) -> dict | None:
        try:
            with open(self._path(chat_id), encoding="utf-8") as fh:
                chat = json.load(fh)
            return chat if isinstance(chat.get("messages"), list) else None
        except (OSError, ValueError, AttributeError):
            return None

    def list(self, limit: int = 200) -> list[dict]:
        """Resumo das conversas, da mais recente para a mais antiga."""
        try:
            names = [n for n in os.listdir(self.folder) if n.endswith(".json")]
        except OSError:
            return []
        out = []
        for name in names:
            chat = self.load(name[:-5])
            if chat:
                count = sum(1 for m in chat.get("messages", []) if m.get("role") in ("user", "claude"))
                out.append({"id": chat["id"], "title": chat.get("title") or "Conversa",
                            "updated": chat.get("updated", 0), "count": count})
        out.sort(key=lambda item: item["updated"], reverse=True)
        return out[:limit]

    def delete(self, chat_id: str) -> None:
        base = os.path.basename(chat_id)
        try:
            for name in os.listdir(self.folder):
                if name == f"{base}.json" or name.startswith(f"{base}-img"):
                    os.remove(os.path.join(self.folder, name))
        except OSError:
            pass

    def image_path(self, chat_id: str, index: int) -> str:
        os.makedirs(self.folder, exist_ok=True)
        return os.path.join(self.folder, f"{os.path.basename(chat_id)}-img{index}.jpg")


def when(timestamp: float, now: float | None = None) -> str:
    """Data curta para a lista: "hoje 16:20", "ontem 09:05" ou DD/MM/AAAA."""
    now = time.time() if now is None else now
    day = time.localtime(timestamp)
    today = time.localtime(now)
    clock = time.strftime("%H:%M", day)
    if (day.tm_year, day.tm_yday) == (today.tm_year, today.tm_yday):
        return f"hoje {clock}"
    yesterday = time.localtime(now - 86400)
    if (day.tm_year, day.tm_yday) == (yesterday.tm_year, yesterday.tm_yday):
        return f"ontem {clock}"
    return time.strftime("%d/%m/%Y", day)


def day_group(timestamp: float, now: float | None = None) -> str:
    """Grupo da lista de conversas: "Hoje", "Ontem" ou "Anteriores"."""
    label = when(timestamp, now)
    return "Hoje" if label.startswith("hoje") else "Ontem" if label.startswith("ontem") else "Anteriores"
