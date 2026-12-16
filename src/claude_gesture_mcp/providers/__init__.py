"""Provedores de IA do chat do mascote.

Cada provedor liga o chat a um sistema: Claude (Claude Code), Codex (Codex CLI), Ollama e
LM Studio. O ``ChatSession`` escolhe um deles e a interface mostra os modelos que ele oferece.
"""

from __future__ import annotations

from ..config import Settings
from .base import Backend, Catalog, Host, ModelInfo, ProviderStatus, SkillInfo

ORDER = ("claude", "codex", "ollama", "lmstudio")
LABELS = {"claude": "Claude", "codex": "Codex", "ollama": "Ollama", "lmstudio": "LM Studio"}

__all__ = ["ORDER", "LABELS", "Backend", "Catalog", "Host", "ModelInfo", "ProviderStatus", "SkillInfo",
           "backend_class", "create", "statuses"]


def backend_class(provider: str) -> type[Backend]:
    """A classe do provedor. Importa só o que foi pedido: cada um tem dependências próprias."""
    if provider == "codex":
        from .codex import CodexBackend

        return CodexBackend
    if provider == "ollama":
        from .local import OllamaBackend

        return OllamaBackend
    if provider == "lmstudio":
        from .local import LMStudioBackend

        return LMStudioBackend
    from .claude import ClaudeBackend

    return ClaudeBackend


def create(provider: str, settings: Settings, host: Host) -> Backend:
    return backend_class(provider if provider in ORDER else "claude")(settings, host)


def statuses(settings: Settings) -> list[ProviderStatus]:
    """Quais provedores esta máquina tem agora. Consulta os servidores locais: chame fora da interface."""
    found = []
    for provider in ORDER:
        try:
            found.append(backend_class(provider).status(settings))
        except Exception as exc:
            found.append(ProviderStatus(provider, LABELS[provider], False, str(exc)[:120]))
    return found
