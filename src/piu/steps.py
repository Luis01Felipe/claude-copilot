"""Os passos de uma sequência (`run_steps`): o formato, a validação e o resumo em português.

Aqui não há nada do Windows, para o mascote poder descrever uma sequência na hora de pedir a aprovação sem
carregar o controle do computador.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_STEPS = 40

StepName = Literal["focus", "open", "click", "type", "keys", "scroll", "drag", "move", "wait", "wait_for", "read",
                   "find", "screenshot", "login", "code"]

# Só olham ou trocam a janela da frente: uma sequência feita só deles não pede aprovação.
HARMLESS = {"focus", "scroll", "move", "wait", "wait_for", "read", "find", "screenshot"}

# Depois destes, o texto do relatório já conta o resultado: a imagem do fim só gastaria tokens.
TELLS = {"read", "wait_for", "find"}

# Onde uma sequência acontece. Qualquer outro nome é o de uma tela invisível.
FRONT, BACK = "frente", "fundo"
ACCOUNTS = "contas"  # a tela invisível com o navegador do Piu, em que o usuário já entrou nas contas dele
_SAME_PLACE = {"conta": ACCOUNTS, "contas do piu": ACCOUNTS, "minhas contas": ACCOUNTS, "accounts": ACCOUNTS,
               "front": FRONT, "foreground": FRONT, "tela": FRONT, "background": BACK, "segundo plano": BACK,
               "em segundo plano": BACK, "back": BACK}


def place(where: Any) -> str:
    """O lugar pedido: "", "frente", "fundo", "contas" ou o nome de uma tela invisível."""
    text = " ".join(str(where or "").split())
    low = text.lower()
    return low if low in ("", FRONT, BACK, ACCOUNTS) else _SAME_PLACE.get(low, text)


# Outros nomes para a mesma ação, comuns em ferramentas parecidas.
_SAME = {
    "left_click": "click", "double_click": "click", "right_click": "click", "triple_click": "click", "tap": "click",
    "type_text": "type", "write": "type", "input": "type", "fill": "type", "key": "keys", "press": "keys",
    "press_keys": "keys", "hotkey": "keys", "keypress": "keys", "launch": "open", "app_launch": "open",
    "navigate": "open", "window_focus": "focus", "activate": "focus", "sleep": "wait", "mouse_scroll": "scroll",
    "mouse_click": "click", "mouse_move": "move", "hover": "move", "mouse_drag": "drag", "waitfor": "wait_for",
    "screen_read": "read", "screen_find": "find", "capture": "screenshot", "sign_in": "login", "signin": "login",
    "entrar": "login", "enter_code": "code", "otp": "code",
}
_SAME_FIELD = {
    "press_enter": "enter", "submit": "enter", "ref": "on", "element": "on", "label": "on", "field": "into",
    "url": "target", "app": "target", "path": "target", "key": "keys", "title": "window", "hwnd": "window",
    "duration": "seconds", "timeout_seconds": "timeout", "scroll_direction": "direction", "scroll_amount": "amount",
}


class Step(BaseModel):
    """Um passo. Só os campos da ação escolhida contam."""

    model_config = ConfigDict(extra="forbid")

    do: Annotated[StepName, Field(description=(
        "focus (window) | open (target) | click (on, ou x e y) | type (text, into, clear, enter) | keys (keys) | "
        "scroll (direction, amount) | drag (x, y, to_x, to_y) | move | wait (seconds) | "
        "wait_for (text ou window; gone) | read (what, max_chars, end) | find (text) | screenshot | "
        "login: entra no site aberto com a conta salva no navegador do Piu (só em where=\"contas\") | "
        "code (into): preenche o código que o site mandou por e-mail ou aviso"))]
    on: Annotated[str, Field(description="click, move, scroll: o nome do botão, link, aba ou campo, ou uma "
                                         "referência (e12). Espera ele aparecer.")] = ""
    x: Annotated[Optional[float], Field(description="Ponto na captura feita ANTES desta chamada.")] = None
    y: Optional[float] = None
    to_x: Annotated[Optional[float], Field(description="drag: destino.")] = None
    to_y: Optional[float] = None
    window: Annotated[str, Field(description="Título, programa, aba do navegador ou hwnd. Omitido = a janela do "
                                             "passo anterior.")] = ""
    text: Annotated[str, Field(description="type: o texto. wait_for: o texto a esperar na janela. find: o que "
                                           "procurar.")] = ""
    into: Annotated[str, Field(description="type, code: o campo, pelo nome ou referência. Omitido = onde você clicou.")] = ""
    clear: Annotated[bool, Field(description="type: apaga antes o que houver no campo.")] = False
    enter: Annotated[bool, Field(description="type: Enter no fim. Só é enviado se o texto entrou no campo.")] = False
    paste: Annotated[bool, Field(description="type: cola em vez de digitar.")] = False
    here: Annotated[bool, Field(description="type, keys: usa o cursor onde o usuário o deixou.")] = False
    keys: Annotated[str, Field(description='keys: "ctrl+s", "tab tab enter".')] = ""
    repeat: Annotated[int, Field(ge=1, le=100)] = 1
    button: Literal["left", "right", "middle"] = "left"
    clicks: Annotated[int, Field(ge=1, le=3)] = 1
    modifiers: Annotated[str, Field(description='click: teclas seguradas, ex.: "ctrl".')] = ""
    direction: Literal["up", "down", "left", "right"] = "down"
    amount: Annotated[int, Field(ge=1, le=50, description="scroll: passos da roda.")] = 5
    target: Annotated[str, Field(description="open: programa, arquivo, pasta ou URL.")] = ""
    arguments: str = ""
    new: Annotated[bool, Field(description="open: abre outra janela mesmo que o programa já esteja aberto.")] = False
    seconds: Annotated[float, Field(ge=0, le=60)] = 1.0
    gone: Annotated[bool, Field(description="wait_for: espera o texto ou a janela sumir.")] = False
    timeout: Annotated[float, Field(ge=0.1, le=120, description="Quanto esperar o elemento, em segundos.")] = 6.0
    what: Annotated[Literal["text", "controls"], Field(description="read: o texto, ou o que dá para clicar.")] = "text"
    max_chars: Annotated[int, Field(ge=200, le=40000, description="read: quanto ler.")] = 6000
    end: Annotated[bool, Field(description="read: o fim do texto em vez do começo.")] = False
    monitor: Optional[int] = None
    optional: Annotated[bool, Field(description="Se este passo falhar, segue para o próximo (um aviso que pode "
                                                "não aparecer).")] = False

    @model_validator(mode="before")
    @classmethod
    def _forgive(cls, data: Any) -> Any:
        """Aceita os nomes que outras ferramentas de controle usam, em vez de gastar uma ida e volta com o erro."""
        if not isinstance(data, dict):
            return data
        data = dict(data)
        if "do" not in data:
            for name in ("action", "type", "name", "step"):
                if isinstance(data.get(name), str):
                    data["do"] = data.pop(name)
                    break
        name = str(data.get("do") or "").strip().lower()
        if name in ("double_click", "triple_click", "right_click"):
            data.setdefault("clicks", {"double_click": 2, "triple_click": 3}.get(name, 1))
            data.setdefault("button", "right" if name == "right_click" else "left")
        data["do"] = _SAME.get(name, name)
        for old, new in _SAME_FIELD.items():
            if old in data and old not in cls.model_fields:
                value = data.pop(old)
                data.setdefault(new, value)
        point = data.pop("coordinate", None)
        if isinstance(point, (list, tuple)) and len(point) == 2:
            data.setdefault("x", point[0])
            data.setdefault("y", point[1])
        for key in ("window", "on", "into"):
            if isinstance(data.get(key), (int, float)):
                data[key] = str(int(data[key]))
        if data["do"] == "keys" and not data.get("keys") and data.get("text"):
            data["keys"] = data.pop("text")
        if data["do"] == "type" and data.get("on") and not data.get("into"):
            data["into"] = data.pop("on")
        return data

    @model_validator(mode="after")
    def _complete(self) -> "Step":
        point = self.x is not None and self.y is not None
        if (self.x is None) != (self.y is None):
            raise ValueError("informe x e y juntos")
        missing = {
            "focus": not self.window, "open": not self.target, "click": not (self.on or point),
            "type": not (self.text or self.enter), "keys": not self.keys.strip(),
            "drag": not point or self.to_x is None or self.to_y is None, "move": not (self.on or point),
            "wait_for": not (self.text or self.window), "find": not (self.text or self.on),
        }
        needs = {"focus": "window", "open": "target", "click": "on, ou x e y", "type": "text", "keys": "keys",
                 "drag": "x, y, to_x e to_y", "move": "on, ou x e y", "wait_for": "text ou window", "find": "text"}
        if missing.get(self.do):
            raise ValueError(f"o passo “{self.do}” precisa de {needs[self.do]}")
        return self


def clip(value, size: int = 60) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= size else text[: size - 1] + "…"


def summary(step: Step, size: int = 60) -> str:
    """O passo numa frase curta: «clicar em “Enviar”»."""
    place = f" em “{clip(step.window, 40)}”" if step.window and step.do != "focus" else ""
    spot = f"“{clip(step.on, 50)}”" if step.on else f"({step.x:.0f}, {step.y:.0f})" if step.x is not None else ""
    if step.do == "focus":
        return f"ir para “{clip(step.window, 50)}”"
    if step.do == "open":
        return f"abrir {clip(step.target, 60)}" + (f" {clip(step.arguments, 40)}" if step.arguments else "")
    if step.do == "click":
        verb = {1: "clicar", 2: "clicar duas vezes", 3: "clicar três vezes"}[step.clicks]
        return f"{verb}{' com o botão direito' if step.button == 'right' else ''} em {spot}{place}"
    if step.do == "type":
        text = f"digitar “{clip(step.text, size)}”" if step.text else "teclar Enter"
        return (text + (f" em “{clip(step.into, 40)}”" if step.into else "") + place
                + (" e teclar Enter" if step.enter and step.text else ""))
    if step.do == "keys":
        return f"teclar {step.keys}" + (f" ({step.repeat} vezes)" if step.repeat > 1 else "")
    if step.do == "scroll":
        way = {"up": "para cima", "down": "para baixo", "left": "para a esquerda", "right": "para a direita"}
        return f"rolar {way[step.direction]}"
    if step.do == "drag":
        return f"arrastar de {spot} até ({step.to_x:.0f}, {step.to_y:.0f})"
    if step.do == "move":
        return f"levar o mouse até {spot}"
    if step.do == "wait":
        return f"esperar {step.seconds:g} s"
    if step.do == "wait_for":
        what = f"“{clip(step.text, 40)}”" if step.text else f"a janela “{clip(step.window, 40)}”"
        return f"esperar {what} {'sumir' if step.gone else 'aparecer'}"
    if step.do == "find":
        return f"procurar “{clip(step.text or step.on, 40)}”"
    if step.do == "code":
        return "preencher o código que o site mandou" + (f" em “{clip(step.into, 40)}”" if step.into else "")
    return {"read": "ler a janela", "screenshot": "ver a tela",
            "login": "entrar no site com a conta salva no navegador do Piu"}[step.do]


def parse(raw: Any) -> list[Step]:
    """Os passos a partir do que chegou na chamada. O que não se entende fica de fora (serve para descrever)."""
    found = []
    for item in raw if isinstance(raw, list) else []:
        try:
            found.append(item if isinstance(item, Step) else Step.model_validate(item))
        except ValueError:
            continue
    return found


def describe_all(raw: Any, size: int = 1100, where: Any = "") -> str:
    """A sequência inteira, para o usuário aprovar sabendo o que vai acontecer."""
    steps = parse(raw)
    total = len(raw) if isinstance(raw, list) else 0
    if not steps:
        return f"Executar {total} passos" if total else "Executar uma sequência de passos"
    parts = [f"{i}. {summary(step, 160)}" for i, step in enumerate(steps, 1)]
    text = "\n".join(parts)
    if len(text) > size:
        shown = []
        for part in parts:
            if sum(map(len, shown)) + len(part) > size - 40:
                break
            shown.append(part)
        text = "\n".join(shown) + f"\ne mais {len(parts) - len(shown)} passo(s)"
    if len(steps) < total:  # um passo que não se lê ainda é um passo: o usuário precisa saber
        text += f"\n{total - len(steps)} passo(s) que não consegui ler"
    spot = place(where)
    how = {"": "", FRONT: ", com o seu mouse e teclado", BACK: ", em segundo plano",
           ACCOUNTS: ", no navegador do Piu, com as suas contas"}.get(
        spot, f", na tela invisível “{clip(spot, 40)}”")
    return f"Fazer em sequência{how}:\n{text}"


def harmless(raw: Any, where: Any = "") -> bool:
    """Nenhum passo clica, digita nem abre nada. Numa tela invisível, abrir um site só para ler também é livre: o
    navegador de lá não tem as contas do usuário, e a leitura de páginas públicas já não pede aprovação."""
    steps = parse(raw)
    apart = place(where) not in ("", FRONT, BACK, ACCOUNTS)
    return bool(steps) and len(steps) == len(raw) and all(
        step.do in HARMLESS or (apart and step.do == "open" and not step.arguments
                                and re.match(r"https?://", step.target.strip(), re.I)) for step in steps)
