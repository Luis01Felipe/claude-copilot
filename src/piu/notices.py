"""Os avisos do Windows (os que aparecem no canto da tela e ficam na central), lidos como texto.

Servem a duas coisas: acordar uma tarefa quando um programa recebe uma mensagem (``tasks``) e achar o código que um
site mandou (``signin``). Só o Piu os lê, neste computador. O usuário permite ou proíbe isso em Configurações do
Windows, Privacidade e segurança, Notificações.
"""

from __future__ import annotations

import asyncio
import sys
import threading
from dataclasses import dataclass
from datetime import datetime

BLOCKED = ("O Windows não deixou ler os avisos. Libere em Configurações, Privacidade e segurança, Notificações, "
           "“Permitir que os aplicativos acessem suas notificações”.")


@dataclass(frozen=True)
class Notice:
    id: int
    app: str
    title: str
    body: str
    when: datetime  # hora local


class NoticesError(RuntimeError):
    """Os avisos do Windows não puderam ser lidos."""


async def _read() -> list[Notice]:
    from winrt.windows.ui.notifications import KnownNotificationBindings, NotificationKinds
    from winrt.windows.ui.notifications.management import UserNotificationListener

    listener = UserNotificationListener.current
    if int(await listener.request_access_async()) != 1:
        raise NoticesError(BLOCKED)
    found = []
    for item in await listener.get_notifications_async(NotificationKinds.TOAST):
        try:
            binding = item.notification.visual.get_binding(KnownNotificationBindings.toast_generic)
            texts = [" ".join(t.text.split()) for t in binding.get_text_elements()] if binding else []
            when = item.creation_time
            when = when.astimezone().replace(tzinfo=None) if when.tzinfo else when
            found.append(Notice(item.id, item.app_info.display_info.display_name, texts[0] if texts else "",
                                " ".join(texts[1:]), when))
        except OSError:  # o programa que o mandou já foi desinstalado, ou o aviso acabou de sumir
            continue
    return sorted(found, key=lambda notice: notice.when, reverse=True)


def recent(timeout: float = 6.0) -> list[Notice]:
    """Os avisos que ainda estão na central, do mais novo para o mais velho."""
    if sys.platform != "win32":
        return []
    box: dict = {}

    def job() -> None:
        try:
            box["found"] = asyncio.run(_read())
        except NoticesError as exc:
            box["error"] = exc
        except (ImportError, OSError) as exc:
            box["error"] = NoticesError(f"Não consegui ler os avisos do Windows: {exc}")

    thread = threading.Thread(target=job, name="avisos", daemon=True)  # à parte: quem chama pode ter o seu asyncio
    thread.start()
    thread.join(timeout)
    if "error" in box:
        raise box["error"]
    if "found" not in box:
        raise NoticesError("O Windows demorou demais para mostrar os avisos.")
    return box["found"]
