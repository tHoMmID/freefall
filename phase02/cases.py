"""Fixed fixture actions. No text, key names, commands or positions from a model."""

from matrix import CANARY, POINTER_CASES, STOP_CASES, TYPE_TEXT


def scripted(case, points):
    if case in POINTER_CASES:
        first, last = (tuple(points[name]) for name in POINTER_CASES[case])
        yield "move", first
        yield "mouse_down", first
        if case in {"select_text", "drag_drop"}:
            for step in range(1, 9):
                yield "move", tuple(round(a + (b - a) * step / 8) for a, b in zip(first, last, strict=True))
        yield "mouse_up", last
        if case == "double_click":
            yield "wait", 0.075
            yield "mouse_down", first
            yield "mouse_up", first
    elif case == "shortcut":
        for key in ("control", "shift", "k"):
            yield "key_down", key
        for key in ("k", "shift", "control"):
            yield "key_up", key
    elif case == "type_text" or case in STOP_CASES:
        for char in CANARY if case in STOP_CASES else TYPE_TEXT:
            yield "text_down", char
            yield "text_up", char
            yield "wait", 0.015
    else:
        raise ValueError("case not in the fixture matrix")
