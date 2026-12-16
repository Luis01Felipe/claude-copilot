"""Gera o ícone do aplicativo (src/claude_gesture_mcp/assets/gesto.ico) a partir do desenho do mascote.

    .venv\\Scripts\\python.exe scripts\\make_icon.py
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from PIL import Image  # noqa: E402
from PySide6.QtCore import QBuffer, QIODevice, QPoint, Qt  # noqa: E402
from PySide6.QtGui import QPixmap, QRegion  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from claude_gesture_mcp.mascot import MascotWidget  # noqa: E402

SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def render(scale: float) -> Image.Image:
    widget = MascotWidget(scale=scale)
    widget._timer.stop()
    pixmap = QPixmap(widget.size())
    pixmap.fill(Qt.GlobalColor.transparent)
    widget.render(pixmap, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    pixmap.save(buffer, "PNG")
    return Image.open(io.BytesIO(bytes(buffer.data()))).convert("RGBA")


def main() -> None:
    app = QApplication(sys.argv[:1])
    image = render(4.0)
    box = image.getbbox()  # só o desenho, sem a margem transparente
    image = image.crop(box)
    side = round(max(image.size) * 1.06)
    square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    square.paste(image, ((side - image.width) // 2, (side - image.height) // 2), image)
    target = ROOT / "src" / "claude_gesture_mcp" / "assets" / "gesto.ico"
    target.parent.mkdir(parents=True, exist_ok=True)
    square.resize((256, 256), Image.LANCZOS).save(target, format="ICO", sizes=[(s, s) for s in SIZES])
    square.resize((256, 256), Image.LANCZOS).save(target.with_suffix(".png"))
    print(f"Ícone gravado em {target}")
    del app


if __name__ == "__main__":
    main()
