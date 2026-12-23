"""Achar arquivos, programas e janelas pelo nome que a pessoa usa.

* Arquivos: o índice do Windows Search responde em centésimos de segundo; o que ele não cobre é procurado nas
  pastas, com prazo.
* Programas: a lista do menu Iniciar, o registro (App Paths) e o PATH, nessa ordem. Passar um nome solto
  direto ao Windows abre a pasta de mesmo nome quando ela existe, em vez do programa.
* Janelas: título e programa, sem acentos e fora de ordem, com preferência pelo monitor de quem pediu.
"""

from __future__ import annotations

import os
import re
import shutil
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .uia import fold


class FinderError(RuntimeError):
    pass


# ------------------------------------------------------------------ arquivos ----

# Pastas que só têm arquivos de programas: procurar nelas é lento e enche o resultado de lixo.
SKIP = {"appdata", "node_modules", ".git", ".venv", "venv", "__pycache__", "$recycle.bin", "windows",
        "program files", "program files (x86)", "programdata", "site-packages", ".cache", ".gradle", ".m2", ".nuget",
        "system volume information", "dist-packages", ".tox", ".mypy_cache", ".ruff_cache"}
KINDS = {
    "documento": ("doc", "docx", "odt", "rtf", "txt", "md", "pdf"), "pdf": ("pdf",),
    "planilha": ("xls", "xlsx", "xlsm", "csv", "ods"), "apresentacao": ("ppt", "pptx", "odp"),
    "imagem": ("png", "jpg", "jpeg", "gif", "webp", "bmp", "heic", "svg", "tif", "tiff"),
    "video": ("mp4", "mkv", "mov", "avi", "webm", "wmv"), "audio": ("mp3", "wav", "m4a", "ogg", "flac", "opus"),
    "compactado": ("zip", "rar", "7z", "tar", "gz"),
    "codigo": ("py", "js", "ts", "tsx", "jsx", "java", "cs", "go", "rs", "php", "rb", "sql", "html", "css", "json",
               "yaml", "yml", "ps1", "sh", "bat"),
}


@dataclass
class Found:
    path: str
    size: int
    modified: float
    folder: bool = False


def known_folders() -> dict[str, str]:
    """As pastas do usuário onde elas estão de verdade: Documentos e Área de Trabalho podem estar no OneDrive."""
    names = {"desktop": "Desktop", "documentos": "Personal", "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
             "imagens": "My Pictures", "videos": "My Video", "musicas": "My Music"}
    found = {"usuario": os.path.expanduser("~")}
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
            for label, value in names.items():
                try:
                    found[label] = os.path.expandvars(winreg.QueryValueEx(key, value)[0])
                except OSError:
                    pass
    except OSError:
        pass
    for label, default in (("desktop", "Desktop"), ("documentos", "Documents"), ("downloads", "Downloads")):
        found.setdefault(label, os.path.join(found["usuario"], default))
    return found


_FOLDER_WORDS = {"area de trabalho": "desktop", "documents": "documentos", "meus documentos": "documentos",
                 "download": "downloads", "fotos": "imagens", "pictures": "imagens", "home": "usuario",
                 "pasta do usuario": "usuario", "music": "musicas", "videos": "videos"}


def resolve_folder(folder: str) -> str:
    """"Downloads", "área de trabalho" ou um caminho -> o caminho real da pasta."""
    text = os.path.expandvars(os.path.expanduser(folder.strip().strip('"')))
    if os.path.isdir(text) and (os.path.isabs(text)):
        return os.path.abspath(text)
    folders = known_folders()
    name = fold(folder)
    name = _FOLDER_WORDS.get(name, name)
    if name in folders:
        return folders[name]
    inside = os.path.join(folders["usuario"], text)
    if os.path.isdir(inside):
        return os.path.abspath(inside)
    raise FinderError(f"A pasta {folder!r} não existe. Use um caminho completo ou: {', '.join(folders)}.")


_KIND_WORDS = {"imagen": "imagem", "foto": "imagem", "image": "imagem", "apresentacoe": "apresentacao",
               "slide": "apresentacao", "powerpoint": "apresentacao", "excel": "planilha", "word": "documento",
               "document": "documento", "musica": "audio", "zipado": "compactado"}


def _extensions(kind: str) -> tuple[str, ...]:
    if not kind:
        return ()
    key = fold(kind).rstrip("s")
    key = _KIND_WORDS.get(key, key)
    if key in KINDS:
        return KINDS[key]
    found = tuple(part.lstrip(".").lower() for part in re.split(r"[\s,;]+", kind) if part.strip("."))
    if all(re.fullmatch(r"[a-z0-9]{1,8}", ext) for ext in found):
        return found
    raise FinderError(f"Tipo {kind!r} desconhecido. Use uma extensão (\"pdf\", \"xlsx, csv\") ou: {', '.join(KINDS)}.")


