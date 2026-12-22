"""O registro do servidor MCP do Piu nos outros programas: app do Claude, Claude Code e LM Studio.

Quando o pacote ou o servidor mudam de nome, a entrada que esses programas guardaram deixa de abrir. Aqui as
entradas desta instalação são achadas pelo caminho do Python (o ``.venv`` desta pasta), e não pelo nome, e
são reescritas com o nome e o módulo atuais. Entradas de outra cópia do projeto e de outros servidores ficam
como estão.

    python -m piu.registration      corrige agora e mostra o que mudou
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from . import mcpservers
from .config import PROJECT_ROOT

PACKAGE = __package__ or "piu"
NAME = mcpservers.SERVER_NAME
PACKAGE_DIR = Path(__file__).resolve().parent


def plugin_command(python: str, root: str | os.PathLike = PROJECT_ROOT) -> str:
    """O Python desta instalação escrito como o plugin escreve (``plugin/.claude-plugin/plugin.json``).

    O Claude Code compara o comando dos servidores: escritos do mesmo jeito, o plugin e um registro à mão são o
    mesmo servidor, e cada ferramenta aparece uma vez só. Um Python de outro lugar fica como está.
    """
    scripts = Path(root) / ".venv" / "Scripts" / "python.exe"
    if os.path.normcase(os.path.abspath(str(python))) != os.path.normcase(os.path.abspath(scripts)):
        return python
    return f"{Path(root).as_posix()}/plugin/../.venv/Scripts/python.exe"


def _inside(command, root: str | os.PathLike) -> bool:
    """O comando é um programa de dentro da pasta ``root`` (o Python do ``.venv`` dela)?"""
    if not isinstance(command, str) or not command.strip():
        return False
    command = os.path.expandvars(command.strip())
    if not os.path.isabs(command):  # "python" e "npx" vêm do PATH: não são desta pasta, nem com ela como pasta atual
        return False
    path = os.path.normcase(os.path.abspath(command))
    base = os.path.normcase(os.path.abspath(str(root)))
    return path.startswith(base.rstrip("\\/") + os.sep)


def _module(args) -> str | None:
    """O módulo certo para os argumentos ``-m <módulo>`` de uma entrada antiga, ou None se não é do Piu."""
    if not isinstance(args, list) or len(args) < 2 or args[0] != "-m" or not isinstance(args[1], str):
        return None
    _old, _dot, tail = args[1].partition(".")
    if tail and not (PACKAGE_DIR / f"{tail.replace('.', os.sep)}.py").is_file():
        return None
    return f"{PACKAGE}.{tail}" if tail else PACKAGE


def fix_servers(servers: dict, root: str | os.PathLike = PROJECT_ROOT, plugin: bool = False) -> list[tuple[str, str]]:
    """Corrige, no próprio dicionário ``{nome: entrada}``, as entradas desta instalação.
    Devolve (nome antigo, nome novo) de cada uma que mudou. A ordem das entradas é mantida.
    ``plugin``: escreve o comando como o plugin escreve, para as ferramentas não aparecerem em dobro."""
    changes: list[tuple[str, str]] = []
    items = []
    for name, entry in list(servers.items()):
        module = _module(entry.get("args")) if isinstance(entry, dict) and _inside(entry.get("command"), root) else None
        if module is None:
            items.append((name, entry))
            continue
        main = module == PACKAGE
        target = NAME if main and (name == NAME or NAME not in servers) else name
        fixed = dict(entry, args=["-m", module, *entry["args"][2:]])
        if plugin and main:
            fixed["command"] = plugin_command(entry["command"].strip(), root)
        if fixed != entry or target != name:
            changes.append((name, target))
        items.append((target, fixed))
    if changes:
        servers.clear()
        servers.update(items)
    return changes


def _blocks(data: dict, origin: str) -> list[dict]:
    blocks = [data["mcpServers"]] if isinstance(data.get("mcpServers"), dict) else []
    if origin == mcpservers.CLAUDE_CODE:  # os de cada projeto do Claude Code
        for project in (data.get("projects") or {}).values():
            if isinstance(project, dict) and isinstance(project.get("mcpServers"), dict):
                blocks.append(project["mcpServers"])
    return blocks


def fix_file(path: str | os.PathLike, origin: str = "", root: str | os.PathLike = PROJECT_ROOT,
             plugin: bool = False) -> list[tuple[str, str]]:
    """Corrige um arquivo de configuração. O arquivo só é regravado se algo mudou, e de uma vez (troca atômica)."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    changes = [change for block in _blocks(data, origin) for change in fix_servers(block, root, plugin)]
    if changes:
        temporary = path.with_name(path.name + ".piu-tmp")
        temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    return changes


def migrate(files: list[tuple[str, str, str]] | None = None,
            root: str | os.PathLike = PROJECT_ROOT, plugin: bool = False) -> list[tuple[str, str, str]]:
    """Corrige todos os programas que registram o servidor. Devolve (programa, nome antigo, nome novo)."""
    done = []
    for origin, label, path in (mcpservers.external_files() if files is None else files):
        try:
            done += [(label, old, new) for old, new in fix_file(path, origin, root, plugin)]
        except OSError as exc:
            print(f"[piu] não corrigi o registro do servidor em {label}: {exc}", file=sys.stderr)
    return done


def main() -> int:
    done = migrate()
    for label, old, new in done:
        print(f"{label}: {old} -> {new}" if old != new else f"{label}: {new} corrigido")
    if not done:
        print("Nada a corrigir: o registro do servidor já está em dia.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
