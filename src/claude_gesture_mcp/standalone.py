"""Controle por gestos sem o Claude: ``python -m claude_gesture_mcp.standalone``.

Serve para testar e ajustar os gestos. Ctrl+C encerra.
"""

from __future__ import annotations

import argparse
import sys
import time

from .gestures import GestureError
from .server import start_runtime


def main() -> None:
    parser = argparse.ArgumentParser(description="Controle do Windows por gestos de mão.")
    parser.add_argument("--observe", action="store_true", help="só mostra as poses; não move o mouse")
    parser.add_argument("--no-preview", action="store_true", help="não abre a janela da câmera")
    args = parser.parse_args()

    r = start_runtime(autostart_gestures=False)
    try:
        r.engine.start(show_preview=not args.no_preview, control=not args.observe)
    except GestureError as exc:
        print(f"Não foi possível iniciar os gestos: {exc}", file=sys.stderr)
        sys.exit(1)

    print("Gestos ligados. Ctrl+C para sair.")
    print(f"  {r.settings.hotkey_toggle_gestures}: liga/desliga os gestos")
    last = ""
    try:
        while True:
            time.sleep(0.5)
            st = r.engine.snapshot_state()
            if not st["running"] and st["error"]:
                print(f"\nMotor parou: {st['error']}", file=sys.stderr)
                sys.exit(1)
            line = f"{st['status']} | pose: {st['pose'] or '-'} | {st['fps']} fps"
            if line != last:
                print(line)
                last = line
    except KeyboardInterrupt:
        pass
    finally:
        r.engine.stop()
        print("Encerrado.")


if __name__ == "__main__":
    main()
