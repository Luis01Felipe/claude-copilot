"""Entrar num site com a senha que o navegador guardou, e preencher o código que chegou por e-mail ou aviso.

Nada disto passa pela IA. Ela pede ("entre aqui", "ponha o código aqui") e recebe só o resultado. A senha, o Piu
também não vê: quem a preenche é o navegador, no endereço em que ela foi salva, e o Piu só confere que o campo não
ficou vazio. O código, ele lê, digita e esquece.

Os dois ficam desligados até o usuário ligar, no menu do mascote.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta
from typing import Callable

from . import accounts, hands, notices, system, uia, win32_input
from .config import load_settings
from .control import ControlError

_ENTER = re.compile(r"^(entrar|acessar|login|log in|sign in|fazer login|iniciar sess[aã]o|continuar|continue|avan[cç]ar|"
                    r"pr[oó]ximo|pr[oó]xima|next|submit|enviar)\b", re.I)
_USER = re.compile(r"e-?mail|usu[aá]rio|user|login|cpf|telefone|phone|conta|matr[ií]cula|identifica", re.I)
_NEW = re.compile(r"nova senha|new password|confirm|repita|criar (?:uma )?senha|create (?:a )?password", re.I)
OFF = ("Entrar sozinho está desligado. O usuário liga em Ajustes, Contas do Piu, “Entrar sozinho”. Até lá, peça que ele entre "
       "no site.")
CODES_OFF = ("Pegar códigos está desligado. O usuário liga em Ajustes, Contas do Piu, “Preencher códigos”. Até lá, peça o "
             "código a ele.")


def _page(c) -> tuple[int, str]:
    root = c.target()["hwnd"]
    try:
        return root, uia.page(root)[0]
    except uia.UiaError as exc:
        raise ControlError(f"Não consegui ver o endereço desta página: {exc}") from exc


def _fields(root: int) -> list[uia.Element]:
    try:
        return [e for e in uia.elements(root, {50004}) if e.enabled and e.rect[2] > 20]
    except uia.UiaError:
        return []


def _wait(test: Callable[[], object], seconds: float) -> object:
    until = time.monotonic() + seconds
    while not (value := test()):
        if time.monotonic() > until:
            return None
        time.sleep(0.1)
    return value


def _fill(c, root: int, field: uia.Element) -> bool:
    """O navegador preenche o campo com o que guardou. Ele espera um gesto na página e, às vezes, a escolha na lista."""
    c._reach(root, *field.center, "o clique")
    before = set(hands.layers(root))
    c._hand = hands.click(root, *field.center)
    hands.drain(c._hand)
    if _wait(lambda: uia.filled(field), 0.9):
        return True
    if not set(hands.layers(root)) - before:  # nenhuma lista abriu: o Enter mandaria o formulário vazio
        return False
    for key in ("down", "enter"):  # a lista das contas salvas, com uma só ou a última usada em cima
        hands.press(c._keyboard(root), [win32_input.VK[key]])
        time.sleep(0.25)
    return bool(_wait(lambda: uia.filled(field), 1.2))


def _submit(c, root: int, below: uia.Element) -> None:
    """O botão que manda o formulário: o mais perto do campo, abaixo dele. Sem botão, o Enter."""
    x, y = below.center
    options = [e for e in uia.elements(root, {50000}) if e.enabled and _ENTER.search(e.name.strip())
               and -20 <= e.center[1] - y < 420 and abs(e.center[0] - x) < 480]
    options.sort(key=lambda e: abs(e.center[1] - y) + abs(e.center[0] - x) / 4)
    if options:
        c.touched = (*options[0].center, time.monotonic())
        if uia.press(options[0]) is not False:
            return
        hands.click(root, *options[0].center)
    else:
        hands.press(c._keyboard(root), [win32_input.VK["enter"]])


def sign_in(c) -> str:
    """Entra no site aberto com a conta salva no navegador. Tenta uma vez só: insistir bloqueia a conta."""
    if not load_settings().accounts_login:
        raise ControlError(OFF)
    root, address = _page(c)
    host = accounts.host_of(address)
    if not host:
        raise ControlError("Não há nenhum site aberto aqui. Abra a página de login antes.")
    if not accounts.safe(address):
        raise ControlError(f"{host} não usa conexão segura (https). Não entro com senha nele.")
    if accounts.about_money(address):
        raise ControlError(f"{host} é de banco ou pagamento: ali quem entra é o usuário.")
    with c.acting("login", f"entrar em {host}", site=host):
        used = False
        for _step in range(3):
            fields = _wait(lambda: _fields(root), 6.0) or []
            secret = [e for e in fields if e.password]
            if len(secret) > 1 or any(_NEW.search(e.name) for e in secret):
                raise ControlError("Esta página é de criar ou trocar a senha, não de entrar. Isso é com o usuário.")
            named = [e for e in fields if not e.password and e.editable and _USER.search(f"{e.name} {e.help} {e.automation_id}")
                     and not _address_bar(e)]
            aim = secret[0] if secret else named[0] if named else None
            if aim is None:
                break
            before = system._title(root), _page(c)[1]
            if not uia.filled(aim) and not _fill(c, root, aim):
                what = "a senha" if aim.password else "o usuário"
                raise ControlError(
                    f"O navegador não preencheu {what} de {host}: não há conta salva para este endereço, ou ele pediu a "
                    "confirmação do Windows. Peça ao usuário que entre uma vez no navegador do Piu (Ajustes, Contas do Piu) e "
                    "aceite salvar a senha.")
            _submit(c, root, aim)
            used = True

            def moved() -> bool:
                now = _fields(root)
                still = [e for e in now if e.password]
                return bool(now or not aim.password) and bool(still) != bool(aim.password) \
                    or (system._title(root), _page(c)[1]) != before and bool(still) != bool(aim.password)

            if not _wait(moved, 12.0) and aim.password:
                raise ControlError(f"{host} continuou na página de login. Não tentei de novo, para não bloquear a conta. Leia a "
                                   "página: a senha salva pode ter mudado, ou o site quer mais alguma coisa.")
            if aim.password:
                time.sleep(0.4)
                c.focus.settle(hwnd=root)
                return (f"Entrei em {host} com a conta salva. Página “{uia.shorten(system._title(root), 60)}”. Se ela pedir um "
                        "código, use o passo `code`.")
        c.focus.settle(hwnd=root)
        raise ControlError("Não achei os campos de login nesta página." if not used else
                           "O site pediu o usuário, mas não chegou à senha. Leia a página e veja o que ele quer.")


def _address_bar(element: uia.Element) -> bool:
    return bool(re.search(r"endere[cç]o|address|pesquis|search|busca", f"{element.name} {element.automation_id}", re.I))


# -------------------------------------------------------------------- códigos ----

_WORD = re.compile(r"c[oó]digo|code|\bpin\b|verifica|token|senha tempor[aá]ria|one.time|\botp\b|passcode|acesso", re.I)
_CODE = re.compile(r"(?<![\w/:.,-])(\d{4,8}|\d{3}[ -]\d{3}|(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{5,8})(?![\w/:-]|[.,]\d)")
_CLOCK = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)(?:\s*([AaPp])\.?[Mm]\.?)?")
_NOW = re.compile(r"\b(?:agora|just now|(?:h[aá] )?(?:[1-9]|1[0-5]) ?min(?:utos?|s)?(?: ago)?)\b", re.I)
FRESH = timedelta(minutes=15)


def find_code(text: str) -> str:
    """O código dentro de uma mensagem: o que está mais perto da palavra que o anuncia. Vazio se não há nenhum."""
    words = [m.start() for m in _WORD.finditer(text)]
    if not words:
        return ""
    options = []
    for m in _CODE.finditer(text):
        plain = re.sub(r"[ -]", "", m.group(1))
        if len(plain) == 4 and plain[:2] in ("19", "20"):
            continue  # um ano
        gap = min((m.start() - w if m.start() >= w else (w - m.end()) * 2) for w in words)
        options.append((gap, plain))
    best = min(options, default=None)
    return best[1] if best and best[0] < 160 else ""


def _recent(text: str, now: datetime) -> bool:
    """A mensagem é de agora? As caixas de entrada mostram a hora só no que é de hoje."""
    if _NOW.search(text):
        return True
    for hour, minute, half in _CLOCK.findall(text):
        hours = int(hour) % 12 + (12 if half.lower() == "p" else 0) if half else int(hour)
        sent = now.replace(hour=hours, minute=int(minute), second=0, microsecond=0)
        if -timedelta(minutes=3) <= now - sent <= FRESH:
            return True
    return False


def rows(found: list[uia.Element]) -> list[tuple[str, uia.Element]]:
    """As mensagens da caixa de entrada, uma por linha, de cima para baixo: o texto de cada uma e onde ela está.

    Cada linha leva só o que está dentro dela. Misturar vizinhas daria o código de um site a outro.
    """
    lines = [e for e in found if e.kind in ("row", "listitem") and 0 < e.rect[3] < 200 and e.rect[2] > 120]
    # As células de uma linha também se dizem linhas: fica só a que ocupa a largura toda.
    lines = [e for e in lines if not any(o.rect[2] > e.rect[2] and o.rect[1] <= e.center[1] <= o.rect[1] + o.rect[3]
                                         for o in lines)]
    out = []
    for line in sorted(lines, key=lambda e: e.rect[1]):
        x, y, w, h = line.rect
        inside = [e.name for e in found if e is not line and e.name and e.name not in line.name
                  and x <= e.center[0] <= x + w and y <= e.center[1] <= y + h and e.rect[3] <= h]
        out.append((" ".join([line.name, *inside]), line))
    return out


def from_inbox(lines: list[tuple[str, uia.Element]], site: str, now: datetime) -> tuple[str, uia.Element | None]:
    """(código, linha) da mensagem mais nova que fala do site em que o código vai ser usado. O de outro não sai daqui."""
    for text, line in lines:
        if site in uia.fold(text) and _WORD.search(text) and _recent(text, now):
            return find_code(_CLOCK.sub(" ", text)), line
    return "", None


def _from_notices(site: str, now: datetime) -> str:
    try:
        found = notices.recent()
    except notices.NoticesError:  # sem os avisos, ainda há o e-mail
        return ""
    for notice in found:
        text = f"{notice.title} {notice.body}"
        if now - notice.when <= FRESH and site in uia.fold(f"{notice.app} {text}") and (code := find_code(text)):
            return code
    return ""


def _from_mail(c, site: str, wait: float) -> str:
    """Abre o e-mail numa aba ao lado, acha a mensagem do site e volta. Só no navegador do Piu, que ninguém está vendo."""
    settings = load_settings()
    address = settings.accounts_mail if "://" in settings.accounts_mail else \
        accounts.MAILS.get(settings.accounts_mail, accounts.MAILS["gmail"])[1]
    login = c.target()
    before = system._title(login["hwnd"])
    c.open(address)
    root = c.target()["hwnd"]
    code = ""
    try:
        until = time.monotonic() + wait
        while not code and time.monotonic() < until:
            try:
                found = uia.elements(root)
            except uia.UiaError:
                found = []
            code, line = from_inbox(rows(found), site, datetime.now())
            if line is not None and not code:  # o resumo não traz o código: abre a mensagem
                if uia.press(line) is False:
                    hands.click(root, *line.center)
                code = _wait(lambda: find_code(c._page_text(root)), 6.0) or ""
                break
            if not code:
                time.sleep(1.5)
    finally:
        if system._title(root) != before or root != login["hwnd"]:
            c._combo(c._keyboard(root), win32_input.parse_combo("ctrl+w"))  # fecha a aba do e-mail
        _wait(lambda: system._title(login["hwnd"]) == before, 3.0)
        c.focus.settle(hwnd=login["hwnd"])
        c._hand = 0
    return code


def enter_code(c, into: str, wait: float = 60.0) -> str:
    """Põe no campo o código que o site acabou de mandar. A IA não fica sabendo qual é."""
    settings = load_settings()
    if not settings.accounts_codes:
        raise ControlError(CODES_OFF)
    root, address = _page(c)
    host, site = accounts.host_of(address), uia.fold(accounts.brand(address))
    if not site or not accounts.safe(address):
        raise ControlError("Só preencho código num site com endereço seguro (https).")
    if accounts.about_money(address):
        raise ControlError(f"{host} é de banco ou pagamento: ali quem põe o código é o usuário.")
    with c.acting("code", f"código de {host}", site=host):
        code = _from_notices(site, datetime.now())
        if not code and getattr(c, "accounts", False):
            code = _from_mail(c, site, wait)
        else:
            until = time.monotonic() + min(wait, 45.0)
            while not code and time.monotonic() < until:
                time.sleep(1.5)
                code = _from_notices(site, datetime.now())
        if not code:
            raise ControlError(f"Nenhum código de {site} chegou nos últimos 15 minutos. Veja se o site já o enviou, ou peça o "
                               "código ao usuário.")
        if into:
            c.type(code, into)
        else:
            fields = [e for e in _fields(root) if e.editable and not e.password and not _address_bar(e)]
            wanted = [e for e in fields if _WORD.search(f"{e.name} {e.help} {e.automation_id}")] or fields
            if not wanted:
                raise ControlError("O código chegou, mas não achei o campo dele. Repita com `into` e o nome do campo.")
            c.type(code, c.remember(wanted[0], root))
    return f"Código de {site} preenchido. Agora confirme no botão da página."
