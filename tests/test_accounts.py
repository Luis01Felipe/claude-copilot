"""Contas do Piu: o navegador que guarda as contas, entrar com a senha salva e preencher o código que chegou.

Usa um site de mentira, neste computador, e uma pasta de navegador descartável. Nenhuma conta de verdade entra aqui.

    .venv\\Scripts\\python.exe tests\\test_accounts.py
"""

from __future__ import annotations

import http.server
import json
import os
import secrets
import shutil
import sys
import tempfile
import threading
import time
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
TMP = Path(tempfile.mkdtemp(prefix="piu-contas-"))
os.environ["PIU_CONFIG"] = str(TMP / "config.json")  # nunca o config.json real
PROFILE, LOGS = str(TMP / "contas"), str(TMP / "logs")
os.makedirs(LOGS)

from piu import accounts, desk_worker, hands, notices, server, signin, uia, win32_input  # noqa: E402
from piu import steps as steps_mod  # noqa: E402
from piu.config import load_settings  # noqa: E402
from piu.control import ControlError  # noqa: E402

results: list[tuple[str, bool]] = []
USER, PASSWORD, CODE, OTHER = "piu.teste", secrets.token_urlsafe(9), "482913", "111222"


def check(name: str, ok: bool, detail: object = "") -> bool:
    results.append((name, bool(ok)))
    text = " / ".join(str(detail).splitlines())
    print(f"{'ok   ' if ok else 'FALHA'} {name}{f' - {text}' if detail and not ok else ''}", flush=True)
    return bool(ok)


def settings(**more) -> None:
    data = {"accounts_folder": PROFILE, "log_dir": LOGS, "accounts_login": True, "accounts_codes": True,
            "hotkey_pause_claude": "", "hotkey_toggle_gestures": "", **more}
    (TMP / "config.json").write_text(json.dumps(data), encoding="utf-8")


