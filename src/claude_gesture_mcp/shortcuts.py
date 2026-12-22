"""Atalhos do Windows para abrir o mascote como um aplicativo.

Três lugares: menu Iniciar ("menu"), área de trabalho ("desktop") e a pasta Inicializar
("startup"), que abre o mascote junto com o Windows, já minimizado. Os atalhos chamam o
``pythonw.exe`` do Python base (sem console) com o ``launch.py``; veja o módulo ``launch``.

Quem fixa o aplicativo na barra de tarefas ou no menu Iniciar ganha do Windows uma cópia do atalho,
que fica como estava no dia em que foi fixada. ``repair`` também conserta essas cópias: uma cópia
antiga abre um terminal por um instante antes do mascote.

O ícone dos atalhos é o mascote com a aparência escolhida (modelo, cor, olhos e acessório). Ele fica
na pasta de dados (``logs/icones``), com o nome tirado do próprio desenho: o Windows guarda os ícones
em cache pelo caminho, e um caminho novo é o que faz a barra de tarefas mostrar o desenho novo.

    python -m claude_gesture_mcp.shortcuts install [--no-desktop] [--startup]
    python -m claude_gesture_mcp.shortcuts repair
    python -m claude_gesture_mcp.shortcuts remove
    python -m claude_gesture_mcp.shortcuts status
"""

from __future__ import annotations

import ctypes
import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

from . import launch
from .config import PROJECT_ROOT, load_settings

APP_NAME = "Piu"
OLD_NAMES = ("Claude Copilot",)  # nomes anteriores do aplicativo: os atalhos com eles são trocados
DESCRIPTION = "Piu: mascote com chat, voz, gestos e controle do computador"
LAUNCHER = Path(launch.__file__).resolve()
ICON = Path(__file__).resolve().parent / "assets" / "gesto.ico"
ICON_FOLDER = "icones"  # dentro da pasta de dados: o ícone com a aparência escolhida
ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
MINIMIZED = "--minimized"
# CSIDL de cada lugar: Programs, DesktopDirectory, Startup (todos do usuário atual).
PLACES = {"menu": 0x0002, "desktop": 0x0010, "startup": 0x0007}
LABELS = {"menu": "menu Iniciar", "desktop": "área de trabalho", "startup": "abrir com o Windows",
          "pinned": "fixado na barra de tarefas"}
# Onde o Windows guarda as cópias dos atalhos fixados (barra de tarefas e menu Iniciar), dentro de %APPDATA%.
PINNED = Path("Microsoft") / "Internet Explorer" / "Quick Launch" / "User Pinned"

_CREATE = (
    "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:CGM_LINK);"
    "$s.TargetPath = $env:CGM_TARGET; $s.Arguments = $env:CGM_ARGS;"
    "$s.WorkingDirectory = $env:CGM_DIR; $s.IconLocation = $env:CGM_ICON;"
    "$s.Description = $env:CGM_DESC; $s.Save()"
)
_READ = (
    "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:CGM_LINK);"
    "[Console]::OutputEncoding = [Text.Encoding]::UTF8;"
    "@{target = $s.TargetPath; args = $s.Arguments; folder = $s.WorkingDirectory;"
    " icon = $s.IconLocation; description = $s.Description} | ConvertTo-Json -Compress"
)


_SET_ICON = (
    "$sh = New-Object -ComObject WScript.Shell;"
    "foreach ($link in ($env:CGM_LINKS -split [char]10)) {"
    " if ($link) { $s = $sh.CreateShortcut($link); $s.IconLocation = $env:CGM_ICON; $s.Save() } }"
)


_SCAN = (
    "[Console]::OutputEncoding = [Text.Encoding]::UTF8;"
    "$sh = New-Object -ComObject WScript.Shell;"
    "$found = @(Get-ChildItem -LiteralPath $env:CGM_DIR -Recurse -Filter *.lnk -ErrorAction SilentlyContinue |"
    " ForEach-Object { $s = $sh.CreateShortcut($_.FullName);"
    " @{path = $_.FullName; target = $s.TargetPath; args = $s.Arguments; folder = $s.WorkingDirectory} });"
    "ConvertTo-Json -Compress -InputObject $found"
)


class ShortcutError(RuntimeError):
    pass


def folder(place: str) -> Path:
    """Pasta do Windows onde fica o atalho de ``place``."""
    buffer = ctypes.create_unicode_buffer(520)
    if ctypes.windll.shell32.SHGetFolderPathW(None, PLACES[place], None, 0, buffer) != 0 or not buffer.value:
        raise ShortcutError(f"Não achei a pasta do Windows para {LABELS[place]}.")
    return Path(buffer.value)


def link_path(place: str, base: str | os.PathLike | None = None) -> Path:
    return (Path(base) if base is not None else folder(place)) / f"{APP_NAME}.lnk"


def exists(place: str, base: str | os.PathLike | None = None) -> bool:
    try:
        return link_path(place, base).is_file()
    except ShortcutError:
        return False


def launcher() -> Path:
    """O Python sem janela de console: o pythonw.exe do Python base, não o lançador do ambiente."""
    return Path(launch.windowless()[0])


