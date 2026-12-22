"""O Piu como plugin do Claude Code: as ferramentas (servidor MCP) e as skills chegam juntas.

A pasta do projeto é um catálogo (``.claude-plugin/marketplace.json``) com um plugin só, em ``plugin/``. O
Claude Code lê o plugin direto dela: atualizou a pasta, atualizou o plugin na próxima sessão. A aba Code do app
do Claude usa os mesmos plugins. O plugin fica numa subpasta porque o Claude Code guarda uma cópia dela a cada
versão, e a raiz tem o ambiente Python, o modelo de voz e os registros do usuário.

    python -m piu.plugin install      registra o plugin e tira a repetição de um registro antigo
    python -m piu.plugin status       mostra se está ligado e de que pasta ele vem
    python -m piu.plugin uninstall    tira o plugin do Claude Code
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from . import __version__, mcpservers, registration, updater
from .config import PROJECT_ROOT

NAME = "piu"
CATALOG = "piu"
ID = f"{NAME}@{CATALOG}"
FOLDER = "plugin"
MANIFEST = Path(".claude-plugin") / "plugin.json"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NOT_FOUND = "O Claude Code não está instalado nesta conta do Windows (o comando `claude` não foi encontrado)."


class PluginError(RuntimeError):
    """O Claude Code não fez o que foi pedido. A mensagem já explica o motivo."""


@dataclass(frozen=True)
class Status:
    installed: bool = False
    enabled: bool = False
    version: str = ""
    root: str = ""  # a pasta de onde o Claude Code lê o plugin

    @property
    def missing(self) -> bool:
        """Instalado, mas a pasta não existe mais (o projeto foi movido ou apagado)."""
        return self.installed and bool(self.root) and not (Path(self.root) / MANIFEST).is_file()

    def here(self, root: str | os.PathLike = PROJECT_ROOT) -> bool:
        return bool(self.root) and _norm(self.root) == _norm(Path(root) / FOLDER)


def _norm(path: str | os.PathLike) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def find_claude() -> str | None:
    """O executável do Claude Code. O instalador oficial usa ``~/.local/bin``, que pode não estar no PATH."""
    found = shutil.which("claude")
    if found:
        return found
    local = os.path.join(os.path.expanduser("~"), ".local", "bin", "claude.exe")
    return local if os.path.isfile(local) else None


def _claude(*args: str, timeout: float = 60.0) -> str:
    """Roda ``claude <args>`` e devolve a saída. Falha vira ``PluginError`` com a última linha útil."""
    program = find_claude()
    if not program:
        raise PluginError(NOT_FOUND)
    try:
        done = subprocess.run([program, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW,
                              cwd=os.path.expanduser("~"))
    except subprocess.TimeoutExpired:
        raise PluginError(f"O Claude Code não respondeu em {timeout:.0f} s.") from None
    except OSError as exc:
        raise PluginError(f"Não consegui abrir o Claude Code: {exc}") from None
    if done.returncode != 0:
        lines = [line.strip() for line in (done.stderr + "\n" + done.stdout).splitlines() if line.strip()]
        raise PluginError(f"O Claude Code recusou `claude {' '.join(args[:3])}`: {lines[-1][:300] if lines else 'sem detalhe'}")
    return done.stdout


def status(run=_claude) -> Status:
    raw = run("plugin", "list", "--json")
    try:
        plugins = json.loads(raw)
    except ValueError:
        raise PluginError("Esta versão do Claude Code não lista os plugins. Atualize com `claude update`.") from None
    for item in plugins if isinstance(plugins, list) else []:
        if isinstance(item, dict) and item.get("id") == ID:
            return Status(True, bool(item.get("enabled")), str(item.get("folderVersion") or item.get("version") or ""),
                          str(item.get("readFromFolder") or item.get("installPath") or ""))
    return Status()


def install(root: str | os.PathLike = PROJECT_ROOT, run=_claude, files=None) -> list[str]:
    """Registra o plugin desta pasta. Pode ser repetido: refaz só o que mudou. Devolve o que foi feito."""
    root = Path(root)
    if not (root / FOLDER / MANIFEST).is_file():
        raise PluginError(f"Falta o arquivo {FOLDER}\\{MANIFEST} em {root}. Baixe o projeto de novo.")
    run("plugin", "marketplace", "add", str(root))  # já existindo com outra pasta, passa a apontar para esta
    run("plugin", "install", ID, "--scope", "user")
    run("plugin", "update", ID)
    done = [f"Plugin {ID} ligado no Claude Code, lido de {root}."]
    # Quem já tinha o servidor registrado à mão veria cada ferramenta duas vezes. Com o comando escrito igual ao
    # do plugin, o Claude Code reconhece que é o mesmo servidor e mantém os nomes que o usuário já liberou.
    for label, _old, _new in registration.migrate(_claude_files(files), root, plugin=True):
        done.append(f"Registro antigo ajustado em {label}, para as ferramentas não aparecerem em dobro.")
    return done


def uninstall(run=_claude) -> list[str]:
    if status(run).installed:
        run("plugin", "uninstall", ID, "--scope", "user")
    run("plugin", "marketplace", "remove", CATALOG)
    return [f"Plugin {ID} removido do Claude Code."]


def _claude_files(files=None) -> list[tuple[str, str, str]]:
    return [item for item in (mcpservers.external_files() if files is None else files)
            if item[0] in (mcpservers.CLAUDE_CODE, mcpservers.CLAUDE_APP)]


def _registered(root: str | os.PathLike, files=None) -> bool:
    """O usuário já usa esta cópia do Piu no Claude Code ou no app do Claude?"""
    for origin, _label, path in _claude_files(files):
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for block in registration._blocks(data, origin) if isinstance(data, dict) else []:
            if any(isinstance(entry, dict) and registration._inside(entry.get("command"), root)
                   for entry in block.values()):
                return True
    return False


def ensure(log_dir: str | os.PathLike, root: str | os.PathLike = PROJECT_ROOT, version: str = __version__,
           run=_claude, files=None) -> str:
    """Uma vez por versão, ao abrir o mascote: quem já usa o Piu no Claude recebe o plugin com as skills.

    Quem tirou o plugin não o recebe de volta, e um plugin que vem de outra cópia do projeto fica como está.
    Devolve o aviso para o usuário, ou vazio se nada mudou.
    """
    seen = updater.read_state(log_dir).get("plugin")
    if seen == version or (run is _claude and not find_claude()):
        return ""
    now = status(run)
    if now.installed:
        fresh = (now.here(root) and now.enabled) or now.missing
    else:
        fresh = seen is None and _registered(root, files)
    if fresh:
        install(root, run, files)
    updater.write_state(log_dir, plugin=version)
    if not fresh or now.installed:
        return ""
    return ("As skills do Piu agora vêm junto com as ferramentas no Claude Code e na aba Code do app do Claude. "
            "Feche e abra o Claude para usar.")


def _show() -> int:
    now = status()
    if not now.installed:
        print("O plugin não está instalado. Rode: python -m piu.plugin install")
        return 1
    print(f"Plugin {ID} {now.version}: {'ligado' if now.enabled else 'desligado'}")
    print(f"Pasta: {now.root}")
    if now.missing:
        print("Essa pasta não existe mais. Rode `python -m piu.plugin install` na pasta atual do projeto.")
        return 1
    if not now.here():
        print(f"Atenção: esta cópia do projeto é outra ({PROJECT_ROOT}).")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    command = args[0] if args else "status"
    try:
        if command == "status":
            return _show()
        if command == "install":
            print("\n".join(install()))
            print("Feche e abra o Claude: ferramentas e skills carregam numa sessão nova.")
        elif command == "uninstall":
            print("\n".join(uninstall()))
        else:
            print("uso: python -m piu.plugin [install|status|uninstall]", file=sys.stderr)
            return 2
    except PluginError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
