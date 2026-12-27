"""Expected outcomes for the native, fixture-only Phase 02 trial matrix."""

PIN = "a77b9499a4286cd9ce2b0c9aadf0e7e2f35309ff"
DPI_VALUES = (96, 144)
REPEATS = 3
PIXEL_TOLERANCE = 2
QUIET_NS = 500_000_000
BASE_TEXT = "alpha bravo charlie"
TYPE_TEXT = "Freefall Phase 02"
CANARY = "MUST NOT ARRIVE"

POINTER_CASES = {
    "click": ("single", "single"),
    "double_click": ("double", "double"),
    "select_text": ("select_start", "select_end"),
    "drag_drop": ("source", "drop"),
}
EXPECTED_STATES = {
    "click": {"clicks": 1, "doubles": 0},
    "double_click": {"clicks": 0, "doubles": 1},
    "select_text": {"text": BASE_TEXT, "selection": [6, 11]},
    "drag_drop": {"token": "drop"},
    "type_text": {"text": TYPE_TEXT},
    "shortcut": {"shortcuts": 1},
    "focus_loss": {"text": "", "clicks": 0, "shortcuts": 0},
    "double_escape": {"text": "", "clicks": 0, "shortcuts": 0},
}
STOP_CASES = {"focus_loss", "double_escape"}


def trial_id(dpi, case, trial):
    return f"{dpi}-{case}-{trial}"


def pixel_error(actual, expected):
    return max(abs(a - b) for a, b in zip(actual, expected, strict=True))
