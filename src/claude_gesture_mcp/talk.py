"""Modo conversa: falar e ouvir em sequência, com poucas esperas.

Tudo aqui é lógica pura, sem áudio nem interface: cortar a resposta em frases para a voz começar
antes de o texto acabar, perceber que o usuário falou por cima da voz do mascote, decidir quais
falas vão para o modelo rápido e medir quanto cada etapa demora.

``python -m claude_gesture_mcp.talk`` mostra a média dos tempos medidos nas últimas falas.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import unicodedata
from datetime import datetime

BLOCK_SECONDS = 0.03  # o microfone entrega blocos de 30 ms (stt.BLOCK / stt.RATE)

# ------------------------------------------------------------------ frases ----
CODE_NOTE = " (trecho de código) "
FENCE = "```"
# Depois destas abreviações o ponto não encerra a frase.
ABBREVIATIONS = {"sr", "sra", "srs", "dr", "dra", "prof", "profa", "ex", "p", "n", "art", "pág", "pag", "av",
                 "obs", "vs", "tel", "cap", "fig", "núm", "num"}
_ENDERS = ".!?…"
_SOFT = ":;"
SOFT_MIN = 40  # dois-pontos e ponto e vírgula só cortam depois de um trecho deste tamanho
FIRST_CLAUSE = 45  # a primeira frase, se for longa, já começa a ser lida na vírgula depois deste tamanho
LONG_RUN = 220  # sem pontuação até aqui, corta na última vírgula ou espaço


def speakable(text: str) -> str:
    """Tira do texto o que não se lê em voz alta: marcações, endereços de links e blocos de código."""
    spoken = re.sub(r"```.*?```", CODE_NOTE, text, flags=re.S)
    spoken = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", spoken)
    return re.sub(r"[*_`#>|]", "", spoken).strip()


_LINK = re.compile(r"\[[^\[\]\n]*\]\([^()\n]*\)")
_LINK_OPEN = re.compile(r"\[[^\[\]\n]*(?:\](?:\([^()\n]*)?)?\Z")  # o texto acaba no meio de um link
LINK_MAX = 600  # um "[" aberto há mais que isso não é um link


def _links(text: str, final: bool) -> list[tuple[int, int]]:
    """Onde estão os links ``[texto](endereço)``, incluindo o que ainda está chegando."""
    spans = [match.span() for match in _LINK.finditer(text)]
    tail = None if final else _LINK_OPEN.search(text)
    if tail is not None and len(text) - tail.start() <= LINK_MAX:
        spans.append((tail.start(), len(text)))
    return spans


class Sentences:
    """Recebe a resposta aos pedaços, como ela é escrita, e devolve as frases prontas para falar.

    A primeira frase sai assim que termina: a voz começa enquanto o resto ainda está sendo escrito.
    Blocos de código não são lidos; no lugar entra um aviso. ``limit`` é o máximo de caracteres
    falados de uma resposta: o que passar disso fica só no texto.
    """

    def __init__(self, limit: int = 700) -> None:
        self.limit = limit
        self.fed = ""  # tudo o que já chegou
        self.spoken = 0  # caracteres já entregues
        self._raw = ""  # recebido e ainda não examinado (pode acabar no meio de um ```)
        self._text = ""  # fora de bloco de código, à espera do fim da frase
        self._fenced = False

    def feed(self, piece: str) -> list[str]:
        """Mais um pedaço da resposta. Devolve as frases que ficaram completas."""
        if not piece:
            return []
        self.fed += piece
        self._raw += piece
        self._take(final=False)
        return self._cut(final=False)

    def finish(self, full: str | None = None) -> list[str]:
        """A resposta acabou. ``full`` é o texto inteiro: o que dele ainda não tinha chegado em pedaços
        (tudo, se o provedor não manda pedaços) entra agora."""
        if full and full.startswith(self.fed):
            self._raw += full[len(self.fed):]
            self.fed = full
        self._take(final=True)
        return self._cut(final=True)

    # -- blocos de código -------------------------------------------------
    def _take(self, final: bool) -> None:
        """Passa de ``_raw`` para ``_text`` o que não é bloco de código."""
        while self._raw:
            at = self._raw.find(FENCE)
            if at < 0:
                # Um ou dois acentos graves no fim podem ser o começo de um ```: esperam o próximo pedaço.
                hold = 0 if final else len(self._raw) - len(self._raw.rstrip("`"))
                hold = min(hold, 2)
                ready, self._raw = self._raw[:len(self._raw) - hold], self._raw[len(self._raw) - hold:]
                if not self._fenced:
                    self._text += ready
                break
            if not self._fenced:
                self._text += self._raw[:at]
            else:
                self._text += CODE_NOTE
            self._fenced = not self._fenced
            self._raw = self._raw[at + len(FENCE):]
        if final and self._fenced:  # a resposta acabou com o bloco aberto
            self._fenced = False
            self._text += CODE_NOTE

    # -- frases -----------------------------------------------------------
    def _boundary(self, text: str, final: bool) -> int | None:
        """Posição logo depois do fim da primeira frase de ``text``, ou None se ela ainda não acabou."""
        links = _links(text, final)
        for i, char in enumerate(text):
            if any(start <= i < end for start, end in links):
                continue  # um link cortado no meio teria o endereço lido em voz alta
            if char == "," and not self.spoken and not final and text[i + 1:i + 2].isspace() \
                    and len(text[:i].strip()) >= FIRST_CLAUSE:
                return i + 1  # a voz não espera uma frase comprida acabar para começar
            if char == "\n":
                if text[:i].strip():
                    return i + 1
                continue
            last = i == len(text) - 1
            if char in _ENDERS or char in _SOFT:
                if last:
                    continue  # pode vir mais pontuação, ou a frase seguir (3.5, a.m.)
                if not text[i + 1].isspace():
                    continue
                if char in _SOFT and len(text[:i].strip()) < SOFT_MIN:
                    continue
                if char == ".":
                    words = text[:i].split()
                    word = words[-1].lower().strip("(\"'“") if words and not text[i - 1:i].isspace() else ""
                    if word.isdigit() or word in ABBREVIATIONS:
                        continue  # "1. item", "Sr. Fulano"
                return i + 1
        if final:
            return len(text) if text.strip() else None
        if len(text) > LONG_RUN:
            cut = text.rfind(" ", 0, LONG_RUN)
            cut = cut + 1 if cut > 0 else LONG_RUN
            for start, end in links:
                if start < cut < end:  # o corte cairia dentro de um link: fica para antes ou depois dele
                    cut = start if text[:start].strip() else end
            return cut if cut < len(text) else None
        return None

    def _cut(self, final: bool) -> list[str]:
        out: list[str] = []
        while self.spoken < self.limit:
            end = self._boundary(self._text, final)
            if end is None:
                break
            sentence, self._text = speakable(self._text[:end]), self._text[end:]
            if not sentence:
                continue
            room = self.limit - self.spoken
            if len(sentence) > room:
                # Não cabe inteira: para aqui, sem cortar no meio. Só a primeira frase, se for longa
                # demais, é cortada (na última palavra que cabe), para a resposta não ficar muda.
                sentence = sentence[:room].rsplit(" ", 1)[0] if not self.spoken else ""
                self.spoken = self.limit
                if not sentence:
                    break
            else:
                self.spoken += len(sentence)
            out.append(sentence)
        if final or self.spoken >= self.limit:
            self._text = ""
        return out


# ------------------------------------------------------- falar por cima ----
class BargeIn:
    """Percebe que o usuário falou por cima da voz do mascote. Pura: recebe o nível de cada bloco.

    O microfone também ouve a voz do mascote saindo da caixa de som, e o detector de voz não separa
    uma da outra. O que separa é o nível: enquanto o mascote fala, o nível mais alto ouvido vira a
    medida do eco. Um trecho bem acima dele é um candidato a interrupção.

    O candidato não corta a resposta. ``feed`` devolve "pause" e quem chama pausa a voz; com ela
    calada, o microfone só ouve a sala. Se ainda houver voz, é o usuário: "confirm". Se a sala estiver
    quieta, foi a própria voz do mascote: "resume", e a resposta continua de onde parou.
    """

    LEARN = 0.45  # no começo da fala, só mede o eco
    MARGIN = 1.8  # quanto acima do eco a voz precisa estar
    FLOOR = 0.02  # nível mínimo de um candidato, mesmo com eco nenhum (fone de ouvido)
    RUN = 0.15  # segundos seguidos acima do limiar
    SETTLE = 0.4  # a voz pausada ainda termina a palavra, e a sala ainda ecoa
    WINDOW = 0.6  # depois disso, quanto tempo espera a voz do usuário
    NEEDED = 0.15  # segundos de voz, dentro da janela, que confirmam
    REST = 1.2  # depois de um alarme falso, não aceita outro candidato por este tempo
    HALF_LIFE = 3.0  # o eco medido cai pela metade neste tempo
    GAP = 0.3  # silêncio do mascote que faz medir o eco de novo ao voltar a falar

    def __init__(self, block_seconds: float = BLOCK_SECONDS) -> None:
        self.block = block_seconds
        self.echo = 0.0
        self.state = "watch"  # ou "check", com a voz pausada
        self.span = 0  # blocos desde o começo do candidato (para quem guarda o áudio)
        self._decay = 0.5 ** (block_seconds / self.HALF_LIFE)
        self._quiet = self._blocks(self.GAP)  # blocos desde a última vez em que o mascote falou
        self._learn = 0
        self._rest = 0
        self._run = 0
        self._peak = 0.0
        self._checked = 0
        self._voiced = 0

    def _blocks(self, seconds: float) -> int:
        return max(1, round(seconds / self.block))

    @property
    def checking(self) -> bool:
        """A voz está pausada e o detector de voz precisa opinar sobre os blocos seguintes."""
        return self.state == "check"

    @property
    def threshold(self) -> float:
        return max(self.FLOOR, self.echo * self.MARGIN)

    def feed(self, rms: float, playing: bool, voiced: bool | None = None) -> str:
        """Um bloco do microfone. ``playing``: a voz do mascote está saindo agora. ``voiced``: o detector
        de voz ouviu voz neste bloco (None sem detector: vale o nível). Devolve "", "pause", "resume"
        ou "confirm"."""
        if self.state == "check":
            return self._check(rms, voiced)
        self.echo *= self._decay
        if not playing:
            self._quiet += 1
            self._run, self._peak = 0, 0.0
            return ""
        if self._quiet >= self._blocks(self.GAP):
            self._learn = self._blocks(self.LEARN)
        self._quiet = 0
        if self._learn or self._rest:
            self._learn = max(0, self._learn - 1)
            self._rest = max(0, self._rest - 1)
            self.echo = max(self.echo, rms)
            return ""
        if rms <= self.threshold:
            self.echo = max(self.echo, rms)
            self._run, self._peak = 0, 0.0
            return ""
        self._run += 1
        self._peak = max(self._peak, rms)
        if self._run < self._blocks(self.RUN):
            return ""
        self.state, self.span = "check", self._run
        self._checked = self._voiced = 0
        return "pause"

    def _check(self, rms: float, voiced: bool | None) -> str:
        self._checked += 1
        self.span += 1
        settle = self._blocks(self.SETTLE)
        if self._checked <= settle:
            return ""
        if voiced is None:
            voiced = rms > self.FLOOR
        if voiced:
            self._voiced += 1
        if self._voiced >= self._blocks(self.NEEDED):
            self._reset()
            return "confirm"
        if self._checked >= settle + self._blocks(self.WINDOW):
            self.echo = max(self.echo, self._peak)  # era o eco: a medida dele sobe até esse nível
            self._reset()
            self._rest = self._blocks(self.REST)
            return "resume"
        return ""

    def _reset(self) -> None:
        self.state = "watch"
        self._run, self._peak = 0, 0.0
        self._quiet = 0


# ---------------------------------------------------------- modelo rápido ----
# Palavras que pedem o computador ou um trabalho de verdade. Com uma delas, a fala vai para o modelo
# escolhido pelo usuário, não para o rápido. Comparadas sem acento, no começo da palavra.
_ACTION_STEMS = (  # começos de palavra
    "abr", "fech", "cliqu", "clic", "digit", "escrev", "redij", "redig", "apag", "delet", "exclu", "instal",
    "desinstal", "execut", "salv", "envi", "mand", "arrast", "copi", "renome", "edit", "corrij", "corrig",
    "consert", "compil", "pesquis", "procur", "busc", "analis", "revis", "compar", "agend", "program", "configur",
    "atualiz", "organiz", "captur", "anex", "traduz", "resum", "prepar", "publi", "minimiz", "maximiz", "ajust",
    "calcul", "convert", "implement", "refator", "depur",
    "deslig", "reinici", "encerr", "finaliz", "cancel", "remov", "retir", "respond", "coloc", "coloqu", "adicion",
    "acrescent", "inclu", "insir", "inser", "aument", "diminu", "abaix", "silenci", "paus", "reproduz", "continu",
    "bloque", "desbloque", "conect", "desconect", "verifi", "confir", "chec", "acess", "filtr", "orden", "substitu",
    "valid", "limp", "esvazi", "restaur", "preench", "cadastr", "registr", "anot", "lembr", "avis", "recort",
    "alarme", "volume", "computador", "servidor", "docker", "wi-fi", "wifi", "bluetooth", "notebook", "impressora",
    "banco de dados", "tabela", "pull request", "deploy", "erro",
    "tela", "janela", "arquivo", "pasta", "planilha", "documento", "email", "e-mail", "codigo", "terminal",
    "navegador", "pagina", "mouse", "teclado", "aplicativo", "projeto", "repositorio", "commit", "branch",
    "excel", "powerpoint", "chrome", "vivaldi", "whatsapp", "gmail", "github", "skill", "monitor", "camera",
    "webcam", "download", "relatorio", "apresentacao", "slide", "imagem", "foto", "video", "internet", "noticia",
    "previsao", "cotacao", "area de transferencia",
)
_ACTION_WORDS = (  # palavras inteiras: curtas demais para valer como começo ("ver" não é "verdade")
    "rode", "roda", "rodar", "mova", "move", "mover", "baixa", "baixe", "baixar", "ver", "veja", "ve", "ler",
    "leia", "le", "olhe", "gere", "gera", "gerar", "cria", "crie", "criar", "muda", "mude", "mudar", "troca",
    "troque", "trocar", "mostra", "mostre", "mostrar", "marca", "marque", "marcar", "testa", "teste", "testar",
    "monta", "monte", "montar", "app", "aba", "guia", "link", "site", "web", "print", "word", "pdf",
    "aqui", "isto", "poe", "ponha", "liga", "ligue", "ligar", "toca", "toque", "tocar", "sobe", "suba", "subir",
    "desce", "desca", "descer", "cola", "cole", "colar", "grava", "gravar", "log", "logs", "build",
)
_ACTION = re.compile(
    r"(?<![a-z0-9])(?:(?:" + "|".join(re.escape(stem) for stem in _ACTION_STEMS) + r")|(?:"
    + "|".join(re.escape(word) for word in _ACTION_WORDS) + r")(?![a-z0-9]))")
# Conversa curta começa como pergunta, resposta ou cumprimento. O que começa de outro jeito ("para o
# docker", "toca uma música") costuma ser uma ordem, e ordem vai para o modelo escolhido, mesmo com um
# verbo que a lista de cima não conhece.
_CHAT_OPENERS = re.compile(
    r"(?:(?:e|mas|entao|ah|bom|bem|agora|ok|certo|beleza|legal|entendi|claude|gesto|desculpa|olha|tipo|hum|ei|na"
    r" verdade)[\s,.!?]+)*"
    r"(?:(?:qual|quais|quem|quando|onde|aonde|como|quant[oa]s?|por ?que|porque|o ?que|que|pra que|para que|sera|"
    r"sabe|sabia|sabes|me (?:conta|conte|explica|explique|diz|diga|fala|fale|ensina|ensine|ajuda a entender)|"
    r"conta|conte|explica|explique|fala|fale|diz|diga|oi|ola|opa|bom dia|boa tarde|boa noite|tudo|e ai|obrigad[oa]|"
    r"valeu|sim|nao|claro|talvez|acho|achei|penso|prefiro|gosto|gostei|adorei|concordo|discordo|eu|voce|voces|tu|"
    r"ele|ela|eles|elas|isso|esse|essa|este|esta|aquele|aquela|e|eh|foi|era|existe|existem|tem|ha|posso|devo|"
    r"o|a|os|as|um|uma|meu|minha|seu|sua|faz sentido|faz|estou|to|ta|quero saber|queria saber|gostaria de saber|"
    r"interessante|nossa|caramba|serio|legal|entendi|certo|beleza|ok|bom|bem|ah|exato|exatamente|verdade|mais|"
    r"so|muito|quase|antes|depois|hoje|ontem|amanha|se)(?![a-z0-9]))")
QUICK_WORDS = 30  # falas mais longas que isso vão para o modelo escolhido
FOLLOW_WORDS = 8  # depois de uma tarefa, uma fala curta assim é continuação dela

_BYE = re.compile(
    r"^(?:(?:ok|certo|beleza|valeu|obrigad[oa]|era so isso|so isso|por enquanto e so|e so|tchau|ate mais|ate logo|"
    r"ate depois|pode parar|pode parar de ouvir|para de ouvir|parar de ouvir|encerr\w+(?: a)? conversa|"
    r"termin\w+(?: a)? conversa|fim d[ae] conversa|sair d[oa] (?:modo )?conversa|chega)[\s,.!]*)+$")
_BYE_NEEDS = re.compile(r"tchau|ate (?:mais|logo|depois)|pode parar|de ouvir|conversa|so isso|e so|chega")


def plain(text: str) -> str:
    """Minúsculas e sem acentos, para comparar o que foi dito."""
    folded = unicodedata.normalize("NFD", text.lower())
    return "".join(char for char in folded if unicodedata.category(char) != "Mn")


def farewell(text: str) -> bool:
    """A fala só encerra a conversa ("tchau", "era só isso", "encerrar conversa")? Não vai para a IA."""
    said = plain(text).strip()
    return len(said.split()) <= 7 and bool(_BYE.match(said)) and bool(_BYE_NEEDS.search(said))


_STOP = re.compile(
    r"^(?:(?:ok|certo|beleza|espera|calma|nao|por favor|agora|tudo|isso|ai|ja|pode|claude|gesto|"
    r"para|pare|parar|chega|cancela|cancele|interrompe|interrompa)[\s,.!]*)+$")
_STOP_NEEDS = re.compile(r"(?<![a-z])(?:para|pare|parar|chega|cancela|cancele|interrompe|interrompa)(?![a-z])")


def stop_order(text: str) -> bool:
    """A fala manda a IA parar o que está fazendo ("para", "pode parar", "chega")? Com ela trabalhando
    ou falando, interrompe a resposta. "Pode parar de ouvir" não: só fecha o microfone."""
    said = plain(text).strip()
    return len(said.split()) <= 6 and bool(_STOP.match(said)) and bool(_STOP_NEEDS.search(said))


_WH = re.compile(r"^(?:e\s+)?(?:qual|quais|onde|aonde|quando|como|por\s*que|porque|quanto|quantos|quanta|quantas|"
                 r"quem|o\s+que|oque|pra\s+que|para\s+que|de\s+que|em\s+que|que)\b")
_THAT = re.compile(r"^que\s+tal\b")


_OPEN_ALTERNATIVE = re.compile(
    r"\s*,?\s+ou\s+(?:(?:voce|vc|tu)\s+)?(?:(?:ainda\s+)?(?:quer|prefere|precisa|deseja|gostaria|acha|tem|ha)"
    r"|(?:eu\s+)?(?:mudo|ajusto|altero|troco|refaco|mexo|corrijo|reviso)|falta|algo|alguma|mais)\b.*$")


def yes_no_question(text: str) -> bool:
    """A resposta termina numa pergunta de sim ou não ("Posso enviar o rascunho?", "Quer que eu abra?")?

    Fica de fora a pergunta aberta ("Qual pasta?", "Como prefere?") e a de escolha ("A ou B?"): para
    essas, um joinha não diz nada."""
    body = re.sub(r"```.*?```", " ", str(text or ""), flags=re.S).rstrip()
    body = re.sub(r"[\s*_`)\]\u2600-\u27bf\U0001F300-\U0001FAFF]+$", "", body)  # negrito, emoji no fim
    if not body.endswith("?"):
        return False
    last = re.split(r"(?<=[.!?:])\s+|\n+", body)[-1]
    said = plain(last).strip(" ¿?*_-—–\"'“”")
    said = re.sub(r"^(?:e|entao|ok|certo|beleza|pronto|agora)[\s,]+", "", said)
    # "Posso enviar assim, ou você quer mudar algo?": a alternativa depois da vírgula só abre espaço para
    # outra resposta. O joinha ainda quer dizer "pode enviar".
    said = _OPEN_ALTERNATIVE.sub("", said).replace(",", " ").strip()
    if not said or len(said.split()) > 30:
        return False
    if _WH.match(said) and not _THAT.match(said):
        return False
    if re.search(r"\bou\b", said) and not re.search(r"\bou\s+nao\b", said):
        return False  # "envio agora ou depois?" é escolha; "posso enviar ou não?" ainda é sim ou não
    return True


CHOICE_WORDS = 6  # cada lado de uma escolha "A ou B" tem no máximo isso de palavras
_ARTICLE_FAMILIES = [{"o", "a", "os", "as"}, {"um", "uma", "uns", "umas"}, {"no", "na", "nos", "nas", "em"},
                     {"do", "da", "dos", "das", "de"}, {"pelo", "pela", "pelos", "pelas", "por"},
                     {"ao", "a", "aos", "as"}, {"com"}, {"para", "pra"}, {"sem"}]


def _first_option(left: list[str], right: list[str]) -> list[str]:
    """O pedaço do começo da pergunta que faz par com a segunda opção: em "Envio agora ou depois?",
    "agora". Se a segunda opção começa com artigo ou preposição ("o longo"), volta até o mesmo tipo de
    palavra ("o rascunho curto"); se não, pega tantas palavras quantas tem a segunda opção."""
    first = plain(right[0])
    family = next((group for group in _ARTICLE_FAMILIES if first in group), None)
    if family is not None:
        for start in range(len(left) - 1, -1, -1):
            if plain(left[start]) in family:
                return left[start:]
    return left[-len(right):]


def binary_choice(text: str) -> tuple[str, str] | None:
    """As duas opções de uma pergunta de escolha no fim da resposta ("Envio agora ou depois?" dá
    ("agora", "depois")), ou None. A pergunta de sim ou não e a que só abre uma saída ("..., ou prefere
    que eu escolha?") não são escolha."""
    if yes_no_question(text):
        return None
    body = re.sub(r"```.*?```", " ", str(text or ""), flags=re.S).rstrip()
    body = re.sub(r"[\s*_`)\]\u2600-\u27bf\U0001F300-\U0001FAFF]+$", "", body)
    if not body.endswith("?"):
        return None
    last = re.split(r"(?<=[.!?:])\s+|\n+", body)[-1].strip(" ¿?*_-—–\"'“”")
    if _OPEN_ALTERNATIVE.search(plain(last)):
        return None
    parts = re.split(r"\s*,?\s+ou\s+", last, flags=re.IGNORECASE)
    if len(parts) != 2:
        return None  # nenhuma ou mais de duas opções
    left_text, right_text = parts
    left_text = re.sub(r"^(?:e|entao|ok|certo|beleza|pronto|agora)\s*,\s*", "", left_text.strip(), flags=re.I)
    before = ""
    if "," in left_text and left_text.rsplit(",", 1)[1].strip():
        before, left_text = left_text.rsplit(",", 1)  # "Qual prefere, o azul ou o verde?"
    left = left_text.strip(" ,;:-—–\"'“”").split()
    right = right_text.strip(" ,;:-—–\"'“”.").split()
    if not left or not right or len(right) > CHOICE_WORDS or plain(right[0]) in ("nao", "outro", "outra"):
        return None
    first = _first_option(left, right)
    if len(first) > CHOICE_WORDS:
        return None
    before = before.rsplit(",", 1)[-1].strip()
    if before and not _WH.match(plain(before)) and len(before.split()) <= len(first) + 1:
        return None  # "A, B ou C?": uma lista com mais de duas opções
    return " ".join(first), " ".join(right)


NAME_MAX = 24
DEFAULT_NAME = "Gesto"
_NAMING = re.compile(
    r"^(?:(?:ok|certo|beleza|olha|entao|e|a partir de agora|de agora em diante|agora)[\s,]+)*"
    r"(?:(?:eu\s+)?vou\s+te\s+chamar\s+de|(?:eu\s+)?quero\s+te\s+chamar\s+de|te\s+chamo\s+de|"
    r"(?:o\s+)?seu\s+nome\s+(?:agora\s+)?(?:e|vai\s+ser|sera)|(?:voce\s+)?(?:agora\s+)?(?:se\s+chama|vai\s+se\s+chamar)|"
    r"mud[ea]\s+(?:o\s+)?seu\s+nome\s+(?:para|pra)|seu\s+novo\s+nome\s+(?:e|vai\s+ser))\s+",
    re.IGNORECASE)


def clean_name(text: str) -> str:
    """O nome que o usuário deu ao mascote, pronto para a tela e para a IA: uma linha, sem símbolos que
    confundem a página ou o bloco de contexto, com no máximo ``NAME_MAX`` letras."""
    name = re.sub(r"[<>{}\[\]`\"“”*_#|\\]", "", " ".join(str(text or "").split()))
    name = name.strip(" .,!?;:-–—'")
    return name[:NAME_MAX].rstrip()


def naming(text: str) -> str:
    """O nome novo, se a mensagem dá um ("vou te chamar de Eric Jr", "seu nome agora é Bia"). Vazio se
    não dá. O nome tem de começar com maiúscula: "vou te chamar de novo" não muda nada."""
    original = " ".join(str(text or "").split())
    folded = plain(original)  # mesma quantidade de letras: as posições valem para o texto original
    found = _NAMING.match(folded)
    if not found:
        return ""
    rest = re.split(r"[.!?\n,;]|\s+(?:e|que|porque|pois|ok)\s", original[found.end():], maxsplit=1)[0]
    name = clean_name(rest)
    words = name.split()
    if not name or not name[0].isupper() or len(words) > 4 or len(name) > NAME_MAX:
        return ""
    return name


def quick_turn(text: str, attachments: int = 0, after_task: bool = False) -> bool:
    """Esta fala pode ir para o modelo rápido? Só conversa curta, sem pedir nada ao computador.

    ``after_task``: a resposta anterior usou ferramentas. Uma fala curta logo depois ("isso", "pode
    continuar") é continuação da tarefa e fica com o modelo que a estava fazendo.

    Na dúvida, a resposta é não: o modelo escolhido pelo usuário atende, só que mais devagar.
    """
    said = plain(text).strip()
    words = said.split()
    if not words or attachments or said.startswith("/") or len(words) > QUICK_WORDS:
        return False
    if after_task and len(words) <= FOLLOW_WORDS:
        return False
    return _CHAT_OPENERS.match(said) is not None and _ACTION.search(said) is None


# ------------------------------------------------------------------ tempos ----
STEPS = (("silence", "silêncio"), ("transcribe", "transcrição"), ("ai", "IA"), ("voice", "voz"))


class Stopwatch:
    """Marca o instante de cada etapa de uma fala e diz quanto cada uma levou.

    Etapas: o silêncio esperado para dar a fala por encerrada, a transcrição, a IA até a primeira
    palavra e a voz até começar a sair. A soma é o que o usuário espera entre parar de falar e ouvir
    a resposta.
    """

    def __init__(self, clock=time.monotonic) -> None:
        self.clock = clock
        self.marks: dict[str, float] = {}
        self.info: dict = {}

    @property
    def running(self) -> bool:
        return "heard" in self.marks

    def start(self, silence: float = 0.0, audio: float = 0.0) -> None:
        """A fala foi dada por encerrada agora, depois de ``silence`` segundos de silêncio."""
        self.marks = {"heard": self.clock()}
        self.info = {"silence": round(float(silence), 2), "audio": round(float(audio), 2)}

    ORDER = {"first": "sent", "voice": "first"}  # etapa -> a que precisa ter vindo antes

    def mark(self, name: str) -> None:
        """Anota o instante de uma etapa. Só a primeira vez conta, e só na ordem: a primeira palavra de
        uma resposta anterior, que ainda estava chegando, não vale para a fala nova."""
        if not self.running or name in self.marks:
            return
        before = self.ORDER.get(name)
        if before is None or before in self.marks:
            self.marks[name] = self.clock()

    def note(self, **info) -> None:
        if self.running:
            self.info.update(info)

    def report(self) -> dict | None:
        """Os tempos da fala, em segundos, ou None se ela não chegou à IA."""
        marks = self.marks
        if "sent" not in marks or "first" not in marks:
            return None
        report = dict(self.info)
        report["transcribe"] = round(marks.get("text", marks["sent"]) - marks["heard"], 2)
        report["ai"] = round(marks["first"] - marks["sent"], 2)
        if "voice" in marks:
            report["voice"] = round(max(0.0, marks["voice"] - marks["first"]), 2)
        end = marks.get("voice", marks["first"])
        report["total"] = round(report.get("silence", 0.0) + end - marks["heard"], 2)
        return report

    def clear(self) -> None:
        self.marks, self.info = {}, {}


def _seconds(value: float) -> str:
    return f"{value:.1f}".replace(".", ",") + " s"


def describe_times(report: dict) -> str:
    """Uma linha com os tempos de uma fala: "2,1 s até a voz: silêncio 0,7 s · transcrição 0,5 s · …"."""
    parts = [f"{label} {_seconds(report[key])}" for key, label in STEPS if key in report]
    until = "até a voz" if "voice" in report else "até o texto"
    return f"{_seconds(report.get('total', 0.0))} {until}: " + " · ".join(parts)


def times_path(log_dir: str) -> str:
    return os.path.join(log_dir, "latency.jsonl")


def log_times(log_dir: str, report: dict) -> None:
    """Acrescenta os tempos de uma fala a ``logs/latency.jsonl``. Só números: nada do que foi dito."""
    try:
        os.makedirs(log_dir, exist_ok=True)
        with open(times_path(log_dir), "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), **report},
                                ensure_ascii=False) + "\n")
    except OSError as exc:
        print(f"[mascote] não gravei os tempos da fala: {exc}", file=sys.stderr)


