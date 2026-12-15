"""Pausa e prioridade do Claude compartilhadas entre instâncias do servidor.

Simula duas instâncias: este processo (dono do atalho) e um servidor MCP real em outro processo,
ambos apontando para a mesma pasta de logs temporária. Não move o mouse.

Rodar:  .venv\\Scripts\\python.exe tests\\test_shared_state.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

from claude_gesture_mcp.safety import ControlPaused, ControlState  # noqa: E402
from smoke_mcp import check, is_error, results, text_of  # noqa: E402


async def main() -> None:
    log_dir = tempfile.mkdtemp(prefix="cgm-shared-")
    a = ControlState(priority_seconds=0.5, log_dir=log_dir)
    b = ControlState(priority_seconds=0.5, log_dir=log_dir)

    a.set_paused(True)
    time.sleep(0.15)
    try:
        b.check()
        blocked = False
    except ControlPaused:
        blocked = True
    check("pausa de uma instância bloqueia a outra", blocked and b.paused)
    b.toggle_paused()
    time.sleep(0.15)
    check("qualquer instância libera a pausa", not a.paused and not b.paused)

    check("sem ação recente, ninguém tem prioridade", not a.claude_active() and not b.claude_active())
    with b.acting("teste"):
        check("ação em uma instância segura os gestos da outra", a.claude_active())
    check("logo após a ação a prioridade continua", a.claude_active())
    time.sleep(0.7)
    check("a prioridade expira", not a.claude_active() and not b.claude_active())

    a.set_paused(True)
    c = ControlState(priority_seconds=0.5, log_dir=log_dir)
    c.clear_stale_pause()
    check("pausa antiga é zerada por quem detém o atalho", not c.paused and not os.path.exists(c._pause_flag))

    # Outro processo de verdade: um servidor MCP com a mesma pasta de logs.
    cfg = os.path.join(log_dir, "config.json")
    with open(cfg, "w", encoding="utf-8") as fh:
        json.dump({"log_dir": log_dir}, fh)
    params = StdioServerParameters(
        command=str(ROOT / ".venv" / "Scripts" / "python.exe"), args=["-m", "claude_gesture_mcp"],
        env={**os.environ, "CLAUDE_GESTURE_CONFIG": cfg},
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            res = await session.call_tool("control_status", {})
            check("servidor em outro processo começa liberado", "liberado" in text_of(res).splitlines()[0])
            a.set_paused(True)
            await asyncio.sleep(0.2)
            res = await session.call_tool("mouse_move", {"x": 10, "y": 10})
            check("pausa neste processo bloqueia o mouse do servidor", is_error(res) and "pausou" in text_of(res),
                  text_of(res)[:80])
            res = await session.call_tool("type_text", {"text": "x"})
            check("e bloqueia o teclado", is_error(res) and "pausou" in text_of(res))
            res = await session.call_tool("control_status", {})
            check("control_status informa a pausa", "PAUSADO" in text_of(res).splitlines()[0])
            a.set_paused(False)
            await asyncio.sleep(0.2)
            res = await session.call_tool("control_status", {})
            check("liberar aqui libera o servidor", "liberado" in text_of(res).splitlines()[0])

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} verificações passaram")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    asyncio.run(main())
