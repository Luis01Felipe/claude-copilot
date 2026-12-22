"""Erros em português: o que aconteceu, o que fazer e o texto original guardado para quem quiser ver.

Os provedores devolvem o erro como chegou: às vezes em inglês, às vezes com o JSON da API dentro
("API Error: 529 {"type":"error",...}"). ``explain`` transforma isso num aviso que o mascote mostra
num cartão, com o rosto dele, um título, uma frase e os botões que resolvem.
"""

from __future__ import annotations

import datetime as _dt
import json
import re
from dataclasses import dataclass, field

# Ações que o cartão oferece. A interface sabe o que cada uma faz.
RETRY, LOGIN, CONTINUE, COMPACT, NEW, MODEL, MIC, UPDATE = (
    "retry", "login", "continue", "compact", "new", "model", "mic", "update")
LABELS = {RETRY: "Tentar de novo", LOGIN: "Entrar de novo", CONTINUE: "Continuar", COMPACT: "Compactar",
          NEW: "Nova conversa", MODEL: "Trocar de modelo", MIC: "Abrir os ajustes do microfone",
          UPDATE: "Tentar de novo"}


@dataclass
class Problem:
    kind: str
    title: str
    body: str
    actions: list[str] = field(default_factory=list)
    mood: str = "oops"  # o rosto do mascote no cartão: oops, paused (dormindo), asking (surpreso)
    detail: str = ""  # o texto original, em "Ver detalhes"

    def message(self) -> dict:
        """Como o aviso fica guardado na conversa."""
        return {"role": "problem", "kind": self.kind, "title": self.title, "text": self.body,
                "actions": list(self.actions), "mood": self.mood, "detail": self.detail}


_MESSAGE = re.compile(r'"message"\s*:\s*"((?:[^"\\]|\\.)*)')
_TYPE = re.compile(r'"type"\s*:\s*"(\w+_error|error)"')
_STATUS = re.compile(r"\b(?:API Error|Error|status(?: code)?|HTTP)\W{0,3}(\d{3})\b", re.IGNORECASE)
_RESET = re.compile(r"\|(\d{10})\b|resets?\s+(?:at\s+)?([0-9]{1,2}(?::[0-9]{2})?\s*(?:[ap]m)?)", re.IGNORECASE)


def _api_message(text: str) -> tuple[str, str]:
    """O ``message`` e o ``type`` de dentro do JSON, mesmo cortado no meio."""
    found = None
    for found in _MESSAGE.finditer(text):
        pass  # o último é o mais de dentro: {"error": {"message": ...}}
    message = ""
    if found is not None:
        try:
            message = json.loads(f'"{found[1]}"')
        except ValueError:
            message = found[1]
    kinds = [kind for kind in _TYPE.findall(text) if kind != "error"]
    return message.strip(), (kinds[-1] if kinds else "")


def _readable(text: str) -> bool:
    """Frase que dá para mostrar como está: curta, sem JSON, sem rastro de pilha."""
    return (bool(text) and len(text) <= 240 and not re.search(r"[{}\[\]<>]|Traceback|\bat \w+\.\w+\(|\\n", text)
            and len(text.split()) >= 2)


def _sentence(text: str) -> str:
    text = " ".join(text.split()).strip()
    if text and text[-1] not in ".!?…":
        text += "."
    return text[:1].upper() + text[1:]


def _reset_time(text: str) -> str:
    found = _RESET.search(text)
    if not found:
        return ""
    if found[1]:
        return _dt.datetime.fromtimestamp(int(found[1])).strftime("%H:%M")
    when = found[2].strip().lower().replace(" ", "")
    match = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?(am|pm)?", when)
    if not match:
        return ""
    hour, minute = int(match[1]), int(match[2] or 0)
    if match[3] == "pm" and hour < 12:
        hour += 12
    elif match[3] == "am" and hour == 12:
        hour = 0
    return f"{hour:02d}:{minute:02d}" if hour < 24 and minute < 60 else ""