# --------------------------------------------------------------- sem navegador ----
def words() -> None:
    check("endereço seguro: https e o próprio computador", accounts.safe("https://a.com/x") and
          accounts.safe("http://localhost:80/") and not accounts.safe("http://a.com"))
    money = ["https://www.itau.com.br/", "https://banco.bradesco/", "https://www.paypal.com/signin", "https://app.nubank.com.br",
             "https://www2.bancobrasil.com.br", "https://bb.com.br"]
    check("banco e pagamento ficam com o usuário", all(accounts.about_money(a) for a in money), money)
    plain = ["https://github.com/login", "https://accounts.google.com/", "https://web.whatsapp.com", "https://bbc.com",
             "https://international.example.com"]
    check("os outros sites, não", not any(accounts.about_money(a) for a in plain), [accounts.about_money(a) for a in plain])
    names = {"https://accounts.google.com/x": "google", "https://www.loja.com.br/": "loja", "https://github.com": "github",
             "http://192.168.0.1/": ""}
    check("o nome do site sai do endereço", {a: accounts.brand(a) for a in names} == names, {a: accounts.brand(a) for a in names})

    codes = {"Seu código é 482913. Não compartilhe": "482913", "123-456 is your verification code": "123456",
             "Código de acesso: K7PQ2X": "K7PQ2X", "Pedido 99887766 enviado": "", "Seu código de 2026 expirou": "",
             "Use 7719 como código. Válido até 31/12/2026, 10:45": "7719", "Compra de R$ 482,90. Código de rastreio AB": ""}
    got = {text: signin.find_code(text) for text in codes}
    check("acha o código, e não outros números", got == codes, got)
    now = datetime(2026, 12, 23, 10, 40)
    ages = {"10:31": True, "10:20": False, "10:42": True, "11:30": False, "10:35 AM": True, "10:35 PM": False,
            "há 3 min": True, "há 40 min": False, "agora": True, "22 de dez.": False}
    got = {text: signin._recent(text, now) for text in ages}
    check("só vale mensagem dos últimos 15 minutos", got == ages, got)

    def line(top: int, name: str, kind: str = "row", left: int = 0, width: int = 900) -> uia.Element:
        return uia.Element(kind, "linha", name, "", (left, top, width, 30))

    whole = [line(0, "Banco Outro, Seu código é 111222, 10:39"), line(30, "Loja Teste, Seu código é 482913, 10:38")]
    check("caixa de entrada: a mensagem do site, não a de cima",
          signin.from_inbox(signin.rows(whole), "loja", now)[0] == CODE, signin.rows(whole))
    parts = []
    for top, words_ in ((0, ("Banco Outro", "Seu código é 111222", "10:39")), (30, ("Loja Teste", "Use 482913 como código", "10:38"))):
        parts.append(line(top, ""))
        parts += [line(top, text, "row" if i else "text", i * 300, 300) for i, text in enumerate(words_)]
    check("caixa de entrada em pedaços: cada linha com o que é dela",
          signin.from_inbox(signin.rows(parts), "loja", now)[0] == CODE and len(signin.rows(parts)) == 2, signin.rows(parts))
    check("sem mensagem do site, nenhum código", signin.from_inbox(signin.rows(whole), "github", now) == ("", None))

    real = notices.recent
    try:
        notices.recent = lambda: [notices.Notice(1, "Mensagens", "Outro", f"Seu código é {OTHER}", now),
                                  notices.Notice(2, "E-mail", "Loja Teste", f"Seu código é {CODE}", now - timedelta(minutes=2)),
                                  notices.Notice(3, "E-mail", "Velha", "Seu código é 999999", now - timedelta(hours=2))]
        check("código por aviso do Windows: só o do site, e recente",
              (signin._from_notices("loja", now), signin._from_notices("velha", now)) == (CODE, ""))

        def refused() -> None:
            raise notices.NoticesError("x")
        notices.recent = refused
        check("sem permissão para os avisos, segue pelo e-mail", signin._from_notices("loja", now) == "")
    finally:
        notices.recent = real

    step = steps_mod.Step.model_validate
    check("os passos novos são aceitos, com outros nomes também",
          [step({"do": name}).do for name in ("login", "sign_in", "code", "otp")] == ["login", "login", "code", "code"])
    check("“contas” é um lugar", [steps_mod.place(w) for w in ("contas", "Contas do Piu", "minhas contas")] == ["contas"] * 3)
    site = [{"do": "open", "target": "https://exemplo.com"}, {"do": "read"}]
    check("abrir um site nas contas pede aprovação; numa tela limpa, não",
          not steps_mod.harmless(site, "contas") and steps_mod.harmless(site, "pesquisa"))
    text = steps_mod.describe_all([{"do": "login"}, {"do": "code", "into": "Código"}], where="contas")
    check("a aprovação diz que são as contas do usuário", "com as suas contas" in text and "conta salva" in text, text)

    class Elsewhere:
        def __init__(self) -> None:
            self.control = server.control.Control(None, lambda: 1, lambda: None, lambda: 0)
    try:
        Elsewhere().control.sign_in()
        said = ""
    except ControlError as exc:
        said = str(exc)
    check("fora das contas, `login` ensina onde usar", 'where="contas"' in said, said)


def reserve() -> None:
    folder = str(TMP / "reserva")
    os.makedirs(folder)
    check("a primeira reserva vale, a segunda não", accounts.claim(folder) and not accounts.claim(folder))
    accounts.release(folder)
    check("solta, pode de novo", accounts.claim(folder))
    path = Path(folder, "piu.json")
    path.write_text(json.dumps({"pid": os.getpid(), "since": 1.0}), encoding="utf-8")
    check("reserva de um processo que já morreu não prende", accounts._owner(folder) == 0 and accounts.claim(folder))
    odd = TMP / "outra"
    odd.mkdir()
    (odd / "importante.txt").write_text("x", encoding="utf-8")
    mine = load_settings()
    mine.accounts_folder = str(odd)
    try:
        accounts.erase(mine)
    except accounts.AccountsError:
        pass
    check("apagar as contas não apaga uma pasta que não é do navegador", (odd / "importante.txt").exists())


# ------------------------------------------------------------- o site de mentira ----
STYLE = "<style>body{font:16px sans-serif;margin:50px}label{display:block;margin:16px}table{width:100%}</style>"
BOTH = ("<form method=post action=/entrar><label>Usuário <input name=u autocomplete=username></label><label>Senha <input "
        "type=password name=p autocomplete=current-password></label><button>Entrar</button></form>")
