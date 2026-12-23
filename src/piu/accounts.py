"""As contas do Piu: um navegador só dele, em que o usuário entra uma vez e a IA trabalha depois.

As telas invisíveis comuns nascem com um navegador limpo, sem conta nenhuma. A tela ``contas`` usa este outro, com
uma pasta que fica no computador. O usuário o abre à vista, entra nos sites que quiser (ou importa as senhas) e o
fecha. Daí em diante a IA usa essas contas numa tela invisível, sem tocar nas janelas dele.

O Piu não lê, não copia e não decifra senha nenhuma: quem as guarda e as preenche é o próprio navegador, que só faz
isso no endereço em que cada uma foi salva. O navegador do dia a dia do usuário fica como está.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import psutil

from . import finder
from .config import PROJECT_ROOT, Settings

PLACE = "contas"
BROWSERS = ("chrome", "msedge", "brave", "vivaldi")
NAMES = {"chrome": "Chrome", "msedge": "Edge", "brave": "Brave", "vivaldi": "Vivaldi"}
# Onde cada navegador importa as senhas de outro.
IMPORT = {"chrome": "chrome://password-manager/settings", "msedge": "edge://settings/profiles/importBrowsingData",
          "brave": "brave://settings/importData", "vivaldi": "vivaldi://settings/importData"}
MAILS = {"gmail": ("Gmail", "https://mail.google.com/mail/u/0/"),
         "outlook": ("Outlook", "https://outlook.live.com/mail/0/")}
_CLAIM = "piu.json"  # qual processo do Piu está com o navegador
# Em banco e em pagamento, quem entra é sempre o usuário, com qualquer ajuste.
_MONEY = re.compile(
    r"(?:^|[.-])(?:\w*banco\w*|\w*bank\w*|bb|caixa|itau\w*|bradesco\w*|santander\w*|nubank|inter|sicredi|sicoob|c6\w*|btg\w*|xpi|"
    r"paypal|mercadopago|picpay|pagseguro|pagbank|stripe|wise|binance|coinbase|kraken|\w*bitcoin\w*)(?=[.-])", re.I)


class AccountsError(RuntimeError):
    """As contas do Piu não podem ser usadas agora."""


def folder(settings: Settings) -> str:
    """Fora da pasta de dados dos programas: o Windows mostra outra a quem é aberto pelo app do Claude."""
    return settings.accounts_folder or str(Path.home() / ".piu" / "contas")


def ready(where: str) -> bool:
    """O usuário já abriu este navegador alguma vez?"""
    return os.path.isdir(os.path.join(where, "Default"))


def browser() -> tuple[str, str]:
    """O navegador que o Piu usa: (nome do programa, caminho). O primeiro que houver no computador."""
    for name in BROWSERS:
        path = finder._app_path(name)
        if path:
            return name, path
    raise AccountsError("Não achei o Chrome, o Edge, o Brave nem o Vivaldi neste computador.")


def in_use(where: str) -> bool:
    """O navegador está aberto com esta pasta? Ele prende um arquivo dela enquanto roda."""
    lock = os.path.join(where, "lockfile")
    if not os.path.exists(lock):
        return False
    try:
        with open(lock, "r+b"):
            return False
    except OSError:
        return True


def _owner(where: str) -> int:
    """O processo do Piu que reservou o navegador, se ele ainda existe. 0 = ninguém."""
    try:
        with open(os.path.join(where, _CLAIM), encoding="utf-8") as fh:
            data = json.load(fh)
        if abs(psutil.Process(int(data["pid"])).create_time() - float(data["since"])) < 2:
            return int(data["pid"])
    except (OSError, ValueError, KeyError, TypeError, psutil.Error):
        pass
    return 0


def claim(where: str) -> bool:
    """Reserva o navegador para este processo. False = outra conversa, ou o usuário, está com ele."""
    if _owner(where) or in_use(where):
        return False
    with open(os.path.join(where, _CLAIM), "w", encoding="utf-8") as fh:
        json.dump({"pid": os.getpid(), "since": psutil.Process().create_time()}, fh)
    return True


def release(where: str) -> None:
    if _owner(where) in (0, os.getpid()):
        try:
            os.remove(os.path.join(where, _CLAIM))
        except OSError:
            pass


FLAGS = ("--no-first-run", "--no-default-browser-check", "--disable-sync", "--hide-crash-restore-bubble",
         "--disable-background-mode", "--disable-features=msImplicitSignin")


def open_for_user(settings: Settings, page: str = "") -> str:
    """Abre o navegador do Piu na tela do usuário, para ele entrar nas contas. Devolve o nome do navegador."""
    name, path = browser()
    where = folder(settings)
    if _owner(where):  # o navegador aceita uma janela só por pasta: esta abriria na tela invisível
        raise AccountsError("A IA está usando as contas agora. Espere ela terminar, ou feche a tela “contas”.")
    os.makedirs(where, exist_ok=True)
    address = IMPORT[name] if page == "import" else page or (PROJECT_ROOT / "src" / "piu" / "assets" / "contas.html").as_uri()
    subprocess.Popen([path, f"--user-data-dir={where}", *FLAGS, address], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    return NAMES[name]


def erase(settings: Settings) -> None:
    """Apaga o navegador do Piu, com as contas e as senhas que estão nele."""
    where = folder(settings)
    if in_use(where):
        raise AccountsError("O navegador do Piu está aberto. Feche-o antes de apagar.")
    if os.path.isdir(where) and not (ready(where) or os.path.exists(os.path.join(where, _CLAIM))):
        raise AccountsError(f"A pasta {where} não parece ser a do navegador do Piu. Não apaguei nada.")
    shutil.rmtree(where, ignore_errors=True)
    if ready(where):
        raise AccountsError("O Windows ainda está usando alguns arquivos. Tente de novo em alguns segundos.")


# ------------------------------------------------------------------ endereços ----


def host_of(address: str) -> str:
    return (urlsplit(address).hostname or "").lower()


def safe(address: str) -> bool:
    """O endereço protege o que se digita nele? No próprio computador, qualquer um serve."""
    parts = urlsplit(address)
    return parts.scheme == "https" or (parts.hostname or "") in ("localhost", "127.0.0.1", "::1")


def about_money(address: str) -> bool:
    return bool(_MONEY.search(host_of(address) + "."))


def brand(address: str) -> str:
    """O nome do site no endereço: "https://accounts.google.com/x" -> "google"."""
    labels = host_of(address).split(".")
    if labels and labels[-1].isdigit() or len(labels) == 1:
        return labels[0] if len(labels) == 1 else ""
    if len(labels) > 2 and len(labels[-1]) == 2 and labels[-2] in ("com", "co", "org", "net", "gov", "edu", "ind", "app"):
        labels = labels[:-1]
    return labels[-2] if len(labels) > 1 else ""
