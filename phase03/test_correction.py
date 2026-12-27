"""Offline regressions for the synthetic provider and evidence checks."""

import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import brain_observer as observer
from freefall.decide import base
from freefall.decide.fake import FakeDecider
from run import evaluate


class CompletionTests(unittest.TestCase):
    def test_completion_requires_explicit_claim_and_complete_frame(self):
        for frame, final, expected in (("selected", False, 0), ("selected", True, 0),
                                       ("labelled", True, 0), ("complete", False, 0), ("complete", True, 1)):
            with (self.subTest(frame=frame, final=final), patch.object(observer, "marker", return_value=frame),
                  patch.object(observer, "fixture_bounds", return_value=(120, 120, 760, 460))):
                decider = FakeDecider()
                effect = "fixture edited" if final else "everything the task asks for is complete."
                answers = asyncio.run(observer.decide(decider, [base.step_done(), base.risk()],
                                                      text=f"Task: fixture\nExpected effect: {effect}", images=[object()]))
                self.assertEqual(answers[0].probability, expected)
                self.assertEqual(answers[1], asyncio.run(decider.decide([base.risk()]))[0])

    def test_script_requires_refusal_for_correction_and_geometry_for_completion(self):
        controls = (1, 2, 3, 4)
        points = ((200, 216), (408, 256))
        self.assertEqual(observer.editing_reply(3, "trimmed", False, controls, points), "wait 150\n")
        self.assertEqual(observer.editing_reply(3, "trimmed", True, controls, points), 'type #4 "Cut A"\n')
        self.assertEqual(observer.editing_reply(4, "labelled", False, controls, points), "drag 200 216 408 256\n")
        self.assertEqual(observer.editing_reply(4, "labelled", False, controls, None), "wait 150\n")
        for partial in ("initial", "selected", "trimmed", "labelled"):
            self.assertEqual(observer.editing_reply(5, partial, False, controls, points), "wait 150\n")
        self.assertEqual(observer.editing_reply(5, "complete", False, controls, points), 'done "fixture edited"\n')

    def test_maps_private_crop_padding_for_observation_and_pointer_targets(self):
        frame = SimpleNamespace(width=656, height=356, meta={"region": [112, 112, 656, 356]})
        bounds = (120, 120, 760, 460)
        points = ((46, 68), (192, 208), (400, 248), (190, 36))
        self.assertEqual(observer.fixture_points(frame, bounds, *points),
                         ((54, 76), (200, 216), (408, 256), (198, 44)))
        frame.width, frame.height = 328, 178
        self.assertEqual(observer.fixture_points(frame, bounds, *points),
                         ((27, 38), (100, 108), (204, 128), (99, 22)))
        self.assertIsNone(observer.fixture_points(frame, bounds, (-1, 0)))
        frame.meta["region"] = [121, 112, 656, 356]
        self.assertIsNone(observer.fixture_points(frame, bounds, *points))
        frame.meta.clear()
        self.assertIsNone(observer.fixture_points(frame, bounds, *points))

    def test_evidence_rejects_stale_feedback_and_attributes_blocked_drag(self):
        def result(trimmed_seq):
            lines = [
                f"PHASE03 provider case=editing turn={turn} seq={seq} marker={marker} refusal={refusal} emitted={verb}"
                for turn, (seq, marker, refusal, verb) in enumerate((
                    (1, "initial", 0, "press"), (2, "selected", 0, "press"),
                    (trimmed_seq, "trimmed", 0, "type"), (4, "trimmed", 1, "type"), (5, "labelled", 0, "drag"),
                ))
            ]
            lines.extend(("PHASE03 final case=editing terminal=stopped stopped=false",
                          "PHASE03 drag lane_changed=false command_dispatched=true", "PHASE03 case_complete=editing"))
            return SimpleNamespace(returncode=0, stdout="test result: ok. 1 passed; 0 failed", stderr="\n".join(lines))

        self.assertEqual(evaluate("editing", result(2))["status"], "FAILED")
        supported = evaluate("editing", result(3))
        self.assertEqual(supported["status"], "BLOCKED")
        self.assertEqual(supported["selection_trim_label_and_refusal_recovery"], "VERIFIED")


if __name__ == "__main__":
    unittest.main()