FIRST = ("<form method=post action=/passo2><label>E-mail ou usuário <input name=u autocomplete=username></label>"
         "<button>Avançar</button></form>")
CREATE = ("<form><label>Nova senha <input type=password autocomplete=new-password></label><label>Confirme a senha <input "
          "type=password autocomplete=new-password></label><button>Entrar</button></form>")
sent: list[tuple[str, str]] = []
typed: list[str] = []


class Site(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:
        pass

    def page(self, body: str, cookie: bool = False) -> None:
        data = f"<!doctype html><meta charset=utf-8>{STYLE}{body}".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        if cookie:
            self.send_header("Set-Cookie", "sessao=1; Max-Age=86400; Path=/")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        inside = "sessao=1" in (self.headers.get("Cookie") or "")
        now = datetime.now().strftime("%H:%M")
        self.page({
            "/login": f"<title>Entrar</title><h1>Loja Teste</h1>{BOTH}",
            "/etapas": f"<title>Entrar</title><h1>Loja Teste</h1>{FIRST}",
            "/criar": f"<title>Criar conta</title><h1>Loja Teste</h1>{CREATE}",
            "/sessao": f"<title>Sessão</title><h1>Loja Teste</h1><p>{'conta aberta' if inside else 'sem conta'}</p>",
            "/correio": f"<title>Entrada</title><h1>Caixa de entrada</h1><table role=grid><tr role=row aria-label='Banco Outro, Seu "
                        f"código é {OTHER}, {now}'><td>Banco Outro</td></tr><tr role=row aria-label='Localhost Loja, Seu código "
                        f"de verificação é {CODE}, {now}'><td>Localhost Loja</td></tr></table>",
        }.get(self.path, "<title>x</title>x"))

    def do_POST(self) -> None:
        data = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        if self.path == "/passo2":
            self.page(f"<title>Senha</title><h1>Loja Teste</h1>{BOTH}")
        elif self.path == "/codigo":
            typed.append(data.get("c", [""])[0])
            self.page("<title>Dentro</title><h1>Bem-vindo à loja</h1>")
        else:
            sent.append((data.get("u", [""])[0], data.get("p", [""])[0]))
            if sent[-1][1] != Site.password:
                self.page(f"<title>Entrar</title><h1>Loja Teste</h1><p>Senha incorreta</p>{BOTH}")
            else:
                self.page("<title>Código</title><h1>Mandamos um código por e-mail</h1><form method=post action=/codigo><label>Código "
                          "de verificação <input name=c autocomplete=one-time-code></label><button>Confirmar</button></form>", True)


Site.password = PASSWORD


class _Silent:
    def __call__(self, *_args, **_more):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> bool:
        return False


def visit(site: str) -> bool:
    """O que o usuário faz uma vez: abre o navegador do Piu, entra e aceita salvar a senha."""
    os.makedirs(PROFILE)
    user = desk_worker.Desk(_Silent(), lambda: 1568, PROFILE, own=True)
    todo = [{"do": "open", "target": f"{site}/login"}, {"do": "wait_for", "text": "Loja Teste", "timeout": 30},
            {"do": "type", "into": "Usuário", "text": USER}]
    user.run([steps_mod.Step.model_validate(s) for s in todo], lambda: None)
    root = user.windows()[0]["hwnd"]
    field = next(e for e in uia.elements(root, {50004}) if e.password)
    check("campo vazio não conta como preenchido", not uia.filled(field))
    where = hands.click(root, *field.center)
    time.sleep(0.2)
    hands.write(where, PASSWORD)
    time.sleep(0.3)
    check("campo de senha preenchido, sem ler o que há nele", uia.filled(field) and uia.text_of(field) is None)
    uia.press(next(e for e in uia.elements(root, {50000}) if e.name == "Entrar"))
    until, saved = time.monotonic() + 15, False
    while not saved and time.monotonic() < until:
        time.sleep(0.2)
        for window in user.windows():
            for button in uia.elements(window["hwnd"], {50000}):
                if button.name in ("Salvar", "Save", "Salvar senha") and not saved:
                    time.sleep(0.8)  # o navegador ignora o clique dado logo que o aviso aparece
                    uia.press(button)
                    saved = True
    time.sleep(1.0)
    return user.leave(10.0) and saved


def run(*steps: dict, where: str = "contas", **more) -> str:
    try:
        out = server.run_steps([steps_mod.Step.model_validate(s) for s in steps], where=where, **more)
    except Exception as exc:
        return f"ERRO {type(exc).__name__}: {exc}"
    return "\n".join(p.text for p in out if p.type == "text")


def whole_story() -> None:
    http_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=http_server.serve_forever, daemon=True).start()
    site = f"http://localhost:{http_server.server_port}"
    settings(accounts_mail=f"{site}/correio")
    said = run({"do": "open", "target": f"{site}/login"})
    check("sem conta nenhuma, explica o que o usuário faz", "Contas do Piu" in said and said.startswith("ERRO"), said)
    if not check("o navegador guarda a senha e fecha", visit(site)):
        return
    check("depois disso as contas estão prontas", accounts.ready(PROFILE) and not accounts.in_use(PROFILE))

    sent.clear()
    said = run({"do": "open", "target": f"{site}/sessao"}, {"do": "wait_for", "text": "conta aberta"},
               {"do": "open", "target": f"{site}/login"}, {"do": "login"})
    check("a sessão em que o usuário entrou continua aberta", "“conta aberta” apareceu" in said, said)
    check("entra com a senha salva, numa tentativa", sent == [(USER, PASSWORD)] and "Entrei em localhost" in said, said)
    check("outra conversa não usa as contas ao mesmo tempo", not accounts.claim(PROFILE))
    try:
        accounts.open_for_user(load_settings())
        busy = ""
    except accounts.AccountsError as exc:
        busy = str(exc)
    check("com a IA nelas, não abre para o usuário", "A IA está usando" in busy, busy)

    said = run({"do": "code"}, {"do": "click", "on": "botão Confirmar"}, {"do": "wait_for", "text": "Bem-vindo à loja"})
    check("preenche o código que veio por e-mail", typed == [CODE], (said, [len(t) for t in typed]))
    check("a IA não vê o código", CODE not in said and OTHER not in said, said)

    sent.clear()
    said = run({"do": "open", "target": f"{site}/etapas"}, {"do": "login"})
    check("entra também quando o usuário e a senha vêm em páginas separadas", sent == [(USER, PASSWORD)], said)
    said = run({"do": "open", "target": f"{site}/criar"}, {"do": "login"})
    check("não mexe em página de criar senha", "criar ou trocar a senha" in said, said)

    sent.clear()
    Site.password = "outra"
    said = run({"do": "open", "target": f"{site}/login"}, {"do": "login"})
    Site.password = PASSWORD
    check("senha recusada: uma tentativa só, e avisa", len(sent) == 1 and "Não tentei de novo" in said, (len(sent), said))

    sent.clear()
    said = run({"do": "open", "target": f"{site.replace('localhost', '127.0.0.1')}/login"}, {"do": "login"})
    check("em outro endereço, a senha não sai", not sent and "não há conta salva" in said, said)

    settings(accounts_login=False, accounts_codes=False)
    off = run({"do": "open", "target": f"{site}/login"}, {"do": "login"}), run({"do": "code"})
    check("desligado, não entra nem preenche código", "Entrar sozinho" in off[0] and "Preencher códigos" in off[1] and not sent, off)
    server.rt().desks.close()
    check("ao fechar, solta o navegador e guarda as contas",
          accounts.ready(PROFILE) and not accounts.in_use(PROFILE) and accounts._owner(PROFILE) == 0)
    logs = "".join(p.read_text(encoding="utf-8", errors="replace") for p in Path(LOGS).rglob("*") if p.is_file())
    check("nem a senha nem o código ficam nos registros", PASSWORD not in logs and CODE not in logs)
    accounts.erase(load_settings())
    check("apagar as contas apaga a pasta", not os.path.exists(PROFILE))


def main() -> None:
    win32_input.enable_dpi_awareness()
    settings()
    try:
        words()
        reserve()
        whole_story()
    finally:
        if server._rt is not None:
            server.rt().desks.close()
        time.sleep(0.5)
        shutil.rmtree(TMP, ignore_errors=True)
    passed = sum(ok for _name, ok in results)
    print(f"\n{passed}/{len(results)} verificações passaram", flush=True)
    os._exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