def _words(query: str) -> list[str]:
    return [w for w in re.split(r"[\s*?\"]+", query.strip()) if w]


def index_sql(query: str, scope: str, extensions: tuple[str, ...], content: str, limit: int) -> str:
    """A consulta ao índice do Windows. Os nomes entram com e sem acento, porque o LIKE diferencia."""
    def quoted(text: str) -> str:
        text = text.replace("'", "''")
        return re.sub(r"([%_\[])", r"[\1]", text)

    where = []
    for word in _words(query):
        forms = list(dict.fromkeys([word, fold(word)]))
        where.append("(" + " OR ".join(f"System.FileName LIKE '%{quoted(f)}%'" for f in forms) + ")")
    if extensions:
        where.append("(" + " OR ".join(f"System.FileExtension = '.{ext}'" for ext in extensions) + ")")
    if content:
        plain = re.sub(r"[\"']", " ", content)
        where.append(f"CONTAINS(System.Search.Contents, '\"{' '.join(plain.split())}\"')")
    where.append("scope = 'file:" + scope.replace("\\", "/").replace("'", "''") + "'")
    # ItemUrl, e não ItemPathDisplay: este vem traduzido ("C:\\Usuários\\…") e não serve para abrir o arquivo.
    return (f"SELECT TOP {limit} System.ItemUrl "
            f"FROM SystemIndex WHERE {' AND '.join(where)} ORDER BY System.DateModified DESC")


def url_path(url: str) -> str:
    """"file:C:/Users/x/a.pdf" -> "C:\\Users\\x\\a.pdf". Vazio para o que não é arquivo (e-mails, por exemplo)."""
    match = re.match(r"^file:/{0,3}(.+)$", url, re.I)
    return os.path.normpath(match.group(1)) if match else ""


def _index(query: str, scope: str, extensions: tuple[str, ...], content: str, limit: int) -> list[Found]:
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    connection = None
    try:
        connection = win32com.client.Dispatch("ADODB.Connection")
        connection.CommandTimeout = 6
        connection.Open("Provider=Search.CollatorDSO;Extended Properties='Application=Windows';")
        records = connection.Execute(index_sql(query, scope, extensions, content, limit))[0]
        rows = []
        while not records.EOF:
            path = url_path(str(records.Fields(0).Value or ""))
            if path:
                rows.append(path)
            records.MoveNext()
        records.Close()
        records = None
    finally:
        if connection is not None:
            try:
                connection.Close()
            except Exception:
                pass
        connection = None
        pythoncom.CoUninitialize()
    return [item for item in map(_stat, rows) if item]


def _stat(path: str) -> Found | None:
    try:
        info = os.stat(path)
    except OSError:
        return None  # o índice ainda lista um arquivo que já foi apagado
    return Found(path, info.st_size, info.st_mtime, os.path.isdir(path))


def _walk(query: str, scope: str, extensions: tuple[str, ...], limit: int, seconds: float) -> tuple[list[Found], bool]:
    """Procura nas pastas, das mais rasas para as mais fundas. Devolve também se o prazo acabou antes do fim."""
    words = [fold(w) for w in _words(query)]
    until = time.monotonic() + seconds
    pending, found = [scope], []
    while pending:
        level, pending = pending, []
        for folder in level:
            if time.monotonic() > until:
                return found, True
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        try:
                            is_dir = entry.is_dir(follow_symlinks=False)
                        except OSError:
                            continue
                        name = fold(entry.name)
                        if is_dir and name not in SKIP and not entry.name.startswith("$"):
                            pending.append(entry.path)
                        if words and not all(w in name for w in words):
                            continue
                        if extensions and (is_dir or name.rsplit(".", 1)[-1] not in extensions):
                            continue
                        item = _stat(entry.path)
                        if item:
                            found.append(item)
                        if len(found) >= limit * 4:
                            return found, False
            except OSError:
                continue
    return found, False