def read_times(log_dir: str, last: int = 50) -> list[dict]:
    try:
        with open(times_path(log_dir), encoding="utf-8") as fh:
            lines = fh.readlines()[-last:]
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def summary(rows: list[dict]) -> str:
    """A média de cada etapa nas falas medidas, com as do modelo rápido à parte."""
    if not rows:
        return "Nenhuma fala medida ainda. Fale com o mascote pelo microfone e rode de novo."

    def mean(group: list[dict]) -> dict:
        report = {}
        for key in ("total", *[key for key, _label in STEPS]):
            values = [float(row[key]) for row in group if isinstance(row.get(key), (int, float))]
            if values:
                report[key] = sum(values) / len(values)
        return report

    def line(title: str, group: list[dict]) -> str:
        report = mean(group)
        if any(isinstance(row.get("voice"), (int, float)) for row in group):
            report.setdefault("voice", 0.0)
        return f"{title} ({len(group)}): {describe_times(report)}"

    lines = [line("Todas as falas", rows)]
    quick = [row for row in rows if row.get("quick")]
    if quick and len(quick) < len(rows):
        lines.append(line("Modelo rápido", quick))
        lines.append(line("Modelo escolhido", [row for row in rows if not row.get("quick")]))
    return "\n".join(lines)


def main() -> None:
    from .config import load_settings

    print(summary(read_times(load_settings().log_dir)))


if __name__ == "__main__":
    main()