def arguments(place: str) -> str:
    """Argumentos do atalho. O Python base roda o ``launch.py``, que abre o mascote no ambiente virtual."""
    if "__PYVENV_LAUNCHER__" not in launch.windowless()[1]:  # sem Python base: o próprio pythonw do ambiente
        return f"-m {launch.MODULE} {MINIMIZED}" if place == "startup" else f"-m {launch.MODULE}"
    script = f'"{LAUNCHER}"'
    return f"{script} {MINIMIZED}" if place == "startup" else script


def _powershell(script: str, values: dict[str, str]) -> str:
    # Os valores vão por variáveis de ambiente: nada de aspas nem de caminhos dentro do comando.
    env = dict(os.environ, **values)
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
            stdin=subprocess.DEVNULL, creationflags=0x08000000,  # CREATE_NO_WINDOW
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ShortcutError(f"Não consegui rodar o PowerShell: {exc}") from exc
    if result.returncode != 0:
        raise ShortcutError((result.stderr or result.stdout).strip()[:300] or "O PowerShell devolveu erro.")
    return result.stdout


def _write(path: Path, place: str) -> None:
    """Grava em ``path`` o atalho que abre o mascote do jeito de ``place``."""
    _powershell(_CREATE, {
        "CGM_LINK": str(path), "CGM_TARGET": str(launcher()), "CGM_ARGS": arguments(place),
        "CGM_DIR": str(PROJECT_ROOT), "CGM_ICON": f"{current_icon()},0", "CGM_DESC": DESCRIPTION,
    })


def create(place: str, base: str | os.PathLike | None = None) -> Path:
    """Cria (ou refaz) o atalho de ``place``. Devolve o caminho do arquivo .lnk."""
    path = link_path(place, base)
    path.parent.mkdir(parents=True, exist_ok=True)
    _write(path, place)
    if not path.is_file():
        raise ShortcutError(f"O atalho não foi criado em {path}.")
    return path


def remove(place: str, base: str | os.PathLike | None = None) -> bool:
    """Apaga o atalho de ``place``. True se havia um."""
    try:
        path = link_path(place, base)
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise ShortcutError(f"Não consegui apagar o atalho: {exc}") from exc


def read(path: str | os.PathLike) -> dict:
    """O que um atalho .lnk abre: target, args, folder, icon e description."""
    return json.loads(_powershell(_READ, {"CGM_LINK": str(path)}))


def _here() -> str:
    return os.path.normcase(os.path.normpath(str(PROJECT_ROOT)))


def _stale(current: dict, place: str) -> bool:
    """O atalho lido abre o mascote por um caminho que não é o atual?"""
    return (os.path.normcase(current.get("target") or "") != os.path.normcase(str(launcher()))
            or (current.get("args") or "").strip() != arguments(place))


def pinned_folder() -> Path | None:
    """Pasta com as cópias dos atalhos fixados pelo usuário, se existir."""
    appdata = os.environ.get("APPDATA")
    path = Path(appdata) / PINNED if appdata else None
    return path if path is not None and path.is_dir() else None


def pinned(base: str | os.PathLike | None = None) -> list[dict]:
    """Os atalhos fixados (barra de tarefas, menu Iniciar) que abrem o mascote desta instalação.

    Cada item: path, target, args, folder e place ("startup" se abre minimizado, senão "menu").
    """
    root = Path(base) if base is not None else pinned_folder()
    if root is None or not root.is_dir():
        return []
    try:
        found = json.loads(_powershell(_SCAN, {"CGM_DIR": str(root)}) or "[]")
    except ValueError as exc:
        raise ShortcutError(f"Não entendi a lista de atalhos fixados: {exc}") from exc
    ours = []
    for item in found if isinstance(found, list) else [found]:
        args = item.get("args") or ""
        if os.path.normcase(os.path.normpath(item.get("folder") or "")) != _here():
            continue
        if launch.MODULE not in args and LAUNCHER.name.lower() not in args.lower():
            continue  # outro programa aberto a partir desta pasta
        ours.append({**item, "place": "startup" if MINIMIZED in args else "menu"})
    return ours


def repair_pinned(base: str | os.PathLike | None = None) -> list[Path]:
    """Conserta os atalhos fixados que ainda abrem o mascote por um lançador antigo."""
    fixed = []
    for item in pinned(base):
        if _stale(item, item["place"]):
            _write(Path(item["path"]), item["place"])
            fixed.append(Path(item["path"]))
    return fixed


def icon_folder(log_dir: str | os.PathLike | None = None) -> Path:
    """A pasta do ícone com a aparência escolhida, dentro da pasta de dados."""
    if log_dir is None:
        try:
            log_dir = load_settings().log_dir
        except (OSError, ValueError):
            log_dir = PROJECT_ROOT / "logs"
    return Path(log_dir) / ICON_FOLDER


def current_icon(folder: str | os.PathLike | None = None) -> Path:
    """O ícone que os atalhos usam: o da aparência escolhida, se já foi gravado; senão, o do aplicativo."""
    root = icon_folder() if folder is None else Path(folder)
    try:
        found = sorted(root.glob("mascote-*.ico"), key=lambda path: path.stat().st_mtime)
    except OSError:
        found = []
    return found[-1] if found else ICON