def search_files(query: str = "", folder: str = "", kind: str = "", content: str = "", limit: int = 20,
                 seconds: float = 4.0) -> tuple[list[Found], str]:
    """Os arquivos que combinam, dos mais recentes para os mais antigos, e uma nota sobre a busca."""
    if not (query.strip() or kind.strip() or content.strip()):
        raise FinderError("Diga parte do nome, o tipo ou o conteúdo do arquivo.")
    scope = resolve_folder(folder) if folder.strip() else known_folders()["usuario"]
    extensions = _extensions(kind)
    note = ""
    try:
        found = _index(query, scope, extensions, content, limit * 3)
    except Exception as exc:  # serviço do Windows Search desligado, ou a consulta não coube no índice
        found = []
        note = f"O índice do Windows não respondeu ({type(exc).__name__})."
        if content:
            raise FinderError(note + " Sem ele não dá para procurar pelo conteúdo: use `Select-String` ou `rg` "
                                     "numa pasta menor.") from exc
    if not content and len(found) < 3:  # poucas respostas: a pasta pode estar fora do índice
        walked, late = _walk(query, scope, extensions, limit, seconds)
        found += walked
        if late:
            note = (note + f" Procurei nas pastas por {seconds:.0f} s, sem chegar ao fim: diga uma `folder` mais "
                           "específica para ir mais fundo.").strip()
    unique: dict[str, Found] = {}
    for item in found:
        unique.setdefault(os.path.normcase(item.path), item)

    def noise(item: Found) -> bool:
        parts = {fold(p) for p in Path(item.path).parts[:-1]}
        return bool(parts & SKIP) and not any(fold(p) in SKIP for p in Path(scope).parts)

    ranked = sorted(unique.values(), key=lambda item: (noise(item), -item.modified))
    return ranked[:limit], note


def describe_file(item: Found) -> str:
    when = datetime.fromtimestamp(item.modified).strftime("%d/%m/%Y %H:%M")
    if item.folder:
        return f"{item.path}  [pasta] {when}"
    size = item.size
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            break
        size /= 1024
    amount = f"{size:.0f} {unit}" if unit in ("B", "KB") else f"{size:.1f} {unit}".replace(".", ",")
    return f"{item.path}  {amount}  {when}"


# ----------------------------------------------------------------- programas ----

ALIASES = {
    "bloco de notas": "notepad", "notepad": "notepad", "calculadora": "calc", "calculator": "calc",
    "explorador de arquivos": "explorer", "explorador": "explorer", "explorer": "explorer",
    "gerenciador de tarefas": "taskmgr", "task manager": "taskmgr", "configuracoes": "ms-settings:",
    "configuracoes do windows": "ms-settings:", "painel de controle": "control", "prompt de comando": "cmd",
    "paint": "mspaint", "ferramenta de captura": "ms-screenclip:", "loja": "ms-windows-store:",
}


@dataclass(frozen=True)
class App:
    name: str
    target: str  # caminho, URI ou shell:AppsFolder\<id>


_apps: tuple[float, list[App]] = (0.0, [])
_apps_lock = threading.Lock()


def installed_apps(max_age: float = 600.0) -> list[App]:
    """Os programas do menu Iniciar, inclusive os da Microsoft Store."""
    global _apps
    with _apps_lock:
        when, listed = _apps
        if listed and time.monotonic() - when < max_age:
            return listed
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        listed = []
        try:
            folder = win32com.client.Dispatch("Shell.Application").NameSpace("shell:AppsFolder")
            items = folder.Items() if folder else []
            for item in items:
                name, path = str(item.Name or ""), str(item.Path or "")
                if name and path:
                    listed.append(App(name, path if re.match(r"^[a-z][\w+.-]+://", path, re.I)
                                      else f"shell:AppsFolder\\{path}"))
            item = items = folder = None
        except Exception:
            pass
        finally:
            pythoncom.CoUninitialize()
        _apps = (time.monotonic(), listed)
        return listed


def _app_path(name: str) -> str:
    """O caminho que o programa registrou no Windows (App Paths): é assim que "chrome" abre no Win+R."""
    import winreg

    exe = name if name.lower().endswith(".exe") else name + ".exe"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{exe}") as key:
                path = os.path.expandvars(str(winreg.QueryValue(key, None) or "")).strip('"')
                if path and os.path.isfile(path):
                    return path
        except OSError:
            continue
    return ""


def is_direct(target: str) -> bool:
    """O alvo já diz exatamente o que abrir: caminho, URL ou URI do Windows."""
    text = target.strip().strip('"')
    if re.match(r"^(https?|file|mailto|tel|ms-[\w-]+|shell|steam|spotify|vscode|slack|whatsapp)[:]", text, re.I):
        return True
    if re.match(r"^www\.", text, re.I):
        return True
    text = os.path.expandvars(os.path.expanduser(text))
    return os.path.isabs(text) or text.startswith(("\\\\", ".\\", "./"))


