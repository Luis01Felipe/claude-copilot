"""Aceita argumentos com nomes e valores parecidos com os certos.

Cada erro de argumento custa uma ida e volta à IA, de dois a cinco segundos. Aqui ficam os trocados com
frequência: os nomes que outras ferramentas de controle do computador usam e números fora do limite.
"""

from __future__ import annotations

ALIASES: dict[str, dict[str, str]] = {
    "window_focus": {"hwnd": "window", "title": "window", "query": "window", "name": "window"},
    "window_action": {"hwnd": "window", "title": "window", "query": "window", "name": "window"},
    "window_list": {"filter": "query", "title": "query", "window": "query"},
    "mouse_click": {"ref": "on", "element": "on", "text": "on", "label": "on", "hwnd": "window"},
    "mouse_drag": {"start_x": "from_x", "start_y": "from_y", "end_x": "to_x", "end_y": "to_y", "x1": "from_x",
                   "y1": "from_y", "x2": "to_x", "y2": "to_y"},
    "mouse_scroll": {"clicks": "amount", "scroll_amount": "amount", "scroll_direction": "direction"},
    "screen_zoom": {"left": "x1", "top": "y1", "right": "x2", "bottom": "y2", "from_x": "x1", "from_y": "y1",
                    "to_x": "x2", "to_y": "y2"},
    "type_text": {"enter": "press_enter", "submit": "press_enter", "field": "into", "on": "into", "ref": "into",
                  "hwnd": "window"},
    "press_keys": {"key": "keys", "text": "keys", "hwnd": "window"},
    "app_launch": {"app": "target", "path": "target", "url": "target", "name": "target", "args": "arguments"},
    "screen_find": {"text": "query", "name": "query", "hwnd": "window"},
    "screen_read": {"hwnd": "window", "query": "window"},
    "wait_for": {"timeout": "timeout_seconds", "seconds": "timeout_seconds", "hwnd": "window"},
    "wait": {"duration": "seconds", "timeout_seconds": "seconds"},
    "file_search": {"name": "query", "path": "folder", "extension": "kind", "type": "kind", "text": "content"},
    "run_steps": {"actions": "steps"},
    "guide": {"name": "topic"},
}
# Valores que chegam como número e são texto na ferramenta: um hwnd, por exemplo.
_AS_TEXT = {"window", "on", "into", "query"}


def _options(schema: dict) -> list[dict]:
    return [schema, *(schema.get("anyOf") or [])]


def _clamp(value, schema: dict):
    """Traz um número para dentro dos limites do parâmetro."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    for option in _options(schema):
        if option.get("type") in ("integer", "number"):
            low, high = option.get("minimum"), option.get("maximum")
            value = max(value, low) if low is not None else value
            value = min(value, high) if high is not None else value
            return round(value) if option["type"] == "integer" else value
    return value


def forgive(name: str, arguments: dict | None, schema: dict | None) -> dict:
    """Os argumentos com os nomes certos e os números dentro dos limites. O que já está certo não muda."""
    args = dict(arguments or {})
    fields = (schema or {}).get("properties") or {}
    point = args.get("coordinate")
    if isinstance(point, (list, tuple)) and len(point) == 2 and "x" in fields and "coordinate" not in fields:
        args.pop("coordinate")
        args.setdefault("x", point[0])
        args.setdefault("y", point[1])
    region = args.get("region")
    if isinstance(region, (list, tuple)) and len(region) == 4 and "x1" in fields:
        args.pop("region")
        args.update({k: v for k, v in zip(("x1", "y1", "x2", "y2"), region) if k not in args})
    for old, new in ALIASES.get(name, {}).items():
        if old in args and old not in fields and new in fields:
            value = args.pop(old)
            args.setdefault(new, value)
    if name == "mouse_scroll" and isinstance(args.get("amount"), (int, float)):
        args["amount"] = abs(args["amount"])  # a direção já vem no outro parâmetro
    for key, value in args.items():
        if key in _AS_TEXT and isinstance(value, int) and not isinstance(value, bool):
            args[key] = str(value)
        elif key in fields:
            args[key] = _clamp(value, fields[key])
    return args