def icon_for(png: bytes, folder: str | os.PathLike) -> tuple[Path, bool]:
    """O .ico do desenho em ``png`` (o mascote num quadrado transparente), gravado em ``folder`` se ainda
    não existe. Os ícones de aparências anteriores são apagados. Devolve (caminho, se foi gravado agora)."""
    from PIL import Image  # só aqui: o resto dos atalhos não precisa dele

    root = Path(folder)
    path = root / f"mascote-{hashlib.sha1(png).hexdigest()[:12]}.ico"
    created = not path.is_file()
    if created:
        image = Image.open(io.BytesIO(png)).convert("RGBA")
        box = image.getbbox()  # só o desenho, sem a margem transparente, para ele encher o ícone
        if box:
            image = image.crop(box)
        side = round(max(image.size) * 1.06)
        square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        square.paste(image, ((side - image.width) // 2, (side - image.height) // 2), image)
        root.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".tmp")
        square.resize((256, 256), Image.LANCZOS).save(partial, format="ICO", sizes=[(n, n) for n in ICON_SIZES])
        os.replace(partial, path)
    for old in root.glob("mascote-*.ico"):
        if old != path:
            try:
                old.unlink()
            except OSError:
                pass
    return path, created


def ours() -> list[Path]:
    """Os atalhos desta instalação que existem: menu Iniciar, área de trabalho, Inicializar e os fixados."""
    found = []
    here = _here()
    for place in PLACES:
        try:
            if exists(place) and os.path.normcase(os.path.normpath(read(link_path(place)).get("folder") or "")) == here:
                found.append(link_path(place))
        except (ShortcutError, ValueError, OSError):
            continue
    try:
        found += [Path(item["path"]) for item in pinned()]
    except (ShortcutError, OSError):
        pass
    return found


def set_icon(icon: str | os.PathLike, links: list | None = None) -> list[Path]:
    """Troca o ícone dos atalhos (``links``, ou todos os desta instalação) e avisa o Windows, que
    redesenha o menu Iniciar, a área de trabalho e a barra de tarefas. Devolve os atalhos trocados."""
    targets = ours() if links is None else [Path(link) for link in links]
    if targets:
        _powershell(_SET_ICON, {"CGM_LINKS": "\n".join(str(link) for link in targets), "CGM_ICON": f"{icon},0"})
        try:
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # SHCNE_ASSOCCHANGED: refaz os ícones
        except (AttributeError, OSError):
            pass
    return targets


def repair() -> list[str]:
    """Refaz os atalhos que ainda apontam para um lançador antigo. Devolve os lugares consertados.

    Só mexe nos atalhos desta instalação (os que abrem nesta pasta do projeto): uma segunda cópia
    do código, como a de um desenvolvedor, não toma para si os atalhos da cópia instalada.
    """
    fixed = []
    here = _here()
    for place in PLACES:
        for old_name in OLD_NAMES:  # atalho com o nome antigo do aplicativo: vira um com o nome novo
            old = link_path(place).with_name(f"{old_name}.lnk")
            try:
                if not old.is_file():
                    continue
                if os.path.normcase(os.path.normpath(read(old).get("folder") or "")) != here:
                    continue
                create(place)
                old.unlink()
                fixed.append(place)
            except (ShortcutError, ValueError, OSError):
                continue
        if place in fixed:
            continue
        try:
            if not exists(place):
                continue
            current = read(link_path(place))
            if os.path.normcase(os.path.normpath(current.get("folder") or "")) != here:
                continue
            if _stale(current, place):
                create(place)
                fixed.append(place)
        except (ShortcutError, ValueError, OSError):
            continue
    try:
        if repair_pinned():
            fixed.append("pinned")
    except (ShortcutError, OSError):
        pass
    return fixed


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    command = args[0] if args else "status"
    try:
        if command == "install":
            places = ["menu"] + ([] if "--no-desktop" in args else ["desktop"]) + (["startup"] if "--startup" in args else [])
            for place in places:
                print(f"Atalho criado ({LABELS[place]}): {create(place)}")
            for path in repair_pinned():  # quem já tinha fixado o aplicativo fica com o atalho novo
                print(f"Atalho consertado ({LABELS['pinned']}): {path}")
        elif command == "repair":
            fixed = repair()
            print("Atalhos refeitos: " + ", ".join(LABELS[place] for place in fixed) if fixed else "Nada a refazer.")
        elif command == "remove":
            for place in PLACES:
                print(f"{LABELS[place]}: {'atalho apagado' if remove(place) else 'não havia atalho'}")
        elif command == "status":
            for place in PLACES:
                print(f"{LABELS[place]}: {'sim' if exists(place) else 'não'}  ({link_path(place)})")
            for item in pinned():
                state = "abre por um lançador antigo (rode repair)" if _stale(item, item["place"]) else "em dia"
                print(f"{LABELS['pinned']}: {state}  ({item['path']})")
        else:
            print(__doc__)
            return 2
    except ShortcutError as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