def _rank_app(app: App, wanted: str) -> float:
    name = fold(app.name)
    if name == wanted:
        return 1.0
    if re.search(rf"^{re.escape(wanted)}\b", name):
        return 0.9 - min(0.2, (len(name) - len(wanted)) / 100)
    if re.search(rf"\b{re.escape(wanted)}\b", name):
        return 0.75 - min(0.2, (len(name) - len(wanted)) / 100)
    if name.replace(" ", "") == wanted.replace(" ", ""):
        return 0.95
    words = wanted.split()
    if len(words) > 1 and all(any(part.startswith(w) for part in name.split()) for w in words):
        return 0.7
    if len(wanted) >= 4 and wanted.replace(" ", "") in name.replace(" ", ""):
        return 0.5
    return 0.0


# Atalhos que acompanham os programas e quase nunca são o que se quer abrir.
_SIDE = re.compile(r"\b(uninstall|desinstalar|remover|help|ajuda|readme|manual|documentation|website|site)\b")


def rank_apps(query: str, apps: list[App], limit: int = 8) -> list[tuple[float, App]]:
    wanted = fold(re.sub(r"\.exe$", "", query.strip(), flags=re.I))
    scored = [(_rank_app(app, wanted) * (0.4 if _SIDE.search(fold(app.name)) and not _SIDE.search(wanted) else 1), app)
              for app in apps]
    return sorted((item for item in scored if item[0] >= 0.3), key=lambda item: (-item[0], len(item[1].name)))[:limit]


def resolve_app(name: str) -> App:
    """O programa que a pessoa chamou por este nome. Erro com as opções parecidas quando não há um claro."""
    wanted = fold(re.sub(r"\.exe$", "", name.strip().strip('"'), flags=re.I))
    if not wanted:
        raise FinderError("Diga o nome do programa.")
    if name.strip().lower().endswith(".lnk"):
        return App(name, name)
    alias = ALIASES.get(wanted)
    if alias and ":" in alias:
        return App(name, alias)
    ranked = rank_apps(name, installed_apps())
    if ranked and ranked[0][0] >= 0.95:
        return ranked[0][1]
    exe = alias or wanted
    if re.fullmatch(r"[\w.+-]+", exe):
        path = _app_path(exe) or shutil.which(exe) or ""
        if path and os.path.isfile(path):
            return App(name, path)
    if ranked and ranked[0][0] >= 0.5 and (len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= 0.05):
        return ranked[0][1]
    if ranked:
        options = ", ".join(f"“{app.name}”" for _score, app in ranked[:6])
        raise FinderError(f"Há mais de um programa parecido com {name!r}: {options}. Repita com o nome exato.")
    raise FinderError(f"Não achei nenhum programa chamado {name!r} no menu Iniciar, no registro nem no PATH. Pode não "
                      "estar instalado: confira com `winget list` ou procure o executável com `file_search`.")


# Serviços que muita gente chama de "programa", mas usa no navegador. Só valem quando o programa não está instalado.
_SITES = {
    "WhatsApp": "https://web.whatsapp.com", "Telegram": "https://web.telegram.org", "Gmail": "https://mail.google.com",
    "Google Chat": "https://chat.google.com", "Google Agenda": "https://calendar.google.com",
    "Google Drive": "https://drive.google.com", "Google Meet": "https://meet.google.com",
    "Outlook": "https://outlook.live.com/mail/", "Teams": "https://teams.microsoft.com", "Slack": "https://app.slack.com",
    "Discord": "https://discord.com/app", "Messenger": "https://www.messenger.com", "Instagram": "https://www.instagram.com",
    "Facebook": "https://www.facebook.com", "LinkedIn": "https://www.linkedin.com", "YouTube": "https://www.youtube.com",
    "YouTube Music": "https://music.youtube.com", "Spotify": "https://open.spotify.com", "Notion": "https://www.notion.so",
    "Trello": "https://trello.com", "ChatGPT": "https://chatgpt.com", "Claude": "https://claude.ai", "GitHub": "https://github.com",
}
_SITE_NAMES = {"zap": "WhatsApp", "whats": "WhatsApp", "wpp": "WhatsApp", "email": "Gmail", "e mail": "Gmail",
               "google calendar": "Google Agenda", "agenda do google": "Google Agenda", "microsoft teams": "Teams",
               "insta": "Instagram", "meet": "Google Meet", "drive": "Google Drive"}