def explain(raw: str, who: str = "a IA") -> Problem:
    """Traduz um erro da IA. ``who`` é quem responde ("o Claude", "o Codex"), para as frases."""
    detail = str(raw or "").strip()
    message, kind = _api_message(detail)
    low = f"{detail} {message}".lower()
    status = next((int(code) for code in _STATUS.findall(detail)), 0)

    def has(*words: str) -> bool:
        return any(word in low for word in words)

    if has("claude code não foi encontrado", "clinotfounderror"):
        return Problem("missing", "O Claude Code não está instalado",
                       "O chat do Claude precisa do Claude Code neste computador. Instale-o ou troque de IA.",
                       [MODEL], "asking", detail)
    if has("credit balance", "billing", "insufficient_quota", "payment required") or status == 402:
        return Problem("billing", "A conta está sem crédito",
                       "Confira o plano ou o pagamento na conta da IA. Enquanto isso, dá para trocar de IA.",
                       [MODEL], "paused", detail)
    if has("usage limit", "hit your limit", "limit reached", "session limit", "weekly limit", "out of extra usage"):
        when = _reset_time(detail)
        return Problem("limit", "O limite do seu plano acabou",
                       (f"Ele renova às {when}. " if when else "Ele renova sozinho em algumas horas. ")
                       + "Enquanto isso, dá para trocar para outra IA ou um modelo local.",
                       [MODEL], "paused", detail)
    if kind == "overloaded_error" or status == 529 or has("overloaded"):
        return Problem("overloaded", "Os servidores da IA estão cheios",
                       "A sua mensagem não foi respondida. Espere um minuto e tente de novo.",
                       [RETRY], "paused", detail)
    if kind == "rate_limit_error" or status == 429 or has("rate limit", "too many requests"):
        return Problem("rate", "Muitos pedidos em pouco tempo",
                       "Espere um minuto e tente de novo.", [RETRY], "paused", detail)
    if has("prompt is too long", "context window", "context length", "maximum context", "input length and",
           "too many tokens", "context_length_exceeded"):
        return Problem("context", "A conversa ficou longa demais",
                       "Compacte a conversa para eu resumir o que já foi dito, ou comece outra.",
                       [COMPACT, NEW], "oops", detail)
    if has("buffer size", "exceeded maximum buffer"):
        return Problem("buffer", "Uma ferramenta devolveu coisa demais de uma vez",
                       "A conversa continua. Peça de novo, em partes menores.", [RETRY], "oops", detail)
    if kind == "request_too_large" or status == 413 or has("request too large", "image exceeds", "too large",
                                                           "image is too", "file is too large"):
        return Problem("large", "O anexo é grande demais",
                       "Envie um arquivo ou uma imagem menor, ou só o trecho que interessa.", [], "oops", detail)
    if has("output token maximum", "max_output_tokens", "max_tokens"):
        return Problem("long", "A resposta ficou longa demais",
                       "Peça uma resposta mais curta ou em partes.", [CONTINUE], "oops", detail)
    if has("usage policy", "content policy", "content_filter", "safety reasons", "violat"):
        return Problem("refused", "A IA recusou este pedido",
                       "Reescreva o pedido com mais contexto sobre o que você quer fazer.", [], "asking", detail)
    if has("issue with the selected model", "may not have access to it"):
        return Problem("model", "A sua conta não tem este modelo",
                       "Voltei para o modelo padrão. Envie de novo, ou escolha outro modelo.", [RETRY, MODEL],
                       "asking", detail)
    if kind == "not_found_error" or status == 404 or has("model not found", "model_not_found", "does not exist",
                                                         "não aceita ferramentas", "does not support tools"):
        return Problem("model", "Este modelo não está disponível",
                       "Escolha outro modelo e envie de novo.", [MODEL], "asking", detail)
    if kind == "permission_error" or status == 403:
        return Problem("forbidden", "A sua conta não tem acesso a isto",
                       "Confira o plano da conta ou escolha outro modelo.", [MODEL], "asking", detail)
    if has("econnrefused", "enotfound", "getaddrinfo", "econnreset", "etimedout", "connection error",
           "network", "fetch failed", "timed out", "timeout", "unable to connect", "ssl", "certificate",
           "socket hang up", "não respondeu em", "rede caiu", "sem internet"):
        body = _sentence(detail) if has("não respondeu em") and _readable(detail) else \
            "Confira a internet e tente de novo."
        return Problem("network", "Sem conexão com a IA", body, [RETRY], "asking", detail)
    if kind in ("api_error", "internal_server_error") or 500 <= status < 600 or has("internal server error"):
        return Problem("server", "A IA teve uma falha do lado dela",
                       "Não foi nada no seu computador. Tente de novo em instantes.", [RETRY], "oops", detail)
    if has("exit code", "command failed", "processerror", "process exited", "terminated", "broken pipe"):
        return Problem("crash", f"{_capital(who)} fechou no meio da resposta",
                       "A conversa está guardada. Tente de novo.", [RETRY], "oops", detail)
    if message and _readable(message):
        return Problem("other", "A IA não conseguiu responder", f"Motivo: “{_sentence(message)[:-1]}”.",
                       [RETRY], "oops", detail)
    if _readable(detail) and not detail.lower().startswith("api error"):
        return Problem("other", "Não consegui responder", _sentence(detail), [RETRY], "oops", detail)
    return Problem("other", "Não consegui responder",
                   "O erro veio sem uma explicação clara. Tente de novo, ou veja os detalhes.",
                   [RETRY], "oops", detail)


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def from_note(text: str, who: str = "a IA") -> Problem | None:
    """Conversas guardadas antes dos cartões têm o erro numa nota: "O chat falhou: ...". Vira cartão."""
    prefix = "O chat falhou: "
    if not str(text).startswith(prefix):
        return None
    return explain(str(text)[len(prefix):], who)
