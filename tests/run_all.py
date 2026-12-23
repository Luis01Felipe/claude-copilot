"""Roda todas as suítes de teste e mostra um resumo.

    .venv\\Scripts\\python.exe tests\\run_all.py            # nada mexe no mouse, na câmera nem chama o Claude
    .venv\\Scripts\\python.exe tests\\run_all.py --input    # inclui as suítes que movem o mouse e digitam
    .venv\\Scripts\\python.exe tests\\run_all.py --only-input   # só as que movem o mouse e digitam
    .venv\\Scripts\\python.exe tests\\run_all.py --camera   # inclui a webcam de verdade (implica --input)
    .venv\\Scripts\\python.exe tests\\run_all.py --visible  # mostra as janelas dos testes na tela

As suítes sem mouse rodam numa área de trabalho oculta do Windows: as janelas dos testes não piscam na
tela, não roubam o foco nem recebem os seus cliques. As que movem o mouse rodam na tela, porque o
Windows só aceita mouse e teclado simulados na área de trabalho em uso.

Sai com código 1 se alguma suíte falhar.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import hidden_desktop  # noqa: E402

# (nome, arquivo, argumentos, grupo). Grupo "base" roda sempre; "input" move o mouse e digita.
SUITES = [
    ("unidades", "test_units.py", [], "base"),
    ("controle do Windows (janelas simuladas) e skills", "test_control.py", [], "base"),
    ("segundo plano e telas invisíveis", "test_desks.py", [], "base"),
    ("contas do Piu, login e códigos", "test_accounts.py", [], "base"),
    ("tarefas agendadas e gatilhos", "test_tasks.py", [], "base"),
    ("lógica dos gestos", "test_logic.py", [], "base"),
    ("motor de gestos (câmera e mãos simuladas)", "test_engine.py", [], "base"),
    ("mascote (janela, chat e conversas simulados)", "test_mascot.py", [], "base"),
    ("provedores de IA (Claude, Codex, Ollama e LM Studio simulados)", "test_providers.py", [], "base"),
    ("pausa entre instâncias", "test_shared_state.py", [], "base"),
    ("ferramentas MCP sem entrada", "smoke_mcp.py", ["--no-input"], "base"),

    ("ferramentas MCP com mouse e teclado", "smoke_mcp.py", [], "input"),
    ("sequências e volta ao campo certo", "test_input.py", [], "input"),
    ("ferramentas MCP com webcam", "smoke_mcp.py", ["--camera"], "camera"),
]


def _hidden(command: list[str], env: dict, timeout: int) -> tuple[str, int]:
    # Fora da área de trabalho em uso o Windows não deixa capturar a tela: os testes recebem uma tela inventada.
    code, output = hidden_desktop.run(command, dict(env, PIU_FAKE_SCREEN="1"), timeout)
    if code == -1:
        output += f"\nTEMPO ESGOTADO depois de {timeout} s"
    return output, code


def _visible(command: list[str], env: dict, timeout: int) -> tuple[str, int]:
    try:
        done = subprocess.run(command, env=env, timeout=timeout, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding="utf-8", errors="replace")
        return done.stdout, done.returncode
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
        return output + f"\nTEMPO ESGOTADO depois de {timeout} s", -1


def main() -> None:
    parser = argparse.ArgumentParser(description="Roda as suítes de teste do projeto.")
    parser.add_argument("--input", action="store_true", help="inclui as suítes que movem o mouse e digitam")
    parser.add_argument("--only-input", action="store_true", help="roda só as suítes que movem o mouse e digitam")
    parser.add_argument("--camera", action="store_true", help="inclui a webcam de verdade (implica --input)")
    parser.add_argument("--timeout", type=int, default=420, help="segundos por suíte (padrão: 420)")
    parser.add_argument("--visible", action="store_true", help="roda tudo na tela, sem a área de trabalho oculta")
    args = parser.parse_args()

    groups = {"input"} if args.only_input else {"base"}
    if args.input or args.camera:
        groups.add("input")
    if args.camera:
        groups.add("camera")
        # Com a webcam, a suíte completa já cobre a versão só com mouse e teclado.
        skip = {"ferramentas MCP com mouse e teclado"}
    else:
        skip = set()

    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    summary: list[tuple[str, bool, str, float]] = []
    for name, script, extra, group in SUITES:
        if group not in groups or name in skip:
            continue
        print(f"\n{'=' * 78}\n{name}  ({script} {' '.join(extra)})\n{'=' * 78}", flush=True)
        started = time.monotonic()
        hidden = group == "base" and not args.visible and hidden_desktop.available()
        if hidden:
            try:
                output, code = _hidden([sys.executable, str(TESTS / script), *extra], env, args.timeout)
            except OSError as exc:  # sem área de trabalho oculta (máquina sem sessão de usuário): roda à vista
                print(f"Área de trabalho oculta indisponível ({exc}); rodando à vista.", flush=True)
                hidden = False
        if not hidden:
            output, code = _visible([sys.executable, str(TESTS / script), *extra], env, args.timeout)
        lines = [line for line in output.splitlines() if line.strip()]
        # As verificações que falharam aparecem sempre, mesmo longe do fim; numa suíte que quebrou, o fim também.
        failures = [line for line in lines if line.startswith("FALHA")]
        shown = failures if code == 0 else failures + [line for line in lines[-60:] if line not in failures]
        print("\n".join(shown) if shown else "\n".join(lines[-1:]), flush=True)
        result = next((line.strip() for line in reversed(lines) if "passaram" in line.lower()), lines[-1] if lines else "")
        summary.append((name, code == 0, result, time.monotonic() - started))

    print(f"\n{'=' * 78}\nResumo\n{'=' * 78}")
    for name, ok, result, seconds in summary:
        print(f"{'ok   ' if ok else 'FALHA'} {name}: {result}  ({seconds:.0f} s)")
    failed = [name for name, ok, _result, _seconds in summary if not ok]
    print(f"\n{len(summary) - len(failed)}/{len(summary)} suítes passaram")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