def site_of(name: str) -> tuple[str, str] | None:
    """O serviço da web que a pessoa chamou por este nome: (nome, endereço)."""
    wanted = re.sub(r"\s+(web|no navegador)$", "", re.sub(r"[-_]+", " ", fold(name.strip().strip('"'))))
    for title, address in _SITES.items():
        if wanted == fold(title) or _SITE_NAMES.get(wanted) == title:
            return title, address
    return None


def exe_of(app: App) -> str:
    """O executável de um programa do menu Iniciar. Vazio para os da Microsoft Store, que não têm um."""
    target = app.target
    if target.lower().endswith((".exe", ".com")) and os.path.isfile(target):
        return target
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    try:
        if target.lower().endswith(".lnk"):
            path = str(win32com.client.Dispatch("WScript.Shell").CreateShortcut(target).TargetPath or "")
        else:
            wanted = target.split("AppsFolder\\", 1)[-1]
            folder = win32com.client.Dispatch("Shell.Application").NameSpace("shell:AppsFolder")
            item = folder.ParseName(wanted) if folder else None
            path = str(item.ExtendedProperty("System.Link.TargetParsingPath") or "") if item else ""
    except Exception:
        path = ""
    return path if path.lower().endswith((".exe", ".com")) and os.path.isfile(path) else ""


def exe_for(document: str) -> str:
    """O executável que abre este arquivo por padrão. Vazio quando é um programa da Microsoft Store."""
    import ctypes

    size = ctypes.c_ulong(1024)
    found = ctypes.create_unicode_buffer(1024)
    failed = ctypes.windll.shlwapi.AssocQueryStringW(0, 2, os.path.splitext(document)[1], "open", found,
                                                     ctypes.byref(size))  # 2 = ASSOCSTR_EXECUTABLE
    path = "" if failed else found.value
    if "\\windowsapps\\" in path.lower() or os.path.basename(path).lower() in ("openwith.exe", "explorer.exe"):
        return ""
    return path if os.path.isfile(path) else ""


def is_console(path: str) -> bool:
    """O programa é de linha de comando? Lê o tipo no cabeçalho do executável."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0x3C)
            start = int.from_bytes(fh.read(4), "little")
            fh.seek(start)
            if fh.read(4) != b"PE\0\0":
                return False
            fh.seek(start + 24 + 68)  # cabeçalho opcional, campo Subsystem
            return int.from_bytes(fh.read(2), "little") == 3
    except OSError:
        return False


# ------------------------------------------------------------------- janelas ----


def score_window(window: dict, query: str, monitor_rect: dict | None = None) -> float:
    """O quanto uma janela combina com o que foi dito, de 0 a 1. ``monitor_rect``: a tela de quem pediu."""
    wanted = fold(query)
    title, process = fold(window["title"]), fold(re.sub(r"\.exe$", "", window["process"], flags=re.I))
    if not wanted:
        return 0.0
    bare = re.sub(r"\.exe$", "", wanted)
    if title == wanted:
        best = 1.0
    elif process == bare or title.endswith((f"- {bare}", f"— {bare}", f"| {bare}")):
        best = 0.92
    elif re.search(rf"\b{re.escape(wanted)}\b", title):
        best = 0.85
    elif len(wanted) >= 3 and wanted in title:
        best = 0.7
    elif len(bare) >= 3 and bare in process:
        best = 0.68
    else:
        said = re.findall(r"\w+", wanted)
        words = [w for i, w in enumerate(said) if len(w) > 2 or w.isdigit() or 0 < i == len(said) - 1]
        text = f"{title} {process}"
        whole = set(re.findall(r"\w+", text))
        hits = sum(1 for w in words if (w in text if len(w) > 2 else w in whole))
        best = 0.6 * hits / len(words) if words and hits * 2 > len(words) else 0.0
    if best and monitor_rect and on_monitor(window, monitor_rect):
        best += 0.05
    if best and window.get("minimized"):
        best -= 0.02
    return best


def on_monitor(window: dict, rect: dict) -> bool:
    x, y, w, h = window["rect"]
    cx, cy = x + w // 2, y + h // 2
    return rect["left"] <= cx < rect["left"] + rect["width"] and rect["top"] <= cy < rect["top"] + rect["height"]


def rank_windows(windows: list[dict], query: str, monitor_rect: dict | None = None) -> list[tuple[float, dict]]:
    """As janelas que combinam, da melhor para a pior. Empate: a que está mais à frente."""
    scored = [(score_window(w, query, monitor_rect), i, w) for i, w in enumerate(windows)]
    return [(s, w) for s, _i, w in sorted((x for x in scored if x[0] >= 0.3), key=lambda x: (-x[0], x[1]))]
