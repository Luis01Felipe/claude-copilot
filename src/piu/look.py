"""A aparência do mascote: modelo, cor do corpo, olhos, acessório e os temas que combinam os três últimos.

Só dados e texto, sem Qt: o desenho fica em ``mascot.py``. Como o nome, a aparência é por instalação
e fica no ``config.json`` (``mascot_design``, ``mascot_color``, ``mascot_eyes``, ``mascot_accessory``).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace

# Modelo: o desenho do corpo. O Piu é o padrão; os outros são os desenhos das versões anteriores.
DESIGNS: dict[str, str] = {"piu": "Piu", "orelhudo": "Orelhudo", "orelhinha": "Orelhinha", "cacho": "Cacho",
                           "pinguim": "Pinguim", "asas": "Asas", "pelucia": "Pelúcia", "original": "Original"}
# Cor do corpo: (nome, corpo, sombra). A sombra pinta orelhas, pés e o contorno da mão.
COLORS: dict[str, tuple[str, str, str]] = {
    "coral": ("Coral", "#DE8262", "#B9603F"),
    "azul": ("Azul", "#4F8BD0", "#35689F"),
    "verde": ("Verde", "#4FA88A", "#357D65"),
    "lilas": ("Lilás", "#9479D6", "#6E55AE"),
    "mostarda": ("Mostarda", "#E0A93B", "#B37F1F"),
    "grafite": ("Grafite", "#6B7480", "#4D545D"),
}
EYES: dict[str, str] = {"redondos": "Redondos", "grandes": "Grandes", "ovais": "Ovais", "pontinhos": "Pontinhos"}
ACCESSORIES: dict[str, str] = {"": "Nenhum", "oculos": "Óculos", "bone": "Boné", "fone": "Fone",
                               "gravata": "Gravata"}
# Temas: (nome, cor, olhos, acessório).
THEMES: dict[str, tuple[str, str, str, str]] = {
    "classico": ("Clássico", "azul", "redondos", ""),
    "estudioso": ("Estudioso", "azul", "ovais", "oculos"),
    "esportivo": ("Esportivo", "verde", "grandes", "bone"),
    "dj": ("DJ", "lilas", "redondos", "fone"),
    "formal": ("Formal", "grafite", "pontinhos", "gravata"),
}
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
FACE = "#FFF6EC"  # o rosto creme, igual em todas as aparências
# Abaixo deste contraste entre o corpo e o rosto, o rosto ganha um contorno; o contorno tem pelo menos EDGE_MIN.
EDGE_BELOW = 2.2
EDGE_MIN = 3.0


def fold(text: str) -> str:
    """Minúsculas e sem acentos, para comparar o que foi escrito ou ditado."""
    text = unicodedata.normalize("NFD", str(text or "").lower())
    return "".join(ch for ch in text if unicodedata.category(ch) != "Mn")


def _pick(value: str, options: dict, default: str) -> str:
    key = fold(value).strip()
    if key in options:
        return key
    for option, entry in options.items():  # aceita também o nome mostrado ("Lilás", "Óculos")
        name = entry[0] if isinstance(entry, tuple) else entry
        if key and fold(name) == key:
            return option
    return default


@dataclass(frozen=True)
class Look:
    color: str = "azul"  # chave de COLORS ou uma cor "#RRGGBB" escrita no config.json
    eyes: str = "redondos"
    accessory: str = ""
    design: str = "piu"  # chave de DESIGNS

    @classmethod
    def of(cls, color: str = "", eyes: str = "", accessory: str = "", design: str = "") -> Look:
        """A aparência com valores conferidos: o que não for reconhecido volta ao padrão."""
        color = str(color or "").strip()
        color = color.upper() if _HEX.match(color) else _pick(color, COLORS, "azul")
        return cls(color, _pick(eyes, EYES, "redondos"), _pick(accessory, ACCESSORIES, ""),
                   _pick(design, DESIGNS, "piu"))

    @classmethod
    def from_settings(cls, settings) -> Look:
        return cls.of(settings.mascot_color, settings.mascot_eyes, settings.mascot_accessory,
                      settings.mascot_design)

    @classmethod
    def theme_look(cls, theme: str) -> Look:
        _name, color, eyes, accessory = THEMES[theme]
        return cls(color, eyes, accessory)

    def with_theme(self, theme: str) -> Look:
        """Esta aparência com a cor, os olhos e o acessório do tema; o modelo continua o mesmo."""
        _name, color, eyes, accessory = THEMES[theme]
        return replace(self, color=color, eyes=eyes, accessory=accessory)

    def config(self) -> dict:
        """As chaves do config.json. O padrão grava vazio, como o nome."""
        return {"mascot_color": "" if self.color == "azul" else self.color,
                "mascot_eyes": "" if self.eyes == "redondos" else self.eyes,
                "mascot_accessory": self.accessory,
                "mascot_design": "" if self.design == "piu" else self.design}

    def body_hex(self) -> tuple[str, str]:
        """(corpo, sombra). Uma cor livre ganha a sombra calculada."""
        if self.color in COLORS:
            return COLORS[self.color][1], COLORS[self.color][2]
        return self.color, shade(self.color, 0.78)

    def face_edge(self) -> str:
        """A cor do contorno do rosto, quando o corpo é claro demais para o creme se destacar sozinho.
        Vazio quando não precisa. O contorno parte da sombra e escurece até ler bem contra o creme."""
        body, edge = self.body_hex()
        if contrast(body, FACE) >= EDGE_BELOW:
            return ""
        while contrast(edge, FACE) < EDGE_MIN:
            edge = shade(edge, 0.88)
        return edge

    def theme(self) -> str:
        """O tema que tem exatamente esta aparência, ou vazio."""
        return next((key for key, (_n, c, e, a) in THEMES.items() if (c, e, a) == (self.color, self.eyes,
                                                                                   self.accessory)), "")

    def color_name(self) -> str:
        return COLORS[self.color][0] if self.color in COLORS else self.color

    def summary(self) -> str:
        """Curto, para a linha do menu: o modelo, se não for o Piu, e o tema, ou a cor."""
        theme = self.theme()
        text = THEMES[theme][0] if theme else self.color_name()
        return text if self.design == "piu" else f"{DESIGNS[self.design]}, {text}"

    def describe(self) -> str:
        """Uma frase para a IA: "corpo azul, olhos ovais, de óculos"."""
        color = fold(self.color_name()) if self.color in COLORS else f"na cor {self.color}"
        parts = [f"corpo {color}", f"olhos {fold(EYES[self.eyes])}"]
        if self.design != "piu":
            parts.insert(0, f"modelo {DESIGNS[self.design]}")
        if self.accessory:
            parts.append({"oculos": "de óculos", "bone": "de boné", "fone": "de fone de ouvido",
                          "gravata": "de gravata-borboleta"}[self.accessory])
        theme = self.theme()
        if theme and theme != "classico":
            parts.append(f"tema {THEMES[theme][0]}")
        return ", ".join(parts)


def shade(hexcolor: str, factor: float) -> str:
    """A cor escurecida (``factor`` < 1) ou clareada, em "#RRGGBB"."""
    r, g, b = (int(hexcolor[i:i + 2], 16) for i in (1, 3, 5))
    return "#" + "".join(f"{max(0, min(255, round(v * factor))):02X}" for v in (r, g, b))


def luminance(hexcolor: str) -> float:
    """Luminância relativa (WCAG), de 0 (preto) a 1 (branco)."""
    def channel(value: int) -> float:
        c = value / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(int(hexcolor[i:i + 2], 16)) for i in (1, 3, 5))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    """Contraste WCAG entre duas cores, de 1 a 21."""
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


# ------------------------------------------------------------------ voz ----
# Pedidos curtos ditos ao mascote: "fica azul", "põe óculos", "tira o boné", "olhos grandes",
# "tema DJ". Só valem quando a mensagem inteira é o pedido, para não pegar frases sobre outra coisa.
_LEAD = r"^(?:(?:ok|certo|beleza|olha|agora|entao|e|por favor|ei)[\s,]+)*"
_COLOR_WORDS = {"coral": "coral", "laranja": "coral", "salmao": "coral", "azul": "azul", "verde": "verde",
                "lilas": "lilas", "roxo": "lilas", "roxa": "lilas", "violeta": "lilas", "mostarda": "mostarda",
                "amarelo": "mostarda", "amarela": "mostarda", "grafite": "grafite", "cinza": "grafite"}
_ACC_WORDS = {"oculos": "oculos", "bone": "bone", "fone": "fone", "fones": "fone", "headphone": "fone",
              "gravata": "gravata", "gravatinha": "gravata", "gravata borboleta": "gravata",
              "gravata-borboleta": "gravata"}
_EYE_WORDS = {"redondos": "redondos", "redondinhos": "redondos", "normais": "redondos", "grandes": "grandes",
              "grandoes": "grandes", "ovais": "ovais", "ovalados": "ovais", "pontinhos": "pontinhos",
              "pequenos": "pontinhos", "pequeninos": "pontinhos"}


def _alt(words) -> str:
    return "|".join(sorted((re.escape(w) for w in words), key=len, reverse=True))


_COLOR_RE = re.compile(
    _LEAD + r"(?:(?:voce\s+)?(?:fica|fique|vira|vire|ficar)|pinta(?:\s*-?\s*se)?|se\s+pinta|"
    r"muda(?:r)?\s+(?:a\s+|sua\s+)?cor(?:\s+do\s+corpo)?\s+(?:para|pra)|(?:sua\s+)?cor\s+(?:agora\s+)?)"
    r"\s+(?:de\s+|na\s+cor\s+)?(" + _alt(_COLOR_WORDS) + r")$")
_PUT_RE = re.compile(
    _LEAD + r"(?:(?:voce\s+)?(?:poe|ponha|por|coloca|coloque|bota|bote|usa|use|veste|vista|fica\s+de|fique\s+de)"
    r")\s+(?:o\s+|os\s+|a\s+|um\s+|uns\s+|uma\s+|seu\s+|seus\s+|sua\s+)?(" + _alt(_ACC_WORDS) + r")$")
_TAKE_RE = re.compile(
    _LEAD + r"(?:tira|tire|remove|remova)\s+(?:o\s+|os\s+|a\s+|seu\s+|seus\s+|sua\s+)?"
    r"(" + _alt(list(_ACC_WORDS) + ["acessorio", "acessorios"]) + r")$")
_EYES_RE = re.compile(
    _LEAD + r"(?:(?:faz|faca|fica\s+com|fique\s+com|usa|use|quero|poe|ponha|bota)\s+)?(?:os\s+)?olhos\s+"
    r"(" + _alt(_EYE_WORDS) + r")$")
# O modelo pede a palavra "modelo" ("modelo pinguim", "usa o modelo asas") ou um verbo de virar
# ("vira pinguim", "volta a ser o original"): o nome sozinho ("Piu") é só chamar o mascote.
_DESIGN_NAMES = _alt([fold(name) for name in DESIGNS.values()])
_DESIGN_RE = re.compile(
    _LEAD + r"(?:(?:(?:usa|use|poe|ponha|muda\s+(?:para|pra)|coloca|coloque|troca\s+(?:para|pra))\s+)?"
    r"(?:o\s+)?(?:modelo|design|desenho)\s+(?:do\s+|de\s+)?|"
    r"(?:vira|vire|volta\s+(?:para|pra|a\s+ser))\s+(?:o\s+|um\s+|uma\s+)?)(" + _DESIGN_NAMES + r")$")
_THEME_RE = re.compile(
    _LEAD + r"(?:(?:usa|use|poe|ponha|veste|vista|muda\s+(?:para|pra)|coloca|coloque)\s+)?(?:o\s+)?tema\s+"
    r"(" + _alt([fold(name) for name, *_ in THEMES.values()]) + r")$")


def request(text: str, current: Look) -> Look | None:
    """A aparência pedida por uma mensagem curta, ou None se ela não pede mudança de aparência."""
    said = re.sub(r"[.!?,;]+$", "", " ".join(fold(text).split())).strip()
    if not said or len(said.split()) > 8:
        return None
    if found := _COLOR_RE.match(said):
        return replace(current, color=_COLOR_WORDS[found.group(1)])
    if found := _PUT_RE.match(said):
        return replace(current, accessory=_ACC_WORDS[found.group(1)])
    if found := _TAKE_RE.match(said):
        word = found.group(1)
        if word.startswith("acessorio") or _ACC_WORDS[word] == current.accessory:
            return replace(current, accessory="")
        return current  # tirar o que não está usando: nada muda, mas o pedido foi entendido
    if found := _EYES_RE.match(said):
        return replace(current, eyes=_EYE_WORDS[found.group(1)])
    if found := _THEME_RE.match(said):
        theme = next(key for key, (name, *_r) in THEMES.items() if fold(name) == found.group(1))
        return current.with_theme(theme)
    if found := _DESIGN_RE.match(said):
        return replace(current, design=next(key for key, name in DESIGNS.items() if fold(name) == found.group(1)))
    return None
