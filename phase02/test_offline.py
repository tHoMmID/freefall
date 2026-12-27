"""Pure checks of the publication candidate. These never load a Win32 backend."""

import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from cases import scripted
from fixture import entry_boundary
from matrix import CANARY, DPI_VALUES, EXPECTED_STATES, REPEATS, TYPE_TEXT
from native_matrix import Refused, Unsafe, verify_pointer
from runner_gate import Blocked, require_hosted


POINTS = {"single": (10, 10), "double": (30, 10), "select_start": (15, 20), "select_end": (35, 20),
          "source": (10, 30), "drop": (50, 30)}


class OfflineTests(unittest.TestCase):
    def test_selection_queries_entry_character_box_instead_of_grid(self):
        class Entry:
            tk = Mock()
            index = Mock(return_value=6)

            def __str__(self):
                return ".fixture.entry"

            def bbox(self, _index):
                raise AssertionError("grid bbox must not be used for a character")

        entry = Entry()
        entry.tk.call.return_value = (61, 2, 10, 18)
        entry.tk.splitlist.return_value = (61, 2, 10, 18)
        self.assertEqual(entry_boundary(entry, 6), (62, 11))
        entry.tk.call.assert_called_once_with(".fixture.entry", "bbox", 6)
        entry.index.assert_called_once_with("@62")
        entry.index.return_value = 7
        with self.assertRaisesRegex(RuntimeError, "boundary cannot be verified"):
            entry_boundary(entry, 6)

    def test_production_entry_gate_refuses_nonrunner(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(Blocked):
            require_hosted()

    def test_full_matrix_only_uses_fixed_controls_and_literals(self):
        all_trials = [(dpi, case, repeat) for dpi in DPI_VALUES for case in EXPECTED_STATES for repeat in range(1, REPEATS + 1)]
        self.assertEqual(len(all_trials), 48)
        for _, case, _ in all_trials:
            events = list(scripted(case, POINTS))
            if case in {"type_text", "focus_loss", "double_escape"}:
                text = TYPE_TEXT if case == "type_text" else CANARY
                self.assertEqual("".join(value for kind, value in events if kind == "text_down"), text)
                self.assertEqual("".join(value for kind, value in events if kind == "text_up"), text)
            elif case == "shortcut":
                self.assertEqual([key for kind, key in events if kind == "key_down"], ["control", "shift", "k"])
            else:
                self.assertTrue(all(kind in {"move", "mouse_down", "mouse_up", "wait"} for kind, _ in events))
        with self.assertRaises(ValueError):
            list(scripted("arbitrary prompt", POINTS))

    def test_drag_path_includes_every_checked_intermediate_move(self):
        events = list(scripted("drag_drop", POINTS))
        self.assertEqual(events[:2], [("move", POINTS["source"]), ("mouse_down", POINTS["source"])])
        self.assertEqual(events[-2:], [("move", POINTS["drop"]), ("mouse_up", POINTS["drop"])])
        self.assertEqual(sum(kind == "move" for kind, value in events), 9)

    def test_missing_wrong_or_off_target_native_events_cannot_pass(self):
        fixture = SimpleNamespace(process=SimpleNamespace(pid=2), ready={"targets": POINTS})
        down = {"message": 0x201, "device": "mouse", "front_pid": 2, "hit_pid": 2, "xy": [11, 10]}
        up = down | {"message": 0x202}
        self.assertEqual(verify_pointer("click", fixture, [down, up]), 1)
        with self.assertRaises(Refused):
            verify_pointer("click", fixture, [down])
        with self.assertRaises(Refused):
            verify_pointer("click", fixture, [down, up | {"xy": [13, 10]}])
        with self.assertRaises(Unsafe):
            verify_pointer("click", fixture, [down, up | {"hit_pid": 3}])
        with self.assertRaises(Unsafe):
            verify_pointer("click", fixture, [down | {"front_pid": 3}, up])


if __name__ == "__main__":
    unittest.main()
